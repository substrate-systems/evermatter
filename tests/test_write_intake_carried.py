"""A refused save leaves the save notice only when a later save holds everything that it would have saved.

OpenSpec keep-every-write-attempt, decision 15. One rule decides for every tool: the later save sets each argument that
the refused one sets to the same value, and an argument that the refusal was about to a value. The cases go through the
typed tools, because each tool spells its arguments, its refusals and its target in its own way.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import replace
from pathlib import Path

import pytest
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_collection_store_writer import CID
from test_records_receipt_names_the_row import served as served  # noqa: F401 - the fixture, by name
from test_write_intake_files import _open
from test_write_intake_supersede import _LATHE, _TOOLS, _answer, _page
from test_write_no_loss import _command, _mcp, _owner_attempt

from evermatter import (
    commands,
    write_intake,
    write_intake_carried,
    write_intake_kept,
    write_intake_refused,
)

#: An option that no tool has, so the call is refused for nothing that it would have saved.
_UNKNOWN = {"options": {"colour": "green"}}
_ALONE = {"unlinked_reason": "a page of its own"}


class _Client:
    """A client whose save is refused, and that then sends another one."""

    def __init__(self, vault: Path, monkeypatch) -> None:
        self.vault, self.mcp = vault, _mcp(monkeypatch)

    def land(self, tool: str, call: dict) -> dict:
        saved = _answer(self.mcp, tool, call)
        assert "error" not in saved, saved
        return saved

    def lists(self, code: str, tool: str, refused: dict, landed: dict) -> bool:
        """Whether the save that `code` refused is still listed after `landed` was saved."""
        error = _answer(self.mcp, tool, refused)["error"]
        assert (error["code"], "kept" in error) == (code, True), error
        assert _open(self.vault, error["kept"]["ref"])
        self.land(tool, landed)
        return _open(self.vault, error["kept"]["ref"])


@pytest.fixture
def client(vault: Path, monkeypatch) -> _Client:
    return _Client(vault, monkeypatch)


def test_a_refused_create_is_replaced_by_its_own_text_and_not_by_its_title(client: _Client) -> None:
    """Defect: any page under the title of a refused note or Source closed it, although its text stood nowhere."""
    def note(title: str, fact: str) -> dict:
        return {"title": title, "content": f"# {title}\n\n## Observations\n\n- [fact] {fact}\n", **_ALONE}

    def source(title: str, text: str) -> dict:
        return {"title": title, "content": text, "why": "keep it", "source_kind": "receipt"}

    roof, gate = note("Roof", "The roof leaks."), note("Gate", "The gate is oak.")
    assert client.lists("INVALID_ARGUMENT", "create_note", {**roof, "kind": "no such kind"}, note("Roof", "It is slate."))
    assert not client.lists("INVALID_ARGUMENT", "create_note", {**gate, "kind": "no such kind"}, gate)
    ferry, kiosk = source("Ferry", "Paid 12 at the pier."), source("Kiosk", "Paid 40 at the kiosk.")
    assert client.lists("INVALID_ARGUMENT", "save_source", {**ferry, **_UNKNOWN}, source("Ferry", "Paid 9 on board."))
    assert not client.lists("INVALID_ARGUMENT", "save_source", {**kiosk, **_UNKNOWN}, kiosk)


def test_a_text_that_was_refused_is_replaced_by_its_repair_and_not_by_another_text(client: _Client) -> None:
    """A note refused for its text lands with a changed text, so the two must be recognisably the same one."""
    def note(title: str, *lines: str) -> dict:
        return {"title": title, "content": "\n\n".join((f"# {title}", *lines)), **_ALONE}

    facts = "## Observations\n\n- [fact] The house is old."
    kitchen, cellar = ("The tap drips.", "The window sticks."), ("The wall is damp.", "The lamp is broken.")
    code = "MISSING_SEMANTIC_UNIT"
    assert not client.lists(code, "create_note", note("Kitchen", *kitchen), note("Kitchen", *kitchen, facts))
    assert client.lists(code, "create_note", note("Cellar", *cellar), note("Cellar", facts))


def test_a_refused_list_may_change_its_entries_and_not_lose_one(client: _Client) -> None:
    """Defect: a list that was refused for one entry closed when that entry was left out."""
    _page(client.mcp)
    for title, text in (("Receipt", "Paid 40 at the kiosk."), ("Ticket", "One seat on the noon ferry.")):
        client.land("save_source", {"title": title, "content": text, "why": "keep it", "source_kind": "receipt"})
    lent, oak = ({"note": "Ladder", "text": text, "category": "fact", **_ALONE}
                 for text in ("The ladder is lent.", "The ladder is oak."))
    code, tags = "INVALID_SEMANTIC_TAG", ["tool", "lent to Tamlin"]
    assert client.lists(code, "add_observation", {**lent, "tags": tags}, {**lent, "tags": ["tool"]})
    assert not client.lists(code, "add_observation", {**oak, "tags": tags}, {**oak, "tags": ["tool", "lent-to-tamlin"]})

    def cites(*titles: str) -> dict:
        return {"note": "Ladder", "action": "set_fields", "fields": {"sources": list(titles)}, "why": "it cites it"}

    code = "UNRESOLVED_SOURCE_CITATION"
    assert client.lists(code, "edit_note", cites("No such page", "Receipt"), cites("Receipt"))
    assert not client.lists(code, "edit_note", cites("No such page"), cites("Ticket"))


@pytest.mark.usefixtures("served")
def test_a_row_keeps_the_date_that_its_refused_edit_stated(service, monkeypatch) -> None:  # noqa: F811
    """Defect: another date of effect closed a refused edit of a row, so the date that the person stated was gone."""
    client = _Client(service.root, monkeypatch)
    row = {"collection": CID, "why": "it was counted"}
    client.land("add_record", {**row, "item": {"title": "Quarterly", "count": 3}})

    def counted(count: int, day: str, **more) -> dict:
        [now] = client.land("query_records", {
            "collection": CID, "filters": [{"column": "title", "op": "eq", "value": "Quarterly"}]})["rows"]
        return {**row, "record": now["id"], "changes": {"count": count}, "effective_at": day, **more}

    first, second = "2026-03-02", "2026-03-05"
    assert client.lists("INVALID_ARGUMENT", "edit_record", counted(4, first, **_UNKNOWN), counted(4, second))
    assert not client.lists("INVALID_ARGUMENT", "edit_record", counted(5, first, **_UNKNOWN), counted(5, first))
    assert not client.lists("EFFECTIVE_AT_INVALID", "edit_record", counted(6, "in March"), counted(6, second))
    service.stop(deadline=time.monotonic() + 60)  # the default time to publish the rows is short on a busy machine


@pytest.mark.parametrize("beside", [
    {"effective_at": "2026-03-02"}, {"corrects": "t-1"}, {"references": {"seller": "People"}},
], ids=lambda beside: next(iter(beside)))
def test_what_a_row_edit_says_beside_its_fields_is_equal_unless_it_was_refused(beside: dict) -> None:
    """Defect: a landed edit with any value beside the fields counted as the correction of the refused one."""
    call = {"action": "update", "changes": {"seller": "Oda"}}
    custody = commands.save_custody(_command("record_memory"), call)
    kept, [name] = {**call, **beside}, beside
    another = {**call, name: {"seller": "Shops"} if name == "references" else "another"}

    def carried(landed: dict, *refused: str) -> bool:
        return write_intake_carried.carries(custody, landed, custody, kept, frozenset(refused))

    assert carried({**kept, "why": "it changed again"}) and not carried(call) and not carried(another)
    assert carried(another, "references.seller" if name == "references" else name)
    assert not carried(call, name)


def test_a_statement_that_says_its_refused_date_in_its_text_replaces_the_refused_one(client: _Client) -> None:
    """Defect: the refusal of a month advised to put it in the text, and the save that did so left the row listed."""
    _page(client.mcp)
    code = "INVALID_SEMANTIC_AS_OF"
    said = {"note": "Ladder", "category": "event", **_ALONE}
    bought = {**said, "text": "The ladder was bought.", "as_of": "March 2026"}
    assert client.lists(code, "add_observation", bought, {**said, "text": "The ladder was bought."})
    assert not client.lists(code, "add_observation", bought, {**said, "text": "The ladder was bought in March 2026."})
    lent = {**said, "text": "The ladder was lent.", "as_of": "May 2026"}
    assert client.lists(code, "add_observation", lent, {**said, "text": "The gate was painted in May 2026."})


@pytest.mark.parametrize("action", ["edit", "remove", "supersede", "assess"])
def test_an_edit_of_a_statement_is_found_under_another_name_of_its_page(client: _Client, action: str) -> None:
    """Defect: an edit of a statement that was refused under an outdated page id stayed listed after the same edit
    landed under the page's title."""
    created = _page(client.mcp)
    added = client.land("add_observation", {
        "note": "Ladder", "text": "The ladder is oak.", "category": "fact", **_ALONE})
    edit = {"action": f"{action}_observation", "why": "it was painted"}
    edit |= {"observation": added["unit_id"]} if action in ("edit", "remove") else {"span": "The ladder is oak."}
    edit |= {"edit": {"text": "The ladder is blue."}, "supersede": {"text": "The ladder is blue."},
             "assess": {"verdict": "confirmed", "kind": "claim"}}.get(action, {})
    outdated = created["id"].partition(".")[0] + ".zzzz"

    assert not client.lists("STALE_EDIT", "edit_note", {**edit, "note": outdated}, {**edit, "note": "Ladder"})


