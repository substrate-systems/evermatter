"""A refused save leaves the save notice only when a later save holds everything that it would have saved.

OpenSpec keep-every-write-attempt, decision 15. One rule decides for every tool: the later save sets each argument that
the refused one sets to the same value. Only an argument that the refusal was about may hold a correction of its value,
and a place in a page never. `test_write_intake_one_rule` tries that rule on every argument of every command. The cases
here go through the typed tools, because each tool spells its arguments, its refusals and its target in its own way.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import replace
from pathlib import Path

import pytest
from record_fixtures import LEDGER_COLLECTION_PATH, LEDGER_MANIFEST_TEXT
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_collection_store_writer import CID
from test_records_receipt_names_the_row import served as served  # noqa: F401 - the fixture, by name
from test_write_intake import _HUB, _OTHER
from test_write_intake_files import _open
from test_write_intake_redeem import _redeem
from test_write_intake_supersede import _LATHE, _TOOLS, _answer, _page
from test_write_no_loss import _command, _mcp, _owner_attempt

from evermatter import (
    add,
    commands,
    write_intake,
    write_intake_carried,
    write_intake_kept,
    write_intake_refused,
)
from evermatter import vault as vault_module

#: An option that no tool has, so the call is refused for nothing that it would have saved.
_UNKNOWN = {"options": {"colour": "green"}}
_ALONE = {"unlinked_reason": "a page of its own"}
#: A page with two places for every kind of edit.
_PLACES = """# Ladder

## Observations

- [claim] The ladder is oak. ^oak
- [claim] The gate is pine. ^gate
- [fact] The shed is dry.

## March

- Tide (2014): [take: ]
- Storm (2016): [take: ]

## April

