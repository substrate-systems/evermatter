"""The count of calls by client, kind and outcome, and the owner's read of it (OpenSpec
make-valid-requests-succeed-first-time 2.1 and 2.2).

Each case drives a surface that people use and reads the totals as the owner does. Each names the failure that it
catches. All names and sites are invented, except the sign-in addresses of the two chat apps.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import httpx
import pytest
import test_mcp_client_census as census
from _public_call import public_call
from fastmcp import Client
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl
from test_cloud_home_facts import _call as cell_call
from test_cloud_home_facts import cell as cell  # noqa: F401
from test_collection_store_service import _store_thread_held_with_intake_on
from test_collection_store_service import service as service  # noqa: F401
from test_collection_store_writer import CID
from test_collection_store_writer import store as store  # noqa: F401
from test_records_receipt_names_the_row import served as served  # noqa: F401
from test_rest_api import _client as rest_client
from test_session_oauth import FakeAuthority, FakeRecord, _proxy

from evermatter import (
    call_outcomes,
    commands,
    metrics,
    product_invoke,
    server,
    state_paths,
    write_intake,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import (
    most_restrictive_principal,
    owner_principal,
    request_scope,
)

CLAUDE_AI_RETURN = "https://claude.ai/api/mcp/auth_callback"
CHATGPT_RETURN = "https://chatgpt.com/connector/oauth/abc"


@pytest.fixture(autouse=True)
def _no_count_of_another_test(monkeypatch):
    call_outcomes.flush()
    monkeypatch.setattr(call_outcomes, "_pending", {})
    monkeypatch.setattr(call_outcomes, "_swept", set())
    yield
    call_outcomes.flush()


def _read(vault: Path, section: str = "call_counts") -> dict:
    with request_scope(owner_principal(surface="mcp")):
        return commands.op_bootstrap(vault, section=section)["call_counts"]


def _outcomes(vault: Path, tool: str, operation: str | None = None) -> dict[str, int]:
    """How often each outcome was counted for one tool, or for one of its operations."""
    found: dict[str, int] = {}
    for row in _read(vault)["by_kind"]:
        if row["tool"] == tool and operation in (None, row.get("operation")):
            for outcome in call_outcomes.OUTCOMES:
                if outcome in row:
                    found[outcome] = found.get(outcome, 0) + row[outcome]
    return found


def _clients(vault: Path) -> dict[str, int]:
    return {row["client"]: row["calls"] for row in _read(vault)["by_client"]}


def _count(root: Path, **changed: str) -> None:
    call_outcomes.add(root, {
        "client": "cli", "tool": "search_memory", "operation": "", "outcome": "done", "code": "", **changed})


# --------------------------------------------------------------------------- the outcome


def test_each_call_counts_as_what_its_own_work_did(served, service, monkeypatch) -> None:  # noqa: F811
    """Catches a save that waits or was refused and counts as done, and a read that counts as the save it reports."""

    async def run() -> None:
        async with Client(server.build_server(require_auth=False)) as client:
            async def tool(name: str, arguments: dict) -> dict:
                result = await client.call_tool(*public_call(name, arguments), raise_on_error=False)
                return result.structured_content

            await tool("query_records", {"collection": CID})
            await tool("query_records", {"collection": CID, "columns": ["title", "no_such_column"]})
            saved = {"collection": CID, "why": "Track dispatch"}
            await tool("add_record", {**saved, "item": {"title": "Panel shipment"}})
            await tool("add_record", {**saved, "item": {"title": 7, "no_such_field": "x"}})
            with _store_thread_held_with_intake_on(service, monkeypatch):
                queued = await tool("add_record", {**saved, "item": {"title": "Rope shipment"}})
            assert queued["state"] == "queued", queued
            await tool("inspect_memory", {
                "operation": "review.queued_write", "arguments": {"ref": queued["queued_write"]["ref"]}})

    try:
        asyncio.run(run())
    finally:
        write_intake.stop(service.root)

    # Every surface counts a call under the command that its tool runs, so the same work has one name everywhere.
    reads = _outcomes(service.root, "record_memory", "query")
    saves = _outcomes(service.root, "record_memory", "append")
    # A question that names a column that is not there is not done.
    assert reads.get("done") == 1 and sum(reads.values()) == 2, [
        (row["tool"], row["operation"], row["calls"]) for row in _read(service.root)["by_kind"]]
    assert saves == {"done": 1, "not_done": 1, "accepted": 1}


@pytest.mark.parametrize(("error", "outcome"), [
    (OpError("MUTATION_OUTCOME_UNKNOWN", "The service cannot tell."), "unknown"),
    (OpError("MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN", "It is saved."), "done"),
    (OpError("NOTE_TITLE_REQUIRED", "A title is missing."), "not_done"),
    (RuntimeError("the disk went away"), "unknown"),
])
def test_a_save_that_ends_in_an_error_counts_by_what_the_error_says(vault, error, outcome) -> None:
    """Catches a save in doubt that counts as done, or as surely not done."""

    def invoke(_command, **_sent):
        raise error

    command = call_outcomes._commands()["remember"]
    with pytest.raises(type(error)), call_outcomes.command_line(vault, command, {}):
        call_outcomes.run(invoke, command, title="Tide table", content="# Tide table")
    assert _outcomes(vault, command.public_name) == {outcome: 1}


def test_a_preview_and_an_argument_that_does_not_exist_are_counted_from_the_command_line(vault) -> None:
    """Catches a command line that counts only the calls whose arguments were right, and a check that counts as a save."""
    note = {"title": "Tide table", "content": "# Tide table\n\nThe gauge is read at noon.", "validate_only": True}
    product_invoke.invoke_product("remember", note)
    with pytest.raises(OpError):
        product_invoke.invoke_product("remember", {"no_such_argument": 1})

    tool = call_outcomes._commands()["remember"].public_name
    assert _outcomes(vault, tool) == {"preview": 1, "not_done": 1}
    assert _clients(vault) == {"cli": 2}


def test_a_read_that_its_deadline_answered_is_a_part_and_a_call_without_a_reply_is_unknown() -> None:
    """Catches a late recall that counts as a whole answer."""
    command = call_outcomes._commands()["activate_context"]
    late = call_outcomes.Seen(None, "recall_context", command=command)
    left = call_outcomes.Seen(None, "recall_context", command=command)
    assert call_outcomes.labels(late, client="other")["outcome"] == "partial"
    assert call_outcomes.labels(left, client="other", replied=False)["outcome"] == "unknown"
    assert call_outcomes.labels(late, client="other") is None, "one call is counted once"


def test_a_total_holds_nothing_that_the_caller_wrote(vault) -> None:
    """Catches a query, a title or a made-up operation that reaches a label."""
    command = call_outcomes._commands()["remember"]
    for code in ("HARBOUR_SECRET", "harbour secret", "X_" * 80 + "Y"):
        seen = call_outcomes.Seen(vault, "remember", {"title": "HARBOUR_SECRET"}, command)
        call_outcomes.add(vault, call_outcomes.labels(seen, client="other", refusal=code))
    seen = call_outcomes.Seen(vault, "harbour secret", {"operation": "harbour secret"})
    call_outcomes.add(vault, call_outcomes.labels(seen, client="other", refusal="NO_SUCH_TOOL"))

    assert "harbour" not in json.dumps(_read(vault)).casefold()
    with closing(sqlite3.connect(state_paths.vault_state_dir(vault) / call_outcomes.SIDECAR_NAME)) as kept:
        rows = kept.execute("SELECT tool, code, calls FROM calls ORDER BY tool").fetchall()
    assert rows == [(command.public_name, "other", 3), ("other", "NO_SUCH_TOOL", 1)]


# --------------------------------------------------------------------------- the client


@pytest.mark.parametrize(("returns_to", "says", "counted"), [
    (CLAUDE_AI_RETURN, "Anything", "claude-ai"),
    (CHATGPT_RETURN, "openai-mcp", "chatgpt"),
    ("http://127.0.0.1:8765/callback", "codex-mcp-client", "codex"),
    # A program on the person's computer and another service cannot pass as a chat app, and a name like one is no proof.
    ("http://127.0.0.1:8765/callback", "chatgpt", "other"),
    ("https://notes.example/callback", "claude-ai", "other"),
    ("http://127.0.0.1:8765/callback", "my codex helper", "other"),
])
def test_a_call_counts_under_the_client_that_its_sign_in_registered(
    vault, tmp_path, monkeypatch, returns_to, says, counted,
) -> None:
    """Catches a chat app that is counted under no name, and a client that is counted under a guess."""
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "logs"))
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL", raising=False)

    async def run() -> None:
        authority = FakeAuthority()
        proxy = _proxy(authority=authority)
        proxy._allowed_client_redirect_uris = [returns_to]
        await proxy.register_client(OAuthClientInformationFull(
            client_id="registered-client", client_secret="client-secret", redirect_uris=[AnyUrl(returns_to)],
            token_endpoint_auth_method="client_secret_post"))
        authority.sessions["local-session"] = FakeRecord("session", "registered-client", ("exomem:read",))
        mcp = server.EvermatterFastMCP("counts", auth=proxy)
        mcp.add_middleware(server.CallTraceMiddleware(vault_root=vault))

        @mcp.tool
        async def probe() -> dict[str, bool]:
            return {"ok": True}

        app = mcp.http_app(stateless_http=True, json_response=True)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://memory.example",
            headers={"authorization": "Bearer local-session"},
        ) as client:
            await census._call_modern(client, capabilities={}, client_info={"name": says, "version": "1"})

    asyncio.run(run())
    assert _clients(vault) == {counted: 1}


@pytest.mark.parametrize(("address", "counted"), [
    ("https://claude.ai/oauth/claude-code-client-metadata", "claude-code"),
    ("https://claude.ai/oauth/mcp-oauth-client-metadata", "claude-ai"),
    ("https://chatgpt.com/oauth/abc/client.json", "chatgpt"),
    ("https://chatgpt.com.notes.example/client.json", "other"),
    ("registered-client", None),
])
def test_a_signed_client_address_names_only_the_product_that_owns_it(address, counted) -> None:
    assert call_outcomes.registered_client(address, ()) == counted


def test_a_cloud_owner_reads_the_calls_of_each_chat_app_on_the_own_cell(vault, cell) -> None:  # noqa: F811
    """Catches a Cloud cell whose calls all count under `other`, because such a call names no client itself."""

    async def scenario(client):
        for app in ("claude.ai", "ChatGPT", "ChatGPT", "Acme Chat"):
            await cell_call(client, "memory_settings", {}, oauth_client=app)
        return await cell_call(client, "read_instructions", {"profile": "compact", "section": "call_counts"})

    counts = cell(scenario)["call_counts"]
    assert {row["client"]: row["calls"] for row in counts["by_client"]} == {"chatgpt": 2, "claude-ai": 1, "other": 1}


def test_a_rest_call_is_counted_once_and_a_caller_without_a_key_is_not(vault, monkeypatch) -> None:
    client = rest_client(vault, monkeypatch, EVERMATTER_REST_API_KEY="a-key")
    key = {"Authorization": "Bearer a-key"}
    asked = {"query": "metabolism", "mode": "keyword"}
    assert client.post("/api/ask_memory", json=asked, headers=key).status_code == 200
    assert client.post("/api/ask_memory", json={"no_such_argument": 1}, headers=key).status_code == 400
    assert client.post("/api/ask_memory", json=asked, headers={"Authorization": "Bearer wrong"}).status_code == 401

    tool = call_outcomes._commands()["ask_memory"].public_name
    assert _outcomes(vault, tool) == {"done": 1, "not_done": 1}


# --------------------------------------------------------------------------- the totals


def test_a_restart_from_an_older_snapshot_lowers_no_count(vault, tmp_path, monkeypatch) -> None:
    """Catches the counters' old fault: a start took the last minute's snapshot, which can be another process's."""
    monkeypatch.setattr(metrics, "_REGISTRY", metrics.MetricsRegistry())
    _count(vault)
    assert call_outcomes.flush()
    metrics.save_snapshot(tmp_path)
    for _ in range(3):
        _count(vault)
    assert call_outcomes.flush()

    monkeypatch.setattr(metrics, "_REGISTRY", metrics.MetricsRegistry())
    metrics.load_snapshot(tmp_path)
    call_outcomes.publish(vault)

    [public] = [one for one in metrics.snapshot()["counters"] if one["name"] == call_outcomes.COUNTER]
    assert public["value"] == 4
    assert public["labels"] == {"tool": "search_memory", "outcome": "done"}, "this address asks for no sign-in"
    assert _read(vault)["total"]["calls"] == 4


