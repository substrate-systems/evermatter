"""Grouped reductions honour order_by on aggregate aliases and group keys, and a group-limit refusal names a fix
that fits the query's keys (add-collection-query-engine tasks 3.8a/3.8b)."""

from __future__ import annotations

import pytest
from test_collection_rollups import STEPS, SUMMARY_FIELDS, load, manifest, pages, reduce
from test_collection_store_writer import manifest_path
from test_collection_store_writer import store as store

from evermatter.governance.principal import owner_principal, request_scope
from evermatter.query_engine import route, runtime

FIELDS = {"id": "{type: string, required: true}", "artist": "{type: string}", "plays": "{type: integer}"}
#: Five artists with distinct album counts and one tie, so an order by count differs from the key order.
ALBUMS = {"Abba": 2, "Blur": 5, "Cure": 1, "Doves": 5, "Eels": 3}


@pytest.fixture(autouse=True)
def owner():
    with request_scope(owner_principal()):
        yield


def _albums(store):
    store.create_collection(manifest_path(), manifest(fields=FIELDS, summary=False), why="create", scaffold=False)
    load(store, [{"id": f"{artist}-{n}", "artist": artist, "plays": n}
                 for artist, count in ALBUMS.items() for n in range(count)])


def _by_artist(order_by, limit=2):
    return {"version": 1, "group_by": [{"field": "artist"}], "aggregates": {"n": {"op": "count"}},
            "order_by": order_by, "page": {"limit": limit}}


def _read(store, raw):
    return [(group["artist"], group["n"]) for page in pages(store, raw) for group in page["groups"]]


def test_groups_follow_an_aggregate_order_across_pages_with_ties_by_key(store):
    _albums(store)
    descending = _read(store, _by_artist([{"field": "n", "direction": "desc"}]))
    assert descending == [("Blur", 5), ("Doves", 5), ("Eels", 3), ("Abba", 2), ("Cure", 1)]
    ascending = _read(store, _by_artist([{"field": "n"}, {"field": "artist", "direction": "desc"}]))
    assert ascending == [("Cure", 1), ("Abba", 2), ("Eels", 3), ("Doves", 5), ("Blur", 5)]


def test_a_group_key_order_descending_is_honoured(store):
    _albums(store)
    assert [artist for artist, _ in _read(store, _by_artist([{"field": "artist", "direction": "desc"}]))] == [
        "Eels", "Doves", "Cure", "Blur", "Abba"]


def test_the_default_order_is_unchanged(store):
    _albums(store)
    assert [artist for artist, _ in _read(store, _by_artist([]))] == sorted(ALBUMS)


@pytest.mark.parametrize("strategy", ["rollup", "base"])
def test_a_daily_answer_ordered_by_its_sum_reads_whole_on_either_path(store, strategy):
    store.create_collection(manifest_path(), manifest(fields=SUMMARY_FIELDS, natural_key="date",
                            rollups={"steps": STEPS} if strategy == "rollup" else None), why="create", scaffold=False)
    steps = [700, 300, 900, 100, 500]
    load(store, [{"date": f"2026-03-0{day + 1}", "steps": value} for day, value in enumerate(steps)])
    raw = {"version": 1, "group_by": [{"field": "date", "bucket": "day"}],
           "aggregates": {"sum": {"op": "sum", "field": "steps"}},
           "order_by": [{"field": "sum", "direction": "desc"}], "page": {"limit": 2}}
    read = pages(store, raw)
    assert {page["plan"]["strategy"] for page in read} == {strategy}
    assert [group["sum"] for page in read for group in page["groups"]] == sorted(steps, reverse=True)


def test_a_group_limit_on_an_unbucketed_key_names_no_window(store):
    _albums(store)
    with pytest.raises(runtime.QueryError) as raised:
        reduce(store, _by_artist([]), limits=runtime.QueryLimits(max_groups=3))
    repair = route.details(raised.value)["repair"]
    assert "window" not in repair and "bucket" not in repair
    assert "where" in repair


def test_a_group_limit_on_a_bucketed_key_keeps_the_window_repair(store):
    store.create_collection(manifest_path(), manifest(fields=SUMMARY_FIELDS, natural_key="date"),
                            why="create", scaffold=False)
    load(store, [{"date": f"2026-03-0{day}", "steps": day} for day in range(1, 6)])
    raw = {"version": 1, "group_by": [{"field": "date", "bucket": "day"}],
           "aggregates": {"sum": {"op": "sum", "field": "steps"}}}
    with pytest.raises(runtime.QueryError) as raised:
        reduce(store, raw, limits=runtime.QueryLimits(max_groups=3))
    assert "window" in route.details(raised.value)["repair"]


def test_an_unindexed_sort_names_the_field_and_the_fix(store):
    from test_record_memory_query_route import refusal
    from test_collection_store_writer import CID

    _albums(store)
    error = refusal(store, "record_memory", action="query", collection=CID,
                    query={"version": 1, "where": {"field": "artist", "op": "eq", "value": "Blur"},
                           "order_by": [{"field": "plays"}]})
    assert error["code"] == "QUERY_UNSUPPORTED"
    assert "index" in error["repair"] and "sort_by" in error["repair"]
    assert "artist" in error["expected"] or "plays" in error["expected"]


