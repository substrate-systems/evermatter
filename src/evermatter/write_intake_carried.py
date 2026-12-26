"""Whether a save that landed holds everything that a kept save would have saved.

One rule decides when a refused save leaves the save notice because of a later save (OpenSpec
keep-every-write-attempt, decision 15): the later save is the same kind of save on the same target, and it gives each
value of the refused one under the same name, as an equal JSON value. Only the one value that the refusal was about
(`write_intake_refused`) may be another one, and `_corrected` says how far. Nothing here recognises a rewording: a row
that stays open is told once more and lands by its redeem, but a value that is lost is lost for good.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any, NamedTuple

from pydantic_core import to_jsonable_python

from .edit_operations import OPERATION_MODELS, BatchReplaceItem
from .operation_entries import Custody

#: The arguments that no command stores: they check a save, prove what the server showed before it, let it through, or
#: shape its answer. The id of a draft is among them, because the server issues it for a page that does not exist yet.
_ACCOUNT = frozenset({  # nosemgrep: ep-word-set -- closed argument names shared by the save commands.
    "response_detail", "relation_review_hash", "transition_token", "target_fingerprints", "draft_id", "draft_hash",
    "draft_token", "identity_decision", "retire_units", "allow_curated", "expected_sha256", "capture_reservation",
})

#: The arguments that hold a text of the page.
TEXTS = frozenset({  # nosemgrep: ep-word-set -- closed argument names of the save commands.
    "content", "new_string", "new_body", "body", "take"})

#: The arguments that hold a sentence beside the page's text. A sentence that was refused as too long and then cut has
#: lost words, so it is read as a text.
_SENTENCES = frozenset({  # nosemgrep: ep-word-set -- closed argument names of the save commands.
    "summary", "why", "reason", "description", "why_captured", "why_in_kb", "affiliation", "context",
    "hypothesis", "relation_review_reason", "text"})

#: The arguments that say where an edit changes its page. Two edits can write the same value in two places, so a
#: corrected place never makes a later save the refused one: the refused save lands by its redeem.
PLACES = frozenset({  # nosemgrep: ep-word-set -- closed argument names of the edit commands.
    "old_string", "heading", "section_position", "row_key", "unit", "unit_ref", "span"})

#: The arguments that pick the kind of save, and the property that a page edit sets. No correction changes them either.
_KIND_OF_SAVE = frozenset({"operation", "action", "field"})  # nosemgrep: ep-word-set -- closed selector names.
#: The values of a page edit stand under this argument (`_values`).
_EDIT = "operation."

#: The longest text whose lines are compared, in characters. The reply of the save that landed waits for this, so a kept
#: text or a later one that is longer closes a row only as an equal text.
LONGEST_COMPARED = 100_000

_ABSENT = object()


class _Part(NamedTuple):
    """A value that differs: its dotted path, and the paths of the lists that it stands in."""

    path: str
    kept: Any
    landed: Any
    lists: tuple[str, ...]


def carries(custody: Custody, landed: Mapping[str, Any], kept: Mapping[str, Any],
            refused: frozenset[str] = frozenset()) -> bool:
    """Whether the `landed` call holds everything that the `kept` call to the same target would have saved.

    `refused` names the arguments that the kept call was refused for, where its refusal says so.
    """
    asked, made = _values(custody, kept), _values(custody, landed)
    selectors = PLACES | _KIND_OF_SAVE | {custody.deletes, *(path[0] for path in custody.target)}

    def selects(path: str) -> bool:
        return path.removeprefix(_EDIT).removeprefix("edits.") in selectors

    # Another value beside the kept ones loses nothing, but a place or a field to delete that the kept call did not name
    # makes another edit.
    parts = [part for name in asked.keys() | set(filter(selects, made))
             for part in _differing(name, asked.get(name, _ABSENT), made.get(name, _ABSENT))]
    return not parts or len(parts) == 1 and not selects(parts[0].path) and _corrected(parts[0], refused)


def finds_its_place(call: Mapping[str, Any]) -> bool:
    """Whether `call` edits the page that it names at a place that it also names (`PLACES`)."""
    operation = to_jsonable_python(call.get("operation"), fallback=str)
    said = {**call, **operation} if isinstance(operation, Mapping) else call
    return "edits" in said or any(said.get(name) is not None for name in PLACES)


def _differing(path: str, kept: Any, landed: Any, lists: tuple[str, ...] = ()) -> Iterator[_Part]:
    """The parts of a value that are not equal as JSON. `True` is not `1`, and the order of a list counts."""
    if isinstance(kept, Mapping) and isinstance(landed, Mapping) and kept.keys() == landed.keys():
        for name, value in kept.items():
            yield from _differing(f"{path}.{name}", value, landed[name], lists)
    elif isinstance(kept, list) and isinstance(landed, list) and len(kept) == len(landed):
        for value, other in zip(kept, landed, strict=True):
            yield from _differing(path, value, other, (*lists, path))
    elif type(kept) is not type(landed) or kept != landed:
        yield _Part(path, kept, landed, lists)


def _corrected(part: _Part, refused: frozenset[str]) -> bool:
    """Whether the refusal named this value, or a list that it stands in, and the later save has another one there."""
    if not any(f".{path}".endswith(f".{name}") for path in (part.path, *part.lists) for name in refused):
        return False
    kept, landed = part.kept, part.landed
    if isinstance(landed, str) and not landed.strip() or landed is None or landed in (_ABSENT, [], {}):
        return False
    if isinstance(kept, bool | list | Mapping):
        return False  # the other truth value is the opposite, and a longer or shorter list is another list
    if part.path.rpartition(".")[2] in TEXTS | _SENTENCES or isinstance(kept, str) and "\n" in kept.strip():
        return isinstance(kept, str) and isinstance(landed, str) and _stands_in(kept, landed)
    return True


# --------------------------------------------------------------------------- a corrected text

#: What a refusal of a text makes an agent put before a line: a bullet and the `[label]` of a statement. `[x]` marks a
#: task as done, so it is no label.
_BEFORE = re.compile(r"([-*+][ \t]+)?(\[[a-z][\w/-]+\][ \t]+)?")
_LINK = re.compile(r"\[\[([^\[\]|\n]+)\]\]")


def _stands_in(kept: str, landed: str) -> bool:
    """Whether every line of the refused text that says something stands in the `landed` one, in the same order."""
    if max(len(kept), len(landed)) > LONGEST_COMPARED:
        return False
    lines = [line for line in map(str.strip, kept.splitlines()) if line]
    left = iter(landed.splitlines())
    return bool(lines) and all(any(_only_adds(line, other.strip()) for other in left) for line in lines)


def _only_adds(line: str, other: str) -> bool:
    """Whether `other` is `line`, with nothing but a bullet, a label or link brackets added."""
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
    """The values that a call saves, by name. Each field of a row and each value of a page edit stands alone, because a
    later save may set more of them."""
    # The target is the same one already, but a page is found by its path alone, so the statement in it is compared. A
    # version that the call checked is no value that it saves.
    target = [("path",)] if custody.names_a_page else [*custody.target]
    if custody.binding == "relation_review":
        target.append(("item_id",))  # another name of the same suggestion (`write_intake_target`)
    call = _without(to_jsonable_python(leaf, fallback=str), [*target, *(guard.path for guard in custody.guard), *custody.pins])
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
