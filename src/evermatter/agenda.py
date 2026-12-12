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
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Sequence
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

_UNAVAILABLE_CEILING = "The connector's access ceiling withholds the owner's plans and records from this connection."
_UNAVAILABLE_BOUNDARY = "The access boundary could not be read, so the agenda was not read."
_UNAVAILABLE_STORE = "The collection store could not be read this time."


# --- who may read ---------------------------------------------------------------------------------------------


def _restricted_reason(vault_root: Path, who: RequestPrincipal) -> str:
    """Return the reason an owner's agenda is withheld, or an empty string when it can be read."""
    from .governance import connector_boundary, raw_protection

    try:
        if not connector_boundary.unrestricted(vault_root, who, report_unreadable=True):
            return _UNAVAILABLE_CEILING
        if not raw_protection.has_unrestricted_access(vault_root, who, report_unreadable=True):
            return _UNAVAILABLE_BOUNDARY
    except Exception:  # noqa: BLE001 - an unreadable boundary is a visible state, never a silent block
        log.debug("agenda: the access boundary could not be read", exc_info=True)
        return _UNAVAILABLE_BOUNDARY
    return ""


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


def _day(vault_root: Path, now: dt.datetime) -> _Day:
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
              f"WHEN {_ENDED} THEN 5 END")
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
_PART_NAMES = {1: "today", 2: "waiting", 3: "overdue", 4: "next_days", 5: ENDED}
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


@dataclass(slots=True)
class Reading:
    day: _Day
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys((*PARTS, ENDED), 0))
    rows: list[_Row] = field(default_factory=list)
    ended: list[str] = field(default_factory=list)
    closed: int = 0
    #: How many rows each collection holds in the four row parts, by collection title.
    per: dict[str, int] = field(default_factory=dict)
    statuses: list[str] = field(default_factory=list)
    warming: list[str] = field(default_factory=list)
    busy: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)
    undated: list[str] = field(default_factory=list)
    #: The plan collections this reading covered, so `limits` never calls them unread.
    plans: list[str] = field(default_factory=list)


def _refusal_bucket(error: QueryError) -> str:
    return "busy" if error.code in {"QUERY_BUSY", "QUERY_TIMEOUT"} else "unavailable"


def read(session, vault_root: Path, day: _Day) -> Reading:
    """Every list, from one store snapshot. A collection that cannot be read is named, never counted as empty."""
    reading = Reading(day)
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
            if error.code != "COLLECTION_NOT_FOUND":
                getattr(reading, _refusal_bucket(error)).append(collection_id)
            continue
        title = lookup.manifest.title
        declaration = date_index.effective(lookup.manifest)
        if declaration is None:
            continue
        is_plan = date_index.family(lookup.manifest) == date_index.PLANNING
        # Date index entries hold raw fields, so the collection proof must cover the whole row and schema.
        if not lookup.uniform or not lookup.plan.owner:
            route = "query_plan_items" if is_plan else "query_records"
            reading.unavailable.append(f"{title} (the full collection could not be released; use {route})")
        elif not ready:
            reading.warming.append(f"{title} ({date_index.cause_text(cause)})")
        elif is_plan:
            plans[collection_id] = (lookup, declaration)
        else:
            records[collection_id] = (lookup, declaration)
    if plans:
        _read_plans(session, vault_root, plans, reading)
    if records:
        _read_records(session, records, reading)
    # The order `_ORDER` reads in: the start, else the due date, else the end.
    reading.rows.sort(key=lambda row: (row.part, row.dates[0][0] or row.dates[2][0] or row.dates[1][0] or "",
                                       row.row_id))
    live = [row for row in reading.rows if row.part != 5][:MAX_ROWS]
    reading.rows = live + [row for row in reading.rows if row.part == 5][:ENDED_TITLES]
    _titles(session, reading)
    return reading


def _bind(day: _Day, **more: Any) -> dict[str, Any]:
    return {**day.params(), **more}


