"""The sandbox of the SQL mode: a temporary database that holds only governed copies (OpenSpec add-governed-sql-queries).

`governed_sql` decides what a statement reads. This module owns where it runs: the sandbox database, the
authorizer and function allowlist that bound it, the conversion of each released value into a SQLite value,
the copy of admitted rows into the sandbox, and the cache of copies under uniform release.

The store is never attached to the sandbox. Every row that reaches it went through `ReadSession.admit`, every
value through the caller's field plan, and every link through the caller's link projector, so no error,
overflow, statistic or plan in the sandbox can depend on a row or value the caller may not read.
"""

from __future__ import annotations

import functools
import json
import math
import os
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager, suppress
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..collection_store import connection as store_connection
from ..collection_store import native_temporal, query_freshness, rollups, typed_storage
from ..collection_store.native_layout import Codec
from . import cursors, reductions, reference_resolution, typed_rows
from .route import Refusal
from .runtime import _PROGRESS_PERIOD, QueryError
from .validation import Finding

#: SQLite's documented built-in functions that a statement may call, by group (lang_corefunc, lang_aggfunc,
#: windowfunctions, lang_datefunc, lang_mathfunc, json1). SQLite's specification fixes this set, so code holds
#: it; `available_functions` intersects it with the running SQLite. Left out on purpose: load_extension,
#: randomblob, zeroblob, random, the sqlite_ introspection functions, likely, unlikely, likelihood, the change
#: counters, and median and the percentile functions, which the design defers.
FUNCTION_GROUPS = {
    "scalar": (
        "abs", "char", "coalesce", "concat", "concat_ws", "format", "glob", "hex", "if", "ifnull", "iif",
        "instr", "length", "like", "lower", "ltrim", "max", "min", "nullif", "octet_length", "printf", "quote",
        "replace", "round", "rtrim", "sign", "soundex", "substr", "substring", "trim", "typeof", "unhex",
        "unicode", "unistr", "unistr_quote", "upper"),
    "aggregate": ("avg", "count", "group_concat", "max", "min", "string_agg", "sum", "total"),
    "window": ("cume_dist", "dense_rank", "first_value", "lag", "last_value", "lead", "nth_value", "ntile",
               "percent_rank", "rank", "row_number"),
    "date": ("date", "datetime", "julianday", "strftime", "time", "timediff", "unixepoch"),
    "math": ("acos", "acosh", "asin", "asinh", "atan", "atan2", "atanh", "ceil", "ceiling", "cos", "cosh",
             "degrees", "exp", "floor", "ln", "log", "log10", "log2", "mod", "pi", "pow", "power", "radians",
             "sin", "sinh", "sqrt", "tan", "tanh", "trunc"),
    "json": ("->", "->>", "json", "json_array", "json_array_insert", "json_array_length", "json_error_position",
             "json_extract", "json_group_array", "json_group_object", "json_insert", "json_object", "json_patch",
             "json_pretty", "json_quote", "json_remove", "json_replace", "json_set", "json_type", "json_valid",
             "jsonb", "jsonb_array", "jsonb_array_insert", "jsonb_extract", "jsonb_group_array",
             "jsonb_group_object", "jsonb_insert", "jsonb_object", "jsonb_patch", "jsonb_remove", "jsonb_replace",
             "jsonb_set"),
}
ALLOWED_FUNCTIONS = frozenset(name for names in FUNCTION_GROUPS.values() for name in names)
#: The table-valued functions a statement may read. SQLite reports them to the authorizer as a table read.
TABLE_FUNCTIONS = frozenset({"json_each", "json_tree"})
#: SQLite's authorizer action codes by name, from its C API (sqlite3_set_authorizer), to name a refused construct.
_ACTIONS = {code: name.replace("_", " ") for name in (
    "ALTER_TABLE", "ANALYZE", "ATTACH", "CREATE_INDEX", "CREATE_TABLE", "CREATE_TEMP_INDEX", "CREATE_TEMP_TABLE",
    "CREATE_TEMP_TRIGGER", "CREATE_TEMP_VIEW", "CREATE_TRIGGER", "CREATE_VIEW", "CREATE_VTABLE", "DELETE",
    "DETACH", "DROP_INDEX", "DROP_TABLE", "DROP_TEMP_INDEX", "DROP_TEMP_TABLE", "DROP_TEMP_TRIGGER",
    "DROP_TEMP_VIEW", "DROP_TRIGGER", "DROP_VIEW", "DROP_VTABLE", "FUNCTION", "INSERT", "PRAGMA", "READ",
    "REINDEX", "SAVEPOINT", "TRANSACTION", "UPDATE",
) if (code := getattr(sqlite3, f"SQLITE_{name}", None)) is not None}
_RECURSIVE = getattr(sqlite3, "SQLITE_RECURSIVE", 33)
_MIB = 1024 * 1024
#: Bounds on what a statement may build. Discovery and the sandbox apply the same ones, so a statement that
#: compiles against the catalogue compiles in the sandbox.
#: Bounds the program that SQLite generates for a statement, which the length, compound and depth limits do not see.
#: It does not bound the parse-tree copy per reference to a nested common table expression, which SQLite makes
#: before any program exists (task 6.1). A program past this size fails at prepare time as an out-of-memory
#: error that Python raises as ``MemoryError``.
STATEMENT_OPS = 50_000
LIKE_PATTERN_BYTES = 500
STATEMENT_LIMITS = (
    (sqlite3.SQLITE_LIMIT_SQL_LENGTH, 32 * 1024),
    (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 64),
    (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 200),
    (sqlite3.SQLITE_LIMIT_VDBE_OP, STATEMENT_OPS),
    # LIKE and GLOB cost grows with pattern length times value length inside one step that no deadline can interrupt.
    (sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, LIKE_PATTERN_BYTES),
)
_SANDBOX_LIMITS = (
    *STATEMENT_LIMITS,
    (sqlite3.SQLITE_LIMIT_LENGTH, _MIB),
    (sqlite3.SQLITE_LIMIT_ATTACHED, 0),
    (sqlite3.SQLITE_LIMIT_WORKER_THREADS, 0),
)
#: Rows decided together for link and reference resolution, so one lookup serves many rows.
_BATCH = 128
#: Bump when a converter changes what a copy holds: the data's own basis cannot see that, so an old copy would serve.
COPY_FORMAT = 1
#: The copy cache's bytes on disk per store (design §7).
CACHE_BYTES = 256 * _MIB
_INT64 = (-(2 ** 63), 2 ** 63)


