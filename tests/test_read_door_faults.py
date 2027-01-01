"""The read door beside an engine, a machine or a clock that fails.

A stand-in engine speaks the real wire to the real client here. ``native/test_read_door_faults.py`` has the real processes.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import errno
import json
import os
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_read_door_on import MOMENT, REPLY, WRONG, mcp, on  # noqa: F401

from evermatter import (
    access,
    read_door,
    read_door_control,
    read_door_process,
    read_door_shadow,
    read_engine_client,
    read_engine_supervisor,
    save_protocol,
)
from evermatter.read_engine_client import ReadEngineClient

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

#: Longer than any step takes on a busy machine, so that only a hang meets it.
PATIENT_MS = 30_000


def framed(value: dict, *, announced: int = 0) -> bytes:
    """One frame, whose length says ``announced`` bytes more than there are."""
    body = json.dumps(value).encode()
    return struct.pack(">I", len(body) + announced) + body


class Engine:
    """An engine that answers each read with the page that was asked for, or first as ``script`` says: what to send for
    the right answer, and whether to hang up then."""

    def __init__(self, *script) -> None:
        self._script = list(script)
        self.path = Path("engine.sock")  # a socket's path must be short, so the test runs in its own folder
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(str(self.path))
        self._listener.listen()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        with sock, contextlib.suppress(read_engine_client.EngineFailure, OSError):
            while True:
                asked = read_engine_client._receive(sock, time.monotonic() + 60)
                if asked["op"] == "hello":
                    sock.sendall(framed({"id": "hello", "status": "ok", "v": 1, "engine": {"version": "1.0.0"}}))
                    continue
                right = {"id": asked["id"], "status": "served", "reply": asked["args"]}
                says, hangs_up = self._script.pop(0) if self._script else (framed, False)
                sock.sendall(says(right))
                if hangs_up:
                    return

    def close(self) -> None:
        self._listener.close()


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with contextlib.ExitStack() as held:
        yield lambda *script: held.enter_context(contextlib.closing(Engine(*script)))


def asks(client: ReadEngineClient, page: str, *, wait_ms: int = PATIENT_MS, **more) -> read_engine_client.EngineReply:
    return client.request("read", {"page": page, **more}, principal={}, budget_ms=wait_ms, wait_ms=wait_ms,
                          guard_reserve_ms=0, store={})


ANOTHER = {"id": "r0-0", "status": "served", "reply": {"page": "another caller's"}}


@pytest.mark.parametrize(("says", "hangs_up", "first", "second"), [
    (lambda right: b"", True, "engine_exit", None),
    (lambda right: framed(right)[:2], True, "engine_exit", None),
    (lambda right: framed(right)[:-5], True, "engine_exit", None),
    (lambda right: framed(right, announced=9), False, "engine_timeout", None),
    (lambda right: framed(right, announced=-9), False, "engine_protocol", None),
    (lambda right: framed(ANOTHER), False, "engine_protocol", None),
    (lambda right: framed(right) + framed(ANOTHER), False, None, "engine_protocol"),
    (framed, True, None, "engine_exit"),
], ids=["ends before a reply", "ends in the length", "ends in the reply", "sends less than it announced",
        "sends more than it announced", "answers another request", "goes on after its reply", "ends after its reply"])
def test_a_broken_reply_reaches_nobody_and_the_reads_after_it_get_their_own(engine, says, hangs_up, first, second):
    """Catches a cut reply that is taken as whole, a reply that reaches the caller of the next read over the same
    connection, and a client that never gets an answer again after one of them."""
    client = ReadEngineClient(engine((says, hangs_up)).path, grants=False, connect_timeout=30, retry_after=0)
    for page, reason in (("first", first), ("second", second), ("third", None)):
        got = asks(client, page, wait_ms=500 if reason == "engine_timeout" else PATIENT_MS)
        assert (got.reason, got.reply) == (reason, None if reason else {"page": page})


@pytest.mark.parametrize("name", ["turn", "anchor", "session"])
def test_a_text_that_utf8_cannot_carry_goes_to_python_and_leaves_no_connection_behind(engine, name):
    """Catches a request with half of a surrogate pair whose connection is neither closed nor given back, and one that
    rests the engine for every other caller."""
    client = ReadEngineClient(engine().path, grants=False, connect_timeout=30, retry_after=600)
    assert asks(client, "first").served
    [held] = client._idle
    got = asks(client, "second", **{name: "\ud800"})
    assert (got.status, got.reason, held.sock.fileno(), client._idle) == ("fallback", "bad_frame", -1, [])
    assert asks(client, "third").served


@pytest.mark.parametrize(("question", "answered_by"), [("may_write", "_permission"), ("confirm", "_confirmed")])
def test_a_later_message_of_a_save_that_cannot_be_sent_leaves_the_save_open_and_the_engine_in_use(
    engine, monkeypatch, question, answered_by,
):
    """Catches half of a surrogate pair in a second or third message of a save that ends the request with an error, that
    counts as a refused or a made save, or that rests the engine for every other caller."""
    client = save_protocol.SaveClient(
        engine((framed, False), (lambda right: framed({"id": right["id"], "op": question}), False)).path,
        grants=False, connect_timeout=30, retry_after=600)
    assert asks(client, "first").served
    monkeypatch.setattr(save_protocol, answered_by, lambda *_: {"op": question, "id": "s", "allowed": [], "text": "\ud800"})
    given = save_protocol.Given(**dict.fromkeys(field.name for field in dataclasses.fields(save_protocol.Given)))
    got = client.save("remember", {}, token="t", principal={}, given=given, budget_ms=PATIENT_MS, store={})
    assert (got.status, got.reason) == (save_protocol.UNSETTLED, "bad_frame")
    assert asks(client, "second").served


def test_an_engine_that_stops_reading_ends_a_read_for_lack_of_time(engine):
    """Catches a frame over the socket's buffer whose send waits as long as the read before it could have, and an end that
    counts as no lack of time, so that no rest ever begins."""
    takes_no_more = threading.Event()

    def stops(right):
        takes_no_more.wait(60)
        return b""

    held = engine((framed, False), (stops, True))
    client = ReadEngineClient(held.path, grants=False, connect_timeout=30, retry_after=0)
    assert asks(client, "first", wait_ms=6000).served
    # The engine still works at this read, and takes nothing meanwhile.
    connection = client._idle[0]
    read_engine_client._send(connection.sock, read_engine_client._encoded({"id": "busy", "op": "read", "args": {}}))
    got = asks(client, "second", wait_ms=300, text="x" * (4 << 20))
    takes_no_more.set()
    assert got.reason == "engine_timeout"


def test_a_worker_that_had_no_descriptor_for_a_door_lets_the_next_one_in(tmp_path, monkeypatch):
    """Catches a worker that lets no door in for the rest of its life, because it once had no room for a connection."""
    monkeypatch.chdir(tmp_path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind("control.sock")
        listener.listen()
        refusals = [OSError(errno.EMFILE, "Too many open files")]

        def accept():
            if refusals:
                raise refusals.pop()
            return listener.accept()

        threading.Thread(
            target=read_door_control._accept, daemon=True,
            args=(SimpleNamespace(accept=accept, fileno=listener.fileno), None, lambda: tmp_path)).start()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as door:
            door.settimeout(PATIENT_MS / 1000)
            door.connect("control.sock")
            read_door_control._send(door, {"link": "lease", "release": "another"})
            assert json.loads(door.makefile("rb").readline()) == {"refused": "release"}


@pytest.mark.parametrize(("refusal", "ends"), [
    (OSError(errno.EMFILE, "Too many open files"), "not_ready"),
    (RuntimeError("can't start new thread"), "supervision_failed"),
], ids=["a probe without an answer", "an error that no probe expects"])
def test_an_engine_whose_probe_failed_here_is_still_supervised(tmp_path, monkeypatch, refusal, ends):
    """Catches an engine that nobody starts again before the service itself restarts, while the status goes on naming its
    last state, because the manager once had no room for a socket or a thread."""
    refusals = [refusal]

    def opened(*how):
        if refusals:
            raise refusals.pop()
        return socket.socket(*how)

    monkeypatch.setattr(read_engine_client, "socket", SimpleNamespace(**{**vars(socket), "socket": opened}))
    program = tmp_path / "engine"
    program.write_text("#!/bin/sh\nread line\n")  # it listens on no socket, and ends with its manager
    program.chmod(0o755)

    async def scenario():
        engine = read_engine_supervisor.ReadEngineSupervisor(
            tmp_path / "engine.sock", binary=lambda: program, memory_bytes=1 << 30, ready_seconds=0.3, backoff_first=0.01)
        engine.start()
        try:
            async with asyncio.timeout(60):
                while not engine.restarts and not engine._task.done():
                    await asyncio.sleep(0.01)
            assert not engine._task.done(), engine.status()["summary"]
            assert next(iter(engine.restarts_by_reason)) == ends
        finally:
            await engine.stop()

    asyncio.run(scenario())
    assert refusals == [], "the probe met the refusal"


def supervised(folder: Path, binary, until) -> read_engine_supervisor.ReadEngineSupervisor:
    """A supervisor that ran until ``until`` said so of it, and was stopped."""
    engine = read_engine_supervisor.ReadEngineSupervisor(
        folder / "engine.sock", binary=binary, memory_bytes=1 << 30, ready_seconds=30, backoff_first=0.01)

    async def scenario():
        engine.start()
        try:
            async with asyncio.timeout(60):
                while not until(engine) and not engine._task.done():
                    await asyncio.sleep(0.01)
            assert not engine._task.done(), engine.status()["summary"]
        finally:
            await engine.stop()

    asyncio.run(scenario())
    return engine


@pytest.fixture
def program(tmp_path) -> Path:
    found = tmp_path / "engine"
    found.write_text("#!/bin/sh\nread line\n")
    found.chmod(0o755)
    return found


def test_an_engine_that_nobody_could_watch_is_ended(tmp_path, monkeypatch, program):
    """Catches one more engine, or one more Python server, that is left running after each start without a free thread."""
    started, refusals = [], 3

    class Thread(threading.Thread):
        def start(self):
            nonlocal refusals
            if self.name.endswith("-reaper") and refusals:
                refusals -= 1
                raise RuntimeError("can't start new thread")
            super().start()

    def popen(*how, **more):
        started.append(subprocess.Popen(*how, **more))
        return started[-1]

    monkeypatch.setattr(read_engine_supervisor, "threading", SimpleNamespace(**{**vars(threading), "Thread": Thread}))
    monkeypatch.setattr(read_engine_supervisor, "subprocess", SimpleNamespace(**{**vars(subprocess), "Popen": popen}))
    engine = supervised(tmp_path, lambda: program, lambda engine: engine.process is not None)
    assert engine.restarts_by_reason == {"supervision_failed": 3} and len(started) == 4
    assert all(process.returncode is not None for process in started)


def test_a_release_that_could_not_be_looked_up_once_is_looked_up_again(tmp_path, program):
    """Catches the same end of the supervision when the lookup of the engine's program finds no free descriptor."""
    refusals = [OSError(errno.EMFILE, "Too many open files")]

    def binary():
        if refusals:
            raise refusals.pop()
        return program

    engine = supervised(tmp_path, binary, lambda engine: engine.process is not None)
    assert engine.restarts_by_reason == {"supervision_failed": 1}


