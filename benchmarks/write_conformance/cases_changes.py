"""The saves of rows that go through the write door: a row that is taken back and comes back, and a refused row that is
thrown away. `cases` adds them to its own."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from .cases import (
    _DELIVERIES,
    _PYTHONS,
    SAVED,
    Case,
    Edit,
    Replies,
    Row,
    Step,
    _amend,
    _deliver,
    _reply,
    _rows,
    _search,
)


def _door(
    operation: str, given: Callable[[Replies], dict[str, Any]], expect: str = SAVED, *, meanwhile: Sequence[Edit | Row] = (),
) -> Step:
    return Step("manage_memory", lambda replies: {"operation": f"records.{operation}", "arguments": {
        "collection": _DELIVERIES, "why": "An invented second look.", **given(replies)}}, expect, meanwhile=meanwhile)


def _retract(step: int, expect: str = SAVED, *, meanwhile: Sequence[Edit | Row] = ()) -> Step:
    """Take the row back as the reply of ``step`` names it."""
    return _door("retract", lambda replies: {"item_id": replies[step]["id"]}, expect, meanwhile=meanwhile)


def _discard(step: int, expect: str = SAVED) -> Step:
    """Throw away what ``step`` was refused for."""
    return _door("discard", lambda replies: {"held": replies[step]["error"]["retry"]["arguments"]["held"]}, expect)


def _correct(row: int, step: int, changes: dict[str, Any], expect: str = SAVED, **more: Any) -> Step:
    """Edit the row that the reply of step ``row`` names, in place of what the save of ``step`` said."""
    return Step("edit_record", lambda replies: {
        "collection": _DELIVERIES, "record": replies[row]["id"], "changes": changes, "why": "An invented second count.",
        "options": {"corrects": replies[step]["timeline"]["transition_id"]}, **more}, expect)


CASES: tuple[Case, ...] = (
    Case("change_records/retract", (
        _deliver("netting", "2026-03-17", 2, body="Two rolls.\n"), _retract(0), _rows(), _search("netting delivery"),
        _retract(0, expect="ITEM_NOT_FOUND"),
    )),
    Case("change_records/stale_id", (
        _deliver("canvas", "2026-03-18", 1), _amend(_reply(0, "id"), {"quantity": 2}), _retract(0, expect="STALE_ITEM"), _rows(),
    )),
    Case("change_records/bring_back", (
        _deliver("fender", "2026-03-19", 2, body="One is torn.\n"), _retract(0), _deliver("fender", "2026-03-19", 5), _rows(),
        _amend(_reply(2, "id"), {"quantity": 6}), _retract(4), _rows(),
    )),
    # The row keeps its history, so a value from before its last one is no new row's.
    Case("change_records/bring_back_dated", (
        _deliver("cleat", "2026-03-20", 1, effective_at="2026-03-01"), _retract(0),
        _deliver("cleat", "2026-03-20", 3, effective_at="2026-02-28", expect="EFFECTIVE_BEFORE_CURRENT"),
        _deliver("cleat", "2026-03-20", 3, effective_at="2026-03-02"), _rows(),
    )),
    Case("change_records/discard", (
        _deliver("windlass", "2026-03-21", "many", expect="SCHEMA_FIELD_TYPE"), _discard(0), _discard(0, expect="HELD_NOT_FOUND"),
        _rows(),
    ), python=_PYTHONS),
    Case("change_records/meanwhile_row", (
        _deliver("hawser", "2026-03-22", 1),
        _retract(0, meanwhile=(Row(_DELIVERIES, {"item": "bollard", "date": "2026-03-22", "quantity": 1}),)), _rows(),
    )),
    Case("change_records/meanwhile_same_row", (
        _deliver("capstan", "2026-03-23", 1),
        _retract(0, expect="STALE_ITEM", meanwhile=(Row(_DELIVERIES, {"quantity": 5}, of="capstan"),)), _rows(),
    )),
    # A correction of the latest value, by its value and then by its time. The first save has no value left to correct.
    Case("edit_record/corrects", (
        _deliver("grapnel", "2026-03-24", 3, effective_at="2026-03-05"), _correct(0, 0, {"quantity": 4}), _rows(),
        _correct(1, 1, {}, effective_at="2026-03-06"), _rows(),
        _correct(3, 0, {"quantity": 5}, expect="TIMELINE_POINT_NOT_FOUND"),
    )),
    # A correction of a value of the past leaves the present one. It may not go behind the value that follows.
    Case("edit_record/corrects_the_past", (
        _deliver("swivel", "2026-03-25", 1, effective_at="2026-03-05"),
        Step("edit_record", lambda replies: {
            "collection": _DELIVERIES, "record": replies[0]["id"], "changes": {"quantity": 2}, "why": "An invented return.",
            "effective_at": "2026-03-08"}, SAVED),
        _correct(1, 0, {"quantity": 6}, effective_at="2026-03-06"), _rows(),
        _correct(2, 2, {"quantity": 6}, effective_at="2026-03-09", expect="TIMELINE_ORDER_CONFLICT"),
    )),
)
