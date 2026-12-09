"""Heavy recall stages yield to what is left of the request budget.

Yielding removes stages; it never reorders. Every ordering assertion here
compares a budgeted call against the call that never asked for the stage at
all, because "we skipped the reranker" and "we half-applied the reranker" are
the two outcomes a user cannot tell apart from the hits alone.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from evermatter import commands, lexstore, request_budget
from evermatter import context_pack as context_pack_module
from evermatter import find as find_module
from evermatter.governance.principal import library_scope


@pytest.fixture
def budget_free():
    """No budget bound, whatever a previous test left behind."""
    token = request_budget.set_current(None)
    try:
        yield
    finally:
        request_budget.reset_current(token)


@pytest.fixture
def bind_budget():
    tokens = []

    def _bind(seconds: float) -> request_budget.RequestBudget:
        budget = request_budget.RequestBudget(seconds=seconds)
        tokens.append(request_budget.set_current(budget))
        return budget

    try:
        yield _bind
    finally:
        for token in reversed(tokens):
            request_budget.reset_current(token)


@pytest.fixture
def reversing_reranker(monkeypatch: pytest.MonkeyPatch):
    """A reranker that visibly reorders, so a skipped one is distinguishable.

    Without this the suite's disabled embeddings make every rerank soft-fail
    into the fused order, and a test asserting "the order is the unreranked
    order" would pass even if the budget check never ran.
    """
    from evermatter import embeddings

    def _scores(_query: str, passages: list[str]) -> list[float]:
        return [float(index) * 1000.0 for index in range(len(passages))]

    monkeypatch.setattr(embeddings, "rerank_pairs", _scores)


def _paths(result) -> list[str]:
    hits = result["hits"] if isinstance(result, dict) else result
    return [str(hit.get("path") or "") for hit in hits]


def _pack(result) -> dict:
    assert isinstance(result, dict)
    return result["pack"]


QUERY = "metabolism"
#: Time for the search itself but for no heavy stage's reserve. A budget that has already run out
#: would also cut the search's own lanes at their deadline, which `test_request_paths_budget` covers.
TIGHT = min(request_budget.RERANK_RESERVE_SECONDS, request_budget.PACK_RESERVE_SECONDS) - 1.0


def test_the_reranker_reorders_when_it_is_afforded(
    vault: Path, budget_free, reversing_reranker
) -> None:
    """The control for every rerank assertion below: skipping is observable."""
    unreranked = _paths(commands.op_find(vault, query=QUERY, rerank=False, limit=5))
    reranked = _paths(commands.op_find(vault, query=QUERY, rerank=True, limit=5))

    assert len(unreranked) >= 2
    assert reranked != unreranked


def test_rerank_is_skipped_under_a_tight_budget(
    vault: Path, bind_budget, reversing_reranker
) -> None:
    unreranked = _paths(commands.op_find(vault, query=QUERY, rerank=False, limit=5))

    budget = bind_budget(TIGHT)
    result = commands.op_find(vault, query=QUERY, rerank=True, limit=5)

    assert budget.skipped == ["rerank"]
    assert _paths(result) == unreranked
    assert result["budget"]["applied"] is True
    assert result["budget"]["skipped"] == ["rerank"]


def test_a_cold_reranker_needs_the_larger_reserve(
    vault: Path, bind_budget, reversing_reranker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cold load runs inside the request, so residency changes the reserve."""
    from evermatter import embeddings

    monkeypatch.setattr(embeddings, "_RERANKER", None, raising=False)
    # Comfortably above the warm reserve, comfortably below the cold one.
    between = (
        request_budget.RERANK_RESERVE_SECONDS + request_budget.RERANK_COLD_RESERVE_SECONDS
    ) / 2.0
    assert (
        request_budget.RERANK_RESERVE_SECONDS
        < between
        < request_budget.RERANK_COLD_RESERVE_SECONDS
    )

    budget = bind_budget(between)
    commands.op_find(vault, query=QUERY, rerank=True, limit=5)

    assert budget.skipped == ["rerank"]


