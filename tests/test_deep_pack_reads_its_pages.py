"""The pack that `deep` adds to a search compares its few pages by their own stored vectors.

The read door builds this pack in a process with a memory limit, which the vectors of every page of a large vault
exceed. The reply stays what it was when the pack took its rows out of that whole matrix.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from evermatter import commands, context_pack, corpus_aware, embeddings, find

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


def _sizes(monkeypatch: pytest.MonkeyPatch, held: int, passing: int | None = None) -> None:
    monkeypatch.setattr(embeddings.EmbeddingIndex, "PAIRWISE_BLOCK_ROWS", held)
    monkeypatch.setattr(embeddings.EmbeddingIndex, "PAIRWISE_STREAM_ROWS", passing or max(1, held // 4), raising=False)


def _count_rows(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many vector rows each read brings."""
    real, reads = embeddings.EmbeddingIndex._unit_rows, []

    def counted(*args):
        rows = real(*args)
        reads.append(len(rows))
        return rows

    monkeypatch.setattr(embeddings.EmbeddingIndex, "_unit_rows", staticmethod(counted))
    return reads


def _from_the_whole_matrix(vault: Path, pages, _expired=None) -> tuple[dict[frozenset[str], float], set[str]]:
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


@pytest.mark.parametrize("block_rows", [2, 8, 4096])
def test_a_deep_reply_is_the_one_from_the_whole_matrix(
    grove: Path, monkeypatch: pytest.MonkeyPatch, block_rows: int
) -> None:
    _sizes(monkeypatch, block_rows)
    by_key = _deep(grove)
    monkeypatch.setattr(corpus_aware, "pairwise_best_cosine_from_sidecar", _from_the_whole_matrix)

    assert by_key == _deep(grove)
    assert len(by_key["pack"]["contradictions"]["tension"]) == 3


@pytest.mark.parametrize("block_rows", [1, 3, 8, 20, 4096])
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
    _sizes(monkeypatch, block_rows)

    scores, found = index.pairwise_current_chunks(pages)

    assert found == covered == set(pages)
    assert scores.keys() == expected.keys() and len(scores) == 6
    assert scores == pytest.approx(expected, abs=1e-6)


@pytest.mark.parametrize(("long", "short"), [("A", "B"), ("B", "A")])
def test_a_long_page_beside_a_short_one_is_read_once(
    grove: Path, monkeypatch: pytest.MonkeyPatch, long: str, short: str
) -> None:
    """The nearest piece is the last one of the long page. Its other pieces are read once, whichever path comes first."""
    vectors = np.random.default_rng(1).standard_normal((41, embeddings.VECTOR_DIM)).astype(np.float32)
    pages = {long: [f"long {at}" for at in range(40)], short: ["short"]}
    index = embeddings.get_embedding_index(grove)
    index.upsert_file(long, pages[long], np.vstack([vectors[:39], vectors[40:]]), 1.0)
    index.upsert_file(short, pages[short], vectors[40:], 1.0)
    _sizes(monkeypatch, 8, 4)
    reads = _count_rows(monkeypatch)

    scores, covered = index.pairwise_current_chunks(pages)

    assert covered == {long, short}
    assert scores == {frozenset(pages): pytest.approx(1.0)}
    assert sum(reads) == 41
    assert max(reads) <= 8


