"""What proves each history ahead of a request, and what checks it again: beside other processes and over damaged rows."""

from __future__ import annotations

import json
import logging
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing, contextmanager
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_collection_store_legacy_import import CONTEXT, _capture, _connection, _items
from test_collection_store_writer import CID, create, manifest_path, manifest_text
from test_collection_store_writer import store as store  # noqa: F401  (the pytest fixture)

from evermatter import foreground_priority, history_check, record_formats, resource_status
from evermatter import structured_collections as collections
from evermatter.collection_store import chain, connection, history, legacy_import, runtime
from evermatter.collection_store.writer import CollectionWriter

LATER = "f1b90f18-70df-4e41-986e-2d7d7db1caca"  # sorts after CID, so the step reaches it second
STORED = "invented private words"

#: Another process, which makes one records commit for each line that it reads; "core" adds the mark that the save core leaves with a commit of a record.
SECOND_WRITER = """
import json
import sys
import threading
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
def server(two, monkeypatch):
    """A store server that has this writer and no thread, so a test runs its steps one by one."""
    made = object.__new__(runtime.StoreServer)
    made.root, made.runtime = two.root, two.handle
    monkeypatch.setattr(two.handle, "_handle", two.handle, raising=False)
    monkeypatch.setitem(runtime._SERVERS, two.root.resolve(), made)
    made._proofs_rest = 0.0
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
    _error(sqlite3.OperationalError, sqlite3.SQLITE_BUSY), _error(sqlite3.OperationalError, sqlite3.SQLITE_CANTOPEN),
    _error(sqlite3.ProgrammingError), MemoryError(STORED)], ids=["busy", "cannot open", "closed", "memory"])
def test_an_error_that_says_nothing_of_the_rows_ends_the_pass_and_marks_no_history(two, server, monkeypatch, caplog, error):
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


@pytest.mark.parametrize("error", [
    _error(sqlite3.OperationalError, sqlite3.SQLITE_IOERR_READ), _error(sqlite3.DatabaseError, sqlite3.SQLITE_CORRUPT),
    _error(sqlite3.DatabaseError, sqlite3.SQLITE_NOTADB)], ids=["disk", "corrupt", "no database"])
def test_a_read_error_of_one_history_stops_no_other(two, server, monkeypatch, error):
    real = history.verify

    def verify(conn, cid, **kwargs):
        if cid == CID:
            raise error
        return real(conn, cid, **kwargs)

    monkeypatch.setattr(history, "verify", verify)
    assert server._proofs_tick() == runtime.PROOF_REST_SECONDS
    assert _proved(two) == [LATER] and two.handle.release_cache.unproven == {CID}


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
    # A commit that the pass saw is in the proof, and one behind it leaves the proof of what was there before.
    assert _proved(two) == [CID, LATER] and not handle.release_cache.unproven
    two.connection.execute("BEGIN")
    handle.release_cache.verify_events(CID)
    two.connection.execute("ROLLBACK")
    assert two.append_record(CID, item={"title": "After"}, why="seed")["outcome"] == "committed"


@pytest.mark.parametrize("kind", ["core", "unmarked"])
def test_a_record_that_another_process_saves_costs_only_its_own_event(two, server, second, monkeypatch, kind):
    server._proofs_tick()
    cache = two.handle.release_cache
    for title in ("One", "Two"):
        second(two, title, kind)
        cache.check()
        assert _proved(two) == [CID, LATER]
        assert not cache.states and not cache.decisions, "what a release reads is read again"
    seen = _verified(monkeypatch)
    two.connection.execute("BEGIN")
    for cid in (CID, LATER):
        cache.verify_events(cid)
    two.connection.execute("ROLLBACK")
    assert seen == _events(two, CID)[-2:]


@pytest.mark.parametrize("change", ["schema", "head"])
def test_a_store_that_no_longer_has_the_proved_events_drops_every_proof(two, server, change):
    server._proofs_tick()
    assert _proved(two) == [CID, LATER]
    cache = two.handle.release_cache
    if change == "head":
        cache.history.store = cache.history.store[0], "0" * 64  # as after a restore of another history of this length
    _beside(two, *(["CREATE TABLE beside (x INTEGER)"] if change == "schema" else []), revisions=1)
    cache.check()
    assert _proved(two) == [] and not cache.history.collections


# --- the daily check ----------------------------------------------------------------------------


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(history_check, "REST_SECONDS", 0.0)
    monkeypatch.setattr(history_check, "_KEPT", {})


def _change_on_disk(store, old, new):  # noqa: F811
    """Change bytes of the store file around SQLite, as a fault of the disk does, in a process of its own."""
    assert len(old) == len(new)
    store.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    subprocess.run([sys.executable, "-c", """
