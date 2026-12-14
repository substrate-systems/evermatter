"""The `agenda` block of a recall packet: the owner's dated commitments, whatever the turn resolves.

An untopical turn such as "what do I have on today?" resolves no anchor, so recall served recently active
work and said nothing of the day. This block reads the dated-row index (`collection_store/date_index.py`)
with indexed statements and serves what the owner has today, what waits on someone, what is
overdue, what comes in the next seven days and what ended but is still open.

Each row sits in the first part, in that order, whose rule it meets, so the counts add up. A count is exact; the
rows are cut to fit (`MAX_ROWS` and a quarter of the packet's `limit_chars`, in serialized JSON characters) from
the end of that order. The block names what it could not check: a collection still building, busy or unreadable,
a plan that declares no dates, a status with no readable class, and the zone it read the day in. An unknown is
never an empty list.

Planning and Records are fixed row profiles, and a status is read by its registry attributes (`class`, `awaits`),
never by its key. The owner alone receives the block; a connector ceiling or an unreadable boundary says so.

The census (`agenda_census`) reads the same parts through `read`, with part `open` for the open plan items that
no dated part holds, slice by slice up to its own cap.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import page_ids, time_zone_setting
from .collection_store import connection, date_index, tokens
from .governance.principal import RequestPrincipal
from .query_engine import reductions, runtime, typed_rows
from .query_engine.errors import QueryError

log = logging.getLogger(__name__)

KEY = "agenda"
#: At most this many rows ride the block; the counts stay exact.
MAX_ROWS = 12
#: The block's share of the packet's `limit_chars`: one quarter.
RESERVE_SHARE = 4
#: The days after today that `next_days` covers.
HORIZON_DAYS = 7
#: The titles `ended_open` lists before it is only a count.
ENDED_TITLES = 3
#: The parts in the order a row meets them. These are this block's own fixed output keys, not a vault vocabulary.
PARTS = ("today", "waiting", "overdue", "next_days")  # nosemgrep: ep-word-set -- the block's own closed part names
ENDED = "ended_open"
#: Open plan items that no dated part holds. Only a read with `open_rest` (the census) counts them.
OPEN = "open"
#: Why the reading did not read a collection's rows. These are this module's own closed output keys.
WARMING = "warming"
BUSY = "busy"
UNAVAILABLE = "unavailable"
#: The query errors that stop a read by slice after its counts: it keeps the slices it titled.
STOPS = ("QUERY_TIMEOUT", "QUERY_COST_LIMIT")

_UNAVAILABLE_CEILING = "The connector's access ceiling withholds the owner's plans and records from this connection."
_UNAVAILABLE_BOUNDARY = "The access boundary could not be read, so the agenda was not read."
_UNAVAILABLE_STORE = "The collection store could not be read this time."


# --- who may read ---------------------------------------------------------------------------------------------


#: Why `withheld` keeps the agenda from a caller. These are this module's own closed outcomes.
NOT_OWNER = "not_owner"
CEILING = "ceiling"
NO_AUTHORITY = "no_authority"
UNREADABLE = "unreadable"


def withheld(vault_root: Path, who: RequestPrincipal) -> str | None:
    """Why the agenda is withheld from `who`, or None when they may read it.

    The one owner gate of recall's block and the census: only the owner with unrestricted access reads the agenda.
    """
    from .governance import connector_boundary, raw_protection

    if not raw_protection.is_owner(who):
        return NOT_OWNER
    try:
        if not connector_boundary.unrestricted(vault_root, who, report_unreadable=True):
            return CEILING
        if not raw_protection.has_unrestricted_access(vault_root, who, report_unreadable=True):
            return NO_AUTHORITY
    except (*connector_boundary.UNDECIDED, raw_protection.AuthorityUnreadable):
        # An unreadable boundary is a visible state, never a silent block.
        log.debug("agenda: the access boundary could not be read", exc_info=True)
        return UNREADABLE
    except Exception:  # noqa: BLE001 - the gate fails closed, and an unexpected failure must reach the operator
        log.warning("agenda: the access boundary check failed", exc_info=True)
        return UNREADABLE
    return None


# --- the day --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Day:
    """The owner's local day as the index compares it: date strings for date values, UTC instants for datetimes."""

    today: dt.date
    zone: dt.tzinfo
    zone_name: str | None
    why_utc: str | None

    def params(self) -> dict[str, str]:
        def instant(offset: int) -> str:
            local = dt.datetime.combine(self.today + dt.timedelta(days=offset), dt.time(), tzinfo=self.zone)
            return local.astimezone(dt.UTC).isoformat(timespec="microseconds")

        return {"d0": self.today.isoformat(), "d1": (self.today + dt.timedelta(days=1)).isoformat(),
                "d8": (self.today + dt.timedelta(days=HORIZON_DAYS + 1)).isoformat(),
                "t0": instant(0), "t1": instant(1), "t8": instant(HORIZON_DAYS + 1)}

    def label(self) -> str:
        if self.zone_name:
            return f"{self.today.isoformat()} in {self.zone_name}"
        return f"{self.today.isoformat()}, the UTC date: {self.why_utc or 'no time zone is set'}"

    def local(self, value: str | None, kind: str | None) -> str | None:
        """A stored value as the owner reads it: a date as is, an instant in the owner's zone to the minute."""
        if value is None or kind != "datetime":
            return value
        return dt.datetime.fromisoformat(value).astimezone(self.zone).isoformat(timespec="minutes")


