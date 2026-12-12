"""Resumable upload sessions behind the gateway on a Cloud cell (add-cloud-upload-sessions).

The gateway stand-in signs the same version-1 objects as Substrate: the resumable
envelope's route capsule, the `upload` proof at session create, the `upload-session`
proof on every session request, and the session capsule that is the composite
secret's hex half. It splits the composite at the first colon and forwards only the
cell secret, as the wire contract requires. Every request runs the cell's real app.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import jwt
import pytest
from test_cloud_upload_bridge import (
    LOGIN_A,
    LOGIN_B,
    UPLOAD_URL,
    _configure_cell,
    _run,
    _sign,
    _tool,
)

from evermatter import cloud_origin, server, upload_handoff, upload_sessions, wire_headers
from evermatter.__main__ import _attach_main

ROOT = Path(__file__).resolve().parents[1]
SESSION_AUDIENCE = "exomem-cloud-upload-session"
SESSION_MAX_BYTES = 200 * 1024 * 1024
# A file above the patched one-request limit and under the session cap goes in parts.
DATA = os.urandom(4096)
MCP_ROUTE_AUDIENCE = "exomem-cloud-upload-route"


def _mcp(key):
    """The two headers the gateway adds to every MCP request it forwards to a selected cell."""
    return {
        "x-exomem-cloud-origin": _sign(key, {**LOGIN_A, "purpose": "mcp"}, "exomem-cloud-origin", 60),
        "x-exomem-cloud-upload-route": _sign(
            key, {**LOGIN_A, "upload_url": UPLOAD_URL}, MCP_ROUTE_AUDIENCE, 900),
    }


def _session_cell_env(monkeypatch, *, sessions: bool):
    key = _configure_cell(monkeypatch)
    # Small request and part bounds keep the test file small; the cap stays above 100 MiB.
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "2048")
    monkeypatch.setenv("EVERMATTER_UPLOAD_EDGE_MAX_BYTES", "2048")
    monkeypatch.setenv("EVERMATTER_UPLOAD_SESSION_MAX_BYTES", str(SESSION_MAX_BYTES))
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 1024)
    monkeypatch.setattr(upload_sessions, "MAX_PATCH_BYTES", 2048)
    if sessions:
        monkeypatch.setenv(cloud_origin.UPLOAD_SESSIONS_ENV, "1")
    else:
        monkeypatch.delenv(cloud_origin.UPLOAD_SESSIONS_ENV, raising=False)
    return key


@pytest.fixture
def session_cell(vault, monkeypatch):
    """An upload cell whose session switch is on."""
    key = _session_cell_env(monkeypatch, sessions=True)
    mcp = server.build_server(require_auth=True)
    app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
    try:
        yield key, app, vault
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()


@pytest.fixture
def plain_cell(vault, monkeypatch):
    """The same upload cell without the session switch: no routes, no resumable handoffs."""
    key = _session_cell_env(monkeypatch, sessions=False)
    mcp = server.build_server(require_auth=True)
    app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
    try:
        yield key, app, vault
    finally:
        mcp._evermatter_local_runtime_activation._shutdown.set()


def _session_capsule(key, login, session_id):
    """The capsule whose hex half of the composite secret binds one session, as the contract names it."""
    return _sign(key, {**login, "session_id": session_id}, SESSION_AUDIENCE, 259200)


class _SessionGateway(httpx.BaseTransport):
    """The gateway's session relay: verify the capsules, sign the proofs, split the composite secret."""

    def __init__(self, key, app, *, spellings=("legacy",)):
        self.key, self.app = key, app
        self.cell_tickets = []
        # Which spellings of each internal header the relay writes: the contract's gateway writes both.
        self.spellings = spellings

    def _spelled(self, headers):
        written = {}
        for name, value in headers.items():
            renamed = wire_headers.alias(name)
            if renamed is None:
                written[name] = value
                continue
            if "legacy" in self.spellings:
                written[name] = value
            if "renamed" in self.spellings:
                written[renamed] = value
        return written

    def _login_from_envelope(self, token):
        capsule_hex = token.removeprefix(cloud_origin.RESUMABLE_TOKEN_PREFIX).split(":")[0]
        route = jwt.decode(
            bytes.fromhex(capsule_hex), self.key.public_key(), algorithms=["EdDSA"],
            audience=MCP_ROUTE_AUDIENCE,
        )
        return {name: route[name] for name in LOGIN_A}

    def _forward(self, method, path, headers, body):
        async def send():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app)) as client:
                return await client.request(method, "http://cell.local" + path, headers=headers, content=body)
        response = asyncio.run(send())
        return httpx.Response(response.status_code, headers=dict(response.headers), content=response.content)

    def _create(self, request):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        nonce = cloud_origin.resumable_envelope_nonce(token)
        if nonce is None:
            return httpx.Response(401, json={"error": "not a resumable envelope"})
        login = self._login_from_envelope(token)
        cell_ticket = "exomem-upload-resumable:" + nonce
        self.cell_tickets.append(cell_ticket)
        response = self._forward(
            "POST", upload_sessions.SESSIONS_PATH,
            self._spelled({
                "x-exomem-cloud-upload-ticket": cell_ticket,
                "x-exomem-cloud-origin": _sign(
                    self.key,
                    {**login, "purpose": "upload",
                     "ticket_sha256": hashlib.sha256(cell_ticket.encode()).hexdigest()},
                    "exomem-cloud-origin", 60,
                ),
                "tus-resumable": request.headers.get("tus-resumable", ""),
                "upload-length": request.headers.get("upload-length", ""),
                "upload-metadata": request.headers.get("upload-metadata", ""),
            }),
            b"",
        )
        if response.status_code == 201:
            # The contract's `headers.location`: the cell's relative path, relayed unchanged; attach requires it.
            assert response.headers["location"].startswith(upload_sessions.SESSIONS_PATH + "/")
            session_id = response.headers["location"].removeprefix(upload_sessions.SESSIONS_PATH + "/")
            capsule = _session_capsule(self.key, login, session_id)
            # The contract's composite secret: <session capsule hex>:<cell secret>, split at the first colon.
            response.headers[upload_sessions.SECRET_HEADER] = (
                capsule.encode("ascii").hex() + ":" + response.headers[upload_sessions.SECRET_HEADER]
            )
            for name, value in self._spelled({upload_sessions.SECRET_HEADER: response.headers[upload_sessions.SECRET_HEADER]}).items():
                response.headers[name] = value
        return response

    def _session(self, request):
        session_id = request.url.path.removeprefix(upload_sessions.SESSIONS_PATH + "/")
        composite = wire_headers.read(request.headers.get, upload_sessions.SECRET_HEADER) or ""
        capsule_hex, _, cell_secret = composite.partition(":")
        claims = jwt.decode(
            bytes.fromhex(capsule_hex), self.key.public_key(), algorithms=["EdDSA"],
            audience=SESSION_AUDIENCE,
        )
        assert claims["session_id"] == session_id
        login = {name: claims[name] for name in LOGIN_A}
        headers = self._spelled({
            "x-exomem-cloud-origin": _sign(
                self.key, {**login, "purpose": "upload-session", "session_id": session_id},
                "exomem-cloud-origin", 60,
            ),
            upload_sessions.SECRET_HEADER: cell_secret,
            "tus-resumable": request.headers.get("tus-resumable", ""),
        })
        for name in ("upload-offset", "content-type"):
            if name in request.headers:
                headers[name] = request.headers[name]
        return self._forward(request.method, request.url.path, headers, request.read())

    def handle_request(self, request):
        if request.url.path == upload_sessions.SESSIONS_PATH:
            return self._create(request)
        if request.url.path.startswith(upload_sessions.SESSIONS_PATH + "/"):
            return self._session(request)
        return httpx.Response(404, json={"error": "the gateway has no such route"})


