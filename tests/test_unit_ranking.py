"""Recall ranks the text of the unit and keeps a separate window for rules."""

import time
from pathlib import Path

import numpy as np
import pytest

from evermatter import (
    embedding_index,
    embeddings,
    entity_types,
    freshness,
    lexstore,
    request_budget,
    semantic_index,
    unit_ranking,
)
from evermatter.governance import principal


def _page(root: Path, rel: str, page_type: str, body: str, *, title: str = "Garden notes") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntype: {page_type}\n---\n\n# {title}\n\n{body}\n", encoding="utf-8")
    return path


def _publish_words(root: Path, pages: tuple[Path, ...]) -> None:
    entries = [(str(path), freshness.stat_signature(path)) for path in pages]
    freshness.seed(root, "kb", entries)
    freshness.seed(root, "vault", entries)
    lexstore.ensure_fresh(root)


@pytest.mark.skipif(not lexstore.fts5_available(), reason="unit word ranking needs FTS5")
def test_word_ranking_reserves_rule_slots_and_leaves_machine_text_out(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    compiled = _page(
        tmp_path, "Knowledge Base/Notes/garden.md", "insight",
        "\n".join(f"- [finding] Kiln kiln kiln repair finding {n} ^finding-{n}" for n in range(60))
        + "\n- [finding, constraints] The kiln repair requires a sitter ^sitter",
    )
    entity = _page(
        tmp_path, "Knowledge Base/Entities/kiln.md", "entity",
        "- [finding] Zircon seals the kiln door ^zircon",
    )
    navigation = _page(
        tmp_path, "Knowledge Base/Notes/index.md", "insight",
        "- [constraint] Kiln kiln kiln kiln repair ^navigation",
    )
    machine = _page(
        tmp_path, "Knowledge Base/Sources/raw.md", "source",
        "- [constraint] Kiln kiln kiln kiln repair ^raw",
    )
    _publish_words(tmp_path, (compiled, entity, navigation, machine))

    with principal.request_scope(principal.owner_principal(surface="library")):
        ranked = unit_ranking.rank(tmp_path, "kiln repair", "")
        focus = unit_ranking.rank(tmp_path, "garden", "zircon")

    assert ranked.search == "words"
    assert [ref.rpartition("#")[2] for _path, ref in ranked.rules] == ["sitter"]
    assert len(ranked.units) == unit_ranking.CANDIDATES
    assert focus.units and focus.units[0][0] == entity.relative_to(tmp_path).as_posix()


def test_resident_ranking_follows_committed_vectors_and_never_opens_the_matrix(tmp_path, monkeypatch):
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_MODE", "performance")
    index = embeddings.get_embedding_index(tmp_path)
    page = _page(
        tmp_path, "Knowledge Base/Notes/garden.md", "insight",
        "- [finding] A latch closes the kiln ^latch\n- [preference, decision] Use a sitter ^sitter",
    )
    state = semantic_index.build_parent_index_state(tmp_path, page)
    vector = np.zeros(embedding_index.VECTOR_DIM, dtype=np.float32)
    vector[0] = 1
    index.upsert_semantic_units(state, np.stack((vector, vector)), page.stat().st_mtime)
    loader = index.prepare_unit_reach()
    assert loader is not None
    loader.join(timeout=5)
    assert not loader.is_alive()

    monkeypatch.setattr(embeddings, "embed_query_if_loaded", lambda _query, **_kwargs: vector)

    def forbid_matrix_read():
        raise AssertionError("request tried to open the vector sidecar for a matrix load")

    with monkeypatch.context() as patch:
        patch.setattr(index, "_connect", forbid_matrix_read)
        # A first connector request can load an unrelated registry after vector warm-up.
        entity_types.load_entity_types(tmp_path)
        ranked = unit_ranking.rank(tmp_path, "furnace", "")

    assert ranked.search == "meaning"
    assert [ref.rpartition("#")[2] for _path, ref in ranked.rules] == ["sitter"]
    assert [ref.rpartition("#")[2] for _path, ref in ranked.units] == ["latch"]

    for body, count in (
        ("- [constraint] Use a gauge ^gauge\n- [finding] Check the latch ^latch", 2),
        ("- [constraint] Use a different valve ^valve", 1),
    ):
        page = _page(tmp_path, state.path, "insight", body)
        state = semantic_index.build_parent_index_state(tmp_path, page)
        index.upsert_semantic_units(state, np.stack([vector] * count), page.stat().st_mtime)

    # A second warm-up or a query here could hide a missed write notification.
    deadline = time.monotonic() + 5
    while index.cache_status().get("unit_reach_rows") != 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert index.cache_status()["unit_reach_rows"] == 1

    ranked = unit_ranking.rank(tmp_path, "furnace", "")
    assert ranked.search == "meaning"
    assert [ref.rpartition("#")[2] for _path, ref in ranked.rules] == ["valve"]
    assert ranked.units == ()


def test_a_matrix_one_write_behind_still_ranks_by_meaning_and_says_a_write_is_pending(tmp_path, monkeypatch):
    """Ranking by words after every save would cost meaning search on most turns of a session that saves."""
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_MODE", "performance")
    index = embeddings.get_embedding_index(tmp_path)
    vector = np.zeros(embedding_index.VECTOR_DIM, dtype=np.float32)
    vector[0] = 1
    page = _page(tmp_path, "Knowledge Base/Notes/garden.md", "insight", "- [preference, decision] Use a sitter ^sitter")
    state = semantic_index.build_parent_index_state(tmp_path, page)
    index.upsert_semantic_units(state, np.stack((vector,)), page.stat().st_mtime)
    loader = index.prepare_unit_reach()
    assert loader is not None
    loader.join(timeout=5)
    monkeypatch.setattr(embeddings, "embed_query_if_loaded", lambda _query, **_kwargs: vector)
    # Hold the matrix at its first write, as it is while the background refresh catches up with the next one.
    monkeypatch.setattr(index, "_unit_reach_changed", lambda *_args, **_kwargs: None)
    later = _page(tmp_path, "Knowledge Base/Notes/shed.md", "insight", "- [constraint] Use a valve ^valve")
    later_state = semantic_index.build_parent_index_state(tmp_path, later)
    index.upsert_semantic_units(later_state, np.stack((vector,)), later.stat().st_mtime)

    ranked = unit_ranking.rank(tmp_path, "furnace", "")

    assert ranked.search == "meaning" and ranked.pending
    assert [ref.rpartition("#")[2] for _path, ref in ranked.rules] == ["sitter"]


@pytest.mark.skipif(not lexstore.fts5_available(), reason="unit word ranking needs FTS5")
def test_an_unreadable_vector_publication_ranks_by_words(tmp_path, monkeypatch):
    """A vector store that is busy for a moment must not fail the search that words can still answer."""
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_MODE", "performance")
    index = embeddings.get_embedding_index(tmp_path)
    vector = np.zeros(embedding_index.VECTOR_DIM, dtype=np.float32)
    vector[0] = 1
    page = _page(tmp_path, "Knowledge Base/Notes/garden.md", "insight", "- [constraint] Oil the kiln hinge ^hinge")
    state = semantic_index.build_parent_index_state(tmp_path, page)
    index.upsert_semantic_units(state, np.stack((vector,)), page.stat().st_mtime)
    loader = index.prepare_unit_reach()
    assert loader is not None
    loader.join(timeout=5)
    _publish_words(tmp_path, (page,))
    monkeypatch.setattr(embedding_index.sidecar_store, "peek_sidecar_token", lambda *_args, **_kwargs: None)

    with principal.request_scope(principal.owner_principal(surface="library")):
        ranked = unit_ranking.rank(tmp_path, "kiln hinge", "")

    assert ranked.search == "words"
    assert [ref.rpartition("#")[2] for _path, ref in ranked.rules] == ["hinge"]


@pytest.mark.parametrize("search", ["meaning", "words"])
def test_tied_units_keep_their_order_when_one_page_moves(tmp_path, monkeypatch, search):
    if search == "words" and not lexstore.fts5_available():
        pytest.skip("unit word ranking needs FTS5")
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setenv("EVERMATTER_MODE", "performance")
    vector = np.zeros(embedding_index.VECTOR_DIM, dtype=np.float32)
    vector[0] = 1
    monkeypatch.setattr(embeddings, "embed_query_if_loaded", lambda _query, **_kwargs: vector)

    orders = []
    for title, name in (("Alpha garden", "a-garden"), ("Zebra shed", "z-shed")):
        root = tmp_path / name
        pages = (
            _page(
                root, f"Knowledge Base/Notes/{name}.md", "insight",
                "- [finding] Zircon seals kiln hinges ^zircon", title=title,
            ),
            _page(
                root, "Knowledge Base/Notes/m-workshop.md", "insight",
                "- [finding] Quartz seals kiln hinges ^quartz", title="Middle workshop",
            ),
        )
        if search == "meaning":
            index = embeddings.get_embedding_index(root)
            for page in pages:
                state = semantic_index.build_parent_index_state(root, page)
                index.upsert_semantic_units(state, vector[None, :], page.stat().st_mtime)
            loader = index.prepare_unit_reach()
            assert loader is not None
            loader.join(timeout=5)
            assert not loader.is_alive()
        else:
            _publish_words(root, pages)

        with principal.request_scope(principal.owner_principal(surface="library")):
            for focus in ("", "hinges"):
                ranked = unit_ranking.rank(root, "kiln", focus)
                assert ranked.search == search
                order = tuple(ref.rpartition("#")[2] for _path, ref in ranked.units)
                assert set(order) == {"zircon", "quartz"}
                orders.append(order)
    assert orders == [orders[0]] * len(orders)


def test_ranking_propagates_an_expired_budget(tmp_path):
    with request_budget.bound_to(0), pytest.raises(request_budget.ReadBudgetExhausted):
        unit_ranking.rank(tmp_path, "kiln repair", "")
