"""An additive schema change follows `proactive_capture`: `new_fields` adds fields and writes the row in one call.

Adding a field to a Records collection used to be a confirmed `revise`, so a silent agent put a later fact into a
field that held something else. Under silent capture the server now adds the fields that the call names, typed from
the row's values, and says so in the same reply. Everything else about the schema stays a confirmed `revise`.
"""

from __future__ import annotations

import json

import pytest
import yaml
from test_automatic_collection import WHY, file_create, records_manifest
from test_automatic_collection import file_vault as file_vault  # noqa: F401 - the fixture, by name
from test_automatic_collection import (
    silent_capture as silent_capture,  # noqa: F401 - autouse: capture is silent
)
from test_collection_store_s1_gate import A_PATH
from test_collection_store_service import _retitle
from test_collection_store_service import call as served_call
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_collection_store_writer import CID, manifest_path
from test_planning_mutation import _manifest as planning_manifest
from test_single_purpose_tools_mcp import _call, _session
from test_single_purpose_tools_mcp import build as build  # noqa: F401 - the fixture, by name

from evermatter import automatic_collection, commands, envelope, structured_collections
from evermatter.cli_ops import OpError
from evermatter.plan_memory import plan_memory

# One outside claim that arrives after the collection exists, and a dated observation of it.
CLAIM = {"title": "second", "outside_claim": "the maker says 40 g", "checked_on": "2026-11-21"}


def declared(vault, collection="Ledger") -> dict[str, str]:
    """The fields the collection's manifest declares now, with their types."""
    path = vault / f"Knowledge Base/Records/{collection}/_collection.md"
    return {
        name: spec.type
        for name, spec in structured_collections.parse_manifest_bytes(vault, path, path.read_bytes()).schema.fields.items()
    }


def manifest_hash(root, collection) -> str:
    """The version of a served collection's manifest: it moves with every revision."""
    return served_call(root, "record_memory", action="inspect", collection=collection)["lifecycle_guards"][
        "expected_manifest_hash"
    ]


def rows(vault, collection="Ledger") -> list[dict]:
    return commands.op_record_memory(vault, "query", collection=collection).get("rows", [])


FIRST_ROW = {"collection": "Ledger", "item": {"title": "first"}, "why": WHY, "new_collection": {"natural_key": ["title"]}}


def add_record(build, *calls):
    """The first row's call, which creates `Ledger` with a `title` field, then each of `calls`, over MCP in one session."""

    async def scenario(client):
        await _call(client, "add_record", FIRST_ROW)
        return [await _call(client, "add_record", {"collection": "Ledger", "item": CLAIM, "why": WHY, **call}) for call in calls]

    return _session(build(), scenario)


def append(vault, **arguments):
    return commands.op_record_memory(
        vault, "append", collection=arguments.pop("collection", "Ledger"), item=arguments.pop("item", CLAIM),
        why=WHY, **arguments,
    )


def test_silent_capture_adds_the_fields_and_writes_the_row_on_a_file_vault(file_vault):
    file_create(file_vault, "Ledger")
    commands.op_record_memory(file_vault, "append", collection="Ledger", item={"title": "first"}, why=WHY)

    receipt = append(file_vault, new_fields=["outside_claim", "checked_on"])

    assert receipt["operation"] == "append" and receipt["automatic"] is True
    assert receipt["added_fields"] == {"outside_claim": "string", "checked_on": "date"}
    assert declared(file_vault) == {"title": "string", "f1": "string", "outside_claim": "string", "checked_on": "date"}
    by_title = {row["title"]: row for row in rows(file_vault)}
    assert by_title["second"]["outside_claim"] == "the maker says 40 g"
    assert by_title["first"].get("outside_claim") is None


@pytest.mark.parametrize("selector", [CID, "Work"], ids=["by id", "by title"])
def test_silent_capture_adds_the_field_and_writes_the_row_on_a_served_store_vault(service, selector):
    # The vault's file collection shares the store collection's title until it is retitled, and a title must name one.
    _retitle(service.root, A_PATH, "Notebook")

    receipt = served_call(
        service.root, "record_memory", action="append", collection=selector,
        item={"title": "second", "outside_claim": "the maker says 40 g"}, why=WHY, new_fields=["outside_claim"],
    )

    stored = served_call(service.root, "record_memory", action="query", collection=CID)["rows"]
    assert receipt["operation"] == "append" and receipt["automatic"] is True
    assert receipt["added_fields"] == {"outside_claim": "string"}
    assert {row["title"]: row.get("outside_claim") for row in stored} == {
        "Canonical": None, "second": "the maker says 40 g",
    }


@pytest.mark.parametrize("level", ["advisory", "off"])
def test_a_capture_that_is_not_silent_refuses_the_new_field_and_returns_the_proposal(file_vault, level):
    file_create(file_vault, "Ledger")
    envelope.set_disposition("proactive_capture", level)

    with pytest.raises(OpError) as refused:
        append(file_vault, new_fields=["outside_claim", "checked_on"])

    error = refused.value.as_public_dict()
    assert error["code"] == "AUTOMATIC_FIELDS_REFUSED"
    assert error["bound"] == "proactive_capture" and error["disposition"] == level
    assert error["message"].split("; ")[-1] == (
        "add it with a confirmed `revise` of the collection only if the user asked for it" if level == "off"
        else "propose the field to the user, and add it with a confirmed `revise` of the collection after they confirm"
    )
    assert error["proposal"] == {"collection": "Ledger", "add_fields": {"outside_claim": "string", "checked_on": "date"}}
    assert declared(file_vault) == {"title": "string", "f1": "string"} and rows(file_vault) == []
    # What the owner confirms is the revise the refusal carries; the row then fits the collection.
    commands.op_record_memory(file_vault, **{**error["retry_call"]})
    assert append(file_vault)["operation"] == "append"
    assert "outside_claim" in declared(file_vault)


