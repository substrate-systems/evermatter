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
import collections
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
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
    _upload_origin,
)

from evermatter import (
    cloud_origin,
    server,
    state_paths,
    upload_handoff,
    upload_sessions,
    wire_headers,
)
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
    for purpose, extra in (("upload", {"ticket_sha256"}), ("upload-session", {"session_id"}), ("upload-sender", set())):
        assert common | set(contract["proofs"]["purposes"][purpose]["fields"]) == (
            set(cloud_origin._PROOF_FIELDS) | extra), purpose
    assert set(contract["session_capsule"]["fields"]) == common | {"session_id"}
    assert contract["composite_secret"]["grammar"] == "<session capsule as lowercase hex>:<cell secret>"


def test_paths_headers_prefixes_and_ids_equal_the_contract():
    """Catches a cell constant that drifts from the wire contract the gateway reads, so the two stop meeting."""
    contract = json.loads((ROOT / "infra/contracts/cloud-upload-sessions-v1.json").read_text())
    assert contract["paths"]["create"] == upload_sessions.SESSIONS_PATH
    assert contract["paths"]["session"] == upload_sessions.SESSIONS_PATH + "/{id}"
    assert contract["paths"]["sender"] == upload_handoff.SENDER_PATH
    assert contract["headers"]["session_secret"] == upload_sessions.SECRET_HEADER
    ended = contract["session_authority_ended"]
    assert ended["status"] == 401
    assert ended["header"] == upload_handoff.SESSION_REFUSAL_HEADER
    assert ended["code"] == upload_handoff.SESSION_AUTHORITY_ENDED
    gone = contract["session_gone"]
    assert gone["status"] == [404, 410]
    assert gone["header"] == upload_handoff.SESSION_REFUSAL_HEADER
    assert gone["code"] == upload_sessions.SESSION_GONE
    assert gone["cell_header"] == contract["headers"]["cell_refusal"] == upload_sessions.CELL_REFUSAL_HEADER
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


def _open_request(token, data=DATA, filename="recording.bin"):
    """The session open that a client sends through the gateway for `data` with this ticket."""
    return {
        "Authorization": f"Bearer {token}",
        "Tus-Resumable": upload_sessions.TUS_VERSION,
        "Upload-Length": str(len(data)),
        "Upload-Metadata": ",".join(
            f"{field} {base64.b64encode(value.encode()).decode()}"
            for field, value in (("filename", filename),
                                 ("sha256", hashlib.sha256(data).hexdigest()))),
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


def test_a_nameless_source_ticket_on_a_cell_without_shared_originals_needs_twice_its_size(session_cell, monkeypatch):
    """Catches a nameless Source ticket fenced as pooled on a cell that keeps no shared originals,
    so a file that fits twice over is refused for a third copy its commit never makes."""
    from evermatter import original_pool

    key, app, vault = session_cell
    assert not original_pool.enabled(vault)
    free = _vault_free_bytes(monkeypatch, vault)
    arguments = {"lane": "source", "size_bytes": len(DATA), "expected_sha256": hashlib.sha256(DATA).hexdigest()}

    free["bytes"] = 2 * len(DATA)
    issued = _run(app, lambda client: _tool(client, "upload_files", arguments, _mcp(key)))
    free["bytes"] = 2 * len(DATA) - 1
    refused = _run(app, lambda client: _tool(client, "upload_files", arguments, _mcp(key)))

    assert "token" in issued, issued
    assert "token" not in refused and "UPLOAD_SESSION_NO_SPACE" in json.dumps(refused), refused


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


def test_another_login_opening_a_save_bound_ticket_gets_the_refusal_the_send_route_gives(session_cell, tmp_path):
    """Catches an open that tells another login the owner's parts rule and size limit, a reason false for that login,
    instead of the refusal that `/upload` gives a ticket issued to another login."""
    key, app, _ = session_cell
    file = tmp_path / "board-pack.bin"
    file.write_bytes(DATA)
    reply = _run(app, lambda client: _tool(
        client, "save_source", {"title": "Board pack", "source_kind": "session", "upload": {"path": str(file)}},
        _mcp(key)))
    envelope = re.search(r"T='([^']+)'", reply["send"]["shell"])[1]
    ticket = upload_handoff.TOKEN_PREFIX + cloud_origin.envelope_nonce(envelope)
    request = _open_request(envelope, filename=file.name)
    tus = {name: request[name] for name in ("Tus-Resumable", "Upload-Length", "Upload-Metadata")}

    async def scenario(client):
        opened = await client.post(upload_sessions.SESSIONS_PATH, headers={**_upload_origin(key, LOGIN_B, ticket), **tus})
        sent = await client.post("/upload", headers=_upload_origin(key, LOGIN_B, ticket),
                                 files={"file": (file.name, DATA)})
        owner = await client.post(upload_sessions.SESSIONS_PATH, headers={**_upload_origin(key, LOGIN_A, ticket), **tus})
        return opened, sent, owner

    opened, sent, owner = _run(app, scenario)
    assert opened.status_code == sent.status_code == 401 and opened.json() == sent.json(), (opened.text, sent.text)
    assert opened.json()["code"] == "UPLOAD_HANDOFF_UNAVAILABLE" and file.name not in opened.text, opened.text
    # Neither refusal spent the owner's ticket.
    assert owner.status_code == 201, owner.text


class _GatewayListener(BaseHTTPRequestHandler):
    """A loopback listener in front of the gateway double, so curl reaches it as an agent's shell reaches a gateway."""

    gateway: _SessionGateway

    def _relay(self):
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length) if length else b""
        request = httpx.Request(self.command, "https://cloud.example" + self.path,
                                headers=list(self.headers.items()), content=body)
        response = self.gateway.handle_request(request)
        if response is None:
            # The double cut this request: the connection closes with no answer, as a dropped link does.
            self.close_connection = True
            return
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


