"""Exact Records title pages release only rows already admitted collection-wide."""

import datetime as dt
import shutil
import sqlite3
import time
import unicodedata
from contextlib import closing
from pathlib import Path

import pytest
from test_agent_tool_surface import _call, _session
from test_collection_store_service import _served_vault, coordinator, offline_create
from test_collection_store_writer import CID, KEY, OTHER, manifest_text
from test_collection_store_writer import store as store
from test_governance_egress import _external, _gov_dir, write_rule, write_scope
from test_record_memory_query_route import refusal, tool
from test_restructure import make_store_work

from evermatter import commands, record_currency, records, server, writer_lease
from evermatter import structured_collections as collections
from evermatter.collection_store import (
    index_migrations,
    ownership,
    snapshot,
    title_fold,
    title_index_failure,
    title_lookup,
    tokens,
)
from evermatter.collection_store.native_operands import scalar_operand
from evermatter.collection_store.query_indexes import folded_index
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine.runtime import QueryLimits

TWIN = "6f1c2d01-5c0f-4f8e-9a51-4a438d0b6b4a"
TITLE = "The Glass Harbor"
#: The ready plan's hash for the manifest below, recorded before the folded key existed: a collection without
#: a folded key must keep it, so no existing store is rebuilt by the release that adds the key.
UNFOLDED_PLAN_HASH = "81490bdc069e7241cc642b90b17bd18fdf0c0bccd7832742dd0b2a9840ad7ca1"


def manifest(cid, name, *, classification="", title_lookup=True, indexed=True):
    declaration = "title_lookup:\n  field: work_name\n  details: [edition]\n" if title_lookup else ""
    indexes = "indexes:\n  by_title:\n    keys: [{field: work_name}]\n" if indexed else ""
    return f"""---
type: collection
exomem_id: {cid}
title: {name}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
{indexes}{declaration}item_schema:
  natural_key: [edition]
  fields:
    work_name: {{type: string, required: true{classification}}}
    edition: {{type: string, required: true}}
---
"""


def create(store, cid, name, **kwargs):
    return store.create_collection(f"Knowledge Base/Records/{name}/_collection.md", manifest(cid, name, **kwargs),
                                   why="Start the catalogue", scaffold=False)


def add(store, cid, edition, title=TITLE):
    return store.append_record(cid, item={"work_name": title, "edition": edition}, why="Catalogue a work")


def lookup(store, *, who=None, title=TITLE, **kwargs):
    return tool(store, "record_memory", owner_principal(surface="mcp") if who is None else who,
                action="find_title", title=title, **kwargs)


@pytest.fixture(autouse=True)
def owner():
    with request_scope(owner_principal(surface="mcp")):
        yield


def test_exact_namesakes_keep_provenance_and_resume_across_collections(store):
    create(store, CID, "Archive")
    create(store, TWIN, "Editions")
    add(store, CID, "First")
    add(store, CID, "Long", TITLE + " revisited")
    add(store, TWIN, "Second")
    first = lookup(store, limit=1)
    assert "next_cursor" in first, first
    second = lookup(store, limit=1, continuation=first["next_cursor"])
    rows = first["matches"] + second["matches"]
    assert [row["details"]["edition"] for row in rows] == ["First", "Second"]
    assert [row["collection"]["title"] for row in rows] == ["Archive", "Editions"]
    assert {collections.parse_record_ref(row["record_ref"])[0] for row in rows} == {CID, TWIN}
    assert all(row["title"] == TITLE for row in rows)
    assert first["coverage"] == second["coverage"] == "complete"
    assert "next_cursor" not in second
    assert lookup(store, collection="Editions")["matches"] == rows[1:]