Nothing yet.
"""
#: The id of a statement that no page holds.
_NO_UNIT = "zzzzzzz.zzzz"


class _Client:
    """A client whose save is refused, and that then sends another one."""

    def __init__(self, vault: Path, monkeypatch) -> None:
        self.vault, self.mcp = vault, _mcp(monkeypatch)

    def _reply(self, tool: str, call: dict) -> dict:
        """The reply to a call. An operation of `manage_memory` answers inside `result`."""
        reply = _answer(self.mcp, tool, call)
        return reply.get("result", reply) if tool == "manage_memory" else reply

    def land(self, tool: str, call: dict) -> dict:
        saved = self._reply(tool, call)
        assert "error" not in saved, saved
        return saved

    def refuse(self, code: str, tool: str, call: dict) -> dict:
        """The error of a call that `code` refuses, whose input is kept and listed."""
        error = self._reply(tool, call).get("error", {})
        # A finding of the semantic contract is named in lower case in some replies.
        assert (str(error.get("code")).upper(), "kept" in error) == (code, True), error
        assert _open(self.vault, error["kept"]["ref"])
        return error

    def sent(self, ref: str) -> dict:
        """The call that a kept save holds, as its client sent it."""
        with sqlite3.connect(write_intake.store_path(self.vault)) as conn:
            return json.loads(conn.execute("SELECT arguments FROM intake WHERE id = ?",
                                           (ref.removeprefix(write_intake.REF_PREFIX),)).fetchone()[0])

    def lists(self, code: str, tool: str, refused: dict, landed: dict) -> bool:
        """Whether the save that `code` refused is still listed after `landed` was saved."""
        ref = self.refuse(code, tool, refused)["kept"]["ref"]
        self.land(tool, landed)
        return _open(self.vault, ref)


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
    """Defect: a corrected text could lose lines that the refused one had, and the row that kept them closed."""
    def note(title: str, *lines: str) -> dict:
        return {"title": title, "content": "\n\n".join((f"# {title}", *lines)), **_ALONE}

    facts = "## Observations\n\n- [fact] The house is old."
    kitchen, cellar = ("The tap drips.", "The window sticks."), ("The wall is damp.", "The lamp is broken.")
    code = "MISSING_SEMANTIC_UNIT"
    assert not client.lists(code, "create_note", note("Kitchen", *kitchen), note("Kitchen", *kitchen, facts))
    assert client.lists(code, "create_note", note("Cellar", *cellar), note("Cellar", facts))
    # Of five facts, three landed with another one beside them.
    attic = ("The floor creaks.", "The hatch jams.", "The key is with Oda.", "The rent is 640.", "The lease ends in May.")
    assert client.lists(code, "create_note", note("Attic", *attic), note("Attic", *attic[:3], facts))
    # The same five facts, each of them under a label.
    porch = tuple(fact.replace("The", "The porch", 1) for fact in attic)
    labelled = "\n".join(f"- [fact] {fact}" for fact in porch)
    assert not client.lists(code, "create_note", note("Porch", *porch), note("Porch", "## Observations", labelled))


_FIRST = "- [fact] The {} is new."
_LINKED = f"- supports [[{_OTHER}]]"


@pytest.mark.parametrize(("code", "fact", "link", "corrected_fact", "corrected_link"), [
    ("PLAIN_LINK_REFUSED", "- [fact] The {} is oak.", f"- links_to [[{_HUB}]]",
     "- [fact] The {} is oak.", f"- supports [[{_HUB}]]"),
    ("MALFORMED_RELATION", "- [fact] The {} is oak.", f"- supports {_HUB}",
     "- [fact] The {} is oak.", f"- supports [[{_HUB}]]"),
    ("INVALID_COMPACT_CATEGORY", "- [config/rule] The {} is oak.", _LINKED, "- [fact] The {} is oak.", _LINKED),
    ("MISSING_SEMANTIC_UNIT", "The {} is oak.", _LINKED, "- [fact] The {} is oak.", _LINKED),
], ids=["relation-name", "link", "label", "missing-unit"])
def test_a_text_with_its_refused_markup_corrected_closes_and_a_reworded_line_does_not(
    client: _Client, code: str, fact: str, link: str, corrected_fact: str, corrected_link: str,
) -> None:
    """The refusals of a text are about its markup, so an agent sends the same lines in another markup."""
    def note(title: str, fact: str, link: str) -> dict:
        # A second statement and a second relation stand, so the refusal is about the one that the case names.
        first = "The {} is new." if code == "MISSING_SEMANTIC_UNIT" and fact.startswith("The") else _FIRST
        return {"title": title, "content": "\n\n".join((
            f"# {title}", "## Observations", f"{first}\n{fact}".replace("{}", title.lower()),
            "## Relations", "\n".join(dict.fromkeys((_LINKED, link)))))}

    refused, corrected = (fact, link), (corrected_fact, corrected_link)
    assert not client.lists(code, "create_note", note("Gate", *refused), note("Gate", *corrected))
    reworded = corrected_fact.replace("oak", "elm")
    assert client.lists(code, "create_note", note("Shed", *refused), note("Shed", reworded, corrected_link))
    if link == corrected_link:
        # The refusal was about the label or the missing unit, so the link has to say what it said.
        barn = note("Barn", *corrected)
        renamed = {**barn, "content": barn["content"].replace("- supports", "- refines")}
        assert client.lists(code, "create_note", note("Barn", *refused), renamed)
    else:
        # The refusal was about the name of a relation, and a word inside a sentence is none.
        said = note("Barn", *refused), note("Barn", *corrected)
        likes, hates = ({**call, "content": f"{call['content']}\n\nOda {word} [[{_OTHER}]]"}
                        for call, word in zip(said, ("likes", "hates"), strict=True))
        assert client.lists(code, "create_note", likes, hates)


def test_a_text_too_long_to_compare_closes_only_with_an_equal_one(client: _Client, monkeypatch) -> None:
    """The save that lands waits for the comparison, so its size is bounded. In doubt the row stays."""
    def note(title: str, label: str, **more) -> dict:
        return {"title": title, "content": f"# {title}\n\n## Observations\n\n- [{label}] The {title} is oak.\n",
                **_ALONE, **more}

    code = "MISSING_SEMANTIC_UNIT"
    assert not client.lists(code, "create_note", note("Gate", "config/rule"), note("Gate", "fact"))
    monkeypatch.setattr(write_intake_carried, "LONGEST_COMPARED", 20)
    assert client.lists(code, "create_note", note("Shed", "config/rule"), note("Shed", "fact"))
    assert not client.lists("INVALID_ARGUMENT", "create_note", note("Barn", "fact", kind="no such kind"), note("Barn", "fact"))


@pytest.mark.parametrize("line", ["a" * 50_000, f"a{' ' * 50_000}b", "- *a " * 10_000, "[[a" * 16_000, "a_" * 25_000],
                         ids=["word", "spaces", "stars", "links", "underscores"])
def test_a_long_line_is_compared_in_one_pass(line: str) -> None:
    """Defect: the name of a relation was looked for from every letter of a line, so a long word held the save's reply."""
    kept, landed = ({"title": "Gate", "content": text} for text in (line, f"{line}x"))
    custody = commands.save_custody(_command("remember"), kept)
    started = time.process_time()
    assert not write_intake_carried.carries(custody, landed, custody, kept, frozenset({"content", "relations"}))
    assert time.process_time() - started < 2


