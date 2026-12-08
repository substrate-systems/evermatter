"""The executor's evidence of the storage under a restore worker's data mount (contain-cloud-controller-compromise D4).

Kubernetes is a mock transport that serves the worker's Pod and the cell's provider objects (`tests/_cloud_volumes.py`).
Each refusal case differs from the admitted case in one fact, so the admitted case proves the others hold.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import httpx
import pytest

from evermatter.cloud_restore_evidence import MountEvidenceReader
from evermatter.cloud_restore_executor import PermissionRefused, PermissionUnavailable, WorkerNames
from evermatter.cloud_storage_binding import StorageBindings, volume_of
from tests._cloud_volumes import CELL, NAMESPACE, Cluster, Store, lvm_uuid, topolvm_cluster

POD_PATH = f"/api/v1/namespaces/{NAMESPACE}/pods/restore-job"
NAMES = WorkerNames(NAMESPACE, "restore", "restore-job")


async def _names(_fence) -> WorkerNames:
    return NAMES


@dataclass(frozen=True)
class Fence:
    storage_binding_id: UUID
    worker_pod_uid: UUID | None = field(default_factory=uuid4)
    cell_id: str = CELL


class World:
    """A cell whose journal binding was recorded from its volume, and the worker Pod that mounts that claim."""

    def __init__(self, cluster: Cluster | None = None) -> None:
        self.cluster = cluster or topolvm_cluster()
        self.store = Store()
        self.binding = asyncio.run(StorageBindings(self.store, self.cluster.client(), lambda cell: (NAMESPACE,)).bind(CELL))
        self.fence = Fence(self.binding.storage_binding_id)
        self.cluster.documents[POD_PATH] = {
            "metadata": {"uid": str(self.fence.worker_pod_uid)},
            "spec": {
                "containers": [{"name": "restore", "volumeMounts": [{"name": "data", "mountPath": "/data"}]}],
                "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "cell-data"}}],
            },
            "status": {"phase": "Running", "containerStatuses": [
                {"name": "restore", "started": True, "state": {"running": {"startedAt": "2026-12-04T08:00:00Z"}}}]},
        }

    @property
    def pod(self) -> dict:
        return self.cluster.documents[POD_PATH]

    def read(self, *, client: httpx.AsyncClient | None = None, deadline: float = 2.0) -> str:
        reader = MountEvidenceReader(
            kubernetes_api=client or self.cluster.client(), store=self.store, worker_names=_names,
            container="restore", mount_path="/data", read_only=False, deadline_seconds=deadline,
        )
        return asyncio.run(reader(self.fence))


def test_the_admitted_workers_mount_is_the_volume_that_the_journal_binds() -> None:
    assert World().read() == f"topolvm:{lvm_uuid('c')}"
    assert World(Cluster(driver="csi.hetzner.cloud", handle="1234")).read() == "hetzner:1234"


def test_a_worker_that_mounts_another_claim_is_refused() -> None:
    # The Pod names a claim of its own, bound to a volume that the journal never recorded.
    world = World()
    world.cluster.claim_uid = uuid4()
    world.cluster.set_volume(driver="csi.hetzner.cloud", handle="9999", name="other-volume", claim="other-data")
    world.pod["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"] = "other-data"

    with pytest.raises(PermissionRefused, match="not the one its protected binding names"):
        world.read()


def test_a_claim_that_was_recreated_under_the_same_name_is_refused() -> None:
    world = World()
    world.cluster.claim_uid = uuid4()
    claim = world.cluster.documents[f"/api/v1/namespaces/{NAMESPACE}/persistentvolumeclaims/cell-data"]
    claim["metadata"]["uid"] = str(world.cluster.claim_uid)
    world.cluster.documents["/api/v1/persistentvolumes/pvc-aaaa"]["spec"]["claimRef"]["uid"] = str(world.cluster.claim_uid)

    with pytest.raises(PermissionRefused, match="not the one its protected binding names"):
        world.read()


def test_a_volume_that_replaced_the_bound_one_is_refused() -> None:
    world = World()
    world.cluster.logical_volume("pvc-new", volume_id="pvc-new", physical=lvm_uuid("n"))
    world.cluster.set_volume(driver="topolvm.io", handle="pvc-new", name="pvc-new")

    with pytest.raises(PermissionRefused, match="not the one its protected binding names"):
        world.read()


def test_a_logical_volume_with_another_physical_identity_is_refused() -> None:
    world = World()
    world.cluster.documents["/apis/topolvm.io/v1/logicalvolumes/pvc-aaaa"]["status"]["physicalUUID"] = lvm_uuid("x")

    with pytest.raises(PermissionRefused, match="not the one its protected binding names"):
        world.read()


@pytest.mark.parametrize("change, message", [
    (lambda pod: pod["metadata"].update(uid=str(uuid4())), "not the admitted worker"),
    (lambda pod: pod["metadata"].update(deletionTimestamp="2026-12-04T08:00:00Z"), "not the admitted worker"),
    (lambda pod: pod["spec"]["containers"][0]["volumeMounts"][0].update(subPath="cell"), "whole volume"),
    (lambda pod: pod["spec"]["containers"][0]["volumeMounts"][0].update(mountPath="/elsewhere"), "whole volume"),
    (lambda pod: pod["spec"]["containers"][0]["volumeMounts"][0].update(readOnly=True), "required mode"),
    (lambda pod: pod["spec"]["volumes"][0].update(persistentVolumeClaim=None, emptyDir={}), "not a claim"),
], ids=["another Pod", "Pod being removed", "subPath", "another path", "read-only mount", "not a claim"])
def test_a_worker_whose_pod_does_not_mount_the_whole_claim_for_writing_is_refused(change, message: str) -> None:
    world = World()
    change(world.pod)

    with pytest.raises(PermissionRefused, match=message):
        world.read()


def test_a_worker_whose_container_has_not_started_is_asked_to_try_again() -> None:
    world = World()
    world.pod["status"] = {"phase": "Pending", "containerStatuses": [
        {"name": "restore", "started": False, "state": {"waiting": {"reason": "ContainerCreating"}}}]}

    with pytest.raises(PermissionUnavailable, match="not running yet"):
        world.read()


def test_a_binding_that_the_platform_replaced_is_refused() -> None:
    world = World()
    asyncio.run(world.store.replace(world.binding, uuid4(), volume_of(world.binding)))

    with pytest.raises(PermissionRefused, match="replaced this writer's volume"):
        world.read()


def test_a_kubernetes_api_that_denies_or_never_answers_leaves_the_request_pending() -> None:
    world = World()
    denied = httpx.AsyncClient(
        base_url="https://kubernetes.example", transport=httpx.MockTransport(lambda _request: httpx.Response(403, json={})))

    async def never(_request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    silent = httpx.AsyncClient(base_url="https://kubernetes.example", transport=httpx.MockTransport(never))

    with pytest.raises(PermissionUnavailable, match="refused the read"):
        world.read(client=denied)
    with pytest.raises(PermissionUnavailable, match="did not answer in time"):
        world.read(client=silent, deadline=0.1)
