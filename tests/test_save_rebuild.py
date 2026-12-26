"""The withdrawal replays what the canonical histories say both writers saved."""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import GAMMA, MOORINGS, MOORINGS_ID, body, commit, spoil
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import mode, save_rebuild, save_rebuild_vectors, save_route
from evermatter.collection_store import chain, date_index, reference_index
from evermatter.vault_store import derivation, verify

COMMAND = "add_observation"
# Each statement removes or corrupts a projection of a page in the withdrawn interval.
PAGE_FAULTS = {
    "pages": "UPDATE pages SET title = 'Wrong title' WHERE path = ?",
    "wikilink_keys": "DELETE FROM wikilink_keys WHERE path = ?",
    "graph_nodes": "UPDATE graph_nodes SET text = 'Wrong graph text' WHERE path = ?",
    "graph_edges": "DELETE FROM graph_edges WHERE source_path = ?",
    "inbound_links": "DELETE FROM inbound_links WHERE source_path = ?",
    "title_fts": "DELETE FROM title_fts WHERE rowid IN (SELECT rowid FROM pages WHERE path = ?)",
    "tri": "DELETE FROM tri WHERE rowid IN (SELECT rowid FROM pages WHERE path = ?)",
}


def _open(writer, epoch="first") -> bool:  # noqa: F811
    with writer.handle.transaction(collection_free=True) as tx:
        return save_rebuild.open_window(tx, COMMAND, epoch)


def _window(writer):  # noqa: F811
    return save_rebuild._windows(writer.connection)[COMMAND]


def _withdraw(writer, state=None):  # noqa: F811
    return save_rebuild.stage(writer, COMMAND, lambda _root, _command: state)


def _replay(writer):  # noqa: F811
    while _withdraw(writer):
        derivation.drain(writer.root, writer)


def _backup(writer, target):  # noqa: F811
    with closing(sqlite3.connect(target)) as exact:
        writer.connection.backup(exact)


def _vector_turns_on_fixture_writer(writer, monkeypatch):  # noqa: F811
    """Keep vector progress on the fixture writer instead of a second thread."""
    def persist(_root, command, window, through):
        with writer.handle.transaction(collection_free=True) as tx:
            window.vector_through = through
            save_rebuild._keep(tx, command, window)

    monkeypatch.setattr(save_rebuild, "watching", lambda _root: True)
    monkeypatch.setattr(save_rebuild, "record_vectors", persist)


