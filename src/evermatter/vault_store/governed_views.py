"""The governed page views: what a store connection may read of the pages, as the bound admitted view releases it.

OpenSpec join-page-visibility-in-the-store, D6. Each plain store reader creates TEMP views when it opens,
before `PRAGMA query_only=ON` refuses DDL. An inner view with a random name per connection does the base
read: each page, and its level for the caller. The public names wrap it and cut it by level.

The level is SQL: a page's row is one index probe, its scope set's level and an override's level are joins to
two small tables that the admitted view hands over as JSON, once for each statement. Python runs for a page
only on the stale route (a simple page whose row fails only the epoch check), where it evaluates the page's
stored subject, and for a restricted caller while the access file excludes something, where it
checks each page that a statement decides (`exomem_recall_excluded`). The functions read the
connection's slot, which holds the admitted view that the request bound. They never answer from an
unbound connection: they raise, so a missing binding shows as a failure and never as an empty
result.

The functions live for the connection and the binding for one request, so a pooled connection serves many
requests with its views and its cached statements untouched, and the request decides who sees what. No
function is declared deterministic, because its answer follows the request's binding: SQLite may keep the
result of a deterministic call with constant arguments in a prepared statement, and a pooled connection
would then serve one request's answer to the next. A plain function inside an uncorrelated subquery or a
materialized CTE still runs once for each statement.
"""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from ..governance.admitted_view import PageCut
    from ..governance.policy import Policy