def available_functions() -> dict[str, list[str]]:
    """The allowlist's functions that the running SQLite provides, by group."""
    try:
        with closing(sqlite3.connect(":memory:")) as conn:
            present = {row[0] for row in conn.execute("SELECT name FROM pragma_function_list")}
    except sqlite3.Error:
        present = set(ALLOWED_FUNCTIONS)  # without the pragma the allowlist stands; an absent function fails to compile
    return {group: [name for name in names if name in present] for group, names in FUNCTION_GROUPS.items()}


def quote(name: str) -> str:
    """An SQL identifier for ``name``, whatever characters it holds."""
    return '"' + name.replace('"', '""') + '"'


def _copy_order(columns: tuple[str, ...]) -> str:
    # SQLite's three documented aliases address the row id only when no declared column shadows the alias.
    held = {name.casefold() for name in columns}
    for alias in ("rowid", "_rowid_", "oid"):
        if alias not in held:
            return f" ORDER BY {quote(alias)}"
    return ""  # Every spelling of the internal row id is hidden by a declared column.


#: Whether this Python can turn off SQLite's double-quoted string fallback (``Connection.setconfig``, Python 3.12).
#: Left on, a misspelled ``"name"`` reads as the text 'name' and the statement answers wrong instead of failing.
STRICT_NAMES = hasattr(sqlite3.Connection, "setconfig")


def strict_names(conn: sqlite3.Connection) -> None:
    """Make a double-quoted name only an identifier on ``conn``, so an unknown one is an error, as SQL reads it."""
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
    conn.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DDL, False)


#: The schema tables SQLite's file format names; a write to one is the first action of CREATE, DROP and ALTER.
_SCHEMA_TABLES = frozenset({"sqlite_master", "sqlite_temp_master"})
_SCHEMA_WRITES = frozenset({sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE})
#: SQLite's compiler names an unresolved table in this message.
NO_SUCH_TABLE_PREFIX = "no such table: "


@functools.cache
def _virtual_names() -> frozenset[str]:
    """Names the running SQLite resolves as virtual table sources."""
    with closing(sqlite3.connect(":memory:")) as conn:
        modules = {row[0].casefold() for row in conn.execute("PRAGMA module_list")}
        pragmas = {"pragma_" + row[0].casefold() for row in conn.execute("PRAGMA pragma_list")}
        resolved = set()
        for name in modules | pragmas:
            try:
                # The module list includes names that only CREATE VIRTUAL TABLE can use.
                conn.execute(f"EXPLAIN SELECT 1 FROM {quote(name)}").close()
            except sqlite3.Error as error:
                # A module requiring arguments also reserves its name, so exclude only a missing table.
                if str(error) == NO_SUCH_TABLE_PREFIX + name:
                    continue
            resolved.add(name)
    return frozenset(resolved)


