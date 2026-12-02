"""Retain the private Source lifetime and class floor of an authorized Records binding."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from sqlite3 import Connection
from typing import TYPE_CHECKING

from . import page_sensitivity

if TYPE_CHECKING:
    from ..collection_store.version_sources import Binding, EffectInput


TABLE = "row_sensitivity_sources"
FLOOR_TABLE = "row_sensitivity_floor"
_Resolved = tuple[str, str, int, str]  # stable lifetime, path, page revision, guarded hash
_Owner = tuple[int, str]  # effect ordinal and canonical Source ref
RowVersion = tuple[int, int]


@dataclass(frozen=True, slots=True)
class Current:
    classes: frozenset[str]
    sources: frozenset[page_sensitivity.SourceProof]


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS row_sensitivity_sources (
        row_id INTEGER NOT NULL,
        row_version INTEGER NOT NULL,
        source_ref TEXT NOT NULL,
        source_identity TEXT NOT NULL,
        source_revision INTEGER NOT NULL,
        floor TEXT NOT NULL CHECK (json_type(floor) = 'array'),
        PRIMARY KEY (row_id, row_version, source_ref),
        FOREIGN KEY (row_id, row_version, source_ref)
            REFERENCES version_source_bindings(row_id, row_version, canonical_ref)
    ) STRICT, WITHOUT ROWID""")
    tx.execute("""CREATE INDEX IF NOT EXISTS row_sensitivity_sources_by_identity
        ON row_sensitivity_sources(source_identity, row_id, row_version)""")
    tx.execute("""CREATE TABLE IF NOT EXISTS row_sensitivity_floor (
        row_id INTEGER NOT NULL,
        row_version INTEGER NOT NULL,
        classes TEXT NOT NULL CHECK (json_type(classes) = 'array'),
        complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
        PRIMARY KEY (row_id, row_version),
        FOREIGN KEY (row_id, row_version) REFERENCES version_identity(row_id, row_version)
    ) STRICT, WITHOUT ROWID""")


def capture(
    tx: Connection, inputs: Sequence[EffectInput], bindings: Sequence[Binding], transition: str,
) -> dict[_Owner, tuple[str, int, str]]:
    """Capture only the current row's exact authorized Sources, with their proven class floors.

    A legacy or incomplete claim gains no binding from a current title, ref lookup or replacement page.
    """
    wanted = {(binding.effect_ordinal, binding.canonical_ref) for binding in bindings
              if binding.creation_transition == transition}
    candidates: dict[_Owner, _Resolved | None] = {}
    for ordinal, item in enumerate(inputs):
        for source in item.resolved_current:
            # Only a store page carries a class proof; a preserved original's bound guard names no page.
            stamp = source.lifetime
            sha256 = getattr(source.guard, "expected_content_hash", None)
            if (source.canonical_ref is None or stamp is None or stamp.path != source.path
                    or getattr(source.guard, "leaf_policy", None) != "store" or sha256 is None):
                continue
            owner = ordinal, source.canonical_ref
            if owner in wanted:
                resolved = stamp.identity, source.path, stamp.revision, sha256
                if candidates.setdefault(owner, resolved) != resolved:
                    candidates[owner] = None
    # A Source an edit keeps from the version it replaces keeps that version's proof: same lifetime, same floor.
    kept = [[ordinal, item.before_row_id, item.before_version, ref] for ordinal, item in enumerate(inputs)
            if item.before_row_id is not None for ref in item.kept
            if (ordinal, ref) in wanted and (ordinal, ref) not in candidates]
    if not (candidates or kept) or tx.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (TABLE,),
    ).fetchone() is None:
        return {}
    captured: dict[_Owner, tuple[str, int, str]] = {
        (ordinal, ref): (identity, revision, floor) for ordinal, ref, identity, revision, floor in tx.execute(
            "SELECT k.value->>0, k.value->>3, s.source_identity, s.source_revision, s.floor FROM json_each(?) AS k "
            "CROSS JOIN row_sensitivity_sources AS s ON s.row_id = k.value->>1 AND s.row_version = k.value->>2 "
            "AND s.source_ref = k.value->>3", (json.dumps(kept),))} if kept else {}
    if not candidates:
        return captured

    current = {
        (identity, path, revision, sha256) for identity, path, revision, sha256 in tx.execute(
            "SELECT live.identity, live.path, page.revision, page.sha256 FROM json_each(?) AS wanted "
            "CROSS JOIN store_page_lifetimes AS live "
            "ON live.identity = wanted.value->>0 AND live.path = wanted.value->>1 "
            "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta "
            "ON page.path = live.path AND page.revision = wanted.value->>2 AND page.sha256 = wanted.value->>3",
            (json.dumps(list({resolved for resolved in candidates.values() if resolved is not None})),),
        )
    }
    proofs = page_sensitivity.current(tx, list({(path, identity) for identity, path, _, _ in current}))
    for owner, resolved in candidates.items():
        if resolved is None or resolved not in current:
            continue
        identity, path, revision, _ = resolved
        if (proof := proofs.get((path, identity))) is not None:
            captured[owner] = (identity, revision, json.dumps(sorted(proof.classes.effective)))
    return captured


