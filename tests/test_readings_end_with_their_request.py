"""What a reading of the vault keeps goes with its request, and waits for no collection."""

from __future__ import annotations

import gc
import weakref
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import _drain_background_threads

from evermatter import (
    audit,
    commands,
    epistemic_graph,
    lexstore,
    relation_census,
    runtime_heap,
    semantic_index,
)
from evermatter.governance import connector_boundary
from evermatter.vocabulary import instances


@pytest.fixture(autouse=True)
def unfrozen() -> Iterator[None]:
    yield
    gc.unfreeze()


PAGES = tuple(f"Knowledge Base/Notes/Insights/invented-{number}.md" for number in range(4))


@pytest.fixture
def read_vault(vault: Path, warm_managed_cell: Callable[..., None]) -> Path:
    """A vault whose invented pages have units and relations, with its indexes built."""
    for number, path in enumerate(PAGES):
        (vault / path).write_text(
            "---\ntype: insight\nstatus: active\ncreated: 2026-06-03\nupdated: 2026-06-04\n---\n\n"
            f"# Invented {number}\n\n## Claim\n\nThe harbor lamp {number} is amber.\n\n"
            f"## Observations\n\n- [fact] The harbor lamp {number} is lit at dusk ^lamp-{number}\n\n"
            f"## Relations\n\n- supports [[invented-{(number + 1) % len(PAGES)}]]\n",
            encoding="utf-8",
        )
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    warm_managed_cell(vault)
    return vault


@pytest.mark.parametrize("operation", [
    pytest.param(lambda root: commands.op_find(root, query="harbor", categories=["fact"]), id="category search"),
    pytest.param(lambda root: commands.op_find(root, query="harbor lamp dusk"), id="hybrid find"),
    pytest.param(
        lambda root: commands.op_schema_memory(root, subject="relations", operation="census"), id="relation census",
    ),
    pytest.param(audit.audit, id="full audit"),
])
def test_a_reading_ends_with_its_operation(
    read_vault: Path, monkeypatch: pytest.MonkeyPatch, operation: Callable[[Path], Any],
) -> None:
    """Catches a reading in a cycle: it stays until a collection, and for good when one froze it as it was read."""
    operation(read_vault)  # what the process keeps between operations is built now
    # A managed process proves a cold graph on a thread, and a find skips its graph lane until that ended.
    _drain_background_threads()
    operation(read_vault)
    _drain_background_threads()
    readings: list[weakref.ref[semantic_index.Interpretations]] = []
    interpreted = 0
    begin, interpret = semantic_index.Interpretations.__init__, semantic_index.Interpretations.parent

    def begun(self: semantic_index.Interpretations, *args: Any, **kwargs: Any) -> None:
        begin(self, *args, **kwargs)
        readings.append(weakref.ref(self))

    def counted(self: semantic_index.Interpretations, *args: Any) -> semantic_index.SelectedParent:
        nonlocal interpreted
        interpreted += 1
        parent = interpret(self, *args)
        gc.freeze()
        return parent

    monkeypatch.setattr(semantic_index.Interpretations, "__init__", begun)
    monkeypatch.setattr(semantic_index.Interpretations, "parent", counted)
    runtime_heap.collect_all()
    gc.disable()
    try:
        operation(read_vault)
        assert interpreted or readings, "the operation began no reading, so this proves nothing"
        gc.unfreeze()  # `gc.get_objects` passes frozen objects by
        assert sum(type(left) is semantic_index.SelectedParent for left in gc.get_objects()) == 0
        assert sum(ref() is not None for ref in readings) == 0
    finally:
        gc.enable()


def _refuse_the_assignment(*_args: Any, **_kwargs: Any) -> None:
    raise instances.AssignmentRequired("REGISTRY_ASSIGNMENT_REQUIRED: invented")


def _refuse_the_boundary(*_args: Any, **_kwargs: Any) -> None:
    try:
        raise PermissionError(13, "invented")
    except PermissionError as error:
        raise connector_boundary.BoundaryUnavailable() from error


@pytest.mark.parametrize("reader, refuse", [
    ("configuration", _refuse_the_assignment), ("configuration", _refuse_the_boundary), ("select", _refuse_the_assignment),
])
def test_a_reading_whose_definitions_are_refused_ends_with_its_operation(
    vault: Path, monkeypatch: pytest.MonkeyPatch, reader: str, refuse: Callable[..., None],
) -> None:
    """Catches a kept refusal whose traceback holds the reading, and one that a second read answers differently."""
    monkeypatch.setattr(instances, reader, refuse)
    gc.disable()
    try:
        reading = semantic_index.Interpretations(vault)
        assert reading.snapshots("invented-scope") is None
        told = []
        for _ in range(2):
            with pytest.raises(ValueError) as refused:
                reading.selection.snapshot("categories", "invented-scope")
            told.append((type(refused.value), str(refused.value), type(refused.value.__cause__)))
            del refused
        assert told[0] == told[1]
        left = weakref.ref(reading), weakref.ref(reading.selection)
        del reading
        assert [ref() for ref in left] == [None, None]
    finally:
        gc.enable()


