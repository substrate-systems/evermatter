"""A retired tagger's tag paragraph gives no vote in a search restricted to pictures (keep-every-slide-change D11).

The paragraph keeps its text in its own index field: the lexical `generated` columns and the chunk kind. Every
other search reads it as before.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from test_latency_gate import _seed_freshness_live

from evermatter import embeddings, find_corpus, lexstore, picture_terms
from evermatter.embeddings import GeneratedChunk

pytestmark = pytest.mark.skipif(
    not lexstore.fts5_available(), reason="this SQLite build lacks FTS5/trigram"
)

VIDEO = "Knowledge Base/Evidence/Test/clips/demo.mp4"
TAGGED = f"{VIDEO}.frames/scene-000-00m00s.jpg.md"
UNTAGGED = f"{VIDEO}.frames/scene-001-00m05s.jpg.md"
NEWER = f"{VIDEO}.frames/scene-002-00m09s.jpg.md"
TEXT = "quarterly roadmap\n\nTags: whiteboard, marker"


def _frame(root: Path, rel: str, engine: str, text: str, ts: float) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\ntype: source\nsource_type: other\ncaptured: 2026-07-01\nmedia_type: image\n"
        f"evidence_file: {rel.removesuffix('.md')}\nextracted_by: ocr-v1:0:{engine}\n"
        f"parent_media: {VIDEO}\nframe_ts: {ts}\n---\n\n# Evidence: {Path(rel).stem}\n\n"
        f"## Extracted text\n\n{text}\n",
        encoding="utf-8",
    )
    return rel


@pytest.fixture
def frames(tmp_path: Path) -> Path:
    # The same text on a frame that the retired tagger touched and on one that it did not.
    _frame(tmp_path, TAGGED, "tesseract+blip-image-captioning-base+tags", TEXT, 0.0)
    _frame(tmp_path, UNTAGGED, "tesseract", TEXT, 5.0)
    # A newer frame whose own OCR text starts with the tagger's prefix keeps every word.
    _frame(tmp_path, NEWER, "tesseract", "Tags: whiteboard on the wall", 9.0)
    lexstore.reset_memo()
    lexstore.clear_stores()
    _seed_freshness_live(tmp_path)
    lexstore.ensure_fresh(tmp_path)
    return tmp_path


def _bm25(root: Path, query: str, *, count_generated: bool) -> dict[str, float]:
    result = lexstore.search_bm25_result(root, query, 10, count_generated=count_generated)
    assert result.readiness.complete
    return dict(result.value)


def _keyword(root: Path, query: str, *, count_generated: bool) -> set[str]:
    result = lexstore.search_substring_result(root, query, count_generated=count_generated)
    assert result.readiness.complete
    return set(result.value)


def test_a_picture_search_counts_no_tag_paragraph_and_every_other_search_scores_it_as_before(frames):
    restricted = _bm25(frames, "whiteboard", count_generated=False)
    unrestricted = _bm25(frames, "whiteboard", count_generated=True)

    assert TAGGED not in restricted
    assert {UNTAGGED, NEWER} <= set(restricted)
    # BM25 sums a term over a row's columns and takes the row's length over all of them, so the split moves no score.
    assert unrestricted[TAGGED] == pytest.approx(unrestricted[UNTAGGED])
    assert _keyword(frames, "whiteboard", count_generated=False) == {UNTAGGED, NEWER}
    assert _keyword(frames, "whiteboard", count_generated=True) == {TAGGED, UNTAGGED, NEWER}
    # OCR words keep their vote on the tagged frame.
    assert TAGGED in _bm25(frames, "roadmap", count_generated=False)
    assert TAGGED in _keyword(frames, "roadmap", count_generated=False)
    # The shown frame's choice (D10) reads the same stems: in a picture search they lack the tag words.
    stems = lexstore.video_frames_result(frames, set(), {TAGGED}, count_generated=False).value.stems
    assert "roadmap" in stems[TAGGED] and "whiteboard" not in stems[TAGGED]
    assert "whiteboard" in lexstore.video_frames_result(frames, set(), {TAGGED}).value.stems[TAGGED]


def test_a_catalogue_built_before_the_tag_field_rebuilds_with_it(frames):
    side = lexstore.lexical_path(frames)
    lexstore.clear_stores()
    conn = sqlite3.connect(side)
    try:
        with conn:
            # Schema 23's page full-text tables: one stemmed column, and the trigram title and body.
            conn.execute("DROP TABLE fts")
            conn.execute("DROP TABLE tri")
            conn.execute(f"CREATE VIRTUAL TABLE fts USING fts5(stemmed, {lexstore._FTS_TOKENIZE})")
            conn.execute(
                "CREATE VIRTUAL TABLE tri USING fts5(title_lower, body_lower, tokenize='trigram case_sensitive 1')"
            )
            conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(lexstore.SCHEMA_VERSION - 1),))
    finally:
        conn.close()

    lexstore.ensure_fresh(frames)

    assert set(_bm25(frames, "whiteboard", count_generated=False)) == {UNTAGGED, NEWER}
    assert _keyword(frames, "whiteboard", count_generated=False) == {UNTAGGED, NEWER}
    assert TAGGED in _bm25(frames, "whiteboard", count_generated=True)


def _page(root: Path, rel: str):
    target = root / rel
    return find_corpus.parse_page(target, target.stat().st_mtime, root, content=target.read_bytes())


def _encoder(monkeypatch, encoded: list[str]) -> dict[str, int]:
    """An encoder that gives each distinct text its own unit vector, and records what it encoded."""
    slots: dict[str, int] = {}
    model = SimpleNamespace(texts_fit=lambda _texts: True)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "_IMPORT_FAILED", False)
    monkeypatch.setattr(embeddings, "_MODEL", model)
    monkeypatch.setattr(embeddings, "get_model", lambda: model)

    def embed_texts(texts, *, is_query=False):
        encoded.extend(texts)
        vectors = np.zeros((len(texts), embeddings.VECTOR_DIM), dtype=np.float32)
        for row, text in enumerate(texts):
            vectors[row, slots.setdefault(text, len(slots))] = 1.0
        return vectors

    monkeypatch.setattr(embeddings, "embed_texts", embed_texts)
    return slots


def test_a_picture_search_scores_no_tag_chunk_and_a_rewrite_clears_its_kind(frames, monkeypatch):
    slots = _encoder(monkeypatch, [])
    chunks = embeddings._chunks_for_page(frames, _page(frames, TAGGED))
    tag = [n for n, chunk in enumerate(chunks) if isinstance(chunk, GeneratedChunk)]
    assert len(tag) == 1 and "Tags: whiteboard" in chunks[tag[0]]
    assert not any(isinstance(chunk, GeneratedChunk) for chunk in embeddings._chunks_for_page(frames, _page(frames, NEWER)))
    embeddings.index_incremental(frames, log_fn=lambda _line: None)
    index = embeddings.get_embedding_index(frames)
    query = np.zeros(embeddings.VECTOR_DIM, dtype=np.float32)
    query[slots[chunks[tag[0]]]] = 1.0

    def best(**options) -> tuple[str, int]:
        return [(path, chunk) for path, chunk, _text, _score in index.select_chunks(query, 1, **options)][0]

    assert best() == (TAGGED, tag[0])
    assert best(count_generated=False) != (TAGGED, tag[0])
    # A managed service scores from disk, without the resident matrix.
    monkeypatch.setattr(embeddings.EmbeddingIndex, "chunk_scoring_mode", property(lambda _self: "disk"))
    assert best(count_generated=False) != (TAGGED, tag[0])
    # A release before the tag field rewrites the page's rows as text, five values by position.
    conn = sqlite3.connect(index.path)
    try:
        with conn:
            rows = conn.execute("SELECT * FROM chunks WHERE file_path = ? ORDER BY chunk_idx", (TAGGED,)).fetchall()
            conn.execute("DELETE FROM chunks WHERE file_path = ?", (TAGGED,))
            conn.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, ?)", rows)
    finally:
        conn.close()
    # No kind of the earlier rows outlives them, so the rewritten rows count as text.
    assert best(count_generated=False) == (TAGGED, tag[0])


def test_the_upgrade_re_chunks_only_the_frames_the_tagger_touched(frames, monkeypatch):
    encoded: list[str] = []
    _encoder(monkeypatch, encoded)
    embeddings.index_incremental(frames, log_fn=lambda _line: None)
    index = embeddings.get_embedding_index(frames)
    assert index.stale_picture_terms([TAGGED, UNTAGGED, NEWER], picture_terms.PICTURE_TERMS_VERSION) == [TAGGED]
    # The release before the tag field cut every picture with the terms version and recorded no kind.
    conn = sqlite3.connect(index.path)
    try:
        with conn:
            conn.execute("UPDATE meta SET value = ? WHERE key = ?", (picture_terms.PICTURE_TERMS_VERSION, f"picture-terms:{TAGGED}"))
            conn.execute("DELETE FROM generated_chunks")
    finally:
        conn.close()
    encoded.clear()

    embeddings.index_incremental(frames, log_fn=lambda _line: None)

    # The untagged frame holds the same text, so the count of encoded chunks says that only one page was cut again.
    assert len(encoded) == len(embeddings._chunks_for_page(frames, _page(frames, TAGGED)))
    conn = sqlite3.connect(index.path)
    try:
        assert conn.execute("SELECT file_path FROM generated_chunks").fetchall() == [(TAGGED,)]
    finally:
        conn.close()
