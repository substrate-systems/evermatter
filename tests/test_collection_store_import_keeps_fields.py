"""An import changes only the fields its mapping names (OpenSpec keep-fields-an-import-does-not-name).

Every case runs real import jobs on a real collection store through `record_memory`, as an agent does, and reads
the stored rows back. The exports are invented: a course catalogue and a teaching plan that describe the same
modules by id.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from test_collection_store_derived import DAYS, DERIVED, ROWS, _archive, _preserve, agent, finish
from test_collection_store_derived import derived as derived
from test_collection_store_import_exports import SAMPLES
from test_collection_store_writer import store as store

from evermatter import commands, context_refs
from evermatter.collection_store import importer, tokens, typed_storage
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.record_memory import record_memory

CID = "0b7e3c52-6d1a-4f0e-9b8c-2a4d6e8f1a3c"
OWNER = owner_principal(surface="mcp")
CATALOGUE = {"rows": "modules[]", "fields": {"module_id": "id", "name": "name", "credits": "credits"}}
PLAN = {"rows": "units[]", "fields": {"module_id": "id", "kind": "kind", "hours": "hours"}, "on_invalid": "skip"}
FIELDS = (
    "  natural_key: [module_id]\n  fields:\n"
    "    module_id: {type: string, required: true}\n    name: {type: string, required: true}\n"
    "    credits: {type: integer}\n"
    "    kind: {type: string}\n    hours: {type: integer}\n    note: {type: string}\n"
)
SOURCES = "    sources: {type: array, items: {type: link}}\n"


ITEMS = "view_mode: summary\nstorage:\n  strategy: markdown-items\n  source: Items\n  format_version: 1\n"
LOG = (
    "storage:\n  strategy: markdown-log\n  source: Log.md\n  format_version: 1\n  section: {level: 2, title: Entries}\n"
    "  item_heading:\n    level: 3\n    fields: [{name: module_id, type: string}]\n    separator: ' · '\n"
    "    note: {field: remark, open: ' (', close: ')'}\n"
    "  child_rows: {prefix: '- ', delimiter: '|', fields: [field, value], container_field: details}\n"
    "  insertion: newest-first\n")
LOG_FIELDS = "    details: {type: array, items: {type: object}}\n"


def create_modules(store, *, sources=True, fields=FIELDS, storage=ITEMS):
    imports = {"catalogue": {"format": "json-document", "mapping": CATALOGUE},
               "plan": {"format": "json-document", "mapping": PLAN}}
    store.create_collection(
        "Knowledge Base/Records/Modules/_collection.md",
        f"---\ntype: collection\nexomem_id: {CID}\ntitle: Modules\nsemantic_profile: records\n"
        "collection_version: 1\nschema_version: 1\nlifecycle: active\n"
        f"{storage}item_schema:\n{fields}{SOURCES if sources else ''}imports: {json.dumps(imports)}\n---\n",
        why="fixture", scaffold=False,
    )
    for _ in range(16):
        if store.migrate_typed_encoding(CID) == "ready":
            return
    raise AssertionError("typed-v1 cutover did not finish")


def save_export(store, name, document):
    path = f"Knowledge Base/Evidence/portal/{name}.json"
    target = Path(store.root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document), encoding="utf-8")
    return path


def ask(store, **request):
    with request_scope(OWNER), preview_store(store.root, store.handle):
        return record_memory(store.root, action="import", collection=CID, import_request=request)


def import_with(store, mapping, source_ref, **request):
    """Start an import, through a saved mapping unless ``format`` says otherwise, and run it to its end."""
    job = ask(store, mode="start", source_ref=source_ref, mapping=mapping, **request)
    for _ in range(8):
        with preview_store(store.root, store.handle):
            importer.run_jobs(store.root)
        done = ask(store, mode="status", continuation=job["continuation"])
        if done["state"] != "running":
            break
    assert done["state"] == "complete", done
    return done


def rows(store):
    return dict(typed_storage.collection_values(store.connection, CID))


def key_of(store, module_id):
    [key] = [key for key, values in rows(store).items() if values["module_id"] == module_id]
    return key


def set_field(store, module_id, changes):
    """A person's own edit of one imported row."""
    key = key_of(store, module_id)
    version, payload = store.connection.execute(
        "SELECT row_version,payload_hash FROM items WHERE collection_id=? AND item_key=?", (CID, key)).fetchone()
    store.update_record(CID, item_key=key, changes=changes, why="a person's own note",
                        expected_container_hash=store.inspect_collection(CID)["lifecycle_guards"]["expected_container_hash"],
                        expected_item_version=tokens.item_version(CID, key, version, payload))


