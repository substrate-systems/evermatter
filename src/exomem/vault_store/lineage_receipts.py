"""Durable completion proofs for the graph work that sensitivity lineage depends on."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from sqlite3 import Connection

from . import derivation

Receipt = tuple[str, int]
_TRANSFERS = """WITH transfers AS (
    SELECT value->>'$[0][0]' AS path, value->>'$[0][1]' AS revision,
           value->>'$[1][0]' AS successor_path, value->>'$[1][1]' AS successor_revision
    FROM json_each(?)
) """


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS lineage_receipts (
        path TEXT NOT NULL,
        revision INTEGER NOT NULL,
        local_done INTEGER NOT NULL DEFAULT 0 CHECK (local_done IN (0, 1)),
        complete INTEGER NOT NULL DEFAULT 0 CHECK (complete IN (0, 1)),
        notify INTEGER NOT NULL DEFAULT 0 CHECK (notify IN (0, 1)),
        remaining INTEGER NOT NULL DEFAULT 0 CHECK (remaining >= 0),
        PRIMARY KEY (path, revision)
    ) STRICT, WITHOUT ROWID""")
    tx.execute("""CREATE TABLE IF NOT EXISTS lineage_coverage (
        path TEXT NOT NULL,
        revision INTEGER NOT NULL,
        successor_path TEXT NOT NULL,
        successor_revision INTEGER NOT NULL,
        CHECK (path != successor_path OR revision != successor_revision),
        PRIMARY KEY (path, revision, successor_path, successor_revision),
        FOREIGN KEY (path, revision) REFERENCES lineage_receipts(path, revision),
        FOREIGN KEY (successor_path, successor_revision) REFERENCES lineage_receipts(path, revision)
    ) STRICT, WITHOUT ROWID""")
    tx.execute("""CREATE INDEX IF NOT EXISTS lineage_coverage_successor
        ON lineage_coverage(successor_path, successor_revision, path, revision)""")
    tx.execute("""CREATE INDEX IF NOT EXISTS lineage_receipt_ready
        ON lineage_receipts(revision, path) WHERE local_done = 1 AND remaining = 0 AND complete = 0""")
    tx.execute("""CREATE INDEX IF NOT EXISTS lineage_receipt_notify
        ON lineage_receipts(revision, path) WHERE notify = 1""")


def track(tx: Connection, receipts: Sequence[Receipt]) -> None:
    """Register the exact work that the graph owns. Missing queue rows never call this."""
    tx.execute(
        "INSERT INTO lineage_receipts(path, revision) "
        "SELECT value->>0, value->>1 FROM json_each(?) WHERE 1 ON CONFLICT DO NOTHING",
        (json.dumps(receipts),),
    )


def installed(conn: Connection) -> bool:
    """Older owner schemas have no sensitivity receipts."""
    return conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'lineage_receipts'",
    ).fetchone() is not None


def tracked(conn: Connection, receipts: Sequence[Receipt]) -> set[Receipt]:
    """Find live work named by a lineage intent or already carrying its coverage."""
    if not installed(conn):
        return set()
    return {(path, revision) for path, revision in conn.execute(
        "SELECT proof.path, proof.revision FROM json_each(?) AS wanted "
        "CROSS JOIN lineage_receipts AS proof ON proof.path = wanted.value->>0 "
        "AND proof.revision = wanted.value->>1 WHERE proof.local_done = 0",
        (json.dumps(receipts),),
    )}


def adopt_queue_work(tx: Connection, receipts: Sequence[Receipt]) -> None:
    """Track the exact graph work before the worker processes or supersedes it."""
    from . import lineage_pending

    required = lineage_pending.required_queue_work(tx, receipts)
    if required:
        track(tx, required)


def replace_queued(tx: Connection, paths: Sequence[str], revision: int) -> None:
    """Transfer the tracked queue work before the canonical write replaces its intents."""
    if not installed(tx):
        return
    queued = [(path, seen) for path, seen in tx.execute(
        "SELECT q.path, q.revision FROM json_each(?) AS wanted "
        "CROSS JOIN store_derivation_queue AS q ON q.path = wanted.value "
        "WHERE q.revision < ?",
        (json.dumps(paths), revision),
    )]
    if not queued:
        return
    adopt_queue_work(tx, queued)
    original = sorted(tracked(tx, queued))
    if original:
        successors = [(path, revision) for path, _ in original]
        track(tx, successors)
        cover(tx, list(zip(original, successors, strict=True)))
        finish_local(tx, original)