def virtual_table_name(name: str) -> bool:
    """Whether SQLite can reserve this name for an eponymous module or a table-valued pragma."""
    folded = name.casefold()
    return folded in TABLE_FUNCTIONS or folded in _virtual_names()


def construct(action: int, first, second) -> str:
    """The construct an authorizer call names, as a refusal says it."""
    if action in _SCHEMA_WRITES and first in _SCHEMA_TABLES:
        return "a schema change (CREATE, DROP or ALTER)"
    kind = _ACTIONS.get(action, f"action {action}")
    if action == sqlite3.SQLITE_FUNCTION:
        return f"function {(second or '').lower()}"
    if action == sqlite3.SQLITE_READ:
        return f"table {first}"
    named = first or second
    return f"{kind} {named}" if named else kind


def refusal_at_sql(code: str, expected: str, repair: str, allowed=()) -> Refusal:
    """A refusal of the statement itself, located at ``sql``."""
    return Refusal(Finding(code, "sql", expected, tuple(allowed), repair))


def unsupported(what: str) -> Refusal:
    return refusal_at_sql("QUERY_UNSUPPORTED", f"{what} is not allowed: a statement may only SELECT from the "
                          "listed relations and call the listed functions",
                          "Use one SELECT statement; describe lists the relations and the function groups.")


def authorizer(tables, denied: list, selects: list | None = None, reads: list | None = None, *, unread=()):
    """The authorizer of discovery and the sandbox: SELECT, reads of ``tables``, json_each and json_tree,
    recursive common table expressions and the allowlisted functions; every other action is denied and named.

    Discovery passes ``selects`` and ``reads`` to learn whether the statement selects and which
    ``(table, column)`` pairs it reads; a column of "" is a read of the table's rows alone.
    """
    allow, deny = sqlite3.SQLITE_OK, sqlite3.SQLITE_DENY
    read, select, function = sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION

    def decide(action, first, second, _database, _source):
        if action == select:
            if selects is not None:
                selects.append(True)
            return allow
        if action == read and first in tables and (first, second) not in unread:
            if reads is not None:
                reads.append((first, second))
            return allow
        if action == read and first in TABLE_FUNCTIONS:
            return allow
        if action == read and second == "" and _database is None and _common_table(first):
            return allow
        if action == function and (second or "").lower() in ALLOWED_FUNCTIONS:
            return allow
        if action == _RECURSIVE:
            return allow
        denied.append(construct(action, first, second))
        return deny
    return decide


def _common_table(name) -> bool:
    """Whether a read of rows alone (``count(*)``) names a common table expression of the statement.

    SQLite reports such a read with the expression's name and no database, as it reports one of an internal
    or eponymous virtual table; a name of neither kind can only be the statement's own expression, since an
    unknown table fails to compile first. Exclude the module names and the documented internal table namespace.
    """
    return bool(name) and not name.casefold().startswith("sqlite_") and not virtual_table_name(name)


def apply_limits(conn: sqlite3.Connection, limits) -> None:
    for category, value in limits:
        conn.setlimit(category, value)


@dataclass(frozen=True, slots=True)
class Column:
    """One column of a relation, as discovery declares it and the copy fills it.

    ``kind`` is one of the closed set this module implements: ``item_key``, ``row_marker``, ``value`` (a field released whole),
    ``member`` (a released scalar or whole member of a partly released object), ``ref`` (a single-valued
    reference's resolved target key) and ``day`` (an instant's source-local day).
    """

    name: str
    kind: str
    type: str
    field: str | None = None
    path: tuple[str, ...] = ()
    projected: bool = False  # a field or member that holds links or references: the column holds its projected value
    reference: str | None = None  # a ``ref`` column's declaration path
    target: str | None = None  # a ``ref`` column's target collection
    offset: str | None = None  # a ``day`` column's declared offset field

    @property
    def cacheable(self) -> bool:
        """Whether a copy of this column may be cached: the item key or a plain field released whole."""
        return self.kind in ("item_key", "row_marker") or (self.kind == "value" and not self.projected)


@dataclass(frozen=True, slots=True)
class Relation:
    """One collection as the caller may read it: its names, columns and text companion's columns."""

    collection_id: str
    title: str
    alias: str
    #: The names that the relation answers to: its alias, then its title when the title names it.
    names: tuple[str, ...]
    #: Why the title names no relation, or None when it does.
    title_note: str | None
    columns: tuple[Column, ...]
    #: The text companion's columns, item_key first; empty when the item key is withheld.
    text_columns: tuple[Column, ...]
    #: The caller's view of the manifest: the released fields, with their declared types.
    manifest: object = field(compare=False, repr=False)
    #: ``(name, column)`` for each column renamed because its name matches another case-insensitively.
    collisions: tuple[tuple[str, str], ...] = ()


