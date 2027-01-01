"""An imported item stays readable from its original bytes while a revision leaves their meaning unchanged."""

from __future__ import annotations

from dataclasses import fields, replace

import pytest
from record_fixtures import init_vault_without_lists
from test_collection_store_legacy_import import CONTEXT, _capture, _items
from test_collection_store_migration import call, start_service
from test_collection_store_s1_gate import _until
from test_collection_store_writer import CID, KEY, OTHER, manifest_path, manifest_text
from test_collection_store_writer import store as store
from test_governance_egress import _external, _through_dispatcher, write_rule, write_scope
from test_managed_collections_migration import coordinator_url as coordinator_url
from test_vault_store_default_migration import RELEASED, _recording_backup
from test_vault_store_default_migration import vault_root as vault_root

from evermatter import commands, record_formats, writer_lease
from evermatter import structured_collections as collections
from evermatter.collection_store import capability, legacy_import, legacy_originals
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import default_migration

PLAN = manifest_path("planning")
LANTERNS = PLAN.replace("_collection.md", "Items/Lanterns.md")
BRIDGES = PLAN.replace("_collection.md", "Items/Bridges.md")
ITEM = manifest_path().replace("_collection.md", "Items/Original.md")
COUNT = "    count: {type: integer}\n"


@pytest.fixture
def plan(vault_root, monkeypatch):
    """A served vault whose plan the default migration brought from files.

    Its views publish, but edit-back is off, so nothing stamps the imported item pages.
    """
    init_vault_without_lists(vault_root)
    path = vault_root / PLAN
    path.parent.mkdir(parents=True)
    path.write_text(manifest_text("planning"))
    manifest = collections.load_manifest(vault_root, path)
    for file, key, title in ((LANTERNS, KEY, "Paint the lanterns"), (BRIDGES, OTHER, "Mend the bridges")):
        (vault_root / file).parent.mkdir(exist_ok=True)
        (vault_root / file).write_text(record_formats.render_markdown_item(
            manifest, {"title": title, "kind": "outcome", "status": "active", "lifecycle": "active",
                       "priority": "high", "commitment": "committed", "horizon": "quarter"},
            key, f"Notes: {title}\n"))
    monkeypatch.setattr(capability, "RELEASED", RELEASED | {capability.RECORDS_SUMMARY_V1})
    _recording_backup(monkeypatch, [])
    migrated = default_migration.migrate_by_default(vault_root, why="invented plan")
    assert migrated["collections"]["collection_ids"] == [CID]
    service = start_service(vault_root)
    yield vault_root
    service.stop()


def revise_plan(root, old, new):
    guards = call(root, "plan_memory", action="inspect", collection=PLAN)["lifecycle_guards"]
    call(root, "plan_memory", action="revise", collection=PLAN, why="invented revision",
         manifest_text=manifest_text("planning").replace(old, new), **guards)


def recalled(root):
    answer = call(root, "activate_context", turn="How is painting the lanterns going?", response_detail="full")
    return [item["ref"] for item in answer["turn_slice"]["items"]]


def test_a_plan_item_is_read_and_recalled_after_the_default_migration_and_a_new_title(plan):
    original = (plan / LANTERNS).read_bytes()
    assert recalled(plan) == [LANTERNS]
    revise_plan(plan, "title: Work", "title: Festival work")

    page = call(plan, "read_memory", path=LANTERNS)
    assert page["frontmatter"]["title"] == "Paint the lanterns" and page["body"] == "Notes: Paint the lanterns\n"
    listed = call(plan, "browse_memory", mode="list", path=PLAN.replace("_collection.md", "Items"))["entries"]
    assert [entry["path"] for entry in listed] == [BRIDGES, LANTERNS]
    # Recall files a plan item under its plan's own page, which publishes with its new title first.
    _until(lambda: recalled(plan) == [LANTERNS], 30)
    assert (plan / LANTERNS).read_bytes() == original


