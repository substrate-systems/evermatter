"""Publish and read sensitivity classes under the same pinned lineage proof."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from sqlite3 import Connection

from . import derivation, lineage_pending, page_lifetimes

TABLE = "page_sensitivity"
Subject = tuple[str, str]  # canonical path and stable identity


@dataclass(frozen=True, slots=True)
class Classes:
    effective: frozenset[str]
    inherited: frozenset[str]


@dataclass(frozen=True, slots=True)
class Result:
    version: page_lifetimes.Stamp
    classes: Classes | None  # no class proof for an unresolved or retired page


@dataclass(frozen=True, slots=True)
class Current:
    classes: Classes
    generation: int


@dataclass(frozen=True, slots=True)
class SourceProof:
    """The class input from a page outside the calculation, or its recorded retirement."""

    version: page_lifetimes.Stamp
    effective: frozenset[str] | None
    generation: int | None


def create_schema(tx: Connection) -> None:
    tx.execute("""CREATE TABLE IF NOT EXISTS page_sensitivity (
        path TEXT PRIMARY KEY,
        identity TEXT NOT NULL UNIQUE,
        page_revision INTEGER NOT NULL CHECK (page_revision >= 0),
        effective TEXT CHECK (json_type(effective) = 'array'),
        inherited TEXT CHECK (json_type(inherited) = 'array'),
        generation INTEGER NOT NULL CHECK (generation >= 0),
        -- The claim rule this proof was derived under; a proof under another rule reads as unresolved.
        claim_rule TEXT NOT NULL DEFAULT '',
        CHECK ((effective IS NULL) = (inherited IS NULL))
    ) STRICT, WITHOUT ROWID""")
    # The last effective classes of a page that left the graph while pages still drew on it. A null set
    # means the page was unresolved, so its dependents stay unresolved rather than lose a class.
    tx.execute("""CREATE TABLE IF NOT EXISTS page_sensitivity_tombstones (
        identity TEXT PRIMARY KEY CHECK (identity != ''),
        effective TEXT CHECK (json_type(effective) = 'array')
    ) STRICT, WITHOUT ROWID""")


def seed_missing(tx: Connection, results: Sequence[Result]) -> None:
    """Install initial class facts for unbound pages at the bootstrap generation."""
    if not results:
        return
    assert all(result.version.path is not None for result in results)
    tx.execute(
        "INSERT INTO page_sensitivity(path, identity, page_revision, effective, inherited, generation, claim_rule) "
        "SELECT value->>0, value->>1, value->>2, value->>3, value->>4, 0, (SELECT claim_rule FROM lineage_head WHERE singleton = 1) FROM json_each(?) WHERE 1 "
        "ON CONFLICT DO NOTHING",
        (json.dumps([(result.version.path, result.version.identity, result.version.revision, *_encoded(result.classes))
                     for result in results]),),
    )


@dataclass(frozen=True, slots=True)
class Stale:
    """A proven row whose page was rewritten or moved since the proof."""

    identity: str
    held_path: str
    held_revision: int
    generation: int
    classes: Classes
    live: page_lifetimes.Stamp


def stale(tx: Connection, paths: Sequence[str]) -> list[Stale]:
    """Proven rows for these live paths that name an older path or revision of the same page."""
    rows = tx.execute(
        "SELECT live.identity, held.path, held.page_revision, held.generation, held.effective, held.inherited, "
        "live.path, page.revision FROM json_each(?) AS wanted "
        "CROSS JOIN store_page_lifetimes AS live ON live.path = wanted.value "
        "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = live.path "
        "CROSS JOIN page_sensitivity AS held ON held.identity = live.identity "
        "WHERE held.effective IS NOT NULL AND (held.path != live.path OR held.page_revision != page.revision) "
        "AND held.claim_rule = (SELECT claim_rule FROM lineage_head WHERE singleton = 1)",
        (json.dumps(list(paths)),),
    ).fetchall()
    found = []
    for identity, held_path, held_revision, generation, effective, inherited, path, revision in rows:
        classes = _decoded(effective, inherited)
        if classes is not None:
            found.append(Stale(identity, held_path, held_revision, generation, classes,
                               page_lifetimes.Stamp(identity, path, revision)))
    return found


def carry_forward(tx: Connection, rows: Sequence[Stale]) -> None:
    """Move each proof to its page's new path and revision, unless the row changed since it was read.

    The classes and generation stay as they are: a carried proof says the write changed no class input.
    A stale row of another page that still holds a new path loses its proof, so that page reads as
    unresolved rather than as another page's classes.
    """
    if not rows:
        return
    guarded = json.dumps([(row.identity, row.held_path, row.held_revision, row.generation) for row in rows])
    # Park each carried row on a name no page can hold, so two pages can swap paths in one batch.
    tx.execute(
        "UPDATE page_sensitivity SET path = char(0) || identity WHERE (identity, path, page_revision, generation) IN "
        "(SELECT value->>0, value->>1, value->>2, value->>3 FROM json_each(?))",
        (guarded,),
    )
    tx.execute(
        "DELETE FROM page_sensitivity WHERE path IN (SELECT value->>0 FROM json_each(?1)) "
        "AND identity NOT IN (SELECT value->>1 FROM json_each(?1))",
        (json.dumps([(row.live.path, row.identity) for row in rows]),),
    )
    tx.execute(
        "UPDATE page_sensitivity SET path = moved.value->>1, page_revision = moved.value->>2 "
        "FROM json_each(?) AS moved WHERE page_sensitivity.identity = moved.value->>0 "
        "AND page_sensitivity.path = char(0) || page_sensitivity.identity",
        (json.dumps([(row.identity, row.live.path, row.live.revision) for row in rows]),),
    )


def _encoded(classes: Classes | None) -> tuple[str | None, str | None]:
    if classes is None:
        return None, None
    return json.dumps(sorted(classes.effective)), json.dumps(sorted(classes.inherited))


def _decoded(effective: str | None, inherited: str | None) -> Classes | None:
    if effective is None or inherited is None:
        return None
    try:
        local, carried = json.loads(effective), json.loads(inherited)
    except ValueError:
        return None
    if any(not isinstance(keys, list) or any(not isinstance(key, str) or not key for key in keys)
           for keys in (local, carried)):
        return None
    return Classes(frozenset(local), frozenset(carried))


def publish(
    tx: Connection, *, intent: int, snapshot: int, results: Sequence[Result],
    inputs: Sequence[page_lifetimes.Stamp], sources: Sequence[SourceProof] = (),
) -> bool:
    """Publish a derivation batch and its proof, or leave every member pending on a mismatch.

    The derivation owner supplies the exact versions it used to compute the classes. The
    canonical snapshot generation also binds the authorized edges used for that computation.
    """
    identities = _publication_identities(tx, results)
    if not lineage_pending.ready_to_publish(tx, intent, snapshot, identities):
        return False
    source_versions = [source.version for source in sources]
    if not page_lifetimes.matches(tx, [*inputs, *(result.version for result in results), *source_versions]):
        return False
    source_rows = _proved_sources(tx, source_versions) if sources else {}
    if any(source_rows.get(source.version.identity) != source for source in sources):
        return False
    _replace(tx, snapshot, results)
    lineage_pending.retire_published(tx, intent, identities)
    return True


def publish_derived(
    tx: Connection, snapshot: int, results: Sequence[Result], members: Sequence[lineage_pending.Membership],
) -> bool:
    """Publish work from the store's single calculation after it rechecks its canonical fence."""
    identities = _publication_identities(tx, results)
    if (len(members) > derivation.BATCH_PAGES or len(set(members)) != len(members)
            or {identity for identity, _ in members} != set(identities)):
        raise ValueError("A sensitivity batch requires bounded, exact memberships for its outputs.")
    if not lineage_pending.ready_members(tx, snapshot, members):
        return False
    if not page_lifetimes.matches(tx, [result.version for result in results]):
        return False
    _replace(tx, snapshot, results)
    lineage_pending.retire_members(tx, members)
    return True