def _prepare(client, key, size, lane="source", hold=True, **extra):
    arguments = {"lane": lane, "size_bytes": size, "filename": "recording.bin",
                 "expected_sha256": hashlib.sha256(DATA).hexdigest(), **extra}
    if hold is not None:
        arguments["hold"] = hold
    return _tool(client, "upload_files", arguments, _mcp(key))


def _session_headers(key, session_id, login=LOGIN_A):
    return {
        "x-exomem-cloud-origin": _sign(
            key, {**login, "purpose": "upload-session", "session_id": session_id},
            "exomem-cloud-origin", 60)
    }


def test_proof_field_sets_equal_the_contract():
    contract = json.loads((ROOT / "infra/contracts/cloud-upload-sessions-v1.json").read_text())
    common = set(contract["proofs"]["common_fields"])
    assert contract["proofs"]["audience"] == "exomem-cloud-origin"
    assert contract["proofs"]["lifetime_seconds"] == cloud_origin._PROOF_LIFETIME
    for purpose, extra in (("upload", {"ticket_sha256"}), ("upload-session", {"session_id"})):
        assert common | set(contract["proofs"]["purposes"][purpose]["fields"]) == (
            set(cloud_origin._PROOF_FIELDS) | extra), purpose
    assert set(contract["session_capsule"]["fields"]) == common | {"session_id"}
    assert contract["composite_secret"]["grammar"] == "<session capsule as lowercase hex>:<cell secret>"


