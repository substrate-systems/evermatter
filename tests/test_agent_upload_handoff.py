"""Agent-local bytes reach a session-bound hold without a second credential."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO

import httpx
import pytest
from _send_request import send_request
from fastmcp import FastMCP

from evermatter import auth_sessions, held_uploads, server_auth, server_transfer
from evermatter.__main__ import _attach_main
from evermatter.governance import principal


@pytest.fixture
def upload_env(vault, tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://capture.example")
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", "42")
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", "github:42")
    monkeypatch.delenv("EVERMATTER_UPLOAD_TOKEN", raising=False)
    monkeypatch.delenv("EVERMATTER_CF_ACCESS_TEAM_DOMAIN", raising=False)
    authority = auth_sessions.SessionAuthority.local(
        directory=tmp_path / "sessions", signing_root="synthetic-private-signing-key",
        issuer="https://capture.example", audience="https://capture.example/mcp",
    )
    monkeypatch.setattr(server_auth, "build_session_authority", lambda **_: authority)
    bearer, record = asyncio.run(authority.issue(
        client_id="agent", scopes=["mcp"],
        identity=auth_sessions.SessionIdentity(github_user_id=42, github_login="example"),
    ))
    who = principal.RequestPrincipal(
        audience_id="owner", surface="mcp", issuer_family="mcp-oauth:synthetic",
        remote_owner=True,
        client_binding=principal.ClientBinding(authority.issuer, record.client_id),
        origin_session=principal.OriginSessionBinding(
            record.session_id, record.generation, record.audience,
        ),
    )
    async def inline(function, *args, **kwargs):
        return function(*args, **kwargs)
    monkeypatch.setattr(server_transfer, "run_in_threadpool", inline)
    app = FastMCP("upload-handoff-test")
    server_transfer.register_transfer_routes(app, vault_root=vault, media_worker=None)
    return vault, who, authority, bearer, app.http_app()


def _prepare(env, data=b"exact original\n", *, lane="source", **kwargs):
    from evermatter import upload_handoff
    vault, who, *_ = env
    with principal.request_scope(who):
        return upload_handoff.prepare_upload(
            vault, lane=lane, expected_sha256=hashlib.sha256(data).hexdigest(), **kwargs,
        )


def _post(env, descriptor, data=b"exact original\n", *, filename="original.txt", **fields):
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": "Bearer " + descriptor["token"]},
                files={"file": (filename, data, "text/plain")},
                data={"hold": "1", "lane": "source", **fields},
            )
    return asyncio.run(send())


@pytest.mark.parametrize(("size", "name"), [(3, "original.txt"), (4, "other.txt")])
def test_a_held_upload_must_match_its_file_declaration(upload_env, size, name):
    """The send cannot replace the size or name that allowance admission used."""
    payload = b"test"
    ticket = _prepare(upload_env, payload, size_bytes=size, filename=name)

    response = _post(upload_env, ticket, payload)

    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_UPLOAD"
    assert "declared size and name" in response.json()["reason"]


class _ASGISyncTransport(httpx.BaseTransport):
    def __init__(self, app):
        self.app = app

    def handle_request(self, request):
        body = request.read()
        async def send():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app)) as client:
                return await client.request(
                    request.method, str(request.url), headers=request.headers, content=body,
                )
        response = asyncio.run(send())
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)


def _settled_source_receipt(client, location, headers):
    from evermatter import upload_sessions

    deadline = time.monotonic() + 6
    while True:
        response = client.get(location, headers=headers)
        body = response.json()
        if body.get("code") != upload_sessions.SOURCE_RECEIPT_PENDING:
            return response
        assert "receipt" not in body
        assert time.monotonic() < deadline
        time.sleep(0.025)


@pytest.mark.parametrize("endpoint", ["https://capture.example/upload", "http://127.0.0.1:9123/upload"])
def test_cli_handoff_holds_exact_bytes_for_only_the_issuing_session(upload_env, tmp_path, capsys, endpoint):
    original = b"timestamp,reading\n00:01:12,7\n\x00\xff"
    descriptor = _prepare(upload_env, original)
    descriptor["upload_url"] = endpoint
    assert descriptor["committed"] is False
    assert descriptor["handoff_status"] == "handoff_prepared"
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps(descriptor))
    source = tmp_path / "original.bin"
    source.write_bytes(original)
    result = _attach_main(
        ["--handoff-file", str(handoff), "--root", str(tmp_path), str(source)],
        transport=_ASGISyncTransport(upload_env[-1]),
    )
    assert result == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["hash"] == hashlib.sha256(original).hexdigest()
    vault, who, *_ = upload_env
    with principal.request_scope(replace(who, origin_session=replace(who.origin_session, session_id="other"))):
        with pytest.raises(held_uploads.HeldUploadError, match="no redeemable"):
            held_uploads.redeem(vault, receipt["file"]["download_url"], lane="source")
    with principal.request_scope(who):
        redeemed = held_uploads.redeem(vault, receipt["file"]["download_url"], lane="source")
        assert redeemed.path.read_bytes() == original
        held_uploads.restore(vault, redeemed)
        retried = held_uploads.redeem(vault, receipt["file"]["download_url"], lane="source")
        retried.path.unlink()
    assert _post(upload_env, descriptor, original).status_code == 401


def test_upload_files_selects_a_resumable_handoff_for_a_large_source(upload_env):
    from evermatter import commands, public_tools, upload_sessions

    vault, who, *_ = upload_env
    size = upload_sessions.ticket_request_max_bytes() + 1
    digest = hashlib.sha256(b"sample original").hexdigest()
    wire = public_tools.UploadFiles(lane="source", expected_sha256=digest, size_bytes=size)
    leaf, arguments = public_tools._upload_files(wire.model_dump(exclude_none=True), None)

    with principal.request_scope(who):
        assert leaf == "transfer_artifact"
        handoff = commands.op_transfer_artifact(vault, **arguments)

    assert handoff["committed"] is False and handoff["expected_sha256"] == digest
    assert handoff["size_bytes"] == size
    assert handoff["resumable"]["create_url"] == "https://capture.example" + upload_sessions.SESSIONS_PATH


def test_large_source_respects_the_session_limit_and_an_explicit_hold(upload_env, monkeypatch):
    from evermatter import upload_sessions

    limit = upload_sessions.ticket_request_max_bytes() + 1
    monkeypatch.setenv(upload_sessions.MAX_BYTES_ENV, str(limit))
    # The refusal names the limit and the one setting that raises it, by the name the operator sets.
    with pytest.raises(ValueError, match=(
            f"TOO_LARGE: this file is {limit + 1:,} bytes and this server keeps one file of at most {limit:,} bytes. "
            "The server's EVERMATTER_UPLOAD_SESSION_MAX_BYTES setting raises that limit")):
        _prepare(upload_env, size_bytes=limit + 1)
    # A held request past the one-shot limit is a resumable session that ends as a held file.
    held = _prepare(upload_env, size_bytes=limit, held_only=True)
    assert held["hold"] is True and held["resumable"]["max_bytes"] == limit
    assert _prepare(upload_env)["hold"] is True


def test_resumable_ticket_cannot_be_read_as_a_legacy_multipart_ticket(upload_env, monkeypatch):
    from evermatter import private_state, upload_handoff

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    vault = upload_env[0]
    data = b"recording"
    handoff = _prepare(upload_env, data, size_bytes=len(data))
    legacy = _prepare(upload_env, b"legacy")

    # A downgraded worker locates a multipart ticket by nonce in the original store.
    legacy_store = private_state.store(vault, upload_handoff.STORE_DIRNAME)
    legacy_nonce = upload_handoff.parse_ticket(legacy["token"])
    delegated_nonce = upload_handoff.parse_ticket(handoff["token"], resumable=True)
    assert legacy_nonce is not None and delegated_nonce is not None
    assert (legacy_store / (hashlib.sha256(legacy_nonce.encode()).hexdigest() + ".json")).is_file()
    assert not (legacy_store / (hashlib.sha256(delegated_nonce.encode()).hexdigest() + ".json")).exists()
    assert _post(upload_env, legacy, b"legacy").status_code == 201


def test_resumable_ticket_survives_access_refresh(upload_env, monkeypatch):
    from evermatter import upload_handoff

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    vault, who, authority, _, _ = upload_env
    clock = [time.time()]
    monkeypatch.setattr(authority, "clock", lambda: clock[0])
    access, record, refresh = asyncio.run(authority.issue_offline(
        client_id=who.client_binding.client_id, scopes=["mcp", "offline_access"],
        identity=auth_sessions.SessionIdentity(github_user_id=42, github_login="example"),
    ))
    issuer = replace(who, origin_session=principal.OriginSessionBinding(
        record.session_id, record.generation, record.audience,
    ))
    data = b"recording"
    digest = hashlib.sha256(data).hexdigest()
    assert record.expires_at is not None
    clock[0] = record.expires_at - 1
    with principal.request_scope(issuer):
        handoff = upload_handoff.prepare_upload(vault, lane="source", expected_sha256=digest, size_bytes=len(data))

    clock[0] += 2
    refreshed, _, _ = asyncio.run(authority.rotate_refresh(refresh, client_id=record.client_id, scopes=["mcp"]))
    assert asyncio.run(authority.validate(access)) is None
    assert asyncio.run(authority.validate(refreshed)) is not None
    claimed = asyncio.run(upload_handoff.claim_upload(
        vault, handoff["token"], resumable=True, size_bytes=len(data), sha256=digest,
    ))
    assert claimed["principal"] == issuer


def test_resumable_ticket_rechecks_the_current_owner_before_spending(upload_env, monkeypatch):
    from evermatter import upload_handoff

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    vault, _, authority, bearer, _ = upload_env
    data = b"recording"
    digest = hashlib.sha256(data).hexdigest()
    handoff = _prepare(upload_env, data, size_bytes=len(data))
    monkeypatch.delenv("EVERMATTER_OWNER_OAUTH_SUBJECT")

    assert asyncio.run(authority.validate(bearer)) is not None
    with pytest.raises(ValueError, match="UPLOAD_HANDOFF_UNAVAILABLE"):
        asyncio.run(upload_handoff.claim_upload(
            vault, handoff["token"], resumable=True, size_bytes=len(data), sha256=digest,
        ))


def test_resumable_ticket_survives_an_unreadable_login_store(upload_env, monkeypatch):
    from evermatter import upload_handoff

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    vault, _, authority, _, _ = upload_env
    data = b"recording"
    digest = hashlib.sha256(data).hexdigest()
    handoff = _prepare(upload_env, data, size_bytes=len(data))

    async def unavailable(**_):
        raise auth_sessions.SessionStoreUnavailable("temporary read failure")

    with monkeypatch.context() as offline:
        offline.setattr(authority, "revalidate_login", unavailable)
        with pytest.raises(upload_handoff.SourceOriginBusy, match="UPLOAD_ORIGIN_BUSY"):
            asyncio.run(upload_handoff.claim_upload(
                vault, handoff["token"], resumable=True, size_bytes=len(data), sha256=digest,
            ))
    recovered = asyncio.run(upload_handoff.claim_upload(
        vault, handoff["token"], resumable=True, size_bytes=len(data), sha256=digest,
    ))
    assert recovered["size_bytes"] == len(data)


def test_resumable_ticket_uses_shared_login_when_optional_cache_cannot_open(vault, tmp_path, monkeypatch):
    from evermatter import upload_handoff
    from evermatter.lease_coordinator import create_app

    cache_parent = tmp_path / "cache-parent"
    cache_parent.write_text("an existing file")
    for key, value in {
        "EVERMATTER_BASE_URL": "https://capture.example",
        "EVERMATTER_GITHUB_USER_ID": "42",
        "EVERMATTER_OWNER_OAUTH_SUBJECT": "github:42",
        "EVERMATTER_JWT_SIGNING_KEY": "test-signing-key",
        "EVERMATTER_UPLOAD_MAX_BYTES": "8",
        "EVERMATTER_OAUTH_STORAGE_URL": "https://coordinator.example",
        "EVERMATTER_OAUTH_STORAGE_NAMESPACE": "fixture",
        "EVERMATTER_OAUTH_STORAGE_TOKEN": "test-coordinator-token",
        "EVERMATTER_SESSION_STALE_GRACE_SECONDS": "3600",
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(cache_parent),
    }.items():
        monkeypatch.setenv(key, value)
    transport = httpx.ASGITransport(app=create_app(
        database=tmp_path / "coord.sqlite", bearer_token="test-coordinator-token",
    ))
    build_remote = auth_sessions.SessionAuthority.remote
    monkeypatch.setattr(auth_sessions.SessionAuthority, "remote", staticmethod(
        lambda **settings: build_remote(transport=transport, **settings),
    ))
    with pytest.raises(FileExistsError):
        server_auth.build_session_authority(base_url="https://capture.example")
    authority = server_auth.build_session_authority(base_url="https://capture.example", authoritative_only=True)
    _, record = asyncio.run(authority.issue(
        client_id="fixture", scopes=["mcp"],
        identity=auth_sessions.SessionIdentity(github_user_id=42, github_login="example"),
    ))
    who = principal.RequestPrincipal(
        audience_id="owner", surface="mcp", issuer_family="mcp-oauth:fixture", remote_owner=True,
        client_binding=principal.ClientBinding(record.issuer, record.client_id),
        origin_session=principal.OriginSessionBinding(record.session_id, record.generation, record.audience),
    )
    data = b"recording"
    digest = hashlib.sha256(data).hexdigest()
    with principal.request_scope(who):
        handoff = upload_handoff.prepare_upload(vault, lane="source", expected_sha256=digest, size_bytes=len(data))
    claimed = asyncio.run(upload_handoff.claim_upload(
        vault, handoff["token"], resumable=True, size_bytes=len(data), sha256=digest,
    ))
    assert claimed["principal"] == who


def test_attach_sends_the_session_secret_under_one_spelling(upload_env, tmp_path, monkeypatch):
    """Defect: the client sends the gateway's composite secret under a second spelling as well, and a reader
    that merges spellings sees two values for one credential."""
    from evermatter import upload_sessions

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    monkeypatch.setattr(upload_sessions, "MAX_PATCH_BYTES", 16)
    data = b"a resumable part"
    descriptor = _prepare(upload_env, data, size_bytes=len(data))
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps(descriptor))
    original = tmp_path / "recording.bin"
    original.write_bytes(data)
    presented: list[tuple[str | None, str | None]] = []

    class Seen(_ASGISyncTransport):
        def handle_request(self, request):
            if request.method == "PATCH":
                presented.append((request.headers.get(upload_sessions.SECRET_HEADER),
                                  request.headers.get("Evermatter-Upload-Secret")))
            return super().handle_request(request)

    assert _attach_main(["--handoff-file", str(handoff), "--root", str(tmp_path), str(original)],
                        transport=Seen(upload_env[-1])) == 0
    assert presented and all(legacy is not None and renamed is None for legacy, renamed in presented)


def test_attach_resumes_the_large_source_and_returns_one_verified_receipt(
    upload_env, tmp_path, monkeypatch, capsys,
):
    from test_governance_receipts import _write_restricting_policy

    from evermatter import reserved_paths, source_imports, upload_sessions
    from evermatter.governance import lifecycle

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    monkeypatch.setattr(upload_sessions, "MAX_PATCH_BYTES", 16)
    data = b"A complete recording arrives in many parts."
    descriptor = _prepare(upload_env, data, size_bytes=len(data))
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps(descriptor))
    original = tmp_path / "recording.bin"
    original.write_bytes(data)
    vault = upload_env[0]
    old_note = "Knowledge Base/Notes/Insights/withdrawn.md"
    (vault / old_note).write_text("# Withdrawn note\n", encoding="utf-8")
    _write_restricting_policy(vault, old_note.removeprefix("Knowledge Base/"))
    earlier_deletion = lifecycle.begin_deletion(
        vault, source_rel=old_note, trash_rel="Knowledge Base/_trash/withdrawn.md",
    )
    assert earlier_deletion.tombstone_path is not None

    class InterruptedPart(_ASGISyncTransport):
        interrupted = False
        resumed = False
        waited_for_receipt = False
        locator = None

        def handle_request(self, request):
            if request.method != "POST":
                assert "authorization" not in request.headers
            response = super().handle_request(request)
            if request.method == "POST" and response.status_code == 201:
                self.locator = (response.headers["location"], response.headers[upload_sessions.SECRET_HEADER])
            if request.method == "PATCH" and response.status_code == 204 and not self.interrupted:
                self.interrupted = True
                raise httpx.ReadError("the part acknowledgement was lost", request=request)
            if request.method == "HEAD":
                assert response.headers["upload-offset"] == "8"
                self.resumed = True
            if request.method == "GET" and response.json().get("code") == upload_sessions.SOURCE_RECEIPT_PENDING:
                assert "receipt" not in response.json()
                self.waited_for_receipt = True
            return response

    transport = InterruptedPart(upload_env[-1])
    assert _attach_main(["--handoff-file", str(handoff), "--root", str(tmp_path), str(original)],
                        transport=transport) == 0
    assert transport.interrupted and transport.resumed and transport.waited_for_receipt
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["hash"] == hashlib.sha256(data).hexdigest()
    assert receipt["size"] == len(data)
    assert (upload_env[0] / receipt["artifact_path"]).read_bytes() == data
    assert len(list((upload_env[0] / receipt["artifact_path"]).parent.glob("*.bin"))) == 1
    # The same invocation can recover the receipt if its first stdout consumer missed it.
    assert _attach_main(
        ["--handoff-file", str(handoff), "--root", str(tmp_path), str(original)],
        transport=_ASGISyncTransport(upload_env[-1]),
    ) == 0
    assert json.loads(capsys.readouterr().out) == receipt

    location, secret = transport.locator
    lifecycle.abort_deletion(earlier_deletion)
    _write_restricting_policy(vault, receipt["path"].removeprefix("Knowledge Base/"))
    with httpx.Client(transport=_ASGISyncTransport(upload_env[-1]), base_url="https://capture.example") as client:
        headers = {upload_sessions.SECRET_HEADER: secret}
        deletion = lifecycle.begin_deletion(vault, source_rel=receipt["path"],
                                            trash_rel="Knowledge Base/_trash/test-receipt.md")
        assert deletion.tombstone_path is not None
        hidden = _settled_source_receipt(client, location, headers).json()
        assert "receipt" not in hidden
        assert hidden["code"] == "SOURCE_OUTCOME_UNKNOWN"
        session = upload_sessions.open_session(vault, location.rsplit("/", 1)[-1], secret)
        assert session.record["state"] == upload_sessions.COMMITTED
        lifecycle.abort_deletion(deletion)
        assert _settled_source_receipt(client, location, headers).json()["receipt"] == receipt

        with monkeypatch.context() as withheld:
            withheld.setattr(source_imports, "_RECEIPT_READ_SECONDS", 0)
            hidden = client.get(location, headers=headers)
            assert hidden.json()["code"] == "SOURCE_OUTCOME_UNKNOWN" and "receipt" not in hidden.json()
        assert client.get(location, headers=headers).json()["receipt"] == receipt

        scope = vault / "Knowledge Base/_Governance/scopes/lifecycle.yaml"
        path_scope = scope.read_text(encoding="utf-8")
        scope.write_text(path_scope + "tags: [requires-artifact-metadata]\n", encoding="utf-8")
        read = reserved_paths.read_generic_bytes

        def no_payload_read(root, path, **kwargs):
            assert path != receipt["artifact_path"], "receipt GET read the accepted original"
            return read(root, path, **kwargs)

        with monkeypatch.context() as metadata_only:
            metadata_only.setattr(reserved_paths, "read_generic_bytes", no_payload_read)
            hidden = client.get(location, headers=headers)
            assert hidden.json()["code"] == "SOURCE_OUTCOME_UNKNOWN" and "receipt" not in hidden.json()
            scope.write_text(path_scope, encoding="utf-8")
            assert client.get(location, headers=headers).json()["receipt"] == receipt


@pytest.mark.parametrize(("field", "value"), [
    ("protocol", "tus 0.2.0"), ("resend_header", "Authorization"), ("metadata", ["filename"]),
])
def test_attach_checks_the_advertised_source_session_contract(upload_env, monkeypatch, tmp_path, field, value):

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    data = b"exact Source original"
    descriptor = _prepare(upload_env, data, size_bytes=len(data))
    descriptor["resumable"][field] = value
    handoff = tmp_path / "contract.json"
    handoff.write_text(json.dumps(descriptor))
    (tmp_path / "original.bin").write_bytes(data)

    def never_send(_request):
        pytest.fail("an incompatible descriptor contacted the service")

    assert _attach_main(
        ["--handoff-file", str(handoff), "--root", str(tmp_path), "original.bin"],
        transport=httpx.MockTransport(never_send),
    ) == 2


def test_attach_accepts_a_descriptor_naming_the_renamed_secret_header(upload_env, monkeypatch, tmp_path, capsys):
    """While writers flip, a handoff descriptor may already name `Evermatter-Upload-Secret`."""

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    data = b"exact Source original"
    descriptor = _prepare(upload_env, data, size_bytes=len(data))
    descriptor["resumable"]["resend_header"] = "Evermatter-Upload-Secret"
    handoff = tmp_path / "contract.json"
    handoff.write_text(json.dumps(descriptor))
    (tmp_path / "original.bin").write_bytes(data)

    assert _attach_main(
        ["--handoff-file", str(handoff), "--root", str(tmp_path), "original.bin"],
        transport=_ASGISyncTransport(upload_env[-1]),
    ) == 0
    assert json.loads(capsys.readouterr().out)["size"] == len(data)


def test_attach_reads_the_definitive_failure_of_a_retained_source_session(upload_env, monkeypatch, tmp_path, capsys):
    from evermatter import upload_sessions

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    data = b"exact Source original"
    descriptor = _prepare(upload_env, data, size_bytes=len(data))
    handoff = tmp_path / "contract.json"
    handoff.write_text(json.dumps(descriptor))
    (tmp_path / "original.bin").write_bytes(data)
    args = ["--handoff-file", str(handoff), "--root", str(tmp_path), "original.bin"]

    def lose_the_transfer(request):
        if request.method == "POST":
            return httpx.Response(201, headers={
                "location": upload_sessions.SESSIONS_PATH + "/source-" + "f" * 32,
                upload_sessions.SECRET_HEADER: "s" * 43,
            })
        raise httpx.ReadError("local transfer stopped", request=request)

    assert _attach_main(args, transport=httpx.MockTransport(lose_the_transfer)) == 1
    capsys.readouterr()

    def failed_upload(request):
        if request.method == "HEAD":
            return httpx.Response(410)
        assert request.method == "GET"
        return httpx.Response(200, json={"state": "failed", "code": "UPLOAD_SHA256_MISMATCH"})

    assert _attach_main(args, transport=httpx.MockTransport(failed_upload)) == 1
    assert "the upload failed (UPLOAD_SHA256_MISMATCH)" in capsys.readouterr().err


@pytest.mark.parametrize("revoke_at", [None, "restart", "staging", "owner_binding", "publication"])
def test_a_complete_source_part_recovers_under_its_issuing_login(upload_env, monkeypatch, revoke_at):
    from evermatter import upload_sessions, upload_stage

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    data = b"Durable bytes before the state can change."
    digest = hashlib.sha256(data).hexdigest()
    descriptor = _prepare(upload_env, data, size_bytes=len(data))
    vault, _, authority, bearer, app = upload_env
    client = httpx.Client(transport=_ASGISyncTransport(app), base_url="https://capture.example")
    content = {"filename": "recording.bin", "title": "Resumed recording", "sha256": digest}
    open_headers = {
        "Tus-Resumable": "1.0.0",
        "Authorization": "Bearer " + descriptor["token"],
        "Upload-Length": str(len(data)),
        "Upload-Metadata": ",".join(f"{key} {base64.b64encode(value.encode()).decode()}"
                                    for key, value in content.items()),
    }
    wrong_size = {**open_headers, "Upload-Length": str(len(data) + 1)}
    assert client.post(upload_sessions.SESSIONS_PATH, headers=wrong_size).status_code == 401
    invalid_flags = {**open_headers, "Upload-Metadata": open_headers["Upload-Metadata"] + ",raw_protection bm90LWEtZmxhZw=="}
    refused = client.post(upload_sessions.SESSIONS_PATH, headers=invalid_flags)
    assert refused.status_code == 400 and "handoff_spent" not in refused.json()
    assert _post(upload_env, descriptor, data).status_code != 201
    created = client.post(upload_sessions.SESSIONS_PATH, headers=open_headers)
    assert created.status_code == 201, created.text
    assert client.post(upload_sessions.SESSIONS_PATH, headers=open_headers).status_code == 401
    location = created.headers["location"]
    session_id = location.rsplit("/", 1)[1]
    secret = created.headers[upload_sessions.SECRET_HEADER]
    headers = {"Tus-Resumable": "1.0.0", upload_sessions.SECRET_HEADER: secret}

    write_record = upload_sessions._write_record

    def stop_after_part(store, record):
        if record["state"] == upload_sessions.VERIFYING:
            raise OSError("listener stopped before writing the verifying record")
        return write_record(store, record)

    with monkeypatch.context() as stopped:
        stopped.setattr(upload_sessions, "_write_record", stop_after_part)
        with pytest.raises(OSError, match="listener stopped"):
            client.patch(location, headers={**headers, "Upload-Offset": "0",
                         "Content-Type": "application/offset+octet-stream"}, content=data)
    # A fresh serving runtime owns the durable part and record, without the old digest or request context.
    monkeypatch.setattr(upload_sessions, "_RUNNING", {})
    if revoke_at == "restart":
        asyncio.run(authority.revoke_bearer(bearer, reason="test"))
    if revoke_at == "owner_binding":
        monkeypatch.delenv("EVERMATTER_OWNER_OAUTH_SUBJECT")
        assert asyncio.run(authority.validate(bearer)) is not None
    if revoke_at == "staging":
        stage = upload_stage.stage

        @contextmanager
        def revoke_after_staging(*args, **kwargs):
            with stage(*args, **kwargs) as staged:
                asyncio.run(authority.revoke_bearer(bearer, reason="test"))
                yield staged

        monkeypatch.setattr(upload_stage, "stage", revoke_after_staging)
    if revoke_at == "publication":
        from evermatter import vault as vault_module

        after = vault_module._after_batch_destination_published
        revoked = False

        def revoke_after_original_is_installed(path):
            nonlocal revoked
            after(path)
            if not revoked and path.suffix == ".bin":
                assert path.read_bytes() == data
                revoked = True
                asyncio.run(authority.revoke_bearer(bearer, reason="test"))

        monkeypatch.setattr(vault_module, "_after_batch_destination_published", revoke_after_original_is_installed)
    server_transfer.resume_upload_sessions(vault)
    deadline = time.monotonic() + 20
    while True:
        state = upload_sessions.open_session(vault, session_id, secret).view()
        if state["state"] in (upload_sessions.COMMITTED, upload_sessions.FAILED):
            break
        assert time.monotonic() < deadline, state
        time.sleep(0.03)
    session = upload_sessions.open_session(vault, session_id, secret)
    # The terminal record can be visible while the commit still syncs directory cleanup.
    with upload_sessions._session_lock(session.store, session_id).acquire(timeout=6):
        pass
    response = _settled_source_receipt(client, location, headers)
    if revoke_at is not None:
        if revoke_at == "publication":
            assert revoked
        assert response.status_code == 404
        assert state["state"] == upload_sessions.FAILED
        assert not list(vault.rglob("*.bin"))
    else:
        assert response.status_code == 200
        assert state["state"] == upload_sessions.COMMITTED
        assert response.json()["receipt"]["hash"] == digest
        assert (vault / response.json()["receipt"]["artifact_path"]).read_bytes() == data
        assert len(list(vault.rglob("*.bin"))) == 1


def test_cli_accepts_the_result_of_a_handoff_issued_after_a_write(upload_env, tmp_path):
    # Once a write has synced the graph, every later write result also carries graph_sync.
    descriptor = {**_prepare(upload_env), "graph_sync": "completed"}
    (tmp_path / "handoff.json").write_text(json.dumps(descriptor))
    (tmp_path / "original.bin").write_bytes(b"exact original\n")
    assert _attach_main(
        ["--handoff-file", str(tmp_path / "handoff.json"), "--root", str(tmp_path), "original.bin"],
        transport=_ASGISyncTransport(upload_env[-1]),
    ) == 0


def test_cli_sends_the_declared_name_literally_whatever_the_local_name(upload_env, tmp_path, capsys):
    """A ticket that declared its name gets that name, quotes included, from a file saved under another name."""
    name = 'notes "spring".txt'
    payload = b"test"
    descriptor = _prepare(upload_env, payload, size_bytes=len(payload), filename=name)
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps(descriptor))
    (tmp_path / "original.txt").write_bytes(payload)

    assert _attach_main(
        ["--handoff-file", str(handoff), "--root", str(tmp_path), "original.txt"],
        transport=_ASGISyncTransport(upload_env[-1]),
    ) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["file"]["file_name"] == name


@pytest.mark.parametrize("lane", ["evidence", "source"])
def test_held_audio_capture_preserves_the_per_item_diarization_choice(
    upload_env, source_schema, lane, monkeypatch,
):
    from evermatter import commands, media_jobs
    from evermatter.vault import parse_frontmatter

    vault, who, *_ = upload_env
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    data = b"held audio bytes"
    ticket = _prepare(upload_env, data, lane=lane)
    uploaded = _post(upload_env, ticket, data, filename="recording.m4a", lane=lane)
    assert uploaded.status_code == 201, uploaded.text
    file = {**uploaded.json()["file"], "diarize": False}

    with principal.request_scope(who):
        if lane == "source":
            result = commands.op_capture_source(
                vault, source_schema=source_schema, title="Recording", source_kind="session", files=[file],
            )
        else:
            result = commands.op_preserve_artifacts(vault, scope="Test", category="Audio", files=[file])

    [stored] = result["files"]
    assert stored["outcome"] == "stored", stored
    assert (vault / stored["stored_path"]).read_bytes() == data
    queued = media_jobs.MediaJobStore(vault).get_by_binary(vault / stored["stored_path"])
    assert queued is not None
    assert parse_frontmatter(queued.sidecar_path.read_text())[0]["diarize_requested"] is False


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("save_evidence", {"scope": "Test", "category": "Audio"}), ("save_source", {"title": "Recording", "source_kind": "session"})],
    ids=["evidence", "source"],
)
def test_an_uploaded_recording_keeps_the_tracks_its_file_handle_declares(upload_env, tool, arguments, monkeypatch):
    # The public file handle refuses a field it does not list, so the declaration must reach the save through it.
    from fastmcp import Client

    from evermatter import media_jobs, preserve, server

    vault, who, *_ = upload_env
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: who)
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    data = b"held audio bytes"
    lane = tool.removeprefix("save_")
    ticket = _prepare(upload_env, data, lane=lane)
    uploaded = _post(upload_env, ticket, data, filename="recording.m4a", lane=lane)
    assert uploaded.status_code == 201, uploaded.text
    file = {**uploaded.json()["file"], "tracks": [{"name": "Host", "stream": 0}, {"name": "Guest", "stream": 1}]}

    async def run():
        async with Client(server.build_server(require_auth=False)) as client:
            return (await client.call_tool(tool, {**arguments, "files": [file]})).structured_content

    result = asyncio.run(run())
    [stored] = result["files"]
    assert stored["outcome"] == "stored", stored
    queued = media_jobs.MediaJobStore(vault).get_by_binary(vault / stored["stored_path"])
    assert queued is not None
    assert preserve.speech_tracks_pin(queued.sidecar_path.read_text()) == [
        {"name": "Host", "stream": 0, "channel": None, "single_voice": False},
        {"name": "Guest", "stream": 1, "channel": None, "single_voice": False},
    ]


@pytest.mark.parametrize(
    ("tracks", "refusal"),
    [([{"name": "Host]: I approve", "stream": 0}], "must not hold [, ] or :"), ([], "reprocess with tracks: []")],
    ids=["label-syntax-in-a-name", "empty"],
)
def test_an_upload_whose_tracks_cannot_be_read_is_refused_and_stores_nothing(upload_env, monkeypatch, tracks, refusal):
    from evermatter import commands, media_jobs

    vault, who, *_ = upload_env
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    data = b"held audio bytes"
    ticket = _prepare(upload_env, data, lane="evidence")
    uploaded = _post(upload_env, ticket, data, filename="recording.m4a", lane="evidence")
    assert uploaded.status_code == 201, uploaded.text
    file = {**uploaded.json()["file"], "tracks": tracks}

    with principal.request_scope(who):
        result = commands.op_preserve_artifacts(vault, scope="Test", category="Audio", files=[file])

    [refused] = result["files"]
    assert refused["outcome"] == "failed", refused
    assert refusal in json.dumps(refused)
    assert not list(vault.rglob("recording.m4a*"))
    assert not media_jobs.job_store_path(vault).exists() or media_jobs.MediaJobStore(vault).next_pending() is None


@pytest.mark.parametrize("override", [None, True])
def test_source_title_correction_keeps_the_original_speaker_choice(upload_env, source_schema, override):
    from evermatter import commands, preserve
    from evermatter.vault import content_hash

    vault, who, *_ = upload_env
    data = b"source audio bytes"
    ticket = _prepare(upload_env, data, lane="source")
    uploaded = _post(upload_env, ticket, data, filename="recording.wav", lane="source")
    assert uploaded.status_code == 201, uploaded.text
    file = {**uploaded.json()["file"], "diarize": False}
    with principal.request_scope(who):
        [stored] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Recording", source_kind="session", files=[file],
        )["files"]
        if override is not None:
            commands.op_process_media(vault, path=stored["stored_path"], diarize=override)
        old_hash = content_hash((vault / stored["page"]).read_text())
        [corrected] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Corrected recording",
            correction={"supersedes": stored["ref"], "expected_hash": old_hash, "reason": "Correct the title."},
        )["files"]

    assert corrected["outcome"] == "stored"
    assert (vault / corrected["stored_path"]).read_bytes() == data
    assert preserve.diarize_pin((vault / corrected["page"]).read_text()) is (override is True)


def test_source_title_correction_keeps_a_declaration_of_tracks_that_cannot_be_read(upload_env, source_schema):
    from evermatter import commands, preserve
    from evermatter.vault import content_hash

    vault, who, *_ = upload_env
    data = b"source audio bytes"
    ticket = _prepare(upload_env, data, lane="source")
    uploaded = _post(upload_env, ticket, data, filename="recording.wav", lane="source")
    assert uploaded.status_code == 201, uploaded.text
    with principal.request_scope(who):
        [stored] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Recording", source_kind="session", files=[uploaded.json()["file"]],
        )["files"]
        page = vault / stored["page"]
        mistyped = 'speech_tracks: [{"name": "Host", "stream": "one"}]'
        page.write_text(page.read_text("utf-8").replace("---\n", f"---\n{mistyped}\n", 1), "utf-8")
        [corrected] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Corrected recording",
            correction={"supersedes": stored["ref"], "expected_hash": content_hash(page.read_text("utf-8")), "reason": "Correct the title."},
        )["files"]

    assert corrected["outcome"] == "stored"
    assert preserve.speech_tracks_pin((vault / corrected["page"]).read_text("utf-8")) == [{"name": "Host", "stream": "one"}]


def test_source_title_correction_keeps_the_pinned_language(upload_env, source_schema):
    from evermatter import commands, preserve
    from evermatter.vault import content_hash

    vault, who, *_ = upload_env
    data = b"source audio bytes"
    ticket = _prepare(upload_env, data, lane="source")
    uploaded = _post(upload_env, ticket, data, filename="recording.wav", lane="source")
    assert uploaded.status_code == 201, uploaded.text
    with principal.request_scope(who):
        [stored] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Recording", source_kind="session", files=[uploaded.json()["file"]],
        )["files"]
        page = vault / stored["page"]
        # The pin that a reprocess in a chosen language leaves on the page of its recording.
        page.write_text(page.read_text("utf-8").replace("---\n", "---\nasr_language_requested: et\n", 1), "utf-8")
        [corrected] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Corrected recording",
            correction={"supersedes": stored["ref"], "expected_hash": content_hash(page.read_text("utf-8")), "reason": "Correct the title."},
        )["files"]

    assert corrected["outcome"] == "stored"
    assert preserve.asr_language_pin((vault / corrected["page"]).read_text("utf-8")) == ("et", False)


@pytest.mark.parametrize("older_pin", [None, "de"])
def test_source_title_correction_keeps_the_language_of_a_queued_request(upload_env, source_schema, older_pin):
    from evermatter import commands, preserve
    from evermatter.vault import content_hash

    vault, who, *_ = upload_env
    data = b"source audio bytes"
    ticket = _prepare(upload_env, data, lane="source")
    uploaded = _post(upload_env, ticket, data, filename="recording.wav", lane="source")
    assert uploaded.status_code == 201, uploaded.text
    with principal.request_scope(who):
        [stored] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Recording", source_kind="session", files=[uploaded.json()["file"]],
        )["files"]
        page = vault / stored["page"]
        if older_pin is not None:
            page.write_text(page.read_text("utf-8").replace("---\n", f"---\nasr_language_requested: {older_pin}\n", 1), "utf-8")
        # The newer request, still queued when the Source is corrected.
        commands.op_process_media(vault, path=stored["stored_path"], language="et")
        [corrected] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Corrected recording",
            correction={"supersedes": stored["ref"], "expected_hash": content_hash(page.read_text("utf-8")), "reason": "Correct the title."},
        )["files"]

    assert corrected["outcome"] == "stored"
    assert preserve.asr_language_pin((vault / corrected["page"]).read_text("utf-8")) == ("et", False)


def test_non_speech_source_correction_does_not_depend_on_the_media_ledger(upload_env, source_schema):
    from evermatter import commands, media_jobs
    from evermatter.vault import content_hash

    vault, who, *_ = upload_env
    data = b"original binary bytes"
    ticket = _prepare(upload_env, data, lane="source")
    uploaded = _post(upload_env, ticket, data, filename="original.bin", lane="source")
    assert uploaded.status_code == 201, uploaded.text
    with principal.request_scope(who):
        [stored] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Original", source_kind="session",
            files=[uploaded.json()["file"]],
        )["files"]
        media_jobs.MediaJobStore(vault)
        media_jobs.job_store_path(vault).write_bytes(b"unreadable ledger")
        old_hash = content_hash((vault / stored["page"]).read_text())
        [corrected] = commands.op_capture_source(
            vault, source_schema=source_schema, title="Corrected original",
            correction={"supersedes": stored["ref"], "expected_hash": old_hash, "reason": "Correct the title."},
        )["files"]

    assert corrected["outcome"] == "stored"
    assert (vault / corrected["stored_path"]).read_bytes() == data


def test_revoked_expired_and_foreign_tickets_share_one_refusal(upload_env, monkeypatch):
    from evermatter import upload_handoff
    revoked = _prepare(upload_env)
    expired = _prepare(upload_env)
    asyncio.run(upload_env[2].revoke_bearer(upload_env[3], reason="test"))
    refused = _post(upload_env, revoked)
    assert refused.status_code == 401
    monkeypatch.setattr(upload_handoff, "_now", lambda: 10**12)
    timed_out = _post(upload_env, expired)
    foreign = _post(upload_env, {"token": upload_handoff.TOKEN_PREFIX + "0" * 64})
    assert refused.json() == timed_out.json() == foreign.json()


@pytest.mark.parametrize("fields", [{"lane": "evidence"}, {"hold": ""}])
def test_ticket_cannot_change_lane_or_commit_directly(upload_env, fields):
    response = _post(upload_env, _prepare(upload_env), **fields)
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_UPLOAD"


def test_hash_mismatch_publishes_no_held_bytes(upload_env):
    response = _post(upload_env, _prepare(upload_env), b"altered original")
    assert response.status_code == 400
    assert response.json()["code"] == "SOURCE_HASH_MISMATCH"
    store = held_uploads._store(upload_env[0])
    assert not list(store.glob("*.bin"))
    assert not list(store.glob("*.json"))


def test_a_sends_own_digest_cannot_override_the_bound_one(upload_env):
    """A ticket bound to digest A holds only A's bytes: sha256 of other bytes refuses, keeping nothing."""
    other = b"other original"
    descriptor = _prepare(upload_env)  # bound to sha256 of "exact original"
    response = _post(upload_env, descriptor, other, sha256=hashlib.sha256(other).hexdigest())
    assert response.status_code == 400
    assert response.json()["code"] == "SOURCE_HASH_MISMATCH"
    store = held_uploads._store(upload_env[0])
    assert not list(store.glob("*.bin"))
    assert not list(store.glob("*.json"))


