"""The read door's answer to a recall over REST, against the faults that the second look from outside found.

The first part holds a test for each fault that the repairs of the first look left or brought. The second part holds the
tests for changes to those repairs that every other test let pass.

Run it as its neighbours: ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_recheck_H1.py``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import itertools
import os
import queue
import socket
import sys
import threading
import time
from contextlib import closing, suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
if str(REPOSITORY / "tests") not in sys.path:
    sys.path.insert(0, str(REPOSITORY / "tests"))

from evermatter import (  # noqa: E402
    due_state,
    read_door,
    read_door_control,
    read_door_ingress,
    read_door_process,
    read_door_recall,
    read_door_shadow,
    reporting_detail,
    time_zone_setting,
    working_set,
)
from evermatter.governance import connector_boundary, principal  # noqa: E402


def _beside(name: str):
    """A module of ``tests``, also when a file here bears the same name."""
    found = importlib.util.spec_from_file_location(name.replace("test_", "", 1) + "_beside", REPOSITORY / f"tests/{name}.py")
    module = sys.modules.setdefault(found.name, importlib.util.module_from_spec(found))
    found.loader.exec_module(module)
    return module


beside, serving, judging = map(_beside, ("test_read_door_recall", "test_read_door_serve", "test_read_door_on"))
#: Their fixtures.
ask, built, recall, over_rest = beside.ask, beside.built, beside.recall, beside.over_rest
door, on, recalls = serving.door, judging.on, judging.recalls

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

HOOK = "/api/recall_context"
PACKET = b'{"success": true, "data": {}}'


# -- faults ------------------------------------------------------------------------------------------------------


class ADoor:
    """A door in a thread of its own, so that it goes on while the ingress stands still. It serves the one request that it
    gets, and keeps until when the ingress said that it waits, and when the reply had left."""

    def __init__(self, path) -> None:
        self.asked, self.answers, self.answered = threading.Event(), threading.Event(), threading.Event()
        self.until = self.left_at = 0.0
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(os.fspath(path))
        self._listener.listen()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        with suppress(OSError):
            sock, _ = self._listener.accept()
            with sock, sock.makefile("rb") as lines:
                headers = dict(line.rstrip().lower().split(b": ", 1) for line in iter(lines.readline, b"\r\n") if b": " in line)
                lines.read(int(headers[b"content-length"]))
                self.until = float(headers[read_door.UNTIL_HEADER])
                self.asked.set()
                self.answers.wait(60)
                sock.sendall(b"HTTP/1.1 200 OK\r\ncontent-length: %d\r\n%s: %s\r\n\r\n%s" % (
                    len(PACKET), read_door.OUTCOME_HEADER, read_door.SERVED, PACKET))
                self.left_at = time.monotonic()
                self.answered.set()
                lines.read()

    def close(self) -> None:
        self._listener.close()


def test_a_reply_that_came_while_the_ingress_stood_still_is_the_one_that_the_caller_gets(tmp_path, monkeypatch):
    """Catches one prompt of the hook that stands twice in the ledger, because the ingress stood still for a moment. The door
    answered at once and left its row. The reply waited in the socket, and the ingress that woke up looked at its clock
    first, threw the reply away and had the worker answer the same request."""
    monkeypatch.chdir(tmp_path)  # a socket's path must be short

    async def scenario():
        upstream = read_door_ingress.DoorUpstream(tmp_path / "no.sock")
        await upstream._client.aclose()
        with closing(ADoor("door.sock")) as door:
            upstream._client = read_door_ingress.httpx.AsyncClient(
                transport=read_door_ingress.httpx.AsyncHTTPTransport(uds="door.sock"), base_url="http://localhost", timeout=None)
            upstream.advertise(read_door.Routes(paths={HOOK: read_door.RECALL_REST}))
            offered = asyncio.create_task(upstream.offer(
                {"method": "POST", "path": HOOK}, HOOK.encode(), [(b"content-type", b"application/json")], b"{}"))
            async with asyncio.timeout(60):
                while not door.asked.is_set():
                    await asyncio.sleep(0.001)
            # Nothing else of the ingress runs from here until its wait for the door is over.
            door.answers.set()
            assert door.answered.wait(60)
            time.sleep(max(0, door.until - time.monotonic()) + 0.1)
            assert door.left_at < door.until - read_door.SEND_MS / 1000, "control: the door was in time"
            try:
                return await offered, upstream.status()
            finally:
                await upstream.aclose()

    reply, status = asyncio.run(scenario())
    assert isinstance(reply, read_door_ingress.DoorReply), (reply[0], status["passes"])
    assert reply.body == PACKET and status["served"] == 1 and status["resting"] == {}


def test_two_pages_that_go_one_after_the_other_take_no_recall_from_a_right_engine(on, recalls, monkeypatch):
    """Catches a right engine that loses the command because the person tidies up. Each of its two replies was right when it
    read, and a page that it names went before the worker's answer, both times. The door had let both pages go."""
    gone, kept, last = judging.MOORINGS, judging.FOG, "evermatter://memory/00000000-0000-4000-8000-0000000000c3"
    commits = itertools.count()  # Each look finds a newer store, whichever of the two processes reads first.
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, next(commits)),))
    recalls(judging.mapped(gone, kept, last), judging.mapped(kept, last), judging.mapped(last),
            later=judging.mapped(kept, last), lets_go=(gone, kept, last))
    assert judging.DOOR.status()["withdrawn"] == {}