@contextmanager
def _serving(gateway):
    """`gateway` behind a loopback listener on a port the OS picks; yields the base URL a line calls."""
    listener = type("Listener", (_GatewayListener,), {"gateway": gateway})
    server_ = ThreadingHTTPServer(("127.0.0.1", 0), listener)
    thread = threading.Thread(target=server_.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://{}:{}".format(*server_.server_address)
    finally:
        server_.shutdown()
        server_.server_close()


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("sh") is None or shutil.which("curl") is None,
                    reason="the reply's steps are POSIX shell lines that run curl")
def test_the_served_lines_carry_the_composite_secret_through_the_gateway_to_committed(
        session_cell, tmp_path, monkeypatch):
    """Catches a transient gateway refusal losing the only copy of the session secret."""
    key, app, _ = session_cell
    original = tmp_path / "recording.bin"
    original.write_bytes(DATA)
    shell = tmp_path / "shell"
    shell.mkdir()
    monkeypatch.chdir(shell)
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    steps = {step["step"]: step for step in descriptor["next"]}
    gateway = _SessionGateway(key, app, spellings=("legacy", "renamed"))
    forward = gateway.handle_request
    head_refusal = None

    def handle(request):
        if head_refusal is not None and request.method == "HEAD":
            status, headers = head_refusal
            return httpx.Response(status, headers=headers)
        return forward(request)

    monkeypatch.setattr(gateway, "handle_request", handle)
    with _serving(gateway) as base:

        def run(line, *, exit_code=0, **values):
            line = line.replace(UPLOAD_URL.removesuffix("/upload"), base)
            for name, value in values.items():
                line = line.replace(f"<{name}>", value)
            result = subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=120)
            assert result.returncode == exit_code, (result.stdout, result.stderr)
            return result.stdout

        opened = run(steps["open"]["shell"], token=descriptor["token"])
        assert opened.split(None, 2)[1] == "201", opened
        [header] = (shell / ".evermatter-upload").glob("*.h")
        # The composite secret: the session capsule as hex, a colon, then the cell secret.
        assert len(header.read_text().split(": ", 1)[1].strip()) > 1000
        location = header.with_suffix("")
        kept = (location.read_bytes(), header.read_bytes())
        for head_refusal in (
            (401, {}),
            (404, {}),
            (401, {"Exomem-Upload-Refusal": "UPLOAD_SESSION_AUTHORITY_ENDED",
                   "Evermatter-Upload-Refusal": "conflicting-value"}),
        ):
            run(steps["open"]["shell"], token=descriptor["token"], exit_code=1)
            assert (location.read_bytes(), header.read_bytes()) == kept, head_refusal
            assert len(gateway.cell_tickets) == 1, head_refusal
        head_refusal = None
        sent = run(steps["send"]["shell"], file=str(original))
        assert sent.strip() == f"sent {len(DATA)} of {len(DATA)} bytes"
        deadline = time.monotonic() + 60
        while (state := json.loads(run(steps["check"]["shell"])))["state"] != upload_sessions.COMMITTED:
            assert state["state"] != upload_sessions.FAILED and time.monotonic() < deadline, state
            time.sleep(0.05)
    assert [kept.name for kept in (shell / ".evermatter-upload").iterdir()] == [".gitignore"]