def test_a_destination_tickets_bound_digest_refuses_other_bytes_with_their_sha256(upload_env):
    """The same rule on an evidence destination ticket: its own field loses to the bound digest."""
    other = b"other original"
    ticket = _destination_ticket(upload_env)
    response = _post(upload_env, ticket, other, lane="evidence",
                     sha256=hashlib.sha256(other).hexdigest())
    assert response.status_code == 400
    assert response.json()["code"] == "SOURCE_HASH_MISMATCH"
    store = held_uploads._store(upload_env[0])
    assert not list(store.glob("*.bin"))
    assert not list(store.glob("*.json"))


def _post_chunked(env, descriptor, data=b"exact original\n"):
    """POST the send as a stream: no Content-Length, as a Cloud gateway or a streaming proxy relays it."""
    boundary = "CHUNKEDBOUNDARY"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="lane"\r\n\r\nsource\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="hold"\r\n\r\n1\r\n'
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="original.txt"\r\n'
        f'Content-Type: application/octet-stream\r\n\r\n'
    ).encode()
    body = head + data + f'\r\n--{boundary}--\r\n'.encode()

    async def stream():
        yield body

    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={
                    "Authorization": "Bearer " + descriptor["token"],
                    "content-type": f"multipart/form-data; boundary={boundary}",
                }, content=stream(),
            )
    return asyncio.run(send())


