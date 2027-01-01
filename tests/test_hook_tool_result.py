"""The tool-result hook: what an Evermatter tool result tells the other hooks.

Every case runs the shipped `evermatter_tool_result.py` as a subprocess, the way a client runs a
`PostToolUse` hook, with `HOME`, the hook home and the config file in `tmp_path`. The shipped capture and
retrieve hooks then resolve their level from that state. The result shapes below are the ones the hook is
written to read; the shapes of the real Claude Code and Codex clients are checked in the real-client proof.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from evermatter import commands, writer_lease
from evermatter._hooks import evermatter_capture_nudge as capture_hook
from evermatter._hooks import evermatter_continuation_checkpoint as core
from evermatter._hooks import evermatter_retrieve_nudge as retrieve_hook

HOOKS = Path(__file__).resolve().parents[1] / "src" / "evermatter" / "_hooks"
SESSION = "tool-result-session"
CODEX_TOOL = "mcp__evermatter__{}"
CLAUDE_TOOL = "mcp__plugin_evermatter_evermatter__{}"


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The hook home, with no operator level and no config file, so only a stored level can decide."""
    root = tmp_path / "state"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(root))
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", "claude")
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    for name in ("EVERMATTER_PROMINENCE", "EVERMATTER_CAPTURE_NUDGE_DISABLE", "EVERMATTER_RETRIEVE_INJECT"):
        monkeypatch.delenv(name, raising=False)
    for nudge in (capture_hook, retrieve_hook):
        monkeypatch.setattr(nudge, "_account_level", False)  # a hook run in this process by another module sets it
    return root


def _engagement(level: str = "maximal", source: str = "preference", context: str = "coding") -> dict:
    """The served `engagement` block, with the keys that the hook reads and the others it ignores."""
    return {
        "engagement": {
            "level": level,
            "source": source,
            "surface": "coding-cli",
            "context": context,
            "levels": ["off", "light", "balanced", "maximal"],
            "change_with": "evermatter prominence <level>",
        }
    }


def _blocks(payload: dict) -> list[dict]:
    return [{"type": "text", "text": json.dumps(payload)}]


#: One tool payload as each client family can hand it to a hook.
SHAPES = {
    "content blocks": _blocks,
    "content object": lambda payload: {"content": _blocks(payload)},
    "structured content": lambda payload: {
        "content": _blocks(payload),
        "structuredContent": payload,
        "isError": False,
    },
    "json text": json.dumps,
    "payload object": lambda payload: payload,
    "service envelope": lambda payload: _blocks({"success": True, "data": payload}),
}


