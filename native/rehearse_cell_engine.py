"""Rehearse the read engine in a Cloud cell on invented data: the proof before a command is `on` in any cell.

One cell serves the same frozen volume three times: twice with the engine off, then with it on. The gateway's signed
requests go through the worker's own MCP door. The repository's judge compares every answer. Only what already differs
between the two runs without the engine may differ with it.

    python native/rehearse_cell_engine.py WORK [--pages 6500] [--requests 1000]

In the serving image, WORK is a folder on the cell's volume and the image's own engine serves. In a checkout,
``EVERMATTER_READ_ENGINE_BINARY`` names the engine.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import signal
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from statistics import median, quantiles
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path += [folder for folder in (str(HERE), str(HERE.parent / "tests")) if folder not in sys.path]

import lifecycle_fixtures  # noqa: E402
import record_fixtures  # noqa: E402
import test_cell_read_engine as cells  # noqa: E402

from evermatter import read_engine_client  # noqa: E402
from evermatter.reply_judge import BLOCKING, classify  # noqa: E402

LEDGER = record_fixtures.LEDGER_COLLECTION_PATH
#: Two record collections, so that a question about one never reads the other.
LEDGERS = {LEDGER: ("Publications ledger", "5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31"),
           "Knowledge Base/Records/Stations/_collection.md": ("Station ledger", "5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c32")}
ROWS = 60
INSIGHTS = "Knowledge Base/Notes/Insights"
LONG_TEXTS = [f"Knowledge Base/Sources/Documents/Water log {number}.md" for number in range(2)]
COMMANDS = ("read_page", "query_records")
#: The smallest number of different kinds in the whole run, and of different requests that the engine itself answers
#: for each command.
KINDS = ENGINE_REQUESTS = 100
#: The calls of a client's start page. They are asked one by one and also three at once.
START_PAGE = [
    ("read_page", {"page": "Tide sample 1", "options": {"links": True}}), ("search_memory", {"query": ""}),
    ("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "note-types"}}),
    ("query_records", {}), ("query_plan_items", {}),
]


def seed(pages: int) -> None:
    """The invented volume. Only this process may migrate it: the worker runs the shipped release."""
    from evermatter import cell_init, cell_store, writer_lease
    from evermatter.collection_store import capability
    from evermatter.governance.principal import library_scope
    from evermatter.plan_memory import plan_memory
    from evermatter.record_memory import record_memory

    root, home = Path(os.environ["EVERMATTER_VAULT_PATH"]), Path.home()
    with library_scope():
        cell_init.run_cell_init(root, host_root=home)
        (root / INSIGHTS).mkdir(parents=True, exist_ok=True)
        for number in range(pages):
            title = f"Tide sample {number}" if number else cells.PAGE
            (root / INSIGHTS / f"{title}.md").write_text(
                f"---\ntitle: {title}\ntype: insight\nstatus: active\nevermatter_id: {uuid4()}\ntags: [tides, basin-{number % 9}]\n"
                f"---\n# {title}\n\nTaken after [[Tide sample {(number + 1) % pages or 1}]].\n\n## Observations\n\n"
                f"- [fact] High water at station {number}. #tides\n- [finding] Reading {number} was clear.\n", encoding="utf-8")
        for path in LONG_TEXTS:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            text = "\n\n".join(f"Entry {line} of the log says that the water was clear." for line in range(1500))
            (root / path).write_text(f"---\ntype: source\nevermatter_id: {uuid4()}\n---\n\n# {Path(path).stem}\n\n"
                                     f"## Extracted text\n\n{text}\n", encoding="utf-8")
        for path, (title, identity) in LEDGERS.items():
            text = record_fixtures.LEDGER_MANIFEST_TEXT
            for old, new in zip(LEDGERS[LEDGER], (title, identity), strict=True):
                text = text.replace(old, new)
            record_memory(root, "create", manifest_path=path, scaffold=True, manifest_text=text, why="Seed a ledger")
            for number in range(ROWS):
                record_memory(root, "append", collection=path, item=row(number), why="Log a publication")
        plan = lifecycle_fixtures.PLANNING_PATH
        plan_memory(root, "create", manifest_path=plan, manifest_text=lifecycle_fixtures.planning_manifest(), why="Seed a plan")
        for number in range(10):
            plan_memory(root, "add", collection=plan, item={"title": f"Gauge {number}"}, why="Plan a delivery")
        capability.RELEASED |= {capability.VAULT_STORE_CLOUD_V1}
        status = cell_store.run_in_cell(root, host_root=home, key="migrate:0123abcd")
        if status["last_outcome"] != cell_store.MIGRATED:
            raise RuntimeError(f"the invented vault did not migrate: {status}")
        writer_lease.stop_server_lifecycle()


def row(number: int) -> dict:
    day = f"2026-09-{number % 28 + 1:02}"
    return record_fixtures.ledger_item(published_on=day, slug=f"entry-{number}", published_at=f"{day}T09:30:00+00:00",
                                       word_count=number * 7 % 50, exact_text=f"Water sample {number}.\n\nIt was clear.")


@dataclass
class Request:
    kind: str
    tool: str
    arguments: dict

    @property
    def key(self) -> str:
        return json.dumps([self.tool, self.arguments], sort_keys=True)


@dataclass
class Answer:
    result: dict
    window: tuple[float, float]
    #: ``core`` or ``python``, with Python's reason for answering after all. None for a request beside another one.
    by: str | None = None

    @property
    def refusal(self) -> str | None:
        error = (self.result.get("structuredContent") or {}).get("error")
        return error.get("code") if isinstance(error, dict) else "tool error" if self.result.get("isError") else None


def ask(cell: cells.Cell, request: Request, *, alone: bool = True) -> Answer:
    ledger = cell.root / "ledger/ledger.jsonl"
    offset = ledger.stat().st_size if ledger.exists() else 0
    began = time.time()
    response = cell.request(request.tool, request.arguments)
    ended = time.time()
    if response.status_code != 200:
        raise RuntimeError(f"{request.kind}: HTTP {response.status_code}\n{cell.tail()}")
    answer = Answer(cells.result_of(response), (began, ended))
    if alone:
        cell.until(lambda: ledger.stat().st_size > offset and ledger.read_bytes().endswith(b"\n"), 10)
        with ledger.open("rb") as rows:
            rows.seek(offset)
            said = json.loads(rows.read().splitlines()[-1])
        why = next((span["name"] for span in said["spans"] if span["name"].startswith("cell.pass.")), "")
        answer.by = said["implementation"] + (f" {why}" if why else "")
    return answer


def page_requests(cell: cells.Cell, pages: int) -> list[Request]:
    def said(arguments):
        return ask(cell, Request("a page that later requests name", "read_page", arguments)).result["structuredContent"]

    found = []
    for number in range(1, pages, max(1, pages // 40)):
        title = f"Tide sample {number}"
        path = f"{INSIGHTS}/{title}.md"
        found += [(kind, {"page": page, **more}) for kind, page, more in (
            ("path", path, {}), ("title", title, {}), ("reference", said({"page": path})["ref"], {}),
            ("no extension", path.removesuffix(".md"), {}), ("links", path, {"options": {"links": True}}),
            ("header only", path, {"options": {"frontmatter_only": True}}), ("raw", path, {"options": {"include_raw": True}}),
            ("units", path, {"part": "units"}), ("history", path, {"part": "history"}))]
        found += [("one unit", {"page": path, "options": {"unit_ref": unit["unit_ref"]}})
                  for unit in said({"page": path, "part": "units"})["units"] if unit.get("unit_ref")]
    for path in LONG_TEXTS:
        found.append(("first window", {"page": path}))
        while (offset := said(found[-1][1])["window"]["next_offset"]) is not None:
            found.append(("next window", {"page": path, "options": {"offset": offset}}))
    found.append(("missing", {"page": f"{INSIGHTS}/No such sample.md"}))
    return [Request(f"page, {kind}", "read_page", arguments) for kind, arguments in found]


def record_requests(cell: cells.Cell) -> list[Request]:
    """Queries that differ in what they filter, how they sort, which fields they show and which page they ask for."""
    filters = {"all": []} | {f"{column} {op}": [{"column": column, "op": op, "value": value}] for column, op, value in (
        ("slug", "eq", "entry-7"), ("slug", "startswith", "entry-1"), ("slug", "in", ["entry-2", "entry-30", "none"]),
        ("word_count", "gte", 40), ("exact_text", "contains", "sample 3"), ("published_at", "exists", None))}
    filters["two filters"] = [{"column": "word_count", "op": "lt", "value": 45}, {"column": "slug", "op": "ne", "value": "entry-7"}]
    orders = {"unsorted": {}, "by text": {"sort_by": "slug"}, "falling": {"sort_by": "word_count", "descending": True},
              "by date": {"sort_by": "published_on"}}
    shown = {"seven rows": {"limit": 7}, "default page": {}, "some fields": {"columns": ["slug", "word_count"], "limit": 25},
             "full rows": {"options": {"detail": "full"}, "limit": 5}}
    found = []
    for collection, _ in LEDGERS.values():
        base = {"collection": collection}
        for name, where in filters.items():
            kept = {**base, **({"filters": where} if where else {})}
            found += [(f"{name}, {order}, {fields}", {**kept, **orders[order], **shown[fields]}) for order in orders for fields in shown]
            found += [(f"{name}, {aggregate.partition(':')[0]}", {**kept, "options": {"aggregate": aggregate}})
                      for aggregate in ("count", "sum:word_count", "max:word_count", "group:word_count", "distinct:slug")]
        found += [(f"dates, {' and '.join(dates)}", {**base, "limit": 10, "options": {"date_column": "published_on", **dates}})
                  for dates in ({"date_from": "2026-09-05"}, {"date_to": "2026-09-05"},
                                {"date_from": "2026-09-03", "date_to": "2026-09-20"})]
        for order in orders:
            walk = {**base, **orders[order], "limit": 7}
            more = None
            while more := ask(cell, Request("a query that later requests continue", "query_records",
                                            {**walk, **({"more": more} if more else {})})).result["structuredContent"].get("continuation"):
                found.append((f"next page, {order}", {**walk, "more": more}))
    found.append(("missing", {"collection": "No such ledger"}))
    return [Request(f"records, {kind}", "query_records", arguments) for kind, arguments in found]


def other_requests() -> list[Request]:
    """What Python answers in either setting. The engine beside it must change none of these answers."""
    found = [Request(f"start page, {tool}", tool, arguments) for tool, arguments in START_PAGE]
    for number in range(1, 13):
        for kind, arguments in {
            "words": {"query": f"high water at station {number}"}, "one word": {"query": f"basin-{number}"},
            "few hits": {"query": f"reading {number}", "limit": 3}, "by type": {"query": f"station {number}", "types": ["insight"]},
            "by tag": {"query": "clear", "tags": [f"basin-{number % 9}"]}, "passages": {"query": f"Entry {number} of the log", "deep": True},
            "a title": {"query": f"Tide sample {number}"}, "nothing found": {"query": f"zzyzx{number}"},
        }.items():
            found.append(Request(f"search, {kind}", "search_memory", arguments))
    return found


class Memory:
    """The proportional memory of the worker and of its engine, several times a second."""

    def __init__(self, cell: cells.Cell):
        self.cell, self.samples, self.ended = cell, [], threading.Event()
        self.thread = threading.Thread(target=self.watch, daemon=True)

    def watch(self) -> None:
        while not self.ended.wait(0.2):
            try:
                child = self.cell.child()
                self.samples.append((pss(self.cell.worker.pid), pss(child) if child else 0))
            except (OSError, StopIteration):
                continue  # the engine ended between the two looks

    def __enter__(self) -> Memory:
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.ended.set()
        self.thread.join()

    def said(self) -> dict[str, int]:
        worker, engine = zip(*self.samples, strict=True)
        return {"worker": max(worker), "engine": max(engine), "both": max(map(sum, self.samples))}


def pss(pid: int) -> int:
    with open(f"/proc/{pid}/smaps_rollup", encoding="ascii") as said:
        return int(next(line for line in said if line.startswith("Pss:")).split()[1]) // 1024


class Run:
    """The answers of one setting on the frozen volume."""

    def __init__(self, cell: cells.Cell, setting: str | None, requests: list[Request] | None, count: int, pages: int):
        for name in ("vault", "host"):
            shutil.rmtree(cell.root / name)
            shutil.copytree(cell.root / "frozen" / name, cell.root / name, symlinks=True)
        self.after: dict[str, list[Answer]] = {}
        with cell.serving(setting), Memory(cell) as memory:
            cell.read()
            if requests is None:
                requests = page_requests(cell, pages) + record_requests(cell) + other_requests()
                random.Random(0).shuffle(requests)
                requests = [requests[number % len(requests)] for number in range(max(count, len(requests)))]
            self.requests = requests
            self.answers = [ask(cell, request) for request in requests]
            self.memory = memory.said()
            start = [Request(f"three at once, {tool}", tool, arguments) for tool, arguments in START_PAGE] * 3
            self.together = start + [request for request in requests if request.tool in COMMANDS][:60]
            with ThreadPoolExecutor(max_workers=3) as pool:
                self.answers += pool.map(lambda request: ask(cell, request, alone=False), self.together)
            # Two saves between two reads. The reads after them name only what the saves did not touch, and the new row.
            cell.save("After the reads")
            saved = ask(cell, Request("save a row", "add_record", {
                "collection": LEDGERS[LEDGER][0], "item": row(ROWS), "why": "Log a publication"}))
            if saved.refusal:
                raise RuntimeError(f"the row was not saved: {saved.result}")
            self.sample = [Request("records, the new row", "query_records", {
                "collection": LEDGERS[LEDGER][0], "filters": [{"column": "slug", "op": "eq", "value": f"entry-{ROWS}"}]})]
            self.sample += [request for request in requests if request.tool in COMMANDS and request.arguments][::12]
            self.ask_again(cell, "after two saves")
            cell.saved("After the reads")
            if setting == "on":
                self.kill(cell)
        if setting == "on":
            with cell.serving(setting):
                cell.read()
                self.ask_again(cell, "after a restart of the cell")
            with cell.serving("off"):
                cell.read()
                self.ask_again(cell, "after the way back by the setting")
                self.gone = cell.child() is None

    def ask_again(self, cell: cells.Cell, when: str) -> None:
        self.after[when] = [ask(cell, request) for request in self.sample]

    def kill(self, cell: cells.Cell) -> None:
        """End the engine while it holds a read, go on asking at once, and ask again when the next one serves."""
        pid = cell.child()
        os.kill(pid, signal.SIGSTOP)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(ask, cell, self.sample[0])
            time.sleep(0.1)
            self.held = not pending.done()
            os.kill(pid, signal.SIGKILL)
            first = pending.result()
        self.after["while the engine is gone"] = [first, *(ask(cell, request) for request in self.sample[1:])]
        cell.until(lambda: cell.child() not in (None, pid) and cell.engine_state() == "healthy")
        self.ask_again(cell, "after the engine came back")


def differences(one: Answer, other: Answer) -> set[str]:
    """The judge's classes. The text of a reply counts too, where it is not the same data once more."""
    def texts(answer: Answer) -> list:
        found = []
        for block in answer.result.get("content") or []:
            try:
                block = json.loads(block["text"])
            except (KeyError, ValueError):
                pass
            if block != answer.result.get("structuredContent"):
                found.append(block)
        return found

    found = set()
    for name, mine, theirs in (("", one.result.get("structuredContent"), other.result.get("structuredContent")),
                               ("text ", {"text": texts(one)}, {"text": texts(other)})):
        found |= {name + diff.cls for diff in classify({"reply": mine, "intents": {}}, {"reply": theirs, "intents": {}},
                                                       observed=(one.window, other.window))}
    return found | ({"tool error"} if one.result.get("isError") != other.result.get("isError") else set())


