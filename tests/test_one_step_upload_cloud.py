"""A save with `upload={path}` on a Cloud cell: one capped request through the gateway, run from the reply's line.

Two gateway stand-ins sit on real loopback listeners so the line runs exactly as served. Each verifies the route
capsule, forwards with fresh origin headers, validates the JSON body and relays the upload state. One
streams the body on with no Content-Length; the other buffers it and sends one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys

import httpx
import jwt
import pytest
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route
from test_agent_upload_handoff import _replace_leaf
from test_cloud_upload_bridge import (  # noqa: F401 - `cell` is the fixture
    LOGIN_A,
    _mcp_origin,
    _run,
    _tool,
    _upload_origin,
    cell,
)
from test_upload_sessions import _listening

from evermatter import cloud_origin, server_transfer, upload_handoff, upload_sessions

needs_shell = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None or shutil.which("curl") is None,
    reason="the reply's send is a POSIX shell line that runs curl",
)
CAP = 1024


def _gateway_app(key, cell_app, *, streaming: bool, seen: list):
    """The gateway's `/upload` relay as an ASGI app that a real curl reaches."""

    async def upload(request):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        try:
            capsule = bytes.fromhex(token.removeprefix(cloud_origin.TOKEN_PREFIX).split(":")[0]).decode()
            route = jwt.decode(capsule, key.public_key(), algorithms=["EdDSA"], audience="exomem-cloud-upload-route")
        except (ValueError, IndexError, jwt.PyJWTError):
            return Response(status_code=401)
        seen.append(request.headers.get("content-length"))
        login = {name: route[name] for name in LOGIN_A}
        ticket = upload_handoff.TOKEN_PREFIX + cloud_origin.envelope_nonce(token)
        headers = {**_upload_origin(key, login, ticket), "content-type": request.headers.get("content-type", "")}
        # A streamed body goes on chunked, with no length; a buffered one goes with its length.
        body = request.stream() if streaming else await request.body()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cell_app)) as client:
            forwarded = await client.post("http://cell.local/upload", headers=headers, content=body)
        try:
            parsed = forwarded.json()
        except ValueError:
            return Response(status_code=502)
        if not isinstance(parsed, dict):
            return Response(status_code=502)
        state = forwarded.headers.get(upload_sessions.STATE_HEADER)
        headers = {upload_sessions.STATE_HEADER: state} if state else {}
        return Response(forwarded.content, status_code=forwarded.status_code, headers=headers,
                        media_type="application/json")

    return Starlette(routes=[Route("/upload", upload, methods=["POST"])])


GATEWAYS = pytest.mark.parametrize("streaming", [True, False], ids=["streaming", "buffering"])
READ_STATUS = upload_handoff._READ_STATUS
NOT_KNOWN = "Whether it was saved is not known yet."
UNAVAILABLE = "Evermatter Cloud is unavailable. Try again later."


def _save_source(app, key, path: str) -> dict:
    return _run(app, lambda client: _tool(
        client, "save_source", {"title": "Held recording", "source_kind": "session", "upload": {"path": path}},
        _mcp_origin(key, LOGIN_A)))


def _behind_gateway(monkeypatch, listener) -> None:
    """The cell names the gateway's public `/upload` in its line; here that is the stand-in's listener."""
    monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: "http://{}:{}/upload".format(*listener))


