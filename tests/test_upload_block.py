"""The packaged upload block, run as an agent runs it: real `sh`, real `curl`, a real loopback server.

Each test copies the block from the built skill text into the sandbox's private file and runs the skill's run command
with the values of a real upload reply, so the shipped bytes are what these tests prove.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import shutil
import stat
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from _upload_block import Sandbox, Wire, built, curl_wrapper
from test_agent_upload_handoff import (  # noqa: F401 - `upload_env` is the fixture
    _mcp_client,
    _reply,
    upload_env,
)
from test_cloud_upload_bridge import _configure_cell, _run, _tool
from test_cloud_upload_sessions import (
    CONTRACT,
    _ContractGateway,
    _mcp,
    _serving,
    plain_cell,  # noqa: F401 - a fixture
    session_cell,  # noqa: F401 - a fixture
)
from test_upload_sessions import _listening

from evermatter import (
    cloud_origin,
    commands,
    public_tools,
    server,
    server_transfer,
    upload_handoff,
    upload_sessions,
    upload_tokens,
)
from evermatter.governance import principal

SHELLS = [name for name in ("dash", "bash") if shutil.which(name)]
needs_shell = pytest.mark.skipif(
    sys.platform == "win32" or not SHELLS or shutil.which("curl") is None,
    reason="the upload block is POSIX sh and curl",
)
NOT_KNOWN = upload_handoff.SENT_UNKNOWN
SAVED = "Saved Held recording."
KIB = 1024
MIB = 1024 * KIB
# Exit codes of the block, as its reference names them.
TOOK, NOT_KEPT, STOPPED, UNREACHED, TOO_LARGE = 0, 1, 2, 3, 4


def _ask(upload_env, monkeypatch, tmp_path, tool, arguments):  # noqa: F811
    async def call():
        async with _mcp_client(upload_env, monkeypatch, tmp_path) as client:
            return await _reply(client, tool, arguments)
    return asyncio.run(call())


def _payload(size: int) -> bytes:
    """Bytes that differ part to part, so a part sent at the wrong offset breaks the digest."""
    return b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(size // 32 + 1))[:size]


def _stored(vault, payload: bytes | str):
    """The files in `vault` whose bytes hash to the digest, or to the digest of `payload`."""
    digest = payload if isinstance(payload, str) else hashlib.sha256(payload).hexdigest()
    return [p for p in vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]


def _body(output: str) -> dict:
    return json.loads(output)


@contextmanager
def _personal(upload_env, monkeypatch, tmp_path, *, shell="dash", server_one=None, part=None, block_one=None,  # noqa: F811
              ttl=None):
    """A loopback personal server behind a `Wire`, and the sandbox that runs the block against it.

    `server_one` is the server's one-request limit, `block_one` the limit that the built block carries, and `part`
    the part size on both sides; a test sets them apart to stand for a server whose limit is below the packaged one.
    """
    if server_one is not None:
        monkeypatch.setenv(upload_sessions.SINGLE_REQUEST_ENV, str(server_one))
    if part is not None:
        monkeypatch.setattr(upload_sessions, "PART_BYTES", part)
    if block_one is not None:
        monkeypatch.setattr(upload_sessions, "DEFAULT_SINGLE_REQUEST_BYTES", block_one)
    if ttl is not None:
        monkeypatch.setattr(upload_tokens, "DEFAULT_TTL", ttl)
    wire = Wire(upload_env[-1])
    sandbox = Sandbox(tmp_path, shell)
    with _listening(wire) as listener:
        base = "http://{}:{}".format(*listener)
        monkeypatch.setattr(upload_handoff, "personal_base", lambda base_url=None: base)

        def save(file):
            return _ask(upload_env, monkeypatch, tmp_path, "save_source", {
                "title": "Held recording", "source_kind": "session", "upload": {"path": str(file)}})

        def files(file, **arguments):
            data = file.read_bytes()
            return _ask(upload_env, monkeypatch, tmp_path, "upload_files", {
                "expected_sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data),
                "filename": file.name, **arguments})

        yield SimpleNamespace(wire=wire, sandbox=sandbox, base=base, save=save, files=files, vault=upload_env[0])


# One request, and the parts that a 413 or a size sends instead.

@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_small_file_goes_in_one_request_and_prints_the_servers_answer(upload_env, monkeypatch, tmp_path, shell):  # noqa: F811
    payload = b"recording bytes \x00\xff\n"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)

    with _personal(upload_env, monkeypatch, tmp_path, shell=shell) as server:
        rc, output = server.sandbox.send(server.save(file), file)

    assert rc == TOOK, output
    assert _body(output)["outcome"] == SAVED
    assert _stored(server.vault, payload)
    assert server.wire.log == [("POST", "/upload")]


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_file_below_the_packaged_limit_goes_in_parts_after_the_servers_lower_limit_refuses_it(
        upload_env, monkeypatch, tmp_path, shell):  # noqa: F811
    payload = _payload(40 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)

    with _personal(upload_env, monkeypatch, tmp_path, shell=shell, server_one=16 * KIB, part=16 * KIB) as server:
        rc, output = server.sandbox.send(server.save(file), file)

    assert rc == TOOK, output
    assert _body(output)["outcome"] == SAVED
    assert _stored(server.vault, payload)
    # The refused request restored the ticket, so the same ticket opened the session.
    assert server.wire.log[:2] == [("POST", "/upload"), ("POST", upload_sessions.SESSIONS_PATH)]
    assert server.wire.count("PATCH", Wire.SESSION) == 3


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_file_above_the_packaged_limit_goes_straight_to_parts(upload_env, monkeypatch, tmp_path, shell):  # noqa: F811
    payload = _payload(40 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)

    with _personal(upload_env, monkeypatch, tmp_path, shell=shell, server_one=16 * KIB, block_one=16 * KIB,
                   part=16 * KIB) as server:
        rc, output = server.sandbox.send(server.save(file), file)

    assert rc == TOOK, output
    assert _stored(server.vault, payload)
    assert ("POST", "/upload") not in server.wire.log


@needs_shell
def test_a_resumable_ticket_sends_a_small_file_in_parts(upload_env, monkeypatch, tmp_path):  # noqa: F811
    payload = _payload(1024 * KIB)
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)

    with _personal(upload_env, monkeypatch, tmp_path, server_one=256 * KIB, part=512 * KIB) as server:
        reply = server.files(file, lane="evidence")
        assert reply["send"]["ticket"].startswith(upload_handoff.RESUMABLE_PREFIX), reply
        # The block's packaged limit is above this file: the ticket's prefix alone chooses parts.
        rc, output = server.sandbox.send(reply, file, "evidence", file.name)

    assert rc == TOOK, output
    assert ("POST", "/upload") not in server.wire.log
    assert server.wire.count("PATCH", Wire.SESSION) == 2


# Parts: a cut, a resume, and the refusals around them.

def _cut_tools(tmp_path, flag):
    """A `curl` that loses every part past the first while `flag` exists, as a dropped link does."""
    return curl_wrapper(tmp_path / "tools", f'[ ! -f "{flag}" ] || for a in "$@"; do case $a in '
                        f'"Upload-Offset: "[1-9]*) exit 28 ;; esac; done')


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_cut_send_resumes_after_its_ticket_expired_with_no_second_create(upload_env, monkeypatch, tmp_path, shell):  # noqa: F811
    payload = _payload(64 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)
    flag = tmp_path / "cut"
    flag.touch()
    tools = _cut_tools(tmp_path, flag)

    with _personal(upload_env, monkeypatch, tmp_path, shell=shell, block_one=16 * KIB, part=16 * KIB, ttl=10) as server:
        reply = server.save(file)
        rc, output = server.sandbox.send(reply, file, extra_path=tools)
        assert rc == NOT_KEPT and output.splitlines() == [NOT_KNOWN], output
        assert server.wire.count("POST", upload_sessions.SESSIONS_PATH) == 1
        sent_before = server.wire.count("PATCH", Wire.SESSION)
        # The ticket's short life is over, so only the kept session can take the rest.
        time.sleep(11)
        flag.unlink()
        rc, output = server.sandbox.send(reply, file, extra_path=tools)

    assert rc == TOOK, output
    assert _body(output)["outcome"] == SAVED
    assert server.wire.count("POST", upload_sessions.SESSIONS_PATH) == 1
    # The first run sent one part and lost the second twice; the rerun sent the three that the server did not hold.
    assert server.wire.count("PATCH", Wire.SESSION) - sent_before == 3
    assert _stored(server.vault, payload)
    assert not (server.sandbox.record(reply["send"]["ticket"]) / "lock").exists()


@needs_shell
@pytest.mark.parametrize("change", ["prefix", "size"])
def test_a_cut_send_of_a_changed_file_stops_before_any_byte_moves(upload_env, monkeypatch, tmp_path, change):  # noqa: F811
    payload = _payload(64 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)
    flag = tmp_path / "cut"
    flag.touch()
    tools = _cut_tools(tmp_path, flag)

    with _personal(upload_env, monkeypatch, tmp_path, block_one=16 * KIB, part=16 * KIB) as server:
        reply = server.save(file)
        server.sandbox.send(reply, file, extra_path=tools)
        flag.unlink()
        file.write_bytes(bytes((payload[0] ^ 0xff,)) + payload[1:] if change == "prefix" else payload + b"\0")
        patches = server.wire.count("PATCH", Wire.SESSION)
        rc, output = server.sandbox.send(reply, file, extra_path=tools)
        assert rc == STOPPED and output.splitlines() == ["Not kept this time: the file changed."], output
        assert server.wire.count("PATCH", Wire.SESSION) == patches
        file.write_bytes(payload)
        rc, output = server.sandbox.send(reply, file, extra_path=tools)

    assert rc == TOOK, output
    assert _stored(server.vault, payload)


@needs_shell
def test_a_second_run_while_the_first_still_runs_waits_for_it(upload_env, monkeypatch, tmp_path):  # noqa: F811
    payload = _payload(40 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)
    slow = curl_wrapper(tmp_path / "tools", 'for a in "$@"; do [ "$a" = PATCH ] && sleep 3; done')

    with _personal(upload_env, monkeypatch, tmp_path, block_one=16 * KIB, part=16 * KIB) as server:
        reply = server.save(file)
        server.sandbox.install()
        first = server.sandbox.start(server.sandbox.command(reply["send"]["url"], reply["send"]["ticket"], file),
                                     extra_path=slow)
        time.sleep(1.5)
        rc, output = server.sandbox.send(reply, file, extra_path=slow)
        first_output = first.communicate(timeout=120)[0]

    assert (rc, output.splitlines()) == (NOT_KEPT, ["This upload is already running; wait for it to finish."]), output
    assert first.returncode == TOOK and _body(first_output)["outcome"] == SAVED, first_output
    assert len(_stored(server.vault, payload)) == 1


@needs_shell
def test_a_refused_part_prints_the_servers_answer_and_exits_1(upload_env, monkeypatch, tmp_path):  # noqa: F811
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(40 * KIB))
    answer = json.dumps({"outcome": "Evermatter refused this part."}).encode()

    with _personal(upload_env, monkeypatch, tmp_path, block_one=16 * KIB, part=16 * KIB) as server:
        server.wire.answers["PATCH", Wire.SESSION] = (409, {"content-type": "application/json"}, answer)
        rc, output = server.sandbox.send(server.save(file), file)

    assert rc == NOT_KEPT, output
    assert _body(output) == {"outcome": "Evermatter refused this part."}


@needs_shell
def test_an_unreachable_host_exits_3_before_any_byte_moves(upload_env, monkeypatch, tmp_path):  # noqa: F811
    import socket

    file = tmp_path / "recording.bin"
    file.write_bytes(b"bytes")
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{closed.getsockname()[1]}/upload"

    with _personal(upload_env, monkeypatch, tmp_path) as server:
        reply = server.save(file)
        rc, output = server.sandbox.send({"send": {**reply["send"], "url": url}}, file)

    assert (rc, output.splitlines()) == (UNREACHED, ["Could not reach Evermatter."]), output
    assert not _stored(server.vault, b"bytes")


@contextmanager
def _recorder(status=404, location=None):
    """A loopback host that notes the path of each request it gets and answers `status`."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(self.path)
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()
        server.server_close()


