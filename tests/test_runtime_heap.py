"""A cycle that died among frozen objects is freed once the heap has doubled, and at no request's cost."""

from __future__ import annotations

import gc
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from evermatter import (
    audit,
    commands,
    embeddings,
    epistemic_graph,
    foreground_priority,
    lexstore,
    relation_census,
    runtime_heap,
    semantic_index,
)


class _Page:
    """Something a rebuild keeps, in a cycle with itself."""

    def __init__(self) -> None:
        self.me = self


@pytest.fixture(autouse=True)
def tended(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(runtime_heap, "LOOK_SECONDS", 0.05)
    monkeypatch.setattr(runtime_heap, "QUIET_SECONDS", 0.05)
    yield
    gc.unfreeze()


def _dead_and_frozen() -> weakref.ref[_Page]:
    page = _Page()
    gc.collect()  # with `_keep` in place this freezes the page
    return weakref.ref(page)


def _gone(page: weakref.ref[_Page], seconds: float) -> bool:
    until = time.monotonic() + seconds
    while page() is not None and time.monotonic() < until:
        time.sleep(0.02)
    return page() is None


def test_a_model_that_is_unloaded_goes_although_it_was_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a model that stays in memory for good: a cycle holds it, and a collection passes frozen objects by."""
    monkeypatch.setattr(runtime_heap, "LOOK_SECONDS", 60.0)
    stop = runtime_heap.start()
    try:
        monkeypatch.setattr(embeddings, "_RERANKER", _Page())
        gc.collect()
        model = weakref.ref(embeddings._RERANKER)
        assert embeddings.unload_reranker()
        assert model() is None
    finally:
        stop()


def test_a_dead_cycle_goes_when_the_heap_has_doubled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a server that grows for good with each cycle that dies after it was frozen."""
    monkeypatch.setattr(runtime_heap._Heap, "due", lambda _heap: True)
    stop = runtime_heap.start()
    try:
        assert _gone(_dead_and_frozen(), 30)
    finally:
        stop()
    assert gc.get_freeze_count() > 0, "what is left is frozen again"


def test_a_thaw_beside_another_collection_does_not_end_the_thread(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Catches a heap that is never tended again: a collection beside another one returns at once and freezes nothing."""
    monkeypatch.setattr(gc, "get_freeze_count", lambda: 0)
    with caplog.at_level("INFO", logger=runtime_heap.log.name):
        runtime_heap._Heap().thaw()
    assert "0 after" in caplog.text


def test_a_heap_is_not_thawed_while_a_request_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a request that waits for the one long pause."""
    monkeypatch.setattr(runtime_heap._Heap, "due", lambda _heap: True)
    with foreground_priority.foreground():
        stop = runtime_heap.start()
        try:
            page = _dead_and_frozen()
            assert not _gone(page, 0.5)
            monkeypatch.setattr(runtime_heap, "PATIENCE_SECONDS", 0.0)
        finally:
            stop()
        stop = runtime_heap.start()
        try:
            assert _gone(page, 30), "a server that is never quiet would grow for good"
        finally:
            stop()


@pytest.mark.parametrize(("sizes", "due"), [
    ((1_000_000, 1_900_000), False),
    ((1_000_000, 2_000_000), True),
    ((10_000, 400_000), False),
    ((10_000, 510_000), True),
])
def test_a_thaw_is_due_when_the_heap_has_doubled_and_is_worth_it(
    monkeypatch: pytest.MonkeyPatch, sizes: tuple[int, int], due: bool
) -> None:
    """Catches a long pause for a small heap, or at each look."""
    counts = iter(sizes)
    monkeypatch.setattr(runtime_heap.gc, "get_freeze_count", lambda: next(counts))
    heap = runtime_heap._Heap()
    assert (heap.due(), heap.due()) == (False, due)


def test_a_server_that_ended_leaves_nothing_behind() -> None:
    before = list(gc.callbacks)
    stop = runtime_heap.start()
    assert gc.callbacks == [*before, runtime_heap._keep]
    stop()
    assert gc.callbacks == before
    assert not [thread for thread in threading.enumerate() if thread.name == "runtime-heap"]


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
        assert interpreted, "the operation interpreted no page, so this proves nothing"
        gc.unfreeze()  # `gc.get_objects` passes frozen objects by
        assert sum(type(left) is semantic_index.SelectedParent for left in gc.get_objects()) == 0
        assert sum(ref() is not None for ref in readings) == 0
    finally:
        gc.enable()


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
