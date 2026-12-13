"""A Planning item's `results` link it to the record or page where its outcome lives.

The fixtures declare `results` on the store-backed Planning collection of the writer tests, beside the
link-values log that holds the records the results name.
"""

import json

import pytest
from test_collection_link_values import (
    ALPHA,
    HIDDEN,
    K1,
    LOG,
    _ready,
    append,
    log_text,
    page,
)
from test_collection_row_references import path
from test_collection_store_writer import CID as PLAN
from test_collection_store_writer import KEY, OTHER, manifest_path, manifest_text
from test_collection_store_writer import store as store  # noqa: F401
from test_governance_egress import _external, write_rule, write_scope
from test_page_citations import publish
from test_records_bulk_upsert import EVIDENCE, _evidence

from evermatter import (
    context_refs,
    memory_refs,
    page_citations,
    planning,
    query_data,
    record_history,
    record_memory,
)
from evermatter import structured_collections as collections
from evermatter.collection_store import connection, link_values
from evermatter.collection_store.governance import OperationAuthorization
from evermatter.collection_store.preview import preview_store
from evermatter.collection_store.types import CollectionTypeError
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine import route

ALPHA_REF = memory_refs.memory_ref(ALPHA)
ROW_REF = collections.record_ref(LOG, K1)
PLAN_REF = collections.plan_ref(PLAN, KEY)
THIRD = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def world(store, monkeypatch, corpus_cache_on):
    monkeypatch.setattr(connection, "store_path", lambda root: store.handle.path)
    page(store.root, "Notes/Alpha.md", "Alpha", ALPHA)
    publish(store.root)
    store.create_collection(path("Log"), log_text(), why="declare", scaffold=False)
    declared = manifest_text("planning").replace(
        "    area: {type: string}\n",
        "    area: {type: string}\n    results: {type: array, items: {type: link}}\n"
        "    motivation: {type: array, items: {type: link}}\n")
    store.create_collection(manifest_path("planning"), declared, why="declare", scaffold=False)
    append(store, {}, key=K1)
    return store


def plan_item(store, **item):
    return store.append_record(PLAN, item={"title": "Ship it", "kind": "outcome", **item}, item_key=KEY, why="plan")


def complete(store, added, **changes):
    guards = store.inspect_collection(PLAN)["lifecycle_guards"]
    return store.update_record(
        PLAN, item_key=KEY, changes={"status": "completed", "commitment": "committed", "horizon": "week", **changes},
        expected_item_version=added["after_item_hash"], expected_container_hash=guards["expected_container_hash"],
        why="done")


def _ready_both(store):
    _ready(store, PLAN)
    _ready(store, LOG)


def stored_results(store):
    return json.loads(store._item(PLAN, KEY)["values_json"]).get("results")


def citations_of(store, ref):
    with request_scope(owner_principal()):
        return page_citations.inbound_citations(ref, store.root)


def test_a_planning_query_shows_the_owner_a_result_that_names_no_page_and_names_its_field(world):
    """A Planning reply has an exact key set, so a dropped or unvalidated mark would fail its egress check."""
    plan_item(world, results=["Alpha", "Not written yet"])
    with request_scope(owner_principal()), preview_store(world.root, world.handle):
        result = planning.query(world.root, PLAN)
    assert result["rows"][0]["results"] == [ALPHA_REF, "Not written yet"]
    assert result["links_without_page"]["values"] == ["Not written yet"]


def test_a_long_saved_text_keeps_the_planning_reply_within_its_bound_and_is_listed_cut(world):
    """The note is added after the page is sized, so listing a long value in full pushed the reply past its bound."""
    long_text = "Outcome notes not written yet " * 800
    plan_item(world, results=[long_text])
    with request_scope(owner_principal()), preview_store(world.root, world.handle):
        result = planning.query(world.root, PLAN)
    assert result["rows"][0]["results"] == [long_text]
    listed = result["links_without_page"]
    assert listed["count"] == 1
    assert listed["values"] == [long_text[:120] + "…"]


def test_a_full_records_page_leaves_room_for_the_saved_link_values_it_lists(world):
    """The list was added after the page was sized to the reply's bound, so a full page passed the bound."""
    _evidence(world.root)
    guards = world.inspect_collection(LOG)["lifecycle_guards"]
    rows = [{"item": {"label": f"{n:03d}", "page": f"Not written yet {n:03d} " + "x" * 560}} for n in range(150)]
    with request_scope(owner_principal()):
        world.bulk_upsert_records(LOG, rows=rows, why="import", source=EVIDENCE,
                                  expected_container_hash=guards["expected_container_hash"])
    with request_scope(owner_principal()), preview_store(world.root, world.handle):
        reply = record_memory.record_memory(world.root, "query", collection=LOG, limit=1000)
    assert reply["truncated"] and reply["links_without_page"]["count"] > 20  # a full page, listed at the most
    listed = json.dumps({"links_without_page": reply["links_without_page"]}, ensure_ascii=False, separators=(",", ":"))
    # `rendered` is the page as the bound measures it.
    assert len(reply["rendered"].encode()) + len(listed.encode()) <= query_data.MAX_RESPONSE_BYTES


