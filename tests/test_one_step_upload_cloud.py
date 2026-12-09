"""A `save_source`/`save_evidence` `upload` call on a Cloud cell: no claim, one capped send.

The stand-in gateway is the same one `test_cloud_upload_bridge` uses; here it also sits on a real
loopback listener so the reply's served line runs exactly as served.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys

import httpx
import jwt
import pytest
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Route
from test_cloud_upload_bridge import (  # noqa: F401 - `cell` is the fixture
    LOGIN_A,
    UPLOAD_URL,
    _Gateway,
    _mcp_origin,
    _run,
    _tool,
    _upload_origin,
    cell,
)
from test_upload_sessions import _listening

from exomem import cloud_origin, upload_handoff

needs_shell = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None or shutil.which("curl") is None,
    reason="the reply's send is a POSIX shell line that runs curl",
)


def _gateway_app(key, cell_app):
    """The gateway's /upload relay as an ASGI app a real curl can reach."""

    async def upload(request):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        try:
            capsule = bytes.fromhex(token.removeprefix(cloud_origin.TOKEN_PREFIX).split(":")[0]).decode()
            route = jwt.decode(capsule, key.public_key(), algorithms=["EdDSA"],
                               audience="exomem-cloud-upload-route")
        except (ValueError, IndexError, jwt.PyJWTError):
            return Response(status_code=401)
        login = {name: route[name] for name in LOGIN_A}
        ticket = "exomem-upload:" + cloud_origin.envelope_nonce(token)
        headers = {**_upload_origin(key, login, ticket),
                   "content-type": request.headers.get("content-type", "")}
        body = await request.body()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=cell_app)) as client:
            forwarded = await client.post("http://cell.local/upload", headers=headers, content=body)
        # The served line's exit signal rides in a response header; the gateway relays it.
        relay = {name: forwarded.headers[name] for name in ("exomem-upload-state",)
                 if name in forwarded.headers}
        return Response(forwarded.content, status_code=forwarded.status_code,
                        media_type="application/json", headers=relay)

    return Starlette(routes=[Route("/upload", upload, methods=["POST"])])


def _save_source(app, key, upload):
    return _run(app, lambda client: _tool(
        client, "save_source",
        {"title": "Held recording", "source_kind": "session", "upload": upload},
        _mcp_origin(key, LOGIN_A)))


def test_a_sizeless_call_on_a_cell_mints_the_capped_ticket_at_once(cell, monkeypatch):  # noqa: F811
    key, app, _ = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "1024")

    reply = _save_source(app, key, {"filename": "recording.bin"})

    assert reply["outcome"] == "The file is not kept yet."
    # No claim on Cloud: the reply already carries the send's ticket, capped at one request.
    assert reply["diagnostics"]["token"]
    assert "claim" not in reply["diagnostics"]
    assert reply["diagnostics"]["max_bytes"] == 1024


def test_a_declared_over_cap_size_is_refused_on_the_cell_naming_cap_and_size(cell, monkeypatch):  # noqa: F811
    key, app, _ = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "1024")

    refused = _save_source(app, key, {"filename": "x.bin", "size_bytes": 2048})

    message = json.dumps(refused)
    assert "TOO_LARGE" in message
    assert "1,024" in message and "2,048" in message
    assert "cannot be kept on Cloud yet" in message


def test_an_over_cap_send_on_the_cell_is_refused_and_the_ticket_still_works(cell, monkeypatch):  # noqa: F811
    key, app, _ = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "1024")
    reply = _save_source(app, key, {"filename": "x.bin"})
    token = reply["diagnostics"]["token"]
    send = {"Authorization": "Bearer " + token}
    fields = {"lane": "source", "hold": "1", "filename": "x.bin"}

    with httpx.Client(transport=_Gateway(key, app)) as gateway:
        over = gateway.post(UPLOAD_URL, headers=send,
                            files={"file": ("x.bin", b"x" * 2048)}, data=fields)
        assert over.status_code == 413, over.text
        reason = over.json()["reason"]
        assert "1,024" in reason and "cannot be kept on Cloud yet" in reason
        assert "still works" in reason

        # The refusal ran before the claim: a file that fits the same ticket is still kept.
        kept = gateway.post(UPLOAD_URL, headers=send,
                            files={"file": ("x.bin", b"the kept bytes")}, data=fields)
        assert kept.status_code == 201, kept.text


@needs_shell
def test_the_served_line_keeps_the_file_through_the_gateway(cell, tmp_path, monkeypatch):  # noqa: F811
    key, app, vault = cell
    payload = b"cloud-held bytes \x00\xff"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)
    with _listening(_gateway_app(key, app)) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(app, key, {"filename": file.name})
        line = reply["send"]["shell"].replace("<file>", str(file))
        done = subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=60)
        output = done.stdout + done.stderr

    assert done.returncode == 0, output
    assert "Saved" in output or "saved" in output, output
    digest = hashlib.sha256(payload).hexdigest()
    stored = [p for p in vault.rglob("*") if p.is_file()
              and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert stored, output


@needs_shell
def test_the_line_refuses_an_over_cap_file_before_a_byte_moves(cell, tmp_path, monkeypatch):  # noqa: F811
    key, app, _ = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "1024")
    file = tmp_path / "big.bin"
    file.write_bytes(b"x" * 2048)
    reply = _save_source(app, key, {"filename": file.name, "size_bytes": 64})

    done = subprocess.run(
        ["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
        capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr

    assert output.startswith("Not sent:"), output
    assert "1,024" in output and "2048" in output and "cannot be kept on Cloud yet" in output