def test_paths_headers_prefixes_and_ids_equal_the_contract():
    """Catches a cell constant that drifts from the wire contract the gateway reads, so the two stop meeting."""
    contract = json.loads((ROOT / "infra/contracts/cloud-upload-sessions-v1.json").read_text())
    assert contract["paths"]["create"] == upload_sessions.SESSIONS_PATH
    assert contract["paths"]["session"] == upload_sessions.SESSIONS_PATH + "/{id}"
    assert contract["headers"]["session_secret"] == upload_sessions.SECRET_HEADER
    assert (contract["headers"]["origin_proof"], contract["headers"]["route_capsule"], contract["headers"]["cell_ticket"]) == (
        cloud_origin.ORIGIN_HEADER, cloud_origin.ROUTE_HEADER, cloud_origin.TICKET_HEADER)
    assert [(envelope["envelope_prefix"], envelope["ticket_prefix"]) for envelope in contract["envelopes"]] == [
        (cloud_origin.TOKEN_PREFIX, upload_handoff.TOKEN_PREFIX),
        (cloud_origin.RESUMABLE_TOKEN_PREFIX, upload_handoff.RESUMABLE_PREFIX)]
    pattern = re.compile(contract["session_id_pattern"])
    for session_id in ("ab" * 16, upload_sessions.SOURCE_ID_PREFIX + "ab" * 16, "AB" * 16, "ab" * 15,
                       "other-" + "ab" * 16, upload_sessions.SOURCE_ID_PREFIX + "ab" * 17):
        assert upload_sessions.valid_session_id(session_id) == bool(pattern.fullmatch(session_id)), session_id


def test_session_routes_and_handoff_absent_without_the_switch(plain_cell):
    key, app, _ = plain_cell

    async def scenario(client):
        # The tool refuses a large file with the one-shot cap; no resumable handoff is offered.
        result = await _prepare(client, key, len(DATA))
        assert result["error"]["code"] == "TOO_LARGE"
        assert "resumable" not in result and "token" not in result
        # And no session route exists to prove: a create and a session read both get the 404.
        session_id = "source-" + "00" * 16
        for method, path in (("POST", upload_sessions.SESSIONS_PATH),
                             ("HEAD", upload_sessions.SESSIONS_PATH + "/" + session_id)):
            refused = await client.request(method, path, headers=_session_headers(key, session_id))
            assert refused.status_code == 404, refused.text

    _run(app, scenario)


