"""A drain of the collection store's readers gets a long background read out of its way.

A collection create closes the store's cached writer first, and waits a bounded time for the reads that borrow it.
The due-state rebuild audits the whole vault inside one such read, and it parks there while requests run. The service
starts as a service starts, so the create, the rebuild and the store thread are the real ones. The pass under test
never ends by itself: events decide the order, and only the drain can end the pass.
"""

from __future__ import annotations

import threading

import pytest
from test_collection_store_runtime import _create
from test_collection_store_runtime import (
    runtime as lone_runtime,  # noqa: F401  (the pytest fixture)
)
from test_collection_store_s1_gate import _until
from test_collection_store_service import (
    DAILY_PATH,
    ON,
    create_daily,
    cutovers_wait,
    late_clock,
    operational,
)
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_served import (
    QUOKKA,
    call,
    claimed_work,
    owner_coverage,
    page_ref,
    records_due_state,
    store_thread,
    worker_writes,
)
from test_vault_store_served import stored as stored  # noqa: F401  (the pytest fixture)

from evermatter import due_state, due_state_queue, foreground_priority, request_budget
from evermatter.collection_store import admission, capability, preview, runtime
from evermatter.foreground_activity import background_scope
from evermatter.governance.principal import library_scope

pytestmark = pytest.mark.timeout(300)

#: The stop publishes the store's replica. A loaded machine needs longer for that than a service's own stop allows.
SHUTDOWN_SECONDS = 60.0


@pytest.fixture
def parked(monkeypatch, stored):  # noqa: F811
    """The service's due-state queue on the S1 arm. Any yield may park for the whole test, and sets this event."""
    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setattr(capability, "RELEASED", ON)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    monkeypatch.setattr(foreground_priority, "MAX_YIELD_SECONDS", 150.0)
    waits, park = threading.Event(), foreground_priority._park

    def parking(*args, **kwargs):
        waits.set()
        return park(*args, **kwargs)

    monkeypatch.setattr(foreground_priority, "_park", parking)
    return waits


def _rebuild_in_the_background(monkeypatch, root, recompute):
    """Start the rebuild that a lost update asks for, on its own thread as the service runs it."""
    _until(lambda: due_state_queue.serves(root) and not due_state_queue.lost(root), seconds=60)
    monkeypatch.setattr(due_state_queue, "_sync", lambda: False)
    monkeypatch.setattr(due_state, "recompute", recompute)
    due_state_queue._held(root)._mark_lost()


def _create_finished(root):
    _until(lambda: runtime._SERVERS[root.resolve()].pending_create is None, seconds=60)


def _held(payload):
    """The rows that a projection holds for each collection, and the pages that it holds in each category."""
    return ({path: {item["key"] for item in claims["items"]} for path, claims in payload["claims"].items()},
            {category: set(pages) for category, pages in payload["categories"].items() if pages})


@pytest.mark.parametrize("state", ["parked", "working"])
def test_a_create_calls_back_a_due_state_rebuild_which_then_starts_again(stored, monkeypatch, parked, state):  # noqa: F811
    """Defect: a create was refused as busy for as long as a due-state rebuild read the store, because the rebuild
    waited at a yield for requests, or audited longer than the create may wait. The create stayed at the head of the
    save queue, so no later save ran."""
    recompute, attempts = due_state.recompute, []
    building, leave = threading.Event(), threading.Event()

    def long_audit(*args, **kwargs):
        attempts.append(threading.current_thread().name)
        if len(attempts) == 1:
            building.set()
            if state == "parked":
                foreground_priority.yield_to_foreground(max_wait=150.0)
            while not leave.wait(0.01):  # one unit of the audit
                request_budget.checkpoint()
        return recompute(*args, **kwargs)

    with store_thread(stored, shutdown_seconds=SHUTDOWN_SECONDS):
        work = claimed_work(stored)
        with foreground_priority.foreground():
            _rebuild_in_the_background(monkeypatch, stored, long_audit)
            assert building.wait(60)
            assert state == "working" or parked.wait(60)
            try:
                # Both land after the first pass's snapshot, so only the queue's kept items or a new pass hold them.
                row = call(stored, "record_memory", action="append", collection=work, item={"title": "A finding"},
                           why="record a finding")
                page = call(stored, "remember", **{**QUOKKA, "status": "active"})
                created = create_daily(stored)
            finally:
                leave.set()
        _until(lambda: not due_state_queue.lost(stored), seconds=60)
        owed = page_ref(stored, page["path"])
        _until(lambda: owed in owner_coverage(stored, work)["pending"])
        published = due_state.load(stored)
        _create_finished(stored)  # until its marker names the new collection, no read of the whole vault finds it
        with background_scope(stored), library_scope():
            fresh = runtime.read_served(stored, lambda: recompute(stored))

    assert operational(created)["status"] == "committed"
    # A create closes the writer more than once, so it may call back a second pass too.
    assert len(attempts) >= 2 and set(attempts) == {"exomem-due-state-rebuild"}
    assert row["item_key"] in _held(published)[0][work]
    assert DAILY_PATH in published["claims"]
    held, whole = _held(published), _held(fresh)
    assert [{key: (one.get(key), other.get(key)) for key in {*one, *other} if one.get(key) != other.get(key)}
            for one, other in zip(held, whole, strict=True)] == [{}, {}]


