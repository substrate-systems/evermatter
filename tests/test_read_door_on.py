"""A command that is ``on`` in the real ingress: when the door that answers it rests, and how a sample of what it served
is compared with the worker's replies (design D10).

The ingress, the door's gate and the worker's marks are the shipped ones, in one process. Stand-ins answer for the
engine and for the worker. ``native/test_read_door_service.py`` runs all of it in the real service.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import closing, nullcontext, suppress
from types import SimpleNamespace

import httpcore
import httpx
import pytest
import uvicorn
from fastmcp import FastMCP
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_service_ingress import _scope

from evermatter import (
    command_surface,
    context_catalogue,
    hook_cadence_carrier,
    media_brakes,
    memory_settings,
    read_door,
    read_door_ingress,
    read_door_process,
    read_door_recall,
    read_door_serve,
    read_door_shadow,
    read_door_supervisor,
    recall_canary,
    reply_judge,
    server,
    service_ingress,
    working_set_index,
    write_intake_notice,
)
from evermatter._hooks import evermatter_retrieve_nudge as retrieve_hook
from evermatter.governance import principal
from evermatter.read_door_ingress import Rest
from evermatter.read_door_process import DOOR, Gate
from evermatter.service_ingress import ServiceIngress

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

#: What the door asks itself between two reads. Most tests here say it themselves.
MOMENT = read_door_shadow.moment
PAGE = "Knowledge Base/Notes/Insights/deploy.md"
REPLY = {"path": PAGE, "body": "Ship on Friday", "status": "active"}


def mcp(structured: dict) -> bytes:
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {
        "structuredContent": structured, "content": [{"type": "text", "text": json.dumps(structured)}]}}).encode()


class Service:
    """The ingress with a door that is on and a worker behind it. ``engine`` answers in the door, ``worker`` in the
    worker; each returns the reply, or the status of a refusal, or for the engine None after it named a reason."""

    def __init__(self, root):
        self.engine = lambda attempt: mcp(REPLY)
        self.worker = lambda: mcp(REPLY)
        #: The tools that each of the two was asked for, in order.
        self.in_door: list[str] = []
        self.in_worker: list[str] = []
        #: How many requests the worker had when the last caller got its reply.
        self.asked_by_then = 0
        #: What the door handed the worker to record.
        self.recorded: list[dict] = []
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
    async def _answer(scope, asked, receive, send, found, *of) -> bool:
        body = json.loads((await receive())["body"])
        asked.append(body["params"]["name"] if scope["path"] == "/mcp" else scope["path"])
        body = found(*of)
        if asyncio.iscoroutine(body):
            body = await body
        status, body = (body, None) if isinstance(body, int) else (200, body)
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": body or b""})
        return body is not None

    async def _engine(self, scope, receive, send):
        attempt = read_door.ATTEMPT.get()
        attempt.owners = True
        if scope["path"] != "/mcp":
            attempt.command = read_door.RECALL_REST if scope["path"] == HOOK else read_door.RECORDS_REST
        attempt.served = await self._answer(scope, self.in_door, receive, send, self.engine, attempt)

    async def _worker(self, scope, receive, send):
        await self._answer(scope, self.in_worker, receive, send, self.worker)

    async def read(self, tool: str = "read_page", release: str = "1.0.0", gets: dict | bytes = REPLY, client: str = "a-client",
                   path: str = "/mcp", turn: str = "", headers: tuple[str, ...] = (), asks: object = None) -> str:
        """One request of a caller's: ``served``, or why the worker answered it. The caller gets the whole reply. ``asks``
        is the body of a request over REST that is no recall."""
        door = read_door_process.DOOR
        self.door.advertise(door.routes, door.shadowed, release)  # as the manager's probe does, once the door answers it again
        before = self.door.status()
        over_rest = {"turn": turn} if asks is None else asks
        asked = [{"type": "http.request", "more_body": False, "body": json.dumps(over_rest if path != "/mcp" else {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": tool, "arguments": {"page": PAGE},
                "_meta": {"io.modelcontextprotocol/clientInfo": {"name": client, "version": "1"}}}}).encode()}]
        sent = []

        async def receive():
            return asked.pop() if asked else await asyncio.Event().wait()

        async def send(message):
            sent.append(message)
            self.asked_by_then = len(self.in_worker)

        said = [(b"host", b"service.example"), *((name.encode(), b"1") for name in headers)]
        await self.ingress(_scope(target=path, headers=said), receive, send)
        assert b"".join(message.get("body", b"") for message in sent) == (gets if isinstance(gets, bytes) else mcp(gets))
        assert not [name for name, _ in sent[0]["headers"] if b"internal" in name], "the caller learns nothing of the door"
        after = self.door.status()
        if after["served"] > before["served"]:
            return "served"
        return "+".join(why for why, count in after["passes"].items() if count > before["passes"].get(why, 0))

    async def compared(self, command: str = "read_memory") -> dict:
        """What this release's count says once no comparison runs any more. The next served reply may be compared too."""
        await asyncio.gather(*self.door._copies)
        self.door._next_sample.clear()
        return DOOR.shadow.summary().get(command, {}).get("this_release", {})


@pytest.fixture
def on(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "on")
    monkeypatch.setattr(media_brakes, "short_of_memory", lambda: False)
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: ())
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "read_memory", "query_records": "record_memory"}))
    monkeypatch.setattr(DOOR, "withdrawn", {})
    monkeypatch.setattr(DOOR, "_unkept", set())
    monkeypatch.setattr(DOOR, "_compares", True)
    service = Service(vault)
    monkeypatch.setattr(DOOR, "link", SimpleNamespace(marks=read_door.marks_of, record=service.recorded.extend, dropped=0))
    with closing(read_door_shadow.Shadow(vault)) as store:
        monkeypatch.setattr(DOOR, "shadow", store)
        yield service


@pytest.fixture(params=read_door.COMMANDS)
def command(on, request, monkeypatch):
    """Each command that a door can serve, as the only one that is on. Its tool has the command's own name here, also at
    the next door."""
    for name in read_door.COMMANDS:
        monkeypatch.setenv(f"EVERMATTER_READ_DOOR_{name.upper()}", "on" if name == request.param else "off")
    monkeypatch.setattr(read_door_serve, "routes", lambda _held_over=(): read_door.Routes({request.param: request.param}))
    monkeypatch.setattr(DOOR, "routes", read_door_serve.routes())
    return request.param


async def out_of_time(_attempt=None):
    await asyncio.Event().wait()


@pytest.mark.parametrize(("ends", "rests"), [
    (["deadline", "late"], None),
    (["deadline", "late", "door_silent"], "deadlines"),
    (["budget", "engine_timeout", None, "deadline", "late"], None),
    (["deadline", "args_unported", "deadline", "late"], None),
    (["deadline", "slots", "deadline", "door_unreachable", "late"], "deadlines"),
    (["deadline", "full_list", "late", "saves_unknown", "gate_closed", "engine_off", "no_lease", "late"], "deadlines"),
    (["deadline", "search_more_unported", "deadline", "people_store", "late"], "deadlines"),
    (["memory"], "memory"),
    (["deadline", "late", "deadline", None], "deadlines"),
], ids=["two", "three", "an answer between them", "a refusal between them", "no engine asked between them",
        "handed back before the engine between them", "a search the door hands back between them", "memory", "an answer that began before the rest"])
def test_three_deadlines_in_a_row_or_short_memory_begin_a_rest(ends, rests):
    """Catches a rest that one slow read begins, one that never begins because each second read asks no engine, and one
    that a reply from before it ends."""
    rest = Rest()
    for end in ends:
        rest.ended(end)
    assert (rest.reason, rest.lasts(), rest.lets_in()) == (rests, rests is not None, rests is None)


def test_a_late_read_that_is_taken_back_leaves_the_late_reads_after_an_answer():
    """Catches a caller without a login whose refusal comes late, and then ends the rest that the reads of others began."""
    rest = Rest()
    strangers = rest.ended("deadline")
    assert rest.ended(None) is None
    for _ in range(3):
        rest.ended("deadline")
    rest.not_let_in(strangers)
    assert (rest.reason, rest.lasts()) == ("deadlines", True)
    assert rest.ended("deadline") is None, "a read that ends during a rest counts in no row"


@pytest.mark.parametrize("breaks", [False, True])
def test_a_tool_that_fails_after_the_release_leaves_the_read_to_the_worker(breaks):
    """Catches an error that the caller gets as the answer. The flow has said by then that it served the read, and MCP sends
    the error with the status 200."""
    tools, claims = FastMCP("a service"), []

    @tools.tool
    def read_page(page: str) -> dict:
        attempt = read_door.ATTEMPT.get()
        attempt.served = True
        attempt.taken.append(lambda: claims.append("given back"))
        if breaks:
            raise RuntimeError("no room for the notice")
        return {**REPLY, "path": page, "error_count": 0, "body": 'It says {"isError": true, "error": {}}.',
                "rows": [{"values": {"tool": "lathe", "error": {"code": "BELT_SLIPPED"}, "isError": True}}]}

    async def scenario():
        app = tools.http_app(stateless_http=True, json_response=True)
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "read_page", "arguments": {"page": PAGE}}}).encode()
        scope = _scope(target="/mcp", headers=[
            (b"host", b"localhost"), (b"content-type", b"application/json"),
            (b"accept", b"application/json, text/event-stream"), (b"content-length", str(len(body)).encode())])
        attempt = read_door.Attempt(started=time.monotonic() + 60)
        async with app.router.lifespan_context(app):
            reply = await Gate(app)._attempt(attempt, scope, body, asyncio.Event().wait)
        return attempt, reply

    attempt, reply = asyncio.run(scenario())
    assert reply[0]["status"] == 200, "control: the status alone does not tell"
    assert (attempt.served, attempt.reason) == ((False, "reply_failed") if breaks else (True, attempt.reason))
    assert claims == (["given back"] if breaks else [])


@pytest.mark.parametrize("in_the_door", [True, False])
def test_the_door_notes_a_call_where_it_runs_and_the_worker_beside_it(in_the_door, monkeypatch):
    """Catches a read that waits for another thread's turn four times to note what the worker records later. The worker
    itself writes these records, so there they stay off the thread that all requests share."""
    here, where = threading.current_thread(), []

    def noted(*_args, **_kwargs):
        where.append(threading.current_thread() is here)

    monkeypatch.setattr(command_surface, "_emit_tool_diagnostics", noted)
    monkeypatch.setattr(server, "_record_ledger_row", noted)
    call = SimpleNamespace(message={"params": {"name": "read_page", "arguments": {"page": PAGE}}})

    async def answer(_context):
        return REPLY

    attempt = read_door.Attempt() if in_the_door else None
    token = read_door.ATTEMPT.set(attempt)
    try:
        assert asyncio.run(server.CallTraceMiddleware().on_call_tool(call, answer)) == REPLY
    finally:
        read_door.ATTEMPT.reset(token)
    assert where == [in_the_door] * 4, "the start, the end, the counter of calls and the ledger's row"
    assert attempt is None or list(attempt.timings) == ["sign_in", "trace", "back"]


