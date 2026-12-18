"""A plain Records query on a field a revise added, and on a path through a declared reference.

Both used to fail after they had started and read as a busy store, whatever the load.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_collection_row_references import DIARY, SITE_FIELD, SITES, diary_text, sites_text
from test_collection_store_service import call
from test_collection_store_service import service as service
from test_collection_store_writer import manifest_path

from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime

MOOD_FIELD = "    mood: {type: string}\n"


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


def test_a_plain_filter_through_a_declared_link_hands_over_the_query_that_follows_it(service):
    root = service.root
    create(root, "Sites", sites_text())
    create(root, "Diary", diary_text(SITE_FIELD))
    append(root, SITES, {"code": "north", "name": "North field"})
    append(root, SITES, {"code": "south", "name": "South yard"})
    for title, site in (("day one", "north"), ("day two", "south"), ("day three", "north")):
        append(root, DIARY, {"title": title, "site": site})

    with pytest.raises(OpError) as refusal:
        call(root, "record_memory", action="query", collection=DIARY, columns=["title", "site.code"],
             filters=[{"column": "site.code", "op": "eq", "value": "north"}], limit=50)
    assert refusal.value.code == "INVALID_RECORD_QUERY_FIELD"
    assert "does not follow a link" in refusal.value.message
    # A single-field link holds the key itself, so the message says that filtering the link field gives the rows.
    assert "filtering 'site' itself with the same value" in refusal.value.message

    handed = refusal.value.details["follow_link"]["options"]["query"]
    assert handed == {"version": 1, "select": ["title", "site.code"],
                      "where": {"field": "site.code", "op": "eq", "value": "north"}}
    followed = call(root, "record_memory", action="query", collection=DIARY, query=handed)
    assert titles(followed) == ["day one", "day three"]
    assert titles(call(root, "record_memory", action="query", collection=DIARY, limit=50, columns=["title"],
                       filters=[{"column": "site", "op": "eq", "value": "north"}])) == titles(followed)
