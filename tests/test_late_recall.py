"""A recall answers at its deadline, whatever its stages wait for, and an overrun leaves a record of its threads."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from _public_call import public_call
from fastmcp import Client
from test_activate_context_surface import TURN, _surface_server
from test_working_set_index import _seed_planning, _seed_structure

from evermatter import (
    call_ledger,
    late_recall,
    lexstore,
    query_log,
    recall_summary,
    request_budget,
    served_context,
    server,
    thread_dump,
    working_set_index,
    working_set_runtime,
    writer_lease,
)
from evermatter.governance import egress


@pytest.fixture
def short_deadline(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(request_budget.BUDGET_ENV_VAR, "2")
    monkeypatch.setattr(late_recall, "GRACE_SECONDS", 0.2)
    request_budget.reset_resolution_cache()
    yield 2.0
    request_budget.reset_resolution_cache()


_warmed: list[bool] = []


@pytest.fixture
def mcp(vault: Path, monkeypatch: pytest.MonkeyPatch):
    # The server first: it takes over the graph rebuild that a seeded vault starts.
    built = _surface_server(monkeypatch)
    _seed_structure(vault)
    _seed_planning(vault)
    lexstore.ensure_fresh(vault)
    working_set_runtime.reset_caches_for_tests()
    working_set_index.WorkingSetIndex(vault).rebuild()
    if not _warmed:
        # The first recall of a process loads much code. Within a short deadline it may never reach the step under test.
        async def warm() -> None:
            async with Client(built) as client:
                await _recall(client)

        with monkeypatch.context() as patch:
            patch.setenv(request_budget.BUDGET_ENV_VAR, "60")
            request_budget.reset_resolution_cache()
            asyncio.run(warm())
        request_budget.reset_resolution_cache()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{served_context.sidecar_path(vault)}{suffix}").unlink(missing_ok=True)
        _warmed.append(True)
    return built


class _Held:
    """A step of the release that waits for something that never looks at the clock, until `free` is set."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, step: str = "guard_working_set", owner: object = egress) -> None:
        self.free = threading.Event()
        self.reached = threading.Event()
        runs = getattr(owner, step)

        def waits_for_a_held_lock(*args, **kwargs):
            self.reached.set()
            assert self.free.wait(30)
            return runs(*args, **kwargs)

        monkeypatch.setattr(owner, step, waits_for_a_held_lock)


async def _recall(client: Client, **arguments):
    result = await client.call_tool(*public_call("activate_context", {"turn": TURN, **arguments}))
    return recall_summary.expand(result.structured_content)


async def _until_left_work_ends() -> None:
    for _ in range(200):
        if not late_recall._left_work:  # noqa: SLF001
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the left recall never ended")


def test_a_recall_whose_stage_never_looks_at_the_clock_answers_at_its_deadline(
    mcp, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short_deadline: float,
) -> None:
    logs = tmp_path / "logs"
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(logs))
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(logs))
    monkeypatch.delenv("EVERMATTER_DISABLE_CALL_LEDGER", raising=False)
    monkeypatch.setattr(query_log, "_disabled", lambda: False)
    call_ledger.reset_chain_cache()
    held = _Held(monkeypatch)

    async def invoke():
        async with Client(mcp) as client:
            started = time.monotonic()
            try:
                packet = await _recall(client, continuity="held-token", response_detail="full")
                took = time.monotonic() - started
                rows = (logs / "ledger.jsonl").read_text().splitlines()
            finally:
                held.free.set()
            await _until_left_work_ends()
            return packet, took, rows

    try:
        packet, took, rows = asyncio.run(invoke())
    finally:
        call_ledger.reset_chain_cache()

    assert held.reached.is_set()
    assert took < short_deadline + 3
    assert packet["abstained"] is True
    assert packet["user_summary"].startswith("Memory was not checked in time, so it is not known what it holds on this.")
    assert packet["limits"] == ["Nothing in memory was checked: the time ran out first."]
    assert packet["next_action"]["state"] == "unfinished"
    assert "search_memory" in packet["next_action"]["say"]
    assert packet["next_action"]["say"] in packet["user_summary"]
    assert packet["continuity"] == "held-token"
    assert packet["request_budget"]["truncated"] == [late_recall.STAGE]
    # The caller was answered before the stage ended, so the row is there and nothing counts as served.
    (row,) = [json.loads(line) for line in rows]
    assert row["outcome"] == "abstained" and row["activation_result"]["budget_limited"] is True
    assert not served_context.sidecar_path(vault).exists()
    assert len((logs / "ledger.jsonl").read_text().splitlines()) == 1


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_a_late_reply_to_an_empty_turn_names_no_search(
    mcp, monkeypatch: pytest.MonkeyPatch, short_deadline: float, detail: str,
) -> None:
    held = _Held(monkeypatch)

    async def invoke():
        async with Client(mcp) as client:
            try:
                return await _recall(client, turn="", continuity="held-token", response_detail=detail)
            finally:
                held.free.set()
                await _until_left_work_ends()

    packet = asyncio.run(invoke())
    assert held.reached.is_set()
    assert packet["user_summary"] == "Memory was not checked in time, so it is not known what it holds."
    assert "next_action" not in packet
    assert packet["continuity"] == "held-token"


