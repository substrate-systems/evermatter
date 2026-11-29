"""Stage affected identities before a canonical write and expose them at its commit."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from sqlite3 import Connection

from . import derivation, lineage_bindings, lineage_receipts


@dataclass(frozen=True, slots=True)
class Preparation:
    """One normalized write on the committed binding generation it was planned against."""

    base_generation: int
    fingerprint: str

    @property
    def generation(self) -> int:
        return self.base_generation + 1


class PreparationChanged(RuntimeError):
    """The canonical writer must retry because its preparation is missing or changed."""


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS lineage_head (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        generation INTEGER NOT NULL CHECK (generation >= 0),
        watermark INTEGER NOT NULL CHECK (watermark BETWEEN 0 AND generation)
    ) STRICT""")
    tx.execute("INSERT OR IGNORE INTO lineage_head VALUES (1, 0, 0)")
    tx.execute("""CREATE TABLE IF NOT EXISTS lineage_intents (
        generation INTEGER PRIMARY KEY,
        fingerprint TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'preparing'
            CHECK (state IN ('preparing', 'walking', 'sealed', 'discarding', 'complete'))
    ) STRICT""")
    tx.execute("""CREATE TABLE IF NOT EXISTS lineage_pending (
        identity TEXT NOT NULL CHECK (identity != ''),
        generation INTEGER NOT NULL REFERENCES lineage_intents(generation),
        walked INTEGER NOT NULL DEFAULT 0 CHECK (walked IN (0, 1)),
        after_dependent TEXT NOT NULL DEFAULT '',
        after_claim TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (identity, generation)
    ) STRICT, WITHOUT ROWID""")
    # Bounded cleanup seeks by generation. A pinned read instead seeks by identity.
    tx.execute("CREATE INDEX IF NOT EXISTS lineage_pending_generation ON lineage_pending(generation, identity)")
    tx.execute("""CREATE INDEX IF NOT EXISTS lineage_walk
        ON lineage_pending(generation, identity) WHERE walked = 0""")
    tx.execute("""CREATE INDEX IF NOT EXISTS lineage_unfinished
        ON lineage_intents(generation) WHERE state = 'sealed'""")
    tx.execute("""CREATE TABLE IF NOT EXISTS lineage_intent_work (
        generation INTEGER NOT NULL REFERENCES lineage_intents(generation),
        path TEXT NOT NULL,
        revision INTEGER NOT NULL,
        PRIMARY KEY (generation, path, revision)
    ) STRICT, WITHOUT ROWID""")
    lineage_bindings.create_schema(tx)


def begin_preparation(tx: Connection, prep: Preparation) -> None:
    """Reserve or resume the single unpublished slot. The caller owns the transaction."""
    tx.execute(
        "INSERT OR IGNORE INTO lineage_intents(generation, fingerprint) "
        "SELECT generation + 1, ? FROM lineage_head WHERE generation = ?",
        (prep.fingerprint, prep.base_generation),
    )
    _available_state(tx, prep)
    lineage_bindings.compact(tx, prep.base_generation, derivation.BATCH_PAGES)


def _state(conn: Connection, prep: Preparation) -> str:
    row = conn.execute(
        "SELECT state FROM lineage_intents AS intent "
        "JOIN lineage_head AS head ON intent.generation = head.generation + 1 "
        "WHERE head.generation = ? AND intent.fingerprint = ?",
        (prep.base_generation, prep.fingerprint),
    ).fetchone()
    if row is None:
        raise PreparationChanged("The lineage preparation changed. Prepare the current write again.")
    return row[0]


def _available_state(conn: Connection, prep: Preparation) -> str:
    state = _state(conn, prep)
    if state == "discarding":
        raise PreparationChanged("The lineage preparation is being discarded. Prepare the current write again.")
    return state


def _require_staging(tx: Connection, prep: Preparation) -> None:
    if _available_state(tx, prep) != "preparing":
        raise PreparationChanged("The lineage preparation is frozen for the affected-set walk.")


def _add_members(tx: Connection, generation: int, identities: Sequence[str]) -> None:
    tx.execute(
        "INSERT INTO lineage_pending(identity, generation) SELECT value, ?1 FROM json_each(?2) WHERE 1 "
        "ON CONFLICT DO NOTHING",
        (generation, json.dumps(identities)),
    )


def stage_members(tx: Connection, prep: Preparation, identities: Sequence[str]) -> None:
    """Stage roots whose classes or page lifecycle changed, before the walk starts."""
    if len(identities) > derivation.BATCH_PAGES:
        raise ValueError("A lineage preparation batch exceeds the store's page limit.")
    _require_staging(tx, prep)
    _add_members(tx, prep.generation, identities)


