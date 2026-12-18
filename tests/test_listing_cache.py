"""The listing cache fills and compares in each server process, and turns itself off where folder times lie
(OpenSpec drop-store-mode-tree-walks, tasks 1.5, 3.1 to 3.4, in the release where no read takes the cache).

A test drives the cache as a server process does: `listing_cache.serve` starts its guard, a store sweep fills
and compares it, a store-mode corpus read may start a comparing read in a child process, and
`listing_cache.settle` waits for the child and the guard's background thread. A filesystem whose folder times
never move, or that reports another device, is modelled by the results that `os.stat` and `os.lstat` return,
which are the calls that the walks and the probe key folders by.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import corpus_walk_fixture as fixture
import pytest
from corpus_walk_fixture import KB
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import record_store_reads
from test_vault_store_importer import StoreThread
from test_vault_store_migration import migrate_apply, vault  # noqa: F401

from evermatter import __main__ as cli
from evermatter import (
    file_watcher,
    find_corpus,
    kbdir,
    listing_cache,
    mode,
    state_paths,
)
from evermatter import layout as layout_module
from evermatter.governance import artifact_census
from evermatter.kbdir import managed_root
from evermatter.vault_store import importer, ownership, projector
from evermatter.vault_store import mode as store_mode
from evermatter.vault_store import read as store_read

pytestmark = pytest.mark.timeout(600)

#: A racy window that a test outwaits in a moment, so that no folder is racy by accident of the test's speed.
RACY_NS = 50_000_000
#: A folder time from long ago, as a filesystem whose folder times never move reports it.
LONG_AGO_NS = 1_000_000_000 * 10**9
NOTES = f"{KB}/Notes"


@pytest.fixture(autouse=True)
def short_racy_window(monkeypatch):
    monkeypatch.setattr(listing_cache, "_CENSUS_RACY_NS", RACY_NS)


def outwait_racy_window():
    time.sleep(3 * RACY_NS / 1e9)


@pytest.fixture
def stored(vault):  # noqa: F811
    """The migration suite's vault in store mode."""
    assert migrate_apply(vault) == 0
    return vault


@pytest.fixture
def store_thread(stored, monkeypatch):
    """The store's writer thread, which takes the cache's record writes as the service's store thread does."""
    thread = StoreThread(stored)
    monkeypatch.setattr(projector, "store_thread_runner", lambda _root, **_options: thread.run)
    yield thread
    listing_cache.settle()
    thread.close()


class _Reported:
    """A stat result with some fields replaced, as the filesystem under test reports them."""

    def __init__(self, real, **fields):
        self._real, self._fields = real, fields

    def __getattr__(self, name):
        fields = self.__dict__["_fields"]
        return fields[name] if name in fields else getattr(self.__dict__["_real"], name)


def report_stats(patch, reported):
    """Make `os.stat` and `os.lstat` answer `reported(path, real result)` for every path."""
    for name in ("stat", "lstat"):
        real = getattr(os, name)

        def call(path, *arguments, _real=real, **keywords):
            found = _real(path, *arguments, **keywords)
            return reported(path if isinstance(path, int) else os.fsdecode(os.fspath(path)), found)

        patch.setattr(os, name, call)


def never_moving_folder_times(patch):
    """A filesystem on which no folder's times move: each folder reports the same old times."""
    report_stats(patch, lambda _path, real: _Reported(
        real, st_mtime_ns=LONG_AGO_NS, st_ctime_ns=LONG_AGO_NS,
    ) if stat.S_ISDIR(real.st_mode) else real)


def freeze(patch, *folders: Path):
    """Keep each folder's times where they are now, whatever happens in it."""
    held = {os.fspath(folder): os.lstat(folder) for folder in folders}
    report_stats(patch, lambda path, real: real if path not in held else _Reported(
        real, st_mtime_ns=held[path].st_mtime_ns, st_ctime_ns=held[path].st_ctime_ns,
    ))


