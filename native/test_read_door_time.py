"""Times of reads through the read door on a busy computer, with an invented vault. It compares nothing.

It measures when `SECONDS_OF_READS` asks for many reads: a few callers read at the same time, others keep the worker
at work, and `BURNERS` processes for each core never leave a core idle. `ALONE=1` measures the worker without a door.
With `SHADOWED=1` only the page reads are on, and the door compares copies of the other reads beside them.
"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
import record_fixtures
import test_read_door_recall as recalls
import test_read_door_search as searches
import test_read_door_service as pages
from read_door_service import HEADERS, Service, result_of
from test_read_engine import built_engine  # noqa: F401

from evermatter import read_door

pytestmark = pytest.mark.timeout(3000, method="signal")

SECONDS = float(os.environ.get("SECONDS_OF_READS", 3))
BURNERS, CALLERS = float(os.environ.get("BURNERS", 0)), int(os.environ.get("CALLERS", 4))
PAGES, ROWS, FOLDERS = (int(os.environ.get(name, few)) for name, few in (("PAGES", 4), ("ROWS", 4), ("FOLDERS", 20)))
ALONE, SHADOWED = (os.environ.get(name, "") == "1" for name in ("ALONE", "SHADOWED"))
LEDGER = "Publications ledger"
SWITCHES = {} if ALONE else {**pages.ON, **searches.ON, **recalls.ON}
if SHADOWED:
    SWITCHES = {**dict.fromkeys(SWITCHES, "shadow"), "EVERMATTER_READ_DOOR_READ_MEMORY": "on"}


def _filled(service: Service) -> dict[str, tuple[str, list[Callable[[], dict[str, Any]]]]]:
    """The invented vault, and by its command each kind of read: its tool, and the arguments that a caller takes in turn."""
    titles = [f"Mooring policy {number}" for number in range(PAGES)]
    for number, title in enumerate(titles):
        lines = "\n".join(f"- [operating constraint] Mooring {number} holds at tide {tide} #harbor" for tide in range(20))
        saved = service.mcp("create_note", {
            "title": title, "type": "insight", "unlinked_reason": "standalone",
            "content": f"# {title}\n\nIt follows [[{titles[number - 1]}]].\n\n## Observations\n\n{lines}\n"}, service.owner)
        assert "error" not in saved, saved
    service.mcp("manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH, "scaffold": True,
        "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT.replace("strategy: markdown-items", "strategy: sqlite"),
        "why": "Track published entries"}}, service.owner)
    service.until(lambda: "error" not in service.mcp("query_records", {"collection": LEDGER}, service.owner), 120)
    for number in range(ROWS):
        item = record_fixtures.ledger_item(published_on=f"2026-09-{1 + number % 28:02}", slug=f"note-{number}", word_count=number)
        service.mcp("add_record", {"collection": LEDGER, "item": item, "why": "Log an entry"}, service.owner)
    return {
        "read_memory": ("read_page", [{"page": title} for title in titles]),
        "record_memory": ("query_records", [
            {"collection": LEDGER},
            {"collection": record_fixtures.LEDGER_COLLECTION_PATH, "sort_by": "slug", "limit": 5},
            {"collection": record_fixtures.LEDGER_COLLECTION_PATH, "filters": [{"column": "word_count", "op": "gte", "value": 2}]}]),
        "ask_memory": ("search_memory", [{"query": f"mooring tide {number}"} for number in range(PAGES)]),
        # The advice to save an episode sends each recall to the worker until a reply has room for it. A short one has.
        read_door.RECALL: ("recall_context", [
            {"turn": turn} for number in range(PAGES) for turn in ("gannet", f"What holds mooring {number}?")]),
    }


class Caller:
    """One caller with a connection of its own, as an app holds it."""

    def __init__(self, service: Service, token: str) -> None:
        self._url = f"http://127.0.0.1:{service.local_port}/mcp"
        self._client = httpx.Client(timeout=300, trust_env=False, headers={**HEADERS, "authorization": f"Bearer {token}"})

    def __call__(self, tool: str, arguments: dict[str, Any]) -> tuple[float, dict[str, Any]]:
        began = time.perf_counter()
        response = self._client.post(self._url, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        took = (time.perf_counter() - began) * 1000
        assert response.status_code == 200, response.text
        return took, result_of(response)


@contextmanager
def _busy(service: Service):
    """No idle core, and a worker that searches and saves for others all the time."""
    over = threading.Event()
    burning: list[subprocess.Popen] = []
    # A login of their own: a records query waits for the saves of its own login.
    others = service.token()

    def search() -> None:
        ask = Caller(service, others)
        for number in itertools.count():
            if over.is_set():
                return
            ask("search_memory", {"query": f"tide {number}", "deep": True, "options": {"graph_enrich": True}})

    def save() -> None:
        ask = Caller(service, others)
        for number in itertools.count():
            if over.wait(4):
                return
            ask("create_note", {"title": f"Ferry log {number}", "type": "insight", "unlinked_reason": "standalone",
                                "content": f"# Ferry log {number}\n\n## Observations\n\n- [finding] Ferry {number} left\n"})

    asking = [threading.Thread(target=work) for work in (search, search, save)]
    try:
        for _ in range(round(BURNERS * (os.cpu_count() or 1))):
            burning.append(subprocess.Popen([sys.executable, "-S", "-c", "while True: sum(range(10_000))"]))
        for one in asking:
            one.start()
        time.sleep(3)
        yield
    finally:
        over.set()
        for process in burning:
            process.kill()
            process.wait()
        for one in asking:
            one.join()


def _share(values: list[float], share: float) -> int:
    return round(sorted(values)[min(len(values) - 1, int(len(values) * share))])


def _passed(service: Service) -> Counter[tuple[str, str]]:
    return Counter({(line["command"], line["reason"]): line["count"]
                    for line in service.door().get("handed_back") or () if line["switch"] == "on"})


def test_times_of_reads_on_a_busy_computer(tmp_path, built_engine):  # noqa: F811
    with pages.store_mode_service(tmp_path, built_engine) as service:
        for number in range(FOLDERS):
            folder = tmp_path / "vault" / "Knowledge Base/Evidence" / f"tide-{number // 20}" / f"batch-{number}"
            folder.mkdir(parents=True)
            for name in ("gauge.txt", "log.txt", "chart.txt"):
                (folder / name).write_text(f"{name} of batch {number}\n", encoding="utf-8")
        service.running(**SWITCHES)
        service.owner = service.token()
        reads = _filled(service)
        for command, (tool, turns) in reads.items():
            served = lambda: service.through(  # noqa: E731
                lambda: service.mcp(tool, turns[0], service.owner))[1] == "served"  # noqa: B023
            if command != read_door.RECALL and SWITCHES.get(f"EVERMATTER_READ_DOOR_{command.upper()}") == "on":
                service.until(served, 180)
            print("== ready", command)
        found: list[tuple[str, float]] = []
        order = ["read_memory", "record_memory", "read_memory", "ask_memory", "read_memory", "record_memory", read_door.RECALL]

        def call(first: int) -> None:
            ask = Caller(service, service.token())
            for number in itertools.count(first):
                if time.monotonic() >= ends:
                    return
                command = order[number % len(order)]
                tool, turns = reads[command]
                took, reply = ask(tool, turns[number % len(turns)])
                assert not reply.get("isError"), reply
                found.append((command, took))
                time.sleep(0.2)

        with _busy(service):
            before, passed = ({}, Counter()) if ALONE else (service.door()["ingress"], _passed(service))
            ends = time.monotonic() + SECONDS
            callers = [threading.Thread(target=call, args=(3 * number,)) for number in range(CALLERS)]
            for caller in callers:
                caller.start()
            for caller in callers:
                caller.join()
            door = {} if ALONE else service.door()
            passes = Counter() if ALONE else _passed(service) - passed
        said: dict[str, Any] = {"load": os.getloadavg()[0], "cores": os.cpu_count(), "reads": {}}
        for command in reads:
            took = [ms for name, ms in found if name == command]
            said["reads"][command] = {
                "count": len(took), "p50": _share(took, 0.5), "p95": _share(took, 0.95), "mean": round(sum(took) / len(took)),
                "passed": {why: count for (name, why), count in sorted(passes.items()) if name == command}}
        if door:
            said["served"] = door["ingress"]["served"] - before["served"]
            said["resting"], said["withdrawn"] = door["ingress"]["resting"], door["door"]["withdrawn"]
            said["handed_back"] = [
                {name: line[name] for name in ("command", "reason", "count", "mean_worker_ms")}
                for line in door["handed_back"] if line["switch"] == "on"]
            said["timings_ms"] = door["door"]["timings_ms"]
            said["spent_ms"] = door["door"].get("spent_ms")
            said["copies_ms"] = {name: count["this_release"]["ms"] for name, count in door["door"]["shadow"].items()
                                 if SWITCHES.get(f"EVERMATTER_READ_DOOR_{name.upper()}") == "shadow"}
        assert len(found) >= CALLERS and {command for command, _ in found} <= reads.keys()
        print("== measured", json.dumps(said))
