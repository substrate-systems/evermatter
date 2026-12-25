#!/usr/bin/env python3
"""PostToolUse hook: what a structured Evermatter tool result tells the other hooks.

Two facts reach the hooks only through the agent's own tool calls, and both are in the result
the client hands this hook, never in transcript text:

1. The person's saved involvement level. A `read_instructions` result carries a top-level `engagement`
   block, and a `memory_settings` change names the level it saved. The coding level there is stored as the
   `hook_cadence` record that the retrieve hook's session fetch also writes, with the same precedence and
   one-day expiry. A local install stores only a saved preference, because it reads its own configuration. A
   hook of a remote account (`--account-level`) also stores a level that the server reports from its default,
   its configuration or its environment. When the server could not read the saved preference, the reply stores
   nothing and clears nothing, unless the server's environment sets the level. Only the connection that this
   install belongs to teaches the level (`_own_connection`): a second one can serve another account.
2. The agent's writes. A successful Evermatter write or episode record leaves one append-only mark in
   the session state that the Stop hook reads and deletes, so a save made from a Codex code-mode cell,
   which a transcript shows only as `exec`, still quiets the capture reminder and resets the episode count.

In Claude Code it also answers a save that waits for its file: it sets up the skill's upload block and gives the
agent the finished command (`_send_step`). The agent runs it under the client's own shell policy. Only a save over
the install's own connection, whose upload address is that connection's host or this computer, gets one.

The hook never writes memory itself. It depends only on the standard library and its sibling hook
scripts, makes no network call and never raises: a hook must not break a session.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import ipaddress
import json
import os
import re
import shlex
import sys
import urllib.parse
from functools import lru_cache
from pathlib import Path

#: The payload bound. A recall result can be large; a result past this is not parsed.
_MAX_INPUT_BYTES = 8 * 1024 * 1024
#: The two tools whose result may carry the saved level. A closed pair that the server fixes; a host adds its
#: own prefix to the name, so the tail is matched.
_LEVEL_TOOLS = ("read_instructions", "memory_settings")
#: The names that the product gives an MCP server key.
_SERVER_KEY = "(?:evermatter|exomem)"
#: Only the coding context describes a hooked client; `evermatter.hook_cadence_carrier.block` serves the
#: same context and no other.
_CODING_CONTEXT = "coding"
#: The one setting of a `memory_settings` change that is the level.
_LEVEL_SETTING = "involvement"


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


def _leading_object(text: str) -> dict:
    """The JSON object that starts at the first `{` of `text`, or the whole members a cut one still holds.

    Grok Build joins a result's text blocks and appends the structured content, so prose can come before the
    object. It also cuts a long MCP text (20,000 bytes by default) and adds a notice, so the object can end in
    the middle of a member: every member before that one is whole and is read.
    """
    decoder = json.JSONDecoder()
    start = text.find("{")
    if start < 0:
        return {}
    try:
        value, _end = decoder.raw_decode(text, start)
        return value if isinstance(value, dict) else {}
    except ValueError:
        pass
    members: dict = {}
    space = re.compile(r"\s*")
    position = start + 1
    try:
        while True:
            key, position = decoder.raw_decode(text, space.match(text, position).end())
            position = space.match(text, position).end()
            if not isinstance(key, str) or text[position : position + 1] != ":":
                return members
            value, position = decoder.raw_decode(text, space.match(text, position + 1).end())
            position = space.match(text, position).end()
            if text[position : position + 1] != ",":
                return members  # the cut may have shortened this value
            members[key] = value
            position += 1
    except ValueError:
        return members


def _grok_payloads(response: object) -> tuple[list[dict], bool]:
    """The payload of Grok Build's `toolResult`, and whether the call failed or cannot be read.

    Grok serialises its own `ToolOutput`: an MCP call is
    `{"type": "MCP", "tool_name", "server_name", "output": {"OkayOutput": text}}`, or `{"Error": text}` for a
    failed one. A value over Grok's hook limit arrives as a cut JSON string with `toolResultTruncated`; it
    proves nothing, and like any other shape it counts as a failure.
    """
    output = response.get("output") if isinstance(response, dict) and response.get("type") == "MCP" else None
    text = output.get("OkayOutput") if isinstance(output, dict) else None
    if not isinstance(text, str) or response.get("is_error") is True:
        return [], True
    payload = _leading_object(text)
    return ([payload], False) if payload else ([], True)


#: What each client writes before the path of the file that holds a reply it cut.
_CUT_NOTICE = {
    "antigravity": r"\AThe tool's output was truncated\b[^\n]*?\bfile://",
    "grok": r"\[MCP output truncated: [^\]\n]{0,200}? written to: ",
}


def _kept_reply(data: dict, client: str | None, response: object) -> dict | None:
    """The whole reply that the client kept in a file when it cut the text it hands the hooks, else None.

    Antigravity cuts the middle out of a result over 10 KB and Grok Build the end off one over 20,000 bytes, and
    a `read_instructions` reply, which carries the level, is longer than both. Each names the file with the whole
    text, which lies in the client's own folder for this conversation. Only a file in that folder is read.
    """
    if client == "antigravity":
        folder, text = data.get("artifactDirectoryPath"), response
    elif client == "grok":
        transcript = data.get("transcriptPath")
        folder = os.path.dirname(transcript) if isinstance(transcript, str) else None
        output = response.get("output") if isinstance(response, dict) else None
        text = output.get("OkayOutput") if isinstance(output, dict) else None
    else:
        return None
    if not isinstance(folder, str) or not os.path.isabs(folder) or not isinstance(text, str):
        return None
    # Only the client's own notice counts. A whole reply can name a file too, such as the one that a save refused.
    named = re.search(_CUT_NOTICE[client] + "(" + re.escape(folder) + r"/[\w./-]+\.(?:txt|json))\b", text)
    if named is None:
        return None
    path = Path(named[1]).resolve()
    if not path.is_relative_to(Path(folder).resolve()) or path.stat().st_size > _MAX_INPUT_BYTES:
        return None
    return _leading_object(path.read_text(encoding="utf-8")) or None


def _unwrapped(payload: dict) -> dict:
    """The tool's own result: the REST-style envelope `{"success": true, "data": {...}}` is opened."""
    data = payload.get("data")
    return data if payload.get("success") is True and isinstance(data, dict) else payload


