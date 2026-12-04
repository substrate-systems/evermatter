"""Advice that a store-mode save computes on its request worker, after its leaf returns.

Behind ``EXOMEM_STORE_WRITE_WORKER`` (``keep-saves-off-the-store-thread``, design D3). The
request worker opens a collector before it sends the leaf to the store thread. The store
thread runs the leaf in a copy of the worker's context, so a commit there finds the same
collector. Such a commit registers its advice instead of computing it, and its result carries
a slot that names the advice. After the leaf returns, the worker runs the advice in four steps:

1. ``before``: writes of review state that need no snapshot, on the worker. Never skipped.
2. ``inside``: reads and release decisions, in a served snapshot bound as the writer, or on the
   store thread when no snapshot opens. This step can fail as a whole.
3. ``between``: writes that need the answer of step 2, on the worker. Never skipped.
4. ``due``: the due-state count, inside the snapshot that releases the reply.

The worker then fills each slot and attaches the advice to the stored outcome. Advice that
could not run is marked, never dropped (``mutation_terminal.with_unavailable_worker_advice``).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)

#: The key that marks where a deferred commit's advice goes in a leaf result. Server-internal:
#: the worker replaces it, and `mutation_terminal.project_terminal` strips any that is left.
SLOT_KEY = "_advice_slot"

#: Why the stored outcome has no advice yet. The worker's attach replaces it.
NOT_ATTACHED = "advice_not_attached"

#: Why advice that never ran inside a snapshot or on the store thread is missing.
INSIDE_FAILED = "advice_failed"

#: Why only the records routing is missing: the route could not be computed or its release proved.
ROUTING_UNVERIFIED = "records_routing_unverified"

#: The inside block that tells `Run.merged` the route could not be computed. Server-internal.
ROUTING_UNVERIFIED_KEY = "_routing_unverified"


class Advice(Protocol):
    """One commit's advice, in the four steps of the module docstring."""

    def before(self) -> None: ...

    def inside(self) -> Mapping[str, Any]: ...

    def between(self, inside: Mapping[str, Any] | None) -> None: ...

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

    def defer(self, advice: Advice) -> str:
        slot = uuid.uuid4().hex
        self.entries[slot] = advice
        return slot

    def deferred(self) -> bool:
        return bool(self.entries or self.steps or self.vocabulary)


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


@contextmanager
def suspended() -> Iterator[None]:
    """Keep the advice of a command that another command's leaf invokes inside that leaf."""
    token = _COLLECTOR.set(None)
    try:
        yield
    finally:
        _COLLECTOR.reset(token)


def current(vault_root: Path) -> Collector | None:
    """The collector that a commit of ``vault_root`` registers its advice with, or None.

    A batch scope keeps its advice in the leaf: its terminal counts the paths of every write in
    the scope, which the scope records while each write's advice runs. A Source capture keeps it
    too, because its result carries the attribution of each Source it names.
    """
    collector = _COLLECTOR.get()
    if collector is None or collector.vault_root != Path(vault_root).resolve():
        return None
    from . import due_state, source_result_attribution

    if due_state.batch_active(vault_root) or source_result_attribution.active():
        return None
    return collector


def observation_version(vault_root: Path, path: str) -> tuple[int, str] | None:
    """The authored page's version on the leaf's own store connection."""
    import sqlite3

    from .collection_store.preview import bound_writer

    writer = bound_writer(vault_root)
    if writer is None or not path:
        return None
    try:
        row = writer.connection.execute(
            "SELECT revision, sha256 FROM store_pages WHERE path = ?", (path,)
        ).fetchone()
    except sqlite3.Error:
        log.warning("write advice could not record the observation version")
        return None
    return (row[0], row[1]) if row is not None else None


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
        #: Why the advice that needs a snapshot did not run, or None when it ran.
        self.unavailable: str | None = None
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
                _guarded("vocabulary notice", self.delivery.notice)

    def inside(self) -> None:
        """Run in the served snapshot, or on the store thread when none opens."""
        from . import capture_sweep

        with self._leaf_context(), capture_sweep.one_registry_index():
            for slot, advice in self.collector.entries.items():
                blocks = _guarded("advice inside", advice.inside)
                if blocks is not None:
                    self.inside_blocks[slot] = blocks
                else:
                    self.inside_failed = True
            if self.delivery is not None:
                _guarded("vocabulary carrier", self.delivery.carrier_work)

    def between(self) -> None:
        with self._leaf_context():
            for slot, advice in self.collector.entries.items():
                answer = None if self.unavailable is not None else self.inside_blocks.get(slot)
                _guarded(
                    "advice between", lambda advice=advice, answer=answer: advice.between(answer)
                )
            if self.delivery is not None and self.unavailable is None:
                _guarded("vocabulary carrier take", self.delivery.take_carrier)

    def merged(self, *, with_due: bool, mark: str | None = None) -> Mapping[str, Any]:
        """The canonical terminal with every block this run produced, marked when advice is missing.

        ``with_due`` runs the due-state count, which only the snapshot that releases the reply
        may run. ``mark`` names why a block that should be there is not, when the advice itself ran.
        """
        from . import mutation_terminal

        blocks: dict[str, dict[str, Any]] = {}
        routing_unverified = False
        for slot, advice in self.collector.entries.items():
            produced = dict(self.inside_blocks.get(slot, {}))
            produced.pop("_routing", None)
            routing_unverified = bool(produced.pop(ROUTING_UNVERIFIED_KEY, False)) or routing_unverified
            if with_due and self.unavailable is None:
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
        reason = self.unavailable or (INSIDE_FAILED if self.inside_failed else mark)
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
