"""Whether a save that landed holds what a kept save would have saved.

A later save to the same target supersedes a kept row, and the row leaves the save notice (OpenSpec
keep-every-write-attempt, decision 15). A page, a row of a collection and a plan item take many unrelated edits, so for
these a shared target proves nothing about the rest of a refused save: the row leaves the notice only when the landed
save also makes its change, and stays listed whenever that is in doubt.

This reads the two calls and no page:

- A row save makes another one's change when it sets every field that the other sets, removes every field that the
  other removes, and gives what else the other gives beside them: a text, a date, a correction, a link to another
  collection. The value may differ, because a corrected value is the usual reason of a second save. A measured
  value also counts as set when the landed save holds its number in a new field that adds to the old name, and that
  field or its value names the unit, as `price: {value: 900, unit: GBP}` becomes `price_gbp: 900`.
- A page edit makes another one's change when it is the same edit of the same place, alone or as the last of its
  parts: a later part could take the text out again. An edit whose old text or heading was corrected is another edit
  here, because only the page can tell a correction from an edit of another place. A named field holds one value, so
  it counts as a field of a row does.
- An edit of an observation, or an add of one, makes another one's change when it is the same operation with the same
  text and the same values beside it. Another date is another event, so a value may differ only where the refusal was
  about it (`observe_memory.refused_arguments`). A refused label of an add may also be left out, as any label of a
  statement that supersedes another one.
- Every other save makes another one's change when it is the same operation with the same content, such as the same
  rows of a batch, the same manifest or the retraction of the same row.
"""

from __future__ import annotations

import json
import re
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

#: What a row save says beside its fields.
_BESIDE = ("body", "effective_at", "corrects")

#: What labels a statement beside its text.
_LABELS = frozenset({"category", "kind"})  # nosemgrep: ep-word-set -- closed argument names of observe_memory.


def carries(landed_custody: Custody, landed: Mapping[str, Any], kept_custody: Custody, kept: Mapping[str, Any],
            refused: frozenset[str] = frozenset()) -> bool:
    """Whether the `landed` call made the whole change of the `kept` call to the same target.

    `refused` names the arguments that the kept call was refused for, where its refusal says so.
    """
    # A call that ran holds its operation as a typed model; a stored call holds plain values.
    landed, kept = to_jsonable_python(landed, fallback=str), to_jsonable_python(kept, fallback=str)
    if kept_custody.profile is not None and kept_custody.binding is None:
        kept = _opened(kept_custody, kept)
        lost, saved = _fields(kept_custody, kept), _fields(landed_custody, landed)
        if lost is None or saved is None:
            return False
        if any(lost):
            return lost[1] <= saved[1] and _links(kept) <= _links(landed) and all(
                _measured_again(name, kept_custody, kept, landed_custody, landed) for name in lost[0] - saved[0])
    if isinstance(kept.get("operation"), str):
        return _same_statement(_given(landed_custody, landed), _given(kept_custody, kept), refused)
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


def _opened(custody: Custody, leaf: Mapping[str, Any]) -> Mapping[str, Any]:
    """The call with field values that came as JSON text read, as its command reads them."""
    if not custody.values or not isinstance(text := leaf.get(custody.values), str):
        return leaf
    try:
        return {**leaf, custody.values: json.loads(text)}
    except ValueError:
        return leaf


def _fields(custody: Custody, leaf: Mapping[str, Any]) -> tuple[set[str], set[str]] | None:
    """The fields of its row that a call sets, with what it says beside them (`_BESIDE`), and those that it removes.

    None for a call whose field values are no object: the fields that it meant are unknown.
    """
    values = leaf.get(custody.values) if custody.values else None
    if values is not None and not isinstance(values, Mapping):
        return None
    sent = _sent(leaf)
    named = leaf.get(custody.deletes) if custody.deletes else None
    removed = {field for field, value in sent if value is None} | {str(field) for field in named or ()}
    beside = {name for name in _BESIDE if leaf.get(name) is not None}
    return {field for field, value in sent if value is not None} | beside, removed