def test_a_label_written_as_a_list_in_the_row_is_kept_by_the_retry_that_the_refusal_carries(build, vault):
    """The refusal offered no retry for a list, so the only way on was to save the row without its label."""
    row = {"item": {"title": "second", "sensitivity": ["health"]}}
    refusal, = add_record(build, row)
    retried, = add_record(build, {**row, **refusal["error"]["retry"]["arguments"]})

    assert refusal["error"]["code"] == "SCHEMA_UNKNOWN_FIELD"
    assert retried["operation"] == "append" and retried["sensitivity"]["classes"] == ["health"]
    assert {row["title"]: row.get("sensitivity") for row in rows(vault)} == {"first": None, "second": ["health"]}


LABELLED = {"item": {"title": "second"}, "sensitivity": ["health"]}


def leaf_of(**wire) -> dict:
    """The grouped call that `add_record` makes of `wire`."""
    from evermatter import public_surface, public_tools

    command, leaf = public_tools.TOOLS["add_record"].translate({"why": WHY, **wire}, public_surface._CONTEXT)  # noqa: SLF001
    assert command == "record_memory"
    return {name: value for name, value in leaf.items() if value is not None}


def test_the_tools_own_label_is_saved_at_the_first_call_on_a_collection_without_the_field(build, vault):
    """Defect: `add_record` takes `sensitivity` itself, then refused the row because the collection had no such field."""
    first, second, both = add_record(
        build, LABELLED, {**LABELLED, "item": {"title": "third"}},
        {"item": {"title": "fourth", "colour": "red"}, "sensitivity": ["health"], "options": {"new_fields": ["colour"]}})

    assert first["operation"] == "append" and first["sensitivity"]["classes"] == ["health"]
    assert list(first["added_fields"]) == ["sensitivity"]
    # The second row finds the field, so it adds nothing; the caller's own new field joins the label's.
    assert second["operation"] == "append" and "added_fields" not in second
    assert both["added_fields"] == {"colour": "string"}
    assert {row["title"]: row.get("sensitivity") for row in rows(vault)} == {
        "first": None, "second": ["health"], "third": ["health"], "fourth": ["health"]}


def test_the_tools_own_label_is_saved_at_the_first_call_on_a_served_store(service):
    receipt = served_call(service.root, "record_memory", **leaf_of(collection=CID, **LABELLED))

    assert receipt["operation"] == "append" and list(receipt["added_fields"]) == ["sensitivity"]
    stored = served_call(service.root, "record_memory", action="query", collection=CID)["rows"]
    assert {row["title"]: row.get("sensitivity") for row in stored}["second"] == ["health"]


def test_a_label_that_the_registry_does_not_hold_saves_neither_row_nor_field(build, vault):
    refusal, = add_record(build, {**LABELLED, "sensitivity": ["passport-ish"]})

    assert refusal["error"]["code"] == "SENSITIVITY_CLASS_UNKNOWN" and "health" in refusal["error"]["message"]
    assert "sensitivity" not in declared(vault) and [row["title"] for row in rows(vault)] == ["first"]


@pytest.mark.parametrize("column", ["string", "number"])
def test_a_label_never_overwrites_a_collections_own_sensitivity_column(file_vault, column):
    text = records_manifest("Ledger").replace("    f1: {type: string}\n", f"    sensitivity: {{type: {column}}}\n")
    commands.op_record_memory(file_vault, "create", manifest_path=manifest_path().replace("Work", "Ledger"),
                              manifest_text=text, why=WHY)

    with pytest.raises(OpError) as refused:
        commands.op_record_memory(file_vault, **leaf_of(collection="Ledger", **LABELLED))

    assert "sensitivity" in refused.value.message
    assert declared(file_vault)["sensitivity"] == column and rows(file_vault) == []


def test_a_text_that_the_row_holds_beside_the_tools_own_label_is_judged_and_never_dropped():
    leaf = leaf_of(collection="Ledger", item={"title": "film", "sensitivity": "ISO 400"}, sensitivity=["health"])

    assert leaf["item"]["sensitivity"] == ["ISO 400", "health"]


@pytest.mark.parametrize("level", ["advisory", "off"])
def test_a_label_under_a_capture_that_is_not_silent_is_refused_with_the_row_kept_and_the_field_proposed(
        file_vault, level):
    """The server may not add a field there, so the row waits, and nothing tells the agent to leave the label out."""
    file_create(file_vault, "Ledger")
    envelope.set_disposition("proactive_capture", level)

    with pytest.raises(OpError) as refused:
        commands.op_record_memory(file_vault, **leaf_of(collection="Ledger", **LABELLED))

    error = refused.value.as_public_dict()
    assert error["code"] == "SCHEMA_UNKNOWN_FIELD" and list(error["proposal"]["add_fields"]) == ["sensitivity"]
    assert "without the new fields" not in error["message"]
    assert rows(file_vault) == [] and "sensitivity" not in declared(file_vault)
    # What the owner confirms is the revise that the refusal carries; the held row then lands with its label.
    commands.op_record_memory(file_vault, **error["retry_call"])
    append(file_vault, item={}, held=error["held"]["held_id"])
    assert [row["sensitivity"] for row in rows(file_vault)] == [["health"]]


