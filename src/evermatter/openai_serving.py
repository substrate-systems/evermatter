"""How Evermatter Cloud serves the tool list of OpenAI's apps: its instructions, its passthrough tools, its check.

`openai_tools` holds the list itself, and `cloud_origin.openai_app` says which request gets it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from typing import Any

from fastmcp.server.middleware.middleware import Middleware

from . import capabilities, log_events
from .openai_tools import INSTRUCTIONS, PASSTHROUGH_TEXTS
from .public_surface import DOORS, PASSTHROUGH_COMMANDS, public_surface, with_texts

log = logging.getLogger("evermatter.server")


def passthrough(tools: Iterable[Any]) -> list[Any]:
    """Copies of the passthrough tools with the short texts of this list. Their fields and schemas are the same."""
    short = []
    for tool in tools:
        description, texts = PASSTHROUGH_TEXTS[tool.name]
        short.append(tool.model_copy(update={
            "description": description, "parameters": with_texts(deepcopy(tool.parameters), texts)}))
    return short


class OpenAIListMiddleware(Middleware):
    """Give an app of this list its own short instructions, and report a reply that sends it to a tool it does not have.

    A reply is never rewritten: a person's own page may hold the same word. The log names the call and the part of
    the reply, never its content, so that the text in the server that wrote it can be corrected.
    """

    async def on_initialize(self, context, call_next):
        return _with_instructions(await call_next(context))

    async def on_discover(self, context, call_next):
        return _with_instructions(await call_next(context))

    async def on_call_tool(self, context, call_next):
        result = await call_next(context)
        _report(f"tool {context.message.name}", lambda: _parts_of_a_tool_result(result))
        return result

    async def on_get_prompt(self, context, call_next):
        result = await call_next(context)
        _report(f"prompt {context.message.name}", lambda: {"messages": result})
        return result

    async def on_read_resource(self, context, call_next):
        result = await call_next(context)
        _report("resource", lambda: {"contents": result})
        return result


def _with_instructions(result: Any) -> Any:
    if result is None or capabilities.current_tool_list() != capabilities.OPENAI_LIST:
        return result
    return result.model_copy(update={"instructions": INSTRUCTIONS})


def _report(call: str, parts: Callable[[], Mapping[str, Any]]) -> None:
    if capabilities.current_tool_list() != capabilities.OPENAI_LIST:
        return
    listed = frozenset(public_surface(capabilities.OPENAI_LIST).tools) | frozenset(PASSTHROUGH_COMMANDS.values())
    for name, part in parts().items():
        text = str(part)
        named = {door for door in DOORS.values() if door in text} | (_routed_tools(part) - listed)
        if named:
            # An event, not a line: a Cloud server blanks every line that it does not know.
            log_events.log_event(log, logging.WARNING, "unlisted_tool_named",
                                 fields={"call": call, "part": name, "named": sorted(named)})


def _routed_tools(part: Any) -> frozenset[str]:
    """The tools that the routes of a reply send the agent to: `{"tool": ...}` next to the arguments of the call."""
    found: set[str] = set()
    rest = [part]
    while rest:
        value = rest.pop()
        if isinstance(value, Mapping):
            tool = value.get("tool")
            if isinstance(tool, str) and tool.isidentifier() and ("args" in value or "arguments" in value):
                found.add(tool)
            rest.extend(value.values())
        elif isinstance(value, list | tuple):
            rest.extend(value)
    return frozenset(found)


def _parts_of_a_tool_result(result: Any) -> Mapping[str, Any]:
    structured = getattr(result, "structured_content", None)
    return structured if isinstance(structured, Mapping) else {"content": getattr(result, "content", None)}
