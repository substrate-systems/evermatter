"""Check that only the sealed write can change the committed binding snapshot."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from evermatter.vault_store import derivation, lineage_bindings, lineage_pending


def test_an_authorized_binding_change_and_pending_identity_commit_together(tmp_path):
    database = tmp_path / "store.sqlite3"
    first = lineage_pending.Preparation(0, "new-citer")
    citation = lineage_bindings.Binding("citer", "source-claim", "source-a")
    unresolved = lineage_bindings.Binding("citer", "typed-claim", None)
    with closing(sqlite3.connect(database)) as writer, closing(sqlite3.connect(database)) as reader:
        writer.execute("PRAGMA journal_mode = WAL")
        with writer:
            lineage_pending.create_schema(writer)
            lineage_pending.begin_preparation(writer, first)
            lineage_pending.stage_bindings(writer, first, [lineage_bindings.Change(citation), lineage_bindings.Change(unresolved)])
            assert lineage_pending.advance_preparation(writer, first)
            lineage_pending.activate(writer, first)

        # Model the previous result's successful publication so this scenario proves the new mutation.
        with writer:
            writer.execute("BEGIN IMMEDIATE")
            assert lineage_pending.ready_to_publish(writer, 1, 1, ["citer"])
            lineage_pending.retire_published(writer, 1, ["citer"])
        changed = lineage_pending.Preparation(1, "replace-citation")
        replacement = lineage_bindings.Binding("citer", "source-claim", "source-b")
        with writer:
            lineage_pending.begin_preparation(writer, changed)
            delta = [lineage_bindings.Change(replacement)]
            lineage_pending.stage_bindings(writer, changed, delta)
            lineage_pending.stage_bindings(writer, changed, delta)
            with pytest.raises(ValueError, match="same binding change"):
                lineage_pending.stage_bindings(writer, changed, [lineage_bindings.Change(citation)])
            assert lineage_pending.advance_preparation(writer, changed)

        reader.execute("BEGIN")
        assert lineage_bindings.current(reader, ["citer"]) == (citation, unresolved)
        assert lineage_pending.pending_members(reader, ["citer"]) == frozenset()
        with writer:
            writer.execute("BEGIN IMMEDIATE")
            lineage_pending.activate(writer, changed)
            lineage_pending.begin_preparation(writer, lineage_pending.Preparation(2, "check-next-write"))
        assert lineage_bindings.current(reader, ["citer"]) == (citation, unresolved)
        reader.commit()
        reader.execute("BEGIN")
        assert lineage_bindings.current(reader, ["citer"]) == (replacement, unresolved)
        assert lineage_pending.pending_members(reader, ["citer", "other"]) == {"citer"}


def test_discarding_half_a_binding_batch_keeps_the_committed_claims(monkeypatch):
    monkeypatch.setattr(derivation, "BATCH_PAGES", 2)
    first = lineage_pending.Preparation(0, "new-citer")
    citation = lineage_bindings.Binding("citer", "first", "source-a")
    other = lineage_bindings.Binding("citer", "second", "source-b")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            lineage_pending.create_schema(conn)
            lineage_pending.begin_preparation(conn, first)
            lineage_pending.stage_bindings(conn, first, [lineage_bindings.Change(citation), lineage_bindings.Change(other)])
            assert lineage_pending.advance_preparation(conn, first)
            lineage_pending.activate(conn, first)

        abandoned = lineage_pending.Preparation(1, "abandoned-edit")
        replacement = lineage_bindings.Binding("citer", "second", "source-c")
        with conn:
            lineage_pending.begin_preparation(conn, abandoned)
            lineage_pending.stage_bindings(conn, abandoned, [lineage_bindings.Change(citation, retire=True),
                                                            lineage_bindings.Change(replacement)])
            assert lineage_pending.advance_preparation(conn, abandoned)
        with conn:
            assert not lineage_pending.discard_preparation(conn, abandoned)
            assert lineage_bindings.current(conn, ["citer"]) == (citation, other)
            with pytest.raises(lineage_pending.PreparationChanged, match="being discarded"):
                lineage_pending.activate(conn, abandoned)
        with conn:
            assert lineage_pending.discard_preparation(conn, abandoned)
            retained = lineage_pending.Preparation(1, "retire-one-claim")
            lineage_pending.begin_preparation(conn, retained)
            lineage_pending.stage_bindings(conn, retained, [lineage_bindings.Change(other, retire=True)])
            assert lineage_pending.advance_preparation(conn, retained)
            lineage_pending.activate(conn, retained)
            assert lineage_bindings.current(conn, ["citer"]) == (citation,)


def test_binding_slices_advance_across_unpublished_rows_and_replacement_versions():
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        lineage_pending.create_schema(conn)
        original = lineage_bindings.Binding("citer", "middle", "original")
        last = lineage_bindings.Binding("citer", "z-last", None)
        initial = lineage_pending.Preparation(0, "initial")
        lineage_pending.begin_preparation(conn, initial)
        lineage_pending.stage_bindings(conn, initial, [lineage_bindings.Change(original), lineage_bindings.Change(last)])
        assert lineage_pending.advance_preparation(conn, initial)
        lineage_pending.activate(conn, initial)

        unpublished = lineage_bindings.Binding("citer", "draft", "new-source")
        replacement = lineage_bindings.Binding("citer", "middle", "replacement")
        changed = lineage_pending.Preparation(1, "change")
        lineage_pending.begin_preparation(conn, changed)
        lineage_pending.stage_bindings(conn, changed, [lineage_bindings.Change(unpublished),
                                                      lineage_bindings.Change(replacement)])
        assert lineage_pending.advance_preparation(conn, changed)

        assert lineage_bindings.first_claims(conn, ["citer", "no-claims"]) == ([original], [("citer", ("middle", 1))])
        assert lineage_bindings.current_slice(conn, "citer", limit=1) == ((), ("draft", 2))
        assert lineage_bindings.current_slice(conn, "citer", ("draft", 2), limit=1) == ((original,), ("middle", 1))
        assert lineage_bindings.current_slice(conn, "citer", ("middle", 1), limit=1) == ((), ("middle", 2))
        assert lineage_bindings.current_slice(conn, "citer", ("middle", 2), limit=2) == ((last,), None)

        lineage_pending.activate(conn, changed)
        assert lineage_bindings.current_slice(conn, "citer", limit=4) == ((unpublished, replacement, last), None)