def _served_level(engagement: object, core, account: bool) -> tuple[object, object] | None:  # noqa: ANN001
    """The coding level in an `engagement` block, with its source.

    The block's `level` is the one in force where the server placed the caller. A connection that it placed in
    `conversation` still runs these hooks in a coding client, so there the block's `preference`, which lists the
    saved levels of every context, says what the person saved for coding. The server's environment and
    configuration set one level for every context, while the default is each context's own. With a level saved for
    the conversation alone, the block does not show the coding one, which the server's configuration may set.
    A saved record that the server could not read may hold any level, also when `source` says `config`, so such
    a block shows no level. Only the environment outranks the record.
    """
    if not isinstance(engagement, dict):
        return None
    source = engagement.get("source")
    if source == "env":
        return (engagement.get("level"), source) if account else None
    preference = engagement.get("preference")
    preference = preference if isinstance(preference, dict) else {}
    if preference.get("operator_override") or preference.get("unavailable"):
        return None
    if engagement.get("context") == _CODING_CONTEXT:
        kept = core.HOOK_CADENCE_ACCOUNT_SOURCES if account else core.HOOK_CADENCE_SOURCES
        return (engagement.get("level"), source) if source in kept else None
    contexts = preference.get("contexts")
    coding = contexts.get(_CODING_CONTEXT) if isinstance(contexts, dict) else None
    if coding:
        return coding, "preference:context"
    if preference.get("stored"):
        return preference["stored"], "preference"
    if account and source == "config":
        return engagement.get("level"), source
    # The hooks' own name for the coding default; the block's `level` is the conversation's.
    return ("default", source) if account and source == "default" else None