def test_a_retired_collection_offers_its_rows_only_to_a_lookup_that_names_it(store):
    """Catches a title found twice after a merge, which left each row in the collection it retired, and a retired
    collection counted as one that the lookup could not check."""
    create(store, CID, "Archive")
    create(store, TWIN, "Editions")
    create(store, OTHER, "Plain", title_lookup=False)
    add(store, CID, "First")
    add(store, TWIN, "Second")
    archive, plain = (make_store_work(store, created=False, collection_id=cid) for cid in (CID, OTHER))

    def found(**named) -> tuple[list[tuple[str, bool]], str]:
        result = lookup(store, **named)
        return [(row["details"]["edition"], row["collection"].get("retired", False)) for row in result["matches"]], result["coverage"]

    assert found() == ([("First", False), ("Second", False)], "partial")
    for work in (archive, plain):
        work.restructure(steps=[{"step": "retire"}])
    assert found() == ([("Second", False)], "complete")
    assert found(collection=CID) == found(collection="Archive") == ([("First", True)], "complete")
    for work in (archive, plain):
        work.restructure(steps=[{"step": "restore"}])
    assert found() == ([("First", False), ("Second", False)], "partial")


def dated(store, monkeypatch, extra=""):
    """One edition whose reprint date passed since it was catalogued; ``extra`` declares one more field, `shelf`."""
    declared = manifest(CID, "Archive").replace("details: [edition]", "details: [edition, reprint_on]")
    store.create_collection("Knowledge Base/Records/Archive/_collection.md",
                            declared.removesuffix("---\n") + f"    reprint_on: {{type: date}}\n{extra}---\n",
                            why="Start the catalogue", scaffold=False)
    store.append_record(CID, item={"work_name": TITLE, "edition": "First", "reprint_on": "2099-02-10"},
                        why="Catalogue a work")
    monkeypatch.setattr(record_currency, "_now", lambda: dt.datetime.fromisoformat("2099-03-01T12:00:00+00:00"))


def test_a_match_says_when_its_row_last_changed_and_that_its_date_passed_since(store, monkeypatch):
    """The failure this catches: a match read as current although its date passed since anyone touched the row."""
    dated(store, monkeypatch)
    [match] = lookup(store)["matches"]
    assert match["changed"] == tool(store, "record_memory", action="query", collection=CID)["rows"][0]["changed"]
    assert match["date_passed"] == [
        f"reprint_on 2099-02-10 has passed since this row last changed ({match['changed'][:10]})"]


@pytest.mark.parametrize("shelf, value, changed, said", [
    ("{type: link}", "[[Harbour shelf]]", record_currency.WITHHELD, None),
    ("{type: string, classification: location}", "Harbour shelf", None, record_currency.WHOLE_ROWS_ONLY),
], ids=["a link the match does not show", "a field the reader may not read"])
def test_a_match_tells_another_audience_nothing_of_a_write_it_may_not_see(store, monkeypatch, shelf, value, changed, said):
    """The failure this catches: the age of a match telling a reader that a link or field it may not see was edited."""
    dated(store, monkeypatch, f"    shelf: {shelf}\n")
    before = lookup(store, who=_external())
    [match] = before["matches"]
    assert (match.get("changed"), before.get("row_ages")) == (changed, said) and "date_passed" not in match
    [row] = tool(store, "record_memory", action="query", collection=CID)["rows"]
    tool(store, "record_memory", action="update", collection=CID, item_id=row["id"], changes={"shelf": value},
         why="Shelve the work")
    assert lookup(store, who=_external()) == before


def test_mixed_row_admission_returns_only_covered_collections(store):
    create(store, CID, "Archive")
    create(store, TWIN, "Editions")
    add(store, CID, "First")
    held = add(store, TWIN, "Second")
    write_scope(store.root, paths="Records/unused/**")
    scope = _gov_dir(store.root) / "scopes" / "patterns.yaml"
    ref = collections.record_ref(TWIN, held["item_key"])
    scope.write_text(scope.read_text() + f'refs: ["{ref}"]\n')
    write_rule(store.root, ceiling=0)

    result = lookup(store, who=_external())
    assert result["coverage"] == "partial"
    assert [row["details"]["edition"] for row in result["matches"]] == ["First"]


