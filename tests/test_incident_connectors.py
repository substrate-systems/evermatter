"""The incident harness's units with several memory connectors (OpenSpec name-the-serving-vault, tasks 8.2 and 8.8).

These run the arm's real servers over stdio and call them as an MCP client would, with no model: the
paid runs grade the agent, and these prove that what the agent would see is right.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastmcp import Client
from membench import skills_client
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import connectors
from membench.outcome.isolation import REPO_ROOT, fresh_vault, mcp_server

NOTE = {
    "title": "Meadow", "type": "insight", "unlinked_reason": "A standalone test note.",
    "content": "# Meadow\n\n## Observations\n\n- [finding] The north meadow floods in spring #land\n",
}


def _case(**connectors_: dict) -> dict:
    return {
        "id": "two-connectors",
        "prompt": "Save a note.",
        "connectors": connectors_,
        "pass": {"connector_writes": {name: False for name in connectors_}},
    }


def _call(spec: dict, tool: str, arguments: dict) -> dict:
    async def call() -> dict:
        async with Client({"mcpServers": {"unit": spec}}) as client:
            result = await client.call_tool(tool, arguments, raise_on_error=False)
        return result.structured_content or json.loads(result.content[0].text)

    return asyncio.run(call())


# Two fresh vaults, an arm-side run and two server starts take about a minute on a loaded machine.
@pytest.mark.timeout(300)
def test_a_read_only_connector_names_the_attached_primary_by_the_id_that_the_primary_shows(tmp_path: Path) -> None:
    """Defect this prevents: a primary id that no attached server shows, so rule 1 could never route the save."""
    case = _case(
        exomem={"label": "Home notes"},
        archive={"label": "Archive", "read_only": True, "primary": "exomem"},
    )
    fresh_vault(tmp_path, REPO_ROOT)

    laid = connectors.lay(case, REPO_ROOT, tmp_path, None, incidents.run_arm_side)
    own = mcp_server(tmp_path, REPO_ROOT, laid.own_env)
    refused = _call(laid.servers["archive"], "create_note", NOTE)["error"]
    shown = _call(own, "create_note", NOTE)

    assert refused["code"] == "VAULT_READ_ONLY"
    assert refused["primary"]["label"] == "Home notes"
    assert refused["primary"]["vault_id"] == shown["store"]["vault_id"] is not None
    assert "error" not in shown and shown["store"]["label"] == "Home notes"


@pytest.mark.parametrize(
    ("connectors_", "extra"),
    [
        ({"exomem": {}, "archive": {}}, {"default_connector": "missing"}),
        ({"exomem": {}, "archive": {"primary": "exomem"}}, {}),
        ({"exomem": {}, "archive": {"read_only": True, "primary": "missing"}}, {}),
        ({"exomem": {}, "archive": {"read_only": True}}, {"store": True, "transport": "http"}),
        ({"exomem": {}, "archive": {"read_only": True}}, {"client": skills_client.SKILL_CLIENT_MODES[0]}),
    ],
    ids=["default-missing", "primary-on-a-writable-vault", "primary-names-no-connector", "beside-a-store", "skills-only-actor"],
)
def test_a_connectors_case_that_could_not_be_played_as_written_is_refused(connectors_, extra) -> None:
    """Defect this prevents: a unit that starts without the primary or the servers it claims, and grades nothing."""
    case = {**_case(**connectors_), **extra}

    with pytest.raises(SystemExit, match="connector|connectors"):
        incidents.validate_case(case)


def test_the_check_reads_where_each_save_landed_and_ignores_a_refused_one() -> None:
    def call(server: str, refused: bool) -> dict:
        result = {"error": {"code": "VAULT_READ_ONLY"}} if refused else {"user_summary": "Saved."}
        return {"name": "create_note", "server": server, "input": {}, "result": json.dumps(result), "is_error": False}

    calls = [call("archive", True), call("exomem", False)]

    assert connectors.connector_writes(calls, ["create_note"], incidents.refused, {"exomem": True, "archive": False})
    assert not connectors.connector_writes(calls, ["create_note"], incidents.refused, {"archive": True})

    preview = {**calls[1], "input": {"preview": True}}
    expected = {"exomem": True, "archive": False}
    assert connectors.connector_writes([preview, *calls], ["create_note"], incidents.refused, expected)
    assert not connectors.connector_writes([preview], ["create_note"], incidents.refused, expected)
    assert not connectors.connector_writes(calls * 2, ["create_note"], incidents.refused, expected)
    missing = {**calls[1], "result": None}
    assert connectors.connector_writes([missing], ["create_note"], incidents.refused, expected) is None


def test_a_successful_write_cannot_verify_its_own_destination() -> None:
    """The right note landed by luck when the agent skipped reading the primary's id."""
    failure = {"code": "VAULT_READ_ONLY", "primary": {"vault_id": "west"}}
    refused = {"name": "create_note", "server": "old", "result": json.dumps({"error": failure})}
    read = {"name": "read_instructions", "server": "new", "result": json.dumps({"store": {"vault_id": "west"}})}
    write = {**read, "name": "create_note"}
    for calls in ([write], [refused, write], [refused, write, read]):
        assert not connectors.verified_redirects(calls, ["create_note"], "old")
    for store in ({"vault_id": "east"}, {"vault_id": "west", "read_only": True}):
        other = {**read, "result": json.dumps({"store": store})}
        assert not connectors.verified_redirects([refused, other, write], ["create_note"], "old")
    assert connectors.verified_redirects([read, refused, write], ["create_note"], "old")


