"""A local HTTP server without a sign-in takes a file from the holder of its service key.

The caller has no login, so the upload is bound to the key, and it goes to the address that the server listens on.
The first test runs a real server process and the packaged upload block in a real shell.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import shutil
import sys
from dataclasses import replace

import httpx
import pytest
from _local_install import call, free_port, http_client, http_server, kept_bytes
from _upload_block import Sandbox
from fastmcp import FastMCP
from test_write_intake import _Hold, managers  # noqa: F401 - managers is a fixture

from evermatter import (
    auth_sessions,
    commands,
    file_routes,
    held_uploads,
    local_ingress,
    local_uploads,
    public_surface,
    server_auth,
    server_transfer,
    upload_handoff,
    upload_sessions,
)
from evermatter.governance import principal

KEY = "a-long-synthetic-service-key-for-tests"
PICTURE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
needs_shell = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None or shutil.which("curl") is None,
    reason="the upload block is a POSIX shell script that runs curl")


def _key_holder(key: str = KEY) -> principal.RequestPrincipal:
    """What `resolve_mcp_principal` gives the holder of `key` on a server without a sign-in."""
    return principal.RequestPrincipal(
        audience_id=principal.normalize_audience(subject=key, issuer="bearer"), surface="mcp",
        issuer_family=principal.SERVICE_KEY_ISSUER_FAMILY)


@pytest.fixture
def local_http(vault, monkeypatch):
    """This process as a loopback HTTP server without a sign-in: its vault, its caller and its routes."""
    for name in ("EVERMATTER_BASE_URL", "EVERMATTER_UPLOAD_TOKEN", "EVERMATTER_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", KEY)
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    local_uploads.serve_http("127.0.0.1", 8765)
    app = FastMCP("local-install-test")
    server_transfer.register_transfer_routes(app, vault_root=vault, media_worker=None)
    yield vault, _key_holder(), app.http_app()
    local_uploads.stop_http()


def _save(server, source_schema, who=None, **arguments):
    vault, holder, _app = server
    with principal.request_scope(who or holder):
        return commands.op_capture_source(
            vault, source_schema=source_schema, title="Invented voucher", source_kind="document", **arguments)


def _post(server, reply, payload, *, route="/upload", **fields) -> httpx.Response:
    async def send():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=server[-1]), base_url="http://127.0.0.1:8765") as client:
            return await client.post(route, headers={"Authorization": "Bearer " + reply["send"]["ticket"]},
                                     files={"file": ("voucher.pdf", payload, "application/pdf")}, data=fields)
    return asyncio.run(send())


def _status(server, reply, who=None) -> dict:
    with principal.request_scope(who or server[1]):
        return commands.op_transfer_artifact(
            server[0], operation="status", status=reply["diagnostics"]["status"])


@needs_shell
@pytest.mark.timeout(600)
def test_a_real_local_server_keeps_files_from_a_real_shell(vault, tmp_path):
    """Both saves end to end, and an upload that was issued before a restart is sent after it."""
    picture, document = tmp_path / "receipt photo.png", tmp_path / "voucher.pdf"
    picture.write_bytes(PICTURE)
    document.write_bytes(PDF)
    port, shell = free_port(), Sandbox(tmp_path)

    async def issue(base, tool, arguments):
        async with http_client(base, KEY) as client:
            return await call(client, tool, arguments)

    def kept(base, reply):
        status = asyncio.run(issue(base, "inspect_memory", {
            "operation": "uploads.status", "arguments": {"status": reply["diagnostics"]["status"]}}))
        assert not status["is_error"], status["text"]
        return status["text"]

    with http_server(tmp_path, KEY, port) as base:
        first = asyncio.run(issue(base, "save_source", {
            "title": "Receipt photo", "source_kind": "image", "upload": {"path": str(picture)}}))
        assert not first["is_error"], first["text"]
        assert first["send"]["url"] == f"http://127.0.0.1:{port}/upload"
        rc, output = shell.send(first, picture)
        assert rc == 0, output
        assert json.loads(output)["outcome"] == "Saved Receipt photo."
        waiting = asyncio.run(issue(base, "save_evidence", {
            "scope": "Test", "category": "Vouchers", "title": "Invented voucher", "upload": {"path": str(document)}}))
        assert not waiting["is_error"], waiting["text"]

    with http_server(tmp_path, KEY, port) as base:
        rc, output = shell.send(waiting, document)
        assert rc == 0, output
        assert json.loads(output)["outcome"] == "Saved Invented voucher."
        assert "Kept as Invented voucher." in kept(base, waiting)
        assert "Kept as Receipt photo." in kept(base, first)

    assert kept_bytes(vault, PICTURE) and kept_bytes(vault, PDF)


def test_the_reply_names_the_servers_own_address_and_no_page_or_parts(local_http, source_schema):
    reply = _save(local_http, source_schema, upload={"path": "/work/voucher.pdf"})

    assert reply["send"]["url"] == "http://127.0.0.1:8765/upload"
    assert reply["diagnostics"]["max_bytes"] == upload_handoff.ticket_limit(None)
    told = str({key: value for key, value in reply.items() if key != "send"})
    assert "upload_files" not in told and " in parts" not in told and "`page`" not in told
    assert "say that it is not kept" in reply["next"][-1]["text"]
    assert "first read this upload's `status`" in reply["diagnostics"]["if_transfer_fails"]


@pytest.mark.parametrize("address", [
    "https://memory.example.com/upload", "http://127.0.0.1:8765/upload", "http://[::1]:8765/upload"])
def test_every_saves_upload_says_to_compare_the_hash_before_it_is_called_kept(address):
    told = upload_handoff._transfer_failure(address)
    assert "compare the `hash` there, or in its `receipt`, with your file's SHA-256" in told
    assert ("outside the sandbox" in told) is address.startswith("http://")


def test_a_client_with_its_own_local_token_gets_the_address_and_keeps_the_rules_of_its_login(
        local_http, source_schema, tmp_path, monkeypatch):
    """Its login binds the upload, so it also has the calls and the page that a caller without a login lacks."""
    authority = auth_sessions.SessionAuthority.local(
        directory=tmp_path / "sessions", signing_root="synthetic-private-signing-key",
        issuer=local_ingress.LOCAL_ISSUER, audience=local_ingress.LOCAL_AUDIENCE)
    monkeypatch.setattr(server_auth, "build_local_session_authority", lambda **_: authority)
    _bearer, record = asyncio.run(authority.issue(
        client_id="home", scopes=list(local_ingress.LOCAL_SCOPES),
        identity=auth_sessions.SessionIdentity(github_user_id=42, github_login="example")))
    who = replace(
        principal.local_owner_principal(surface="mcp"),
        client_binding=principal.ClientBinding(authority.issuer, record.client_id),
        origin_session=principal.OriginSessionBinding(record.session_id, record.generation, record.audience))

    reply = _save(local_http, source_schema, who, upload={"path": "/work/voucher.pdf"})

    assert reply["send"]["url"] == "http://127.0.0.1:8765/upload"
    assert "upload_files" in reply["next"][-1]["text"]
    assert reply["diagnostics"]["max_bytes"] > upload_handoff.ticket_limit(None), "it may send a file in parts"
    assert "first read this upload's `status`" in reply["diagnostics"]["if_transfer_fails"]
    assert _post(local_http, reply, PDF).status_code == 201
    assert _status(local_http, reply, who)["state"] == "saved"
    with principal.request_scope(who):
        proof = upload_handoff.prepare_upload(
            local_http[0], lane="evidence", expected_sha256=None, destination={"scope": "Test", "category": "Vouchers"})
    assert proof["page"].startswith("http://127.0.0.1:8765/upload/send#")


def test_a_send_that_its_server_did_not_finish_reads_as_ended_and_a_refused_one_does_not(
        local_http, source_schema, tmp_path, monkeypatch):
    """An upload of this server outlives a restart, so only a send that was arriving ends with the process."""
    reply, seen = _save(local_http, source_schema, upload={"path": "/work/voucher.pdf"}), {}
    real = local_uploads.this_server

    async def cut(_vault, _request, _ticket):
        monkeypatch.setattr(local_uploads, "this_server", real)
        seen.update(_status(local_http, reply))
        return 400, {"code": "UPLOAD_BROKEN_OFF", "reason": "the send ended before the whole file arrived"}, True, {}

    with monkeypatch.context() as patched:
        patched.setattr(server_transfer, "_hold_ticket_upload", cut)
        patched.setattr(local_uploads, "this_server", lambda: {"owner": "1:gone", "state_dir": str(tmp_path)})
        assert _post(local_http, reply, PDF).status_code == 400

    assert seen["state"] == "expired" and "call the same save again" in seen["next"].lower()
    assert _status(local_http, reply)["state"] == "not_received", "the upload still works"
    assert _post(local_http, reply, PDF).status_code == 201


@pytest.mark.parametrize("host, address", [
    ("127.0.0.1", "http://127.0.0.1:81"), ("::1", "http://[::1]:81"), ("[::1]", "http://[::1]:81")])
def test_the_address_follows_the_loopback_bind(host, address):
    try:
        local_uploads.serve_http(host, 81)
        assert local_uploads.http_address() == address
        assert upload_handoff.upload_endpoint(address + "/upload") == address + "/upload"
        local_uploads.serve_http(host, 0)
        assert local_uploads.http_address() is None, "a port that the system picks is not known here"
    finally:
        local_uploads.stop_http()


@pytest.mark.parametrize("surface", ["rest", "library", "cli", "transfer"])
def test_a_caller_that_is_not_the_key_holder_is_still_refused(local_http, source_schema, surface):
    with pytest.raises(ValueError, match="this connection cannot take a file by its path"):
        _save(local_http, source_schema, principal.owner_principal(surface=surface), upload={"path": "/work/a.pdf"})


def test_the_key_of_a_server_with_a_sign_in_issues_nothing(local_http, source_schema):
    """Only the loopback server without a sign-in takes the key as an uploader."""
    local_uploads.stop_http()
    with pytest.raises(ValueError, match="this connection cannot take a file by its path"):
        _save(local_http, source_schema, upload={"path": "/work/a.pdf"})


def test_an_upload_without_a_save_is_refused_and_names_the_save(local_http):
    vault, who, _app = local_http
    with principal.request_scope(who):
        with pytest.raises(ValueError, match="only as part of its save. Call save_source"):
            upload_handoff.prepare_upload(vault, lane="source", expected_sha256="0" * 64)
        with pytest.raises(ValueError, match="nothing is imported yet"):
            upload_handoff.prepare_upload(vault, lane="import", expected_sha256="0" * 64)


def test_a_new_key_ends_the_open_uploads_and_the_old_key_returning_opens_them(
        local_http, source_schema, monkeypatch):
    reply = _save(local_http, source_schema, upload={"path": "/work/voucher.pdf"})

    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "another-long-synthetic-service-key")
    refused = _post(local_http, reply, PDF)
    assert refused.status_code == 401, refused.text
    assert not kept_bytes(local_http[0], PDF)

    monkeypatch.setenv("EVERMATTER_REST_API_KEY", KEY)
    fresh = _save(local_http, source_schema, upload={"path": "/work/voucher.pdf"})
    saved = _post(local_http, fresh, PDF)
    assert saved.status_code == 201, saved.text
    assert _status(local_http, fresh)["state"] == "saved"


def test_another_key_reads_neither_the_status_nor_the_held_file(local_http, source_schema, managers):  # noqa: F811
    reply = _save(local_http, source_schema, upload={"path": "/work/voucher.pdf"})
    with _Hold(managers[1], local_http[0]):
        held = _post(local_http, reply, PDF).json()["diagnostics"]["file"]

    stranger = _key_holder("another-long-synthetic-service-key")
    assert _status(local_http, reply, stranger)["state"] == "not_found"
    refused = _save(local_http, source_schema, stranger, files=[held])
    assert {row.get("outcome") or row.get("state") for row in refused["files"]} == {"failed"}, refused
    assert not kept_bytes(local_http[0], PDF)


@pytest.mark.parametrize("restarted", [False, True])
def test_a_busy_store_holds_the_file_for_its_handle(
        local_http, source_schema, managers, restarted):  # noqa: F811
    """Nobody retries for this caller, so the answer says how long the file waits and names the call that saves it."""
    vault, who, _app = local_http
    reply = _save(local_http, source_schema, upload={"path": "/work/voucher.pdf"})
    with _Hold(managers[1], vault):
        answer = _post(local_http, reply, PDF).json()

    assert answer["outcome"].startswith("Not saved yet: ")
    assert "held for one hour" in answer["outcome"]
    assert answer["diagnostics"]["next"] == upload_handoff.redeem_step("source")
    status = _status(local_http, reply)
    assert status["state"] == "held", status
    if restarted:
        local_uploads.stop_http()
        local_uploads.serve_http("127.0.0.1", 9000)

    saved = _save(local_http, source_schema, files=[answer["diagnostics"]["file"]])

    assert "error" not in saved, saved
    assert len(kept_bytes(vault, PDF)) == 1


def test_a_file_above_one_request_is_refused_with_the_limit_of_one_request(
        local_http, source_schema, monkeypatch):
    monkeypatch.setattr(upload_sessions, "ticket_request_max_bytes", lambda: 64)
    reply = _save(local_http, source_schema, upload={"path": "/work/voucher.pdf"})
    assert reply["diagnostics"]["max_bytes"] == 64

    refused = _post(local_http, reply, b"%PDF" + b"x" * 4096)

    assert refused.status_code == 413, refused.text
    assert "one request takes a file of at most 64 bytes" in refused.text and "in parts" not in refused.text
    # The upload still works for a file that fits.
    assert _post(local_http, reply, b"%PDF small").status_code == 201


def test_no_session_for_parts_opens_for_a_local_upload(local_http, source_schema):
    reply = _save(local_http, source_schema, upload={"path": "/work/voucher.pdf"})

    async def create():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=local_http[-1]), base_url="http://127.0.0.1:8765") as client:
            return await client.post("/upload/sessions", headers={
                "Authorization": "Bearer " + reply["send"]["ticket"], "Tus-Resumable": upload_sessions.TUS_VERSION,
                "Upload-Length": str(len(PDF)),
                "Upload-Metadata": ",".join(f"{name} {base64.b64encode(value.encode()).decode()}" for name, value in (
                    ("filename", "voucher.pdf"), ("sha256", hashlib.sha256(PDF).hexdigest())))})
    refused = asyncio.run(create())

    assert refused.status_code == 403, refused.text
    assert "UPLOAD_ONE_REQUEST_ONLY" in refused.text and "in parts" not in refused.text
    assert _post(local_http, reply, PDF).status_code == 201, "the refusal leaves the upload usable"


@needs_shell
def test_the_upload_block_tells_the_limit_when_a_file_is_too_large(local_http, source_schema, tmp_path, monkeypatch):
    from test_upload_sessions import _listening

    monkeypatch.setattr(upload_sessions, "ticket_request_max_bytes", lambda: 64)
    file = tmp_path / "voucher.pdf"
    file.write_bytes(b"%PDF" + b"x" * 4096)
    with _listening(local_http[-1]) as (host, port):
        local_uploads.serve_http(host, port)
        reply = _save(local_http, source_schema, upload={"path": str(file)})
        rc, output = Sandbox(tmp_path).send(reply, file)

    assert rc != 0
    assert "one request takes a file of at most 64 bytes" in output and "in parts" not in output, output


def test_the_file_guide_of_a_local_install_names_no_page(local_http):
    with principal.request_scope(local_http[1]):
        answer = public_surface.help_for("upload-block", commands.PRODUCT_COMMANDS, vault_root=local_http[0])
    assert "upload_files" not in answer["guide"] and "say that it is not kept" in answer["guide"]
    assert "upload_files" in file_routes.guide(home=None)["guide"], "a server with a sign-in still names its page"


def test_a_binding_names_only_the_two_local_callers():
    holder = _key_holder()
    pipe = principal.owner_principal(surface="mcp")
    assert held_uploads.principal_binding(holder) != held_uploads.principal_binding(pipe)
    assert held_uploads.principal_binding(holder).startswith("local:")
    assert held_uploads.principal_binding(holder) != held_uploads.principal_binding(_key_holder("another-key"))
    for other in (principal.owner_principal(surface="rest"), principal.owner_principal(surface="cli"),
                  principal.owner_principal(surface="library"), replace(holder, surface="rest"),
                  replace(holder, issuer_family="mcp-oauth:synthetic"), replace(pipe, audience_id="someone-else"),
                  principal.most_restrictive_principal(surface="mcp")):
        assert held_uploads.principal_binding(other) is None, other


def test_the_recorded_issuer_family_is_the_one_a_key_resolves_to(monkeypatch):
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", KEY)
    monkeypatch.setattr(principal, "_mcp_identity_claims", lambda: ({"sub": KEY, "iss": "bearer"}, None))
    who = principal.resolve_mcp_principal()
    assert local_uploads.kind(who) == local_uploads.SERVICE_KEY and local_uploads.stands(who)
