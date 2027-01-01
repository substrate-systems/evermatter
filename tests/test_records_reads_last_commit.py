"""A store read answers from the store's last commit while the store thread is held.

OpenSpec serve-records-reads-from-the-last-commit. Each case serves a disposable store-mode
vault, holds the store thread the way a long maintenance job does, and calls the dispatcher
the way MCP, REST and the CLI do. Invented names only.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import json
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, nullcontext
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_collection_store_importer import ndjson, write_source
from test_collection_store_migration import env as env  # noqa: F401  (the pytest fixture)
from test_collection_store_s1_gate import _until
from test_collection_store_service import (
    CID,
    MAPPING,
    OWNER,
    SOURCE,
    append_once_served,
    call,
    imported,
    runtime,
)
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)

from evermatter import call_spans, commands, due_state_queue, writer_lease
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope

QUERY = dict(action="query", collection=CID, columns=["title"], limit=10)


@pytest.fixture(autouse=True)
def two_store_read_slots_and_a_reserve(monkeypatch):
    """These tests fill the reader gate by hand, two clients' reads at a time: size each gate for two store reads
    and a reserve of one, as the policy does at four sync workers, and leave every other share of the workers."""
    from evermatter import runtime_resources

    resolve = runtime_resources.resolve_policy
    monkeypatch.setattr(runtime_resources, "resolve_policy",
                        lambda: dataclasses.replace(resolve(), store_read_slots=2, store_read_reserve=1))


@contextmanager
def store_thread_held(server, *, under_boundary=False):
    """Occupy the store thread, as a long maintenance unit does, until the block ends."""
    entered, release = threading.Event(), threading.Event()

    def occupy():
        boundary = server.manager.consistency_guard(server.root, operation="hold a mutation") if under_boundary else nullcontext()
        with boundary:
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


def a_save_is_queued(server):
    """Whether a client's save waits for the store thread. The replica's own step may wait there too, before the save
    or after it, so the length of the queue does not tell."""
    return any(request.client_write for request in list(server._requests))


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


def a_release_policy_past_its_bounded_check(root):
    """More governance entries than the bounded release-policy check counts: a read decides under the whole policy and
    rechecks it in two phases at its release (task 4.6)."""
    from evermatter.governance import policy

    plans = policy.governance_root(root) / "structured-files"
    plans.mkdir(parents=True, exist_ok=True)
    for number in range(300):
        (plans / f"plan-{number}.json").write_text("{}", encoding="utf-8")


def rows_kept_in_typed_v1(monkeypatch):
    """Keep the store collection's rows in the older typed-v1 encoding when they migrate: the snapshot route leaves such
    a collection to the queue until S3. Call it before the `service` fixture builds the vault."""
    from evermatter.collection_store import typed_storage

    migrate = typed_storage.migrate_batch

    def older_encoding(writer, collection_id, fields, **options):
        options["encoding"] = typed_storage.TYPED_V1
        return migrate(writer, collection_id, fields, **options)

    monkeypatch.setattr(typed_storage, "migrate_batch", older_encoding)


@pytest.fixture
def typed_v1(monkeypatch):
    """The service's store collection in the typed-v1 encoding; a test requests it before `service`."""
    rows_kept_in_typed_v1(monkeypatch)


def test_a_read_that_leaves_the_snapshot_route_records_its_exit_reason(typed_v1, service):
    """The route and the reason of every store read are in its spans, so a drill counts queued reads by reason."""
    root, server = service.root, runtime._server(service.root)
    with store_thread_held(server) as (_holder, release):
        threading.Timer(0.3, release.set).start()
        reply, spans = with_spans(lambda: call(root, "record_memory", **QUERY))

    assert [row["title"] for row in reply["rows"]] == ["Canonical"]
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    assert names["store.read_beside"]["fields"]["served"] == 0, "the read answered on the queue route"
    assert names["store.call"]["fields"]["read"] == 1
    assert "store.read_exit.collection_not_served" in names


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


def lapse_the_grant(manager, monkeypatch, answer=None):
    """The coordinator granted a renewal whose reply was lost. From here on the service's own threads do not renew, so
    no schedule ends this state by chance. ``answer`` replaces the coordinator's. Returns the renewals of this test."""
    background, renew, renewals = set(threading.enumerate()) - {threading.current_thread()}, manager.client.renew, []
    renew_store = manager._renew_collection_store

    def renewing(*args, **kwargs):
        renewals.append(threading.current_thread())
        return (answer or renew)(*args, **kwargs)

    monkeypatch.setattr(manager.client, "renew", renewing)
    monkeypatch.setattr(manager, "_renew_collection_store", lambda *args, **kwargs: (
        None if threading.current_thread() in background else renew_store(*args, **kwargs)))
    with manager._lock:
        manager._note_renewal_failed(TimeoutError("timed out"))
    return renewals


def lost_reply(*_args, **_kwargs):
    raise writer_lease._coordinator_unavailable_error(TimeoutError("timed out"))


@pytest.mark.parametrize("read", [
    QUERY,
    dict(action="inspect", collection=CID),
    dict(action="find_title", collection=CID, title="Canonical"),
], ids=["query", "inspect", "find_title"])
def test_a_read_answers_after_a_renewal_whose_reply_was_lost(service, monkeypatch, read):
    """Defect: the service held the lease, but refused every read of a collection until its next scheduled renewal."""
    root, manager = service.root, service.manager
    with store_thread_held(runtime._server(root)), monkeypatch.context() as outage:
        token, renewals = manager._fencing_token, lapse_the_grant(manager, outage)
        call(root, "record_memory", **read)
        assert (len(renewals), manager._fencing_token) == (1, token), "the read renewed the lease that it held"
        call(root, "record_memory", **read)
        assert len(renewals) == 1, "a read under a fresh grant does not renew"


