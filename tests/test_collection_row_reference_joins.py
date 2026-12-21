"""A row page through a declared reference, answered by one SQL join once the reference index is built.

Every query here also runs on the row scan that answers while the index warms, and the two must agree on rows,
order, reference states and ``combined``: the join only makes the same answer scale with the data.
"""

import time

import pytest
from test_collection_row_reference_queries import K1, K4, refused, run
from test_collection_row_reference_queries import (
    world as world,  # noqa: F401 - the fixture, by name
)
from test_collection_row_references import (
    DIARY,
    NORTH,
    SITE_FIELD,
    SITES,
    YARD,
    collection_text,
    create,
    diary_text,
    row,
)
from test_collection_store_writer import store as store  # noqa: F401
from test_governance_egress import _external, write_rule, write_scope

from evermatter import structured_collections as collections
from evermatter.query_engine import route, runtime, typed_sql

NULL_YARD = "00000000-0000-4000-8000-0000000000a6"
ANSWER = ("rows", "returned", "has_more", "truncated", "truncation_reason", "combined", "total")


def warming(store, *cids):
    """The reference index state a restored or just-declared store has: every declaration warming."""
    for cid in cids:
        store.rebuild_references(cid)
    return store


def built(store, *cids):
    """The reference index after the background backfill finished, as a served store reaches it."""
    for cid in cids:
        store.backfill_derived(cid)
        while store.handle.connection.execute(
                "SELECT 1 FROM item_reference_state WHERE collection_id=? AND ready=0", (cid,)).fetchone():
            store.backfill_derived(cid)
    return store


def access(store, query, who=None):
    return run(store, {**query, "mode": "explain"}, who)["plan"]["access"]


def answer(store, query, who=None):
    result = run(store, query, who)
    return {key: result.get(key) for key in ANSWER}


def scanned_then_joined(store, queries, *cids, who=None):
    """Each query's answer on the row scan, then on the join; both lists come back for comparison."""
    warming(store, *cids)
    assert {access(store, query, who) for query in queries} == {"admitted_scan"}
    scanned = [answer(store, query, who) for query in queries]
    built(store, *cids)
    assert {access(store, query, who) for query in queries} == {"reference_join"}
    return scanned, [answer(store, query, who) for query in queries]


NORTH_NAME = {"field": "site.name", "op": "eq", "value": "North field"}
PAGES = [
    {"select": ["title", "site.name"], "related": ["site"], "order_by": [{"field": "title"}]},
    {"select": ["title"], "where": NORTH_NAME},
    {"select": ["title"], "where": {"not": NORTH_NAME}},
    {"select": ["title"], "where": {"any": [NORTH_NAME, {"field": "hours", "op": "gt", "value": 5}]}},
    {"select": ["title"], "where": {"all": [NORTH_NAME, {"field": "leave", "op": "eq", "value": True}]}},
    {"select": ["title"], "order_by": [{"field": "site.name", "nulls": "last"}]},
    {"select": ["title"], "order_by": [{"field": "site.name", "nulls": "first"}]},
    {"select": ["title", "site.name"], "order_by": [{"field": "site.name", "direction": "desc"},
                                                     {"field": "hours"}]},
    *({"select": ["title"], "where": {"field": "site.name", "op": op}}
      for op in ("exists", "missing", "is_null", "is_missing", "is_not_null")),
    {"select": ["title"], "where": {"field": "site.name", "op": "contains", "value": "field"}},
    {"select": ["title"], "where": {"field": "site.name", "op": "icontains", "value": "YARD"}},
    {"select": ["title"], "where": {"field": "site.name", "op": "startswith", "value": "South"}},
    {"select": ["title"], "where": {"field": "site.name", "op": "in", "value": ["North field", "South yard"]}},
    {"select": ["title"], "where": {"field": "site.name", "op": "nin", "value": ["North field"]}},
    {"select": ["title"], "where": {"field": "site.name", "op": "gt", "value": "M"}},
    {"select": ["title", "site.name"], "where": {"field": "hours", "op": "between", "value": {"lower": 1, "upper": 6}},
     "order_by": [{"field": "hours", "direction": "desc"}]},
    {"select": ["title"], "related": ["site"], "where": {"field": "hours", "op": "gt", "value": 1}},
    {"select": ["item_key", "site.name"], "where": {"field": "item_key", "op": "ne", "value": K1}},
    {"select": ["title"], "order_by": [{"field": "site.name"}], "page": {"limit": 2}},
]