@needs_shell
@pytest.mark.parametrize("trap", ["range", "redirect", "proxy", "settings"])
def test_the_file_and_the_ticket_go_to_one_address_only(upload_env, monkeypatch, tmp_path, trap):  # noqa: F811
    file = tmp_path / "recording.bin"
    file.write_bytes(b"bytes")
    for name in ("no_proxy", "NO_PROXY", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    with (_personal(upload_env, monkeypatch, tmp_path) as server, _recorder() as (elsewhere, leaked),
          _recorder(307, f"{elsewhere}/upload") as (address, seen)):
        url = f"{address}/[1-3]/upload" if trap == "range" else f"{address}/upload"
        if trap == "redirect":
            (server.sandbox.home / ".curlrc").write_text("location\n")
        if trap == "settings":
            (server.sandbox.home / ".curlrc").write_text(f'url = "{elsewhere}/upload"\nverbose\n')
        if trap == "proxy":
            monkeypatch.setenv("http_proxy", elsewhere)
        reply = server.save(file)
        rc, output = server.sandbox.send({"send": {**reply["send"], "url": url}}, file)

    assert rc != TOOK, output
    assert (len(seen), leaked) == (1, [])
    assert reply["send"]["ticket"] not in output


@needs_shell
@pytest.mark.parametrize("status", [403, 404])
def test_a_file_whose_parts_are_refused_goes_in_one_request(upload_env, monkeypatch, tmp_path, status):  # noqa: F811
    payload = _payload(40 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)

    # The block's packaged limit is lower than this server's, as the block's is for a file of 20 MiB beside 100 MiB.
    with _personal(upload_env, monkeypatch, tmp_path, block_one=16 * KIB, server_one=1024 * KIB) as server:
        server.wire.answers["POST", upload_sessions.SESSIONS_PATH] = (status, {}, b'{"outcome":"No parts here."}')
        rc, output = server.sandbox.send(server.save(file), file)

    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    assert _stored(server.vault, payload)
    assert server.wire.log == [("POST", upload_sessions.SESSIONS_PATH), ("POST", "/upload")]


@needs_shell
@pytest.mark.parametrize("refusal", ["no-parts", "not-the-owner", "session-limit"])
def test_a_file_above_the_servers_limit_exits_4_when_parts_cannot_take_it(upload_env, monkeypatch, tmp_path, refusal):  # noqa: F811
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(40 * KIB))

    with _personal(upload_env, monkeypatch, tmp_path, block_one=16 * KIB, server_one=24 * KIB) as server:
        status = {"no-parts": 404, "not-the-owner": 403, "session-limit": 413}[refusal]
        server.wire.answers["POST", upload_sessions.SESSIONS_PATH] = (status, {}, b'{"outcome":"Not kept: too large."}')
        rc, output = server.sandbox.send(server.save(file), file)

    assert rc == TOO_LARGE, output
    # The block prints the answer that ended the send: the create's own, or the one request's 413 after a 404.
    assert _body(output)["outcome"].startswith("Not "), output
    assert not _stored(server.vault, file.read_bytes())