def test_reads_add_one_attempt_to_an_outage_and_stay_retryable(service, monkeypatch):
    root, manager = service.root, service.manager
    with store_thread_held(runtime._server(root)), monkeypatch.context() as outage:
        renewals = lapse_the_grant(manager, outage, answer=lost_reply)

        def refused(_n):
            with pytest.raises(OpError) as error:
                call(root, "record_memory", **QUERY)
            return error.value.code, error.value.details["status"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert set(pool.map(refused, range(4))) == {("QUERY_RELEASE_CHANGED", "retryable")}
    assert len(renewals) == 1


def test_a_reads_spent_attempt_is_given_back_by_the_next_renewal_and_by_a_grant(service, monkeypatch):
    root, manager = service.root, service.manager
    with store_thread_held(runtime._server(root)), monkeypatch.context() as outage:
        token, renew = manager._fencing_token, manager.client.renew
        answers = [lost_reply, lost_reply, renew, renew]
        renewals = lapse_the_grant(manager, outage, answer=lambda *args, **kwargs: answers.pop(0)(*args, **kwargs))
        for _ in range(2):
            with pytest.raises(OpError):
                call(root, "record_memory", **QUERY)
        assert len(renewals) == 1, "the second read makes no attempt"

        with pytest.raises(OpError):
            manager._renew_collection_store(token)  # as the schedule does; its reply is lost too
        assert call(root, "record_memory", **QUERY)["rows"], "a renewal of the service gives the attempt back"
        assert len(renewals) == 3

        with manager._lock:
            manager._note_renewal_failed(TimeoutError("timed out"))
        assert call(root, "record_memory", **QUERY)["rows"], "so does a grant"
        assert len(renewals) == 4 and manager._fencing_token == token


def test_a_read_whose_renewal_is_rejected_leaves_the_lease(service, monkeypatch):
    """Another holder took the lease: the read's renewal must end this one, never answer under it."""
    root, manager = service.root, service.manager
    with store_thread_held(runtime._server(root)), monkeypatch.context() as moved:
        moved.setattr(manager, "_mutation_timeout_seconds", 1)
        token = manager._fencing_token
        lapse_the_grant(manager, moved, answer=lambda *_args, **_kwargs: SimpleNamespace(
            granted=False, holder="another-replica", fencing_token=token + 1, expires_at=None,
            collection_store_head=None))
        with pytest.raises(OpError) as fenced:
            manager.renew_lapsed_grant(token, lambda lock: lock)
        assert fenced.value.code == "WRITER_FENCED"
        assert manager._fencing_token is None
        with manager._lock:
            manager._fencing_token = token  # the coordinator never moved it, so the service can close


def test_a_second_try_under_a_fresh_grant_waits_for_no_renewal(service, monkeypatch):
    """A changed source also gives a read its second try. A create or an import can hold ``_report_lock`` for long."""
    root, manager = service.root, service.manager
    fresh, reads = manager._grant_fresh, []

    with store_thread_held(runtime._server(root)), monkeypatch.context() as changing:
        manager._renew_collection_store(manager._fencing_token)
        changing.setattr(manager, "renew_lapsed_grant", lambda *args, real=manager.renew_lapsed_grant: (
            reads.append(fresh()), changing.setattr(manager, "_grant_fresh", fresh), real(*args)))
        changing.setattr(manager, "_grant_fresh", lambda: False)
        with ThreadPoolExecutor(max_workers=1) as pool, manager._report_lock:
            assert pool.submit(call, root, "record_memory", **QUERY).result(timeout=20)["rows"]
    assert reads == [True]


def test_a_read_leaves_at_its_deadline_while_a_renewal_runs(service, monkeypatch):
    root, manager = service.root, service.manager
    with store_thread_held(runtime._server(root)), monkeypatch.context() as bounds:
        lapse_the_grant(manager, bounds)
        bounds.setattr(manager, "_mutation_timeout_seconds", 0.25)
        with ThreadPoolExecutor(max_workers=1) as pool, manager._report_lock:
            answer = pool.submit(call, root, "record_memory", **QUERY)
            with pytest.raises(OpError) as refused:
                answer.result(timeout=10)
    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert runtime._LEASE_LOCK_BUSY in refused.value.message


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


def test_snapshot_admission_leaves_at_its_deadline_while_the_manager_lock_is_held(
    service, monkeypatch,
):
    """Defect: a read with no inherited allowance waited for the lease's lock without a bound, so a
    coordinator call that held the lock held the read past its acceptance deadline."""
    root, manager = service.root, service.manager
    with monkeypatch.context() as bounds, ThreadPoolExecutor(max_workers=1) as pool:
        bounds.setattr(manager, "_mutation_timeout_seconds", 0.25)
        with manager._lock:
            answer = pool.submit(call, root, "record_memory", **QUERY)
            with pytest.raises(OpError) as refused:
                answer.result(timeout=2)

    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert refused.value.details == {"status": "retryable", "committed": False}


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


def test_a_restricted_read_answers_while_a_job_holds_the_store_thread_and_an_export_flush_waits(service, monkeypatch):
    """The restricted half of the acceptance test. A guest whose release rule withholds a row, and the owner whose
    Access exclusion withholds a page that a row links to, each get the rows, counts and withheld marks of an idle
    store, and each read's disclosure receipt commits before it returns. The owner may be shown the withheld link's
    saved text, which the reply marks as naming no page (`links_without_page`)."""
    from test_collection_field_admission import GUEST
    from test_records_read_routes_agree import (
        LINKED,
        a_collection_with_a_link,
        a_rule_that_withholds_one_row,
        disclosure_outcomes,
        normalised,
    )

    from evermatter import access, context_refs

    root, server = service.root, runtime._server(service.root)
    a_rule_that_withholds_one_row(root)
    visible, hidden = "Knowledge Base/Related/Visible.md", "Knowledge Base/Unrelated/Hidden.md"
    for page in (visible, hidden):
        (root / page).parent.mkdir(parents=True, exist_ok=True)
        (root / page).write_text(f"# {Path(page).stem}\n", encoding="utf-8")
    shown, withheld = context_refs.vault_ref(visible), context_refs.vault_ref(hidden)
    a_collection_with_a_link(root, reference=withheld)
    call(root, "record_memory", action="append", collection=LINKED, why="a row with a shown link",
         item={"title": "Shown lead", "related": [shown]})
    links = dict(action="query", collection=LINKED, columns=["title", "related"], limit=10)
    before = call(root, "record_memory", **links)
    assert {row["title"]: row["related"] for row in before["rows"]} == {"Lead": [withheld], "Shown lead": [shown]}
    assert "links_without_page" not in before, "before the exclusion both links name a page"
    # An Access entry names a folder and all below it; it is a prefix, not a glob.
    access.access_config_path(root).write_text("excluded: ['Unrelated']\n", encoding="utf-8")
    reads = {"guest": lambda: read_as(root, GUEST, QUERY), "owner": lambda: call(root, "record_memory", **links)}

    def disclosed(read):
        start, _ = disclosure_outcomes(root, 0)
        reply = read()
        return reply, disclosure_outcomes(root, start)[1]

    idle = {name: disclosed(read) for name, read in reads.items()}
    guest, owner = idle["guest"][0], idle["owner"][0]
    assert [row["title"] for row in guest["rows"]] == ["Canonical"] and guest["total_matched"] == 1
    assert {row["title"]: row["related"] for row in owner["rows"]} == {"Lead": [withheld], "Shown lead": [shown]}
    assert owner["links_without_page"]["values"] == [withheld], "the excluded page's link is marked as naming none"
    assert owner["total_matched"] == 2
    flushed, held = [], {}
    flush = threading.Thread(target=lambda: flushed.append(runtime.flush_for_export(root, timeout=20)))
    try:
        with monkeypatch.context() as short, store_thread_held(server) as (holder, _release):
            short.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
            flush.start()
            _until(lambda: service.manager._store_handoff)
            for name, read in reads.items():
                started = time.monotonic()
                held[name], spans = with_spans(partial(disclosed, read))
                assert time.monotonic() - started < 3, f"the {name}'s read waited for the store thread or the flush"
                names = {span["name"].split("@", 1)[0]: span for span in spans}
                assert names["store.read_beside"]["fields"]["served"] == 1 and "store.call" not in names, name
            assert not holder.done() and flush.is_alive(), "the hold and the flush still run when the reads return"
    finally:
        if flush.ident is not None:  # a failed read must not leave the flush pending when the service stops
            flush.join(20)
    assert flushed and flushed[0], "the export flush finishes after the hold ends"
    for name in reads:
        assert normalised(held[name][0]) == normalised(idle[name][0]), name
        assert held[name][1] == idle[name][1], f"the {name}'s disclosure receipt committed before its read returned"
    assert idle["guest"][1] == [[]]


def test_a_read_whose_access_rule_withholds_a_row_answers_while_a_job_holds_the_store_thread(env, capsys, monkeypatch):
    """The restricted half of the acceptance test, for the rows that an Access rule withholds one by one: a
    collection migrated from Markdown items keeps a file for each row, which an exclusion can name. The owner under
    an exclusion of one row's file gets the other rows and the count of an idle store while a job holds the store
    thread, and its disclosure receipt commits before the read returns."""
    from test_collection_store_file_writers import ORIGINAL_ITEM, migrated
    from test_collection_store_migration import WORK, legacy_vault
    from test_records_read_routes_agree import disclosure_outcomes, normalised

    from evermatter import access

    root = legacy_vault(env)
    service = migrated(root, capsys)
    try:
        server = runtime._server(root)
        call(root, "record_memory", action="append", collection=WORK, why="a row that the rule leaves shown",
             item={"title": "Shown", "count": 1})
        query = dict(action="query", collection=WORK, columns=["title"], limit=10)
        assert sorted(row["title"] for row in call(root, "record_memory", **query)["rows"]) == ["One", "Shown"]
        access.access_config_path(root).write_text(f"excluded: ['{ORIGINAL_ITEM}']\n", encoding="utf-8")

        def disclosed():
            start, _ = disclosure_outcomes(root, 0)
            reply = call(root, "record_memory", **query)
            return reply, disclosure_outcomes(root, start)[1]

        idle = disclosed()
        assert [row["title"] for row in idle[0]["rows"]] == ["Shown"] and idle[0]["total_matched"] == 1
        with monkeypatch.context() as short, store_thread_held(server) as (holder, _release):
            short.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
            started = time.monotonic()
            held, spans = with_spans(disclosed)
            assert time.monotonic() - started < 3, "the read waited for the store thread"
            names = {span["name"].split("@", 1)[0]: span for span in spans}
            assert names["store.read_beside"]["fields"]["served"] == 1 and "store.call" not in names
            assert not holder.done(), "the hold still runs when the read returns"
        assert normalised(held[0]) == normalised(idle[0])
        assert held[1] == idle[1], "the read's disclosure receipt committed before it returned"
    finally:
        service.stop()


def test_a_held_row_whose_metadata_cannot_be_read_refuses_the_read_instead_of_failing(service):
    """A damaged held row has no stored metadata. The release's census of held rows refuses the
    read, as the catalog refuses an unreadable collection, instead of failing with an internal
    error."""
    root = service.root
    with closing(sqlite3.connect(runtime.connection.store_path(root))) as database, database:
        database.execute(
            "INSERT INTO held_candidates (held_id, collection_id, kind, candidate_json) "
            "VALUES ('held-without-metadata', ?, 'write-refusal', '{}')", (CID,),
        )
    with pytest.raises(OpError) as refused:
        call(root, "record_memory", **QUERY)

    assert refused.value.code == "COLLECTION_NOT_FOUND", refused.value


def test_store_reads_answer_when_the_governance_folder_outgrows_the_release_policy_check(service):
    """Defect: once `_Governance` held more entries than the bounded release-policy check
    counts, such as one receipt per structured-files plan, every store read refused as retryable
    `QUERY_TIMEOUT`, and no retry could clear it. A read whose release the check cannot prove
    decides under the whole policy (task 4.6)."""
    from evermatter.governance import policy

    root = service.root
    idle = call(root, "record_memory", **QUERY)
    plans = policy.governance_root(root) / "structured-files"
    plans.mkdir(parents=True, exist_ok=True)
    for number in range(300):
        (plans / f"plan-{number}.json").write_text("{}", encoding="utf-8")

    assert call(root, "record_memory", action="describe")
    assert call(root, "record_memory", action="inspect", collection=CID)
    assert call(root, "record_memory", **QUERY)["rows"] == idle["rows"]


def test_a_shared_snapshot_reader_keeps_each_callers_release(service, monkeypatch):
    from test_collection_field_admission import GUEST
    from test_records_read_routes_agree import a_rule_that_withholds_one_row, normalised

    from evermatter.collection_store import connection, preview
    from evermatter.vault_store import governed_views

    root = service.root
    a_rule_that_withholds_one_row(root)
    preview_store = preview.preview_store
    readers = []
    leave_bound = False

    @contextmanager
    def observe(root, handle, **kwargs):
        body = (isinstance(handle, connection.SnapshotHandle)
                and handle.own_reader and handle.query_snapshot is None)
        if body:
            readers.append(handle.connection)
            assert governed_views.bound(handle.connection) is None
        with preview_store(root, handle, **kwargs) as writer:
            yield writer
        if body and leave_bound:
            governed_views.bind(handle.connection, object())

    monkeypatch.setattr(preview, "preview_store", observe)
    shapes = ({"action": "inspect"}, {"action": "inspect", "collection": CID}, QUERY)

    def replies():
        for shape in shapes:
            for who in (OWNER, GUEST):
                before = len(readers)
                yield normalised(read_as(root, who, shape))
                assert len(readers) > before

    with monkeypatch.context() as fresh:
        fresh.setattr(connection._ReadReaders, "IDLE_PER_CLASS", 0)
        expected = list(replies())
        assert len(set(readers)) == len(readers)
    assert sorted(row["title"] for row in expected[-2]["rows"]) == ["Canonical", "Private row"]
    assert [row["title"] for row in expected[-1]["rows"]] == ["Canonical"]
    readers.clear()
    assert list(replies()) == expected
    assert len(set(readers)) == 1

    # A borrower that forgets to release its view must lose the reader.
    leave_bound = True
    read_as(root, OWNER, shapes[0])
    assert readers[-1] is readers[0]
    with pytest.raises(sqlite3.ProgrammingError):
        readers[-1].execute("SELECT 1")


def test_warm_query_reuses_proof_readers_but_opens_its_own_snapshot(service, monkeypatch):
    from evermatter.collection_store import connection, ownership

    root = service.root
    expected = call(root, "record_memory", **QUERY)["rows"]
    opened, proofs = [], []
    open_reader = connection._open_read_only
    declarations = ownership._indexed_declarations
    caller = threading.current_thread()

    def count_opens(*args, **kwargs):
        if threading.current_thread() is caller:
            opened.append(kwargs.get("checkpoint"))
        return open_reader(*args, **kwargs)

    def count_proofs(*args, **kwargs):
        if threading.current_thread() is caller:
            proofs.append(args[1])
        return declarations(*args, **kwargs)

    monkeypatch.setattr(connection, "_open_read_only", count_opens)
    monkeypatch.setattr(ownership, "_indexed_declarations", count_proofs)
    assert call(root, "record_memory", **QUERY)["rows"] == expected
    assert len(proofs) == 2  # Routing and release both recheck the catalogue.
    assert opened == [None]  # Only the query's private connection.


def test_a_records_read_beside_the_store_thread_records_its_setup_spans(service):
    """The call ledger shows where a Records read spends its setup before the command body: routing, the policy
    proof, the writer admission, the snapshot open and bind, and the ownership scope."""
    import uuid

    root, token = service.root, uuid.uuid4().hex
    reset = call_spans.MCP_CALL_TOKEN.set(token)
    try:
        assert call(root, "record_memory", **QUERY)["rows"]
    finally:
        call_spans.MCP_CALL_TOKEN.reset(reset)
        recorded = {span["name"] for span in call_spans.pop_call_spans(token)}

    assert {"store.route_proof", "store.load_libraries", "store.snapshot_prepare", "store.policy_proof",
            "store.snapshot_admit", "store.snapshot_capability", "store.writer_handle", "store.snapshot_open",
            "store.snapshot_eligible",
            "store.snapshot_bind", "store.ownership_scope"} <= recorded


def test_a_query_after_a_save_that_outlasts_its_acknowledgement_includes_that_save(
    service, monkeypatch
):
    """Defect: a query answered from the last commit without the caller's own save that still
    ran on the store thread, and named no unsettled save, so an agent that checked found no row
    and saved again. A read of that caller waits for such a save beside the store thread (design
    D9)."""
    from evermatter import request_budget
    from evermatter.collection_store.writer import CollectionWriter

    root, release = service.root, threading.Event()
    append = CollectionWriter.append_record

    def slow(writer, *args, **kwargs):
        assert release.wait(10), "the test did not let the save finish"
        return append(writer, *args, **kwargs)

    monkeypatch.setattr(CollectionWriter, "append_record", slow)
    token = request_budget.set_current(request_budget.RequestBudget(
        seconds=request_budget.DELIVERY_RESERVE_SECONDS + 1.0))
    try:
        with pytest.raises(OpError) as pending:
            call(root, "record_memory", action="append", collection=CID,
                 item={"title": "Still saving"}, why="a save that outlasts its acknowledgement")
    finally:
        request_budget.reset_current(token)
    assert pending.value.code == "MUTATION_ACKNOWLEDGEMENT_PENDING", pending.value
    finishing = threading.Timer(0.3, release.set)
    finishing.start()
    try:
        reply = call(root, "record_memory", **{**QUERY, "limit": 100})
    finally:
        release.set()
        finishing.join()

    assert "Still saving" in [row["title"] for row in reply["rows"]]


def test_a_planning_query_waits_for_its_own_clients_add_that_waits_behind_other_work(
    service, monkeypatch
):
    """Defect: a Planning query answered at once without its client's add, which waited for the
    store thread behind another request. The query waits for the add beside the store thread
    (design D9)."""
    from test_records_read_routes_agree import PLAN, a_plan_with_an_item

    root, server = service.root, runtime._server(service.root)
    a_plan_with_an_item(root)
    item = {"title": "Write the notes", "kind": "outcome", "status": "active",
            "commitment": "committed", "horizon": "week"}
    # Choreography only: the hold ends once the query starts its wait, so the add is still queued.
    waiting, await_own_writes = threading.Event(), server._await_own_writes

    def noted(*args, **kwargs):
        waiting.set()
        return await_own_writes(*args, **kwargs)

    monkeypatch.setattr(server, "_await_own_writes", noted)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with store_thread_held(server) as (_holder, release):
            adding = pool.submit(call, root, "plan_memory", action="add", collection=PLAN,
                                 why="plan more", item=item)
            _until(lambda: a_save_is_queued(server))
            waiting.clear()
            querying = pool.submit(call, root, "plan_memory", action="query", collection=PLAN)
            _until(waiting.is_set)
            release.set()
        adding.result(timeout=10)
        reply = querying.result(timeout=10)

    assert "Write the notes" in [row["title"] for row in reply["rows"]]


def _call_as(who, root, tool, **arguments):
    """``call`` as the principal ``who`` instead of the owner over stdio."""
    command = next(command for command in commands.product_commands_for("mcp")
                   if command.name == tool)
    with request_scope(who):
        return writer_lease.invoke_command(command, root, **arguments)


#: The owner's account at the sign-in provider, which every login below signs in as.
OWNER_ACCOUNT = 42


class _LocalClient:
    """Tokens of the local client "desktop", issued as `evermatter auth issue-local` issues them, with
    no refresh token and so no login family, and verified by the local ingress gate's verifier."""

    def __init__(self, tmp_path, monkeypatch):
        from evermatter import auth_sessions, local_ingress, server_auth

        self.authority = auth_sessions.SessionAuthority.local(
            directory=tmp_path / "local-sessions", signing_root="disposable-local-key",
            issuer=local_ingress.LOCAL_ISSUER, audience=local_ingress.LOCAL_AUDIENCE,
            allowed_github_user_id=OWNER_ACCOUNT)
        monkeypatch.setattr(server_auth, "build_local_session_authority", lambda: self.authority)

    def sign_in(self):
        """A new token of the client, as the gate binds it to a request."""
        from evermatter import auth_sessions, local_ingress

        async def issued():
            bearer, _ = await self.authority.issue(
                client_id="desktop", scopes=local_ingress.LOCAL_SCOPES,
                identity=auth_sessions.SessionIdentity(OWNER_ACCOUNT, "fixture-owner"))
            return await local_ingress.LocalCredentialVerifier(self.authority).verify(bearer)

        return asyncio.run(issued())

    @contextmanager
    def over(self, grant):
        """Bind ``grant`` in this thread only, as the gate does; yield the request's principal."""
        from evermatter import local_ingress

        bound = local_ingress._GRANT.set(grant)
        try:
            yield local_owner_principal(surface="mcp")
        finally:
            local_ingress._GRANT.reset(bound)


class _OAuthApp:
    """Logins of the owner through the OAuth app "reader", one per device. Each has a refresh token
    and so a login family. The service's own OAuth proxy verifies their access tokens."""

    SCOPES = ("offline_access", "exomem:read", "exomem:write")

    def __init__(self, tmp_path, monkeypatch):
        from test_session_oauth import _proxy

        from evermatter import auth_sessions, server_auth

        issuer = "https://memory.example"
        monkeypatch.setenv("EVERMATTER_BASE_URL", issuer)
        monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", str(OWNER_ACCOUNT))
        monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", f"github:{OWNER_ACCOUNT}")
        self.authority = auth_sessions.SessionAuthority.local(
            directory=tmp_path / "oauth-sessions", signing_root="disposable-issuer-key",
            issuer=issuer, audience=f"{issuer}/mcp", allowed_github_user_id=OWNER_ACCOUNT)
        monkeypatch.setattr(server_auth, "build_session_authority",
                            lambda **_kwargs: self.authority)
        self.proxy, self.refresh_token = _proxy(authority=self.authority), None

    def sign_in(self):
        """The access token of a new login of the app, as the proxy verifies it."""
        from evermatter import auth_sessions

        async def issued():
            access, _, self.refresh_token = await self.authority.issue_offline(
                client_id="reader", scopes=self.SCOPES,
                identity=auth_sessions.SessionIdentity(OWNER_ACCOUNT, "fixture-owner"))
            return await self.proxy.load_access_token(access)

        return asyncio.run(issued())

    def refresh(self):
        """The access token that a refresh of the last login gives: a new session in its family."""
        async def rotated():
            access, _, self.refresh_token = await self.authority.rotate_refresh(
                self.refresh_token, client_id="reader", scopes=self.SCOPES)
            return await self.proxy.load_access_token(access)

        return asyncio.run(rotated())

    @contextmanager
    def over(self, token):
        """Bind ``token`` in this thread only, as the MCP auth middleware does, and yield the
        request's principal."""
        from mcp.server.auth.middleware.auth_context import auth_context_var
        from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

        from evermatter.governance.principal import resolve_mcp_principal

        bound = auth_context_var.set(AuthenticatedUser(token))
        try:
            who = resolve_mcp_principal()
            assert who.remote_owner and who.origin_session is not None, who
            yield who
        finally:
            auth_context_var.reset(bound)


def _call_over(login, credential, root, tool, **arguments):
    """``call`` over ``login`` with ``credential``, bound in the calling thread only."""
    with login.over(credential) as who:
        return _call_as(who, root, tool, **arguments)


def _the_stdio_door(tmp_path, monkeypatch):
    """A save and a read over stdio, a door without a login."""
    return call, call


def _one_oauth_login_across_a_refresh(tmp_path, monkeypatch):
    """A save over an OAuth login's first token and a read over the token that its refresh gave."""
    app = _OAuthApp(tmp_path, monkeypatch)
    first = app.sign_in()
    return partial(_call_over, app, first), partial(_call_over, app, app.refresh())


def test_another_process_sees_which_saves_the_store_thread_owes_each_login(service, tmp_path, monkeypatch):
    """Catches a read door that answers a login without the save it just sent, waits for another login's save, or
    waits for one that ended."""
    from evermatter import client_saves, read_door, runtime_state

    runtime_directory = tmp_path / "runtime"
    runtime_directory.mkdir(mode=0o700)
    monkeypatch.setattr(runtime_state, "worker_directory", lambda: runtime_directory)
    monkeypatch.setenv(read_door.CONTROL_ENV, str(tmp_path / "control.sock"))
    app = _OAuthApp(tmp_path, monkeypatch)
    root, server, saver = service.root, runtime._server(service.root), app.sign_in()
    refreshed, other = app.refresh(), app.sign_in()

    def owed(token, collection=CID):
        with app.over(token) as who, request_scope(who):
            return runtime.owed_to_request(root, collection)

    assert owed(saver) is None, "the worker has told nothing yet"
    with ThreadPoolExecutor(max_workers=1) as pool, store_thread_held(server):
        saving = pool.submit(_call_over, app, saver, root, "record_memory", action="append", collection=CID,
                             item={"title": "Told afterwards"}, why="a save that waits")
        _until(lambda: client_saves.owed(root))
        assert [owed(token) for token in (saver, refreshed, other)] == [1, 1, 0]
        assert owed(saver, "Any title") == 1, "a title may name the collection"
        assert owed(saver, "12345678-90ab-4def-9234-567890abcdef") == 0
        told = runtime_state.vault_file(runtime_state.SAVES_FILE, root).read_text(encoding="utf-8")
        assert "Told afterwards" not in told and "reader" not in told
    assert saving.result(timeout=10)["outcome"] == "committed"
    _until(lambda: owed(saver) == 0)


def test_the_read_door_leaves_no_receipt_that_the_workers_own_filter_would_not(service):
    """Catches a door that writes a receipt at every read for a collection that the worker releases without one, and
    one that takes its decision about a source for a decision about each member that names the same page."""
    from evermatter import read_door_serve
    from evermatter.governance import egress

    root = service.root
    reply = json.loads(json.dumps(call(root, "record_memory", **QUERY)))
    paths = [source["path"] for source in reply["source_versions"]]

    def recorded(reply, paths):
        with (request_scope(OWNER), egress.disclosure_boundary(root, "record_memory") as collector,
              read_door_serve._store_view(root), egress.decided_slots(read_door_serve._decided(reply, paths))):
            assert egress.postfilter("record_memory", reply, root) == reply
        return len(collector.outcomes)

    assert paths and recorded(reply, paths) == 0
    assert recorded(reply, []) == recorded({**reply, "quoted": {"path": paths[0]}}, paths) == 1


@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed-by-the-owner"])
def test_the_read_door_decides_a_collection_that_a_recall_names_as_the_worker_does(service, monkeypatch, closed):
    """Catches a door that keeps back every recall that names a collection, because no store server runs in its process,
    and one that shows a collection that the owner closed."""
    from test_collection_store_writer import manifest_path

    from evermatter import read_door_recall, read_door_serve
    from evermatter.governance import egress

    root = service.root
    if closed:
        folder = manifest_path().removeprefix("Knowledge Base/").rpartition("/")[0]
        rules = root / "Knowledge Base/_Governance"
        for kind, text in (("scopes", f'id: 01ARZ3NDEKTSV4RRFFQ69G5FAW\nname: Closed\npaths: ["{folder}/**"]\n'),
                           ("rules", 'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAW"]\n'
                                     "audience: owner\nceiling: 0\n")):
            (rules / kind).mkdir(parents=True, exist_ok=True)
            (rules / kind / "closed.yaml").write_text(f"governance_version: 1\n{text}", encoding="utf-8")
    packet = {"map": {"items": [{"title": "Work", "path": manifest_path()}]}}
    answer = SimpleNamespace(records=[{"path": manifest_path()}])

    def decided():
        with request_scope(OWNER):
            # The filter also gives each recall a number of its own.
            shown = egress.postfilter("activate_context", packet, root)["map"]
            return read_door_recall.withheld(root, answer, {"turn": "How is work going?"}), shown

    worker = decided()
    assert worker == (([manifest_path()], {"items": []}) if closed else ([], packet["map"]))
    monkeypatch.setattr(runtime, "_server", lambda _root: None)
    with read_door_serve._owned_pages(root):
        assert decided() == worker


@pytest.mark.parametrize("over", [
    pytest.param(_the_stdio_door, id="door-without-a-login"),
    pytest.param(_one_oauth_login_across_a_refresh, id="oauth-login-after-a-token-refresh"),
])
def test_a_read_whose_connections_save_waits_past_the_reads_deadline_answers_query_busy(
        service, tmp_path, monkeypatch, over):
    """Defect: a read queued behind a save of its connection, which waited behind other work, so it
    answered COLLECTION_STORE_BUSY once the save outlasted the read's deadline. The read waits for
    the save beside the store thread and answers QUERY_BUSY, which tells the agent to read again
    (design D9). A token refresh keeps the OAuth login, so its read still waits for the save that
    its first token sent; a key on the token's origin session alone would answer without it."""
    from evermatter import request_budget

    save, read = over(tmp_path, monkeypatch)
    root, server = service.root, runtime._server(service.root)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with store_thread_held(server):
            saving = pool.submit(save, root, "record_memory", action="append", collection=CID,
                                 item={"title": "Behind other work"},
                                 why="a save behind other work")
            _until(lambda: a_save_is_queued(server))
            token = request_budget.set_current(request_budget.RequestBudget(
                seconds=request_budget.DELIVERY_RESERVE_SECONDS + 1.0))
            try:
                with pytest.raises(OpError) as refused:
                    read(root, "record_memory", **QUERY)
            finally:
                request_budget.reset_current(token)
            assert not saving.done()
        assert saving.result(timeout=10)["outcome"] == "committed"

    assert refused.value.code == "QUERY_BUSY", refused.value
    assert refused.value.details["status"] == "retryable"


@pytest.mark.parametrize("login", [
    pytest.param(_LocalClient, id="local-client-tokens-of-one-client"),
    pytest.param(_OAuthApp, id="oauth-logins-of-one-app"),
])
def test_a_read_over_another_connection_answers_beside_a_save_that_waits_behind_other_work(
        service, tmp_path, monkeypatch, login):
    """Defect: a read waited for a save that another login of the same client app sent, because the
    client key names the app, which every login through it shares. Only the reads of the saving
    login wait for its save (design D9)."""
    from evermatter import request_budget

    login = login(tmp_path, monkeypatch)
    saving_login, reading_login = login.sign_in(), login.sign_in()
    root, server = service.root, runtime._server(service.root)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with store_thread_held(server):
            saving = pool.submit(_call_over, login, saving_login, root, "record_memory",
                                 action="append", collection=CID,
                                 item={"title": "Behind other work"},
                                 why="a save behind other work")
            _until(lambda: a_save_is_queued(server))
            token = request_budget.set_current(request_budget.RequestBudget(
                seconds=request_budget.DELIVERY_RESERVE_SECONDS + 1.0))
            try:
                reply = _call_over(login, reading_login, root, "record_memory", **QUERY)
            finally:
                request_budget.reset_current(token)
            assert not saving.done()
        saving.result(timeout=10)

    assert "Canonical" in [row["title"] for row in reply["rows"]]


@pytest.mark.parametrize("login", [
    pytest.param(_LocalClient, id="local-client-token"),
    pytest.param(_OAuthApp, id="oauth-login-with-a-refresh-token"),
])
def test_a_read_does_not_wait_for_a_save_that_a_background_filer_runs(
        service, tmp_path, monkeypatch, login):
    """Defect: a read waited, and ended `QUERY_BUSY`, for a save that a background filer such as the
    import filer runs for its stored login, although no caller waits for that save: the client holds
    the import's id, and the import view reports its progress. A read owes visibility only to a save
    whose caller still waits for its answer (design D9)."""
    from evermatter import request_budget, write_intake

    login = login(tmp_path, monkeypatch)
    credential = login.sign_in()
    with login.over(credential) as who:
        stored = write_intake.principal_record(who)
    command = next(command for command in commands.product_commands_for("mcp")
                   if command.name == "record_memory")
    root, server = service.root, runtime._server(service.root)

    def file_in_background():
        # As the import filer files a stored save through a background invocation; the read skips it whatever collection it names.
        with write_intake.replay_scope(stored) as principal:
            return write_intake.invoke_in_background(
                principal, None, command, root, action="append", collection=CID,
                item={"title": "Filed"}, why="a save that a background filer runs")

    with ThreadPoolExecutor(max_workers=1) as pool:
        with store_thread_held(server):
            filing = pool.submit(file_in_background)
            _until(lambda: sum(not request.read_only for request in list(server._requests)) == 1)
            token = request_budget.set_current(request_budget.RequestBudget(
                seconds=request_budget.DELIVERY_RESERVE_SECONDS + 1.0))
            try:
                served = _call_over(login, credential, root, "record_memory", **QUERY)
            finally:
                request_budget.reset_current(token)
            assert not filing.done()
        assert filing.result(timeout=10)["outcome"] == "committed"

    assert "Filed" not in [row["title"] for row in served["rows"]]


@pytest.mark.parametrize("login", [
    pytest.param(_LocalClient, id="local-client-token"),
    pytest.param(_OAuthApp, id="oauth-login-with-a-refresh-token"),
])
def test_a_read_does_not_wait_for_a_queued_save_that_the_intake_replays_but_waits_for_a_direct_save(
        service, tmp_path, monkeypatch, login):
    """Defect: a read waited, and ended `QUERY_BUSY`, for a save that the write intake replayed
    from its queue. That save had already answered its client with a queued receipt, so no read
    owes it visibility. A save that the same login sent directly still holds the read (design D9).
    The real drainer replays the save, while the store thread stays held."""
    from test_collection_store_service import _store_thread_held_with_intake_on

    from evermatter import request_budget, write_intake

    login = login(tmp_path, monkeypatch)
    credential = login.sign_in()
    root, server = service.root, runtime._server(service.root)

    def client_saves():
        return [request for request in list(server._requests) if request.client_write]

    def read():
        token = request_budget.set_current(request_budget.RequestBudget(
            seconds=request_budget.DELIVERY_RESERVE_SECONDS + 1.0))
        try:
            return _call_over(login, credential, root, "record_memory", **QUERY)
        finally:
            request_budget.reset_current(token)

    try:
        with ThreadPoolExecutor(max_workers=1) as pool, \
                _store_thread_held_with_intake_on(service, monkeypatch, intake_wait=0.3, store_wait=10):
            queued = _call_over(login, credential, root, "record_memory", action="append", collection=CID,
                                item={"title": "Replayed"}, why="a save that the intake queues",
                                idempotency_key="queued-by-the-login")
            assert queued["state"] == "queued"
            # The drainer claims the row and replays it: its request waits in the store's queue, named by the receipt.
            _until(lambda: any(request.outcome_named for request in client_saves()))
            served = read()
            assert any(request.outcome_named for request in client_saves())
            direct = pool.submit(_call_over, login, credential, root, "record_memory", action="append",
                                 collection=CID, item={"title": "Direct"}, why="a direct save")
            _until(lambda: any(not request.outcome_named for request in client_saves()))
            with pytest.raises(OpError) as refused:
                read()
            assert not direct.done()
        assert direct.result(timeout=20)["outcome"] == "committed"
        ref = queued["queued_write"]["ref"]
        _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] == "applied")
    finally:
        write_intake.stop(root)

    assert "Replayed" not in [row["title"] for row in served["rows"]]
    assert refused.value.code == "QUERY_BUSY", refused.value


def test_reads_that_open_no_row_snapshot_answer_while_an_export_flush_waits(service, monkeypatch):
    """Every store read takes the snapshot route (design D2): none waits for a handoff or counts as a borrower (D12)."""
    from test_records_read_routes_agree import a_collection_with_a_link

    root, server, manager = service.root, runtime._server(service.root), service.manager
    a_collection_with_a_link(root)  # a collection with a title of its own: the store's "Work" shares one with a file collection
    reads = {
        "inspect": dict(action="inspect", collection=CID),
        "describe": dict(action="describe"),
        "title lookup": dict(action="find_title", title="Canonical"),
        "system fields": {**QUERY, "filters": [{"column": "item_version", "op": "gte", "value": 1}]},
        # The name resolves first, in a read of its own that must take the snapshot route too (`titled_arguments`).
        "query by collection name": {**QUERY, "collection": "Linked"},
    }
    call(root, "record_memory", **reads["query by collection name"])  # a name that resolved once resolves again below
    checkouts, flushed = [], []
    checkout = manager._collection_store_checkout

    @contextmanager
    def watched(*args, **kwargs):
        checkouts.append(threading.get_ident())
        with checkout(*args, **kwargs):
            yield

    with monkeypatch.context() as short, store_thread_held(server):
        short.setattr(manager, "_mutation_timeout_seconds", 0.25)
        flush = threading.Thread(target=lambda: flushed.append(runtime.flush_for_export(root, timeout=20)))
        flush.start()
        _until(lambda: manager._store_handoff)
        short.setattr(manager, "_collection_store_checkout", watched)
        for name, arguments in reads.items():
            started = time.monotonic()
            _reply, spans = with_spans(lambda arguments=arguments: call(root, "record_memory", **arguments))
            assert time.monotonic() - started < 3, f"the {name} read waited for the store thread or the flush"
            names = {span["name"].split("@", 1)[0]: span for span in spans}
            assert names["store.read_beside"]["fields"]["served"] == 1 and "store.call" not in names, name
        assert threading.get_ident() not in checkouts, "a snapshot read borrowed the store handle"
        short.setattr(manager, "_collection_store_checkout", checkout)
    flush.join(20)
    assert flushed and flushed[0], "the export flush finishes after the hold ends"


def test_an_owner_read_waits_for_the_coordinator_slot_that_another_read_holds(service):
    """A read on its caller's thread waits within its own budget for the sole coordinator slot; it never refuses at once."""
    root = service.root
    a_collection_with_title_lookup(root)
    slot = writer_lease._PASSIVE_COORDINATOR_READ
    for name, arguments in (("title lookup", dict(action="find_title", title="Lead")),
                            ("inspection", dict(action="inspect", collection=CID))):
        assert slot.acquire(timeout=5)
        freed = threading.Timer(0.4, slot.release)  # another GET's brief hold, as on a busy service
        freed.start()
        try:
            reply = call(root, "record_memory", **arguments)
        except OpError as error:
            reply = {"refused": error.code}
        finally:
            freed.join()
        assert "refused" not in reply and reply.get("coverage") != "unavailable", (name, reply)


def test_a_title_lookup_that_the_coordinator_slot_outlasts_names_the_coordinator(service):
    """Defect: a title lookup that waited out the coordinator slot answered that it could not check Records, with no
    word of what it waited for. Its answer now says what it waited for."""
    from evermatter.collection_store import title_lookup

    root = service.root
    a_collection_with_title_lookup(root)
    slot = writer_lease._PASSIVE_COORDINATOR_READ
    assert slot.acquire(timeout=5)
    # Another read's coordinator call holds the slot past the lookup's whole wait.
    freed = threading.Timer(service.manager.client.config.timeout_seconds + 2, slot.release)
    freed.start()
    try:
        reply = call(root, "record_memory", action="find_title", title="Lead")
    finally:
        freed.join()
    assert reply.get("coverage") == "unavailable", reply
    assert title_lookup.unavailable("WRITER_COORDINATOR_UNAVAILABLE")["summary"] in reply["summary"], reply