def test_the_same_change_in_another_place_leaves_the_refused_one_listed(client: _Client) -> None:
    """Defect: a place that was not found was free to differ, so the same words in another place closed the edit."""
    client.land("create_note", {"title": "Ladder", "content": _PLACES, **_ALONE})
    edit = {"note": "Ladder", "why": "checked today"}

    def confirmed(span: str) -> dict:
        return {**edit, "action": "assess_observation", "span": span, "verdict": "confirmed", "kind": "claim"}

    def paid(month: str) -> dict:
        return {**edit, "action": "replace_section", "heading": month, "new_text": "Paid 640.", "position": "append"}

    def damp(old: str) -> dict:
        return {**edit, "action": "replace_text", "old_text": old, "new_text": "damp"}

    def seen(film: str) -> dict:
        return {**edit, "action": "fill_row", "row": film, "take": "Good."}

    assert client.lists("SUPERSEDE_TARGET_NOT_FOUND", "edit_note",
                        confirmed("The ladder is oka."), confirmed("The gate is pine."))
    assert client.lists("HEADING_NOT_FOUND", "edit_note", paid("May"), paid("April"))
    assert client.lists("STRING_NOT_FOUND", "edit_note", damp("wett"), damp("dry"))
    assert client.lists("ROW_NOT_FOUND", "edit_note", seen("Tyde"), seen("Storm"))
    for text, value in (("The roof is new.", {"tags": ["done"]}), ("The path is wet.", {"as_of": "2026-03-02"})):
        unit = client.land("add_observation", {"note": "Ladder", "text": text, "category": "fact", **_ALONE})["unit_id"]
        change = {**edit, "action": "edit_observation", "text": text, **value}
        assert client.lists("UNIT_NOT_FOUND", "edit_note",
                            {**change, "observation": _NO_UNIT}, {**change, "observation": unit})