@pytest.mark.parametrize(("comes", "waits", "ends"), [
    ("before the copy", 30, ["caller", "its end", "copy", "kept"]),
    ("before the comparison", 30, ["copy", "caller", "its end", "kept"]),
    ("before the copy", 0.01, ["caller", "copy", "kept", "its end"]),
], ids=["the copy waits", "the comparison waits", "neither waits for ever"])
def test_a_copy_and_its_comparison_wait_while_the_door_serves_a_caller(on, monkeypatch, comes, waits, ends):
    """Catches a caller's read that takes longer because the door reads and compares a copy at the same time."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_RECORD_MEMORY", "shadow")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "read_memory"}))
    monkeypatch.setattr(DOOR, "shadowed", read_door.Routes({"query_records": "record_memory"}))
    monkeypatch.setattr(read_door_process, "QUIET_SECONDS", waits)
    order, keep = [], DOOR.shadow.keep
    monkeypatch.setattr(DOOR.shadow, "keep", lambda *args, **kwargs: order.append("kept") or keep(*args, **kwargs))

    async def scenario():
        reads, goes_on, callers = asyncio.Event(), asyncio.Event(), []

        async def engine(attempt):
            if attempt.shadow:
                order.append("copy")
                if comes == "before the comparison":
                    callers.append(asyncio.create_task(on.read()))
                    await reads.wait()
            else:
                order.append("caller")
                reads.set()
                await goes_on.wait()
                order.append("its end")
            return mcp(REPLY)

        async with on:
            on.engine = engine
            on.door._next_sample["read_memory"] = float("inf")  # no comparison but the one of the copy
            if comes == "before the copy":
                callers.append(asyncio.create_task(on.read()))
                await reads.wait()
            await on.read("query_records")
            for _ in range(20 if waits > 1 else 1000):  # long enough for a copy that does not wait
                await asyncio.sleep(0.01)
                if len(order) == len(ends) - 1 and waits < 1:
                    break
            goes_on.set()
            await asyncio.gather(*callers, *on.door._copies)

    asyncio.run(scenario())
    assert order[:len(ends)] == ends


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
            # An engine in time needs more than the short limit of the reads above on a busy machine.
            monkeypatch.setattr(read_door, "BUDGET_MS", 5000)
            assert await on.read("query_records") == "served", "another command is no part of this rest"
            assert await on.read() == "resting"

    asyncio.run(scenario())
    found = on.door.status()
    assert list(found["resting"]) == ["read_memory"] and found["resting"]["read_memory"]["reason"] == "deadlines"
    assert found["passes"] == {"door_silent": 3, "resting": 11}
    lines = {line["reason"]: (line["command"], line["switch"], line["count"], line["timed"])
             for line in on.door.handed_back()}
    assert lines["resting"] == ("read_memory", "on", 11, 11), "the worker's time for them counts too"
    said = read_door_supervisor.status(SimpleNamespace(
        read_door=SimpleNamespace(status=lambda: {"summary": "door healthy", "door": None}), ingress=on.ingress))["summary"]
    until = found["resting"]["read_memory"]["until"]
    assert said == ("door healthy; read_memory rests after repeated deadlines: the worker answers it at once, and the first"
                    f" read after {until} tries the door again")


#: What the hook of a coding agent asks for, and a reply to it.
HOOK, PACKET = "/api/recall_context", b'{"success": true, "data": {"map": {"stale": false}}}'
ANOTHER_PACKET = PACKET.replace(b"false", b"true")


@pytest.fixture
def hooks(on, monkeypatch):
    """The recall over REST is on, and so is that of the MCP command."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "on")
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT_REST", "on")
    monkeypatch.setattr(DOOR, "routes", read_door_serve.routes())
    on.worker = lambda: PACKET
    on.engine = lambda attempt: PACKET
    return on


def test_the_door_takes_half_of_the_hooks_limit_at_most():
    """Catches a longer limit of the door's, or a shorter one of the hook's, after which a door that passes makes the hook
    give up before the worker's reply."""
    longest = read_door.budget_ms(read_door.RECALL_REST) + read_door.silence_ms(read_door.RECALL_REST) + read_door.SEND_MS
    assert longest <= retrieve_hook.SESSION_CONTEXT_BUDGET_SECONDS * 1000 / 2
    release, late = read_door_serve._PARTS_MS[read_door.RECALL_REST]
    assert read_door.budget_ms(read_door.RECALL_REST) - release - late >= 150, "the frame and the engine need some time"
    for name in read_door.COMMANDS:
        if name != read_door.RECALL_REST:
            assert read_door.silence_ms(name) == read_door.SILENCE_MS and name not in read_door_serve._PARTS_MS
    assert read_door.budget_ms(read_door.RECALL_REST, copy=True) == read_door.budget_ms(read_door.RECALL, copy=True)
    assert longest / 1000 < read_door_process.FINISH_SECONDS == (read_door.BUDGET_MS + read_door.SILENCE_MS) / 1000


@pytest.mark.parametrize(("begins", "longest"), [(False, 400), (True, 490)], ids=["silent", "it has begun to answer"])
def test_the_hook_waits_no_longer_for_a_door_than_its_own_limits_say(hooks, begins, longest):
    """Catches a hook that waits as long as another command does, so its caller gives up before the worker's reply."""
    class Never(httpx.AsyncByteStream):
        async def __aiter__(self):
            await out_of_time()
            yield b""

    async def door(_request):
        if not begins:
            await out_of_time()
        return httpx.Response(200, headers=[(read_door.OUTCOME_HEADER, read_door.SERVED)], stream=Never())

    async def scenario():
        async with hooks:
            asks(hooks, httpx.MockTransport(door))
            assert await hooks.read(path=HOOK, gets=PACKET) == "door_silent"
            assert asyncio.get_running_loop().time() == pytest.approx(longest / 1000)

    with asyncio.Runner(loop_factory=Leaps) as runner:
        runner.run(scenario())


def test_one_late_door_is_enough_for_the_hook(hooks, monkeypatch):
    """Catches a hook that meets two slow doors in a row, after which it asks for no context for a while, and a door that
    every other command loses because it was silent for the short time of this one."""
    monkeypatch.setitem(read_door.BUDGETS_MS, read_door.RECALL_REST, 40)
    monkeypatch.setitem(read_door.SILENCES_MS, read_door.RECALL_REST, 10)

    async def scenario():
        async with hooks:
            hooks.engine = out_of_time
            assert await hooks.read(path=HOOK, gets=PACKET) == "door_silent"
            assert hooks.door.routes is not None, "the other commands wait longer for it"
            assert [await hooks.read(path=HOOK, gets=PACKET) for _ in range(3)] == ["resting"] * 3
            assert hooks.in_door == [HOOK]
            hooks.engine = lambda attempt: PACKET
            assert await hooks.read("recall_context", gets=PACKET) == "served", "the MCP recall is no part of this rest"
            hooks.door._rests[read_door.RECALL_REST].until = 0.0
            hooks.engine = passes_for("deadline")
            assert [await hooks.read(path=HOOK, gets=PACKET) for _ in range(2)] == ["deadline", "resting"]

    asyncio.run(scenario())
    rest = hooks.door.status()["resting"]
    assert list(rest) == [read_door.RECALL_REST]
    said = read_door_supervisor.status(SimpleNamespace(
        read_door=SimpleNamespace(status=lambda: {"summary": "healthy", "door": None}), ingress=hooks.ingress))["summary"]
    assert "activate_context_rest rests after deadlines: the worker answers it at once" in said


def test_a_hook_that_asks_for_the_saved_level_alone_never_waits_for_the_door(hooks):
    """Catches such a request that goes to the door first, which has no answer to it, so that it waits for a slow door and
    can begin a rest of every recall of the hook."""
    session, alone = hook_cadence_carrier.HEADER, hook_cadence_carrier.ONLY_HEADER
    hooks.engine = out_of_time

    async def scenario():
        async with hooks:
            assert await hooks.read(path=HOOK, gets=PACKET, headers=(session, alone)) == "level_alone"
            assert hooks.in_door == [] and hooks.in_worker == [HOOK], "the worker alone was asked"
            assert not hooks.door.status()["resting"]
            hooks.engine = lambda attempt: PACKET
            # The level goes with a recall as soon as one of the three is missing: the session, the mark, the empty turn.
            for more in ({"headers": (session,)}, {"headers": (alone,)}, {"headers": (session, alone), "turn": "The mill"}):
                assert await hooks.read(path=HOOK, gets=PACKET, **more) == "served", more
            hooks.door._rests[read_door.RECALL_REST].ended("deadline")
            assert await hooks.read(path=HOOK, gets=PACKET, headers=(session, alone)) == "level_alone", "a rest is not its reason"

    asyncio.run(scenario())


def test_a_save_of_a_record_never_goes_to_the_door_and_a_query_does(on, monkeypatch):
    """Catches a save that the switch for queries over REST offers to the door, because both have one path. The save would
    wait for a door that hangs."""
    path = "/api/record_memory"
    monkeypatch.setenv("EVERMATTER_READ_DOOR_RECORD_MEMORY_REST", "on")
    monkeypatch.setattr(DOOR, "routes", read_door_serve.routes())
    on.worker = lambda: PACKET
    others = (*({"action": action, "collection": "Tides"} for action in ("append", "update", "create", "inspect", ["query"])),
              {"collection": "Tides"}, ["query"], "query")

    async def scenario():
        async with on:
            on.engine = out_of_time
            for asks in others:
                assert await on.read(path=path, gets=PACKET, asks=asks) == "", asks
            assert on.in_door == [] and on.in_worker == [path] * len(others), "the worker alone was asked"
            on.engine = lambda attempt: PACKET
            for action in ("query", "find_title"):
                assert await on.read(path=path, gets=PACKET, asks={"action": action, "collection": "Tides"}) == "served"
            assert on.in_door == [path] * 2

    asyncio.run(scenario())


def test_the_first_rest_of_the_hook_is_short_and_a_late_try_after_it_begins_a_long_one():
    """Catches a hook that loses the door for ten minutes with each late read, although the door keeps up; one that meets
    a slow door every minute while the machine is overloaded; and a short rest of another command."""
    rests = read_door_ingress._Rests()
    rest = rests[read_door.RECALL_REST]

    def after(*ends):
        for end in ends:
            assert rest.lets_in()
            rest.ended(end)
        return round(rest.until - time.monotonic()) if rest.reason else None

    assert after("deadline") == 60
    rest.ended("late")
    assert round(rest.until - time.monotonic()) == 60, "it began before the rest, so it is not the one that tries the door"
    rest.until = 0.0
    assert after("slots", "door_silent") == 600, "the first of the two asked no engine"
    rest.until = 0.0
    assert after("deadline") == 600
    rest.until = 0.0
    assert after(None) is None and after("deadline") == 60
    rest.until = 0.0
    assert after("memory") == 60
    rest = rests["ask_memory"]
    assert after("deadline", "deadline", "deadline") == 600


def test_a_reply_that_leaves_the_door_after_its_silence_is_late(hooks, monkeypatch):
    """Catches a door that records a reply as served which its caller no longer waited for."""
    attempt = read_door.Attempt()

    async def scenario(ms):
        async def engine(taken):
            taken.started = time.monotonic() - ms / 1000
            return PACKET

        hooks.engine = engine
        await hooks.gate._attempt(attempt, {**_scope(target=HOOK)}, b"{}", asyncio.Event().wait)

    asyncio.run(scenario(360))
    assert attempt.served
    asyncio.run(scenario(400))
    assert (attempt.served, attempt.reason) == (False, "late")


