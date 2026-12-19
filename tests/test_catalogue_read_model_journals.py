"""The catalogue read model's follower learns what moved from journals, never from a walk.

The context catalogue journals the path of every entry write, as the lexical catalogue does, and the collection
store's transaction rows name each collection a commit landed on. These tests pin that a follower positioned
before one write reads that write's path, or that commit's collection, and nothing else.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from test_collection_store_writer import CID, create, manifest_text, store  # noqa: F401
from test_context_catalogue import INSIGHTS, _built, _page, _seed

from evermatter import context_catalogue as cc
from evermatter import lexstore
from evermatter.collection_store import connection

pytestmark = pytest.mark.skipif(not lexstore.fts5_available(), reason="SQLite build lacks FTS5")

OTHER_CID = "3cb90f18-70df-4e41-986e-2d7d7db1cadb"


def test_a_fold_of_one_page_reads_that_page_alone_from_the_journal(vault: Path) -> None:
    _seed(vault)
    catalogue = _built(vault)
    whole = cc.read_task_rows(vault)
    assert whole is not None and whole.changed is None and whole.position is not None
    assert {row.path for row in whole.rows} >= {f"{INSIGHTS}/tide-work.md", f"{INSIGHTS}/loose-end.md"}

    edited = _page(vault, "tide-work", "project: harbour-ops\n", body="A new body for the tide work.\n")
    catalogue.update(changed=[edited])

    delta = cc.read_task_rows(vault, whole.position)
    assert delta is not None and delta.changed == {edited}
    assert {row.path for row in delta.rows} == {edited}
    # Nothing moved since the delta's own position.
    assert cc.read_task_rows(vault, delta.position).changed == frozenset()


def test_a_wipe_ends_what_the_journal_vouches_for(vault: Path) -> None:
    _seed(vault)
    catalogue = _built(vault)
    before = cc.read_task_rows(vault)
    conn = sqlite3.connect(catalogue.path)
    try:
        catalogue._wipe(conn)
    finally:
        conn.close()
    after = cc.read_task_rows(vault, before.position)
    # The position before the wipe vouches for no gap, so the read is whole again.
    assert after is not None and after.changed is None and after.rows == ()


def test_a_commit_to_one_collection_names_that_collection_alone(store) -> None:  # noqa: F811
    create(store)
    store.create_collection(
        "Knowledge Base/Records/Other/_collection.md",
        manifest_text().replace("2db90f18-70df-4e41-986e-2d7d7db1caca", OTHER_CID),
        why="capture", scaffold=False,
    )
    conn = store.connection
    since = connection.pin_commit(conn)
    store.append_record(CID, item={"title": "One"}, item_key="11111111-1111-4111-8111-111111111111", why="observe")
    newest, moved = connection.collections_committed_after(conn, since, rows=64)
    assert moved == {CID}
    assert newest == connection.pin_commit(conn)
    assert connection.collections_committed_after(conn, newest, rows=64) == (newest, frozenset())
    # More rows than the bound, or a position past the store's newest row, cannot be named.
    assert connection.collections_committed_after(conn, 0, rows=1) is None
    assert connection.collections_committed_after(conn, newest + 5, rows=64) is None