def test_a_new_title_shows_a_restricted_caller_nothing_it_did_not_see(plan):
    write_scope(plan, paths="Planning/Work/Items/Lanterns.md")
    write_rule(plan, ceiling=0)
    read = next(command for command in commands.product_commands_for("mcp") if command.name == "read_memory")

    def seen():
        found = {}
        for path in (LANTERNS, BRIDGES):
            with request_scope(_external()):
                try:
                    found[path] = writer_lease.invoke_command(read, plan, path=path)["body"]
                except ValueError as error:
                    assert "NOT_FOUND" in str(error)
        return found

    before = seen()
    assert before == {BRIDGES: "Notes: Mend the bridges\n"}
    revise_plan(plan, "title: Work", "title: Festival work")
    assert seen() == before


def imported(store, tmp_path, text):
    root, path = _items(tmp_path / "files", text=text, values={"title": "One"})
    with _capture(tmp_path, root, path) as (audit, captured), store.handle.transaction() as conn:
        legacy_import.import_legacy_collection(conn, captured, audit=audit, context=CONTEXT)
    for file in (manifest_path(), ITEM):
        (store.root / file).parent.mkdir(parents=True, exist_ok=True)
        (store.root / file).write_bytes((root / file).read_bytes())


def revise(store, text):
    guards = store.inspect_collection(CID)["lifecycle_guards"]
    store.revise_collection(CID, manifest_text=text, why="invented revision", **guards)


def readers(store):
    """Which of the owner's app and an unrestricted outside caller read the item file."""
    found = []
    for who in (owner_principal(surface="mcp"), _external()):
        with preview_store(store.root, store.handle), request_scope(who):
            try:
                assert _through_dispatcher(store.root, "get", path=ITEM)["body"] == "Authored body\n"
                found.append(who.audience_id)
            except ValueError as error:
                assert "NOT_FOUND" in str(error)
    return found


@pytest.mark.parametrize("old, new", [
    ("title: Work", "title: Revised"),
    ("title: Work", "title: Work\ndescription: What the rows hold"),
    ("{type: integer}", "{type: integer, description: How many}"),
    ("item_schema:", "views:\n  all: {query: {}}\nitem_schema:"),
    (COUNT, COUNT + "    place: {type: string}\n"),
], ids=["title", "description", "field-description", "view", "added-optional-field"])
def test_a_revision_that_keeps_the_meaning_of_an_imported_item_keeps_it_readable(store, tmp_path, old, new):
    imported(store, tmp_path, manifest_text())
    before = readers(store)
    assert len(before) == 2
    revise(store, manifest_text().replace(old, new))
    assert readers(store) == before


@pytest.mark.parametrize("old, new", [
    ("{type: integer}", "{type: number}"),
    ("{type: integer}", "{type: integer, classification: location}"),
    ("title: Work", "title: Work\nsensitivity: [health]"),
    ("title: Work", "title: Work\ntags: [private]"),
    ("title: Work", "title: Work\ngovernance: {audience: private}"),
    ("lifecycle: active", "lifecycle: archived"),
    ("item_schema:", "item_presentation: {version: 1, title: title}\nitem_schema:"),
    (COUNT, ""),
    (COUNT, COUNT.replace("count", "total")),
], ids=["type", "classification", "sensitivity", "tags", "governance", "lifecycle", "presentation",
        "removed-field", "renamed-field"])
def test_a_revision_that_can_change_meaning_or_audience_releases_no_original_bytes(store, tmp_path, old, new):
    imported(store, tmp_path, manifest_text())
    assert len(readers(store)) == 2
    # Together with a harmless change, so the harmless part cannot carry the other one through.
    revise(store, manifest_text().replace(old, new).replace("title: Work", "title: Revised"))
    assert readers(store) == []


def test_a_revision_back_to_the_imported_contract_reads_the_item_again(store, tmp_path):
    imported(store, tmp_path, manifest_text())
    revise(store, manifest_text().replace("{type: integer}", "{type: number}"))
    assert readers(store) == []
    revise(store, manifest_text().replace("title: Work", "title: Revised"))
    assert len(readers(store)) == 2


