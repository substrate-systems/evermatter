"""A refused call of a typed write tool still says which save it was, so its input is kept.

OpenSpec keep-every-write-attempt, "A refused covered save keeps its input". Several routes of one tool can fit a call,
so the tool reads its own refused calls (`WireTool.reads`). These tests need no vault: the reading is pure.
"""

from __future__ import annotations

from itertools import combinations
from typing import Any, get_args

import pytest

from evermatter import commands, public_tools, write_intake_carried
from evermatter.cli_ops import OpError
from evermatter.operation_entries import singleton_custody
from evermatter.public_surface import _CONTEXT, public_surface
from evermatter.public_tools import TOOLS

ACTIONS = get_args(TOOLS["edit_note"].model.model_fields["action"].annotation)
#: One value for each field that a tool reading its refused calls takes.
_VALUES: dict[str, Any] = {
    "note": "Ladder", "why": "it changed", "old_text": "dry", "new_text": "damp", "replace_all": True,
    "edits": [{"old_text": "oak", "new_text": "pine"}], "heading": "Risks", "position": "append", "create_missing": True,
    "body": "All of it.", "tags": ["done"], "fields": {"status": "open"}, "row": "Tide", "take": "Good.",
    "overwrite": True, "observation": "gate", "expected_revision": 2, "retire_units": ["gate"], "revision": "abc",
    "unit": "oak", "span": "The ladder is oak.", "verdict": "confirmed", "check_by": "2026-04-02", "kind": "claim",
    "as_of": "2026-03-02", "category": "fact", "text": "The shed is dry.", "context": "in March",
    "links": [{"relation": "supports", "page": "Gate"}], "unlinked_reason": "a page of its own", "review": "token",
    "detail": "full", "collection": "Launch", "plan_item": "p3x7t2k.7mna", "changes": {"title": "Draft"},
    "status": "active", "scope": "House", "name": "log.txt", "title": "Log", "description": "The log.",
    "domain": "house", "sensitivity": ["health"], "options": {"raw_protection": True},
    "files": [{"file_id": "f1", "download_url": "https://files.example/f1"}],
}


def _refused(tool: str, call: dict) -> OpError | None:
    """The refusal of `call` before its command runs; None where the tool takes it."""
    try:
        public_surface().resolve(tool, call, commands.product_commands_for("mcp"), strict=True, passthrough=frozenset())
    except OpError as error:
        return error
    return None


def _named(value: Any) -> list:
    """Every text and number inside a value."""
    if isinstance(value, dict):
        return [each for part in value.values() for each in _named(part)]
    return [each for part in value for each in _named(part)] if isinstance(value, list) else [value]


@pytest.mark.parametrize("action", ACTIONS)
def test_the_reading_of_a_call_that_the_tool_takes_is_its_translation(action: str) -> None:
    """Two readings of one call would compare a refused save with its own resend as two different saves."""
    tool, taken = TOOLS["edit_note"], 0
    own = sorted(public_tools._EDIT_ACTION_FIELDS[action][0])
    shared = {"note": "bda53xy.yehw", "why": "it changed", "action": action}
    for beside in ({}, {"unlinked_reason": "its own page", "review": "token", "detail": "full"}, {"preview": True}):
        for size in range(len(own) + 1):
            for fields in combinations(own, size):
                call = {**shared, **beside, **{name: _VALUES[name] for name in fields}}
                try:
                    translated = tool.translate(dict(call), _CONTEXT)
                except public_tools.Refusal:
                    continue
                taken += 1
                assert tool.reads(call) == (*translated, {}), call
    assert taken


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("odd", [None, 5, "text", ["text", 5, None], {"text": 5}], ids=["as-sent", "number", "text", "list", "object"])
def test_every_refused_edit_of_a_named_action_is_kept_with_all_its_values(action: str, odd: Any) -> None:
    """Defect: the routes of edit_note tied for a refused call, so the call selected no command and its input was lost."""
    refused = 0
    fields = [name for name in TOOLS["edit_note"].model.model_fields if name not in ("action", "preview")]
    for size in (0, 1, 2, len(fields)):
        for sent in combinations(fields, size):
            call = {"action": action, **{name: _VALUES[name] if odd is None else odd for name in sent}}
            error = _refused("edit_note", call)
            if error is None:
                continue
            refused += 1
            assert getattr(error, "kept_leaf", None) is not None, call
            _command, leaf, left = TOOLS["edit_note"].reads(call)
            # The tool takes `replace_all` beside a list and does not use it, so no save holds it.
            unused = {"action", "replace_all"} if "edits" in call else {"action"}
            said = _named({name: value for name, value in call.items() if name not in unused})
            lost = [each for each in said if each not in [None, *_named(leaf), *_named(left)]]
            assert not lost, (call, leaf, left)
    assert refused


