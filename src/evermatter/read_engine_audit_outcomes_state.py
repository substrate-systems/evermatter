"""The ``outcomes`` part of ``state.audit`` in the read engine's frame: what happened and what no record reflects.

The checks stand in ``native/read-engine/src/audit/outcomes.rs``. Each value comes from the registry, constant or function
that Python's own check uses, so the engine holds no vocabulary of its own.
"""

from __future__ import annotations

import datetime as dt
import json
import unicodedata
from collections.abc import Collection
from pathlib import Path
from typing import Any

#: What ``outcomes.rs`` answers.
CATEGORIES = frozenset({"unreflected_outcomes", "recurring_outcomes", "unreflected_observations"})


def outcomes_state(root: Path, categories: Collection[Any] | None = None) -> dict[str, Any]:
    from . import (
        audit,
        cli_ops,
        collection_claims,
        read_engine_client,
        recurrence,
        save_state_notes,
    )
    from . import structured_collections as collections
    from .query_engine import runtime as query_runtime

    # A list of the collections says which are kept in files, and which manifests cannot be read.
    try:
        records = read_engine_client.records_frame_state(
            root, {"action": "inspect"}, flat=True, pending_saves=_pending_saves(root))
    except cli_ops.OpError:  # The worker cannot tell what the store owns.
        records = None
    listed = records and records["list"]
    unreadable = listed is not None and json.loads(listed["members"])["unreadable_manifests"]
    if audit._UNREFLECTED_REF_LIMIT != recurrence.REF_LIMIT:  # noqa: SLF001
        raise ValueError("the two families of outcomes list another number of rows, which the engine does not port")
    each, since = recurrence.SETTLE_MODES
    return {
        "records": records and {**records, "list": None},
        "in_store": listed is not None and not unreadable,
        "most_collections": collections._MAX_DISCOVERY_CANDIDATES,  # noqa: SLF001
        "most_rows": query_runtime.QueryLimits().max_row_visits,
        "undated": dt.date.min.isoformat(),
        "listed": recurrence.REF_LIMIT,
        "plans": _plans(root),
        "recurring": {"each": each, "since": since, "threshold": recurrence.DEFAULT_THRESHOLD},
        "facets": [{"key": key, "fields": ["project", "projects"] if key == "project" else [key], "nested": key == "project"}
                   for key in collection_claims.MATCH_KEYS],
        "words": {"lists": save_state_notes.words(), "unicode": unicodedata.unidata_version},
        "observations": _observations(root) if categories is None or save_state_notes.CLAIMED in categories else None,
    }


def _pending_saves(root: Path) -> int:
    """How many saves of the caller's login wait. A door that cannot tell answers one, so that the engine refuses; the
    worker itself tells a door alone."""
    from . import read_door
    from .collection_store import runtime

    owed = runtime.owed_to_request(root, None)
    return int(read_door.in_door()) if owed is None else owed


def _plans(root: Path) -> dict[str, Any]:
    from . import capabilities, planning, planning_values

    values = planning_values.PlanningValues(root)
    try:
        registered = dict(values._registered(planning.STATUS_FIELD))  # noqa: SLF001
    except planning_values.Unavailable:
        registered = {}
    prefix = f"{planning.STATUS_FIELD}."
    names = {key.removeprefix(prefix) for key in (*planning_values._pack(), *registered)  # noqa: SLF001
             if key.startswith(prefix)}
    return {
        "title": "title",
        "lifecycle": "lifecycle",
        "status": planning.STATUS_FIELD,
        "live": "active",
        "settled": sorted(name for name in names if values.planning_class(name) not in (None, "open")),
        "unsaid": "open",
        "triage": capabilities.active_call_text("plan_memory", {"action": "triage"}),
    }


def _observations(root: Path) -> dict[str, Any]:
    """What tells a page that a collection declares as its own, and how far back the check looks."""
    from . import audit, due_state, read_engine_unit_state, record_governance, save_state_notes
    from . import structured_collections as collections
    from .kbdir import managed_join

    return {
        "now": dt.datetime.now(dt.UTC).isoformat(timespec="microseconds"),
        "lookback_days": due_state.OBSERVATION_LOOKBACK_DAYS,
        "grace_hours": due_state.OBSERVATION_GRACE_HOURS,
        "most_read": audit.BACKFILL_MAX_PAGES,
        "named": audit.BACKFILL_SAMPLE_REFS,
        "areas": list(audit._compiled_area_prefixes(root)),  # noqa: SLF001
        # As `audit._observation_page_signal` and `audit._observation_moment` have them.
        "evidence": managed_join("Evidence/"),
        "section": "## Description",
        "dates": ["captured", "created", "updated"],
        "companion": "governance_companion",
        "artifact": "artifact_path",
        "statuses": read_engine_unit_state.statuses(root),
        "units": read_engine_unit_state.state(root),
        "claims": {
            "lists": list(collections._CLAIM_LISTS),  # noqa: SLF001
            "most_words": collections._MAX_CLAIMS_PER_LIST,  # noqa: SLF001
            "most_values": collections._MAX_CLAIM_MATCH_VALUES,  # noqa: SLF001
            "active": "active",
            "most_derived": record_governance.MAX_DERIVED_VALUES,
            "route": save_state_notes.route([], {}),
        },
        "tracked": {
            "main": str(due_state.state_path(root)),
            "side": str(due_state.side_path(root)),
            "family": due_state.SIDE_FAMILY,
            "version": due_state.SCHEMA_VERSION,
            "is_behind": _is_behind(root),
            "kind": due_state.BACKFILL_KIND,
            "rule": audit.BACKFILL_RULE,
        },
    }


def _is_behind(root: Path) -> bool:
    """Whether this process holds entries of observations that the file of the due state does not hold yet.

    The projection's queue saves its file some seconds after a change, and Python reads what the queue holds. A door
    has no queue, so it cannot tell and says that it may be behind.
    """
    from . import due_state, due_state_queue, read_door, save_state_notes, vault

    def entries(payload: Any) -> tuple[Any, Any]:
        payload = payload or {}
        return (payload.get("categories") or {}).get(save_state_notes.CLAIMED) or {}, payload.get("backfill_cursors") or {}

    held = due_state_queue.payload(root)
    if held is due_state_queue.NOT_HELD:
        return read_door.in_door()
    try:
        saved = json.loads(vault.read_bytes_without_pinning(due_state.state_path(root)).decode("utf-8"))
    except FileNotFoundError:
        saved = None
    except (OSError, ValueError):
        return True
    return entries(held[1]) != entries(saved)
