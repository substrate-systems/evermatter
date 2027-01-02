"""A later save to the same target supersedes a kept row; it does not apply it.

OpenSpec keep-every-write-attempt, decision 15 (task 7.1).
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from lifecycle_fixtures import PLANNING_PATH, seed_vault
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item
from test_collection_store_writer import create, manifest_path
from test_collection_store_writer import store as store  # noqa: F401 - the fixture, by name
from test_records_bulk_upsert import EVIDENCE, _evidence
from test_records_retraction import log_manifest
from test_write_intake import (
    _hold_and_queue,
    _pages_titled,
    _remember_kwargs,
    _send,
    _send_after_deadline,
    _wait_for_drainer_recount,
    _wait_for_state,
)
from test_write_intake import (
    _short_intake_wait as _short_intake_wait,  # noqa: F401 - the autouse fixture
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_intake_notice import _notice_for, _wait_for_recorded_call
from test_write_intake_redeem import _kept_record, _prepare_record_intake
from test_write_intake_settle import _unknown_remember
from test_write_no_loss import _command, _mcp, _mcp_call

from evermatter import (
    commands,
    page_names,
    write_intake,
    write_intake_access,
    write_intake_bound_target,
    write_intake_settle,
    write_intake_target,
    writer_lease,
)
from evermatter import structured_collections as collections
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError, public_refusal
from evermatter.collection_store.preview import preview_store
from evermatter.commands import op_remember
from evermatter.governance.principal import local_owner_principal, request_scope


@pytest.fixture(autouse=True)
def patient(monkeypatch) -> None:
    """A busy machine is no reason for a row to stay: the store's short bounds are not what these cases are about."""
    for bound in ("WRITE_BOUND_SECONDS", "REFUSED_BOUND_SECONDS"):
        monkeypatch.setattr(kept, bound, 60.0)
    monkeypatch.setattr(page_names, "_TITLES_BUILD_WAIT_SECONDS", 60.0)


def _kept_rows(vault: Path) -> list[tuple]:
    """Every kept row: its state, whether a later save superseded it, and whether it holds input."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return conn.execute(
            "SELECT state, superseded_at IS NOT NULL, arguments IS NOT NULL FROM intake "
            "WHERE kept_custody = 1 ORDER BY seq"
        ).fetchall()


@pytest.mark.parametrize("row", [{}, {"word_count": 43}, {"slug": "another-note"}],
                         ids=["without-the-refused-option", "other-count", "another-row"])
def test_a_later_record_without_a_refused_option_leaves_the_kept_one_listed(vault: Path, monkeypatch, row: dict) -> None:
    """The kept add said more than the row that landed: an option that its tool does not take."""
    mcp, _ref = _kept_record(vault, monkeypatch)

    saved = _mcp_call(mcp, "add_record", {
        "collection": LEDGER_COLLECTION_PATH, "why": "record a published entry",
        "item": ledger_item(**row),
    })

    assert saved["outcome"] == "committed"
    assert _kept_rows(vault) == [("kept", 0, 1)]


_PAGE = """# Ladder

The ladder is red.
The ladder is old.
The ferry leaves on Monday.
The market opens on Sunday.

## Risks

Storm on the way.

## Questions

Who drives?
"""
#: Stands for an id of the page that names no version of it.
_OUTDATED = "outdated id"
#: A reply that no tool gives, so the call is refused for nothing that it would have saved.
_NEUTRAL = {"detail": "no such detail"}
#: An edit that the page takes.
_LENT = {"action": "replace_text", "old_text": "Who drives?", "new_text": "Tamlin drives."}
_FENCED = {"old_text": "Storm on the way.", "new_text": "The fence is down."}


def _text(old: str, new: str, **more) -> dict:
    return {"action": "replace_text", "old_text": old, "new_text": new, **more}


def _section(heading: str, text: str) -> dict:
    return {"action": "replace_section", "heading": heading, "new_text": text, "position": "replace"}


def _edits(*edits: dict) -> dict:
    return {"action": "replace_text", "edits": list(edits)}


def _pair(edit: dict) -> dict:
    return {name: edit[name] for name in ("old_text", "new_text")}


def _answer(mcp, tool: str, call: dict) -> dict:
    """The reply to a call, sent again while the new vault still warms up, as that refusal tells a client to do."""
    while (reply := _mcp_call(mcp, tool, call)).get("error", {}).get("code") == "RETRIEVAL_INDEX_WARMING":
        time.sleep(0.2)
    return reply


def _refused(mcp, tool: str, call: dict) -> str:
    """The ref under which a refused call's input is kept."""
    return _answer(mcp, tool, call)["error"]["kept"]["ref"]


def _open_kept(vault: Path) -> int:
    return sum(state == "kept" and not superseded for state, superseded, _input in _kept_rows(vault))


def _page(mcp) -> dict:
    created = _mcp_call(mcp, "create_note", {"title": "Ladder", "content": _PAGE, "unlinked_reason": "a page of its own"})
    assert "error" not in created, created
    return created


@pytest.mark.parametrize(("refused", "landed", "still_open"), [
    # The same change, once what refused it is gone.
    ({**_LENT, "note": _OUTDATED}, _LENT, 0),
    # Another kind of edit, or another place, is another edit, so the redeem closes the row.
    ({**_LENT, "note": _OUTDATED}, _edits(_FENCED, _pair(_LENT)), 1),
    (_text("The market opns on Sunday.", "The market is shut."),
     _text("The market opens on Sunday.", "The market is shut."), 1),
    (_section("Rissks", "None."), _section("Risks", "None."), 1),
    # Another text, or a part of the change that never landed.
    (_text("No such line.", "Tamlin borrowed it."), _text("Who drives?", "Who steers?"), 1),
    (_text("The ladder is red.\nThe ladder is very old.", "The ladder is red."),
     _text("The ladder is red.", "The ladder is red.\nIt has nine steps."), 1),
    (_text("The market opns on Sunday.", ""), _text("The ferry leaves on Monday.", ""), 1),
    (_text("No such line.", "- one egg\n- one egg\n- one egg"), _text("Who drives?", "Who drives?\n- one egg"), 1),
    (_text("The laddder", "The tall ladder", replace_all=True), _text("The ladder is red.", "The tall ladder"), 1),
    ({**_text("The ladder", "The tall ladder", replace_all=True), "note": _OUTDATED},
     _text("The ladder is red.", "The tall ladder is red."), 1),
    ({**_section("Risks", "None."), "position": "append", "note": _OUTDATED}, _section("Risks", "None."), 1),
    # A later part of the same save took the text out again.
    ({**_LENT, "note": _OUTDATED},
     _edits(_pair(_LENT), {"old_text": "Tamlin drives.", "new_text": "Nobody drives."}), 1),
    ({"action": "set_fields", "fields": {"sources": ["No such captured page"]}},
     {"action": "set_fields", "fields": {"sources": None}}, 1),
    ({"action": "set_fields", "fields": {"sources": ["No such captured page"]}},
     {"action": "set_fields", "fields": {"sources": []}}, 1),
], ids=[
    "on-the-current-page", "among-other-edits", "corrected-old-text", "corrected-heading",
    "another-text", "removal-lost", "another-removal", "fewer-repeats",
    "one-of-all", "one-place-of-all", "another-position", "undone-by-a-later-part", "field-removed-instead", "field-emptied-instead",
])
def test_a_landed_page_edit_replaces_a_refused_one_only_when_it_makes_the_same_change(
    vault: Path, monkeypatch, refused: dict, landed: dict, still_open: int,
) -> None:
    """Defect: a refused edit of a page stayed in the save notice after the same edit landed, because an edit has
    several routes and its row kept no target. A save that holds only the same words proves nothing: the refused
    edit may remove a line or change every place, and the person was then told of no loss."""
    mcp = _mcp(monkeypatch)
    outdated = _page(mcp)["id"].partition(".")[0] + ".zzzz"
    edit = {"note": "Ladder", "why": "it changed", "unlinked_reason": "a page of its own"}
    _refused(mcp, "edit_note", {**edit, **refused} | ({"note": outdated} if "note" in refused else {}))
    assert _open_kept(vault) == 1

    saved = _mcp_call(mcp, "edit_note", {**edit, **landed})

    assert "error" not in saved, saved
    assert _open_kept(vault) == still_open


