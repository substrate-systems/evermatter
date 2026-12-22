"""Counts the work of one call: Python steps through `sys.monitoring`, and the plan of each SQL statement.

A count of Python steps cannot see an indexed lookup turn into a full scan inside SQLite, so the two are read
together. Install `Clock` and `Counter` before the product is imported: they wrap what the product looks up.
"""

from __future__ import annotations

import os
import re
import sqlite3
import sys
import threading
import time
from collections import Counter as Tally
from pathlib import Path
from types import CodeType
from typing import Any

_LITERAL = re.compile(r"'(?:[^']|'')*'|(?<![\w?])-?\d+(?:\.\d+)?\b")
_LIST = re.compile(r"\(\s*\?(?:\s*,\s*\?)+\s*\)")
_GENERATED = re.compile(r"\btv_[0-9a-f]{16}_")  # a temporary view's per-read prefix
_TEMPORARY = re.compile(r"\s*(?:create\s+temp|attach)", re.I)
_PLANNED = re.compile(r"\s*(?:select|with|insert|update|delete|replace)\b", re.I)
_SCAN = re.compile(r"SCAN (\S+)(.*)")
_MISSING = re.compile(r"no such (function|collation sequence|table): (?:temp\.)?(\w+)")


def shape(sql: str) -> str:
    """One statement without its values, so that two calls of one query have one name."""
    return _LIST.sub("(?)", _GENERATED.sub("tv_", " ".join(_LITERAL.sub("?", sql).split())))


def place(code: CodeType) -> str:
    """The function and its file below the import path, so that two checkouts give one name. It holds no blank."""
    path = code.co_filename
    root = max((entry for entry in sys.path if entry and path.startswith(f"{entry}{os.sep}")), key=len, default=os.path.dirname(path))
    return f"{path[len(root):].lstrip(os.sep)}:{code.co_qualname}".replace(" ", "_").replace(",", "_")


class Clock:
    """The process's monotonic clocks. `slow` makes them run slower, without a jump.

    A counted call takes longer than a normal one. On an ordinary clock it would meet the product's own
    deadlines, answer less and count less.
    """

    def __init__(self) -> None:
        self._scale = 1
        self._parts: list[list[Any]] = []
        for name in ("monotonic", "perf_counter"):
            real = getattr(time, f"{name}_ns")
            now = real()
            part = [real, now, now]
            self._parts.append(part)
            read = self._reader(part)
            setattr(time, f"{name}_ns", read)
            setattr(time, name, lambda read=read: read() / 1e9)

    def _reader(self, part: list[Any]) -> Any:
        def read() -> int:
            real, since, base = part
            return base + (real() - since) // self._scale

        return read

    def slow(self, scale: int) -> None:
        for part in self._parts:
            now = part[0]()
            part[1], part[2] = now, part[2] + (now - part[1]) // self._scale
        self._scale = scale


class Counter:
    """Function starts, calls and jumps of one call, by the function that they happen in, and the SQL it ran.

    A call's work is that of the event loop, of the request workers, and of each thread that one of them
    starts. A thread that already ran, and what it starts, belongs to a background pass and is left out.
    """

    _TOOL = 4

    def __init__(self) -> None:
        self.temporary: dict[str, dict[str, None]] = {}  # each database's temporary objects, to explain a query on them
        self._steps: dict[tuple[int, int], int] = {}  # by thread and code
        self._codes: dict[int, CodeType] = {}  # by id, and kept, so that no other code gets that id
        self._statements: Tally[tuple[str, str]] = Tally()
        self._background: set[int] = set()
        self._on = False
        self._trace_connections()
        self._follow_threads()
        monitoring = sys.monitoring
        events = monitoring.events
        monitoring.use_tool_id(self._TOOL, "core-work")
        self._events = events.PY_START | events.PY_RESUME | events.CALL | events.JUMP
        steps, codes, ident = self._steps, self._codes, threading.get_ident

        def step(code: CodeType, *_: Any) -> None:
            key = ident(), id(code)  # the hash of a code object reads all of it, on each use
            try:
                steps[key] += 1
            except KeyError:
                codes[key[1]] = code
                steps[key] = 1

        for event in (events.PY_START, events.PY_RESUME, events.CALL, events.JUMP):
            monitoring.register_callback(self._TOOL, event, step)

    def _trace_connections(self) -> None:
        connect = sqlite3.connect

        def traced(*args: Any, **kwargs: Any) -> sqlite3.Connection:
            handle = connect(*args, **kwargs)
            path = next((row[2] for row in handle.execute("PRAGMA database_list").fetchall() if row[1] == "main"), "")
            handle.set_trace_callback(lambda sql: self._statement(path, sql))
            return handle

        sqlite3.connect = traced

    def _statement(self, path: str, sql: str | None) -> None:
        if not sql:
            return
        if _TEMPORARY.match(sql):
            self.temporary.setdefault(path, {})[sql] = None
        if self._on and not sql.startswith("--") and threading.get_ident() not in self._background:
            self._statements[(path, sql)] += 1

    def _follow_threads(self) -> None:
        start, run, background = threading.Thread.start, threading.Thread._bootstrap_inner, self._background

        def started(thread: threading.Thread) -> None:
            thread._core_work_starter = threading.get_ident()
            start(thread)

        def running(thread: threading.Thread) -> None:
            # An ended thread's number is used again, so a thread of the call takes its own out of the set.
            if thread._core_work_starter in background:
                background.add(threading.get_ident())
            else:
                background.discard(threading.get_ident())
            run(thread)

        threading.Thread.start, threading.Thread._bootstrap_inner = started, running

    def start(self) -> None:
        self._background.clear()
        self._background.update(
            thread.ident for thread in threading.enumerate()
            if thread is not threading.main_thread() and not thread.name.startswith("AnyIO worker")
        )
        self._steps.clear()
        self._statements.clear()
        self._on = True
        sys.monitoring.set_events(self._TOOL, self._events)

    def stop(self) -> tuple[Tally[str], dict[tuple[str, str], int]]:
        sys.monitoring.set_events(self._TOOL, 0)
        self._on = False
        places: Tally[str] = Tally()
        for (thread, code), count in dict(self._steps).items():
            if thread not in self._background:
                places[place(self._codes[code])] += count
        return places, dict(self._statements)