def test_a_session_that_fits_alone_is_refused_beside_an_open_sessions_unsent_bytes(session_cell, monkeypatch):
    """Catches two sessions each admitted against the whole free room, whose parts together overfill the volume."""
    key, app, vault = session_cell
    free = _vault_free_bytes(monkeypatch, vault)
    first = _run(app, lambda client: _prepare(client, key, len(DATA), lane="evidence", hold=None))
    # Another file name: the same file sent to the same place again would supersede the first session instead.
    second = _run(app, lambda client: _prepare(
        client, key, len(DATA), lane="evidence", hold=None, filename="other.bin"))
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        opened = client.post(SESSIONS_URL, headers=_open_request(first["token"]))
    assert opened.status_code == 201, opened.text

    # The second held file needs its parts and its save's two copies, which fit alone; the first's unsent parts take the rest.
    free["bytes"] = 4 * len(DATA) - 1
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=_open_request(second["token"], filename="other.bin"))
    assert created.status_code == 507, created.text
    assert created.json()["code"] == "UPLOAD_SESSION_NO_SPACE"


def test_a_second_open_of_the_same_file_supersedes_the_older_receiving_session(session_cell, monkeypatch):
    """Catches an abandoned send that keeps its slot and room for a day, so the retry of that file is refused."""
    key, app, vault = session_cell
    free = _vault_free_bytes(monkeypatch, vault)
    gateway_base = UPLOAD_URL.removesuffix("/upload")
    other_data = os.urandom(len(DATA))

    def opened(data=DATA, filename="recording.bin"):
        descriptor = _run(app, lambda client: _prepare(
            client, key, len(data), lane="evidence", hold=None, filename=filename,
            expected_sha256=hashlib.sha256(data).hexdigest()))
        assert "token" in descriptor, descriptor
        with httpx.Client(transport=_SessionGateway(key, app)) as client:
            created = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"], data, filename))
        assert created.status_code == 201, created.text
        return created.headers["location"], created.headers[upload_sessions.SECRET_HEADER]

    def head(session):
        location, secret = session
        with httpx.Client(transport=_SessionGateway(key, app)) as client:
            return client.head(gateway_base + location, headers={
                "Tus-Resumable": upload_sessions.TUS_VERSION, upload_sessions.SECRET_HEADER: secret}).status_code

    abandoned = opened()
    # The abandoned send got its first part in before its sandbox reset.
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        sent = client.patch(gateway_base + abandoned[0], content=DATA[:1024], headers={
            "Tus-Resumable": upload_sessions.TUS_VERSION, "Upload-Offset": "0",
            "Content-Type": "application/offset+octet-stream", upload_sessions.SECRET_HEADER: abandoned[1]})
    assert sent.status_code == 204, sent.text
    # The binding's other three slots: the same file under another name, and another file under the same name.
    kept = [opened(filename="other.bin"), opened(data=other_data), opened(filename="third.bin")]

    # Room for the retry's parts and its save's two copies beside the three kept sessions' unsent parts,
    # but not beside the abandoned session's unsent parts as well; and every slot of the binding is taken.
    free["bytes"] = 3 * len(DATA) + 3 * len(DATA)
    retried = opened()

    abandoned_id = abandoned[0].removeprefix(upload_sessions.SESSIONS_PATH + "/")
    assert head(abandoned) == 404
    assert not list(state_paths.vault_state_dir(vault).rglob(f"{abandoned_id}.part"))
    assert [head(session) for session in [*kept, retried]] == [200, 200, 200, 200]


def test_an_older_send_that_a_part_holds_keeps_its_room_from_the_retry(session_cell, monkeypatch):
    """Catches a retry admitted on room the older send still holds, because a part in flight kept it from retiring."""
    key, app, vault = session_cell
    free = _vault_free_bytes(monkeypatch, vault)
    gateway_base = UPLOAD_URL.removesuffix("/upload")

    def ticket():
        descriptor = _run(app, lambda client: _prepare(
            client, key, len(DATA), lane="evidence", hold=None, filename="recording.bin",
            expected_sha256=hashlib.sha256(DATA).hexdigest()))
        assert "token" in descriptor, descriptor
        return descriptor["token"]

    def open_with(token):
        with httpx.Client(transport=_SessionGateway(key, app)) as client:
            return client.post(SESSIONS_URL, headers=_open_request(token))

    older = open_with(ticket())
    assert older.status_code == 201, older.text
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        sent = client.patch(gateway_base + older.headers["location"], content=DATA[:1024], headers={
            "Tus-Resumable": upload_sessions.TUS_VERSION, "Upload-Offset": "0",
            "Content-Type": "application/offset+octet-stream",
            upload_sessions.SECRET_HEADER: older.headers[upload_sessions.SECRET_HEADER]})
    assert sent.status_code == 204, sent.text
    older_id = older.headers["location"].removeprefix(upload_sessions.SESSIONS_PATH + "/")
    [part] = state_paths.vault_state_dir(vault).rglob(f"{older_id}.part")
    # Room for the retry's parts and its save's two copies only once the older send's unsent parts are freed.
    free["bytes"] = 3 * len(DATA)
    retry = ticket()

    # A part being written holds the session's lock, as this test does.
    with upload_sessions._session_lock(part.parent, older_id):
        refused = open_with(retry)

    assert refused.status_code == 507 and refused.json()["code"] == "UPLOAD_SESSION_NO_SPACE", refused.text
    # Once the part ends, the same ticket opens and retires the older send.
    assert open_with(retry).status_code == 201
    assert not part.exists()