@needs_shell
def test_a_resumable_ticket_whose_create_answers_413_exits_4(upload_env, monkeypatch, tmp_path):  # noqa: F811
    """The server refused the only route a resumable ticket has, so the block exits 4 with the create's own answer."""
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(1024 * KIB))

    with _personal(upload_env, monkeypatch, tmp_path, server_one=256 * KIB, part=512 * KIB) as server:
        reply = server.files(file, lane="evidence")
        assert reply["send"]["ticket"].startswith(upload_handoff.RESUMABLE_PREFIX), reply
        server.wire.answers["POST", upload_sessions.SESSIONS_PATH] = (413, {}, b'{"outcome":"Not kept: too large."}')
        rc, output = server.sandbox.send(reply, file, "evidence", file.name)

    assert rc == TOO_LARGE, output
    assert _body(output) == {"outcome": "Not kept: too large."}, output
    assert server.wire.log == [("POST", upload_sessions.SESSIONS_PATH)], server.wire.log


# What the block checks before it runs and before a byte moves.

@needs_shell
@pytest.mark.parametrize("copy", ["crlf", "trailing-blank-lines", "both"])
def test_a_block_file_with_other_line_endings_or_extra_blank_lines_still_runs(upload_env, monkeypatch, tmp_path, copy):  # noqa: F811
    from evermatter import upload_block

    payload = b"recording bytes\n"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)

    with _personal(upload_env, monkeypatch, tmp_path) as server:
        block = upload_block.block(server.sandbox.markdown)
        server.sandbox.install(block + ("" if copy == "crlf" else "\n\n\n"),
                               newline="\n" if copy == "trailing-blank-lines" else "\r\n")
        rc, output = server.sandbox.send(server.save(file), file)

    assert rc == TOOK and _body(output)["outcome"] == SAVED, output


@needs_shell
def test_a_stale_block_file_is_not_run_and_a_fresh_copy_is(upload_env, monkeypatch, tmp_path):  # noqa: F811
    from evermatter import upload_block

    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")

    with _personal(upload_env, monkeypatch, tmp_path) as server:
        reply = server.save(file)
        stale = upload_block.block(server.sandbox.markdown).replace("PART=", "PART=1", 1)
        server.sandbox.install(stale)
        first = server.sandbox.send(reply, file)
        second = server.sandbox.send(reply, file)
        nothing_sent = list(server.wire.log)
        server.sandbox.install()
        third = server.sandbox.send(reply, file)

    # The run command keeps the block's text from running, each time, and sends nothing.
    assert first == second == (5, "Upload block mismatch.\n")
    assert nothing_sent == []
    assert third[0] == TOOK and _body(third[1])["outcome"] == SAVED


@needs_shell
def test_two_skill_versions_on_one_machine_both_keep_uploading(upload_env, monkeypatch, tmp_path):  # noqa: F811
    from evermatter import upload_block

    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")
    other = built(("```sh upload-block\n", "```sh upload-block\n# another version\n"))

    with _personal(upload_env, monkeypatch, tmp_path) as server:
        box = server.sandbox
        ours, results = box.markdown, []
        # Each assistant sets up once, when it first sends, and never again.
        for markdown in (ours, other, ours, other):
            box.markdown = markdown
            file.write_bytes(file.read_bytes() + b"more\n")
            results.append(box.send(server.save(file), file))

    assert [(rc, _body(output)["outcome"]) for rc, output in results] == [(TOOK, SAVED)] * 4
    # Each version's own copy instruction names the file that its two run commands read.
    for markdown in (ours, other):
        assert markdown.count(f"upload-block-{upload_block.digest(markdown)[:12]}.sh") == 4


@needs_shell
def test_a_sandbox_without_a_hash_tool_runs_nothing(upload_env, monkeypatch, tmp_path):  # noqa: F811
    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "tr").symlink_to(shutil.which("tr"))

    with _personal(upload_env, monkeypatch, tmp_path) as server:
        reply = server.save(file)
        server.sandbox.install()
        command = server.sandbox.command(reply["send"]["url"], reply["send"]["ticket"], file)
        rc, output = server.sandbox.run(command, only_path=str(bare))

    assert (rc, output.splitlines()) == (STOPPED, ["Not kept this time: this sandbox has no sha256sum or shasum."]), output
    assert server.wire.log == []


NOT_COPIED = ("Not kept this time: the address or the ticket was not copied exactly. Copy both again from the same reply, "
              "character for character, and run the command once more.")


def _miscopied(ticket: str, mistake: str) -> str:
    """`ticket` with one mistake in the middle of its nonce, as an assistant copies it."""
    at = len(ticket) - upload_handoff.NONCE_CHARS // 2
    wrong = {"missing character": "", "no hexadecimal digit": "g", "another digit": "1" if ticket[at] == "0" else "0"}
    return ticket[:at] + wrong[mistake] + ticket[at + 1:]


def _sent_with_a_mistake(sandbox, reply, file, mistake):
    """The command with a wrong copy of the ticket, then the same command with the exact one."""
    wrong = {"send": {**reply["send"], "ticket": _miscopied(reply["send"]["ticket"], mistake)}}
    rc, output = sandbox.send(wrong, file)
    if mistake == "another digit":
        answer = _body(output)
        assert rc == NOT_KEPT and answer["reason"] == upload_handoff.REFUSED_CLAIM_REASON, output
        assert "Compare the ticket with the reply first" in answer["reason"]
    else:
        assert (rc, output.strip()) == (STOPPED, NOT_COPIED)
    return sandbox.send(reply, file)


MISTAKES = ["missing character", "no hexadecimal digit", "another digit"]


@needs_shell
@pytest.mark.parametrize("mistake", MISTAKES)
def test_a_ticket_copied_with_a_mistake_says_so_and_the_exact_one_still_saves(
        upload_env, monkeypatch, tmp_path, mistake):  # noqa: F811
    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")
    with _personal(upload_env, monkeypatch, tmp_path) as server:
        rc, output = _sent_with_a_mistake(server.sandbox, server.save(file), file, mistake)
    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    assert _stored(server.vault, b"recording bytes\n")
    assert server.wire.count("POST", "/upload") == (2 if mistake == "another digit" else 1)


@needs_shell
@pytest.mark.parametrize("bad", ["url", "ticket", "lane", "path"])
def test_a_value_with_shell_syntax_stops_the_block_before_any_byte_moves(upload_env, monkeypatch, tmp_path, bad):  # noqa: F811
    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")
    planted = tmp_path / "planted"

    with _personal(upload_env, monkeypatch, tmp_path) as server:
        reply = server.save(file)
        send, more = dict(reply["send"]), []
        attack = f"$(touch {planted})"
        if bad == "url":
            send["url"] += f";{attack}"
        elif bad == "ticket":
            send["ticket"] += f";{attack}"
        elif bad == "lane":
            more = [f"source;{attack}"]
        else:
            file = tmp_path / f"missing;{attack}"
        rc, output = server.sandbox.send({"send": send}, file, *more)

    assert rc == STOPPED and output.startswith("Not kept this time:"), output
    assert not planted.exists() and server.wire.log == []


