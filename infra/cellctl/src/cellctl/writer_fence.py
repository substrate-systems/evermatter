"""Persist authority for a protected writer outside the Kubernetes control plane."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import asyncpg


@dataclass(frozen=True)
class WriterFence:
    writer_id: UUID
    attempt_id: UUID
    fence_generation: int
    cell_id: str
    storage_binding_id: UUID
    permit_until: datetime
    worker_pod_uid: UUID | None
    worker_account_uid: UUID | None


_FENCE_COLUMNS = (
    "writer_id, attempt_id, fence_generation, cell_id, storage_binding_id, permit_until, "
    "worker_pod_uid, worker_account_uid"
)
_WRITE_TIMEOUT = 2.0
_ADMISSION_READ_TIMEOUT = 0.25


class _ReplacementRefused(Exception):
    """Keep the original fence if a replacement cannot open."""


class WriterFenceJournal:
    """Use a pool authenticated as the separate platform executor."""

    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    @asynccontextmanager
    async def _connection(self, timeout: float = _WRITE_TIMEOUT) -> AsyncIterator[asyncpg.Connection]:
        async with asyncio.timeout(timeout), self._pool.acquire(timeout=timeout) as connection:
            try:
                yield connection
            except (asyncio.CancelledError, TimeoutError):
                # A stalled connection can also stall cancellation and rollback.
                connection.terminate()
                raise

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[asyncpg.Connection]:
        async with self._connection() as connection:
            transaction = connection.transaction()
            await transaction.start()
            try:
                yield connection
            except (asyncio.CancelledError, TimeoutError):
                raise
            except Exception:
                await transaction.rollback()
                raise
            else:
                await transaction.commit()

    async def active(self, cell_id: str) -> WriterFence | None:
        """Return the fence even when its permit expired. A failed read raises."""
        async with self._connection(_ADMISSION_READ_TIMEOUT) as connection:
            row = await connection.fetchrow(
                f"SELECT {_FENCE_COLUMNS} FROM exomem_cloud_writer_fences "
                "WHERE cell_id = $1 AND closed_at IS NULL",
                cell_id,
            )
        return WriterFence(**row) if row is not None else None

    async def open(
        self,
        *,
        writer_id: UUID,
        attempt_id: UUID,
        cell_id: str,
        operation: str,
        storage_binding_id: UUID,
        permit_until: datetime,
        manual_restore: bool = False,
    ) -> WriterFence | None:
        """Reserve the one writer slot, or return the exact surviving reservation on retry."""
        async with self._connection() as connection:
            return await self._open(
                connection, writer_id, attempt_id, cell_id, operation, storage_binding_id,
                permit_until, manual_restore, previous_writer_id=None,
            )

    @staticmethod
    async def _open(
        connection: asyncpg.Connection, writer_id: UUID, attempt_id: UUID, cell_id: str, operation: str,
        storage_binding_id: UUID, permit_until: datetime, manual_restore: bool, *,
        previous_writer_id: UUID | None, allow_new: bool = True, undo_evidence_id: UUID | None = None,
    ) -> WriterFence | None:
        row = None
        if allow_new:
            row = await connection.fetchrow(
                "INSERT INTO exomem_cloud_writer_fences "
                "(writer_id, attempt_id, cell_id, operation, storage_binding_id, permit_until, manual_restore, "
                "previous_writer_id, undo_evidence_id) "
                "SELECT $1::uuid, $2::uuid, $3::text, $4::text, $5::uuid, $6::timestamptz, $7::bool, $8::uuid, $9::uuid "
                "WHERE $6 > clock_timestamp() "
                f"ON CONFLICT DO NOTHING RETURNING {_FENCE_COLUMNS}",
                writer_id, attempt_id, cell_id, operation, storage_binding_id, permit_until, manual_restore,
                previous_writer_id, undo_evidence_id,
            )
        if row is None:
            row = await connection.fetchrow(
                f"SELECT {_FENCE_COLUMNS} FROM exomem_cloud_writer_fences "
                "WHERE writer_id = $1 AND attempt_id = $2 AND cell_id = $3 AND operation = $4 "
                "AND storage_binding_id = $5 AND permit_until = $6 AND manual_restore = $7 "
                "AND previous_writer_id IS NOT DISTINCT FROM $8 AND undo_evidence_id IS NOT DISTINCT FROM $9 "
                "AND closed_at IS NULL "
                "AND permit_until > clock_timestamp()",
                writer_id, attempt_id, cell_id, operation, storage_binding_id, permit_until, manual_restore,
                previous_writer_id, undo_evidence_id,
            )
        return WriterFence(**row) if row is not None else None

    async def replace_writer(
        self, fence: WriterFence, *, writer_id: UUID, evidence_id: UUID,
        storage_binding_id: UUID, permit_until: datetime, undo_evidence_id: UUID | None = None,
    ) -> WriterFence | None:
        """Rotate after unmount, keeping the cell fenced through the transaction."""
        try:
            async with self._transaction() as connection:
                previous = await connection.fetchrow(
                    "SELECT attempt_id, cell_id, operation, manual_restore, closed_at, unmount_evidence_id, "
                    "replacement_writer_id "
                    "FROM exomem_cloud_writer_fences WHERE writer_id = $1 AND fence_generation = $2 FOR UPDATE",
                    fence.writer_id, fence.fence_generation,
                )
                if previous is None:
                    return None
                operation = "restore_undo" if undo_evidence_id is not None else previous["operation"]
                if operation == "restore_undo" and undo_evidence_id is None:
                    return None
                was_active = previous["closed_at"] is None
                if was_active:
                    await connection.execute(
                        "UPDATE exomem_cloud_writer_fences "
                        "SET unmount_evidence_id = $2, closed_at = clock_timestamp(), replacement_writer_id = $3 "
                        "WHERE writer_id = $1",
                        fence.writer_id, evidence_id, writer_id,
                    )
                elif previous["unmount_evidence_id"] != evidence_id or previous["replacement_writer_id"] != writer_id:
                    return None
                replacement = await self._open(
                    connection, writer_id, previous["attempt_id"], previous["cell_id"], operation,
                    storage_binding_id, permit_until, previous["manual_restore"], previous_writer_id=fence.writer_id,
                    allow_new=was_active, undo_evidence_id=undo_evidence_id,
                )
                if replacement is None:
                    raise _ReplacementRefused
                return replacement
        except _ReplacementRefused:
            return None

    async def bind_worker(
        self, fence: WriterFence, *, pod_uid: UUID, account_uid: UUID,
    ) -> WriterFence | None:
        """Bind the independently authenticated worker once."""
        async with self._connection() as connection:
            row = await connection.fetchrow(
                "UPDATE exomem_cloud_writer_fences SET worker_pod_uid = $3, worker_account_uid = $4 "
                "WHERE writer_id = $1 AND fence_generation = $2 AND closed_at IS NULL "
                "AND permit_until > clock_timestamp() "
                "AND (worker_pod_uid IS NULL OR (worker_pod_uid = $3 AND worker_account_uid = $4)) "
                f"RETURNING {_FENCE_COLUMNS}",
                fence.writer_id, fence.fence_generation, pod_uid, account_uid,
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
        async with self._transaction() as connection:
            return await connection.fetchval(
                "UPDATE exomem_cloud_writer_fences "
                "SET grant_id = $5, grant_receipt = $6 "
                "WHERE writer_id = $1 AND fence_generation = $2 AND closed_at IS NULL "
                "AND worker_pod_uid = $3 AND worker_account_uid = $4 "
                "AND permit_until > clock_timestamp() "
                "AND (grant_id IS NULL OR (grant_id = $5 AND grant_receipt = $6)) "
                "RETURNING grant_receipt",
                fence.writer_id, fence.fence_generation, pod_uid, account_uid, grant_id, receipt,
            )

    async def read_consumed_grant(
        self, fence: WriterFence, *, pod_uid: UUID, account_uid: UUID,
    ) -> str | None:
        """Recover the committed receipt for this independently authenticated worker."""
        async with self._connection() as connection:
            return await connection.fetchval(
                "SELECT grant_receipt FROM exomem_cloud_writer_fences "
                "WHERE writer_id = $1 AND fence_generation = $2 AND closed_at IS NULL "
                "AND worker_pod_uid = $3 AND worker_account_uid = $4 "
                "AND permit_until > clock_timestamp() AND grant_consumed_at IS NOT NULL",
                fence.writer_id, fence.fence_generation, pod_uid, account_uid,
            )

    async def record_unmount(self, fence: WriterFence, *, evidence_id: UUID) -> bool:
        """Release only this fence, using evidence from the independent mount observer."""
        async with self._connection() as connection:
            return bool(await connection.fetchval(
                "UPDATE exomem_cloud_writer_fences "
                "SET unmount_evidence_id = $3, closed_at = COALESCE(closed_at, clock_timestamp()) "
                "WHERE writer_id = $1 AND fence_generation = $2 AND replacement_writer_id IS NULL "
                "AND (closed_at IS NULL OR unmount_evidence_id = $3) RETURNING true",
                fence.writer_id, fence.fence_generation, evidence_id,
            ))
