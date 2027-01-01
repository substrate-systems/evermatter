"""A refused save stays listed until a later save holds everything that it would have saved: every command, every argument.

OpenSpec keep-every-write-attempt, decision 15. The commands, their operations and their arguments come from the registry
(`operation_entries`), so a new covered command fails here until it has an example call, and so does a new argument. For
each operation one refused call is kept in a real intake store. Then a call lands that differs from it in one argument:
the value is another one, is left out, or is cut. Where the refusal was about that argument, only a correction closes:
another value in the same place, or the same text with markup added.
`pytest -rP` prints the table of each operation.
"""

from __future__ import annotations

import copy
import inspect
import json
import sqlite3
import time
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from test_write_no_loss import _command, _owner_attempt

from evermatter import (
    commands,
    operation_entries,
    write_intake,
    write_intake_carried,
    write_intake_kept,
    write_intake_target,
)
from evermatter.edit_operations import OPERATION_MODELS
from evermatter.governance.principal import local_owner_principal, request_scope


class Text(str):
    """A value in sentences. Each of its lines must stand in the text that replaces it."""


#: The arguments that no command stores, each with what it does instead. An argument that is stored has no place here.
NOT_STORED = {
    "response_detail": "it picks the parts of the reply",
    "relation_review_hash": "it names the draft that was reviewed",
    "transition_token": "a preview issued it",
    "target_fingerprints": "they check the versions of corrected units",
    "draft_id": "a preview issued it for a page that did not exist",
    "draft_hash": "a preview issued it",
    "draft_token": "a preview issued it",
    "identity_decision": "it lets a save through that resembles another page",
    "expected_sha256": "it checks the bytes that were sent",
    "capture_reservation": "a capture issued it",
}
#: A preview saves nothing, and an upload only issues a ticket, so neither is ever kept.
NO_SAVE = {"validate_only", "upload"}
#: Where an edit changes its page. A corrected place closes its row by a redeem and by nothing else.
PLACES = {"old_string", "heading", "section_position", "row_key", "unit", "unit_ref", "span"}
#: The arguments that select the operation, compared in a test of their own.
SELECTORS = {"action", "operation", "operation.kind"}

COLLECTION = "0f0e0d0c-0b0a-4908-8706-050403020100"
PAGE = "Knowledge Base/Notes/Meadow.md"
STATEMENT = "evermatter://memory/0a0b0c0d-0e0f-4a0b-8c0d-0e0f0a0b0c0d#unit-aaaa.1111"
ITEM = "11112222-3333-4444-8555-666677778888"
HASH = "a" * 64
WHY = Text("It was agreed in the shed.")
BODY = Text("The north meadow floods in spring.\n\nThe gate stays shut until May.")
FILES = [{"file_id": "file-1", "file_name": "map.txt"}, {"file_id": "file-2", "file_name": "plan.txt"}]
WORDS = [{"file_id": "file-1", "text": "north"}, {"file_id": "file-2", "text": "south"}]
LINKS = [{"kind": "supports", "target": "Gate"}, {"kind": "part_of", "target": "Farm"}]
CLASSES = ["location", "financial"]
FIELDS = {"title": "Mow the meadow", "count": 3}
CHOICE = {"outcome": "distinct", "candidate_fingerprint": HASH}
VOCABULARY = {"domain": "farm", "decision": "new"}

