"""The `send` values of an `upload` call and the kept sender script.

The agent puts `send.url` and `send.ticket` in single quotes in the run command of the skill's upload block, so the
values must survive the reply's egress filter unchanged and hold only the characters that the run command admits.
The sender that an earlier release served stays for one release; its own proof is in `test_one_step_upload.py`.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess

import httpx
import pytest
from exomem.governance import scrubber
from test_agent_upload_handoff import (  # noqa: F401 - `upload_env` is the fixture
    _mcp_client,
    _reply,
    upload_env,
)
from test_cloud_upload_bridge import (  # noqa: F401 - `cell` is the fixture
    LOGIN_A,
    _mcp_origin,
    _run,
    _tool,
    cell,
)

from exomem import cloud_origin, upload_handoff, upload_sessions

#: The budget's measure: a 64-character base URL and a 64-character path with a space, an apostrophe and a comma.
BASE = "https://capture." + "e" * 40 + ".example"
PATH = "/data/Board pack, client's copy/" + "q" * 28 + ".pdf"

SHELLS = [name for name in ("dash", "bash") if shutil.which(name)]


def _parses(shell: str, script: str) -> bool:
    return subprocess.run([shell, "-n"], input=script, text=True, capture_output=True, timeout=30).returncode == 0


def _serve_at(monkeypatch, base: str) -> None:
    """The server's public address for its send routes; the fixture's session audience stays where it was signed."""
    monkeypatch.setattr(upload_handoff, "personal_base", lambda base_url=None: base)


def _save_source_over_mcp(upload_env, monkeypatch, tmp_path, path: str) -> dict:  # noqa: F811
    async def call():
        async with _mcp_client(upload_env, monkeypatch, tmp_path) as client:
            return await _reply(client, "save_source", {
                "title": "Board pack", "source_kind": "session", "upload": {"path": path}})
    return asyncio.run(call())


#: What the skill's run command admits in a value that it puts in single quotes.
SAFE_VALUE = re.compile(r"[A-Za-z0-9._:/\[\]-]+")


def _is_send(send: dict) -> bool:
    return set(send) == {"url", "ticket"} and all(SAFE_VALUE.fullmatch(value) for value in send.values())


def test_the_personal_send_holds_two_values_that_pass_the_egress_filter_and_the_run_commands_check(
        upload_env, monkeypatch, tmp_path):  # noqa: F811
    assert len(BASE) == 64 and len(PATH) == 64
    _serve_at(monkeypatch, BASE)

    reply = _save_source_over_mcp(upload_env, monkeypatch, tmp_path, PATH)

    assert _is_send(reply["send"]), reply["send"]
    assert reply["send"]["url"] == BASE + "/upload"
    assert reply["send"]["ticket"].startswith(upload_handoff.TOKEN_PREFIX)
    # The scrubber rewrites a long random-looking run it meets: the ticket and the address come through whole.
    assert scrubber.scrub_text(json.dumps(reply["send"]))[0] == json.dumps(reply["send"])


@pytest.mark.parametrize("sessions", [False, True], ids=["sessions-off", "sessions-on"])
def test_the_cloud_send_holds_two_values_that_pass_the_run_commands_check(cell, monkeypatch, sessions):  # noqa: F811
    key, app, _ = cell
    monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: BASE + "/upload")
    if sessions:
        monkeypatch.setenv(cloud_origin.UPLOAD_SESSIONS_ENV, "1")
    else:
        monkeypatch.delenv(cloud_origin.UPLOAD_SESSIONS_ENV, raising=False)

    reply = _run(app, lambda client: _tool(
        client, "save_source", {"title": "Board pack", "source_kind": "session", "upload": {"path": PATH}},
        _mcp_origin(key, LOGIN_A)))

    assert _is_send(reply["send"]), reply["send"]
    assert reply["send"]["url"] == BASE + "/upload"
    assert reply["send"]["ticket"].startswith(cloud_origin.TOKEN_PREFIX)
    assert scrubber.scrub_text(json.dumps(reply["send"]))[0] == json.dumps(reply["send"])


def test_the_served_sender_parses_and_carries_this_servers_caps(upload_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "70000")

    async def fetch():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=upload_env[-1]),
                                     base_url="https://capture.example") as client:
            return await client.get(upload_handoff.SENDER_PATH)
    served = asyncio.run(fetch())

    assert served.status_code == 200, served.text
    assert served.headers["content-type"].startswith("text/plain")
    assert served.headers["cache-control"] == "no-store"
    script = served.text
    assert script.startswith(upload_handoff.SENDER_MARKER + "\n")
    assert "70000" in script and str(upload_sessions.max_bytes_from_env()) in script
    for shell in SHELLS:
        assert _parses(shell, script), shell
