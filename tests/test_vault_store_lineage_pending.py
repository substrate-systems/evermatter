"""Prove that a staged sensitivity intent changes only the snapshot that can see its commit."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from exomem.vault_store import lineage_pending
from exomem.vault_store.derivation import BATCH_PAGES


def test_a_pinned_read_sees_the_canonical_bytes_and_pending_membership_together(tmp_path):
    database = tmp_path / "store.sqlite3"
    with closing(sqlite3.connect(database)) as writer, closing(sqlite3.connect(database)) as reader:
        writer.execute("PRAGMA journal_mode = WAL")
        with writer:
            lineage_pending.create_schema(writer)
            writer.execute("CREATE TABLE pages (identity TEXT PRIMARY KEY, body TEXT NOT NULL)")
            writer.execute("INSERT INTO pages VALUES ('source', 'before')")
        members = [f"citer-{n}" for n in range(10_000)]
        prep = lineage_pending.Preparation(base_generation=0, fingerprint="raise-source")
        with writer:
            lineage_pending.begin_preparation(writer, prep)
        for start in range(0, len(members), BATCH_PAGES):
            with writer:
                lineage_pending.stage_members(writer, prep, members[start:start + BATCH_PAGES])
        with writer:
            lineage_pending.seal_preparation(writer, prep)

        wanted = (members[0], members[-1], "unrelated")
        reader.execute("BEGIN")
        assert reader.execute("SELECT body FROM pages").fetchone() == ("before",)
        assert lineage_pending.pending_members(reader, wanted) == frozenset()
        with writer:
            writer.execute("UPDATE pages SET body = 'after' WHERE identity = 'source'")
            lineage_pending.activate(writer, prep)
        assert lineage_pending.pending_members(reader, wanted) == frozenset()
        reader.commit()

        reader.execute("BEGIN")
        assert reader.execute("SELECT body FROM pages").fetchone() == ("after",)
        assert lineage_pending.pending_members(reader, wanted) == frozenset(wanted[:2])


def test_failed_publication_keeps_the_sealed_preparation_for_retry(tmp_path):
    database = tmp_path / "store.sqlite3"
    prep = lineage_pending.Preparation(base_generation=0, fingerprint="raise-source")
    with closing(sqlite3.connect(database)) as conn:
        with conn:
            lineage_pending.create_schema(conn)
            lineage_pending.begin_preparation(conn, prep)
            lineage_pending.stage_members(conn, prep, ["citer"])
            lineage_pending.seal_preparation(conn, prep)

        with pytest.raises(RuntimeError, match="page write failed"), conn:
            conn.execute("BEGIN IMMEDIATE")
            lineage_pending.activate(conn, prep)
            raise RuntimeError("page write failed")
        assert lineage_pending.pending_members(conn, ["citer"]) == frozenset()

    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        assert lineage_pending.activate(conn, prep) == 1
        assert lineage_pending.pending_members(conn, ["citer"]) == {"citer"}


def test_partial_cleanup_cannot_publish_an_incomplete_affected_set():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        prep = lineage_pending.Preparation(base_generation=0, fingerprint="old-plan")
        replacement = lineage_pending.Preparation(base_generation=0, fingerprint="new-plan")
        with conn:
            lineage_pending.create_schema(conn)
            lineage_pending.begin_preparation(conn, prep)
            lineage_pending.stage_members(conn, prep, ["first"])
            lineage_pending.stage_members(conn, prep, [str(n) for n in range(BATCH_PAGES)])
            with pytest.raises(lineage_pending.PreparationChanged, match="incomplete"):
                lineage_pending.activate(conn, prep)
            lineage_pending.seal_preparation(conn, prep)
        with conn:
            assert not lineage_pending.discard_preparation(conn, prep)
        with pytest.raises(lineage_pending.PreparationChanged, match="being discarded"), conn:
            conn.execute("BEGIN IMMEDIATE")
            lineage_pending.activate(conn, prep)
        with pytest.raises(lineage_pending.PreparationChanged, match="changed"), conn:
            lineage_pending.begin_preparation(conn, replacement)

        with conn:
            assert lineage_pending.discard_preparation(conn, prep)
            lineage_pending.begin_preparation(conn, replacement)
            lineage_pending.stage_members(conn, replacement, ["different-citer"])
            lineage_pending.seal_preparation(conn, replacement)
            lineage_pending.activate(conn, replacement)
        assert lineage_pending.pending_members(conn, ["first", "different-citer"]) == {"different-citer"}
