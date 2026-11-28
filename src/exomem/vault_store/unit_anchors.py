"""Owner state for deferred unit anchors and replaced unit references."""

from __future__ import annotations

import hashlib
import json
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from sqlite3 import Connection
from threading import Lock

from .. import metrics, semantic_units
from ..governance import background_principal
from ..governance.principal import RequestPrincipal
from . import mode

# This mailbox size is the bounded hand-off in the anchor request contract.
HANDOFF_LIMIT = 256
BATCH_LIMIT = 32


@dataclass(frozen=True, slots=True)
class AnchorRequest:
    unit_ref: str
    principal: RequestPrincipal
    requested_at: float
    expires_at: float | None


class AnchorInbox:
    """The store thread's bounded mailbox. Keep a batch here until it commits."""

    def __init__(self) -> None:
        self._requests: deque[AnchorRequest] = deque()
        self._lock = Lock()
        self._closed = False

    def offer(self, requests: tuple[AnchorRequest, ...]) -> int:
        with self._lock:
            if self._closed:
                return len(requests)
            room = HANDOFF_LIMIT - len(self._requests)
            self._requests.extend(requests[:room])
            return max(0, len(requests) - room)

    def pending(self) -> bool:
        with self._lock:
            return bool(self._requests)

    def batch(self, limit: int) -> tuple[AnchorRequest, ...]:
        with self._lock:
            return tuple(islice(self._requests, limit))

    def committed(self, count: int) -> None:
        with self._lock:
            for _ in range(count):
                self._requests.popleft()

    def close(self) -> int:
        with self._lock:
            self._closed = True
            dropped = len(self._requests)
            self._requests.clear()
            return dropped


def record_dropped(count: int) -> None:
    if count:
        metrics.inc_counter("exomem_unit_anchor_handoffs_dropped_total", value=count)


def hand_off(
    root: Path, references: Iterable[str], principal: RequestPrincipal, *, expires_after: float | None = None,
) -> None:
    """Offer saved fingerprint references without starting a worker or waiting for the store."""
    refs: tuple[str, ...] = ()
    try:
        refs = tuple(dict.fromkeys(
            ref for ref in references if isinstance(ref, str) and semantic_units.fingerprint_bound_parent(ref)
        ))
        if not refs or not mode.store_mode_for_reads(root):
            return
        from ..collection_store import runtime

        now = time.time()
        expires = now + expires_after if expires_after is not None else None
        requests = tuple(AnchorRequest(ref, principal, now, expires) for ref in refs)
        dropped = runtime.offer_unit_anchors(root, requests)
    except Exception:  # noqa: BLE001 - the saved reference is valid even when an anchor cannot be queued
        dropped = len(refs)
    record_dropped(dropped)


def persist(inbox: AnchorInbox, writer) -> bool:
    """Retain one batch in the owner store before releasing its mailbox slots."""
    if not (requests := inbox.batch(BATCH_LIMIT)):
        return False
    if not writer.connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE name = 'store_unit_anchor_requests'",
    ).fetchone():
        return False
    rows = []
    for request in requests:
        bound = background_principal.record(request.principal)
        bound["resolved"] = request.principal.resolved
        principal_json = json.dumps(bound, sort_keys=True, separators=(",", ":"))
        principal_key = hashlib.sha256(principal_json.encode()).hexdigest()
        rows.append((request.unit_ref, principal_key, principal_json,
                     request.requested_at, request.requested_at, request.expires_at))
    with writer.handle.transaction() as tx:
        tx.executemany("""
            INSERT INTO store_unit_anchor_requests (
                unit_ref, principal_key, principal_json, requested_at, next_attempt_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(unit_ref, principal_key) DO UPDATE SET expires_at =
                CASE WHEN expires_at IS NULL OR excluded.expires_at IS NULL THEN NULL
                ELSE max(expires_at, excluded.expires_at) END
        """, rows)
    inbox.committed(len(requests))
    return True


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
