"""The names of a connection's trusted system views.

OpenSpec join-page-visibility-in-the-store, D9. A trusted view reads a protected table of the vault store whole,
for governance kernel reads, background builders, writers with their existence and integrity checks, and reads of
paths that the caller names; no request's visibility cuts them. Only this module hands out their names, through
`name` and `source`, so a grep for `trusted_views.`, `_trusted(` and the wrappers of `source` (`trusted_source(` for
the graph readers, `unit_source(` and `edge_source(` for the unit readers, `lexical_source(` for the lexical
catalogue) lists every reader that bypasses the governed page views. A trusted read that serves a caller returns paths
for the terminal postfilter to decide, so a reader that counts pages for a caller filters each row before it counts. A
name is random for each connection, and the store guard (`vault_store.store_guard`) lets a read of a protected table
pass only through the connection's inner view or one of these.
"""

from __future__ import annotations

import sqlite3


class TrustedViewMissing(RuntimeError):
    """The connection has no trusted view over the table."""


def name(conn: sqlite3.Connection, table: str) -> str:
    """The connection's trusted view over `table`, for a statement that reads it whole."""
    slot = getattr(conn, "governed_slot", None)
    view = None if slot is None else slot.trusted.get(table)
    if view is None:
        raise TrustedViewMissing(f"this connection has no trusted view over {table}")
    return view


def source(conn: sqlite3.Connection, table: str) -> str:
    """The connection's trusted view over `table`, or `table` itself on a connection with no governed views.

    A head reader and a write connection carry no views and no guard, so they read the table directly.
    """
    slot = getattr(conn, "governed_slot", None)
    if slot is not None:
        return name(conn, table)
    from ..vault_store.governed_views import UNGUARDED_SOURCES

    return UNGUARDED_SOURCES.get(table, table)
