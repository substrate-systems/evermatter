"""The hard end of a recall: a reply at the deadline, and a record of where an overrun recall waits.

The stages of a recall look at the clock before they start. One that waits for a lock or computes for long looks at
nothing, so the caller gets its answer from here, and the threads of the late recall are written down once.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

from . import readiness, request_budget

log = logging.getLogger(__name__)

#: How long the caller still waits after the deadline: the stages that stop by themselves give the better reply.
GRACE_SECONDS = 2.0
#: How much longer it waits for a recall that has begun to give out its once-only notices.
RELEASE_SECONDS = 3.0
#: The stage that a late reply names as cut.
STAGE = "recall"

#: When the watch writes its two dumps, in seconds after the deadline. Two show whether a thread waits or works.
DUMP_AFTER_SECONDS = (5.0, 15.0)
#: The least time between two pairs of dumps.
DUMP_EVERY_SECONDS = 600.0

_Result = TypeVar("_Result")
_left_work: set[asyncio.Future[Any]] = set()


async def ended_or_left(work: Awaitable[_Result], budget: request_budget.RequestBudget) -> tuple[bool, _Result | None]:
    """Wait for `work` until shortly after the deadline: `(True, result)`, or `(False, None)` once it is left.

    Work that is left keeps its worker thread and ends at its next look at the clock.
    """
    task = asyncio.ensure_future(work)
    if readiness.runtime_managed():
        # Until the work ends, not until its caller is answered: a record is wanted of the work that goes on.
        ended = WATCH.start(budget.deadline)
        task.add_done_callback(lambda _: ended())
    try:
        await asyncio.wait({task}, timeout=budget.remaining() + GRACE_SECONDS)
        if not task.done() and not budget.leave():
            await asyncio.wait({task}, timeout=RELEASE_SECONDS)
    except BaseException:
        budget.leave()
        _hold(task)
        raise
    if task.done():
        return True, task.result()
    _hold(task)
    return False, None


def _hold(task: asyncio.Future[Any]) -> None:
    """Keep left work alive, and read its outcome so that its failure is logged once and reaches nobody else."""
    _left_work.add(task)

    def ended(done: asyncio.Future[Any]) -> None:
        _left_work.discard(done)
        if done.cancelled():
            return
        failure = done.exception()
        if failure is not None and not isinstance(failure, request_budget.ReadBudgetExhausted):
            log.warning("a recall failed after its caller was answered: %s", type(failure).__name__)

    task.add_done_callback(ended)


def reply(arguments: Mapping[str, Any], budget: request_budget.RequestBudget) -> dict[str, Any]:
    """The recall that says memory was not checked in time. It reads nothing of the vault.

    The words are its own: the usual ones for a cut recall say that a part was not searched, so that the rest was.
    """
    from . import activation_result, read_next_action, working_set

    budget.note_truncated(STAGE)
    max_chars = arguments.get("max_chars")
    packet = working_set.abstained_packet(
        reason=activation_result.UNAVAILABLE, generation={},
        max_chars=working_set.clamp_budget(max_chars if isinstance(max_chars, int) else None),
    )
    continuity = arguments.get("continuity")
    if isinstance(continuity, str) and continuity:
        packet["continuity"] = continuity
    packet["request_budget"] = budget.as_response_block()
    packet["limits"] = ["Nothing in memory was checked: the time ran out first."]
    if not str(arguments.get("turn") or "").strip():
        packet["user_summary"] = "Memory was not checked in time, so it is not known what it holds."
        return packet
    packet["user_summary"] = "Memory was not checked in time, so it is not known what it holds on this."
    move = read_next_action.search_instead()
    if move is not None:
        packet["next_action"] = move
        packet["user_summary"] += f" {move['say']}"
    return packet


class Watch:
    """One thread that writes the process's threads down when a recall is still running long after its deadline."""

    def __init__(self, write: Callable[[], object], *, clock: Callable[[], float] = time.monotonic) -> None:
        self._write = write
        self._clock = clock
        self._changed = threading.Condition()
        self._running: set[int] = set()
        self._due: list[tuple[float, int, int]] = []
        self._ids = itertools.count()
        self._thread: threading.Thread | None = None
        # The recall whose pair of dumps is being written, and when another pair may start.
        self._recorded: int | None = None
        self._quiet_until = 0.0

    def start(self, deadline: float) -> Callable[[], None]:
        """Watch a recall that should end at `deadline`, until the returned function is called."""
        with self._changed:
            recall = next(self._ids)
            self._running.add(recall)
            heapq.heappush(self._due, (deadline + DUMP_AFTER_SECONDS[0], recall, 0))
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="exomem-late-recall", daemon=True)
                self._thread.start()
            elif self._due[0][1] == recall:
                self._changed.notify()

        def ended() -> None:
            with self._changed:
                self._running.discard(recall)

        return ended

    def _run(self) -> None:
        while True:
            with self._changed:
                while not self._due or self._due[0][0] > self._clock():
                    self._changed.wait(self._due[0][0] - self._clock() if self._due else None)
                at, recall, step = heapq.heappop(self._due)
                if not self._wanted(recall, step):
                    continue
                if step + 1 < len(DUMP_AFTER_SECONDS):
                    heapq.heappush(self._due, (at + DUMP_AFTER_SECONDS[step + 1] - DUMP_AFTER_SECONDS[step], recall, step + 1))
            try:
                log.warning("a recall runs past its deadline; its threads are in %s", self._write())
            except Exception:  # noqa: BLE001 - a diagnostic must never touch the recall
                log.warning("the threads of a late recall could not be written", exc_info=True)

    def _wanted(self, recall: int, step: int) -> bool:
        if recall not in self._running:
            return False
        if step:
            return recall == self._recorded
        now = self._clock()
        if now < self._quiet_until:
            return False
        self._recorded, self._quiet_until = recall, now + DUMP_EVERY_SECONDS
        return True


def _write_threads() -> Path:
    from . import thread_dump
    from .logging_config import resolve_log_dir

    return thread_dump.write_dump(resolve_log_dir(), prefix="late-recall-", keep=10)


WATCH = Watch(_write_threads)
