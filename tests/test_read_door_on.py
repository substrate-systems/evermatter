"""A command that is ``on`` in the real ingress: when the door that answers it rests (design D10).

The ingress, the door's gate and the worker's marks are the shipped ones, in one process. Stand-ins answer for the
engine and for the worker. ``native/test_read_door_service.py`` runs all of it in the real service.
"""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import httpx
import pytest
from test_service_ingress import _call, _scope

from evermatter import read_door, read_door_ingress, read_door_supervisor
from evermatter.read_door_ingress import Rest
from evermatter.read_door_process import DOOR, Gate
from evermatter.service_ingress import ServiceIngress

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

PAGE = "Knowledge Base/Notes/Insights/deploy.md"
REPLY = {"path": PAGE, "body": "Ship on Friday", "status": "active"}


def mcp(structured: dict) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {
        "structuredContent": structured, "content": [{"type": "text", "text": json.dumps(structured)}]}}).encode()


class Service:
    """The ingress with a door that is on and a worker behind it. ``engine`` answers in the door, ``worker`` in the
    worker; each returns the reply, or for the engine None after it named a reason."""

    def __init__(self, root):
        self.engine = lambda attempt: mcp(REPLY)
        self.worker = lambda: mcp(REPLY)
        #: The tools that each of the two was asked for, in order.
        self.in_door: list[str] = []
        self.in_worker: list[str] = []
        self.door = read_door_ingress.DoorUpstream(root / "no.sock")
        self.gate = Gate(self._engine)
        self.ingress = ServiceIngress()
        self.ingress.door = self.door

    async def __aenter__(self):
        await self.door._client.aclose()
        self.door._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=lambda *call: self.gate(*call)), base_url="http://localhost", timeout=None)
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=read_door.DoorNoted(self._worker)), base_url="http://worker", timeout=None)
        self.ingress.resume(self._client)
        return self

    async def __aexit__(self, *_):
        await self.door.aclose()
        await self._client.aclose()

    @staticmethod
    async def _answer(asked, receive, send, found, *of) -> bool:
        asked.append(json.loads((await receive())["body"])["params"]["name"])
        body = found(*of)
        if asyncio.iscoroutine(body):
            body = await body
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": body or b""})
        return body is not None

    async def _engine(self, scope, receive, send):
        attempt = read_door.ATTEMPT.get()
        attempt.owners = True
        attempt.served = await self._answer(self.in_door, receive, send, self.engine, attempt)

    async def _worker(self, scope, receive, send):
        await self._answer(self.in_worker, receive, send, self.worker)

    async def read(self, tool: str = "read_page", release: str = "1.0.0") -> str:
        """One request of a caller's: ``served``, or why the worker answered it. The caller gets a whole reply."""
        self.door.advertise(DOOR.routes, None, release)  # as the manager's probe does, once the door answers it again
        before = self.door.status()
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": tool, "arguments": {"page": PAGE}}}).encode()
        sent = await _call(self.ingress, scope=_scope(target="/mcp"), body=body)
        assert b"".join(message.get("body", b"") for message in sent) == mcp(REPLY)
        after = self.door.status()
        if after["served"] > before["served"]:
            return "served"
        return "+".join(why for why, count in after["passes"].items() if count > before["passes"].get(why, 0))


@pytest.fixture
def on(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "read_memory", "query_records": "record_memory"}))
    monkeypatch.setattr(DOOR, "link", None)
    return Service(vault)


async def out_of_time(_attempt=None):
    await asyncio.Event().wait()


@pytest.mark.parametrize(("ends", "rests"), [
    (["deadline", "late"], None),
    (["deadline", "late", "door_silent"], "deadlines"),
    (["budget", "engine_timeout", None, "deadline", "late"], None),
    (["deadline", "args_unported", "deadline", "late"], None),
    (["deadline", "slots", "deadline", "door_unreachable", "late"], "deadlines"),
    (["deadline", "caller_left", "deadline"], None),
    (["memory"], "memory"),
    (["deadline", "late", "deadline", None], "deadlines"),
], ids=["two", "three", "an answer between them", "a refusal between them", "no engine asked between them",
        "a caller who left", "memory", "an answer that began before the rest"])
def test_three_deadlines_in_a_row_or_short_memory_begin_a_rest(ends, rests):
    """Catches a rest that one slow read begins, one that never begins because each second read asks no engine, and one
    that a reply from before it ends."""
    rest = Rest()
    for end in ends:
        rest.ended(end)
    assert (rest.reason, rest.lasts(), rest.lets_in()) == (rests, rests is not None, rests is None)


