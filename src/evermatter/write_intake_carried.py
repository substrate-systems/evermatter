"""Whether a save that landed holds what a kept save would have saved.

A later save to the same target supersedes a kept row, and the row leaves the save notice (OpenSpec
keep-every-write-attempt, decision 15). A page and a plan item take many unrelated edits, and an add that starts a
collection shares only its title and its natural key with the refused one. So for these a shared target proves nothing
about the rest of a refused save: the row leaves the notice only when the landed save also makes its change, and stays
listed whenever that is in doubt.

This reads the two calls and no page:

- A row save makes another one's change when it sets every field that the other sets and removes every field that the
  other removes. The value may differ, because a corrected value is the usual reason of a second save. A measured
  value also counts as set when the landed save holds its number in a new field that adds to the old name, as
  `price: {value: 900, unit: GBP}` becomes `price_gbp: 900`.
- A page edit makes another one's change when it is the same edit of the same place, alone or as the last of its
  parts: a later part could take the text out again. An edit whose old text or heading was corrected is another edit
  here, because only the page can tell a correction from an edit of another place. A named field holds one value, so
  it counts as a field of a row does. A statement that supersedes the same statement with the same text makes the
  same change with another label or none, because a refused label is corrected or left out.
- An add to a page, such as an observation, makes another one's change when it adds the same text and sets everything
  that stood beside it. A value may differ, as in a row, and a label may be left out, as for a superseded statement.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic_core import to_jsonable_python

from .edit_operations import OPERATION_MODELS, BatchReplaceItem
from .operation_entries import Custody

#: The arguments that account for an edit or let it through, and change nothing by themselves.
_ACCOUNT = frozenset({  # nosemgrep: ep-word-set -- closed argument names shared by the edit commands.
    "why", "reason", "response_detail", "relation_disposition", "relation_review_reason", "relation_review_hash",
    "transition_token",
})

#: What labels a statement beside its text.
_LABELS = frozenset({"category", "kind"})  # nosemgrep: ep-word-set -- closed argument names of observe_memory.


def carries(landed_custody: Custody, landed: Mapping[str, Any], kept_custody: Custody, kept: Mapping[str, Any]) -> bool:
    """Whether the `landed` call made the whole change of the `kept` call to the same target."""
    # A call that ran holds its operation as a typed model; a stored call holds plain values.
    landed, kept = to_jsonable_python(landed, fallback=str), to_jsonable_python(kept, fallback=str)
    if kept_custody.profile is not None:
        lost, saved = _fields(kept_custody, kept), _fields(landed_custody, landed)
        if lost is None or saved is None or not any(lost):
            return False
        return lost[1] <= saved[1] and all(
            _measured_again(name, kept_custody, kept, landed_custody, landed) for name in lost[0] - saved[0])
    (parts, options), (saved_parts, saved_options) = _change(kept_custody, kept), _change(landed_custody, landed)
    return saved_parts[-len(parts):] == parts and options.items() <= saved_options.items()


def finds_its_place(leaf: Mapping[str, Any]) -> bool:
    """Whether a page edit names the place that it changes by an old text or a heading, which can be mistyped."""
    operation = to_jsonable_python(leaf.get("operation"), fallback=str)
    if not isinstance(operation, Mapping):
        return False
    edits = operation.get("edits")
    parts = [operation, *(edits if isinstance(edits, list) else ())]
    return any(isinstance(part, Mapping) and (part.get("old_string") or part.get("heading")) for part in parts)


def _fields(custody: Custody, leaf: Mapping[str, Any]) -> tuple[set[str], set[str]] | None:
    """The fields of its row that a call sets, with `body` for the row's text, and those that it removes.

    None for a call whose field values are no object: the fields that it meant are unknown.
    """
    values = leaf.get(custody.values) if custody.values else None
    if values is not None and not isinstance(values, Mapping):
        return None
    sent = _sent(leaf)
    named = leaf.get(custody.deletes) if custody.deletes else None
    removed = {field for field, value in sent if value is None} | {str(field) for field in named or ()}
    text = {"body"} if leaf.get("body") is not None else set()
    return {field for field, value in sent if value is not None} | text, removed


def _sent(leaf: Mapping[str, Any]) -> list[tuple[str, Any]]:
    return [(str(field), value) for name, bag in leaf.items() if isinstance(bag, Mapping) and name != "new_collection"
            for field, value in bag.items()]


def _measured_again(name: str, kept_custody: Custody, kept: Mapping[str, Any], landed_custody: Custody,
                    landed: Mapping[str, Any]) -> bool:
    """Whether the landed row holds the number of the kept row's measured field `name` in a field of its own.

    The new field's name must continue the old one, and the kept row must not have it: a number that merely occurs
    elsewhere in the row proves nothing.
    """
    measured = (kept.get(kept_custody.values) or {}).get(name) if kept_custody.values else None
    if not isinstance(measured, Mapping) or measured.keys() != {"value", "unit"}:
        return False
    number = measured["value"]
    if isinstance(number, bool) or not isinstance(number, int | float):
        return False
    had = {field for field, _value in _sent(kept)}
    values = (landed.get(landed_custody.values) or {}) if landed_custody.values else {}
    return any(
        str(field).startswith(f"{name}_") and field not in had and not isinstance(value, bool)
        and (value.get("value") if isinstance(value, Mapping) else value) == number
        for field, value in values.items())


def _change(custody: Custody, leaf: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The parts of a page edit in their order, and the options beside them, without its target, guards and account."""
    outside = ({path[0] for path in custody.target} | {guard.path[-1] for guard in custody.guard}
               | {path[-1] for path in custody.pins} | _ACCOUNT)
    # A call that ran names every argument, also one left at None, False or an empty list, which asks for nothing.
    given = {name: value for name, value in leaf.items()
             if name not in outside and value is not None and value is not False and value != []}
    operation = given.pop("operation", None)
    if not isinstance(operation, Mapping):
        if custody.names_only_its_container:
            # The text is the thing added. What stood beside it has to be set too; a later value corrects it, as in a row.
            return [{"added": given.pop("content", None)}], {name: True for name in given if name not in _LABELS}
        if operation == "supersede":
            given = {name: value for name, value in given.items() if name not in _LABELS}
        return [{**given, "operation": operation}], {}
    model = OPERATION_MODELS.get(operation.get("kind"))
    part = {name: value for name, value in _set(operation, model).items() if name not in outside}
    if isinstance(edits := part.get("edits"), list):
        return [_set(edit, BatchReplaceItem) if isinstance(edit, Mapping) else {"edit": edit} for edit in edits], given
    if "old_string" in part:
        part.pop("kind")  # one edit of a text reads as a batch of one
    if "field" in part:
        part["value"] = part.get("value") is None  # a later value corrects this one; a removal does not
    return [part], given


def _set(values: Mapping[str, Any], model: Any) -> dict[str, Any]:
    """The values that a call gives something else than their default: a typed call names every default."""
    defaults = {} if model is None else {name: field.default for name, field in model.model_fields.items()}
    return {name: value for name, value in values.items() if name not in defaults or value != defaults[name]}