@pytest.mark.parametrize("name", read_door.COMMANDS)
def test_a_request_that_came_at_once_has_the_whole_budget_of_its_command(name):
    """Catches a door that takes the wait of the ingress for another command's, and so gives the hook's recall less time."""
    budget, waits = read_door.budget_ms(name), read_door.budget_ms(name) + read_door.silence_ms(name)
    attempt = read_door.Attempt(command=name, until=time.monotonic() + waits / 1000)
    assert budget - 50 < attempt.remaining_ms() <= budget and not attempt.late(read_door.SEND_MS)
    attempt.until -= (waits - read_door.SEND_MS / 2) / 1000
    assert attempt.late(read_door.SEND_MS), "the reply would come when the worker has the request"
    attempt.until += (waits + 1000) / 1000
    assert attempt.remaining_ms() > budget + 500, "the ingress waits longer when the worker needs longer"


def test_a_wrong_reply_to_the_hook_takes_its_recall_from_the_door_and_leaves_the_mcp_one(hooks):
    """Catches a wrong recall that the door goes on to serve, and one of the hook's that ends the door's answers to every
    client."""
    async def scenario():
        async with hooks:
            assert await hooks.read(path=HOOK, gets=PACKET) == "served"
            assert (await hooks.compared(read_door.RECALL_REST))["same"]["count"] == 1
            hooks.engine = lambda attempt: ANOTHER_PACKET
            assert await hooks.read(path=HOOK, gets=ANOTHER_PACKET) == "served"
            found = await hooks.compared(read_door.RECALL_REST)
            assert found["differs"]["count"] == 1, found
            hooks.engine = lambda attempt: PACKET
            assert await hooks.read(path=HOOK, gets=PACKET) == "withdrawn"
            assert await hooks.read(path="/api/activate_context", gets=PACKET) == "withdrawn"
            assert await hooks.read("recall_context", gets=PACKET) == "served"
            await hooks.compared()

    asyncio.run(scenario())
    assert list(DOOR.status()["withdrawn"]) == [read_door.RECALL_REST]


def leaves_a_row(attempt):
    """An engine whose read has a row of the call ledger for the worker."""
    attempt.leave("call", row={})
    return mcp(REPLY)


@pytest.fixture
def offered(on, monkeypatch):
    """One read as the ingress offered it to a door that stood still, once the worker has answered it. Asks the door for it
    ``until`` a moment, in seconds from now, or as the ingress said."""
    gate, kept = on.gate, []

    async def stands_still(scope, receive, _send):
        messages = [await receive()]
        while messages[-1].get("more_body"):
            messages.append(await receive())
        kept.append((scope, messages))
        await out_of_time()

    async def ask(until="as the ingress said") -> bytes:
        with monkeypatch.context() as short:
            short.setattr(read_door, "BUDGET_MS", 40)
            short.setattr(read_door, "SILENCE_MS", 10)
            short.setattr(on, "gate", stands_still)
            assert await on.read() == "door_silent" and on.in_worker == ["read_page"]
        [(scope, messages)] = kept
        sent, left = [], iter(messages)
        if until != "as the ingress said":
            headers = [pair for pair in scope["headers"] if pair[0] != read_door.UNTIL_HEADER]
            said = [] if until is None else [(read_door.UNTIL_HEADER, f"{time.monotonic() + until:.4f}".encode())]
            scope = {**scope, "headers": headers + said}

        async def receive():
            return next(left)

        async def send(message):
            sent.append(message)

        await gate(scope, receive, send)
        return dict(sent[0]["headers"])[read_door.OUTCOME_HEADER]

    return ask


def asks(on, transport: httpx.AsyncBaseTransport) -> None:
    """Have the ingress ask the door through ``transport``, and the worker for no comparison."""
    on.door._client = httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=None)
    on.door._sampling = True


def held(on) -> str:
    """What the ingress has open to the door, as its pool counts it. A place that is lost counts as active for good."""
    return repr(on.door._client._transport._pool)


async def nothing_held(on, seconds: float) -> None:
    given_up = time.monotonic() + seconds
    while held(on).count(": 0 active") < 2 and time.monotonic() < given_up:
        await asyncio.sleep(0.01)
    assert held(on).count(": 0 active") == 2, held(on)


@pytest.fixture
def over_a_socket(on, tmp_path, monkeypatch):
    """The door behind its socket in a thread of its own, so it goes on while the ingress stands still. Returns what has the
    ingress ask it there. No wait of these tests is as long as pytest's own limit, which would end the whole run."""
    monkeypatch.chdir(tmp_path)  # a socket's path must be short
    door = uvicorn.Server(uvicorn.Config(
        on.gate, uds="door.sock", lifespan="off", log_config=None, timeout_graceful_shutdown=1))
    thread = threading.Thread(target=door.run, daemon=True)

    async def connected():
        asks(on, httpx.AsyncHTTPTransport(uds="door.sock"))
        async with asyncio.timeout(15):
            while not door.started:
                await asyncio.sleep(0.001)

    thread.start()
    yield connected
    door.should_exit = True
    thread.join(10)


def test_a_reply_that_came_while_the_ingress_stood_still_is_the_one_that_the_caller_gets(on, over_a_socket, monkeypatch):
    """Catches one request that stands twice in the call ledger: the door answered in time and left its row, the reply
    waited in the socket, and the ingress that woke up looked at its clock first and had the worker answer as well."""
    monkeypatch.setattr(read_door, "SEND_MS", 500)  # a busy machine may read slowly; the next test has the real limit
    asked, until = threading.Event(), []

    def engine(attempt):
        until.append(attempt.until)
        assert asked.wait(15)
        return leaves_a_row(attempt)

    async def stands_still():
        while not until:
            await asyncio.sleep(0.001)
        # Nothing else of the ingress runs from here until its wait for the door is over.
        asked.set()
        given_up = time.monotonic() + 15
        while not on.recorded and time.monotonic() < given_up:
            time.sleep(0.001)
        assert on.recorded and time.monotonic() < until[0], "control: the door was in time"
        time.sleep(until[0] - time.monotonic() + 0.1)

    async def scenario():
        async with on:
            on.engine = engine
            await over_a_socket()
            still = asyncio.create_task(stands_still())
            assert await on.read() == "served" and on.in_worker == []
            await still

    asyncio.run(scenario())
    assert len(on.recorded) == len(on.in_door) == 1 and on.door.status()["resting"] == {}


@pytest.mark.parametrize(("answers", "frees", "way"), [(0, 2, "served"), (12, 0, "door_silent")],
                         ids=["slow to give its connection back", "given up"])
def test_many_reads_at_once_leave_the_door_every_connection(on, over_a_socket, monkeypatch, answers, frees, way):
    """Catches a pool that loses a place with each read that is stopped while it gives its connection back, or that nobody
    stops at all. Once every place is lost, each read of a command that is on waits for its whole limit."""
    given_back = httpcore.AsyncHTTP11Connection._response_closed

    async def slowly(connection):
        await asyncio.sleep(frees)  # past the ingress's whole wait, as under a heavy load
        await given_back(connection)

    async def engine(_attempt):
        await asyncio.sleep(answers)
        return mcp(REPLY)

    async def scenario():
        async with on:
            on.engine = engine
            await over_a_socket()
            ways = await asyncio.gather(*(on.read() for _ in range(20)))
            await nothing_held(on, 6)
            assert ways == [way] * 20 and on.in_worker == ([] if way == "served" else ["read_page"] * 20)

    monkeypatch.setattr(httpcore.AsyncHTTP11Connection, "_response_closed", slowly)
    asyncio.run(scenario())


@pytest.mark.parametrize("says", [
    None, b"", b"HTTP/1.1 200 OK\r\ncontent-length: 900\r\n" + read_door.OUTCOME_HEADER + b": served\r\n\r\n{"],
    ids=["no door", "no word", "half a reply"])
def test_the_worker_answers_when_the_door_breaks_off(on, tmp_path, monkeypatch, says):
    """Catches a caller who gets an error, or half a reply, because the door ended while it answered."""
    monkeypatch.chdir(tmp_path)

    async def breaks_off(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(says)
        writer.close()

    async def scenario():
        async with on:
            asks(on, httpx.AsyncHTTPTransport(uds="door.sock"))
            async with nullcontext() if says is None else await asyncio.start_unix_server(breaks_off, "door.sock"):
                assert await on.read() == "door_unreachable" and on.in_worker == ["read_page"] and on.door.routes is None
                await nothing_held(on, 6)

    asyncio.run(scenario())


class Leaps(asyncio.SelectorEventLoop):
    """A loop whose clock stands still while there is work and then leaps to the next timer, so a wait is exact."""

    now = 0.0

    def time(self) -> float:
        return self.now

    def _run_once(self) -> None:
        if not self._ready:
            self.now = max(self.now, min((due.when() for due in self._scheduled if not due.cancelled()), default=0.0))
        super()._run_once()


@pytest.mark.parametrize("after", [-1, read_door.SEND_MS - 1, read_door.SEND_MS + 1, None],
                         ids=["in time", "on its way", "later", "never"])
def test_the_ingress_waits_for_a_reply_on_its_way_and_no_longer(on, after):
    """Catches a caller who waits longer than that for a silent door, and a reply that comes after the worker was asked."""
    limit = read_door.budget_ms("read_memory") + read_door.SILENCE_MS

    async def door(_scope, receive, send):
        await receive()
        await (out_of_time() if after is None else asyncio.sleep((limit + after) / 1000))
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"application/json"), (read_door.OUTCOME_HEADER, read_door.SERVED)]})
        await send({"type": "http.response.body", "body": mcp(REPLY)})

    async def scenario():
        async with on:
            on.gate, on.door._sampling = door, True
            served = after is not None and after < read_door.SEND_MS
            assert await on.read() == ("served" if served else "door_silent")
            assert on.in_worker == ([] if served else ["read_page"]) and (on.door.routes is not None) is served
            waited = read_door.SEND_MS if after is None else min(after, read_door.SEND_MS)
            assert asyncio.get_running_loop().time() == pytest.approx((limit + waited) / 1000)

    with asyncio.Runner(loop_factory=Leaps) as runner:
        runner.run(scenario())


def took(door, command, *seconds, status=200, whole=True):
    """The worker answered one read of ``command`` that the door had passed, in each of these times."""
    for each in seconds:
        copy = read_door_ingress.Copy(b"", command, "deadline", door._count_handed_back)
        copy.status, copy.whole = status, whole
        copy._started -= each
        copy.end()


def test_a_command_may_take_as_long_in_the_door_as_the_worker_takes_for_it(on, monkeypatch):
    """Catches a read that is given up after a second while the worker needs three, a worker that hung once and so lets
    every later read wait for a dead engine, and a hook that waits longer because the worker is slow."""
    door = on.door

    def limit(command="read_memory"):
        return round(door.limit_ms(command), -2)

    took(door, "read_memory", 2, 2)
    assert limit() == read_door.BUDGET_MS, "two answers say nothing yet"
    took(door, "read_memory", 2, status=401)
    took(door, "read_memory", 2, whole=False)
    assert limit() == read_door.BUDGET_MS, "nor does one that was refused or cut short"
    took(door, "read_memory", 2)
    assert limit() == 2000 and limit("record_memory") == read_door.BUDGET_MS and limit("ask_memory") == 2000
    assert door.status()["limit_ms"]["read_memory"] == round(door.limit_ms("read_memory"))
    took(door, "read_memory", 600)
    assert door.limit_ms("read_memory") == pytest.approx((3 * 2000 + read_door.MOST_MS) / 4, abs=50), (
        "one that hung counts as the most and no more")
    took(door, "read_memory", *[600] * 50)
    assert limit() == read_door.MOST_MS
    took(door, "read_memory", *[0.1] * read_door_ingress.WORKER_TIMES)
    assert limit() == read_door.BUDGET_MS, "only the last ones count, and no quick worker shortens the limit"
    for command in read_door.REST_COMMANDS:
        took(door, command, 5, 5, 5)
        assert limit(command) == read_door.budget_ms(command)
    took(door, "ask_memory", 5, 5, 5)
    assert limit("ask_memory") == read_door.MOST_MS
    with monkeypatch.context() as later:
        later.setattr(read_door_ingress, "WORKER_TIMES_SECONDS", 0)
        assert limit("ask_memory") == read_door.budget_ms("ask_memory"), "an old time says nothing of now"
    door.advertise(None, release="another")
    assert limit("ask_memory") == read_door.budget_ms("ask_memory")


