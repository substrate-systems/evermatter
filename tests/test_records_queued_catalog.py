import pytest
from test_collection_store_writer import CID
from test_governance_egress import _gov_dir, write_rule, write_scope
from test_record_query_selection import make, query, rows
from test_record_query_selection import store as store

from exomem import request_budget
from exomem import structured_collections as collections
from exomem.collection_store import governance
from exomem.query_engine import runtime


def test_queued_items_bounds_the_cold_catalog_before_building_subjects(store, monkeypatch):
    make(store, summary=False, items=rows(2))
    arguments = {"columns": ["title"], "limit": 1, "sort_by": "title"}
    expected = query(store, **arguments)
    assert expected.total_matched == 2

    seen = []
    row_subject = governance._row_subject

    def witness(cid, contract, row):
        seen.append(row[0])
        return row_subject(cid, contract, row)

    store.handle.release_cache.states.clear()
    monkeypatch.setattr(governance, "_row_subject", witness)
    with monkeypatch.context() as short:
        short.setitem(runtime.PROFILES["records"], "max_row_visits", 1)
        with request_budget.checking(runtime.Deadline(1000).queued_checkpoint()):
            with pytest.raises(collections.CollectionError) as failure:
                query(store, **arguments)
        assert failure.value.code == "QUERY_COST_LIMIT"
        assert len(seen) <= 1

    with request_budget.checking(runtime.Deadline(1000).queued_checkpoint()):
        complete = query(store, **arguments)
    assert complete.rows == expected.rows and complete.snapshot == expected.snapshot


@pytest.mark.parametrize(("summary", "same_collection", "fitting_limit"), [
    (True, False, 7), (True, True, 16), (False, False, 6),
], ids=["summary-unrelated", "summary-same", "items-unrelated"])
def test_queued_records_bounds_held_candidate_discovery(store, monkeypatch, summary, same_collection, fitting_limit):
    from test_collection_store_summary import COPY_CID, COPY_PATH, summary_text
    from test_collection_store_writer import manifest_text

    make(store, summary=summary, items=rows(1))
    held_collection = CID
    if not same_collection:
        other = summary_text(manifest_text()).replace(CID, COPY_CID).replace("title: Work", "title: Daily")
        store.create_collection(COPY_PATH, other, why="create another collection", scaffold=False)
        held_collection = COPY_CID
    else:
        (key,) = store.connection.execute("SELECT item_key FROM items WHERE collection_id=?", (CID,)).fetchone()
        container, version = store.current_guards(CID, key)
    for i in range(4):
        with pytest.raises(collections.CollectionError):
            candidate = {"title": f"Invalid {i}", "count": "not an integer"}
            if same_collection:
                store.update_record(CID, item_key=key, changes=candidate, why="record a refused update",
                                    expected_container_hash=container, expected_item_version=version)
            else:
                store.append_record(held_collection, item=candidate, why="record a refused append")
    assert store.connection.execute("SELECT COUNT(*) FROM held_candidates").fetchone() == (4,)

    arguments = {"columns": ["title"], "limit": 1, "sort_by": "item_version"}
    expected = query(store, **arguments)
    assert [row["title"] for row in expected.rows] == ["Row 00"]

    # A matched hold needs its metadata and candidate read as well as the census.
    for limit in ((3, 7, 11) if same_collection else (3,)):
        store.handle.release_cache.states.clear()
        with monkeypatch.context() as short:
            short.setitem(runtime.PROFILES["records"], "max_row_visits", limit)
            with request_budget.checking(runtime.Deadline(1000).queued_checkpoint()):
                with pytest.raises(collections.CollectionError) as failure:
                    query(store, **arguments)
            assert failure.value.code == "QUERY_COST_LIMIT"

    # Allow the census, any matching lookups, and the live row's own passes.
    store.handle.release_cache.states.clear()
    monkeypatch.setitem(runtime.PROFILES["records"], "max_row_visits", fitting_limit)
    queries = []
    store.connection.set_trace_callback(queries.append)
    try:
        with request_budget.checking(runtime.Deadline(1000).queued_checkpoint()):
            complete = query(store, **arguments)
    finally:
        store.connection.set_trace_callback(None)
    assert complete.rows == expected.rows and complete.snapshot == expected.snapshot
    if same_collection:
        assert sum("candidate_json" in sql and "FROM held_candidates" in sql for sql in queries) == 1
        assert sum("FROM item_rows" in sql and "item_key IN" in sql for sql in queries) == 1


