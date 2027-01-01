"""A person's saved involvement level reaches the nudge hooks through the retrieve hook's session fetch.

Every case runs the shipped hook scripts as subprocesses over loopback HTTP, the way the client does: the
retrieve hook's own session fetch brings the saved level, stores it under its hook home, and both hooks then
resolve their level from environment, the stored level, this machine's config file and their default, in that
order. `HOME`, the hook home and the config file all live in `tmp_path`, so no live state is read or written.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from evermatter import hook_cadence_carrier, prominence
from evermatter._hooks import evermatter_continuation_checkpoint as checkpoint
from evermatter._hooks import evermatter_retrieve_nudge as retrieve_hook

HOOKS = Path(__file__).resolve().parents[1] / "src" / "evermatter" / "_hooks"
SESSION = "saved-level-session"
KEY = "saved-level-key"
PROMPT = "Please look at how the depot ledger reconciles and tell me what changed."
SAVED = "preference"
#: Long enough to pass the `maximal` Stop hook's length gate.
REPLY = "Pushed the reconciliation fix for the depot ledger and confirmed that every total now agrees with the supplier statement."


class _Service:
    """A loopback stand-in for the REST door: answers scripted packets and records each request's headers and body."""

    def __init__(self, packets: list[dict | None]) -> None:
        self.packets = list(packets)
        self.release = threading.Event()
        self.requests: list[dict] = []
        service = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's name
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                service.requests.append({"headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                if not service.packets:
                    self.send_response(409)
                    self.end_headers()
                    return
                packet = service.packets.pop(0)
                if packet is None:
                    service.release.wait(10)
                    return
                payload = json.dumps({"success": True, "data": packet}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args) -> None:  # noqa: A003 - silence the stub
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> _Service:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> bool:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        return False

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])


def _carried(level: str, source: str = SAVED, **more) -> dict:
    return {"hook_cadence": {"level": level, "source": source}, **more}