class Planner:
    """Explains recorded statements on its own read-only connections, one for each database file."""

    def __init__(self, temporary: dict[str, dict[str, None]]) -> None:
        self._temporary = temporary
        self._connections: dict[str, sqlite3.Connection] = {}
        self._known: dict[tuple[str, str], list[str]] = {}
        self.unplanned: dict[str, str] = {}  # statement shape -> why it has no plan

    def scans(self, statements: dict[tuple[str, str], int]) -> dict[str, dict[str, int]]:
        """Each table that the statements walk from end to end: its rows, and how many walks."""
        found: dict[str, dict[str, int]] = {}
        for (path, sql), times in statements.items():
            if not _PLANNED.match(sql):
                continue
            key = (path, shape(sql))
            if key not in self._known:
                self._known[key] = self._tables(path, sql)
            for table in self._known[key]:
                name = f"{Path(path).name}:{table}"
                entry = found.setdefault(name, {"rows": self._rows(path, table), "walks": 0})
                entry["walks"] += times
        return found

    def _connection(self, path: str) -> sqlite3.Connection:
        if path not in self._connections:
            self._connections[path] = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        return self._connections[path]

    def _rows(self, path: str, table: str) -> int:
        return self._connection(path).execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]

    def _tables(self, path: str, sql: str) -> list[str]:
        if not path:
            self.unplanned[shape(sql)] = "an in-memory database"
            return []
        connection = self._connection(path)
        replayed: set[str] = set()
        while True:
            try:
                plan = connection.execute(f"EXPLAIN QUERY PLAN {sql}").fetchall()
                break
            except sqlite3.Error as error:
                if not self._supply(connection, path, str(error), replayed):
                    self.unplanned[shape(sql)] = str(error)
                    return []
        tables = {row[0].lower(): row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        walked = []
        for *_, detail in plan:
            step = _SCAN.match(detail)
            if step is None or "VIRTUAL TABLE" in step.group(2):
                continue
            name = step.group(1).strip('"').lower()
            if name not in tables:  # the plan names a table by its alias
                named = re.findall(rf'"?(\w+)"?\s+(?:as\s+)?"?{re.escape(name)}\b', sql, re.I)
                name = next((table.lower() for table in named if table.lower() in tables), "")
            if name:
                walked.append(tables[name])
        return walked

    def _supply(self, connection: sqlite3.Connection, path: str, error: str, replayed: set[str]) -> bool:
        """Give the connection the function, collation or temporary object that a statement misses. False when it cannot."""
        missing = _MISSING.search(error)
        if missing is None or error in replayed:
            return False
        replayed.add(error)
        kind, name = missing.groups()
        if kind == "function":
            connection.create_function(name, -1, lambda *_: None)
        elif kind == "collation sequence":
            connection.create_collation(name, lambda left, right: (left > right) - (left < right))
        else:
            known = list(self._temporary.get(path, ()))  # a copy, because the product's other threads add to it
            made = next((sql for sql in known if re.search(rf"\b{name}\b", sql[:300])), None)
            if made is None:
                return False
            try:
                connection.execute(made)
            except sqlite3.Error as failed:
                return self._supply(connection, path, str(failed), replayed) and self._retry(connection, made)
        return True

    @staticmethod
    def _retry(connection: sqlite3.Connection, sql: str) -> bool:
        try:
            connection.execute(sql)
        except sqlite3.Error:
            return False
        return True
