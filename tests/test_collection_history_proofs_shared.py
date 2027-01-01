"""Readers of one writer tenure share the finished proof of a collection's history, and only while it still holds.

Each read beside the store thread has a release cache of its own, so a proof kept there ended with the request, and
every inspection decoded every row again. These tests count the events that an inspection verifies.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from test_collection_store_service import CID, call
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)

from evermatter.collection_store import connection, governance, history, runtime


@pytest.fixture
def verified(monkeypatch):
    """The transaction ids that `verify_event` is asked about."""
    seen, real = [], history.verify_event

    def counted(conn, txn, **kwargs):
        seen.append(txn["txn_id"])
        return real(conn, txn, **kwargs)

    monkeypatch.setattr(history, "verify_event", counted)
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
    assert _inspect(root) == first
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
