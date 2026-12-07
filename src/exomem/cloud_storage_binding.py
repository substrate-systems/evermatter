"""The executor's protected storage binding (contain-cloud-controller-compromise D4, "Mounted storage evidence").

A restore writer fence names a storage binding by ID. The binding record says which provider volume that ID
means, and `restore_evidence` checks the live Pod-to-disk chain against it.

The executor creates a binding from objects that the storage provider owns and reads with its own Kubernetes
identity: the volume that the cell's claim is bound to and, for TopoLVM, the LogicalVolume with its physical
UUID and origin chain. The claim must be the one the volume names, so a claim that `cellctl` writes cannot take
another cell's volume. A binding advances only through `advance`, when the platform has replaced the volume. It
does not follow desired-state generation, resizes or image updates.

Refusals use the executor's two outcomes: `PermissionRefused` does not change on a retry, and
`PermissionUnavailable` may.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple, Protocol
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx

from .cloud_kubernetes import field, kubernetes_object
from .cloud_restore_executor import Fence, PermissionRefused

# The CSI driver names of the two providers, which each provider's documentation fixes.
_TOPOLVM_DRIVER = "topolvm.io"
_HETZNER_DRIVER = "csi.hetzner.cloud"
# The platform labels a cell's namespace with its cell ID; the same label the operator's restore preview checks.
_CELL_LABEL = "exomem.io/cloud-cell"
# The stored-identifier rename gives the cell label an evermatter.ai spelling;
# writers emit only the exomem.io one until a later release flips them.
_CELL_LABEL_RENAMED = "evermatter.ai/cloud-cell"
# The longest snapshot and clone chain that a binding names, as the executor's journal bounds it too.
MAX_ORIGINS = 8
# The two patterns below check the shape of a provider identifier, never its meaning. `lvs -o lv_uuid` prints 32
# characters in groups of 6-4-4-4-4-4-6, the identity TopoLVM reports as `physicalUUID`; a Hetzner volume ID is a
# positive integer that fits 64 bits.
_LVM_UUID = re.compile(r"[0-9A-Za-z]{6}(-[0-9A-Za-z]{4}){5}-[0-9A-Za-z]{6}")
_HETZNER_VOLUME_ID = re.compile(r"[1-9][0-9]{0,18}")


def qualified_device_id(provider: str, identifier: str) -> str:
    """A physical device's identity as the executor and Substrate carry it: the provider, then its own identifier.

    Substrate signs this string as it is and never reads inside it, so one provider's identifier cannot pass for another's.
    """
    return f"{provider}:{identifier}"


class VolumeIdentity(NamedTuple):
    """The provider volume behind a cell's claim, as the provider's own objects report it."""

    provider: str
    csi_volume_handle: str
    # TopoLVM's physical logical-volume UUID. A Hetzner volume's handle is its identity, so it has none.
    physical_uuid: str | None
    # TopoLVM's snapshot and clone origins by physical UUID, nearest first.
    lineage: tuple[str, ...]
    namespace_uid: UUID
    claim_uid: UUID
    volume_uid: UUID

    @property
    def physical_device_id(self) -> str:
        """The provider-qualified physical device. Refuses an identity that has no valid provider shape."""
        if self.provider == "topolvm" and self.physical_uuid is not None:
            chain = (self.physical_uuid, *self.lineage)
            if len(self.lineage) <= MAX_ORIGINS and all(_LVM_UUID.fullmatch(item) for item in chain):
                return qualified_device_id("topolvm", self.physical_uuid)
        elif (self.provider == "hetzner" and self.physical_uuid is None and not self.lineage
              and _HETZNER_VOLUME_ID.fullmatch(self.csi_volume_handle)):
            return qualified_device_id("hetzner", self.csi_volume_handle)
        raise PermissionRefused("the recorded volume has no valid provider identity")


class StoredBinding(Protocol):
    """A row of the executor's journal. `cloud_binding_store.StorageBindingJournal` returns it."""

    @property
    def storage_binding_id(self) -> UUID: ...
    @property
    def cell_id(self) -> str: ...
    @property
    def superseded(self) -> bool: ...
    @property
    def provider(self) -> str: ...
    @property
    def csi_volume_handle(self) -> str: ...
    @property
    def physical_uuid(self) -> str | None: ...
    @property
    def lineage(self) -> tuple[str, ...]: ...
    @property
    def namespace_uid(self) -> UUID: ...
    @property
    def claim_uid(self) -> UUID: ...
    @property
    def volume_uid(self) -> UUID: ...


