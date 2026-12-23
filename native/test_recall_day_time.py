"""Times of the day parts on invented rows: how much each part adds to a recall. It measures and compares nothing."""

from __future__ import annotations

import asyncio
import cProfile
import datetime as dt
import io
import json
import os
import pstats
import re
import statistics
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_recall_day_parity as day
import test_recall_parity as harness
from test_recall_parity import (  # noqa: F401
    built_engine,
    coordinator_url,
    engine,
    packets,
    release,
    runtime_dir,
    vault_root,
)
from test_search_parity import serving

from evermatter import read_engine_recall_day as worker
from evermatter import semantic_contract
from evermatter.collection_store import capability, connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import owner_principal, request_scope

pytestmark = pytest.mark.timeout(1500)
ROWS, PLANS = int(os.environ.get("ROWS", 10_000)), int(os.environ.get("PLANS", 2_500))
EVIDENCE = "Knowledge Base/Evidence/import-a.md"


def _fill(root: Path) -> None:
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle, request_scope(owner_principal()):
        store = CollectionWriter(root, handle)
        for ledger, cited, make in (
            (day.TAB, day.MARA, lambda n: {"amount": None if n % 100 == 7 else n % 97 - 40, "status": ("settled", "provisional")[n % 3 == 0],
                                           "day": f"20{20 + n % 7}-{1 + n % 12:02}-{1 + n % 28:02}", "note": f"entry {n}"}),
            (day.SLIPS, day.IVEL, lambda n: {"share": ((n % 9700) - 4000) / 100, "paid": n % 3 == 0,
                                             "at": f"20{20 + n % 7}-{1 + n % 12:02}-{1 + n % 28:02}T10:00:00Z"}),
        ):
            guard = store.inspect_collection(ledger)["lifecycle_guards"]["expected_container_hash"]
            for start in range(0, ROWS, 500):
                rows = [{"item": {"label": f"r{n}", "person": f"evermatter://memory/{cited}", **make(n)}} for n in range(start, min(start + 500, ROWS))]
                result = store.bulk_upsert_records(ledger, rows=rows, why="bench", expected_container_hash=guard, source=EVIDENCE)
                assert result["committed"], result["rows"][:1]
                guard = result["after_container_hash"]
            store.backfill_derived(ledger, limit=500)
            while handle.connection.execute("SELECT 1 FROM item_reference_state WHERE collection_id=? AND ready=0", (ledger,)).fetchone():
                store.backfill_derived(ledger, limit=500)
        for n in range(PLANS):
            item = {"title": f"Plan {n}", "status": ("candidate", "waiting")[n % 2]}
            if n % 3:
                item |= {"window_start": f"2026-{1 + n % 12:02}-{1 + n % 28:02}", "window_end": f"2027-{1 + n % 12:02}-{1 + n % 28:02}"}
            store.append_record(day.CID, item=item, item_key=day.key(n), why="bench")


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_time(vault_root, engine, tmp_path, monkeypatch, packets):  # noqa: F811
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    began = time.perf_counter()
    # A lead whose manifest names a method goes to Python, so the ledger that leads a turn names none.
    title, layout, declared, fields = day._LEDGERS[day.TAB]
    monkeypatch.setitem(day._LEDGERS, day.TAB, (title, layout, re.sub(r"capture: .*\n", "", declared), fields))

    async def filled() -> None:
        async with serving():
            await asyncio.to_thread(day._ledgers, vault_root)
            await asyncio.to_thread(day._write, vault_root, "plan_memory", action="create",
                                    manifest_path=day.manifest_path("planning"),
                                    manifest_text=day.dated_plan().replace("strategy: markdown-items", "strategy: sqlite"))
            await asyncio.to_thread(harness.seed, vault_root, {
                EVIDENCE: "---\ntype: evidence\nevermatter_id: " + day.key(9_001) + "\n---\n\n# Import a\n\nInvented import.\n"})

    asyncio.run(filled())
    _fill(vault_root)
    told = {"filled_s": round(time.perf_counter() - began, 1)}
    names = {"Mara Quillon": day.MARA, "Ivel Brask": day.IVEL}
    pages = {f"{day.PEOPLE}/{name}.md": (
        f"---\ntype: entity\nentity_type: person\nevermatter_id: {ident}\nstatus: active\naliases: [{name.split()[0]}]\n"
        f"---\n\n# {name}\n\n## Summary\n\nA friend.\n") for name, ident in names.items()}
    pages["Knowledge Base/Notes/Insights/Keeping the tab.md"] = (
        f"---\ntype: insight\nevermatter_id: {day.KEEPING}\nstatus: active\n---\n\n# Keeping the slips\n\nOne row each.\n")
    asked, answered, pages_asked = harness.engine_recall, worker._due_rows, []
    published, spans = day.due_state_queue.published, {"answer_ms": [], "answer_cpu_ms": [], "published_ms": []}

    def covered(root):
        began = time.perf_counter()
        found = published(root)
        spans["published_ms"].append(1_000 * (time.perf_counter() - began))
        return found

    def due_rows(root, paths, purpose):
        pages_asked[:] = [paths]
        began, worked = time.perf_counter(), time.thread_time()
        rows = answered(root, paths, purpose)
        spans["answer_ms"].append(1_000 * (time.perf_counter() - began))
        spans["answer_cpu_ms"].append(1_000 * (time.thread_time() - worked))
        return rows

    monkeypatch.setattr(worker, "_due_rows", due_rows)
    monkeypatch.setattr(day.due_state_queue, "published", covered)
    # One clock for both answers, or they can fall on two sides of a second.
    fixed = dt.datetime.now(dt.UTC)

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz)

    monkeypatch.setattr(day.records_digest, "dt", SimpleNamespace(datetime=Clock, UTC=dt.UTC))
    monkeypatch.setattr(day.record_currency, "_now", lambda: fixed)

    def spent(root) -> dict:
        """Where the worker's time for one answer goes, by the functions of the package and by each statement."""
        [paths] = pages_asked
        profile = cProfile.Profile()
        for _ in range(20):
            rows = profile.runcall(answered, root, paths, None)["rows"]
        out = io.StringIO()
        pstats.Stats(profile, stream=out).sort_stats("cumulative").print_stats(9)
        lines = [line.strip()[-110:] for line in out.getvalue().splitlines() if line.strip()]
        return {"pages": len(paths), "rows": len(rows), "calls": 20, "lines": lines}

    def timed(client, root, args, trial=None):
        reply = asked(client, root, args, trial)
        if reply.status != "served" or args["turn"] == "warm up" or args["turn"] in told:
            return reply
        told[args["turn"]] = {"first": reply.timings}
        pages_asked.clear()
        for kept in spans.values():
            kept.clear()
        known, runs = day.read_engine_client.probe(engine[1])["recall"], {}
        missing = {*known["missing"]}
        parts = [name for name in known["parts"] if name not in missing]
        trials = {"whole": None, "whole as a trial": harness.trial_of(packets[-1], parts, missing)} | {
            f"without {one}": harness.trial_of(packets[-1], [name for name in parts if name != one], missing | {one})
            for one in ("agenda", "subject_records", "records", "relevant_due_refs")}
        for _ in range(40):  # by turns, so that a slow moment of the machine meets each kind
            for kind, one in trials.items():
                runs.setdefault(kind, []).append(asked(client, root, args, one))
        for kind, replies in runs.items():
            told[args["turn"]][kind] = next((one.reason for one in replies if one.status != "served"), None) or {
                key: [round(of(one.timings[key] for one in replies), 3) for of in (statistics.median, min)]
                for key in ("wall_ms", "cpu_ms")}
        if pages_asked:
            told[args["turn"]]["answers"] = {"count": len(spans["answer_ms"])} | {
                name: [round(of(kept), 2) for of in (statistics.median, min, max)] for name, kept in spans.items()}
            told[args["turn"]]["worker"] = spent(root)
            pages_asked.clear()
        return reply

    monkeypatch.setattr(harness, "engine_recall", timed)

    class Turns(list):
        def __iter__(self):
            day._known(vault_root)
            semantic_contract.build_corpus_context(vault_root)
            yield from super().__iter__()

    turns = Turns({"turn": turn, "max_chars": 12_000} for turn in (
        "What does the Tab say?", "What does Mara owe me?", "Did Ivel get the loan?", "What is due today?",
        # The first two again, now that the work after the filling has ended.
        "What does the Tab say", "What does Mara owe me"))
    try:
        with request_scope(owner_principal(surface="mcp")):
            harness.same_parts(vault_root, engine, tmp_path, packets, pages, turns)
    finally:
        if kept := os.environ.get("KEPT"):
            Path(kept).write_text(json.dumps(told).replace(chr(34) + "What", chr(10) + chr(34) + "What").replace(chr(34) + "Did", chr(10) + chr(34) + "Did"), "utf-8")
            told["asks"] = day.read_engine_client.probe(engine[1])["asks"]
            Path(kept).write_text(json.dumps(told).replace(chr(34) + "What", chr(10) + chr(34) + "What").replace(chr(34) + "Did", chr(10) + chr(34) + "Did"), "utf-8")