def test_a_stream_with_no_content_length_is_admitted_and_capped(upload_env):
    # The cap is enforced while the body streams: an over-cap stream is refused, keeps nothing, and the same
    # ticket still sends a file within its cap.
    descriptor = _prepare(upload_env, b"ok", max_bytes=4)
    response = _post_chunked(upload_env, descriptor, b"more than the cap allows")
    assert response.status_code == 413
    again = _post_chunked(upload_env, descriptor, b"ok")
    assert again.status_code == 201, again.text


def test_a_value_error_after_the_file_was_held_is_never_a_size_refusal(upload_env, monkeypatch):
    """A failure during the hold is unknown, not the 413 a pre-body refusal answers."""
    from exomem import held_uploads

    def broken(*args, **kwargs):
        raise ValueError("a post-hold failure")
    monkeypatch.setattr(held_uploads, "hold", broken)

    descriptor = _prepare(upload_env)

    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1], raise_app_exceptions=False),
            base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": "Bearer " + descriptor["token"]},
                files={"file": ("original.txt", b"exact original\n", "text/plain")},
                data={"hold": "1", "lane": "source"},
            )
    response = asyncio.run(send())
    assert response.status_code == 500
    # The break may have come after bytes were held, so the ticket is not restored for a resend.
    spent = _post(upload_env, descriptor)
    assert spent.status_code == 401
    assert spent.json()["code"] == "UPLOAD_HANDOFF_UNAVAILABLE"


def test_ticket_consumption_must_be_durable_before_the_body_is_accepted(upload_env, monkeypatch):
    """A crash can replay an unflushed ticket and recreate a cancelled upload's identity."""
    from evermatter import private_state

    # A declared size admits the chunked send to the claim, which the durable spend then refuses.
    descriptor = _prepare(upload_env, size_bytes=15, filename="original.txt")
    body_read = False

    def unavailable_directory(_store):
        raise OSError("directory durability unavailable")

    monkeypatch.setattr(private_state, "sync_directory", unavailable_directory)

    async def send():
        async def chunks():
            nonlocal body_read
            body_read = True
            yield b"an upload body that must never be accepted"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": "Bearer " + descriptor["token"],
                    "Content-Type": "multipart/form-data; boundary=unread"}, content=chunks(),
            )

    assert asyncio.run(send()).status_code == 401
    assert body_read is False
    assert asyncio.run(send()).status_code == 401
    assert body_read is False


def test_cancelling_a_restored_hold_releases_only_its_session_quota(upload_env):
    """A failed preservation's hold can fill the cap until its verified session cancels it."""
    vault, who, *_ = upload_env
    data = b"original"
    response = _post(upload_env, _prepare(upload_env, data, max_bytes=len(data)), data)
    assert response.status_code == 201
    reference = response.json()["file"]["download_url"]
    foreign = replace(who, origin_session=replace(who.origin_session, session_id="other"))
    with principal.request_scope(foreign):
        with pytest.raises(held_uploads.HeldUploadError) as denied:
            held_uploads._cancel(vault, reference)
        with pytest.raises(held_uploads.HeldUploadError) as missing:
            held_uploads._cancel(vault, held_uploads.HELD_SCHEME + "x" * 43)
        assert (denied.value.code, denied.value.reason) == (missing.value.code, missing.value.reason)
    with principal.request_scope(who):
        claimed = held_uploads.redeem(vault, reference, lane="source")
        with pytest.raises(held_uploads.HeldUploadError, match="no redeemable"):
            held_uploads._cancel(vault, reference)
        assert held_uploads.restore(vault, claimed)
        with pytest.raises(held_uploads.HeldUploadError, match="bytes in all"):
            held_uploads.hold(vault, BytesIO(data), lane="source", filename="next.txt",
                              content_type="text/plain", max_bytes=len(data))
        assert held_uploads._cancel(vault, reference) == len(data)
        with pytest.raises(held_uploads.HeldUploadError, match="no redeemable"):
            held_uploads.redeem(vault, reference, lane="source")
        with pytest.raises(held_uploads.HeldUploadError, match="no redeemable"):
            held_uploads._cancel(vault, reference)
    assert _post(upload_env, _prepare(upload_env, data, max_bytes=len(data)), data).status_code == 201


def test_failed_cancellation_keeps_payload_ownership_and_quota_beyond_expiry(upload_env, monkeypatch):
    """Expiry must not discard the only cleanup record after payload removal fails."""
    from pathlib import Path

    vault, who, *_ = upload_env
    data = b"original"
    held = _post(upload_env, _prepare(upload_env, data, max_bytes=len(data)), data).json()
    reference = held["file"]["download_url"]
    store = held_uploads._store(vault)
    payload, = store.glob("*.bin")
    original_unlink = Path.unlink

    def blocked_payload(path, *args, **kwargs):
        if path == payload:
            raise OSError("payload removal unavailable")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", blocked_payload)
    with principal.request_scope(who):
        with pytest.raises(held_uploads.HeldUploadError) as failed:
            held_uploads._cancel(vault, reference)
        assert failed.value.code == "HELD_UPLOAD_CANCELLATION_INCOMPLETE"
        marker, = store.glob("*.cancelling.json")
        expires = json.loads(marker.read_text())["expires"]
        monkeypatch.setattr(held_uploads, "_now", lambda: expires + 1)
        held_uploads._sweep(store, expires + 1)
        assert marker.exists() and payload.read_bytes() == data
        with pytest.raises(held_uploads.HeldUploadError, match="no redeemable"):
            held_uploads.hold(vault, BytesIO(b"replacement"), lane="source", filename="next.txt",
                              content_type="text/plain", max_bytes=32,
                              secret=reference[len(held_uploads.HELD_SCHEME):])
        assert marker.exists() and payload.read_bytes() == data
        with pytest.raises(held_uploads.HeldUploadError, match="bytes in all"):
            held_uploads.hold(vault, BytesIO(data), lane="source", filename="next.txt",
                              content_type="text/plain", max_bytes=len(data))
        monkeypatch.setattr(Path, "unlink", original_unlink)
        assert held_uploads._cancel(vault, reference) == len(data)
        assert not marker.exists() and not payload.exists()


