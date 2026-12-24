#!/usr/bin/env python3
"""Antigravity: its message hook, and the reader of its conversation log.

The shared hooks hold every text and every rule on levels. This module turns what the client says into the shapes that
they know, and their text into the client's reply.

`main` answers `PreInvocation`, which the client runs before each model call, also in helpers and after each tool. It
adds text only in the root conversation, and only a part that is new for it: the level, a reminder that the capture hook
left, the notice about an old plugin and, for a self-hosted service (`--self-hosted`), the start context. The always-on
rule carries the activation text. `{}` adds nothing, and any failure ends with it.

`gained`, `claude_row`, `message`, `is_input` and `is_message` read the log, one JSON row per step. The client does not document
that format. A row of an unknown kind is skipped, so a changed format makes the readers find nothing.

`state_path`, `read_state` and `forget_old` keep what a hook knows of a conversation between two runs.

Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

#: The most of a log that one run reads. A turn is far smaller, and a longer gap only loses its oldest rows.
_MOST_BYTES = 8 * 1024 * 1024
_STATE_MAX_BYTES = 1024 * 1024

_MESSAGE = re.compile(
    r"\A[^\n]*\n\n<SYSTEM_MESSAGE>\n\[Message\] timestamp=\S+ sender=(\S+) priority=\S+ content=(.*)\n</SYSTEM_MESSAGE>\s*\Z",
    re.S,
)
_ENDED_TASK = re.compile(
    r'\ATask id "[^"\n]*/task-(\d+)" finished with result:\n(?:Duration: [^\n]*\n)?Command exited with code (-?\d+)\.'
)
_RESTARTED = "[Notice] All your subagents and background tasks have been stopped"
_RESULT_HEAD = re.compile(r"\ACreated At: [^\n]*\n(?:Completed At: [^\n]*\n)?")
#: `/compact` and its kind: the person tells the client something, not the agent.
_BARE_COMMAND = re.compile(r"\A\s*(?:<USER_REQUEST>\s*)?/\S+\s*(?:</USER_REQUEST>|\Z)")


# --- The log ---


def gained(path: object, at: int) -> tuple[list[dict], int, bool]:
    """The rows that the log gained behind byte `at`, the byte behind the last, and whether that is a new start.

    A log that is shorter than `at` was cleared or rewound: it is read from its start again. One that cannot be read
    gained nothing.
    """
    try:
        with open(str(path or ""), "rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            fresh = not 0 < at <= size
            at = max(0 if fresh else at, size - _MOST_BYTES)
            stream.seek(at)
            whole = stream.read(size - at).rpartition(b"\n")
    except OSError:
        return [], at, False
    rows = []
    for line in whole[0].split(b"\n"):
        try:
            row = json.loads(line)
        except ValueError:
            continue  # also the first line of a reading that began inside it
        if isinstance(row, dict):
            rows.append(row)
    return rows, at + len(whole[0]) + len(whole[1]), fresh


def _content(row: dict) -> str:
    return row["content"] if isinstance(row.get("content"), str) else ""


def is_input(row: dict) -> bool:
    """Whether the row is what a person typed: a message, or a bare command, which can start a turn too."""
    return (row.get("type"), row.get("source")) == ("USER_INPUT", "USER_EXPLICIT")


def is_message(row: dict) -> bool:
    """Whether the row is what a person wrote to the agent. A hook's own text has another source."""
    return is_input(row) and not _BARE_COMMAND.match(_content(row))


def message(row: dict) -> tuple[str, str] | None:
    """The sender and the text of a message that a helper, a command in the background or the client sent."""
    found = _MESSAGE.match(_content(row)) if row.get("type") == "SYSTEM_MESSAGE" else None
    return (found[1], found[2]) if found else None


def is_restart(row: dict) -> bool:
    """Whether the client says that it ended every helper and every command in the background."""
    sent = message(row)
    return sent is not None and sent[0] == "system" and sent[1].startswith(_RESTARTED)


def called(name: object, arguments: object) -> tuple[str, dict]:
    """A tool call under the name that the tool has when it is loaded eagerly, with that tool's own arguments."""
    arguments = arguments if isinstance(arguments, dict) else {}
    if name == "call_mcp_tool":
        inner = arguments.get("Arguments")
        name = f"mcp_{arguments.get('ServerName')}_{arguments.get('ToolName')}"
        arguments = inner if isinstance(inner, dict) else {}
    return str(name or ""), arguments


