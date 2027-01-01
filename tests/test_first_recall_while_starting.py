"""The first recall and the first search after a start wait inside their own time, and then answer."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import initialize_vault_state_offline

from evermatter import (
    context_catalogue,
    epistemic_graph,
    find,
    freshness,
    lexstore,
    readiness,
    recall_summary,
    request_budget,
    working_set,
    working_set_runtime,
)
from evermatter.init import init_vault

#: What a waiting call may wait here, and how soon a call that must not wait for it has to be over. The gap between
#: them is what tells the two apart, so both are far above what a loaded machine needs for the work itself.
LONG_WAIT_SECONDS = 60
AT_ONCE_SECONDS = 30


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "vault"
    init_vault(root, vault_layout="nested")
    page = root / "Knowledge Base" / "Notes" / "Insights" / "kiln.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: insight\ntitle: Kiln shelf\n---\n\n# Kiln shelf\n\nThe shelf needs four posts.\n")
    working_set_runtime.reset_caches_for_tests()
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    yield root
    working_set_runtime.join_builds(root)


@pytest.fixture
def timed_request() -> Iterator[None]:
    token = request_budget.set_current(request_budget.RequestBudget(seconds=60))
    yield
    request_budget.reset_current(token)


def test_a_timed_recall_waits_for_the_first_index_build(vault: Path, timed_request: None) -> None:
    state, index, _stale = working_set_runtime.ensure_index(
        vault, warm_wait=working_set_runtime.first_turn_warm_wait_seconds,
    )

    assert state == working_set_runtime.READY
    assert index is not None and index.anchors()
    index.close()


def test_a_recall_without_a_time_budget_still_answers_warming_at_once(vault: Path) -> None:
    state, index, _stale = working_set_runtime.ensure_index(
        vault, warm_wait=working_set_runtime.first_turn_warm_wait_seconds,
    )

    assert (state, index) == (working_set_runtime.WARMING, None)


def test_a_timed_recall_waits_for_the_first_catalogue_build(vault: Path, timed_request: None) -> None:
    state, catalogue, _unlisted = context_catalogue.ensure_unlisted(
        vault, warm_wait=working_set_runtime.first_turn_warm_wait_seconds,
    )

    assert state == context_catalogue.READY
    assert catalogue is not None and catalogue.built()


@pytest.fixture
def starting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A managed process with a current catalogue, in a warm-up whose required part has not ended."""
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")
    monkeypatch.setenv("EVERMATTER_SYNC_WORKERS", "8")
    monkeypatch.setattr(working_set_runtime, "FIRST_TURN_WARM_WAIT_SECONDS", LONG_WAIT_SECONDS)
    root = tmp_path / "vault"
    page = root / "Knowledge Base" / "kiln.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Kiln shelf\n\nThe shelf needs four posts.\n", encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    initialize_vault_state_offline(root, source="first search fixture")
    for scope in freshness.SCOPES:
        freshness.seed(root, scope, [(str(page), freshness.stat_signature(page))])
    lexstore.ensure_fresh(root)
    readiness.reset()
    readiness.manage_runtime()
    readiness.begin_warm()
    yield root
    readiness.reset()
    freshness.clear()


def _search(root: Path) -> list[str]:
    return [Path(hit.path).name for hit in find.find(root, query="posts", mode="keyword", limit=5)]


def _timed_search(root: Path) -> list[str] | int | None:
    """What a search in a request with a time budget finds, or the milliseconds its refusal says it waited."""
    with request_budget.bound_to(LONG_WAIT_SECONDS * 10):
        try:
            return _search(root)
        except find.RetrievalIndexWarming as refused:
            return refused.waited_ms


