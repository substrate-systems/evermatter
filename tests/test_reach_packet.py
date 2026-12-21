"""The recall doors carry reach coverage, refs and bounded text."""

import json
from pathlib import Path

import pytest
from test_context_catalogue import _page, _write
from test_context_task_context import _activate_within
from test_standing_rules import _ready, _recall_over_mcp, _schedule

from evermatter import (
    found_units,
    recall_summary,
    served_context,
    stance,
    standing_rules,
    working_set,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import principal


def test_shipped_conventions_run_no_vault_search_and_report_no_gap_for_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The search ships switched off: an `off` block or a skipped stage would tell every recall it fell short."""
    turn = "Which green alumina felt goes in the kiln collar?"
    _page(vault, "Garden fence", body="- [constraint] Use green alumina felt in the kiln collar. (2026-03-15) ^felt\n")
    _ready(vault)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")

    reply = _recall_over_mcp(monkeypatch, turn)
    packet, budget = _activate_within(vault, 50, turn=turn, max_chars=8000, include_timings=True)

    for answer in (reply, packet):
        assert "found" not in answer
        assert not set(recall_summary._LIMIT_FOUND_SEARCH.values()) & set(answer.get("limits", ()))  # noqa: SLF001
        assert recall_summary._SUMMARY_FOUND not in answer["user_summary"]  # noqa: SLF001
        assert not answer["user_summary"].startswith("Memory did not finish searching")
    assert found_units.STAGE not in packet["timings"]["stages"]
    assert found_units.STAGE not in budget.skipped + budget.truncated


def test_default_mcp_recall_says_the_vault_search_was_cut(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _schedule(vault)
    _write(vault, "Knowledge Base/_Schema/activation-conventions.yaml", "schema_version: 1\nbudgets:\n  found_enabled: 1\n")
    _ready(vault)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    exhausted = working_set.budget_exhausted
    monkeypatch.setattr(working_set, "budget_exhausted", lambda stage, *args, **kwargs: (
        stage == found_units.STAGE or exhausted(stage, *args, **kwargs)
    ))

    packet = _recall_over_mcp(monkeypatch)

    assert packet["standing_rules"]["state"] == "ready"
    assert packet["found"] == {
        "state": "unavailable", "search": "cut",
        "rules": [], "units": [], "rules_overflow_refs": [], "units_overflow_refs": [],
    }
    assert any("search of stored entries ran out of time" in limit for limit in packet["limits"])


def test_found_text_and_references_survive_compact_hook_and_private_audit(vault: Path) -> None:
    entry = {
        "ref": "exomem://vault/Notes/moss-bed.md#firings",
        "page_ref": "exomem://vault/Notes/moss-bed.md",
        "title": "Moss bed",
        "text": "Fire the celadon on a separate shelf.",
        "date": "2026-03-01",
        "review_due": "2026-04-01",
    }
    other = {"ref": entry["page_ref"] + "#cooling", "page_ref": entry["page_ref"], "title": entry["title"]}
    found = {
        "state": "ready", "search": "words", "about": found_units.ABOUT, "pending": True,
        "rules": [entry], "units": [],
        "rules_overflow_refs": [other], "units_overflow_refs": [],
        "rules_omitted": 2, "units_omitted": 0,
    }
    packet = {"map": {"state": "empty", "items": []}, "found": found}
    recall_summary.attach(packet)
    compact = recall_summary.project(packet)
    assert compact["found"] == found
    assert recall_summary._SUMMARY_FOUND in compact["user_summary"]  # noqa: SLF001
    assert any("may miss other phrasings" in limit and "Recent changes" in limit for limit in compact["limits"])

    rendered = hook._format_working_set_block(packet, 4000)
    assert found["about"] in rendered
    assert "ready, search: words, pending writes: yes" in rendered
    assert found_units.item_line(entry) in rendered
    assert found_units.overflow_line([other], 2, name="rules") in rendered

    with principal.request_scope(principal.owner_principal()):
        identifier = served_context.append(vault, packet)
        assert identifier
        record = served_context.read(vault, served_context_id=identifier)["record"]["found"]
    assert record["rules_refs"] == [entry["ref"]]
    assert record["rules_overflow_refs"] == [other["ref"]]
    recorded = json.dumps(record)
    assert entry["text"] not in recorded and entry["title"] not in recorded


def test_partial_stance_keeps_context_when_rendered_then_held() -> None:
    item = {
        "text": "Mark the shelf number before firing.",
        "ref": "exomem://vault/Notes/workshop.md#shelf",
        "title": "Workshop",
        "review_due": "2026-05-01",
    }
    more = {"title": item["title"], "ref": "exomem://vault/Notes/workshop.md#vent"}
    block = {
        "state": "partial", "reason": "truncated", "generation": "stance-v1", "items": [item],
        "overflow_refs": [more], "omitted": 1,
    }
    packet = {"map": {"state": "empty", "items": []}, "stance": block, "standing_rules": {
        "state": "ready", "items": [item],
    }}
    compact = recall_summary.project(packet)
    assert compact["stance"]["state"] == "partial"
    assert compact["stance"]["reason"] == "truncated"
    assert compact["stance"]["overflow_refs"] == [more]
    assert compact["stance"]["omitted"] == 1
    assert compact["standing_rules"]["items"][0]["review_due"] == item["review_due"]

    rendered, _, complete, _ = hook._format_map_with_slice(packet, 4000, "")
    assert complete and "stance (partial, truncated)" in rendered
    assert stance.item_line(item) in rendered
    assert stance.overflow_line(more) in rendered
    assert "stance: 1 more not shown." in rendered
    assert standing_rules.item_line(item) in rendered

    held = {**block, "state": "unchanged", "items": [], "overflow_refs": []}
    compact_held = recall_summary.project({"stance": held})["stance"]
    assert compact_held["state"] == "unchanged" and compact_held["omitted"] == 1
    rendered, complete = hook._format_stance_block(held)
    assert complete and "stance (unchanged, truncated)" in rendered
    assert item["text"] not in rendered and more["ref"] not in rendered