# The sender line on a session cell (D8, D9): a real shell and curl against the gateway as the contract writes it.

CONTRACT = json.loads((ROOT / "infra/contracts/cloud-upload-sessions-v1.json").read_text())
SESSION_ROUTE = CONTRACT["paths"]["session"]
needs_shell = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None or shutil.which("curl") is None,
    reason="the reply's send is a POSIX shell line that runs curl",
)


class _ContractGateway(_SessionGateway):
    """The gateway as the wire contract writes it, in front of a cell that serves the sender line.

    It admits each envelope on the routes the contract gives it, fetches the sender with the `upload-sender` proof
    and no ticket, and relays back only the contract's headers: the tus headers, the state header and the composite
    secret. It turns the cell's gone mark into its own refusal and drops every other cell header, so a client that
    reads anything else fails here as it would on Cloud. `answers` makes it answer a route itself; `cut_past` drops
    the connection of the first part sent past that offset; `refuse_sender` is a handoff whose 900 seconds passed;
    `lose_open` relays the next create to the cell and loses its reply.
    """

    def __init__(self, key, app):
        super().__init__(key, app, spellings=("legacy", "renamed"))
        self.requests = collections.Counter()
        self.answers = {}
        self.cut_past = None
        self.refuse_sender = False
        self.lose_open = False

    def _admitted(self, request, path):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        for envelope in CONTRACT["envelopes"]:
            if not token.startswith(envelope["envelope_prefix"]) or path not in envelope["routes"]:
                continue
            capsule_hex, _, nonce = token.removeprefix(envelope["envelope_prefix"]).partition(":")
            try:
                route = jwt.decode(bytes.fromhex(capsule_hex), self.key.public_key(), algorithms=["EdDSA"],
                                   audience=MCP_ROUTE_AUDIENCE)
            except (ValueError, jwt.PyJWTError):
                return None
            return {name: route[name] for name in LOGIN_A}, envelope["ticket_prefix"] + nonce
        return None

    def _relayed(self, answer, *, added=(), session=False):
        relayed = {name.lower() for name in CONTRACT["headers"]["tus_relayed"]} | {
            CONTRACT["relay"]["state_header"].lower()}
        headers = [(name, value) for name, value in answer.headers.multi_items() if name.lower() in relayed]
        gone = CONTRACT["session_gone"]
        if (session and answer.status_code in gone["status"]
                and wire_headers.read(answer.headers.get, gone["cell_header"]) == gone["code"]):
            headers += [(name, gone["code"]) for name in wire_headers.spellings(gone["header"])]
        return httpx.Response(answer.status_code, headers=[*headers, *added], content=answer.content)

    def _sender(self, login):
        proof = _sign(self.key, {**login, "purpose": "upload-sender"}, "exomem-cloud-origin", 60)
        answer = self._forward("GET", CONTRACT["paths"]["sender"], self._spelled({cloud_origin.ORIGIN_HEADER: proof}),
                               b"")
        return self._relayed(answer, added=[("Cache-Control", answer.headers.get("cache-control", ""))])

    def _send(self, request, login, ticket):
        headers = {**_upload_origin(self.key, login, ticket), "content-type": request.headers.get("content-type", "")}
        return self._relayed(self._forward("POST", "/upload", headers, request.read()))

    def _open(self, request, login, ticket):
        self.cell_tickets.append(ticket)
        answer = self._forward("POST", CONTRACT["paths"]["create"], self._spelled({
            cloud_origin.TICKET_HEADER: ticket,
            cloud_origin.ORIGIN_HEADER: _sign(
                self.key, {**login, "purpose": "upload", "ticket_sha256": hashlib.sha256(ticket.encode()).hexdigest()},
                "exomem-cloud-origin", 60),
            **{name: request.headers.get(name, "") for name in ("tus-resumable", "upload-length", "upload-metadata")},
        }), b"")
        secret = []
        if answer.status_code == 201:
            session_id = answer.headers["location"].removeprefix(CONTRACT["paths"]["create"] + "/")
            composite = (_session_capsule(self.key, login, session_id).encode("ascii").hex() + ":"
                         + answer.headers[upload_sessions.SECRET_HEADER])
            secret = [(name, composite) for name in wire_headers.spellings(upload_sessions.SECRET_HEADER)]
        if self.lose_open:
            self.lose_open = False
            return httpx.Response(504)
        return self._relayed(answer, added=secret)

    def handle_request(self, request):
        path = request.url.path
        session = path.startswith(CONTRACT["paths"]["create"] + "/") and path != CONTRACT["paths"]["sender"]
        route = SESSION_ROUTE if session else path
        self.requests[request.method, route] += 1
        if (request.method, route) in self.answers:
            status, headers = self.answers[request.method, route]
            return httpx.Response(status, headers=headers)
        if session:
            if request.method == "PATCH" and self.cut_past is not None and int(request.headers["upload-offset"]) > self.cut_past:
                self.cut_past = None
                return None
            return self._relayed(self._session(request), session=True)
        if route == CONTRACT["paths"]["sender"] and self.refuse_sender:
            return httpx.Response(401)
        admitted = self._admitted(request, route)
        if admitted is None:
            return httpx.Response(401)
        if route == CONTRACT["paths"]["sender"]:
            return self._sender(admitted[0])
        if route == "/upload":
            return self._send(request, *admitted)
        return self._open(request, *admitted)


