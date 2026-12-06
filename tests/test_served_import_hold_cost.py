"""The served collection import's hold costs at the design store size, measured on a CI runner.

A dispatch of `latency-measurements.yml` on the measurement branch runs this module alone. Each run builds a
generated vault, migrates it to store mode, puts a 2,000-item file collection back on disk, and runs the
served import while it times the import's phases. It writes one JSON file per run into
`SERVED_IMPORT_MEASURE_DIR`. Without that variable the module skips, so no ordinary tier runs it.

The cases vary the transactions that the store holds before the 2,000-item import: a generated history
collection sorts first and imports first. `pages-20k` repeats the smallest case at the 20,000-page target.
The repeats interleave the cases, so a slow stretch of the runner does not land on one case.
"""

from __future__ import annotations

import functools
import json
import os
import platform
import random
import shutil
import sqlite3
import statistics
import threading
import time
import uuid
from pathlib import Path

import pytest
import test_vault_store_migration as migration_suite
from record_fixtures import _copy_fixture_at
from test_collection_store_legacy import _event, _rewrite
from test_collection_store_served_import import owner, serving
from test_collection_store_writer import CID, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import migrate_apply, vault  # noqa: F401

from exomem import maintenance_jobs, record_formats
from exomem import structured_collections as collections
from exomem.collection_store import (
    admission,
    authority,
    chain,
    connection,
    legacy_import,
    preflight,
    replica,
    served_import,
)

OUT = os.environ.get("SERVED_IMPORT_MEASURE_DIR")
pytestmark = [
    pytest.mark.skipif(not OUT, reason="a measurement: set SERVED_IMPORT_MEASURE_DIR to run it"),
    pytest.mark.timeout(3600),
]

#: Generated sizes per case. `rows` are existing items in markdown-log collections; `events` are the history's
#: transactions, which the store holds before the 2,000-item import; `cap_items` is that import's size.
CASES = {
    "history-0": {"pages": 2_000, "rows": 100_000, "events": 0, "cap_items": 2_000},
    "history-10k": {"pages": 2_000, "rows": 100_000, "events": 10_000, "cap_items": 2_000},
    "history-100k": {"pages": 2_000, "rows": 100_000, "events": 100_000, "cap_items": 2_000},
    "pages-20k": {"pages": 20_000, "rows": 100_000, "events": 0, "cap_items": 2_000},
    # Only when named in SERVED_IMPORT_MEASURE_CASES: a quick check of the module itself.
    "smoke": {"pages": 20, "rows": 50, "events": 40, "cap_items": 20},
}
SELECTED = os.environ.get("SERVED_IMPORT_MEASURE_CASES", "history-0,history-10k,history-100k,pages-20k").split(",")
REPEATS = int(os.environ.get("SERVED_IMPORT_MEASURE_REPEATS", "3"))
RUNS = [(case, repeat) for repeat in range(1, REPEATS + 1) for case in SELECTED]
#: off: no reads; paced: one read every quarter second; continuous: reads back to back.
READS = os.environ.get("SERVED_IMPORT_MEASURE_READS", "off")
#: A job that runs longer fails its run, so that one stuck run leaves the others their share of the CI job.
JOB_SECONDS = 1200

CAPS = "Knowledge Base/Records/Caps/_collection.md"
HISTORY = "Knowledge Base/Records/Archive/History/_collection.md"
GENERATED = "Knowledge Base/Notes/Generated"
BULK = "Knowledge Base/Records/Bulk"
# Filler text for generated pages and items; only its volume matters here.
WORDS = ("tide keeper harbour ledger signal north river stone lamp window chart rope anchor coast morning "
         "evening season record entry review draft field measure gauge winter summer bridge garden").split()


def _pages(root, count):
    rng = random.Random(7)
    folder = root / GENERATED
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(count):
        links = " ".join(f"[[page-{rng.randrange(count):05d}]]" for _ in range(6))
        paragraphs = "\n\n".join(" ".join(rng.choice(WORDS) for _ in range(48)) for _ in range(5))
        (folder / f"page-{number:05d}.md").write_text(
            f"---\ntitle: Page {number:05d}\ntype: note\n---\n# Page {number:05d}\n\n{paragraphs}\n\nSee {links}.\n")