def test_a_labelled_row_after_a_crash_between_the_field_and_the_row_lands_once(file_vault, monkeypatch):
    """A file collection commits the field first, so the call sent again must find it and add only the row."""
    from evermatter import record_memory, records

    file_create(file_vault, "Ledger")
    call = leaf_of(collection="Ledger", **LABELLED)
    with monkeypatch.context() as crash:
        def stopped(*_args, **_kwargs):
            raise OSError("the process stopped")

        crash.setattr(records, "append_record", stopped)
        with pytest.raises(OSError, match="the process stopped"):
            record_memory.record_memory(file_vault, **call)
    assert "sensitivity" in declared(file_vault) and rows(file_vault) == []

    receipt = commands.op_record_memory(file_vault, **call)

    assert "added_fields" not in receipt
    assert [(row["title"], row["sensitivity"]) for row in rows(file_vault)] == [("second", ["health"])]


def test_two_labelled_rows_at_once_both_land_in_a_served_collection_without_the_field(service):
    from concurrent.futures import ThreadPoolExecutor

    calls = [leaf_of(collection=CID, item={"title": title}, sensitivity=["health"]) for title in ("second", "third")]
    with ThreadPoolExecutor(2) as pool:
        receipts = list(pool.map(lambda call: served_call(service.root, "record_memory", **call), calls))

    assert [receipt["operation"] for receipt in receipts] == ["append", "append"]
    stored = served_call(service.root, "record_memory", action="query", collection=CID)["rows"]
    assert {row["title"]: row.get("sensitivity") for row in stored} == {
        "Canonical": None, "second": ["health"], "third": ["health"]}


@pytest.mark.parametrize("resumed", [False, True], ids=["with its row", "from the held row"])
def test_a_label_written_as_one_string_is_kept_as_a_class_in_an_added_field(build, vault, resumed):
    """Defect: the string declared a text field, so the row carried no class."""
    row = {"item": {"title": "second", "sensitivity": "Health"}}
    refusal, = add_record(build, row)
    retry = refusal["error"]["retry"]["arguments"]
    kept, = add_record(build, {**({} if resumed else row), **retry, **({"item": {}} if resumed else {})})
    # A repeat of the call, whose field is declared by now, stores the same class.
    third, = add_record(build, {"item": {"title": "third", "sensitivity": "health"},
                                 "options": {"new_fields": ["sensitivity"]}})

    assert kept["sensitivity"]["classes"] == third["sensitivity"]["classes"] == ["health"]
    assert {row["title"]: row.get("sensitivity") for row in rows(vault)} == {
        "first": None, "second": ["health"], "third": ["health"]}


def test_a_new_label_that_the_registry_does_not_hold_adds_no_field(file_vault):
    file_create(file_vault, "Ledger")

    with pytest.raises(OpError) as refused:
        append(file_vault, item={"title": "second", "sensitivity": "passport-ish"}, new_fields=["sensitivity"])

    advice = "give the column another name"
    assert refused.value.details["field"] == "sensitivity" and "health" in refused.value.message
    assert advice in refused.value.message
    assert "sensitivity" not in declared(file_vault) and rows(file_vault) == []

    # Once the collection has the field, the column's name is settled and the refusal speaks of the class alone.
    append(file_vault, item={"title": "second", "sensitivity": "health"}, new_fields=["sensitivity"])
    with pytest.raises(OpError) as later:
        append(file_vault, item={"title": "third", "sensitivity": "passport-ish"})
    assert later.value.code == refused.value.code and advice not in later.value.message


@pytest.mark.parametrize("declaring", [
    {"collection": "Ledger", "new_collection": {"natural_key": ["title"]}},
    {"collection": CID, "new_fields": ["sensitivity"]},
], ids=["new collection", "new field"])
def test_a_column_named_sensitivity_that_is_no_label_is_told_to_take_another_name_on_a_served_vault(service, declaring):
    with pytest.raises(OpError) as refused:
        served_call(service.root, "record_memory", action="append", why=WHY,
                    item={"title": "second", "sensitivity": "high"}, **declaring)

    assert refused.value.code == "SENSITIVITY_CLASS_UNKNOWN"
    assert "if the value is no privacy label, give the column another name" in refused.value.message


def test_an_effective_time_that_the_row_does_not_hold_adds_no_field_on_a_file_vault(file_vault):
    """Defect: the row was refused, but the collection had the new field by then."""
    file_create(file_vault, "Ledger")
    row = {"title": "second", "checked_on": "2026-03-01"}

    with pytest.raises(OpError) as refused:
        append(file_vault, item=row, new_fields=["checked_on"], effective_at="2026-03-02")
    assert refused.value.code == "TIMELINE_UNAVAILABLE"
    assert "checked_on" not in declared(file_vault) and rows(file_vault) == []

    receipt = append(file_vault, item=row, new_fields=["checked_on"], effective_at="2026-03-01")
    assert receipt["added_fields"] == {"checked_on": "date"}
    assert [row["checked_on"] for row in rows(file_vault)] == ["2026-03-01"]


def test_a_collections_own_text_column_named_sensitivity_keeps_its_text(file_vault):
    text = records_manifest("Ledger").replace("    f1: {type: string}\n", "    sensitivity: {type: string}\n")
    commands.op_record_memory(file_vault, "create", manifest_path=manifest_path().replace("Work", "Ledger"),
                              manifest_text=text, why=WHY)

    append(file_vault, item={"title": "film", "sensitivity": "ISO 400"})

    assert [row["sensitivity"] for row in rows(file_vault)] == ["ISO 400"]


