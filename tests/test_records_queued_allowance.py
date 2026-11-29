import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_collection_store_service import CID, call
from test_collection_store_service import service as service

from exomem.cli_ops import OpError
from exomem.collection_store import runtime
from exomem.query_engine import runtime as query_runtime


@pytest.mark.parametrize(("row_visits", "whole_read", "fits"), [
    (1, False, False), (2, False, False), (6, False, True),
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
