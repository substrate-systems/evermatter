"""What each save of a twin took, one line a save, on disk before the next one begins.

A twin keeps its records in memory and stores them at its end, so a run that something stops loses the times of the saves
that it made. A line holds numbers, the names of commands and the engine's own reasons, and nothing that a save said.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

#: The spans of a call that only the comparison makes. A service has none of them, so a time without them is the save's.
TOOL = ("recheck", "move_on", "pages", "read_ahead")
#: A wait that only the comparison adds: the advice stands still until the rows of the save are there, and a service answers
#: without them. What another thread does meanwhile is the save's work all the same, so its processor time stays.
WAITS = ("rows_wait",)
#: How often a look at the threads of the twin names the functions that a save is in, so that a part without a span has a name
#: too. A look costs far less than its interval, the same in both twins.
LOOK_SECONDS = 0.01
#: A function that a save was in at fewer looks is left out of the line.
LOOKS = 2


class Clock:
    """The spans of the save that runs, and the file that the save's line goes to.

    A span can hold others, and `corpus` can stand in any of them: the pages, which no twin keeps in memory, read for a save.
    ``time.perf_counter`` goes on in a twin whose clock stands still. The line also has the processor time of all threads of the
    twin, which says more than the seconds do on a machine that other programs use. The engine tells its own.
    """

    def __init__(self, file: Path) -> None:
        self._file = file
        self._spans: dict[str, list[float]] = {}
        self._asks: list[dict[str, Any]] = []
        self._phases: dict[str, float] = {}
        self._cpu = 0.0
        #: Whether this thread is in a span that only the comparison makes. What runs in it is no part of the save either.
        self._tool = threading.local()
        #: How many spans of `TOOL` and `WAITS` are open. A look at the threads counts nothing meanwhile.
        self._out = 0
        self._lock, self._runs, self._looks = threading.Lock(), threading.Event(), Counter()
        self._looker: threading.Thread | None = None

    def _look(self) -> None:
        """Count the product's functions that any thread is in, once a function and a look. It holds names alone."""
        here = threading.get_ident()
        while True:
            self._runs.wait()
            time.sleep(LOOK_SECONDS)
            if self._out:
                continue
            found = set()
            for thread, frame in sys._current_frames().items():
                while frame is not None and thread != here:
                    module = frame.f_globals.get("__name__", "")
                    if module.startswith("evermatter."):
                        found.add(f"{module.removeprefix('evermatter.')}.{frame.f_code.co_qualname}")
                    frame = frame.f_back
            with self._lock:
                if self._runs.is_set():
                    self._looks.update(found)

    @contextmanager
    def span(self, name: str) -> Iterator[None]:
        if getattr(self._tool, "runs", False):
            yield
            return
        began, spent = time.perf_counter(), time.process_time()
        self._tool.runs, is_out = name in TOOL, name in (*TOOL, *WAITS)
        with self._lock:
            self._out += is_out
        try:
            yield
        finally:
            self._tool.runs = False
            with self._lock:
                self._out -= is_out
            if name in TOOL:
                self._cpu += time.process_time() - spent
            self._spans.setdefault(name, []).append(round(time.perf_counter() - began, 4))

    def timed(self, name: str, call: Callable[..., Any]) -> Callable[..., Any]:
        """``call``, with each run of it as a span. A run inside another one of this name is a part of that one."""
        open_here = threading.local()

        def run(*arguments: Any, **options: Any) -> Any:
            if getattr(open_here, "is_open", False):
                return call(*arguments, **options)
            open_here.is_open = True
            try:
                with self.span(name):
                    return call(*arguments, **options)
            finally:
                open_here.is_open = False

        return run

    def asked(self, seconds: float, reason: str | None, timings: Mapping[str, float]) -> None:
        """One question to the engine, with what the engine says of its own time."""
        self._asks.append({"seconds": round(seconds, 4), "reason": reason, **{name: round(value, 1) for name, value in timings.items()}})

    def phases(self, pop: Callable[[str | None], list[dict[str, Any]]]) -> Callable[[str | None], list[dict[str, Any]]]:
        """``pop``, which gives the service the phases that it timed of a call by itself, with a copy of them for the line. A
        phase holds what runs in it, so one of them can hold others and the waits of `WAITS`."""

        def popped(token: str | None) -> list[dict[str, Any]]:
            found = pop(token)
            for phase in found:
                self._phases[phase["name"]] = round(self._phases.get(phase["name"], 0.0) + phase["ms"], 1)
            return found

        return popped

    def begin(self) -> None:
        if self._looker is None:
            self._looker = threading.Thread(target=self._look, name="clock-looks", daemon=True)
            self._looker.start()
        self._spans, self._asks, self._phases, self._cpu = {}, [], {}, time.process_time()
        with self._lock:
            self._looks.clear()
        self._runs.set()

    def end(self, at: tuple[str, int], command: str, seconds: float, **more: Any) -> None:
        """Write the line of the save that ended."""
        cpu = time.process_time() - self._cpu
        with self._lock:
            self._runs.clear()
            looks = {name: count for name, count in self._looks.most_common() if count >= LOOKS}
        own = sum(sum(self._spans.get(name, ())) for name in (*TOOL, *WAITS))
        line = {"case": at[0], "step": at[1], "command": command, "seconds": round(seconds, 4), "save": round(seconds - own, 4),
                "cpu": round(cpu, 4), "load": round(os.getloadavg()[0], 2), **self._spans, "engine": self._asks, **more,
                "phases_ms": dict(sorted(self._phases.items(), key=lambda phase: -phase[1])), "looks": looks}
        with self._file.open("a", encoding="utf-8") as out:
            out.write(json.dumps(line) + "\n")