def test_an_undeclared_field_is_refused_with_the_call_that_adds_it_under_silent_capture(build, vault):
    refusal, = add_record(build, {})
    retry = refusal["error"]["retry"]["arguments"]
    retried, = add_record(build, retry)
    inspected = commands.op_record_memory(vault, "inspect", collection="Ledger")["coverage"]

    assert refusal["error"]["code"] == "SCHEMA_UNKNOWN_FIELD"
    assert sorted(retry["options"]["new_fields"]) == ["checked_on", "outside_claim"] and "held" in retry
    assert retried["operation"] == "append" and retried["added_fields"] == {"outside_claim": "string", "checked_on": "date"}
    # The retry resumed the held candidate, so no stale candidate of the written row is left behind.
    assert inspected["held"] == 0


def test_an_undeclared_field_under_advisory_capture_is_refused_with_the_confirmed_revise_and_no_new_fields_retry(build):
    async def scenario(client):
        await _call(client, "add_record", FIRST_ROW)
        envelope.set_disposition("proactive_capture", "advisory")
        return await _call(client, "add_record", {"collection": "Ledger", "item": CLAIM, "why": WHY})

    refusal = _session(build(), scenario)["error"]

    assert refusal["code"] == "SCHEMA_UNKNOWN_FIELD" and "new_fields" not in str(refusal["retry"])
    # The retry is the owner's confirmed revise, ready with its guards, and the message tells the agent to ask first.
    assert refusal["retry"]["tool"] == "manage_memory" and "outside_claim" in refusal["retry"]["arguments"]["arguments"]["manifest_text"]
    assert "outside_claim" in refusal["message"] and "confirm" in refusal["message"]


def test_an_unknown_field_next_to_another_refusal_carries_no_new_fields_retry(build):
    # A boolean has no exact text form, so the title stays refused beside the unknown field.
    refusal, = add_record(build, {"item": {**CLAIM, "title": True}})

    assert "new_fields" not in str(refusal["error"].get("retry"))


def test_an_automatic_collection_at_the_field_bound_refuses_one_more_field(file_vault):
    # The last field within the bound is the last one a silent capture adds to a collection the agent made; one more is the owner's revise.
    commands.op_record_memory(
        file_vault, "create", manifest_path=manifest_path().replace("Work", "Ledger"), why=WHY, automatic=True,
        manifest_text=records_manifest("Ledger", fields=automatic_collection.MAX_FIELDS - 1),
    )
    assert append(file_vault, item={"title": "at the bound", "last": "x"}, new_fields=["last"])["added_fields"] == {
        "last": "string"
    }

    with pytest.raises(OpError) as refused:
        append(file_vault, item={"title": "past the bound", "one_more": "x"}, new_fields=["one_more"])

    error = refused.value.as_public_dict()
    assert error["code"] == "AUTOMATIC_FIELDS_REFUSED" and error["bound"] == "fields"
    assert error["maximum"] == automatic_collection.MAX_FIELDS
    assert "one_more" not in declared(file_vault)
    assert "past the bound" not in {row["title"] for row in rows(file_vault)}
    # The refusal says how the row can still land now, so a correction it carried is not lost.
    assert "save the rest of the row now without the new fields" in error["message"]


def test_a_guessed_field_beside_imported_ones_counts_against_the_bound(file_vault):
    """Three fields that a saved import fills do not count: the guess that reaches the bound is added, the next refused."""
    names = ["title", *(f"f{n}" for n in range(1, automatic_collection.MAX_FIELDS + 2))]
    mapping = {"format": "csv", "mapping": {"fields": {name: name for name in names[-3:]}}}
    commands.op_record_memory(
        file_vault, "create", manifest_path=manifest_path().replace("Work", "Ledger"), why=WHY, automatic=True,
        manifest_text=records_manifest("Ledger", fields=automatic_collection.MAX_FIELDS + 2).replace(
            "\n---\n", f"\nimports: {json.dumps({'export': mapping})}\n---\n", 1),
    )

    assert append(file_vault, item={"title": "one", "guess": "x"}, new_fields=["guess"])["added_fields"] == {"guess": "string"}
    with pytest.raises(OpError) as refused:
        append(file_vault, item={"title": "two", "another": "x"}, new_fields=["another"])

    assert refused.value.as_public_dict()["fields"] == automatic_collection.MAX_FIELDS + 1


def wide_ledger(vault, **flags):
    """`Ledger` with exactly `MAX_FIELDS` item fields, created on a file vault by `flags`."""
    return commands.op_record_memory(
        vault, "create", manifest_path=manifest_path().replace("Work", "Ledger"),
        manifest_text=records_manifest("Ledger", fields=automatic_collection.MAX_FIELDS), why=WHY, **flags,
    )


def test_a_collection_the_owner_made_takes_a_field_past_the_bound_under_silent_capture(file_vault):
    wide_ledger(file_vault)
    assert len(declared(file_vault)) == automatic_collection.MAX_FIELDS

    receipt = append(file_vault, new_fields=["outside_claim", "checked_on"])

    assert receipt["automatic"] is True and receipt["added_fields"] == {"outside_claim": "string", "checked_on": "date"}
    assert len(declared(file_vault)) == automatic_collection.MAX_FIELDS + 2
    assert [row["title"] for row in rows(file_vault)] == ["second"]


