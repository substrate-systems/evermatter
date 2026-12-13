"""The served send of an `upload` call: the sender script and the personal and Cloud lines.

An agent copies `send.shell` into its own shell, so the line must survive the reply's egress filter
unchanged, fit a tool call's command field, and parse in every POSIX shell an agent sandbox offers.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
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
from test_upload_sessions import _listening

from exomem import cloud_origin, upload_handoff, upload_sessions
from exomem.governance import scrubber

#: The budget's measure: a 64-character base URL and a 64-character path with a space, an apostrophe and a comma.
BASE = "https://capture." + "e" * 40 + ".example"
PATH = "/data/Board pack, client's copy/" + "q" * 28 + ".pdf"
#: A mixed-case run the egress scrubber treats as a secret unless the served line splits it.
RANDOM_SEGMENT = "Qx7Lm2Vb9Tr4Kp8Zw1Ns6Hd3Fj5Gc0Ya2Ue7IoP"

SHELLS = [name for name in ("dash", "bash") if shutil.which(name)]
needs_shell = pytest.mark.skipif(
    sys.platform == "win32" or not SHELLS or shutil.which("curl") is None,
    reason="the reply's send is a POSIX shell line that runs curl",
)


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


def test_the_personal_line_fits_one_command_with_no_placeholder(upload_env, monkeypatch, tmp_path):  # noqa: F811
    assert len(BASE) == 64 and len(PATH) == 64
    _serve_at(monkeypatch, BASE)

    reply = _save_source_over_mcp(upload_env, monkeypatch, tmp_path, PATH)

    line = reply["send"]["shell"]
    assert len(line) <= 850, len(line)
    # The agent runs the line as given: nothing in it is left for the agent to fill.
    assert not re.search(r"<[a-z_ ]+>", line), line
    # The ticket and the sender's digest are the line's only long hex runs, and each stays at 64 characters.
    assert max(len(run) for run in re.findall("[0-9a-f]+", line)) <= 64, line
    for shell in SHELLS:
        assert _parses(shell, line), (shell, line)


@pytest.mark.parametrize("sessions", [False, True], ids=["inline", "sender"])
def test_the_cloud_line_fits_its_logic_budget(cell, monkeypatch, sessions):  # noqa: F811
    key, app, _ = cell
    monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: BASE + "/upload")
    # A cell with its session switch on serves the sender line, which names the ticket's folder and fetches.
    if sessions:
        monkeypatch.setenv(cloud_origin.UPLOAD_SESSIONS_ENV, "1")
    else:
        monkeypatch.delenv(cloud_origin.UPLOAD_SESSIONS_ENV, raising=False)

    reply = _run(app, lambda client: _tool(
        client, "save_source", {"title": "Board pack", "source_kind": "session", "upload": {"path": PATH}},
        _mcp_origin(key, LOGIN_A)))

    line = reply["send"]["shell"]
    # A cell without sessions keeps the inline line, which fetches no sender.
    assert (upload_handoff.SENDER_PATH in line) is sessions, line
    # Only a gateway change shortens the gateway's route token, so the budget counts the rest.
    [token] = re.findall(r"T='([^']+)'", line)
    assert len(line) - len(token) <= 1250, len(line) - len(token)
    for shell in SHELLS:
        assert _parses(shell, line), (shell, line)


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


def _run_served(line: str, shell: str, tmp_path: Path) -> tuple[int, str]:
    """Run the line as an agent would in `shell`; the sender it fetches runs under the same shell as `sh`."""
    tools = tmp_path / f"{shell}-bin"
    tools.mkdir(exist_ok=True)
    if not (tools / "sh").exists():
        (tools / "sh").symlink_to(shutil.which(shell))
    env = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "TMPDIR": str(tmp_path)}
    done = subprocess.run([shell, "-c", line], capture_output=True, text=True, timeout=120, env=env)
    return done.returncode, done.stdout + done.stderr


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_path_the_scrubber_would_rewrite_reaches_the_line_intact_and_saves(
        upload_env, monkeypatch, tmp_path, shell):  # noqa: F811
    # The segment is one the egress filter rewrites when it stands alone.
    assert scrubber.scrub_text(f"/data/{RANDOM_SEGMENT}/x")[1]
    payload = b"board pack bytes \x00\xff\n"
    folder = tmp_path / RANDOM_SEGMENT
    folder.mkdir()
    file = folder / "it's a, b.bin"
    file.write_bytes(payload)

    with _listening(upload_env[-1]) as listener:
        _serve_at(monkeypatch, "http://{}:{}".format(*listener))
        reply = _save_source_over_mcp(upload_env, monkeypatch, tmp_path, str(file))
        rc, output = _run_served(reply["send"]["shell"], shell, tmp_path)

    assert rc == 0, output
    assert output.splitlines()[0] == "Saved Board pack.", output
    digest = hashlib.sha256(payload).hexdigest()
    stored = [p for p in upload_env[0].rglob("*")
              if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert stored, output
