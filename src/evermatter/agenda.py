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

Part `agreed_undated` holds the owner's agreed plan items with no date from today on, as each plan's `follow_up`
says who the owner is and the registry says which commitment values are agreed. Recall serves three of them, drawn
by a hash of the day, and names what it could not decide in the part's `gaps`.

Recall also marks up to three dated plan rows with `raise`, out of those whose end or due day is past or in the next
seven days and that are not put off: the two nearest to today, and one drawn of the others by the hash of the day, so
that a plan with a task on each day still brings up the rest. The draw takes an item that ends first (`_ENDING`: it has
a day to act by and a last day), then the other coming ones, and a past one only when no other is left. `raise_rule` says what the agent does with them, and the line in `raise` names those that a cut leaves out.

The census (`agenda_census`) reads the same parts through `read`, with part `open` for the open plan items that
no other part holds, slice by slice up to its own cap.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import call_spans, page_ids, time_zone_setting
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
#: The undated part never takes a dated row's room. When the dated rows leave less than these tenths of the agenda's
#: reserve, the part gets them on top of it, so a busy day neither hides its rows nor drops every follow-up. They
#: hold `move`, one row and the owner ask for one plan at the default budget, in the block and in the hook's lines.
FOLLOW_UP_TENTHS = 7
#: The days after today that `next_days` covers.
HORIZON_DAYS = 7
#: The titles `ended_open` lists before it is only a count.
ENDED_TITLES = 3
#: The parts in the order a row meets them. These are this block's own fixed output keys, not a vault vocabulary.
PARTS = ("today", "waiting", "overdue", "next_days")  # nosemgrep: ep-word-set -- the block's own closed part names
ENDED = "ended_open"
#: The owner's agreed plan items that hold no date from today on. Recall and the census both count it.
AGREED_UNDATED = "agreed_undated"
#: The rows `agreed_undated` serves in recall, drawn in the day's hash order.
AGREED_ROWS = 3
#: The dated plan rows that recall marks with `raise`: so many of the nearest to today, then so many drawn of the rest.
RAISED_NEAREST = 2
RAISED_DRAWN = 1
RAISED_ROWS = RAISED_NEAREST + RAISED_DRAWN
#: Open plan items that no other part holds. Only the census read (`read`'s `census_cap`) counts them.
OPEN = "open"
#: What the part tells the agent to do with its rows, beside a row that shows.
MOVE = ("Raise these once per conversation, never in a crisis turn or an autonomous or agent-only session. Record "
        "their choice: done, dropped, or put off to a date or period they name, in deferred_until and deferral_note "
        "(their words), or the fields the plan's follow_up names for them. Asked to stop reminders, ask which of the "
        "three. If they say not now, name no date, or are unclear, write nothing, not even a placeholder date.")
#: The rule that rides with the count when no row shows. The whole rule beside no row pushed a small reply past its
#: own limit, and a count the agent cannot name needs only the turns where it must stay silent.
MOVE_ALONE = "Never raise these in a crisis turn or an autonomous or agent-only session."
#: What the agent does with the rows marked `raise`. It rides once beside them, so it stays short.
RAISE_RULE = ("Name the items marked raise once per conversation, together in one line, also when the person asks about "
              "something else. Never in a crisis turn or an autonomous or agent-only session. With agreed_undated "
              "rows, name three items at most, marked ones first. Done or not wanted: set that status. Put off to a "
              "day: write it to deferred_until, or the field the plan's follow_up names for it, and leave the item's "
              "date. \"Not now\" with no day: write nothing.")
#: How the line in `raise` begins, beside `raise_rule` and without it. Only the end of a beginning holds ": ", so that
#: `raise_line` can take one off again.
RAISE_MORE = "Also marked raise, with no room for a row: "
RAISE_ALONE = ("Tell the person once per conversation, whatever the topic, never in a crisis turn or an autonomous or "
               "agent-only session: ")
#: The characters of a title in that line.
RAISE_TITLE = 60
#: The line goes when the agenda with it would take more than this many times its reserve, so a small reply keeps room.
RAISE_LINE_SHARES = RESERVE_SHARE - 1
#: At most this many plan titles name themselves in `declare`; the rest are counted.
DECLARE_TITLES = 5