def _publication_identities(tx: Connection, results: Sequence[Result]) -> list[str]:
    if not tx.in_transaction:
        raise ValueError("Sensitivity publication requires the derivation writer's transaction.")
    identities = [result.version.identity for result in results]
    paths = [result.version.path for result in results if result.version.path is not None]
    if len(results) > derivation.BATCH_PAGES or len(set(identities)) != len(results) or len(set(paths)) != len(paths):
        raise ValueError("A sensitivity batch needs distinct outputs within the store's page limit.")
    if any(result.classes is not None and result.version.path is None for result in results):
        raise ValueError("A retired page cannot carry classes.")
    return identities


def _replace(tx: Connection, snapshot: int, results: Sequence[Result]) -> None:
    previous = {identity: (effective, generation) for identity, effective, generation in tx.execute(
        "SELECT held.identity, held.effective, held.generation FROM json_each(?) AS wanted "
        "CROSS JOIN page_sensitivity AS held ON held.identity = wanted.value",
        (json.dumps([result.version.identity for result in results]),),
    )}
    written = []
    for result in results:
        if result.version.path is None:
            continue
        effective, inherited = _encoded(result.classes)
        old = previous.get(result.version.identity)
        generation = old[1] if old is not None and old[0] == effective else snapshot
        written.append((result.version.path, result.version.identity, result.version.revision, effective, inherited, generation))
    # Clear replaced names first so a batch can swap two paths while keeping each identity's generation.
    tx.execute(
        "DELETE FROM page_sensitivity WHERE path IN (SELECT value FROM json_each(?))",
        (json.dumps([path for path, *_ in written]),),
    )
    tx.execute(
        "DELETE FROM page_sensitivity WHERE identity IN (SELECT value FROM json_each(?))",
        (json.dumps([result.version.identity for result in results if result.version.path is None]),),
    )
    tx.execute(
        "INSERT INTO page_sensitivity(path, identity, page_revision, effective, inherited, generation, claim_rule) "
        "SELECT value->>0, value->>1, value->>2, value->>3, value->>4, value->>5, (SELECT claim_rule FROM lineage_head WHERE singleton = 1) FROM json_each(?) WHERE 1 "
        "ON CONFLICT(identity) DO UPDATE SET path = excluded.path, page_revision = excluded.page_revision, "
        "effective = excluded.effective, "
        "inherited = excluded.inherited, generation = excluded.generation, claim_rule = excluded.claim_rule",
        (json.dumps(written),),
    )