_NOTE = {
    "content": BODY, "title": "Meadow", "slug": "meadow", "note_type": "pattern", "project": "farm",
    "projects": ["farm", "shed"], "tags": ["meadow", "gate"], "sources": ["Map", "Plan"], "status": "active",
    "severity": "low", "pattern_type": "seasonal", "domain": "farm", "started": "2026-03-01", "duration": "2 weeks",
    "hypothesis": Text("The drain is blocked."), "n": 12, "concluded": "2026-03-15", "outcome": "confirmed",
    "medium": "field", "recorded": "2026-03-02", "published": "2026-03-20", "host": "Oda", "editor": "Tamlin",
    "bridge_of": ["Map", "Plan"], "bridge_scope": "farm", "bridge_review": "reviewed", "project_category": "land",
    "validate_only": False, "draft_id": "draft-1", "draft_hash": HASH, "draft_token": "token-1",
    "relation_disposition": "reviewed_none", "relation_review_hash": HASH,
    "relation_review_reason": Text("No page fits it."), "vocabulary_decision": VOCABULARY, "response_detail": "full",
}
_CAPTURE = {
    "title": "Meadow map", "content": BODY, "slug": "meadow-map", "source_type": "map", "url": "https://maps.invalid/1",
    "tags": ["meadow", "gate"], "why_captured": WHY, "compile_guidance": True, "suggested_title": "Map",
    "source_kind": "map", "domain": "farm", "projects": ["farm", "shed"], "files": FILES, "raw_protection": True,
    "expected_sha256": HASH, "passages": [{"key": "1", "text": "north"}, {"key": "2", "text": "south"}],
    "capture_reservation": {"id": "r-1", "token": "t-1"}, "document_form": "letter", "custody_only": True,
    "sensitivity": CLASSES, "link": {"provider": "maps", "url": "https://maps.invalid/1"}, "discussion": "Evidence/1.md",
    "transcriptions": WORDS, "fetch_link": True, "response_detail": "full", "keep_secret": True,
}
_FOUND = {
    "adoption": {"handle": "h-1", "role": "source"}, "import_identity": "import-1",
    "derivative": {"image": "i-1", "region": "north"}, "source_identity": {"provider": "maps", "id": "1"},
}
_REVIEW = {
    "transition_token": "token-1", "relation_disposition": "reviewed_none", "relation_review_hash": HASH,
    "relation_review_reason": Text("No page fits it."),
}
_PARENT = {"path": PAGE, "expected_hash": HASH, "expected_fingerprint": HASH, "expected_revision": 4, "reason": WHY}
_CLAIM = {
    **_PARENT, **_REVIEW, "category": "fact", "content": BODY, "kind": "finding", "tags": ["meadow", "gate"],
    "context": Text("It was a wet year."), "relations": LINKS, "verdict": "likely", "check_by": "2026-05-01",
    "as_of": "2026-03-01", "until": "2026-06-01", "id": "north", "target_fingerprints": {"a": HASH, "b": HASH},
    "validate_only": False,
}
#: The three names of one statement. A call gives one of them.
_UNITS = ({"unit_ref": STATEMENT}, {"unit": "unit-aaaa.1111"}, {"span": Text("The gate is shut.")})
_CLAIMS = [{**_CLAIM, **unit} for unit in _UNITS]
_MOVED = [{**_PARENT, "unit_ref": STATEMENT, "transition_token": "token-1", "validate_only": False}]
_SNAPSHOT = {"collection": COLLECTION, "expected_container_hash": HASH, "why": WHY}
_ITEM = {"expected_item_version": HASH}
_REVISED = {**_SNAPSHOT, "expected_manifest_hash": HASH, "manifest_text": BODY}
_REBASED = {**_SNAPSHOT, "expected_manifest_hash": HASH, "acknowledged_gap_codes": ["gap-1", "gap-2"]}
_STARTED = {"manifest_path": "Records/Meadow/_collection.yaml", "manifest_text": BODY, "why": WHY, "scaffold": True}
_BESIDE = {
    "references": {"seller": "People", "field": "Places"}, "new_fields": ["seller", "field"], "held": "held-1",
    "hold": True, "effective_at": "2026-03-01",
}


def _either(call: Mapping[str, Any], *names: Mapping[str, Any]) -> list[dict[str, Any]]:
    """`call` with each of the names that it can give its row."""
    return [{**call, **name} for name in names]


def _edit(kind: str, **values: Any) -> list[dict[str, Any]]:
    return [{
        "path": PAGE, "why": WHY, "validate_only": False, "identity_decision": CHOICE,
        "retire_units": ["unit-a", "unit-b"], "response_detail": "full",
        "operation": {"kind": kind, "expected_hash": HASH, "validate_only": False, **_REVIEW, **values},
    }]