def test_a_session_request_needs_the_upload_session_proof_for_its_id(session_cell):
    key, app, _ = session_cell
    session_id = "source-" + "ab" * 16

    async def scenario(client):
        # No proof, a proof for another session, and a wrong purpose are all refused the same way,
        # before a body byte is read: the 4 KiB body never reaches a session write.
        refused = []
        wrong_purpose = {"x-exomem-cloud-origin": _sign(
            key, {**LOGIN_A, "purpose": "upload", "ticket_sha256": "0" * 64},
            "exomem-cloud-origin", 60)}
        for headers in ({}, _session_headers(key, "source-" + "cd" * 16), wrong_purpose):
            response = await client.patch(
                upload_sessions.SESSIONS_PATH + "/" + session_id,
                headers={"tus-resumable": upload_sessions.TUS_VERSION, "upload-offset": "0",
                         "content-type": "application/offset+octet-stream", **headers},
                content=DATA)
            refused.append((response.status_code, response.json().get("code")))
        return refused

    for status, code in _run(app, scenario):
        assert (status, code) == (401, "UPLOAD_HANDOFF_UNAVAILABLE")


def test_read_only_preserves_the_ticket_and_refuses_an_incomplete_session_only_to_its_owner(session_cell, monkeypatch):
    """A refused open must leave the ticket usable. Only the owner learns why a session cannot resume."""
    key, app, _ = session_cell
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        with monkeypatch.context() as frozen:
            frozen.setenv("EVERMATTER_CLOUD_READ_ONLY", "1")
            refused = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
            assert (refused.status_code, refused.json()["code"]) == (503, "VAULT_READ_ONLY")
        created = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    assert created.status_code == 201, created.text
    path = created.headers["location"]
    session_id = path.removeprefix(upload_sessions.SESSIONS_PATH + "/")
    cell_secret = created.headers[upload_sessions.SECRET_HEADER].partition(":")[2]
    monkeypatch.setenv("EVERMATTER_CLOUD_READ_ONLY", "1")

    async def scenario(client):
        for login, status, code in ((LOGIN_B, 404, "UPLOAD_SESSION_NOT_FOUND"), (LOGIN_A, 503, "VAULT_READ_ONLY")):
            for method in ("HEAD", "GET", "PATCH", "DELETE"):
                headers = {**_session_headers(key, session_id, login), upload_sessions.SECRET_HEADER: cell_secret,
                           "tus-resumable": upload_sessions.TUS_VERSION}
                if method == "PATCH":
                    headers.update({"upload-offset": "0", "content-type": "application/offset+octet-stream"})
                response = await client.request(method, path, headers=headers,
                                                content=DATA[:1024] if method == "PATCH" else None)
                assert response.status_code == status, (method, response.text)
                if method != "HEAD":
                    assert response.json()["code"] == code

    _run(app, scenario)


def test_attach_creates_resumes_and_commits_through_the_gateway(session_cell, tmp_path, capsys):
    key, app, vault = session_cell
    digest = hashlib.sha256(DATA).hexdigest()
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    assert descriptor["resumable"]["create_url"] == (
        UPLOAD_URL.removesuffix("/upload") + upload_sessions.SESSIONS_PATH)
    assert descriptor["token"].startswith(cloud_origin.RESUMABLE_TOKEN_PREFIX)
    (tmp_path / "handoff.json").write_text(json.dumps(descriptor))
    (tmp_path / "recording.bin").write_bytes(DATA)
    gateway = _SessionGateway(key, app)

    assert _attach_main(
        ["recording.bin", "--handoff-file", str(tmp_path / "handoff.json"), "--root", str(tmp_path)],
        transport=gateway,
    ) == 0

    receipt = json.loads(capsys.readouterr().out)
    assert receipt["file"]["file_name"] == "recording.bin"
    assert gateway.cell_tickets == [
        "exomem-upload-resumable:" + cloud_origin.resumable_envelope_nonce(descriptor["token"])]
    # The commit ran on its own thread after the last part's request: the held handle redeems.
    adoption = {"key": "client:recording", "trigger": "user selected the recording",
                "selected_file_id": receipt["file"]["file_id"]}
    arguments = {"title": "The recording", "source_kind": "session", "adoption": adoption,
                 "files": [receipt["file"]]}
    stored = _run(app, lambda client: _tool(client, "capture_source", arguments, _mcp(key)))
    [row] = stored["files"]
    assert row["outcome"] == "stored" and row["hash"] == digest, row
    assert (vault / row["stored_path"]).read_bytes() == DATA