def test_a_page_through_a_reference_joins_and_answers_exactly_as_the_row_scan(world):
    """The failure: the join drifts from the scan on three-valued logic, the unresolved rank or combined."""
    row(world, SITES, NULL_YARD, {"code": "null-yard", "name": None})
    row(world, DIARY, K4, {"title": "day four", "site": "null-yard", "hours": 2})
    scanned, joined = scanned_then_joined(world, PAGES, DIARY)
    for query, before, after in zip(PAGES, scanned, joined, strict=True):
        assert after == before, query
    assert [item["title"] for item in joined[5]["rows"]] == ["day one", "day four", "day three", "day two"]
    assert joined[1]["combined"]["excluded_unresolved"] == 1


def test_a_two_hop_path_joins_and_names_the_rows_own_first_hop_value(store):
    """The failure: a hop-2 miss reported against the target's value, or a hop-1 miss read as a missing value."""
    regions = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
    create(store, regions, collection_text(regions, "Regions", "rid", "    rid: {type: string, required: true}\n"
                                           "    name: {type: string}\n"), "Regions")
    create(store, SITES, collection_text(SITES, "Sites", "code", "    code: {type: string, required: true}\n"
                                         f"    region: {{type: string, references: {{collection: {regions}}}}}\n"),
           "Sites")
    create(store, DIARY, diary_text(SITE_FIELD + "    hours: {type: integer}\n"), "Diary")
    row(store, regions, NORTH, {"rid": "north", "name": "North"})
    row(store, SITES, YARD, {"code": "yard", "region": "north"})
    row(store, SITES, "00000000-0000-4000-8000-0000000000a5", {"code": "gate", "region": "gone"})
    row(store, SITES, NULL_YARD, {"code": "bare"})
    for key, title, site in ((K1, "d1", "yard"), (K4, "d2", "gate"), ("00000000-0000-4000-8000-0000000000c2", "d3",
                                                                     "nowhere"),
                             ("00000000-0000-4000-8000-0000000000c3", "d4", "bare")):
        row(store, DIARY, key, {"title": title, "site": site, "hours": 2})
    queries = [{"select": ["title", "site.region.name"], "order_by": [{"field": "title"}]},
               {"select": ["title"], "where": {"field": "site.region.name", "op": "eq", "value": "North"}},
               {"select": ["title"], "where": {"field": "site.region.name", "op": "is_missing"}},
               {"select": ["title"], "order_by": [{"field": "site.region.name", "nulls": "first"},
                                                  {"field": "title"}]}]
    scanned, joined = scanned_then_joined(store, queries, DIARY, SITES)
    assert joined == scanned
    first = {item["title"]: item["references"] for item in joined[0]["rows"]}
    assert first["d1"]["site.region"] == "resolved" and first["d4"]["site.region"] == "none"
    assert first["d2"]["site.region"] == first["d3"]["site.region"] == "unresolved"
    assert joined[0]["combined"]["unresolved_values"]["values"] == [
        {"reference": "site", "value": "gate", "rows": 1}, {"reference": "site", "value": "nowhere", "rows": 1}]


def withhold_north(root):
    """A scope that names one Sites row and a rule that withholds it from an outside caller."""
    write_scope(root, paths="Unrelated/**")
    scope = root / "Knowledge Base/_Governance/scopes/patterns.yaml"
    scope.write_text(scope.read_text() + f'refs: ["{collections.record_ref(SITES, NORTH)}"]\n')
    write_rule(root, ceiling=0)


