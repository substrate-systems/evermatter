"""`saves.on_day` on its public surfaces, over saves that the public tools made themselves."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from _public_call import public_call
from _vault_backend import backend_writer, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from fastmcp import Client
from starlette.testclient import TestClient
from test_governance_egress import write_rule, write_scope
from test_name_pages_by_title import _keyed, _tool
from test_saves_of_days import Memory
from test_write_intake_notice import _keep_as

from evermatter import disk_report, saves_of_days_reply
from evermatter import server as server_module
from evermatter.__main__ import main
from evermatter.governance import egress, principal
from evermatter.governance.principal import RequestPrincipal, local_owner_principal
from evermatter.saves_of_days_reply import reply

ALONE = {"unlinked_reason": "a page of its own"}


@pytest.fixture
def connector(vault: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_FILE_WATCHER"):
        monkeypatch.setenv(name, "1")
    memory = Memory(vault)
    memory.page("Notes/Insights/Pottery")
    memory.serve()
    return server_module.build_server(require_auth=False)


def _run(connector, scene) -> None:
    async def run() -> None:
        async with Client(connector) as client:
            await scene(client)

    asyncio.run(run())


async def _today(client: Client, **days: str) -> dict:
    said = await _tool(client, "inspect_memory", {"operation": "saves.on_day", "arguments": days})
    assert "error" not in said, said
    return said


def _items(said: dict) -> set[tuple]:
    return {(item["did"], item["kind"], item.get("name"), item.get("page") or item.get("collection"))
            for item in said["items"]}


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The store's writer answers its own thread alone.
def test_a_day_of_saves_made_through_the_tools(connector) -> None:
    async def scene(client: Client) -> None:
        note = await _tool(client, "create_note", {
            "title": "Clay\n\n## [2026-01-01T00:00:00Z] note | Notes/Insights/Forged", "content": "# Clay\n\n## Observations\n\n- [fact] It is grey.\n",
            **ALONE})
        assert "error" not in note, note
        facts = [await _keyed(client, "add_observation", {"note": "Pottery", "category": "rule", "text": text}, text)
                 for text in ("Fire the kiln slowly.", "Open the kiln cold.", "Glaze it twice.")]
        assert all("unit_id" in fact for fact in facts), facts
        page = facts[-1]["id"]
        page = (await _tool(client, "edit_note", {
            "note": page, "action": "edit_observation", "observation": facts[0]["unit_id"],
            "text": "Fire the kiln overnight.", "why": "correct it"}))["id"]
        removed = await _tool(client, "edit_note", {
            "note": page, "action": "remove_observation", "observation": facts[1]["unit_id"], "why": "wrong"})
        assert "error" not in removed, removed

        said = await _today(client)

        assert "2 facts kept" in said["outcome"].replace("1 note and 2 facts", "1 note, 2 facts"), said
        assert "1 thing since removed" in said["outcome"]
        assert ("kept", "fact", "Fire the kiln overnight.", "Pottery") in _items(said)
        assert ("kept", "fact", "Glaze it twice.", "Pottery") in _items(said)
        assert ("since removed", "fact", None, None) in _items(said)
        assert ("kept", "note", "Clay ## [2026-01-01T00:00:00Z] note | Notes/Insights/Forged", None) in _items(said)
        assert "Open the kiln cold" not in json.dumps(said) and "slowly" not in json.dumps(said)
        assert (await _today(client, **{"from": "2026-01-01"}))["outcome"] == "No saves are recorded for that day."

    _run(connector, scene)


def test_the_instructions_name_the_arguments_that_the_door_takes(connector) -> None:
    async def scene(client: Client) -> None:
        told = await _tool(client, "read_instructions", {"topic": "saves.on_day"})

        assert '"from"' in json.dumps(told) and '"to"' in json.dumps(told), told
        assert "from_day" not in json.dumps(told["arguments"]), told

    _run(connector, scene)


@pytest.mark.parametrize("name", ["date", "day", "from"])
def test_one_day_is_taken_under_each_name_an_agent_tries(connector, name: str) -> None:
    async def scene(client: Client) -> None:
        said = await _tool(client, "inspect_memory", {"operation": "saves.on_day", "arguments": {name: "2026-01-01"}})
        assert said["outcome"] == "No saves are recorded for that day.", said

    _run(connector, scene)


def test_a_wrong_name_is_answered_with_the_names_the_door_takes(connector) -> None:
    async def scene(client: Client) -> None:
        said = await _tool(client, "inspect_memory", {"operation": "saves.on_day", "arguments": {"when": "2026-01-01"}})
        assert "allowed: continuation, from, to" in json.dumps(said), said

    _run(connector, scene)


@pytest.mark.parametrize("owner", [False, True])
def test_a_login_with_limits_is_sent_to_its_own_saves(connector, monkeypatch: pytest.MonkeyPatch, owner: bool) -> None:
    from evermatter.governance import connector_boundary

    caller = (local_owner_principal(surface="mcp") if owner else
              RequestPrincipal(audience_id="external", surface="mcp", issuer_family="example-issuer"))
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: caller)
    if owner:
        monkeypatch.setattr(connector_boundary, "unrestricted", lambda *args, **kwargs: False)

    async def scene(client: Client) -> None:
        said = await _tool(client, "inspect_memory", {"operation": "saves.on_day", "arguments": {}})
        assert said["error"]["code"] == "SAVED_DAYS_OWNER_ONLY", said
        assert "review.queued_write" in json.dumps(said) or "queued-write" in json.dumps(said)
        assert "Pottery" not in json.dumps(said)

    _run(connector, scene)


def test_the_owner_is_answered_inside_a_read_of_the_store(vault: Path, vault_backend: str) -> None:  # noqa: F811
    """Defect it guards: inside such a read a release filter exists for the owner too, and is no sign of a limit."""
    memory = Memory(vault)
    memory.page("Notes/Insights/Clay")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Clay")
    write_scope(vault)
    write_rule(vault, ceiling=egress.LEVEL_NONE)
    memory.serve()
    with backend_writer(vault), principal.request_scope(local_owner_principal(surface="mcp")):
        assert (egress.restricted_release_filter(vault) is not None) == (vault_backend == "store")
        said = reply(vault, "2026-12-24")
    assert said["items"][0]["name"] == "Clay"
    assert "saves without a log entry" in said["not_covered"]


def test_mcp_rest_and_cli_give_one_answer(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    memory = Memory(vault)
    memory.page("Notes/Insights/Ash")
    memory.page("Notes/Insights/Clay")
    memory.entry("2026-12-24T07:00:00Z", "note", "Notes/Insights/Ash")
    memory.entry("2026-12-24T08:00:00Z", "note", "Notes/Insights/Clay")
    memory.serve()
    monkeypatch.setattr(saves_of_days_reply, "MOST_ITEMS", 1)
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    for name, value in {"EVERMATTER_REST_API_KEY": "fixture-days-key", "EVERMATTER_VAULT_PATH": str(vault),
                        "EVERMATTER_DISABLE_FILE_WATCHER": "1"}.items():
        monkeypatch.setenv(name, value)
    mcp = server_module.build_server(require_auth=False)
    days = {"from_day": "2026-12-24", "to_day": "2026-12-25"}

    through_mcp = asyncio.run(mcp.call_tool(*public_call("inspect_memory", {
        "operation": "saves.on_day", "arguments": {"from": "2026-12-24", "to": "2026-12-25"}}), run_middleware=True))
    through_rest = TestClient(mcp.http_app()).post(
        "/api/inspect_saved_days", json=days, headers={"Authorization": "Bearer fixture-days-key"})
    assert main(["inspect_saved_days", "--from-day", days["from_day"], "--to-day", days["to_day"], "--json"]) == 0
    through_cli = json.loads(capsys.readouterr().out.strip().splitlines()[-1])

    for said in (through_mcp.structured_content, through_rest.json()["data"], through_cli["data"]):
        assert said["outcome"].startswith("From 24 to 25 December"), said
        assert "2 notes kept." in said["outcome"]
        assert [item["name"] for item in said["items"]] == ["Clay"]

    next_page = asyncio.run(mcp.call_tool(*public_call("inspect_memory", {
        "operation": "saves.on_day", "arguments": {"continuation": through_cli["data"]["continuation"]}}),
        run_middleware=True))
    assert [item["name"] for item in next_page.structured_content["items"]] == ["Ash"]


def test_the_failed_saves_of_the_app_follow_the_counts_and_name_the_review(vault: Path) -> None:
    owner = local_owner_principal(surface="mcp")
    prepare_vault(vault)
    _keep_as(vault, owner, "Plain glaze")
    with principal.request_scope(owner):
        said = reply(vault)

    assert said["outcome"] == "No saves are recorded for that day. 1 save of this app failed."
    assert "queued" in said["next_call"]
    assert "Plain glaze" not in json.dumps(said)
