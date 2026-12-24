"""What the read engine needs to know to answer `review_memory` with ``mode="plan-progress"``.

``native/read-engine/src/progress/mod.rs`` names what it does with each value. Every one comes from the function, the
registry or the constant that `plan_progress.review` decides by, and none is the result of a read of the store: the
engine reads the plans, the views and the pages itself, from one snapshot.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from itertools import product
from pathlib import Path
from typing import Any

#: The most text and the most values that a planning query's reply holds (`planning._valid_query_payload` and
#: `planning._json_value`, which keep them as literals). Past one of them Python counts the collection unavailable.
_REPLY_CAPS = {"string_bytes": 32 * 1024, "reply_bytes": 64 * 1024, "nodes": 4096}


def frame_state(
    vault_root: Path, *, surface_kind: str = "mcp", pending_saves: int = 0, now: dt.datetime | None = None,
) -> dict[str, Any]:
    """The frame's ``state`` for this operation: ``read``, ``records`` and ``progress``.

    ``pending_saves`` is what `read_engine_client.records_frame_state` says of it. ``now`` is the time that the reply
    names; without it, the time of this call.
    """
    from . import read_engine_client

    root = Path(vault_root)
    # A list of the collections says which are kept in files; an aggregate, what a view with one depends on.
    records = read_engine_client.records_frame_state(
        root, {"action": "inspect", "aggregate": "count"}, flat=True, pending_saves=pending_saves)
    listed = records["list"]
    unreadable = listed is not None and json.loads(listed["members"])["unreadable_manifests"]
    return {
        "read": read_engine_client.read_frame_state(root, surface_kind=surface_kind),
        "records": {**records, "list": None},
        "progress": state(root, in_store=listed is not None and not unreadable, now=now),
    }


def state(vault_root: Path, *, in_store: bool, now: dt.datetime | None = None) -> dict[str, Any]:
    """The frame's ``state.progress``. ``in_store`` says that no collection of the vault lies in a file, not even one
    whose manifest cannot be read: Python counts such a one, and the engine sees the store alone."""
    from . import plan_progress, query_data, record_formats, record_governance

    at = now if now is not None else dt.datetime.now(tz=dt.UTC)
    return {
        "mode": plan_progress.MODE,
        "generated_at": at.astimezone(dt.UTC).isoformat().replace("+00:00", "Z"),
        "in_store": in_store,
        "intent": list(plan_progress._INTENT_FIELDS),  # noqa: SLF001
        "evidence": plan_progress._EVIDENCE_FIELD,  # noqa: SLF001
        "motivation": plan_progress._MOTIVATION_FIELD,  # noqa: SLF001
        "roles": list(plan_progress.ROLES),
        "unavailable": list(plan_progress.UNAVAILABLE_REASONS),
        "superseded": plan_progress._SUPERSEDED_STATUS,  # noqa: SLF001
        "rules": _rules(vault_root),
        "limits": {
            "default_items": plan_progress.DEFAULT_ITEM_LIMIT,
            "max_items": plan_progress.MAX_ITEM_LIMIT,
            "executions": plan_progress.DEFAULT_EXECUTION_BUDGET,
            "identities": plan_progress.DEFAULT_MOTIVATION_BUDGET,
            "evidence": plan_progress.MAX_EVIDENCE,
            "motivation": plan_progress.MAX_MOTIVATION,
            "view_rows": query_data.DEFAULT_LIMIT,
            "view_bytes": query_data.MAX_RESPONSE_BYTES - record_governance.LINKS_WITHOUT_PAGE_MAX_BYTES,
            "token_bytes": record_formats._MAX_TOKEN_PAYLOAD_BYTES,  # noqa: SLF001
            **_REPLY_CAPS,
        },
    }


def _rules(root: Path) -> dict[str, Any] | None:
    """What an item of a plan may hold for `planning.normalize_item` to read it, and which items the review takes.

    None where the vault's Planning values cannot be read: the engine then leaves the review to Python.
    """
    from . import planning
    from .collection_profiles import PLANNING_PROFILE
    from .collection_store import types
    from .planning_values import PlanningValues, Unavailable
    from .save_state_records import _registered, _standing

    values = PlanningValues(root)
    try:
        kinds, statuses, commitments = (
            _registered(values, name) for name in ("kind", planning.STATUS_FIELD, planning.COMMITMENT_FIELD))
        standings = {status: _stored_standing(values, status, _standing(values, status)) for status in statuses}
        selected = _selected(sorted(planning._LIFECYCLES), statuses, commitments)  # noqa: SLF001
    except (Unavailable, ValueError):
        return None
    return {
        "governed": sorted(values.fields()),
        "required": sorted(planning._AREA_FORBIDDEN & set(values.fields())),  # noqa: SLF001
        "standings": standings,
        "areas": [kind for kind in kinds if planning._is_area({"kind": kind})],  # noqa: SLF001
        "not_in_areas": sorted(planning._AREA_FORBIDDEN),  # noqa: SLF001
        "lifecycles": sorted(planning._LIFECYCLES),  # noqa: SLF001
        "selected": selected,
        "references": sorted(reference.field for name in types.builtin_types()[PLANNING_PROFILE.name].validators
                             for reference in types.named_validator(name).references()),
        # The fields that `planning.normalize_item` has a rule of its own for.
        "fields": {
            "title": "title", "kind": "kind", "status": planning.STATUS_FIELD, "lifecycle": "lifecycle",
            "commitment": planning.COMMITMENT_FIELD, "horizon": "horizon", "tags": "tags", "execution": "execution",
            "window": [planning.WINDOW_START, planning.WINDOW_END],
        },
    }


def _stored_standing(values: Any, status: str, standing: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """The part of a status's standing that a stored item may have too: Python judges an archived item that did not
    change by the shipped values alone."""
    from . import planning
    from .save_state_records import STANDING
    from .structured_collections import CollectionError

    def reads(row: tuple[str, ...]) -> bool:
        item = {"status": status, **dict(zip(STANDING, row, strict=True))}
        try:
            planning._validate_lifecycle(item, values, item)  # noqa: SLF001
        except CollectionError:
            return False
        return True

    first, *others = STANDING
    kept = [name for name in standing[first] if all(reads((name, *row)) for row in product(*(standing[o] for o in others)))]
    return {**standing, first: kept}


def _selected(lifecycles: list[str], statuses: list[str], commitments: list[str]) -> dict[str, str]:
    """The one lifecycle, status and commitment of an item that the review takes, asked of its own rule."""
    from . import plan_progress

    evidence = [{"collection": ".", "role": plan_progress.ROLES[0], "view": "."}]
    taken = [
        row for row in (
            {"lifecycle": lifecycle, "status": status, "commitment": commitment}
            for lifecycle, status, commitment in product(lifecycles, statuses, commitments))
        if plan_progress.selects_item({**row, plan_progress._EVIDENCE_FIELD: evidence})  # noqa: SLF001
    ]
    if len(taken) != 1:
        raise ValueError("the review takes items of more than one standing, which the engine does not port")
    return taken[0]