def declare_line(titles: list[str]) -> str:
    """What the part tells the agent when plans do not say whose agreed items are the owner's.

    Without an answer those plans' items never come up, and only the person can say which owner values mean them.
    The guard rides in the line itself: a hook client or a session that never opens the skill reference still
    reads it. Titles are the owner's own text, so each is JSON-quoted and cannot read as part of the rule.
    """
    named = ", ".join(json.dumps(title, ensure_ascii=False) for title in titles[:DECLARE_TITLES])
    more = len(titles) - DECLARE_TITLES
    plans = named + (f" and {more} more plan{'s' if more > 1 else ''}" if more > 0 else "")
    return (f"Ask the person once whether the agreed items in {plans} are theirs and which owner values mean them, "
            "never in a crisis turn. In an autonomous or agent-only session do not ask, not even in your report. "
            "Record only their answer, in "
            "each plan's follow_up with plans.revise; never decide it yourself.")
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

        days = {"w": -HORIZON_DAYS, "0": 0, "1": 1, "8": HORIZON_DAYS + 1}
        return ({f"d{name}": (self.today + dt.timedelta(days=offset)).isoformat() for name, offset in days.items()}
                | {f"t{name}": instant(offset) for name, offset in days.items()})

    def label(self) -> str:
        if self.zone_name:
            return f"{self.today.isoformat()} in {self.zone_name}"
        return f"{self.today.isoformat()}, the UTC date: {self.why_utc or 'no time zone is set'}"

    def local(self, value: str | None, kind: str | None) -> str | None:
        """A stored value as the owner reads it: a date as is, an instant in the owner's zone to the minute."""
        if value is None or kind != "datetime":
            return value
        return dt.datetime.fromisoformat(value).astimezone(self.zone).isoformat(timespec="minutes")

    def day(self, value: str) -> str:
        """The local day that a stored instant falls on."""
        at = dt.datetime.fromisoformat(value)
        try:
            at = at.astimezone(self.zone)
        except OverflowError:
            pass  # An instant at the edge of the calendar keeps its UTC day.
        return at.date().isoformat()

    def near(self, value: str) -> int:
        """`_near` of a stored instant, by the local day that it falls on."""
        away = (dt.date.fromisoformat(self.day(value)) - self.today).days
        return 2 * abs(away) + (away < 0)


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


# The bounds are days: 0 is today, 1 tomorrow, 8 the day after the seventh day ahead, w the seventh day back.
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

#: The numbers of the parts after the four dated row parts (1 to 4), in the agenda's order.
_ENDED_PART = 5
_AGREED_PART = 6
_OPEN_PART = 7

# --- agreed_undated: what `follow` says of a row that no dated part holds. These are this module's own tokens.
_LISTED = "listed"
_PUT_OFF = "put_off"
_UNDECLARED = "undeclared"
_UNKNOWN = "unknown"
# `_from` is NULL for a role with no date kind, and NOT NULL is NULL, so COALESCE reads "no date" as no date.
_NO_DATE_AHEAD = (f"NOT COALESCE({_from('starts', 'starts_kind', '0')} OR {_from('finishes', 'finishes_kind', '0')} "
                  f"OR {_from('due', 'due_kind', '0')}, 0)")
# A deferral holds the row back until its day: in force when its day is tomorrow or later.
_DEFERRED = f"COALESCE({_from('deferred', 'deferred_kind', '1')}, 0)"
# The plan's stance on the row's owner (`follow_up.vault_owner`, `vault_owner_default`): 1 the owner's, 0 someone
# else's, NULL when the plan does not say. The lists are bound flat, so SQLite builds each one once per statement.
_STANCE = ("(CASE WHEN collection_id IN (SELECT value FROM json_each(:nobody)) THEN 0 "
           "WHEN follow_owner IS NULL THEN "
           "CASE WHEN collection_id IN (SELECT value FROM json_each(:defaulted)) THEN 1 END "
           "WHEN (collection_id,follow_owner) IN (SELECT json_extract(value,'$[0]'),json_extract(value,'$[1]') "
           "FROM json_each(:owned)) THEN 1 "
           "WHEN collection_id IN (SELECT value FROM json_each(:listing)) THEN 0 END)")
# Someone else's row comes before an unknown commitment, so a legacy value on another's row names no gap. The
# stance is the CASE operand (2 for "the plan does not say"), so SQLite evaluates it once per row, not once per test.
_COMMITMENT = ("WHEN commitment NOT IN (SELECT value FROM json_each(:known)) THEN '" + _UNKNOWN + "' "
               "WHEN commitment NOT IN (SELECT value FROM json_each(:agreed)) THEN NULL ")
_FOLLOW = (f"CASE WHEN commitment IS NOT NULL AND {_NO_DATE_AHEAD} THEN CASE COALESCE({_STANCE},2) WHEN 0 THEN NULL "
           f"WHEN 2 THEN CASE {_COMMITMENT}ELSE '{_UNDECLARED}' END "
           f"ELSE CASE {_COMMITMENT}WHEN {_DEFERRED} THEN '{_PUT_OFF}' ELSE '{_LISTED}' END END END")

# --- the rows to raise ---
_FAR = 1 << 40  # Farther than any day, for a role that gives a row no mark.


def _near(column: str, kind: str) -> str:
    """How near a past or coming day is to today: twice the days between them, and one more for a past day.

    So of two days equally near, the one ahead comes first, and an odd number is a past day. An instant takes its local
    day from `_Day.near`.
    """
    away = f"julianday({column})-julianday(:d0)"
    return (f"IFNULL(CASE WHEN {_before(column, kind, '8')} THEN CASE {kind} WHEN 'date' "
            f"THEN 2*ABS({away})+({column}<:d0) ELSE evermatter_agenda_near({column}) END END,{_FAR})")


_NEAREST = f"MIN({_near('finishes', 'finishes_kind')},{_near('due', 'due_kind')})"


def _local(column: str, kind: str) -> str:
    return f"CASE {kind} WHEN 'date' THEN {column} WHEN 'datetime' THEN evermatter_agenda_day({column}) END"


