"""The `send` values of an `upload` call and the kept sender script.

The agent puts `send.url` and `send.ticket` in single quotes in the run command of the skill's upload block, so the
values must survive the reply's egress filter unchanged and hold only the characters that the run command admits.
The sender that an earlier release served stays for one release; its own proof is in `test_one_step_upload.py`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import subprocess

import httpx
import pytest
from _earlier_line import earlier_line
from exomem.governance import scrubber
from test_agent_upload_handoff import (  # noqa: F401 - `upload_env` is the fixture
    _mcp_client,
    _reply,
    upload_env,
)
from test_cloud_upload_bridge import (  # noqa: F401 - `cell` is the fixture
    LOGIN_A,
    TOKEN,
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


#: The digests that the earlier release's lines pin, measured on that release's `render_sender`.
EARLIER_SENDER_DIGESTS = {
    False: "58324b1266efd6e248469754cbc199bf06f4255b8b5a84662390979d87951a40",
    True: "cac7b1f13c734c10fb7c6389fb4c4f0de737c8426cdd5c7960e353ccbdde58d0",
}


@pytest.mark.parametrize("cloud", [False, True], ids=["personal", "cloud"])
def test_the_rendered_sender_still_matches_the_digest_that_the_earlier_releases_lines_pin(cloud):
    """Defect this prevents: a change to the sender or a constant it fills, which fails every earlier line at its check."""
    digest = hashlib.sha256(upload_handoff.render_sender(cloud=cloud).encode("utf-8")).hexdigest()

    assert digest == EARLIER_SENDER_DIGESTS[cloud]
    assert EARLIER_SENDER_DIGESTS[cloud] in earlier_line(
        {"url": "https://capture.example/upload", "ticket": "t"}, "/data/a.bin", cloud=cloud)


#: The key names that carried a command before, and the views the gateway's import and status pages gave.
COMMAND_KEYS = {"shell", "cli", "argv", "run", "recipe", "cli_argv", "argv_folder", "argv_zip"}
#: Fixed tool and shell names. An upload, download or import text may name a call such as `uploads.status`, never these.
COMMAND_TEXT = ("curl", "wget", "sh -c", "evermatter attach", "evermatter upload", "evermatter cloud", "evermatter import",
                "#!/bin")  # The CLI names are lower case: the product name in prose is `Evermatter Cloud`.


def _command_findings(node, where: str = "reply") -> list[str]:
    """Every key and text value at any depth that is a command: a key of `COMMAND_KEYS`, or text that names one."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in COMMAND_KEYS:
                found.append(f"{where}.{key}: key")
            found += _command_findings(value, f"{where}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found += _command_findings(value, f"{where}[{index}]")
    elif isinstance(node, str):
        found += [f"{where}: {fragment!r}" for fragment in COMMAND_TEXT if fragment in node]
    return found


def _is_data_only(reply: dict) -> bool:
    return not _command_findings(reply)


@pytest.mark.parametrize("lane", ["source", "evidence", "import"])
def test_every_personal_upload_reply_and_the_tool_text_hold_values_and_no_command(
        upload_env, monkeypatch, tmp_path, lane):  # noqa: F811
    """Defect this prevents: a command in a reply, an error or a tool's text, which the agent runs without review."""
    digest = hashlib.sha256(b"exact original\n").hexdigest()
    _serve_at(monkeypatch, BASE)

    async def calls():
        async with _mcp_client(upload_env, monkeypatch, tmp_path) as client:
            tools = [{"name": tool.name, "description": tool.description, "input": tool.model_dump(mode="json").get("inputSchema")}
                     for tool in await client.list_tools()]
            prepared = await _reply(client, "upload_files", {"lane": lane, "expected_sha256": digest})
            saved = await _reply(client, "save_source", {
                "title": "Board pack", "source_kind": "session", "upload": {"path": PATH}})
            # Refusals: a bad hash, and a large file that declares neither a hold nor an Evidence destination.
            refused = [await _reply(client, "upload_files", arguments) for arguments in (
                {"lane": lane, "expected_sha256": "not a digest"}, {"lane": lane, "size_bytes": 10**9, "filename": "a.bin"})]
            goals = [await _reply(client, "read_instructions", {"topic": topic})
                     for topic in ("upload_files", "save_source", "save_evidence", "download_files", "imports.file", "imports.scan",
                                       "imports.status", "uploads.status", "uploads.request", "inspect_memory",
                                       "manage_memory")]
            return tools, prepared, saved, refused, goals

    tools, prepared, saved, refused, goals = asyncio.run(calls())

    assert _is_send(prepared["send"]) and _is_send(saved["send"]), (prepared, saved)
    assert all("error" in reply for reply in refused), refused
    assert not [goal for goal in goals if "error" in goal], goals
    assert all(_is_data_only(part) for part in (prepared, saved, refused, tools, goals)), [
        finding for part in (prepared, saved, refused, tools, goals) for finding in _command_findings(part)]


@pytest.mark.parametrize("sessions", [False, True], ids=["sessions-off", "sessions-on"])
def test_every_cloud_upload_reply_holds_values_and_no_command(cell, monkeypatch, sessions):  # noqa: F811
    key, app, _ = cell
    monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: BASE + "/upload")
    monkeypatch.delenv(cloud_origin.UPLOAD_SESSIONS_ENV, raising=False)
    if sessions:
        monkeypatch.setenv(cloud_origin.UPLOAD_SESSIONS_ENV, "1")
    origin = _mcp_origin(key, LOGIN_A)
    digest = hashlib.sha256(b"exact original\n").hexdigest()

    async def calls(client):
        listed = await client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            headers={"accept": "application/json, text/event-stream", "content-type": "application/json",
                     "mcp-protocol-version": "2025-11-25", "authorization": f"Bearer {TOKEN}", **origin})
        return [listed.json()["result"]["tools"]] + [
            await _tool(client, "upload_files", {"lane": lane, "expected_sha256": digest}, origin)
            for lane in ("source", "evidence", "import")
        ] + [
            await _tool(client, "save_source", {
                "title": "Board pack", "source_kind": "session", "upload": {"path": PATH}}, origin),
            await _tool(client, "upload_files", {"lane": "source", "expected_sha256": "not a digest"}, origin),
            await _tool(client, "upload_files", {"lane": "source", "size_bytes": 10**9, "filename": "a.bin"}, origin),
            await _tool(client, "read_instructions", {"topic": "upload_files"}, origin),
            await _tool(client, "download_files", {"pages": ["Evidence/missing.pdf"]}, origin),
        ]

    replies = _run(app, calls)

    assert replies[0], "the cell lists tools"
    findings = [finding for reply in replies for finding in _command_findings(reply)]
    assert not findings, findings
    sends = [reply["send"] for reply in replies if isinstance(reply, dict) and "send" in reply]
    assert sends and all(_is_send(send) for send in sends), replies
    # No reply points at the kept sender: not its address, and not its digest.
    assert not [reply for reply in replies if any(
        needle in json.dumps(reply) for needle in (upload_handoff.SENDER_PATH, *EARLIER_SENDER_DIGESTS.values()))]
