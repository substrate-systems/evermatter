"""Persist authority for a protected writer outside the Kubernetes control plane."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import asyncpg


@dataclass(frozen=True)
class WriterFence:
    attempt_id: UUID
    fence_generation: int
    cell_id: str
    storage_binding_id: UUID
    permit_until: datetime
    worker_pod_uid: UUID | None
    worker_account_uid: UUID | None


_FENCE_COLUMNS = (
    "attempt_id, fence_generation, cell_id, storage_binding_id, permit_until, "
    "worker_pod_uid, worker_account_uid"
)


class WriterFenceJournal:
    """Use a connection authenticated as the separate platform executor."""

    def __init__(self, connection: asyncpg.Connection):
        self._connection = connection

    async def active(self, cell_id: str) -> WriterFence | None:
        """Return the fence even when its permit expired. A failed read raises."""
        row = await self._connection.fetchrow(
            f"SELECT {_FENCE_COLUMNS} FROM exomem_cloud_writer_fences "
            "WHERE cell_id = $1 AND closed_at IS NULL",
            cell_id,
            timeout=0.25,
        )
        return WriterFence(**row) if row is not None else None

    async def open(
        self,
        *,
        attempt_id: UUID,
        cell_id: str,
        operation: str,
        storage_binding_id: UUID,
        permit_until: datetime,
        manual_restore: bool = False,
    ) -> WriterFence | None:
        """Reserve the one writer slot, or return the exact surviving reservation on retry."""
        row = await self._connection.fetchrow(
            "INSERT INTO exomem_cloud_writer_fences "
            "(attempt_id, cell_id, operation, storage_binding_id, permit_until, manual_restore) "
            "SELECT $1::uuid, $2::text, $3::text, $4::uuid, $5::timestamptz, $6::bool "
            "WHERE $5 > clock_timestamp() "
            f"ON CONFLICT DO NOTHING RETURNING {_FENCE_COLUMNS}",
            attempt_id, cell_id, operation, storage_binding_id, permit_until, manual_restore,
            timeout=2.0,
        )
        if row is None:
            row = await self._connection.fetchrow(
                f"SELECT {_FENCE_COLUMNS} FROM exomem_cloud_writer_fences "
                "WHERE attempt_id = $1 AND cell_id = $2 AND operation = $3 "
                "AND storage_binding_id = $4 AND permit_until = $5 AND manual_restore = $6 "
                "AND closed_at IS NULL AND permit_until > clock_timestamp()",
                attempt_id, cell_id, operation, storage_binding_id, permit_until, manual_restore,
                timeout=2.0,
            )
        return WriterFence(**row) if row is not None else None

    async def bind_worker(
        self, fence: WriterFence, *, pod_uid: UUID, account_uid: UUID,
    ) -> WriterFence | None:
        """Bind the independently authenticated worker once."""
        row = await self._connection.fetchrow(
            "UPDATE exomem_cloud_writer_fences SET worker_pod_uid = $3, worker_account_uid = $4 "
            "WHERE attempt_id = $1 AND fence_generation = $2 AND closed_at IS NULL "
            "AND permit_until > clock_timestamp() "
            "AND (worker_pod_uid IS NULL OR (worker_pod_uid = $3 AND worker_account_uid = $4)) "
            f"RETURNING {_FENCE_COLUMNS}",
            fence.attempt_id, fence.fence_generation, pod_uid, account_uid,
            timeout=2.0,
        )
        return WriterFence(**row) if row is not None else None

    async def consume_grant(
        self,
        fence: WriterFence,
        *,
        pod_uid: UUID,
        account_uid: UUID,
        grant_id: UUID,
        receipt: str,
    ) -> str | None:
        """Commit the given worker's verified grant before handing its receipt back."""
        return await self._connection.fetchval(
            "UPDATE exomem_cloud_writer_fences "
            "SET grant_id = $5, grant_receipt = $6 "
            "WHERE attempt_id = $1 AND fence_generation = $2 AND closed_at IS NULL "
            "AND worker_pod_uid = $3 AND worker_account_uid = $4 "
            "AND permit_until > clock_timestamp() "
            "AND (grant_id IS NULL OR (grant_id = $5 AND grant_receipt = $6)) "
            "RETURNING grant_receipt",
            fence.attempt_id, fence.fence_generation, pod_uid, account_uid, grant_id, receipt,
            timeout=2.0,
        )

    async def record_unmount(self, fence: WriterFence, *, evidence_id: UUID) -> bool:
        """Release only this fence, using evidence from the independent mount observer."""
        return bool(await self._connection.fetchval(
            "UPDATE exomem_cloud_writer_fences "
            "SET unmount_evidence_id = $3, closed_at = COALESCE(closed_at, clock_timestamp()) "
            "WHERE attempt_id = $1 AND fence_generation = $2 "
            "AND (closed_at IS NULL OR unmount_evidence_id = $3) RETURNING true",
            fence.attempt_id, fence.fence_generation, evidence_id,
            timeout=2.0,
        ))