def test_a_rebuild_while_a_create_publishes_keeps_the_new_collection(stored, monkeypatch, parked):  # noqa: F811
    """Defect: a rebuild that started after a create's commit and before its marker named the collection left the
    collection out, and dropped the create's own item as one that it had read. A create that calls a rebuild back
    puts the next pass there."""
    late = [True]
    monkeypatch.setattr(admission, "time", late_clock(late))  # the request's own attempt ends at once
    waiting = cutovers_wait(monkeypatch)
    with store_thread(stored, shutdown_seconds=SHUTDOWN_SECONDS):
        _until(lambda: due_state_queue.serves(stored) and not due_state_queue.lost(stored), seconds=60)
        try:
            created = create_daily(stored)
            _until(lambda: DAILY_PATH in due_state.load(stored)["claims"], seconds=60)
            _rebuild_in_the_background(monkeypatch, stored, due_state.recompute)
            _until(lambda: not due_state_queue.lost(stored), seconds=60)
            pending = runtime._SERVERS[stored.resolve()].pending_create
            published = due_state.load(stored)
        finally:
            late[0] = waiting[0] = False
        _create_finished(stored)

    assert operational(created)["status"] == "committed" and pending, "the create still published during the rebuild"
    assert DAILY_PATH in published["claims"]


@pytest.mark.parametrize("reader", ["request", "slice"])
def test_a_create_waits_for_a_read_that_cannot_start_again(stored, monkeypatch, parked, reader):  # noqa: F811
    """Defect: a drain ended a request's read, or a background slice whose caller takes a refusal for a collection
    that it could not read. Or the slice stayed parked for requests while the create waited for it."""
    draining, answers, retire = threading.Event(), [], runtime.CollectionStoreRuntime.retire_idle_handle
    borrowed = threading.Event()

    def retiring(self, *, drain_seconds=0.0, **kwargs):
        if drain_seconds:
            draining.set()
        return retire(self, drain_seconds=drain_seconds, **kwargs)

    def units():
        borrowed.set()
        if reader == "slice":
            foreground_priority.yield_to_foreground(max_wait=150.0)
        assert draining.wait(60)
        for _ in range(20):
            foreground_priority.yield_to_foreground(max_wait=150.0)
            request_budget.checkpoint()
        return "whole"

    def read():
        if reader == "slice":
            with background_scope(stored), library_scope(), foreground_priority.bulk():
                answers.append(runtime.read_slice(stored, units))
        else:
            # A request's read is never called back, whatever scope it runs in.
            with library_scope(), foreground_priority.foreground(), foreground_priority.restartable():
                answers.append(runtime.read_served(stored, units, queue=True))

    with store_thread(stored, shutdown_seconds=SHUTDOWN_SECONDS):
        monkeypatch.setattr(runtime.CollectionStoreRuntime, "retire_idle_handle", retiring)
        with foreground_priority.foreground():
            thread = threading.Thread(target=read)
            thread.start()
            assert borrowed.wait(60)
            assert reader == "request" or parked.wait(60)
            created = create_daily(stored)
        thread.join(60)

    assert operational(created)["status"] == "committed"
    assert answers == ["whole"]


def test_drains_that_follow_each_other_cannot_keep_a_rebuild_from_finishing(stored, monkeypatch, parked):  # noqa: F811
    """Defect: each drain of the store's readers ended the rebuild that it met, so a vault whose drains kept coming
    never got its due-state projection back."""
    recompute, attempts = due_state.recompute, []

    def audit(*args, **kwargs):
        attempts.append(threading.current_thread().name)
        request_budget.checkpoint()
        return recompute(*args, **kwargs)

    monkeypatch.setattr(due_state_queue, "GIVE_WAY_SECONDS", 0.0)
    with store_thread(stored, shutdown_seconds=SHUTDOWN_SECONDS):
        _until(lambda: due_state_queue.serves(stored) and not due_state_queue.lost(stored), seconds=60)
        runtime._SERVERS[stored.resolve()].manager._store_drain.set()  # a drain waits at every moment
        _rebuild_in_the_background(monkeypatch, stored, audit)
        _until(lambda: not due_state_queue.lost(stored), seconds=60)

    assert len(attempts) == 2, "the first pass gave way, and the next one ran to its end"


def test_a_source_custody_write_calls_back_a_background_read(lone_runtime):  # noqa: F811
    """Defect: a Source's custody write was refused as busy for as long as a long background read borrowed the store."""
    manager, borrowed, leave, ended = lone_runtime.manager, threading.Event(), threading.Event(), []

    def long_read():
        try:
            with foreground_priority.restartable(), manager._collection_store_checkout():
                borrowed.set()
                while not leave.wait(0.01):
                    request_budget.checkpoint()
        except foreground_priority.Recalled:
            ended.append("recalled")

    _create(lone_runtime)
    thread = threading.Thread(target=long_read)
    with preview.preview_store(lone_runtime.root, lone_runtime):
        thread.start()
        try:
            assert borrowed.wait(60)
            with manager.mutation_guard(lone_runtime.root, operation="source_metadata_test"):
                with preview.source_metadata_phase(lone_runtime.root).source_metadata():
                    borrowers = dict(manager._store_borrowers)
        finally:
            leave.set()
            thread.join(60)

    assert ended == ["recalled"]
    assert borrowers == {}