def test_an_edited_or_saved_item_is_never_read_from_its_original_after_a_new_title(store, tmp_path):
    imported(store, tmp_path, manifest_text())
    original = (store.root / ITEM).read_bytes()
    revise(store, manifest_text().replace("title: Work", "title: Revised"))
    (store.root / ITEM).write_bytes(original.replace(b"title: One", b"title: Forged"))
    assert readers(store) == []
    (store.root / ITEM).write_bytes(original)
    guards = store.inspect_collection(CID)["lifecycle_guards"]
    store.update_record(CID, item_key=KEY, changes={"title": "Two"}, why="correct",
                        expected_container_hash=guards["expected_container_hash"],
                        expected_item_version=store._version(store._item(CID, KEY)))
    assert readers(store) == []


#: The manifest parts that no item reader uses. A part joins this list only after a check of
#: `views.render_view`, the item reader and `governance` (`legacy_originals._same_item_contract`).
UNREAD = {"title", "manifest_version", "manifest_stable_hash", "audit_head", "views", "normalized_views",
          "view_diagnostics", "sql_views"}
#: Why a stored declaration was ignored: a diagnostic, never compared.
REFUSALS = {"subject_refusal", "dated_refusal", "follow_up_refusal"}


def test_every_other_part_of_a_manifest_withholds_the_original_bytes(store, tmp_path, monkeypatch):
    """A part that a later release adds to a manifest is compared until someone proves that no item reader uses it."""
    imported(store, tmp_path, manifest_text())
    raw = (store.root / ITEM).read_bytes()
    revise(store, manifest_text().replace("title: Work", "title: Revised"))
    parse = collections.parse_manifest_bytes

    def same(change):
        def changed(root, path, data, **options):
            manifest = parse(root, path, data, **options)
            return change(manifest) if manifest.title == "Revised" else manifest

        with monkeypatch.context() as patched:
            patched.setattr(collections, "parse_manifest_bytes", changed)
            return legacy_originals._same_item_contract(store.root, store.connection, CID, raw)

    def with_count(manifest, **changes):
        declared = dict(manifest.schema.fields)
        declared["count"] = replace(declared["count"], **changes)
        return replace(manifest, schema=replace(manifest.schema, fields=declared))

    assert same(lambda manifest: manifest)
    parts = {part.name for part in fields(collections.CollectionManifest)} - {"schema"}
    assert {name for name in parts if same(lambda manifest, name=name: replace(manifest, **{name: object()}))} == (
        UNREAD | REFUSALS)
    schema = {part.name for part in fields(collections.ItemSchema)} - {"fields"}
    assert not any(same(lambda manifest, name=name: replace(
        manifest, schema=replace(manifest.schema, **{name: object()}))) for name in schema)
    spec = {part.name for part in fields(collections.FieldSpec)}
    assert {name for name in spec if same(lambda manifest, name=name: with_count(manifest, **{name: object()}))} == {
        "description"}


@pytest.mark.parametrize("field, held", [("{type: string, required: true}", b""), ("{type: string}", b"place: Pier\n")],
                         ids=["required", "held-by-the-bytes"])
def test_an_added_field_that_the_bytes_must_or_do_hold_withholds_them(store, tmp_path, monkeypatch, field, held):
    """No revision commits either shape today, so the proof itself must refuse it."""
    imported(store, tmp_path, manifest_text())
    raw = (store.root / ITEM).read_bytes().replace(b"title: One\n", b"title: One\n" + held)
    revise(store, manifest_text().replace(COUNT, COUNT + "    place: {type: string}\n"))
    parse = collections.parse_manifest_bytes
    monkeypatch.setattr(collections, "parse_manifest_bytes", lambda root, path, data, **options: parse(
        root, path, data.replace(b"place: {type: string}", b"place: " + field.encode()), **options))
    assert not legacy_originals._same_item_contract(store.root, store.connection, CID, raw)


def test_a_revision_cannot_change_the_schema_version(store, tmp_path):
    """So no revision leaves an item page behind on an older schema version."""
    imported(store, tmp_path, manifest_text())
    with pytest.raises(collections.CollectionError, match="IMMUTABLE_COLLECTION_REPRESENTATION"):
        revise(store, manifest_text().replace("schema_version: 1", "schema_version: 2"))
    assert len(readers(store)) == 2