def test_held_handles_redeem_to_the_session_cap_and_the_broker_keeps_its_cap(session_cell, monkeypatch):
    from evermatter import cloud_artifact_transport
    from evermatter.client_artifacts import (
        FetchBudget,
        SafeFetchError,
        fetch_budget,
        stage_artifact,
    )

    over_broker_cap = FetchBudget().max_file_bytes + 1
    assert over_broker_cap > 100 * 1024 * 1024
    # The budget the held redemption consults is the session cap, so a file above 100 MiB redeems.
    budget = fetch_budget()
    assert budget.max_file_bytes == SESSION_MAX_BYTES
    budget.validate_content_length(over_broker_cap)

    # A broker pull on the same call is staged against the broker's cap, which refuses that size.
    seen = []

    def pull(file, pull_budget, **_):
        seen.append(pull_budget)
        pull_budget.validate_content_length(over_broker_cap)

    monkeypatch.setattr(cloud_artifact_transport, "stage_cloud_artifact", pull)
    remote = {"file_id": "f1", "download_url": "https://files.example/f1", "mime_type": "video/mp4"}
    with pytest.raises(SafeFetchError):
        stage_artifact(remote, budget, vault_root=None, lane="source")
    assert seen and seen[0] is not budget and seen[0].max_file_bytes == FetchBudget().max_file_bytes


def test_held_handles_keep_the_broker_cap_when_sessions_are_off(plain_cell):
    from evermatter.client_artifacts import FetchBudget, SafeFetchError, fetch_budget

    with pytest.raises(SafeFetchError):
        fetch_budget().validate_content_length(FetchBudget().max_file_bytes + 1)


def _open_request(token):
    """The session open that a client sends through the gateway for `DATA` with this ticket."""
    return {
        "Authorization": f"Bearer {token}",
        "Tus-Resumable": upload_sessions.TUS_VERSION,
        "Upload-Length": str(len(DATA)),
        "Upload-Metadata": ",".join(
            f"{field} {base64.b64encode(value.encode()).decode()}"
            for field, value in (("filename", "recording.bin"),
                                 ("sha256", hashlib.sha256(DATA).hexdigest()))),
    }


SESSIONS_URL = UPLOAD_URL.removesuffix("/upload") + upload_sessions.SESSIONS_PATH


def _vault_free_bytes(monkeypatch, vault):
    """Make the vault volume's free bytes settable; `None` reports the real figure."""
    import shutil

    from evermatter import media_capacity

    # A served cell sets no upload floor, so it keeps no room ledger: its volume's free bytes decide.
    monkeypatch.setattr(media_capacity, "managed_allocations", lambda vault: False)
    free = {"bytes": None}
    real_usage = shutil.disk_usage

    def usage(path):
        measured = real_usage(path)
        if free["bytes"] is None or Path(path).resolve() != vault.resolve():
            return measured
        return measured._replace(free=free["bytes"])

    monkeypatch.setattr(shutil, "disk_usage", usage)
    return free


def test_room_is_fenced_before_the_ticket_is_spent(session_cell, monkeypatch):
    key, app, vault = session_cell
    free = _vault_free_bytes(monkeypatch, vault)

    # A save-on-arrival ticket reserves the commit's real copies, so its room is fenced at create.
    descriptor = _run(app, lambda client: _prepare(
        client, key, len(DATA), lane="evidence", scope="field-notes", category="media", hold=None))
    assert "token" in descriptor, descriptor

    # One free byte on the vault's volume: the parts alone already exceed it.
    free["bytes"] = 1
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    # The room check runs inside the claim's admission, so the refusal leaves the ticket usable.
    assert created.status_code == 507, created.text
    payload = created.json()
    assert payload["code"] == "UPLOAD_SESSION_NO_SPACE" and "nothing was kept" in payload["reason"]

    free["bytes"] = None
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        retried = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    assert retried.status_code == 201, retried.text


