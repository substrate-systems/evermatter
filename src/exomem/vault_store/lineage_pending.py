"""Stage affected identities before a canonical write and expose them at its commit."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from sqlite3 import Connection

from . import derivation, lineage_bindings, lineage_receipts

_THIS_WRITE = 0  # materialized as the canonical graph revision at activation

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
        watermark INTEGER NOT NULL CHECK (watermark BETWEEN 0 AND generation),
        -- The claim-rule digest current proofs were derived under (lineage_claims.rule_digest).
        claim_rule TEXT NOT NULL DEFAULT ''
    ) STRICT""")
    tx.execute("INSERT OR IGNORE INTO lineage_head(singleton, generation, watermark) VALUES (1, 0, 0)")
    tx.execute("""CREATE TABLE IF NOT EXISTS lineage_intents (
        generation INTEGER PRIMARY KEY,
        fingerprint TEXT NOT NULL,
        graph_revision INTEGER UNIQUE CHECK (graph_revision > 0),
        state TEXT NOT NULL DEFAULT 'preparing'
            CHECK (state IN ('preparing', 'walking', 'sealed', 'discarding', 'complete')),
        -- The store thread that holds an unpublished slot, and until when on its monotonic clock.
        tenure TEXT NOT NULL DEFAULT '',
        lease REAL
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
        path TEXT NOT NULL CHECK (path != ''),
        revision INTEGER NOT NULL CHECK (revision >= 0),
        PRIMARY KEY (generation, path, revision)
    ) STRICT, WITHOUT ROWID""")
    tx.execute(f"""CREATE INDEX IF NOT EXISTS lineage_intent_commit_work
        ON lineage_intent_work(generation, path) WHERE revision = {_THIS_WRITE}""")
    # Identities minted for new pages before their commit. They live with the slot, never in the page
    # lifetimes, so another write that creates the same path cannot adopt one.
    tx.execute("""CREATE TABLE IF NOT EXISTS lineage_intent_births (
        generation INTEGER NOT NULL REFERENCES lineage_intents(generation),
        path TEXT NOT NULL CHECK (path != ''),
        identity TEXT NOT NULL UNIQUE CHECK (identity != ''),
        PRIMARY KEY (generation, path)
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


def touch(tx: Connection, prep: Preparation, tenure: str, until: float) -> None:
    """Record that this store thread still wants its slot, until `until` on its own monotonic clock."""
    tx.execute("UPDATE lineage_intents SET tenure = ?, lease = ? WHERE generation = ? AND fingerprint = ?",
               (tenure, until, prep.generation, prep.fingerprint))


def abandoned(conn: Connection, tenure: str, now: float) -> Preparation | None:
    """The unpublished slot, when an earlier store thread left it or its lease ran out."""
    row = conn.execute(
        "SELECT head.generation, intent.fingerprint, intent.tenure, intent.lease FROM lineage_head AS head "
        "JOIN lineage_intents AS intent ON intent.generation = head.generation + 1 WHERE head.singleton = 1",
    ).fetchone()
    if row is None:
        return None
    base, fingerprint, holder, lease = row
    if holder != tenure or lease is None or lease < now:
        return Preparation(base, fingerprint)
    return None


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


def stage_quiet(tx: Connection, prep: Preparation, identities: Sequence[str]) -> None:
    """Stage roots whose effective classes provably stay the same: they derive again, their dependents do not."""
    if len(identities) > derivation.BATCH_PAGES:
        raise ValueError("A lineage preparation batch exceeds the store's page limit.")
    _require_staging(tx, prep)
    tx.execute(
        "INSERT INTO lineage_pending(identity, generation, walked) SELECT value, ?1, 1 FROM json_each(?2) WHERE 1 "
        "ON CONFLICT DO NOTHING",
        (prep.generation, json.dumps(list(identities))),
    )


def stage_rekeys(tx: Connection, prep: Preparation, changes: Sequence[lineage_bindings.Change]) -> None:
    """Stage claims that now name the same target under another key; no page goes pending."""
    keys = {(entry.binding.dependent, entry.binding.claim) for entry in changes}
    if len(changes) > derivation.BATCH_PAGES or len(keys) != len(changes):
        raise ValueError("A binding batch needs distinct claims within the store's page limit.")
    _require_staging(tx, prep)
    lineage_bindings.stage(tx, prep.generation, changes)


def mint_births(tx: Connection, prep: Preparation, paths: Sequence[str]) -> dict[str, str]:
    """Mint, or return the already minted, identity of each new page the write creates."""
    if len(paths) > derivation.BATCH_PAGES:
        raise ValueError("A lineage preparation batch exceeds the store's page limit.")
    _require_staging(tx, prep)
    tx.execute(
        "INSERT INTO lineage_intent_births(generation, path, identity) "
        "SELECT ?1, value, lower(hex(randomblob(16))) FROM json_each(?2) WHERE 1 ON CONFLICT DO NOTHING",
        (prep.generation, json.dumps(list(paths))),
    )
    return births(tx, prep, paths)


def births(conn: Connection, prep: Preparation, paths: Sequence[str]) -> dict[str, str]:
    """The identities this preparation minted for the named paths."""
    return dict(conn.execute(
        "SELECT path, identity FROM lineage_intent_births WHERE generation = ?1 "
        "AND path IN (SELECT value FROM json_each(?2))",
        (prep.generation, json.dumps(list(paths))),
    ).fetchall())


def stage_bindings(tx: Connection, prep: Preparation, changes: Sequence[lineage_bindings.Change]) -> None:
    """Stage a slice of authored claim changes and add the changed pages to the affected set."""
    keys = {(entry.binding.dependent, entry.binding.claim) for entry in changes}
    if len(changes) > derivation.BATCH_PAGES or len(keys) != len(changes):
        raise ValueError("A binding batch needs distinct claims within the store's page limit.")
    _require_staging(tx, prep)
    _add_members(tx, prep.generation, sorted(lineage_bindings.stage(tx, prep.generation, changes)))


def stage_work(tx: Connection, prep: Preparation, receipts: Sequence[lineage_receipts.Receipt]) -> None:
    """Add required graph work that already has a canonical revision."""
    if not receipts:
        return
    if not tx.in_transaction or len(receipts) > derivation.BATCH_PAGES:
        raise ValueError("Existing lineage work requires a bounded batch in a store transaction.")
    unavailable = tx.execute(
        "SELECT 1 FROM json_each(?) AS wanted "
        "LEFT JOIN lineage_receipts AS proof ON proof.path = wanted.value->>0 AND proof.revision = wanted.value->>1 "
        "LEFT JOIN store_derivation_queue AS queued ON queued.path = wanted.value->>0 "
        "AND queued.revision = wanted.value->>1 "
        "WHERE wanted.value->>1 <= 0 OR (proof.path IS NULL AND queued.path IS NULL) LIMIT 1",
        (json.dumps(receipts),),
    ).fetchone()
    if unavailable is not None:
        raise PreparationChanged("An existing graph revision has no queue entry or receipt. Prepare the write again.")
    _stage_work(tx, prep, receipts)
    # Adopt the old queue row now so a replacement during staging must transfer its proof.
    lineage_receipts.track(tx, receipts)


def _stage_work(tx: Connection, prep: Preparation, receipts: Sequence[lineage_receipts.Receipt]) -> None:
    if len(receipts) > derivation.BATCH_PAGES:
        raise ValueError("A lineage preparation batch exceeds the store's page limit.")
    _require_staging(tx, prep)
    tx.execute(
        "INSERT INTO lineage_intent_work(generation, path, revision) "
        "SELECT ?1, value->>0, value->>1 FROM json_each(?2) WHERE 1 ON CONFLICT DO NOTHING",
        (prep.generation, json.dumps(receipts)),
    )


def stage_commit_work(tx: Connection, prep: Preparation, paths: Sequence[str]) -> None:
    """Name required graph work that the canonical write will queue at its own revision."""
    _stage_work(tx, prep, [(path, _THIS_WRITE) for path in paths])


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


def activate(tx: Connection, prep: Preparation, *, graph_revision: int | None = None) -> int:
    """Activate a sealed slot inside the canonical commit, after rechecking its input guards."""
    if not tx.in_transaction:
        raise ValueError("Lineage activation requires the canonical writer's transaction.")
    if _available_state(tx, prep) != "sealed":
        raise PreparationChanged("The lineage preparation is incomplete. Retry when it is ready.")
    _require_queued_work(tx, prep.generation, graph_revision)
    if graph_revision is not None:
        tx.execute("UPDATE lineage_intents SET graph_revision = ? WHERE generation = ?", (graph_revision, prep.generation))
    tx.execute("UPDATE lineage_head SET generation = ? WHERE singleton = 1", (prep.generation,))
    # The commit adopted its minted identities into the page lifetimes before this point.
    tx.execute("DELETE FROM lineage_intent_births WHERE generation = ?", (prep.generation,))
    return prep.generation


def _require_queued_work(tx: Connection, generation: int, graph_revision: int | None) -> None:
    # This covers explicit changes in the plan. The transitive affected set is never read here.
    select = f"SELECT 1 FROM lineage_intent_work AS required WHERE generation = ? AND revision = {_THIS_WRITE}"
    params: tuple[int, ...] = (generation,)
    if graph_revision is not None:
        select += (" AND NOT EXISTS (SELECT 1 FROM store_derivation_queue AS actual "
                   "WHERE actual.path = required.path AND actual.revision = ?)")
        params = (generation, graph_revision)
    if tx.execute(select + " LIMIT 1", params).fetchone() is not None:
        raise PreparationChanged("The lineage preparation does not match the graph work queued by this write.")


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
            "DELETE FROM lineage_intent_births WHERE (generation, path) IN ("
            "SELECT generation, path FROM lineage_intent_births WHERE generation = ? ORDER BY path LIMIT ?)",
            (prep.generation, derivation.BATCH_PAGES - removed),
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
        "SELECT 1 FROM lineage_intent_births WHERE generation = ?1) AND NOT EXISTS ("
        "SELECT 1 FROM lineage_intent_work WHERE generation = ?1)",
        (prep.generation,),
    )
    return freed.rowcount == 1


@dataclass(frozen=True, slots=True)
class WorkSlice:
    next_after: lineage_receipts.Receipt | None
    proved: int


Membership = tuple[str, int]


def next_intent(conn: Connection, after: int, head: int) -> tuple[int, bool] | None:
    """Find one committed intent and whether it still needs graph receipts."""
    row = conn.execute(
        "SELECT intent.generation, EXISTS (SELECT 1 FROM lineage_intent_work WHERE generation = intent.generation) "
        "FROM lineage_intents AS intent WHERE state = 'sealed' AND generation > ? AND generation <= ? "
        "ORDER BY generation LIMIT 1",
        (after, head),
    ).fetchone()
    return (row[0], bool(row[1])) if row is not None else None


def member_slice(conn: Connection, after: Membership) -> list[Membership]:
    """Page over membership rows, counting unpublished rows against the work limit."""
    return conn.execute(
        "SELECT identity, generation FROM lineage_pending WHERE (identity, generation) > (?, ?) "
        "ORDER BY identity, generation LIMIT ?",
        (*after, derivation.BATCH_PAGES),
    ).fetchall()


def prove_work(tx: Connection, generation: int, after: lineage_receipts.Receipt = ("", 0)) -> WorkSlice:
    """Consume one bounded slice of positively proved work for a committed intent."""
    if not tx.in_transaction:
        raise ValueError("A proof slice requires a store transaction.")
    rows = tx.execute(
        "SELECT required.path, required.revision, receipt.complete FROM lineage_intent_work AS required "
        "JOIN lineage_intents AS intent ON intent.generation = required.generation "
        "LEFT JOIN lineage_receipts AS receipt ON receipt.path = required.path "
        "AND receipt.revision = CASE WHEN required.revision = ?1 THEN intent.graph_revision ELSE required.revision END "
        "WHERE required.generation = ?2 AND (required.path, required.revision) > (?3, ?4) "
        "AND required.generation <= (SELECT generation FROM lineage_head WHERE singleton = 1) "
        "ORDER BY required.path, required.revision LIMIT ?5",
        (_THIS_WRITE, generation, *after, derivation.BATCH_PAGES),
    ).fetchall()
    proved = [(path, revision) for path, revision, complete in rows if complete == 1]
    if proved:
        tx.execute(
            "DELETE FROM lineage_intent_work WHERE (generation, path, revision) IN "
            "(SELECT ?1, value->>0, value->>1 FROM json_each(?2))",
            (generation, json.dumps(proved)),
        )
    cursor = (rows[-1][0], rows[-1][1]) if len(rows) == derivation.BATCH_PAGES else None
    return WorkSlice(cursor, len(proved))


def required_queue_work(conn: Connection, receipts: Sequence[lineage_receipts.Receipt]) -> list[lineage_receipts.Receipt]:
    """Find queued receipts referenced by committed intent work, without walking affected pages."""
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'lineage_intent_work'").fetchone() is None:
        return []
    return [(path, revision) for path, revision in conn.execute(
        "SELECT wanted.value->>0, wanted.value->>1 FROM json_each(?1) AS wanted "
        "CROSS JOIN lineage_intents AS intent ON intent.graph_revision = wanted.value->>1 "
        "CROSS JOIN lineage_intent_work AS required ON required.generation = intent.generation "
        "AND required.path = wanted.value->>0 AND required.revision = ?2",
        (json.dumps(receipts), _THIS_WRITE),
    )]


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
    if identities:
        retire_members(tx, [(identity, generation) for identity in identities])
    else:
        finish_intents(tx, [generation])


def ready_members(conn: Connection, snapshot: int, members: Sequence[Membership]) -> bool:
    """Check exact memberships and positive intent readiness in one bounded join."""
    return conn.execute(
        "SELECT generation = ?1 AND NOT EXISTS (SELECT 1 FROM json_each(?2) AS wanted "
        "LEFT JOIN lineage_pending AS pending ON pending.identity = wanted.value->>0 "
        "AND pending.generation = wanted.value->>1 "
        "LEFT JOIN lineage_intents AS intent ON intent.generation = pending.generation "
        "WHERE pending.generation IS NULL OR pending.generation <= lineage_head.watermark "
        "OR pending.generation > ?1 OR intent.state IS NOT 'sealed' "
        "OR EXISTS (SELECT 1 FROM lineage_intent_work WHERE generation = pending.generation)) "
        "FROM lineage_head WHERE singleton = 1",
        (snapshot, json.dumps(members)),
    ).fetchone()[0] == 1


def retire_members(tx: Connection, members: Sequence[Membership]) -> None:
    tx.execute(
        "DELETE FROM lineage_pending WHERE (identity, generation) IN "
        "(SELECT value->>0, value->>1 FROM json_each(?))",
        (json.dumps(members),),
    )
    finish_intents(tx, list(dict.fromkeys(generation for _, generation in members)))


def finish_intents(tx: Connection, generations: Sequence[int]) -> None:
    finished = tx.execute(
        "UPDATE lineage_intents AS intent SET state = 'complete' WHERE generation IN (SELECT value FROM json_each(?)) "
        "AND state = 'sealed' AND generation <= (SELECT generation FROM lineage_head WHERE singleton = 1) "
        "AND NOT EXISTS (SELECT 1 FROM lineage_pending WHERE generation = intent.generation) "
        "AND NOT EXISTS (SELECT 1 FROM lineage_intent_work WHERE generation = intent.generation)",
        (json.dumps(generations),),
    ).rowcount
    if finished:
        tx.execute(
            "UPDATE lineage_head SET watermark = COALESCE((SELECT intent.generation - 1 "
            "FROM lineage_intents AS intent WHERE intent.state = 'sealed' "
            "AND intent.generation > lineage_head.watermark AND intent.generation <= lineage_head.generation "
            "ORDER BY intent.generation LIMIT 1), generation) WHERE singleton = 1",
        )


def inputs_current(tx: Connection, inputs: Sequence[tuple[str, str | None, int, int | None]]) -> bool:
    """Whether each planned input still has its path, revision and class generation, with no pending work."""
    if not inputs:
        return True
    moved = tx.execute(
        "SELECT 1 FROM json_each(?) AS wanted "
        "LEFT JOIN store_page_lifetimes AS live ON live.identity = wanted.value->>0 "
        "LEFT JOIN store_pages AS page ON page.path = live.path "
        "LEFT JOIN page_sensitivity AS proof ON proof.identity = wanted.value->>0 "
        "WHERE live.identity IS NULL OR live.path IS NOT wanted.value->>1 "
        "OR coalesce(page.revision, live.retired_revision) IS NOT wanted.value->>2 "
        "OR proof.generation IS NOT wanted.value->>3 LIMIT 1",
        (json.dumps([list(item) for item in inputs]),),
    ).fetchone()
    return moved is None and not pending_members(tx, [identity for identity, *_ in inputs])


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
