"""The store-mode vector worker rests between its turns while the machine is overloaded, and never stops for good."""
from __future__ import annotations

import os
import threading

import pytest

from evermatter import runtime_resources, semantic_drain

CPUS = 4
BUSY = CPUS + 0.5
IDLE = semantic_drain.IDLE_POLL_SECONDS
NEXT = semantic_drain.MIN_WAKE_SECONDS


class Clock:
    """The worker's time: only a turn and a wait move it, so no test sleeps."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now


class Signal(threading.Event):
    """An event whose wait moves the clock instead of the test."""

    def __init__(self, clock: Clock) -> None:
        super().__init__()
        self.clock = clock
        self.during_wait = lambda: None

    def wait(self, timeout: float | None = None) -> bool:
        if not self.is_set():
            self.clock.now += timeout
            self.during_wait()
        return self.is_set()


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(semantic_drain, "time", clock)
    monkeypatch.setattr(semantic_drain.mode, "defer_expensive_indexes", lambda: False)
    monkeypatch.setattr(runtime_resources, "effective_online_cpus", lambda: CPUS)
    return clock


def load(monkeypatch, value: float) -> None:
    monkeypatch.setattr(os, "getloadavg", lambda: (value, 0.0, 0.0), raising=False)


def worker(monkeypatch, tmp_path, clock, *turns):
    """A worker whose turns are `(seconds, progressed, more)`, or `(seconds, error)`; it stops itself after the last.

    Returns the worker and the list of the times at which its turns began.
    """
    drain = semantic_drain.StoreVectorDrain(tmp_path)
    drain._stop, drain._wake = Signal(clock), Signal(clock)
    drain._wake.set()
    began: list[float] = []

    def turn(*_args, **_kwargs):
        began.append(clock.now)
        seconds, *outcome = turns[len(began) - 1]
        clock.now += seconds
        if len(began) == len(turns):
            drain._stop.set()
        if isinstance(outcome[0], Exception):
            raise outcome[0]
        progressed, more = outcome
        return progressed, more, NEXT if more else IDLE

    monkeypatch.setattr(semantic_drain, "_store_vector_turn", turn)
    return drain, began


LAST = (0.0, False, False)


@pytest.mark.parametrize(
    ("took", "waited"),
    [(20.0, 60.0), (299.0, 897.0), (400.0, 900.0)],
    ids=["three-times", "just-below-the-limit", "at-most-15-minutes"],
)
def test_under_load_the_next_turn_waits_three_times_as_long_as_this_one_took(
    monkeypatch, tmp_path, clock, took, waited,
):
    load(monkeypatch, BUSY)
    drain, began = worker(monkeypatch, tmp_path, clock, (took, True, True), LAST)

    drain._run()

    assert began == [0.0, took + waited]


def test_a_rest_shorter_than_the_usual_wait_does_not_shorten_it(monkeypatch, tmp_path, clock):
    load(monkeypatch, BUSY)
    drain, began = worker(monkeypatch, tmp_path, clock, (2.0, True, False), LAST)

    drain._run()

    assert began == pytest.approx([0.0, 2.0 + IDLE])


def test_a_machine_that_stays_overloaded_still_gets_every_turn(monkeypatch, tmp_path, clock):
    load(monkeypatch, 100.0 * CPUS)
    drain, began = worker(monkeypatch, tmp_path, clock, *[(1000.0, True, True)] * 4, LAST)

    drain._run()

    assert began == [1900.0 * turn for turn in range(5)]


@pytest.mark.parametrize("average", [0.0, float(CPUS)], ids=["idle", "exactly-full"])
def test_without_overload_the_wait_is_as_before(monkeypatch, tmp_path, clock, average):
    load(monkeypatch, average)
    drain, began = worker(monkeypatch, tmp_path, clock, (20.0, True, True), (20.0, True, False), LAST)

    drain._run()

    assert began == pytest.approx([0.0, 20.0 + NEXT, 40.0 + NEXT + IDLE])


@pytest.mark.parametrize("outcome", [(False, True), (False, False), (RuntimeError("no model"),)],
                         ids=["more-waits", "nothing-to-do", "failed"])
def test_a_turn_without_progress_is_followed_as_before(monkeypatch, tmp_path, clock, outcome):
    load(monkeypatch, BUSY)
    drain, began = worker(monkeypatch, tmp_path, clock, (20.0, *outcome), LAST)

    drain._run()

    assert began == pytest.approx([0.0, 20.0 + (NEXT if outcome == (False, True) else IDLE)])


@pytest.mark.parametrize("platform", ["no-getloadavg", "load-unobtainable"])
def test_a_machine_that_reports_no_load_is_as_before(monkeypatch, tmp_path, clock, platform):
    if platform == "no-getloadavg":
        monkeypatch.delattr(os, "getloadavg", raising=False)
    else:
        def refuse():
            raise OSError("load average was unobtainable")

        monkeypatch.setattr(os, "getloadavg", refuse, raising=False)
    drain, began = worker(monkeypatch, tmp_path, clock, (20.0, True, True), LAST)

    drain._run()

    assert began == pytest.approx([0.0, 20.0 + NEXT])


def test_a_commit_during_a_rest_starts_no_turn_and_is_seen_when_the_rest_ends(monkeypatch, tmp_path, clock):
    load(monkeypatch, BUSY)
    drain, began = worker(monkeypatch, tmp_path, clock, (2.0, True, False), LAST)
    drain._stop.during_wait = drain.wake

    drain._run()

    # Not at 2 s, when the commit would have woken it, and not at the idle poll, which would have lost the commit.
    assert began == [0.0, 2.0 + 6.0]


def test_stop_during_a_rest_returns_at_once(monkeypatch, tmp_path, clock):
    load(monkeypatch, BUSY)
    drain, began = worker(monkeypatch, tmp_path, clock, (200.0, True, True), LAST)
    # Real events: the worker really waits, for ten minutes unless stop() ends it.
    drain._stop, drain._wake = threading.Event(), threading.Event()
    resting = threading.Event()
    wait = drain._stop.wait

    def rest(timeout=None):
        resting.set()
        return wait(timeout)

    monkeypatch.setattr(drain._stop, "wait", rest)
    drain.start()
    try:
        assert resting.wait(5.0), "the worker never rested"
        drain.wake()
    finally:
        drain.stop(timeout=5.0)  # raises when the worker is still running

    assert began == [0.0]


def test_the_log_says_once_that_the_rests_begin_and_once_that_they_end(monkeypatch, tmp_path, clock, caplog):
    loads = iter([BUSY, BUSY, 0.0, 0.0])
    monkeypatch.setattr(os, "getloadavg", lambda: (next(loads), 0.0, 0.0), raising=False)
    drain, _began = worker(monkeypatch, tmp_path, clock, *[(2.0, True, True)] * 4, LAST)

    with caplog.at_level("INFO", logger=semantic_drain.log.name):
        drain._run()

    told = [record.getMessage() for record in caplog.records if "rest between turns" in record.getMessage()]
    assert told == [
        "store-mode vectors rest between turns: the machine is overloaded", "store-mode vectors no longer rest between turns",
    ]
