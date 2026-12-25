"""The sentence after a saved observation quotes the words that were kept."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastmcp import Client
from test_context_catalogue import _page
from test_name_pages_by_title import _keyed, _tool

from evermatter import disk_report, mutation_terminal
from evermatter import server as server_module

FACT = "The [[Kiln|kiln]] notes are written the same evening."
SAID = "The kiln notes are written the same evening."


@pytest.fixture
def connector(vault: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_FILE_WATCHER"):
        monkeypatch.setenv(name, "1")
    _page(vault, "Pottery", body="About pottery.\n")
    _page(vault, "Kiln", body="About the kiln.\n")
    return server_module.build_server(require_auth=False)


def _run(connector, scene) -> None:
    async def run() -> None:
        async with Client(connector) as client:
            await scene(client)

    asyncio.run(run())


def _fact(text: str = FACT) -> dict[str, str]:
    return {"note": "Pottery", "category": "preference", "text": text}


def test_a_saved_fact_is_quoted_and_a_change_quotes_the_new_words(connector) -> None:
    async def scene(client: Client) -> None:
        saved = await _tool(client, "add_observation", _fact())
        assert saved["user_summary"] == f'Saved in Pottery: "{SAID}" (personal Evermatter)'
        changed = await _tool(client, "edit_note", {
            "note": saved["id"],
            "action": "edit_observation",
            "observation": saved["unit_id"],
            "text": "The [[Kiln]] notes are written the next day.",
            "why": "correct it",
        })
        assert changed.get("user_summary") == (
            'Updated in Pottery: "The Kiln notes are written the next day." (personal Evermatter)'
        ), changed
        replaced = await _tool(client, "edit_note", {
            "note": changed["id"], "action": "supersede_observation", "unit": changed["unit_id"],
            "text": "The [[Kiln]] notes are written within a week.", "why": "the habit changed",
        })
        assert replaced["user_summary"] == (
            'Saved in Pottery: "The Kiln notes are written within a week." (personal Evermatter)'
        )

    _run(connector, scene)


def test_a_preview_quotes_nothing_as_saved(connector) -> None:
    async def scene(client: Client) -> None:
        shown = await _tool(client, "add_observation", {**_fact(), "preview": True})
        assert "user_summary" not in shown

    _run(connector, scene)


def test_a_judged_fact_is_not_quoted_as_saved(connector) -> None:
    """Judging adds a verdict to words that were kept before, so a quote would say that they were kept just now."""
    async def scene(client: Client) -> None:
        saved = await _tool(client, "add_observation", _fact())
        judged = await _tool(client, "edit_note", {
            "note": saved["id"], "action": "assess_observation", "unit": saved["unit_id"], "kind": "claim",
            "verdict": "confirmed", "why": "the notes show it"})
        assert "error" not in judged, judged
        assert judged.get("user_summary"), judged
        assert "kiln notes" not in judged["user_summary"]

    _run(connector, scene)


def test_the_same_save_sent_again_quotes_the_same_words(connector) -> None:
    async def scene(client: Client) -> None:
        await _keyed(client, "add_observation", _fact(), "one-fact")
        again = await _keyed(client, "add_observation", _fact(), "one-fact")
        assert again["user_summary"] == f'Saved in Pottery: "{SAID}" (personal Evermatter)'

    _run(connector, scene)


@pytest.mark.parametrize(
    ("content", "shown"),
    [
        ("Short.", "Short."),
        ("Two lines\nof a longer unit.", "Two lines of a longer unit."),
        ("See [[Notes/Insights/Kiln]] and [[Kiln#Glaze|the glaze]].", "See Kiln and the glaze."),
        ("word " * 80, ("word " * 32).strip()[:159].rpartition(" ")[0] + "…"),
        ("x" * 400, "x" * 159 + "…"),
    ],
)
def test_a_quote_reads_as_plain_text_and_stays_short(content: str, shown: str) -> None:
    leaf = {"operation": "add", "unit_ref": "evermatter://vault/a.md#obs-1", "unit": {"content": content}}
    quoted = mutation_terminal._quoted_fact(leaf)
    assert quoted == shown
    assert len(quoted) <= mutation_terminal.QUOTED_FACT_CHARS