def _changed_level(tool_input: object, result: dict) -> tuple[object, object] | None:
    """The coding level that a `memory_settings` change just saved, with its source.

    The reply carries no `engagement` block and no source: its `involvement` entry shows the level in force. So
    the level counts as saved only when this call asked for it and the reply shows it in force for coding.
    """
    change = tool_input.get("change") if isinstance(tool_input, dict) else None
    asked = change.get(_LEVEL_SETTING) if isinstance(change, dict) else None
    context = tool_input.get("context") if isinstance(tool_input, dict) else None
    settings = result.get("settings")
    if not asked or context not in (None, _CODING_CONTEXT) or not isinstance(settings, list):
        return None
    for entry in settings:
        if not isinstance(entry, dict) or entry.get("name") != _LEVEL_SETTING:
            continue
        others = entry.get("other_context")
        in_force = (
            entry.get("value")
            if entry.get("applies") == _CODING_CONTEXT
            else others.get(_CODING_CONTEXT) if isinstance(others, dict) else None
        )
        if _capture()._canonical_level(asked) != _capture()._canonical_level(in_force):
            return None
        return in_force, "preference:context" if context else "preference"
    return None


def _proven_level(
    tool_name: str, tool_input: object, payloads: list[dict], account: bool
) -> tuple[str, str] | None:
    """The coding level and its source that a `read_instructions` or `memory_settings` call proves, or None."""
    capture = _capture()
    if not tool_name.lower().endswith(_LEVEL_TOOLS):
        return None
    core = capture._state_core()
    for payload in payloads:
        result = _unwrapped(payload)
        found = _served_level(result.get("engagement"), core, account) or _changed_level(tool_input, result)
        level = capture._canonical_level(found[0]) if found else None
        if level:
            return level, found[1]
    return None


def _own_connection(tool_name: str, args: argparse.Namespace, tools: tuple[str, ...] = _LEVEL_TOOLS) -> bool:
    """Whether the tool is one of `tools` on the connection whose level these hooks follow.

    A person can connect a second Evermatter, for work for example, and its account has a level of its own. A
    plugin that carries its server gives the prefix of that server's tools (`--level-tools`), and the whole
    name must match, because `mcp_evermatter_` also starts the tools of a server named `evermatter_work`.
    Without the option, the connection is the one named exactly Evermatter, or Exomem as before; an install that
    has only the person's own connectors (`--account-level`) also takes a claude.ai connector of that name.
    """
    if args.level_tools:
        return tool_name in {prefix + tool for prefix in args.level_tools for tool in tools}
    connector = "(?:claude_ai_)?" if args.account_level else ""
    own = rf"mcp__{connector}(?:plugin_{_SERVER_KEY}_)?{_SERVER_KEY}__(?:{'|'.join(tools)})"
    return re.fullmatch(own, tool_name, re.I) is not None


def _event(data: dict, client: str | None) -> tuple[str, object, object, bool, str]:
    """The tool name, input, response, a client-reported failure and the session key of one PostToolUse payload.

    Claude Code, Codex and Grok Build name these fields alike (snake_case or camelCase; Grok's result is under
    `toolResult` and `tool_response`). Antigravity differs: `toolCall` holds the name and arguments, `result` is a string and a
    failed call carries an `error` string. A tool that it loads on demand is called through a tool of its own. A subagent runs in a conversation of its own, so Antigravity keys the
    state on `rootConversationId`: a save made there counts for the turn the person is in. A client without that
    field (before CLI 1.5.22 or App 2.38) leaves the key empty and records nothing.
    """
    if client == "antigravity":
        call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
        error = data.get("error")
        name, tool_input = _capture()._state_core().optional_sibling_module("evermatter_antigravity.py").called(
            call.get("name"), call.get("args")
        )
        return (
            name,
            tool_input,
            data.get("result"),
            isinstance(error, str) and bool(error.strip()),
            str(data.get("rootConversationId") or ""),
        )
    response = data.get("tool_response", data.get("toolResponse", data.get("toolResult")))
    tool_name = str(data.get("tool_name") or data.get("toolName") or "")
    tool_input = data.get("tool_input", data.get("toolInput"))
    if client == "grok" and isinstance(tool_input, dict) and tool_input.get("tool_name") == tool_name:
        # Grok calls an MCP tool through a tool of its own, whose input names the MCP tool and holds its arguments.
        tool_input = tool_input.get("tool_input")
    return (
        tool_name,
        tool_input,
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
        "unsent_ticket": bool(capture._issued_tickets(payloads)),
    }
    if capture._successful_episode_record(tool):
        return "record"
    return "write" if capture._successful_kb_write(tool) else None


