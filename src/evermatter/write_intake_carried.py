"""Whether a save that landed holds everything that a kept save would have saved.

One rule decides when a refused save leaves the save notice because of a later save (OpenSpec
keep-every-write-attempt, decision 15): the later save is the same command on the same target, and it sets each argument
that the refused one sets to the same value. An argument that the refusal was about (`write_intake_refused`) may hold
another value, and must still be set. In doubt the row stays listed.

`_holds` is that rule, and every kind of save goes through it. The rest of this module only reads a call into the values
that it sets, because two calls can spell the same change in different ways: a field of a row can come in several
arguments, one edit of a page reads as a batch of one, and a unit has two names. It reads the two calls and no page.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from pydantic_core import to_jsonable_python

from . import page_ids
from .edit_operations import OPERATION_MODELS, BatchReplaceItem
from .operation_entries import Custody

#: The arguments that account for a save, check it or let it through, and save nothing themselves. A name in
#: `new_fields` lets a value of the row in, and the row that holds the value proves that its field is declared.
_ACCOUNT = frozenset({  # nosemgrep: ep-word-set -- closed argument names shared by the save commands.
    "why", "reason", "response_detail", "relation_disposition", "relation_review_reason", "relation_review_hash",
    "transition_token", "target_fingerprints", "draft_id", "draft_hash", "draft_token", "identity_decision",
    "vocabulary_decision", "retire_units", "allow_curated", "new_fields", "expected_sha256", "capture_reservation",
})

#: The arguments that hold a whole text. A refusal about one of them is about a part of it, so its repair must still
#: be recognisably the same text (`_repaired`).
TEXTS = frozenset({"content", "new_string", "new_body", "body"})  # nosemgrep: ep-word-set -- closed argument names.

#: The arguments that say where and how an edit changes its page, and not what it writes there.
_PLACES = frozenset({  # nosemgrep: ep-word-set -- closed argument names of the edit commands.
    "operation", "old_string", "heading", "section_position", "row_key", "unit", "span"})

#: More than this share of a refused text's lines must stand in the repaired one. A repair changes a few lines, and two
#: texts that only share their headings or a template do not reach one half.
_SAME_TEXT = 0.5

#: A value of a call, under its argument's name, or under its bag and its name there for a field of a row or a page.
Key = str | tuple[str, str]


def carries(landed_custody: Custody, landed: Mapping[str, Any], kept_custody: Custody, kept: Mapping[str, Any],
            refused: frozenset[str] = frozenset()) -> bool:
    """Whether the `landed` call holds everything that the `kept` call to the same target would have saved.

    `refused` names the arguments that the kept call was refused for, where its refusal says so.
    """
    # A call that ran holds its operation as a typed model; a stored call holds plain values.
    asked = _edits(kept_custody, to_jsonable_python(kept, fallback=str))
    made = _edits(landed_custody, to_jsonable_python(landed, fallback=str))
    if not asked or not made or len(asked) > len(made):
        return False
    # A corrected value never makes the save another kind of save.
    free = refused - {"operation", "action"}
    # The kept edits must be the last ones that landed: a later one could take their text out again.
    return all(_holds(lost, saved, free) for lost, saved in zip(asked, made[-len(asked):], strict=True))


def finds_its_place(leaf: Mapping[str, Any]) -> bool:
    """Whether a page edit names the place that it changes by an old text or a heading, which can be mistyped."""
    operation = to_jsonable_python(leaf.get("operation"), fallback=str)
    if not isinstance(operation, Mapping):
        return False
    edits = operation.get("edits")
    parts = [operation, *(edits if isinstance(edits, list) else ())]
    return any(isinstance(part, Mapping) and (part.get("old_string") or part.get("heading")) for part in parts)


# --------------------------------------------------------------------------- the rule


def _holds(kept: Mapping[Key, Any], landed: Mapping[Key, Any], refused: frozenset[str]) -> bool:
    """The rule: `landed` sets each value of `kept`, and another value only where the refusal was about it."""
    dated = "as_of" in refused and _dates_its_text(kept, landed)
    writes = any(_size(value) and not isinstance(value, bool) for key, value in kept.items() if key not in _PLACES)
    for key, value in kept.items():
        again = landed.get(key)
        if key in landed and again == value or _measured_again(key, kept, landed):
            continue
        if dated and key in ("content", "as_of"):
            continue
        # An unsupported kind is in no save, and a statement without a kind is a plain observation.
        if not _was_refused(key, refused) or not _size(again) and key != "kind":
            return False
        if key in TEXTS and not _repaired(value, again):
            return False
        # A corrected place is recognised by what the edit writes there. A removal writes nothing.
        if key in _PLACES and not writes or _size(again) < _size(value) and key != "kind":
            return False
    return True


def _was_refused(key: Key, refused: frozenset[str]) -> bool:
    """Whether the refusal was about the value of `key`. A refusal names a part of a value by its path, as `price.unit`."""
    if isinstance(key, str):
        return key in refused
    bag, name = key
    if bag in ("field", "removed"):  # nosemgrep: ep-word-literal -- this module's own two bags of a row's fields.
        return any(each == name or each.startswith(f"{name}.") for each in refused)
    return bag in refused or any(f".{each}".endswith(f".{bag}.{name}") for each in refused)


def _size(value: Any) -> int:
    """How many things a value says: the different entries of a list, else one, and none where it is empty."""
    if isinstance(value, list):
        return len({json.dumps(entry, sort_keys=True, default=str) for entry in value if entry not in (None, "")})
    return int(value not in (None, "", {}))


def _repaired(kept: Any, landed: Any) -> bool:
    """Whether the `landed` text is recognisably the `kept` one: it holds enough of the kept text's lines."""
    lines = [line.strip() for line in str(kept).splitlines() if line.strip()]
    standing = {line.strip() for line in str(landed).splitlines()}
    return sum(line in standing for line in lines) > _SAME_TEXT * len(lines)