class _Sandbox:
    """A session cell behind the contract gateway, and an agent's sandbox that runs the cell's lines."""

    def __init__(self, key, app, vault, gateway, folder):
        self.key, self.app, self.vault, self.gateway, self.folder = key, app, vault, gateway, folder

    def save(self, path: Path) -> str:
        """The line a save's `upload` reply serves for `path`."""
        reply = _run(self.app, lambda client: _tool(
            client, "save_source", {"title": "Held recording", "source_kind": "session", "upload": {"path": str(path)}},
            _mcp(self.key)))
        return reply["send"]["shell"]

    def run(self, line: str) -> tuple[int, list[str]]:
        try:
            done = subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=120,
                                  env={"PATH": os.environ["PATH"], "TMPDIR": str(self.folder)})
        except subprocess.TimeoutExpired as exc:
            # The sender prints nothing while it polls a commit, so a bare timeout hides where it stopped: GETs that
            # kept coming mean a commit that never ended, and a count that stopped means a request that never returned.
            pytest.fail(f"the line ran past {exc.timeout} s; the gateway saw {dict(self.gateway.requests)}; "
                        f"it printed {exc.stdout!r} {exc.stderr!r}")
        return done.returncode, (done.stdout + done.stderr).splitlines()

    def kept(self, line: str) -> Path:
        """The upload's private folder: the sender names it from the ticket, as the line does."""
        ticket = re.search(r"T='([^']+)'", line)[1]
        return self.folder / (upload_handoff.UPLOAD_FOLDER + hashlib.sha256(ticket.encode()).hexdigest())

    def stored(self, payload: bytes) -> list[Path]:
        digest = hashlib.sha256(payload).hexdigest()
        return [p for p in self.vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]

    def cut_send(self, path: Path) -> tuple[str, Path, bytes]:
        """Run the line for `path` with the link cut at its second part; the session stays open on the cell."""
        line = self.save(path)
        self.gateway.cut_past = 0
        rc, output = self.run(line)
        assert rc == 1 and output[0] == upload_handoff._SENT_PART, output
        folder = self.kept(line)
        # The line verified the sender's bytes, and the sender kept those bytes beside its resume state.
        assert (folder / upload_handoff.KEPT_SENDER).read_text() == upload_handoff.render_sender(cloud=True)
        return line, folder, (folder / "state").read_bytes()


@pytest.fixture
def sandbox(session_cell, monkeypatch, tmp_path):
    key, app, vault = session_cell
    gateway = _ContractGateway(key, app)
    folder = tmp_path / "sandbox"
    folder.mkdir()
    with _serving(gateway) as base:
        # The cell names the gateway's public `/upload` in its line; here that is the double's listener.
        monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: base + "/upload")
        yield _Sandbox(key, app, vault, gateway, folder)


@needs_shell
def test_a_saved_cloud_send_prints_the_saved_sentence_and_exits_0(sandbox, tmp_path):
    payload = b"a short recording \x00\xff\n"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)

    rc, output = sandbox.run(sandbox.save(file))

    assert rc == 0 and output[0] == upload_handoff._CLOUD_SAVED, output
    assert sandbox.stored(payload), output
    # The fetch read the sender without the ticket, so the one send that followed could spend it.
    assert sandbox.gateway.requests == {("GET", CONTRACT["paths"]["sender"]): 1, ("POST", "/upload"): 1}


@needs_shell
def test_a_cut_cloud_send_resumes_from_the_kept_sender_after_a_new_fetch_is_refused(sandbox, tmp_path):
    file = tmp_path / "recording.bin"
    file.write_bytes(DATA)
    line, folder, _ = sandbox.cut_send(file)
    sandbox.gateway.refuse_sender = True

    rc, output = sandbox.run(line)

    assert rc == 0 and output[0] == upload_handoff._CLOUD_SAVED, output
    assert sandbox.stored(DATA), output
    assert sandbox.gateway.requests[("GET", CONTRACT["paths"]["sender"])] == 1
    assert sandbox.gateway.requests[("POST", CONTRACT["paths"]["create"])] == 1
    assert not folder.exists()