def claude_row(row: dict, conversation: str = "") -> dict | None:
    """One row of the log as a row of a Claude Code transcript, or None for one that says and does nothing.

    The result of a row's call number k is the row k places after it, so that place is the call's id. `conversation`
    goes before the id where the rows of several logs meet. A command that still runs has no result: its result is the
    message that it ended.
    """
    step, kind, blocks = row.get("step_index"), row.get("type"), []
    if not isinstance(step, int):
        return None
    role = "assistant" if kind == "PLANNER_RESPONSE" else "user"
    if role == "assistant":
        if text := _content(row):
            blocks.append({"type": "text", "text": text})
        calls = row.get("tool_calls")
        for place, call in enumerate(calls if isinstance(calls, list) else (), step + 1):
            name, arguments = called(call.get("name"), call.get("args")) if isinstance(call, dict) else ("", {})
            if name == "run_command":
                name, arguments = "Bash", {"command": arguments.get("CommandLine")}
            elif name == "write_file":
                name, arguments = "Write", {"file_path": arguments.get("Path")}
            blocks.append({"type": "tool_use", "id": f"{conversation}{place}", "name": name, "input": arguments})
    else:
        place, text, failed = step, _RESULT_HEAD.sub("", _content(row)), None
        if kind == "GENERIC" and row.get("status") == "DONE":
            failed = row.get("exit_code") not in (None, 0)
        elif kind == "GENERIC" and row.get("status") in ("ERROR", "INVALID", "CANCELED"):  # nosemgrep: ep-word-set -- the client's closed statuses of a call that did not succeed.
            failed = True
        elif ended := _ENDED_TASK.match((message(row) or ("", ""))[1]):
            place, text, failed = ended[1], message(row)[1], ended[2] != "0"
        if failed is not None:
            result = {"type": "tool_result", "tool_use_id": f"{conversation}{place}", "content": text}
            blocks.append({**result, "is_error": failed})
    if not blocks:
        return None
    return {"type": role, "timestamp": row.get("created_at"), "message": {"role": role, "content": blocks}}


# --- What a hook keeps about a conversation between two runs ---

_KEPT = re.compile(r"antigravity_(?:said|stop|files)_")