#: The full example calls of each operation. Together they give every argument that the operation takes.
EXAMPLES: dict[tuple[str, str], list[dict[str, Any]]] = {
    ("capture_source", "0"): [_CAPTURE],
    ("capture_source", "1"): [{**_CAPTURE, **_FOUND}],
    ("capture_source", "2"): [{
        **_CAPTURE, **_FOUND, "correction": {"expected_hash": HASH, "supersedes": PAGE, "reason": "The map was old."},
    }],
    ("connect_memory", "create-entity"): [{
        "entity_type": "concept", "name": "Meadow", "slug": "meadow", "summary": Text("A wet field by the river."),
        "why_in_kb": WHY, "tags": ["meadow", "gate"], "connections": ["Gate", "Farm"],
        "affiliation": Text("It belongs to the farm."), "relationship": "neighbour", "domain": "farm", "language": "en",
        "repo": "farm/tools", "license": "MIT", "used_in": ["Farm", "Shed"], "decided": "2026-03-01", "project": "farm",
        "decision_status": "accepted", "aliases": ["Wet field", "North"], "ref": "farm-1", "identity_decision": CHOICE,
        "facets": {"kind": "land", "size": "small"}, "entity_family": "thing", "registry_scope": "public",
        "relations": LINKS,
    }],
    ("connect_memory", "accept-relation"): [{
        "path": PAGE, "ref": "queue-1", "item_id": "suggestion-1", "expected_hash": HASH, "expected_fingerprint": HASH,
        "why": WHY, "requested_relation": "supports", "vocabulary_ref": "decision-1", "vocabulary_fingerprint": HASH,
    }],
    ("edit_memory", "replace_body"): _edit("replace_body", new_body=BODY, tags=["meadow", "gate"]),
    ("edit_memory", "replace_tags"): _edit("replace_tags", tags=["meadow", "gate"]),
    ("edit_memory", "replace_string"): _edit(
        "replace_string", old_string="The gate is shut.", new_string=BODY, replace_all=True, tags=["meadow", "gate"]),
    ("edit_memory", "batch_replace"): _edit("batch_replace", edits=[
        {"old_string": "wett", "new_string": "damp", "replace_all": False},
        {"old_string": "dry", "new_string": "sandy", "replace_all": True}]),
    ("edit_memory", "edit_section"): _edit(
        "edit_section", heading="## May", new_string=BODY, section_position="prepend", create_missing=True,
        tags=["meadow", "gate"]),
    ("edit_memory", "patch_frontmatter"): _edit("patch_frontmatter", field="status", value="active", allow_curated=True),
    ("edit_memory", "fill_row"): _edit("fill_row", row_key="May", take=BODY, overwrite=True),
    ("edit_memory", "revert"): _edit("revert", revision="7"),
    ("episode_memory", "record"): [{
        "episode": "ep-1", "subject": "The meadow", "summary": Text("The gate stays shut."),
        "worked_on": ["the gate", "the drain"], "decided": ["shut it", "drain it"], "open": ["who mows", "when"],
        "said": ["it floods", "it is wet"], "about": ["evermatter://memory/1", "evermatter://memory/2"],
        "client": "shed", "sensitivity": CLASSES,
    }],
    ("observe_memory", "add"): _CLAIMS,
    ("observe_memory", "insert"): _CLAIMS,
    ("observe_memory", "update"): _CLAIMS,
    ("observe_memory", "supersede"): _CLAIMS,
    ("observe_memory", "assess"): _CLAIMS,
    ("observe_memory", "remove"): _either(
        {**_PARENT, "relation_disposition": "reviewed_none", "relation_review_reason": Text("No page fits it."),
         "transition_token": "token-1", "validate_only": False},
        *_UNITS[:2]),
    ("observe_memory", "embed"): _MOVED,
    ("observe_memory", "move"): _MOVED,
    ("plan_memory", "create"): [_STARTED],
    ("plan_memory", "add"): [{**_SNAPSHOT, "plan_id": ITEM, "item": FIELDS, "body": BODY}],
    ("plan_memory", "update"): _either(
        {**_SNAPSHOT, **_ITEM, "changes": FIELDS, "body": BODY}, {"plan_id": ITEM}, {"item_id": f"{ITEM}.1"}),
    ("plan_memory", "triage"): _either(
        {**_SNAPSHOT, **_ITEM, "transition": {"to": "active", "status": "active"}}, {"plan_id": ITEM},
        {"item_id": f"{ITEM}.1"}),
    ("plan_memory", "revise"): [_REVISED],
    ("plan_memory", "rebaseline"): [_REBASED],
    ("preserve_artifacts", "0"): [{
        "scope": "farm", "category": "maps", "files": FILES, "adoption": _FOUND["adoption"], "transcriptions": WORDS,
        "raw_protection": True, "archive": "members", "description": Text("Two maps of the meadow."),
        "sensitivity": CLASSES, "title": "Maps", "domain": "farm", "response_detail": "full",
    }],
    ("preserve_evidence", "0"): [{
        "scope": "farm", "category": "maps", "filename": "map.txt", "content": BODY,
        "description": Text("A map of the meadow."), "raw_protection": True, "sensitivity": CLASSES, "title": "Map",
        "domain": "farm", "response_detail": "full",
    }],
    ("record_memory", "create"): [{**_STARTED, "automatic": True}],
    ("record_memory", "append"): [{
        **_SNAPSHOT, **_BESIDE, "item_key": ITEM, "item": FIELDS, "body": BODY,
        "delivery": {"channel": "post", "sent_at": "2026-03-01"},
        "new_collection": {"natural_key": ["title", "count"], "purpose": "work"},
    }],
    ("record_memory", "update"): _either(
        {**_SNAPSHOT, **_ITEM, **_BESIDE, "changes": FIELDS, "delete_fields": ["owner", "price"],
         "refresh_presentation": True, "corrects": "t-1"},
        {"item_key": ITEM}, {"item_id": f"{ITEM}.1"}),
    ("record_memory", "retract"): _either({**_SNAPSHOT, **_ITEM}, {"item_key": ITEM}, {"item_id": f"{ITEM}.1"}),
    ("record_memory", "bulk_upsert"): [{
        **_SNAPSHOT, "rows": [{"item": FIELDS}, {"item": {"title": "Shut the gate", "count": 1}}], "source": "Map",
        "on_reject": "abort", "effective_at": "2026-03-01",
    }],
    ("record_memory", "revise"): [_REVISED],
    ("record_memory", "rebaseline"): [_REBASED],
    ("remember", "0"): [{
        **_NOTE, "suggestions": True, "summary": Text("A wet field by the river."), "topics": ["farm", "land"],
        "sensitivity": CLASSES,
    }],
    ("replace_memory", "0"): [
        {**_NOTE, "topics": ["farm", "land"], "old_path": PAGE, "reason": WHY},
        {"old_path": PAGE, "by": "Knowledge Base/Notes/Dry meadow.md", "reason": WHY},
    ],
}