def test_a_held_file_whose_save_copy_does_not_fit_is_refused_before_the_ticket_is_spent(session_cell, monkeypatch):
    """Catches a held Evidence session admitted on its parts alone, whose redeeming save then fills the volume."""
    key, app, vault = session_cell
    free = _vault_free_bytes(monkeypatch, vault)
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA), lane="evidence", hold=None))
    assert descriptor.get("hold") is True and "token" in descriptor, descriptor

    # The save that redeems the hold spools the file and copies it into a stage: the parts and two copies.
    # One byte short of that, the parts and one copy still fit, so a count of one copy admits it.
    free["bytes"] = 3 * len(DATA) - 1
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    assert created.status_code == 507, created.text
    payload = created.json()
    assert payload["code"] == "UPLOAD_SESSION_NO_SPACE"
    assert f"at most {len(DATA) - 1:,} bytes" in payload["reason"] and "Tell the person" in payload["reason"]
    assert "free room" not in payload["reason"], payload["reason"]

    free["bytes"] = None
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        retried = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    assert retried.status_code == 201, retried.text


def test_a_dataset_saved_on_arrival_whose_save_copies_do_not_fit_is_refused_before_the_ticket_is_spent(
        session_cell, monkeypatch):
    """Catches a destination session counted at the commit's one copy, whose save on arrival spools and stages it twice."""
    key, app, vault = session_cell
    free = _vault_free_bytes(monkeypatch, vault)
    # A dataset is never pooled, so the commit itself counts one copy of it.
    descriptor = _run(app, lambda client: _prepare(
        client, key, len(DATA), lane="evidence", scope="field-notes", category="media", hold=None,
        filename="export.csv"))
    assert "token" in descriptor, descriptor
    headers = {**_open_request(descriptor["token"]), "Upload-Metadata": ",".join(
        f"{field} {base64.b64encode(value.encode()).decode()}"
        for field, value in (("filename", "export.csv"), ("sha256", hashlib.sha256(DATA).hexdigest())))}

    # The parts and one copy fit; the parts and the save's spool and stage copy do not.
    free["bytes"] = 3 * len(DATA) - 1
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=headers)
    assert created.status_code == 507, created.text
    assert created.json()["code"] == "UPLOAD_SESSION_NO_SPACE"

    free["bytes"] = None
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        retried = client.post(SESSIONS_URL, headers=headers)
    assert retried.status_code == 201, retried.text


def test_a_source_that_commits_itself_is_fenced_at_its_own_copies(session_cell, monkeypatch):
    """Catches a self-committing Source refused for a save's two copies that its own commit never makes."""
    key, app, vault = session_cell
    free = _vault_free_bytes(monkeypatch, vault)
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA), lane="source", hold=None))
    assert descriptor.get("hold") is False and "token" in descriptor, descriptor

    # Its parts and its commit's one stage copy fit; a save's two copies would not.
    free["bytes"] = 3 * len(DATA) - 1
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    assert created.status_code == 201, created.text


def test_a_source_on_a_cell_that_keeps_shared_originals_needs_three_times_its_size(session_cell, monkeypatch):
    """Pins the bound the docs state: a new Cloud cell pools originals, so a named Source counts two stage copies."""
    from evermatter import artifact_lifecycle, original_pool

    key, app, vault = session_cell
    # Every new Cloud cell activates shared original storage when it initialises its vault; its launcher supports it.
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    original_pool.enable(vault)
    free = _vault_free_bytes(monkeypatch, vault)
    descriptor = _run(app, lambda client: _prepare(
        client, key, len(DATA), lane="source", hold=None, filename="recording.mp4"))
    assert descriptor.get("hold") is False and "token" in descriptor, descriptor
    headers = {**_open_request(descriptor["token"]), "Upload-Metadata": ",".join(
        f"{field} {base64.b64encode(value.encode()).decode()}"
        for field, value in (("filename", "recording.mp4"), ("sha256", hashlib.sha256(DATA).hexdigest())))}

    free["bytes"] = 3 * len(DATA) - 1
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=headers)
    assert created.status_code == 507, created.text
    assert created.json()["code"] == "UPLOAD_SESSION_NO_SPACE"


