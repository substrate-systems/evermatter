"""Immutable, context-local descriptions of Evermatter's active command surface."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any

from . import operation_entries

# This vendor metadata key declares fixed service protocol features on their command owner.
SERVICE_CAPABILITIES_META_KEY = "io.exomem/service-capabilities"

#: The two public tool lists: the one that every client gets, and the one for OpenAI's apps on Evermatter Cloud.
FULL_LIST, OPENAI_LIST = "full", "openai"


@dataclass(frozen=True, slots=True)
class ActiveSurfaceDescriptor:
    """Trusted adapter identity and the exact commands it exports."""

    surface: str
    profile: str
    tier2_enabled: bool
    product_commands: tuple[str, ...]
    exported_aliases: tuple[str, ...] = ()
    hand_registered_tools: tuple[str, ...] = ()
    unavailable_reasons: tuple[tuple[str, str], ...] = ()
    compatibility_commands: tuple[str, ...] = ()
    #: How this surface spells a converted command (see `operation_entries.TOOL_SHAPES`).
    #: Only an MCP surface lists renderings; every other surface keeps the grouped spelling, but for a hook's
    #: recall, whose reader holds the MCP tools (`for_hook`).
    tool_shape: str = "grouped"
    #: The exact filtered registry used by discovery and invocation resolution.
    contributing_commands: tuple[Any, ...] = field(default=(), repr=False, compare=False, hash=False)
    #: Which of the public tool lists this surface shows (see `public_surface.TOOL_LISTS`).
    tool_list: str = FULL_LIST
    #: The same surface with the list for OpenAI's apps. Only a Cloud server has one (`cloud_origin.openai_app`).
    for_openai: ActiveSurfaceDescriptor | None = field(default=None, repr=False, compare=False, hash=False)

    def __post_init__(self) -> None:
        if self.tool_shape not in operation_entries.TOOL_SHAPES:
            raise ValueError(f"unknown tool shape: {self.tool_shape!r}")
        for field_name in (
            "product_commands",
            "exported_aliases",
            "hand_registered_tools",
            "compatibility_commands",
        ):
            values = tuple(getattr(self, field_name))
            if len(values) != len(set(values)):
                raise ValueError(f"{field_name} contains duplicate command names")
            if any(not isinstance(value, str) or not value for value in values):
                raise ValueError(f"{field_name} must contain non-empty strings")
            object.__setattr__(self, field_name, values)
        if not self.surface or not self.profile:
            raise ValueError("surface and profile must be non-empty")

    @property
    def callable_commands(self) -> frozenset[str]:
        return frozenset(
            (*self.product_commands, *self.compatibility_commands, *self.exported_aliases, *self.hand_registered_tools)
        )

    @property
    def fingerprint(self) -> str:
        canonical = json.dumps(
            {
                "surface": self.surface,
                "profile": self.profile,
                "tier2_policy": "enabled" if self.tier2_enabled else "disabled",
                "available_product_tools": sorted(self.product_commands),
                "exported_aliases": sorted(self.exported_aliases),
                "hand_registered_tools": sorted(self.hand_registered_tools),
                **self._shape_metadata(),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def as_metadata(self) -> dict[str, object]:
        return {
            "surface": self.surface,
            "profile": self.profile,
            "tier2_policy": "enabled" if self.tier2_enabled else "disabled",
            "available_product_tools": sorted(self.product_commands),
            "exported_aliases": sorted(self.exported_aliases),
            "hand_registered_tools": sorted(self.hand_registered_tools),
            **self._shape_metadata(),
            "active_capability_sha256": self.fingerprint,
        }

    def _shape_metadata(self) -> dict[str, Any]:
        """The tool shape, stated only when it is not the grouped spelling every other surface uses.

        Two shapes list the same names and take different arguments, so the fingerprint
        has to tell them apart; leaving the default out keeps every grouped surface's
        fingerprint as it was.
        """
        if self.tool_shape == "grouped":
            return {}
        from .public_surface import DOORS, public_surface

        surface = public_surface(self.tool_list)
        doors = {door: sorted(op.name for op in surface.door_operations(door, self.contributing_commands, listed=True))
                 for door in DOORS.values()}
        return {"tool_shape": self.tool_shape,
                **({} if self.tool_list == FULL_LIST else {"tool_list": self.tool_list}),
                **({"available_operations": {door: ops for door, ops in doors.items() if ops}}
                   if any(doors.values()) else {})}


_ACTIVE_SURFACE: ContextVar[ActiveSurfaceDescriptor | None] = ContextVar(
    "exomem_active_surface", default=None
)


def current_active_surface() -> ActiveSurfaceDescriptor | None:
    """Return the trusted descriptor bound to this invocation, if any."""

    return _ACTIVE_SURFACE.get()


@contextmanager
def active_surface(descriptor: ActiveSurfaceDescriptor) -> Iterator[None]:
    """Bind one descriptor for a nested, task-local adapter invocation, with the tool list of its caller."""

    token = _ACTIVE_SURFACE.set(for_caller(descriptor))
    try:
        yield
    finally:
        _ACTIVE_SURFACE.reset(token)


def for_hook(descriptor: ActiveSurfaceDescriptor, command: str, arguments: Mapping[str, Any]) -> ActiveSurfaceDescriptor:
    """The descriptor for one REST or CLI call: a hook's recall is spelled for the agent that reads it.

    A hook recalls over REST or the CLI and puts the reply in front of an agent that holds the MCP tools, so a call
    that the reply names must be one of those. Another caller of these doors follows the reply over the same door,
    which takes the grouped calls alone.
    """
    return for_agent(descriptor) if command == "activate_context" and _sent_by_hook(arguments) else descriptor


def _sent_by_hook(arguments: Mapping[str, Any]) -> bool:
    """Whether a recall holds the two keys that the retrieve hook derives, which the help asks no caller for.

    The help asks each caller for its app's name, a conversation id and a project key or a folder's path. The hook
    sends an episode key and a folder key in place of the last two. An agent can hold an episode key that a save gave
    it, so that key alone is no proof. A caller that sends both keys is taken for a hook.
    """
    session, workspace = arguments.get("session"), arguments.get("workspace")
    if not (arguments.get("client") and isinstance(session, str) and isinstance(workspace, str)):
        return False
    from .episode_capture import EPISODE_KEY_RE
    from .repository_identity import WORKSPACE_KEY_HEX

    return bool(EPISODE_KEY_RE.fullmatch(session) and re.fullmatch(rf"[0-9a-f]{{{WORKSPACE_KEY_HEX}}}", workspace))


def for_agent(descriptor: ActiveSurfaceDescriptor) -> ActiveSurfaceDescriptor:
    """The descriptor of another door, spelled for an agent that holds the MCP tools."""
    from .commands import product_commands_for
    from .public_surface import public_surface

    served = product_commands_for("mcp", expose_tier2=descriptor.tier2_enabled)
    return replace(
        descriptor, tool_shape="public", contributing_commands=served,
        product_commands=public_surface(FULL_LIST).listed_names(served),
    )


def for_caller(descriptor: ActiveSurfaceDescriptor) -> ActiveSurfaceDescriptor:
    """The descriptor with the tool list that the app that sent this request gets."""
    if descriptor.for_openai is None:
        return descriptor
    from . import cloud_origin

    return descriptor.for_openai if cloud_origin.openai_app() else descriptor


def current_tool_list() -> str:
    """The public tool list of this call: the bound surface's, else the one that the request's app gets."""
    active = _ACTIVE_SURFACE.get()
    if active is not None:
        return active.tool_list
    from . import cloud_cell

    if not cloud_cell.cloud_mode_enabled():
        return FULL_LIST
    from . import cloud_origin

    return OPENAI_LIST if cloud_origin.openai_app() else FULL_LIST


def current_tool_shape() -> str:
    """The tool shape of the surface serving this call.

    Where no surface is bound (a direct Python call, a test, a script) nothing lists a
    rendering, so the answer is the grouped spelling that the command registry executes.
    A request from an app of the short list is the exception: middleware answers it before a
    tool binds its surface, and no list of that app has a grouped command.
    """
    active = _ACTIVE_SURFACE.get()
    if active is not None:
        return active.tool_shape
    return "public" if current_tool_list() == OPENAI_LIST else "grouped"


def shows_links_by_title() -> bool:
    """Whether the surface serving this call shows a page's links as `[[Title]]` (the public tool shape)."""
    return current_tool_shape() == "public"


