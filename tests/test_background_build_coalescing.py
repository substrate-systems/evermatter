"""A vault's background builds coalesce: a burst of saves and requests runs one build per job per gap.

Every save and request may ask the vault's one background slot for a build. What only these checks
catch: a burst that runs a build per trigger, a shutdown held up by a build that is only waiting, a
waiting build that records the first trigger's freshness key so the next request finds the index or
catalogue stale again, a cold index that waits out the gap although its requests have nothing to serve,
and a write whose rebuild waits for a recall, which is then answered from before the write.
"""

from __future__ import annotations

import contextvars
import logging
import os
import threading
import time
from itertools import pairwise
from pathlib import Path

import pytest
from test_context_catalogue import _built, _page, _seed
from test_relation_endpoints import _served

from evermatter import (
    add,
    commands,
    context_catalogue,
    context_views,
    embeddings,
    foreground_priority,
    freshness,
    readiness,
    schema,
    working_set_index,
    working_set_runtime,
)
from evermatter.governance import principal
from evermatter.vault import walk_vault_md
from evermatter.writer_lease import invoke_command

#: Short enough to keep the burst test quick, long enough to tell apart from the scheduling noise.
WINDOW = 0.5
OWNER = principal.owner_principal(surface="library")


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


#: A Records collection no recall has seen: the owner map lists it only once it is built from the write.
COLLECTION = "Sourdough bakes"


def _activate(root: Path) -> dict:
    """The owner's next activation packet, as a recall reads it."""
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
    with principal.request_scope(OWNER):
        return invoke_command(command, root, turn="How did my last sourdough bake turn out?", max_chars=8000)


def _listed_collections(packet: dict) -> set[str]:
    return {item["title"] for item in packet["map"]["items"] if item["kind"] == "collection"}


def _bake(call, day: str) -> dict:
    return call("add_record", {
        "collection": COLLECTION,
        "item": {"loaf": "country loaf", "bake_date": day, "hydration_pct": 75},
        "why": "The person bakes most weeks and compares loaves.",
        "new_collection": {"natural_key": ["loaf", "bake_date"]},
    })


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, builds):
    """A vault served in a managed runtime as the service serves it, its index current and the owner's map held."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    root, call = _served(tmp_path, monkeypatch)
    builds(WINDOW, root)
    working_set_runtime.reset_caches_for_tests()
    context_catalogue.reset_behind_for_tests()
    with context_views._OWNER_MAPS_LOCK:
        context_views._OWNER_MAPS.clear()
    # The service's file watcher keeps this registry live; each write below publishes to it.
    pages = [(str(page), freshness.stat_signature(page)) for page in walk_vault_md(root)]
    freshness.seed(root, "vault", pages)
    freshness.seed(root, "kb", [entry for entry in pages if Path(entry[0]).is_relative_to(root / "Knowledge Base")])
    readiness.manage_runtime()
    try:
        for _turn in range(8):  # the first recalls build the index, the catalogue and then the map in the background
            warm = _activate(root)
            working_set_runtime.join_builds(root)
            if context_views._OWNER_MAPS and not warm["map"]["stale"] and "index_stale" not in warm["generation"]:
                break
        assert not warm["map"]["stale"] and "index_stale" not in warm["generation"], warm["generation"]
        assert COLLECTION not in _listed_collections(warm)
        yield root, call
    finally:
        readiness.unmanage_runtime()


def test_a_write_reaches_the_next_recall_with_no_recall_in_between(served) -> None:
    """Only a recall used to ask for the rebuild a write needs, and that recall was answered from before the write.

    So a person who saved and came back later was told the save was not there.
    """
    root, call = served

    _bake(call, "2026-03-02")
    working_set_runtime.join_builds(root)  # whatever the write scheduled has run; no recall asked for anything

    after = _activate(root)
    assert COLLECTION in _listed_collections(after)
    assert not after["map"]["stale"] and "index_stale" not in after["generation"], after["generation"]


def test_a_burst_of_writes_runs_one_index_build_per_window(served, monkeypatch: pytest.MonkeyPatch) -> None:
    root, call = served
    window = 4 * WINDOW  # wider than the burst, so every write after the first finds the build still pending
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, str(window))
    starts: list[float] = []
    build = working_set_runtime._warm_index

    def counted(*args) -> None:
        starts.append(time.monotonic())
        build(*args)

    monkeypatch.setattr(working_set_runtime, "_warm_index", counted)
    writes = 5
    for day in range(1, writes + 1):
        _bake(call, f"2026-03-{day:02d}")
    working_set_runtime.join_builds(root)

    assert 1 <= len(starts) < writes, starts
    gaps = [later - earlier for earlier, later in pairwise(starts)]
    assert not gaps or min(gaps) >= 0.9 * window, gaps


def test_a_build_that_moves_only_the_freshness_key_rebuilds_no_owner_map(served, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pass after each index build rebuilt every family's owner map, though the build changed nothing a map lists.

    In a store vault every commit moves the freshness key, so a run of record saves kept the vault's one build
    slot busy with map rebuilds while recalls queued behind it.
    """
    root, _call = served
    before = _built_from(root)
    builds: list[str] = []
    owner_map = context_views._owner_map

    def counted(*args, **kwargs):
        builds.append(kwargs["freshness_key"])
        return owner_map(*args, **kwargs)

    monkeypatch.setattr(context_views, "_owner_map", counted)
    page = next(path for path in walk_vault_md(root) if path.is_relative_to(root / "Knowledge Base"))
    later = page.stat().st_mtime_ns + 5_000_000_000
    os.utime(page, ns=(later, later))  # the key moves; no row a map lists does
    pages = [(str(path), freshness.stat_signature(path)) for path in walk_vault_md(root)]
    freshness.seed(root, "kb", [entry for entry in pages if Path(entry[0]).is_relative_to(root / "Knowledge Base")])
    working_set_runtime.schedule_after_write(root)
    working_set_runtime.join_builds(root)

    after = _built_from(root)
    assert after[0] != before[0], "the index build did not record the moved key"
    assert after[1:] == before[1:], "the build changed what the map reads"
    assert builds == []


