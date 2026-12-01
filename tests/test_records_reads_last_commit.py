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
from test_collection_store_service import CID, OWNER, call, runtime
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)

from exomem import call_spans
from exomem.cli_ops import OpError
from exomem.governance.principal import request_scope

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


def test_a_read_that_leaves_the_snapshot_route_records_its_exit_reason(service):
    """The route and the reason of every store read are in its spans, so a drill counts queued reads by reason."""
    from exomem import access

    root, server = service.root, runtime._server(service.root)
    access.access_config_path(root).write_text("excluded: ['Unrelated/**']\n", encoding="utf-8")
    with store_thread_held(server) as (_holder, release):
        threading.Timer(0.3, release.set).start()
        reply, spans = with_spans(lambda: call(root, "record_memory", **QUERY))

    assert [row["title"] for row in reply["rows"]] == ["Canonical"]
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    assert names["store.read_beside"]["fields"]["served"] == 0, "the read answered on the queue route"
    assert names["store.call"]["fields"]["read"] == 1
    assert "store.read_exit.access_exclusions" in names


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


def test_a_move_of_the_lease_that_outlasts_the_deadline_answers_busy_naming_the_move(service, monkeypatch):
    root, manager = service.root, service.manager
    with monkeypatch.context() as moving:
        moving.setattr(manager, "_mutation_timeout_seconds", 0.25)
        with manager._store_condition:
            manager._store_handoff = manager._store_lease_moving = True
        try:
            with pytest.raises(OpError) as refused:
                call(root, "record_memory", **QUERY)
        finally:
            with manager._store_condition:
                manager._store_handoff = manager._store_lease_moving = False
                manager._store_condition.notify_all()
    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert "lease is moving" in refused.value.message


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
        held, spans = with_spans(lambda: call(root, "record_memory", **QUERY))
        assert time.monotonic() - started < 3, "the read waited for the store thread or the flush"
        names = {span["name"].split("@", 1)[0]: span for span in spans}
        assert names["store.read_beside"]["fields"]["served"] == 1 and "store.call" not in names, (
            "a held store thread and an idle one send the read down the same snapshot route")
        assert not holder.done() and flush.is_alive(), "the hold and the flush still run when the read returns"
    flush.join(20)
    assert flushed and flushed[0], "the export flush finishes after the hold ends"
    assert held["rows"] == idle["rows"]
    assert held["snapshot"] == idle["snapshot"]


def test_a_read_after_an_idle_release_sends_the_store_thread_one_empty_admission_unit(service, monkeypatch):
    root, manager, server = service.root, service.manager, runtime._server(service.root)
    assert manager._release_collection_store(manager._fencing_token, deadline=time.monotonic() + 10, release=True)
    assert manager._fencing_token is None, "the fixture must start from a released lease"
    units = []
    serve = server._serve
    monkeypatch.setattr(server, "_serve", lambda request: (units.append(request), serve(request))[1])

    reply, spans = with_spans(lambda: call(root, "record_memory", **QUERY))

    assert [row["title"] for row in reply["rows"]] == ["Canonical"]
    assert len(units) == 1, "the store thread ran more than the admission unit"
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    assert names["store.read_beside"]["fields"]["served"] == 1


def test_a_reader_waits_for_derivation_only_while_the_store_thread_is_between_turns(service):
    """Only the store thread derives, at the start of a turn, so a wait while it runs a unit cannot end early."""
    root, server = service.root, runtime._server(service.root)
    _until(lambda: runtime.drains(root))
    with store_thread_held(server):
        assert not runtime.drains(root)
    _until(lambda: runtime.drains(root))


def test_a_records_deadline_charges_row_visits_on_the_snapshot_route():
    """The allowance binds every Records read, not only one queued for the store thread (design D11)."""
    from exomem.query_engine import runtime as query_runtime

    limit = query_runtime.PROFILES["records"]["max_row_visits"]
    records, other = query_runtime.Deadline(1000), query_runtime.Deadline(1000)
    records.records = True
    with query_runtime.deadline_scope(other):
        query_runtime.charge_queued_record_visits(limit + 1)  # a deadline that bounds no Records read charges nothing
    with query_runtime.deadline_scope(records):
        query_runtime.charge_queued_record_visits(limit)
        with pytest.raises(query_runtime.RecordVisitLimit):
            query_runtime.charge_queued_record_visits(1)


def test_attention_findings_answer_while_the_store_thread_is_held(service, monkeypatch):
    """The queue answered "unknown" once its wait ended; a held thread is not a store that cannot answer."""
    from exomem.collection_store import edit_back

    root, server = service.root, runtime._server(service.root)
    with monkeypatch.context() as short, store_thread_held(server):
        short.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
        assert edit_back.attention_findings(root) == ([], None)