def active_spell_call(command: str, arguments: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """The tool and arguments that call a grouped command on the surface serving this call."""
    return operation_entries.spell_call(command, arguments, current_tool_shape())


def has_doors() -> bool:
    """Whether the tool list of this call's app has the two general doors, so that a text may send the agent there."""
    return current_tool_list() == FULL_LIST


def has_tool_for(command: str, arguments: Mapping[str, Any]) -> bool:
    """Whether the tool list of this call's app carries this call. Only a list without the doors leaves one out."""
    if has_doors():
        return True  # A mix of arguments that no single tool spells is still a call that this list carries.
    try:
        active_spell_call(command, arguments)
    except operation_entries.LeftOutOperation:
        return False
    return True


def active_tool(command: str, arguments: Mapping[str, Any]) -> str:
    """The name of the tool that carries this call on the list of this call's app."""
    return active_spell_call(command, arguments)[0]


def active_call_text(command: str, arguments: Mapping[str, Any]) -> str:
    """A grouped-command call written the way the surface serving this call spells it."""
    return operation_entries.call_text(command, arguments, current_tool_shape())


def active_named_call(command: str, arguments: Mapping[str, Any]) -> str:
    """A grouped-command call for prose: the tool's name alone when the name says it all, else the call."""
    try:
        tool, spelled = active_spell_call(command, arguments)
    except operation_entries.LeftOutOperation:
        return operation_entries.ANOTHER_APP
    return operation_entries.format_call(tool, spelled) if spelled else tool


def active_tools(command: str, effect: operation_entries.Effect | None = None) -> tuple[str, ...]:
    """The tools the surface serving this call lists for a grouped command, one side if asked."""
    active = current_active_surface()
    names = operation_entries.listed_tools(command, current_tool_shape(), effect)
    if active is not None and active.tool_shape != "grouped":
        return tuple(name for name in names if name in active.product_commands)
    return names


def active_field(leaf: str) -> str:
    """The name that the typed tool serving this call gives a grouped command's field, for a refusal that names it.

    A command's refusal names its fields as the command spells them. An agent that called a typed tool sends
    that tool's spelling (`type` where the command says `note_type`), so the command's name would send it to a
    field the tool lacks. Outside a typed call (CLI, REST, a door) the command's own name stands.
    """
    from .command_surface import current_rendering
    from .public_surface import typed_tool

    tool = typed_tool(current_rendering())
    return leaf if tool is None else tool.wire_field(leaf)


def active_call_route(command: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """A grouped-command call as a `{"tool", "args"}` route, spelled for the serving surface."""
    return operation_entries.call_route(command, arguments, current_tool_shape())


#: What prose names when the serving surface lists no tool for a command. A tool the caller cannot
#: call would invite a call that fails, so the text says that this surface has none.
NO_LISTED_TOOL = "a tool this surface does not list"


def active_tools_text(command: str, effect: operation_entries.Effect | None = None) -> str:
    """The tools the serving surface lists for a grouped command, for one line of prose.

    A surface can list none (a bound typed surface that omits the tool), and prose built around an
    empty name reads broken, so the answer then is `NO_LISTED_TOOL`. Code that needs to know whether a
    tool is listed asks `active_tools`.
    """
    return "/".join(active_tools(command, effect)) or (
        NO_LISTED_TOOL if current_tool_list() == FULL_LIST else operation_entries.ANOTHER_APP)


def project_call_routes(value: Any, *, strict: bool = True) -> Any:
    """Spell authored structured routes for the serving surface using operation entries.

    An authored route that no public tool carries raises ValueError, because guidance that names a
    tool the surface cannot call must fail where it is written. A runtime result passes
    `strict=False` instead: a route that cannot be spelled stays as authored, since a finished
    call must not become a failure for the sake of a hint.
    """
    if current_tool_shape() == "grouped":
        return value
    if isinstance(value, list | tuple):
        return [project_call_routes(item, strict=strict) for item in value]
    if not isinstance(value, dict):
        return value
    result = {key: project_call_routes(item, strict=strict) for key, item in value.items()}
    if isinstance(remedy := result.get("graph_sync_remediation"), str):
        from . import graph_sync

        result["graph_sync_remediation"] = graph_sync.spelled_remedy(remedy)
    tool = result.get("tool")
    if not isinstance(tool, str):
        return result
    from .public_surface import public_surface

    argument_key = "arguments" if "arguments" in result else "args"
    arguments = result.get(argument_key)
    if not public_surface().carries(tool):
        # A typed tool's name is no grouped command, yet an authored route may call it with grouped arguments.
        command = public_surface().authored_command(tool, arguments) if isinstance(arguments, dict) else None
        if command is None:
            return result
        tool = command
    operations = operation_entries.OPERATIONS.get(tool)
    if arguments is None:
        fields = (operations.every_field() | ({operations.selector} if operations.selector else set())
                  if operations is not None else set())
        arguments = {key: result.pop(key) for key in list(result) if key in fields}
    if operations is not None and operations.selector and operations.selector not in arguments:
        result.pop("tool")
        result["tools"] = list(active_tools(tool))
        return result
    try:
        name, arguments = active_spell_call(tool, arguments)
    except operation_entries.LeftOutOperation:
        # The words around the route stay; the tool that the caller's list lacks goes.
        return {**{key: item for key, item in result.items() if key not in ("tool", argument_key)},
                "use": operation_entries.ANOTHER_APP}
    except ValueError:
        if strict:
            raise
        return value
    result.update(tool=name, **({argument_key: arguments} if arguments or argument_key in result else {}))
    return result