def on_another_device(patch, *paths: Path):
    """Report each path on another device than the one it lies on."""
    moved = {os.fspath(path) for path in paths}
    report_stats(patch, lambda path, real: _Reported(real, st_dev=real.st_dev + 1) if path in moved else real)


def serve(root: Path) -> dict:
    """Start the cache's guard for `root` as a server process does, and wait for its probe."""
    listing_cache.serve(root)
    assert listing_cache.settle()
    return cache_status(root)


def cache_status(root: Path) -> dict:
    """The listing cache line of the store status that this process reports."""
    return store_mode.status(root)["listing_cache"]


def corpus_read(root: Path, below: str = "") -> list[str]:
    """The paths of one store-mode corpus read of the "kb" scope, walking the disk from `below` the managed root."""
    anchor = managed_root(root) / below if below else managed_root(root)
    listed = find_corpus.corpus_paths(root, "kb", lambda **walk: find_corpus.walk_md(anchor, **walk))
    paths = sorted(Path(path).relative_to(root).as_posix() for path in listed)
    assert listing_cache.settle()
    return paths


def sweep(root: Path, thread: StoreThread) -> importer.ImportReport:
    """One store sweep as the service's watcher runs it, with the cache's comparison of each owned folder."""
    reports = []
    sweeping = importer.Importer(root, run=thread.run)
    real = sweeping.sweep
    sweeping.sweep = lambda **options: reports.append(real(**options)) or reports[-1]
    assert file_watcher.FileWatcher(root, importer=sweeping)._sweep_store(seed=False) is True  # noqa: SLF001
    assert listing_cache.settle()
    return reports[0]


def no_probe_target(patch, root: Path) -> None:
    """Put the vault's state folder on another volume than the vault, where the probe may not run."""
    on_another_device(patch, state_paths.vault_state_dir(root))


# --------------------------------------------------------------------------- the probe and the full kind


def listings_twice(root: Path, monkeypatch) -> tuple[dict, int]:
    """`vault_listing`'s answer, and how many folders its second call in a row listed again."""
    outwait_racy_window()
    first = artifact_census.vault_listing(root, KB).listings
    listed = []
    real = listing_cache._list_directory
    monkeypatch.setattr(listing_cache, "_list_directory", lambda path, racy_after: (
        listed.append(path), real(path, racy_after))[1])
    assert artifact_census.vault_listing(root, KB).listings == first
    return dict(first), len(listed)


def test_a_probe_where_folder_times_never_move_turns_the_cache_off_and_off_lists_every_folder(
    stored, monkeypatch
):
    """A cache that trusted such a filesystem would keep a folder's old names; `off` must also stop the census
    and `vault_listing` reusing theirs, and fill nothing."""
    with monkeypatch.context() as patch:
        never_moving_folder_times(patch)
        shown = serve(stored)
    assert (shown["state"], shown["reason"], shown["probe"]["outcome"]) == ("off", "probe failed", "failed")

    assert listing_cache.sweep_comparison(stored) is None
    corpus_read(stored)
    assert cache_status(stored)["folders_held"] == "unknown"

    first, listed = listings_twice(stored, monkeypatch)
    assert listed == len(first)


def test_the_full_kind_reuses_its_listings_while_the_cache_is_unproven(stored, monkeypatch):
    """The off switch must not cost the census and `vault_listing` their reuse in the other states."""
    with monkeypatch.context() as patch:
        no_probe_target(patch, stored)
        assert serve(stored)["state"] == "unproven"
    first, listed = listings_twice(stored, monkeypatch)
    assert first and listed == 0