def row_effects(store):
    """Every row write the collection's audit holds: an insert, update or retraction is one effect."""
    return store.connection.execute(
        "SELECT COUNT(*) FROM audit_effects e JOIN txns t ON t.txn_id=e.txn_id WHERE t.collection_id=?",
        (CID,)).fetchone()[0]


def test_a_persons_own_field_survives_a_refresh_through_the_saved_mapping(store):
    """Before this change a refresh replaced the whole row, so the person's note vanished without a warning."""
    create_modules(store)
    first = save_export(store, "catalogue-2026-09", {"modules": [
        {"id": "m1", "name": "Soil basics", "credits": 3}, {"id": "m2", "name": "Animal care", "credits": 5}]})
    import_with(store, "catalogue", first)
    set_field(store, "m1", {"note": "ask about the field trip"})

    newer = save_export(store, "catalogue-2026-11", {"modules": [
        {"id": "m1", "name": "Soil basics II", "credits": 4}, {"id": "m2", "name": "Animal care", "credits": 5}]})
    import_with(store, "catalogue", newer)

    m1 = rows(store)[key_of(store, "m1")]
    assert (m1["name"], m1["credits"], m1["note"]) == ("Soil basics II", 4, "ask about the field trip")
    assert len(m1["sources"]) == 2


def test_two_mappings_that_share_a_key_fill_one_row_and_a_refresh_of_either_keeps_the_other(store):
    """Before this change the second mapping's import erased the fields the first one filled. The plan does not name the
    required name, so a preview and a job that check its rows as whole new rows refuse each one; a plan row that no
    stored row holds is such a new row, and preview counts it as the job does."""
    create_modules(store)
    import_with(store, "catalogue", save_export(store, "catalogue", {"modules": [
        {"id": "m1", "name": "Soil basics", "credits": 3}]}))
    plan = save_export(store, "plan", {"units": [{"id": "m1", "kind": "core", "hours": 40}, {"id": "m9", "kind": "trip"}]})
    preview = ask(store, mode="preview", source_ref=plan, mapping="plan")
    done = import_with(store, "plan", plan)
    set_field(store, "m1", {"note": "bring boots"})
    import_with(store, "catalogue", save_export(store, "catalogue-newer", {"modules": [
        {"id": "m1", "name": "Soil basics", "credits": 4}]}))

    m1 = rows(store)[key_of(store, "m1")]
    assert {name: m1.get(name) for name in ("name", "credits", "kind", "hours", "note")} == {
        "name": "Soil basics", "credits": 4, "kind": "core", "hours": 40, "note": "bring boots"}
    assert len(m1["sources"]) == 3 and len(rows(store)) == 1
    refused = {code: (found["rows"], [entry["at"] for entry in found["first"]])
               for code, found in preview["would_reject"].items()}
    assert (preview["would_match_stored"], preview["would_insert"], refused) == (
        1, 0, {"SCHEMA_REQUIRED_FIELD": (1, ["name"])})
    assert (done["rows"]["updated"], done["rows"]["inserted"], done["rows"]["rejected"]) == (1, 0, 1)
    assert [(entry["code"], entry["at"]) for entry in done["rejections"]] == [("SCHEMA_REQUIRED_FIELD", "name")]


def test_a_named_field_that_the_newer_export_lacks_is_cleared(store):
    """A merge that also kept named fields would leave a stale value that the newer export no longer states."""
    create_modules(store)
    import_with(store, "catalogue", save_export(store, "catalogue", {"modules": [
        {"id": "m1", "name": "Soil basics", "credits": 3}]}))
    set_field(store, "m1", {"note": "bring boots"})
    import_with(store, "catalogue", save_export(store, "catalogue-newer", {"modules": [
        {"id": "m1", "name": "Soil basics"}]}))

    m1 = rows(store)[key_of(store, "m1")]
    assert "credits" not in m1
    assert (m1["name"], m1["note"]) == ("Soil basics", "bring boots")