def test_a_withheld_target_row_reads_as_unresolved_through_the_join(world):
    """The failure: the join matches, counts or sorts by a target row the caller cannot read."""
    withhold_north(world.root)
    queries = [{"select": ["title", "site.name"], "related": ["site"], "order_by": [{"field": "title"}]},
               {"select": ["title"], "where": NORTH_NAME},
               {"select": ["title"], "where": {"field": "site.name", "op": "missing"}},
               {"select": ["title"], "order_by": [{"field": "site.name"}]}]
    scanned, joined = scanned_then_joined(world, queries, DIARY, who=_external())
    assert joined == scanned
    states = {item["title"]: item["references"]["site"] for item in joined[0]["rows"]}
    assert states == {"day one": "unresolved", "day two": "unresolved", "day three": "none"}
    assert "site.name" not in joined[0]["rows"][0] and "row" not in joined[0]["rows"][0]["related"]["site"]
    assert joined[1]["rows"] == [] and joined[1]["combined"]["excluded_unresolved"] == 2
    assert run(world, queries[1])["rows"][0]["title"] == "day one"  # the owner still reads the row


def test_a_withheld_target_field_is_neither_joined_on_nor_shown(store):
    """The failure: a filter or sort through the join reads a field the caller cannot read."""
    create(store, SITES, collection_text(SITES, "Sites", "code", "    code: {type: string, required: true}\n"
                                         "    name: {type: string}\n"
                                         "    gate_code: {type: string, classification: location}\n"), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD), "Diary")
    row(store, SITES, NORTH, {"code": "North-Field", "name": "North field", "gate_code": "1"})
    row(store, DIARY, K1, {"title": "d", "site": "North-Field"})
    built(store, DIARY)
    who = _external()
    for query in ({"select": ["title"], "where": {"field": "site.gate_code", "op": "eq", "value": "1"}},
                  {"select": ["title"], "order_by": [{"field": "site.gate_code"}]}):
        assert refused(store, query, who).code == "QUERY_FIELD_UNAVAILABLE"
    query = {"select": ["title", "site.name"], "related": ["site"], "where": NORTH_NAME}
    assert access(store, query, who) == "reference_join"
    result = run(store, query, who)
    assert result["rows"][0]["site.name"] == "North field"
    assert "gate_code" not in result["rows"][0]["related"]["site"]["row"]


def titles(result):
    return [item["title"] for item in result["rows"]]


def test_a_continuation_through_the_join_resumes_after_its_row_and_binds_its_query(world):
    """The failure: a keyset page skips or repeats a row, or accepts another query's cursor."""
    row(world, SITES, NULL_YARD, {"code": "null-yard", "name": None})
    row(world, DIARY, K4, {"title": "day four", "site": "null-yard", "hours": 2})
    built(world, DIARY)
    query = {"select": ["title"], "order_by": [{"field": "site.name", "nulls": "first"}], "page": {"limit": 1}}
    whole = titles(run(world, {**query, "page": {"limit": 10}}))
    seen, cursor = [], None
    while True:
        page = run(world, {**query, "page": {"limit": 1, **({"after": cursor} if cursor else {})}})
        seen += titles(page)
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break
    assert seen == whole == ["day two", "day three", "day four", "day one"]
    first = run(world, query)
    other = {**query, "where": {"field": "hours", "op": "gt", "value": 0}}
    with pytest.raises(runtime.QueryError, match="QUERY_CURSOR_INVALID"):
        run(world, {**other, "page": {"limit": 1, "after": first["next_cursor"]}})
    guards = world.inspect_collection(SITES)["lifecycle_guards"]
    world.update_record(SITES, item_key=NORTH, changes={"name": "North renamed"}, why="rename",
                        expected_item_version=world._site_added["after_item_hash"],
                        expected_container_hash=guards["expected_container_hash"])
    with pytest.raises(runtime.QueryError, match="QUERY_CURSOR_STALE"):
        run(world, {**query, "page": {"limit": 1, "after": first["next_cursor"]}})


