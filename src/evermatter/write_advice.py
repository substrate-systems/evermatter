"""Advice that a store-mode save computes on its request worker, after its leaf returns.

Behind ``EVERMATTER_STORE_WRITE_WORKER`` (``keep-saves-off-the-store-thread``, design D3). The
request worker opens a collector before it sends the leaf to the store thread. The store
thread runs the leaf in a copy of the worker's context, so a commit there finds the same
collector. Such a commit registers its advice instead of computing it, and its result carries
a slot that names the advice. After the leaf returns, the worker runs the advice in three steps:

1. ``before``: writes of review state that need no snapshot, on the worker. Never skipped. Then,
   when its advice owes a due block, the worker waits, up to an allowance, for the projection
   queue to apply the due-state items that the leaf appended (``due_state_queue``).
2. ``inside``: reads and release decisions, in the served snapshot that releases the reply, bound
   as the writer, or on the store thread when no snapshot opens.
3. ``due``: the due-state advice that the reply carries, in the same snapshot, once its items
   have applied. Only a Records write's recurrence advisory owes one: no reply carries a due block.

The worker then fills each slot and attaches the advice to the stored outcome. Advice that
could not run is marked, never dropped (``mutation_terminal.with_unavailable_worker_advice``).
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from . import call_spans, request_budget

log = logging.getLogger(__name__)

#: The key that marks where a deferred commit's advice goes in a leaf result. Server-internal:
#: the worker replaces it, and `mutation_terminal.project_terminal` strips any that is left.
SLOT_KEY = "_advice_slot"

#: Why the stored outcome has no advice yet. The worker's attach replaces it.
NOT_ATTACHED = "advice_not_attached"

#: Why advice that never ran inside a snapshot or on the store thread is missing.
INSIDE_FAILED = "advice_failed"

#: Why advice that its allowance or the call's deadline stopped is missing: a deliberate skip, not a fault.
ADVICE_SKIPPED = "advice_skipped"

#: Why only the records routing is missing: a fault, or the allowance, left the route unknown.
ROUTING_UNVERIFIED = "records_routing_unverified"

#: The inside block that tells `Run.merged` the route could not be computed. Server-internal.
ROUTING_UNVERIFIED_KEY = "_routing_unverified"

#: The inside block that tells `Run` the advice left out its later steps, out of time. Server-internal.
SKIPPED_KEY = "_advice_skipped"


#: How much CPU time of its own thread one save's advice may spend in the reply's snapshot before
#: the rest is left out. Meanwhile the reply waits, holds a read beside the store (or the store
#: thread itself on the fallback) and takes the interpreter lock from the store thread, for advice
#: that cannot change the committed outcome. An allowance, not a measurement: four times the
#: design's worker-side share of a save. CPU time, not wall time: a busy store thread that holds
#: the interpreter lock stretches the wall time of ordinary advice, and the reply beside it must
#: stay whole. The call's own deadline still bounds a read that waits.
# CPU seconds of the advice thread per save, not wall time. Unmeasured: set it from `post_commit.*` thread_user_us.
ADVICE_SECONDS = 1.0

#: The advising thread and the reading of its CPU clock at which its advice runs out.
_ADVICE_DEADLINE: ContextVar[tuple[int, float] | None] = ContextVar(
    "exomem_write_advice_deadline", default=None
)


class AdviceSkipped(Exception):
    """An advice step that stopped because its allowance or the call's deadline passed, so the run marks its advice
    unavailable."""


def out_of_time() -> bool:
    """Whether the advice's allowance or the call's deadline has passed, recorded on the call's budget when so.

    Only a step boundary asks. A reader that an advice step calls keeps the call's own deadline: a nearer one
    would cut its read and leave advice that looks whole.
    """
    deadline = _ADVICE_DEADLINE.get()
    # The CPU clock is per thread, so only the thread that set the allowance can read it against it.
    if (deadline is not None and deadline[0] == threading.get_ident()
            and time.thread_time() >= deadline[1]):
        if (budget := request_budget.current()) is not None:
            budget.note_skipped("write_advice")
        return True
    return request_budget.skipped_at_deadline("write_advice")


def stop_at_deadline() -> None:
    """Raise `AdviceSkipped` when `out_of_time`, between the steps of one advice.

    An advice calls it after its first step, never before: that step can append durable review state (the
    ownership item of a created page), which a whole-entry skip in `Run.inside` would lose. An advice with
    finished blocks catches the raise and returns them with `SKIPPED_KEY`. `Run` turns that, or the raise, into
    the `ADVICE_SKIPPED` mark.
    """
    if out_of_time():
        raise AdviceSkipped


class Advice(Protocol):
    """One commit's advice, in the three steps of the module docstring."""

    #: Whether ``due`` can return a block that the reply carries, so that a skipped ``due`` is marked.
    owes_due: bool

    def before(self) -> None: ...

    def inside(self) -> Mapping[str, Any]: ...

    def due(self) -> Mapping[str, Any] | None: ...


