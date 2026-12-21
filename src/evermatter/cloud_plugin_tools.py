"""The Evermatter Cloud tool surface as the plugin build reads it.

The build takes tool names and listing disclosures from the command surface that serves the
tools, so a tool added there reaches the listing text and the Antigravity plugin without an edit here.
"""

from __future__ import annotations

from functools import cache
from typing import NamedTuple


class CloudTool(NamedTuple):
    name: str
    title: str
    read_only: bool
    destructive: bool
    open_world: bool


@cache
def cloud_tools() -> tuple[CloudTool, ...]:
    """Every tool the Cloud server can list, in its listing order, with its annotation hints.

    The upload tools count: a listing that names every tool a person may be offered is right
    when the upload bridge is off, and one that omitted them would be wrong when it is on.
    """
    from . import commands, public_surface

    available = commands.product_commands_for("mcp", cloud=True, upload_bridge=True)
    surface = public_surface.public_surface()
    published = public_surface.build_tools(available)
    tools: list[CloudTool] = []
    for name in surface.listed_names(available):
        if name in published:
            annotations, title = published[name].annotations, published[name].title
        else:
            # A command that keeps its own spelling is listed under its public name.
            command = next(
                item
                for item in available
                if public_surface.PASSTHROUGH_COMMANDS.get(item.name) == name
            )
            annotations, title = command.mcp_annotations, command.mcp_annotations.title
        tools.append(
            CloudTool(
                name,
                title or name,
                bool(annotations.read_only_hint),
                bool(annotations.destructive_hint),
                bool(annotations.open_world_hint),
            )
        )
    return tuple(tools)


def tool_names() -> list[str]:
    return [tool.name for tool in cloud_tools()]


def disclosure_lines(notes: dict[str, str]) -> list[str]:
    """One line per tool that is not read-only, from its hints: what it can change and where it can reach.

    A note names what a tool covers that its hints cannot say; it refuses a note for a tool that
    is gone, so a rename cannot leave a stale claim in a listing.
    """
    unknown = sorted(set(notes) - set(tool_names()))
    if unknown:
        raise ValueError(f"A listing note names a tool the Cloud server does not list: {unknown}")
    lines = []
    for tool in cloud_tools():
        if tool.read_only:
            continue
        # Every tool that is not read-only changes the account, but not each one writes to the memory (a
        # download, for one, leaves the notes as they are), so the base clause stays as wide as the hint.
        effects = ["changes something in your Evermatter account"]
        if tool.destructive:
            effects.append("can overwrite, supersede or delete saved content")
        if tool.open_world:
            effects.append("can send data to or fetch data from outside your memory")
        if tool.name in notes:
            effects.append(notes[tool.name])
        lines.append(f"- `{tool.name}` ({tool.title}): {'; '.join(effects)}.")
    return lines
