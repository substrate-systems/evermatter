#!/usr/bin/env python3
"""Time the speech hints catalogue at the load target: its full build, one incremental update each, and the
write boundary's holds while it works (task 2.5 of change add-speech-vocabulary-hints).

The run builds an invented vault in a temporary tree: Entity pages that Source-citing notes link, and one
Records collection that declares a speech vocabulary and holds one hint term per row. The catalogue code is the
product's own. It then times:

1. the full build and publication (`speech_hints_catalogue.rebuild`);
2. one incremental update (`speech_hints_catalogue.update`) after each of three changes: one Entity page edited,
   one Records row upserted, one note link added. Each update reports whether it patched the held catalogue or
   fell back to a full build, and whether the change shows in the catalogue afterwards.

The product reports no path event when a row commits to the Records store, and a store collection has no
manifest file to report, so `update` cannot see a row on its own. The `update_row_unreported` phase proves that
(a row, no event, `reached_catalogue` false when the gap holds). The `update_row` phase then injects the event
a reported row change would send, so that the cost of the vocabulary section's rebuild is still measured.

A probe thread takes the vault's write boundary again and again for the whole run, and the run records every
completed boundary hold from any thread. Each phase reports the holds that fall in it: the longest, the p99, the
longest wait, and the longest hold taken by anything but the probe. The catalogue never asks for the boundary,
so the probe's holds are the longest a writer in this process would see; they stretch only when the
catalogue's own work starves the writer's thread. The design bound is a p99 of 0.5 s per hold.

The catalogue runs on the main thread, which owns the Records store's writer connection. A thread that does not
own it cannot read a store-held vocabulary (a read from another thread fails with
COLLECTION_STORE_WRITER_THREAD, and with no binding the collection is not found), so the probe is the
second thread and the contention between the two is the same.

    uv run python scripts/measure-speech-hints-catalogue.py --out catalogue-timing.json
    uv run python scripts/measure-speech-hints-catalogue.py --pages 200 --rows 2000 --notes 40 --out small.json

The tool reports; it never fails a run on a slow number or an unreadable vocabulary, which it records as the
catalogue's own state. Only a setup that cannot build the invented vault ends it with an error.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "benchmarks" / "speech_languages"))

CID = "9b1f4c7a-3d52-4e08-a6c1-7e2d5f08b341"
TITLE = "Hint vocabulary"
MANIFEST_REL = f"Knowledge Base/Records/{TITLE}/_collection.md"
TOUCH_REL = f"Knowledge Base/Records/{TITLE}/Items/vocabulary-touch.md"
EVIDENCE = "Knowledge Base/Sources/Invented/vocabulary-evidence.md"
BATCH = 500
BOUND_MS = 500.0  # design decision 7: p99 per boundary hold
PROBE_INTERVAL_SECONDS = 0.005
IDLE_SECONDS = 5.0

MANIFEST = """---
type: collection
exomem_id: {cid}
title: {title}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
view_mode: summary
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [term]
  fields:
    term: {{type: string, required: true}}
speech_hints:
  term: term
---

Invented hint terms for a catalogue timing run.
"""

SYLLABLES = ("ka", "lo", "mi", "ren", "tur", "vash", "do", "ne", "bri", "sol", "quen", "ar", "pex", "u", "zim", "fo")


def invented_name(index: int) -> str:
    """A distinct invented name: syllables from the index's base-16 digits, so no two indexes collide."""
    digits = []
    value = index
    while True:
        digits.append(SYLLABLES[value % len(SYLLABLES)])
        value //= len(SYLLABLES)
        if not value:
            break
    return "".join(digits).capitalize() + f" {index % 97:02d}"


class Boundary:
    """Every completed hold of the vault boundary, from any thread, and a probe that takes it repeatedly."""

    def __init__(self, vault: Path) -> None:
        from evermatter import mutation_lock
        from evermatter.writer_lease import LeaseConfig

        self.mutation_lock = mutation_lock
        self.coordinator = mutation_lock.VaultMutationCoordinator(LeaseConfig.from_env().state_dir, vault)
        self.holds: list[dict] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._probe, name="boundary-probe", daemon=True)
        self._lock = threading.Lock()
        self._real = mutation_lock._record_timing

    def start(self) -> None:
        def record(coordinator, timing) -> None:
            self._real(coordinator, timing)
            with self._lock:
                self.holds.append({"at": time.perf_counter(), "thread": threading.current_thread().name, **timing})

        # `_record_timing` is the module's one seam that sees every completed outer hold, whoever took it.
        self.mutation_lock._record_timing = record
        self.thread.start()

    def finish(self) -> None:
        self.stop.set()
        self.thread.join(timeout=10)
        self.mutation_lock._record_timing = self._real

    def _probe(self) -> None:
        while not self.stop.is_set():
            with self.coordinator.hold(operation="catalogue timing probe", holder_kind="measurement"):
                pass
            self.stop.wait(PROBE_INTERVAL_SECONDS)

    def window(self, begin: float, end: float) -> dict:
        with self._lock:
            inside = [h for h in self.holds if begin <= h["at"] <= end]
        return summarise_holds(inside)


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(share * len(ordered)))]


