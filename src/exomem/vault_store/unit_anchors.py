"""Owner state for deferred unit anchors and replaced unit references."""

from __future__ import annotations

from sqlite3 import Connection


def create_schema(conn: Connection) -> None:
    """Create the state in store mode without changing the collection schema."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS store_unit_anchor_requests (
            unit_ref TEXT NOT NULL,
            principal_key TEXT NOT NULL,
            principal_json TEXT NOT NULL,
            requested_at REAL NOT NULL,
            next_attempt_at REAL NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            expires_at REAL,
            PRIMARY KEY (unit_ref, principal_key)
        ) STRICT
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS store_unit_anchor_requests_due
        ON store_unit_anchor_requests(next_attempt_at, requested_at, unit_ref, principal_key)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS store_unit_aliases (
            old_ref TEXT PRIMARY KEY NOT NULL,
            unit_id TEXT NOT NULL REFERENCES store_unit_ids(id) DEFERRABLE INITIALLY DEFERRED
        ) STRICT
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS store_unit_aliases_by_unit
        ON store_unit_aliases(unit_id)
    """)