@dataclass
class Collector:
    """The advice that one save's leaf left to its request worker."""

    vault_root: Path
    entries: dict[str, Advice] = field(default_factory=dict)
    #: Cache warms and other steps that run on the worker before the advice.
    steps: list[Callable[[], None]] = field(default_factory=list)
    #: The leaf's mutation trace, so a step on the worker names the same write.
    trace: Any = None
    #: Whether the leaf left the vocabulary advice of its terminal to the worker.
    vocabulary: bool = False
    #: The projection queue's items that the leaf appended, which the reply waits for.
    projection: list[int] = field(default_factory=list)
    #: Set when the worker stops waiting for a leaf that may still run (``close``).
    closed: bool = False
    #: Set when a commit's advice met the closed collector, so it left no entry for the worker.
    refused: bool = False
    #: The refresh of the stored outcome that the leaf left to the worker (``hand_on``).
    refresh: Callable[[], None] | None = None
    #: Set when the worker is done with this save, so nothing can be handed on to it.
    left: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def defer(self, advice: Advice) -> str:
        slot = uuid.uuid4().hex
        with self._lock:
            if not self.closed:
                self.entries[slot] = advice
                return slot
            self.refused = True
        # No worker runs it: the leaf writes the review state itself, as the off arm does.
        _guarded("advice before", advice.before)
        return slot

    def close(self) -> None:
        """Stop taking advice, before the worker reads a leaf that may still run on the store thread.

        A commit after this computes its advice in the leaf (``current`` reads None), so the
        worker's ``before`` reads entries that no longer change.
        """
        with self._lock:
            self.closed = True

    def hand_on(self, refresh: Callable[[], None]) -> bool:
        """Leave the refresh of the stored outcome to the worker, or answer False when it attaches no advice.

        The worker stores the outcome again with its advice in it (``attached``). Where it does not come that far,
        it runs ``refresh`` when it ends (``leave``), so the outcome is stored once in either case.
        """
        if not self.deferred():
            return False
        with self._lock:
            if self.closed or self.left:
                return False
            self.refresh = refresh
            return True

    def attached(self) -> None:
        """The worker stored the outcome with the advice in it, so the refresh of the leaf is not needed."""
        with self._lock:
            self.refresh = None

    def leave(self) -> None:
        """End the worker's part: run the refresh that it took over and did not replace."""
        with self._lock:
            self.left, refresh, self.refresh = True, self.refresh, None
        if refresh is not None:
            refresh()

    def deferred(self) -> bool:
        return bool(self.entries or self.steps or self.vocabulary or self.projection)

    def stranded(self) -> bool:
        """Whether a commit left advice that no worker will attach, because the worker closed first.

        An entry that a commit registered before the close, or a slot that it took after it.
        """
        with self._lock:
            return self.closed and (self.refused or bool(self.entries))


_COLLECTOR: ContextVar[Collector | None] = ContextVar("exomem_write_advice", default=None)


@contextmanager
def collecting(vault_root: Path) -> Iterator[Collector]:
    """Open the collector of one save on its request worker."""
    collector = Collector(Path(vault_root).resolve())
    token = _COLLECTOR.set(collector)
    try:
        yield collector
    finally:
        _COLLECTOR.reset(token)
        collector.leave()


@contextmanager
def suspended() -> Iterator[None]:
    """Keep the advice of a command that another command's leaf invokes inside that leaf."""
    token = _COLLECTOR.set(None)
    try:
        yield
    finally:
        _COLLECTOR.reset(token)