def summarise_holds(holds: list[dict]) -> dict:
    probe = [h for h in holds if h["thread"] == "boundary-probe"]
    others = [h for h in holds if h["thread"] != "boundary-probe"]
    held = [h["hold_ms"] for h in holds]
    p99 = percentile(held, 0.99)
    return {
        "holds": len(holds),
        "probe_holds": len(probe),
        "hold_ms_p50": round(statistics.median(held), 3) if held else None,
        "hold_ms_p99": None if p99 is None else round(p99, 3),
        "hold_ms_max": round(max(held), 3) if held else None,
        "wait_ms_max": round(max((h["wait_ms"] for h in holds), default=0.0), 3) if holds else None,
        "other_holds": len(others),
        "other_hold_ms_max": round(max((h["hold_ms"] for h in others), default=0.0), 3) if others else None,
        "within_bound": None if p99 is None else p99 <= BOUND_MS,
    }


def timed(boundary: Boundary, work) -> dict:
    """Run `work` on this thread with the probe active; report its wall and CPU time and the holds inside it."""
    started_cpu = time.thread_time()
    begin = time.perf_counter()
    work()
    end = time.perf_counter()
    return {"seconds": round(end - begin, 3), "cpu_seconds": round(time.thread_time() - started_cpu, 3),
            "boundary": boundary.window(begin, end)}


@contextlib.contextmanager
def store_session(vault: Path):
    """The Records store's writer, bound to this thread as a serving reader finds it, with an owner's request scope."""
    from evermatter.collection_store import connection
    from evermatter.collection_store.preview import preview_store
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance.principal import library_scope, owner_principal, request_scope

    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle, library_scope():
        store = CollectionWriter(vault, handle)
        with request_scope(owner_principal()), preview_store(vault, handle):
            yield store


def write_pages(vault: Path, pages: int, notes: int, links: int) -> float:
    import hints_vault

    started = time.perf_counter()
    names = [{"term": invented_name(i), "category": "organisation"} for i in range(pages)]
    targets = hints_vault.write_entities(vault, names)
    sources = [hints_vault.write_source(vault, f"call-{n:03d}", [f"tag-{n % 10}"]) for n in range(max(1, min(notes, 50)))]
    link_targets = [targets[entry["term"]] for entry in names]
    for number in range(notes):
        chosen = [link_targets[(number * links + k) % pages] for k in range(links)]
        hints_vault.write_note(vault, f"note-{number:05d}", sources[number % len(sources)], chosen, number)
    return round(time.perf_counter() - started, 1)


def seed_records(vault: Path, store, rows: int) -> float:
    """One Records collection that declares the vocabulary, written through the real bulk upsert."""
    started = time.perf_counter()
    (vault / EVIDENCE).parent.mkdir(parents=True, exist_ok=True)
    (vault / EVIDENCE).write_text("---\ntype: evidence\n---\n\nInvented evidence for the vocabulary.\n", encoding="utf-8")
    store.create_collection(MANIFEST_REL, MANIFEST.format(cid=CID, title=TITLE), why="measure", scaffold=False)
    for start in range(0, rows, BATCH):
        guard = store.inspect_collection(CID)["lifecycle_guards"]["expected_container_hash"]
        batch = [{"item": {"term": f"{invented_name(n)} Vocabulary"}} for n in range(start, min(rows, start + BATCH))]
        store.bulk_upsert_records(CID, rows=batch, why="measure", source=EVIDENCE, expected_container_hash=guard)
    return round(time.perf_counter() - started, 1)


def upsert_row(store, term: str) -> None:
    guard = store.inspect_collection(CID)["lifecycle_guards"]["expected_container_hash"]
    store.bulk_upsert_records(CID, rows=[{"item": {"term": term}}], why="measure", source=EVIDENCE, expected_container_hash=guard)