# An item that ends: its end is the day to act by, and its due day, read from another field, the last day. A plan that
# reads both roles from one field is not in `paired`, or each of its tasks would end.
_ENDING = ("(collection_id IN (SELECT value FROM json_each(:paired)) AND starts IS NULL AND finishes IS NOT NULL "
           f"AND due IS NOT NULL AND {_local('due', 'due_kind')}>={_local('finishes', 'finishes_kind')})")
_LAST_AHEAD = f"(ending AND {_from('due', 'due_kind', '0')})"
# The two nearest: of equal days an item that ends, as long as its last day has not passed, then the one ahead.
_BY_NEAREST = f"CAST(near AS INTEGER)/2,NOT {_LAST_AHEAD},near%2,row_id"
# Whom the draw asks first: what ends in its week, what ends and was not acted on last week, the coming rest, the past.
_DRAW_GROUP = (f"CASE WHEN ending AND ({_between('finishes', 'finishes_kind', '0', '8')} "
               f"OR {_between('due', 'due_kind', '0', '8')}) THEN 0 "
               f"WHEN {_LAST_AHEAD} AND {_between('finishes', 'finishes_kind', 'w', '0')} THEN 1 ELSE 2+near%2 END")

_COLUMNS = "row_id,collection_id,status,starts,starts_kind,finishes,finishes_kind,due,due_kind"
# Parts 1 to 5, shared by both part expressions so the dated statements and the count can never disagree.
_DATED_BRANCHES = (f"WHEN {_ON_TODAY} OR {_DEADLINE_TODAY} THEN 1 "
                   "WHEN status IN (SELECT value FROM json_each(:awaits)) THEN 2 "
                   f"WHEN {_OVERDUE} OR {_DEADLINE_PAST} THEN 3 WHEN {_IN_NEXT_DAYS} OR {_DEADLINE_NEXT} THEN 4 "
                   f"WHEN {_ENDED} THEN {_ENDED_PART}")
_PLAN_PART = (f"CASE {_DATED_BRANCHES} WHEN ({_FOLLOW})='{_LISTED}' THEN {_AGREED_PART} "
              f"WHEN :rest THEN {_OPEN_PART} END")
# Parts 1 to 5 only: the dated and ended statements keep no other part, so classifying follow-ups there is waste.
_DATED_PART = f"CASE {_DATED_BRANCHES} END"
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
PART_NAMES = {1: "today", 2: "waiting", 3: "overdue", 4: "next_days", _ENDED_PART: ENDED,
              _AGREED_PART: AGREED_UNDATED, _OPEN_PART: OPEN}
# A date and a datetime of one day sort together as text; ties fall to the row. Recall sorts an item that ends by its
# day to act by.
_ORDER = "COALESCE(starts,due,finishes),row_id"
_RECALL_ORDER = "COALESCE(starts,CASE WHEN ending THEN finishes END,due,finishes),row_id"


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
    #: An `agreed_undated` row's indexed deferral, which has passed; None when it holds none.
    deferred: str | None = None
    #: The passed deferral's day and words as the row holds them, served when the plan declares both fields.
    deferral: tuple[Any, Any] | None = None
    #: Whether the agent names this dated plan row unasked.
    raised: bool = False
    #: Whether it ends (`_ENDING`): it is served with its end as `due` and its due day as `ends`. Only recall asks.
    ending: bool = False

    def show_dates(self, day: _Day) -> None:
        """Set the dates that the row is served with."""
        self.starts, self.ends, self.due = (day.local(*stored) for stored in self.dates)
        if self.ending:
            self.ends, self.due = self.due, self.ends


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
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys((*PARTS, ENDED, AGREED_UNDATED), 0))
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
    #: The rows with no status, such as areas, by plan collection id. No part holds them. Only the census
    #: read counts them.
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
    #: The owner's agreed items with no date whose deferral is in force: counted, never listed.
    put_off: int = 0
    #: The agreed items with no date whose plan does not say whether they are the owner's, by plan title.
    undeclared: dict[str, int] = field(default_factory=dict)
    #: The plans among them that declare neither owner key, which `declare` asks about. A plan that declares one has
    #: its answer: its other items stay a counted gap, so the person does not get the same question again.
    unanswered: set[str] = field(default_factory=set)
    #: The items with no date whose commitment value the registry does not hold and that could be the owner's.
    unknown_commitment: int = 0
    #: The titles of the Records collections that declare `follow_up`, whose rows no part reads.
    in_records: list[str] = field(default_factory=list)
    #: The agreed commitment values and the open statuses that await no one, for the part's ready `read` call.
    agreed_values: list[str] = field(default_factory=list)
    open_statuses: list[str] = field(default_factory=list)

    @property
    def closed(self) -> int:
        return sum(self.closed_by.values())


def undated(declaration) -> bool:
    """Whether a plan's effective date declaration gives its items neither a start nor a due date."""
    return declaration.starts is None and declaration.due is None


def _refusal_bucket(error: QueryError) -> str:
    return BUSY if error.code in {"QUERY_BUSY", "QUERY_TIMEOUT"} else UNAVAILABLE