def _read_plans(session, vault_root: Path, plans: dict[str, Any], reading: Reading) -> None:
    from .planning_values import PlanningValues, Unavailable

    values = PlanningValues(vault_root)
    try:
        opened = values.status_values(planning_class="open")
    except Unavailable:
        reading.unavailable.extend(f"{lookup.manifest.title} (could not read plan statuses)" for lookup, _ in plans.values())
        return
    reading.plans.extend(lookup.manifest.title for lookup, _ in plans.values())
    reading.undated.extend(lookup.manifest.title for lookup, declaration in plans.values()
                           if declaration.starts is None and declaration.due is None)
    conn = session.connection
    ids = json.dumps(list(plans))
    shared = _bind(reading.day, ids=ids, opened=json.dumps(list(opened)),
                   awaits=json.dumps(list(values.status_values(awaits=True))))
    base = ("FROM item_dates WHERE family='planning' AND collection_id IN (SELECT value FROM json_each(:ids)) "
            "AND status IN (SELECT value FROM json_each(:opened))")
    with closing(conn.execute(
            f"SELECT part,collection_id,COUNT(*) FROM (SELECT {_PLAN_PART} AS part,collection_id {base}) "
            "WHERE part IS NOT NULL GROUP BY part,collection_id", shared)) as cursor:
        for part, collection_id, count in cursor.fetchall():
            reading.counts[_PART_NAMES[part]] += count
            if part != 5:
                title = plans[collection_id][0].manifest.title
                reading.per[title] = reading.per.get(title, 0) + count
    with closing(conn.execute(
            f"SELECT part,{_COLUMNS} FROM (SELECT {_PLAN_PART} AS part,{_COLUMNS} {base}) "
            f"WHERE part BETWEEN 1 AND 4 ORDER BY part,{_ORDER} LIMIT {MAX_ROWS}", shared)) as cursor:
        reading.rows += [_row(found) for found in cursor.fetchall()]
    with closing(conn.execute(
            f"SELECT part,{_COLUMNS} FROM (SELECT {_PLAN_PART} AS part,{_COLUMNS} {base}) "
            f"WHERE part=5 ORDER BY {_ORDER} LIMIT {ENDED_TITLES}", shared)) as cursor:
        reading.rows += [_row(found) for found in cursor.fetchall()]
    # The status classes the registry could not give: every value it knows is read above or closed. Each step of
    # the walk seeks the next distinct status on the status index, so settled rows are never visited one by one.
    known = set(values.status_values())
    with closing(conn.execute(
            "WITH RECURSIVE seen(cid,status) AS ("
            "SELECT ids.value,(SELECT MIN(status) FROM item_dates WHERE family='planning' AND collection_id=ids.value) "
            "FROM json_each(:ids) AS ids UNION ALL SELECT cid,(SELECT MIN(status) FROM item_dates "
            "WHERE family='planning' AND collection_id=seen.cid AND status>seen.status) FROM seen "
            "WHERE seen.status IS NOT NULL) "
            "SELECT DISTINCT status FROM seen WHERE status IS NOT NULL UNION ALL SELECT '' WHERE EXISTS("
            "SELECT 1 FROM item_dates WHERE family='planning' AND collection_id IN (SELECT value FROM json_each(:ids)) "
            "AND status IS NULL)", {"ids": ids})) as cursor:
        unknown = {name for (name,) in cursor if name not in known}
    reading.statuses += [name or "(none)" for name in sorted(unknown)[:8]]


def _read_records(session, records: dict[str, Any], reading: Reading) -> None:
    closed = {cid: declaration.closed_states for cid, (_, declaration) in records.items()}
    shared = _bind(reading.day, closed=json.dumps(closed))
    shared.update(_record_pivots(shared))
    base = f"FROM item_dates WHERE {_RECORDS_UPCOMING}"
    shut = "COALESCE(status IN (SELECT value FROM json_each(:closed, '$.' || json_quote(collection_id))),0)"
    with closing(session.connection.execute(
            f"SELECT part,collection_id,closed,COUNT(*) FROM "
            f"(SELECT {_RECORDS_PART} AS part,collection_id,{shut} AS closed {base}) "
            "WHERE part IS NOT NULL GROUP BY part,collection_id,closed", shared)) as cursor:
        for part, cid, shut_row, count in cursor:
            if shut_row:
                reading.closed += count
            else:
                reading.counts[_PART_NAMES[part]] += count
                title = records[cid][0].manifest.title
                reading.per[title] = reading.per.get(title, 0) + count
    with closing(session.connection.execute(
            f"SELECT part,{_COLUMNS} FROM (SELECT {_RECORDS_PART} AS part,{shut} AS closed,{_COLUMNS} {base}) "
            f"WHERE part IS NOT NULL AND NOT closed ORDER BY part,{_ORDER} LIMIT {MAX_ROWS}", shared)) as cursor:
        reading.rows += [_row(found) for found in cursor]


