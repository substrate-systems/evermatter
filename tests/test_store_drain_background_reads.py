"""No background pass over the whole vault stands in the way of a drain of the collection store's readers.

A collection create, a publication and a takeover close the store's cached writer first, and wait a bounded time for
the reads that borrow it. The due-state rebuild audits the whole vault, and it parks for requests as it does so. It
reads the store in slices, so the drain waits for one slice at most. The service starts as a service starts, so the
create, the rebuild and the store thread are the real ones, and events decide the order.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from contextlib import nullcontext

import pytest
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
    NOTES,
    QUOKKA,
    call,
    claimed_work,
    commit,
    declare_work,
    owner_coverage,
    page_ref,
    records_due_state,
    store_thread,
    worker_writes,
)
from test_vault_store_served import stored as stored  # noqa: F401  (the pytest fixture)

from evermatter import (
    artifact_role_state,
    due_state,
    due_state_queue,
    find_corpus,
    foreground_priority,
    request_budget,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import admission, capability, connection, runtime
from evermatter.foreground_activity import background_scope
from evermatter.governance.principal import library_scope
from evermatter.vault_store import read, write

pytestmark = pytest.mark.timeout(300)

#: The stop publishes the store's replica. A loaded machine needs longer for that than a service's own stop allows.
SHUTDOWN_SECONDS = 60.0
REBUILD = "exomem-due-state-rebuild"


@pytest.fixture
def served(monkeypatch, stored):  # noqa: F811
    """The vault for the service's due-state queue on the S1 arm. A yield to a request may park for the whole test."""
    worker_writes(monkeypatch)
    records_due_state(monkeypatch)
    monkeypatch.setattr(capability, "RELEASED", ON)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    monkeypatch.setattr(foreground_priority, "MAX_YIELD_SECONDS", 150.0)
    return stored


def _rebuild_in_the_background(monkeypatch, root, passes=None):
    """Start the rebuild that a lost update asks for, on its own thread as the service runs it.

    Returns the list that gets one entry for each pass, when the pass begins to build. A test whose fault depends on
    the pass gives that list, so that the pass cannot come to the fault before the test has the list.
    """
    recompute, passes = due_state.recompute, passes if passes is not None else []

    def counted(*args, **kwargs):
        if threading.current_thread().name == REBUILD:
            passes.append(True)
        return recompute(*args, **kwargs)

    _until(lambda: due_state_queue.serves(root) and not due_state_queue.lost(root), seconds=60)
    monkeypatch.setattr(due_state_queue, "_sync", lambda: False)
    monkeypatch.setattr(due_state, "recompute", counted)
    due_state_queue._held(root)._mark_lost()
    return passes


def _hold_the_rebuild(monkeypatch, wait):
    """Run ``wait`` in the rebuild's audit once it has read the pages, and before it reads any collection's claims."""
    build = artifact_role_state.build

    def held(*args, **kwargs):
        if threading.current_thread().name == REBUILD:
            wait()
        return build(*args, **kwargs)

    monkeypatch.setattr(artifact_role_state, "build", held)


def _refuse_reads(monkeypatch, refused):
    """The store refuses each read beside it for which ``refused()`` is true."""
    read_beside = runtime.StoreServer.read_beside

    def refusing(self, work, **kwargs):
        if refused():
            raise connection.busy("the store is taken over")
        return read_beside(self, work, **kwargs)

    monkeypatch.setattr(runtime.StoreServer, "read_beside", refusing)


def _rebuilt(root):
    """Wait until the rebuild's thread is at its end, with its last log line, and readers get what it built.

    The mark of the lost update goes before both, so a test that waited for the mark alone could assert too early.
    """
    projection = due_state_queue._held(root)
    _until(lambda: not projection.lost and str(projection.root) not in due_state._WARMING
           and projection.current is projection.published, seconds=120)


def _create_finished(root):
    _until(lambda: runtime._SERVERS[root.resolve()].pending_create is None, seconds=60)


def _held(payload):
    """The rows that a projection holds for each collection, and the pages that it holds in each category."""
    return ({path: {item["key"] for item in claims["items"]} for path, claims in payload["claims"].items()},
            {category: set(pages) for category, pages in payload["categories"].items() if pages})


