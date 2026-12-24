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
import subprocess
import sys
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
#: How SQLite begins the two side files whose changes it reads itself.
_SIDECAR_STARTS = {"-wal": b"\x37\x7f\x06", "-journal": b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7"}
_SMALLEST_PAGE = 512
#: SQLite makes a `-shm` file of whole blocks of this size.
_SHM_BLOCK = 32 * 1024
#: From this size on a database has one page that belongs to nothing, for its locks.
_LOCKED_PAGE_AT = 1 << 30
#: What `PRAGMA table_xinfo` says of a column: one of a virtual table alone, and one that is worked out at each reading.
_NO_VALUE, _WORKED_OUT = 1, 2
#: The names under which SQLite gives the number of a row, unless a column has taken them.
_NUMBER_NAMES = ("rowid", "_rowid_", "oid")  # nosemgrep: ep-word-set -- SQLite fixes these names.
_PROGRESS_STEPS = 20_000
_READ_END_SECONDS = 30.0
_UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class Unreadable(Exception):
    """The file is a database that could not be read whole."""


class Damaged(str):
    """A text cell that is no UTF-8, with its bytes. What another encoding made of its letters is not known."""

    __slots__ = ("raw",)

    def __new__(cls, raw: bytes) -> Damaged:
        made = super().__new__(cls, raw.decode("utf-8", "replace"))
        made.raw = raw
        return made


class NotADatabase(Exception):
    """SQLite knows the file as something else, so it is read as an ordinary file."""


@dataclass(slots=True)
class Table:
    name: str
    columns: list[str]
    #: The primary key, else nothing: the row number then finds a row again.
    key: list[str]
    #: The name under which SQLite gives a row's number, so that a reading can go on from it. Empty without one.
    number: str
    #: The columns that name one row: the last of the primary key and of each unique index.
    naming: list[str]
    declaration: str
    #: Whether the key alone names one row. An ordinary table can hold it empty in several rows.
    exact: bool = True


@dataclass(slots=True)
class Row:
    table: Table
    number: int | None
    key: tuple[object, ...]
    #: Values by column, and a typed row's values by the names of its fields.
    cells: dict[str, object]
    #: The value of the first primary key column. Rows of several tables that share it are one entry with its versions.
    family: tuple[str, object] | None
    names: tuple[str, ...]
    #: The columns as they are stored, which lead to the page that the row belongs to.
    stored: dict[str, object]
    #: A typed row that its own layout cannot read.
    unread: bool = False

    @property
    def address(self) -> tuple[object, ...]:
        """What finds the row again. A key that is written text can hold the words, so its digest stands for it."""
        parts = tuple(key_part(value) for value in self.key)
        # Two rows can hold one key: empty, or in bytes that are no text and read alike.
        alike = any(value is None or (isinstance(value, str) and "\ufffd" in value) for value in self.key)
        return (*parts, self.number) if alike and self.number is not None else parts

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
    #: Where the last page ends, when more bytes follow it.
    end: int = 0
    #: A column is worked out at each reading. What it takes to do that nobody can bound or stop, so it is not read.
    computed: bool = False
    before: dict[str, tuple[int, int]] = field(default_factory=dict)
    _shared: dict[str, object] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        """Whether the file was written while it was read as one that nobody writes."""
        return "-shm" not in self.before and state(self.path) != self.before

    def rows(self, table: Table, after: object = None) -> Iterator[Row]:
        """The rows of a table in a fixed order, from the first or after the one that `after` names."""
        if after is not None and table.number:
            yield from self._select(table, f"WHERE {table.number} > ?", (after,))
            return
        passed = 0
        if after is not None:
            passed = next((number for number, key in enumerate(self._keys(table), 1) if tuple(map(key_part, key)) == after), 0)
        before = None
        for row in self._select(table, "", (), passed):
            if not table.exact and row.address == before:
                self.partial = "a table has rows that nothing tells apart"
                continue
            before = row.address
            yield row

    def row(self, table_name: str, address: tuple[object, ...]) -> Row | None:
        table = next((table for table in self.tables if table.name == table_name), None)
        if table is None:
            return None
        columns = [*map(_quoted, table.key), table.number]
        known = [(column, value) for column, value in zip(columns, address, strict=False)
                 if not (isinstance(value, str) and value.startswith("sha256:"))]
        where = " AND ".join(f"{column} IS ?" for column, _value in known)
        rows = self._select(table, f"WHERE {where}" if where else "", tuple(value for _column, value in known))
        return next((row for row in rows if row.address == address), None)

    def reached(self) -> bool:
        """Whether the tables take up all pages of the file, but for the ones that SQLite counts as free."""
        pages, free, kept, size = (
            self.conn.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "freelist_count", "auto_vacuum", "page_size"))
        try:
            used = self.conn.execute("SELECT count(*) FROM dbstat").fetchone()[0]
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                raise Stopped from None
            # This build of SQLite cannot count them. An empty list beside full pages still shows.
            used = pages if any(table.declaration for table in self.tables) else 1
        # A file that shrinks by itself keeps one page in a hundred, at most, for a list of its own.
        spare = pages // 100 + 2 if kept else int(pages * size > _LOCKED_PAGE_AT)
        return used + free + spare >= pages

    def asked(self, query: str, value: object) -> list[str]:
        """The texts that a store's own query gives for a value; none where this database lacks the tables for it."""
        try:
            rows = self.conn.execute(query, (value,)).fetchall()
        except sqlite3.Error as error:
            if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                raise Stopped from None
            return []
        return [text for row in rows for text in row if isinstance(text, str)]

    def _keys(self, table: Table) -> Iterator[tuple[object, ...]]:
        yield from self.conn.execute(f"SELECT {_listed(table.key)} FROM {_quoted(table.name)} ORDER BY {_listed(table.key)}")  # noqa: S608 - names of this file's own schema, quoted

    def _select(self, table: Table, where: str, values: tuple[object, ...], passed: int = 0) -> Iterator[Row]:
        number = table.number or "NULL"
        order = table.number or _listed(table.key)
        try:
            for number_, *cells in self.conn.execute(
                f"SELECT {number}, {_listed(table.columns)} FROM {_quoted(table.name)} {where} ORDER BY {order} LIMIT -1 OFFSET {passed}", values,  # noqa: S608 - names of this file's own schema, quoted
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
            cells,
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
        row.cells = {name: value for name, value in cells.items() if value is not None and value not in ("", b"")} | row.cells
        return row

    def _decoded(self, layout: Layout, table: str, columns: list[object]) -> dict[str, object]:
        from ..collection_store import typed_storage

        if table not in self._shared:
            self._shared[table] = typed_storage.shared_metadata(self.conn, layout)
        return typed_storage.decode_row(layout, columns, connection=self.conn, metadata=self._shared[table])


def may_be_database(path: Path, size: int) -> bool:
    return size > 0 and size % _SMALLEST_PAGE == 0 or path.name.endswith(_SUFFIXES)


@contextmanager
def opened(path: Path, stop: Callable[[], bool], *, records: bool = False) -> Iterator[Database]:
    """The database at `path` in one consistent state, with every ordinary table that it declares.

    `records` says that it is the program's own record store, whose modules then say how its rows are read.
    """
    before = state(path)
    try:
        with closing(_connected(path, before, stop)) as conn:
            tables, computed = _tables(conn)
            database = Database(conn, path, tables, set(), computed=computed, before=before)
            if "-shm" not in before and before.keys() & {"-wal", "-journal"}:
                database.partial = "the last changes of this database are in a file that only its program may open"
            if records:
                _know_rows(database, stop)
            pages, size = (conn.execute(f"PRAGMA {name}").fetchone()[0] for name in ("page_count", "page_size"))
            # With a write-ahead log the file keeps old pages until the program shortens it.
            if "-wal" not in before and before[""][0] > pages * size:
                database.end = pages * size
            elif "-wal" not in before and before[""][0] < pages * size:
                database.partial = "the file ends inside a page"
            yield database
    except sqlite3.DatabaseError as error:
        _raise(error, path)


def _connected(path: Path, state: dict[str, tuple[int, int]], stop: Callable[[], bool]) -> sqlite3.Connection:
    mode = "mode=ro" if "-shm" in state else "mode=ro&immutable=1"
    conn = sqlite3.connect(f"{path.absolute().as_uri()}?{mode}", uri=True, timeout=1.0)
    try:
        conn.text_factory = _as_text
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_UNPACKED_BYTES)
        conn.set_progress_handler(stop, _PROGRESS_STEPS)
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("BEGIN")
    except BaseException:
        conn.close()
        raise
    return conn