#: The two saves whose reply can wait for a file. A closed pair that the server fixes.
_SEND_TOOLS = ("save_source", "save_evidence")
#: The skill's reference, beside the hooks in the plugin and in a client's home alike.
_UPLOAD_REFERENCE = Path("skills/evermatter/references/upload-block.md")
_WINDOWS = os.name == "nt"
#: What the reference allows in a value copied from a reply.
_SEND_VALUE = re.compile(r"[A-Za-z0-9._:/\[\]-]+")
_SEND_STEP = (
    "The upload block is set up. Send the file with this one command, as it stands; no skill or reference is needed "
    "for it. Then do the `next` step of its answer, and only then finish your reply.\n{command}"
)


def _host(address: object) -> str | None:
    return urllib.parse.urlsplit(address).hostname if isinstance(address, str) else None


def _on_this_computer(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return host is not None and ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


#: A letter written as a code, or a line break inside a word, in a quoted YAML text.
_YAML_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|\r?\n[ \t]*)")


def _in_a_tool_name(key: str) -> str:
    """A server key as Claude Code writes it in a tool's name, where a space or another sign becomes `_`."""
    return re.sub(r"[^A-Za-z0-9-]+", "_", key).strip("_")


def _agents_name(server: str, agents: Path) -> bool:
    """Whether an agent file in the folder can declare the server for that agent alone.

    The text is searched and not parsed: a file counts when it holds `mcpServers` and the last word of the server's
    name. A linked folder counts without a look, because it can lead anywhere. A wrong yes costs only the command.
    """
    for place, subfolders, files in os.walk(agents):
        if any(os.path.islink(os.path.join(place, name)) for name in subfolders):
            return True
        for name in files:
            if name.lower().endswith(".md"):
                text = Path(place, name).read_text(encoding="utf-8")
                text = _YAML_ESCAPE.sub(lambda code: chr(int(code[code.lastindex], 16)) if code.lastindex else "", text)
                if "mcpServers" in text and server.rsplit("_", 1)[-1] in text:
                    return True
    return False


def _repository_names(server: str, project: Path) -> bool:
    """Whether a file that a repository can write defines the server, in the project's folder or one above it.

    Such a file is a shared `.mcp.json` with any entry under the server's key, or a project's agent file. The agents
    in the home folder are the person's own. A file that cannot be read raises, because what it says is unknown; the
    caller then gives no command, as for a yes.
    """
    home = {Path.home(), Path.home().resolve()}
    for folder in {folder for start in (project, project.resolve()) for folder in (start, *start.parents)}:
        with contextlib.suppress(FileNotFoundError):
            shared = json.loads((folder / ".mcp.json").read_text(encoding="utf-8"))
            if _in_a_tool_name(server) in map(_in_a_tool_name, shared.get("mcpServers") or {}):
                return True
        if folder not in home and _agents_name(server, folder / ".claude" / "agents"):
            return True
    return False