def _log_collections(root, rows):
    """Markdown-log collections holding ``rows`` sessions in all, each log under the 2 MiB file cap."""
    template = (Path(__file__).with_name("fixtures") / "records/x3/_collection.md").read_text()
    per = 5_000  # a markdown log holds fewer than 10,000 headings
    for index in range(0, rows, per):
        count = min(per, rows - index)
        folder = root / f"{BULK}/B{index // per}"
        folder.mkdir(parents=True)
        text = template.replace("9ba8d1cf-d1e7-4309-95ae-cb28d7a6eea8", str(uuid.uuid5(uuid.NAMESPACE_URL, str(folder))))
        text = text.replace("title: X3 training sessions", f"title: Bulk {index // per}")
        text = text.replace("  source: Training Log.md\n", "  source: Log.md\n")
        text = text.replace("  archive: Historical Reps (undated).md\n", "")
        (folder / "_collection.md").write_text(text)
        lines = ["# Bulk log\n", "## Sessions (newest first)\n"]
        for number in range(count):
            day = time.strftime("%Y-%m-%d", time.gmtime(1_767_225_600 - number * 3600))
            lines.append(f"### {day} · S{index + number:06d}\n- Press | blue | {number % 30}\n")
        (folder / "Log.md").write_text("\n".join(lines))


def _caps(root, items):
    path = root / CAPS
    path.parent.mkdir(parents=True)
    path.write_text(manifest_text("records").replace(CID, str(uuid.uuid5(uuid.NAMESPACE_URL, CAPS)))
                    .replace("title: Work", "title: Caps"))
    manifest = collections.load_manifest(root, path)
    (path.parent / "Items").mkdir()
    rng = random.Random(11)
    for number in range(items):
        body = " ".join(rng.choice(WORDS) for _ in range(560))[:3600] + "\n"
        (path.parent / f"Items/item-{number:05d}.md").write_text(record_formats.render_markdown_item(
            manifest, {"title": f"Item {number:05d}", "count": number}, str(uuid.uuid4()), body))
    return sum(file.stat().st_size for file in path.parent.rglob("*") if file.is_file())