@pytest.mark.parametrize("name", ["path", "id"])
def test_a_landed_page_edit_replaces_a_refused_one_that_gave_the_page_another_name(
    vault: Path, monkeypatch, name: str,
) -> None:
    """Defect: an edit refused under the page's title stayed in the save notice after the corrected edit landed under
    the page's path or id."""
    mcp = _mcp(monkeypatch)
    _page(mcp)
    edit = {"why": "it changed", "unlinked_reason": "a page of its own"}
    _refused(mcp, "edit_note", {**edit, **_LENT, "note": "Ladder", **_NEUTRAL})

    unrelated = _mcp_call(mcp, "edit_note", {**edit, "note": "Ladder", "action": "set_tags", "tags": ["tools"]})
    assert "error" not in unrelated, unrelated
    assert _open_kept(vault) == 1
    page = {**_mcp_call(mcp, "read_page", {"page": "Ladder"}), "id": unrelated["id"]}
    saved = _mcp_call(mcp, "edit_note", {**edit, **_LENT, "note": page[name]})

    assert "error" not in saved, saved
    assert _open_kept(vault) == 0


@pytest.mark.parametrize(("refused", "landed", "still_open"), [
    ({"status": "shelved"}, {"status": "cancelled"}, 0),
    ({"status": "dropped-off"}, {"status": "cancelled"}, 1),
    ({"status": "dropped-off"}, {"changes": {"status": "cancelled", "title": "Return both ladders"}}, 1),
    ({"status": "dropped-off"}, {"changes": {"title": "Return both ladders"}}, 1),
    ({"changes": {"window_end": "not a date"}}, {"changes": {"window_end": None}}, 1),
    ({"changes": {"window_end": None, "priority": "no-such"}},
     {"changes": {"window_end": "2026-03-02", "priority": "high"}}, 1),
    ({"changes": '{"title": "Return both ladders"}'}, {"changes": {"priority": "high"}}, 1),
    ({"changes": ["title", "Return both ladders"]}, {"changes": {"priority": "high"}}, 1),
    ({"body": "Tamlin has it.", "status": "dropped-off"}, {"status": "cancelled"}, 1),
], ids=[
    "corrected-status", "status-of-two-words", "status-as-another-edit", "another-edit", "removed-instead-of-set", "set-instead-of-removed",
    "changes-as-text", "changes-as-a-list", "without-its-body",
])
def test_a_landed_plan_edit_replaces_a_refused_one_only_when_it_sets_its_fields(
    vault: Path, monkeypatch, refused: dict, landed: dict, still_open: int,
) -> None:
    """Defect: a refused status move stayed in the save notice after the corrected move landed. A move is not an edit
    of the field `status`, a field that the landed edit removes is not set, and changes that name no field prove
    nothing."""
    mcp = _mcp(monkeypatch)
    seed_vault(vault)
    added = _mcp_call(mcp, "add_plan_item", {
        "collection": PLANNING_PATH, "item": {"title": "Return the ladder", "window_end": "2026-03-01"}, "why": "keep it"})
    move = {"collection": PLANNING_PATH, "plan_item": added["id"], "why": "it is not needed"}
    _refused(mcp, "edit_plan_item", {**move, **refused})
    assert _open_kept(vault) == 1

    saved = _mcp_call(mcp, "edit_plan_item", {**move, **landed})

    assert "error" not in saved, saved
    assert _open_kept(vault) == still_open


def test_a_landed_plan_save_finds_its_refused_ones_by_its_receipt_alone(vault: Path, monkeypatch) -> None:
    """Defect: the key came from the call's own words, and a collection given by its title costs a walk of the whole
    vault, so each answer about a plan item waited for one. A record's came from its receipt."""
    mcp = _mcp(monkeypatch)
    seed_vault(vault)
    add = {"collection": PLANNING_PATH, "item": {"title": "Return the ladder"}, "why": "keep it"}
    edit = {"collection": PLANNING_PATH, "plan_item": _mcp_call(mcp, "add_plan_item", add)["id"], "why": "it is not needed"}
    _refused(mcp, "edit_plan_item", {**edit, "status": "shelved"})
    read, from_the_call = [], write_intake_target._row_key
    monkeypatch.setattr(write_intake_target, "_row_key", lambda *given: read.append(given) or from_the_call(*given))

    another = {**add, "item": {"title": "Return the rope"}}  # the same words again would get the first answer
    for tool, call in (("add_plan_item", another), ("edit_plan_item", {**edit, "status": "cancelled"})):
        saved = _mcp_call(mcp, tool, call)
        assert "error" not in saved, saved

    assert read == []
    assert _open_kept(vault) == 0


def test_a_refused_redeem_names_the_edit_that_closes_its_row(vault: Path, monkeypatch) -> None:
    """Defect: the reply said that a new edit of the row replaces the kept one, and an edit with a part of its change
    left it listed."""
    mcp = _mcp(monkeypatch)
    seed_vault(vault)
    added = _mcp_call(mcp, "add_plan_item", {
        "collection": PLANNING_PATH, "item": {"title": "Return the ladder"}, "why": "keep it"})
    move = {"collection": PLANNING_PATH, "plan_item": added["id"], "why": "both are due"}
    wanted = {"title": "Return both ladders", "priority": "high"}
    ref = _refused(mcp, "edit_plan_item", {**move, "changes": {**wanted, "priority": "urgent"}})
    other = _mcp_call(mcp, "edit_plan_item", {**move, "changes": {"title": "Return a ladder"}})

    refused = _mcp_call(mcp, "manage_memory", {
        "operation": "review.redeem_save", "arguments": {"ref": ref, "overrides": {"changes": wanted}}})["error"]
    assert refused["code"] == "KEPT_SAVE_TARGET_CHANGED"
    assert "A new edit that makes the same change for the same reason replaces it." in refused["message"]

    part = _mcp_call(mcp, "edit_plan_item", {
        **move, "plan_item": other["id"], "changes": {"title": wanted["title"]}})
    assert "error" not in part, part
    assert _open_kept(vault) == 1
    whole = _mcp_call(mcp, "edit_plan_item", {
        **move, "plan_item": part["id"], "changes": wanted})
    assert "error" not in whole, whole
    assert _open_kept(vault) == 0


@pytest.mark.parametrize(("refused", "corrected", "place", "still_open"), [
    ({**_LENT, "old_text": "Who drivs?"}, {"old_text": "Who drives?"}, True, 1),
    (_section("Questons", "Tamlin drives."), {"heading": "Questions"}, True, 1),
    ({**_LENT, **_NEUTRAL}, {"detail": None}, True, 0),
    ({"action": "set_fields", "fields": {"sources": ["No such captured page"]}}, {"fields": {"sources": []}}, False, 1),
], ids=["old-text", "heading", "reply-detail", "field"])
def test_a_refused_redeem_of_a_page_edit_says_when_only_a_dismissal_closes_it(
    vault: Path, monkeypatch, refused: dict, corrected: dict, place: bool, still_open: int,
) -> None:
    """Defect: the reply named a new edit as the way to close the row, and an edit with a corrected old text leaves it
    listed. The page changed since, so the redeem cannot land it either."""
    mcp = _mcp(monkeypatch)
    _page(mcp)
    edit = {"note": "Ladder", "why": "it changed", "unlinked_reason": "a page of its own"}
    ref = _refused(mcp, "edit_note", {**edit, **refused})
    other = _mcp_call(mcp, "edit_note", {**edit, **_text("The ladder is old.", "The ladder is very old.")})
    assert "error" not in other, other

    def redeemed() -> dict:
        return _mcp_call(mcp, "manage_memory", {
            "operation": "review.redeem_save", "arguments": {"ref": ref, "overrides": corrected}})["error"]

    with monkeypatch.context() as cloud:
        cloud.setattr(kept, "person_parts_on", lambda: False)
        unconfirmable = redeemed()["message"]
    # A Cloud cell takes no dismissal yet, so its reply promises none.
    assert "dismiss" not in unconfirmable, unconfirmable
    assert ("A new edit in another place leaves this one listed." in unconfirmable) == place
    reply = redeemed()

    assert reply["code"] == "KEPT_SAVE_TARGET_CHANGED"
    assert "A new edit that makes the same change for the same reason replaces it." in reply["message"]
    assert ("A new edit in another place leaves this one listed: dismiss it then." in reply["message"]) == place
    landed = _mcp_call(mcp, "edit_note", {
        name: value for name, value in {**edit, **refused, **corrected}.items() if value is not None})
    assert "error" not in landed, landed
    assert _open_kept(vault) == still_open