def _env(tmp_path: Path, port: int = 1, **extra: str) -> dict[str, str]:
    """No `EVERMATTER_PROMINENCE`, so only the stored level, the config file and the default can decide."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    keep = {k: v for k, v in os.environ.items() if k.startswith(("PATH", "SYSTEMROOT", "LANG"))}
    return {
        **keep,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "EVERMATTER_HOOK_HOME": str(tmp_path / "state"),
        "EVERMATTER_HOOK_CLIENT": "claude",
        "EVERMATTER_CONFIG_PATH": str(tmp_path / "config.json"),
        "EVERMATTER_SERVICE_ENV": str(tmp_path / "absent-service.env"),
        "EVERMATTER_RETRIEVE_INJECT": "mcp",
        "EVERMATTER_REST_API_KEY": KEY,
        "EVERMATTER_HOST": "127.0.0.1",
        "EVERMATTER_REST_PORT": str(port),
        "EVERMATTER_RETRIEVE_NUDGE_COOLDOWN_SEC": "0",
        "EVERMATTER_RETRIEVE_NUDGE_GLOBAL_COOLDOWN_SEC": "0",
        "EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC": "0",
        "EVERMATTER_EPISODE_ASK_TURNS": "0",
        **extra,
    }


def _prompt(env: dict[str, str]) -> str:
    event = {"hook_event_name": "UserPromptSubmit", "session_id": SESSION, "prompt": PROMPT}
    done = subprocess.run(
        [sys.executable, str(HOOKS / "evermatter_retrieve_nudge.py")],
        input=json.dumps(event), capture_output=True, text=True, env=env, timeout=60, check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout.strip() else ""


def _level(script: str, env: dict[str, str]) -> str:
    """The level the named shipped hook resolves in this environment."""
    code = (
        "import importlib.util, sys; "
        "spec = importlib.util.spec_from_file_location('hook', sys.argv[1]); "
        "module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
        "print(module._prominence())"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(HOOKS / script)],
        capture_output=True, text=True, env=env, timeout=30, check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _both_levels(env: dict[str, str]) -> tuple[str, str]:
    return _level("evermatter_retrieve_nudge.py", env), _level("evermatter_capture_nudge.py", env)


def _stored(tmp_path: Path) -> dict | None:
    path = tmp_path / "state" / ".cache" / "evermatter-nudge" / "hook_cadence"
    return json.loads(path.read_text("utf-8")) if path.exists() else None


@pytest.mark.parametrize("config", [None, "light"], ids=["no config file", "config file says light"])
def test_a_saved_level_the_session_fetch_carried_beats_this_machines_config(tmp_path, config):
    if config:
        (tmp_path / "config.json").write_text(json.dumps({"prominence": config}), encoding="utf-8")
    with _Service([_carried("maximal")]) as service:
        env = _env(tmp_path, service.port)
        before = _both_levels(env)
        _prompt(env)

    assert before == (config or "balanced",) * 2
    assert _both_levels(env) == ("maximal", "maximal")
    assert service.requests[0]["headers"].get(hook_cadence_carrier.HEADER) == "1"
    assert service.requests[0]["body"]["turn"] == ""
    assert _stored(tmp_path)["source"] == SAVED


def test_an_operator_environment_still_beats_the_stored_level(tmp_path):
    with _Service([_carried("maximal")]) as service:
        env = _env(tmp_path, service.port)
        _prompt(env)

    assert _both_levels({**env, "EVERMATTER_PROMINENCE": "light"}) == ("light", "light")
    assert _stored(tmp_path)["level"] == "maximal"


def test_a_level_from_any_source_but_a_saved_preference_is_never_stored(tmp_path):
    with _Service([_carried("off", "config")]) as service:
        env = _env(tmp_path, service.port)
        _prompt(env)

    assert _stored(tmp_path) is None
    assert _both_levels(env) == ("balanced", "balanced")


def test_a_cleared_saved_level_stops_outranking_this_machines_config(tmp_path):
    """A person who clears their saved level must not keep running their hooks at it."""
    (tmp_path / "config.json").write_text(json.dumps({"prominence": "light"}), encoding="utf-8")
    with _Service([_carried("maximal"), {"hook_cadence": {"source": "none"}}]) as service:
        env = _env(tmp_path, service.port)
        _prompt(env)
        assert _both_levels(env) == ("maximal", "maximal")
        _prompt(env)

    assert _both_levels(env) == ("light", "light")


def test_a_stored_file_that_names_another_source_is_never_used(tmp_path):
    env = _env(tmp_path)
    path = tmp_path / "state" / ".cache" / "evermatter-nudge" / "hook_cadence"
    checkpoint.write_nudge_file(path, json.dumps({"level": "off", "source": "env"}).encode())

    assert _both_levels(env) == ("balanced", "balanced")


def test_a_failed_fetch_leaves_the_stored_level_in_force(tmp_path):
    with _Service([_carried("maximal")]) as service:
        env = _env(tmp_path, service.port)
        _prompt(env)
        _prompt(env)  # the service has nothing scripted left and answers 409

    assert len(service.requests) == 2
    assert _both_levels(env) == ("maximal", "maximal")


@pytest.mark.parametrize("compact", [True, False], ids=["recovery", "older service"])
def test_slow_session_recovers_the_choice_then_resumes_full_fetches(tmp_path, compact):
    recovery = _carried("light", hook_cadence_only=True) if compact else _carried("light", continuity="renewed")
    with _Service([{"continuity": "held"}, None, recovery, None, _carried("balanced")]) as service:
        env = _env(tmp_path, service.port)
        _prompt(env)
        _prompt(env)
        assert _stored(tmp_path) is None
        assert _prompt(env)
        assert _both_levels(env) == ("light", "light")
        _prompt(env)
        _prompt(env)

    header = hook_cadence_carrier.ONLY_HEADER
    assert [r["headers"].get(header) for r in service.requests] == [None, None, "1", None, None]
    assert service.requests[3]["body"]["continuity"] == ("held" if compact else "renewed")
    assert _both_levels(env) == ("balanced", "balanced")
    log = (tmp_path / "state" / "evermatter-retrieve-nudge.log").read_text()
    assert ("session=cadence" in log) == compact


def test_a_saved_off_still_asks_the_service_so_a_later_change_arrives(tmp_path):
    """The failure: `off` stops the hook asking, so turning involvement back up never reaches it."""
    with _Service([_carried("off"), _carried("light", continuity="TOKEN-AT-OFF")]) as service:
        env = _env(tmp_path, service.port)
        _prompt(env)
        assert _both_levels(env) == ("off", "off")
        # Within the refresh window a prompt under a saved off asks nothing: off must not cost a fetch per prompt.
        assert _prompt(env) == ""
        assert len(service.requests) == 1
        stored = tmp_path / "state" / ".cache" / "evermatter-nudge" / "hook_cadence"
        aged = stored.stat().st_mtime - retrieve_hook._OFF_REFRESH_SECONDS - 1
        os.utime(stored, (aged, aged))
        injected = _prompt(env)

    assert injected == ""
    assert len(service.requests) == 2
    assert service.requests[1]["headers"][hook_cadence_carrier.ONLY_HEADER] == "1"
    assert _both_levels(env) == ("light", "light")
    # The off-path fetch must not mark anything as shown that the agent never saw.
    assert not checkpoint.activation_token_path(tmp_path / "state", "claude", SESSION).exists()


def test_an_operator_environment_that_says_off_asks_the_service_nothing(tmp_path):
    with _Service([_carried("light")]) as service:
        env = _env(tmp_path, service.port, EVERMATTER_PROMINENCE="off")
        _prompt(env)

    assert service.requests == []


def test_a_saved_off_silences_the_stop_hook_although_the_config_file_says_maximal(tmp_path):
    (tmp_path / "config.json").write_text(
        json.dumps({"prominence": "maximal", "capture_nudge_delivery": "next-turn"}), encoding="utf-8"
    )
    landing = [
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "q"}]}},
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "git push"}}],
            },
        },
    ]
    transcript = tmp_path / "turn.jsonl"
    transcript.write_text("\n".join(json.dumps(row) for row in landing), encoding="utf-8")
    event = {"session_id": SESSION, "transcript_path": str(transcript), "last_assistant_message": REPLY}

    def pending(env: dict[str, str]) -> list[Path]:
        # The Stop hook's deferred reminder is the classic-mode path; native activation changes its delivery.
        classic = {k: v for k, v in env.items() if k != "EVERMATTER_RETRIEVE_INJECT"}
        done = subprocess.run(
            [sys.executable, str(HOOKS / "evermatter_capture_nudge.py")],
            input=json.dumps(event), capture_output=True, text=True, env=classic, timeout=30, check=False,
            cwd=env["HOME"],
        )
        assert done.returncode == 0, done.stderr
        return sorted((tmp_path / "state" / ".cache" / "evermatter-nudge").glob("pending_*"))

    env = _env(tmp_path)
    control = pending(env)
    assert control, "with no stored level the config file's maximal defers a reminder"
    for marker in control:
        marker.unlink()
    with _Service([_carried("off")]) as service:
        _prompt(_env(tmp_path, service.port))

    assert pending(env) == []


def test_the_hooks_name_the_header_and_sources_the_service_reads():
    """The hook scripts cannot import the service, so their copies drift silently: the level then never arrives."""
    assert retrieve_hook._SESSION_FETCH_HEADERS == {hook_cadence_carrier.HEADER: "1"}
    assert set(checkpoint.HOOK_CADENCE_SOURCES) == hook_cadence_carrier.SAVED_SOURCES
    assert checkpoint.HOOK_CADENCE_NONE == hook_cadence_carrier.NO_SAVED_LEVEL


def test_a_saved_off_answered_without_a_level_still_waits_out_its_window(tmp_path):
    """An answer that carries no level must still count as the ask, or every prompt under off fetches again."""
    with _Service([_carried("off"), {}, _carried("light")]) as service:
        env = _env(tmp_path, service.port)
        _prompt(env)
        stored = tmp_path / "state" / ".cache" / "evermatter-nudge" / "hook_cadence"
        aged = stored.stat().st_mtime - retrieve_hook._OFF_REFRESH_SECONDS - 1
        os.utime(stored, (aged, aged))
        _prompt(env)  # answered with no `hook_cadence` block
        _prompt(env)

    assert len(service.requests) == 2
    assert _both_levels(env) == ("off", "off")


def test_a_stored_level_no_fetch_has_renewed_for_a_day_stops_outranking_the_config(tmp_path):
    """Only an MCP-mode hook renews the record; after an install leaves that mode, the config file must win again."""
    (tmp_path / "config.json").write_text(json.dumps({"prominence": "light"}), encoding="utf-8")
    env = _env(tmp_path)
    stale = int(time.time()) - checkpoint.HOOK_CADENCE_MAX_AGE_SECONDS - 60
    checkpoint.write_nudge_file(
        checkpoint.hook_cadence_path(tmp_path / "state"),
        json.dumps({"level": "maximal", "source": SAVED, "received_at": stale}).encode(),
    )

    assert _both_levels(env) == ("light", "light")


def test_the_first_prompt_after_a_saved_off_expired_injects_nothing_when_the_fetch_says_off_again(tmp_path):
    """A day away expires the stored `off`; the fetch that renews it must silence that same prompt, not the next."""
    env = _env(tmp_path)
    stale = int(time.time()) - checkpoint.HOOK_CADENCE_MAX_AGE_SECONDS - 60
    checkpoint.write_nudge_file(
        checkpoint.hook_cadence_path(tmp_path / "state"),
        json.dumps({"level": "off", "source": SAVED, "received_at": stale}).encode(),
    )
    with _Service([_carried("off")]) as service:
        env = _env(tmp_path, service.port)
        assert _prompt(env) == ""

    assert len(service.requests) == 1
    assert _both_levels(env) == ("off", "off")


def test_a_saved_off_dated_in_the_future_stays_silent_when_the_service_cannot_answer(tmp_path):
    """With the clock set back, refusing the future-dated record would fall back to the default and speak under off."""
    stored = checkpoint.hook_cadence_path(tmp_path / "state")
    ahead = int(time.time()) + 3600
    checkpoint.write_nudge_file(stored, json.dumps({"level": "off", "source": SAVED, "received_at": ahead}).encode())
    os.utime(stored, (ahead, ahead))
    env = _env(tmp_path)  # port 1: nothing answers

    assert _prompt(env) == ""
    assert _both_levels(env) == ("off", "off")


def test_a_saved_off_whose_file_time_is_in_the_future_still_asks_the_service(tmp_path):
    """With the clock set back, a future file time would hold the off window shut until the clock catches up."""
    with _Service([_carried("off"), _carried("light")]) as service:
        env = _env(tmp_path, service.port)
        _prompt(env)
        stored = tmp_path / "state" / ".cache" / "evermatter-nudge" / "hook_cadence"
        ahead = time.time() + 3600
        os.utime(stored, (ahead, ahead))
        _prompt(env)

    assert len(service.requests) == 2
    assert _both_levels(env) == ("light", "light")


def test_a_fetch_that_carries_off_marks_nothing_as_shown(tmp_path):
    """The prompt prints nothing under the off it just learned, so its token must not tell the service the agent saw it."""
    with _Service([_carried("off", continuity="TOKEN-AT-OFF")]) as service:
        env = _env(tmp_path, service.port)
        assert _prompt(env) == ""

    assert len(service.requests) == 1
    assert not checkpoint.activation_token_path(tmp_path / "state", "claude", SESSION).exists()


# A plugin edition of a remote account (`--account-level`): its hooks have no session fetch of their own and no
# local vault, so the agent's `read_instructions` reply is what teaches them the level.


def _reply(
    monkeypatch, tmp_path, *, surface: str = "codex", config: str = "", operator: str = "", **preference: object
) -> dict:
    """What the server puts in `read_instructions` for this account: the server's own block, never a copy of it."""
    server_config = tmp_path / "server.json"
    server_config.write_text(json.dumps({"prominence": config} if config else {}), encoding="utf-8")
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(server_config))
    monkeypatch.setenv("EVERMATTER_PROMINENCE", operator)
    read = {"stored": None, "contexts": {}, "revision": "missing", **preference}
    token = prominence._REQUEST_PREFERENCE.set({"vault_root": tmp_path, "preference": read})
    try:
        return {"engagement": prominence.resolved(surface)}
    finally:
        prominence._REQUEST_PREFERENCE.reset(token)


