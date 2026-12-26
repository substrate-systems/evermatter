"""What the retrieve hook fetches at the start of a chat and at each prompt leaves a row in the call ledger.

The service knows how long it worked on such a fetch. Only the hook knows whether the answer came before it gave
up, so its next request tells it. These tests follow that word: from the hook through the request to the row, and
from the row to the judge.
"""

from __future__ import annotations

import asyncio
import gc
import io
import json
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastmcp import Client
from starlette.testclient import TestClient
from test_hook_saved_level import _env, _Service

from evermatter import (
    call_ledger,
    hook_cadence_carrier,
    latency_watch,
    read_door,
    server,
    server_rest,
)
from evermatter._hooks import evermatter_continuation_checkpoint as checkpoint
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import authorization_transport
from evermatter.governance import principal as principal_module

KEY = "fetch-" + "rows-key"
TURN = "Compare the depot ledger with the carrier's statement"
HEADER, SESSION_HEADER = hook_cadence_carrier.FETCH_HEADER, hook_cadence_carrier.HEADER
NAMED = re.compile(r"(start|prompt|switch|level)\.[0-9a-f]{16}")
#: A reply that brings the session its context.
CONTEXT = {"map": {"ref": "evermatter://map", "generation": "map-1", "description": "Index.", "items": []}}


# --- the header --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("sent", "noted"), [
    ("start.00000000000000aa", {"for": "start", "id": "00000000000000aa"}),
    ("prompt.00000000000000aa,start.00000000000000ab.gave_up.7000.65, prompt.00000000000000ac.arrived.310.4", {
        "for": "prompt", "id": "00000000000000aa", "told": [
            {"for": "start", "id": "00000000000000ab", "outcome": "gave_up", "ms": 7000, "ago_s": 65},
            {"for": "prompt", "id": "00000000000000ac", "outcome": "arrived", "ms": 310, "ago_s": 4}]}),
    (None, {"for": "unknown"}),
    ("a title, start.00000000000000ab.in time.7000.65,start.zz.arrived.1.1", {"for": "unknown"}),
    ("prompt.00000000000000aa,start.00000000000000ab.arrived.300.86401", {"for": "prompt", "id": "00000000000000aa"}),
], ids=["one fetch", "with two ends", "an older hook", "text that is none of ours", "older than a day"])
def test_a_row_keeps_only_what_the_header_can_say(sent, noted) -> None:
    """Failure: free text from a request reaches the ledger, or an end that nobody can read counts as in time."""
    headers = {SESSION_HEADER: "1", **({HEADER: sent} if sent else {})}
    assert hook_cadence_carrier.fetch_note(headers) == noted
    assert hook_cadence_carrier.fetch_note({HEADER: sent or ""}) is None, "a caller that is not the hook"


def test_one_request_tells_of_a_limited_number_of_fetches() -> None:
    told = ",".join(f"prompt.{number:016x}.arrived.1.1" for number in range(40))
    note = hook_cadence_carrier.fetch_note({SESSION_HEADER: "1", HEADER: f"start.{1:016x},{told}"})
    assert len(note["told"]) == hook_cadence_carrier.MAX_TOLD


def test_the_hook_writes_the_header_that_the_service_reads() -> None:
    """The hook script cannot import the service, so its copies drift silently and every end stays unknown."""
    assert (hook._FETCH_HEADER, hook._FETCH_ENDS_TOLD, hook._FETCH_ENDS_SECONDS) == (
        HEADER, hook_cadence_carrier.MAX_TOLD, hook_cadence_carrier.TOLD_SECONDS)


# --- the hook ----------------------------------------------------------------------------------------------


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """Run the hook in this process, for a chat that starts or for its prompt, with short budgets."""
    monkeypatch.setattr(hook, "SESSION_START_BUDGET_SECONDS", 1.5)
    monkeypatch.setattr(hook, "SESSION_CONTEXT_BUDGET_SECONDS", 1.5)

    def once(service: _Service, *, start: bool = False, session: str = "chat-one") -> str:
        for name, value in _env(tmp_path, service.port, EVERMATTER_REST_API_KEY=KEY).items():
            monkeypatch.setenv(name, value)
        event = {"session_id": session, "cwd": str(tmp_path)} | (
            {"hook_event_name": "SessionStart", "source": "startup"} if start
            else {"hook_event_name": "UserPromptSubmit", "prompt": f"{TURN} and tell me what changed."})
        monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps(event)))
        assert hook.main(["--session-start"] if start else []) == 0
        return capsys.readouterr().out

    return once


