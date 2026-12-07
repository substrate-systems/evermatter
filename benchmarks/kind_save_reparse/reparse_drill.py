"""Reads and saves while a kind or label save re-parses the pages it reaches (store mode, 20,000 pages).

OpenSpec promote-vocabulary-with-domain-registers, tasks 3.4 and 3.5. A save of the semantic-language
registry changes its content hash. In a store-mode vault the registry overlay is a store page. A save
that changes more than kind or label heading data records a new overlay revision, and the store thread
derives every stored page again, one bounded batch per tick (`vault_store.rederive`,
`StoreServer._registry_tick`). A kind or label save starts no such pass: the next corpus build
re-parses only the pages whose stored headings spell a changed form (`semantic_contract._HeadingReuse`).

This drill drives the real served path, not a mock: the migration suite's store-mode vault, the
service's own store thread and projector (`writer_lease.start_server_lifecycle`,
`projector.Projector.start`), and the public commands through `writer_lease.invoke_command` as the
owner. A background reader (`ask_memory`, `read_memory`) and a background saver (`remember`) run at a
fixed pace in five arms over one vault: a baseline, a kind save, a baseline, a label save and a
baseline. Each save of the registry previews the headings it takes over and then commits with the
preview token. A save arm lasts until `vault_store.mode.status` reports the registry `current` again,
and at least as long as the baseline, so that a re-parse that a read starts falls inside it. Before
each arm a settle with no load runs at least as long as one arm, and the drill polls what the store
thread and the deferred index queue still hold, so that a baseline after a save shows whether work
the save left behind still slows calls. The drill counts the pages that the store pass derives and the
generated pages that a corpus build re-parses with the vault's registry.

Excluded on purpose: embeddings, media extraction and the file watcher stay off, as in
`benchmarks/mcp-read-latency`, so the measurement is the parse and derivation cost alone.

Run `python benchmarks/kind_save_reparse/reparse_drill.py` from a checkout with the dev environment.
The README names the settings. It prints one `REPARSE_DRILL` JSON line per arm and one verdict line.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests"))

import pytest  # noqa: E402
from test_managed_collections_migration import coordinator_url  # noqa: E402, F401
from test_vault_store_browse_drill import HUB, drill_page  # noqa: E402
from test_vault_store_migration import vault  # noqa: E402, F401
from test_vault_store_read_write import stored  # noqa: E402, F401
from test_vault_store_served import call, store_thread  # noqa: E402

from evermatter import (  # noqa: E402
    index_sync,
    request_latency_contract,
    semantic_contract,
    semantic_language_registry,
    semantic_units,
)
from evermatter.collection_store import connection  # noqa: E402
from evermatter.collection_store import runtime as store_runtime  # noqa: E402
from evermatter.collection_store.writer import CollectionWriter  # noqa: E402
from evermatter.vault_store import derive, projector, rederive, write  # noqa: E402
from evermatter.vault_store import mode as store_mode  # noqa: E402

ENABLE = "EVERMATTER_REPARSE_DRILL"


def say(line: str) -> None:
    """Print to the process's own stdout: the `vault` fixture's `capsys` holds `sys.stdout` until the end."""
    print(line, file=sys.__stdout__, flush=True)


def setting(name: str, default: float) -> float:
    return float(os.environ.get(f"{ENABLE}_{name}", default))


PAGES = int(setting("PAGES", 20_000))
#: The baseline arm's length, the cap on each re-parse arm (seconds), and the pace of the two loops.
BASELINE_SECONDS = setting("BASELINE_SECONDS", 90)
ARM_CAP_SECONDS = setting("ARM_CAP_SECONDS", 900)
READ_PAUSE = setting("READ_PAUSE", 0.1)
SAVE_PAUSE = setting("SAVE_PAUSE", 0.5)
MAX_SAMPLES = int(setting("MAX_SAMPLES", 3000))
#: How long a save arm waits for the store pass to start before it reads the save as starting none.
REBUILDING_PROBE_SECONDS = setting("REBUILDING_PROBE_SECONDS", 10)
#: The quiet time before each arm: at least this long, and at least as long as the longest arm so far.
SETTLE_SECONDS = setting("SETTLE_SECONDS", BASELINE_SECONDS)
#: How often a settle reads what the service still holds.
POLL_SECONDS = setting("POLL_SECONDS", 1)
#: The longest wait for the projector and the store thread to finish the generated vault's setup.
SETUP_DRAIN_CAP_SECONDS = setting("SETUP_DRAIN_CAP_SECONDS", 1800)

LATENCY_CONTRACT = request_latency_contract.load_contract()
SAVE_BAR = LATENCY_CONTRACT.bar("ordinary-write-warm")
READ_BAR = LATENCY_CONTRACT.bar("store-load-caller-later-read")

SHIPPED_HEADINGS = ("Evidence", "Decision", "Risk", "Finding", "Result")
#: The spellings that the registry saves take over; each is a plain `##` heading before its save.
#: A kind's `heading_aliases` capture headings; its `aliases` name the kind in a row and capture none.
KIND_HEADING, LABEL_HEADING = "Background", "Beleg"
HEADING_CADENCE = {KIND_HEADING: 4, LABEL_HEADING: 5}
KIND_SAVE = {"upsert": {"briefing": {
    "description": "Why a meeting happened", "attributes": {"heading_aliases": [KIND_HEADING]},
}}}
LABEL_SAVE = {"upsert": {"evidence": {"attributes": {"labels": {"en": "Evidence", "de": LABEL_HEADING}}}}}


def rich_page(index: int) -> tuple[str, bytes]:
    """The load drill's page with realistic rich sections added: one under a shipped kind, and
    some under `Background`, `Beleg` and `Rationale`. The saves take over the first two."""
    path, body = drill_page(index)
    heading = SHIPPED_HEADINGS[index % len(SHIPPED_HEADINGS)]
    sections = [(heading, f"The harbour log {index} records the lantern burning.")]
    if index % HEADING_CADENCE[KIND_HEADING] == 0:
        sections.append((KIND_HEADING, f"Why lantern {index} was lit."))
    if index % HEADING_CADENCE[LABEL_HEADING] == 0:
        sections.append((LABEL_HEADING, f"Lantern {index} was seen from the pier."))
    if index % 6 == 0:
        sections.append(("Rationale", f"Why lantern {index} stays lit."))
    extra = "".join(
        f"\n## {name}\n- id: {name.lower()}-{index}\n- category: finding\n\n{text}\n" for name, text in sections
    )
    return path, body + extra.encode()


def commit_pages(root: Path) -> None:
    """Commit the generated vault through the store writer, as the browse drill does."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        writer = CollectionWriter(root, handle)
        hub = write.PagePut(HUB, b"---\ntitle: Lantern Hub\ntype: note\n---\n# Lantern Hub\n")
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "drill", puts=(hub,)))
        for start in range(0, PAGES, 200):
            puts = tuple(write.PagePut(*rich_page(i)) for i in range(start, min(PAGES, start + 200)))
            write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "drill", puts=puts))