@pytest.mark.parametrize(("audit", "publisher"), [("parked", False), ("working", True)])
def test_a_create_finishes_beside_a_due_state_rebuild(served, monkeypatch, audit, publisher):
    """Defect: a create was refused as busy for as long as a due-state rebuild read the store, because the rebuild
    waited at a yield for requests, or audited longer than the create may wait. The create stayed at the head of the
    save queue, so no later save ran. Or a create that its request left to the publisher never finished there."""
    building, leave, late = threading.Event(), threading.Event(), [publisher]

    def long_audit():
        building.set()
        while not leave.wait(0.01):  # one unit of the audit
            request_budget.checkpoint()
            foreground_priority.yield_to_foreground(max_wait=150.0)

    _hold_the_rebuild(monkeypatch, long_audit)
    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        work = claimed_work(served)
        passes = _rebuild_in_the_background(monkeypatch, served)
        try:
            assert building.wait(120)
            # All three land after the pass read its pages, so only the queue's kept items hold them.
            with foreground_priority.foreground() if audit == "parked" else nullcontext():
                row = call(served, "record_memory", action="append", collection=work, item={"title": "A finding"},
                           why="record a finding")
                page = call(served, "remember", **{**QUOKKA, "status": "active"})
                if publisher:
                    monkeypatch.setattr(admission, "time", late_clock(late))  # the request's own attempt ends at once
                created = create_daily(served)
            left = runtime._SERVERS[served.resolve()].pending_create is not None
            late[0] = False
            _create_finished(served)
            during = len(passes), due_state_queue.lost(served)
        finally:
            late[0] = False
            leave.set()
        _rebuilt(served)
        owed = page_ref(served, page["path"])
        _until(lambda: owed in owner_coverage(served, work)["pending"])
        published = due_state.load(served)
        with background_scope(served), library_scope():
            fresh = runtime.read_served(served, lambda: due_state.recompute(served))

    assert operational(created)["status"] == "committed"
    assert left or not publisher, "the request left its create to the publisher"
    assert during == (1, True), "the create finished while the first pass still ran"
    assert row["item_key"] in _held(published)[0][work]
    assert DAILY_PATH in published["claims"]
    held, whole = _held(published), _held(fresh)
    assert [{key: (one.get(key), other.get(key)) for key in {*one, *other} if one.get(key) != other.get(key)}
            for one, other in zip(held, whole, strict=True)] == [{}, {}]


@pytest.mark.parametrize("projection", ["held", "missing"])
def test_a_rebuild_while_a_create_publishes_keeps_the_new_collection(served, monkeypatch, projection):
    """Defect: a rebuild that started after a create's commit and before its marker named the collection left the
    collection out, and dropped the create's own item as one that it had read."""
    late = [True]
    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        if projection == "held":
            claimed_work(served)
        monkeypatch.setattr(admission, "time", late_clock(late))  # the request's own attempt ends at once
        waiting = cutovers_wait(monkeypatch)
        try:
            created = create_daily(served)
            before = due_state.load(served)
            _rebuild_in_the_background(monkeypatch, served)
            _rebuilt(served)
            pending = runtime._SERVERS[served.resolve()].pending_create
            published = due_state.load(served)
        finally:
            late[0] = waiting[0] = False
        _create_finished(served)

    assert operational(created)["status"] == "committed" and pending, "the create still published during the rebuild"
    assert (before is None) is (projection == "missing")
    assert DAILY_PATH in published["claims"]


def test_a_slice_does_not_wait_for_requests_while_a_create_waits_for_it(served, monkeypatch):
    """Defect: a background read of one collection parked for requests while it borrowed the store, so a create that
    a request waited for was refused as busy."""
    draining, borrowed, answers = threading.Event(), threading.Event(), []
    retire = runtime.CollectionStoreRuntime.retire_idle_handle

    def retiring(self, *, drain_seconds=0.0, **kwargs):
        if drain_seconds:
            draining.set()
        return retire(self, drain_seconds=drain_seconds, **kwargs)

    def units():
        borrowed.set()
        foreground_priority.yield_to_foreground(max_wait=150.0)
        assert draining.wait(60)
        for _unit in foreground_priority.yielding_in_bulk(range(20)):
            request_budget.checkpoint()
        return "whole"

    def read_one():
        with background_scope(served), library_scope(), foreground_priority.bulk():
            answers.append(runtime.read_slice(served, units))

    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        monkeypatch.setattr(runtime.CollectionStoreRuntime, "retire_idle_handle", retiring)
        with foreground_priority.foreground():
            thread = threading.Thread(target=read_one)
            thread.start()
            assert borrowed.wait(60)
            created = create_daily(served)
        thread.join(60)

    assert operational(created)["status"] == "committed"
    assert answers == ["whole"]