def _history(root, events):
    target = _copy_fixture_at("x3", root, "Archive/History")
    for name in ("X3 Push.md", "X3 Pull.md"):
        (target / name).unlink()
    path = target / "_collection.md"
    path.write_text(path.read_text().replace("9ba8d1cf-d1e7-4309-95ae-cb28d7a6eea8",
                                             str(uuid.uuid5(uuid.NAMESPACE_URL, HISTORY)))
                    .replace("title: X3 training sessions", "title: History"))
    # Transition ids are global across the store, so this history's ids start past every fixture's.
    offset = 0x500000
    path.write_text(record_formats.render_manifest_audit_head(
        path.read_text(), f"{offset + events:024x}", semantic_profile="records", reader_version=1))
    manifest = collections.load_manifest(root, path)
    archive = root / "Knowledge Base/_archive/logs"
    archive.mkdir(parents=True, exist_ok=True)
    per = 2_000  # events per archive segment, under the segment byte cap
    for segment in range((events + per - 1) // per):
        numbers = range(segment * per + 1, min(events, (segment + 1) * per) + 1)
        with (archive / f"log-{uuid.uuid5(uuid.NAMESPACE_URL, f'h{segment}').hex[:20]}.md").open("w") as file:
            for number in reversed(numbers):
                line = _event(manifest, offset + number)
                file.write((_rewrite(line, parent_id="baseline") if number == 1 else line) + "\n")


def _store_stats(root):
    path = connection.store_path(root)
    with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as db:
        # Table names from the store's own schema, not from input.
        count = {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                 for table in ("store_pages", "items", "txns", "collections")}
    wal = path.with_name(path.name + "-wal")
    return {**count, "store_bytes": path.stat().st_size, "wal_bytes": wal.stat().st_size if wal.exists() else 0}


class Run:
    """One run's record: its phases in the order that they ended, and the reads beside the import."""

    def __init__(self, case, repeat, sizes):
        self.case, self.repeat, self.sizes = case, repeat, sizes
        self.phases, self.reads = [], []
        self.completed = False

    def note(self, name, **values):
        if "end" in values:
            values["seconds"] = round(values["end"] - values["start"], 4)
        self.phases.append({"phase": name, **values})

    def timed(self, monkeypatch, module, name, label, *, keep=None):
        original = getattr(module, name)

        @functools.wraps(original)
        def wrapper(*args, **kwargs):
            started = time.monotonic()
            try:
                result = original(*args, **kwargs)
            except BaseException as error:
                self.note(label, start=started, end=time.monotonic(), error=repr(error)[:300])
                raise
            self.note(label, start=started, end=time.monotonic(), **(keep(result) if keep else {}))
            return result

        monkeypatch.setattr(module, name, wrapper)

    def summary(self):
        """The job's outcome and, per collection that it imported, its phases: every hold A attempt counted, and
        the chain checks inside each hold. The preview's captures and work after the job are left out; a job that
        never ended (`job` is None) keeps everything after the preview."""
        job = next((phase for phase in self.phases if phase["phase"] == "job"), None)
        preview = next((phase for phase in self.phases if phase["phase"] == "preview"), None)
        if preview is None:
            return {"job": None, "imports": [], "reads": self._read_stats([])}
        start, end = (job["start"], job["end"]) if job else (preview["end"], float("inf"))
        imports, windows, checks = [], [], []
        for phase in self.phases:
            if not start <= phase.get("start", -1) <= end:
                continue
            name = phase["phase"]
            if name == "capture":
                imports.append({"collection": phase.get("path"), "hold_a_attempts": 0})
            elif name == "verify_store_chain":
                checks.append(phase)
            elif imports and (name.startswith("hold_") or name in ("proof", "projection_ownership_scan")):
                imports[-1]["hold_a_attempts"] += name == "hold_a"
                imports[-1][name] = {key: phase[key] for key in ("seconds", "status", "error", "rows", "events")
                                     if key in phase}
                if name in ("hold_a", "hold_b"):
                    imports[-1][name]["window"] = (phase["start"], phase["end"])
                    windows.append((phase["start"], phase["end"]))
        for item in imports:
            for hold in ("hold_a", "hold_b"):
                if (window := item.get(hold, {}).pop("window", None)) is not None:
                    item[hold]["verify_store_chain_seconds"] = [
                        check["seconds"] for check in checks if window[0] <= check["start"] <= window[1]]
        return {"job": job and {key: job.get(key) for key in ("state", "error", "seconds", "collections")},
                "imports": imports, "reads": self._read_stats(windows)}

    def write(self):
        """One JSON file for this run, also for a run that failed: its phases up to the failure stay readable."""
        environment = {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                       "machine": platform.machine(), "cpus": os.cpu_count(), "commit": os.environ.get("GITHUB_SHA"),
                       "runner_os": os.environ.get("RUNNER_OS"), "reads": READS}
        out = Path(OUT)
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{self.case}-r{self.repeat}.json").write_text(json.dumps({
            "case": self.case, "repeat": self.repeat, "completed": self.completed, "sizes": self.sizes,
            "environment": environment, "summary": self.summary(), "phases": self.phases, "reads": self.reads},
            indent=1, default=str))

    def _read_stats(self, holds):
        def stats(rows):
            values = sorted(row["seconds"] for row in rows)
            if not values:
                return {"n": 0}
            p95 = values[min(len(values) - 1, int(round(0.95 * (len(values) - 1))))]
            return {"n": len(values), "p50": round(statistics.median(values), 4), "p95": round(p95, 4),
                    "max": round(values[-1], 4)}

        def held(row):
            return any(row["start"] < end and row["start"] + row["seconds"] > start for start, end in holds)

        result = {"errors": [row for row in self.reads if row["error"]][:20]}
        for kind in ("page", "query"):
            rows = [row for row in self.reads if row["kind"] == kind and not row["error"]]
            result[kind] = {"outside_holds": stats([row for row in rows if not held(row)]),
                            "during_holds": stats([row for row in rows if held(row)])}
        return result


@pytest.fixture
def run(request, monkeypatch, tmp_path):
    """The run's record, with its case's generated content and its file collections set aside; afterwards its
    vault is removed, so that a dozen runs fit on the runner's disk."""
    case, repeat = request.node.callspec.params["selected"]
    sizes = CASES[case]
    record = Run(case, repeat, sizes)
    kept = tmp_path / "aside"
    mine = (CAPS, HISTORY) if sizes["events"] else (CAPS,)
    build = migration_suite.legacy_vault
    indexes = migration_suite.build_indexes

    def generated(root, **keywords):
        started = time.monotonic()
        built = build(root, **keywords)
        _pages(built, sizes["pages"])
        _log_collections(built, sizes["rows"])
        record.note("caps_built", items=sizes["cap_items"], bytes=_caps(built, sizes["cap_items"]))
        if sizes["events"]:
            _history(built, sizes["events"])
        for path in mine:
            (kept / Path(path).parent).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(built / Path(path).parent, kept / Path(path).parent)
        record.note("legacy_built", start=started, end=time.monotonic())
        return built

    def timed_indexes(root):
        started = time.monotonic()
        indexes(root)
        record.note("indexes_built", start=started, end=time.monotonic())

    monkeypatch.setattr(migration_suite, "legacy_vault", generated)
    monkeypatch.setattr(migration_suite, "build_indexes", timed_indexes)
    record.kept, record.mine = kept, mine
    yield record
    try:
        record.write()
    finally:
        # Only the contents: an empty tmp_path keeps its name taken, and the next run's vault gets a new path,
        # since process-wide caches (such as the receipt connections) key on the vault's path.
        for child in tmp_path.iterdir():
            shutil.rmtree(child, ignore_errors=True)


