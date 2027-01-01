"""The rules of the recall parts that serve what is dated, counted or told once.

``native/read-engine/src/recall/day/mod.rs`` lists the parts. Each function takes the vault's root and the
request's arguments, and returns the vocabulary and the constants that Python's own block reads, never a result of
that block. It runs within the caller's surface, so that a text spells its calls as Python's does.

One part has no port of its rows: ``answers`` tells the engine what is due, in the middle of a recall.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .read_engine_recall_steady import kept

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


@kept
def _plans(root: Path) -> dict[str, Any] | None:
    """What ``agenda`` is made with: its limits and texts, and the Planning vocabulary.

    None when that vocabulary cannot be read: the agenda then names each plan as unread.
    """
    from . import agenda, capabilities, planning, planning_values, working_set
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
        "horizon": agenda.HORIZON_DAYS,
        "share": agenda.RESERVE_SHARE,
        "ceiling": working_set.MAX_BUDGET_CHARS,
        "most": agenda.SHARE_OF_AT_MOST,
        "kept": {"rows": agenda.MAX_ROWS, "ended": agenda.ENDED_TITLES, "agreed": agenda.AGREED_ROWS,
                 "raised_nearest": agenda.RAISED_NEAREST, "raised_drawn": agenda.RAISED_DRAWN},
        "values": values,
        "texts": {
            "move": agenda.MOVE,
            "move_alone": agenda.MOVE_ALONE,
            "raise_rule": agenda.RAISE_RULE,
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


def agenda_rules(root: Path, now: dt.datetime) -> dict[str, Any] | None:
    """``_plans`` with the owner's zone, which no overlay holds, and the size that this call's general lists are made for."""
    from . import working_set

    plans = _plans(root)
    return plans and {**plans, "zone": _zone(root, now), "lists": working_set.lists_size()}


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


@kept
def _owner_page(root: Path) -> dict[str, Any]:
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


@kept
def _records_links(root: Path) -> dict[str, Any] | None:
    """The bounds of ``records_digest.linked_collections``. None when the vault turns the Records block off."""
    from . import page_citations, provenance, records_digest, working_set_index

    if records_digest.settings_for(root) is None:
        return None
    return {"origin": provenance.ORIGIN_MARK, "leads": page_citations.RECALL_HITS,
            "links": working_set_index.MAX_LINKS_PER_ANCHOR}


@kept
def _digest(root: Path, _cut_later: bool) -> dict[str, Any] | None:
    """What ``records_digest`` is made with: its limits and texts, its calls, and the vault's units.

    Two limits differ with ``working_set.cut_later``, which no basis holds, so it is an argument and each value is kept
    apart.
    """
    from . import capabilities, measurement_units, record_currency, records_digest, records_rows
    from .collection_store import row_ages
    from .query_engine import governed_sql, ir, runtime, typed_rows

    settings = records_digest.settings_for(root)
    read = {"action": "query", "collection": "{collection}"}
    return settings and {
        "limits": {
            "rows": settings.rows, "scan_rows": settings.scan_rows, "counted": records_rows.COUNT_CAP,
            "fields": records_rows.MAX_FIELDS, "value_chars": records_rows.value_chars(),
            "key_chars": records_rows.KEY_CHARS, "visits": runtime.PROFILES["records"]["max_row_visits"],
            "bytes": typed_rows.MAX_RESULT_BYTES - typed_rows._RESPONSE_RESERVE_BYTES,  # noqa: SLF001
        },
        "most": {"chars": settings.max_chars, "collections": settings.max_collections,
                 "listed": records_digest.MAX_LISTED, "noted": record_currency.NAMED_ROWS,
                 "counted": records_rows.COUNT_CAP},
        "texts": {
            "weak": records_digest._WEAK_REASONS,  # noqa: SLF001
            "served_above": records_digest._SERVED_ABOVE,  # noqa: SLF001
            "capped": records_digest._CAPPED.format(n=settings.max_collections) + " Read this one alone.",  # noqa: SLF001
            "no_room_rows": records_digest._NO_ROOM_ROWS,  # noqa: SLF001
            "no_room": records_digest._NO_ROOM,  # noqa: SLF001
            "block_unavailable": records_digest._BLOCK_UNAVAILABLE,  # noqa: SLF001
            "not_read": records_rows.ROWS_NOT_READ, "too_large": records_rows.TOO_LARGE,
            "key_not_shown": records_rows.KEY_NOT_SHOWN, "building": records_rows.BUILDING,
            "last_change": records_rows.LAST_CHANGE, "last_change_order": ir.LAST_CHANGE_ORDER,
            "at_or_before": row_ages.AT_OR_BEFORE,
        },
        "plain": _compact(capabilities.active_call_route("record_memory", read)),
        "query": _compact(capabilities.active_call_route("record_memory", {**read, "query": "{query}"})),
        "sql": governed_sql.availability_error() is None,
        "units": measurement_units.symbols(root),
    }


def _records(root: Path, _args: Mapping[str, Any]) -> dict[str, Any]:
    from . import records_digest, working_set

    now, rules = records_digest.dt.datetime.now(dt.UTC), _digest(root, working_set.cut_later())
    return {"now": int(now.timestamp()), "rules": rules and {**rules, "zone": _zone(root, now)}}


def _subject_records(root: Path, args: Mapping[str, Any]) -> dict[str, Any] | None:
    """What ``subject_records`` is made with. None when no declared claim can hold a word of the turn.

    The engine folds no word: it gets every spelling that the claims' fold makes a word of the turn of.
    """
    from . import (
        capture_method,
        collection_claims,
        measurement_units,
        page_citations,
        read_door_state,
        record_currency,
        record_governance,
        structure_promotion,
        subject_records,
        working_set,
        working_set_index,
    )
    from .collection_store import row_ages
    from .query_engine import governed_sql

    turn = str(args.get("turn") or "")
    terms = collection_claims.normalize_terms(working_set_index.terms_of(turn)) if turn.strip() else frozenset()
    terms = terms - structure_promotion.BREADTH_TAGS - record_governance._GENERIC_CLAIM_TERMS  # noqa: SLF001
    # The four ways in which `vocabulary_fold` makes one word of a word and its plural.
    spelled = {word for term in terms for word in (term, f"{term}s", f"{term}es", f"{term[:-1]}ies")
               if collection_claims.normalize_terms([word]) == {term}}
    if not spelled:
        return None
    now = record_currency._now()  # noqa: SLF001
    return {
        "now": int(now.timestamp()),
        "words": sorted(spelled),
        "room": {"share": subject_records.RESERVE_SHARE, "floor": subject_records.RESERVE_FLOOR,
                 "least": working_set.MIN_BUDGET_CHARS},
        "most": {"entries": subject_records.MAX_ENTRIES, "leads": page_citations.RECALL_HITS,
                 "description_chars": subject_records.MAX_DESCRIPTION_CHARS,
                 "title_chars": capture_method.TITLE_MAX_CHARS, "reference_chars": capture_method.REF_MAX_CHARS},
        "texts": {
            "capped": subject_records._CAPPED,  # noqa: SLF001
            "no_room": subject_records._NO_ROOM,  # noqa: SLF001
            "unsummable": subject_records._UNSUMMABLE,  # noqa: SLF001
            "at_or_before": row_ages.AT_OR_BEFORE,
            "changed": record_currency.CHANGED, "basis": record_currency.BASIS,
            "passed": record_currency.DATE_PASSED,
        },
        "sql": governed_sql.availability_error() is None,
        "corpus": read_door_state.fact("corpus", root),
        "units": measurement_units.symbols(root),
        "zone": _zone(root, now),
    }


def _upkeep(root: Path, args: Mapping[str, Any]) -> dict[str, bool]:
    """Whether this recall opens a caller's session in which ``upkeep`` may speak, by the tests of ``upkeep._attach``.

    An upkeep item is recorded when it is delivered, so Python serves such a recall. Nothing is recorded here.
    """
    from . import dreamer_store, envelope, read_door, read_door_state, upkeep

    if (attempt := read_door.ATTEMPT.get()) is not None and attempt.shadow and attempt.upkeep_due:
        return {"due": True}

    dreamer = read_door_state.fact("dreamer", root)
    if not dreamer["delivering"] or envelope.active().get("structural_suggestions") == "off":
        return {"due": False}
    key = upkeep.delivery_key(root, args.get("session"))
    if key is None:
        return {"due": False}
    now = upkeep._monotonic()  # noqa: SLF001
    with upkeep._DELIVERY_LOCK:  # noqa: SLF001
        starts = upkeep._session_start(upkeep._LAST_SEEN.get(key), now)  # noqa: SLF001
        allowed = starts and upkeep._caps_allow(key, str(root), now, upkeep._wall())  # noqa: SLF001
    if starts and dreamer["failure"] is not None:
        return {"due": True}
    view = dreamer_store.read_view(root) if allowed else None
    return {"due": view is not None and any(row.get("state") == "open" for row in view.candidates)}


def _vocabulary_delta(root: Path, args: Mapping[str, Any]) -> dict[str, Any] | None:
    """The entries that ``vocabulary_delta`` may name, and what the conversation was last told of them.

    None for a caller without a conversation of its own, and where suggestions are off. Nothing is recorded here.
    """
    from . import due_state, read_door, vocabulary_delta

    session = args.get("session")
    if ("turn" in args and not str(args.get("turn") or "").strip() or vocabulary_delta._suggestions_off()  # noqa: SLF001
            or due_state.conversation_session(session) is None):
        return None
    key = vocabulary_delta._owner_pass_key(root)  # noqa: SLF001
    kept = vocabulary_delta._owner_pass(root, key)  # noqa: SLF001
    plane = None
    if kept is None:
        plane = vocabulary_delta._plane(root)  # noqa: SLF001
        admitted = vocabulary_delta._admitted(root, plane)  # noqa: SLF001
        kept = vocabulary_delta._Pass(key or (), admitted, vocabulary_delta._digest(admitted))  # noqa: SLF001
        if key is not None:
            vocabulary_delta._keep_pass(kept)  # noqa: SLF001
    attempt = read_door.ATTEMPT.get()
    if attempt is not None and attempt.shadow and attempt.vocabulary is not None:
        told = attempt.vocabulary[0]
    else:
        told = due_state.acknowledged(vocabulary_delta.SCOPE, vault_root=root, session=session)
        if attempt is not None:
            # A shadow gets here when the worker did not get to the vocabulary. Nobody claimed these words then, so the
            # reply keeps them, and the worker's second read answers from this same sample.
            attempt.vocabulary = told, attempt.shadow
    digest, _, through = (told or "").partition("@")
    rows = [] if digest == kept.digest else vocabulary_delta._additions(  # noqa: SLF001
        root, kept.admitted, after=through, plane=plane or vocabulary_delta._plane(root))  # noqa: SLF001
    return {
        "digest": kept.digest, "told": told,
        "added": [{"stamp": stamp, "entry": _compact(vocabulary_delta._wire(name, entry))}  # noqa: SLF001
                  for stamp, name, entry in rows],
        "most": {"entries": vocabulary_delta.MAX_ENTRIES, "chars": vocabulary_delta.MAX_CHARS},
    }


def _episode_due(root: Path, _args: Mapping[str, Any]) -> dict[str, bool]:
    """Whether this recall brings the advice to save a recap. Python then serves it, as with an upkeep item.

    Nothing is counted here. Who sends the caller an answer of the engine counts it with
    ``episode_nudge.on_activation``. Python's own path counts a recall that the engine refuses.
    """
    from . import episode_nudge, read_door

    if (attempt := read_door.ATTEMPT.get()) is not None and attempt.shadow and attempt.episode_due:
        return {"due": True}
    return {"due": episode_nudge.before_activation(root) is not None}


def answers(root: Path, purpose: str | None = None) -> Callable[[str, Any], dict[str, Any]]:
    """What the engine is told when it asks in the middle of a recall (``ReadEngineClient.request``).

    It runs in the read door, as the caller of the recall. The door answers from its own copy of the due state
    (``read_door_state.due``), so nobody asks the worker.
    """
    from . import read_door

    attempt = read_door.ATTEMPT.get()

    def answer(question: str, about: Any) -> dict[str, Any]:
        if question != "due_rows":
            raise ValueError(f"unknown question: {question}")
        told = _due_rows(root, about["paths"], purpose)
        if attempt is not None:
            attempt.due_rows.extend(told["rows"])
        return told

    return answer


def _due_rows(root: Path, paths: list[str], purpose: str | None) -> dict[str, Any]:
    """The first due row of each of these pages, in the order in which they are served, and the commit they cover."""
    from . import due_state, read_door_state, review_ids, review_state
    from .governance import egress

    held = read_door_state.due(root, paths)
    if held is None:
        return {"covers": None, "rows": []}
    payload, covers = held
    rows = due_state.served_entries(
        root, paths=frozenset(paths), recover=False, purpose=purpose, payload=payload)
    if not rows:
        # That reader also returns nothing when it cannot read one of these. An error here says so.
        review_state.ReviewStateStore(root).load_shared()
        egress.release_walk_filter(root, purpose=purpose)
    first: dict[str, dict[str, Any]] = {}
    for row in rows:
        first.setdefault(row["path"], {
            "path": row["path"], "ref": row["ref"], "fingerprint": row["fingerprint"], "id": review_ids.item_id(row),
            "category": row["category"], "due_since": row["due_since"]})
    return {"covers": covers, "rows": [*first.values()]}


#: The rules of each part, by the part's name in the engine: the frame's ``state.recall.parts``.
PARTS: dict[str, Callable[[Path, Mapping[str, Any]], Any]] = {
    "agenda": _agenda,
    "later_turns": _later_turns,
    "capture_policy": _capture_policy,
    "capture_scopes": _capture_scopes,
    "episode_due": _episode_due,
    "hook_cadence": _hook_cadence,
    "owner_page": lambda root, _args: _owner_page(root),
    "records": _records,
    "records_links": lambda root, _args: _records_links(root),
    "subject_records": _subject_records,
    "upkeep": _upkeep,
    "vocabulary_delta": _vocabulary_delta,
}
