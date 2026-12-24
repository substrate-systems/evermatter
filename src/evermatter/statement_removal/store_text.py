"""Cut marked stretches out of one stored value, one text file or one collection description."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeVar

import yaml

from .. import structured_collections, vault
from . import text_cut
from .marks import RemovalRefused, changed_since, spans
from .store_marks import Path, StoreMark
from .wordings import REMOVED

_T = TypeVar("_T")
Group = tuple[Path, tuple[StoreMark, ...]]

#: What stands before and after the whole of one value in front matter, in JSON or behind the label of a log line.
_OPENED = re.compile(r"[:,\[{][ \t]*(?P<quote>[\"']?)$")
_CLOSED = re.compile(r"(?P<rest>[^\w\"',}\]\r\n]*)[\"']?[ \t]*(?:[,}\]]|\r?$)")
_LABEL = re.compile(r"[ \t]*[-*+][ \t]+[^:\n]+:[ \t]*")
_OWN_LINE = re.compile(r"[ \t]*[^\s:,\[{][^:,\[{]*:[ \t]*")


def cut_text(text: str, marks: Sequence[StoreMark]) -> str:
    """A text without the marked stretches, or the fixed words where nothing readable is left."""
    return _or_removed(text, text_cut.cut(text, marks))


def _or_removed(text: str, left: str) -> str:
    if any(char.isalnum() for char in left):
        return left
    return REMOVED + ("\n" if text.endswith("\n") else "")


def cut_document(text: str, marks: Sequence[StoreMark]) -> str:
    """A stored file, front matter and body, or a stored JSON text, that reads as the same kind of file afterwards."""
    as_json = _is_json(text)
    fields_end = len(text) if as_json else text_cut._body_start(text)  # noqa: SLF001 - the one front matter boundary
    result = text
    for start, end in reversed(spans(text, marks)):
        line = text.rfind("\n", 0, start) + 1
        stop = text.find("\n", end)
        head, tail = text[line:start], text[end:len(text) if stop < 0 else stop]
        opened, closed = _OPENED.search(head), _CLOSED.match(tail)
        if closed is None or opened is None or start >= fields_end and _LABEL.fullmatch(head) is None:
            result = text_cut.without(result, start, end)
            continue
        end += len(closed["rest"])
        if start >= fields_end or opened["quote"] or _is_text(text[start:end]):
            result = result[:start] + REMOVED + result[end:]
        elif _OWN_LINE.fullmatch(head) and not tail.strip():
            result = result[:line] + result[stop + 1:]
        else:
            result = f"{result[:start]}null{result[end:]}"
    text_cut.require_same_page(text, result)
    if as_json and not _is_json(result):
        raise RemovalRefused("REMOVAL_FRONTMATTER", "a mark would break the stored text around it",
                             "Mark only the value that holds the words.")
    if as_json:
        return _or_removed(text, result)
    body = text_cut._body_start(result)  # noqa: SLF001 - as above
    if any(char.isalnum() for char in text[fields_end:]) and not any(char.isalnum() for char in result[body:]):
        return f"{result[:body]}\n{REMOVED}\n" if body else _or_removed(text, result)
    return result


def readable(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise RemovalRefused("REMOVAL_MARK_NOT_TEXT", "a marked file is no text", "Leave this file out of the marks.") from None


def _is_json(text: str) -> bool:
    try:
        return isinstance(json.loads(text), (dict, list))
    except ValueError:
        return False


def _is_text(written: str) -> bool:
    try:
        return isinstance(yaml.safe_load(written), str)
    except yaml.YAMLError:
        return True


def cut_description(text: str, marks: Sequence[StoreMark]) -> str | None:
    """A collection description without the marked stretches; None where rows are read by what a mark names."""
    try:
        left = cut_document(text, marks)
    except RemovalRefused as error:
        if error.code != "REMOVAL_FRONTMATTER":
            raise
        return None
    return left if _read_by(text) == _read_by(left) else None


def _read_by(text: str) -> Any:
    """What stored rows depend on in a description: everything declared but the title and the explanations."""
    try:
        data = vault.parse_frontmatter(text, strict=True)[0]
    except ValueError:
        return None
    return {name: _declared(data.get(name)) for name in
            ("exomem_id", "semantic_profile", "schema_version", "storage", "item_schema")}


def _declared(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {name: _declared(item) for name, item in value.items()
                if not (name == "description" and isinstance(item, str))}
    return [_declared(item) for item in value] if isinstance(value, list) else value


def fitting(wanted: Sequence[_T], accepts: Callable[[list[_T]], bool]) -> tuple[list[_T], list[_T]]:
    """What is accepted together, and what is not; each is tried on its own only where not all of them are."""
    if accepts(list(wanted)):
        return list(wanted), []
    accepted: list[_T] = []
    refused: list[_T] = []
    for one in wanted:
        (accepted if accepts([*accepted, one]) else refused).append(one)
    return accepted, refused


# --- the values of a row ----------------------------------------------------------------------------------------


def applied(values: Any, body: str | None, groups: Sequence[Group], is_text) -> tuple[Any, str | None]:
    """``values`` and ``body`` without what the groups mark. ``is_text`` says of a path whether its value is a text."""
    left, emptied = copy.deepcopy(values), []
    for path, marks in groups:
        if not path:
            if not isinstance(body, str):
                raise changed_since()
            body = cut_text(body, marks)
            continue
        holder, value = _find(left, path)
        if isinstance(value, str) and is_text(path):
            holder[path[-1]] = cut_text(value, marks)
        else:
            spans(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), marks)
            emptied.append(path)
    # From the end, so that an entry that leaves a list moves none that is still to leave.
    for path in sorted(emptied, key=lambda found: [(isinstance(step, int), step) for step in found], reverse=True):
        del _find(left, path)[0][path[-1]]
    return left, body


def _find(values: Any, path: Path) -> tuple[Any, Any]:
    holder, value = None, values
    try:
        for step in path:
            holder, value = value, value[step]
    except (KeyError, IndexError, TypeError):
        raise changed_since() from None
    return holder, value


def spec_of(fields: Mapping[str, structured_collections.FieldSpec], path: Path) -> structured_collections.FieldSpec | None:
    """The declaration of the value at ``path``, or None where the collection declares none now."""
    spec = None
    for step in path:
        if isinstance(step, int):
            spec = None if spec is None else spec.items
        else:
            spec = (fields if spec is None else spec.properties).get(step)
        if spec is None:
            return None
    return spec


def holds_text(fields: Mapping[str, structured_collections.FieldSpec], path: Path) -> bool:
    """Whether the value at ``path`` is free text, and no choice, date or link, which cannot lose a part of itself."""
    spec = spec_of(fields, path)
    return spec is None or spec.type == "string" and not spec.enum


def may_be_empty(schema: Any, path: Path) -> bool:
    spec = spec_of(schema.fields, path)
    return (spec is None or not spec.required) and path[0] not in schema.natural_key
