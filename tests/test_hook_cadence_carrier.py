"""The saved involvement level is answered to the retrieve hook's own session fetch, and to nothing else.

Every case goes through the REST door the hook uses (`/api/recall_context`), with the saved level written by the
person's own configuration tool over the same door. A request is the hook's session fetch only when it sends the
`x-evermatter-hook-session` header, so an agent's recall can never be owed the block.
"""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from evermatter import commands, hook_cadence_carrier, server, writer_lease
from evermatter.governance.principal import RequestPrincipal, request_scope

KEY = "hook-cadence-key"
TURN = "what do we know about the tidal ledger?"


@pytest.fixture
def rest(vault, tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "machine.json"))
    for name in ("EVERMATTER_PROMINENCE", "EVERMATTER_SURFACE", "EVERMATTER_HOSTED_CELL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", KEY)
    return TestClient(server.build_server(require_auth=False).http_app())


def _post(client: TestClient, route: str, body: dict, *, hook: bool = False) -> dict:
    headers = {"Authorization": f"Bearer {KEY}"}
    if hook:
        headers[hook_cadence_carrier.HEADER] = "1"
    reply = client.post(f"/api/{route}", json=body, headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()["data"]


def _save(client: TestClient, level: str) -> None:
    held = _post(client, "configure_memory", {})
    _post(
        client, "configure_memory",
        {"action": "set", "prominence": level, "expected_revision": held["revision"]},
    )


def _session_fetch(client: TestClient, **body) -> dict:
    return _post(client, "recall_context", {"turn": "", **body}, hook=True)


def test_the_hook_session_fetch_is_told_the_saved_level_and_its_source(rest) -> None:
    _save(rest, "maximal")

    packet = _session_fetch(rest)

    assert packet["hook_cadence"]["level"] == "maximal"
    assert packet["hook_cadence"]["source"] in hook_cadence_carrier.SAVED_SOURCES


def test_an_agents_own_recall_is_never_told_the_level(rest) -> None:
    """The header is the only mark of the hook's fetch: the same turn without it carries no block."""
    _save(rest, "maximal")

    assert "hook_cadence" not in _post(rest, "recall_context", {"turn": TURN})
    assert "hook_cadence" not in _post(rest, "recall_context", {"turn": ""})


def test_the_in_process_door_an_agent_uses_is_never_told_the_level(vault, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "machine.json"))
    for name in ("EVERMATTER_PROMINENCE", "EVERMATTER_SURFACE", "EVERMATTER_HOSTED_CELL"):
        monkeypatch.delenv(name, raising=False)
    caller = RequestPrincipal("principal:person-a", surface="mcp")
    activate = next(c for c in commands.PRODUCT_COMMANDS if c.name == "activate_context")
    settings = next(c for c in commands.PRODUCT_COMMANDS if c.name == "memory_settings")

    with request_scope(caller):
        writer_lease.invoke_command(settings, vault, change={"involvement": "maximal"})
        packet = writer_lease.invoke_command(activate, vault, turn=TURN, session="conversation-a")

    assert "capture_policy" in packet
    assert "hook_cadence" not in packet


def test_a_level_that_is_not_a_saved_preference_is_never_carried(rest, tmp_path) -> None:
    """The hooks are told that no saved level is in force, never the config's level."""
    (tmp_path / "machine.json").write_text(json.dumps({"prominence": "maximal"}), encoding="utf-8")

    assert _session_fetch(rest)["hook_cadence"] == {"source": "none"}


def test_a_conversation_client_is_never_told_a_level_for_hooks_it_does_not_run(rest, monkeypatch) -> None:
    _save(rest, "maximal")
    monkeypatch.setenv("EVERMATTER_SURFACE", "claude-ai")

    assert "hook_cadence" not in _session_fetch(rest)


def test_every_hook_fetch_is_told_the_level_whatever_its_session_token_holds(rest) -> None:
    """The level is stored per hook home, which sessions share: a session that held the block must still be told.

    Session A holds maximal, session B stores light, the person saves maximal again: A's next fetch must carry
    maximal, or the shared hook home keeps light.
    """
    _save(rest, "maximal")
    first = _session_fetch(rest)
    _save(rest, "light")
    other_session = _session_fetch(rest)
    _save(rest, "maximal")
    again = _session_fetch(rest, continuity=first["continuity"])

    assert first["hook_cadence"]["level"] == "maximal"
    assert other_session["hook_cadence"]["level"] == "light"
    assert again["hook_cadence"]["level"] == "maximal"
