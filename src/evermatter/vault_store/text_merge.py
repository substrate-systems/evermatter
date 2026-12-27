"""Merge the store's full-text indexes in small steps, on the store thread, when nothing else is due.

An FTS5 index is a set of sorted segments. A page that is derived again adds its new rows and a mark for each old
one to a new segment, and the old entries go only when the segments that hold both merge. SQLite merges a few
segments of one size at a time, so after each page of a large vault was derived several times, an index holds
several times the entries that its rows need, and each query reads through all of them.

One merge rewrites an index into one segment, as the ``optimize`` command does. FTS5 divides that work: a first
``merge`` command with a negative page count puts all segments on one level, later ones with a positive count carry
it on, and a command that changes fewer than two rows found nothing left (https://www.sqlite.org/fts5.html, 6.8 and
6.9). A step changes no row that a query returns, so the vault's revision stays as it is. A restart forgets which
index was being merged, and the next look finds it again by its segments.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import mode, rederive

if TYPE_CHECKING:
    from sqlite3 import Connection

    from ..collection_store.writer import CollectionWriter

log = logging.getLogger(__name__)

#: The index pages that one step writes. A step reads several old pages for each one, so this stays far below the
#: slice that a derivation may hold the store thread for (``derivation.SLICE_SECONDS``).
STEP_PAGES = 16
#: The time between two looks at the segments of every index.
LOOK_SECONDS = 600.0
#: A step is followed by this many times its own duration of rest, so a merge takes a small share of the store thread.
REST_SHARE = 4.0
#: An index with fewer entries than this beside its largest segment answers fast whatever their number.
SMALL_ENTRIES = 1000


@dataclass(slots=True)
class Merging:
    """The index that the store thread merges now, and when it next looks for one."""

    table: str | None = None
    begun: bool = False
    look_at: float = 0.0

    def look(self, conn: Connection, now: float) -> bool:
        """Whether a step is due; every ``LOOK_SECONDS`` this looks for an index that needs a merge."""
        if self.table is None and now >= self.look_at:
            self.table, self.begun = _worn(conn), False
            if self.table is None:
                self.look_at = now + LOOK_SECONDS
        return self.table is not None


def _worn(conn: Connection) -> str | None:
    """An index whose smaller segments together hold more than half as much as its largest one, or None.

    A merged index is one segment. It is merged again only after later pages added half its size, so the work of a
    merge stays in proportion to what was written.
    """
    tables = [name for name, in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND sql LIKE 'CREATE VIRTUAL TABLE%USING fts5%' ORDER BY name"
    )]
    for table in tables:
        # The index's own page directory: about one short row for each of its pages.
        sizes = sorted(size for size, in conn.execute(f'SELECT COUNT(*) FROM "{table}_idx" GROUP BY segid'))
        if sizes and (rest := sum(sizes[:-1])) > SMALL_ENTRIES and rest * 2 > sizes[-1]:
            log.info("the full-text index %s has %d segments; merging it", table, len(sizes))
            return table
    return None


def step(writer: CollectionWriter, merging: Merging) -> str:
    """One bounded merge step of the current index in one transaction; ``rederive.ADVANCED``, or ``IDLE`` at its end."""
    table = merging.table
    if table is None:
        return rederive.IDLE
    # The full-text tables are the vault store's own, so the kept view decisions hold.
    with writer.handle.transaction(collection_free=True) as tx:
        held = tx.execute("SELECT mode FROM store_mode WHERE id = 1").fetchone()
        if held is None or held[0] != mode.STORE_MODE:
            merging.table = None
            return rederive.IDLE
        before = tx.execute("SELECT total_changes()").fetchone()[0]
        tx.execute(
            f'INSERT INTO "{table}"("{table}", rank) VALUES (\'merge\', ?)',
            (STEP_PAGES if merging.begun else -STEP_PAGES,),
        )
        worked = tx.execute("SELECT total_changes()").fetchone()[0] - before >= 2
    merging.begun = True
    if worked:
        return rederive.ADVANCED
    log.info("the full-text index %s is merged", table)
    # The next tick looks at the other indexes at once.
    merging.table, merging.look_at = None, time.monotonic()
    return rederive.IDLE
