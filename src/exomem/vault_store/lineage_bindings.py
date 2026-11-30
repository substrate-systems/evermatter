"""Keep the writer's authorized stable citation bindings apart from the derived graph."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from sqlite3 import Connection

#: The target of a claim that more than one page the writer can read answers to. It is never a page identity, so
#: no walk reaches it and no proof exists for it: derivation leaves the claiming page unresolved, and a class
#: policy withholds it until a write names one page.
AMBIGUOUS = "\x00ambiguous"


@dataclass(frozen=True, slots=True)
class Binding:
    dependent: str
    claim: str
    target: str | None  # an authored claim without an authorized resolution


@dataclass(frozen=True, slots=True)
class Change:
    binding: Binding
    retire: bool = False  # retire the claim entirely, rather than keep it unresolved


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS lineage_bindings (
        dependent TEXT NOT NULL CHECK (dependent != ''),
        claim TEXT NOT NULL CHECK (claim != ''),
        target TEXT CHECK (target != ''),
        born INTEGER NOT NULL,
        retired INTEGER CHECK (retired > born),
        PRIMARY KEY (dependent, claim, born)
    ) STRICT, WITHOUT ROWID""")
    tx.execute("""CREATE UNIQUE INDEX IF NOT EXISTS lineage_binding_live
        ON lineage_bindings(dependent, claim) WHERE retired IS NULL""")
    tx.execute("""CREATE INDEX IF NOT EXISTS lineage_binding_retired
        ON lineage_bindings(retired, dependent, claim, born) WHERE retired IS NOT NULL""")
    tx.execute("""CREATE INDEX IF NOT EXISTS lineage_binding_staged
        ON lineage_bindings(born, dependent, claim)""")
    tx.execute("""CREATE INDEX IF NOT EXISTS lineage_binding_dependents
        ON lineage_bindings(target, dependent, claim) WHERE retired IS NULL AND target IS NOT NULL""")


_CHANGES = """WITH changes AS (
    SELECT value->>0 AS dependent, value->>1 AS claim, value->>2 AS target, value->>3 AS retire
    FROM json_each(?1)
) """


def stage(tx: Connection, generation: int, changes: Sequence[Change]) -> set[str]:
    """Stage deltas in the preparation verified by ``lineage_pending`` in this transaction."""
    packed = json.dumps([
        (entry.binding.dependent, entry.binding.claim, entry.binding.target, entry.retire) for entry in changes
    ])
    conflict = tx.execute(
        _CHANGES + "SELECT 1 FROM changes AS requested "
        "LEFT JOIN lineage_bindings AS draft ON draft.dependent = requested.dependent "
        "AND draft.claim = requested.claim AND draft.born = ?2 "
        "WHERE (draft.born IS NOT NULL AND (requested.retire = 1 OR draft.target IS NOT requested.target)) "
        "OR (draft.born IS NULL AND requested.retire = 0 AND EXISTS ("
        "SELECT 1 FROM lineage_bindings AS held WHERE held.retired = ?2 "
        "AND held.dependent = requested.dependent AND held.claim = requested.claim)) LIMIT 1",
        (packed, generation),
    ).fetchone()
    if conflict is not None:
        raise ValueError("A staged claim can only be replayed with the same binding change.")
    retired = tx.execute(
        _CHANGES + "UPDATE lineage_bindings AS held SET retired = ?2 FROM changes AS requested "
        "WHERE held.dependent = requested.dependent AND held.claim = requested.claim "
        "AND held.retired IS NULL AND held.born < ?2 "
        "AND (requested.retire = 1 OR held.target IS NOT requested.target) RETURNING dependent",
        (packed, generation),
    ).fetchall()
    born = tx.execute(
        _CHANGES + "INSERT INTO lineage_bindings(dependent, claim, target, born) "
        "SELECT requested.dependent, requested.claim, requested.target, ?2 FROM changes AS requested "
        "WHERE requested.retire = 0 AND NOT EXISTS (SELECT 1 FROM lineage_bindings AS held "
        "WHERE held.dependent = requested.dependent AND held.claim = requested.claim AND held.retired IS NULL) "
        "RETURNING dependent",
        (packed, generation),
    ).fetchall()
    return {dependent for (dependent,) in (*retired, *born)}


