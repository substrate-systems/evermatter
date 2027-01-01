"""How Evermatter Cloud serves the tool list of OpenAI's apps: its instructions, its passthrough tools, its check.

`openai_tools` holds the list itself, and `cloud_origin.openai_app` says which request gets it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from copy import deepcopy
from functools import cache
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

    A reply is never rewritten: a person's own page may hold the same word. The log names the kind of
    reply and Evermatter's own tool in it, never a word of the reply, so that the server's text can be corrected.
    """

    async def on_initialize(self, context, call_next):
        return _with_instructions(await call_next(context))

    async def on_discover(self, context, call_next):
        return _with_instructions(await call_next(context))

    async def on_call_tool(self, context, call_next):
        result = await call_next(context)
        _report("tool", _tool_reply(result))
        return result

    async def on_get_prompt(self, context, call_next):
        result = await call_next(context)
        _report("prompt", result)
        return result

    async def on_read_resource(self, context, call_next):
        result = await call_next(context)
        _report("resource", result)
        return result


def _with_instructions(result: Any) -> Any:
    if result is None or capabilities.current_tool_list() != capabilities.OPENAI_LIST:
        return result
    return result.model_copy(update={"instructions": INSTRUCTIONS})


def _report(call: str, value: Any) -> None:
    if capabilities.current_tool_list() != capabilities.OPENAI_LIST:
        return
    text = str(value)
    named = {door for door in DOORS.values() if door in text} | (_routed_tools(value) & _names_of_the_other_list())
    if named:
        # An event, not a line: a Cloud server blanks every line that it does not know.
        log_events.log_event(log, logging.WARNING, "unlisted_tool_named",
                             fields={"call": call, "named": sorted(named)})


@cache
def _names_of_the_other_list() -> frozenset[str]:
    """The tools and commands of Evermatter that this list lacks. Only these are logged: a person's row can hold a
    field `tool` of its own."""
    from . import commands  # the whole registry, which a server has loaded before its first reply

    full, short = public_surface(capabilities.FULL_LIST), public_surface(capabilities.OPENAI_LIST)
    every = {*full.tools, *PASSTHROUGH_COMMANDS, *(command.name for command in commands.PRODUCT_COMMANDS)}
    return frozenset(every) - frozenset(short.tools) - frozenset(PASSTHROUGH_COMMANDS.values())


def _routed_tools(value: Any) -> frozenset[str]:
    """Every value that stands as `tool` beside `args` or `arguments`, which is how a reply routes the agent."""
    found: set[str] = set()
    rest = [value]
    while rest:
        value = rest.pop()
        if isinstance(value, Mapping):
            tool = value.get("tool")
            if isinstance(tool, str) and ("args" in value or "arguments" in value):
                found.add(tool)
            rest.extend(value.values())
        elif isinstance(value, list | tuple):
            rest.extend(value)
    return frozenset(found)


def _tool_reply(result: Any) -> Any:
    structured = getattr(result, "structured_content", None)
    return structured if isinstance(structured, Mapping) else getattr(result, "content", None)