def test_a_vault_whose_state_folder_lies_on_another_volume_stays_unproven_after_whole_comparisons(
    stored, store_thread, monkeypatch
):
    """No probe target means no proof that folder times move; comparisons that see changes with moved keys prove
    nothing either, so the cache never leaves `unproven`."""
    with monkeypatch.context() as patch:
        no_probe_target(patch, stored)
        shown = serve(stored)
    assert (shown["state"], shown["probe"]["outcome"]) == ("unproven", "no target")
    outwait_racy_window()
    sweep(stored, store_thread)
    fixture.write(stored / NOTES / "Tides" / "Gamma.md", "---\ntitle: Gamma\n---\n# Gamma\n\nThe tide clock.\n")
    outwait_racy_window()
    assert sweep(stored, store_thread).imported == [f"{NOTES}/Tides/Gamma.md"]
    shown = cache_status(stored)
    assert shown["state"] == "unproven"
    assert shown["last_whole_comparison"]["outcome"] == "no mismatch"
    assert shown["lease"] == "none"


def test_the_probe_runs_off_the_serving_thread_leaves_no_folder_and_a_cli_process_takes_no_cache(
    stored, monkeypatch, capsys
):
    state = os.fspath(state_paths.vault_state_dir(stored))
    probes = state_paths.vault_state_dir(stored) / "listing-probe"
    crashed = probes / "4194301"  # a process that ended mid-probe left its folder and its entry
    (crashed / "entry").parent.mkdir(parents=True)
    (crashed / "entry").touch()
    os.utime(crashed, (time.time() - 3600, time.time() - 3600))
    probing = []
    with monkeypatch.context() as patch:
        report_stats(patch, lambda path, real: (
            isinstance(path, str) and path.startswith(state + os.sep)
            and probing.append(threading.current_thread().name), real)[1])
        listing_cache.serve(stored)
        assert listing_cache.settle()
    assert probing
    assert threading.current_thread().name not in probing
    assert cache_status(stored)["state"] == "on"
    assert not probes.exists()

    listing_cache.clear()  # a CLI process: it never serves
    assert listing_cache.sweep_comparison(stored) is None
    capsys.readouterr()
    assert cli._store_mode_main(["status", "--vault", str(stored)]) == 0  # noqa: SLF001 - the CLI's own entry
    shown = json.loads(capsys.readouterr().out)["listing_cache"]
    assert shown["mismatch_record"] == "none"
    assert "take no listing cache" in shown["process"]
    assert "state" not in shown


# --------------------------------------------------------------------------- comparisons and the record


def find_a_mismatch(root: Path, thread: StoreThread, monkeypatch) -> None:
    """Let the probe pass, fill the cache by a sweep, then add a dot-named file to an owned folder whose times
    no longer move, and sweep again."""
    assert serve(root)["state"] == "on"
    outwait_racy_window()
    sweep(root, thread)
    with monkeypatch.context() as patch:
        freeze(patch, root / NOTES)
        fixture.write(root / NOTES / ".tide-log", "high water at noon\n")
        sweep(root, thread)


def test_a_sweep_that_finds_names_changed_under_an_unchanged_key_turns_the_cache_off_and_records_it(
    stored, store_thread, monkeypatch, capsys
):
    pages = corpus_read(stored)
    find_a_mismatch(stored, store_thread, monkeypatch)
    shown = cache_status(stored)
    assert (shown["state"], shown["reason"]) == ("off", "mismatch")
    assert shown["state_changed_at"] <= shown["as_of"]
    record = shown["mismatch_record"]
    assert (record["folder"], record["device"]) == (NOTES, os.stat(stored).st_dev)
    assert listing_cache.sweep_comparison(stored) is None
    assert corpus_read(stored) == pages

    listing_cache.clear()  # a CLI process shows the vault's record beside its own statement
    capsys.readouterr()
    assert cli._store_mode_main(["status", "--vault", str(stored)]) == 0  # noqa: SLF001
    shown = json.loads(capsys.readouterr().out)["listing_cache"]
    assert shown["mismatch_record"] == record
    assert "take no listing cache" in shown["process"]