def test_a_kept_edit_keeps_the_version_of_its_page_while_the_titles_are_built(vault: Path, monkeypatch) -> None:
    """Defect: the save was kept in the moment in which the titles were read again. It recorded its page without the
    version, and each later redeem answered that it could not verify its target."""
    mcp = _mcp(monkeypatch)
    _page(mcp)
    edit = {"note": "Ladder", "why": "it changed", "unlinked_reason": "a page of its own"}
    resolve, asked = write_intake_bound_target.resolve, []

    def ready_the_second_time(*args, **kwargs):
        asked.append(args)
        if len(asked) == 1:
            raise page_names.PageTitlesWarming()
        return resolve(*args, **kwargs)

    with monkeypatch.context() as building:
        building.setattr(write_intake_bound_target, "resolve", ready_the_second_time)
        ref = _refused(mcp, "edit_note", {**edit, **_text("Who drivs?", "Tamlin drives.")})
    assert len(asked) == 2
    landed = _mcp_call(mcp, "manage_memory", {"operation": "review.redeem_save", "arguments": {
        "ref": ref, "overrides": {"old_text": "Who drives?"}}})

    assert "error" not in landed, landed
    assert _open_kept(vault) == 0


def test_a_redeem_that_cannot_read_its_page_yet_says_to_send_it_again(vault: Path, monkeypatch) -> None:
    """Defect: an edit just before left the page titles to be read again, and on a busy machine the redeem answered
    that it could not verify its target and asked for a new edit."""
    mcp = _mcp(monkeypatch)
    _page(mcp)
    edit = {"note": "Ladder", "why": "it changed", "unlinked_reason": "a page of its own"}
    ref = _refused(mcp, "edit_note", {**edit, **_text("Who drivs?", "Tamlin drives.")})
    redeem = {"operation": "review.redeem_save", "arguments": {"ref": ref, "overrides": {"old_text": "Who drives?"}}}

    def not_ready(*_args, **_kwargs):
        raise page_names.PageTitlesWarming()

    with monkeypatch.context() as building:
        building.setattr(write_intake_bound_target, "resolve", not_ready)
        refused = _mcp_call(mcp, "manage_memory", redeem)["error"]

    assert refused["code"] == "RETRIEVAL_INDEX_WARMING" and refused["kept"]["ref"] == ref
    assert "new edit" not in json.dumps(refused)
    assert _open_kept(vault) == 1
    landed = _mcp_call(mcp, "manage_memory", redeem)
    assert "error" not in landed, landed
    assert _open_kept(vault) == 0


def test_only_the_identical_edit_replaces_a_page_row_without_its_input(vault: Path, monkeypatch) -> None:
    """A row that holds no input names no change that another edit of the page could be compared with."""
    mcp = _mcp(monkeypatch)
    _page(mcp)
    edit = {"note": "Ladder", "why": "it changed", "unlinked_reason": "a page of its own"}
    sent = {**edit, **_text("The gate is open.", "The gate is shut.")}
    _refused(mcp, "edit_note", sent)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        # As a full cap writes a row: the outcome is recorded, the input is not.
        conn.execute("UPDATE intake SET arguments = NULL, argument_digest = NULL")

    another = _mcp_call(mcp, "edit_note", {**edit, **_text("Who drives?", "The gate is open.")})
    assert "error" not in another, another
    assert _open_kept(vault) == 1
    identical = _mcp_call(mcp, "edit_note", sent)

    assert "error" not in identical, identical
    assert _open_kept(vault) == 0


@pytest.mark.parametrize(("refused", "item", "still_open"), [
    (_NEUTRAL, {"tool": "Ladder", "lent_on": "2026-03-01", "to": "Tamlin"}, 0),
    # An option that the add does not take is a value too, and the later add left it out.
    ({"options": {"colour": "green"}}, {"tool": "Ladder", "lent_on": "2026-03-01", "to": "Tamlin"}, 1),
    ({"effective_at": "not a date"}, {"tool": "Ladder", "lent_on": "2026-03-01", "to": "Tamlin"}, 1),
    (_NEUTRAL, {"tool": "Ladder", "lent_on": "2026-03-01"}, 1),
    (_NEUTRAL, {"tool": "Saw", "lent_on": "2026-03-01", "to": "Tamlin"}, 1),
], ids=["all-fields", "an-option-left-out", "its-date-left-out", "a-field-left-out", "another-row"])
def test_a_landed_first_row_replaces_the_refused_add_that_would_have_started_its_collection(
    vault: Path, monkeypatch, refused: dict, item: dict, still_open: int,
) -> None:
    """Defect: a refused add with `new_collection` stayed in the save notice after its corrected retry started the
    collection, because no collection id existed when it was refused."""
    mcp = _mcp(monkeypatch)
    add = {"collection": "Lent tools", "why": "it was lent", "new_collection": {"natural_key": ["tool", "lent_on"]}}
    _refused(mcp, "add_record", {
        **add, "item": {"tool": "Ladder", "lent_on": "2026-03-01", "to": "Tamlin"}, **refused})
    assert _open_kept(vault) == 1

    saved = _mcp_call(mcp, "add_record", {**add, "item": item})

    assert "error" not in saved, saved
    assert _open_kept(vault) == still_open


@pytest.mark.parametrize(("landed", "still_open"), [
    ({"kind": "claim"}, 0),
    ({}, 1),
    ({"kind": "claim", "text": "The ladder is green."}, 1),
], ids=["label-corrected", "label-left-out", "another-text"])
def test_a_statement_superseded_with_its_refused_label_corrected_replaces_the_refused_call(
    vault: Path, monkeypatch, landed: dict, still_open: int,
) -> None:
    """Defect: a supersede refused for its kind stayed "not saved" after the same text landed with a known kind. A
    kind that the later call leaves out is a value that was lost."""
    mcp = _mcp(monkeypatch)
    created = _mcp_call(mcp, "create_note", {
        "title": "Ladder", "content": "# Ladder\n\n## Observations\n\n- [fact] The ladder is red.\n",
        "unlinked_reason": "a page of its own"})
    assert "error" not in created, created
    edit = {"note": "Ladder", "action": "supersede_observation", "span": "The ladder is red.",
            "text": "The ladder is blue.", "why": "it was painted"}
    _refused(mcp, "edit_note", {**edit, "kind": "unlisted"})
    assert _open_kept(vault) == 1

    saved = _mcp_call(mcp, "edit_note", {**edit, **landed})

    assert "error" not in saved, saved
    assert _open_kept(vault) == still_open


_FACT = {"text": "The ladder has nine steps.", "tags": ["tool"]}


@pytest.mark.parametrize(("tool", "landed", "still_open"), [
    ("add_observation", _FACT, 0),
    ("add_observation", {**_FACT, "category": "finding"}, 1),
    ("add_observation", {**_FACT, "context": "Counted again."}, 1),
    ("add_observation", {**_FACT, "tags": ["ladder"]}, 1),
    ("add_observation", {**_FACT, "tags": None}, 1),
    ("add_observation", {"text": "The ladder is red."}, 1),
    ("edit_note", {"action": "set_tags", "tags": ["tool"]}, 1),
], ids=["same-fact", "another-label", "with-more", "other-tags", "tags-left-out", "another-fact", "only-a-tag-of-the-page"])
def test_a_refused_fact_leaves_the_notice_only_when_it_landed(
    vault: Path, monkeypatch, tool: str, landed: dict, still_open: int,
) -> None:
    """Defect: any later save of the page closed a refused fact as replaced, although its words stood nowhere."""
    mcp = _mcp(monkeypatch)
    _page(mcp)
    account = {"note": "Ladder", "unlinked_reason": "a page of its own"}
    ref = _refused(mcp, "add_observation", {**account, **_FACT, "category": "fact", **_NEUTRAL})
    assert _open_kept(vault) == 1

    more = {"category": "fact"} if tool == "add_observation" else {"why": "it changed"}
    saved = _mcp_call(mcp, tool, {**account, **more, **{k: v for k, v in landed.items() if v is not None}})

    assert "error" not in saved, saved
    assert _open_kept(vault) == still_open
    assert "redeem" in write_intake.read(vault, ref)["queued_write"]