def _account_hook(script: str, env: dict[str, str], event: dict, *flags: str) -> dict:
    """One shipped hook, run as an account edition registers it."""
    done = subprocess.run(
        [sys.executable, str(HOOKS / script), "--client", "codex", "--activation-mode", "mcp", "--account-level", *flags],
        input=json.dumps({"session_id": SESSION, **event}), capture_output=True, text=True, env=env, timeout=60,
        check=False, cwd=env["HOME"],
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout) if done.stdout.strip() else {}


def _account_env(tmp_path: Path) -> dict[str, str]:
    """No credential for a session fetch, and a config file whose level describes some local vault."""
    (tmp_path / "config.json").write_text(json.dumps({"prominence": "maximal"}), encoding="utf-8")
    return {k: v for k, v in _env(tmp_path).items() if k not in ("EVERMATTER_REST_API_KEY", "EVERMATTER_RETRIEVE_INJECT")}


def _teach(env: dict[str, str], reply: dict) -> None:
    event = {"tool_name": "mcp__evermatter__read_instructions", "tool_input": {}}
    _account_hook("evermatter_tool_result.py", env, {**event, "tool_response": {"structuredContent": reply}})


def _account_turn(tmp_path: Path, env: dict[str, str]) -> tuple[str, bool]:
    """The text that a prompt gets, and whether the Stop after a turn that pushed asks for a save."""
    prompt = _account_hook(
        "evermatter_retrieve_nudge.py", env, {"hook_event_name": "UserPromptSubmit", "prompt": PROMPT},
        "--activation-mode", "mcp",
    )
    call = {"type": "function_call", "name": "exec_command", "arguments": json.dumps({"cmd": "git push"}), "call_id": "c"}
    output = {"type": "function_call_output", "call_id": "c", "output": "Process exited with code 0\nOutput:\n"}
    rows = (
        {"type": "event_msg", "payload": {"type": "user_message", "message": PROMPT}},
        {"type": "response_item", "payload": call},
        {"type": "response_item", "payload": output},
    )
    transcript = tmp_path / "rollout.jsonl"
    transcript.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    stop = {"hook_event_name": "Stop", "transcript_path": str(transcript), "last_assistant_message": REPLY}
    text = prompt.get("hookSpecificOutput", {}).get("additionalContext", "")
    return text, _account_hook("evermatter_capture_nudge.py", env, stop).get("decision") == "block"


