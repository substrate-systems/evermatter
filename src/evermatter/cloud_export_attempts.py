"""The protected executor's record of one protected export attempt (contain-cloud-controller-compromise D4).

The executor's database role writes `exomem_cloud_export_attempts`; Substrate's guard trigger refuses a write that
moves a recorded value, follows an ended attempt, or publishes an export that is no longer requested, whose source
binding was replaced, or whose grant window closed. Every method here is one statement: a column moves from NULL to a
value through `COALESCE`, so a repeated call returns the recorded value and the caller compares it with what it holds.
A refused write raises SQLSTATE 23514, which `publish` names; no other statement can meet a guard refusal.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

import asyncpg

from .cloud_binding_store import BINDING_COLUMNS, StorageBinding
from .cloud_executor_db import bounded_connection
from .cloud_export_protocol import PRESIGN_MAX_SECONDS
from .cloud_storage_binding import VolumeIdentity

_READ_TIMEOUT = 0.5
_WRITE_TIMEOUT = 1.0
# A sweep pass's selectors each scan a partial index until they find this many due rows, so a pass costs in
# proportion to the live rows it walks, not to the fleet's history.
SWEEP_LIMIT = 20
_ATTEMPT_COLUMNS = (
    "export_id", "cell_id", "source_binding_id", "authority_until", "pause_pod_uid", "captured_at",
    "staging_namespace_uid", "staging_claim_uid", "staging_volume_uid", "staging_provider",
    "staging_csi_volume_handle", "staging_physical_uuid", "upload_pod_uid", "upload_id", "pack_pod_uid",
    "sealed_bytes", "sealed_sha256", "sealed_parts", "version_id", "completed_at", "verified_at", "link_url",
    "link_expires_at", "ended_at", "remote_removed_at",
)
_RETURNING = "RETURNING " + ", ".join(_ATTEMPT_COLUMNS)
_TARGET = f"""
    SELECT export.cell_id AS export_cell_id, export.recipient, export.requested_state, export.observed_state,
           export.operation_grant, cell.desired_state, cell.encrypted_exports_enrolled_at IS NOT NULL AS enrolled,
           {", ".join(f"binding.{column} AS binding_{column}" for column in BINDING_COLUMNS)},
           {", ".join(f"attempt.{column} AS attempt_{column}" for column in _ATTEMPT_COLUMNS)}
    FROM exomem_cloud_exports AS export
    JOIN exomem_cloud_cells AS cell ON cell.cell_id = export.cell_id
    LEFT JOIN exomem_cloud_storage_bindings AS binding
      ON binding.cell_id = export.cell_id AND binding.replacement_binding_id IS NULL
    LEFT JOIN exomem_cloud_export_attempts AS attempt ON attempt.export_id = export.export_id
    WHERE export.export_id = $1