def test_a_collection_whose_create_log_cannot_be_read_takes_a_field_past_the_bound(file_vault):
    wide_ledger(file_vault, automatic=True)
    log = file_vault / "Knowledge Base/log.md"
    log.write_text(log.read_text() + automatic_collection.CREATE_LINE_PREFIX + "{not json\n")

    # An unreadable log answers "not automatic": a wrong call there costs one wide collection, never a refused write.
    receipt = append(file_vault, item={"title": "second", "outside_claim": "x"}, new_fields=["outside_claim"])

    assert receipt["added_fields"] == {"outside_claim": "string"}


def test_an_undeclared_field_of_a_collection_the_owner_made_carries_the_retry_past_the_bound(file_vault):
    wide_ledger(file_vault)

    with pytest.raises(OpError) as refused:
        append(file_vault, item={"title": "second", "outside_claim": "x"})

    error = refused.value.as_public_dict()
    assert error["code"] == "SCHEMA_UNKNOWN_FIELD" and error["retry_with"]["new_fields"] == ["outside_claim"]


def served_wide_ledger(service, **flags):
    """`Ledger` with exactly `MAX_FIELDS` item fields, created on the served store by `flags`."""
    return served_call(
        service.root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Ledger"),
        manifest_text=records_manifest("Ledger", 1, fields=automatic_collection.MAX_FIELDS).replace(
            "strategy: markdown-items\n", "strategy: sqlite\n"  # a vault with a store keeps new rows there
        ),
        why=WHY, scaffold=False, **flags,
    )


def test_a_served_collection_the_owner_made_takes_a_field_past_the_bound_under_silent_capture(service):
    served_wide_ledger(service)

    receipt = served_call(
        service.root, "record_memory", action="append", collection="Ledger", item=CLAIM, why=WHY,
        new_fields=["outside_claim", "checked_on"],
    )

    stored = served_call(service.root, "record_memory", action="query", collection="Ledger")["rows"]
    assert receipt["automatic"] is True and receipt["added_fields"] == {"outside_claim": "string", "checked_on": "date"}
    assert [(row["title"], row["outside_claim"]) for row in stored] == [("second", "the maker says 40 g")]


def test_a_served_automatic_collection_at_the_field_bound_refuses_one_more_field(service):
    served_wide_ledger(service, automatic=True)

    with pytest.raises(OpError) as refused:
        served_call(
            service.root, "record_memory", action="append", collection="Ledger", item=CLAIM, why=WHY,
            new_fields=["outside_claim", "checked_on"],
        )

    error = refused.value.as_public_dict()
    assert error["code"] == "AUTOMATIC_FIELDS_REFUSED" and error["bound"] == "fields"
    assert served_call(service.root, "record_memory", action="query", collection="Ledger").get("rows", []) == []


def test_an_undeclared_field_of_a_served_automatic_collection_at_the_bound_carries_the_proposal_and_no_retry(service):
    served_wide_ledger(service, automatic=True)

    with pytest.raises(OpError) as refused:
        served_call(
            service.root, "record_memory", action="append", collection="Ledger",
            item={"title": "second", "outside_claim": "x"}, why=WHY,
        )

    error = refused.value.as_public_dict()
    assert error["code"] == "SCHEMA_UNKNOWN_FIELD" and error["bound"] == "fields"
    assert error["proposal"] == {"collection": "Ledger", "add_fields": {"outside_claim": "string"}}
    assert "retry_with" not in error


def test_a_declared_field_adds_nothing_and_its_value_is_judged_by_the_row(file_vault):
    file_create(file_vault, "Ledger")

    # A date-shaped string for a string field is a valid row, whatever type the value would have given a new field.
    again = append(file_vault, item={"title": "second", "f1": "2026-11-20"}, new_fields=["f1"])
    with pytest.raises(OpError) as refused:
        append(file_vault, item={"title": "third", "f1": True}, new_fields=["f1"])

    assert again["operation"] == "append" and "added_fields" not in again and "automatic" not in again
    # The row's own validation refuses a value the declared type does not take, and the field stays as declared.
    assert refused.value.code == "SCHEMA_FIELD_TYPE" and declared(file_vault)["f1"] == "string"


@pytest.mark.parametrize("action", ["append", "update"])
def test_a_row_its_save_refuses_declares_no_field_on_a_file_vault(file_vault, action):
    """Defect: the fields committed before the row, so a row that its save then refused still declared them, and the
    save was not reported as that refusal."""
    file_create(file_vault, "Ledger")
    commands.op_record_memory(file_vault, "append", collection="Ledger", item={"title": "first"}, why=WHY)
    before = rows(file_vault)

    def save(values, **arguments):
        if action == "append":
            return append(file_vault, item={"title": "second", **values}, **arguments)
        return commands.op_record_memory(file_vault, "update", collection="Ledger", item_id=before[0]["id"],
                                         changes=values, why=WHY, **arguments)

    with pytest.raises(OpError) as refused:
        save({"f1": True, "outside_claim": "x"}, new_fields=["outside_claim"])
    assert "outside_claim" not in declared(file_vault)
    assert rows(file_vault) == before
    with pytest.raises(OpError) as committed:
        save({"f1": True})

    assert refused.value.code == committed.value.code == "SCHEMA_FIELD_TYPE"
    assert refused.value.message == committed.value.message


