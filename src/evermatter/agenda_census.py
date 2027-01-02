"""The agenda census: every open item on the owner's agenda, in one reply for a script or page by page for an agent.

`read_agenda` serves the whole of it on REST, and `evermatter agenda` (`agenda_client`) prints it. An agent gets
pages of it from `query_plan_items` (`page`), for the same owner and from the same read. The census reads the parts
that recall's agenda block reads (`agenda.read`), with part `open` for the open plan items that no other part
holds. It counts every part of every collection before it titles any row, then titles slices up to `CAP` rows,
so a cut or a stopped read keeps exact counts.

`unchecked` names what the census did not check, and only it makes `complete` false. `coverage` says how it
served what it did. An unknown value is null, never a zero or an empty list.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import access, agenda, capabilities, page_ids, query_data
from .cli_ops import OpError
from .collection_store import connection, date_index
from .query_engine import cursors, runtime
from .query_engine.errors import QueryError

log = logging.getLogger(__name__)

#: The most rows one reply serves. The read titles one row more, to tell a cut from an exact fit.
CAP = 2000
#: The census's own query profile (`runtime.PROFILES`); no query tool offers it.
PROFILE = "census"
#: The parts in the agenda's order, `open` last.
PARTS = tuple(agenda.PART_NAMES[number] for number in sorted(agenda.PART_NAMES))
#: A row's kind by its row family. The two families are fixed row profiles, not a vault vocabulary.
_ROW_KINDS = {date_index.PLANNING: "plan_item", date_index.RECORDS: "dated_record"}
#: The Planning type's fixed triage fields that a plan row carries with their registry attributes.
_TRIAGE = ("commitment", "horizon")
#: The registry class of every state the census serves: it serves open plan statuses and Records rows not closed.
_OPEN = "open"
#: The reason a stopped read or an unread store gives, by the query error behind it; any other is
#: `store_unavailable`. The keys are the query runtime's closed error codes.
_STOP_REASONS = {  # nosemgrep: ep-word-set -- the query runtime's closed error codes, mapped to reply reasons
    "QUERY_TIMEOUT": "session_timeout",
    "QUERY_COST_LIMIT": "session_cost_limit",
    "QUERY_BUSY": "store_busy",
}

#: Each part's meaning, keyed by its name in `agenda.PART_NAMES`, so a reordered part keeps its own meaning.
_PART_MEANINGS = {
    "today": "Dated today, or a window that covers today.",
    "waiting": "A plan item whose status waits on someone else.",
    "overdue": "A plan item whose due date or deadline has passed.",
    "next_days": f"Dated in the next {agenda.HORIZON_DAYS} days.",
    agenda.ENDED: "A plan item whose window ended while it is still open.",
    agenda.AGREED_UNDATED: ("A plan item agreed for the owner that holds no date from today on and is not put off: its "
                            "commitment is agreed in the registry and its plan's follow_up counts its owner as the "
                            "vault owner."),
    agenda.OPEN: (f"Every other open plan item: undated, dated later than the next {agenda.HORIZON_DAYS} days, "
                  "or started with no end. A put-off follow-up is here, with its deferral."),
}

ROW_SCHEMA = {
    "parts": [{"part": agenda.PART_NAMES[number], "meaning": _PART_MEANINGS[agenda.PART_NAMES[number]]}
              for number in sorted(agenda.PART_NAMES)],
    "row_kinds": [
        {"row_kind": "plan_item", "meaning": "An item of a plan."},
        {"row_kind": "dated_record", "meaning": "A row of a Records collection that declares dates."},
    ],
    "state_classes": [
        {"state_class": _OPEN, "meaning": "The row's state is open: a plan status of the open class, or a "
                                          "Records state that its collection does not declare closed."},
        {"state_class": None, "meaning": "The collection declares no state role."},
    ],
    "last_change_age_s": "Whole seconds from the commit of the row's last write of any kind, imports included, "
                         "to as_of. Null when that write has no recorded time.",
}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


# --- who may read ---------------------------------------------------------------------------------------------


def _owner_only(remediation: str | None = None) -> OpError:
    return OpError(
        "AGENDA_OWNER_ONLY",
        "Only the owner can read the agenda census, so nothing was read.",
        remediation or "Run it with the owner's local token on the owner's machine, through a connection with no access ceiling.",
    )


def _unreadable_boundary() -> OpError:
    return OpError(
        "AGENDA_BOUNDARY_UNREADABLE",
        "The access boundary could not be read, so the agenda census was not read.",
        "Retry later. If it keeps failing, check that the vault's access settings can be read.",
    )


def require_readable_boundary(root: Path) -> None:
    """Refuse with `AGENDA_BOUNDARY_UNREADABLE` when the access boundary cannot be read; it reads no content.

    The dispatcher calls it before the disclosure boundary opens, whose receipt would read the access boundary
    again and answer its own failure instead.
    """
    from .governance.principal import effective_principal

    if agenda.withheld(root, effective_principal()) == agenda.UNREADABLE:
        raise _unreadable_boundary()


def _require_owner(root: Path, remediation: str | None = None) -> None:
    """Refuse every caller but the owner with unrestricted access, before the store opens (`agenda.withheld`)."""
    from .governance.principal import effective_principal

    why_not = agenda.withheld(root, effective_principal())
    if why_not == agenda.UNREADABLE:
        # The gate cannot tell whether the caller is unrestricted, so it reads nothing.
        raise _unreadable_boundary()
    if why_not is not None:
        raise _owner_only(remediation)


# --- the census -----------------------------------------------------------------------------------------------


def census(vault_root: Path) -> dict[str, Any]:
    """The census reply. Raises `OpError` for a caller who is not the owner; a store it cannot read is a reply."""
    root = Path(vault_root)
    _require_owner(root)
    files = _file_collections(root)
    reading, failure, clock = _opened(
        root, lambda session, day: agenda.read(session, root, day, census_cap=CAP + 1, facts=_facts))
    now, day = clock if clock is not None else _as_of(root, None)
    unchecked = [*_unchecked(reading, failure), *files]
    rows = None
    if reading is not None:
        rows = [_served(reading, row, now) for row in sorted(reading.rows[:CAP], key=agenda.row_order)]
    return {
        "as_of": now.isoformat(),
        "day": _day(day),
        "complete": not unchecked,
        "unchecked": unchecked,
        # A store that was not read has unknown coverage and rows, as it has unknown counts: null, never empty.
        "coverage": _coverage(reading, day) if reading is not None else None,
        "counts": dict(reading.counts) if reading is not None else dict.fromkeys(PARTS),
        "row_schema": ROW_SCHEMA,
        "rows": rows,
    }


def _opened(root: Path, read: Callable[[Any, Any], agenda.Reading]) -> tuple[agenda.Reading | None, str | None, Any]:
    """What ``read`` returns from one store snapshot, else why there is none, and the snapshot's `_as_of`."""
    reading, failure, clock = None, None, None
    store = connection.store_path(root)
    if not store.exists():
        failure = "no_store"
    else:
        try:
            with runtime.read_session(root, store, limits=runtime.QueryLimits(profile=PROFILE)) as session:
                clock = _as_of(root, session)
                reading = read(session, clock[1])
        except QueryError as error:
            # Closing the session raises its deadline again. What the read returned stays true: it either
            # finished or kept its stop, so only a read that never returned is a whole-store failure.
            if reading is None or error.code not in agenda.STOPS:
                reading, failure = None, _STOP_REASONS.get(error.code, "store_unavailable")
        except (sqlite3.Error, OSError, connection.CollectionStoreError, connection.CollectionStoreUnavailable):
            log.warning("agenda census: the store could not be read", exc_info=True)
            failure = "store_unavailable"
    return reading, failure, clock