def test_a_rebuild_holds_no_borrow_and_no_snapshot_between_its_slices(served, monkeypatch):
    """Defect: a rebuild kept one read of the store open for its whole length. Creates and publications waited for its
    borrow, and its snapshot kept the store's WAL from being copied back."""
    give_way, parse, passed, held = foreground_priority.yield_to_foreground, find_corpus.parse_page, [], set()

    def look(where):
        if threading.current_thread().name != REBUILD or getattr(foreground_priority._local, "borrowing", False):
            return
        passed.append(where)
        if threading.get_ident() in runtime._SERVERS[served.resolve()].manager._store_borrowers:
            held.add((where, "borrow"))
        if read.snapshot_open():
            held.add((where, "snapshot"))

    def yields(*args, **kwargs):
        look("yield")
        return give_way(*args, **kwargs)

    def parses(*args, **kwargs):
        look("page")
        return parse(*args, **kwargs)

    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        claimed_work(served)
        monkeypatch.setattr(foreground_priority, "yield_to_foreground", yields)
        monkeypatch.setattr(find_corpus, "parse_page", parses)
        _rebuild_in_the_background(monkeypatch, served)
        _rebuilt(served)

    assert {"yield", "page"} == set(passed)
    assert held == set()


@pytest.mark.parametrize("cause", ["a refused slice", "an import"])
def test_a_rebuild_that_did_not_read_the_whole_store_starts_again(served, monkeypatch, cause):
    """Defect: a rebuild published a collection as unreadable or empty because the store was busy when the rebuild came
    to it, or because the collection moved from its files into the store during the rebuild."""
    stored_collections = due_state_queue._stored_collections
    publish_build, builds = due_state_queue._Projection._publish_build, []
    passes, refusals, imports = [], [True], [("an-import", "a/collection.md", "a/items", 1)]

    def refused():
        return (cause == "a refused slice" and len(passes) == 1 and threading.current_thread().name == REBUILD
                and bool(refusals) and refusals.pop())

    def importing(root):
        found = stored_collections(root)
        return found | {imports.pop()} if cause == "an import" and len(passes) == 1 and imports else found

    def publishing(self, payload, *args):
        builds.append(_held(payload)[0])
        return publish_build(self, payload, *args)

    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        work = claimed_work(served)
        row = call(served, "record_memory", action="append", collection=work, item={"title": "A finding"},
                   why="record a finding")
        monkeypatch.setattr(runtime, "PASS_WAIT_SECONDS", 0.0)
        _refuse_reads(monkeypatch, refused)
        monkeypatch.setattr(due_state_queue, "_stored_collections", importing)
        monkeypatch.setattr(due_state_queue._Projection, "_publish_build", publishing)
        _rebuild_in_the_background(monkeypatch, served, passes)
        _rebuilt(served)

    assert len(passes) > 1
    assert len(builds) == 1 and row["item_key"] in builds[0][work]


def test_a_rebuild_keeps_the_items_of_a_collection_whose_manifest_changed_meanwhile(served, monkeypatch):
    """Defect: a row and then a new manifest landed before a rebuild read their collection. The row's delta, replayed on
    the newer manifest, dropped every other item, and the coverage stayed incomplete with no lost update marked."""
    building, leave = threading.Event(), threading.Event()

    def wait():
        building.set()
        assert leave.wait(120)

    _hold_the_rebuild(monkeypatch, wait)
    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        work = claimed_work(served)
        first = call(served, "record_memory", action="append", collection=work, item={"title": "A finding"},
                     why="record a finding")
        passes = _rebuild_in_the_background(monkeypatch, served)
        try:
            assert building.wait(120)
            second = call(served, "record_memory", action="append", collection=work, item={"title": "Another finding"},
                          why="record a finding")
            declare_work(served, claims={"terms": ["quokka", "census", "dawn"], "match": {"category": ["finding"]}})
        finally:
            leave.set()
        _rebuilt(served)
        published = due_state.load(served)
        with background_scope(served), library_scope():
            fresh = runtime.read_served(served, lambda: due_state.recompute(served))

    row, whole = published["claims"][work], fresh["claims"][work]
    assert row["complete"] and row["manifest_stable_hash"] == whole["manifest_stable_hash"]
    assert {first["item_key"], second["item_key"]} <= _held(published)[0][work] == _held(fresh)[0][work]
    assert len(passes) == 1, "a new manifest costs no second pass"