@pytest.mark.parametrize("action", ["append", "update"])
def test_a_held_resume_its_save_refuses_declares_no_field_on_a_file_vault(file_vault, action):
    """Defect: the check before the fields skipped a resumed held candidate, so a resume that its save refused
    declared its fields first."""
    file_create(file_vault, "Ledger")
    commands.op_record_memory(file_vault, "append", collection="Ledger", item={"title": "first"}, why=WHY)
    before = rows(file_vault)

    def save(values, **arguments):
        if action == "append":
            return append(file_vault, item={"title": "second", **values}, **arguments)
        return commands.op_record_memory(file_vault, "update", collection="Ledger", item_id=before[0]["id"],
                                         changes=values, why=WHY, **arguments)

    with pytest.raises(OpError) as holding:
        save({"f1": True})
    held = holding.value.details["held"]["held_id"]
    with pytest.raises(OpError) as refused:
        save({"outside_claim": "x"}, held=held, new_fields=["outside_claim"])

    assert (refused.value.code, refused.value.message) == (holding.value.code, holding.value.message)
    assert "outside_claim" not in declared(file_vault)
    assert rows(file_vault) == before
    saved = save({"f1": "fixed", "outside_claim": "x"}, held=held, new_fields=["outside_claim"])
    assert saved["added_fields"] == {"outside_claim": "string"}
    assert {row["title"]: row.get("outside_claim") for row in rows(file_vault)}[
        "second" if action == "append" else "first"] == "x"


def test_an_edit_that_deletes_a_field_is_checked_as_its_save_merges_it_on_a_file_vault(file_vault):
    """Defect: the check before the fields skipped an edit that deletes a field, so an edit that its save refused
    declared its fields first."""
    commands.op_record_memory(file_vault, "create", manifest_path=manifest_path().replace("Work", "Ledger"),
                              manifest_text=records_manifest("Ledger", fields=3), why=WHY)
    commands.op_record_memory(file_vault, "append", collection="Ledger", item={"title": "first", "f2": "two"}, why=WHY)
    before = rows(file_vault)

    def edit(changes, deleted, **arguments):
        return commands.op_record_memory(file_vault, "update", collection="Ledger", item_id=rows(file_vault)[0]["id"],
                                         changes=changes, delete_fields=deleted, why=WHY, **arguments)

    for changes, deleted in (({"f1": True}, ["f2"]), ({"f1": "one"}, ["unknown"])):
        with pytest.raises(OpError) as refused:
            edit({**changes, "outside_claim": "x"}, deleted, new_fields=["outside_claim"])
        assert "outside_claim" not in declared(file_vault)
        assert rows(file_vault) == before
        with pytest.raises(OpError) as committed:
            edit(changes, deleted)
        assert (refused.value.code, refused.value.message) == (committed.value.code, committed.value.message)

    saved = edit({"outside_claim": "x"}, ["f2"], new_fields=["outside_claim"])
    assert saved["added_fields"] == {"outside_claim": "string"}
    (row,) = rows(file_vault)
    assert row.get("outside_claim") == "x" and row.get("f2") is None


def test_a_field_typed_from_a_whole_number_takes_a_later_fraction(file_vault):
    file_create(file_vault, "Ledger")

    first = append(file_vault, item={"title": "first", "score": 4}, new_fields=["score"])
    second = append(file_vault, item={"title": "second", "score": 4.5})

    assert first["added_fields"] == {"score": "number"} and declared(file_vault)["score"] == "number"
    assert second["operation"] == "append"
    assert {row["title"]: row["score"] for row in rows(file_vault)} == {"first": 4, "second": 4.5}


def test_a_field_that_new_fields_names_with_no_scalar_value_is_refused(file_vault):
    file_create(file_vault, "Ledger")

    with pytest.raises(OpError) as refused:
        append(file_vault, item={"title": "second", "tags": ["a", "b"]}, new_fields=["tags"])

    assert refused.value.as_public_dict()["bound"] == "field_type"
    assert "tags" not in declared(file_vault)


BLOCK_ENUM = "    kind:\n      type: enum\n      enum:\n        - open\n        - closed\n"
BLOCK_SCALAR = "    kind:\n      type: string\n      description: >\n        what the kind\n        means\n"
NATURAL_KEY_AFTER = "  natural_key: [title]\n"
LINKS_AFTER = NATURAL_KEY_AFTER + "links:\n    note: kept\n"


def layout_ledger(vault, last_field: str, after_fields: str):
    """`Ledger` whose `fields` end with `last_field`, followed by `after_fields`, both written as given."""
    text = records_manifest("Ledger").replace("  natural_key: [title]\n", "")
    text = text.replace("    f1: {type: string}\n---\n", last_field + after_fields + "---\n")
    return commands.op_record_memory(
        vault, "create", manifest_path=manifest_path().replace("Work", "Ledger"), manifest_text=text, why=WHY
    )


def front(vault) -> dict:
    return yaml.safe_load((vault / manifest_path().replace("Work", "Ledger")).read_text().split("---\n")[1])


LAYOUTS = [
    pytest.param(BLOCK_ENUM, NATURAL_KEY_AFTER, id="block enum, then natural_key"),
    pytest.param(BLOCK_SCALAR, NATURAL_KEY_AFTER, id="block scalar, then natural_key"),
    pytest.param(BLOCK_ENUM, LINKS_AFTER, id="block enum, then a mapping key"),
]


