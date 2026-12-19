"""Heavy recall stages yield to what is left of the request budget.

Yielding removes stages; it never reorders. Every ordering assertion here
compares a budgeted call against the call that never asked for the stage at
all, because "we skipped the reranker" and "we half-applied the reranker" are
the two outcomes a user cannot tell apart from the hits alone.
"""

from __future__ import annotations

import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import (
    bounded_rerank,
    commands,
    embeddings,
    lexstore,
    readiness,
    request_budget,
    runtime_resources,
)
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


def _passage_scores(passages: list[str]) -> list[float]:
    # From the passage alone: a budgeted rerank scores in batches, so a score taken from a passage's
    # place in one call would rank each batch's first passage alike.
    return [float(zlib.crc32(passage.encode("utf-8"))) for passage in passages]


@pytest.fixture
def reversing_reranker(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """A resident reranker that visibly reorders, so a skipped one is distinguishable; the size of each call.

    Without this the suite's disabled embeddings make every rerank soft-fail
    into the fused order, and a test asserting "the order is the unreranked
    order" would pass even if the budget check never ran.
    """
    calls: list[int] = []

    def _scores(_query: str, passages: list[str]) -> list[float]:
        calls.append(len(passages))
        return _passage_scores(passages)

    monkeypatch.setattr(embeddings, "rerank_pairs", _scores)
    # Resident, so a budgeted search scores instead of starting a background load.
    monkeypatch.setattr(embeddings, "_RERANKER", object(), raising=False)
    return calls


@pytest.fixture
def cold_reranker(reversing_reranker, monkeypatch: pytest.MonkeyPatch):
    """A reranker that is not resident. Its load waits for `release`, then fails with `error` or loads."""
    monkeypatch.setattr(embeddings, "_RERANKER", None, raising=False)
    monkeypatch.setattr(bounded_rerank, "_failure", None)
    monkeypatch.setattr(bounded_rerank, "_loader", None)
    load = SimpleNamespace(threads=[], started=threading.Event(), release=threading.Event(), error=None)

    def get_reranker():  # noqa: ANN202
        load.threads.append(threading.current_thread().name)
        load.started.set()
        load.release.wait(30)
        if load.error is not None:
            raise load.error
        embeddings._RERANKER = object()
        return embeddings._RERANKER

    monkeypatch.setattr(embeddings, "get_reranker", get_reranker)
    yield load
    load.release.set()
    _join(bounded_rerank.LOAD_THREAD)


def _join(thread_name: str) -> None:
    for thread in threading.enumerate():
        if thread.name == thread_name:
            thread.join(30)


def _deadline_as_the_rerank_starts(
    monkeypatch: pytest.MonkeyPatch, budget: request_budget.RequestBudget, seconds: float
) -> None:
    """Leave the budget `seconds` the moment the search asks whether its reranker is warming."""
    should_defer = readiness.should_defer

    def at_the_rerank(component: str) -> bool:
        if component == "reranker":
            budget.deadline = time.monotonic() + seconds
        return should_defer(component)

    monkeypatch.setattr(readiness, "should_defer", at_the_rerank)


#: More candidates than one scoring batch holds.
BATCH_QUERY = "rerankbatchmarker"


def _batch_corpus(vault: Path) -> None:
    notes = vault / "Knowledge Base" / "Notes"
    notes.mkdir(parents=True, exist_ok=True)
    for index in range(12):
        (notes / f"batch-{index:02d}.md").write_text(
            f"---\ntype: insight\nupdated: 2026-07-{index + 1:02d}\n---\n\n# Batch {index:02d}\n\n"
            f"{BATCH_QUERY} reading number {index}\n",
            encoding="utf-8",
        )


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


@library_scope()
def test_a_cold_reranker_defers_and_starts_one_background_load(
    vault: Path, bind_budget, cold_reranker
) -> None:
    """A budgeted search loaded a cold cross-encoder inside itself, so the first search after an idle spell
    answered after its client had stopped waiting."""
    fused = _paths(commands.op_find(vault, query=QUERY, rerank=False, limit=5))

    budget = bind_budget(3600.0)
    first = commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    second = commands.op_find(vault, query=QUERY, rerank=True, limit=5)

    assert cold_reranker.started.wait(10)
    # One load, which the second search found still running.
    assert cold_reranker.threads == [bounded_rerank.LOAD_THREAD]
    assert _paths(first) == _paths(second) == fused
    assert "reranker" in first["warming"]["components"]
    assert "reranker" in second["warming"]["components"]
    assert budget.skipped == [] and budget.truncated == []

    cold_reranker.release.set()
    _join(bounded_rerank.LOAD_THREAD)
    loaded = commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    assert _paths(loaded) != fused, "the deferred answer was served from the cache"


@pytest.mark.parametrize(
    ("error", "reason"),
    [(OSError("model files missing"), "runtime_failure"), (ImportError("no backend"), "dependency_unavailable")],
)
def test_a_failed_background_load_is_reported_for_a_minute_without_a_new_load(
    vault: Path, bind_budget, cold_reranker, monkeypatch: pytest.MonkeyPatch, error: Exception, reason: str
) -> None:
    """A load that failed would be retried by every search, each one paying for the attempt again."""
    cold_reranker.error = error
    cold_reranker.release.set()
    bind_budget(3600.0)
    commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    _join(bounded_rerank.LOAD_THREAD)

    failed = commands.op_find(vault, query=QUERY, rerank=True, limit=5, include_timings=True)

    assert cold_reranker.threads == [bounded_rerank.LOAD_THREAD]
    assert "rerank" in failed["degraded"]
    assert "reranker" not in failed.get("warming", {}).get("components", [])
    assert failed["timings"]["profile"]["rerank"]["reason"] == reason

    monkeypatch.setattr(bounded_rerank, "LOAD_RETRY_SECONDS", 0.0)
    commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    _join(bounded_rerank.LOAD_THREAD)
    assert len(cold_reranker.threads) == 2


@library_scope()
def test_a_load_refused_by_a_busy_model_gate_is_not_a_failed_load(
    vault: Path, bind_budget, cold_reranker
) -> None:
    """A busy model gate is not a failed load. Fails when it starts the failed-load back-off, which would
    report the reranker unavailable and start no new load until the back-off ends."""
    cold_reranker.error = runtime_resources.ModelBusyError("model compute is at its admitted capacity")
    cold_reranker.release.set()
    budget = bind_budget(3600.0)
    commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    _join(bounded_rerank.LOAD_THREAD)

    again = commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    _join(bounded_rerank.LOAD_THREAD)

    assert "reranker" in again["warming"]["components"]
    assert "rerank" not in again.get("degraded", [])
    assert budget.skipped == [] and budget.truncated == []
    assert cold_reranker.threads == [bounded_rerank.LOAD_THREAD, bounded_rerank.LOAD_THREAD]


@library_scope()
def test_skipped_rerank_does_not_cache_an_incomplete_result(
    vault: Path, bind_budget, reversing_reranker
) -> None:
    budget = bind_budget(TIGHT)
    skipped = commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    assert budget.skipped == ["rerank"]
    assert reversing_reranker == []

    bind_budget(3600.0)
    completed = commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    scored = len(reversing_reranker)
    assert scored
    assert _paths(completed) != _paths(skipped)
    assert "budget" not in completed

    cached = commands.op_find(vault, query=QUERY, rerank=True, limit=5)
    assert len(reversing_reranker) == scored
    assert _paths(cached) == _paths(completed)


def test_a_rerank_that_finishes_in_time_takes_the_unbudgeted_order(
    vault: Path, bind_budget, budget_free, reversing_reranker
) -> None:
    """A budgeted rerank scores in batches; batching must not change the order one whole call gives."""
    _batch_corpus(vault)
    fused = _paths(commands.op_find(vault, query=BATCH_QUERY, rerank=False, limit=5))
    unbudgeted = _paths(commands.op_find(vault, query=BATCH_QUERY, rerank=True, limit=5))
    whole = list(reversing_reranker)
    reversing_reranker.clear()

    bind_budget(3600.0)
    budgeted = commands.op_find(vault, query=BATCH_QUERY, rerank=True, limit=5)

    assert len(whole) == 1 and whole[0] > bounded_rerank.BATCH_PAIRS
    assert len(reversing_reranker) > 1 and sum(reversing_reranker) == whole[0]
    assert max(reversing_reranker) <= bounded_rerank.BATCH_PAIRS
    assert _paths(budgeted) == unbudgeted != fused
    assert "budget" not in budgeted


@library_scope()
def test_a_late_scorer_leaves_the_fused_order_and_stops_within_one_batch(
    vault: Path, bind_budget, reversing_reranker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scorer that outlasted the wait held the answer until it finished, after the client had gone."""
    _batch_corpus(vault)
    fused = _paths(commands.op_find(vault, query=BATCH_QUERY, rerank=False, limit=5))
    batches: list[int] = []
    release = threading.Event()

    def slow_scores(_query: str, passages: list[str]) -> list[float]:
        batches.append(len(passages))
        release.wait(30)
        return _passage_scores(passages)

    # No rerank reserve, so the wait is the short time left before the delivery reserve.
    monkeypatch.setattr(request_budget, "RERANK_RESERVE_SECONDS", 0.0)
    budget = bind_budget(3600.0)
    with monkeypatch.context() as patch:
        _deadline_as_the_rerank_starts(patch, budget, request_budget.DELIVERY_RESERVE_SECONDS + 0.3)
        patch.setattr(embeddings, "rerank_pairs", slow_scores)
        try:
            cut = commands.op_find(vault, query=BATCH_QUERY, rerank=True, limit=5)
        finally:
            release.set()
            _join(bounded_rerank.SCORER_THREAD)

    assert batches == [bounded_rerank.BATCH_PAIRS], "the scorer went on after its caller left"
    assert _paths(cut) == fused
    assert budget.truncated == ["rerank"]
    assert cut["budget"]["truncated"] == ["rerank"]

    bind_budget(3600.0)
    assert _paths(commands.op_find(vault, query=BATCH_QUERY, rerank=True, limit=5)) != fused


@library_scope()
def test_a_busy_scorer_marks_the_answer_degraded_not_budget_or_warming(
    vault: Path, bind_budget, reversing_reranker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search waited behind another search's scoring for as long as that took."""
    fused = _paths(commands.op_find(vault, query=QUERY, rerank=False, limit=5))
    holding = threading.Event()
    release = threading.Event()

    def scores(query: str, passages: list[str]) -> list[float]:
        if query == "another search":
            holding.set()
            release.wait(30)
        return _passage_scores(passages)

    monkeypatch.setattr(embeddings, "rerank_pairs", scores)
    other = threading.Thread(
        target=bounded_rerank.score,
        args=(request_budget.RequestBudget(seconds=60.0), "another search", ["its passage"]),
    )
    other.start()
    try:
        assert holding.wait(10)
        budget = bind_budget(3600.0)
        with monkeypatch.context() as patch:
            _deadline_as_the_rerank_starts(
                patch,
                budget,
                request_budget.RERANK_RESERVE_SECONDS + request_budget.DELIVERY_RESERVE_SECONDS + 0.3,
            )
            busy = commands.op_find(vault, query=QUERY, rerank=True, limit=5, include_timings=True)
    finally:
        release.set()
        other.join(30)

    assert _paths(busy) == fused
    assert "rerank" in busy["degraded"]
    assert "reranker" not in busy.get("warming", {}).get("components", [])
    assert budget.skipped == [] and budget.truncated == []
    outcome = busy["timings"]["profile"]["rerank"]
    assert outcome["reason"] == "reranker_busy"
    assert outcome["slot_held_seconds"] > 0

    bind_budget(3600.0)
    assert _paths(commands.op_find(vault, query=QUERY, rerank=True, limit=5)) != fused


def test_a_failed_scorer_marks_a_default_answer_degraded(
    vault: Path, budget_free, reversing_reranker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scorer that raised returned the fused order with nothing said, so it read as a full ranking."""
    fused = _paths(commands.op_find(vault, query=QUERY, rerank=False, limit=5))

    def broken(_query: str, _passages: list[str]) -> list[float]:
        raise RuntimeError("scorer crashed")

    monkeypatch.setattr(embeddings, "rerank_pairs", broken)
    result = commands.op_find(vault, query=QUERY, rerank=True, limit=5)

    assert _paths(result) == fused
    assert "rerank" in result["degraded"]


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