def test_a_repair_that_the_store_refused_is_left_to_a_background_rebuild(served, monkeypatch):
    """Defect: a reconcile whose rebuild the store refused reported nothing, and the queue then kept every later item,
    because only a rebuild that publishes lets them go."""
    repairing, refusals = threading.current_thread(), [True]

    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        claimed_work(served)
        projection = due_state_queue._held(served)
        _until(lambda: not projection.lost and not projection.keep, seconds=60)
        monkeypatch.setattr(due_state_queue, "_sync", lambda: False)
        published = projection.publishes
        _refuse_reads(monkeypatch, lambda: threading.current_thread() is repairing and refusals and refusals.pop())
        with background_scope(served), library_scope(), pytest.raises(due_state_queue._Refused):
            due_state.reconcile(served)
        _until(lambda: projection.publishes > published, seconds=120)
        kept = projection.keep, projection.keeping

    assert kept == (False, None)


def test_a_repair_that_fails_leaves_no_later_item_kept(served, monkeypatch):
    """Defect: a reconcile whose rebuild failed on a fault left no rebuild behind it, and the queue then kept every
    later item in memory, because only a rebuild that publishes let them go."""
    recompute, faults = due_state.recompute, [True]

    def damaged(*args, **kwargs):
        if faults:
            faults.pop()
            raise RuntimeError("a page of the vault is damaged")
        return recompute(*args, **kwargs)

    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        work = claimed_work(served)
        projection = due_state_queue._held(served)
        _until(lambda: not projection.lost and not projection.keep, seconds=60)
        monkeypatch.setattr(due_state_queue, "_sync", lambda: False)
        monkeypatch.setattr(due_state, "recompute", damaged)
        counted, publishes = projection.lost_count, projection.publishes
        with background_scope(served), library_scope(), pytest.raises(RuntimeError, match="damaged"):
            due_state.reconcile(served)
        row = call(served, "record_memory", action="append", collection=work, item={"title": "A later finding"},
                   why="record a finding")
        _until(lambda: row["item_key"] in _held(due_state.load(served))[0][work], seconds=60)
        kept = projection.keep, projection.keeping
        told = projection.lost, projection.lost_count, projection.publishes
        with background_scope(served), library_scope():
            repaired = due_state.reconcile(served)

    assert kept == (False, None)
    assert told == (False, counted, publishes), "no update was lost, and no rebuild hid that"
    assert row["item_key"] in _held(repaired)[0][work]


@pytest.mark.parametrize("other", ["builds", "is handed over", "is replayed", None])
def test_a_failed_rebuild_lets_the_kept_items_go_only_when_no_other_build_needs_them(tmp_path, monkeypatch, other):
    """Defect: a rebuild that failed beside another one dropped the items that the other one still had to replay."""
    projection = due_state_queue._Projection(tmp_path)
    projection.building = int(other == "builds")
    build = ({}, None, 0, 0)
    projection.handed = build if other == "is handed over" else None
    projection.build = build if other == "is replayed" else None
    projection.lost, projection.lost_count = True, 3

    def fails(_build):
        raise RuntimeError("a page of the vault is damaged")

    monkeypatch.setattr(projection, "_build_served", fails)
    with pytest.raises(RuntimeError):
        projection._rebuild(dict, wait=0.0)

    assert projection.keep is (other is not None)
    assert (projection.lost, projection.lost_count) == (True, 3)


def test_a_background_rebuild_that_a_read_bound_ends_starts_again(served, monkeypatch):
    """Defect: a read that ran out of its bound ended the rebuild's thread, because it is no ordinary exception. The
    lost update stayed marked, no later rebuild could start, and the queue kept every later item."""
    recompute, ends = due_state.recompute, [True]

    def ended(*args, **kwargs):
        if threading.current_thread().name == REBUILD and ends:
            ends.pop()
            raise request_budget.ReadBudgetExhausted()
        return recompute(*args, **kwargs)

    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        claimed_work(served)
        monkeypatch.setattr(due_state, "recompute", ended)
        passes = _rebuild_in_the_background(monkeypatch, served)
        _rebuilt(served)
        projection = due_state_queue._held(served)
        kept = projection.keep, projection.keeping

    assert len(passes) == 2 and kept == (False, None)


