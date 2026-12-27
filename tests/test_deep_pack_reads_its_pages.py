"""The pack that `deep` adds to a search compares its few pages by their own stored vectors.

The read door builds this pack in a process with a memory limit, which the vectors of every page of a large vault
exceed. The reply stays what it was when the pack took its rows out of that whole matrix.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from evermatter import commands, corpus_aware, embeddings, find

FOLDER = "Knowledge Base/Notes/Insights"
#: How many sections each page has, and so about how many stored pieces.
PAGES = {"Alder": 1, "Birch": 7, "Cedar": 3, "Dogwood": 2, "Elm": 2}
UNEMBEDDED, CHANGED = "Dogwood", "Elm"


def _path(name: str) -> str:
    return f"{FOLDER}/{name}.md"


def _text(name: str, sections: int) -> str:
    body = "".join(f"## Part {at}\n\n{f'{name} grows by the water in part {at}. ' * 40}\n\n" for at in range(sections))
    return f"---\ntype: insight\ntitle: {name}\nupdated: 2025-02-03\n---\n\n# {name}\n\n{body}"


def _near(count: int, seed: int) -> np.ndarray:
    """Vectors of which each two lie inside the band that the pack reports, at cosines of many digits."""
    random = np.random.default_rng(seed)
    noise = random.standard_normal((count, embeddings.VECTOR_DIM))
    noise[:, 0] = 0
    vectors = 0.37 * noise / np.linalg.norm(noise, axis=1, keepdims=True)
    vectors[:, 0] = 0.93
    return (vectors * random.uniform(0.5, 2, (count, 1))).astype(np.float32)


@pytest.fixture
def grove(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Five pages: one without vectors, one saved again since its vectors were made, and forty that no search finds."""
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)

    def refuse(*_args, **_kwargs):
        raise AssertionError("the pack encoded a text")

    for name in ("embed_texts", "_embed_live_chunks", "get_model"):
        monkeypatch.setattr(embeddings, name, refuse)
    index = embeddings.get_embedding_index(vault)
    for seed, (name, sections) in enumerate(PAGES.items()):
        file = vault / _path(name)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(_text(name, sections), encoding="utf-8")
        if name == UNEMBEDDED:
            continue
        chunks = embeddings._chunks_for_page(vault, find._CACHE.get(file, vault), allow_encode=False)
        assert len(chunks) >= sections
        index.upsert_file(_path(name), chunks, _near(len(chunks), seed), file.stat().st_mtime)
    (vault / _path(CHANGED)).write_text(_text(CHANGED, 2).replace("water", "river"), encoding="utf-8")
    for at in range(40):
        index.upsert_file(_path(f"Other {at}"), ["other"], _near(1, 100 + at), 1.0)
    index.unload_cache()
    return vault


def _deep(vault: Path) -> dict:
    paths = [_path(name) for name in PAGES]
    return commands.deep_engine_reply(vault, {"hits": [{"title": name} for name in PAGES]}, paths)


def _from_the_whole_matrix(vault: Path, pages) -> tuple[dict[frozenset[str], float], set[str]]:
    """What the pack computed before: the same pages' rows, taken out of the vectors of every page."""
    index = embeddings.get_embedding_index(vault)
    metadata, matrix = index.all_vectors()
    texts = index._texts_for(metadata)
    vectors = {}
    for path, chunks in pages:
        rows = [row for row, (owner, _at) in enumerate(metadata) if owner == path]
        if chunks and [texts[metadata[row]] for row in rows] == chunks:
            held = matrix[rows]
            vectors[path] = held / np.maximum(np.linalg.norm(held, axis=1, keepdims=True), 1e-12)
    names = sorted(vectors)
    return {frozenset((a, b)): float((vectors[a] @ vectors[b].T).max())
            for at, a in enumerate(names) for b in names[at + 1:]}, set(names)


def test_a_deep_reply_never_loads_the_vectors_of_every_page(grove: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    loads = []

    def refuse(*_args, **_kwargs):
        loads.append("every page")
        raise MemoryError

    monkeypatch.setattr(embeddings.EmbeddingIndex, "_load_all_rows", refuse)

    pack = _deep(grove)["pack"]

    assert loads == []
    assert pack["embeddings_available"] is True
    assert {(pair["a"], pair["b"]) for pair in pack["contradictions"]["tension"]} == {
        (_path("Alder"), _path("Birch")), (_path("Alder"), _path("Cedar")), (_path("Birch"), _path("Cedar"))}
    assert [line for line in pack["truncation"] if line.startswith("2 packed page(s) had no current embedding rows")]


@pytest.mark.parametrize("block_rows", [2, 4, 2048])
def test_a_deep_reply_is_the_one_from_the_whole_matrix(
    grove: Path, monkeypatch: pytest.MonkeyPatch, block_rows: int
) -> None:
    monkeypatch.setattr(embeddings.EmbeddingIndex, "PAIRWISE_BLOCK_ROWS", block_rows)
    by_key = _deep(grove)
    monkeypatch.setattr(corpus_aware, "pairwise_best_cosine_from_sidecar", _from_the_whole_matrix)

    assert by_key == _deep(grove)
    assert len(by_key["pack"]["contradictions"]["tension"]) == 3


@pytest.mark.parametrize("block_rows", [1, 3, 5, 8, 2048])
def test_a_page_of_many_pieces_counts_with_each_of_them(
    grove: Path, monkeypatch: pytest.MonkeyPatch, block_rows: int
) -> None:
    """The nearest piece may stand anywhere in a long page, so no piece is left out, however the rows are read."""
    index = embeddings.get_embedding_index(grove)
    pages = {}
    for seed, (name, count) in enumerate({"Long": 23, "Longer": 31, "Short": 1, "Empty": 2}.items()):
        vectors = np.random.default_rng(seed).standard_normal((count, embeddings.VECTOR_DIM)).astype(np.float32)
        if name == "Empty":
            vectors[:] = 0
        pages[_path(name)] = [f"{name} {at}" for at in range(count)]
        index.upsert_file(_path(name), pages[_path(name)], vectors, 1.0)
    expected, covered = _from_the_whole_matrix(grove, pages.items())
    monkeypatch.setattr(embeddings.EmbeddingIndex, "PAIRWISE_BLOCK_ROWS", block_rows)

    scores, found = index.pairwise_current_chunks(pages)

    assert found == covered == set(pages)
    assert scores.keys() == expected.keys() and len(scores) == 6
    assert scores == pytest.approx(expected, abs=1e-6)
