"""A later save closes a refused save only if it keeps every value (keep-every-write-attempt, decision 15).

For the same kind of save on the same target, compare JSON values by name. Only one value named by the refusal
may change (`_corrected`). In doubt, keep the row open. Another notice costs less than losing the person's words.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import date
from typing import Any, NamedTuple

from pydantic_core import to_jsonable_python

from . import text_scripts
from .edit_operations import OPERATION_MODELS, BatchReplaceItem
from .operation_entries import Custody

#: The arguments that no command stores: they check a save, prove what the server showed before it, let it through, or
#: shape its answer. The id of a draft is among them, because the server issues it for a page that does not exist yet.
_ACCOUNT = frozenset({  # nosemgrep: ep-word-set -- closed argument names shared by the save commands.
    "response_detail", "relation_review_hash", "transition_token", "target_fingerprints", "draft_id", "draft_hash",
    "draft_token", "identity_decision", "expected_sha256", "capture_reservation",
})

#: The arguments that hold a text of the page.
TEXTS = frozenset({  # nosemgrep: ep-word-set -- closed argument names of the save commands.
    "content", "new_string", "new_body", "body", "take"})

#: The other arguments that give a new Source its content. The server fetches the text of a link when a call has none.
_CONTENT = TEXTS | {"passages", "files", "adoption"}

#: The arguments that say where an edit changes its page. Two edits can write the same value in two places, so a
#: corrected place never makes a later save the refused one: the refused save lands by its redeem.
PLACES = frozenset({  # nosemgrep: ep-word-set -- closed argument names of the edit commands.
    "old_string", "heading", "section_position", "row_key", "unit", "unit_ref", "span"})

#: The arguments that pick the kind of save, and the property that a page edit sets. No correction changes them either.
_KIND_OF_SAVE = frozenset({"operation", "action", "field"})  # nosemgrep: ep-word-set -- closed selector names.
#: The values of a page edit stand under this argument (`_values`).
_EDIT = "operation."

#: How an add starts its collection, and why a row changed: the target holds neither beside the values of the row.
_STARTS, _REASON = "new_collection", "why"

#: The longest text whose lines are compared, in characters. The reply of the save that landed waits for this, so a kept
#: text or a later one that is longer closes a row only as an equal text.
LONGEST_COMPARED = 100_000

_ABSENT = object()


class _Part(NamedTuple):
    """A differing value, and whether a list of objects makes its name ambiguous."""

    path: str
    kept: Any
    landed: Any
    nested_in_list: bool


def carries(custody: Custody, landed: Mapping[str, Any], kept: Mapping[str, Any],
            refused: frozenset[str] = frozenset()) -> bool:
    """Whether the `landed` call holds everything that the `kept` call to the same target would have saved.

    `refused` names the arguments that the kept call was refused for, where its refusal says so.
    """
    asked, made = _values(custody, kept), _values(custody, landed)
    selectors = PLACES | _KIND_OF_SAVE | {custody.deletes, *(path[0] for path in custody.target)}

    def selects(path: str) -> bool:
        return path.removeprefix(_EDIT).removeprefix("edits.") in selectors

    # A table row can gain fields without changing the meaning of its other arguments, and so can a new page or file:
    # it holds what the kept call gave it and says more. A content that only the later call gives can stand for one that
    # the kept call left to the server, as the text behind a link, unless the call had no link and its refusal asked for
    # the content. How a new collection starts says nothing about the row that it starts with.
    extras = made.keys() - asked.keys() - {_STARTS}
    if custody.effect == "create":
        asked_for = refused if kept.get("url") is None else frozenset()
        if any(name in _CONTENT - asked_for or selects(name) for name in extras):
            return False
    elif extras and (custody.profile is None or custody.values is None
                     or any(not name.startswith(f"{custody.values}.") for name in extras)):
        return False
    parts = [part for name, value in asked.items()
             for part in _differing(name, value, made.get(name, _ABSENT))]
    return not parts or len(parts) == 1 and not selects(parts[0].path) and _corrected(parts[0], refused)


def says_only_values(custody: Custody, leaf: Mapping[str, Any]) -> bool:
    """Whether the row that `leaf` names can hold all of it, so a read of the row can stand for the save.

    The reason of a change does not count: where the row holds each value already, no change is left to explain.
    """
    return all(name in _KIND_OF_SAVE or name == _REASON or name.startswith(f"{custody.values}.")
               for name in _values(custody, leaf))


def finds_its_place(call: Mapping[str, Any]) -> bool:
    """Whether `call` edits the page that it names at a place that it also names (`PLACES`)."""
    operation = to_jsonable_python(call.get("operation"), fallback=str)
    said = {**call, **operation} if isinstance(operation, Mapping) else call
    return "edits" in said or any(said.get(name) is not None for name in PLACES)


def _differing(path: str, kept: Any, landed: Any, list_path: str | None = None) -> Iterator[_Part]:
    """The parts of a value that are not equal as JSON. `True` is not `1`, and the order of a list counts."""
    if isinstance(kept, Mapping) and isinstance(landed, Mapping) and kept.keys() == landed.keys():
        for name, value in kept.items():
            yield from _differing(f"{path}.{name}", value, landed[name], list_path)
    elif isinstance(kept, list) and isinstance(landed, list) and len(kept) == len(landed):
        for value, other in zip(kept, landed, strict=True):
            yield from _differing(path, value, other, list_path or path)
    elif type(kept) is not type(landed) or kept != landed:
        yield _Part(path, kept, landed, list_path is not None and path != list_path)


def _corrected(part: _Part, refused: frozenset[str]) -> bool:
    """Whether the refusal named the differing value and the later save accounts for it."""
    # A name alone cannot tell which object in a list held the refused field.
    if part.nested_in_list or not any(f".{part.path}".endswith(f".{name}") for name in refused):
        return False
    kept, landed = part.kept, part.landed
    # A dash in the place of a value says nothing.
    if type(landed) not in (int, float, str) or isinstance(landed, str) and not any(map(str.isalnum, landed)):
        return False
    if not isinstance(kept, str):
        return type(kept) in (int, float)  # a switch is not a number
    if part.path.rpartition(".")[2] not in TEXTS and _plain_scalar(kept):
        return True
    return isinstance(landed, str) and _stands_in(kept, landed)


# The syntax of a JSON number.
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


def _plain_scalar(value: str) -> bool:
    if _NUMBER.fullmatch(value) or value.isalpha() and not text_scripts.contains_scriptio_continua(value):
        return True
    if len(value) != 10:
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


# --------------------------------------------------------------------------- a corrected text

#: What a refusal of a text makes an agent put before a line: a bullet and the `[label]` of a statement. `[x]` marks a
#: task as done, so it is no label.
_BEFORE = re.compile(r"([-*+][ \t]+)?(\[[a-z][\w/-]+\][ \t]+)?")
_LINK = re.compile(r"\[\[([^\[\]|\n]+)\]\]")


def _stands_in(kept: str, landed: str) -> bool:
    """Whether the non-empty lines agree in number, order and content, apart from added markup."""
    if max(len(kept), len(landed)) > LONGEST_COMPARED:
        return False
    lines = [line for line in kept.splitlines() if line.strip()]
    saved = [line for line in landed.splitlines() if line.strip()]
    return bool(lines) and len(lines) == len(saved) and all(
        _only_adds(line, other) for line, other in zip(lines, saved, strict=True))


def _only_adds(line: str, other: str) -> bool:
    """Whether `other` is `line`, with nothing but a bullet, a label or link brackets added."""
    words, saved_words = line.lstrip(), other.lstrip()
    if line[:len(line) - len(words)] != other[:len(other) - len(saved_words)]:
        return False
    line, other = words, saved_words
    had, has = _BEFORE.match(line), _BEFORE.match(other)
    assert had is not None and has is not None  # both parts can be missing
    if any(old is not None and old != new for old, new in zip(had.groups(), has.groups(), strict=True)):
        return False
    at = had.end()
    for index, words in enumerate(_LINK.split(other[has.end():])):
        # Every second part is the words of a link, which can have been one already.
        if index % 2 and line.startswith(f"[[{words}]]", at):
            words = f"[[{words}]]"
        if not line.startswith(words, at):
            return False
        at += len(words)
    return at == len(line)


# --------------------------------------------------------------------------- reading a call


def _values(custody: Custody, leaf: Mapping[str, Any]) -> dict[str, Any]:
    """The values that a call saves, by name. Each row field and each value of a page edit stands on its own."""
    # A page is found by its path alone. Its unit still selects a place even when it also checks a version.
    target = [("path",)] if custody.names_a_page else [*custody.target]
    if custody.names_itself is not None:
        target = [path for path in target if path != (custody.names_itself,)]
    if custody.binding == "relation_review":
        target.append(("item_id",))  # another name of the same suggestion (`write_intake_target`)
    versions = (guard.path for guard in custody.guard if guard.path not in custody.target)
    call = _without(to_jsonable_python(leaf, fallback=str), [*target, *versions, *custody.pins])
    fields: dict[str, Any] = {}
    if custody.values is not None and isinstance(call.get(custody.values), Mapping):
        fields = {f"{custody.values}.{name}": value for name, value in call.pop(custody.values).items()}
    if isinstance(call.get("operation"), Mapping):
        edit = _with_defaults(call["operation"], OPERATION_MODELS.get(call["operation"].get("kind")))
        call["operation"] = edit.pop("kind", None)
        if isinstance(edits := edit.get("edits"), list):
            edit["edits"] = [_with_defaults(each, BatchReplaceItem) if isinstance(each, Mapping) else each for each in edits]
        if "field" in edit:
            fields[f"{_EDIT}value.{edit['field']}"] = edit.pop("value", None)
        call |= {f"{_EDIT}{name}": value for name, value in edit.items() if name not in _ACCOUNT}
    # A call that ran names every argument, so None asks for nothing there. In a field it clears the field.
    return {**{name: value for name, value in call.items() if value is not None and name not in _ACCOUNT}, **fields}


def _with_defaults(values: Mapping[str, Any], model: Any) -> dict[str, Any]:
    """The values of a page edit with the defaults of the others, which only an edit that ran names."""
    fields = {} if model is None else model.model_fields
    return {**{name: field.default for name, field in fields.items() if not field.is_required()}, **values}


def _without(values: Mapping[str, Any], paths: Iterable[tuple[str, ...]]) -> dict[str, Any]:
    """`values` without the ones at `paths`. A path into an argument takes out that one part, never the whole argument."""
    left = dict(values)
    for head, *rest in paths:
        if rest and isinstance(left.get(head), Mapping):
            left[head] = _without(left[head], [tuple(rest)])
        elif not rest:
            left.pop(head, None)
    return left
