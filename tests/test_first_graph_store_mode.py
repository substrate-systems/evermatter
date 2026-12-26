"""In store mode a vault without a graph file owes no first build: the store holds the graph rows."""

from pathlib import Path

import pytest
import test_vault_store_read_write as read_write  # noqa: F401 - registers the store fixtures' helpers
from test_activate_context_maps import _activate
from test_context_catalogue import _page
from test_managed_collections_migration import (
    coordinator_url as coordinator_url,  # noqa: F401 - the fixture, by name
)
from test_vault_store_migration import build_indexes, migrate_apply
from test_vault_store_migration import vault as vault  # noqa: F401 - the fixture, by name
from test_vault_store_served import store_thread, worker_writes

from evermatter import epistemic_graph, find, graph_drain, graph_sync, server_runtime
from evermatter.vault_store import mode

pytestmark = pytest.mark.timeout(300)  # the migration builds and verifies the whole store

POSITION = "I prefer a slow cool below 600 degrees for the kiln glaze firing"


def test_a_migrated_vault_without_a_graph_file_serves_positions_and_starts_no_drain(
    vault: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 - the fixture
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _page(vault, "glaze-firing-schedule", body=f"Glaze firing schedule for the kiln.\n\n- [preference] {POSITION} ^cool\n")
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    for leftover in epistemic_graph.sidecar_path(vault).parent.glob(".graph*"):
        leftover.unlink()
    find.clear_cache()
    worker_writes(monkeypatch)

    assert mode.store_mode_active(vault) is True
    assert graph_drain.debt_pending(vault) is False
    assert server_runtime._start_graph_drain(vault) is None
    # A whole build is refused here, so a store-mode server never counts as one whose saves must build the graph.
    graph_sync.rebuild_coordinator(vault)
    assert graph_sync.bound_to_a_service(vault) is True
    with monkeypatch.context() as patch:
        patch.setenv("EVERMATTER_DISABLE_GRAPH_DRAIN", "1")
        assert graph_drain.server_without_a_drain(vault) is False
    with store_thread(vault):
        packet = _activate(vault, turn="Which glaze firing schedule suits the kiln this week?", max_chars=8000)

    assert packet["positions"]["state"] == "ready"
    assert [item["text"] for item in packet["positions"]["items"]] == [POSITION]
    assert not epistemic_graph.sidecar_path(vault).exists()
    assert graph_sync.rebuild_in_flight(vault) is False
