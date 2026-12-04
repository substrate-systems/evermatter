"""Publish a serving reply key only against an independently verified mount."""

from __future__ import annotations

from uuid import UUID

import asyncpg

from .cloud_executor_db import bounded_connection

_REGISTRATION_WRITE_TIMEOUT = 1.0
_REGISTER_KEY = """
    UPDATE exomem_cloud_cells
    SET import_serving_registration_id = COALESCE(import_serving_registration_id, gen_random_uuid()),
        import_serving_reply_key = $4,
        import_serving_reply_until = GREATEST(import_serving_reply_until, to_timestamp($5::double precision))
    WHERE cell_id = $1 AND import_serving_pod_uid = $2 AND import_storage_binding_id = $3
      AND (import_serving_reply_key IS NULL OR import_serving_reply_key = $4)
      AND to_timestamp($5::double precision) > clock_timestamp()
    RETURNING import_serving_pod_uid::text AS pod_uid,
              import_storage_binding_id::text AS storage_binding_id,
              import_serving_registration_id::text AS registration_id,
              EXTRACT(EPOCH FROM import_serving_reply_until)::bigint AS expires_at
"""


async def register_serving_reply_key(
    pool: asyncpg.Pool,
    *,
    cell_id: str,
    pod_uid: UUID,
    storage_binding_id: UUID,
    public_key: bytes,
    expires_at: int,
) -> dict | None:
    """Keep the registered key stable for the current Pod and its verified storage."""
    try:
        async with bounded_connection(pool, _REGISTRATION_WRITE_TIMEOUT) as connection:
            row = await connection.fetchrow(_REGISTER_KEY, cell_id, pod_uid, storage_binding_id, public_key, expires_at)
    except (
        OSError, asyncpg.PostgresConnectionError, asyncpg.CannotConnectNowError, asyncpg.AdminShutdownError,
        asyncpg.CrashShutdownError, asyncpg.TooManyConnectionsError,
    ):
        return None
    return dict(row) if row is not None else None
