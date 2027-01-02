"""Bounded execution of the admitted legacy collection dialect.

The engine reads only the fields a query depends on, decides every filter, sort and aggregate
with the dialect's own primitives (`query_compat`), so its answers equal the file evaluator's by
construction, and returns which rows answer the query rather than their values: a caller
rebuilds only the rows it returns. No public route accepts this module's admission handles.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from .. import query_compat as compat
from .. import query_data
from . import day_index, packed
from .legacy import LegacyQuery
from .runtime import _MAX_DECODE_BYTES, AdmittedCollection, QueryError, RecordVisitLimit

#: Rows a scan reads in its first statement; each next statement reads twice as many, up to
#: `_MAX_CHUNK`, until one packed result passes the session's length limit.
_FIRST_CHUNK = 256
_MAX_CHUNK = 8192
_ROW_HEADER = ("item_key", "view_path", "created_txn", "row_id")


@dataclass(frozen=True, slots=True)
class LegacySelection:
    """Which admitted rows answer one legacy query."""

    total_rows: int
    total_matched: int
    row_ids: tuple[int, ...]  # the page, in answer order; empty for an aggregate
    aggregate: dict | None  # a `latest` answer carries "row": None; `latest_row_id` names its row
    latest_row_id: int | None
    leading_row_ids: tuple[int, ...]  # the first ``lead`` admitted rows in input order
    warnings: tuple[str, ...]


def execute_legacy(admitted: AdmittedCollection, query: LegacyQuery, *, path: str, format: str,
                   lead: int = 0) -> LegacySelection:
    """Select the answer of one admitted source, never a bare IR or a caller release flag."""
    if not isinstance(admitted, AdmittedCollection):
        raise QueryError("QUERY_UNSUPPORTED")
    admitted.check()
    if not isinstance(query, LegacyQuery) or query.compatibility_version != compat.VERSION:
        raise QueryError("QUERY_UNSUPPORTED")
    session = admitted.session
    predicates = json.loads(query.filters_json)
    spec = query.aggregate.strip() if query.aggregate else None
    function, column = (spec.split(":", 1) + [None])[:2] if spec else (None, None)
    function = function.strip() if function else None
    column = column.strip() if column else None
    requested = set(query.columns) | {predicate["column"] for predicate in predicates}
    requested.update(name for name in (query.sort_by, query.date_column, column) if name)
    plan = session._field_plans[admitted.collection_id]
    if not plan.owner and any(not plan.admits_path(name) for name in requested):
        raise QueryError("QUERY_FIELD_UNAVAILABLE")
    if spec == "profile" and (admitted.visible_count is None
                              or admitted.visible_count * (1 + len(query.available)) > session.limits.max_row_visits):
        raise QueryError("QUERY_COST_LIMIT")
    # Only the values a decision reads: filter, sort and aggregate roots, never the page's columns.
    roots = {predicate["column"] for predicate in predicates}
    if spec == "profile":
        roots.update(query.available)
    elif function == "latest":
        roots.add(query.date_column or column)
    elif column:
        roots.add(column)
    if query.sort_by and not spec:
        roots.add(query.sort_by)
    fields = tuple(name for name in admitted.fields if name in {str(root).split(".", 1)[0] for root in roots})

    tests = [(predicate, query.string_columns.reading(predicate)) for predicate in predicates]
    match, get_field, sort_key = compat.match, compat.get_field, compat.sort_key
    narrowed = day_index.narrow(admitted, query, predicates, lead=lead)
    only = narrowed.row_ids if narrowed is not None else None
    if narrowed is not None:
        lead = 0
    leading = _Smallest(lead)
    page = _Smallest(0 if spec else query.offset + query.limit)
    matched_rows = [] if spec and spec != "count" else None
    total = matched = 0
    for header, values in _scan_cells(admitted, fields, only=only):
        row_id = header[-1]
        total += 1
        key = None
        if lead:
            key = _input_key(admitted, header)
            leading.push((key, row_id))
        for predicate, reading in tests:
            if not match(values, predicate, reading=reading):
                break
        else:
            matched += 1
            if key is None and (matched_rows is not None or not spec):
                key = _input_key(admitted, header)
            if matched_rows is not None:
                matched_rows.append((key, row_id, values))
            elif not spec:
                if query.sort_by:
                    order = sort_key(get_field(values, query.sort_by))
                    page.push((_Descending(order) if query.descending else order, key, row_id))
                else:
                    page.push((key, row_id))
        if total % 1024 == 0:
            session.check()

    leading_ids = tuple(entry[-1] for entry in leading.result())
    if narrowed is not None:
        total, matched, leading_ids = narrowed.total, matched + narrowed.matched, narrowed.leading

    aggregate, latest = None, None
    if spec == "count":
        aggregate = {"count": matched}
    elif spec:
        # The file evaluator reduces in input order: float sums, first occurrences and ties depend on it.
        matched_rows.sort(key=lambda entry: entry[0])
        rows = [values for _, _, values in matched_rows]
        if spec == "profile":
            aggregate = query_data._profile_payload(rows, list(query.available), format, path)
        else:
            aggregate = query_data._aggregate(rows, spec, query.date_column)
        session.check()
        if function == "latest":
            best = aggregate["row"]
            latest = next((row_id for _, row_id, values in matched_rows if values is best), None)
            aggregate = {**aggregate, "row": None}
    selected = page.result()[query.offset:]
    return LegacySelection(total, matched, tuple(entry[-1] for entry in selected), aggregate, latest,
                           leading_ids, tuple(query.warnings))


def selected_rows(admitted: AdmittedCollection, query: LegacyQuery) -> list[int]:
    """The id of every admitted row that ``query``'s filters select, ascending.

    It reads only the fields the filters name and decides them as `execute_legacy` does; a caller that
    needs every selected row, not one page, takes this instead.
    """
    admitted.check()
    if not isinstance(query, LegacyQuery) or query.compatibility_version != compat.VERSION:
        raise QueryError("QUERY_UNSUPPORTED")
    session = admitted.session
    predicates = json.loads(query.filters_json)
    plan = session._field_plans[admitted.collection_id]
    if not plan.owner and any(not plan.admits_path(predicate["column"]) for predicate in predicates):
        raise QueryError("QUERY_FIELD_UNAVAILABLE")
    roots = {str(predicate["column"]).split(".", 1)[0] for predicate in predicates}
    tests = [(predicate, query.string_columns.reading(predicate)) for predicate in predicates]
    match, found = compat.match, []
    for count, (row_id, _, values) in enumerate(scan(admitted, tuple(name for name in admitted.fields
                                                                     if name in roots)), 1):
        if all(match(values, predicate, reading=reading) for predicate, reading in tests):
            found.append(row_id)
        if count % 1024 == 0:
            session.check()
    return sorted(found)


class _Descending:
    """A sort key in reverse; ties still fall to the input order that follows it."""

    __slots__ = ("key",)

    def __init__(self, key):
        self.key = key

    def __eq__(self, other):
        return self.key == other.key

    def __lt__(self, other):
        return other.key < self.key


class _Smallest:
    """The ``size`` smallest entries pushed, which equals sorting all of them and taking the head."""

    __slots__ = ("size", "entries", "bound")

    def __init__(self, size: int):
        self.size, self.entries, self.bound = size, [], None

    def push(self, entry) -> None:
        if not self.size or (self.bound is not None and not entry < self.bound):
            return
        self.entries.append(entry)
        if len(self.entries) >= 2 * self.size:
            self._trim()

    def _trim(self) -> None:
        self.entries.sort()
        del self.entries[self.size:]
        if self.size and len(self.entries) == self.size:
            self.bound = self.entries[-1]

    def result(self) -> list:
        self._trim()
        return self.entries


def scan(admitted: AdmittedCollection, fields: tuple[str, ...]):
    """Yield ``(row_id, input key, values)`` of every admitted row, in no particular order.

    ``values`` holds only ``fields``, after the session's projection. A withheld row is excluded
    before any of its values is read.
    """
    for header, values in _scan_cells(admitted, fields):
        yield header[-1], _input_key(admitted, header), values


def _input_key(admitted: AdmittedCollection, cells):
    return admitted.input_key(dict(zip(_ROW_HEADER, cells, strict=True)))


def _scan_cells(admitted: AdmittedCollection, fields: tuple[str, ...], *, only: tuple[int, ...] | None = None):
    """Yield the header cells and values of every admitted row, or of the ``only`` ids, which are ascending."""
    from ..collection_store import derived_rows
    from .reductions import scan_parts

    admitted.check()
    session, conn = admitted.session, admitted.session.connection
    project = session._project_values
    plan = session._field_plans[admitted.collection_id]
    charge_scan = admitted.visible_count is None or session.queued_records
    bounded_records = session.limits.profile == "records" and charge_scan
    if not fields:
        columns, source, plain_prefix = [], f"{admitted.items} i", 0

        def decode(cells):
            return {}
    elif admitted.layout is None and plan.owner:
        # The owner reads its stored document whole: one JSON decode beats a field-tree walk per row.
        columns = [f"CASE WHEN length(CAST(i.values_json AS BLOB)) <= {_MAX_DECODE_BYTES} THEN i.values_json END"]
        source, plain_prefix = f"{admitted.items} i", 1

        def decode(cells):
            if cells[0] is None:
                if bounded_records:
                    raise RecordVisitLimit
                raise QueryError("QUERY_COST_LIMIT")
            stored = json.loads(cells[0])
            return {name: stored[name] for name in fields if name in stored}
    else:
        columns, source, decode, plain_prefix = scan_parts(
            session, admitted.collection_id, admitted.layout, fields, allow_row_fallback=not bounded_records,
        )
    head = _ROW_HEADER
    # The store's STRICT item headers are text or integers. A native derived item's key is a BLOB.
    plain_prefix = len(head) + plain_prefix if session.row_source(admitted.collection_id) is derived_rows.STORE else 0
    # Row id order walks the current-row index (item_rows_current) and both tables in storage order; item key order
    # reads them at random, about three times slower once a collection outgrows the page cache.
    # Chosen rows are looked up one by one, in the same order and batches.
    chosen = ("", ()) if only is None else ("json_each(?) chosen CROSS JOIN ", (json.dumps(only),))
    select = (f"SELECT {','.join([*(f'i.{name}' for name in head), *columns])} FROM {chosen[0]}{source} "  # noqa: S608
              f"WHERE i.collection_id=? AND {admitted.membership_sql} AND i.row_id {{}} ? "
              f"{'' if only is None else 'AND i.row_id=chosen.value '}"
              "ORDER BY i.row_id LIMIT ?")
    width, size, after, grow = len(head) + len(columns), _FIRST_CHUNK, None, True
    def before_replay(count: int) -> None:
        session.charge_visits(count)
        if count > session._visits_remaining():
            raise RecordVisitLimit

    while True:
        session.check()
        batch_limit = min(size, session._visits_remaining() + 1) if charge_scan else size
        try:
            found = packed.rows(conn, select.format(">=" if after is None else ">"),
                                (*chosen[1], admitted.collection_id, -1 << 63 if after is None else after, batch_limit), width,
                                plain_prefix=plain_prefix, before_replay=before_replay if charge_scan else None)
        except sqlite3.Error as error:
            if not packed.too_big(error):
                raise
            if charge_scan:
                # SQLite can read a full batch before finding a packet will not fit.
                session.charge_visits(batch_limit)
            if batch_limit == 1:
                raise
            size, grow = batch_limit // 2, False
            continue
        if charge_scan:
            session.charge_visits(len(found))
        for row in found:
            values = decode(row[len(head):])
            yield row[:len(head)], values if project is None else project(values)
        if len(found) < batch_limit:
            session.check()
            return
        after = max(row[3] for row in found)
        if grow:
            size = min(2 * size, _MAX_CHUNK)
