"""Readers of one writer tenure share the finished proof of a collection's history, and only while it still holds.

Each read beside the store thread has a release cache of its own, so a proof kept there ended with the request, and
every inspection decoded every row again. These tests count the events that an inspection verifies.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing

import pytest
from test_collection_store_service import CID, _until, call
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)

from evermatter.collection_store import chain, connection, governance, history, runtime, typed_storage


@pytest.fixture
def verified(service, monkeypatch):  # noqa: F811
    """The transaction ids that `verify_event` is asked about, once the start's own pass over the histories is over."""
    _until(lambda: runtime._server(service.root)._proofs_rest > 0)
    seen, real = [], history.verify_event

    def counted(conn, txn, **kwargs):
        seen.append(txn["txn_id"])
        return real(conn, txn, **kwargs)

    monkeypatch.setattr(history, "verify_event", counted)

    # A reader that opens while a commit of an idle step is in flight shares nothing, and would count as a fault here.
    ask = governance.KeptProjections.clock

    def settled(self, conn):
        ends = time.monotonic() + 30
        while (clock := ask(self, conn)) is None and time.monotonic() < ends:
            time.sleep(0.005)
        return clock

    monkeypatch.setattr(governance.KeptProjections, "clock", settled)
    return seen


def _inspect(root):
    return call(root, "record_memory", action="inspect", collection=CID)


def _append(root, title):
    return call(root, "record_memory", action="append", collection=CID, item={"title": title}, why="another row")


def _kept(service):
    return runtime._server(service.root).manager._collection_store._handle.kept_projections


def _alter(root, *statements):
    """Commit through a connection that the writer does not manage."""
    with closing(sqlite3.connect(connection.store_path(root))) as other:
        for statement in statements:
            other.execute(statement)
        other.commit()


def test_an_inspection_verifies_only_the_events_that_no_earlier_reader_proved(service, verified):
    root = service.root
    first = _inspect(root)
    del verified[:]
    again = _inspect(root)
    # The idle steps publish summary pages meanwhile, so only that count may differ.
    assert {**again, "projection": None} == {**first, "projection": None}
    assert verified == []
    _append(root, "Second")
    del verified[:]
    after = _inspect(root)
    assert after["audit"]["status"] == "ok" and after["coverage"]["committed"] == first["coverage"]["committed"] + 1
    assert verified == [], "the commit verified its own event, and the readers take that proof"


def test_a_dropped_proof_is_made_again_and_then_shared(service, verified):
    root = service.root
    _inspect(root)
    _kept(service).drop_events()
    del verified[:]
    _inspect(root)
    assert verified and len(verified) == len(set(verified))
    del verified[:]
    _inspect(root)
    assert verified == []


