"""Record a serving Pod's reply key against the cell's protected binding (contain-cloud-controller-compromise D4).

The executor's database role writes the registration. Every write names the Pod, registration and binding that the
executor read first, so a Pod that Kubernetes has replaced cannot overwrite its replacement: its write finds the row
changed and matches nothing.
"""

from __future__ import annotations

import ipaddress
from uuid import UUID

import asyncpg

from .cloud_binding_store import BINDING_COLUMNS, StorageBinding
from .cloud_executor_db import bounded_connection
from .cloud_import_registration import ImportRegistrationTarget, RegistrationUnavailable

_READ_TIMEOUT = 0.5
_REGISTRATION_WRITE_TIMEOUT = 1.0
_BINDING_SELECT = ", ".join(f"binding.{column}" for column in BINDING_COLUMNS)
# The executor's role has no SELECT on `import_serving_pod_ip`, so no statement here may read or return it.
_TARGET = f"""
    SELECT cell.import_serving_pod_uid, cell.import_serving_registration_id, cell.import_serving_reply_key,
           {_BINDING_SELECT}
    FROM exomem_cloud_cells AS cell
    JOIN exomem_cloud_storage_bindings AS binding
      ON binding.storage_binding_id = cell.import_storage_binding_id AND binding.cell_id = cell.cell_id
    WHERE cell.cell_id = $1
"""
_RECEIPT = """
    RETURNING import_serving_pod_uid::text AS pod_uid,
              import_storage_binding_id::text AS storage_binding_id,
              import_serving_registration_id::text AS registration_id,
              EXTRACT(EPOCH FROM import_serving_reply_until)::bigint AS expires_at
"""
# Only a different Pod replaces a registration and mints a generation. The same Pod keeps its generation through
# `_RENEW`, so a second key for one Pod cannot install here.
_INSTALL = f"""
    UPDATE exomem_cloud_cells
    SET import_serving_pod_uid = $2,
        import_serving_pod_ip = $3,
        import_serving_registration_id = gen_random_uuid(),
        import_serving_reply_key = $4,
        import_serving_reply_until = to_timestamp($5::double precision)
    WHERE cell_id = $1 AND import_storage_binding_id = $6
      AND import_serving_pod_uid IS NOT DISTINCT FROM $7
      AND import_serving_registration_id IS NOT DISTINCT FROM $8
      AND (import_serving_registration_id IS NULL OR import_serving_pod_uid IS DISTINCT FROM $2)
      AND to_timestamp($5::double precision) > clock_timestamp()
    {_RECEIPT}
"""
# GREATEST keeps a late renewal that carries an older token from moving the expiry back.
_RENEW = f"""
    UPDATE exomem_cloud_cells
    SET import_serving_reply_until = GREATEST(import_serving_reply_until, to_timestamp($6::double precision))
    WHERE cell_id = $1 AND import_storage_binding_id = $2 AND import_serving_pod_uid = $3
      AND import_serving_registration_id = $4 AND import_serving_reply_key = $5
      AND to_timestamp($6::double precision) > clock_timestamp()
    {_RECEIPT}
"""
# A database that cannot be reached answers "unavailable"; any other error is a defect and propagates.
_DATABASE_UNREACHABLE = (
    OSError, asyncpg.PostgresConnectionError, asyncpg.CannotConnectNowError, asyncpg.AdminShutdownError,
    asyncpg.CrashShutdownError, asyncpg.TooManyConnectionsError,
)


class ServingRegistrations:
    """Use a pool authenticated as the separate platform executor."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def target(self, cell_id: str) -> ImportRegistrationTarget | None:
        """The cell's binding and registration in one read, or None without a live binding."""
        try:
            async with bounded_connection(self._pool, _READ_TIMEOUT) as connection:
                row = await connection.fetchrow(_TARGET, cell_id)
        except _DATABASE_UNREACHABLE:
            raise RegistrationUnavailable from None
        if row is None:
            return None
        binding = StorageBinding.from_row({column: row[column] for column in BINDING_COLUMNS})
        if binding.superseded:
            return None
        return ImportRegistrationTarget(
            cell_id, binding, row["import_serving_pod_uid"], row["import_serving_registration_id"],
            row["import_serving_reply_key"],
        )

    async def install(
        self, target: ImportRegistrationTarget, *, pod_uid: UUID,
        pod_ip: ipaddress.IPv4Address | ipaddress.IPv6Address, key: bytes, expires_at: int,
    ) -> dict | None:
        return await self._write(
            _INSTALL, target.cell_id, pod_uid, pod_ip, key, expires_at, target.binding.storage_binding_id,
            target.pod_uid, target.registration_id,
        )

    async def renew(self, target: ImportRegistrationTarget, *, key: bytes, expires_at: int) -> dict | None:
        return await self._write(
            _RENEW, target.cell_id, target.binding.storage_binding_id, target.pod_uid, target.registration_id, key,
            expires_at,
        )

    async def _write(self, statement: str, *arguments: object) -> dict | None:
        try:
            async with bounded_connection(self._pool, _REGISTRATION_WRITE_TIMEOUT) as connection:
                row = await connection.fetchrow(statement, *arguments)
        except _DATABASE_UNREACHABLE:
            raise RegistrationUnavailable from None
        return dict(row) if row is not None else None
