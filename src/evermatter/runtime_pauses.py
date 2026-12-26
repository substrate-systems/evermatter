"""Write a log line when the whole process stood still.

A full garbage collection holds the interpreter from its first object to its last, so every thread waits for it: a
request, and the renewal of a lease too. The meter in `call_spans` sees only the collections inside a measured call.
This one covers the life of the process, whichever thread was at work, and says how much of a stop was the collector's.
"""

from __future__ import annotations

import gc
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any

log = logging.getLogger(__name__)

#: How often the watching thread looks. A stop shows as a look that comes late.
BEAT_SECONDS = 0.25
#: Two looks this far apart, or a collection of this length, get a line. Any stop of this length sets two looks that far apart.
REPORT_SECONDS = 1.0


class _Collections:
    """The collector's time, and the collections that took long.

    `seen` runs inside a collection, in whichever thread allocated, and that thread can hold any lock. So it only stamps
    and adds; the watching thread writes the lines.
    """

    def __init__(self) -> None:
        self.seconds = 0.0
        self.long: deque[tuple[float, int, int, str]] = deque(maxlen=64)
        self.started: float | None = None

    def seen(self, phase: str, info: Mapping[str, Any]) -> None:
        if phase == "start":
            self.started = time.perf_counter()
            return
        if self.started is None:
            return
        paused = time.perf_counter() - self.started
        self.seconds += paused
        if paused >= REPORT_SECONDS:
            self.long.append((paused, info["generation"], info["collected"], threading.current_thread().name))
        self.started = None  # last, because `_Watch` waits for it


class _Watch:
    """The state between two looks."""

    def __init__(self, collections: _Collections) -> None:
        self.collections = collections
        self.looked, self.processor, self.collected = time.perf_counter(), time.process_time(), collections.seconds

    def look(self) -> None:
        """Write what happened since the last look.

        A late look says that this thread did not run. Processor time near the length says that work held the interpreter.
        Far less says that the machine was busy, or that a native call waited and kept the interpreter.
        """
        woke = time.perf_counter()
        # A collection that ends can hand the interpreter over before `seen` has added its time.
        until = time.monotonic() + REPORT_SECONDS
        while self.collections.started is not None and time.monotonic() < until:
            time.sleep(0.001)
        now, used, paused = time.perf_counter(), time.process_time(), self.collections.seconds
        while self.collections.long:
            log.warning(
                "a garbage collection took %.2f s (generation %d, %d objects freed, begun by %s)",
                *self.collections.long.popleft(),
            )
        if woke - self.looked >= REPORT_SECONDS:  # its own wait is no stop
            log.warning(
                "the process stood still for about %.2f s (garbage collection %.2f s, processor time %.2f s)",
                woke - self.looked, paused - self.collected, used - self.processor,
            )
        self.looked, self.processor, self.collected = now, used, paused


def start() -> Callable[[], None]:
    """Watch this process until the returned function is called."""
    collections, stopped = _Collections(), threading.Event()
    watch = _Watch(collections)

    def run() -> None:
        ended = False
        while not ended:
            ended = stopped.wait(BEAT_SECONDS)
            watch.look()

    gc.callbacks.append(collections.seen)
    thread = threading.Thread(target=run, name="runtime-pauses", daemon=True)
    thread.start()

    def stop() -> None:
        stopped.set()
        thread.join(timeout=5.0)
        gc.callbacks.remove(collections.seen)

    return stop