def current(conn: Connection, subjects: Sequence[Subject]) -> dict[Subject, Current]:
    """Return proven subjects. A missing result means unresolved, even for an unclassified page."""
    return {subject: Current(classes, generation) for subject, (classes, generation) in _rows(conn, subjects).items()
            if classes is not None}


def for_representations(conn: Connection, hashes: Mapping[str, str]) -> dict[str, Current]:
    """Return current classes for the exact page representations in this pinned snapshot."""
    if not conn.in_transaction:
        raise ValueError("Sensitivity reads require a pinned store snapshot.")
    subjects = conn.execute(
        "SELECT live.path, live.identity FROM json_each(?) AS wanted "
        "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta "
        "ON page.path = wanted.key AND page.sha256 = wanted.value "
        "CROSS JOIN store_page_lifetimes AS live ON live.path = page.path",
        (json.dumps(dict(hashes)),),
    ).fetchall()
    return {path: proof for (path, _), proof in current(conn, subjects).items()}


def source_proofs(conn: Connection, identities: Sequence[str]) -> dict[str, SourceProof]:
    """Load proven boundary classes, unresolved claims and retirements in the same snapshot."""
    versions = [page.stamp for page in page_lifetimes.by_identity(conn, identities).values()]
    return _proved_sources(conn, versions)