# --------------------------------------------------------------------------- the operations of the registry


def _operations() -> Iterator[tuple[str, str, frozenset[str]]]:
    """Every covered command with each of its saves and the arguments that the save takes."""
    for name in sorted(operation_entries.covered_commands()):
        entries = operation_entries.register_operations(name)
        taken = frozenset(param.name for param in _command(name).params)
        if entries is not None:
            yield from ((name, each.action, each.fields) for each in entries.entries if each.custody is not None)
        elif "operation" in taken:
            for kind, model in OPERATION_MODELS.items():
                yield name, kind, (taken - {"operation"}) | {f"operation.{each}" for each in model.model_fields}
        else:
            yield from ((name, str(at), taken) for at in range(len(operation_entries.SINGLETON_CUSTODY[name])))


OPERATIONS = list(_operations())


def _selector(command: str) -> str | None:
    """The argument that picks the operation; None for a command with one kind of save."""
    entries = operation_entries.register_operations(command)
    return None if entries is None else entries.selector


def _calls(command: str, operation: str) -> list[dict[str, Any]]:
    selector = _selector(command)
    selected = {} if selector is None else {selector: operation}
    return [{**copy.deepcopy(call), **selected} for call in EXAMPLES[command, operation]]


def _arguments(call: Mapping[str, Any]) -> list[str]:
    """The names of the call's arguments; a nested page edit gives one for each of its values."""
    nested = call.get("operation")
    inner = [f"operation.{name}" for name in nested] if isinstance(nested, Mapping) else []
    return [*(name for name in call if not inner or name != "operation"), *inner]