def _dates_its_text(kept: Mapping[Key, Any], landed: Mapping[Key, Any]) -> bool:
    """Whether the statement left out its refused date and says it in its text, as the refusal advises."""
    date, text, dated = kept.get("as_of"), kept.get("content"), landed.get("content")
    if landed.get("as_of") is not None or not (isinstance(date, str) and isinstance(text, str) and isinstance(dated, str)):
        return False
    said = re.escape(text.strip().rstrip(".").casefold())
    return bool(date.strip() and said and re.search(rf"(?<!\w){said}(?!\w)", dated.casefold())
                and re.search(rf"(?<!\w){re.escape(date.strip())}(?!\w)", dated))


def _measured_again(key: Key, kept: Mapping[Key, Any], landed: Mapping[Key, Any]) -> bool:
    """Whether the landed row holds the measured value of `key` as a plain number in a field that is named for the unit.

    `price: {value: 900, unit: GBP}` becomes `price_gbp: 900`. What the new name adds must be the unit and nothing else:
    `price_limit_gbp` is another quantity. The kept row must not have the field, because then it held its own value.
    """
    measured = kept[key]
    if not isinstance(key, tuple) or not isinstance(measured, Mapping) or measured.keys() != {"value", "unit"}:
        return False
    number, unit = measured["value"], _word(measured["unit"])
    if isinstance(number, bool) or not isinstance(number, int | float) or not unit:
        return False
    for field, value in landed.items():
        if field in kept or not isinstance(field, tuple) or field[0] != key[0] or not field[1].startswith(f"{key[1]}_"):
            continue
        again = value.get("value") if isinstance(value, Mapping) else value
        if not isinstance(again, bool) and again == number and _word(field[1][len(key[1]):]) == unit:
            return True
    return False


def _word(text: Any) -> str:
    """`text` as it reads in a field's name."""
    return re.sub(r"[\W_]+", "_", str(text)).strip("_").casefold()


# --------------------------------------------------------------------------- reading a call


def _edits(custody: Custody, leaf: Mapping[str, Any]) -> list[dict[Key, Any]] | None:
    """The values that a call sets, for each edit that it makes in their order; None where they cannot be read."""
    outside = _ACCOUNT | {path[0] for path in custody.target} | {
        path[-1] for path in (*(guard.path for guard in custody.guard), *custody.pins)}
    # A call that ran names every argument, also one left at None or False, which asks for nothing. An empty text or
    # list clears a value that exists, so only an update asks for something with it.
    given: dict[Key, Any] = {name: value for name, value in leaf.items() if name not in outside and not (
        value is None or value is False or value in ("", []) and custody.effect != "update")}
    if custody.profile is not None and custody.binding is None:
        row = _row(custody, leaf, given)
        return None if row is None else [row]
    operation = given.pop("operation", None)
    if isinstance(operation, Mapping):
        return [{**given, **{name: value for name, value in part.items() if name not in outside}}
                for part in _page_edits(operation)]
    if isinstance(operation, str):
        return [_statement(operation, leaf, given)]
    return [given]


