#!/usr/bin/env python3
"""PostToolUse hook: what a structured Evermatter tool result tells the other hooks.

Two facts reach the hooks only through the agent's own tool calls, and both are in the result
the client hands this hook, never in transcript text:

1. The person's saved involvement level. A `read_instructions` or `memory_settings` result carries a
   top-level `engagement` block. When its `source` is a saved preference, the level is stored as the
   `hook_cadence` record that the retrieve hook's session fetch also writes, with the same precedence and
   one-day expiry. A result is never allowed to clear the record: `config` or `default` there does not
   prove that the preference read succeeded, and the expiry ends a cleared level.
2. The agent's writes. A successful Evermatter write or episode record leaves one append-only mark in
   the session state that the Stop hook reads and deletes, so a save made from a Codex code-mode cell,
   which a transcript shows only as `exec`, still quiets the capture reminder and resets the episode count.

The hook never writes memory itself. It depends only on the standard library and its sibling hook
scripts, makes no network call and never raises: a hook must not break a session.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

#: The payload bound. A recall result can be large; a result past this is not parsed.
_MAX_INPUT_BYTES = 8 * 1024 * 1024
#: The two tools whose result may carry the saved level. A closed pair that the server fixes; a host adds its
#: own prefix to the name, so the tail is matched.
_LEVEL_TOOLS = ("read_instructions", "memory_settings")
#: Only the coding context describes a hooked client; `evermatter.hook_cadence_carrier.block` serves the
#: same context and no other.
_CODING_CONTEXT = "coding"


@lru_cache(maxsize=1)
def _capture():
    """The capture hook, loaded once for its detectors: one definition of an Evermatter write."""
    path = Path(__file__).with_name("evermatter_capture_nudge.py")
    spec = importlib.util.spec_from_file_location("_evermatter_capture_nudge", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _payloads(response: object) -> tuple[list[dict], bool]:
    """The structured payloads of a `tool_response`, and whether the client marks the call as an error.

    Claude Code and Codex differ in how they wrap an MCP result: the content blocks, a `structuredContent`
    object beside them, a JSON string or the payload itself. Every shape is read; a payload that cannot be
    parsed is simply absent.
    """
    capture = _capture()
    errored = False
    payloads: list[dict] = []
    if isinstance(response, dict):
        errored = response.get("isError") is True or response.get("is_error") is True
        structured = response.get("structuredContent")
        if isinstance(structured, dict):
            payloads.append(structured)
        if "content" in response:
            payloads.extend(capture._result_payloads(response["content"]))
        elif not isinstance(structured, dict):
            payloads.append(response)
    else:
        payloads.extend(capture._result_payloads(response))
    return payloads, errored


def _unwrapped(payload: dict) -> dict:
    """The tool's own result: the REST-style envelope `{"success": true, "data": {...}}` is opened."""
    data = payload.get("data")
    return data if payload.get("success") is True and isinstance(data, dict) else payload


def _saved_level(tool_name: str, payloads: list[dict]) -> tuple[str, str] | None:
    """The level and saved source of a `read_instructions` or `memory_settings` result, or None."""
    capture = _capture()
    if not tool_name.lower().endswith(_LEVEL_TOOLS):
        return None
    core = capture._state_core()
    for payload in payloads:
        engagement = _unwrapped(payload).get("engagement")
        if not isinstance(engagement, dict):
            continue
        source = engagement.get("source")
        level = capture._canonical_level(engagement.get("level"))
        if (
            source in core.HOOK_CADENCE_SOURCES
            and level
            and engagement.get("context") == _CODING_CONTEXT
        ):
            return level, source
    return None