def test_a_recap_without_an_episode_is_found_by_its_subject(client: _Client) -> None:
    """Defect: a refused recap that named no episode had no target, so its corrected retry left it listed for good."""
    recap = {"summary": "We fixed the gate.", "subject": "The gate", "decided": ["Oil it in spring."]}
    code, refused = "SENSITIVITY_CLASS_UNKNOWN", {**recap, "sensitivity": ["no such class"]}
    assert client.lists(code, "save_episode", refused, {
        **recap, "sensitivity": ["health"], "decided": ["Paint it in autumn."]})
    assert not client.lists(code, "save_episode", refused, {**recap, "sensitivity": ["health"]})


def test_a_label_beside_the_refused_one_stays_equal(client: _Client) -> None:
    """Defect: a refused kind let the category differ, so a decision was closed by an option with the same words."""
    _page(client.mcp)
    rungs = {"note": "Ladder", "text": "Use oak for the rungs.", **_ALONE}
    refused = {**rungs, "category": "decision", "kind": "no such kind"}
    code = "UNSUPPORTED_SEMANTIC_KIND"
    assert client.lists(code, "add_observation", refused, {**rungs, "category": "option"})
    assert not client.lists(code, "add_observation", refused, {**rungs, "category": "decision"})


@pytest.mark.parametrize(("field", "listed"), [
    ("price_gbp", False), ("price_limit_gbp", True), ("price_gbp_limit", True), ("price_in_gbp", True),
])
def test_a_measured_value_lands_in_a_field_that_adds_only_its_unit(client: _Client, field: str, listed: bool) -> None:
    """Defect: a limit in the refused unit closed a refused price, because its field's name held the unit too."""
    add = {**_TOOLS, "new_collection": {"natural_key": ["tool", "bought"]}}
    assert client.lists("UNIT_UNKNOWN", "add_record", {**add, "item": {**_LATHE, "price": {"value": 900, "unit": "GBP"}}},
                        {**add, "item": {**_LATHE, field: 900}}) is listed