def test_a_new_start_time_does_not_keep_the_offset_of_another_file(store):
    """A kept offset would read the new instant in the old place and put the lesson on the next day, unflagged."""
    times = "    starts_at: {type: datetime, offset: utc_offset}\n    utc_offset: {type: string}\n"
    create_modules(store, fields=FIELDS + times)
    both = {"rows": "modules[]", "fields": {"module_id": "id", "name": "name", "starts_at": "at", "utc_offset": "offset"}}
    instant = {"rows": "modules[]", "fields": {"module_id": "id", "starts_at": "at"}}
    offsets = []
    for name, mapping, module in (
        ("abroad", both, {"id": "m1", "name": "Soil basics", "at": "2026-05-04T08:00:00Z", "offset": "+09:00"}),
        ("same", instant, {"id": "m1", "at": "2026-05-04T08:00:00Z"}),
        ("same-otherwise-written", instant, {"id": "m1", "at": "2026-05-04T08:00:00.000+00:00"}),
        ("moved", instant, {"id": "m1", "at": "2026-06-01T20:00:00Z"}),
    ):
        import_with(store, mapping, save_export(store, name, {"modules": [module]}), format="json-document")
        offsets.append(rows(store)[key_of(store, "m1")].get("utc_offset"))

    assert offsets == ["+09:00", "+09:00", "+09:00", None]


@pytest.mark.parametrize("declared, stated, remark", [
    (False, False, "bring boots"), (True, False, "bring boots"), (True, True, "from the school")])
def test_a_log_rows_heading_note_survives_a_refresh_unless_the_file_states_it(
    store, declared, stated, remark,
):
    """The note sits in the entry's heading, outside the fields, so a merge of declared fields alone erases it.

    A collection may also declare the note's field, and then a mapping that names it states the note.
    """
    create_modules(store, storage=LOG, sources=False,
                   fields=FIELDS + LOG_FIELDS + ("    remark: {type: string}\n" if declared else ""))
    import_with(store, "catalogue", save_export(store, "catalogue", {"modules": [
        {"id": "m1", "name": "Soil basics", "credits": 3}]}))
    set_field(store, "m1", {"remark": "bring boots"})
    mapping = {**CATALOGUE, "fields": {**CATALOGUE["fields"], **({"remark": "remark"} if stated else {})}}
    import_with(store, mapping, save_export(store, "catalogue-newer", {"modules": [
        {"id": "m1", "name": "Soil basics", "credits": 4, "remark": "from the school"}]}), format="json-document")

    m1 = rows(store)[key_of(store, "m1")]
    assert (m1["credits"], m1["remark"]) == (4, remark)


def test_a_retracted_row_revives_from_the_export_alone(store):
    """A merge that read the retracted version would bring back a note the person had taken out with the row."""
    create_modules(store)
    import_with(store, "catalogue", save_export(store, "catalogue", {"modules": [
        {"id": "m1", "name": "Soil basics", "credits": 3}]}))
    set_field(store, "m1", {"note": "bring boots"})
    key = key_of(store, "m1")
    version, payload = store.connection.execute(
        "SELECT row_version,payload_hash FROM items WHERE collection_id=? AND item_key=?", (CID, key)).fetchone()
    store.retract_record(CID, item_key=key, why="cancelled",
                         expected_container_hash=store.inspect_collection(CID)["lifecycle_guards"]["expected_container_hash"],
                         expected_item_version=tokens.item_version(CID, key, version, payload))
    import_with(store, "catalogue", save_export(store, "catalogue-newer", {"modules": [
        {"id": "m1", "name": "Soil basics", "credits": 3}]}))

    revived = rows(store)[key]
    assert "note" not in revived and revived["name"] == "Soil basics"