def _undecoded() -> UnicodeDecodeError:
    try:
        b"\xff".decode("utf-8")
    except UnicodeDecodeError as error:
        return error
    raise AssertionError("the byte decodes")


@pytest.mark.parametrize("made", [
    lambda: PermissionError(13, "invented", "invented.yaml"), _undecoded, connector_boundary.BoundaryUnavailable,
    lambda: instances.AssignmentRequired("REGISTRY_ASSIGNMENT_REQUIRED: invented"),
], ids=["os error", "undecoded text", "own constructor", "registry"])
def test_a_kept_refusal_is_raised_again_with_all_it_says(made: Callable[[], ValueError | OSError]) -> None:
    """Catches a second read that answers with another message, or loses the file name or the cause."""
    def told(error: BaseException) -> tuple[Any, ...]:
        fields = ("filename", "errno", "encoding", "object", "start", "reason", "detail")
        return type(error), str(error), error.args, error.__cause__, *(getattr(error, name, None) for name in fields)

    error = made()
    error.__cause__ = KeyError("invented")
    error.detail = "invented"  # type: ignore[union-attr]
    before = told(error)
    kept = instances.kept_refusal(error)
    for _ in range(2):
        with pytest.raises(type(error)) as raised:
            instances.raise_refusal(kept)
        assert raised.value is not kept and told(raised.value) == before
    assert told(kept) == before and kept.__traceback__ is None


def _graph_view(root: Path, conn: Any) -> epistemic_graph.GraphView:
    return epistemic_graph.GraphView(root, conn)


def _census_view(root: Path, conn: Any) -> epistemic_graph.GraphView:
    return relation_census._Reader(root, conn, None).view


@pytest.mark.parametrize("owner", [_graph_view, _census_view])
def test_parents_whose_view_is_gone_admit_nothing(read_vault: Path, owner: Callable[..., Any]) -> None:
    """Catches parents that keep their view, or that admit a page once nothing can decide on it."""
    conn = epistemic_graph.EpistemicGraphIndex(read_vault)._open_read_snapshot()
    gc.disable()
    try:
        view = epistemic_graph.GraphView(read_vault, conn)
        assert view.allowed(PAGES[0]) and view.parent(PAGES[0]) is not None
        parents = owner(read_vault, conn).parents
        with pytest.raises(ReferenceError):
            parents.allowed(PAGES[0])
        with pytest.raises(ReferenceError):
            parents.admit(PAGES)
        with pytest.raises(ReferenceError):
            parents.parent(PAGES[0])
        assert parents._admitted == {} and parents._parents == {}
    finally:
        gc.enable()
        conn.close()


def test_a_census_view_whose_reader_is_gone_admits_nothing(read_vault: Path) -> None:
    """Catches a view that keeps its census reader, or that admits a page once the reader cannot decide on it."""
    conn = epistemic_graph.EpistemicGraphIndex(read_vault)._open_read_snapshot()
    gc.disable()
    try:
        reader = relation_census._Reader(read_vault, conn, None)
        assert reader.view.keep(PAGES[0]) and not reader.view.keep("Knowledge Base/Notes/Insights/absent.md")
        view = reader.view
        del reader
        with pytest.raises(ReferenceError):
            view.allowed(PAGES[0])
        with pytest.raises(ReferenceError):
            view.parent(PAGES[0])
    finally:
        gc.enable()
        conn.close()


def test_unit_parents_whose_view_is_gone_read_nothing(read_vault: Path) -> None:
    """Catches unit parents that keep their view. Admission needs no view here, so it still answers, and right."""
    conn = lexstore.get_store(read_vault)._connect()
    gc.disable()
    try:
        assert lexstore._SelectedUnits(read_vault, conn, admitted={PAGES[0]}).parents.allowed(PAGES[0])
        parents = lexstore._SelectedUnits(read_vault, conn, admitted={PAGES[0]}).parents
        assert not parents.allowed(PAGES[1])
        with pytest.raises(ReferenceError):
            parents.parent(PAGES[0])
        assert parents._parents == {}
    finally:
        gc.enable()
        conn.close()
