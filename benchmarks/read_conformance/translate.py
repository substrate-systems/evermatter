"""A case's arguments as the served door takes them, and as the engine takes them.

Python is served the public call. The engine is sent the leaf arguments that the door's own
translation produces from that call, so both sides answer the same question. Loads the product, so it
runs in a fixture child process only.
"""

from __future__ import annotations

from typing import Any

from .cases import Case


class Refused(Exception):
    """The door refuses this call before any read: the engine is never asked, as it would not be."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def public_call(case: Case) -> tuple[str, dict[str, Any]]:
    """The public tool name and arguments that stand for the case. A leaf spelling is respelled."""
    from evermatter import operation_entries, public_surface, public_tools

    names = {*public_tools.TOOLS, *public_surface.DOORS.values(), *public_surface.PASSTHROUGH_COMMANDS.values()}
    if case.tool in names:
        return case.tool, case.args
    try:
        return operation_entries.spell_call(case.tool, case.args, "public")
    except ValueError as error:
        raise Refused("UNSPELLABLE", str(error)) from None


def leaf_arguments(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The leaf arguments the engine is sent: the door's translation of the public call."""
    from evermatter import commands, public_surface
    from evermatter.cli_ops import OpError

    if tool in public_surface.PASSTHROUGH_COMMANDS.values():
        return dict(arguments)  # a passthrough tool keeps its own spelling
    try:
        _, leaf = public_surface.public_surface().resolve(
            tool, arguments, commands.product_commands_for("mcp"), strict=True, passthrough=frozenset(),
        )
    except OpError as error:
        raise Refused(str(error.code), str(error)) from None
    return dict(leaf)