def _day(day) -> dict[str, Any]:
    return {"date": day.today.isoformat(), "time_zone": day.zone_name or "UTC",
            "note": None if day.zone_name else f"the UTC date: {day.why_utc or 'no time zone is set'}"}


# --- a page for an agent --------------------------------------------------------------------------------------


def page(vault_root: Path, part: str | None = None, limit: int | None = None,
         continuation: str | None = None) -> dict[str, Any]:
    """One page of the agenda across every plan, each row with the values that an edit of it takes.

    `part` is one of `PARTS`, or `agenda.EVERY` for all that recall counts. The counts are exact on every page. The
    sizes are those of a query: its row limits, and its reply bound, which ends a page early and never drops a row.
    """
    root = Path(vault_root)
    _require_owner(root, remediation="Read the plans that this connection can see one at a time: "
                                     + _one_plan() + ".")
    asked, after, wanted, more, seal = part, None, [], False, None

    def read(session, day) -> agenda.Reading:
        nonlocal asked, after, wanted, more, seal
        seal = cursors._codec(session).seal
        asked, after = _place(session, continuation, part, day)
        wanted = [number for number, name in agenda.PART_NAMES.items()
                  if name == asked or asked == agenda.EVERY and name != agenda.OPEN]
        if not wanted:
            raise OpError("AGENDA_PART_UNKNOWN", f"The agenda has no part {asked!r}.",
                          f"Ask for one of: {', '.join((agenda.EVERY, *PARTS))}.")
        # The counts come first and title nothing; the page then reads only its own rows.
        reading = agenda.read(session, root, day, census_cap=0)
        more = agenda.page(session, reading, wanted, query_data._bounded_limit(limit), after, agenda._deferral_fields)
        return reading

    reading, failure, clock = _opened(root, read)
    day = (clock if clock is not None else _as_of(root, None))[1]
    left_out = [] if reading is None else _left_out(reading, day, wanted)
    unchecked = [*_unchecked(reading, failure), *left_out, *_file_collections(root)]
    if reading is None:
        return {
            "user_summary": f"The agenda could not be read: {str(failure).replace('_', ' ')}. Nothing is known about "
                            "what is due.",
            "part": part, "day": _day(day), "counts": dict.fromkeys(PARTS), "total": None, "returned": 0,
            "truncated": False, "continuation": None, "rows": [], "complete": False, "unchecked": unchecked,
            "read_instead": _one_plan(),
        }
    total = sum(reading.counts[agenda.PART_NAMES[number]] for number in wanted)
    rows = [_agent_row(reading, row) for row in reading.rows]

    def reply(count: int) -> dict[str, Any]:
        left = more or count < len(rows)
        place = agenda.row_order(reading.rows[count - 1]) if count else after
        served = {row.collection_id: reading.sources[row.collection_id] for row in reading.rows[:count]}
        kinds = {_ROW_KINDS[date_index.family(lookup.manifest)] for lookup, _ in served.values()}
        return {
            "user_summary": _outcome(reading, day, count, total, unchecked, more=left, first=continuation is None,
                                     other=agenda.OPEN not in {agenda.PART_NAMES[number] for number in wanted}),
            "part": asked,
            "day": _day(day),
            "counts": dict(reading.counts),
            "total": total,
            "returned": count,
            "truncated": left,
            "continuation": seal({"agenda": asked, "day": day.today.isoformat(), "after": place}) if left else None,
            "rows": rows[:count],
            "change_with": {kind: _CHANGES[kind]() for kind in sorted(kinds)},
            "collections": {cid: _fields(*source) for cid, source in sorted(served.items())},
            "complete": not unchecked,
            "unchecked": unchecked,
        }

    count = len(rows)
    while count > 1 and (over := _bytes(reply(count)) - query_data.MAX_RESPONSE_BYTES) > 0:
        # Take off the rows that hold the excess, at least one, and measure again.
        while count > 1 and over > 0:
            count -= 1
            over -= _bytes(rows[count])
    return reply(count)


