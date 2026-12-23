"""The rules of the recall parts that serve what is dated, counted or told once.

``native/read-engine/src/recall/day/mod.rs`` lists the parts. Each function takes the vault's root and the
request's arguments, and returns the vocabulary and the constants that Python's own block reads, never a result of
that block. It runs within the caller's surface, so that a text spells its calls as Python's does.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

#: How many years past this one the agenda's zone rules reach. A later instant is refused, not guessed.
_ZONE_YEARS = 10


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _zone(root: Path, now: dt.datetime) -> dict[str, Any]:
    """The owner's zone as ``agenda.local_day`` reads it, with its offsets up to the end of a later year."""
    from . import read_engine_client, time_zone_setting
    from .collection_store import import_time

    found = time_zone_setting.current(root)
    zone = import_time.zone(found.name) if found.name else None
    # The last day of a year stays the same for a year, so the offsets are read once and held.
    until = dt.date(now.year + _ZONE_YEARS, 12, 31)
    end = dt.datetime(until.year, until.month, until.day, tzinfo=dt.UTC) + dt.timedelta(days=1)
    return {"name": found.name if zone else None, "why": found.why,
            "offsets": read_engine_client._zone_offsets(zone or dt.UTC, until), "until": int(end.timestamp())}


def agenda_rules(root: Path, now: dt.datetime) -> dict[str, Any] | None:
    """What ``agenda`` is made with: its limits and texts, the Planning vocabulary and the owner's zone.

    None when that vocabulary cannot be read: the agenda then names each plan as unread.
    """
    from . import agenda, capabilities, planning, planning_values
    from .collection_store import date_index

    known = planning_values.PlanningValues(root)
    try:
        values = {"open": known.status_values(planning_class="open"), "awaits": known.status_values(awaits=True),
                  "statuses": known.status_values(), "agreed": known.commitment_values(agreed=True),
                  "commitments": known.commitment_values()}
    except planning_values.Unavailable:
        return None
    read_plan = {"action": "query", "collection": "{collection}", "filters": "{filters}"}
    return {
        "zone": _zone(root, now),
        "horizon": agenda.HORIZON_DAYS,
        "share": agenda.RESERVE_SHARE,
        "kept": {"rows": agenda.MAX_ROWS, "ended": agenda.ENDED_TITLES, "agreed": agenda.AGREED_ROWS},
        "values": values,
        "texts": {
            "move": agenda.MOVE,
            "move_alone": agenda.MOVE_ALONE,
            "declare": agenda.declare_line(["{plans}"]),
            "declare_titles": agenda.DECLARE_TITLES,
            "follow_up_tenths": agenda.FOLLOW_UP_TENTHS,
            "causes": date_index._CAUSE_TEXT,
            "commitment_field": planning.COMMITMENT_FIELD,
            "status_field": planning.STATUS_FIELD,
            "read_plan": _compact(capabilities.active_call_route("plan_memory", read_plan)),
            "read_records": _compact(capabilities.active_call_route("record_memory", {"action": "query"})),
        },
        "title_field": planning.TITLE_FIELD,
        "window_start": planning.WINDOW_START,
    }


def _agenda(root: Path, _args: Mapping[str, Any]) -> dict[str, Any]:
    from . import agenda

    now = agenda._now()  # noqa: SLF001
    return {"now": int(now.timestamp()), "rules": agenda_rules(root, now)}


def _later_turns(_root: Path, args: Mapping[str, Any]) -> dict[str, Any]:
    from . import read_next_action

    text = read_next_action._later_turns(args.get("continuity"))  # noqa: SLF001
    return {"text": text, "share": read_next_action.LATER_TURNS_MAX_SHARE}


#: More characters than any packet has: a carrier then says what is owed, whatever the room.
_ALL_ROOM = 1 << 40


def _owed(policy: Any) -> dict[str, Any] | None:
    """A carried block as ``capture_carrier.Policy`` states it, before the engine looks for its room."""
    from . import capture_carrier, working_set

    return policy and {
        "block": _compact(policy.block), "digest": policy.digest, "held": policy.held,
        "size": capture_carrier.size(policy.block), "least": working_set.MIN_BUDGET_CHARS,
    }


def _capture_policy(_root: Path, args: Mapping[str, Any]) -> dict[str, Any] | None:
    from . import capture_carrier

    return _owed(capture_carrier.current(args.get("continuity"), room=_ALL_ROOM))


def _capture_scopes(root: Path, args: Mapping[str, Any]) -> dict[str, Any] | None:
    from . import capture_carrier

    return _owed(capture_carrier.scopes_current(
        root, args.get("continuity"), purpose=args.get("purpose"), room=_ALL_ROOM))


def _hook_cadence(_root: Path, args: Mapping[str, Any]) -> dict[str, Any] | None:
    from . import hook_cadence_carrier

    return _owed(hook_cadence_carrier.current(args.get("continuity"), room=_ALL_ROOM))


def _owner_page(root: Path, _args: Mapping[str, Any]) -> dict[str, Any]:
    from . import context_catalogue, entity_types, lifecycle_statuses, owner_identity, page_fields
    from .semantic_contract import entity_type_registry

    types = entity_type_registry(root)
    spelled = {*types.by_id, *types.by_alias, *types.by_folder}
    [live] = (name for name in lifecycle_statuses.CLASSES if lifecycle_statuses.Classification(name).live)
    return {
        "marked": not context_catalogue.disabled() and len(page_fields.identity_fields(root)) == 1,
        "types": sorted({entity_types.normalize_entity_token(one) for one in spelled if types.carries_self_mark(one)}),
        "live": live,
        "most": owner_identity.MAX_NAMED,
    }


#: The rules of each part, by the part's name in the engine: the frame's ``state.recall.parts``.
PARTS: dict[str, Callable[[Path, Mapping[str, Any]], Any]] = {
    "agenda": _agenda,
    "later_turns": _later_turns,
    "capture_policy": _capture_policy,
    "capture_scopes": _capture_scopes,
    "hook_cadence": _hook_cadence,
    "owner_page": _owner_page,
}