def local_day(vault_root: Path, now: dt.datetime) -> _Day:
    from .collection_store import import_time

    found = time_zone_setting.current(vault_root)
    zone = import_time.zone(found.name) if found.name else None
    local = now.astimezone(zone or dt.UTC)
    return _Day(local.date(), zone or dt.UTC, found.name if zone else None, found.why)


def _before(column: str, kind: str, bound: str) -> str:
    return f"(({kind}='date' AND {column}<:d{bound}) OR ({kind}='datetime' AND {column}<:t{bound}))"


def _from(column: str, kind: str, bound: str) -> str:
    return f"(({kind}='date' AND {column}>=:d{bound}) OR ({kind}='datetime' AND {column}>=:t{bound}))"


def _between(column: str, kind: str, low: str, high: str) -> str:
    return f"({_from(column, kind, low)} AND {_before(column, kind, high)})"


# The bounds are days: 0 is today, 1 tomorrow, 8 the day after the seventh day ahead.
_STARTS_BY_TODAY = f"(starts IS NOT NULL AND {_before('starts', 'starts_kind', '1')})"
_FINISHES_FROM_TODAY = _from("finishes", "finishes_kind", "0")
# A start with no end is on its start day only; it has no finish to cover later days or to have ended.
_STARTS_TODAY_ONLY = f"(finishes IS NULL AND {_between('starts', 'starts_kind', '0', '1')})"
_ON_TODAY = (f"(({_STARTS_BY_TODAY} AND {_FINISHES_FROM_TODAY}) OR {_STARTS_TODAY_ONLY} "
             f"OR {_between('due', 'due_kind', '0', '1')})")
_IN_NEXT_DAYS = (f"({_between('starts', 'starts_kind', '1', '8')} OR {_between('due', 'due_kind', '1', '8')})")
_OVERDUE = _before("due", "due_kind", "0")
# Only a window with a start has ended; a plan item's end with no start is a deadline (below).
_ENDED = f"(starts IS NOT NULL AND finishes IS NOT NULL AND {_before('finishes', 'finishes_kind', '0')})"
# A plan item's end with no start is a due date: today on its day, overdue after it, next days in the week before.
_DEADLINE = "starts IS NULL AND finishes IS NOT NULL"
_DEADLINE_TODAY = f"({_DEADLINE} AND {_between('finishes', 'finishes_kind', '0', '1')})"
_DEADLINE_PAST = f"({_DEADLINE} AND {_before('finishes', 'finishes_kind', '0')})"
_DEADLINE_NEXT = f"({_DEADLINE} AND {_between('finishes', 'finishes_kind', '1', '8')})"

_COLUMNS = "row_id,collection_id,status,starts,starts_kind,finishes,finishes_kind,due,due_kind"
_PLAN_PART = (f"CASE WHEN {_ON_TODAY} OR {_DEADLINE_TODAY} THEN 1 "
              "WHEN status IN (SELECT value FROM json_each(:awaits)) THEN 2 "
              f"WHEN {_OVERDUE} OR {_DEADLINE_PAST} THEN 3 WHEN {_IN_NEXT_DAYS} OR {_DEADLINE_NEXT} THEN 4 "
              f"WHEN {_ENDED} THEN 5 WHEN :rest THEN 6 END")
_RECORDS_PART = f"CASE WHEN {_ON_TODAY} THEN 1 WHEN {_IN_NEXT_DAYS} THEN 4 END"
# Point dates can qualify only within the agenda horizon. A window that began earlier can still cover today,
# even when its finish is beyond the horizon. Keep separate index seeks so neither case scans unrelated points.
_DATE_KINDS = (("date", "d"), ("datetime", "t"))
_POINT_SEEKS = [
    f"SELECT row_id FROM json_each(:closed) AS eligible CROSS JOIN item_dates "
    f"WHERE family='records' AND collection_id=eligible.key AND {role}_kind='{kind}' "
    f"AND {role}>=:{bound}0 AND {role}<:{bound}8"
    for role in ("starts", "due") for kind, bound in _DATE_KINDS
]