def _place(session, continuation: str | None, part: str | None, day) -> tuple[str, tuple | None]:
    """The part a page reads and the place it starts after. A continuation names both, for the day it was made on."""
    if continuation is None:
        return part or agenda.EVERY, None
    again = "Ask again without the continuation, to start from the first page."
    try:
        held = cursors._codec(session).unseal(continuation)
        asked, made, after = held["agenda"], held["day"], held["after"]
    except (QueryError, KeyError) as error:
        if isinstance(error, QueryError) and error.code != "QUERY_CURSOR_INVALID":
            raise
        raise OpError("AGENDA_CONTINUATION_INVALID", "This continuation is not one that an agenda page gave.",
                      f"Send the last reply's `continuation` unchanged. {again}") from None
    if part is not None and part != asked:
        raise OpError("AGENDA_CONTINUATION_INVALID", f"This continuation goes on with {asked!r}, not with {part!r}.",
                      f"Ask for {asked!r} with it, or for {part!r} without it.")
    if made != day.today.isoformat():
        raise OpError("AGENDA_DAY_CHANGED", f"This continuation is from {made}, and what is due has changed since.",
                      again)
    return asked, None if after is None else tuple(after)


def _one_plan() -> str:
    """The call that reads one plan, in prose, as the caller's surface spells it."""
    return capabilities.active_call_text("plan_memory", {"action": "query", "collection": "<a plan>"})