def record_tombstones(tx: Connection, identities: Sequence[str]) -> None:
    """Keep the last classes of pages leaving the graph, for the pages and rows bound to them; call before
    retiring.

    A page without a current proof leaves an unresolved tombstone. A page nothing draws on leaves none.
    """
    if not identities:
        return
    tx.execute(
        "INSERT INTO page_sensitivity_tombstones(identity, effective) "
        "SELECT wanted.value, CASE WHEN EXISTS (SELECT 1 FROM store_page_lifetimes AS live "
        "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = live.path "
        "WHERE live.identity = held.identity AND live.path = held.path AND page.revision = held.page_revision) "
        "AND NOT EXISTS (SELECT 1 FROM lineage_pending AS pending CROSS JOIN lineage_head AS head "
        "WHERE pending.identity = wanted.value AND pending.generation <= head.generation) "
        "THEN held.effective END "
        "FROM json_each(?) AS wanted LEFT JOIN page_sensitivity AS held ON held.identity = wanted.value "
        "WHERE (EXISTS (SELECT 1 FROM lineage_bindings AS edge INDEXED BY lineage_binding_dependents "
        f"WHERE edge.target = wanted.value AND edge.retired IS NULL){_row_bound(tx, 'wanted.value')}) "
        "ON CONFLICT(identity) DO UPDATE SET effective = excluded.effective",
        (json.dumps(list(identities)),),
    )


def drop_unbound_tombstones(tx: Connection, identities: Sequence[str]) -> None:
    """Drop the tombstones that no live page binding and no row binding names any more: a keyed check over
    the named pages only."""
    if identities:
        tx.execute(
            "DELETE FROM page_sensitivity_tombstones WHERE identity IN (SELECT value FROM json_each(?)) "
            "AND NOT (EXISTS (SELECT 1 FROM lineage_bindings AS edge INDEXED BY lineage_binding_dependents "
            "WHERE edge.target = page_sensitivity_tombstones.identity AND edge.retired IS NULL)"
            f"{_row_bound(tx, 'page_sensitivity_tombstones.identity')})",
            (json.dumps(list(identities)),),
        )


def _row_bound(tx: Connection, identity: str) -> str:
    """The SQL that also counts a Records row bound to `identity`, once the row binding table exists.

    A row version keeps its Source binding after the row moves on, so any version counts: a tombstone then
    outlives the last current citer, which only keeps a class that a reader could still be denied.
    """
    from . import row_sensitivity

    if tx.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (row_sensitivity.TABLE,)).fetchone() is None:
        return ""
    return (f" OR EXISTS (SELECT 1 FROM {row_sensitivity.TABLE} AS row_source "
            f"INDEXED BY row_sensitivity_sources_by_identity WHERE row_source.source_identity = {identity})")


def _tombstones(conn: Connection, identities: Sequence[str]) -> dict[str, frozenset[str] | None]:
    found: dict[str, frozenset[str] | None] = {}
    for identity, effective in conn.execute(
        "SELECT identity, effective FROM page_sensitivity_tombstones WHERE identity IN (SELECT value FROM json_each(?))",
        (json.dumps(list(identities)),),
    ):
        found[identity] = None if effective is None else frozenset(json.loads(effective))
    return found


def _proved_sources(conn: Connection, versions: Sequence[page_lifetimes.Stamp]) -> dict[str, SourceProof]:
    rows = _rows(conn, [(page.path, page.identity) for page in versions if page.path is not None])
    tombstones = _tombstones(conn, [page.identity for page in versions])
    proofs = {}
    for page in versions:
        if page.identity in tombstones and (page.path is None or (page.path, page.identity) not in rows):
            # A page that left the graph keeps passing on what it held when it left.
            proofs[page.identity] = SourceProof(page, tombstones[page.identity], None)
        elif page.path is None:
            # A retired page with no tombstone left while nothing was bound to it, so its classes are unknown.
            proofs[page.identity] = SourceProof(page, None, None)
        elif (seen := rows.get((page.path, page.identity))) is not None:
            classes, generation = seen
            proofs[page.identity] = SourceProof(page, classes.effective if classes is not None else None, generation)
    return proofs