def _ends(note: dict) -> list[tuple[str, str]]:
    return [(end["id"], end["outcome"]) for end in note.get("told", ())]


def _sent(service: _Service) -> list[dict]:
    """What each request says of the hook's fetches, as the service reads it."""
    return [hook_cadence_carrier.fetch_note(request["headers"]) for request in service.requests]


def test_the_next_fetch_tells_the_service_that_the_hook_gave_up_on_the_last_one(run, monkeypatch) -> None:
    """Failure: the service answers late, thinks that all is well, and the chat started without its context."""
    monkeypatch.setattr(hook, "SESSION_START_BUDGET_SECONDS", 0.3)
    with _Service([None, CONTEXT, CONTEXT, CONTEXT]) as service:
        assert run(service, start=True) == ""
        run(service)
        run(service, start=True, session="chat-two")
        run(service)
        start, prompt, second, last = _sent(service)

    assert [note["for"] for note in (start, prompt, second, last)] == ["start", "prompt", "start", "prompt"]
    assert len({note["id"] for note in (start, prompt, second, last)}) == 4
    assert "told" not in start
    [late] = prompt["told"]
    assert (late["id"], late["for"], late["outcome"]) == (start["id"], "start", "gave_up")
    assert 300 <= late["ms"] < 1500
    # Every session of this machine tells for all of them, and an end that a service has heard of is told no more.
    assert _ends(second) == [(prompt["id"], "arrived")]
    assert _ends(last) == [(second["id"], "arrived")]


def test_a_prompt_that_got_no_context_has_not_arrived_whatever_the_reason(run, monkeypatch) -> None:
    """Failure: the first answer after a give-up brings the saved level alone, or the hook pauses and asks nothing, and
    the mark counts these prompts as ones that got their context, or not at all."""
    monkeypatch.setattr(hook, "SESSION_CONTEXT_BUDGET_SECONDS", 0.3)
    clock = time.time()
    monkeypatch.setattr(hook.time, "time", lambda: clock)
    unchanged = {"map": {"generation": "map-1", "unchanged": True}}
    level = {"hook_cadence": {"level": "maximal", "source": "preference"}, "hook_cadence_only": True}
    with _Service([None, level, None, None, CONTEXT, unchanged, {"abstained": True}, CONTEXT, {}]) as service:
        run(service)  # the hook gives up
        monkeypatch.setattr(hook, "SESSION_CONTEXT_BUDGET_SECONDS", 1.5)
        run(service)  # so this one asks for the level alone
        monkeypatch.setattr(hook, "SESSION_CONTEXT_BUDGET_SECONDS", 0.3)
        run(service)
        run(service)
        for _ in range(3):
            run(service)  # the pause
        monkeypatch.setattr(hook, "SESSION_CONTEXT_BUDGET_SECONDS", 1.5)
        clock += hook.SESSION_FIRST_PAUSE_SECONDS + 1
        for _ in range(3):
            run(service)
        monkeypatch.setattr(hook, "_format_session_context", lambda *args, **more: ("", False, False, False))
        run(service)  # a new map that finds no room
        run(service, session="chat-two")
        sent = _sent(service)

    assert [note["for"] for note in sent] == ["prompt", "level", *["prompt"] * 7]
    paused = [end for end in sent[4]["told"] if end["outcome"] == "paused"]
    assert len(paused) == 3 and {(end["for"], end["ms"]) for end in paused} == {("prompt", 0)}
    ended = {name: outcome for note in sent for name, outcome in _ends(note)}
    assert [ended[note["id"]] for note in sent[:-1]] == [
        "gave_up", "no_context", "gave_up", "gave_up", "arrived", "arrived", "no_context", "no_context"]
    # An answer without context is still an answer: what its request told is told no more.
    assert _ends(sent[2]) == [(sent[1]["id"], "no_context")]


def test_an_end_is_told_until_a_service_has_answered(run) -> None:
    """Failure: a service that restarts takes the word with it, and the fetches that failed meanwhile vanish."""
    with _Service([]) as refusing:  # each request gets an error
        run(refusing)
        run(refusing, session="chat-two")
        first, second = _sent(refusing)
    with _Service([CONTEXT, CONTEXT]) as service:
        run(service, session="chat-three")
        run(service, session="chat-four")
        third, fourth = _sent(service)

    assert [end["outcome"] for end in third["told"]] == ["failed", "failed"]
    assert [end["id"] for end in third["told"]] == [first["id"], second["id"]]
    assert [end["id"] for end in fourth["told"]] == [third["id"]]