def test_a_save_by_title_refuses_while_the_store_is_not_open_and_the_store_thread_is_held(service, monkeypatch):
    """A title that a store collection may carry never queues: with no open store it is refused at its deadline.

    The fixture's file collection carries the same title, so only a save, which the open store may call ambiguous,
    must wait for the store to say so.
    """
    root, server = service.root, runtime._server(service.root)
    with store_thread_held(server), monkeypatch.context() as unopened:
        # The hold ends after this block restores the runtime, so the store thread never tries to open a second one.
        unopened.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
        unopened.setattr(server, "runtime", None)
        started = time.monotonic()
        with pytest.raises(OpError) as refused, request_scope(OWNER):
            runtime.titled_arguments("record_memory", root, {"action": "append", "collection": "Work"}, write=True)
        assert time.monotonic() - started < 3
    assert refused.value.code == "COLLECTION_STORE_UNAVAILABLE"


def test_a_snapshot_of_another_store_than_the_routed_one_is_withheld(service, monkeypatch):
    """A store replaced at the path during a read answers neither page: the read is not of the store it was routed to."""
    root, server = service.root, runtime._server(service.root)
    with monkeypatch.context() as replaced:
        # The snapshot reports another store's id than the one the read was routed to.
        replaced.setattr(server, "_store_ids", lambda _snapshot: ("another-store-id", "another-instance-id"))
        with pytest.raises(OpError) as refused:
            call(root, "record_memory", **QUERY)
    assert refused.value.code == "QUERY_RELEASE_CHANGED"


def test_a_snapshot_read_borrows_nothing_that_a_sourced_append_needs(service, monkeypatch):
    """Source metadata lends the idle store handle and refuses while any checkout borrows it (design D12)."""
    root, server = service.root, runtime._server(service.root)
    caller, borrowed = threading.get_ident(), []
    store_ids = server._store_ids

    def spy(snapshot):
        # The read has opened its snapshot when it asks for the store's identity, and has not yet returned.
        # The store thread asks too, in a checkout of its own, so only the caller's own borrow counts.
        if threading.get_ident() == caller:
            borrowed.append(caller in service.manager._store_borrowers)
        return store_ids(snapshot)

    monkeypatch.setattr(server, "_store_ids", spy)

    reply = call(root, "record_memory", **QUERY)

    assert reply["rows"] and borrowed == [False], "a store read in flight borrowed the store"


def test_a_move_of_the_lease_during_a_read_answers_retryable_busy(service, monkeypatch):
    """The read decided, then the lease began to move: the owner is told to repeat the read, not that ownership failed."""
    from exomem import request_budget

    root, manager, server = service.root, service.manager, runtime._server(service.root)
    admit = server.runtime._admit

    def admit_then_move(token, *, reads=False):
        admit(token, reads=reads)
        check = request_budget.store_read_checkpoint()
        if check is not None and check.wait_for_store_read_slot:  # the release stage of a read
            with manager._lock:
                manager._store_handoff = manager._store_lease_moving = True

    monkeypatch.setattr(server.runtime, "_admit", admit_then_move)
    try:
        with pytest.raises(OpError) as refused:
            call(root, "record_memory", **QUERY)
    finally:
        with manager._lock:
            manager._store_handoff = manager._store_lease_moving = False
    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert refused.value.details["status"] == "retryable" and refused.value.details["committed"] is False


def test_a_read_that_reruns_beside_the_store_spends_one_row_visit_allowance(service, monkeypatch):
    """A packed read that keeps failing falls back to the whole-collection read: both attempts charge one allowance."""
    from exomem.query_engine import packed
    from exomem.query_engine import runtime as query_runtime

    root = service.root
    expected = call(root, "record_memory", **QUERY)
    charged = []
    charge = query_runtime.Deadline.charge_record_visits
    monkeypatch.setattr(query_runtime.Deadline, "charge_record_visits",
                        lambda deadline, count, limit: (charged.append(count), charge(deadline, count, limit))[1])

    def one_overwide_packet(database, *_args, **_kwargs):
        database.execute("SELECT hex(zeroblob(524289))").fetchone()  # SQLite rejects the packed result

    with monkeypatch.context() as bounded:
        bounded.setattr(packed, "rows", one_overwide_packet)
        assert call(root, "record_memory", **QUERY)["rows"] == expected["rows"], "the rerun answers within the allowance"
        both_attempts = sum(charged)
        # One visit short of what the two attempts charge together: the first fits, the rerun does not.
        bounded.setitem(query_runtime.PROFILES["records"], "max_row_visits", both_attempts - 1)
        with pytest.raises(OpError) as spent:
            call(root, "record_memory", **QUERY)
    assert spent.value.code == "QUERY_COST_LIMIT"