@needs_shell
def test_a_new_upload_folder_drops_the_setgid_bit_of_its_parent(tmp_path):
    sandbox = Sandbox(tmp_path)
    sandbox.tmp.chmod(0o2700)
    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")
    ticket = upload_handoff.TOKEN_PREFIX + "a" * upload_handoff.NONCE_CHARS
    with _recorder(status=201) as (base, seen):
        rc, output = sandbox.send({"send": {"url": base + "/upload", "ticket": ticket}}, file)

    assert rc == TOOK, output
    assert seen == ["/upload"]
    assert stat.S_IMODE(sandbox.record(ticket).stat().st_mode) == 0o700


@needs_shell
@pytest.mark.parametrize("folder", ["link", "open-mode"])
def test_a_private_folder_that_is_not_the_users_own_is_not_used(upload_env, monkeypatch, tmp_path, folder):  # noqa: F811
    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)

    with _personal(upload_env, monkeypatch, tmp_path) as server:
        reply = server.save(file)
        private = server.sandbox.record(reply["send"]["ticket"])
        if folder == "link":
            private.symlink_to(elsewhere)
        else:
            private.mkdir(mode=0o755)
            private.chmod(0o755)
        rc, output = server.sandbox.send(reply, file)

    assert (rc, output.splitlines()) == (STOPPED, ["Not kept this time: the private folder is not safe."]), output
    assert server.wire.log == [] and not list(elsewhere.iterdir())


def _state_spy(tmp_path):
    """A `curl` that copies the block's private `state` record before each call, so a test can read the secret."""
    copy = tmp_path / "state-copy"
    return curl_wrapper(tmp_path / "tools", f'[ ! -f state ] || cp state "{copy}"'), copy


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_settled_upload_leaves_no_session_secret_in_its_private_folder(upload_env, monkeypatch, tmp_path, shell):  # noqa: F811
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(40 * KIB))
    tools, copy = _state_spy(tmp_path)

    with _personal(upload_env, monkeypatch, tmp_path, shell=shell, block_one=16 * KIB, part=16 * KIB) as server:
        reply = server.save(file)
        rc, output = server.sandbox.send(reply, file, extra_path=tools)
        private = server.sandbox.record(reply["send"]["ticket"])
        files = [p for p in private.rglob("*") if p.is_file()]

    assert rc == TOOK, output
    assert server.wire.count("POST", upload_sessions.SESSIONS_PATH) == 1
    # The spy copied the record while the session lived: its second line is the session's secret.
    secret = copy.read_text().splitlines()[1]
    assert secret and not (private / "state").exists()
    assert [p.name for p in files if secret in p.read_text(errors="replace")] == [], files


@needs_shell
@pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="the process listing is read from /proc")
def test_the_ticket_and_the_secret_never_reach_a_process_listing_or_the_tools_environment(upload_env, monkeypatch, tmp_path):  # noqa: F811
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(40 * KIB))
    arguments, listing, environment = (tmp_path / name for name in ("tool-arguments", "listing", "environment"))
    # Each `curl` records its own arguments, its environment and every process's command line, which is what
    # `ps` shows to every user: the block's own `sh -c`, with its URL and path, is among them.
    spy = curl_wrapper(tmp_path / "tools", (
        f'[ ! -f state ] || cp state "{tmp_path / "state-copy"}"\n'
        f'printf "%s\\n" "$@" >> "{arguments}"\n'
        f'env >> "{environment}"\n'
        f'for p in /proc/[0-9]*; do tr "\\0" " " <"$p/cmdline" 2>/dev/null; echo; done >> "{listing}"'))

    with _personal(upload_env, monkeypatch, tmp_path, block_one=16 * KIB, part=16 * KIB) as server:
        reply = server.save(file)
        # The client feeds the command through stdin, so the one process that could show the ticket is the block's `sh`.
        rc, output = server.sandbox.send(reply, file, extra_path=spy, stdin=True)
    # The secret is the second line of the record that each call copied while the session lived.
    secret = (tmp_path / "state-copy").read_text().splitlines()[1]

    assert rc == TOOK, output
    ticket = reply["send"]["ticket"]
    tools_arguments = arguments.read_text()
    assert ticket.split(":", 1)[1] not in tools_arguments and secret not in tools_arguments
    assert "Authorization" not in tools_arguments and upload_sessions.SECRET_HEADER not in tools_arguments
    # The block's own `sh` is in the listing, with its URL and the file's path, and neither it nor any other
    # process shows the ticket or the secret.
    seen = listing.read_text()
    assert f"evermatter {reply['send']['url']} {file}" in seen
    assert ticket not in seen and ticket.split(":", 1)[-1] not in seen and secret not in seen
    # The block unsets `T` once it has read it, so no tool it starts inherits the ticket.
    assert ticket not in environment.read_text() and secret not in environment.read_text()
    assert not [line for line in environment.read_text().splitlines() if line.startswith("T=")]


# No word of the run command comes from a reply except the shape-checked `url` and `ticket`.

@needs_shell
def test_a_reply_whose_lane_holds_a_command_runs_nothing_because_the_agents_own_lane_is_sent(upload_env, monkeypatch, tmp_path):  # noqa: F811
    payload = _payload(40 * KIB)
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)
    planted = tmp_path / "planted"
    hostile_lane = f"evidence'; touch {planted}; '"

    with _personal(upload_env, monkeypatch, tmp_path, server_one=16 * KIB, block_one=16 * KIB, part=16 * KIB) as server:
        reply = {**server.files(file, lane="evidence"), "lane": hostile_lane}
        send = reply["send"]
        # The skill's text sends the lane that the agent passed to `upload_files`, so the reply's lane is never a word.
        command = server.sandbox.command(send["url"], send["ticket"], file, "evidence", file.name)
        assert hostile_lane not in command and str(planted) not in command
        server.sandbox.install()
        rc, output = server.sandbox.run(command)
        assert rc == TOOK, output
        assert not planted.exists()

        # Control: an agent that copied the reply's lane into its command would run the planted command, before the
        # block starts, which is why the skill never takes it from the reply.
        copied = server.sandbox.command(send["url"], send["ticket"], file, "LANE").replace("LANE", f"'{hostile_lane}'")
        server.sandbox.run(copied)
        assert planted.exists()


@needs_shell
def test_the_run_command_keeps_its_variables_and_the_ticket_out_of_the_agents_shell(upload_env, monkeypatch, tmp_path):  # noqa: F811
    file = tmp_path / "note.txt"
    file.write_bytes(_payload(KIB))

    with _personal(upload_env, monkeypatch, tmp_path) as server:
        reply = server.save(file)
        server.sandbox.install()
        command = server.sandbox.command(reply["send"]["url"], reply["send"]["ticket"], file)
        rc, output = server.sandbox.run(f'f=mine; s=mine; h=mine\n{command}\necho "after $f $s $h ${{T-unset}} $?"')

    assert output.splitlines()[-1] == "after mine mine mine unset 0", output


