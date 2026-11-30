"""A typed tool's refusal of a call whose arguments it cannot take.

One reply names every problem, so one retry fixes them all: each missing field, each unknown field,
and the first other error of each remaining field, in the tool's own field names. An unknown field
is pointed to where it belongs. The pointer reads only the declared fields of the typed tools and
the type of the caller's value: no word list or pattern decides what a field name meant. A type says
nothing about meaning, so `retry` moves a value only into the one free field that takes its type.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from difflib import get_close_matches
from functools import cache
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import BaseModel, TypeAdapter, ValidationError

if TYPE_CHECKING:
    from .cli_ops import OpError
    from .public_tools import WireTool

#: The two error types of pydantic's documented set that the refusal words on their own; any other is shown by its message.
_MISSING, _EXTRA = "missing", "extra_forbidden"
#: The most problems of one kind that a refusal lists. A union reports one error per member it tried.
_MAX_LISTED = 8
#: The most other tools that a refusal names for one field. A field that more tools declare (`detail`)
#: says nothing about where a value belongs.
_MAX_TOOLS = 3
#: The most fields of this tool that a refusal names for a value that no other tool takes.
_MAX_FIELDS = 5


def refusal(
    name: str, error: Exception, *, tool: WireTool | None, tools: Mapping[str, WireTool], body: Mapping[str, Any],
) -> OpError:
    """The refusal of the call `body` to typed tool `name`, with its input withheld."""
    from .cli_ops import OpError

    writes = tool is not None and tool.effect == "write"
    if not isinstance(error, ValidationError) or tool is None:
        plain = OpError("INVALID_ARGUMENT", f"{name} did not accept the call.")
        plain.writes = writes
        return plain
    problems = error.errors(include_url=False, include_input=False)
    missing = _unique(_path(p["loc"]) for p in problems if p["type"] == _MISSING)
    extras = [p["loc"] for p in problems if p["type"] == _EXTRA]
    # A union reports one error per member it tried, so only the first error of each field is shown.
    others: dict[object, Any] = {}
    for problem in problems:
        if problem["type"] not in (_MISSING, _EXTRA):
            others.setdefault(problem["loc"][:1], problem)
    unknown = [str(loc[0]) for loc in extras if len(loc) == 1]
    nested = _unique(_path(loc) for loc in extras if len(loc) > 1)

    sentences: list[str] = []
    if missing:
        sentences.append(f"{names(missing[:_MAX_LISTED])} {'is' if len(missing) == 1 else 'are'} required.")
    pointers = {key: _pointer(tool, tools, key, body.get(key), body) for key in unknown[:_MAX_LISTED]}
    for key, pointer in pointers.items():
        sentences.extend(pointer.sentences(key))
    if nested:
        sentences.append(f"{names(nested[:_MAX_LISTED])} {'is' if len(nested) == 1 else 'are'} not a field.")
    for first in list(others.values())[:_MAX_LISTED]:
        sentences.append(f"`{_path(first['loc']) or 'the call'}`: {first['msg']}.")

    only_missing = bool(missing) and not (extras or others)
    code = "MISSING_ARGUMENT" if only_missing else "INVALID_ARGUMENT"
    details: dict[str, Any] = {}
    fields = _unique(field for pointer in pointers.values() for field in pointer.fields)
    if fields:
        details["candidates"] = fields[:_MAX_FIELDS]
    patch = _move(tool, body, pointers) if pointers and not (nested or others) else None
    if patch is not None:
        details["retry_wire"] = patch
    reply = OpError(code, f"{name}: {' '.join(sentences) or 'the call is not complete.'}", details=details)
    # The default remediation for MISSING_ARGUMENT sends a caller to a command line; this refusal says what to add.
    reply.remediation = None
    reply.writes = writes
    return reply


class _Pointer:
    """Where one unknown field's value belongs: a field of this tool, other tools, or nowhere known."""

    def __init__(
        self, typed: list[str], move: str | None, wrapped: bool, tools: list[str], close: list[str], known: list[str],
    ) -> None:
        #: The fields of this tool that a refusal names for the value, ranked.
        self.typed = typed
        #: The one free field that takes the value by type, so a retry may move it there; else None.
        self.move = move
        #: The value goes in a one-item list.
        self.wrapped = wrapped
        #: Other tools that declare this field name and take the value.
        self.tools = tools
        self.close = close
        #: The fields a refusal offers as candidates. A tool named for the field answers it, so none else is listed.
        self.fields = typed or ([] if tools else close or known[:_MAX_FIELDS])

    def sentences(self, key: str) -> list[str]:
        lines = [f"`{key}` is not a field of this tool."]
        if self.tools:
            lines.append(f"{', '.join(self.tools)} takes `{key}`.")
        if self.typed and (self.tools or self.move is None):
            lines.append(f"In this tool, {names(self.typed)} {'takes' if len(self.typed) == 1 else 'take'} that type of value.")
        elif self.typed:
            lines.append(f"`{self.typed[0]}` takes it {'as a list' if self.wrapped else 'as it is'}.")
        elif self.close:
            lines.append(f"The nearest fields are {names(self.close)}.")
        return lines