def _row(found: Sequence[Any]) -> _Row:
    part, row_id, collection_id, status, starts, starts_kind, finishes, finishes_kind, due, due_kind = found
    return _Row(part, collection_id, row_id, status,
                ((starts, starts_kind), (finishes, finishes_kind), (due, due_kind)))


def _titles(session, reading: Reading) -> None:
    """Read the kept rows' metadata and admitted title fields in one query per source relation."""
    day = reading.day
    by_collection: dict[str, list[_Row]] = {}
    for row in reading.rows:
        by_collection.setdefault(row.collection_id, []).append(row)
    for collection_id, rows in by_collection.items():
        lookup = session.admit_lookup(collection_id, visit_rows=False)
        manifest = lookup.manifest
        profile = date_index.effective(manifest)
        names = [profile.label] if profile.label else list(manifest.schema.natural_key)
        names = tuple(name for name in names if name in manifest.schema.fields and lookup.plan.admits_path(name))
        columns, source, decode, _ = reductions.scan_parts(session, collection_id, lookup.layout, names)
        with closing(session.connection.execute(
                f"SELECT i.row_id,i.item_key,i.row_version,i.payload_hash,i.natural_key,{','.join(columns)} "
                f"FROM {source} WHERE i.collection_id=? AND i.row_id IN (SELECT value FROM json_each(?))",
                (collection_id, json.dumps([row.row_id for row in rows])),)) as cursor:
            stored = {row_id: (key, version, payload, natural, decode(selected) if names else {})
                      for row_id, key, version, payload, natural, *selected in cursor}
        for row in rows:
            if row.row_id not in stored:
                continue
            raw_key, version, payload, natural, values = stored[row.row_id]
            parts = [str(values[name]) for name in names if values.get(name) is not None]
            row.title = " · ".join(parts) or (natural if profile.label is None and natural else "")
            key = typed_rows.decode_item_key(lookup.layout, raw_key)
            row.id = page_ids.part_id(key, tokens.item_version(collection_id, raw_key, version, payload))
            row.label = manifest.title
            (starts, starts_kind), (finishes, finishes_kind), (due, due_kind) = row.dates
            row.starts = day.local(starts, starts_kind)
            row.ends = day.local(finishes, finishes_kind) if finishes != starts else None
            row.due = day.local(due, due_kind)
    session.charge_visits(len(reading.rows))
    # The titles of the ended-but-open rows ride the block as a list; they are not rows of it.
    reading.ended = [row.title for row in reading.rows if row.part == 5 and row.title]
    reading.rows = [row for row in reading.rows if row.part != 5]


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
    body = {"title": row.title, "in": row.label, "state": row.state, "starts": row.starts, "ends": row.ends,
            "due": row.due, "id": row.id}
    return {name: value for name, value in body.items() if value is not None and value != ""}


def block_for(reading: Reading, cap: int) -> dict[str, Any] | None:
    """The block, cut to ``cap`` serialized characters; its counts are a floor that rides past the cap."""
    unchecked = {name: sorted(set(found)) for name, found in (
        ("warming", reading.warming), ("busy", reading.busy), ("unavailable", reading.unavailable),
        ("no_dates", reading.undated), ("unchecked_statuses", reading.statuses)) if found}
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
            body = [_row_body(row) for row in rows if _PART_NAMES[row.part] == part]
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
        return block

    block = build()
    while size(block) > cap and rows:
        rows.pop()
        block = build()
    if size(block) > cap:
        # Counts first: every list of names collapses to its count before anything else goes.
        shown["names"] = False
        block = build()
    if size(block) > cap and "collections" in cut:
        # A name list that no longer fits becomes its count, after every other list has.
        block["cut"] = {"rows": cut["rows"], "collections": len(cut["collections"])}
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
        why_not = _restricted_reason(root, who)
        if why_not:
            return unavailable_block(why_not)
        if not store_exists:
            return unavailable_block(_UNAVAILABLE_STORE)
        cap = max(requested_chars // RESERVE_SHARE, 0)
        day = _day(root, _now())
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