def read(session, vault_root: Path, day: _Day, *, census_cap: int | None = None,
         facts: Callable[[Any], Sequence[str]] | None = None) -> Reading:
    """Every list, from one store snapshot. A collection that cannot be read is named, never counted as empty.

    By default the reading keeps recall's rows: `MAX_ROWS` live rows and `ENDED_TITLES` ended ones.
    `census_cap` makes it the census read. That read also counts part `open` and each plan's rows with no status,
    so every plan row is accounted for. It counts every part of every collection first, then titles the slices in
    the agenda's order until `census_cap` rows are titled; a session stop after the counts keeps the titled slices
    and names the rest (`stop`, `untitled`). `facts` names, per manifest, the fields whose values each titled row
    carries, with the time of the row's last write.
    """
    census = census_cap is not None
    reading = Reading(day)
    if census:
        reading.counts[OPEN] = 0
    with closing(session.connection.execute(
            "SELECT collection_id,ready,cause FROM item_date_state ORDER BY collection_id")) as cursor:
        states = cursor.fetchall()
    # A collection that needs the index and has no state row yet, as after an import, is warming too, never empty.
    states += [(collection_id, 0, date_index.UPGRADE) for collection_id in date_index.unseeded(session.connection)]
    plans: dict[str, Any] = {}
    records: dict[str, Any] = {}
    for collection_id, ready, cause in states:
        lookup = _admit(session, reading, collection_id, census=census)
        if lookup is None:
            continue
        title = lookup.manifest.title
        is_plan = date_index.family(lookup.manifest) == date_index.PLANNING
        if not is_plan and _declares_follow_up(lookup.manifest):
            reading.in_records.append(title)
        declaration = date_index.effective(lookup.manifest)
        if declaration is None:
            continue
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
        _read_plans(session, vault_root, plans, reading, census=census)
    if records:
        _read_records(session, records, reading, rows=not census)
    if census:
        _walk(session, reading, census_cap, facts)
        return reading
    # A Records collection with `follow_up` and no `dated` has no state row; recall names it all the same.
    for collection_id in date_index.follow_ups_in_records(session.connection):
        lookup = _admit(session, reading, collection_id, census=census)
        if lookup is not None and _declares_follow_up(lookup.manifest):
            reading.in_records.append(lookup.manifest.title)
    # The order `_ORDER` reads in: the start, else the due date, else the end.
    reading.rows.sort(key=row_order)
    live = _keep([row for row in reading.rows if row.part < _ENDED_PART], MAX_ROWS)
    ended = [row for row in reading.rows if row.part == _ENDED_PART][:ENDED_TITLES]
    # The part keeps its own rows, apart from the dated cap: a new day draws a new three, and nothing is stored.
    agreed = sorted((row for row in reading.rows if row.part == _AGREED_PART),
                    key=lambda row: (_draw(reading.day.today.isoformat(), row.row_id), row.row_id))
    reading.rows = live + ended + agreed
    _titles(session, reading, facts)
    return reading


def _keep(rows: list[_Row], limit: int) -> list[_Row]:
    """The rows left when ``limit`` cuts them from the end: those without a mark, those with one, those that end."""
    kept = list(rows)
    while len(kept) > limit:
        kept.pop(min(reversed(range(len(kept))), key=lambda at: kept[at].raised and 1 + kept[at].ending))
    return kept


def _admit(session, reading: Reading, collection_id: str, *, census: bool):
    """The collection's admission, or None when it is gone or refused; a refusal is named as a gap."""
    try:
        return session.admit_lookup(collection_id, visit_rows=False)
    except QueryError as error:
        if census and error.code in STOPS:
            # The session stopped, not this collection: the census never calls it busy.
            raise
        if error.code != "COLLECTION_NOT_FOUND":
            reading.gaps.append(Gap(_refusal_bucket(error), collection_id))
        return None


def _declares_follow_up(manifest) -> bool:
    """Whether a manifest declares `follow_up`, valid or not, as `date_index` finds it from the frontmatter."""
    return manifest.follow_up is not None or manifest.follow_up_refusal is not None


def _draw(day: str, row_id: int) -> bytes:
    """A row's place in the day's draw: the hash of the owner-local day and the row id; equal hashes go by row id."""
    # blake2b, not the built-in hash, which is salted per process: two recalls on one day must serve the same rows.
    return hashlib.blake2b(f"{day}:{row_id}".encode(), digest_size=8).digest()


def row_order(row: _Row) -> tuple:
    """A row's place in the agenda, as `_RECALL_ORDER` sorts within a part, and `_ORDER` where no row is `ending`."""
    (starts, _), (finishes, _), (due, _) = row.dates
    return row.part, starts or (row.ending and finishes) or due or finishes or "", row.row_id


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


