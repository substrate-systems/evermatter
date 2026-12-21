"""Removing a field from records: the Records update deletes it, and a revise that removes a held field names how."""

import json

import pytest
from test_collection_store_writer import CID, manifest_text
from test_collection_store_writer import manifest_path as manifest_path
from test_collection_store_writer import store as store

from evermatter import commands
from evermatter import structured_collections as collections
from evermatter.collection_store import history, tokens
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.writer_lease import invoke_command

LISTING = {"version": 1, "select": ["item_key"], "where": {"not": {"field": "legacy", "op": "is_missing"}}}


@pytest.fixture(autouse=True)
def owner():
    with request_scope(owner_principal(surface="mcp")):
        yield


def key(number):
    return f"{number:08x}-0000-4000-8000-000000000000"


def declare(store, profile="records", spec="{type: string, filterable: true}"):
    """Create a collection that declares an extra `legacy` field; return the manifest without it."""
    removed = manifest_text(profile)
    declared = removed[: -len("---\n")] + f"    legacy: {spec}\n---\n"
    store.create_collection(manifest_path(profile), declared, why="capture", scaffold=False)
    return declared, removed


def hold(store, values, profile="records"):
    """Append one item per value (a missing key when the value is `...`); return their keys and append receipts."""
    receipts = {}
    for number, value in enumerate(values, 1):
        item = {"title": f"Item {number}"} | ({} if value is ... else {"legacy": value})
        receipts[key(number)] = store.append_record(CID, item=item, item_key=key(number), why="capture")
    return receipts


def guard(store):
    return store.inspect_collection(CID)["lifecycle_guards"]["expected_container_hash"]


def record_tool(store, **arguments):
    """One Records call through the dispatcher every surface shares, with the store bound."""
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with preview_store(store.root, store.handle):
        return invoke_command(command, store.root, **arguments)


def stored(store, item_key):
    with store.read_snapshot():
        return json.loads(store._item(CID, item_key)["values_json"])


def refusals(store, declared, removed):
    """The refusals that validate and revise give for the same removal, which must agree."""
    with pytest.raises(collections.CollectionError) as validated:
        store.validate_revision(CID, manifest_text=removed)
    with pytest.raises(collections.CollectionError) as revised:
        store.revise_collection(CID, manifest_text=removed, expected_manifest_hash=tokens.manifest_hash(declared),
                                expected_container_hash=guard(store), why="drop legacy")
    assert (validated.value.code, validated.value.reason, validated.value.details) == (
        revised.value.code, revised.value.reason, revised.value.details)
    return revised.value


def clear(store, receipts, holders):
    """Remove `legacy` from each holder with the Records update the refusal names."""
    for item_key in holders:
        record_tool(store, action="update", collection=CID, item_key=item_key, delete_fields=["legacy"],
                    expected_container_hash=guard(store), expected_item_version=receipts[item_key]["after_item_hash"],
                    why="clear legacy")


def test_a_records_update_removes_an_optional_field_an_item_holds_as_blank(store):
    """Defect: the Records update sets values but cannot delete one, so a blank field stays on the item for good."""
    declare(store)
    receipts = hold(store, [""])
    before = store.connection.execute("SELECT COUNT(*) FROM item_versions").fetchone()[0]

    record_tool(store, action="update", collection=CID, item_key=key(1), delete_fields=["legacy"],
                expected_container_hash=guard(store), expected_item_version=receipts[key(1)]["after_item_hash"],
                why="clear legacy")

    assert stored(store, key(1)) == {"title": "Item 1"}
    assert store.connection.execute("SELECT COUNT(*) FROM item_versions").fetchone()[0] == before + 1
    history.verify(store.connection, CID)


@pytest.mark.parametrize(("names", "refused"), [(["title"], "title"), (["nonesuch"], "does not declare")])
def test_a_records_update_refuses_to_delete_a_required_or_undeclared_field(store, names, refused):
    """Defect: a deletion that removes a required field or names a field that does not exist is taken or ignored."""
    declare(store)
    receipts = hold(store, ["x"])
    before = store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()[0]

    with pytest.raises(Exception, match=refused):
        record_tool(store, action="update", collection=CID, item_key=key(1), delete_fields=names, hold=False,
                    expected_container_hash=guard(store), expected_item_version=receipts[key(1)]["after_item_hash"],
                    why="clear legacy")

    assert stored(store, key(1)) == {"title": "Item 1", "legacy": "x"}
    assert store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()[0] == before


@pytest.mark.parametrize(("arguments", "refused"), [
    ({"delete_fields": "legacy"}, "non-empty list of field names"), ({"delete_fields": []}, "non-empty list of field names"),
    ({"delete_fields": ["legacy"], "changes": {"legacy": "y"}}, "send one or the other")])
