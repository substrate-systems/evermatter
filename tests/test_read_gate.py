"""The read gate between the worker and a read door (design D10 of ``move-the-evermatter-core-to-rust``).

The door is a real second process that holds the gate shared, so each worker transition meets the lock it meets
in service, and the door's recheck reads what another process wrote.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_collection_store_runtime import Client

from evermatter import managed_stop, read_door, read_engine_client, read_gate, runtime_state
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, export, migration, reader_gate
from evermatter.collection_store.runtime import CollectionStoreRuntime
from evermatter.writer_lease import LeaseConfig, LeaseManager

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the read gate is a POSIX flock")

#: Longer than any step takes on a busy machine, so that only a hang meets it.
HANG_SECONDS = 50
#: The bound of each transition below. The test moves the gate's clock, so nothing waits for it.
BOUND = 600.0

# The door's side: one window held from its start until the test ends it, asked for its verdict in between.
DOOR = """
import sys
from evermatter import read_gate

vault, runtime_dir, token, expires = sys.argv[1], sys.argv[2], int(sys.argv[3]), float(sys.argv[4])
lease = read_gate.Lease(2, expires, token)
with read_gate.window(vault, runtime_dir, lease) as window:
    print("pass" if window is None else "window", flush=True)
    for line in sys.stdin:
        if line == "end\\n":
            break
        print("admits" if window is not None and window.admits(lease) else "refuses", flush=True)
"""


class Door:
    def __init__(self, vault_root: Path, runtime_dir: Path, token: int):
        source = str(Path(read_gate.__file__).parents[1])
        path = os.pathsep.join(filter(None, [source, os.environ.get("PYTHONPATH")]))
        self.process = subprocess.Popen(
            [sys.executable, "-c", DOOR, str(vault_root), str(runtime_dir), str(token), str(read_gate.boot_clock() + BOUND)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": path},
        )
        self.started = self._line()

    def _line(self) -> str:
        return self.process.stdout.readline().strip()

    def admits(self) -> str:
        print("admit", file=self.process.stdin, flush=True)
        return self._line()

    def end(self) -> None:
        if self.process.poll() is None:
            self.process.communicate("end\n", timeout=HANG_SECONDS)


class Clock:
    """The gate's clock. It stands still until the test moves it, so the door's share of a bound ends when the test
    says so. The transition reads the real clock for its own work."""

    def __init__(self):
        self.now, self.reads = time.monotonic(), 0

    def monotonic(self) -> float:
        self.reads += 1
        return self.now


def until(condition) -> None:
    deadline = time.monotonic() + HANG_SECONDS
    while not condition():
        assert time.monotonic() < deadline, "the condition never held"
        time.sleep(0.01)


@pytest.fixture
def clock(monkeypatch) -> Clock:
    stopped = Clock()
    monkeypatch.setattr(read_gate, "time", stopped)
    return stopped


@pytest.fixture
def runtime_dir(tmp_path, monkeypatch) -> Path:
    """The worker's runtime directory: a supervised worker has one, so it keeps a gate."""
    directory = tmp_path / "runtime"
    directory.mkdir(mode=0o700)
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: directory)
    return directory


@pytest.fixture
def worker(tmp_path, runtime_dir):
    """An admitted collection store runtime that holds its writer lease, with the writer cached."""
    root = tmp_path / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    manager = LeaseManager(LeaseConfig(
        url="https://lease.example", vault_id="vault", replica_id="local",
        state_dir=tmp_path / "lease", idle_release_seconds=1, ttl_seconds=BOUND,
    ), client=Client())
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True):
        pass
    runtime = CollectionStoreRuntime(root, manager, authority_check=lambda: True)
    manager.ensure_writer()
    runtime.record_admission(manager._fencing_token)
    with runtime.checkout():
        pass
    yield runtime
    manager._stop.set()
    if runtime._handle is not None and not runtime.retire_idle_handle(drain_seconds=5):
        runtime._handle.close()


@pytest.fixture
def doors(worker, runtime_dir):
    """Start door processes under the worker's current token; each is ended after the test."""
    started = []

    def start() -> Door:
        started.append(Door(worker.root, runtime_dir, worker.manager._fencing_token))
        return started[-1]

    yield start
    for door in started:
        door.end()


def gate(vault_root: Path) -> read_gate.State:
    return read_gate.read_state(runtime_state.vault_file(runtime_state.GATE_FILE, vault_root))