def _read_plans(session, vault_root: Path, plans: dict[str, Any], reading: Reading, *, census: bool) -> None:
    from .planning_values import PlanningValues, Unavailable

    values = PlanningValues(vault_root)
    try:
        opened = values.status_values(planning_class="open")
        agreed = values.commitment_values(agreed=True)
        known = values.commitment_values()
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
    awaits = values.status_values(awaits=True)
    reading.agreed_values = list(agreed)
    reading.open_statuses = [status for status in opened if status not in awaits]
    shared = _bind(reading.day, ids=ids, opened=json.dumps(list(opened)), awaits=json.dumps(list(awaits)),
                   rest=int(census),
                   agreed=json.dumps(list(agreed)), known=json.dumps(list(known)), **_owner_binds(plans))
    reading.binds[date_index.PLANNING] = shared
    # `follow` rides the count as a group column, so the part's put-off rows and gaps cost no second pass.
    # MATERIALIZED keeps SQLite from inlining `follow` into the part as well, which would classify each row twice.
    with closing(conn.execute(
            f"WITH classed AS MATERIALIZED (SELECT collection_id,{_DATED_PART} AS dated,{_FOLLOW} AS follow "
            f"{_PLAN_BASE}) SELECT COALESCE(dated,CASE WHEN follow='{_LISTED}' THEN {_AGREED_PART} "
            f"WHEN :rest THEN {_OPEN_PART} END) AS part,collection_id,follow,COUNT(*) FROM classed "
            "WHERE dated IS NOT NULL OR follow IS NOT NULL OR :rest GROUP BY 1,2,3", shared)) as cursor:
        for part, collection_id, follow, count in cursor.fetchall():
            title = plans[collection_id][0].manifest.title
            if part is not None:
                _count(reading, part, collection_id, title, count)
            # An earlier part's claim wins: only a row in no part, or in the census's `open`, is put off or a gap.
            if part is None or part == _OPEN_PART:
                _follow_gap(reading, follow, title, count)
                follow_up = plans[collection_id][0].manifest.follow_up
                if follow == _UNDECLARED and (follow_up is None or (
                        follow_up.vault_owner is None and not follow_up.vault_owner_default)):
                    reading.unanswered.add(title)
    if not census:
        conn.create_function("evermatter_agenda_draw", 2, _draw, deterministic=True)
        conn.create_function("evermatter_agenda_day", 1, reading.day.day, deterministic=True)
        paired = [collection_id for collection_id, (_, declaration) in plans.items() if declaration.due != declaration.ends]
        dated = {**shared, "paired": json.dumps(paired)}
        drawn = {**dated, "draw_day": reading.day.today.isoformat()}
        # Recall reads its capped rows here; the census titles its slices after every count (`_walk`).
        with closing(conn.execute(
                f"SELECT part,{_COLUMNS},ending FROM (SELECT {_DATED_PART} AS part,{_COLUMNS},{_ENDING} AS ending "
                f"{_PLAN_BASE}) WHERE part BETWEEN 1 AND 4 ORDER BY part,{_RECALL_ORDER} LIMIT {MAX_ROWS}", dated)) as cursor:
            reading.rows += [_row(found, ending) for *found, ending in cursor.fetchall()]
        # Ranked over every row, not over the ones kept above: a row near its day may stand far down its part.
        conn.create_function("evermatter_agenda_near", 1, reading.day.near, deterministic=True)
        with closing(conn.execute(
                f"SELECT part,{_COLUMNS},ending FROM (SELECT *,"
                f"ROW_NUMBER() OVER (ORDER BY {_BY_NEAREST})>{RAISED_NEAREST} AS rest "
                f"FROM (SELECT {_DATED_PART} AS part,{_COLUMNS},{_NEAREST} AS near,{_ENDING} AS ending "
                f"{_PLAN_BASE} AND NOT {_DEFERRED}) "
                f"WHERE near<{_FAR} AND part BETWEEN 1 AND 4) ORDER BY rest,CASE WHEN rest THEN {_DRAW_GROUP} END,"
                f"CASE WHEN rest THEN evermatter_agenda_draw(:draw_day,row_id) END,row_id LIMIT {RAISED_ROWS}",
                drawn)) as cursor:
            kept = {row.row_id: row for row in reading.rows}
            for *found, ending in cursor.fetchall():
                row = _row(found, ending)
                if row.row_id not in kept:
                    reading.rows.append(row)
                kept.get(row.row_id, row).raised = True
        with closing(conn.execute(
                f"SELECT part,{_COLUMNS} FROM (SELECT {_DATED_PART} AS part,{_COLUMNS} {_PLAN_BASE}) "
                f"WHERE part={_ENDED_PART} ORDER BY {_ORDER} LIMIT {ENDED_TITLES}", shared)) as cursor:
            reading.rows += [_row(found) for found in cursor.fetchall()]
        # SQLite keeps three by the day's draw, so a plan of any size hands Python three rows and no more.
        with closing(conn.execute(
                f"SELECT part,{_COLUMNS},deferred FROM (SELECT {_PLAN_PART} AS part,{_COLUMNS},deferred "
                f"{_PLAN_BASE}) WHERE part={_AGREED_PART} "
                f"ORDER BY evermatter_agenda_draw(:draw_day,row_id),row_id LIMIT {AGREED_ROWS}", drawn)) as cursor:
            for *found, deferred in cursor.fetchall():
                row = _row(found)
                row.deferred = deferred
                reading.rows.append(row)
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
    if not census:
        # Recall names no row with no status and does not count them, so its read stays as cheap as before.
        return
    # A row with no status, such as an area, has no delivery state: no part holds it, and it is no unknown status.
    with closing(conn.execute(
            "SELECT collection_id,COUNT(*) FROM item_dates WHERE family='planning' "
            "AND collection_id IN (SELECT value FROM json_each(:ids)) AND status IS NULL GROUP BY collection_id",
            {"ids": ids})) as cursor:
        reading.no_status.update(cursor.fetchall())