@pytest.mark.parametrize("ahead", [-3600, 3600], ids=["written before the read", "ahead of the clock"])
def test_a_wrong_reply_is_found_whatever_time_a_settings_file_has(on, vault, monkeypatch, ahead):  # noqa: F811
    """Catches a clock that was set back, or a file from a machine whose clock is ahead, that hides every wrong reply of the
    door until the clock has caught up: none is counted, named in the log or taken from the callers."""
    rules = access.access_config_path(vault)
    rules.write_text("excluded: []\n", encoding="utf-8")
    at = time.time() + ahead
    os.utime(rules, (at, at))
    monkeypatch.setattr(read_door_shadow, "moment", lambda root: tuple(
        stamp for stamp in MOMENT(root) if stamp[0] == rules.name))

    async def scenario():
        async with on:
            on.engine = lambda attempt: mcp(WRONG)
            assert await on.read(gets=WRONG) == "served"
            found = await on.compared()
            assert found["differs"]["count"] == 1, found["not_compared"]
            assert await on.read(gets=REPLY) == "withdrawn"

    asyncio.run(scenario())


def test_a_read_that_fails_before_it_begins_does_not_run_for_ever(monkeypatch):
    """Catches a door that waits its whole time at its end for a read that nobody runs."""
    door = read_door_process.Door()
    door.routes = read_door.Routes({"read_page": "read_memory"})
    monkeypatch.setattr(read_door_process, "DOOR", door)

    def unreadable(_command):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(read_door_process.Gate, "_moment", staticmethod(unreadable))
    asked = json.dumps({"method": "tools/call", "params": {"name": "read_page"}}).encode()
    scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [
        (read_door.COMPARES_HEADER, read_door.SERVED), (read_door.SAMPLE_HEADER, b"0123456789abcdef")]}

    async def receive():
        return {"type": "http.request", "body": asked, "more_body": False}

    async def send(_message):
        pass

    with contextlib.suppress(OSError):
        asyncio.run(read_door_process.Gate(None)(scope, receive, send))
    assert door.idle()
