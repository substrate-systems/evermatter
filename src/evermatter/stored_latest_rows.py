"""The latest row of each Records collection that the store holds, for a recall's current state.

One job: give the row that the governed Records query puts first for the same collection in files. That query orders
by the first date field that the conventions name, newest first, and keeps the collection's own order for equal dates
and for a collection with no such field.

One read session answers for every collection of the recall: one reader slot, one snapshot and one deadline, on the
caller's own thread. The engine's own admission and field plan decide what the caller may read. Where a policy can differ
from row to row, the owner's rows are decided by `released_rows`, and any other caller gets nothing, as in
`records_rows`: an answer that depends on how many rows there are would tell that caller of rows it may not read.

The work of one collection is bounded. At most `records_scan_rows` rows are read and compared. A larger collection
answers only through a declared index on its date field, and gives nothing without one.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, NamedTuple

from . import query_compat
from .collection_store import derived_rows, governance, index_migrations
from .collection_store.types import reference_fields
from .query_engine import reference_resolution, typed_rows, typed_sql, validation

log = logging.getLogger(__name__)

#: The rows asked of an index. More rows than this on the newest date leave their order unknown.
_INDEX_PAGE = 50
_ORDER_COLUMNS = "SELECT row_id,item_key,view_path,created_txn FROM items WHERE collection_id=?"


class Latest(NamedTuple):
    """One row as the caller reads it, the fields it may show in schema order, and the date field that ordered it."""

    row: Mapping[str, Any]
    fields: tuple[str, ...]
    date_column: str | None


class _Reader:
    """The one store session that every state read of a scope shares, opened by the first of them."""

    def __init__(self, root: Path) -> None:
        self._root, self._scope, self._session = root, ExitStack(), None
        #: Whether some collection could not be read, so that its missing row says nothing about the collection.
        self.unread = False

    def session(self, seconds: float):
        from . import records_digest
        from .governance import egress

        if self._session is None and not self.unread:
            # A restricted caller's reader can index the vault's links, so it is made before the read's clock starts.
            by_view = egress.stored_values_by_view(self._root, rows=True)
            if by_view is not None:
                by_view.ready()
            reads = self._scope.enter_context(
                records_digest._reads_within(self._root, records_digest._window(None, seconds), by_view))
            self._session = None if reads is None else self._scope.enter_context(reads.session(self._root))
            self.unread = self._session is None
        return self._session

    def close(self) -> None:
        try:
            self._scope.close()
        except Exception:  # noqa: BLE001 - the rows were read; a session that ends past its bound takes none back
            log.debug("current state: the read session ended with a refusal", exc_info=True)


_READER: ContextVar[_Reader | None] = ContextVar("stored_latest_rows_reader", default=None)


@contextmanager
def shared(root: Path) -> Iterator[_Reader]:
    """One read session for each `read` within, also where a caller asks for its states one at a time."""
    current = _READER.get()
    if current is not None and current._root == Path(root):
        yield current
        return
    reader = _Reader(Path(root))
    token = _READER.set(reader)
    try:
        yield reader
    finally:
        _READER.reset(token)
        reader.close()


def read(root: Path, manifests: Mapping[str, Any], date_fields: Sequence[str]) -> dict[str, Latest]:
    """The latest row by manifest path. A collection that gives none is absent, and never stops the others."""
    from . import activation_conventions, records_digest

    found: dict[str, Latest] = {}
    with shared(root) as reader:
        try:
            budget = activation_conventions.load_conventions(root).conventions.budget
            session = reader.session(float(budget("records_deadline_ms") or 0) / 1000)
            held = {} if session is None else records_digest._held_collections(session, list(manifests), [])
        except Exception:  # noqa: BLE001 - an optional state never fails a recall
            log.debug("current state: the stored collections were not read", exc_info=True)
            reader.unread = True
            return found
        for path, collection_id in held.items():
            try:
                latest = _latest(session, collection_id, manifests[path], date_fields, int(budget("records_scan_rows") or 0))
            except Exception:  # noqa: BLE001 - an unreadable collection costs its own state entry
                log.debug("current state: a stored collection was not read", exc_info=True)
                reader.unread = True
                continue
            if latest is not None:
                found[path] = latest
    return found


def _latest(session, collection_id: str, routed: Any, date_fields: Sequence[str], scan_rows: int) -> Latest | None:
    lookup = session.admit_lookup(collection_id, visit_rows=False)
    manifest, readable = lookup.manifest, lookup.plan.whole_fields
    if manifest.semantic_profile != "records" or lookup.source is not derived_rows.STORE:
        return None
    if not (lookup.uniform or lookup.plan.owner):
        return None
    declared = set(manifest.schema.fields)
    if not session.reads_every_field(collection_id):
        declared |= set(routed.schema.fields)  # The caller's manifest leaves out a withheld field.
    column = next((name for name in date_fields if name in declared), None)
    if column is not None and column not in readable:
        return None  # A query that sorts by a withheld field is refused; another order would be another answer.
    rows = session.connection.execute(f"{_ORDER_COLUMNS} LIMIT ?", (collection_id, scan_rows + 1)).fetchall()
    session.charge_visits(len(rows))
    if len(rows) > scan_rows:
        # The engine admits every row of a collection that is not uniform, so its index saves nothing there.
        rows = _newest_by_index(session, lookup, column) if column is not None and lookup.uniform else []
    if rows and not lookup.uniform:
        released = session.authorization.released_rows(collection_id, [row[0] for row in rows])
        rows = [row for row in rows if row[0] in released]
    if not rows:
        return None
    order = governance.input_order(manifest)
    ordered = sorted(rows, key=lambda row: order({
        "row_id": row[0], "item_key": typed_rows.decode_item_key(lookup.layout, row[1]),
        "view_path": row[2], "created_txn": row[3]}))
    row_id = ordered[0][0]
    if column is not None:
        # `max` keeps the first of equal rows, as the query's stable sort does.
        row_id = max(ordered, key=lambda row: query_compat.sort_key(
            session.lookup_values(collection_id, row[0], (column,)).get(column)))[0]
    fields = tuple(name for name in manifest.schema.fields if name in readable)
    return Latest(_shown(session, manifest, session.lookup_values(collection_id, row_id, fields)), fields, column)


def _newest_by_index(session, lookup, column: str) -> list[tuple]:
    """Every row on the newest date, through a declared index on ``column``; none when no index can prove them."""
    # Only a plain date sorts in the index as its text does in a query over files.
    ready = index_migrations.ready_plan(session.connection, lookup.collection_id)
    if ready is None or lookup.manifest.schema.fields[column].type != "date":
        return []
    raw = {"version": 1, "select": [column], "order_by": [{"field": column, "direction": "desc"}],
           "page": {"limit": _INDEX_PAGE}}
    declaration = typed_rows.declaration(lookup.manifest, lookup.basis,
                                         item_key_withheld=lookup.plan.item_key_withheld)
    query = validation.normalize_query(
        raw, declarations={lookup.collection_id: declaration}, collection=lookup.collection_id).query
    as_of = dt.datetime.now(dt.UTC).isoformat()
    if (query is None or column not in {scalar.field for scalar in ready.scalars}
            or typed_sql.compile_rows(query, ready, as_of=as_of).usable_index is None):
        return []
    page = typed_rows.execute_rows(session.admit_query(query, as_of=as_of))
    dates = [row.get(column) for row in page.rows]
    if not dates or dates[0] is None or (page.has_more and dates[-1] == dates[0]):
        return []
    newest = [row_id for row_id, date in zip(page.row_ids, dates, strict=True) if date == dates[0]]
    return session.connection.execute(
        f"{_ORDER_COLUMNS} AND row_id IN (SELECT value FROM json_each(?))",
        (lookup.collection_id, json.dumps(newest))).fetchall()


def _shown(session, manifest, values: Mapping[str, Any]) -> Mapping[str, Any]:
    """``values`` without the links that the caller may not follow, under the decisions of this session."""
    from .record_governance import _LinkProjector

    linked: Collection[str] = reference_fields(manifest)
    if any(name in linked or _LinkProjector.carries_links(manifest.schema.fields[name]) for name in values):
        operation = session.authorization
        values = _LinkProjector.create(
            session.vault_root, manifest, policy=operation.policy, cold_index="never",
            authorize_path=operation.allows_file, row_label=reference_resolution.row_labeller(session),
        )(values)
    return session.read_by_view(values)