def test_a_new_log_row_still_owes_a_required_note(store):
    """Preparation fills an unstated note with nothing, so a check for its absence let a required note be empty."""
    create_modules(store, storage=LOG, sources=False,
                   fields=FIELDS + LOG_FIELDS + "    remark: {type: string, required: true}\n")
    source = save_export(store, "catalogue", {"modules": [{"id": "m1", "name": "Soil basics"}]})
    preview = ask(store, mode="preview", source_ref=source, mapping="catalogue")
    job = ask(store, mode="start", source_ref=source, format="json-document", mapping={**CATALOGUE, "on_invalid": "skip"})
    with preview_store(store.root, store.handle):
        importer.run_jobs(store.root)
    done = ask(store, mode="status", continuation=job["continuation"])

    assert (preview["would_insert"], list(preview["would_reject"])) == (0, ["SCHEMA_REQUIRED_FIELD"])
    assert (done["rows"]["inserted"], done["rows"]["rejected"], rows(store)) == (0, 1, {})


def test_preview_counts_a_refused_key_in_each_batch_as_the_job_does(store, monkeypatch):
    """The job refuses a key once in every batch that holds it; a preview that remembers the key promised one."""
    monkeypatch.setattr(importer, "MAX_BATCH_ROWS", 2)
    create_modules(store)
    plan = save_export(store, "plan", {"units": [{"id": "m9", "hours": hours} for hours in (1, 2, 3)]})
    preview = ask(store, mode="preview", source_ref=plan, mapping="plan")
    done = import_with(store, "plan", plan)

    assert preview["would_reject"]["SCHEMA_REQUIRED_FIELD"]["rows"] == done["rows"]["rejected"] == 2


@pytest.mark.parametrize("sources", [False, True])
def test_restating_the_same_rows_writes_nothing_and_counts_each_as_restated(store, sources):
    """Before this change the restatement cleared the person's note, so every noted row was rewritten. With sources, a
    refresh that changed nothing would still write every row again only to add the newer file's link."""
    create_modules(store, sources=sources)
    modules = {"modules": [{"id": "m1", "name": "Soil basics", "credits": 3}, {"id": "m2", "name": "Animal care"}]}
    import_with(store, "catalogue", save_export(store, "catalogue", modules))
    set_field(store, "m1", {"note": "bring boots"})
    before = row_effects(store)

    done = import_with(store, "catalogue", save_export(store, "catalogue-copy", modules))

    counts = done["rows"]
    assert (counts["unchanged"], counts["updated"], counts["inserted"], counts["restated_existing"]) == (2, 0, 0, 2)
    assert row_effects(store) == before
    assert rows(store)[key_of(store, "m1")]["note"] == "bring boots"


def test_restating_rows_from_another_saved_page_writes_nothing(store):
    """A row links a page by its identity, not by its path, so a comparison by path would rewrite every row."""
    create_modules(store)
    mapping = {"fields": {"module_id": "id", "name": "name"}}

    def refresh(day, identity, name):
        page = f"Knowledge Base/Sources/modules-{day}.md"
        target = Path(store.root) / page
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"---\ntype: source\nexomem_id: {identity}\ntitle: Modules {day}\n---\n\n"
                          f"| id | name |\n| --- | --- |\n| m1 | {name} |\n", encoding="utf-8")
        done = import_with(store, mapping, page, format="markdown-table")
        return done["rows"]["updated"], rows(store)[key_of(store, "m1")]["sources"]

    monday, tuesday, friday = (str(uuid.UUID(int=number, version=4)) for number in (1, 2, 3))
    refresh("monday", monday, "Soil basics")

    assert refresh("tuesday", tuesday, "Soil basics") == (0, [f"exomem://memory/{monday}"])
    assert refresh("friday", friday, "Soil") == (1, [f"exomem://memory/{monday}", f"exomem://memory/{friday}"])