def test_every_save_that_can_be_kept_has_an_example_with_every_argument_it_takes() -> None:
    """A new command, operation or argument has to say here what a refused call of it would have saved."""
    assert {(name, operation) for name, operation, _taken in OPERATIONS} == set(EXAMPLES)
    given: dict[tuple[str, str], set[str]] = {}
    for name, operation, _taken in OPERATIONS:
        # The custody rows of one command share its arguments, so their examples cover them together.
        key = (name, "" if operation.isdigit() else operation)
        given.setdefault(key, set()).update(each for call in _calls(name, operation) for each in _arguments(call))
    missing = {
        key: sorted(taken - given[key] - SELECTORS - NO_SAVE) for name, operation, taken in OPERATIONS
        if taken - given[key := (name, "" if operation.isdigit() else operation)] - SELECTORS - NO_SAVE}
    assert not missing
    unknown = {(name, operation): sorted(left) for name, operation, taken in OPERATIONS
               if (left := {each for call in _calls(name, operation) for each in _arguments(call)} - taken - SELECTORS)}
    assert not unknown


def test_only_an_argument_that_no_command_stores_may_differ_without_a_refusal() -> None:
    """Defect: the reason of a statement is stored, and a later save with another reason hid the first one."""
    assert set(NOT_STORED) == write_intake_carried._ACCOUNT  # noqa: SLF001 - the set under test
    assert PLACES == write_intake_carried.PLACES


# --------------------------------------------------------------------------- one argument that differs


class Case(NamedTuple):
    argument: str
    change: str
    call: dict[str, Any]
    #: The names that a refusal of this argument gives.
    refused: frozenset[str]


def _another(value: Any) -> Any:
    """`value` with one thing in it changed."""
    if isinstance(value, Text):
        return Text(f"{value.rpartition(' ')[0]} otherwise.")
    if isinstance(value, str):
        return f"x{value}"
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, list):
        return [*value[:-1], _another(value[-1])]
    assert isinstance(value, dict), value
    *_rest, last = value
    return {**value, last: _another(value[last])}


def _two_others(value: Any) -> Any:
    """A list or an object with two entries changed."""
    if isinstance(value, list):
        return [*value[:-2], *map(_another, value[-2:])]
    return {name: _another(each) if name in list(value)[-2:] else each for name, each in value.items()}


def _cut(value: Any) -> Any:
    """`value` without its last line, word or entry."""
    if isinstance(value, Text):
        return Text(value.rpartition("\n\n" if "\n" in value else " ")[0])
    if isinstance(value, list):
        return value[:-1]
    *kept, _last = value
    return {name: value[name] for name in kept}


def _marked(text: str) -> str:
    """The same text as a refusal asks for it, with each line a labelled statement."""
    return "\n".join(f"- [finding] {line}" if line else "" for line in text.splitlines())


def _with(call: Mapping[str, Any], argument: str, value: Any = None, *, without: bool = False) -> dict[str, Any]:
    head, _dot, rest = argument.partition(".")
    if rest:
        return {**call, head: _with(call[head], rest, value, without=without)}
    left = {name: each for name, each in call.items() if name != argument}
    return left if without else {**call, argument: value}


def _value(call: Mapping[str, Any], argument: str) -> Any:
    head, _dot, rest = argument.partition(".")
    return _value(call[head], rest) if rest else call[head]


def _cases(call: Mapping[str, Any]) -> Iterator[Case]:
    for argument in _arguments(call):
        name = argument.rpartition(".")[2]
        if argument in SELECTORS or name in NO_SAVE:
            continue
        value = _value(call, argument)
        refused = {name}
        if isinstance(value, dict):
            # A refusal of a row's value names its field.
            refused.add(list(value)[-1])
        if argument == "operation.value":
            refused.add(call["operation"]["field"])
        changes = {"changed": _another(value)}
        if isinstance(value, Text | list | dict):
            changes["cut"] = _cut(value)
        if isinstance(value, Text):
            changes["marked"] = Text(_marked(value))
        elif isinstance(value, list | dict):
            changes["two changed"] = _two_others(value)
        for change, another in changes.items():
            yield Case(argument, change, _with(call, argument, another), frozenset(refused))
        yield Case(argument, "left out", _with(call, argument, without=True), frozenset(refused))


