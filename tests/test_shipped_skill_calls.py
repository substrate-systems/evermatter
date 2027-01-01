"""Every call that the shipped skills spell is one the published tool surface takes.

An agent copies a call from skill text as written. When the tool surface changes and the skill text does
not, the agent sends fields the tool refuses or names operations that no door serves. This test reads every
code span and code block of the shipped skill text, parses each call with Python's parser, and checks it
against the published tools and door operations. The surface is the single source; the skills follow it.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from evermatter import commands, workflow_skills
from evermatter.public_surface import DOORS, PASSTHROUGH_COMMANDS, help_for, public_surface

SCHEMA = Path(__file__).resolve().parents[1] / "src" / "evermatter" / "_scaffold" / "_Schema"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mcp_tool_schemas.json"

# A door operation is spelled `<area>.<action>` in lowercase snake case: the format the doors publish.
_OPERATION_SHAPE = re.compile(r"^[a-z_]+\.[a-z_-]+$")

# Calls the skills name that are a harness's own discovery tools, not Evermatter tools.
_HARNESS_CALLS = frozenset({"ToolSearch"})  # nosemgrep: ep-word-set -- the closed set of harness calls the skill text names.


def _shipped_files() -> list[Path]:
    return sorted([SCHEMA / "SKILL.md", *(SCHEMA / "references").glob("*.md"),
                   *(SCHEMA / "workflow-skills").glob("*/SKILL.md")])


def _spans(path: Path) -> Iterator[tuple[int, str]]:
    """Every inline code span and code block, with its starting line.

    An inline span that wraps onto the next line arrives as one span, its line break read as a space.
    """
    for token in MarkdownIt("commonmark").parse(path.read_text(encoding="utf-8")):
        if token.type in ("fence", "code_block") and token.map:
            yield token.map[0] + (2 if token.type == "fence" else 1), token.content
        elif token.type == "inline" and token.map:
            for child in token.children or ():
                if child.type == "code_inline":
                    yield token.map[0] + 1, child.content.strip()


@cache
def _tool_fields() -> dict[str, frozenset[str]]:
    tools = json.loads(FIXTURE.read_text(encoding="utf-8"))
    published = {name: frozenset(tool["inputSchema"].get("properties", {})) for name, tool in tools.items()}
    # A tool that a skill needs is listed only where the service can serve it, so the fixture lacks it.
    needed = {skill["needs"] for skill in workflow_skills.list_skills() if "needs" in skill}
    served = {command.name: command for command in commands.PRODUCT_COMMANDS if command.name in needed}
    return published | {
        name: frozenset(param.name for param in command.params) for name, command in served.items()
    }


@cache
def _door_operations() -> dict[str, frozenset[str]]:
    return {door: frozenset(ops) for door, ops in public_surface().doors.items()}


@cache
def _operation_fields(name: str) -> frozenset[str] | None:
    """The argument names one door operation accepts, or None when its schema leaves them open."""
    reply = help_for(name, commands.PRODUCT_COMMANDS)
    replies = reply.get("tools", [reply])
    fields: set[str] = set()
    for one in replies:
        fields.update(one.get("arguments", {}))
        for alternative in one.get("alternatives", ()):
            fields.update(alternative.get("properties", {}))
    return frozenset(fields) or None


@cache
def _internal_names() -> tuple[frozenset[str], frozenset[str]]:
    """Grouped command names and their internal kinds: what the doors hide behind `<area>.<action>`."""
    ops = [op for door in public_surface().doors.values() for op in door.values()]
    names = {op.name for op in ops}
    return (frozenset(op.command for op in ops) - set(_tool_fields()),
            frozenset(op.kind for op in ops if "-" in op.kind) - names)


# Skill text writes a value the agent fills as `<placeholder>` or `...`; both stand for one expression.
_PLACEHOLDER = re.compile(r"<[^<>`\n]*>")
_TRAILING_ELLIPSIS = re.compile(r",\s*\.\.\.\s*\)")


def _calls(text: str) -> list[ast.Call]:
    text = _TRAILING_ELLIPSIS.sub(lambda match: "\n" * match[0].count("\n") + ")", _PLACEHOLDER.sub("_", text))
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)]


def _constant_keys(node: ast.expr) -> list[str]:
    if not isinstance(node, ast.Dict):
        return []
    return [key.value for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)]


def _call_problems(call: ast.Call) -> list[str]:
    name = call.func.id
    tools = _tool_fields()
    if name in _HARNESS_CALLS or (name in PASSTHROUGH_COMMANDS.values() and name not in tools):
        # A passthrough tool outside the fixture is published only by the Cloud gateway; its fields are its own.
        return []
    if name not in tools:
        return [f"`{name}(...)` is not a published tool"]
    problems = [f"`{name}` takes no field `{keyword.arg}`" for keyword in call.keywords
                if keyword.arg is not None and keyword.arg not in tools[name]]
    if name not in DOORS.values():
        return problems
    operation = next((k.value for k in call.keywords if k.arg == "operation"), None)
    if not (isinstance(operation, ast.Constant) and isinstance(operation.value, str)):
        return problems
    if operation.value not in _door_operations()[name]:
        return [*problems, f"`{name}` serves no operation `{operation.value}`"]
    accepted = _operation_fields(operation.value)
    arguments = next((k.value for k in call.keywords if k.arg == "arguments"), None)
    if accepted is not None and arguments is not None:
        problems += [f"`{operation.value}` takes no argument `{key}`"
                     for key in _constant_keys(arguments) if key not in accepted]
    return problems


def _span_problems(span: str) -> list[tuple[int, str]]:
    calls = _calls(span)
    problems = [(call.lineno - 1, problem) for call in calls for problem in _call_problems(call)]
    commands_hidden, kinds_hidden = _internal_names()
    all_operations = set().union(*_door_operations().values())
    areas = {name.split(".", 1)[0] for name in all_operations}
    lines = span.splitlines()
    for offset, line in enumerate(lines):
        name = line.strip()
        if not calls and len(lines) > 1:
            # Mixed-format blocks can include standalone calls among other examples.
            problems.extend((offset, problem) for call in _calls(name) for problem in _call_problems(call))
        if _OPERATION_SHAPE.match(name) and name.split(".", 1)[0] in areas and name not in all_operations:
            problems.append((offset, f"`{name}` is not a door operation"))
        if name in commands_hidden:
            problems.append((offset, f"`{name}` is an internal command name; name the tool or the door operation"))
        if name in kinds_hidden:
            problems.append((offset, f"`{name}` is an internal kind; spell the door operation `<area>.<action>`"))
    return problems


def _findings() -> list[str]:
    findings = []
    for path in _shipped_files():
        for number, span in _spans(path):
            findings += [f"{path.relative_to(SCHEMA)}:{number + offset}: {problem}"
                         for offset, problem in _span_problems(span)]
    return findings


def test_every_call_in_the_shipped_skills_is_one_the_surface_takes() -> None:
    findings = _findings()
    assert not findings, "\n".join(findings)


def test_the_check_reads_calls_written_with_placeholders() -> None:
    assert _span_problems('recall_context(turn=<the message>, rerank=<x>, ...)')


def test_the_check_reports_an_invalid_argument_in_a_multiline_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f"{__name__}.SCHEMA", tmp_path)
    (tmp_path / "SKILL.md").write_text(
        'Example:\n\n```python\nmanage_memory(\n'
        '    operation="records.retract",\n'
        '    arguments={"nope": 1},\n)\n```\n',
        encoding="utf-8",
    )

    assert _findings() == ["SKILL.md:4: `records.retract` takes no argument `nope`"]


@pytest.mark.parametrize(("span", "problem"), [
    ('search_memory(query="x", rerank=False)', "takes no field `rerank`"),
    ('inspect_memory(operation="curation.work-item")', "serves no operation"),
    ('manage_memory(operation="records.retract", arguments={"nope": 1})', "takes no argument `nope`"),
    ("move_file(path='a')", "is not a published tool"),
    ("resolve-relation", "internal kind"),
])
def test_the_check_names_each_kind_of_drift(span: str, problem: str) -> None:
    assert any(problem in found for _, found in _span_problems(span))
