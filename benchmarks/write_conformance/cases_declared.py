"""The cases of a collection and of a plan that their caller declares with a whole manifest. `cases` adds them to its own.

Each create is followed by the reads and the rows of the new collection, which nothing takes until Python has finished it.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .cases import _DELIVERIES, _REFUSED, READ, SAVED, Case, Replies, Row, Step

_WHY = "An invented register."
_TOOL = "tool: {type: string, required: true}"
_TOOLS = f"{_TOOL}\nmass: {{type: number}}\nlent: {{type: boolean}}\nbought: {{type: date}}"
_CORE = "\n".join(f"{name}: {{type: string}}" for name in (
    "kind", "status", "lifecycle", "priority", "commitment", "horizon", "health"))


def _manifest(title: str, fields: str, key: str, *, profile: str = "records", id: str = "", more: str = "",
              body: str = "", mode: str = "view_mode: summary\n") -> str:
    lines = "".join(f"    {line}\n" for line in fields.split("\n"))
    named = f"exomem_id: {id}\n" if id else ""
    return (f"---\ntype: collection\n{named}title: {title}\nsemantic_profile: {profile}\ncollection_version: 1\n"
            f"schema_version: 1\nlifecycle: active\n{mode}storage: {{strategy: sqlite, source: Items, format_version: 1}}\n"
            f"item_schema:\n  natural_key: {key}\n  fields:\n{lines}{more}---\n{body}")


def _where(title: str) -> Step:
    """A read whose answer says where this vault keeps its collections. The other steps count from it."""
    return Step("inspect_memory", {"operation": "records.inspect", "arguments": {"collection": title}}, READ)


def _declare(folder: str, text: str, expect: str = READ, *, layer: str = "Records", meanwhile: Any = (),
             **more: Any) -> Step:
    """Create the collection of ``text``, beside the one that the first step of the case read. The scorer proves a save by a
    page or a record, and this is neither, so it is no claim."""
    def arguments(replies: Replies) -> dict[str, Any]:
        below = re.findall(r'"((?:[^"/]+/)*)Records/[^"]+/_collection\.md"', json.dumps(replies[0], ensure_ascii=False))[0]
        family = "plans" if layer == "Planning" else "records"
        return {"operation": f"{family}.create", "arguments": {
            "manifest_path": f"{below}{layer}/{folder}/_collection.md", "manifest_text": text, "why": _WHY, **more}}

    return Step("manage_memory", arguments, expect, meanwhile=meanwhile)


def _add(title: str, item: dict[str, Any]) -> Step:
    return Step("add_record", {"collection": title, "item": item, "why": _WHY}, SAVED)


def _rows(title: str) -> Step:
    return Step("query_records", {"collection": title}, READ)


def _seen(title: str, item: dict[str, Any]) -> tuple[Step, ...]:
    """What a reader sees of a new collection, before and after its first row."""
    return _where(title), _rows(title), _add(title, item), _rows(title), _where(title)


CASES: tuple[Case, ...] = (
    Case("declare_collection/one_field_of_each_kind", (
        _where(_DELIVERIES),
        _declare("Tool wall", _manifest("Tool wall", _TOOLS, "[tool]", id="00000000-0000-4000-8000-0000000000e1")),
        *_seen("Tool wall", {"tool": "maul", "mass": 2.5, "lent": True, "bought": "2026-03-06"}),
    )),
    Case("declare_collection/without_an_id", (
        _where(_DELIVERIES),
        _declare("Étude 港口", _manifest("'Étude: 港口'  # by hand", _TOOLS, "[tool, bought]", body="\nThe wall.\n"),
                 scaffold=False),
        *_seen("Étude: 港口", {"tool": "saw", "bought": "2026-03-07"}),
    )),
    Case("declare_collection/links", (  # the indexes of dates and of links follow the first row
        _where(_DELIVERIES),
        _declare("Bed list", _manifest(
            "Bed list", "plant: {type: string, required: true}\nsown: {type: date}\npage: {type: link, relation: links_to}\n"
                        "next: {type: datetime}", "[plant]", more="dated: {starts: sown, due: next}\n")),
        *_seen("Bed list", {"plant": "fern", "sown": "2026-03-01", "page": "[[Harbor tide log]]"}),
    )),
    Case("declare_collection/meanwhile_row", (
        _where(_DELIVERIES),
        _declare("Peg board", _manifest("Peg board", _TOOL, "[tool]"), meanwhile=(
            Row(_DELIVERIES, {"item": "pegs", "date": "2026-03-19", "quantity": 4}),)),
        *_seen("Peg board", {"tool": "awl"}), _rows(_DELIVERIES),
    )),
    Case("declare_collection/plan", (  # the scaffold adds each core field, and a view
        _where(_DELIVERIES),
        _declare("Shed works", _manifest("Shed works", "title: {type: string, required: true}", "[title]", profile="planning"),
                 layer="Planning"),
        Step("query_plan_items", {"collection": "Shed works"}, READ),
        Step("add_plan_item", {"collection": "Shed works", "item": {"title": "Mend the roof"}, "why": _WHY}, SAVED),
        Step("query_plan_items", {"collection": "Shed works"}, READ),
    )),
    Case("declare_collection/plan_with_core", (
        _where(_DELIVERIES),
        _declare("Fence works", _manifest("Fence works", f"title: {{type: string, required: true}}\n{_CORE}", "[title]",
                                          profile="planning"), layer="Planning", scaffold=False),
        Step("add_plan_item", {"collection": "Fence works", "item": {"title": "Paint the gate"}, "why": _WHY}, SAVED),
        Step("query_plan_items", {"collection": "Fence works"}, READ),
    )),
    Case("declare_collection/place_that_is_held", (
        _where(_DELIVERIES),
        _declare("Harbor deliveries", _manifest("Tool rack", _TOOL, "[tool]"), expect="COLLECTION_STORE_MARKER_CONFLICT"),
    ), python=_REFUSED),
)
