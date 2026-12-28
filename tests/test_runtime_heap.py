"""A cycle that died among frozen objects is freed once the heap has doubled, and at no request's cost."""

from __future__ import annotations

import gc
import sys
import threading
import time
import weakref
from collections.abc import Iterator

import pytest

from evermatter import embeddings, foreground_priority, runtime_heap, warmup


class _Page:
    """Something a rebuild keeps, in a cycle with itself."""

    def __init__(self) -> None:
        self.me = self


@pytest.fixture(autouse=True)
def tended(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(runtime_heap, "LOOK_SECONDS", 0.05)
    monkeypatch.setattr(runtime_heap, "QUIET_SECONDS", 0.05)
    monkeypatch.setattr(runtime_heap, "LONG_SECONDS", 0.0)  # each full collection freezes what it left
    monkeypatch.setattr(runtime_heap, "_thawed", False)  # an earlier module may have unloaded a model
    yield
    gc.unfreeze()


def _dead_and_frozen() -> weakref.ref[_Page]:
    page = _Page()
    gc.collect()  # with `keep` in place this freezes the page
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


def test_a_short_collection_freezes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a server that fills with dead cycles: what a request still used at a short collection was frozen for good."""
    monkeypatch.setattr(runtime_heap, "LOOK_SECONDS", 60.0)
    monkeypatch.setattr(runtime_heap, "LONG_SECONDS", 60.0)
    stop = runtime_heap.start()
    try:
        page = _Page()
        gc.collect()
        gone = weakref.ref(page)
        del page
        gc.collect()
        assert gone() is None
    finally:
        stop()


def test_a_thaw_beside_another_collection_freezes_what_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a heap that stays thawed: a collection beside another one returns at once and freezes nothing."""
    monkeypatch.setattr(runtime_heap.gc, "collect", lambda: 0)
    heap = runtime_heap._Heap()
    heap.thaw()
    assert gc.get_freeze_count() > 0
    assert heap.settled and not heap.added


def test_an_unload_settles_the_heap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches an unloaded model that adds the whole heap to the sum, so that the next look counts it all."""
    monkeypatch.setattr(runtime_heap, "LONG_SECONDS", 60.0)
    heap = runtime_heap._Heap()
    heap.added = 1_000_000
    gc.callbacks.append(heap.keep)
    try:
        runtime_heap.collect_all()
    finally:
        gc.callbacks.remove(heap.keep)
    assert heap.settled == pytest.approx(gc.get_freeze_count(), rel=0.01)
    assert not heap.added


def test_the_count_disturbs_no_other_thread() -> None:
    """Catches a request that fails with a SystemError: a tuple it was building was held by the list that is counted."""
    heap, stopped, failed = runtime_heap._Heap(), threading.Event(), []
    ballast = [[index] for index in range(200_000)]

    def build() -> None:
        while not stopped.is_set():
            try:
                tuple(index for index in range(200))
            except SystemError as error:
                failed.append(error)

    builders = [threading.Thread(target=build, daemon=True) for _ in range(2)]
    interval = sys.getswitchinterval()
    sys.setswitchinterval(0.0001)  # so that a thread gets its turn within a short count too
    gc.callbacks.append(heap.keep)
    try:
        for builder in builders:
            builder.start()
        for _ in range(30):
            gc.unfreeze()
            gc.collect()
    finally:
        stopped.set()
        for builder in builders:
            builder.join(30)
        gc.callbacks.remove(heap.keep)
        sys.setswitchinterval(interval)
    assert ballast and heap.added
    assert not failed


def test_what_a_long_collection_froze_is_added_up() -> None:
    heap = runtime_heap._Heap()
    gc.callbacks.append(heap.keep)
    try:
        gc.unfreeze()
        gc.collect()
    finally:
        gc.callbacks.remove(heap.keep)
    assert heap.added == pytest.approx(gc.get_freeze_count(), rel=0.01)


def test_the_end_of_a_warm_up_is_added_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a warm-up that freezes beside the sum."""
    monkeypatch.setattr(runtime_heap, "LONG_SECONDS", 60.0)
    heap = runtime_heap._Heap()
    gc.callbacks.append(heap.keep)
    try:
        warmup._settle_heap()
    finally:
        gc.callbacks.remove(heap.keep)
    assert heap.added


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


@pytest.mark.parametrize(("added", "frozen", "due", "left"), [
    (900_000, None, False, (1_000_000, 900_000)),  # too little was frozen for a thaw, whatever has gone since: nothing is counted
    (1_000_000, 2_000_000, True, (1_000_000, 1_000_000)),
    (1_000_000, 1_600_000, False, (1_000_000, 600_000)),  # some of it has gone, and the sum goes on from the rest
    (1_000_000, 700_000, False, (700_000, 0)),  # a size that held what a rebuild replaced would put the thaw off
])
def test_the_frozen_objects_are_counted_only_when_a_thaw_could_be_due(
    monkeypatch: pytest.MonkeyPatch, added: int, frozen: int | None, due: bool, left: tuple[int, int]
) -> None:
    """Defect (27 Dec 2026): each hourly look counted them all, and held every thread until they were back from disk."""
    def count() -> int:
        assert frozen is not None, "the look walked the frozen heap"
        return frozen

    monkeypatch.setattr(runtime_heap.gc, "get_freeze_count", count)
    heap = runtime_heap._Heap()
    heap.settled, heap.added = 1_000_000, added
    assert (heap.due(), (heap.settled, heap.added)) == (due, left)


def test_a_heap_that_stays_just_below_its_double_is_not_counted_at_every_look(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the hourly pause of a server whose rebuilds only replace what they froze."""
    counts: list[int] = []
    monkeypatch.setattr(runtime_heap.gc, "get_freeze_count", lambda: counts.append(1) or 1_950_000)
    heap = runtime_heap._Heap()
    heap.settled, heap.added = 1_000_000, 950_000
    for _look in range(48):
        heap.added += 100_000
        assert not heap.due()
    assert 1 <= len(counts) <= 48 * 100_000 // runtime_heap.WORTH_A_THAW + 1


def test_a_small_heap_is_left_alone_and_the_first_look_counts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a long pause for a small heap, and an hour after the start one that only counts what was added up already."""
    monkeypatch.setattr(runtime_heap.gc, "get_freeze_count", lambda: pytest.fail("the look walked the frozen heap"))
    heap = runtime_heap._Heap()
    heap.added = runtime_heap.WORTH_A_THAW - 1
    assert not heap.due() and heap.settled is None
    heap.added = 700_000
    assert not heap.due() and (heap.settled, heap.added) == (700_000, 0)


@pytest.mark.parametrize("tended_heap", [True, False])
def test_what_a_start_leaves_is_frozen_and_added_up(monkeypatch: pytest.MonkeyPatch, tended_heap: bool) -> None:
    """Catches a start that is missing in the sum: the heap then counts as doubled long before it is."""
    monkeypatch.setattr(runtime_heap, "LONG_SECONDS", 60.0)
    heap, page = runtime_heap._Heap(), _Page()
    if tended_heap:
        gc.callbacks.append(heap.keep)
    try:
        gc.unfreeze()
        runtime_heap.collect_and_freeze()
        added = heap.added
        gc.collect()
    finally:
        if tended_heap:
            gc.callbacks.remove(heap.keep)
    assert page.me is page and gc.get_freeze_count() > 0
    assert added == (pytest.approx(gc.get_freeze_count(), rel=0.01) if tended_heap else 0)
    assert heap.added == added, "a short collection after it freezes nothing"


def test_a_server_that_ended_leaves_nothing_behind() -> None:
    before = list(gc.callbacks)
    stop = runtime_heap.start()
    assert len(gc.callbacks) == len(before) + 1
    stop()
    assert gc.callbacks == before
    assert not [thread for thread in threading.enumerate() if thread.name == "runtime-heap"]
