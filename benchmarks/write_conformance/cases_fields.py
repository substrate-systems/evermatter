"""The save sequences whose saves add fields to their collection: Python revises the manifest first, then saves the row.

`cases.py` takes them into its own. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import _DREDGING, READ, SAVED, Case, Replies, Step, _plan, _plans, _reply, _rows

#: A run of one command makes only its own cases, so each has a collection of its own.
_LOANS, _RETURNS = "Tool loans", "Tool returns"


def _lent(tool: str, *names: str, collection: str = _LOANS, **more: Any) -> Step:
    """A new row that has ``more`` in this order. The fields ``names`` are new, in the order of the call."""
    return Step("add_record", {
        "collection": collection, "item": {"tool": tool, "keeper": "Ines", **more}, "why": "An invented loan.",
        **({"options": {"new_fields": list(names)}} if names else {}),
    }, SAVED)


def _amended(step: int, changes: dict[str, Any], *names: str) -> Step:
    def arguments(replies: Replies) -> dict[str, Any]:
        return {"collection": _RETURNS, "record": _reply(step, "id")(replies), "changes": changes,
                "why": "An invented correction.", **({"options": {"new_fields": list(names)}} if names else {})}

    return Step("edit_record", arguments, SAVED)


def _replanned(**more: Any) -> Step:
    return Step("edit_plan_item", lambda replies: {
        "collection": _DREDGING, "plan_item": replies[0]["id"], "why": "An invented turn of the weather.", **more}, SAVED)


def _set_up(collection: str) -> Step:
    """A collection of the case's own, to which the next rows add fields."""
    return Step("add_record", {
        "collection": collection, "new_collection": {"natural_key": ["tool"]}, "item": {"tool": "maul", "keeper": "Ines"},
        "why": "An invented loan."}, SAVED)


def _lent_from(collection: str) -> Step:
    return Step("query_records", {"collection": collection}, READ)


_LENT, _RETURNED = _lent_from(_LOANS), _lent_from(_RETURNS)

#: A new field of the fixture's own collection. It comes before all others: a later case leaves a refused row there, and
#: the engine adds no field beside one.
FIRST = Case("add_record/new_field_of_the_fixture", (
    Step("add_record", {
        "collection": "Harbor deliveries", "item": {"item": "oars", "date": "2026-04-01", "quantity": 1, "wood": "ash"},
        "why": "An invented delivery.", "options": {"new_fields": ["wood"]}}, SAVED), _rows(),
))

CASES = (
    # Neither the names of a row nor those of a call are in the order of the alphabet, and the two orders differ.
    Case("add_record/new_fields", (
        _set_up(_LOANS), _lent("adze", "wood", wood="ash"), _LENT,
        _lent("saw", "teeth", "blade", teeth=40, blade="wide"),
        _lent("plane", "sole", "weight", "back", weight=2.5, back="2026-04-03", sole=True), _LENT,
        _lent("chisel", "wood", wood="elm"), _lent("gouge"), _LENT,
    )),
    Case("edit_record/new_fields", (
        _set_up(_RETURNS), _lent("mallet", collection=_RETURNS),
        _amended(1, {"seen": "2026-04-08", "keeper": "Marlowe"}, "seen"), _RETURNED,
        _amended(2, {"seen": "2026-04-09"}), _RETURNED,
    )),
    Case("add_plan_item/window", (
        _plan("Survey the bar", window_start="2026-05-01", window_end="2026-05-04"), _plans(),
    )),
    Case("edit_plan_item/window", (
        _plan("Mark the bar"), _replanned(changes={"window_start": "2026-05-02"}), _plans(),
    )),
)