def test_opening_is_kept_once_and_only_the_withdrawn_interval_is_replayed(stored, writer, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(save_rebuild, "PAGE_BATCH", 1)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    assert _open(writer)
    opened = _window(writer)
    commit(writer, COMMAND, GAMMA, body("Gamma log", "Notes from [[Alpha]]."))
    commit(writer, "python", ALPHA, body("Alpha", "The other writer updated [[Gamma log]].").replace(
        b"type: note", b"type: note\nrelated: ['[[Gamma log]]']"))
    assert _open(writer)
    assert _window(writer) == opened
    derivation.drain(stored, writer)

    expected = tmp_path / "python.sqlite"
    _backup(writer, expected)
    def compare():
        return verify.compare_tables(writer.connection, expected, only=PAGE_FAULTS)

    assert set(compare().tables) == PAGE_FAULTS.keys()
    assert compare().differences == ()
    for table, fault in PAGE_FAULTS.items():
        spoil(writer, (fault, (ALPHA,)))
        assert table in {diff.table for diff in compare().differences}

    # The first turn persists the upper endpoint. The second hands on the first batch.
    assert _withdraw(writer)
    withdrawn = _window(writer)
    assert withdrawn.audit_end > opened.audit_start
    assert not _open(writer, "next")
    assert _withdraw(writer)
    queued = _window(writer)
    assert queued.audit_through > opened.audit_start
    # A worker that only has the store takes up that cursor. No audit entry or authored byte changes.
    before = save_rebuild._heads(writer.connection)
    _replay(writer)
    assert save_rebuild._heads(writer.connection) == before
    assert _window(writer).audit_through == withdrawn.audit_end
    assert compare().differences == ()
    print(f"PAGE-COMPARISON tables={len(PAGE_FAULTS)} faults_seen={len(PAGE_FAULTS)}")


def test_a_row_the_other_writer_saved_gets_its_date_and_references_again(stored, writer):  # noqa: F811
    from test_collection_store_writer import CID, KEY, manifest_text

    dated = manifest_text().replace(CID, MOORINGS_ID).replace(
        "storage:", "dated: {starts: seen}\nstorage:"
    ).replace("    count: {type: integer}\n",
              "    count: {type: integer}\n    seen: {type: date}\n    related: {type: link}\n")
    writer.create_collection(MOORINGS, dated, why="Set up the invented collection.", scaffold=False)
    while writer.migrate_typed_encoding(MOORINGS_ID) == "building":
        pass
    assert _open(writer)
    assert MOORINGS_ID in _window(writer).collection_start
    writer.append_record(MOORINGS_ID, item={"title": "Pilot boat", "seen": "2030-01-02", "related": "[[Alpha]]"},
                         item_key=KEY, why="Record the invented sighting.")
    writer.backfill_derived(MOORINGS_ID)
    queries = (
        "SELECT * FROM item_dates WHERE collection_id = ? ORDER BY row_id",
        "SELECT * FROM item_references WHERE collection_id = ? ORDER BY row_id, field_path, match",
    )

    def contents(query):
        return writer.connection.execute(query, (MOORINGS_ID,)).fetchall()

    expected = [contents(query) for query in queries]
    assert all(expected)
    with writer.handle.transaction() as tx:
        # The collection that the vault was migrated with has a row of the same key.
        (row_id,) = tx.execute("SELECT row_id FROM item_rows WHERE collection_id = ? AND item_key = ?",
                               (MOORINGS_ID, KEY)).fetchone()
        date_index.forget(tx, row_id)
        reference_index.forget(tx, row_id)
    assert [contents(query) for query in queries] == [[], []]
    before = chain.verify_store_chain(writer.connection)
    _replay(writer)
    assert [contents(query) for query in queries] == expected
    assert chain.verify_store_chain(writer.connection) == before
    print(f"ROW-COMPARISON tables={len(queries)} faults_seen={len(queries)}")


def test_withdrawal_rebuilds_totals_without_subtracting_a_retraction_twice(stored, writer):  # noqa: F811
    from test_collection_rollups import DAILY, manifest
    from test_collection_store_writer import KEY, OTHER

    writer.create_collection(MOORINGS, manifest(rollups={"daily": DAILY}, cid=MOORINGS_ID),
                             why="Set up totals for invented readings.", scaffold=False)
    assert _open(writer)
    for key, name, value in ((KEY, "red", 10), (OTHER, "green", 20)):
        # Without its own offset, a reading in UTC has no local day and stands in no total.
        writer.append_record(MOORINGS_ID, item={"id": name, "start": "2030-01-02T10:00:00Z", "utc_offset": "+00:00",
                                                "calories": value}, item_key=key, why="Save an invented reading.")
    container, version = writer.current_guards(MOORINGS_ID, KEY)
    writer.retract_record(MOORINGS_ID, item_key=KEY, expected_container_hash=container,
                          expected_item_version=version, why="Retract one invented reading.")
    queries = (
        "SELECT * FROM rollup_buckets ORDER BY rollup_id, bucket, groups",
        "SELECT * FROM rollup_members ORDER BY rollup_id, bucket, groups, row_id",
    )
    expected = [writer.connection.execute(query).fetchall() for query in queries]
    assert all(expected)
    spoil(writer, ("DELETE FROM rollup_buckets", ()), ("DELETE FROM rollup_members", ()))
    assert [writer.connection.execute(query).fetchall() for query in queries] != expected
    _replay(writer)
    assert _window(writer).rollups_done
    assert [writer.connection.execute(query).fetchall() for query in queries] == expected


def test_vectors_are_reencoded_even_with_a_current_stamp(stored, writer, monkeypatch):  # noqa: F811
    from test_vault_store_embeddings import HARBOUR, catch_up, index_of, install_encoder

    from evermatter import readiness

    encoder = install_encoder(monkeypatch)
    try:
        assert _open(writer)
        commit(writer, COMMAND, ALPHA, HARBOUR)
        derivation.drain(stored, writer)
        catch_up(stored)
        index = index_of(stored)
        stamp = index.store_stamps([ALPHA])[ALPHA]
        sql = "SELECT chunk_idx, chunk_text, vector FROM chunks WHERE file_path = ? ORDER BY chunk_idx"
        with closing(sqlite3.connect(index.path)) as db, db:
            expected = db.execute(sql, (ALPHA,)).fetchall()
            assert expected
            db.execute("UPDATE chunks SET vector = zeroblob(length(vector)) WHERE file_path = ?", (ALPHA,))
            assert db.execute(sql, (ALPHA,)).fetchall() != expected
        index.record_store_stamps({ALPHA: stamp})
        _replay(writer)
        assert _window(writer).vector_through == _window(writer).audit_start

        _vector_turns_on_fixture_writer(writer, monkeypatch)
        encoder.texts.clear()
        report = save_rebuild_vectors.turn(stored, index, None, 4, 4)
        assert report.embedded == 1 and report.owed == 0
        assert encoder.texts
        assert _window(writer).vector_through == _window(writer).audit_end
        with closing(sqlite3.connect(index.path)) as db:
            assert db.execute(sql, (ALPHA,)).fetchall() == expected
        print("VECTOR-COMPARISON tables=1 faults_seen=1")
    finally:
        readiness.reset()


def test_a_switch_cycle_between_turns_still_ends_the_opening(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("EVERMATTER_SAVE_AUDIT", "on")
    monkeypatch.setattr(save_route.connection, "wal_reset_fixed", lambda *_: True)
    save_route.switch([COMMAND], "on")
    first = mode.read_config().get("save_core_epochs", {}).get(COMMAND)
    assert first, "the owner switch left no opening identity"
    save_route.switch([COMMAND], "on")
    assert mode.read_config()["save_core_epochs"][COMMAND] == first
    save_route.switch([COMMAND], "off")
    save_route.switch([COMMAND], "on")
    assert mode.read_config()["save_core_epochs"][COMMAND] != first


@pytest.mark.parametrize("saves", [10, 1_000, 10_000])
@pytest.mark.skipif(not os.environ.get("EVERMATTER_MEASURE_SAVE_REBUILD"),
                    reason="Run the invented-vault measurement explicitly on a runner.")
def test_measure_page_rebuild(stored, writer, saves, monkeypatch):  # noqa: F811
    """Time withdrawal of one generated page per save, with optional vector and due passes."""
    from evermatter import due_state, readiness

    full = bool(os.environ.get("EVERMATTER_MEASURE_FULL_SAVE_REBUILD"))
    if full:
        from test_vault_store_embeddings import index_of, install_encoder

        install_encoder(monkeypatch)
        _vector_turns_on_fixture_writer(writer, monkeypatch)
    else:
        monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    assert _open(writer)
    for count in range(saves):
        title = f"Generated tide note {count:05}"
        rel = GAMMA.rsplit("/", 1)[0] + f"/{title}.md"
        commit(writer, "invented_save", rel, body(title, "An invented observation about a tide."))
        if (count + 1) % 128 == 0:
            derivation.drain(stored, writer)
    derivation.drain(stored, writer)
    began = time.perf_counter()
    _replay(writer)
    page_seconds = time.perf_counter() - began
    coverage = "page-queue"
    if full:
        try:
            index = index_of(stored)
            for _ in range(saves + 1):
                turn = save_rebuild_vectors.turn(stored, index, None, 32, 16)
                if turn is None:
                    break
                assert turn.blocked is None and not turn.owed, turn
            assert _window(writer).vector_through == _window(writer).audit_end
            due_state.reconcile(stored)
            assert due_state.load(stored) is not None
            coverage = "page-vector-due-with-fixture-encoder"
        finally:
            readiness.reset()
    seconds = time.perf_counter() - began
    replayed = _window(writer).audit_end - _window(writer).audit_start
    assert replayed == saves
    assert writer.connection.execute("SELECT COUNT(*) FROM store_derivation_queue").fetchone() == (0,)
    print(f"REBUILD pages={replayed} saves={saves} seconds={seconds:.3f} "
          f"page_seconds={page_seconds:.3f} workload={coverage}")