_PASSED = {"text": "The ladder was inspected and passed.", "category": "event", "kind": "hypothesis", "check_by": "2026-12-01"}


@pytest.mark.parametrize(("refused", "landed", "still_open"), [
    # Refused for its label: another date is another event.
    ({"as_of": "2026-03-01", "kind": "unlisted"}, {"as_of": "2026-09-01"}, 1),
    ({"as_of": "2026-03-01", "kind": "unlisted"}, {"as_of": "2026-03-01"}, 0),
    # Refused for the date, or for a tag: that field was corrected.
    ({"as_of": "March"}, {"as_of": "2026-03-01"}, 0),
    ({"as_of": "March"}, {}, 1),
    ({"as_of": "March", "tags": ["tool"]}, {"as_of": "2026-03-01", "tags": ["fence"]}, 1),
    ({"tags": ["two words"]}, {"tags": ["two-words"]}, 1),
    # Refused for no label: the same text in another category is a second statement.
    ({"as_of": "March"}, {"as_of": "2026-03-01", "category": "finding"}, 1),
], ids=["another-date", "same-date", "corrected-date", "date-left-out", "corrected-date-other-tags", "corrected-tag",
        "another-category"])
def test_a_value_beside_the_same_fact_counts_as_corrected_only_when_it_was_refused(
    vault: Path, monkeypatch, refused: dict, landed: dict, still_open: int,
) -> None:
    """Defect: the same words with another date closed a refused fact, so an event that stands nowhere left the
    save notice."""
    mcp = _mcp(monkeypatch)
    _page(mcp)
    fact = {"note": "Ladder", "unlinked_reason": "a page of its own", **_PASSED}
    _refused(mcp, "add_observation", {**fact, **refused})
    assert _open_kept(vault) == 1

    saved = _mcp_call(mcp, "add_observation", {**fact, **landed})

    assert "error" not in saved, saved
    assert _open_kept(vault) == still_open


@pytest.mark.parametrize("name", ["path", "id"])
def test_a_refused_fact_closes_when_it_lands_under_another_name_of_its_page(
    vault: Path, monkeypatch, name: str,
) -> None:
    """Defect: a fact refused under the page's title stayed in the save notice after it landed under the page's id."""
    mcp = _mcp(monkeypatch)
    created = _page(mcp)
    account = {"unlinked_reason": "a page of its own", "category": "fact"}
    _refused(mcp, "add_observation", {**account, **_FACT, "note": "Ladder", **_NEUTRAL})
    page = {**_mcp_call(mcp, "read_page", {"page": "Ladder"}), "id": created["id"]}

    other = _mcp_call(mcp, "add_observation", {**account, "note": page[name], "text": "The ladder is red."})
    assert "error" not in other, other
    assert _open_kept(vault) == 1
    page["id"] = other["id"] if "." in str(other.get("id")) else page["id"]
    saved = _mcp_call(mcp, "add_observation", {**account, **_FACT, "note": page[name]})

    assert "error" not in saved, saved
    assert _open_kept(vault) == 0


_LATHE = {"tool": "Lathe", "bought": "2026-03-01", "seller": "Tamlin"}
_TOOLS = {"collection": "Workshop tools", "why": "it was bought"}


def _tool_row(mcp) -> dict:
    """A collection that holds one row."""
    added = _mcp_call(mcp, "add_record", {
        **_TOOLS, "item": {**_LATHE, "note": "second hand"}, "new_collection": {"natural_key": ["tool", "bought"]}})
    assert "error" not in added, added
    return added


@pytest.mark.parametrize(("refused", "landed", "still_open"), [
    ({"changes": {"note": "paid 900 GBP"}}, {"changes": {"seller": "Oda"}}, 1),
    ({"changes": {"note": "paid 900 GBP"}}, {"changes": {"note": "paid 900 GBP", "seller": "Oda"}}, 0),
    ({"changes": {"note": "paid 900 GBP"}}, {"changes": {"note": "paid 950 GBP"}}, 1),
    ({"changes": '{"note": "paid 900 GBP"}'}, {"changes": {"note": "paid 900 GBP"}}, 1),
    ({"changes": {"seller": "Oda"}, "effective_at": "2026-03-02"}, {"changes": {"seller": "Oda"}}, 1),
], ids=["another-field", "with-more", "another-value", "changes-as-text", "date-left-out"])
@pytest.mark.parametrize("grouped", [False, True], ids=["public", "grouped"])
def test_a_landed_row_edit_replaces_a_refused_one_only_when_it_makes_its_change(
    vault: Path, monkeypatch, grouped: bool, refused: dict, landed: dict, still_open: int,
) -> None:
    """Defect: a later edit of the same row closed a refused edit of another field, whose value stands nowhere."""
    mcp = _mcp(monkeypatch)
    row = _tool_row(mcp)
    edit = {"collection": _TOOLS["collection"], "record": row["id"], "why": "it changed"}
    if grouped:
        command = _command("record_memory")
        leaf = {"action": "update", "collection": _TOOLS["collection"], "item_id": row["id"], "why": "it changed"}

        def refuse(*_args, **_kwargs):
            raise OpError("SCHEMA_FIELD_TYPE", "the value is refused", details={"committed": False})

        with pytest.raises(OpError):
            _send(replace(command, leaf=refuse), vault, {**leaf, **refused}, scope=None)
    else:
        _refused(mcp, "edit_record", {**edit, **refused, **_NEUTRAL})
    assert _open_kept(vault) == 1

    if grouped:
        assert _send(command, vault, {**leaf, **landed}, scope=None)["outcome"] == "committed"
    else:
        saved = _mcp_call(mcp, "edit_record", {**edit, **landed})
        assert "error" not in saved, saved
    assert _open_kept(vault) == still_open


@pytest.mark.parametrize(("landed", "still_open"), [
    ({"item": {"note": "paid 900 GBP"}, "body": "Bought at a fair."}, 0),
    ({"item": {"note": "paid 950 GBP"}, "body": "Bought at a fair."}, 1),
    ({"item": {}, "body": "Bought at a fair."}, 1),
    ({"item": {"note": "paid 900 GBP"}}, 1),
], ids=["same-row", "another-value", "a-field-left-out", "body-left-out"])
def test_a_landed_row_replaces_a_refused_one_of_its_collection_only_when_it_sets_its_fields(
    vault: Path, monkeypatch, landed: dict, still_open: int,
) -> None:
    """Defect: a row with the same natural key closed a refused add to an existing collection without its fields."""
    mcp = _mcp(monkeypatch)
    _tool_row(mcp)
    row = {"tool": "Saw", "bought": "2026-04-01", "seller": "Oda"}
    _refused(mcp, "add_record", {
        **_TOOLS, "item": {**row, "note": "paid 900 GBP"}, "body": "Bought at a fair.", **_NEUTRAL})
    assert _open_kept(vault) == 1

    saved = _mcp_call(mcp, "add_record", {**_TOOLS, **landed, "item": {**row, **landed["item"]}})

    assert "error" not in saved, saved
    assert _open_kept(vault) == still_open