def test_a_late_reply_waits_for_no_shared_worker_thread(
    mcp, monkeypatch: pytest.MonkeyPatch, short_deadline: float,
) -> None:
    held = _Held(monkeypatch)

    async def invoke():
        async with Client(mcp) as client:
            # The client reads the reply's schema from this list, which a server sends from a shared thread.
            await client.list_tools()
            recall = asyncio.create_task(_recall(client))
            async with anyio.create_task_group() as others:
                try:
                    while not held.reached.is_set():
                        await asyncio.sleep(0.01)
                    shared = anyio.to_thread.current_default_thread_limiter()
                    for _ in range(int(shared.available_tokens)):
                        others.start_soon(anyio.to_thread.run_sync, held.free.wait, 30)
                    while shared.available_tokens:
                        await asyncio.sleep(0.01)
                    done, _ = await asyncio.wait({recall}, timeout=short_deadline + 5)
                    assert done
                    return recall.result()
                finally:
                    held.free.set()

    packet = asyncio.run(invoke())
    assert packet["user_summary"].startswith("Memory was not checked in time")


def test_a_recall_that_ends_in_time_is_not_changed(mcp) -> None:
    async def invoke():
        async with Client(mcp) as client:
            return await _recall(client)

    packet = asyncio.run(invoke())
    assert packet["abstained"] is False
    assert not late_recall._left_work  # noqa: SLF001

    # Every recall has a row of its own. The rest is the reply of a server that never leaves a recall.
    mcp.middleware[:] = [part for part in mcp.middleware if not isinstance(part, server.RecallDeadlineMiddleware)]
    before = asyncio.run(invoke())
    assert packet.pop("served_context_id") != before.pop("served_context_id")
    assert packet == before


def test_a_write_that_outlasts_the_deadline_is_waited_for(
    mcp, vault: Path, monkeypatch: pytest.MonkeyPatch, short_deadline: float,
) -> None:
    dispatch = writer_lease.invoke_command

    def slow(*args, **kwargs):
        written = dispatch(*args, **kwargs)
        time.sleep(short_deadline + late_recall.GRACE_SECONDS + 0.5)
        return written

    monkeypatch.setattr(writer_lease, "invoke_command", slow)

    async def invoke():
        async with Client(mcp) as client:
            return await client.call_tool(*public_call("connect_memory", {
                "operation": "create-entity", "entity_type": "concept", "name": "Tidal Ledger",
                "summary": "A list of tides.",
            }))

    written = asyncio.run(invoke())
    assert "Tidal Ledger" in json.dumps(written.structured_content)
    assert "not checked in time" not in json.dumps(written.structured_content)
    assert not late_recall._left_work  # noqa: SLF001


def test_left_work_that_fails_ends_no_other_recall(
    mcp, monkeypatch: pytest.MonkeyPatch, short_deadline: float, caplog,
) -> None:
    release = request_budget.begin_release

    def fails():
        raise ValueError("the release failed")

    monkeypatch.setattr(request_budget, "begin_release", fails)
    held = _Held(monkeypatch, "begin_release", request_budget)

    async def invoke():
        async with Client(mcp) as client:
            late = await _recall(client)
            assert held.reached.is_set()
            monkeypatch.setattr(request_budget, "begin_release", release)
            monkeypatch.delenv(request_budget.BUDGET_ENV_VAR)
            request_budget.reset_resolution_cache()
            other = asyncio.create_task(_recall(client))
            await asyncio.sleep(0)
            held.free.set()
            await _until_left_work_ends()
            return late, await other, await _recall(client)

    with caplog.at_level(logging.WARNING):
        late, during, after = asyncio.run(invoke())
    assert late["abstained"] is True
    assert during["abstained"] is False and after["abstained"] is False
    assert [record for record in caplog.records if "after its caller was answered" in record.getMessage()]