def current(vault_root: Path, *, in_batch: bool = False) -> Collector | None:
    """The collector that a commit of ``vault_root`` registers its advice with, or None.

    A batch scope keeps a page's advice in the leaf: the batch's terminal reads what each write's
    advice notes, such as the names its pages link. ``in_batch`` asks for the collector inside a
    batch scope too, for advice that notes nothing for the batch. A Source capture keeps its
    advice in the leaf, because its result carries the attribution of each Source it names.
    """
    collector = _COLLECTOR.get()
    if collector is None or collector.closed or collector.vault_root != Path(vault_root).resolve():
        return None
    from . import due_state, source_result_attribution

    if (not in_batch and due_state.batch_active(vault_root)) or source_result_attribution.active():
        return None
    return collector


def stranded(vault_root: Path) -> bool:
    """Whether the leaf that runs now left advice with a collector that its worker had closed.

    Such a leaf's result carries a slot that nothing fills, and its stored outcome must say so.
    """
    collector = _COLLECTOR.get()
    return (
        collector is not None
        and collector.vault_root == Path(vault_root).resolve()
        and collector.stranded()
    )


_UNSERVED: ContextVar[list[str] | None] = ContextVar("exomem_write_advice_unserved", default=None)


@contextmanager
def unserved() -> Iterator[list[str]]:
    """Collect why a command's leaf left out advice that no request worker computes for it."""
    reasons: list[str] = []
    token = _UNSERVED.set(reasons)
    try:
        yield reasons
    finally:
        _UNSERVED.reset(token)


def mark_unserved(reason: str) -> None:
    """Mark the terminal of the command whose leaf runs now. Outside a leaf, no reply exists to mark."""
    reasons = _UNSERVED.get()
    if reasons is not None:
        reasons.append(reason)


def note_projection_item(vault_root: Path, seq: int) -> None:
    """Make the reply of the save whose leaf appended ``seq`` wait for it, in any scope."""
    collector = _COLLECTOR.get()
    if collector is not None and collector.vault_root == Path(vault_root).resolve():
        collector.projection.append(seq)


def fill(value: Any, blocks: Mapping[str, Mapping[str, Any]]) -> Any:
    """Replace each slot in a leaf result with its advice blocks, and drop slots left empty.

    Returns ``value`` itself when it holds no slot. One walk of the result, which is bounded.
    """
    if isinstance(value, Mapping):
        changed = SLOT_KEY in value
        filled: dict[str, Any] = {}
        for key, item in value.items():
            if key == SLOT_KEY:
                continue
            filled[key] = fill(item, blocks)
            changed = changed or filled[key] is not item
        if not changed:
            return value
        slot = value.get(SLOT_KEY)
        if isinstance(slot, str):
            filled.update(blocks.get(slot, {}))
        return filled
    if isinstance(value, list):
        items = [fill(item, blocks) for item in value]
        changed = any(new is not old for new, old in zip(items, value, strict=True))
        return items if changed else value
    return value