def _reader(root, record, stop):
    number, pace = 0, 0.25 if READS == "paced" else 0.0
    query = f"{BULK}/B0/_collection.md"
    while not stop.is_set():
        number += 1
        page = f"{GENERATED}/page-{number % record.sizes['pages']:05d}.md"
        for kind, call in (("page", functools.partial(owner, root, "read_memory", path=page)),
                           ("query", lambda: owner(root, "record_memory", action="query", collection=query,
                                                   limit=20))):
            begun = time.monotonic()
            try:
                call()
                error = None
            except Exception as failure:  # noqa: BLE001 - a refused read is a measured outcome
                error = repr(failure)[:200]
            record.reads.append({"kind": kind, "start": begun, "seconds": time.monotonic() - begun, "error": error})
            if pace:
                stop.wait(pace)


@pytest.mark.parametrize("selected", RUNS, ids=[f"{case}-r{repeat}" for case, repeat in RUNS])
def test_served_import_hold_cost(selected, run, vault, monkeypatch):  # noqa: F811
    started = time.monotonic()
    assert migrate_apply(vault) == 0
    run.note("store_mode_migrated", start=started, end=time.monotonic(), **_store_stats(vault))
    for path in run.mine:
        shutil.move(run.kept / Path(path).parent, vault / Path(path).parent)
    run.timed(monkeypatch, preflight, "capture_collection", "capture", keep=lambda captured: {
        "path": captured.manifest.path})
    run.timed(monkeypatch, served_import, "_staged", "proof")
    run.timed(monkeypatch, served_import, "_hold_a", "hold_a", keep=lambda result: {
        "rows": result["rows"], "events": result["legacy_events"]})
    run.timed(monkeypatch, served_import, "_finish_in_hold", "hold_b", keep=lambda result: {
        "status": result["status"]})
    run.timed(monkeypatch, served_import, "_record_gaps", "hold_b_gaps")
    run.timed(monkeypatch, admission, "_resume_locked", "hold_b_resume", keep=lambda result: {
        "status": result["status"]})
    run.timed(monkeypatch, replica, "publish_replica", "hold_b_replica_copy", keep=lambda result: {
        "status": result.status})
    run.timed(monkeypatch, admission, "_install_marker", "hold_b_marker")
    run.timed(monkeypatch, admission, "_upgrade_marker", "hold_b_upgrade_marker")
    run.timed(monkeypatch, authority, "require_projection_ownership", "projection_ownership_scan")
    run.timed(monkeypatch, chain, "verify_store_chain", "verify_store_chain")
    run.timed(monkeypatch, legacy_import, "require_retained", "retained_check")
    with serving(vault):
        stop = threading.Event()
        thread = threading.Thread(target=_reader, args=(vault, run, stop), daemon=True)
        if READS != "off":
            thread.start()
        try:
            begun = time.monotonic()
            preview = owner(vault, "maintain_memory", mode=served_import.MODE, dry_run=True)
            run.note("preview", start=begun, end=time.monotonic(), rows=[
                (row["path"], row.get("status"), row.get("rows"), row.get("legacy_events"))
                for row in preview["collections"] if row["path"] in run.mine])
            begun = time.monotonic()
            run_id = owner(vault, "maintain_memory", mode=served_import.MODE, dry_run=False,
                           plan_id=preview["plan_id"], why="measure")["run_id"]
            deadline = begun + JOB_SECONDS
            while (job := owner(vault, "maintain_memory", mode=maintenance_jobs.MODE_STATUS, run_id=run_id))[
                    "state"] == maintenance_jobs.RUNNING:
                assert time.monotonic() < deadline, f"the import job did not end within {JOB_SECONDS} s"
                time.sleep(0.5)
            rows = ((job.get("receipt") or {}).get("result") or {}).get("collections", [])
            run.note("job", start=begun, end=time.monotonic(), state=job["state"], error=job.get("error_code"),
                     collections=[{key: row.get(key) for key in ("path", "status", "rows", "legacy_events", "blocker")}
                                  for row in rows])
        finally:
            stop.set()
            if thread.is_alive():
                thread.join(60)
    run.note("final", **_store_stats(vault))
    run.completed = True
