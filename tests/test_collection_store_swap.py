"""The swap that puts a new collection store in place of the live one, at each point where it can stop."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shutil
import sqlite3
import time
from contextlib import closing, contextmanager, nullcontext
from types import SimpleNamespace

import pytest

from evermatter import held_fs
from evermatter.collection_store import (
    admission,
    authority,
    connection,
    handoff_state,
    migration,
    replica,
    schema,
    takeover,
    tokens,
)
from evermatter.kbdir import kb_dirname
from evermatter.vault_store import default_migration

LIVE = "collections.sqlite"


class Killed(BaseException):
    """A stop that no handler of the swap may treat as an ordinary failure."""


def write_store(path, name):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE store(name TEXT)")
        conn.execute("INSERT INTO store VALUES (?)", (name,))
        conn.commit()


def name_of(path):
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT name FROM store").fetchone()[0]


@pytest.fixture
def session(tmp_path):
    root, state = tmp_path / "vault", tmp_path / "state"
    root.mkdir()
    state.mkdir()
    write_store(state / LIVE, "predecessor")
    write_store(state / "staged.sqlite", "successor")
    with held_fs.acquire(tmp_path).require() as fs, fs.parent("state", access="mutate").require() as directory:
        yield SimpleNamespace(root=root, path=state / LIVE, state_fs=fs, state_directory=directory)


def superseded(session):
    return sorted(session.path.parent.glob(LIVE + takeover.SUPERSEDED + "*"))


def watch(monkeypatch, session, after):
    """Call ``after(step)`` when the swap finished each step that changes a name."""
    backend = type(session.state_fs)
    for step in ("link", "rename", "unlink"):
        real = getattr(backend, step)

        def watched(*args, _real=real, _step=step, **options):
            result = _real(*args, **options)
            if result.ok:
                after(_step)
            return result

        monkeypatch.setattr(backend, step, watched)


def test_a_swap_never_leaves_the_live_name_without_a_store(session, monkeypatch):
    write_store(session.path.parent / f"{LIVE}{takeover.SUPERSEDED}{'0' * 16}", "older")
    served = []
    watch(monkeypatch, session, lambda step: served.append(name_of(session.path) if session.path.exists() else None))
    takeover.replace_live(session, "staged.sqlite", lambda: None)

    assert None not in served and served[0] == "predecessor" and served[-1] == "successor"
    assert name_of(session.path) == "successor"
    assert [name_of(path) for path in superseded(session)] == ["predecessor"]
    assert session.path.stat().st_nlink == 1


def test_a_swap_that_stopped_before_its_last_rename_superseded_nothing_and_runs_again(session, monkeypatch):
    earlier = session.path.parent / f"{LIVE}{takeover.SUPERSEDED}{'0' * 16}"
    write_store(earlier, "older")

    def stop(_step):
        raise Killed

    with monkeypatch.context() as patch:
        watch(patch, session, stop)
        with pytest.raises(Killed):
            takeover.replace_live(session, "staged.sqlite", lambda: None)
    assert name_of(session.path) == "predecessor"
    # The retry of a migration looks for the one store that an earlier swap superseded.
    assert migration._newest_superseded(session) == earlier

    takeover.replace_live(session, "staged.sqlite", lambda: None)
    assert name_of(session.path) == "successor"
    assert name_of(migration._newest_superseded(session)) == "predecessor"


def test_a_swap_without_hard_links_still_keeps_the_predecessor(session, monkeypatch):
    monkeypatch.setattr(session.state_fs, "capabilities",
                        dataclasses.replace(session.state_fs.capabilities, hard_link=False))
    takeover.replace_live(session, "staged.sqlite", lambda: None)
    assert name_of(session.path) == "successor"
    assert [name_of(path) for path in superseded(session)] == ["predecessor"]


def test_the_records_name_a_live_store_that_a_stopped_swap_set_aside(session, monkeypatch):
    """Without hard links, or after a swap of an earlier release, only the predecessor's second name is left."""
    monkeypatch.setattr(authority, "read_marker", lambda _root: b"marker")
    monkeypatch.setattr(authority, "parse_marker", lambda _root, _raw: {"collections": {"one": {}}})
    monkeypatch.setattr(connection, "store_path", lambda _root: session.path)
    monkeypatch.setattr(handoff_state.connection, "open_head_reader", lambda path: closing(sqlite3.connect(path)).thing)
    monkeypatch.setattr(authority, "pending_create", lambda _reader: None)
    monkeypatch.setattr(default_migration.mode, "store_mode_active", lambda _root: False)
    held = {"pages": False, "collections": 1, "collections_unfinished": False}
    assert default_migration.in_store(session.root) == held

    session.path.rename(session.path.parent / f"{LIVE}{takeover.SUPERSEDED}{'0' * 16}")
    assert default_migration.in_store(session.root) == {**held, "collections_set_aside": True}


COLLECTION = "00000000-0000-4000-8000-000000000001"