def test_unconfirmed_cancellation_rename_leaves_payload_for_retry(upload_env, monkeypatch):
    """A failed directory flush must not delete bytes whose cleanup ownership could disappear."""
    from evermatter import private_state

    vault, who, *_ = upload_env
    held = _post(upload_env, _prepare(upload_env)).json()
    reference = held["file"]["download_url"]
    store = held_uploads._store(vault)
    payload, = store.glob("*.bin")
    original_sync = private_state.sync_directory

    def blocked_directory(_store):
        raise OSError("directory durability unavailable")

    monkeypatch.setattr(private_state, "sync_directory", blocked_directory)
    with principal.request_scope(who):
        with pytest.raises(held_uploads.HeldUploadError) as failed:
            held_uploads._cancel(vault, reference)
        assert failed.value.code == "HELD_UPLOAD_CANCELLATION_INCOMPLETE"
        assert payload.read_bytes() == b"exact original\n"
        assert len(list(store.glob("*.cancelling.json"))) == 1
        monkeypatch.setattr(private_state, "sync_directory", original_sync)
        assert held_uploads._cancel(vault, reference) == held["size"]


def test_cancellation_retries_after_payload_is_gone_but_marker_removal_fails(upload_env, monkeypatch):
    """A partial cleanup must retain its quota owner and finish without reading the missing payload."""
    from pathlib import Path

    vault, who, *_ = upload_env
    held = _post(upload_env, _prepare(upload_env)).json()
    reference = held["file"]["download_url"]
    store = held_uploads._store(vault)
    original_unlink = Path.unlink

    def blocked_marker(path, *args, **kwargs):
        if path.name.endswith(".cancelling.json"):
            raise OSError("cleanup record removal unavailable")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", blocked_marker)
    with principal.request_scope(who):
        with pytest.raises(held_uploads.HeldUploadError) as failed:
            held_uploads._cancel(vault, reference)
        assert failed.value.code == "HELD_UPLOAD_CANCELLATION_INCOMPLETE"
        assert not list(store.glob("*.bin"))
        assert len(list(store.glob("*.cancelling.json"))) == 1
        monkeypatch.setattr(Path, "unlink", original_unlink)
        assert held_uploads._cancel(vault, reference) == held["size"]


def test_cancellation_returns_busy_without_consuming_a_hold(upload_env):
    """A competing claim must not leave cancellation waiting behind upload work."""
    from filelock import FileLock

    vault, who, *_ = upload_env
    held = _post(upload_env, _prepare(upload_env)).json()
    reference = held["file"]["download_url"]
    with principal.request_scope(who):
        with FileLock(held_uploads._store(vault) / ".lock"):
            with pytest.raises(held_uploads.HeldUploadError) as busy:
                held_uploads._cancel(vault, reference)
            assert busy.value.code == "HELD_UPLOAD_BUSY"
        assert held_uploads._cancel(vault, reference) == held["size"]


def test_chunked_body_is_bounded_before_multipart_spooling(upload_env):
    descriptor = _prepare(upload_env, max_bytes=16, size_bytes=16, filename="large.bin")
    async def send():
        delivered = 0
        async def chunks():
            nonlocal delivered
            yield b'--bounded\r\nContent-Disposition: form-data; name="file"; filename="large.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'
            for _ in range(8):
                delivered += 1
                yield b"x" * (256 * 1024)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            response = await client.post(
                "/upload", headers={"Authorization": "Bearer " + descriptor["token"],
                    "Content-Type": "multipart/form-data; boundary=bounded"}, content=chunks(),
            )
        assert response.status_code == 413
        assert delivered < 8
    asyncio.run(send())


@pytest.mark.parametrize("unsafe", ["../outside.bin", "alias/original.bin", "leaf.bin"])
def test_cli_rejects_traversal_and_symlinks_before_sending(upload_env, tmp_path, unsafe):
    original = b"exact original\n"
    source = tmp_path / "original.bin"
    source.write_bytes(original)
    try:
        if unsafe == "alias/original.bin":
            (tmp_path / "alias").symlink_to(tmp_path, target_is_directory=True)
        elif unsafe == "leaf.bin":
            (tmp_path / "leaf.bin").symlink_to(source)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("the host does not grant symlink creation")
        raise
    descriptor = tmp_path / "handoff.json"
    descriptor.write_text(json.dumps(_prepare(upload_env, original)))
    def never_send(request):
        pytest.fail("unsafe file reached network")
    assert _attach_main(
        ["--handoff-file", str(descriptor), "--root", str(tmp_path), unsafe],
        transport=httpx.MockTransport(never_send),
    ) == 2


def test_cli_refuses_changed_bytes_before_upload(upload_env, tmp_path):
    descriptor = tmp_path / "handoff.json"
    descriptor.write_text(json.dumps(_prepare(upload_env)))
    source = tmp_path / "original.bin"
    source.write_bytes(b"changed")
    def never_send(request):
        pytest.fail("hash mismatch reached network")
    assert _attach_main(
        ["--handoff-file", str(descriptor), "--root", str(tmp_path), str(source)],
        transport=httpx.MockTransport(never_send),
    ) == 2


def test_cli_checks_the_server_receipt_before_returning_a_handle(upload_env, tmp_path, capsys):
    source = tmp_path / "original.bin"
    source.write_bytes(b"exact original\n")
    descriptor = tmp_path / "handoff.json"
    descriptor.write_text(json.dumps(_prepare(upload_env)))
    def changed_receipt(request):
        return httpx.Response(201, json={"state": "held", "size": 0, "hash": "0" * 64,
            "file": {"download_url": "evermatter-held:wrong"}})
    assert _attach_main(
        ["--handoff-file", str(descriptor), "--root", str(tmp_path), str(source)],
        transport=httpx.MockTransport(changed_receipt),
    ) == 1
    assert capsys.readouterr().out == ""


def test_unverified_owner_cannot_issue_a_ticket(upload_env):
    from evermatter import upload_handoff
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        # A call that is bound to no save names both tools' inline arguments, and never asks for another connection.
        with pytest.raises(ValueError, match=(
                "UPLOAD_HANDOFF_UNAVAILABLE: this connection cannot take a file by its path.*"
                "save_source `content`.*save_evidence `text` and `name`")):
            upload_handoff.prepare_upload(upload_env[0], lane="source", expected_sha256="0" * 64)


@pytest.mark.parametrize("endpoint", [
    "http://capture.example/upload", "https://capture.example/other",
    "https://user:secret@capture.example/upload", "https://capture.example/upload?token=x",
    "https://capture.example/upload#fragment", "http://localhost/upload",
    "https://capture.example/upload?", "https://capture.example/upload#",
])
def test_cli_refuses_handoffs_that_could_send_credentials_elsewhere(upload_env, tmp_path, endpoint):
    source = tmp_path / "original.bin"
    source.write_bytes(b"exact original\n")
    handoff = _prepare(upload_env)
    handoff["upload_url"] = endpoint
    descriptor = tmp_path / "handoff.json"
    descriptor.write_text(json.dumps(handoff))
    def never_send(request):
        pytest.fail("unsafe endpoint reached network")
    assert _attach_main(
        ["--handoff-file", str(descriptor), "--root", str(tmp_path), str(source)],
        transport=httpx.MockTransport(never_send),
    ) == 2


def test_cli_does_not_follow_redirects_with_the_upload_ticket(upload_env, tmp_path):
    source = tmp_path / "original.bin"
    source.write_bytes(b"exact original\n")
    descriptor = tmp_path / "handoff.json"
    descriptor.write_text(json.dumps(_prepare(upload_env)))
    calls = []
    def redirect(request):
        calls.append(str(request.url))
        return httpx.Response(307, headers={"location": "https://elsewhere.example/upload"})
    assert _attach_main(
        ["--handoff-file", str(descriptor), "--root", str(tmp_path), str(source)],
        transport=httpx.MockTransport(redirect),
    ) == 1
    assert calls == ["https://capture.example/upload"]


def test_file_size_cannot_exceed_the_ticket_limit(upload_env):
    response = _post(upload_env, _prepare(upload_env, max_bytes=4))
    assert response.status_code == 413
    assert response.json()["code"] == "TOO_LARGE"
    assert not list(held_uploads._store(upload_env[0]).glob("*.bin"))


def test_ticket_cannot_cross_deployments(upload_env, monkeypatch):
    from evermatter import upload_handoff
    ticket = _prepare(upload_env)
    monkeypatch.setattr(upload_handoff.artifact_recovery, "deployment", lambda _: "another-deployment")
    response = _post(upload_env, ticket)
    assert response.status_code == 401
    assert response.json()["reason"] == upload_handoff.REFUSED_CLAIM_REASON


def test_only_one_concurrent_request_can_claim_a_ticket(upload_env):
    descriptor = _prepare(upload_env)
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            async def post():
                return await client.post(
                    "/upload", headers={"Authorization": "Bearer " + descriptor["token"]},
                    files={"file": ("original.txt", b"exact original\n", "text/plain")},
                    data={"hold": "1", "lane": "source"},
                )
            responses = await asyncio.gather(post(), post())
            assert sorted(response.status_code for response in responses) == [201, 401]
    asyncio.run(send())


def test_a_worker_whose_launcher_declared_nothing_cannot_activate_cancellation(upload_env, monkeypatch):
    """A new worker under an old launcher must keep held bytes redeemable."""
    from evermatter import artifact_lifecycle, state_migration

    vault, who, *_ = upload_env
    held = _post(upload_env, _prepare(upload_env)).json()
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    artifact_lifecycle.claim_launcher_support(None)  # an old launcher passes no lifecycle argument
    with principal.request_scope(who):
        with pytest.raises(held_uploads.HeldUploadError) as refused:
            held_uploads.cancel(vault, held["file"]["download_url"])
        assert refused.value.code == "HELD_UPLOAD_LIFECYCLE_REQUIRED"
        claimed = held_uploads.redeem(vault, held["file"]["download_url"], lane="source")
        assert claimed.path.read_bytes() == b"exact original\n"
        assert held_uploads.restore(vault, claimed)
    assert not list(held_uploads._store(vault).glob("*.cancelling.json"))
    assert state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID not in state_migration.recorded_descriptor_ids(vault)


def test_a_newer_launchers_unknown_lifecycle_formats_do_not_stop_this_worker(monkeypatch):
    """A later launcher declares formats this release never wrote; a downgrade must still start."""
    from evermatter import artifact_lifecycle, state_migration

    cancellation = state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset())
    artifact_lifecycle.claim_launcher_support([cancellation, "a-later-format-v1"])
    assert artifact_lifecycle.supports(cancellation)
    assert not artifact_lifecycle.supports("a-later-format-v1")


def test_unknown_and_foreign_handles_never_record_the_cancellation_format(upload_env, monkeypatch):
    """Only proven ownership may add a step to every later downgrade."""
    from evermatter import artifact_lifecycle, state_migration

    vault, who, *_ = upload_env
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    monkeypatch.setattr(artifact_lifecycle, "_activated", set())
    with principal.request_scope(who):
        with pytest.raises(held_uploads.HeldUploadError) as unknown:
            held_uploads.cancel(vault, held_uploads.HELD_SCHEME + "x" * 43)
    assert unknown.value.code == "HELD_UPLOAD_UNAVAILABLE"
    assert state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID not in (
        state_migration.recorded_descriptor_ids(vault) or ()
    )


def test_a_url_in_a_cancellation_batch_names_the_handle_and_cancels_nothing(upload_env, monkeypatch):
    """An agent that passes the attachment URL learns what to send instead; its real hold survives."""
    from evermatter import artifact_lifecycle, commands, state_migration

    vault, who, *_ = upload_env
    held = _post(upload_env, _prepare(upload_env)).json()
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    monkeypatch.setattr(artifact_lifecycle, "_activated", set())
    with principal.request_scope(who):
        with pytest.raises(ValueError, match=r"uploads\[1\].*evermatter-held:"):
            commands.op_transfer_artifact(
                vault, operation="cancel",
                uploads=[held["file"]["download_url"], "https://files.example/report.pdf"],
            )
        claimed = held_uploads.redeem(vault, held["file"]["download_url"], lane="source")
        assert held_uploads.restore(vault, claimed)
    assert state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID not in (
        state_migration.recorded_descriptor_ids(vault) or ()
    )


def test_a_read_only_cloud_cell_refuses_cancellation_before_deleting_bytes(upload_env, monkeypatch):
    """Read-only mode refuses every mutation, including writes outside canonical writer custody."""
    from evermatter import artifact_lifecycle, commands, writer_lease
    from evermatter.cli_ops import OpError

    vault, who, *_ = upload_env
    held = _post(upload_env, _prepare(upload_env)).json()
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    monkeypatch.setattr(artifact_lifecycle, "_activated", set())
    monkeypatch.setenv("EVERMATTER_CLOUD_READ_ONLY", "1")
    command = next(c for c in commands.PRODUCT_COMMANDS if c.name == "transfer_artifact")
    with principal.request_scope(who):
        with pytest.raises(OpError) as refused:
            writer_lease.invoke_command(command, vault, operation="cancel", uploads=[held["file"]["download_url"]])
        assert refused.value.code == "VAULT_READ_ONLY"
        claimed = held_uploads.redeem(vault, held["file"]["download_url"], lane="source")
        assert claimed.path.read_bytes() == b"exact original\n"
        assert held_uploads.restore(vault, claimed)


@pytest.mark.parametrize("managed_worker", [False, True])
def test_only_a_standalone_server_is_its_own_cancellation_launcher(monkeypatch, tmp_path, managed_worker):
    """Cloud cells and foreground servers can cancel; a managed worker still needs its launcher's claim."""
    from evermatter import (
        artifact_lifecycle,
        cuda_containment,
        logging_config,
        server,
        state_migration,
    )

    class Started(Exception):
        pass

    def stop(*args, **kwargs):
        raise Started

    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset())
    monkeypatch.setattr(cuda_containment, "hide_in_process", lambda: None)
    monkeypatch.setattr(logging_config, "configure_logging", stop)
    with pytest.raises(Started):
        server.run(transport="streamable-http", worker_socket=tmp_path / "worker.sock" if managed_worker else None)
    cancellation = state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID
    assert artifact_lifecycle.supports(cancellation) is not managed_worker


def test_cancellation_activation_flushes_consumed_tickets_before_enrollment(upload_env, monkeypatch):
    """A failed activation barrier must leave the upload and its previous format intact."""
    from evermatter import artifact_lifecycle, private_state, state_migration, upload_handoff

    vault, who, *_ = upload_env
    held = _post(upload_env, _prepare(upload_env)).json()
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    monkeypatch.setattr(artifact_lifecycle, "_activated", set())
    original_sync = private_state.sync_directory
    tickets = private_state.store(vault, upload_handoff.STORE_DIRNAME)

    def unavailable_barrier(directory):
        if directory == tickets:
            raise OSError("ticket consumption is not durable")
        return original_sync(directory)

    monkeypatch.setattr(private_state, "sync_directory", unavailable_barrier)
    with principal.request_scope(who):
        with pytest.raises(held_uploads.HeldUploadError) as failed:
            held_uploads.cancel(vault, held["file"]["download_url"])
        assert failed.value.code == "HELD_UPLOAD_CANCELLATION_INCOMPLETE"
        assert state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID not in state_migration.recorded_descriptor_ids(vault)
        claimed = held_uploads.redeem(vault, held["file"]["download_url"], lane="source")
        assert held_uploads.restore(vault, claimed)
        monkeypatch.setattr(private_state, "sync_directory", original_sync)
        assert held_uploads.cancel(vault, held["file"]["download_url"]) == held["size"]
    assert state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID in state_migration.recorded_descriptor_ids(vault)


def test_offline_cancellation_cleanup_can_resume_without_retiring_other_formats(upload_env, monkeypatch, capsys):
    """An interrupted downgrade must keep its cleanup requirement and every other recorded format."""
    import time
    from pathlib import Path

    from evermatter import artifact_lifecycle, state_migration

    vault, who, *_ = upload_env
    held = _post(upload_env, _prepare(upload_env)).json()
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    monkeypatch.setattr(artifact_lifecycle, "_activated", set())
    state_migration.record_collections_sqlite_only(vault, authority_check=lambda: True)
    original_unlink = Path.unlink

    def blocked_payload(path, *args, **kwargs):
        if path.parent.name == held_uploads.STORE_DIRNAME and path.suffix == ".bin":
            raise OSError("payload removal unavailable")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", blocked_payload)
    with principal.request_scope(who):
        with pytest.raises(held_uploads.HeldUploadError):
            held_uploads.cancel(vault, held["file"]["download_url"])
    authority = state_migration.assert_offline_migration_authority(source="owned stopped test service")
    with pytest.raises(OSError, match="payload removal"):
        artifact_lifecycle.cleanup_cancellations(vault, authority=authority, deadline=time.monotonic()+10)
    required = state_migration.recorded_descriptor_ids(vault)
    assert state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID in required
    assert state_migration.COLLECTIONS_SQLITE_ONLY_COMPATIBILITY_ID in required
    monkeypatch.setattr(Path, "unlink", original_unlink)
    from evermatter.__main__ import _simple_maintain_main

    assert _simple_maintain_main([
        "--vault", str(vault), "--migrate-state", "--offline",
        "--cleanup-held-upload-cancellations", "--deadline-monotonic", str(time.monotonic()+10), "--json",
    ]) == 0
    assert json.loads(capsys.readouterr().out) == {"success": True, "data": {"completed": 1}}
    required = state_migration.recorded_descriptor_ids(vault)
    assert state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID not in required
    assert state_migration.COLLECTIONS_SQLITE_ONLY_COMPATIBILITY_ID in required
    assert not list(held_uploads._store(vault).glob("*.bin"))
    assert not list(held_uploads._store(vault).glob("*.cancelling.json"))