@library_scope()
def test_skipped_rerank_does_not_cache_an_incomplete_result(
    vault: Path, bind_budget, reversing_reranker, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import embeddings

    calls = []
    score = embeddings.rerank_pairs

    def counted_scores(query, passages):
        calls.append(query)
        return score(query, passages)

    monkeypatch.setattr(embeddings, "rerank_pairs", counted_scores)
    budget = bind_budget(TIGHT)
    skipped = commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    assert budget.skipped == ["rerank"]
    assert calls == []

    bind_budget(3600.0)
    completed = commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    assert calls == [QUERY]
    assert _paths(completed) != _paths(skipped)
    assert "budget" not in completed

    cached = commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    assert calls == [QUERY]
    assert _paths(cached) == _paths(completed)


@library_scope()
@pytest.mark.parametrize("result_level", ["page", "unit"])  # Each level stores its results at its own site.
def test_a_search_cut_at_the_deadline_does_not_cache_its_shorter_result(
    vault: Path, bind_budget, result_level: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search whose deadline passes once its lexical reads are done leaves out the stages it has no time
    for and still answers. The hot cache kept that answer, so the next caller, with time for every stage,
    was served it with nothing said."""
    search = {"query": QUERY, "limit": 10, "result_level": result_level, "include_timings": True}
    uncut = commands.op_find(vault, **search)
    find_module.clear_cache()

    budget = bind_budget(3600.0)
    began = request_budget.skipped_at_deadline
    ranked_units = lexstore.search_semantic_units

    def deadline_as_the_optional_stages_begin(stage: str) -> bool:
        budget.deadline = time.monotonic()
        return began(stage)

    def deadline_after_the_unit_ranking(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        try:
            return ranked_units(*args, **kwargs)
        finally:
            budget.deadline = time.monotonic()

    with monkeypatch.context() as patch:
        patch.setattr(request_budget, "skipped_at_deadline", deadline_as_the_optional_stages_begin)
        patch.setattr(lexstore, "search_semantic_units", deadline_after_the_unit_ranking)
        cut = commands.op_find(vault, **search)
    assert budget.yielded() and cut["budget"]

    bind_budget(3600.0)
    full = commands.op_find(vault, **search)
    assert full["timings"]["cache"] == {"enabled": True, "hit": False}
    assert "budget" not in full and full["hits"] == uncut["hits"]


@library_scope()
def test_a_search_that_loses_its_widening_to_the_deadline_names_it_and_is_not_cached(
    vault: Path, warm_managed_cell, bind_budget, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The managed widening outside the knowledge base is optional: when the deadline stops the read that
    finds its pages, the search answers without it. It left no word of that on its budget, so the reply
    looked whole and the cache kept it for the next caller, who has the time to widen."""
    outside = vault / "Reference" / "widen-outside.md"
    outside.parent.mkdir(exist_ok=True)
    outside.write_text("# Widen\n\nwideningbudgetmarker\n", encoding="utf-8")
    warm_managed_cell(vault)
    search = {"query": "wideningbudgetmarker", "widen_outside_kb": True, "include_timings": True}
    # A different limit keeps this call's cached answer from serving the budgeted calls below.
    uncut = commands.op_find(vault, limit=11, **search)
    assert _paths(uncut) == ["Reference/widen-outside.md"]

    budget = bind_budget(3600.0)
    eligible = lexstore.LexicalStore.search_eligible_parent_paths_result

    def at_the_deadline(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        budget.deadline = time.monotonic()
        return eligible(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(lexstore.LexicalStore, "search_eligible_parent_paths_result", at_the_deadline)
        cut = commands.op_find(vault, **search)

    assert find_module._OUTSIDE_KB_STAGE in budget.truncated
    assert _paths(cut) == [] and cut["budget"]
    bind_budget(3600.0)
    full = commands.op_find(vault, **search)
    assert full["timings"]["cache"] == {"enabled": True, "hit": False}
    assert _paths(full) == _paths(uncut) and "budget" not in full


@library_scope()
def test_a_filtered_widening_cut_by_the_deadline_names_only_the_widening(
    vault: Path, warm_managed_cell, bind_budget, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A filtered widening resolves its eligible pages through the search's own read path, whose deadline
    refusal names `search`. The search answered without the widening, so its budget now names only the
    widening, and the reply still carries the knowledge-base hit."""
    inside = vault / "Knowledge Base" / "Notes" / "widen-inside.md"
    inside.parent.mkdir(parents=True, exist_ok=True)
    inside.write_text(
        "---\ntype: insight\nupdated: 2026-01-01\n---\n\n# Inside\n\nwideningfilterbudgetmarker\n", encoding="utf-8"
    )
    outside = vault / "Reference" / "widen-outside.md"
    outside.parent.mkdir(exist_ok=True)
    outside.write_text(
        "---\ntype: reference\nupdated: 2026-01-01\n---\n\n# Widen\n\nwideningfilterbudgetmarker\n", encoding="utf-8"
    )
    warm_managed_cell(vault)
    search = {
        "query": "wideningfilterbudgetmarker", "widen_outside_kb": True,
        "filters": {"page.updated": {"$gte": "2000-01-01"}},
    }
    uncut = commands.op_find(vault, limit=11, **search)
    assert _paths(uncut) == ["Knowledge Base/Notes/widen-inside.md", "Reference/widen-outside.md"]

    budget = bind_budget(3600.0)
    eligible = lexstore.LexicalStore.search_eligible_parent_paths_result

    def at_the_deadline(self, eligibility, scope, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if scope == "vault":  # the widening's read; the knowledge-base read has run
            budget.deadline = time.monotonic()
        return eligible(self, eligibility, scope, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(lexstore.LexicalStore, "search_eligible_parent_paths_result", at_the_deadline)
        cut = commands.op_find(vault, **search)

    assert _paths(cut) == ["Knowledge Base/Notes/widen-inside.md"]
    assert budget.truncated == [find_module._OUTSIDE_KB_STAGE]


@library_scope()
def test_a_mixed_search_whose_widening_ranking_read_is_cut_names_the_widening(
    vault: Path, warm_managed_cell, bind_budget, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mixed search ranks the widening's candidates on a catalogue read of their own. The deadline there
    drops the widening and the search goes on; its budget named `search` and left the widening out."""
    inside = vault / "Knowledge Base" / "Notes" / "widen-inside.md"
    inside.parent.mkdir(parents=True, exist_ok=True)
    inside.write_text(
        "---\ntype: insight\nupdated: 2026-01-01\n---\n\n# Inside\n\nwideningmixedbudgetmarker\n", encoding="utf-8"
    )
    outside = vault / "Reference" / "widen-outside.md"
    outside.parent.mkdir(exist_ok=True)
    outside.write_text(
        "---\ntype: reference\nupdated: 2026-01-01\n---\n\n# Widen\n\nwideningmixedbudgetmarker\n", encoding="utf-8"
    )
    warm_managed_cell(vault)
    search = {"query": "wideningmixedbudgetmarker", "widen_outside_kb": True, "result_level": "mixed"}
    budget = bind_budget(3600.0)
    ranked = lexstore.eligibility_metadata_result

    def at_the_deadline(vault_root, paths, *, scope, **kwargs):  # noqa: ANN001, ANN003, ANN202
        if scope == "vault" and kwargs.get("include_ranking"):  # the widening's read
            budget.deadline = time.monotonic()
        return ranked(vault_root, paths, scope=scope, **kwargs)

    monkeypatch.setattr(lexstore, "eligibility_metadata_result", at_the_deadline)
    cut = commands.op_find(vault, **search)

    assert "Knowledge Base/Notes/widen-inside.md" in _paths(cut)
    assert budget.truncated == [find_module._OUTSIDE_KB_STAGE]


@library_scope()
def test_a_mixed_search_whose_unit_window_proof_is_cut_names_that_proof(
    vault: Path, warm_managed_cell, bind_budget, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mixed search proves its unit candidate window with one structure read of the pages it kept. The
    deadline there only withdraws the proof: the search answers and says the window is unproven. Its budget
    named `search`, as if a needed read had ended the call, though the call did not end."""
    notes = vault / "Knowledge Base" / "Notes"
    notes.mkdir(parents=True, exist_ok=True)
    for name, units in (("dominant", 170), ("trailing", 1)):
        body = "\n".join(f"- [config] windowproofmarker reading {index} ^reading-{index}" for index in range(units))
        (notes / f"{name}.md").write_text(
            f"---\ntype: insight\nupdated: 2026-07-16\n---\n\n# {name}\n\n{body}\n", encoding="utf-8"
        )
    warm_managed_cell(vault)
    search = {
        "query": "windowproofmarker", "mode": "keyword", "scope": "kb-only", "graph": False,
        "result_level": "mixed", "limit": 4,
    }
    budget = bind_budget(3600.0)
    read = lexstore.eligibility_metadata_result

    def at_the_deadline(vault_root, paths, *, scope, **kwargs):  # noqa: ANN001, ANN003, ANN202
        if kwargs.get("include_structure"):  # the window proof's read
            budget.deadline = time.monotonic()
        return read(vault_root, paths, scope=scope, **kwargs)

    monkeypatch.setattr(lexstore, "eligibility_metadata_result", at_the_deadline)
    cut = commands.op_find(vault, **search)

    assert cut["hits"]
    assert "semantic_units_candidate_window" in cut.get("degraded", [])
    assert budget.truncated == ["semantic_units_candidate_window"]


def test_a_warm_reranker_runs_inside_the_same_budget(
    vault: Path, bind_budget, reversing_reranker, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter import embeddings

    monkeypatch.setattr(embeddings, "_RERANKER", object(), raising=False)
    unreranked = _paths(commands.op_find(vault, query=QUERY, rerank=False, limit=5))
    between = (
        request_budget.RERANK_RESERVE_SECONDS + request_budget.RERANK_COLD_RESERVE_SECONDS
    ) / 2.0

    budget = bind_budget(between)
    result = commands.op_find(vault, query=QUERY, rerank=True, limit=5)

    assert budget.skipped == []
    assert _paths(result) != unreranked


def test_graph_enrich_is_skipped_when_only_the_pack_fits(
    vault: Path, bind_budget
) -> None:
    reserve = request_budget.PACK_RESERVE_SECONDS + (
        request_budget.GRAPH_ENRICH_RESERVE_SECONDS / 2.0
    )
    budget = bind_budget(reserve)

    result = commands.op_find(
        vault, query=QUERY, pack=True, graph_enrich=True, limit=5
    )

    assert budget.skipped == ["graph_enrich"]
    assert "graph" not in _pack(result)
    assert result["budget"]["skipped"] == ["graph_enrich"]


def test_the_deep_pack_is_skipped_when_it_cannot_be_afforded(
    vault: Path, bind_budget
) -> None:
    budget = bind_budget(TIGHT)

    result = commands.op_find(vault, query=QUERY, pack=True, limit=5)

    assert budget.skipped == ["pack"]
    assert result["pack"] is None
    assert result["budget"]["skipped"] == ["pack"]


@pytest.mark.parametrize("remaining_after_load", [0.0, 1.0])
def test_graph_enrichment_rechecks_its_reserve_after_pack_loading(
    vault: Path, bind_budget, monkeypatch: pytest.MonkeyPatch, remaining_after_load: float
) -> None:
    budget = bind_budget(3600.0)
    clock = [budget.deadline - 100.0]
    load_parent = context_pack_module._load_parent_snapshot
    enriched = []

    def slow_parent_load(*args, **kwargs):
        page = load_parent(*args, **kwargs)
        clock[0] = budget.deadline - remaining_after_load
        return page

    monkeypatch.setattr(context_pack_module, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(context_pack_module, "_load_parent_snapshot", slow_parent_load)
    monkeypatch.setattr(
        context_pack_module, "_graph_enrichment", lambda *_args: enriched.append(True)
    )

    result = commands.op_find(vault, query=QUERY, pack=True, graph_enrich=True, limit=5)

    assert enriched == []
    assert _pack(result)["packed_paths"]
    assert "graph" not in _pack(result)
    assert result["budget"]["skipped"] == ["graph_enrich"]


def test_the_deep_pack_truncates_at_the_deadline(
    vault: Path, bind_budget, budget_free, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pack that started and ran out of clock is a prefix, and says so."""
    full = _pack(commands.op_find(vault, query=QUERY, pack=True, limit=5))
    assert len(full["packed_paths"]) >= 2

    budget = bind_budget(3600.0)
    calls = {"n": 0}

    def _clock() -> float:
        calls["n"] += 1
        # One group packed, then the deadline arrives.
        return budget.deadline - 1.0 if calls["n"] <= 1 else budget.deadline + 1.0

    monkeypatch.setattr(context_pack_module, "_monotonic", _clock)

    result = commands.op_find(vault, query=QUERY, pack=True, limit=5)
    packed = _pack(result)

    assert budget.truncated == ["pack"]
    assert packed["packed_paths"] == full["packed_paths"][: len(packed["packed_paths"])]
    assert len(packed["packed_paths"]) < len(full["packed_paths"])
    assert context_pack_module.DEADLINE_TRUNCATION in packed["truncation"]
    assert result["budget"]["truncated"] == ["pack"]


def test_a_deep_pack_that_expires_on_its_last_parent_keeps_the_parent(
    vault: Path, bind_budget, budget_free, monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = _pack(commands.op_find(vault, query=QUERY, pack=True, limit=1))
    assert len(full["packed_paths"]) == 1
    budget = bind_budget(3600.0)
    clock = [budget.deadline - 90.0]
    original = context_pack_module._load_parent_snapshot

    def load_then_expire(*args, **kwargs):
        snapshot = original(*args, **kwargs)
        clock[0] = budget.deadline
        return snapshot

    monkeypatch.setattr(context_pack_module, "_load_parent_snapshot", load_then_expire)
    monkeypatch.setattr(context_pack_module, "_monotonic", lambda: clock[0])

    result = commands.op_find(vault, query=QUERY, pack=True, limit=1)

    assert result["pack"]["packed_paths"] == full["packed_paths"]
    assert result["budget"]["truncated"] == ["pack"]
    assert result["pack"]["truncation"].count(context_pack_module.DEADLINE_TRUNCATION) == 1
    assert result["pack"]["claims"] == {}
    assert result["pack"]["neighborhood"] == []


def test_a_deep_pack_keeps_only_the_claim_completed_at_the_deadline(
    vault: Path, bind_budget, budget_free, monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = _pack(commands.op_find(vault, query=QUERY, pack=True, limit=5))
    assert len(full["claims"]) >= 2
    budget = bind_budget(3600.0)
    clock = [budget.deadline - 90.0]
    extract = context_pack_module._extract_claims

    def extract_then_expire(page, **kwargs):
        assert clock[0] < budget.deadline, "a new claim started after the deadline"
        claims = extract(page, **kwargs)
        clock[0] = budget.deadline
        return claims

    monkeypatch.setattr(context_pack_module, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(context_pack_module, "_extract_claims", extract_then_expire)

    result = commands.op_find(vault, query=QUERY, pack=True, limit=5)

    assert result["pack"]["packed_paths"] == full["packed_paths"]
    assert list(result["pack"]["claims"].items()) == list(full["claims"].items())[:1]
    assert result["budget"]["truncated"] == ["pack"]


def test_a_deep_pack_that_expires_at_tension_keeps_earlier_claims(
    vault: Path, bind_budget, budget_free, monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = _pack(commands.op_find(vault, query=QUERY, pack=True, limit=5))
    budget = bind_budget(3600.0)
    clock = [budget.deadline - 90.0]

    def finish_without_pairs(*args, **kwargs):
        clock[0] = budget.deadline
        return {}, set()

    monkeypatch.setattr(context_pack_module, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(
        context_pack_module.corpus_aware, "pairwise_best_cosine_from_sidecar", finish_without_pairs,
    )

    result = commands.op_find(vault, query=QUERY, pack=True, limit=5)

    assert clock[0] == budget.deadline
    assert result["pack"]["claims"] == full["claims"]
    assert result["budget"]["truncated"] == ["pack"]


def test_a_call_that_fits_the_budget_is_unchanged(
    vault: Path, bind_budget, budget_free, reversing_reranker
) -> None:
    """Byte-identical to today's response: no budget key, same shape."""
    unbudgeted = commands.op_find(
        vault, query=QUERY, rerank=True, pack=True, graph_enrich=True, limit=5
    )

    budget = bind_budget(3600.0)
    budgeted = commands.op_find(
        vault, query=QUERY, rerank=True, pack=True, graph_enrich=True, limit=5
    )

    assert budget.skipped == []
    assert budget.truncated == []
    assert type(budgeted) is type(unbudgeted)
    assert set(budgeted) == set(unbudgeted)
    assert "budget" not in budgeted
    assert _paths(budgeted) == _paths(unbudgeted)
    assert _pack(budgeted) == _pack(unbudgeted)


def test_a_tight_budget_with_nothing_to_skip_carries_no_budget_key(
    vault: Path, bind_budget, budget_free
) -> None:
    """The block is advisory, so a call that lost nothing must not carry it."""
    unbudgeted = commands.op_find(vault, query=QUERY, limit=5)

    budget = bind_budget(TIGHT)
    budgeted = commands.op_find(vault, query=QUERY, limit=5)

    assert budget.skipped == []
    assert budget.truncated == []
    assert isinstance(budgeted, list)
    assert budgeted == unbudgeted


def test_the_compact_recall_product_says_a_skipped_stage_in_one_notice(
    vault: Path, bind_budget, reversing_reranker
) -> None:
    budget = bind_budget(TIGHT)

    result = commands.op_ask_memory(
        vault, query=QUERY, rerank=True, detail="compact", limit=5
    )

    assert budget.skipped == ["rerank"]
    assert isinstance(result, dict)
    # The agent reads one sentence; the raw block stays for a caller that asks for timings.
    assert "time limit" in result["notice"]
    assert "budget" not in result


def test_a_local_call_with_no_budget_skips_nothing(
    vault: Path, budget_free, reversing_reranker
) -> None:
    result = commands.op_find(
        vault, query=QUERY, rerank=True, pack=True, graph_enrich=True, limit=5
    )

    assert request_budget.current() is None
    assert "budget" not in (result if isinstance(result, dict) else {})
    assert "graph" in _pack(result)
