"""Whether a save that landed holds what a kept save would have saved.

A later save to the same target supersedes a kept row, and the row leaves the save notice (OpenSpec
keep-every-write-attempt, decision 15). A page and a plan item take many unrelated edits, and a title that names no
collection yet can start one with any first row. So for these a shared target proves nothing about a refused save: the
row leaves the notice only when the landed save also carries its content, and stays listed otherwise.

This reads the two calls and no page. A row save carries another one when it sets every field that the other sets, so
a corrected value counts. A page edit carries another one when it adds every line that the other adds, wherever it
puts them; an edit that adds no line must make the same change.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic_core import to_jsonable_python

from .operation_entries import Custody

#: The arguments of a page edit that hold the text it adds.
_TEXT = ("new_string", "new_body", "content")  # nosemgrep: ep-word-set -- closed argument names of edit_memory and observe_memory.
#: The arguments that say where a page edit puts its text, or why the page links to nothing. A corrected edit may drop them.
_PLACEMENT = frozenset({  # nosemgrep: ep-word-set -- closed argument names of edit_memory and observe_memory.
    *_TEXT, "edits", "old_string", "replace_all", "heading", "section_position", "create_missing",
    "relation_disposition", "relation_review_reason",
})
#: The arguments of an edit that are no part of what it changes.
_ACCOUNT = ("why", "reason", "response_detail")  # nosemgrep: ep-word-set -- closed argument names shared by the edit commands.


def carries(landed_custody: Custody, landed: Mapping[str, Any], kept_custody: Custody, kept: Mapping[str, Any]) -> bool:
    """Whether the `landed` call saved all that the `kept` call to the same target would have saved."""
    # A call that ran holds its operation as a typed model; a stored call holds plain values.
    landed, kept = to_jsonable_python(landed, fallback=str), to_jsonable_python(kept, fallback=str)
    if kept_custody.profile is not None:
        return _fields(kept_custody, kept) <= _fields(landed_custody, landed)
    lost, saved = _change(kept_custody, kept), _change(landed_custody, landed)
    wanted = _added_lines(lost)
    if wanted:
        return wanted <= _added_lines(saved) and lost.keys() - saved.keys() <= _PLACEMENT
    return bool(lost) and lost.items() <= saved.items()


def _fields(custody: Custody, leaf: Mapping[str, Any]) -> set[str]:
    """The fields of its row that a call sets or removes, with `body` for the row's text."""
    sets = [value for name, value in leaf.items() if isinstance(value, Mapping) and name != "new_collection"]
    removed = leaf.get(custody.deletes) if custody.deletes else None
    fields = {str(field) for value in sets for field in value} | {str(field) for field in removed or ()}
    return fields | {"body"} if leaf.get("body") is not None else fields


def _change(custody: Custody, leaf: Mapping[str, Any]) -> dict[str, Any]:
    """What a page edit changes: its own arguments, without its target, its version guards and its reason."""
    operation = leaf.get("operation")
    nested = operation if isinstance(operation, Mapping) else {}
    guards = {guard.path[-1] for guard in custody.guard}
    skipped = {path[0] for path in custody.target} | guards | {*_ACCOUNT, *(("operation",) if nested else ())}
    change = {name: value for name, value in {**leaf, **nested}.items() if name not in skipped and value is not None}
    if "field" in change:
        # The edit sets one named field, so a later value of that field is its correction.
        change.pop("value", None)
    return change


def _added_lines(change: Mapping[str, Any]) -> set[str]:
    """The lines of text that an edit adds. Empty where one of its parts only removes text."""
    edits = change.get("edits")
    parts = [change] if not isinstance(edits, list) else [edit for edit in edits if isinstance(edit, Mapping)]
    texts = [next((part[name] for name in _TEXT if isinstance(part.get(name), str)), "") for part in parts]
    added = [{line.strip() for line in text.splitlines() if line.strip()} for text in texts]
    return set().union(*added) if all(added) else set()