def test_an_older_build_that_publishes_last_tells_readers_of_the_update_it_lacks(served, monkeypatch):
    """Defect: an item failed while a build ran, and a newer build read its commit and cleared the mark. The older
    build then published without that commit, and readers were not told until the next rebuild."""
    recompute, persist = due_state.recompute, due_state._persist_delta
    built, publish, again, finish = (threading.Event() for _ in range(4))
    passes, fails = [], [True]

    def ordered(*args, **kwargs):
        if threading.current_thread().name == "older":
            payload = recompute(*args, **kwargs)
            built.set()
            assert publish.wait(90)
            return payload
        if threading.current_thread().name == REBUILD:
            passes.append(True)
            if len(passes) == 2:
                again.set()
                assert finish.wait(60)
        return recompute(*args, **kwargs)

    def damaged(*args, **kwargs):
        if fails and due_state_queue.draining(served) is not None:
            fails.pop()
            raise RuntimeError("the delta is damaged")
        return persist(*args, **kwargs)

    def reconcile():
        with background_scope(served), library_scope():
            due_state.reconcile(served)

    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        work = claimed_work(served)
        projection = due_state_queue._held(served)
        _until(lambda: not projection.lost and not projection.keep, seconds=60)
        monkeypatch.setattr(due_state_queue, "_sync", lambda: False)
        monkeypatch.setattr(due_state_queue, "FAILED_APPLY_REBUILD_SECONDS", 0.0)
        monkeypatch.setattr(due_state, "recompute", ordered)
        monkeypatch.setattr(due_state, "_persist_delta", damaged)
        counted = projection.lost_count
        before = due_state_queue._snapshot_points(served.resolve())
        older = threading.Thread(target=reconcile, name="older")
        older.start()
        try:
            assert built.wait(60)
            row = call(served, "record_memory", action="append", collection=work, item={"title": "A later finding"},
                       why="record a finding")["item_key"]
            _until(lambda: projection.lost_count > counted, seconds=60)
            _rebuilt(served)
            newer = row in _held(due_state.load(served))[0][work]
            publish.set()
            assert again.wait(60)
            # The rebuild is asked for before the older payload is stored for readers.
            _until(lambda: row not in _held(due_state.load(served))[0][work], seconds=60)
            told, pin, covered = due_state_queue.lost(served), projection.pin, projection.covered
        finally:
            publish.set()
            finish.set()
            older.join(120)
        _rebuilt(served)
        repaired = row in _held(due_state.load(served))[0][work]

    assert newer
    assert told, "the payload lacks a commit, so readers are told"
    assert pin == before and pin.before(covered), "the pin is before the commit that the payload lacks"
    assert repaired


def test_an_inline_rebuild_that_a_read_bound_ends_can_start_again(tmp_path, monkeypatch):
    """Defect: a read that ran out of its bound left the inline rebuild marked as running, so none started again."""
    projection, tries = due_state_queue._Projection(tmp_path), []

    def ended(_build):
        tries.append(True)
        raise request_budget.ReadBudgetExhausted()

    monkeypatch.setattr(due_state_queue, "_sync", lambda: True)
    monkeypatch.setattr(projection, "_build_served", ended)
    for _ in range(2):
        projection.request_rebuild()

    assert len(tries) == 2 and not projection.rebuilding


class _Builds:
    """The builds of a projection whose drainer is the test. Each build waits until the test lets it end."""

    def __init__(self, monkeypatch, root):
        self.projection = due_state_queue._Projection(root)
        self.before = set(threading.enumerate())
        self.begun, self.end = queue.Queue(), queue.Queue()
        self.by = []
        monkeypatch.setattr(due_state_queue, "_sync", lambda: False)
        monkeypatch.setattr(self.projection, "_build_served", self._build)

    def _build(self, _build):
        self.by.append(threading.current_thread())
        self.begun.put(True)
        fault = self.end.get(timeout=60)
        if fault is not None:
            raise fault
        return None, {}

    def threads(self):
        return [thread for thread in threading.enumerate() if thread.name == REBUILD and thread not in self.before]

    def finish(self):
        """Let the running build end, and publish it as the drainer does."""
        self.end.put(None)
        _until(lambda: self.projection.handed is not None, seconds=60)
        self.projection._round()

    def close(self):
        self.projection.stopping = True
        for _ in self.threads():
            self.end.put(None)
        with self.projection.lock:
            self.projection.lock.notify_all()
        for thread in self.threads():
            thread.join(60)