class BindingStore(Protocol):
    """The protected journal of storage bindings, written only by the executor's database role."""

    async def get(self, storage_binding_id: UUID) -> StoredBinding | None: ...

    async def current(self, cell_id: str) -> StoredBinding | None: ...

    async def create(self, cell_id: str, storage_binding_id: UUID, volume: VolumeIdentity) -> StoredBinding | None:
        """The cell's first binding, or None when the cell or the provider volume is already bound."""
        ...

    async def replace(
        self, current: StoredBinding, storage_binding_id: UUID, volume: VolumeIdentity,
    ) -> StoredBinding | None:
        """Supersede `current` with its successor in one step, or None when `current` is no longer current."""
        ...


def volume_of(record: StoredBinding) -> VolumeIdentity:
    return VolumeIdentity(
        record.provider, record.csi_volume_handle, record.physical_uuid, tuple(record.lineage),
        record.namespace_uid, record.claim_uid, record.volume_uid,
    )


def _uid(document: dict, what: str) -> UUID:
    try:
        return UUID(str(field(document, "metadata", "uid")))
    except ValueError:
        raise PermissionRefused(f"Kubernetes reports no valid UID for {what}") from None


def _live(document: dict, what: str) -> None:
    if field(document, "metadata", "deletionTimestamp"):
        raise PermissionRefused(f"{what} is being removed")


async def _logical_volume(api: httpx.AsyncClient, name: str) -> dict:
    return await kubernetes_object(
        api, f"/apis/{_TOPOLVM_DRIVER}/v1/logicalvolumes/{quote(name, safe='')}", absent="TopoLVM holds no such LogicalVolume",
    )


def _physical_uuid(volume: dict) -> str:
    physical_uuid = field(volume, "status", "physicalUUID")
    if not isinstance(physical_uuid, str) or not physical_uuid:
        raise PermissionRefused("TopoLVM reports no physical UUID for the volume")
    return physical_uuid


async def _topolvm_lineage(api: httpx.AsyncClient, volume: dict) -> tuple[str, ...]:
    """The physical UUIDs of the volume's snapshot and clone origins by following each LogicalVolume's source."""
    origins: list[str] = []
    while source := field(volume, "spec", "source"):
        if not isinstance(source, str) or len(origins) >= MAX_ORIGINS:
            raise PermissionRefused("the volume's origin chain is unreadable or too long")
        volume = await _logical_volume(api, source)
        origins.append(_physical_uuid(volume))
    return tuple(origins)


async def read_cell_volume(api: httpx.AsyncClient, cell_id: str, *, namespace: str, claim_name: str) -> VolumeIdentity:
    """The provider volume that the cell's claim is bound to, checked from both ends.

    The claim and the volume must name each other by UID, so a claim that names another cell's volume is refused.
    """
    cell_namespace = await kubernetes_object(
        api, f"/api/v1/namespaces/{quote(namespace, safe='')}", absent="Kubernetes holds no namespace for the cell",
    )
    labels = field(cell_namespace, "metadata", "labels")
    label_old = labels.get(_CELL_LABEL) if isinstance(labels, dict) else None
    label_new = labels.get(_CELL_LABEL_RENAMED) if isinstance(labels, dict) else None
    conflict = label_old is not None and label_new is not None and label_old != label_new
    # Conflicting spellings refuse like a wrong value: never the permissive cell id.
    if conflict or (label_new if label_new is not None else label_old) != cell_id:
        raise PermissionRefused("the namespace is not the cell's namespace")
    claim = await kubernetes_object(
        api, f"/api/v1/namespaces/{quote(namespace, safe='')}/persistentvolumeclaims/{quote(claim_name, safe='')}",
        absent="Kubernetes holds no data claim for the cell",
    )
    volume_name = field(claim, "spec", "volumeName")
    if field(claim, "status", "phase") != "Bound" or not isinstance(volume_name, str) or not volume_name:
        raise PermissionRefused("the cell's claim is not bound to a volume")
    persistent_volume = await kubernetes_object(
        api, f"/api/v1/persistentvolumes/{quote(volume_name, safe='')}", absent="Kubernetes holds no such volume",
    )
    namespace_uid, claim_uid, volume_uid = (
        _uid(cell_namespace, "the namespace"), _uid(claim, "the claim"), _uid(persistent_volume, "the volume"),
    )
    for document, what in ((cell_namespace, "the namespace"), (claim, "the claim"), (persistent_volume, "the volume")):
        _live(document, what)
    claim_ref = field(persistent_volume, "spec", "claimRef")
    if (field(claim_ref, "namespace"), field(claim_ref, "name"), field(claim_ref, "uid")) != (
        namespace, claim_name, str(claim_uid),
    ):
        raise PermissionRefused("the volume does not name the cell's claim")
    driver, handle = field(persistent_volume, "spec", "csi", "driver"), field(persistent_volume, "spec", "csi", "volumeHandle")
    if not isinstance(handle, str) or not handle:
        raise PermissionRefused("the cell's volume has no CSI identity")

    if driver == _TOPOLVM_DRIVER:
        # TopoLVM names the LogicalVolume after the volume it provisioned, and its status holds the CSI handle.
        logical_volume = await _logical_volume(api, volume_name)
        if field(logical_volume, "status", "volumeID") != handle:
            raise PermissionRefused("the LogicalVolume is not the one the cell's volume names")
        _live(logical_volume, "the LogicalVolume")
        identity = VolumeIdentity(
            "topolvm", handle, _physical_uuid(logical_volume), await _topolvm_lineage(api, logical_volume),
            namespace_uid, claim_uid, volume_uid,
        )
    elif driver == _HETZNER_DRIVER:
        identity = VolumeIdentity("hetzner", handle, None, (), namespace_uid, claim_uid, volume_uid)
    else:
        raise PermissionRefused("the cell's volume is not on a provider whose volumes the executor can verify")
    _ = identity.physical_device_id  # the identity must have a valid provider shape before anything records it
    return identity


