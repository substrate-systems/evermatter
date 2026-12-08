"""The working-set map stops at the request's deadline instead of building past it.

Two readers feed the map. The admission of every catalogue entry runs on the request thread, and so does the
discovery of Records and Planning manifests when no index pass has published them yet.
"""

from __future__ import annotations

import time
from datetime import date
from pathlib import Path

import pytest
from test_activate_context_maps import _activate, _topic_titles
from test_context_catalogue import _built, _seed, _write
from test_context_views import _world
from test_working_set_index import _seed_planning, _seed_structure

from evermatter import context_views, freshness, request_budget, working_set_index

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
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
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
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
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


def _depot_stock_item(packet: dict) -> dict:
    return next(item for item in packet["map"]["items"] if item["kind"] == "collection")


def test_a_state_read_the_deadline_cut_is_not_cached_as_no_state(vault: Path, monkeypatch) -> None:
    """A manifest read the budget cut reports unknown, not "no state": the owner map must not keep a
    `state: None` it never proved, or the next unbudgeted activation serves the false answer."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _world(vault, with_w=True)
    _seed_structure(vault)
    _write(
        vault,
        "Knowledge Base/Records/Depot Stock/Items/observation.md",
        "---\n"
        "type: record\n"
        "collection_id: 6f0f2b4c-1d3f-4a71-9c3d-2f9b5d2a7c11\n"
        "record_id: 2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e\n"
        "schema_version: 1\n"
        f"observed_on: {date.today().isoformat()}\n"
        "asset: Cargo Sled\n"
        "state: serviced\n"
        "---\n\nA stock observation.\n",
    )
    _built(vault).close()
    working_set_index.reset_collection_manifests_for_tests()
    budget = request_budget.RequestBudget(seconds=50)
    armed = []
    anchor_states = context_views._anchor_states

    def spend_at_the_state_read(*args, **kwargs):
        # The map's state stage starts with under a stage reserve left, as a loaded host reaches it, and
        # no index pass has published this generation's manifests: the read must pay its own discovery.
        if not armed:
            armed.append(True)
            working_set_index.reset_collection_manifests_for_tests()
            budget.deadline = time.monotonic()
        return anchor_states(*args, **kwargs)

    monkeypatch.setattr(context_views, "_anchor_states", spend_at_the_state_read)
    token = request_budget.set_current(budget)
    try:
        cut = _activate(vault, turn="", max_chars=8000)
    finally:
        request_budget.reset_current(token)

    assert "working_set.collection_manifests" in budget.truncated
    assert _depot_stock_item(cut).get("state") is None
    assert cut["map"].get("state_available") is False, "the map claimed states it only failed to read"

    after = _activate(vault, turn="", max_chars=8000)
    assert "serviced" in _depot_stock_item(after)["state"]["statement"], (
        "the cut read was cached as 'no state': the unbudgeted activation served it again"
    )


def test_a_manifest_read_the_deadline_cut_abstains_the_compile_for_the_budget(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The same cut inside the packet compile is this request's clock, not a compile fault: the packet
    abstains carrying the `request_budget` block, and nothing logs a WARNING traceback for it."""
    import inspect
    import logging

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")
    _world(vault, with_w=True)
    _seed_structure(vault)
    _built(vault).close()
    working_set_index.reset_collection_manifests_for_tests()
    budget = request_budget.RequestBudget(seconds=50)
    records_manifests = working_set_index.records_manifests

    def expires_at_the_compile_routing_read(*args, **kwargs):
        # The compile reaches the manifests through `working_set._routing_targets` alone; expiring the
        # deadline there lets `collection_manifests` raise the real cut, as the store read pays it.
        # The read runs under whichever budget is bound — a `leaving`/`capped` child's nearer
        # deadline, not necessarily this test's own — so the in-flight one is the clock to cut.
        caller = inspect.currentframe().f_back
        routed_by = caller.f_back if caller is not None else None
        if (
            caller is not None and caller.f_code.co_name == "_routing_targets_or_none"
            and routed_by is not None and routed_by.f_code.co_name == "_routing_targets"
        ):
            working_set_index.reset_collection_manifests_for_tests()
            in_flight = request_budget.current() or budget
            in_flight.deadline = time.monotonic()
        return records_manifests(*args, **kwargs)

    monkeypatch.setattr(working_set_index, "records_manifests", expires_at_the_compile_routing_read)
    token = request_budget.set_current(budget)
    try:
        packet = _activate(vault, turn="Where can I query depot stock observations?", max_chars=8000)
    finally:
        request_budget.reset_current(token)

    assert packet.get("abstained") is True
    assert "working_set.collection_manifests" in budget.truncated
    assert packet["request_budget"]["truncated"] == ["working_set.collection_manifests"]
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]