def test_a_planning_query_links_the_owner_to_a_row_that_a_result_names(world):
    """The flat query had no row lookup, so the ref of an existing record read as saved text that named nothing."""
    plan_item(world, results=["Alpha", ROW_REF])
    with request_scope(owner_principal()), preview_store(world.root, world.handle):
        result = planning.query(world.root, PLAN)
    assert result["rows"][0]["results"] == [ALPHA_REF, ROW_REF]
    assert result["links_without_page"] is None


def test_a_planning_query_links_a_restricted_reader_to_a_row_it_may_read(world):
    """Without a row lookup a restricted reader lost every row ref, even to a row it may read."""
    plan_item(world, results=["Alpha", ROW_REF])
    with request_scope(_external()), preview_store(world.root, world.handle):
        result = planning.query(world.root, PLAN)
    assert result["rows"][0]["results"] == [ALPHA_REF, ROW_REF]


def withhold_row(store, ref):
    """Withhold the row that `ref` names from `_external()` readers."""
    write_scope(store.root, paths="Unrelated/**")
    scope = store.root / "Knowledge Base/_Governance/scopes/patterns.yaml"
    scope.write_text(scope.read_text() + f'refs: ["{ref}"]\n')
    write_rule(store.root, ceiling=0)


def test_a_planning_query_gives_a_restricted_reader_no_ref_to_a_row_withheld_from_them(world):
    """The row lookup must decide each row as a session does, or a guest would read refs to every row."""
    withhold_row(world, ROW_REF)
    plan_item(world, results=["Alpha", ROW_REF])
    with request_scope(_external()), preview_store(world.root, world.handle):
        result = planning.query(world.root, PLAN)
    assert result["rows"][0]["results"] == [ALPHA_REF]
    assert K1 not in json.dumps(result)


def test_a_planning_query_reads_a_ref_to_a_collection_that_cannot_be_read_as_withheld(world, monkeypatch):
    """Only a missing collection read as withheld, so one linked collection that could not be read failed the query."""
    plan_item(world, results=["Alpha", ROW_REF])
    read = CollectionWriter._collection_manifest

    def broken(writer, row):
        if row["collection_id"] == LOG:
            raise CollectionTypeError("COLLECTION_TYPE_VERSION_MISMATCH", "collection type differs from release")
        return read(writer, row)

    monkeypatch.setattr(CollectionWriter, "_collection_manifest", broken)
    with request_scope(_external()), preview_store(world.root, world.handle):
        result = planning.query(world.root, PLAN)
    assert result["rows"][0]["results"] == [ALPHA_REF]


def test_a_planning_query_decides_each_linked_row_when_they_cannot_be_decided_together(world, monkeypatch):
    """A batch that stopped withheld every row it asked for, so a guest lost refs to rows it may read."""
    plan_item(world, results=["Alpha", ROW_REF])
    together = OperationAuthorization.released_rows

    def stopped(operation, cid, row_ids):
        if cid == LOG:
            raise collections.CollectionError("RELEASE_LIMIT", "too many rows to decide together")
        return together(operation, cid, row_ids)

    monkeypatch.setattr(OperationAuthorization, "released_rows", stopped)
    with request_scope(_external()), preview_store(world.root, world.handle):
        result = planning.query(world.root, PLAN)
    assert result["rows"][0]["results"] == [ALPHA_REF, ROW_REF]


# An area names an area item, and a parent names the outcome an initiative serves.
HIERARCHY = pytest.mark.parametrize(("field", "target", "child"), [("area", "area", "outcome"),
                                                                    ("parent", "outcome", "initiative")])