def test_one_of_leaving_and_releasing_wins() -> None:
    left = request_budget.RequestBudget(seconds=1)
    assert left.leave() is True
    assert left.begin_release() is False

    releasing = request_budget.RequestBudget(seconds=1)
    assert releasing.begin_release() is True
    assert releasing.leave() is False

    for _ in range(200):
        budget = request_budget.RequestBudget(seconds=1)
        together = threading.Barrier(2)
        won: dict[str, bool] = {}

        def ask(name, call, together=together, won=won):
            together.wait()
            won[name] = call()

        threads = [threading.Thread(target=ask, args=(name, getattr(budget, name))) for name in ("leave", "begin_release")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert won["leave"] is not won["begin_release"]


def test_a_child_budget_leaves_with_its_call() -> None:
    call = request_budget.RequestBudget(seconds=5)
    token = request_budget.set_current(call)
    try:
        with request_budget.capped(1):
            assert request_budget.caller_left() is False
            call.leave()
            assert request_budget.caller_left() is True
            with pytest.raises(request_budget.ReadBudgetExhausted):
                request_budget.begin_release()
    finally:
        request_budget.reset_current(token)


def test_a_recall_that_gives_out_its_notices_is_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(late_recall, "GRACE_SECONDS", 0.05)
    budget = request_budget.RequestBudget(seconds=0.05)

    async def releases():
        assert budget.begin_release()
        await asyncio.sleep(0.4)
        return "the recall"

    assert asyncio.run(late_recall.ended_or_left(releases(), budget)) == (True, "the recall")


def test_left_work_that_fails_is_logged_once(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    monkeypatch.setattr(late_recall, "GRACE_SECONDS", 0.05)

    async def invoke():
        async def fails():
            await asyncio.sleep(0.3)
            raise ValueError("private text")

        async def stops():
            await asyncio.sleep(0.3)
            raise request_budget.ReadBudgetExhausted()

        for work in (fails(), stops()):
            assert await late_recall.ended_or_left(work, request_budget.RequestBudget(seconds=0.05)) == (False, None)
        await _until_left_work_ends()

    with caplog.at_level(logging.WARNING):
        asyncio.run(invoke())
    messages = [record.getMessage() for record in caplog.records if "after its caller was answered" in record.getMessage()]
    assert len(messages) == 1 and "ValueError" in messages[0]
    assert "private text" not in caplog.text


def _wait_for(condition, seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_late_recalls_leave_one_pair_of_dumps_that_names_the_waiting_function(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(late_recall, "DUMP_AFTER_SECONDS", (0.05, 0.25))
    written: list[Path] = []

    def write() -> Path:
        # Dumps of one second share a name, so each goes to a directory of its own.
        path = thread_dump.write_dump(tmp_path / str(len(written)), prefix="late-recall-", keep=10)
        written.append(path)
        return path

    watch = late_recall.Watch(write)
    free = threading.Event()

    def waits_inside_a_stage() -> None:
        private = "the person's own words"
        assert private and free.wait(30)

    recall = threading.Thread(target=waits_inside_a_stage)
    recall.start()
    try:
        ends = [watch.start(time.monotonic()) for _ in range(10)]
        _wait_for(lambda: len(written) == 2)
        time.sleep(0.3)
        assert len(written) == 2
        for end in ends:
            end()
    finally:
        free.set()
        recall.join()
    for path in written:
        text = path.read_text()
        assert "waits_inside_a_stage" in text
        assert "the person's own words" not in text.replace('private = "the person\'s own words"', "")


def test_a_dump_of_a_stuck_recall_names_no_word_and_no_page_of_the_person(
    mcp, vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short_deadline: float,
) -> None:
    written: list[Path] = []
    monkeypatch.setattr(late_recall, "DUMP_AFTER_SECONDS", (0.3, 60))
    monkeypatch.setattr(late_recall, "readiness", SimpleNamespace(runtime_managed=lambda: True))
    monkeypatch.setattr(late_recall, "WATCH", late_recall.Watch(
        lambda: written.append(thread_dump.write_dump(tmp_path / "dumps", prefix="late-recall-", keep=10))))
    held = _Held(monkeypatch)

    async def invoke():
        async with Client(mcp) as client:
            try:
                await _recall(client)
                await asyncio.to_thread(_wait_for, lambda: written)
            finally:
                held.free.set()
                await _until_left_work_ends()

    asyncio.run(invoke())
    [path] = written
    text = path.read_text()
    assert "waits_for_a_held_lock" in text
    assert TURN not in text and str(vault) not in text


def test_a_recall_that_ended_leaves_no_dump(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(late_recall, "DUMP_AFTER_SECONDS", (0.05, 0.1))
    written: list[int] = []
    watch = late_recall.Watch(lambda: written.append(1))
    watch.start(time.monotonic())()
    time.sleep(0.3)
    assert written == []


def test_a_dump_that_cannot_be_written_stops_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(late_recall, "DUMP_AFTER_SECONDS", (0.02, 0.05))
    tried: list[int] = []

    def fails() -> None:
        tried.append(1)
        raise OSError("disk full")

    end = late_recall.Watch(fails).start(time.monotonic())
    _wait_for(lambda: len(tried) == 2)
    end()