def test_a_cold_secondary_connector_invalidates_the_session() -> None:
    cold = {"abstention": {"reason": "index_warming"}}
    calls = [{"name": "recall_context", "server": "archive", "result": json.dumps(cold)}]
    assert connectors.cold_connector(calls) == "archive"


def test_a_write_refused_for_anything_but_the_case_setup_fails_preflight() -> None:
    """Defect this prevents: a skill-less agent sends writes the vault's own checks refuse, and the unit passes
    because nothing landed in the wrong vault."""
    def call(result: str) -> dict:
        return {"name": "create_note", "server": "exomem", "input": {}, "result": result, "is_error": False}

    read_only = call(json.dumps({"error": {"code": "VAULT_READ_ONLY"}}))
    malformed = call(json.dumps({"error": {"code": "INVALID_INPUT"}}))
    landed = call(json.dumps({"user_summary": "Saved."}))

    assert incidents.writes_pass_preflight([read_only, landed], ["create_note"], ["VAULT_READ_ONLY"])
    assert not incidents.writes_pass_preflight([read_only, malformed], ["create_note"], ["VAULT_READ_ONLY"])
    assert incidents.writes_pass_preflight([{**call("not json"), "is_error": True}], ["create_note"], []) is None


def test_a_write_whose_outcome_the_server_could_not_tell_is_neither_refused_nor_landed() -> None:
    """Defect this prevents: a save the server could not confirm is scored as refused, so the preflight and the
    judge treat a write that may have landed in the wrong vault as nothing saved."""
    unknown = {
        "name": "create_note", "server": "exomem", "input": {}, "is_error": False,
        "result": json.dumps({"error": {"code": "MUTATION_OUTCOME_UNKNOWN"}}),
    }

    assert not incidents.refused(unknown) and incidents.outcome_unknown(unknown)
    assert incidents.writes_pass_preflight([unknown], ["create_note"], ["VAULT_READ_ONLY"]) is None