@pytest.mark.parametrize(
    ("server", "source", "level"),
    [
        ({}, "default", "balanced"),
        ({"config": "maximal"}, "config", "maximal"),
        ({"config": "off"}, "config", "off"),
        ({"operator": "light", "stored": "maximal"}, "env", "light"),
        # A coding client that the server places in the conversation context, whose own default is `maximal`.
        ({"surface": "claude-ai"}, "default", "balanced"),
        ({"surface": "claude-ai", "config": "light"}, "config", "light"),
        ({"surface": "claude-ai", "operator": "off"}, "env", "off"),
    ],
    ids=[
        "default", "server config", "server config off", "server environment", "conversation default",
        "conversation config", "conversation environment off",
    ],
)
def test_an_account_hook_acts_at_the_level_its_server_reports_though_none_is_saved(
    tmp_path, monkeypatch, server, source, level
):
    env = _account_env(tmp_path)

    _teach(env, _reply(monkeypatch, tmp_path, **server))

    record = _stored(tmp_path) or {}
    assert (record.get("level"), record.get("source")) == (level, source)
    text, asked = _account_turn(tmp_path, env)
    assert not text.startswith(retrieve_hook.MCP_ACTIVATION_RULE)
    assert (bool(text), asked) == ((False, False) if level == "off" else (True, True))
    # The same record is no saved level, so a local install beside it still follows its own config file.
    assert _both_levels(env) == ("maximal", "maximal")


