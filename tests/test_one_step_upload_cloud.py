"""A save with `upload={path}` on a Cloud cell with parts off: one capped request through the gateway.

Two gateway stand-ins sit on real loopback listeners, and the packaged upload block runs against them with the
values of the reply. Each verifies the route capsule, forwards with fresh origin headers, validates the JSON body and
relays the upload state. One streams the body on with no Content-Length; the other buffers it and sends one.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sys

import httpx
import jwt
import pytest
from _upload_block import Sandbox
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
    sys.platform == "win32" or shutil.which("dash") is None or shutil.which("curl") is None,
    reason="the upload block is POSIX sh and curl",
)
CAP = 1024
# The block's exit codes, as its reference names them.
TOOK, NOT_KEPT, STOPPED, TOO_LARGE = 0, 1, 2, 4


def _gateway_app(key, cell_app, *, streaming: bool, seen: list, limit: int | None = None):
    """The gateway's `/upload` relay as an ASGI app that the block's `curl` reaches.

    A request whose `Content-Length` is over `limit` is refused here with the sentence of `_CLOUD_TOO_LARGE` and no
    byte of it reaches the cell, as the real gateway refuses a file over 101 MiB.
    """

    async def upload(request):
        if limit is not None and int(request.headers.get("content-length", 0)) > limit:
            return Response(json.dumps({"outcome": upload_handoff._CLOUD_TOO_LARGE}), status_code=413,
                            media_type="application/json")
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
NOT_KNOWN = upload_handoff.SENT_UNKNOWN


def _save_source(app, key, path: str) -> dict:
    return _run(app, lambda client: _tool(
        client, "save_source", {"title": "Held recording", "source_kind": "session", "upload": {"path": path}},
        _mcp_origin(key, LOGIN_A)))


def _behind_gateway(monkeypatch, listener) -> None:
    """The cell names the gateway's public `/upload` in its reply; here that is the stand-in's listener."""
    monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: "http://{}:{}/upload".format(*listener))


def _send(reply: dict, file, tmp_path, *, extra_path=None) -> tuple[int, str]:
    """The block on the reply's values, as an agent runs it, under dash."""
    return Sandbox(tmp_path, "dash").send(reply, file, extra_path=extra_path)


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
        rc, output = _send(reply, path, tmp_path)

    assert rc == STOPPED
    assert output.splitlines() == ["Not kept this time: the file could not be read."]
    assert seen == []


@needs_shell
@GATEWAYS
def test_the_block_saves_the_file_through_the_gateway(cell, tmp_path, monkeypatch, streaming):  # noqa: F811
    key, app, vault = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(CAP))
    payload = b"cloud-held bytes \x00\xff\n"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)
    seen: list = []

    with _listening(_gateway_app(key, app, streaming=streaming, seen=seen)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(file))
        rc, output = _send(reply, file, tmp_path)

    assert reply["outcome"] == "The file is not kept yet."
    assert rc == TOOK, output
    answer = json.loads(output)
    assert answer["outcome"] == "Saved Held recording.", output
    digest = hashlib.sha256(payload).hexdigest()
    # The answer names the Source's page for the agent to cite, and no hash.
    assert '"page":' in output and digest not in output, output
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
        first_rc, first_output = _send(first, file, tmp_path)
        assert first_rc == TOOK, first_output
        kept = json.loads(first_output)["diagnostics"]
        assert lexstore.payload_candidates(vault, hashlib.sha256(payload).hexdigest()) == (kept["page"],)
        second = _run(app, lambda client: _tool(client, "save_source", {
            "title": "A different title", "source_kind": "session", "upload": {"path": str(file)},
        }, _mcp_origin(key, LOGIN_A)))
        rc, output = _send(second, file, tmp_path)

    assert rc == TOOK, output
    answer = json.loads(output)
    assert answer["outcome"].startswith("Already saved"), output
    assert answer["diagnostics"]["state"] == "already_stored" and answer["diagnostics"]["page"] == kept["page"]
    assert sum(path.read_bytes() == payload for path in vault.rglob("*.bin")) == 1


