"""The `follow_up` manifest declaration: which fields name who acts on a row and until when it is put off."""

import pytest
from test_agenda import dated_plan, plan
from test_agenda import vault as vault  # noqa: F401 - the agenda's store fixture
from test_collection_store_writer import CID
from test_dated_declaration import FIELDS, parse

from evermatter import structured_collections as collections

OWNED = FIELDS + "    assignee: {type: string}\n    snooze_until: {type: date}\n    contact: {type: link}\n"


def declared(follow_up: str, **options):
    return lambda tmp_path: parse(tmp_path, f"follow_up: {follow_up}\n", fields=OWNED, **options)


def test_a_declaration_names_its_owner_deferral_and_note(tmp_path):
    parsed = declared("{owner: assignee, deferred_until: snooze_until, deferral_note: note}")(tmp_path)
    collections.require_valid_follow_up(parsed)
    assert parsed.follow_up == collections.FollowUpDeclaration("assignee", "snooze_until", "note")
    assert declared("{owner: phase}")(tmp_path).follow_up == collections.FollowUpDeclaration("phase")


@pytest.mark.parametrize(("follow_up", "fragment"), [
    ("{owner: pay_by}", "owner names the date field pay_by; it must name a declared enum or string field"),
    ("{owner: contact}", "owner names the link field contact"),
    ("{owner: assignee, deferral_note: note}", "deferral_note needs follow_up.deferred_until"),
    ("{owner: assignee, deferred_until: note}", "deferred_until names the string field note"),
    ("{deferred_until: snooze_until}", "follow_up.owner is required"),
    ("{owner: missing}", "owner names no declared field"),
    ("{owner: assignee, who: title}", "follow_up has unknown key who"),
], ids=["date-owner", "link-owner", "note-without-date", "string-deferral", "no-owner", "undeclared", "unknown-key"])
def test_a_malformed_declaration_is_refused_naming_what_to_change(tmp_path, follow_up, fragment):
    """A reader that took a date or a link as the owner would serve a value nobody can act on."""
    parsed = declared(follow_up)(tmp_path)
    assert parsed.follow_up is None and parsed.collection_id  # a reader still reads the collection
    with pytest.raises(collections.CollectionError) as refused:
        collections.require_valid_follow_up(parsed)
    assert refused.value.code == "INVALID_COLLECTION_FOLLOW_UP"
    assert fragment in str(refused.value)


def test_a_derived_collection_cannot_declare_a_follow_up(tmp_path):
    parsed = declared("{owner: assignee}", derived=True)(tmp_path)
    with pytest.raises(collections.CollectionError, match="derived collection"):
        collections.require_valid_follow_up(parsed)


def owned_plan(follow_up: str) -> str:
    return dated_plan().replace("    deadline: {type: date}\n",
                                "    deadline: {type: date}\n    assignee: {type: string}\n").replace(
        "lifecycle: active\n", f"lifecycle: active\nfollow_up: {follow_up}\n", 1)


def test_an_existing_plan_gains_a_declaration_without_a_row_rewrite(vault):  # noqa: F811
    """An owner field that only a data rewrite could add would make every existing plan pay for it."""
    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-10")
    rows = "SELECT item_key,row_version,updated_txn FROM items WHERE collection_id=?"
    before = writer.connection.execute(rows, (CID,)).fetchall()
    guards = writer.inspect_collection(CID)["lifecycle_guards"]

    with pytest.raises(collections.CollectionError) as refused:
        writer.revise_collection(CID, manifest_text=dated_plan().replace(
            "lifecycle: active\n", "lifecycle: active\nfollow_up: {owner: assignee}\n", 1),
            why="name who acts", **guards)
    assert refused.value.code == "INVALID_COLLECTION_FOLLOW_UP"
    assert writer.inspect_collection(CID)["lifecycle_guards"] == guards

    writer.revise_collection(CID, manifest_text=owned_plan("{owner: assignee}"), why="name who acts", **guards)

    assert writer.connection.execute(rows, (CID,)).fetchall() == before
    assert writer.inspect_collection(CID)["lifecycle_guards"] != guards


def test_a_create_refuses_an_invalid_declaration(vault):  # noqa: F811
    root, writer = vault
    text = owned_plan("{owner: assignee, deferral_note: assignee}").replace(CID, "0f0f0000-0000-4000-8000-000000000001")
    with pytest.raises(collections.CollectionError) as refused:
        writer.create_collection("Knowledge Base/Planning/Other/_collection.md", text, why="plan", scaffold=False)
    assert refused.value.code == "INVALID_COLLECTION_FOLLOW_UP"