# The start and finish bounds can fall on consecutive dates when one is local and one UTC.
# A window that covers today must touch one of those dates, so its pivot is on one of their two paths.
# On the earlier side of the finish bound, seek by finish; on the later side, seek by start.
_WINDOW_SEEKS = [
    "SELECT row_id FROM json_each(:closed) AS eligible "
    f"CROSS JOIN json_each(:{role}_{finish_bound}_pivots) AS pivot "
    f"CROSS JOIN item_dates INDEXED BY item_dates_window_by_{index} "
    "WHERE family='records' AND collection_id=eligible.key AND window_pivot IS NOT NULL "
    f"AND window_pivot=pivot.value AND finishes_kind='{finish_kind}' AND finishes>=:{finish_bound}0 "
    f"AND starts_kind='{start_kind}' AND starts<:{start_bound}0"
    for role, index in (("starts", "start"), ("finishes", "finish"))
    for finish_kind, finish_bound in _DATE_KINDS for start_kind, start_bound in _DATE_KINDS
]
_RECORDS_UPCOMING = "row_id IN (" + " UNION ALL ".join((*_POINT_SEEKS, *_WINDOW_SEEKS)) + ")"


def _record_pivots(params: dict[str, Any]) -> dict[str, str]:
    days = {bound: date_index.day_number(params[f"{bound}0"]) for _, bound in _DATE_KINDS}
    pivots = sorted(set().union(*(date_index.window_pivots(day) for day in days.values())))
    ranges = {}
    for bound, day in days.items():
        ranges[f"finishes_{bound}_pivots"] = json.dumps([pivot for pivot in pivots if pivot <= day])
        ranges[f"starts_{bound}_pivots"] = json.dumps([pivot for pivot in pivots if pivot > day])
    return ranges
#: Each part by the number the part rules give it; the numbers are the agenda's order.
PART_NAMES = {1: "today", 2: "waiting", 3: "overdue", 4: "next_days", 5: ENDED, 6: OPEN}
# A date and a datetime of one day sort together as text; ties fall to the row.
_ORDER = "COALESCE(starts,due,finishes),row_id"


# --- reading --------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Row:
    part: int
    collection_id: str
    row_id: int
    state: str | None
    #: (value, kind) of starts, finishes and due, as the index stores them, until the row is served.
    dates: tuple[tuple[str | None, str | None], ...]
    title: str = ""
    starts: str | None = None
    ends: str | None = None
    due: str | None = None
    id: str | None = None
    label: str | None = None
    #: The row's item key, which an edit keeps; `id` adds the row's version to it.
    key: str | None = None
    #: The row's values of the fields that the read's `facts` named, as stored.
    facts: dict[str, Any] = field(default_factory=dict)
    #: The commit instant of the row's last write, read only with `facts`.
    changed_at: str | None = None


@dataclass(frozen=True, slots=True)
class Gap:
    """A collection whose rows the reading did not read, and why (`WARMING`, `BUSY` or `UNAVAILABLE`)."""

    reason: str
    collection_id: str
    title: str | None = None
    detail: str | None = None

    def phrase(self) -> str:
        """The collection as recall's block names it: its title and the cause, else its id."""
        name = self.title or self.collection_id
        return f"{name} ({self.detail})" if self.detail else name


@dataclass(slots=True)
class Reading:
    day: _Day
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys((*PARTS, ENDED), 0))
    rows: list[_Row] = field(default_factory=list)
    ended: list[str] = field(default_factory=list)
    #: The rows in a Records window left out as closed, by collection id.
    closed_by: dict[str, int] = field(default_factory=dict)
    #: How many rows each collection holds in the four row parts, by collection title.
    per: dict[str, int] = field(default_factory=dict)
    #: Each status with no readable class, with the plan that holds it: (status, collection id).
    statuses: list[tuple[str, str]] = field(default_factory=list)
    #: The collections whose rows were not read.
    gaps: list[Gap] = field(default_factory=list)
    undated: list[str] = field(default_factory=list)
    #: The plan collections this reading covered, so `limits` never calls them unread.
    plans: list[str] = field(default_factory=list)
    #: The rows with no status, such as areas, by plan collection id. No part holds them. Read with `open_rest`.
    no_status: dict[str, int] = field(default_factory=dict)
    #: Each part's exact count per collection, by (part number, collection id).
    slices: dict[tuple[int, str], int] = field(default_factory=dict)
    #: The collections read, by id: their admission and effective date declaration.
    sources: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    #: The Planning values that classified the plans' statuses; None when no plan was read.
    planning: Any = None
    #: The query error code that stopped a read by slice after its counts; None when nothing did.
    stop: str | None = None
    #: The slices that the stopped read did not title, in the order of the walk.
    untitled: list[tuple[int, str]] = field(default_factory=list)
    #: Each family's statement parameters, for a read by slice to reuse per slice.
    binds: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def closed(self) -> int:
        return sum(self.closed_by.values())