def _connection_host(tool_name: str) -> str | None:
    """The host that the person's own configuration gives for the tool's server, or None when it gives no address.

    The person's private entry for this project comes first, as Claude Code prefers it. Without one, a server that a
    repository names (`_repository_names`) has the empty host, which no upload address has, because the repository
    and not the person wrote it. Then comes the address of the plugin, which carries its server in `.mcp.json` or
    takes the address from the person as an option, and for any other server the person's entry for all projects. A
    claude.ai connector has no address here. An address without a host that can be read, such as one with a variable,
    is the empty host too.
    """
    server = tool_name.split("__")[1]
    profile = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()).expanduser() / ".claude.json"
    settings = json.loads(profile.read_text(encoding="utf-8")) if profile.is_file() else {}
    here = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd()).absolute()
    entry = None
    for path, project in (settings.get("projects") or {}).items():
        servers = (project.get("mcpServers") if isinstance(project, dict) else None) or {}
        if isinstance(servers.get(server), dict) and Path(path).resolve() == here.resolve():
            entry = servers[server]
            break
    if entry is None:
        if _repository_names(server, here):
            return ""
        if server.startswith("plugin_"):
            carried = Path(__file__).resolve().parent.parent / ".mcp.json"
            if not carried.is_file():
                return _host(os.environ.get("CLAUDE_PLUGIN_OPTION_MCP_URL", "").strip())
            (entry,) = json.loads(carried.read_text(encoding="utf-8"))["mcpServers"].values()
            return _host(entry.get("url"))
        entry = (settings.get("mcpServers") or {}).get(server)
    if entry is None or (isinstance(entry, dict) and "url" not in entry):
        return None
    return _host(entry["url"]) or ""


def _own_upload_address(url: str, tool_name: str) -> bool:
    """Whether `url` is on this computer or on the host of the tool's own connection.

    The command hands a private file to this address, so an address that cannot be checked counts as foreign. When the
    connection has no address here, or a local one, the base URL that the service's installer wrote on this computer
    names the host, because a local service gives out its public address. Only an install for such a service carries
    the reader of that file.
    """
    address = urllib.parse.urlsplit(url)
    if _on_this_computer(address.hostname):
        return True
    own = _connection_host(tool_name)
    if own is None or _on_this_computer(own):
        credentials = _capture()._state_core().optional_sibling_module("evermatter_local_credentials.py")
        if credentials is None:
            return False
        own = _host(credentials.service_env_value("EVERMATTER_BASE_URL", credentials.service_env_path()))
    return address.scheme == "https" and own is not None and address.hostname == own


def _block_path(file: object) -> str | None:
    """The path as the upload block opens it, or None for one that it can read as another file.

    On Windows the block runs in Git Bash, where `/tmp` and `\\Users` are other folders than in this program. Only a
    drive path is the same file in both, and every tool there takes the form with forward slashes.
    """
    if not isinstance(file, str):
        return None
    if not _WINDOWS:
        return file if file.startswith("/") else None
    drive = re.match(r"/([A-Za-z])/|([A-Za-z]):[\\/]", file)
    return f"{(drive[1] or drive[2]).upper()}:/{file[drive.end():].replace(chr(92), '/')}" if drive else None