def _changes_text(value: Any) -> bool:
    """Whether the value needs text comparison in these examples."""
    if isinstance(value, list):
        return isinstance(value[-1], dict) or _changes_text(value[-1])
    if isinstance(value, dict):
        return _changes_text(list(value.values())[-1])
    if not isinstance(value, str):
        return False
    if isinstance(value, Text):
        return True
    if value.isascii() and (value.isalpha() or value.isdecimal()):
        return False
    try:
        return date.fromisoformat(value).isoformat() != value
    except ValueError:
        return True


def _closes(
    custody: operation_entries.Custody, case: Case, call: Mapping[str, Any], *, refused: bool, names_a_type: bool = True,
) -> bool:
    """What the rule says about the kept save when `case` lands. `names_a_type`: a call without a note type lands
    with the command's default one as its value."""
    name = case.argument.rpartition(".")[2]
    path, value = tuple(case.argument.split(".")), _value(call, case.argument)
    if name in NOT_STORED:
        return True
    if path in custody.target:
        # The id of a relation suggestion stands for its reference, which the committed save names.
        return False
    if path[0] == "operation" and case.change == "left out":
        if OPERATION_MODELS[call["operation"]["kind"]].model_fields[name].is_required():
            return False  # The edit cannot land without a required argument, even a version check.
    if path in {*(guard.path for guard in custody.guard), *custody.pins}:
        return True  # a version that the call checked is no value that it saves
    if custody.binding == "relation_review" and name == "item_id":
        return True  # another name of the same suggestion, which the committed save names by its reference
    if not refused or name in PLACES or name in (custody.deletes, "edits", "field") or isinstance(value, bool):
        return False
    if _changes_text(value):
        return case.change == "marked"
    # A save that leaves out the note type gives the default one, which is another word. A command that fills
    # the default in later names none, so the row stays.
    return case.change == "changed" or names_a_type and (case.change, name) == ("left out", "note_type")


class _Kept:
    """One refused call in the intake store, and the calls that land after it."""

    def __init__(self, vault: Path, command: str, call: Mapping[str, Any]) -> None:
        self.vault, self.command, self.call = vault, _command(command), call
        self.custody = commands.save_custody(self.command, call)
        assert self.custody is not None, call
        attempt = _owner_attempt(command, **copy.deepcopy(dict(call)))
        found = self._result(call)
        attempt = replace(
            attempt, form="leaf",
            target=write_intake_target.key(vault, self.custody, call, found, for_resend=True),
            resolved_target=(call["path"], "") if self.custody.names_a_page else None)
        assert attempt.target is not None
        self.id = write_intake_kept.keep(vault, attempt).intake_id
        with self._write() as conn:
            # The row's own call closes it by its digest. Without one, only the rule can close it.
            conn.execute("UPDATE intake SET argument_digest = 'none', resend_digest = NULL WHERE id = ?", (self.id,))
            self.arguments = conn.execute("SELECT arguments FROM intake WHERE id = ?", (self.id,)).fetchone()[0]

    def _write(self):
        return write_intake._write(self.vault, deadline=time.monotonic() + 60)  # noqa: SLF001 - the store's own writer

    def _result(self, call: Mapping[str, Any]) -> dict[str, Any]:
        """What the committed save reports: its page, and the reference of an accepted suggestion."""
        return {name: call[name] for name in ("path", "ref") if name in call and self.custody.profile is None}

    def is_closed_by(self, call: Mapping[str, Any], refused: frozenset[str] = frozenset()) -> bool:
        with self._write() as conn:
            conn.execute(
                "UPDATE intake SET state = ?, superseded_at = NULL, arguments = ?, refused_arguments = ?, "
                "outcome = NULL WHERE id = ?",
                (write_intake_kept.KEPT, self.arguments, json.dumps(sorted(refused)), self.id))
        with request_scope(local_owner_principal(surface="mcp")):
            # The part of `settle_resend` that raises, so that a fault here is no row that stays.
            write_intake_kept._settle_resend(  # noqa: SLF001
                self.vault, self.command, copy.deepcopy(dict(call)), self._result(call))
        with sqlite3.connect(write_intake.store_path(self.vault)) as conn:
            return conn.execute("SELECT superseded_at IS NOT NULL FROM intake WHERE id = ?", (self.id,)).fetchone()[0] == 1


@pytest.fixture
def patient(monkeypatch) -> None:
    """A busy machine is no reason for a row to stay."""
    for bound in ("WRITE_BOUND_SECONDS", "REFUSED_BOUND_SECONDS"):
        monkeypatch.setattr(write_intake_kept, bound, 60.0)