def test_a_landed_edit_of_a_page_leaves_a_refused_create_of_its_title_listed(vault: Path, monkeypatch) -> None:
    """Defect: an edit under a page's title closed a refused note of the same title, whose text stands nowhere."""
    mcp = _mcp(monkeypatch)
    _page(mcp)
    _refused(mcp, "create_note", {"title": "Ladder", "content": "# Ladder\n\nLent to Tamlin.", "kind": "no such kind",
                                  "unlinked_reason": "a page of its own"})
    assert _open_kept(vault) == 1

    saved = _mcp_call(mcp, "edit_note", {
        "note": "Ladder", "why": "it changed", "unlinked_reason": "a page of its own", **_LENT})

    assert "error" not in saved, saved
    assert _open_kept(vault) == 1


@pytest.mark.parametrize(("landed", "still_open"), [
    ([{"item": {"title": "Weekly", "count": 7}}], 1),
    ([{"item": {"title": "Quarterly", "count": 4}}], 0),
], ids=["other-rows", "same-rows"])
def test_landed_rows_replace_a_refused_batch_only_with_the_same_rows(store, landed: list, still_open: int) -> None:
    """Defect: any later batch for a collection closed a refused one, although its rows stand nowhere."""
    create(store)
    _evidence(store.root)
    command, path = _command("record_memory"), manifest_path()
    with write_intake._write(store.root, create=True) as conn:  # noqa: SLF001 - prepare the same store as the keeper
        write_intake_access.ensure_index(conn)

    with preview_store(store.root, store.handle):
        def send(rows: list, why: str, guard: str | None = None):
            shown = _send(command, store.root, {"action": "inspect", "collection": path}, scope=None)
            return _send(command, store.root, {
                "action": "bulk_upsert", "collection": path, "rows": rows, "why": why, "source": EVIDENCE,
                "expected_container_hash": guard or shown["lifecycle_guards"]["expected_container_hash"]}, scope=None)

        with pytest.raises(OpError):
            send([{"item": {"title": "Quarterly", "count": 4}}], "log them", "0" * 64)
        assert _open_kept(store.root) == 1
        saved = send(landed, "log them")
        rows = _send(command, store.root, {"action": "query", "collection": path}, scope=None)["rows"]
        assert [row["title"] for row in rows] == [landed[0]["item"]["title"]], saved

    assert _open_kept(store.root) == still_open


def test_an_exact_resend_also_supersedes_other_kept_input_for_its_target(vault: Path) -> None:
    """An exact resend applied its own row and left a different input for that record open."""
    _prepare_record_intake(vault)
    command = _command("record_memory")
    sent = {"action": "append", "collection": LEDGER_COLLECTION_PATH, "why": "Log the entry",
            "item": ledger_item(word_count=43)}
    other = {**sent, "item": ledger_item(word_count=44)}

    def refuse(*_args, **_kwargs):
        raise OpError("SCHEMA_FIELD_TYPE", "the count is unavailable", details={
            "committed": False, "field": "word_count"})

    refs = []
    for arguments in (sent, other):
        with pytest.raises(OpError) as refused:
            _send(replace(command, leaf=refuse), vault, arguments, scope=None)
        refs.append(refused.value.kept["ref"])
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET told_at = NULL")

    reply = {"user_summary": "Recalled."}
    with request_scope(local_owner_principal(surface="mcp")):
        before = write_intake.with_unsettled_writes(vault, reply)
    assert before["unsettled_writes"]["kept"] == 2
    assert _send(command, vault, sent, scope=None)["outcome"] == "committed"
    with request_scope(local_owner_principal(surface="mcp")):
        after = write_intake.with_unsettled_writes(vault, reply)

    assert "unsettled_writes" not in after
    assert _kept_rows(vault) == [("applied", 0, 0), ("kept", 1, 1)]
    superseded = write_intake.read(vault, refs[1])["queued_write"]
    assert superseded["redeem"]["arguments"]["arguments"]["ref"] == refs[1]


def test_a_distinct_abandoned_attempt_shares_the_ref_without_inheriting_grace(vault: Path) -> None:
    """An unannounced retry stayed hidden because the same input's earlier refusal gave its ref."""
    command = _command("remember")
    sent = {"title": "A kept note", "content": "# A kept note\n\nThe saved input."}
    error = OpError("UNKNOWN_NOTE_TYPE", "the note type is unavailable", details={"committed": False})
    reply = {"user_summary": "Recalled."}

    with request_scope(local_owner_principal(surface="mcp")):
        original = kept.capture(vault, command, sent)
        named = kept.keep(vault, original.attempted({"code": error.code, "message": str(error)}), bound=2)
        assert named.intake_id is not None
        kept.keep_abandoned(vault, original, error)
        assert "unsettled_writes" not in write_intake.with_unsettled_writes(vault, reply)

        newer = kept.capture(vault, command, sent)
        kept.keep_abandoned(vault, newer, error)
        kept.keep_abandoned(vault, newer, error)
        visible = write_intake.with_unsettled_writes(vault, reply)

    (save,) = visible["unsettled_writes"]["saves"]
    assert save["ref"] == write_intake.ref_for(named.intake_id)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT attempt_count FROM intake").fetchall() == [(2,)]


def test_upgraded_resend_reads_no_more_with_superseded_history(vault: Path, monkeypatch) -> None:
    """A resend miss scanned superseded inputs and metadata-only unknown failures for its target."""
    command = _command("remember")
    sent = {"title": "A kept note", "content": "# A kept note\n\nThe saved input."}
    with request_scope(local_owner_principal(surface="mcp")):
        captured = kept.capture(vault, command, sent)
        stored = kept.keep(vault, captured.attempted({"code": "UNKNOWN_NOTE_TYPE"}), bound=2)
    assert stored.intake_id is not None
    insert_history = (
        "INSERT INTO intake (id, command, principal, scope, state, accepted_at, updated_at, "
        "next_attempt_at, target_collection, target_item, argument_digest, superseded_at, kept_custody, error_code) "
        "SELECT ?, command, principal, scope, ?, accepted_at, updated_at, next_attempt_at, "
        "target_collection, target_item, ?, ?, kept_custody, ? FROM intake WHERE id = ?"
    )
    unknown = (write_intake.FAILED, None, None, kept.OUTCOME_UNKNOWN, stored.intake_id)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET superseded_at = 1")
        # Both samples seek into a nonempty target index and miss the eligible range.
        conn.execute(insert_history, ("unknown-0", *unknown))
        conn.execute("DROP INDEX intake_kept_attempt")
        conn.execute("CREATE INDEX intake_kept_attempt ON intake(scope, command, argument_digest) "
                     "WHERE argument_digest IS NOT NULL")
        conn.execute("DROP INDEX intake_kept_target")
        conn.execute("CREATE INDEX intake_kept_target ON intake(target_collection, target_item, state, scope) "
                     "WHERE target_collection IS NOT NULL")
        conn.execute("UPDATE intake_kept_totals SET version = 3")
    kept.upgrade_at_start(vault)

    steps = 0
    real_store = write_intake._store

    def count():
        nonlocal steps
        steps += 1
        return 0

    @contextmanager
    def counted_store(vault_root, **options):
        with real_store(vault_root, **options) as conn:
            if options.get("mode") == "read":
                conn.set_progress_handler(count, 1)
            yield conn

    monkeypatch.setattr(write_intake, "_store", counted_store)
    with request_scope(local_owner_principal(surface="mcp")):
        kept._settle_resend(vault, command, sent, None)
        short_steps = steps
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            digest = conn.execute("SELECT argument_digest FROM intake WHERE id = ?", (stored.intake_id,)).fetchone()[0]
            conn.executemany(
                insert_history,
                [(f"superseded-{n}", kept.KEPT, digest, 1, None, stored.intake_id) for n in range(1000)]
                + [(f"unknown-{n}", *unknown) for n in range(1, 1000)],
            )
        steps = 0
        kept._settle_resend(vault, command, sent, None)

    assert short_steps > 0
    assert steps == short_steps
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM intake WHERE state = ? AND error_code = ? "
                            "AND superseded_at IS NULL", (write_intake.FAILED, kept.OUTCOME_UNKNOWN)).fetchone()[0] == 1000


