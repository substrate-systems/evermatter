"""The rows of a database under their natural keys, and how two writers of the same rows differ, each difference in a class.

Two checks of the save core share it: the save oracle (`benchmarks/write_conformance`), which gives the same save to
Python and to the core, and the audit of its real saves (`save_audit`), which derives the rows of a saved page again.

Rows are keyed by the table's own key. A surrogate id (a number that the table handed out) is replaced, where it
stands and wherever another row refers to it, by the natural key of the row that it names, so two writers that insert
in another order compare equal and two that differ in content do not. Values are kept as SQLite returns them.

A row that differs carries its own class: the table and column and how (`missing`: only Python has it; `extra`: only
the candidate has it; `value`). `unproved` says that a save claims more than its store proves.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from . import lexstore
from .reply_judge import Diff

STORE = "store"
UNPROVED = "unproved"
#: The SQL function that `trigger_statements` report to.
REPORT = "stored_rows_changed"
_VIRTUAL = "virtual"
# An index keeps its rows in this table of its own, whose id is the index row's rowid.
_CONTENT = "_content"
_ABSENT = "<absent>"
_SHOWN = 160

# --- reading ----------------------------------------------------------------------------------


class Address(NamedTuple):
    """One stored row: its place (`store`, or `<place>:<path>` for another file), its table and its natural key."""

    sink: str
    table: str
    key: tuple[Any, ...]


Row = tuple[Any, ...]
Rows = dict[Address, Row]
Columns = dict[tuple[str, str], tuple[str, ...]]
# The rows of a table to read, by declared key or rowid; None means every row.
Keys = Collection[Row] | None


class Surrogate(NamedTuple):
    """A number that ``table`` hands out: the columns that say which row it is, and the columns that refer to it."""

    table: str
    column: str
    natural: tuple[str, ...]
    referrers: tuple[str, ...]


SURROGATES = (
    Surrogate("item_rows", "row_id", ("collection_id", "item_key"), ("*.row_id", "*.last_row_id")),
    Surrogate("sensitivity_items", "item_id", ("key",), (
        "sensitivity_*.item_id", "sensitivity_*.stater", "sensitivity_edges.citer", "sensitivity_edges.target",
    )),
)


#: A full-text index that indexes no row of another table, and the column in which each of its rows says what it is.
_INDEX_KEYS = {"anchor_terms": "anchor_id"}


def reader(path: Path) -> sqlite3.Connection:
    """A read-only connection that never becomes the file's last writer and so never checkpoints it."""
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)


def tables(conn: sqlite3.Connection) -> dict[str, str]:
    """The store's own tables and full-text indexes with their kind; the tables inside an index are left out."""
    return dict(conn.execute(
        "SELECT name, type FROM pragma_table_list WHERE schema = 'main' AND type IN ('table', 'virtual') "
        "AND name NOT LIKE 'sqlite~_%' ESCAPE '~'"
    ))


def key_columns(conn: sqlite3.Connection, table: str) -> tuple[list[str], list[str]]:
    """The table's columns, and those of its declared primary key, which may be none."""
    info = conn.execute(f'PRAGMA table_xinfo("{table}")').fetchall()
    columns = [row[1] for row in info if row[6] != 1]
    return columns, [row[1] for row in sorted((row for row in info if row[5]), key=lambda row: row[5])]


def read(conn: sqlite3.Connection, sink: str, wanted: Mapping[str, Keys]) -> tuple[Rows, Columns]:
    """The rows of the ``wanted`` tables that this connection sees, all of a table or only the given keys, and the
    columns of each table."""
    rows: Rows = {}
    columns: Columns = {}
    kinds = tables(conn)
    names = _Names(conn, kinds)
    for table in sorted(wanted.keys() & kinds.keys()):
        columns[sink, table], found = _rows(conn, table, names, wanted[table], indexed=kinds[table] == _VIRTUAL)
        rows.update({Address(sink, table, key): row for key, row in found})
    return rows, columns


def _parent(conn: sqlite3.Connection, table: str) -> str | None:
    parent = lexstore.FULLTEXT_PARENT_TABLES.get(table)
    return parent if parent and conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (parent,)).fetchone() else None


