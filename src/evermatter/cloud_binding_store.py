"""The platform executor's protected storage bindings (contain-cloud-controller-compromise D4).

A binding records which provider volume a cell's writer fence means by its `storage_binding_id`. Only the
executor's database role can write it, and only from objects the storage provider owns: this module takes the
volume as the executor read it from Kubernetes and never from a cell row that the cloud controller writes. A binding moves
to a successor only when the platform replaced the volume, and then the old binding refuses.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

import asyncpg

from .cloud_executor_db import bounded_connection, bounded_transaction

_WRITE_TIMEOUT = 2.0
_READ_TIMEOUT = 0.5
# A joined query selects these by name and hands them to `StorageBinding.from_row`.
BINDING_COLUMNS = (
    "storage_binding_id", "cell_id", "superseded_at", "provider", "csi_volume_handle", "physical_uuid", "lineage",
    "namespace_uid", "claim_uid", "volume_uid",
)
_COLUMNS = ", ".join(BINDING_COLUMNS)
_INSERT_COLUMNS = (
    "storage_binding_id, cell_id, previous_binding_id, provider, csi_volume_handle, physical_uuid, lineage, "
    "namespace_uid, claim_uid, volume_uid"
)


class ProviderVolume(Protocol):
    """A volume as the platform's executor read it from the provider's objects (`evermatter.cloud_storage_binding`)."""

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


@dataclass(frozen=True)
class StorageBinding:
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

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> StorageBinding:
        values = dict(row)
        values["superseded"] = values.pop("superseded_at") is not None
        values["lineage"] = tuple(values["lineage"])
        return cls(**values)


class _NotCurrent(Exception):
    """The binding to replace is no longer the cell's current one, or its successor cannot be recorded."""


class StorageBindingJournal:
    """Use a pool authenticated as the separate platform executor."""

    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def get(self, storage_binding_id: UUID) -> StorageBinding | None:
        async with bounded_connection(self._pool, _READ_TIMEOUT) as connection:
            row = await connection.fetchrow(
                f"SELECT {_COLUMNS} FROM exomem_cloud_storage_bindings WHERE storage_binding_id = $1",
                storage_binding_id,
            )
        return StorageBinding.from_row(row) if row is not None else None

    async def current(self, cell_id: str) -> StorageBinding | None:
        async with bounded_connection(self._pool, _READ_TIMEOUT) as connection:
            row = await connection.fetchrow(
                f"SELECT {_COLUMNS} FROM exomem_cloud_storage_bindings "
                "WHERE cell_id = $1 AND replacement_binding_id IS NULL",
                cell_id,
            )
        return StorageBinding.from_row(row) if row is not None else None

    async def create(self, cell_id: str, storage_binding_id: UUID, volume: ProviderVolume) -> StorageBinding | None:
        """The cell's first binding, or None when the cell or the provider volume is already bound."""
        async with bounded_connection(self._pool, _WRITE_TIMEOUT) as connection:
            return await self._insert(connection, cell_id, storage_binding_id, None, volume)

    async def replace(
        self, current: StorageBinding, storage_binding_id: UUID, volume: ProviderVolume,
    ) -> StorageBinding | None:
        """Supersede `current` with its successor in one transaction, or None when it is no longer current.

        The successor's volume must be unbound: a provider volume is current for one cell only.
        """
        try:
            async with bounded_transaction(self._pool, _WRITE_TIMEOUT) as connection:
                superseded = await connection.fetchval(
                    "UPDATE exomem_cloud_storage_bindings SET replacement_binding_id = $2 "
                    "WHERE storage_binding_id = $1 AND cell_id = $3 AND replacement_binding_id IS NULL "
                    "RETURNING storage_binding_id",
                    current.storage_binding_id, storage_binding_id, current.cell_id,
                )
                if superseded is None:
                    raise _NotCurrent
                successor = await self._insert(
                    connection, current.cell_id, storage_binding_id, current.storage_binding_id, volume,
                )
                if successor is None:
                    raise _NotCurrent
                return successor
        except _NotCurrent:
            return None

    @staticmethod
    async def _insert(
        connection: asyncpg.Connection, cell_id: str, storage_binding_id: UUID, previous_binding_id: UUID | None,
        volume: ProviderVolume,
    ) -> StorageBinding | None:
        row = await connection.fetchrow(
            f"INSERT INTO exomem_cloud_storage_bindings ({_INSERT_COLUMNS}) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10) "
            f"ON CONFLICT DO NOTHING RETURNING {_COLUMNS}",
            storage_binding_id, cell_id, previous_binding_id, volume.provider, volume.csi_volume_handle,
            volume.physical_uuid, list(volume.lineage), volume.namespace_uid, volume.claim_uid, volume.volume_uid,
        )
        return StorageBinding.from_row(row) if row is not None else None