@pytest.mark.parametrize("answers", [True, False])
def test_the_ingress_waits_that_long_and_tells_the_door(on, answers):
    """Catches a longer limit that only one of the two processes knows: the other one gives the read up at the old one."""
    waits = 2000 + read_door.SILENCE_MS
    told = []

    async def door(scope, receive, send):
        await receive()
        told.append((read_door.waits_until(scope) - time.monotonic()) * 1000)
        await (asyncio.sleep(1.9) if answers else out_of_time())
        await send({"type": "http.response.start", "status": 200, "headers": [
            (b"content-type", b"application/json"), (read_door.OUTCOME_HEADER, read_door.SERVED)]})
        await send({"type": "http.response.body", "body": mcp(REPLY)})

    async def scenario():
        async with on:
            # The ingress forgets the worker's times when it first hears of the door's release.
            on.door._worker_times["read_memory"].extend([(time.monotonic(), 2000.0)] * 3)
            on.gate, on.door._sampling = door, True
            assert await on.read() == ("served" if answers else "door_silent")
            assert asyncio.get_running_loop().time() == pytest.approx(
                1.9 if answers else (waits + read_door.SEND_MS) / 1000, abs=0.001)

    with asyncio.Runner(loop_factory=Leaps) as runner:
        runner.run(scenario())
    assert waits - 500 < told[0] <= waits


def test_the_comparison_of_a_served_reply_says_how_long_the_worker_takes(on):
    """Catches a limit that is known only while the door hands reads back, so that it falls once the door keeps up."""
    async def scenario():
        async with on:
            assert await on.read() == "served"
            await on.compared()
            [(_, ms)] = on.door._worker_times["read_memory"]
            assert 0 < ms < read_door.MOST_MS

    asyncio.run(scenario())


@pytest.mark.parametrize(("outcome", "after", "longest"), [
    (read_door.SERVED, read_door.SILENCE_MS - 1, read_door.SILENCE_MS),
    (read_door.SERVED, read_door.SILENCE_MS + 1, read_door.SILENCE_MS),
    (b"pass late 1", 1, 0),
], ids=["a large reply", "longer still", "no reply of the door's"])
def test_a_served_reply_that_has_begun_gets_time_to_come_whole_and_no_more(on, outcome, after, longest):
    """Catches a large reply that is given up while it comes, so that two rows say that it went out, and a caller who waits
    without an end for a door that broke off."""
    limit = read_door.budget_ms("read_memory") + read_door.SILENCE_MS + read_door.SEND_MS

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep((limit + after) / 1000)
            yield mcp(REPLY)

    async def door(_request):
        return httpx.Response(200, headers=[
            (b"content-type", b"application/json"), (read_door.OUTCOME_HEADER, outcome)], stream=Body())

    async def scenario():
        async with on:
            asks(on, httpx.MockTransport(door))
            assert await on.read() == ("served" if after < longest else "door_silent")
            assert asyncio.get_running_loop().time() == pytest.approx((limit + min(after, longest)) / 1000)

    with asyncio.Runner(loop_factory=Leaps) as runner:
        runner.run(scenario())


def test_a_door_that_wakes_up_after_the_worker_answered_reads_and_records_nothing(on, offered):
    """Catches one request that stands twice in the call ledger, and so in every count of reads: the machine stood still,
    the worker answered, and the door that woke up answered nobody and left its own rows of it."""
    async def scenario():
        async with on:
            on.engine = leaves_a_row
            assert (await offered()).startswith(b"pass late ")
            assert on.in_door == [] and on.recorded == []
            assert await on.read() == "served" and len(on.recorded) == 1, "control: a read in time leaves its row"

    asyncio.run(scenario())


@pytest.mark.parametrize(("until", "way"), [(0.05, b"pass late "), (10, b"served"), (None, b"served")],
                         ids=["the worker answers meanwhile", "in time", "a launcher that says no time"])
def test_a_reply_leaves_only_while_the_ingress_waits_for_it(on, offered, until, way):
    """Catches a door that got its request late and counts its time from then: by its own clock the reply is early, and
    the worker answers already."""
    async def slowly(attempt):
        await asyncio.sleep(0.1)
        return leaves_a_row(attempt)

    async def scenario():
        async with on:
            on.engine = slowly
            assert (await offered(until)).startswith(way)

    asyncio.run(scenario())
    assert on.in_door == ["read_page"] and len(on.recorded) == (way == b"served")


def test_the_parts_of_the_time_in_the_door_make_up_all_of_it(on, monkeypatch):
    """Catches a wait in the door that the status gives no name, and a read that ran out of time without a word of where."""
    monkeypatch.setattr(DOOR, "_spent", {})

    def slowly(end):
        def engine(attempt):
            attempt.command = "read_memory"
            time.sleep(0.02)
            attempt.lap("engine")
            time.sleep(0.02)
            return end(attempt)
        return engine

    async def scenario():
        async with on:
            on.engine = slowly(leaves_a_row)
            assert await on.read() == "served"
            on.engine = slowly(passes_for("budget"))
            assert await on.read() == "budget"

    asyncio.run(scenario())
    found = DOOR.status()
    spent = {line["end"]: line["parts"] for line in found["spent_ms"]}
    assert list(spent["served"]) == ["arrive", "engine", "reply", "send", "wall"]
    assert list(spent["budget"]) == ["arrive", "engine", "pass", "send", "wall"]
    for end, last in (("served", "reply"), ("budget", "pass")):
        means = {part: ms["mean"] for part, ms in spent[end].items()}
        assert means["engine"] >= 20 and means[last] >= 20
        assert means.pop("wall") == pytest.approx(sum(means.values()), abs=0.1)
    assert found["timings_ms"] == spent["served"], "the replies that left"


def test_a_read_runs_until_its_rows_are_in_the_queue(on, monkeypatch):
    """Catches a door that ends between a reply and its rows: the caller got the reply, and no row says so."""
    assert DOOR.idle()
    found = []
    monkeypatch.setattr(DOOR.link, "record", lambda intents: found.append((len(intents), DOOR.idle())))

    async def scenario():
        async with on:
            on.engine = leaves_a_row
            assert await on.read() == "served"

    asyncio.run(scenario())
    assert found == [(1, False)] and DOOR.idle()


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
            on.door._rests["read_memory"].until = 0.0  # the rest is over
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


@pytest.mark.parametrize("status", read_door.NOT_LET_IN)
def test_a_late_read_of_a_caller_who_is_not_let_in_begins_no_rest(on, status):
    """Catches a caller without a login who sends every reader's requests to Python, by requests whose login takes long."""
    async def scenario():
        async with on:
            on.engine, let_in = passes_for("deadline"), on.worker
            for _ in range(2):
                await on.read()
            on.worker = lambda: status
            for _ in range(3):
                assert await on.read(gets=b"") == "deadline"
            rest = on.door._rests["read_memory"]
            on.worker = let_in
            assert await on.read() == "deadline" and await on.read() == "resting", "the reads of a reader still count"
            rest.until, on.worker = 0.0, lambda: status
            assert await on.read(gets=b"") == "deadline"
            on.engine, on.worker = lambda attempt: mcp(REPLY), let_in
            assert await on.read() == "served", "nor does it lengthen a rest that is over"

    asyncio.run(scenario())


def test_the_try_goes_on_when_its_caller_leaves(on):
    """Catches a command that no door ever serves again, because the caller of the one read that tried it went away."""
    async def scenario():
        async with on:
            on.engine = passes_for("deadline")
            for _ in range(3):
                await on.read()
            on.door._rests["read_memory"].until = 0.0
            during, goes_on = asyncio.Event(), asyncio.Event()

            async def tried(attempt):
                during.set()
                await goes_on.wait()
                return mcp(REPLY)

            on.engine = tried
            trying = asyncio.create_task(on.read())
            await during.wait()
            trying.cancel()
            with pytest.raises(asyncio.CancelledError):
                await trying
            assert await on.read() == "resting"
            goes_on.set()
            await asyncio.gather(*on.ingress._active)
            assert on.door.status()["resting"] == {} and await on.read() == "served"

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


# -- a sample of what the door served --------------------------------------------------------------------------


HIDDEN = {**REPLY, "path": "Knowledge Base/Notes/Hidden.md"}
WRONG = {**REPLY, "body": "Ship on Monday"}


def leaves(reply, path=PAGE):
    """An engine whose read also leaves the use of a page to record."""
    def answers(attempt):
        attempt.intents.append({"kind": "heat", "paths": [path], "reason": "read", "request_id": "1", "client": "a-client"})
        return mcp(reply)
    return answers


@pytest.mark.parametrize(("engine", "gets", "forbids"), [
    (leaves(WRONG), WRONG, ["truth", "$.reply.body:value"]),
    (leaves(HIDDEN), HIDDEN, ["governance"]),
    (leaves(REPLY, HIDDEN["path"]), REPLY, ["$.intents.marks"]),
], ids=["another body", "a page that the worker does not show", "the use of another page"])
def test_a_wrong_reply_that_the_door_served_is_found_after_the_caller_has_it(on, caplog, engine, gets, forbids):
    """Catches an engine that turns wrong once its command is on, a caller who waits for the comparison, and a fault that
    only the count holds."""
    async def scenario():
        async with on:
            goes_on = asyncio.Event()

            async def worker():
                await goes_on.wait()
                read_door.left_to_record("heat", paths=[PAGE], reason="read")
                return mcp(REPLY)

            on.worker, on.engine = worker, engine
            assert await on.read(gets=gets) == "served"
            assert on.asked_by_then == 0, "the worker is asked once the reply has left"
            goes_on.set()
            found = await on.compared()
            assert on.in_door == on.in_worker == ["read_page"] * 2, "both read once more, and then no more"
            assert await on.read() == "withdrawn", "a wrong reply that both reads show goes on to nobody"
            return found

    with caplog.at_level(logging.WARNING, logger="evermatter.read_door_process"):
        found = asyncio.run(scenario())
    assert (found["sampled"], found["reads"], found["differs"]["count"]) == (1, 0, 1), found
    named = [reason for reason in found["blocks_a_switch"] if any(reason.startswith(part) for part in forbids)]
    assert len(named) >= len(forbids), found
    assert set(named) <= set(DOOR.status()["on_unproven"]["read_memory"])
    said = [record.getMessage() for record in caplog.records]
    assert [line.split()[0] for line in said] == ["event=read_door_served_another_reply", "event=read_door_withdrew"]
    assert all(part in line for part in ("command=read_memory", *named) for line in said)
    assert "Monday" not in str(said) and "Hidden" not in str(said)


def test_a_wrong_reply_stays_counted_when_the_door_hands_the_second_look_back(on):
    """Catches a served reply that was wrong and that no count holds any more, because the second look ended otherwise."""
    async def scenario():
        async with on:
            def engine(attempt):
                if len(on.in_door) == 1:
                    return leaves(WRONG)(attempt)
                attempt.reason, attempt.kept_back = "withheld", {"withheld:x": "withheld $.links[]"}

            on.engine = engine
            assert await on.read(gets=WRONG) == "served"
            return await on.compared()

    found = asyncio.run(scenario())
    assert (found["sampled"], found["differs"]["count"], found["only_the_door_kept_back"]) == (1, 1, 0), found
    assert "truth" in found["blocks_a_switch"]