def stage_bindings(tx: Connection, prep: Preparation, changes: Sequence[lineage_bindings.Change]) -> None:
    """Stage a slice of authored claim changes and add the changed pages to the affected set."""
    keys = {(entry.binding.dependent, entry.binding.claim) for entry in changes}
    if len(changes) > derivation.BATCH_PAGES or len(keys) != len(changes):
        raise ValueError("A binding batch needs distinct claims within the store's page limit.")
    _require_staging(tx, prep)
    _add_members(tx, prep.generation, sorted(lineage_bindings.stage(tx, prep.generation, changes)))


def stage_work(tx: Connection, prep: Preparation, receipts: Sequence[lineage_receipts.Receipt]) -> None:
    """Add the exact graph work required by this preparation before sealing it."""
    if len(receipts) > derivation.BATCH_PAGES:
        raise ValueError("A lineage preparation batch exceeds the store's page limit.")
    _require_staging(tx, prep)
    tx.execute(
        "INSERT INTO lineage_intent_work(generation, path, revision) "
        "SELECT ?1, value->>0, value->>1 FROM json_each(?2) WHERE 1 ON CONFLICT DO NOTHING",
        (prep.generation, json.dumps(receipts)),
    )


def advance_preparation(tx: Connection, prep: Preparation) -> bool:
    """Freeze the input plan and walk one bounded slice. True when the slot is sealed."""
    if not tx.in_transaction:
        raise ValueError("The affected-set walk requires a store transaction.")
    state = _available_state(tx, prep)
    if state == "sealed":
        return True
    if state == "preparing":
        tx.execute("UPDATE lineage_intents SET state = 'walking' WHERE generation = ?", (prep.generation,))
    _walk_slice(tx, prep.generation)
    sealed = tx.execute(
        "UPDATE lineage_intents SET state = 'sealed' WHERE generation = ?1 AND NOT EXISTS ("
        "SELECT 1 FROM lineage_pending WHERE generation = ?1 AND walked = 0)",
        (prep.generation,),
    ).rowcount
    return sealed == 1


def _walk_slice(tx: Connection, generation: int) -> None:
    # The live binding index is the proposed view. All births and retirements are frozen by now.
    frontier = tx.execute(
        "SELECT pending.identity, pending.after_dependent, pending.after_claim, "
        "CASE WHEN pending.after_dependent != '' THEN 1 ELSE EXISTS ("
        "SELECT 1 FROM lineage_bindings AS edge INDEXED BY lineage_binding_dependents "
        "WHERE edge.target = pending.identity AND edge.retired IS NULL) END "
        "FROM lineage_pending AS pending WHERE pending.generation = ? AND pending.walked = 0 "
        "ORDER BY pending.identity LIMIT ?",
        (generation, derivation.BATCH_PAGES),
    ).fetchall()
    finished = [identity for identity, _, _, has_more in frontier if not has_more]
    root = next(((identity, after, claim) for identity, after, claim, has_more in frontier if has_more), None)
    if root is not None:
        remaining = derivation.BATCH_PAGES - len(finished)
        identity, after, claim = root
        edges = tx.execute(
            "SELECT dependent, claim FROM lineage_bindings INDEXED BY lineage_binding_dependents "
            "WHERE target = ? AND retired IS NULL AND (dependent, claim) > (?, ?) "
            "ORDER BY dependent, claim LIMIT ?",
            (identity, after, claim, remaining),
        ).fetchall()
        _add_members(tx, generation, [dependent for dependent, _ in edges])
        if len(edges) < remaining:
            finished.append(identity)
        else:
            tx.execute(
                "UPDATE lineage_pending SET after_dependent = ?, after_claim = ? WHERE identity = ? AND generation = ?",
                (*edges[-1], identity, generation),
            )
    tx.execute(
        "UPDATE lineage_pending SET walked = 1 WHERE generation = ? AND identity IN (SELECT value FROM json_each(?))",
        (generation, json.dumps(finished)),
    )


def activate(tx: Connection, prep: Preparation) -> int:
    """Activate a sealed slot inside the canonical commit, after rechecking its input guards."""
    if not tx.in_transaction:
        raise ValueError("Lineage activation requires the canonical writer's transaction.")
    if _available_state(tx, prep) != "sealed":
        raise PreparationChanged("The lineage preparation is incomplete. Retry when it is ready.")
    tx.execute("UPDATE lineage_head SET generation = ? WHERE singleton = 1", (prep.generation,))
    return prep.generation


