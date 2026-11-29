"""Publish and read sensitivity classes under the same pinned lineage proof."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from sqlite3 import Connection

from . import derivation, lineage_pending

# A null revision asserts that the path has no canonical page in the computation's snapshot.
Version = tuple[str, int | None]
Subject = tuple[str, str]  # canonical path and stable identity


@dataclass(frozen=True, slots=True)
class Classes:
    effective: frozenset[str]
    inherited: frozenset[str]


@dataclass(frozen=True, slots=True)
class Result:
    identity: str
    version: Version
    classes: Classes | None  # no class proof for an unresolved or retired page


@dataclass(frozen=True, slots=True)
class Current:
    classes: Classes
    generation: int


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS page_sensitivity (
        path TEXT PRIMARY KEY,
        identity TEXT NOT NULL UNIQUE,
        effective TEXT CHECK (json_type(effective) = 'array'),
        inherited TEXT CHECK (json_type(inherited) = 'array'),
        generation INTEGER NOT NULL CHECK (generation >= 0),
        CHECK ((effective IS NULL) = (inherited IS NULL))
    ) STRICT, WITHOUT ROWID""")


def _versions_match(tx: Connection, versions: Sequence[Version]) -> bool:
    return tx.execute(
        "SELECT NOT EXISTS (SELECT 1 FROM json_each(?) AS wanted "
        "LEFT JOIN store_pages AS actual INDEXED BY store_pages_meta ON actual.path = wanted.value->>0 "
        "WHERE actual.revision IS NOT (wanted.value->>1))",
        (json.dumps(versions),),
    ).fetchone()[0] == 1


def publish(
    tx: Connection, *, intent: int, snapshot: int, results: Sequence[Result], inputs: Sequence[Version],
) -> bool:
    """Publish a derivation batch and its proof, or leave every member pending on a mismatch.

    The derivation owner supplies the exact versions it used to compute the classes. The
    canonical snapshot generation also binds the authorized edges used for that computation.
    """
    if not tx.in_transaction:
        raise ValueError("Sensitivity publication requires the derivation writer's transaction.")
    identities = [result.identity for result in results]
    paths = [result.version[0] for result in results]
    if len(results) > derivation.BATCH_PAGES or len(set(identities)) != len(results) or len(set(paths)) != len(results):
        raise ValueError("A sensitivity batch needs distinct outputs within the store's page limit.")
    if any(result.classes is not None and result.version[1] is None for result in results):
        raise ValueError("A retired page cannot carry classes.")
    if not lineage_pending.ready_to_publish(tx, intent, snapshot, identities):
        return False
    if not _versions_match(tx, [*inputs, *(result.version for result in results)]):
        return False
    _replace(tx, snapshot, results)
    lineage_pending.retire_published(tx, intent, identities)
    return True


def _replace(tx: Connection, snapshot: int, results: Sequence[Result]) -> None:
    previous = {identity: (effective, generation) for identity, effective, generation in tx.execute(
        "SELECT held.identity, held.effective, held.generation FROM json_each(?) AS wanted "
        "CROSS JOIN page_sensitivity AS held ON held.identity = wanted.value",
        (json.dumps([result.identity for result in results]),),
    )}
    written = []
    for result in results:
        if result.version[1] is None:
            continue
        effective = json.dumps(sorted(result.classes.effective)) if result.classes is not None else None
        inherited = json.dumps(sorted(result.classes.inherited)) if result.classes is not None else None
        old = previous.get(result.identity)
        generation = old[1] if old is not None and old[0] == effective else snapshot
        written.append((result.version[0], result.identity, effective, inherited, generation))
    # Clear replaced names first so a batch can swap two paths while keeping each identity's generation.
    tx.execute(
        "DELETE FROM page_sensitivity WHERE path IN (SELECT value FROM json_each(?))",
        (json.dumps([path for path, *_ in written]),),
    )
    tx.execute(
        "DELETE FROM page_sensitivity WHERE (path, identity) IN (SELECT value->>0, value->>1 FROM json_each(?))",
        (json.dumps([(result.version[0], result.identity) for result in results if result.version[1] is None]),),
    )
    tx.execute(
        "INSERT INTO page_sensitivity(path, identity, effective, inherited, generation) "
        "SELECT value->>0, value->>1, value->>2, value->>3, value->>4 FROM json_each(?) WHERE 1 "
        "ON CONFLICT(identity) DO UPDATE SET path = excluded.path, effective = excluded.effective, "
        "inherited = excluded.inherited, generation = excluded.generation",
        (json.dumps(written),),
    )


def current(conn: Connection, subjects: Sequence[Subject]) -> dict[Subject, Current]:
    """Return proven subjects. A missing result means unresolved, even for an unclassified page."""
    if not conn.in_transaction:
        raise ValueError("Sensitivity reads require a pinned store snapshot.")
    pending = lineage_pending.pending_members(conn, [identity for _, identity in subjects])
    rows = conn.execute(
        "SELECT held.path, held.identity, held.effective, held.inherited, held.generation FROM json_each(?) AS wanted "
        "CROSS JOIN page_sensitivity AS held ON held.path = wanted.value->>0 AND held.identity = wanted.value->>1 "
        "WHERE held.effective IS NOT NULL AND EXISTS (SELECT 1 FROM lineage_head WHERE singleton = 1)",
        (json.dumps([(path, identity) for path, identity in subjects if identity not in pending]),),
    )
    return {(path, identity): Current(Classes(frozenset(json.loads(effective)), frozenset(json.loads(inherited))), gen)
            for path, identity, effective, inherited, gen in rows}