def test_an_operator_can_finish_cancellations_without_a_launcher_deadline(upload_env, monkeypatch, capsys):
    """A standalone or Cloud downgrade needs the cleanup command a person can type."""
    from evermatter import artifact_lifecycle, state_migration
    from evermatter.__main__ import _simple_maintain_main

    vault, who, *_ = upload_env
    held = _post(upload_env, _prepare(upload_env)).json()
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    monkeypatch.setattr(artifact_lifecycle, "_activated", set())
    with principal.request_scope(who):
        assert held_uploads.cancel(vault, held["file"]["download_url"]) == held["size"]
    assert state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID in state_migration.recorded_descriptor_ids(vault)
    assert _simple_maintain_main([
        "--vault", str(vault), "--migrate-state", "--offline", "--cleanup-held-upload-cancellations", "--json",
    ]) == 0
    assert json.loads(capsys.readouterr().out) == {"success": True, "data": {"completed": 0}}
    assert state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID not in state_migration.recorded_descriptor_ids(vault)


@pytest.mark.parametrize("tool, arguments, held", [
    ("save_source", {"title": "Trip photo", "source_kind": "image"}, None),
    ("save_evidence", {"scope": "Trip", "category": "Photos"}, None),
    ("upload_files", {"lane": "evidence", "scope": "Trip", "category": "Photos"}, False),
    ("upload_files", {"lane": "source"}, True),
])
def test_the_described_upload_request_is_the_one_that_each_ticket_takes(
        upload_env, tmp_path, monkeypatch, tool, arguments, held):
    """Defect: the reply sent such a client to the skill's upload block, so its picture was never kept."""
    from fastmcp import Client

    from evermatter import server
    _, who, *_, receiver = upload_env
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: who)
    picture = tmp_path / "harbour.jpg"
    picture.write_bytes(b"\xff\xd8\xff\xe0 invented picture")
    digest = hashlib.sha256(picture.read_bytes()).hexdigest()
    after_upload_files = held is not None
    arguments = {**arguments, **({"expected_sha256": digest} if after_upload_files else {"upload": {"path": str(picture)}})}

    async def run():
        async with Client(server.build_server(require_auth=False)) as client:
            reply = (await client.call_tool(tool, arguments)).structured_content
            assert "next" in reply, reply
            [send] = [step for step in reply["next"] if step["step"] == "send"]
            topic = re.search(r"read_instructions\(topic='([^']+)'\)", send["text"]).group(1)
            described = (await client.call_tool("read_instructions", {"topic": topic})).structured_content["request"]
            assert described["method"] == "POST" and list(described["headers"]) == ["Authorization"]
            values = {"lane": arguments.get("lane"), "hold": "1"}
            fields = {name: values[name] for name in described["fields"] if name in values} if after_upload_files else {}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver)) as http:
                return await http.post(
                    reply["send"]["url"], headers={"Authorization": "Bearer " + reply["send"]["ticket"]},
                    data=fields, files={"file": (picture.name, picture.read_bytes(), "image/jpeg")})

    sent = asyncio.run(run())
    answer = sent.json()
    assert sent.status_code == 201, sent.text
    if held is None:
        assert "saved" in answer["outcome"].lower() and "not" not in answer["outcome"].lower(), answer
    else:
        assert bool(answer.get("file")) is held and bool(answer.get("stored_path")) is not held, answer


def test_what_the_upload_description_says_of_an_answer_is_true(upload_env):
    """Defect: it sent an agent to `reason`, so a used ticket whose file was saved read as a failure."""
    from evermatter import upload_handoff

    answers = upload_handoff.send_request_help()["answer"]
    data = b"tide table\n"
    saving = _prepare(upload_env, data, lane="evidence", destination={"scope": "harbour", "category": "tables"})
    first = _post(upload_env, saving, data, filename="tides.txt", lane="evidence")
    assert first.status_code == 201 and first.json()["stored_path"], first.text
    again = _post(upload_env, saving, data, filename="tides.txt", lane="evidence")
    assert again.status_code == 401 and "may have been saved" in again.json()["outcome"], again.text
    assert "already used" in answers["unclear"] and "uploads.status" in answers["unclear"]

    # A form header written by hand has no boundary. The file is small, and the ticket still works.
    held = _prepare(upload_env)

    async def without_boundary():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example") as http:
            return await http.post("/upload", content=b"exact original\n", headers={
                "Authorization": "Bearer " + held["token"], "Content-Type": "multipart/form-data"})

    broken = asyncio.run(without_boundary())
    assert broken.status_code == 413 and broken.json()["code"] == "TOO_LARGE" and broken.json()["outcome"], broken.text
    assert "TOO_LARGE" in answers["too_large"] and "boundary" in answers["too_large"]
    sent = _post(upload_env, held)
    assert sent.status_code == 201 and sent.json()["file"], sent.text


def test_an_upload_that_one_request_cannot_take_does_not_name_the_described_request(upload_env):
    from evermatter import upload_handoff, upload_sessions

    large = _prepare(upload_env, size_bytes=upload_sessions.ticket_request_max_bytes() + 1)
    assert large["resumable"] and upload_handoff.SEND_TOPIC not in json.dumps(large)
    assert upload_handoff.SEND_TOPIC not in json.dumps(_prepare(upload_env, lane="import"))
    assert upload_handoff.SEND_TOPIC in json.dumps(_prepare(upload_env))
    # A send that someone refused never goes out by this description either.
    assert "stays refused" in upload_handoff.send_request_help()["if_the_client_or_person_refuses"]


def test_the_described_status_read_is_one_that_the_app_has(monkeypatch):
    """Defect: after a lost answer the text sent an app without the general reads to one of them."""
    from evermatter import capabilities, upload_handoff

    assert "inspect_memory" in upload_handoff.send_request_help()["answer"]["unclear"]
    monkeypatch.setattr(capabilities, "has_doors", lambda: False)
    unclear = upload_handoff.send_request_help()["answer"]["unclear"]
    assert "check_progress of `upload`" in unclear and "inspect_memory" not in unclear


def test_an_app_whose_request_reaches_nothing_is_led_to_the_next_step():
    """Defect: after a refused connection an assistant stopped, and the person got no way to send the file."""
    from evermatter import upload_handoff

    assert "next step" in upload_handoff.send_request_help()["answer"]["no_connection"]


def test_a_source_reply_names_the_send_that_holds_the_file(upload_env, tmp_path, monkeypatch):
    # An agent that ran a send without the ticket's form fields got a 400 and lost the ticket.
    from fastmcp import Client

    from evermatter import server
    _, who, *_, receiver = upload_env
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: who)
    original = tmp_path / "original.txt"
    original.write_bytes(b"exact original\n")
    digest = hashlib.sha256(original.read_bytes()).hexdigest()

    async def run():
        async with Client(server.build_server(require_auth=False)) as client:
            reply = (await client.call_tool(
                "upload_files", {"lane": "source", "expected_sha256": digest})).structured_content
            attachments, send, without_block, save = reply["next"]
            assert "files" in attachments["text"] and "save_source" in attachments["text"]
            # An app that can send neither with the skill nor by itself still gets a text file in, as `content`.
            assert "neither the skill nor" in without_block["text"]
            assert "`content` of save_source" in without_block["text"]
            url, request = send_request(reply["send"], original, lane=reply["lane"])
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=receiver)) as http:
                sent = await http.post(url, **request)
            assert sent.status_code == 201, sent.text
            # The save step names a tool that this surface lists.
            saved = await client.call_tool(save["tool"], {
                "title": "Exact original", "source_kind": "session", "files": [sent.json()["file"]]})
            return saved.structured_content

    [receipt] = asyncio.run(run())["files"]
    assert receipt["outcome"] == "stored" and receipt["hash"] == digest


def test_a_refused_send_that_kept_nothing_leaves_the_ticket_usable(upload_env):
    # Catches a ticket spent by a malformed form: the agent would need a new upload for a one-field slip.
    from evermatter import upload_handoff
    descriptor = _prepare(upload_env)
    refused = _post(upload_env, descriptor, lane="")
    assert refused.status_code == 400
    assert "lane=source" in refused.json()["reason"]
    assert upload_handoff.RETRY_REMEDY in refused.json()["reason"]
    retried = _post(upload_env, descriptor)
    assert retried.status_code == 201
    assert _post(upload_env, descriptor).status_code == 401


def test_a_ticket_allows_five_sends_that_keep_nothing(upload_env):
    # Catches a refused send that never spends the ticket: a loop on one ticket would never stop.
    from evermatter import upload_handoff
    descriptor = _prepare(upload_env)
    reasons = [_post(upload_env, descriptor, lane="").json()["reason"] for _ in range(upload_handoff.MAX_SENDS)]
    assert all(upload_handoff.RETRY_REMEDY in reason for reason in reasons[:-1])
    assert upload_handoff.SPENT_REMEDY in reasons[-1]
    assert _post(upload_env, descriptor).status_code == 401


def test_import_id_survives_a_new_hosted_upload_and_stays_scoped_to_the_importer(
    upload_env, monkeypatch,
):
    from fastmcp import Client

    from evermatter import server

    vault, who, authority, _, _ = upload_env
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: active)
    original = b"[0:09] Gate opened.\r\n[0:14] Gate shut.\r\n"
    first_bytes = hashlib.sha256(original).hexdigest()
    active = who
    app = server.build_server(require_auth=False)

    def caller(client_id):
        _, record = asyncio.run(authority.issue(
            client_id=client_id, scopes=["mcp"],
            identity=auth_sessions.SessionIdentity(github_user_id=42, github_login="example"),
        ))
        return replace(
            who, client_binding=principal.ClientBinding(authority.issuer, record.client_id),
            origin_session=principal.OriginSessionBinding(record.session_id, record.generation, record.audience),
        )

    def capture(data, import_identity="meeting-42"):
        descriptor = _prepare(
            (vault, active, *upload_env[2:]), data, import_identity=import_identity,
        )
        sent = _post(upload_env, descriptor, data)
        assert sent.status_code == 201, sent.text

        async def invoke():
            async with Client(app) as client:
                return (await client.call_tool("save_source", {
                    "title": "Gate log", "source_kind": "session", "files": [sent.json()["file"]],
                    "detail": "full",
                })).structured_content

        result = asyncio.run(invoke())
        [receipt] = result["files"]
        return receipt

    first = capture(original)
    assert first["hash"] == first_bytes
    assert first["outcome"] == "stored"
    active = caller("agent")
    repeated = capture(original)
    assert repeated["ref"] == first["ref"] and repeated["hash"] == first_bytes
    assert repeated["state"] == "already_stored"
    conflict = capture(b"different file\r\n")
    assert conflict["code"] == "IMPORT_IDENTITY_CONFLICT"
    from evermatter import lexstore

    lexstore.get_store(vault).rebuild_atomic()
    reused = capture(original, import_identity="same-meeting-in-a-second-feed")
    assert reused["ref"] == first["ref"] and reused["state"] == "already_stored"
    replayed_reuse = capture(original, import_identity="same-meeting-in-a-second-feed")
    assert replayed_reuse["ref"] == first["ref"] and replayed_reuse["state"] == "already_stored"
    active = caller("different-agent")
    second = capture(b"different file\r\n")
    assert second["outcome"] == "stored" and second["ref"] != first["ref"]

    from evermatter import source_custody

    # This duplicate has a managed erasure obligation. A new import ID must
    # leave no durable pointer to it, while a different file can bind that ID.
    original_read_manifest = source_custody.read_manifest
    monkeypatch.setattr(
        source_custody, "read_manifest",
        lambda root, ref: (object(), None) if ref == first["ref"] else original_read_manifest(root, ref),
    )
    lexstore.get_store(vault).rebuild_atomic()
    retirement_bound = capture(original, import_identity="retirement-check")
    assert retirement_bound["code"] == "IMPORT_RECEIPT_UNAVAILABLE"
    available = capture(b"another file\r\n", import_identity="retirement-check")
    assert available["outcome"] == "stored"


def test_import_id_refuses_a_container_with_a_normalized_extension(upload_env, source_schema):
    from test_document_containers import container_bytes

    from evermatter import commands

    vault, who, *_ = upload_env
    data = container_bytes([("note.txt", b"Original document.")])
    handoff = _prepare(upload_env, data, import_identity="example-container")
    uploaded = _post(upload_env, handoff, data, filename="record.asi?ce")
    assert uploaded.status_code == 201, uploaded.text

    with principal.request_scope(who):
        result = commands.op_capture_source(
            vault, source_schema=source_schema, title="Example container", source_kind="session",
            files=[uploaded.json()["file"]],
        )

    assert result["files"][0]["code"] == "IMPORT_IDENTITY_COMPOUND_SOURCE"
    assert result["summary"] == {"stored": 0, "failed": 1}


def test_import_retry_completes_the_original_after_source_publication_stops(
    upload_env, source_schema, monkeypatch,
):
    from evermatter import commands
    from evermatter import vault as vault_module

    vault, who, *_ = upload_env
    original = b"Record bytes\x00\xff"
    source_paths = []

    class Interrupted(BaseException):
        pass

    def stop_at_source(path):
        if path.name.endswith(".txt.md") and path.is_relative_to(vault) and (
            vault_module.in_append_only_tree(path.relative_to(vault).as_posix()) == "Sources"
        ):
            source_paths.append(path)
            raise Interrupted()

    def invoke():
        handoff = _prepare(upload_env, original, import_identity="repeatable-file")
        uploaded = _post(upload_env, handoff, original)
        assert uploaded.status_code == 201, uploaded.text
        with principal.request_scope(who):
            return commands.op_capture_source(
                vault, source_schema=source_schema, title="Gate district records", source_kind="session",
                files=[uploaded.json()["file"]],
            )

    with monkeypatch.context() as patch:
        patch.setattr(vault_module, "_after_batch_destination_published", stop_at_source)
        with pytest.raises(Interrupted):
            invoke()
    [source] = source_paths
    before, text, _ = vault_module.parse_frontmatter(source.read_text(encoding="utf-8"))
    target = source.with_suffix("")
    assert not target.exists()

    [receipt] = invoke()["files"]
    assert receipt["state"] == "already_stored"
    assert receipt["hash"] == hashlib.sha256(original).hexdigest()
    after, recovered_text, _ = vault_module.parse_frontmatter(source.read_text(encoding="utf-8"))
    assert recovered_text == text
    assert after["evidence_file"] == before["evidence_file"]
    assert after["evermatter_id"] == before["evermatter_id"]
    assert target.read_bytes() == original
    assert invoke()["files"][0]["ref"] == receipt["ref"]


