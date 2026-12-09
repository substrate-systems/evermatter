"""Provider-shaped Kubernetes objects of one cell, served by a mock transport, and an in-memory binding journal.

The executor reads these objects with its own identity; the journal's own protections are proven on PostgreSQL in
`infra/cellctl/tests/test_storage_binding.py`.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx

from evermatter.cloud_storage_binding import VolumeIdentity

CELL = "cellabcdefgh2345"
OTHER_CELL = "cellzyxwvuts7654"
NAMESPACE = f"exo-cell-{CELL}"


def lvm_uuid(letter: str) -> str:
    """An LV UUID in `lvs` form: 32 characters in groups of 6-4-4-4-4-4-6."""
    raw = letter * 32
    return "-".join(raw[start:end] for start, end in ((0, 6), (6, 10), (10, 14), (14, 18), (18, 22), (22, 26), (26, 32)))


class Cluster:
    """The provider-owned objects of one cell: its namespace, claim, volume and TopoLVM logical volumes."""

    def __init__(self, *, driver: str = "topolvm.io", handle: str = "pvc-aaaa", cell: str = CELL) -> None:
        self.namespace_uid, self.claim_uid, self.volume_uid = uuid4(), uuid4(), uuid4()
        self.documents: dict[str, dict] = {}
        self.set_volume(driver=driver, handle=handle, name=handle)
        self.documents[f"/api/v1/namespaces/{NAMESPACE}"] = {
            "metadata": {"uid": str(self.namespace_uid), "labels": {"exomem.io/cloud-cell": cell}},
        }

    def set_volume(self, *, driver: str, handle: str, name: str, claim: str = "cell-data") -> None:
        """The platform bound the cell's claim to a (new) volume: a fresh volume UID and its provider objects."""
        self.volume_uid = uuid4()
        self.documents[f"/api/v1/namespaces/{NAMESPACE}/persistentvolumeclaims/{claim}"] = {
            "metadata": {"uid": str(self.claim_uid)}, "spec": {"volumeName": name}, "status": {"phase": "Bound"},
        }
        self.documents[f"/api/v1/persistentvolumes/{name}"] = {
            "metadata": {"uid": str(self.volume_uid)},
            "spec": {
                "claimRef": {"namespace": NAMESPACE, "name": claim, "uid": str(self.claim_uid)},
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


def topolvm_cluster() -> Cluster:
    """A cell restored from a snapshot of another volume: its logical volume descends from `snap-1`, then `pvc-source`."""
    cluster = Cluster()
    cluster.logical_volume("pvc-aaaa", volume_id="pvc-aaaa", physical=lvm_uuid("c"), source="snap-1")
    cluster.logical_volume("snap-1", volume_id="snap-1", physical=lvm_uuid("s"), source="pvc-source")
    cluster.logical_volume("pvc-source", volume_id="pvc-source", physical=lvm_uuid("v"))
    return cluster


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