class _Names:
    """Turns a surrogate number into the natural key of the row it names. It reads a table's names when it needs them."""

    def __init__(self, conn: sqlite3.Connection, tables: Mapping[str, str]) -> None:
        self._conn = conn
        self._stored = [surrogate for surrogate in SURROGATES if surrogate.table in tables]
        self._known: dict[Surrogate, dict[int, str]] = {}

    def column(self, table: str, column: str) -> dict[int, str] | None:
        """The names for the numbers in this column, or None when it holds no surrogate."""
        for surrogate in self._stored:
            if any(fnmatchcase(f"{table}.{column}", pattern) for pattern in surrogate.referrers):
                if surrogate not in self._known:
                    chosen = ", ".join(f'"{name}"' for name in (surrogate.column, *surrogate.natural))
                    found = self._conn.execute(f'SELECT {chosen} FROM "{surrogate.table}"')
                    self._known[surrogate] = {row[0]: "/".join(map(str, row[1:])) for row in found}
                return self._known[surrogate]
        return None


def _rows(
    conn: sqlite3.Connection, table: str, names: _Names, wanted: Keys, *, indexed: bool,
) -> tuple[tuple[str, ...], list[tuple[tuple[Any, ...], Row]]]:
    columns, declared = key_columns(conn, table)
    key = declared or columns
    # What `wanted` names a row by: its declared key, or its rowid.
    by = [f'"{name}"' for name in declared] or ["rowid"]
    if indexed:
        # A full-text row has no key of its own: it is read through the row that it indexes.
        parent = _parent(conn, table)
        whole, own = key_columns(conn, parent) if parent else ([], [_INDEX_KEYS.get(table, "rowid")])
        key = own or whole
        by = ["i.rowid"]
        source = f'"{table}" AS i LEFT JOIN "{parent}" AS p ON p.rowid = i.rowid' if parent else f'"{table}" AS i'
        selected = ", ".join([*(f'{"p" if parent else "i"}."{name}"' for name in key), *(f'i."{name}"' for name in columns)])
    else:
        source, selected = f'"{table}"', ", ".join(f'"{name}"' for name in (*key, *columns))
    translated = [names.column(table, name) for name in (*key, *columns)]
    seen: Counter[tuple[Any, ...]] = Counter()
    found = []
    query = f"SELECT {selected} FROM {source}"
    if wanted is None:
        listed: Iterable[Row] = conn.execute(query)
    else:
        # A full-text index finds a rowid by `=` alone; any other test of it reads the whole index for each key.
        query += " WHERE " + " AND ".join(f"{name} {'=' if indexed else 'IS'} ?" for name in by)
        listed = (row for one in sorted(wanted, key=repr) for row in conn.execute(query, one))
    for raw in listed:
        row = tuple(
            value if known is None else known.get(value, value) for known, value in zip(translated, raw, strict=True)
        )
        natural, values = row[: len(key)], row[len(key):]
        seen[natural] += 1
        # Only a table without a key, or an index row that outlived its parent, repeats one: number the repeats.
        found.append((natural if seen[natural] == 1 else (*natural, f"#{seen[natural]}"), values))
    return tuple(columns), found


def reports(conn: sqlite3.Connection) -> Iterator[tuple[str, str, str, list[list[str]]]]:
    """What a trigger needs to report each row that a statement touches: the table, the table that holds its rows, the
    operation, and the SQL of the row's key for each image of the row, the old one and the new one.

    The change journal is left out: its rows say only that a page moved.
    """
    for table, kind in sorted(tables(conn).items()):
        if table == lexstore.CHANGE_JOURNAL:
            continue
        indexed = kind == _VIRTUAL
        key = ["id"] if indexed else [f'"{name}"' for name in key_columns(conn, table)[1]] or ["rowid"]
        for operation, images in (("INSERT", ("NEW",)), ("DELETE", ("OLD",)), ("UPDATE", ("OLD", "NEW"))):
            yield table, f"{table}{_CONTENT}" if indexed else table, operation, [
                [f"{image}.{name}" for name in key] for image in images]


def trigger_statements(conn: sqlite3.Connection) -> Iterator[str]:
    """One TEMP trigger per table and operation, each of which reports the table and the row's key to `REPORT`."""
    for number, (table, holder, operation, keys) in enumerate(reports(conn)):
        told = " ".join(f"SELECT {REPORT}('{table}', {', '.join(key)});" for key in keys)
        yield f'CREATE TEMP TRIGGER stored_rows_{number} AFTER {operation} ON main."{holder}" BEGIN {told} END'