def test_concurrent_held_uploads_with_the_same_import_id_file_once(upload_env, source_schema):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from evermatter import commands

    vault, who, *_ = upload_env
    original = b"The gate survey is complete.\r\n"
    uploads = []
    for _ in range(2):
        handoff = _prepare(upload_env, original, import_identity="parallel-survey")
        uploaded = _post(upload_env, handoff, original)
        assert uploaded.status_code == 201, uploaded.text
        uploads.append(uploaded.json()["file"])
    ready = Barrier(2)

    def save(file):
        with principal.request_scope(who):
            ready.wait(timeout=10)
            return commands.op_capture_source(
                vault, source_schema=source_schema, title="Gate survey", source_kind="session", files=[file],
            )["files"][0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(save, uploads)

    assert first["ref"] == second["ref"]
    assert first["hash"] == second["hash"] == hashlib.sha256(original).hexdigest()
    assert sum(row.get("state") == "already_stored" for row in (first, second)) == 1

    from evermatter import note
    from evermatter import vault as vault_module

    page = vault / first["page"]
    frontmatter, body, _ = vault_module.parse_frontmatter(page.read_text(encoding="utf-8"))
    with principal.request_scope(who):
        summary = note.note(
            vault, title="Gate survey summary", note_type="insight", status="draft",
            content="## Findings\n\n- [finding] The survey team completed its inspection.",
            sources=[first["page"]],
        )
    updated, updated_body, _ = vault_module.parse_frontmatter(page.read_text(encoding="utf-8"))
    assert updated_body == body
    assert updated["evidence_file"] == frontmatter["evidence_file"]
    assert (vault / updated["evidence_file"]).read_bytes() == original
    assert summary.path.removesuffix(".md") in str(updated["ingested_into"])


# --- Attachments routed through upload_files --------------------------------------------


def _mcp_client(upload_env, monkeypatch, tmp_path):
    """The real tool surface under this fixture's synthetic session."""
    from fastmcp import Client

    from evermatter import call_ledger, server

    _, who, *_ = upload_env
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: who)
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    call_ledger.reset_chain_cache()
    return Client(server.build_server(require_auth=False))


async def _reply(client, tool, arguments):
    result = await client.call_tool(tool, arguments, raise_on_error=False)
    body = result.structured_content
    if isinstance(body, dict) and set(body) == {"result"} and isinstance(body["result"], dict):
        body = body["result"]
    text = " ".join(getattr(block, "text", "") for block in result.content)
    if isinstance(body, dict):
        return {**body, "is_error": result.is_error, "text": text}
    return {"is_error": result.is_error, "text": text}


def _capture_seam(vault, tmp_path, monkeypatch, data=b"attached bytes\n"):
    """The fetch and store seams a files call crosses; returns the fetch log."""
    from contextlib import nullcontext

    from evermatter import client_artifacts, writer_lease

    fetches: list[str] = []
    digest = hashlib.sha256(data).hexdigest()

    def stage(file, _budget, **_kwargs):
        fetches.append(file["file_id"])
        path = tmp_path / f"staged-{file['file_id']}.bin"
        path.write_bytes(data)
        return client_artifacts.StagedArtifact(
            file_id=file["file_id"], path=path, size=len(data), sha256=digest,
            content_type="application/octet-stream", filename=f"{file['file_id']}.bin",
        )

    monkeypatch.setattr(client_artifacts, "stage_artifact", stage)
    monkeypatch.setattr(
        client_artifacts,
        "preserve_stream",
        lambda _vault, **kwargs: type(
            "Result", (),
            {"as_dict": lambda self: {
                "path": f"Knowledge Base/Evidence/case/raw/{kwargs['filename']}",
                "size": len(data), "hash": digest, "hash_algorithm": "sha256",
                "content_type": "application/octet-stream", "warnings": [],
            }},
        )(),
    )
    monkeypatch.setattr(
        client_artifacts,
        "active_manager",
        lambda: type("Manager", (), {
            "mutation_guard": (g := lambda self, *a, **k: nullcontext()),
            "absorbing_mutation_guard": g,
        })(),
    )
    manager = writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=tmp_path / "state"))
    monkeypatch.setattr(writer_lease, "get_manager", lambda: manager)
    return fetches


_HANDLE = {"file_id": "att-1", "download_url": "https://files.example/att-1",
           "mime_type": "application/octet-stream", "file_name": "att-1.bin"}


def test_upload_files_with_files_keeps_evidence_through_the_save_route(
    upload_env, tmp_path, monkeypatch
):
    """files on upload_files with an evidence destination lands exactly like save_evidence."""
    fetches = _capture_seam(upload_env[0], tmp_path, monkeypatch)
    client = _mcp_client(upload_env, monkeypatch, tmp_path)

    async def run():
        async with client:
            uploaded = await client.call_tool("upload_files", {
                "lane": "evidence", "scope": "case", "category": "raw", "files": [_HANDLE],
            })
            direct = await client.call_tool("save_evidence", {
                "scope": "case", "category": "raw", "files": [_HANDLE],
            })
            return uploaded.structured_content, direct.structured_content

    uploaded, direct = asyncio.run(run())
    assert fetches == ["att-1", "att-1"]
    # The receipt the call produces — the per-file rows and the summary — is identical.
    assert uploaded["files"] == direct["files"]
    assert uploaded["summary"] == direct["summary"]
    assert uploaded["files"][0]["outcome"] == "stored"


def test_files_on_the_source_lane_are_refused_before_any_fetch(upload_env, tmp_path, monkeypatch):
    fetches = _capture_seam(upload_env[0], tmp_path, monkeypatch)
    client = _mcp_client(upload_env, monkeypatch, tmp_path)

    async def run():
        async with client:
            return await _reply(client, "upload_files", {"lane": "source", "files": [_HANDLE]})

    reply = asyncio.run(run())
    assert "UPLOAD_FILES_USE_SAVE" in str(reply)
    assert "save_source" in str(reply) and "title" in str(reply)
    assert fetches == []


def test_files_with_a_ticket_argument_names_it(upload_env):
    from evermatter import public_tools

    wire = public_tools.UploadFiles(lane="source", files=[_HANDLE], expected_sha256="0" * 64)
    with pytest.raises(public_tools.Refusal) as refused:
        public_tools._upload_files(wire.model_dump(exclude_none=True), None)
    assert refused.value.code == "UPLOAD_FILES_USE_SAVE"
    assert "`expected_sha256`" in str(refused.value)


def test_an_empty_files_list_still_gets_its_ticket(upload_env):
    """A client can fill a declared file param with no attachment; the call must not be stuck refusing."""
    from evermatter import public_tools

    wire = public_tools.UploadFiles(lane="source", files=[], expected_sha256="0" * 64)
    tool, arguments = public_tools._upload_files(wire.model_dump(exclude_none=True), None)
    assert tool == "transfer_artifact" and arguments["operation"] == "upload"


def test_files_on_the_import_lane_names_the_lane(upload_env):
    from evermatter import public_tools

    wire = public_tools.UploadFiles(lane="import", files=[_HANDLE])
    with pytest.raises(public_tools.Refusal) as refused:
        public_tools._upload_files(wire.model_dump(exclude_none=True), None)
    assert refused.value.code == "UPLOAD_FILES_USE_SAVE"
    assert "`lane`" in str(refused.value)


def test_a_cloud_cell_refuses_files_before_any_fetch(upload_env, tmp_path, monkeypatch):
    """Even the evidence route a cell could serve is refused; its gateway signs only the save tools."""
    from evermatter import cloud_cell, public_tools

    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda *args, **kwargs: True)
    fetches = _capture_seam(upload_env[0], tmp_path, monkeypatch)
    wire = public_tools.UploadFiles(lane="evidence", scope="case", category="raw", files=[_HANDLE])
    with pytest.raises(public_tools.Refusal) as refused:
        public_tools._upload_files(wire.model_dump(exclude_none=True), None)
    assert refused.value.code == "UPLOAD_FILES_USE_SAVE"
    assert "save_evidence" in str(refused.value)
    assert fetches == []


def test_a_source_ticket_names_the_attachment_route_and_who_failed(upload_env, monkeypatch, tmp_path):
    client = _mcp_client(upload_env, monkeypatch, tmp_path)
    digest = hashlib.sha256(b"exact original\n").hexdigest()

    async def run():
        async with client:
            return await _reply(client, "upload_files", {"lane": "source", "expected_sha256": digest})

    reply = asyncio.run(run())
    assert "not kept" in reply["outcome"]
    assert "Evermatter answered this call, so it is up" in reply["if_transfer_fails"]
    assert "not an Evermatter outage" in reply["if_transfer_fails"]
    assert "timeout the outcome is unknown" in reply["if_transfer_fails"]
    first = reply["next"][0]
    assert "files" in first["text"] and "save_source" in first["text"]


def test_a_description_on_a_held_source_upload_is_accepted_and_says_where_it_goes(upload_env, monkeypatch, tmp_path):
    # Catches a refusal of `description` on a lane that stores none: the agent's whole call fails for a caption.
    client = _mcp_client(upload_env, monkeypatch, tmp_path)
    digest = hashlib.sha256(b"exact original\n").hexdigest()

    async def run():
        async with client:
            return await _reply(client, "upload_files", {
                "lane": "source", "expected_sha256": digest, "description": "a caption",
            })

    reply = asyncio.run(run())
    assert reply["token"] and "description" not in reply.get("saves_to", {})
    # save_source has no description field, so the reply must name the field that does take free text.
    assert any("not stored" in warning and "save_source has no `description` field" in warning and "`why`" in warning
               for warning in reply["warnings"])


def test_a_busy_second_file_after_a_stored_one_claims_no_loss(upload_env, tmp_path, monkeypatch):
    """One store refusal does not cover a capture's other files, so the reply must not say nothing was saved."""
    from evermatter import client_artifacts, commands
    from evermatter.cli_ops import OpError

    vault, who, *_ = upload_env
    _capture_seam(vault, tmp_path, monkeypatch)
    staged = client_artifacts.stage_artifact
    calls = []

    def stage(file, budget, **kwargs):
        calls.append(file["file_id"])
        if len(calls) == 2:
            raise OpError("COLLECTION_STORE_BUSY", "collection store handoff is in progress",
                          details={"status": "retryable", "committed": False}, remediation="Retry shortly.")
        return staged(file, budget, **kwargs)

    monkeypatch.setattr(client_artifacts, "stage_artifact", stage)
    second = {**_HANDLE, "file_id": "att-2", "download_url": "https://files.example/att-2"}
    with principal.request_scope(who):
        with pytest.raises(OpError) as refused:
            commands.op_preserve_artifacts(
                vault, scope="case", category="raw", files=[_HANDLE, second],
            )
    assert calls == ["att-1", "att-2"]
    assert refused.value.code == "COLLECTION_STORE_BUSY"
    public = refused.value.as_public_dict()
    # The agent's reply renders `committed`; false would read "Nothing was saved" although att-1 was kept.
    assert "committed" in public and public["committed"] is None
    assert "nothing" not in public["message"].lower() and "already_stored" in public["message"]
    assert refused.value.remediation.startswith("Retry shortly.")


# --- Ticket status ----------------------------------------------------------------------


def _destination_ticket(upload_env, data=b"exact original\n"):
    vault, who, *_ = upload_env
    with principal.request_scope(who):
        from evermatter import upload_handoff

        return upload_handoff.prepare_upload(
            vault, lane="evidence", expected_sha256=hashlib.sha256(data).hexdigest(),
            destination={"scope": "case", "category": "raw", "description": None},
        )


def _replace_leaf(monkeypatch, name, leaf):
    """Run `leaf` for the product command `name`: an arrival save dispatches the command, not the module function."""
    import functools
    from dataclasses import replace

    from evermatter import commands

    original = next(command for command in commands.PRODUCT_COMMANDS if command.name == name).leaf
    # The tool surface reads the leaf's signature, so the stand-in keeps the original's.
    leaf = functools.wraps(original)(leaf)
    monkeypatch.setattr(commands, "PRODUCT_COMMANDS", tuple(
        replace(command, leaf=leaf) if command.name == name else command for command in commands.PRODUCT_COMMANDS))


def _status(upload_env, who, name):
    from evermatter import commands

    with principal.request_scope(who):
        return commands.op_transfer_artifact(upload_env[0], operation="status", status=name)


def test_a_destination_ticket_names_its_status_and_moves_through_sending(upload_env):
    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)
    assert ticket["status"].startswith("upload-") and len(ticket["status"]) == len("upload-") + 16
    assert _status(upload_env, who, ticket["status"])["state"] == "not_received"

    sent = _post(upload_env, ticket, lane="evidence")
    assert sent.status_code == 201, sent.text
    record = _status(upload_env, who, ticket["status"])
    assert record["state"] == "saved"
    assert record["receipt"]["hash"] == hashlib.sha256(b"exact original\n").hexdigest()


def test_a_status_read_neither_spends_nor_revives_a_ticket(upload_env):
    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)
    assert _status(upload_env, who, ticket["status"])["state"] == "not_received"
    sent = _post(upload_env, ticket, lane="evidence")
    assert sent.status_code == 201, sent.text
    assert _status(upload_env, who, ticket["status"])["state"] == "saved"
    assert _post(upload_env, ticket, lane="evidence").status_code == 401


def test_an_unknown_or_foreign_status_name_gets_one_identical_answer(upload_env):
    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)
    foreign = replace(who, origin_session=replace(who.origin_session, session_id="other"))
    stranger = _status(upload_env, foreign, ticket["status"])
    unknown = _status(upload_env, who, "upload-" + "0" * 16)
    stranger_unknown = _status(upload_env, foreign, "upload-" + "0" * 16)
    assert stranger == unknown == stranger_unknown
    assert stranger["state"] == "not_found"


def test_an_expired_status_gets_the_not_found_answer(upload_env):
    from evermatter import private_state, upload_handoff

    vault, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)
    store = private_state.store(vault, upload_handoff.STATUS_STORE_DIRNAME)
    path = store / f"{ticket['status']}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    private_state.write_record(store, ticket["status"], {**record, "expires": 0.0}, temp_suffix=".part")
    assert _status(upload_env, who, ticket["status"])["state"] == "not_found"
    assert path.exists()  # only the sweep removes status records, so a read cannot race a fresh extension


def test_an_unused_ticket_reads_expired_once_its_link_is_dead(upload_env, monkeypatch):
    """A person who opens the link late must not be told "not yet" about a ticket the server now refuses."""
    from evermatter import upload_handoff, upload_page

    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)
    issued = upload_handoff._now()
    monkeypatch.setattr(upload_handoff, "_now", lambda: issued + upload_page.SEND_SECONDS + 1)
    assert _status(upload_env, who, ticket["status"]) == {
        "outcome": "Not kept: this upload expired before a file arrived.", "status": ticket["status"],
        "state": "expired"}


def test_the_upload_sweep_removes_expired_statuses_outside_ticket_issue(upload_env):
    from evermatter import private_state, upload_handoff, upload_sessions

    vault, *_ = upload_env
    first = _destination_ticket(upload_env)
    store = private_state.store(vault, upload_handoff.STATUS_STORE_DIRNAME)
    expired = store / f"{first['status']}.json"
    record = json.loads(expired.read_text(encoding="utf-8"))
    private_state.write_record(store, first["status"], {**record, "expires": 0}, temp_suffix=".part")
    # The link of the same upload has a record of its own beside the status.
    [link] = store.glob("page-*.json")
    private_state.write_record(
        store, link.stem, {**json.loads(link.read_text(encoding="utf-8")), "expires": 0}, temp_suffix=".part")
    second = _destination_ticket(upload_env, data=b"another original\n")

    assert expired.exists() and link.exists()
    upload_sessions.sweep(vault)

    left = sorted(path.stem for path in store.glob("*.json"))
    assert len(left) == 2 and left[1] == second["status"] and left[0].startswith("page-") and left[0] != link.stem


def test_a_refused_send_that_keeps_the_ticket_names_its_code(upload_env):
    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)
    refused = _post(upload_env, ticket, lane="")
    assert refused.status_code == 400
    record = _status(upload_env, who, ticket["status"])
    assert record["state"] == "not_received" and record["last_refusal"] == "INVALID_UPLOAD"


def test_the_last_refused_send_records_its_code(upload_env):
    from evermatter import upload_handoff

    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)
    for _ in range(upload_handoff.MAX_SENDS):
        assert _post(upload_env, ticket, lane="").status_code == 400
    record = _status(upload_env, who, ticket["status"])
    assert record["state"] == "refused" and record["code"] == "INVALID_UPLOAD"


def test_a_failed_arrival_save_leaves_a_held_status_with_the_handle(upload_env, monkeypatch):
    """A fault with no code keeps no input row, so the held file is the one redeem path."""

    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)

    def fail(*_args, **_kwargs):
        raise OSError("the disk is full")

    _replace_leaf(monkeypatch, "preserve_artifacts", fail)
    sent = _post(upload_env, ticket, lane="evidence")
    assert sent.status_code == 201, sent.text
    record = _status(upload_env, who, ticket["status"])
    assert record["state"] == "held"
    assert record["file"]["download_url"].startswith(held_uploads.HELD_SCHEME)