def _as_text(raw: bytes) -> str:
    try:
        return raw.decode()
    except UnicodeDecodeError:
        return Damaged(raw)


def _raise(error: sqlite3.DatabaseError, path: Path) -> None:
    code = getattr(error, "sqlite_errorcode", None)
    if code == sqlite3.SQLITE_INTERRUPT:
        raise Stopped from None
    if code == sqlite3.SQLITE_NOTADB and not path.name.endswith(_SUFFIXES):
        raise NotADatabase from None
    raise Unreadable("the database is damaged or could not be opened") from None


def side_file(path: Path) -> bool:
    """Whether SQLite keeps the file at `path` beside a database, and not a person who gave it such a name.

    Opening a `-shm` file would drop the locks of this process, so its size and its database are asked instead. One that
    they do not explain stays unread.
    """
    for suffix in SIDECARS:
        if path.name.endswith(suffix):
            main = path.with_name(path.name.removesuffix(suffix))
            if not (main.is_file() and may_be_database(main, main.stat().st_size)):
                return False
            if (start := _SIDECAR_STARTS.get(suffix)) is not None:
                with path.open("rb") as stream:
                    return stream.read(len(start)) == start
            size = path.stat().st_size
            try:
                with opened(main, bool) as database:
                    logged = database.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            except NotADatabase:
                return False
            if not size or logged and size % _SHM_BLOCK == 0:
                return True
            raise Unreadable("a file beside a database is not what SQLite keeps there")
    return False