def test_a_launcher_that_compares_nothing_is_served_nothing_and_told_so(on, command, monkeypatch):
    """Catches a new door behind the ingress of an older launcher, which serves every read while nobody compares one and
    the status reads as on a healthy first day. An upgrade replaces the door, and not the launcher."""
    asks = read_door_ingress.DoorUpstream._ask

    async def of_0_259_0(door, asked, request):
        """The offer had no word of a comparison, and the reply had no sample."""
        for name in (read_door.COMPARES_HEADER, read_door.SAMPLE_HEADER):
            request.headers.pop(name.decode("ascii"), None)
        return await asks(door, asked, request)

    async def scenario():
        async with on:
            with monkeypatch.context() as older:
                older.setattr(read_door_ingress.DoorUpstream, "_ask", of_0_259_0)
                assert await on.read(command) == "launcher_compares_nothing"
                found = DOOR.status()
                assert found["served"] == before and on.in_door == [] and on.in_worker == [command]
                assert found["on_unproven"][command][0].endswith("refresh the launcher")
            assert await on.read(command) == "served"
            assert "launcher" not in str(DOOR.status()["on_unproven"])
            await on.compared(command)

    before = DOOR.status()["served"]
    asyncio.run(scenario())


def test_equal_replies_count_as_same_and_only_the_doors_own_read_is_recorded(on):
    """Catches a sample that the worker counts as one more use of the page, and a receipt that the door hands on."""
    again = []

    def worker():
        again.append(read_door.left_to_record("heat", paths=[PAGE], reason="read"))
        read_door.left_to_record("receipt", event="disclosure", payload={"page": 1})
        return mcp(REPLY)

    def engine(attempt):
        attempt.note_receipt(None, event_type="disclosure", payload={"page": 1})
        return leaves(REPLY)(attempt)

    async def scenario():
        async with on:
            on.engine, on.worker = engine, worker
            assert await on.read() == "served"
            return await on.compared()

    found = asyncio.run(scenario())
    assert again == [True], "the worker leaves out the row that counts a use"
    assert (found["sampled"], found["same"]["count"], found["not_compared"]) == (1, 1, {}), found
    assert [intent["kind"] for intent in on.recorded] == ["heat"], "the door wrote its receipt itself"
    assert on.door.status()["samples"] == {"kept": 1}


@pytest.mark.parametrize(("commits", "engine", "counts", "asked"), [
    (1, "right", {"store_moved": 1}, 2),
    (2, "right", {"store_moved": 1}, 2),
    (1, "wrong", {"differs": 1}, 2),
    (1, "shows a hidden page", {"differs": 1}, 2),
    (0, "right", {"same": 1}, 1),
], ids=["one commit", "a commit each time", "a fault beside a commit", "a hidden page beside a commit", "no commit"])
def test_a_commit_between_the_served_reply_and_the_workers_is_no_difference(on, monkeypatch, commits, engine, counts, asked):
    """Catches a store that moved on, taken for a fault of the engine, and a fault that a commit hides for good."""
    store = {"text": 0}
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, store["text"]),))
    now = lambda: {**REPLY, "body": f"Text {store['text']}"}  # noqa: E731
    engines = {"right": now, "wrong": lambda: WRONG, "shows a hidden page": lambda: {**now(), "path": HIDDEN["path"]}}

    async def worker():
        while len(on.in_door) < len(on.in_worker):  # the commit comes after the engine's read, also when both read again
            await asyncio.sleep(0)
        store["text"] += len(on.in_worker) <= commits
        return mcp(now())

    async def scenario():
        async with on:
            on.engine, on.worker = lambda attempt: mcp(engines[engine]()), worker
            assert await on.read(gets=engines[engine]()) == "served"
            return await on.compared()

    found = asyncio.run(scenario())
    got = {**found["not_compared"], **{verdict: found[verdict]["count"] for verdict in ("same", "differs")}}
    assert {verdict: count for verdict, count in got.items() if count} == counts, "both tries are one read"
    assert found["sampled"] == 1 and len(on.in_worker) == len(on.in_door) == asked


def test_a_confirmed_wrong_reply_gives_its_command_back_to_the_worker_until_the_owner_clears_it(on, clear, caplog):
    """Catches a wrong reply that goes on being served, a later read that ends this like a rest, a fault of one command
    that takes the other one with it, and a command that nobody can find out about or bring back."""
    async def scenario():
        async with on:
            waits = []
            on.engine = lambda attempt: (waits.append(attempt.confirms), mcp(WRONG))[1]
            assert await on.read(gets=WRONG) == "served"
            await on.compared()
            assert waits == [False, True], "only the second look waits for its place"
            on.engine = lambda attempt: mcp(REPLY)  # right again, and nobody asks it
            assert [await on.read() for _ in range(5)] == ["withdrawn"] * 5 and on.in_door == ["read_page"] * 2
            assert await on.read("query_records") == "served", "the other command goes on"
            await on.compared()

            found = DOOR.status()["withdrawn"]
            assert list(found) == ["read_memory"] and "$.reply.body:value" in found["read_memory"]["classes"]
            said = read_door_supervisor.status(SimpleNamespace(
                read_door=SimpleNamespace(status=lambda: {"summary": "door healthy", "door": DOOR.status()}),
                ingress=on.ingress))
            assert f"the worker answers read_memory since {found['read_memory']['since']}" in said["summary"]
            assert "$.reply.body:value" in said["summary"] and "Monday" not in str(said)
            assert ("read_memory", "withdrawn", 5) in [
                (line["command"], line["reason"], line["count"]) for line in said["handed_back"]]

            assert (await clear(b"record_memory")).status_code == 404 and await on.read() == "withdrawn"
            assert (await clear(b"read_memory\n")).json()["withdrawn"] == {}
            assert await on.read() == "served"

    with caplog.at_level(logging.WARNING, logger="evermatter.read_door_process"):
        asyncio.run(scenario())
    events = [record.getMessage().split()[0] for record in caplog.records]
    assert events.count("event=read_door_withdrew") == events.count("event=read_door_serves_again") == 1


def test_a_wrong_reply_gives_back_each_command_that_a_door_can_serve(on, command):
    """Catches a command that joins the door and goes on being served after a wrong reply."""
    async def scenario():
        async with on:
            on.engine = lambda attempt: mcp(WRONG)
            assert await on.read(command, gets=WRONG) == "served"
            await on.compared(command)
            assert await on.read(command) == "withdrawn"

    asyncio.run(scenario())
    assert list(DOOR.status()["withdrawn"]) == [command]


def test_the_owner_gives_a_command_back_to_the_worker_without_a_restart(on, command, next_door, clear):
    """Catches an owner who sees a wrong reply and has to restart the service to end it, a decision that the next door
    forgets, and a slip of the pen that changes anything."""
    other = next(name for name in read_door.COMMANDS if name != command)  # its switch is off

    async def scenario():
        async with on:
            assert await on.read(command) == "served"
            await on.compared(command)
            asked = len(on.in_door)
            for slip in ("withdraw", f"withdraw {other}", f"withdraw {command} now", f"off {command}", ""):
                assert (await clear(slip.encode())).status_code == 404 and DOOR.status()["withdrawn"] == {}
            done = await clear(f"withdraw {command}".encode())
            assert done.status_code == 200 and list(done.json()["withdrawn"]) == [command]
            assert await on.read(command) == "withdrawn" and len(on.in_door) == asked
            said = read_door_supervisor.status(SimpleNamespace(
                read_door=SimpleNamespace(status=lambda: {"summary": "door healthy", "door": done.json()}), ingress=on.ingress))
            assert "because its owner asked for that" in said["summary"] and "was wrong" not in said["summary"]
            assert list(next_door().status()["withdrawn"]) == [command] and await on.read(command) == "withdrawn"
            assert (await clear(command.encode())).json()["withdrawn"] == {} and await on.read(command) == "served"
            await on.compared(command)

    asyncio.run(scenario())


#: A reply that differs only where ``EXPLAINED`` says that no caller is misled.
EXPLAINED = {**REPLY, "invented_field": "other"}
#: A reply that lists what cites the page, while the worker has only begun to count it.
COUNTED = {**REPLY, "cited_by": {"state": "ready", "items": [], "count": 0, "count_complete": True, "more": None}}


@pytest.mark.parametrize(("engine", "silent", "moves", "counts", "asked"), [
    ([EXPLAINED] * 2, 0, 0, {"differs": 1}, 1),
    ([COUNTED] * 2, 0, 0, {"worker_warming": 1}, 1),
    ([WRONG] * 2, 0, 2, {"store_moved": 1}, 2),
    ([HIDDEN, REPLY], 0, 2, {"differs": 1}, 2),
    ([WRONG, HIDDEN], 0, 2, {"differs": 1}, 2),
    ([WRONG] * 2, 1, 0, {"worker_unfinished": 1}, 1),
    ([WRONG] * 2, 2, 0, {"differs": 1}, 2),
    ([WRONG, REPLY], 0, 0, {"differs": 1}, 2),
    ([WRONG, None], 0, 0, {"differs": 1}, 2),
], ids=["an explained difference", "a worker that has not counted the citations", "a commit each time",
        "a hidden page once beside a commit", "a hidden page in the second reply only", "a worker that does not answer", "a worker that does not answer again", "a right second reply",
        "an engine out of time"])
def test_a_difference_that_no_second_read_confirms_leaves_the_command_with_the_door(
    on, monkeypatch, engine, silent, moves, counts, asked,
):
    """Catches a command that goes back to the worker for nothing, and a wrong reply that a right one takes out of the
    count. ``engine`` has its replies in order, ``silent`` the worker's read without an answer, and ``moves`` how many
    of its reads come after a commit. After a warm-up the worker alone reads again, for the reply that the door kept."""
    store = {"commits": 0}
    asked_worker = asked + (COUNTED in engine)
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, store["commits"]),))
    monkeypatch.setattr(reply_judge, "EXPLAINED", {"$.reply.*:value": "an invented field"})
    if silent:
        monkeypatch.setattr(read_door, "SETTLE_SECONDS", 1)

    def in_door(attempt):
        reply = engine[len(on.in_door) - 1] if len(on.in_door) <= len(engine) else REPLY
        if reply is None:
            attempt.reason = "deadline"
        return None if reply is None else mcp(reply)

    async def in_worker():
        while len(on.in_door) < min(len(on.in_worker), asked):  # the commit comes after the engine's read, also when both read again
            await asyncio.sleep(0)
        if len(on.in_worker) == silent:
            await out_of_time()
        store["commits"] += len(on.in_worker) <= moves
        apart = {"invented_field": "one"} if EXPLAINED in engine else {}
        if COUNTED in engine:
            apart = {"cited_by": {"state": "warming"}}
        return mcp({**REPLY, **apart})

    async def scenario():
        async with on:
            on.engine, on.worker = in_door, in_worker
            assert await on.read(gets=engine[0]) == "served"
            found = await on.compared()
            assert (len(on.in_worker), len(on.in_door)) == (asked_worker, asked)
            on.engine, on.worker = (lambda attempt: mcp(REPLY)), (lambda: mcp(REPLY))
            assert await on.read() == "served"
            return found

    found = asyncio.run(scenario())
    got = {**found["not_compared"], **{verdict: found[verdict]["count"] for verdict in ("same", "differs")}}
    assert {verdict: count for verdict, count in got.items() if count} == counts and found["sampled"] == 1, found
    assert DOOR.status()["withdrawn"] == {}