@dataclass(slots=True)
class Copied:
    """What the copy of one relation reports: its rows and, per column read, the values it could not hold."""

    rows: int = 0
    inexact: dict[str, int] = field(default_factory=dict)
    unresolved: dict[str, int] = field(default_factory=dict)
    cached: bool = False


class Sandbox:
    """A temporary database that holds the call's copies and runs its statement under the authorizer."""

    def __init__(self, limits, deadline) -> None:
        self._directory = tempfile.TemporaryDirectory(prefix="evermatter-sql-")
        # URI filenames let the copy cache attach a copy read-only; the statement itself may attach nothing.
        self.connection = sqlite3.connect(Path(self._directory.name) / "sandbox.sqlite", isolation_level=None,
                                          uri=True)
        conn = self.connection
        strict_names(conn)
        store_connection.apply_query_memory_policy(conn)
        # Nothing here outlives the call, so the copy writes without a journal or syncs.
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        conn.execute(f"PRAGMA max_page_count={max(16, limits.max_temp_bytes // page_size)}")
        conn.set_progress_handler(lambda: int(deadline.expired() is not None), _PROGRESS_PERIOD)
        self._deadline = deadline
        self._profile = limits.profile
        self.tables: dict[str, tuple[str, ...]] = {}
        self.unread: set[tuple[str, str]] = set()
        self.denied: list[str] = []

    def close(self) -> None:
        try:
            self.connection.close()
        finally:
            self._directory.cleanup()

    def __enter__(self) -> Sandbox:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def create(self, name: str, columns: tuple[str, ...]) -> None:
        # Value columns carry no declared type, so SQLite stores each value as given and never converts it.
        self.connection.execute(f"CREATE TABLE {quote(name)}({', '.join(quote(column) for column in columns)})")
        self.tables[name] = columns

    @contextmanager
    def transaction(self):
        """One transaction around a whole copy: each commit is a write to the file, and batches of them cost
        the call most of its wall-clock time."""
        self.connection.execute("BEGIN")
        try:
            yield
        except BaseException:
            with suppress(sqlite3.Error):  # an interrupted copy keeps its own error
                self.connection.execute("ROLLBACK")
            raise
        self.connection.execute("COMMIT")

    def insert(self, name: str, columns: tuple[str, ...], rows: list[tuple]) -> None:
        if rows:
            names = ", ".join(quote(column) for column in columns)
            self.connection.executemany(
                f"INSERT INTO {quote(name)}({names}) VALUES ({', '.join('?' * len(columns))})", rows)

    def duplicate(self, source: str, name: str) -> None:
        """Fill table ``name`` with the rows and row ids of ``source``, which has the same columns."""
        names = self.tables[source]
        columns = ", ".join(quote(column) for column in names)
        self.create(name, names)
        self.connection.execute(f"INSERT INTO {quote(name)}({columns}) SELECT {columns} FROM {quote(source)}"
                                f"{_copy_order(names)}")

    def seal(self, tables) -> None:
        """End the copy: from here the connection only reads, within the statement limits and the authorizer."""
        conn = self.connection
        conn.execute("PRAGMA query_only=ON")
        apply_limits(conn, _SANDBOX_LIMITS)
        conn.set_authorizer(authorizer(frozenset(tables), self.denied, unread=self.unread))

    def check_deadline(self) -> None:
        """Bound result encoding and statements too short to call the SQLite progress handler."""
        if self._deadline.expired() is not None:
            raise cost_limit("running the statement or encoding its result passed the profile's time limit",
                             profile=self._profile)

    def refusal(self, error: sqlite3.Error) -> QueryError:
        """The refusal of a statement that failed in the sandbox."""
        code = getattr(error, "sqlite_errorcode", 0) & 255
        if self.denied:
            return unsupported(self.denied[0])
        if code == sqlite3.SQLITE_INTERRUPT or self._deadline.expired() is not None:
            return cost_limit("the statement ran past the profile's CPU deadline", profile=self._profile)
        if code in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_TOOBIG, sqlite3.SQLITE_NOMEM):
            return cost_limit("the statement passed the sandbox's byte cap", profile=self._profile)
        # SQLite reports an over-long pattern as a statement error; the prefix check names the cap to change.
        if str(error).startswith("LIKE or GLOB pattern too complex"):
            return refusal_at_sql("QUERY_SQL_INVALID", str(error),
                                  f"Use a LIKE or GLOB pattern of at most {LIKE_PATTERN_BYTES} bytes.")
        # The statement compiled against the catalogue and failed on the caller's own admitted values.
        return refusal_at_sql("QUERY_SQL_INVALID", str(error),
                              "Revise the statement; SQLite stopped it on a value it holds.")