# Each transition is run with the bound it already has, of which the door may use half.
def release_the_lease(runtime, bound: float) -> None:
    manager = runtime.manager
    manager._mutation_timeout_seconds = bound
    manager._last_activity_monotonic -= 10
    assert manager._maybe_idle_release(1)


def retire_the_writer(runtime, bound: float) -> None:
    assert runtime.retire_idle_handle(drain_seconds=bound)
    assert runtime._handle is None


def close_for_a_copy(runtime, bound: float) -> None:
    with reader_gate.gate_for(runtime.path).closed_for_copy(bound, door=runtime.door_transition()) as drained:
        assert drained
        assert not gate(runtime.root).open, "no door window starts during the copy"


@pytest.mark.parametrize(("transition", "open_after"), [
    (release_the_lease, False), (retire_the_writer, True), (close_for_a_copy, True),
], ids=["lease-release", "writer-retire", "copy"])
def test_a_window_past_the_bound_delays_a_transition_and_then_refuses_its_receipt(
    worker, doors, clock, transition, open_after
):
    door = doors()
    assert door.started == "window" and door.admits() == "admits"
    before = gate(worker.root)

    def look_again() -> None:
        looks = clock.reads
        until(lambda: clock.reads > looks + 1 or moving.done())

    with ThreadPoolExecutor(max_workers=1) as pool:
        moving = pool.submit(transition, worker, BOUND)
        try:
            look_again()
            assert not moving.done() and not gate(worker.root).open, "it announced itself and waits for the door"
            clock.now += BOUND / 2 - 1
            look_again()
            assert not moving.done(), "the transition waits its share for the door"
        finally:
            clock.now += BOUND / 4
        moving.result(HANG_SECONDS)  # and never for good: the window is still open

    assert door.admits() == "refuses", "the receipt of a window that outlived the transition must not be written"
    after = gate(worker.root)
    assert after.epoch != before.epoch and after.open is open_after


def test_a_window_that_ends_in_time_commits_before_the_transition_and_no_window_starts_meanwhile(
    worker, doors, clock
):
    door = doors()
    before = gate(worker.root)
    with ThreadPoolExecutor(max_workers=1) as pool:
        retiring = pool.submit(worker.retire_idle_handle, drain_seconds=BOUND)
        try:
            until(lambda: not gate(worker.root).open)
            assert door.admits() == "admits", "the open window may still commit its receipt"
            assert doors().started == "pass", "a steady stream of windows would hold the transition off for good"
            assert not retiring.done()
        finally:
            door.end()
        assert retiring.result(HANG_SECONDS)
    assert gate(worker.root).epoch != before.epoch


def test_a_killed_door_holds_no_transition_back(worker, doors, clock):
    door = doors()
    assert door.started == "window"
    door.process.send_signal(signal.SIGKILL)
    door.process.wait(HANG_SECONDS)

    # The gate's clock stands still, so the door's share never ends: only a free lock lets the transition go on.
    assert worker.retire_idle_handle(drain_seconds=BOUND)


def test_a_restarted_worker_refuses_the_windows_of_the_last_one_even_without_a_coordinator(tmp_path, runtime_dir):
    # Without a coordinator the fencing token is 0 in both workers and no grant goes stale: only the epoch differs.
    root = tmp_path / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True):
        pass

    def start_worker() -> CollectionStoreRuntime:
        manager = LeaseManager(LeaseConfig(state_dir=tmp_path / "lease"))
        return CollectionStoreRuntime(root, manager, authority_check=lambda: True)

    start_worker().record_admission(0)
    door = Door(root, runtime_dir, 0)
    try:
        assert door.started == "window" and door.admits() == "admits"
        successor = start_worker()
        assert door.admits() == "refuses", "before the successor has admitted anything"
        successor.record_admission(0)
        assert door.admits() == "refuses", "after the successor serves again"
    finally:
        door.end()


def test_a_worker_with_an_engine_and_no_door_keeps_a_gate_and_one_with_neither_writes_no_file(tmp_path, monkeypatch):
    """Catches an engine that can make no save because its worker keeps no gate: it checks the gate at each commit."""
    root, directory = tmp_path / "vault", tmp_path / "runtime"
    directory.mkdir()
    monkeypatch.setattr(managed_stop, "worker_directory", lambda: directory)
    for name in (read_door.CONTROL_ENV, read_engine_client.SOCKET_ENV):
        monkeypatch.delenv(name, raising=False)
    served = ("store", "instance", 1)
    read_gate.publish(root, served)
    assert read_gate.frame_paths(root, runtime_state.gate_directory()) is None
    assert not list(directory.iterdir())

    monkeypatch.setenv(read_engine_client.SOCKET_ENV, str(directory / "read-engine.sock"))
    read_gate.publish(root, served)
    named = read_gate.frame_paths(root, runtime_state.gate_directory())
    assert read_gate.read_state(Path(named["state"])).open and Path(named["lock"]).exists()
    assert runtime_state.worker_directory() is None, "the other files are for a door alone"


