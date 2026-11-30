"""Derive the ready portion of sensitivity lineage on the store writer."""

from __future__ import annotations

from collections.abc import Generator, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
from sqlite3 import Connection
from typing import TYPE_CHECKING

from .. import epistemic_graph, find
from ..vocabulary import instances
from . import (
    derivation,
    lineage_bindings,
    lineage_pending,
    page_sensitivity,
    read,
    resident_catalogue,
    sensitivity_flow,
    sensitivity_inputs,
)

if TYPE_CHECKING:
    from ..collection_store.writer import CollectionWriter


@dataclass(frozen=True, slots=True)
class _State:
    head: int
    watermark: int
    audit: int
    revision: int

    @property
    def canonical(self) -> tuple[int, int]:
        # The audit sequence advances on canonical writes. The store revision also advances on derived writes.
        return self.head, self.audit


def installed(conn: Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (page_sensitivity.TABLE,),
    ).fetchone() is not None


def _state(conn: Connection) -> _State:
    return _State(*conn.execute(
        "SELECT head.generation, head.watermark, COALESCE((SELECT MAX(seq) FROM store_audit), 0), mode.revision "
        "FROM lineage_head AS head CROSS JOIN store_mode AS mode WHERE head.singleton = 1 AND mode.id = 1",
    ).fetchone())


@contextmanager
def _pinned(writer: CollectionWriter) -> Iterator[Connection]:
    with writer.handle.readers.lend(head=False) as conn:
        conn.execute("BEGIN")
        try:
            yield conn
        finally:
            conn.rollback()