def test_no_send_step_names_a_lane_or_a_file_name_for_the_agents_command(upload_env):  # noqa: F811
    vault, who, *_ = upload_env
    names = {"source": "a-chosen-name.pdf", "evidence": "another-name.pdf", "import": "third-name.zip"}
    for lane, filename in names.items():
        wire = public_tools.UploadFiles(lane=lane, expected_sha256="ab" * 32, size_bytes=1024, filename=filename)
        _, request = public_tools._upload_files(wire.model_dump(exclude_none=True), None)
        with principal.request_scope(who):
            reply = commands.op_transfer_artifact(vault, **request)
        steps = [step for step in reply["next"] if step["step"] == "send"]
        assert len(steps) == 1, reply["next"]
        assert f"`{lane}`" not in steps[0]["text"] and filename not in steps[0]["text"], steps[0]["text"]
        # The reply may come from `upload_files` or from `transfer_artifact`, so the step names neither tool.
        assert "that you asked for in this call" in steps[0]["text"] and "upload_files" not in steps[0]["text"]
    items = [{"filename": f"{name}.pdf", "size_bytes": 1024, "expected_sha256": "ab" * 32} for name in ("one", "two")]
    with principal.request_scope(who):
        batch = commands.op_transfer_artifact(vault, operation="upload", lane="evidence", batch=items)
    [step] = [step for step in batch["next"] if step["step"] == "send"]
    assert "that you asked for in this call" in step["text"] and "upload_files" not in step["text"], step["text"]


# The ticket picks the route: the block opens a session only where the ticket's claim may open one.

LANE_PATHS = ["upload_files", "upload_files-batch", "upload_files-import", "transfer_artifact"]


def _lane_reply(server, upload_env, monkeypatch, tmp_path, path, file):  # noqa: F811
    """The reply of one upload path whose ticket has a lane, and the lane and name its caller asked for."""
    data = file.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if path == "upload_files":
        return server.files(file, lane="evidence"), "evidence"
    if path == "upload_files-import":
        return server.files(file, lane="import"), "import"
    if path == "upload_files-batch":
        reply = _ask(upload_env, monkeypatch, tmp_path, "upload_files", {"lane": "evidence", "uploads": [
            {"filename": file.name, "size_bytes": len(data), "expected_sha256": digest}]})
        return {"send": reply["tickets"][0]["send"]}, "evidence"
    with principal.request_scope(upload_env[1]):
        reply = commands.op_transfer_artifact(
            upload_env[0], operation="upload", lane="evidence", hold=True, expected_sha256=digest,
            size_bytes=len(data), filename=file.name)
    return reply, "evidence"


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_ticket_with_a_lane_goes_in_one_request_on_a_server_whose_limit_is_above_the_packaged_one(
        upload_env, monkeypatch, tmp_path, shell):  # noqa: F811
    """Defect: the block chose parts by its packaged size, and the session claim refuses a ticket with a lane."""
    payload = _payload(40 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)

    with _personal(upload_env, monkeypatch, tmp_path, shell=shell, server_one=64 * KIB, block_one=16 * KIB,
                   part=16 * KIB) as server:
        reply = server.files(file, lane="evidence")
        assert not reply["send"]["ticket"].startswith(upload_handoff.RESUMABLE_PREFIX), reply
        rc, output = server.sandbox.send(reply, file, "evidence", file.name)

    assert rc == TOOK, output
    assert server.wire.log == [("POST", "/upload")], server.wire.log
    assert _body(output)["file"], output


@needs_shell
@pytest.mark.parametrize("path", LANE_PATHS)
def test_a_ticket_with_a_lane_opens_no_session_on_any_upload_path(upload_env, monkeypatch, tmp_path, path):  # noqa: F811
    """The block opens a session only for a ticket whose claim may open one; these tickets' claims refuse it."""
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(40 * KIB))

    with _personal(upload_env, monkeypatch, tmp_path, server_one=64 * KIB, block_one=16 * KIB, part=16 * KIB) as server:
        reply, lane = _lane_reply(server, upload_env, monkeypatch, tmp_path, path, file)
        assert not reply["send"]["ticket"].startswith(upload_handoff.RESUMABLE_PREFIX), reply
        rc, output = server.sandbox.send(reply, file, lane, file.name)

    assert rc == TOOK, output
    assert server.wire.log == [("POST", "/upload")], server.wire.log


def _sizeless_reply(upload_env, monkeypatch, tmp_path, path, file):  # noqa: F811
    """The reply of a call that issues a ticket with a lane and no declared size: the ticket keeps the default limit."""
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    if path == "upload_files":
        return _ask(upload_env, monkeypatch, tmp_path, "upload_files", {"lane": "evidence", "expected_sha256": digest})
    # The call that `read_instructions` gives for a local client's file.
    with principal.request_scope(upload_env[1]):
        return commands.op_transfer_artifact(
            upload_env[0], operation="upload", lane="evidence", hold=True, expected_sha256=digest)


@needs_shell
@pytest.mark.parametrize("path", ["upload_files", "transfer_artifact"])
def test_a_ticket_with_a_lane_and_no_size_prints_the_servers_413_and_exits_1(upload_env, monkeypatch, tmp_path, path):  # noqa: F811
    """Defect: exit 4 told the person that the server cannot take a file, when asking again with a size sends it."""
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(40 * KIB))

    with _personal(upload_env, monkeypatch, tmp_path, server_one=16 * KIB, block_one=64 * KIB, part=16 * KIB) as server:
        reply = _sizeless_reply(upload_env, monkeypatch, tmp_path, path, file)
        assert not reply["send"]["ticket"].startswith(upload_handoff.RESUMABLE_PREFIX), reply
        rc, output = server.sandbox.send(reply, file, "evidence", file.name)

    assert rc == NOT_KEPT, output
    # The server's own body, which names the remedy; the block adds no sentence of its own.
    assert "size_bytes" in output and "cannot take" not in output, output
    assert _body(output)["code"] == "TOO_LARGE", output
    assert server.wire.log == [("POST", "/upload")], server.wire.log
    assert not _stored(server.vault, file.read_bytes())


@needs_shell
def test_a_save_bound_ticket_with_a_lane_wrongly_added_prints_the_servers_413_and_exits_1(upload_env, monkeypatch, tmp_path):  # noqa: F811
    """A lane in the run command picks the one-request route, so a limit below the file is the server's own answer."""
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(40 * KIB))

    with _personal(upload_env, monkeypatch, tmp_path, server_one=16 * KIB, block_one=64 * KIB, part=16 * KIB) as server:
        reply = _ask(upload_env, monkeypatch, tmp_path, "save_evidence", {
            "scope": "Test", "category": "Audio", "upload": {"path": str(file)}})
        rc, output = server.sandbox.send(reply, file, "evidence", file.name)

    assert rc == NOT_KEPT, output
    assert _body(output)["code"] == "TOO_LARGE" and "cannot take" not in output, output
    assert not _stored(server.vault, file.read_bytes())


