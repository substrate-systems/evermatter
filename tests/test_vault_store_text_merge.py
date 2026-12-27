"""The store's full-text indexes are merged in the background, and answer the same before, during and after."""

# ruff: noqa: F811
from __future__ import annotations

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import put, rows, stored, writer  # noqa: F401
from test_vault_store_rederive import served_store, store_writer  # noqa: F401

from evermatter.collection_store import runtime
from evermatter.vault_store import rederive, text_merge, write

PAGES = [f"Knowledge Base/Notes/Lamp {number}.md" for number in range(12)]
MATCH = "SELECT rowid FROM tri WHERE tri MATCH '\"lantern\"' ORDER BY rowid"


def body(number, turn):
    words = " ".join(f"beacon{number}x{turn}x{word}" for word in range(300))
    return f"# Lamp {number}\n\nThe lantern burns. {words}\n".encode()


@pytest.fixture
def worn(stored, writer, monkeypatch):
    """A store whose pages were each derived several times, so its indexes hold the old entries too."""
    monkeypatch.setattr(text_merge, "SMALL_ENTRIES", 5)
    for turn in range(4):
        for number, path in enumerate(PAGES):
            write.commit(writer, put(path, body(number, turn)))
    return stored


def segments(root, table):
    return rows(root, f"SELECT COUNT(DISTINCT segid) FROM {table}_idx")[0][0]


def size(root, table):
    return rows(root, f"SELECT SUM(LENGTH(block)) FROM {table}_data")[0][0]


def merge_all(writer, between=lambda: None):
    merging, merged, now = text_merge.Merging(), [], 0.0
    while merging.look(writer.connection, now):
        merged.append(merging.table)
        for _step in range(500):
            if text_merge.step(writer, merging) == rederive.IDLE:
                break
            between()
        else:
            raise AssertionError("the merge never ended")
        merging.look_at = 0.0
        assert merged.count(merged[-1]) == 1, "a merged index needs no second merge"
    return merged


def test_a_worn_index_becomes_one_segment_and_answers_the_same(worn, writer):
    before, revision = rows(worn, MATCH), rows(worn, "SELECT revision FROM store_mode")
    assert len(before) >= len(PAGES) and segments(worn, "tri") > 1
    old = size(worn, "tri")
    seen = []

    merged = merge_all(writer, between=lambda: seen.append(rows(worn, MATCH)))

    assert "tri" in merged
    assert segments(worn, "tri") == 1
    assert size(worn, "tri") < old * 0.6, "the old entries are gone"
    assert seen and all(answer == before for answer in seen)
    assert rows(worn, MATCH) == before
    assert rows(worn, "SELECT revision FROM store_mode") == revision
    writer.connection.execute("INSERT INTO tri(tri, rank) VALUES('integrity-check', 0)")


def test_a_page_saved_during_a_merge_is_found_and_the_merge_ends(worn, writer, monkeypatch):
    monkeypatch.setattr(text_merge, "STEP_PAGES", 1)
    late = []

    def save_once():
        if not late:
            late.append("Knowledge Base/Notes/Late lamp.md")
            write.commit(writer, put(late[0], body(99, 0)))

    before = len(rows(worn, MATCH))
    merge_all(writer, between=save_once)
    assert late and len(rows(worn, MATCH)) == before + 1


def test_a_small_or_merged_index_is_left_alone(stored, writer):
    merging = text_merge.Merging()
    assert not merging.look(writer.connection, 0.0)
    assert merging.look_at == text_merge.LOOK_SECONDS


def test_the_store_thread_merges_a_worn_index_and_then_rests(served_store, monkeypatch):
    monkeypatch.setattr(text_merge, "SMALL_ENTRIES", 5)
    root = served_store.root
    # The fixture's store has no migrated pages, so the index gets its rows directly.
    with store_writer(root) as bound:
        for turn in range(4):
            for number in range(len(PAGES)):
                with bound.handle.transaction() as tx:
                    tx.execute("DELETE FROM tri WHERE rowid = ?", (number + 1,))
                    tx.execute("INSERT INTO tri(rowid, title_lower, body_lower) VALUES (?, ?, ?)",
                               (number + 1, f"lamp {number}", body(number, turn).decode().lower()))
    before = rows(root, MATCH)
    assert len(before) == len(PAGES) and segments(root, "tri") > 1
    served_store._merging = None

    waits = []
    while len(waits) < 500 and (not waits or waits[-1] != text_merge.LOOK_SECONDS):
        waits.append(runtime.StoreServer._merge_tick(served_store))

    assert waits[-1] == text_merge.LOOK_SECONDS and len(waits) > 2
    assert segments(root, "tri") == 1 and rows(root, MATCH) == before
    assert runtime.StoreServer._merge_tick(served_store) == text_merge.LOOK_SECONDS