def test_a_later_process_honours_the_record_until_a_probe_passes_on_the_vaults_new_device(
    stored, store_thread, monkeypatch
):
    """A remount or replug changes the device number on exactly the mounts that the record protects, so a new
    device alone never clears it; a passing probe there does."""
    find_a_mismatch(stored, store_thread, monkeypatch)
    record = cache_status(stored)["mismatch_record"]

    listing_cache.clear()  # the next server process
    shown = serve(stored)
    assert (shown["state"], shown["reason"], shown["probe"]["outcome"]) == ("off", "mismatch record", "passed")
    assert listing_cache.sweep_comparison(stored) is None  # so no whole comparison can turn it on

    with monkeypatch.context() as patch:
        on_another_device(patch, stored)  # the vault moved; its state folder did not
        listing_cache.clear()
        shown = serve(stored)
    assert (shown["state"], shown["probe"]["outcome"]) == ("off", "no target")
    assert shown["mismatch_record"] == record

    with monkeypatch.context() as patch:
        on_another_device(patch, stored, state_paths.vault_state_dir(stored))  # both on the new volume
        listing_cache.clear()
        shown = serve(stored)
    assert (shown["state"], shown["probe"]["outcome"], shown["mismatch_record"]) == ("on", "passed", "none")


def test_a_mismatch_that_a_sweep_finds_in_unproven_turns_the_cache_off_and_records_it_on_the_guard_thread(
    stored, store_thread, monkeypatch
):
    """No sweep thread writes the cache's state or its record: they go to the guard's background thread."""
    writers = []
    monkeypatch.setattr(projector, "store_thread_runner", lambda _root, **_options: lambda work: (
        writers.append(threading.current_thread().name), store_thread.run(work))[1])
    with monkeypatch.context() as patch:
        no_probe_target(patch, stored)
        assert serve(stored)["state"] == "unproven"
    outwait_racy_window()
    sweep(stored, store_thread)
    with monkeypatch.context() as patch:
        freeze(patch, stored / NOTES)
        fixture.write(stored / NOTES / ".tide-log", "high water at noon\n")
        sweep(stored, store_thread)
    shown = cache_status(stored)
    assert (shown["state"], shown["reason"]) == ("off", "mismatch")
    assert shown["mismatch_record"]["folder"] == NOTES
    assert writers and threading.current_thread().name not in writers


def test_a_mismatch_record_that_the_store_refuses_waits_on_the_guard_and_blocks_on_until_it_is_written(
    stored, store_thread, monkeypatch
):
    """A store busy with a writer refuses the record's write. A record dropped then would let the next probe turn
    the cache on, on a filesystem that already showed frozen folder times."""
    monkeypatch.setattr(listing_cache, "_RECORD_RETRY_FIRST_SECONDS", 0.02)
    monkeypatch.setattr(listing_cache, "_RECORD_RETRY_MAX_SECONDS", 0.2)
    busy = threading.Event()
    busy.set()

    def runner(_root, **_options):
        def run(work):
            if busy.is_set():
                raise projector.BoundaryBusy("a writer holds the vault boundary")
            store_thread.run(work)

        return run

    monkeypatch.setattr(projector, "store_thread_runner", runner)
    find_a_mismatch(stored, store_thread, monkeypatch)
    shown = cache_status(stored)
    assert (shown["state"], shown["reason"], shown["mismatch_record"]) == ("off", "mismatch", "none")
    assert shown["pending_mismatch_record"]["folder"] == NOTES

    shown = serve(stored)  # the probe runs again, passes, and still finds the record that waits
    assert (shown["state"], shown["reason"], shown["probe"]["outcome"]) == ("off", "mismatch", "passed")

    busy.clear()
    deadline = time.monotonic() + 60
    while cache_status(stored)["pending_mismatch_record"] != "none" and time.monotonic() < deadline:
        time.sleep(0.05)
    shown = cache_status(stored)
    assert shown["pending_mismatch_record"] == "none"
    assert (shown["mismatch_record"]["folder"], shown["state"]) == (NOTES, "off")