import sys
with open(sys.argv[1], "r+b") as file:
    data, old = file.read(), sys.argv[2].encode()
    at = data.find(old)
    assert at >= 0 and data.find(old, at + 1) < 0
    file.seek(at)
    file.write(sys.argv[3].encode())
""", str(store.handle.path), old, new], check=True)


def test_a_row_that_changes_on_the_disk_is_found_told_and_refused(two, server, quick, caplog):
    two.append_record(CID, item={"title": "Kept"}, why="an invented reason")
    server._proofs_tick()
    assert _proved(two) == [CID, LATER]
    (at,) = two.connection.execute("SELECT MAX(commit_seq) FROM txns").fetchone()
    _change_on_disk(two, "an invented reason", "an iXvented reason")
    server._proofs_rest = 0.0
    server._proofs_tick()
    assert _proved(two) == [CID, LATER], "the proof hides it"

    with caplog.at_level(logging.DEBUG):
        made = history_check.check_now(two.root)
    fault = {"collection": CID, "kind": "StoreChainError", "commit_seq": at}
    assert made["faults"] == [fault] and made["collections"] == 2
    assert _proved(two) == [LATER]
    (told,) = [record for record in caplog.records if record.name == history_check.log.name]
    assert all(str(part) in told.getMessage() for part in fault.values())
    assert "reason" not in caplog.text and not any(record.exc_info for record in caplog.records)
    shown = resource_status.collect(two.root)["history_check"]
    assert shown["faults"] == [fault] and shown["history_damaged"] and shown["last_finished"]
    assert shown["summary"].startswith("A saved history does not hold")

    with pytest.raises(chain.StoreChainError):
        two.append_record(CID, item={"title": "Refused"}, why="seed")
    assert two.append_record(LATER, item={"title": "Saved"}, why="seed")["outcome"] == "committed"


@pytest.mark.parametrize("code", [sqlite3.SQLITE_IOERR_READ, sqlite3.SQLITE_CORRUPT])
def test_a_read_error_in_one_collection_costs_only_its_proof(two, server, quick, monkeypatch, code):
    server._proofs_tick()
    real = history.verify_event

    def verify(conn, txn, **options):
        if txn["collection_id"] == CID:
            raise _error(sqlite3.DatabaseError, code)
        return real(conn, txn, **options)

    monkeypatch.setattr(history, "verify_event", verify)
    made = history_check.check_now(two.root)
    assert [fault["collection"] for fault in made["faults"]] == [CID] and made["collections"] == 2
    assert _proved(two) == [LATER]
    two.handle.release_cache.check()
    assert set(two.handle.release_cache.history.collections) == {LATER}


def test_a_fault_in_the_chain_of_the_store_drops_every_proof_and_still_checks_each_collection(two, server, quick):
    server._proofs_tick()
    _damage(two, "UPDATE txns SET store_head_hash='" + "0" * 64 + "' WHERE commit_seq=3")
    made = history_check.check_now(two.root)
    assert made["faults"] == [{"collection": None, "kind": "StoreChainError", "commit_seq": 3}]
    assert made["collections"] == 2 and _proved(two) == []


@pytest.mark.parametrize("gone", [True, False], ids=["replaced", "busy"])
def test_an_error_that_is_no_fault_ends_the_check_and_is_told_as_a_failure(two, server, quick, monkeypatch, gone):
    server._proofs_tick()

    def verify(*_args, **_options):
        if gone:
            monkeypatch.setattr(connection, "_file_identity", lambda _path: "another file")
        raise _error(sqlite3.OperationalError, sqlite3.SQLITE_CORRUPT if gone else sqlite3.SQLITE_BUSY)

    monkeypatch.setattr(history, "verify_piece", verify)
    stop = history_check.foreground_priority.StopEvent()
    monkeypatch.setattr(history_check, "_stop", stop)
    monkeypatch.setattr(history_check, "START_SECONDS", 0.0)
    waited = iter((None, stop))
    monkeypatch.setattr(stop, "wait", lambda _seconds=None: (after := next(waited, None)) is not None and after.set())
    history_check._run(two.root)
    assert _proved(two) == [CID, LATER]
    shown = history_check.status(two.root)
    assert shown["last_finished"] is None and shown["fault_count"] == 0 and shown["last_failure"]
    assert history_check.due(history_check._record(two.root), 0.0)


def test_a_stop_ends_the_check_and_is_no_fault(two, server, quick, monkeypatch):
    server._proofs_tick()
    monkeypatch.setattr(history_check, "PIECE_SECONDS", 0.0)
    stop, real = foreground_priority.StopEvent(), history.verify_piece

    def piece(*args, **options):
        stop.set()
        return real(*args, **options)

    monkeypatch.setattr(history, "verify_piece", piece)
    with pytest.raises(foreground_priority.BulkCancelled):
        history_check.check_now(two.root, stop=stop)
    assert _proved(two) == [CID, LATER] and history_check.status(two.root)["fault_count"] == 0


def test_the_check_reads_every_event_once_in_short_reads_while_a_request_runs(two, server, quick, monkeypatch):
    monkeypatch.setattr(history_check, "PIECE_SECONDS", 0.0)  # each read ends after one event
    seen, pieces, real = _verified(monkeypatch), [], history.verify_piece

    def piece(conn, cid, at, *, stop):
        before = len(seen)
        ended = real(conn, cid, at, stop=stop)
        pieces.append(len(seen) - before)
        return ended

    monkeypatch.setattr(history, "verify_piece", piece)
    with foreground_priority.foreground():
        made = []
        ran = threading.Thread(target=lambda: made.append(history_check.check_now(two.root)))
        ran.start()
        ran.join(60)
        assert made and made[0]["fault_count"] == 0, "a request that never ends does not keep the check from its end"
    assert seen == _events(two, CID) + _events(two, LATER)
    assert max(pieces) == 1
    assert two.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0, "no read stays open"


def test_the_rows_of_an_import_are_checked_in_pieces_and_a_wrong_one_is_named(tmp_path):
    root, path = _items(tmp_path, values={"title": "One", "count": 3})
    manifest = collections.load_manifest(root, path)
    for number in range(5):
        (root / manifest.storage.source / f"Row {number}.md").write_text(record_formats.render_markdown_item(
            manifest, {"title": f"Row {number}", "count": number}, str(UUID(int=(4 << 76) | (2 << 62) | number)), "Body\n"))
    with _capture(tmp_path, root, path) as (audit, captured), _connection() as conn:
        conn.execute("BEGIN")
        legacy_import.import_legacy_collection(conn, captured, audit=audit, context=CONTEXT)
        at, pieces = history.Position(), 1
        while not history.verify_piece(conn, CID, at, stop=lambda: True):
            pieces += 1
        assert pieces > 6, "one row for each piece"
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='version_identity'").fetchall():
            conn.execute(f'DROP TRIGGER "{name}"')
        conn.execute("UPDATE version_identity SET payload_hash=? WHERE row_id=(SELECT MAX(row_id) FROM version_identity)", ("0" * 64,))
        at = history.Position()
        with pytest.raises(chain.StoreChainError) as refused:
            while not history.verify_piece(conn, CID, at, stop=lambda: True):
                pass
        assert refused.value.commit_seq == 1


def test_a_check_is_due_once_a_day_and_a_late_one_is_told(two, quick, monkeypatch):
    assert history_check.due(None, 0.0) and history_check.status(two.root)["last_finished"] is None
    made = history_check.check_now(two.root)
    at = made["finished_at"]
    monkeypatch.setattr(history_check, "_KEPT", {})  # a restart
    kept = history_check._record(two.root)
    assert not history_check.due(kept, at + 1) and history_check.due(kept, at + history_check.DUE_SECONDS)
    assert history_check.due(kept, at - 60), "a clock that was wrong does not keep it off"
    assert not history_check.status(two.root)["is_overdue"]
    monkeypatch.setattr(history_check, "time", SimpleNamespace(time=lambda: at + history_check.OVERDUE_SECONDS + 1))
    assert history_check.status(two.root)["is_overdue"]


def test_a_record_that_cannot_be_written_still_stands_in_this_process(two, quick, monkeypatch):
    def refuse(*_args, **_options):
        raise OSError("full")

    monkeypatch.setattr(history_check.private_state, "write_record", refuse)
    history_check.check_now(two.root)
    assert history_check.status(two.root)["last_finished"]


def test_a_vault_without_a_store_has_nothing_to_check(tmp_path, quick):
    assert history_check.check_now(tmp_path) is None
