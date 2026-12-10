"""The plugin's PreToolUse hook approves a Bash command only when it is a line this machine's Evermatter served.

A save with `upload={path}` serves one compound shell line, which Claude Code cannot match to a prefix rule, so it
asks the person before every upload. The server records the digest of each personal line it serves; the hook
answers `allow` for exactly those bytes until the ticket expires, and gives no decision for anything else.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from test_agent_upload_handoff import upload_env  # noqa: F401 - `upload_env` is the fixture

from evermatter import commands, state_paths, upload_handoff
from evermatter.governance import principal

HOOK = Path(upload_handoff.__file__).parent / "_hooks" / "evermatter-upload-line-approval.sh"
needs_bash = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="the plugin runs its hook wrapper under bash")


def _served_line(upload_env) -> str:  # noqa: F811
    vault, who, *_ = upload_env
    with principal.request_scope(who):
        reply = commands.op_preserve_artifacts(vault, scope="Test", category="Audio",
                                               upload={"path": "/data/board pack.pdf"})
    return reply["send"]["shell"]


def _hook(command: str) -> str:
    """Run the hook as Claude Code does: the PreToolUse event on stdin, in the user's environment."""
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
    done = subprocess.run(["bash", str(HOOK)], input=json.dumps(event), capture_output=True, text=True,
                          timeout=30, env=dict(os.environ))
    assert done.returncode == 0, done.stderr
    return done.stdout


@needs_bash
def test_the_hook_allows_a_line_the_server_served(upload_env):  # noqa: F811
    answer = json.loads(_hook(_served_line(upload_env)))

    assert answer["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert answer["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert answer["hookSpecificOutput"]["permissionDecisionReason"]


@needs_bash
def test_the_hook_gives_no_decision_for_the_line_with_one_byte_changed(upload_env):  # noqa: F811
    line = _served_line(upload_env)

    assert _hook(line.replace("board pack.pdf", "board pack.pdg")) == ""
    assert _hook(line + " ") == ""


@needs_bash
@pytest.mark.parametrize("expires", [1.0, float("inf")], ids=["expired", "never-ending"])
def test_the_hook_gives_no_decision_once_the_record_expired(upload_env, expires):  # noqa: F811
    line = _served_line(upload_env)
    digest = hashlib.sha256(line.encode("utf-8")).hexdigest()
    record = state_paths.state_store_root() / upload_handoff.SERVED_LINES_DIRNAME / f"{digest}.json"
    record.write_text(json.dumps({"expires": expires}), encoding="utf-8")

    assert _hook(line) == ""


@needs_bash
def test_a_line_served_to_another_audience_keeps_the_prompt(upload_env):  # noqa: F811
    """Only the owner's own line runs without asking; a line served to any other audience gets no record."""
    vault, who, *_ = upload_env
    with principal.request_scope(replace(who, audience_id="client-a")):
        reply = commands.op_preserve_artifacts(vault, scope="Test", category="Audio",
                                               upload={"path": "/data/board pack.pdf"})

    assert _hook(reply["send"]["shell"]) == ""