def test_a_hook_without_a_key_has_made_no_fetch(run, monkeypatch) -> None:
    """Failure: every chat on a machine without a service counts as one whose context came too late."""
    monkeypatch.setattr(hook, "_credentialed_lanes", lambda: iter(()))
    with _Service([]) as service:
        run(service, start=True)
    assert service.requests == [] and hook._fetch_ends() == {}


def test_a_fetch_that_fails_before_it_is_sent_has_not_arrived(run, monkeypatch) -> None:
    """Failure: a prompt without its context leaves no word, because the hook could not build the request."""
    def broken(*_args):
        raise ValueError("no such folder")

    with _Service([CONTEXT]) as service, monkeypatch.context() as failing:
        failing.setattr(hook, "attribution", broken)
        run(service)
    assert service.requests == [] and [end.split(".")[2] for end in hook._fetch_ends()] == ["failed"]


def test_a_file_that_another_chat_replaced_during_the_read_loses_no_end(run, monkeypatch) -> None:
    """Failure: the reader refuses a file that is no longer the one it opened, and the waiting ends are thrown away."""
    core = hook._state_core()
    read, reads = core.read_nudge_file, []

    def replaced(path, *args, **more):
        if path.name == "fetch_ends":
            reads.append(path)
            if len(reads) == 2:  # the first one is for the request, this one for the file
                raise PermissionError("redirected nudge state file")
        return read(path, *args, **more)

    with _Service([]) as refusing:
        run(refusing)
        monkeypatch.setattr(core, "read_nudge_file", replaced)
        run(refusing, session="chat-two")
        first, second = _sent(refusing)
    assert len(reads) == 3
    assert [end.split(".")[1] for end in hook._fetch_ends()] == [first["id"], second["id"]]


def test_the_hooks_file_stays_small_private_and_without_a_word_of_the_chat(run) -> None:
    """Failure: the file grows with each prompt, keeps what somebody wrote, or gets too long to read, so that a long
    time without the service leaves no word at all."""
    with _Service([CONTEXT] * 3) as service:
        run(service)
        path = hook._fetch_ends_path()
        old = f"prompt.{1:016x}.failed.12.{int(time.time()) - hook._FETCH_ENDS_SECONDS - 5}"
        waiting = [f"prompt.{number:016x}.failed.12.{int(time.time()) - 60}" for number in range(2, 500)]
        checkpoint.write_nudge_file(path, "".join(f"{line}\n" for line in [old, *waiting]).encode())
        run(service, session="chat-two")
        run(service, session="chat-three")
        told = [len(note.get("told", ())) for note in _sent(service)]

    assert told == [0, hook._FETCH_ENDS_TOLD, hook._FETCH_ENDS_TOLD]
    lines = path.read_text("ascii").splitlines()
    assert all(re.fullmatch(rf"-?{NAMED.pattern}\.(arrived|gave_up|failed)\.\d+(\.\d+)?", line) for line in lines)
    assert not any(f"{1:016x}" in line for line in lines), "an end of more than a day ago"
    assert path.stat().st_size < hook._FETCH_ENDS_MAX_BYTES * 0.6
    assert f"{499 - hook._FETCH_ENDS_TOLD:016x}" in str(lines), "the newest ones wait for the next fetches"
    assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("content", [
    b"\xff\x00\n", b"start.zz\n", b"x" * 40_000, b"start.00000000000000aa.arrived.1." + b"9" * 5000 + b"\n",
], ids=["bytes", "form", "size", "a number without an end"])
def test_a_damaged_file_costs_one_telling_at_most(run, content) -> None:
    """Failure: one bad write ends the telling for ever, or its bytes break the request of the prompt."""
    with _Service([CONTEXT] * 3) as service:
        run(service)
        checkpoint.write_nudge_file(hook._fetch_ends_path(), content)
        run(service, session="chat-two")
        run(service, session="chat-three")
        first, second, third = _sent(service)
    assert first["for"] == second["for"] == third["for"] == "prompt"
    assert "told" not in second
    assert [end["id"] for end in third["told"]] == [second["id"]]


