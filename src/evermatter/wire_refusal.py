"""A typed tool's refusal of a call whose arguments it cannot take.

One reply names every problem, so one corrected call fixes them all: each missing field, each unknown
field, and the first other error of each remaining field, in the tool's own field names. An unknown field
is pointed to where it belongs. The pointer reads only the declared field names of the typed tools: this
tool's close spellings first, then the other tools that declare the exact name. No word list or pattern
decides what a name meant, and a value's type never picks a field. The refusal carries no `retry`: a close
spelling can be the opposite field (`no_overwrite` and `overwrite`), and an agent follows `retry` as the
call that can succeed, so only the caller can say what it meant.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from difflib import get_close_matches
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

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
#: The most close spellings of one unknown field that a refusal names.
_MAX_CLOSE = 3


def refusal(
    name: str, error: Exception, *, tool: WireTool | None, tools: Mapping[str, WireTool], note_type: object = None
) -> OpError:
    """The refusal of a call to typed tool `name`, with its input withheld; `note_type` is the type the call declared."""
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
        # A field that another one can replace carries that field's name in its error.
        instead: dict[str, list[str]] = {}
        for problem in problems:
            if problem["type"] == _MISSING and (other := problem.get("ctx", {}).get("instead")):
                instead.setdefault(other, []).append(_path(problem["loc"]))
        sentences.extend(f"Or send `{other}` instead of {names(fields)}." for other, fields in instead.items())
    pointers = {key: _pointer(tool, tools, key, missing) for key in unknown[:_MAX_LISTED]}
    for key, pointer in pointers.items():
        sentences.extend(pointer.sentences(key))
    if nested:
        sentences.append(f"{names(nested[:_MAX_LISTED])} {'is' if len(nested) == 1 else 'are'} not a field.")
    for first in list(others.values())[:_MAX_LISTED]:
        sentences.append(f"`{_path(first['loc']) or 'the call'}`: {first['msg']}.")
    if tool.captures:
        from . import vault_skills

        # A note writer sent the Agent Skills format's own keys, so the caller meant a skill: name how to save one.
        declared = note_type if isinstance(note_type, str) else None
        if vault_skills.skill_attempt(unknown, declared) and (route := vault_skills.create_route("public")):
            sentences.append(route)

    # A key missing inside an argument's value (an item of a list) makes that argument invalid; only a missing
    # field of the tool itself is a missing argument.
    only_missing = bool(missing) and not (extras or others) and all(
        len(p["loc"]) == 1 for p in problems if p["type"] == _MISSING)
    code = "MISSING_ARGUMENT" if only_missing else "INVALID_ARGUMENT"
    details: dict[str, Any] = {}
    fields = _unique(field for pointer in pointers.values() for field in pointer.fields)
    if fields:
        details["candidates"] = fields[:_MAX_FIELDS]
    reply = OpError(code, f"{name}: {' '.join(sentences) or 'the call is not complete.'}", details=details)
    # The default remediation for MISSING_ARGUMENT sends a caller to a command line; this refusal says what to add.
    reply.remediation = None
    reply.writes = writes
    # The fields whose value was refused, for the row that keeps the call (`write_intake_refused`). An unknown field is
    # none of them: no save could hold it.
    reply.refused_fields = tuple(sorted({
        part for p in problems if p["type"] not in (_MISSING, _EXTRA) for part in p["loc"] if isinstance(part, str)}))
    reply.missing_fields = tuple(sorted({
        p["loc"][-1] for p in problems if p["type"] == _MISSING and isinstance(p["loc"][-1], str)}))
    return reply


class _Pointer:
    """Where one unknown field's value may belong: a close spelling in this tool, other tools, or nowhere known."""

    def __init__(self, close: list[str], tools: list[str], fallback: list[str]) -> None:
        #: This tool's declared fields spelled close to the name, best first.
        self.close = close
        #: Other typed tools that declare this exact field name, in table order.
        self.tools = tools
        #: The fields a refusal offers as candidates: the close spellings, else (with no tool named) the fallback.
        self.fields = close or ([] if tools else fallback)

    def sentences(self, key: str) -> list[str]:
        lines = [f"`{key}` is not a field of this tool."]
        if self.close:
            lines.append(f"The nearest {'field is' if len(self.close) == 1 else 'fields are'} {names(self.close)}.")
        if self.tools:
            more = len(self.tools) - _MAX_TOOLS
            listed = ", ".join(self.tools[:_MAX_TOOLS]) + (f" and {more} more" if more > 0 else "")
            lines.append(f"{listed} {'takes' if len(self.tools) == 1 else 'take'} `{key}`.")
        return lines


def _pointer(tool: WireTool, tools: Mapping[str, WireTool], key: str, missing: list[str]) -> _Pointer:
    """The places for unknown field `key`, from declared field names alone."""
    declared = list(tool.model.model_fields)
    elsewhere = [other.name for other in tools.values() if other.name != tool.name and key in other.model.model_fields]
    # difflib over the tool's own declared names reads a closed set that the schema fixes, not what a name meant.
    close = get_close_matches(key, declared, n=_MAX_CLOSE)
    # With no spelling or tool to point to, offer what the call lacks, then the other fields as declared.
    lacking = [field for field in declared if field in missing]
    fallback = [*lacking, *(field for field in declared if field not in lacking)][:_MAX_FIELDS]
    return _Pointer(close, elsewhere, fallback)


def _path(loc: Iterable[object]) -> str:
    return ".".join(str(part) for part in loc)


def names(values: Collection[str]) -> str:
    quoted = [f"`{value}`" for value in values]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))
