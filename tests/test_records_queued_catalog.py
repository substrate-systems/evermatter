from contextlib import contextmanager

import pytest
from test_collection_store_writer import CID
from test_governance_egress import _gov_dir, write_rule, write_scope
from test_record_query_selection import make, query, rows
from test_record_query_selection import store as store

from evermatter import request_budget
from evermatter import structured_collections as collections
from evermatter.collection_store import governance
from evermatter.query_engine import runtime


@contextmanager
def queued_records_allowance():
    """Bound a Records query as the store thread bounds one that queued for it."""
    deadline = runtime.Deadline(1000)
    deadline.records = True
    with request_budget.checking(deadline.queued_checkpoint()), runtime.queued_worker_scope():
        yield


def test_queued_items_bounds_the_cold_catalog_before_building_subjects(store, monkeypatch):
    make(store, summary=False, items=rows(2))
    arguments = {"columns": ["title"], "limit": 1, "sort_by": "title"}
    expected = query(store, **arguments)
    assert expected.total_matched == 2

    seen = []
    row_subject = governance._row_subject

    def witness(cid, contract, row, **options):
        seen.append(row[0])
        return row_subject(cid, contract, row, **options)

    store.handle.release_cache.states.clear()
    monkeypatch.setattr(governance, "_row_subject", witness)
    with monkeypatch.context() as short:
        short.setitem(runtime.PROFILES["records"], "max_row_visits", 1)
        with queued_records_allowance():
            with pytest.raises(collections.CollectionError) as failure:
                query(store, **arguments)
        assert failure.value.code == "QUERY_COST_LIMIT"
        remediation = collections.collection_remediation(failure.value)
        assert remediation.startswith("This collection holds more rows than the 1 that one Records query may read.")
        assert '"execution_profile": "analytics"' in remediation
        assert len(seen) <= 1

    with queued_records_allowance():
        complete = query(store, **arguments)
    assert complete.rows == expected.rows and complete.snapshot == expected.snapshot


def test_queued_records_bounds_held_candidate_discovery(store, monkeypatch):
    make(store, summary=True, items=rows(1))
    (key,) = store.connection.execute(
        "SELECT item_key FROM items WHERE collection_id=?", (CID,)).fetchone()
    container, version = store.current_guards(CID, key)
    for i in range(4):
        with pytest.raises(collections.CollectionError):
            store.update_record(CID, item_key=key, why="record a refused update",
                                changes={"title": f"Invalid {i}", "count": "not an integer"},
                                expected_container_hash=container, expected_item_version=version)
    assert store.connection.execute("SELECT COUNT(*) FROM held_candidates").fetchone() == (4,)

    arguments = {"columns": ["title"], "limit": 1, "sort_by": "item_version"}
    expected = query(store, **arguments)
    assert [row["title"] for row in expected.rows] == ["Row 00"]

    store.handle.release_cache.states.clear()
    with monkeypatch.context() as short:
        short.setitem(runtime.PROFILES["records"], "max_row_visits", 3)  # fewer than the four held candidates
        with queued_records_allowance():
            with pytest.raises(collections.CollectionError) as failure:
                query(store, **arguments)
        assert failure.value.code == "QUERY_COST_LIMIT"
        # The one row fits; only the busy route's census of the holds passes the allowance.
        assert collections.collection_remediation(failure.value) == "Retry once the collection store is not busy."

    store.handle.release_cache.states.clear()
    queries = []
    store.connection.set_trace_callback(queries.append)
    try:
        with queued_records_allowance():
            complete = query(store, **arguments)
    finally:
        store.connection.set_trace_callback(None)
    assert complete.rows == expected.rows and complete.snapshot == expected.snapshot
    # One read of the held candidates and one of the rows they name, never one query per hold.
    assert sum("candidate_json" in sql and "FROM held_candidates" in sql for sql in queries) == 1
    assert sum("FROM item_rows" in sql and "item_key IN" in sql for sql in queries) == 1


@pytest.mark.parametrize("summary", [True, False], ids=["summary", "items"])
def test_queued_records_census_reads_only_the_queried_collections_holds(
        store, monkeypatch, summary):
    """A queued query refused as busy because another collection holds candidates (design D14)."""
    from test_collection_store_summary import COPY_CID, COPY_PATH, summary_text
    from test_collection_store_writer import manifest_text

    make(store, summary=summary, items=rows(1))
    other = summary_text(manifest_text()).replace(CID, COPY_CID)
    store.create_collection(COPY_PATH, other.replace("title: Work", "title: Daily"),
                            why="create another collection", scaffold=False)
    for i in range(4):
        with pytest.raises(collections.CollectionError):
            store.append_record(COPY_CID, item={"title": f"Invalid {i}", "count": "not an integer"},
                                why="record a refused append")
    assert store.connection.execute("SELECT COUNT(*) FROM held_candidates").fetchone() == (4,)

    arguments = {"columns": ["title"], "limit": 1, "sort_by": "item_version"}
    expected = query(store, **arguments)
    assert [row["title"] for row in expected.rows] == ["Row 00"]

    store.handle.release_cache.states.clear()
    with monkeypatch.context() as short:
        # Fewer than the four held candidates of the other collection.
        short.setitem(runtime.PROFILES["records"], "max_row_visits", 3)
        with queued_records_allowance():
            answer = query(store, **arguments)
    assert answer.rows == expected.rows and answer.snapshot == expected.snapshot


def test_queued_partial_summary_stays_bounded_and_returns_only_visible_rows(store, monkeypatch):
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

    with monkeypatch.context() as short:
        short.setitem(runtime.PROFILES["records"], "max_row_visits", 1)  # fewer than the collection's two rows
        with queued_records_allowance():
            with pytest.raises(collections.CollectionError) as failure:
                query(store, **arguments)
        assert failure.value.code == "QUERY_COST_LIMIT"
        remediation = collections.collection_remediation(failure.value)
        assert remediation.startswith("This collection holds more rows than the 1 that one Records query may read.")
        assert '"execution_profile": "analytics"' in remediation

    with queued_records_allowance():
        complete = query(store, **arguments)
    assert complete.rows == expected.rows and complete.snapshot == expected.snapshot


def test_queued_whole_log_holds_stay_bounded_and_return_the_current_row(store, monkeypatch):
    from test_collection_store_edit_back import HELD, SETTLED, holds, passes
    from test_collection_store_writer import KEY, OTHER, log_manifest_text, manifest_path

    from evermatter.collection_store import capability, log_view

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

    store.handle.release_cache.states.clear()
    with monkeypatch.context() as short:
        # The one current row fits; the busy route's reads of the rows each hold retains pass it.
        short.setitem(runtime.PROFILES["records"], "max_row_visits", 1)
        with queued_records_allowance():
            with pytest.raises(collections.CollectionError) as failure:
                query(store, **arguments)
        assert failure.value.code == "QUERY_COST_LIMIT"
        assert collections.collection_remediation(failure.value) == "Retry once the collection store is not busy."

    store.handle.release_cache.states.clear()
    with queued_records_allowance():
        complete = query(store, **arguments)
    assert complete.rows == expected.rows and complete.snapshot == expected.snapshot