def test_hidden_title_answers_as_a_collection_not_set_up(store):
    create(store, CID, "Archive")
    create(store, TWIN, "Editions", classification=", classification: location")
    create(store, OTHER, "Plain", title_lookup=False)
    add(store, CID, "First")
    add(store, TWIN, "Second")

    result = lookup(store, who=_external())
    assert result["coverage"] == "partial"
    assert "2 Records collections are not set up for exact-title lookup" in result["summary"]
    assert [row["details"]["edition"] for row in result["matches"]] == ["First"]
    hidden, plain = (lookup(store, who=_external(), collection=name) for name in ("Editions", "Plain"))
    assert hidden == plain
    assert hidden["diagnostics"]["code"] == "TITLE_LOOKUP_NOT_SET_UP"


def test_a_miss_counts_visible_collections_not_set_up_for_title_lookup(store):
    create(store, CID, "Archive")
    create(store, TWIN, "Plain", title_lookup=False)
    add(store, TWIN, "Second")

    result = lookup(store)
    assert result["coverage"] == "partial" and result["matches"] == []
    assert "1 Records collection is not set up for exact-title lookup" in result["summary"]
    only = lookup(store, collection="Plain")
    assert only["coverage"] == "unavailable"
    assert only["diagnostics"]["code"] == "TITLE_LOOKUP_NOT_SET_UP"
    assert "Retry" not in only["summary"]


def test_a_file_collection_is_counted_and_named_as_unable_to_use_title_lookup(store, monkeypatch):
    monkeypatch.setattr("evermatter.records._capture_sweep_carrier", lambda *a, **kw: None)
    monkeypatch.setattr("evermatter.records._due_state_carrier", lambda *a, **kw: None)
    records.create_collection(store.root, "Knowledge Base/Records/Legacy/_collection.md",
                              manifest_text("records").replace(CID, KEY), why="legacy fixture", scaffold=True)
    create(store, CID, "Archive")
    create(store, TWIN, "Work")  # The legacy file collection's title.

    result = lookup(store)
    assert result["coverage"] == "partial" and result["matches"] == []
    assert "1 Records collection cannot use exact-title lookup" in result["summary"]
    for step, coverage in (("retire", "complete"), ("restore", "partial")):
        commands.op_record_memory(store.root, "restructure", collection=KEY, steps=[{"step": step}], why="set aside")
        assert lookup(store)["coverage"] == coverage, "a retired file collection holds nothing that the lookup misses"
    named = lookup(store, collection="Knowledge Base/Records/Legacy/_collection.md")
    assert named["diagnostics"]["code"] == "TITLE_LOOKUP_UNSUPPORTED"
    shared = refusal(store, "record_memory", action="find_title", title=TITLE, collection="Work")
    assert shared["code"] == "AMBIGUOUS_COLLECTION", shared


def test_an_unknown_collection_is_refused_as_not_found(store):
    create(store, CID, "Archive")
    error = refusal(store, "record_memory", action="find_title", title=TITLE, collection="Nonexistent")
    assert error["code"] == "COLLECTION_NOT_FOUND", error


@pytest.mark.parametrize("role", ["title", "detail"])
def test_lookup_declaration_cannot_shadow_the_identity_field(store, role):
    original = manifest(CID, "Archive")
    if role == "title":
        invalid = original.replace("work_name", "item_key")
    else:
        invalid = original.replace("edition", "item_key")
    with pytest.raises(collections.CollectionError, match="INVALID_TITLE_LOOKUP.*item_key"):
        store.create_collection("Knowledge Base/Records/Archive/_collection.md", invalid,
                                why="Start the catalogue", scaffold=False)


def test_a_title_lookup_without_a_declared_index_is_accepted_and_counted_as_not_set_up(store):
    """The exact lookup reads a title index, so a declaration without one says so instead of failing to save."""
    create(store, CID, "Archive")
    create(store, TWIN, "Editions", indexed=False)
    add(store, CID, "First")
    add(store, TWIN, "Second")

    result = lookup(store)
    assert [row["details"]["edition"] for row in result["matches"]] == ["First"]
    assert result["coverage"] == "partial"
    assert "1 Records collection is not set up for exact-title lookup" in result["summary"]
    only = lookup(store, collection="Editions")
    assert only["diagnostics"]["code"] == "TITLE_LOOKUP_NOT_SET_UP"
    assert "one-field index" in only["summary"] and "could not be checked" not in only["summary"]