#: The columns that identify and describe a stored page; no view exposes the body.
META_COLUMNS = "path, revision, sha256, size, mtime_ns, frontmatter_json"
#: A pinned trusted reader can use the address to open a bounded read of the same page body.
_TRUSTED_META_COLUMNS = f"{META_COLUMNS}, rowid AS store_rowid"
#: The covering index that serves them without reading the body.
META_INDEX = "store_pages_meta"
#: The floors a page cut is read at (D9), each with the level its view starts at: `find` admission and its ranking
#: lanes take the named pages, and a reader that serves text or ranks passages takes the released ones. A floor's view
#: keeps the pages at or above its level, and `page_cut` keeps the same pages in one read.
_CUT_FLOORS = {"named_pages": "named", "released_pages": "released"}
CUT_FLOORS = frozenset(_CUT_FLOORS)
#: The public views: each one's columns and its cut by level (`{named}`, `{released}`, `{full}` are the level floors).
#: A public view reads only the connection's inner view, never a table: the store guard relies on that.
_PUBLIC = {
    "named_pages": ("path, level", f"level >= {{{_CUT_FLOORS['named_pages']}}}"),
    "released_pages": (META_COLUMNS, f"level >= {{{_CUT_FLOORS['released_pages']}}}"),
    "full_pages": (META_COLUMNS, "level = {full}"),
    "notice_pages": ("path, level", "level >= {named} AND level < {released}"),
}
_NODE_COLUMNS = (
    "node_key", "kind", "path", "title", "source_hash", "exomem_id",
    "page_type", "origin_date", "updated_date",
)
_DERIVED = {
    "released_nodes": (
        f"SELECT {', '.join(f'n.{column}' for column in _NODE_COLUMNS)} "
        "FROM graph_nodes AS n JOIN released_pages AS p ON p.path = n.path "
        "WHERE (SELECT exomem_gv_fill()) IS NOT NULL OR (p.sha256 = n.source_hash "
        "AND NOT EXISTS (SELECT 1 FROM store_derivation_queue AS d "
        "WHERE d.path = n.path AND d.failed_code IS NULL))"
    ),
    "released_edges": (
        "SELECT e.edge_key, e.src_key, e.dst_key, e.source_path "
        "FROM graph_edges AS e "
        "JOIN released_nodes AS s ON s.node_key = e.src_key "
        "JOIN released_nodes AS d ON d.node_key = e.dst_key "
        "JOIN released_pages AS a ON a.path = e.source_path"
    ),
    "released_links": (
        "SELECT d.source_path, d.lookup_key, d.raw_target, d.body_link "
        "FROM graph_dependencies AS d "
        "JOIN released_nodes AS n ON n.path = d.source_path AND n.kind = 'file'"
    ),
    "released_unit_parents": (
        "SELECT u.path, u.parent_ref FROM graph_parent_refs AS u "
        "JOIN released_pages AS p ON p.path = u.path"
    ),
    # A unit identity belongs to the page that holds it. An orphan unit, whose page is gone, is no caller's.
    "released_units": (
        "SELECT u.id, u.parent_path, u.parent_ref, u.anchor FROM store_unit_ids AS u "
        "JOIN released_pages AS p ON p.path = u.parent_path"
    ),
    "released_inbound": (
        "SELECT l.source_path, l.seq, l.line, l.context, l.raw_target, l.bucket_key "
        "FROM inbound_links AS l JOIN released_pages AS p ON p.path = l.source_path"
    ),
    "released_inbound_sources": (
        "SELECT s.path, s.stem FROM inbound_sources AS s JOIN released_pages AS p ON p.path = s.path"
    ),
}
PUBLIC_VIEWS = frozenset((*_PUBLIC, *_DERIVED))
#: The trusted views, by the name a reader asks for: what each reads whole, for governance kernel reads, background
#: builders and the byte chokepoint, which no request's visibility cuts. A view joins when a reader that no governed
#: view can serve needs it; each costs a statement at every connection open. `store_pages_meta` keeps the covering
#: index that metadata reads use, so they never touch a body.
TRUSTED_SOURCES = {
    "store_pages": "SELECT * FROM store_pages WHERE path = path",
    "store_pages_meta": f"SELECT {_TRUSTED_META_COLUMNS} FROM store_pages INDEXED BY {META_INDEX} WHERE path = path",
    "page_admission": "SELECT * FROM page_admission WHERE path = path",
    # The id index orders equal ids by rowid. The alias lets a keyed reader resume there.
    "identities": "SELECT *, rowid AS identity_rowid FROM identities WHERE path = path",
    "prior_paths": "SELECT * FROM prior_paths WHERE path = path",
    # A keyed reader may need unowned candidates or metadata of already admitted graph nodes.
    "graph_nodes": f"SELECT {', '.join(_NODE_COLUMNS)} FROM graph_nodes WHERE node_key = node_key",
    # Whole node rows, the text and metadata of units included. An owner producer (the dreamer) filters what it serves
    # after, and a restricted reader cuts them with `Released.node`; the narrow `graph_nodes` above holds no text.
    "graph_node_rows": "SELECT * FROM graph_nodes WHERE node_key = node_key",
    # Edge metadata can be read by key after both ends and the author have been admitted. A trusted graph view names
    # its `rowid` column `rowid`, so a statement that orders or pages by it reads the same over the table and a view.
    "graph_edges": "SELECT rowid AS rowid, * FROM graph_edges WHERE edge_key = edge_key",
    "graph_dependencies": "SELECT rowid AS rowid, * FROM graph_dependencies WHERE source_path = source_path",
    # Owner diagnostics and keyed unowned candidates still need their indexed parent references.
    "graph_parent_refs": "SELECT * FROM graph_parent_refs WHERE path = path",
    # The keyed fallback identifies eligible unowned sources and preserves their release checks.
    "inbound_links": "SELECT * FROM inbound_links WHERE source_path = source_path",
    "inbound_sources": "SELECT * FROM inbound_sources WHERE path = path",
    # Owner readers, writers' existence checks and integrity proofs, and a caller's keyed reads that the per-path chain
    # decides after: the unit identities, their typed relationships and the unit-link rows read whole.
    "store_unit_ids": "SELECT * FROM store_unit_ids WHERE id = id",
    "store_unit_block_names": "SELECT * FROM store_unit_block_names WHERE path = path",
    "store_unit_block_conflicts": "SELECT * FROM store_unit_block_conflicts WHERE path = path",
    "store_relationships": "SELECT * FROM store_relationships WHERE id = id",
    "store_relationship_history": "SELECT * FROM store_relationship_history WHERE relationship_id = relationship_id",
    "store_unit_referrer_reviews": "SELECT * FROM store_unit_referrer_reviews WHERE source_path = source_path",
    "graph_unit_links": "SELECT * FROM graph_unit_links WHERE source_path = source_path",
    "graph_unit_categories": "SELECT * FROM graph_unit_categories WHERE path = path",
    "graph_dependency_coverage": (
        "SELECT rowid AS rowid, * FROM graph_dependency_coverage WHERE source_path = source_path"
    ),
    # SQLite takes `INDEXED BY` on a table and refuses it on a view, so a reader that must hold an index (a hub's
    # skewed statistics pick a scan otherwise) names a source that carries the hint. The key names no table.
    "graph_unit_links_by_target": (
        "SELECT * FROM graph_unit_links INDEXED BY idx_graph_unit_links_target WHERE source_path = source_path"
    ),
    "graph_unit_links_by_authored": (
        "SELECT * FROM graph_unit_links INDEXED BY idx_graph_unit_links_authored WHERE source_path = source_path"
    ),
    "graph_dependencies_by_fragment": (
        "SELECT * FROM graph_dependencies INDEXED BY idx_graph_fragment_dependencies WHERE source_path = source_path"
    ),
    "graph_edges_by_name_mention": (
        "SELECT rowid AS rowid, * FROM graph_edges INDEXED BY idx_graph_name_mentions WHERE edge_key = edge_key"
    ),
    "page_scope_set": "SELECT * FROM page_scope_set WHERE path = path",
    "scope_set": "SELECT * FROM scope_set WHERE scope_set_id = scope_set_id",
    "scope_set_queue": "SELECT * FROM scope_set_queue WHERE path = path",
    # The lexical catalogue (`lexstore`): its builders, writers' checks and the owner's reads, and a caller's reads that
    # a page cut or the per-path chain decides after. The full-text tables join a page or a unit by `rowid`.
    "pages": "SELECT rowid AS rowid, * FROM pages WHERE path = path",
    "wikilink_keys": "SELECT * FROM wikilink_keys WHERE path = path",
    "semantic_units": "SELECT rowid AS rowid, * FROM semantic_units WHERE parent_path = parent_path",
    "unit_row_keys": "SELECT * FROM unit_row_keys WHERE parent_path = parent_path",
    "unit_categories": "SELECT * FROM unit_categories WHERE parent_path = parent_path",
    "unit_revisions": "SELECT * FROM unit_revisions WHERE parent_path = parent_path",
    # A scope's page count (`read.recall_checkpoint`). Its filter names a column that both scope indexes hold, so each
    # count reads its scope's covering index; the whole-row source above reads every page row to test `path`.
    "pages_scopes": "SELECT in_kb, in_vault FROM pages WHERE mtime_ns = mtime_ns",
    # A child-existence probe (`emitted_parent_path = ? AND in_kb = 1`) holds in `pages_emitted_parent`, whose three
    # columns this source reads and filters on; with `path` in the filter the probe left its covering index.
    "pages_children": "SELECT emitted_parent_path, in_kb, in_vault FROM pages WHERE in_kb = in_kb",
    # The duplicate-group subqueries count a derived value in its own partial index, so each source filters on the
    # indexed value itself (a page with no value is no group member).
    "pages_payload_hashes": "SELECT payload_hash FROM pages WHERE payload_hash = payload_hash",
    "pages_source_urls": "SELECT source_url FROM pages WHERE source_url = source_url",
    # A bounded scan by row id, which the `(in_kb, mtime_ns)` index would sort whole.
    "pages_by_rowid": "SELECT rowid AS rowid, * FROM pages NOT INDEXED WHERE path = path",
    # An unranked unit read for a short list of parents, which reads each parent's units from the parent index.
    "semantic_units_by_parent": (
        "SELECT rowid AS rowid, * FROM semantic_units INDEXED BY semantic_units_parent WHERE parent_path = parent_path"
    ),
}
#: What a trusted name reads on a connection with no views, where a FROM clause names the table itself. A subquery
#: keeps the index hint and still takes an alias, which SQLite refuses after `INDEXED BY`.
UNGUARDED_SOURCES = {
    "store_pages_meta": f"(SELECT {_TRUSTED_META_COLUMNS} FROM store_pages INDEXED BY {META_INDEX})",
    # A trusted name that is no table: whole node rows are the table's own columns.
    "graph_node_rows": "graph_nodes",
    "graph_unit_links_by_target": "(SELECT * FROM graph_unit_links INDEXED BY idx_graph_unit_links_target)",
    "graph_unit_links_by_authored": "(SELECT * FROM graph_unit_links INDEXED BY idx_graph_unit_links_authored)",
    "graph_dependencies_by_fragment": (
        "(SELECT * FROM graph_dependencies INDEXED BY idx_graph_fragment_dependencies)"
    ),
    "graph_edges_by_name_mention": (
        "(SELECT rowid AS rowid, * FROM graph_edges INDEXED BY idx_graph_name_mentions)"
    ),
    "pages_scopes": "pages",
    "pages_children": "pages",
    "pages_payload_hashes": "pages",
    "pages_source_urls": "pages",
    "pages_by_rowid": "(SELECT rowid AS rowid, * FROM pages NOT INDEXED)",
    "semantic_units_by_parent": "(SELECT rowid AS rowid, * FROM semantic_units INDEXED BY semantic_units_parent)",
}