def test_a_continuation_binds_only_what_the_caller_reads_of_a_target(store):
    """The failure: a cursor that binds the whole target row tells an outside caller a withheld field changed."""
    create(store, SITES, collection_text(SITES, "Sites", "code", "    code: {type: string, required: true}\n"
                                         "    name: {type: string}\n"
                                         "    gate_code: {type: string, classification: location}\n"), "Sites")
    create(store, DIARY, diary_text(SITE_FIELD), "Diary")
    row(store, SITES, NORTH, {"code": "North-Field", "name": "North field", "gate_code": "1"})
    version = row(store, SITES, YARD, {"code": "yard", "name": "Yard", "gate_code": "2"})["after_item_hash"]
    row(store, DIARY, K1, {"title": "d1", "site": "yard"})
    row(store, DIARY, K4, {"title": "d2", "site": "yard"})
    withhold_north(store.root)  # a withheld row: the outside caller's release is decided row by row
    built(store, DIARY)
    who = _external()
    query = {"select": ["title", "site.name"], "related": ["site"], "page": {"limit": 1}}
    assert access(store, query, who) == "reference_join"
    cursor = run(store, query, who)["next_cursor"]

    def edit(changes):
        guards = store.inspect_collection(SITES)["lifecycle_guards"]
        return store.update_record(SITES, item_key=YARD, changes=changes, why="edit", expected_item_version=version,
                                   expected_container_hash=guards["expected_container_hash"])["after_item_hash"]

    version = edit({"gate_code": "3"})
    assert len(run(store, {**query, "page": {"limit": 1, "after": cursor}}, who)["rows"]) == 1
    edit({"name": "Yard renamed"})
    with pytest.raises(runtime.QueryError, match="QUERY_CURSOR_STALE"):
        run(store, {**query, "page": {"limit": 1, "after": cursor}}, who)


def test_an_analytics_row_page_through_a_reference_answers_and_composes(world):
    """The failure: a row page that names a reference refused under analytics, the profile meant for big reads."""
    built(world, DIARY)
    for query in ({"select": ["title", "site.name"], "where": {"field": "hours", "op": "gt", "value": 1}},
                  {"select": ["title"], "related": ["site"]}):
        analytics = {**query, "execution_profile": "analytics", "order_by": [{"field": "title"}]}
        assert run(world, analytics)["rows"] == run(world, {**query, "order_by": [{"field": "title"}]})["rows"]
        assert run(world, {**analytics, "mode": "compose"})["kind"] == "rows"


def burning(monkeypatch, seconds):
    """A string match that spends ``seconds`` of CPU, as one over a long text on a loaded host does."""
    match = typed_sql.text_predicate

    def slow(*args):
        start = time.thread_time()
        while time.thread_time() - start < seconds:
            pass
        return match(*args)

    monkeypatch.setattr(typed_sql, "text_predicate", slow)


@pytest.mark.parametrize("profile", ["interactive", "analytics"])
def test_a_reference_query_out_of_time_names_the_change_that_works(world, monkeypatch, profile):
    """The failure: a timeout that says only 'retry' or 'lower page.limit', which fail the same way again."""
    monkeypatch.setitem(runtime.PROFILES, profile, {**runtime.PROFILES[profile], "timeout_ms": 200})
    built(world, DIARY)
    burning(monkeypatch, 0.3)
    error = refused(world, {"select": ["title"], "execution_profile": profile,
                            "where": {"field": "site.name", "op": "contains", "value": "field"}})
    found = route.details(error)
    assert found["code"] == "QUERY_TIMEOUT" and found["retryable"] is False
    assert "reference" in found["expected"] and "ms" not in found["expected"]
    assert "200 ms" in found["diagnostics"]["budget"]
    assert ("execution_profile analytics" in found["repair"]) is (profile == "interactive")


def test_selecting_a_row_field_beside_aggregates_names_group_by_or_a_row_page(world):
    """The failure: 'an admitted field', which tells the caller to describe fields it already named correctly."""
    built(world, DIARY)
    aggregate = {"execution_profile": "analytics", "aggregates": {"n": {"op": "count"}}}
    for name in ("site.name", "title"):
        error = refused(world, {**aggregate, "select": [name]})
        found = route.details(error)
        assert found["at"] == "select[0]" and "group_by" in found["repair"] and name in found["expected"]
    grouped = run(world, {**aggregate, "group_by": [{"field": "site.name"}], "select": ["site.name"]})
    assert {group.get("site.name") for group in grouped["groups"]} >= {"North field"}
    assert titles(run(world, {"execution_profile": "analytics", "select": ["title", "site.name"]}))