# --- the service -------------------------------------------------------------------------------------------


@pytest.fixture
def built(vault, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "logs"))
    for name in ("EVERMATTER_DISABLE_CALL_LEDGER", "EVERMATTER_HOSTED_CELL", "EVERMATTER_CLOUD_CELL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", KEY)
    call_ledger.reset_chain_cache()
    yield server.build_server(require_auth=False)
    call_ledger.reset_chain_cache()


@pytest.fixture
def service(built) -> TestClient:
    return TestClient(built.http_app())


def _rows() -> list[dict]:
    authorization_transport._EXACT_OBSERVATIONS.join()  # the rows are written after the replies
    path = call_ledger.ledger_path()
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []


def _recall(client: TestClient, body: dict, *, key: str = KEY, route: str = "recall_context", **headers: str):
    return client.post(f"/api/{route}", json=body, headers={"Authorization": f"Bearer {key}", **headers})


def test_a_recall_over_rest_leaves_the_row_that_a_tool_call_leaves(service) -> None:
    """Failure: nobody can see how long the hook's fetches took, or the row holds what the person wrote."""
    correlation = str(uuid.uuid4())  # the service's outer layer gives each request one that brings none
    fetch = {SESSION_HEADER: "1", HEADER: f"start.{10:016x},prompt.{9:016x}.gave_up.800.30",
             "x-evermatter-request-id": correlation}
    began = time.perf_counter()
    assert _recall(service, {"turn": "", "client": "claude-code"}, **fetch).status_code == 200
    waited = (time.perf_counter() - began) * 1000
    assert _recall(service, {"turn": TURN}).status_code == 200

    hooked, agent = _rows()
    assert (hooked["tool"], hooked["rendering"], hooked["transport"], hooked["outcome"]) == (
        "activate_context", "recall_context", "rest", "ok")
    assert 0 < hooked["total_ms"] <= waited
    assert (hooked["implementation"], hooked["client_name"]) == ("python", "claude-code")
    assert hooked["release"] and hooked["request_id"] == correlation
    assert any(span["name"].startswith("command.") for span in hooked["spans"])
    assert hooked["hook_fetch"] == {"for": "start", "id": f"{10:016x}", "told": [
        {"for": "prompt", "id": f"{9:016x}", "outcome": "gave_up", "ms": 800, "ago_s": 30}]}
    assert "hook_fetch" not in agent
    # REST does not give these, and nothing may stand there as if it did.
    unknown = ("session_id", "client_version", "app_id", "caller_principal_hash", "protocol_version",
               "client_capabilities", "client_extensions", "budget", "access", "item_count", "activation_result",
               "refusal_holder")
    assert [name for row in (hooked, agent) for name in unknown if row.get(name) is not None] == []
    assert TURN not in json.dumps([hooked, agent]) and "depot" not in json.dumps(agent)
    assert call_ledger.verify(call_ledger.ledger_path()) == []


def test_a_refused_recall_leaves_a_row_and_a_wrong_key_none(service) -> None:
    """Failure: fetches that the service refuses are missing from the counts; or anybody can write rows."""
    assert _recall(service, {"turn": 7, "no_such_field": 1}, **{SESSION_HEADER: "1"}).status_code == 400
    assert _recall(service, {"turn": ""}, key="another").status_code == 401
    [row] = _rows()
    assert (row["outcome"], row["hook_fetch"]) == ("refused", {"for": "unknown"})
    assert row["error_code"]


def test_the_text_of_a_refused_argument_stays_out_of_the_row(service) -> None:
    """Failure: a request that the command has no such argument for writes its text into the ledger."""
    refused = {"turn": "", "path": "Notes/Depot ledger.md", "Depot ledger": True}
    assert _recall(service, refused, **{SESSION_HEADER: "1"}).status_code == 400
    [row] = _rows()
    assert row["outcome"] == "refused"
    assert "depot" not in json.dumps(row).lower()


