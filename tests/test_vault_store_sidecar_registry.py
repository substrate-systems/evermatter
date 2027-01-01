"""The registry of each sidecar file's tables: a table that joins a sidecar needs a decision about the page cut.

OpenSpec join-page-visibility-in-the-store, D9. Every pull request runs this module (`pr_guard_modules.txt`), because a
change anywhere that adds a table to the embedding sidecar, the working-set index or the context catalogue breaks it.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import numpy as np

from evermatter import (
    context_catalogue,
    embeddings,
    passage_terms,
    record_word_index,
    working_set_index,
)
from evermatter.embedding_index import CHUNK_PATH_LOG, EmbeddingIndex, _ensure_store_stamps
from evermatter.vault_store import sidecar_registry, store_guard

WICK = "---\ntitle: Wick\ntype: note\n---\n\nTrim the lantern wick before dusk.\n"


def embedding_sidecar(root, monkeypatch):
    """A file-mode embedding sidecar with every table its writers create: chunk and unit rows with a build's staging
    tables, a store-mode vault's stamps and the passage lane's terms."""
    (root / "Knowledge Base").mkdir()
    (root / "Knowledge Base" / "Wick.md").write_text(WICK)
    monkeypatch.setattr(embeddings, "_MODEL", None)
    monkeypatch.setattr(embeddings, "_chunks_for_page", lambda *_arguments: ["Trim the lantern wick."])
    monkeypatch.setattr(
        embeddings, "embed_texts",
        lambda texts, **_keywords: np.ones((len(texts), embeddings.VECTOR_DIM), dtype=np.float32),
    )
    index = EmbeddingIndex(root)
    assert index.rebuild_all() == 1
    conn = index._connect()
    with conn:
        _ensure_store_stamps(conn)
    assert passage_terms.backfill(conn, CHUNK_PATH_LOG)
    return conn


def test_every_table_of_an_embedding_sidecar_has_a_registry_entry_and_a_new_one_fails_the_walk(tmp_path, monkeypatch):
    """Defect: a table that joins the embedding sidecar with no decision whether its readers take the page cut."""
    with closing(embedding_sidecar(tmp_path, monkeypatch)) as conn:
        assert store_guard.unclassified(conn, sidecar_registry.EMBEDDINGS) == []
        conn.execute("CREATE TABLE a_table_with_no_entry(file_path TEXT)")
        assert store_guard.unclassified(conn, sidecar_registry.EMBEDDINGS) == ["a_table_with_no_entry"]


def leave_vec0_tables(path):
    """Leave in a sidecar what the removed sqlite-vec search left there: its two virtual tables, declared without the
    extension, and the ordinary tables that the extension kept each one's rows in."""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA writable_schema=ON")
        for table, column in (("vec_chunks", "float[768] distance_metric=cosine"), ("vec_chunks_bin", "bit[768]")):
            conn.execute(
                "INSERT INTO sqlite_master(type, name, tbl_name, rootpage, sql) VALUES ('table', ?, ?, 0, ?)",
                (table, table, f"CREATE VIRTUAL TABLE {table} USING vec0(embedding {column})"),
            )
            for suffix in ("rowids", "chunks", "info", "vector_chunks00"):
                conn.execute(f"CREATE TABLE {table}_{suffix}(held BLOB)")
                conn.execute(f"INSERT INTO {table}_{suffix} VALUES (x'00')")
        conn.commit()


def test_a_sidecar_that_holds_vec0_tables_still_opens_takes_writes_and_is_searched(tmp_path, monkeypatch):
    """Defect: the sidecar of an install that once had the sqlite-vec search on stops working, or fails the schema
    walk, now that nothing can load the extension."""
    embedding_sidecar(tmp_path, monkeypatch).close()
    path = EmbeddingIndex(tmp_path).path
    leave_vec0_tables(path)
    rows = np.zeros((2, embeddings.VECTOR_DIM), dtype=np.float32)
    rows[0, 0] = rows[1, 1] = 2.0  # above the page's own row of ones

    index = EmbeddingIndex(tmp_path)
    index.upsert_file("Knowledge Base/Lamp.md", ["oil", "glass"], rows, 1.0)
    assert index.search(rows[1], k=1)[0][:3] == ("Knowledge Base/Lamp.md", 1, "glass")
    assert index.purge_paths_if_present(["Knowledge Base/Lamp.md"]) == 1
    assert index.rebuild_all() == 1
    assert len(index.search(rows[0], k=5)) == 1
    with closing(index._connect()) as conn:
        assert {"vec_chunks", "vec_chunks_bin"} <= {name for (name,) in conn.execute("SELECT name FROM sqlite_master")}
        assert store_guard.unclassified(conn, sidecar_registry.EMBEDDINGS) == []


def test_every_table_of_a_working_set_index_has_a_registry_entry_and_a_new_one_fails_the_walk(tmp_path):
    """Defect: a table that joins the working-set index with no decision whether activation's readers take the cut."""
    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "Wick.md").write_text(WICK)
    index = working_set_index.WorkingSetIndex(tmp_path)
    index.rebuild()
    with closing(sqlite3.connect(index.path)) as conn:
        assert store_guard.unclassified(conn, sidecar_registry.WORKING_SET) == []
        conn.execute("CREATE TABLE a_table_with_no_entry(path TEXT)")
        assert store_guard.unclassified(conn, sidecar_registry.WORKING_SET) == ["a_table_with_no_entry"]


def test_every_table_of_a_context_catalogue_has_a_registry_entry_and_a_new_one_fails_the_walk(tmp_path):
    """Defect: a table that joins the context catalogue with no decision whether activation's map takes the cut."""
    (tmp_path / "Knowledge Base").mkdir()
    catalogue = context_catalogue.ContextCatalogue(tmp_path)
    assert catalogue.readable()
    catalogue.close()
    with closing(sqlite3.connect(catalogue.path)) as conn:
        assert store_guard.unclassified(conn, sidecar_registry.CONTEXT_CATALOGUE) == []
        conn.execute("CREATE TABLE a_table_with_no_entry(path TEXT)")
        assert store_guard.unclassified(conn, sidecar_registry.CONTEXT_CATALOGUE) == ["a_table_with_no_entry"]


def test_every_table_of_a_records_word_index_has_a_registry_entry_and_a_new_one_fails_the_walk(tmp_path):
    """Defect: a table that joins the word index and names pages, with no decision whether recall takes the cut."""
    (tmp_path / "Knowledge Base").mkdir()
    with closing(record_word_index._open(tmp_path)) as conn:
        assert store_guard.unclassified(conn, sidecar_registry.RECORD_WORDS) == []
        conn.execute("CREATE TABLE a_table_with_no_entry(path TEXT)")
        assert store_guard.unclassified(conn, sidecar_registry.RECORD_WORDS) == ["a_table_with_no_entry"]