@pytest.mark.parametrize("door", ["note", "source", "evidence", "episode", "library"])
def test_the_build_after_a_save_records_the_key_of_that_save(served, monkeypatch: pytest.MonkeyPatch, door: str) -> None:
    """Defect: the save asked for the build before the registry of live files held the save.

    A build that started at once recorded the key from before the save, so the next recall found the index stale
    again and answered without the page. The stand-in reads the key as a build that starts at once does.
    """
    root, call = served
    recorded: list[str] = []
    monkeypatch.setattr(
        working_set_runtime, "_schedule_build",
        lambda vault_root, **_kwargs: recorded.append(working_set_runtime._live_stamp(Path(vault_root))),
    )
    before = working_set_runtime._live_stamp(root)
    text = "The harbour ferry leaves at noon."
    if door == "library":
        add.add(root, schema.load_source_schema(root), source_type="session", title="Ferry talk", content=text)
    elif door == "source":
        call("save_source", {"title": "Ferry talk", "source_kind": "session", "content": text})
    elif door == "evidence":
        call("save_evidence", {"scope": "harbour", "category": "timetables", "name": "ferry.md", "text": text})
    elif door == "episode":
        call("save_episode", {"summary": text, "subject": "harbour ferry", "decided": ["Take the noon ferry."]})
    else:
        call("create_note", {
            "title": "Ferry times", "unlinked_reason": "no related page yet",
            "content": f"# Ferry times\n\n## Observations\n\n- [finding] {text} #harbour\n"})

    after = working_set_runtime._live_stamp(root)
    assert after != before
    assert recorded and recorded[-1] == after