@pytest.mark.parametrize(("call", "command", "left"), [
    ({"text": "Paid 12."}, "preserve_evidence", {}),
    ({"text": "Paid 12.", "files": _VALUES["files"]}, "preserve_artifacts", {"text": "Paid 12."}),
    ({"text": "Paid 12.", "title": "Pier", "options": {"title": "Ferry"}}, "preserve_evidence", {"title": "Ferry"}),
], ids=["no-name", "text-and-files", "two-titles"])
def test_refused_evidence_is_kept_with_all_its_values(call: dict, command: str, left: dict) -> None:
    error = _refused("save_evidence", {"scope": "House", "category": "log", **call})

    assert error.command.name == command and error.kept_leaf
    assert TOOLS["save_evidence"].reads(call)[2] == left


@pytest.mark.parametrize("sent", [
    ("plan_item",), ("collection", "plan_item"), ("plan_item", "why"), ("plan_item", "status"), ("plan_item", "changes"),
    ("collection", "plan_item", "why"),
], ids="-".join)
def test_a_refused_edit_of_a_named_plan_item_is_kept(sent: tuple[str, ...]) -> None:
    """The same tie: both kinds of edit of a plan item fit a call that says too little."""
    error = _refused("edit_plan_item", {name: _VALUES[name] for name in sent})

    assert error.command.name == "plan_memory" and error.kept_leaf["item_id"] == _VALUES["plan_item"]


def test_two_statuses_of_a_plan_item_are_both_read() -> None:
    call = {"collection": "Launch", "plan_item": "p3x7t2k.7mna", "why": "it moved", "status": "done", "changes": {"status": "open"}}

    assert _refused("edit_plan_item", call).kept_leaf["changes"] == {"status": "done"}
    assert TOOLS["edit_plan_item"].reads(call)[2] == {"status": "open"}


@pytest.mark.parametrize(("tool", "call"), [
    *(("edit_note", {"note": "Ladder", "why": "it changed", "action": action, "preview": True, "colour": "green"})
      for action in ACTIONS),
    ("edit_note", {"note": "Ladder", "why": "it changed", "action": "paint", "body": "All of it."}),
    ("edit_note", {"note": "Ladder", "why": "it changed", "body": "All of it."}),
    ("save_evidence", {"scope": "House", "category": "log"}),
], ids=[*ACTIONS, "unknown-action", "no-action", "no-evidence"])
def test_a_preview_and_a_call_that_names_no_save_keep_nothing(tool: str, call: dict) -> None:
    error = _refused(tool, call)

    assert error is not None and getattr(error, "kept_leaf", None) is None


_CUSTODY = singleton_custody("edit_memory", {})
_LANDED = {"path": "Ladder", "why": "it changed", "operation": {
    "kind": "replace_string", "old_string": "dry", "new_string": "The shed is damp.\nThe gate is pine.", "tags": ["done", "wet"]}}


@pytest.mark.parametrize(("name", "value", "stands"), [
    ("tags", ["done"], True), ("tags", ["done", "red"], False), ("tags", [], True), ("heading", "Risks", False),
    ("replace_all", True, False), ("replace_all", False, True), ("as_of", 0, False),
    # Only a word under a name that Evermatter does not have says nothing.
    ("colour", "green", True), ("options", {"colour": "green"}, True), ("options", {"heading": "Risks"}, False),
    # A text is found wherever it stands, and one that stands nowhere was not saved.
    ("takeaway", "The gate is pine.", True), ("takeaway", "The gate is oak.", False), ("options", {"notes": ["The gate is oak."]}, False),
    # The version that a call checked is no value that it saves.
    ("expected_hash", "abc", True),
])
def test_a_value_that_the_command_has_no_argument_for_stands_in_the_later_save(name: str, value: Any, stands: bool) -> None:
    """Defect: a value under a name that the command does not take was dropped, and the row that held it closed."""
    known = frozenset({"tags", "heading", "replace_all", "as_of", "expected_hash", "options"})

    assert write_intake_carried.holds_beside(_LANDED, [(name, value)], _CUSTODY, frozenset(), known) is stands