def _pointer(
    tool: WireTool, tools: Mapping[str, WireTool], key: str, value: Any, body: Mapping[str, Any],
) -> _Pointer:
    """The place for `value` of unknown field `key`, from declared field names and the value's type."""
    model = tool.model
    bags = {route.bag for route in tool.routes if route.bag}
    free = [field for field in model.model_fields if field not in body and field not in bags]
    fits = {field: shape for field in free if (shape := _takes(model, field, value)) is not None}
    elsewhere = [
        other.name for other in tools.values()
        if other.name != tool.name and key in other.model.model_fields and _takes(other.model, key, value) is not None
    ]
    elsewhere = elsewhere if len(elsewhere) <= _MAX_TOOLS else []
    known = sorted(model.model_fields)
    close = [] if elsewhere else get_close_matches(key, known, n=3)
    # A required field that the call lacks and that takes the value is the first one a refusal names, whatever
    # else takes the type. Otherwise the other tools named for this field answer it, and this tool's same-type
    # fields would only add noise; with none named, one fitting field is the place and several are not.
    needed = [field for field in fits if model.model_fields[field].is_required()]
    typed = needed or ([] if elsewhere else list(fits) if len(fits) == 1 else [])
    # A type says nothing about meaning, so a retry moves the value only where no other free field takes its
    # type: with a second text field free, a `note` would land in `why` as the audit reason and leave the row.
    move = typed[0] if len(typed) == 1 and len(fits) == 1 else None
    return _Pointer(typed, move, any(fits[f] == "list" for f in typed), elsewhere, close, known)


@cache
def _adapter(model: type[BaseModel], field: str) -> TypeAdapter:
    info = model.model_fields[field]
    return TypeAdapter(Annotated[info.annotation, *info.metadata] if info.metadata else info.annotation)


def _takes(model: type[BaseModel], field: str, value: Any) -> str | None:
    """`direct` when the field takes `value`, `list` when it takes it as a one-item list, else None."""
    adapter = _adapter(model, field)
    for shape, candidate in (("direct", value), ("list", [value])):
        try:
            adapter.validate_python(candidate, strict=True)
        except ValidationError:
            continue
        return shape
    return None


def _move(tool: WireTool, body: Mapping[str, Any], pointers: Mapping[str, _Pointer]) -> dict[str, Any] | None:
    """The changes that move every pointed unknown field to the one free field of this tool that takes it, else None.

    It is a retry only when the moved call is valid, so `retry` stays the call that can succeed: a field
    that is still missing, or an unknown field that no pointer covers, makes the moved call invalid.
    """
    patch: dict[str, Any] = {}
    for key, pointer in pointers.items():
        if pointer.move is None or pointer.move in patch:
            return None
        patch[pointer.move] = [body[key]] if pointer.wrapped else body[key]
        patch[key] = None
    moved = {**{k: v for k, v in body.items() if k not in pointers}, **{k: v for k, v in patch.items() if v is not None}}
    try:
        tool.model.model_validate(moved)
    except ValidationError:
        return None
    return patch


def _path(loc: Iterable[object]) -> str:
    return ".".join(str(part) for part in loc)


def names(values: Collection[str]) -> str:
    quoted = [f"`{value}`" for value in values]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))
