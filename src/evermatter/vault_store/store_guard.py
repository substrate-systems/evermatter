"""The authorizer of the vault store's plain readers, in record mode, and the registry of the store file's tables.

OpenSpec join-page-visibility-in-the-store, D9. The guard catches honest mistakes by code in this repository. It is
not a security boundary, and it does not stop deliberate bypass by in-process code.

The static rules hold for every plain reader and never depend on the request, because SQLite authorizes a statement
when it prepares it and a pooled connection keeps its prepared statements across requests. A statement may select,
read, call a function, walk a recursive CTE, and begin or end a transaction. A PRAGMA passes only in a read-only form.
Everything else (DDL, ATTACH, a PRAGMA that writes) is refused. A statement that reads a table of the file under the
name of a public view, which only a CTE of that name does, is refused too.

A protected table (the registry says which) may be read only through the connection's inner view or a trusted view.
That rule is in record mode: a read from anywhere else is recorded while `recording()` runs, and refused only for a
table in `DENIED`. A table joins `DENIED` once its last reader has converted. Until then the recorded reads are
the list of readers still to convert.

The registry classifies every table of the store file. The schema walk (`unclassified`) fails on a table with no entry,
so a new table cannot join the store file without a decision about its guard.

Each entry also says whether the table is derived: whether the store or its owner pass fills it again from the other
tables. The replica leaves such a table of the Records schema empty (`schema.DERIVED_INDEX_TABLES`), and a carry of a
store starts it empty (OpenSpec remove-item-from-cloud-cell). `derived` is False unless an entry says otherwise, so a
new table is carried until its owner shows that it can be filled again.
"""

from __future__ import annotations

import sqlite3
import weakref
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from . import governed_views


@dataclass(frozen=True)
class Mapped:
    """A table whose pages a governed view releases; once `protected`, a read must go through that view."""

    view: str
    protected: bool = False
    derived: bool = False
    #: The columns that name the page or file a row belongs to. The row goes with that page, and with nothing else.
    pages: tuple[str, ...] = ()
    #: The column whose foreign key names the row that this row is a part of. The row goes with that row.
    part_of: str = ""


@dataclass(frozen=True)
class Excluded:
    """A table that the guard leaves alone, and why."""

    reason: str
    derived: bool = False
    pages: tuple[str, ...] = ()
    part_of: str = ""


def _mapped(view: str, *tables: str, protected: bool = False, derived: bool = False,
            pages: tuple[str, ...] = (), part_of: str = "") -> dict[str, Mapped]:
    return dict.fromkeys(tables, Mapped(view, protected, derived, pages, part_of))


def _excluded(reason: str, *tables: str, derived: bool = False, pages: tuple[str, ...] = (),
              part_of: str = "") -> dict[str, Excluded]:
    return dict.fromkeys(tables, Excluded(reason, derived, pages, part_of))


#: The inbound index's two tables. Its owned readers use governed views and its integrity checks use trusted views.
_INBOUND_TABLES = ("inbound_links", "inbound_sources")
#: The tables of the units, the typed relationships, the graph and its link rows, read through a governed view or a
#: trusted source (`governance.trusted_views`). Their registry entries below say which.
_UNIT_TABLES = ("store_unit_ids", "store_unit_block_names", "store_unit_block_conflicts")
_EDGE_TABLES = (
    "store_relationships", "store_relationship_history", "store_unit_referrer_reviews", "graph_edges",
    "graph_unit_links",
)
_NODE_TABLES = ("graph_nodes",)
_PARENT_TABLES = ("graph_parent_refs",)
_LINK_TABLES = ("graph_dependencies", "graph_dependency_coverage")
#: The lexical catalogue's page, name-key and unit tables.
_LEXICAL_UNIT_TABLES = ("semantic_units", "unit_row_keys", "unit_categories", "unit_revisions")
_LEXICAL_TABLES = ("pages", "wikilink_keys", *_LEXICAL_UNIT_TABLES)


_RECORDS = "a Records table: Records disclosure comes from the collection governance layer"
_UNIT_BY_REF = "holds a unit ref or id and no path; a reader reaches the unit through store_unit_ids"
_LINEAGE = ("class lineage: item keys, lookup keys and class tokens and no text; only the governance kernel, the "
            "store thread and the owner's status read it, and no reader returns a row of it to a caller")