def current(conn: Connection, identities: Sequence[str]) -> tuple[Binding, ...]:
    """Read the exact authorized and unresolved claims in the committed snapshot."""
    if not conn.in_transaction:
        raise ValueError("Binding reads require a pinned store snapshot.")
    rows = conn.execute(
        "WITH wanted AS MATERIALIZED (SELECT DISTINCT value FROM json_each(?)) "
        "SELECT held.dependent, held.claim, held.target FROM lineage_head AS head CROSS JOIN wanted "
        "CROSS JOIN lineage_bindings AS held INDEXED BY lineage_binding_live ON held.dependent = wanted.value "
        "WHERE head.singleton = 1 AND held.retired IS NULL AND held.born <= head.generation "
        "UNION ALL SELECT held.dependent, held.claim, held.target FROM lineage_head AS head CROSS JOIN wanted "
        "CROSS JOIN lineage_bindings AS held ON held.dependent = wanted.value AND held.retired = head.generation + 1 "
        "WHERE head.singleton = 1 AND held.born <= head.generation ORDER BY 1, 2",
        (json.dumps(identities),),
    )
    return tuple(Binding(*row) for row in rows)


_SLICE = (
    "SELECT claim, born, target FROM lineage_bindings INDEXED BY lineage_binding_live "
    "WHERE dependent = {dependent} AND retired IS NULL AND (claim, born) > ({after}) "
    "UNION ALL "
    "SELECT claim, born, target FROM lineage_bindings INDEXED BY lineage_binding_retired "
    "WHERE retired = {retired} AND retired IS NOT NULL AND dependent = {dependent} "
    "AND (claim, born) > ({after}) ORDER BY claim, born LIMIT {limit}"
)


def current_slice(
    conn: Connection, dependent: str, after: tuple[str, int] = ("", 0), *, limit: int,
) -> tuple[tuple[Binding, ...], tuple[str, int] | None]:
    """Page through both binding indexes before discarding unpublished claims."""
    if not conn.in_transaction or limit < 1:
        raise ValueError("Binding slices require a pinned store snapshot and a positive limit.")
    generation, = conn.execute("SELECT generation FROM lineage_head WHERE singleton = 1").fetchone()
    window = conn.execute(_SLICE.format(dependent="?1", after="?2, ?3", retired="?4", limit="?5"),
                          (dependent, *after, generation + 1, limit)).fetchall()
    # A claim can have a committed and a draft version on opposite sides of the cursor.
    bindings = tuple(Binding(dependent, claim, target) for claim, born, target in window if born <= generation)
    cursor = (window[-1][0], window[-1][1]) if len(window) == limit else None
    return bindings, cursor


def first_claims(
    conn: Connection, identities: Sequence[str],
) -> tuple[list[Binding], list[tuple[str, tuple[str, int]]]]:
    """Read up to two claim slots per page in one query. Page past filled slices separately."""
    if not conn.in_transaction:
        raise ValueError("Binding slices require a pinned store snapshot.")
    first = _SLICE.format(dependent="wanted.value", after="'', 0", retired="head.generation + 1", limit="2")
    bindings, continuation = [], []
    for identity, generation, raw in conn.execute(
        "SELECT wanted.value, head.generation, (SELECT json_group_array(json_array(claim, born, target)) "
        f"FROM ({first})) FROM lineage_head AS head CROSS JOIN json_each(?) AS wanted WHERE head.singleton = 1",
        (json.dumps(identities),),
    ):
        rows = json.loads(raw)
        if len(rows) == 2:
            claim, born, _ = rows[-1]
            continuation.append((identity, (claim, born)))
        bindings.extend(Binding(identity, claim, target) for claim, born, target in rows if born <= generation)
    return bindings, continuation


def discard_slice(tx: Connection, generation: int, limit: int) -> bool:
    """Undo one bounded slice from a withdrawn slot, restoring its old versions."""
    removed = tx.execute(
        "DELETE FROM lineage_bindings WHERE (dependent, claim, born) IN ("
        "SELECT dependent, claim, born FROM lineage_bindings WHERE born = ? ORDER BY dependent, claim LIMIT ?) ",
        (generation, limit),
    ).rowcount
    if removed < limit:
        tx.execute(
            "UPDATE lineage_bindings SET retired = NULL WHERE (dependent, claim, born) IN ("
            "SELECT dependent, claim, born FROM lineage_bindings WHERE retired = ? "
            "ORDER BY dependent, claim, born LIMIT ?)",
            (generation, limit - removed),
        )
    return tx.execute(
        "SELECT NOT EXISTS (SELECT 1 FROM lineage_bindings WHERE born = ?1) "
        "AND NOT EXISTS (SELECT 1 FROM lineage_bindings WHERE retired = ?1)",
        (generation,),
    ).fetchone()[0] == 1


def compact(tx: Connection, generation: int, limit: int) -> None:
    """Drop retired versions in bounded slices. Older SQLite readers retain their own rows."""
    tx.execute(
        "DELETE FROM lineage_bindings WHERE (dependent, claim, born) IN ("
        "SELECT dependent, claim, born FROM lineage_bindings WHERE retired <= ? "
        "ORDER BY retired, dependent, claim, born LIMIT ?)",
        (generation, limit),
    )