# -- changes that no other test noticed --------------------------------------------------------------------------


@pytest.mark.parametrize("left_ms", [-1000, read_door.SEND_MS / 2], ids=["too late", "no time to reach the ingress"])
def test_a_late_reply_gives_back_the_vocabulary_that_it_told_nobody(over_rest, monkeypatch, left_ms):
    """Catches new vocabulary that nobody hears of, because a reply that did not leave in time had claimed it, and a reply
    that leaves when it can no longer reach the ingress in time: the worker then answers as well."""
    claimed, given_back = [], []
    monkeypatch.setattr(due_state, "claim", lambda _scope, value, **_: claimed.append(value) or True)
    monkeypatch.setattr(due_state, "release", lambda _scope, value, **_: given_back.append(value))
    over_rest.reply = beside.packet(
        vocabulary_delta=dict(beside.WORDS), budget={"limit_chars": 6000, "used_chars": 1090})
    over_rest.intents = [beside.CLAIM, beside.LOGGED]
    assert over_rest(**beside.HOOK)[0] == "served" and len(claimed) == 1 and not given_back, "control: in time"
    leave = read_door_recall.leave

    def at_the_last_moment(attempt, *what):
        leave(attempt, *what)
        now = time.monotonic()
        attempt.until = now + left_ms / 1000
        monkeypatch.setattr(read_door, "time", SimpleNamespace(monotonic=lambda: now))  # no more time passes

    monkeypatch.setattr(read_door_recall, "leave", at_the_last_moment)
    assert over_rest(**beside.HOOK)[0] == "late"
    assert len(claimed) == 2 and given_back == claimed[1:]


@pytest.mark.parametrize("change", ["the detail of a report", "the time zone", "the text of a rule", "what a connector may show"])
def test_a_change_of_each_other_setting_is_a_change_between_two_reads(vault, tmp_path, monkeypatch, change):
    """Catches a right engine that loses its command because the person changed one of these between two reads: the test of
    the level and of a new rule passes without them."""
    rule, connector = vault / "Knowledge Base/_Governance/rules/invented.yaml", tmp_path / "connector.json"
    rule.parent.mkdir(parents=True, exist_ok=True)
    rule.write_text("ceiling: 0\n", encoding="utf-8")
    connector.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(connector_boundary.CONFIG_ENV, str(connector))
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        before = read_door_shadow.moment(vault)
        assert read_door_shadow.moment(vault) == before, "control: nothing changed"
        if change == "the detail of a report":
            reporting_detail.set_value(vault, sorted(reporting_detail.CHOICES)[-1])
        elif change == "the time zone":
            time_zone_setting.set_zone(vault, "Europe/Lisbon")
        else:
            # Written in its place, so the folder's own time stays.
            (rule if change == "the text of a rule" else connector).write_text("ceiling: 10\n", encoding="utf-8")
        assert read_door_shadow.moved(before, read_door_shadow.moment(vault), None)