@contextmanager
def governance_store_locked(root, seconds):
    """Another write holds the governance store's lock for ``seconds``."""
    from evermatter.governance import store as governance_store

    governance_store.open_connection(root).close()  # the store exists, as on a vault that has kept a receipt
    holder = sqlite3.connect(governance_store.sidecar_path(root), check_same_thread=False, isolation_level=None)
    holder.execute("PRAGMA locking_mode=EXCLUSIVE")
    holder.execute("BEGIN EXCLUSIVE")
    freed = threading.Timer(seconds, holder.close)
    freed.start()
    try:
        yield
    finally:
        freed.join()


def test_an_owner_read_waits_for_the_governance_store_lock_within_its_deadline(service):
    """The lock outlasts the time an inspection takes to reach its policy check, and ends well within its budget."""
    with governance_store_locked(service.root, 1.0):
        try:
            reply = call(service.root, "record_memory", action="inspect", collection=CID)
        except OpError as error:
            reply = {"refused": error.code, "message": str(error)}
    assert "refused" not in reply, reply


def test_a_read_that_the_governance_store_lock_outlasts_names_the_store(
        service, monkeypatch, _query_deadline_off_the_runner_clock):
    from evermatter.query_engine import runtime as query_runtime

    # The test suite extends every query profile. Exercise the service's own Records deadline here.
    monkeypatch.setitem(query_runtime.PROFILES, "records", _query_deadline_off_the_runner_clock["records"])
    started = time.monotonic()
    with governance_store_locked(service.root, query_runtime.wall_backstop_ms() / 1000 + 1):
        with pytest.raises(OpError) as refused:
            call(service.root, "record_memory", **QUERY)
        ended = time.monotonic() - started
    assert refused.value.code == "QUERY_BUSY" and "governance store" in str(refused.value)
    assert ended < 2 * query_runtime.wall_backstop_ms() / 1000, "the read waited past its own deadline"