@pytest.mark.usefixtures("patient")
@pytest.mark.parametrize(("field", "before", "after", "closes"), [
    ("remark", "Keep both keys", "Keep", False),
    ("remark", "Keep both keys", "-", False),
    ("remark", "Keep both keys", "Keep keys both", False),
    ("title", "Keep both keys", "Keep", False),
    ("remark", "鍵を二つとも残す", "鍵", False),
    ("remark", "shutt", "-", False),
    ("count", -2, "-", False),
    ("count", -2, 2, True),
    ("date", "2026-02-30", "2026-02-28", False),
    ("date", "2026-02-27", "2026-02-28", True),
    ("remark", "shutt", "shut", True),
    ("remark", "Keep both keys", "Keep [[both keys]]", True),
])
def test_a_refused_field_keeps_its_words(vault: Path, field: str, before: Any, after: Any, closes: bool) -> None:
    call = {**_calls("record_memory", "update")[0], "changes": {field: before}}
    kept = _Kept(vault, "record_memory", call)
    assert kept.is_closed_by({**call, "changes": {field: after}}, frozenset({field})) is closes


@pytest.mark.usefixtures("patient")
def test_a_refused_page_can_gain_a_link(vault: Path) -> None:
    call = _calls("remember", "0")[0]
    kept = _Kept(vault, "remember", call)
    assert kept.is_closed_by({**call, "content": BODY.replace("gate", "[[gate]]")}, frozenset({"content"}))


def test_an_open_save_prompts_a_comparison_before_a_second_copy(vault: Path, monkeypatch) -> None:
    monkeypatch.setattr(write_intake_kept, "GRACE_SECONDS", 0)
    write_intake_kept.keep(vault, _owner_attempt())
    with request_scope(local_owner_principal(surface="mcp")):
        block = write_intake.with_unsettled_writes(vault, {})["unsettled_writes"]
    assert block["kept"] == 1
    assert "A later save to the same place may already include" in block["summary"]
    assert "Compare the two before you send" in block["summary"]


@pytest.mark.usefixtures("patient")
@pytest.mark.parametrize(("command", "operation"), [each[:2] for each in OPERATIONS], ids=lambda value: str(value))
def test_a_kept_save_is_closed_only_by_a_save_that_holds_each_of_its_values(
    vault: Path, command: str, operation: str,
) -> None:
    """The invariant, for one operation: each argument with another value, without it and cut, refused or not."""
    wrong, table = [], []
    for call in _calls(command, operation):
        kept = _Kept(vault, command, call)
        assert kept.is_closed_by(call), "the same call"
        type_argument = inspect.signature(kept.command.leaf).parameters.get("note_type")
        names_a_type = type_argument is not None and isinstance(type_argument.default, str)
        for case in _cases(call):
            said = []
            for refused in (False, True):
                closed = kept.is_closed_by(case.call, case.refused if refused else frozenset())
                said.append("closes" if closed else "stays")
                if closed != _closes(kept.custody, case, call, refused=refused, names_a_type=names_a_type):
                    wrong.append((case.argument, case.change, "refused" if refused else "not refused", said[-1]))
            table.append(f"{case.argument:34}{case.change:13}{said[0]:13}{said[1]}")
    print(f"{command} {operation}\n{'argument':34}{'later save':13}{'not refused':13}refused", *table, sep="\n")
    assert not wrong


@pytest.mark.usefixtures("patient")
@pytest.mark.parametrize("command", sorted({name for name, _operation, _taken in OPERATIONS if _selector(name)}))
def test_another_operation_on_the_same_target_never_closes_a_kept_save(
    vault: Path, command: str,
) -> None:
    """The kept call lands under every other operation of its command. Another kind of save is another save."""
    takes = {name: {*taken, _selector(command)} for each, name, taken in OPERATIONS if each == command}
    wrong = []
    for name in takes:
        call = _calls(command, name)[0]
        kept = _Kept(vault, command, call)
        for other in takes:
            landed = {each: value for each, value in {**call, _selector(command): other}.items() if each in takes[other]}
            if kept.is_closed_by(landed) != (other == name):
                wrong.append((name, other))
    assert not wrong
