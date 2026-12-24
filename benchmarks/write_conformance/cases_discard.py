"""The discards of a refused row: one of a new row and one of a change, one of two, and one that is asked for twice. After
each one the same row is saved as it should have been. `cases` adds them to its own."""

from __future__ import annotations

from typing import Any

from .cases import _DELIVERIES, READ, SAVED, Case, Replies, Step, _amend, _deliver, _reply, _rows
from .cases_changes import _discard, _door

_WRONG = "SCHEMA_FIELD_TYPE"
_NO_REASON = "INVALID_RECORD_RATIONALE"
_LONGEST = "\u00c9" * 256


def _held(replies: Replies, step: int) -> str:
    return replies[step]["error"]["retry"]["arguments"]["held"]


def _because(step: int, why: str, expect: str = SAVED) -> Step:
    return _door("discard", lambda replies: {"held": _held(replies, step), "why": why}, expect)


def _inspect() -> Step:
    return Step("inspect_memory", {"operation": "records.inspect", "arguments": {"collection": _DELIVERIES}}, READ)


def _resumed(step: int, quantity: Any) -> Step:
    """Save the new row that ``step`` was refused for, from what Python kept of it."""
    return Step("add_record", lambda replies: {
        "collection": _DELIVERIES, "held": _held(replies, step), "item": {"quantity": quantity}, "why": "An invented count."}, SAVED)


CASES: tuple[Case, ...] = (
    Case("change_records/discard_new_row", (
        _deliver("mallet", "2026-04-01", "many", expect=_WRONG), _discard(0), _inspect(), _deliver("mallet", "2026-04-01", 2), _rows(),
    )),
    Case("change_records/discard_change", (
        _deliver("chisel", "2026-04-02", 1), _amend(_reply(0, "id"), {"quantity": "many"}, expect=_WRONG), _discard(1), _inspect(),
        _amend(_reply(0, "id"), {"quantity": 4}), _rows(),
    )),
    # The second refused row stays, and a save goes on from it.
    Case("change_records/discard_one_of_two", (
        _deliver("auger", "2026-04-03", "many", expect=_WRONG), _deliver("rasp", "2026-04-03", "some", expect=_WRONG), _discard(0),
        _inspect(), _resumed(1, 3), _deliver("auger", "2026-04-03", 5), _rows(),
    )),
    Case("change_records/discard_twice", (
        _deliver("bodkin", "2026-04-04", "many", expect=_WRONG), _discard(0), _discard(0, expect="HELD_NOT_FOUND"),
        # The same call is refused under the same id as before.
        _deliver("bodkin", "2026-04-04", "many", expect=_WRONG), _discard(3), _inspect(), _deliver("bodkin", "2026-04-04", 1), _rows(),
    )),
    Case("change_records/discard_reason", (
        _deliver("adze", "2026-04-05", "many", expect=_WRONG), _because(0, "", _NO_REASON), _because(0, _LONGEST + "x", _NO_REASON),
        _because(0, "Es waren drei K\u00f6rbe \u2014 \u65e5\u672c \U0001f331"), _inspect(),
        _deliver("awl", "2026-04-05", "many", expect=_WRONG), _because(5, _LONGEST), _deliver("adze", "2026-04-05", 1), _rows(),
    )),
)