def test_a_quoted_line_that_is_longer_than_any_line_is_no_matter_of_a_worker_without_titles():
    """Catches an engine that quotes a whole page for a link, and that a worker which has just started excuses."""
    cold = ([read_door.mark({"kind": read_door.COLD_TITLES})], [])
    words, longest = "linked (out)", working_set.CONNECTION_WHY_MAX_CHARS

    def judged(size: int) -> list[str]:
        line = f"{words}: ".ljust(size, "x")
        worker, engine = (beside.mcp(beside.packet(task_context={
            "state": "ready", "candidates": [beside.lead(0, why)]})) for why in (words, line))
        found = read_door_shadow.compare(worker, engine, cold, recall=True)
        return read_door_shadow.forbidding(found.verdict, found.classes)

    assert judged(longest) == [], "control: the longest line that there is"
    assert judged(longest + 1)


def test_a_row_that_is_on_its_way_to_the_worker_is_not_handed_over_yet():
    """Catches a door that ends in the middle of its last row: the queue is empty, and the worker has half a line."""
    ours, workers = socket.socketpair()
    for end, option in ((ours, socket.SO_SNDBUF), (workers, socket.SO_RCVBUF)):
        end.setsockopt(socket.SOL_SOCKET, option, 4096)
    link = object.__new__(read_door_control.Link)
    link._queue, link.dropped, link._intents_sock = queue.Queue(), 0, ours

    def sends():
        with suppress(OSError):
            link._send_intents()

    with ours, workers:
        threading.Thread(target=sends, daemon=True).start()
        link.record([{"kind": "call", "row": "x" * 500_000}])
        deadline = time.monotonic() + 30
        while not link._queue.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert link._queue.empty() and not link.handed_over()
        got = b""
        while not got.endswith(b"\n"):
            got += workers.recv(65536)
        while not link.handed_over() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert link.handed_over(), "control: the worker has the whole row"


def test_the_manager_does_not_wait_longer_for_a_door_that_waited_for_a_busy_worker(monkeypatch):
    """Catches a door that its manager kills without its goodbye. It waited for a busy worker when the manager asked for its
    end, and began the whole wait of an ordinary end from there. And a door that keeps the next one out for minutes."""
    class Left(BaseException):
        """Stands for the end of the process."""

    def leaves(_status):
        raise Left

    door, awaited = read_door_process.Door(), threading.Event()
    door.link = SimpleNamespace(handed_over=lambda: False, goodbye=lambda: None)
    monkeypatch.setattr(read_door_process, "DOOR", door)
    monkeypatch.setattr(read_door_process, "_AWAITED", awaited)
    monkeypatch.setattr(read_door_process.os, "_exit", leaves)
    asked = []
    timer = threading.Timer(0.3, lambda: (asked.append(time.monotonic()), awaited.set()))
    timer.start()
    with pytest.raises(Left):
        read_door_process._end(read_door.WORKER_SLOW)
    took = time.monotonic() - asked[0]
    timer.join()
    assert took < read_door_process.LEAVE_SECONDS - read_door_process.FINISH_SECONDS + 0.5, took
    assert read_door_process.BUSY_SECONDS <= 30


def test_a_connector_setting_that_changes_while_the_engine_reads_holds_the_reply_back(door, monkeypatch):
    """Catches a reply that was read under what a connector might see before, and leaves after the person changed that."""
    assert door()[0] == "served"
    stamps = iter(range(1000))
    changes = lambda: monkeypatch.setattr(connector_boundary, "release_stamp", lambda _root: next(stamps))  # noqa: E731
    assert door(meanwhile=changes)[::2] == ("configuration_moved", [])