def test_a_sweep_settles_what_it_settled_while_it_compares(stored, store_thread):
    """The comparison only hears of the sweep's listings: what the sweep imports and reports stays as it was."""
    def stored_pages():
        with store_read.snapshot(stored) as view:
            return {meta.path for meta in view.pages()}

    assert serve(stored)["state"] == "on"
    plain = importer.Importer(stored, run=store_thread.run).sweep()
    compared = sweep(stored, store_thread)
    assert dataclasses.replace(compared, corpus_seconds=0.0) == dataclasses.replace(plain, corpus_seconds=0.0)
    assert cache_status(stored)["folders_held"] > 0

    gamma = f"{NOTES}/Gamma.md"
    fixture.write(stored / gamma, "---\ntitle: Gamma\n---\n# Gamma\n\nThe tide clock.\n")
    report = sweep(stored, store_thread)
    assert (report.imported, report.held, report.removed) == ([gamma], [], [])
    assert gamma in stored_pages()


# --------------------------------------------------------------------------- the lease and the comparing child


def test_a_corpus_read_neither_fills_nor_compares_and_only_a_whole_comparison_renews_the_lease(
    stored, store_thread, monkeypatch
):
    """No read takes the cache in this release, so a repeated find lists what it listed before, holds nothing, and
    a change that froze its folder's times is no mismatch to it. A sweep is a whole comparison."""
    assert serve(stored)["state"] == "on"
    outwait_racy_window()
    runs = []
    for _ in range(2):
        with record_store_reads(stored, monkeypatch, page_paths=set()) as events:
            pages = corpus_read(stored)
        runs.append((pages, sorted(events["listings"]), sorted(events["stats"])))
    assert runs[0] == runs[1]
    with monkeypatch.context() as patch:
        freeze(patch, stored / NOTES)
        fixture.write(stored / NOTES / ".tide-log", "high water at noon\n")
        corpus_read(stored)
    shown = cache_status(stored)
    assert (shown["state"], shown["folders_held"], shown["corpus_reads"]) == ("on", "unknown", 3)
    assert (shown["last_whole_comparison"], shown["lease"]) == ("unknown", "unknown")

    sweep(stored, store_thread)
    shown = cache_status(stored)
    assert shown["last_whole_comparison"]["outcome"] == "no mismatch"
    assert shown["lease"]["holds"] is True and shown["lease"]["until"] >= shown["as_of"]
    assert shown["state"] == "on"


def interval(monkeypatch, seconds: float) -> None:
    """Set the reconcile interval that the comparing child is due by."""
    policy = mode.watcher_policy()
    monkeypatch.setattr(mode, "watcher_policy", lambda: dataclasses.replace(policy, reconcile_interval_seconds=seconds))


def test_a_comparing_read_runs_in_a_child_once_an_interval_passed_after_a_corpus_read(stored, monkeypatch):
    """With no watcher, the lease follows the vault only through a child's comparing read, and only an `on`
    cache that a read used pays for one: none runs on an idle vault, in `unproven` or in `off`."""
    interval(monkeypatch, 0)
    reports = []
    real = listing_cache.compare_report
    monkeypatch.setattr(listing_cache, "compare_report", lambda guard, report: (
        reports.append(report), real(guard, report))[1])

    def children_after_a_read() -> int:
        corpus_read(stored, below="Notes")
        assert listing_cache.settle(timeout=180)
        return len(reports)

    with monkeypatch.context() as patch:
        no_probe_target(patch, stored)
        assert serve(stored)["state"] == "unproven"
    assert children_after_a_read() == 0

    listing_cache.clear()
    with monkeypatch.context() as patch:
        never_moving_folder_times(patch)
        assert serve(stored)["state"] == "off"
    assert children_after_a_read() == 0

    listing_cache.clear()
    assert serve(stored)["state"] == "on"
    assert listing_cache.settle() and not reports  # idle: no read, no child
    assert children_after_a_read() == 1
    assert reports[0]["whole"] is True
    shown = cache_status(stored)
    assert shown["last_whole_comparison"]["outcome"] == "no mismatch"
    assert shown["last_comparing_child"]["outcome"] == "no mismatch"


