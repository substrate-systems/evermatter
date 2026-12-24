"""Rewrites a database file after a cut, so that no deleted text stays in its free pages, its word index or its journal."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable
from contextlib import closing
from pathlib import Path

from .progress import Progress
from .report import Outcome

log = logging.getLogger(__name__)

#: How long one file waits for a reader or a writer of this or another process.
BUSY_SECONDS = 5.0
_COMPACTED = "compacted"


def _plain(_conn: sqlite3.Connection) -> None:
    """A file whose schema needs no function of the program."""


def compact(path: Path, prepare: Callable[[sqlite3.Connection], None] = _plain) -> bool:
    """Rewrite one file and empty its journal; False while another connection keeps the old pages in use.

    ``prepare`` gives the connection the functions that the file's own indexes are built with.
    """
    try:
        with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=rw", uri=True, timeout=BUSY_SECONDS,
                                     isolation_level=None)) as conn:
            prepare(conn)
            for (table,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%USING fts5%'"
            ).fetchall():
                # A full-text table keeps the words of a deleted row until its segments are merged.
                conn.execute(f'INSERT INTO "{table}"("{table}") VALUES (\'optimize\')')  # noqa: S608 - a name from the schema
            conn.execute("VACUUM")
            busy, _log, _moved = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            return not busy
    except sqlite3.Error as error:
        log.warning("%s could not be compacted (%s)", path.name, type(error).__name__)
        return False


def compact_all(paths: Iterable[Path]) -> list[str]:
    """Compact each file that exists; the names of those that still have to be compacted."""
    return [path.name for path in sorted(set(paths)) if path.exists() and not compact(path)]


def after_cut(path: Path, place: str, changed: bool, progress: Progress,
              prepare: Callable[[sqlite3.Connection], None] = _plain) -> list[Outcome]:
    """Compact a store once per removal and again after each later change; nothing to report when it is compact.

    A run that stopped between the change and this step finds no change of its own, so a store without a mark in
    ``progress`` is compacted too.
    """
    if changed:
        not_yet(place, progress)
    if place in progress.get(_COMPACTED, ()) or not path.exists():
        return []
    if not compact(path, prepare):
        return [Outcome(f"file {place}", "open", "a reader still uses the old file; call again")]
    progress.put(_COMPACTED, [*progress.get(_COMPACTED, ()), place])
    return []


def not_yet(place: str, progress: Progress) -> None:
    """The store has to be rewritten by a later call, because a deletion is still to come or has just happened."""
    progress.put(_COMPACTED, [name for name in progress.get(_COMPACTED, ()) if name != place])