def compare(requests: list[Request], *answers: list[Answer]) -> dict:
    """The engine's answers against Python's first ones. Python's second ones show what changes by itself."""
    equal, wrong, itself = 0, Counter(), Counter()
    for request, first, second, engine in zip(requests, *answers, strict=True):
        own = differences(first, second)
        itself.update(f"{request.tool}: {cls}" for cls in own)
        # A page or a statement that differs between two answers of Python leaves nothing to compare with.
        found = {cls for cls in own if cls.removeprefix("text ") in BLOCKING} or differences(first, engine) - own
        wrong.update(f"{request.kind}: {cls}" for cls in found)
        equal += not found
    return {"asked": len(requests), "equal": equal, "wrong": dict(wrong), "changes by itself": dict(itself)}


def slowest(run: Run) -> dict[str, dict[str, float]]:
    """Milliseconds for each tool: the median, and what the slowest 5 % take at least. One request at a time."""
    times = defaultdict(list)
    for request, answer in zip(run.requests, run.answers, strict=False):
        times[request.tool].append((answer.window[1] - answer.window[0]) * 1000)
    return {tool: {"median": round(median(taken), 1), "slowest 5 %": round(quantiles(taken, n=20, method="inclusive")[-1], 1)}
            for tool, taken in sorted(times.items()) if len(taken) > 1}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("work", type=Path)
    parser.add_argument("--pages", type=int, default=6500)
    parser.add_argument("--requests", type=int, default=1000)
    given = parser.parse_args()
    binary = read_engine_client.engine_binary()
    if binary.is_file():  # the serving image: its own interpreter and engine, not a release made for a test
        cells.make_release = lambda *_: Path(sys.executable)
    else:
        binary = Path(os.environ["EVERMATTER_READ_ENGINE_BINARY"])
    given.work.mkdir(parents=True, exist_ok=True)
    cells.PREPARE = f"import sys; sys.path += {sys.path!r}; import rehearse_cell_engine; rehearse_cell_engine.seed(int(sys.argv[1]))"
    cell = cells.Cell(given.work, binary, given.pages)
    for name in ("vault", "host"):
        shutil.copytree(given.work / name, given.work / "frozen" / name, symlinks=True)

    off = Run(cell, None, None, given.requests, given.pages)
    control = Run(cell, None, off.requests, given.requests, given.pages)
    on = Run(cell, "on", off.requests, given.requests, given.pages)

    requests = off.requests + off.together
    results = {"with the engine": compare(requests, off.answers, control.answers, on.answers)}
    before = off.after["after two saves"], control.after["after two saves"]
    results |= {when: compare(off.sample, *before, answers) for when, answers in on.after.items()}
    by = Counter((request.tool, answer.by) for request, answer in zip(on.requests, on.answers, strict=False))
    engine = {command: len({request.key for request, answer in zip(on.requests, on.answers, strict=False)
                            if request.tool == command and answer.by == "core"}) for command in COMMANDS}
    kinds = {request.kind for request in requests}
    refused = Counter(f"{request.kind}: {answer.refusal}" for request, answer in zip(requests, off.answers, strict=True) if answer.refusal)
    checks = {f"every answer {when} is Python's": said["equal"] == said["asked"] for when, said in results.items()} | {
        f"{given.requests} requests of {KINDS} kinds": len(requests) >= given.requests and len(kinds) >= KINDS,
        "only the missing page and the missing ledger are refused": len(refused) == 2 and all("missing" in kind for kind in refused),
        "the engine held a read when it was killed": on.held,
        "no engine is left after the way back": on.gone,
        **{f"the engine answered {ENGINE_REQUESTS} different {command}": count >= ENGINE_REQUESTS for command, count in engine.items()},
    }
    print(json.dumps({
        "pages": given.pages, "requests": len(requests), "different": len({request.key for request in requests}), "kinds": len(kinds),
        "refused": refused, "comparisons": results, "different requests that the engine answered": engine,
        "answered with the engine on by": {" ".join(map(str, who)): count for who, count in sorted(by.items())},
        "milliseconds": {"off": slowest(off), "off again": slowest(control), "on": slowest(on)},
        "largest memory in MiB": {"off": off.memory, "off again": control.memory, "on": on.memory},
    }, indent=1))
    for name, held in checks.items():
        print("passed" if held else "FAILED", name)
    print(f"{sum(checks.values())} passed, {len(checks) - sum(checks.values())} failed")
    sys.exit(not all(checks.values()))


if __name__ == "__main__":
    main()
