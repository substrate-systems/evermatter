"""The saves of a row and of a plan item with links, tags and classes, each in a collection that its case makes.

`cases` adds them to its own. Everything here is invented.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .cases import READ, SAVED, TIDE, Case, Replies, Step, _read, _reply

_WHY = "An invented link."
_TEXTS = "{type: array, items: {type: string}}"
_LINKS = "{type: array, items: {type: link}}"
_OBJECTS = "{type: array, items: {type: object}}"
_PLAIN = ("kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "area", "parent")
_PLAN = "    title: {type: string, required: true}\n" + "".join(f"    {name}: {{type: string}}\n" for name in _PLAIN) + (
    f"    tags: {_TEXTS}\n    execution: {_OBJECTS}\n    motivation: {_TEXTS}\n    results: {_LINKS}\n")
_ROW = f"    bird: {{type: string, required: true}}\n    journal: {{type: link}}\n    pages: {_LINKS}\n    tags: {_TEXTS}\n    classes: {_TEXTS}\n"
_AGREED = {"kind": "outcome", "status": "active", "commitment": "committed", "horizon": "quarter"}


def _made(
    title: str, number: str, *, more: str = "", is_plan: bool = False, fields: str = "", strategy: str = "sqlite",
) -> tuple[Step, Step, Step]:
    """A new collection, once a read has said where this vault keeps its pages, and the first read of it. Its rows have the
    usual fields, and ``fields`` beside them."""
    family, key, usual = ("plans", "title", _PLAN) if is_plan else ("records", "bird", _ROW)
    text = (f"---\ntype: collection\nexomem_id: 00000000-0000-4000-8000-0000000000{number}\ntitle: {title}\n"
            f"semantic_profile: {'planning' if is_plan else 'records'}\ncollection_version: 1\nschema_version: 1\n"
            f"lifecycle: active\nstorage: {{strategy: {strategy}, source: Items, format_version: 1}}\n{more}"
            f"item_schema:\n  natural_key: [{key}]\n  fields:\n{usual}{fields}---\n")

    def create(replies: Replies) -> dict[str, Any]:
        above = replies[0]["path"].partition("Insights/")[0].removesuffix("Notes/")
        folder = above + ("Planning" if is_plan else "Records")
        return {"operation": f"{family}.create", "arguments": {
            "manifest_path": f"{folder}/{title}/_collection.md", "manifest_text": text, "why": _WHY}}

    query = "query_plan_items" if is_plan else "query_records"
    # The reply to a creation names no row that could prove it, so the step claims no save. A refusal still fails the
    # run, and the rows that the creation stores are compared as those of any step.
    return _read(TIDE), Step("manage_memory", create, READ), Step(query, {"collection": title}, READ)


def _call(tool: str, title: str, part: str, given: dict[str, Any], expect: str = SAVED, **more: Any) -> Step:
    """A save whose values may be functions of the earlier replies."""
    def filled(value: Any, replies: Replies) -> Any:
        if isinstance(value, list):
            return [filled(each, replies) for each in value]
        return value(replies) if callable(value) else value

    return Step(tool, lambda replies: {
        "collection": title, "why": _WHY, part: {name: filled(value, replies) for name, value in given.items()},
        **{name: filled(value, replies) for name, value in more.items()},
    }, expect)


_PAGE: Callable[[Replies], Any] = _reply(0, "ref")
_LAST: Callable[[Replies], Any] = _reply(-1, "id")
_BIRDS, _PAPERS, _AIMS, _TURNS, _WAITS = "Quay birds", "Quay papers", "Quay aims", "Quay turns", "Quay waits"

CASES = (
    Case("add_record/links", (
        *_made(_BIRDS, "f1"),
        _call("add_record", _BIRDS, "item", {"bird": "tern", "journal": _PAGE, "pages": [_PAGE, _PAGE], "tags": ["Tide", "tide"]}),
        _call("add_record", _BIRDS, "item", {"bird": "gull", "journal": f"[[{TIDE}]]"}),
        Step("query_records", {"collection": _BIRDS}, READ),
    )),
    Case("edit_record/links_under_a_floor", (
        *_made(_PAPERS, "f2", more="sensitivity: [health]\n"),
        _call("add_record", _PAPERS, "item", {"bird": "tern"}),
        _call("edit_record", _PAPERS, "changes", {"journal": _PAGE, "classes": ["Ink"]}, record=_LAST),
        _call("edit_record", _PAPERS, "changes", {"journal": None, "tags": ["Ebb"]}, record=_LAST),
        Step("query_records", {"collection": _PAPERS}, READ),
    )),
    Case("add_plan_item/links", (
        *_made(_AIMS, "f3", is_plan=True),
        _call("add_plan_item", _AIMS, "item", {
            "title": "Count the terns", "tags": ["Bird"], "motivation": [_PAGE], "results": [_PAGE],
            "execution": [{"kind": "issue", "ref": "https://example.org/7", "label": "The count"}]}),
        Step("query_plan_items", {"collection": _AIMS}, READ),
    )),
    # The plan has a field for the day, but its manifest does not say so. Python adds that with the first item that is put off.
    Case("add_plan_item/put_off", (
        *_made(_WAITS, "e7", is_plan=True, fields="    deferred_until: {type: date}\n"),
        _call("add_plan_item", _WAITS, "item", {"title": "Paint the bell", **_AGREED}),
        _call("add_plan_item", _WAITS, "item", {"title": "Paint the lamp", "deferred_until": "2026-05-01", **_AGREED}),
        _call("add_plan_item", _WAITS, "item", {"title": "Paint the gate", "deferred_until": "2026-05-02", **_AGREED}),
        Step("query_plan_items", {"collection": _WAITS}, READ),
    )),
    Case("edit_plan_item/links", (
        *_made(_TURNS, "f4", is_plan=True),
        _call("add_plan_item", _TURNS, "item", {"title": "Ring the terns", **_AGREED}),
        _call("edit_plan_item", _TURNS, "changes", {"tags": ["Bird"], "motivation": [_PAGE], "results": [_PAGE]}, plan_item=_LAST),
        _call("edit_plan_item", _TURNS, "changes", {"tags": [], "motivation": None}, plan_item=_LAST),
        _call("edit_plan_item", _TURNS, "changes", {"results": ["[[Ice guard notes]]"]}, plan_item=_LAST),
        _call("edit_plan_item", _TURNS, "changes", {"status": "completed"}, plan_item=_LAST),
        Step("query_plan_items", {"collection": _TURNS}, READ),
    )),
)