def _rows(conn: Connection, subjects: Sequence[Subject]) -> dict[Subject, tuple[Classes | None, int]]:
    if not conn.in_transaction:
        raise ValueError("Sensitivity reads require a pinned store snapshot.")
    pending = lineage_pending.pending_members(conn, [identity for _, identity in subjects])
    rows = conn.execute(
        "SELECT held.path, held.identity, held.effective, held.inherited, held.generation FROM json_each(?) AS wanted "
        "CROSS JOIN page_sensitivity AS held ON held.path = wanted.value->>0 AND held.identity = wanted.value->>1 "
        "CROSS JOIN store_page_lifetimes AS live ON live.identity = held.identity AND live.path = held.path "
        "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta "
        "ON page.path = live.path AND page.revision = held.page_revision "
        "CROSS JOIN lineage_head AS head ON head.singleton = 1 AND head.claim_rule = held.claim_rule",
        (json.dumps([(path, identity) for path, identity in subjects if identity not in pending]),),
    )
    return {(path, identity): (_decoded(effective, inherited), gen) for path, identity, effective, inherited, gen in rows}


@dataclass(frozen=True, slots=True)
class Report:
    """What the release check lists: classes no reader would honour, and pages a class policy withholds.

    Each list counts every page and names at most `REPORT_SAMPLE` of them.
    """

    counts: dict[str, int]
    untracked: tuple[str, ...]  # classified pages outside the graph
    unresolved: tuple[str, ...]  # proven unresolved: a legacy claim awaits the owner, or an input is unknown
    stale: tuple[str, ...]  # rewritten with no carried proof and no pending work to derive one


REPORT_SAMPLE = 20

_STALE = (
    "FROM page_sensitivity AS held "
    "CROSS JOIN store_page_lifetimes AS live ON live.identity = held.identity "
    "CROSS JOIN store_pages AS page INDEXED BY store_pages_meta ON page.path = live.path "
    "WHERE (held.path != live.path OR held.page_revision != page.revision) AND NOT EXISTS ("
    "SELECT 1 FROM lineage_pending AS pending CROSS JOIN lineage_head AS head "
    "WHERE pending.identity = held.identity AND pending.generation <= head.generation + 1)"
)


def report(conn: Connection, *, own_field: str, floor_field: str, is_graph_page) -> Report:
    """Read the release check's counts and samples in one pinned snapshot. It scans the store, so it serves
    diagnostics only."""
    if not conn.in_transaction:
        raise ValueError("Sensitivity reads require a pinned store snapshot.")
    untracked: list[str] = []
    outside = 0
    # Graph membership is a path rule in code, so the scan streams and keeps only the sample.
    for (path,) in conn.execute(
        "SELECT path FROM store_pages WHERE path LIKE '%.md' AND (json_extract(frontmatter_json, ?) IS NOT NULL "
        "OR json_extract(frontmatter_json, ?) IS NOT NULL) ORDER BY path",
        (f'$."{own_field}"', f'$."{floor_field}"'),
    ):
        if not is_graph_page(path):
            outside += 1
            if len(untracked) < REPORT_SAMPLE:
                untracked.append(path)
    unresolved_count, = conn.execute("SELECT count(*) FROM page_sensitivity WHERE effective IS NULL").fetchone()
    unresolved = tuple(path for (path,) in conn.execute(
        "SELECT path FROM page_sensitivity WHERE effective IS NULL ORDER BY path LIMIT ?", (REPORT_SAMPLE,)))
    stale_count, = conn.execute(f"SELECT count(*) {_STALE}").fetchone()
    stale = tuple(path for (path,) in conn.execute(
        f"SELECT live.path {_STALE} ORDER BY live.path LIMIT ?", (REPORT_SAMPLE,)))
    counts = {"untracked": outside, "unresolved": unresolved_count, "stale": stale_count}
    return Report(counts, tuple(untracked), unresolved, stale)