_BOOKKEEPING = "builder and writer bookkeeping that holds a path or operation and no text"
_ROW_PAGES_CHECKED = ("no governed view: a restricted reader reads the trusted source and checks each row's pages before it "
                      "counts (unit_edges, referrer_review.pages)")

#: Every table of the store file. A mapped table becomes protected with the batch that converts its readers (D9).
REGISTRY: dict[str, Mapped | Excluded] = {
    # Batch 2: the page views and the scope-set proof that their inner views read.
    **_mapped("named_pages, released_pages and full_pages", "store_pages", protected=True,
              pages=("path",)),
    **_mapped("the inner views of the page views", "page_admission", protected=True, derived=True),
    **_mapped("trusted views; a caller's identity resolution filters its owners in egress", "identities", "prior_paths",
              protected=True, pages=("path",)),
    **_mapped("the inner views of the page views", "page_scope_set", "scope_set", "scope_set_queue", protected=True,
              derived=True),
    # Batch 4: units, edges, the graph and the inbound index.
    **_mapped("released_units", "store_unit_ids", protected=True, pages=("parent_path",)),
    **_mapped("no governed view: the owner's review and the writers read the trusted source",
              "store_unit_block_names", "store_unit_block_conflicts", protected=True, derived=True),
    # A relationship belongs to the unit that states it, and never to its target.
    **_mapped(_ROW_PAGES_CHECKED, "store_relationships", protected=True, part_of="source_unit_id"),
    **_mapped(_ROW_PAGES_CHECKED, "store_relationship_history", protected=True, part_of="relationship_id"),
    # A review belongs to the page whose link it is about. No derivation can make one again (`referrer_review`).
    **_mapped(_ROW_PAGES_CHECKED, "store_unit_referrer_reviews", protected=True, pages=("source_path",)),
    **_mapped("released_edges", "graph_edges", protected=True, derived=True),
    **_mapped("the trusted source, cut to released authors by graph_released.Released", "graph_unit_links",
              protected=True, derived=True),
    **_mapped("the trusted source, cut to released pages by graph_released.Released", "graph_unit_categories",
              protected=True, derived=True),
    **_mapped("released_nodes", *_NODE_TABLES, protected=True, derived=True),
    **_mapped("released_unit_parents", *_PARENT_TABLES, protected=True, derived=True),
    **_mapped("released_links", *_LINK_TABLES, protected=True, derived=True),
    **_mapped("released_inbound", *_INBOUND_TABLES, protected=True, derived=True),
    # Batch 5: the lexical catalogue. Every reader reads the trusted source (`lexstore.lexical_source`); a reader that
    # serves a filtering caller cuts it to the caller's page cut, or to graph_released.Released, before any limit.
    **_mapped("named_pages and released_pages: find admits from the named_pages cut, and the unit and carry readers "
              "from the released_pages cut", "pages", protected=True, derived=True),
    **_mapped("released_pages: the name-key witness lookup is cut by graph_released.Released", "wikilink_keys",
              protected=True, derived=True),
    **_mapped("released_pages: unit readers take the released_pages cut", *_LEXICAL_UNIT_TABLES, protected=True, derived=True),
    # Excluded.
    **_excluded("holds a path and its case key and no text; the case check and the live twin count read it on trusted connections",
                "store_path_keys", pages=("path",)),
    **_excluded(_UNIT_BY_REF, "store_unit_aliases", part_of="unit_id"),
    **_excluded(_UNIT_BY_REF, "store_unit_anchor_requests"),
    **_excluded("holds path, hash and size and no text; trusted readers and the per-path chain decide it",
                "store_binaries", "store_manifest", pages=("path",)),
    **_excluded("holds path, hash, size, format and custody and no text; the one plain reader (get's supersession "
                "redirect) hands the original's path only to get, whose release gate withholds a page the caller "
                "may not see", "store_canonicity", pages=("path",)),
    **_excluded("holds the body of an outside edit; held-edit code reads it on trusted views", "store_held",
                pages=("path",)),
    # A carry redacts the log's rows of an item and never drops one (`redacted_log`), so the log names no page column.
    **_excluded(_BOOKKEEPING, "store_audit"),
    **_excluded(_BOOKKEEPING, "store_projection_queue", pages=("path",)),
    **_excluded(_BOOKKEEPING, "graph_dependency_pass", "catalogue_changes", derived=True),
    **_excluded("derivation bookkeeping that holds a path, an operation and the id that the waiting page claims, and "
                "no text; the id only picks the pages whose bytes a trusted view gives, and a caller's identity "
                "resolution filters their owners in egress, as for identities", "store_derivation_queue", pages=("path",)),
    **_excluded("holds indexed text, and FTS5's own shadow reads look like direct reads to an authorizer",
                "fts", "title_fts", "tri", "unit_fts", "name_mention_fts", derived=True),
    **_excluded("a name walk's bookkeeping: name keys, spellings and Entity paths; the builder reads it, and a status "
                "read looks a walk up by an Entity path or name the caller already holds",
                "graph_name_mention_pass", "graph_name_mention_pass_entities", derived=True),
    **_excluded("names no page", "store_mode", "store_mode_objects"),
    **_excluded("names no page", "graph_meta", "meta", derived=True),
    **_excluded("store settings and bookkeeping; its outside-name-advice rows name a page and a registered spelling, "
                "and their one request-path reader, the audit's outside_name_advice check, serves the owner-only audit "
                "and the attention queue, which drops a finding for a caller who may not see its page", "store_meta"),
    **_excluded(_LINEAGE, "sensitivity_items", "sensitivity_support", "sensitivity_names", "sensitivity_claims",
                "sensitivity_edges", "sensitivity_work", "sensitivity_owed", derived=True),
    # The classes of pages that are gone. Nothing that stays could give them back.
    **_excluded(_LINEAGE, "sensitivity_retired"),
    **_excluded("removal evidence and its append-only decision log are restricted to owner settings and rollback",
                "sensitivity_removals", "sensitivity_retired_unknown", "sensitivity_assessments"),
    **_excluded("belongs to SQLite or to the schema migrations", "sqlite_schema", "sqlite_sequence", "alembic_version"),
    **_excluded(
        _RECORDS,
        "items", "item_versions", "item_rows", "item_sources", "item_reference_state",
        "projection_state", "held_candidates", "collection_manifests", "collection_types", "collection_type_versions",
        "collections", "audit_effects", "txns", "import_jobs", "import_members", "import_rejections",
        "query_cursor_state", "query_projection_mappings", "rollup_buckets", "rollup_definitions", "rollup_members",
        "timeline_points", "typed_encoding_mappings", "typed_field_epochs",
        "typed_value_formats", "version_effective", "version_identity", "version_source_bindings",
        "item_date_state",
    ),
    **_excluded(_RECORDS, "item_references", "field_spans", "field_span_state", "item_dates", derived=True),
}