@pytest.mark.parametrize(("last_field", "after_fields"), LAYOUTS)
def test_a_field_is_added_after_a_last_field_written_as_a_block_and_nothing_else_moves(file_vault, last_field, after_fields):
    layout_ledger(file_vault, last_field, after_fields)
    before = front(file_vault)

    receipt = append(file_vault, new_fields=["outside_claim", "checked_on"])

    after = front(file_vault)
    assert receipt["added_fields"] == {"outside_claim": "string", "checked_on": "date"}
    assert after["item_schema"]["fields"] == {
        **before["item_schema"]["fields"], "outside_claim": {"type": "string"}, "checked_on": {"type": "date"}
    }
    assert {key: value for key, value in after.items() if key not in {"item_schema", "record_audit"}} == {
        key: value for key, value in before.items() if key not in {"item_schema", "record_audit"}
    }
    assert after["item_schema"]["natural_key"] == ["title"]
    assert [row["title"] for row in rows(file_vault)] == ["second"]


def test_a_refused_field_keeps_its_proposal_and_its_confirmed_revise_after_a_block_last_field(file_vault):
    layout_ledger(file_vault, BLOCK_ENUM, NATURAL_KEY_AFTER)
    envelope.set_disposition("proactive_capture", "advisory")

    with pytest.raises(OpError) as refused:
        append(file_vault)

    error = refused.value.as_public_dict()
    assert error["code"] == "SCHEMA_UNKNOWN_FIELD" and error["bound"] == "proactive_capture"
    assert error["proposal"] == {"collection": "Ledger", "add_fields": {"outside_claim": "string", "checked_on": "date"}}
    commands.op_record_memory(file_vault, **{**error["retry_call"]})
    assert append(file_vault)["operation"] == "append"


def test_a_refused_field_of_a_collection_whose_fields_cannot_be_extended_in_place_says_why_it_has_no_revise(file_vault):
    flow = records_manifest("Ledger").replace(
        "  fields:\n    title: {type: string}\n    f1: {type: string}\n", "  fields: {title: {type: string}}\n"
    )
    commands.op_record_memory(
        file_vault, "create", manifest_path=manifest_path().replace("Work", "Ledger"), manifest_text=flow, why=WHY
    )
    envelope.set_disposition("proactive_capture", "advisory")

    with pytest.raises(OpError) as refused:
        append(file_vault)

    error = refused.value.as_public_dict()
    # The proposal survives, and the missing revise names its reason instead of vanishing.
    assert error["proposal"]["add_fields"] == {"outside_claim": "string", "checked_on": "date"}
    assert "retry_call" not in error and "one per line" in error["retry_unavailable"]


def test_under_silent_capture_a_collection_whose_fields_cannot_be_extended_offers_no_new_fields_retry(file_vault):
    # Offering `new_fields` here would send the agent into a second refusal with no way forward.
    flow = records_manifest("Ledger").replace(
        "  fields:\n    title: {type: string}\n    f1: {type: string}\n", "  fields: {title: {type: string}}\n"
    )
    commands.op_record_memory(
        file_vault, "create", manifest_path=manifest_path().replace("Work", "Ledger"), manifest_text=flow, why=WHY
    )

    with pytest.raises(OpError) as refused:
        append(file_vault)

    error = refused.value.as_public_dict()
    assert error["code"] == "SCHEMA_UNKNOWN_FIELD" and "retry_with" not in error
    assert error["proposal"]["add_fields"] == {"outside_claim": "string", "checked_on": "date"}
    assert "one per line" in error["retry_unavailable"]


def test_a_new_field_on_a_planning_collection_is_refused_and_nothing_changes(file_vault):
    plan_memory(
        file_vault, "create", manifest_path="Knowledge Base/Planning/Roadmap/_collection.md",
        manifest_text=planning_manifest(), why=WHY,
    )

    with pytest.raises(OpError) as refused:
        commands.op_record_memory(
            file_vault, "append", collection="Knowledge Base/Planning/Roadmap/_collection.md",
            item={"title": "launch", "note": "x"}, why=WHY, new_fields=["note"],
        )

    assert refused.value.code == "RECORDS_PROFILE_REQUIRED"
    path = file_vault / "Knowledge Base/Planning/Roadmap/_collection.md"
    manifest = structured_collections.parse_manifest_bytes(file_vault, path, path.read_bytes())
    assert "note" not in manifest.schema.fields


def test_a_replayed_call_adds_the_field_once_on_a_file_vault(file_vault):
    file_create(file_vault, "Ledger")

    first = append(file_vault, new_fields=["outside_claim", "checked_on"])
    same_item = append(file_vault, new_fields=["outside_claim", "checked_on"])

    assert first["added_fields"] and "added_fields" not in same_item
    assert same_item["outcome"] == "replayed" and same_item["item_key"] == first["item_key"]
    assert list(declared(file_vault)).count("outside_claim") == 1
    assert [row["title"] for row in rows(file_vault)] == ["second"]


def test_a_replayed_call_adds_the_field_once_on_a_served_store_vault(service):
    item = {"title": "second", "outside_claim": "the maker says 40 g"}

    def send(key):
        return served_call(
            service.root, "record_memory", action="append", collection=CID, item=item, why=WHY,
            new_fields=["outside_claim"], idempotency_key=key,
        )

    before = manifest_hash(service.root, CID)
    first = send("one-call")
    revised = manifest_hash(service.root, CID)
    same_key = send("one-call")
    new_key = send("another-call")

    assert first["added_fields"] == {"outside_claim": "string"}
    assert same_key["replayed"] is True and same_key["item_key"] == first["item_key"]
    assert new_key["outcome"] == "replayed" and "added_fields" not in new_key
    assert before != revised == manifest_hash(service.root, CID)