def persist(
    execute: Callable, bindings: Sequence[Binding], row_ids: Mapping[str, int],
    captured: Mapping[_Owner, tuple[str, int, str]], transition: str,
) -> None:
    """Write the floor only beside the immutable Source binding it was checked against."""
    packed = [(row_ids[binding.item_key], binding.row_version, binding.canonical_ref, *stamp)
              for binding in bindings if binding.creation_transition == transition
              and (stamp := captured.get((binding.effect_ordinal, binding.canonical_ref))) is not None]
    if packed:
        execute(
            "INSERT INTO row_sensitivity_sources(row_id, row_version, source_ref, source_identity, source_revision, floor) "
            "SELECT value->>0, value->>1, value->>2, value->>3, value->>4, value->>5 FROM json_each(?)",
            (json.dumps(packed),),
        )


def carry_floor(tx: Connection, execute: Callable, txn_id: int) -> None:
    """Keep the preceding version's classes and add classes proved for the new version.

    An edit keeps every class the row held at the edit, including classes its sources gained before
    it. An edit without `sources` binds the preceding version's sources again, so a class they gain
    later reaches the new version through `current`. A preceding version whose classes cannot be
    proven now leaves the new version unproven too, except that a source without a current proof
    (one being derived again, say) does not when the new version binds it again: `current` checks
    that source's live proof whenever the row is read.
    """
    if tx.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (FLOOR_TABLE,)).fetchone() is None:
        return
    before = [(row_id, version) for row_id, version in tx.execute(
        "SELECT row_id, version_before FROM audit_effects WHERE txn_id = ? AND version_before IS NOT NULL "
        "AND version_after IS NOT NULL AND version_after IS NOT version_before", (txn_id,))]
    carried = [[row_id, version, sorted(classes)] for (row_id, version), classes in _carried(tx, txn_id, before).items()]
    execute(
        "WITH written AS ("
        "SELECT row_id, version_before, version_after, dependency_current_complete FROM audit_effects "
        "WHERE txn_id = ? AND version_after IS NOT NULL AND version_after IS NOT version_before"
        "), carried AS ("
        "SELECT value->>0 AS row_id, value->>1 AS row_version, value->2 AS classes FROM json_each(?)"
        "), contributions AS ("
        "SELECT w.row_id, w.version_after, class.value AS class FROM written w "
        "CROSS JOIN carried AS c ON c.row_id = w.row_id AND c.row_version = w.version_before "
        "CROSS JOIN json_each(c.classes) AS class "
        "UNION "
        "SELECT w.row_id, w.version_after, class.value FROM written w "
        "CROSS JOIN row_sensitivity_sources AS s ON s.row_id = w.row_id AND s.row_version = w.version_after "
        "CROSS JOIN json_each(s.floor) AS class"
        "), floors AS ("
        "SELECT row_id, version_after, json_group_array(class) AS classes "
        "FROM contributions GROUP BY row_id, version_after"
        ") INSERT INTO row_sensitivity_floor(row_id, row_version, classes, complete) "
        "SELECT w.row_id, w.version_after, coalesce(f.classes, '[]'), "
        "w.dependency_current_complete IS 1 AND (w.version_before IS NULL OR EXISTS (SELECT 1 FROM carried AS c "
        "WHERE c.row_id = w.row_id AND c.row_version = w.version_before)) "
        "AND NOT EXISTS (SELECT 1 FROM version_source_bindings AS b "
        "WHERE b.row_id = w.row_id AND b.row_version = w.version_after "
        "AND NOT EXISTS (SELECT 1 FROM row_sensitivity_sources AS proof "
        "WHERE proof.row_id = b.row_id AND proof.row_version = b.row_version AND proof.source_ref = b.canonical_ref)) "
        "FROM written AS w LEFT JOIN floors AS f ON f.row_id = w.row_id AND f.version_after = w.version_after",
        (txn_id, json.dumps(carried)),
    )


