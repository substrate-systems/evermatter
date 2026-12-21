"""A vault's background builds coalesce: a burst of saves and requests runs one build per job per gap.

Every save and request may ask the vault's one background slot for a build. What only these checks
catch: a burst that runs a build per trigger, a shutdown held up by a build that is only waiting, a
waiting build that records the first trigger's freshness key so the next request finds the index or
catalogue stale again, and a cold index that waits out the gap although its requests have nothing to serve.
"""

from __future__ import annotations

import threading
import time
from itertools import pairwise
from pathlib import Path

import pytest
from test_context_catalogue import _built, _page, _seed

from evermatter import context_catalogue, readiness, working_set_index, working_set_runtime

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

    working_set_runtime._schedule_build(tmp_path, job=job, label="gap")
    working_set_runtime.join_builds(tmp_path)
    working_set_runtime._schedule_build(tmp_path, job=job, label="gap")
    time.sleep(0.1)
    assert len(runs) == 1  # the second build is waiting out its job's gap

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


def test_a_request_that_ends_late_keeps_the_newer_key_another_request_brought(vault: Path, builds) -> None:
    """Requests hold their index triggers until they end, so the order they end in is not the order they read in."""
    builds(1.0, vault)
    working_set_runtime._schedule_build(vault, freshness_stamp="before-the-requests")
    working_set_runtime.join_builds(vault)
    older_read, newer_ended = threading.Event(), threading.Event()

    def older_request() -> None:
        with working_set_runtime.defer_index_refreshes():
            working_set_runtime._schedule_build(vault, freshness_stamp="older-key")
            older_read.set()
            newer_ended.wait(10)

    slow = threading.Thread(target=older_request)
    slow.start()
    assert older_read.wait(10)
    with working_set_runtime.defer_index_refreshes():
        working_set_runtime._schedule_build(vault, freshness_stamp="newer-key")
    newer_ended.set()
    slow.join(10)
    working_set_runtime.join_builds(vault)

    assert working_set_index.WorkingSetIndex(vault).freshness_stamp() == "newer-key"