@pytest.fixture
def builds(monkeypatch, tmp_path):
    made = _Builds(monkeypatch, tmp_path)
    yield made
    made.close()


@pytest.mark.parametrize("read", ["the lost update", "nothing of it"])
def test_a_build_handed_over_before_a_rebuild_began_starts_no_second_one(builds, read):
    """Defect: the publish of an older build cleared the mark of the rebuild that ran, and then started another one
    beside it for the update that the first one was there to read."""
    projection = builds.projection
    older = projection.lost_count
    projection._mark_lost()
    builds.begun.get(timeout=60)
    projection._publish_build({}, None, older if read == "nothing of it" else projection.lost_count, 0)
    assert len(builds.threads()) == 1 and projection.rebuilding
    projection._mark_lost()
    assert len(builds.threads()) == 1, "a later loss waits for the rebuild that runs"
    builds.finish()
    builds.begun.get(timeout=60)
    builds.finish()
    _until(lambda: not builds.threads(), seconds=60)

    assert len(builds.by) == 2 and not projection.lost and not projection.rebuilding


def test_a_rebuild_that_answers_the_loss_ends_after_one_build(builds):
    """An older build that publishes meanwhile asks for no further pass over the vault."""
    projection = builds.projection
    projection._mark_lost()
    builds.begun.get(timeout=60)
    projection._publish_build({}, None, 0, 0)
    builds.finish()
    _until(lambda: not builds.threads(), seconds=60)

    assert len(builds.by) == 1 and not projection.lost and not projection.rebuilding


@pytest.mark.parametrize("request_of", ["a lost update", "a refused repair"])
def test_a_request_after_the_running_build_took_its_points_gets_a_build_of_the_same_thread(
        builds, monkeypatch, request_of):
    """Defect: a loss that the running build could not hold got a second thread, and a refused repair got none."""
    projection = builds.projection
    projection._mark_lost()
    builds.begun.get(timeout=60)
    if request_of == "a lost update":
        projection._mark_lost()
    else:
        build = projection._build_served

        def refused(_build):
            raise due_state_queue._Refused

        monkeypatch.setattr(projection, "_build_served", refused)
        with pytest.raises(due_state_queue._Refused):
            projection.rebuild_now(dict)
        monkeypatch.setattr(projection, "_build_served", build)
    builds.finish()
    builds.begun.get(timeout=60)
    assert projection.lost is (request_of == "a lost update")
    builds.finish()
    _until(lambda: not builds.threads(), seconds=60)

    assert len(builds.by) == 2 and len(set(builds.by)) == 1
    assert not projection.lost and not projection.rebuilding


@pytest.mark.parametrize("ends", ["it cannot start", "a fault that no retry follows"])
def test_the_next_request_starts_a_rebuild_after_a_thread_that_did_not_run_to_its_end(builds, monkeypatch, ends):
    """Defect: a rebuild whose thread did not start, or died, stayed marked as running, so none started again."""
    projection = builds.projection
    if ends == "it cannot start":
        def full(_thread):
            raise RuntimeError("can't start new thread")

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", full)
            projection._mark_lost()
    else:
        monkeypatch.setattr(threading, "excepthook", lambda _args: None)
        projection._mark_lost()
        builds.begun.get(timeout=60)
        builds.end.put(SystemExit())
        _until(lambda: not builds.threads(), seconds=60)
    assert projection.lost and not projection.rebuilding
    assert not projection.keep, "no build runs that needs the later items"
    assert str(projection.root) not in due_state._WARMING
    projection._mark_lost()
    builds.begun.get(timeout=60)
    builds.finish()
    _until(lambda: not builds.threads(), seconds=60)

    assert not projection.lost and not projection.rebuilding