def derive_title_folds(monkeypatch, field="work_name"):
    """Stand in for the release that derives a folded key from `title_lookup`: this release derives none."""
    monkeypatch.setattr(index_migrations, "derived_folds",
                        lambda data: (folded_index(field),) if "title_lookup" in data else ())


def mappings(store, cid=CID):
    return store.connection.execute("SELECT generation,state FROM query_projection_mappings WHERE collection_id=? "
                                    "ORDER BY generation", (cid,)).fetchall()


def build_folded(store, cid=CID, *, between=lambda: None):
    assert store.begin_folded_build(cid)
    for _ in range(40):
        between()
        if store.backfill_query_indexes(cid, limit=1):
            return index_migrations.ready_plan(store.connection, cid)
    pytest.fail("the folded build never published")


def test_a_collection_without_a_folded_key_keeps_its_plan_and_the_trigger_starts_nothing(store):
    """Defect: the release rebuilds every store's projection, or the trigger starts a build nothing asked for."""
    create(store, CID, "Archive")
    create(store, OTHER, "Plain", title_lookup=False)
    for cid in (CID, OTHER):
        add(store, cid, "First")
        ready = store.connection.execute("SELECT plan_hash,plan_json FROM query_projection_mappings WHERE collection_id=? "
                                         "AND state='ready'", (cid,)).fetchall()
        assert [row[0] for row in ready] == [UNFOLDED_PLAN_HASH]
        assert "fold" not in ready[0][1]
    before = {cid: mappings(store, cid) for cid in (CID, OTHER)}
    assert index_migrations.folded_due(store.connection) == ()
    assert [store.begin_folded_build(cid) for cid in (CID, OTHER)] == [False, False]
    assert {cid: mappings(store, cid) for cid in (CID, OTHER)} == before
    assert store.connection.execute("SELECT 1 FROM store_meta WHERE key LIKE ?", (title_index_failure.PREFIX + "%",)).fetchone() is None


def test_a_manifest_that_quotes_the_title_key_is_still_due_for_its_folded_build(store, monkeypatch):
    """Defect: the due check matches manifest text instead of the parsed manifest, so a collection whose manifest
    spells the key in another valid YAML form is set up, yet never gets its folded index."""
    derive_title_folds(monkeypatch)
    declared = manifest(CID, "Archive").replace("title_lookup:", '"title_lookup":')
    store.create_collection("Knowledge Base/Records/Archive/_collection.md", declared, why="Start the catalogue",
                            scaffold=False)
    add(store, CID, "First")
    assert index_migrations.folded_due(store.connection) == (CID,)


def test_the_trigger_reads_the_store_in_a_fixed_number_of_statements(store, monkeypatch):
    """Defect: the once-per-handle check reads each collection separately, so a store with many collections makes
    the serving thread run a statement per collection on every restart."""
    derive_title_folds(monkeypatch)
    statements = []
    store.connection.set_trace_callback(statements.append)

    def check_count():
        statements.clear()
        assert index_migrations.folded_due(store.connection)
        return len(statements)

    for cid, name in ((CID, "Archive"), (OTHER, "Annex")):
        create(store, cid, name)
        add(store, cid, "First")
    first_count = check_count()
    create(store, TWIN, "Stacks")
    add(store, TWIN, "First")
    create(store, "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d", "Plain", title_lookup=False)
    assert check_count() == first_count


