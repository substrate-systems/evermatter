"""Generate and count a cell's private night reads."""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime

from . import read_door, request_budget
from .cell_read_comparison import COMMANDS, IDLE_SECONDS, PAGE, RECORDS, Pair, ReadRequest
from .read_door_ingress import SAMPLE_PAUSE

TARGET = 300
MARGIN = 30
MINIMUM = 30
RESTART_READS = 20
NIGHT_END_HOUR = 6


@dataclass
class Progress:
    """Distinct matching requests for one uninterrupted attempt at a night."""

    seen: set[bytes] = field(default_factory=set)
    equal: set[bytes] = field(default_factory=set)
    margin: int = 0

    def observe(self, key: bytes, match: bool) -> None:
        if key in self.equal or (key in self.seen and not match):
            return
        if key not in self.seen and len(self.equal) >= TARGET:
            self.margin += 1
        # The small-cell rule only depends on exact cardinality below the target.
        if len(self.seen) < TARGET + MARGIN:
            self.seen.add(key)
        if match and len(self.equal) < TARGET:
            self.equal.add(key)

    def complete(self, *, exhausted: bool) -> bool:
        if len(self.equal) >= TARGET:
            return exhausted or self.margin >= MARGIN
        return exhausted and MINIMUM <= len(self.equal) == len(self.seen) < TARGET


class Cursor:
    """An indexed walk from the date's position to the end and back to that position."""

    def __init__(self):
        self.start = None
        self.after = ""
        self.wrapped = False

    def next(self, *, start, first):
        if self.start is None:
            self.start = start()
            if self.start is None:
                return None
            self.after = self.start
            return self.start
        following = first(self.after)
        if following is None and not self.wrapped:
            self.wrapped = True
            following = first("")
        if following is None or (self.wrapped and following >= self.start):
            return None
        self.after = following
        return following


class Inventory:
    def __init__(self, worker, command: str, day: int):
        self.worker = worker
        self.command = command
        self.day = day
        self.cursor = Cursor()
        self.forms = deque()
        self.exhausted = False
        self.current_fields = None

    def _page(self, view):
        table = view._trusted("store_pages_meta")  # noqa: SLF001 - same page inventory as pages_after

        def start():
            count, = view.connection.execute(f"SELECT count(*) FROM {table}").fetchone()
            if not count:
                return None
            row = view.connection.execute(
                f"SELECT path FROM {table} ORDER BY path LIMIT 1 OFFSET ?", (self.day % count,),
            ).fetchone()
            return row[0] if row else None

        def first(after):
            rows = view.pages_after(after=after, limit=1)
            return rows[0].path if rows else None

        return self.cursor.next(start=start, first=first)

    def _collection(self, view):
        conn = view.connection

        def start():
            count, = conn.execute("SELECT count(*) FROM collections").fetchone()
            if not count:
                return None
            row = conn.execute("SELECT collection_id FROM collections ORDER BY collection_id LIMIT 1 OFFSET ?",
                               (self.day % count,)).fetchone()
            return row[0] if row else None

        def first(after):
            row = conn.execute("SELECT collection_id FROM collections WHERE collection_id>? ORDER BY collection_id LIMIT 1",
                               (after,)).fetchone()
            return row[0] if row else None

        return self.cursor.next(start=start, first=first)

    def next(self):
        from .collection_store import governance
        from .governance.principal import cloud_owner_principal, request_scope
        from .vault_store import read

        if self.forms:
            return self.forms.popleft()
        if self.exhausted:
            return None
        root = self.worker.root
        who = cloud_owner_principal(self.worker.owner.cell_id, surface="mcp")
        with (request_scope(who), read_door.collecting_marks(private=True),
              read.snapshot(root, join_request=False, holder="cell read comparison inventory") as view):
            if not self.worker.owner.valid(root):
                return None
            if self.command == PAGE:
                path = self._page(view)
                if path is not None:
                    self.forms.append({"path": path, "units": True})
                    return {"path": path}
            else:
                cid = self._collection(view)
                if cid is not None:
                    store = view.connection.execute("SELECT value FROM store_meta WHERE key='store_id'").fetchone()
                    if store is None:
                        return None
                    with closing(governance.OperationAuthorization(root, view.connection, mutation=False)) as operation:
                        manifests = operation.released_manifests([cid], store_id=store[0], limit=read_door.BODY_BYTES)
                    manifest, _ = manifests[cid]
                    self.current_fields = manifest.schema.fields
                    return {"action": "query", "collection": cid, "limit": 1}
        self.exhausted = True
        return None

    def follow(self, arguments: dict, worker_reply: bytes | None) -> None:
        if worker_reply is None:
            return
        result = json.loads(worker_reply)["data"]
        if self.command == PAGE:
            path = arguments["path"]
            if arguments.get("units"):
                units = result.get("units")
                if isinstance(units, list) and units and isinstance(ref := units[0].get("unit_ref"), str):
                    self.forms.append({"path": path, "unit_ref": ref})
            elif len(arguments) == 1:
                cited = result.get("cited_by")
                window = result.get("window")
                if isinstance(cited, dict) and isinstance(token := cited.get("continuation"), str):
                    self.forms.append({"path": path, "continuation": token})
                elif isinstance(window, dict) and type(offset := window.get("next_offset")) is int:
                    self.forms.append({"path": path, "offset": offset})
        elif "filters" not in arguments and "sort_by" not in arguments:
            rows = result.get("rows")
            if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
                return
            row = rows[0]
            fields, self.current_fields = self.current_fields, None
            if fields is None:
                return
            from .query_engine import legacy

            for name in fields:
                value = row.get(name)
                if not _small_scalar(value):
                    continue
                filters = [{"column": name, "op": "eq", "value": value}]
                legacy.normalize(columns_available=set(fields), filters=filters)
                self.forms.append({**arguments, "filters": filters})
                if not any("sort_by" in form for form in self.forms):
                    legacy.normalize(columns_available=set(fields), sort_by=name)
                    self.forms.append({**arguments, "sort_by": name})