def percentile(values: list[float], q: int) -> float | None:
    """Nearest-rank percentile; None for no samples, never 0."""
    if not values:
        return None
    ordered = sorted(values)
    rank = -(-len(ordered) * q // 100)
    return ordered[max(0, min(len(ordered) - 1, rank - 1))]


class Reparses:
    """Every page that the store pass derives, and every generated page that a corpus build parses
    with a registry other than the shipped one, each with the time it happened."""

    def __init__(self) -> None:
        paths = tuple(drill_page(index)[0] for index in range(PAGES))
        self.generated = frozenset(paths)
        self.required = {heading: frozenset(paths[::cadence]) for heading, cadence in HEADING_CADENCE.items()}
        self.shipped = semantic_language_registry.core_registry().content_hash
        self.passes: list[tuple[float, int]] = []
        self.parses: list[tuple[float, str, str]] = []
        self._lock = threading.Lock()

    def install(self, patch: pytest.MonkeyPatch) -> None:
        rederive_pages, parse = derive.rederive_pages, semantic_units.parse_semantic_units

        def counted_pass(tx, root, paths, *args, **kwargs):
            paths = list(paths)
            result = rederive_pages(tx, root, paths, *args, **kwargs)
            with self._lock:
                self.passes.append((time.monotonic(), len(paths)))
            return result

        def counted_parse(*args, **kwargs):
            language = kwargs.get("language_registry")
            language = getattr(language, "registry", language)
            path = kwargs.get("path")
            digest = getattr(language, "content_hash", self.shipped)
            result = parse(*args, **kwargs)
            if path in self.generated and digest != self.shipped:
                with self._lock:
                    self.parses.append((time.monotonic(), path, digest))
            return result

        patch.setattr(derive, "rederive_pages", counted_pass)
        patch.setattr(semantic_units, "parse_semantic_units", counted_parse)

    def window(self, start: float, end: float, *, digest: str | None = None, heading: str | None = None) -> dict:
        """Completed parses in the window, scoped to the saved registry when an arm saved one."""
        with self._lock:
            passes = [row for row in self.passes if start <= row[0] <= end]
            parses = [row for row in self.parses if start <= row[0] <= end and (digest is None or row[2] == digest)]
        last = max((row[0] for row in parses), default=None)
        found = {path for _at, path, _digest in parses}
        required = self.required.get(heading) if heading is not None else None
        return {
            "store_pass_pages": sum(count for _at, count in passes),
            "corpus_reparses": len(parses),
            "corpus_reparsed_pages": len(found),
            "expected_pages": len(required) if required is not None else None,
            "missing_pages": len(required - found) if required is not None else None,
            "outside_expected_pages": len(found - required) if required is not None else None,
            "last_reparse_after_seconds": last - start if last is not None else None,
        }


class Load:
    """A reader and a saver thread at a fixed pace; every call is kept with its outcome."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.samples: list[tuple[str, float, float, str]] = []  # series, start, ms, outcome
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads = [
            threading.Thread(target=self._reads, daemon=True),
            threading.Thread(target=self._saves, daemon=True),
        ]
        self._serial = 0
        #: The first notice that each series answered with, so the report can say what it was.
        self.notices: dict[str, str] = {}

    def __enter__(self) -> Load:
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(60)

    def _time(self, series: str, work) -> None:
        started = time.monotonic()
        try:
            result = work()
            outcome = "notice" if isinstance(result, dict) and "notice" in result else "ok"
            if outcome == "notice":
                self.notices.setdefault(series, json.dumps(result["notice"], default=str)[:400])
        except Exception as error:  # noqa: BLE001 - a failed call is a sample, never dropped
            outcome = f"error:{getattr(error, 'code', type(error).__name__)}"
        ms = (time.monotonic() - started) * 1000
        with self._lock:
            if sum(1 for row in self.samples if row[0] == series) < MAX_SAMPLES:
                self.samples.append((series, started, ms, outcome))

    def _reads(self) -> None:
        turn = 0
        while not self._stop.wait(READ_PAUSE):
            turn += 1
            if turn % 2:
                self._time("search", lambda: call(self.root, "ask_memory", query="lantern harbour"))
            else:
                page = drill_page((turn * 7919) % PAGES)[0]
                self._time("read", lambda page=page: call(self.root, "read_memory", path=page))

    def _saves(self) -> None:
        while not self._stop.wait(SAVE_PAUSE):
            self._serial += 1
            body = {
                "title": f"Drill census {self._serial} {time.time_ns()}",
                "status": "draft",
                "summary": "A census finding.",
                "content": "## Observations\n\n- [finding] The lantern count grew near [[Lantern Hub]].\n",
            }
            self._time("save", lambda body=body: call(self.root, "remember", **body))

    def window(self, start: float, end: float, *, overlapping: bool = False) -> dict[str, dict]:
        """Each series' completed calls and outcomes, inside or overlapping the window."""
        report: dict[str, dict] = {}
        with self._lock:
            rows = list(self.samples)
        for series in ("search", "read", "save"):
            inside = []
            for row in rows:
                name, began, elapsed_ms, _outcome = row
                if name != series or began > end:
                    continue
                finished = began + elapsed_ms / 1000
                if finished < start or (not overlapping and (began < start or finished > end)):
                    continue
                inside.append(row)
            times = [row[2] for row in inside]
            failed: dict[str, int] = {}
            for row in inside:
                if row[3] != "ok":
                    failed[row[3]] = failed.get(row[3], 0) + 1
            report[series] = {
                "n": len(inside),
                **{f"p{q}_ms": round(percentile(times, q), 1) if times else None for q in (25, 50, 75, 95)},
                "not_ok": failed,
            }
        return report


def save_registry(root: Path, proposal: dict) -> dict:
    """The owner's save: preview what the new spelling takes over, then commit with the token."""

    def flat(result: dict) -> dict:
        diagnostics = result.get("diagnostics", {})
        return {**result, **diagnostics, **diagnostics.get("leaf_result", {})}

    current = call(root, "schema_memory", operation="inspect", subject="kinds")
    arguments = {"operation": "save", "subject": "kinds", "proposal": proposal,
                 "expected_hash": current["content_hash"], "why": "re-parse drill",
                 "response_detail": "full"}
    began = time.monotonic()
    preview = flat(call(root, "schema_memory", **arguments))
    previewed_ms = (time.monotonic() - began) * 1000
    assert preview.get("state") == "takeover_preview", preview
    began = time.monotonic()
    saved = flat(call(root, "schema_memory", **arguments, review=preview["review_token"]))
    committed_ms = (time.monotonic() - began) * 1000
    assert saved.get("saved") is not None and saved.get("valid") is True, sorted(saved)
    return {"preview_ms": round(previewed_ms, 1), "commit_ms": round(committed_ms, 1),
            "content_hash": saved["saved"]["content_hash"],
            "takeover": [(row["spelling"], row["headings"], row["pages"]) for row in preview["takeover"]]}


def registry_state(root: Path) -> str:
    return store_mode.status(root)["registry"]


def await_state(root: Path, wanted: str, seconds: float) -> float | None:
    """Seconds until the registry reports `wanted`, or None when it does not within `seconds`."""
    began = time.monotonic()
    while registry_state(root) != wanted:
        if time.monotonic() - began > seconds:
            return None
        time.sleep(0.25)
    return time.monotonic() - began


def backlog(root: Path) -> dict:
    """What the store thread and the deferred index queue hold now, from the service's own status reads.

    `vault_store.mode.status` gives the store thread's figures and `index_sync.deferred_work_status` the
    durable index work that maintenance drains. A figure that cannot be read is "unknown" or None, never 0.
    """
    store = store_mode.status(root)
    deferred = index_sync.deferred_work_status(root)
    server = store_runtime._SERVERS.get(root.resolve())
    anchors = store.get("unit_anchors")
    drain = deferred["semantic_execution"]
    store_thread_busy = store_mode.UNKNOWN
    if server is not None:
        with server._condition:
            store_thread_busy = (
                server._running is not None or server._maintenance_running or server._deriving or bool(server._requests)
            )
    return {
        "registry": store.get("registry", store_mode.UNKNOWN),
        "derived_pending": store.get("derived_pending", store_mode.UNKNOWN),
        "derived_failed": store.get("derived_failed", store_mode.UNKNOWN),
        "queued_projections": store.get("queued_projections", store_mode.UNKNOWN),
        "anchor_requests": anchors.get("pending", store_mode.UNKNOWN) if isinstance(anchors, dict) else store_mode.UNKNOWN,
        "store_thread_busy": store_thread_busy,
        "semantic_upserts": deferred["semantic_upserts"].get("count"),
        "full_upserts": deferred["full_upserts"].get("count"),
        "semantic_drain_busy": bool(drain.get("bulk_active") or drain.get("small_active")),
    }


def outstanding(now: dict, quiet: dict) -> dict:
    """The figures of `now` that hold more than `quiet`, the vault's settled state; an unknown one counts."""
    held = {}
    for name, value in now.items():
        if name == "registry":
            done = value == rederive.CURRENT
        elif isinstance(value, bool) or isinstance(quiet.get(name), bool):
            done = value is False
        else:
            floor = quiet.get(name) if isinstance(quiet.get(name), int) else 0
            done = isinstance(value, int) and value <= floor
        if not done:
            held[name] = value
    return held


def await_setup_drained(root: Path, cap: float) -> float | None:
    """Seconds until the store holds no queued projection or pending derivation, None past `cap`.

    The projector writes every generated page to disk after setup; a baseline measured beside that
    would make every later arm look faster than it is.
    """
    began = time.monotonic()
    while True:
        now = backlog(root)
        if now["registry"] == rederive.CURRENT and now["queued_projections"] == 0 and now["derived_pending"] == 0:
            return round(time.monotonic() - began, 1)
        if time.monotonic() - began > cap:
            return None
        time.sleep(POLL_SECONDS)


def settle(root: Path, seconds: float, quiet: dict | None) -> dict:
    """Wait `seconds` with no load, reading what the service still holds every `POLL_SECONDS`.

    With no `quiet` state yet, this is the first settle, and its last reading becomes that state.
    Otherwise it reports what was held beyond `quiet` at its start and end, and when it first held nothing.
    """
    began = time.monotonic()
    first = backlog(root)
    drained = None if quiet is None or outstanding(first, quiet) else 0.0
    while time.monotonic() - began < seconds:
        time.sleep(POLL_SECONDS)
        if quiet is not None and drained is None and not outstanding(backlog(root), quiet):
            drained = round(time.monotonic() - began, 1)
    last = backlog(root)
    if quiet is None:
        return {"seconds": round(time.monotonic() - began, 1), "quiet_state": last}
    return {
        "seconds": round(time.monotonic() - began, 1),
        "held_at_start": outstanding(first, quiet),
        "drained_after_seconds": drained,
        "held_at_end": outstanding(last, quiet),
    }


def run_arm(root: Path, name: str, proposal: dict | None, heading: str | None, reparses: Reparses, quiet: dict) -> dict:
    """One loaded arm: a baseline, or a registry save and the wait for its re-parse.

    The load stops at the cap. An unfinished re-parse then runs on alone, so the next arm starts on a
    settled registry, and `finished_after_load_stopped_seconds` says how long it took.
    """
    assert registry_state(root) == rederive.CURRENT, "an arm starts on a settled registry"
    arm: dict = {"arm": name}
    reparse_end = None
    with Load(root) as load:
        if proposal is None:
            start = time.monotonic()
            time.sleep(BASELINE_SECONDS)
            end = time.monotonic()
        else:
            time.sleep(5)  # the load is steady before the save
            start = time.monotonic()
            arm["registry_save"] = save_registry(root, proposal)
            published = time.monotonic()
            arm["held_after_save"] = outstanding(backlog(root), quiet)
            arm["rebuilding_seen"] = (
                await_state(root, rederive.REBUILDING, REBUILDING_PROBE_SECONDS) is not None
            )
            finished = await_state(root, rederive.CURRENT, ARM_CAP_SECONDS)
            current = time.monotonic()
            if finished is not None and current - start < BASELINE_SECONDS:
                # A save that starts no store pass re-parses when a read builds the corpus.
                time.sleep(BASELINE_SECONDS - (current - start))
            end = time.monotonic()
            arm["capped_at_seconds"] = None if finished is not None else ARM_CAP_SECONDS
            counted = reparses.window(start, end, digest=arm["registry_save"]["content_hash"], heading=heading)
            arm["reparsed"] = counted
            # The latency window includes reaching publication, even when the last parse was prepared earlier.
            ends = [published - start, current - start if arm["rebuilding_seen"] else 0.0,
                    counted["last_reparse_after_seconds"] or 0.0]
            reparsed = counted["missing_pages"] == 0
            if finished is not None and reparsed:
                reparse_end = start + max(ends)
            arm["reparse_seconds"] = round(reparse_end - start, 1) if reparse_end is not None else None
            arm["reparse_deferred"] = finished is not None and not reparsed
        arm["window_seconds"] = round(end - start, 1)
        arm.setdefault("reparsed", reparses.window(start, end))
    arm["latency"] = load.window(start, end)
    if reparse_end is not None:
        arm["reparse_latency"] = load.window(start, reparse_end, overlapping=True)
    arm["notices"] = load.notices
    if registry_state(root) != rederive.CURRENT:
        alone = await_state(root, rederive.CURRENT, ARM_CAP_SECONDS)
        arm["finished_after_load_stopped_seconds"] = round(alone, 1) if alone is not None else None
    return arm


def _compare(bar: request_latency_contract.LatencyBar, *samples: dict) -> bool | None:
    threshold = bar.threshold_ms
    key = f"p{int(bar.percentile)}_ms"
    if threshold is None or any(sample["n"] < bar.min_samples or sample[key] is None for sample in samples):
        return None
    observed = max(sample[key] for sample in samples)
    return observed < threshold if bar.comparison == "<" else observed <= threshold


def verdict(arms: list[dict]) -> dict:
    """Each arm against the two budgets, and each later baseline against the first.

    A later baseline is back when every series' p50 is at most the first baseline's p75, the top of
    its interquartile spread. A settle drained when what the save left behind was gone before it
    ended. None is unknown, never a pass.
    """
    first = arms[0]["latency"]
    out = {}
    for index, arm in enumerate(arms):
        observed_reparse = "registry_save" in arm and arm["reparse_seconds"] is not None
        covered = "registry_save" not in arm or observed_reparse
        latency = arm.get("reparse_latency", arm["latency"])
        row = {
            "read_p50_within_budget": _compare(READ_BAR, latency["search"], latency["read"]) if covered else None,
            "save_p95_within_budget": _compare(SAVE_BAR, latency["save"]) if covered else None,
        }
        if "registry_save" in arm:
            row["reparse_observed_and_finished"] = observed_reparse
            row["only_affected_pages_reparsed"] = (
                arm["reparsed"]["outside_expected_pages"] == 0 if observed_reparse else None
            )
        if index > 0 and "registry_save" in arms[index - 1]:
            row["settle_drained"] = arm["settle"]["drained_after_seconds"] is not None
            row["back_within_first_baseline_spread"] = {
                series: (
                    arm["latency"][series]["p50_ms"] <= first[series]["p75_ms"]
                    if None not in (arm["latency"][series]["p50_ms"], first[series]["p75_ms"]) else None
                )
                for series in ("search", "read", "save")
            }
        out[arm["arm"]] = row
    return out


@pytest.mark.skipif(not os.environ.get(ENABLE), reason="Explicit drill: python reparse_drill.py")
@pytest.mark.timeout(10_800)
def test_reads_and_saves_during_a_registry_reparse(stored, monkeypatch):  # noqa: F811
    began = time.monotonic()
    commit_pages(stored)
    say(f"REPARSE_DRILL setup pages={PAGES} seconds={time.monotonic() - began:.0f}")
    # The service keeps the corpus between builds; the suite's default of rebuilding it on every
    # read would hide the re-parse that a kind save leaves to the next build.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    semantic_contract.reset_corpus_context_cache()
    reparses = Reparses()
    reparses.install(monkeypatch)
    with store_thread(stored):
        worker = projector.Projector(stored)
        worker.start()
        try:
            assert await_state(stored, rederive.CURRENT, 600) is not None, "the vault settles first"
            call(stored, "ask_memory", query="lantern harbour")
            # Search and an ordinary save warm different parts of the corpus cache.
            # Put neither first-use cost in a warm interleaved comparison.
            call(
                stored, "remember", title="Harbour drill warm-up", status="draft", summary="The lantern is lit.",
                content="## Observations\n\n- [finding] The lantern is lit.",
            )
            plan = (
                ("baseline-1", None, None),
                ("kind-save", KIND_SAVE, KIND_HEADING),
                ("baseline-2", None, None),
                ("label-save", LABEL_SAVE, LABEL_HEADING),
                ("baseline-3", None, None),
            )
            drained = await_setup_drained(stored, SETUP_DRAIN_CAP_SECONDS)
            first = {"setup_drained_after_seconds": drained, **settle(stored, SETTLE_SECONDS, None)}
            quiet = first["quiet_state"]
            say("REPARSE_DRILL settle " + json.dumps(first, sort_keys=True))
            arms: list[dict] = []
            for name, proposal, heading in plan:
                quieted = None
                if arms:
                    # What the arm before left behind drains here, with no load, before this arm measures.
                    longest = max(arm["window_seconds"] for arm in arms)
                    quieted = settle(stored, max(SETTLE_SECONDS, longest), quiet)
                arm = run_arm(stored, name, proposal, heading, reparses, quiet)
                if quieted is not None:
                    arm["settle"] = quieted
                arms.append(arm)
                say("REPARSE_DRILL " + json.dumps(arm, sort_keys=True))
        finally:
            worker.stop()
    budgets = {"save_p95_ms": SAVE_BAR.threshold_ms, "read_p50_ms": READ_BAR.threshold_ms}
    say("REPARSE_DRILL verdict " + json.dumps(
        {"pages": PAGES, "budgets": budgets, "arms": verdict(arms)}, sort_keys=True))


if __name__ == "__main__":
    os.environ.setdefault(ENABLE, "1")
    sys.exit(pytest.main([
        str(Path(__file__)), "-s", "-q", "-p", "no:cacheprovider", "-p", "conftest",
        "--rootdir", str(REPO), "-c", str(REPO / "pyproject.toml"), "-o", "python_files=*.py",
    ]))