def test_update_adds_the_field_its_changes_name(file_vault):
    file_create(file_vault, "Ledger")
    commands.op_record_memory(file_vault, "append", collection="Ledger", item={"title": "first"}, why=WHY)
    row = rows(file_vault)[0]

    receipt = commands.op_record_memory(
        file_vault, "update", collection="Ledger", item_id=row["id"], changes={"outside_claim": "the maker says 40 g"},
        why=WHY, new_fields=["outside_claim"],
    )

    assert receipt["operation"] == "update" and receipt["added_fields"] == {"outside_claim": "string"}
    assert rows(file_vault)[0]["outside_claim"] == "the maker says 40 g"


def test_new_fields_names_only_fields_the_call_carries(file_vault):
    file_create(file_vault, "Ledger")

    with pytest.raises(OpError) as refused:
        append(file_vault, item={"title": "second"}, new_fields=["outside_claim"])

    assert refused.value.code == "INVALID_RECORD_ARGUMENTS"
    assert "outside_claim" not in declared(file_vault)


def test_a_file_collection_of_a_served_store_vault_takes_new_fields_in_process(service):
    _retitle(service.root, A_PATH, "Notebook")

    receipt = served_call(
        service.root, "record_memory", action="append", collection="Notebook",
        item={"title": "first", "outside_claim": "the maker says 40 g"}, why=WHY, new_fields=["outside_claim"],
    )

    rows_now = served_call(service.root, "record_memory", action="query", collection="Notebook")["rows"]
    assert receipt["added_fields"] == {"outside_claim": "string"}
    assert [(row["title"], row["outside_claim"]) for row in rows_now] == [("first", "the maker says 40 g")]


def refused_update_of_an_undeclared_field(vault) -> tuple[dict, str]:
    """A ledger with one row, and the held candidate that an update naming a field it lacks leaves: the row and the held id."""
    file_create(vault, "Ledger")
    commands.op_record_memory(vault, "append", collection="Ledger", item={"title": "first"}, why=WHY)
    row = rows(vault)[0]
    with pytest.raises(OpError) as refused:
        commands.op_record_memory(
            vault, "update", collection="Ledger", item_id=row["id"], changes={"reader_note": "worth a second look"}, why=WHY,
        )
    assert refused.value.code == "SCHEMA_UNKNOWN_FIELD"
    return row, refused.value.details["held"]["held_id"]


def test_an_agent_resumes_a_held_edit_with_no_changes_and_new_fields_for_the_held_field(build, vault):
    async def scenario(client):
        await _call(client, "add_record", FIRST_ROW)
        row = (await _call(client, "query_records", {"collection": "Ledger"}))["rows"][0]
        edit = {"collection": "Ledger", "record": row["id"], "why": WHY}
        refusal = await _call(client, "edit_record", {**edit, "changes": {"reader_note": "worth a second look"}})
        # What the agent sent: the held candidate resumed, nothing overridden, the field it carries named in new_fields.
        resumed = await _call(client, "edit_record", {
            **edit, "changes": {}, "held": refusal["error"]["retry"]["arguments"]["held"],
            "options": {"new_fields": ["reader_note"]},
        })
        return refusal, resumed

    refusal, resumed = _session(build(), scenario)

    assert refusal["error"]["code"] == "SCHEMA_UNKNOWN_FIELD"
    assert resumed["operation"] == "update" and resumed["added_fields"] == {"reader_note": "string"}
    assert rows(vault)[0]["reader_note"] == "worth a second look"


def test_resuming_a_held_update_still_refuses_a_new_field_that_neither_the_call_nor_the_held_candidate_carries(file_vault):
    row, held = refused_update_of_an_undeclared_field(file_vault)

    with pytest.raises(OpError) as refused:
        commands.op_record_memory(
            file_vault, "update", collection="Ledger", item_id=row["id"], changes={}, why=WHY, held=held,
            new_fields=["checked_on"],
        )

    assert refused.value.code == "INVALID_RECORD_ARGUMENTS"
    assert "new_fields names fields that changes does not carry" in refused.value.message
    assert "checked_on" not in declared(file_vault)


def test_a_resumed_update_that_is_refused_again_for_the_held_field_offers_new_fields_with_the_held_id(file_vault):
    row, held = refused_update_of_an_undeclared_field(file_vault)

    with pytest.raises(OpError) as refused:
        commands.op_record_memory(
            file_vault, "update", collection="Ledger", item_id=row["id"], changes={}, why=WHY, held=held,
        )

    assert refused.value.code == "SCHEMA_UNKNOWN_FIELD"
    assert refused.value.details["retry_with"] == {"new_fields": ["reader_note"], "held": held}


def test_resuming_a_held_append_on_a_served_store_vault_adds_the_field_the_held_candidate_carries(service):
    with pytest.raises(OpError) as refused:
        served_call(
            service.root, "record_memory", action="append", collection=CID,
            item={"title": "second", "outside_claim": "the maker says 40 g"}, why=WHY,
        )
    held = refused.value.details["held"]["held_id"]

    receipt = served_call(
        service.root, "record_memory", action="append", collection=CID, held=held, why=WHY, new_fields=["outside_claim"],
    )

    stored = served_call(service.root, "record_memory", action="query", collection=CID)["rows"]
    assert receipt["operation"] == "append" and receipt["added_fields"] == {"outside_claim": "string"}
    assert {row["title"]: row.get("outside_claim") for row in stored} == {"Canonical": None, "second": "the maker says 40 g"}