def test_only_the_owners_hook_says_how_its_fetches_ended(service, monkeypatch) -> None:
    """Failure: another caller, or a program with that caller's sign-in, decides whether the owner's mark holds."""
    fetch = {SESSION_HEADER: "1", HEADER: f"start.{10:016x},start.{9:016x}.gave_up.7000.30"}
    with monkeypatch.context() as other:
        other.setattr(principal_module, "resolve_rest_principal", lambda scope: principal_module.RequestPrincipal(
            audience_id="another-reader", surface="rest", resolved=True, issuer_family="rest-cf-access"))
        with_header, without = _recall(service, {"turn": ""}, **fetch), _recall(service, {"turn": ""})
    assert with_header.status_code == without.status_code
    assert _recall(service, {"turn": ""}, **fetch).status_code == 200

    rows = _rows()
    assert [row.get("hook_fetch", {}).get("for") for row in rows] == [None, None, "start"]
    assert len({row["outcome"] for row in rows[:2]}) == 1


def test_other_commands_over_rest_leave_no_row(service) -> None:
    assert _recall(service, {"query": "metabolism", "mode": "keyword"}, route="ask_memory").status_code == 200
    assert _rows() == []


@pytest.mark.parametrize(("reason", "implementation"), [("args_unported", "fallback"), (read_door.NOT_A_READ, "python")])
def test_a_recall_that_the_engine_handed_back_says_so(service, reason, implementation) -> None:
    """Failure: a slow fallback counts as Python's own call, so the switch to the engine hides it."""
    passed = {"name": f"door.pass.{reason}", "ms": 12.0}
    reset = read_door.PASSED.set(passed)
    try:
        row = server_rest._RecallRow(SimpleNamespace(headers={}), "recall_context", ("turn",))
    finally:
        read_door.PASSED.reset(reset)
    with row.collecting():
        pass
    row.write(outcome="ok", duration_ms=40.0, request_id="r1")
    [written] = _rows()
    assert (written["implementation"], [span["name"] for span in written["spans"]]) == (implementation, [passed["name"]])


@pytest.fixture
def held_append(monkeypatch: pytest.MonkeyPatch):
    """A disk that stops: the append waits, with the ledger's lock taken, until the test sets this event. After 15 s it
    goes on by itself, so a service that waits for it fails the test's own check and not the time limit of the run."""
    let_go, append = threading.Event(), call_ledger.append_row
    by_itself = threading.Timer(15, let_go.set)
    by_itself.daemon = True

    def held(row, **more):
        if not let_go.is_set() and not by_itself.is_alive():
            by_itself.start()
        let_go.wait()
        append(row, **more)

    monkeypatch.setattr(call_ledger, "append_row", held)
    yield let_go
    by_itself.cancel()
    let_go.set()
    authorization_transport._EXACT_OBSERVATIONS.join()


async def _longest_stop_ms(work: Callable[[], Awaitable[None]]) -> float:
    """The longest time for which the event loop served nobody during the work, while another thread could run.

    A busy machine stops the whole process now and then, and that says nothing of a lock. So a second thread counts
    the time, in steps of 10 ms at most: it stands still with the process, and not with the loop."""
    ran = last = longest = 0.0
    done = False

    def count() -> None:
        nonlocal ran
        before = time.perf_counter()
        while not done:
            time.sleep(0.001)
            now = time.perf_counter()
            ran, before = ran + min(now - before, 0.01), now

    async def beat() -> None:
        nonlocal last, longest
        while not done:
            await asyncio.sleep(0.001)
            longest, last = max(longest, ran - last), ran

    counting = threading.Thread(target=count)
    gc.collect()
    gc.disable()  # a collection stops the loop too, and says nothing of the ledger
    counting.start()
    beating = asyncio.create_task(beat())
    try:
        await work()
        await asyncio.sleep(0.01)
    finally:
        done = True
        gc.enable()
    await beating
    counting.join()
    return longest * 1000