class GovernedViewUnbound(RuntimeError):
    """A governed read ran on a connection that no request bound, or with no governed views."""


class Admitted(Protocol):
    """What the views read of the bound admitted view (`governance.admitted_view.AdmittedView`)."""

    def ensure_built(self, conn: sqlite3.Connection) -> None: ...
    def require_built(self) -> None: ...
    def epoch(self) -> str: ...
    def fill(self) -> int | None: ...
    def set_levels(self) -> str: ...
    def overrides(self) -> str: ...
    def excludes(self) -> bool: ...
    def row_basis(self, compiled: Policy) -> tuple[str, Collection[str]] | None: ...
    def include_sensitivity(self) -> bool: ...
    def stale_level(self, path: str, subject: str, classes: str | None) -> int: ...
    def recall_excluded(self, path: str) -> bool: ...
    def parent_excluded(self, parent: str | None) -> bool: ...
    def cut(self, floor: str, read: Callable[[], dict[str, frozenset[str]]], store: tuple | None = None) -> PageCut: ...


class Slot:
    """What one connection keeps of its governed views: the admitted view that the request holding it has bound (or
    None), its governed inner names and its trusted view names by table."""

    __slots__ = ("admitted", "inner", "trusted", "derived")

    def __init__(self, inner: str, trusted: dict[str, str], derived: dict[str, str]) -> None:
        self.admitted: Admitted | None = None
        self.inner = inner
        self.trusted = trusted
        self.derived = derived


