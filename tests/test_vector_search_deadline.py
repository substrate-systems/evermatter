"""A search ends inside its statement vector lane at the request's deadline and answers by words.

Three steps of that lane ran whole however long they took: the load of the statement matrix, the wait
for another search's load, and the release decision for each parent page. Each test moves the deadline to
now at an event inside one of them, so no test waits for time to pass. Invented names only.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from test_governance_egress import _reset_caches, write_rule, write_scope
from test_semantic_unit_recall import _prepare_semantic_catalog, _vector, _write_page

from evermatter import (
    commands,
    embedding_index,
    embeddings,
    lexstore,
    readiness,
    request_budget,
    semantic_index,
)
from evermatter import find as find_module
from evermatter.governance import egress
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope

QUERY = "harbor gauges"
PAGES = 6
#: How long a held load waits for its release. A test releases it; only code that cannot stop waits this long.
HOLD_SECONDS = 5.0


@pytest.fixture
def cell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warm_managed_cell):
    """Builds a vault of statement pages and their vectors, one page withheld from an external caller."""

    def build(*, managed: bool) -> SimpleNamespace:
        monkeypatch.setenv("EVERMATTER_FIND_CACHE_SIZE", "0")
        monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")
        write_scope(tmp_path, paths="Notes/withheld.md", name="Restricted gauges")
        write_rule(tmp_path, ceiling=0)
        _reset_caches()
        paths = [
            _write_page(tmp_path, f"harbor-{n}", body=f"- [config] Harbor gauges follow tide {n}. ^tide")
            for n in range(PAGES)
        ]
        paths.append(_write_page(tmp_path, "withheld", body="- [config] Harbor gauges stay sealed. ^sealed"))
        index = embeddings.get_embedding_index(tmp_path)
        for path in paths:
            _store(index, tmp_path, path)
        if managed:
            warm_managed_cell(tmp_path)
        else:
            _prepare_semantic_catalog(tmp_path, paths)
        monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
        monkeypatch.setattr(readiness, "should_defer", lambda _component: False)
        monkeypatch.setattr(embeddings, "embed_texts", lambda _texts, *, is_query: np.stack([_vector(1.0)]))
        # Each search decides the pages itself, as it does while no published verdicts are current.
        monkeypatch.setattr(find_module.FreshnessSnapshot, "_published_admitted_paths", lambda *_a, **_k: None)
        return SimpleNamespace(vault=tmp_path, index=index)

    return build


def _store(index: embedding_index.EmbeddingIndex, vault: Path, path: Path) -> None:
    state = semantic_index.build_parent_index_state(vault, path)
    index.upsert_semantic_units(state, np.stack([_vector(1.0)] * len(state.occurrences)), 1.0)


@contextmanager
def _budget(seconds: float | None = 3600.0) -> Iterator[request_budget.RequestBudget | None]:
    budget = None if seconds is None else request_budget.RequestBudget(seconds=seconds)
    token = request_budget.set_current(budget)
    try:
        yield budget
    finally:
        request_budget.reset_current(token)


def _expire(budget: request_budget.RequestBudget | None) -> None:
    assert budget is not None
    budget.deadline = time.monotonic()


def _search(vault: Path, **options) -> dict:
    options = {"mode": "hybrid", "result_level": "unit", "scope": "kb-only", "graph": False, "limit": 3, **options}
    reply = commands.op_find(vault, query=QUERY, rerank=False, **options)
    return reply if isinstance(reply, dict) else {"hits": reply}


class _HeldLoad:
    """Holds each full load of the statement matrix, and ends the budget once a search waits for one."""

    def __init__(self, index, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started, self.release = threading.Event(), threading.Event()
        self.threads: list[threading.Thread] = []
        self.budget: request_budget.RequestBudget | None = None
        self.request = threading.current_thread()
        load, wait = index._load_unit_rows, getattr(embedding_index, "wait_for_futures", None)

        def held(*args):  # noqa: ANN002, ANN202
            self.threads.append(threading.current_thread())
            self.started.set()
            if threading.current_thread() is self.request:
                _expire(self.budget)  # the load runs on the request's own thread: nothing can end the wait
            else:
                self.release.wait(HOLD_SECONDS)
            return load(*args)

        def waiting(futures, timeout=None):  # noqa: ANN001, ANN202
            if self.budget is None or threading.current_thread() is not self.request:
                return wait(futures, timeout=timeout)
            assert self.started.wait(30)
            _expire(self.budget)
            return wait(futures, timeout=0)

        monkeypatch.setattr(index, "_load_unit_rows", held)
        monkeypatch.setattr(embedding_index, "wait_for_futures", waiting, raising=False)

    def finish(self) -> None:
        self.release.set()
        for thread in self.threads:
            if thread is not self.request:
                thread.join(30)
                assert not thread.is_alive()


def _expire_at_the_first_decision(monkeypatch: pytest.MonkeyPatch, budget: list) -> list[str]:
    """End the budget during the lane's first release decision; the pages that the lane decided."""
    decide, mask = egress._decide_path, embedding_index._unit_mask
    decided: list[str] = []
    lane: list[bool] = []

    def masked(*args):  # noqa: ANN002, ANN202
        lane.append(True)
        try:
            return mask(*args)
        finally:
            lane.clear()

    def slow(root, path, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        if lane:
            decided.append(path)
            _expire(budget[0])
        return decide(root, path, *args, **kwargs)

    monkeypatch.setattr(embedding_index, "_unit_mask", masked)
    monkeypatch.setattr(egress, "_decide_path", slow)
    return decided


@pytest.mark.parametrize("managed", [True, False], ids=["managed", "unmanaged"])
@pytest.mark.parametrize("mode", ["hybrid", "vector"])
@pytest.mark.parametrize("step", ["load", "wait", "decision"])
def test_a_slow_step_of_the_lane_ends_at_the_deadline(
    cell, monkeypatch: pytest.MonkeyPatch, step: str, mode: str, managed: bool
) -> None:
    """Tasks 4.1 and 4.2. Before, each step ran to its end, the budget named nothing, and the caller waited."""
    made = cell(managed=managed)
    bound: list = []
    decided: list[str] = []
    other = None
    if step == "decision":
        decided = _expire_at_the_first_decision(monkeypatch, bound)
    else:
        made.index.unload_cache()
        held = _HeldLoad(made.index, monkeypatch)
        if step == "wait":
            other = threading.Thread(
                target=made.index.search_semantic_units, args=(_vector(1.0), 1), kwargs={"validate": False}
            )
            other.start()
            assert held.started.wait(30)
    reply = refusal = None
    try:
        with request_scope(RequestPrincipal(audience_id="external", surface="mcp")), _budget() as budget:
            bound.append(budget)
            if step != "decision":
                held.budget = budget
            try:
                reply = _search(made.vault, mode=mode, limit=20)  # room for the withheld page
            except find_module.SearchDeadlineReached as error:
                refusal = error
            if step != "decision":
                assert len(held.threads) == 1, "one load serves every search that wants the matrix"
    finally:
        if step != "decision":
            held.finish()
        if other is not None:
            other.join(30)

    assert "vector" in budget.truncated
    if managed and mode == "vector":
        assert refusal is not None and refusal.code == "SEARCH_DEADLINE_REACHED"
        return
    assert refusal is None and reply is not None
    assert len(reply["hits"]) == PAGES and "vector" not in (reply.get("degraded") or [])
    assert "sealed" not in json.dumps(reply, default=str)
    if step == "decision":
        assert len(decided) == 1, "the lane decided no page after the deadline"
    with request_scope(owner_principal()):  # the control: a caller who may see that page finds it
        assert "sealed" in json.dumps(_search(made.vault, mode=mode, limit=20), default=str)


@pytest.mark.parametrize("managed", [True, False], ids=["managed", "unmanaged"])
def test_a_mixed_search_whose_lane_was_cut_refuses_for_its_page_half(
    cell, monkeypatch: pytest.MonkeyPatch, managed: bool
) -> None:
    """The page half still needs a needed read, so the call says that time ran out and gives no part of an answer."""
    made = cell(managed=managed)
    made.index.unload_cache()
    held = _HeldLoad(made.index, monkeypatch)
    try:
        with request_scope(RequestPrincipal(audience_id="external", surface="mcp")), _budget() as budget:
            held.budget = budget
            with pytest.raises(find_module.SearchDeadlineReached) as refused:
                _search(made.vault, result_level="mixed")
    finally:
        held.finish()

    assert refused.value.code == "SEARCH_DEADLINE_REACHED" and "vector" in budget.truncated


@pytest.mark.parametrize("started", [True, False], ids=["cut", "skipped"])
def test_a_category_search_reports_the_deadline_and_no_failure(
    cell, monkeypatch: pytest.MonkeyPatch, started: bool
) -> None:
    """Task 4.3. The exact-candidate check took the lane's missing hits for a failure of the lane."""
    made = cell(managed=True)
    made.index.unload_cache()
    held = _HeldLoad(made.index, monkeypatch)
    lane = find_module._vector_unit_candidates

    def late(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        if not started:
            _expire(held.budget)
        return lane(*args, **kwargs)

    monkeypatch.setattr(find_module, "_vector_unit_candidates", late)
    try:
        with request_scope(owner_principal()), _budget() as budget:
            held.budget = budget
            reply = commands.op_ask_memory(
                made.vault, query=QUERY, mode="hybrid", result_level="unit", scope="kb-only", graph=False,
                rerank=False, categories=["config"], explain=True, limit=3,
            )
    finally:
        held.finish()

    profile = reply["retrieval_profile"]["lanes"]["vector"]
    assert (profile["status"], profile["reason"]) == ("unavailable", "request_budget")
    assert "vector" in (budget.truncated if started else budget.skipped)
    assert reply["hits"] and "vector" not in (reply.get("degraded") or [])


@pytest.mark.parametrize("mode", ["hybrid", "vector"])
@pytest.mark.parametrize("options", [{}, {"categories": ["config"]}, {"result_level": "mixed"}])
def test_a_search_with_time_left_answers_as_one_without_a_budget(
    cell, monkeypatch: pytest.MonkeyPatch, options: dict, mode: str
) -> None:
    """Task 4.4. The load moved off the request's thread; what the search answers did not change."""
    made = cell(managed=False)
    load, threads = made.index._load_unit_rows, []

    def counted(*args):  # noqa: ANN002, ANN202
        threads.append(threading.current_thread().name)
        return load(*args)

    monkeypatch.setattr(made.index, "_load_unit_rows", counted)
    replies = []
    for seconds in (None, 3600.0):
        made.index.unload_cache()
        find_module.clear_cache()
        with request_scope(owner_principal()), _budget(seconds):
            replies.append(json.dumps(_search(made.vault, mode=mode, **options), default=str))

    assert replies[0] == replies[1] and '"budget"' not in replies[0]
    assert threads == ["exomem-unit-matrix-load"] * 2


@pytest.mark.parametrize("saves", [1, embedding_index.CATCHUP_MAX_GENERATIONS + 1])
def test_a_load_ends_by_itself_with_the_saves_made_meanwhile(
    cell, monkeypatch: pytest.MonkeyPatch, saves: int
) -> None:
    """Task 4.5. The load belonged to the request that began it, so no search could leave it behind.
    Saves past the bounds of a catch-up must not cost a second full read, which the next ones would outrun too."""
    made = cell(managed=False)
    made.index.unload_cache()
    held = _HeldLoad(made.index, monkeypatch)
    try:
        with _budget() as budget, pytest.raises(request_budget.ReadBudgetExhausted):
            held.budget = budget
            made.index.search_semantic_units(_vector(1.0), 20, validate=False)
        for n in range(saves):
            saved = _write_page(made.vault, f"meanwhile-{n}", body="- [config] Harbor gauges moved. ^moved")
            _store(made.index, made.vault, saved)
    finally:
        held.finish()

    # The load ended current, so this search starts none: another full load would be counted.
    with request_scope(owner_principal()):
        hits = made.index.search_semantic_units(_vector(1.0), 200, validate=False)
    assert f"Knowledge Base/Notes/meanwhile-{saves - 1}.md" in {hit.parent_path for hit in hits}
    assert len(hits) == PAGES + 1 + saves and len(held.threads) == 1
    assert made.index._unit_load.done()


def test_a_load_that_fails_after_its_search_left_is_logged(
    cell, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Only the waiting search heard of the failure, so after a cut nobody did, and every reply blamed the time."""
    made = cell(managed=False)
    made.index.unload_cache()

    def fails(*_args):  # noqa: ANN002, ANN202
        raise ValueError("the harbor matrix is damaged")

    monkeypatch.setattr(made.index, "_load_unit_rows", fails)
    held = _HeldLoad(made.index, monkeypatch)
    try:
        with _budget() as budget, pytest.raises(request_budget.ReadBudgetExhausted):
            held.budget = budget
            made.index.search_semantic_units(_vector(1.0), 20, validate=False)
    finally:
        held.finish()

    failed = [record for record in caplog.records if "semantic-unit matrix load failed" in record.message]
    assert len(failed) == 1 and "damaged" in str(failed[0].exc_info[1])
    error = made.index._unit_load.exception()
    assert isinstance(error, ValueError) and error.__traceback__ is None, "its frames can hold the matrix"


def test_a_search_loads_on_its_own_thread_while_the_service_stops(cell, monkeypatch: pytest.MonkeyPatch) -> None:
    """A managed stop admits no new background work, and a search that it lets finish still answers."""
    from evermatter import managed_stop

    made = cell(managed=False)
    with request_scope(owner_principal()):
        before = made.index.search_semantic_units(_vector(1.0), 20, validate=False)
        made.index.unload_cache()
        monkeypatch.setattr(managed_stop, "start_work_thread", lambda *_a, **_k: None)
        with _budget():
            assert made.index.search_semantic_units(_vector(1.0), 20, validate=False) == before


@pytest.mark.parametrize("result_level", ["unit", "mixed"])
def test_a_cut_metadata_read_falls_back_to_no_more_pages_than_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result_level: str
) -> None:
    """Task 4.6. The page fallback read every page that holds a selected statement, newest first."""
    monkeypatch.setenv("EVERMATTER_FIND_CACHE_SIZE", "0")
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")
    paths = [
        _write_page(
            tmp_path, f"note-{n}", updated=f"2026-07-{10 + n}",
            # The best word matches are the two oldest pages, and the category selects them all.
            body=f"- [config] {'Harbor gauges' if n < 2 else 'Distant harbor currents over a long river'} {n}. ^one",
        )
        for n in range(8)
    ]
    _prepare_semantic_catalog(tmp_path, paths)
    metadata, read_parent = lexstore.eligibility_metadata_result, find_module._read_unit_parent
    pages: list[str] = []

    def late(vault_root, wanted, **kwargs):  # noqa: ANN001, ANN003, ANN202
        if kwargs.get("include_occurrences") and budget.remaining():
            _expire(budget)
        return metadata(vault_root, wanted, **kwargs)

    def counted(vault_root, path):  # noqa: ANN001, ANN202
        pages.append(Path(path).stem)
        return read_parent(vault_root, path)

    monkeypatch.setattr(lexstore, "eligibility_metadata_result", late)
    monkeypatch.setattr(find_module, "_read_unit_parent", counted)
    reply = None
    with request_scope(owner_principal()), _budget() as budget:
        try:
            reply = _search(tmp_path, result_level=result_level, categories=["config"], limit=2)
        except find_module.SearchDeadlineReached:
            # The page half of a mixed search has needed reads of its own, which end the call as before.
            assert result_level == "mixed"

    assert sorted(set(pages)) == ["note-0", "note-1"]
    assert "semantic_units" in budget.truncated
    if result_level == "unit":
        assert reply is not None and len(reply["hits"]) == 2


def test_a_cut_lane_starts_no_wider_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warm_managed_cell
) -> None:
    """Task 1.4. A dimension search that fell short of its limit read both lanes again, twice as deep, though
    its time was up: that second read ended the call, so the word matches at hand answered nothing."""
    from test_epistemic_dimensions import FORECAST, MEASURED, PAGE, _outlook_vault, _write

    from evermatter import semantic_language_registry as language_registry

    monkeypatch.setenv("EVERMATTER_FIND_CACHE_SIZE", "0")
    vault = _outlook_vault(tmp_path)
    language_registry.registry_path(vault).write_text(MEASURED, encoding="utf-8")
    body = "\n".join(
        f"## Local estimate\n- id: member-{n}\n- credence: likely\n- credence_holder: Survey team\n\n"
        f"The harbor gauges give estimate {n}.\n"
        for n in range(24)
    )
    _write(vault, FORECAST, PAGE.format(title="Forecast", body=body))
    index = embeddings.get_embedding_index(vault)
    _store(index, vault, vault / FORECAST)
    warm_managed_cell(vault)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "embed_texts", lambda _texts, *, is_query: np.stack([_vector(1.0)]))
    select, lane = find_module._select_indexed_unit_records, find_module._vector_unit_candidates
    score, lanes = embedding_index._unit_top, []

    def one_current(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        # The other rows changed since the word ranking, so the reply falls short of its limit.
        return dict(list(select(*args, **kwargs).items())[:1])

    def counted(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        lanes.append(True)
        return lane(*args, **kwargs)

    def late(*args):  # noqa: ANN002, ANN202
        _expire(budget)
        return score(*args)

    monkeypatch.setattr(find_module, "_select_indexed_unit_records", one_current)
    monkeypatch.setattr(find_module, "_vector_unit_candidates", counted)
    monkeypatch.setattr(embedding_index, "_unit_top", late)
    with request_scope(owner_principal()), _budget() as budget:
        reply = _search(vault, filters={"unit.dimension": {"$eq": "measured"}}, limit=2)

    assert len(lanes) == 1 and len(reply["hits"]) == 1
    assert "vector" in budget.truncated


def test_a_cell_without_a_matrix_stops_between_the_blocks_of_its_scan(
    cell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Task 1.2. A cell that keeps no matrix scanned every block, whatever the time."""
    made = cell(managed=False)
    monkeypatch.setattr(embedding_index.cloud_cell, "resource_policy", lambda: "service-v1")
    monkeypatch.setattr(made.index, "DISK_BLOCK_ROWS", 1)
    read, blocks = embedding_index._unit_block, []

    def counted(*args):  # noqa: ANN002, ANN202
        blocks.append(True)
        _expire(budget)
        return read(*args)

    monkeypatch.setattr(embedding_index, "_unit_block", counted)
    # Admits every page, so only the scan itself can stop between two blocks.
    with _budget() as budget, pytest.raises(request_budget.ReadBudgetExhausted):
        with made.index._unit_blocks(lambda _path: True) as (scan, *_rest):
            for _block in scan():
                pass

    assert len(blocks) == 1 and budget.truncated == ["vector"]


def test_the_time_notice_comes_before_warming_and_after_missing_pages() -> None:
    """Task 3.1. A cut search on a starting service said only that search was still starting up."""
    cut = {"budget": {"truncated": ["vector"]}}

    def notice(component: str) -> str | None:
        return commands._search_notice({"warming": {"components": [component]}, **cut})

    assert notice("embeddings") == commands._SEARCH_NOTICE_BUDGET
    assert notice(find_module._STORE_UNAVAILABLE_COMPONENT) == commands._SEARCH_NOTICE_UNREADABLE
    assert notice(find_module._PENDING_VISIBILITY_COMPONENT) == commands._SEARCH_NOTICE_RECENT
