"""The working-set map stops at the request's deadline instead of building past it.

Two readers feed the map. The admission of every catalogue entry runs on the request thread, and so does the
discovery of Records and Planning manifests when no index pass has published them yet.
"""

from __future__ import annotations

import time
from datetime import date
from types import SimpleNamespace
from pathlib import Path

import pytest
from test_activate_context_maps import _activate, _topic_titles
from test_context_catalogue import _built, _seed, _write
from test_context_views import _world
from test_working_set_index import _seed_planning, _seed_structure

from evermatter import context_views, freshness, request_budget, working_set, working_set_index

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



def test_the_manifest_cut_exception_names_the_stage_in_the_budget_log(vault: Path) -> None:
    """`working_set_runtime` logs the exception object: a bare one rendered an empty stage name."""
    _seed_planning(vault)
    working_set_index.reset_collection_manifests_for_tests()
    budget = request_budget.RequestBudget(seconds=50)
    budget.deadline = time.monotonic()

    token = request_budget.set_current(budget)
    try:
        with pytest.raises(working_set_index.ManifestReadBudgetExhausted) as cut:
            working_set_index.collection_manifests(vault, 1)
    finally:
        request_budget.reset_current(token)

    assert str(cut.value) == "working_set.collection_manifests"


def test_a_manifest_cut_inside_named_beside_keeps_the_resolved_material(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The optional beside-carry answers empty for this request, as a `BudgetExhausted` already does,
    instead of propagating into the whole packet's abstention."""
    monkeypatch.setattr(
        working_set,
        "_carry_groups_by_retrieval",
        lambda *args, **kwargs: ((("Knowledge Base/Notes/course.md", 2.0),),),
    )

    def cut(*args, **kwargs):
        raise working_set_index.ManifestReadBudgetExhausted("working_set.collection_manifests")

    monkeypatch.setattr(working_set, "_carried_material", cut)

    result = working_set._named_beside(
        vault,
        turn="the course schedule",
        resolved=(),
        analysis=SimpleNamespace(tokens=(), run_breaks=()),
        registry=SimpleNamespace(),
        selected_roles=(),
        purpose=None,
        timings=None,
        index=None,
        index_token=(0, 1, 0),
        freshness_snapshot=None,
        lexical_seconds=0.0,
    )

    assert result == ((), (), (), ())


def test_a_slice_state_read_the_budget_cut_is_marked_unread(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cut read is unknown, not a proved absence of state: the row carries the existing
    unavailable/budget marker rather than being served with no state."""
    row = context_views.Row(
        entry_id="depot-stock",
        kind=context_views.KIND_COLLECTION,
        anchor_kind="collection",
        title="Depot stock",
        description="",
        description_origin="",
        ref="exomem://collection/depot-stock",
        path="Knowledge Base/Records/Depot Stock/_collection.md",
        topics=(),
        lifecycle_class="live",
        activity="",
        collection_profile="records",
    )
    anchor = SimpleNamespace(anchor_id=row.entry_id)

    class Index:
        def __init__(self, _root):
            pass

        def anchors(self):
            return (anchor,)

        def token(self):
            return (0, 1, 0)

        def close(self):
            pass

    def cut(*args, **kwargs):
        raise working_set_index.ManifestReadBudgetExhausted("working_set.collection_manifests")

    monkeypatch.setattr(context_views.working_set_index, "WorkingSetIndex", Index)
    monkeypatch.setattr(context_views, "_anchor_states", cut)
    prepared = SimpleNamespace(root=vault, caller=SimpleNamespace(purpose=None, visible=None))
    states = {}

    chosen, overflow = context_views._slice_within(
        prepared, (row,), {row.entry_id: {"match": "resolved", "evidence": []}}, states, 4000
    )

    assert chosen == [row] and overflow == 0
    assert states[row.entry_id] == {"state": "unavailable", "reason": "budget"}


def test_a_busy_governance_store_is_labelled_as_busy_not_as_deadline_work(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read still refuses as unknown and retryable work, but its budget label says which lock kept it out."""
    from evermatter.governance import store as governance_store

    _seed_planning(vault)
    working_set_index.reset_collection_manifests_for_tests()
    monkeypatch.setattr(working_set_index, "published_collection_manifests", lambda *args, **kwargs: None)
    monkeypatch.setattr(working_set_index, "bound_writer", lambda _root: None)

    def busy(_root, work):
        raise governance_store.GovernanceStoreBusy()

    # `store_runtime` is imported inside the function, so patch its module.
    from evermatter.collection_store import runtime as store_runtime

    monkeypatch.setattr(store_runtime, "read_served", busy)
    budget = request_budget.RequestBudget(seconds=50)
    token = request_budget.set_current(budget)
    try:
        with pytest.raises(working_set_index.ManifestReadBudgetExhausted):
            working_set_index.collection_manifests(vault, 1)
    finally:
        request_budget.reset_current(token)

    assert "working_set.collection_manifests.governance_store_busy" in budget.truncated
    assert "working_set.collection_manifests" not in budget.truncated


def test_collection_manifest_discovery_binds_the_request_checkpoint_for_a_bound_writer(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store-mode direct discovery can still sweep file manifests; it must not walk past the request clock."""
    from evermatter import structured_collections

    monkeypatch.setattr(working_set_index, "bound_writer", lambda _root: object())
    seen = []

    def discover(_root):
        seen.append(request_budget.current_checkpoint())
        return ()

    monkeypatch.setattr(structured_collections, "discover_collections", discover)
    budget = request_budget.RequestBudget(seconds=50)
    token = request_budget.set_current(budget)
    try:
        assert working_set_index.collection_manifests(vault, 1) == ()
    finally:
        request_budget.reset_current(token)

    assert seen and seen[0] is not None