@pytest.mark.parametrize(("code", "place", "wrong", "right", "edit"), [
    ("STRING_NOT_FOUND", "old_text", "wett", "dry", {"action": "replace_text", "new_text": "damp"}),
    ("STRING_NOT_FOUND", "edits", [{"old_text": "wett", "new_text": "damp"}], [{"old_text": "dry", "new_text": "damp"}],
     {"action": "replace_text"}),
    ("HEADING_NOT_FOUND", "heading", "May", "April",
     {"action": "replace_section", "new_text": "Paid 640.", "position": "append"}),
    ("ROW_NOT_FOUND", "row", "Tyde", "Tide", {"action": "fill_row", "take": "Good."}),
    ("SUPERSEDE_TARGET_NOT_FOUND", "span", "The ladder is oka.", "The ladder is oak.",
     {"action": "assess_observation", "verdict": "confirmed", "kind": "claim"}),
    ("UNIT_NOT_FOUND", "observation", _NO_UNIT, None, {"action": "edit_observation", "text": "The roof is new.", "tags": ["done"]}),
], ids=["text", "batch", "heading", "row", "span", "unit"])
def test_a_corrected_place_closes_its_row_by_the_redeem_that_the_refusal_names(
    client: _Client, code: str, place: str, wrong, right, edit: dict,
) -> None:
    """A new edit in another place is another edit, so the refusal leads its reader to the redeem of this one."""
    client.land("create_note", {"title": "Ladder", "content": _PLACES, **_ALONE})
    if right is None:
        right = client.land("add_observation", {
            "note": "Ladder", "text": "The roof is new.", "category": "fact", **_ALONE})["unit_id"]

    error = client.refuse(code, "edit_note", {"note": "Ladder", "why": "checked today", **edit, place: wrong})

    ref, redeem = error["kept"]["ref"], error["kept"]["redeem"]
    assert redeem["tool"] == "manage_memory" and redeem["arguments"]["arguments"]["ref"] == ref
    [(name, slot)] = redeem["arguments"]["arguments"]["overrides"].items()
    assert name == place and "the corrected place" in slot
    named, _fate, _rest = error["message"].partition(write_intake_kept.INPUT_KEPT)
    assert f"To correct `{place}`, fill it into the redeem in `kept` and send that, not a new edit" in named

    again = client.refuse(code, "manage_memory", _redeem(ref, {place: wrong}))
    assert again["kept"] == error["kept"]

    saved = client.land("manage_memory", _redeem(ref, {place: right}))
    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    assert not _open(client.vault, ref)


def test_a_refused_batch_that_is_sent_as_separate_edits_stays_listed(client: _Client) -> None:
    """Each later edit holds a part of the refused save, and none of them holds all of it."""
    outdated = _page(client.mcp)["id"].partition(".")[0] + ".zzzz"
    parts = [{"old_text": "Who drives?", "new_text": "Tamlin drives."},
             {"old_text": "Storm on the way.", "new_text": "The fence is down."}]
    edit = {"note": "Ladder", "action": "replace_text", "why": "it changed"}

    ref = client.refuse("STALE_EDIT", "edit_note", {**edit, "note": outdated, "edits": parts})["kept"]["ref"]
    for part in parts:
        client.land("edit_note", {**edit, **part})

    assert _open(client.vault, ref)


_WET = {"action": "replace_text", "old_text": "dry", "new_text": "damp"}
_LOCKED = {"old_text": "Nothing yet.", "new_text": "The shed is locked."}
_BIRCH = {"action": "supersede_observation", "text": "The ladder is birch.", "category": "claim", "kind": "claim"}
_SURE = {"action": "assess_observation", "verdict": "confirmed", "kind": "claim"}
_BACKED = {"action": "link_observation", "kind": "claim", "links": [{"relation": "supports", "page": _OTHER}]}


@pytest.mark.parametrize(("code", "refused", "leaves_open", "closes"), [
    # The refusal named what the call lacked, and the later call adds it.
    ("MISSING_ARGUMENT", {"action": "replace_text", "new_text": "damp"}, {**_WET, "new_text": "wet"}, _WET),
    ("INVALID_ARGUMENT", _BIRCH, {**_BIRCH, "text": "The ladder is ash.", "span": "The ladder is oak."}, {**_BIRCH, "unit": "oak"}),
    ("INVALID_ARGUMENT", _SURE, {**_SURE, "verdict": "refuted", "unit": "oak"}, {**_SURE, "span": "The ladder is oak."}),
    ("INVALID_ARGUMENT", _BACKED, {**_BACKED, "links": [{"relation": "contradicts", "page": _OTHER}], "unit": "oak"}, {**_BACKED, "unit": "oak"}),
    ("MISSING_ARGUMENT", {"action": "fill_row", "take": "Good."}, {"action": "fill_row", "row": "Storm", "take": "Bad."},
     {"action": "fill_row", "row": "Tide", "take": "Good."}),
    # A pair beside a list is one more edit.
    ("INVALID_ARGUMENT", {**_WET, **_LOCKED, "edits": [{"old_text": "dry", "new_text": "damp"}]}, _WET,
     {"action": "replace_text", "edits": [{"old_text": "dry", "new_text": "damp"}, _LOCKED]}),
    # A value that no single edit takes beside the others leaves its save listed.
    ("INVALID_ARGUMENT", {**_WET, "tags": ["done"]}, _WET, None),
    ("INVALID_ARGUMENT", {"action": "set_tags", "tags": ["done"], "heading": "March"}, {"action": "set_tags", "tags": ["done"]}, None),
    ("INVALID_ARGUMENT", {"action": "set_fields", "fields": {"tags": ["done"], "sources": []}}, {"action": "set_fields", "fields": {"tags": ["done"]}}, None),
    ("INVALID_ARGUMENT", {**_SURE, "unit": "oak", "span": "The gate is pine."}, {**_SURE, "unit": "oak"}, None),
], ids=["half-a-pair", "supersede", "assess", "link", "row", "list-and-pair", "tags-beside-text", "heading-beside-tags",
        "two-fields", "two-claims"])