def discard_preparation(tx: Connection, prep: Preparation) -> bool:
    """Remove one slice of an abandoned unpublished slot. Return whether the slot is free."""
    _state(tx, prep)
    # Keep the slot unsealable from the first cleanup transaction until its last row is gone.
    tx.execute("UPDATE lineage_intents SET state = 'discarding' WHERE generation = ?", (prep.generation,))
    removed = tx.execute(
        "DELETE FROM lineage_pending WHERE generation = ? AND identity IN ("
        "SELECT identity FROM lineage_pending WHERE generation = ? ORDER BY identity LIMIT ?) ",
        (prep.generation, prep.generation, derivation.BATCH_PAGES),
    ).rowcount
    if removed < derivation.BATCH_PAGES:
        removed += tx.execute(
            "DELETE FROM lineage_intent_work WHERE (generation, path, revision) IN ("
            "SELECT generation, path, revision FROM lineage_intent_work WHERE generation = ? "
            "ORDER BY path, revision LIMIT ?)",
            (prep.generation, derivation.BATCH_PAGES - removed),
        ).rowcount
    if not lineage_bindings.discard_slice(tx, prep.generation, derivation.BATCH_PAGES - removed):
        return False
    freed = tx.execute(
        "DELETE FROM lineage_intents WHERE generation = ?1 AND NOT EXISTS ("
        "SELECT 1 FROM lineage_pending WHERE generation = ?1) AND NOT EXISTS ("
        "SELECT 1 FROM lineage_intent_work WHERE generation = ?1)",
        (prep.generation,),
    )
    return freed.rowcount == 1


def prove_work(tx: Connection, generation: int) -> bool:
    """Consume one bounded slice of positively proved work for a committed intent."""
    removed = tx.execute(
        "WITH batch AS MATERIALIZED (SELECT generation, path, revision FROM lineage_intent_work "
        "WHERE generation = ?1 AND generation <= (SELECT generation FROM lineage_head WHERE singleton = 1) "
        "ORDER BY path, revision LIMIT ?2) "
        "DELETE FROM lineage_intent_work WHERE (generation, path, revision) IN ("
        "SELECT batch.generation, batch.path, batch.revision FROM batch "
        "JOIN lineage_receipts AS receipt ON receipt.path = batch.path AND receipt.revision = batch.revision "
        "WHERE receipt.complete = 1) RETURNING 1",
        (generation, derivation.BATCH_PAGES),
    ).fetchall()
    return bool(removed)


def ready_to_publish(conn: Connection, generation: int, snapshot: int, identities: Sequence[str]) -> bool:
    """Verify the computation's canonical generation, work, and exact pending membership."""
    return conn.execute(
        "SELECT 1 FROM lineage_head AS head JOIN lineage_intents AS intent ON intent.generation = ?1 "
        "WHERE head.singleton = 1 AND head.generation = ?2 AND intent.generation <= head.generation "
        "AND intent.state = 'sealed' AND NOT EXISTS ("
        "SELECT 1 FROM lineage_intent_work WHERE generation = intent.generation) AND NOT EXISTS ("
        "SELECT 1 FROM json_each(?3) AS wanted WHERE NOT EXISTS ("
        "SELECT 1 FROM lineage_pending AS pending WHERE pending.generation = intent.generation "
        "AND pending.identity = wanted.value))",
        (generation, snapshot, json.dumps(identities)),
    ).fetchone() is not None


def retire_published(tx: Connection, generation: int, identities: Sequence[str]) -> None:
    """Retire verified members in the transaction that stores their effective classes."""
    tx.execute(
        "DELETE FROM lineage_pending WHERE generation = ? AND identity IN (SELECT value FROM json_each(?))",
        (generation, json.dumps(identities)),
    )
    finished = tx.execute(
        "UPDATE lineage_intents SET state = 'complete' WHERE generation = ?1 AND NOT EXISTS ("
        "SELECT 1 FROM lineage_pending WHERE generation = ?1)",
        (generation,),
    ).rowcount
    if finished:
        tx.execute(
            "UPDATE lineage_head SET watermark = COALESCE((SELECT intent.generation - 1 "
            "FROM lineage_intents AS intent WHERE intent.state = 'sealed' "
            "AND intent.generation > lineage_head.watermark AND intent.generation <= lineage_head.generation "
            "ORDER BY intent.generation LIMIT 1), generation) WHERE singleton = 1",
        )


def pending_members(conn: Connection, identities: Sequence[str]) -> frozenset[str]:
    """Check unfinished membership within the caller's pinned read snapshot."""
    rows = conn.execute(
        "SELECT wanted.value FROM lineage_head AS head CROSS JOIN json_each(?) AS wanted "
        "WHERE head.singleton = 1 AND head.watermark < head.generation AND EXISTS ("
        "SELECT 1 FROM lineage_pending AS member WHERE member.identity = wanted.value "
        "AND member.generation > head.watermark AND member.generation <= head.generation)",
        (json.dumps(identities),),
    )
    return frozenset(row[0] for row in rows)
