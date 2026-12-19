"""One capture check, shown as feedback: the plugin copy yields, and the Stop hook picks its channel."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HOOKS = REPO / "src" / "evermatter" / "_hooks"
PACKAGES = REPO / "plugins" / "cloud" / "generated"
CAPTURE = "evermatter_capture_nudge.py"
RETRIEVE = "evermatter_retrieve_nudge.py"
CONTINUATION = "evermatter_continuation_checkpoint.py"


@pytest.fixture(params=["claude-hooks", "claude-connector-hooks"])
def client(tmp_path, request):
    """A Claude profile with the hooks, and one shipped plugin package with its own copy."""
    shutil.copytree(HOOKS, tmp_path / "profile" / "hooks", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(PACKAGES / request.param / "hooks", tmp_path / "plugin" / "hooks")
    return tmp_path


def _package_args(root, script):
    """The arguments that the package's own hooks.json gives the script."""
    groups = json.loads((root / "plugin" / "hooks" / "hooks.json").read_text("utf-8"))["hooks"].values()
    commands = [hook["args"] for group in groups for entry in group for hook in entry["hooks"]]
    return next(args[1:] for args in commands if args[0].endswith(script))


def _settings(root, *, mode="mcp", name="evermatter"):
    hooks = root / "profile" / "hooks"
    flag = f" --activation-mode {mode}" if mode else ""

    def group(wrapper, flag="", **extra):
        command = f"bash {hooks / f'{name}-{wrapper}.sh'} --client claude{flag}"
        return [{"hooks": [{"type": "command", "command": command}], **extra}]

    settings = {
        "hooks": {
            "Stop": group("capture-nudge", flag),
            "UserPromptSubmit": group("retrieve-nudge", flag),
            "SessionStart": group("continuation-checkpoint", matcher="compact|resume"),
            "PreCompact": group("continuation-checkpoint"),
            "SessionEnd": group("continuation-checkpoint"),
        }
    }
    (root / "profile" / "settings.json").write_text(json.dumps(settings), "utf-8")


def _transcript(root, version="2.1.353"):
    rows = [
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "ship it"}]}},
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "git push"}}],
            },
        },
        {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
        },
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Pushed."}]}},
    ]
    if version:
        rows[-1]["version"] = version
    path = root / "transcript.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), "utf-8")
    return str(path)


def _run(root, script, payload, *, copy="plugin", client_name="claude", plugin_root=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EVERMATTER_", "EXOMEM_", "KB_", "CLAUDE_"))}
    env |= {"HOME": str(root), "CLAUDE_CONFIG_DIR": str(root / "profile"), "CLAUDE_PLUGIN_DATA": str(root / "data")}
    if plugin_root:
        env["CLAUDE_PLUGIN_ROOT"] = str(root / "plugin")
    if copy == "plugin":
        args = _package_args(root, script)
        args[args.index("--client") + 1] = client_name
    else:
        args = ["--client", client_name] + (["--activation-mode", "mcp"] if script != CONTINUATION else [])
    done = subprocess.run(
        [sys.executable, str(root / copy / "hooks" / script), *args],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=True,
    )
    return json.loads(done.stdout) if done.stdout.strip() else None


def _stop(root, **kwargs):
    version = kwargs.pop("version", "2.1.353")
    payload = {"hook_event_name": "Stop", "session_id": "s1", "transcript_path": _transcript(root, version)}
    return _run(root, CAPTURE, payload, **kwargs)


def test_two_copies_give_one_check_from_the_settings_copy(client):
    _settings(client)
    assert _stop(client) is None
    assert not (client / "data").exists()
    # The settings copy answers even when it inherits the plugin's variable.
    assert "capture check" in json.dumps(_stop(client, copy="profile"))


def test_two_copies_give_one_activation_text(client):
    _settings(client)
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": "What did we decide on the van?"}
    assert _run(client, RETRIEVE, payload) is None
    assert _run(client, RETRIEVE, payload, copy="profile")


@pytest.mark.parametrize(
    ("event", "field", "value"),
    [("SessionStart", "source", "resume"), ("PreCompact", "trigger", "auto"), ("SessionEnd", "reason", "other")],
)
def test_the_continuation_copy_yields_with_the_prompt_hook_and_writes_nothing(client, event, field, value):
    """Its command carries no mode flag, so a rule that asks for one never applies."""
    _settings(client)
    marker = client / "data" / ".cache" / "exomem-nudge" / "s1"
    marker.parent.mkdir(parents=True)
    marker.write_text("1", "utf-8")
    payload = {"hook_event_name": event, "session_id": "s1", field: value, "cwd": str(client)}
    _run(client, CONTINUATION, payload)
    assert marker.exists()
    # A prompt hook without the MCP mode flag (the older reminder) leaves the plugin copy in charge.
    _settings(client, mode=None)
    _run(client, CONTINUATION, payload)
    assert not marker.exists()


@pytest.mark.parametrize("case", ["no settings", "malformed", "older reminder", "wrapper without its script"])
def test_any_doubt_leaves_the_plugin_copy_answering(client, case):
    if case == "malformed":
        (client / "profile" / "settings.json").write_text("{", "utf-8")
    elif case == "older reminder":
        _settings(client, mode=None)
    elif case == "wrapper without its script":
        _settings(client)
        (client / "profile" / "hooks" / CAPTURE).unlink()
    assert "capture check" in json.dumps(_stop(client))


def test_the_check_is_feedback_where_the_client_supports_it(client):
    out = _stop(client)
    assert "decision" not in out
    assert out["hookSpecificOutput"]["hookEventName"] == "Stop"
    assert "capture check" in out["hookSpecificOutput"]["additionalContext"]


@pytest.mark.parametrize(
    ("version", "client_name"),
    [("2.1.99", "claude"), (None, "claude"), ("next", "claude"), ("2.1.353", "codex")],
)
def test_a_client_without_the_channel_still_gets_the_check(client, version, client_name):
    """2.1.99 is older than 2.1.163 as numbers and newer as text."""
    out = _stop(client, version=version, client_name=client_name)
    assert out["decision"] == "block"
    assert "capture check" in out["reason"]
