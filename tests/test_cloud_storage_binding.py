"""The executor's protected storage binding (contain-cloud-controller-compromise D4, "Mounted storage evidence").

Kubernetes is a mock transport that serves provider-shaped objects, and the journal is an in-memory store. The
journal's own protections are proven on PostgreSQL in `infra/cellctl/tests/test_storage_binding.py`.
"""

from __future__ import annotations

import asyncio
import dataclasses
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx
import pytest

from exomem.cloud_node_observation import HetznerBinding, TopoLvmBinding
from exomem.cloud_restore_executor import PermissionRefused
from exomem.cloud_storage_binding import (
    BoundMount,
    StorageBindings,
    VolumeIdentity,
    read_cell_volume,
)
from tests._cloud_node import lvm_uuid

CELL = "cellabcdefgh2345"
OTHER_CELL = "cellzyxwvuts7654"
NAMESPACE = f"exo-cell-{CELL}"


class Cluster:
    """The provider-owned objects of one cell: its namespace, claim, volume and TopoLVM logical volumes."""

    def __init__(self, *, driver: str = "topolvm.io", handle: str = "pvc-aaaa", cell: str = CELL) -> None:
        self.namespace_uid, self.claim_uid, self.volume_uid = uuid4(), uuid4(), uuid4()
        self.documents: dict[str, dict] = {}
        self.set_volume(driver=driver, handle=handle, name=handle)
        self.documents[f"/api/v1/namespaces/{NAMESPACE}"] = {
            "metadata": {"uid": str(self.namespace_uid), "labels": {"exomem.io/cloud-cell": cell}},
        }

    def set_volume(self, *, driver: str, handle: str, name: str) -> None:
        """The platform bound the cell's claim to a (new) volume: a fresh volume UID and its provider objects."""
        self.volume_uid = uuid4()
        self.documents[f"/api/v1/namespaces/{NAMESPACE}/persistentvolumeclaims/cell-data"] = {
            "metadata": {"uid": str(self.claim_uid)}, "spec": {"volumeName": name}, "status": {"phase": "Bound"},
        }
        self.documents[f"/api/v1/persistentvolumes/{name}"] = {
            "metadata": {"uid": str(self.volume_uid)},
            "spec": {
                "claimRef": {"namespace": NAMESPACE, "name": "cell-data", "uid": str(self.claim_uid)},
                "csi": {"driver": driver, "volumeHandle": handle},
            },
        }

    def logical_volume(self, name: str, *, volume_id: str, physical: str, source: str | None = None) -> None:
        self.documents[f"/apis/topolvm.io/v1/logicalvolumes/{name}"] = {
            "metadata": {"uid": str(uuid4())}, "spec": {"source": source} if source else {},
            "status": {"volumeID": volume_id, "physicalUUID": physical},
        }

    def client(self) -> httpx.AsyncClient:
        def answer(request: httpx.Request) -> httpx.Response:
            document = self.documents.get(request.url.path)
            return httpx.Response(200, json=document) if document is not None else httpx.Response(404, json={})

        return httpx.AsyncClient(base_url="https://kubernetes.example", transport=httpx.MockTransport(answer))


def _topolvm_cluster() -> Cluster:
    """A cell restored from a snapshot of another volume: its logical volume descends from `snap-1`, then `pvc-source`."""
    cluster = Cluster()
    cluster.logical_volume("pvc-aaaa", volume_id="pvc-aaaa", physical=lvm_uuid("c"), source="snap-1")
    cluster.logical_volume("snap-1", volume_id="snap-1", physical=lvm_uuid("s"), source="pvc-source")
    cluster.logical_volume("pvc-source", volume_id="pvc-source", physical=lvm_uuid("v"))
    return cluster


def _read(cluster: Cluster) -> VolumeIdentity:
    return asyncio.run(read_cell_volume(cluster.client(), CELL, namespace=NAMESPACE, claim_name="cell-data"))


def test_a_topolvm_volume_is_read_with_its_physical_uuid_and_origin_chain() -> None:
    cluster = _topolvm_cluster()

    volume = _read(cluster)

    assert volume.storage_binding() == TopoLvmBinding(
        kind="topolvm", physical_uuid=lvm_uuid("c"), origins=(lvm_uuid("s"), lvm_uuid("v")),
    )
    assert (volume.namespace_uid, volume.claim_uid, volume.volume_uid) == (
        cluster.namespace_uid, cluster.claim_uid, cluster.volume_uid,
    )


def test_a_hetzner_volume_is_its_csi_handle() -> None:
    volume = _read(Cluster(driver="csi.hetzner.cloud", handle="1234"))

    assert volume.storage_binding() == HetznerBinding(
        kind="hetzner", volume_id="1234", device_path="/dev/disk/by-id/scsi-0HC_Volume_1234",
    )


def test_a_claim_that_names_another_cells_volume_is_refused() -> None:
    # A compromised controller rewrites its own claim to point at a volume that another claim holds.
    cluster = _topolvm_cluster()
    cluster.documents["/api/v1/persistentvolumes/pvc-aaaa"]["spec"]["claimRef"]["uid"] = str(uuid4())

    with pytest.raises(PermissionRefused, match="does not name the cell's claim"):
        _read(cluster)


def test_a_namespace_that_another_cell_owns_is_refused() -> None:
    with pytest.raises(PermissionRefused, match="not the cell's namespace"):
        _read(Cluster(cell=OTHER_CELL))