def test_processes_that_write_at_the_same_time_lose_no_count(vault) -> None:
    """Catches a writer that replaces the totals with its own view. Each write has its own connection, as a process has."""
    _count(vault)
    call_outcomes.flush()
    path = state_paths.vault_state_dir(vault) / call_outcomes.SIDECAR_NAME
    key = (call_outcomes._today().isoformat(), "cli", "search_memory", "", "done", "")
    failed = []

    def write() -> None:
        try:
            for _ in range(10):
                call_outcomes._write(path, vault, {key: 2})
        except sqlite3.Error as error:
            failed.append(error)

    writers = [threading.Thread(target=write) for _ in range(6)]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()
    assert not failed
    assert _read(vault)["total"]["calls"] == 1 + 6 * 10 * 2


def test_two_services_on_one_computer_never_share_a_total(vault, tmp_path, monkeypatch) -> None:
    """Catches one service that reads or adds to the totals of another, also when its settings change under a count."""
    _count(vault)
    with monkeypatch.context() as second:
        second.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "second-state"))
        _count(vault, client="codex")
        _count(vault, client="codex")
        assert _clients(vault) == {"codex": 2}
    assert _clients(vault) == {"cli": 1}


def test_a_store_that_cannot_be_written_fails_no_call_and_loses_no_count(vault, monkeypatch) -> None:
    def fail(*_args):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as broken:
        broken.setattr(call_outcomes, "_write", fail)
        assert "entries" in product_invoke.invoke_product("browse_memory", {"mode": "list"})
        assert "not written yet" in _read(vault)["warning"]
    after = _read(vault)
    assert after["total"]["calls"] == 1 and "warning" not in after

    with monkeypatch.context() as broken:
        broken.setattr(call_outcomes, "_kind", fail)
        assert "entries" in product_invoke.invoke_product("browse_memory", {"mode": "list"})


