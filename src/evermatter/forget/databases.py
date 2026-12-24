"""The rows of a SQLite file, one at a time, read through SQLite and without leaving a trace beside it.

The file is never opened with an ordinary descriptor: closing one drops the record locks that this
process holds on it through its own connections. A database that no connection has open is read
`immutable=1`, because `mode=ro` would leave a `-wal` and a `-shm` file behind. One with a `-shm` file
is in use, so it is read `mode=ro`, which sees the writer's commits and never waits for its lock.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .unpack import MAX_UNPACKED_BYTES, Stopped

if TYPE_CHECKING:
    from ..collection_store.typed_storage import Layout

#: The files that SQLite keeps beside a database. Their words are the database's own rows.
SIDECARS = ("-wal", "-shm", "-journal")  # nosemgrep: ep-word-set -- SQLite fixes these file endings.
#: File endings under which a file that SQLite refuses is a damaged database and no other kind of file.
_SUFFIXES = (".sqlite", ".sqlite3", ".db")  # nosemgrep: ep-word-set -- Customary file endings of one file format.
_SMALLEST_PAGE = 512
_PROGRESS_STEPS = 20_000
_UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class Unreadable(Exception):
    """The file is a database that could not be read whole."""


class NotADatabase(Exception):
    """SQLite knows the file as something else, so it is read as an ordinary file."""


@dataclass(slots=True)
class Table:
    name: str
    columns: list[str]
    #: The primary key, else nothing: the row number then finds a row again.
    key: list[str]
    #: Whether SQLite numbers the rows, so that a reading can go on from a number.
    numbered: bool
    #: The columns that name one row: the last of the primary key and of each unique index.
    naming: list[str]
    declaration: str


@dataclass(slots=True)
class Row:
    table: Table
    number: int | None
    key: tuple[object, ...]
    #: Texts and byte values by column, and a typed row's values by the names of its fields.
    cells: dict[str, object]
    #: The value of the first primary key column. Rows of several tables that share it are one entry with its versions.
    family: tuple[str, object] | None
    names: tuple[str, ...]
    #: A typed row that its own layout cannot read.
    unread: bool = False

    @property
    def address(self) -> tuple[object, ...]:
        """What finds the row again. A key that is written text can hold the words, so its digest stands for it."""
        return tuple(key_part(value) for value in self.key)

    @property
    def after(self) -> object:
        return self.address if self.number is None else self.number


def key_part(value: object) -> object:
    if value is None or isinstance(value, int) or (isinstance(value, str) and _UUID_RE.fullmatch(value)):
        return value
    return f"sha256:{hashlib.sha256(repr(value).encode('utf-8', 'replace')).hexdigest()[:16]}"


@dataclass(slots=True)
class Database:
    conn: sqlite3.Connection
    path: Path
    tables: list[Table]
    #: The tables that the program builds again from the others.
    rebuilt: set[str]
    layouts: dict[str, Layout] = field(default_factory=dict)
    #: Why the rows are not the whole database.
    partial: str = ""
    before: dict[str, tuple[int, int]] = field(default_factory=dict)
    _shared: dict[str, object] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        """Whether the file was written while it was read as one that nobody writes."""
        return "-shm" not in self.before and _state(self.path) != self.before

    def rows(self, table: Table, after: object = None) -> Iterator[Row]:
        """The rows of a table in a fixed order, from the first or after the one that `after` names."""
        start: tuple[object, ...] | None = None
        if after is not None:
            start = (after,) if table.numbered else next(
                (key for key in self._keys(table) if tuple(map(key_part, key)) == after), None)
        where = ""
        if start is not None:
            by = "rowid" if table.numbered else f"({_listed(table.key)})"
            where = f"WHERE {by} > ({', '.join('?' * len(start))})"
        yield from self._select(table, where, start or ())

    def row(self, table_name: str, address: tuple[object, ...]) -> Row | None:
        table = next((table for table in self.tables if table.name == table_name), None)
        if table is None:
            return None
        columns = table.key or ["rowid"]
        known = [(column, value) for column, value in zip(columns, address, strict=False)
                 if not (isinstance(value, str) and value.startswith("sha256:"))]
        where = " AND ".join(f"{'rowid' if column == 'rowid' else _quoted(column)} IS ?" for column, _value in known)
        rows = self._select(table, f"WHERE {where}" if where else "", tuple(value for _column, value in known))
        return next((row for row in rows if row.address == address), None)

    def _keys(self, table: Table) -> Iterator[tuple[object, ...]]:
        yield from self.conn.execute(f"SELECT {_listed(table.key)} FROM {_quoted(table.name)} ORDER BY {_listed(table.key)}")  # noqa: S608 - names of this file's own schema, quoted

    def _select(self, table: Table, where: str, values: tuple[object, ...]) -> Iterator[Row]:
        number = "rowid" if table.numbered else "NULL"
        order = "rowid" if table.numbered else _listed(table.key)
        try:
            for number_, *cells in self.conn.execute(
                f"SELECT {number}, {_listed(table.columns)} FROM {_quoted(table.name)} {where} ORDER BY {order}", values,  # noqa: S608 - names of this file's own schema, quoted
            ):
                yield self._row(table, number_, dict(zip(table.columns, cells, strict=True)))
        except sqlite3.DataError:
            self.partial = "a stored value is larger than the search reads"
        except sqlite3.OperationalError as error:
            _raise(error, self.path)
        except sqlite3.DatabaseError as error:
            _raise(error, self.path)

    def _row(self, table: Table, number: int | None, cells: dict[str, object]) -> Row:
        first = cells[table.key[0]] if table.key else None
        row = Row(
            table, number, tuple(cells[column] for column in table.key) if table.key else (number,), {},
            None if first is None else (table.key[0], first),
            tuple(value for column in table.naming if isinstance(value := cells[column], str)
                  and (_UUID_RE.fullmatch(value) or value.lower().endswith(".md"))),
        )
        if (layout := self.layouts.get(table.name)) is not None:
            columns = (*layout.value_columns, "r")
            try:
                values = self._decoded(layout, table.name, [cells[column] for column in columns])
            except Exception as error:  # noqa: BLE001 - whatever a damaged row makes its decoder raise
                if isinstance(error, sqlite3.OperationalError):
                    _raise(error, self.path)
                row.unread = True
            else:
                cells = {column: value for column, value in cells.items() if column not in columns} | values
                row.cells = {name: value for name, value in cells.items() if name in values and value is not None}
        row.cells = {name: value for name, value in cells.items() if isinstance(value, (str, bytes)) and value} | row.cells
        return row

    def _decoded(self, layout: Layout, table: str, columns: list[object]) -> dict[str, object]:
        from ..collection_store import typed_storage

        if table not in self._shared:
            self._shared[table] = typed_storage.shared_metadata(self.conn, layout)
        return typed_storage.decode_row(layout, columns, connection=self.conn, metadata=self._shared[table])


def may_be_database(path: Path, size: int) -> bool:
    return size > 0 and size % _SMALLEST_PAGE == 0 or path.name.endswith(_SUFFIXES)


@contextmanager
def opened(path: Path, stop: Callable[[], bool]) -> Iterator[Database]:
    """The database at `path` in one consistent state, with every ordinary table that it declares."""
    before = _state(path)
    try:
        with closing(_connected(path, before, stop)) as conn:
            database = Database(conn, path, _tables(conn), set(), before=before)
            if "-shm" not in before and before.keys() & {"-wal", "-journal"}:
                database.partial = "the last changes of this database are in a file that only its program may open"
            _know_rows(database, stop)
            yield database
    except sqlite3.DatabaseError as error:
        _raise(error, path)


def _connected(path: Path, state: dict[str, tuple[int, int]], stop: Callable[[], bool]) -> sqlite3.Connection:
    mode = "mode=ro" if "-shm" in state else "mode=ro&immutable=1"
    conn = sqlite3.connect(f"{path.absolute().as_uri()}?{mode}", uri=True, timeout=1.0)
    try:
        conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_UNPACKED_BYTES)
        conn.set_progress_handler(stop, _PROGRESS_STEPS)
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
    except BaseException:
        conn.close()
        raise
    return conn


def _raise(error: sqlite3.DatabaseError, path: Path) -> None:
    code = getattr(error, "sqlite_errorcode", None)
    if code == sqlite3.SQLITE_INTERRUPT:
        raise Stopped from None
    if code == sqlite3.SQLITE_NOTADB and not path.name.endswith(_SUFFIXES):
        raise NotADatabase from None
    raise Unreadable("the database is damaged or could not be opened") from None


def _state(path: Path) -> dict[str, tuple[int, int]]:
    """Size and time of the file and of each file beside it that holds anything."""
    found = {}
    for suffix in ("", *SIDECARS):
        try:
            info = os.lstat(f"{path}{suffix}")
        except OSError:
            continue
        if info.st_size or suffix == "-shm":
            found[suffix] = (info.st_size, info.st_mtime_ns)
    return found


def _tables(conn: sqlite3.Connection) -> list[Table]:
    tables = [Table("sqlite_master", ["type", "name", "sql"], ["type", "name"], True, [], "")]
    unnumbered = {row[1] for row in conn.execute("PRAGMA table_list") if row[4]}
    for name, sql in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND sql IS NOT NULL ORDER BY name"
    ).fetchall():
        # A virtual table keeps its values in ordinary tables of its own, which are read.
        if sql.lstrip().upper().startswith("CREATE VIRTUAL"):
            continue
        columns = conn.execute(f"PRAGMA table_info({_quoted(name)})").fetchall()
        key = [column[1] for column in sorted((c for c in columns if c[5]), key=lambda c: c[5])]
        naming = key[-1:]
        for index in conn.execute(f"PRAGMA index_list({_quoted(name)})").fetchall():
            if index[2]:
                naming += [part[2] for part in conn.execute(f"PRAGMA index_info({_quoted(index[1])})") if part[2]][-1:]
        names = [column[1] for column in columns]
        tables.append(Table(name, names, key, name not in unnumbered, list(dict.fromkeys(naming)), sql))
    return tables


def _know_rows(database: Database, stop: Callable[[], bool]) -> None:
    """Learn from the record store's own modules how its typed rows are read and which tables it can build again."""
    from ..collection_store import derived_rows, schema, typed_storage

    names = {table.name for table in database.tables}
    try:
        if "typed_encoding_mappings" in names and "collections" in names:
            database.rebuilt = schema.rebuildable_tables(database.conn)
            database.layouts = typed_storage.row_layouts(database.conn)
            # A query table of rows that stand in full elsewhere.
            database.rebuilt |= {name for name in names if name.startswith("cq_") and name not in database.layouts}
        store = database.path.with_name("collections.sqlite")
        if database.path.name == derived_rows.FILENAME:
            database.rebuilt = names | {"sqlite_master"}
            if store.is_file():
                with closing(_connected(store, _state(store), stop)) as beside:
                    database.layouts = derived_rows.row_layouts(beside)
    except (sqlite3.Error, typed_storage.TypedStorageError, ValueError, KeyError) as error:
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise Stopped from None
        database.partial = "the record store does not say how its rows are to be read"


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _listed(names: list[str]) -> str:
    return ", ".join(map(_quoted, names))