#: Reads the end of a file in a process of its own, which holds no lock on it that closing could drop.
_READ_END = (
    "import sys; path, start, most = sys.stdin.buffer.read().split(b'\\0'); stream = open(path, 'rb'); "
    "stream.seek(int(start)); sys.stdout.buffer.write(stream.read(int(most)))"
)


def bytes_after(path: Path, start: int) -> bytes:
    """What follows the last page of a database. The path goes in over a pipe, because others can see arguments."""
    asked = b"\0".join((os.fsencode(path.absolute()), str(start).encode(), str(MAX_UNPACKED_BYTES).encode()))
    try:
        return subprocess.run(  # noqa: S603 - this interpreter with a fixed script
            [sys.executable, "-I", "-c", _READ_END], input=asked, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=_READ_END_SECONDS, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise Unreadable from None


def state(path: Path) -> dict[str, tuple[int, int]]:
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


def _tables(conn: sqlite3.Connection) -> tuple[list[Table], bool]:
    """Every ordinary table, and whether one has a column that is worked out at each reading."""
    computed = False
    tables = [Table("sqlite_master", ["type", "name", "sql"], ["type", "name"], "rowid", [], "")]
    unnumbered = {row[1] for row in conn.execute("PRAGMA table_list") if row[4]}
    for name, sql in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND sql IS NOT NULL ORDER BY name"
    ).fetchall():
        # A virtual table keeps its values in ordinary tables of its own, which are read.
        if sql.lstrip().upper().startswith("CREATE VIRTUAL"):
            continue
        listed = conn.execute(f"PRAGMA table_xinfo({_quoted(name)})").fetchall()
        columns = [column for column in listed if column[6] not in (_NO_VALUE, _WORKED_OUT)]
        computed = computed or any(column[6] == _WORKED_OUT for column in listed)
        key = [column[1] for column in sorted((c for c in columns if c[5]), key=lambda c: c[5])]
        naming, names = key[-1:], [column[1] for column in columns]
        for index in conn.execute(f"PRAGMA index_list({_quoted(name)})").fetchall():
            if index[2]:
                naming += [part[2] for part in conn.execute(f"PRAGMA index_info({_quoted(index[1])})") if part[2] in names][-1:]
        taken = {column.lower() for column in names}
        number = "" if name in unnumbered else next((number for number in _NUMBER_NAMES if number not in taken), "")
        exact = bool(number) or name in unnumbered
        tables.append(Table(name, names, key if number or key else names, number, list(dict.fromkeys(naming)), sql, exact))
    return tables, computed


def _know_rows(database: Database, stop: Callable[[], bool]) -> None:
    """Learn from the record store's own modules how its typed rows are read and which tables it can build again."""
    from ..collection_store import derived_rows, schema, typed_storage

    names = {table.name for table in database.tables}
    try:
        if "typed_encoding_mappings" in names:
            database.rebuilt = schema.rebuildable_tables(database.conn)
            database.layouts = typed_storage.row_layouts(database.conn)
            # A query table of rows that stand in full elsewhere.
            database.rebuilt |= {name for name in names if name.startswith("cq_") and name not in database.layouts}
        store = database.path.with_name("collections.sqlite")
        if database.path.name == derived_rows.FILENAME:
            database.rebuilt = names | {"sqlite_master"}
            if store.is_file():
                with closing(_connected(store, state(store), stop)) as beside:
                    database.layouts = derived_rows.row_layouts(beside)
    except (sqlite3.Error, typed_storage.TypedStorageError, ValueError, KeyError) as error:
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise Stopped from None
        database.partial = "the record store does not say how its rows are to be read"


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _listed(names: list[str]) -> str:
    return ", ".join(map(_quoted, names))
