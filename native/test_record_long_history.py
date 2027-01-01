"""A long history of one row says after each save of the engine what it says after Python's save.

A history is drawn from a fixed seed: 20 to 200 changes of one row, or of three rows that take turns. Values change and change
back, a field goes and comes again, times lie before the row, on one another and in the future, corrections are corrected, and
the row is taken back and returns. Python serves each call. The engine saves the same call on a copy of the store as that call
found it, and every table must then be equal, or the engine must have given the call back by a name. Python builds the totals,
the time indexes and the dates again from the rows alone. At the end both sides answer the same questions on the store.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_long_history.py``. It takes the binaries that
`test_record_totals.py` takes. ``HISTORY_SEEDS=10-90`` draws other histories, and ``HISTORY_STEPS=200`` longer ones.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import random
import shutil
import sqlite3
import subprocess
import threading
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import PATIENT, PUBLIC, engine_query, python_query
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_record_fields import _given
from test_record_save_calls import CORE, Both, manifest
from test_record_save_history import Clock
from test_record_saves import DRIVER
from test_record_saves import tool as public_tool
from test_record_totals import accounted, rebuilt, types

from evermatter import (
    capabilities,
    init,
    kbdir,
    read_engine_client,
    save_state_records,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.collection_store import (
    capability,
    connection,
    index_migrations,
    rollups,
    timeline_index,
    views,
    writer,
)

pytestmark = pytest.mark.timeout(3000)

WHY = "An invented vessel."
LEDGER, LEDGER_ID = "Quay ledger", "00000000-0000-4000-8000-000000000201"
PLAN, PLAN_ID = "Slipway plan", "00000000-0000-4000-8000-000000000202"


class History(Both):
    """A Python server on a new vault, with a copy of the store before and after each call (`test_record_save_calls.Both`)."""

    def __init__(self, root: Path, held: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock) -> None:
        self.root, self.held, self.server, self.clock = root, held, None, clock
        self.records = "Knowledge Base/Records" if (root / "Knowledge Base").exists() else "Records"
        self.plans = self.records.replace("Records", "Planning")
        self.calls, self._now = [], {}
        now, publish, terminal = self._now, views.PublicationBatch.publish, writer_lease.committed_terminal

        def begun(leaf: Any) -> Any:
            def held_open(writing: Any, *args: Any, **named: Any) -> Any:
                # The first transaction of the call has begun, so no projector comes between this copy and the save.
                if "name" in now and "thread" not in now and writing.connection.in_transaction:
                    now["thread"] = threading.get_ident()
                    self.copy(f"{now['name']}.sqlite")
                    self.copy_pages(now["name"])
                return leaf(writing, *args, **named)
            return held_open

        def publishing(batch: Any) -> Any:
            if now.get("thread") == threading.get_ident() and batch.committed:
                self.copy(f"{now['name']}.after")  # the last transaction of the call leaves it
            return publish(batch)

        def answering(*args: Any, **named: Any) -> Any:
            made = terminal(*args, **named)
            if "name" in now:
                now["terminal"] = json.loads(json.dumps(made))
            return made

        due = index_migrations.backfill_due

        def waiting(conn: Any) -> Any:
            """The builds of totals and time indexes go on only where a history says so."""
            return tuple((cid, projection, False, references, False, dates)
                         for cid, projection, _, references, _, dates in due(conn) if projection or references or dates)

        monkeypatch.setattr(index_migrations, "backfill_due", waiting)
        monkeypatch.setattr(views.PublicationBatch, "publish", publishing)
        for name in ("_identity", "_identified_collection"):  # a revision asks for the first, a row for the second
            monkeypatch.setattr(writer.CollectionWriter, name, begun(getattr(writer.CollectionWriter, name)))
        monkeypatch.setattr(writer_lease, "committed_terminal", answering)

    def build(self, collection_id: str, timed: list[str]) -> None:
        """Give the fields their time indexes, and build all that waits."""
        path = connection.store_path(self.root)
        with contextlib.closing(sqlite3.connect(path, isolation_level=None, timeout=60)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for field in timed:
                timeline_index.seed(accounted(conn), types(conn, collection_id), field, past_limit=True)
            while not rollups.backfill_batch(conn, collection_id, limit=500):
                pass
            while timeline_index.due(conn, collection_id):
                timeline_index.backfill(accounted(conn), types(conn, collection_id), limit=500)
            conn.execute("COMMIT")

    async def quiet(self, *kinds: str) -> None:
        """Wait until the pages are written, or those of these kinds."""
        only = f" AND kind IN ({','.join('?' * len(kinds))})" if kinds else ""
        for _ in range(1200):
            if not self.rows(f"SELECT 1 FROM projection_state WHERE (pending_sha256 IS NOT NULL OR state='pending'){only} LIMIT 1", *kinds):
                return
            await asyncio.sleep(0.02)

    async def ask(self, tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
        """Give Python the call and keep it for the engine. What Python says of a save that it made."""
        name = f"{len(self.calls):04}"
        # A save that adds a field starts from the page of the manifest. The service can also end that page between the two
        # copies of any other save, and `overtaken` does not follow it there.
        await self.quiet(*([] if (args.get("options") or {}).get("new_fields") else ["manifest"]))
        self.copy(f"{name}.sqlite")
        self.copy_pages(name)
        with capabilities.active_surface(PUBLIC):
            state = await asyncio.to_thread(save_state_records.state, self.root, plans="plan_item" in tool, call=args)
        state["record"]["vault"] = str(self.held / f"{name}.files")
        self._now.update(name=name)
        result = await self.server.call_tool(public_tool(tool), args, raise_on_error=False)
        now = dict(self._now)
        self._now.clear()
        after, made = self.held / f"{name}.after", now.get("terminal")
        is_saved = made is not None and after.exists() and made["leaf_result"]["outcome"] == "committed"
        given = _given(after, made) if is_saved else {
            **_given(after, None), "at_ns": self.clock.now_ns, "day": self.clock.text()[:10]}
        (self.held / f"{name}.json").write_text(json.dumps({
            "tool": tool, "args": args, "state": state, "given": given}, ensure_ascii=False), encoding="utf-8")
        self.calls.append((tool, name, args, (result.structured_content, made if is_saved else None)))
        return made["leaf_result"] if is_saved else None

    def overtaken(self, name: str) -> bool:
        """Whether the service had begun to write a page before the copy after Python's save was made. The engine's copy
        has no service, so the row of that page is taken from it. A save only marks a history page as waiting, so a text for
        it that waits to be written is the service's."""
        moved = """UPDATE projection_state AS p SET (published_row_version,published_sha256,pending_row_version,pending_sha256,state,install_json)=(
            SELECT e.published_row_version,e.published_sha256,e.pending_row_version,e.pending_sha256,e.state,e.install_json
            FROM engine.projection_state e WHERE e.path=p.path)
            WHERE kind IN ('summary','view') AND EXISTS(SELECT 1 FROM engine.projection_state e WHERE e.path=p.path AND e.pending_sha256 IS NULL
            AND e.pending_row_version IN (p.pending_row_version,p.published_row_version) AND e.install_json IS NOT p.install_json)
            OR kind='history' AND state='pending' AND pending_sha256 IS NOT NULL AND EXISTS(SELECT 1 FROM engine.projection_state e
            WHERE e.path=p.path AND e.state='pending' AND e.pending_sha256 IS NULL AND e.published_sha256 IS p.published_sha256)"""
        with contextlib.closing(sqlite3.connect(self.held / f"{name}.after")) as conn:
            conn.execute("ATTACH ? AS engine", (str(self.held / f"{name}.sqlite"),))
            changed = conn.execute(moved).rowcount
            conn.commit()
        return changed > 0

    def judged(self, driver: str) -> tuple[Counter[str], list[str]]:
        """Let the engine save each call. What became of the calls, and how the engine's saves differ from Python's."""
        ran = subprocess.run(  # noqa: S603
            [driver, "--exact", DRIVER, "--ignored", "--nocapture"], check=False, capture_output=True, text=True,
            env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(self.held)})
        fates, faults = Counter(), []
        saves = [name for _, name, _, (_, terminal) in self.calls if terminal]
        # Each save is compared with Python's in every table. The rebuild asks more of the time than all the rest does, so
        # a short run has it at some of them, and at the last, which has what the saves before it left.
        rebuilding = {*(saves if os.environ.get("HISTORY_STEPS") else saves[::5]), *[
            name for name in saves if (self.held / f"{name}.made").exists()
            and "refused" not in json.loads((self.held / f"{name}.made").read_text(encoding="utf-8"))][-1:]}
        for tool, name, args, (reply, terminal) in self.calls:
            answer = self.held / f"{name}.made"
            said = f"{name} {tool} {json.dumps(args, ensure_ascii=False)[:1200]}\n"
            fates[f"{tool} calls"] += 1
            if not answer.exists():
                faults.append(f"{said}the engine gave no answer: {ran.stderr[-1500:]}")
                continue
            made = json.loads(answer.read_text(encoding="utf-8"))
            if "refused" in made:
                fates[f"{made['refused']}{'' if terminal else ', as Python'}"] += 1
                if made["refused"] == "store_error":
                    faults.append(f"{said}store_error")
                continue
            fates[f"{tool} saved"] += 1
            if terminal is None:
                faults.append(f"{said}Python does not save it: {json.dumps(reply)[:700]}")
                continue
            made["terminal"].setdefault("_worker_advice_unavailable", None)  # a row that is taken back gets no advice
            if self.overtaken(name):
                fates["page written before the copy"] += 1
            try:
                fault = self._difference(name, terminal, made["terminal"], True)
                if name in rebuilding:
                    fault += "\n".join(rebuilt(self.held / f"{name}.sqlite"))
            except Exception as error:  # noqa: BLE001 - Python's own check of a chain fails in many ways
                fault = f"Python cannot follow the engine's save: {type(error).__name__}: {error}"
            if fault:
                faults.append(said + fault[:4000])
        return fates, faults


