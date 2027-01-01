"""A Cloud cell holds agent bytes only for the login the gateway proved (bridge-cloud-agent-uploads).

The gateway here is a stand-in that signs the same version-1 objects as the
Substrate gateway. Every request goes through the cell's real HTTP app, so the
bearer check, origin binding, authorization middleware and output filter all run.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from contextlib import contextmanager

import httpx
import jwt
import pytest
from _public_call import public_call
from _send_request import send_request
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jsonschema import Draft202012Validator

from evermatter import cloud_cell, cloud_containment, cloud_origin, server
from evermatter.__main__ import _attach_main

CELL_ID = "cellabcdefgh2345"
TOKEN = "cloud-cell-bearer-for-upload-tests-0001"  # noqa: S105 - test fixture
RESOURCE = "https://cloud.example/mcp/v1"
UPLOAD_URL = "https://cloud.example/upload"
LOGIN_A = {
    "tenant_id": "6f1c1b7e-2a4b-4c55-9d8e-0a1b2c3d4e5f",
    "cell_id": CELL_ID,
    "client_id": "https://client.example/oauth/metadata.json",
    "grant_id": "1d4f6a2e-5b3c-4e7d-8f9a-0b1c2d3e4f5a",
    "family_id": "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d",
    "resource": RESOURCE,
}
# The same app on the same tenant after another consent: a different grant and login family.
LOGIN_B = {**LOGIN_A, "grant_id": "2e5a7b3f-6c4d-4f8e-9a0b-1c2d3e4f5a6b",
           "family_id": "8b9c0d1e-2f3a-4b5c-9d6e-7f8a9b0c1d2e"}
ORIGINAL = b"\xef\xbb\xbf00:18:23 Speaker A: an exact original.\r\n\x00\xff"


def _sign(key, claims, audience, lifetime):
    now = int(time.time())
    return jwt.encode(
        {"v": 1, **claims, "iss": claims["resource"], "aud": audience, "iat": now,
         "exp": now + lifetime, "jti": str(uuid.uuid4())},
        key, algorithm="EdDSA", headers={"typ": "JWT"},
    )


def _mcp_origin(key, login):
    """The two headers the gateway adds to every MCP request it forwards to a selected cell."""
    return {
        "x-exomem-cloud-origin": _sign(key, {**login, "purpose": "mcp"}, "exomem-cloud-origin", 60),
        "x-exomem-cloud-upload-route": _sign(
            key, {**login, "upload_url": UPLOAD_URL}, "exomem-cloud-upload-route", 900
        ),
    }


def _upload_origin(key, login, ticket):
    """What the gateway's upload route sends the cell after rechecking the login."""
    return {
        "authorization": f"Bearer {TOKEN}",
        "x-exomem-cloud-upload-ticket": ticket,
        "x-exomem-cloud-origin": _sign(
            key, {**login, "purpose": "upload", "ticket_sha256": hashlib.sha256(ticket.encode()).hexdigest()},
            "exomem-cloud-origin", 60,
        ),
    }


def _configure_cell(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv("EVERMATTER_CLOUD_UPLOAD_PUBLIC_KEY", key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode())
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL_ID)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_TOKEN", TOKEN)
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL_TOKEN_PREVIOUS", raising=False)
    monkeypatch.delenv("EVERMATTER_CLOUD_READ_ONLY", raising=False)
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    return key


@pytest.fixture
def cell(vault, monkeypatch):
    """An upload cell as a cellctl that predates the proof key renders it: the upload key alone."""
    key = _configure_cell(monkeypatch)
    mcp = server.build_server(require_auth=True)
    app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
    try:
        yield key, app, vault
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()


@contextmanager
def _cell_with_keys(monkeypatch, *, upload_key: bool, proof_key: bool):
    """A cell given the gateway's public key under the upload name, the proof name, or both."""
    key = _configure_cell(monkeypatch)
    pem = os.environ["EVERMATTER_CLOUD_UPLOAD_PUBLIC_KEY"]
    if not upload_key:
        monkeypatch.delenv("EVERMATTER_CLOUD_UPLOAD_PUBLIC_KEY")
    if proof_key:
        monkeypatch.setenv("EVERMATTER_CLOUD_PROOF_PUBLIC_KEY", pem)
    mcp = server.build_server(require_auth=True)
    app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
    try:
        yield key, app
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()


@pytest.fixture
def enforcing_cell(vault, monkeypatch):
    """The same cell with the proof gate in enforce mode."""
    key = _configure_cell(monkeypatch)
    monkeypatch.setattr(cloud_containment, "ENFORCE", True)
    mcp = server.build_server(require_auth=True)
    app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
    try:
        yield key, app
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()


def _run(app, scenario):
    async def wrapped():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://cell.local"
            ) as client:
                return await scenario(client)
    return asyncio.run(wrapped())


