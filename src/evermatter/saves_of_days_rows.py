"""The rows that were added or changed on some days, for `saves_of_days_reply`.

A collection in the store says it in the transactions of its rows. A collection in files says it in the
entries of the log, which `saves_of_days.read_log` hands over. Both give the rows as they stand now.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from . import structured_collections as collections
from .saves_of_days import CHANGED, KEPT, NEITHER, REMOVED, ROW, Days, Row, Stamp, Thing

#: More rows of one collection than this stand as one item with their number. A bound on the reply's size.
MOST_ALONE = 10

#: What each operation of a row transaction counts as: `ROW` leaves it to the effect on each row.
ROW_OPERATIONS = {  # nosemgrep: ep-word-dict -- the collection store's closed transaction names, each with how it counts.
    "append": ROW,
    "update": ROW,
    "triage": ROW,
    "bulk_upsert": ROW,
    "view_edit": ROW,
    "create": NEITHER,
    "revise": NEITHER,
    "rebaseline": NEITHER,
    "retract": NEITHER,
    "view_move": NEITHER,
    "view_frame_edit": NEITHER,
    "legacy_import": NEITHER,
}

#: A transaction is dated by the clock of its writer. The scan goes back this much further than the asked days.
_CLOCK_MARGIN = dt.timedelta(days=1)


class Item(NamedTuple):
    """One line of the list: when, and what it says, read only for a line that is shown."""

    stamp: Stamp
    fields: Callable[[], dict[str, Any]]


@dataclass
class Rows:
    """The rows of the asked days. `unread` counts the collections, or the one store of them, that did not answer."""

    counts: Counter = field(default_factory=Counter)
    items: list[Item] = field(default_factory=list)
    others: int = 0
    unread: int = 0

    def add(self, title: str, found: Iterable[Thing], label: Callable[[Any], str | None]) -> None:
        """Count the rows of one collection and make their items; `label` names a row that is still there."""
        by_state: dict[str, list[Thing]] = {}
        for row in found:
            by_state.setdefault(REMOVED if row.removed else KEPT if row.kept else CHANGED, []).append(row)
        for state, rows in by_state.items():
            self.counts[state] += len(rows)
            where = {} if state == REMOVED else {"collection": title}
            if len(rows) > MOST_ALONE:
                newest = max((row.stamp for row in rows), key=lambda stamp: stamp.order)
                self.items.append(_item(newest, {"did": state, "kind": "rows", "count": len(rows), **where}))
                continue
            for row in rows:
                named = {} if state == REMOVED else {"name": label(row) or "a row"}
                self.items.append(_item(row.stamp, {"did": state, "kind": "row", **named, **where}))


def _item(stamp: Stamp, fields: dict[str, Any]) -> Item:
    return Item(stamp, lambda: fields)


@dataclass(eq=False)
class _StoredRow(Thing):
    row_id: int


def read_rows(vault_root: Path, days: Days, logged: Iterable[Row], visible: Callable[[str], bool]) -> Rows:
    """The rows that the store or the log says were kept or changed in `days`, without those of a closed folder."""
    from .collection_store import connection
    from .query_engine import runtime

    rows = Rows()
    by_collection: dict[str, list[Row]] = {}
    for row in logged:
        by_collection.setdefault(row.collection_id, []).append(row)
    store = connection.store_path(vault_root)
    if store.exists():
        stored = Rows()
        try:
            with runtime.read_session(vault_root, store, limits=runtime.QueryLimits(profile="records")) as session:
                by_collection = _read_store(session, days, by_collection, visible, stored)
            rows = stored
        except (runtime.QueryError, connection.CollectionStoreError, connection.CollectionStoreUnavailable,
                collections.CollectionError, sqlite3.Error, OSError):
            rows.unread += 1
    for collection_id, found in by_collection.items():
        if visible(found[0].manifest_path):
            _read_files(vault_root, collection_id, found, visible, rows)
    return rows


def _read_store(session: Any, days: Days, logged: Mapping[str, list[Row]], visible: Callable[[str], bool],
                rows: Rows) -> dict[str, list[Row]]:
    """Read the rows of the store into `rows`; returns the logged rows of the collections that it does not hold."""
    from .collection_store import receipt_names
    from .query_engine import runtime

    conn = session.connection
    held = {row[0] for row in conn.execute("SELECT collection_id FROM collections")}
    found: dict[str, dict[int, _StoredRow]] = {}
    unnamed: Counter = Counter()
    for txn_id, collection_id, operation, stamp in _transactions(conn, days):
        how = _operation_count(operation)
        if how is None:
            unnamed[collection_id] += 1
        elif how == ROW:
            in_collection = found.setdefault(collection_id, {})
            for row_id, effect in _effects(conn, txn_id):
                in_collection.setdefault(row_id, _StoredRow(row_id)).count(effect, stamp)
    for collection_id in {*found, *unnamed, *logged} & held:
        try:
            admitted = session.admit_lookup(collection_id, visit_rows=False)
        except runtime.QueryError as error:
            if error.code != "COLLECTION_NOT_FOUND":
                raise
            continue  # This login may not read it.
        manifest = admitted.manifest
        if not visible(manifest.path):
            continue
        rows.others += unnamed[collection_id]
        in_collection = found.setdefault(collection_id, {})
        for row in _logged_rows(conn, admitted, logged.get(collection_id, ())):
            earlier = in_collection.setdefault(row.row_id, row)
            earlier.kept, earlier.changed = row.kept or earlier.kept, earlier.changed or row.changed
        _mark_removed(conn, in_collection)
        fields = receipt_names.related_pages.subject_fields(manifest)

        def label(row: _StoredRow, collection_id=collection_id, manifest=manifest, fields=fields) -> str | None:
            return receipt_names.row_label(manifest, session.lookup_values(collection_id, row.row_id, fields))

        rows.add(manifest.title, in_collection.values(), label)
    return {collection_id: found for collection_id, found in logged.items() if collection_id not in held}


def _operation_count(operation: str) -> str | None:
    from . import mutation_terminal

    return NEITHER if operation in mutation_terminal.CONTROL_OPERATIONS else ROW_OPERATIONS.get(operation)


def _transactions(conn: sqlite3.Connection, days: Days) -> list[tuple[int, str, str, Stamp]]:
    """The transactions of the days, oldest first, found from the newest one back."""
    start, end = days.bounds()
    inside = []
    for txn_id, collection_id, operation, committed_at in conn.execute(
            "SELECT txn_id, collection_id, operation, committed_at FROM txns ORDER BY txn_id DESC"):
        stamp = days.stamp(committed_at)
        if stamp.order < start - _CLOCK_MARGIN:
            break
        if start <= stamp.order < end:
            inside.append((txn_id, collection_id, operation, stamp))
    return inside[::-1]


def _effects(conn: sqlite3.Connection, txn_id: int) -> Iterable[tuple[int, str]]:
    """Each row that a transaction added or changed. A held candidate and a retraction are neither."""
    for row_id, effect, first in conn.execute(
            "SELECT row_id, effect, version_before IS NULL FROM audit_effects "
            "WHERE txn_id = ? AND row_id IS NOT NULL AND effect IN ('insert', 'update', 'resume')", (txn_id,)):
        yield row_id, KEPT if effect == "insert" or effect == "resume" and first else CHANGED


def _mark_removed(conn: sqlite3.Connection, found: Mapping[int, _StoredRow]) -> None:
    for row in found.values():
        row.removed = conn.execute(
            "SELECT 1 FROM item_rows WHERE row_id = ? AND retracted_txn IS NULL", (row.row_id,)).fetchone() is None


def _logged_rows(conn: sqlite3.Connection, admitted: Any, logged: Iterable[Row]) -> Iterable[_StoredRow]:
    """The stored rows of the entries that a collection wrote to the log before the store took it."""
    from .query_engine import typed_rows

    wanted = {row.key: row for row in logged}
    if not wanted:
        return
    for row_id, raw in conn.execute(
            "SELECT row_id, item_key FROM item_rows WHERE collection_id = ?", (admitted.collection_id,)):
        if (row := wanted.get(typed_rows.decode_item_key(admitted.layout, raw))) is not None:
            yield _StoredRow(row_id, kept=row.kept, changed=row.changed)


def _read_files(vault_root: Path, collection_id: str, found: list[Row], visible: Callable[[str], bool],
                rows: Rows) -> None:
    """Read the rows of one collection in files into `rows`."""
    from . import record_formats
    from .collection_store import receipt_names

    title, manifest, present = "", None, {}
    try:
        manifest = _file_collection(vault_root, collection_id, found[0].manifest_path)
        if manifest is not None:
            if not visible(manifest.path):
                return
            title = manifest.title
            present = {record.identity.key: record.values
                       for record in record_formats.read_served_snapshot(vault_root, manifest).records}
    except (collections.CollectionError, OSError, ValueError):
        rows.unread += 1
        return
    for row in found:
        row.removed = row.key not in present
    rows.add(title, found, lambda row: receipt_names.row_label(manifest, present[row.key]))


def _file_collection(vault_root: Path, collection_id: str, path: str) -> collections.CollectionManifest | None:
    """The manifest where the entry names it, else wherever the collection is now, None when it is gone."""
    for selector in (path, collection_id):
        try:
            manifest = collections.resolve_collection(vault_root, selector)
        except collections.CollectionError as error:
            if error.code != "COLLECTION_NOT_FOUND":
                raise
            continue
        if manifest.collection_id == collection_id:
            return manifest
    return None