def _owner_binds(plans: dict[str, Any]) -> dict[str, str]:
    """Each plan's `vault_owner` and `vault_owner_default` as the flat lists `_STANCE` reads.

    They come from the manifests at each read, so a revise of either key needs no index rebuild.
    """
    owned: list[list[str]] = []
    listing: list[str] = []
    nobody: list[str] = []
    defaulted: list[str] = []
    for collection_id, (lookup, _) in plans.items():
        follow_up = lookup.manifest.follow_up
        if follow_up is None:
            continue
        if follow_up.vault_owner == ():
            nobody.append(collection_id)
        elif follow_up.vault_owner:
            listing.append(collection_id)
            owned += [[collection_id, value] for value in follow_up.vault_owner]
        if follow_up.vault_owner_default:
            defaulted.append(collection_id)
    return {"owned": json.dumps(owned), "listing": json.dumps(listing), "nobody": json.dumps(nobody),
            "defaulted": json.dumps(defaulted)}


def _follow_gap(reading: Reading, follow: str | None, title: str, count: int) -> None:
    """Count a slice that `follow` holds back from `agreed_undated`: put off, or a gap the part names."""
    if follow == _PUT_OFF:
        reading.put_off += count
    elif follow == _UNDECLARED:
        reading.undeclared[title] = reading.undeclared.get(title, 0) + count
    elif follow == _UNKNOWN:
        reading.unknown_commitment += count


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


def _row(found: Sequence[Any], ending: Any = False) -> _Row:
    part, row_id, collection_id, status, starts, starts_kind, finishes, finishes_kind, due, due_kind = found
    return _Row(part, collection_id, row_id, status,
                ((starts, starts_kind), (finishes, finishes_kind), (due, due_kind)), ending=bool(ending))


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
        _title(session, reading.day, collection_id, rows, facts if facts is not None else _deferral_fields,
               changed=facts is not None)
    session.charge_visits(len(reading.rows))
    # The titles of the ended-but-open rows ride the block as a list; they are not rows of it.
    reading.ended = [row.title for row in reading.rows if row.part == _ENDED_PART and row.title]
    reading.rows = [row for row in reading.rows if row.part != _ENDED_PART]
    for row in reading.rows:
        names = _deferral_fields(reading.sources[row.collection_id][0].manifest)
        # A served row's deferral has passed; its day and the person's words ride only when the row holds both.
        if row.part == _AGREED_PART and row.deferred is not None and names:
            until, words = (row.facts.get(name) for name in names)
            if until not in (None, "") and words not in (None, ""):
                row.deferral = (until, words)


def _deferral_fields(manifest) -> tuple[str, ...]:
    """A plan's deferral day and words fields, when its `follow_up` declares both; else none."""
    follow_up = manifest.follow_up
    if follow_up is None or not follow_up.deferred_until or not follow_up.deferral_note:
        return ()
    return follow_up.deferred_until, follow_up.deferral_note