@pytest.mark.parametrize("first", [HIDDEN, WRONG], ids=["in both replies", "after a wrong reply at a still store"])
def test_a_hidden_page_in_the_second_reply_withdraws_the_command_whatever_the_store_did(on, monkeypatch, first):
    """Catches a busy store that keeps an engine serving what the caller may not see."""
    commits = iter(range(1, 1000))
    still = lambda: first is WRONG and len(on.in_door) < 2  # noqa: E731
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, 0 if still() else next(commits)),))

    async def scenario():
        async with on:
            on.engine = lambda attempt: mcp(first if len(on.in_door) < 2 else HIDDEN)
            assert await on.read(gets=first) == "served"
            found = await on.compared()
            assert found["differs"]["count"] == found["sampled"] == 1 and len(on.in_door) == 2
            assert await on.read() == "withdrawn"

    asyncio.run(scenario())
    assert reply_judge.GOVERNANCE in DOOR.status()["withdrawn"]["read_memory"]["classes"]


MOORINGS, FOG = (f"evermatter://memory/00000000-0000-4000-8000-0000000000{end}" for end in ("a1", "b2"))


def mapped(*refs, stale: bool = False, state: str = "Moored at noon.") -> dict:
    """A recall whose map holds these pages, and what it says of each."""
    return {"user_summary": "Memory found one lead.",
            "map": {"stale": stale, "items": [{"ref": ref, "state": state} for ref in refs]}}


#: What the worker says while it holds the map of before a page was saved, and what it says without that map.
EARLIER, LATER = mapped(MOORINGS, stale=True), mapped(MOORINGS, FOG)


@pytest.fixture
def recalls(on, monkeypatch):
    """Serve one recall and give the count of its comparison. ``worker`` has its replies in order, and one that is stale
    has the mark of that. The engine answers ``later`` when it is asked once more: right, if nothing else is said.
    ``meanwhile`` runs before the worker's second reply. ``path`` is the one of the hook's recall, or else MCP."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "on")
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT_REST", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"recall_context": "activate_context"}, {HOOK: read_door.RECALL_REST}))
    monkeypatch.setattr(DOOR, "_held", type(DOOR._held)())

    def served(engine, *worker, lets_go=(MOORINGS, FOG), later=LATER, meanwhile=lambda: None, path="/mcp"):
        command = read_door.RECALL if path == "/mcp" else read_door.RECALL_REST

        def framed(reply):
            return mcp(reply) if path == "/mcp" else json.dumps({"success": True, "data": reply}).encode()

        def in_door(attempt):
            attempt.command, attempt.lets_go = command, set(lets_go).__contains__
            return framed(engine if len(on.in_door) == 1 else later)

        def in_worker():
            reply = worker[len(on.in_worker) - 1]
            if len(on.in_worker) == 2:
                meanwhile()
            assert read_door.asked_again() and read_door.asked_anew() is (len(on.in_worker) == 2)
            if isinstance(reply, int):
                return reply
            if reply["map"]["stale"]:
                read_door.left_behind()
            return framed(reply)

        async def scenario():
            async with on:
                on.engine, on.worker = in_door, in_worker
                assert await on.read("recall_context", gets=framed(engine), path=path) == "served"
                found = await on.compared(command)
                assert len(on.in_worker) == len(worker), "the worker was asked as often as expected"
                return {**found["not_compared"], **{verdict: found[verdict]["count"] for verdict in ("same", "differs")}}

        return asyncio.run(scenario())

    return served


def test_a_page_saved_since_the_workers_map_was_built_takes_no_recall_from_the_door(on, recalls):
    """Catches a right engine that loses the command after a save. The index and the catalogue hold the new page, so the
    engine names it, and the worker still serves its map of before."""
    assert recalls(LATER, EARLIER, LATER) == {"same": 1, "differs": 0}
    assert len(on.in_door) == 1, "the reply that left is the one that is judged"
    assert DOOR.status()["withdrawn"] == {}


@pytest.mark.parametrize("engine", [
    mapped(MOORINGS), mapped(FOG), mapped(MOORINGS, FOG, state="Moored at dusk."),
], ids=["a memory of before the save that calls itself current", "a live page that is gone", "a wrong current state"])
def test_a_fault_beside_an_earlier_map_takes_the_recall_from_the_door(on, recalls, engine):
    """Catches a fault that looks like the worker's own lag, also when the engine would answer right a moment later."""
    assert recalls(engine, EARLIER, LATER) == {"same": 0, "differs": 1}
    assert len(on.in_door) == 1 and list(DOOR.status()["withdrawn"]) == ["activate_context"]


@pytest.mark.parametrize("second", [mapped(MOORINGS), EARLIER], ids=["without its map", "still with it"])
def test_a_page_that_the_door_did_not_let_go_counts_at_once_whatever_map_the_worker_has(on, recalls, second):
    """Catches a hidden page that goes on being served for as long as the worker is behind."""
    assert recalls(LATER, EARLIER, second, lets_go=(MOORINGS,)) == {"same": 0, "differs": 1}
    assert reply_judge.GOVERNANCE in DOOR.status()["withdrawn"]["activate_context"]["classes"]


def test_a_page_that_the_door_did_not_let_go_takes_the_recall_from_it_whatever_the_store_did(on, recalls, monkeypatch):
    """Catches a busy store that keeps a recall which shows what this door's own release check never let go."""
    commits = itertools.count()
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, next(commits)),))
    now = mapped(MOORINGS)
    assert recalls(LATER, now, now, lets_go=(MOORINGS,)) == {"same": 0, "differs": 1}
    assert reply_judge.GOVERNANCE in DOOR.status()["withdrawn"]["activate_context"]["classes"]


def test_a_part_that_only_the_door_kept_back_counts_beside_a_page_that_it_let_go(on, monkeypatch):
    """Catches a line that only the door's filter took out, which a busy store excuses because a page went meanwhile."""
    commits = itertools.count()
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, next(commits)),))
    monkeypatch.setenv("EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"recall_context": "activate_context"}))

    def in_door(attempt):
        attempt.command, attempt.lets_go = read_door.RECALL, {MOORINGS, FOG}.__contains__
        attempt.kept_back = {read_door.mark({"kind": read_door.FILTERED, "line": "A hidden line", "copy": 1}): "filtered $.map"}
        return mcp(LATER)

    async def scenario():
        async with on:
            on.engine, on.worker = in_door, lambda: mcp(mapped(MOORINGS))
            assert await on.read("recall_context", gets=LATER) == "served"
            await on.compared(read_door.RECALL)

    asyncio.run(scenario())
    assert reply_judge.GOVERNANCE in DOOR.status()["withdrawn"]["activate_context"]["classes"]


def test_a_page_that_the_door_wrongly_let_go_takes_the_recall_from_it_at_the_first_still_second_read(on, recalls, monkeypatch):
    """Catches a door whose own release check is wrong, and that shows a hidden page for as long as nobody can say that it
    did not just go. Beside a commit it may have, so the reads count and the recall stays. A still store explains nothing."""
    commits, still = itertools.count(), []
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: () if still else (("store", 0, next(commits)),))
    now = mapped(MOORINGS)

    def in_door(attempt):
        attempt.command, attempt.lets_go = read_door.RECALL, {MOORINGS, FOG}.__contains__
        return mcp(LATER)

    async def scenario():
        async with on:
            on.engine, on.worker = in_door, lambda: mcp(now)
            for reads in (1, 2):
                assert await on.read("recall_context", gets=LATER) == "served"
                found = await on.compared(read_door.RECALL)
                assert found["differs"]["count"] == reads and DOOR.status()["withdrawn"] == {}
            still.append(True)
            assert await on.read("recall_context", gets=LATER) == "served"
            await on.compared(read_door.RECALL)
            assert await on.read("recall_context", gets=now) == "withdrawn"

    asyncio.run(scenario())
    assert reply_judge.GOVERNANCE in DOOR.status()["withdrawn"]["activate_context"]["classes"]


@pytest.mark.parametrize(("then", "counts", "withdrawn"), [
    (401, {"login_ended": 1}, []), (REPLY, {"differs": 1}, ["read_memory"]), (None, {"differs": 1}, []),
], ids=["the door refuses it then as well", "the door lets it in again", "the door does not say"])
def test_a_login_that_ends_between_the_two_reads_is_no_fault_of_the_door(on, then, counts, withdrawn):
    """Catches a right door that counts as one which let a stranger in, because a login ended after its reply and before the
    worker's, and a door that does let a refused login in and is excused by that."""
    def in_door(attempt):
        reply = REPLY if len(on.in_door) == 1 else then
        attempt.owners = isinstance(reply, dict)
        return mcp(reply) if attempt.owners else reply

    async def scenario():
        async with on:
            on.engine, on.worker = in_door, lambda: 401
            assert await on.read() == "served"
            return await on.compared()

    found = asyncio.run(scenario())
    got = {**found["not_compared"], **{verdict: found[verdict]["count"] for verdict in ("same", "differs")}}
    assert {verdict: count for verdict, count in got.items() if count} == counts and found["sampled"] == 1, found
    assert ("what the caller may not see" in found["summary"]) is False and list(DOOR.status()["withdrawn"]) == withdrawn
    assert len(on.in_door) == len(on.in_worker) == 2


@pytest.mark.parametrize(("then", "counts", "withdrawn"), [
    (REPLY, {"differs": 1}, ["read_memory"]), (401, {"login_ended": 1}, []),
], ids=["the door lets it in again", "the door refuses it then as well"])
@pytest.mark.parametrize("statuses", [(401, 403), (403, 401)], ids=["401 first", "403 first"])
def test_a_caller_whom_the_worker_refuses_in_two_ways_was_let_in_by_neither(on, statuses, then, counts, withdrawn):
    """Catches a door that serves a stranger twice and keeps the command, because the worker's second refusal had another
    status and so looked like a login that had ended in between."""
    def in_door(attempt):
        reply = REPLY if len(on.in_door) == 1 else then
        attempt.owners = isinstance(reply, dict)
        return mcp(reply) if attempt.owners else reply

    async def scenario():
        async with on:
            left = list(statuses)
            on.engine, on.worker = in_door, lambda: left.pop(0)
            assert await on.read() == "served"
            found = await on.compared()
            assert left == []
            return found

    found = asyncio.run(scenario())
    got = {**found["not_compared"], **{verdict: found[verdict]["count"] for verdict in ("same", "differs")}}
    assert {verdict: count for verdict, count in got.items() if count} == counts, found
    assert list(DOOR.status()["withdrawn"]) == withdrawn


def test_a_recall_that_the_worker_cannot_answer_without_its_earlier_map_is_not_compared(on, recalls):
    """Catches a difference that counts, or one that is forgotten, while nobody knows which of the two is right."""
    assert recalls(LATER, EARLIER, EARLIER) == {"worker_behind": 1, "same": 0, "differs": 0}
    assert DOOR.status()["withdrawn"] == {}


