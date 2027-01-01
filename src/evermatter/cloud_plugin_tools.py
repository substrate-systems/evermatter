"""The Evermatter Cloud tool surface as the plugin build reads it.

The build takes tool names and listing disclosures from the command surface that serves the
tools, so a tool added there reaches the listing text and the Antigravity plugin without an edit here.
"""

from __future__ import annotations

import re
from functools import cache
from typing import NamedTuple

from .capabilities import FULL_LIST, OPENAI_LIST


class CloudTool(NamedTuple):
    name: str
    title: str
    read_only: bool
    destructive: bool
    open_world: bool
    does: str


def _first_sentence(text: str) -> str:
    """What a tool's served description says first, on one line and without its full stop."""
    return " ".join(re.split(r"\.(?:\s|$)", text.strip(), maxsplit=1)[0].split())


@cache
def cloud_tools(tool_list: str = FULL_LIST) -> tuple[CloudTool, ...]:
    """Every tool of one of the Cloud server's lists, in its listing order, with its annotation hints.

    The upload tools count: a listing that names every tool a person may be offered is right
    when the upload bridge is off, and one that omitted them would be wrong when it is on.
    """
    from . import commands, public_surface

    available = commands.product_commands_for("mcp", cloud=True, upload_bridge=True)
    surface = public_surface.public_surface(tool_list)
    published = public_surface.build_tools(available, tool_list)
    tools: list[CloudTool] = []
    for name in surface.listed_names(available):
        if name in published:
            annotations, title = published[name].annotations, published[name].title
            description = published[name].description
        else:
            # A command that keeps its own spelling is listed under its public name.
            command = next(
                item
                for item in available
                if public_surface.PASSTHROUGH_COMMANDS.get(item.name) == name
            )
            annotations, title = command.mcp_annotations, command.mcp_annotations.title
            description = command.description
        tools.append(
            CloudTool(
                name,
                title or name,
                bool(annotations.read_only_hint),
                bool(annotations.destructive_hint),
                bool(annotations.open_world_hint),
                _first_sentence(description or ""),
            )
        )
    return tuple(tools)


def tool_names() -> list[str]:
    return [tool.name for tool in cloud_tools()]


def disclosure_lines(lines: dict[str, str], notes: dict[str, str], tool_list: str = FULL_LIST) -> list[str]:
    """One line per tool that is not read-only: what it does, then what its hints say it can change and reach.

    What it does is the first sentence of the description that the server gives the assistant. `lines` holds the
    listing's own sentence for a tool whose description opens with an instruction to the assistant, and `notes`
    adds what neither the sentence nor the hints say. Both refuse a tool that is in neither
    list, so a rename cannot leave a stale claim in a listing.
    """
    changing = [tool for tool in cloud_tools(tool_list) if not tool.read_only]
    known = {tool.name for each in (FULL_LIST, OPENAI_LIST) for tool in cloud_tools(each) if not tool.read_only}
    unknown = sorted((set(lines) | set(notes)) - known)
    if unknown:
        raise ValueError(f"A listing names a changing tool that the Cloud server does not list: {unknown}")
    listed = []
    for tool in changing:
        does = lines.get(tool.name, tool.does)
        if not does:
            raise ValueError(f"The Cloud server gives {tool.name} no description for its listing line")
        effects = [does]
        if tool.destructive:
            effects.append("can overwrite, supersede or delete content")
        if tool.open_world:
            effects.append("can send data to or fetch data from outside your memory")
        if tool.name in notes:
            effects.append(notes[tool.name])
        listed.append(f"- `{tool.name}` ({tool.title}): {'; '.join(effects)}.")
    return listed