def test_a_later_row_in_a_store_collection_supersedes_the_kept_one(store) -> None:
    """Defect: a store collection's kept add stayed open after a later save wrote its row, when
    the keep-time key and the committed key were read from different places."""
    create(store)
    command = next(each for each in commands.PRODUCT_COMMANDS if each.name == "record_memory")

    def append(count: object, **extra: object) -> object:
        return writer_lease.invoke_command(command, store.root, action="append",
                                           collection=manifest_path(), why="observe",
                                           item={"title": "Quarterly", "count": count}, **extra)

    owner = local_owner_principal(surface="mcp")
    with request_scope(owner), preview_store(store.root, store.handle):
        # Not held: a held candidate is the store's own custody, and the intake keeps no row for it.
        with pytest.raises((collections.CollectionError, OpError)) as refused:
            append("many", hold=False)
        saved = append(3, hold=False)

    assert refused.value.code == "SCHEMA_FIELD_TYPE"
    assert saved["outcome"] == "committed"
    assert _kept_rows(store.root) == [("kept", 1, 1)]


def test_only_a_retraction_by_collection_id_supersedes_a_kept_retraction_by_path(store) -> None:
    """Defect: a later edit of the same Records row closed a refused retraction, so the row stayed current unnoticed."""
    path = manifest_path()
    # A collection with one file for each row takes no retraction.
    collection = store.create_collection(
        path, log_manifest(), why="capture", scaffold=False)["collection_id"]
    store.reconcile_views()
    command = _command("record_memory")
    with write_intake._write(store.root, create=True) as conn:  # noqa: SLF001 - prepare the same store as the keeper
        write_intake_access.ensure_index(conn)

    with preview_store(store.root, store.handle):
        _send(command, store.root, {
            "action": "append", "collection": path, "item": {"title": "Quarterly", "count": 1}, "why": "log",
        }, scope=None)
        first = _send(command, store.root, {"action": "query", "collection": path}, scope=None)["rows"][0]["id"]
        _send(command, store.root, {
            "action": "update", "collection": collection, "item_id": first, "changes": {"count": 2}, "why": "correct",
        }, scope=None)

        with pytest.raises(OpError) as refused:
            _send(command, store.root, {
                "action": "retract", "collection": path, "item_id": first, "why": "entry in error",
            }, scope=None)
        assert refused.value.code == "STALE_ITEM"
        assert refused.value.kept["ref"]
        assert _kept_rows(store.root) == [("kept", 0, 1)]

        current = _send(command, store.root, {"action": "query", "collection": path}, scope=None)["rows"][0]["id"]
        saved = _send(command, store.root, {
            "action": "update", "collection": collection, "item_id": current, "changes": {"count": 3}, "why": "correct",
        }, scope=None)
        assert saved["outcome"] == "committed"
        assert _kept_rows(store.root) == [("kept", 0, 1)]

        current = _send(command, store.root, {"action": "query", "collection": path}, scope=None)["rows"][0]["id"]
        _send(command, store.root, {
            "action": "retract", "collection": collection, "item_id": current, "why": "entry in error",
        }, scope=None)

    assert _kept_rows(store.root) == [("kept", 1, 1)]


def test_a_not_landed_row_without_its_input_stays_after_a_call_that_is_not_its_own(vault: Path) -> None:
    """Nothing tells whether a save of the same title holds what a row said whose input was not kept."""
    ref = _unknown_remember(vault, 82, target=None)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        # As a full cap writes it: the outcome is recorded, the input is not.
        conn.execute("UPDATE intake SET arguments = NULL, argument_digest = NULL")
    write_intake_settle.settle(vault, ref, "not_landed")

    # A new draft of the note makes it another call. The row's own call closes it (the next test).
    _send(_command("remember"), vault, _remember_kwargs(vault, 82))

    with request_scope(local_owner_principal(surface="mcp")):
        block = write_intake.with_unsettled_writes(vault, {"user_summary": "Recalled."})
    assert [save["ref"] for save in block["unsettled_writes"]["saves"]] == [ref]
    assert _kept_rows(vault) == [("failed", 0, 0)]


@pytest.mark.parametrize("kept_input", [True, False])
def test_an_identical_resend_of_a_not_landed_row_reads_as_replaced(vault: Path, kept_input: bool) -> None:
    """Defect: a `not_landed` row its own call superseded read as lost to another save, which
    asked the owner to check a version the save itself had already replaced."""
    sent = _remember_kwargs(vault, 82)
    ref = _unknown_remember(vault, 82, target=None, arguments=sent)
    if not kept_input:
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            # As a full cap writes it: the outcome is recorded, the input is not.
            conn.execute("UPDATE intake SET arguments = NULL, argument_digest = NULL")
    write_intake_settle.settle(vault, ref, "not_landed")

    _send(_command("remember"), vault, sent)

    reviewed = write_intake.read(vault, ref)  # the owner's review, on the vault's host
    if kept_input:
        assert reviewed["user_summary"] == (
            "Replaced: a later save to the same target went through, so nothing is left to do for "
            "this one. Its input is still kept; the call below redeems it only to put this version back."
        )
        assert reviewed["queued_write"]["redeem"]["arguments"]["arguments"]["ref"] == ref
    else:
        assert reviewed["user_summary"] == (
            "Replaced: a later save wrote the same target, so nothing is left to do for this one. "
            "Its input was not kept."
        )
        assert "redeem" not in reviewed["queued_write"]


