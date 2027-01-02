"""A fact recorded about a subject on another page reaches the agent that recalls or reads that subject.

The workflow: the user corrects which dog is theirs, the agent records the correction on the stable's page with a
link to the user's dog, and a later agent asks memory about the dog. The checks name what only the served replies
catch: a compact recall reply that drops the lead's connections (and with them the correction), a connection to a
page the caller may not see, and a brief that blanks the names of the pages a unit links.

Invented names throughout.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from test_activate_context_surface import _surface_server
from test_context_catalogue import _built

from evermatter import epistemic_graph, find, lexstore, topic_brief
from evermatter.governance import egress

KB = "Knowledge Base"
DOG = f"{KB}/Entities/Pets/Juniper.md"
STABLE = f"{KB}/Entities/Organizations/Hollin Farm Stables.md"
CORRECTION = "Moss is the stable's dog at Hollin Farm Stables, not the user's dog. The user's dog is Juniper."
TURN = "Can you remind me about my dog?"


def _put(vault: Path, rel: str, text: str) -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return rel


def _world(vault: Path) -> None:
    _put(vault, DOG, (
        "---\nexomem_id: 5b0e7c1a-3d52-5f0e-8a41-9c27d6e4b310\ntype: entity\nentity_type: pet\ntitle: Juniper\n"
        'summary: "My own dog: a four-year-old brindle collie cross who lives with me."\n---\n\n'
        "# Juniper\n\nJuniper is my own dog, a brindle collie cross who loves fetch on the common.\n"
    ))
    # The correction as agents record it: on the stable's page, linking the user's dog and a page for Moss
    # that nobody wrote.
    _put(vault, STABLE, (
        "---\nexomem_id: 8e41b6d2-70c9-5a3b-b1f4-2d6a9c0e5f73\ntype: entity\nentity_type: organization\n"
        "title: Hollin Farm Stables\n---\n\n# Hollin Farm Stables\n\nA livery yard I visit on Saturdays.\n\n"
        "## Observations\n\n"
        "- [correction] [[Moss]] is the stable's dog at [[Hollin Farm Stables]], not the user's dog. "
        "The user's dog is [[Juniper]].\n"
    ))


def _index(vault: Path) -> None:
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    find.clear_cache()
    topic_brief._CACHE.clear()


def _call(vault: Path, monkeypatch: pytest.MonkeyPatch, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    mcp = _surface_server(monkeypatch)

    async def run() -> dict[str, Any]:
        async with Client(mcp) as client:
            # The served graph is the one a starting server proves current, as a live deployment does.
            assert epistemic_graph.EpistemicGraphIndex(vault).validate_startup_snapshot() is True
            result = await client.call_tool(tool, arguments)
        return result.structured_content

    return asyncio.run(run())


def _dog_lead(reply: dict[str, Any]) -> dict[str, Any]:
    # A cut reply names a lead once, by the reference that opens its page, so its title identifies it here.
    return next(item for item in reply["task_context"]["candidates"] if item["title"] == "Juniper")


@pytest.fixture
def served(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    # Reasons quote a line only with the resolver that a warm deployment holds resident.
    monkeypatch.setattr(
        find, "borrow_query_resolver", lambda root, visible=None, **kwargs: find._get_query_resolver(root),
    )
    _world(vault)
    return vault


def test_the_compact_recall_reply_carries_the_fact_another_page_records_about_a_lead(
    served: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default reply used to keep the lead and drop its connections, so the later agent never saw the correction."""
    _index(served)

    reply = _call(served, monkeypatch, "recall_context", {"turn": TURN})

    lead = _dog_lead(reply)
    assert [(link["title"], link["why"]) for link in lead["links"]] == [
        ("Hollin Farm Stables", f"links_to (inbound): [correction] {CORRECTION}"),
    ]
    assert set(lead["links"][0]) <= {"title", "target_ref", "why", "history"}
    assert "diagnostics" not in reply


def test_a_connection_from_a_page_the_caller_may_not_see_stays_out_of_the_compact_reply(
    served: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    hidden = _put(served, f"{KB}/Notes/Insights/vet-visit.md", (
        "---\ntype: insight\nstatus: active\n---\n\n# vet-visit\n\n"
        "- [fact] The boarding kennel keeps [[Juniper]] on Tuesdays.\n"
    ))
    _index(served)
    real = egress.release_walk_filter

    def refuse_hidden(*args: Any, **kwargs: Any):
        inner = real(*args, **kwargs)
        return lambda path: path != hidden and (inner is None or inner(path))

    monkeypatch.setattr(egress, "release_walk_filter", refuse_hidden)
    # A reader with a release filter, as a shared-access reader is.
    monkeypatch.setattr(egress, "restricted_release_filter", lambda *args, **kwargs: refuse_hidden(*args, **kwargs))

    reply = _call(served, monkeypatch, "recall_context", {"turn": TURN})

    (link,) = _dog_lead(reply)["links"]
    assert link["title"] == "Hollin Farm Stables"
    assert "boarding kennel" not in json.dumps(reply) and "vet-visit" not in json.dumps(reply)
    # For a reader with a release filter a link to no page may name a page withheld from it, so the line is not quoted.
    assert "Moss" not in link["why"]


def test_a_brief_shows_the_names_of_the_pages_its_units_link(served: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The brief served "at , not the user's dog." for a unit whose links name pages the reader sees."""
    note = _put(served, f"{KB}/Notes/Insights/dog-notes.md", (
        "---\ntype: insight\nstatus: active\nexomem_id: 0b7c2e4d-1a3f-4e5b-9c6d-7e8f9a0b1c2d\n---\n\n# dog-notes\n\n"
        "## Summary\n\n- [fact] [[Moss]] is the stable's dog at [[Hollin Farm Stables]], not the user's dog.\n"
    ))
    epistemic_graph.EpistemicGraphIndex(served).rebuild_all()
    _index(served)

    brief = _call(served, monkeypatch, "read_page", {"page": note, "part": "brief"})

    texts = [item.get("text") for item in brief["items"]]
    assert "Moss is the stable's dog at Hollin Farm Stables, not the user's dog." in texts