def cost_limit(why: str, *, profile: str, every_column: bool = False, copying: bool = False) -> Refusal:
    """A cost refusal whose fix works: a narrower statement, or the analytics profile unless it already ran."""
    repair = ("Name only the columns you need: SELECT * reads every column, links and __ref included. "
              if every_column else "")
    # The copy reads every admitted row of each referenced column, so a WHERE clause cannot shrink it, and a
    # copy that ran out of time stored nothing for a retry to reuse.
    narrower = "Read fewer columns or collections" if copying else "Filter in the statement, read fewer columns"
    # analytics has the widest bounds an SQL call can ask for, so under it only a narrower statement passes.
    wider = "" if profile == "analytics" else ", or use execution_profile analytics"
    return refusal_at_sql("QUERY_COST_LIMIT", why, f"{repair}{narrower}{wider}.")


# --- Values ---------------------------------------------------------------------------------------------------


def _number(value):
    kind = type(value)
    if kind is int:
        return value if _INT64[0] <= value < _INT64[1] else _INEXACT
    if kind is float:
        return value if math.isfinite(value) else _INEXACT
    return _INEXACT


def _text(value):
    if type(value) is not str:
        return _INEXACT
    return value if value.isascii() or _encodes(value) else _INEXACT


def _encodes(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _boolean(value):
    return int(value) if type(value) is bool else _INEXACT


def _enum(value):
    kind = type(value)
    if kind is bool:
        return int(value)
    if kind is str:
        return _text(value)
    return _number(value)


def _instant(value):
    if type(value) is native_temporal.TemporalView or type(value) is str:
        text = native_temporal.utc_text(value)
        return _INEXACT if text is None else text
    return _INEXACT


def _structured(value):
    try:
        return typed_storage.canonical_json(value)
    except (ValueError, TypeError):
        return _INEXACT


def _projected(value):
    """A link or reference as the caller sees it: one ref as text, several as a JSON array."""
    if type(value) is str:
        return _text(value)
    return _structured(value)


class _Inexact:
    """A value SQLite cannot hold exactly; it reads NULL and is counted."""


_INEXACT = _Inexact()
#: The SQLite value of each declared field type (design §5). A type outside this map holds its JSON text.
_CONVERT = {"integer": _number, "number": _number, "string": _text, "date": _text, "boolean": _boolean,
            "enum": _enum, "datetime": _instant}


def converter(column: Column):
    if column.projected:
        return _projected
    return _CONVERT.get(column.type, _structured)


def text_of(value):
    """A value's exact stored text: text as it is, anything else as its canonical JSON."""
    if type(value) is str:
        return value if value.isascii() or _encodes(value) else json.dumps(value)
    try:
        return typed_storage.canonical_json(value)
    except (ValueError, TypeError):
        return None


def member(value, path: tuple[str, ...]):
    for name in path:
        if not isinstance(value, dict):
            return None
        value = value.get(name)
    return value


# --- The copy -------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Need:
    """What a statement reads of one relation: each of its names, and the columns read under any of them."""

    relation: Relation
    names: list[str] = field(default_factory=list)  # value-table names read, in the order discovery met them
    text_names: list[str] = field(default_factory=list)
    columns: set[str] = field(default_factory=set)
    text_columns: set[str] = field(default_factory=set)

    def value_columns(self) -> tuple[Column, ...]:
        return tuple(column for column in self.relation.columns if column.name in self.columns)

    def read_text_columns(self) -> tuple[Column, ...]:
        return tuple(column for column in self.relation.text_columns if column.name in self.text_columns)

    def copied(self) -> tuple[tuple[Column, ...], tuple[Column, ...]]:
        """The fields read from each table, or its synthetic row marker for a count-only read."""
        relation = self.relation
        return (self.value_columns() or (_row_marker(relation.columns[0].name) if self.names else ()),
                self.read_text_columns() or (_row_marker(relation.text_columns[0].name) if self.text_names else ()))


def copy(session, sandbox: Sandbox, need: Need, *, root: Path, cache: CopyCache | None) -> Copied:
    """Copy what ``need`` reads of one relation's admitted current rows into ``sandbox``.

    Each table holds only the columns the statement reads, each filled: a read that discovery failed to trace
    then fails to compile instead of reading NULL.
    """
    columns, text_columns = need.copied()
    for names, table in ((need.names, columns), (need.text_names, text_columns)):
        if names:
            sandbox.create(names[0], tuple(column.name for column in table))
            if table[0].kind == "row_marker":
                sandbox.unread.update((name, table[0].name) for name in names)
    slots = cache.slots(session, need, columns, text_columns) if cache is not None else None
    copied = cache.restore(sandbox, slots) if slots is not None else None
    cached = copied is not None
    if not cached:
        with sandbox.transaction():
            copied = _copy_rows(session, sandbox, need, columns, text_columns, root=root)
    for names in (need.names, need.text_names):
        for name in names[1:]:
            sandbox.duplicate(names[0], name)
    if not cached and slots is not None:
        cache.stage(sandbox, slots, copied)
    return copied


def _row_marker(name: str) -> tuple[Column, ...]:
    """Keep a declared name so a row-only copy cannot introduce a join key for a CTE or subquery."""
    return (Column(name, "row_marker", "null"),)


def _copy_rows(session, sandbox, need: Need, columns, text_columns, *, root) -> Copied:
    from ..record_governance import _link_index_incomplete, _link_index_warming, _LinkProjector

    relation = need.relation
    cid = relation.collection_id
    admitted = session.admit(cid)
    layout = admitted.layout
    fields = tuple(dict.fromkeys(name for column in (*columns, *text_columns) if column.field is not None
                                 for name in (column.field, column.offset) if name is not None))
    text_fields = {column.field for column in text_columns}
    # A native instant used for its value or day decodes to its coordinate, never its local spelling; a field
    # whose exact text the statement also reads keeps the spelling.
    semantic = frozenset(
        column.field for column in columns if column.kind in ("value", "day") and column.type == "datetime"
        and column.field not in text_fields and layout is not None and layout.encoding == typed_storage.TYPED_V2
        and column.field in layout.fields and layout.codecs[layout.fields.index(column.field)] is Codec.DATETIME
    ) if layout is not None else frozenset()
    if fields:
        scanned, source, decode, _ = reductions.scan_parts(session, cid, layout, fields, semantic_fields=semantic)
    else:
        scanned, source, decode = [], f"{admitted.items} i", None
    reads_key = any(column.kind == "item_key" for column in (*columns, *text_columns))
    key = "i.item_key" if reads_key else "NULL"
    # SQLite assigns dense row ids as the copy appends rows in the JSON grammar's default order.
    sql = (f"SELECT {', '.join((key, *scanned))} FROM {source} "  # noqa: S608 - internal columns and predicate
           f"WHERE i.collection_id=? AND {admitted.membership_sql} ORDER BY i.item_key")
    projected = {column.field for column in columns if column.projected}
    links = sorted(name for name in projected if _LinkProjector.carries_links(relation.manifest.schema.fields[name]))
    projector = None
    if projected:
        operation = session._authorization
        projector = _LinkProjector.create(
            root, relation.manifest, policy=operation.policy, cold_index="unless_corpus_coming",
            authorize_path=operation.allows_file, authorize_paths=operation.allows_files,
            row_label=reference_resolution.row_labeller(session), link_text=session.link_text)
        if links and projector.awaits_corpus():
            raise _link_index_warming(links)
    references = {column.name: _bound_reference(session, cid, column) for column in columns if column.kind == "ref"}
    days = {column.name: rollups.basis(relation.manifest.schema.fields, column.field)
            for column in columns if column.kind == "day"}
    convert = {column.name: converter(column) for column in columns if column.kind in ("value", "member")}
    copied = Copied(inexact=dict.fromkeys(convert, 0), unresolved=dict.fromkeys(references, 0))
    value_names = tuple(column.name for column in columns)
    text_names = tuple(column.name for column in text_columns)
    value_table = need.names[0] if need.names else None
    text_table = need.text_names[0] if need.text_names else None

    def flush(batch):
        rows = []
        for raw_key, cells in batch:
            try:
                values = decode(cells) if decode is not None else {}
            except (typed_storage.TypedStorageError, ValueError, TypeError) as error:
                raise QueryError("QUERY_UNAVAILABLE") from error
            key = typed_rows.decode_item_key(layout, raw_key) if reads_key else None
            rows.append((key, values))
        shown = [None] * len(rows)
        if projector is not None:
            chosen = [{name: values[name] for name in projected if name in values} for _, values in rows]
            projector.prime(chosen)
            shown = [projector(values) for values in chosen]
        targets = {name: bound.resolve([value for _, values in rows for value in bound.declaration.values(values)])
                   for name, (bound, _) in references.items()}
        value_rows, text_rows = [], []
        for (item_key, values), projection in zip(rows, shown, strict=True):
            copied.rows += 1
            if value_table is not None:
                cells = []
                for column in columns:
                    kind = column.kind
                    if kind == "row_marker":
                        cells.append(None)
                        continue
                    if kind == "item_key":
                        cells.append(item_key)
                        continue
                    if kind == "ref":
                        cells.append(_target_key(column, values, references, targets, copied))
                        continue
                    if kind == "day":
                        found = days[column.name].locate(values, ordered=False) if column.field in values else None
                        cells.append(None if found is None else found[0].isoformat())
                        continue
                    value = (projection if column.projected else values).get(column.field)
                    if kind == "member":
                        value = member(value, column.path)
                    if value is None:
                        cells.append(None)
                        continue
                    cell = convert[column.name](value)
                    if cell is _INEXACT:
                        copied.inexact[column.name] += 1
                        cell = None
                    cells.append(cell)
                value_rows.append(tuple(cells))
            if text_table is not None:
                cells = []
                for column in text_columns:
                    if column.kind == "row_marker":
                        cells.append(None)
                        continue
                    if column.kind == "item_key":
                        cells.append(item_key)
                        continue
                    value = values.get(column.field)
                    if column.kind == "member":
                        value = member(value, column.path)
                    cells.append(None if value is None else text_of(value))
                text_rows.append(tuple(cells))
        if value_table is not None:
            sandbox.insert(value_table, value_names, value_rows)
        if text_table is not None:
            sandbox.insert(text_table, text_names, text_rows)

    cursor = session.connection.execute(sql, (cid,))
    pending = []
    for batch in session.fetch(cursor):
        pending.extend((row[0], row[1:]) for row in batch)
        if len(pending) >= _BATCH:
            flush(pending)
            pending = []
    flush(pending)
    if links and (lost := [name for name in links if name in projector.unchecked]):
        raise _link_index_incomplete(lost)
    return copied


def _bound_reference(session, cid: str, column: Column):
    """The bound reference behind a ``__ref`` column, with its target's layout to decode target keys."""
    bound = reference_resolution.bind(session, cid, column.reference)
    return bound, session.admit_lookup(bound.collection_id).layout


def _target_key(column, values, references, targets, copied):
    bound, layout = references[column.name]
    found = bound.declaration.values(values)
    if not found:
        return None
    target = targets[column.name].get(found[0])
    if target is None:
        copied.unresolved[column.name] += 1
        return None
    return typed_rows.decode_item_key(layout, target.item_key)


# --- The copy cache ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Slot:
    path: Path
    basis: str
    table: str  # the sandbox table it fills
    columns: tuple[str, ...]


class _Stale(Exception):
    """A cached copy found under another basis than the call's."""


def _read_only(path: Path) -> str:
    return f"{path.as_uri()}?mode=ro"


class CopyCache:
    """Copies of plain whole-field columns under uniform release, one file per caller, collection and column set.

    A slot's key binds the caller (principal, authorization and store lineage), the collection, the copy's kind
    and its columns; the file inside holds the basis it was copied at. A lookup under another basis deletes the
    slot at once, so a visible change or a new declaration never serves an old copy. A policy or principal change
    alters the key, so that slot is never looked up again and leaves only by eviction. The store's directory
    bounds the files by bytes and evicts the least recently used.
    """

    def __init__(self, store_path: Path) -> None:
        self.directory = Path(f"{store_path}.sql-copies")
        self._staged: list[tuple[Path, Path]] = []

    def slots(self, session, need: Need, columns, text_columns) -> list[_Slot] | None:
        """The slots that would hold this need's copies, or None when its copy may not be cached."""
        relation = need.relation
        cid = relation.collection_id
        if not all(column.cacheable for column in columns) or not all(
                column.kind in ("item_key", "row_marker") or any(own.field == column.field and own.cacheable
                                                 for own in relation.columns) for column in text_columns):
            return None
        lookup = session.admit_lookup(cid, visit_rows=False)
        from ..collection_store import derived_rows

        if not lookup.uniform or lookup.source is not derived_rows.STORE:
            return None
        fields = sorted({column.field for column in (*columns, *text_columns) if column.field is not None})
        if not set(fields) <= lookup.plan.whole_fields:
            return None
        freshness = query_freshness.uniform_basis(session.connection, cid, fields)
        if freshness is None:
            return None
        binding = cursors.binding_digests(session, lookup.plan.binding(fields))
        basis = cursors._hash([COPY_FORMAT, asdict(freshness), lookup.basis.fingerprint,
                               lookup.manifest.manifest_version.hash])
        found = []
        for kind, names, table in (("values", need.names, columns), ("text", need.text_names, text_columns)):
            if names:
                # The kind distinguishes a cached row marker from a declared field with the same name.
                key = cursors._hash(["values-only", binding, cid, kind,
                                     [(column.name, column.kind) for column in table]])
                found.append(_Slot(self.directory / f"{key}.sqlite", basis, names[0],
                                   tuple(column.name for column in table)))
        return found

    def holds(self, slots: list[_Slot]) -> list[dict] | None:
        """Each slot's copy report when every slot holds a copy at its basis, else None.

        A slot found under another basis is deleted at once, so a looked-up copy never outlives its basis.
        """
        reports = []
        for slot in slots:
            try:
                with closing(sqlite3.connect(_read_only(slot.path), uri=True)) as conn:
                    meta = conn.execute("SELECT basis, report FROM meta").fetchone()
            except sqlite3.Error:
                return None
            if meta is None or meta[0] != slot.basis:
                _remove(slot.path)
                return None
            reports.append(json.loads(meta[1]))
        return reports

    def restore(self, sandbox: Sandbox, slots: list[_Slot]) -> Copied | None:
        """Fill the sandbox from every slot, or None, leaving the tables empty, when any slot cannot serve.

        Each slot's basis is read from the attachment its rows come from. A copy is published whole by a rename
        and never written in place, so another call that publishes over the slot meanwhile cannot change what
        one attachment reads; a basis checked before the attachment could belong to another file.
        """
        conn = sandbox.connection
        reports = []
        try:
            for slot in slots:
                conn.execute("ATTACH DATABASE ? AS slot", (_read_only(slot.path),))
                try:
                    meta = conn.execute("SELECT basis, report FROM slot.meta").fetchone()
                    if meta is None or meta[0] != slot.basis:
                        _remove(slot.path)
                        raise _Stale
                    columns = ", ".join(quote(name) for name in slot.columns)
                    conn.execute(f"INSERT INTO {quote(slot.table)}({columns}) SELECT {columns} FROM slot.rows"
                                 f"{_copy_order(slot.columns)}")
                    reports.append(json.loads(meta[1]))
                finally:
                    conn.execute("DETACH DATABASE slot")
        except (sqlite3.Error, _Stale):
            for slot in slots:
                conn.execute(f"DELETE FROM {quote(slot.table)}")
            return None
        for slot in slots:
            _touch(slot.path)
        inexact = {}
        for report in reports:
            inexact.update(report["inexact"])
        return Copied(rows=reports[0]["rows"], inexact=inexact, cached=True)

    def stage(self, sandbox: Sandbox, slots: list[_Slot], copied: Copied) -> None:
        """Write copies to temporary files. They become reusable once the copy stays within the budget."""
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        conn = sandbox.connection
        for slot in slots:
            report = {"rows": copied.rows, "inexact": {name: count for name, count in copied.inexact.items()
                                                       if name in slot.columns}}
            try:
                handle, name = tempfile.mkstemp(dir=self.directory, suffix=".part")
            except OSError:
                return
            temporary = Path(name)
            try:
                os.close(handle)
                conn.execute("ATTACH DATABASE ? AS slot", (str(temporary),))
                try:
                    # The file is unpublished until the rename below, so it needs no journal; the one fsync
                    # before the rename keeps a crash from publishing a torn copy.
                    conn.execute("PRAGMA slot.journal_mode=OFF")
                    conn.execute("PRAGMA slot.synchronous=OFF")
                    columns = ", ".join(quote(name) for name in slot.columns)
                    conn.execute("BEGIN")
                    try:
                        conn.execute("CREATE TABLE slot.meta(basis, report)")
                        conn.execute("INSERT INTO slot.meta VALUES (?, ?)", (slot.basis, json.dumps(report)))
                        conn.execute(f"CREATE TABLE slot.rows AS SELECT {columns} FROM {quote(slot.table)}"
                                     f"{_copy_order(slot.columns)}")
                    except BaseException:
                        with suppress(sqlite3.Error):
                            conn.execute("ROLLBACK")
                        raise
                    conn.execute("COMMIT")
                finally:
                    conn.execute("DETACH DATABASE slot")
                with open(temporary, "rb+") as written:
                    os.fsync(written.fileno())
                self._staged.append((temporary, slot.path))
            except (sqlite3.Error, OSError):
                _remove(temporary)
                return

    def publish(self, deadline) -> None:
        if error := deadline.expired():
            raise error
        if not self._staged:
            return
        for temporary, target in self._staged:
            with suppress(OSError):
                os.replace(temporary, target)
        self._evict()

    def discard(self) -> None:
        for temporary, _ in self._staged:
            _remove(temporary)
        self._staged.clear()

    def _evict(self) -> None:
        try:
            # A ``.part`` file is a copy that a crash left unpublished; counted with the rest, it goes oldest first.
            entries = [(entry.stat().st_mtime, entry.stat().st_size, entry) for entry in self.directory.iterdir()
                       if entry.suffix in (".sqlite", ".part")]
        except OSError:
            return
        total = sum(size for _, size, _ in entries)
        for _, size, entry in sorted(entries, key=lambda item: item[0]):
            if total <= CACHE_BYTES:
                break
            _remove(entry)
            total -= size


def _touch(path: Path) -> None:
    try:
        now = time.time()
        os.utime(path, (now, now))
    except OSError:
        pass


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass
