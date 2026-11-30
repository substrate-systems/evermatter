"""A typed tool's refusal of a call whose arguments it cannot take.

One reply names every problem, so one retry fixes them all: each missing field, each unknown field,
and the first other error of each remaining field, in the tool's own field names. An unknown field
is pointed to where it belongs. The pointer reads only the declared field names of the typed tools:
another tool that declares the exact name, else this tool's close spellings. No word list or pattern
decides what a name meant, and a value's type never picks a field. `retry` moves a value only when
exactly one declared field is spelled close to its name.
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
#: The most other tools that a refusal names for one field; the rest are counted ("and N more").
_MAX_TOOLS = 3
#: The most fields of this tool that a refusal offers as candidates.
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
    pointers = {key: _pointer(tool, tools, key, body) for key in unknown[:_MAX_LISTED]}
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
    """Where one unknown field's value belongs: another tool, a close spelling in this tool, or nowhere known."""

    def __init__(self, tools: list[str], close: list[str], known: list[str], move: str | None, wrapped: bool) -> None:
        #: Other typed tools that declare this exact field name, in table order.
        self.tools = tools
        #: This tool's declared fields spelled close to the name, best first. Empty when another tool answers.
        self.close = close
        #: The one close field that a retry may move the value to, else None.
        self.move = move
        #: The value goes in a one-item list, because the field takes a list.
        self.wrapped = wrapped
        #: The fields a refusal offers as candidates. A tool named for the field answers it, so none else is listed.
        self.fields = [] if tools else close or known[:_MAX_FIELDS]

    def sentences(self, key: str) -> list[str]:
        lines = [f"`{key}` is not a field of this tool."]
        if self.tools:
            more = len(self.tools) - _MAX_TOOLS
            listed = ", ".join(self.tools[:_MAX_TOOLS]) + (f" and {more} more" if more > 0 else "")
            lines.append(f"{listed} {'takes' if len(self.tools) == 1 else 'take'} `{key}`.")
        elif self.close:
            nearest = f"The nearest {'field is' if len(self.close) == 1 else 'fields are'} {names(self.close)}"
            lines.append(f"{nearest}, which takes a list." if self.wrapped else f"{nearest}.")
        return lines


def _pointer(tool: WireTool, tools: Mapping[str, WireTool], key: str, body: Mapping[str, Any]) -> _Pointer:
    """The place for unknown field `key`, from declared field names alone."""
    elsewhere = [other.name for other in tools.values() if other.name != tool.name and key in other.model.model_fields]
    known = sorted(tool.model.model_fields)
    # The exact name of another tool's field answers the question, so this tool's spellings are not offered.
    # difflib over the tool's own declared names reads a closed set that the schema fixes, not what a name meant.
    close = [] if elsewhere else get_close_matches(key, known, n=3)
    shape = _takes(tool.model, close[0], body[key]) if len(close) == 1 and close[0] not in body else None
    move = close[0] if shape is not None and body[key] is not None else None
    return _Pointer(elsewhere, close, known, move, shape == "list")


@cache
def _adapter(model: type[BaseModel], field: str) -> TypeAdapter:
    info = model.model_fields[field]
    return TypeAdapter(Annotated[info.annotation, *info.metadata] if info.metadata else info.annotation)


def _takes(model: type[BaseModel], field: str, value: Any) -> str | None:
    """`direct` when the field takes `value`, `list` when it takes it as a one-item list, else None.

    The field is already chosen by spelling; this only decides whether the moved value needs a list around it.
    """
    adapter = _adapter(model, field)
    for shape, candidate in (("direct", value), ("list", [value])):
        try:
            adapter.validate_python(candidate, strict=True)
        except ValidationError:
            continue
        return shape
    return None


def _move(tool: WireTool, body: Mapping[str, Any], pointers: Mapping[str, _Pointer]) -> dict[str, Any] | None:
    """The changes that move every unknown field to its one close field of this tool, else None.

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