class _Clock:
    """The time module as the cache reads it, with its monotonic clock moved by `offset` seconds."""

    offset = 0.0

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self) -> float:
        return time.monotonic() + self.offset


def test_at_most_one_comparing_child_runs_per_interval_whatever_its_outcome_and_none_holds_the_guard_thread(
    stored, monkeypatch
):
    """Reads at once must start one child, and a child that failed must not start another on each read: every
    child is a whole walk of the owned folders in a new interpreter."""
    interval(monkeypatch, 3600)
    clock = _Clock()
    monkeypatch.setattr(listing_cache, "time", clock)
    clock.offset = -7200  # the cache turned on two intervals ago, and no comparison ran since
    assert serve(stored)["state"] == "on"
    clock.offset = 0.0
    started, release = [], threading.Event()
    real = listing_cache._child_comparison

    def held_child(guard):
        started.append(threading.current_thread().name)
        assert release.wait(60)
        real(guard)

    monkeypatch.setattr(listing_cache, "_child_comparison", held_child)
    monkeypatch.setattr(listing_cache, "_CHILD", "raise SystemExit(3)")  # a child that fails
    readers = [threading.Thread(target=listing_cache.corpus_read_ran, args=(stored,)) for _ in range(8)]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    guard_ran = threading.Event()
    listing_cache._background(guard_ran.set)
    assert guard_ran.wait(30)  # the guard thread is free while the child runs
    release.set()
    assert listing_cache.settle(timeout=180)
    assert started == ["evermatter-listing-child"]
    assert cache_status(stored)["last_comparing_child"]["outcome"] == "failed"

    for _ in range(5):
        listing_cache.corpus_read_ran(stored)
    assert listing_cache.settle()
    assert len(started) == 1
    clock.offset = 3600  # one interval after the failed child ended
    listing_cache.corpus_read_ran(stored)
    assert listing_cache.settle(timeout=180)
    assert len(started) == 2


# --------------------------------------------------------------------------- the serving rule's keys


def test_an_edit_of_the_unmanaged_entries_makes_every_corpus_entry_stale(stored, store_thread):
    assert serve(stored)["state"] == "on"
    outwait_racy_window()
    sweep(stored, store_thread)
    folders = [KB, NOTES]
    assert all(listing_cache.fresh(stored, rel, os.lstat(stored / rel)) is not None for rel in folders)
    bound = kbdir.bound()
    kbdir.bind(dataclasses.replace(bound, unmanaged=("Reference",)))
    try:
        assert all(listing_cache.fresh(stored, rel, os.lstat(stored / rel)) is None for rel in folders)
    finally:
        kbdir.bind(bound)


def test_a_folder_on_another_device_than_the_probed_one_is_never_fresh(stored, store_thread, monkeypatch):
    """The probe proved only its own device: a folder elsewhere that gains an entry without moving its times
    must not read as fresh, though its key still matches."""
    assert serve(stored)["state"] == "on"
    outwait_racy_window()
    with monkeypatch.context() as patch:
        on_another_device(patch, stored / NOTES)
        sweep(stored, store_thread)
        freeze(patch, stored / NOTES)
        fixture.write(stored / NOTES / ".tide-log", "high water at noon\n")
        assert listing_cache.fresh(stored, KB, os.lstat(stored / KB)) is not None
        assert listing_cache.fresh(stored, NOTES, os.lstat(stored / NOTES)) is None


# --------------------------------------------------------------------------- status


