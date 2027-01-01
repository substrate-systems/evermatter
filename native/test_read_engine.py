"""Run the built read engine against a real collection store, through the worker's client and the supervisor.

Run it explicitly: ``pytest native/test_read_engine.py``. It builds the engine with cargo, or uses the binary
that ``EVERMATTER_READ_ENGINE_BINARY`` names. Its temporary state root keeps it away from any live service.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from contextlib import closing
from pathlib import Path

import pytest

from evermatter import (
    read_engine_client,
    read_engine_supervisor,
    read_gate,
    runtime_state,
    service_manager,
)
from evermatter.collection_store import connection, schema, views

pytestmark = [
    pytest.mark.timeout(240),
    pytest.mark.skipif(not os.path.isdir("/proc"), reason="the engine and its supervisor run on Linux"),
]

#: Longer than any step takes on a busy machine, so that only a hang meets it.
HANG_SECONDS = 50
#: For a client whose test is not about its bounds: it waits for the engine's own answer.
PATIENT = {"hard_bound_ms": HANG_SECONDS * 1000, "connect_timeout": HANG_SECONDS}

CRATE = Path(__file__).resolve().parent / "read-engine"
OWNER = {"kind": "owner", "is_owner": True, "hash": "owner", "unrestricted": True,
         "ceiling": {"denied_scope_ids": [], "read_view_scope": None, "restricts": False}}


@pytest.fixture(scope="session")
def built_engine(tmp_path_factory) -> Path:
    named = os.environ.get("EVERMATTER_READ_ENGINE_BINARY")
    if named:
        return Path(named)
    target = Path(os.environ.get("CARGO_TARGET_DIR") or tmp_path_factory.mktemp("cargo-target"))
    subprocess.run(
        ["cargo", "build", "--locked", "--manifest-path", str(CRATE / "Cargo.toml")],
        check=True,
        env={**os.environ, "CARGO_TARGET_DIR": str(target)},
    )
    return target / "debug" / read_engine_client.BINARY_NAME


@pytest.fixture
def release(tmp_path, built_engine) -> str:
    """A release's interpreter path, with the engine in its folder of that release."""
    python = tmp_path / "release" / "bin" / "python"
    engine = read_engine_client.engine_binary(python)
    engine.parent.mkdir(parents=True)
    engine.symlink_to(built_engine)
    return str(python)


#: Why the engine leaves a page to Python that its open store has no rows of. It says so only after it read the store.
UNREAD = "rows_outdated"


def pinned(path: Path, identity: dict, **changes) -> dict:
    """The frame's ``store``: which store, behind the gate that the worker opened on it, with which file."""
    read_gate.publish(path.parent, (identity["store_id"], identity["instance_id"], 1))
    return {
        "root": str(path.parent),
        "store_id": identity["store_id"],
        "instance_id": identity["instance_id"],
        "gate": read_gate.frame_paths(path.parent, runtime_state.worker_directory()),
        "files": {connection.STORE_FILENAME: read_engine_client.file_identity(path)},
        **changes,
    }


@pytest.fixture
def store_path(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("EVERMATTER_STATE_ROOT", raising=False)
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: tmp_path / "runtime")
    return connection.store_path(tmp_path / "vault")


@pytest.fixture
def store(store_path):
    """A real collection store with its writer open, as the worker holds it, and the frame that pins it."""
    with connection.open_writer(store_path, lease_check=lambda: True) as writer:
        identity = views.store_identity(writer.connection)
        yield store_path, lambda **changes: pinned(store_path, identity, **changes)