def test_a_folded_plan_builds_beside_writes_and_leaves_a_store_that_passes_its_checks(store, monkeypatch, tmp_path):
    """Defect: a store carrying a folded key fails its integrity or snapshot checks, drops a row written during the
    build, or builds a key under another Unicode database than the one it records."""
    derive_title_folds(monkeypatch)
    create(store, CID, "Archive")
    add(store, CID, "First")
    add(store, CID, "Second", "  the glass  HARBOR")
    add(store, CID, "Third", "Straße")
    assert index_migrations.folded_due(store.connection) == (CID,)
    appended = iter(("Fourth",))
    plan = build_folded(store, between=lambda: next(appended, None) and add(store, CID, "Fourth", "THE GLASS HARBOR"))
    (key,) = (key for index in plan.indexes for key in index.keys if key.fold is not None)
    assert (key.field, key.fold, key.unicode_version) == ("work_name", title_fold.FOLD, unicodedata.unidata_version)
    assert index_migrations.folded_due(store.connection) == ()
    add(store, CID, "Fifth")
    tag, column = plan.key_columns("work_name", title_fold.FOLD)
    _, _, folded = scalar_operand(TITLE, "string", title_fold.FOLD)
    matched = store.connection.execute(f"SELECT count(*) FROM {plan.read_relation('main')} WHERE {column}=?", (folded,)).fetchone()
    assert matched == (4,)
    assert store.connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    with snapshot.staged_store_snapshot(store.handle.path, directory=stage, deadline=time.monotonic() + 30) as artifact:
        with closing(sqlite3.connect(artifact.path, isolation_level=None)) as copied:
            assert snapshot._validate(copied, lambda: None)
    assert lookup(store)["coverage"] == "complete"


def test_the_trigger_waits_for_a_running_build_and_does_not_retry_a_plan_that_failed(store, monkeypatch):
    """Defect: the tick starts a second candidate beside a running one, or rebuilds a failing plan on every tick."""
    derive_title_folds(monkeypatch)
    create(store, CID, "Archive")
    add(store, CID, "First")
    assert store.begin_folded_build(CID)
    building = mappings(store)
    assert [state for _, state in building] == ["ready", "building"]
    assert not store.begin_folded_build(CID) and mappings(store) == building
    monkeypatch.setattr(index_migrations, "_MAX_BATCH_BYTES", 1)
    assert not store.backfill_query_indexes(CID, limit=1)
    assert [state for _, state in mappings(store)] == ["ready", "failed"]
    failed = mappings(store)
    assert not store.begin_folded_build(CID) and mappings(store) == failed
    assert index_migrations.folded_due(store.connection) == (CID,)


@pytest.mark.parametrize("cause", [title_index_failure.ROW_TOO_LARGE, title_index_failure.FOLD_FAILED])
def test_a_failed_build_records_its_cause_and_row_until_a_build_publishes(store, monkeypatch, tmp_path, cause):
    """Defect: a failed title-index build leaves nothing to say why or which row, the record changes the store's head,
    or a published build keeps a stale cause."""
    derive_title_folds(monkeypatch)
    create(store, CID, "Archive")
    first = add(store, CID, "First")["item_key"]
    poisoned = add(store, CID, "Second", "Poison")["item_key"]
    meta = "SELECT key,value FROM store_meta WHERE key IN ('commit_seq','store_head_hash') ORDER BY key"
    head = store.connection.execute(meta).fetchall()
    real = title_fold.title_fold_v1

    def fold(text):
        if text == "Poison":
            raise ValueError("this row cannot fold")
        return real(text)

    with monkeypatch.context() as failing:
        if cause == title_index_failure.ROW_TOO_LARGE:
            failing.setattr(index_migrations, "_MAX_BATCH_BYTES", 1)
        else:
            failing.setattr(title_fold, "title_fold_v1", fold)
        assert store.begin_folded_build(CID)
        assert not store.backfill_query_indexes(CID, limit=2)
    assert [state for _, state in mappings(store)] == ["ready", "failed"]
    expected = first if cause == title_index_failure.ROW_TOO_LARGE else poisoned
    assert title_index_failure.read(store.connection, CID) == {"version": 1, "code": cause, "item_key": expected}
    assert store.connection.execute(meta).fetchall() == head
    add(store, CID, "Third", "Another title")  # canonical writes go on while a candidate has failed
    stage = tmp_path / "stage"
    stage.mkdir(mode=0o700)
    with snapshot.staged_store_snapshot(store.handle.path, directory=stage, deadline=time.monotonic() + 30) as artifact:
        with closing(sqlite3.connect(artifact.path, isolation_level=None)) as copied:
            assert snapshot._validate(copied, lambda: None)
    derive_title_folds(monkeypatch, "edition")  # a manifest that derives another plan is built, and the cause clears
    build_folded(store)
    assert title_index_failure.read(store.connection, CID) is None