def test_status_reads_unknown_until_measured_and_each_process_reports_its_own(stored, store_thread, monkeypatch):
    monkeypatch.setenv(listing_cache.MAX_ENTRIES_SETTING, "3")
    released = threading.Event()
    root = os.fspath(stored)
    with monkeypatch.context() as patch:
        # The probe's first call waits, so this thread reads the status before any measurement.
        report_stats(patch, lambda path, real: (
            path == root and threading.current_thread() is not threading.main_thread() and released.wait(60), real)[1])
        listing_cache.serve(stored)
        shown = cache_status(stored)
        released.set()
        assert listing_cache.settle()
    assert shown["state"] == "unproven"
    for value in ("probe", "last_whole_comparison", "last_comparing_child", "lease", "folders_held", "entries_held",
                  "cap"):
        assert shown[value] == "unknown", value
    assert (shown["corpus_reads"], shown["pending_mismatch_record"]) == (0, "none")
    assert "not counted" in shown["hits"] and "not counted" in shown["misses"]

    corpus_read(stored)
    sweep(stored, store_thread)
    shown = cache_status(stored)
    assert shown["probe"]["outcome"] == "passed" and shown["probe"]["at"] <= shown["as_of"]
    assert shown["folders_held"] + shown["entries_held"] <= 3
    assert shown["cap"]["state"] == "cap reached" and shown["cap"]["reached_at"] <= shown["as_of"]
    assert shown["corpus_reads"] == 1

    # A second server process on the same vault: three reads, counted in its own memory.
    child = subprocess.run(
        [sys.executable, "-c", _OTHER_SERVER, root], capture_output=True, text=True, timeout=300, check=False,
    )
    assert child.returncode == 0, child.stderr
    theirs = json.loads(child.stdout.strip().splitlines()[-1])
    assert (theirs["corpus_reads"], theirs["folders_held"]) == (3, "unknown")
    assert cache_status(stored)["corpus_reads"] == 1


_OTHER_SERVER = """
import os, sys
from pathlib import Path
from evermatter import find_corpus, layout, listing_cache
from evermatter.kbdir import managed_root
root = Path(sys.argv[1])
layout.bind(root)
listing_cache.serve(root)
listing_cache.settle()
for _ in range(3):
    list(find_corpus.corpus_paths(root, "kb", lambda **walk: find_corpus.walk_md(managed_root(root), **walk)))
listing_cache.settle()
import json
print(json.dumps(listing_cache.status(root, None)))
"""


# --------------------------------------------------------------------------- no change reads as a mismatch, and the cap


@contextlib.contextmanager
def serving_without_a_store(root: Path, monkeypatch):
    """Serve the parity vault, which holds no store, as a server process with a probe target on its volume."""
    state_paths.vault_state_dir(root).mkdir(parents=True, exist_ok=True)
    with monkeypatch.context() as patch:
        patch.setattr(store_read, "snapshot", lambda _root: contextlib.nullcontext(fixture._NoStoredPages()))  # noqa: SLF001
        listing_cache.serve(root)
        assert listing_cache.settle()
        yield listing_cache.status(root, None)


def owned_walk(root: Path) -> dict:
    """The store sweep's owned walk with the cache's comparison of each owned folder, without its importer: the
    parity vault holds no store. The cache's status after it."""
    comparison = listing_cache.sweep_comparison(root)
    assert comparison is not None
    for _owned in ownership.iter_owned(root, include_relations=True, on_listing=comparison.compare):
        pass
    comparison.finish()
    assert listing_cache.settle()
    return listing_cache.status(root, None)


@pytest.fixture(params=fixture.LAYOUTS)
def parity_vault(request, tmp_path, monkeypatch):
    return request.param, fixture.build(tmp_path / "vault", request.param, monkeypatch)


