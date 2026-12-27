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


def test_steady_arrivals_with_and_without_the_engine(tmp_path, built_engine):  # noqa: F811
    """Requests come at fixed times, so a faster reply does not bring more of them."""
    cell = Cell(tmp_path, built_engine, 300)
    ledger = {"collection": COLLECTION}
    rows = {**ledger, "columns": ["slug"], "limit": 20}
    saved = 0
    for turn, setting in enumerate(("off", "on", "off", "on")):
        with cell.serving(setting):
            for _ in range(5):
                cell.read()
                asked(cell, "query_records", rows)
            for saves in (False, True):
                before, began = len(ledger_of(cell)), time.monotonic() + 0.5
                due = [(began + n / 5, "page") for n in range(100)] + [(began + 0.1 + n, "rows") for n in range(20)]
                if saves:
                    due += [(began + 0.3 + n * 3, "save") for n in range(7)]
                times, errors = {"page": [], "rows": [], "save": []}, Counter()

                def one(at, kind, number):
                    time.sleep(max(0.0, at - time.monotonic()))
                    ask = {"page": ("read_page", {"page": PAGE}), "rows": ("query_records", rows), "save": (
                        "add_record", {**ledger, "why": "Log an entry", "item": item(number, 9 + turn % 3)})}[kind]
                    found = asked(cell, *ask)[1]
                    times[kind].append(time.monotonic() - at)
                    if "error" in found:
                        errors[kind, found["error"]["code"]] += 1

                with ThreadPoolExecutor(130) as pool:
                    jobs = []
                    for at, kind in due:
                        saved += kind == "save"
                        jobs.append(pool.submit(one, at, kind, saved))
                    for job in jobs:
                        job.result()
                time.sleep(0.5)
                say("steady", turn, setting, "saves" if saves else "reads only",
                    {kind: spread(found) for kind, found in times.items()}, dict(errors),
                    {name.replace("cell.pass.", "back "): n for name, n in ways(ledger_of(cell)[before:]).items()})