PROTECTED = frozenset(name for name, entry in REGISTRY.items() if isinstance(entry, Mapped) and entry.protected)
#: The protected tables whose reads outside a governed view are refused, not only recorded: the inbound index, the
#: graph, unit and relationship tables of batch 4 and the lexical catalogue of batch 5, whose readers all read through
#: a governed or a trusted source.
DENIED = frozenset(
    _INBOUND_TABLES + _UNIT_TABLES + _EDGE_TABLES + _NODE_TABLES + _PARENT_TABLES + _LINK_TABLES + _LEXICAL_TABLES
)

# nosemgrep: ep-word-set -- SQLite's FTS5 documentation fixes these shadow-table suffixes; no vocabulary of ours.
_FTS5_SHADOW_SUFFIXES = ("data", "idx", "content", "docsize", "config")


def holds_records(table: str) -> bool:
    """Whether a table belongs to Records, whose versions nobody can edit or drop."""
    entry = REGISTRY.get(table)
    return isinstance(entry, Excluded) and entry.reason == _RECORDS


def unclassified(conn: sqlite3.Connection, registry: Mapping[str, object] = REGISTRY) -> list[str]:
    """The tables of the store file's main schema that the registry does not classify, by name.

    `PRAGMA table_list` gives the set, and the schema fixes it. A shadow table follows the entry of its virtual table.
    `registry` names a sidecar file's own registry instead (`sidecar_registry`).
    """
    rows = conn.execute("PRAGMA table_list").fetchall()
    missing = []
    for schema, name, kind, *_ in rows:
        if schema != "main" or name in registry:
            continue
        owners = [name.removesuffix(f"_{suffix}") for suffix in _FTS5_SHADOW_SUFFIXES if name.endswith(f"_{suffix}")]
        if not (kind == "shadow" and any(owner in registry for owner in owners)):
            missing.append(name)
    return sorted(missing)