def test_an_empty_collection_answers_with_no_rows(store):
    from test_record_memory_query_route import tool
    from test_collection_store_writer import CID

    store.create_collection(manifest_path(), manifest(fields=FIELDS, summary=False), why="create", scaffold=False)
    for arguments in ({}, {"limit": 1}, {"columns": ["artist"], "limit": 1}):
        answer = tool(store, "record_memory", action="query", collection=CID, **arguments)
        assert not answer.get("withheld"), (arguments, answer)
        assert answer["rows"] == [] and answer["total_matched"] == 0


def test_a_bulk_row_refused_for_its_source_names_the_vault_path_form(store):
    from test_collection_store_summary import guards
    from test_collection_store_writer import CID

    store.create_collection(manifest_path(), manifest(fields=FIELDS, summary=False), why="create", scaffold=False)
    receipt = store.bulk_upsert_records(
        CID, rows=[{"item": {"id": "x", "artist": "Abba", "plays": 1}}, {"id": "y"}], why="import",
        expected_container_hash=guards(store, CID)["expected_container_hash"],
        source="[[Some Source Title]]", on_reject="skip")
    messages = [row.get("message", "") for row in receipt["rows"]]
    assert "vault path" in messages[0] and "Knowledge Base/Sources/" in messages[0]
    assert '{"item":' in messages[1]


def _with_gaps(store):
    """Albums where one row has no artist, so its group key is null, and play counts that differ as text."""
    store.create_collection(manifest_path(), manifest(fields=FIELDS, summary=False), why="create", scaffold=False)
    load(store, [{"id": "a", "artist": "Abba", "plays": 100}, {"id": "b", "artist": "Blur", "plays": 9},
                 {"id": "c", "artist": "Cure", "plays": 10}, {"id": "n", "plays": 2}])


def _groups(store, raw):
    return [group for page in pages(store, raw) for group in page["groups"]]


def test_an_explicit_ascending_key_order_puts_nulls_last_and_numbers_in_number_order(store):
    _with_gaps(store)
    by_artist = _groups(store, _by_artist([{"field": "artist", "nulls": "last"}], limit=10))
    assert [group.get("artist") for group in by_artist] == ["Abba", "Blur", "Cure", None]
    first = _groups(store, _by_artist([{"field": "artist", "nulls": "first"}], limit=10))
    assert [group.get("artist") for group in first] == [None, "Abba", "Blur", "Cure"]
    raw = {"version": 1, "group_by": [{"field": "plays"}], "aggregates": {"n": {"op": "count"}},
           "order_by": [{"field": "plays"}], "page": {"limit": 2}}
    assert [group["plays"] for group in _groups(store, raw)] == [2, 9, 10, 100]
    raw["order_by"] = [{"field": "plays", "direction": "desc"}]
    assert [group["plays"] for group in _groups(store, raw)] == [100, 10, 9, 2]


def test_a_descending_aggregate_order_with_nulls_first(store):
    store.create_collection(manifest_path(), manifest(fields=FIELDS, summary=False), why="create", scaffold=False)
    load(store, [{"id": "a", "artist": "Abba", "plays": 100}, {"id": "b", "artist": "Blur", "plays": 9},
                 {"id": "c", "artist": "Cure"}])
    raw = {"version": 1, "group_by": [{"field": "artist"}], "aggregates": {"most": {"op": "max", "field": "plays"}},
           "order_by": [{"field": "most", "direction": "desc", "nulls": "first"}], "page": {"limit": 10}}
    assert [(group["artist"], group["most"]) for group in _groups(store, raw)] == [
        ("Cure", None), ("Abba", 100), ("Blur", 9)]


def test_a_named_key_order_wins_over_the_bucket_first_stored_order(store):
    store.create_collection(manifest_path(), manifest(fields={**SUMMARY_FIELDS}, natural_key="date"),
                            why="create", scaffold=False)
    load(store, [{"date": "2026-03-01", "source": "z", "steps": 1}, {"date": "2026-03-02", "source": "a", "steps": 2}])
    raw = {"version": 1, "group_by": [{"field": "source"}, {"field": "date", "bucket": "day"}],
           "aggregates": {"sum": {"op": "sum", "field": "steps"}}, "order_by": [{"field": "source"}],
           "page": {"limit": 10}}
    assert [(group["source"], group["date"]) for group in _groups(store, raw)] == [
        ("a", "2026-03-02"), ("z", "2026-03-01")]


def test_an_order_by_a_field_that_is_neither_key_nor_alias_is_refused(store):
    _albums(store)
    with pytest.raises(AssertionError, match="QUERY_FIELD_UNKNOWN"):
        reduce(store, _by_artist([{"field": "plays"}]))


@pytest.mark.parametrize("strategy", ["rollup", "base"])
def test_an_ordered_daily_answer_past_the_group_cap_is_refused(store, strategy):
    store.create_collection(manifest_path(), manifest(fields=SUMMARY_FIELDS, natural_key="date",
                            rollups={"steps": STEPS} if strategy == "rollup" else None), why="create", scaffold=False)
    load(store, [{"date": f"2026-03-0{day}", "steps": day} for day in range(1, 6)])
    raw = {"version": 1, "group_by": [{"field": "date", "bucket": "day"}],
           "aggregates": {"sum": {"op": "sum", "field": "steps"}}, "order_by": [{"field": "sum", "direction": "desc"}]}
    with pytest.raises(runtime.QueryError, match="QUERY_GROUP_LIMIT"):
        reduce(store, raw, limits=runtime.QueryLimits(max_groups=3))