def state_path(home: Path, kind: str, conversation: str) -> Path:
    """`conversation` is digested, so that no two of them meet in one file."""
    digest = hashlib.sha256(conversation.encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return home / ".cache" / "exomem-nudge" / f"antigravity_{kind}_{digest}"


def _read(core, path: Path) -> dict:  # noqa: ANN001
    try:
        state = json.loads(core.read_nudge_file(path, _STATE_MAX_BYTES))
    except Exception:  # noqa: BLE001 - no state, or a damaged one, starts over
        return {}
    return state if isinstance(state, dict) else {}


def read_state(core, path: Path) -> dict:  # noqa: ANN001
    state = _read(core, path)
    return state if isinstance(state.get("at"), int) else {}


def forget_old(core, home: Path) -> None:  # noqa: ANN001
    """Delete what was kept of the conversations that no hook ran in for `RETENTION_NS`. Never raises."""
    with suppress(Exception), core._open_secure_directory(home / ".cache" / "exomem-nudge", create=False) as directory:
        core._require_trusted_directory(directory)
        for name in filter(_KEPT.match, core._list_directory(directory)):
            info = core._entry_stat(directory, name)
            if info is not None and time.time_ns() - info.st_mtime_ns > core.RETENTION_NS:
                core._unlink_at(directory, name)


# --- The notice about an old plugin ---

#: The plugin's own release stands beside the folder of its scripts.
_MANIFEST = Path(__file__).resolve().parents[1] / "plugin.json"
#: Releases are frequent, and most do not change the plugin.
_TOLD_EVERY = 7 * 24 * 60 * 60
CLOUD_INSTALL = "agy plugin install https://github.com/substrate-systems/evermatter/tree/v{release}/plugins/cloud/generated/antigravity"
_OWN_UPDATE = "evermatter install-hook --client antigravity"


def _release_path(home: Path) -> Path:
    return home / ".cache" / "exomem-nudge" / "antigravity_release"


def note_release(core, home: Path, reply: dict) -> None:  # noqa: ANN001
    """Keep the release that the server's instructions name. The message hook compares it and asks nobody."""
    server = reply.get("server")
    release = server.get("version") if isinstance(server, dict) else None
    held = _read(core, _release_path(home))
    if isinstance(release, str) and len(release) <= 40 and release != held.get("server"):
        core.write_nudge_file(_release_path(home), json.dumps({**held, "server": release}).encode())


def _old_plugin(retrieve, core, home: Path, self_hosted: bool) -> str:  # noqa: ANN001
    """The line that the plugin is older than the server, once in seven days whatever was released since."""
    held, now = _read(core, _release_path(home)), time.time()
    if not held.get("server") or 0 <= now - held.get("told", -_TOLD_EVERY) < _TOLD_EVERY:
        return ""
    own = json.loads(_MANIFEST.read_bytes())["version"]
    if not retrieve._is_older(own, held["server"]):
        return ""
    core.write_nudge_file(_release_path(home), json.dumps({**held, "told": now}).encode())
    update = _OWN_UPDATE if self_hosted else CLOUD_INSTALL.format(release=held["server"])
    return retrieve._STALE_LINE.format(stamped=own, running=held["server"], steps=f"`{update}`")


# --- The message hook ---


def _retrieve():  # noqa: ANN202
    path = Path(__file__).with_name("evermatter_retrieve_nudge.py")
    spec = importlib.util.spec_from_file_location("_evermatter_antigravity_retrieve", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _start_context(retrieve, asked: dict, started: float) -> list[str]:  # noqa: ANN001
    """The session context and the whole profile, asked side by side as Claude Code's two start hooks do."""
    profile: list[str] = []

    def deliver(text: str) -> bool:
        profile.append(text)
        return True

    worker = threading.Thread(target=retrieve._print_session_profile, args=(asked, started, deliver), daemon=True)
    worker.start()
    context = retrieve._session_start_context(asked)
    worker.join(max(0.0, started + retrieve.SESSION_START_BUDGET_SECONDS + 0.5 - time.monotonic()))
    return [text for text in (context, *profile) if text]


def _known_level(retrieve, core, home: Path) -> str | None:  # noqa: ANN001
    """The level, or None while neither the environment nor an answer in force says it: a person can have saved `off`."""
    from_env = retrieve._canonical_level(os.environ.get("EVERMATTER_PROMINENCE"))
    return from_env or (core.stored_hook_cadence(home, account=retrieve._account_level) and retrieve._prominence())


def _texts(argv: list[str]) -> list[str]:
    started = time.monotonic()
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--client", choices=("antigravity",), required=True)
    parser.add_argument("--activation-mode", choices=("mcp",), required=True)
    parser.add_argument("--hook-home")
    parser.add_argument("--account-level", action="store_true")
    parser.add_argument("--self-hosted", action="store_true")
    args = parser.parse_args(argv)
    retrieve = _retrieve()
    retrieve._account_level = args.account_level
    conflicts = retrieve._normalize_env_aliases()
    os.environ.update(EVERMATTER_HOOK_CLIENT=args.client, EVERMATTER_RETRIEVE_INJECT=args.activation_mode)
    if args.hook_home is not None:
        os.environ["EVERMATTER_HOOK_HOME"] = args.hook_home
    if conflicts:
        placement = retrieve._skips_turn(conflicts, home_decided=args.hook_home is not None)
        retrieve._log_conflict(conflicts, skipped=placement)
        if placement:  # never guess where data lives
            return []
    if os.environ.get("EVERMATTER_RETRIEVE_NUDGE_DISABLE"):
        return []
    data = json.loads(sys.stdin.read())
    root = data.get("rootConversationId")
    if not isinstance(root, str) or not root or data.get("conversationId") != root:
        return []

    core, home = retrieve._state_core(), retrieve._hook_home()
    path = state_path(home, "said", root)
    held = read_state(core, path)
    rows, at, fresh = gained(data.get("transcriptPath"), held.get("at", 0))
    if fresh:
        held = {}
        forget_old(core, home)
    if any(row.get("type") == "CHECKPOINT" for row in rows):  # what these hooks added earlier is gone
        core._clear_activation_token(home, args.client, root)
        held = {name: value for name, value in held.items() if name not in ("level", "start")}
    held["at"] = at
    messages = [row.get("step_index") for row in rows if is_message(row)]
    held["message"] = messages[-1] if messages else held.get("message")

    def keep() -> None:
        core.write_nudge_file(path, json.dumps(held).encode())

    prompt = {"prompt": data.get("lastUserInput"), "session_id": root, "cwd": data.get("cwd")}
    new = held["message"] != held.get("answered") and isinstance(prompt["prompt"], str) and (
        not _BARE_COMMAND.match(prompt["prompt"]) and retrieve._is_typed_prompt(prompt)
    )
    if new:
        held["answered"] = held["message"]
        keep()  # before the requests: when the client ends this hook for its time, the next call must not wait again

    context: list[str] = []
    if args.self_hosted and new and (held.get("start") or retrieve._prominence() == "off"):
        retrieve._refresh_saved_cadence(root, prompt, always=True)
    if args.self_hosted and not held.get("start") and retrieve._prominence() != "off":
        held["start"] = True
        keep()
        context = _start_context(retrieve, prompt, started)  # its reply brings the level too
        if retrieve._prominence() == "off":  # nothing was shown, so all of it is still due at another level
            context = []
            del held["start"]
            core._clear_activation_token(home, args.client, root)
    lines, level = [], _known_level(retrieve, core, home)
    if level and level != held.get("level"):
        held["level"] = level
        lines.append(retrieve.LEVEL_LINE.format(level=level))
    if new and retrieve._prominence() != "off":
        lines.append(retrieve._deferred_capture_reminder(prompt))
        if level:
            with suppress(Exception):  # the other parts do not wait for it
                lines.append(_old_plugin(retrieve, core, home, args.self_hosted))
    keep()
    return [text for text in ("\n\n".join(filter(None, lines)), *context) if text]


def main(argv: list[str] | None = None) -> int:
    try:
        steps = [{"systemMessage": {"systemMessage": text}} for text in _texts(argv or [])]
    except (Exception, SystemExit):  # noqa: BLE001 - a hook must never break the session
        steps = []
    print(json.dumps({"injectSteps": steps} if steps else {}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