def test_a_link_that_the_file_states_is_added_though_nothing_else_changed(store):
    """The file's own link alone rewrites no row, but a check on it alone would drop a link that the file states. The
    mapping names every field, where a merge of the unnamed fields alone would replace the stored links."""
    create_modules(store)
    named = {name: name for name in ("name", "credits", "kind", "hours", "note")}
    mapping = {"rows": "modules[]", "fields": {"module_id": "id", "sources": "links", **named}}

    def refresh(name, links):
        source = save_export(store, name, {"modules": [{"id": "m1", "name": "Soil basics", "links": links}]})
        done = import_with(store, mapping, source, format="json-document")
        return done["rows"]["updated"], [link.rsplit("/", 1)[-1] for link in rows(store)[key_of(store, "m1")]["sources"]]

    first = save_export(store, "syllabus", {}).removesuffix(".json")
    refresh("a", [])

    assert refresh("b", []) == (0, ["a.json]]"])
    assert refresh("c", [f"[[{first}]]"]) == (1, ["a.json]]", "syllabus]]", "c.json]]"])


def test_a_refresh_after_the_scheme_switch_keeps_the_link_an_earlier_release_stored(store):
    """An earlier release stored a page's ref in the old scheme. The same rows read again now resolve the page's title,
    and a comparison of the ref's text alone rewrote the row and linked the page twice."""
    create_modules(store)
    mapping = {"rows": "modules[]", "fields": {"module_id": "id", "name": "name", "sources": "links"}}
    handbook = str(uuid.UUID(int=7, version=4))
    page = Path(store.root) / "Knowledge Base/Notes/Soil handbook.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(f"---\nexomem_id: {handbook}\ntitle: Soil handbook\n---\n\n# Soil handbook\n", encoding="utf-8")
    earlier = f"{context_refs.STORED_SCHEME}://memory/{handbook}"
    first = save_export(store, "catalogue", {"modules": [{"id": "m1", "name": "Soil basics", "links": [earlier]}]})
    import_with(store, mapping, first, format="json-document")
    copy = save_export(store, "catalogue-copy", {"modules": [{"id": "m1", "name": "Soil basics",
                                                              "links": ["Knowledge Base/Notes/Soil handbook.md"]}]})

    done = import_with(store, mapping, copy, format="json-document")

    assert (done["rows"]["unchanged"], done["rows"]["updated"]) == (1, 0)
    assert rows(store)[key_of(store, "m1")]["sources"] == [earlier, f"[[{first}]]"]


def test_a_direct_bulk_upsert_still_replaces_the_row(store):
    """bulk_upsert's contract replaces a restated row wholesale; the merge belongs to import jobs only."""
    create_modules(store, sources=False)
    source = save_export(store, "catalogue", {"modules": [{"id": "m1", "name": "Soil basics", "credits": 3}]})
    import_with(store, "catalogue", source)
    set_field(store, "m1", {"note": "bring boots"})

    store.bulk_upsert_records(
        CID, rows=[{"item": {"module_id": "m1", "name": "Soil basics"}}], why="replace", source=source,
        expected_container_hash=store.inspect_collection(CID)["lifecycle_guards"]["expected_container_hash"])

    assert rows(store)[key_of(store, "m1")] == {"module_id": "m1", "name": "Soil basics"}


def query_rows(writer):
    with request_scope(OWNER), preview_store(writer.root, writer.handle):
        return commands.op_record_memory(writer.root, action="query", collection=DERIVED, query=ROWS)["rows"]


def test_a_derived_collection_still_replaces_a_restated_row(derived):
    """A derived collection rebuilds from its import log, which holds each member's rows as the file supplied them.

    A merge there would make a rebuild disagree with the rows the import wrote, so a narrower mapping replaces.
    """
    writer, job = derived("narrower")
    assert finish(writer, job)["state"] == "complete"
    assert {row["device"] for row in query_rows(writer)} == {"unit-1"}
    without_device = {**SAMPLES, "fields": {name: spec for name, spec in SAMPLES["fields"].items() if name != "device"}}
    again = agent(writer, mode="start", source_ref=_preserve(writer.root, _archive(DAYS))["path"],
                  format="json-document", members="samples/*", mapping=without_device)
    assert finish(writer, again)["state"] == "complete"

    stored = query_rows(writer)
    assert len(stored) == 12 and all(row.get("device") is None and row["value"] for row in stored), stored[:1]