@pytest.mark.parametrize("path", ["/mcp", HOOK], ids=["over MCP", "of the hook"])
@pytest.mark.parametrize(("engine", "first", "counts"), [
    (LATER, EARLIER, {"worker_behind": 1, "same": 0, "differs": 0}),
    (mapped(FOG), mapped(MOORINGS), {"same": 0, "differs": 1}),
], ids=["a right reply", "a wrong reply"])
def test_a_login_that_ends_before_the_second_answer_confirms_nothing(on, recalls, caplog, path, engine, first, counts):
    """Catches a right engine that loses its recall for the rest of a release because a login ended while the worker was
    asked again, a wrong reply that such an end takes out of the count, and a refusal that the log calls another reply."""
    assert recalls(engine, first, 401, path=path) == counts
    assert caplog.text.count("read_door_served_another_reply") == counts["differs"], "a refusal is no other reply"
    assert DOOR.status()["withdrawn"] == {}


def test_an_earlier_map_in_the_second_read_neither_confirms_nor_clears_a_wrong_reply(on, recalls):
    """Catches a doubt that the worker's lag takes out of the count, or that it turns into a proof."""
    assert recalls(mapped(FOG), mapped(MOORINGS), EARLIER) == {"same": 0, "differs": 1}
    assert DOOR.status()["withdrawn"] == {}


@pytest.mark.parametrize("change", ["the level", "a rule of access"])
def test_a_setting_or_rule_that_changes_before_the_second_answer_takes_no_recall_from_the_door(
        on, recalls, vault, monkeypatch, change):
    """Catches a right engine that loses the command because the person changed the level, or what a caller may see, after it
    had answered: the worker's second answer comes from after that change."""
    monkeypatch.setattr(read_door_shadow, "moment", MOMENT)

    def changed():
        if change == "a rule of access":
            _deny_unrelated_folder_to_owner(vault)
            return
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            memory_settings.op_memory_settings(vault, change={"involvement": "light"})

    since = mapped(MOORINGS, FOG, state="Moored.")
    found = recalls(LATER, EARLIER, since, later=since, meanwhile=changed)
    assert found["same"] == found["differs"] == 0 and sum(found.values()) == 1, found
    assert DOOR.status()["withdrawn"] == {}


@pytest.mark.parametrize("path", ["/mcp", HOOK], ids=["over MCP", "of the hook"])
@pytest.mark.parametrize("built", [working_set_index, context_catalogue], ids=["the index", "the catalogue"])
def test_a_build_between_two_answers_takes_no_recall_from_the_door(on, recalls, vault, built, path):
    """Catches a right engine that loses the command after a save: it answered from the rows of before and said so, and
    the worker's second answer is of the rows that a build has written since. No commit lies between the two."""
    rows = built.sidecar_path(vault)
    rows.parent.mkdir(parents=True, exist_ok=True)
    rows.write_bytes(b"the rows of before")
    os.utime(rows, (1, 1))
    older = mapped(MOORINGS, stale=True, state="Moored at dusk.")
    found = recalls(older, EARLIER, LATER, meanwhile=lambda: rows.write_bytes(b"the rows of the new page"), path=path)
    assert found["same"] == found["differs"] == 0 and sum(found.values()) == 1, found
    assert DOOR.status()["withdrawn"] == {}


def test_who_only_reads_the_index_changes_nothing_between_two_recalls(vault):
    """Catches a wrong engine that a reader excuses each time: whoever opens the index leaves an empty log beside it."""
    path = working_set_index.sidecar_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE anchors (name)")
    os.utime(path, (1, 1))  # so that no later write falls into the same tick of the clock
    before = read_door_recall.rows(vault)
    assert [name for name, _, _ in before] == [path.name]
    with closing(sqlite3.connect(path)) as reader:
        assert reader.execute("SELECT count(*) FROM anchors").fetchone() == (0,)
        assert path.with_name(f"{path.name}-wal").exists(), "control: the reader opened a log"
        assert read_door_recall.rows(vault) == before
        reader.execute("INSERT INTO anchors VALUES ('fog')")
        reader.commit()
        assert read_door_recall.rows(vault) != before
    assert read_door_recall.rows(vault) != before


def told(recall: dict, notice: str = write_intake_notice.lines(write_intake_notice.Counts(failed=1))[0]) -> dict:
    return {**recall, "save_notice": notice}


@pytest.mark.parametrize("unread", [EARLIER, told(EARLIER, write_intake_notice.UNKNOWN_LINE)], ids=["told", "no time to count"])
def test_a_notice_of_failed_saves_hides_no_fault_beside_an_earlier_map(on, recalls, unread):
    """Catches a wrong recall that counts as right because the two also told of failed saves differently: both are then
    asked again, and an engine that has caught up answers for the one that did not."""
    worker = (told(EARLIER) if unread is EARLIER else unread, told(LATER))
    assert recalls(mapped(FOG), *worker, later=told(LATER)) == {"same": 0, "differs": 1}
    withdrawn = DOOR.status()["withdrawn"]
    assert len(on.in_door) == 2 and "notice" not in withdrawn["activate_context"]["classes"], "its map was wrong, its notice late"


@pytest.mark.parametrize(("engine", "worker", "later", "counts", "asked"), [
    (LATER, (told(EARLIER), told(LATER)), told(LATER), {"notice_differed": 1, "same": 0, "differs": 0}, 2),
    (LATER, (told(EARLIER), told(LATER)), LATER, {"same": 0, "differs": 1}, 2),
    (LATER, (EARLIER, told(LATER)), told(LATER), {"worker_behind": 1, "same": 0, "differs": 0}, 1),
], ids=["in time the second time", "never told", "a save failed since"])
def test_the_notice_of_a_recall_beside_an_earlier_map_is_judged_apart(on, recalls, engine, worker, later, counts, asked):
    """Catches an engine that never tells of a failed save and that the worker's lag excuses, and a right one that counts
    as wrong for a save that failed after it had answered."""
    assert recalls(engine, *worker, later=later) == counts
    assert len(on.in_door) == asked
    withdrawn = DOOR.status()["withdrawn"]
    assert [found["classes"][0] for found in withdrawn.values()] == ["notice"] * counts["differs"]


@pytest.fixture
def next_door(on, monkeypatch):
    """Starts a door as the service manager does after the last one ended: a new process that opens the same store."""
    monkeypatch.setattr(read_door_serve, "prime", lambda: None)
    monkeypatch.setattr(read_door_process, "WAIT_SECONDS", 0.01)
    doors = []

    def start(*, wait: bool = True) -> read_door_process.Door:
        door = read_door_process.Door()
        door.link = DOOR.link
        monkeypatch.setattr(read_door_process, "DOOR", door)
        warming = threading.Thread(target=door.warm, daemon=True)
        warming.start()
        doors.append((door, warming))
        if wait:
            warming.join(30)
            assert door.routes is not None, door.waiting
        return door

    yield start
    for door, warming in doors:
        door.close()  # ends one that still waits, once its store is whole again
        warming.join(30)
        assert not warming.is_alive()
        if door.shadow is not None:
            door.shadow.close()


@pytest.fixture
def clear(on):
    """What the owner posts: a command to have served again, or one to withdraw."""
    return lambda name: on.door._client.post(read_door.STATUS_PATH, content=name)


def test_a_wrong_reply_still_counts_when_the_door_starts_again_before_the_second_read(on, next_door):
    """Catches a wrong reply that a caller got and that no count shows, because the door that knew of it ended, and the next
    one compared two right replies."""
    def in_door(attempt):
        if len(on.in_door) == 1:
            return mcp(WRONG)
        next_door()
        return mcp(REPLY)

    async def scenario():
        async with on:
            on.engine = in_door
            assert await on.read(gets=WRONG) == "served"
            await on.compared()

    asyncio.run(scenario())
    door = read_door_process.DOOR
    assert door is not DOOR and len(on.in_door) == 2, "control: another door made the second comparison"
    found = door.shadow.summary()["read_memory"]["this_release"]
    assert (found["differs"]["count"], found["same"]["count"], found["sampled"]) == (1, 0, 1)
    assert door.status()["withdrawn"] == {}


def test_a_door_that_starts_again_leaves_a_withdrawn_command_to_the_worker(on, next_door, clear, monkeypatch):
    """Catches a wrong engine that serves again because a slow worker, a missed probe or a memory limit ended its door, and
    an owner whose decision the next door forgets."""
    async def scenario():
        async with on:
            on.engine = lambda attempt: mcp(WRONG)
            assert await on.read(gets=WRONG) == "served"
            await on.compared()
            on.engine = lambda attempt: mcp(REPLY)
            before = DOOR.status()["withdrawn"]
            assert "$.reply.body:value" in before["read_memory"]["classes"]
            assert next_door().status()["withdrawn"] == before and await on.read() == "withdrawn"
            assert on.in_door == ["read_page"] * 2

            assert (await clear(b"read_memory")).json()["withdrawn"] == {} and await on.read() == "served"
            await on.compared()
            assert next_door().status()["withdrawn"] == {} and await on.read() == "served"
            await on.compared()

    asyncio.run(scenario())


IN_WORDS = "$.reply.body:value"
RELEASE = read_door_shadow.__version__


@pytest.fixture
def given_back(on, next_door, monkeypatch):
    """Runs ``then`` in the next release, with its door, after a door of this one served a wrong reply that a second read
    confirmed. A switch there needs ``enough`` comparisons."""
    def run(then, *, enough=3):
        async def scenario():
            async with on:
                on.engine = lambda attempt: mcp(WRONG)
                assert await on.read(gets=WRONG) == "served"
                await on.compared()
                assert await on.read() == "withdrawn"
                on.engine = lambda attempt: mcp(REPLY)
                monkeypatch.setattr(read_door_shadow, "ENOUGH_READS", enough)
                monkeypatch.setattr(read_door_shadow, "ENOUGH_REQUESTS", 1)
                with monkeypatch.context() as other:
                    other.setattr(read_door_shadow, "__version__", "99.0.0")
                    await then(next_door())
                next_door()
                assert await on.read() == "withdrawn", "the release that was wrong stays so"

        asyncio.run(scenario())

    return run


def test_the_next_release_answers_a_withdrawn_command_in_the_shadow_until_its_own_comparisons_are_clean(
    on, next_door, given_back, caplog
):
    """Catches an upgrade that serves a command again of which a wrong reply was confirmed, one that never brings it back,
    a smaller bar than the one of a switch, and a status that does not say what the switch does not show."""
    async def then(door):
        for compared in range(3):
            found = door.status()
            gone = found["withdrawn"]["read_memory"]
            assert gone["release"] == RELEASE and IN_WORDS in gone["classes"]
            assert gone["blocks_a_switch"] == [f"not known yet: {compared} of the 3 comparisons that firm evidence has",
                                               *["not known yet: 0 of the 1 different requests that firm evidence has"][compared:]]
            assert found["on_unproven"] == {}, "the status says it in one line"
            assert found["routes"]["tools"] == {} and found["shadowed"]["tools"] == {"read_page": "read_memory"}
            asked = len(on.in_door)
            assert await on.read() == "", "nobody offers it: the caller waits for the worker alone"
            await on.compared()
            assert len(on.in_door) == asked + 1, "control: the engine answered a copy"
        said = in_words(on, found)
        assert said.startswith("door healthy; the worker answers read_memory since ") and "2 of the 3 comparisons" in said
        assert f"in release {RELEASE}: this release runs it in the shadow" in said and "This is a warning" not in said

        found = door.status()
        assert found["withdrawn"] == {} and found["routes"]["tools"] == {"read_page": "read_memory"}
        assert found["shadowed"] == {"tools": {}, "paths": {}}, "an ingress that is told of none keeps the last ones"
        assert await on.read() == "served"
        await on.compared()
        assert next_door().status()["withdrawn"] == {} and await on.read() == "served", "the next door knows it"
        await on.compared()

    with caplog.at_level(logging.WARNING, logger="evermatter.read_door_process"):
        given_back(then)
    assert "event=read_door_serves_again command=read_memory because=its_own_comparisons" in caplog.messages


