"""The SQLite policy of the governed SQL mode: what a statement may call, read and build.

Stdlib only, so the worker process that compiles and runs a caller's statement imports it without the
store, which costs seconds to load. The parent process and the worker apply the same policy from here.
"""

from __future__ import annotations

import functools
import sqlite3
from contextlib import closing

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
MIB = 1024 * 1024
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
SANDBOX_LIMITS = (
    *STATEMENT_LIMITS,
    (sqlite3.SQLITE_LIMIT_LENGTH, MIB),
    (sqlite3.SQLITE_LIMIT_ATTACHED, 0),
    (sqlite3.SQLITE_LIMIT_WORKER_THREADS, 0),
)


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


def authorizer(tables, denied: list, selects: list | None = None, reads: list | None = None, *, unread=(),
               check: str | None = None):
    """The authorizer of discovery and the sandbox: SELECT, reads of ``tables``, json_each and json_tree,
    recursive common table expressions and the allowlisted functions; every other action is denied and named.

    Discovery passes ``selects`` and ``reads`` to learn whether the statement selects and which
    ``(table, column)`` pairs it reads; a column of "" is a read of the table's rows alone. ``check`` is the
    worker's own function around what the statement totals (`sql_totals`).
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
        if action == function and second and (second.lower() in ALLOWED_FUNCTIONS or second == check):
            return allow
        if action == _RECURSIVE:
            return allow
        denied.append(construct(action, first, second))
        return deny
    return decide


def view_authorizer(name: str, denied: list):
    """The authorizer of one saved view's ``CREATE TEMP VIEW``: that view and the temp schema rows it writes.

    Creating a view compiles none of its body, so the body's reads and calls meet the statement's own authorizer
    when a statement reads the view; anything else the create attempts is denied and named.
    """
    allow, deny = sqlite3.SQLITE_OK, sqlite3.SQLITE_DENY
    schema = (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_READ)

    def decide(action, first, second, database, _source):
        if action == sqlite3.SQLITE_CREATE_TEMP_VIEW and first == name:
            return allow
        if action in schema and first == "sqlite_temp_master" and database == "temp":
            return allow
        denied.append(construct(action, first, second))
        return deny
    return decide


def create_view(conn: sqlite3.Connection, name: str, body: str, limits, denied: list) -> None:
    """Create the temporary view ``name`` over ``body`` under ``limits`` and `view_authorizer`.

    The body is the caller's text and keeps the statement bound on its length; the prefix and the view's name are
    this module's, so the length bound grows by exactly their bytes for this one create.
    """
    prefix = f"CREATE TEMP VIEW {quote(name)} AS "
    apply_limits(conn, limits)
    bound = dict(limits)[sqlite3.SQLITE_LIMIT_SQL_LENGTH]
    conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, bound + len(prefix.encode("utf-8", "surrogatepass")))
    conn.set_authorizer(view_authorizer(name, denied))
    try:
        conn.execute(prefix + body).close()
    finally:
        conn.set_authorizer(None)
        conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, bound)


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

#: Discovery compiles with the statement bounds, plus the margin of its own ``EXPLAIN `` prefix on the length.
DISCOVERY_LIMITS = tuple((category, value + 64 if category == sqlite3.SQLITE_LIMIT_SQL_LENGTH else value)
                         for category, value in STATEMENT_LIMITS)
STATEMENT_BYTES = dict(STATEMENT_LIMITS)[sqlite3.SQLITE_LIMIT_SQL_LENGTH]
#: EXPLAIN compiles a statement into an eight-column program.
PROGRAM_COLUMNS = 8


def program_reads(conn, program, columns):
    """The reads the compiled program makes: every table a cursor opens and every column it takes from one.

    The authorizer misses some, such as the shared columns of a NATURAL JOIN, so the program is read as well.
    """
    roots = dict(conn.execute("SELECT rootpage, name FROM sqlite_schema WHERE type='table'").fetchall())
    opened: dict[int, set[str]] = {}
    for _address, opcode, first, second, third, *_ in program:
        if opcode == "OpenRead" and third == 0 and second in roots and roots[second] in columns:
            opened.setdefault(first, set()).add(roots[second])
    for tables in opened.values():
        for table in tables:
            yield table, ""
    for _address, opcode, first, second, *_ in program:
        if opcode == "Column" and first in opened:
            for table in opened[first]:
                if 0 <= second < len(columns[table]):
                    yield table, columns[table][second]
