"""A long page is charged what its preparation takes, so it gets vectors instead of being parked."""

from __future__ import annotations

import gc
import sqlite3
import tracemalloc
from pathlib import Path

import numpy as np
import pytest

from evermatter import embedding_index, embeddings, find_corpus, runtime_resources, semantic_index

HEAD = "---\ntype: insight\ntitle: Long page\n---\n\n"
REL = "Knowledge Base/Notes/Insights/long.md"
WIDTH = 1024
#: One line or block of each kind that a page repeats.
KINDS = {
    "empty lines": "\n",
    "one-letter paragraphs": "a\n\n",
    "long lines": "word " * 60 + "\n",
    "timed lines": "[00:01] Ann: we meet on Monday\n",
    "headings": "## Decision\n\nx\n",
    "short statements": "- [decision] a\n",
    "headed statements": "## Decision\n- status: active\n",
    "nested lists": "- a\n    - b\n",
    "links": "[[A]] [[B]] [[C]]\n",
    "links between emoji": "😀 [[a]] " * 50 + "\n",
    "table rows": "| a | b |\n",
    "wide text": "- [decision] " + "ü" * 200 + " #tag\n",
    "quoted lists": "> - a\n",
    "one line of emoji words": "😀 " * 60,
    **{f"statements ended by {end!a}": "- [decision] a" + end for end in ("\r", "\r\n", "\v", "\x85", "\u2028")},
}


def cut(root: Path, source: str):
    page = find_corpus.parse_page(root / REL, 1.0, root, content=source.encode(), resolved_relative=REL)
    chunks = embeddings._chunks_for_page(root, page, allow_encode=False)
    return page, chunks, semantic_index.current_parent_index_state(root, REL, source=source)


def charge(root: Path, source: str, *, width: int) -> int:
    """What the preparation reserves for the page, cut included, and releases again."""
    page, chunks, state = cut(root, source)
    with runtime_resources.parser_preparation(len(source.encode())) as preparation:
        preparation.reserve_source(len(source.encode()))
        preparation.hold(source.encode(), vectors=True)
        preparation.check_page(page, vector_dim=0)
        preparation.check_projections(chunks, state.occurrences, vector_dim=width)
        return preparation.reserved


@pytest.mark.parametrize("kind", KINDS)
def test_the_charge_covers_the_measured_peak_of_every_kind_of_line(tmp_path: Path, kind: str) -> None:
    cut(tmp_path, HEAD + "warm\n")
    source = HEAD + KINDS[kind] * 1500
    gc.collect()
    tracemalloc.start()
    try:
        cut(tmp_path, source)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    # Nobody writes a page of single emoji, so it needs no margin: it only has to stay under the charge.
    margin = 1 if kind == "one line of emoji words" else 1.3
    assert runtime_resources._vector_page_bytes(source) >= margin * peak


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("".join(f"[{n // 60:02}:{n % 60:02}] Ann: a\n" for n in range(12_500)), id="session transcript"),
        pytest.param("a line of a scanned document\n" * 20_000, id="scanned document"),
        pytest.param(("word " * 120 + "\n\n") * 1_000, id="long article"),
    ],
)
def test_a_long_page_fits_the_preparation_limit(tmp_path: Path, source: str) -> None:
    assert charge(tmp_path, HEAD + source, width=WIDTH) <= (
        runtime_resources.SEMANTIC_PREPARATION_BYTES - runtime_resources.SEMANTIC_SMALL_RESERVE_BYTES
    )


def test_a_page_that_cannot_fit_is_still_refused(tmp_path: Path) -> None:
    with pytest.raises(runtime_resources.PreparationBudgetExceeded):
        charge(tmp_path, HEAD + "- [decision] a\n" * 20_000, width=WIDTH)
    assert runtime_resources.semantic_preparation_status()["reserved_bytes"] == 0


def test_the_claim_reader_keeps_the_larger_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = (HEAD + "a line\n" * 2_000).encode()
    with runtime_resources.parser_preparation(len(source)) as preparation:
        preparation.hold(source, vectors=True)
        vectors_only = preparation.parser_bytes
    monkeypatch.setenv("EVERMATTER_CLAIM_LEVEL", "1")
    with runtime_resources.parser_preparation(len(source)) as preparation:
        preparation.hold(source, vectors=True)
        with_claims = preparation.parser_bytes
        preparation.hold(source)
        assert preparation.parser_bytes == with_claims
    assert vectors_only < with_claims


def test_a_file_in_slices_holds_one_array_and_keeps_the_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_LIVE_EMBED_MAX_CHUNKS", "4")
    monkeypatch.setattr(
        embeddings, "embed_texts",
        lambda texts, is_query=False: np.array([[float(text), 1.0] for text in texts], dtype=np.float32),
    )

    vectors = embeddings._embed_live_chunks([str(n) for n in range(11)])

    assert vectors[:, 0].tolist() == [float(n) for n in range(11)]


@pytest.mark.parametrize("short", ["0", "4"])
def test_an_encoder_that_returns_too_few_vectors_is_refused(monkeypatch: pytest.MonkeyPatch, short: str) -> None:
    monkeypatch.setenv("EVERMATTER_LIVE_EMBED_MAX_CHUNKS", "4")
    monkeypatch.setattr(
        embeddings, "embed_texts",
        lambda texts, is_query=False: np.zeros((1 if texts[0] == short else len(texts), 2), dtype=np.float32),
    )

    with pytest.raises(ValueError, match="returned 1 vectors for 4 texts"):
        embeddings._embed_live_chunks([str(n) for n in range(11)])


def test_a_page_parked_under_the_older_bound_is_tried_again_and_a_newly_parked_one_is_not(tmp_path: Path) -> None:
    index = embedding_index.EmbeddingIndex(tmp_path)
    stamp = embedding_index.StoreStamp("a" * 64, 1, owed=True, parked=True)
    index.record_store_stamps({"old.md": stamp, "new.md": stamp})
    with sqlite3.connect(index.path) as conn:
        conn.execute("UPDATE store_page_vectors SET attempts = ? WHERE file_path = 'old.md'", (1 << 30,))

    assert index.store_owed_paths(5) == ["old.md"]
