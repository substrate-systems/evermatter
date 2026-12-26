"""Whether a save that landed holds everything that a kept save would have saved.

One rule decides when a refused save leaves the save notice because of a later save (OpenSpec
keep-every-write-attempt, decision 15): every value that the refused save keeps is in the later save, which is the same
command on the same target. Only a value that the refusal was about (`write_intake_refused`) may be another one, and
`_corrected` says how far. A place is never such a value. In doubt the row stays listed.

`_holds` is that rule, and every kind of save goes through it. The rest of this module only reads a call into the values
that it sets, because two calls can spell the same change in different ways: a field of a row can come in several
arguments, one edit of a page reads as a batch of one, and a unit has two names. It reads the two calls and no page.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic_core import to_jsonable_python

from . import page_ids
from .edit_operations import OPERATION_MODELS, BatchReplaceItem
from .operation_entries import Custody

#: The arguments that no command stores: they check a save, prove what the server showed before it, let it through, or
#: shape its answer. The id of a draft is among them, because the server issues it for a page that does not exist yet.
_ACCOUNT = frozenset({  # nosemgrep: ep-word-set -- closed argument names shared by the save commands.
    "response_detail", "relation_review_hash", "transition_token", "target_fingerprints", "draft_id", "draft_hash",
    "draft_token", "identity_decision", "retire_units", "allow_curated", "expected_sha256", "capture_reservation",
})

#: The arguments that hold a text of the page. A refusal about one of them is about a part of it (`_repaired`).
TEXTS = frozenset({  # nosemgrep: ep-word-set -- closed argument names of the save commands.
    "content", "new_string", "new_body", "body", "take"})

#: The arguments that hold a sentence beside the page's text. A corrected one keeps its words too, so a sentence that was
#: refused as too long and then cut leaves the row listed.
_SENTENCES = frozenset({  # nosemgrep: ep-word-set -- closed argument names of the save commands.
    "summary", "why", "reason", "description", "why_captured", "why_in_kb", "affiliation", "context",
    "hypothesis", "relation_review_reason"})

#: The arguments that say where an edit changes its page. Two edits can write the same value in two places, so a
#: corrected place never makes a later save the refused one: the refused save lands by its redeem.
PLACES = frozenset({  # nosemgrep: ep-word-set -- closed argument names of the edit commands.
    "old_string", "heading", "section_position", "row_key", "unit", "unit_ref", "span"})

#: The arguments that pick the kind of save, which no correction changes.
_KINDS_OF_SAVE = frozenset({"operation", "action"})  # nosemgrep: ep-word-set -- closed selector names.

#: The longest text whose lines are compared, in characters. The reply of the save that landed waits for this, so a kept
#: text or a later one that is longer closes a row only as an equal text.
LONGEST_COMPARED = 100_000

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
    # The kept edits must be the last ones that landed: a later one could take their text out again.
    return all(_holds(lost, saved, refused) for lost, saved in zip(asked, made[-len(asked):], strict=True))


def holds_beside(landed: Mapping[str, Any], beside: Iterable[tuple[str, Any]], custody: Custody,
                 known: frozenset[str]) -> bool:
    """Whether the `landed` call holds the values `beside` a kept call: the ones that its command has no argument for.

    Such a value was sent, so it is in the later save too, under its own name; a text can stand in any text there.
    Only a word or a number under a name outside `known`, the names that Evermatter has, says nothing.
    """
    given = list(_named("", to_jsonable_python(landed, fallback=str)))
    texts = [value for _name, value in given if isinstance(value, str)]
    # A version that the call checked is no value that it saves.
    versions = {path[-1] for path in (*custody.pins, *(guard.path for guard in custody.guard)) if path not in custody.target}

    def stands(name: str, value: Any) -> bool:
        if value is None or value is False or value in ("", [], {}) or name in _ACCOUNT | versions:
            return True
        if (name, value) in given:
            return True
        if isinstance(value, Mapping):
            return all(stands(str(part), each) for part, each in value.items())
        if isinstance(value, list):
            return all(stands(name, each) for each in value)
        if isinstance(value, str) and len(value.split()) > 1:
            return any(_repaired(value, text, False) for text in texts)
        return name not in known

    return all(stands(name, value) for name, value in beside)


def _named(name: str, value: Any) -> Iterable[tuple[str, Any]]:
    """Every value inside `value`, each with the name that it stands under."""
    yield name, value
    parts = value.items() if isinstance(value, Mapping) else ((name, each) for each in value) if isinstance(value, list) else ()
    for part, each in parts:
        yield from _named(str(part), each)


def finds_its_place(call: Mapping[str, Any]) -> bool:
    """Whether `call` edits the page that it names at a place that it also names (`PLACES`)."""
    operation = to_jsonable_python(call.get("operation"), fallback=str)
    said = {**call, **operation} if isinstance(operation, Mapping) else call
    return "edits" in said or any(said.get(name) is not None for name in PLACES)


# --------------------------------------------------------------------------- the rule


def _holds(kept: Mapping[Key, Any], landed: Mapping[Key, Any], refused: frozenset[str]) -> bool:
    """The rule: `landed` sets each value of `kept`, and another value only where the refusal was about it."""
    if PLACES & (landed.keys() - kept.keys()):
        # The kept edit named no place. The same value at any place can be another edit, as for a corrected place.
        return False
    dated = ("content", "as_of") if "as_of" in refused and _dates_its_text(kept, landed) else ()
    other = [key for key, value in kept.items() if not (
        key in landed and landed[key] == value or _measured_again(key, kept, landed) or key in dated)]
    # A refusal of a whole object is about one entry of it, as for a value that is read whole (`_one_part_corrected`).
    whole = Counter(key[0] for key in other if isinstance(key, tuple) and key[0] in refused)
    return all(count == 1 for count in whole.values()) and all(
        _was_refused(key, refused) and _corrected(key, kept[key], landed.get(key), refused) for key in other)


def _was_refused(key: Key, refused: frozenset[str]) -> bool:
    """Whether the refusal was about the value of `key`. A refusal names a part of a value by its path, as `price.unit`."""
    if isinstance(key, str):
        return key in refused and key not in PLACES | _KINDS_OF_SAVE
    bag, name = key
    if bag in ("field", "removed"):  # nosemgrep: ep-word-literal -- this module's own two bags of a row's fields.
        return any(each == name or each.startswith(f"{name}.") for each in refused)
    return bag in refused or any(f".{each}".endswith(f".{bag}.{name}") for each in refused)


def _corrected(key: Key, kept: Any, landed: Any, refused: frozenset[str]) -> bool:
    """Whether `landed` can be the correction of the refused value `kept`: of a value with parts, the other parts stand."""
    if key in TEXTS | _SENTENCES or isinstance(kept, str) and "\n" in kept.strip():
        return isinstance(kept, str) and isinstance(landed, str) and _repaired(kept, landed, "relations" in refused)
    if isinstance(kept, list | Mapping):
        return isinstance(landed, type(kept)) and _one_part_corrected(_parts(kept), _parts(landed))
    # An unsupported kind is in no save, and a statement without a kind is a plain observation.
    return key == "kind" or landed not in (None, "", [], {})


def _parts(value: Any) -> Counter[str]:
    """The entries of a list or an object that say something, each as text."""
    entries: Iterable[Any] = value.items() if isinstance(value, Mapping) else value
    return Counter(json.dumps(entry, sort_keys=True, default=str) for entry in entries if entry not in (None, ""))


def _one_part_corrected(kept: Counter[str], landed: Counter[str]) -> bool:
    return landed.total() >= kept.total() and (kept - landed).total() <= 1


def _repaired(kept: str, landed: str, about_a_relation: bool) -> bool:
    """Whether every line of the refused text stands in the `landed` one, in the same words.

    The name of a relation may be another one only where the refusal was about a relation: then the lines that no whole
    line matches are compared without it.
    """
    if max(len(kept), len(landed)) > LONGEST_COMPARED:
        return False
    asked, made = _lines(kept), _lines(landed)
    lost = _unmatched(asked, made)
    if lost and about_a_relation:
        lost = list((Counter(map(_unnamed, lost)) - Counter(map(_unnamed, _unmatched(made, asked)))).elements())
    return bool(asked) and not lost


def _unmatched(lines: list[str], others: list[str]) -> list[str]:
    """The `lines` that the `others` do not hold, one of them for each time that a line stands there."""
    held = Counter(map(_whole, others))
    left = []
    for line in lines:
        if held[words := _whole(line)]:
            held[words] -= 1
        else:
            left.append(line)
    return left


#: The markup that a refusal of a text makes an agent change: a bullet, then the `[label]` of a statement or the name of a
#: relation whose link is all that follows it, and emphasis. A number is never markup, and a label with a capital can be
#: a name, so `1.`, `[12]`, `[x]` and `[Oda]` are words of the line.
_BULLET = re.compile(r"[-*+][ \t]+(?=\S)")
_LABEL = re.compile(r"\[[a-z][^\]\n]+\](?!\()[ \t]*(?=\S)")
_RELATION = re.compile(r"([a-z][a-z_-]*)(?:[ \t]*:)?[ \t]+(?=\[\[[^\[\]\n]+\]\]$)")
_STARS = re.compile(r"(?<![\w*])(\*{1,3})(?=[^\s*])([^*]+)(?<=\S)\1(?![\w*])")
_UNDERSCORES = re.compile(r"(?<!\w)(_{1,3})(?=[^\s_])([^_]+)(?<=\S)\1(?!\w)")


def _lines(text: str) -> list[str]:
    """The lines of a text that say something, without bullet, label, emphasis and outer space."""
    lines = []
    for line in filter(None, map(str.strip, text.splitlines())):
        said = line[bullet.end():] if (bullet := _BULLET.match(line)) else line
        said = _UNDERSCORES.sub(r"\2", _STARS.sub(r"\2", said))
        lines.append(said[label.end():] if (label := _LABEL.match(said)) else said)
    return lines


def _whole(line: str) -> str:
    """The words of a line: `Part of [[Gate]]`, `part_of: [[Gate]]` and `part of Gate` say the same."""
    named = _RELATION.match(line)
    return _words(line) if named is None else _words(f"{re.sub('[_-]+', ' ', named[1])} {line[named.end():]}")


def _unnamed(line: str) -> str:
    """The words of a line without the name of its relation, which starts the line."""
    return _words(line if (named := _RELATION.match(line)) is None else line[named.end():])


def _words(line: str) -> str:
    return line.replace("[[", "").replace("]]", "").strip().casefold()


def _dates_its_text(kept: Mapping[Key, Any], landed: Mapping[Key, Any]) -> bool:
    """Whether the statement left out its refused date and says it in its text, as the refusal advises."""
    date, text, dated = kept.get("as_of"), kept.get("content"), landed.get("content")
    if landed.get("as_of") is not None or not (isinstance(date, str) and isinstance(text, str) and isinstance(dated, str)):
        return False
    if len(dated) > LONGEST_COMPARED:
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
        plain = isinstance(value, int | float) and not isinstance(value, bool)
        if plain and value == number and _word(field[1][len(key[1]):]) == unit:
            return True
    return False


def _word(text: Any) -> str:
    """`text` as it reads in a field's name."""
    return re.sub(r"[\W_]+", "_", str(text)).strip("_").casefold()


