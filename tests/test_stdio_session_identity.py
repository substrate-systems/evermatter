"""One MCP session identity per stdio connection, through a real stdio server.

`mcp` builds a new connection object for every request on stdio, so FastMCP's own
`session_id` is a fresh value on every call there. These tests run `python -m evermatter
--transport stdio` as a subprocess and drive it with a FastMCP client, because the
defect lives in that pairing and an in-process stub cannot reproduce it. A server
process takes several seconds to start, so the tests open as few connections as they can.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from _public_call import public_call
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
from test_due_state_stale_reuse import _prediction
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixture's dependency
)
from test_vault_store_migration import build_indexes, migrate_apply, stop_writer
from test_vault_store_migration import vault as store_vault  # noqa: F401

from evermatter import due_state

pytestmark = pytest.mark.timeout(240)


@pytest.fixture
def stdio_env(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The test-isolated environment the server subprocess inherits, with its own call ledger."""
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_DISABLE_CALL_LEDGER", raising=False)
    return dict(os.environ)


def _ledger_rows(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "ledger" / "ledger.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


async def _connection(env: dict[str, str], work: Callable[[Client], Awaitable[Any]]) -> Any:
    """Open one stdio connection (one server process), run `work` on it, and close it."""
    transport = StdioTransport(
        command=sys.executable, args=["-m", "evermatter", "--transport", "stdio"], env=env,
        # The default is this process's own stderr, which a test that captures it gives no file number.
        log_file=Path(env["EVERMATTER_CALL_LEDGER_DIR"]).with_name("server.log"),
    )
    async with Client(transport) as client:
        return await work(client)


def _in_connection(env: dict[str, str], work: Callable[[Client], Awaitable[Any]]) -> Any:
    return asyncio.run(_connection(env, work))


def _backlog(vault: Path) -> None:
    """Items that are due, more than any other category of the vault has: the core reply names the largest ones."""
    for number in range(12):
        _prediction(vault, f"backlog-{number}", check_by="2026-08-01")


def _names_the_backlog(reply: dict[str, Any]) -> bool:
    return reply["due_state"]["visible_outstanding"].get("prediction_window") == [12, 12]


def test_every_call_on_one_stdio_connection_reports_one_session(
    stdio_env: dict[str, str], tmp_path: Path
) -> None:
    async def three_calls(client: Client) -> None:
        for _ in range(3):
            await client.call_tool(*public_call("bootstrap", {}), raise_on_error=False)

    _in_connection(stdio_env, three_calls)

    rows = _ledger_rows(tmp_path)
    assert [row["transport"] for row in rows] == ["stdio"] * 3
    assert rows[0]["session_id"]
    assert {row["session_id"] for row in rows} == {rows[0]["session_id"]}
    assert {row["caller_principal_hash"] for row in rows} == {f"session:{rows[0]['session_id']}"}


def test_a_notice_one_stdio_connection_created_is_told_to_the_next_connection_not_to_itself(
    stdio_env: dict[str, str], tmp_path: Path
) -> None:
    async def create_then_read(client: Client) -> dict[str, int]:
        operation = {
            "kind": "create-entity",
            "entity_type": "concept",
            "name": "Tidal Ledger",
            "summary": "A synthetic accounting concept used to exercise promotions.",
        }
        for _ in range(60):
            created = await client.call_tool(
                *public_call("change_connections", {"operation": operation}), raise_on_error=False
            )
            outcome = (created.structured_content or {}).get("result") or {}
            if (outcome.get("error") or {}).get("code") != "MUTATION_WARMING":
                break
            await asyncio.sleep(1)
        assert outcome and "error" not in outcome, outcome
        return await read(client)

    async def read(client: Client) -> dict[str, int]:
        result = await client.call_tool(
            *public_call("bootstrap", {"section": "epistemics"}), raise_on_error=False
        )
        block = (result.structured_content or {}).get("due_state") or {}
        return dict(block.get("categories") or {})

    creator = _in_connection(stdio_env, create_then_read)
    second = _in_connection(stdio_env, read)

    assert "recent_promotions" not in creator, "the creating connection never counts its own entry"
    assert second.get("recent_promotions") == 1, "the next connection is told"
    sessions = [row["session_id"] for row in _ledger_rows(tmp_path)]
    # A warming retry adds creator rows, so compare the creator's rows as a set.
    assert set(sessions[:-1]) == {sessions[0]} != {sessions[-1]}, "two connections are two sessions"


def test_the_first_start_reply_of_a_new_stdio_process_carries_the_due_list(
    stdio_env: dict[str, str], vault: Path
) -> None:
    """Defect: a local client starts a server process for each conversation, and in file mode nothing built the due
    list before the first start reply. So that reply said that the list is being built, in every conversation."""
    _backlog(vault)
    stdio_env.pop("EVERMATTER_SYNC_DUE_STATE_WARM")  # The suite's switch: the service builds in the background.

    waited = []
    for seconds in (1, 2, 4, 8, 16, 32):
        # A process of its own for each wait, on a vault that no process has read before: only the first reply counts.
        due_state.state_path(vault).unlink(missing_ok=True)

        async def first_reply(client: Client, seconds: int = seconds) -> dict[str, Any]:
            await asyncio.sleep(seconds)
            result = await client.call_tool(*public_call("bootstrap", {}), raise_on_error=False)
            return result.structured_content or {}

        reply = _in_connection(stdio_env, first_reply)
        if "due_state" in reply:
            assert _names_the_backlog(reply), reply["due_state"]
            return
        assert reply.get("due_state_unavailable") == "being_built", reply
        waited.append(seconds)
    raise AssertionError(f"no first reply carried the list, after {waited} seconds")


@pytest.fixture(params=["files", "a store"])
def client_vault(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, dict[str, str]]:
    """A vault with one item that is due, and the environment of the server processes of its local client."""
    stored = request.param == "a store"
    vault = request.getfixturevalue("store_vault" if stored else "vault")
    _backlog(vault)
    if stored:
        build_indexes(vault)
        assert migrate_apply(vault) == 0
        stop_writer()
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
    return vault, dict(os.environ)


@pytest.mark.parametrize("pause", [0, 5], ids=["at once", "after a pause"])
def test_each_conversation_over_stdio_has_the_due_list_in_its_first_call(
    client_vault: tuple[Path, dict[str, str]], pause: int
) -> None:
    """Defect: each process waited for its own background to build the list, and a conversation that asked before that
    got none. A client starts a process for each conversation and asks once, so no conversation had the list."""
    vault, env = client_vault

    async def first_call(client: Client) -> dict[str, Any]:
        await asyncio.sleep(pause)
        result = await client.call_tool(*public_call("bootstrap", {}), raise_on_error=False)
        return result.structured_content or {}

    async def first_conversation(client: Client) -> dict[str, Any]:
        reply = await first_call(client)
        # The projection, which every later process reads, is written while the person works on.
        for _ in range(600):
            if due_state.state_path(vault).is_file():
                return reply
            await asyncio.sleep(0.1)
        raise AssertionError("the first conversation left no projection")

    async def two_conversations(client: Client) -> list[dict[str, Any]]:
        return [await first_call(client), await _connection(env, first_call)]

    replies = [_in_connection(env, first_conversation)]
    assert "due_state" in replies[0] or replies[0]["due_state_unavailable"] == "being_built", replies[0]
    replies = [_in_connection(env, first_call), *_in_connection(env, two_conversations)]
    assert [reply.get("due_state_unavailable") for reply in replies] == [None] * 3
    assert all(map(_names_the_backlog, replies)), [reply["due_state"] for reply in replies]