@pytest.mark.parametrize(
    "server",
    [
        {"unavailable": "PREFERENCE_STATE_UNAVAILABLE"},
        {"surface": "claude-ai", "unavailable": "PREFERENCE_STATE_UNAVAILABLE"},
        # `source` says `config` here, which hides that the saved record could not be read.
        {"config": "maximal", "unavailable": "PREFERENCE_STATE_UNAVAILABLE"},
        {"surface": "claude-ai", "config": "maximal", "unavailable": "PREFERENCE_STATE_UNAVAILABLE"},
        # The reply names the chat's level and its source, and shows nothing about the one for coding.
        {"surface": "claude-ai", "contexts": {"conversation": "maximal"}},
    ],
    ids=[
        "unreadable", "unreadable in conversation", "unreadable behind server config",
        "unreadable behind server config in conversation", "only a conversation level saved",
    ],
)
def test_an_account_hook_learns_nothing_from_a_reply_that_proves_no_coding_level(tmp_path, monkeypatch, server):
    env = _account_env(tmp_path)
    reply = _reply(monkeypatch, tmp_path, **server)

    _teach(env, reply)

    assert _stored(tmp_path) is None
    text, asked = _account_turn(tmp_path, env)
    assert text.startswith(retrieve_hook.MCP_ACTIVATION_RULE)
    assert not asked

    _teach(env, _reply(monkeypatch, tmp_path, contexts={"coding": "off"}))
    known = _stored(tmp_path)
    _teach(env, reply)
    assert known and _stored(tmp_path) == known
    assert _account_turn(tmp_path, env) == ("", False)