def test_totals_that_cannot_be_read_are_not_shown_as_none(vault) -> None:
    _count(vault)
    call_outcomes.flush()
    path = state_paths.vault_state_dir(vault) / call_outcomes.SIDECAR_NAME
    for name in (path.name + "-wal", path.name + "-shm"):
        (path.parent / name).unlink(missing_ok=True)
    path.write_bytes(b"this is no database, whatever its name says" * 40)
    with pytest.raises(OpError) as raised:
        _read(vault)
    assert raised.value.code == "CALL_COUNTS_UNAVAILABLE"


# --------------------------------------------------------------------------- the owner's read


def test_the_owner_reads_a_day_or_a_range_with_the_share_that_was_done(vault, monkeypatch) -> None:
    def on(day: str) -> None:
        monkeypatch.setattr(call_outcomes, "_today", lambda: dt.date.fromisoformat(day))

    on("2026-03-01")
    _count(vault)
    on("2026-03-02")
    for outcome in ("done", "done", "not_done", "accepted"):
        _count(vault, client="chatgpt", outcome=outcome)

    day = _read(vault, "call_counts:2026-03-02")
    assert day["total"] == {"calls": 4, "done": 2, "accepted": 1, "not_done": 1, "done_percent": 50.0}
    assert day["user_summary"] == (
        "2 of 4 calls on 2026-03-02 were done (50.0%). These are calls, not requests: a repeated call counts again.")
    assert [row["client"] for row in day["by_client"]] == ["chatgpt"]
    assert _read(vault, "call_counts:2026-03-01..2026-03-02")["total"]["calls"] == 5
    empty = _read(vault, "call_counts:2026-02-01")
    assert empty["total"] == {"calls": 0, "done_percent": None} and empty["counted_since"] == "2026-03-01"
    for wrong in ("call_counts:yesterday", "call_counts:2026-03-02..2026-03-01"):
        with pytest.raises(ValueError, match="INVALID_CALL_COUNTS.*YYYY-MM-DD"):
            _read(vault, wrong)

    # Once a day is as old as the stated time, its totals go. The public counter keeps them.
    on((dt.date(2026, 3, 2) + dt.timedelta(days=call_outcomes.RETENTION_DAYS)).isoformat())
    _count(vault)
    assert _read(vault)["counted_since"] == "2026-03-02"


def test_a_caller_without_the_owners_rights_reads_no_total(vault) -> None:
    _count(vault)
    with request_scope(most_restrictive_principal(surface="mcp")), pytest.raises(OpError) as raised:
        commands.op_bootstrap(vault, section="call_counts")
    assert raised.value.code == "CALL_COUNTS_OWNER_REQUIRED"
