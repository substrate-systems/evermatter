"""How the rows of a store table get into a fresh copy of the store.

Two copies take rows from a live store: the collection snapshot (`snapshot`) and the carry of an account's state
(`evermatter.cell_remove_carry`). The old file is attached as `live`, and `main` is the copy. Both keep row ids and
counters, and both let a copied index start to fill again, by the rules here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from types import MappingProxyType

#: The state of each index whose rows a copy leaves out (`schema.DERIVED_INDEX_TABLES`). A copied state would say that
#: the empty index is built, so the copy starts it from the first row.
# nosemgrep: ep-word-set -- table and column names that the store schema fixes.
WARMING: Mapping[str, Mapping[str, str]] = MappingProxyType({
    "item_reference_state": MappingProxyType({"built_through": "0", "ready": "0"}),
    "item_date_state": MappingProxyType({"built_through": "0", "ready": "0"}),
})


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def columns(conn: sqlite3.Connection, table: str) -> list[tuple[str, str, int]]:
    """The stored columns of a live table: name, type and place in the key. SQLite fills a generated one itself."""
    return conn.execute(
        "SELECT name, type, pk FROM pragma_table_xinfo(?, 'live') WHERE hidden = 0 ORDER BY cid", (table,)
    ).fetchall()


def without_rowid(conn: sqlite3.Connection, table: str) -> bool:
    return bool(conn.execute(
        "SELECT wr FROM pragma_table_list WHERE schema = 'live' AND name = ?", (table,)
    ).fetchone()[0])


def copy_rows(
    conn: sqlite3.Connection, table: str, *, values: Mapping[str, str] = MappingProxyType({}), where: str = "1",
) -> None:
    """Copy the rows of one table for which `where` holds. `values` gives the SQL of each column that gets another value.

    The final value goes in at once. An update afterwards would first write the old value to the new disk.
    """
    found = columns(conn, table)
    names = [quoted(name) for name, _type, _pk in found]
    keyed = [each for each in found if each[2]]
    # A table with row ids keeps them, unless its INTEGER PRIMARY KEY already holds them.
    if not without_rowid(conn, table) and not (len(keyed) == 1 and keyed[0][1].upper() == "INTEGER"):
        names.insert(0, "rowid")
    other = {quoted(name): sql for name, sql in {**WARMING.get(table, {}), **values}.items()}
    if missing := other.keys() - set(names):
        raise ValueError(f"{table} has no column {', '.join(sorted(missing))}")
    conn.execute(
        f"INSERT INTO main.{quoted(table)}({', '.join(names)}) "
        f"SELECT {', '.join(other.get(name, name) for name in names)} FROM live.{quoted(table)} WHERE {where}"
    )


def copy_counters(conn: sqlite3.Connection, tables: Iterable[str]) -> None:
    """Carry the AUTOINCREMENT counters of the copied tables. A counter outlives the rows that it numbered, so a
    counter made from the copied rows would give an id twice."""
    if conn.execute("SELECT 1 FROM main.sqlite_master WHERE name = 'sqlite_sequence'").fetchone() is None:
        return
    conn.execute("DELETE FROM main.sqlite_sequence")
    conn.executemany("INSERT INTO main.sqlite_sequence(name, seq) SELECT name, seq FROM live.sqlite_sequence "
                     "WHERE name = ?", [(name,) for name in tables])