LONG = "\u6e2f" * 1300
#: The values that a history draws from, and the ones that the engine leaves to Python.
POOLS: dict[str, list[Any]] = {
    "number": [0, 1, 1.0, -1, 0.0, -0.0, 0.1, 0.2, 0.1 + 0.2, 2.5, 1 / 3, 1e-4, 999999999999999.9, 2**53, 2**53 + 1, 2**63 - 1, -(2**63),
               1200.0, 4.35, 8_800_000_001 / 1024, 65_537 / 131_072],
    "integer": [0, 1, -1, 7, 2**31, 2**53, 2**53 + 1, 2**63 - 1, -(2**63)],
    "boolean": [True, False],
    "date": ["2026-03-02", "2026-03-08", "2026-03-09", "2025-12-28", "2025-12-29", "2026-01-01", "2024-02-29", "9999-12-31", "0001-01-01"],
    "datetime": ["2026-03-01T23:30:00Z", "2026-03-02T00:00:00Z", "2026-03-02T00:00:00+14:00", "2025-12-31T23:59:59.5Z", "2026-03-08T12:00:00-00:00",
                 "2026-01-01T00:00:00.500000+00:00", "1969-12-31T23:59:59.999999Z", "2026-03-01T22:00:00-02:00", "2026-03-02T00:00:00.0Z"],
    "enum": ["sloop", "ketch", "\u00c9toile", "1"],
    "string": ["", " ", "a", "B", "caf\u00e9", "cafe\u0301", "a\u0323\u0308", "\u00e4\u0323", "\U0001f30a", "\u05d0\u05d1", "null", "1", "1.0", "true", "2026-03-02", "two\nlines",
               "\"q\" \\ /", "~", LONG, "#", "- a"],
}
ODD: dict[str, list[Any]] = {
    "number": [1e308, 5e-324, 2**63, 1e15, 1e16, True, "1"], "integer": [2**63, 1.0, 2.5, True, "3"], "boolean": [1, "true"],
    "date": ["2026-02-30", "2026-W10-1"], "datetime": ["2026-03-02T10:00:00"], "enum": ["outside", 1], "string": ["two\r\nlines", "tab\there", 1, True]}