def seed_freshness(vault: Path) -> int:
    """Make the vault's freshness scope live, as the file watcher does at boot, so `update` can patch."""
    from evermatter import freshness
    from evermatter.vault import walk_vault_md

    entries = [(str(path), freshness.stat_signature(path)) for path in walk_vault_md(vault)]
    freshness.seed(vault, "vault", entries)
    return len(entries)


def counting_rebuilds(catalogue):
    """Count calls to `catalogue.rebuild`: an `update` that calls it fell back to a full build."""
    calls = []
    real = catalogue.rebuild

    def counted(vault_root):
        calls.append(time.perf_counter())
        return real(vault_root)

    catalogue.rebuild = counted
    return calls, lambda: setattr(catalogue, "rebuild", real)


def measure(args: argparse.Namespace) -> dict:
    import hints_vault
    import product_arm

    from evermatter import speech_hints
    from evermatter import speech_hints_catalogue as catalogue

    # The run measures the catalogue at the load target with every layer on, including the shipped-off channel prior.
    product_arm._policy_patch({"layers": {layer: True for layer in speech_hints.HINT_LAYERS}}, section=("hints",))
    speech_hints.hints_policy.cache_clear()

    keep = bool(args.work_dir)
    root = Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="hints-catalogue-"))
    root.mkdir(parents=True, exist_ok=True)
    result: dict = {"entity_pages": args.pages, "notes": args.notes, "records_rows": args.rows,
                    "bound_ms": BOUND_MS, "phases": {}, "setup": {},
                    "row_event": "injected: the product emits none for a store row (see update_row_unreported)"}
    try:
        with hints_vault.isolated_vault(root) as vault, store_session(vault) as store:
            result["setup"]["pages_s"] = write_pages(vault, args.pages, args.notes, args.links)
            # The two row phases write one row each, and the store refuses a read above its 100,000-row
            # bound, so the seed writes only what keeps the collection at --rows while the updates run.
            result["setup"]["records_s"] = seed_records(vault, store, args.rows - 2)
            # The scope goes live before the graph is built, so the graph's checkpoint is the live one; a graph
            # built first reads as stale to the catalogue and its channel as unavailable.
            result["setup"]["live_files"] = seed_freshness(vault)
            started = time.perf_counter()
            hints_vault.rebuild_graph(vault)
            result["setup"]["graph_s"] = round(time.perf_counter() - started, 1)
            boundary = Boundary(vault)
            boundary.start()
            try:
                begin = time.perf_counter()
                time.sleep(args.idle_seconds)
                result["phases"]["idle"] = {"seconds": args.idle_seconds, "boundary": boundary.window(begin, time.perf_counter())}

                result["phases"]["full_build"] = timed(boundary, lambda: catalogue.rebuild(vault))
                doc = catalogue.load(vault)
                result["catalogue"] = {
                    "entities": len(doc["entities"]),
                    "vocabulary_terms": sum(len(v["terms"]) for v in doc["vocabularies"]),
                    # An unreadable vocabulary is the catalogue's own state for a collection it could not read.
                    "vocabularies": [{"terms": len(v["terms"]), "skipped": v["skipped"], "unreadable": bool(v.get("unreadable"))}
                                     for v in doc["vocabularies"]],
                    "snapshot_bytes": catalogue.snapshot_path(vault).stat().st_size,
                }
                if not doc["entities"] or not doc["vocabularies"]:
                    raise RuntimeError(f"the catalogue holds no entities or no vocabulary: {result['catalogue']}")

                calls, restore = counting_rebuilds(catalogue)
                try:
                    result["phases"]["update_page"] = update_phase(boundary, vault, calls, change_page, check_page)
                    # A row write the product reports nowhere: does the catalogue find it on its own?
                    result["phases"]["update_row_unreported"] = update_phase(
                        boundary, vault, calls,
                        lambda v: upsert_row(store, UNREPORTED_ROW_TERM),
                        lambda v, doc: has_term(doc, UNREPORTED_ROW_TERM), event=False)
                    upsert_row(store, ROW_TERM)
                    report_row_change(vault)
                    result["phases"]["update_row"] = update_phase(
                        boundary, vault, calls, lambda v: None, lambda v, doc: has_term(doc, ROW_TERM))
                    result["phases"]["update_note_link"] = update_phase(boundary, vault, calls, change_link, check_link)
                finally:
                    restore()
            finally:
                boundary.finish()
    finally:
        if not keep:
            import shutil

            shutil.rmtree(root, ignore_errors=True)
    return result


