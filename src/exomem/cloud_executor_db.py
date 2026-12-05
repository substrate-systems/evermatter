"""Deadline-bounded pool use for the platform executor's database role (contain-cloud-controller-compromise D4).

Every acquire, query and release shares one deadline, so a stalled connection cannot hold a request past its
latency budget. A timeout or a cancel terminates the connection instead of waiting for a rollback.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg

# Backstops under the bounded helpers: a stalled statement ends on the server, and a dead peer ends on keepalive.
_STATEMENT_TIMEOUT_MS = 2000
_COMMAND_TIMEOUT = 3.0
_POOL_SETTINGS = {
    "tcp_keepalives_idle": "30",
    "tcp_keepalives_interval": "10",
    "tcp_keepalives_count": "3",
    "statement_timeout": str(_STATEMENT_TIMEOUT_MS),
}


async def executor_pool(dsn: str) -> asyncpg.Pool:
    """The executor's small pool. Every use goes through the bounded helpers below."""
    return await asyncpg.create_pool(
        dsn, min_size=1, max_size=4, timeout=5.0, command_timeout=_COMMAND_TIMEOUT, server_settings=_POOL_SETTINGS,
    )


@asynccontextmanager
async def bounded_connection(pool: asyncpg.Pool, timeout: float) -> AsyncIterator[asyncpg.Connection]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    connection = None
    try:
        async with asyncio.timeout_at(deadline):
            connection = await pool.acquire(timeout=timeout)
            yield connection
    except (asyncio.CancelledError, TimeoutError):
        if connection is not None:
            # A stalled connection can also stall cancellation and rollback.
            connection.terminate()
        raise
    finally:
        if connection is not None:
            # asyncpg shields reset. Give reset the remaining budget without racing the outer timer.
            await pool.release(connection, timeout=max(0.0, deadline - loop.time()))


@asynccontextmanager
async def bounded_transaction(pool: asyncpg.Pool, timeout: float) -> AsyncIterator[asyncpg.Connection]:
    """One transaction inside the same deadline. A timeout or cancel drops the connection without a rollback wait."""
    async with bounded_connection(pool, timeout) as connection:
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