def _small_scalar(value) -> bool:
    return type(value) in (bool, float, int) or isinstance(value, str) and len(value.encode()) <= 128


class IdleCheckpoint(request_budget.ReadCheckpoint):
    def __init__(self, worker, budget):
        super().__init__(budget, bound_store_reads=True, bound_disclosure=True)
        self.worker = worker
        self.epoch = worker.traffic.request_epoch()

    def __call__(self) -> None:
        if not self.worker.idle() or self.epoch != self.worker.traffic.request_epoch():
            raise request_budget.ReadBudgetExhausted()
        super().__call__()


class Night:
    def __init__(self, worker, *, now=lambda: datetime.now(UTC), clock=time.monotonic):
        self.worker = worker
        self.now = now
        self.clock = clock
        self.day = None
        self.next = 0.0
        self.commands = deque()
        self.inventories = {}
        self.progress = {}
        self.finished: set[str] = set()
        self.restart_due: set[str] = set()
        self.after_restart: dict[str, set[bytes]] = {}
        self.revisions: dict[str, tuple] = {}

    def open_day(self, day: int):
        self.day = day
        self.next = 0.0
        self.commands = deque(COMMANDS)
        self.inventories = {name: Inventory(self.worker, name, day) for name in COMMANDS}
        self.progress = {name: Progress() for name in COMMANDS}
        self.finished.clear()
        self.restart_due.clear()
        self.after_restart.clear()
        self.revisions.clear()

    def _eligible(self, command):
        counters = self.worker.driver.counters
        return (read_door.switch(command) != "off" and not counters.closed(command)
                and not counters.active(command) and command not in self.finished)

    async def tick(self):
        from .collection_store import served_import

        now = self.now()
        day = now.date().toordinal()
        if self.day != day:
            self.open_day(day)
        worker = self.worker
        if (now.hour >= NIGHT_END_HOUR or self.clock() < self.next or not worker.idle(IDLE_SECONDS)
                or not worker.ready() or not (self.restart_due or any(map(self._eligible, COMMANDS)))):
            return
        if not worker.admits() or await asyncio.to_thread(served_import.pending_intent, worker.root) is not None:
            return
        if not worker.driver.slot.acquire(blocking=False):
            return
        start = self.clock()
        try:
            if self.restart_due and not self.after_restart:
                for command in tuple(self.restart_due):
                    self.finished.discard(command)
                    self.inventories[command] = Inventory(worker, command, day)
                    self.after_restart[command] = set()
                    self.revisions.pop(command, None)
                if not await worker.restart():
                    self.finished.update(self.restart_due)
                    self.after_restart.clear()
                self.restart_due.clear()
                return
            for _ in COMMANDS:
                name = self.commands[0]
                self.commands.rotate(-1)
                if self._eligible(name):
                    try:
                        await asyncio.to_thread(self._one, name)
                    except request_budget.ReadBudgetExhausted:
                        if name in self.after_restart:
                            self.finished.add(name)
                            del self.after_restart[name]
                        else:
                            self.inventories[name] = Inventory(worker, name, self.day)
                            self.progress[name] = Progress()
                    return
        finally:
            self.next = self.clock() + max(1.0, SAMPLE_PAUSE * (self.clock() - start))
            worker.driver.abandon()

    def _one(self, name):
        from .command_surface import _released_projection, mcp_call_arguments
        from .commands import PRODUCT_COMMANDS
        from .governance.principal import cloud_owner_principal

        worker = self.worker
        command = next(command for command in PRODUCT_COMMANDS if command.name == name)
        with request_budget.bound_to(read_door.COPY_MS / 1000) as budget:
            with request_budget.checking(IdleCheckpoint(worker, budget)):
                self._pair(name, command, mcp_call_arguments, _released_projection, cloud_owner_principal)

    def _pair(self, name, command, mcp_call_arguments, projection, owner_principal):
        worker, driver = self.worker, self.worker.driver
        state = worker.moment()
        if name in self.revisions and state != self.revisions[name]:
            # A small inventory has to be complete at a single known state. There is
            # no durable sweep cursor and an active qualification needs no sweep.
            if name in self.after_restart:
                self.finished.add(name)
                del self.after_restart[name]
                return
            self.progress[name] = Progress()
            self.inventories[name] = Inventory(worker, name, self.day)
        self.revisions[name] = state
        inventory = self.inventories[name]
        offered = inventory.next()
        if offered is None:
            if inventory.exhausted and name not in self.after_restart:
                self._settle(name, exhausted=True)
            self.finished.add(name)
            self.after_restart.pop(name, None)
            return
        arguments = mcp_call_arguments(command, 1, offered)
        distinct = driver.distinct(arguments)
        if distinct is None:
            self.finished.add(name)
            self.after_restart.pop(name, None)
            return
        who = owner_principal(worker.owner.cell_id, surface="mcp")

        def render(reply, _engine):
            return projection(command, worker.root, arguments, reply, omit_rendered=True)

        request = ReadRequest(command, arguments, who, None, render, worker.owner)

        def run():
            python, engine = worker.both(request)
            inventory.follow(offered, python.body)
            return python, engine

        result = driver.compare(Pair(name, run, state, self.clock() + read_door.SETTLE_SECONDS))
        request_budget.checkpoint()
        if self.now().hour >= NIGHT_END_HOUR or self.now().date().toordinal() != self.day:
            return
        if name in self.after_restart:
            if not result.equal:
                self.finished.add(name)
                del self.after_restart[name]
                return
            matches = self.after_restart[name]
            matches.add(distinct)
            if len(matches) >= RESTART_READS:
                driver.counters.activate(name)
                self.finished.add(name)
                del self.after_restart[name]
        elif not driver.counters.closed(name):
            self.progress[name].observe(distinct, result.equal)
            self._settle(name, exhausted=False)

    def _settle(self, name, *, exhausted: bool):
        if self.progress[name].complete(exhausted=exhausted):
            self.restart_due.add(name)
            self.finished.add(name)