@contextmanager
def governance_store_written(root, seconds):
    """Another write holds the governance store's write lock for ``seconds``, as a governance write does, while its
    readers still read."""
    from evermatter.governance import store as governance_store

    governance_store.open_connection(root).close()  # the store exists, as on a vault that has kept a receipt
    holder = sqlite3.connect(governance_store.sidecar_path(root), check_same_thread=False, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    freed = threading.Timer(seconds, holder.close)
    freed.start()
    try:
        yield
    finally:
        freed.join()


@pytest.mark.parametrize("held", ["briefly", "past-the-deadline"])
def test_a_restricted_read_beside_the_store_waits_for_its_receipt_within_its_deadline(
        service, monkeypatch, held, _query_deadline_off_the_runner_clock):
    """A guest's read beside the store thread keeps a disclosure receipt. When another write holds the governance
    store's lock as that receipt starts, the read waits for it, outside the receipt lock, and returns its rows. A lock
    that outlasts the read's deadline answers `QUERY_BUSY`, naming the governance store.

    Defect: the receipt refused at once, and the read answered `QUERY_BUSY` while a governance write ran."""
    from test_collection_field_admission import GUEST

    from evermatter.governance import egress
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    seconds = 0.3
    if held == "past-the-deadline":
        # The test suite extends every query profile. Exercise the service's own Records deadline here.
        monkeypatch.setitem(query_runtime.PROFILES, "records", _query_deadline_off_the_runner_clock["records"])
        seconds = query_runtime.wall_backstop_ms() / 1000 + 1
    emit = egress.emit_boundary_receipt
    with ExitStack() as lock:
        locked = []

        def emit_while_another_write_holds_the_lock(*args, **kwargs):
            if not locked:
                locked.append(lock.enter_context(governance_store_written(root, seconds)))
            return emit(*args, **kwargs)

        monkeypatch.setattr(egress, "emit_boundary_receipt", emit_while_another_write_holds_the_lock)
        started = time.monotonic()
        try:
            reply, spans = with_spans(lambda: read_as(root, GUEST, QUERY))
        except OpError as error:
            reply, spans = {"refused": error.code, "message": str(error)}, []
        ended = time.monotonic() - started
    assert locked, "another write held the lock as the receipt started"
    if held == "briefly":
        assert [row["title"] for row in reply.get("rows", [])] == ["Canonical"], reply
        names = {span["name"].split("@", 1)[0] for span in spans}
        assert "store.read_inside.restricted_release" in names and "store.call" not in names
    else:
        assert reply.get("refused") == "QUERY_BUSY" and "governance store" in reply["message"], reply
        assert ended < 2 * query_runtime.wall_backstop_ms() / 1000, "the read waited past its own deadline"


def test_a_restricted_read_whose_policy_check_the_governance_store_lock_outlasts_names_the_store_at_its_deadline(
        service, monkeypatch, _query_deadline_off_the_runner_clock):
    """A guest's read under a release rule meets another write's lock on the governance store in its own policy check,
    and the lock outlasts the read's deadline. The read answers `QUERY_BUSY`, naming the governance store, at that
    deadline.

    Defect: the read's failure became a spent allowance, and its receipt then waited for the same lock with no
    deadline, so the read answered `QUERY_TIMEOUT` after the lock ended, or `GOVERNANCE_RECEIPT_UNAVAILABLE`."""
    from test_collection_field_admission import GUEST
    from test_records_read_routes_agree import a_rule_that_withholds_one_row

    from evermatter.governance import policy
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    a_rule_that_withholds_one_row(root)
    # The test suite extends every query profile. Exercise the service's own Records deadline here.
    monkeypatch.setitem(query_runtime.PROFILES, "records", _query_deadline_off_the_runner_clock["records"])
    load = policy._load_guarded
    with ExitStack() as lock:
        locked = []

        def load_while_another_write_holds_the_lock(*args, **kwargs):
            if not locked:
                locked.append(lock.enter_context(
                    governance_store_locked(root, query_runtime.wall_backstop_ms() / 1000 + 1)))
            return load(*args, **kwargs)

        monkeypatch.setattr(policy, "_load_guarded", load_while_another_write_holds_the_lock)
        started = time.monotonic()
        with pytest.raises(OpError) as refused:
            read_as(root, GUEST, QUERY)
        ended = time.monotonic() - started
    assert locked, "another write held the lock as the policy check started"
    assert refused.value.code == "QUERY_BUSY" and "governance store" in str(refused.value), refused.value
    assert ended < query_runtime.wall_backstop_ms() / 1000 + 0.75, "the read waited past its own deadline"


def test_a_read_that_spent_its_deadline_elsewhere_stops_waiting_for_the_governance_store_lock_at_it(tmp_path):
    """SQLite bounds each lock wait on its own. A read connection opened early in its deadline still stops waiting at
    that deadline, not one whole wait later. The store runs on the default journal, as where WAL is unavailable: there
    an idle reader holds no lock, so a write can take the lock between two of its statements."""
    from evermatter.governance import store as governance_store

    # A running service can reopen the sidecar in WAL mode while the test changes its journal.
    root = tmp_path
    governance_store.open_connection(root).close()
    with closing(sqlite3.connect(governance_store.sidecar_path(root), isolation_level=None)) as switch:
        assert switch.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    deadline = time.monotonic() + 0.6
    connection = governance_store.open_receipt_read_connection(root, deadline=deadline)
    holder = sqlite3.connect(governance_store.sidecar_path(root), isolation_level=None)
    try:
        time.sleep(0.4)  # the read spends most of its deadline before its next statement
        holder.execute("BEGIN EXCLUSIVE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        past_deadline = time.monotonic() - deadline
    finally:
        holder.close()
        connection.close()
    assert past_deadline < 0.15, "the read waited a whole lock wait past its deadline"


def test_a_restricted_caller_reads_a_file_collection_by_title_while_the_store_thread_is_held(service, monkeypatch):
    from test_collection_field_admission import GUEST
    from test_collection_store_s1_gate import A_PATH
    from test_collection_store_writer import manifest_path

    from evermatter import access
    from evermatter.kbdir import managed_split

    root, server = service.root, runtime._server(service.root)
    call(root, "record_memory", action="append", collection=A_PATH, item={"title": "Filed"}, why="file row")
    # Both collections have the title Work, but this caller may see only the file collection.
    access_path = access.access_config_path(root)
    access_path.write_text(f"excluded: ['{managed_split(manifest_path())}']\n", encoding="utf-8")
    try:
        assert access.refuse_if_excluded(root, manifest_path())
        assert not access.refuse_if_excluded(root, A_PATH)
        by_path = read_as(root, GUEST, {**QUERY, "collection": A_PATH})
        assert [row["title"] for row in by_path["rows"]] == ["Filed"]

        with store_thread_held(server) as (holder, _release), monkeypatch.context() as short:
            short.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
            by_title, spans = with_spans(lambda: read_as(root, GUEST, {**QUERY, "collection": "Work"}))
            assert not holder.done()
    finally:
        access_path.unlink()

    assert (by_title["collection_id"], by_title["rows"]) == (by_path["collection_id"], by_path["rows"])
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    assert names["store.read_beside"]["fields"]["served"] == 1
    assert "store.call" not in names


@pytest.mark.parametrize("change", ["lease", "policy"])
def test_a_change_during_title_resolution_withholds_ambiguous_candidates_and_receipt(service, monkeypatch, change):
    from test_collection_field_admission import GUEST
    from test_collection_store_s1_gate import A_PATH
    from test_collection_store_writer import manifest_path
    from test_governance_egress import write_rule, write_scope

    from evermatter import record_governance
    from evermatter.governance import receipts

    root, manager = service.root, service.manager
    released_manifest_paths = record_governance.released_manifest_paths
    query = {**QUERY, "collection": "Work"}

    def disclosure_receipts():
        return [event for event in receipts.event_records(root) if event["event_type"] == "disclosure"]

    def select_then_change(*args, **kwargs):
        candidates = released_manifest_paths(*args, **kwargs)
        assert set(candidates) == {A_PATH, manifest_path()}
        if change == "lease":
            with manager._store_condition:
                manager._store_handoff = manager._store_lease_moving = True
        else:
            write_scope(root, paths="Records/Work/**")
            write_rule(root, ceiling=0, audience=GUEST.audience_id)
        return candidates

    before = disclosure_receipts()
    with monkeypatch.context() as moving:
        moving.setattr(record_governance, "released_manifest_paths", select_then_change)
        if change == "lease":
            try:
                with pytest.raises(OpError) as refused:
                    read_as(root, GUEST, query)
            finally:
                with manager._store_condition:
                    manager._store_handoff = manager._store_lease_moving = False
                    manager._store_condition.notify_all()
        else:
            reply = read_as(root, GUEST, query)

    if change == "lease":
        assert refused.value.code == "COLLECTION_STORE_BUSY"
        assert "candidates" not in refused.value.details and "collections are titled" not in refused.value.message
        assert disclosure_receipts() == before
        with pytest.raises(OpError) as ambiguous:
            read_as(root, GUEST, query)
        assert ambiguous.value.code == "AMBIGUOUS_COLLECTION"
        assert set(ambiguous.value.details["candidates"]) == {A_PATH, manifest_path()}
        assert len(disclosure_receipts()) == len(before) + 1
    else:
        assert not any(outcome.get("command") == "record_inspection"
                       for event in disclosure_receipts()[len(before):] for outcome in event["outcomes"])
        by_path = read_as(root, GUEST, {**QUERY, "collection": A_PATH})
        assert (reply["collection_id"], reply["rows"]) == (by_path["collection_id"], by_path["rows"])


def test_title_ambiguity_withholds_its_count_when_policy_changes_at_receipt_admission(service, monkeypatch):
    from test_collection_field_admission import GUEST
    from test_governance_egress import write_scope

    from evermatter.governance import receipts

    root = service.root
    append_event = receipts.append_event
    before = list(receipts.event_records(root))
    moves = []

    def append(vault_root, **event):
        admit = event.get("admit_connection")
        if admit is not None:
            def policy_moved(conn):
                moves.append(True)
                write_scope(root, paths="Notes/**", name=f"Scope move {len(moves)}")
                admit(conn)

            event["admit_connection"] = policy_moved
        return append_event(vault_root, **event)

    monkeypatch.setattr(receipts, "append_event", append)
    with pytest.raises(OpError) as refused:
        read_as(root, GUEST, {**QUERY, "collection": "Work"})

    assert refused.value.code == "QUERY_RELEASE_CHANGED"
    assert len(moves) == 2
    assert "candidates" not in refused.value.details and "collections are titled" not in refused.value.message
    assert list(receipts.event_records(root)) == before


def test_title_ambiguity_withholds_when_a_linked_rule_directory_appears_at_receipt_admission(
    service, tmp_path, monkeypatch,
):
    from test_collection_field_admission import GUEST
    from test_governance_egress import write_rule, write_scope

    from evermatter.governance import policy, receipts

    root = service.root
    write_scope(root, paths="Records/Work/**")
    write_rule(root, ceiling=0, audience=GUEST.audience_id)
    rules = policy.governance_root(root) / "rules"
    linked_rules = rules.rename(tmp_path / "linked-rules")
    append_event = receipts.append_event
    before = receipts.event_records(root)

    def append(vault_root, **event):
        if (admit := event.get("admit_connection")) is not None:
            def link_policy(conn):
                rules.symlink_to(linked_rules, target_is_directory=True)
                admit(conn)

            event["admit_connection"] = link_policy
        return append_event(vault_root, **event)

    monkeypatch.setattr(receipts, "append_event", append)
    with pytest.raises(OpError) as refused:
        read_as(root, GUEST, {**QUERY, "collection": "Work"})

    assert rules.is_symlink()
    assert refused.value.code == "QUERY_RELEASE_CHANGED"
    assert "candidates" not in refused.value.details and "collections are titled" not in refused.value.message
    assert receipts.event_records(root) == before


def test_title_ambiguity_withholds_its_candidates_when_the_writer_is_fenced_at_receipt_admission(service, monkeypatch):
    from test_collection_field_admission import GUEST

    from evermatter.governance import receipts

    root, manager = service.root, service.manager
    before = receipts.event_records(root)
    append_event, validate = receipts.append_event, manager.validate_fencing_token
    receipt_thread, sampled = None, []

    def append(vault_root, **event):
        if (admit := event.get("admit_connection")) is not None:
            def at_receipt(conn):
                nonlocal receipt_thread
                receipt_thread = threading.get_ident()
                try:
                    admit(conn)
                finally:
                    receipt_thread = None

            event["admit_connection"] = at_receipt
        return append_event(vault_root, **event)

    def validate_at_cutoff(token):
        if threading.get_ident() == receipt_thread:
            sampled.append(token)
            manager._raise_fenced(token)
        validate(token)

    monkeypatch.setattr(receipts, "append_event", append)
    monkeypatch.setattr(manager, "validate_fencing_token", validate_at_cutoff)
    with pytest.raises(OpError) as refused:
        read_as(root, GUEST, {**QUERY, "collection": "Work"})

    assert refused.value.code == "QUERY_RELEASE_CHANGED"
    assert len(sampled) == 2
    assert "candidates" not in refused.value.details
    assert receipts.event_records(root) == before


@pytest.mark.parametrize("arguments", [QUERY, {"action": "inspect"}], ids=["query", "inspect"])
def test_title_ambiguity_withholds_its_candidates_when_the_login_ends_at_receipt_admission(
    service, monkeypatch, arguments,
):
    from test_collection_field_admission import GUEST

    from evermatter import record_governance
    from evermatter.governance import authorization_request, receipts

    root = service.root
    current_manifests = record_governance.title_candidate_manifests_current
    before = list(receipts.event_records(root))
    revoked = threading.Event()
    authenticated = threading.Event()

    def end_login_after_manifest_proof(*args):
        current = current_manifests(*args)
        if authenticated.is_set():
            revoked.set()
        return current

    async def origin_active():
        authenticated.set()
        return not revoked.is_set()

    async def read():
        origin = authorization_request.WireOrigin(asyncio.get_running_loop(), origin_active)
        with authorization_request.wire_origin_scope(origin):
            await asyncio.to_thread(read_as, root, GUEST, {**arguments, "collection": "Work"})

    monkeypatch.setattr(record_governance, "title_candidate_manifests_current", end_login_after_manifest_proof)
    with pytest.raises(authorization_request.AuthorizationContextUnavailable):
        asyncio.run(read())

    assert revoked.is_set()
    assert list(receipts.event_records(root)) == before


def test_title_ambiguity_withholds_its_candidates_when_access_changes_during_the_login_check(service):
    from test_collection_field_admission import GUEST

    from evermatter import access
    from evermatter.governance import authorization_request, receipts

    root = service.root
    before = list(receipts.event_records(root))
    checks = []

    async def origin_active():
        checks.append(True)
        access.access_config_path(root).write_text(f"excluded: ['Unrelated{len(checks)}/**']\n", encoding="utf-8")
        return True

    async def read():
        origin = authorization_request.WireOrigin(asyncio.get_running_loop(), origin_active)
        with authorization_request.wire_origin_scope(origin):
            await asyncio.to_thread(read_as, root, GUEST, {**QUERY, "collection": "Work"})

    with pytest.raises(OpError) as refused:
        asyncio.run(read())
    assert refused.value.code == "QUERY_RELEASE_CHANGED"
    assert "candidates" not in refused.value.details
    assert len(checks) == 2
    assert list(receipts.event_records(root)) == before


def test_title_ambiguity_never_names_a_candidate_that_access_revokes_during_the_final_login_check(
    service, monkeypatch,
):
    """Defect: the receipt proved Access and the candidates, then waited on the client's login
    check, and released both candidates although Access revoked one of them during that wait."""
    from test_collection_field_admission import GUEST
    from test_collection_store_s1_gate import A_PATH
    from test_collection_store_writer import manifest_path

    from evermatter import access, record_governance
    from evermatter.governance import authorization_request
    from evermatter.kbdir import managed_split

    root = service.root
    call(root, "record_memory", action="append", collection=A_PATH, item={"title": "Filed"},
         why="file row")
    current_manifests = record_governance.title_candidate_manifests_current
    access_path = access.access_config_path(root)
    authenticated, proved, revoked = threading.Event(), threading.Event(), threading.Event()

    def note_manifest_proof(*args):
        current = current_manifests(*args)
        if authenticated.is_set():
            proved.set()
        return current

    async def origin_active():
        authenticated.set()
        if proved.is_set() and not revoked.is_set():
            # Only the store collection is withheld from now on; the file collection stays visible.
            excluded = f"excluded: ['{managed_split(manifest_path())}']\n"
            access_path.write_text(excluded, encoding="utf-8")
            revoked.set()
        return True

    async def read():
        origin = authorization_request.WireOrigin(asyncio.get_running_loop(), origin_active)
        with authorization_request.wire_origin_scope(origin):
            return await asyncio.to_thread(read_as, root, GUEST, {**QUERY, "collection": "Work"})

    monkeypatch.setattr(record_governance, "title_candidate_manifests_current", note_manifest_proof)
    try:
        reply = asyncio.run(read())
    finally:
        access_path.unlink(missing_ok=True)

    assert revoked.is_set()
    assert [row["title"] for row in reply["rows"]] == ["Filed"]


def test_title_ambiguity_withholds_when_login_ends_during_the_receipt_writer_check(service, monkeypatch):
    from test_collection_field_admission import GUEST

    from evermatter.governance import authorization_request, receipts

    root, manager = service.root, service.manager
    before = receipts.event_records(root)
    append_event, validate = receipts.append_event, manager.validate_fencing_token
    receipt_thread, revoked = None, threading.Event()

    def append(vault_root, **event):
        if (admit := event.get("admit_connection")) is not None:
            def at_receipt(conn):
                nonlocal receipt_thread
                receipt_thread = threading.get_ident()
                try:
                    admit(conn)
                finally:
                    receipt_thread = None

            event["admit_connection"] = at_receipt
        return append_event(vault_root, **event)

    def validate_at_cutoff(token):
        validate(token)
        if threading.get_ident() == receipt_thread:
            revoked.set()

    async def origin_active():
        return not revoked.is_set()

    async def read():
        origin = authorization_request.WireOrigin(asyncio.get_running_loop(), origin_active)
        with authorization_request.wire_origin_scope(origin):
            await asyncio.to_thread(read_as, root, GUEST, {**QUERY, "collection": "Work"})

    monkeypatch.setattr(receipts, "append_event", append)
    monkeypatch.setattr(manager, "validate_fencing_token", validate_at_cutoff)
    with pytest.raises(authorization_request.AuthorizationContextUnavailable):
        asyncio.run(read())
    assert revoked.is_set()
    assert receipts.event_records(root) == before


def test_title_ambiguity_releases_its_candidates_with_an_active_v4_receipt(service, tmp_path, monkeypatch):
    from test_authorization_standalone_provisioning import _enrolled_v4, _select_custody_paths
    from test_collection_field_admission import GUEST
    from test_collection_store_s1_gate import A_PATH
    from test_collection_store_writer import manifest_path

    from evermatter.governance import authorization_custody, policy, receipts

    root = service.root
    _select_custody_paths(monkeypatch, tmp_path / "title-receipt-custody")
    monkeypatch.setenv(authorization_custody.REPLICA_ID_ENV, "standalone")
    monkeypatch.setattr(authorization_custody, "_standalone_host_control_root", lambda: tmp_path / "title-host-control")
    _custody, active = _enrolled_v4(root, now=int(time.time()))
    scopes = policy.governance_root(root) / "scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "transfer.yaml").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\npaths:\n  - Notes/**\n", encoding="utf-8",
    )
    assert policy.load(root).fingerprint == active.policy_fingerprint
    before = len([event for event in receipts.event_records(root) if event["event_type"] == "disclosure"])

    with pytest.raises(OpError) as ambiguous:
        read_as(root, GUEST, {**QUERY, "collection": "Work"})

    assert ambiguous.value.code == "AMBIGUOUS_COLLECTION"
    assert set(ambiguous.value.details["candidates"]) == {A_PATH, manifest_path()}
    assert ambiguous.value.message.startswith("2 collections are titled")
    assert len([event for event in receipts.event_records(root) if event["event_type"] == "disclosure"]) == before + 1


def only_requests_open_a_writer(server, monkeypatch):
    """Hold every maintenance tick, views pass and row derivation of the store thread from here on.

    A writer that one of them opened would serve a read with no unit, or make its first unit needless. The first views
    tick of a service takes a released lease back, and it comes due as soon as the fixture's own save is over. A views
    pass also runs after a request once views starve."""
    monkeypatch.setattr(server, "_tick_may_start", lambda name, now: False)
    monkeypatch.setattr(server, "_views_tick", lambda: 3600.0)
    monkeypatch.setattr(server, "_derive_owed", lambda: None)
    # A pass that started before these holds can open a writer again between its checkouts.
    _until(lambda: not server._maintenance_running)


def test_a_read_after_an_idle_release_sends_the_store_thread_one_empty_admission_unit(service, monkeypatch):
    root, manager, server = service.root, service.manager, runtime._server(service.root)
    only_requests_open_a_writer(server, monkeypatch)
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


def test_a_read_deadline_ends_while_its_empty_admission_unit_is_still_opening_the_store(service, monkeypatch):
    from evermatter.query_engine import runtime as query_runtime

    root, manager, server = service.root, service.manager, runtime._server(service.root)
    only_requests_open_a_writer(server, monkeypatch)
    assert manager._release_collection_store(manager._fencing_token, deadline=time.monotonic() + 10, release=True)
    assert manager._fencing_token is None
    serve = server._serve
    entered, finish = threading.Event(), threading.Event()

    def slowly_open(request):
        entered.set()
        assert finish.wait(10)
        serve(request)

    monkeypatch.setattr(server, "_serve", slowly_open)
    monkeypatch.setitem(query_runtime.PROFILES["records"], "timeout_ms", 200)
    monkeypatch.setattr(query_runtime, "WALL_BACKSTOP_MS", 400)
    with ThreadPoolExecutor(max_workers=1) as worker:
        answer = worker.submit(call, root, "record_memory", **QUERY)
        try:
            assert entered.wait(2)
            with pytest.raises(OpError) as refused:
                answer.result(timeout=2)
            # The deadline ended the read's wait for a writer, not its query (design D8).
            assert refused.value.code == "COLLECTION_STORE_BUSY"
            assert "no writer ready" in refused.value.message
        finally:
            finish.set()


def test_a_read_beside_a_long_save_that_took_back_the_released_lease_answers(service, monkeypatch):
    """Defect: after an idle release, a read whose empty admission unit queued behind the first
    save waits for that save to end, though the save's checkout admitted the writer it reads
    beside."""
    root, manager, server = service.root, service.manager, runtime._server(service.root)
    only_requests_open_a_writer(server, monkeypatch)
    released = manager._release_collection_store(
        manager._fencing_token, deadline=time.monotonic() + 10, release=True)
    assert released
    assert manager._fencing_token is None, "the fixture must start from a released lease"
    admitting, unit_queued = threading.Event(), threading.Event()
    admit, held = server.runtime._admit, []

    def admit_once_the_read_has_queued(token, **kwargs):
        # The store thread admits the writer again only once the read found none and queued.
        if threading.current_thread() is server.thread and not held:
            held.append(True)
            admitting.set()
            assert unit_queued.wait(10)
        return admit(token, **kwargs)

    monkeypatch.setattr(server.runtime, "_admit", admit_once_the_read_has_queued)
    saving, save_done = threading.Event(), threading.Event()

    def long_save():
        saving.set()
        assert save_done.wait(30)

    with ThreadPoolExecutor(max_workers=2) as workers:
        save = workers.submit(server.call, long_save, wake_maintenance=False)
        try:
            assert admitting.wait(5)
            read = workers.submit(call, root, "record_memory", **QUERY)
            _until(lambda: any(request.execution == "admit_read"
                               for request in list(server._requests)))
            unit_queued.set()
            assert saving.wait(5)
            reply = read.result(timeout=10)
            assert not save.done(), "the read must answer while the save holds the store thread"
        finally:
            unit_queued.set()
            save_done.set()
        save.result(timeout=15)

    assert [row["title"] for row in reply["rows"]] == ["Canonical"]


def pending_takeover(server, monkeypatch, *, refused=None):
    """Record a pending takeover for the held token, as `admission._resolve` does while the vault
    replica has not arrived. Its recheck is not due within the test. With ``refused``, a settlement
    refusal also stands for the token, as `open_store`'s forced resolve leaves one beside the
    pending state when settlement refuses."""
    from evermatter.collection_store import authority, takeover

    root, token = server.root, server.manager._fencing_token
    state = takeover.Pending(token, takeover.SYNC_PENDING, "the vault replica has not arrived",
                             2, 1, takeover.replica_signature(root))
    monkeypatch.setattr(takeover, "RECHECK_SECONDS", 3600.0)
    if refused is not None:
        monkeypatch.setattr(server.runtime, "_refused", takeover.Refused(
            token, refused, "a settlement step refused", takeover.replica_signature(root),
            authority.read_marker(root)))
    monkeypatch.setattr(server.runtime, "_admitted_token", None)
    monkeypatch.setattr(server.runtime, "_takeover", state)
    assert not server.runtime.reporting_ready(token)


def counted_units(server, monkeypatch):
    send_unit, units = server._open_snapshot_writer, []

    def unit(until, *, withdraw):
        units.append(send_unit(until, withdraw=withdraw))
        return units[-1]

    monkeypatch.setattr(server, "_open_snapshot_writer", unit)
    return units


def test_a_read_whose_unit_ran_reads_beside_the_writer_that_a_pending_takeover_admitted(
        service, monkeypatch):
    """Defect: while the takeover of the store's writer stayed pending, a read whose empty admission
    unit ran queued behind the store thread, though the unit's checkout had admitted the writer for
    reads. A write stays refused."""
    from evermatter.collection_store import takeover
    from evermatter.collection_store.connection import CollectionStoreError

    root, server = service.root, runtime._server(service.root)
    expected = call(root, "record_memory", **QUERY)["rows"]
    described = call(root, "record_memory", action="describe")
    inventory = [(row["collection_id"], row["committed"])
                 for row in call(root, "record_memory", action="inspect")["collections"]]
    with monkeypatch.context() as pending:
        pending_takeover(server, pending)
        units = counted_units(server, pending)
        # The recheck is due until the read's unit ran. The store thread's checkout finds the
        # replica still missing, so the takeover stays pending.
        pending.setattr(takeover.Pending, "due",
                        lambda state, root: threading.current_thread() is not server.thread
                        and not units)
        reads = [with_spans(lambda: call(root, "record_memory", **QUERY)),
                 with_spans(lambda: call(root, "record_memory", action="describe")),
                 with_spans(lambda: call(root, "record_memory", action="inspect"))]
        with pytest.raises(CollectionStoreError) as refused:
            call(root, "record_memory", action="append", collection=CID,
                 item={"title": "While pending"}, why="a write while the takeover is pending")

    assert refused.value.code == takeover.SYNC_PENDING
    assert units == [True], "the read did not recheck the takeover through one unit"
    (rows, _), (description, _), (inspection, _) = reads
    assert rows["rows"] == expected and description == described
    assert [(row["collection_id"], row["committed"])
            for row in inspection["collections"]] == inventory
    for _, spans in reads:
        beside = [span for span in spans if span["name"].startswith("store.read_beside")]
        assert beside and all(span["fields"]["served"] == 1 for span in beside)


def test_a_read_beside_a_pending_takeover_that_needs_no_recheck_sends_no_unit(
        service, monkeypatch):
    """Defect: every read during a pending takeover sent an empty admission unit and waited for
    the store thread, though the takeover needed no recheck yet."""
    root, server = service.root, runtime._server(service.root)
    expected = call(root, "record_memory", **QUERY)["rows"]
    with monkeypatch.context() as pending:
        pending_takeover(server, pending)
        units = counted_units(server, pending)
        reply, spans = with_spans(lambda: call(root, "record_memory", **QUERY))

    assert reply["rows"] == expected
    assert units == [], "the read waited for the store thread"
    beside = [span for span in spans if span["name"].startswith("store.read_beside")]
    assert beside and all(span["fields"]["served"] == 1 for span in beside)


def test_a_read_during_a_pending_takeover_answers_a_settlement_refusal_that_stands(
        service, monkeypatch):
    """Defect: a read beside a pending takeover's writer was served though a settlement refusal
    stood for the token, because the pending state needed no recheck and so admitted the read."""
    from evermatter.collection_store.connection import CollectionStoreError

    root, server = service.root, runtime._server(service.root)
    with monkeypatch.context() as pending:
        pending_takeover(server, pending, refused="COLLECTION_STORE_HEAD_INVALID")
        with pytest.raises(CollectionStoreError) as refused:
            call(root, "record_memory", **QUERY)

    assert refused.value.code == "COLLECTION_STORE_HEAD_INVALID"


def test_a_read_whose_unit_ran_answers_a_settlement_refusal_recorded_after_the_unit(
        service, monkeypatch):
    """Defect: a settlement refusal that the store thread recorded after a read's empty admission
    unit ran did not reach that read. It read beside the writer, while a queued read refused."""
    from evermatter.collection_store import authority, takeover
    from evermatter.collection_store.connection import CollectionStoreError

    root, server = service.root, runtime._server(service.root)
    send_unit, units = server._open_snapshot_writer, []
    with monkeypatch.context() as pending, pytest.raises(CollectionStoreError) as refused:
        pending_takeover(server, pending)
        # The recheck is due for the read, which sends a unit. The store thread's checkout keeps
        # the takeover pending.
        pending.setattr(takeover.Pending, "due",
                        lambda state, root: threading.current_thread() is not server.thread)

        def unit_then_refusal(until, *, withdraw):
            units.append(send_unit(until, withdraw=withdraw))
            # The store thread's next recheck settles, and the settlement refuses.
            pending.setattr(server.runtime, "_refused", takeover.Refused(
                server.manager._fencing_token, "COLLECTION_STORE_IDENTITY_CHANGED",
                "the store changed during settlement", takeover.replica_signature(root),
                authority.read_marker(root)))
            return units[-1]

        pending.setattr(server, "_open_snapshot_writer", unit_then_refusal)
        call(root, "record_memory", **QUERY)

    assert refused.value.code == "COLLECTION_STORE_IDENTITY_CHANGED"
    assert units == [True]


def test_a_background_read_during_a_pending_takeover_keeps_off_its_unadmitted_writer(
        service, monkeypatch):
    """Defect: a background read, which borrows the checkout and never queues, read beside the
    writer of a pending takeover that the store had not admitted. It sends no admission unit, so it
    is refused busy and never runs on the store thread."""
    root, server = service.root, runtime._server(service.root)
    on_store_thread = []

    def work():
        on_store_thread.append(threading.current_thread() is server.thread)
        return "read"

    with monkeypatch.context() as pending, pytest.raises(OpError) as refused:
        units = counted_units(server, pending)
        pending_takeover(server, pending)
        runtime.read_served(root, work)

    assert refused.value.code == "COLLECTION_STORE_BUSY" and "never queues" in refused.value.message
    assert on_store_thread == [] and units == []


def finished_import(root):
    """The continuation of a small import job that has finished, for import status to read."""
    write_source(root, ndjson({"title": f"Imported {i}", "count": i} for i in range(3)), SOURCE)
    job = imported(root, mode="start", source_ref=SOURCE, format="ndjson", mapping=MAPPING)
    status = partial(imported, root, mode="status", continuation=job["continuation"])
    _until(lambda: status()["state"] == "complete")
    return job["continuation"]


@pytest.mark.parametrize("cause", ["pending_takeover", "idle_release", "no_open_writer"])
def test_import_status_and_a_preview_read_answer_beside_the_store_thread_with_no_admitted_writer(
        service, monkeypatch, cause):
    """Defect: import status and a preview read, which borrow the checkout, queued on the store
    thread wherever no writer was admitted to read beside: during a pending takeover, after the
    lease was released while idle, and while the token had no open writer. A held store thread
    kept them waiting, and during a takeover they ran on that thread."""
    root, server = service.root, runtime._server(service.root)
    continuation = finished_import(root)
    # No maintenance tick, views pass or row derivation opens a writer between the reads.
    monkeypatch.setattr(server, "_tick_may_start", lambda name, now: False)
    monkeypatch.setattr(server, "_views_tick", lambda: 3600.0)
    monkeypatch.setattr(server, "_derive_owed", lambda: None)
    _until(lambda: not server._maintenance_running)
    on_store_thread = []

    def decide():
        # A preview read decides pages as `preview._request` does.
        on_store_thread.append(threading.current_thread() is server.thread)
        return "decided"

    reads = {"import status": lambda: imported(root, mode="status", continuation=continuation),
             "preview": lambda: server.read_beside(decide, initial=None, progress=False)}
    answers, served, units_by_read = {}, {}, {}
    for name, read in reads.items():
        with monkeypatch.context() as patched:
            units = counted_units(server, patched)
            if cause == "pending_takeover":
                pending_takeover(server, patched)
                # The takeover admits reads with no recheck, so the read needs nothing of the
                # store thread, which another request holds.
                with ThreadPoolExecutor(max_workers=1) as caller, store_thread_held(server):
                    answer, spans = caller.submit(with_spans, read).result(timeout=10)
            else:
                leave_no_writer(server, cause)
                answer, spans = with_spans(read)
        answers[name], units_by_read[name] = answer, units
        names = {span["name"].split("@", 1)[0]: span for span in spans}
        served[name] = names["store.read_beside"]["fields"]["served"]

    assert answers["import status"]["state"] == "complete" and answers["preview"] == "decided"
    assert on_store_thread == [False], "the preview read ran on the store thread"
    assert served == {"import status": 1, "preview": 1}, "a read queued on the store thread"
    # Only a read that finds no open writer sends an admission unit, which opens one.
    sent = [] if cause == "pending_takeover" else [True]
    assert units_by_read == {"import status": sent, "preview": sent}


def test_import_status_and_a_preview_read_answer_a_settlement_refusal_that_stands(
        service, monkeypatch):
    """Guard: import status and a preview read, now beside a pending takeover's writer, still
    answer the settlement refusal that stands for its token, as every other read does."""
    from evermatter.collection_store.connection import CollectionStoreError

    root, server = service.root, runtime._server(service.root)
    continuation = finished_import(root)
    reads = [lambda: imported(root, mode="status", continuation=continuation),
             lambda: server.read_beside(lambda: "decided", initial=None, progress=False)]
    codes = []
    with monkeypatch.context() as pending:
        pending_takeover(server, pending, refused="COLLECTION_STORE_HEAD_INVALID")
        for read in reads:
            with pytest.raises((CollectionStoreError, OpError)) as refused:
                read()
            codes.append(refused.value.code)

    assert codes == ["COLLECTION_STORE_HEAD_INVALID"] * 2


def test_a_takeover_whose_replica_arrived_settles_while_reads_run_beside_its_writer(
        service, monkeypatch):
    """Defect: reads beside the writer of a pending takeover held release pins that overlapped, so
    once the vault replica arrived, settlement found a pin each time it tried to retire the writer.
    The takeover stayed pending and refused every write while the reads went on."""
    from evermatter.collection_store import governance, takeover

    root, server = service.root, runtime._server(service.root)
    store, token = server.runtime, server.manager._fencing_token
    state = takeover.Pending(token, takeover.SYNC_PENDING, "the vault replica has not arrived",
                             2, 1, takeover.replica_signature(root))
    monkeypatch.setattr(takeover, "RECHECK_SECONDS", 3600.0)
    monkeypatch.setattr(store, "_admitted_token", None)
    monkeypatch.setattr(store, "_takeover", state)
    recheck = governance.recheck_records_query_release

    def slow_recheck(*args, **kwargs):
        # A release check that takes a while, as a login lookup can, so the readers' pins overlap.
        time.sleep(0.05)
        return recheck(*args, **kwargs)

    monkeypatch.setattr(governance, "recheck_records_query_release", slow_recheck)
    stop, reads = threading.Event(), []

    def keep_reading():
        while not stop.is_set():
            reads.append(call(root, "record_memory", **QUERY)["rows"])

    with ThreadPoolExecutor(max_workers=4) as readers:
        running = [readers.submit(keep_reading) for _ in range(4)]
        try:
            _until(lambda: len(reads) >= 8)
            # The replica arrives, so the next recheck decides on the store's own head and
            # admits it.
            state.signature = ("arrived",)
            appended = call(root, "record_memory", action="append", collection=CID,
                            item={"title": "Once the takeover settles"},
                            why="a write while reads run beside the takeover's writer")
        finally:
            stop.set()
        for reader in running:
            reader.result(timeout=30)

    assert appended["outcome"] == "committed"
    assert store.reporting_ready(token)


@contextmanager
def a_borrower_held(server):
    """Hold a checkout borrow of the store's writer from another thread until the block ends, so a
    settlement's drain of the writer outlasts its bound."""
    entered, release = threading.Event(), threading.Event()

    def borrow():
        with server.manager._collection_store_checkout():
            entered.set()
            assert release.wait(30)

    with ThreadPoolExecutor(max_workers=1) as worker:
        held = worker.submit(borrow)
        assert entered.wait(5)
        try:
            yield
        finally:
            release.set()
            held.result(timeout=15)


def a_two_second_query_wall(monkeypatch):
    """Set a two-second query wall, as an operator sets it. The shipped wall equals the store's mutation
    timeout, and these scenarios need a wall that ends well before that timeout."""
    from evermatter.query_engine import runtime as query_runtime

    monkeypatch.setenv(query_runtime.WALL_BACKSTOP_ENV, "2000")


@contextmanager
def settling(server, seconds):
    """Run a settlement's drain of the store's writer for ``seconds`` while a borrower holds the
    writer, so the drain lasts its whole bound and the block runs inside it."""
    store = server.runtime
    with a_borrower_held(server), ThreadPoolExecutor(max_workers=1) as worker:
        drained = worker.submit(store.retire_idle_handle, drain_seconds=seconds)
        _until(lambda: store._retire_drain_until is not None)
        yield
        assert drained.result(timeout=seconds + 10) is False


def test_a_stop_while_background_work_holds_the_vault_boundary_waits_and_hands_off(
        service, monkeypatch):
    """Defect: a service stopped while its store thread held the vault boundary for background
    work, with the takeover still pending, tried to release the lease once without waiting and
    failed the stop with COLLECTION_STORE_FLUSH_PENDING."""
    server = runtime._server(service.root)
    pending_takeover(server, monkeypatch)
    held, retried = threading.Event(), threading.Event()
    try_release, refusals = writer_lease.LeaseManager._try_release_unadmitted_store, []

    def observed_release(self, *args, **kwargs):
        released = try_release(self, *args, **kwargs)
        if released is None and kwargs["closing"]:  # the stop's own try met the busy boundary
            refusals.append(released)
            if len(refusals) == 2:
                retried.set()
        return released

    monkeypatch.setattr(writer_lease.LeaseManager, "_try_release_unadmitted_store", observed_release)

    def background_work():
        with server.manager._mutation_coordinator_for(service.root).hold(
                operation="reconcile_views", holder_kind="background"):
            held.set()
            # Hold until the stop has tried again after a refusal: a stop that tries once never
            # does, and fails while the hold stands. A timer could end first on a slow runner.
            retried.wait(5)

    worker = threading.Thread(target=background_work)
    worker.start()
    try:
        assert held.wait(5)
        service.stop()
        assert retried.is_set()
    finally:
        retried.set()
        worker.join(5)


def test_a_settlement_whose_drain_outlasts_its_bound_waits_before_it_runs_again(
        service, monkeypatch):
    """Defect: once a takeover's settlement found the writer still borrowed at the end of its
    drain, its busy verdict was due again at once. Every read's empty admission unit and every
    write then ran settlement again, and each run held the store thread for the whole drain."""
    from evermatter.collection_store import admission, takeover
    from evermatter.collection_store.connection import CollectionStoreError

    root, server = service.root, runtime._server(service.root)
    expected = call(root, "record_memory", **QUERY)["rows"]
    monkeypatch.setattr(takeover, "SETTLE_DRAIN_SECONDS", 0.1)
    settle, verdicts = admission._settle, []

    def counted(*args, **kwargs):
        verdicts.append(settle(*args, **kwargs))
        return verdicts[-1]

    monkeypatch.setattr(admission, "_settle", counted)
    pending_takeover(server, monkeypatch)
    units, answers = counted_units(server, monkeypatch), []
    with a_borrower_held(server):
        # The replica arrives, so the next recheck settles; the borrower outlasts every drain.
        server.runtime._takeover.signature = ("arrived",)
        end = time.monotonic() + 1.2
        while time.monotonic() < end:
            answers.append(call(root, "record_memory", **QUERY)["rows"])
        settled = len(verdicts)
        # The refusal reaches the caller in either error shape, by where it is raised.
        with pytest.raises((OpError, CollectionStoreError)) as refused:
            call(root, "record_memory", action="append", collection=CID,
                 item={"title": "While the reads outlast the drain"},
                 why="a write while the settlement waits before it runs again")

    assert answers and all(rows == expected for rows in answers)
    assert verdicts and {code for code, _ in verdicts} == {takeover.OUTLASTED}
    # The pause after a busy verdict is one drain bound, and grows with the time that the
    # takeover has stayed busy, so twelve bounds leave room for about four settlements.
    assert settled <= 5, f"settlement ran {settled} times for {len(answers)} reads"
    # The write is refused at once and told when to send it again.
    assert refused.value.code == takeover.BUSY
    assert "send the write again in" in str(refused.value), refused.value
    assert len(units) < len(answers), "every read sent a unit"


def test_a_takeover_adopts_the_vault_replica_while_a_snapshot_read_has_its_reader_open(
        service, monkeypatch):
    """Defect: settlement adopted the vault replica while a snapshot read beside the pending
    takeover's writer still had its own reader open on the store file. Replacing the file refuses
    while any connection is open, so the write that settled answered COLLECTION_STORE_BUSY."""
    from evermatter.collection_store import admission, connection, takeover

    root, server = service.root, runtime._server(service.root)
    pending_takeover(server, monkeypatch)
    state = server.runtime._takeover

    def decide(**facts):
        # As when the vault replica carries the recorded head that this store lacks.
        return ("stage" if facts["staged"] is None else "adopt"), "the replica has the head"

    monkeypatch.setattr(takeover, "decide", decide)
    release, opened, marks = threading.Event(), threading.Event(), threading.local()
    pin = connection.pin_commit

    def held_once_its_reader_opened(reader):
        commit = pin(reader)
        if getattr(marks, "hold", False):
            marks.hold = False
            opened.set()
            assert release.wait(15)
        return commit

    monkeypatch.setattr(connection, "pin_commit", held_once_its_reader_opened)
    settle = admission._settle

    def settle_while_the_read_ends(*args, **kwargs):
        # The read ends within the settlement's drain bound.
        threading.Timer(0.2, release.set).start()
        return settle(*args, **kwargs)

    monkeypatch.setattr(admission, "_settle", settle_while_the_read_ends)

    def inspect():
        marks.hold = True
        return read_as(root, a_client("rest")[0], dict(action="inspect"))

    with ThreadPoolExecutor(max_workers=1) as reader:
        inspection = reader.submit(inspect)
        assert opened.wait(10)
        state.signature = ("arrived",)
        try:
            appended = call(root, "record_memory", action="append", collection=CID,
                            item={"title": "Once the replica is adopted"},
                            why="a write while a snapshot read is open")
        finally:
            release.set()
        assert inspection.result(timeout=15)["collections"]

    assert appended["outcome"] == "committed"
    assert server.runtime.reporting_ready(service.manager._fencing_token)


def test_a_read_that_meets_the_gate_closed_for_an_adoption_answers_that_the_store_was_settling(
        service, monkeypatch):
    """Defect: a read that arrived while a takeover's settlement installed the vault replica waited
    at the reader gate that the installation closed, then answered QUERY_BUSY that the store's
    readers were in use, though no reader held them."""
    from evermatter.collection_store import takeover

    root, server = service.root, runtime._server(service.root)
    pending_takeover(server, monkeypatch)
    state = server.runtime._takeover

    def decide(**facts):
        # As when the vault replica carries the recorded head that this store lacks.
        return ("stage" if facts["staged"] is None else "adopt"), "the replica has the head"

    monkeypatch.setattr(takeover, "decide", decide)
    installing, release, install = threading.Event(), threading.Event(), takeover.install

    def held_while_installing(*args, **kwargs):
        installing.set()
        assert release.wait(15)
        return install(*args, **kwargs)

    monkeypatch.setattr(takeover, "install", held_while_installing)
    state.signature = ("arrived",)
    with ThreadPoolExecutor(max_workers=1) as writer:
        appended = writer.submit(call, root, "record_memory", action="append", collection=CID,
                                 item={"title": "Once the replica is adopted"},
                                 why="a write that adopts the vault replica")
        try:
            assert installing.wait(10)
            # The read waits at the gate to its acceptance deadline, after the write's own.
            with monkeypatch.context() as short, pytest.raises(OpError) as refused:
                short.setattr(service.manager, "_mutation_timeout_seconds", 1.0)
                read_as(root, a_client("rest")[0])
        finally:
            release.set()
        assert appended.result(timeout=15)["outcome"] == "committed"

    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert "settling a writer takeover" in refused.value.message, refused.value.message


def test_an_adoption_that_an_open_snapshot_outlasts_keeps_the_writer_open_for_the_next_read(
        service, monkeypatch):
    """Defect: an adoption retired the writer before it closed the reader gate. When an open
    snapshot read outlasted the gate's wait, the adoption refused with the writer already closed,
    and the store had to open a new writer and rebuild what the old one held."""
    from evermatter.collection_store import connection, takeover
    from evermatter.collection_store.connection import CollectionStoreError

    root, server = service.root, runtime._server(service.root)
    pending_takeover(server, monkeypatch)
    state = server.runtime._takeover
    monkeypatch.setattr(takeover, "SETTLE_DRAIN_SECONDS", 0.2)

    def decide(**facts):
        # As when the vault replica carries the recorded head that this store lacks.
        return ("stage" if facts["staged"] is None else "adopt"), "the replica has the head"

    monkeypatch.setattr(takeover, "decide", decide)
    release, opened, marks = threading.Event(), threading.Event(), threading.local()
    pin = connection.pin_commit

    def held_once_its_reader_opened(reader):
        commit = pin(reader)
        if getattr(marks, "hold", False):
            marks.hold = False
            opened.set()
            assert release.wait(15)
        return commit

    monkeypatch.setattr(connection, "pin_commit", held_once_its_reader_opened)

    def inspect():
        marks.hold = True
        return read_as(root, a_client("rest")[0], dict(action="inspect"))

    writer = server.runtime._handle
    with ThreadPoolExecutor(max_workers=1) as reader:
        inspection = reader.submit(inspect)
        assert opened.wait(10)
        state.signature = ("arrived",)
        try:
            # The read keeps its reader open past the settlement's whole bound.
            with pytest.raises((OpError, CollectionStoreError)) as refused:
                call(root, "record_memory", action="append", collection=CID,
                     item={"title": "While a snapshot read stays open"},
                     why="a write whose adoption an open read outlasts")
        finally:
            release.set()
        assert inspection.result(timeout=15)["collections"]

    assert refused.value.code == takeover.BUSY, refused.value
    assert "still open" in str(refused.value), refused.value
    assert writer is not None and server.runtime._handle is writer, "the refused adoption closed the writer"


def test_a_read_waits_out_a_settlement_drain_before_it_takes_the_receipt_lock(
        service, monkeypatch):
    """Defect: an owner read whose release waited out a takeover settlement's drain waited inside
    its disclosure receipt's append, holding the vault's receipt lock and an exclusive receipt
    transaction for the whole drain, so every other receipt of the vault waited too."""
    from evermatter.governance import receipts

    root, server = service.root, runtime._server(service.root)
    store = server.runtime
    waiting, wait = threading.Event(), store.await_retire_drain

    def noted(*args, **kwargs):
        waiting.set()
        return wait(*args, **kwargs)

    monkeypatch.setattr(store, "await_retire_drain", noted)
    with settling(server, 3.0), ThreadPoolExecutor(max_workers=1) as reader:
        inspection = reader.submit(read_as, root, a_client("rest")[0], dict(action="inspect"))
        assert waiting.wait(5)
        started = time.monotonic()
        receipts.append_event(root, event_type="disclosure", payload={"outcomes": []})
        appended_in = time.monotonic() - started
        assert inspection.result(timeout=15)["collections"]

    assert appended_in < 1.0, "another receipt waited for the read's drain"


@pytest.mark.query_deadline
def test_a_records_query_that_a_settlement_drain_outlasts_answers_busy_at_its_deadline(service, monkeypatch):
    """Defect: a Records query whose release waited out a takeover settlement's drain ignored its
    own deadline, so it ended with QUERY_TIMEOUT, whose repair asks for a narrower query, though
    the store held it."""
    root, server = service.root, runtime._server(service.root)
    a_two_second_query_wall(monkeypatch)
    with settling(server, 4.0):
        started = time.monotonic()
        with pytest.raises(OpError) as refused:
            call(root, "record_memory", **QUERY)
        answered_in = time.monotonic() - started

    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert "settling a writer takeover" in refused.value.message
    assert answered_in < 4.0, "the query waited out the whole drain"


def test_import_status_that_a_settlement_drain_outlasts_answers_busy_at_its_acceptance_deadline(
        service, monkeypatch):
    """Defect: import status, which borrows the store's checkout, took a new borrow while a
    takeover's settlement waited for the writer's borrowers to end. Steady polling then kept the
    writer borrowed past the drain, and the takeover could not settle."""
    root, server = service.root, runtime._server(service.root)
    continuation = finished_import(root)
    with settling(server, 3.0), monkeypatch.context() as short:
        short.setattr(service.manager, "_mutation_timeout_seconds", 0.5)
        started = time.monotonic()
        with pytest.raises(OpError) as refused:
            imported(root, mode="status", continuation=continuation)
        answered_in = time.monotonic() - started

    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert "settling a writer takeover" in refused.value.message, refused.value.message
    assert answered_in < 3.0, "import status waited out the whole drain"


def leave_no_writer(server, cause):
    """Leave the store with no writer to read beside, from another thread."""
    manager = server.manager

    def leave():
        if cause == "idle_release":
            assert manager._release_collection_store(
                manager._fencing_token, deadline=time.monotonic() + 10, release=True)
        else:
            # The token stays held; only its writer handle closes.
            _until(server.runtime.retire_idle_handle)

    with ThreadPoolExecutor(max_workers=1) as worker:
        worker.submit(leave).result(timeout=15)


@pytest.mark.parametrize("cause", ["idle_release", "no_open_writer"])
def test_a_read_whose_unit_ran_and_left_no_writer_sends_the_next_unit(service, monkeypatch, cause):
    """Defect: a read whose empty admission unit ran and left no writer to read beside queued on
    the store thread, when the lease was released while idle or its token had no open writer."""
    root, server = service.root, runtime._server(service.root)
    only_requests_open_a_writer(server, monkeypatch)
    leave_no_writer(server, cause)
    send_unit, units = server._open_snapshot_writer, []

    def unit_then_no_writer(until, *, withdraw):
        units.append(send_unit(until, withdraw=withdraw))
        if len(units) == 1:
            leave_no_writer(server, cause)
        return units[-1]

    monkeypatch.setattr(server, "_open_snapshot_writer", unit_then_no_writer)

    reply, spans = with_spans(lambda: call(root, "record_memory", **QUERY))

    assert [row["title"] for row in reply["rows"]] == ["Canonical"]
    assert units == [True, True], "the read did not send a next unit"
    names = {span["name"].split("@", 1)[0]: span for span in spans}
    assert names["store.read_beside"]["fields"]["served"] == 1


@pytest.mark.query_deadline
@pytest.mark.parametrize("finds_no_writer", ["the look after a unit", "the next try"])
def test_a_read_whose_units_keep_leaving_no_writer_answers_that_no_writer_was_ready(
        service, monkeypatch, finds_no_writer):
    """Defect: under the shipped Records deadline, which then also ends the read's units, a Records
    query whose every empty admission unit ran and left no writer answered for whichever wait that
    deadline ended: QUERY_TIMEOUT, whose repair asks for a narrower query, a busy coordinator or a
    store still opening. Its units also ran back to back on the store thread until that deadline."""
    from evermatter.collection_store import reader_gate

    root, server, manager = service.root, runtime._server(service.root), service.manager
    a_two_second_query_wall(monkeypatch)
    admit = manager.admit_snapshot_read

    def released_inside_the_slot(deadline):
        # Each try's own admission, inside its reader slot, finds the lease released again, as
        # when an idle release follows every unit at once.
        return None if reader_gate.current() is not None else admit(deadline)

    look = server._snapshot_writer_admitted

    def no_writer_inside_the_slot(**kwargs):
        # A look from inside the read's slot finds the lease released too, as its admission there does.
        return False if reader_gate.current() is not None else look(**kwargs)

    with monkeypatch.context() as no_writer, pytest.raises(OpError) as refused:
        units = counted_units(server, no_writer)
        if finds_no_writer == "the look after a unit":
            # Work on the store thread may reopen a retired writer, so retiring it cannot hold this.
            no_writer.setattr(server, "_snapshot_writer_admitted", lambda **look: False)
        else:
            no_writer.setattr(server, "_snapshot_writer_admitted", no_writer_inside_the_slot)
        no_writer.setattr(manager, "admit_snapshot_read", released_inside_the_slot)
        call(root, "record_memory", **QUERY)

    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert "no writer ready" in refused.value.message
    # A unit that a look made needless is withdrawn once; every other unit runs.
    assert sum(units) > 1 and units.count(False) <= 1, "the read did not keep sending units"
    # The pause before each next unit doubles from 5 ms up to 100 ms, so the two-second Records
    # deadline leaves room for about two dozen units.
    assert len(units) <= 30, "the read sent its units back to back"


def test_a_store_read_inside_a_command_leaves_the_commands_ownership_recheck(service, monkeypatch):
    """Defect: the attention review's store read reused and finished the command's ownership
    scope, so a later ownership read in the command failed and the command's release did not
    recheck the binding it read under."""
    import dataclasses

    from evermatter.collection_store import edit_back, ownership

    root = service.root
    findings, resolve = edit_back.attention_findings, ownership.resolve
    later, moved = [], []

    def findings_then_the_binding_moves(vault_root):
        found = findings(vault_root)
        try:
            later.append(ownership.current(vault_root).marker is not None)
        except OpError as error:
            later.append(error.code)
        moved.append(True)
        return found

    def resolve_after_the_read(*args, **kwargs):
        # A binding that changed once the store read was released: only the command's own
        # recheck sees it.
        proof = resolve(*args, **kwargs)
        return dataclasses.replace(proof, binding=(*proof.binding, "moved")) if moved else proof

    monkeypatch.setattr(edit_back, "attention_findings", findings_then_the_binding_moves)
    monkeypatch.setattr(ownership, "resolve", resolve_after_the_read)
    try:
        outcome = call(root, "review_memory", mode="attention",
                       categories=["collection_view_corrections"])
    except OpError as error:
        outcome = error.code

    assert later == [True], "an ownership read after the store read must still answer"
    assert outcome == "COLLECTION_STORE_UNAVAILABLE", "the command's release must recheck"


def test_a_store_read_in_its_slot_waits_for_the_lease_lock_no_longer_than_its_acceptance(
        service, monkeypatch):
    """Defect: a store read that holds a reader slot waits for the lease's lock, which a writer
    acquisition holds across a coordinator call, for its whole lifetime, so a few such reads keep
    every slot for one coordinator call."""
    manager, server = service.manager, runtime._server(service.root)
    held, done = threading.Event(), threading.Event()

    def acquire_across_a_slow_coordinator_call():
        with manager._lock:
            held.set()
            done.wait(10)

    def body():
        # The read has its slot and its snapshot; its release takes the lease's lock next.
        threading.Thread(target=acquire_across_a_slow_coordinator_call, daemon=True).start()
        assert held.wait(5)
        return "answered after the coordinator call"

    try:
        with monkeypatch.context() as short, request_scope(OWNER):
            short.setattr(manager, "_mutation_timeout_seconds", 0.5)
            outcome = server.read_beside(body, initial=None, progress=False, borrow=False)
    except OpError as error:
        outcome = error.code
    finally:
        done.set()

    assert outcome == "COLLECTION_STORE_BUSY"


@pytest.mark.parametrize("first_try", ["answers", "meets-a-new-commit"])
def test_a_read_that_the_governance_store_lock_outlasts_names_the_store_on_any_try(service, monkeypatch, first_try):
    """A lock on the governance store that outlasts the read answers `QUERY_BUSY`, naming that store, on the read's
    first try and on a try after a new commit moved it.

    Defect: on the try after a new commit, the read answered that the collection kept changing."""
    from evermatter import request_budget
    from evermatter.collection_store import connection
    from evermatter.governance import store as governance_store

    root, manager, server = service.root, service.manager, runtime._server(service.root)
    governance_store.open_connection(root).close()
    tries = []

    def body():
        tries.append(len(tries))
        if first_try == "meets-a-new-commit" and len(tries) == 1:
            raise connection.CommitMoved()
        with governance_store_locked(root, 3.0):
            governance_store.clear_legacy_policy_guard(root)
        return "answered"

    allowance = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=1.5))
    with monkeypatch.context() as short, request_scope(OWNER), request_budget.checking(allowance):
        short.setattr(manager, "_mutation_timeout_seconds", 0.5)
        with pytest.raises(OpError) as refused:
            server.read_beside(body, initial=None, progress=False, borrow=False)
    assert refused.value.code == "QUERY_BUSY" and "governance store" in str(refused.value), refused.value
    assert len(tries) == (2 if first_try == "meets-a-new-commit" else 1)