def undated(declaration) -> bool:
    """Whether a plan's effective date declaration gives its items neither a start nor a due date."""
    return declaration.starts is None and declaration.due is None


def _refusal_bucket(error: QueryError) -> str:
    return BUSY if error.code in {"QUERY_BUSY", "QUERY_TIMEOUT"} else UNAVAILABLE


def read(session, vault_root: Path, day: _Day, *, cap: int | None = None, open_rest: bool = False,
         by_slice: bool = False, facts: Callable[[Any], Sequence[str]] | None = None) -> Reading:
    """Every list, from one store snapshot. A collection that cannot be read is named, never counted as empty.

    By default the reading keeps recall's rows: `MAX_ROWS` live rows and `ENDED_TITLES` ended ones.
    `open_rest` also counts part `open` and each plan's rows with no status, so every plan row is accounted for.
    `by_slice` counts every part of every collection first, then titles the slices in the agenda's order until
    `cap` rows are titled; a session stop after the counts keeps the titled slices and names the rest (`stop`,
    `untitled`). `facts` names, per manifest, the fields whose values each titled row carries, with the time of
    the row's last write.
    """
    if by_slice != (cap is not None):
        raise ValueError("a read by slice takes a cap, and only a read by slice does")
    reading = Reading(day)
    if open_rest:
        reading.counts[OPEN] = 0
    with closing(session.connection.execute(
            "SELECT collection_id,ready,cause FROM item_date_state ORDER BY collection_id")) as cursor:
        states = cursor.fetchall()
    # A collection that needs the index and has no state row yet, as after an import, is warming too, never empty.
    states += [(collection_id, 0, date_index.UPGRADE) for collection_id in date_index.unseeded(session.connection)]
    plans: dict[str, Any] = {}
    records: dict[str, Any] = {}
    for collection_id, ready, cause in states:
        try:
            lookup = session.admit_lookup(collection_id, visit_rows=False)
        except QueryError as error:
            if by_slice and error.code in STOPS:
                # The session stopped, not this collection: a read by slice never calls it busy.
                raise
            if error.code != "COLLECTION_NOT_FOUND":
                reading.gaps.append(Gap(_refusal_bucket(error), collection_id))
            continue
        title = lookup.manifest.title
        declaration = date_index.effective(lookup.manifest)
        if declaration is None:
            continue
        is_plan = date_index.family(lookup.manifest) == date_index.PLANNING
        # Date index entries hold raw fields, so the collection proof must cover the whole row and schema.
        if not lookup.uniform or not lookup.plan.owner:
            route = "query_plan_items" if is_plan else "query_records"
            reading.gaps.append(Gap(UNAVAILABLE, collection_id, title,
                                    f"the full collection could not be released; use {route}"))
        elif not ready:
            reading.gaps.append(Gap(WARMING, collection_id, title, date_index.cause_text(cause)))
        elif is_plan:
            plans[collection_id] = (lookup, declaration)
        else:
            records[collection_id] = (lookup, declaration)
    if plans:
        _read_plans(session, vault_root, plans, reading, open_rest=open_rest, rows=not by_slice)
    if records:
        _read_records(session, records, reading, rows=not by_slice)
    if by_slice:
        _walk(session, reading, cap, facts)
        return reading
    # The order `_ORDER` reads in: the start, else the due date, else the end.
    reading.rows.sort(key=row_order)
    live = [row for row in reading.rows if row.part != 5][:MAX_ROWS]
    reading.rows = live + [row for row in reading.rows if row.part == 5][:ENDED_TITLES]
    _titles(session, reading, facts)
    return reading


def row_order(row: _Row) -> tuple:
    """A row's place in the agenda, as `_ORDER` sorts within a part."""
    return row.part, row.dates[0][0] or row.dates[2][0] or row.dates[1][0] or "", row.row_id


def _bind(day: _Day, **more: Any) -> dict[str, Any]:
    return {**day.params(), **more}


def _count(reading: Reading, part: int, collection_id: str, title: str, count: int) -> None:
    """Add one counted slice to its part, and recall's four row parts to the collection's total."""
    name = PART_NAMES[part]
    reading.counts[name] += count
    reading.slices[(part, collection_id)] = reading.slices.get((part, collection_id), 0) + count
    if name in PARTS:
        reading.per[title] = reading.per.get(title, 0) + count