def _carried(tx: Connection, txn_id: int, before: Sequence[RowVersion]) -> dict[RowVersion, frozenset[str]]:
    """The classes each preceding version passes to the version this transaction writes after it.

    A preceding version passes nothing when its floor is unproven, or when one of its sources has no current
    proof and the new version does not bind that source again with the proof it holds.
    """
    if not before:
        return {}
    claims: dict[RowVersion, tuple[frozenset[str], list[tuple[str | None, bool]]]] = {}
    for row_id, version, floor, ref, source, rebound in tx.execute(
        "SELECT f.row_id, f.row_version, f.classes, b.canonical_ref, s.source_identity, "
        "EXISTS (SELECT 1 FROM audit_effects AS e CROSS JOIN row_sensitivity_sources AS n "
        "ON n.row_id = e.row_id AND n.row_version = e.version_after AND n.source_ref = b.canonical_ref "
        "AND n.source_identity = s.source_identity "
        "WHERE e.txn_id = ? AND e.row_id = f.row_id AND e.version_before = f.row_version) "
        "FROM json_each(?) AS wanted CROSS JOIN row_sensitivity_floor AS f "
        "ON f.row_id = wanted.value->>0 AND f.row_version = wanted.value->>1 AND f.complete = 1 "
        "LEFT JOIN version_source_bindings AS b ON b.row_id = f.row_id AND b.row_version = f.row_version "
        "LEFT JOIN row_sensitivity_sources AS s "
        "ON s.row_id = b.row_id AND s.row_version = b.row_version AND s.source_ref = b.canonical_ref",
        (txn_id, json.dumps(list(dict.fromkeys(before)))),
    ):
        key = row_id, version
        if key not in claims:
            classes = json.loads(floor)
            if any(type(item) is not str or not item for item in classes):
                continue
            claims[key] = frozenset(classes), []
        if ref is not None:
            claims[key][1].append((source, bool(rebound)))
    sources = sorted({source for _, held in claims.values() for source, _ in held if source is not None})
    live = page_sensitivity.source_proofs(tx, sources) if sources else {}
    carried = {}
    for key, (floor, held) in claims.items():
        classes, provable = set(floor), True
        for source, rebound in held:
            proof = live.get(source) if source is not None else None
            if proof is not None and proof.effective is not None:
                classes |= proof.effective
            elif source is None or not rebound:
                provable = False
        if provable:
            carried[key] = frozenset(classes)
    return carried


def current(tx: Connection, versions: Sequence[RowVersion]) -> dict[RowVersion, Current]:
    """Prove these exact row versions' floors and live sources in the same pinned snapshot."""
    if not versions:
        return {}
    if not tx.in_transaction:
        raise ValueError("Records sensitivity reads require a pinned store snapshot.")
    if tx.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (FLOOR_TABLE,)).fetchone() is None:
        return {}
    claims: dict[RowVersion, tuple[frozenset[str], set[str | None]]] = {}
    all_sources: set[str] = set()
    for row_id, version, floor, ref, source in tx.execute(
        "SELECT f.row_id, f.row_version, f.classes, b.canonical_ref, s.source_identity "
        "FROM json_each(?) AS wanted CROSS JOIN row_sensitivity_floor AS f "
        "ON f.row_id = wanted.value->>0 AND f.row_version = wanted.value->>1 AND f.complete = 1 "
        "LEFT JOIN version_source_bindings AS b ON b.row_id = f.row_id AND b.row_version = f.row_version "
        "LEFT JOIN row_sensitivity_sources AS s "
        "ON s.row_id = b.row_id AND s.row_version = b.row_version AND s.source_ref = b.canonical_ref",
        (json.dumps(list(dict.fromkeys(versions))),),
    ):
        key = row_id, version
        if key not in claims:
            classes = json.loads(floor)
            if any(type(item) is not str or not item for item in classes):
                continue
            claims[key] = frozenset(classes), set()
        if ref is not None:
            claims[key][1].add(source)
        if source is not None:
            all_sources.add(source)
    live = page_sensitivity.source_proofs(tx, sorted(all_sources)) if all_sources else {}
    proved = {}
    for key, (floor, sources) in claims.items():
        if None in sources or any(source not in live or live[source].effective is None for source in sources):
            continue
        present = frozenset(live[source] for source in sources)
        proved[key] = Current(floor.union(*(proof.effective or frozenset() for proof in present)), present)
    return proved
