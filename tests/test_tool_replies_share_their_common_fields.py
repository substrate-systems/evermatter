"""A field that several tools return has one meaning, so it has one type: an agent learns it once.

`DIFFERENT` holds the differences of today. Take a row out when its tool is changed; never add one.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from test_mcp_schema_fidelity import _build_server

COMMON = {
    "user_summary": str,
    "reporting_detail": str,
    "notice": str,
    "error": dict,
    "store": dict,
    "next_action": dict,
    "summary": str,
    "id": str,
    "truncated": bool,
}
DIFFERENT = {
    ("create_note", "next_action", "str"),
    ("save_source", "next_action", "str"),
    ("query_records", "truncated", "dict"),
    ("query_plan_items", "truncated", "dict"),
    ("list_review_items", "truncated", "int"),
    ("list_review_items", "summary", "dict"),
}
TITLE = "Harbour crane rota"
NOTE = {"title": TITLE, "content": "## Observations\n\n- [fact] The rota changes on Mondays. #crane", "unlinked_reason": "first note"}
CALLS: tuple[tuple[str, dict], ...] = (
    ("create_note", NOTE),
    ("create_note", {"title": TITLE, "content": "x"}),
    ("save_source", {"title": "Crane manual", "content": "Grease the crane weekly.", "source_kind": "note"}),
    ("save_source", {"title": "Crane manual"}),
    ("save_episode", {"summary": "Changed the crane rota.", "subject": "crane", "worked_on": ["the rota"]}),
    ("save_episode", {"summary": "Changed the crane rota.", "subject": "crane"}),
    ("read_page", {"page": TITLE}),
    ("read_page", {"page": "no such page"}),
    ("add_observation", {"note": TITLE, "category": "fact", "text": "Two cranes run on Mondays."}),
    ("add_observation", {"note": "no such page", "category": "fact", "text": "x"}),
    ("edit_note", {"note": TITLE, "why": "label it", "action": "set_tags", "tags": ["harbour"]}),
    ("edit_note", {"note": "no such page", "why": "label it", "action": "set_tags", "tags": ["harbour"]}),
    ("recall_context", {"turn": "crane rota"}),
    ("recall_context", {"turn": " "}),
    ("search_memory", {"query": "crane"}),
    ("search_memory", {"query": "crane", "relations": ["no-such-relation"]}),
    ("query_records", {}),
    ("query_records", {"collection": "no such collection"}),
    ("add_record", {"collection": "no such collection", "item": {}, "why": "a check"}),
    ("query_plan_items", {}),
    ("add_plan_item", {"collection": "no such collection", "item": {}, "why": "a plan"}),
    ("list_review_items", {}),
    ("decide_review_item", {"review_item": "no such item", "decision": "dismiss"}),
    ("memory_settings", {}),
    ("read_instructions", {}),
    ("inspect_memory", {"operation": "writer.status"}),
    ("inspect_memory", {"operation": "records.describe"}),
    ("manage_memory", {"operation": "records.retract"}),
    ("download_files", {"pages": [TITLE]}),
    ("supersede_note", {"note": TITLE, "why": "a new rota", **{**NOTE, "title": "Harbour crane rota, summer"}}),
    ("supersede_note", {"note": "no such page", "why": "a new rota"}),
)


def test_a_common_field_has_one_type_in_every_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = _build_server(monkeypatch, tmp_path)
    different: set[tuple[str, str, str]] = set()
    answered: set[str] = set()
    for tool, arguments in CALLS:
        reply = asyncio.run(server.call_tool(tool, arguments)).structured_content
        reply = reply.get("result", reply)
        if "error" in reply:
            assert {"code", "message"} <= set(reply["error"]), (tool, arguments)
        else:
            answered.add(tool)
        different |= {(tool, name, type(reply[name]).__name__) for name, kind in COMMON.items()
                      if name in reply and type(reply[name]) is not kind}
    assert different == DIFFERENT
    # Else a changed argument would leave only refusals to look at.
    assert {"create_note", "save_source", "save_episode", "add_observation", "edit_note", "supersede_note"} <= answered
