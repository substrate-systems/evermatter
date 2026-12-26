"""Keep a full garbage collection of the server short.

A full collection walks every tracked object that is not frozen, and holds every thread for as long as that takes. The freeze
at the start of a server and the one after its warm-up cover what exists then. Without more, whatever a later rebuild keeps
would be walked by every full collection that comes after it.

So whatever outlives a full collection is frozen at its end, and no object is walked by two of them. A frozen object still
goes when its last reference does. Only a cycle of frozen objects stays. For these the whole heap is thawed and collected once
it has doubled, at a moment without a request: one long pause, and a rare one. Code that drops something large that a cycle can
hold, such as a model, calls `collect_all` and not `gc.collect`, which passes frozen objects by.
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

#: How often the size of the frozen heap is read. The count walks it with the interpreter held, so it is no cheap question.
#: The first look comes after the warm-up, which has just collected.
LOOK_SECONDS = 3600.0
#: A heap that grew by fewer objects than this is left alone, however small it was.
WORTH_A_THAW = 500_000
#: A thaw that is due waits until no request has run for so long.
QUIET_SECONDS = 5.0
#: After so long without one the thaw comes anyway: a server that is never quiet must not grow for good.
PATIENCE_SECONDS = 3600.0
#: How long a server that ends waits for a thaw that runs.
STOP_SECONDS = 10.0


def collect_all() -> int:
    """Collect the frozen objects too. The server freezes again what is left."""
    gc.unfreeze()
    return gc.collect()


def _quiet() -> bool:
    since = foreground_priority.bulk_free_since()
    return since is not None and time.monotonic() - since >= QUIET_SECONDS and not foreground_priority.in_flight()


def _keep(phase: str, info: Mapping[str, Any]) -> None:
    if phase == "stop" and info["generation"] == 2:
        gc.freeze()


class _Heap:
    """The size that the frozen heap had when it held nothing dead that is known of."""

    def __init__(self) -> None:
        self.settled: int | None = None

    def due(self) -> bool:
        frozen = gc.get_freeze_count()
        if self.settled is None:
            self.settled = frozen
        return frozen >= max(2 * self.settled, self.settled + WORTH_A_THAW)

    def thaw(self) -> None:
        before, began = gc.get_freeze_count(), time.perf_counter()
        freed = collect_all()
        # None is frozen when another thread was just collecting, and then the next thaw is measured as this one was.
        self.settled = gc.get_freeze_count() or self.settled or before
        log.info("the heap was thawed and collected in %.2f s: %d objects before, %d after, %d freed in cycles",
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

    gc.callbacks.append(_keep)
    thread = threading.Thread(target=run, name="runtime-heap", daemon=True)
    thread.start()

    def stop() -> None:
        stopped.set()
        thread.join(timeout=STOP_SECONDS)
        gc.callbacks.remove(_keep)

    return stop