class Run:
    """The advice of one save on its request worker. Each step logs a failure and goes on."""

    def __init__(self, collector: Collector, canonical: Mapping[str, Any]) -> None:
        from .vocabulary_delivery import WorkerDelivery

        self.collector = collector
        self.canonical = canonical
        self.inside_blocks: dict[str, Mapping[str, Any]] = {}
        self.inside_failed = False
        self.inside_skipped = False
        #: Why the due-state advice cannot be computed (`due_state_queue.wait`), or None.
        self.projection: str | None = None
        self.delivery = (
            WorkerDelivery(collector.vault_root, canonical) if collector.vocabulary else None
        )

    @contextmanager
    def _leaf_context(self) -> Iterator[None]:
        from . import writer_lease

        token = writer_lease._ACTIVE_MUTATION_TRACE.set(self.collector.trace)
        try:
            yield
        finally:
            writer_lease._ACTIVE_MUTATION_TRACE.reset(token)

    def before(self) -> None:
        with self._leaf_context():
            for step in self.collector.steps:
                _guarded("worker step", step)
            for advice in self.collector.entries.values():
                _guarded("advice before", advice.before)
            if self.delivery is not None:
                with call_spans.span("write_advice.vocabulary_notice"):
                    _guarded("vocabulary notice", self.delivery.notice)
        if self.collector.projection:
            from . import due_state_queue

            # Holds no lock and no snapshot.
            self.projection = due_state_queue.wait(
                self.collector.vault_root,
                self.collector.projection,
                owed=any(advice.owes_due for advice in self.collector.entries.values()),
            )

    def inside(self) -> None:
        """Run in the served snapshot, or on the store thread when none opens."""
        from . import capture_sweep

        token = _ADVICE_DEADLINE.set((threading.get_ident(), time.thread_time() + ADVICE_SECONDS))
        try:
            with self._leaf_context(), capture_sweep.one_registry_index():
                self._inside()
        finally:
            _ADVICE_DEADLINE.reset(token)

    def _inside(self) -> None:
        # Each entry runs its first step whatever the time: it can append durable review state. The entry stops
        # itself between its later steps (`stop_at_deadline`).
        for slot, advice in self.collector.entries.items():
            blocks = _guarded("advice inside", partial(self._advice_inside, advice))
            if blocks is not None:
                self.inside_blocks[slot] = blocks
            else:
                self.inside_failed = True
        # The carrier only reads, so out of time it is left out as a contended hold leaves it out: unmarked.
        if self.delivery is not None and not out_of_time():
            with call_spans.span("write_advice.vocabulary_carrier"):
                _guarded("vocabulary carrier", self.delivery.carrier_work)
            # Reserves the carrier's notice in review state, which the snapshot does not hold.
            with call_spans.span("write_advice.vocabulary_take"):
                _guarded("vocabulary carrier take", self.delivery.take_carrier)

    def _advice_inside(self, advice: Advice) -> Mapping[str, Any]:
        """``advice.inside``'s finished blocks. An advice that ran out of time marks the run skipped, not failed."""
        try:
            blocks = dict(advice.inside())
        except AdviceSkipped:
            blocks = {SKIPPED_KEY: True}
        if blocks.pop(SKIPPED_KEY, False):
            log.info("write advice skipped the rest of an advice: out of time")
            self.inside_skipped = True
        return blocks

    def merged(self, *, with_due: bool, mark: str | None = None) -> Mapping[str, Any]:
        """The canonical terminal with every block this run produced, marked when advice is missing.

        ``with_due`` runs the due-state count, which only the snapshot that releases the reply
        may run. ``mark`` names why a block that should be there is not, when the advice itself ran.
        """
        from . import mutation_terminal

        blocks: dict[str, dict[str, Any]] = {}
        routing_unverified = False
        projection_missed = False
        for slot, advice in self.collector.entries.items():
            produced = dict(self.inside_blocks.get(slot, {}))
            routing_unverified = bool(produced.pop(ROUTING_UNVERIFIED_KEY, False)) or routing_unverified
            if self.projection is not None:
                # Counted from a projection that lacks this save's items, it would be wrong.
                projection_missed = projection_missed or advice.owes_due
            elif with_due:
                with self._leaf_context():
                    due = _guarded("advice due state", advice.due)
                if due is None:
                    self.inside_failed = True
                else:
                    produced.update(due)
            blocks[slot] = {name: value for name, value in produced.items() if value is not None}
        terminal = dict(self.delivery.result if self.delivery is not None else self.canonical)
        terminal.pop("_worker_advice_unavailable", None)
        if "leaf_result" in terminal:
            terminal["leaf_result"] = fill(terminal["leaf_result"], blocks)
        reason = INSIDE_FAILED if self.inside_failed else ADVICE_SKIPPED if self.inside_skipped else mark
        if reason is None and projection_missed:
            reason = self.projection
        if reason is None and routing_unverified:
            reason = ROUTING_UNVERIFIED
        if reason is not None:
            return mutation_terminal.with_unavailable_worker_advice(terminal, reason)
        return terminal


def _guarded(step: str, work: Callable[[], Any]) -> Any:
    try:
        return work()
    except Exception as error:  # noqa: BLE001 - advice cannot change a committed outcome
        log.warning("write advice step %s failed (%s)", step, type(error).__name__)
        return None
