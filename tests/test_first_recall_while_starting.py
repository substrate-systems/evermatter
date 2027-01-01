"""The first recall and the first search after a start wait inside their own time, and then answer."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from evermatter import (
    context_catalogue,
    find,
    readiness,
    recall_summary,
    request_budget,
    working_set_runtime,
)
from evermatter.init import init_vault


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


@pytest.mark.parametrize(("site", "status", "timed", "waits"), [
    ("catalog_proof_incomplete", "warming", True, True),
    ("catalog_proof_incomplete", "warming", False, False),
    ("catalog_proof_incomplete", "temporarily_unavailable", True, False),
    ("semantic_unit_index", "warming", True, False),
])
def test_a_search_waits_only_for_a_warming_catalogue(
    monkeypatch: pytest.MonkeyPatch, site: str, status: str, timed: bool, waits: bool,
) -> None:
    waited: list[float] = []
    monkeypatch.setattr(readiness, "wait", lambda component, timeout=None: waited.append(timeout) or True)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=60) if timed else None)
    try:
        assert find._await_warm_catalogue(find.RetrievalIndexWarming(site=site, status=status)) is waits
    finally:
        request_budget.reset_current(token)

    assert bool(waited) is waits


def test_links_still_loading_are_said_and_are_no_incomplete_search() -> None:
    packet = {"task_context": {"state": "partial", "missing": [{"role": "task_context", "reason": "links_loading"}]}}

    fired, limits = recall_summary._limits(packet)

    assert fired == {"links_loading"}
    assert limits == ["Links between notes are still loading."]