# --- what is not held equal -------------------------------------------------------------------


class Declared(NamedTuple):
    """Why a value may differ, and whether it must still move in both twins or in neither.

    A value that the save itself draws at random must move whenever Python's does: a core that leaves it alone
    hides its save from the reader that watches it. A value that a timer writes may move at any time.
    """

    reason: str
    moves: bool
    #: Whether a later turn may fill the value in, so that it is still empty in one twin after the step that needs it.
    late: bool = False
    #: Whether a timer of the store's own thread writes the row, so that it can also move between two saves.
    by_itself: bool = False
    #: Whether the value is a number that the candidate may only have further on than Python, and never behind it.
    ahead: bool = False


class Field(NamedTuple):
    """Where a value stands: the place, the table, the row's key and the column. Each part is a pattern."""

    sink: str
    table: str
    key: str
    column: str


#: Values of the store that differ between two correct saves of the same request. The oracle adds the files beside
#: the store (`write_conformance.declared`). Nothing that a save means belongs here.
DECLARED: dict[Field, Declared] = {
    Field(STORE, "store_meta", "revision_token", "value"): Declared("SQLite's randomblob mints it inside a trigger", True),
    Field(STORE, "unit_revisions", "*", "revision"): Declared("SQLite's randomblob mints it inside a trigger", True),
    Field(STORE, "store_meta", "vault_store_entity_names", "value"): Declared(
        "the commit draws it, Python by uuid4 and the core by randomblob; a reader asks only whether it moved", True),
    Field(STORE, "meta", "frequency_revision", "value"): Declared("a copy of store_meta.revision_token", True),
    Field(STORE, "store_meta", "*published_replica*", "*"): Declared(
        "the publication timer writes it after the save", False, by_itself=True),
    Field(STORE, "store_meta", "vault_store_wal", "*"): Declared(
        "says how far the write-ahead log has grown, which a run on a copy never empties", False, by_itself=True),
    Field(STORE, "store_meta", "core.*", "*"): Declared(
        "how the worker's caches follow a commit of the core, and how it settles one; Python's own commit has no such row", False),
    Field(STORE, "store_meta", "save_rebuild:*", "*"): Declared(
        "a command offered to the core records its opening and withdrawal watermarks", False),
    Field(STORE, "projection_state", "*", "stat_identity"): Declared(
        "contains the file's inode number; the store thread's turn ends by time, and can leave a file that it wrote last "
        "without it until its next turn", True, late=True),
}


def normalised(
    sink: str, table: str, key: tuple[Any, ...], column: str, held: Mapping[Field, Declared] = DECLARED,
) -> Field | None:
    """The entry of ``held`` that declares this value, or None when it must be equal."""
    where = (sink, table, "|".join(map(str, key)), column)
    return next((field for field in held if all(map(fnmatchcase, where, field))), None)


def moves_by_itself(address: Address) -> bool:
    """Whether the whole row at ``address`` is declared as one that a timer writes, whatever the saves do."""
    entry = normalised(*address, "")
    return entry is not None and DECLARED[entry].by_itself


# --- comparing --------------------------------------------------------------------------------


@dataclass
class Twin:
    """One writer's stored state, moved on step by step from its base."""

    columns: Columns
    rows: Rows
    before: dict[Address, Row | None] = field(default_factory=dict)
    declared: Mapping[Field, Declared] = field(default_factory=lambda: DECLARED)

    def earlier(self, address: Address) -> Row | None:
        return self.before[address] if address in self.before else self.rows.get(address)

    def named(self, address: Address, row: Row | None) -> dict[str, Any]:
        """The row as its named values."""
        return {} if row is None else dict(zip(self.columns[address.sink, address.table], row, strict=True))


@dataclass
class Verdict:
    """What one step showed: its differences, how many were carried, and the declared fields that it needed."""

    diffs: list[Diff] = field(default_factory=list)
    carried: int = 0
    declared: Counter[Field] = field(default_factory=Counter)


def show(value: Any) -> str:
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    return json.dumps(text if len(text) <= _SHOWN else f"{text[:_SHOWN]}...", ensure_ascii=False)


