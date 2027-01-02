"""The mark that the save core leaves with each of its commits, for the caches of this process.

The core commits to ``collections.sqlite`` from a process of its own. ``PRAGMA data_version`` tells a
connection that another one committed, never what it wrote, so on its own it costs every kept release
decision. The core writes three rows of ``store_meta`` in the transaction of each commit:

``core.commits``
    How many commits the core has made, this one included.
``core.revisions``
    How many of them moved the store revision. A commit that writes records alone does not.
``core.mixed``
    The number of its last commit that was not collection-free. ``vault_store.write.commit`` has the
    test: a commit that touches a collection, spreads a class to a row, or changes a registry or the
    access policy is not.

This process never writes these rows. A store without them has had no core commit.

A revision that neither the core counted nor this process made is a commit that nobody marked. This process
keeps the revisions of its own commits for that sum (`own_revision`, `announce`), while a vault is followed.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

COMMITS = "core.commits"
REVISIONS = "core.revisions"
MIXED = "core.mixed"


class WitnessUnreadable(ValueError):
    """The rows are not what a core writes, so they say nothing about its commits."""


@dataclass(frozen=True, slots=True)
class Witness:
    """The core's rows at one moment, beside the store revision and the last records transaction there."""

    commits: int
    mixed: int
    revision: int
    txn: int
    #: How many of the core's commits moved the store revision.
    revisions: int

    def free_since(self, before: Witness) -> bool:
        """Whether every commit after ``before`` was a collection-free one of the core.

        A page commit moves the store revision by one, so as many revisions as core commits, with no
        records transaction and no mixed commit among them, leaves no room for a commit of any other
        process. One that wrote neither a page nor a record cannot hide behind a core commit either:
        the owner's lease grants the store to this process and its core alone.
        """
        made = self.commits - before.commits
        return (made > 0 and self.mixed == before.mixed and self.txn == before.txn
                and self.revision - before.revision == made)

    def alone_since(self, before: Witness) -> bool:
        """Whether the core's commits after ``before`` account for every revision and records transaction since.

        The core counted every revision, and it made no fewer commits than there are new records transactions,
        which also move ``core.mixed``. Page and record commits are not counted apart, so a record commit of
        another process could still hide beside a page commit of the core. The owner's lease excludes that one,
        as it excludes the commit without page or record that `free_since` names.
        """
        made, recorded = self.commits - before.commits, self.txn - before.txn
        return (made > 0 and self.revision - before.revision == self.revisions - before.revisions
                and 0 <= recorded <= made and (not recorded or self.mixed > before.mixed))


def counts(conn: sqlite3.Connection) -> tuple[int, int]:
    """How many commits the core has made in the store that ``conn`` reads, and how many moved its revision."""
    rows = dict(conn.execute("SELECT key, value FROM store_meta WHERE key IN (?, ?)", (COMMITS, REVISIONS)))
    if rows and len(rows) != 2:
        raise WitnessUnreadable("the core's commit witness lacks a row")
    return _number(rows.get(COMMITS, "0")), _number(rows.get(REVISIONS, "0"))


def read(conn: sqlite3.Connection) -> Witness | None:
    """The witness at ``conn``'s snapshot, or None when the core never committed or its rows cannot be read."""
    try:
        made, moved = counts(conn)
        if not made:
            return None
        mixed, revision, txn = conn.execute(
            "SELECT (SELECT value FROM store_meta WHERE key = ?), (SELECT revision FROM store_mode WHERE id = 1), "
            "(SELECT COALESCE(MAX(txn_id), 0) FROM txns)", (MIXED,),
        ).fetchone()
        if revision is None:
            return None
        return Witness(made, 0 if mixed is None else _number(mixed), revision, txn, moved)
    except (sqlite3.Error, WitnessUnreadable):
        return None


def _number(value: object) -> int:
    if not isinstance(value, str) or not value.isdecimal() or not value.isascii():
        raise WitnessUnreadable("the core's commit witness is not a number")
    return int(value)


#: The revisions that this process's writers made in each followed store file, until a reader accounted them.
_OWN: dict[Path, set[int]] = {}


def follow(path: Path) -> set[int]:
    """Keep the revisions that this process makes in the store file ``path`` from here on."""
    return _OWN.setdefault(path, set())


def unfollow(path: Path) -> None:
    _OWN.pop(path, None)


def own_revision(path: Path, conn: sqlite3.Connection) -> int | None:
    """The revision that the open transaction ``conn`` of a writer found, or None where nothing is kept."""
    if path not in _OWN:
        return None
    try:
        row = conn.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
    except sqlite3.OperationalError:  # a store that no migration gave a vault mode has no such table
        return None
    return None if row is None else row[0]


def announce(path: Path, conn: sqlite3.Connection, found: int | None) -> int | None:
    """Just before COMMIT: keep the revision that this transaction moved the store to, and return it.

    A snapshot may read the commit before the writer returns from it, so the number has to be here first.
    """
    made = own_revision(path, conn)
    if made is None or made == found:
        return None
    own = _OWN.get(path)
    if own is not None:
        own.add(made)
    return made


def retract(path: Path, made: int | None) -> None:
    """Forget what `announce` kept, for a transaction that did not commit: another process may make it now."""
    own = _OWN.get(path)
    if own is not None and made is not None:
        own.discard(made)