def test_a_page_too_many_that_nobody_decided_keeps_a_withdrawn_command_in_the_shadow(on, given_back, monkeypatch):
    """Catches a command that comes back by itself although a read of this release may have shown what the caller may not
    see. It forbids no switch that a person makes, and here no person looks."""
    async def then(door):
        monkeypatch.setattr(read_door_shadow, "NOT_COMPARED_IN_A_HUNDRED", 100)
        door.shadow.keep([read_door_shadow.Read(
            "read_memory", compared=read_door_shadow.Compared("store_moved", ("governance",)), moved=True)], [])
        for _ in range(3):
            assert await on.read() == ""
            await on.compared()
        found = door.status()
        assert found["withdrawn"]["read_memory"]["blocks_a_switch"] == [
            "governance differences that no second read confirmed: 1"]
        assert found["shadow"]["read_memory"]["this_release"]["blocks_a_switch"] == [], "control: nothing else is left"
        assert found["on_unproven"] == {}, "the status says it in one line"

    given_back(then)


def in_words(on, found):
    return read_door_supervisor.status(SimpleNamespace(
        read_door=SimpleNamespace(status=lambda: {"summary": "door healthy", "door": dict(found)}), ingress=on.ingress))["summary"]


def test_a_wrong_reply_in_the_shadow_of_the_next_release_keeps_the_command_there(on, given_back):
    async def then(door):
        for wrong in (False, True, False, False):
            on.engine = lambda attempt, wrong=wrong: mcp(WRONG if wrong else REPLY)
            assert await on.read() == ""
            await on.compared()
        assert IN_WORDS in door.status()["withdrawn"]["read_memory"]["blocks_a_switch"]
        assert await on.read() == ""
        await on.compared()

    given_back(then)


@pytest.mark.parametrize("decided", ["read_memory", "withdraw read_memory"])
def test_the_owner_decides_of_a_command_that_the_next_release_answers_in_the_shadow(
    on, next_door, clear, given_back, monkeypatch, decided
):
    """Catches an owner's word that waits for the comparisons, that the release after the next one forgets, or that a clean
    comparison overrules."""
    async def then(door):
        gone = (await clear(decided.encode())).json()["withdrawn"]
        if decided == "read_memory":
            assert gone == {} and await on.read() == "served"
            await on.compared()
        else:
            assert gone["read_memory"]["classes"] == [read_door.OWNER] and "release" not in gone["read_memory"]
            assert await on.read() == "withdrawn"
        with monkeypatch.context() as later:
            later.setattr(read_door_shadow, "__version__", "99.1.0")
            assert [found.get("release") for found in next_door().status()["withdrawn"].values()] == (
                [] if decided == "read_memory" else ["99.0.0"])

    given_back(then, enough=1000)


def test_a_command_that_no_switch_turns_on_is_not_held_over(on, given_back, monkeypatch):
    """Catches a status that calls a switch on that is not."""
    async def then(_door):
        monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "shadow")
        door = read_door_process.Door()
        try:
            door.warm()
            found = door.status()
            assert found["withdrawn"] == {} and found["shadowed"]["tools"] == {"read_page": "read_memory"}
        finally:
            door.shadow.close()
            monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "on")

    given_back(then)


def test_a_door_that_cannot_read_what_was_withdrawn_serves_nothing(on, next_door, clear, caplog):
    """Catches an unreadable store that counts as one without a withdrawal."""
    DOOR.shadow.withdraw("record_memory", "2026-01-01T00:00:00+00:00", ["truth"])
    with DOOR.shadow._connection as store:
        store.execute("UPDATE withdrawn SET classes = 'no list'")

    async def scenario():
        async with on:
            door = next_door(wait=False)
            while door.waiting != "withdrawals_unreadable":
                await asyncio.sleep(0.01)
            assert door.routes is None and door.status()["withdrawn"] is None
            assert await on.read() != "served" and on.in_door == [] and on.in_worker == ["read_page"]
            assert (await clear(b"record_memory")).status_code == 503

            with DOOR.shadow._connection as store:
                store.execute("UPDATE withdrawn SET classes = '[]'")
            while door.routes is None:
                await asyncio.sleep(0.01)
            assert list(door.status()["withdrawn"]) == ["record_memory"] and await on.read() == "served"
            await on.compared()

    with caplog.at_level(logging.WARNING, logger="evermatter.read_door_process"):
        asyncio.run(asyncio.wait_for(scenario(), 60))
    assert sum("cannot read what it gave back" in record.getMessage() for record in caplog.records) == 1


def test_a_withdrawal_that_the_store_does_not_take_holds_and_is_tried_again(on, next_door, clear, monkeypatch):
    """Catches a full disk that brings a wrong command back, now or with the next door, and one that lets the owner's
    decision hold for this door alone."""
    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")

    async def scenario():
        async with on:
            on.engine = lambda attempt: mcp(WRONG)
            with monkeypatch.context() as disk:
                disk.setattr(DOOR.shadow, "_decide", full)
                assert await on.read(gets=WRONG) == "served"
                await on.compared()
                assert await on.read() == "withdrawn" and list(DOOR.status()["withdrawn"]) == ["read_memory"]
                assert DOOR.shadow.withdrawn() == {}
            kept = DOOR.status()["withdrawn"]  # the manager asks for this every second
            assert DOOR.shadow.withdrawn() == kept != {}

            with monkeypatch.context() as disk:
                disk.setattr(DOOR.shadow, "_decide", full)
                assert (await clear(b"read_memory")).status_code == 503 and await on.read() == "withdrawn"
            assert next_door().status()["withdrawn"] == kept

    asyncio.run(scenario())


def test_the_owner_hears_that_the_store_did_not_take_a_withdrawal(on, next_door, clear, monkeypatch):
    """Catches a 200 for a decision that the next door does not know, and a repeated call that does not keep it."""
    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")

    async def scenario():
        async with on:
            with monkeypatch.context() as disk:
                disk.setattr(DOOR.shadow, "_decide", full)
                for _ in range(2):
                    told = await clear(b"withdraw read_memory")
                    assert told.status_code == 503 and told.json()["withdrawn_unkept"] == ["read_memory"]
                    assert await on.read() == "withdrawn" and on.in_door == [], "this door stops at once all the same"
                said = read_door_supervisor.status(SimpleNamespace(
                    read_door=SimpleNamespace(status=lambda: {"summary": "door healthy", "door": told.json()}),
                    ingress=on.ingress))
                assert "a door that starts again serves it" in said["summary"]
            assert next_door().status()["withdrawn"] == {}, "what the 503 means"

            done = await clear(b"withdraw read_memory")
            assert done.status_code == 200 and done.json()["withdrawn_unkept"] == []
            assert list(next_door().status()["withdrawn"]) == ["read_memory"] and await on.read() == "withdrawn"

    asyncio.run(scenario())


def test_one_served_reply_at_a_time_is_compared_and_the_next_much_later(on):
    """Catches a sample that takes the worker's time from the reads beside it."""
    async def scenario():
        async with on:
            goes_on = asyncio.Event()

            async def slow():
                await goes_on.wait()
                return mcp(REPLY)

            on.worker = slow
            assert [await on.read() for _ in range(5)] == ["served"] * 5
            await asyncio.sleep(0.2)
            assert on.in_worker == ["read_page"], "the others are not kept for later either"
            goes_on.set()
            await asyncio.gather(*on.door._copies)
            assert on.door._next_sample["read_memory"] - time.monotonic() > 5, "fifty times what the last one took"
            assert [await on.read() for _ in range(5)] == ["served"] * 5
            assert await on.read("query_records") == "served"
            await asyncio.gather(*on.door._copies)
            assert on.in_worker == ["read_page", "query_records"], "each command has its own pause"
            on.door._next_sample.clear()
            on.engine = passes_for("slots")
            assert await on.read() == "slots"
            on.engine = lambda attempt: mcp(REPLY)
            assert await on.read(client=recall_canary.CANARY_CLIENT_NAME) == "served"
            assert not on.door._copies, "the service's own canary reads for nobody"
            assert await on.read() == "served"
            assert (await on.compared())["sampled"] == 2, "a read that the door handed back uses up no sample"

    asyncio.run(scenario())
    assert on.door.status()["samples"] == {"kept": 3}


def test_a_reply_that_cannot_be_sent_does_not_end_the_sampling(on, monkeypatch):
    """Catches a caller whose connection breaks and leaves every later served reply without a comparison."""
    async def broken(_send, _reply):
        raise OSError("the connection broke")

    async def scenario():
        async with on:
            with monkeypatch.context() as breaks:
                breaks.setattr(service_ingress, "_send_whole", broken)
                with suppress(OSError, AssertionError):
                    await on.read()
            await on.compared()
            assert await on.read() == "served"
            assert (await on.compared())["same"]["count"] == 2

    asyncio.run(scenario())


def test_the_sample_rests_with_the_shadow_when_memory_is_short_or_the_door_is_late(on, monkeypatch):
    """Catches comparisons that go on while the machine has no room for them, and a rest that touches a caller."""
    async def scenario():
        async with on:
            monkeypatch.setattr(media_brakes, "short_of_memory", lambda: True)
            assert await on.read() == "served"
            monkeypatch.setattr(media_brakes, "short_of_memory", lambda: False)
            assert await on.read() == "served" and not on.in_worker
            assert on.door.status()["shadow"]["resting"]["reason"] == "memory"
            on.door._shadow_rests["read_memory"].until = 0.0
            assert await on.read() == "served"
            counted = await on.compared()
            assert counted["same"]["count"] == 1 and on.door._shadow_rests["read_memory"].reason is None
            assert counted["sampled"] == counted["answers"] == 2
            assert counted["not_wholly_compared"] == {"count": 1, "share": 0.5}
            assert not counted["handed_back"] and not DOOR.shadow.handed_back()

            async def silent(*_):
                await out_of_time()

            monkeypatch.setattr(Gate, "_shadow", silent)
            monkeypatch.setattr(read_door, "SETTLE_SECONDS", 0.05)
            for _ in range(3):
                assert await on.read() == "served"
                await on.compared()
            asked = len(on.in_worker)
            assert [await on.read() for _ in range(3)] == ["served"] * 3
            assert not on.door._copies and len(on.in_worker) == asked

    asyncio.run(scenario())
    found = on.door.status()
    assert found["samples"] == {"door_silent": 3, "kept": 1, "memory": 1}
    assert found["shadow"]["resting"]["reason"] == "deadlines" and found["resting"] == {}


def test_a_worker_that_does_not_answer_and_a_door_that_forgot_the_reply_end_the_comparison(on, monkeypatch):
    """Catches a sample that waits for ever, so that no other one ever begins."""
    monkeypatch.setattr(read_door, "SETTLE_SECONDS", 1)

    async def scenario():
        async with on:
            on.worker = out_of_time
            assert await on.read() == "served"
            assert (await on.compared())["not_compared"] == {"worker_unfinished": 1}
            on.worker = lambda: mcp(REPLY)
            with monkeypatch.context() as lost:
                lost.setattr(DOOR, "held", lambda _copy: None)  # another door than the one that served it
                assert await on.read() == "served"
                assert (await on.compared())["sampled"] == 1
            assert await on.read() == "served"
            found = await on.compared()
            assert found["sampled"] == found["answers"] == 3 and found["not_wholly_compared"]["count"] == 2

    asyncio.run(scenario())
    assert on.door.status()["samples"] == {"door_not_ready": 1, "kept": 2}
