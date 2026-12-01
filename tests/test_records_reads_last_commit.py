"""A store read answers from the store's last commit while the store thread is held.

OpenSpec serve-records-reads-from-the-last-commit. Each case serves a disposable store-mode
vault, holds the store thread the way a long maintenance job does, and calls the dispatcher
the way MCP, REST and the CLI do. Invented names only.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from test_collection_store_s1_gate import _until
from test_collection_store_service import CID, call, runtime
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)

from exomem import call_spans
from exomem.cli_ops import OpError

QUERY = dict(action="query", collection=CID, columns=["title"], limit=10)


@contextmanager
def store_thread_held(server):
    """Occupy the store thread, as a long maintenance unit does, until the block ends."""
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(30)

    with ThreadPoolExecutor(max_workers=1) as worker:
        holder = worker.submit(server.call, occupy, wake_maintenance=False)
        assert entered.wait(5)
        try:
            yield holder, release
        finally:
            release.set()
            holder.result(timeout=15)


def hold_a_candidate(root, collection=CID):
    """Leave a held candidate in ``collection``: the owner's append that its schema refuses keeps the item."""
    with pytest.raises(OpError) as refused:
        call(root, "record_memory", action="append", collection=collection,
             item={"title": "Held", "count": "invalid"}, why="retain the candidate")
    assert refused.value.code == "SCHEMA_FIELD_TYPE" and refused.value.details["held"]["held_id"]


def with_spans(work):
    """The spans that one call records, as the call ledger would row them."""
    token = "reads-last-commit"
    handle = call_spans.MCP_CALL_TOKEN.set(token)
    try:
        result = work()
    finally:
        spans = call_spans.pop_call_spans(token)
        call_spans.MCP_CALL_TOKEN.reset(handle)
    return result, spans


@pytest.mark.parametrize("exit_reason", ["held_candidates", "access_exclusions"])
def test_a_read_that_leaves_the_snapshot_route_records_its_exit_reason(service, monkeypatch, exit_reason):
    """The route and the reason of every store read are in its spans, so a drill counts queued reads by reason."""
    root, server = service.root, runtime._server(service.root)
    if exit_reason == "held_candidates":
        hold_a_candidate(root)
    else:
        from exomem import access

        access.access_config_path(root).write_text("excluded: ['Unrelated/**']\n", encoding="utf-8")
    with store_thread_held(server) as (_holder, release):
        threading.Timer(0.3, release.set).start()
        reply, spans = with_spans(lambda: call(root, "record_memory", **QUERY))

    assert [row["title"] for row in reply["rows"]] == ["Canonical"]
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    assert names["store.read_beside"]["fields"]["served"] == 0, "the read answered on the queue route"
    assert names["store.call"]["fields"]["read"] == 1
    assert f"store.read_exit.{exit_reason}" in names


def test_authority_that_changes_twice_during_a_read_answers_query_release_changed(service, monkeypatch):
    """The first change withholds the page for one fresh snapshot; the second ends the read with its own code."""
    root, server = service.root, runtime._server(service.root)
    with monkeypatch.context() as changing:
        changing.setattr(service.manager, "_mutation_timeout_seconds", 5)
        with store_thread_held(server):
            changing.setattr(service.manager, "_grant_fresh", lambda: False)
            with pytest.raises(OpError) as refused:
                call(root, "record_memory", **QUERY)
    assert refused.value.code == "QUERY_RELEASE_CHANGED"
    assert refused.value.details["status"] == "retryable"


def test_a_move_of_the_lease_that_outlasts_the_deadline_answers_busy_naming_the_handoff(service, monkeypatch):
    root, manager = service.root, service.manager
    with monkeypatch.context() as moving:
        moving.setattr(manager, "_mutation_timeout_seconds", 0.25)
        with manager._store_condition:
            manager._store_handoff = True
        try:
            with pytest.raises(OpError) as refused:
                call(root, "record_memory", **QUERY)
        finally:
            with manager._store_condition:
                manager._store_handoff = False
                manager._store_condition.notify_all()
    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert "handoff" in refused.value.message


def test_an_owner_read_answers_while_a_job_holds_the_store_thread_and_an_export_flush_waits(service, monkeypatch):
    """The acceptance test: a held store thread and a short mutation timeout never refuse or delay the owner."""
    root, server = service.root, runtime._server(service.root)
    hold_a_candidate(root)
    idle = call(root, "record_memory", **QUERY)
    assert idle["rows"], "the fixture collection has rows"
    flushed = []
    with monkeypatch.context() as short, store_thread_held(server) as (holder, _release):
        short.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
        flush = threading.Thread(target=lambda: flushed.append(runtime.flush_for_export(root, timeout=20)))
        flush.start()
        _until(lambda: service.manager._store_handoff)
        started = time.monotonic()
        held = call(root, "record_memory", **QUERY)
        assert time.monotonic() - started < 3, "the read waited for the store thread or the flush"
        assert not holder.done() and flush.is_alive(), "the hold and the flush still run when the read returns"
    flush.join(20)
    assert flushed and flushed[0], "the export flush finishes after the hold ends"
    assert held["rows"] == idle["rows"]
    assert held["snapshot"] == idle["snapshot"]