def test_a_read_waits_for_an_engine_that_is_out_of_time_three_times_and_then_not_again(on, monkeypatch):
    """Catches a slow engine that makes every read of a command wait for the whole limit, and a rest that nobody sees."""
    monkeypatch.setattr(read_door, "BUDGET_MS", 40)
    monkeypatch.setattr(read_door, "SILENCE_MS", 10)

    async def scenario():
        async with on:
            on.engine = out_of_time
            assert [await on.read() for _ in range(3)] == ["door_silent"] * 3
            assert [await on.read() for _ in range(10)] == ["resting"] * 10
            assert on.in_door == ["read_page"] * 3 and on.in_worker == ["read_page"] * 13
            on.engine = lambda attempt: mcp(REPLY)
            assert await on.read("query_records") == "served", "another command is no part of this rest"
            assert await on.read() == "resting"

    asyncio.run(scenario())
    found = on.door.status()
    assert list(found["resting"]) == ["read_memory"] and found["resting"]["read_memory"]["reason"] == "deadlines"
    assert found["passes"] == {"door_silent": 3, "resting": 11}
    lines = {line["reason"]: (line["command"], line["switch"], line["count"], line["timed"]) for line in on.door.handed_back()}
    assert lines["resting"] == ("read_memory", "on", 11, 11), "the worker's time for them counts too"
    said = read_door_supervisor.status(SimpleNamespace(
        read_door=SimpleNamespace(status=lambda: {"summary": "door healthy", "door": None}), ingress=on.ingress))["summary"]
    until = found["resting"]["read_memory"]["until"]
    assert said == ("door healthy; read_memory rests after repeated deadlines: the worker answers it at once, and the first"
                    f" read after {until} tries the door again")


def passes_for(reason):
    def passed(attempt):
        attempt.reason = reason
    return passed


@pytest.mark.parametrize(("engine", "way", "then"), [
    (lambda attempt: mcp(REPLY), "served", "served"),
    (passes_for("args_unported"), "args_unported", "served"),
    (passes_for("deadline"), "deadline", "resting"),
    (passes_for("slots"), "slots", "one more"),
], ids=["in time", "a refusal in time", "late again", "no engine asked"])
def test_after_a_rest_one_read_tries_the_door_and_decides_for_all_others(on, engine, way, then):
    """Catches a rest that only a restart ends, many callers who wait together for an engine that is still out of time,
    and a try that is lost when no engine was asked."""
    async def scenario():
        async with on:
            on.engine = passes_for("deadline")
            for _ in range(3):
                await on.read()
            assert await on.read() == "resting"
            on.door._rests["read_memory"]._until = 0.0  # the rest is over
            during, goes_on = asyncio.Event(), asyncio.Event()

            async def tried(attempt):
                during.set()
                await goes_on.wait()
                return engine(attempt)

            on.engine = tried
            trying = asyncio.create_task(on.read())
            await during.wait()
            assert [await on.read() for _ in range(4)] == ["resting"] * 4, "nobody else waits for the try"
            goes_on.set()
            await trying
            assert on.door.status()["passes"].get(way, 0) or way == "served"
            on.engine = lambda attempt: mcp(REPLY)
            asked = len(on.in_door)
            assert await on.read() == ("served" if then == "one more" else then)
            assert len(on.in_door) == asked + (then != "resting")
            assert bool(on.door.status()["resting"]) is (then == "resting")

    asyncio.run(scenario())


def test_a_caller_who_leaves_during_the_try_leaves_it_to_the_next_read(on):
    """Catches a command that no door ever serves again, because the one read that tried it was cut off."""
    async def scenario():
        async with on:
            on.engine = passes_for("deadline")
            for _ in range(3):
                await on.read()
            on.door._rests["read_memory"]._until = 0.0
            during = asyncio.Event()

            async def tried(attempt):
                during.set()
                await out_of_time()

            on.engine = tried
            trying = asyncio.create_task(on.read())
            await during.wait()
            trying.cancel()
            with pytest.raises(asyncio.CancelledError):
                await trying
            on.engine = lambda attempt: mcp(REPLY)
            assert await on.read() == "served"
            assert on.door.status()["resting"] == {}

    asyncio.run(scenario())


def test_the_door_of_another_release_begins_without_the_rest_of_the_last_one(on):
    async def scenario():
        async with on:
            on.engine = passes_for("late")
            for _ in range(3):
                await on.read()
            assert await on.read() == "resting"
            on.engine = lambda attempt: mcp(REPLY)
            assert await on.read(release="1.1.0") == "served"

    asyncio.run(scenario())
