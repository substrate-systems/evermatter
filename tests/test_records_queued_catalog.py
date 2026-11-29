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