def _refusals(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [line for line in (r.getMessage() for r in caplog.records) if line.startswith("retrieval refusal:")]


def test_a_search_answers_as_soon_as_the_required_warm_up_ends(
    starting: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """The warm-up can end without naming the catalogue ready. The search waited for that name alone, spent its
    whole wait and refused, although the catalogue could answer."""
    threading.Timer(0.3, readiness.finish_required_warm).start()
    started = time.monotonic()

    with caplog.at_level("INFO", logger="evermatter.find"):
        found = _timed_search(starting)

    assert found == ["kiln.md"]
    assert time.monotonic() - started < AT_ONCE_SECONDS
    assert _refusals(caplog) == []  # a search that answered leaves no refusal in the log


def test_a_search_waits_for_a_catalogue_that_its_repair_is_about_to_prove(
    starting: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    readiness.finish_required_warm()  # the optional models still load
    select, repaired = lexstore.catalog_selection_scope, threading.Event()

    @contextmanager
    def unservable_until_repaired(root, **kwargs):
        if not repaired.is_set():
            yield None
            return
        with select(root, **kwargs) as admitted:
            yield admitted

    def repair(root) -> None:
        def prove() -> None:
            repaired.set()
            readiness.mark_ready("retrieval_catalog")

        threading.Timer(0.3, prove).start()

    monkeypatch.setattr(lexstore, "catalog_selection_scope", unservable_until_repaired)
    monkeypatch.setattr(lexstore, "request_repair", repair)

    assert _timed_search(starting) == ["kiln.md"]


def test_a_search_that_waited_in_vain_refuses_once_and_says_how_long(
    starting: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(working_set_runtime, "FIRST_TURN_WARM_WAIT_SECONDS", 0.2)

    with caplog.at_level("INFO", logger="evermatter.find"):
        waited_ms = _timed_search(starting)

    assert isinstance(waited_ms, int) and waited_ms >= 200
    [line] = _refusals(caplog)
    assert "site=catalog_proof_incomplete status=warming" in line
    assert f"waited_ms={waited_ms} " in line


def test_a_search_without_a_time_budget_still_refuses_at_once(
    starting: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("INFO", logger="evermatter.find"), pytest.raises(find.RetrievalIndexWarming) as refused:
        _search(starting)

    assert refused.value.waited_ms is None
    assert len(_refusals(caplog)) == 1


def _until(condition) -> bool:
    deadline = time.monotonic() + AT_ONCE_SECONDS
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


def test_searches_that_wait_leave_workers_for_other_calls(starting: Path) -> None:
    """Every waiting search holds a request worker. Enough of them took all the workers, and a call that needs no
    warm-up waited behind them."""
    with ThreadPoolExecutor(max_workers=8) as workers:
        searches = [workers.submit(_timed_search, starting) for _ in range(8)]
        try:
            assert workers.submit(lambda: "read").result(timeout=AT_ONCE_SECONDS) == "read"
            assert _until(lambda: sum(search.done() for search in searches) == 6)
        finally:
            readiness.finish_required_warm()
        outcomes = [search.result(timeout=AT_ONCE_SECONDS) for search in searches]

    # A quarter of the workers may wait, and those answer. The others refuse at once, without a wait.
    assert sorted(map(str, outcomes)) == ["0"] * 6 + ["['kiln.md']"] * 2


def test_recalls_that_wait_for_a_build_leave_workers_for_other_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_SYNC_WORKERS", "8")
    landed, scheduled = threading.Event(), []
    monkeypatch.setitem(working_set_runtime._BUILDS, tmp_path.absolute(), threading.current_thread())

    def recall() -> bool:
        return working_set_runtime.build_and_wait(tmp_path, lambda: scheduled.append(1), landed.is_set, LONG_WAIT_SECONDS)

    with ThreadPoolExecutor(max_workers=8) as workers:
        recalls = [workers.submit(recall) for _ in range(8)]
        try:
            assert workers.submit(lambda: "read").result(timeout=AT_ONCE_SECONDS) == "read"
            assert _until(lambda: sum(recall.done() for recall in recalls) == 6)
        finally:
            landed.set()
        outcomes = [recall.result(timeout=AT_ONCE_SECONDS) for recall in recalls]

    assert sorted(outcomes) == [False] * 6 + [True] * 2
    assert len(scheduled) == 8  # a recall that may not wait asks for the build all the same


def test_a_small_worker_pool_keeps_its_one_spare_worker(
    starting: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Of two workers a save may hold one while it waits, so a search that waited too would hold the last."""
    monkeypatch.setenv("EVERMATTER_SYNC_WORKERS", "2")

    assert _timed_search(starting) == 0


@pytest.mark.parametrize(("gate_closed", "enabled", "raises", "reason"), [
    (True, True, False, "links_loading"),
    # Optional models still load in every case. They say nothing about the graph, so its fault stays a fault.
    (False, True, False, "lane_failed"),
    (False, True, True, "lane_failed"),
    (True, True, True, "lane_failed"),
    (True, False, False, "lane_failed"),
])
def test_only_the_start_up_gate_of_the_graph_makes_unread_links_loading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate_closed: bool, enabled: bool, raises: bool, reason: str,
) -> None:
    def no_links(*args, **kwargs):
        if raises:
            raise RuntimeError("graph unavailable")

    monkeypatch.setattr(working_set, "read_connections", no_links)
    monkeypatch.setattr(epistemic_graph, "graph_enabled", lambda: enabled)
    if gate_closed:
        epistemic_graph.require_startup_source_proof(tmp_path)
    readiness.reset()
    readiness.begin_warm()
    readiness.finish_required_warm()
    try:
        missing = working_set.attach_task_links(
            tmp_path, [{"source_ref": "lead.md"}], link_targets={"lead.md": object()},
            caller=SimpleNamespace(visible=None, purpose=None),
        )
    finally:
        readiness.reset()
        epistemic_graph._admit_startup_source(tmp_path)

    assert missing == [reason]


def test_links_still_loading_are_said_and_are_no_incomplete_search() -> None:
    packet = {"task_context": {"state": "partial", "missing": [{"role": "task_context", "reason": "links_loading"}]}}

    fired, limits = recall_summary._limits(packet)

    assert fired == {"links_loading"}
    assert limits == ["Links between notes are still loading."]
