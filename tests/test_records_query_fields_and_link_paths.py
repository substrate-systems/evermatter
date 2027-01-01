"""A plain Records query on a field a revise added, and on a path through a declared reference.

Both used to fail after they had started and read as a busy store, whatever the load.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from lifecycle_fixtures import PLANNING_ID, PLANNING_PATH, planning_manifest
from test_collection_row_references import (
    DIARY,
    SITE_FIELD,
    SITES,
    SITES_SEEN_FIELD,
    diary_text,
    sites_text,
)
from test_collection_store_service import call
from test_collection_store_service import service as service
from test_collection_store_writer import manifest_path

from evermatter import agent_refusal, capabilities, cli_ops
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime

MOOD_FIELD = "    mood: {type: string}\n"
#: A child table, so that a query can ask for child rows.
VISITS_FIELD = "    visits: {type: array, items: {type: object}}\n"
VISITS_TABLE = ("record_presentation:\n  version: 1\n  summary: [title]\n  tables:\n    - field: visits\n      label: Visits\n"
                "      columns:\n        - {field: name, type: string}\n")


def titles(reply):
    return sorted(row["title"] for row in reply["rows"])


def create(root, name, text):
    call(root, "record_memory", action="create",
         manifest_path=manifest_path().replace("Work", name), manifest_text=text, why="create")


def append(root, collection, item):
    """The first append after a create can find the collection still publishing; later ones never do."""
    for _ in range(100):
        try:
            return call(root, "record_memory", action="append", collection=collection, item=item, why="row")
        except OpError as error:
            if error.code != "COLLECTION_STORE_BUSY":
                raise
            time.sleep(0.2)
    raise AssertionError("the collection never finished publishing")


@pytest.mark.parametrize("queued", [False, True], ids=["idle", "queued"])
def test_a_field_a_revise_added_filters_and_sorts_a_collection_that_held_rows_before(service, monkeypatch, queued):
    root = service.root
    create(root, "Diary", diary_text(""))
    append(root, DIARY, {"title": "day one"})
    guards = call(root, "record_memory", action="inspect", collection=DIARY)["lifecycle_guards"]
    call(root, "record_memory", action="revise", collection=DIARY, why="add a field", **guards,
         manifest_text=diary_text(MOOD_FIELD))
    for title, mood in (("day two", "calm"), ("day three", "tense"), ("day four", "calm")):
        append(root, DIARY, {"title": title, "mood": mood})
    query = dict(action="query", collection=DIARY, columns=["title", "mood"], filters=[
        {"column": "mood", "op": "eq", "value": "calm"}], sort_by="mood", limit=50)

    def answered():
        reply = call(root, "record_memory", **query)
        assert titles(reply) == ["day four", "day two"]
        return reply

    if not queued:
        answered()
        return
    # A store request holds the store, so the query waits in its queue and reads under the queued allowance.
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(10)

    def ordinary_route(*_args):
        release.set()
        return False

    monkeypatch.setattr(runtime.connection, "records_snapshot_eligible", ordinary_route)
    with ThreadPoolExecutor(max_workers=1) as worker:
        occupied = worker.submit(runtime._server(root).call, occupy, wake_maintenance=False)
        try:
            assert entered.wait(5)
            answered()
        finally:
            release.set()
            occupied.result(timeout=10)


def test_a_plain_query_through_a_link_is_refused_with_the_typed_call_that_follows_it(service):
    """Defect: it failed as a busy store after it had started, whatever the load."""
    root = service.root
    public = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public")
    create(root, "Sites", sites_text())
    create(root, "Diary", diary_text(SITE_FIELD + SITES_SEEN_FIELD + VISITS_FIELD, extra=VISITS_TABLE))
    call(root, "plan_memory", action="create", manifest_path=PLANNING_PATH, why="create",
         manifest_text=planning_manifest().replace("markdown-items", "sqlite").replace(
             "    parent:\n      type: string\n", "    parent:\n      type: string\n" + SITE_FIELD + SITES_SEEN_FIELD))
    append(root, SITES, {"code": "north", "name": "North field"})
    append(root, SITES, {"code": "south", "name": "South yard"})
    for title, site in (("day one", "north"), ("day two", "south"), ("day three", "north")):
        append(root, DIARY, {"title": title, "site": site, "sites_seen": [site]})
    append(root, DIARY, {"title": "day off"})
    call(root, "plan_memory", action="add", collection=PLANNING_ID, why="plan",
         item={"title": "Fence", "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "quarter",
               "site": "north"})

    name = {"filters": [{"column": "site.name", "op": "eq", "value": "North field"}]}
    shown = {"version": 1, "page": {"limit": 20}}
    for command, collection, asked, takes in (
            ("record_memory", DIARY, name, "the path in select"),
            ("record_memory", DIARY, {"columns": ["title", "site.name"]}, "the path in select"),
            ("record_memory", DIARY, {"sort_by": "site.name"}, "the path in select"),
            ("record_memory", DIARY, {**name, "expand_children": True}, "the path in select"),
            ("record_memory", DIARY, {**name, "expand_child": "visits"}, "the path in select"),
            ("record_memory", DIARY, {"columns": ["sites_seen.name"]}, "the link's name in related"),
            ("plan_memory", PLANNING_ID, name, "the path in select"),
            ("plan_memory", PLANNING_ID, {"columns": ["sites_seen.name"]}, "the link's name in related")):
        with pytest.raises(OpError) as refusal:
            call(root, command, action="query", collection=collection, **asked)
        assert refusal.value.code == "INVALID_RECORD_QUERY_FIELD"
        said = agent_refusal.reply(cli_ops.public_refusal(refusal.value), refusal.value, command=command, called=asked,
                                   parameters=(), write=False, full=False, envelope={})["error"]["message"]
        assert f"record_memory(action='query', collection='{collection}', query={shown!r})" in said and takes in said
        assert call(root, "record_memory", action="query", collection=collection, query=shown)["rows"]
        with capabilities.active_surface(public), pytest.raises(OpError) as split:
            call(root, command, action="query", collection=collection, **asked)
        assert f"query_records(collection='{collection}', options={{'query': {shown!r}}})" in split.value.message
        assert len(split.value.message.encode()) <= 512 and "readable columns" not in split.value.message

    def typed(**parts):
        return call(root, "record_memory", action="query", collection=DIARY, query={**shown, **parts})["rows"]

    # Each shape that the message gives does what it says. A column through the link keeps the row that has no link.
    north = {"all": [{"field": "site.name", "op": "eq", "value": "North field"}]}
    assert sorted(row["title"] for row in typed(select=["title"], where=north)) == ["day one", "day three"]
    ordered = typed(select=["title", "site.name"], order_by=[{"field": "site.name", "direction": "asc"}])
    assert [row.get("site.name") for row in ordered] == ["North field", "North field", "South yard", None]
    assert any(row["related"].get("sites_seen") for row in typed(related=["sites_seen"]))

    # A timeline has no typed query, so its refusal sends the agent to the other collection.
    with pytest.raises(OpError) as refusal:
        call(root, "record_memory", action="query", collection=DIARY, timeline={"field": "title"}, **name)
    assert "Read the linked row in its own collection" in refusal.value.message
    assert "typed query" not in refusal.value.message


DISTANCE_FIELDS = ('    distance: {type: enum, enum: ["5 km", "5 miles", "10 km"]}\n'
                   '    score: {type: enum, enum: ["9", "10", "n/a"]}\n')
#: The typed query filters only on a field with a declared index.
DISTANCE_INDEX = "indexes:\n  by_distance:\n    keys: [{field: distance}]\n"


def test_a_plain_filter_on_fixed_words_compares_whole_words_as_the_typed_query_does(service):
    """Defect: both sides were read by their leading number, so "5 km" also selected "5 miles"."""
    root = service.root
    create(root, "Diary", diary_text(DISTANCE_FIELDS, extra=DISTANCE_INDEX))
    for title, distance, score in (("park", "5 km", "9"), ("coast", "5 miles", "10"), ("town", "10 km", "n/a")):
        append(root, DIARY, {"title": title, "distance": distance, "score": score})

    def plain(*filters, **bounds):
        return titles(call(root, "record_memory", action="query", collection=DIARY, columns=["title"], **bounds,
                           filters=[{"column": column, "op": op, "value": value} for column, op, value in filters]))

    typed = call(root, "record_memory", action="query", collection=DIARY, query={
        "version": 1, "page": {"limit": 20}, "select": ["title"],
        "where": {"all": [{"field": "distance", "op": "eq", "value": "5 km"}]}})
    assert plain(("distance", "eq", "5 km")) == titles(typed) == ["park"]
    assert plain(("distance", "ne", "5 km")) == ["coast", "town"]
    # A scale keeps its order by number: as text, "10" would stand before "9" and "n/a" after it.
    assert plain(("score", "gt", "9")) == ["coast"]
    assert plain(("score", "gte", "9"), ("score", "ne", "n/a")) == ["coast", "park"]
    # A date bound is such an order too, and an order beside it leaves the other filter its whole words.
    assert plain(date_column="score", date_from="10") == ["coast"]
    assert plain(("distance", "gte", "5 km"), ("distance", "ne", "5 miles")) == ["park", "town"]
    spans = call(root, "record_memory", action="query", collection=DIARY,
                 timeline={"field": "distance", "value": {"op": "eq", "value": "5 km"}, "at": "2099-01-01"})
    assert [span["value"] for span in spans["spans"]] == ["5 km"], spans


def test_a_plain_filter_on_fixed_numbers_reads_one_number_however_it_is_written(service):
    """Defect: a JavaScript client sends 1.0 as 1, and a choice compared by its text lost that row."""
    root = service.root
    create(root, "Diary", diary_text('    dose: {type: enum, enum: [0.5, 1.0, 5, "5 or more", "10"]}\n'))
    for title, dose in (("half", 0.5), ("one", 1.0), ("five", 5), ("more", "5 or more"), ("ten", "10")):
        append(root, DIARY, {"title": title, "dose": dose})

    def plain(op, value):
        return titles(call(root, "record_memory", action="query", collection=DIARY, columns=["title"],
                           filters=[{"column": "dose", "op": op, "value": value}]))

    assert plain("eq", 1) == plain("eq", 1.0) == plain("eq", "1") == ["one"]
    assert plain("ne", 1) == ["five", "half", "more", "ten"]
    assert plain("eq", 5) == plain("eq", 5.0) == ["five"]
    assert plain("eq", "5 or more") == ["more"]
    assert plain("eq", 10) == plain("eq", 10.0) == ["ten"]
