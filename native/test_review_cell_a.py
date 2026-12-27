"""Probes of a cell's worker with its read engine: waits, the same replies as Python's, and reads right after saves."""

from __future__ import annotations

import json
import statistics
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest
import record_fixtures
from read_door_service import result_of
from test_cell_read_engine import COLLECTION, PAGE, Cell
from test_read_engine import built_engine  # noqa: F401

pytestmark = pytest.mark.timeout(900, method="signal")


def say(*parts):
    print("PROBE", *parts, flush=True)


def asked(cell, name, arguments):
    began = time.monotonic()
    try:
        found = result_of(cell.request(name, arguments))["structuredContent"]
    except Exception as error:  # noqa: BLE001
        found = {"error": {"code": type(error).__name__}}
    return time.monotonic() - began, found


def spread(times):
    times = sorted(times)
    if not times:
        return "none"
    return (f"n={len(times)} p50={statistics.median(times) * 1000:.0f} "
            f"p95={times[int(len(times) * .95)] * 1000:.0f} max={times[-1] * 1000:.0f} ms")


def ledger_of(cell):
    return [json.loads(line) for line in (cell.root / "ledger/ledger.jsonl").read_text().splitlines()]


def ways(rows):
    return dict(Counter(span["name"] for row in rows for span in row["spans"] if span["name"].startswith("cell.")))


def item(n, month):
    return record_fixtures.ledger_item(published_on=f"2026-{month:02}-{n % 28 + 1:02}", slug=f"entry-{month}-{n}", word_count=n)


def test_rows_right_after_their_save(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine, 40)
    ledger = {"collection": COLLECTION}
    missed = []
    for setting in ("off", "on"):
        month = 10 if setting == "off" else 11
        with cell.serving(setting):
            for _ in range(3):
                cell.read()
                cell.query()
            for n in range(12):
                saved = asked(cell, "add_record", {**ledger, "why": "Log an entry", "item": item(n, month)})[1]
                found = asked(cell, "query_records", {
                    **ledger, "filters": [{"column": "slug", "value": f"entry-{month}-{n}"}], "columns": ["slug"]})[1]
                if "error" in saved:
                    say("save", setting, n, saved["error"]["code"])
                elif f"entry-{month}-{n}" not in json.dumps(found.get("rows")):
                    missed.append((setting, n, str(found)[:300]))
            began, seen = time.monotonic(), Counter()
            while time.monotonic() - began < 45:
                asked(cell, "query_records", {**ledger, "columns": ["slug"], "limit": 50})
                time.sleep(0.25)
                way = (cell.implementation(), (cell.why() or {}).get("name"))
                seen[way] += 1
                if way[0] != "fallback":
                    break
            say("native again", setting, f"{time.monotonic() - began:.1f}s", dict(seen))
    assert not missed, missed


def test_load_with_and_without_the_engine(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine, 300)
    ledger = {"collection": COLLECTION}
    asks = {"page": ("read_page", {"page": PAGE}), "rows": ("query_records", {**ledger, "columns": ["slug"], "limit": 20})}
    n = 0
    for turn, setting in enumerate(("off", "on", "off", "on")):
        with cell.serving(setting):
            for _ in range(5):
                cell.read()
                cell.query()
            before = len(ledger_of(cell))
            for kind, ask in asks.items():
                say("alone", turn, setting, kind, spread([asked(cell, *ask)[0] for _ in range(60)]))
            time.sleep(0.5)
            say("alone", turn, setting, ways(ledger_of(cell)[before:]))
            for saves in (False, True):
                before, stop = len(ledger_of(cell)), time.monotonic() + 15
                times, errors = {"page": [], "rows": [], "save": []}, Counter()

                def reads(kind):
                    while time.monotonic() < stop:
                        took, found = asked(cell, *asks[kind])
                        times[kind].append(took)
                        if "error" in found:
                            errors[kind, found["error"]["code"]] += 1

                with ThreadPoolExecutor(4) as pool:
                    running = [pool.submit(reads, kind) for kind in ("page", "rows", "page", "rows")]
                    while saves and time.monotonic() < stop:
                        n += 1
                        took, saved = asked(cell, "add_record", {**ledger, "why": "Log an entry", "item": item(n, 9 + turn % 3)})
                        times["save"].append(took)
                        if "error" in saved:
                            errors["save", saved["error"]["code"]] += 1
                    for one in running:
                        one.result()
                time.sleep(0.5)
                say("load", turn, setting, "saves" if saves else "reads only",
                    {kind: spread(found) for kind, found in times.items()}, dict(errors), ways(ledger_of(cell)[before:]))