def test_a_failed_queued_resend_leaves_the_kept_save_and_its_arguments(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """A failed queue receipt used to clear the identical kept save's only redeemable input."""
    command = _command("remember")
    sent = _remember_kwargs(vault, 82)

    def refuse(*_args, **_kwargs):
        raise OpError("UNKNOWN_NOTE_TYPE", "the note type is unavailable",
                      details={"committed": False})

    with pytest.raises(OpError) as refused:
        _send(replace(command, leaf=refuse), vault, sent, scope=None)
    kept_ref = refused.value.kept["ref"]

    claim_head = write_intake._claim_head
    monkeypatch.setattr(write_intake, "_claim_head", lambda _root: 0.05)
    queued = _send_after_deadline(command, vault, sent)
    claim = claim_head(vault)
    write_intake._finish_failed(vault, claim, "STALE_ANCHOR", {"code": "STALE_ANCHOR", "committed": False})

    resend = _send(command, vault, sent)

    assert resend["queued_write"]["ref"] == queued["queued_write"]["ref"]
    assert resend["queued_write"]["status"] == "failed"
    assert resend["committed"] is False
    kept_input = write_intake.read(vault, kept_ref)["queued_write"]
    assert kept_input["state"] == "kept"
    assert kept_input["arguments"]["content"] == sent["content"]
    assert kept_input["redeem"]["arguments"]["arguments"]["ref"] == kept_ref

    saved = _send(command, vault, sent, scope=None)
    (saved_page,) = _pages_titled(vault, sent["title"])
    assert vault / saved["path"] == saved_page
    applied = write_intake.read(vault, kept_ref)["queued_write"]
    assert applied["state"] == "applied"
    assert applied["status"] == "committed"
    assert "arguments" not in applied


def test_the_same_arguments_under_another_command_read_as_a_different_save(vault: Path) -> None:
    """Defect: a target row under another command took the own-call mark on arguments alone, so its owner
    read a different save as the one that had just landed. A save of another command makes no change of the row's,
    so the row also stays open."""
    command = _command("remember")
    sent = _remember_kwargs(vault, 95)
    with request_scope(local_owner_principal(surface="mcp")):
        captured = kept.capture(vault, command, sent)
        assert captured is not None
        keeping = kept.keep(vault, captured.attempted({"code": "UNKNOWN_NOTE_TYPE"}), bound=2)
    assert keeping.intake_id is not None
    other_id = f"{keeping.intake_id}-other-command"
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM intake WHERE id = ?", (keeping.intake_id,)).fetchone()
        values = {key: row[key] for key in row.keys() if key != "seq"}
        values.update(id=other_id, command="observe_memory", claim_key=None, write_attempt=None)
        columns = ", ".join(values)
        conn.execute(
            f"INSERT INTO intake ({columns}) VALUES ({', '.join('?' for _key in values)})",
            tuple(values.values()),
        )

    _send(command, vault, sent, scope=None)

    reviewed = write_intake.read(vault, write_intake.ref_for(other_id))
    assert reviewed["queued_write"]["superseded"] is False
    assert not reviewed["user_summary"].startswith("Replaced")


def test_a_resend_marks_its_own_call_replaced_and_every_other_input_of_its_command_superseded(vault: Path) -> None:
    """Defect: one landed resend must mark its own call, held without its input, as replaced by it, a different
    input only as superseded, each row once, and leave the same input under another command open."""
    command = _command("remember")
    sent = _remember_kwargs(vault, 96)
    with request_scope(local_owner_principal(surface="mcp")):
        captured = kept.capture(vault, command, sent)
        assert captured is not None
        keeping = kept.keep(vault, captured.attempted({"code": "UNKNOWN_NOTE_TYPE"}), bound=2)
    own = keeping.intake_id
    assert own is not None
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM intake WHERE id = ?", (own,)).fetchone()
        base = {key: row[key] for key in row.keys() if key != "seq"}
        for changes in (
            {"id": f"{own}-other-input", "resend_digest": "another-call", "argument_digest": "another-call"},
            {"id": f"{own}-other-command", "command": "capture_source"},
        ):
            values = {**base, "claim_key": None, "write_attempt": None, **changes}
            conn.execute(f"INSERT INTO intake ({', '.join(values)}) VALUES ({', '.join('?' for _key in values)})",
                         tuple(values.values()))
        # A cap dropped the own call's input, so the resend supersedes it rather than applying it.
        conn.execute("UPDATE intake SET arguments = NULL, argument_digest = NULL WHERE id = ?", (own,))

    _send(command, vault, sent, scope=None)

    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        marked = conn.execute(
            "SELECT id, state, superseded_at IS NOT NULL, json_extract(outcome, '$.settled_by_resend') "
            "FROM intake WHERE kept_custody = 1 ORDER BY id"
        ).fetchall()
    assert marked == [
        (own, kept.KEPT, 1, 1),
        (f"{own}-other-command", kept.KEPT, 0, None),
        (f"{own}-other-input", kept.KEPT, 1, None),
    ]


def _drop_resend_digest_as_the_current_release(vault: Path) -> None:
    """Hold the store as the current release wrote it: kept formula current, without the call-digest column."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute(
            "SELECT version FROM intake_kept_totals WHERE scope = '*'"
        ).fetchone() == (kept.FORMULA_VERSION,)
        assert any(row[1] == "resend_digest" for row in conn.execute("PRAGMA table_info(intake)"))
        # That release has no index on the column either, and SQLite keeps a column that an index names.
        conn.execute(f"DROP INDEX {kept._HELD_CALL_INDEX}")  # noqa: SLF001
        conn.execute("ALTER TABLE intake DROP COLUMN resend_digest")
        assert not any(row[1] == "resend_digest" for row in conn.execute("PRAGMA table_info(intake)"))


def _new_store_as_the_current_release_without_resend_digest(vault: Path) -> None:
    with write_intake._write(vault, create=True):  # noqa: SLF001 - the store the upgrade opens
        pass
    _drop_resend_digest_as_the_current_release(vault)


def test_a_refused_save_on_an_upgraded_store_still_says_the_input_is_kept(vault: Path) -> None:
    """Defect: an upgraded store answered `kept: unavailable`, because the keep write named a column
    that only a failed queued save's later bookkeeping added."""
    _new_store_as_the_current_release_without_resend_digest(vault)
    command = _command("remember")
    sent = _remember_kwargs(vault, 93)

    def refuse(*_args, **_kwargs):
        raise OpError("UNKNOWN_NOTE_TYPE", "the note type is unavailable", details={"committed": False})

    with pytest.raises(OpError) as refused:
        _send(replace(command, leaf=refuse), vault, sent, scope=None)

    reply = public_refusal(refused.value)
    assert reply is not None
    assert reply["kept"]["ref"]
    assert reply["fate"] == kept.INPUT_KEPT
    assert reply["kept_diagnostics"]["kept_state"] == kept.KEPT


def test_a_resend_on_an_upgraded_store_closes_the_kept_save_it_repeats(vault: Path) -> None:
    """Defect: the resend landed, but settling its kept row rolled back on the missing column,
    so the row stayed open in every later unsettled block."""
    command = _command("remember")
    sent = _remember_kwargs(vault, 94)
    with request_scope(local_owner_principal(surface="mcp")):
        captured = kept.capture(vault, command, sent)
        assert captured is not None
        keeping = kept.keep(vault, captured.attempted({"code": "UNKNOWN_NOTE_TYPE"}), bound=2)
    assert keeping.intake_id is not None
    ref = write_intake.ref_for(keeping.intake_id)
    _drop_resend_digest_as_the_current_release(vault)

    saved = _send(command, vault, sent, scope=None)

    assert saved["user_summary"].startswith("Saved")
    reviewed = write_intake.read(vault, ref)["queued_write"]
    assert reviewed["state"] == "applied"
    assert reviewed["status"] == "committed"
    assert "arguments" not in reviewed


def _as_previous_release(vault: Path) -> None:
    """Strip the kept schema, as a store that no save of this release has opened yet holds it."""
    columns = [name for name, _declaration in kept._COLUMNS]  # noqa: SLF001
    names = re.compile(r"\b(" + "|".join(columns) + r")\b")
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        for kind, name, sql in conn.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE type IN ('index', 'trigger') AND sql IS NOT NULL"
        ).fetchall():
            if names.search(sql):
                conn.execute(f"DROP {kind.upper()} {name}")
        conn.execute("DROP TABLE intake_kept_totals")
        for column in columns:
            conn.execute(f"ALTER TABLE intake DROP COLUMN {column}")


def test_a_store_from_the_previous_release_still_names_its_failed_saves(vault: Path) -> None:
    """Defect: the unsettled block read the kept columns of every failed row, so a store that
    no save of this release had opened yet gave no block at all."""
    _unknown_remember(vault, 83)
    _as_previous_release(vault)

    with request_scope(local_owner_principal(surface="mcp")):
        block = write_intake.with_unsettled_writes(vault, {"user_summary": "Recalled."})

    (save,) = block["unsettled_writes"]["saves"]
    assert save["state"] == "failed"


def _queued_remember_that_failed(vault: Path, holder, monkeypatch, fail, number: int = 91) -> tuple[dict, str]:
    """Queue a `remember` behind a held boundary and fail its replay with `fail`; return its arguments and ref."""
    command = _command("remember")
    sent = _remember_kwargs(vault, number)
    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(command, vault, sent), monkeypatch=monkeypatch,
        then=lambda: monkeypatch.setattr(write_intake, "command_named", lambda _name: replace(command, leaf=fail)),
    )
    ref = receipt["queued_write"]["ref"]
    _wait_for_state(vault, ref, "failed")
    # An outcome-unknown failure records no call, so wait for the recount itself, not for a recorded call.
    _wait_for_drainer_recount(vault)
    return sent, ref


def _corrected(vault: Path, sent: dict, **changes) -> dict:
    """The same call with its fields changed, validated afresh as an agent's corrected save is."""
    fields = {**{name: sent[name] for name in ("content", "title", "slug", "suggestions")}, **changes}
    validation = op_remember(vault, validate_only=True, **fields)
    return {**fields, "draft_id": validation["draft_id"], "draft_hash": validation["draft_hash"],
            "draft_token": validation["draft_token"], "relation_disposition": "reviewed_none",
            "relation_review_hash": validation["draft_hash"],
            "relation_review_reason": "No honest relation exists in the isolated fixture."}


def _unsettled(vault: Path) -> dict | None:
    with request_scope(local_owner_principal(surface="mcp")):
        return write_intake.with_unsettled_writes(vault, {"user_summary": "Recalled."}).get("unsettled_writes")


def _refused_at_replay(*_args, **_kwargs):
    raise ValueError("INVALID_NOTE: the note is refused at its replay")