def _sent(leaf: Mapping[str, Any]) -> list[tuple[str, Any]]:
    return [(str(field), value) for name, bag in leaf.items()
            if isinstance(bag, Mapping) and name not in ("new_collection", "references") for field, value in bag.items()]


def _links(leaf: Mapping[str, Any]) -> set[str]:
    """The fields that the call links to the rows of another collection, also in the collection that it starts."""
    started = leaf.get("new_collection")
    bags = (leaf.get("references"), started.get("references") if isinstance(started, Mapping) else None)
    return {str(field) for bag in bags if isinstance(bag, Mapping) for field in bag}


def _measured_again(name: str, kept_custody: Custody, kept: Mapping[str, Any], landed_custody: Custody,
                    landed: Mapping[str, Any]) -> bool:
    """Whether the landed row holds the number and the unit of the kept row's measured field `name` in a new field.

    The new field's name must continue the old one, and that added part or the field's own unit must name the kept
    unit. The kept row must not have the field: a number that merely occurs elsewhere in the row proves nothing.
    """
    measured = (kept.get(kept_custody.values) or {}).get(name) if kept_custody.values else None
    if not isinstance(measured, Mapping) or measured.keys() != {"value", "unit"}:
        return False
    number, unit = measured["value"], _word(measured["unit"])
    if isinstance(number, bool) or not isinstance(number, int | float) or not unit.strip("_"):
        return False
    had = {field for field, _value in _sent(kept)}
    for field, value in ((landed.get(landed_custody.values) or {}) if landed_custody.values else {}).items():
        if field in had or not str(field).startswith(f"{name}_"):
            continue
        again, named = (value.get("value"), value.get("unit")) if isinstance(value, Mapping) else (value, None)
        if not isinstance(again, bool) and again == number and (
                named is not None and _word(named) == unit or unit in _word(str(field)[len(name):])):
            return True
    return False


def _word(text: Any) -> str:
    """`text` as a part of a field name between two underscores, so that a unit matches only whole parts."""
    return "_" + re.sub(r"[\W_]+", "_", str(text)).strip("_").casefold() + "_"


def _given(custody: Custody, leaf: Mapping[str, Any]) -> dict[str, Any]:
    """What the call gives beside its target, its guards and its account."""
    # A call that ran names every argument, also one left at None, False or an empty list, which asks for nothing.
    outside = _outside(custody)
    return {name: value for name, value in leaf.items()
            if name not in outside and value is not None and value is not False and value != []}


def _outside(custody: Custody) -> frozenset[str]:
    return (frozenset(path[0] for path in custody.target) | {guard.path[-1] for guard in custody.guard}
            | {path[-1] for path in custody.pins} | _ACCOUNT)


def _same_statement(landed: dict[str, Any], kept: dict[str, Any], refused: frozenset[str]) -> bool:
    """Whether two calls of one operation save the same statement, up to what the kept one was refused for."""
    made, sent = landed.pop("operation", None), kept.pop("operation")
    # An insert is an add that says where the statement goes.
    adds = {made, sent} <= {"add", "insert"} if isinstance(made, str) else False
    if made != sent and not adds:
        return False
    whole = adds or sent == "supersede"
    if whole and landed.get("content") != kept.get("content"):
        return False
    free = _LABELS if sent == "supersede" or adds and refused & _LABELS else frozenset()
    return all(name in free or name in landed and (value == landed[name] or name in refused)
               for name, value in kept.items())


def _change(custody: Custody, leaf: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The parts of a page edit in their order, and the options beside them, without its target, guards and account."""
    given = _given(custody, leaf)
    operation = given.pop("operation", None)
    if not isinstance(operation, Mapping):
        return [{**given, "operation": operation}], {}
    outside, model = _outside(custody), OPERATION_MODELS.get(operation.get("kind"))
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