async def _tool(client, name, arguments, origin, *, bearer=True):
    name, arguments = public_call(name, arguments)
    response = await client.post(
        "/mcp",
        headers={"accept": "application/json, text/event-stream", "content-type": "application/json",
                 "mcp-protocol-version": "2025-11-25", **({"authorization": f"Bearer {TOKEN}"} if bearer else {}),
                 **origin},
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
              "params": {"name": name, "arguments": arguments}},
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    payload = result.get("structuredContent") or json.loads(result["content"][0]["text"])
    return payload if "error" in payload else payload.get("result", payload)


def _prepare_arguments(lane="source"):
    return {"lane": lane, "hold": True, "expected_sha256": hashlib.sha256(ORIGINAL).hexdigest()}


async def _hold(client, origin, ticket):
    return await client.post(
        "/upload", headers=origin,
        files={"file": ("original.txt", ORIGINAL, "text/plain")}, data={"hold": "1", "lane": "source"},
    )


def _ticket(descriptor):
    return "exomem-upload:" + cloud_origin.envelope_nonce(descriptor["token"])


class _Gateway(httpx.BaseTransport):
    """The gateway's /upload relay: verify the capsule, then forward with fresh origin."""

    def __init__(self, key, app):
        self.key, self.app, self.capsules = key, app, []

    def handle_request(self, request):
        assert str(request.url) == UPLOAD_URL
        token = request.headers["authorization"].removeprefix("Bearer ")
        capsule = bytes.fromhex(token.removeprefix(cloud_origin.TOKEN_PREFIX).split(":")[0]).decode()
        route = jwt.decode(capsule, self.key.public_key(), algorithms=["EdDSA"],
                           audience="exomem-cloud-upload-route")
        self.capsules.append(route)
        login = {name: route[name] for name in LOGIN_A}
        headers = {**_upload_origin(self.key, login, "exomem-upload:" + cloud_origin.envelope_nonce(token)),
                   "content-type": request.headers["content-type"]}
        body = request.read()

        async def send():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app)) as client:
                return await client.post("http://cell.local/upload", headers=headers, content=body)
        response = asyncio.run(send())
        return httpx.Response(response.status_code, headers={"content-type": "application/json"},
                              content=response.content)


def test_cloud_reports_its_one_shot_cap_for_a_large_source(cell):
    from evermatter import upload_sessions

    key, app, _ = cell
    limit = upload_sessions.ticket_request_max_bytes()

    async def scenario(client):
        requested = {**_prepare_arguments(), "hold": False, "size_bytes": limit + 1}
        result = await _tool(client, "upload_files", requested, _mcp_origin(key, LOGIN_A))
        assert result["error"]["code"] == "TOO_LARGE"
        assert f"{limit:,}" in result["error"]["message"]
        assert "token" not in result

    _run(app, scenario)