def test_history_altered_beside_the_writer_is_refused_though_an_earlier_reader_proved_it(service):
    root = service.root
    _inspect(root)
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        triggers = [name for (name,) in reader.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_effects' AND sql LIKE '%BEFORE UPDATE%'")]
    _alter(root, *(f'DROP TRIGGER "{name}"' for name in triggers),
           "UPDATE audit_effects SET hash_after='" + "0" * 64 + "'")
    with pytest.raises(Exception, match="(?i)histor|integrity|corrupt|verif|differs"):
        _inspect(root)


@pytest.mark.parametrize("made", ["another head", "a later commit", "another schema"])
def test_a_snapshot_takes_no_proof_of_a_history_that_it_does_not_hold(service, made):
    root = service.root
    _inspect(root)
    kept = _kept(service)
    (proof, (sequence, head, schema)), _newest = kept.events(CID, kept._clock)
    kept.drop_events()
    kept.keep_events(CID, proof, {"another head": (sequence, "0" * 64, schema),
                                  "a later commit": (sequence + 1, head, schema),
                                  "another schema": (sequence, head, schema + 1)}[made])
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        reader.execute("BEGIN")
        proofs = history.PrefixProofs()
        governance.KeptView(kept, reader, kept._clock).adopt_events(CID, proofs)
        assert proofs.store == (0, None) and not proofs.collections


def test_a_reader_from_before_a_drop_neither_takes_nor_leaves_a_proof(service):
    root = service.root
    _inspect(root)
    kept = _kept(service)
    early = kept._clock
    (proof, made), _newest = kept.events(CID, early)
    kept.drop_events()
    kept.keep_events(CID, proof, made, early)
    assert kept.events(CID, kept._clock) == (None, None)
    kept.keep_events(CID, proof, made, kept._clock)
    assert kept.events(CID, early) == (None, None)
    assert kept.events(CID, kept._clock)[0] == (proof, made)


def test_a_rolled_back_write_leaves_the_readers_their_proof(service, verified, monkeypatch):
    root = service.root
    _inspect(root)
    prepare, undone = governance.ReleaseCache.prepare, []

    def failing(self, *args, **kwargs):
        if self.pending:  # The transaction has written its rows and its event, and nothing has committed.
            undone.append(tuple(self.pending))
            raise RuntimeError("undone")
        return prepare(self, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(governance.ReleaseCache, "prepare", failing)
        with pytest.raises(Exception):  # noqa: B017 - the wording of the refusal is another test's subject
            _append(root, "Never kept")
    assert undone
    del verified[:]
    assert _inspect(root)["coverage"]["committed"] == 1
    assert verified == []


def _forget(service):
    """Leave the service as a start does: no thread holds a proof of any history."""
    server = runtime._server(service.root)
    server.call(lambda: server.manager._collection_store._handle.release_cache._forget_events(), read_only=True)
    return server


def _ahead(server, **kwargs):
    return server.call(lambda: server.manager._collection_store._handle.release_cache.prove_histories(**kwargs),
                       read_only=True)


def test_a_start_proves_each_history_before_anyone_asks(service, verified):
    root = service.root
    _append(root, "Second")
    server = _forget(service)
    del verified[:]
    server._proofs_rest = server._ticks["proofs"] = 0.0
    _until(lambda: _kept(service).proved(CID))
    _until(lambda: server._proofs_rest > time.monotonic())
    assert verified
    del verified[:]
    assert _inspect(root)["audit"]["status"] == "ok"
    assert verified == [], "the request found the proof that the idle step made"


def test_a_step_that_gives_way_goes_on_where_it_ended(service, verified):
    root = service.root
    for title in ("Second", "Third", "Fourth"):
        _append(root, title)
    server = _forget(service)
    del verified[:]
    steps = 0
    while True:
        seen = len(verified)
        try:
            _ahead(server, pause=lambda seen=seen: len(verified) > seen)
            break
        except history.Paused:
            steps += 1
            assert not _kept(service).proved(CID), "no reader takes a part of a pass"
    assert steps >= 3
    assert verified and len(verified) == len(set(verified))
    assert _kept(service).proved(CID)


@pytest.mark.parametrize("fault", [chain.StoreChainError(1, "altered"), typed_storage.TypedStorageError("no payload")],
                         ids=["altered", "no payload"])
def test_a_history_that_fails_its_check_is_left_to_the_request_that_reads_it(service, monkeypatch, fault):
    root = service.root
    _until(lambda: runtime._server(root)._proofs_rest > 0)
    server, checked = runtime._server(root), []

    def refused(_conn, cid, **_kwargs):
        checked.append(cid)
        raise fault

    def passes(count):
        """The checks of ``count`` passes after a start, in one turn of the store thread, since its other steps check too."""
        cache = server.manager._collection_store._handle.release_cache
        cache._forget_events()
        del checked[:]
        for _ in range(count):
            cache.prove_histories(pause=lambda: False)
        return checked.count(CID)

    with monkeypatch.context() as patched:
        patched.setattr(history, "verify", refused)
        assert server.call(lambda: passes(2), read_only=True) == 1, "the next step passes over it, whatever its check costs"
        assert server.call(lambda: passes(1), read_only=True) == 1, "a new start checks it again"
    assert not _kept(service).proved(CID)


def test_a_schema_change_during_the_pass_voids_its_proof(service, monkeypatch):
    root = service.root
    _until(lambda: runtime._server(root)._proofs_rest > 0)
    server, real = _forget(service), history.verify

    def verify(conn, cid, **kwargs):
        through = real(conn, cid, **kwargs)
        _alter(root, "CREATE TABLE beside (x INTEGER)")
        return through

    with monkeypatch.context() as patched:
        patched.setattr(history, "verify", verify)
        _ahead(server, pause=lambda: False)
    kept = _kept(service)
    assert kept.proved(CID)
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        reader.execute("BEGIN")
        proofs = history.PrefixProofs()
        governance.KeptView(kept, reader, kept._clock).adopt_events(CID, proofs)
        assert not proofs.collections