_PLAN_BASE = ("FROM item_dates WHERE family='planning' AND collection_id IN (SELECT value FROM json_each(:ids)) "
              "AND status IN (SELECT value FROM json_each(:opened))")
_RECORDS_BASE = f"FROM item_dates WHERE {_RECORDS_UPCOMING}"
_SHUT = "COALESCE(status IN (SELECT value FROM json_each(:closed, '$.' || json_quote(collection_id))),0)"


def _read_plans(session, vault_root: Path, plans: dict[str, Any], reading: Reading, *, open_rest: bool,
                rows: bool) -> None:
    from .planning_values import PlanningValues, Unavailable

    values = PlanningValues(vault_root)
    try:
        opened = values.status_values(planning_class="open")
    except Unavailable:
        reading.gaps.extend(Gap(UNAVAILABLE, collection_id, lookup.manifest.title, "could not read plan statuses")
                            for collection_id, (lookup, _) in plans.items())
        return
    reading.planning = values
    reading.sources.update(plans)
    reading.plans.extend(lookup.manifest.title for lookup, _ in plans.values())
    reading.undated.extend(lookup.manifest.title for lookup, declaration in plans.values() if undated(declaration))
    conn = session.connection
    ids = json.dumps(list(plans))
    shared = _bind(reading.day, ids=ids, opened=json.dumps(list(opened)),
                   awaits=json.dumps(list(values.status_values(awaits=True))), rest=int(open_rest))
    reading.binds[date_index.PLANNING] = shared
    with closing(conn.execute(
            f"SELECT part,collection_id,COUNT(*) FROM (SELECT {_PLAN_PART} AS part,collection_id {_PLAN_BASE}) "
            "WHERE part IS NOT NULL GROUP BY part,collection_id", shared)) as cursor:
        for part, collection_id, count in cursor.fetchall():
            _count(reading, part, collection_id, plans[collection_id][0].manifest.title, count)
    if rows:
        with closing(conn.execute(
                f"SELECT part,{_COLUMNS} FROM (SELECT {_PLAN_PART} AS part,{_COLUMNS} {_PLAN_BASE}) "
                f"WHERE part BETWEEN 1 AND 4 ORDER BY part,{_ORDER} LIMIT {MAX_ROWS}", shared)) as cursor:
            reading.rows += [_row(found) for found in cursor.fetchall()]
        with closing(conn.execute(
                f"SELECT part,{_COLUMNS} FROM (SELECT {_PLAN_PART} AS part,{_COLUMNS} {_PLAN_BASE}) "
                f"WHERE part=5 ORDER BY {_ORDER} LIMIT {ENDED_TITLES}", shared)) as cursor:
            reading.rows += [_row(found) for found in cursor.fetchall()]
    # The statuses the registry could not give a class, each with its plan: every value it knows is read above
    # or closed. Each step of the walk seeks the next distinct status on the status index, so settled rows are
    # never visited one by one.
    known = set(values.status_values())
    with closing(conn.execute(
            "WITH RECURSIVE seen(cid,status) AS ("
            "SELECT ids.value,(SELECT MIN(status) FROM item_dates WHERE family='planning' AND collection_id=ids.value) "
            "FROM json_each(:ids) AS ids UNION ALL SELECT cid,(SELECT MIN(status) FROM item_dates "
            "WHERE family='planning' AND collection_id=seen.cid AND status>seen.status) FROM seen "
            "WHERE seen.status IS NOT NULL) "
            "SELECT status,cid FROM seen WHERE status IS NOT NULL", {"ids": ids})) as cursor:
        reading.statuses += sorted((name, cid) for name, cid in cursor if name not in known)
    if not open_rest:
        # Recall names no row with no status and does not count them, so its read stays as cheap as before.
        return
    # A row with no status, such as an area, has no delivery state: no part holds it, and it is no unknown status.
    with closing(conn.execute(
            "SELECT collection_id,COUNT(*) FROM item_dates WHERE family='planning' "
            "AND collection_id IN (SELECT value FROM json_each(:ids)) AND status IS NULL GROUP BY collection_id",
            {"ids": ids})) as cursor:
        reading.no_status.update(cursor.fetchall())


