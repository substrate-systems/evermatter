"""How a read door ends (design D10): it leaves between two receipts, and what a killed one left half recorded is
counted, so that the vault's next receipt is taken."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import (
    __version__,
    read_door,
    read_door_control,
    read_door_process,
    read_door_serve,
    read_engine_client,
)
from evermatter.cli_ops import OpError
from evermatter.governance import receipts, store
from evermatter.lease_coordinator import start_embedded
from evermatter.read_door_process import FINISH_SECONDS, LEAVE_SECONDS, LOCK_SECONDS, Door
from evermatter.read_door_supervisor import ReadDoorSupervisor
from evermatter.writer_lease import LeaseConfig, LeaseCoordinatorClient

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

#: A door that stops in the middle of its first receipt for as long as it is told.
_DOOR = """
import signal, sys, threading, time
from pathlib import Path
from evermatter import read_door_process as process
from evermatter.governance import receipts

def half_done(point):
    if point == "before_sidecar_commit":
        print("half done", flush=True)
        time.sleep(float(sys.argv[2]))

receipts._crash_point = half_done
process.DOOR.vault = Path(sys.argv[1])
if sys.argv[3] == "signal":
    signal.signal(signal.SIGTERM, process._end_on_a_signal)
threading.Thread(target=process._exit_with_the_manager, daemon=True).start()
receipts.append_event(process.DOOR.vault, event_type="disclosure", payload={"outcomes": []})
time.sleep(600)
"""


#: A door that starts three children where it would connect to its worker, and prints what each of them inherited.
_PARENT = """
import asyncio, json, os, subprocess, sys
from evermatter import read_door_process as process
from evermatter.writer_lease import LeaseConfig

child = [sys.executable, "-I", "-c", "import json, os; print(json.dumps(dict(os.environ)))"]

async def through_asyncio():
    started = await asyncio.create_subprocess_exec(*child, stdout=subprocess.PIPE)
    return (await started.communicate())[0]

def start_children(control):
    found = [subprocess.run(child, stdout=subprocess.PIPE).stdout, asyncio.run(through_asyncio()),
             subprocess.run(child, stdout=subprocess.PIPE, env=dict(os.environ)).stdout]
    print(json.dumps([bool(LeaseConfig.from_env().token), *map(json.loads, found)]), flush=True)

