"""Probes of a cell's worker with its read engine: waits, the same replies as Python's, and reads right after saves."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import record_fixtures
from read_door_service import result_of
from test_cell_read_engine import COLLECTION, PAGE, Cell
from test_read_engine import built_engine  # noqa: F401

pytestmark = pytest.mark.timeout(900, method="signal")

# While the file `hold` is there, one thread of the worker keeps the lease manager's lock for some seconds.
HOLD = """
import sys, threading, time
from pathlib import Path
def keep():
    home = Path.home()
    while True:
        time.sleep(0.02)
        if (home / "hold").exists():
            from evermatter import writer_lease
            with writer_lease.get_manager()._lock:
                (home / "held").touch()
                time.sleep(6)
                (home / "hold").unlink()
            (home / "held").unlink()
if "--transport" in sys.orig_argv:
    threading.Thread(target=keep, daemon=True).start()
"""
NO_ROOM = """
import tempfile
make = tempfile.TemporaryDirectory
class Full(make):
    def __init__(self, *args, prefix=None, **more):
        if prefix == "reads-":
            raise OSError(28, "No space left on device")
        super().__init__(*args, prefix=prefix, **more)
tempfile.TemporaryDirectory = Full
"""


def say(*parts):
    print("PROBE", *parts, flush=True)


def site(cell, folder, text):
    folder.mkdir()
    (folder / "sitecustomize.py").write_text(text)
    cell.env["PYTHONPATH"] = str(folder)


def asked(cell, name, arguments):
    began = time.monotonic()
    try:
        found = result_of(cell.request(name, arguments))["structuredContent"]
    except Exception as error:  # noqa: BLE001
        found = {"error": {"code": type(error).__name__}}
    return time.monotonic() - began, found


def test_reads_while_the_lease_lock_is_held(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine, 30)
    site(cell, tmp_path / "site", HOLD)
    home = tmp_path / "host"
    for setting in ("off", "on"):
        with cell.serving(setting):
            for _ in range(3):
                cell.read()
                cell.query()
            for name, arguments in (("read_page", {"page": PAGE}), ("query_records", {"collection": COLLECTION})) * 2:
                (home / "hold").touch()
                cell.until(lambda: (home / "held").exists(), 20)
                took, found = asked(cell, name, arguments)
                time.sleep(0.3)
                say("lock", setting, name, f"{took:.2f}s", found.get("error", {}).get("code"), cell.implementation(), cell.why())
                cell.until(lambda: not (home / "held").exists() and not (home / "hold").exists(), 20)


def test_a_full_tmp_when_the_worker_starts(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine)
    site(cell, tmp_path / "site", NO_ROOM)
    for setting in ("off", "on"):
        began = time.monotonic()
        try:
            with cell.serving(setting, expect_child=False):
                say("tmp", setting, "serves", cell.said())
        except BaseException as error:  # noqa: BLE001
            say("tmp", setting, "does not serve", f"{time.monotonic() - began:.0f}s", cell.worker.returncode, str(error)[-600:])


def test_replies_are_the_same_as_pythons(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine, 40)
    ledger = {"collection": COLLECTION}
    with cell.serving(None):
        assert "read_engine" not in cell.http.get(cell.health).json(), "nothing is said without a setting"
        say("absent", sorted(cell.http.get(cell.health).json()), cell.child())
        for day in range(1, 7):
            saved = asked(cell, "add_record", {**ledger, "why": "Log an entry", "item": record_fixtures.ledger_item(
                published_on=f"2026-09-0{day}", slug=f"note-{day}", word_count=day * 10)})[1]
            say("saved", day, str(saved)[:160])
        cell.save("Linked sample")
        cell.read()
        path = cell.call("read_page", {"page": PAGE})["path"]
    asks = {
        "title": ("read_page", {"page": PAGE}), "path": ("read_page", {"page": path}),
        "raw": ("read_page", {"page": PAGE, "options": {"include_raw": True}}),
        "full": ("read_page", {"page": PAGE, "detail": "full"}),
        "history": ("read_page", {"page": PAGE, "options": {"include_history": True}}),
        "saved": ("read_page", {"page": "Linked sample"}), "missing": ("read_page", {"page": "No such page here"}),
        "rows": ("query_records", ledger), "columns": ("query_records", {**ledger, "columns": ["slug"]}),
        "sorted": ("query_records", {**ledger, "sort_by": "slug", "limit": 2}),
        "filter": ("query_records", {**ledger, "filters": [{"column": "word_count", "op": "gte", "value": 30}]}),
        "sum": ("query_records", {**ledger, "options": {"aggregate": "sum:word_count"}}),
        "none": ("query_records", {**ledger, "filters": [{"column": "slug", "value": "gannet"}]}),
        "unknown": ("query_records", {"collection": "No such ledger"}), "list": ("query_records", {}),
    }
    replies = {}
    for setting in ("off", "on"):
        with cell.serving(setting):
            for _ in range(3):
                cell.read()
                cell.query()
            for name, (tool, arguments) in asks.items():
                replies[setting, name] = result_of(cell.request(tool, arguments))
                time.sleep(0.2)
                replies[setting, name, "way"] = (cell.implementation(), (cell.why() or {}).get("name"))
    for name in asks:
        python, core = replies["off", name], replies["on", name]
        same = python == core
        say("same" if same else "DIFFERS", name, replies["on", name, "way"])
        if not same:
            a, b = (reply.get("structuredContent") or {} for reply in (python, core))
            for key in sorted({*a, *b}):
                if a.get(key) != b.get(key):
                    say("   ", key, "PYTHON", json.dumps(a.get(key))[:300], "CORE", json.dumps(b.get(key))[:300])


def test_reads_beside_saves(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine, 40)
    ledger, missed, ways, slow = {"collection": COLLECTION}, [], Counter(), []
    with cell.serving("on"):
        for _ in range(3):
            cell.read()
            cell.query()
        for n in range(1, 21):
            saved = asked(cell, "add_record", {**ledger, "why": "Log an entry", "item": record_fixtures.ledger_item(
                published_on=f"2026-10-{n:02}", slug=f"later-{n}", word_count=n)})[1]
            took, found = asked(cell, "query_records", {**ledger, "sort_by": "published_on", "limit": 50})
            slow.append(took)
            if "error" in saved:
                say("save", n, str(saved)[:200])
            elif f"later-{n}\"" not in json.dumps(found):
                missed.append((n, str(found)[:200]))
            time.sleep(0.05)
            ways["query", cell.implementation(), (cell.why() or {}).get("name")] += 1
        for n in range(8):
            cell.save(f"Beside {n}")
            took, found = asked(cell, "read_page", {"page": f"Beside {n}"})
            slow.append(took)
            if "Measure at noon" not in found.get("body", ""):
                missed.append((f"page {n}", str(found)[:200]))
            time.sleep(0.05)
            ways["page", cell.implementation(), (cell.why() or {}).get("name")] += 1
        say("after saves", dict(ways), "slowest", f"{max(slow):.2f}s", "missed", missed)
        stop = time.monotonic() + 12
        errors, count, longest = Counter(), Counter(), [0.0]

        def reads(which):
            while time.monotonic() < stop:
                took, found = asked(cell, *(("read_page", {"page": PAGE}) if which % 2 else ("query_records", ledger)))
                longest[0] = max(longest[0], took)
                count[which % 2] += 1
                if "error" in found:
                    errors[found["error"]["code"]] += 1

        with ThreadPoolExecutor(7) as pool:
            running = [pool.submit(reads, n) for n in range(6)]
            n = 0
            while time.monotonic() < stop:
                n += 1
                cell.save(f"Under load {n}")
            for one in running:
                one.result()
        rows = [json.loads(line) for line in (tmp_path / "ledger/ledger.jsonl").read_text().splitlines()][-sum(count.values()):]
        why = Counter(span["name"] for row in rows for span in row["spans"] if span["name"].startswith("cell."))
        say("load", dict(count), "saves", n, "errors", dict(errors), "longest", f"{longest[0]:.2f}s", dict(why))
        assert not missed, missed


def test_first_reads_on_a_busy_machine(tmp_path, built_engine):  # noqa: F811
    cell = Cell(tmp_path, built_engine)
    busy = [subprocess.Popen([sys.executable, "-S", "-c", "while True: pass"]) for _ in range(6)]
    try:
        for turn in range(3):
            with cell.serving("on"):
                cell.read()
                first = cell.implementation(), cell.why()
                cell.query()
                say("busy", turn, "page", first, "rows", cell.implementation(), cell.why())
    finally:
        for one in busy:
            one.kill()
            one.wait()