def _event(data: dict, client: str | None) -> tuple[str, object, object, bool, str]:
    """The tool name, input, response, a client-reported failure and the session key of one PostToolUse payload.

    Claude Code, Codex and Grok Build name these fields alike (snake_case or camelCase, and Grok's result under
    `toolResult`). Antigravity differs: `toolCall` holds the name and arguments, `result` is a string and a
    failed call carries an `error` string. A subagent runs in a conversation of its own, so Antigravity keys the
    state on `rootConversationId`: a save made there counts for the turn the person is in. A client without that
    field (before CLI 1.5.22 or App 2.38) leaves the key empty and records nothing.
    """
    if client == "antigravity":
        call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
        error = data.get("error")
        return (
            str(call.get("name") or ""),
            call.get("args"),
            data.get("result"),
            isinstance(error, str) and bool(error.strip()),
            str(data.get("rootConversationId") or ""),
        )
    response = data.get("tool_response", data.get("toolResponse", data.get("toolResult")))
    return (
        str(data.get("tool_name") or data.get("toolName") or ""),
        data.get("tool_input", data.get("toolInput")),
        response,
        False,
        str(data.get("session_id") or data.get("sessionId") or ""),
    )


def _mark_kind(tool_name: str, tool_input: object, payloads: list[dict], errored: bool) -> str | None:
    """`record` for a successful episode record, `write` for another successful Evermatter write, else None."""
    capture = _capture()
    failed = errored or any(capture._refusal_payload(payload) for payload in payloads)
    tool = {
        "name": tool_name,
        "operation": "",
        "input": tool_input if isinstance(tool_input, dict) else {},
        "failed": failed,
        "saved_to_vault": any(_unwrapped(payload).get("saved_to_vault") is True for payload in payloads),
    }
    if capture._successful_episode_record(tool):
        return "record"
    return "write" if capture._successful_kb_write(tool) else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--client", choices=("claude", "codex", "antigravity", "grok"))
    home = parser.add_mutually_exclusive_group()
    home.add_argument("--hook-home")
    home.add_argument("--hook-home-env")
    # Every installed hook command carries the mode; this hook behaves the same in each.
    parser.add_argument("--activation-mode", choices=("mcp", "working-set"))
    try:
        args = parser.parse_args(argv or [])
    except SystemExit:
        return 0
    try:
        status = _run(args)
    except Exception:  # noqa: BLE001 - a hook must never break the session
        status = 0
    if args.client == "antigravity":
        # Antigravity reads an empty reply as invalid JSON; `{}` leaves the tool output unchanged.
        print("{}")
    return status


def _run(args: argparse.Namespace) -> int:
    capture = _capture()
    conflicts = capture._normalize_env_aliases()
    if args.hook_home_env is not None:
        args.hook_home = os.environ.get(args.hook_home_env)
        if not args.hook_home or not args.hook_home.strip():
            return 0  # An unavailable platform home must not fall back to a local profile.
    for name, value in (("EVERMATTER_HOOK_CLIENT", args.client), ("EVERMATTER_HOOK_HOME", args.hook_home)):
        if value is not None:
            os.environ[name] = value
    if conflicts and capture._skips_turn(conflicts, home_decided=args.hook_home is not None):
        return 0  # never guess where data lives
    if os.environ.get("EVERMATTER_CAPTURE_NUDGE_DISABLE"):
        return 0
    raw = sys.stdin.read(_MAX_INPUT_BYTES + 1)
    if not raw.strip() or len(raw) > _MAX_INPUT_BYTES:
        return 0
    data = json.loads(raw)
    if not isinstance(data, dict):
        return 0
    tool_name, tool_input, response, client_error, session_id = _event(data, args.client)
    if not re.search(capture._KB_SERVER, tool_name, re.I):
        return 0
    payloads, errored = _payloads(response)
    errored = errored or client_error
    core = capture._state_core()
    hook_home = capture._hook_home()

    saved = None if errored else _saved_level(tool_name, payloads)
    if saved is not None:
        core.save_hook_cadence(hook_home, *saved)

    # At `off` the Stop hook returns before it reads the state, so a mark would only wait for the next take.
    if not session_id or capture._PROMINENCE_PRESETS[capture._prominence()] is None:
        return 0
    kind = _mark_kind(tool_name, tool_input, payloads, errored)
    if kind is not None:
        core.add_nudge_mark(hook_home, capture._hook_client(), session_id, kind)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