def _floor_levels() -> dict[str, int]:
    """The level at which each floor of `_PUBLIC` starts: a view keeps the pages at or above it."""
    from ..governance.egress import LEVEL_FULL, LEVEL_NOTICE, RELEASE_FLOOR

    return {"named": LEVEL_NOTICE, "released": RELEASE_FLOOR, "full": LEVEL_FULL}


def install(conn: sqlite3.Connection) -> None:
    """Create the connection's functions and views. Call it before `PRAGMA query_only=ON`."""
    from ..governance import page_admission, scope_sets
    from . import sensitivity_lineage

    # One draw of 8 random bytes for each name, not one draw per name: each draw is a system call that releases the
    # GIL, and each release convoys behind busy threads.
    drawn = secrets.token_hex(8 * (1 + len(TRUSTED_SOURCES) + len(_DERIVED)))
    tokens = iter(drawn[start:start + 16] for start in range(0, len(drawn), 16))
    inner = f"gv_{next(tokens)}_pages"
    slot = Slot(
        inner,
        {table: f"tv_{next(tokens)}_{table}" for table in TRUSTED_SOURCES},
        {view: f"gv_{next(tokens)}_{view}" for view in _DERIVED},
    )

    def bound() -> Admitted:
        admitted = slot.admitted
        if admitted is None:
            raise GovernedViewUnbound("no request has bound an admitted view to this connection")
        return admitted

    def gate() -> int:
        bound().require_built()
        return 1

    conn.create_function("exomem_gv_open", 0, gate)
    conn.create_function("exomem_gv_epoch", 0, lambda: bound().epoch())
    conn.create_function("exomem_gv_fill", 0, lambda: bound().fill())
    conn.create_function("exomem_gv_sets", 0, lambda: bound().set_levels())
    conn.create_function("exomem_gv_over", 0, lambda: bound().overrides())
    conn.create_function("exomem_gv_shut", 0, lambda: int(bound().excludes()))
    conn.create_function(
        "exomem_gv_stale", 3, lambda path, subject, classes: bound().stale_level(path, subject, classes),
    )
    conn.create_function("exomem_recall_excluded", 1, lambda path: int(bound().recall_excluded(path)))
    conn.create_function("exomem_parent_excluded", 1, lambda parent: int(bound().parent_excluded(parent)))
    # `ctl`, `lv` and `ov` are materialized once for each statement, and the joins to them are index probes (an
    # automatic index with a bloom filter), so a page that no override names and whose row answers runs no Python.
    # An unfiltered or withheld caller (`fill` set) probes no row at all. A row that fails only the epoch check
    # (D3 without check 2) is the stale route's: its page's stored subject, from `page_admission`, reaches
    # `exomem_gv_stale`; a page whose row fails any other check, or that has none, is at level 0.
    # `shut` says that the access file excludes something from this caller, and then a page that it
    # excludes is at level 0 before anything else decides it. Else no page asks (a CASE, since
    # SQLite may reorder the sides of an AND).
    # Each statement parses `exomem_gv_sets()` and `exomem_gv_over()` again; their size is bounded by the distinct
    # scope sets and the named exceptions, never by the number of pages.
    proof = scope_sets.proof_conditions("s", "p", None)
    # A statement that names a missing table fails whole, so a store without lineage tables passes no classes: the
    # stale route then holds a page unproven, which a class policy withholds and any other policy ignores.
    classes = "NULL"
    if sensitivity_lineage.owner_tables_present(conn):
        conn.create_function("exomem_gv_classes", 0, lambda: int(bound().include_sensitivity()))
        # The uncorrelated flag runs once on the stale route. CASE skips lineage probes under a plain policy.
        classes = f"CASE WHEN (SELECT exomem_gv_classes()) THEN {sensitivity_lineage.classes_sql('p.path', 'p.sha256')} END"
    views = [f"""CREATE TEMP VIEW "{inner}" AS
        WITH ctl(epoch, fill, shut) AS MATERIALIZED (
                 SELECT exomem_gv_epoch(), exomem_gv_fill(), exomem_gv_shut()),
             lv(id, level) AS MATERIALIZED (SELECT key, value FROM json_each((SELECT exomem_gv_sets()))),
             ov(path, level) AS MATERIALIZED (SELECT key, value FROM json_each((SELECT exomem_gv_over())))
        SELECT p.path, p.revision, p.sha256, p.size, p.mtime_ns, p.frontmatter_json,
               CASE
                 WHEN CASE WHEN (SELECT shut FROM ctl)
                           THEN exomem_recall_excluded(p.path) OR exomem_parent_excluded(s.inherit_path) END THEN 0
                 WHEN ov.path IS NOT NULL THEN ov.level
                 WHEN (SELECT fill FROM ctl) IS NOT NULL THEN (SELECT fill FROM ctl)
                 WHEN s.epoch = (SELECT epoch FROM ctl) THEN COALESCE(lv.level, 0)
                 WHEN f.subject IS NOT NULL THEN exomem_gv_stale(p.path, f.subject, {classes})
                 ELSE 0
               END AS level
        FROM store_pages AS p INDEXED BY {META_INDEX}
        LEFT JOIN ov ON ov.path = p.path
        LEFT JOIN page_scope_set AS s ON (SELECT fill FROM ctl) IS NULL AND {proof}
        LEFT JOIN lv ON lv.id = s.scope_set_id
        LEFT JOIN page_admission AS f
          ON s.epoch <> (SELECT epoch FROM ctl) AND f.path = p.path AND f.sha256 = p.sha256
         AND f.facts_version = {page_admission.FACTS_VERSION} AND f.simple = 1
        WHERE (SELECT exomem_gv_open())"""]
    levels = _floor_levels()
    for name, (columns, cut) in _PUBLIC.items():
        views.append(f'CREATE TEMP VIEW {name} AS SELECT {columns} FROM "{inner}" WHERE {cut.format(**levels)}')
    for view, name in slot.derived.items():
        views.append(f'CREATE TEMP VIEW "{name}" AS {_DERIVED[view]}')
        views.append(f'CREATE TEMP VIEW "{view}" AS SELECT * FROM "{name}"')
    for table, name in slot.trusted.items():
        # Each source filters on a key column, so a count or an existence test over the view names the view to the
        # store guard; with none, SQLite flattens the view and probes the table with no column and no view name. The
        # filter must be one SQLite cannot drop: `path IS NOT NULL` folds away on a key it knows is never NULL.
        views.append(f'CREATE TEMP VIEW "{name}" AS {TRUSTED_SOURCES[table]}')
    # One script, not one `execute` for each view: `execute` releases the GIL around a statement's prepare and again
    # around each step, and each release convoys behind busy threads; the script releases it once for each statement.
    # Every caller installs on a new connection with no open transaction, so the script's leading COMMIT never runs.
    conn.executescript(";\n".join(views))
    conn.governed_slot = slot  # type: ignore[attr-defined] - a store connection class carries the slot