@HIERARCHY
def test_items_that_name_one_item_in_either_scheme_read_as_naming_one_item(world, monkeypatch, field, target, child):
    """An item written before the scheme switch names its area or parent in the old scheme, and one written after it
    in the new one. A filter in either spelling found only one of the two, and a grouping split the named item."""
    world.append_record(PLAN, item={"title": "Named", "kind": target}, item_key=KEY, why="plan")
    written = {key: world.append_record(PLAN, item={"title": title, "kind": child, field: spell(PLAN_REF)},
                                        item_key=key, why="plan")
               for key, spell, title in ((OTHER, context_refs.stored, "Written before"), (THIRD, str, "Written after"))}
    # A release between the scheme switch and this fix kept a new-scheme ref as the caller wrote it.
    kept = "44444444-4444-4444-8444-444444444444"
    with monkeypatch.context() as released:
        released.setattr(link_values, "reference_fields", lambda manifest: frozenset(), raising=False)
        world.append_record(PLAN, item={"title": "Kept as written", "kind": child, field: str(PLAN_REF)},
                            item_key=kept, why="plan")
    raw = {key: json.loads(world._item(PLAN, key)["values_json"])[field] for key in (OTHER, THIRD, kept)}
    assert raw == {OTHER: context_refs.stored(PLAN_REF), THIRD: context_refs.stored(PLAN_REF), kept: str(PLAN_REF)}
    naming = sorted([OTHER, THIRD, kept])

    with request_scope(owner_principal()), preview_store(world.root, world.handle):
        for spell in (str, context_refs.stored):
            rows = planning.query(world.root, PLAN, filters=[{"column": field, "op": "eq", "value": spell(PLAN_REF)}],
                                  columns=["plan_id", field])["rows"]
            assert sorted(row["plan_id"] for row in rows) == naming
            assert {row[field] for row in rows} == {str(PLAN_REF)}
        grouped = planning.query(world.root, PLAN, aggregate=f"group:{field}")["aggregate"]["groups"]
    assert [group for group in grouped if group["value"] is not None] == [{"value": str(PLAN_REF), "count": 3}]

    with request_scope(owner_principal()):
        for spell in (str, context_refs.stored):
            rows = route.run(world, PLAN, {"version": 1, "select": ["item_key", field],
                                           "where": {"field": field, "op": "eq", "value": spell(PLAN_REF)}},
                             facade_profile="planning")["rows"]
            assert sorted(row["item_key"] for row in rows) == naming
            assert {row[field] for row in rows} == {str(PLAN_REF)}
        grouped = route.run(world, PLAN, {"version": 1, "group_by": [{"field": field}],
                                          "aggregates": {"n": {"op": "count"}}}, facade_profile="planning")["groups"]
    assert [group for group in grouped if field in group] == [{field: str(PLAN_REF), "n": 3}]

    guards = world.inspect_collection(PLAN)["lifecycle_guards"]
    with request_scope(owner_principal()):
        world.update_record(PLAN, item_key=OTHER, changes={"title": "Renamed"}, why="rename",
                            expected_item_version=written[OTHER]["after_item_hash"],
                            expected_container_hash=guards["expected_container_hash"])
        with preview_store(world.root, world.handle):
            [revision] = record_history.read(world.root, PLAN, item_key=OTHER, semantic_profile="planning")["revisions"]
    assert revision["prior"]["values"][field] == str(PLAN_REF)


def statements_of_a_planning_query(store, who):
    """The statements of a second query in a row, so caches that the writes before it dropped are warm again."""
    statements = []
    for trace in (None, statements.append):
        store.handle.connection.set_trace_callback(trace)
        try:
            with request_scope(who), preview_store(store.root, store.handle):
                planning.query(store.root, PLAN)
        finally:
            store.handle.connection.set_trace_callback(None)
    return len(statements)


# A ref that an earlier release stored spells the stored scheme; it reads like an emitted one.
SPELLINGS = pytest.mark.parametrize("spell", [str, context_refs.stored], ids=["emitted", "stored"])


@SPELLINGS
def test_a_planning_query_looks_up_the_rows_its_results_name_together(world, spell):
    """The columns were inferred one row at a time, so each ref that named no row the reader may read cost a lookup."""
    row_ref = spell(ROW_REF)
    withhold_row(world, row_ref)
    missing = [spell(collections.record_ref(LOG, f"00000000-0000-4000-8000-0000000000d{n}"))
               for n in range(3)]
    plan_item(world, results=[row_ref, missing[0]])
    # Two rows name refs before the first count: inference decides the first row's links alone, then later
    # rows in batches that double, so the third row falls in the second row's batch and must add no lookup.
    world.append_record(PLAN, item={"title": "Ship ot", "kind": "outcome", "results": [row_ref, missing[1]]},
                        item_key=OTHER, why="plan")
    third = world.append_record(PLAN, item={"title": "Ship th", "kind": "outcome"}, item_key=THIRD, why="plan")
    two = statements_of_a_planning_query(world, _external())
    guards = world.inspect_collection(PLAN)["lifecycle_guards"]
    world.update_record(PLAN, item_key=THIRD, changes={"results": [row_ref, missing[2]]},
                        expected_item_version=third["after_item_hash"],
                        expected_container_hash=guards["expected_container_hash"], why="link")
    assert statements_of_a_planning_query(world, _external()) == two


