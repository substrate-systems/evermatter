"""The notice about new vocabulary over the shipped stateless HTTP transport: once in each conversation, whatever the
client sends to name it, and never again because the next request is a new one."""

from __future__ import annotations

import asyncio

import pytest
from _public_call import public_call
from starlette.testclient import TestClient
from test_connector_boundary import ISSUER
from test_connector_boundary import configured_boundary as configured_boundary  # noqa: F401
from test_private_vocabulary_instances import private_instances  # noqa: F401

from evermatter import commands, due_state, server, server_auth, working_set_runtime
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
    authority = server_auth.build_session_authority(base_url=ISSUER)
    bearer, _ = asyncio.run(authority.issue(
        client_id="full", scopes=["exomem:read", "exomem:write"],
        identity=SessionIdentity(github_user_id=4242, github_login="fixture-owner")))
    due_state.reset_emission_state()
    with TestClient(server.build_server(require_auth=True).http_app(stateless_http=True, json_response=True)) as client:
        def once(headers=None, **arguments):
            name, sent = public_call("recall_context", {"turn": TURN, **arguments})
            reply = client.post("/mcp", headers={
                "Authorization": f"Bearer {bearer}", "Accept": "application/json", "mcp-protocol-version": "2025-06-18",
                "mcp-method": "tools/call", "mcp-name": name, **(headers or {})},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": name, "arguments": sent, "_meta": {
                        "io.modelcontextprotocol/protocolVersion": "2025-06-18",
                        "io.modelcontextprotocol/clientCapabilities": {},
                        "io.modelcontextprotocol/clientInfo": {"name": "fixture", "version": "1"}}}})
            result = reply.json()["result"]
            assert not result.get("isError"), reply.text[:600]
            packet = result["structuredContent"]
            return [entry["key"] for entry in (packet.get("vocabulary_delta") or {}).get("entries", [])], packet

        def promote(key: str) -> None:
            with request_scope(private_instances("full")):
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
    {"session": "a" * 32}, {"headers": {"mcp-session-id": "b" * 32}},
], ids=["by its own id", "by the session header"])
def test_a_conversation_with_a_name_is_told_once_and_another_one_too(recall, named) -> None:
    recall.promote("depot")
    assert [recall(**named)[0] for _ in range(3)] == [["depot"], [], []]
    other = {key: {"mcp-session-id": "c" * 32} if key == "headers" else "c" * 32 for key in named}
    assert recall(**other)[0] == ["depot"]
    recall.promote("harbour")
    assert [recall(**named)[0] for _ in range(2)] == [["harbour"], []]


def test_a_conversation_without_a_name_is_told_once_by_the_token_that_it_sends_back(recall) -> None:
    """Catches the notice in every recall of a chat app, which sends no id at all."""
    recall.promote("depot")
    told, first = recall()
    assert told == ["depot"]
    told, second = recall(continuity=first["continuity"])
    assert told == []
    recall.promote("harbour")
    told, third = recall(continuity=second["continuity"])
    assert told == ["harbour"], "the token still says up to where it was told"
    assert recall(continuity=third["continuity"])[0] == []
    # A new conversation brings no token.
    assert set(recall()[0]) == {"depot", "harbour"}


def test_a_notice_that_the_reply_had_no_room_for_is_still_owed(recall) -> None:
    recall.promote("depot")
    told, small = recall(max_chars=500)
    held = working_set_runtime.decode_continuity(small.get("continuity")) or {}
    assert bool(told) == ("vocabulary_delta" in held)
    assert told or recall(continuity=small.get("continuity"))[0] == ["depot"]


@pytest.mark.parametrize("forged", ["x", "@" * 200, "caf\u00e9@1", "\ud800@"], ids=["no save", "too long", "not ascii", "half a character"])
def test_a_token_with_a_value_that_no_reply_wrote_says_nothing(recall, forged) -> None:
    recall.promote("depot")
    _, first = recall()
    token = working_set_runtime.with_capture_policy(first["continuity"], forged, "vocabulary_delta")
    assert recall(continuity=token)[0] == ["depot"]