def _apart(python: Any, candidate: Any) -> str:
    """Both values, from the first line in which two texts differ."""
    lines = [
        (value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)).splitlines()
        for value in (python, candidate)
    ]
    for ours, theirs in zip(*lines, strict=False):
        if ours != theirs:
            return f"python {show(ours)} / candidate {show(theirs)}"
    return f"python {show(python)} / candidate {show(candidate)} ({len(lines[0])} and {len(lines[1])} lines)"


def _opened(value: Any) -> Any:
    """A value as what a step of it is told by: an object, a number, or a list of lines or items."""
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return value
    if isinstance(value, str):
        try:
            read = json.loads(value)
        except ValueError:
            read = None
        if not isinstance(read, (dict, list, int)):
            return value.splitlines(keepends=True)
        value = read
    return [json.dumps(item, sort_keys=True) for item in value] if isinstance(value, list) else value


def _moved(before: list[str], after: list[str]) -> tuple[list[str], list[str]]:
    """The items that go and the items that come, each in their order."""
    gone, come = [], []
    for operation, start, end, begins, ends in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if operation != "equal":
            gone += before[start:end]
            come += after[begins:ends]
    return gone, come


def _still_apart(was: tuple[Any, Any], now: tuple[Any, Any]) -> bool:
    """Whether a step left Python's value and the candidate's apart by what they were apart before it, and by no more.

    Neither moved, or both moved the same way: a number by the same step, a text by the same lines, an object key by key.
    Everything else is a difference of this step, which an earlier one in the same value must not hide. A hash of a text
    that differs is one too, because nobody can tell from two hashes that move whether their texts moved the same way.
    The spacing and the key order of an object that already differed are not compared.
    """
    if now[0] == now[1] or was == now:
        return True
    if was[0] == was[1]:
        return False
    was_ours, was_theirs, ours, theirs = four = [_opened(value) for value in (*was, *now)]
    if all(isinstance(value, dict) for value in four):
        return all(
            _still_apart((was_ours.get(key, _ABSENT), was_theirs.get(key, _ABSENT)), (ours.get(key, _ABSENT), theirs.get(key, _ABSENT)))
            for key in {**was_ours, **was_theirs, **ours, **theirs})
    if all(isinstance(value, (int, float)) for value in four):
        return ours - was_ours == theirs - was_theirs
    if all(isinstance(value, list) for value in four):
        return _moved(was_ours, ours) == _moved(was_theirs, theirs) and _moved(was_ours, was_theirs) == _moved(ours, theirs)
    return False


def _is_ahead(python: Any, candidate: Any) -> bool:
    """Whether both values are whole numbers and the candidate's is the larger one."""
    try:
        return int(candidate) > int(python)
    except (TypeError, ValueError):
        return False


def row_diffs(python: Twin, candidate: Twin, address: Address, verdict: Verdict, name: str | None = None) -> None:
    """Add to ``verdict`` how the row at ``address`` differs. ``name`` stands for the table in the class.

    A difference that stood before the step and that the step left as it was is counted as carried. A row that only one
    side has is that only while the row itself stands still.
    """
    ours, theirs = python.rows.get(address), candidate.rows.get(address)
    if ours == theirs:
        return
    old_ours, old_theirs = python.earlier(address), candidate.earlier(address)
    name = name or address.table
    key = "|".join(map(str, address.key))
    if (ours is None) != (theirs is None):
        if (old_ours, old_theirs) == (ours, theirs):
            verdict.carried += 1
        elif (entry := normalised(*address, "", candidate.declared)) and not candidate.declared[entry].moves:
            verdict.declared[entry] += 1
        elif theirs is None:
            verdict.diffs.append(Diff(f"{name}:missing", f"python has the row {show(key)}"))
        else:
            verdict.diffs.append(Diff(f"{name}:extra", f"the candidate has the row {show(key)}"))
        return
    ours_named, theirs_named = python.named(address, ours), candidate.named(address, theirs)
    was_ours, was_theirs = python.named(address, old_ours), candidate.named(address, old_theirs)
    for column in dict.fromkeys((*ours_named, *theirs_named)):
        mine, other = ours_named.get(column, _ABSENT), theirs_named.get(column, _ABSENT)
        if mine == other:
            continue
        was_mine, was_other = was_ours.get(column, _ABSENT), was_theirs.get(column, _ABSENT)
        entry = normalised(*address, column, candidate.declared)
        rule = candidate.declared[entry] if entry else None
        if rule and rule.ahead and not _is_ahead(mine, other):
            rule = None
        if rule and (not rule.moves or (was_mine != mine) == (was_other != other) or (rule.late and None in (was_mine, was_other))):
            verdict.declared[entry] += 1
        elif not entry and _still_apart((was_mine, was_other), (mine, other)):
            verdict.carried += 1
        else:
            was = f", before {_apart(was_mine, was_other)}" if entry else ""
            verdict.diffs.append(Diff(f"{name}.{column}:value", f"{key}: {_apart(mine, other)}{was}"))