def test_an_edit_that_its_action_refuses_is_kept_whole(
    client: _Client, code: str, refused: dict, leaves_open: dict, closes: dict | None,
) -> None:
    """Defect: an edit that the tool refused for its action's own fields was not kept at all."""
    # One page for each later edit, because both write the same place.
    for title, later, listed in (("Ladder", leaves_open, True), ("Steps", closes, False)):
        if later is None:
            continue
        client.land("create_note", {"title": title, "content": _PLACES, **_ALONE})
        edit = {"note": title, "why": "checked today", **_ALONE}

        ref = client.refuse(code, "edit_note", {**edit, **refused})["kept"]["ref"]

        assert client.sent(ref) == {**edit, **refused}
        client.land("edit_note", {**edit, **later})
        assert _open(client.vault, ref) is listed, title


def test_a_new_body_for_a_page_named_by_its_title_is_kept_and_lands_by_its_redeem(client: _Client) -> None:
    """Defect: `replace_body` takes the page's id, and a call with the title lost the whole new body."""
    client.land("create_note", {"title": "Ladder", "content": _PLACES, **_ALONE})
    body = _PLACES.replace("dry", "damp")
    call = {"note": "Ladder", "why": "checked today", "action": "replace_body", "body": body, "tags": ["done"], **_ALONE}

    error = client.refuse("MISSING_ARGUMENT", "edit_note", call)

    ref, redeem = error["kept"]["ref"], error["kept"]["redeem"]
    assert client.sent(ref) == call
    assert redeem["arguments"]["arguments"]["overrides"] == {"note": "<the page's current id>"}
    assert "read the page and set `note` to the id that the read gives" in error["message"]
    page = client.land("read_page", {"page": "Ladder"})["id"]
    saved = client.land("manage_memory", _redeem(ref, {"note": page}))
    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    assert not _open(client.vault, ref)
    assert "The shed is damp." in client.land("read_page", {"page": "Ladder"})["content"]


def test_only_the_same_new_body_under_the_page_id_closes_the_refused_one(client: _Client) -> None:
    client.land("create_note", {"title": "Ladder", "content": _PLACES, **_ALONE})
    call = {"note": "Ladder", "why": "checked today", "action": "replace_body", "body": _PLACES.replace("dry", "damp"), **_ALONE}
    ref = client.refuse("MISSING_ARGUMENT", "edit_note", call)["kept"]["ref"]
    page = client.land("read_page", {"page": "Ladder"})["id"]

    other = client.land("edit_note", {**call, "note": page, "body": _PLACES.replace("dry", "wet")})["id"]
    assert _open(client.vault, ref)
    # The page changed after the call was kept, so its redeem writes nothing over that change.
    for stated in (page, other):
        assert client._reply("manage_memory", _redeem(ref, {"note": stated}))["error"]["code"] == "KEPT_SAVE_TARGET_CHANGED"
    assert _open(client.vault, ref)
    client.land("edit_note", {**call, "note": other})
    assert not _open(client.vault, ref)


