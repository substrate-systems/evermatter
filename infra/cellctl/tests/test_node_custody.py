"""make-cloud-cells-operator-resistant task 1.7: a cell's custody observation says whether its node
swaps or dumps core, from evidence the node role converged and never from a default. Each test names
the false statement it would otherwise let through."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import asyncpg
import pytest
import yaml

from cellctl import db, reconcile
from cellctl.reconcile import ClusterConfig
from cellctl.state import (
    NODE_CORE_ABSENT,
    NODE_CORE_CONTROLLED,
    NODE_CORE_LABEL,
    NODE_CUSTODY_UNKNOWN,
    NODE_SWAP_ACTIVE,
    NODE_SWAP_INACTIVE,
    NODE_SWAP_LABEL,
    NodeCustody,
)
from cellctl.storage.fake_hetzner import FakeHetznerVolumeProvider
from cellctl.storage_config import StorageConfig

from .test_k8s_client import CELL_ID, NAMESPACE, _client, _Core, _ready_cell_pod
from .test_local_storage import _bound
from .test_reconcile import FakeClusterGateway, _secrets_config, _seed_cell

UNKNOWN = NodeCustody()


def _node(name: str, labels: dict) -> NS:
    return NS(metadata=NS(name=name, labels=labels), spec=NS(taints=[], unschedulable=False),
              status=NS(conditions=[NS(type="Ready", status="True")]))


@pytest.mark.parametrize(("labels", "expected"), [
    ({NODE_SWAP_LABEL: NODE_SWAP_INACTIVE, NODE_CORE_LABEL: NODE_CORE_CONTROLLED},
     NodeCustody(NODE_SWAP_INACTIVE, NODE_CORE_CONTROLLED)),
    ({NODE_SWAP_LABEL: NODE_SWAP_ACTIVE, NODE_CORE_LABEL: NODE_CORE_ABSENT},
     NodeCustody(NODE_SWAP_ACTIVE, NODE_CORE_ABSENT)),
    # A node whose role never ran, or whose check it could not read, carries no label.
    ({}, UNKNOWN),
    # Only the values the role writes count; any other value must not read as a safe node.
    ({NODE_SWAP_LABEL: "true", NODE_CORE_LABEL: "yes"}, UNKNOWN),
], ids=["converged-safe", "swap-and-core-unsafe", "never-converged", "unrecognised-values"])
def test_a_cell_reports_the_swap_and_core_state_its_node_was_converged_to(labels, expected) -> None:
    client = _client(hold_started_at=None, jobs={}, pods=[_ready_cell_pod()])
    client._core = _Core([_ready_cell_pod()], nodes=[_node("node-1", labels)])

    assert client.observe(CELL_ID, NAMESPACE).pod_node_custody == expected


@pytest.mark.parametrize("scheduled_on", [None, "node-9"], ids=["unscheduled", "node-gone"])
def test_a_cell_without_a_live_node_reports_unknown_not_another_nodes_state(scheduled_on) -> None:
    # Defect: reading a default or a neighbour's labels would claim a control for a cell whose
    # pod has no node, or whose node left the API.
    safe = {NODE_SWAP_LABEL: NODE_SWAP_INACTIVE, NODE_CORE_LABEL: NODE_CORE_CONTROLLED}
    pod = _ready_cell_pod()
    pod.spec.node_name = scheduled_on
    client = _client(hold_started_at=None, jobs={}, pods=[pod])
    client._core = _Core([pod], nodes=[_node("node-1", safe)])

    assert client.observe(CELL_ID, NAMESPACE).pod_node_custody == UNKNOWN


def test_every_cell_is_attributed_from_one_node_read_per_pass() -> None:
    # Defect: a node read per cell would cost the API server a request per cell on every pass (D4 budget).
    other_id = "bbbbbbbbbbbbbbbb"
    other_namespace = f"exo-cell-{other_id}"
    pods = [_ready_cell_pod(), _ready_cell_pod()]
    pods[1].metadata.namespace = other_namespace
    namespaces = [NS(metadata=NS(name=NAMESPACE, labels={"exomem.io/cloud-cell": CELL_ID})),
                  NS(metadata=NS(name=other_namespace, labels={"exomem.io/cloud-cell": other_id}))]
    client = _client(hold_started_at=None, jobs={}, pods=pods)
    client._core = _Core(pods, namespaces=namespaces, nodes=[_node("node-1", {NODE_SWAP_LABEL: NODE_SWAP_ACTIVE})])
    client._core.list_node = Mock(wraps=client._core.list_node)

    observed = client.observe_cells({CELL_ID: NAMESPACE, other_id: other_namespace})

    assert client._core.list_node.call_count == 1
    assert observed[CELL_ID].pod_node_custody.swap == observed[other_id].pod_node_custody.swap == NODE_SWAP_ACTIVE


def test_a_failed_node_read_without_local_storage_leaves_custody_unknown_and_the_pass_running() -> None:
    # Defect: without local storage the node list feeds only the custody report, so its failure
    # must not leave every cell unobserved for the pass.
    client = _client(hold_started_at=None, jobs={}, pods=[_ready_cell_pod()])
    client._core = _Core([_ready_cell_pod()], nodes=[])
    client._core.list_node = Mock(side_effect=RuntimeError("nodes unavailable"))

    observation = client.observe(CELL_ID, NAMESPACE)

    assert observation.pod_node_custody == UNKNOWN
    assert observation.pod_ready


@pytest.mark.parametrize(("node", "swap", "core", "compliance"), [
    (NodeCustody(NODE_SWAP_ACTIVE, NODE_CORE_CONTROLLED), NODE_SWAP_ACTIVE, NODE_CORE_CONTROLLED, "unmet"),
    (NodeCustody(NODE_SWAP_INACTIVE, NODE_CORE_ABSENT), NODE_SWAP_INACTIVE, NODE_CORE_ABSENT, "unmet"),
    # Safe node state alone never proves compliance: scratch and volume evidence are still missing.
    (NodeCustody(NODE_SWAP_INACTIVE, NODE_CORE_CONTROLLED), NODE_SWAP_INACTIVE, NODE_CORE_CONTROLLED, "unknown"),
    (UNKNOWN, NODE_CUSTODY_UNKNOWN, NODE_CUSTODY_UNKNOWN, "unknown"),
], ids=["swap-active", "core-absent", "node-safe-is-not-met", "no-evidence"])
async def test_custody_observation_states_the_node_evidence_and_never_reads_met(cell_db, node, swap, core, compliance):
    """A per-cell volume on a swapping node must not look compliant, and a safe node must not look met."""
    await _seed_cell(cell_db, CELL_ID, "node-custody")
    connection = await asyncpg.connect(cell_db.dsn(role="exomem_cellctl"))
    cluster = FakeClusterGateway()
    config = ClusterConfig(object_storage_bucket="b", storage=StorageConfig(per_cell_class="per-cell"))
    try:
        cluster.observations[CELL_ID] = _bound("per-cell", pvc_exists=True, pvc_volume_id="vol-1",
                                               pod_node_custody=node)
        await reconcile.reconcile_once(connection, cluster, FakeHetznerVolumeProvider(), _secrets_config(), config,
                                       now=datetime(2026, 1, 1, tzinfo=UTC))
        custody = json.loads((await db.select_all_rows(connection))[0].custody_observation)
    finally:
        await connection.close()

    assert (custody["node_swap"], custody["node_core_policy"], custody["compliance"]) == (swap, core, compliance)
    # The existing source names the manifest and claim; the node fields say where theirs comes from.
    assert custody["source"] == "controller-manifest-and-pvc"
    assert custody["node_source"] == "node-labels-converged-by-role"


def test_the_node_role_writes_the_labels_cellctl_reads() -> None:
    # Defect: a key or value that drifts on one side leaves every node "unknown" with no error.
    defaults = yaml.safe_load(
        (Path(__file__).parents[3] / "infra/ansible/roles/k3s/defaults/main.yml").read_text())

    assert defaults["k3s_custody_swap_label"] == NODE_SWAP_LABEL
    assert (defaults["k3s_custody_swap_inactive"], defaults["k3s_custody_swap_active"]) == (
        NODE_SWAP_INACTIVE, NODE_SWAP_ACTIVE)
    assert defaults["k3s_custody_core_label"] == NODE_CORE_LABEL
    assert (defaults["k3s_custody_core_controlled"], defaults["k3s_custody_core_absent"]) == (
        NODE_CORE_CONTROLLED, NODE_CORE_ABSENT)