def test_a_request_that_ends_during_a_newer_build_does_not_restore_its_older_key(
    vault: Path, builds, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The slot drops a pending build when it takes it, so a late trigger must compare with the build it took."""
    builds(0, vault)
    real_warm = working_set_runtime._warm_index
    newer_running, release = threading.Event(), threading.Event()

    def warm(root, stamp, stop):
        if stamp == "newer-key":
            newer_running.set()
            release.wait(10)
        real_warm(root, stamp, stop)

    monkeypatch.setattr(working_set_runtime, "_warm_index", warm)
    older_read, older_may_end = threading.Event(), threading.Event()

    def older_request() -> None:
        with working_set_runtime.defer_index_refreshes():
            working_set_runtime._schedule_build(vault, freshness_stamp="older-key")
            older_read.set()
            older_may_end.wait(10)

    slow = threading.Thread(target=older_request)
    slow.start()
    assert older_read.wait(10)
    with working_set_runtime.defer_index_refreshes():
        working_set_runtime._schedule_build(vault, freshness_stamp="newer-key")
    assert newer_running.wait(10)
    older_may_end.set()
    slow.join(10)
    release.set()
    working_set_runtime.join_builds(vault)

    assert working_set_index.WorkingSetIndex(vault).freshness_stamp() == "newer-key"


@pytest.mark.parametrize(("window", "cold"), [(0, False), (60, True)])
def test_a_trigger_while_its_jobs_build_runs_leaves_one_rerun(tmp_path: Path, builds, window: float, cold: bool) -> None:
    """The running build may have read past the save that triggered it, so the save gets one more build.

    Cold triggers, which a reader that abstains on lag sends, skip the gap, so this bounds them to one rerun per build.
    """
    builds(window, tmp_path)
    running, release = threading.Event(), threading.Event()
    runs: list[str] = []

    def job(stamp: str):
        def run() -> None:
            runs.append(stamp)
            running.set()
            release.wait(10)

        return run

    working_set_runtime._schedule_build(tmp_path, job=job("first"), label="fold")
    assert running.wait(10)
    for stamp in ("second", "third"):
        working_set_runtime._schedule_build(tmp_path, job=job(stamp), label="fold", cold=cold)
    release.set()
    working_set_runtime.join_builds(tmp_path)

    assert runs == ["first", "third"]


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


def _stream(root: Path, job, seconds: float) -> threading.Thread:
    """Trigger `job` every few milliseconds for `seconds`, as a stream of saves does."""

    def run() -> None:
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            working_set_runtime._schedule_build(root, job=job, label="stream")
            time.sleep(0.005)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


@pytest.mark.parametrize("cold", [False, True])
def test_a_stream_of_one_jobs_triggers_never_starves_a_sibling_in_the_slot(tmp_path: Path, builds, cold: bool) -> None:
    builds(WINDOW, tmp_path)
    sibling: list[float] = []
    stream = _stream(tmp_path, lambda: None, 4 * WINDOW)
    time.sleep(0.1)  # the stream holds the slot

    asked = time.monotonic()
    working_set_runtime._schedule_build(tmp_path, job=lambda: sibling.append(time.monotonic()), label="sibling", cold=cold)
    stream.join()
    working_set_runtime.join_builds(tmp_path)

    assert sibling, "the sibling's trigger was dropped while the stream held the slot"
    # Cold or not, a sibling that never ran is ready at once: it waits for the stream's build, never its gap.
    assert sibling[0] - asked < WINDOW, sibling[0] - asked


def test_two_jobs_streaming_together_each_keep_their_window(tmp_path: Path, builds) -> None:
    builds(WINDOW, tmp_path)
    BUILD = 0.1  # long enough that each job's triggers wait behind the other's build
    runs: dict[str, list[float]] = {"first": [], "second": []}

    def trigger(label: str, until: float) -> None:
        while time.monotonic() < until:
            working_set_runtime._schedule_build(
                tmp_path, job=lambda: (runs[label].append(time.monotonic()), time.sleep(BUILD)), label=label
            )
            time.sleep(0.005)

    until = time.monotonic() + 3 * WINDOW
    threads = [threading.Thread(target=trigger, args=(label, until), daemon=True) for label in runs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    working_set_runtime.join_builds(tmp_path)

    for label, times in runs.items():
        assert times, f"{label} never ran"
        gaps = [later - earlier for earlier, later in pairwise(times)]
        # Without its own gap a pending job runs right behind its sibling, and the two keep the slot busy.
        assert not gaps or min(gaps) >= 0.9 * WINDOW, (label, gaps)


def test_a_key_move_builds_the_owner_map_once_after_the_index(
    tmp_path: Path, builds, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner map's key includes the index generation: queued first, it would be built before the index and again after."""
    builds(0.05, tmp_path)
    generation = {"index": 0}
    monkeypatch.setattr(
        working_set_runtime, "_warm_index", lambda root, stamp, stop: generation.update(index=generation["index"] + 1)
    )
    held, release = threading.Event(), threading.Event()
    working_set_runtime._schedule_build(tmp_path, job=lambda: (held.set(), release.wait(10)), label="held")
    assert held.wait(10)  # the slot is busy, so both builds below are ready together when it frees

    owner_map_saw: list[int] = []
    working_set_runtime._schedule_build(tmp_path, job=lambda: owner_map_saw.append(generation["index"]), label="owner map")
    working_set_runtime._schedule_build(tmp_path, freshness_stamp="key-move")
    release.set()
    working_set_runtime.join_builds(tmp_path)

    assert owner_map_saw == [1], owner_map_saw  # one build, and it read the generation the index built


def test_a_coalesced_catalogue_fold_records_the_newest_key_a_save_brought(vault: Path, builds) -> None:
    """The fold reads the vault after its gap, so it must record the last save's key, not the first one's.

    Recording an older key leaves the catalogue reading as behind the vault it just folded, and the next
    request schedules another fold of nothing.
    """
    builds(1.0, vault)
    _seed(vault)
    _built(vault).close()
    context_catalogue._schedule(vault, "before-the-burst", "burst")
    working_set_runtime.join_builds(vault)
    for stamp in ("first-save", "second-save", "third-save"):
        _page(vault, stamp, "topics: [harbour]\n")
        context_catalogue._schedule(vault, stamp, "burst")
    working_set_runtime.join_builds(vault)

    assert context_catalogue.ContextCatalogue(vault).freshness_stamp() == "third-save"