@needs_shell
def test_a_lost_cloud_open_reply_resumes_the_session_the_spent_ticket_opened(sandbox, tmp_path):
    file = tmp_path / "recording.bin"
    file.write_bytes(DATA)
    line = sandbox.save(file)
    sandbox.gateway.lose_open = True
    first, lost = sandbox.run(line)

    rc, output = sandbox.run(line)

    assert first == 1 and lost[0] == upload_handoff._SENT_OPEN, lost
    # The ticket was spent on the cell, so only the session it opened can take the file.
    assert rc == 0 and output[0] == upload_handoff._CLOUD_SAVED, output
    assert sandbox.gateway.requests[("POST", CONTRACT["paths"]["create"])] == 2
    assert len(sandbox.stored(DATA)) == 1


@needs_shell
def test_a_changed_kept_sender_is_not_run_and_a_refused_fetch_keeps_the_upload(sandbox, tmp_path):
    file = tmp_path / "recording.bin"
    file.write_bytes(DATA)
    line, folder, state = sandbox.cut_send(file)
    ran = tmp_path / "changed-sender-ran"
    kept = folder / upload_handoff.KEPT_SENDER
    kept.write_text(f': > "{ran}"\n' + kept.read_text())
    sandbox.gateway.refuse_sender = True

    rc, output = sandbox.run(line)

    assert rc == 1 and output[0] == upload_handoff._SENT_REFUSED, output
    assert not ran.exists()
    assert sandbox.gateway.requests[("GET", CONTRACT["paths"]["sender"])] == 2
    assert (folder / "state").read_bytes() == state
    # Once a fetch succeeds, the same line resumes the session that the refusal left open.
    sandbox.gateway.refuse_sender = False
    rc, output = sandbox.run(line)
    assert rc == 0 and output[0] == upload_handoff._CLOUD_SAVED, output
    assert not ran.exists() and sandbox.gateway.requests[("POST", CONTRACT["paths"]["create"])] == 1


@needs_shell
def test_a_busy_gateway_on_the_sender_fetch_reads_as_busy_and_the_same_line_then_saves(sandbox, tmp_path):
    """Catches a busy gateway read as a refusal, which tells the agent the send failed for good."""
    file = tmp_path / "recording.bin"
    file.write_bytes(DATA)
    line = sandbox.save(file)
    sandbox.gateway.answers[("GET", CONTRACT["paths"]["sender"])] = (429, {"Retry-After": "30"})

    rc, output = sandbox.run(line)

    assert rc == 1 and output[0] == upload_handoff._NOT_KEPT % upload_handoff._CLOUD_BUSY.rstrip("."), output
    del sandbox.gateway.answers[("GET", CONTRACT["paths"]["sender"])]
    rc, output = sandbox.run(line)
    assert rc == 0 and output[0] == upload_handoff._CLOUD_SAVED, output
    assert sandbox.stored(DATA), output


@needs_shell
def test_a_refusal_of_the_check_keeps_the_kept_upload_and_says_run_again_only_when_that_can_help(sandbox, tmp_path):
    """Catches a refusal that every rerun repeats, such as a 403, sold as one that running the line again fixes."""
    file = tmp_path / "recording.bin"
    file.write_bytes(DATA)
    line, folder, state = sandbox.cut_send(file)
    sender = (folder / upload_handoff.KEPT_SENDER).read_bytes()

    passing = [(401, {}), (404, {}), (410, {}), (401, {
        "Exomem-Upload-Refusal": upload_handoff.SESSION_AUTHORITY_ENDED,
        "Evermatter-Upload-Refusal": upload_sessions.SESSION_GONE})]
    # A 403 repeats on every rerun, so the line names a new upload instead of a rerun that cannot help.
    for refusal, step in [*((answer, upload_handoff._RETRY_OPEN) for answer in passing),
                          ((403, {}), upload_handoff._NO_RERUN)]:
        sandbox.gateway.answers[("HEAD", SESSION_ROUTE)] = refusal
        rc, output = sandbox.run(line)
        assert rc == 1 and output == [upload_handoff.SENT_UNKNOWN, upload_handoff._READ_STATUS, step], (refusal, output)
        assert ((folder / "state").read_bytes(), (folder / upload_handoff.KEPT_SENDER).read_bytes()) == (
            state, sender), refusal

    del sandbox.gateway.answers[("HEAD", SESSION_ROUTE)]
    rc, output = sandbox.run(line)
    assert rc == 0 and output[0] == upload_handoff._CLOUD_SAVED, output
    assert sandbox.gateway.requests[("POST", CONTRACT["paths"]["create"])] == 1