# --------------------------------------------------------------------------- reading a call


def _edits(custody: Custody, leaf: Mapping[str, Any]) -> list[dict[Key, Any]] | None:
    """The values that a call sets, for each edit that it makes in their order; None where they cannot be read."""
    # The target is the same one already, and a version that the call checked is no value that it saves.
    checked = {*custody.target, *(guard.path for guard in custody.guard), *custody.pins}
    if custody.binding == "relation_review":
        # The id of a review item names the same target as its page and its reference (`write_intake_target`).
        checked.add(("item_id",))
    # A call that ran names every argument, also one left at None or False, which asks for nothing. An empty text or
    # list clears a value that exists, so only an update asks for something with it.
    given: dict[Key, Any] = {name: value for name, value in _without(leaf, checked).items() if name not in _ACCOUNT and not (
        value is None or value is False or value in ("", []) and custody.effect != "update")}
    if custody.profile is not None and custody.binding is None:
        row = _row(custody, leaf, given)
        return None if row is None else [row]
    operation = given.pop("operation", None)
    if isinstance(operation, Mapping):
        return [{**given, **{name: value for name, value in part.items() if name not in _ACCOUNT}}
                for part in _page_edits(operation)]
    if isinstance(operation, str):
        return [_statement(custody, operation, leaf, given)]
    return [given]