def test_links_that_a_corrected_edit_leaves_out_keep_the_refused_one_listed(client: _Client) -> None:
    """Defect: the reading of the refused call had no place for its links and dropped them, so an edit without them closed it."""
    client.land("create_note", {"title": "Ladder", "content": _PLACES, **_ALONE})
    statement = client.land("add_observation", {"note": "Ladder", "text": "The roof is new.", "category": "fact", **_ALONE})["unit_id"]
    edit = {"note": "Ladder", "why": "checked today", "action": "edit_observation", "observation": statement, "text": "The roof is old.", **_ALONE}
    linked = {**edit, "links": [{"relation": "supports", "page": _OTHER}]}

    assert client.lists("INVALID_ARGUMENT", "edit_note", {**linked, **_UNKNOWN}, edit)


@pytest.mark.parametrize(("lost", "still_open"), [
    ({"heading_text": "The rent is 640."}, True), ({"colour": "green"}, False), ({"tags": ["done"]}, True),
], ids=["text", "word", "field-of-another-tool"])
def test_a_value_under_a_name_that_the_tool_does_not_have(client: _Client, lost: dict, still_open: bool) -> None:
    """Defect: the later save closed the row, although a text that its call held under a wrong name stood nowhere."""
    recap = {"subject": "The house", "summary": "The house is old.", "decided": ["Paint it in spring."]}

    assert client.lists("INVALID_ARGUMENT", "save_episode", {**recap, **lost}, recap) is still_open


def test_evidence_without_a_name_is_kept_and_lands_by_its_redeem(client: _Client) -> None:
    """Defect: `save_evidence` refused a text without a name and lost it, because two commands fitted the call."""
    call = {"scope": "House", "category": "log", "text": "The pier fee is 12."}

    ref = client.refuse("INVALID_ARGUMENT", "save_evidence", call)["kept"]["ref"]

    assert client.sent(ref) == call
    client.land("save_evidence", {**call, "name": "other.txt", "text": "The pier fee is 40."})
    assert _open(client.vault, ref)
    client.land("manage_memory", _redeem(ref, {"name": "fee.txt"}))
    assert not _open(client.vault, ref)


def test_a_refused_create_whose_target_takes_one_save_keeps_what_it_said(client: _Client, source_schema) -> None:
    """Defect: the target alone closed an entity, a successor, a collection, a correction and a recap of a named
    episode, whatever the later save said."""
    def entity(**more) -> dict:
        return {"operation": "connections.create_entity",
                "arguments": {"entity_type": "person", "name": "Tamlin Reed", **more}}

    assert client.lists("ENTITY_FACET_UNDECLARED", "manage_memory",
                        entity(summary="Repairs boats and has the spare key.", facets={"affiliation": "North yard"}),
                        entity(summary="A neighbour."))

    def ledger(**more) -> dict:
        return {"operation": "records.create", "arguments": {
            "scaffold": True, "manifest_path": LEDGER_COLLECTION_PATH, "why": "it lists them", **more}}

    # The later manifest corrects the version and leaves out a field.
    unknown = LEDGER_MANIFEST_TEXT.replace("collection_version: 1", "collection_version: one")
    another = LEDGER_MANIFEST_TEXT.replace("    word_count:\n      type: integer\n", "")
    assert LEDGER_MANIFEST_TEXT not in (unknown, another)
    assert client.lists("UNSUPPORTED_COLLECTION_VERSION", "manage_memory",
                        ledger(manifest_text=unknown), ledger(manifest_text=another))

    # The page of an episode keeps the classes that its first recap gave it.
    recap = {"subject": "The gate", "decided": ["Oil it in spring."], "sensitivity": ["health"]}
    episode = client.land("save_episode", {**recap, "summary": "We looked at the gate."})["episode"]
    fixed = {**recap, "episode": episode, "summary": "We fixed the gate."}
    refused = {**fixed, "sensitivity": ["no such class"]}
    assert client.lists("SENSITIVITY_CLASS_UNKNOWN", "save_episode", refused,
                        {**fixed, "summary": "We painted the gate."})
    assert not client.lists("SENSITIVITY_CLASS_UNKNOWN", "save_episode", refused, fixed)

    talk = add.add(client.vault, source_schema, source_type="session", title="Harbour talk",
                   content="The talk began at five.")
    text = (client.vault / talk.path).read_text(encoding="utf-8")

    def correction(content: str, expected_hash: str) -> dict:
        return {"title": "Harbour talk", "source_kind": "session", "content": content, "options": {"correction": {
            "supersedes": talk.ref, "reason": "The time was wrong.", "expected_hash": expected_hash}}}

    assert client.lists("SOURCE_CORRECTION_STALE", "save_source", correction("The talk began at six.", "0" * 64),
                        correction("The talk began at noon.", vault_module.content_hash(text)))


