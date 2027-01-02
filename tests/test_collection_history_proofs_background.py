"""The idle step that proves each history ahead of a request, beside other processes and over damaged rows."""

from __future__ import annotations

import json
import logging
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from types import SimpleNamespace

import pytest
from test_collection_store_writer import CID, create, manifest_path, manifest_text
from test_collection_store_writer import store as store  # noqa: F401  (the pytest fixture)

from evermatter.collection_store import chain, connection, governance, history, runtime
from evermatter.collection_store.writer import CollectionWriter

LATER = "f1b90f18-70df-4e41-986e-2d7d7db1caca"  # sorts after CID, so the step reaches it second
STORED = "invented private words"

#: Another process, which makes one records commit for each line that it reads; "core" adds the mark that the save core leaves with a commit of a record.
SECOND_WRITER = """
import json
import sys
from contextlib import contextmanager
from pathlib import Path

from evermatter.collection_store import connection, core_witness
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope

begin = connection.WriterConnection.transaction

@contextmanager
def marked(self, **options):
    with begin(self, **options) as tx:
        yield tx
        commits, revisions = core_witness.counts(tx)
        tx.executemany("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", [
            (core_witness.COMMITS, str(commits + 1)), (core_witness.REVISIONS, str(revisions)),
            (core_witness.MIXED, str(commits + 1))])

print("ready", flush=True)
for line in sys.stdin:
    root, path, cid, title, kind = json.loads(line)
    connection.WriterConnection.transaction = marked if kind == "core" else begin
    with connection.open_writer(Path(path), lease_check=lambda: True) as other, library_scope():
        CollectionWriter(Path(root), other).append_record(cid, item={"title": title}, why="another process")
    print("committed", flush=True)
"""