def test_a_source_ticket_that_names_no_file_is_issued(session_cell, monkeypatch):
    """Catches a resumable Source ticket without a filename that crashes the room check on the empty name's suffix."""
    key, app, vault = session_cell
    _vault_free_bytes(monkeypatch, vault)
    arguments = {"lane": "source", "size_bytes": len(DATA), "expected_sha256": hashlib.sha256(DATA).hexdigest()}
    descriptor = _run(app, lambda client: _tool(client, "upload_files", arguments, _mcp(key)))
    assert "token" in descriptor, descriptor
    assert any(step["step"] == "open" for step in descriptor["next"]), descriptor


def test_a_session_open_reads_its_ticket_under_the_renamed_spelling(session_cell):
    """Catches a create that reads only the `x-exomem-` ticket header, so a gateway on the new spelling is refused."""
    key, app, _ = session_cell
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    with httpx.Client(transport=_SessionGateway(key, app, spellings=("renamed",))) as client:
        created = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    assert created.status_code == 201, created.text


def test_a_session_open_with_two_different_tickets_is_refused_and_spends_neither(session_cell):
    """Catches a create that lets one spelling win a conflicting ticket pair instead of refusing the request."""
    key, app, _ = session_cell
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    ticket = upload_handoff.RESUMABLE_PREFIX + cloud_origin.resumable_envelope_nonce(descriptor["token"])
    request = _open_request(descriptor["token"])
    headers = {
        cloud_origin.TICKET_HEADER: ticket,
        wire_headers.alias(cloud_origin.TICKET_HEADER): upload_handoff.RESUMABLE_PREFIX + "0" * 64,
        cloud_origin.ORIGIN_HEADER: _sign(
            key, {**LOGIN_A, "purpose": "upload", "ticket_sha256": hashlib.sha256(ticket.encode()).hexdigest()},
            "exomem-cloud-origin", 60),
        **{name: request[name] for name in ("Tus-Resumable", "Upload-Length", "Upload-Metadata")},
    }

    refused = _run(app, lambda client: client.post(upload_sessions.SESSIONS_PATH, headers=headers))
    assert (refused.status_code, refused.json()["code"]) == (401, "UPLOAD_HANDOFF_UNAVAILABLE"), refused.text
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=request)
    assert created.status_code == 201, created.text


def test_another_login_cannot_reach_a_session_with_its_real_id_and_secret(session_cell):
    """Catches a session that answers any login whose gateway proof names its id, not only the login that opened it."""
    key, app, _ = session_cell
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    assert created.status_code == 201, created.text
    path = created.headers["location"]
    session_id = path.removeprefix(upload_sessions.SESSIONS_PATH + "/")
    cell_secret = created.headers[upload_sessions.SECRET_HEADER].partition(":")[2]

    def as_login(login, **extra):
        return {**_session_headers(key, session_id, login), upload_sessions.SECRET_HEADER: cell_secret,
                "tus-resumable": upload_sessions.TUS_VERSION, **extra}

    async def scenario(client):
        answers = {}
        for method in ("HEAD", "GET", "PATCH", "DELETE"):
            extra = ({"upload-offset": "0", "content-type": "application/offset+octet-stream"}
                     if method == "PATCH" else {})
            response = await client.request(method, path, headers=as_login(LOGIN_B, **extra),
                                            content=DATA[:1024] if method == "PATCH" else None)
            answers[method] = response.status_code
        owner = await client.head(path, headers=as_login(LOGIN_A))
        return answers, owner

    answers, owner = _run(app, scenario)
    assert answers == {"HEAD": 404, "GET": 404, "PATCH": 404, "DELETE": 404}, answers
    assert owner.status_code == 200 and owner.headers["upload-offset"] == "0", owner.headers