def bind(conn: sqlite3.Connection, admitted: Admitted) -> Admitted | None:
    """Bind `admitted` to `conn` for the request that holds it, and return what was bound before.

    A connection with no governed views (a head reader, a test's own) takes no binding.
    """
    slot = getattr(conn, "governed_slot", None)
    if slot is None:
        return None
    previous, slot.admitted = slot.admitted, admitted
    return previous


def restore(conn: sqlite3.Connection, previous: Admitted | None) -> None:
    """End a binding: put back what `bind` returned, so a nested scope leaves its outer one standing."""
    slot = getattr(conn, "governed_slot", None)
    if slot is not None:
        slot.admitted = previous


def bound(conn: sqlite3.Connection) -> Admitted | None:
    """Return the admitted view held by this connection's request."""
    slot = getattr(conn, "governed_slot", None)
    return None if slot is None else slot.admitted


def admission_rows_behind(conn: sqlite3.Connection) -> bool:
    """Whether the owner pass has yet to write the scope-set and admission rows that the views and the admitted view's
    build read: it backfills them after an upgrade, and until then no governed statement can run."""
    from . import rederive

    return rederive.owner_schema_behind(conn, required_version=rederive.SCOPE_SETS_OWNER_VERSION)


def decides_by_page(conn: sqlite3.Connection) -> bool:
    """Whether `conn`'s bound view decides its pages one by one, built if it was not.

    A view that withholds every page at once (a caller that it cannot decide, tombstones or a connector boundary that
    it cannot read) gives a governed reader no page-by-page answer, so that reader keeps its own filter. So does a
    store whose admission rows are behind (`admission_rows_behind`).
    """
    from ..governance.egress import DISCLOSURE_MIN

    if admission_rows_behind(conn):
        return False
    return ready(conn).governed_slot.admitted.fill() != DISCLOSURE_MIN  # type: ignore[attr-defined]


