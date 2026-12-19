"""A vault's background builds coalesce: a burst of saves and requests runs one build per window.

Every save and request may ask the vault's one background slot for a build. What only these checks
catch: a burst that runs a build per trigger, a shutdown held up by a build that is only waiting, a
waiting build that records the first trigger's freshness key so the next request finds the index
stale again, and a cold index that waits out the window although its requests have nothing to serve.
"""

from __future__ import annotations

import threading
import time
from itertools import pairwise
from pathlib import Path

import pytest

from evermatter import readiness, working_set_index, working_set_runtime

#: Short enough to keep the burst test quick, long enough to tell apart from the scheduling noise.
WINDOW = 0.5


@pytest.fixture
def builds(monkeypatch: pytest.MonkeyPatch):
    """Set the coalescing window; leave no bound stop or build behind."""
    roots: list[Path] = []

    def window(seconds: float, root: Path) -> None:
        monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, str(seconds))
        roots.append(root)

    yield window
    for root in roots:
        working_set_runtime.stop_builds(root)
        working_set_runtime.join_builds(root)
    working_set_runtime.reset_caches_for_tests()


def test_a_burst_of_triggers_runs_one_build_per_window(tmp_path: Path, builds) -> None:
    builds(WINDOW, tmp_path)
    runs: list[float] = []

    def job() -> None:
        runs.append(time.monotonic())

    started = time.monotonic()
    while time.monotonic() - started < 2.5 * WINDOW:
        working_set_runtime._schedule_build(tmp_path, job=job, label="burst")
        time.sleep(0.005)
    working_set_runtime.join_builds(tmp_path)

    assert runs[0] - started < WINDOW  # the first build has no earlier one to wait for
    assert len(runs) >= 2  # the burst still gets its build
    gaps = [later - earlier for earlier, later in pairwise(runs)]
    assert min(gaps) >= 0.9 * WINDOW, gaps


def test_stopping_the_runtime_ends_a_build_that_waits_out_its_window(tmp_path: Path, builds) -> None:
    builds(60, tmp_path)
    stop = threading.Event()
    working_set_runtime.bind_shutdown(tmp_path, stop)
    runs: list[float] = []

    def job() -> None:
        runs.append(time.monotonic())

    working_set_runtime._schedule_build(tmp_path, job=job, label="first")
    working_set_runtime.join_builds(tmp_path)
    working_set_runtime._schedule_build(tmp_path, job=job, label="waiting")
    time.sleep(0.1)
    assert len(runs) == 1  # the second build is waiting out the window

    stopping = time.monotonic()
    working_set_runtime.stop_builds(tmp_path)
    working_set_runtime.join_builds(tmp_path)
    assert time.monotonic() - stopping < 5
    assert len(runs) == 1  # a stopped build does not start its work


def test_a_waiting_index_build_records_the_newest_key_a_trigger_brought(vault: Path, builds) -> None:
    builds(1.0, vault)
    working_set_runtime._schedule_build(vault, freshness_stamp="before-the-burst")
    working_set_runtime.join_builds(vault)
    for stamp in ("first-save", "second-save", "third-save"):
        working_set_runtime._schedule_build(vault, freshness_stamp=stamp)
    working_set_runtime.join_builds(vault)

    assert working_set_index.WorkingSetIndex(vault).freshness_stamp() == "third-save"


def test_an_index_with_no_anchors_builds_without_waiting_out_the_window(
    vault: Path, builds, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cold index's requests abstain until it is built, so its build starts at once."""
    builds(30, vault)
    working_set_runtime._schedule_build(vault)
    working_set_runtime.join_builds(vault)  # the slot's last build ended just now
    index = working_set_index.WorkingSetIndex(vault)
    assert index.anchors()
    index.reset()
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)

    asked = time.monotonic()
    state, _index, _stale = working_set_runtime.ensure_index(vault, warm_wait=lambda: 10.0)
    assert state == "index_warming"
    working_set_runtime.join_builds(vault)
    assert time.monotonic() - asked < 15
    assert working_set_index.WorkingSetIndex(vault).anchors()