@pytest.fixture(scope="module")
def second():
    with subprocess.Popen([sys.executable, "-c", SECOND_WRITER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as ran:
        assert ran.stdout.readline() == "ready\n"

        def commit(store, title, kind):  # noqa: F811
            ran.stdin.write(json.dumps([str(store.root), str(store.handle.path), CID, title, kind]) + "\n")
            ran.stdin.flush()
            assert ran.stdout.readline() == "committed\n"

        yield commit
        ran.stdin.close()


@pytest.fixture
def two(store):  # noqa: F811
    """Two collections with a few events each, in a store that the core committed to before."""
    create(store)
    store.create_collection(manifest_path().replace("Work", "Later"),
                            manifest_text().replace(CID, LATER).replace("title: Work", "title: Later"),
                            why="capture", scaffold=False)
    for cid in (CID, LATER):
        for n in range(3):
            store.append_record(cid, item={"title": f"Row {n}"}, why="seed")
    store.connection.execute("INSERT OR REPLACE INTO store_mode(id, mode, revision, changed_at, release) "
                             "VALUES (1, 'store', 1, '2026-01-01T00:00:00Z', 'invented')")
    _beside(store, mark={"core.commits": 1, "core.revisions": 1, "core.mixed": 1}, revisions=1)
    store.handle.release_cache.check()
    return store


@pytest.fixture
def server(two):
    """A store server that has this writer and no thread, so a test runs its steps one by one."""
    made = object.__new__(runtime.StoreServer)
    made.root, made.runtime = two.root, two.handle
    made._proofs_rest, made._recheck_at = 0.0, float("inf")
    made._aside = made._idle_released = lambda: False
    return made


def _beside(store, *statements, mark=(), revisions=0):  # noqa: F811
    """One commit of a connection that the writer does not manage."""
    with closing(sqlite3.connect(store.handle.path, timeout=5, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        for statement in statements:
            other.execute(statement)
        other.execute("UPDATE store_mode SET revision = revision + ? WHERE id = 1", (revisions,))
        other.executemany("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)",
                          [(key, str(value)) for key, value in dict(mark).items()])
        other.execute("COMMIT")


MANIFEST = "UPDATE collection_manifests SET manifest_hash={} WHERE collection_id='" + CID + "'"
EFFECT = "UPDATE audit_effects SET hash_after={} WHERE txn_id IN (SELECT txn_id FROM txns WHERE collection_id='" + CID + "')"


def _damage(store, change):  # noqa: F811
    """Make a change that the store's triggers refuse, and leave them as they were."""
    with closing(connection.open_reader(store.handle.path)) as reader:
        guards = reader.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?",
                                (change.split()[1],)).fetchall()
    _beside(store, *(f'DROP TRIGGER "{name}"' for name, _sql in guards), change, *(sql for _name, sql in guards))


def _proved(store):  # noqa: F811
    return [cid for cid in (CID, LATER) if store.handle.kept_projections.proved(cid)]


def _verified(monkeypatch):
    seen, real = [], history.verify_event

    def counted(conn, txn, **kwargs):
        seen.append((txn["collection_id"], txn["txn_id"]))
        return real(conn, txn, **kwargs)

    monkeypatch.setattr(history, "verify_event", counted)
    return seen


def _events(store, cid):  # noqa: F811
    return [(cid, txn) for (txn,) in store.connection.execute(
        "SELECT txn_id FROM txns WHERE collection_id=? ORDER BY txn_id", (cid,))]


@pytest.mark.parametrize(("value", "kind"), [
    (f"CAST(X'{STORED.encode().hex()}FF' AS TEXT)", "OperationalError"), (f"'{STORED}'", "StoreChainError")],
    ids=["not text", "altered"])
def test_a_history_that_cannot_be_read_stops_no_other_and_leaves_no_stored_text_in_the_log(two, server, caplog, value, kind):
    _damage(two, MANIFEST.format(value))
    with caplog.at_level(logging.DEBUG):
        assert server._proofs_tick() == runtime.PROOF_REST_SECONDS
    assert _proved(two) == [LATER]
    (told,) = [record for record in caplog.records if CID in record.getMessage()]
    assert kind in told.getMessage()
    assert STORED not in caplog.text and not any(record.exc_info for record in caplog.records)
    caplog.clear()
    server._proofs_rest = 0.0
    server._proofs_tick()
    assert CID not in caplog.text, "the next pass reads it no more"


def _error(kind, code=None):
    error = kind(f"failed at {STORED}")
    if code is not None:
        error.sqlite_errorcode = code
    return error


@pytest.mark.parametrize("error", [
    _error(sqlite3.OperationalError, sqlite3.SQLITE_BUSY), _error(sqlite3.OperationalError, sqlite3.SQLITE_IOERR_READ),
    _error(sqlite3.DatabaseError, sqlite3.SQLITE_NOTADB), _error(sqlite3.ProgrammingError)],
    ids=["busy", "disk", "no database", "closed"])
def test_an_error_of_the_whole_database_ends_the_pass_and_marks_no_history(two, server, monkeypatch, caplog, error):
    asked = []

    def verify(_conn, cid, **_kwargs):
        asked.append(cid)
        raise error

    with monkeypatch.context() as patched, caplog.at_level(logging.DEBUG):
        patched.setattr(history, "verify", verify)
        assert server._proofs_tick() == runtime.IMPORT_RETRY_SECONDS
    assert asked == [CID] and not two.handle.release_cache.unproven
    assert type(error).__name__ in caplog.text
    assert STORED not in caplog.text and not any(record.exc_info for record in caplog.records)
    server._proofs_rest = 0.0
    server._proofs_tick()
    assert _proved(two) == [CID, LATER]


def test_a_failure_behind_the_commit_forgets_the_failed_checks_with_the_proofs(two, server, monkeypatch):
    """Kept past the proofs, a failed check would leave its history out of every later pass."""
    server._proofs_tick()
    cache = two.handle.release_cache
    cache.unproven.add("an earlier failure")
    finish = cache.finish

    def failing(committed):
        if committed:
            raise RuntimeError("behind the commit")
        return finish(committed)

    with monkeypatch.context() as patched:
        patched.setattr(cache, "finish", failing)
        two.append_record(CID, item={"title": "Kept"}, why="seed")
    assert _proved(two) == [] and not cache.unproven


def test_a_slow_opening_takes_none_of_the_time_of_the_step(two, server, monkeypatch):
    now, opened = [1000.0], CollectionWriter.read_snapshot

    @contextmanager
    def slowly(self, **options):
        with opened(self, **options):
            now[0] += runtime.PROOF_SLICE_SECONDS * 2
            yield

    with monkeypatch.context() as patched:
        patched.setattr(CollectionWriter, "read_snapshot", slowly)
        patched.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: now[0]))
        assert server._proofs_tick() == runtime.PROOF_REST_SECONDS
    assert _proved(two) == [CID, LATER]


@pytest.mark.parametrize("kind", ["core", "unmarked"])
@pytest.mark.parametrize("when", ["before the first read", "after the store head", "before the collection head"])
def test_a_second_process_that_commits_during_the_pass_leaves_a_true_proof(two, server, second, monkeypatch, when, kind):
    monkeypatch.setattr(runtime, "PROOF_SLICE_SECONDS", 600.0)  # the other process commits within the step
    handle, done = two.handle, []
    real = CollectionWriter._authorization, chain.recorded_head, history.verify_event

    def commit(moment, conn):
        if moment == when and conn is handle.connection and not done:
            done.append(moment)
            second(two, "From beside", kind)

    def authorization(self, **options):
        commit("before the first read", self.connection)
        return real[0](self, **options)

    def head(conn):
        found = real[1](conn)
        commit("after the store head", conn)
        return found

    def event(conn, txn, **options):
        real[2](conn, txn, **options)
        commit("before the collection head", conn)

    with closing(connection.open_reader(handle.path)) as conn:
        reader = connection.SnapshotHandle(handle.path, conn, handle, derived=False, own_reader=True)
        conn.execute("BEGIN")
        conn.execute("SELECT MAX(commit_seq) FROM txns").fetchone()
        with monkeypatch.context() as patched:
            patched.setattr(CollectionWriter, "_authorization", authorization)
            patched.setattr(chain, "recorded_head", head)
            patched.setattr(history, "verify_event", event)
            assert server._proofs_tick() == runtime.PROOF_REST_SECONDS
        assert done and _proved(two) == [CID, LATER]
        reader.release_cache.verify_events(CID)  # a snapshot from before the commit
        conn.execute("ROLLBACK")
    handle.release_cache.check()
    # A commit that the pass saw is in the proof. One behind it drops the proof, unless the core marked it.
    kept = when == "before the first read" or kind == "core"
    assert _proved(two) == ([CID, LATER] if kept else []) and not handle.release_cache.unproven
    two.connection.execute("BEGIN")
    handle.release_cache.verify_events(CID)
    two.connection.execute("ROLLBACK")
    assert two.append_record(CID, item={"title": "After"}, why="seed")["outcome"] == "committed"


def test_a_record_that_the_core_saves_costs_only_its_own_event(two, server, second, monkeypatch):
    server._proofs_tick()
    cache = two.handle.release_cache
    for title in ("One", "Two"):
        second(two, title, "core")
        cache.check()
        assert _proved(two) == [CID, LATER]
        assert not cache.states and not cache.decisions, "what a release reads is read again"
    seen = _verified(monkeypatch)
    two.connection.execute("BEGIN")
    for cid in (CID, LATER):
        cache.verify_events(cid)
    two.connection.execute("ROLLBACK")
    assert seen == _events(two, CID)[-2:]


def _hidden_record(store, second):  # noqa: F811
    second(store, "Unmarked", "unmarked")
    _beside(store, mark={"core.commits": 2, "core.revisions": 2}, revisions=1)


@pytest.mark.parametrize("commit", [
    lambda store, second: second(store, "Unmarked", "unmarked"),
    _hidden_record,
    lambda store, _second: _beside(store, mark={"core.commits": 2, "core.revisions": 2, "core.mixed": 2}, revisions=2),
    lambda store, _second: _beside(store, "CREATE TABLE beside (x INTEGER)",
                          mark={"core.commits": 2, "core.revisions": 2, "core.mixed": 2}, revisions=1),
    lambda store, _second: _beside(store, mark={"core.commits": "lost"}),
], ids=["no mark", "record beside a page of the core", "revision that nobody counted", "schema", "mark unreadable"])
def test_a_commit_that_the_core_does_not_account_for_drops_every_proof(two, server, second, commit):
    server._proofs_tick()
    assert _proved(two) == [CID, LATER]
    commit(two, second)
    two.handle.release_cache.check()
    assert _proved(two) == [] and not two.handle.release_cache.history.collections


def test_the_daily_check_finds_a_row_that_changed_behind_its_proof(two, server, monkeypatch, caplog):
    now = [1000.0]
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: now[0]))
    server._recheck_at = now[0] + runtime.PROOF_RECHECK_SECONDS
    server._proofs_tick()
    cache = two.handle.release_cache
    _damage(two, EFFECT.format(f"'{STORED}'"))
    cache.observed = cache._stamp()  # the disk changed it, so SQLite tells no connection
    seen = _verified(monkeypatch)
    now[0] += runtime.PROOF_RECHECK_SECONDS - 1
    server._proofs_tick()
    assert _proved(two) == [CID, LATER] and seen == []
    now[0] += runtime.PROOF_REST_SECONDS
    with caplog.at_level(logging.WARNING):
        assert server._proofs_tick() == runtime.PROOF_RECHECK_PAUSE_SECONDS, "the next step follows soon"
    now[0] += runtime.PROOF_RECHECK_PAUSE_SECONDS
    assert CID in caplog.text and LATER not in caplog.text and STORED not in caplog.text
    assert CID not in _proved(two)
    server._proofs_tick()
    assert _proved(two) == [LATER], "the next step makes the proofs of the others again"
    with pytest.raises(Exception, match="(?i)histor|integrity|corrupt|verif|differs"):
        two.append_record(CID, item={"title": "Refused"}, why="seed")
    del seen[:]
    now[0] += runtime.PROOF_REST_SECONDS
    server._proofs_tick()
    assert seen == [], "the check runs once a day"


def test_the_daily_check_reads_every_event_once_in_short_steps(two, server, monkeypatch):
    monkeypatch.setattr(governance, "_MAX_SHARED_EVENT_PROOFS", 1)  # the check goes past the collections that are proved ahead
    server._proofs_tick()
    assert _proved(two) == [CID]
    server._recheck_at = 0.0
    seen, steps, taken = _verified(monkeypatch), 0, 0
    server._aside = lambda: len(seen) > steps  # each step ends after one event
    while server._recheck_at == 0.0:
        server._proofs_rest = 0.0
        assert server._proofs_tick() == runtime.PROOF_RECHECK_PAUSE_SECONDS
        steps, taken = len(seen), taken + 1
        assert _proved(two) == [CID]
    assert taken >= len(seen)
    assert seen == _events(two, CID) + _events(two, LATER)