def update_phase(boundary: Boundary, vault: Path, calls: list, change, check, event: bool = True) -> dict:
    """Make one change, report it as the product reports it, then time the catalogue's `update`.

    A Markdown change is reported to freshness and then patched into the graph, as a write does before the
    maintainer's next poll; those two steps belong to the write path, so they run outside the timed window.
    `event=False` reports nothing: the change is one the product emits no event for.
    """
    from evermatter import freshness
    from evermatter import speech_hints_catalogue as catalogue
    from evermatter.epistemic_graph import EpistemicGraphIndex

    changed = change(vault)
    if changed is not None and event:
        freshness.on_files_changed(vault, changed=[changed])
    if changed is not None:
        EpistemicGraphIndex(vault).refresh_paths([changed])
    before = len(calls)
    phase = timed(boundary, lambda: catalogue.update(vault))
    phase["path"] = "full_build" if len(calls) > before else "incremental"
    phase["reached_catalogue"] = bool(check(vault, catalogue.load(vault)))
    return phase


def report_row_change(vault: Path) -> None:
    """Send the catalogue the path event a store row write never sends, so the section rebuild it costs can be timed.

    No collection-store code path reports a committed row to freshness, and a store collection has no manifest
    file to report, so the product leaves `update` blind to a row. A stray page under the collection's `Items`
    root classifies as a vocabulary change and rebuilds that section, which reads every row: the cost a
    reported row change would have. The result records this as an injected trigger.
    """
    from evermatter import freshness

    page = vault / TOUCH_REL
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: note\n---\n\nInvented page that stands for a reported row change.\n", encoding="utf-8")
    freshness.on_files_changed(vault, changed=[page])


# The three changes. Each returns the changed Markdown path (None when the change writes no file), and its
# check reads the published catalogue for the change.
PAGE_NAME = "Renamed Timing Entity"
ROW_TERM = "Timing Row Vocabulary Term"
UNREPORTED_ROW_TERM = "Unreported Row Vocabulary Term"
LINK_NOTE = "note-00000"
LINK_TARGET = "e00099"  # linked by no note until this change: note-00000 links the first --links pages


def change_page(vault: Path) -> Path:
    import hints_vault

    path = vault / hints_vault.ENTITY_DIR / "e00000.md"
    text = path.read_text(encoding="utf-8")
    first = json.loads(next(line for line in text.splitlines() if line.startswith("title: ")).removeprefix("title: "))
    path.write_text(text.replace(json.dumps(first, ensure_ascii=False), json.dumps(PAGE_NAME)).replace(f"# {first}", f"# {PAGE_NAME}"), encoding="utf-8")
    return path


def check_page(_vault: Path, doc: dict) -> bool:
    return any(entry["title"] == PAGE_NAME for entry in doc["entities"])


def has_term(doc: dict, wanted: str) -> bool:
    return any(term["term"] == wanted for vocabulary in doc["vocabularies"] for term in vocabulary["terms"])


def change_link(vault: Path) -> Path:
    import hints_vault

    path = vault / hints_vault.NOTE_DIR / f"{LINK_NOTE}.md"
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n") + f" [[{hints_vault.ENTITY_DIR}/{LINK_TARGET}]]\n", encoding="utf-8")
    return path


def check_link(_vault: Path, doc: dict) -> bool:
    return any(
        note["path"].endswith(f"{LINK_NOTE}.md")
        for entry in doc["entities"] if entry["path"].endswith(f"{LINK_TARGET}.md")
        for note in entry["notes"]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pages", type=int, default=5000, help="Entity pages (the load target: 5,000)")
    parser.add_argument("--rows", type=int, default=100000, help="rows in the vocabulary collection (the load target: 100,000)")
    parser.add_argument("--notes", type=int, default=1000, help="notes that cite a Source and link Entity pages")
    parser.add_argument("--links", type=int, default=5, help="Entity pages each note links")
    parser.add_argument("--idle-seconds", type=float, default=IDLE_SECONDS, help="the probe's baseline before the catalogue works")
    parser.add_argument("--work-dir", help="keep the invented vault here instead of a deleted temporary tree")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    if min(args.pages, args.notes, args.links) < 2 or args.rows < 2:
        parser.error("--pages, --notes and --links need at least 2, --rows at least 2")
    result = measure(args)
    Path(args.out).write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    for name, phase in result["phases"].items():
        boundary = phase["boundary"]
        print(f"{name:<18} {phase.get('seconds', 0):>9.3f} s  hold p99 {boundary['hold_ms_p99']} ms  max {boundary['hold_ms_max']} ms  "
              f"other holds {boundary['other_holds']}  {phase.get('path', '')}", file=sys.stderr)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