@pytest.mark.parametrize("cause", ["the store refuses", "a fault"])
def test_a_rebuild_that_fails_again_waits_longer_and_reports_a_fault(served, monkeypatch, caplog, cause):
    """Defect: a lasting fault at the start of a rebuild read as a store that was busy for a moment, so the rebuild
    began again every second and no warning said why. Each new start can cost a whole pass."""
    stored_collections, rebuild = due_state_queue._stored_collections, due_state_queue._Projection._rebuild
    starts, failures = [], [True, True]

    def fails(kind):
        return (kind == cause and threading.current_thread().name == REBUILD and bool(failures)) and failures.pop()

    def damaged(root):
        if fails("a fault"):
            raise RuntimeError("the store's rows are damaged")
        return stored_collections(root)

    def timed(self, *args, **kwargs):
        starts.append(time.monotonic())
        return rebuild(self, *args, **kwargs)

    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        claimed_work(served)
        _refuse_reads(monkeypatch, lambda: fails("the store refuses"))
        monkeypatch.setattr(due_state_queue, "_stored_collections", damaged)
        monkeypatch.setattr(due_state_queue._Projection, "_rebuild", timed)
        with caplog.at_level(logging.INFO, logger=due_state_queue.log.name):
            _rebuild_in_the_background(monkeypatch, served)
            _rebuilt(served)

    # Each try and the end are in the log: a rebuild that starts again and again looked like one that is slow.
    said = [record.getMessage() for record in caplog.records]
    assert [f"(try {number})" in line for number, line in enumerate(
        (line for line in said if line.startswith("due-state rebuild starts")), start=1
    )] == [True] * 3
    assert sum(line.startswith("due-state rebuild ended") for line in said) == 1
    warned = [record for record in caplog.records if record.getMessage().startswith("due-state rebuild failed")]
    assert len(starts) == 3 and starts[2] - starts[1] >= 2.0
    assert len(warned) == (2 if cause == "a fault" else 0)


@pytest.fixture
def due_page(served, monkeypatch):
    """The path of the stored projection after a process that built it, with one item that is due, has ended."""
    from test_due_state_stale_reuse import _prediction

    monkeypatch.delenv("EVERMATTER_SYNC_DUE_STATE_WARM", raising=False)
    monkeypatch.setattr(due_state, "_schedule_ownership_rotation", lambda *_args, **_kwargs: None)
    due_state.reset_serve_cache()
    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        _until(lambda: due_state_queue.serves(served), seconds=60)
        due = _prediction(served, "one", check_by="2026-08-01")
        body = (served / due).read_bytes()
        (served / due).unlink()
        commit(served, puts=(write.PagePut(due, body),))
        due_state_queue._held(served).request_rebuild()
        _until(lambda: ((due_state.load(served) or {}).get("categories") or {}).get("prediction_window"), seconds=120)
        _rebuilt(served)
    # The next process has the files and none of the lists.
    _until(lambda: not due_state._SERVE_REFRESHING, seconds=60)
    due_state.reset_serve_cache()
    yield due_state.state_path(served)
    due_state.reset_serve_cache()


def _of_an_older_version(path):
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "version": 1}), encoding="utf-8")


def _list_built(root):
    """Wait until the background has built a list."""
    _until(lambda: due_state._SERVE_RESTS and not due_state._SERVE_REFRESHING, seconds=120)


@pytest.mark.parametrize("projection", ["usable", "missing", "unreadable", "of an older version"])
def test_a_service_that_starts_builds_the_due_list_before_any_conversation(served, due_page, projection):
    """Defect: a start whose projection was missing, unreadable or of an older version asked for no rebuild, so the
    first conversation, however late, found no list."""
    from test_start_reply_due_list import _reply

    if projection == "missing":
        due_page.unlink()
    elif projection == "unreadable":
        due_page.write_text("{", encoding="utf-8")
    elif projection == "of an older version":
        _of_an_older_version(due_page)
    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        _list_built(served)
        first = _reply(served)
    assert first["categories"]["prediction_window"] == 1