def test_a_map_refresh_that_finds_the_index_behind_is_published_after_the_index_build(
    served, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refresh that found the index behind skipped, and the pass after the index build only rebuilt held maps.

    So a family with no map yet got none until its next request, which then had nothing to serve.
    """
    root, call = served
    with context_views._OWNER_MAPS_LOCK:
        family, asker = next((f, a) for f, a in context_views._ASKERS.items() if f[0] == root.absolute())
        context_views._OWNER_MAPS.clear()  # a family with no map held, as a new caller has
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, str(6 * WINDOW))  # the write's index build waits
    _bake(call, "2026-03-02")
    with principal.request_scope(asker.who):
        key = working_set_runtime._live_stamp(root)
        context_views._schedule_refresh(root, asker.caller, asker.purpose, key, asker.map_chars, family, cold=True)
    working_set_runtime.join_builds(root)

    with context_views._OWNER_MAPS_LOCK:
        held = context_views._OWNER_MAPS.get(family)
    assert held is not None
    assert held[1].freshness_key == key


def test_a_map_pass_a_request_cancels_publishes_the_map_on_the_next_pass(
    served, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pass took the families it owed off the queue first, so a request that cancelled it lost their rebuild."""
    root, _call = served
    with context_views._OWNER_MAPS_LOCK:
        family, asker = next((f, a) for f, a in context_views._ASKERS.items() if f[0] == root.absolute())
        context_views._OWNER_MAPS.clear()
    refresh = context_views._refresh_logged
    calls = []

    def cancel_once(*args) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise foreground_priority.BulkCancelled()  # a request arrived: the pass yields its slot
        refresh(*args)

    monkeypatch.setattr(context_views, "_refresh_logged", cancel_once)
    with principal.request_scope(asker.who):
        key = working_set_runtime._live_stamp(root)
        context_views._schedule_refresh(root, asker.caller, asker.purpose, key, asker.map_chars, family, cold=True)
    working_set_runtime.join_builds(root)
    assert calls and family not in context_views._OWNER_MAPS

    context_views.follow_index_build(root)
    working_set_runtime.join_builds(root)
    assert family in context_views._OWNER_MAPS


def _built_from(root: Path) -> tuple:
    """The index's freshness key and generation, and the catalogue's token."""
    index = working_set_index.WorkingSetIndex(root)
    catalogue = context_catalogue.ContextCatalogue(root)
    try:
        return index.freshness_stamp(), index.token()[1], catalogue.token()
    finally:
        index.close()
        catalogue.close()


def test_each_background_build_logs_its_wait_its_run_and_its_end(
    tmp_path: Path, builds, caplog: pytest.LogCaptureFixture,
) -> None:
    builds(WINDOW, tmp_path)
    caplog.set_level(logging.INFO, logger=working_set_runtime.log.name)

    def fails() -> None:
        raise RuntimeError("the build failed")

    for job in (lambda: time.sleep(0.2), fails):  # the second waits out the first one's window
        working_set_runtime._schedule_build(tmp_path, job=job, label="probe")
        working_set_runtime.join_builds(tmp_path)

    lines = [record for record in caplog.records if record.msg.startswith("background build of the")]
    assert [(line.args[0], line.args[3]) for line in lines] == [("probe", "done"), ("probe", "failed")]
    assert lines[0].args[2] >= 0.2 > lines[0].args[1]
    assert lines[1].args[1] >= 0.8 * WINDOW
    assert str(tmp_path) not in "".join(line.getMessage() for line in lines)


class _FirstIndexBuild:
    """The next index build, held `before` it reads the vault or once its rows are written, until `let_end`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, before: bool = True, fails: bool = False) -> None:
        self.stamps: list[str] = []
        self.running, self.let_end = threading.Event(), threading.Event()
        warm = working_set_runtime._warm_index

        def held(root: Path, stamp: str, stop) -> None:
            first = not self.stamps
            self.stamps.append(stamp)
            if not (first and before):
                warm(root, stamp, stop)
            if first:
                self.running.set()
                assert self.let_end.wait(30)
                if fails:
                    raise OSError("the first build fails")
                if before:
                    warm(root, stamp, stop)

        monkeypatch.setattr(working_set_runtime, "_warm_index", held)


def _save_unasked(call, day: str) -> None:
    """A save that asks for no build: the test asks for one itself, once."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(readiness, "runtime_managed", lambda: False)
        _bake(call, day)


def _ask_restricted(root: Path) -> bool:
    """A request of a reader who is refused while the index lags; whether it found the index stale."""
    _state, index, stale = working_set_runtime.ensure_index(
        root, freshness_stamp=working_set_runtime._live_stamp(root), visible=lambda _path: True, abstains_on_lag=True)
    index.close()
    return bool(stale)


@pytest.mark.parametrize("ends", ["during the build", "after the build"])
def test_a_request_for_the_key_that_the_running_index_build_records_starts_no_second_build(
    served, monkeypatch: pytest.MonkeyPatch, ends: str,
) -> None:
    """Defect: a request that found the index behind while its build ran had it built twice for the same key."""
    root, call = served
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0")
    build = _FirstIndexBuild(monkeypatch)
    _save_unasked(call, "2026-03-02")
    working_set_runtime.schedule_after_write(root)
    assert build.running.wait(30)
    with working_set_runtime.defer_index_refreshes():
        assert _ask_restricted(root)
        if ends == "after the build":
            build.let_end.set()
            working_set_runtime.join_builds(root)
    build.let_end.set()
    working_set_runtime.join_builds(root)

    assert build.stamps == [working_set_runtime._live_stamp(root)]
    assert not _ask_restricted(root)


@pytest.mark.parametrize("key", ["key", "older-key"])
def test_a_request_that_a_running_index_build_covers_does_not_hurry_the_build_that_another_save_asked_for(
    tmp_path: Path, builds, monkeypatch: pytest.MonkeyPatch, key: str,
) -> None:
    """The save's own build waits out its gap. The request waits for the catalogue, which that build would keep out."""
    builds(60, tmp_path)
    working_set_runtime.bind_shutdown(tmp_path, foreground_priority.StopEvent())  # the build left waiting ends with it
    monkeypatch.setattr(working_set_runtime, "_live_stamp", lambda _root: "key")
    runs: list[str] = []
    folded, before = threading.Event(), time.monotonic()

    def index_build(root: Path, _stamp: str, _stop) -> None:
        runs.append("index")
        if len(runs) == 1:
            working_set_runtime._schedule_build(root, live=True)
            # A request with an older key asked before this build started, and it ends now.
            working_set_runtime._schedule_build(
                root, freshness_stamp=key, cold=True, triggered_at=before if key == "older-key" else None)
            working_set_runtime._schedule_build(
                root, job=lambda: (runs.append("catalogue"), folded.set()), label="context catalogue", cold=True)

    monkeypatch.setattr(working_set_runtime, "_warm_index", index_build)
    working_set_runtime._schedule_build(tmp_path, freshness_stamp="key", cold=True)
    assert folded.wait(30)
    assert runs == ["index", "catalogue"]


def test_a_request_for_a_newer_key_than_the_running_index_build_records_starts_the_next_one(
    served, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, call = served
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0")
    build = _FirstIndexBuild(monkeypatch)
    _save_unasked(call, "2026-03-02")
    working_set_runtime.schedule_after_write(root)
    assert build.running.wait(30)
    _save_unasked(call, "2026-03-03")
    assert _ask_restricted(root)
    build.let_end.set()
    working_set_runtime.join_builds(root)

    assert len(build.stamps) == 2 and build.stamps[1] == working_set_runtime._live_stamp(root) != build.stamps[0]
    assert not _ask_restricted(root)


def test_a_request_during_an_index_build_that_fails_still_gets_its_build(served, monkeypatch: pytest.MonkeyPatch) -> None:
    root, call = served
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0")
    build = _FirstIndexBuild(monkeypatch, fails=True)
    _save_unasked(call, "2026-03-02")
    working_set_runtime.schedule_after_write(root)
    assert build.running.wait(30)
    assert _ask_restricted(root)
    build.let_end.set()
    working_set_runtime.join_builds(root)

    assert len(build.stamps) == 2
    assert not _ask_restricted(root)


def test_a_request_that_finds_the_project_registry_changed_during_an_index_build_gets_the_next_one(
    served, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The registry is no page, so its edit moves no key: a build for the same key can have read the old one."""
    root, call = served
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0")
    build = _FirstIndexBuild(monkeypatch, before=False)
    _save_unasked(call, "2026-03-02")
    working_set_runtime.schedule_after_write(root)
    assert build.running.wait(30)
    registry = root / "Knowledge Base" / "_Schema" / "project-keys.yaml"
    registry.write_text(registry.read_text(encoding="utf-8") + "\n  harbour-map:\n    folder: Harbour Map\n", encoding="utf-8")
    assert _ask_restricted(root)
    build.let_end.set()
    working_set_runtime.join_builds(root)

    assert len(build.stamps) == 2 and build.stamps[0] == build.stamps[1]
    assert not _ask_restricted(root)


def _an_owner(root: Path) -> tuple:
    """The family and the last request of an owner whose map this vault holds."""
    with context_views._OWNER_MAPS_LOCK:
        return next((family, asker) for family, asker in context_views._ASKERS.items() if family[0] == root.absolute())


def _index_stamps(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The key of each index build that runs from now on."""
    stamps: list[str] = []
    warm = working_set_runtime._warm_index
    monkeypatch.setattr(
        working_set_runtime, "_warm_index", lambda root, stamp, stop: (stamps.append(stamp), warm(root, stamp, stop))[1])
    return stamps


def _index_key(root: Path) -> str:
    return _built_from(root)[0]


def test_a_map_that_its_owner_asked_for_before_a_save_is_built_from_the_index_of_that_save(
    served, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the pass had the index built back to the key of the request, so the index was behind the vault again.

    A restricted caller was then refused once more, though nothing was saved in between.
    """
    root, call = served
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "60")  # the map waits for no further build
    working_set_runtime.bind_shutdown(root, foreground_priority.StopEvent())
    family, asker = _an_owner(root)
    older = working_set_runtime._live_stamp(root)
    _save_unasked(call, "2026-03-02")
    newer = working_set_runtime._live_stamp(root)
    working_set_index.WorkingSetIndex(root).update(freshness_stamp=newer)
    stamps, passed = _index_stamps(monkeypatch), threading.Event()
    owner_map_pass = context_views._owner_map_pass
    monkeypatch.setattr(context_views, "_owner_map_pass", lambda root: (owner_map_pass(root), passed.set()))
    with principal.request_scope(asker.who):
        context_views._schedule_refresh(root, asker.caller, asker.purpose, older, asker.map_chars, family, cold=True)
    assert passed.wait(30)

    assert context_views._OWNER_MAPS[family][1].freshness_key == newer != older
    assert stamps == [] and _index_key(root) == newer
    assert not _ask_restricted(root)


@pytest.mark.parametrize("behind", [False, True], ids=["index at the vault's key", "index behind the vault"])
def test_a_request_with_an_older_key_never_takes_the_index_back(served, monkeypatch: pytest.MonkeyPatch, behind: bool) -> None:
    """A request can end after a save that was indexed meanwhile, and it brings the key from before that save."""
    root, call = served
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0")
    older = working_set_runtime._live_stamp(root)
    _save_unasked(call, "2026-03-02")
    working_set_index.WorkingSetIndex(root).update(freshness_stamp=working_set_runtime._live_stamp(root))
    if behind:
        _save_unasked(call, "2026-03-03")
    live = working_set_runtime._live_stamp(root)
    stamps, ends = _index_stamps(monkeypatch), dict(working_set_runtime._JOB_ENDS[root.absolute()])
    family, asker = _an_owner(root)
    context_views._owe(family, asker, "")  # a pass that found the index behind left this map to the pass after its build
    working_set_runtime._schedule_build(root, freshness_stamp=older)
    working_set_runtime.join_builds(root)

    assert _index_key(root) == live != older
    assert stamps == ([live] if behind else [])
    assert context_views._OWNER_MAPS[family][1].freshness_key == live
    # The next save's build waits out its gap from the last build that ran, not from a request that needed none.
    label = working_set_runtime._INDEX_LABEL
    assert (working_set_runtime._JOB_ENDS[root.absolute()][label] == ends[label]) is not behind


def test_a_request_with_an_older_key_never_takes_the_catalogue_back(served, monkeypatch: pytest.MonkeyPatch) -> None:
    root, call = served
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0")
    older = working_set_runtime._live_stamp(root)
    _save_unasked(call, "2026-03-02")
    working_set_runtime.schedule_after_write(root)
    working_set_runtime.join_builds(root)
    context_catalogue._schedule(root, older, "asked before the save")
    working_set_runtime.join_builds(root)

    assert context_catalogue.ContextCatalogue(root).freshness_stamp() == working_set_runtime._live_stamp(root) != older


@pytest.mark.parametrize("ends", ["during the build", "after the build"])
def test_a_request_from_before_an_index_build_that_fails_still_gets_its_build(
    served, monkeypatch: pytest.MonkeyPatch, ends: str,
) -> None:
    """Defect: the slot dropped it, as if the build that started after it had landed."""
    root, call = served
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0")
    build = _FirstIndexBuild(monkeypatch, fails=True)
    _save_unasked(call, "2026-03-02")
    with working_set_runtime.defer_index_refreshes():
        assert _ask_restricted(root)
        contextvars.Context().run(working_set_runtime.schedule_after_write, root)  # another request's, which ends first
        assert build.running.wait(30)
        if ends == "after the build":
            build.let_end.set()
            working_set_runtime.join_builds(root)
    build.let_end.set()
    working_set_runtime.join_builds(root)

    assert len(build.stamps) == 2
    assert not _ask_restricted(root)


@pytest.mark.parametrize("began", ["before the build", "during the build"])
@pytest.mark.parametrize(("beyond_the_key", "runs"), [(False, 1), (True, 2)])
def test_a_running_index_build_covers_a_request_only_for_the_key_that_it_records(
    tmp_path: Path, builds, monkeypatch: pytest.MonkeyPatch, beyond_the_key: bool, runs: int, began: str,
) -> None:
    """A project registry that changed moves no key, so the running build can have read the older one.

    A request keeps the time of its first key, so nothing says that it saw the change before the build began.
    """
    builds(0, tmp_path)
    before = time.monotonic() if began == "before the build" else None
    stamps: list[str] = []

    def index_build(root: Path, stamp: str, _stop) -> None:
        stamps.append(stamp)
        if len(stamps) == 1:
            working_set_runtime._schedule_build(
                root, freshness_stamp=stamp, live=beyond_the_key, triggered_at=before)

    monkeypatch.setattr(working_set_runtime, "_warm_index", index_build)
    working_set_runtime._schedule_build(tmp_path, freshness_stamp="key")
    working_set_runtime.join_builds(tmp_path)
    assert stamps == ["key"] * runs


@pytest.mark.parametrize("fails", [True, False], ids=["the build fails", "the index cannot be written"])
def test_a_request_that_an_index_build_covered_gets_its_own_at_once_when_that_one_does_not_land(
    tmp_path: Path, builds, monkeypatch: pytest.MonkeyPatch, fails: bool,
) -> None:
    builds(60, tmp_path)  # a request that lost its hurry would wait this out
    working_set_runtime.bind_shutdown(tmp_path, foreground_priority.StopEvent())
    stamps: list[str] = []
    again = threading.Event()

    def update(_index, *, freshness_stamp: str, load_encoder: bool) -> dict:
        stamps.append(freshness_stamp)
        if len(stamps) > 1:
            again.set()
            return {}
        working_set_runtime._schedule_build(tmp_path, freshness_stamp=freshness_stamp, cold=True)
        if fails:
            raise OSError("the first build fails")
        return {"unavailable": True}

    monkeypatch.setattr(working_set_index.WorkingSetIndex, "update", update)
    working_set_runtime._schedule_build(tmp_path, freshness_stamp="key")
    assert again.wait(30)
    assert stamps == ["key", "key"]


@pytest.mark.parametrize("gone", ["the index", "its rows"])
def test_a_request_for_the_key_of_an_index_build_that_landed_gets_another_when_its_rows_are_gone(
    vault: Path, builds, monkeypatch: pytest.MonkeyPatch, gone: str,
) -> None:
    builds(0, vault)
    stamps = _index_stamps(monkeypatch)
    working_set_runtime._schedule_build(vault, freshness_stamp="key", cold=True)
    working_set_runtime.join_builds(vault)
    index = working_set_index.WorkingSetIndex(vault)
    assert index.anchors() and index.freshness_stamp() == "key"
    if gone == "the index":
        index.reset()
    else:
        monkeypatch.setattr(working_set_index.WorkingSetIndex, "anchors", lambda _index: ())
    working_set_runtime._schedule_build(vault, freshness_stamp="key", cold=True)
    working_set_runtime.join_builds(vault)
    assert stamps == ["key", "key"]


def test_a_build_that_reads_no_key_lets_no_request_from_before_the_last_one_take_the_index_back(vault: Path, builds) -> None:
    """A vault whose key cannot be read without a walk: a save's build then keeps the key that the index has."""
    builds(0, vault)
    with working_set_runtime.defer_index_refreshes():
        working_set_runtime._schedule_build(vault, freshness_stamp="older-key")
        for trigger in ({"freshness_stamp": "newer-key"}, {"live": True}):
            contextvars.Context().run(working_set_runtime._schedule_build, vault, **trigger)
            working_set_runtime.join_builds(vault)
    working_set_runtime.join_builds(vault)

    assert working_set_index.WorkingSetIndex(vault).freshness_stamp() == "newer-key"


def test_an_index_with_no_vectors_of_the_resident_encoder_is_built_at_the_key_that_it_already_records(
    served, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, _call = served
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0")
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "activation_fingerprint", lambda: "another-encoder")
    stamps: list[str] = []
    monkeypatch.setattr(working_set_runtime, "_warm_index", lambda _root, stamp, _stop: stamps.append(stamp))
    key = working_set_runtime._live_stamp(root)
    assert _index_key(root) == key
    working_set_runtime.ensure_index(root, freshness_stamp=key)
    working_set_runtime.join_builds(root)

    assert stamps == [key]