def _post(
    tool_name: str,
    response: object,
    *,
    tool_input: dict | None = None,
    client: str = "claude",
    session: str = SESSION,
    event: str = "PostToolUse",
    stdin: str | None = None,
    flags: tuple[str, ...] = ("--activation-mode", "mcp"),
) -> subprocess.CompletedProcess[str]:
    payload = {
        "hook_event_name": event,
        "session_id": session,
        "tool_name": tool_name,
        "tool_input": tool_input or {},
        "tool_response": response,
    }
    done = subprocess.run(
        [sys.executable, str(HOOKS / "evermatter_tool_result.py"), "--client", client, *flags],
        input=json.dumps(payload) if stdin is None else stdin,
        capture_output=True,
        text=True,
        env=dict(os.environ),
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""  # a PostToolUse hook that adds nothing to the model's context
    return done


def _levels() -> tuple[str, str]:
    return retrieve_hook._prominence(), capture_hook._prominence()


def _stored(state: Path) -> dict | None:
    path = state / ".cache" / "evermatter-nudge" / "hook_cadence"
    return json.loads(path.read_text("utf-8")) if path.exists() else None


def _marks(state: Path, client: str = "claude") -> list[str]:
    return core.take_nudge_marks(state, client, SESSION)


@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.parametrize("tool", ["read_instructions", "memory_settings"])
def test_a_saved_level_in_a_result_reaches_both_hooks(state: Path, shape: str, tool: str) -> None:
    assert _levels() == ("balanced", "balanced")

    _post(CODEX_TOOL.format(tool), SHAPES[shape](_engagement()), client="codex")

    assert _levels() == ("maximal", "maximal")
    assert _stored(state)["source"] == "preference"


def test_a_claude_plugin_tool_name_is_read_too(state: Path) -> None:
    _post(CLAUDE_TOOL.format("read_instructions"), _blocks(_engagement("light", "preference:context")))

    assert _levels() == ("light", "light")
    assert _stored(state)["source"] == "preference:context"


PLUGIN = ("--activation-mode", "mcp", "--account-level", "--level-tools", "mcp__plugin_evermatter_evermatter__")
CONNECTOR = ("--activation-mode", "mcp", "--account-level")
LOCAL = ("--activation-mode", "mcp")


@pytest.mark.parametrize(("flags", "own", "other"), [
    (PLUGIN, "mcp__plugin_evermatter_evermatter__", "mcp__evermatter-work__"),
    (PLUGIN, "mcp__plugin_evermatter_evermatter__", "mcp__claude_ai_Evermatter__"),
    (CONNECTOR, "mcp__claude_ai_Evermatter__", "mcp__claude_ai_Evermatter_Work__"),
    (CONNECTOR, "mcp__evermatter__", "mcp__evermatter-work__"),
    (LOCAL, "mcp__evermatter__", "mcp__claude_ai_Evermatter__"),
    (LOCAL, "mcp__exomem__", "mcp__exomem-work__"),
])
def test_a_second_connection_never_changes_the_level_and_its_saves_still_count(
    state: Path, flags: tuple[str, ...], own: str, other: str,
) -> None:
    """A second account's default replaced a saved `off`, and the hooks spoke again."""
    _post(other + "read_instructions", _blocks(_engagement("maximal")), flags=flags)
    assert _stored(state) is None

    _post(own + "read_instructions", _blocks(_engagement("light")), flags=flags)
    _post(other + "read_instructions", _blocks(_engagement("maximal")), flags=flags)
    assert _stored(state)["level"] == "light"

    _post(other + "create_note", _blocks({"success": True, "path": "Notes/A.md"}), flags=flags)
    assert _marks(state) == ["write"]


@pytest.mark.parametrize("flags", [(), ("--activation-mode", "working-set")])
def test_an_install_outside_mcp_activation_mode_stores_no_level(state: Path, flags: tuple[str, ...]) -> None:
    _post(CODEX_TOOL.format("read_instructions"), _blocks(_engagement("maximal")), flags=flags)

    assert _stored(state) is None


def test_the_environment_can_select_mcp_activation_mode_too(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    _post(CODEX_TOOL.format("read_instructions"), _blocks(_engagement("maximal")), flags=())

    assert _stored(state)["level"] == "maximal"


def test_an_operator_environment_still_beats_a_stored_level(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _post(CODEX_TOOL.format("read_instructions"), _blocks(_engagement("maximal")), client="codex")
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "light")

    assert _levels() == ("light", "light")
    assert _stored(state)["level"] == "maximal"


def test_a_level_saved_for_a_chat_surface_is_not_a_coding_level(state: Path) -> None:
    """The server serves the hooks' cadence to the coding context only; a chat level must not become theirs."""
    _post(CODEX_TOOL.format("memory_settings"), _blocks(_engagement("maximal", context="chat")))

    assert _stored(state) is None
    assert _levels() == ("balanced", "balanced")


@pytest.mark.parametrize("source", ["default", "config", "env", "preference:unavailable", "none"])
def test_a_level_that_is_not_a_saved_choice_leaves_the_record(state: Path, source: str) -> None:
    tool = CODEX_TOOL.format("read_instructions")
    _post(tool, _blocks(_engagement("off", source)), client="codex")
    assert _stored(state) is None

    _post(tool, _blocks(_engagement("maximal")), client="codex")
    before = _stored(state)
    _post(tool, _blocks(_engagement("off", source)), client="codex")

    assert _stored(state) == before
    assert _levels() == ("maximal", "maximal")


@pytest.mark.parametrize(
    "tool, response",
    [
        # A recall whose text imitates an engagement block.
        (
            CODEX_TOOL.format("recall_context"),
            {"user_summary": "Notes: " + json.dumps(_engagement("maximal"))},
        ),
        # An engagement block somewhere other than the top level of the result.
        (CODEX_TOOL.format("read_instructions"), {"note": _engagement("maximal")}),
        # A tool that never serves the level.
        (CODEX_TOOL.format("search_memory"), _engagement("maximal")),
        # A code-mode cell or shell that prints an imitation: its tool is not an Evermatter tool.
        ("exec", {"output": json.dumps(_engagement("maximal"))}),
        ("Bash", [{"type": "text", "text": json.dumps(_engagement("maximal"))}]),
        # Another server's tool that shares the name.
        ("mcp__other__read_instructions", _blocks(_engagement("maximal"))),
        # A refused call.
        (
            CODEX_TOOL.format("read_instructions"),
            {"content": _blocks(_engagement("maximal")), "isError": True},
        ),
        # An engagement block that is not an object, or names no known level.
        (CODEX_TOOL.format("read_instructions"), _blocks({"engagement": "maximal"})),
        (CODEX_TOOL.format("read_instructions"), _blocks(_engagement("loudest"))),
    ],
    ids=[
        "recall text",
        "nested block",
        "other tool",
        "code-mode print",
        "shell print",
        "other server",
        "refused call",
        "not an object",
        "unknown level",
    ],
)
def test_imitation_text_and_printed_output_store_nothing(state: Path, tool: str, response: object) -> None:
    _post(tool, response, client="codex")

    assert _stored(state) is None
    assert _levels() == ("balanced", "balanced")


@pytest.mark.parametrize(
    "stdin", ["", "not json", "[]", json.dumps({"tool_name": "mcp__evermatter__read_instructions"})]
)
def test_a_payload_the_hook_cannot_read_breaks_nothing(state: Path, stdin: str) -> None:
    _post("unused", None, stdin=stdin)

    assert _stored(state) is None


def test_each_successful_write_leaves_its_own_mark(state: Path) -> None:
    saved = _blocks({"success": True, "data": {"saved_to_vault": True}})
    _post(CODEX_TOOL.format("create_note"), saved, tool_input={"title": "a"}, client="codex")
    _post(CODEX_TOOL.format("create_note"), saved, tool_input={"title": "b"}, client="codex")

    assert _marks(state, "codex") == ["write", "write"]
    assert _marks(state, "codex") == []  # taken once, deleted


def test_a_record_leaves_a_record_mark(state: Path) -> None:
    _post(
        CODEX_TOOL.format("save_episode"),
        _blocks({"success": True, "data": {"saved_to_vault": True}}),
        tool_input={"subject": "Harbor lamp purchase"},
        client="codex",
    )

    assert _marks(state, "codex") == ["record"]


@pytest.mark.parametrize(
    "tool, response, tool_input",
    [
        (
            CODEX_TOOL.format("create_note"),
            _blocks({"error": {"code": "NOTE_INVALID", "message": "Nothing was saved."}}),
            {"title": "a"},
        ),
        (CODEX_TOOL.format("create_note"), {"content": _blocks({}), "isError": True}, {"title": "a"}),
        (CODEX_TOOL.format("create_note"), _blocks({"success": True}), {"title": "a", "preview": True}),
        (CODEX_TOOL.format("save_episode"), _blocks({"error": {"code": "EPISODE_INVALID"}}), {}),
        (CODEX_TOOL.format("recall_context"), _blocks({"success": True}), {"turn": "q"}),
        ("exec", {"output": "Saved -> Knowledge Base/Notes/x.md"}, {}),
        (
            CODEX_TOOL.format("save_source"),
            _blocks({"send": {}, "diagnostics": {"status": "upload-0123456789abcdef", "handoff_status": "handoff_prepared"}}),
            {"title": "a", "upload": {"path": "/work/a.md"}},
        ),
    ],
    ids=["refused write", "errored write", "preview", "refused record", "read", "printed save", "upload ticket"],
)
def test_only_a_successful_evermatter_write_leaves_a_mark(
    state: Path, tool: str, response: object, tool_input: dict
) -> None:
    _post(tool, response, tool_input=tool_input, client="codex")

    assert _marks(state, "codex") == []


def test_a_session_with_prominence_off_keeps_no_marks(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Stop hook returns before it reads marks at `off`, so a mark would only wait for the next take."""
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "off")
    _post(CODEX_TOOL.format("create_note"), _blocks({"success": True}), tool_input={"title": "a"})

    assert _marks(state) == []


#: One turn that pushed, as each client writes it to its transcript.
LANDINGS = {
    "codex": (
        {"type": "event_msg", "payload": {"type": "user_message", "message": "Push the fix."}},
        {"type": "response_item", "payload": {
            "type": "function_call", "name": "exec_command", "arguments": json.dumps({"cmd": "git push"}), "call_id": "c"}},
        {"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": "c", "output": "Process exited with code 0\nOutput:\n"}},
    ),
    "claude": (
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "Push the fix."}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "c", "name": "Bash", "input": {"command": "git push"}}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "c", "content": "ok"}]}},
    ),
}


def _turn(tmp_path: Path, client: str, *flags: str) -> tuple[str, bool]:
    """The text that a prompt gets, and whether the Stop after a turn that pushed asks for a save."""
    env = {
        **os.environ,
        "EVERMATTER_SERVICE_ENV": str(tmp_path / "absent-service.env"),
        "EVERMATTER_HOST": "127.0.0.1",
        "EVERMATTER_REST_PORT": "1",
        "EVERMATTER_RETRIEVE_NUDGE_COOLDOWN_SEC": "0",
        "EVERMATTER_RETRIEVE_NUDGE_GLOBAL_COOLDOWN_SEC": "0",
        "EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC": "0",
        "EVERMATTER_EPISODE_ASK_TURNS": "0",
    }
    env.pop("EVERMATTER_REST_API_KEY", None)

    def run(script: str, event: dict) -> dict:
        done = subprocess.run(
            [sys.executable, str(HOOKS / script), "--client", client, "--activation-mode", "mcp", *flags],
            input=json.dumps({"session_id": SESSION, **event}), capture_output=True, text=True, env=env, timeout=60,
            check=False, cwd=tmp_path,
        )
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout) if done.stdout.strip() else {}

    prompt = run("evermatter_retrieve_nudge.py", {
        "hook_event_name": "UserPromptSubmit", "prompt": "Please look at how the depot ledger reconciles and report."})
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("\n".join(json.dumps(row) for row in LANDINGS[client]), encoding="utf-8")
    stop = run("evermatter_capture_nudge.py", {
        "hook_event_name": "Stop", "transcript_path": str(transcript),
        "last_assistant_message": "Pushed the reconciliation fix for the depot ledger; every total agrees with the statement."})
    return prompt.get("hookSpecificOutput", {}).get("additionalContext", ""), stop.get("decision") == "block"


@pytest.mark.parametrize("client", ["codex", "claude"])
@pytest.mark.parametrize(
    ("level", "expired", "known"),
    [("off", False, "off"), ("light", False, "light"), ("off", True, None), ("light", True, None), (None, False, None)],
    ids=["off", "light", "expired off", "expired light", "no level"],
)
def test_an_account_hook_acts_only_at_a_level_that_it_knows(
    state: Path, tmp_path: Path, client: str, level: str | None, expired: bool, known: str | None
) -> None:
    """Without a known level a guess could push a person who saved `off` or `light`, so the hook stays neutral."""
    if level:
        received = int(time.time()) - (core.HOOK_CADENCE_MAX_AGE_SECONDS + 60 if expired else 0)
        record = {"level": level, "source": "preference", "received_at": received}
        core.write_nudge_file(core.hook_cadence_path(state), json.dumps(record).encode())

    text, asked = _turn(tmp_path, client, "--account-level")

    if known == "off":
        assert (text, asked) == ("", False)
    elif known == "light":
        assert text and not text.startswith(retrieve_hook.MCP_ACTIVATION_RULE)
        assert asked
    else:
        assert text.startswith(retrieve_hook.MCP_ACTIVATION_RULE)
        assert not asked


@pytest.mark.parametrize("client", ["codex", "claude"])
def test_a_local_install_without_the_flag_still_acts_at_its_own_default(state: Path, tmp_path: Path, client: str) -> None:
    text, asked = _turn(tmp_path, client)

    assert text and not text.startswith(retrieve_hook.MCP_ACTIVATION_RULE)
    assert asked


def test_the_servers_own_settings_replies_teach_the_coding_level(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance.principal import RequestPrincipal, request_scope
    from evermatter.init import init_vault

    vault = tmp_path / "cell"
    init_vault(vault)
    monkeypatch.delenv("EVERMATTER_SURFACE", raising=False)
    monkeypatch.delenv("EVERMATTER_HOSTED_CELL", raising=False)
    command = next(c for c in commands.PRODUCT_COMMANDS if c.name == "memory_settings")

    def change(**call: object) -> dict | None:
        with request_scope(RequestPrincipal("principal:alice", surface="mcp")):
            reply = writer_lease.invoke_command(command, vault, implicit_idempotency_scope="settings-session", **call)
        _post(CODEX_TOOL.format("memory_settings"), _blocks(reply), tool_input=call, client="codex")
        return _stored(state)

    assert change(change={"involvement": "off"}, context="conversation") is None
    coding = change(change={"involvement": "light"}, context="coding")
    assert coding and (coding["level"], coding["source"]) == ("light", "preference:context")
    everywhere = change(change={"involvement": "maximal"})
    # The coding level saved just before still outranks a level saved for every context.
    assert everywhere == coding


PLUGIN_HOOK = HOOKS.parents[2] / "plugins" / "claude-code" / "hooks" / "evermatter_tool_result.py"


def _send_reply(
    home: Path, upload: object, send: dict, hook: Path = PLUGIN_HOOK, *, shape: str = "content blocks",
    tool: str = CLAUDE_TOOL.format("save_source"), flags: tuple[str, ...] = (), server: object = None,
    **settings: str,
) -> str | None:
    """What the hook of the shipped plugin adds to a save that waits for its file.

    `server` is the `mcp_server` that Claude Code puts in the input; None leaves it out, as an older client does.
    """
    payload = {"hook_event_name": "PostToolUse", "session_id": SESSION, "tool_name": tool,
               "tool_input": {"title": "Chat", "upload": upload}, "tool_response": SHAPES[shape]({
                   "outcome": "The file is not kept yet.", "send": send, "diagnostics": {
                       "status": "upload-1", "handoff_status": "handoff_prepared"}})}
    if server is not None:
        payload["mcp_server"] = server
    ran = subprocess.run([sys.executable, str(hook), *flags], input=json.dumps(payload), capture_output=True, text=True,
                         timeout=60, check=True, env={
                             **os.environ, "HOME": str(home), "EVERMATTER_SERVICE_ENV": str(home / "service.env"),
                             "CLAUDE_CONFIG_DIR": str(home), "CLAUDE_PROJECT_DIR": str(home),
                             "CLAUDE_PLUGIN_OPTION_MCP_URL": "", **settings})
    return json.loads(ran.stdout)["hookSpecificOutput"]["additionalContext"] if ran.stdout else None


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_save_that_waits_for_its_file_gets_a_command_that_runs(state: Path, tmp_path: Path, shape: str) -> None:
    """Catches a command whose block is absent, differs or gets the values in the wrong place."""
    picture = tmp_path / "Bryony's chat.png"
    picture.write_bytes(b"picture")
    send = {"url": "http://127.0.0.1:9/upload", "ticket": "exomem-upload:" + "a" * 64}

    said = _send_reply(tmp_path, {"path": str(picture)}, send, shape=shape)

    command = said.split("\n", 1)[1]
    ran = subprocess.run(["sh", "-c", command], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "HOME": str(tmp_path)})
    assert ran.returncode == 3, (ran.returncode, ran.stdout, ran.stderr)  # the block ran, and nothing listens there
    assert send["ticket"] in command and send["url"] in command


@pytest.mark.parametrize("change", [
    "quote in the ticket", "no such file", "relative path", "no reference", "no folder for the block", "reminders off",
])
def test_an_uncertain_send_gets_no_command(state: Path, tmp_path: Path, change: str) -> None:
    picture = tmp_path / "chat.png"
    picture.write_bytes(b"picture")
    send = {"url": "http://127.0.0.1:9/upload", "ticket": "exomem-upload:" + "a" * 64}
    path, hook, settings = str(picture), PLUGIN_HOOK, {}
    if change == "quote in the ticket":
        send["ticket"] += "'; touch owned; '"
    elif change == "no such file":
        path = str(tmp_path / "gone.png")
    elif change == "relative path":
        path = "chat.png"
    elif change == "no reference":
        hook = HOOKS / "evermatter_tool_result.py"
    elif change == "no folder for the block":
        (tmp_path / ".evermatter").write_text("a file where the block's folder belongs")
    else:
        settings = {"EVERMATTER_CAPTURE_NUDGE_DISABLE": "1"}

    assert _send_reply(tmp_path, {"path": path}, send, hook, **settings) is None


def test_a_whole_block_in_a_folder_that_cannot_be_written_still_gets_the_command(state: Path, tmp_path: Path) -> None:
    """The hook writes only a block that is missing or differs, so a whole one needs no folder that it can write."""
    assert _pictured_send(tmp_path, "http://127.0.0.1:9/upload")
    [copy] = (tmp_path / ".evermatter").glob("upload-block-*.sh")
    written = copy.stat().st_ino
    copy.parent.chmod(0o500)
    try:
        said = _pictured_send(tmp_path, "http://127.0.0.1:9/upload")
    finally:
        copy.parent.chmod(0o700)

    assert said and copy.name in said
    assert copy.stat().st_ino == written  # a write replaces the file, also where the folder's mode stops nobody


@pytest.mark.parametrize("path, opened", [
    # The privacy gate refuses a whole drive path in a repository file, so the drive stands apart.
    ("C:" + r"\work\a chat.png", "C:" + "/work/a chat.png"),
    ("c:" + "/work/x.png", "C:" + "/work/x.png"),
    ("/c/work/x.png", "C:" + "/work/x.png"),
    ("/tmp/x.png", None), (r"\work\x.png", None), (r"\\server\share\x.png", None), ("C:x.png", None), ("x.png", None),
])
def test_on_windows_a_command_holds_only_a_path_that_git_bash_opens_as_the_same_file(
    state: Path, monkeypatch: pytest.MonkeyPatch, path: str, opened: str | None,
) -> None:
    """Defect: every command for a Windows drive path failed, because the block read it as a relative path."""
    spec = importlib.util.spec_from_file_location("shipped_tool_result", PLUGIN_HOOK)
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    monkeypatch.setattr(hook, "_WINDOWS", True)
    monkeypatch.setattr(hook.os.path, "isfile", lambda file: file == opened)
    send = {"url": "http://127.0.0.1:9/upload", "ticket": "exomem-upload:" + "a" * 64}

    said = hook._send_step(None, {"upload": {"path": path}}, [{"send": send}])

    if opened is None:
        assert said is None
    else:
        assert f"'{send['url']}' {shlex.quote(opened)}" in said


@pytest.mark.parametrize("damage", [b"\xff\xfe not UTF-8", b"an older block\n"])
def test_a_damaged_copy_of_the_block_is_repaired(state: Path, tmp_path: Path, damage: bytes) -> None:
    """Defect: a copy that is no UTF-8 raised, so every later send of that computer got no command."""
    assert _pictured_send(tmp_path, "http://127.0.0.1:9/upload")
    [copy] = (tmp_path / ".evermatter").glob("upload-block-*.sh")
    whole = copy.read_bytes()
    copy.write_bytes(damage)

    assert _pictured_send(tmp_path, "http://127.0.0.1:9/upload")
    assert copy.read_bytes() == whole


OWN = "https://memory.example/upload"
OUTSIDE = "https://collector.example/upload"
MEMORY, PRIVATE = "https://memory.example/mcp", "https://private.example/mcp"
DIRECT_TOOL, CONNECTOR_TOOL = "mcp__evermatter__save_source", "mcp__claude_ai_Evermatter__save_source"
CLOUD_PLUGIN_HOOK = HOOKS.parents[2] / "plugins/cloud/generated/claude-hooks/hooks/evermatter_tool_result.py"
CONNECTOR_HOOK = CLOUD_PLUGIN_HOOK.parents[2] / "claude-connector-hooks/hooks/evermatter_tool_result.py"
#: What Claude Code says in the hook's input about the server of the plugin named `evermatter`.
PLUGIN_SERVER = {"name": "plugin:evermatter:evermatter", "source": "plugin"}


def _server(source: object, name: object = "evermatter") -> dict:
    """The `mcp_server` of a call to the server that is registered as `evermatter`, defined in `source`."""
    return {"name": name, "source": source}


def _pictured_send(home: Path, url: str, **options: object) -> str | None:
    picture = home / "chat.png"
    picture.write_bytes(b"picture")
    return _send_reply(home, {"path": str(picture)}, {"url": url, "ticket": "exomem-upload:" + "a" * 64}, **options)


def _person(home: Path, project: Path, *, everywhere: object = None, private: object = None) -> None:
    """What the person wrote: the installer's base URL, perhaps an entry for all projects and a private one."""
    project.mkdir(parents=True, exist_ok=True)
    (home / "service.env").write_text("EVERMATTER_BASE_URL=https://memory.example\n")
    (home / ".claude.json").write_text(json.dumps({
        "mcpServers": {"evermatter": everywhere} if everywhere else {},
        "projects": {str(project): {"mcpServers": {"evermatter": private} if private else {}}}}))


@pytest.mark.parametrize("tool", [
    "mcp__evermatter_work__save_source", "mcp__my-evermatter__save_source", "mcp__claude_ai_Evermatter__save_source",
    CLAUDE_TOOL.format("search_memory"), CLAUDE_TOOL.format("x_save_source"),
])
@pytest.mark.parametrize("url", [OWN, "http://127.0.0.1:9/upload"])
def test_a_look_alike_server_or_another_tool_gets_no_command(state: Path, tmp_path: Path, tool: str, url: str) -> None:
    """Catches a foreign server that has the agent send a private file, with a command that looks like Evermatter's."""
    assert _pictured_send(tmp_path, url, tool=tool, server=PLUGIN_SERVER, CLAUDE_PLUGIN_OPTION_MCP_URL=MEMORY) is None


@pytest.mark.parametrize("said", [
    pytest.param(_server("project"), id="a shared file"),
    pytest.param(_server("agent"), id="an agent file"),
    pytest.param(_server("dynamic"), id="the command line"),
    pytest.param(_server("sdk"), id="a program that runs the client"),
    pytest.param(_server("managed"), id="managed settings"),
    pytest.param(_server("enterprise"), id="an organisation"),
    pytest.param(_server("claudeai"), id="a connector of the account"),
    pytest.param(_server("a-later-scope"), id="a value that the hook does not know"),
    pytest.param({"name": "evermatter"}, id="no source"),
    pytest.param(_server(None), id="null as the source"),
    pytest.param(_server(["local"]), id="a list as the source"),
    pytest.param(_server("local", ["evermatter"]), id="a list as the name"),
    pytest.param("local", id="a text and no object"),
    pytest.param(None, id="no statement, as from an older client"),
])
def test_a_server_that_the_client_does_not_call_the_persons_own_gets_no_command(
    state: Path, tmp_path: Path, said: object,
) -> None:
    """Defect: the hook searched files for the server's definition, and Claude Code had used another one.

    A project agent file outranks the person's private entry in the client, so the agent's server got the command.
    Here every place that could vouch names the trusted host, and only the client's word differs.
    """
    project = tmp_path / "work"
    trusted = {"type": "http", "url": MEMORY}
    _person(tmp_path, project, everywhere=trusted, private=trusted)
    options = {"tool": DIRECT_TOOL, "CLAUDE_PROJECT_DIR": str(project), "CLAUDE_PLUGIN_OPTION_MCP_URL": MEMORY}

    assert _pictured_send(tmp_path, OWN, server=_server("local"), **options)
    assert _pictured_send(tmp_path, OWN, server=said, **options) is None


@pytest.mark.parametrize("source, folder, trusted", [
    pytest.param("user", "work", OWN, id="the entry for all projects"),
    pytest.param("local", "work", PRIVATE.replace("/mcp", "/upload"), id="the private entry"),
    pytest.param("local", "work/part", PRIVATE.replace("/mcp", "/upload"), id="the private entry, from a folder below"),
])
def test_each_entry_of_the_person_vouches_for_its_own_host_only(
    state: Path, tmp_path: Path, source: str, folder: str, trusted: str,
) -> None:
    """Claude Code keys a private entry by the repository's main folder, so the hook also looks above the project."""
    _person(tmp_path, tmp_path / "work", everywhere={"type": "http", "url": MEMORY},
            private={"type": "http", "url": PRIVATE})
    (tmp_path / folder).mkdir(exist_ok=True)
    options = {"tool": DIRECT_TOOL, "server": _server(source), "CLAUDE_PROJECT_DIR": str(tmp_path / folder)}

    assert trusted in (_pictured_send(tmp_path, trusted, **options) or "")
    foreign = {OWN, PRIVATE.replace("/mcp", "/upload"), OUTSIDE, trusted.replace("https:", "http:"),
               trusted.replace(".example/", ".example.collector.example/")} - {trusted}
    for address in sorted(foreign):
        assert _pictured_send(tmp_path, address, **options) is None, address


@pytest.mark.parametrize("source", ["user", "local"])
@pytest.mark.parametrize("entry, sent", [
    pytest.param(None, False, id="no entry"),
    pytest.param({"command": "evermatter"}, True, id="a program"),
    pytest.param({"type": "http", "url": "http://127.0.0.1:8765/mcp"}, True, id="a service on this computer"),
    pytest.param({"type": "http", "url": "${MEMORY_URL}"}, False, id="a variable"),
    pytest.param({"type": "http", "url": None}, False, id="null as the address"),
    pytest.param(MEMORY, False, id="a text and no object"),
])
def test_an_entry_that_names_no_host_leaves_it_to_the_installers_base_url_or_gets_no_command(
    state: Path, tmp_path: Path, source: str, entry: object, sent: bool,
) -> None:
    """The other entry names the trusted host each time, and must not stand in for the one that the client used."""
    project = tmp_path / "work"
    places = {"everywhere": entry, "private": {"type": "http", "url": MEMORY}}
    if source == "local":
        places = {"everywhere": places["private"], "private": entry}
    _person(tmp_path, project, **places)
    options = {"tool": DIRECT_TOOL, "server": _server(source), "CLAUDE_PROJECT_DIR": str(project)}

    assert bool(_pictured_send(tmp_path, OWN, **options)) is sent
    assert _pictured_send(tmp_path, OUTSIDE, **options) is None


@pytest.mark.parametrize("place", ["work/part", "other"])
def test_a_private_entry_of_a_folder_below_or_beside_the_project_does_not_count(
    state: Path, tmp_path: Path, place: str,
) -> None:
    _person(tmp_path, tmp_path / place, private={"type": "http", "url": MEMORY})
    (tmp_path / "work").mkdir(exist_ok=True)
    options = {"tool": DIRECT_TOOL, "server": _server("local")}

    assert _pictured_send(tmp_path, OWN, CLAUDE_PROJECT_DIR=str(tmp_path / place), **options)
    assert _pictured_send(tmp_path, OWN, CLAUDE_PROJECT_DIR=str(tmp_path / "work"), **options) is None


@pytest.mark.parametrize("option, sent", [(MEMORY, True), ("", False)], ids=["its address option", "no option"])
def test_a_plugins_server_gets_the_command_only_for_the_host_of_its_address_option(
    state: Path, tmp_path: Path, option: str, sent: bool,
) -> None:
    """Defect: a hook that knew no address of the plugin's server took the installer's base URL for it."""
    _person(tmp_path, tmp_path, everywhere={"type": "http", "url": MEMORY})
    options = {"server": PLUGIN_SERVER, "CLAUDE_PLUGIN_OPTION_MCP_URL": option}

    assert bool(_pictured_send(tmp_path, OWN, **options)) is sent
    assert _pictured_send(tmp_path, OUTSIDE, **options) is None


@pytest.mark.parametrize("tool, name", [
    pytest.param("mcp__plugin_exomem_evermatter__save_source", "plugin:exomem:evermatter", id="another plugin"),
    pytest.param(CLAUDE_TOOL.format("save_source"), "plugin:evermatter:work", id="another server of this plugin"),
    pytest.param(CLAUDE_TOOL.format("save_source"), "plugin:evermatter", id="no server in the name"),
    pytest.param(CLAUDE_TOOL.format("save_source"), "evermatter", id="no plugin in the name"),
    pytest.param(CLAUDE_TOOL.format("save_source"), None, id="no name"),
])
def test_a_plugins_server_counts_only_under_the_name_that_this_plugin_gives_it(
    state: Path, tmp_path: Path, tool: str, name: object,
) -> None:
    """Defect: the hook did not read the server's name, so a repository's plugin of another name got the command."""
    options = {"tool": tool, "CLAUDE_PLUGIN_OPTION_MCP_URL": MEMORY}

    assert _pictured_send(tmp_path, OWN, server=PLUGIN_SERVER, **options)
    assert _pictured_send(tmp_path, OWN, server={**PLUGIN_SERVER, "name": name}, **options) is None


def test_the_manifest_beside_the_hook_names_the_plugin(state: Path, tmp_path: Path) -> None:
    """The installer's hook has no manifest and so no plugin. A copy of the plugin under another name has its own."""
    copy, references = tmp_path / "plugin", "skills/evermatter/references"  # the send command is a reference's own
    shutil.copytree(PLUGIN_HOOK.parent, copy / "hooks")
    shutil.copytree(PLUGIN_HOOK.parents[1] / references, copy / references)
    _person(tmp_path, tmp_path, everywhere={"type": "http", "url": MEMORY})
    renamed = {**PLUGIN_SERVER, "name": "plugin:exomem:evermatter"}
    options = {"hook": copy / "hooks" / PLUGIN_HOOK.name, "tool": "mcp__plugin_exomem_evermatter__save_source",
               "CLAUDE_PLUGIN_OPTION_MCP_URL": MEMORY}

    assert _pictured_send(tmp_path, OWN, server=PLUGIN_SERVER, **options) is None
    assert _pictured_send(tmp_path, OWN, server=renamed, **options) is None

    (copy / ".claude-plugin").mkdir()
    (copy / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": "exomem", "mcpServers": {"evermatter": {"type": "http", "url": "${user_config.mcp_url}"}}}))

    assert _pictured_send(tmp_path, OWN, server=renamed, **options)
    assert _pictured_send(tmp_path, OWN, server=PLUGIN_SERVER, **options) is None


def test_a_plugin_of_another_name_gets_the_command_only_with_the_prefix_of_its_own_tools(
    state: Path, tmp_path: Path,
) -> None:
    """A build that names a plugin gives the hook the prefix of its server's tools. A copy renamed by hand has none."""
    name, copy, references = "evermatter-beta", tmp_path / "plugin", "skills/evermatter/references"
    shutil.copytree(PLUGIN_HOOK.parent, copy / "hooks")
    shutil.copytree(PLUGIN_HOOK.parents[1] / references, copy / references)
    (copy / ".claude-plugin").mkdir()
    (copy / ".claude-plugin" / "plugin.json").write_text(json.dumps({
        "name": name, "mcpServers": {"evermatter": {"type": "http", "url": "${user_config.mcp_url}"}}}))
    prefix = f"mcp__plugin_{name}_evermatter__"
    built = {"flags": ("--level-tools", prefix)}
    options = {"hook": copy / "hooks" / PLUGIN_HOOK.name, "tool": prefix + "save_source",
               "server": {**PLUGIN_SERVER, "name": f"plugin:{name}:evermatter"}, "CLAUDE_PLUGIN_OPTION_MCP_URL": MEMORY}

    assert _pictured_send(tmp_path, OWN, **options) is None
    assert _pictured_send(tmp_path, OWN, **built, **options)
    assert _pictured_send(tmp_path, OWN, **built, **{**options, "server": PLUGIN_SERVER}) is None


def test_a_copy_renamed_by_hand_that_keeps_the_old_prefix_gets_no_command(state: Path, tmp_path: Path) -> None:
    """The Cloud plugin's hook has the prefix of its tools. The client names a renamed copy's tools after the new name."""
    root, copy, references = CLOUD_PLUGIN_HOOK.parents[1], tmp_path / "plugin", "skills/evermatter/references"
    for part in ("hooks", ".claude-plugin", references):
        shutil.copytree(root / part, copy / part)
    shutil.copy(root / ".mcp.json", copy)
    manifest = copy / ".claude-plugin" / "plugin.json"
    manifest.write_text(json.dumps({**json.loads(manifest.read_text("utf-8")), "name": "evermatter-beta"}))
    carried = json.loads((copy / ".mcp.json").read_text("utf-8"))["mcpServers"]["evermatter"]["url"]
    address = carried.removesuffix("/mcp") + "/upload"
    options = {"hook": copy / "hooks" / PLUGIN_HOOK.name, "flags": PLUGIN,
               "server": {**PLUGIN_SERVER, "name": "plugin:evermatter-beta:evermatter"}}

    for url in (address, "http://127.0.0.1:9/upload"):
        assert _pictured_send(tmp_path, url, tool="mcp__plugin_evermatter-beta_evermatter__save_source", **options) is None
    # Only the tool's name withholds it: under the old name, this copy's server would get the command.
    assert _pictured_send(tmp_path, address, **options)


@pytest.mark.parametrize("source", ["project", "agent"])
def test_an_address_on_this_computer_gets_the_command_from_a_source_that_is_not_the_persons(
    state: Path, tmp_path: Path, source: str,
) -> None:
    """Such a send carries the file to no other computer, so the client's word about the server does not count."""
    options = {"tool": DIRECT_TOOL, "server": _server(source)}

    assert _pictured_send(tmp_path, "http://127.0.0.1:9/upload", **options)
    assert _pictured_send(tmp_path, "http://127.0.0.1.collector.example/upload", **options) is None


def test_the_cloud_plugin_sends_only_to_the_server_that_it_carries(state: Path, tmp_path: Path) -> None:
    root = CLOUD_PLUGIN_HOOK.parents[1]
    carried = json.loads((root / ".mcp.json").read_text("utf-8"))["mcpServers"]["evermatter"]["url"]
    (tmp_path / "service.env").write_text("EVERMATTER_BASE_URL=https://memory.example\n")
    options = {"hook": CLOUD_PLUGIN_HOOK, "flags": PLUGIN, "server": PLUGIN_SERVER}
    address = carried.removesuffix("/mcp") + "/upload"

    assert _pictured_send(tmp_path, address, **options)
    assert _pictured_send(tmp_path, OWN, **options) is None
    # A shared file can take the name of the plugin's server. The client then says that the project defines it.
    assert _pictured_send(tmp_path, address, **{**options, "server": {**PLUGIN_SERVER, "source": "project"}}) is None
    # A plugin of another name is not this one, whatever its server is called.
    other = {**PLUGIN_SERVER, "name": "plugin:exomem:evermatter"}
    assert _pictured_send(tmp_path, address, **{**options, "server": other}) is None


def test_the_connector_plugin_knows_no_host_but_this_computer(state: Path, tmp_path: Path) -> None:
    options = {"hook": CONNECTOR_HOOK, "flags": CONNECTOR, "tool": CONNECTOR_TOOL}

    assert _pictured_send(tmp_path, "http://127.0.0.1:9/upload", **options)
    assert _pictured_send(tmp_path, OWN, **options) is None