def commit_import(writer):
    """Commit one transaction as a migration's import does; returns the head before it."""
    with writer.transaction() as conn:
        meta = dict(conn.execute("SELECT key, value FROM store_meta"))
        before = {"commit_seq": int(meta[schema.META_COMMIT_SEQ]), "head_hash": meta.get(schema.META_STORE_HEAD_HASH)}
        sequence, event = before["commit_seq"] + 1, "a" * 64
        conn.execute(
            "INSERT INTO txns(txn_id, transition_id, collection_id, operation, generation_before, generation_after, "
            "actor, why, receipt_json, committed_at, event_hash, commit_seq, store_head_hash) "
            "VALUES (?, ?, ?, 'legacy_import', 0, 1, 'owner', 'import', '{}', '2026-10-04T00:00:00Z', ?, ?, ?)",
            (sequence, f"{sequence:024x}", COLLECTION, event, sequence,
             tokens.store_head_hash(before["head_hash"], sequence, event)))
    return before


@pytest.fixture
def stopped_publication(tmp_path, monkeypatch, request):
    """A migration over an enrolled store, stopped after its replica took its name and before that was recorded.

    With the parameter "aside" it stops earlier, after the former replica gave up its name.
    ``run`` starts the restore that a later change of an imported file asks for, up to the swap of the two stores.
    """
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    root = tmp_path / "vault"
    (root / kb_dirname()).mkdir(parents=True)
    path = connection.store_path(root)

    def publish(writer):
        return replica.publish_replica(root, writer, authority_check=lambda: True, deadline=time.monotonic() + 20)

    with connection.open_writer(path, lease_check=lambda: True) as writer:
        assert publish(writer).status == "published"
    base = path.with_name(f"{path.name}{takeover.SUPERSEDED}{'0' * 16}")
    shutil.copyfile(path, base)
    with connection.open_writer(path, lease_check=lambda: True) as writer:
        before = commit_import(writer)
        with monkeypatch.context() as patch:
            def stop(*_args):
                raise Killed

            rename = replica._Publisher.rename

            def rename_then_stop(self, *args, **options):
                rename(self, *args, **options)
                raise Killed

            if getattr(request, "param", None) == "aside":
                patch.setattr(replica._Publisher, "rename", rename_then_stop)
            else:
                patch.setattr(replica._Publisher, "copied_intent", stop)
            with pytest.raises(Killed):
                publish(writer)
    intent = {"kind": authority.MIGRATE, "expected_marker": "marker", "base_head": before, "collections": [
        {"collection_id": COLLECTION, "manifest_path": "Work.md", "basis": "b"}]}
    monkeypatch.setattr(authority, "parse_marker", lambda *_args: {"store_id": "one"})
    monkeypatch.setattr(authority, "pending_create", lambda conn: intent if conn.execute(
        "SELECT 1 FROM txns").fetchone() else None)
    monkeypatch.setattr(authority, "intent_collection_ids", lambda _intent: {COLLECTION})
    monkeypatch.setattr(admission, "_require_fence", lambda *_args: None)
    monkeypatch.setattr(admission, "_acquired", lambda *_args: SimpleNamespace(collection_store_head=None))
    reached = []

    def swap(_session, name, _check):
        reached.append(name)
        raise Killed

    @contextmanager
    def store_writer(_token):
        with connection.open_writer(path, lease_check=lambda: True) as handle:
            yield SimpleNamespace(handle=handle)

    monkeypatch.setattr(takeover, "replace_live", swap)
    monkeypatch.setattr(admission, "_publication_authority", lambda *_args: lambda: True)
    session = SimpleNamespace(
        root=root, path=path, require=lambda _token: None, verify_custody=lambda: True, writer=store_writer,
        runtime=lambda: SimpleNamespace(retire_idle_handle=lambda: True))
    manager = SimpleNamespace(writer_authority_guard=lambda vault_root: nullcontext(), _fencing_token=1)
    fence_client = SimpleNamespace(collection_store_fence=lambda: None)

    def run():
        migration._restore(session, manager, fence_client, b"marker", ["Work.md"])

    return SimpleNamespace(
        run=run, root=root, path=path, base=base, reached=reached, replica=replica.replica_path(root))


def change_ready_record(path, **changes):
    with closing(sqlite3.connect(path)) as conn, conn:
        key = schema.META_PENDING_REPLICA_PUBLICATION
        (raw,) = conn.execute("SELECT value FROM store_meta WHERE key = ?", (key,)).fetchone()
        conn.execute("UPDATE store_meta SET value = ? WHERE key = ?", (json.dumps({**json.loads(raw), **changes}), key))


def test_a_changed_file_after_a_stopped_publication_does_not_block_the_restore(stopped_publication):
    """The installed replica is the migration's own, which only its ready record says until the publication ends."""
    with pytest.raises(Killed):
        stopped_publication.run()
    assert stopped_publication.reached == [stopped_publication.base.name]


