"""The `follow_up` manifest declaration: which fields name who acts on a row and until when it is put off."""

from pathlib import Path

import jsonschema
import pytest
import yaml
from test_agenda import VISITS, VISITS_PATH, dated_plan, plan, visits
from test_agenda import vault as vault  # noqa: F401 - the agenda's store fixture
from test_collection_store_writer import CID
from test_collection_store_writer import manifest_path as plan_path
from test_collection_store_writer import manifest_text as plan_text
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
    ("{deferred_until: snooze_until}", "follow_up.owner is required: name the field that holds who acts on a row, "
                                       "or set vault_owner_default: true"),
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


def planned(follow_up: str, fields: str = "    who: {type: enum, enum: [me, team]}\n") -> collections.CollectionManifest:
    """A plan manifest that carries one `follow_up` declaration, parsed as a reader parses it."""
    text = plan_text("planning").replace("    area: {type: string}\n", "    area: {type: string}\n" + fields).replace(
        "lifecycle: active\n", f"lifecycle: active\nfollow_up: {follow_up}\n", 1)
    return collections.parse_manifest_bytes(Path("/vault"), Path("/vault") / plan_path("planning"), text.encode())


def published(follow_up: str) -> list[str]:
    """The published manifest schema's errors for this `follow_up`, so a client that validates first sees them."""
    schema = collections.manifest_authoring_contract()["json_schema"]["properties"]["follow_up"]
    return [error.message for error in jsonschema.Draft202012Validator(schema).iter_errors(yaml.safe_load(follow_up))]


@pytest.mark.parametrize(("follow_up", "expected"), [
    ("{owner: who, vault_owner: [me]}", collections.FollowUpDeclaration("who", vault_owner=("me",))),
    ("{vault_owner_default: true}", collections.FollowUpDeclaration(None, vault_owner_default=True)),
    ("{vault_owner: []}", collections.FollowUpDeclaration(None, vault_owner=())),
], ids=["listed-owner", "default-with-no-owner-field", "none-is-the-owners"])
def test_a_plan_says_which_owner_values_are_the_vault_owner(follow_up, expected):
    """A plan with no owner field must still say its items are the owner's, or recall could never list them."""
    parsed = planned(follow_up)
    collections.require_valid_follow_up(parsed)
    assert parsed.follow_up == expected
    assert published(follow_up) == []


@pytest.mark.parametrize(("follow_up", "fragment"), [
    ("{owner: who, vault_owner: [boss]}", "vault_owner lists boss, which is not a choice of who"),
    ("{owner: who, vault_owner: [me, me]}", "vault_owner names a value twice"),
    ("{owner: who, vault_owner: [me, '']}", "vault_owner must be a list of at most 32 owner values"),
    ("{owner: who, vault_owner: [" + "m" * 201 + "]}", "each of 1 to 200 characters"),
    ("{owner: who, vault_owner: me}", "vault_owner must be a list of at most 32 owner values"),
    ("{vault_owner_default: true, vault_owner: [me]}", "vault_owner needs follow_up.owner"),
    ("{owner: who, vault_owner_default: 'yes'}", "vault_owner_default must be true or false"),
    ("{vault_owner: [], vault_owner_default: true}", "vault_owner_default contradicts vault_owner: []"),
    ("{vault_owner_default: false}", "follow_up.owner is required"),
], ids=["unknown-choice", "twice", "empty-value", "too-long", "not-a-list", "list-without-owner", "not-boolean",
        "contradiction", "nothing-says-whose"])
def test_an_owner_list_that_cannot_match_a_row_is_refused_naming_the_fix(follow_up, fragment):
    """A list value no row can hold, or two keys that disagree, would silently hide the owner's agreed items."""
    with pytest.raises(collections.CollectionError) as refused:
        collections.require_valid_follow_up(planned(follow_up))
    assert refused.value.code == "INVALID_COLLECTION_FOLLOW_UP"
    assert fragment in str(refused.value)


def test_a_long_owner_list_is_refused():
    values = ", ".join(f"p{number}" for number in range(33))
    parsed = planned(f"{{owner: who, vault_owner: [{values}]}}", fields="    who: {type: string}\n")
    with pytest.raises(collections.CollectionError, match="at most 32 owner values"):
        collections.require_valid_follow_up(parsed)
    assert published(f"{{owner: who, vault_owner: [{values}]}}") != []


def test_a_records_collection_keeps_no_follow_up_of_the_owner(vault):  # noqa: F811
    """A Records row is never on the owner's to-do list; accepting the keys there would promise a reminder."""
    _root, writer = vault
    stored = writer.inspect_collection(VISITS)
    declared = visits().replace("lifecycle: active\n", "lifecycle: active\nfollow_up: {owner: phase, "
                                "vault_owner_default: true}\n", 1)

    with pytest.raises(collections.CollectionError, match="keep the owner's follow-up in a plan item"):
        writer.revise_collection(VISITS, manifest_text=declared, why="remind me", **stored["lifecycle_guards"])
    assert writer.inspect_collection(VISITS) == stored

    other = declared.replace(VISITS, "5e7a0000-0000-4000-8000-000000000002")
    with pytest.raises(collections.CollectionError, match="keep the owner's follow-up in a plan item"):
        writer.create_collection(VISITS_PATH.replace("Visits", "Trips"), other, why="trips", scaffold=False)
