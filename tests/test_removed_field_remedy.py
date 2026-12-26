"""Removing a field from records: the Records update deletes it, and a revise that removes a held field names how."""

import json

import pytest
from test_collection_store_writer import CID, manifest_text
from test_collection_store_writer import manifest_path as manifest_path
from test_collection_store_writer import store as store

from evermatter import commands
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import history, tokens
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.writer_lease import invoke_command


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


def test_the_edit_record_tool_deletes_a_field_through_its_options(store):
    """Defect: `edit_record` carries `delete_fields` in `options`, so a call that the tool's own schema allows must
    reach the Records update, with the empty `changes` that the tool requires."""
    from evermatter import public_surface, public_tools

    declare(store)
    hold(store, ["x"])
    [row] = record_tool(store, action="query", collection=CID, item_key=key(1))["rows"]
    tool = public_tools.TOOLS["edit_record"]
    wire = tool.model.model_validate({
        "collection": CID, "record": row["id"], "changes": {}, "why": "clear legacy",
        "options": {"delete_fields": ["legacy"]}}).model_dump(exclude_none=True)
    command, leaf = tool.translate(wire, public_surface._CONTEXT)  # noqa: SLF001

    assert command == "record_memory"
    record_tool(store, **leaf)

    assert stored(store, key(1)) == {"title": "Item 1"}


@pytest.mark.parametrize(("names", "refused", "remedy"), [
    (["title"], "required fields: title", "make title optional with a revise first"),
    (["nonesuch"], "does not declare: nonesuch", "Name only declared optional fields: count, legacy"),
    (["x" * 400, "legacy"], "does not declare: 1 item", "Name only declared optional fields: count, legacy")])
def test_a_records_update_refuses_to_delete_a_required_or_undeclared_field(store, names, refused, remedy):
    """Defect: a deletion that removes a required field or names a field that does not exist is taken or ignored,
    and a long caller-supplied name is echoed back whole."""
    declare(store)
    receipts = hold(store, ["x"])
    before = store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()[0]

    with pytest.raises(OpError) as error:
        record_tool(store, action="update", collection=CID, item_key=key(1), delete_fields=names, hold=False,
                    expected_container_hash=guard(store), expected_item_version=receipts[key(1)]["after_item_hash"],
                    why="clear legacy")

    assert error.value.code == "INVALID_RECORD_CHANGES"
    assert refused in error.value.message and remedy in error.value.remediation
    assert "x" * 400 not in error.value.message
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
    assert named["clear_with"]["args"]["delete_fields"] == ["legacy"]
    for route in (named["list_with"], named["clear_with"]):
        assert json.dumps(route["args"]) in issue["reason"]
    assert issue["reason"] in error.details["remediation"]
    assert store.connection.execute("SELECT COUNT(*) FROM txns").fetchone()[0] == before


def test_the_refusal_leads_to_a_revise_that_commits(store):
    """Defect: a caller that follows the refusal still cannot remove the field."""
    declared, removed = declare(store)
    receipts = hold(store, ["x", "", None, ...])
    error = refusals(store, declared, removed)

    # The query as the refusal gives it, with no other knowledge of its shape.
    [named] = error.details["removed_fields"]
    listed = record_tool(store, **named["list_with"]["args"])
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
    [named] = error.details["removed_fields"]
    assert named["clear_with"]["args"]["changes"] == {"legacy": None} and "delete_fields" not in issue["reason"]
    store.update_record(CID, item_key=key(1), changes={"legacy": None}, expected_container_hash=guard(store),
                        expected_item_version=receipts[key(1)]["after_item_hash"], why="clear legacy")
    guards = store.validate_revision(CID, manifest_text=removed)["lifecycle_guards"]
    store.revise_collection(CID, manifest_text=removed, why="drop legacy", **guards)
    assert "legacy" not in stored(store, key(1))


@pytest.mark.parametrize(("resume", "expected"), [
    ({"changes": {"legacy": 3}, "delete_fields": ["note"]}, {"title": "Item 1", "legacy": 3}),
    ({"changes": {"legacy": 3, "note": "kept"}}, {"title": "Item 1", "legacy": 3, "note": "kept"}),
], ids=["deletes-a-held-value", "sets-a-held-deletion"])
def test_a_resumed_update_takes_its_own_names_over_the_held_ones(store, resume, expected):
    """Defect: a resume that deletes a field which the held candidate sets reported success and stored the value."""
    declared = manifest_text("records")[: -len("---\n")] + "    legacy: {type: integer}\n    note: {type: string}\n---\n"
    store.create_collection(manifest_path("records"), declared, why="capture", scaffold=False)
    first = store.append_record(CID, item={"title": "Item 1", "note": "old"}, item_key=key(1), why="capture")
    held = {"changes": {"legacy": "many", "note": "new"}} if "delete_fields" in resume else {
        "changes": {"legacy": "many"}, "delete_fields": ["note"]}
    call = dict(action="update", collection=CID, item_key=key(1), expected_container_hash=guard(store),
                expected_item_version=first["after_item_hash"], why="correct the item")
    with pytest.raises(OpError) as refused:
        record_tool(store, **call, **held)

    record_tool(store, **call, **resume, held=refused.value.details["held"]["held_id"])

    assert stored(store, key(1)) == expected
