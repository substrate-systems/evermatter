"""The rows that were added or changed on some days, for `saves_of_days_reply`.

A collection in the store says it in the transactions of its rows. A collection in files says it in the
entries of the log, which `saves_of_days.read_log` hands over. Both give the rows as they stand now.
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from . import structured_collections as collections
from .saves_of_days import CHANGED, KEPT, NEITHER, REMOVED, ROW, Days, Page, Row, Stamp, Thing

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
    #: What tells this line from any other without a read: what it is, where it stands and what became of it.
    #: A continuation compares these, so that a later reply builds only its own lines.
    mark: Any


@dataclass
class Rows:
    """The rows of the asked days. `unread` says that the store did not answer, so no number of rows is known."""

    counts: Counter = field(default_factory=Counter)
    items: list[Item] = field(default_factory=list)
    others: int = 0
    unread: bool = False
    #: The collections in files, each open to the caller, that are gone or did not answer. Their rows are not counted.
    missing: int = 0

    def add(self, title: str, found: Iterable[Thing], labels: Callable[[list], dict], present: Callable) -> None:
        """Count the admitted rows and fetch labels in a batch for rows listed individually."""
        by_state: dict[tuple[str, bool], list[Thing]] = {}
        for row in found:
            state = REMOVED if row.removed else KEPT if row.kept else CHANGED
            by_state.setdefault((state, present(row)), []).append(row)
        named = labels([row for (state, exists), rows in by_state.items()
                        if exists and state != REMOVED and len(rows) <= MOST_ALONE for row in rows])
        for (state, exists), rows in by_state.items():
            self.counts[state] += len(rows)
            where = {"collection": title} if exists and state != REMOVED else {}
            if len(rows) > MOST_ALONE:
                newest = max((row.stamp for row in rows), key=lambda stamp: stamp.order)
                missing = {"name": "rows not found now"} if not exists and state != REMOVED else {}
                self.items.append(_item(newest, {"did": state, "kind": "rows", "count": len(rows), **where, **missing}))
                continue
            for row in rows:
                name = {} if state == REMOVED else {"name": (named.get(row) or "a row") if exists else "a row not found now"}
                self.items.append(_item(row.stamp, {"did": state, "kind": "row", **name, **where}))


def _item(stamp: Stamp, fields: dict[str, Any]) -> Item:
    return Item(stamp, lambda: dict(fields), fields)


@dataclass(eq=False)
class _StoredRow(Thing):
    row_id: int


def read_rows(vault_root: Path, days: Days, logged: Iterable[Row], visible: Callable[[str], bool],
              admits: Callable[[Page], bool]) -> Rows:
    """The rows that the store or the log says were kept or changed in `days`, without those of a closed folder.

    `visible` judges a path, and the release decision follows here. `admits` judges a collection that the log names.
    """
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
            # A file-mode audit can predate a move into the store. Without the store, its projection proves no row.
            return Rows(unread=True)
    for collection_id, found in by_collection.items():
        if admits(found[-1].collection):
            _read_files(vault_root, collection_id, found, visible, rows)
    return rows


def _read_store(session: Any, days: Days, logged: Mapping[str, list[Row]], visible: Callable[[str], bool],
                rows: Rows) -> dict[str, list[Row]]:
    """Read the rows of the store into `rows`; returns the logged rows of the collections that it does not hold."""
    from .query_engine import runtime

    conn = session.connection
    held = {row[0] for row in conn.execute("SELECT collection_id FROM collections")}
    found: dict[str, dict[int, _StoredRow]] = {}
    unnamed: dict[str, list[int]] = {}
    for txn_id, collection_id, operation, stamp, row_id, effect, first, retracted in _transactions(conn, days):
        how = _operation_count(operation)
        if how is None:
            unnamed.setdefault(collection_id, []).append(txn_id)
        elif how == ROW and row_id is not None:
            in_collection = found.setdefault(collection_id, {})
            if effect in ("insert", "update", "resume"):
                effect = KEPT if effect == "insert" or effect == "resume" and first else CHANGED
                in_collection.setdefault(row_id, _StoredRow(row_id, removed=retracted)).count(effect, stamp)
    for collection_id in sorted({*found, *unnamed, *logged} & held):
        try:
            admitted = session.admit_lookup(collection_id, visit_rows=False)
        except runtime.QueryError as error:
            if error.code != "COLLECTION_NOT_FOUND":
                raise
            continue  # This login may not read it.
        manifest = admitted.manifest
        if not visible(manifest.path):
            continue
        for txn_id in unnamed.get(collection_id, ()):
            touched = {row_id: _StoredRow(row_id, removed=bool(retracted)) for row_id, retracted in conn.execute(
                "SELECT DISTINCT e.row_id, r.retracted_txn IS NOT NULL FROM audit_effects e "
                "LEFT JOIN item_rows r ON r.row_id=e.row_id WHERE e.txn_id=? AND e.row_id IS NOT NULL", (txn_id,))}
            rows.others += len(_released_rows(session, collection_id, touched, visible)) == len(touched)
        in_collection = found.setdefault(collection_id, {})
        for row in _logged_rows(conn, admitted, logged.get(collection_id, ())):
            earlier = in_collection.setdefault(row.row_id, row)
            earlier.kept, earlier.changed = row.kept or earlier.kept, earlier.changed or row.changed
        released = _released_rows(session, collection_id, in_collection, visible)
        rows.add(manifest.title, released, lambda wanted, manifest=manifest: _store_labels(session, manifest, wanted),
                 lambda row: not row.removed)
    return {collection_id: found for collection_id, found in logged.items() if collection_id not in held}


def _operation_count(operation: str) -> str | None:
    from . import mutation_terminal

    return NEITHER if operation in mutation_terminal.CONTROL_OPERATIONS else ROW_OPERATIONS.get(operation)


def _transactions(conn: sqlite3.Connection, days: Days) -> Iterable[tuple]:
    """The transactions of the days, oldest first, found from the newest one back."""
    start, end = days.bounds()
    start, end = start.astimezone(dt.UTC), end.astimezone(dt.UTC)
    inside = []
    row_operations = json.dumps([operation for operation, how in ROW_OPERATIONS.items() if how == ROW])
    for txn_id, collection_id, operation, committed_at, row_id, effect, first, retracted in conn.execute(
            "SELECT t.txn_id, t.collection_id, t.operation, t.committed_at, e.row_id, e.effect, e.version_before IS NULL, "
            "r.retracted_txn IS NOT NULL "
            "FROM txns t LEFT JOIN audit_effects e ON e.txn_id=t.txn_id "
            "AND t.operation IN (SELECT value FROM json_each(?)) "
            "AND e.effect IN ('insert', 'update', 'resume') "
            "LEFT JOIN item_rows r ON r.row_id=e.row_id ORDER BY t.txn_id DESC", (row_operations,)):
        stamp = days.stamp(committed_at)
        if stamp.order < start - _CLOCK_MARGIN:
            break
        if start <= stamp.order < end:
            inside.append((txn_id, collection_id, operation, stamp, row_id, effect, first, bool(retracted)))
    return reversed(inside)


def _released_rows(session, collection_id: str, found: Mapping[int, _StoredRow], visible: Callable) -> list[_StoredRow]:
    """Apply the canonical decision to each row, including a retained row with a recorded retraction."""
    from .governance import egress

    if not found:
        return []
    retracted = {row_id for row_id, row in found.items() if row.removed}
    session.charge_visits(len(found))
    released = []
    for ids, retained in ((found.keys() - retracted, False), (retracted, True)):
        if not ids:
            continue
        for subject in session.authorization.iter_subjects(collection_id, row_ids=ids, retained=retained):
            session.check()
            if visible(subject.basis.subject.path) and session.authorization.decision(subject).level >= egress.LEVEL_FULL:
                released.append(found[subject.row_id])
    return released


def _store_labels(session, manifest, wanted: list[_StoredRow]) -> dict[_StoredRow, str | None]:
    from .collection_store import receipt_names, typed_storage
    from .query_engine.runtime import QueryError

    if not wanted or not session.reads_every_field(manifest.collection_id):
        return {}
    targets = {row.row_id: row for row in wanted}
    conn = session.connection
    values = [dict(zip(("row_id", "collection_id", "encoding", "values_json"), record, strict=True))
              for record in conn.execute(
                  "SELECT row_id,collection_id,encoding,values_json FROM items "
                  "WHERE collection_id=? AND row_id IN (SELECT value FROM json_each(?))",
                  (manifest.collection_id, json.dumps(list(targets))))]
    try:
        return {targets[record["row_id"]]: receipt_names.row_label(manifest, json.loads(record["values_json"]))
                for record in typed_storage.hydrate(conn, values, check=session.check)}
    except (typed_storage.TypedStorageError, ValueError, TypeError) as error:
        raise QueryError("QUERY_UNAVAILABLE") from error


def _logged_rows(conn: sqlite3.Connection, admitted: Any, logged: Iterable[Row]) -> Iterable[_StoredRow]:
    """The stored rows of the entries that a collection wrote to the log before the store took it."""
    from .query_engine import typed_rows

    wanted = {row.key: row for row in logged}
    if not wanted:
        return
    for row_id, raw, retracted in conn.execute(
            "SELECT row_id, item_key, retracted_txn IS NOT NULL FROM item_rows WHERE collection_id = ?",
            (admitted.collection_id,)):
        if (row := wanted.get(typed_rows.decode_item_key(admitted.layout, raw))) is not None:
            yield _StoredRow(row_id, kept=row.kept, changed=row.changed, removed=bool(retracted))


def _read_files(vault_root: Path, collection_id: str, found: list[Row], visible: Callable[[str], bool],
                rows: Rows) -> None:
    """Read the rows of one collection in files into `rows`."""
    from . import record_formats, record_governance
    from .collection_store import receipt_names

    default_authorize = record_governance.full_release_filter(vault_root)

    def may_open(path: str) -> bool:
        return visible(path) and default_authorize(path)

    path = f"{found[-1].collection.key[2:]}.md"
    try:
        manifest = _file_collection(vault_root, collection_id, path, may_open)
        if manifest is None:
            rows.missing += not _stands_closed(vault_root, collection_id, path)
            return
        if not visible(manifest.storage.source):
            return
        authorize = record_governance.full_release_filter(vault_root, items_under=manifest.storage.source)
        denied = set()

        def admits(path: str) -> bool:
            if visible(path) and authorize(path):
                return True
            denied.add(path)
            return False

        if not admits(manifest.storage.source):
            return
        present = {record.identity.key: record.values for record in
                   record_formats.read_served_snapshot(vault_root, manifest, authorize_path=admits).records}
    except (collections.CollectionError, OSError, ValueError):
        rows.missing += 1
        return
    released = [row for row in found if row.key in present or
                (admits(row.canonical_path) if row.canonical_path is not None else not denied)]
    rows.add(manifest.title, released,
             lambda wanted: {row: receipt_names.row_label(manifest, present[row.key]) for row in wanted},
             lambda row: row.key in present)


def _stands_closed(vault_root: Path, collection_id: str, path: str) -> bool:
    """Whether a collection that the caller cannot find stands somewhere. Then the reply says nothing of it."""
    try:
        return _file_collection(vault_root, collection_id, path, None) is not None
    except (collections.CollectionError, OSError, ValueError):
        return True


def _file_collection(vault_root: Path, collection_id: str, path: str,
                     authorize: Callable[[str], bool] | None) -> collections.CollectionManifest | None:
    """The manifest where the log leaves it, else wherever the collection is now, None when it is gone."""
    for selector in (path, collection_id):
        try:
            manifest = collections.resolve_collection(vault_root, selector, authorize_path=authorize)
        except collections.CollectionError as error:
            if error.code != "COLLECTION_NOT_FOUND":
                raise
            continue
        if manifest.collection_id == collection_id:
            return manifest
    return None