@needs_shell
def test_the_gateways_terminal_refusal_ends_the_kept_upload(sandbox, tmp_path):
    file = tmp_path / "recording.bin"
    file.write_bytes(DATA)
    line, folder, _ = sandbox.cut_send(file)
    sandbox.gateway.answers[("HEAD", SESSION_ROUTE)] = (401, {
        "Exomem-Upload-Refusal": upload_handoff.SESSION_AUTHORITY_ENDED})

    rc, output = sandbox.run(line)

    assert rc == 1 and output == [upload_handoff._CLOUD_ENDED, upload_handoff._READ_STATUS], output
    assert not folder.exists()
    assert sandbox.gateway.requests[("POST", CONTRACT["paths"]["create"])] == 1


@needs_shell
def test_a_session_the_cell_expired_ends_the_kept_upload_through_the_gateway(sandbox, tmp_path, monkeypatch):
    """Catches a cell answer the gateway cannot tell from its own passing 404 or 410, so the upload never ends."""
    file = tmp_path / "recording.bin"
    file.write_bytes(DATA)
    line, folder, _ = sandbox.cut_send(file)
    later = time.time() + 2 * 24 * 3600
    monkeypatch.setattr(upload_sessions, "_now", lambda: later)

    rc, output = sandbox.run(line)

    assert rc == 1 and output == [upload_handoff._CLOUD_ENDED, upload_handoff._READ_STATUS], output
    assert not folder.exists()


@needs_shell
def test_an_unreadable_session_record_answers_busy_and_the_client_keeps_its_upload(sandbox, tmp_path, monkeypatch):
    """Catches an `EIO` on a busy cell read as a session that is gone, which would end a live upload."""
    file = tmp_path / "recording.bin"
    file.write_bytes(DATA)
    line, folder, state = sandbox.cut_send(file)
    record = state.decode().splitlines()[0].rsplit("/", 1)[1] + ".json"
    read_text = Path.read_text

    def failing(path, *args, **kwargs):
        if path.name == record:
            raise OSError(errno.EIO, "Input/output error")
        return read_text(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "read_text", failing)
        rc, output = sandbox.run(line)

    assert rc == 1 and output == [upload_handoff._CLOUD_BUSY, upload_handoff._READ_STATUS], output
    assert (folder / "state").read_bytes() == state
    rc, output = sandbox.run(line)
    assert rc == 0 and output[0] == upload_handoff._CLOUD_SAVED, output


@needs_shell
@pytest.mark.parametrize("status", [429, 503])
def test_the_gateway_answering_for_itself_prints_unavailable_with_the_status_read(sandbox, tmp_path, status):
    file = tmp_path / "recording.bin"
    file.write_bytes(b"a short recording\n")
    sandbox.gateway.answers[("POST", "/upload")] = (status, {"Retry-After": "60"})

    rc, output = sandbox.run(sandbox.save(file))

    assert rc == 1 and output[:2] == [upload_handoff._CLOUD_BUSY, upload_handoff._READ_STATUS], output


@needs_shell
@pytest.mark.parametrize(("status", "rerun"), [(403, False), (507, True)], ids=["refused", "try-later"])
def test_a_refused_open_says_to_run_again_only_when_waiting_can_change_the_answer(sandbox, tmp_path, status, rerun):
    """Catches a cell's refusal that every rerun repeats, such as an owner-only 403, sold as one a rerun fixes."""
    file = tmp_path / "recording.bin"
    file.write_bytes(DATA)
    # The gateway relays a cell's refusal of the open with its JSON body, and with no state or outcome header.
    sandbox.gateway.answers[("POST", CONTRACT["paths"]["create"])] = (status, {})

    rc, output = sandbox.run(sandbox.save(file))

    assert rc == 1 and output[0] == upload_handoff._SENT_OPEN, output
    assert (upload_handoff._RETRY_OPEN in output) is rerun, output


def test_a_session_cells_reply_names_its_largest_file_and_where_a_refusal_gives_its_reason(session_cell):
    """Catches a reply that caps a file at one request's size, or that hides the cell's reason in diagnostics."""
    key, app, _ = session_cell
    reply = _run(app, lambda client: _tool(
        client, "save_source", {"title": "Held recording", "source_kind": "session",
                                "upload": {"path": "/data/recording.wav"}}, _mcp(key)))

    assert reply["diagnostics"]["max_bytes"] == upload_sessions.max_bytes_from_env(), reply
    assert upload_handoff._REASON_IN_DIAGNOSTICS in reply["send"]["run"]