def strings(value: Any) -> Iterator[str]:
    """Every string in a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from strings(item)


def unproved(twin: Twin, reply: Any, *, claims: bool) -> list[Diff]:
    """What the twin's own store does not prove of its step. Judged on Python too, which must pass it.

    A reply that says saved is proved by a name or a hash in it that the step stored: a record's transition, or a page
    or an original that a new audit row and the stored bytes agree on. Links that an observation gained or lost leave
    its page alone, so the page that holds the observation proves them. Some replies name a page by its title only.
    The page of a refused row that is gone proves that it was discarded, of which no history tells. A reply that says
    the save was there already (`idempotent`) is proved by a page that it names and that the store holds.
    """
    found = []
    pages: dict[str, dict[str, Any]] = {}
    marks: set[str] = set()
    audited: set[tuple[Any, ...]] = set()
    kept_pages: set[str] = set()
    for address, before in twin.before.items():
        row = twin.rows.get(address)
        if address.sink != STORE:
            continue
        named = twin.named(address, row)
        if address.table == "store_pages":
            pages[address.key[0]] = named
            # A page that lost a link to it gets a new time, with the text and the revision that it had.
            stood = twin.named(address, before) if before is not None and named else {}
            if stood and all(stood[name] == named[name] for name in ("sha256", "revision")):
                kept_pages.add(address.key[0])
        elif before is None and address.table == "store_audit":
            audited.add((named["path"], named["sha256"], named["revision"]))
            audited.add((named["from_path"], None, named["revision"]))
            if named["operation"] == "delete":  # such a row carries the hash that the page had
                audited.add((named["path"], None, named["revision"]))
            path = named["path"]
            for table in ("store_pages", "store_binaries"):
                kept = Address(STORE, table, (path,))
                if twin.named(kept, twin.rows.get(kept)).get("sha256", _ABSENT) == named["sha256"]:
                    marks |= {path, named["sha256"]}
                    if isinstance(reply, dict) and reply.get("title") == PurePosixPath(path).stem:
                        marks.add(reply["title"])
        elif before is None and address.table == "store_relationship_history":
            link = Address(STORE, "store_relationships", address.key[:1])
            unit = Address(STORE, "store_unit_ids", (twin.named(link, twin.rows.get(link)).get("source_unit_id"),))
            page = Address(STORE, "store_pages", (twin.named(unit, twin.rows.get(unit)).get("parent_path"),))
            if page in twin.rows:
                marks |= {*page.key, twin.named(page, twin.rows[page])["sha256"]}
        elif before is None and address.table == "txns":
            marks |= {named["transition_id"], named["store_head_hash"]}
        elif before is None and address.table == "audit_effects":
            marks |= {str(named["item_key"]), str(named["hash_after"])}
        elif before is not None and row is None and address.table == "held_candidates":
            marks.add(twin.named(address, before)["view_path"])
    for path, page in sorted(pages.items()):
        if page and hashlib.sha256(page["body"]).hexdigest() != page["sha256"]:
            found.append(Diff(UNPROVED, f"the bytes of {show(path)} do not have the hash that is stored for them"))
        if page and path not in kept_pages and (path, page["sha256"], page["revision"]) not in audited:
            found.append(Diff(UNPROVED, f"{show(path)} changed, and no store_audit row carries its new hash"))
        elif not page and not any(audit[0] == path and audit[1] is None for audit in audited):
            found.append(Diff(UNPROVED, f"{show(path)} is gone, and no store_audit row says why"))
    if isinstance(reply, dict) and reply.get("idempotent") is True:
        marks |= {text for text in strings(reply) if Address(STORE, "store_pages", (text,)) in twin.rows}
    if claims and marks.isdisjoint(strings(reply)):
        found.append(Diff(UNPROVED, f"the reply says saved ({show(reply)}), and no row of this step proves it"))
    return found