def test_a_refused_successor_closes_with_its_own_text_and_not_with_another_one(client: _Client) -> None:
    """Defect: a page is replaced once, so any later successor closed a refused one, whose text stood nowhere."""
    def successor(title: str, *lines: str) -> dict:
        return {"note": title, "title": title, "why": "it changed", "content": "\n\n".join((f"# {title}", *lines)), **_ALONE}

    for title in ("Shed", "Barn"):
        client.land("create_note", {
            "title": title, "content": f"# {title}\n\n## Observations\n\n- [fact] The {title} is dry.\n", **_ALONE})
    code, roof = "MISSING_SEMANTIC_UNIT", "Oda rebuilt the roof."
    door = successor("Shed", "## Observations", "- [fact] The door is green.")
    assert client.lists(code, "supersede_note", successor("Shed", roof), door)
    labelled = successor("Barn", "## Observations", f"- [fact] {roof}")
    assert not client.lists(code, "supersede_note", successor("Barn", roof), labelled)


def test_a_refused_list_may_correct_one_entry_and_not_lose_or_replace_another(client: _Client) -> None:
    """Defect: a list that was refused for one entry closed when that entry was left out, or when every entry differed."""
    _page(client.mcp)
    for title, text in (("Receipt", "Paid 40 at the kiosk."), ("Ticket", "One seat on the noon ferry.")):
        client.land("save_source", {"title": title, "content": text, "why": "keep it", "source_kind": "receipt"})
    lent, old, oak = ({"note": "Ladder", "text": text, "category": "fact", **_ALONE}
                      for text in ("The ladder is lent.", "The ladder is steep.", "The ladder is oak."))
    code, tags = "INVALID_SEMANTIC_TAG", ["tool", "lent to Tamlin"]
    assert client.lists(code, "add_observation", {**lent, "tags": tags}, {**lent, "tags": ["tool"]})
    assert client.lists(code, "add_observation", {**old, "tags": tags}, {**old, "tags": ["blue", "lent-to-tamlin"]})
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
    call = {"action": "update", "changes": {"seller": "Oda"}, "why": "it changed"}
    custody = commands.save_custody(_command("record_memory"), call)
    kept, [name] = {**call, **beside}, beside
    another = {**call, name: {"seller": "Shops"} if name == "references" else "another"}

    def carried(landed: dict, *refused: str) -> bool:
        return write_intake_carried.carries(custody, landed, custody, kept, frozenset(refused))

    # The collection stores why a row changed, so another reason is another value too.
    assert carried(kept) and not any(map(carried, (call, another, {**kept, "why": "it was sold"})))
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


@pytest.mark.parametrize(("field", "value", "listed"), [
    ("price_gbp", 900, False), ("price_limit_gbp", 900, True), ("price_gbp_limit", 900, True),
    ("price_in_gbp", 900, True), ("price_gbp", {"value": 900, "unit": "kg"}, True),
], ids=["same", "limit", "limit-after", "word-between", "another-unit"])
def test_a_measured_value_lands_as_a_number_in_a_field_that_adds_only_its_unit(
    client: _Client, field: str, value, listed: bool,
) -> None:
    """Defect: a limit in the refused unit closed a refused price, because its field's name held the unit too. So did
    the same number in another unit."""
    add = {**_TOOLS, "new_collection": {"natural_key": ["tool", "bought"]}}
    assert client.lists("UNIT_UNKNOWN", "add_record", {**add, "item": {**_LATHE, "price": {"value": 900, "unit": "GBP"}}},
                        {**add, "item": {**_LATHE, field: value}}) is listed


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