@pytest.fixture
def runtime_dir():
    """A private directory for the engine's socket. A pytest temporary path can exceed the Unix socket limit."""
    directory = Path(tempfile.mkdtemp(prefix="re-"))
    yield directory
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture
def engine(runtime_dir, release, request):
    """One engine process started the way the supervisor starts it. A test names a larger memory grant as its parameter.
    While the file ``looks`` beside its socket holds a number, the time of a request ends after that many looks at the
    clock (`store.rs`, debug builds)."""
    socket_path = runtime_dir / read_engine_client.SOCKET_NAME
    process = subprocess.Popen(
        [read_engine_client.engine_binary(release), "--socket", socket_path, "--memory-grant-bytes",
         str(getattr(request, "param", 1)), "--watch-stdin"],
        stdin=subprocess.PIPE,
        env={**os.environ, "EVERMATTER_READ_ENGINE_LOOKS": str(socket_path.with_name("looks"))},
    )
    deadline = time.monotonic() + HANG_SECONDS
    while not socket_path.exists():
        assert process.poll() is None and time.monotonic() < deadline, "the engine did not start"
        time.sleep(0.01)
    yield process, socket_path
    process.stdin.close()
    try:
        process.wait(timeout=HANG_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()  # a test that failed with the engine stopped must not leave it behind
        process.wait(timeout=HANG_SECONDS)
        raise


@functools.cache
def page_read() -> dict:
    """What the frame of a page read holds beside its store, for a vault that is not there."""
    vault = Path(tempfile.gettempdir()) / "no-vault"
    state = read_engine_client.read_frame_state(vault)
    state["vault"] |= {"store_mode": True, "held_fs": True}
    return {"state": {"read": state},
            "digests": {"connector_boundary": read_engine_client.boundary_digest(vault)}}


def ask(client, store_ref, **overrides) -> read_engine_client.EngineReply:
    """A read of a page from a store that holds none, so its reply shows only the window."""
    request = {"principal": OWNER, "budget_ms": 20_000, "guard_reserve_ms": 100, "store": store_ref, **page_read(), **overrides}
    return client.request("read", {"page": "Notes/Absent.md"}, **request)


def store_files_open(pid: int, path: Path) -> list[str]:
    links = []
    for entry in Path(f"/proc/{pid}/fd").iterdir():
        try:
            links.append(os.readlink(entry))
        except OSError:
            continue
    return [link for link in links if link.startswith(str(path))]


def test_the_handshake_greets_and_a_request_reads_only_inside_a_granted_window(engine, store):
    process, socket_path = engine
    path, pin = store
    hello = read_engine_client.probe(socket_path)
    assert hello["status"] == "ok"
    assert hello["store"]["state"] == "closed"
    assert hello["pid"] == process.pid

    client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    refused = ask(client, pin())
    assert (refused.status, refused.reason, refused.revision) == ("not_served", "store_closed", None)

    client.reopen_store(1)
    inside = ask(client, pin())
    # Recall is not ported: the reply proves the window opened on the right store at its revision.
    assert (inside.status, inside.reason, inside.revision) == ("not_served", UNREAD, 0)
    assert not inside.served and inside.intents == [] and inside.records == []
    assert inside.timings["wall_ms"] >= 0
    assert ask(client, pin(), rehearsal=True).reason == UNREAD  # and no count of it
    counters = read_engine_client.probe(socket_path)["counters"]
    assert counters["not_served"] == {"store_closed": 1, UNREAD: 1}
    assert client.status()["state"] == "healthy"


def test_the_engine_reports_the_version_of_its_package(built_engine):
    version = tomllib.loads((CRATE / "pyproject.toml").read_text())["project"]["version"]
    printed = subprocess.run([built_engine, "--version"], capture_output=True, text=True, check=True).stdout
    assert printed == f"evermatter-read {version}\n"


def test_a_mismatched_store_epoch_or_file_is_refused_without_reading(engine, store):
    _, socket_path = engine
    path, pin = store
    client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    client.reopen_store(1)
    stale_token = read_engine_client.file_identity(path.with_name(path.name + "-wal"))
    for store_ref in (
        pin(instance_id="another-instance"),
        pin(store_id="another-store"),
        pin(files={connection.STORE_FILENAME: stale_token}),
    ):
        reply = ask(client, store_ref)
        assert (reply.status, reply.reason) == ("not_served", "identity_mismatch"), store_ref
    assert read_engine_client.probe(socket_path)["counters"]["not_served"] == {"identity_mismatch": 3}


def test_a_store_of_a_newer_release_is_not_read(engine, store):
    """Catches an engine that reads a store whose form it does not know, and leaves out what the newer release added."""
    _, socket_path = engine
    path, pin = store
    client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    client.reopen_store(1)
    for number, reason in ((max(schema.SCHEMA_VERSION, 26) + 1, "store_schema"), (26, UNREAD), (schema.SCHEMA_VERSION, UNREAD)):
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("UPDATE store_meta SET value = ? WHERE key = 'schema_version'", (str(number),))
            conn.execute("UPDATE alembic_version SET version_num = ?", (str(number),))
        reply = ask(client, pin())
        assert (reply.status, reply.reason) == ("not_served", reason), number


def test_a_request_that_the_engine_cannot_read_leaves_the_engine_to_the_others(engine, store):
    """Catches one call with a number past the largest float that sends every call of the next second to Python."""
    _, socket_path = engine
    _, pin = store
    client = read_engine_client.ReadEngineClient(socket_path, retry_after=HANG_SECONDS, **PATIENT)
    client.reopen_store(1)
    unread = client.request("read", {"page": "Notes/Absent.md", "start": 10**309}, principal=OWNER, budget_ms=20_000,
                            guard_reserve_ms=100, store=pin(), **page_read())
    assert (unread.status, unread.reason) == ("fallback", "bad_frame")
    assert ask(client, pin()).reason == UNREAD
    assert client.status()["state"] == "healthy"


def test_the_request_after_one_of_a_wrong_shape_gets_its_answer(engine, store):
    """Catches a client that keeps the connection which the engine ended with its refusal: the next request fails on it."""
    _, socket_path = engine
    _, pin = store
    client = read_engine_client.ReadEngineClient(socket_path, retry_after=HANG_SECONDS, **PATIENT)
    client.reopen_store(1)
    assert ask(client, pin()).reason == UNREAD
    misshapen = ask(client, pin(), principal=None)
    assert (misshapen.served, misshapen.reason) == (False, "bad_frame")
    assert ask(client, pin()).reason == UNREAD
    assert client.status()["state"] == "healthy"


def test_close_ends_every_window_drops_every_connection_and_refuses_until_reopen(engine, store):
    process, socket_path = engine
    path, pin = store
    client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    client.reopen_store(1)
    assert ask(client, pin()).reason == UNREAD
    assert store_files_open(process.pid, path), "the engine keeps its read connection between requests"

    assert client.close_store(1) is True
    status = read_engine_client.probe(socket_path)
    assert status["store"] == {"state": "closed", "epoch": None, "active_windows": 0, "pooled_connections": 0}
    assert store_files_open(process.pid, path) == []
    assert ask(client, pin()).reason == "store_closed"
    assert process.poll() is None, "an acknowledged close does not kill the engine"

    client.reopen_store(2)
    assert ask(client, pin()).reason == UNREAD


def test_a_worker_transition_on_the_gate_keeps_the_engine_out_until_it_ends(engine, store):
    _, socket_path = engine
    path, pin = store
    client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    client.reopen_store(1)
    request = pin()
    assert ask(client, request).reason == UNREAD
    transition = read_gate.transition(path.parent, lambda: (request["store_id"], request["instance_id"], 1))
    transition.begin(time.monotonic() + 5)
    assert transition.ready(), "no window holds the gate between requests"
    assert ask(client, request).reason == "store_closed"
    transition.end()
    assert ask(client, request).reason == UNREAD


def test_a_close_the_engine_cannot_acknowledge_kills_it(engine, store):
    process, socket_path = engine
    _, pin = store
    serving = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    serving.reopen_store(1)
    assert ask(serving, pin()).reason == UNREAD
    suspend(process.pid)
    # The worker that took over never reached this engine, yet its close must still prove no reader remains.
    successor = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
    assert successor.close_store(1, bound=0.5) is True
    assert process.wait(timeout=HANG_SECONDS) == -signal.SIGKILL
    assert successor.status()["counters"] == {"engine_killed": 1}
    # With no engine listening, nothing reads the store: the close is proven without a kill.
    assert successor.close_store(1, bound=0.5) is True
    assert successor.status()["counters"] == {"engine_killed": 1}


def test_the_engine_stops_at_its_deadline_and_the_client_gives_up_past_the_hard_bound(engine, store):
    process, socket_path = engine
    _, pin = store
    client = read_engine_client.ReadEngineClient(socket_path, hard_bound_ms=200, retry_after=0)
    client.reopen_store(1)
    # The budget minus the guard reserve and the reply grace leaves the engine no time: it refuses at once.
    no_time = ask(client, pin(), budget_ms=600, guard_reserve_ms=100, wait_ms=HANG_SECONDS * 1000)
    assert (no_time.status, no_time.reason) == ("not_served", "deadline")

    suspend(process.pid)
    started = time.monotonic()
    late = ask(client, pin(), budget_ms=700)
    waited = time.monotonic() - started
    process.send_signal(signal.SIGCONT)
    assert (late.status, late.reason) == ("fallback", "engine_timeout")
    assert waited >= 0.85, "the client gives the engine its budget and the hard bound, and then goes on without it"
    # The late reply went to a closed socket. The next request gets its own reply, never the stale one.
    following = ask(client, pin(), wait_ms=HANG_SECONDS * 1000)
    assert (following.status, following.reason) == ("not_served", UNREAD)
    assert client.status()["counters"] == {"engine_timeout": 1, "deadline": 1, UNREAD: 1}


def test_a_window_that_cannot_take_its_snapshot_ends_at_the_deadline(engine, store_path):
    _, socket_path = engine
    with connection.open_writer(store_path, lease_check=lambda: True) as writer:
        store_ref = pinned(store_path, views.store_identity(writer.connection))
    # A writer in exclusive locking mode keeps every other process from reading, so the engine waits on the lock.
    holder = sqlite3.connect(store_path, isolation_level=None)
    try:
        holder.execute("PRAGMA locking_mode=EXCLUSIVE")
        holder.execute("BEGIN EXCLUSIVE")
        holder.execute("UPDATE store_meta SET value = value WHERE key = 'commit_seq'")
        client = read_engine_client.ReadEngineClient(socket_path, **PATIENT)
        client.reopen_store(1)
        started = time.monotonic()
        # 1500 ms less the 200 ms guard reserve and the 500 ms reply grace leaves an 800 ms window.
        reply = ask(client, store_ref, budget_ms=1500, guard_reserve_ms=200)
        waited = time.monotonic() - started
    finally:
        holder.close()
    assert (reply.status, reply.reason) == ("not_served", "deadline")
    assert waited >= 0.75, "the reply is the engine's own, sent while the lock was still held"
    assert ask(client, store_ref).reason == UNREAD, "the engine reads again once the lock is gone"


def test_an_engine_killed_mid_request_falls_back_and_the_supervisor_restarts_it(runtime_dir, release, store, monkeypatch):
    _, pin = store
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "shadow")
    monkeypatch.setenv("EVERMATTER_READ_ENGINE_MEMORY_MB", "256")
    sent = []
    send = read_engine_client._send
    # Observe what reached the engine's socket, so the kill lands while both requests wait on it.
    monkeypatch.setattr(
        read_engine_client,
        "_send",
        lambda sock, body: (send(sock, body), sent.append((threading.current_thread(), json.loads(body)["op"]))),
    )

    async def scenario():
        supervisor = read_engine_supervisor.ReadEngineSupervisor.for_service(
            runtime_dir, release=lambda: (release, None), probe_seconds=0.2, backoff_first=0.05,
        )
        assert supervisor is not None
        supervisor.start()
        try:
            first = await until(lambda: supervisor.state == "healthy" and supervisor.pid)
            # A long handshake wait, so the second request is still in its handshake when the engine dies.
            client = read_engine_client.ReadEngineClient(supervisor.socket_path, retry_after=0, connect_timeout=HANG_SECONDS)
            client.reopen_store(1)
            assert (await asyncio.to_thread(ask, client, pin())).reason == UNREAD

            await asyncio.to_thread(suspend, first)
            sent.clear()
            replies = []
            in_flight = [threading.Thread(target=lambda: replies.append(ask(client, pin()))) for _ in range(2)]
            for thread in in_flight:
                thread.start()
            # One request went out on the pooled connection; the other opened a connection and sent its hello.
            await until(lambda: sorted(op for thread, op in sent if thread in in_flight) == ["hello", "read"])
            os.kill(first, signal.SIGKILL)
            await asyncio.to_thread(lambda: [thread.join(HANG_SECONDS) for thread in in_flight])
            assert [(reply.status, reply.reason) for reply in replies] == [("fallback", "engine_exit")] * 2

            second = await until(lambda: supervisor.state == "healthy" and supervisor.pid != first and supervisor.pid)
            status = supervisor.status()
            assert status["restarts"] == 1
            assert status["last_exit"] == {"reason": "exited", "returncode": -signal.SIGKILL}
            assert status["engine"]["pid"] == second
            # The restarted engine starts closed; the client's handshake brings it back to the worker's grant.
            assert (await asyncio.to_thread(ask, client, pin())).reason == UNREAD
        finally:
            await supervisor.stop()
        assert supervisor.pid is None
        assert not await asyncio.to_thread(alive, second)

    asyncio.run(scenario())


