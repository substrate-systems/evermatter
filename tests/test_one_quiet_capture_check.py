"""The capture check is shown as feedback where the client supports it, and blocks elsewhere."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PACKAGES = REPO / "plugins" / "cloud" / "generated"
CAPTURE = "evermatter_capture_nudge.py"


@pytest.fixture(params=["claude-hooks", "claude-connector-hooks"])
def client(tmp_path, request):
    """One shipped plugin package with its own copy of the hooks."""
    hooks = tmp_path / "plugin" / "hooks"
    shutil.copytree(PACKAGES / request.param / "hooks", hooks)
    # These editions ask for nothing until the account's server has reported the person's level.
    learn = (
        "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
        "from evermatter_continuation_checkpoint import save_hook_cadence; "
        "save_hook_cadence(Path(sys.argv[2]), 'balanced', 'default', account=True)"
    )
    subprocess.run([sys.executable, "-B", "-c", learn, str(hooks), str(tmp_path / "data")], check=True, timeout=30)
    return tmp_path


def _package_args(root, script):
    """The arguments that the package's own hooks.json gives the script."""
    groups = json.loads((root / "plugin" / "hooks" / "hooks.json").read_text("utf-8"))["hooks"].values()
    commands = [hook["args"] for group in groups for entry in group for hook in entry["hooks"]]
    return next(args[1:] for args in commands if args[0].endswith(script))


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


def _run(root, script, payload, *, client_name="claude"):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EVERMATTER_", "EXOMEM_", "KB_", "CLAUDE_"))}
    env |= {"HOME": str(root), "CLAUDE_PLUGIN_ROOT": str(root / "plugin"), "CLAUDE_PLUGIN_DATA": str(root / "data")}
    args = _package_args(root, script)
    args[args.index("--client") + 1] = client_name
    done = subprocess.run(
        [sys.executable, str(root / "plugin" / "hooks" / script), *args],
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