@needs_shell
def test_a_file_over_the_gateways_limit_never_reaches_the_cell_and_the_ticket_still_saves(cell, tmp_path, monkeypatch):  # noqa: F811
    """The stand-in's limit is small; the real gateway's is 101 MiB, and the block's packaged limit is above both."""
    key, app, vault = cell
    big, small = tmp_path / "big.bin", tmp_path / "small.bin"
    big.write_bytes(b"x" * 2048)
    small.write_bytes(b"the kept bytes\n")
    seen: list = []

    with _listening(_gateway_app(key, app, streaming=True, seen=seen, limit=CAP)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(big))
        refused_rc, refused = _send(reply, big, tmp_path)
        assert seen == []
        rc, output = _send(reply, small, tmp_path)

    assert refused_rc == TOO_LARGE, refused
    assert json.loads(refused) == {"outcome": upload_handoff._CLOUD_TOO_LARGE}
    assert rc == TOOK, output
    assert json.loads(output)["outcome"] == "Saved Held recording."
    assert len(seen) == 1


@GATEWAYS
@pytest.mark.parametrize("over", [4 * CAP, server_transfer._FORM_OVERHEAD_BYTES + 4 * CAP],
                         ids=["held-file-cut", "body-cut"])
def test_an_over_cap_body_is_cut_by_the_cell_and_the_ticket_still_saves(cell, tmp_path, monkeypatch, streaming, over):  # noqa: F811
    """A send that got past the block, from an agent that ran its own `curl`, is cut by the cell before the spend.

    The cell meets the cap in the held file under the form's slack and in the body past it; both name the cap.
    """
    key, app, vault = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(CAP))
    seen: list = []

    with _listening(_gateway_app(key, app, streaming=streaming, seen=seen)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(tmp_path / "recording.bin"))
        credential = reply["send"]["ticket"]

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
def test_a_held_file_answers_202_through_the_gateway_and_the_block_prints_the_answer(cell, tmp_path, monkeypatch):  # noqa: F811
    """The gateway passes 202 and the typed result. The block exits 0 on the status and prints the body unread."""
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
        rc, output = _send(reply, file, tmp_path)

    assert rc == TOOK, output
    body = json.loads(output)
    assert body["outcome"].startswith("Not saved: the store refused this file."), body
    # The kept row is the one redeem path; the held file's own save is not offered beside it.
    assert "review.redeem_save" in output and "save_source with this" not in output, output


def _answering_gateway(status: int, headers: dict, body: str = '{"error":"gateway"}'):
    """Return a fixed gateway response after the block uploads the file."""

    async def upload(request):
        await request.body()
        return Response(body, status_code=status, headers=headers, media_type="application/json")

    return Starlette(routes=[Route("/upload", upload, methods=["POST"])])


@needs_shell
@pytest.mark.parametrize(
    ("status", "headers", "exit_code"),
    [(201, {}, TOOK), (401, {}, NOT_KEPT), (413, {}, TOO_LARGE), (429, {"Retry-After": "60"}, NOT_KEPT),
     (503, {"Retry-After": "120"}, NOT_KEPT), (504, {}, NOT_KEPT)],
    ids=["201", "401", "413", "429", "503", "504"],
)
def test_the_gateways_own_answers_are_printed_as_they_stand_with_the_status_deciding_the_exit(
        cell, tmp_path, monkeypatch, status, headers, exit_code):  # noqa: F811
    """A status the gateway answers for itself ends the block with that answer unread: the agent repeats its `outcome`."""
    key, app, _ = cell
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(CAP))
    file = tmp_path / "recording.bin"
    file.write_bytes(b"cloud bytes\n")

    with _listening(_answering_gateway(status, headers)) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(file))
        rc, output = _send(reply, file, tmp_path)

    assert rc == exit_code, output
    assert output.splitlines() == ['{"error":"gateway"}'], output


@needs_shell
def test_a_send_that_times_out_after_bytes_moved_says_the_outcome_is_not_known(cell, tmp_path, monkeypatch):  # noqa: F811
    key, app, _ = cell
    file = tmp_path / "recording.bin"
    file.write_bytes(b"cloud bytes\n")
    tools = tmp_path / "timeout-tools"
    tools.mkdir()
    # curl's own timeout: bytes may have reached the cell before the answer was lost.
    (tools / "curl").write_text("#!/bin/sh\ncat >/dev/null 2>&1 </dev/null\nprintf '000 2048'\nexit 28\n")
    (tools / "curl").chmod(0o755)

    with _listening(_answering_gateway(504, {})) as listener:
        _behind_gateway(monkeypatch, listener)
        reply = _save_source(app, key, str(file))
    rc, output = _send(reply, file, tmp_path, extra_path=tools)

    assert rc == NOT_KEPT
    assert output.splitlines() == [NOT_KNOWN], output