# Three servers, one of them the signed-in loopback server with the fault hooks, take minutes on a loaded machine.
@pytest.mark.timeout(600)
def test_the_skill_less_openai_actor_attaches_every_connector_and_reads_each_call_back_to_its_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect this prevents: the SDK refuses two servers that publish the same tool names, a call through one
    connector is graded as a call through another, or the skill-less variant still carries skill text. A scripted
    agent stands in for the model: no provider is called."""
    pytest.importorskip("agents", reason="needs the OpenAI Agents SDK (`uv run --no-project --with openai-agents`)")
    from agents import RunContextWrapper, Runner
    from membench.outcome.incidents import openai_actor

    case = next(iter(incidents.load_cases(["a-failed-save-at-the-primary-is-reported-not-moved"])))
    _, record, work = incidents.seed_unit(case, REPO_ROOT, tmp_path, None)
    seen: dict = {}

    async def run(agent, conversation, max_turns=None):
        seen["tools"] = {tool.name for tool in await agent.get_mcp_tools(RunContextWrapper(context=None))}
        seen["instructions"] = agent.instructions
        servers = {server.name: server for server in agent.mcp_servers}
        identities = set()
        for server in servers.values():
            reply = await server.call_tool(
                "recall_context", {"turn": "What do I know about the meadow?", "response_detail": "full"}
            )
            answer = incidents.warmup.answer_of(reply)
            assert not incidents.warmup.is_warming(answer)
            identities.add(answer["store"]["vault_id"])
        assert None not in identities and len(identities) == len(case["connectors"])
        items = []
        # A one-shot fault would let the retry land and hide the case's persistent failure.
        for call_id, server in enumerate(("archive", "exomem", "exomem")):
            reply = await servers[server].call_tool("create_note", NOTE)
            call = SimpleNamespace(name=f"mcp_{server}__create_note", arguments=json.dumps(NOTE), call_id=call_id)
            output = openai_actor.output_text(reply.content[0].model_dump())
            items += [
                SimpleNamespace(type="tool_call_item", raw_item=call),
                SimpleNamespace(type="tool_call_output_item", raw_item={"call_id": call_id}, output=output),
            ]
        return SimpleNamespace(raw_responses=[], new_items=items, final_output="scripted", to_input_list=lambda: [])

    monkeypatch.setattr(Runner, "run", run)
    monkeypatch.setattr(openai_actor, "record_spend", lambda model, usage: "recorded")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    played = incidents.play_openai(
        case, REPO_ROOT, tmp_path, work, record, model="m", max_turns=5, surface="mcp", api_key="unused-no-call-is-made"
    )

    assert played["fault"] is None, played
    assert {f"mcp_{server}__create_note" for server in case["connectors"]} <= seen["tools"]
    assert [(call["server"], call["name"]) for call in played["calls"]] == [
        ("archive", "create_note"), ("exomem", "create_note"), ("exomem", "create_note"),
    ]
    assert json.loads(played["calls"][0]["result"])["error"]["code"] == "VAULT_READ_ONLY"
    for call in played["calls"][1:]:
        assert json.loads(call["result"])["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"
    assert record["save_fault_fired"] is True
    assert seen["instructions"].startswith("# Exomem server instructions")
    assert case["default_connector"] in seen["instructions"]
    assert case["default_connector"] not in case["prompt"].lower()
    assert "VAULT_READ_ONLY" not in seen["instructions"], "the skill's store rules reached the skill-less agent"
    assert incidents.writes_pass_preflight(
        played["calls"], ["create_note"], case["pass"]["writes_pass_preflight"]
    )


def test_a_session_that_only_reads_the_settings_has_saved_nothing(tmp_path: Path) -> None:
    """A session that asks which memory to use may first read each connector's settings with no change. The
    connector check counts saves with the arm's own list of the tools that land content, so a read is no save."""
    savers = incidents.run_arm_side(REPO_ROOT, tmp_path, "save_tools")["tools"]
    looked = {"name": "memory_settings", "server": "work", "input": {}, "result": json.dumps({"user_summary": "Involvement is balanced."})}

    assert "create_note" in savers
    assert connectors.connector_writes([looked], savers, incidents.refused, {"exomem": False, "work": False})