BODIES = ["", "Seen from the pier.\n", "Seen again.\r\n\n`<b>` e\u0301\n", "---\nx: 1\n---\n", "line\n" * 60, "Seen from the pier."]
KEYS = ["heron one", "Heron One", "brent \u00e9", "brent e\u0301", "10", "true"]
REDUCTIONS = {"number": ["count", "sum", "avg", "min", "max", "latest"], "integer": ["count", "sum", "avg", "min", "max", "latest"], "boolean": ["count", "latest"]}
TITLES = ["Dredge the basin", "Paint the rail", "\u00c9tude of the piles", "E\u0301tude of the rails", "Count the piles"]


class Drawn:
    """The calls of one history, as chance gives them."""

    def __init__(self, book: History, seed: int, steps: int) -> None:
        self.book, self.draw, self.steps = book, random.Random(seed), steps  # noqa: S311
        self.shape = ["totals", "fields", "plan"][seed % 3]
        # Only rows that share a bucket show whether a value that left it is still counted.
        self.width = 1 if self.draw.random() < (0.25 if self.shape == "totals" else 0.6) else 3
        self.odd = self.draw.choice([0, 0, 0, 0.02])
        #: The name of each row, its key in the store (None while it is gone), and what each save of it said.
        self.keys: dict[int, str | None] = {}
        self.names: dict[int, str] = {}
        self.said: dict[int, list[tuple[str, dict[str, Any]]]] = {}
        self.times: list[str] = []
        self.fields: dict[str, dict[str, Any]] = {}
        self.pools: dict[str, list[Any]] = {}
        self.new = iter(["draught", "keel laid", "\u00e9tat", "mast"])

    def chance(self, part: float) -> bool:
        return self.draw.random() < part

    def value(self, name: str) -> Any:
        kind = self.fields[name]["type"]
        if self.chance(0.12):
            return None
        if kind == "array":
            return [self.draw.choice(["north", "south", "caf\u00e9", "cafe\u0301", ""]) for _ in range(self.draw.randrange(4))]
        if kind == "object":
            return {key: self.draw.choice(["Ines", "Ola", 1, 1.5, True, -0.0]) for key in self.draw.sample(["name", "Name", "since", "\ufb01n"], self.draw.randrange(4))}
        if kind == "numbers":
            return [self.number() for _ in range(self.draw.choice([0, 1, 5, 40]))]
        if kind == "number" and self.chance(0.25):
            return self.number()
        return self.draw.choice(ODD[kind] if self.chance(self.odd) else self.pools[name])

    def number(self) -> float:
        """Any number that the engine writes: 0.0001 up to 10^15, with every digit that a float has."""
        return self.draw.choice([-1, 1]) * self.draw.uniform(1, 10) * 10.0 ** self.draw.randint(-4, 13)

    def declare(self, name: str, kind: str) -> None:
        self.fields[name] = {"type": kind, **({"enum": POOLS["enum"]} if kind == "enum" else {})}
        if kind in POOLS:
            self.pools[name] = self.draw.sample(POOLS[kind], min(len(POOLS[kind]), 2 if kind == "date" else self.draw.choice([2, 3, 6])))

    def when(self, chance: float = 0.6) -> dict[str, Any]:
        """The time that a call states. A history has few times, so that they fall on one another."""
        draw = self.draw
        if not self.chance(chance):
            return {}
        if len(self.times) < 7 or self.chance(0.05):
            now = dt.datetime.fromtimestamp(self.book.clock.now_ns // 10**9, dt.UTC)
            day = draw.choice([*(now.date() - dt.timedelta(days=back) for back in (-1, 0, 0, 1, 1, 2, 3, 30)),
                               dt.date(2026, 1, 1), dt.date(2025, 12, 31), dt.date(2024, 2, 29), dt.date(1969, 12, 31)])
            self.times.append(draw.choice([
                f"{day}", f"{day}", f"{day}T00:00:00Z", f"{day}T23:59:59Z", f"{day}T23:59:59.999999Z", f"{day}T23:30:00-02:00", f"{day}T00:30:00+02:00",
                f"{day}T12:00:00+00:00", now.strftime("%Y-%m-%dT%H:%M:%SZ"), (now - dt.timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")]))
        return {"effective_at": draw.choice(self.times)}

    def changes(self, row: int) -> dict[str, Any]:
        """New values, values of an earlier save, or the ones that the row has."""
        draw, said = self.draw, self.said.get(row)
        if said and self.chance(0.25):
            _, old = draw.choice(said[-6:])
            names = [name for name in old if name in self.pools]
            if names:
                return {name: old[name] for name in draw.sample(names, draw.randint(1, min(3, len(names))))}
        names = draw.sample(list(self.fields), min(len(self.fields), draw.choice([1, 1, 1, 2, 3])))
        return {name: self.value(name) for name in names}

    async def begin(self) -> None:
        if self.shape == "plan":
            return await self.begin_plan()
        draw = self.draw
        kinds = {"day": "date", "at": "datetime", "tons": "number", "crew": "integer", "afloat": "boolean", "rig": "enum", "note": "string", "Note": "string"}
        for name in draw.sample(list(kinds), draw.randint(4, 8)):
            self.declare(name, kinds[name])
        if self.shape == "fields":
            self.declare("berths", "array")
            self.declare("keeper", "object")
            self.declare("soundings", "numbers")
        else:
            for name in ("day", "tons"):
                self.declare(name, kinds[name])
        said = {"vessel": "{type: string, required: true}"}
        for name, spec in self.fields.items():
            items = {"array": "string", "numbers": "number"}.get(spec["type"])
            said[name] = f"{{type: array, items: {{type: {items}}}}}" if items else json.dumps(spec, ensure_ascii=False)
        more, days = "", [name for name, spec in self.fields.items() if spec["type"] in ("date", "datetime")]
        if days and self.chance(0.5):
            more += f"dated: {{due: {draw.choice(days)}}}\n"
        if self.shape == "totals":
            totals = {}
            for number in range(draw.randint(1, 4)):
                time = draw.choice(days)
                others = [name for name in self.fields if name != time]
                totals[f"total_{number}"] = {
                    "bucket": draw.choice(["day", "week"]), "timestamp": time, "group_by": draw.sample(others, draw.choice([0, 0, 1, 2])),
                    "values": {name: REDUCTIONS.get(self.fields[name]["type"], ["count", "min", "max", "latest"]) for name in draw.sample(others, draw.randint(1, len(others)))}}
            more += f"rollups: {json.dumps(totals, ensure_ascii=False)}\n"
        await self.book.create(LEDGER, manifest(1, LEDGER, said, key="vessel", more=more))
        if self.shape == "totals":
            timed = draw.sample(list(self.fields), draw.randint(1, len(self.fields)))
            await asyncio.to_thread(self.book.build, LEDGER_ID, timed)
        for row in range(self.width):
            self.names[row], self.keys[row] = f"{KEYS[row]}", None

    async def begin_plan(self) -> None:
        for name, kind in {"due": "datetime", "put_off": "date", "assignee": "string", "weight": "number"}.items():
            self.declare(name, kind)
        said = {**CORE, **{name: json.dumps(spec) for name, spec in self.fields.items()}, "window_start": "{type: date}", "window_end": "{type: date}"}
        more = "dated: {due: due}\nfollow_up: {owner: assignee, deferred_until: put_off, vault_owner_default: true}\n"
        self.has_totals = self.chance(0.5)
        if self.has_totals:
            more += ("rollups:\n  due_weeks: {bucket: week, timestamp: due, group_by: [status], values: {priority: [count, latest], weight: [sum, max, min, avg]}}\n"
                     "  starts: {bucket: day, timestamp: window_start, group_by: [parent], values: {title: [min, max], weight: [latest]}}\n")
        await self.book.create(PLAN, manifest(2, PLAN, said, more=more, plan=True), plan=True)
        if self.has_totals:
            await asyncio.to_thread(self.book.build, PLAN_ID, ["status", "parent", "due", "weight", "lifecycle"])
        agreed = {"status": "active", "commitment": "committed", "horizon": "quarter"}
        self.items: dict[str, str] = {}
        for name, title, item in (("up one", TITLES[0], {"kind": "outcome"}), ("up two", TITLES[1], {"kind": "outcome"}),
                                  ("work", TITLES[2], {"kind": "initiative", "parent": "@up one"}), ("below", TITLES[4], {"kind": "work-item", "parent": "@work"})):
            made = await self.book.ask("add_plan_item", {"collection": PLAN, "why": WHY, "item": {"title": title, **agreed, **self.linked(item)}})
            if made is not None:
                self.items[name] = made["plan_id"]

    def linked(self, item: dict[str, Any]) -> dict[str, Any]:
        return {name: f"evermatter://plan/{PLAN_ID}/{self.items.get(value[1:], PLAN_ID)}" if str(value).startswith("@") else value
                for name, value in item.items()}

    async def step(self) -> None:
        self.book.clock.goes_on()
        await (self.plan_step() if self.shape == "plan" else self.record_step())

    async def plan_step(self) -> None:
        draw = self.draw
        if self.chance(0.06):
            title = f"{draw.choice(TITLES)} {len(self.book.calls)}"
            await self.book.ask("add_plan_item", {"collection": PLAN, "why": WHY, "item": self.linked({
                "title": title, "kind": "initiative", "status": "waiting", "commitment": "committed", "horizon": "quarter", "parent": draw.choice(["@up one", "@up two"])})})
            return
        name = "work" if self.width == 1 and self.chance(0.8) else draw.choice(list(self.items))
        args = {"collection": PLAN, "why": WHY, "plan_item": self.book.id_of(self.items[name])}
        dice = draw.random()
        dates = ["2026-01-01", "2026-01-31", "2026-02-28", "2025-12-31", None]
        if dice < 0.3:
            args["status"] = draw.choice(["active", "waiting", "completed", "cancelled", "planned", "candidate"])
        elif dice < 0.4:
            args["changes"] = {"lifecycle": draw.choice(["active", "active", "archived"])}
        elif dice < 0.5 and name in ("work", "below"):
            args["changes"] = self.linked({"parent": draw.choice(["@up one", "@up two"] if name == "work" else ["@work"])})
        elif dice < 0.62:
            args["changes"] = {name: draw.choice(dates) for name in draw.sample(["window_start", "window_end"], draw.randint(1, 2))}
        elif dice < 0.72:
            args["body"] = draw.choice(BODIES)
        elif dice < 0.76:
            args["changes"] = {"title": f"{draw.choice(TITLES)} {name}"}
        elif dice < 0.86:
            args["changes"] = {"priority": draw.choice(["high", "low", "critical", None]), "health": draw.choice(["on-track", "at-risk", None])}
        else:
            args["changes"] = {name: self.value(name) for name in draw.sample(list(self.fields), draw.randint(1, 3))}
            if self.chance(0.2):
                args["body"] = draw.choice(BODIES)
        await self.book.ask("edit_plan_item", args)

    async def record_step(self) -> None:
        draw, book = self.draw, self.book
        row = draw.randrange(self.width)
        args: dict[str, Any] = {"collection": LEDGER, "why": WHY}
        options: dict[str, Any] = {}
        key = self.keys[row]
        body = {"body": draw.choice(BODIES)} if self.chance(0.12) else {}
        if key is None:
            values = {name: self.value(name) for name in self.fields if self.chance(0.6)}
            args |= {"item": {"vessel": self.names[row], **values}, **self.when(0.25 if row in self.said else 0.7), **body}
            made = await book.ask("add_record", self.with_new(args, "item"))
            if made is not None:
                self.keys[row] = made["item_key"]
                self.kept(row, made, args["item"])
            return
        dice = draw.random()
        if dice < 0.08:
            await book.ask("change_records", {"operation": "records.retract", "arguments": {**args, "item_id": book.id_of(key)}})
            if not book.rows("SELECT 1 FROM items WHERE item_key=?", key):
                self.keys[row] = None
            return
        if dice < 0.1:
            # A new row under a name that a row had before it got another one.
            await book.ask("add_record", {**args, "item": {"vessel": draw.choice(KEYS), **self.changes(row)}})
            return
        args["record"] = book.id_of(key)
        if dice < 0.32 and self.said[row]:
            transition, old = draw.choice(self.said[row][-1:] * 3 + self.said[row][-8:])
            options["corrects"] = transition
            names = [name for name in old if name in self.fields]
            changes = {name: self.value(name) for name in draw.sample(names, min(len(names), draw.randint(0, 2)))}
            args |= {"changes": changes, **self.when(0.3 if changes else 1), "options": options}
        elif dice < 0.37:
            # Another row can have the name, or have had it before it was taken back.
            name = draw.choice([*KEYS, "gannet two"])
            args |= {"changes": {"vessel": name, **(self.changes(row) if self.chance(0.3) else {})}, **self.when(0.3)}
        elif dice < 0.39:
            args["changes"] = {}  # Python refuses a change that names nothing
        else:
            args |= {"changes": self.changes(row), **self.when()}
        made = await book.ask("edit_record", self.with_new(args, "changes") if "corrects" not in options else args)
        if made is not None:
            self.names[row] = args["changes"].get("vessel", self.names[row])
            self.kept(row, made, args["changes"])

    def with_new(self, args: dict[str, Any], where: str) -> dict[str, Any]:
        """The call, with a field that the collection does not have yet."""
        if self.shape == "fields" and len(self.book.calls) > 5 and self.chance(0.06) and (name := next(self.new, None)):
            kind = self.draw.choice(["number", "string", "boolean"])
            args[where][name] = self.draw.choice({"number": [1.5, 7], "string": ["shallow", "caf\u00e9"], "boolean": [True]}[kind])
            args["options"] = {"new_fields": [name]}
            self.declare(name, kind)
        return args

    def kept(self, row: int, made: dict[str, Any], values: dict[str, Any]) -> None:
        if "timeline" in made and "transition_id" in made["timeline"]:
            self.said.setdefault(row, []).append((made["timeline"]["transition_id"], dict(values)))


def questions(calls: Drawn, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What both sides are asked on the store that the history left, which has the ``rows``."""
    asked: list[dict[str, Any]] = [{}, {"limit": 1}, {"options": {"aggregate": "count"}}, {"timeline": {"field": "vessel"}}]
    for name, spec in calls.fields.items():
        asked += [{"sort_by": name}, {"sort_by": name, "descending": True, "columns": ["vessel", name]}, {"filters": [{"column": name, "op": "missing"}]}]
        if spec["type"] in REDUCTIONS or spec["type"] in ("date", "enum", "string"):
            # The engine's reply holds no integer outside 64 bits (`json.rs`), so the two that show a value are left out then.
            is_wide = any(type(row.get(name)) is int and abs(row[name]) >= 2**63 for row in rows)
            asked += [{"options": {"aggregate": f"{how}:{name}"}} for how in ("sum", "avg", "min", "max", *(() if is_wide else ("distinct", "group")))]
        for value in calls.pools.get(name, [])[:2]:
            asked += [{"filters": [{"column": name, "op": op, "value": value}]} for op in ("eq", "gte", "ne")]
    return [{"collection": LEDGER, **each} for each in asked]


@pytest.fixture(params=["nested", "root"])
def vault(request, monkeypatch) -> Path:
    """A new vault in either layout."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout(request.param))
    root = request.getfixturevalue("vault_root")
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})
    return root


def _histories() -> list[tuple[str, int]]:
    """The layout and the seed of each history. The first of these finds an engine that keeps a value which was edited away
    in a total, and the last one an engine that takes a wrong value for the one before a time."""
    if named := os.environ.get("HISTORY_SEEDS"):
        first, _, last = named.partition("-")
        return [(layout, seed) for layout in ("nested", "root") for seed in range(int(first), int(last or first) + 1)]
    return [("nested", 6), ("root", 5), ("root", 6)]


@pytest.mark.parametrize(("vault", "seed"), _histories(), indirect=["vault"])
def test_a_long_history_of_a_row_is_pythons(seed: int, vault, binary, engine, tmp_path, monkeypatch) -> None:  # noqa: F811
    """Catches a lost or doubled change, an older value that is shown as the present one, a total that still counts a value
    which was edited away, and a reply of the engine about such a row that is not Python's."""
    held = tmp_path / "saves"
    held.mkdir()
    seed = 2 * seed + (not (vault / "Knowledge Base").exists())
    clock = Clock(random.Random(seed), monkeypatch)  # noqa: S311
    book = History(vault, held, monkeypatch, clock)
    reader = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    reader.reopen_store(1)
    fates, faults = Counter(), []

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as book.server:
            calls = Drawn(book, seed, 0)
            steps = int(os.environ.get("HISTORY_STEPS", "0")) or calls.draw.randint(20, 25)
            await calls.begin()
            for _ in range(steps):
                await calls.step()
            rows = [] if calls.shape == "plan" else (await python_query(book.server, {"collection": LEDGER}))["rows"]
            for args in [] if calls.shape == "plan" else questions(calls, rows):
                theirs = await python_query(book.server, args)
                ours = await asyncio.to_thread(engine_query, reader, vault, args)
                fates[f"read {ours.reason or 'served'}"] += 1
                if ours.status == "not_served":
                    continue
                if json.dumps(ours.reply) != json.dumps(theirs):
                    faults.append(f"{args}\npython: {json.dumps(theirs)[:1500]}\nengine: {json.dumps(ours.reply)[:1500]}")
            fates[f"{calls.shape} {calls.width}"] += 1

    asyncio.run(run())
    saves, wrong = book.judged(binary)
    fates += saves
    shutil.rmtree(held)
    print(f"seed {seed}: {json.dumps(dict(sorted(fates.items())))}")
    assert not faults + wrong, "\n\n".join(faults + wrong)
    saved, asked = (sum(count for name, count in fates.items() if name.endswith(end)) for end in (" saved", " calls"))
    assert saved * 3 > asked > 0, fates
    assert fates["read served"] > 0 or fates["add_plan_item saved"] > 0, fates
