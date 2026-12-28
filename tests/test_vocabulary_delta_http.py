"""The notice about new vocabulary over the shipped stateless HTTP transport: once in each conversation that the client
names in any way, once a day for a client that names none, and never again because the next request is a new one."""

from __future__ import annotations

import asyncio

import pytest
from _public_call import public_call
from fastmcp.server import dependencies
from starlette.testclient import TestClient
from test_connector_boundary import ISSUER
from test_connector_boundary import configured_boundary as configured_boundary  # noqa: F401
from test_private_vocabulary_instances import private_instances  # noqa: F401

from evermatter import commands, due_state, server, server_auth
from evermatter.auth_sessions import SessionIdentity
from evermatter.governance.principal import request_scope

TURN = "which kinds of place does this vault know?"


@pytest.fixture
def recall(private_instances, vault, monkeypatch):  # noqa: F811
    """One recall as a chat app sends it, over HTTP without a session header."""
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    for name, value in {
        "GITHUB_CLIENT_ID": "fixture-client", "GITHUB_CLIENT_SECRET": "fixture-secret",
        "EVERMATTER_GITHUB_USERNAME": "fixture-owner", "EVERMATTER_JWT_SIGNING_KEY": "temporary-boundary-signing-root",
        "EVERMATTER_UPLOAD_TOKEN": "temporary-boundary-transfer-secret", "EVERMATTER_VAULT_PATH": str(vault),
    }.items():
        monkeypatch.setenv(name, value)
    # The fixture signs its caller in for the whole process. Over HTTP the bearer says who calls.
    signed_in = dependencies.get_access_token
    owner = private_instances("full")
    monkeypatch.setattr(dependencies, "get_access_token", signed_in)
    authority = server_auth.build_session_authority(base_url=ISSUER)
    bearers = {client: asyncio.run(authority.issue(
        client_id=client, scopes=["exomem:read", "exomem:write"],
        identity=SessionIdentity(github_user_id=4242, github_login="fixture-owner")))[0] for client in ("full", "limited")}
    due_state.reset_emission_state()
    with TestClient(server.build_server(require_auth=True).http_app(stateless_http=True, json_response=True)) as http:
        def once(headers=None, client="full", chat=None, **arguments):
            name, sent = public_call("recall_context", {"turn": TURN, **arguments})
            reply = http.post("/mcp", headers={
                "Authorization": f"Bearer {bearers[client]}", "Accept": "application/json", "mcp-protocol-version": "2025-06-18",
                "mcp-method": "tools/call", "mcp-name": name, **(headers or {})},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": name, "arguments": sent, "_meta": {
                        "io.modelcontextprotocol/protocolVersion": "2025-06-18",
                        "io.modelcontextprotocol/clientCapabilities": {},
                        "io.modelcontextprotocol/clientInfo": {"name": "fixture", "version": "1"},
                        **({"openai/session": chat} if chat else {})}}})
            result = reply.json()["result"]
            assert not result.get("isError"), reply.text[:600]
            packet = result["structuredContent"]
            return [entry["key"] for entry in (packet.get("vocabulary_delta") or {}).get("entries", [])], packet

        def promote(key: str) -> None:
            with request_scope(owner):
                inspected = commands.op_schema_memory(vault, "inspect", subject="entity-types")
                saved = commands.op_schema_memory(
                    vault, "save", subject="entity-types", expected_hash=inspected["content_hash"],
                    why="Add a synthetic type.", proposal={"upsert": {key: {
                        "label": key.title(), "guidance": "A synthetic place.", "parent": "concept",
                        "attributes": {"folder": key.title()}}}})
                assert saved["valid"], saved

        once.promote = promote
        yield once
    due_state.reset_emission_state()


@pytest.mark.parametrize("named", [
    {"session": "a" * 32}, {"headers": {"mcp-session-id": "b" * 32}}, {"chat": "v1/abc"},
], ids=["by its own id", "by the session header", "by its app"])
def test_a_conversation_with_a_name_is_told_once_and_another_one_too(recall, named) -> None:
    recall.promote("depot")
    assert [recall(**named)[0] for _ in range(3)] == [["depot"], [], []]
    other = {key: {"mcp-session-id": "c" * 32} if key == "headers" else "c" * 32 for key in named}
    assert recall(**other)[0] == ["depot"]
    recall.promote("harbour")
    assert [recall(**named)[0] for _ in range(2)] == [["harbour"], []]


def test_a_client_that_names_no_conversation_is_told_once_a_day(recall, monkeypatch) -> None:
    """Catches the notice in every recall of a chat app that names its conversation in no way."""
    recall.promote("depot")
    assert [recall()[0] for _ in range(3)] == [["depot"], [], []]
    monkeypatch.setattr(due_state, "_today", lambda: "the next day")
    assert [recall()[0] for _ in range(2)] == [["depot"], []]


def test_a_client_that_names_no_conversation_shares_its_day_with_nobody(recall) -> None:
    recall.promote("depot")
    assert recall()[0] == ["depot"]
    # Its named conversation, and another client, are told for themselves.
    assert recall(session="a" * 32)[0] == ["depot"]
    assert [recall(client="limited")[0] for _ in range(2)] == [["depot"], []]


@pytest.mark.parametrize("named", [
    {"session": "a" * 32}, {"headers": {"mcp-session-id": "b" * 32}}, {"chat": "v1/abc"},
], ids=["its own id", "a session header", "the id of its app"])
def test_a_name_that_two_clients_send_does_not_join_them(recall, named) -> None:
    recall.promote("depot")
    for client in ("limited", "full"):
        assert [recall(client=client, **named)[0] for _ in range(2)] == [["depot"], []], client


def test_a_notice_that_the_reply_had_no_room_for_is_still_owed(recall) -> None:
    recall.promote("depot")
    # The smallest reply that is one: a size below it is refused.
    told, small = next(reply for size in range(1_000, 4_000, 200) if "error" not in (reply := recall(max_chars=size))[1])
    assert not told, f"control: a reply that has no room for the notice: {small}"
    assert recall()[0] == ["depot"]