def test_a_receipt_needs_the_window_s_epoch_and_store_and_a_live_lease_of_the_same_token(
    worker, runtime_dir, monkeypatch
):
    token = worker.manager._fencing_token
    store_id, instance_id = worker._identity
    lease = read_gate.Lease(2, read_gate.boot_clock() + 60, token)
    served = (store_id, instance_id, token)
    with read_gate.window(worker.root, runtime_dir, lease) as window:
        assert window.admits(lease)
        assert not window.admits(read_gate.Lease(2, read_gate.boot_clock() - 1, token)), "an expired lease"
        for changed in ((store_id, instance_id, token + 1), (store_id, "replaced", token), None):
            read_gate.publish(worker.root, changed)  # the epoch stays, so only the named fact can refuse
            assert not window.admits(lease), changed
            read_gate.publish(worker.root, served)
            assert window.admits(lease)
        read_gate.reset(worker.root)
        read_gate.publish(worker.root, served)
        assert not window.admits(lease), "a new epoch"
    with read_gate.window(worker.root, runtime_dir, lease) as window:
        assert window.admits(lease)

        def full(*_):
            raise OSError("no space left on device")

        monkeypatch.setattr(read_gate.os, "replace", full)
        read_gate.publish(worker.root, None)
        assert not window.admits(lease), "a state that cannot be written is removed, not left to pass"


def test_the_door_s_lease_ends_with_the_worker_s_grant_and_shows_its_window_as_a_pin(worker):
    manager = worker.manager
    granted = manager.door_lease(2)
    fresh_until = manager._granted_at + manager.config.ttl_seconds - manager._renew_interval_seconds()
    assert read_gate.boot_clock() < granted.lease.expires <= fresh_until
    assert granted.lease.fencing_token == manager._fencing_token
    gate_of_store = reader_gate.gate_for(worker.path)
    assert gate_of_store.leased_slots() == 2 and gate_of_store.open_slots() == 0

    granted.report(time.monotonic() - 30)
    age, holder = connection.oldest_pin(worker.path)
    assert age >= 30 and holder == "read door"
    granted.end()
    assert connection.oldest_pin(worker.path) is None and gate_of_store.leased_slots() == 0

    with manager._lock:
        manager._note_renewal_failed(TimeoutError())
    assert manager.door_lease(2) is None, "no lease from a grant that may not outlast the next renewal"


def test_a_read_does_not_wait_for_a_busy_manager_beyond_its_time(worker):
    """Catches a read whose whole budget goes to the manager's lock, and that then waits on."""
    held, free = threading.Event(), threading.Event()

    def busy():
        with worker.manager._lock:
            held.set()
            free.wait(HANG_SECONDS)

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(busy)
        try:
            assert held.wait(HANG_SECONDS)
            assert pool.submit(worker.manager.door_lease, 1, wait_seconds=0.1).result(HANG_SECONDS / 2) is None
        finally:
            free.set()
        holder.result()
    worker.manager.door_lease(1, wait_seconds=0.1).end()


def test_a_token_the_coordinator_gave_away_closes_the_gate(worker):
    manager = worker.manager
    token = manager._fencing_token
    assert gate(worker.root).open
    manager.client.holder = "another-host"

    with pytest.raises(OpError, match="no longer current"):
        manager.validate_fencing_token(token)

    state = gate(worker.root)
    assert not state.open and state.fencing_token is None, "a door must not keep serving under a fenced writer"


def test_a_vault_that_leaves_store_mode_closes_the_gate(worker):
    before = gate(worker.root)
    assert before.open

    export._detach(SimpleNamespace(root=worker.root), worker.manager)

    after = gate(worker.root)
    assert not after.open and after.epoch != before.epoch, "no later step of the worker would close it"


def test_a_withdrawn_admission_refuses_the_door_even_after_the_store_is_readmitted(worker, doors):
    door = doors()
    assert door.admits() == "admits"

    readmit = migration._withdraw_admission(worker.manager)  # a restore, about to replace the store
    assert door.admits() == "refuses"
    readmit()

    assert gate(worker.root).open
    assert door.admits() == "refuses", "the store may have been replaced while the window was open"