def test_a_manifest_cannot_declare_a_folded_index(store):
    """Defect: a folded key authored in a manifest escapes the declaration budget and the store's own fold rule."""
    declared = manifest(CID, "Archive").replace("keys: [{field: work_name}]", "keys: [{field: work_name, fold: title-v1}]")
    with pytest.raises(collections.CollectionError, match="INVALID_INDEX_DECLARATION"):
        store.create_collection("Knowledge Base/Records/Archive/_collection.md", declared, why="Start the catalogue",
                                scaffold=False)


def test_small_title_projection_does_not_read_unselected_large_values(store):
    fields = {f"annotation_{index}": "x" * 30_000 for index in range(9)}
    declared = manifest(CID, "Archive").removesuffix("---\n")
    declared += "".join(f"    {name}: {{type: string}}\n" for name in fields) + "---\n"
    store.create_collection("Knowledge Base/Records/Archive/_collection.md", declared,
                            why="Start the catalogue", scaffold=False)
    saved = store.append_record(CID, item={**fields, "work_name": TITLE, "edition": "First"}, why="Catalogue a work")
    assert saved["outcome"] == "committed"

    result = lookup(store)
    assert result["coverage"] == "complete", result
    assert [row["details"] for row in result["matches"]] == [{"edition": "First"}]


def test_oversized_match_preserves_the_valid_prefix_and_cursor(store):
    large_fields = {f"annotation_{index}": "x" * 30_000 for index in range(9)}
    declared = manifest(CID, "Archive").replace("details: [edition]",
                                               f"details: [edition, {', '.join(large_fields)}]")
    declared = declared.removesuffix("---\n")
    declared += "".join(f"    {name}: {{type: string}}\n" for name in large_fields) + "---\n"
    store.create_collection("Knowledge Base/Records/Archive/_collection.md", declared,
                            why="Start the catalogue", scaffold=False)
    store.append_record(CID, item_key=KEY, item={"work_name": TITLE, "edition": "First"}, why="Catalogue a work")
    store.append_record(CID, item_key=OTHER, item={**large_fields, "work_name": TITLE, "edition": "Second"},
                        why="Catalogue a work")

    wide = lookup(store, limit=2)
    assert wide["coverage"] == "complete", wide
    assert [row["details"]["edition"] for row in wide["matches"]] == ["First"]
    remainder = lookup(store, limit=2, continuation=wide["next_cursor"])
    assert remainder["coverage"] == "unavailable" and remainder["matches"] == []
    assert remainder["diagnostics"]["code"] == "QUERY_RESULT_TOO_LARGE"


def test_title_lookup_reads_a_detail_added_after_the_native_layout(store):
    original = manifest(CID, "Archive")
    create(store, CID, "Archive")
    before = add(store, CID, "Original")
    revised = original.replace("details: [edition]", "details: [edition, language]")
    revised = revised.removesuffix("---\n") + "    language: {type: string}\n---\n"
    store.revise_collection(
        CID, manifest_text=revised, expected_manifest_hash=tokens.manifest_hash(original),
        expected_container_hash=before["after_container_hash"], why="Add edition language",
    )
    store.append_record(CID, item={"work_name": TITLE, "edition": "Translation", "language": "Swedish"},
                        why="Catalogue a translation")
    create(store, TWIN, "Editions")
    add(store, TWIN, "Reprint")

    result = lookup(store)
    assert result["coverage"] == "complete", result
    assert {row["details"]["edition"]: row["details"].get("language") for row in result["matches"]} == {
        "Original": None, "Translation": "Swedish", "Reprint": None,
    }