def test_a_store_read_that_outlasts_its_acceptance_still_takes_a_briefly_held_lease_lock(
        service, monkeypatch):
    """Defect: a bound at the acceptance deadline itself refuses every read whose own work outlasts
    that deadline whenever a short call holds the lease's lock at its release."""
    manager, server = service.manager, runtime._server(service.root)
    held = threading.Event()

    def a_short_call():
        with manager._lock:
            held.set()
            time.sleep(0.1)

    def body():
        time.sleep(0.6)  # the read's own work outlasts its acceptance deadline
        threading.Thread(target=a_short_call, daemon=True).start()
        assert held.wait(5)
        return "answered"

    with monkeypatch.context() as short, request_scope(OWNER):
        short.setattr(manager, "_mutation_timeout_seconds", 0.5)
        assert server.read_beside(body, initial=None, progress=False, borrow=False) == "answered"


def test_a_reader_waits_for_derivation_beside_a_request_and_never_beside_a_unit(service):
    """Only the store thread derives, at the start of a turn. A request ends into the next turn,
    but a unit can outlast a read's wait, so a wait for rows beside a unit could not end early
    (design D10)."""
    root, server = service.root, runtime._server(service.root)
    entered, release = threading.Event(), threading.Event()

    def occupy():
        entered.set()
        assert release.wait(30)

    _until(lambda: runtime.drains(root))
    with store_thread_held(server):
        assert runtime.drains(root)
    with ThreadPoolExecutor(max_workers=1) as worker:
        unit = worker.submit(server.call_store_unit, occupy, wake_maintenance=False)
        assert entered.wait(5)
        try:
            assert not runtime.drains(root)
        finally:
            release.set()
            unit.result(timeout=15)
    _until(lambda: runtime.drains(root))


def test_a_records_deadline_charges_row_visits_on_the_snapshot_route():
    """The allowance binds every Records read, not only one queued for the store thread (design D11)."""
    from evermatter.query_engine import runtime as query_runtime

    limit = query_runtime.PROFILES["records"]["max_row_visits"]
    records, other = query_runtime.Deadline(1000), query_runtime.Deadline(1000)
    records.records = True
    with query_runtime.deadline_scope(other):
        query_runtime.charge_queued_record_visits(limit + 1)  # a deadline that bounds no Records read charges nothing
    with query_runtime.deadline_scope(records):
        query_runtime.charge_queued_record_visits(limit)
        with pytest.raises(query_runtime.RecordVisitLimit):
            query_runtime.charge_queued_record_visits(1)


def test_a_queued_read_that_meets_the_held_coordinator_slot_gives_the_store_thread_back(service):
    """A read queued for the store thread never waits there for the sole passive coordinator slot, since every write
    queued behind it would wait too. Its coordinator sample refuses at once; a read on its caller's thread waits."""
    from evermatter import request_budget
    from evermatter.query_engine import runtime as query_runtime

    server, slot = runtime._server(service.root), writer_lease._PASSIVE_COORDINATOR_READ
    sampled = []

    def sample_the_lease_while_another_read_holds_the_slot():
        # Taken on the store thread, so the hold outlasts the sample however long the read waited in the queue.
        assert slot.acquire(timeout=5)
        freed = threading.Timer(2.0, slot.release)  # another read's coordinator call
        freed.start()
        started = time.monotonic()
        try:
            service.manager.client.status()
            sampled.append(("answered", time.monotonic() - started))
        except OpError as error:
            sampled.append((error.code, time.monotonic() - started))
        finally:
            freed.join()

    with request_scope(OWNER), query_runtime.deadline_scope(query_runtime.Deadline(5000)) as deadline, \
            request_budget.checking(deadline.queued_checkpoint()):
        server.call(sample_the_lease_while_another_read_holds_the_slot, wake_maintenance=False, read_only=True)
    code, seconds = sampled[0]
    assert code == "WRITER_COORDINATOR_UNAVAILABLE" and seconds < 0.5, sampled


def test_a_queued_read_that_meets_the_governance_store_lock_gives_the_store_thread_back(service):
    """A read queued for the store thread never waits there for another write's lock on the governance store, since
    every write queued behind it would wait too. It refuses at once, as at the coordinator slot."""
    from evermatter import request_budget
    from evermatter.governance import store as governance_store
    from evermatter.query_engine import runtime as query_runtime

    server = runtime._server(service.root)
    probed = []

    def check_the_policy_guard_while_a_write_holds_the_lock():
        # Taken on the store thread, so the lock outlasts the check however long the read waited in the queue.
        with governance_store_locked(service.root, 2.0):
            started = time.monotonic()
            try:
                governance_store.clear_legacy_policy_guard(service.root)
                probed.append(("answered", time.monotonic() - started))
            except governance_store.GovernanceStoreBusy:
                probed.append(("refused", time.monotonic() - started))

    governance_store.open_connection(service.root).close()
    with request_scope(OWNER), query_runtime.deadline_scope(query_runtime.Deadline(5000)) as deadline, \
            request_budget.checking(deadline.queued_checkpoint()):
        server.call(check_the_policy_guard_while_a_write_holds_the_lock, wake_maintenance=False, read_only=True)
    outcome, seconds = probed[0]
    assert outcome == "refused" and seconds < 0.5, probed


def test_a_restricted_read_that_an_interim_exit_queues_never_waits_on_the_store_thread_for_the_coordinator_slot(
        service, monkeypatch):
    """A restricted query reruns by the ordinary release path on its own snapshot. When an interim exit of that rerun
    queues it, the store thread runs it under an allowance that waits for no coordinator slot, as every queued read
    does, and the read still answers the guest's page."""
    from test_collection_field_admission import GUEST
    from test_records_read_routes_agree import a_rule_that_withholds_one_row

    from evermatter import request_budget

    root, server = service.root, runtime._server(service.root)
    a_rule_that_withholds_one_row(root)
    send = server.call
    carried = []

    def queued(work, **options):
        if options.get("read_only") and "_execution" not in options:
            carried.append(request_budget.current_checkpoint())
        return send(work, **options)

    a_session_part_unproven_on_the_rerun(monkeypatch)
    monkeypatch.setattr(server, "call", queued)
    answer, spans = with_spans(lambda: read_as(root, GUEST, QUERY))
    names = {span["name"].split("@", 1)[0] for span in spans}
    assert {"store.read_inside.restricted_release", "store.read_exit.release_policy_unproven"} <= names, names
    assert answer["rows"] and "Private row" not in {row["title"] for row in answer["rows"]}, answer
    (check,) = carried
    assert check.queued and not check.wait_for_coordinator_slot, vars(check)


def a_session_part_unproven_on_the_rerun(monkeypatch):
    """The caller's rerun of a restricted read meets a session part that no fixed value names, as a delegated session
    with more grants than a stamp holds does, so the rerun queues (`release_policy_unproven`, task 4.7). The first try
    proves its stamp, and the queued read on the store thread loads the whole policy and never asks."""
    from evermatter.collection_store import connection
    from evermatter.governance import policy

    caller, inside = threading.get_ident(), threading.Event()
    note_read_inside, stamp = connection.note_read_inside, policy.disclosure_authority_stamp

    def rerun_noted(reason):
        inside.set()
        note_read_inside(reason)

    def unproven_on_the_rerun(*args, **options):
        if options.get("session_unproven") and inside.is_set() and threading.get_ident() == caller:
            raise policy.SessionReleaseUnproven()
        return stamp(*args, **options)

    monkeypatch.setattr(connection, "note_read_inside", rerun_noted)
    monkeypatch.setattr(policy, "disclosure_authority_stamp", unproven_on_the_rerun)