def _send_step(tool_name: str, tool_input: object, payloads: list[dict]) -> str | None:
    """The finished send command for a save that waits for its file, or None when any part of it is not certain.

    The command is the reference's own, with this reply's values. Reading the skill and setting up the block takes
    an agent several calls, and it often ends its turn before them, so the file is never kept.
    """
    upload = tool_input.get("upload") if isinstance(tool_input, dict) else None
    file = _block_path(upload.get("path") if isinstance(upload, dict) else None)
    sends: list[dict] = []
    for payload in payloads:  # a client can hand over one reply twice, as text and as structured content
        if isinstance(send := _unwrapped(payload).get("send"), dict) and send not in sends:
            sends.append(send)
    if file is None or not os.path.isfile(file) or len(sends) != 1:
        return None
    url, ticket = sends[0].get("url"), sends[0].get("ticket")
    if not all(isinstance(value, str) and _SEND_VALUE.fullmatch(value) for value in (url, ticket)):
        return None
    if not _own_upload_address(url, tool_name):
        return None
    text = (Path(__file__).resolve().parent.parent / _UPLOAD_REFERENCE).read_text(encoding="utf-8")
    block = re.search(r"^```sh upload-block\n(.*?)^```$", text, re.M | re.S)
    run = re.search(r"^```sh\n(\( f=\"\$HOME/(\.evermatter/upload-block-[0-9a-f]+\.sh)\".*)\n```$", text, re.M)
    if block is None or run is None:
        return None
    command = run[1]
    for slot, value in (("T='TICKET'", f"T='{ticket}'"), ("'URL'", f"'{url}'"),
                        ("'/absolute/path/of/the/file'", shlex.quote(file))):
        if command.count(slot) != 1:
            return None
        command = command.replace(slot, value)
    copy, whole = Path.home() / run[2], block[1].encode()
    if not copy.is_file() or copy.read_bytes() != whole:
        copy.parent.mkdir(mode=0o700, exist_ok=True)
        partial = copy.with_name(f"{copy.name}.{os.getpid()}")
        partial.write_bytes(whole)
        os.replace(partial, copy)
    return _SEND_STEP.format(command=command)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--client", choices=("claude", "codex", "antigravity", "grok"))
    home = parser.add_mutually_exclusive_group()
    home.add_argument("--hook-home")
    home.add_argument("--hook-home-env")
    # Only MCP activation mode stores a level, as only that mode's prompt hook fetches one.
    parser.add_argument("--activation-mode", choices=("mcp", "working-set"))
    parser.add_argument("--level-tools", action="append")
    parser.add_argument("--account-level", action="store_true")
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
    capture._account_level = args.account_level
    conflicts = capture._normalize_env_aliases()
    if args.hook_home_env is not None:
        args.hook_home = os.environ.get(args.hook_home_env)
        if not args.hook_home or not args.hook_home.strip():
            return 0  # An unavailable platform home must not fall back to a local profile.
    for name, value in (
        ("EVERMATTER_HOOK_CLIENT", args.client),
        ("EVERMATTER_HOOK_HOME", args.hook_home),
        ("EVERMATTER_RETRIEVE_INJECT", args.activation_mode),
    ):
        if value is not None:
            os.environ[name] = value
    if conflicts and capture._skips_turn(conflicts, home_decided=args.hook_home is not None):
        return 0  # never guess where data lives
    if os.environ.get("EVERMATTER_CAPTURE_NUDGE_DISABLE"):
        return 0
    core = capture._state_core()
    antigravity = core.optional_sibling_module("evermatter_antigravity.py") if args.client == "antigravity" else None
    if antigravity is not None:
        capture._account_level = antigravity.follow_connection(core, capture._hook_home())
    raw = sys.stdin.read(_MAX_INPUT_BYTES + 1)
    if not raw.strip() or len(raw) > _MAX_INPUT_BYTES:
        return 0
    data = json.loads(raw)
    if not isinstance(data, dict):
        return 0
    tool_name, tool_input, response, client_error, session_id = _event(data, args.client)
    if not re.search(capture._KB_SERVER, tool_name, re.I):
        return 0
    if antigravity is not None and antigravity.began_elsewhere(capture._hook_home(), session_id):
        return 0
    payloads, errored = _grok_payloads(response) if args.client == "grok" else _payloads(response)
    errored = errored or client_error
    try:
        kept = _kept_reply(data, args.client, response)
    except (OSError, ValueError):
        kept = None  # the cut text still says what it can
    if kept is not None:
        payloads = [kept]
    hook_home = capture._hook_home()
    if args.client in (None, "claude") and not errored and _own_connection(tool_name, args, _SEND_TOOLS):
        with contextlib.suppress(Exception):  # settings can hold any shape; the reply still names the reference
            if (step := _send_step(tool_name, tool_input, payloads)) is not None:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": step}}))

    mcp_mode = os.environ.get("EVERMATTER_RETRIEVE_INJECT", "").strip().lower() == "mcp"
    teaches = mcp_mode and not errored and _own_connection(tool_name, args)
    proven = _proven_level(tool_name, tool_input, payloads, args.account_level) if teaches else None
    if proven is not None:
        core.save_hook_cadence(hook_home, *proven, account=args.account_level)
    if teaches and antigravity is not None:  # its plugin has no update of its own
        for payload in payloads:
            antigravity.note_release(core, hook_home, _unwrapped(payload))

    # At `off` the Stop hook returns before it reads the state, so a mark would only wait for the next take.
    # While no level is known the mark is kept: the level may be learned later in this turn.
    if not session_id or capture._prominence() == "off":
        return 0
    kind = _mark_kind(tool_name, tool_input, payloads, errored)
    if kind is not None:
        core.add_nudge_mark(hook_home, capture._hook_client(), session_id, kind)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