def test_a_malformed_deletion_is_refused_before_anything_is_written(store, arguments, refused):
    """Defect: a bare name is split into letters, or a deletion silently overrides a value sent in the same call."""
    declare(store)
    receipts = hold(store, ["x"])
    before = store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()[0]

    with pytest.raises(Exception, match=refused):
        record_tool(store, action="update", collection=CID, item_key=key(1), hold=False, why="clear legacy",
                    expected_container_hash=guard(store), expected_item_version=receipts[key(1)]["after_item_hash"],
                    **arguments)

    assert store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()[0] == before


@pytest.mark.parametrize("held", [["x", "", None], ["", None]])
def test_a_refused_removal_names_the_field_the_items_the_query_and_the_update(store, held):
    """Defect: the refusal names no item and no remedy, so the caller cannot remove a field that items hold as blanks."""
    declared, removed = declare(store)
    holders = hold(store, held * 4 + [...])  # twelve or eight holders, then one item without the field
    absent = key(len(held) * 4 + 1)
    before = store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()[0]

    error = refusals(store, declared, removed)

    assert error.code == "SCHEMA_UNKNOWN_FIELD"
    assert error.reason.startswith("item uses fields outside the schema")
    [named] = error.details["removed_fields"]
    assert named["items_holding"] == len(held) * 4 and len(named["item_keys"]) == min(10, len(held) * 4)
    assert set(named["item_keys"]) <= set(holders) - {absent}
    [issue] = error.details["issues"]
    assert f"{named['items_holding']} items still hold it, blank values included" in issue["reason"]
    assert json.dumps(LISTING) in issue["reason"]
    assert 'a Records update with delete_fields ["legacy"]' in issue["reason"]
    assert issue["reason"] in error.details["remediation"]
    assert store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()[0] == before


def test_the_refusal_leads_to_a_revise_that_commits(store):
    """Defect: a caller that follows the refusal still cannot remove the field."""
    declared, removed = declare(store)
    receipts = hold(store, ["x", "", None, ...])
    refusals(store, declared, removed)

    listed = record_tool(store, action="query", collection=CID, query=LISTING)
    holders = [row["item_key"] for row in listed["rows"]]
    assert sorted(holders) == [key(1), key(2), key(3)]  # a value, an empty string and a null; not the absent one
    clear(store, receipts, holders)

    guards = store.validate_revision(CID, manifest_text=removed)["lifecycle_guards"]
    store.revise_collection(CID, manifest_text=removed, why="drop legacy", **guards)

    assert [stored(store, key(number)) for number in (1, 2, 3, 4)] == [{"title": f"Item {n}"} for n in (1, 2, 3, 4)]
    assert "legacy" not in store.connection.execute(
        "SELECT m.manifest_text FROM collections c JOIN collection_manifests m "
        "ON m.collection_id=c.collection_id AND m.manifest_version=c.manifest_version").fetchone()[0]
    history.verify(store.connection, CID)


def test_a_required_field_asks_for_the_optional_step_first(store):
    """Defect: the refusal tells the caller to delete a field that the update then refuses to delete."""
    declared, removed = declare(store, spec="{type: string, required: true}")
    hold(store, ["x"])

    error = refusals(store, declared, removed)

    [issue] = error.details["issues"]
    assert "legacy is required" in issue["reason"] and "Revise first to make legacy optional" in issue["reason"]
    optional = declared.replace("legacy: {type: string, required: true}", "legacy: {type: string}")
    guards = store.validate_revision(CID, manifest_text=optional)["lifecycle_guards"]
    store.revise_collection(CID, manifest_text=optional, why="make legacy optional", **guards)
    assert stored(store, key(1)) == {"title": "Item 1", "legacy": "x"}


def test_a_planning_refusal_names_the_update_that_sets_the_field_to_null(store):
    """Defect: a Planning collection is told to use delete_fields, which its update does not take."""
    declared, removed = declare(store, "planning", spec="{type: string}")
    receipts = hold(store, ["x"])

    error = refusals(store, declared, removed)

    [issue] = error.details["issues"]
    assert "a Planning update that sets legacy to null" in issue["reason"] and "delete_fields" not in issue["reason"]
    store.update_record(CID, item_key=key(1), changes={"legacy": None}, expected_container_hash=guard(store),
                        expected_item_version=receipts[key(1)]["after_item_hash"], why="clear legacy")
    guards = store.validate_revision(CID, manifest_text=removed)["lifecycle_guards"]
    store.revise_collection(CID, manifest_text=removed, why="drop legacy", **guards)
    assert "legacy" not in stored(store, key(1))
