"""The save sequences on collections whose manifest declares child tables: fields that hold a list of rows of their own."""

from __future__ import annotations

from typing import Any

from .cases import READ, SAVED, Case, Replies, Step

_WHY = "An invented survey."
_SOUNDINGS = """    - field: soundings
      label: Soundings
      columns:
        - {field: name, label: Name, type: string}
        - {field: depth, label: Depth, type: number}
        - {field: source, label: Source, type: link, link_kind: note}
"""
_CREW = """    - field: crew
      columns:
        - {field: name, type: string}
        - {field: since, type: date}
"""
_VIEWS = "views:\n  Depths:\n    query: {expand_child: soundings, columns: [name, depth]}\n"
_TOTALS = "rollups:\n  by_day: {bucket: day, timestamp: day, values: {weight: [count, sum, max]}}\n"
_LISTED = "{type: array, items: {type: object}}"


def _manifest(title: str, end: str) -> str:
    return (f"---\ntype: collection\nexomem_id: 00000000-0000-4000-8000-0000000000{end}\ntitle: {title}\n"
            "semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\n"
            "storage: {strategy: sqlite, source: Items, format_version: 1}\n"
            f"record_presentation:\n  version: 1\n  summary: [boat]\n  tables:\n{_SOUNDINGS}{_CREW}{_VIEWS}{_TOTALS}"
            "item_schema:\n  natural_key: [boat]\n  fields:\n    boat: {type: string, required: true}\n    day: {type: date}\n"
            f"    weight: {{type: number}}\n    soundings: {_LISTED}\n    crew: {_LISTED}\n    note: {{type: string}}\n---\n")


def _made(title: str, end: str) -> tuple[Step, Step]:
    """A new collection. It comes beside one that the vault has, whose folder says how the vault is laid out."""
    def arguments(replies: Replies) -> dict[str, Any]:
        records = replies[0]["contract"]["path"].rsplit("/", 2)[0]
        return {"operation": "records.create", "arguments": {
            "manifest_path": f"{records}/{title}/_collection.md", "manifest_text": _manifest(title, end), "why": _WHY}}

    return (Step("inspect_memory", {"operation": "records.inspect", "arguments": {"collection": "Harbor deliveries"}}, READ),
            Step("manage_memory", arguments, READ))  # `SAVED` asks for a row or a page as the proof, and it stores neither


def _sail(title: str, boat: str, **item: Any) -> Step:
    return Step("add_record", {"collection": title, "item": {"boat": boat, **item}, "why": _WHY}, SAVED)


def _amend(title: str, step: int, **changes: Any) -> Step:
    """A change of the row, by the id that it has since this earlier step of the case."""
    return Step("edit_record", lambda replies: {
        "collection": title, "record": replies[step]["id"], "changes": changes, "why": _WHY}, SAVED)


def _retract(title: str, step: int) -> Step:
    """Take back the row that an earlier step of the case saved."""
    return Step("manage_memory", lambda replies: {"operation": "records.retract", "arguments": {
        "collection": title, "item_id": replies[step]["id"], "why": _WHY}}, SAVED)


def _rows(title: str, **more: Any) -> Step:
    return Step("query_records", {"collection": title, **more}, READ)


_SAILED, _AMENDED, _TAKEN = "Bay surveys", "Fjord surveys", "Reef surveys"
_EAST = {"name": "east", "depth": 4.5, "source": "[[Harbor tide table]]"}
#: Its cells are in another order than the columns, and one has no column.
_WEST = {"remark": {"zone": "x", "at": [1, None]}, "depth": 7, "name": "west \"b\""}
_INES = {"name": "Ines", "since": "2024-02-29"}

CASES = (
    Case("add_record/child_tables", (
        *_made(_SAILED, "e4"),
        _sail(_SAILED, "Heron", day="2026-03-02", weight=0.1, soundings=[_EAST, _WEST], crew=[_INES]),
        _sail(_SAILED, "Brent", day="2026-03-02", weight=0.2, soundings=[]), _sail(_SAILED, "Petrel", crew=[_INES, {}]),
        _rows(_SAILED), _rows(_SAILED, options={"expand_child": "soundings"}),  # a query of the table is Python's
    )),
    Case("edit_record/child_tables", (
        *_made(_AMENDED, "e5"),
        _sail(_AMENDED, "Heron", day="2026-03-02", weight=0.1, soundings=[_EAST], crew=[_INES]),
        _amend(_AMENDED, 2, soundings=[_WEST, _EAST]), _amend(_AMENDED, 3, soundings=[_EAST, _WEST]),  # the order alone
        _amend(_AMENDED, 4, crew=None, weight=0.4), _amend(_AMENDED, 5, note="Seen."), _rows(_AMENDED),
    )),
    Case("change_records/child_tables", (
        *_made(_TAKEN, "e6"),
        _sail(_TAKEN, "Heron", day="2026-03-02", weight=0.1, soundings=[_EAST]), _sail(_TAKEN, "Brent", soundings=[_WEST]),
        _retract(_TAKEN, 2), _sail(_TAKEN, "Heron", soundings=[_WEST], crew=[_INES]), _rows(_TAKEN),
    )),
)