def _run_line(line: str, tmp_path) -> tuple[int, str]:
    done = subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=120,
                          env={"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path)})
    return done.returncode, done.stdout + done.stderr


@needs_shell
@pytest.mark.parametrize("fifo", [False, True])
def test_cloud_refuses_an_unusable_local_file_before_sending(cell, tmp_path, monkeypatch, fifo):  # noqa: F811
    key, app, _ = cell
    path = tmp_path / "recording.bin"
    if fifo:
        os.mkfifo(path)
    seen = []

    with _listening(_gateway_app(key, app, streaming=False, seen=seen)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(path))
        done = subprocess.run(["sh", "-c", reply["send"]["shell"]], capture_output=True, text=True, timeout=5)

    assert done.returncode != 0
    assert (done.stdout + done.stderr).splitlines() == [upload_handoff._SENT_FILE, READ_STATUS]
    assert seen == []


@needs_shell
@GATEWAYS
def test_the_served_line_saves_the_file_through_the_gateway(cell, tmp_path, monkeypatch, streaming):  # noqa: F811
    key, app, vault = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(CAP))
    payload = b"cloud-held bytes \x00\xff\n"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)
    seen: list = []

    with _listening(_gateway_app(key, app, streaming=streaming, seen=seen)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(file))
        rc, output = _run_line(reply["send"]["shell"], tmp_path)

    assert reply["outcome"] == "The file is not kept yet."
    assert rc == 0, output
    sentence, diagnostics = output.splitlines()
    assert sentence == "Saved the file.", output
    digest = hashlib.sha256(payload).hexdigest()
    # The saved answer's diagnostics name the Source's page for the agent to cite, and no hash.
    assert diagnostics.startswith("diagnostics: ") and '"page":' in diagnostics and digest not in output, output
    assert [p for p in vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert len(seen) == 1


@needs_shell
def test_a_cloud_upload_distinguishes_an_existing_save(cell, tmp_path, monkeypatch):  # noqa: F811
    from evermatter import lexstore

    key, app, vault = cell
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "fts5")
    payload = b"one original already kept\n"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)
    # Start with a current catalogue so the first save can publish its own digest entry.
    store = lexstore.get_store(vault)
    assert store.rebuild_atomic()

    with _listening(_gateway_app(key, app, streaming=False, seen=[])) as listener:
        _behind_gateway(monkeypatch, listener)
        first = _save_source(app, key, str(file))
        first_rc, first_output = _run_line(first["send"]["shell"], tmp_path)
        assert first_rc == 0, first_output
        kept = json.loads(first_output.splitlines()[1].removeprefix("diagnostics: "))["diagnostics"]
        assert lexstore.payload_candidates(vault, hashlib.sha256(payload).hexdigest()) == (kept["page"],)
        second = _run(app, lambda client: _tool(client, "save_source", {
            "title": "A different title", "source_kind": "session", "upload": {"path": str(file)},
        }, _mcp_origin(key, LOGIN_A)))
        rc, output = _run_line(second["send"]["shell"], tmp_path)

    assert rc == 0 and output.splitlines()[0] == "Already saved. This attempt added no details.", output
    reused = json.loads(output.splitlines()[1].removeprefix("diagnostics: "))["diagnostics"]
    assert reused["state"] == "already_stored" and reused["page"] == kept["page"]
    assert sum(path.read_bytes() == payload for path in vault.rglob("*.bin")) == 1


@needs_shell
def test_the_line_refuses_an_over_cap_file_before_a_byte_moves(cell, tmp_path, monkeypatch):  # noqa: F811
    key, app, _ = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(CAP))
    file = tmp_path / "big.bin"
    file.write_bytes(b"x" * 2048)
    seen: list = []

    with _listening(_gateway_app(key, app, streaming=True, seen=seen)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(file))
        rc, output = _run_line(reply["send"]["shell"], tmp_path)

    assert rc != 0
    assert output.splitlines() == [
        "Not kept this time: the file is 2048 bytes, over Evermatter Cloud's limit of 1,024 bytes."]
    assert seen == []


@GATEWAYS
@pytest.mark.parametrize("over", [4 * CAP, server_transfer._FORM_OVERHEAD_BYTES + 4 * CAP],
                         ids=["held-file-cut", "body-cut"])
def test_an_over_cap_body_is_cut_by_the_cell_and_the_ticket_still_saves(cell, tmp_path, monkeypatch, streaming, over):  # noqa: F811
    """A send that got past the line, from an agent that ran its own curl, is cut by the cell before the spend.

    The cell meets the cap in the held file under the form's slack and in the body past it; both name the cap.
    """
    key, app, vault = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(CAP))
    seen: list = []

    with _listening(_gateway_app(key, app, streaming=streaming, seen=seen)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(tmp_path / "recording.bin"))
        credential = reply["send"]["shell"].split("T='", 1)[1].split("'", 1)[0]

        async def send(payload: bytes) -> httpx.Response:
            # The cell holds and saves on arrival before it answers, which outlasts httpx's 5-second default under load.
            async with httpx.AsyncClient(timeout=120) as client:
                return await client.post("http://{}:{}/upload".format(*listener),
                                         headers={"Authorization": "Bearer " + credential},
                                         files={"file": ("recording.bin", payload, "application/octet-stream")})
        over = asyncio.run(send(b"x" * over))
        kept = asyncio.run(send(b"the kept bytes"))

    assert over.status_code == 413, over.text
    assert "1,024" in over.json()["reason"], over.text
    assert kept.status_code == 201, kept.text
    assert kept.json()["outcome"] == "Saved Held recording."
    digest = hashlib.sha256(b"the kept bytes").hexdigest()
    assert [p for p in vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]