def test_the_worker_starts_and_stops_beside_the_engine_without_touching_it(runtime_dir, release, monkeypatch):
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "on")
    monkeypatch.setenv("EVERMATTER_READ_ENGINE_MEMORY_MB", "256")
    # Children that earlier tests left to this process are not the runtime's, as in the service manager tests.
    unrelated = frozenset(service_manager._descendants())

    async def scenario():
        supervisor = read_engine_supervisor.ReadEngineSupervisor.for_service(runtime_dir, release=lambda: (release, None))
        runtime = service_manager.WorkerRuntime(runtime_dir / "worker.sock", host="127.0.0.1", port=1)
        runtime.read_engine_socket = supervisor.socket_path
        runtime.outside_worker.register(supervisor)
        runtime.outside_worker.register(Unrelated(unrelated))
        # The service starts both at once: the engine is forked by the time the worker's spawn checks the tree.
        supervisor.start()
        await asyncio.sleep(0)
        try:
            await runtime._spawn([sys.executable, "-c", "import time; time.sleep(60)"])
            engine_pid = await until(lambda: supervisor.state == "healthy" and supervisor.pid)
            # The worker's stop signals and proves the exit of the worker's tree; the engine is not in it.
            await runtime.stop(timeout=5)
            assert supervisor.pid == engine_pid and supervisor.state == "healthy"
            environment = runtime._owned_child_environment(None)
            assert environment[read_engine_client.SOCKET_ENV] == str(supervisor.socket_path)
        finally:
            await supervisor.stop()

    asyncio.run(scenario())