@dataclass(frozen=True, slots=True)
class StorageBindings:
    """Create and advance the cell's binding, reading provider objects with the executor's Kubernetes identity."""

    store: BindingStore
    kubernetes_api: httpx.AsyncClient
    cell_namespace: Callable[[str], str]
    claim_name: str = "cell-data"

    async def _volume(self, cell_id: str) -> VolumeIdentity:
        return await read_cell_volume(
            self.kubernetes_api, cell_id, namespace=self.cell_namespace(cell_id), claim_name=self.claim_name,
        )

    async def bind(self, cell_id: str) -> StoredBinding:
        """The cell's binding. A cell without one gets its first from its volume; a repeat returns the same record.

        A volume other than the bound one refuses: only `advance` moves the binding, after the platform replaced it.
        """
        volume = await self._volume(cell_id)
        current = await self.store.current(cell_id)
        if current is None:
            created = await self.store.create(cell_id, uuid4(), volume)
            if created is not None:
                return created
            current = await self.store.current(cell_id)  # an overlapping call may have recorded it first
        if current is None:
            raise PermissionRefused("the provider volume is already bound for a cell")
        if volume_of(current) != volume:
            raise PermissionRefused("the cell's volume is not the one its protected binding names")
        return current

    async def advance(self, cell_id: str) -> StoredBinding:
        """Move the cell's binding to the volume that replaced the bound one. A repeat returns the same record."""
        volume = await self._volume(cell_id)
        current = await self.store.current(cell_id)
        if current is None:
            raise PermissionRefused("the cell has no protected binding to advance")
        if volume_of(current) == volume:
            return current
        if (current.provider, current.csi_volume_handle, current.volume_uid) == (
            volume.provider, volume.csi_volume_handle, volume.volume_uid,
        ):
            raise PermissionRefused("the platform has not replaced the bound volume")
        replaced = await self.store.replace(current, uuid4(), volume)
        if replaced is None:
            # An overlapping call may have advanced it already; anything else is a binding that moved elsewhere.
            replaced = await self.store.current(cell_id)
            if replaced is None or volume_of(replaced) != volume:
                raise PermissionRefused("the protected binding changed while it was advanced")
        return replaced


async def journal_volume(store: BindingStore, fence: Fence) -> VolumeIdentity:
    """The provider volume that the fence's protected binding names."""
    record = await store.get(fence.storage_binding_id)
    if record is None:
        raise PermissionRefused("the journal holds no storage binding for this writer")
    if record.cell_id != fence.cell_id:
        raise PermissionRefused("the writer's storage binding belongs to another cell")
    if record.superseded:
        raise PermissionRefused("the platform replaced this writer's volume after its binding was recorded")
    return volume_of(record)