READY_RECORDS_OF_ANOTHER = [
    {"phase": "staging"}, {"store_id": "00000000-0000-4000-8000-000000000009"},
    {"instance_id": "00000000-0000-4000-8000-000000000009"}, {"head_hash": "c" * 64}, {"sha256": "d" * 64},
]


@pytest.mark.parametrize("changes", READY_RECORDS_OF_ANOTHER)
def test_a_ready_record_of_another_store_or_head_vouches_for_no_replica(stopped_publication, changes):
    change_ready_record(stopped_publication.path, **changes)
    with pytest.raises(connection.CollectionStoreError) as error:
        stopped_publication.run()
    assert error.value.code == takeover.SYNC_PENDING and stopped_publication.reached == []


def replica_files(stopped):
    return sorted(path for path in stopped.replica.parent.rglob("*") if path.is_file())


@pytest.mark.parametrize("stopped_publication", ["aside"], indirect=True)
def test_a_changed_file_after_a_publication_stopped_between_its_renames_does_not_block_the_restore(stopped_publication):
    """No replica has the name then, and the vault never brings another one: the former one takes its name back."""
    (aside, stage) = replica_files(stopped_publication)
    former = aside.read_bytes()
    with pytest.raises(Killed):
        stopped_publication.run()
    assert stopped_publication.reached == [stopped_publication.base.name]
    assert stopped_publication.replica.read_bytes() == former
    assert replica_files(stopped_publication) == sorted([stage, stopped_publication.replica])


@pytest.mark.parametrize("stopped_publication", ["aside"], indirect=True)
@pytest.mark.parametrize("foreign", [True, False], ids=["unproved-head", "known-head"])
def test_a_stopped_swap_checks_the_recorded_head_before_moving_the_replica(stopped_publication, monkeypatch, foreign):
    stopped = stopped_publication
    with closing(sqlite3.connect(stopped.base.as_uri() + "?immutable=1", uri=True)) as reader:
        instance, = reader.execute("SELECT value FROM store_meta WHERE key=?", (schema.META_INSTANCE_ID,)).fetchone()
        seq, head = migration.chain.verify_store_chain(reader)
    recorded = SimpleNamespace(instance_id=instance, commit_seq=seq + foreign, head_hash="f" * 64 if foreign else head)
    monkeypatch.setattr(admission, "_acquired", lambda *_args: SimpleNamespace(collection_store_head=recorded))
    before = {path: path.read_bytes() for path in replica_files(stopped)}
    live, base = stopped.path.stat(), stopped.base.stat()

    if foreign:
        with pytest.raises(connection.CollectionStoreError) as error:
            stopped.run()
        assert error.value.code == takeover.SYNC_PENDING and "wait for the vault replica" in str(error.value)
        assert not stopped.replica.exists()
        assert {path: path.read_bytes() for path in replica_files(stopped)} == before
        assert stopped.path.stat().st_ino == live.st_ino and stopped.base.stat().st_ino == base.st_ino
        assert stopped.reached == []
    else:
        with pytest.raises(Killed):
            stopped.run()
        assert stopped.reached == [stopped.base.name]
        assert stopped.replica.read_bytes() == next(iter(before.values()))


@pytest.mark.parametrize("stopped_publication", ["aside"], indirect=True)
def test_a_replica_set_aside_that_this_store_did_not_publish_stays_and_the_refusal_says_so(stopped_publication):
    (aside, stage) = replica_files(stopped_publication)
    aside.write_bytes(b"another host's replica")
    with pytest.raises(connection.CollectionStoreError) as error:
        stopped_publication.run()
    assert error.value.code == takeover.SYNC_PENDING and stopped_publication.reached == []
    assert "set aside" in str(error.value) and "is not the one" in str(error.value)
    assert replica_files(stopped_publication) == [aside, stage]
    assert aside.read_bytes() == b"another host's replica"


def test_a_first_import_adopts_the_replica_that_its_stopped_publication_installed(stopped_publication):
    """Fresh staging that replaces the stopped store must know that replica, or it records a divergence."""
    adopted = migration._adopted_replica(stopped_publication.root, stopped_publication.path)
    assert adopted == hashlib.sha256(stopped_publication.replica.read_bytes()).hexdigest()


@pytest.mark.parametrize("changes", READY_RECORDS_OF_ANOTHER)
def test_a_first_import_adopts_no_replica_that_another_store_or_head_made_ready(stopped_publication, changes):
    change_ready_record(stopped_publication.path, **changes)
    assert migration._adopted_replica(stopped_publication.root, stopped_publication.path) is None


def test_a_replica_that_the_stopped_publication_did_not_install_still_blocks_the_restore(stopped_publication):
    stopped_publication.replica.write_bytes(b"another host's replica")
    with pytest.raises(connection.CollectionStoreError) as error:
        stopped_publication.run()
    assert error.value.code == takeover.SYNC_PENDING and stopped_publication.reached == []