"""
_OPEN = f"""
    INSERT INTO exomem_cloud_export_attempts (
      export_id, cell_id, source_binding_id, authority_until, pause_pod_uid, staging_namespace_uid, staging_claim_uid,
      staging_volume_uid, staging_provider, staging_csi_volume_handle, staging_physical_uuid
    ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
    ON CONFLICT (export_id) DO NOTHING
    {_RETURNING}
"""
_OPEN_ONLY = "AND ended_at IS NULL"
_CAPTURE = f"""
    UPDATE exomem_cloud_export_attempts SET captured_at = COALESCE(captured_at, clock_timestamp())
    WHERE export_id = $1 AND pause_pod_uid = $2 {_OPEN_ONLY}
    {_RETURNING}
"""
_BIND_UPLOAD = f"""
    UPDATE exomem_cloud_export_attempts SET upload_pod_uid = COALESCE(upload_pod_uid, $2)
    WHERE export_id = $1 AND captured_at IS NOT NULL {_OPEN_ONLY}
    {_RETURNING}
"""
_RECORD_UPLOAD = f"""
    UPDATE exomem_cloud_export_attempts SET upload_id = COALESCE(upload_id, $3)
    WHERE export_id = $1 AND upload_pod_uid = $2 {_OPEN_ONLY}
    {_RETURNING}
"""
# The seal needs the upload; the pack Pod binds here, at its first contact.
_RECORD_SEAL = f"""
    UPDATE exomem_cloud_export_attempts SET pack_pod_uid = COALESCE(pack_pod_uid, $2),
      sealed_bytes = COALESCE(sealed_bytes, $3), sealed_sha256 = COALESCE(sealed_sha256, $4),
      sealed_parts = COALESCE(sealed_parts, $5)
    WHERE export_id = $1 AND upload_id IS NOT NULL {_OPEN_ONLY}
    {_RETURNING}
"""
_RECORD_VERSION = f"""
    UPDATE exomem_cloud_export_attempts SET version_id = COALESCE(version_id, $3),
      completed_at = COALESCE(completed_at, clock_timestamp())
    WHERE export_id = $1 AND pack_pod_uid = $2 AND sealed_bytes IS NOT NULL {_OPEN_ONLY}
    {_RETURNING}
"""
# `verified_at IS NULL` makes a repeated `verified` match nothing; the caller then reads the recorded publication.
# Substrate's CHECK allows a link at most the presign maximum past `verified_at`; clipping against the very `at`
# that stamps `verified_at` holds that bound whatever the executor's clock says.
_PUBLISH = f"""
    WITH stamp AS (SELECT clock_timestamp() AS at)
    UPDATE exomem_cloud_export_attempts
    SET verified_at = stamp.at, link_url = $4,
        link_expires_at = LEAST($5::timestamptz, stamp.at + $6::int * interval '1 second')
    FROM stamp
    WHERE export_id = $1 AND pack_pod_uid = $2 AND version_id = $3 AND verified_at IS NULL {_OPEN_ONLY}
    {_RETURNING}
"""
# Only an unpublished attempt ends here: a published version goes on supersession, link expiry or cell deletion.
_END = "UPDATE exomem_cloud_export_attempts SET ended_at = clock_timestamp() WHERE export_id = $1 " \
       "AND verified_at IS NULL AND ended_at IS NULL RETURNING export_id"
# One selector per partial index of the table. The join reads one export row and one cell row per candidate.
_END_UNPUBLISHED = """
    WITH due AS (
      SELECT attempt.export_id
      FROM exomem_cloud_export_attempts AS attempt
      JOIN exomem_cloud_exports AS export ON export.export_id = attempt.export_id
      JOIN exomem_cloud_cells AS cell ON cell.cell_id = attempt.cell_id
      WHERE attempt.ended_at IS NULL AND attempt.verified_at IS NULL
        AND (attempt.authority_until <= clock_timestamp() OR export.requested_state <> 'requested'
             OR export.observed_state IN ('failed', 'expired') OR cell.desired_state = 'deleted')
      ORDER BY attempt.authority_until LIMIT $1
    )
    UPDATE exomem_cloud_export_attempts AS attempt SET ended_at = clock_timestamp()
    FROM due
    WHERE attempt.export_id = due.export_id AND attempt.ended_at IS NULL AND attempt.verified_at IS NULL
    RETURNING attempt.export_id
"""
# A published version outlives cellctl's own failed or expired observation (P-i).
_END_PUBLISHED = """
    WITH due AS (
      SELECT attempt.export_id
      FROM exomem_cloud_export_attempts AS attempt
      JOIN exomem_cloud_exports AS export ON export.export_id = attempt.export_id
      JOIN exomem_cloud_cells AS cell ON cell.cell_id = attempt.cell_id
      WHERE attempt.verified_at IS NOT NULL AND attempt.remote_removed_at IS NULL AND attempt.ended_at IS NULL
        AND (attempt.link_expires_at <= clock_timestamp() OR export.requested_state <> 'requested'
             OR cell.desired_state = 'deleted')
      ORDER BY attempt.link_expires_at LIMIT $1
    )
    UPDATE exomem_cloud_export_attempts AS attempt SET ended_at = clock_timestamp()
    FROM due
    WHERE attempt.export_id = due.export_id AND attempt.ended_at IS NULL
    RETURNING attempt.export_id
"""
_UNREMOVED = """
    SELECT export_id, cell_id FROM exomem_cloud_export_attempts
    WHERE ended_at IS NOT NULL AND remote_removed_at IS NULL AND NOT (export_id = ANY($2::uuid[]))
    ORDER BY ended_at LIMIT $1
"""
_MARK_REMOVED = """
    UPDATE exomem_cloud_export_attempts SET remote_removed_at = clock_timestamp()
    WHERE export_id = ANY($1::uuid[]) AND ended_at IS NOT NULL AND remote_removed_at IS NULL
"""
_UNPURGED = """
    SELECT cell_id FROM exomem_cloud_cells
    WHERE desired_state = 'deleted' AND encrypted_exports_enrolled_at IS NOT NULL
      AND protected_exports_purged_at IS NULL
    ORDER BY cell_id LIMIT $1
"""
_MARK_PURGED = """
    UPDATE exomem_cloud_cells SET protected_exports_purged_at = clock_timestamp()
    WHERE cell_id = ANY($1::text[]) AND desired_state = 'deleted' AND protected_exports_purged_at IS NULL
"""
_OVERDUE = """
    SELECT
      (SELECT count(*) FROM exomem_cloud_export_attempts
       WHERE ended_at IS NOT NULL AND remote_removed_at IS NULL
         AND ended_at < clock_timestamp() - make_interval(secs => $1)) AS attempts,
      (SELECT count(*) FROM exomem_cloud_cells
       WHERE desired_state = 'deleted' AND encrypted_exports_enrolled_at IS NOT NULL
         AND protected_exports_purged_at IS NULL) AS cells
"""
# A database that cannot be reached answers "unavailable"; any other error is a defect and propagates.
_DATABASE_UNREACHABLE = (
    OSError, asyncpg.PostgresConnectionError, asyncpg.CannotConnectNowError, asyncpg.AdminShutdownError,
    asyncpg.CrashShutdownError, asyncpg.TooManyConnectionsError,
)


class ExportStoreUnavailable(Exception):
    """The control database did not answer; the caller's retry may succeed."""


class AttemptRefused(Exception):
    """Substrate's guard refused a write: the grant window closed, the cell was deleted, or the export or its
    source binding moved. A retry cannot change that, so the caller ends the attempt. `reason` is the guard's own
    message, which names no value."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Attempt:
    export_id: UUID
    cell_id: str
    source_binding_id: UUID
    authority_until: datetime
    pause_pod_uid: UUID | None
    captured_at: datetime | None
    staging: VolumeIdentity | None
    upload_pod_uid: UUID | None
    upload_id: str | None
    pack_pod_uid: UUID | None
    sealed_bytes: int | None
    sealed_sha256: str | None
    sealed_parts: int | None
    version_id: str | None
    completed_at: datetime | None
    verified_at: datetime | None
    link_url: str | None
    link_expires_at: datetime | None
    ended_at: datetime | None
    remote_removed_at: datetime | None

    @classmethod
    def from_row(cls, row: Any, prefix: str = "") -> Attempt | None:
        values = {column: row[prefix + column] for column in _ATTEMPT_COLUMNS}
        if values["export_id"] is None:
            return None
        staging = None
        if values["staging_namespace_uid"] is not None:
            # The attempt records the staging chain without a lineage; pack compares the rest of the identity.
            staging = VolumeIdentity(
                values["staging_provider"], values["staging_csi_volume_handle"], values["staging_physical_uuid"], (),
                values["staging_namespace_uid"], values["staging_claim_uid"], values["staging_volume_uid"],
            )
        for column in ("staging_namespace_uid", "staging_claim_uid", "staging_volume_uid", "staging_provider",
                       "staging_csi_volume_handle", "staging_physical_uuid"):
            del values[column]
        return cls(staging=staging, **values)

    @property
    def ended(self) -> bool:
        return self.ended_at is not None

    @property
    def published(self) -> bool:
        return self.verified_at is not None


@dataclass(frozen=True, slots=True)
class ExportTarget:
    """One read of an export, its cell, the cell's current binding and the export's attempt."""

    export_id: UUID
    cell_id: str
    recipient: str | None
    requested_state: str
    observed_state: str | None
    operation_grant: str | None
    cell_state: str
    enrolled: bool
    binding: StorageBinding | None
    attempt: Attempt | None


def same_staging(left: VolumeIdentity, right: VolumeIdentity) -> bool:
    """Whether two reads name one staging volume. The attempt keeps no lineage, so it is not compared."""
    return left[:3] + left[4:] == right[:3] + right[4:]


class ExportStore(Protocol):
    """The route's view of the attempts store (`ExportAttempts`)."""

    async def target(self, export_id: UUID) -> ExportTarget | None: ...
    async def open_attempt(
        self, target: ExportTarget, *, pause_pod_uid: UUID, staging: VolumeIdentity, authority_until: datetime,
    ) -> Attempt | None: ...
    async def record_capture(self, export_id: UUID, pause_pod_uid: UUID) -> Attempt | None: ...
    async def bind_upload(self, export_id: UUID, pod_uid: UUID) -> Attempt | None: ...
    async def record_upload(self, export_id: UUID, pod_uid: UUID, upload_id: str) -> Attempt | None: ...
    async def record_seal(
        self, export_id: UUID, pod_uid: UUID, *, sealed_bytes: int, sealed_sha256: str, sealed_parts: int,
    ) -> Attempt | None: ...
    async def record_version(self, export_id: UUID, pod_uid: UUID, version_id: str) -> Attempt | None: ...
    async def publish(
        self, export_id: UUID, pod_uid: UUID, version_id: str, *, link_url: str, link_expires_at: datetime,
    ) -> Attempt | None: ...
    async def end(self, export_id: UUID) -> bool: ...


class ExportAttempts:
    """Use a pool authenticated as the separate platform executor."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def _fetch(self, statement: str, *arguments: object, timeout: float = _WRITE_TIMEOUT) -> list[asyncpg.Record]:
        try:
            async with bounded_connection(self._pool, timeout) as connection:
                return await connection.fetch(statement, *arguments)
        except _DATABASE_UNREACHABLE:
            raise ExportStoreUnavailable from None

    async def _attempt(self, statement: str, *arguments: object) -> Attempt | None:
        try:
            rows = await self._fetch(statement, *arguments)
        except asyncpg.CheckViolationError as error:  # SQLSTATE 23514: the guard trigger or a CHECK constraint
            raise AttemptRefused(error.constraint_name or error.message) from None
        return Attempt.from_row(rows[0]) if rows else None

    async def target(self, export_id: UUID) -> ExportTarget | None:
        rows = await self._fetch(_TARGET, export_id, timeout=_READ_TIMEOUT)
        if not rows:
            return None
        row = rows[0]
        binding = None
        if row["binding_storage_binding_id"] is not None:
            binding = StorageBinding.from_row({column: row[f"binding_{column}"] for column in BINDING_COLUMNS})
        return ExportTarget(
            export_id, row["export_cell_id"], row["recipient"], row["requested_state"], row["observed_state"],
            row["operation_grant"], row["desired_state"], row["enrolled"], binding,
            Attempt.from_row(row, "attempt_"),
        )

    async def open_attempt(
        self, target: ExportTarget, *, pause_pod_uid: UUID, staging: VolumeIdentity, authority_until: datetime,
    ) -> Attempt | None:
        """Record the pause's admission, or None when the export already has an attempt."""
        assert target.binding is not None
        return await self._attempt(
            _OPEN, target.export_id, target.cell_id, target.binding.storage_binding_id, authority_until,
            pause_pod_uid, staging.namespace_uid, staging.claim_uid, staging.volume_uid, staging.provider,
            staging.csi_volume_handle, staging.physical_uuid,
        )

    async def record_capture(self, export_id: UUID, pause_pod_uid: UUID) -> Attempt | None:
        return await self._attempt(_CAPTURE, export_id, pause_pod_uid)

    async def bind_upload(self, export_id: UUID, pod_uid: UUID) -> Attempt | None:
        return await self._attempt(_BIND_UPLOAD, export_id, pod_uid)

    async def record_upload(self, export_id: UUID, pod_uid: UUID, upload_id: str) -> Attempt | None:
        return await self._attempt(_RECORD_UPLOAD, export_id, pod_uid, upload_id)

    async def record_seal(
        self, export_id: UUID, pod_uid: UUID, *, sealed_bytes: int, sealed_sha256: str, sealed_parts: int,
    ) -> Attempt | None:
        return await self._attempt(_RECORD_SEAL, export_id, pod_uid, sealed_bytes, sealed_sha256, sealed_parts)

    async def record_version(self, export_id: UUID, pod_uid: UUID, version_id: str) -> Attempt | None:
        return await self._attempt(_RECORD_VERSION, export_id, pod_uid, version_id)

    async def publish(
        self, export_id: UUID, pod_uid: UUID, version_id: str, *, link_url: str, link_expires_at: datetime,
    ) -> Attempt | None:
        return await self._attempt(
            _PUBLISH, export_id, pod_uid, version_id, link_url, link_expires_at, PRESIGN_MAX_SECONDS,
        )

    async def end(self, export_id: UUID) -> bool:
        return bool(await self._fetch(_END, export_id))

    async def end_unpublished_due(self) -> int:
        return len(await self._fetch(_END_UNPUBLISHED, SWEEP_LIMIT))

    async def end_published_due(self) -> int:
        return len(await self._fetch(_END_PUBLISHED, SWEEP_LIMIT))

    async def unremoved(self, excluding: Sequence[UUID] = ()) -> list[tuple[UUID, str]]:
        """Ended attempts whose objects are still to remove, oldest first and not in `excluding`."""
        return [(row["export_id"], row["cell_id"]) for row in await self._fetch(_UNREMOVED, SWEEP_LIMIT, list(excluding))]

    async def mark_removed(self, export_ids: Sequence[UUID]) -> None:
        await self._fetch(_MARK_REMOVED, list(export_ids))

    async def unpurged_cells(self) -> list[str]:
        return [row["cell_id"] for row in await self._fetch(_UNPURGED, SWEEP_LIMIT)]

    async def mark_purged(self, cell_ids: Sequence[str]) -> None:
        await self._fetch(_MARK_PURGED, list(cell_ids))

    async def overdue(self, grace_seconds: float) -> tuple[int, int]:
        """Attempts ended longer than the grace ago and not removed, and deleted cells not purged."""
        row = (await self._fetch(_OVERDUE, grace_seconds, timeout=_READ_TIMEOUT))[0]
        return row["attempts"], row["cells"]
