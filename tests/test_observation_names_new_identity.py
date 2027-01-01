"""An observation that newly wikilinks a name with no page answers with the route and when to take it.

The case is a hookless client: it sees only the listed `create_note` and `add_observation` tools and their
results. Each test drives the in-process MCP server, over a vault of files and over a vault in store mode,
and reads the reply after the terminal projection. Names and pages are invented.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from test_undeclared_referents import _isolated_settings as _isolated_settings
from test_vault_store_migration import coordinator_url as coordinator_url
from test_vault_store_migration import vault as vault  # noqa: F811 -- `stored` builds on it
from test_vault_store_served import service as service  # noqa: F811
from test_vault_store_served import stored as stored
from test_vocabulary_registries import _served

from evermatter import capture_sweep
from evermatter import server as server_module

NOTE = "Harbour review"
PASSING = "Met Dana Roe in passing, a contractor at Tidal Ledger Works."
LINKED = "Met [[Dana Roe]], a contractor at Tidal Ledger Works, about the pier."


def _past_warm_up(call):
    """The same call, retried while a just-started server answers that it still warms up (the refusal itself says so)."""

    def settled(tool: str, arguments: dict) -> dict:
        deadline = time.monotonic() + 60
        while True:
            reply = call(tool, arguments)
            warming = reply.get("error", {}).get("code") in ("MUTATION_WARMING", "RETRIEVAL_INDEX_WARMING")
            if not warming or time.monotonic() > deadline:
                return reply
            time.sleep(0.5)

    return settled


def _observe_twice(call) -> tuple[dict, dict]:
    """Add a passing mention, then a wikilinked one, to one existing page; return both replies."""
    call = _past_warm_up(call)
    made = call("create_note", {
        "title": NOTE, "type": "insight", "unlinked_reason": "A standalone harbour review.",
        "content": "## Observations\n\n- [finding] The pier holds.\n",
    })
    assert "error" not in made, made
    arguments = {"note": NOTE, "category": "finding", "unlinked_reason": "A standalone harbour review."}
    passing = call("add_observation", {**arguments, "text": PASSING})
    linked = call("add_observation", {**arguments, "text": LINKED})
    assert "error" not in passing and "error" not in linked, (passing, linked)
    return passing, linked


def _assert_names_the_person_with_the_route_and_when_to_take_it(passing: dict, linked: dict) -> None:
    assert "undeclared_referents" not in passing, "a name with no wikilink offers nothing"
    block = linked["undeclared_referents"]
    assert [item["name"] for item in block["names"]] == ["Dana Roe"]
    route = block["names"][0]["route"]
    assert route["tool"] == "manage_memory"
    assert route["args"]["operation"] == "connections.create_entity"
    assert route["args"]["arguments"]["name"] == "Dana Roe"
    assert block["guidance"] == capture_sweep.REFERENTS_GUIDANCE


def test_an_observation_that_links_a_new_person_gets_the_create_entity_route_over_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _vault, call = _served(tmp_path, monkeypatch)

    _assert_names_the_person_with_the_route_and_when_to_take_it(*_observe_twice(call))


@pytest.mark.timeout(300)  # a store-mode vault is migrated before the case starts
def test_an_observation_that_links_a_new_person_gets_the_create_entity_route_in_store_mode(
    stored, service, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from _public_call import public_call

    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    mcp = server_module.build_server(require_auth=False)

    def call(tool: str, arguments: dict) -> dict:
        content = asyncio.run(
            mcp.call_tool(*public_call(tool, arguments), run_middleware=True)
        ).structured_content
        return content["result"] if set(content) == {"result"} else content

    _assert_names_the_person_with_the_route_and_when_to_take_it(*_observe_twice(call))