def test_agent_handoff_cli_upload_and_capture_keep_exact_bytes_for_one_login(cell, tmp_path, capsys):
    key, app, vault = cell
    digest = hashlib.sha256(ORIGINAL).hexdigest()
    filename = 'meeting "spring".bin'

    async def prepare(client):
        listed = await client.post(
            "/mcp", headers={"accept": "application/json, text/event-stream", "content-type": "application/json",
                             "authorization": f"Bearer {TOKEN}", "mcp-protocol-version": "2025-11-25"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        tools = {tool["name"]: tool for tool in listed.json()["result"]["tools"]}
        assert "upload_files" in tools
        media = Draft202012Validator(tools["inspect_memory"]["inputSchema"])
        assert media.is_valid({"operation": "media.status", "arguments": {}})
        assert not media.is_valid({"operation": "media.video", "arguments": {"path": "sample.mp4"}})
        return await _tool(client, "upload_files", {
            **_prepare_arguments(), "size_bytes": len(ORIGINAL), "filename": filename,
        }, _mcp_origin(key, LOGIN_A))

    # The descriptor the agent saves has passed the cell's real output filter.
    descriptor = _run(app, prepare)
    assert set(descriptor) == {"token", "upload_url", "ttl_seconds", "hold", "lane", "expected_sha256",
                               "max_bytes", "handoff_status", "committed", "outcome", "if_transfer_fails", "next",
                               "filename", "store", "send"}
    assert descriptor["upload_url"] == UPLOAD_URL and descriptor["committed"] is False
    assert set(descriptor["send"]) == {"url", "ticket"} and descriptor["send"]["ticket"] == descriptor["token"]
    assert 0 < descriptor["ttl_seconds"] <= 900
    (tmp_path / "handoff.json").write_text(json.dumps(descriptor))
    (tmp_path / "original.bin").write_bytes(ORIGINAL)
    gateway = _Gateway(key, app)
    assert _attach_main(
        ["original.bin", "--handoff-file", str(tmp_path / "handoff.json"), "--root", str(tmp_path)],
        transport=gateway,
    ) == 0
    assert [{name: route[name] for name in LOGIN_A} for route in gateway.capsules] == [LOGIN_A]
    held = json.loads(capsys.readouterr().out)
    assert held["file"]["file_name"] == filename
    capture = {"title": "Exact meeting original", "source_kind": "session",
               "files": [held["file"]], "expected_sha256": digest}

    async def capture_twice(client):
        # Its own title: one client's identical retries share a terminal result across logins.
        other = await _tool(client, "capture_source", {**capture, "title": "Another login's attempt"},
                            _mcp_origin(key, LOGIN_B))
        owned = await _tool(client, "capture_source", capture, _mcp_origin(key, LOGIN_A))
        return other, owned

    other, owned = _run(app, capture_twice)
    [refused] = other["files"]
    assert refused["code"] == "HELD_UPLOAD_UNAVAILABLE" and other["summary"]["stored"] == 0
    [receipt] = owned["files"]
    assert receipt["outcome"] == "stored" and receipt["hash"] == digest
    assert (vault / receipt["stored_path"]).read_bytes() == ORIGINAL


def test_the_replys_own_send_values_hold_the_file_through_the_gateway(cell, tmp_path):
    # The cell's egress scrubber rewrote a bearer token written into the line, and the gateway refused the header.
    key, app, _ = cell
    descriptor = _run(app, lambda client: _tool(
        client, "upload_files", _prepare_arguments(), _mcp_origin(key, LOGIN_A)))
    (tmp_path / "original.bin").write_bytes(ORIGINAL)

    url, request = send_request(descriptor["send"], tmp_path / "original.bin", lane=descriptor["lane"])
    with httpx.Client(transport=_Gateway(key, app)) as gateway:
        sent = gateway.post(url, **request)

    assert sent.status_code == 201, sent.text
    assert sent.json()["state"] == "held" and sent.json()["hash"] == hashlib.sha256(ORIGINAL).hexdigest()


# The tool that adopts a held upload of each lane, and the arguments it takes besides the files.
_ADOPTING = {
    "evidence": ("preserve_artifacts", {"scope": "client-work", "category": "drafts"}),
    "source": ("capture_source", {"title": "Chosen draft", "source_kind": "session"}),
}


def _hold_through_the_cli(key, app, tmp_path, capsys, lane):
    """The agent's `evermatter attach`: a held handle for the original, issued to LOGIN_A."""
    descriptor = _run(app, lambda client: _tool(
        client, "upload_files", _prepare_arguments(lane), _mcp_origin(key, LOGIN_A)))
    (tmp_path / "handoff.json").write_text(json.dumps(descriptor))
    (tmp_path / "original.bin").write_bytes(ORIGINAL)
    assert _attach_main(
        ["original.bin", "--handoff-file", str(tmp_path / "handoff.json"), "--root", str(tmp_path)],
        transport=_Gateway(key, app),
    ) == 0
    return json.loads(capsys.readouterr().out)["file"]


def _adopt(app, key, lane, handle, **handle_fields):
    tool, destination = _ADOPTING[lane]
    adoption = {"key": "client:chosen-draft", "trigger": "user selected the draft",
                "selected_file_id": handle["file_id"]}
    arguments = {**destination, "adoption": adoption, "files": [{**handle, **handle_fields}]}
    origin = _mcp_origin(key, LOGIN_A)
    return _run(app, lambda client: _tool(client, tool, arguments, origin))


@pytest.mark.parametrize("lane", ["source", "evidence"])
def test_adopting_a_held_upload_stores_its_exact_bytes(cell, tmp_path, capsys, lane):
    key, app, vault = cell
    handle = _hold_through_the_cli(key, app, tmp_path, capsys, lane)

    [receipt] = _adopt(app, key, lane, handle)["files"]

    assert receipt["outcome"] == "stored", receipt
    assert (vault / receipt["stored_path"]).read_bytes() == ORIGINAL


def test_an_evidence_upload_with_a_place_has_a_status_here_that_settles_an_unclear_send(cell):
    """Defect: this ticket saves its file on arrival and had no status, so an agent could not settle a lost answer."""
    from evermatter import upload_handoff

    key, app, _ = cell

    async def prepare(client):
        return await _tool(client, "upload_files", {
            "lane": "evidence", "scope": "harbour", "category": "tables",
            "expected_sha256": hashlib.sha256(ORIGINAL).hexdigest()}, _mcp_origin(key, LOGIN_A))

    reply = _run(app, prepare)
    assert reply["saves_to"] and reply["status"], reply
    [read] = [step for step in reply["next"] if step["step"] == "status"]
    assert read["arguments"]["arguments"] == {"status": reply["status"]}
    with httpx.Client(transport=_Gateway(key, app)) as client:
        def send():
            return client.post(
                reply["send"]["url"], headers={"Authorization": "Bearer " + reply["send"]["ticket"]},
                files={"file": ("tides.txt", ORIGINAL, "text/plain")}, data={"hold": "1", "lane": "evidence"})

        first, again = send(), send()
    assert first.status_code == 201 and first.json()["stored_path"], first.text
    # The refusal cannot say that the file was saved, so the description sends the agent to the status.
    assert again.status_code == 401 and again.json()["outcome"] == upload_handoff.SENT_SPENT, again.text
    unclear = upload_handoff.send_request_help()["answer"]["unclear"]
    assert "already used" in unclear and "uploads.status" in unclear and "`status`" in unclear
    status = _run(app, lambda client: _tool(client, read["tool"], read["arguments"], _mcp_origin(key, LOGIN_A)))
    assert status["state"] == "saved" and status["receipt"]["stored_path"] == first.json()["stored_path"], status

    # Defect: for several files only each ticket says that it saves on arrival, and the description looked at the reply.
    async def prepare_two(client):
        return await _tool(client, "upload_files", {
            "lane": "evidence", "scope": "harbour", "category": "tables",
            "uploads": [{"filename": name, "size_bytes": len(data), "expected_sha256": hashlib.sha256(data).hexdigest()}
                        for name, data in (("east.txt", b"east\n"), ("west.txt", b"west\n"))]},
            _mcp_origin(key, LOGIN_A))

    several = _run(app, prepare_two)
    assert "saves_to" not in several and "status" not in several, several
    names = [ticket["status"] for ticket in several["tickets"] if ticket["saves_to"]]
    assert len(set(names)) == 2, several
    assert "the reply or that ticket has `saves_to`" in unclear


def test_a_refused_adoption_leaves_the_held_upload_to_retry(cell, tmp_path, capsys):
    key, app, vault = cell
    handle = _hold_through_the_cli(key, app, tmp_path, capsys, "evidence")

    # A file name that sanitizes to nothing is refused after the hold was claimed.
    [refused] = _adopt(app, key, "evidence", handle, file_name="...")["files"]
    [retried] = _adopt(app, key, "evidence", handle, file_name="draft.bin")["files"]

    assert (refused["outcome"], refused["code"]) == ("failed", "INVALID_PRESERVE")
    assert retried["outcome"] == "stored", retried
    assert (vault / retried["stored_path"]).read_bytes() == ORIGINAL


def test_a_legacy_evidence_duplicate_consumes_its_hold_without_storing_again(cell, tmp_path, capsys, monkeypatch):
    """A renamed held upload reuses old bytes and frees the session's upload quota."""
    from duplicate_fixtures import legacy_evidence_filing

    from evermatter import held_uploads, lexstore

    key, app, vault = cell
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "fts5")
    rel = legacy_evidence_filing(vault, ORIGINAL)
    assert lexstore.get_store(vault).rebuild_atomic()
    before = {path: path.read_bytes() for path in (vault / "Knowledge Base/Evidence").rglob("*") if path.is_file()}
    monkeypatch.setattr(held_uploads, "HOLD_MAX_COUNT", 1)
    handle = _hold_through_the_cli(key, app, tmp_path, capsys, "evidence")
    arguments = {"scope": "case", "category": "raw", "files": [{**handle, "file_name": "renamed.bin"}]}

    result = _run(app, lambda client: _tool(client, "preserve_artifacts", arguments, _mcp_origin(key, LOGIN_A)))
    [receipt] = result["files"]

    assert receipt["state"] == "already_stored", receipt
    assert receipt["duplicate_of"]["path"] == rel.removesuffix(".md")
    assert result["summary"] == {"stored": 0, "already_stored": 1, "failed": 0}
    assert {path: path.read_bytes() for path in (vault / "Knowledge Base/Evidence").rglob("*") if path.is_file()} == before
    # A fresh upload fits the one-hold quota only if reuse consumed the previous hold.
    next_handle = _hold_through_the_cli(key, app, tmp_path, capsys, "evidence")
    assert next_handle["file_id"] != handle["file_id"]


def test_another_logins_proof_cannot_spend_a_ticket(cell):
    key, app, _ = cell

    async def scenario(client):
        ticket = _ticket(await _tool(client, "upload_files", _prepare_arguments(), _mcp_origin(key, LOGIN_A)))
        crossed = await _hold(client, _upload_origin(key, LOGIN_B, ticket), ticket)
        owned = await _hold(client, _upload_origin(key, LOGIN_A, ticket), ticket)
        replayed = await _hold(client, _upload_origin(key, LOGIN_A, ticket), ticket)
        return crossed, owned, replayed

    crossed, owned, replayed = _run(app, scenario)
    assert crossed.status_code == 401 and crossed.json()["code"] == "UPLOAD_HANDOFF_UNAVAILABLE"
    # The refusal came before the claim: the issuing login still spends the ticket, once.
    assert owned.status_code == 201 and owned.json()["state"] == "held"
    assert replayed.status_code == 401


@pytest.mark.parametrize("refusal", ["no_proof", "other_ticket", "mcp_proof", "read_only"])
def test_receiver_refuses_before_claiming_the_ticket(cell, monkeypatch, refusal):
    key, app, _ = cell

    async def scenario(client):
        ticket = _ticket(await _tool(client, "upload_files", _prepare_arguments(), _mcp_origin(key, LOGIN_A)))
        headers = _upload_origin(key, LOGIN_A, ticket)
        if refusal == "no_proof":
            del headers["x-exomem-cloud-origin"]
        elif refusal == "other_ticket":
            headers["x-exomem-cloud-origin"] = _upload_origin(key, LOGIN_A, "exomem-upload:" + "0" * 64)[
                "x-exomem-cloud-origin"]
        elif refusal == "mcp_proof":
            headers["x-exomem-cloud-origin"] = _mcp_origin(key, LOGIN_A)["x-exomem-cloud-origin"]
        else:
            monkeypatch.setenv("EVERMATTER_CLOUD_READ_ONLY", "1")
        refused = await _hold(client, headers, ticket)
        monkeypatch.delenv("EVERMATTER_CLOUD_READ_ONLY", raising=False)
        proved = _upload_origin(key, LOGIN_A, ticket)
        del proved["authorization"]
        accepted = await _hold(client, proved, ticket)
        return refused, accepted

    refused, accepted = _run(app, scenario)
    assert refused.status_code == (503 if refusal == "read_only" else 401)
    if refusal == "read_only":
        assert refused.json()["code"] == "VAULT_READ_ONLY"
    assert accepted.status_code == 201


def test_handoff_needs_the_route_capsule_for_the_same_login(cell):
    key, app, _ = cell
    crossed = {**_mcp_origin(key, LOGIN_A),
               "x-exomem-cloud-upload-route": _mcp_origin(key, LOGIN_B)["x-exomem-cloud-upload-route"]}

    async def scenario(client):
        return (await _tool(client, "upload_files", _prepare_arguments(), crossed),
                await _tool(client, "download_files", {"pages": ["x.pdf"]},
                            _mcp_origin(key, LOGIN_A)))

    unverified, download = _run(app, scenario)
    assert "no verified gateway origin" in json.dumps(unverified)
    # A download of a path that is no readable original is refused without saying whether it exists.
    assert "ORIGINAL_UNAVAILABLE" in json.dumps(download)


def test_a_proof_without_a_route_capsule_binds_the_login_and_publishes_no_handoff(cell, caplog):
    """The gateway sends the capsule only to a cell that serves upload handoffs; every cell gets the proof."""
    key, app, _ = cell
    caplog.set_level(logging.INFO)
    proof_only = {"x-exomem-cloud-origin": _mcp_origin(key, LOGIN_A)["x-exomem-cloud-origin"]}

    async def scenario(client):
        listed = await _list_tools(client, headers=proof_only)
        return listed, await _tool(client, "upload_files", _prepare_arguments(), proof_only)

    listed, handoff = _run(app, scenario)

    assert listed.status_code == 200
    # Each of the two MCP requests reports a valid proof alongside its bearer.
    request_ids = [record.fields["request_id"] for record in caplog.records
                   if getattr(record, "event", None) == "http_request"]
    assert len(set(request_ids)) == 2
    assert [record.fields for record in _credential_events(caplog)] == [
        {"credential": "both", "proof": "valid", "verdict": "pass", "cell_id": CELL_ID, "request_id": request_id}
        for request_id in request_ids]
    # Refused as an unavailable handoff, not as a missing login: the proof bound the origin, and no ticket was issued.
    assert "UPLOAD_HANDOFF_UNAVAILABLE" in json.dumps(handoff) and "no verified gateway origin" not in json.dumps(handoff)
    assert cloud_origin.verify_request(proof_only) == cloud_origin.RequestOrigin(cloud_origin.Origin(**LOGIN_A), None)


def test_a_cell_with_only_the_proof_key_verifies_proofs_and_serves_no_upload_route(vault, monkeypatch, caplog):
    """Every cell gets the proof key; only an upload cell gets the upload key, which stays the route switch."""
    caplog.set_level(logging.INFO)
    with _cell_with_keys(monkeypatch, upload_key=False, proof_key=True) as (key, app):
        proof_only = {"x-exomem-cloud-origin": _mcp_origin(key, LOGIN_A)["x-exomem-cloud-origin"]}

        async def scenario(client):
            return (await _list_tools(client, headers=proof_only), await client.post("/upload"),
                    await client.get("/download", params={"path": "x.pdf"}))

        listed, upload, download = _run(app, scenario)

    assert listed.status_code == 200
    assert _one_credential_event(caplog) == {
        "credential": "both", "proof": "valid", "verdict": "pass", "cell_id": CELL_ID,
        "request_id": listed.headers["x-exomem-request-id"]}
    assert (upload.status_code, download.status_code) == (404, 404)


def test_an_upload_cell_with_both_keys_publishes_a_handoff_and_serves_the_upload_route(vault, monkeypatch):
    with _cell_with_keys(monkeypatch, upload_key=True, proof_key=True) as (key, app):
        async def scenario(client):
            return (await _tool(client, "upload_files", _prepare_arguments(), _mcp_origin(key, LOGIN_A)),
                    await client.post("/upload"))

        descriptor, upload = _run(app, scenario)

    assert descriptor["upload_url"] == UPLOAD_URL and descriptor["committed"] is False
    assert upload.status_code == 401  # registered, and refused for want of the cell bearer


def test_two_different_keys_verify_with_the_proof_key_and_never_try_both(vault, monkeypatch):
    with _cell_with_keys(monkeypatch, upload_key=True, proof_key=True) as (upload_signer, _app):
        proof_signer = Ed25519PrivateKey.generate()
        monkeypatch.setenv("EVERMATTER_CLOUD_PROOF_PUBLIC_KEY", proof_signer.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())

        assert cloud_origin.verify_request(_mcp_origin(proof_signer, LOGIN_A)) is not None
        assert cloud_origin.verify_request(_mcp_origin(upload_signer, LOGIN_A)) is None


def test_staging_a_proof_key_keeps_both_gateway_signers_valid(vault, monkeypatch):
    with _cell_with_keys(monkeypatch, upload_key=False, proof_key=True) as (current, _app):
        next_signer = Ed25519PrivateKey.generate()
        next_proof = _mcp_origin(next_signer, LOGIN_A)
        assert cloud_origin.verify_request(next_proof) is None

        monkeypatch.setenv("EVERMATTER_CLOUD_PROOF_NEXT_PUBLIC_KEY", next_signer.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode())
        assert cloud_origin.verify_request(next_proof).origin == cloud_origin.Origin(**LOGIN_A)
        assert cloud_origin.verify_request(_mcp_origin(current, LOGIN_A)) is not None


@pytest.mark.parametrize("capsule", ["not.a.jwt", ""])
def test_a_route_capsule_that_is_present_but_invalid_still_rejects_the_proof(cell, capsule):
    """A bad capsule is never dropped to serve the request as capsule-less."""
    key, _, _ = cell
    headers = {**_mcp_origin(key, LOGIN_A), "x-exomem-cloud-upload-route": capsule}

    assert cloud_origin.verify_request(headers) is None


def test_the_gateway_headers_verify_under_the_renamed_spelling(cell):
    """During the rename a gateway on the `x-evermatter-` spelling reaches the cell."""
    key, _, _ = cell
    headers = {
        "x-evermatter-cloud-origin": _mcp_origin(key, LOGIN_A)["x-exomem-cloud-origin"],
        "x-evermatter-cloud-upload-route": _mcp_origin(key, LOGIN_A)["x-exomem-cloud-upload-route"],
    }

    origin = cloud_origin.verify_request(headers)

    assert origin is not None
    assert origin.route is not None


@pytest.mark.parametrize("header", ["x-exomem-cloud-origin", "x-exomem-cloud-upload-route"])
def test_a_conflicting_renamed_spelling_refuses_the_origin(cell, header):
    """Both spellings present with different values is malformed, not one winning."""
    key, _, _ = cell
    renamed = "x-evermatter-" + header.removeprefix("x-exomem-")
    headers = {**_mcp_origin(key, LOGIN_A), renamed: "forged"}

    assert cloud_origin.verify_request(headers) is None


@pytest.mark.parametrize("change", ["expired", "route_audience", "other_cell", "long_life", "extra_claim",
                                    "other_key", "issuer"])
def test_origin_proof_rejects_each_altered_field(cell, change):
    key, _, _ = cell
    login, audience, lifetime, signer, extra = dict(LOGIN_A), "exomem-cloud-origin", 60, key, {}
    if change == "route_audience":
        audience = "exomem-cloud-upload-route"
    elif change == "other_cell":
        login["cell_id"] = "cellzzzzzzzz2345"
    elif change == "long_life":
        lifetime = 61
    elif change == "extra_claim":
        extra = {"scope": "exomem.write"}
    elif change == "other_key":
        signer = Ed25519PrivateKey.generate()
    proof = _sign(signer, {**login, "purpose": "mcp", **extra}, audience, lifetime)
    if change == "expired":
        proof = _sign(key, {**login, "purpose": "mcp"}, audience, 60)
        claims = jwt.decode(proof, options={"verify_signature": False})
        proof = jwt.encode({**claims, "iat": claims["iat"] - 120, "exp": claims["exp"] - 120}, key,
                           algorithm="EdDSA", headers={"typ": "JWT"})
    if change == "issuer":
        claims = jwt.decode(proof, options={"verify_signature": False})
        proof = jwt.encode({**claims, "iss": "https://elsewhere.example/mcp"}, key, algorithm="EdDSA",
                           headers={"typ": "JWT"})
    headers = {**_mcp_origin(key, LOGIN_A), "x-exomem-cloud-origin": proof}
    assert cloud_origin.verify_request(headers) is None
    assert cloud_origin.verify_request(_mcp_origin(key, LOGIN_A)) is not None


@pytest.mark.parametrize("token", [
    cloud_origin.TOKEN_PREFIX + "6579" + "4A" + ":" + "0" * 64,
    cloud_origin.TOKEN_PREFIX + "65794a:" + "0" * 63,
    cloud_origin.TOKEN_PREFIX + "65794a" + ":" + "0" * 64 + ":extra",
    cloud_origin.TOKEN_PREFIX + "ff" + ":" + "0" * 64,
    cloud_origin.TOKEN_PREFIX + "61" * 4096 + ":" + "0" * 64,
])
def test_cli_refuses_an_altered_cloud_token_before_sending(tmp_path, token):
    (tmp_path / "original.bin").write_bytes(ORIGINAL)
    (tmp_path / "handoff.json").write_text(json.dumps({
        "token": token, "upload_url": UPLOAD_URL, "ttl_seconds": 900, "hold": True, "lane": "source",
        "expected_sha256": hashlib.sha256(ORIGINAL).hexdigest(), "max_bytes": 1024,
        "handoff_status": "handoff_prepared", "committed": False,
    }))

    def never_send(request):
        pytest.fail("an altered token reached the network")
    assert _attach_main(
        ["original.bin", "--handoff-file", str(tmp_path / "handoff.json"), "--root", str(tmp_path)],
        transport=httpx.MockTransport(never_send),
    ) == 2


# Report mode accepts either credential on MCP. The same event records the credential in both modes.
PROOF_GATE_EVENT = "cloud_request_credential"


async def _list_tools(client, *, bearer=True, headers=None):
    return await client.post(
        "/mcp",
        headers={"accept": "application/json, text/event-stream", "content-type": "application/json",
                 "mcp-protocol-version": "2025-11-25", **({"authorization": f"Bearer {TOKEN}"} if bearer else {}),
                 **(headers or {})},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
    )


def _credential_events(caplog):
    return [record for record in caplog.records if getattr(record, "event", None) == PROOF_GATE_EVENT]


def _one_credential_event(caplog):
    (record,) = _credential_events(caplog)
    return record.fields


def test_report_mode_serves_a_bearer_alone_and_logs_it(cell, caplog):
    _key, app, _vault = cell
    caplog.set_level(logging.INFO)

    response = _run(app, lambda client: _list_tools(client))

    assert response.status_code == 200
    assert _one_credential_event(caplog) == {
        "credential": "bearer_only", "proof": "absent", "verdict": "would_refuse", "cell_id": CELL_ID,
        "request_id": response.headers["x-exomem-request-id"]}


def test_report_mode_logs_a_bearer_with_a_valid_proof_as_both(cell, caplog):
    key, app, _vault = cell
    caplog.set_level(logging.INFO)

    headers = {**_mcp_origin(key, LOGIN_A), "x-exomem-request-id": "unusable-correlation-id"}
    response = _run(app, lambda client: _list_tools(client, headers=headers))

    assert response.status_code == 200
    request_id = response.headers["x-exomem-request-id"]
    (access_log,) = [record.fields for record in caplog.records if getattr(record, "event", None) == "http_request"]
    assert access_log["request_id"] == request_id
    assert access_log["status"] == 200
    assert _one_credential_event(caplog) == {
        "credential": "both", "proof": "valid", "verdict": "pass", "cell_id": CELL_ID, "request_id": request_id}


def test_report_mode_serves_a_forged_proof_as_bearer_only_and_names_the_proof_invalid(cell, caplog):
    _key, app, _vault = cell
    caplog.set_level(logging.INFO)
    forger = Ed25519PrivateKey.generate()

    response = _run(app, lambda client: _list_tools(client, headers=_mcp_origin(forger, LOGIN_A)))

    assert response.status_code == 200
    assert _one_credential_event(caplog) == {
        "credential": "bearer_only", "proof": "invalid", "verdict": "would_refuse", "cell_id": CELL_ID,
        "request_id": response.headers["x-exomem-request-id"]}


def test_report_mode_accepts_a_verified_gateway_proof_without_a_bearer(cell, caplog):
    key, app, _vault = cell
    caplog.set_level(logging.INFO)

    async def scenario(client):
        proofs = _mcp_origin(key, LOGIN_A)
        wrong_cell = _mcp_origin(key, {**LOGIN_A, "cell_id": "cellzzzzzzzz2345"})
        return (await _list_tools(client, bearer=False, headers=proofs),
                await _list_tools(client, bearer=False, headers=wrong_cell),
                await _list_tools(client, bearer=False))

    proof_only, wrong_cell, neither = _run(app, scenario)

    assert (proof_only.status_code, wrong_cell.status_code, neither.status_code) == (200, 401, 401)
    assert [record.fields["credential"] for record in _credential_events(caplog)] == [
        "proof_only", "neither", "neither",
    ]


def test_cell_without_either_authentication_method_refuses_startup(vault, monkeypatch):
    _configure_cell(monkeypatch)
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL_TOKEN")
    monkeypatch.delenv("EVERMATTER_CLOUD_UPLOAD_PUBLIC_KEY")
    monkeypatch.delenv("EVERMATTER_CLOUD_PROOF_PUBLIC_KEY", raising=False)

    with pytest.raises(cloud_cell.CloudConfigError, match="requires a gateway proof key or a cell bearer"):
        server.build_server(require_auth=True)


def test_stateful_cloud_mcp_keeps_the_bearer_gate(vault, monkeypatch, caplog):
    key = _configure_cell(monkeypatch)
    caplog.set_level(logging.INFO)
    mcp = server.build_server(require_auth=True)
    try:
        app = mcp.http_app(stateless_http=False, json_response=True)

        async def scenario(client):
            headers = {"accept": "application/json, text/event-stream", **_mcp_origin(key, LOGIN_A)}
            initialize = {
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "cloud-test", "version": "1"}},
            }
            proof_only = await client.post("/mcp", headers=headers, json=initialize)
            both = await client.post("/mcp", headers={**headers, "authorization": f"Bearer {TOKEN}"},
                                     json=initialize)
            return proof_only.status_code, both.status_code

        assert _run(app, scenario) == (401, 200)
        assert _credential_events(caplog) == []
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()


