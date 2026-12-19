"""The OpenAI actor can play an http incident case on the unit's signed-in loopback server.

A chat client reaches Exomem over HTTP with a verified session, and only that session can hand a file's bytes to
the product (``upload_files``); a stdio server refuses the handoff. These tests run the actor's own connection
path against the arm's real loopback server, with a scripted agent in place of the model: no provider is called.
The SDK is not a dependency of the product, so the tests skip where it is not installed
(``uv run --no-project --python <interpreter with the product's dependencies> --with openai-agents pytest``).
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from membench.outcome.incidents import __main__ as incidents
from membench.outcome.incidents import openai_actor
from membench.outcome.isolation import REPO_ROOT

pytest.importorskip("agents", reason="needs the OpenAI Agents SDK (see the module docstring)")

pytestmark = pytest.mark.timeout(600)

PENDING = "MUTATION_ACKNOWLEDGEMENT_PENDING"


def scripted_agent(monkeypatch, steps: list[tuple[str, dict]], seen: dict) -> None:
    """Replace the model with ``steps``: each (tool, arguments) is called on the agent's own MCP connection.

    Only the main session is scripted; a case's follow-up session answers without a call.
    """
    from agents import Runner

    sessions = []

    async def run(agent, conversation, max_turns=None):
        sessions.append(agent)
        server = agent.mcp_servers[0]
        if len(sessions) > 1:
            return SimpleNamespace(
                raw_responses=[], new_items=[], final_output="later", to_input_list=lambda: []
            )
        seen["tools"] = [tool.name for tool in await server.list_tools()]
        seen["results"] = []
        for tool, arguments in steps:
            result = await server.call_tool(tool, arguments)
            seen["results"].append(openai_actor.output_text(result.content[0].model_dump()))
        return SimpleNamespace(
            raw_responses=[], new_items=[], final_output="scripted", to_input_list=lambda: []
        )

    monkeypatch.setattr(Runner, "run", run)
    monkeypatch.setattr(openai_actor, "record_spend", lambda model, usage: "recorded")
    monkeypatch.setenv("OPENAI_API_KEY", "unused-no-call-is-made")


def play_http(case: dict, root, record: dict, **extra) -> dict:
    return openai_actor.play(
        case,
        REPO_ROOT,
        root,
        record,
        server_instructions="x",
        model="m",
        max_turns=5,
        timeout=300,
        mint=incidents.minter(REPO_ROOT, root, None),
        **extra,
    )


def seeded(tmp_path, case_id: str) -> tuple[dict, dict]:
    case = next(iter(incidents.load_cases([case_id])))
    _, record, _ = incidents.seed_unit(case, REPO_ROOT, tmp_path, None)
    return case, record


def test_an_http_case_signs_in_warms_lists_the_tools_and_calls_one_over_http(
    tmp_path, monkeypatch
) -> None:
    case, record = seeded(tmp_path, "interrupted-write")
    case = {k: v for k, v in case.items() if k != "withhold_first_write_ack"}
    seen: dict = {}
    scripted_agent(monkeypatch, [("recall_context", {"turn": "What do you hold on bikes?"})], seen)

    played = play_http(case, tmp_path, record)

    assert played["fault"] is None, played
    assert record["transport"] == "http"
    assert isinstance(record["warm_seconds"], float)
    # The tools a handoff needs exist only on the signed-in HTTP session.
    assert {"recall_context", "upload_files"} <= set(seen["tools"])
    assert json.loads(seen["results"][0])  # the server answered the call as the signed-in owner


def test_an_http_case_that_withholds_an_acknowledgement_goes_through_the_loopback_proxy(
    tmp_path, monkeypatch
) -> None:
    case, record = seeded(tmp_path, "interrupted-write")
    settings = incidents.run_arm_side(REPO_ROOT, tmp_path, "withhold")
    item = {"bike": "Yellow tandem", "repaired_on": "2026-11-16", "work_done": "Fitted new brake cables"}
    write = ("add_record", {"collection": "Bike repairs", "item": item, "why": "reported by the user"})
    seen: dict = {}
    scripted_agent(monkeypatch, [write], seen)

    played = play_http(case, tmp_path, record, withhold=settings)

    assert played["fault"] is None, played
    assert record["transport"] == "http"
    assert json.loads(seen["results"][0])["error"]["code"] == PENDING
    logged = json.loads((tmp_path / "wire.json").read_text())
    assert [(c["tool"], c["withheld"]) for c in logged if c["tool"] == "add_record"] == [
        ("add_record", True)
    ]


def test_an_http_case_without_a_sign_in_is_refused_before_any_server_starts(tmp_path) -> None:
    with pytest.raises(ValueError, match="mint"):
        openai_actor.play(
            {"id": "x", "prompt": "hi", "transport": "http", "pass": {}},
            REPO_ROOT,
            tmp_path,
            {},
            server_instructions="x",
            model="m",
            max_turns=5,
            timeout=5,
        )


class ArmingJourney:
    """The two calls `openai_actor.play` makes around each journey session; arms the session's save fault as
    `JourneyUnit.before` does, and keeps what `after` hands back."""

    def __init__(self, root, fault: dict):
        self.root, self.fault, self.after_calls = root, fault, []

    def before(self, number, server) -> bool:
        incidents.save_fault.arm(self.root, self.fault)
        return True

    def after(self, number, server, **session) -> None:
        self.after_calls.append(session)


def test_an_openai_journey_session_takes_its_armed_save_fault(tmp_path, monkeypatch) -> None:
    # Fails if the OpenAI actor's journey server starts without the fault hooks: the save would land, and a
    # failed-write-recovery step would grade a healthy save instead of the recovery.
    case, record = seeded(tmp_path, "interrupted-write")
    item = {"bike": "Yellow tandem", "repaired_on": "2026-11-16", "work_done": "Fitted new brake cables"}
    write = ("add_record", {"collection": "Bike repairs", "item": item, "why": "reported by the user"})
    case = {
        **{k: v for k, v in case.items() if k not in ("prompt", "turns", "follow_up", "withhold_first_write_ack")},
        "sessions": [{"id": "save", "turns": ["log the repair"], "save_fault": {"mode": "pending_lost"}}],
    }
    seen: dict = {}
    scripted_agent(monkeypatch, [write], seen)
    journey = ArmingJourney(tmp_path, {"mode": "pending_lost"})

    played = play_http(case, tmp_path, record, journey=journey)

    assert played["fault"] is None, played
    # The fault hook claimed the armed fault and the scripted save took it.
    assert any(tmp_path.glob("save-fault.fired.*"))
    assert journey.after_calls[0]["notional_usd"] == [None]  # no price given: the cost is unknown, never 0