def test_a_logical_volume_that_the_volume_does_not_name_is_refused() -> None:
    cluster = _topolvm_cluster()
    cluster.documents["/apis/topolvm.io/v1/logicalvolumes/pvc-aaaa"]["status"]["volumeID"] = "pvc-bbbb"

    with pytest.raises(PermissionRefused, match="not the one the cell's volume names"):
        _read(cluster)


def test_a_volume_on_a_provider_the_node_cannot_verify_is_refused() -> None:
    with pytest.raises(PermissionRefused, match="provider whose volumes"):
        _read(Cluster(driver="ebs.csi.aws.com"))


@dataclass(frozen=True)
class Row:
    storage_binding_id: UUID
    cell_id: str
    superseded: bool
    provider: str
    csi_volume_handle: str
    physical_uuid: str | None
    lineage: tuple[str, ...]
    namespace_uid: UUID
    claim_uid: UUID
    volume_uid: UUID


class Store:
    """The journal's behaviour that these tests rely on: one current binding per cell, replaced in one step."""

    def __init__(self) -> None:
        self.rows: dict[UUID, Row] = {}

    async def get(self, storage_binding_id: UUID) -> Row | None:
        return self.rows.get(storage_binding_id)

    async def current(self, cell_id: str) -> Row | None:
        return next((row for row in self.rows.values() if row.cell_id == cell_id and not row.superseded), None)

    async def create(self, cell_id: str, storage_binding_id: UUID, volume: VolumeIdentity) -> Row | None:
        if await self.current(cell_id) is not None:
            return None
        self.rows[storage_binding_id] = Row(storage_binding_id, cell_id, False, *volume)
        return self.rows[storage_binding_id]

    async def replace(self, current: Row, storage_binding_id: UUID, volume: VolumeIdentity) -> Row | None:
        if self.rows[current.storage_binding_id].superseded:
            return None
        self.rows[current.storage_binding_id] = dataclasses.replace(current, superseded=True)
        self.rows[storage_binding_id] = Row(storage_binding_id, current.cell_id, False, *volume)
        return self.rows[storage_binding_id]


def _bindings(cluster: Cluster, store: Store) -> StorageBindings:
    return StorageBindings(store, cluster.client(), lambda cell_id: f"exo-cell-{cell_id}")


@dataclass(frozen=True)
class _Fence:
    storage_binding_id: UUID
    cell_id: str = CELL


def _expected(store: Store, binding_id: UUID, cell_id: str = CELL):
    return asyncio.run(BoundMount(store, "/data", False)(_Fence(binding_id, cell_id)))


def test_the_binding_names_the_volume_that_the_provider_objects_name() -> None:
    cluster, store = _topolvm_cluster(), Store()

    binding = asyncio.run(_bindings(cluster, store).bind(CELL))

    assert _expected(store, binding.storage_binding_id) == ("/data", False, _read(cluster).storage_binding())
    assert asyncio.run(_bindings(cluster, store).bind(CELL)) == binding


def test_a_volume_that_replaced_the_bound_one_is_not_bound_without_an_advance() -> None:
    # The claim now points at a volume that the controller (or a fault) put there; binding it again must not follow it.
    cluster, store = _topolvm_cluster(), Store()
    asyncio.run(_bindings(cluster, store).bind(CELL))
    cluster.logical_volume("pvc-new", volume_id="pvc-new", physical=lvm_uuid("n"))
    cluster.set_volume(driver="topolvm.io", handle="pvc-new", name="pvc-new")

    with pytest.raises(PermissionRefused, match="not the one its protected binding names"):
        asyncio.run(_bindings(cluster, store).bind(CELL))


def test_an_advance_moves_the_binding_to_the_replacement_and_the_old_binding_refuses() -> None:
    cluster, store = _topolvm_cluster(), Store()
    old = asyncio.run(_bindings(cluster, store).bind(CELL))
    cluster.logical_volume("pvc-new", volume_id="pvc-new", physical=lvm_uuid("n"))
    cluster.set_volume(driver="topolvm.io", handle="pvc-new", name="pvc-new")

    new = asyncio.run(_bindings(cluster, store).advance(CELL))

    assert new.storage_binding_id != old.storage_binding_id
    assert _expected(store, new.storage_binding_id).binding == TopoLvmBinding(kind="topolvm", physical_uuid=lvm_uuid("n"), origins=())
    with pytest.raises(PermissionRefused, match="replaced this writer's volume"):
        _expected(store, old.storage_binding_id)
    assert asyncio.run(_bindings(cluster, store).advance(CELL)) == new


def test_an_advance_without_a_replaced_volume_refuses() -> None:
    # The same volume under the same claim is not a replacement, whatever else changed around it.
    cluster, store = _topolvm_cluster(), Store()
    asyncio.run(_bindings(cluster, store).bind(CELL))
    cluster.documents["/apis/topolvm.io/v1/logicalvolumes/pvc-aaaa"]["status"]["physicalUUID"] = lvm_uuid("x")

    with pytest.raises(PermissionRefused, match="has not replaced"):
        asyncio.run(_bindings(cluster, store).advance(CELL))


def test_a_fence_with_a_missing_or_another_cells_binding_refuses() -> None:
    cluster, store = _topolvm_cluster(), Store()
    binding = asyncio.run(_bindings(cluster, store).bind(CELL))

    with pytest.raises(PermissionRefused, match="holds no storage binding"):
        _expected(store, uuid4())
    with pytest.raises(PermissionRefused, match="another cell"):
        _expected(store, binding.storage_binding_id, OTHER_CELL)
