"""Narrow a plain query about one date column by the index that the typed form reads.

The plain dialect compares a date as the text it was written as. The index holds a day number, or
for a datetime the instant in UTC. Every indexed text begins with its own day, so both orders agree
on any two rows whose days are surely apart; an offset moves a written day less than 24 hours from
its instant. This module uses the index only for what it proves that way, and hands every other row
that could matter to the scan, which decides it as it decides all rows today.

Whether the index can answer is settled here, before the scan reads a value: `narrow` returns None
and the whole scan runs.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass

from ..collection_store import derived_rows, governance, index_migrations, typed_storage
from ..collection_store.native_layout import Codec
from ..collection_store.native_projections import NativeProjectionPlan
from .legacy import LegacyQuery
from .runtime import AdmittedCollection
from .scalars import DATE_TAG, DATETIME_TAG

#: Reading chosen rows one by one costs more per row than the scan, so a larger share takes the scan.
_LARGEST_SHARE = 4
_DAY = 86_400_000_000  # microseconds, the unit of a datetime's index key
_FROM = ("gt", "gte")  # nosemgrep: ep-word-set -- the dialect's own closed comparison operators
_TO = ("lt", "lte")  # nosemgrep: ep-word-set -- the dialect's own closed comparison operators


@dataclass(frozen=True, slots=True)
class Narrowed:
    """The rows the scan still has to decide, and what the index already proved about the others."""

    row_ids: tuple[int, ...]
    total: int  # every admitted row
    matched: int  # rows outside ``row_ids`` that match, none of which reaches the page
    leading: tuple[int, ...]  # the first ``lead`` admitted rows in input order


@dataclass(frozen=True, slots=True)
class _Keys:
    """Index keys against written days, as day ordinals."""

    instant: bool

    def first(self, day: int) -> int:
        """No row written on ``day`` has a smaller key."""
        return (day - 2) * _DAY if self.instant else day

    def end(self, day: int) -> int:
        """Every row written on ``day`` has a smaller key."""
        return (day + 1) * _DAY if self.instant else day + 1

    def earliest(self, key: int) -> int:
        """No row with ``key`` is written on an earlier day."""
        return key // _DAY if self.instant else key

    def latest(self, key: int) -> int:
        """No row with ``key`` is written on a later day."""
        return key // _DAY + 2 if self.instant else key


def _written_day(bound) -> int | None:
    """The day a bound begins with; None when it compares by anything but that text."""
    try:
        day = dt.date.fromisoformat(bound[:10])
    except (TypeError, ValueError):
        return None
    return day.toordinal() if type(bound) is str and day.isoformat() == bound[:10] else None


def _index(admitted: AdmittedCollection, field: str):
    """The ready projection, the name of its index that leads with ``field`` and the field's codec, or None."""
    layout = admitted.layout
    if layout is None or layout.encoding != typed_storage.TYPED_V2 or field not in layout.fields:
        return None
    codec = layout.codecs[layout.fields.index(field)]
    if codec not in (Codec.DATE, Codec.DATETIME):
        return None
    plan = index_migrations.ready_plan(admitted.session.connection, admitted.collection_id)
    if not isinstance(plan, NativeProjectionPlan):
        return None
    name = next((name for name, index in plan.exact_indexes if index.keys[0].field == field), None)
    return None if name is None else (plan, name, codec)


