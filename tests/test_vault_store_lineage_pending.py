"""Prove that a staged sensitivity intent changes only the snapshot that can see its commit."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from exomem.vault_store import lineage_pending
from exomem.vault_store.derivation import BATCH_PAGES


def test_a_pinned_read_sees_the_canonical_bytes_and_pending_membership_together(tmp_path):
    database = tmp_path / "store.sqlite3"
    members = [f"citer-{n:05}" for n in range(10_000)]
    with closing(sqlite3.connect(database)) as writer, closing(sqlite3.connect(database)) as reader:
        writer.execute("PRAGMA journal_mode = WAL")
        with writer:
            lineage_pending.create_schema(writer)
            writer.execute("CREATE TABLE pages (identity TEXT PRIMARY KEY, body TEXT NOT NULL)")
            writer.execute("INSERT INTO pages VALUES ('source', 'before')")
            # The fixture starts with committed bindings. The final dependent closes a cycle.
            writer.executemany(
                "INSERT INTO lineage_bindings(dependent, claim, target, born) VALUES (?, 'cite', ?, 0)",
                [(member, "source") for member in members] + [("far", members[-1]), ("source", "far")],
            )
        prep = lineage_pending.Preparation(base_generation=0, fingerprint="raise-source")
        with writer:
            lineage_pending.begin_preparation(writer, prep)
            lineage_pending.stage_members(writer, prep, ["source"])
            assert not lineage_pending.advance_preparation(writer, prep)
            assert writer.execute("SELECT COUNT(*) FROM lineage_pending").fetchone() == (BATCH_PAGES + 1,)
            with pytest.raises(lineage_pending.PreparationChanged, match="incomplete"):
                lineage_pending.activate(writer, prep)
            with pytest.raises(lineage_pending.PreparationChanged, match="frozen"):
                lineage_pending.stage_members(writer, prep, ["unrelated"])
        with closing(sqlite3.connect(database)) as resumed:
            for _ in range(3 * (len(members) // BATCH_PAGES + 2)):
                with resumed:
                    resumed.execute("BEGIN IMMEDIATE")
                    sealed = lineage_pending.advance_preparation(resumed, prep)
                if sealed:
                    break
            else:
                pytest.fail("The staged hub walk did not finish within its slice budget.")
            assert resumed.execute("SELECT COUNT(*) FROM lineage_pending").fetchone() == (len(members) + 2,)

        wanted = (members[0], members[-1], "far", "unrelated")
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
        assert lineage_pending.pending_members(reader, wanted) == frozenset(wanted[:3])


def test_failed_publication_keeps_the_sealed_preparation_for_retry(tmp_path):
    database = tmp_path / "store.sqlite3"
    prep = lineage_pending.Preparation(base_generation=0, fingerprint="raise-source")
    with closing(sqlite3.connect(database)) as conn:
        with conn:
            lineage_pending.create_schema(conn)
            lineage_pending.begin_preparation(conn, prep)
            lineage_pending.stage_members(conn, prep, ["citer"])
            assert lineage_pending.advance_preparation(conn, prep)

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
            assert not lineage_pending.advance_preparation(conn, prep)
            assert lineage_pending.advance_preparation(conn, prep)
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
            assert lineage_pending.advance_preparation(conn, replacement)
            lineage_pending.activate(conn, replacement)
        assert lineage_pending.pending_members(conn, ["first", "different-citer"]) == {"different-citer"}