class Runner:
    """Keep resumable calculation state for one writer tenure. SQLite keeps every unfinished membership."""

    def __init__(self) -> None:
        self._steps: Generator[None, CollectionWriter, None] | None = None
        self._canonical = (0, 0)
        self._expected_revision = 0
        self._receipt_epoch = 0
        self._started_at_receipt_epoch = 0
        self._quiet: tuple[tuple[int, int], int, int] | None = None
        self._catalogue: tuple[int, tuple[int, str | None]] | None = None

    def receipts_changed(self) -> None:
        self._receipt_epoch += 1

    def due(self, conn: Connection) -> bool:
        state = _state(conn)
        return state.head > state.watermark and self._quiet != (state.canonical, state.revision, self._receipt_epoch)

    def advance(self, writer: CollectionWriter) -> bool:
        """Run one slice. False means the calculation has no more runnable work now."""
        state = _state(writer.connection)
        if state.head == state.watermark:
            self._steps = None
            return False
        if self._canonical != state.canonical:
            self._steps = None
        starting = self._steps is None
        if starting:
            if self._quiet == (state.canonical, state.revision, self._receipt_epoch):
                return False
            self._canonical = state.canonical
            self._expected_revision = state.revision
            self._started_at_receipt_epoch = self._receipt_epoch
            self._steps = self._calculate(writer, state)
        try:
            if starting:
                next(self._steps)
            else:
                # A store turn may end its writer checkout at any yield. Resume with the current one.
                self._steps.send(writer)
        except StopIteration:
            self._steps = None
            self._quiet = (self._canonical, self._expected_revision, self._started_at_receipt_epoch)
            return self.due(writer.connection)
        except BaseException:
            # A failed slice leaves SQLite memberships intact. Retry from the durable work.
            self._steps = None
            raise
        return True

    def _calculate(self, writer: CollectionWriter, state: _State) -> Generator[None, CollectionWriter, None]:
        ready: set[int] = set()
        generation = state.watermark
        while (intent := lineage_pending.next_intent(writer.connection, generation, state.head)) is not None:
            generation, has_work = intent
            if has_work:
                after = ("", 0)
                while after is not None:
                    with writer.handle.transaction(collection_free=True) as tx:
                        after = lineage_pending.prove_work(tx, generation, after).next_after
                    writer = yield
            conn = writer.connection
            if conn.execute("SELECT 1 FROM lineage_intent_work WHERE generation = ? LIMIT 1", (generation,)).fetchone() is None:
                if conn.execute("SELECT 1 FROM lineage_pending WHERE generation = ? LIMIT 1", (generation,)).fetchone():
                    ready.add(generation)
                else:
                    with writer.handle.transaction(collection_free=True) as tx:
                        lineage_pending.finish_intents(tx, [generation])
            writer = yield
        if ready:
            yield from self._derive_ready(writer, state, ready)

    def _derive_ready(
        self, writer: CollectionWriter, state: _State, ready: set[int],
    ) -> Generator[None, CollectionWriter, None]:
        members: dict[str, list[int]] = {}
        blocked: set[str] = set()
        after = ("", 0)
        while (batch := lineage_pending.member_slice(writer.connection, after)):
            for identity, generation in batch:
                if not state.watermark < generation <= state.head:
                    continue
                if generation not in ready:
                    members.pop(identity, None)
                    blocked.add(identity)
                elif identity not in blocked:
                    members.setdefault(identity, []).append(generation)
            after = batch[-1]
            writer = yield

        pages: dict[str, sensitivity_flow.Page] = {}
        bindings: list[lineage_bindings.Binding] = []
        targets: dict[str, None] = {}
        selection = instances.DefinitionsSelection(writer.root, ("categories", "relations"), server_side=True)
        type_basis = epistemic_graph.producer_type_basis(writer.root)
        identities = iter(members)
        while (batch := list(islice(identities, max(1, derivation.BATCH_PAGES // 2)))):
            with _pinned(writer) as conn:
                first, remaining = lineage_bindings.first_claims(conn, batch)
            bound = self._add_bindings(first, bindings, targets, members)
            writer = yield
            for identity, cursor in remaining:
                while cursor is not None:
                    with _pinned(writer) as conn:
                        found, cursor = lineage_bindings.current_slice(conn, identity, cursor, limit=derivation.BATCH_PAGES)
                    bound.update(self._add_bindings(found, bindings, targets, members))
                    writer = yield
            with _pinned(writer) as conn:
                pages.update(sensitivity_inputs.load_pages(conn, writer.root, batch, selection, bound=bound,
                                                           type_basis=type_basis))
            writer = yield

        boundary: dict[str, page_sensitivity.SourceProof] = {}
        sources = iter(targets)
        while (batch := list(islice(sources, derivation.BATCH_PAGES))):
            with _pinned(writer) as conn:
                # The active membership also fences a retirement that its graph receipt has not proved yet.
                pending = lineage_pending.pending_members(conn, batch)
                boundary.update(page_sensitivity.source_proofs(conn, [identity for identity in batch
                                                                        if identity not in pending]))
            writer = yield
        flow = sensitivity_flow.Flow(pages, bindings, boundary)
        while not flow.advance():
            writer = yield

        outputs = iter(pages)
        while (batch := list(islice(outputs, derivation.BATCH_PAGES))):
            results = {result.version.identity: result for result in flow.results(batch)}
            associations = ((identity, generation) for identity in results for generation in members[identity])
            while (publish := list(islice(associations, derivation.BATCH_PAGES))):
                subset = [results[identity] for identity in dict.fromkeys(identity for identity, _ in publish)]
                if not self._publish(writer, state, subset, publish):
                    return
                writer = yield
            writer = yield

    @staticmethod
    def _add_bindings(
        found: Sequence[lineage_bindings.Binding], bindings: list[lineage_bindings.Binding],
        targets: dict[str, None], members: dict[str, list[int]],
    ) -> set[str]:
        bound = set()
        for edge in found:
            bindings.append(edge)
            bound.add(edge.dependent)
            if edge.target is not None and edge.target != lineage_bindings.AMBIGUOUS and edge.target not in members:
                targets[edge.target] = None
        return bound

    def _publish(
        self, writer: CollectionWriter, state: _State, results: Sequence[page_sensitivity.Result],
        members: Sequence[lineage_pending.Membership],
    ) -> bool:
        with writer.handle.transaction(collection_free=True) as tx:
            current = _state(tx)
            if (current.canonical != state.canonical
                    or not page_sensitivity.publish_derived(tx, state.head, results, members)):
                return False
            # Class writes leave the catalogue alone. Read its facts once per burst of class commits.
            cached = self._catalogue
            facts = cached[1] if cached is not None and cached[0] == current.revision else read.vault_catalogue_facts(tx)
            before = read.catalogue_triple(facts, current.revision)
            revision = current.revision + 1
            tx.execute("UPDATE store_mode SET revision = ? WHERE id = 1", (revision,))
            after = read.catalogue_triple(facts, revision)
        self._catalogue = (revision, facts)
        self._expected_revision += 1
        resident_catalogue.advance(writer.root, before, after)
        find.on_store_commit(writer.root, before, after, (), (), ())
        derivation._signal()
        return True