def _row(custody: Custody, leaf: Mapping[str, Any], given: dict[Key, Any]) -> dict[Key, Any] | None:
    """What a save says about its row: each field that it sets or removes, and what it gives beside them.

    None for a call whose field values are no object: the fields that it meant are unknown.
    """
    said = dict(given)
    if custody.values is not None:
        values = said.pop(custody.values, None)
        if isinstance(values, str):
            try:
                values = json.loads(values)  # as its command reads them
            except ValueError:
                return None
        if values is not None and not isinstance(values, Mapping):
            return None
        said.update(_fields(values or {}))
    if isinstance(said.get("transition"), Mapping):
        said.update(_fields(said.pop("transition")))
    # The links of the row's fields, also in the collection that this row starts.
    if isinstance(said.get("new_collection"), Mapping):
        started = dict(said.pop("new_collection"))
        if isinstance(started.get("references"), Mapping):
            said.update(_bag("references", started.pop("references")))
        said.update(_bag("new_collection", started))
    if isinstance(said.get("references"), Mapping):
        said.update(_bag("references", said.pop("references")))
    for name in leaf.get(custody.deletes) or () if custody.deletes else ():
        said[("removed", str(name))] = True
    said.pop(custody.deletes or "", None)
    if custody.effect == "append":
        # A new row has no value to remove or to clear.
        said = {key: value for key, value in said.items() if key[0] != "removed" and value != []}
    if len(said) > 1:
        # Several actions write the same row. Which of them it was matters only where it is all that the call says.
        said.pop("action", None)
    return said


def _bag(bag: str, values: Mapping[str, Any]) -> dict[Key, Any]:
    return {(bag, str(name)): value for name, value in values.items()}


def _fields(values: Mapping[str, Any]) -> dict[Key, Any]:
    return {("removed" if value is None else "field", str(name)): True if value is None else value
            for name, value in values.items()}


def _page_edits(operation: Mapping[str, Any]) -> list[dict[Key, Any]]:
    """The parts of a page edit. One replacement of a text reads as a batch of one."""
    part = _set(operation, OPERATION_MODELS.get(operation.get("kind")))
    if isinstance(edits := part.get("edits"), list):
        return [_set(edit, BatchReplaceItem) if isinstance(edit, Mapping) else {"edit": edit} for edit in edits]
    part["operation"] = part.pop("kind", None)
    if "field" in part:
        field = _fields({str(part.pop("field")): part.pop("value", None)})
        return [{**part, **field}]
    if "old_string" in part:
        del part["operation"]
    return [part]


def _set(values: Mapping[str, Any], model: Any) -> dict[Key, Any]:
    """The values that a call gives, with the defaults of the rest, because only a call that ran names them.

    A default of None or False asks for nothing, so another value beside it loses nothing.
    """
    defaults = {} if model is None else {
        name: field.default for name, field in model.model_fields.items() if not field.is_required()}
    return {name: value for name, value in {**defaults, **values}.items()
            if name not in defaults or value is not None and value is not False}


def _statement(operation: str, leaf: Mapping[str, Any], given: dict[Key, Any]) -> dict[Key, Any]:
    """An edit of a page's observations, with the unit that it names, which its target key keeps apart."""
    # An insert is an add that says where the statement goes.
    said: dict[Key, Any] = {**given, "operation": "add" if operation == "insert" else operation}
    if leaf.get("id") is not None:
        said["id"] = leaf["id"]
    ref, unit = said.pop("unit_ref", leaf.get("unit_ref")), leaf.get("unit")
    # An id of a unit names a version of it after the dot, and its reference has the same head. The exact text of a
    # statement names it where the call gives neither.
    if isinstance(ref, str):
        said["unit"] = page_ids.part_head(ref)
    elif isinstance(unit, str):
        said["unit"] = unit.partition(".")[0]
    elif "span" in said:
        said["unit"] = said.pop("span")
    return said