def narrow(admitted: AdmittedCollection, query: LegacyQuery, predicates: list[dict], *, lead: int) -> Narrowed | None:
    """What the scan must still decide for a page sorted or bounded by one indexed date column, or None."""
    field = query.sort_by or (predicates[0]["column"] if predicates else None)
    session = admitted.session
    if field is None or query.aggregate or admitted.membership_sql != "1" or field in session._projected_fields:
        return None
    manifest = session._field_plans[admitted.collection_id].manifest
    if manifest.view_mode != governance.SUMMARY or manifest.storage.strategy == "markdown-log":
        return None  # Only a summary collection stores native rows, and only outside a log is its order the item key.
    if session.row_source(admitted.collection_id) is not derived_rows.STORE:
        return None  # Imported rows and their index lie in another file, which this module does not read.
    lower, upper = [], []
    for predicate in predicates:
        side = lower if predicate.get("op") in _FROM else upper if predicate.get("op") in _TO else None
        day = _written_day(predicate.get("value"))
        if predicate["column"] != field or side is None or day is None:
            return None
        side.append(day)
    found = _index(admitted, field)
    if found is None:
        return None
    plan, name, codec = found
    conn = session.connection
    relation = plan.read_relation("main", index=name) + " p"
    if codec is Codec.DATE:
        cell = f"v{admitted.layout.fields.index(field)}"
        # A date kept in another ISO spelling, such as 20260501, compares by other text than its day.
        if conn.execute(f'SELECT 1 FROM main."{plan.table_name}" '  # noqa: S608 - schema names
                        f"WHERE typeof({cell}) NOT IN ('integer','null') LIMIT 1").fetchone():
            return None
    total = admitted.visible_count
    if total is None:
        allowed = session._visits_remaining()
        total = conn.execute("SELECT count(*) FROM (SELECT 1 FROM items WHERE collection_id=? LIMIT ?)",
                             (admitted.collection_id, allowed + 1)).fetchone()[0]
        if total > allowed:
            return None
    most = total // _LARGEST_SHARE
    keys = _Keys(codec is Codec.DATETIME)
    tag, key = plan.key_columns(field)
    rank, band = plan.rank_column(field), plan.band_column(field)
    dated = f"p.{rank}=0 AND p.{tag}={DATETIME_TAG if keys.instant else DATE_TAG} AND p.{band}=0"
    row_ids: list[int] = []

    def between(start, end):
        bounds = [(f" AND p.{key}{sign}?", value) for sign, value in ((">=", start), ("<", end)) if value is not None]
        return dated + "".join(text for text, _ in bounds), [value for _, value in bounds]

    def count(start, end):
        where, params = between(start, end)
        return conn.execute(f"SELECT count(*) FROM {relation} WHERE {where}", params).fetchone()[0]  # noqa: S608

    def take(where, params):
        row_ids.extend(row_id for row_id, in conn.execute(
            f"SELECT p.row_id FROM {relation} WHERE {where} LIMIT ?",  # noqa: S608
            (*params, max(0, most - len(row_ids)) + 1)))

    # Rows from ``possible`` may match; those within ``sure`` do, whatever their offset.
    possible = (max(map(keys.first, lower), default=None), min(map(keys.end, upper), default=None))
    sure = (max(map(keys.end, lower), default=None), min(map(keys.first, upper), default=None))
    need = query.offset + query.limit
    matched = 0
    if None not in sure and sure[0] >= sure[1]:
        take(*between(*possible))
    else:
        if lower:
            take(*between(possible[0], sure[0]))
        if upper:
            take(*between(sure[1], possible[1]))
        if not query.sort_by:
            where, params = between(*sure)
            page = [row_id for row_id, in conn.execute(
                f"SELECT i.row_id FROM {relation} CROSS JOIN main.items i ON i.row_id=p.row_id "  # noqa: S608
                f"WHERE {where} ORDER BY i.item_key LIMIT ?", (*params, need))]
            row_ids.extend(page)
            matched = count(*sure) - len(page)
        else:
            undated = 0
            if not predicates and not query.descending:
                # An undated row sorts as empty text: before every date, so last when descending.
                take(f"p.{rank}>0", ())
                undated = len(row_ids)
            start, end = sure
            last = None
            if need > undated:
                where, params = between(*sure)
                last = conn.execute(
                    f"SELECT p.{key} FROM {relation} WHERE {where} "  # noqa: S608
                    f"ORDER BY p.{key} {'DESC' if query.descending else 'ASC'} LIMIT 1 OFFSET ?",
                    (*params, need - undated - 1)).fetchone()
            if last is not None:
                # No row of a later day, or an earlier one when descending, can precede these on the page.
                if query.descending:
                    edge = keys.first(keys.earliest(last[0]))
                    start = edge if start is None else max(start, edge)
                    matched = count(sure[0], start)
                else:
                    edge = keys.end(keys.latest(last[0]))
                    end = edge if end is None else min(end, edge)
                    matched = count(end, sure[1])
            elif need <= undated:
                end = start = 0
                matched = count(*sure)
            elif not predicates and query.descending:
                take(f"p.{rank}>0", ())
            take(*between(start, end))
            if not predicates:
                matched = total - len(row_ids)
    if len(row_ids) > most:
        return None
    leading = () if not lead else tuple(row_id for row_id, in conn.execute(
        f"SELECT i.row_id FROM main.items i WHERE i.collection_id=? ORDER BY i.item_key LIMIT ?",  # noqa: S608
        (admitted.collection_id, lead)))
    if admitted.visible_count is None or session.queued_records:
        # The scan charges the rows it reads; the others stay as dear as they are to the whole scan.
        session.charge_visits(total - len(row_ids))
    return Narrowed(tuple(sorted(row_ids)), total, matched, leading)