def _change(command: str) -> dict[str, Any]:
    return capabilities.active_call_route(command, {
        "action": "update", "collection": "<the row's collection>", "item_id": "<the row's id>", "why": "<why>",
        "changes": {"<a field of the row's collection>": "<its new value>"}})


#: The call that changes a row of each kind, as the caller's surface spells it.
_CHANGES = {"plan_item": lambda: _change("plan_memory"), "dated_record": lambda: _change("record_memory")}


def _fields(lookup, declaration) -> dict[str, Any]:
    """The kind of a collection's rows, and the field that each value of a row comes from and is changed in."""
    follow_up = lookup.manifest.follow_up
    until, words = (follow_up.deferred_until, follow_up.deferral_note) if follow_up is not None else (None, None)
    named = {"state": declaration.state, "starts": declaration.starts, "ends": declaration.ends,
             "due": declaration.due, "deferred_until": until, "deferral_note": words}
    return {"row_kind": _ROW_KINDS[date_index.family(lookup.manifest)],
            "fields": {role: name for role, name in named.items() if name}}


def _agent_row(reading: agenda.Reading, row) -> dict[str, Any]:
    """A row whose `collection` and `id` an edit takes as they are; a value that it does not hold is left out."""
    body = {"title": row.title, "in": row.label, "part": agenda.PART_NAMES[row.part], "state": row.state,
            "starts": row.starts, "ends": row.ends, "due": row.due, "collection": row.collection_id, "id": row.id}
    deferral = agenda._deferral_fields(reading.sources[row.collection_id][0].manifest)
    if deferral:
        body["deferred_until"], body["deferral_note"] = (row.facts.get(name) for name in deferral)
    return {name: value for name, value in body.items() if value is not None and value != ""}


#: How many collections the outcome names as not checked; `unchecked` holds them all.
_NAMED = 5


def _outcome(reading, day, count: int, total: int, unchecked, *, more: bool, first: bool, other: bool) -> str:
    """What the person can be told: the counts of the whole agenda, what this page holds of it and what it leaves."""
    line = agenda.counts_sentence({"day": day.label(), "counts": reading.counts})
    if total:
        if more:
            line += f" This page holds {count} of {total} items, and more follow."
        elif first:
            line += f" This page holds all {total}." if total > 1 else " This page holds it."
        else:
            line += f" This page holds the last {count} of {total} items."
    if other and reading.counts[agenda.OPEN]:
        line += f" {reading.counts[agenda.OPEN]} more open without a near date."
    if unchecked:
        names = list(dict.fromkeys(f"{entry['collection'] or entry.get('path') or 'the store'} "
                                   f"({entry['reason'].replace('_', ' ')})" for entry in unchecked))
        line += " Not fully checked: " + ", ".join(names[:_NAMED])
        line += f" and {len(names) - _NAMED} more." if len(names) > _NAMED else "."
    return line