@pytest.mark.parametrize(("code", "refused", "landed", "listed"), [
    ("SCHEMA_UNKNOWN_FIELD", {"due": "2026-04-01"}, {"window_end": "2026-04-01"}, True),
    ("INVALID_PLAN", {"window_end": "April"}, {"window_end": "2026-04-01"}, False),
    ("INVALID_PLAN", {"window_end": "April", "priority": "high"}, {"window_end": "2026-04-01", "priority": "low"}, True),
], ids=["other-field", "corrected-date", "another-value-beside"])
def test_a_refused_plan_item_is_replaced_by_the_same_item_with_its_refused_field_corrected(
    client: _Client, code: str, refused: dict, landed: dict, listed: bool,
) -> None:
    """The refusal names its field. A date under another field's name is another value for the rule, so it stays."""
    from lifecycle_fixtures import PLANNING_PATH, seed_vault

    seed_vault(client.vault)
    item = {"title": "Oil the gate"}
    add = {"collection": PLANNING_PATH, "why": "it squeaks"}
    assert client.lists(code, "add_plan_item", {**add, "item": {**item, **refused}},
                        {**add, "item": {**item, **landed}}) is listed


def test_a_refusal_names_the_arguments_under_the_names_of_the_command() -> None:
    """The names come from the error and its cause, never from its message."""
    from evermatter.cli_ops import OpError
    from evermatter.observe_memory import ObserveMemoryError
    from evermatter.structured_collections import CollectionError

    cause = CollectionError("INVALID_PLAN", "a value is refused", {"issues": [{"field": "window_end"}]})
    error = OpError("INVALID_PLAN", "a value is refused; see `priority`")
    assert write_intake_refused.arguments(error) == frozenset()
    error.__cause__ = cause
    assert write_intake_refused.arguments(error) == {"window_end"}
    assert write_intake_refused.arguments(ObserveMemoryError("INVALID_SEMANTIC_TAG", "a tag is refused")) == {"tags"}


def test_a_busy_refusal_of_the_same_call_keeps_what_the_first_refusal_was_about(vault: Path) -> None:
    """A busy vault can refuse a resend for nothing that it holds; its corrected retry must still close the row."""
    first = replace(_owner_attempt(title="Ladder"), refused=frozenset({"tags"}))
    kept = write_intake_kept.keep(vault, first)
    again = write_intake_kept.keep(vault, replace(first, error_code="MUTATION_BUSY", refused=frozenset()))

    assert (again.intake_id, again.attempts) == (kept.intake_id, 2)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT refused_arguments FROM intake").fetchall() == [('["tags"]',)]