# Action codes the static rules pass.
_PASSED = frozenset({
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE,
    sqlite3.SQLITE_TRANSACTION,
})
#: PRAGMAs that name an object or take a check limit, and write nothing whatever their argument.
_PRAGMAS_BY_ARGUMENT = frozenset({
    "table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list", "foreign_key_check",
    "quick_check", "integrity_check",
})
#: PRAGMAs that read a setting without a value and write it with one; FTS5 issues `data_version`.
_PRAGMAS_BARE = frozenset({
    "table_list", "database_list", "user_version", "schema_version", "data_version", "page_count", "page_size",
    "freelist_count", "encoding", "journal_mode", "query_only", "foreign_keys", "busy_timeout", "compile_options",
    "recursive_triggers",
})
#: PRAGMAs that a reader may set: each changes only how long this connection waits, never what it may read or write.
#: The catalogue's request budget sets `busy_timeout` to fail fast on contention and restores it afterwards.
_PRAGMAS_SETTABLE = frozenset({"busy_timeout"})

_RECORDING: list[tuple[str, str | None]] | None = None
#: The live guarded connections, with their callbacks, so `recording()` can make each re-authorize its statements.
_GUARDED: weakref.WeakKeyDictionary[sqlite3.Connection, Callable[..., int]] = weakref.WeakKeyDictionary()


def _authorizer(inner_sources: frozenset[str], public: frozenset[str]) -> Callable[..., int]:
    def authorize(action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None) -> int:
        if action == sqlite3.SQLITE_READ:
            # A public view reads only the inner view, so a read of a table of the file under a public view's name
            # is a CTE of that name, which would stand in for the view.
            if source in public and dbname == "main":
                return sqlite3.SQLITE_DENY
            # A count, an existence test or a constant filter reads a table with an empty column name. Each view
            # reads a column, so such a read from inside a view names that view, and one with no view is direct.
            if arg1 in PROTECTED and source not in inner_sources:
                if arg1 in DENIED:
                    return sqlite3.SQLITE_DENY
                if _RECORDING is not None:
                    _RECORDING.append((arg1, source))
            return sqlite3.SQLITE_OK
        if action in _PASSED:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_PRAGMA:
            name = (arg1 or "").lower()
            allowed = (
                name in _PRAGMAS_BY_ARGUMENT or name in _PRAGMAS_SETTABLE or (name in _PRAGMAS_BARE and arg2 is None)
            )
            return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_DENY

    return authorize


def install(conn: sqlite3.Connection) -> None:
    """Guard a connection that has its governed views. Call it last: the rules refuse the statements that opening needs."""
    slot = conn.governed_slot  # type: ignore[attr-defined] - set by governed_views.install
    sources = frozenset({slot.inner, *slot.derived.values(), *slot.trusted.values()})
    callback = _authorizer(sources, governed_views.PUBLIC_VIEWS)
    conn.set_authorizer(callback)
    _GUARDED[conn] = callback


@contextmanager
def recording() -> Iterator[list[tuple[str, str | None]]]:
    """Collect each protected read from outside a governed view, as (table, innermost view or None), while it runs.

    SQLite authorizes a statement once, when it prepares it. Setting the authorizer again expires every prepared
    statement of a connection, so each is authorized again inside the block, including those that a pooled connection
    prepared before it.
    """
    global _RECORDING
    found: list[tuple[str, str | None]] = []
    previous, _RECORDING = _RECORDING, found
    for conn, callback in list(_GUARDED.items()):
        try:
            conn.set_authorizer(callback)
        except sqlite3.ProgrammingError:
            _GUARDED.pop(conn, None)  # closed, and not yet collected
    try:
        yield found
    finally:
        _RECORDING = previous
