"""The case key of each stored page and binary path (design D15 step 1).

A side table holds the vault key of each stored path and the name key of each Markdown page.
It is not a revision of the store: the page and binary tables gain no
column, so a release without it reads and writes them as before. The next start of a release with it adds the
keys that such a release left out and drops those of paths that are gone (``fill``). The case check
(``case_check``) reads the table by key, and a commit keeps it in step with its own rows (``record``).
"""

from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Iterable
from sqlite3 import Connection

from .. import held_fs, obsidian_links
from ..collection_store import schema
from . import ownership

#: A change to the stored keys or the interpreter's Unicode tables rebuilds the side table.
FOLD_VERSION = 2
META_FOLD = "store_path_key_fold"
_BATCH = 500


def key(path: str) -> str:
    """The case key of a stored path. ``/`` folds to itself, so the keys under a folder are one key range."""
    return held_fs.vault_name_key(path)


def name_key(path: str) -> str | None:
    """The basename key of a Markdown page. Other paths do not occupy a page's name."""
    return obsidian_links.basename_key(path) if ownership.is_markdown(path) else None


def _stamp() -> str:
    return f"{FOLD_VERSION}:{unicodedata.unidata_version}"


def ensure(raw: sqlite3.Connection) -> None:
    """Create the table and its index when absent, then bring the keys in step with the stored paths."""
    for statement in schema.STORE_PATH_KEYS:
        raw.execute(statement)
    if "name_key" not in {row[1] for row in raw.execute("PRAGMA table_info(store_path_keys)")}:
        # A nullable column lets earlier releases keep writing their two-column path keys.
        raw.execute("ALTER TABLE store_path_keys ADD COLUMN name_key TEXT")
    raw.execute("CREATE INDEX IF NOT EXISTS store_path_keys_by_name ON store_path_keys(name_key, path)")
    fill(raw)


def indexed_names(raw: Connection) -> bool:
    """Whether this store has opened with the current name index."""
    row = raw.execute("SELECT value FROM store_meta WHERE key = ?", (META_FOLD,)).fetchone()
    return row is not None and row[0] == _stamp()


def fill(raw: sqlite3.Connection) -> None:
    """Add the key of each stored path that has none, drop the key of each path that is gone, and rebuild all
    keys when the fold or the interpreter's Unicode tables are not the ones that wrote them.

    It joins the tables on their primary keys and writes a bounded batch at a time. It never fails on case twins:
    a key may repeat, and the check refuses only the commits that add a spelling.
    """
    row = raw.execute("SELECT value FROM store_meta WHERE key = ?", (META_FOLD,)).fetchone()
    stale = row is None or row[0] != _stamp()
    if stale:
        raw.execute("DELETE FROM store_path_keys")
    raw.execute(
        "DELETE FROM store_path_keys WHERE NOT EXISTS (SELECT 1 FROM store_pages WHERE path = store_path_keys.path) "
        "AND NOT EXISTS (SELECT 1 FROM store_binaries WHERE path = store_path_keys.path)"
    )
    for table in ("store_pages", "store_binaries"):
        after = ""
        while True:
            # Fixed table names; the key order lets each batch resume where the last one ended.
            missing = raw.execute(
                f"SELECT p.path FROM {table} p WHERE p.path > ? "  # noqa: S608
                "AND NOT EXISTS (SELECT 1 FROM store_path_keys k WHERE k.path = p.path) ORDER BY p.path LIMIT ?",
                (after, _BATCH),
            ).fetchall()
            if not missing:
                break
            raw.executemany(
                "INSERT OR REPLACE INTO store_path_keys(path, path_key, name_key) VALUES (?, ?, ?)",
                [(path, key(path), name_key(path) if table == "store_pages" else None) for (path,) in missing],
            )
            after = missing[-1][0]
    if stale:
        raw.execute(
            "INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (META_FOLD, _stamp()),
        )


def record(
    tx: Connection, *, pages: Iterable[str], binaries: Iterable[str], removed: Iterable[str],
) -> None:
    """Key the paths a commit stores and drop the keys of the paths it removes, in the commit's transaction."""
    gone = [(path,) for path in removed]
    if gone:
        tx.executemany("DELETE FROM store_path_keys WHERE path = ?", gone)
    new = [(path, key(path), name_key(path)) for path in pages]
    new.extend((path, key(path), None) for path in binaries)
    if new:
        # An edit keeps the key that its path has; only a new path adds a row.
        tx.executemany("INSERT OR IGNORE INTO store_path_keys(path, path_key, name_key) VALUES (?, ?, ?)", new)


def held(tx: Connection, paths: Iterable[str]) -> frozenset[str]:
    """The paths of ``paths`` that the store holds a page or a binary record at, read by primary key."""
    wanted = list(dict.fromkeys(paths))
    found: set[str] = set()
    for start in range(0, len(wanted), _BATCH):
        batch = wanted[start : start + _BATCH]
        found.update(
            path for (path,) in tx.execute(
                f"SELECT path FROM store_path_keys WHERE path IN ({', '.join('?' * len(batch))})", batch,
            )
        )
    return frozenset(found)