def probe_first_in_the_queued_read(server, monkeypatch, probe):
    """Run ``probe`` on the store thread at the start of the first read that queues there, under that read's allowance."""
    send, probed = server.call, []

    def queued(work, **options):
        if not options.get("read_only") or "_execution" in options or probed:
            return send(work, **options)
        probed.append(True)

        def probe_then_read():
            probe()
            return work()

        return send(probe_then_read, **options)

    monkeypatch.setattr(server, "call", queued)


def test_a_restricted_records_read_of_a_collection_off_the_route_never_holds_the_store_thread_at_the_governance_store_lock(
        typed_v1, service, monkeypatch):
    """A Records read that the snapshot cannot serve runs as an ordinary query on the store thread. There it never
    waits for another write's lock on the governance store, since every write queued behind it would wait too: its
    governance read refuses at once."""
    from evermatter.governance import store as governance_store

    root, server = service.root, runtime._server(service.root)
    governance_store.open_connection(root).close()
    probed = []

    def check_the_policy_guard_while_a_write_holds_the_lock():
        with governance_store_locked(root, 2.0):
            started = time.monotonic()
            try:
                governance_store.clear_legacy_policy_guard(root)
                probed.append(("answered", time.monotonic() - started))
            except governance_store.GovernanceStoreBusy:
                probed.append(("refused", time.monotonic() - started))

    probe_first_in_the_queued_read(server, monkeypatch, check_the_policy_guard_while_a_write_holds_the_lock)
    reply, spans = with_spans(lambda: guest_query(root))
    assert "store.read_exit.collection_not_served" in {span["name"].split("@", 1)[0] for span in spans}
    outcome, seconds = probed[0]
    assert outcome == "refused" and seconds < 0.5, probed
    assert [row["title"] for row in reply["rows"]] == ["Canonical"]


def test_a_restricted_records_read_of_a_collection_off_the_route_never_holds_the_store_thread_at_the_coordinator_slot(
        typed_v1, service, monkeypatch):
    """A Records read that the snapshot cannot serve runs as an ordinary query on the store thread. There its
    coordinator sample takes the sole passive slot without waiting for it, so a coordinator that has stalled another
    read's sample never holds the thread: the sample refuses at once."""
    root, server = service.root, runtime._server(service.root)
    client, slot = service.manager.client, writer_lease._PASSIVE_COORDINATOR_READ
    stalled, read_json = threading.Event(), client._read_json

    def the_coordinator_answers_slowly(request):
        if stalled.is_set():
            time.sleep(2.0)
        return read_json(request)

    sampled = []

    def sample_the_lease_while_the_coordinator_stalls_another_sample():
        assert slot.acquire(timeout=5)  # the stalled sample of another read
        stalled.set()
        started = time.monotonic()
        try:
            client.status()
            sampled.append(("answered", time.monotonic() - started))
        except OpError as error:
            sampled.append((error.code, time.monotonic() - started))
        finally:
            stalled.clear()
            slot.release()

    monkeypatch.setattr(client, "_read_json", the_coordinator_answers_slowly)
    probe_first_in_the_queued_read(server, monkeypatch, sample_the_lease_while_the_coordinator_stalls_another_sample)
    reply, spans = with_spans(lambda: guest_query(root))
    assert "store.read_exit.collection_not_served" in {span["name"].split("@", 1)[0] for span in spans}
    code, seconds = sampled[0]
    assert code == "WRITER_COORDINATOR_UNAVAILABLE" and seconds < 0.5, sampled
    assert [row["title"] for row in reply["rows"]] == ["Canonical"]


def test_a_restricted_records_read_of_a_collection_off_the_route_never_waits_for_a_reader_that_the_governance_store_lock_keeps_out(
        typed_v1, service, monkeypatch):
    """A reader on its own thread waits, within its deadline, for another write's lock on the governance store. It waits
    outside the store's identity guard, which every reader of the store takes, so a Records read queued for the store
    thread never waits behind that reader: its own governance read refuses at once at the lock."""
    from evermatter import request_budget
    from evermatter.governance import store as governance_store

    root, server = service.root, runtime._server(service.root)
    governance_store.open_connection(root).close()
    reading, waited, probed = threading.Event(), [], []

    def read_the_policy_guard_within_a_deadline():
        started = time.monotonic()
        with request_budget.checking(request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=5.0))):
            reading.set()
            governance_store.clear_legacy_policy_guard(root)
        waited.append(time.monotonic() - started)

    def check_the_policy_guard_while_another_reader_waits_for_the_lock():
        with governance_store_locked(root, 2.0):
            reader = threading.Thread(target=read_the_policy_guard_within_a_deadline)
            reader.start()
            assert reading.wait(5)
            time.sleep(0.3)  # the reader now waits for the lock
            started = time.monotonic()
            try:
                governance_store.clear_legacy_policy_guard(root)
                probed.append(("answered", time.monotonic() - started))
            except governance_store.GovernanceStoreBusy:
                probed.append(("refused", time.monotonic() - started))
        reader.join()

    probe_first_in_the_queued_read(server, monkeypatch, check_the_policy_guard_while_another_reader_waits_for_the_lock)
    reply, spans = with_spans(lambda: guest_query(root))
    assert "store.read_exit.collection_not_served" in {span["name"].split("@", 1)[0] for span in spans}
    outcome, seconds = probed[0]
    assert outcome == "refused" and seconds < 0.5, probed
    assert waited and waited[0] > 1.0, waited  # the reader waited for the lock, and read once it ended
    assert [row["title"] for row in reply["rows"]] == ["Canonical"]


def test_a_restricted_records_read_of_a_collection_off_the_route_leaves_at_the_queue_bound_with_the_queues_answer(
        typed_v1, service, monkeypatch):
    """A Records read that the snapshot cannot serve waits for the store thread only until the queue's bound, as any
    unchecked read does. A caller that the store thread has not answered by then leaves with the queue's busy answer,
    never with a query timeout, which would tell it to narrow a query that only waited."""
    from evermatter import request_budget

    root, server = service.root, runtime._server(service.root)
    leave = threading.Event()
    probe_first_in_the_queued_read(server, monkeypatch, lambda: leave.wait(10))

    def query():
        try:
            return guest_query(root)
        except OpError as error:
            return {"refused": error.code, "message": str(error)}

    token = request_budget.set_current(request_budget.RequestBudget(
        seconds=request_budget.DELIVERY_RESERVE_SECONDS + 3.0))
    started = time.monotonic()
    try:
        reply, spans = with_spans(query)
        waited = time.monotonic() - started
    finally:
        request_budget.reset_current(token)
        leave.set()
    assert "store.read_exit.collection_not_served" in {span["name"].split("@", 1)[0] for span in spans}
    assert reply.get("refused") == "COLLECTION_STORE_BUSY", reply
    assert "did not finish this read within its completion deadline" in reply["message"], reply
    assert waited < 8.0, waited  # the caller left at the bound, while the store thread still ran the read


def test_a_restricted_records_read_whose_rerun_queues_to_prove_the_release_policy_waits_for_the_store_thread(
        service, monkeypatch, _query_deadline_off_the_runner_clock):
    """A guest's Records read under a release rule reruns on the ordinary release path, and that rerun queues when it
    cannot prove the session's part of the policy's stamp. While a job holds the store thread past the Records wall,
    the read waits in the queue and answers with the rows that the rule releases, as any queued Records read does.

    Defect: the rerun queued under the Records wall that started before it, so the read answered `QUERY_TIMEOUT`."""
    from test_collection_field_admission import GUEST
    from test_records_read_routes_agree import a_rule_that_withholds_one_row

    from evermatter.query_engine import runtime as query_runtime

    root, server = service.root, runtime._server(service.root)
    a_rule_that_withholds_one_row(root)
    a_session_part_unproven_on_the_rerun(monkeypatch)
    # The test suite extends every query profile. Exercise the service's own Records deadline here.
    monkeypatch.setitem(query_runtime.PROFILES, "records", _query_deadline_off_the_runner_clock["records"])
    a_two_second_query_wall(monkeypatch)
    with store_thread_held(server) as (_holder, release):
        threading.Timer(query_runtime.wall_backstop_ms() / 1000 + 1, release.set).start()
        reply, spans = with_spans(lambda: read_as(root, GUEST, QUERY))

    names = {span["name"].split("@", 1)[0] for span in spans}
    assert {"store.read_inside.restricted_release", "store.read_exit.release_policy_unproven"} <= names, names
    assert [row["title"] for row in reply["rows"]] == ["Canonical"], reply


@pytest.mark.parametrize("fits", [True, False], ids=["allowance-fits", "allowance-one-short"])
def test_a_read_whose_release_differs_by_row_ends_with_its_page_or_the_allowance_on_a_large_collection(
        service, monkeypatch, fits):
    """Task 2.7: the row-visit allowance binds a restricted read on the snapshot route as it binds the queue's. A
    guest read of a large collection, one row of which a rule withholds, pays one visit for each row (design D11):
    with an allowance of one visit per row it returns its page, and one row short it ends at the allowance with
    `QUERY_COST_LIMIT`, never by running out its Records deadline. The allowance stands in for the profile's own,
    so the collection stays small enough to seed quickly.

    Defect: the read paid for each row two to five times, and an allowance that fits the collection refused it."""
    from test_collection_field_admission import GUEST
    from test_query_engine_analytics import seed
    from test_records_read_routes_agree import a_rule_that_withholds_one_row

    from evermatter.collection_store import preview
    from evermatter.query_engine import runtime as query_runtime

    root, server = service.root, runtime._server(service.root)
    a_rule_that_withholds_one_row(root)

    def seed_rows():
        # Earlier imports stand in for 1,998 more rows, written as canonical typed rows (`seed`).
        with service.manager.mutation_guard(root), preview.source_metadata_phase(root).source_metadata():
            writer = preview.bound_writer(root)
            seed(writer, ({"title": f"Row {number}"} for number in range(1998)))
            return writer.connection.execute("SELECT COUNT(*) FROM items WHERE collection_id=?", (CID,)).fetchone()[0]

    with request_scope(OWNER):
        rows = server.call(seed_rows, wake_maintenance=False)
    assert rows == 2000
    allowance = rows if fits else rows - 1
    monkeypatch.setitem(query_runtime.PROFILES, "records",
                        {**query_runtime.PROFILES["records"], "max_row_visits": allowance})
    charged = []
    charge = query_runtime.Deadline.charge_record_visits
    monkeypatch.setattr(query_runtime.Deadline, "charge_record_visits",
                        lambda deadline, count, limit: (charged.append(count), charge(deadline, count, limit))[1])

    def read():
        try:
            return read_as(root, GUEST, QUERY)
        except OpError as error:
            return error

    started = time.monotonic()
    answer, spans = with_spans(read)
    elapsed = time.monotonic() - started
    names = {span["name"].split("@", 1)[0] for span in spans}
    assert "store.read_inside.restricted_release" in names and "store.call" not in names
    if fits:
        assert sum(charged) == rows, f"each row is charged once: {charged}"
        assert not isinstance(answer, OpError), answer
        assert len(answer["rows"]) == QUERY["limit"]
        assert "Private row" not in [row["title"] for row in answer["rows"]]
    else:
        assert isinstance(answer, OpError) and answer.code == "QUERY_COST_LIMIT", answer
        assert elapsed < 2 * query_runtime.wall_backstop_ms() / 1000, "the read outlasted its Records deadline"


@pytest.mark.parametrize("fits", [True, False], ids=["allowance-fits", "allowance-one-short"])
def test_an_owner_read_under_an_access_exclusion_pays_once_for_each_summary_row(service, monkeypatch, fits):
    """Task 2.4: the summary release counts and charges the collection's rows, and admission reuses that count. The
    owner pays one visit per row, as on the queue, and an allowance one row short still refuses."""
    from test_query_engine_analytics import seed

    from evermatter import access
    from evermatter.collection_store import preview
    from evermatter.query_engine import runtime as query_runtime

    root, server = service.root, runtime._server(service.root)

    def seed_rows():
        with service.manager.mutation_guard(root), preview.source_metadata_phase(root).source_metadata():
            writer = preview.bound_writer(root)
            seed(writer, ({"title": f"Row {number}"} for number in range(1999)))
            return writer.connection.execute("SELECT COUNT(*) FROM items WHERE collection_id=?", (CID,)).fetchone()[0]

    with request_scope(OWNER):
        rows = server.call(seed_rows, wake_maintenance=False)
    access.access_config_path(root).write_text("excluded: ['Unrelated/**']\n", encoding="utf-8")
    allowance = rows if fits else rows - 1
    monkeypatch.setitem(query_runtime.PROFILES, "records",
                        {**query_runtime.PROFILES["records"], "max_row_visits": allowance})
    charged = []
    charge = query_runtime.Deadline.charge_record_visits
    monkeypatch.setattr(query_runtime.Deadline, "charge_record_visits",
                        lambda deadline, count, limit: (charged.append(count), charge(deadline, count, limit))[1])

    def read():
        try:
            return call(root, "record_memory", **QUERY)
        except OpError as error:
            return error

    answer, spans = with_spans(read)
    names = {span["name"].split("@", 1)[0] for span in spans}
    assert "store.read_inside.restricted_release" in names and "store.call" not in names
    if fits:
        assert sum(charged) == rows, "each row is charged once"
        assert not isinstance(answer, OpError), answer
        assert len(answer["rows"]) == QUERY["limit"]
    else:
        assert isinstance(answer, OpError) and answer.code == "QUERY_COST_LIMIT", answer


def test_attention_findings_answer_while_the_store_thread_is_held(service, monkeypatch):
    """The queue answered "unknown" once its wait ended; a held thread is not a store that cannot answer."""
    from evermatter.collection_store import edit_back

    root, server = service.root, runtime._server(service.root)
    flushed = []
    with monkeypatch.context() as short, store_thread_held(server) as (holder, _release):
        short.setattr(service.manager, "_mutation_timeout_seconds", 0.25)
        flush = threading.Thread(target=lambda: flushed.append(runtime.flush_for_export(root, timeout=20)))
        flush.start()
        _until(lambda: service.manager._store_handoff)
        with request_scope(OWNER):
            assert edit_back.attention_findings(root) == ([], None)
        assert not holder.done() and flush.is_alive()
    flush.join(20)
    assert flushed and flushed[0]


def test_a_planning_query_spends_its_read_allowance_waiting_for_a_disclosure_receipt(service, monkeypatch):
    from test_records_read_routes_agree import PLAN, a_plan_with_an_item

    from evermatter.governance import egress, receipts
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    a_plan_with_an_item(root)
    # The test suite extends every query profile. Exercise the service's normal allowance here.
    monkeypatch.setitem(query_runtime.PROFILES["records"], "timeout_ms", 1000)
    a_two_second_query_wall(monkeypatch)
    emit = egress.emit_boundary_receipt

    def audit_a_redaction(collector, **options):
        if options.get("admit") is not None:
            collector.credential_redactions += 1
        return emit(collector, **options)

    monkeypatch.setattr(egress, "emit_boundary_receipt", audit_a_redaction)
    with ThreadPoolExecutor(max_workers=1) as pool, receipts._receipt_lock(root):
        reading = pool.submit(call, root, "plan_memory", action="query", collection=PLAN)
        with pytest.raises(OpError) as refused:
            reading.result(timeout=5)

    assert refused.value.code == "QUERY_TIMEOUT"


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


def test_a_lease_move_during_release_retries_at_a_fresh_snapshot(service, monkeypatch):
    from evermatter import request_budget

    root, manager, server = service.root, service.manager, runtime._server(service.root)
    admit, snapshot_lease = server.runtime._admit, manager.admit_snapshot_read
    caller, attempts = threading.get_ident(), []

    def move_once(token, *, reads=False):
        admit(token, reads=reads)
        check = request_budget.store_read_checkpoint()
        if threading.get_ident() == caller and True not in attempts and check and check.wait_for_store_read_slot:
            with manager._lock:
                manager._store_handoff = manager._store_lease_moving = True

    def allow_fresh_snapshot(deadline):
        with manager._lock:
            attempts.append(manager._store_lease_moving)
            if manager._store_lease_moving:
                manager._store_handoff = manager._store_lease_moving = False
        return snapshot_lease(deadline)

    monkeypatch.setattr(server.runtime, "_admit", move_once)
    monkeypatch.setattr(manager, "admit_snapshot_read", allow_fresh_snapshot)
    try:
        reply = call(root, "record_memory", **QUERY)
    finally:
        with manager._lock:
            manager._store_handoff = manager._store_lease_moving = False
    assert [row["title"] for row in reply["rows"]] == ["Canonical"]
    assert not attempts[0] and attempts.count(True) == 1


def test_a_move_of_the_lease_during_a_read_answers_retryable_busy(service, monkeypatch):
    """The read decided, then the lease began to move: the owner is told to repeat the read, not that ownership failed."""
    from evermatter import request_budget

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


@pytest.mark.parametrize("arguments", [
    pytest.param(dict(action="describe"), id="a read that routing proved"),
    pytest.param(dict(action="find_title", title="Canonical"), id="a title lookup, which has no routing proof"),
])
def test_a_move_of_the_lease_during_a_read_that_lists_no_rows_answers_retryable_busy(service, monkeypatch, arguments):
    """A read on its own reader holds no checkout, so only its release check can see that the lease moved."""
    root, manager, server = service.root, service.manager, runtime._server(service.root)
    admit = server.runtime._admit

    def admit_then_move(token, *, reads=False):
        admit(token, reads=reads)
        with manager._lock:
            manager._store_handoff = manager._store_lease_moving = True

    try:
        # Patched for this read only: the store thread admits on its own, and an unconditional move
        # left in place after the flags clear would set them again before teardown's close.
        with monkeypatch.context() as moving:
            moving.setattr(server.runtime, "_admit", admit_then_move)
            with pytest.raises(OpError) as refused:
                call(root, "record_memory", **arguments)
    finally:
        with manager._lock:
            manager._store_handoff = manager._store_lease_moving = False
    assert refused.value.code == "COLLECTION_STORE_BUSY"
    assert refused.value.details["status"] == "retryable" and refused.value.details["committed"] is False


def test_a_read_that_reruns_beside_the_store_spends_one_row_visit_allowance(service, monkeypatch):
    """A packed read that keeps failing falls back to the whole-collection read: both attempts charge one allowance."""
    from evermatter.query_engine import packed
    from evermatter.query_engine import runtime as query_runtime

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


def a_client(surface):
    """An owner principal that reaches the store through one surface, and the key that the store counts it under.

    The store counts a client by issuer family, audience and client binding, so each surface is one client.
    """
    from evermatter.collection_store import reader_gate
    from evermatter.governance.principal import owner_principal

    who = owner_principal(surface=surface)
    with request_scope(who):
        return who, reader_gate.request_client()


def read_as(root, who, query=QUERY):
    """The owner's Records query as ``who`` (``call`` binds the stdio owner itself)."""
    command = next(command for command in commands.product_commands_for("mcp") if command.name == "record_memory")
    with request_scope(who):
        return writer_lease.invoke_command(command, root, **query)


def guest_query(root):
    """The guest's Records query: its release can withhold a row, so a query of a collection off the route takes the
    Records queue branch, where the store thread runs it as an ordinary query."""
    from test_collection_field_admission import GUEST

    return read_as(root, GUEST, QUERY)


@contextmanager
def store_read_slots_held(root, keys):
    """Hold one store-read slot per client key, as a read in flight does, until the block ends."""
    from evermatter.collection_store import connection, reader_gate

    gate = reader_gate.gate_for(connection.store_path(root))
    with ExitStack() as held:
        for key in keys:
            slot = gate.take_store_read(client=key, until=time.monotonic() + 5)
            assert slot is not None, "the gate had no free slot to hold"
            held.enter_context(slot)
        yield gate


def test_a_save_by_title_never_waits_behind_its_own_clients_reads(service):
    """Defect: a save that names its collection by title took a store-read slot for the title's
    lookup, so it waited behind a read of its own client and was refused as a busy read."""
    from test_records_read_routes_agree import a_collection_with_a_link

    root = service.root
    a_collection_with_a_link(root)
    who, key = a_client("mcp")
    save = dict(action="append", collection="Linked", why="a save by title",
                item={"title": "Second"})
    with store_read_slots_held(root, [key]):
        reply = read_as(root, who, save)

    assert reply["outcome"] == "committed"


@pytest.mark.parametrize("when", ["before-admission", "during-slot-admission"])
def test_a_read_waiting_for_a_lease_move_leaves_the_reader_slot_free(service, monkeypatch, when):
    from contextlib import contextmanager

    root, manager = service.root, service.manager
    server = runtime._server(root)
    waiting, slot_entered, release_slot = (threading.Event() for _ in range(3))
    admit, read_slot = manager.admit_snapshot_read, server._read_slot

    def wait_for_lease(deadline):
        if manager._store_lease_moving and deadline > time.monotonic():
            waiting.set()
        return admit(deadline)

    @contextmanager
    def pause_at_slot(*args, **kwargs):
        with read_slot(*args, **kwargs):
            if not slot_entered.is_set():
                slot_entered.set()
                assert release_slot.wait(5)
            yield

    def move_lease():
        with manager._store_condition:
            manager._store_handoff = manager._store_lease_moving = True

    monkeypatch.setattr(manager, "admit_snapshot_read", wait_for_lease)
    if when == "during-slot-admission":
        monkeypatch.setattr(server, "_read_slot", pause_at_slot)
    with ThreadPoolExecutor(max_workers=1) as pool, store_read_slots_held(root, [a_client("cli")[1]]) as gate:
        if when == "before-admission":
            move_lease()
        answer = pool.submit(call, root, "record_memory", **QUERY)
        try:
            if when == "during-slot-admission":
                assert slot_entered.wait(2)
                move_lease()
                release_slot.set()
            assert waiting.wait(2)
            probe = gate.take_store_read(client=a_client("rest")[1], until=time.monotonic() + 0.1)
            assert probe is not None
            probe.release()
        finally:
            release_slot.set()
            with manager._store_condition:
                manager._store_handoff = manager._store_lease_moving = False
                manager._store_condition.notify_all()
        assert [row["title"] for row in answer.result(timeout=3)["rows"]] == ["Canonical"]