@needs_shell
@pytest.mark.parametrize("tool", ["save_source", "save_evidence"])
def test_a_save_bound_ticket_opens_a_session_for_a_file_above_the_packaged_limit_and_saves_it(
        upload_env, monkeypatch, tmp_path, tool):  # noqa: F811
    payload = _payload(40 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)
    arguments = {"title": "Held recording", "source_kind": "session"} if tool == "save_source" else {
        "scope": "Test", "category": "Audio"}

    with _personal(upload_env, monkeypatch, tmp_path, server_one=64 * KIB, block_one=16 * KIB, part=16 * KIB) as server:
        reply = _ask(upload_env, monkeypatch, tmp_path, tool, {**arguments, "upload": {"path": str(file)}})
        rc, output = server.sandbox.send(reply, file)

    assert rc == TOOK, output
    assert _stored(server.vault, payload)
    assert server.wire.count("POST", upload_sessions.SESSIONS_PATH) == 1
    assert ("POST", "/upload") not in server.wire.log



@pytest.mark.parametrize("tool", ["save_source", "save_evidence"])
def test_a_save_reply_names_where_the_block_lives_and_asks_for_no_lane(upload_env, monkeypatch, tmp_path, tool):  # noqa: F811
    # On a real model, a save reply that held only the two values left the agent writing its own send; a step that
    # names the skill's upload-block reference made it load the skill and run the block.
    file = tmp_path / "small.bin"
    file.write_bytes(_payload(KIB))
    arguments = {"title": "Held recording", "source_kind": "session"} if tool == "save_source" else {
        "scope": "Test", "category": "Audio"}

    with _personal(upload_env, monkeypatch, tmp_path, server_one=64 * KIB, block_one=16 * KIB, part=16 * KIB):
        reply = _ask(upload_env, monkeypatch, tmp_path, tool, {**arguments, "upload": {"path": str(file)}})

    step = reply["next"][0]
    assert step["step"] == "send" and "upload-block reference" in step["text"], step
    assert "no lane" in step["text"] and "that you asked for in this call" not in step["text"], step
    assert set(reply["send"]) == {"url", "ticket"}, reply


def test_a_picture_save_reply_says_what_a_client_that_cannot_send_does(upload_env, monkeypatch, tmp_path):  # noqa: F811
    """Catches a reply whose only step needs a shell and the skill: another client then drops the picture's meaning."""
    file = tmp_path / "chat.png"
    file.write_bytes(_payload(KIB))

    with _personal(upload_env, monkeypatch, tmp_path, server_one=64 * KIB, block_one=16 * KIB, part=16 * KIB):
        reply = _ask(upload_env, monkeypatch, tmp_path, "save_source", {
            "title": "Chat", "source_kind": "session", "upload": {"path": str(file)}})

    send, other = reply["next"]
    assert send["step"] == "send", send
    assert "Save what the picture means" in other["text"] and "is not kept" in other["text"], other


# A held lane ends committed, with the receipt of the bytes that arrived.

@needs_shell
@pytest.mark.parametrize("lane", ["evidence", "import"])
def test_a_held_lane_sent_in_parts_ends_committed_and_exits_0(upload_env, monkeypatch, tmp_path, lane):  # noqa: F811
    payload = _payload(40 * KIB)
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)

    with _personal(upload_env, monkeypatch, tmp_path, server_one=16 * KIB, block_one=16 * KIB, part=16 * KIB) as server:
        reply = server.files(file, lane=lane)
        rc, output = server.sandbox.send(reply, file, lane, file.name)

    assert rc == TOOK, output
    body = _body(output)
    assert body["state"] == upload_sessions.COMMITTED, body
    assert body["receipt"]["hash"] == hashlib.sha256(payload).hexdigest(), body


# A Cloud cell behind the gateway double: the composite secret, the gateway's own refusals and a cell with parts off.

SESSION = CONTRACT["paths"]["session"]
CREATE = CONTRACT["paths"]["create"]


class _CuttingGateway(_ContractGateway):
    """The contract gateway with a link that drops every part past the first while `cut` is set."""

    cut = False

    def __init__(self, key, app):
        super().__init__(key, app)
        self.largest_part = 0
        # `answers` of the contract double carry no body; a gateway that answers for itself also writes one.
        self.replies: dict[tuple[str, str], tuple[int, dict, bytes]] = {}

    def handle_request(self, request):
        path = request.url.path
        route = SESSION if path.startswith(CREATE + "/") and path != CONTRACT["paths"]["sender"] else path
        if (request.method, route) in self.replies:
            status, headers, body = self.replies[request.method, route]
            return httpx.Response(status, headers=headers, content=body)
        if request.method == "PATCH":
            self.largest_part = max(self.largest_part, len(request.content))
        if self.cut and request.method == "PATCH" and int(request.headers["upload-offset"]) > 0:
            self.requests["cut"] += 1
            return None
        return super().handle_request(request)


@contextmanager
def _cloud(cell, monkeypatch, tmp_path, *, shell="dash", ttl=None, part=None, block_one=None):
    key, app, vault = cell
    if ttl is not None:
        monkeypatch.setattr(upload_tokens, "DEFAULT_TTL", ttl)
    if part is not None:
        monkeypatch.setattr(upload_sessions, "PART_BYTES", part)
    if block_one is not None:
        monkeypatch.setattr(upload_sessions, "DEFAULT_SINGLE_REQUEST_BYTES", block_one)
    gateway = _CuttingGateway(key, app)
    sandbox = Sandbox(tmp_path, shell)
    with _serving(gateway) as base:
        # The cell names the gateway's public `/upload` in its reply; here that is the double's listener.
        monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: base + "/upload")

        def save(file):
            return _run(app, lambda client: _tool(client, "save_source", {
                "title": "Held recording", "source_kind": "session", "upload": {"path": str(file)}}, _mcp(key)))

        yield SimpleNamespace(gateway=gateway, sandbox=sandbox, save=save, vault=vault)


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_small_file_goes_through_the_gateway_in_one_request(session_cell, monkeypatch, tmp_path, shell):  # noqa: F811
    payload = b"a short recording \x00\xff\n"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)

    with _cloud(session_cell, monkeypatch, tmp_path, shell=shell) as cell:
        rc, output = cell.sandbox.send(cell.save(file), file)

    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    assert _stored(cell.vault, payload)
    assert dict(cell.gateway.requests) == {("POST", "/upload"): 1}


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_cell_that_refuses_one_request_takes_the_file_in_parts_through_the_gateway(
        session_cell, monkeypatch, tmp_path, shell):  # noqa: F811
    payload = _payload(5000)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)

    with _cloud(session_cell, monkeypatch, tmp_path, shell=shell) as cell:
        reply = cell.save(file)
        rc, output = cell.sandbox.send(reply, file)

    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    assert _stored(cell.vault, payload)
    assert cell.gateway.requests[("POST", CREATE)] == 1 and cell.gateway.requests["PATCH", SESSION] == 5


@needs_shell
@pytest.mark.parametrize("mistake", MISTAKES)
def test_a_cloud_ticket_copied_with_a_mistake_says_so_and_the_exact_one_still_saves(
        session_cell, monkeypatch, tmp_path, mistake):  # noqa: F811
    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")
    with _cloud(session_cell, monkeypatch, tmp_path) as cell:
        rc, output = _sent_with_a_mistake(cell.sandbox, cell.save(file), file, mistake)
    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    assert _stored(cell.vault, b"recording bytes\n")