def test_queued_partial_summary_charges_its_second_metadata_pass(store, monkeypatch):
    make(store, summary=True, items=rows(2))
    hidden_key = store.connection.execute(
        "SELECT item_key FROM items WHERE collection_id=? ORDER BY row_id LIMIT 1", (CID,),
    ).fetchone()[0]
    write_scope(store.root, paths="Notes/**")
    scope = _gov_dir(store.root) / "scopes" / "patterns.yaml"
    scope.write_text(scope.read_text() + f"refs: [exomem://record/{CID}/{hidden_key}]\n")
    write_rule(store.root, audience="owner", ceiling=3)
    arguments = {"columns": ["title"], "limit": 2, "sort_by": "title"}
    expected = query(store, **arguments)
    assert [row["title"] for row in expected.rows] == ["Row 01"]

    # Two rows each for the census, first decision and payload scan, plus one typed decode.
    with monkeypatch.context() as short:
        short.setitem(runtime.PROFILES["records"], "max_row_visits", 7)
        with request_budget.checking(runtime.Deadline(1000).queued_checkpoint()):
            with pytest.raises(collections.CollectionError) as failure:
                query(store, **arguments)
        assert failure.value.code == "QUERY_COST_LIMIT"

    with request_budget.checking(runtime.Deadline(1000).queued_checkpoint()):
        complete = query(store, **arguments)
    assert complete.rows == expected.rows and complete.snapshot == expected.snapshot


def test_queued_whole_log_holds_charge_each_use_of_the_retained_rows(store, monkeypatch):
    from test_collection_store_edit_back import HELD, SETTLED, holds, passes
    from test_collection_store_writer import KEY, OTHER, log_manifest_text, manifest_path

    from exomem.collection_store import capability, log_view

    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.COLLECTION_VIEWS_V1})
    store.create_collection(manifest_path(), log_manifest_text(), why="create")
    store.append_record(CID, item={"title": "Retired", "details": []}, item_key=KEY, why="capture")
    receipt = store.append_record(CID, item={"title": "Current", "details": []}, item_key=OTHER, why="capture")
    store.reconcile_views()
    path = store.root / receipt["affected_paths"][0]
    _, manifest, _ = store._collection(CID)
    unstamped, _ = log_view.split_frame_stamp(manifest, path.read_bytes())
    for prefix in (b"A note above the log.\n", b"Another note above the log.\n"):
        path.write_bytes(prefix + unstamped)
        passes(store, 0.0, SETTLED, HELD + SETTLED)
    assert [code for _, code, _ in holds(store)] == ["VIEW_INVALID", "VIEW_INVALID"]
    container, version = store.current_guards(CID, KEY)
    store.retract_record(CID, item_key=KEY, expected_container_hash=container, expected_item_version=version,
                         why="retire one row after the hold")

    arguments = {"columns": ["title"], "limit": 1}
    expected = query(store, **arguments)
    assert [row["title"] for row in expected.rows] == ["Current"]

    # The retained rows count once for each hold, even when both use the same SQL scan.
    for limit in (8, 10):
        store.handle.release_cache.states.clear()
        with monkeypatch.context() as short:
            short.setitem(runtime.PROFILES["records"], "max_row_visits", limit)
            with request_budget.checking(runtime.Deadline(1000).queued_checkpoint()):
                with pytest.raises(collections.CollectionError) as failure:
                    query(store, **arguments)
            assert failure.value.code == "QUERY_COST_LIMIT"

    store.handle.release_cache.states.clear()
    monkeypatch.setitem(runtime.PROFILES["records"], "max_row_visits", 12)
    with request_budget.checking(runtime.Deadline(1000).queued_checkpoint()):
        complete = query(store, **arguments)
    assert complete.rows == expected.rows and complete.snapshot == expected.snapshot