class Unrelated:
    """A provider of processes that earlier tests left to this process: not the runtime's, so not its proof's."""

    def __init__(self, pids: frozenset[int]):
        self.pids = pids

    def outside_worker(self) -> frozenset[int]:
        return self.pids

    @contextlib.contextmanager
    def hold_outside_worker(self):
        yield self.pids


def suspend(pid: int) -> None:
    """Stop the engine and wait until every thread has stopped.

    kill() only queues SIGSTOP; on a busy host an engine thread still in user mode can serve one more request.
    """
    os.kill(pid, signal.SIGSTOP)
    deadline = time.monotonic() + HANG_SECONDS
    while not all(_thread_state(task) in ("T", "t", None) for task in Path(f"/proc/{pid}/task").iterdir()):
        assert time.monotonic() < deadline, "the engine did not stop"
        time.sleep(0.005)


def _thread_state(task: Path) -> str | None:
    try:
        stat = (task / "stat").read_text()
    except FileNotFoundError:  # the thread ended
        return None
    # The command name may hold spaces and parentheses; the state follows its closing parenthesis.
    return stat[stat.rindex(")") + 2]


async def until(condition, timeout: float = HANG_SECONDS):
    deadline = time.monotonic() + timeout
    while not (value := condition()):
        assert time.monotonic() < deadline, "the condition did not hold in time"
        await asyncio.sleep(0.02)
    return value


def alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()[0]
    except OSError:
        return False
    return state not in {b"Z", b"X"}
