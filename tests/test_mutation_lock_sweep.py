"""A lock counts only while its file is at its path, and idle lock files go without a second holder."""

from __future__ import annotations

import multiprocessing
import os
import threading
import time
from pathlib import Path

import pytest

from evermatter import mutation_lock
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
def test_a_receipt_lock_counts_only_on_the_file_at_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
        if not removed:
            removed.append(1)
            path.unlink()
        return real_try(handle)

    monkeypatch.setattr(receipts, "_try_os_lock", removing)
    with receipts._receipt_lock(vault):
        assert removed
        assert mutation_lock.lock_file_is_held(path)
    assert not mutation_lock.lock_file_is_held(path)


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