@needs_shell
def test_a_held_file_answers_202_through_the_gateway_and_the_line_says_so(cell, tmp_path, monkeypatch):  # noqa: F811
    """The gateway passes 202 and the typed result. The shell reports it without reading the JSON."""
    key, app, _ = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(CAP))
    file = tmp_path / "recording.bin"
    file.write_bytes(b"cloud-held bytes\n")

    def refused(*_args, **_kwargs):
        raise ValueError("SOURCE_REFUSED: the store refused this file")

    _replace_leaf(monkeypatch, "capture_source", refused)
    with _listening(_gateway_app(key, app, streaming=True, seen=[])) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(file))
        rc, output = _run_line(reply["send"]["shell"], tmp_path)

    assert rc != 0
    lines = output.splitlines()
    assert lines[:2] == ["Not saved. The file is still available.", READ_STATUS], output
    body = json.loads(lines[2].removeprefix("diagnostics: "))
    assert body["outcome"].startswith("Not saved: the store refused this file."), body
    # The kept row is the one redeem path; the held file's own save is not offered beside it.
    assert "review.redeem_save" in lines[2] and "save_source with this" not in output, output


def _answering_gateway(status: int, headers: dict, body: str = '{"error":"gateway"}'):
    """Return a fixed gateway response after the sender uploads the file."""

    async def upload(request):
        await request.body()
        return Response(body, status_code=status, headers=headers, media_type="application/json")

    return Starlette(routes=[Route("/upload", upload, methods=["POST"])])


@needs_shell
@pytest.mark.parametrize(
    ("status", "headers", "sentences"),
    [(201, {}, [NOT_KNOWN, READ_STATUS]),
     (401, {}, ["Evermatter Cloud refused this upload ticket.", READ_STATUS]),
     (413, {}, ["Not sent. File exceeds Evermatter Cloud's limit."]),
     (429, {"Retry-After": "60"}, [UNAVAILABLE]),
     (503, {"Retry-After": "120"}, [UNAVAILABLE]),
     (504, {}, [NOT_KNOWN, READ_STATUS])],
    ids=["201-without-outcome", "401", "413", "429", "503", "504"],
)
def test_the_gateways_own_answers_print_a_whole_sentence(cell, tmp_path, monkeypatch, status, headers, sentences):  # noqa: F811
    """A refused ticket and a gateway timeout may follow a send that kept the file, so the status read follows them."""
    key, app, _ = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(CAP))
    file = tmp_path / "recording.bin"
    file.write_bytes(b"cloud bytes\n")

    with _listening(_answering_gateway(status, headers)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(file))
        rc, output = _run_line(reply["send"]["shell"], tmp_path)

    assert rc != 0
    assert output.splitlines() == [*sentences, 'diagnostics: {"error":"gateway"}'], output


@needs_shell
def test_a_valid_cloud_201_without_the_relayed_state_asks_for_status(cell, tmp_path, monkeypatch):  # noqa: F811
    key, app, _ = cell
    file = tmp_path / "recording.bin"
    file.write_bytes(b"a recording\n")
    body = '{"outcome":"Saved Held recording.","diagnostics":{"page":"Sources/recording.md"}}'

    with _listening(_answering_gateway(201, {}, body)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(file))
        rc, output = _run_line(reply["send"]["shell"], tmp_path)

    assert rc != 0 and output.splitlines() == [NOT_KNOWN, READ_STATUS, f"diagnostics: {body}"], output


@needs_shell
def test_a_send_that_times_out_says_the_outcome_is_not_known(cell, tmp_path, monkeypatch):  # noqa: F811
    key, app, _ = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(CAP))
    file = tmp_path / "recording.bin"
    file.write_bytes(b"cloud bytes\n")
    tools = tmp_path / "tools"
    tools.mkdir()
    # curl's own timeout: bytes may have reached the cell before the answer was lost.
    (tools / "curl").write_text("#!/bin/sh\ncat >/dev/null\nexit 28\n")
    (tools / "curl").chmod(0o755)

    with _listening(_answering_gateway(504, {})) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(file))
    done = subprocess.run(["sh", "-c", reply["send"]["shell"]], capture_output=True, text=True, timeout=60,
                          env={"PATH": f"{tools}:/usr/bin:/bin", "TMPDIR": str(tmp_path)})

    assert done.returncode != 0
    assert done.stdout.splitlines() == [NOT_KNOWN, READ_STATUS, "diagnostics: "], done.stdout + done.stderr
