"""A lock counts only while its file is at its path, and idle lock files go without a second holder."""

from __future__ import annotations

import multiprocessing
import os
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import mutation_lock, mutation_lock_sweep, writer_lease
from evermatter.mutation_lock import VaultMutationCoordinator

_WAIT_SECONDS = 45.0
_DAY = 24 * 60 * 60.0

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows never removes a file that a process has open")


class _Occupied:
    """A marker that only one process can create, so two holders at once leave a record."""

    def __init__(self, folder: Path) -> None:
        self.marker = folder / "occupied"
        self.clashes = folder / "clashes"

    def visit(self, seconds: float) -> None:
        try:
            os.close(os.open(self.marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            with self.clashes.open("a", encoding="utf-8") as stream:
                stream.write(f"{os.getpid()}\n")
            time.sleep(seconds)
            return
        time.sleep(seconds)
        self.marker.unlink()

    def count(self) -> int:
        return len(self.clashes.read_text(encoding="utf-8").splitlines()) if self.clashes.exists() else 0


def _coordinator(folder: Path, name: str = "vault") -> VaultMutationCoordinator:
    return VaultMutationCoordinator(folder / "state", folder / name, timeout_seconds=_WAIT_SECONDS)


def _files(coordinator: VaultMutationCoordinator) -> tuple[Path, ...]:
    return (
        coordinator.metadata_path,
        mutation_lock._waiters_lock_path(coordinator.lock_path),
        coordinator.metadata_lock_path,
        coordinator.lock_path,
    )


def _age(coordinator: VaultMutationCoordinator, days: float) -> None:
    then = time.time() - days * _DAY
    for path in _files(coordinator):
        if path.exists():
            os.utime(path, (then, then))


def _contend(folder: str, waiting, checked: bool, rounds: int, seconds: float) -> None:
    """Hold the boundary again and again; ``waiting`` is released at the first refused try."""
    if not checked:
        mutation_lock._lock_file_in_place = lambda *_args, **_kwargs: True
    real_try = mutation_lock._try_os_lock
    told = False

    def observed(handle):
        nonlocal told
        taken = real_try(handle)
        if not taken and not told:
            told = True
            waiting.release()
        return taken

    mutation_lock._try_os_lock = observed
    occupied = _Occupied(Path(folder))
    coordinator = _coordinator(Path(folder))
    for _ in range(rounds):
        with coordinator.hold(operation="contend"):
            occupied.visit(seconds)


def _finish(processes: list) -> None:
    for process in processes:
        process.join(_WAIT_SECONDS)
        if process.is_alive():
            process.terminate()
            process.join()
    assert [process.exitcode for process in processes] == [0] * len(processes)


@posix_only
@pytest.mark.parametrize("checked", [True, False])
def test_waiters_on_a_removed_file_never_hold_beside_a_newcomer(tmp_path: Path, checked: bool) -> None:
    """Each contender waits on a handle of the removed files. The unchecked case shows that the check decides."""
    context = multiprocessing.get_context("spawn")
    coordinator = _coordinator(tmp_path)
    metadata = mutation_lock._open_lock_handle(coordinator.metadata_lock_path)
    lock = mutation_lock._open_lock_handle(coordinator.lock_path)
    assert mutation_lock._try_os_lock(metadata) and mutation_lock._try_os_lock(lock)
    waiting = context.Semaphore(0)
    contenders = [
        context.Process(target=_contend, args=(str(tmp_path), waiting, checked, 3, 0.2)) for _ in range(4)
    ]
    for contender in contenders:
        contender.start()
    for _ in contenders:
        assert waiting.acquire(timeout=_WAIT_SECONDS), "a contender never met the held lock"
    coordinator.metadata_lock_path.unlink()
    coordinator.lock_path.unlink()
    lock.close()
    metadata.close()
    _finish(contenders)

    clashes = _Occupied(tmp_path).count()
    assert clashes == 0 if checked else clashes > 0


def _replace_after(monkeypatch: pytest.MonkeyPatch, path: Path, times: int = 1) -> list[int]:
    """Remove the file at ``path`` just before a handle of it is locked, ``times`` times."""
    real_try = mutation_lock._try_os_lock
    removed: list[int] = []

    def removing(handle):
        if len(removed) < times and path.exists() and os.path.samestat(os.fstat(handle.fileno()), path.stat()):
            removed.append(1)
            path.unlink()
        return real_try(handle)

    monkeypatch.setattr(mutation_lock, "_try_os_lock", removing)
    return removed


@posix_only
@pytest.mark.parametrize("which", ["lock_path", "metadata_lock_path"])
def test_a_hold_without_time_to_wait_still_opens_the_new_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    coordinator = _coordinator(tmp_path)
    removed = _replace_after(monkeypatch, getattr(coordinator, which))
    with coordinator.hold(timeout_seconds=0.0):
        assert removed
        assert mutation_lock.lock_file_is_held(coordinator.lock_path)


@posix_only
def test_a_file_that_never_stays_ends_at_the_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mutation_lock, "_lock_file_in_place", lambda *_args, **_kwargs: False)
    coordinator = _coordinator(tmp_path)
    with pytest.raises(mutation_lock.OpError) as refused, coordinator.hold(timeout_seconds=0.1):
        pytest.fail("a lock on a file that left its path counted")
    assert refused.value.code == "MUTATION_BUSY"


@posix_only
def test_a_status_probe_of_a_removed_file_leaves_the_new_holder_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe locks a removed file while another holder has the new one: it is not free."""
    coordinator = _coordinator(tmp_path)
    real_open = mutation_lock._open_lock_handle
    entered, release = threading.Event(), threading.Event()

    def hold() -> None:
        with coordinator.hold(operation="new_holder"):
            entered.set()
            assert release.wait(_WAIT_SECONDS)

    holder = threading.Thread(target=hold)

    def replaced(path: Path):
        handle = real_open(path)
        if path == coordinator.lock_path and threading.current_thread() is not holder and not entered.is_set():
            path.unlink()
            holder.start()
            assert entered.wait(_WAIT_SECONDS)
        return handle

    monkeypatch.setattr(mutation_lock, "_open_lock_handle", replaced)
    try:
        # A state of its own, as in another process.
        seen = coordinator._probe(mutation_lock._LocalLockState())
        assert seen["state"] == "held"
        assert coordinator.metadata_path.exists()
    finally:
        release.set()
        holder.join(_WAIT_SECONDS)


@posix_only
def test_the_held_check_asks_the_file_at_the_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    coordinator = _coordinator(tmp_path)
    mutation_lock._open_lock_handle(coordinator.lock_path).close()
    real_try = mutation_lock._try_os_lock
    holders = []

    def replacing(handle):
        if not holders:
            coordinator.lock_path.unlink()
            holders.append(mutation_lock._open_lock_handle(coordinator.lock_path))
            assert real_try(holders[0])
        return real_try(handle)

    monkeypatch.setattr(mutation_lock, "_try_os_lock", replacing)
    assert mutation_lock.lock_file_is_held(coordinator.lock_path)
    holders[0].close()
    assert not mutation_lock.lock_file_is_held(coordinator.lock_path)


@posix_only
def test_a_waiter_signal_counts_only_on_the_file_at_its_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fcntl

    coordinator = _coordinator(tmp_path)
    sidecar = mutation_lock._waiters_lock_path(coordinator.lock_path)
    state = mutation_lock._LocalLockState(lock_path=coordinator.lock_path)
    real_flock = fcntl.flock
    removed: list[int] = []

    def removing(descriptor, operation):
        if not removed:
            removed.append(1)
            sidecar.unlink()
        return real_flock(descriptor, operation)

    monkeypatch.setattr(fcntl, "flock", removing)
    mutation_lock._raise_waiter_signal(state)
    assert state.signal_handle is None
    mutation_lock._raise_waiter_signal(state)
    assert state.signal_handle is not None
    assert mutation_lock._another_process_waits(coordinator.lock_path)

    # A probe that opened a file which left its path asks the one that a waiter holds now.
    mutation_lock._drop_waiter_signal(state)
    waiting = []

    def replaced(descriptor, operation):
        if not waiting:
            sidecar.unlink()
            waiting.append(mutation_lock._open_lock_handle(sidecar))
            real_flock(waiting[0].fileno(), fcntl.LOCK_SH)
        return real_flock(descriptor, operation)

    monkeypatch.setattr(fcntl, "flock", replaced)
    assert mutation_lock._another_process_waits(coordinator.lock_path)
    waiting[0].close()


@posix_only
@pytest.mark.parametrize("seconds, removals, enters", [(5.0, 1, True), (0.0, 1, True), (0.0, 99, False)])
def test_a_receipt_lock_counts_only_on_the_file_at_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seconds: float, removals: int, enters: bool
) -> None:
    """The receipt lock takes its file in the same folder with code of its own."""
    from evermatter.governance import receipts

    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "state"))
    vault = tmp_path / "vault"
    vault.mkdir()
    path = VaultMutationCoordinator(tmp_path / "state", f"receipt:{vault.resolve()}").lock_path
    real_try = mutation_lock._try_os_lock
    removed: list[int] = []

    def removing(handle):
        if len(removed) < removals:
            removed.append(1)
            path.unlink()
        return real_try(handle)

    monkeypatch.setattr(receipts, "_try_os_lock", removing)
    with (nullcontext() if enters else pytest.raises(receipts.RecoveryChanged, match="busy")):
        with receipts._receipt_lock(vault, hold_deadline=time.monotonic() + seconds):
            assert removed
            assert mutation_lock.lock_file_is_held(path)
    assert len(removed) == (removals if enters else 2)
    assert not mutation_lock.lock_file_is_held(path)


@posix_only
def test_a_hold_refreshes_an_old_modification_time_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    coordinator = _coordinator(tmp_path)
    with coordinator.hold():
        pass
    real_utime = os.utime
    refreshed: list[object] = []

    def counting(target, *args, **kwargs):
        refreshed.append(target)
        return real_utime(target, *args, **kwargs)

    _age(coordinator, 0.5)
    monkeypatch.setattr(os, "utime", counting)
    with coordinator.hold():
        pass
    assert refreshed == []
    then = time.time() - 2 * _DAY
    real_utime(coordinator.lock_path, (then, then))
    for _ in range(3):
        with coordinator.hold():
            pass
    assert len(refreshed) == 1
    assert time.time() - coordinator.lock_path.stat().st_mtime < _DAY


@posix_only
def test_an_uncontended_hold_asks_each_file_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    coordinator = _coordinator(tmp_path)
    with coordinator.hold():
        pass
    real_stat = os.stat
    asked: list[Path] = []

    def counting(path, *args, **kwargs):
        if path in (coordinator.lock_path, coordinator.metadata_lock_path):
            asked.append(path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counting)
    with coordinator.hold():
        pass
    assert sorted(asked) == sorted((coordinator.lock_path, coordinator.metadata_lock_path))


# --------------------------------------------------------------------------- #
# The sweep of idle files
# --------------------------------------------------------------------------- #


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One state root for the writer's locks and the review state, with no pause between batches."""
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setattr(mutation_lock_sweep, "BATCH_PAUSE_SECONDS", 0.0)
    (tmp_path / "served").mkdir()
    return tmp_path


def _used(folder: Path, name: str, *, days: float) -> VaultMutationCoordinator:
    """A lock of another vault with all four files, last changed ``days`` ago."""
    coordinator = VaultMutationCoordinator(folder / "state", f"cell-{name}")
    for path in _files(coordinator):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\0")
    _age(coordinator, days)
    return coordinator


def _present(coordinator: VaultMutationCoordinator) -> int:
    return sum(path.exists() for path in _files(coordinator))


def _sweep(folder: Path) -> mutation_lock_sweep.LockFolderSweep:
    return mutation_lock_sweep.LockFolderSweep(folder / "served")


def _clock(monkeypatch: pytest.MonkeyPatch, days: float) -> None:
    """Move the clock of the sweep, and only that one: the file system keeps its own."""
    monkeypatch.setattr(mutation_lock_sweep, "time", SimpleNamespace(time=lambda: time.time() + days * _DAY))


def _two_looks(folder: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """The names that go at the second look, a good day after the first, which removes none."""
    _clock(monkeypatch, 0)
    assert _sweep(folder).run_pass(threading.Event()) == 0
    _clock(monkeypatch, 1.01)
    return _sweep(folder).run_pass(threading.Event())


@posix_only
def test_an_idle_name_goes_with_all_its_files_and_a_fresh_one_stays(
    folder: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    idle, fresh = _used(folder, "idle", days=8), _used(folder, "fresh", days=5)
    partly = _used(folder, "partly", days=8)
    os.utime(partly.metadata_path)
    with caplog.at_level("INFO", logger=mutation_lock_sweep.log.name):
        assert _two_looks(folder, monkeypatch) == 1
        assert _sweep(folder).run_pass(threading.Event()) == 0
    assert (_present(idle), _present(fresh), _present(partly)) == (0, 4, 4)
    assert [record.getMessage() for record in caplog.records] == [
        "removed idle mutation locks names=1 entries_seen=12"
    ]


@posix_only
def test_the_first_look_empties_the_lock_file_and_puts_its_old_time_back(folder: Path) -> None:
    idle = _used(folder, "idle", days=8)
    before = {path: path.stat() for path in _files(idle)}
    assert _sweep(folder).run_pass(threading.Event()) == 0
    after = {path: path.stat() for path in _files(idle)}
    assert after[idle.lock_path].st_size == 0
    assert after[idle.lock_path].st_ino == before[idle.lock_path].st_ino
    assert {path: info.st_mtime_ns for path, info in after.items()} == {
        path: info.st_mtime_ns for path, info in before.items()
    }
    assert after[idle.lock_path].st_ctime >= before[idle.lock_path].st_ctime
    assert all(info.st_size == 1 for path, info in after.items() if path != idle.lock_path)


@posix_only
@pytest.mark.parametrize("kind", ["another-vault", "retired-domain"])
def test_an_untouched_name_goes_at_the_second_look_and_not_before(
    folder: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The second case is a domain of the served vault that only an older release knew."""
    identity = kind
    if kind == "retired-domain":
        vault = mutation_lock.canonical_mutation_identity(folder / "served")
        identity = writer_lease.reserved_identity_lock_identity(kind, vault)
    idle = VaultMutationCoordinator(folder / "state", identity)
    for path in _files(idle):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\0")
    # A long idleness before the mark buys nothing: the day counts from the mark.
    _age(idle, 400)
    for days in (0, 0, 0.5, 0.99):
        _clock(monkeypatch, days)
        assert _sweep(folder).run_pass(threading.Event()) == 0
        assert _present(idle) == 4
    _clock(monkeypatch, 1.01)
    assert _sweep(folder).run_pass(threading.Event()) == 1
    assert _present(idle) == 0


@posix_only
def test_an_open_after_the_first_answer_of_the_second_look_keeps_the_name(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process of an older release that opens the file there locks it without a look at its path."""
    idle = _used(folder, "idle", days=8)
    assert _sweep(folder).run_pass(threading.Event()) == 0
    _clock(monkeypatch, 1.01)
    real_due, answers = mutation_lock_sweep._due, []

    def opened_after_the_first(lock_path, others):
        answers.append(real_due(lock_path, others))
        if len(answers) == 1:
            mutation_lock._open_lock_handle(lock_path).close()
        return answers[-1]

    monkeypatch.setattr(mutation_lock_sweep, "_due", opened_after_the_first)
    assert not mutation_lock_sweep.look_at(idle.lock_path)
    assert answers == [mutation_lock_sweep._Due.REMOVE, None] and _present(idle) == 4


@posix_only
def test_a_mark_that_was_interrupted_leaves_a_name_that_is_found_again(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    idle = _used(folder, "idle", days=8)
    with monkeypatch.context() as broken:
        def interrupted(*_args: object, **_kwargs: object) -> None:
            raise OSError("the old time was not put back")

        broken.setattr(os, "utime", interrupted)
        assert _sweep(folder).run_pass(threading.Event()) == 0
    assert idle.lock_path.stat().st_size == 0
    _clock(monkeypatch, 1.01)
    assert _sweep(folder).run_pass(threading.Event()) == 0
    # Idle again after a week, the empty file is no mark yet: it is marked first.
    _clock(monkeypatch, 8)
    assert mutation_lock_sweep._due(idle.lock_path, _files(idle)[:-1]) is mutation_lock_sweep._Due.MARK
    assert _sweep(folder).run_pass(threading.Event()) == 0
    assert _present(idle) == 4
    _age(idle, 8)
    assert _two_looks(folder, monkeypatch) == 1


def _hold_as_the_last_release(folder: str, identity: str, opened, go, holding, release) -> None:
    """Hold as a release without the check of the file in place; ``go`` comes between its open and its lock."""
    mutation_lock._lock_file_in_place = lambda *_args, **_kwargs: True
    real_try = mutation_lock._try_os_lock
    coordinator = VaultMutationCoordinator(Path(folder) / "state", identity, timeout_seconds=_WAIT_SECONDS)

    def staged(handle):
        if handle.name == str(coordinator.lock_path):
            opened.set()
            assert go.wait(_WAIT_SECONDS)
        return real_try(handle)

    mutation_lock._try_os_lock = staged
    with coordinator.hold(operation="old_release"):
        holding.set()
        assert release.wait(_WAIT_SECONDS)


@posix_only
@pytest.mark.parametrize("moment", ["held-and-gone", "held", "opened"])
def test_an_older_holder_between_the_looks_keeps_the_name_and_holds_alone(
    folder: Path, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """The second look comes after the old hold, inside it, or between its open and its lock."""
    context = multiprocessing.get_context("spawn")
    name = _used(folder, "old", days=8)
    look = threading.Event()
    assert _sweep(folder).run_pass(look) == 0
    assert name.lock_path.stat().st_size == 0
    opened, go, holding, release = (context.Event() for _ in range(4))
    older = context.Process(
        target=_hold_as_the_last_release, args=(str(folder), "cell-old", opened, go, holding, release)
    )
    older.start()
    try:
        assert opened.wait(_WAIT_SECONDS)
        _clock(monkeypatch, 1.01)
        if moment == "opened":
            assert [path.stat().st_size for path in _files(name)] == [1] * 4
            # Only the byte that the open wrote and its fresh time speak for the name.
            assert _sweep(folder).run_pass(look) == 0
        go.set()
        assert holding.wait(_WAIT_SECONDS)
        with pytest.raises(mutation_lock.OpError), name.hold(timeout_seconds=0.0):
            pytest.fail("a second holder entered beside the older release")
        if moment == "held":
            assert _sweep(folder).run_pass(look) == 0
            with pytest.raises(mutation_lock.OpError), name.hold(timeout_seconds=0.0):
                pytest.fail("a second holder entered after the second look")
    finally:
        go.set()
        release.set()
    _finish([older])
    # Not for the sake of the names that this process used.
    mutation_lock._reset_in_forked_child()
    assert _sweep(folder).run_pass(look) == 0
    assert name.lock_path.exists()


@posix_only
def test_the_check_of_a_state_move_between_the_looks_answers_and_cancels_nothing(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import state_move

    checked, used = _used(folder, "checked", days=8), _used(folder, "used", days=8)
    assert _sweep(folder).run_pass(threading.Event()) == 0
    assert not mutation_lock.lock_file_is_held(checked.lock_path)
    assert not mutation_lock.lock_file_is_held(used.lock_path)
    # A holder that starts right after the answer holds alone, also when the second look comes meanwhile.
    context = multiprocessing.get_context("spawn")
    opened, go, holding, release = (context.Event() for _ in range(4))
    go.set()
    older = context.Process(
        target=_hold_as_the_last_release, args=(str(folder), "cell-used", opened, go, holding, release)
    )
    older.start()
    try:
        assert holding.wait(_WAIT_SECONDS)
        _clock(monkeypatch, 1.01)
        assert _sweep(folder).run_pass(threading.Event()) == 1
        assert (_present(checked), used.lock_path.exists()) == (0, True)
        assert state_move._held_lock(folder) in _files(used)
        with pytest.raises(mutation_lock.OpError), used.hold(timeout_seconds=0.0):
            pytest.fail("a second holder entered beside the first")
        assert not mutation_lock.lock_file_is_held(checked.lock_path)
    finally:
        release.set()
    _finish([older])


def test_on_windows_the_sweep_marks_and_removes_nothing(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert mutation_lock_sweep._SWEEPS is (os.name != "nt")
    monkeypatch.setattr(mutation_lock_sweep, "_SWEEPS", False)
    idle = _used(folder, "idle", days=8)
    assert _two_looks(folder, monkeypatch) == 0
    assert [path.stat().st_size for path in _files(idle)] == [1] * 4


@posix_only
def test_a_lock_without_companions_goes_too(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The receipt lock never makes a metadata file, a holder record or a waiters sidecar."""
    alone = _used(folder, "alone", days=8)
    for path in _files(alone)[:-1]:
        path.unlink()
    assert _two_looks(folder, monkeypatch) == 1
    assert _present(alone) == 0


@posix_only
@pytest.mark.parametrize("which", range(1, 4), ids=["waiters", "metadata", "lock"])
def test_a_name_with_one_held_file_stays_whole(folder: Path, monkeypatch: pytest.MonkeyPatch, which: int) -> None:
    held = _used(folder, "held", days=8)
    with _files(held)[which].open("r+b") as handle:
        assert mutation_lock._try_os_lock(handle)
        assert _sweep(folder).run_pass(threading.Event()) == 0
        assert held.lock_path.stat().st_size == 1, "a held name was marked"
        mutation_lock._release_os_lock(handle)
        assert _sweep(folder).run_pass(threading.Event()) == 0
        assert held.lock_path.stat().st_size == 0
        assert mutation_lock._try_os_lock(handle)
        _clock(monkeypatch, 1.01)
        assert _sweep(folder).run_pass(threading.Event()) == 0
        assert _present(held) == 4
        mutation_lock._release_os_lock(handle)
    assert _sweep(folder).run_pass(threading.Event()) == 1


@posix_only
def test_a_live_hold_with_old_files_stays(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    holder = VaultMutationCoordinator(folder / "state", "cell-live")
    with holder.hold():
        _age(holder, 30)
        os.truncate(holder.lock_path, 0)
        _age(holder, 30)
        _clock(monkeypatch, 1.01)
        # Not through the names that this process used, which stay for a reason of their own.
        assert not mutation_lock_sweep.look_at(holder.lock_path)
        assert holder.metadata_path.exists()
        assert mutation_lock.lock_file_is_held(holder.lock_path)
    assert mutation_lock_sweep.look_at(holder.lock_path)


def test_every_lock_of_the_served_vault_stays(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Take each kind of lock that the product takes for a vault, then ask the sweep to serve that vault."""
    from evermatter import reserved_paths, review_state
    from evermatter.governance import receipts

    served = folder / "served"
    manager = writer_lease.get_manager()
    with manager.consistency_guard(served, operation="test"):
        pass
    with manager.reserved_identity_guard(served, domains=reserved_paths.identity_domains(), exclusive=True):
        pass
    with receipts._receipt_lock(served), review_state.ReviewStateStore(served).locked():
        pass
    before = sorted((folder / "state" / "mutation-locks").iterdir())
    sizes = [path.stat().st_size for path in before]
    assert len({path.name.split(".")[0] for path in before}) == len(reserved_paths.identity_domains()) + 4
    then = time.time() - 30 * _DAY
    for path in before:
        os.utime(path, (then, then))
    # A server that started just now has used none of them.
    mutation_lock._reset_in_forked_child()

    assert _two_looks(folder, monkeypatch) == 0
    assert sorted((folder / "state" / "mutation-locks").iterdir()) == before
    assert [path.stat().st_size for path in before] == sizes


def test_a_name_that_this_process_used_stays(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One process can serve more than the vault that its loop names."""
    other = VaultMutationCoordinator(folder / "state", folder / "another")
    with other.hold():
        pass
    _age(other, 30)
    assert _two_looks(folder, monkeypatch) == 0
    assert other.lock_path.stat().st_size == 1
    assert other.lock_path.exists()


@posix_only
def test_a_later_pass_continues_where_the_last_one_stopped(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fresh = [_used(folder, f"fresh-{index}", days=1) for index in range(5)]
    idle = [_used(folder, f"idle-{index}", days=8) for index in range(5)]
    monkeypatch.setattr(mutation_lock_sweep, "PASS_LIMIT", 8)
    seen: list[Path] = []
    real = mutation_lock_sweep.look_at
    monkeypatch.setattr(mutation_lock_sweep, "look_at", lambda path: seen.append(path) or real(path))
    sweep = _sweep(folder)
    assert [sweep.run_pass(threading.Event()) for _ in range(5)] == [0] * 5
    assert len(seen) == len(set(seen)) == 10
    _clock(monkeypatch, 1.01)
    counts = [sweep.run_pass(threading.Event()) for _ in range(7)]
    assert sum(counts) == 5 and max(counts) < 5
    assert not any(_present(each) for each in idle)
    assert all(_present(each) == 4 for each in fresh)


@posix_only
def test_a_stop_ends_a_pass_after_its_batch(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    idle = [_used(folder, f"idle-{index}", days=8) for index in range(4)]
    monkeypatch.setattr(mutation_lock_sweep, "BATCH_SIZE", 1)
    stop = threading.Event()
    stop.set()
    assert _sweep(folder).run_pass(stop) == 0
    assert sum(each.lock_path.stat().st_size == 0 for each in idle) <= 1


def test_a_folder_that_is_missing_or_unreadable_ends_the_pass_quietly(
    folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("INFO"):
        assert _sweep(folder).run_pass(threading.Event()) == 0
        assert not (folder / "state" / "mutation-locks").exists()
        (folder / "state").mkdir(exist_ok=True)
        (folder / "state" / "mutation-locks").write_text("not a folder", encoding="utf-8")
        assert _sweep(folder).run_pass(threading.Event()) == 0
    assert caplog.records == []


@posix_only
def test_a_foreign_file_stays(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    idle = _used(folder, "idle", days=8)
    foreign = idle.lock_path.with_name("writer.lock")
    foreign.write_bytes(b"\0")
    os.utime(foreign, (0, 0))
    assert _two_looks(folder, monkeypatch) == 1
    assert foreign.read_bytes() == b"\0"


@posix_only
def test_the_serving_loop_runs_the_sweep(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import upload_sessions

    idle = _used(folder, "idle", days=8)
    monkeypatch.setattr(upload_sessions, "_SWEEP_INTERVAL_SECONDS", 0.01)
    # A clock that is a day ahead makes the round after the mark a second look.
    _clock(monkeypatch, 1.01)
    stop = threading.Event()
    loop = threading.Thread(target=upload_sessions.run_expiry_sweep, args=(folder / "served", stop))
    loop.start()
    try:
        deadline = time.monotonic() + _WAIT_SECONDS
        while _present(idle):
            assert time.monotonic() < deadline, "the serving loop left an idle lock"
            time.sleep(0.01)
    finally:
        stop.set()
        loop.join(_WAIT_SECONDS)
    assert not loop.is_alive()


def _sweep_always(folder: str, removals: int, enough) -> None:
    """Remove the contended name ``removals`` times, as if a second look were due at each moment."""
    mutation_lock_sweep._due = lambda lock_path, _others: mutation_lock_sweep._Due.REMOVE if lock_path.exists() else None
    path = _coordinator(Path(folder)).lock_path
    removed = 0
    while removed < removals:
        removed += mutation_lock_sweep.look_at(path)
    enough.set()


def _come_and_go(folder: str, rounds: int, enough) -> None:
    """Hold for at least ``rounds`` rounds, and until the sweep removed the files often enough."""
    occupied = _Occupied(Path(folder))
    coordinator = VaultMutationCoordinator(
        Path(folder) / "state", Path(folder) / "vault", timeout_seconds=_WAIT_SECONDS, poll_interval_seconds=0.0005,
    )
    done = 0
    while done < rounds or not enough.is_set():
        with coordinator.hold(operation="come_and_go"):
            occupied.visit(0.0005)
        done += 1
        time.sleep(0.001)  # else the holders pass the lock among themselves and starve the sweeper on a busy host


@posix_only
def test_a_sweep_beside_holds_that_come_and_go_never_gives_two_holders(tmp_path: Path) -> None:
    context = multiprocessing.get_context("spawn")
    enough = context.Event()
    processes = [context.Process(target=_come_and_go, args=(str(tmp_path), 200, enough)) for _ in range(3)]
    processes.append(context.Process(target=_sweep_always, args=(str(tmp_path), 50, enough)))
    for process in processes:
        process.start()
    _finish(processes)
    assert _Occupied(tmp_path).count() == 0


@posix_only
def test_a_look_that_locks_a_removed_file_leaves_the_new_holder_alone(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another sweeper took the file between the open and the lock of this one, and a process holds the new file."""
    idle = VaultMutationCoordinator(folder / "state", "cell-idle")
    idle.lock_path.parent.mkdir(parents=True, exist_ok=True)
    idle.lock_path.write_bytes(b"")
    monkeypatch.setattr(mutation_lock_sweep, "_due", lambda *_args: mutation_lock_sweep._Due.REMOVE)
    real_try, holders = mutation_lock._try_os_lock, []

    def replaced(handle):
        if not holders:
            idle.lock_path.unlink()
            holders.append(mutation_lock._open_lock_handle(idle.lock_path))
            assert real_try(holders[0])
        return real_try(handle)

    monkeypatch.setattr(mutation_lock, "_try_os_lock", replaced)
    assert not mutation_lock_sweep.look_at(idle.lock_path)
    with holders[0] as holder:
        assert os.path.samestat(os.fstat(holder.fileno()), idle.lock_path.stat())


@posix_only
def test_the_state_move_still_finds_a_held_file(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import state_move

    held, idle = _used(folder, "held", days=8), _used(folder, "idle", days=8)
    with held.lock_path.open("r+b") as handle:
        assert mutation_lock._try_os_lock(handle)
        assert _two_looks(folder, monkeypatch) == 1
        assert not idle.lock_path.exists()
        assert state_move._held_lock(folder) == held.lock_path
    assert state_move._held_lock(folder) != held.lock_path