def unfiltered(conn: sqlite3.Connection) -> bool:
    """Whether `conn`'s bound caller reads every page that the store holds at full release, so it takes no cut."""
    from ..governance.egress import LEVEL_FULL

    return decides_by_page(conn) and conn.governed_slot.admitted.fill() == LEVEL_FULL  # type: ignore[attr-defined]


def page_cut(conn: sqlite3.Connection, floor: str) -> PageCut | None:
    """The request's page cut at `floor` for `conn`'s bound caller, or None when a sidecar reader keeps its own filter.

    One statement reads the cut of every floor, once for each request (`AdmittedView.cut`), and decides each page's
    level once: a stale page's level is a call into Python (D4), so a request that takes both floors (a restricted
    unit `find`) pays it once and not once for each floor. A later request reuses the cuts while the store's stamp,
    the view's levels and the stale route's caller terms stay the same. An unfiltered caller takes no cut, and nor
    does a view that `decides_by_page` refuses: while admission rows are behind, or when the view withholds every
    page at once, the reader filters as it did before the cut.
    """
    from ..collection_store import schema
    from ..governance.egress import LEVEL_FULL
    from . import rederive, sensitivity_lineage

    if floor not in CUT_FLOORS:
        raise ValueError(f"no page cut is read at {floor!r}")
    if not decides_by_page(conn):
        return None
    admitted = conn.governed_slot.admitted  # type: ignore[attr-defined] - `decides_by_page` built it
    if admitted.fill() == LEVEL_FULL:
        return None
    # What names the rows that the cut reads: the revision moves on a commit, derivation or registry batch, the
    # scope-pass count on its batches, `changed_at` when the store is set up again, and the instance names the store.
    # A restore over the same file can repeat all four; the token, which each revision move draws at random, cannot.
    # The pages stamp moves when the lineage tick spreads a class to pages whose bytes did not move.
    store = conn.execute(
        "SELECT revision, changed_at, (SELECT value FROM store_meta WHERE key = ?), "
        "(SELECT value FROM store_meta WHERE key = ?), (SELECT value FROM store_meta WHERE key = ?), "
        "CASE WHEN ? THEN (SELECT value FROM store_meta WHERE key = ?) END FROM store_mode WHERE id = 1",
        (rederive.SCOPE_ROWS, schema.META_INSTANCE_ID, schema.META_REVISION_TOKEN,
         admitted.include_sensitivity(), sensitivity_lineage.PAGES_STAMP),
    ).fetchone()

    def read() -> dict[str, frozenset[str]]:
        # The inner view, which every public view cuts: a public view computes a selected `level` again for each row
        # that its filter keeps, so each floor here keeps the levels at or above its start, as that filter does.
        inner = conn.governed_slot.inner  # type: ignore[attr-defined] - `decides_by_page` found the slot
        rows = conn.execute(f'SELECT path, level FROM "{inner}"').fetchall()  # noqa: S608 - the connection's own view
        starts = _floor_levels()
        return {
            cut_floor: frozenset(path for path, level in rows if level >= starts[name])
            for cut_floor, name in _CUT_FLOORS.items()
        }

    return admitted.cut(floor, read, None if store is None else tuple(store))


def ready(conn: sqlite3.Connection) -> sqlite3.Connection:
    """`conn`, with its bound admitted view built, ready for a statement over the governed views."""
    slot = getattr(conn, "governed_slot", None)
    if slot is None or slot.admitted is None:
        raise GovernedViewUnbound("this connection has no admitted view bound; read inside a request")
    slot.admitted.ensure_built(conn)
    return conn