@pytest.mark.parametrize("transport", ["http", "sse"])
def test_bearer_free_cell_refuses_a_stateful_transport(vault, monkeypatch, transport):
    _configure_cell(monkeypatch)
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL_TOKEN")
    mcp = server.build_server(require_auth=True)
    try:
        with pytest.raises(cloud_cell.CloudConfigError, match="requires a cell bearer"):
            mcp.http_app(transport=transport, stateless_http=False)
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()


def test_cell_without_a_bearer_starts_and_accepts_a_proof(vault, monkeypatch):
    key = _configure_cell(monkeypatch)
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL_TOKEN")
    mcp = server.build_server(require_auth=True)
    try:
        app = mcp.http_app(stateless_http=True, json_response=True)

        async def scenario(client):
            handoff = await _tool(client, "upload_files", _prepare_arguments(), _mcp_origin(key, LOGIN_A),
                                  bearer=False)
            return (handoff,
                    await _list_tools(client, bearer=False))

        handoff, neither = _run(app, scenario)
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()

    assert handoff["upload_url"] == UPLOAD_URL and handoff["committed"] is False
    assert neither.status_code == 401


def test_a_gateway_proof_must_satisfy_the_routes_required_scopes(vault, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    key = _configure_cell(monkeypatch)
    mcp = server.build_server(require_auth=True)
    try:
        mcp.auth.required_scopes.append("cloud:extra-test-scope")
        app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
        response = _run(app, lambda client: _list_tools(client, bearer=False, headers=_mcp_origin(key, LOGIN_A)))
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()

    assert response.status_code == 403
    assert response.json()["error"] == "insufficient_scope"
    request_id = response.headers["x-exomem-request-id"]
    (access_log,) = [record.fields for record in caplog.records if getattr(record, "event", None) == "http_request"]
    assert access_log["request_id"] == request_id
    assert access_log["status"] == 403
    assert _one_credential_event(caplog)["request_id"] == request_id
    assert _one_credential_event(caplog)["proof"] == "valid"


def test_report_mode_without_a_gateway_key_logs_a_bearer_as_bearer_only_with_the_proof_unconfigured(
        cell, monkeypatch, caplog):
    _key, app, _vault = cell
    monkeypatch.delenv("EVERMATTER_CLOUD_UPLOAD_PUBLIC_KEY")
    caplog.set_level(logging.INFO)

    response = _run(app, lambda client: _list_tools(client))

    assert response.status_code == 200
    assert _one_credential_event(caplog) == {
        "credential": "bearer_only", "proof": "unconfigured", "verdict": "would_refuse", "cell_id": CELL_ID,
        "request_id": response.headers["x-exomem-request-id"]}


def test_credential_event_carries_no_token_or_claim(cell, caplog):
    key, app, _vault = cell
    caplog.set_level(logging.INFO)
    headers = _mcp_origin(key, LOGIN_A)

    _run(app, lambda client: _list_tools(client, headers=headers))

    text = json.dumps(vars(_credential_events(caplog)[0]), default=str)
    assert not [secret for secret in (TOKEN, *headers.values(), LOGIN_A["tenant_id"], LOGIN_A["client_id"])
                if secret in text]


def test_health_routes_are_not_gated_or_logged(cell, caplog):
    _key, app, _vault = cell
    caplog.set_level(logging.INFO)

    async def probe(client):
        return await client.get("/health")

    assert _run(app, probe).status_code == 200
    assert _credential_events(caplog) == []


def test_enforce_mode_refuses_a_bearer_alone_and_serves_a_valid_proof(enforcing_cell, caplog):
    key, app = enforcing_cell
    caplog.set_level(logging.INFO)

    bearer_only = _run(app, lambda client: _list_tools(client))
    forged = _run(app, lambda client: _list_tools(client, headers=_mcp_origin(Ed25519PrivateKey.generate(), LOGIN_A)))
    both = _run(app, lambda client: _list_tools(client, headers=_mcp_origin(key, LOGIN_A)))

    assert (bearer_only.status_code, forged.status_code, both.status_code) == (401, 401, 200)
    assert [record.fields["verdict"] for record in _credential_events(caplog)] == ["refused", "refused", "pass"]


def test_enforce_mode_without_a_gateway_key_refuses_every_mcp_request_and_keeps_health(enforcing_cell, monkeypatch):
    _key, app = enforcing_cell
    monkeypatch.delenv("EVERMATTER_CLOUD_UPLOAD_PUBLIC_KEY")

    async def scenario(client):
        return await _list_tools(client), await client.get("/health")

    mcp, health = _run(app, scenario)

    assert (mcp.status_code, health.status_code) == (401, 200)
