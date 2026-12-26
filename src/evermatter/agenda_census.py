"""The agenda census: every open item on the owner's agenda, in one reply, for a script.

`read_agenda` serves it on REST only, and `evermatter agenda` (`agenda_client`) prints it. It reads the parts
that recall's agenda block reads (`agenda.read`), with part `open` for the open plan items that no other part
holds. It counts every part of every collection before it titles any row, then titles slices up to `CAP` rows,
so a cut or a stopped read keeps exact counts.

`unchecked` names what the census did not check, and only it makes `complete` false. `coverage` says how it
served what it did. An unknown value is null, never a zero or an empty list.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import sqlite3
from pathlib import Path
from typing import Any

from . import access, agenda, page_ids
from .cli_ops import OpError
from .collection_store import connection, date_index
from .query_engine import runtime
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


def _owner_only() -> OpError:
    return OpError(
        "AGENDA_OWNER_ONLY",
        "Only the owner can read the agenda census, so nothing was read.",
        "Run it with the owner's local token on the owner's machine, through a connection with no access ceiling.",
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


def _require_owner(root: Path) -> None:
    """Refuse every caller but the owner with unrestricted access, before the store opens (`agenda.withheld`)."""
    from .governance.principal import effective_principal

    why_not = agenda.withheld(root, effective_principal())
    if why_not == agenda.UNREADABLE:
        # The gate cannot tell whether the caller is unrestricted, so it reads nothing.
        raise _unreadable_boundary()
    if why_not is not None:
        raise _owner_only()


# --- the census -----------------------------------------------------------------------------------------------


def census(vault_root: Path) -> dict[str, Any]:
    """The census reply. Raises `OpError` for a caller who is not the owner; a store it cannot read is a reply."""
    root = Path(vault_root)
    _require_owner(root)
    files = _file_collections(root)
    reading, failure, clock = None, None, None
    store = connection.store_path(root)
    if not store.exists():
        failure = "no_store"
    else:
        try:
            with runtime.read_session(root, store, limits=runtime.QueryLimits(profile=PROFILE)) as session:
                clock = _as_of(root, session)
                reading = agenda.read(session, root, clock[1], census_cap=CAP + 1, facts=_facts)
        except QueryError as error:
            # Closing the session raises its deadline again. What the read returned stays true: it either
            # finished or kept its stop, so only a read that never returned is a whole-store failure.
            if reading is None or error.code not in agenda.STOPS:
                reading, failure = None, _STOP_REASONS.get(error.code, "store_unavailable")
        except (sqlite3.Error, OSError, connection.CollectionStoreError, connection.CollectionStoreUnavailable):
            log.warning("agenda census: the store could not be read", exc_info=True)
            failure = "store_unavailable"
    now, day = clock if clock is not None else _as_of(root, None)
    unchecked = [*_unchecked(reading, failure), *files]
    rows = None
    if reading is not None:
        rows = [_served(reading, row, now) for row in sorted(reading.rows[:CAP], key=agenda.row_order)]
    return {
        "as_of": now.isoformat(),
        "day": {"date": day.today.isoformat(), "time_zone": day.zone_name or "UTC",
                "note": None if day.zone_name else f"the UTC date: {day.why_utc or 'no time zone is set'}"},
        "complete": not unchecked,
        "unchecked": unchecked,
        # A store that was not read has unknown coverage and rows, as it has unknown counts: null, never empty.
        "coverage": _coverage(reading, day) if reading is not None else None,
        "counts": dict(reading.counts) if reading is not None else dict.fromkeys(PARTS),
        "row_schema": ROW_SCHEMA,
        "rows": rows,
    }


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
        entries += [{"reason": _STOP_REASONS[reading.stop], "collection_id": collection_id,
                     "collection": titles.get(collection_id), "part": agenda.PART_NAMES[part],
                     "rows": reading.slices[(part, collection_id)]}
                    for part, collection_id in reading.untitled]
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