def test_no_change_of_the_parity_vault_reads_as_a_mismatch_to_a_sweep(parity_vault, monkeypatch):
    """Every change below moves the key of the folder that it changes, or leaves the folder racy; a comparison
    that read one as a mismatch would turn off the cache on every vault."""
    layout, root = parity_vault
    notes = root / fixture.managed_rel(layout, "Notes")
    page = _page_text()

    def after(change: str) -> None:
        outwait_racy_window()
        shown = owned_walk(root)
        assert (shown["state"], shown["reason"]) == ("on", None), change
        assert shown["last_whole_comparison"]["outcome"] == "no mismatch", change

    # The process's layout binding, which a rebind below moves; put back after the test.
    monkeypatch.setattr(kbdir, "_BOUND", kbdir.bound())
    monkeypatch.setattr(layout_module, "_SERVED", layout_module._SERVED)  # noqa: SLF001
    monkeypatch.setattr(layout_module, "_AREAS", layout_module._AREAS)  # noqa: SLF001
    with serving_without_a_store(root, monkeypatch):
        after("cold")
        assert listing_cache.status(root, None)["folders_held"] > 0
        after("warm")
        os.link(root / fixture.managed_rel(layout, "Records/Item.md"), notes / "Deep" / "Item Link.md")
        after("a hard link made in another folder")
        fixture.write(notes / "Fresh" / "Fresh.md", page)
        after("a new subfolder")
        os.rename(notes / "Deep", notes / "Deep Gone")
        after("a renamed subfolder")
        fixture.write(notes / "Spare" / "Spare.md", page)
        os.rename(notes / "Spare", notes / "Deep")
        after("a folder replaced by another at the same path")
        shutil.rmtree(notes / "Deep Gone")
        after("a removed subfolder")
        conflict = notes / fixture.CONFLICT
        conflict.write_text(conflict.read_text(encoding="utf-8").swapcase(), encoding="utf-8")
        after("an edit that keeps a file's size")
        with monkeypatch.context() as patch:
            # A folder that changes twice within one tick of its times: the injected stat reports the same
            # recent times after both changes, so only the racy rule keeps the second change from a mismatch.
            patch.setattr(listing_cache, "_CENSUS_RACY_NS", 5 * 10**9)
            racy, tick = os.fspath(notes / "Fresh"), time.time_ns()
            report_stats(patch, lambda path, real: _Reported(real, st_mtime_ns=tick, st_ctime_ns=tick)
                         if path == racy else real)
            fixture.write(notes / "Fresh" / "First.md", page)
            after("a racy folder's first change")
            fixture.write(notes / "Fresh" / "Second.md", page)
            after("a racy folder's second change within the same tick")
        if layout == fixture.ROOT:
            fixture.write(root / "Top.md", page)
            after("a new top-level file")
            # The record is rewritten in place, so no listed folder's times move.
            (root / "_Schema" / "vault-layout.yaml").write_text(
                "layout: root\nunmanaged: [Scratch, Templates, Top.md]\n", encoding="utf-8")
            after("an edit of the unmanaged entries, before the process rebinds its layout")
            layout_module.bind(root)
            after("an edit of the unmanaged entries, after the process rebinds its layout")


def _page_text() -> str:
    return "---\ntitle: Fresh\ntype: note\n---\n# Fresh\n\nThe lamp room.\n"


def test_at_its_cap_the_cache_admits_no_new_folder_and_finds_no_mismatch(parity_vault, monkeypatch):
    _layout, root = parity_vault
    monkeypatch.setenv(listing_cache.MAX_ENTRIES_SETTING, "6")
    with serving_without_a_store(root, monkeypatch):
        outwait_racy_window()
        held = owned_walk(root)
        again = owned_walk(root)
    assert held["cap"]["state"] == "cap reached"
    assert 0 < held["folders_held"] and held["folders_held"] + held["entries_held"] <= 6
    assert (again["folders_held"], again["entries_held"]) == (held["folders_held"], held["entries_held"])
    assert (again["state"], again["last_whole_comparison"]["outcome"]) == ("on", "no mismatch")