def _read_records(session, records: dict[str, Any], reading: Reading, *, rows: bool) -> None:
    closed = {cid: declaration.closed_states for cid, (_, declaration) in records.items()}
    shared = _bind(reading.day, closed=json.dumps(closed))
    shared.update(_record_pivots(shared))
    reading.sources.update(records)
    reading.binds[date_index.RECORDS] = shared
    with closing(session.connection.execute(
            f"SELECT part,collection_id,closed,COUNT(*) FROM "
            f"(SELECT {_RECORDS_PART} AS part,collection_id,{_SHUT} AS closed {_RECORDS_BASE}) "
            "WHERE part IS NOT NULL GROUP BY part,collection_id,closed", shared)) as cursor:
        for part, cid, shut_row, count in cursor:
            if shut_row:
                reading.closed_by[cid] = reading.closed_by.get(cid, 0) + count
            else:
                _count(reading, part, cid, records[cid][0].manifest.title, count)
    if rows:
        with closing(session.connection.execute(
                f"SELECT part,{_COLUMNS} FROM (SELECT {_RECORDS_PART} AS part,{_SHUT} AS closed,{_COLUMNS} "
                f"{_RECORDS_BASE}) WHERE part IS NOT NULL AND NOT closed ORDER BY part,{_ORDER} LIMIT {MAX_ROWS}",
                shared)) as cursor:
            reading.rows += [_row(found) for found in cursor]


def _row(found: Sequence[Any]) -> _Row:
    part, row_id, collection_id, status, starts, starts_kind, finishes, finishes_kind, due, due_kind = found
    return _Row(part, collection_id, row_id, status,
                ((starts, starts_kind), (finishes, finishes_kind), (due, due_kind)))


def _walk(session, reading: Reading, cap: int, facts) -> None:
    """Title the counted slices, part by part in the agenda's order and by collection id within a part, to ``cap``.

    The counts are exact before any row is titled. A deadline or the visit bound that stops the session keeps
    the slices already titled and names the rest in `untitled`; any other error raises.
    """
    order = sorted(reading.slices)
    for at, (part, collection_id) in enumerate(order):
        left = cap - len(reading.rows)
        if left <= 0:
            return
        try:
            rows = _slice(session, reading, part, collection_id, left)
            session.charge_visits(len(rows))
            _title(session, reading.day, collection_id, rows, facts)
        except (QueryError, sqlite3.Error) as error:
            reading.stop = _stop_code(session, error)
            if reading.stop is None:
                raise
            reading.untitled = order[at:]
            return
        reading.rows += rows


def _stop_code(session, error: Exception) -> str | None:
    """The `STOPS` code behind ``error``, else None.

    A statement that the deadline interrupts raises SQLite's error, and the session holds the query error behind it.
    """
    if isinstance(error, sqlite3.Error):
        try:
            session.check()
        except QueryError as cause:
            error = cause
    return error.code if isinstance(error, QueryError) and error.code in STOPS else None


def _slice(session, reading: Reading, part: int, collection_id: str, limit: int) -> list[_Row]:
    """The rows of one part of one collection, in the agenda's order, at most ``limit``."""
    lookup, declaration = reading.sources[collection_id]
    if date_index.family(lookup.manifest) == date_index.PLANNING:
        params = {**reading.binds[date_index.PLANNING], "ids": json.dumps([collection_id])}
        rows = f"SELECT part,{_COLUMNS} FROM (SELECT {_PLAN_PART} AS part,{_COLUMNS} {_PLAN_BASE}) WHERE part=:part"
    else:
        params = {**reading.binds[date_index.RECORDS],
                  "closed": json.dumps({collection_id: declaration.closed_states})}
        rows = (f"SELECT part,{_COLUMNS} FROM (SELECT {_RECORDS_PART} AS part,{_SHUT} AS closed,{_COLUMNS} "
                f"{_RECORDS_BASE}) WHERE part=:part AND NOT closed")
    with closing(session.connection.execute(f"{rows} ORDER BY {_ORDER} LIMIT :limit",
                                            {**params, "part": part, "limit": limit})) as cursor:
        return [_row(found) for found in cursor]


def _titles(session, reading: Reading, facts) -> None:
    """Title recall's kept rows, one statement per collection, then set the ended rows apart as titles."""
    by_collection: dict[str, list[_Row]] = {}
    for row in reading.rows:
        by_collection.setdefault(row.collection_id, []).append(row)
    for collection_id, rows in by_collection.items():
        _title(session, reading.day, collection_id, rows, facts)
    session.charge_visits(len(reading.rows))
    # The titles of the ended-but-open rows ride the block as a list; they are not rows of it.
    reading.ended = [row.title for row in reading.rows if row.part == 5 and row.title]
    reading.rows = [row for row in reading.rows if row.part != 5]


