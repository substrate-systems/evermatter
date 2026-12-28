"""Stored scope sets: the scopes each page belongs to, kept beside its bytes.

OpenSpec join-page-visibility-in-the-store, D1 to D3. A row says which scopes the membership kernel
gave one page under one epoch: the inputs of the stored set that no page's bytes carry. The rows
hold no caller verdict. A reader answers from a row only while the currency proof holds
(`proof_conditions`), and takes the set from the kernel again when it does not.

The derivation writes a row where it writes the admission facts, through the unchanged kernel:
`evaluate_subject` for a plain page, `evaluate_snapshot` for a part or a frame, which reads its
parent. A container child, a part or a frame whose parent is no plain page, a RAW-marked page and
any other page whose facts are not simple get no row; they are the named exceptions of D4.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .. import find_corpus, layout, state_paths
from ..find_types import ParsedPage
from ..kbdir import managed_join
from ..published_admission import request_decisions
from ..vault_store import sensitivity_lineage
from . import connector_boundary, membership, page_admission, policy, raw_protection, trusted_views

log = logging.getLogger(__name__)

#: Bump when the row shape or the rule that derives a row changes without a release: it moves every epoch.
VERSION = 1

#: The two states of a row, a closed set that the table's CHECK constraint fixes.
RESOLVED = "resolved"
UNRESOLVED = "unresolved"

#: The tables of this owner object, for the callers that create, copy, compare or drop them as one.
TABLES = ("scope_set", "page_scope_set", "scope_set_queue")


def create_schema(conn: sqlite3.Connection) -> None:
    """Create the three tables, inside the caller's transaction."""
    conn.execute("""CREATE TABLE IF NOT EXISTS scope_set(
        scope_set_id TEXT PRIMARY KEY,
        scope_ids TEXT NOT NULL UNIQUE
    )""")
    conn.execute(f"""CREATE TABLE IF NOT EXISTS page_scope_set(
        path TEXT PRIMARY KEY,
        sha256 TEXT NOT NULL,
        epoch TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('{RESOLVED}', '{UNRESOLVED}')),
        scope_set_id TEXT,
        inherit_path TEXT,
        inherit_sha256 TEXT,
        sensitivity_generation INTEGER,
        CHECK((state = '{RESOLVED}') = (scope_set_id IS NOT NULL))
    )""")
    # The children of one parent queue when it changes; the pass walks them in this order.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS page_scope_set_inherit ON page_scope_set(inherit_path, path) "
        "WHERE inherit_path IS NOT NULL"
    )
    # The pass retries unresolved rows without reading every row of the table.
    conn.execute(
        f"CREATE INDEX IF NOT EXISTS page_scope_set_unresolved ON page_scope_set(path) WHERE state = '{UNRESOLVED}'"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS scope_set_queue(path TEXT PRIMARY KEY)")


@dataclass(frozen=True, slots=True)
class Basis:
    """What one derivation or one pass batch reads once: the policy and the epoch."""

    policy: policy.Policy
    epoch: str

    @property
    def blocked(self) -> bool:
        """A blocked policy compiles with no scopes, so a set derived under it would mean nothing."""
        return self.policy.blocked


def current_basis(root: Path, compiled: policy.Policy | None = None) -> Basis | None:
    """The basis for `root` now, or None when an input of the epoch cannot be read.

    The epoch digests only the inputs of a stored set (D2): the release, `VERSION`, `FACTS_VERSION`,
    the kernel's `subject_inputs` (which carry the policy fingerprint, `policy.BLOCKED_FINGERPRINT`
    while the policy is blocked, so a recovery moves the epoch). Recall exclusion is not stored: a later
    reader decides it from the access file at read time. A session grant, a caller's purpose and a
    tombstone are applied per request and are not here. A caller that holds the request's policy compile passes
    it as `compiled`, so the epoch and the levels come from one compile.
    """
    from .. import __version__

    if compiled is None:
        compiled = policy.load(root)
    try:
        # The resolved root, as the store's state key uses: another spelling of the same vault
        # (a symlink, a relative path) must not move the epoch and re-derive every row.
        inputs = membership.subject_inputs(state_paths.resolved_vault_path(root), compiled)
    except connector_boundary.BoundaryUnavailable:
        return None
    epoch = hashlib.sha256(json.dumps(
        [__version__, VERSION, page_admission.FACTS_VERSION, [_digestible(part) for part in inputs]],
    ).encode()).hexdigest()
    return Basis(compiled, epoch)


def _digestible(part: object) -> object:
    """An input of the epoch as JSON: the areas that a `root` vault reads its path selectors with are their sorted names."""
    return sorted(part.names) if isinstance(part, layout.Areas) else part


def _set_id(scope_ids: frozenset[str]) -> tuple[str, str]:
    """The canonical text of a set and its identity, a digest of that text so two derivations agree."""
    text = json.dumps(sorted(scope_ids), separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest(), text


@dataclass(frozen=True, slots=True)
class _Row:
    state: str
    scope_ids: frozenset[str] | None
    inherit_path: str | None = None
    inherit_sha256: str | None = None


def _parent_sha256(root: Path, parent: str) -> str | None:
    """The hash of the parent's bytes as the store holds them, else as the file holds them; None when it has none."""
    from ..vault_store import read

    try:
        meta = read.owned_meta(root, parent)
    except FileNotFoundError:
        return None
    if meta is not None:
        return meta.sha256
    snapshot = find_corpus.read_page_snapshot(root / parent, root)
    return None if snapshot is None else hashlib.sha256(snapshot.data).hexdigest()


def _inheriting_row(
    conn: sqlite3.Connection, root: Path, parent: str, page: ParsedPage, raw: bytes, compiled: policy.Policy,
) -> _Row | None:
    """The row of a part or a frame, or None when its parent is no plain page, which is a named exception.

    Everything the row takes from the parent follows from the parent's bytes at one hash: the fact
    that the parent is plain, and the scopes that the kernel reads. The row records that hash, so
    `_queue_children` knows a child by it.
    """
    before = _parent_sha256(root, parent)
    facts = conn.execute(
        "SELECT simple FROM page_admission WHERE path = ? AND sha256 = ? AND facts_version = ?",
        (parent, before, page_admission.FACTS_VERSION),
    ).fetchone()
    if facts is None:
        # The parent has no facts for its bytes yet: a child derived before its parent, whose derivation queues it.
        return _Row(UNRESOLVED, None, parent)
    if not facts[0]:
        return None
    try:
        scopes = membership.evaluate_snapshot(page, compiled, content_hash=hashlib.sha256(raw).hexdigest())
    except membership.MembershipUnresolved:
        return _Row(UNRESOLVED, None, parent, before)
    # The kernel read the parent on its own: the row is current only when the parent held still around that read.
    if before is None or before != _parent_sha256(root, parent):
        return _Row(UNRESOLVED, None, parent, before)
    return _Row(RESOLVED, scopes, parent, before)


def _derive(
    conn: sqlite3.Connection, root: Path, path: str, raw: bytes, page: ParsedPage | None, basis: Basis,
) -> _Row | None:
    """The page's row, or None for a named exception."""
    parents = page_admission.scope_parents(path, raw, page)
    if parents is None or page is None or raw_protection.marked(path):
        return None
    try:
        if parents:
            return _inheriting_row(conn, root, parents[0], page, raw, basis.policy)
        classes = membership.effective_classes(root, path, basis.policy, hashlib.sha256(raw).hexdigest())
        subject = replace(membership.markdown_subject(page), sensitivity=classes)
        return _Row(RESOLVED, membership.evaluate_subject(root, subject, basis.policy))
    except membership.MembershipUnresolved:
        return _Row(UNRESOLVED, None)


def _write_row(conn: sqlite3.Connection, path: str, sha256: str, row: _Row, basis: Basis) -> None:
    """Replace the page's row with `row`, adding its set to `scope_set` when it is new."""
    set_id = None
    if row.scope_ids is not None:
        set_id, text = _set_id(row.scope_ids)
        conn.execute("INSERT OR IGNORE INTO scope_set(scope_set_id, scope_ids) VALUES (?, ?)", (set_id, text))
    # Only a class policy reads lineage into the set, so only its rows record the generation they read (doctor's check).
    generation = sensitivity_lineage.generation(conn, path) if basis.policy.class_scope_ids else None
    conn.execute(
        "INSERT OR REPLACE INTO page_scope_set(path, sha256, epoch, state, scope_set_id, inherit_path, "
        "inherit_sha256, sensitivity_generation) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (path, sha256, basis.epoch, row.state, set_id, row.inherit_path, row.inherit_sha256, generation),
    )


def replace_row(
    conn: sqlite3.Connection, root: Path, path: str, raw: bytes | None, page: ParsedPage | None,
    basis: Basis | None,
) -> None:
    """Replace the page's row, or remove it with its queue entry, and queue the children that a change of it reaches.

    A page's own derivation never takes its queue entry away: only the pass does, once it has derived
    the page against the parent as committed. A derivation that cannot write a row queues the page
    instead, so that the pass derives it. A blocked policy writes no row and queues the page too: a
    policy that recovers to the content it had before the block gives the epoch the pass already
    finished, so the queue is what makes the pass derive the page then.
    """
    _queue_children(conn, path, None if raw is None else hashlib.sha256(raw).hexdigest())
    conn.execute("DELETE FROM page_scope_set WHERE path = ?", (path,))
    if raw is None:
        conn.execute("DELETE FROM scope_set_queue WHERE path = ?", (path,))
        return
    if basis is None or basis.blocked:
        conn.execute("INSERT OR IGNORE INTO scope_set_queue(path) VALUES (?)", (path,))
        return
    refresh_row(conn, root, path, raw, page, basis)


def _queue_children(conn: sqlite3.Connection, path: str, sha256: str | None) -> None:
    """Queue the children of the page at `path` whose rows its derivation at `sha256` makes old, before that row goes.

    A child takes two things from its parent, and both follow from the parent's bytes
    (`_inheriting_row`): the scopes that the kernel reads, and the fact that the parent is plain. So
    a derivation of the bytes a child was derived against queues nothing, and a registry pass leaves
    every child answering.
    """
    conn.execute(
        "INSERT OR IGNORE INTO scope_set_queue(path) SELECT path FROM page_scope_set "
        "WHERE inherit_path = ?1 AND inherit_sha256 IS NOT ?2",
        (path, sha256),
    )
    # A child gets no row while its parent is no plain page, so no row names that parent. Such a child is
    # owed a row once the parent's fact stops saying so, and is found by where it sits. A parent that held
    # a plain set had no such child.
    was_plain = conn.execute(
        "SELECT 1 FROM page_scope_set WHERE path = ? AND state = ? AND inherit_path IS NULL", (path, RESOLVED)
    ).fetchone()
    facts = conn.execute(
        "SELECT simple FROM page_admission WHERE path = ? AND facts_version = ?", (path, page_admission.FACTS_VERSION)
    ).fetchone()
    if was_plain is not None or (facts is not None and not facts[0]):
        return
    for folder in membership.inheriting_folders(path):
        # "/" sorts immediately before "0": the range is the pages below the folder.
        conn.execute(
            "INSERT OR IGNORE INTO scope_set_queue(path) SELECT p.path FROM store_pages p "
            "WHERE p.path >= ?1 AND p.path < ?2 "
            "AND NOT EXISTS (SELECT 1 FROM page_scope_set s WHERE s.path = p.path)",
            (folder + "/", folder + "0"),
        )


def refresh_row(
    conn: sqlite3.Connection, root: Path, path: str, raw: bytes, page: ParsedPage | None, basis: Basis,
) -> None:
    """Derive the page's row again from its bytes, leaving the queue to the caller.

    The pass calls it for a page whose bytes did not change; the page's children then keep their rows.
    """
    conn.execute("DELETE FROM page_scope_set WHERE path = ?", (path,))
    row = _derive_safely(conn, root, path, raw, page, basis)
    if row is not None:
        _write_row(conn, path, hashlib.sha256(raw).hexdigest(), row, basis)


def _derive_safely(
    conn: sqlite3.Connection, root: Path, path: str, raw: bytes, page: ParsedPage | None, basis: Basis,
) -> _Row | None:
    try:
        return _derive(conn, root, path, raw, page, basis)
    except Exception:  # noqa: BLE001 - one page's kernel error must fail neither its own derivation nor the batch it is in
        return _failed(path)


def _failed(path: str) -> _Row:
    """The row of a page whose derivation raised: unresolved, so the pass tries it again, and logged at each try."""
    log.warning("the scope set of %s could not be derived; its row stays unresolved", path, exc_info=True)
    return _Row(UNRESOLVED, None)


def refresh_from_facts(
    conn: sqlite3.Connection, root: Path, path: str, sha256: str, subject_text: str, basis: Basis,
) -> None:
    """Derive a plain page's row from the admission facts that describe its bytes, which reads no page.

    The facts hold exactly the subject that `markdown_subject` gives the parsed page, so this row
    equals the one `replace_row` derives from the bytes. A malformed fact or a kernel error leaves the
    row unresolved. The retry reads the facts again, not the bytes: a malformed fact keeps the row
    unresolved until the page's own derivation writes its facts anew.
    """
    try:
        classes = membership.effective_classes(root, path, basis.policy, sha256)
        subject = page_admission.decode_subject(subject_text, path, classes)
        row = _Row(RESOLVED, membership.evaluate_subject(root, subject, basis.policy))
    except membership.MembershipUnresolved:
        row = _Row(UNRESOLVED, None)
    except Exception:  # noqa: BLE001 - one page's kernel error or malformed fact must not fail the batch or the migration it is in
        row = _failed(path)
    _write_row(conn, path, sha256, row, basis)


def parsed_page(root: Path, path: str, raw: bytes) -> ParsedPage | None:
    """The page as the derivation parses it, which is the parse that `page_admission.derive_files` uses."""
    if not path.lower().endswith(".md"):
        return None
    return find_corpus.parse_page(root / path, 0, root, content=raw, resolved_relative=path)


def prune(conn: sqlite3.Connection) -> None:
    """Drop the sets that no row names, so the table holds what one derivation from the files holds."""
    conn.execute(
        "DELETE FROM scope_set WHERE scope_set_id NOT IN "
        "(SELECT DISTINCT scope_set_id FROM page_scope_set WHERE scope_set_id IS NOT NULL)"
    )


def derive_files(
    root: Path, conn: sqlite3.Connection, *, stored_bytes: Callable[[str], bytes | None] | None = None,
) -> None:
    """Migration and verification derive the rows of the owned files after `page_admission.derive_files`.

    A plain page takes the facts that table holds; any other page is read and parsed, because a part
    or a frame reads its parent and a named exception is decided from the bytes. Every row is derived
    against the facts as they stand, so nothing is queued. Without a basis, or under a blocked policy,
    no row can be written and the pass derives them all later. ``stored_bytes`` gives the bytes of a
    page whose file is not the stored page, read in their place, and None for any other page.
    """
    basis = current_basis(root)
    if basis is None or basis.blocked:
        return
    facts = conn.execute(
        "SELECT path, sha256, facts_version, simple, subject FROM page_admission ORDER BY path"
    ).fetchall()
    membership.prefetch_classes(root, (row[0] for row in facts), basis.policy)
    for path, sha256, version, simple, subject in facts:
        if simple and version == page_admission.FACTS_VERSION:
            refresh_from_facts(conn, root, path, sha256, subject, basis)
            continue
        raw = stored_bytes(path) if stored_bytes is not None else None
        if raw is None:
            raw = (root / path).read_bytes()
        refresh_row(conn, root, path, raw, parsed_page(root, path, raw), basis)


def proof_conditions(
    row: str, page: str, epoch: str | None, *, pages: str = "store_pages", queue: str = "scope_set_queue",
) -> str:
    """The currency proof (D3), checks 1, 2, 3 and 5, as SQL conditions of the row `row` against the page `page`.

    `epoch` is the SQL expression that names the request's epoch. `None` leaves check 2 out: the stale route
    (D4) reads the rows that fail only that check. This is the one definition of the proof: `current_rows`
    joins on it and a governed view joins on it, so the two cannot drift. Check 4 needs the sensitivity
    change's published generations, which a caller of `current_rows` names. `pages` and `queue` name the
    sources of the parent and queue checks: the inner view reads the tables, and any other reader a trusted view.
    """
    current = "" if epoch is None else f"AND {row}.epoch = {epoch} "
    return (
        f"{row}.path = {page}.path AND {row}.sha256 = {page}.sha256 AND {row}.state = '{RESOLVED}' "
        f"{current}"
        f"AND ({row}.inherit_path IS NULL OR EXISTS ("
        f"SELECT 1 FROM {pages} parent "
        f"WHERE parent.path = {row}.inherit_path AND parent.sha256 = {row}.inherit_sha256)) "
        f"AND NOT EXISTS (SELECT 1 FROM {queue} q WHERE q.path = {row}.path)"
    )


def _current_rows_sql(conn: sqlite3.Connection) -> str:
    rows, pages, queue = (trusted_views.source(conn, table) for table in ("page_scope_set", "store_pages",
                                                                         "scope_set_queue"))
    return f"""
SELECT s.path, s.scope_set_id, s.sensitivity_generation
FROM {rows} s
JOIN {pages} p ON {proof_conditions("s", "p", "?2", pages=pages, queue=queue)}
WHERE s.path IN (SELECT value FROM json_each(?1))
"""  # noqa: S608 - the sources are trusted view names

# The pages that a request decides by the per-path chain: D4's named exceptions, found from the facts.
# A page with no row is a named exception when its current facts say it is no plain page (a container child,
# a bridge, a RAW-marked page, a part or a frame whose parent is no plain page, ...). A page with no row that
# the facts call plain, or that has no current facts, is awaiting its derivation and is absent, as is one that
# the queue or a pending intent names. A page whose intent failed is a named exception whatever its row says:
# the failure leaves its facts old, so its bytes decide it.
_NAMED_EXCEPTIONS = """
SELECT f.path
FROM {page_admission} f
JOIN {store_pages} p ON p.path = f.path AND p.sha256 = f.sha256
WHERE f.facts_version = ?1 AND f.simple = 0
  AND NOT EXISTS (SELECT 1 FROM {page_scope_set} s WHERE s.path = f.path)
  AND NOT EXISTS (SELECT 1 FROM {scope_set_queue} q WHERE q.path = f.path)
  AND NOT EXISTS (SELECT 1 FROM store_derivation_queue d WHERE d.path = f.path AND d.failed_code IS NULL)
UNION
SELECT d.path
FROM store_derivation_queue d
JOIN {store_pages} p ON p.path = d.path
WHERE d.failed_code IS NOT NULL
"""


def named_exception_paths(conn: sqlite3.Connection) -> frozenset[str]:
    """The stored pages that no row answers for and that the per-path chain decides, at `conn`'s snapshot (D4).

    One statement over the facts and the derivation queue: it reads no page and decides no caller.
    """
    sources = {
        table: trusted_views.source(conn, table)
        for table in ("page_admission", "store_pages", "page_scope_set", "scope_set_queue")
    }
    sql = _NAMED_EXCEPTIONS.format(**sources)
    return frozenset(path for (path,) in conn.execute(sql, (page_admission.FACTS_VERSION,)))


def owner_only_paths(conn: sqlite3.Connection) -> frozenset[str]:
    """The stored pages that only the owner may know of, whatever their rows say, at `conn`'s snapshot: the import reports and
    the files of a pack operation.

    The name alone decides them (`raw_protection.owner_only`), so a restricted caller's view asks nothing more of them.
    The range takes `_Adoption` and `_Packs` in every letter case, because that rule reads a name without its case.
    """
    named = conn.execute(
        f"SELECT path FROM {trusted_views.source(conn, 'store_pages')} WHERE path >= ? AND path < ?",  # noqa: S608
        (managed_join("_A"), managed_join("_q")),
    )
    return frozenset(path for (path,) in named if raw_protection.owner_only(path))


def unresolved_paths(conn: sqlite3.Connection) -> frozenset[str]:
    """The stored pages whose row for their current bytes is unresolved, at `conn`'s snapshot."""
    rows, pages = (trusted_views.source(conn, table) for table in ("page_scope_set", "store_pages"))
    # The state is a literal, not a parameter, so the statement reads only the partial index's rows.
    return frozenset(path for (path,) in conn.execute(
        f"SELECT s.path FROM {rows} s JOIN {pages} p ON p.path = s.path AND p.sha256 = s.sha256 "  # noqa: S608
        f"WHERE s.state = '{UNRESOLVED}'"
    ))


@dataclass(frozen=True, slots=True)
class CurrentRow:
    """One page's stored scope set, proven current."""

    scope_set_id: str


def current_rows(
    conn: sqlite3.Connection, epoch: str, paths: Sequence[str], *,
    published_generation: Mapping[str, int] | None = None,
) -> dict[str, CurrentRow]:
    """The pages among `paths` whose stored row answers at `conn`'s snapshot, by path.

    A row answers only while all five checks hold: (1) its path and hash match `store_pages`,
    (2) its epoch is `epoch`, (3) its inherited parent still has the hash it was derived against,
    (4) under a policy with a sensitivity selector, its sensitivity generation equals the page's
    published one, and (5) the path is not in `scope_set_queue`. A caller under such a selector
    passes `published_generation`, the generation of every page outside the pending lineage set;
    a page that map omits fails check 4. A caller under no such selector passes None.
    """
    from ..vault_store import read

    found: dict[str, CurrentRow] = {}
    for start in range(0, len(paths), read.KEYS_PER_QUERY):
        chunk = list(paths[start:start + read.KEYS_PER_QUERY])
        for path, set_id, generation in conn.execute(_current_rows_sql(conn), (json.dumps(chunk), epoch)):
            if published_generation is not None and (
                generation is None or published_generation.get(path) != generation
            ):
                continue
            found[path] = CurrentRow(set_id)
    return found


@dataclass(frozen=True, slots=True)
class PlacedPage:
    """A plain page's stored scopes, proven current, with the hash and the size of the bytes that they describe."""

    scope_ids: frozenset[str]
    sha256: str
    size: int


def placed_pages(root: Path, paths: Sequence[str], compiled: policy.Policy) -> dict[str, PlacedPage]:
    """The plain pages among `paths` that their stored rows place under `compiled`, in the request's snapshot.

    It answers what `page_admission.scopes_many` answers for the same page, read from the row that the derivation
    wrote and not computed again from the page's facts and classes. It keeps memberships and never a verdict, and
    only in the request's memo. A graph read that binds the governed views (`graph_released.governed_reads`) has built
    the request's admitted view, and without one for this caller and this policy no row places a page
    (`AdmittedView.row_basis`). The view names the epoch that the rows must carry, and the pages that a row must not
    decide. Under a policy with a class selector a row counts only while the page's classes are proven and unchanged
    since the row was written. A part or a frame takes its scopes from its parent, so the per-path chain decides
    it, as it does every page that is left out here.
    """
    from ..vault_store import governed_views, read

    memo = read.request_memo(root)
    if memo is None:
        return {}
    with read.snapshot(root) as snapshot:
        conn = snapshot.connection
        view = governed_views.bound(conn)
        basis = None if view is None else view.row_basis(compiled)
        if basis is None or (compiled.class_scope_ids and not sensitivity_lineage.owner_tables_present(conn)):
            return {}
        epoch, excepted = basis
        # The epoch names the policy and every other input of the sets, and the memo is the snapshot's own.
        placed: dict[str, PlacedPage | None] = memo.setdefault((__name__, "placed", epoch), {})
        wanted = [path for path in dict.fromkeys(paths) if path not in placed]
        if wanted:
            # A graph read decides its pages in batches; the first batch reads the rows of every page that it named.
            named = () if (asked := request_decisions()) is None else asked.pending()
            wanted = list(dict.fromkeys([*wanted, *(path for path in named if path not in placed)]))
            placed.update(_placed(conn, read.owned_as_pages(root, wanted), wanted, epoch, compiled))
    return {
        path: found for path in paths if path not in excepted and (found := placed.get(path)) is not None
    }


def _placed(
    conn: sqlite3.Connection, pages: Mapping[str, bool], wanted: list[str], epoch: str, compiled: policy.Policy,
) -> dict[str, PlacedPage | None]:
    rows, meta, queue, sets = (
        trusted_views.source(conn, table)
        for table in ("page_scope_set", "store_pages_meta", "scope_set_queue", "scope_set")
    )
    names = {
        set_id: frozenset(json.loads(text))
        for set_id, text in conn.execute(f"SELECT scope_set_id, scope_ids FROM {sets}")  # noqa: S608
    }
    settled = (
        f"AND {sensitivity_lineage.settled_sql('s.path', 's.sha256', 's.sensitivity_generation')} "
        if compiled.class_scope_ids else ""
    )
    statement = (
        f"SELECT s.path, s.scope_set_id, p.sha256, p.size FROM {rows} s "  # noqa: S608 - trusted view names
        f"JOIN {meta} p ON {proof_conditions('s', 'p', '?2', pages=meta, queue=queue)} "
        f"WHERE s.path IN (SELECT value FROM json_each(?1)) AND s.inherit_path IS NULL {settled}"
    )
    found: dict[str, PlacedPage | None] = dict.fromkeys(wanted)
    for path, set_id, sha256, size in conn.execute(statement, (json.dumps(wanted), epoch)):
        if pages.get(path) and set_id in names:
            found[path] = PlacedPage(names[set_id], sha256, size)
    return found


def census(conn: sqlite3.Connection, root: Path, epoch: str) -> dict:
    """The counts of the measurement gate in D4: the distinct scope sets and the named exceptions.

    `pages` are the pages the store holds. `rows` are the stored rows at `epoch`, by state, and
    `other_epoch_rows` are the rows that an older epoch left for the pass. `distinct_scope_sets` counts
    the sets that resolved rows at `epoch` name. A page with no row is a named exception, counted by
    the reason that the derivation gives it (`page_admission.scope_reading`), or `raw_marked`, or
    `parent_not_simple` for a part or a frame whose parent's facts say it is no plain page, whatever
    makes it so, or `awaiting_derivation` when nothing but the pass is missing. `pages` is `rows` plus
    `other_epoch_rows` plus the exceptions.

    It reads each exception page once, so it belongs to a measurement run and never to a request.
    """
    states = dict(conn.execute("SELECT state, COUNT(*) FROM page_scope_set WHERE epoch = ? GROUP BY state", (epoch,)))
    distinct = conn.execute(
        "SELECT COUNT(DISTINCT scope_set_id) FROM page_scope_set WHERE epoch = ? AND state = ?", (epoch, RESOLVED)
    ).fetchone()[0]
    other = conn.execute("SELECT COUNT(*) FROM page_scope_set WHERE epoch != ?", (epoch,)).fetchone()[0]
    # The pages whose facts say they are no plain page: a child under one of them reads a chain, not a set.
    not_plain = {path for (path,) in conn.execute("SELECT path FROM page_admission WHERE simple = 0")}
    exceptions: Counter[str] = Counter()
    for path, body in conn.execute(
        "SELECT p.path, p.body FROM store_pages p LEFT JOIN page_scope_set s ON s.path = p.path "
        "WHERE s.path IS NULL ORDER BY p.path"
    ):
        parents, reason = page_admission.scope_reading(path, body, parsed_page(root, path, body))
        if reason:
            exceptions[reason] += 1
        elif raw_protection.marked(path):
            exceptions["raw_marked"] += 1
        elif parents and parents[0] in not_plain:
            exceptions["parent_not_simple"] += 1
        else:
            exceptions["awaiting_derivation"] += 1
    return {
        "epoch": epoch,
        "pages": conn.execute("SELECT COUNT(*) FROM store_pages").fetchone()[0],
        "rows": {RESOLVED: states.get(RESOLVED, 0), UNRESOLVED: states.get(UNRESOLVED, 0)},
        "other_epoch_rows": other,
        "distinct_scope_sets": distinct,
        "named_exceptions": {"total": sum(exceptions.values()), "by_kind": dict(sorted(exceptions.items()))},
    }