def test_title_hydration_bounds_physical_payload_before_materializing_matches(store, monkeypatch):
    fields = {f"annotation_{index}": "x" * 30_000 for index in range(4)}
    declared = manifest(CID, "Archive").replace("details: [edition]",
                                               f"details: [edition, {', '.join(fields)}]")
    declared = declared.removesuffix("---\n") + "".join(f"    {name}: {{type: string}}\n" for name in fields) + "---\n"
    store.create_collection("Knowledge Base/Records/Archive/_collection.md", declared,
                            why="Start the catalogue", scaffold=False)
    store.append_record(CID, item_key=KEY, item={"work_name": TITLE, "edition": "00"}, why="Catalogue a work")
    for index in range(1, 13):
        store.append_record(CID, item_key=f"22222222-2222-4222-8222-{index:012d}",
                            item={**fields, "work_name": TITLE, "edition": f"{index:02}"},
                            why="Catalogue an annotated edition")

    budget = 1024 * 1024
    monkeypatch.setattr(title_lookup, "_limits", lambda: QueryLimits(profile="records", max_state_bytes=budget))
    materialize = title_lookup._execute_arms

    def observe(*args, **kwargs):
        rows = materialize(*args, **kwargs)
        # SQLite text and blob columns dominate this page's held state.
        payload_bytes = sum(len(value) for row in rows for value in row if isinstance(value, (str, bytes)))
        assert payload_bytes <= budget
        return rows

    monkeypatch.setattr(title_lookup, "_execute_arms", observe)
    result = lookup(store, limit=100)
    assert result["coverage"] == "complete", result
    assert [row["details"]["edition"] for row in result["matches"]] == ["00"]
    assert result["next_cursor"]


def test_oversized_enum_metadata_preserves_the_valid_prefix_and_cursor(store, monkeypatch):
    choice = "x" * 30_000
    fields = [f"annotation_{index}" for index in range(9)]
    declared = manifest(CID, "Archive").replace("details: [edition]", f"details: [{', '.join(fields)}]")
    declarations = [f"    {fields[0]}: {{type: enum, enum: &choices [{choice}]}}\n"]
    declarations.extend(f"    {name}: {{type: enum, enum: *choices}}\n" for name in fields[1:])
    declared = declared.removesuffix("---\n") + "".join(declarations) + "---\n"
    store.create_collection("Knowledge Base/Records/Archive/_collection.md", declared,
                            why="Start the catalogue", scaffold=False)
    store.append_record(CID, item_key=KEY, item={"work_name": TITLE, "edition": "Original"},
                        why="Catalogue an edition")
    store.append_record(CID, item_key=OTHER,
                        item={"work_name": TITLE, "edition": "Annotated", **dict.fromkeys(fields, choice)},
                        why="Catalogue an annotated edition")
    monkeypatch.setattr(title_lookup, "_limits", lambda: QueryLimits(profile="records", max_state_bytes=1024 * 1024))

    first = lookup(store, limit=2)
    assert first["coverage"] == "complete", first
    assert [row["details"] for row in first["matches"]] == [{}]
    remainder = lookup(store, limit=2, continuation=first["next_cursor"])
    assert remainder["coverage"] == "unavailable" and remainder["matches"] == []
    assert remainder["diagnostics"]["code"] == "QUERY_RESULT_TOO_LARGE"


def test_zero_hit_collection_change_withholds_first_page_and_continuation(store, monkeypatch):
    create(store, CID, "Archive")
    create(store, TWIN, "Editions")
    add(store, CID, "First")
    add(store, CID, "Reprint")
    before = title_lookup.lookup

    def write_before_release(writer, values, *, private):
        payload = before(writer, values, private=private)
        assert "next_cursor" in payload
        assert add(store, TWIN, "Late edition")["outcome"] == "committed"
        return payload

    monkeypatch.setattr(title_lookup, "lookup", write_before_release)
    result = lookup(store, limit=1)
    assert result["coverage"] == "unavailable"
    assert result["matches"] == []
    assert "next_cursor" not in result


def test_catalogue_overflow_refuses_before_loading_manifests(store, monkeypatch):
    create(store, CID, "Archive")
    create(store, TWIN, "Editions")
    monkeypatch.setattr(collections, "_MAX_DISCOVERY_CANDIDATES", 1)

    def fail_if_parsed(*args, **kwargs):
        pytest.fail("an uncertified catalogue reached a manifest parser")

    monkeypatch.setattr(ownership.collections, "parse_manifest_bytes", fail_if_parsed)
    result = lookup(store)
    assert result["coverage"] == "unavailable" and result["matches"] == []
    assert result["diagnostics"]["code"] == "COLLECTION_DISCOVERY_LIMIT" and "Retry" not in result["summary"]


