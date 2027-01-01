"""A recall gives out its once-only parts only with the reply that its caller gets, through both engines and in both forms."""

from __future__ import annotations

import asyncio
import contextvars
import json
import os
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import dreamer_fixture as fx
import pytest
from _public_call import public_call
from fastmcp import Client
from test_activate_context_surface import _surface_server
from test_late_recall import (  # noqa: F401 - the fixture is used by name
    _Held,
    _until_left_work_ends,
    short_deadline,
)
from test_read_door_recall import (  # noqa: F401 - the fixtures are used by name
    CLAIM,
    LOGGED,
    WORDS,
    connector,
    recall,
)
from test_read_door_recall import packet as door_packet
from test_read_door_serve import ask  # noqa: F401 - the fixture is used by name
from test_upkeep_activation_carrier import (  # noqa: F401 - the fixtures are used by name
    LATER,
    _clean,
    _quiet,
    clock,
    serving,
)
from test_working_set_learning import (  # noqa: F401 - the fixture is used by name
    SLED,
    learning_vault,
)

from evermatter import (
    capture_sweep,
    command_surface,
    due_state,
    episode_nudge,
    lexstore,
    query_log,
    recall_delivery,
    recall_summary,
    request_budget,
    served_context,
    upkeep,
    vocabulary_delta,
    working_set_heat,
    working_set_index,
    working_set_learning,
    working_set_runtime,
)
from evermatter.governance import egress
from evermatter.governance.principal import library_scope

TURN = "What is known about the harbour?"
ONCE = {"episode_due", "vocabulary_delta"}


def _as_caller(monkeypatch: pytest.MonkeyPatch, scope: str) -> None:
    monkeypatch.setattr(command_surface, "mcp_caller_identity", lambda: {
        "client_name": "chatgpt", "client_version": "1", "transport": "http", "session_id": None})
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: scope)