def test_a_start_reply_says_that_the_list_is_built_or_that_the_rebuild_failed(served, due_page, monkeypatch):
    """Defect: after an upgrade the projection is unknown at first, and a list from an earlier process, built from
    an unknown projection too, was called current."""
    from test_start_reply_due_list import _reply

    _of_an_older_version(due_page)
    asked, breaks, go_on = (threading.Event() for _ in range(3))
    rebuild = due_state_queue._Projection._rebuild

    def damaged(self, *args, **kwargs):
        """The first try fails once `breaks` is set. It holds no read of the store until then."""
        if threading.current_thread().name == REBUILD and not asked.is_set():
            asked.set()
            breaks.wait(120)
            raise RuntimeError("the store's rows are damaged")
        return rebuild(self, *args, **kwargs)

    monkeypatch.setattr(due_state_queue._Projection, "_rebuild", damaged)
    _hold_the_rebuild(monkeypatch, lambda: go_on.wait(120))
    with store_thread(served, shutdown_seconds=SHUTDOWN_SECONDS):
        try:
            assert asked.wait(60), "the first try did not start"
            for _ in range(2):
                with pytest.raises(due_state.ListBeingBuilt):
                    _reply(served)
            breaks.set()
            _until(lambda: due_state._PROJECTION_FAILED, seconds=60)
            with pytest.raises(RuntimeError, match="projection failed"):
                _reply(served)
        finally:
            breaks.set()
            go_on.set()
        _rebuilt(served)
        _list_built(served)
        after = _reply(served)
    assert after["categories"]["prediction_window"] == 1 and "as_of" not in after
    assert not due_state._PROJECTION_FAILED


def test_a_whole_pass_tells_a_busy_store_from_a_collection_with_an_error(monkeypatch):
    """Defect: a pass took a store that was busy for a collection that it could not read, or a collection's own error
    for a busy store, and then started again for ever."""
    monkeypatch.setattr(runtime, "PASS_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(runtime, "PASS_RETRY_SECONDS", 0.0)
    asked = []

    def damaged():
        raise connection.CollectionStoreError("COLLECTION_STORE_CORRUPT", "the collection's rows are damaged")

    def busy(work):
        asked.append(work)
        raise connection.busy("the store is taken over")

    whole = runtime.WholePass()
    with pytest.raises(connection.CollectionStoreError, match="damaged"):
        whole.read(lambda work: work(), damaged)
    assert not whole.refused
    for _read in range(2):
        with pytest.raises(OpError):
            whole.read(busy, lambda: None)
    assert whole.refused and len(asked) == 1, "a refused pass asks the store no more"


def test_a_bulk_pass_reads_every_stored_page_and_holds_no_snapshot_meanwhile(stored, monkeypatch):  # noqa: F811
    """Defect: a background pass kept one snapshot of the store open while it parsed every page and waited for
    requests. Or a pass that read in batches left out a page, such as one larger than a batch."""
    def pages():
        return [(source.path, source.stored.body, read.snapshot_open())
                for source in find_corpus.corpus_sources(stored, "kb", lambda *_args, **_kwargs: ())]

    whole = pages()
    sizes = sorted(len(data) for _path, data, _open in whole)
    monkeypatch.setattr(find_corpus, "BULK_BATCH_BYTES", sizes[len(sizes) // 2])
    monkeypatch.setattr(read, "KEYS_PER_QUERY", 3)
    with foreground_priority.bulk():
        batched = pages()

    assert len(whole) > 3
    assert [entry[:2] for entry in batched] == [entry[:2] for entry in whole]
    assert not any(is_open for *_page, is_open in batched)


@pytest.mark.parametrize("moment", ["before its batch", "after its batch"])
def test_a_bulk_pass_reads_a_page_that_moves_meanwhile_once(stored, monkeypatch, moment):  # noqa: F811
    """Defect: a page that moved after a background pass listed it and before the pass read it was left out, so its due
    items were gone until the next whole pass. Or a page that moved later was read twice, as two pages."""
    moving, moved, given = f"{NOTES}/Moving.md", f"{NOTES}/Moved.md", []
    monkeypatch.setattr(read, "KEYS_PER_QUERY", 1)
    with store_thread(stored, shutdown_seconds=SHUTDOWN_SECONDS):
        commit(stored, puts=(write.PagePut(moving, b"# Moving\n\nA page that moves.\n"),))
        with foreground_priority.bulk():
            for source in find_corpus.corpus_sources(stored, "kb", lambda *_args, **_kwargs: ()):
                given.append(source.path.relative_to(stored).as_posix())
                if given[-1] == (moving if moment == "after its batch" else given[0]):
                    commit(stored, moves=(write.PageMove(moving, moved),))

    assert given[0] != moving and len(given) == len(set(given))
    assert [path for path in given if path in {moving, moved}] == [moving if moment == "after its batch" else moved]
