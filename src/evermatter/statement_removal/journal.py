"""Clean the page journal of a single store: the reasons and the paths that hold a wording.

The journal refuses every change of a row. A removal lifts that rule for the one transaction that
cleans it and puts the same rule back in it: the triggers are compared before the commit.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from pathlib import Path

from ..cli_ops import OpError
from ..vault_store import availability
from .marks import path_key
from .progress import Progress, present_path
from .report import KEPT_LETTERS, Outcome
from .wordings import REMOVED, Wordings

_RULE = "store_audit_append_only_update"


PLACE = "page journal"


def clean(root: Path, wordings: Wordings, progress: Progress) -> list[Outcome]:
    """Replace the words in the journal, for a vault in a single store; a memory of files has none.

    ``progress`` is that of the removal, whose pages have their new paths already. An entry keeps
    its sequence, revision, operation, origin, time and check number.
    """
    writer = availability.page_writer(root)
    if writer is None:
        return [Outcome(PLACE, "done")]
    writer.handle.require_owner_thread()
    limits = _followed(root)
    with writer.handle.transaction(collection_free=True) as tx:
        held = [
            row for row in tx.execute("SELECT seq, path, from_path, reason FROM store_audit ORDER BY seq")
            if any(path is not None and wordings.in_name(path) for path in row[1:3]) or wordings.holds(row[3])
        ]
        present = _Present(tx, wordings, progress)
        owed = _owed(tx) if held else set()
        ready, waiting, letters = {}, 0, 0
        for seq, path, from_path, reason in held:
            changed = (present.path(path), present.path(from_path), reason and wordings.replaced(reason))
            letters += wordings.holds(changed[2])
            if changed == (path, from_path, reason):
                continue
            if any(seq > limit for limit in limits) or owed & {path, from_path}:
                waiting += 1
            else:
                ready[seq] = changed
        if ready:
            _update(tx, ready)
    outcomes = []
    if waiting:
        outcomes.append(Outcome(PLACE, "open", f"{waiting} entries wait until every follower has read them"))
    if letters:
        outcomes.append(Outcome(f"{PLACE} reasons", "stays", f"in {letters} entries {KEPT_LETTERS}",
                                letters_only=True))
    return outcomes or [Outcome(PLACE, "done")]


def _update(tx: sqlite3.Connection, changes: Mapping[int, tuple[str | None, str | None, str | None]]) -> None:
    before = _rules(tx)
    tx.execute(f"DROP TRIGGER {_RULE}")
    tx.executemany(
        "UPDATE store_audit SET path = ?, from_path = ?, reason = ? WHERE seq = ?",
        [(*values, seq) for seq, values in changes.items()],
    )
    tx.execute(before[_RULE])
    if _rules(tx) != before:
        raise OpError(
            "REMOVAL_JOURNAL_RULE", "the page journal did not get its rule against changes back",
            "Run doctor on the store, then run the removal again.",
        )


def _rules(tx: sqlite3.Connection) -> dict[str, str]:
    return dict(tx.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"))


class _Present:
    """Where the page of a journal path is now."""

    def __init__(self, tx: sqlite3.Connection, wordings: Wordings, progress: Progress) -> None:
        self.wordings, self.places = wordings, progress.places()
        self.stored = {path for path, in tx.execute("SELECT path FROM store_pages")}
        self.stored |= {path for path, in tx.execute("SELECT path FROM store_binaries")}
        self.moved = {
            old: new for new, old in tx.execute(
                "SELECT path, from_path FROM store_audit WHERE from_path IS NOT NULL ORDER BY seq"
            )
        }

    def path(self, path: str | None) -> str | None:
        if path is None or path in self.stored:
            return path
        if not self.wordings.stand_in_name(path) and present_path(self.places.get(path_key(path), {}), path) is None:
            return path  # A page that got another name lost the letters inside a longer word as well.
        seen: set[str] = set()
        while path not in seen:
            seen.add(path)
            following = present_path(self.places.get(path_key(path), {}), path) or self.moved.get(path)
            if following is None:
                break
            path = following
        if path in self.stored and not self.wordings.stand_in_name(path):
            return path
        return REMOVED


def _owed(tx: sqlite3.Connection) -> set[str]:
    """The paths that the projector or the derivation of rows still has to follow from the journal."""
    queued: Iterable[tuple[str | None, ...]] = [
        *tx.execute("SELECT path, from_path FROM store_projection_queue"),
        *tx.execute("SELECT path, NULL FROM store_derivation_queue"),
    ]
    return {path for row in queued for path in row if path is not None}


def _followed(root: Path) -> list[int]:
    """The last entry that each follower with a memory of its own has read; one that never ran reads all anew."""
    from .. import embeddings, media_bindings
    from ..vault_store import vectors

    found = []
    with embeddings.get_embedding_index(root).store_record() as record:
        cursor = vectors.current_cursor(record)
    if cursor is not None:
        found.append(cursor[1])
    ledger = media_bindings._ledger(root, create=False)  # noqa: SLF001 - the projection's one ledger
    if ledger.path.exists():
        connection = ledger._connect()  # noqa: SLF001
        try:
            point = media_bindings.checkpoint(connection)
        finally:
            connection.close()
        if point.complete and point.seq is not None:
            found.append(point.seq)
    return found