@needs_shell
def test_a_wrong_digit_in_the_gateways_part_of_a_cloud_ticket_leaves_the_exact_one_usable(
        session_cell, monkeypatch, tmp_path):  # noqa: F811
    """The double refuses it with an empty answer, so the block cannot tell, and the text then reads the status."""
    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")
    with _cloud(session_cell, monkeypatch, tmp_path) as cell:
        reply = cell.save(file)
        ticket = reply["send"]["ticket"]
        at = ticket.rindex(":") - 20
        wrong = ticket[:at] + ("1" if ticket[at] == "0" else "0") + ticket[at + 1:]
        rc, output = cell.sandbox.send({"send": {**reply["send"], "ticket": wrong}}, file)
        assert (rc, output.strip()) == (NOT_KEPT, NOT_KNOWN)
        assert not _stored(cell.vault, b"recording bytes\n")
        rc, output = cell.sandbox.send(reply, file)
    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    assert "When it says that no file has arrived, compare your copies" in " ".join(built().split())


@needs_shell
def test_a_cut_cloud_send_resumes_after_its_ticket_expired_with_no_second_create(session_cell, monkeypatch, tmp_path):  # noqa: F811
    payload = _payload(8 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)

    with _cloud(session_cell, monkeypatch, tmp_path, block_one=1024, ttl=10) as cell:
        reply = cell.save(file)
        cell.gateway.cut = True
        rc, output = cell.sandbox.send(reply, file)
        assert rc == NOT_KEPT and output.splitlines() == [NOT_KNOWN], output
        patches = cell.gateway.requests["PATCH", SESSION]
        time.sleep(11)
        cell.gateway.cut = False
        rc, output = cell.sandbox.send(reply, file)

    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    assert cell.gateway.requests[("POST", CREATE)] == 1
    assert cell.gateway.requests["PATCH", SESSION] - patches == 7
    assert _stored(cell.vault, payload)


@needs_shell
@pytest.mark.parametrize(("answer", "ended"), [
    ((401, {"Exomem-Upload-Refusal": "UPLOAD_SESSION_AUTHORITY_ENDED"}), True),
    ((404, {"Exomem-Upload-Refusal": "UPLOAD_SESSION_GONE"}), True),
    ((410, {"Exomem-Upload-Refusal": "UPLOAD_SESSION_GONE"}), True),
    ((401, {}), False),
    ((404, {}), False),
    ((401, {"Exomem-Upload-Refusal": "UPLOAD_SESSION_AUTHORITY_ENDED", "Evermatter-Upload-Refusal": "conflicting"}), False),
], ids=["authority-ended", "gone-404", "gone-410", "bare-401", "bare-404", "two-spellings-disagree"])
def test_the_block_discards_its_record_only_on_the_gateways_terminal_refusals(
        session_cell, monkeypatch, tmp_path, answer, ended):  # noqa: F811
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(8 * KIB))
    body = b'{"outcome":"This upload ended."}'

    with _cloud(session_cell, monkeypatch, tmp_path, block_one=1024) as cell:
        reply = cell.save(file)
        record = cell.sandbox.record(reply["send"]["ticket"])
        cell.gateway.cut = True
        cell.sandbox.send(reply, file)
        assert (record / "state").exists()
        cell.gateway.cut = False
        status, headers = answer
        cell.gateway.replies["HEAD", SESSION] = (status, headers, b"")
        cell.gateway.replies["GET", SESSION] = (status, headers, body)
        rc, output = cell.sandbox.send(reply, file)

    assert rc == NOT_KEPT, output
    assert (not (record / "state").exists()) == ended
    # A terminal refusal prints the gateway's own answer; any other refusal keeps the upload and says it is unknown.
    assert (_body(output) == {"outcome": "This upload ended."}) if ended else (output.splitlines() == [NOT_KNOWN]), output


@needs_shell
def test_a_lost_cloud_open_reply_resumes_the_session_the_spent_ticket_opened(session_cell, monkeypatch, tmp_path):  # noqa: F811
    payload = _payload(8 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)

    with _cloud(session_cell, monkeypatch, tmp_path, block_one=1024) as cell:
        reply = cell.save(file)
        cell.gateway.lose_open = True
        first, _ = cell.sandbox.send(reply, file)
        rc, output = cell.sandbox.send(reply, file)

    assert first == NOT_KEPT
    # The ticket was spent on the cell, so only the session it opened can take the file.
    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    assert cell.gateway.requests[("POST", CREATE)] == 2
    assert len(_stored(cell.vault, payload)) == 1


@needs_shell
def test_a_session_the_cell_expired_ends_the_kept_upload_through_the_gateway(session_cell, monkeypatch, tmp_path):  # noqa: F811
    """Catches a cell answer the gateway cannot tell from its own passing 404 or 410, so the upload never ends."""
    file = tmp_path / "large.bin"
    file.write_bytes(_payload(8 * KIB))

    with _cloud(session_cell, monkeypatch, tmp_path, block_one=1024) as cell:
        reply = cell.save(file)
        record = cell.sandbox.record(reply["send"]["ticket"])
        cell.gateway.cut = True
        cell.sandbox.send(reply, file)
        assert (record / "state").exists()
        cell.gateway.cut = False
        later = time.time() + 2 * 24 * 3600
        monkeypatch.setattr(upload_sessions, "_now", lambda: later)
        rc, output = cell.sandbox.send(reply, file)

    assert rc == NOT_KEPT, output
    assert not (record / "state").exists()


@needs_shell
def test_an_unreadable_session_record_answers_busy_and_the_block_keeps_its_upload(session_cell, monkeypatch, tmp_path):  # noqa: F811
    """Catches an `EIO` on a busy cell read as a session that is gone, which would end a live upload."""
    payload = _payload(8 * KIB)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)
    read_text = Path.read_text

    with _cloud(session_cell, monkeypatch, tmp_path, block_one=1024) as cell:
        reply = cell.save(file)
        record = cell.sandbox.record(reply["send"]["ticket"])
        cell.gateway.cut = True
        cell.sandbox.send(reply, file)
        cell.gateway.cut = False
        state = (record / "state").read_bytes()
        name = state.decode().splitlines()[0].rsplit("/", 1)[1] + ".json"

        def failing(path, *args, **kwargs):
            if path.name == name:
                raise OSError(errno.EIO, "Input/output error")
            return read_text(path, *args, **kwargs)

        with monkeypatch.context() as patched:
            patched.setattr(Path, "read_text", failing)
            rc, output = cell.sandbox.send(reply, file)
        assert rc == NOT_KEPT and _body(output)["code"] == "UPLOAD_SESSION_UNREADABLE", output
        assert (record / "state").read_bytes() == state
        rc, output = cell.sandbox.send(reply, file)

    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    assert _stored(cell.vault, payload)


@needs_shell
@pytest.mark.parametrize("status", [429, 503])
def test_a_busy_gateway_prints_its_own_answer_and_exits_1(session_cell, monkeypatch, tmp_path, status):  # noqa: F811
    file = tmp_path / "recording.bin"
    file.write_bytes(b"recording bytes\n")
    body = b'{"outcome":"Evermatter is busy. Try again in a minute."}'

    with _cloud(session_cell, monkeypatch, tmp_path) as cell:
        cell.gateway.replies["POST", "/upload"] = (status, {"content-type": "application/json"}, body)
        rc, output = cell.sandbox.send(cell.save(file), file)

    assert rc == NOT_KEPT and _body(output) == {"outcome": "Evermatter is busy. Try again in a minute."}, output


