"""A cycle that died among frozen objects is freed once the heap has doubled, and at no request's cost."""

from __future__ import annotations

import gc
import threading
import time
import weakref
from collections.abc import Iterator

import pytest

from evermatter import embeddings, foreground_priority, runtime_heap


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