def test_a_default_replaces_the_level_that_the_person_reset(tmp_path, monkeypatch):
    env = _account_env(tmp_path)
    _teach(env, _reply(monkeypatch, tmp_path, contexts={"coding": "off"}))

    _teach(env, _reply(monkeypatch, tmp_path))

    assert (_stored(tmp_path) or {}).get("level") == "balanced"


@pytest.mark.skipif(sys.platform != "linux", reason="the private-group rule is Linux only")
@pytest.mark.parametrize(
    ("mode", "group", "kept"),
    [(0o775, "private", True), (0o775, "shared", False), (0o777, "private", False)],
    ids=["private group", "shared group", "everyone"],
)
def test_the_claude_edition_keeps_its_level_only_in_folders_that_nobody_else_can_write(
    tmp_path, monkeypatch, mode, group, kept
):
    """Claude Code creates its plugin folders with the umask, so on many Linux systems they are 0775."""
    own = os.getgid()
    if not checkpoint._private_group_for_user(os.geteuid(), own):
        pytest.skip("this account has no private group")
    if group == "shared":
        others = [gid for gid in os.getgroups() if gid != own]
        if not others:
            pytest.skip("this account is in no second group")
        own = others[0]
    data = tmp_path / "plugins" / "data"
    data.mkdir(parents=True)
    for folder in (data.parent, data):
        os.chown(folder, -1, own)
        folder.chmod(mode)
    edition = Path(__file__).resolve().parents[1] / "plugins" / "cloud" / "generated" / "claude-hooks"
    registered = json.loads((edition / "hooks" / "hooks.json").read_text("utf-8"))["hooks"]["PostToolUse"][0]["hooks"][0]
    flags = [flag.replace("${CLAUDE_PLUGIN_ROOT}", str(edition)) for flag in registered["args"]]
    event = {
        "hook_event_name": "PostToolUse", "session_id": SESSION, "tool_input": {},
        "tool_name": "mcp__plugin_evermatter_evermatter__read_instructions",
        "tool_response": json.dumps(_reply(monkeypatch, tmp_path, surface="claude-code", contexts={"coding": "maximal"})),
    }

    done = subprocess.run(
        [sys.executable, *flags], input=json.dumps(event), capture_output=True, text=True, timeout=60, check=False,
        env={**_account_env(tmp_path), "CLAUDE_PLUGIN_DATA": str(data), "PYTHONDONTWRITEBYTECODE": "1"},
    )

    assert (done.returncode, done.stdout) == (0, ""), done.stderr
    stored = checkpoint.stored_hook_cadence(data, account=True)
    assert (stored or {}).get("level") == ("maximal" if kept else None)
    assert (data / ".cache" / "evermatter-nudge" / "hook_cadence").exists() is kept
