"""The saves of rows that go through the write door: a row that is taken back and comes back, and a refused row that is
thrown away. `cases` adds them to its own."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from .cases import (
    _DELIVERIES,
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
        _deliver("cleat", "2026-03-20", 1, effective_at="2026-03-21"), _retract(0),
        _deliver("cleat", "2026-03-20", 3, effective_at="2026-03-20", expect="EFFECTIVE_BEFORE_CURRENT"),
        _deliver("cleat", "2026-03-20", 3, effective_at="2026-03-22"), _rows(),
    )),
    Case("change_records/discard", (
        _deliver("windlass", "2026-03-21", "many", expect="SCHEMA_FIELD_TYPE"), _discard(0), _discard(0, expect="HELD_NOT_FOUND"),
        _rows(),
    )),
    Case("change_records/meanwhile_row", (
        _deliver("hawser", "2026-03-22", 1),
        _retract(0, meanwhile=(Row(_DELIVERIES, {"item": "bollard", "date": "2026-03-22", "quantity": 1}),)), _rows(),
    )),
    Case("change_records/meanwhile_same_row", (
        _deliver("capstan", "2026-03-23", 1),
        _retract(0, expect="STALE_ITEM", meanwhile=(Row(_DELIVERIES, {"quantity": 5}, of="capstan"),)), _rows(),
    )),
)
