"""A process that stood still says so in its log, with the collector's share of the stop."""

from __future__ import annotations

import gc
import logging
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from evermatter import runtime_pauses


@pytest.fixture
def lines(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> Iterator[Callable[[str], list[str]]]:
    """Watch with short times. The value waits for a line with the given words and returns all lines."""
    monkeypatch.setattr(runtime_pauses, "BEAT_SECONDS", 0.02)
    monkeypatch.setattr(runtime_pauses, "REPORT_SECONDS", 0.4)
    caplog.set_level(logging.WARNING, logger=runtime_pauses.__name__)

    def read(words: str) -> list[str]:
        until = time.monotonic() + 30
        while not any(words in line for line in caplog.messages) and time.monotonic() < until:
            time.sleep(0.02)
        return caplog.messages

    stop = runtime_pauses.start()
    yield read
    stop()


def _hold(seconds: float) -> None:
    """Keep the interpreter to this thread for so much of its processor time, as one native operation does."""
    kept = sys.getswitchinterval()
    sys.setswitchinterval(60)
    try:
        until = time.thread_time() + seconds
        while time.thread_time() < until:
            pass
    finally:
        sys.setswitchinterval(kept)


def _figures(line: str) -> list[float]:
    return [float(found) for found in re.findall(r"(\d+\.\d+) s", line)]


def test_a_long_collection_is_named_with_the_thread_that_began_it(lines: Callable[[str], list[str]]) -> None:
    """Catches a pause of a background thread that no measured call sees."""
    def slow(phase: str, info: Any) -> None:
        if phase == "start" and info["generation"] == 2:  # a small collection of another thread is not the one meant
            _hold(0.6)

    gc.callbacks.append(slow)  # after the watcher's own, so the hold falls inside the collection
    try:
        worker = threading.Thread(target=gc.collect, name="corpus-rebuild")
        worker.start()
        worker.join()
    finally:
        gc.callbacks.remove(slow)
    assert any("a garbage collection took" in line and "(generation 2, " in line and "begun by corpus-rebuild)" in line
               for line in lines("begun by corpus-rebuild"))
    said = lines("stood still")
    took = _figures(next(line for line in said if "begun by corpus-rebuild" in line))[0]
    stood, collected, processor = _figures(next(line for line in said if "stood still" in line))
    # The watcher can wake while the collection still runs. It waits for the end, and that wait is no part of the stop.
    assert 0.6 <= took <= collected
    assert min(stood, processor) >= 0.6, "the interpreter was at work through the stop"


def test_a_stop_that_is_not_the_collectors_says_so(lines: Callable[[str], list[str]]) -> None:
    """Catches a stop that is laid to the collector, or that no line tells of, when other work held the interpreter."""
    gc.disable()
    try:
        _hold(0.8)
        said = lines("stood still")
    finally:
        gc.enable()
    stood, collected, processor = _figures(next(line for line in said if "stood still" in line))
    assert (stood >= 0.8, collected, processor >= 0.8) == (True, 0.0, True)
    assert not any("a garbage collection took" in line for line in said)


def test_a_collection_that_ends_as_the_watcher_looks_is_counted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Catches a stop of the collector that says it was not: the look can come before the collection's time is added."""
    monkeypatch.setattr(runtime_pauses, "REPORT_SECONDS", 0.4)
    collections = runtime_pauses._Collections()
    watch = runtime_pauses._Watch(collections)
    collections.seen("start", {})
    time.sleep(0.5)
    ending = threading.Timer(0.1, collections.seen, ("stop", {"generation": 2, "collected": 3}))
    ending.start()
    watch.look()
    ending.join()
    assert ["took" in line for line in caplog.messages] == [True, False]
    assert _figures(caplog.messages[1])[1] >= 0.5


def test_the_watchers_own_wait_is_no_stop(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Catches a stop that is told although the other threads ran: a collection can run code that waits."""
    monkeypatch.setattr(runtime_pauses, "REPORT_SECONDS", 0.4)
    collections = runtime_pauses._Collections()
    watch = runtime_pauses._Watch(collections)
    collections.seen("start", {})
    ending = threading.Timer(0.6, collections.seen, ("stop", {"generation": 2, "collected": 3}))
    ending.start()
    watch.look()
    ending.join()
    watch.look()
    assert not any("stood still" in line for line in caplog.messages)


def test_the_shortest_stop_that_counts_gets_a_line_wherever_it_begins(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Catches a stop that passes in silence because it began in the middle of a beat."""
    clock = [100.0]
    monkeypatch.setattr(runtime_pauses.time, "perf_counter", lambda: clock[0])
    watch = runtime_pauses._Watch(runtime_pauses._Collections())
    clock[0] += runtime_pauses.REPORT_SECONDS  # it began right after a look, and the next look comes as it ends
    watch.look()
    assert len(caplog.messages) == 1
    clock[0] += runtime_pauses.BEAT_SECONDS
    watch.look()
    assert len(caplog.messages) == 1, "a look in time says nothing"


def test_a_pause_right_before_the_end_is_not_lost(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(runtime_pauses, "BEAT_SECONDS", 60.0)
    monkeypatch.setattr(runtime_pauses, "REPORT_SECONDS", 0.2)
    stop = runtime_pauses.start()
    time.sleep(0.3)
    stop()
    assert any("stood still" in line for line in caplog.messages)


def test_a_server_that_ended_leaves_no_watcher() -> None:
    before = list(gc.callbacks)
    stop = runtime_pauses.start()
    assert len(gc.callbacks) == len(before) + 1
    stop()
    assert gc.callbacks == before
    assert not [thread for thread in threading.enumerate() if thread.name == "runtime-pauses"]