process._connect = start_children
sys.exit(process.main(["--socket", "s", "--runtime-dir", "r", "--host", "127.0.0.1", "--port", "1"]))
"""


def test_a_child_of_the_door_starts_without_the_lease_settings(tmp_path):
    """Catches a program that the door starts and that could take the writer's lease."""
    lease = {"EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host", "EVERMATTER_WRITER_LEASE_URL": "http://127.0.0.1:1",
             "EVERMATTER_WRITER_LEASE_VAULT_ID": "main", "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service",
             "EVERMATTER_WRITER_LEASE_TOKEN": "invented", "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN": "invented"}
    kept = {"EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path), "EVERMATTER_BASE_URL": "http://127.0.0.1:2"}
    door = subprocess.Popen([sys.executable, "-c", _PARENT], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=tmp_path,
                            env={**os.environ, **lease, **kept, read_door.CONTROL_ENV: str(tmp_path / "control")})
    with door:
        holds, *children = json.loads(door.stdout.readline())
        door.wait(timeout=60)  # While its stdin is open: a door whose manager is gone ends with another status.
    assert (door.returncode, holds, len(children)) == (3, True, 3)
    for inherited in children:
        assert not lease.keys() & inherited.keys()
        assert inherited.items() >= kept.items()


def _append(vault: Path) -> int:
    return receipts.append_event(vault, event_type="disclosure", payload={"outcomes": []})["seq"]


def _half_done(vault: Path, end, *, hold: float = 0.5, how: str = "stdin") -> None:
    """Run a door until its first receipt is written and not counted, and then ``end`` it."""
    door = subprocess.Popen(
        [sys.executable, "-c", _DOOR, str(vault), str(hold), how], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert door.stdout.readline() == b"half done\n"
        end(door)
        door.wait(timeout=60)
    finally:
        door.kill()
        door.wait()
        door.stdin.close()
        door.stdout.close()


@pytest.mark.parametrize(("how", "end"), [
    ("stdin", lambda door: door.stdin.close()), ("signal", lambda door: door.terminate())])
def test_a_door_that_ends_in_the_middle_of_a_receipt_finishes_it(vault: Path, how, end) -> None:
    """Catches an end that leaves the receipt written and not counted, which refuses every later one."""
    _half_done(vault, end, how=how)
    assert _append(vault) == 2
    assert receipts.verify_chain(vault)["valid"] is True


def test_the_receipt_of_a_killed_door_is_counted_and_an_open_write_is_left_open(vault: Path) -> None:
    receipts.begin_event(vault, operation="delete", prior="a" * 64, target="b" * 64)
    _half_done(vault, lambda door: door.kill(), hold=600)
    with pytest.raises(receipts.ReceiptError, match="anchor is stale"):
        _append(vault)

    assert receipts.close_exit_gap(vault) is True
    assert receipts.close_exit_gap(vault) is False
    assert _append(vault) == 3
    assert {issue["code"] for issue in receipts.verify_chain(vault)["issues"]} == {"unresolved_intent"}


def _head(vault: Path, change: str = "", *values) -> tuple:
    with closing(sqlite3.connect(store.sidecar_path(vault))) as conn, conn:
        if change:
            conn.execute(f"UPDATE receipts_head SET {change}", values)
        return conn.execute("SELECT durable_seq, durable_hash, observed_seq, observed_hash FROM receipts_head").fetchone()


def _tear(vault: Path) -> None:
    month = next(receipts._events_root(vault).glob("*/*.jsonl"))
    month.write_bytes(month.read_bytes()[:-10])


@pytest.mark.parametrize("found", ["two lines", "a durable line", "a line of another chain", "a lost durable head",
                                   "a torn line", "a changed line"])
def test_no_other_line_past_the_head_is_counted(vault: Path, found: str) -> None:
    """Catches a repair that hides what no killed door can leave."""
    receipts.begin_event(vault, operation="delete", prior="a" * 64, target="b" * 64)
    _append(vault)
    durable, durable_hash, seq, last = _head(vault)
    if found == "a durable line":
        receipts.begin_event(vault, operation="delete", prior="c" * 64, target="d" * 64)
        _head(vault, "durable_seq = ?, durable_hash = ?, observed_seq = ?, observed_hash = ?", durable, durable_hash, seq, last)
    else:
        for _ in range(2 if found == "two lines" else 1):
            _append(vault)
        _head(vault, "observed_seq = ?, observed_hash = ?", seq, "f" * 64 if found == "a line of another chain" else last)
    if found == "a lost durable head":
        _head(vault, "durable_hash = ?", "f" * 64)
    if found == "a torn line":
        _tear(vault)
    if found == "a changed line":
        month = next(receipts._events_root(vault).glob("*/*.jsonl"))
        month.write_bytes(month.read_bytes().replace(b'"seq":2', b'"seq":7'))
    before = _head(vault)

    try:
        assert receipts.close_exit_gap(vault) is False
    except receipts.ReceiptError:
        assert found == "a torn line"
    assert _head(vault) == before
    with pytest.raises(receipts.ReceiptError):
        _append(vault)


@pytest.mark.parametrize(("last", "checks"), [({"goodbye": True}, 1), ({"oldest_window": None}, 2)])
def test_the_worker_checks_the_receipts_unless_the_door_said_goodbye(vault: Path, monkeypatch, last, checks) -> None:
    """Catches a killed door's receipt that no worker looks at, neither when its link ends nor when the next begins."""
    checked = []
    monkeypatch.setattr(receipts, "close_exit_gap", lambda root: checked.append(root))
    door, worker = socket.socketpair()
    serving = threading.Thread(
        target=read_door_control._serve, args=(worker, SimpleNamespace(door_lease=lambda _slots: None), lambda: vault))
    serving.start()
    with door, door.makefile("rb") as lines:
        read_door_control._send(door, {"link": "lease", "release": __version__})
        assert json.loads(lines.readline()) == {"release": __version__}
        read_door_control._send(door, {"oldest_window": None})
        assert json.loads(lines.readline())["lease"] is None
        assert checked == [vault], "the next door is let in only after the check"
        read_door_control._send(door, last)
    serving.join(timeout=60)
    assert checked == [vault] * checks


@pytest.mark.parametrize(("slow", "said"), [
    (None, []),
    ("door_lease", ["event=read_door_lease_slow door_lease=1.50s last_lease=0.00s report=0.00s open_store=0.00s"]),
    ("end", ["event=read_door_lease_slow door_lease=0.00s last_lease=1.50s report=0.00s open_store=0.00s"]),
    ("report", ["event=read_door_lease_slow door_lease=0.00s last_lease=0.00s report=1.50s open_store=0.00s"]),
    ("open_store", ["event=read_door_lease_slow door_lease=0.00s last_lease=0.00s report=0.00s open_store=1.50s"]),
])
def test_a_slow_renewal_says_which_step_took_the_time(vault: Path, monkeypatch, caplog, slow, said) -> None:
    """Catches a worker that keeps its door waiting and leaves nothing that tells what held it."""
    clock, renewals = [0.0], []

    def step(name):
        # The second renewal alone is slow: the first one has no earlier lease to end.
        if name == slow and len(renewals) == 2:
            clock[0] += 1.5

    def door_lease(_slots):
        renewals.append(1)
        step("door_lease")
        return SimpleNamespace(lease=None, end=lambda: step("end"), report=lambda _oldest: step("report"))

    monkeypatch.setattr(read_door_control, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(read_engine_client, "open_store", lambda: step("open_store"))
    monkeypatch.setattr(receipts, "close_exit_gap", lambda _root: None)
    door, worker = socket.socketpair()
    with caplog.at_level("INFO", logger=read_door_control.log.name):
        serving = threading.Thread(
            target=read_door_control._serve, args=(worker, SimpleNamespace(door_lease=door_lease), lambda: vault))
        serving.start()
        with door, door.makefile("rb") as lines:
            read_door_control._send(door, {"link": "lease", "release": __version__})
            for _ in range(2):
                read_door_control._send(door, {"oldest_window": 7.0})
            read_door_control._send(door, {"goodbye": True})
            assert len(lines.readlines()) == 3
        serving.join(timeout=60)
    assert [record.getMessage() for record in caplog.records if record.name == read_door_control.log.name] == said


def test_a_door_that_ends_takes_no_new_request_and_waits_for_the_one_that_runs() -> None:
    door = Door()
    door.routes = SimpleNamespace(command=lambda _scope, _body: "read_memory")
    assert door.takes(read_door.Attempt(), {}, b"", compares=True) and not door.idle()
    door.close()
    assert not door.takes(read_door.Attempt(), {}, b"", compares=True) and not door.idle()
    door.finished(SimpleNamespace(served=False, reason="late"), taken=True)
    assert door.idle()
    assert (read_door.budget_ms("read_memory") + read_door.SILENCE_MS) / 1000 <= FINISH_SECONDS < LEAVE_SECONDS - LOCK_SECONDS


class _Left(BaseException):
    """Stands for the end of the process."""


@pytest.fixture
def ends(monkeypatch):
    """End a door beside a worker that takes its records only ``after`` some seconds, or never. How many of them are
    left then, and how long the end took. The records are more than the socket holds."""
    door_end, worker_end = socket.socketpair()
    for end, option in ((door_end, socket.SO_SNDBUF), (worker_end, socket.SO_RCVBUF)):
        end.setsockopt(socket.SOL_SOCKET, option, 4096)
    link = object.__new__(read_door_control.Link)
    link._queue, link.dropped, link._intents_sock = queue.Queue(read_door_control.QUEUE), 0, door_end
    link.goodbye = lambda: None
    left = []

    def leaves(_status):
        left.append(link._queue.unfinished_tasks)
        raise _Left

    monkeypatch.setattr(read_door_process.os, "_exit", leaves)
    monkeypatch.setattr(read_door_process, "_AWAITED", threading.Event())
    monkeypatch.setattr(read_door_process, "DOOR", door := Door())
    door.link = link

    def sends():
        with suppress(OSError):
            link._send_intents()

    def takes(after):
        time.sleep(after)
        with suppress(OSError):
            while worker_end.recv(65536):
                pass

    def end(status, after):
        threading.Thread(target=sends, daemon=True).start()
        link.record([{"kind": "call", "row": "x" * 2000}] * 40)
        if after is not None:
            threading.Thread(target=takes, args=(after,), daemon=True).start()
        started = time.monotonic()
        with pytest.raises(_Left):
            read_door_process._end(status)
        assert link.dropped == 0
        return left[0], time.monotonic() - started

    end.worker = worker_end
    yield end
    worker_end.close()  # first, so that a send that still waits ends
    door_end.close()


@pytest.mark.parametrize(("status", "after", "all_taken"), [
    (0, 0.2, True), (0, 3, False), (read_door.WORKER_SLOW, 3, True),
], ids=["a busy moment", "its manager waits no longer", "a worker that was busy for long"])
def test_a_door_that_ends_hands_over_the_rows_of_the_replies_that_have_left(ends, status, after, all_taken) -> None:
    """Catches a reply that a caller got and that no row tells of, because the door ended while its worker was busy; and an
    end that its manager cuts off, so that the door dies without its goodbye."""
    left, took = ends(status, after)
    assert (left == 0) is all_taken
    assert took < LEAVE_SECONDS or status == read_door.WORKER_SLOW


@pytest.mark.parametrize("change", ["the worker is gone", "the manager waits"])
def test_a_door_whose_rows_nobody_takes_does_not_wait_for_long(ends, monkeypatch, change) -> None:
    """Catches a door that keeps the next one out, or its manager waiting, for rows that no worker takes."""
    def changes():
        if change == "the worker is gone":
            ends.worker.close()
        else:
            read_door_process._AWAITED.set()

    timer = threading.Timer(0.3, changes)
    timer.start()
    left, took = ends(read_door.WORKER_SLOW, None)
    timer.join()
    assert left > 0 and took < read_door_process.BUSY_SECONDS / 2


class _Worker:
    """A worker's end of a door's links that answers a lease as ``renewals`` says, and marks as ``asked`` says: None
    for a question that it leaves open."""

    def __init__(self, renewals=(), asked=()) -> None:
        # A socket's path must be short, so the test runs in its own folder.
        self.path, self._renewals, self._asked = Path("door.sock"), iter(renewals), iter(asked)
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(str(self.path))
        self._listener.listen()
        self._open: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self._listener.accept()
            except OSError:
                return
            self._open.append(sock)
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        with sock.makefile("rb") as lines:
            link = json.loads(lines.readline())["link"]
            read_door_control._send(sock, {"release": __version__})
            for _ in lines if link != "intents" else ():
                answer = next(self._renewals if link == "lease" else self._asked, "gone")
                if answer == "gone":
                    sock.shutdown(socket.SHUT_RDWR)
                    return
                if answer is not None:
                    read_door_control._send(sock, answer)

    def close(self) -> None:
        for sock in (self._listener, *self._open):
            sock.close()


@pytest.mark.parametrize(("renewals", "status"), [((None,), read_door.WORKER_SLOW), ((), 0)], ids=["busy", "gone"])
def test_a_door_tells_a_busy_worker_from_one_that_is_gone(tmp_path, monkeypatch, renewals, status) -> None:
    """Catches a status that hides a machine too busy for the door behind the ordinary end of a worker."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(read_door_control, "RENEWAL_SECONDS", 0.5)
    ended: list[int] = []
    done = threading.Event()
    with closing(_Worker(renewals)) as worker:
        link = read_door_control.Link(worker.path, oldest_window=lambda: None)
        link.start(lambda found: (ended.append(found), done.set()))
        assert done.wait(30)
    assert ended[0] == status and link.lease is None


def test_a_door_that_nobody_asks_stays_warm(monkeypatch) -> None:
    """Catches a door whose memory the machine put away while nobody asked, so that the next read comes too late, and one
    that rehearses beside its callers or stops after a rehearsal that failed."""
    monkeypatch.setattr(read_door_process, "IDLE_SECONDS", 2.0)
    monkeypatch.setattr(read_door_process, "WAIT_SECONDS", 0.01)
    door, rehearsed = Door(), []

    def again() -> None:
        rehearsed.append(time.monotonic())
        raise RuntimeError("no engine")

    monkeypatch.setattr(read_door_serve, "rehearse_again", again)
    warm = threading.Thread(target=door.stay_warm, daemon=True)
    warm.start()
    until = time.monotonic() + 3
    while time.monotonic() < until:
        door.window_opened(1.0)
        door.window_closed(1.0)
        time.sleep(0.05)
    assert rehearsed == []
    until = time.monotonic() + 60
    while len(rehearsed) < 2 and time.monotonic() < until:
        time.sleep(0.05)
    door.close()
    warm.join(60)
    assert len(rehearsed) >= 2 and not warm.is_alive()


def test_a_late_renewal_ends_what_a_recall_is_served_from_and_not_the_door(tmp_path, monkeypatch) -> None:
    """Catches a door that ends, and starts for a long time, because its worker stood still for seconds, and a recall
    that is served meanwhile from what the worker said long ago."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(read_door_control, "RENEW_SECONDS", 0.1)
    monkeypatch.setattr(read_door_control, "REPLY_SECONDS", 0.9)
    ended: list[int] = []
    with closing(_Worker([{"lease": [2, time.monotonic() + 60, 7], "state": 4}, None])) as worker:
        link = read_door_control.Link(worker.path, oldest_window=lambda: None)
        assert link.state is None
        link.start(ended.append)
        for wanted in (4, None):
            until = time.monotonic() + 30
            while link.state != wanted and time.monotonic() < until:
                time.sleep(0.01)
            assert link.state == wanted
        assert link.lease is not None and ended == []


def test_one_slow_answer_does_not_cost_the_next_reads_their_marks(tmp_path, monkeypatch) -> None:
    """Catches a link that stays dead after one question: every later read that the door hands back would then count as
    a governance difference."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(read_door_control, "REPLY_SECONDS", 0.5)
    with closing(_Worker(asked=[{"marks": ["a"]}, None, {"marks": ["b"]}])) as worker:
        link = read_door_control.Link(worker.path, oldest_window=lambda: None)
        assert [link.marks("1"), link.marks("2"), link.marks("3")] == [["a"], None, ["b"]]


def test_the_status_counts_each_restart_of_a_door_by_its_reason(tmp_path) -> None:
    ends = iter([read_door.WORKER_SLOW, 0, read_door.WORKER_SLOW])
    advertised = []

    async def scenario() -> dict:
        door = ReadDoorSupervisor(
            tmp_path, python=lambda: sys.executable, environment=lambda: dict(os.environ), memory_bytes=1,
            command=lambda python: [python, "-c", f"raise SystemExit({next(ends, 0)})"],
            advertise=lambda *routes: advertised.append(routes), backoff_first=0.01, backoff_max=0.01)
        door.start()
        try:
            async with asyncio.timeout(50):
                while door.restarts < 3:
                    await asyncio.sleep(0.01)
            return door.status()
        finally:
            await door.stop()

    found = asyncio.run(scenario())
    assert found["restarts_by_reason"] == {"worker_slow": 2, "exited": 1}
    assert found["last_exit"] == {"reason": "worker_slow", "returncode": read_door.WORKER_SLOW}
    assert set(advertised) == {(None,)}, "the ingress sends such a door nothing"


@pytest.mark.parametrize(("says", "offered"), [({}, False), ({"keeps_samples": True}, True)], ids=["earlier", "this one"])
def test_a_door_of_an_earlier_release_is_offered_no_read_to_serve(tmp_path, says, offered) -> None:
    """Catches a worker that went back to a release whose door keeps no served reply: a wrong one would go on unseen."""
    advertised = []
    door = ReadDoorSupervisor(
        tmp_path, python=lambda: sys.executable, environment=dict, memory_bytes=1, command=lambda python: [python],
        advertise=lambda *routes: advertised.append(routes))
    asks = read_door.Routes({"read_page": "read_memory"})
    door._answered({"release": "1.0.0", "waiting": None, "routes": asks.as_json(), "shadowed": asks.as_json(), **says})
    assert advertised == [(asks if offered else None, asks, "1.0.0")], "the copies beside the worker go on"
    assert door.reason == (None if offered else "door_keeps_no_samples")
    door._answered({"release": "1.0.0", "waiting": None, "routes": read_door.Routes().as_json(), "shadowed": None})
    assert door.reason is None, "with no command on there is nothing to compare"


def test_the_worker_asks_the_coordinator_for_a_door_that_holds_no_credential(tmp_path, monkeypatch):
    """Catches a door that needs the writer's credential to read a collection, one that is told an older owner, and one
    that cannot say whether the coordinator refused or was away."""
    door = threading.current_thread()
    monkeypatch.setattr(read_door, "in_door", lambda: threading.current_thread() is door)
    monkeypatch.setenv(read_door.CONTROL_ENV, str(tmp_path / "control"))

    def client(token: str | None) -> LeaseCoordinatorClient:
        return LeaseCoordinatorClient(LeaseConfig(url=coordinator.url, vault_id="main", replica_id="r", token=token))

    with closing(start_embedded(tmp_path / "leases.sqlite", bearer_token="right", operator_token=None)) as coordinator:
        manager = SimpleNamespace(client=client("right"))
        with monkeypatch.context() as worker:
            worker.setattr(read_door, "in_door", lambda: False)
            read_door_control.listen(manager, lambda: tmp_path)
        link = object.__new__(read_door_control.Link)
        link._path, link._asks = tmp_path / "control", threading.local()
        monkeypatch.setattr(read_door, "_coordinator", link.coordinator)

        asks = client(None)
        assert asks.status().holder is None
        with ThreadPoolExecutor(1) as elsewhere:
            assert elsewhere.submit(lambda: manager.client.acquire()).result().granted
        assert asks.status().holder == "r"
        with pytest.raises(RuntimeError, match="nothing but its status"):
            asks.acquire()

        link._asks.sock.shutdown(socket.SHUT_RDWR)  # as after a worker that closed an idle link
        assert asks.status().holder == "r"
        manager.client = client("wrong")
        with pytest.raises(OpError) as refused:
            asks.status()
        assert read_door_serve.fault(refused.value) == "coordinator_refused"
        manager.client = client("right")
        assert asks.status().holder == "r"
    with pytest.raises(OpError) as away:
        asks.status()
    assert read_door_serve.fault(away.value) == "coordinator_unavailable"
    link._asks.sock.close()