def cover(tx: Connection, transfers: Sequence[tuple[Receipt, Receipt]]) -> None:
    """Record explicit transfers before the graph retires the original work."""
    packed = json.dumps(transfers)
    invalid = tx.execute(
        _TRANSFERS + "SELECT 1 FROM transfers AS move "
        "LEFT JOIN lineage_receipts AS origin USING (path, revision) "
        "LEFT JOIN lineage_receipts AS successor ON successor.path = move.successor_path "
        "AND successor.revision = move.successor_revision "
        "WHERE origin.local_done IS NOT 0 OR successor.path IS NULL LIMIT 1",
        (packed,),
    ).fetchone()
    if invalid is not None:
        raise ValueError("Only unfinished tracked work can transfer to another tracked receipt.")
    # A successor that already has a durable completion proof adds no unfinished coverage.
    inserted = tx.execute(
        _TRANSFERS + "INSERT INTO lineage_coverage "
        "SELECT move.path, move.revision, move.successor_path, move.successor_revision FROM transfers AS move "
        "JOIN lineage_receipts AS successor ON successor.path = move.successor_path "
        "AND successor.revision = move.successor_revision WHERE successor.complete = 0 "
        "ON CONFLICT DO NOTHING RETURNING path, revision",
        (packed,),
    )
    added = [(path, rev, count) for (path, rev), count in Counter(map(tuple, inserted)).items()]
    tx.execute(
        "UPDATE lineage_receipts AS receipt SET remaining = remaining + (change.value->>2) "
        "FROM json_each(?) AS change WHERE receipt.path = change.value->>0 "
        "AND receipt.revision = change.value->>1",
        (json.dumps(added),),
    )


def finish_local(tx: Connection, receipts: Sequence[Receipt]) -> None:
    """In the graph publication transaction, close the work this exact receipt still owns."""
    tx.execute(
        "UPDATE lineage_receipts SET local_done = 1 WHERE (path, revision) IN "
        "(SELECT value->>0, value->>1 FROM json_each(?))",
        (json.dumps(receipts),),
    )


def complete(conn: Connection, receipts: Sequence[Receipt]) -> bool:
    """Require a durable proof for each exact receipt, including its transferred work."""
    return conn.execute(
        "SELECT NOT EXISTS (SELECT 1 FROM json_each(?) AS wanted "
        "LEFT JOIN lineage_receipts AS proof "
        "ON proof.path = wanted.value->>0 AND proof.revision = wanted.value->>1 "
        "WHERE proof.complete IS NOT 1)",
        (json.dumps(receipts),),
    ).fetchone()[0] == 1


def due(conn: Connection) -> bool:
    """Work whose proof can advance, even when no graph intent remains queued."""
    return installed(conn) and conn.execute(
        "SELECT EXISTS(SELECT 1 FROM lineage_receipts WHERE local_done = 1 AND remaining = 0 AND complete = 0) "
        "OR EXISTS(SELECT 1 FROM lineage_receipts WHERE notify = 1)",
    ).fetchone()[0] == 1


def settle(tx: Connection) -> bool:
    """Advance one bounded proof slice. A restart resumes from durable rows and flags."""
    # A busy successor cannot take the entire slice away from independent ready receipts.
    ready_limit = max(1, derivation.BATCH_PAGES // 2)
    ready = tx.execute(
        "UPDATE lineage_receipts AS proof SET complete = 1, notify = EXISTS ("
        "SELECT 1 FROM lineage_coverage WHERE successor_path = proof.path AND successor_revision = proof.revision) "
        "WHERE (path, revision) IN (SELECT path, revision FROM lineage_receipts "
        "WHERE local_done = 1 AND remaining = 0 AND complete = 0 ORDER BY revision, path LIMIT ?)",
        (ready_limit,),
    ).rowcount
    link_limit = derivation.BATCH_PAGES - ready
    if link_limit == 0:
        return True
    successor = tx.execute(
        "SELECT path, revision FROM lineage_receipts WHERE notify = 1 ORDER BY revision, path LIMIT 1"
    ).fetchone()
    if successor is None:
        return ready > 0
    links = tx.execute(
        "DELETE FROM lineage_coverage WHERE (path, revision, successor_path, successor_revision) IN ("
        "SELECT path, revision, successor_path, successor_revision FROM lineage_coverage "
        "WHERE successor_path = ? AND successor_revision = ? ORDER BY path, revision LIMIT ?) "
        "RETURNING path, revision",
        (*successor, link_limit),
    ).fetchall()
    tx.execute(
        "UPDATE lineage_receipts SET remaining = remaining - 1 WHERE (path, revision) IN "
        "(SELECT value->>0, value->>1 FROM json_each(?))",
        (json.dumps(links),),
    )
    tx.execute(
        "UPDATE lineage_receipts SET notify = 0 WHERE path = ?1 AND revision = ?2 AND NOT EXISTS ("
        "SELECT 1 FROM lineage_coverage WHERE successor_path = ?1 AND successor_revision = ?2)",
        successor,
    )
    return True
