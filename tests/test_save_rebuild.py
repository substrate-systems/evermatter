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

from evermatter import save_rebuild
from evermatter.collection_store import chain, date_index
from evermatter.vault_store import derivation, verify

COMMAND = "add_observation"
# Tables owned by the page derivation queue, compared whole by the store migration checker.
PAGE_TABLES = frozenset({"pages", "wikilink_keys", "graph_nodes", "graph_edges", "inbound_links", "title_fts", "tri"})


def _open(writer, epoch="first") -> bool:
    with writer.handle.transaction(collection_free=True) as tx:
        return save_rebuild.open_window(tx, COMMAND, epoch)


def _window(writer):
    return save_rebuild._windows(writer.connection)[COMMAND]


def _withdraw(writer, state=None):
    return save_rebuild.stage(writer, COMMAND, lambda _command: state)


def _replay(writer):
    while _withdraw(writer):
        derivation.drain(writer.root, writer)


def _backup(writer, target):
    with closing(sqlite3.connect(target)) as exact:
        writer.connection.backup(exact)


def test_opening_is_kept_once_and_only_the_withdrawn_interval_is_replayed(stored, writer, tmp_path, monkeypatch):
    monkeypatch.setattr(save_rebuild, "PAGE_BATCH", 1)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    assert _open(writer)
    opened = _window(writer)
    commit(writer, COMMAND, GAMMA, body("Gamma log", "Notes from [[Alpha]]."))
    commit(writer, "python", ALPHA, body("Alpha", "The other writer updated [[Gamma log]]."))
    assert _open(writer)
    assert _window(writer) == opened
    derivation.drain(stored, writer)

    expected = tmp_path / "python.sqlite"
    _backup(writer, expected)
    def compare():
        return verify.compare_tables(writer.connection, expected, only=PAGE_TABLES)

    assert set(compare().tables) == PAGE_TABLES
    assert compare().differences == ()
    spoil(writer, ("DELETE FROM pages WHERE path = ?", (ALPHA,)))
    assert "pages" in {diff.table for diff in compare().differences}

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


def test_a_row_the_other_writer_saved_gets_its_date_again(stored, writer):
    from test_collection_store_writer import CID, KEY, manifest_text

    dated = manifest_text().replace(CID, MOORINGS_ID).replace(
        "storage:", "dated: {starts: seen}\nstorage:"
    ).replace("    count: {type: integer}\n", "    count: {type: integer}\n    seen: {type: date}\n")
    writer.create_collection(MOORINGS, dated, why="Set up the invented collection.", scaffold=False)
    while writer.migrate_typed_encoding(MOORINGS_ID) == "building":
        pass
    assert _open(writer)
    assert MOORINGS_ID in _window(writer).collection_start
    writer.append_record(MOORINGS_ID, item={"title": "Pilot boat", "seen": "2030-01-02"},
                         item_key=KEY, why="Record the invented sighting.")
    with writer.handle.transaction() as tx:
        date_index.forget(tx, tx.execute("SELECT row_id FROM item_rows WHERE item_key = ?", (KEY,)).fetchone()[0])
    sql = "SELECT starts FROM item_dates WHERE collection_id = ?"
    assert writer.connection.execute(sql, (MOORINGS_ID,)).fetchall() == []
    before = chain.verify_store_chain(writer.connection)
    _replay(writer)
    assert writer.connection.execute(sql, (MOORINGS_ID,)).fetchall() == [("2030-01-02",)]
    assert chain.verify_store_chain(writer.connection) == before


def test_a_switch_cycle_between_turns_still_ends_the_opening():
    config = {}
    save_rebuild.change_switch(config, [COMMAND], "on", key="save_core")
    first = config["save_core_epochs"][COMMAND]
    save_rebuild.change_switch(config, [COMMAND], "on", key="save_core")
    assert config["save_core_epochs"][COMMAND] == first
    save_rebuild.change_switch(config, [COMMAND], "off", key="save_core")
    save_rebuild.change_switch(config, [COMMAND], "on", key="save_core")
    assert config["save_core_epochs"][COMMAND] != first


@pytest.mark.parametrize("saves", [10, 1_000, 10_000])
@pytest.mark.skipif(not os.environ.get("EVERMATTER_MEASURE_SAVE_REBUILD"),
                    reason="Run the invented-vault measurement explicitly on a runner.")
def test_measure_page_rebuild(stored, writer, saves, monkeypatch):
    """Time the queue and SQLite derivation with one new generated page per save."""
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
    seconds = time.perf_counter() - began
    replayed = _window(writer).audit_end - _window(writer).audit_start
    assert replayed == saves
    assert writer.connection.execute("SELECT COUNT(*) FROM store_derivation_queue").fetchone() == (0,)
    print(f"REBUILD pages={replayed} saves={saves} seconds={seconds:.3f} workload=page-queue")