class _GatewayListener(BaseHTTPRequestHandler):
    """A loopback listener in front of the gateway double, so curl reaches it as an agent's shell reaches a gateway."""

    gateway: _SessionGateway

    def _relay(self):
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else b""
        request = httpx.Request(self.command, "https://cloud.example" + self.path,
                                headers=list(self.headers.items()), content=body)
        response = self.gateway.handle_request(request)
        self.send_response(response.status_code)
        for name, value in response.headers.multi_items():
            if name.lower() not in ("content-length", "transfer-encoding", "connection"):
                self.send_header(name, value)
        content = response.content
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    do_POST = do_HEAD = do_PATCH = do_GET = do_DELETE = _relay

    def log_message(self, *args):
        pass


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("sh") is None or shutil.which("curl") is None,
                    reason="the reply's steps are POSIX shell lines that run curl")
def test_the_served_lines_carry_the_composite_secret_through_the_gateway_to_committed(
        session_cell, tmp_path, monkeypatch):
    """Catches served lines that break on the gateway's long composite secret or on its two header spellings."""
    key, app, _ = session_cell
    original = tmp_path / "recording.bin"
    original.write_bytes(DATA)
    shell = tmp_path / "shell"
    shell.mkdir()
    monkeypatch.chdir(shell)
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    steps = {step["step"]: step for step in descriptor["next"]}
    listener = type("Listener", (_GatewayListener,), {"gateway": _SessionGateway(key, app, spellings=("legacy", "renamed"))})
    server_ = ThreadingHTTPServer(("127.0.0.1", 0), listener)
    thread = threading.Thread(target=server_.serve_forever, daemon=True)
    thread.start()
    base = "http://{}:{}".format(*server_.server_address)

    def run(line, **values):
        line = line.replace(UPLOAD_URL.removesuffix("/upload"), base)
        for name, value in values.items():
            line = line.replace(f"<{name}>", value)
        return subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=120, check=True).stdout

    try:
        opened = run(steps["open"]["shell"], token=descriptor["token"])
        assert opened.split(None, 2)[1] == "201", opened
        [header] = (shell / ".evermatter-upload").glob("*.h")
        # The composite secret: the session capsule as hex, a colon, then the cell secret.
        assert len(header.read_text().split(": ", 1)[1].strip()) > 1000
        sent = run(steps["send"]["shell"], file=str(original))
        assert sent.strip() == f"sent {len(DATA)} of {len(DATA)} bytes"
        deadline = time.monotonic() + 60
        while (state := json.loads(run(steps["check"]["shell"])))["state"] != upload_sessions.COMMITTED:
            assert state["state"] != upload_sessions.FAILED and time.monotonic() < deadline, state
            time.sleep(0.05)
    finally:
        server_.shutdown()
        server_.server_close()
    assert [kept.name for kept in (shell / ".evermatter-upload").iterdir()] == [".gitignore"]


def test_a_session_that_fits_alone_is_refused_beside_an_open_sessions_unsent_bytes(session_cell, monkeypatch):
    """Catches two sessions each admitted against the whole free room, whose parts together overfill the volume."""
    key, app, vault = session_cell
    free = _vault_free_bytes(monkeypatch, vault)
    first = _run(app, lambda client: _prepare(client, key, len(DATA), lane="evidence", hold=None))
    second = _run(app, lambda client: _prepare(client, key, len(DATA), lane="evidence", hold=None))
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        opened = client.post(SESSIONS_URL, headers=_open_request(first["token"]))
    assert opened.status_code == 201, opened.text

    # The second held file needs its parts and its save's two copies, which fit alone; the first's unsent parts take the rest.
    free["bytes"] = 4 * len(DATA) - 1
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=_open_request(second["token"]))
    assert created.status_code == 507, created.text
    assert created.json()["code"] == "UPLOAD_SESSION_NO_SPACE"