def _bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _as_of(root: Path, session) -> tuple[dt.datetime, Any]:
    """`as_of` and its local day, read after `session`'s snapshot is fixed when there is one.

    A row's age runs to `as_of`, so `as_of` must follow every write the snapshot holds. A deferred read transaction
    fixes its snapshot at its first read of the store, so read the clock before that and a write that commits in
    between is served with an age below zero.
    """
    if session is not None:
        session.connection.execute("SELECT 1 FROM txns LIMIT 1").fetchall()
    now = _now().replace(microsecond=0)  # commit times are whole seconds too, so the age stays at zero or more
    return now, agenda.local_day(root, now)


def _facts(manifest) -> tuple[str, ...]:
    """The fields whose values a census row carries: a plan's triage fields and the declared follow-up fields."""
    names = list(_TRIAGE) if date_index.family(manifest) == date_index.PLANNING else []
    follow_up = manifest.follow_up
    if follow_up is not None:
        names += [name for name in (follow_up.owner, follow_up.deferred_until, follow_up.deferral_note) if name]
    return tuple(names)


def _file_collections(root: Path) -> list[dict[str, Any]]:
    """The `unchecked` entries for collections kept in files: the census reads only the store's rows."""
    from . import structured_collections as collections
    from .collection_store import ownership

    unreadable: list[collections.UnreadableManifest] = []
    try:
        # The ownership proof names the store's collections; discovery's file half returns the others.
        opened = access.indexable_filter(root)[1] or (lambda _path: True)
        manifests = collections.discover_file_manifests(root, ownership.current(root), opened, unreadable)
    except Exception:  # noqa: BLE001 - a failed discovery is named in the reply, never a failed census
        log.warning("agenda census: file collections could not be listed", exc_info=True)
        return [{"reason": "files_not_checked", "collection_id": None, "collection": None}]
    found = [{"reason": "file_collection", "collection_id": manifest.collection_id, "collection": manifest.title,
              "path": manifest.path}
             for manifest in manifests if date_index.effective(manifest) is not None]
    # A manifest discovery could not read might hold a plan; the census cannot say it holds none.
    found += [{"reason": "files_not_checked", "collection_id": None, "collection": None, "path": error.path,
               "detail": error.message} for error in unreadable]
    return found


def _unchecked(reading: agenda.Reading | None, failure: str | None) -> list[dict[str, Any]]:
    if reading is None:
        return [{"reason": failure, "collection_id": None, "collection": None}]
    titles = {collection_id: lookup.manifest.title for collection_id, (lookup, _) in reading.sources.items()}
    entries = [{"reason": gap.reason, "collection_id": gap.collection_id, "collection": gap.title,
                "detail": gap.detail} for gap in reading.gaps]
    entries += [{"reason": "unclassed_status", "collection_id": collection_id,
                 "collection": titles.get(collection_id), "status": status}
                for status, collection_id in reading.statuses]
    if reading.stop is not None:
        cut = [{"reason": _STOP_REASONS[reading.stop], "collection_id": collection_id,
                "collection": titles.get(collection_id), "part": agenda.PART_NAMES[part],
                "rows": reading.slices[(part, collection_id)]}
               for part, collection_id in reading.untitled]
        # A page's own read names no part it left untitled; the stop itself still keeps it from being complete.
        entries += cut or [{"reason": _STOP_REASONS[reading.stop], "collection_id": None, "collection": None}]
    if len(reading.rows) > CAP:
        entries.append({"reason": "truncated", "collection_id": None, "collection": None,
                        "rows": sum(reading.slices.values()) - CAP})
    return entries


