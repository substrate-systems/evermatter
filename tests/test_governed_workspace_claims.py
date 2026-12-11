"""A cell reads which member a request acts for only from version 2 gateway claims.

govern-workspaces-and-releases: the gateway signs the actor, work context, confirmed
membership revision and, for MCP, the digest of the forwarded body. A cell takes those
claims only when the operator switches it on, and then refuses version 1 and the bare
cell bearer, because either would otherwise act as the workspace owner.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from evermatter import cloud_origin, server

CELL_ID = "cellabcdefgh2345"
RESOURCE = "https://cloud.example/mcp/v1"
LOGIN = {
    "tenant_id": "6f1c1b7e-2a4b-4c55-9d8e-0a1b2c3d4e5f",
    "cell_id": CELL_ID,
    "client_id": "https://client.example/oauth/metadata.json",
    "grant_id": "1d4f6a2e-5b3c-4e7d-8f9a-0b1c2d3e4f5a",
    "family_id": "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d",
    "resource": RESOURCE,
}
MEMBER = {
    "actor": "3c2b1a09-8f7e-4d6c-9b5a-4e3d2c1b0a9f",
    "context_id": "7e6d5c4b-3a29-4180-9f7e-6d5c4b3a2910",
    "membership_revision": 4,
}
TOKEN = "cloud-cell-bearer-for-member-tests-01"  # noqa: S105 - test fixture
BODY = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()


def _digest(body):
    return hashlib.sha256(body).hexdigest()


def _proof(key, claims, *, version):
    now = int(time.time())
    return jwt.encode(
        {"v": version, **claims, "purpose": "mcp", "iss": claims["resource"],
         "aud": "exomem-cloud-origin", "iat": now, "exp": now + 60, "jti": str(uuid.uuid4())},
        key, algorithm="EdDSA", headers={"typ": "JWT"},
    )


@pytest.fixture
def gateway_key(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv("EVERMATTER_CLOUD_PROOF_PUBLIC_KEY", key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode())
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_ID", CELL_ID)
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL_TOKEN", TOKEN)
    monkeypatch.delenv("EVERMATTER_CLOUD_CELL_TOKEN_PREVIOUS", raising=False)
    monkeypatch.delenv("EVERMATTER_CLOUD_WORKSPACE_CLAIMS", raising=False)
    return key


def test_a_switched_cell_binds_the_signed_member_to_the_request(gateway_key, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CLOUD_WORKSPACE_CLAIMS", "1")

    verified = cloud_origin.verify_request(
        {"x-exomem-cloud-origin": _proof(gateway_key, {**LOGIN, **MEMBER, "request_sha256": _digest(BODY)},
                                         version=2)},
        body=BODY,
    )

    assert verified is not None
    assert verified.member == cloud_origin.Member(**MEMBER)
    assert verified.origin.grant_id == LOGIN["grant_id"]


def test_a_switched_cell_refuses_a_proof_for_another_body(gateway_key, monkeypatch):
    # A captured proof must not carry other arguments within its 60 seconds.
    monkeypatch.setenv("EVERMATTER_CLOUD_WORKSPACE_CLAIMS", "1")
    signed = _proof(gateway_key, {**LOGIN, **MEMBER, "request_sha256": _digest(BODY)}, version=2)

    verified = cloud_origin.verify_request({"x-exomem-cloud-origin": signed}, body=BODY.replace(b"list", b"call"))

    assert verified is None


def test_a_switched_cell_refuses_a_proof_that_names_no_member(gateway_key, monkeypatch):
    # Without this refusal a gateway that still signs version 1 would act as the owner of a shared workspace.
    monkeypatch.setenv("EVERMATTER_CLOUD_WORKSPACE_CLAIMS", "1")

    verified = cloud_origin.verify_request(
        {"x-exomem-cloud-origin": _proof(gateway_key, LOGIN, version=1)}
    )

    assert verified is None


def test_a_cell_that_is_not_switched_refuses_member_claims(gateway_key):
    # An older cell must not drop the member and serve the request as the owner.
    verified = cloud_origin.verify_request(
        {"x-exomem-cloud-origin": _proof(gateway_key, {**LOGIN, **MEMBER, "request_sha256": _digest(BODY)},
                                         version=2)},
        body=BODY,
    )

    assert verified is None


def test_a_cell_that_is_not_switched_keeps_version_1_unchanged(gateway_key):
    verified = cloud_origin.verify_request(
        {"x-exomem-cloud-origin": _proof(gateway_key, LOGIN, version=1)}
    )

    assert verified is not None
    assert verified.member is None


@pytest.mark.parametrize("field, value", [
    ("actor", "member-7"),
    ("context_id", ""),
    ("membership_revision", 0),
    ("membership_revision", True),
    ("membership_revision", "4"),
])
def test_a_switched_cell_refuses_a_malformed_member(gateway_key, monkeypatch, field, value):
    monkeypatch.setenv("EVERMATTER_CLOUD_WORKSPACE_CLAIMS", "1")

    claims = {**LOGIN, **MEMBER, "request_sha256": _digest(BODY), field: value}

    verified = cloud_origin.verify_request({"x-exomem-cloud-origin": _proof(gateway_key, claims, version=2)},
                                           body=BODY)

    assert verified is None


def _list_tools(app, headers):
    async def scenario():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cell.local") as client:
                return await client.post("/mcp", content=BODY, headers={
                    "accept": "application/json, text/event-stream", "content-type": "application/json",
                    "mcp-protocol-version": "2025-11-25", **headers,
                })
    return asyncio.run(scenario())


@pytest.fixture
def member_cell(vault, gateway_key, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CLOUD_WORKSPACE_CLAIMS", "1")
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "python")
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    mcp = server.build_server(require_auth=True)
    app = mcp.http_app(stateless_http=True, json_response=True, middleware=server.http_middleware(mcp))
    try:
        yield app
    finally:
        mcp._exomem_local_runtime_activation._shutdown.set()


def test_a_switched_cell_serves_a_signed_member_through_its_http_app(member_cell, gateway_key):
    signed = _proof(gateway_key, {**LOGIN, **MEMBER, "request_sha256": _digest(BODY)}, version=2)

    response = _list_tools(member_cell, {"x-exomem-cloud-origin": signed})

    assert response.status_code == 200, response.text
    assert response.json()["result"]["tools"]


def test_a_switched_cell_refuses_the_bare_cell_bearer(member_cell):
    # The bearer alone names no member; a members' cell must not serve it as the owner.
    response = _list_tools(member_cell, {"authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 401
    assert response.json()["code"] == "CLOUD_PROOF_REQUIRED"