def _title(session, day: _Day, collection_id: str, rows: list[_Row], facts, *, changed: bool = True) -> None:
    """Read the rows' metadata, their admitted title fields and the fields `facts` names, in one statement.

    `changed` reads each row's last write time too, when `facts` names fields.
    """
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
    stamp = "(SELECT committed_at FROM txns WHERE txn_id=i.updated_txn)" if facts is not None and changed else "NULL"
    with closing(session.connection.execute(
            f"SELECT i.row_id,i.item_key,i.row_version,i.payload_hash,i.natural_key,{stamp},{','.join(columns)} "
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
        row.show_dates(day)


# --- the block ------------------------------------------------------------------------------------------------


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def size(block: dict[str, Any]) -> int:
    """The characters the block takes in a packet: its key, its body and the comma after it."""
    return len(f'"{KEY}":,') + len(_compact(block))


def counts_line(block: dict[str, Any]) -> str:
    """One plain sentence of the agenda's counts, for `user_summary` and the hook; the unknowns ride with it.

    The gaps of `agreed_undated` stay in its part: the sentence is a plain count for the person.
    """
    if not block.get("available", True):
        return "The agenda could not be read: " + str(block.get("reason") or "it is unavailable")
    counts = block.get("counts") or {}
    moving = [f"{counts.get(part, 0)} {label}" for part, label in (
        ("today", "today"), ("waiting", "waiting on someone"), ("overdue", "overdue"),
        ("next_days", f"in the next {HORIZON_DAYS} days"), (ENDED, "ended but still open"),
        (AGREED_UNDATED, "agreed follow-up" + ("" if counts.get(AGREED_UNDATED) == 1 else "s")
         + " for you with no date")) if counts.get(part)]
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


def raise_line(rows: Sequence[dict[str, Any]], today: str, *, ruled: bool, before: str = "") -> str:
    """The line of `raise` that names the served ``rows``, and after them what the line ``before`` already names.

    Recall, the fit of a small reply and the prompt hook each cut marked rows, and the reply holds one line for all of
    them. ``ruled`` says that `raise_rule` rides beside it; without it the line asks the agent itself.
    """
    named = [_raise_item(row, today) for row in rows if row.get("title")]
    if before:
        named.append(before.partition(": ")[2])
    return (RAISE_MORE if ruled else RAISE_ALONE) + "; ".join(named) if named else ""


def _raise_item(row: dict[str, Any], today: str) -> str:
    """A row's title and one day: the first of its days that has not passed, else the last. A row with both days says
    which one it is, since one of them is the day to act by and the other the last day."""
    title = str(row["title"])
    title = title if len(title) <= RAISE_TITLE else title[:RAISE_TITLE - 1] + "\N{HORIZONTAL ELLIPSIS}"
    days = sorted((str(row[name])[:10], words) for name, words in (("due", "act by "), ("ends", "ends ")) if row.get(name))
    two = len(days) == 2 and not row.get("starts")
    day, words = next((found for found in days if found[0] >= today), days[-1] if days else (str(row.get("starts"))[:10], ""))
    return f"{json.dumps(title, ensure_ascii=False)}, {words if two else ''}{day}"


def _agreed_body(row: _Row) -> dict[str, Any]:
    """An `agreed_undated` row: its title, plan, status and id, and a passed deferral's day and words."""
    body = {"title": row.title, "in": row.label, "state": row.state, "id": row.id}
    if row.deferral is not None:
        body["deferred_until"], body["deferral_note"] = row.deferral
    return {name: value for name, value in body.items() if value is not None and value != ""}


def _ready_read(reading: Reading, collection_id: str) -> dict[str, Any]:
    """A ready call that reads one plan's agreed items for the owner, open and awaiting no one."""
    from . import capabilities, planning

    manifest = reading.sources[collection_id][0].manifest
    follow_up = manifest.follow_up
    filters = []
    note = "The call may also return dated or put-off items."
    # `in` cannot also match an empty owner value, so a plan that counts those as the owner's drops the owner filter.
    if follow_up is not None and follow_up.vault_owner and not follow_up.vault_owner_default:
        filters.append({"column": follow_up.owner, "op": "in", "value": list(follow_up.vault_owner)})
    elif follow_up is not None and follow_up.owner:
        # Without the filter the call also returns other people's items, which the agent must not raise as the owner's.
        owners = ", ".join(json.dumps(value, ensure_ascii=False) for value in follow_up.vault_owner or ())
        note += (f" It also returns other people's items: raise only those whose {follow_up.owner} is empty"
                 + (f" or one of {owners}." if owners else "."))
    filters += [{"column": planning.COMMITMENT_FIELD, "op": "in", "value": reading.agreed_values},
                {"column": planning.STATUS_FIELD, "op": "in", "value": reading.open_statuses}]
    # The collection id, not the title: the call resolves a title only through a catalogue that may not be there.
    route = capabilities.active_call_route("plan_memory", {"action": "query", "collection": manifest.collection_id,
                                                           "filters": filters})
    return {"route": route, "note": note}


def block_for(reading: Reading, cap: int) -> dict[str, Any] | None:
    """The block; its counts are a floor that rides past the cap.

    The dated parts fit ``cap`` serialized characters first, as if the plans held no follow-up. `agreed_undated` then
    takes the room they leave, and at least its own share (`FOLLOW_UP_TENTHS`), so neither costs the other a row.
    The marks and `raise_rule` ride on top of both, and go only with the rows that they are for. So does the line that
    names the marked rows that did not fit, up to `RAISE_LINE_SHARES`.
    """
    def named(reason: str) -> list[str]:
        return [gap.phrase() for gap in reading.gaps if gap.reason == reason]

    unchecked = {name: sorted(set(found)) for name, found in (
        (WARMING, named(WARMING)), (BUSY, named(BUSY)), (UNAVAILABLE, named(UNAVAILABLE)),
        ("no_dates", reading.undated), ("unchecked_statuses", [name for name, _ in reading.statuses])) if found}
    rows = [row for row in reading.rows if row.part < _ENDED_PART]
    raised = [row for row in rows if row.raised]
    agreed = [row for row in reading.rows if row.part == _AGREED_PART]
    cut: dict[str, Any] = {}
    shown = {**dict.fromkeys(("names", "zeros", "flag", "day", "plans", "cut_names", "line"), True), "marks": False}
    part_shown = {"part": False, "names": True, "read": True, "declare": True}

    def agreed_part() -> dict[str, Any]:
        """The part's object: its rows, what it did not serve, and what it could not decide."""
        part: dict[str, Any] = {}
        if not part_shown["part"]:
            return part
        if agreed:
            part["rows"] = [_agreed_body(row) for row in agreed]
        more = reading.counts[AGREED_UNDATED] - len(agreed)
        if more:
            part["more"] = more
            served: dict[str, int] = {}
            for row in agreed:
                served[row.collection_id] = served.get(row.collection_id, 0) + 1
            left = {cid: held - served.get(cid, 0) for (number, cid), held in reading.slices.items()
                    if number == _AGREED_PART and held > served.get(cid, 0)}
            if part_shown["read"] and len(left) == 1:
                part["read"] = _ready_read(reading, next(iter(left)))
            elif part_shown["read"] and left:
                part["read"] = {"plans": {reading.sources[cid][0].manifest.title: count
                                          for cid, count in sorted(left.items())}}
        if reading.put_off:
            part["put_off"] = reading.put_off
        gaps: dict[str, Any] = {}
        if reading.undeclared:
            gaps["owner_not_declared"] = (dict(sorted(reading.undeclared.items())) if part_shown["names"]
                                          else sum(reading.undeclared.values()))
        if reading.unknown_commitment:
            gaps["unknown_commitment"] = reading.unknown_commitment
        if reading.in_records:
            from . import capabilities

            found = sorted(set(reading.in_records))
            gaps["follow_ups_in_records"] = {"collections": found if part_shown["names"] else len(found)}
            # A route is not a count: it leaves with `read`, so only counts ride past the cap.
            if part_shown["read"]:
                gaps["follow_ups_in_records"]["read_with"] = capabilities.active_call_route(
                    "record_memory", {"action": "query"})
        if gaps:
            part["gaps"] = gaps
        if reading.unanswered and part_shown["declare"]:
            part["declare"] = declare_line(sorted(reading.unanswered))
        # A rule rides with any count of the part, as the counts do: a count without one read as leave to mention the
        # items, and a crisis answer then told the person their week could wait.
        if agreed:
            part["move"] = MOVE
        elif more:
            part["move"] = MOVE_ALONE
        return part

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
        block["counts"] = {name: count for name, count in (
            (name, 0 if name == AGREED_UNDATED and not part_shown["part"] else count)
            for name, count in reading.counts.items()) if count or shown["zeros"]}
        if reading.plans and shown["plans"]:
            # The count keeps the number checked without claiming which plans those were.
            block["plans"] = sorted(reading.plans) if shown["names"] else len(reading.plans)
        if reading.closed:
            block["closed_left_out"] = reading.closed
        marked = [row for row in rows if row.raised and shown["marks"]]
        if marked:
            block["raise_rule"] = RAISE_RULE
        if shown["marks"] and shown["line"] and (line := raise_line(
                [_row_body(row) for row in raised if row not in rows], reading.day.today.isoformat(), ruled=bool(marked))):
            block["raise"] = line
        for part in PARTS:
            body = [{**_row_body(row), **({"raise": True} if row.raised and marked else {})}
                    for row in rows if PART_NAMES[row.part] == part]
            if body:
                block[part] = body
        if reading.ended and shown["names"]:
            block[ENDED] = reading.ended[:ENDED_TITLES]
        part = agreed_part()
        if part:
            block[AGREED_UNDATED] = part
        if unchecked:
            block["unchecked"] = ({name: found for name, found in unchecked.items()} if shown["names"]
                                  else {name: len(found) for name, found in unchecked.items()})
        cut.clear()
        cut.update(cut_rows())
        if cut:
            block["cut"] = dict(cut)
            if not shown["cut_names"]:
                del block["cut"]["collections"]
            elif not shown["names"]:
                block["cut"]["collections"] = len(cut["collections"])
        return block

    block = build()
    if size(block) > cap:
        # Counts first: every list of names collapses to its count before a dated row goes.
        shown["names"] = False
        block = build()
    while size(block) > cap and rows:
        rows = _keep(rows, len(rows) - 1)
        block = build()
    # Last resorts at a tiny cap, each dropping a word the reader can do without before any count goes:
    # the day, the zero counts (an absent part is nothing found), then the available flag (absent is not false).
    for flag in ("day", "zeros", "flag"):
        if size(block) <= cap:
            break
        shown[flag], shown["cut_names"] = False, True
        block = build()
        if size(block) > cap:
            shown["cut_names"] = False
            block = build()
    if size(block) > cap:
        shown["plans"] = False  # Keep the counts, omitted rows and coverage before optional plan metadata.
        block = build()
    # The part's turn. Its first row goes last: no other surface brings an agreed item up unasked. The counts, `more`,
    # `put_off` and `move` ride past the cap, since a missing block or part reads as nothing to do.
    # The marks and their rule add their own size to the limit, so they take none of the part's room.
    unmarked = size(block)
    limit = max(cap, unmarked + cap * FOLLOW_UP_TENTHS // 10)
    shown["marks"] = True
    limit += size(build()) - unmarked
    part_shown["part"] = True
    block = build()
    if size(block) > limit:
        part_shown["names"] = False
        block = build()
    while size(block) > limit and len(agreed) > 1:
        agreed.pop()
        block = build()
    for flag in ("read", "declare"):
        if size(block) > limit:
            part_shown[flag] = False
            block = build()
    if size(block) > limit and agreed:
        agreed.pop()
        block = build()
    if "raise" in block and size(block) > cap * RAISE_LINE_SHARES:
        shown["line"] = False
        block = build()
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
        with call_spans.span("activation.agenda.withheld"):
            why_not = withheld(root, who)
        if why_not is not None:
            return unavailable_block(_UNAVAILABLE_CEILING if why_not == CEILING else _UNAVAILABLE_BOUNDARY)
        if not store_exists:
            return unavailable_block(_UNAVAILABLE_STORE)
        cap = max(requested_chars // RESERVE_SHARE, 0)
        day = local_day(root, _now())
        with (
            call_spans.span("activation.agenda.read"),
            runtime.read_session(root, store, limits=runtime.QueryLimits(profile="records")) as session,
        ):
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