def test_a_read_with_no_free_slot_waits_then_answers_query_busy_and_never_queues(service, monkeypatch):
    """Two clients fill the store-read slots: a third owner read waits within its deadline, then is told to retry."""
    root = service.root
    third, _ = a_client("rest")
    token = call_spans.MCP_CALL_TOKEN.set("reads-gate-busy")
    try:
        with monkeypatch.context() as short, store_read_slots_held(
                root, [a_client("mcp")[1], a_client("cli")[1]]):
            short.setattr(service.manager, "_mutation_timeout_seconds", 0.5)
            started = time.monotonic()
            with pytest.raises(OpError) as refused:
                read_as(root, third)
            waited = time.monotonic() - started
    finally:
        spans = call_spans.pop_call_spans("reads-gate-busy")
        call_spans.MCP_CALL_TOKEN.reset(token)
    assert refused.value.code == "QUERY_BUSY" and refused.value.details["status"] == "retryable"
    assert refused.value.details["committed"] is False
    assert 0.4 <= waited < 3, "the read waits for a slot up to its acceptance deadline"
    names = {span["name"].split("@", 1)[0] for span in spans}
    assert "store.reader_wait" in names and names.isdisjoint({"store.call", "store.queue_wait"})


def test_a_read_whose_unit_opened_a_writer_and_found_every_slot_held_answers_query_busy(
        service, monkeypatch):
    """Defect: a read whose own admission unit opened a writer, then waited out its deadline for a
    reader slot, answered that no writer was ready. The writer was ready and the reader gate was
    full, which `QUERY_BUSY` names with its retry."""
    root, server = service.root, runtime._server(service.root)
    # No maintenance tick, views pass or row derivation opens a writer, so the read sends a unit.
    monkeypatch.setattr(server, "_tick_may_start", lambda name, now: False)
    monkeypatch.setattr(server, "_views_tick", lambda: 3600.0)
    monkeypatch.setattr(server, "_derive_owed", lambda: None)
    _until(lambda: not server._maintenance_running)
    leave_no_writer(server, "idle_release")
    monkeypatch.setattr(service.manager, "_mutation_timeout_seconds", 1.0)
    send_unit, units = server._open_snapshot_writer, []
    (third, _), others = a_client("rest"), [a_client("mcp")[1], a_client("cli")[1]]
    with ExitStack() as gate:

        def fill_the_gate_then_send(until, *, withdraw):
            # The read gave its slot back to wait for its unit. Two other clients take every slot.
            if not units:
                gate.enter_context(store_read_slots_held(root, others))
            units.append(send_unit(until, withdraw=withdraw))
            return units[-1]

        monkeypatch.setattr(server, "_open_snapshot_writer", fill_the_gate_then_send)
        with pytest.raises(OpError) as refused:
            read_as(root, third)

    assert units == [True], "the read's own unit did not open the writer"
    assert refused.value.code == "QUERY_BUSY" and refused.value.details["status"] == "retryable"


def test_an_available_slot_cannot_admit_a_reader_after_its_deadline():
    from evermatter.collection_store import reader_gate

    gate = reader_gate.ReaderGate(slots=1, reserve=0)
    assert gate.take_store_read(client=None, until=time.monotonic() - 1) is None
    slot = gate.take_store_read(client=None, until=time.monotonic() + 1)
    assert slot is not None
    slot.release()


def test_one_client_that_fans_out_cannot_take_the_slot_another_client_needs(service):
    """A client holds at most half the slots: its second read waits while another client's read answers."""
    root = service.root
    (client_a, key_a), (client_b, _) = a_client("mcp"), a_client("cli")
    with ThreadPoolExecutor(max_workers=1) as pool, store_read_slots_held(root, [key_a]):
        fanned = pool.submit(read_as, root, client_a)
        time.sleep(0.3)
        assert not fanned.done(), "a second slot went to the client that already holds its share"
        assert read_as(root, client_b)["rows"], "another client's read is answered from the free slot"
    assert fanned.result(timeout=15)["rows"], "the fanned-out read takes the slot its client's first read freed"


def test_store_reads_that_fill_their_slots_leave_a_reader_for_recall(service):
    """The reserve is for the short internal readers: a full set of store reads never refuses one."""
    from evermatter.collection_store import connection
    from evermatter.query_engine import runtime as query_runtime

    root, store = service.root, connection.store_path(service.root)
    with store_read_slots_held(root, [a_client("mcp")[1], a_client("cli")[1]]):
        with query_runtime.read_session(root, store) as recall:
            assert recall is not None, "recall took the reserve slot"
            with pytest.raises(query_runtime.QueryError) as full, query_runtime.query_snapshot(
                    store, limits=query_runtime.QueryLimits()):
                pass
            assert full.value.code == "QUERY_BUSY", "the reserve is one reader, and it is taken"


def test_a_reader_opened_inside_a_store_read_reuses_its_slot_when_the_gate_is_full(service, monkeypatch):
    """A full gate cannot deadlock: nested opens are charged to the outer read's slot, never a second one."""
    from evermatter.collection_store import connection, reader_gate
    from evermatter.query_engine import runtime as query_runtime

    root, server = service.root, runtime._server(service.root)
    store, inside = connection.store_path(root), []
    store_ids = server._store_ids

    def open_nested(snapshot):
        slot = reader_gate.current()
        assert slot is not None and slot.store_read
        # The other client holds the second slot, and this thread takes the reserve: the gate is full.
        with reader_gate.gate_for(store).take_reserve() as _reserve:
            assert reader_gate.gate_for(store).take_reserve() is None, "the gate is full"
            with query_runtime.read_session(root, store):
                inside.append(reader_gate.current() is slot)
        return store_ids(snapshot)

    monkeypatch.setattr(server, "_store_ids", open_nested)
    with store_read_slots_held(root, [a_client("cli")[1]]):
        reply = call(root, "record_memory", **QUERY)
    assert reply["rows"] and inside == [True]


@contextmanager
def saves_before_each_nested_open(root, count, *, collection=None):
    """Land ``count`` saves, one before each query session that a read opens beside its own reader (design D6).

    The saves go to ``collection``, the linked collection that the cases read by default.
    """
    from test_records_read_routes_agree import LINKED

    from evermatter.query_engine import runtime as query_runtime

    opened, landed, numbers = query_runtime.read_session, [], itertools.count(1)

    @contextmanager
    def session_after_a_save(*args, **kwargs):
        if len(landed) < count:
            with ThreadPoolExecutor(max_workers=1) as writer:
                landed.append(writer.submit(
                    call, root, "record_memory", action="append", collection=collection or LINKED,
                    item={"title": f"Landed {next(numbers)}"}, why="a commit between two opens").result(timeout=15))
        with opened(*args, **kwargs) as session:
            yield session

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(query_runtime, "read_session", session_after_a_save)
        yield landed


@contextmanager
def commit_moves_seen(monkeypatch):
    """The reads that ``session_at_pin`` refused as ``CommitMoved``, counted, with the refusal passed on unchanged."""
    from evermatter.collection_store import connection

    real, moves = connection.session_at_pin, []

    @contextmanager
    def watched(*args, **kwargs):
        try:
            with real(*args, **kwargs) as session:
                yield session
        except connection.CommitMoved:
            moves.append(1)
            raise

    monkeypatch.setattr(connection, "session_at_pin", watched)
    yield moves


def test_a_query_session_opened_beside_the_pinned_reader_reads_the_pinned_commit(service):
    """A save lands between a read's pin and its query session: the read answers at one commit, never a mix.

    Link projection runs the ordinary release beside the pinned reader and opens its own query session for the
    rows, so before this check the rows came from the later commit and the pages and release from the pin.
    """
    from test_records_read_routes_agree import LINKED, a_collection_with_a_link, normalised

    root = service.root
    a_collection_with_a_link(root)
    query = dict(action="query", collection=LINKED, columns=["title", "related"])
    with saves_before_each_nested_open(root, 1) as landed:
        reply = call(root, "record_memory", **query)
    assert len(landed) == 1
    assert normalised(reply) == normalised(call(root, "record_memory", **query))
    assert "Landed 1" in str(reply)


def test_saves_into_another_collection_never_refuse_a_read(service):
    """A save lands before every query session a read opens, each into a collection the read does not touch.

    The commit counter moves each time, but the rows the read reads do not, so the read answers on its first try.
    A comparison of the vault's commit counter would read again, and refuse once a second save landed.
    """
    from test_records_read_routes_agree import LINKED, a_collection_with_a_link

    root = service.root
    a_collection_with_a_link(root)
    query = dict(action="query", collection=LINKED, columns=["title", "related"])
    with saves_before_each_nested_open(root, 5, collection=CID) as landed:
        reply = call(root, "record_memory", **query)
    assert landed, "the saves did not land inside the read"
    assert "Lead" in str(reply)


def test_a_read_reads_again_after_every_commit_on_its_collection_until_one_holds(service):
    """Saves into the read's own collection land before three query sessions in a row; the fourth try answers.

    A read gives up only when its deadline ends, so two moves in a row refuse nothing.
    """
    from test_records_read_routes_agree import LINKED, a_collection_with_a_link

    root = service.root
    a_collection_with_a_link(root)
    query = dict(action="query", collection=LINKED, columns=["title", "related"])
    with saves_before_each_nested_open(root, 3) as landed:
        reply = call(root, "record_memory", **query)
    assert len(landed) == 3
    assert "Landed 3" in str(reply)


def test_a_collection_that_changes_until_the_deadline_ends_the_read_as_release_changed(service, monkeypatch):
    from test_records_read_routes_agree import LINKED, a_collection_with_a_link

    from evermatter import request_budget

    root = service.root
    a_collection_with_a_link(root)
    query = dict(action="query", collection=LINKED, columns=["title", "related"])
    monkeypatch.setenv(request_budget.BUDGET_ENV_VAR, "2")
    started = time.monotonic()
    with saves_before_each_nested_open(root, 10_000) as landed, pytest.raises(OpError) as refused:
        call(root, "record_memory", **query)
    assert len(landed) > 2, "the read gave up before its deadline"
    assert time.monotonic() - started > 1, "the read gave up before its deadline"
    assert refused.value.code == "QUERY_RELEASE_CHANGED", refused.value.message
    assert refused.value.details == {"status": "retryable", "committed": False}


def test_reads_of_a_collection_that_keeps_changing_hold_no_slot_between_their_tries(service, monkeypatch):
    """Two clients reread a collection that is written without pause; a third client's read of another one answers.

    Each client holds one of the two slots while its read tries, so a slot held through the pauses would leave the
    third read waiting until its acceptance deadline, and refused `QUERY_BUSY`.
    """
    from test_records_read_routes_agree import LINKED, a_collection_with_a_link

    from evermatter import request_budget

    root = service.root
    a_collection_with_a_link(root)
    (first, _), (second, _), (third, _) = a_client("mcp"), a_client("cli"), a_client("rest")
    # The filter keeps the row that holds the link on the page, however many rows the writes add.
    changing = dict(action="query", collection=LINKED, columns=["title", "related"],
                    filters=[{"column": "title", "op": "eq", "value": "Lead"}])
    # The short acceptance deadline ends with the reads: the fixture's teardown needs the default one to hand off.
    with monkeypatch.context() as short:
        short.setenv(request_budget.BUDGET_ENV_VAR, "4")
        short.setattr(service.manager, "_mutation_timeout_seconds", 1.0)
        with ThreadPoolExecutor(max_workers=2) as pool, saves_before_each_nested_open(root, 10_000) as landed:
            rereading = [pool.submit(read_as, root, who, changing) for who in (first, second)]
            _until(lambda: len(landed) >= 2)
            answered = read_as(root, third)
            outcomes = []
            for future in rereading:
                with pytest.raises(OpError) as refused:
                    future.result(timeout=30)
                outcomes.append(refused.value.code)
    assert answered["rows"], "the read of another collection answers while two reads reread"
    assert outcomes == ["QUERY_RELEASE_CHANGED"] * 2, "a read that its lifetime ends answers one thing"


def test_a_read_that_finds_no_slot_for_its_next_try_ends_at_its_lifetime(service, monkeypatch):
    """Other clients take the slot that a rereading read gave back; it waits no longer than its lifetime for one.

    The Records deadline (2 s here) is the lifetime. The acceptance deadline of the gate wait is longer here, so a wait that
    followed it would outlive the read.
    """
    from test_records_read_routes_agree import LINKED, a_collection_with_a_link

    from evermatter.collection_store import connection, reader_gate
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    a_collection_with_a_link(root)
    gate = reader_gate.gate_for(connection.store_path(root))
    take, takes = gate.take_store_read, []

    def other_clients_take_the_freed_slot(*, client, until):
        takes.append(until)
        if len(takes) != 2:  # the second take is the read's, for its first try again
            return take(client=client, until=until)
        with store_read_slots_held(root, [a_client("cli")[1], a_client("rest")[1]]):
            return take(client=client, until=until)

    monkeypatch.setattr(service.manager, "_mutation_timeout_seconds", 20.0)
    monkeypatch.setitem(query_runtime.PROFILES, "records", {**query_runtime.PROFILES["records"], "timeout_ms": 2000})
    a_two_second_query_wall(monkeypatch)
    monkeypatch.setattr(gate, "take_store_read", other_clients_take_the_freed_slot)
    started = time.monotonic()
    with saves_before_each_nested_open(root, 1), pytest.raises(OpError) as refused:
        call(root, "record_memory", action="query", collection=LINKED, columns=["title", "related"])
    assert refused.value.code == "QUERY_RELEASE_CHANGED", refused.value.message
    assert len(takes) >= 2, "the read never asked for a slot for its next try"
    assert time.monotonic() - started < 4, "the read waited for a slot past its lifetime"


TITLED = "33333333-3333-4333-8333-333333333333"


def a_collection_with_title_lookup(root):
    """A Records collection that declares title lookup, with one committed row."""
    from test_collection_store_summary import sqlite_text
    from test_collection_store_writer import manifest_path, manifest_text

    text = sqlite_text(manifest_text().replace(CID, TITLED).replace("title: Work", "title: Titled")).replace(
        "item_schema:", "indexes:\n  by_title:\n    keys: [{field: title}]\ntitle_lookup:\n  field: title\n"
        "  details: [count]\nitem_schema:")
    call(root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Titled"),
         manifest_text=text, why="a collection with title lookup")
    append_once_served(root, TITLED, item={"title": "Lead"}, why="a first row")


def test_a_title_lookup_reads_again_when_a_commit_lands_before_its_session(service, monkeypatch):
    """The lookup reads every collection, so a save into any of them moves it; it reads again and finds the title."""
    root = service.root
    a_collection_with_title_lookup(root)
    with saves_before_each_nested_open(root, 1, collection=CID) as landed, commit_moves_seen(monkeypatch) as moves:
        reply = call(root, "record_memory", action="find_title", title="Lead")
    assert len(landed) == 1
    assert len(moves) == 1
    assert [match["title"] for match in reply["matches"]] == ["Lead"]


def test_a_scoped_title_lookup_ignores_commits_to_another_collection(service, monkeypatch):
    root = service.root
    a_collection_with_title_lookup(root)
    with saves_before_each_nested_open(root, 3, collection=CID) as landed, commit_moves_seen(monkeypatch) as moves:
        reply = call(root, "record_memory", action="find_title", collection=TITLED, title="Lead")
    assert landed and not moves
    assert [match["title"] for match in reply["matches"]] == ["Lead"]


def test_a_scoped_title_lookup_repins_when_its_collection_is_created_after_the_pin(service, monkeypatch):
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    open_session = query_runtime.read_session
    created = False

    @contextmanager
    def create_before_nested_open(*args, **kwargs):
        nonlocal created
        if not created:
            created = True
            with ThreadPoolExecutor(max_workers=1) as writer:
                writer.submit(a_collection_with_title_lookup, root).result(timeout=15)
        with open_session(*args, **kwargs) as session:
            yield session

    monkeypatch.setattr(query_runtime, "read_session", create_before_nested_open)
    with commit_moves_seen(monkeypatch) as moves:
        reply = call(root, "record_memory", action="find_title", collection=TITLED, title="Lead")

    assert created and len(moves) == 1
    assert [match["title"] for match in reply["matches"]] == ["Lead"]


def test_a_scoped_title_lookup_releases_once_while_a_writer_holds_the_boundary(service):
    from evermatter.governance import authorization_request

    root, server = service.root, runtime._server(service.root)
    a_collection_with_title_lookup(root)
    checks = []

    async def origin_active():
        checks.append(True)
        return True

    async def read():
        origin = authorization_request.WireOrigin(asyncio.get_running_loop(), origin_active)
        with authorization_request.wire_origin_scope(origin):
            return await asyncio.to_thread(call, root, "record_memory", action="find_title", collection=TITLED, title="Lead")

    with store_thread_held(server, under_boundary=True) as (holder, _release):
        reply = asyncio.run(read())
        assert not holder.done()
    assert [match["title"] for match in reply["matches"]] == ["Lead"]
    assert len(checks) == 1


def test_a_title_lookup_retries_when_a_matching_row_lands_during_filtering(service, monkeypatch):
    from evermatter.collection_store import title_lookup

    root = service.root
    a_collection_with_title_lookup(root)
    revalidate = title_lookup.revalidate
    checked = []

    def save_then_check(*args):
        checked.append(1)
        if len(checked) == 1:
            with ThreadPoolExecutor(max_workers=1) as writer:
                writer.submit(call, root, "record_memory", action="append", collection=TITLED,
                              item={"title": "Late lantern"}, why="land during the read").result(timeout=10)
        return revalidate(*args)

    monkeypatch.setattr(title_lookup, "revalidate", save_then_check)
    reply = call(root, "record_memory", action="find_title", title="Late lantern")

    assert len(checked) == 2
    assert [match["title"] for match in reply["matches"]] == ["Late lantern"]


def test_an_inspection_of_link_counts_reads_again_when_a_commit_lands_on_its_collection(service, monkeypatch):
    from test_records_read_routes_agree import LINKED, a_collection_with_a_link

    root = service.root
    a_collection_with_a_link(root)
    with saves_before_each_nested_open(root, 1) as landed, commit_moves_seen(monkeypatch) as moves:
        reply = call(root, "record_memory", action="inspect", collection=LINKED)
    assert len(landed) == 1
    assert len(moves) == 1
    assert reply["links"][0]["link"] == "related"


def test_an_inspection_rechecks_the_collection_after_its_terminal_filter(service, monkeypatch):
    from evermatter.governance import egress

    root = service.root
    emit = egress.emit_boundary_receipt
    attempted = []

    def save_before_release(collector, **kwargs):
        attempted.append(1)
        if len(attempted) == 1:
            with ThreadPoolExecutor(max_workers=1) as writer:
                writer.submit(call, root, "record_memory", action="append", collection=CID,
                              item={"title": "Late row"}, why="land after filtering").result(timeout=10)
        return emit(collector, **kwargs)

    monkeypatch.setattr(egress, "emit_boundary_receipt", save_before_release)
    reply = call(root, "record_memory", action="inspect", collection=CID)

    assert len(attempted) == 2
    assert reply["coverage"]["committed"] == 2


def test_an_inspection_withholds_the_result_if_its_lease_is_revoked_at_release(service, monkeypatch):
    from evermatter.governance import egress, receipts

    root = service.root
    store = runtime._server(root).runtime
    admit, emit = store._admit, egress.emit_boundary_receipt
    before = receipts.event_records(root)
    revoked = False

    def checked_admit(token, *, reads=False):
        if revoked and reads:
            raise OpError("WRITER_FENCED", "the coordinator revoked the read's lease")
        return admit(token, reads=reads)

    def revoke_at_release(collector, **kwargs):
        nonlocal revoked
        if kwargs.get("admit") is not None:
            revoked = True
        return emit(collector, **kwargs)

    with monkeypatch.context() as changes:
        changes.setattr(store, "_admit", checked_admit)
        changes.setattr(egress, "emit_boundary_receipt", revoke_at_release)
        with pytest.raises(OpError, match="writer lease moved") as withheld:
            call(root, "record_memory", action="inspect", collection=CID)

    assert withheld.value.code == "COLLECTION_STORE_BUSY"
    assert revoked
    assert receipts.event_records(root) == before


def test_a_collection_created_during_an_inspection_of_another_reads_it_again(service, monkeypatch):
    """Defect: the release compared the whole ownership namespace with the routing proof, so a
    collection created during the read refused the inspection of an untouched one as unavailable;
    and a fresh try that kept the old routing proof failed again."""
    from evermatter.governance import egress

    root = service.root
    emit = egress.emit_boundary_receipt
    created = []

    def create_before_release(collector, **kwargs):
        if not created:
            created.append(1)
            with ThreadPoolExecutor(max_workers=1) as writer:
                writer.submit(a_collection_with_title_lookup, root).result(timeout=20)
        return emit(collector, **kwargs)

    monkeypatch.setattr(egress, "emit_boundary_receipt", create_before_release)
    reply = call(root, "record_memory", action="inspect", collection=CID)

    assert created
    assert reply["coverage"]["committed"] == 1