def _stop_of_a_hundred_recalls(service: TestClient, body: dict) -> float:
    """The longest stop of the loop while 100 recalls over REST come one after the other. Each has to be answered."""
    async def scenario() -> float:
        transport = httpx.ASGITransport(app=service.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            async def recall() -> int:
                reply = await client.post(
                    "/api/recall_context", json=body, headers={"Authorization": f"Bearer {KEY}"})
                return reply.status_code

            expected = await recall()  # the first one loads what every later one uses

            async def hundred() -> None:
                assert [await recall() for _ in range(100)] == [expected] * 100

            return await _longest_stop_ms(hundred)

    return asyncio.run(scenario())


@pytest.mark.parametrize("body", [{"turn": ""}, {"no_such_field": 1}], ids=["answered", "refused"])
def test_a_stopped_disk_holds_no_request_and_the_lost_rows_leave_a_mark(service, held_append, body) -> None:
    """Failure: the queue of rows is full, and the event loop waits for the disk with every caller of the service."""
    room = authorization_transport._EXACT_OBSERVATIONS.maxsize
    assert room < 100
    assert _stop_of_a_hundred_recalls(service, body) < 100
    assert not held_append.is_set() and call_ledger.last_append_failure() is not None

    held_append.set()
    # The one that was being written, and those that found room. The next row marks the rest beside the ledger.
    assert len(_rows()) == 1 + room
    assert call_ledger.gap_marker_path().exists()
    assert call_ledger.verify(call_ledger.ledger_path()) == []


def test_the_lost_row_of_a_saved_receipt_leaves_a_mark_too(vault, tmp_path, monkeypatch, held_append) -> None:
    """Failure: the transport hands a receipt's row to the same queue, finds no room there, and nothing says that a call
    is missing."""
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("EVERMATTER_DISABLE_CALL_LEDGER", raising=False)
    call_ledger.reset_chain_cache()
    queue = authorization_transport._EXACT_OBSERVATIONS
    authorization_transport.start_exact_observation_worker()  # a service starts it, and no test before this one has to
    queue.join()
    release = lambda: server._ExactReceiptTrace({}, time.perf_counter()).finish(refusal=None)  # noqa: E731
    release()
    while not queue.empty():
        time.sleep(0.01)  # until the append of that row is held
    assert call_ledger.last_append_failure() is None
    while authorization_transport.submit_exact_observation(lambda: None):
        pass
    release()
    assert not held_append.is_set() and call_ledger.last_append_failure() is not None

    held_append.set()
    queue.join()
    release()
    assert len(_rows()) == 2 and call_ledger.gap_marker_path().exists()


def test_the_measurement_sees_a_loop_that_waits_for_the_ledgers_lock(service, held_append, monkeypatch) -> None:
    """The control: with the lock of the append where the loss is noted, the test above has to fail."""
    monkeypatch.setattr(call_ledger, "_failure_lock", call_ledger._lock)

    def let_go_later() -> None:
        while not authorization_transport._EXACT_OBSERVATIONS.full():
            time.sleep(0.01)
        time.sleep(1)
        held_append.set()

    helper = threading.Thread(target=let_go_later, daemon=True)
    helper.start()
    assert _stop_of_a_hundred_recalls(service, {"no_such_field": 1}) > 100
    helper.join()


def test_a_stopped_disk_does_not_stop_the_loop_for_tool_calls(built, held_append) -> None:
    """Failure: one tool call that waits for its row stops the event loop, and with it every other caller."""
    async def scenario() -> float:
        async with Client(built) as client:
            async def calls() -> None:
                asked = [asyncio.create_task(client.call_tool("recall_context", {"turn": ""}, raise_on_error=False))
                         for _ in range(8)]
                await asyncio.sleep(3)
                held_append.set()
                await asyncio.gather(*asked)

            return await _longest_stop_ms(calls)

    assert asyncio.run(scenario()) < 100


def test_the_judge_hears_from_the_hook_that_a_chat_started_without_its_context(run, service, monkeypatch) -> None:
    """The whole way: the hook gives up, its next request says so, and the doctor's counts show it."""
    monkeypatch.setattr(hook, "SESSION_START_BUDGET_SECONDS", 0.3)
    level = {"hook_cadence_only": True}
    with _Service([None, CONTEXT, None, level, CONTEXT]) as stub:
        run(stub, start=True)
        run(stub)
        with monkeypatch.context() as impatient:
            impatient.setattr(hook, "SESSION_CONTEXT_BUDGET_SECONDS", 0.3)
            run(stub)
        run(stub)
        run(stub, start=True, session="chat-two")
    for request in stub.requests:
        kept = {name: value for name, value in request["headers"].items() if name.startswith("x-evermatter-hook")}
        assert _recall(service, {"turn": ""}, **kept).status_code == 200
    assert [row["hook_fetch"]["for"] for row in _rows()] == ["start", "prompt", "prompt", "level", "start"]

    judge = latency_watch.Judge()
    judge.catch_up()
    counts = {row["public"]: (row["recent_slow"], row["recent_calls"], row["not_told_yet"]) for row in judge.verdicts()
              if row["public"].endswith(" arrival")}
    assert counts == {"chat start arrival": (1, 1, 1), "prompt arrival": (2, 3, 0)}
