"""The rows of a SQLite file, read through SQLite and without leaving a trace beside it.

The file is never opened with an ordinary descriptor: closing one drops the record locks that this
process holds on it through its own connections. A database that no connection has open is read
`immutable=1`, because `mode=ro` would leave a `-wal` and a `-shm` file behind. One with a `-shm` file
is in use, so it is read `mode=ro`, which sees the writer's commits and never waits for its lock.
"""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from . import unpack

#: The files that SQLite keeps beside a database. Their words are the database's own rows.
SIDECARS = ("-wal", "-shm", "-journal")  # nosemgrep: ep-word-set -- SQLite fixes these file endings.
#: File endings under which a file that SQLite refuses is a damaged database and no other kind of file.
_SUFFIXES = (".sqlite", ".sqlite3", ".db")  # nosemgrep: ep-word-set -- Customary file endings of one file format.
_SMALLEST_PAGE = 512
_ATTEMPTS = 3
_PROGRESS_STEPS = 20_000
UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class Unreadable(Exception):
    """The file is a database that could not be read whole."""


class NotADatabase(Exception):
    """SQLite knows the file as something else, so it is read as an ordinary file."""


@dataclass(slots=True)
class Row:
    table: str
    #: What finds the row again: its primary key, else its row number.
    key: tuple[object, ...]
    cells: dict[str, str | bytes]
    #: The first primary key column with its value. Rows of several tables that share it are one entry with its versions.
    family: tuple[str, object] | None = None
    #: The values that name this one row: the last column of its primary key and of each unique index.
    names: tuple[str, ...] = ()


@dataclass(slots=True)
class Contents:
    rows: list[Row] = field(default_factory=list)
    #: Why the rows are not the whole database; empty when they are.
    partial: str = ""


def may_be_database(path: Path, size: int) -> bool:
    return size > 0 and size % _SMALLEST_PAGE == 0 or path.name.endswith(_SUFFIXES)


def read(path: Path, stop: Callable[[], bool]) -> Contents:
    """Every stored text and byte value of the database at `path`, in one consistent state of it."""
    for _attempt in range(_ATTEMPTS):
        before = _state(path)
        in_use = "-shm" in before
        contents = _read(path, in_use=in_use, stop=stop)
        if in_use or _state(path) == before:
            if not in_use and before.keys() & {"-wal", "-journal"}:
                contents.partial = "the last changes of this database are in a file that only its program may open"
            return contents
    raise Unreadable("the database kept changing")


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


def _read(path: Path, *, in_use: bool, stop: Callable[[], bool]) -> Contents:
    contents = Contents()
    mode = "mode=ro" if in_use else "mode=ro&immutable=1"
    try:
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?{mode}", uri=True, timeout=1.0)) as conn:
            conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
            conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, unpack.MAX_UNPACKED_BYTES)
            conn.set_progress_handler(stop, _PROGRESS_STEPS)
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN")
            tables = conn.execute(
                "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name"
            ).fetchall()
            for kind, name, sql in tables:
                contents.rows.append(Row("sqlite_master", (kind, name), {"sql": sql}))
            for kind, name, sql in tables:
                # A virtual table keeps its values in ordinary tables of its own, which this loop reads.
                if kind == "table" and not sql.lstrip().upper().startswith("CREATE VIRTUAL"):
                    _read_table(conn, name, contents)
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
            contents.partial = "stopped"
            return contents
        raise Unreadable("the database could not be opened") from None
    except sqlite3.DatabaseError as error:
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_NOTADB and not path.name.endswith(_SUFFIXES):
            raise NotADatabase from None
        raise Unreadable("the database is damaged") from None
    return contents


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _read_table(conn: sqlite3.Connection, table: str, contents: Contents) -> None:
    columns = conn.execute(f"PRAGMA table_info({_quoted(table)})").fetchall()
    key = [column[1] for column in sorted((c for c in columns if c[5]), key=lambda c: c[5])]
    naming = {key[-1]} if key else set()
    for index in conn.execute(f"PRAGMA index_list({_quoted(table)})").fetchall():
        if index[2]:
            named = [part[2] for part in conn.execute(f"PRAGMA index_info({_quoted(index[1])})") if part[2]]
            naming.update(named[-1:])
    names = [column[1] for column in columns]
    address = "" if key else "rowid, "
    cursor = conn.execute(f"SELECT {address}{', '.join(map(_quoted, names))} FROM {_quoted(table)}")  # noqa: S608 - names of this file's own schema, quoted
    try:
        for values in cursor:
            row = dict(zip(names, values if key else values[1:], strict=True))
            contents.rows.append(Row(
                table,
                tuple(row[column] for column in key) if key else (values[0],),
                {column: value for column, value in row.items() if isinstance(value, (str, bytes)) and value},
                (key[0], row[key[0]]) if key and row[key[0]] is not None else None,
                tuple(row[column] for column in naming if _names_one(row[column])),
            ))
    except sqlite3.DataError:
        contents.partial = "a stored value is larger than the search reads"


def _names_one(value: object) -> bool:
    return isinstance(value, str) and (UUID_RE.fullmatch(value) is not None or value.lower().endswith(".md"))
