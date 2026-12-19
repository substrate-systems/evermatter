"""A bounded change journal in a SQLite catalogue: which paths the writes after a position touched.

Triggers write one row per touched path in the writer's own transaction, so a snapshot holds exactly the
rows of the writes it sees. A reader keeps the position it last read (`position`) and later asks for the
paths written since it (`changed`). A bound trigger keeps only the newest rows, so a reader that fell
too far behind is told that the journal cannot vouch for its gap and reads every row again.

The lexical catalogue (`lexstore.CHANGE_JOURNAL`) and the context catalogue (`context_catalogue.JOURNAL`)
each keep one journal. This module holds the rules they share: the shape of a position, when a gap is
vouched for, and how a journal restarts.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

#: The SQLite trigger events, a closed set.
# nosemgrep: ep-word-set -- The SQLite trigger events, a closed set.
EVENTS = ("INSERT", "UPDATE", "DELETE")


@dataclass(frozen=True, slots=True)
class Position:
    """A journal's newest row in one snapshot, and the schema version it was read under."""

    schema: int
    seq: int
    stamp: bytes


def create(conn: sqlite3.Connection, journal: str, bound: str, rows: int) -> None:
    """Create `journal` and its bound trigger, which keeps only its newest `rows` rows. It owns no transaction."""
    conn.execute(f"CREATE TABLE IF NOT EXISTS {journal}(seq INTEGER PRIMARY KEY, path TEXT NOT NULL, stamp BLOB NOT NULL)")
    conn.execute(
        f"CREATE TRIGGER IF NOT EXISTS {bound} AFTER INSERT ON {journal} BEGIN "
        f"DELETE FROM {journal} WHERE seq <= NEW.seq - {rows}; END"
    )


def create_triggers(
    conn: sqlite3.Connection, journal: str, table: str, path: Callable[[str], str], name: Callable[[str], str],
) -> None:
    """Journal the path of every row that a write to `table` adds, changes or removes.

    `path` names the path of a row in SQL (`row` is NEW or OLD; NULL when it has none), and `name` gives each
    event's trigger name. An update journals the old path, and the new one too when it differs. Each row gets
    a random stamp, so a reader can tell its own last row from another catalogue's row at the same position.
    """
    insert = (
        f"INSERT INTO {journal}(path, stamp) "
        "SELECT changed, randomblob(8) FROM (SELECT {} AS changed) WHERE changed IS NOT NULL; "
    )
    for event, values in (
        ("INSERT", (path("NEW"),)),
        ("UPDATE", (path("OLD"), f"NULLIF({path('NEW')}, {path('OLD')})")),
        ("DELETE", (path("OLD"),)),
    ):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS {name(event)} "
            f"AFTER {event} ON {table} BEGIN " + "".join(insert.format(value) for value in values) + "END"
        )


def position(conn: sqlite3.Connection, journal: str) -> Position | None:
    """Where `journal` stands in `conn`'s pinned snapshot, or None when it holds no row.

    The caller first proves that every trigger is in place. Any DDL changes `PRAGMA schema_version`, so a
    later position under the same version shows that no trigger was dropped and no table replaced since.
    """
    row = conn.execute(f"SELECT seq, stamp FROM {journal} ORDER BY seq DESC LIMIT 1").fetchone()
    if row is None:
        return None
    (schema,) = conn.execute("PRAGMA schema_version").fetchone()
    return Position(schema, row[0], row[1])


def changed(conn: sqlite3.Connection, journal: str, since: Position, now: Position) -> list[str] | None:
    """The paths written between two positions of one snapshot's journal, or None when it cannot vouch for them.

    `since` holds only if its row is still in the journal under the same stamp and schema. A catalogue
    built or replaced beside this one, the journal's own bound, or a copy that diverged before `since`
    each leaves another row there or none, and an older snapshot holds no row past its own. A copy made
    after `since` holds the same rows up to its copy point, so the gap still names every path that moved.
    The journal's bound caps the gap, so a patch reads a bounded number of paths by their key.
    """
    if since.schema != now.schema or since.seq > now.seq:
        return None
    if since.seq == now.seq:
        return [] if since.stamp == now.stamp else None
    row = conn.execute(f"SELECT stamp FROM {journal} WHERE seq = ?", (since.seq,)).fetchone()
    if row is None or row[0] != since.stamp:
        return None
    found = conn.execute(f"SELECT DISTINCT path FROM {journal} WHERE seq > ? AND seq <= ?", (since.seq, now.seq))
    return [path for (path,) in found]


def restart(conn: sqlite3.Connection, journal: str) -> None:
    """Drop every row of `journal` but one new row that names no path. It owns no transaction.

    Every position read before the restart loses its row, so `changed` vouches for no gap across it and a
    kept state there reads whole. Deleting only some paths' rows would let a kept state patch across a gap
    that no longer names them. The new row gives readers a position to patch forward from, and the sequence
    never repeats; its path is empty because no page path is.
    """
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (journal,)).fetchone():
        conn.execute(f"INSERT INTO {journal}(path, stamp) VALUES ('', randomblob(8))")
        conn.execute(f"DELETE FROM {journal} WHERE seq < (SELECT max(seq) FROM {journal})")