def test_several_long_pages_are_never_read_against_themselves(grove: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    index = embeddings.get_embedding_index(grove)
    pages = {name: [f"{name} {at}" for at in range(32)] for name in "ABC"}
    for seed, (name, chunks) in enumerate(pages.items()):
        index.upsert_file(name, chunks, _near(32, seed), 1.0)
    _sizes(monkeypatch, 32, 8)
    reads = _count_rows(monkeypatch)

    assert len(index.pairwise_current_chunks(pages)[0]) == 3

    # A is held while B and C pass, then B while C passes.
    assert sum(reads) == 32 + 64 + 32 + 32


def test_long_pages_that_are_all_cut_have_the_scores_of_the_whole_product(grove: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    index = embeddings.get_embedding_index(grove)
    pages = {name: [f"{name} {at}" for at in range(count)] for name, count in {"A": 450, "B": 300, "C": 257}.items()}
    for seed, (name, chunks) in enumerate(pages.items()):
        index.upsert_file(name, chunks, _near(len(chunks), seed), 1.0)
    _sizes(monkeypatch, 128, 64)

    expected, _covered = _from_the_whole_matrix(grove, pages.items())
    assert index.pairwise_current_chunks(pages)[0] == pytest.approx(expected, abs=1e-6)


@pytest.mark.parametrize("held", [8, 4096])
def test_a_deadline_during_the_comparison_leaves_no_partial_maximum(
    grove: Path, monkeypatch: pytest.MonkeyPatch, held: int
) -> None:
    clock = [0.0]
    real = embeddings.EmbeddingIndex._unit_rows

    def slow(*args):
        clock[0] += 1.0
        return real(*args)

    asserted = {"a": _path("Alder"), "b": _path("Cedar"), "provenance": "asserted"}
    monkeypatch.setattr(embeddings.EmbeddingIndex, "_unit_rows", staticmethod(slow))
    monkeypatch.setattr(context_pack, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(context_pack, "_asserted_tension", lambda *_args: ([asserted], {frozenset("ab")}))
    _sizes(monkeypatch, held)

    pack = context_pack.assemble_pack(
        grove, [find.Hit(path=_path(name), type=None, scope=None, title=name, updated="", excerpt="")
                for name in PAGES], deadline=3.0)

    assert clock[0] == 3.0
    assert pack["contradictions"]["tension"] == [asserted]
    assert context_pack.DEADLINE_TRUNCATION in pack["truncation"]


@pytest.mark.parametrize("cap", ["1", "20"])
@pytest.mark.parametrize("edge", ["floor", "ceiling", "rounding"])
def test_scores_at_an_edge_are_those_of_the_whole_product(
    grove: Path, monkeypatch: pytest.MonkeyPatch, edge: str, cap: str
) -> None:
    """A pack that is compared whole shows the same pairs and digits also where a score stands at an edge. When the
    long page is cut, its nearest piece is the one row left over, and the score may differ in its last bits only.
    Two pages tie, so that the cap has to choose."""
    wanted = {"floor": corpus_aware._contradiction_floor(), "ceiling": corpus_aware._dup_threshold(), "rounding": 0.85005}[edge]
    counts = {"Alder": 2, "Birch": 129, "Cedar": 3}
    texts = {_path(name): [f"{name} {at}" for at in range(count)] for name, count in counts.items()}
    monkeypatch.setattr(embeddings, "_chunks_for_page", lambda _root, page, **_kwargs: texts.get(page.rel_path, []))
    monkeypatch.setenv("EVERMATTER_PACK_MAX_TENSION", cap)
    index = embeddings.get_embedding_index(grove)
    whole = _from_the_whole_matrix
    by_key = corpus_aware.pairwise_best_cosine_from_sidecar
    shown = set()
    for seed in range(15):
        random = np.random.default_rng(seed)
        one, other = np.linalg.qr(random.standard_normal((embeddings.VECTOR_DIM, 2)))[0].T
        score = wanted + (seed % 5 - 2) * 6e-8
        near = score * one + (1 - score**2) ** 0.5 * other
        for name, count in counts.items():
            vectors = random.standard_normal((count, embeddings.VECTOR_DIM))
            vectors[-1] = near if name == "Birch" else one
            index.upsert_file(_path(name), texts[_path(name)], vectors.astype(np.float32), 1.0)
        with monkeypatch.context() as cut:
            _sizes(cut, 128, 64)
            scores, _covered = index.pairwise_current_chunks(texts)
        assert scores == pytest.approx(whole(grove, texts.items())[0], abs=1e-6)
        monkeypatch.setattr(corpus_aware, "pairwise_best_cosine_from_sidecar", by_key)
        pack = _deep(grove)
        monkeypatch.setattr(corpus_aware, "pairwise_best_cosine_from_sidecar", whole)

        assert pack == _deep(grove)
        shown.add(tuple(pair["cosine"] for pair in pack["pack"]["contradictions"]["tension"]))
    assert len(shown) >= 2