def _title(session, day: _Day, collection_id: str, rows: list[_Row], facts) -> None:
    """Read the rows' metadata, their admitted title fields and the fields `facts` names, in one statement."""
    lookup = session.admit_lookup(collection_id, visit_rows=False)
    manifest = lookup.manifest
    profile = date_index.effective(manifest)
    labels = [profile.label] if profile.label else list(manifest.schema.natural_key)
    wanted = (*labels, *(facts(manifest) if facts is not None else ()))
    names = tuple(dict.fromkeys(
        name for name in wanted if name in manifest.schema.fields and lookup.plan.admits_path(name)))
    title_names = tuple(name for name in labels if name in names)
    columns, source, decode, _ = reductions.scan_parts(session, collection_id, lookup.layout, names)
    # The row's last write of any kind, imports included: its transaction's commit instant.
    changed = "(SELECT committed_at FROM txns WHERE txn_id=i.updated_txn)" if facts is not None else "NULL"
    with closing(session.connection.execute(
            f"SELECT i.row_id,i.item_key,i.row_version,i.payload_hash,i.natural_key,{changed},{','.join(columns)} "
            f"FROM {source} WHERE i.collection_id=? AND i.row_id IN (SELECT value FROM json_each(?))",
            (collection_id, json.dumps([row.row_id for row in rows])),)) as cursor:
        stored = {row_id: (key, version, payload, natural, changed_at, decode(selected) if names else {})
                  for row_id, key, version, payload, natural, changed_at, *selected in cursor}
    for row in rows:
        if row.row_id not in stored:
            continue
        raw_key, version, payload, natural, changed_at, values = stored[row.row_id]
        parts = [str(values[name]) for name in title_names if values.get(name) is not None]
        row.title = " · ".join(parts) or (natural if profile.label is None and natural else "")
        row.key = typed_rows.decode_item_key(lookup.layout, raw_key)
        row.id = page_ids.part_id(row.key, tokens.item_version(collection_id, raw_key, version, payload))
        row.label = manifest.title
        row.facts = dict(values) if facts is not None else {}
        row.changed_at = changed_at
        (starts, starts_kind), (finishes, finishes_kind), (due, due_kind) = row.dates
        row.starts = day.local(starts, starts_kind)
        row.ends = day.local(finishes, finishes_kind)
        row.due = day.local(due, due_kind)


# --- the block ------------------------------------------------------------------------------------------------


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def size(block: dict[str, Any]) -> int:
    """The characters the block takes in a packet: its key, its body and the comma after it."""
    return len(f'"{KEY}":,') + len(_compact(block))


def counts_line(block: dict[str, Any]) -> str:
    """One plain sentence of the agenda's counts, for `user_summary` and the hook; the unknowns ride with it."""
    if not block.get("available", True):
        return "The agenda could not be read: " + str(block.get("reason") or "it is unavailable")
    counts = block.get("counts") or {}
    moving = [f"{counts.get(part, 0)} {label}" for part, label in (
        ("today", "today"), ("waiting", "waiting on someone"), ("overdue", "overdue"),
        ("next_days", f"in the next {HORIZON_DAYS} days"), (ENDED, "ended but still open")) if counts.get(part)]
    # A tiny cap drops the day's label first, so the sentence goes on without it rather than saying "None".
    heading = "Agenda for " + str(block["day"]) if block.get("day") else "Agenda"
    unchecked = block.get("unchecked") or {}
    if moving:
        line = heading + ": " + ", ".join(moving) + "."
    else:
        line = heading + ": no dated, waiting or overdue items found in the collections checked."
    if unchecked:
        line += " Not fully checked: " + "; ".join(
            f"{found} {name.replace('_', ' ')}" if isinstance(found, int)
            else f"{name.replace('_', ' ')} {', '.join(found)}" for name, found in unchecked.items()) + "."
    return line + " File collections, if present, were unchecked."


def _row_body(row: _Row) -> dict[str, Any]:
    # A window that ends where it starts shows its start alone here; the census serves both.
    ends = row.ends if row.dates[1][0] != row.dates[0][0] else None
    body = {"title": row.title, "in": row.label, "state": row.state, "starts": row.starts, "ends": ends,
            "due": row.due, "id": row.id}
    return {name: value for name, value in body.items() if value is not None and value != ""}