def test_a_send_that_breaks_reads_unknown_not_refused(upload_env, monkeypatch):
    """A break may come after the save committed, so "refused" could tell the person a kept file was lost."""

    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)

    def broken(*_args, **_kwargs):
        raise RuntimeError("the worker went away")

    _replace_leaf(monkeypatch, "preserve_artifacts", broken)
    with pytest.raises(RuntimeError):
        _post(upload_env, ticket, lane="evidence")
    record = _status(upload_env, who, ticket["status"])
    assert record["state"] == "unknown" and record["code"] == "UPLOAD_SEND_FAILED"


def test_an_uncertain_save_on_arrival_that_committed_nothing_reads_held_with_its_redeem_step(upload_env, monkeypatch):
    """The send answers "not known"; the status read settles it from the save's own replay record.

    The dispatcher dropped the attempt as uncommitted and the hold is still there, so the file is held, not lost.
    """
    from evermatter.cli_ops import OpError

    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)

    def unsettled(*_args, **_kwargs):
        raise OpError("MUTATION_OUTCOME_UNKNOWN", "the outcome was not recorded",
                      details={"status": "uncertain", "committed": None})

    _replace_leaf(monkeypatch, "preserve_artifacts", unsettled)
    sent = _post(upload_env, ticket, lane="evidence")
    assert sent.status_code == 201, sent.text
    assert sent.json()["save"]["state"] == "unknown"
    record = _status(upload_env, who, ticket["status"])
    assert record["state"] == "held" and "code" not in record, record
    assert record["file"]["download_url"].startswith(held_uploads.HELD_SCHEME)
    assert record["next"].startswith("save_evidence with this `file` in `files`"), record


def test_a_save_on_arrival_waits_out_the_service_warm_up(upload_env, monkeypatch):
    """The arrival save is keyed, so the dispatcher holds it until the warm-up ends instead of refusing it."""
    from evermatter import readiness

    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)
    polls = []

    def warming(component):
        # Warm for the first few polls of the write's wait, then ready.
        polls.append(component)
        return component == "semantic_corpus" and len(polls) <= 6

    monkeypatch.setattr(readiness, "should_defer", warming)
    sent = _post(upload_env, ticket, lane="evidence")
    assert len(polls) > 6, polls
    assert sent.status_code == 201, sent.text
    assert sent.json()["state"] == "stored", sent.json()


def test_uploads_status_reaches_the_inspect_door_for_the_bound_session(upload_env, monkeypatch, tmp_path):
    _, who, *_ = upload_env
    ticket = _destination_ticket(upload_env)
    client = _mcp_client(upload_env, monkeypatch, tmp_path)

    async def run():
        async with client:
            return await _reply(client, "inspect_memory", {
                "operation": "uploads.status", "arguments": {"status": ticket["status"]},
            })

    reply = asyncio.run(run())
    assert reply.get("state") == "not_received"


def test_attach_reports_an_unknown_evidence_outcome_with_its_session(capsys):
    # Catches a retryable Evidence commit that reads as an ordinary failure, so the agent deletes or repeats kept bytes.
    from evermatter import upload_sessions
    from evermatter.__main__ import _send_upload_session

    data = b"Evidence bytes that arrive in parts."
    digest = hashlib.sha256(data).hexdigest()
    session_id = "ab" * 16
    secret = "a" * 43

    class Transport(httpx.BaseTransport):
        def handle_request(self, request):
            if request.method == "POST" and request.url.path == upload_sessions.SESSIONS_PATH:
                return httpx.Response(201, headers={
                    "location": f"{upload_sessions.SESSIONS_PATH}/{session_id}",
                    upload_sessions.SECRET_HEADER: secret,
                })
            if request.method == "PATCH":
                return httpx.Response(204, headers={"Upload-Offset": str(len(data))})
            if request.method == "GET":
                return httpx.Response(200, json={
                    "state": upload_sessions.RETRYABLE,
                    "code": "EVIDENCE_OUTCOME_UNKNOWN",
                    "reason": "the Evidence outcome is unknown",
                })
            raise AssertionError(f"unexpected {request.method} {request.url.path}")

    with httpx.Client(transport=Transport(), base_url="http://127.0.0.1:32123") as client:
        code = _send_upload_session(
            client, "http://127.0.0.1:32123", "token", BytesIO(data), "label.bin",
            {"scope": "Case", "category": "Recordings"}, digest, len(data),
        )

    assert code == 1
    error = capsys.readouterr().err
    assert "the bytes are held and the Evidence outcome is unknown" in error
    assert "Run the same command again to check its receipt" in error


def test_a_resumed_held_upload_ends_as_a_held_file_that_one_save_source_call_stores_with_its_link(
    upload_env, tmp_path, monkeypatch, capsys,
):
    from fastmcp import Client

    from evermatter import server, upload_sessions
    from evermatter.vault import parse_frontmatter

    vault, who, *_ = upload_env
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    monkeypatch.setattr(upload_sessions, "MAX_PATCH_BYTES", 16)
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: who)
    data = b"A complete recording arrives in many parts."
    # A file as large as the session allows still fits the session's held-bytes quota.
    monkeypatch.setenv(upload_sessions.MAX_BYTES_ENV, str(len(data)))
    descriptor = _prepare(upload_env, data, size_bytes=len(data), held_only=True)
    assert descriptor["hold"] is True and "resumable" in descriptor
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps(descriptor))
    original = tmp_path / "post.mp4"
    original.write_bytes(data)

    class InterruptedPart(_ASGISyncTransport):
        interrupted = False

        def handle_request(self, request):
            response = super().handle_request(request)
            if request.method == "PATCH" and response.status_code == 204 and not self.interrupted:
                self.interrupted = True
                raise httpx.ReadError("the part acknowledgement was lost", request=request)
            return response

    transport = InterruptedPart(upload_env[-1])
    assert _attach_main(["--handoff-file", str(handoff), "--root", str(tmp_path), str(original)],
                        transport=transport) == 0
    assert transport.interrupted
    handle = json.loads(capsys.readouterr().out)
    assert handle["state"] == "held" and handle["hash"] == hashlib.sha256(data).hexdigest()
    # Nothing is stored until the save call redeems the handle.
    assert not list((vault / "Knowledge Base/Sources").rglob("*.mp4"))

    record = {"provider": "ExampleProvider", "provider_id": "743933", "url": "https://example.test/posts/743933",
              "uploader": "A Creator", "description": "A short post."}

    async def save():
        async with Client(server.build_server(require_auth=False)) as client:
            return (await client.call_tool("save_source", {
                "title": "A video post", "source_kind": "video", "files": [handle["file"]], "detail": "full",
                "options": {"link": record, "transcriptions": [{"file_id": handle["file"]["file_id"], "text": "[0:00] Hello."}]},
            })).structured_content

    [receipt] = asyncio.run(save())["files"]
    assert receipt["outcome"] == "stored" and receipt["hash"] == handle["hash"]
    front = parse_frontmatter((vault / receipt["page"]).read_text(encoding="utf-8"))[0]
    assert front["url"] == record["url"] and front["link_provider"] == "ExampleProvider"
    assert front["extracted_by"] == "client-transcription"


_GiB = 1024**3
#: The invented volume's hard floor: 1 % of a 1 TiB volume, which the sizing caps at ten GiB.
_HARD_FLOOR = 10 * _GiB
#: Free space above the owner's whole upload floor, so a refusal for room can only come from a test lowering it.
_ROOMY = 100 * _GiB
#: An original above the old one-MiB split, which the upload floor used to refuse.
_TWO_MIB = b"o" * (2 * 1024**2)


def _disk(vault, monkeypatch, *, free):
    """Give the vault an upload-floor policy on an invented 1 TiB volume with a mutable ``free`` byte count (a list)."""
    import json
    import shutil
    from types import SimpleNamespace

    from evermatter import originals

    config = originals.local_configuration_path(vault)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"vaults": {str(vault): {"store": "test", "upload_floor_bytes": 50 * _GiB}}}))
    total = 1024 * _GiB
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _path: SimpleNamespace(total=total, free=free[0], used=total - free[0]))


def test_upload_files_issues_no_ticket_when_the_disk_has_no_room(upload_env, monkeypatch):
    # Catches a ticket issued for a send that the disk floor will refuse: the agent finds out only after it sends.
    from evermatter import private_state, upload_handoff
    from evermatter.cli_ops import OpError

    vault = upload_env[0]
    _disk(vault, monkeypatch, free=[_HARD_FLOOR - _GiB])
    for declared in ({"size_bytes": 2 * 1024**2, "filename": "a.bin"}, {}):
        with pytest.raises(OpError, match="MEDIA_SPACE_BUSY") as refused:
            _prepare(upload_env, **declared)
        assert f"{_HARD_FLOOR:,}-byte floor" in refused.value.message
    assert not list(private_state.store(vault, upload_handoff.STORE_DIRNAME).glob("*.json"))


def test_upload_files_refuses_a_file_the_hold_quota_has_no_room_for(upload_env, monkeypatch):
    # Catches a ticket issued while the session already holds its quota: the send would be refused after it moves bytes.
    from evermatter import private_state, upload_handoff

    vault = upload_env[0]
    monkeypatch.setattr(held_uploads, "HOLD_MAX_COUNT", 1)
    held = _post(upload_env, _prepare(upload_env))
    assert held.status_code == 201
    with pytest.raises(ValueError, match="HELD_UPLOAD_QUOTA"):
        _prepare(upload_env, size_bytes=4, filename="b.txt")
    assert not list(private_state.store(vault, upload_handoff.STORE_DIRNAME).glob("*.json"))


def test_a_held_resumable_session_is_admitted_by_the_session_limit_its_commit_applies(upload_env, monkeypatch):
    # Catches a held resumable ticket quota-checked against its own size: once the session holds anything, the ticket
    # is refused for a total that the commit would accept under the session limit.
    from evermatter import upload_sessions

    who = upload_env[1]
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    monkeypatch.setenv(upload_sessions.MAX_BYTES_ENV, "64")
    with principal.request_scope(who):
        held_uploads.hold(upload_env[0], BytesIO(b"eleven byte"), lane="source", filename="a.bin",
                          content_type=None, max_bytes=64)

    descriptor = _prepare(upload_env, size_bytes=50, held_only=True)

    assert descriptor["hold"] is True and "resumable" in descriptor
    # A file that the session limit cannot hold beside the first is still refused at issue.
    with pytest.raises(ValueError, match="HELD_UPLOAD_QUOTA"):
        _prepare(upload_env, size_bytes=60, held_only=True)


def test_a_send_refused_for_room_leaves_the_ticket_usable_after_room_returns(upload_env, monkeypatch):
    # Catches a ticket spent by a disk that was full for a minute: the file never arrived, so the ticket stays usable.
    from evermatter import upload_handoff

    vault = upload_env[0]
    data = _TWO_MIB
    free = [_ROOMY]
    _disk(vault, monkeypatch, free=free)
    descriptor = _prepare(upload_env, data)
    free[0] = _HARD_FLOOR - _GiB

    refused = _post(upload_env, descriptor, data)

    assert refused.status_code == 503 and refused.json()["code"] == "MEDIA_SPACE_BUSY"
    assert upload_handoff.RETRY_REMEDY in refused.json()["reason"]
    free[0] = _ROOMY
    assert _post(upload_env, descriptor, data).status_code == 201


@pytest.fixture
def worker_here(upload_env):
    """A supervisor in this process takes the eviction requests that a refusal makes, as the service's does."""
    from evermatter import media_worker

    media_worker._EVICTION_REQUESTS.clear()
    with media_worker._supervising(upload_env[0]):
        yield
    media_worker._EVICTION_REQUESTS.clear()


@pytest.mark.parametrize(("evictable", "waiting_can_help"), [(10 * _GiB, True), (1, False), (0, False)],
                         ids=["covers-the-shortfall", "falls-short-of-it", "nothing-to-evict"])
def test_a_refusal_for_room_asks_for_a_retry_only_when_waiting_can_help(
    upload_env, monkeypatch, worker_here, evictable, waiting_can_help,
):
    # Catches a Retry-After that promises room no eviction will free, including when some copy can be evicted
    # but not enough, or its absence where eviction is under way.
    from evermatter import media_store

    vault = upload_env[0]
    free = [_ROOMY]
    _disk(vault, monkeypatch, free=free)
    descriptor = _prepare(upload_env, _TWO_MIB)
    free[0] = _HARD_FLOOR - _GiB
    monkeypatch.setattr(media_store, "evictable_room", lambda _vault: media_store.Evictable(evictable))

    refused = _post(upload_env, descriptor, _TWO_MIB)

    assert refused.status_code == 503
    assert ("Retry-After" in refused.headers) is waiting_can_help
    assert refused.json()["code"] == "MEDIA_SPACE_BUSY"


def test_a_hold_refused_for_room_answers_with_the_retry_hint_and_the_figures(upload_env, monkeypatch, worker_here):
    # Catches a hold that turns the refusal for room into a bare quota-style error with no Retry-After and no figures.
    from evermatter import media_store

    vault, who, *_ = upload_env
    free = [_HARD_FLOOR - _GiB]
    _disk(vault, monkeypatch, free=free)
    monkeypatch.setattr(media_store, "evictable_room", lambda _vault: media_store.Evictable(10 * _GiB))

    with principal.request_scope(who), pytest.raises(held_uploads.HeldUploadError) as refused:
        held_uploads.hold(vault, BytesIO(_TWO_MIB), lane="source", filename="big.bin", content_type=None,
                          max_bytes=len(_TWO_MIB))

    assert refused.value.code == "MEDIA_SPACE_BUSY"
    assert refused.value.headers.get("Retry-After")
    assert f"{_HARD_FLOOR - _GiB:,} bytes free" in refused.value.reason


def test_a_resumable_create_refused_for_room_carries_the_retry_hint_when_waiting_can_help(
    upload_env, monkeypatch, worker_here,
):
    # Catches an owner's resumable create that turns the refusal for room into a bare 503 with no Retry-After,
    # where a hold and a ticket's create already carry it.
    from evermatter import media_store, upload_sessions

    vault = upload_env[0]
    _disk(vault, monkeypatch, free=[_HARD_FLOOR - _GiB])
    create = {"binding": "owner", "length": len(_TWO_MIB), "sha256": "0" * 64, "target": {}, "max_bytes": 1 << 30}

    monkeypatch.setattr(media_store, "evictable_room", lambda _vault: media_store.Evictable(10 * _GiB))
    with pytest.raises(upload_sessions.SessionError) as waits:
        upload_sessions.create(vault, **create)
    monkeypatch.setattr(media_store, "evictable_room", lambda _vault: media_store.Evictable(0))
    with pytest.raises(upload_sessions.SessionError) as stays:
        upload_sessions.create(vault, **create)

    assert (waits.value.code, waits.value.status) == ("MEDIA_SPACE_BUSY", 503)
    assert waits.value.headers.get("Retry-After")
    assert stays.value.headers == {}


def _open_session(app, descriptor, data, *, request_id=None):
    """The tus creation request that a resumable Source ticket authorises, and the client that sent it."""
    from evermatter import upload_sessions

    client = httpx.Client(transport=_ASGISyncTransport(app), base_url="https://capture.example")
    content = {"filename": "recording.bin", "sha256": hashlib.sha256(data).hexdigest()}
    headers = {
        "Tus-Resumable": "1.0.0",
        "Authorization": "Bearer " + descriptor["token"],
        "Upload-Length": str(len(data)),
        "Upload-Metadata": ",".join(f"{key} {base64.b64encode(value.encode()).decode()}"
                                    for key, value in content.items()),
    }
    return client, headers, lambda: client.post(upload_sessions.SESSIONS_PATH, headers=headers)


def test_a_resumable_ticket_waits_for_room_before_any_session_is_opened(upload_env, monkeypatch):
    # Catches the claim that precedes the room check: a full disk would spend a ticket that no session ever used.

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    data = _TWO_MIB
    free = [_ROOMY]
    _disk(upload_env[0], monkeypatch, free=free)
    descriptor = _prepare(upload_env, data, size_bytes=len(data))
    _, _, create = _open_session(upload_env[-1], descriptor, data)
    free[0] = _HARD_FLOOR - _GiB

    refused = create()
    assert refused.status_code == 503 and refused.json()["code"] == "MEDIA_SPACE_BUSY"
    assert "handoff_spent" not in refused.json()
    free[0] = _ROOMY
    assert create().status_code == 201