def _coverage(reading: agenda.Reading, day) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for collection_id, (lookup, declaration) in sorted(reading.sources.items()):
        manifest = lookup.manifest
        named = {"collection_id": collection_id, "collection": manifest.title}
        if date_index.family(manifest) == date_index.PLANNING:
            if reading.no_status.get(collection_id):
                entries.append({"entry": "no_delivery_state", **named, "rows": reading.no_status[collection_id]})
            if agenda.undated(declaration):
                entries.append({"entry": "undated", **named})
        else:
            last = day.today + dt.timedelta(days=agenda.HORIZON_DAYS)
            entries.append({"entry": "records_window", **named, "from": day.today.isoformat(),
                            "through": last.isoformat(),
                            "note": f"Rows dated today and in the next {agenda.HORIZON_DAYS} days are served; "
                                    "past-dated rows are not."})
            if declaration.closed_states:
                entries.append({"entry": "closed_states", **named, "rows": reading.closed_by.get(collection_id, 0)})
        if manifest.follow_up_refusal is not None:
            entries.append({"entry": "invalid_follow_up", **named, "detail": manifest.follow_up_refusal.reason})
        elif manifest.follow_up is None:
            entries.append({"entry": "no_owner_role", **named})
        elif manifest.follow_up.deferred_until is None:
            entries.append({"entry": "no_deferral_role", **named})
    return entries


def _left_out(reading: agenda.Reading, day, wanted: list[int]) -> list[dict[str, Any]]:
    """What no page can hold: a plan that declares no dates and, when overdue is asked, past-dated Records rows."""
    reasons = {"undated": "no_dates"}
    if "overdue" in {agenda.PART_NAMES[number] for number in wanted}:
        reasons["records_window"] = "past_dated_rows_not_listed"
    entries = [entry for entry in _coverage(reading, day) if entry["entry"] in reasons]
    # The outcome names only a few, so the lists that may hide something overdue come first.
    entries.sort(key=lambda entry: entry["entry"] != "records_window")
    return [{"reason": reasons[entry["entry"]], "collection_id": entry["collection_id"],
             "collection": entry["collection"]} for entry in entries]


def _served(reading: agenda.Reading, row, now: dt.datetime) -> dict[str, Any]:
    lookup, declaration = reading.sources[row.collection_id]
    manifest = lookup.manifest
    family = date_index.family(manifest)
    is_plan = family == date_index.PLANNING
    follow_up = manifest.follow_up
    owner = row.facts.get(follow_up.owner) if follow_up is not None and follow_up.owner else None
    until = row.facts.get(follow_up.deferred_until) if follow_up is not None and follow_up.deferred_until else None
    words = row.facts.get(follow_up.deferral_note) if follow_up is not None and follow_up.deferral_note else None
    if is_plan:
        state_class = reading.planning.planning_class(row.state)
    else:
        state_class = _OPEN if declaration.state is not None else None
    return {
        "id": f"{row.collection_id}/{page_ids.part_head(row.key)}" if row.key is not None else None,
        "part_id": row.id,
        "title": row.title or None,
        "row_kind": _ROW_KINDS[family],
        "collection_id": row.collection_id,
        "collection": manifest.title,
        "part": agenda.PART_NAMES[row.part],
        "state": row.state,
        "state_class": state_class,
        "starts": row.starts,
        "ends": row.ends,
        "due": row.due,
        **{name: _triage(reading, name, row) if is_plan else None for name in _TRIAGE},
        "owner_key": owner if type(owner) is str and owner else None,
        "deferral": None if until is None else {"until": until, "words": words if type(words) is str and words
                                                 else None},
        "last_change_age_s": _age(row.changed_at, now),
    }


def _triage(reading: agenda.Reading, name: str, row) -> dict[str, Any] | None:
    """A plan row's stored triage value with its registry attributes, passed through; null attributes when unknown."""
    from .planning_values import Unavailable

    stored = row.facts.get(name)
    if stored is None:
        return None
    try:
        entry = reading.planning.find(name, stored)
    except Unavailable:
        entry = None
    return {"value": stored, "attributes": dict(entry.attributes) if entry is not None else None}


def _age(changed_at: str | None, now: dt.datetime) -> int | None:
    if type(changed_at) is not str:
        return None
    try:
        at = dt.datetime.fromisoformat(changed_at)
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=dt.UTC)
    return math.floor((now - at).total_seconds())
