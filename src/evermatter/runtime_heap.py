"""Keep the full garbage collections of the server short, and the long one rare.

A full collection walks every tracked object that is not frozen, and holds every thread for as long as that takes. The freeze
at the start of a server and the one after its warm-up cover what exists then. Without more, whatever a later rebuild keeps
would be walked by every full collection that comes after it. Both freezes go through `collect_and_freeze`, so that they are
part of the sum below.

So when a full collection took long, whatever outlived it is frozen at its end. A short one freezes nothing: an object frozen
while a request still used it would stay for good if it then died in a cycle, where the next collection takes it for nothing.

A frozen object still goes when its last reference does. Only a cycle of frozen objects stays. For these the whole heap is
thawed and collected once it has doubled, at a moment without a request: one long pause, and a rare one.

Even the count of the frozen objects walks them all with the interpreter held, and on a machine short of memory it first
reads them back from disk. So the objects are added up as they are frozen, and the true count is read only when that sum
says a thaw could be due.

Code that drops something large that a cycle can hold, such as a model, calls `collect_all` and not `gc.collect`, which
passes frozen objects by.
"""

from __future__ import annotations

import gc
import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

from . import foreground_priority

log = logging.getLogger(__name__)

#: How often the thread asks whether a thaw is due. The first look comes after the warm-up, which has just collected.
LOOK_SECONDS = 3600.0
#: A full collection that took so long freezes what it left.
LONG_SECONDS = 0.25
#: A heap that grew by fewer objects than this is left alone, however small it was.
WORTH_A_THAW = 500_000
#: A thaw that is due waits until no request has run for so long.
QUIET_SECONDS = 5.0
#: After so long without one the thaw comes anyway: a server that is never quiet must not grow for good.
PATIENCE_SECONDS = 3600.0
#: How long a server that ends waits for a thaw that runs.
STOP_SECONDS = 10.0


#: Set while the whole heap is thawed, until the full collection of it has ended.
_thawed = False
#: Set while a full collection runs whose rest is frozen however short it was.
_freezing = False


def collect_and_freeze() -> None:
    """Collect, then freeze what is left. For a moment that leaves what lives as long as the process: a start, a warm-up."""
    global _freezing
    _freezing = True
    try:
        gc.collect()
    finally:
        _freezing = False
    gc.freeze()  # for a heap that nobody tends, and when another thread was just collecting, so that nothing ran here


def collect_all() -> int:
    """Collect the frozen objects too. The server freezes again what is left."""
    global _thawed
    gc.unfreeze()
    _thawed = True
    return gc.collect()


def _unfrozen() -> int:
    """How many tracked objects are not frozen.

    The list of them must come and go within one C call. While it exists it holds a reference to each, and a thread that
    got its turn then would fail to resize the tuple it is building, which it may only do while nobody else holds it.
    """
    return next(map(len, map(gc.get_objects, (None,))))


def _quiet() -> bool:
    since = foreground_priority.bulk_free_since()
    return since is not None and time.monotonic() - since >= QUIET_SECONDS and not foreground_priority.in_flight()


class _Heap:
    """What was frozen since the last thaw, and the size that the frozen heap had then."""

    def __init__(self) -> None:
        self.settled: int | None = None
        self.added = 0
        self.counted = 0  # what the last count left of the sum
        self.began: float | None = None

    def keep(self, phase: str, info: Mapping[str, Any]) -> None:
        """Freeze what a long full collection left. Runs inside the collection, so it takes no lock and writes no line."""
        if info["generation"] != 2:
            return
        if phase == "start":
            self.began = time.perf_counter()
        elif _thawed:
            self.settle()
        elif _freezing or self.began is not None and time.perf_counter() - self.began >= LONG_SECONDS:
            self.added += _unfrozen()
            gc.freeze()

    def settle(self) -> None:
        """Freeze the whole heap that a collection has just walked, and count from there."""
        global _thawed
        self.settled, self.added, self.counted = _unfrozen(), 0, 0
        gc.freeze()
        _thawed = False

    def due(self) -> bool:
        if self.added < max(self.settled or 0, WORTH_A_THAW):
            return False
        if self.added - self.counted < WORTH_A_THAW:  # a heap that stays just below its double is not counted every hour
            return False
        if self.settled is None:  # the first heap of a process is what has been added up, and nothing asks for a count
            self.settled, self.added = self.added, 0
            return False
        frozen = gc.get_freeze_count()
        # Some of what was frozen has gone since. The size and the sum go on from what is left.
        self.settled = min(self.settled, frozen)
        self.added = self.counted = frozen - self.settled
        return self.added >= max(self.settled, WORTH_A_THAW)

    def thaw(self) -> None:
        before, began = (self.settled or 0) + self.added, time.perf_counter()
        freed = collect_all()
        if _thawed:  # another thread was just collecting, so this collection returned at once
            self.settle()
        log.info("the heap was thawed and collected in %.2f s: about %d objects before, %d after, %d freed in cycles",
                 time.perf_counter() - began, before, self.settled, freed)


def start() -> Callable[[], None]:
    """Tend the heap of this process until the returned function is called."""
    heap, stopped = _Heap(), threading.Event()

    def run() -> None:
        while not stopped.wait(LOOK_SECONDS):
            if not heap.due():
                continue
            patient = time.monotonic() + PATIENCE_SECONDS
            while not _quiet() and time.monotonic() < patient:
                if stopped.wait(1.0):
                    return
            heap.thaw()

    gc.callbacks.append(heap.keep)
    thread = threading.Thread(target=run, name="runtime-heap", daemon=True)
    thread.start()

    def stop() -> None:
        stopped.set()
        thread.join(timeout=STOP_SECONDS)
        gc.callbacks.remove(heap.keep)

    return stop
