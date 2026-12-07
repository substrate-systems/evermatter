import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_collection_store_service import CID, call
from test_collection_store_service import service as service
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import manifest_text

from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.query_engine import runtime as query_runtime


@pytest.mark.parametrize(("row_visits", "whole_read", "fits"), [
    (1, False, False), (2, False, False), (4, False, True),
    (1, True, False), (2, True, False), (6, True, True),
])
def test_queued_records_refuses_before_restarting_or_exceeding_its_allowance(
    service, monkeypatch, row_visits, whole_read, fits,
):
    root, server = service.root, runtime._server(service.root)
    assert call(root, "record_memory", action="append", collection=CID, item={"title": "Second"},
                why="second row")["outcome"] == "committed"
    query = dict(action="query", collection=CID, columns=["title"], limit=1)
    if whole_read:
        query["sort_by"] = "item_version"
    expected = call(root, "record_memory", **query)
    assert expected["total_matched"] == 2

    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(5)

    def ordinary_route(*_args):
        release.set()
        return False

    monkeypatch.setattr(runtime.connection, "records_snapshot_eligible", ordinary_route)
    monkeypatch.setitem(query_runtime.PROFILES["records"], "max_row_visits", row_visits)
    with ThreadPoolExecutor(max_workers=1) as worker:
        occupied = worker.submit(server.call, occupy, wake_maintenance=False)
        try:
            assert entered.wait(2)
            if fits:
                assert call(root, "record_memory", **query)["rows"] == expected["rows"]
            else:
                with pytest.raises(OpError) as failure:
                    call(root, "record_memory", **query)
                assert failure.value.code == "QUERY_COST_LIMIT"
        finally:
            release.set()
            occupied.result(timeout=5)


@pytest.mark.query_deadline
@pytest.mark.parametrize("service", [sqlite_text(manifest_text().replace(
    "    count: {type: integer}\n", "    related: {type: array, items: {type: link}}\n",
))], indirect=True, ids=["linked"])
@pytest.mark.parametrize("shape", ["titles", "titles-and-links", "every-column", "ineligible-collection"])
def test_contended_records_answer_after_a_store_request_longer_than_their_budget(service, monkeypatch, shape):
    """A store request outlasts the shipped Records budget. A query the snapshot can serve answers during it;
    every other query waits in the store queue, as before, and answers when the request ends."""
    root, server = service.root, runtime._server(service.root)
    query = {"action": "query", "collection": CID}
    if shape != "every-column":
        query["columns"] = ["title", "related"] if shape == "titles-and-links" else ["title"]
    expected = call(root, "record_memory", **query)
    if shape == "ineligible-collection":
        monkeypatch.setattr(runtime.connection, "records_snapshot_eligible", lambda *_args: False)
    entered = threading.Event()

    def occupy():
        entered.set()
        time.sleep(3.0)  # past the 2 s wall bound of the shipped 1 s Records budget

    with ThreadPoolExecutor(max_workers=1) as worker:
        held = worker.submit(server.call, occupy, wake_maintenance=False)
        assert entered.wait(5)
        answer = call(root, "record_memory", **query)
        answered_during_request = not held.done()
        held.result(timeout=10)
    assert answer["rows"] == expected["rows"]
    if shape == "titles":
        assert answered_during_request