def _without(values: Mapping[str, Any], paths: Iterable[tuple[str, ...]]) -> dict[str, Any]:
    """`values` without the ones at `paths`. A path into an argument takes out that one part, never the whole argument."""
    left = dict(values)
    for head, *rest in paths:
        if rest and isinstance(left.get(head), Mapping):
            left[head] = _without(left[head], [tuple(rest)])
        elif not rest:
            left.pop(head, None)
    return left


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
    if any(key[0] in ("field", "removed") for key in said if isinstance(key, tuple)):  # nosemgrep: ep-word-literal -- this module's own two bags of a row's fields.
        # Several actions write the fields of a row. Which of them it was matters where the call writes no field, as a
        # retraction.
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
    kind = part.pop("kind", None)
    if isinstance(edits := part.get("edits"), list):
        del part["edits"]
        return [{**part, **(_set(edit, BatchReplaceItem) if isinstance(edit, Mapping) else {"edit": edit})}
                for edit in edits]
    part["operation"] = kind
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


def _statement(custody: Custody, operation: str, leaf: Mapping[str, Any], given: dict[Key, Any]) -> dict[Key, Any]:
    """An edit of a page's observations, with the unit that it names, which its target key keeps apart."""
    # An insert is an add that says where the statement goes.
    said: dict[Key, Any] = {**given, "operation": "add" if operation == "insert" else operation}
    ref, unit = said.pop("unit_ref", leaf.get("unit_ref")), leaf.get("unit")
    # An id of a unit names a version of it after the dot, and its reference has the same head. The exact text of a
    # statement names it where the call gives neither.
    if isinstance(ref, str):
        said["unit"] = page_ids.part_head(ref)
    elif isinstance(unit, str):
        said["unit"] = unit.partition(".")[0]
    elif "span" in said:
        said["unit"] = said.pop("span")
    if ("id",) in custody.target and leaf.get("id") is not None:
        # An edit names a statement by its anchor too. An add gives the new statement its anchor, which is a value.
        said["unit"] = [said.get("unit"), leaf["id"]]
    return said