@pytest.fixture
def owing(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock, serving):  # noqa: F811
    """A connector whose next recall owes its caller an upkeep item, a vocabulary notice and the advice to save."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(query_log, "_disabled", lambda: False)
    monkeypatch.setattr(capture_sweep, "_proactive_capture_permitted", lambda: True)
    episode_nudge.reset_state()
    due_state.reset_emission_state()
    mcp = _surface_server(monkeypatch)

    _as_caller(monkeypatch, "principal:writer")

    async def promote():
        async with Client(mcp) as client:
            read = await client.call_tool(*public_call("schema_memory", {"subject": "relations", "operation": "inspect"}))
            await client.call_tool(*public_call("schema_memory", {
                "subject": "relations", "operation": "save", "expected_hash": read.structured_content["content_hash"],
                "proposal": {"upsert": {"vault.moors": {"parent": "relates_to", "description": "Moors at a berth."}}},
                "why": "Register a relation.",
            }))

    asyncio.run(promote())
    fx.build(tmp_path)
    lexstore.ensure_fresh(vault)
    working_set_runtime.reset_caches_for_tests()
    working_set_index.WorkingSetIndex(vault).rebuild()
    _quiet(vault, time.time())
    _quiet(vault, LATER)
    upkeep.reset_delivery_state()
    _as_caller(monkeypatch, "principal:reader")
    for _ in range(episode_nudge.EPISODE_NUDGE_ACTIVATIONS - 1):
        assert episode_nudge.on_activation(vault) is None
    yield mcp, vault
    episode_nudge.reset_state()
    due_state.reset_emission_state()


@pytest.fixture
def server(vault: Path, monkeypatch: pytest.MonkeyPatch):
    # Before the pages: it takes over the graph rebuild that a seeded vault starts.
    return _surface_server(monkeypatch)


def _call(mcp, held=None, **arguments) -> dict:
    """The reply of a recall. With `held` it is the late one, given back once the left work has ended too."""

    async def invoke():
        async with Client(mcp) as client:
            await client.list_tools()
            try:
                result = await client.call_tool(*public_call("activate_context", {"turn": TURN, "session": "one", **arguments}))
            finally:
                if held is not None:
                    assert held.reached.is_set()
                    held.free.set()
                    await _until_left_work_ends()
            return recall_summary.expand(result.structured_content)

    return asyncio.run(invoke())


def _rows(vault: Path) -> list[str]:
    """The ids of what was recorded as served."""
    path = served_context.sidecar_path(vault)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as kept:
        return [row[0] for row in kept.execute("SELECT id FROM served_context")]


def _nothing_was_given_out(vault: Path) -> None:
    assert upkeep.pending_deliveries() == [] and not upkeep._LAST_SEEN  # noqa: SLF001 - no session was opened
    assert _rows(vault) == []
    [(activations, _)] = episode_nudge._STATE.values()  # noqa: SLF001 - the recall was not counted
    assert activations == episode_nudge.EPISODE_NUDGE_ACTIVATIONS - 1


def _everything_is_given_out(vault: Path, packet: dict, detail: str) -> None:
    assert packet.keys() >= ONCE
    assert _rows(vault) == [packet["served_context_id"]]
    # The short form has no field for an upkeep item, so the item stays owed.
    shown = ((packet.get("diagnostics") or {}).get("upkeep") if isinstance(packet.get("diagnostics"), dict) else None
             ) or packet.get("upkeep")
    assert bool(shown) is bool(upkeep.pending_deliveries()) is (detail == "full")
    assert upkeep._LAST_SEEN  # noqa: SLF001


@pytest.mark.parametrize("detail", ["compact", "full"])
@pytest.mark.parametrize(("waits_at", "owner"), [
    ("guard_working_set", egress), ("emit_boundary_receipt", egress), ("begin_release", request_budget),
], ids=["filter", "receipt", "release"])
def test_a_left_recall_gives_out_nothing_and_the_next_one_gives_out_everything(
    owing, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short_deadline, waits_at: str, owner, detail: str,  # noqa: F811
) -> None:
    mcp, vault = owing
    with monkeypatch.context() as patched:
        late = _call(mcp, _Held(patched, waits_at, owner), response_detail=detail)

    assert late["user_summary"].startswith("Memory was not checked in time") and not late.keys() & ONCE
    assert "served_context_id" not in late
    _nothing_was_given_out(vault)
    # The log calls the left recall unfinished, never served.
    rows = [json.loads(line) for line in (tmp_path / "logs" / "activations.jsonl").read_text().splitlines()]
    assert [(row["outcome"], row["error_code"]) for row in rows] == [("error", "ReadBudgetExhausted")]

    monkeypatch.delenv(request_budget.BUDGET_ENV_VAR)
    request_budget.reset_resolution_cache()
    _everything_is_given_out(vault, _call(mcp, response_detail=detail), detail)


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_what_another_reply_gave_out_first_leaves_this_one(
    owing, monkeypatch: pytest.MonkeyPatch, detail: str,
) -> None:
    mcp, vault = owing
    record = recall_delivery.Queue.record
    fitted: list[set[str]] = []

    def other_reply() -> None:
        with library_scope():
            other = {"budget": {"limit_chars": 4000, "used_chars": 0}, "recent_context": []}
            upkeep.for_packet(vault, other, session="one")
            vocabulary_delta.for_packet(vault, other, session="one")
            assert other.keys() >= {"upkeep", "vocabulary_delta"} and episode_nudge.on_activation(vault)

    def after_the_other(queue, packet, reply=None):
        fitted.append(set(packet if reply is None else reply))
        contextvars.Context().run(other_reply)
        return record(queue, packet, reply)

    monkeypatch.setattr(recall_delivery.Queue, "record", after_the_other)
    packet = _call(mcp, response_detail=detail)

    assert fitted[0] >= ONCE, "the fit left them in, so only the record can take them out"
    assert not packet.keys() & (ONCE | {"upkeep"})
    assert len(upkeep.pending_deliveries()) == 1
    assert _rows(vault) == [packet["served_context_id"]]


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_an_id_whose_row_cannot_be_written_leaves_the_reply(
    owing, monkeypatch: pytest.MonkeyPatch, detail: str,
) -> None:
    mcp, _ = owing
    monkeypatch.setattr(served_context, "record", lambda *_args, **_kwargs: None)

    packet = _call(mcp, response_detail=detail)

    assert packet["abstained"] is False
    assert not packet.keys() & {"served_context_id", "served_context_evidence"}
    # The short form shows no diagnostics.
    assert ("served_context_unrecorded" in json.dumps(packet)) is (detail == "full")


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_a_left_recall_of_the_older_form_neither_advises_nor_marks_its_session(
    server, learning_vault: Path, monkeypatch: pytest.MonkeyPatch, short_deadline, detail: str,  # noqa: F811
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")
    asked = {"turn": "weiter mit dem Schlitten", "anchor": SLED, "response_detail": detail}
    # The first recall of a process also loads what later ones share, so its time says nothing here.
    _call(server, session="other")
    before = working_set_heat.load(learning_vault).sessions
    with monkeypatch.context() as patched:
        late = _call(server, _Held(patched, "begin_release", request_budget), **asked)

    assert late["user_summary"].startswith("Memory was not checked in time") and "learning" not in late
    [missed] = working_set_learning.misses(learning_vault)
    assert missed.advised_ns == 0
    assert working_set_heat.load(learning_vault).sessions == before

    monkeypatch.delenv(request_budget.BUDGET_ENV_VAR)
    request_budget.reset_resolution_cache()
    assert _call(server, **asked)["learning"]["observed"]["misses"] == 2
    [told] = working_set_learning.misses(learning_vault)
    assert told.advised_ns > 0
    assert len(working_set_heat.load(learning_vault).sessions) == len(before) + 1


@pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")
@pytest.mark.parametrize("detail", ["compact", "full"])
def test_a_recall_of_the_door_that_was_left_gives_out_nothing(
    ask, connector, monkeypatch: pytest.MonkeyPatch, detail: str,  # noqa: F811
) -> None:
    claimed: list[str] = []
    monkeypatch.setattr(due_state, "claim", lambda _scope, value, **_: claimed.append(value) or True)

    def asked(before_append: Callable[[], object] = lambda: None):
        budget = request_budget.RequestBudget(seconds=60)
        token = request_budget.set_current(budget)
        try:
            return connector(door_packet(vocabulary_delta=dict(WORDS)), intents=[CLAIM, LOGGED], before_append=lambda: before_append() and budget.leave(),
                             arguments={"max_chars": 8000, "response_detail": detail})
        finally:
            request_budget.reset_current(token)

    with pytest.raises(request_budget.ReadBudgetExhausted):
        asked(lambda: True)
    left = ask.attempts[-1]
    assert not claimed
    assert not {intent["kind"] for intent in left.intents} & {"served_context", "query_log", "recalled"}
    assert not episode_nudge._STATE and not upkeep._LAST_SEEN  # noqa: SLF001

    way, reply, _ = asked()
    assert way == "served" and claimed == [CLAIM["value"]]
    assert reply["vocabulary_delta"] == WORDS and reply["served_context_id"]
    assert {intent["kind"] for intent in ask.attempts[-1].intents} >= {"served_context", "query_log"}