@needs_shell
def test_the_three_step_open_drops_its_kept_secret_on_a_terminal_refusal(session_cell, tmp_path, monkeypatch):
    key, app, _ = session_cell
    shell = tmp_path / "shell"
    shell.mkdir()
    monkeypatch.chdir(shell)
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    open_line = {step["step"]: step for step in descriptor["next"]}["open"]["shell"].replace(
        "<token>", descriptor["token"])
    gateway = _ContractGateway(key, app)

    with _serving(gateway) as base:
        open_line = open_line.replace(UPLOAD_URL.removesuffix("/upload"), base)
        opened = subprocess.run(["sh", "-c", open_line], capture_output=True, text=True, timeout=120)
        assert opened.returncode == 0 and opened.stdout.split(None, 2)[1] == "201", opened
        gateway.answers[("HEAD", SESSION_ROUTE)] = (410, {"Evermatter-Upload-Refusal": upload_sessions.SESSION_GONE})
        ended = subprocess.run(["sh", "-c", open_line], capture_output=True, text=True, timeout=120)

    assert ended.returncode == 1 and upload_handoff.SESSION_ENDED in ended.stderr, ended
    assert [kept.name for kept in (shell / ".evermatter-upload").iterdir()] == [".gitignore"]
    assert gateway.requests[("POST", CONTRACT["paths"]["create"])] == 1


def test_the_sender_route_answers_only_the_upload_sender_proof(session_cell):
    key, app, _ = session_cell
    proofs = {
        "none": None,
        "upload": {"purpose": "upload", "ticket_sha256": "0" * 64},
        "upload-session": {"purpose": "upload-session", "session_id": "source-" + "ab" * 16},
        "upload-sender": {"purpose": "upload-sender"},
    }

    async def scenario(client):
        answers = {}
        for name, claims in proofs.items():
            headers = ({} if claims is None else
                       {cloud_origin.ORIGIN_HEADER: _sign(key, {**LOGIN_A, **claims}, "exomem-cloud-origin", 60)})
            answers[name] = await client.get(upload_handoff.SENDER_PATH, headers=headers)
        return answers

    answers = _run(app, scenario)
    assert {name: answer.status_code for name, answer in answers.items()} == {
        "none": 401, "upload": 401, "upload-session": 401, "upload-sender": 200}
    served = answers["upload-sender"]
    assert served.headers["content-type"].startswith("text/plain") and served.headers["cache-control"] == "no-store"
    assert served.text == upload_handoff.render_sender(cloud=True)


def test_the_cell_marks_only_a_session_it_knows_is_gone(session_cell):
    """Catches a gone mark on a session that lives, or none on one the cell no longer has."""
    key, app, _ = session_cell
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    assert created.status_code == 201, created.text
    path = created.headers["location"]
    session_id = path.removeprefix(upload_sessions.SESSIONS_PATH + "/")
    secret = created.headers[upload_sessions.SECRET_HEADER].partition(":")[2]
    missing = (session_id[:-1] + ("0" if session_id[-1] != "0" else "1"))

    async def scenario(client):
        answers = {}
        for name, target, value in (("live", session_id, secret), ("wrong secret", session_id, secret[:-1] + "x"),
                                    ("no record", missing, secret)):
            answers[name] = await client.head(upload_sessions.SESSIONS_PATH + "/" + target, headers={
                **_session_headers(key, target), upload_sessions.SECRET_HEADER: value,
                "tus-resumable": upload_sessions.TUS_VERSION})
        return answers

    answers = _run(app, scenario)
    assert {name: (answer.status_code, answer.headers.get(upload_sessions.CELL_REFUSAL_HEADER))
            for name, answer in answers.items()} == {
        "live": (200, None), "wrong secret": (404, upload_sessions.SESSION_GONE),
        "no record": (404, upload_sessions.SESSION_GONE)}


def test_a_session_record_that_never_parses_answers_gone_after_a_session_lifetime(session_cell):
    """Catches a corrupt record that answers a retryable 503 forever, so its kept upload never ends."""
    key, app, vault = session_cell
    descriptor = _run(app, lambda client: _prepare(client, key, len(DATA)))
    with httpx.Client(transport=_SessionGateway(key, app)) as client:
        created = client.post(SESSIONS_URL, headers=_open_request(descriptor["token"]))
    assert created.status_code == 201, created.text
    session_id = created.headers["location"].removeprefix(upload_sessions.SESSIONS_PATH + "/")
    secret = created.headers[upload_sessions.SECRET_HEADER].partition(":")[2]
    [record] = state_paths.vault_state_dir(vault).rglob(f"{session_id}.json")
    record.write_text("{", encoding="utf-8")

    def check():
        async def head(client):
            return await client.head(upload_sessions.SESSIONS_PATH + "/" + session_id, headers={
                **_session_headers(key, session_id), upload_sessions.SECRET_HEADER: secret,
                "tus-resumable": upload_sessions.TUS_VERSION})

        answer = _run(app, head)
        return answer.status_code, answer.headers.get(upload_sessions.CELL_REFUSAL_HEADER)

    upload_sessions.sweep(vault)
    assert check() == (503, None)
    a_lifetime_ago = time.time() - upload_sessions.TTL_SECONDS - 60
    os.utime(record, (a_lifetime_ago, a_lifetime_ago))
    upload_sessions.sweep(vault)
    assert check() == (404, upload_sessions.SESSION_GONE)
