"""The save sequences on collections that keep totals: each row of them moves a day's or a week's sums, counts and extremes.

A time index has no case here. Python starts one only for a query over more versions of rows than these cases make, so
`native/test_record_totals.py` compares it.
"""

from __future__ import annotations

from typing import Any

from .cases import READ, SAVED, Case, Replies, Step

_WHY = "An invented catch."
_EVERY = "[count, min, max, latest]"
#: The totals over each type of value, by no group, by one and by two.
_TOTALS = f"""rollups:
  by_day:
    bucket: day
    timestamp: day
    values:
      weight: [count, sum, avg, min, max, latest]
      crates: [count, sum, avg, min, max, latest]
      fresh: [count, latest]
      grade: {_EVERY}
      note: {_EVERY}
  by_week: {{bucket: week, timestamp: day, group_by: [grade, fresh], values: {{weight: [sum]}}}}
  landed_day: {{bucket: day, timestamp: landed, group_by: [quay], values: {{crates: [sum, min]}}}}
  rows_alone: {{bucket: week, timestamp: landed}}
"""
_FIELDS = """item_schema:
  natural_key: [boat]
  fields:
    boat: {type: string, required: true}
    day: {type: date}
    landed: {type: datetime, offset: zone}
    zone: {type: string}
    weight: {type: number}
    crates: {type: integer}
    fresh: {type: boolean}
    grade: {type: enum, enum: [1, 2.5, "prime"]}
    quay: {type: string}
    note: {type: string}
"""


def _manifest(title: str, end: str) -> str:
    return (f"---\ntype: collection\nexomem_id: 00000000-0000-4000-8000-0000000000{end}\ntitle: {title}\n"
            "semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\n"
            f"storage: {{strategy: sqlite, source: Items, format_version: 1}}\n{_TOTALS}{_FIELDS}---\n")


def _made(title: str, end: str) -> tuple[Step, Step]:
    """A new collection with totals. It comes beside one that the vault has, whose folder says how the vault is laid out."""
    def arguments(replies: Replies) -> dict[str, Any]:
        records = replies[0]["contract"]["path"].rsplit("/", 2)[0]
        return {"operation": "records.create", "arguments": {
            "manifest_path": f"{records}/{title}/_collection.md", "manifest_text": _manifest(title, end), "why": _WHY}}

    return (Step("inspect_memory", {"operation": "records.inspect", "arguments": {"collection": "Harbor deliveries"}}, READ),
            Step("manage_memory", arguments, READ))  # `SAVED` asks for a row or a page as the proof, and it stores neither


def _land(title: str, boat: str, **item: Any) -> Step:
    return Step("add_record", {"collection": title, "item": {"boat": boat, **item}, "why": _WHY}, SAVED)


def _amend(title: str, step: int, **changes: Any) -> Step:
    """A change of the row that an earlier step of the case saved."""
    return Step("edit_record", lambda replies: {
        "collection": title, "record": replies[step]["id"], "changes": changes, "why": _WHY}, SAVED)


def _rows(title: str) -> Step:
    return Step("query_records", {"collection": title}, READ)


def _retract(title: str, step: int) -> Step:
    """Take back the row that an earlier step of the case saved."""
    return Step("manage_memory", lambda replies: {"operation": "records.retract", "arguments": {
        "collection": title, "item_id": replies[step]["id"], "why": _WHY}}, SAVED)


_LANDED, _AMENDED, _TAKEN = "Herring landings", "Mackerel landings", "Sprat landings"
_FIRST = {"day": "2026-03-02", "landed": "2026-03-01T23:30:00Z", "zone": "+02:00", "weight": 0.1, "crates": 3, "fresh": True,
          "grade": 1, "quay": "south", "note": "a"}
_SECOND = {"day": "2026-03-02", "landed": "2026-03-02T08:00:00+01:00", "weight": 0.2, "crates": 9, "fresh": False,
           "grade": "prime", "note": "\u00e9 \"b\""}

CASES = (
    Case("add_record/totals", (
        *_made(_LANDED, "e1"),
        _land(_LANDED, "Heron", **_FIRST), _land(_LANDED, "Brent", **_SECOND),
        _land(_LANDED, "Gannet", day="2026-03-08", weight=1.0, crates=0, grade=2.5),
        _land(_LANDED, "Petrel", weight=4), _rows(_LANDED),  # no total has a row without a day
    )),
    Case("edit_record/totals", (
        *_made(_AMENDED, "e2"),
        _land(_AMENDED, "Heron", **_FIRST), _land(_AMENDED, "Brent", **_SECOND),
        _amend(_AMENDED, 2, weight=0.3, crates=12, note=None),  # the least goes up and becomes the greatest
        _amend(_AMENDED, 3, day="2026-03-09"),  # to the next week, and out of a day that it held the latest value of
        _amend(_AMENDED, 5, fresh=True, zone="-05:00"),  # to another group
        _amend(_AMENDED, 4, day=None, landed=None), _rows(_AMENDED),  # the last row of its day goes
    )),
    Case("change_records/totals", (
        *_made(_TAKEN, "e3"),
        _land(_TAKEN, "Heron", **_FIRST), _land(_TAKEN, "Brent", **_SECOND), _land(_TAKEN, "Petrel", weight=4),
        _retract(_TAKEN, 3), _retract(_TAKEN, 4), _rows(_TAKEN),  # the greatest leaves its day, and a row without one goes
        _land(_TAKEN, "Brent", day="2026-03-02", weight=0.05), _retract(_TAKEN, 2), _rows(_TAKEN),
    )),
)