def test_a_corrected_save_of_the_same_title_names_the_failed_queued_save_as_answered(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect: a queued save that failed at its replay stayed "not confirmed" in every reply after the agent
    saved it again correctly, so the agent contradicted the save or sent the content twice."""
    _writer, holder = managers
    sent, ref = _queued_remember_that_failed(vault, holder, monkeypatch, _refused_at_replay)

    saved = _send(_command("remember"), vault, _corrected(vault, sent, content=sent["content"].replace(
        "must not lose", "must never lose")))

    # The resend's own reply is the one the agent reads first.
    assert "a later save wrote the same target" in saved["user_summary"]
    assert "not confirmed" not in saved["user_summary"]
    block = _unsettled(vault)
    (entry,) = block["saves"]
    assert (entry["ref"], entry["state"], entry["later_save"]) == (ref, "failed", True)
    assert block["failed"] == 1
    assert "a later save wrote the same target: Queued save 91" in block["summary"]
    assert "not confirmed" not in block["summary"]
    reviewed = write_intake.read(vault, ref)
    assert reviewed["queued_write"]["arguments"]["title"] == sent["title"]
    assert reviewed["queued_write"]["later_save"] is True
    assert reviewed["user_summary"].startswith("The queued save failed, and a later save wrote the same target.")


def test_a_corrected_save_that_queues_too_names_the_failed_queued_save_as_answered(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect: a corrected save that queued behind a backlog committed in the drainer's replay, which settled
    nothing, so the failed save stayed "not confirmed" in exactly the backlog the turns exist for."""
    _writer, holder = managers
    real_command_named = write_intake.command_named
    sent, ref = _queued_remember_that_failed(vault, holder, monkeypatch, _refused_at_replay)
    monkeypatch.setattr(write_intake, "command_named", real_command_named)

    (receipt,) = _hold_and_queue(holder, vault, lambda: _send(_command("remember"), vault, _corrected(
        vault, sent, content=sent["content"].replace("must not lose", "must never lose"))))
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")

    block = _unsettled(vault)
    (entry,) = block["saves"]
    assert (entry["ref"], entry["later_save"]) == (ref, True)
    assert "not confirmed" not in block["summary"]


def test_a_reader_without_stored_details_is_not_asked_to_read_the_failed_content(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect it guards: the later-save sentence sends the agent to read the failed save's content, which a login
    without stored-details access cannot read, so it could only report the save as checked without checking."""
    _writer, holder = managers
    sent, ref = _queued_remember_that_failed(vault, holder, monkeypatch, _refused_at_replay)
    _send(_command("remember"), vault, _corrected(vault, sent, content=sent["content"].replace(
        "must not lose", "must never lose")))
    monkeypatch.setattr(write_intake, "_stored_details_admitted", lambda *_args: False)

    block = _unsettled(vault)

    (entry,) = block["saves"]
    assert (entry["ref"], entry["later_save"]) == (ref, True)
    assert "failed and is not saved" in block["summary"]
    assert "a later save wrote the same target" not in block["summary"]


def test_a_later_save_does_not_mark_a_queued_save_whose_outcome_is_unknown(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect it guards: a save that may have committed is the owner's to settle. A later save of its title
    must not change its entry, or the agent tells the user the content is saved once when it may be twice."""
    from evermatter.vault import BatchTargetSummary, BatchWriteError

    _writer, holder = managers

    def interrupted_batch(root, **_kwargs):
        writer_lease.validate_active_write_fence()
        (root / "Knowledge Base/Notes/partial-commit.md").write_text("part of the batch remained", encoding="utf-8")
        raise BatchWriteError("BATCH_ROLLBACK_INCOMPLETE",
                              BatchTargetSummary(1, ("Knowledge Base/Notes/partial-commit.md",), 0), False)

    sent, ref = _queued_remember_that_failed(vault, holder, monkeypatch, interrupted_batch)
    assert write_intake.read(vault, ref)["queued_write"]["error"]["code"] == "MUTATION_OUTCOME_UNKNOWN"

    _send(_command("remember"), vault, _corrected(vault, sent, content=sent["content"].replace(
        "must not lose", "must never lose")))

    (entry,) = _unsettled(vault)["saves"]
    assert "later_save" not in entry


def test_a_save_of_another_title_leaves_a_failed_queued_save_listed(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect it guards: marking by login alone would tell the agent that a later save answered a failure
    that no later save touched."""
    _writer, holder = managers
    _sent, ref = _queued_remember_that_failed(vault, holder, monkeypatch, _refused_at_replay)

    _send(_command("remember"), vault, _remember_kwargs(vault, 92))

    block = _unsettled(vault)
    (entry,) = block["saves"]
    assert "later_save" not in entry
    assert "failed and is not saved" in block["summary"]



def test_a_failed_append_gets_no_target_key(vault: Path) -> None:
    """Defect it guards: an append's key names its page, so any later observation there would tell the agent
    that a later save wrote this content when it almost surely did not."""
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))
    page = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"

    added = kept.failure_target(vault, "observe_memory", {"action": "add", "path": page, "content": "- [fact] x"},
                                principal)
    created = kept.failure_target(vault, "remember", {"title": "Queued save 91"}, principal)

    assert added is None
    assert created is not None and created[1:] == ("Queued save 91", "")


def test_the_same_call_landed_closes_its_failure_while_a_different_save_only_marks_theirs(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """The two settle rules compose: a queued save that failed ends as replaced once its own call
    lands, while one whose target a different save wrote stays failed and marked `later_save`."""
    _writer, holder = managers
    real_command_named = write_intake.command_named
    remember = _command("remember")

    # The same call sent again under a new idempotency scope lands and closes its failure.
    sent, ref = _queued_remember_that_failed(vault, holder, monkeypatch, _refused_at_replay)
    _wait_for_recorded_call(vault)
    monkeypatch.setattr(write_intake, "command_named", real_command_named)
    _send(remember, vault, sent, scope="principal:session-b")

    reviewed = write_intake.read(vault, ref)
    assert reviewed["queued_write"]["arguments"]["title"] == sent["title"]
    assert reviewed["user_summary"] == ("Replaced: a later save wrote the same target, so nothing is left to do "
                                        "for this one. Its input is still kept.")
    assert "later_save" not in reviewed["queued_write"]
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        row = conn.execute("SELECT state, superseded_at, later_save_at FROM intake WHERE id = ?",
                           (ref.removeprefix(write_intake.REF_PREFIX),)).fetchone()
    assert row[0] == "kept" and row[1] is not None and row[2] is None

    # A different save of the same target marks the failure `later_save` and leaves it listed.
    other, other_ref = _queued_remember_that_failed(vault, holder, monkeypatch, _refused_at_replay, number=92)
    _send(remember, vault, _corrected(vault, other, content=other["content"].replace(
        "must not lose", "must never lose")))

    reviewed = write_intake.read(vault, other_ref)
    assert reviewed["queued_write"]["state"] == "failed"
    assert reviewed["queued_write"]["later_save"] is True
    assert reviewed["user_summary"].startswith("The queued save failed, and a later save wrote the same target.")


def test_the_save_notice_carries_the_later_save_step_for_a_marked_failure(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect: the save notice told the agent to correct a failure and send it again, but a later save of its
    target had already answered it, so following the notice wrote a duplicate page or met
    DRAFT_DESTINATION_OCCUPIED; the notice now gives the unsettled block's own next step."""
    _writer, holder = managers
    sender = local_owner_principal(surface="mcp")
    sent, _ref = _queued_remember_that_failed(vault, holder, monkeypatch, _refused_at_replay)

    _send(_command("remember"), vault, _corrected(vault, sent, content=sent["content"].replace(
        "must not lose", "must never lose")))

    # The resend's own reply, then a later read reply, carry the same notice.
    reply_notice = _notice_for(vault, sender)
    write_intake.read(vault)
    read_notice = _notice_for(vault, sender)

    for notice in (reply_notice, read_notice):
        (named,) = [line for line in notice.splitlines() if line.startswith("Earlier, ")]
        assert named.startswith('Earlier, "Queued save 91" was not saved.')
        assert "later save wrote the same target" in named
        assert "Send only what is missing from the requested result" in named
        assert "send it again" not in named
        assert write_intake_settle.DISMISSAL_OFFER in named
        assert notice.count(write_intake_settle.DISMISSAL_GATHER) == 1