@pytest.mark.parametrize(("title", "tag_scope"), [(TITLE, False), ("A different work", False), (TITLE, True)])
def test_lookup_statement_count_stays_batched_across_collections(store, title, tag_scope, monkeypatch):
    from evermatter.collection_store import connection

    if tag_scope:  # A tag selector makes row admission read each collection's manifest history.
        write_scope(store.root, paths="Records/unused/**")
        scope = _gov_dir(store.root) / "scopes" / "patterns.yaml"
        scope.write_text(scope.read_text() + 'tags: ["archived"]\n')

    open_reader = connection.open_query_reader
    statements = []

    def measure_reader(*args, **kwargs):
        reader = open_reader(*args, **kwargs)
        reader.set_trace_callback(statements.append)
        return reader

    def catalogue(cid, name, day, edition_format):
        declared = manifest(cid, name).replace("details: [edition]", "details: [edition, published, edition_format]")
        declared = declared.removesuffix("---\n") + (
            "    published: {type: date}\n"
            "    edition_format: {type: enum, enum: [cloth, paperback]}\n"
            "---\n"
        )
        store.create_collection(f"Knowledge Base/Records/{name}/_collection.md", declared,
                                why="Start the catalogue", scaffold=False)
        store.append_record(cid, item={"work_name": TITLE, "edition": name, "published": day,
                                      "edition_format": edition_format}, why="Catalogue a work")

    monkeypatch.setattr(connection, "open_query_reader", measure_reader)
    store.connection.set_trace_callback(statements.append)  # A sweep on the writer must not grow per collection.
    catalogue(CID, "Archive", "2020-04-05", "cloth")
    statements.clear()
    first = lookup(store, title=title)
    assert first["coverage"] == "complete", first
    first_count = len(statements)

    catalogue(TWIN, "Editions", "2021-03-09", "paperback")
    statements.clear()
    result = lookup(store, title=title)
    assert result["coverage"] == "complete", result
    if title == TITLE:
        assert [row["details"]["published"] for row in result["matches"]] == ["2020-04-05", "2021-03-09"]
        assert [row["details"]["edition_format"] for row in result["matches"]] == ["cloth", "paperback"]
    else:
        assert result["matches"] == []
    assert len(statements) == first_count


def test_public_mcp_searches_across_native_records_and_names_conflicting_arguments(tmp_path, monkeypatch):
    root = _served_vault(tmp_path, monkeypatch, manifest(CID, "Archive"))
    scaffold = Path(server.__file__).with_name("_scaffold") / "_Schema"
    shutil.copytree(scaffold, root / "Knowledge Base" / "_Schema", dirs_exist_ok=True)
    twin_manifest = tmp_path / "twin.md"
    twin_manifest.write_text(manifest(TWIN, "Editions"))
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)

    async def scenario(client):
        for collection, edition in ((CID, "First"), (TWIN, "Second")):
            written = await _call(client, "add_record", {
                "collection": collection, "item": {"work_name": TITLE, "edition": edition}, "why": "Catalogue a work",
            })
            assert "error" not in written, written
        result = await _call(client, "query_records", {"title": TITLE})
        assert result["coverage"] == "partial", result  # The vault's file collection A cannot be searched.
        assert "1 Records collection cannot use exact-title lookup" in result["summary"]
        assert {row["details"]["edition"] for row in result["matches"]} == {"First", "Second"}
        invalid = await _call(client, "query_records", {"title": TITLE, "sort_by": "edition"})
        assert invalid["error"]["code"] == "INVALID_ARGUMENT"
        assert "sort_by" in invalid["error"]["message"]

    with coordinator(tmp_path / "coordinator.sqlite"):
        assert offline_create(root, tmp_path / "c.md", "Knowledge Base/Records/Archive/_collection.md",
                              why="Start the catalogue") == 0
        assert offline_create(root, twin_manifest, "Knowledge Base/Records/Editions/_collection.md",
                              why="Start the catalogue") == 0
        try:
            _session(server.build_server(require_auth=False), scenario)
        finally:
            writer_lease.reset_managers_for_tests()