def ancestors_of_a_child(store, who, **parent):
    """A Planning query of one initiative under the outcome `plan_item` adds, with its ancestors, as `who`."""
    plan_item(store, **parent)
    store.append_record(PLAN, item={"title": "Build it", "kind": "initiative", "parent": PLAN_REF}, item_key=OTHER,
                        why="plan")
    with request_scope(who), preview_store(store.root, store.handle):
        return planning.query(store.root, PLAN, filters=[{"column": "plan_id", "op": "eq", "value": OTHER}],
                              hierarchy_mode="ancestors")


def test_a_hierarchy_node_gives_a_restricted_reader_no_link_to_a_page_withheld_from_them(world):
    """A node carried the stored values of each plan above the row, so a guest read the ref of a withheld page."""
    page(world.root, "Private/Secret.md", "Secret", HIDDEN)
    publish(world.root)
    write_scope(world.root, paths="Private/**")
    write_rule(world.root, ceiling=0)
    result = ancestors_of_a_child(world, _external(), results=[memory_refs.memory_ref(HIDDEN), "Alpha"])
    nodes = {node["plan_id"]: node for node in result["hierarchy"]["nodes"]}
    assert nodes[KEY]["results"] == [ALPHA_REF]
    assert HIDDEN not in json.dumps(result)


def test_a_hierarchy_node_lists_to_the_owner_a_result_that_names_no_page(world):
    """Only the rows' texts were listed, so a node showed saved text that the reply did not name as such."""
    result = ancestors_of_a_child(world, owner_principal(), results=["Not written yet"])
    nodes = {node["plan_id"]: node for node in result["hierarchy"]["nodes"]}
    assert nodes[KEY]["results"] == ["Not written yet"]
    assert result["links_without_page"]["values"] == ["Not written yet"]


def test_results_are_stored_as_refs_and_the_outcome_lists_the_plan_item(world):
    plan_item(world, results=["Alpha", ROW_REF])
    # The row holds each ref in the stored spelling; a read emits it in the current scheme.
    assert stored_results(world) == context_refs.stored_values([ALPHA_REF, ROW_REF])
    _ready_both(world)
    expected = {"profile": "planning", "collection": PLAN, "collection_title": "Work", "label": "Ship it",
                "ref": PLAN_REF, "field": "results"}
    assert citations_of(world, ALPHA_REF)["items"] == [expected]
    assert citations_of(world, ROW_REF)["items"] == [expected]


def test_more_than_sixteen_results_are_refused_before_anything_is_stored(world):
    refs = [memory_refs.memory_ref(f"00000000-0000-4000-8000-{index:012d}") for index in range(17)]
    with pytest.raises(collections.CollectionError, match="INVALID_PLAN.*16"):
        plan_item(world, results=refs)
    assert world._item(PLAN, KEY) is None


def test_completing_an_item_without_a_result_commits_and_reports_no_result_linked(world):
    added = plan_item(world)
    done = complete(world, added)
    assert done["outcome"] == "committed" and "no_result_linked" in done


def test_completing_an_item_that_links_a_result_reports_nothing(world):
    added = plan_item(world, results=["Alpha"])
    assert "no_result_linked" not in complete(world, added)


def test_a_status_that_the_registry_does_not_class_as_done_is_not_a_completion(world):
    """`cancelled` is class `dropped`, so closing an item that way is not a missing result."""
    added = plan_item(world)
    guards = world.inspect_collection(PLAN)["lifecycle_guards"]
    dropped = world.update_record(
        PLAN, item_key=KEY, changes={"status": "cancelled"}, expected_item_version=added["after_item_hash"],
        expected_container_hash=guards["expected_container_hash"], why="drop")
    assert dropped["outcome"] == "committed" and "no_result_linked" not in dropped


def test_motivation_declared_with_link_items_stays_memory_refs_only_and_is_cited(world):
    """Write behaviour is unchanged: a title is refused as before. A memory ref is indexed like a link."""
    with pytest.raises(collections.CollectionError, match="motivation reference is invalid"):
        plan_item(world, motivation=["Alpha"])
    plan_item(world, motivation=[ALPHA_REF])
    _ready_both(world)
    [cited] = citations_of(world, ALPHA_REF)["items"]
    assert (cited["ref"], cited["field"]) == (PLAN_REF, "motivation")


@SPELLINGS
def test_an_update_that_names_the_stored_result_by_its_title_is_refused_as_no_change(world, spell):
    """The title becomes the ref already stored, so committing it would add a version that changes nothing."""
    added = plan_item(world, results=[spell(ALPHA_REF)])
    guards = world.inspect_collection(PLAN)["lifecycle_guards"]
    with pytest.raises(collections.CollectionError, match="does not change authored state"):
        world.update_record(
            PLAN, item_key=KEY, changes={"results": ["Alpha"]}, expected_item_version=added["after_item_hash"],
            expected_container_hash=guards["expected_container_hash"], why="same result")
    assert world._item(PLAN, KEY)["row_version"] == 1