@needs_shell
def test_a_small_file_is_saved_on_a_cell_with_parts_off_and_a_larger_one_exits_4(plain_cell, monkeypatch, tmp_path):  # noqa: F811
    small, large = _payload(1024), _payload(5000)
    first, second = tmp_path / "small.bin", tmp_path / "large.bin"
    first.write_bytes(small)
    second.write_bytes(large)

    with _cloud(plain_cell, monkeypatch, tmp_path, block_one=2048) as cell:
        saved = cell.sandbox.send(cell.save(first), first)
        refused = cell.sandbox.send(cell.save(second), second)

    assert saved[0] == TOOK and _body(saved[1])["outcome"] == SAVED, saved
    assert refused[0] == TOO_LARGE and "outcome" in _body(refused[1]), refused
    assert not _stored(cell.vault, large)
    # The block asked for parts, was told there are none, and sent one request that the cell refused.
    assert cell.gateway.requests[("POST", CREATE)] == 1 and cell.gateway.requests[("POST", "/upload")] == 2


# The proof at the sizes that the gateway sets: four parts of 32 MiB, each under its 101 MiB per request.

@pytest.fixture
def large_cell(vault, monkeypatch):
    """A session cell with the packaged request and part sizes, behind a gateway double."""
    key = _configure_cell(monkeypatch)
    for name in ("EVERMATTER_UPLOAD_MAX_BYTES", "EVERMATTER_UPLOAD_EDGE_MAX_BYTES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(cloud_origin.UPLOAD_SESSIONS_ENV, "1")
    mcp = server.build_server(require_auth=True)
    app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
    try:
        yield key, app, vault
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()


@needs_shell
def test_a_120_mib_file_goes_in_four_parts_and_a_cut_send_resumes_after_its_ticket_expired(
        large_cell, monkeypatch, tmp_path):  # noqa: F811
    size = 120 * MIB
    file = tmp_path / "recording.bin"
    block = _payload(MIB)
    with file.open("wb") as handle:
        for _ in range(size // MIB):
            handle.write(block)
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    assert upload_sessions.PART_BYTES == 32 * MIB

    # The ticket must outlive the block's hashing of 120 MiB on a loaded machine, and then expire before the rerun.
    with _cloud(large_cell, monkeypatch, tmp_path, ttl=10) as cell:
        reply = cell.save(file)
        cell.gateway.cut = True
        rc, output = cell.sandbox.send(reply, file)
        assert rc == NOT_KEPT and output.splitlines() == [NOT_KNOWN], output
        assert cell.gateway.requests[("POST", CREATE)] == 1
        # The cut parts never reached the cell, so only the first part counts as sent.
        sent_before = cell.gateway.requests["PATCH", SESSION]
        assert sent_before == 1 and cell.gateway.requests["cut"] == 2
        time.sleep(11)
        cell.gateway.cut = False
        rc, output = cell.sandbox.send(reply, file)

    assert rc == TOOK and _body(output)["outcome"] == SAVED, output
    # The rerun made no second create and sent only the three parts that the session did not hold.
    assert cell.gateway.requests[("POST", CREATE)] == 1
    assert cell.gateway.requests["PATCH", SESSION] - sent_before == 3
    assert cell.gateway.largest_part == 32 * MIB < 101 * MIB
    assert _stored(cell.vault, digest)


# A path that the egress filter would rewrite is the agent's own argument now, not a value in the reply.

#: A mixed-case run that the egress scrubber treats as a secret when it stands alone.
RANDOM_SEGMENT = "Qx7Lm2Vb9Tr4Kp8Zw1Ns6Hd3Fj5Gc0Ya2Ue7IoP"


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
def test_a_path_with_quotes_and_a_random_looking_folder_reaches_the_block_and_saves(
        upload_env, monkeypatch, tmp_path, shell):  # noqa: F811
    from evermatter.governance import scrubber

    assert scrubber.scrub_text(f"/data/{RANDOM_SEGMENT}/x")[1]
    payload = b"board pack bytes \x00\xff\n"
    folder = tmp_path / RANDOM_SEGMENT
    folder.mkdir()
    file = folder / "it's a, b.bin"
    file.write_bytes(payload)

    with _personal(upload_env, monkeypatch, tmp_path, shell=shell) as server:
        rc, output = server.sandbox.send(server.save(file), file)

    assert rc == TOOK, output
    assert _body(output)["outcome"] == SAVED
    assert _stored(server.vault, payload)


@needs_shell
@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("given, opened", [
    ("/pictures/x.png", "/pictures/x.png"), (r"/pictures/a\b.png", r"/pictures/a\b.png"),
    # The privacy gate refuses a whole drive path in a repository file, so the drive stands apart.
    ("C:" + r"\files\a chat.png", "C:" + "/files/a chat.png"), ("c:" + "/files/x.png", "c:" + "/files/x.png"),
    ("/c/files/x.png", "/c/files/x.png"), ("x.png", "/work/x.png"), ("C:x.png", "/work/C:x.png"),
])
def test_the_block_reads_a_drive_path_as_absolute(shell, given, opened):
    """Defect: the block put its folder before a Windows drive path, so every such send from Git Bash failed.

    Only the block's own rule runs here. That Git Bash and its curl then open the path needs a real Windows machine.
    """
    text = built()
    start = text.index("case $f in\n")
    rule = text[start:text.index("\n[ -f", start)]
    script = f'pwd() {{ echo /work; }}\nf=$1\n{rule}\nprintf %s "$f"'
    ran = subprocess.run([shell, "-c", script, "sh", given], capture_output=True, text=True, check=True)
    assert ran.stdout == opened


@pytest.mark.parametrize("name, picture", [
    ("chat.webp", True), ("chat.dng", True), ("chat.PNG", True), ("chat.pdf", False), ("chat", False)])
def test_every_kind_of_picture_gets_the_step_on_its_meaning(name, picture):
    """Defect: the ticket and the answer to its send each had a rule of their own for what a picture is."""
    asked = upload_handoff._bound_reply("source", "https://memory.example/upload", name, "upload-0123456789abcdef", 8, 60,
                                        credential="t", home=None)
    answered = server_transfer._saved_answer({"outcome": "Saved.", "diagnostics": {
        "status": "upload-0123456789abcdef", "receipt": {"page": f"Knowledge Base/Sources/{name}.md"}}})

    [way_on] = [step for step in asked["next"] if step["step"] == "no_send"]
    assert ("Save what the picture means" in way_on["text"]) == picture
    assert ("next" in answered) == picture
    # The server cannot see whether the agent saved the meaning before it sent the picture.
    assert not picture or "Unless you saved what it says" in answered["next"][0]["text"]


@needs_shell
def test_the_skills_shell_copy_of_the_block_matches_the_run_commands_digest(tmp_path):
    # The skill copies the block with this shell line, so no file tool has to ask; the copy must pass the digest check.
    reference = Path(__file__).resolve().parents[1] / "plugins/claude-code/skills/evermatter/references/upload-block.md"
    text = reference.read_text(encoding="utf-8")
    copy = tmp_path / "upload-block.sh"
    subprocess.run(["sh", "-c", "sed -n '/^```sh upload-block$/,/^```$/{//!p;}' \"$1\" > \"$2\"", "sh",
                    str(reference), str(copy)], check=True)
    normal = copy.read_bytes().replace(b"\r", b"").rstrip(b"\n") + b"\n"
    assert hashlib.sha256(normal).hexdigest() in text
    assert "sed -n '/^```sh upload-block$/,/^```$/{//!p;}'" in text