def block_for(reading: Reading, cap: int) -> dict[str, Any] | None:
    """The block, cut to ``cap`` serialized characters; its counts are a floor that rides past the cap."""
    def named(reason: str) -> list[str]:
        return [gap.phrase() for gap in reading.gaps if gap.reason == reason]

    unchecked = {name: sorted(set(found)) for name, found in (
        (WARMING, named(WARMING)), (BUSY, named(BUSY)), (UNAVAILABLE, named(UNAVAILABLE)),
        ("no_dates", reading.undated), ("unchecked_statuses", [name for name, _ in reading.statuses])) if found}
    rows = [row for row in reading.rows if row.part != 5]
    cut: dict[str, Any] = {}
    shown = {"names": True, "zeros": True, "flag": True, "day": True}

    def cut_rows() -> dict[str, Any]:
        """Rows the counts hold that the block does not show, and the collections they belong to."""
        kept: dict[str, int] = {}
        for row in rows:
            kept[row.label or ""] = kept.get(row.label or "", 0) + 1
        left = {title: held - kept.get(title, 0) for title, held in reading.per.items() if held > kept.get(title, 0)}
        return {"rows": sum(left.values()), "collections": sorted(left)} if left else {}

    def build() -> dict[str, Any]:
        block: dict[str, Any] = {}
        if shown["flag"]:
            block["available"] = True
        if shown["day"]:
            block["day"] = reading.day.label()
        block["counts"] = {part: count for part, count in reading.counts.items() if count or shown["zeros"]}
        if reading.plans:
            # The count keeps the number checked without claiming which plans those were.
            block["plans"] = sorted(reading.plans) if shown["names"] else len(reading.plans)
        if reading.closed:
            block["closed_left_out"] = reading.closed
        for part in PARTS:
            body = [_row_body(row) for row in rows if PART_NAMES[row.part] == part]
            if body:
                block[part] = body
        if reading.ended and shown["names"]:
            block[ENDED] = reading.ended[:ENDED_TITLES]
        if unchecked:
            block["unchecked"] = ({name: found for name, found in unchecked.items()} if shown["names"]
                                  else {name: len(found) for name, found in unchecked.items()})
        cut.clear()
        cut.update(cut_rows())
        if cut:
            block["cut"] = dict(cut)
            if not shown["names"]:
                block["cut"]["collections"] = len(cut["collections"])
        return block

    block = build()
    if size(block) > cap:
        # Counts first: every list of names collapses to its count before a dated row goes.
        shown["names"] = False
        block = build()
    while size(block) > cap and rows:
        rows.pop()
        block = build()
    # Last resorts at a tiny cap, each dropping a word the reader can do without before any count goes:
    # the day, the zero counts (an absent part is nothing found), then the available flag (absent is not false).
    for flag in ("day", "zeros", "flag"):
        if size(block) <= cap:
            break
        shown[flag] = False
        block = build()
        if "cut" in block and size(block) > cap:
            block["cut"] = {"rows": block["cut"]["rows"]}
    if size(block) > cap:
        block.pop("plans", None)  # Keep the counts, omitted rows and coverage before optional plan metadata.
    # The floor: counts and what went unchecked ride even past the cap, since a missing block reads as an empty day.
    return block


def unavailable_block(reason: str) -> dict[str, Any]:
    return {"available": False, "reason": reason}


# --- the recall hooks -------------------------------------------------------------------------------------------


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def prepare(vault_root: Path, requested_chars: int) -> dict[str, Any] | None:
    """The agenda block for the owner, sized to its reserve, or None when the caller gets no block. Never raises.

    It reads the store before the packet body is built, so its characters come out of the body's budget and a
    full map cannot starve it. The caller attaches the result with `attach` after the body.
    """
    from .collection_store import ownership
    from .governance.egress import effective_principal
    from .governance.raw_protection import is_owner

    who = effective_principal()
    if not is_owner(who):
        return None
    try:
        root = Path(vault_root)
        store = connection.store_path(root)
        store_exists = store.exists()
        # A file-only vault has no agenda, even if the boundary would withhold one from a store vault.
        if not store_exists and ownership.file_only(root):
            return None
        why_not = withheld(root, who)
        if why_not is not None:
            return unavailable_block(_UNAVAILABLE_CEILING if why_not == CEILING else _UNAVAILABLE_BOUNDARY)
        if not store_exists:
            return unavailable_block(_UNAVAILABLE_STORE)
        cap = max(requested_chars // RESERVE_SHARE, 0)
        day = local_day(root, _now())
        with runtime.read_session(root, store, limits=runtime.QueryLimits(profile="records")) as session:
            reading = read(session, root, day)
        return block_for(reading, cap)
    except QueryError as error:
        log.debug("agenda: the store could not be read: %s", error)
        return unavailable_block(_UNAVAILABLE_STORE)
    except Exception:  # noqa: BLE001 - an optional block never breaks an activation
        # A warning, not debug: the block already tells the reader, and an unexpected failure must reach the operator.
        log.warning("agenda: unavailable for this packet", exc_info=True)
        return unavailable_block(_UNAVAILABLE_STORE)


def reserve(block: dict[str, Any] | None) -> int:
    """The characters the packet body must leave for ``block``."""
    return size(block) if block else 0


def attach(packet: dict[str, Any], block: dict[str, Any] | None) -> None:
    """Add the prepared block to a served packet, charged to its budget; a withheld packet carries none."""
    if not block:
        return
    from . import context_views

    packet[KEY] = block
    context_views.count_attached(packet, size(block))
