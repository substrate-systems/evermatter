"""The working-set map stops at the request's deadline instead of building past it.

Two readers feed the map. The admission of every catalogue entry runs on the request thread, and so does the
discovery of Records and Planning manifests when no index pass has published them yet.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from test_activate_context_maps import _activate, _topic_titles
from test_context_catalogue import _built, _seed
from test_context_views import _world
from test_working_set_index import _seed_planning

from exomem import context_views, freshness, request_budget, working_set_index

PLANNING_PATH = "Knowledge Base/Planning/Corridor/_collection.md"


def _run_out_of_time_in_admission(monkeypatch: pytest.MonkeyPatch, budget: request_budget.RequestBudget) -> None:
    """Spend the budget as the map starts deciding which entries the caller sees."""
    admits = context_views._admits  # noqa: SLF001 - the one place the map decides each entry
    monkeypatch.setattr(request_budget, "CHECKPOINT_EVERY", 1)

    def admit(*args, **kwargs):
        budget.deadline = time.monotonic()
        return admits(*args, **kwargs)

    monkeypatch.setattr(context_views, "_admits", admit)


def _warm_owner_map(vault: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setenv("EXOMEM_ACTIVATION_PACKET", "maps")
    _world(vault, with_w=True)
    _built(vault).close()
    warm = _activate(vault, max_chars=8000)
    assert warm["map"]["stale"] is False
    assert "Harbour" in _topic_titles(warm)
    return warm


def _rename_a_topic(vault: Path) -> None:
    taxonomy = vault / "Knowledge Base/_Schema/source-taxonomy.yaml"
    taxonomy.write_text(taxonomy.read_text(encoding="utf-8").replace("label: Harbour,", "label: Quayside,"), encoding="utf-8")
    freshness.on_files_changed(vault, [taxonomy])


def test_a_map_the_budget_cannot_rebuild_is_served_from_the_earlier_build(vault: Path, monkeypatch) -> None:
    warm = _warm_owner_map(vault, monkeypatch)
    _rename_a_topic(vault)
    budget = request_budget.RequestBudget(seconds=50)
    _run_out_of_time_in_admission(monkeypatch, budget)

    token = request_budget.set_current(budget)
    try:
        served = _activate(vault, max_chars=8000)
    finally:
        request_budget.reset_current(token)

    assert _topic_titles(served) == _topic_titles(warm), "a half-admitted map was served"
    assert served["map"]["stale"] is True
    assert "working_set.map_entries" in budget.truncated


def test_a_first_map_the_budget_cannot_build_is_withheld_whole(vault: Path, monkeypatch) -> None:
    monkeypatch.setenv("EXOMEM_ACTIVATION_PACKET", "maps")
    _world(vault, with_w=True)
    _built(vault).close()
    budget = request_budget.RequestBudget(seconds=50)
    _run_out_of_time_in_admission(monkeypatch, budget)

    token = request_budget.set_current(budget)
    try:
        packet = _activate(vault, max_chars=8000)
    finally:
        request_budget.reset_current(token)

    assert packet.get("abstained") is True
    assert "map" not in packet, "a map that lacks entries was served as the whole map"
    assert "working_set.map_entries" in budget.truncated


def test_a_catalogue_fold_that_loses_its_manifests_to_the_deadline_keeps_the_stored_collections(vault: Path) -> None:
    _seed(vault)
    _seed_planning(vault)
    catalogue = _built(vault)
    assert PLANNING_PATH in {entry.path for entry in catalogue.entries()}
    working_set_index.reset_collection_manifests_for_tests()
    budget = request_budget.RequestBudget(seconds=50)
    budget.deadline = time.monotonic()

    token = request_budget.set_current(budget)
    try:
        folded = catalogue.update([])
    finally:
        request_budget.reset_current(token)

    assert folded.get("unavailable") is True, "a fold the budget cut off must answer as unavailable, not raise to a view read"
    assert PLANNING_PATH in {entry.path for entry in catalogue.entries()}, "the fold dropped a collection it never read"
    assert "working_set.collection_manifests" in budget.truncated


def test_manifests_that_the_deadline_cut_off_are_not_published_as_the_vaults_set(vault: Path) -> None:
    _seed_planning(vault)
    working_set_index.reset_collection_manifests_for_tests()
    budget = request_budget.RequestBudget(seconds=50)
    budget.deadline = time.monotonic()

    token = request_budget.set_current(budget)
    try:
        with pytest.raises(working_set_index.ManifestReadBudgetExhausted):
            working_set_index.collection_manifests(vault, 1)
    finally:
        request_budget.reset_current(token)

    assert working_set_index.published_collection_manifests(vault, 1) is None