@pytest.mark.parametrize("commit", ["file collection", "elsewhere"])
def test_an_inventory_in_store_mode_reads_again_only_when_its_file_collection_commits(
    service, monkeypatch, commit,
):
    """Defect: the release proved the store collections but not the files of the file collections
    that the inventory counted. In a store-mode vault a write to one, which the queue route kept
    behind the read, landed after the read and the older count was released. A save elsewhere in
    the vault, on every try, still never refuses the inventory."""
    from test_collection_store_s1_gate import A_PATH

    from evermatter import state_migration
    from evermatter.collection_store import preview
    from evermatter.governance import egress
    from evermatter.vault_store import migrate, ownership, write

    root, server = service.root, runtime._server(service.root)
    call(root, "record_memory", action="append", collection=A_PATH, item={"title": "Filed"},
         why="file row")

    def store_commit(*pages):
        with service.manager.mutation_guard(root):
            change = write.StoreChange(write.Origin.MIGRATION, "test fixture", puts=pages)
            write.commit(preview.bound_writer(root), change)

    def enter_store_mode():
        with service.manager.mutation_guard(root):
            with preview.bound_writer(root).handle.transaction() as tx:
                objects = migrate.create_owner_schema(tx)
                tx.executemany("INSERT INTO store_mode_objects(name, type) VALUES (?, ?)",
                               (entry for owner in objects for entry in owner.items()))
                tx.execute("INSERT INTO store_mode(id, mode, revision, changed_at, release) "
                           "VALUES (1, 'store', 1, '2026-01-01T00:00:00Z', 'fixture')")
        store_commit(*(
            write.PagePut(owned.rel, (root / owned.rel).read_bytes(), owned.stat.st_mtime_ns)
            for owned in ownership.iter_owned(root)
            if owned.ownership is ownership.Ownership.PAGE
        ))
        state_migration.record_vault_store_compatibility(
            root, authority_check=lambda: True, active=True)

    server.call(enter_store_mode, wake_maintenance=False)
    emit, saves, reader = egress.emit_boundary_receipt, [], threading.current_thread()

    def save_before_release(collector, **kwargs):
        if threading.current_thread() is not reader:  # the save's own receipt
            return emit(collector, **kwargs)
        with ThreadPoolExecutor(max_workers=1) as writer:
            if commit == "elsewhere":
                page = write.PagePut(f"Knowledge Base/Notes/Elsewhere {len(saves)}.md",
                                     b"# Elsewhere\n", time.time_ns())
                writer.submit(server.call, lambda: store_commit(page),
                              wake_maintenance=False).result(timeout=20)
                saves.append(1)
            elif not saves:
                writer.submit(call, root, "record_memory", action="append", collection=A_PATH,
                              item={"title": "Later"}, why="later file row").result(timeout=20)
                saves.append(1)
        return emit(collector, **kwargs)

    monkeypatch.setattr(egress, "emit_boundary_receipt", save_before_release)
    reply, spans = with_spans(lambda: call(root, "record_memory", action="inspect"))

    assert saves
    served = [span["fields"]["served"] for span in spans
              if span["name"].startswith("store.read_beside")]
    assert served and served[-1] == 1, "the inventory answered on the queue route"
    counts = {row["manifest_path"]: row["committed"] for row in reply["collections"]}
    assert counts[A_PATH] == (2 if commit == "file collection" else 1)


@pytest.fixture
def stale_release_for(service, monkeypatch):
    """Make the release step of the next reads refuse as stale (the first ``failures`` times); the tries are counted.

    The step is the one that checks a read's sources before it returns (`emit_boundary_receipt`), which runs
    after the read's body and outside the facade that turns a body's refusals into replies.
    """
    from test_records_read_routes_agree import a_collection_with_a_link

    from evermatter.collection_store.governance import _StaleQueryHistoryProjection
    from evermatter.governance import egress

    a_collection_with_a_link(service.root)
    release, tries = egress.emit_boundary_receipt, []

    def stale_for(failures):
        def counted(*args, **kwargs):
            tries.append(1)
            if len(tries) <= failures:
                raise _StaleQueryHistoryProjection("COLLECTION_NOT_FOUND", "collection was not found")
            return release(*args, **kwargs)

        monkeypatch.setattr(egress, "emit_boundary_receipt", counted)
        return tries

    return stale_for


def test_a_release_that_is_stale_once_gets_one_fresh_snapshot(service, stale_release_for):
    from test_records_read_routes_agree import LINKED

    tries = stale_release_for(failures=1)
    reply = call(service.root, "record_memory", action="inspect", collection=LINKED)
    assert len(tries) == 2
    assert reply["links"][0]["link"] == "related"


def test_a_release_that_is_stale_twice_ends_the_read_as_release_changed_after_two_tries(
        service, stale_release_for, monkeypatch):
    """A stale release is not a commit move: it never reads again until the deadline."""
    from test_records_read_routes_agree import LINKED

    from evermatter import request_budget

    monkeypatch.setenv(request_budget.BUDGET_ENV_VAR, "2")
    tries = stale_release_for(failures=10_000)
    started = time.monotonic()
    with pytest.raises(OpError) as refused:
        call(service.root, "record_memory", action="inspect", collection=LINKED)
    assert refused.value.code == "QUERY_RELEASE_CHANGED"
    assert len(tries) == 2, "a stale release reads one fresh snapshot, then refuses"
    assert time.monotonic() - started < 1, "the read refused before its deadline"


@pytest.mark.parametrize(("fresh_pass", "code"), [("readers_full", "QUERY_BUSY"),
                                                    ("route_no_longer_suits", "QUERY_RELEASE_CHANGED")])
def test_a_fresh_snapshot_that_cannot_be_served_names_its_cause(service, monkeypatch, fresh_pass, code):
    """A stale release gives a Records query one fresh snapshot. If that pass cannot run, the refusal says why.

    A full set of readers is capacity (`QUERY_BUSY`); a collection that no longer suits the snapshot route is a
    change (`QUERY_RELEASE_CHANGED`). Neither is `COLLECTION_STORE_BUSY`, which names a move of the lease.
    """
    from evermatter.collection_store import connection, governance
    from evermatter.query_engine import runtime as query_runtime

    passes, rechecked = [], []
    real_snapshot, real_eligible = query_runtime.query_snapshot, connection.records_snapshot_eligible
    real_recheck = governance.recheck_records_query_release

    def stale_once(root, handle, proof):
        rechecked.append(1)
        if len(rechecked) == 1:
            governance.OperationAuthorization.refuse(governance._StaleQueryHistoryProjection)
        return real_recheck(root, handle, proof)

    def snapshot(*args, **kwargs):
        passes.append(1)
        if fresh_pass == "readers_full" and len(passes) > 1:
            raise query_runtime.QueryError("QUERY_BUSY")
        return real_snapshot(*args, **kwargs)

    def eligible(*args, **kwargs):
        return real_eligible(*args, **kwargs) and not (fresh_pass == "route_no_longer_suits" and len(passes) > 1)

    monkeypatch.setattr(governance, "recheck_records_query_release", stale_once)
    monkeypatch.setattr(query_runtime, "query_snapshot", snapshot)
    monkeypatch.setattr(connection, "records_snapshot_eligible", eligible)
    with pytest.raises(OpError) as refused:
        call(service.root, "record_memory", **QUERY)
    assert len(passes) == 2, "the read did not get its fresh snapshot"
    assert refused.value.code == code, refused.value.message


@pytest.mark.parametrize("route", ["a Records query", "another read"])
def test_the_stores_wal_record_can_name_a_read_beside_the_store_thread(service, monkeypatch, route):
    """Defect: a long read beside the store thread kept the WAL from being copied back, while the store's own record
    of the oldest snapshot named a younger one, or named every such read alike."""
    from evermatter.collection_store import connection

    root, holders, eligible = service.root, [], connection.records_snapshot_eligible

    def look(*args):
        holders.extend(holder for _path, _since, holder in list(connection._PINS.values()))
        return eligible(*args) if args else None

    monkeypatch.setattr(connection, "records_snapshot_eligible", look)
    if route == "a Records query":
        assert call(root, "record_memory", **QUERY)["rows"]
        site = r"[a-z_.]+:[a-z_]+:\d+"
    else:
        # A background pass, which no MCP call binds.
        monkeypatch.setattr(due_state_queue, "_served_points", lambda _root: look())
        due_state_queue._Projection(root)._build_served(dict)
        site = r"due_state_queue:_build_served:\d+"

    named = [holder for holder in holders if holder.startswith(runtime.READ_BESIDE_HOLDER)]
    assert named and all(re.fullmatch(f"{runtime.READ_BESIDE_HOLDER}@{site}", holder) for holder in named), holders
    _until(lambda: connection.oldest_pin(connection.store_path(root)) is None)


def test_a_unit_that_holds_the_store_thread_past_the_wal_limit_does_not_close_the_gate(service):
    """No copy can run while a unit holds the thread, so a read still opens its snapshot (design D7)."""
    root, server = service.root, runtime._server(service.root)
    with store_thread_held(server):
        server._wal_pending = runtime.CHECKPOINT_WAL_PAGES + 1000
        server._wal_retry_at = time.monotonic()
        reply, spans = with_spans(lambda: call(root, "record_memory", **QUERY))
    assert reply["rows"]
    assert next(span for span in spans if span["name"].startswith("store.read_beside"))["fields"]["served"] == 1


def test_the_due_copy_closes_the_gate_waits_out_open_snapshots_and_empties_the_wal(service, monkeypatch):
    """A read that arrives during the truncating copy waits for it, and every read answers."""
    from evermatter.collection_store import connection, reader_gate
    from evermatter.query_engine import runtime as query_runtime

    monkeypatch.setattr(runtime, "CHECKPOINT_WAL_PAGES", 4)
    monkeypatch.setattr(runtime, "WAL_RETRY_SECONDS", 0.05)
    root, server = service.root, runtime._server(service.root)
    store = connection.store_path(root)
    wal = store.with_name(store.name + "-wal")
    gate = reader_gate.gate_for(store)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with query_runtime.query_snapshot(store, limits=query_runtime.QueryLimits()) as snapshot:
            snapshot.connection.execute("SELECT count(*) FROM sqlite_master").fetchone()  # the snapshot is open
            for number in range(12):
                # An append behind the copy's wait for this snapshot answers busy after the intake wait: it retries.
                call(root, "record_memory", action="append", collection=CID, item={"title": f"Row {number}"},
                                   why="grow the WAL behind the open snapshot")
            _until(lambda: server._wal_pending > runtime.CHECKPOINT_WAL_PAGES)
            _until(lambda: gate._closed)  # the due turn waits for the open snapshot
            late = pool.submit(lambda: call(root, "record_memory", **QUERY))
            time.sleep(0.3)
            assert not late.done(), "a new snapshot opened while the copy was waiting for the open ones"
        assert late.result(timeout=15)["rows"]
    _until(lambda: not wal.exists() or wal.stat().st_size <= runtime.wal_limit_bytes())
    assert not gate._closed


def test_a_read_whose_deadline_ends_at_the_gate_closed_for_the_wal_copy_names_the_copy(service, monkeypatch):
    """Defect: a read whose deadline ended at the reader gate that the store thread closed for its
    truncating WAL copy answered that the store's readers were in use, though the copy was the cause."""
    from evermatter.collection_store import connection, reader_gate
    from evermatter.query_engine import runtime as query_runtime

    monkeypatch.setattr(runtime, "CHECKPOINT_WAL_PAGES", 4)
    monkeypatch.setattr(runtime, "WAL_RETRY_SECONDS", 0.05)
    root, server = service.root, runtime._server(service.root)
    store = connection.store_path(root)
    gate = reader_gate.gate_for(store)
    with query_runtime.query_snapshot(store, limits=query_runtime.QueryLimits()) as snapshot:
        snapshot.connection.execute("SELECT count(*) FROM sqlite_master").fetchone()  # the snapshot is open
        for number in range(12):
            # An append behind the copy's wait for this snapshot answers busy after the intake wait: it retries.
            call(root, "record_memory", action="append", collection=CID, item={"title": f"Row {number}"}, why="grow the WAL behind the open snapshot")
        _until(lambda: server._wal_pending > runtime.CHECKPOINT_WAL_PAGES)
        _until(lambda: gate._closed)  # the due turn waits for the open snapshot
        with monkeypatch.context() as short, pytest.raises(OpError) as refused:
            short.setattr(service.manager, "_mutation_timeout_seconds", 0.5)
            call(root, "record_memory", **QUERY)

    assert refused.value.code == "QUERY_BUSY"
    assert "saving a copy" in refused.value.message, refused.value.message


def a_closed_gate(gate, *, drain=5, hold=10):
    """Close ``gate`` on a helper thread, as the store thread does for its copy, until the returned event is set."""
    closed, reopen = threading.Event(), threading.Event()

    def close():
        with gate.closed_for_copy(drain):
            closed.set()
            reopen.wait(hold)

    pool = ThreadPoolExecutor(max_workers=1)
    pool.submit(close)
    assert closed.wait(5)
    return reopen, pool


def test_an_internal_reader_waits_for_a_closed_gate_to_reopen_and_never_for_a_full_one(service):
    """Recall, citations and the other short readers ride out the copy's closure instead of being refused (D6, D7)."""
    from evermatter.collection_store import connection, reader_gate
    from evermatter.query_engine import runtime as query_runtime

    root, store = service.root, connection.store_path(service.root)
    gate = reader_gate.gate_for(store)
    reopen, pool = a_closed_gate(gate)

    def read():
        with query_runtime.read_session(root, store) as session:
            return session.connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]

    with pool, ThreadPoolExecutor(max_workers=1) as readers:
        waiting = readers.submit(read)
        time.sleep(0.3)
        assert not waiting.done(), "the reader was refused or opened while the gate was closed"
        reopen.set()
        assert waiting.result(timeout=10) > 0
    held = [gate.take_reserve() for _ in range(gate.slots + gate.reserve)]
    started = time.monotonic()
    try:
        assert None not in held and gate.take_reserve(until=started + 5) is None
        assert time.monotonic() - started < 1, "a reader waited for a slot of a full gate"
    finally:
        for slot in held:
            slot.release()


def test_an_internal_reader_stops_waiting_when_the_copy_overruns_its_bound(service, monkeypatch):
    from evermatter.collection_store import connection, reader_gate

    monkeypatch.setattr(reader_gate, "COPY_WAIT_SECONDS", 0.0)
    gate = reader_gate.gate_for(connection.store_path(service.root))
    reopen, pool = a_closed_gate(gate, drain=0.2)
    with pool:
        started = time.monotonic()
        try:
            assert gate.take_reserve(until=started + 5) is None
            assert time.monotonic() - started < 2, "the reader waited past the copy's bound"
        finally:
            reopen.set()


def test_an_internal_reader_without_time_left_cannot_take_a_reserve():
    from evermatter.collection_store import reader_gate

    gate = reader_gate.ReaderGate(slots=1, reserve=1)
    assert gate.take_reserve(until=time.monotonic()) is None
    assert gate.open_slots() == 0


def test_a_gate_that_two_closers_overlap_stays_closed_until_the_last_one_leaves():
    """Defect: an adoption that settles on a request thread (a file-page vault's local route) while the store
    thread's WAL copy has the gate closed reopened the gate when it left, in the middle of the copy, and replaced
    the copy's refusal with its own. A copy that ended first left its refusal and its bound in force while the
    adoption still held the gate (design D7)."""
    from evermatter.collection_store import reader_gate

    class CopyRunning(Exception):
        pass

    class AdoptionSettling(Exception):
        pass

    def settle_the_adoption():
        with gate.closed_for_copy(0, refusal=AdoptionSettling):
            pass

    gate = reader_gate.ReaderGate(slots=1, reserve=1)
    with gate.closed_for_copy(0, refusal=CopyRunning):
        with ThreadPoolExecutor(max_workers=1) as request_thread:
            request_thread.submit(settle_the_adoption).result(timeout=5)

        assert gate.take_reserve() is None, "the gate reopened while the copy still ran"
        with pytest.raises(CopyRunning):
            gate.take_store_read(client=None, until=time.monotonic() + 0.05)
    reader = gate.take_reserve()
    assert reader is not None, "the gate stayed closed after its last closer left"
    reader.release()

    # The copy ends first while the adoption still installs the replica. A store read at the gate hears the
    # adoption, and an internal reader waits to the adoption's bound, not to the copy's, which has passed.
    installing, installed = threading.Event(), threading.Event()

    def install_the_replica():
        with gate.closed_for_copy(10 * reader_gate.COPY_WAIT_SECONDS, refusal=AdoptionSettling):
            installing.set()
            assert installed.wait(10)

    with ThreadPoolExecutor(max_workers=1) as request_thread:
        with gate.closed_for_copy(0, refusal=CopyRunning):
            adoption = request_thread.submit(install_the_replica)
            assert installing.wait(5)
        with pytest.raises(AdoptionSettling):
            gate.take_store_read(client=None, until=time.monotonic() + 0.05)
        threading.Timer(2 * reader_gate.COPY_WAIT_SECONDS, installed.set).start()
        reader = gate.take_reserve(until=time.monotonic() + 4 * reader_gate.COPY_WAIT_SECONDS)
        adoption.result(timeout=10)
    assert reader is not None, "the internal reader gave up at the bound of a closure that had ended"
    reader.release()


def test_a_truncating_attempt_that_leaves_frames_is_not_retried_before_a_lifetime_and_a_backoff(service, monkeypatch):
    """A retry on the short backoff alone closes the gate again before a read it admitted can end (design D7)."""
    from evermatter.collection_store import connection, reader_gate
    from evermatter.query_engine import runtime as query_runtime

    monkeypatch.setattr(runtime, "CHECKPOINT_WAL_PAGES", 4)
    monkeypatch.setattr(runtime, "WAL_RETRY_SECONDS", 0.05)
    monkeypatch.setattr(reader_gate, "default_lifetime", lambda: 0.3)
    original, attempts = reader_gate.ReaderGate.closed_for_copy, []

    @contextmanager
    def timed(self, max_wait, **options):
        started = time.monotonic()
        with original(self, max_wait, **options) as drained:
            yield drained
        attempts.append((started, time.monotonic()))

    monkeypatch.setattr(reader_gate.ReaderGate, "closed_for_copy", timed)
    root, store = service.root, connection.store_path(service.root)
    with query_runtime.query_snapshot(store, limits=query_runtime.QueryLimits()) as snapshot:
        snapshot.connection.execute("SELECT count(*) FROM sqlite_master").fetchone()  # the snapshot stays open
        for number in range(12):
            call(root, "record_memory", action="append", collection=CID, item={"title": f"Row {number}"},
                 why="grow the WAL behind the open snapshot")
        _until(lambda: len(attempts) >= 3, seconds=15)
    open_for = [later[0] - earlier[1] for earlier, later in zip(attempts, attempts[1:], strict=False)]
    assert min(open_for) >= 0.3 + 0.05 - 0.02, f"the gate reopened for {min(open_for):.2f} s between attempts"


def test_a_write_during_truncation_backoff_leaves_the_wal_due_for_truncation(service, monkeypatch):
    """A passive copy can catch up after the reader closes while the WAL still needs to shrink."""
    from evermatter.collection_store import connection, reader_gate
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    store = connection.store_path(root)
    wal = store.with_name(store.name + "-wal")
    blocked, copied = threading.Event(), threading.Event()
    checkpoint = connection.WriterConnection.checkpoint_frames

    def observe(handle, *, passive=False):
        result = checkpoint(handle, passive=passive)
        if handle.path == store:
            finished, pending = result
            if not passive and not finished:
                blocked.set()
            elif passive and blocked.is_set() and pending == 0:
                copied.set()
        return result

    monkeypatch.setattr(connection.WriterConnection, "checkpoint_frames", observe)
    monkeypatch.setattr(runtime, "WAL_RETRY_SECONDS", 3.0)
    monkeypatch.setattr(reader_gate, "default_lifetime", lambda: 0.1)
    with query_runtime.query_snapshot(store, limits=query_runtime.QueryLimits()) as snapshot:
        snapshot.connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        monkeypatch.setattr(runtime, "CHECKPOINT_WAL_PAGES", 4)
        for number in range(12):
            call(root, "record_memory", action="append", collection=CID, item={"title": f"Row {number}"},
                 why="grow the WAL behind the open snapshot")
            if blocked.is_set():
                break
        assert blocked.wait(8), "the open snapshot held back the truncating copy"

    reply = call(root, "record_memory", action="append", collection=CID, item={"title": "After the reader"},
                 why="write during the truncation backoff")
    assert reply["outcome"] == "committed"
    assert copied.wait(2), "the write let a passive copy catch up during the backoff"
    assert wal.stat().st_size > runtime.wal_limit_bytes(), "the passive copy left the oversized WAL in place"
    _until(lambda: not wal.exists() or wal.stat().st_size <= runtime.wal_limit_bytes())


@pytest.mark.parametrize("policy_changes", [False, True], ids=["stable", "changed-at-receipt"])
def test_title_ambiguity_proves_a_large_legacy_policy_while_the_store_thread_is_held(service, monkeypatch, policy_changes):
    from test_collection_field_admission import GUEST
    from test_collection_store_s1_gate import A_PATH
    from test_collection_store_writer import manifest_path

    from evermatter.governance import policy, receipts

    root = service.root
    scopes = policy.governance_root(root) / "scopes"
    scopes.mkdir(parents=True)
    for number in range(257):
        (scopes / f"scope-{number}.yaml").write_text(
            f'governance_version: 1\nid: "{number:026d}"\nname: Fixture scope {number}\n'
            f'paths: ["Notes/Fixture/{number}/**"]\n', encoding="utf-8",
        )
    before = receipts.event_records(root)
    moves = []
    if policy_changes:
        append_event = receipts.append_event
        scope = scopes / "scope-0.yaml"
        original = scope.read_text(encoding="utf-8")

        def append(vault_root, **event):
            if (admit := event.get("admit_connection")) is not None:
                def change_policy(conn):
                    moves.append(True)
                    scope.write_text(f"{original}# Revision {len(moves)}\n", encoding="utf-8")
                    admit(conn)

                event["admit_connection"] = change_policy
            return append_event(vault_root, **event)

        monkeypatch.setattr(receipts, "append_event", append)

    with store_thread_held(runtime._server(root)) as (holder, _release):
        with pytest.raises(OpError) as answer:
            read_as(root, GUEST, {**QUERY, "collection": "Work"})
        assert not holder.done()

    if policy_changes:
        assert len(moves) == 2
        assert answer.value.code == "QUERY_RELEASE_CHANGED"
        assert "candidates" not in answer.value.details and "collections are titled" not in answer.value.message
        assert receipts.event_records(root) == before
    else:
        assert answer.value.code == "AMBIGUOUS_COLLECTION"
        assert set(answer.value.details["candidates"]) == {A_PATH, manifest_path()}
        assert "2 collections are titled" in answer.value.message
        assert [event["event_type"] for event in receipts.event_records(root)[len(before):]] == ["disclosure"]


def test_an_ambiguous_title_answers_when_the_governance_folder_outgrows_the_title_release_check(
    service,
):
    """Defect: once the walk of the legacy policy files met more entries than the title release
    counts, `_release_title_ambiguity` answered `QUERY_RELEASE_CHANGED` on every try, and no retry
    could clear it. An ambiguity whose release that walk cannot prove queues, as before this
    change."""
    from test_collection_store_s1_gate import A_PATH
    from test_collection_store_writer import manifest_path

    from evermatter.governance import policy

    root = service.root
    plans = policy.governance_root(root) / "structured-files"
    plans.mkdir(parents=True, exist_ok=True)
    for number in range(600):
        (plans / f"plan-{number}.json").write_text("{}", encoding="utf-8")
    with pytest.raises(OpError) as answer:
        call(root, "record_memory", **{**QUERY, "collection": "Work"})

    assert answer.value.code == "AMBIGUOUS_COLLECTION", answer.value
    assert set(answer.value.details["candidates"]) == {A_PATH, manifest_path()}