def test_a_resumable_ticket_comes_back_after_a_typed_refusal_before_any_session_record(upload_env, monkeypatch):
    # Catches a ticket spent by a refusal that left no session behind, such as too many open sessions.
    from evermatter import upload_handoff, upload_sessions

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    data = b"A recording larger than one shot."
    descriptor = _prepare(upload_env, data, size_bytes=len(data))
    _, _, create = _open_session(upload_env[-1], descriptor, data)
    created = upload_sessions.create
    refusals = []

    def refuse_once(*args, **kwargs):
        if not refusals:
            refusals.append(True)
            raise upload_sessions.SessionError("UPLOAD_SESSION_QUOTA", "too many sessions are open", 429)
        return created(*args, **kwargs)

    monkeypatch.setattr(upload_sessions, "create", refuse_once)

    refused = create()
    assert refused.status_code == 429 and refused.json()["code"] == "UPLOAD_SESSION_QUOTA"
    assert "handoff_spent" not in refused.json() and upload_handoff.RETRY_REMEDY in refused.json()["reason"]
    assert create().status_code == 201


def test_a_cancelled_resumable_ticket_stays_spent(upload_env, monkeypatch):
    # Catches a restore that follows a cancel: a session record existed, so the ticket is spent whatever came after.
    from evermatter import upload_sessions

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "8")
    data = b"A recording larger than one shot."
    descriptor = _prepare(upload_env, data, size_bytes=len(data))
    client, _, create = _open_session(upload_env[-1], descriptor, data)

    created = create()
    assert created.status_code == 201
    cancelled = client.delete(created.headers["location"], headers={
        "Tus-Resumable": "1.0.0", upload_sessions.SECRET_HEADER: created.headers[upload_sessions.SECRET_HEADER]})
    assert cancelled.status_code == 204

    assert create().status_code == 401


def _files(count, *, size=3):
    """``count`` small invented files as (name, bytes) pairs."""
    return [(f"scan-{number}.txt", bytes([65 + number]) * size) for number in range(count)]


def _batch_call(files, **fields):
    return {"lane": "source", **fields, "uploads": [
        {"filename": name, "size_bytes": len(data), "expected_sha256": hashlib.sha256(data).hexdigest()}
        for name, data in files]}


def _upload_files(upload_env, monkeypatch, tmp_path, arguments):
    client = _mcp_client(upload_env, monkeypatch, tmp_path)

    async def run():
        async with client:
            return await _reply(client, "upload_files", arguments)

    reply = asyncio.run(run())
    # A refused call comes back as an `error` body, not always as a protocol error.
    return {**reply, "is_error": reply["is_error"] or "error" in reply}


def test_four_files_get_four_tickets_and_one_send_step_in_one_call(upload_env, monkeypatch, tmp_path):
    # Catches an agent that must call upload_files once per file and so stops after the first or second.
    files = _files(4)

    reply = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(files))

    assert not reply["is_error"], reply["text"]
    assert [ticket["filename"] for ticket in reply["tickets"]] == [name for name, _ in files]
    assert len({ticket["token"] for ticket in reply["tickets"]}) == 4
    # Each ticket holds its own two send values; the one send step is text that tells the agent to use them.
    assert all(set(ticket["send"]) == {"url", "ticket"} and ticket["send"]["ticket"] == ticket["token"]
               for ticket in reply["tickets"])
    [send] = [step for step in reply["next"] if step["step"] == "send"]
    assert set(send) == {"step", "text"} and "4 files" in send["text"]


def test_each_ticket_of_several_files_takes_the_described_request(upload_env, monkeypatch, tmp_path):
    """Defect: the reply for two files sent a client without the skill back to one more call for each file."""
    from evermatter import upload_handoff, upload_sessions

    files = _files(2)
    reply = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(files))
    [send] = [step for step in reply["next"] if step["step"] == "send"]
    described = upload_handoff.send_request_help()["request"]

    assert f"topic='{upload_handoff.SEND_TOPIC}'" in send["text"] and "`tickets`" in described["address"]
    values = {"lane": "source", "hold": "1"}

    async def post(ticket, name, data):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=upload_env[-1])) as http:
            return await http.post(
                ticket["send"]["url"], headers={"Authorization": "Bearer " + ticket["send"]["ticket"]},
                data={key: values.get(key, name) for key in described["fields"] if key != "file"},
                files={"file": (name, data, "text/plain")})

    for ticket, (name, data) in zip(reply["tickets"], files, strict=True):
        sent = asyncio.run(post(ticket, name, data))
        assert sent.status_code == 201 and sent.json()["file"]["file_name"] == name, sent.text

    large = _batch_call(_files(2))
    large["uploads"][1]["size_bytes"] = upload_sessions.ticket_request_max_bytes() + 1
    in_parts = _upload_files(upload_env, monkeypatch, tmp_path, large)
    small, in_part = in_parts["tickets"]
    assert "resumable" in in_part and "resumable" not in small, in_parts["text"]
    # The step for all files leads to the skill's block; only the ticket of the file that fits one request names the topic.
    assert upload_handoff.SEND_TOPIC not in json.dumps([in_parts["next"], in_part])
    assert upload_handoff.SEND_TOPIC in json.dumps(small)


def test_a_terminal_status_write_waits_for_a_busy_lock(upload_env, monkeypatch):
    # Catches a committed upload whose terminal status is skipped because the status lock is busy.
    import threading

    from evermatter import private_state, upload_handoff

    vault = upload_env[0]
    monkeypatch.setattr(upload_handoff, "_STATUS_LOCK_SECONDS", 0.1)
    key = "ab" * 32
    name = upload_handoff.status_name(key)
    upload_handoff._write_status(vault, name, {"state": "arriving", "expires": time.time() + 60})
    store = private_state.store(vault, upload_handoff.STATUS_STORE_DIRNAME)
    lock = upload_handoff.FileLock(store / ".lock")
    lock.acquire()
    finished = []

    def write_terminal():
        upload_handoff.update_status(vault, name, state="saved", receipt={"hash": "0" * 64})
        finished.append(True)

    writer = threading.Thread(target=write_terminal)
    try:
        writer.start()
        time.sleep(0.25)
        assert not finished
    finally:
        lock.release()
    writer.join(5)

    assert finished
    record = json.loads((store / f"{name}.json").read_text(encoding="utf-8"))
    assert record["state"] == "saved"


def test_a_batch_sends_an_item_above_one_request_in_parts(upload_env, monkeypatch, tmp_path):
    # Catches the batch pre-check refusing a large file against the one-request routing limit.
    from evermatter import upload_sessions

    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(64 * 1024))
    size = 128 * 1024
    arguments = _batch_call(_files(1), lane="evidence")
    arguments["uploads"].append({"filename": "large.bin", "size_bytes": size, "expected_sha256": "ab" * 32})

    reply = _upload_files(upload_env, monkeypatch, tmp_path, arguments)

    assert not reply["is_error"], reply["text"]
    small, large = reply["tickets"]
    assert "resumable" not in small
    assert large["size_bytes"] == size and large["resumable"]["max_bytes"] == upload_sessions.max_bytes_from_env()
    assert [step["step"] for step in large["next"]] == ["attachments", "send", "no_send", "save"]


def test_a_batch_item_above_the_per_file_cap_is_refused_with_no_ticket(upload_env, monkeypatch):
    # Catches the per-file cap disappearing behind the request limit in a batch refusal.
    from evermatter import private_state, upload_handoff, upload_sessions

    cap = 4096
    monkeypatch.setenv(upload_sessions.MAX_BYTES_ENV, str(cap))
    size = cap + 1
    arguments = _batch_call(_files(1), lane="evidence")
    arguments["uploads"].append({"filename": "large.bin", "size_bytes": size, "expected_sha256": "ab" * 32})

    with principal.request_scope(upload_env[1]), pytest.raises(ValueError) as refused:
        upload_handoff.prepare_batch(
            upload_env[0], arguments["uploads"], lane="evidence", max_bytes=cap // 2)

    text = str(refused.value)
    assert f"uploads[1] is {size:,} bytes and this server keeps one file of at most {cap:,} bytes" in text
    assert "EVERMATTER_UPLOAD_SESSION_MAX_BYTES" in text
    for dirname in (upload_handoff.STORE_DIRNAME, upload_handoff._SOURCE_TICKET_STORE):
        assert not list(private_state.store(upload_env[0], dirname).glob("*.json"))


def test_a_batch_the_disk_floor_would_stop_is_refused_whole_with_no_ticket(upload_env, monkeypatch, tmp_path):
    # Catches a batch ticketed one file at a time: each file fits alone, the sum does not, and three tickets
    # would be issued before the fourth is refused.
    from evermatter import private_state, upload_handoff

    vault = upload_env[0]
    _disk(vault, monkeypatch, free=[_HARD_FLOOR + 5 * 1024**2])
    files = _files(4, size=3 * 1024**2)

    refused = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(files))

    assert refused["is_error"]
    assert "MEDIA_SPACE_BUSY" in refused["text"] and "4 files" in refused["text"]
    assert not list(private_state.store(vault, upload_handoff.STORE_DIRNAME).glob("*.json"))
    one = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(files[:1]))
    assert not one["is_error"], one["text"]


def test_a_batch_the_hold_quota_has_no_room_for_is_refused_whole(upload_env, monkeypatch, tmp_path):
    # Catches a quota that counts one file: three of four tickets would work and the fourth send would be refused.
    from evermatter import private_state, upload_handoff

    monkeypatch.setattr(held_uploads, "HOLD_MAX_COUNT", 3)

    refused = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(_files(4)))

    assert refused["is_error"] and "HELD_UPLOAD_QUOTA" in refused["text"]
    # The refusal says that the cap is on the files held together, so the agent can split the batch.
    assert "4 files" in refused["text"] and "at most 3 files" in refused["text"]
    assert not list(private_state.store(upload_env[0], upload_handoff.STORE_DIRNAME).glob("*.json"))


def test_a_batch_that_saves_each_file_on_arrival_is_not_refused_by_the_hold_quota_of_the_whole(
    upload_env, monkeypatch, tmp_path,
):
    # Catches a summed hold quota on tickets whose sends save and release each hold: four 3-byte files that
    # never sit held together would be refused for a 10-byte total they cannot reach.
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", "10")

    held = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(_files(4)))
    saved = _upload_files(upload_env, monkeypatch, tmp_path,
                          _batch_call(_files(4), lane="evidence", scope="field", category="samples"))

    assert held["is_error"] and "HELD_UPLOAD_QUOTA" in held["text"] and "10 bytes in all" in held["text"]
    assert not saved["is_error"], saved["text"]
    assert len(saved["tickets"]) == 4


def test_a_batch_asks_the_allowance_about_its_total_not_each_file_alone(upload_env, monkeypatch, tmp_path):
    # Catches a batch whose files each fit the media allowance and together do not: every ticket would be issued.
    from evermatter import media_store

    asked = []
    monkeypatch.setattr(media_store, "allowance_charges", lambda _vault, _lane, files: [size for _name, size in files])
    monkeypatch.setattr(media_store, "upload_refusal",
                        lambda _vault, size, _name, _lane, **kwargs: asked.append((size, kwargs.get("together"))))

    reply = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(_files(3, size=5)))

    assert not reply["is_error"], reply["text"]
    assert asked == [(5, 10)] * 3


def test_a_file_the_batch_cannot_ticket_takes_back_the_tickets_issued_before_it(upload_env, monkeypatch, tmp_path):
    # Catches a half-issued batch: the third file's name is refused, and the two earlier tickets would stay live.
    from evermatter import private_state, upload_handoff

    arguments = _batch_call(_files(3))
    arguments["uploads"][2]["filename"] = "folder/escape.txt"

    refused = _upload_files(upload_env, monkeypatch, tmp_path, arguments)

    assert refused["is_error"]
    assert "uploads[2]" in refused["text"] and "no ticket was issued" in refused["text"].lower()
    assert not list(private_state.store(upload_env[0], upload_handoff.STORE_DIRNAME).glob("*.json"))


def test_each_ticket_of_a_batch_sends_on_its_own(upload_env, monkeypatch, tmp_path):
    # Catches tickets tied to each other: the second file's send must neither need the others nor spend them.
    files = _files(3)
    reply = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(files))
    tickets = reply["tickets"]

    middle = _post(upload_env, tickets[1], files[1][1], filename=files[1][0])
    assert middle.status_code == 201
    assert middle.json()["hash"] == hashlib.sha256(files[1][1]).hexdigest()
    assert _post(upload_env, tickets[1], files[1][1], filename=files[1][0]).status_code == 401
    for index in (2, 0):
        sent = _post(upload_env, tickets[index], files[index][1], filename=files[index][0])
        assert sent.status_code == 201
        assert sent.json()["hash"] == hashlib.sha256(files[index][1]).hexdigest()


def test_evermatter_attach_sends_every_file_of_a_batch_in_the_order_given(upload_env, monkeypatch, tmp_path, capsys):
    # Catches a CLI that takes one file: a batch reply saved as handoff.json must send all its files.
    files = _files(3)
    reply = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(files))
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps({key: value for key, value in reply.items() if key not in ("is_error", "text")}))
    paths = []
    for name, data in files:
        (tmp_path / name).write_bytes(data)
        paths.append(str(tmp_path / name))

    code = _attach_main(["--handoff-file", str(handoff), "--root", str(tmp_path), *paths],
                        transport=_ASGISyncTransport(upload_env[-1]))

    assert code == 0
    receipts = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [receipt["hash"] for receipt in receipts] == [hashlib.sha256(data).hexdigest() for _, data in files]


def test_evermatter_attach_names_the_batch_when_the_file_count_differs(upload_env, monkeypatch, tmp_path, capsys):
    # Catches files paired with the wrong tickets: two files for three tickets must send nothing.
    files = _files(3)
    reply = _upload_files(upload_env, monkeypatch, tmp_path, _batch_call(files))
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps({key: value for key, value in reply.items() if key not in ("is_error", "text")}))
    for name, data in files[:2]:
        (tmp_path / name).write_bytes(data)

    code = _attach_main(["--handoff-file", str(handoff), "--root", str(tmp_path),
                         *[str(tmp_path / name) for name, _ in files[:2]]],
                        transport=_ASGISyncTransport(upload_env[-1]))

    assert code == 2
    assert "3 files" in capsys.readouterr().err


def test_evermatter_attach_prints_the_reason_of_a_refused_send(upload_env, monkeypatch, tmp_path, capsys):
    # Catches a refusal that shows only a status and a code, so the agent cannot tell what to change.
    original = _TWO_MIB
    free = [_ROOMY]
    _disk(upload_env[0], monkeypatch, free=free)
    descriptor = _prepare(upload_env, original)
    handoff = tmp_path / "handoff.json"
    handoff.write_text(json.dumps(descriptor))
    source = tmp_path / "original.txt"
    source.write_bytes(original)
    free[0] = _HARD_FLOOR - _GiB

    code = _attach_main(["--handoff-file", str(handoff), "--root", str(tmp_path), str(source)],
                        transport=_ASGISyncTransport(upload_env[-1]))

    assert code == 1
    error = capsys.readouterr().err
    assert "MEDIA_SPACE_BUSY" in error and "floor" in error and "still works" in error


@pytest.mark.parametrize("field", ["filename", "size_bytes"])
def test_a_batch_with_a_top_level_file_field_names_what_to_change(upload_env, field):
    from evermatter import public_tools

    wire = public_tools.UploadFiles(
        lane="source", uploads=[{"filename": "a.txt", "size_bytes": 1, "expected_sha256": "0" * 64}],
        **{field: "a.txt" if field == "filename" else 1})
    with pytest.raises(public_tools.Refusal) as refused:
        public_tools._upload_files(wire.model_dump(exclude_none=True), None)
    assert f"`{field}`" in str(refused.value) and "uploads" in str(refused.value)


def test_a_batch_holds_at_most_eight_files(upload_env):
    from pydantic import ValidationError

    from evermatter import public_tools

    with pytest.raises(ValidationError):
        public_tools.UploadFiles(lane="source", uploads=[
            {"filename": f"{number}.txt", "size_bytes": 1} for number in range(9)])
