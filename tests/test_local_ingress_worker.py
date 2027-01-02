"""Worker half of authenticated local ingress, driven through the real manager door.

Every request here goes the way production sends it: through the manager's
`ServiceIngress` (the public listener) or its `LocalListener` (the loopback
listener), which forwards to a real FastMCP worker app in process. The tests
are the threat scenarios of `add-authenticated-local-ingress`: the audience
is the ingress, a forged stamp never turns a public request local, an old
manager's unstripped stamp is refused, and a local token resolves to the
`owner-local` principal and nothing else. All ids, hosts and tokens are
synthetic.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from key_value.aio.stores.memory import MemoryStore
from starlette.middleware import Middleware
from starlette.responses import JSONResponse

from evermatter import local_ingress, server
from evermatter.auth_sessions import SessionAuthority, SessionIdentity, SessionStoreUnavailable
from evermatter.governance import principal as principal_module
from evermatter.governance.authorization_transport import AuthorizationSessionMiddleware
from evermatter.service_ingress import (
    INGRESS_KEY_ENV,
    INGRESS_PROOF_HEADER,
    INGRESS_STAMP_HEADER,
    LocalListener,
    ServiceIngress,
)
from evermatter.session_oauth import EvermatterSessionOAuthProxy

ISSUER = "https://memory.example"
AUDIENCE = f"{ISSUER}/mcp"
LOCAL_BASE = "http://127.0.0.1:8764"
KEY = "manager-proof-for-tests"
ROOT = "local-ingress-signing-root"
OWNER_ID = 4242
PROTOCOL_VERSION = "2026-07-28"
TOOL_NAME = "ask_memory"
STAMP = INGRESS_STAMP_HEADER.decode()
PROOF = INGRESS_PROOF_HEADER.decode()


class _NeverExternalVerifier:
    required_scopes: list[str] = []

    async def verify_token(self, token: str) -> None:
        raise AssertionError("durable Evermatter sessions must not call the provider")


def _probe_app(vault: Path, *, auth: Any, middleware: list | None = None) -> Any:
    mcp = server.EvermatterFastMCP("local-ingress-probe", auth=auth)
    mcp.add_middleware(AuthorizationSessionMiddleware(vault))

    @mcp.tool(name=TOOL_NAME)
    async def principal_probe(marker: str = "") -> dict[str, object]:
        principal = principal_module.effective_principal()
        grant = local_ingress.current_grant()
        return {
            "audience_id": principal.audience_id,
            "principal_kind": principal.principal_kind,
            "remote_owner": principal.remote_owner,
            "local_owner": principal.local_owner,
            "issuer_family": principal.issuer_family,
            "grant_client": grant.client_id if grant is not None else None,
        }

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Any) -> JSONResponse:  # noqa: ARG001
        return JSONResponse({"status": "ok"})

    return mcp.http_app(stateless_http=True, json_response=True, middleware=middleware or [])


@dataclass
class _Harness:
    worker: Any
    public_authority: SessionAuthority
    local_authority: SessionAuthority


def _authorities(tmp_path: Path) -> tuple[SessionAuthority, SessionAuthority]:
    directory = tmp_path / "oauth-sessions"
    public = SessionAuthority.local(
        directory=directory, signing_root=ROOT, issuer=ISSUER, audience=AUDIENCE
    )
    local = SessionAuthority.local(
        directory=directory,
        signing_root=ROOT,
        issuer=local_ingress.LOCAL_ISSUER,
        audience=local_ingress.LOCAL_AUDIENCE,
    )
    return public, local


def _oauth(public: SessionAuthority, local: SessionAuthority | None) -> EvermatterSessionOAuthProxy:
    return EvermatterSessionOAuthProxy(
        session_authority=public,
        upstream_authorization_endpoint="https://github.com/login/oauth/authorize",
        upstream_token_endpoint="https://github.com/login/oauth/access_token",
        upstream_client_id="github-client",
        upstream_client_secret="github-secret",
        upstream_revocation_endpoint=None,
        token_verifier=_NeverExternalVerifier(),
        base_url=ISSUER,
        client_storage=MemoryStore(),
        jwt_signing_key="local-ingress-jwt-root",
        require_authorization_consent=False,
        local_verifier=(
            local_ingress.LocalCredentialVerifier(local) if local is not None else None
        ),
    )


@pytest.fixture(autouse=True)
def short_exact_lookup_round(monkeypatch: pytest.MonkeyPatch) -> None:
    """Time the transport around an exact lookup with a short round.

    Every refusal waits its whole round and these checks answer at once, so the real round would only push the
    tests past their own waits. `tests/test_write_intake.py` pins the real round.
    """
    from evermatter import write_intake_access

    monkeypatch.setattr(write_intake_access, "_REFERENCE_RESPONSE_SECONDS", 0.95)


@pytest.fixture
def managed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    """A worker whose manager gave it the proof, claimed as the worker entry does."""
    from fastmcp import settings

    # Login verification and later result consumption share the host authority.
    monkeypatch.setattr(settings, "home", tmp_path)
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", ROOT)
    monkeypatch.setattr(local_ingress, "_PROOF_KEY", None)
    monkeypatch.setenv(INGRESS_KEY_ENV, KEY)
    local_ingress.claim_proof_key()
    monkeypatch.setenv("EVERMATTER_BASE_URL", ISSUER)
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", str(OWNER_ID))
    return monkeypatch


@pytest.fixture
def oauth_worker(vault: Path, tmp_path: Path, managed: pytest.MonkeyPatch) -> _Harness:
    public, local = _authorities(tmp_path)
    return _Harness(_probe_app(vault, auth=_oauth(public, local)), public, local)


@pytest.fixture
def loopback_worker(vault: Path, tmp_path: Path, managed: pytest.MonkeyPatch) -> _Harness:
    """A no-auth managed worker: the gate sits at the front of its own list."""
    public, local = _authorities(tmp_path)
    gate = Middleware(
        local_ingress.LocalIngressMiddleware,
        verifier=local_ingress.LocalCredentialVerifier(local),
    )
    return _Harness(_probe_app(vault, auth=None, middleware=[gate]), public, local)


@dataclass
class _Doors:
    local: httpx.AsyncClient
    public: httpx.AsyncClient
    worker: httpx.AsyncClient


@asynccontextmanager
async def _doors(harness: _Harness) -> AsyncIterator[_Doors]:
    """The manager's two listeners in front of the worker, plus the worker's
    own socket as an older, non-stripping manager would reach it."""
    app = harness.worker
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://worker"
        ) as upstream:
            ingress = ServiceIngress(ingress_key=KEY)
            ingress.resume(upstream)
            async with (
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=LocalListener(ingress)),
                    base_url=LOCAL_BASE,
                ) as local,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=ingress), base_url=ISSUER
                ) as public,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=LOCAL_BASE
                ) as worker,
            ):
                yield _Doors(local=local, public=public, worker=worker)
            await ingress.aclose()


async def _issue_local(harness: _Harness, client_id: str = "home") -> tuple[str, str]:
    token, record = await harness.local_authority.issue(
        client_id=client_id,
        scopes=list(local_ingress.LOCAL_SCOPES),
        identity=SessionIdentity(github_user_id=OWNER_ID, github_login="example-owner"),
    )
    return token, record.session_id


async def _issue_public(harness: _Harness) -> str:
    token, _record = await harness.public_authority.issue(
        client_id="remote-client",
        scopes=["exomem:read", "exomem:write"],
        identity=SessionIdentity(github_user_id=OWNER_ID, github_login="example-owner"),
    )
    return token


def _mcp_body(request_id: int, marker: str | None = None) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
                "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name": "local-client", "version": "1"},
            },
            "name": TOOL_NAME,
            "arguments": {"marker": str(request_id) if marker is None else marker},
        },
    }


async def _post_mcp(
    client: httpx.AsyncClient,
    bearer: str | None,
    request_id: int = 1,
    extra: dict[str, str] | None = None,
    marker: str | None = None,
) -> httpx.Response:
    headers = {
        "accept": "application/json",
        "content-type": "application/json",
        "mcp-protocol-version": PROTOCOL_VERSION,
        "mcp-method": "tools/call",
        "mcp-name": TOOL_NAME,
        **(extra or {}),
    }
    if bearer is not None:
        headers["authorization"] = f"Bearer {bearer}"
    return await client.post("/mcp", headers=headers, json=_mcp_body(request_id, marker))


def _seen(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["isError"] is False, result
    return result["structuredContent"]


def _remote_scope() -> str:
    return "principal:" + hashlib.sha256(f"{ISSUER}\0{OWNER_ID}".encode()).hexdigest()


# ---- R6: the owner-local principal ---------------------------------------------


@pytest.mark.anyio
async def test_a_local_token_over_the_local_listener_is_the_owner_labelled_local(
    oauth_worker: _Harness,
) -> None:
    token, _ = await _issue_local(oauth_worker)
    async with _doors(oauth_worker) as doors:
        seen = _seen(await _post_mcp(doors.local, token))

    assert seen == {
        "audience_id": principal_module.OWNER_AUDIENCE,
        "principal_kind": "owner-local",
        "remote_owner": False,
        "local_owner": True,
        "issuer_family": "mcp-local",
        "grant_client": "home",
    }
    assert local_ingress.current_grant() is None


@pytest.mark.anyio
async def test_a_bound_remote_owner_binding_never_relabels_a_local_token(
    oauth_worker: _Harness, managed: pytest.MonkeyPatch
) -> None:
    managed.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", f"github:{OWNER_ID}")
    token, _ = await _issue_local(oauth_worker)
    async with _doors(oauth_worker) as doors:
        seen = _seen(await _post_mcp(doors.local, token))

    assert seen["principal_kind"] == "owner-local"
    assert seen["remote_owner"] is False


@pytest.mark.anyio
async def test_a_no_auth_managed_worker_resolves_the_same_owner_local(
    loopback_worker: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "test-only-key")
    token, _ = await _issue_local(loopback_worker)
    async with _doors(loopback_worker) as doors:
        local = _seen(await _post_mcp(doors.local, token))
        missing = await _post_mcp(doors.local, None, 2)
        # Unstamped, the loopback worker is the local server without sign-in: only the service's
        # own key names a caller there, and never the local owner.
        refused = (await _post_mcp(doors.public, token, 3)).json()["result"]
        keyed = _seen(await _post_mcp(doors.public, "test-only-key", 4))

    assert local["principal_kind"] == "owner-local"
    assert local["issuer_family"] == "mcp-local"
    assert missing.status_code == 401
    assert refused["isError"] is True, refused
    assert keyed["principal_kind"] == "principal"
    assert keyed["local_owner"] is False
    assert keyed["grant_client"] is None


def test_claims_copied_from_a_local_token_are_not_the_local_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastmcp.server import dependencies as fastmcp_dependencies

    copied = local_ingress.LocalIngressAccessToken(
        token="exo_s1.forged",
        client_id="home",
        scopes=list(local_ingress.LOCAL_SCOPES),
        claims={"sub": "local:abc", "iss": local_ingress.LOCAL_ISSUER, "ingress": "local"},
    )
    monkeypatch.setattr(fastmcp_dependencies, "get_access_token", lambda: copied)
    # The right type but no live grant: provenance fails.
    resolved = principal_module.resolve_mcp_principal()
    assert resolved.principal_kind == "principal"
    assert resolved.audience_id != principal_module.OWNER_AUDIENCE


# ---- R4: the audience is the ingress --------------------------------------------


@pytest.mark.anyio
async def test_an_oauth_session_on_the_local_listener_is_refused_without_oauth_metadata(
    oauth_worker: _Harness,
) -> None:
    public_token = await _issue_public(oauth_worker)
    async with _doors(oauth_worker) as doors:
        refused = await _post_mcp(doors.local, public_token)

    assert refused.status_code == 401
    assert "resource_metadata" not in refused.headers.get("www-authenticate", "")
    assert "invalid_token" in refused.headers["www-authenticate"]


@pytest.mark.anyio
@pytest.mark.parametrize("bearer", [None, "the-owner-rest-key", "the-static-upload-token", ""])
async def test_static_owner_credentials_and_no_credential_are_refused_on_the_local_listener(
    oauth_worker: _Harness, bearer: str | None
) -> None:
    async with _doors(oauth_worker) as doors:
        refused = await _post_mcp(doors.local, bearer)
        api = await doors.local.post(
            "/api/ask_memory",
            headers={"authorization": f"Bearer {bearer}"} if bearer else {},
            json={"query": "x"},
        )

    assert refused.status_code == 401
    assert api.status_code == 401
    for response in (refused, api):
        assert "resource_metadata" not in response.headers.get("www-authenticate", "")


@pytest.mark.anyio
async def test_a_local_token_via_the_public_listener_gets_the_ordinary_401(
    oauth_worker: _Harness,
) -> None:
    token, _ = await _issue_local(oauth_worker)
    async with _doors(oauth_worker) as doors:
        refused = await _post_mcp(doors.public, token)

    assert refused.status_code == 401
    # The public path's own challenge, byte for byte what it was.
    assert "resource_metadata" in refused.headers["www-authenticate"]


@pytest.mark.anyio
async def test_the_public_path_is_unchanged_for_an_oauth_session(oauth_worker: _Harness) -> None:
    public_token = await _issue_public(oauth_worker)
    async with _doors(oauth_worker) as doors:
        seen = _seen(await _post_mcp(doors.public, public_token))

    assert seen["audience_id"] == _remote_scope()
    assert seen["principal_kind"] == "principal"
    assert seen["local_owner"] is False
    assert seen["grant_client"] is None


# ---- R2: a forged stamp never turns a request local ----------------------------


@pytest.mark.anyio
async def test_a_forged_stamp_through_the_public_listener_is_stripped_even_with_the_key(
    oauth_worker: _Harness,
) -> None:
    token, _ = await _issue_local(oauth_worker)
    async with _doors(oauth_worker) as doors:
        refused = await _post_mcp(doors.public, token, extra={STAMP: "local", PROOF: KEY})

    assert refused.status_code == 401
    assert "resource_metadata" in refused.headers["www-authenticate"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "stamp",
    [
        {STAMP: "local"},
        {STAMP: "local", PROOF: "guessed"},
        {PROOF: KEY},
        {STAMP: "public", PROOF: KEY},
        {STAMP: "local", PROOF: KEY[:-1]},
        # The renamed spelling is the same forgeable surface while writers flip.
        {"x-evermatter-internal-ingress": "local"},
        {"x-evermatter-internal-ingress": "local",
         "x-evermatter-internal-ingress-proof": "guessed"},
        {STAMP: "local", "x-evermatter-internal-ingress": "forged"},
        {STAMP: "local", PROOF: KEY, "x-evermatter-internal-ingress-proof": "guessed"},
    ],
)
async def test_an_unproven_stamp_reaching_the_worker_is_refused(
    oauth_worker: _Harness, stamp: dict[str, str]
) -> None:
    """What a manager that predates stripping would forward from a remote caller."""
    token, _ = await _issue_local(oauth_worker)
    async with _doors(oauth_worker) as doors:
        refused = await _post_mcp(doors.worker, token, extra=stamp)
        proven = await _post_mcp(doors.worker, token, 2, extra={STAMP: "local", PROOF: KEY})

    assert refused.status_code == 403
    assert _seen(proven)["principal_kind"] == "owner-local"


@pytest.mark.anyio
async def test_a_proven_stamp_is_honoured_under_the_renamed_spelling(
    oauth_worker: _Harness,
) -> None:
    """A manager already on the new spelling still proves a request local."""
    token, _ = await _issue_local(oauth_worker)
    renamed = {
        "x-evermatter-internal-ingress": "local",
        "x-evermatter-internal-ingress-proof": KEY,
    }
    async with _doors(oauth_worker) as doors:
        proven = await _post_mcp(doors.worker, token, extra=renamed)

    assert _seen(proven)["principal_kind"] == "owner-local"


@pytest.mark.anyio
async def test_a_worker_its_manager_gave_no_proof_refuses_every_stamp(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(INGRESS_KEY_ENV, raising=False)
    monkeypatch.setattr(local_ingress, "_PROOF_KEY", None)
    public, local = _authorities(tmp_path)
    harness = _Harness(_probe_app(vault, auth=_oauth(public, local)), public, local)
    token, _ = await _issue_local(harness)
    async with _doors(harness) as doors:
        refused = await _post_mcp(doors.worker, token, extra={STAMP: "local", PROOF: KEY})
        empty = await _post_mcp(doors.worker, token, 2, extra={STAMP: "local", PROOF: ""})

    assert refused.status_code == 403
    assert empty.status_code == 403


@pytest.mark.anyio
async def test_the_worker_reapplies_the_door_rules_to_a_proven_stamp(
    oauth_worker: _Harness,
) -> None:
    token, _ = await _issue_local(oauth_worker)
    proven = {STAMP: "local", PROOF: KEY}
    async with _doors(oauth_worker) as doors:
        transit = await _post_mcp(doors.worker, token, extra={**proven, "cf-ray": "x"})
        origin = await _post_mcp(doors.worker, token, 2, extra={**proven, "origin": "null"})
        control = await doors.worker.post(
            "/control/promote", headers={**proven, "authorization": f"Bearer {token}"}
        )

    assert transit.status_code == 403
    assert origin.status_code == 403
    assert control.status_code == 404


# ---- R5: revocation reaches the local door -------------------------------------


@pytest.mark.anyio
async def test_revoking_a_local_session_or_all_sessions_closes_the_local_door(
    oauth_worker: _Harness,
) -> None:
    first, first_id = await _issue_local(oauth_worker, "home")
    second, _ = await _issue_local(oauth_worker, "codex")
    public_token = await _issue_public(oauth_worker)
    async with _doors(oauth_worker) as doors:
        assert (await _post_mcp(doors.local, first)).status_code == 200
        await oauth_worker.public_authority.tombstone(first_id, reason="operator-revocation")
        assert (await _post_mcp(doors.local, first, 2)).status_code == 401
        assert (await _post_mcp(doors.local, second, 3)).status_code == 200
        await oauth_worker.public_authority.replace_generation()
        assert (await _post_mcp(doors.local, second, 4)).status_code == 401
        assert (await _post_mcp(doors.public, public_token, 5)).status_code == 401


# ---- R3: health stays open; the store's outage is retryable ----------------------


@pytest.mark.anyio
async def test_health_needs_no_token_on_the_local_listener(oauth_worker: _Harness) -> None:
    async with _doors(oauth_worker) as doors:
        response = await doors.local.get("/health")
    assert response.status_code == 200


@pytest.mark.anyio
async def test_a_session_store_outage_is_a_retryable_503_not_an_open_door(
    vault: Path, tmp_path: Path, managed: pytest.MonkeyPatch
) -> None:
    class Down:
        async def validate(self, bearer: str) -> None:
            raise SessionStoreUnavailable("store down")

    public, local = _authorities(tmp_path)
    harness = _Harness(_probe_app(vault, auth=_oauth(public, Down())), public, local)
    token, _ = await _issue_local(harness)
    async with _doors(harness) as doors:
        response = await _post_mcp(doors.local, token)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


@pytest.mark.anyio
async def test_under_a_grant_the_proxy_accepts_only_that_exact_bearer(
    oauth_worker: _Harness,
) -> None:
    token, _ = await _issue_local(oauth_worker)
    public_token = await _issue_public(oauth_worker)
    proxy = _oauth(oauth_worker.public_authority, oauth_worker.local_authority)
    verifier = local_ingress.LocalCredentialVerifier(oauth_worker.local_authority)
    grant = await verifier.verify(token)
    assert grant is not None
    assert await verifier.verify(public_token) is None

    bound = local_ingress._GRANT.set(grant)
    try:
        assert await proxy.load_access_token(token) is grant.access_token
        assert await proxy.load_access_token(public_token) is None
    finally:
        local_ingress._GRANT.reset(bound)
    # Off local ingress the proxy validates exactly as before.
    public = await proxy.load_access_token(public_token)
    assert public is not None and public.claims["aud"] == AUDIENCE
    assert await proxy.load_access_token(token) is None


def test_a_worker_without_a_supervisor_socket_arms_no_gate(monkeypatch) -> None:
    class Fake:
        auth = None

    assert [m.cls for m in server.http_middleware(Fake())] == [
        server.AccessLogMiddleware,
        server.PrimeMcpSSEMiddleware,
    ]
    armed = server.http_middleware(Fake(), worker_socket=Path("/run/worker.sock"))
    assert armed[0].cls is local_ingress.LocalIngressMiddleware
    Fake.auth = object()
    # With an auth provider the gate lives in the provider's own middleware.
    assert local_ingress.LocalIngressMiddleware not in [
        m.cls for m in server.http_middleware(Fake(), worker_socket=Path("/run/worker.sock"))
    ]


# ---- R7 and R8: REST, /upload and logs through the real server -------------------


REST_KEY = "the-owner-rest-key"
UPLOAD_TOKEN = "the-static-upload-token"


@dataclass
class _RealWorker:
    app: Any
    local_token: str
    public_token: str


@pytest.fixture
def real_env(vault: Path, tmp_path: Path, managed: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    from fastmcp import settings

    from evermatter import server_transfer

    managed.setattr(server, "load_dotenv", lambda *a, **k: None)
    managed.setattr(settings, "home", tmp_path / "fastmcp-home")
    for name in ("EVERMATTER_OAUTH_STORAGE_URL", "EVERMATTER_WRITER_LEASE_URL"):
        managed.delenv(name, raising=False)
    for name, value in {
        "GITHUB_CLIENT_ID": "fixture-client",
        "GITHUB_CLIENT_SECRET": "fixture-secret",
        "EVERMATTER_GITHUB_USERNAME": "example-owner",
        "EVERMATTER_JWT_SIGNING_KEY": ROOT,
        "EVERMATTER_REST_API_KEY": REST_KEY,
        "EVERMATTER_UPLOAD_TOKEN": UPLOAD_TOKEN,
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(tmp_path / "writer-state"),
    }.items():
        managed.setenv(name, value)

    async def inline_threadpool(function, *args, **kwargs):
        return function(*args, **kwargs)

    managed.setattr(server_transfer, "run_in_threadpool", inline_threadpool)
    return managed


def _real_app(tmp_path: Path) -> Any:
    """The shipped server as a supervisor-owned worker builds it."""
    worker_socket = tmp_path / "worker.sock"
    mcp = server.build_server(require_auth=True, worker_socket=worker_socket)
    return mcp.http_app(
        middleware=server.http_middleware(mcp, worker_socket=worker_socket),
        stateless_http=True,
        json_response=True,
    )


@pytest.fixture
def real_worker(tmp_path: Path, real_env: pytest.MonkeyPatch) -> _RealWorker:
    import asyncio

    from evermatter import server_auth

    app = _real_app(tmp_path)
    identity = SessionIdentity(github_user_id=OWNER_ID, github_login="example-owner")

    async def issue() -> tuple[str, str]:
        local, _ = await server_auth.build_local_session_authority().issue(
            client_id="home", scopes=list(local_ingress.LOCAL_SCOPES), identity=identity
        )
        public, _ = await server_auth.build_session_authority(base_url=ISSUER).issue(
            client_id="remote-client", scopes=["exomem:read"], identity=identity
        )
        return local, public

    local_token, public_token = asyncio.run(issue())
    return _RealWorker(app=app, local_token=local_token, public_token=public_token)


@asynccontextmanager
async def _real_doors(worker: _RealWorker) -> AsyncIterator[_Doors]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=worker.app), base_url="http://worker"
    ) as upstream:
        ingress = ServiceIngress(ingress_key=KEY)
        ingress.resume(upstream)
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=LocalListener(ingress)), base_url=LOCAL_BASE
            ) as local,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=ingress), base_url=ISSUER) as public,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=worker.app), base_url=LOCAL_BASE
            ) as direct,
        ):
            yield _Doors(local=local, public=public, worker=direct)
        await ingress.aclose()


def _capture_rest_principal(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from evermatter import writer_lease

    kinds: list[str] = []

    def invoke(command: Any, *args: Any, **kwargs: Any) -> dict[str, str]:
        kinds.append(principal_module.effective_principal().principal_kind)
        return {"ok": "yes"}

    monkeypatch.setattr(writer_lease, "invoke_command", invoke)
    return kinds


@pytest.mark.anyio
async def test_rest_accepts_the_local_token_only_on_local_ingress_as_owner_local(
    real_worker: _RealWorker, managed: pytest.MonkeyPatch
) -> None:
    kinds = _capture_rest_principal(managed)
    local_auth = {"authorization": f"Bearer {real_worker.local_token}"}
    async with _real_doors(real_worker) as doors:
        local = await doors.local.post("/api/ask_memory", headers=local_auth, json={"query": "x"})
        key_on_local = await doors.local.post(
            "/api/ask_memory", headers={"authorization": f"Bearer {REST_KEY}"}, json={"query": "x"}
        )
        local_on_public = await doors.public.post(
            "/api/ask_memory", headers=local_auth, json={"query": "x"}
        )
        key_on_public = await doors.public.post(
            "/api/ask_memory", headers={"authorization": f"Bearer {REST_KEY}"}, json={"query": "x"}
        )

    assert local.status_code == 200, local.text
    assert key_on_local.status_code == 401
    assert local_on_public.status_code == 401
    assert key_on_public.status_code == 200, key_on_public.text
    assert kinds == ["owner-local", "owner"]


@pytest.mark.anyio
async def test_rest_on_local_ingress_does_not_need_the_rest_key_configured(
    real_worker: _RealWorker, managed: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    managed.delenv("EVERMATTER_REST_API_KEY")
    # The facade reads the key when it registers its routes; rebuild without it.
    real_worker.app = _real_app(tmp_path)
    kinds = _capture_rest_principal(managed)
    async with _real_doors(real_worker) as doors:
        local = await doors.local.post(
            "/api/ask_memory",
            headers={"authorization": f"Bearer {real_worker.local_token}"},
            json={"query": "x"},
        )
        public = await doors.public.post(
            "/api/ask_memory", headers={"authorization": f"Bearer {REST_KEY}"}, json={"query": "x"}
        )
    assert local.status_code == 200, local.text
    assert public.status_code == 503
    assert kinds == ["owner-local"]


@pytest.mark.anyio
async def test_signed_rest_withholds_a_settlement_refusal_after_issuer_failure(
    real_worker: _RealWorker, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from evermatter import (
        auth_sessions,
        write_intake,
        write_intake_kept,
        write_intake_redeem,
        writer_lease,
    )

    identifier = "c" * 32
    ref = write_intake.ref_for(identifier)
    prepare_outage = issuer_unreadable = seeded = marked_refusal = False
    revalidate = auth_sessions.origin_login_state_sync
    reaches = write_intake_redeem.reaches
    invoke = writer_lease.invoke_command

    def authority(who, *, require_owner=False):
        if issuer_unreadable and require_owner:
            return auth_sessions.OriginLogin.UNREADABLE
        return revalidate(who, require_owner=require_owner)

    def check_reach(*args, **kwargs):
        nonlocal issuer_unreadable
        permitted = reaches(*args, **kwargs)
        if prepare_outage:
            issuer_unreadable = True
        return permitted

    def seed_and_settle(command, vault, *args, **kwargs):
        nonlocal seeded, issuer_unreadable
        if marked_refusal:
            write_intake.require_receipt_release(principal_module.effective_principal())
            issuer_unreadable = True
            raise write_intake_kept.held_read_first_refusal("Fixture note", ref=ref)
        if command.name == "triage_memory" and not seeded:
            caller = principal_module.effective_principal()
            with write_intake._write(vault, create=True) as database:
                database.execute(
                    "INSERT INTO intake (id, command, principal, state, kept_custody, error_code, "
                    "accepted_at, updated_at, next_attempt_at) VALUES (?, 'remember', ?, 'kept', 1, 'SCHEMA_ENUM', 1, 1, 1)",
                    (identifier, json.dumps(write_intake.principal_record(caller))),
                )
            seeded = True
        return invoke(command, vault, *args, **kwargs)

    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", authority)
    monkeypatch.setattr(write_intake_redeem, "reaches", check_reach)
    monkeypatch.setattr(writer_lease, "invoke_command", seed_and_settle)

    async with _real_doors(real_worker) as doors:
        headers = {"authorization": f"Bearer {real_worker.local_token}"}

        async def settle(selected):
            response = await doors.local.post("/api/triage_memory", headers=headers, json={
                "ref": selected, "action": "settle", "outcome": "superseded", "why": "Check the earlier save.",
            })
            assert selected not in response.text
            return {key: value for key, value in response.json()["error"].items() if key != "request_id"}

        assert (await settle(ref))["code"] == "KEPT_SAVE_NOT_UNKNOWN"
        missing_ref = write_intake.ref_for("f" * 32)
        assert (await settle(missing_ref))["code"] == "QUEUED_WRITE_NOT_FOUND"
        prepare_outage = True
        existing = await settle(ref)
        assert issuer_unreadable
        issuer_unreadable = False
        missing = await settle(missing_ref)
        assert existing == missing
        assert missing["code"] == "AUTHORIZATION_SESSION_UNAVAILABLE"

        # A regular receipt refusal can carry details even when it did not originate in settlement.
        issuer_unreadable = False
        marked_refusal = True
        assert await settle(ref) == missing


@pytest.mark.anyio
async def test_signed_rest_checks_receipt_authority_at_delivery(
    real_worker: _RealWorker, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import json
    import threading

    from anyio import to_thread

    from evermatter import (
        auth_sessions,
        latency_watch,
        metrics,
        server_rest,
        write_intake,
        write_intake_access,
        writer_lease,
    )

    identifier = "c" * 32
    ref = write_intake.ref_for(identifier)
    unreadable = revoked = seeded = False
    withhold_lookup = False
    withhold_delivery = revoke_delivery = False
    # One round per lookup: the answer for a login that cannot be verified is under test, not the repeat.
    monkeypatch.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 0)
    dispatched = []
    revalidate = auth_sessions.origin_login_state_sync
    lookup_sequence = write_intake._exact_reference_sequence

    def authority(who, *, require_owner=False):
        if unreadable and require_owner:
            return auth_sessions.OriginLogin.UNREADABLE
        if revoked and require_owner:
            return auth_sessions.OriginLogin.NOT_VALID
        return revalidate(who, require_owner=require_owner)

    def completed_read(_command, vault, *, ref, **_kwargs):
        nonlocal seeded, unreadable, revoked
        dispatched.append(ref)
        caller = principal_module.effective_principal()
        if not seeded:
            with write_intake._write(vault, create=True) as database:
                database.execute(
                    "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at) "
                    "VALUES (?, 'remember', ?, 'queued', 1, 1, 1)",
                    (identifier, json.dumps(write_intake.principal_record(caller))),
                )
            seeded = True
        try:
            return write_intake.read(vault, ref=ref, principal=caller)
        finally:
            if withhold_delivery:
                unreadable = True
            if revoke_delivery:
                revoked = True

    def locate_receipt(*args):
        nonlocal unreadable
        sequence = lookup_sequence(*args)
        if withhold_lookup:
            unreadable = True
        return sequence

    app = real_worker.app
    sent_bodies = []
    counters_after_send = []
    observer_entered = threading.Event()
    release_observer = threading.Event()
    failure_log_entered = threading.Event()
    release_failure_log = threading.Event()
    refusal_observed = threading.Event()
    failure_logged_after_send = []
    refusal_observed_after_send = []
    inc_counter, observe = metrics.inc_counter, latency_watch.observe
    log_failure = server_rest._log_rest_failure

    async def watch_receipt_send(scope, receive, send):
        async def capture(message):
            await send(message)
            if message["type"] == "http.response.body" and message.get("body"):
                sent_bodies.append(json.loads(message["body"]))

        await app(scope, receive, capture)

    def count_success(name, labels=None, value=1):
        if name == "evermatter_tool_calls_total" and labels == {"tool": "review_memory", "outcome": "success"}:
            counters_after_send.append(bool(sent_bodies))
        inc_counter(name, labels, value)

    def observe_receipt(**fields):
        if (fields["surface"], fields["tool"]) == ("rest", "review_memory"):
            if fields["outcome"] == "ok":
                observer_entered.set()
                release_observer.wait(3)
            elif fields["outcome"] == "refused":
                refusal_observed_after_send.append(bool(sent_bodies))
                refusal_observed.set()
        observe(**fields)

    def block_failure_log(**fields):
        failure_logged_after_send.append(bool(sent_bodies))
        failure_log_entered.set()
        release_failure_log.wait(3)
        log_failure(**fields)

    real_worker.app = watch_receipt_send
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", authority)
    monkeypatch.setattr(latency_watch, "observe", observe_receipt)
    monkeypatch.setattr(metrics, "inc_counter", count_success)
    monkeypatch.setattr(server_rest, "_log_rest_failure", block_failure_log)
    monkeypatch.setattr(writer_lease, "invoke_command", completed_read)
    monkeypatch.setattr(write_intake, "_exact_reference_sequence", locate_receipt)
    async with _real_doors(real_worker) as doors:
        async def poll(selected):
            return await doors.local.post("/api/review_memory", headers={
                "authorization": f"Bearer {real_worker.local_token}",
            }, json={"mode": "queued-write", "ref": selected})

        polling = asyncio.create_task(poll(ref))
        try:
            assert await asyncio.to_thread(observer_entered.wait, 5)
            assert counters_after_send == [True]
            assert sent_bodies[0]["data"]["queued_write"]["ref"] == ref
            assert to_thread.current_default_thread_limiter().borrowed_tokens == 0
            response = await asyncio.wait_for(asyncio.shield(polling), timeout=2)
        finally:
            release_observer.set()
            await polling
        assert response.json() == sent_bodies[0]
        sent_bodies.clear()
        unreadable = True
        polling = asyncio.create_task(poll(ref))
        try:
            assert await asyncio.to_thread(failure_log_entered.wait, 5)
            assert failure_logged_after_send == [True]
            assert sent_bodies[0]["error"]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
            assert to_thread.current_default_thread_limiter().borrowed_tokens == 0
            present = await asyncio.wait_for(asyncio.shield(polling), timeout=2)
        finally:
            release_failure_log.set()
            await polling
        assert await asyncio.to_thread(refusal_observed.wait, 5)
        assert refusal_observed_after_send == [True]
        missing_ref = write_intake.ref_for("d" * 32)
        missing = await poll(missing_ref)
        assert dispatched == [ref]
        # Fail the issuer after the lookup located its row, then at the final check.
        withheld = []
        withhold_lookup = True
        for selected in (ref, missing_ref):
            unreadable = False
            withheld.append(await poll(selected))
        withhold_lookup = False
        withhold_delivery = True
        for selected in (ref, missing_ref):
            unreadable = False
            withheld.append(await poll(selected))
        withhold_delivery, revoke_delivery = False, True
        for selected in (ref, missing_ref):
            unreadable = revoked = False
            withheld.append(await poll(selected))
    assert dispatched == [ref, ref, missing_ref, ref, missing_ref, ref, missing_ref]
    assert present.status_code == missing.status_code and present.json() == missing.json()
    assert present.json()["error"]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
    # An unreadable issuer refuses retryably and a revoked login as missing, alike for both refs.
    for pair, code in ((withheld[:2], "QUEUED_WRITE_STATUS_UNAVAILABLE"),
                       (withheld[2:4], "QUEUED_WRITE_STATUS_UNAVAILABLE"),
                       (withheld[4:], "QUEUED_WRITE_NOT_FOUND")):
        first = (pair[0].status_code, pair[0].text)
        assert {(late.status_code, late.text) for late in pair} == {first}
        assert pair[0].json()["error"]["code"] == code
    assert all(ref not in late.text for late in (present, *withheld))


@pytest.mark.anyio
@pytest.mark.parametrize("revoke_during", [
    "observer", "render", "boundary", "exact-boundary", "body", "lifecycle", "policy-rollback", "send",
])
async def test_signed_rest_receipts_use_live_authority_and_send_before_telemetry(
    real_worker: _RealWorker, vault: Path, monkeypatch: pytest.MonkeyPatch, revoke_during: str,
) -> None:
    import asyncio
    import json
    import threading

    from evermatter import (
        access,
        auth_sessions,
        latency_watch,
        server_rest,
        write_intake,
        write_intake_access,
        writer_lease,
    )
    from evermatter.governance import connector_boundary, lifecycle
    from evermatter.governance.authorization_transport import submit_exact_observation

    identifier = "c" * 32
    ref = write_intake.ref_for(identifier)
    revoked, observing, resume_observer = threading.Event(), threading.Event(), threading.Event()
    rendered = threading.Event()
    sending, resume_send = asyncio.Event(), asyncio.Event()
    detail_prepared = threading.Event()
    bodies = []
    render, observe = server_rest.RestJSONResponse.render, latency_watch.observe
    revalidate = auth_sessions.origin_login_state_sync
    release_view = connector_boundary.release_view
    access_file = access.access_config_path(vault)
    restricted = "excluded: ['Unrelated/**']\n"
    if revoke_during == "policy-rollback":
        access_file.write_text(restricted, encoding="utf-8")

    def authority(who, *, require_owner=False):
        if require_owner and revoked.is_set():
            return auth_sessions.OriginLogin.NOT_VALID
        return revalidate(who, require_owner=require_owner)

    def read_receipts(_command, vault, **kwargs):
        if revoke_during == "policy-rollback":
            access_file.write_text("excluded: []\n", encoding="utf-8")
        caller = principal_module.effective_principal()
        with write_intake._write(vault, create=True) as database:
            assert write_intake_access.ensure_index(database)
            database.execute(
                "INSERT OR IGNORE INTO intake "
                "(id, command, principal, state, accepted_at, updated_at, next_attempt_at, arguments) "
                "VALUES (?, 'remember', ?, 'queued', 1, 1, 1, ?)",
                (identifier, json.dumps(write_intake.principal_record(caller)), '{"title":"Prior fixture detail"}'),
            )
        return write_intake.read(vault, ref=kwargs.get("ref"), principal=caller)

    def render_list(response, content):
        if ref in json.dumps(content):
            rendered.set()
        if revoke_during == "render" and rendered.is_set():
            revoked.set()
        if revoke_during == "lifecycle" and ref in json.dumps(content):
            marker_dir = lifecycle._tombstone_root(vault)
            marker_dir.mkdir(parents=True, exist_ok=True)
            (marker_dir / "fixture.json").write_text("{}", encoding="utf-8")
        if revoke_during == "policy-rollback" and "Prior fixture detail" in json.dumps(content):
            detail_prepared.set()
            access_file.write_text(restricted, encoding="utf-8")
        return render(response, content)

    def host_identity(vault, caller):
        if revoke_during in {"boundary", "exact-boundary"} and rendered.is_set():
            revoked.set()
        return release_view(vault, caller)

    def observe_list(**fields):
        if ((fields["surface"], fields["tool"]) == ("rest", "review_memory")
                and revoke_during != "send" and not observing.is_set()):
            revoked.set()
            observing.set()
            resume_observer.wait(4)
        observe(**fields)

    app = real_worker.app

    async def watch_send(scope, receive, send):
        async def capture(message):
            if revoke_during == "send" and b'"items"' in message.get("body", b""):
                sending.set()
                await resume_send.wait()
            await send(message)
            if message["type"] == "http.response.body" and message.get("body"):
                bodies.append((json.loads(message["body"]), bool(write_intake_access._ACTIVE_RELEASE_LOGINS)))

        await app(scope, receive, capture)

    real_worker.app = watch_send
    monkeypatch.setattr(writer_lease, "invoke_command", read_receipts)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", authority)
    monkeypatch.setattr(server_rest.RestJSONResponse, "render", render_list)
    monkeypatch.setattr(connector_boundary, "release_view", host_identity)
    monkeypatch.setattr(latency_watch, "observe", observe_list)
    async with _real_doors(real_worker) as doors:
        exact = revoke_during in {"exact-boundary", "body", "lifecycle", "policy-rollback"}
        arguments = {"mode": "queued-write"}
        if exact:
            arguments["ref"] = ref

        async def poll(call_arguments=None):
            headers = {
                "authorization": f"Bearer {real_worker.local_token}",
            }
            if revoke_during == "body":
                async def body_chunks():
                    packed = json.dumps(arguments).encode()
                    yield packed[:1]
                    await asyncio.sleep(write_intake_access._REFERENCE_RESPONSE_SECONDS + 0.1)
                    yield packed[1:]

                return await doors.local.post("/api/review_memory", headers=headers, content=body_chunks())
            return await doors.local.post("/api/review_memory", headers=headers, json=call_arguments or arguments)

        polling = asyncio.create_task(poll())
        try:
            if revoke_during == "send":
                await asyncio.wait_for(sending.wait(), timeout=3)
                same_login = await asyncio.wait_for(poll({**arguments, "ref": ref}), timeout=3)
                assert same_login.json().get("data", {}).get("queued_write", {}).get("ref") == ref, same_login.text
                assert not polling.done()
                resume_send.set()
                assert (await polling).json()["data"]["items"][0]["ref"] == ref
                return
            assert await asyncio.to_thread(observing.wait, 5)
            assert bodies and rendered.is_set()
            if not exact:
                assert not bodies[0][1], "the selected body must no longer hold an issuer slot"
            initial = await asyncio.wait_for(asyncio.shield(polling), timeout=2)
            if revoke_during == "body":
                assert initial.json()["data"]["queued_write"]["ref"] == ref
            elif exact:
                assert initial.json()["error"]["code"] == "QUEUED_WRITE_NOT_FOUND"
                assert ref not in initial.text
                if revoke_during == "policy-rollback":
                    assert detail_prepared.is_set()
            elif revoke_during != "observer":
                assert initial.json()["error"]["code"] == "AUTHORIZATION_SESSION_UNAVAILABLE"
                assert ref not in initial.text
            else:
                assert initial.json()["data"]["items"][0]["ref"] == ref
                refused = await asyncio.wait_for(poll(), timeout=2)
                assert refused.json()["success"] is False and ref not in refused.text
        finally:
            resume_send.set()
            resume_observer.set()
            await polling
            drained = threading.Event()
            submit_exact_observation(drained.set)
            assert await asyncio.to_thread(drained.wait, 5)


@pytest.mark.anyio
@pytest.mark.parametrize("has_rule", [False, True], ids=["no rule", "another folder closed"])
async def test_a_signed_login_reads_a_wrong_save_only_while_the_vault_has_no_rule(
    real_worker: _RealWorker, vault: Path, monkeypatch: pytest.MonkeyPatch, has_rule: bool,
) -> None:
    """Defect: a chat that signed in reads the text of a wrong save under a rule of the vault, learns from the refusal that there is
    such a save, or is never told that the machine of the service still shows and closes it."""
    import json

    from _public_call import public_call
    from test_write_intake_settle import _wrong_save

    from evermatter import write_intake_access
    from evermatter.save_findings import ref_for

    monkeypatch.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 0)
    token, ref = _wrong_save(vault)
    if has_rule:
        (vault / "Knowledge Base" / "_access.yaml").write_text("excluded:\n  - Elsewhere\n", encoding="utf-8")
    bearer = {"authorization": f"Bearer {real_worker.local_token}"}

    async def asked(doors: _Doors, selected: str) -> list[dict]:
        arguments = {"mode": "queued-write", "ref": selected}
        rest = await doors.local.post("/api/review_memory", headers=bearer, json=arguments)
        name, arguments = public_call("review_memory", arguments)
        request = _mcp_body(1)
        request["params"].update(name=name, arguments=arguments)
        mcp = await doors.local.post("/mcp", headers=bearer | {
            "accept": "application/json, text/event-stream", "mcp-protocol-version": PROTOCOL_VERSION,
            "mcp-method": "tools/call", "mcp-name": name}, json=request)
        return [rest.json(), mcp.json()]

    app = real_worker.app
    async with app.router.lifespan_context(app), _real_doors(real_worker) as doors:
        present, missing = await asked(doors, ref), await asked(doors, ref_for("0" * 32))

    for answer, none in zip(present, missing, strict=True):
        assert "QUEUED_WRITE_NOT_FOUND" in json.dumps(none) and "evermatter save-core seen" in json.dumps(none)
        assert ("The north meadow floods in spring." in json.dumps(answer)) is not has_rule
        if has_rule:
            assert answer == none and token not in json.dumps(answer)


@pytest.mark.anyio
async def test_signed_rest_names_an_unsettled_save_on_every_reply_while_a_writer_holds_the_store(
    real_worker: _RealWorker, vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    import sqlite3
    import time

    from evermatter import write_intake, write_intake_access, writer_lease

    identifier = "c" * 32
    holder: sqlite3.Connection | None = None
    record = None

    def save_with_unsettled(_command, vault, **_kwargs):
        nonlocal holder, record
        if record is None:
            record = write_intake.principal_record(principal_module.effective_principal())
            # A save that failed just now: a reply leaves out one that failed a week ago.
            now = time.time()
            with write_intake._write(vault, create=True) as database:
                assert write_intake_access.ensure_index(database)
                database.execute(
                    "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at) "
                    "VALUES (?, 'remember', ?, 'failed', ?, ?, 1)",
                    (identifier, json.dumps(record), now, now),
                )
            # Naming an unsettled save only reads, so a writer that holds the store delays no reply.
            holder = sqlite3.connect(write_intake.store_path(vault), check_same_thread=False)
            holder.execute("BEGIN IMMEDIATE")
        return write_intake.with_unsettled_writes(
            vault, {"success": True, "user_summary": "Saved."}, scopes=write_intake_access.scopes(record),
        )

    monkeypatch.setattr(writer_lease, "invoke_command", save_with_unsettled)
    async with _real_doors(real_worker) as doors:
        async def save(title):
            response = await doors.local.post("/api/remember", headers={
                "authorization": f"Bearer {real_worker.local_token}",
            }, json={"note_type": "insight", "title": title, "content": "Example content"})
            assert response.status_code == 200, response.text
            return response.json()["data"]

        try:
            for title in ("First fixture save", "Second fixture save", "Third fixture save"):
                unsettled = (await save(title))["unsettled_writes"]
                assert [item["ref"] for item in unsettled["saves"]] == [write_intake.ref_for(identifier)]
                assert unsettled["failed"] == 1
        finally:
            if holder is not None:
                holder.rollback()
                holder.close()


@pytest.mark.anyio
@pytest.mark.parametrize(("exists", "sink", "exact"), [
    (exists, sink, True) for exists in (True, False) for sink in ("authorization", "trace", "ledger", "command")
] + [(True, sink, False) for sink in ("authorization", "trace", "ledger", "command")])
async def test_signed_mcp_receipt_reply_does_not_wait_for_diagnostics(
    real_worker: _RealWorker, monkeypatch: pytest.MonkeyPatch, exists: bool, sink: str, exact: bool,
) -> None:
    import asyncio
    import json
    import threading

    from _public_call import public_call
    from anyio import to_thread

    from evermatter import (
        auth_sessions,
        call_ledger,
        log_events,
        write_intake,
        write_intake_access,
        writer_lease,
    )
    from evermatter.governance import authorization_transport

    identifier = "c" * 32
    ref = write_intake.ref_for(identifier)
    observer_entered = threading.Event()
    release_observer = threading.Event()
    observer_finished = threading.Event()
    authorization_observed = threading.Event()
    phases = []
    ledger_outcomes = []

    def read_receipt(_command, vault, *, ref=None, **_kwargs):
        caller = principal_module.effective_principal()
        if exists:
            with write_intake._write(vault, create=True) as database:
                if not exact:
                    assert write_intake_access.ensure_index(database)
                database.execute(
                    "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at) "
                    "VALUES (?, 'remember', ?, ?, 1, 1, 1)",
                    (identifier, json.dumps(write_intake.principal_record(caller)), "applied" if exact else "queued"),
                )
        return write_intake.read(vault, ref=ref, principal=caller)

    def block(function, *args, **kwargs):
        observer_entered.set()
        release_observer.wait(5)
        try:
            return function(*args, **kwargs)
        finally:
            observer_finished.set()

    observe = authorization_transport._observe_authorization

    def observe_authorization(request_id, phase, entry_ms, post_ms):
        phases.append(phase)
        try:
            if sink == "authorization":
                block(observe, request_id, phase, entry_ms, post_ms)
            else:
                observe(request_id, phase, entry_ms, post_ms)
        finally:
            authorization_observed.set()

    monkeypatch.setattr(authorization_transport, "_observe_authorization", observe_authorization)
    # The sinks are under test. An instant login recheck keeps a loaded runner from spending its allowance first.
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, *, require_owner=False: auth_sessions.OriginLogin.VALID)
    if sink == "trace":
        log_info = server._call_log.info

        def trace(message, *args, **kwargs):
            if "tool=review_memory " in message:
                return block(log_info, message, *args, **kwargs)
            return log_info(message, *args, **kwargs)

        monkeypatch.setattr(server._call_log, "info", trace)
    elif sink == "ledger":
        record_call = call_ledger.record_call

        def ledger(**fields):
            if fields["tool"] == "review_memory":
                ledger_outcomes.append((fields["principal_kind"], fields["outcome"]))
                return block(record_call, **fields)
            return record_call(**fields)

        monkeypatch.setattr(call_ledger, "record_call", ledger)
    elif sink == "command":
        log_event = log_events.log_event

        def command_event(logger, level, event, **kwargs):
            if event in {"tool_success", "tool_failure"} and kwargs["fields"]["tool"] == "review_memory":
                return block(log_event, logger, level, event, **kwargs)
            return log_event(logger, level, event, **kwargs)

        monkeypatch.setattr(log_events, "log_event", command_event)

    monkeypatch.setattr(writer_lease, "invoke_command", read_receipt)
    arguments = {"mode": "queued-write"}
    if exact:
        arguments["ref"] = ref
    name, arguments = public_call("review_memory", arguments)
    request = _mcp_body(1)
    request["params"].update(name=name, arguments=arguments)
    app = real_worker.app
    async with app.router.lifespan_context(app), _real_doors(real_worker) as doors:
        polling = asyncio.create_task(doors.local.post("/mcp", headers={
            "authorization": f"Bearer {real_worker.local_token}",
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": PROTOCOL_VERSION,
            "mcp-method": "tools/call",
            "mcp-name": name,
        }, json=request))
        try:
            assert await asyncio.to_thread(observer_entered.wait, 5)
            response = await asyncio.wait_for(asyncio.shield(polling), timeout=3)
            assert not observer_finished.is_set()
            assert to_thread.current_default_thread_limiter().borrowed_tokens == 0
        finally:
            release_observer.set()
            await polling
            assert await asyncio.to_thread(authorization_observed.wait, 5)

    assert response.status_code == 200, response.text
    result = response.json()["result"]["structuredContent"]
    if not exact:
        assert result["items"][0]["ref"] == ref
    elif exists:
        assert result["queued_write"]["ref"] == ref
    else:
        assert result["error"]["code"] == "QUEUED_WRITE_NOT_FOUND"
    assert phases == ["complete" if exists else "refused"]
    if sink == "ledger":
        assert ledger_outcomes == [("owner-local", "ok" if exists else "refused")]


@pytest.mark.anyio
@pytest.mark.parametrize("same_client", [False, True])
async def test_slow_signed_counts_leave_capacity_for_an_unrelated_exact_receipt(
    real_worker: _RealWorker, monkeypatch: pytest.MonkeyPatch, same_client: bool,
) -> None:
    import asyncio
    import json
    import threading
    from queue import Queue

    from evermatter import server_auth, write_intake, writer_lease

    authority = server_auth.build_local_session_authority()
    identity = SessionIdentity(github_user_id=OWNER_ID, github_login="example-owner")
    competing = []
    for i in range(2 if same_client else 4):
        token, _ = await authority.issue(
            client_id="home" if same_client else f"competing-{i}",
            scopes=list(local_ingress.LOCAL_SCOPES), identity=identity,
        )
        competing.append(token)

    identifier = "c" * 32
    ref = write_intake.ref_for(identifier)
    resume_counts = threading.Event()
    snapshots: Queue[str] = Queue()

    def invoke(command, vault, **kwargs):
        caller = principal_module.effective_principal()
        if command.name == "coordination_status":
            counts = write_intake.status(vault, principal=caller)
            if counts["state"] == "unknown":
                assert counts == {"state": "unknown"}
            snapshots.put(counts["state"])
            if counts["state"] == "ready":
                resume_counts.wait(8)
            return {"write_intake": counts, "other_status": "kept"}
        with write_intake._write(vault, create=True) as database:
            database.execute(
                "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at) "
                "VALUES (?, 'remember', ?, 'applied', 1, 1, 1)",
                (identifier, json.dumps(write_intake.principal_record(caller))),
            )
        return write_intake.read(vault, ref=kwargs["ref"], principal=caller)

    monkeypatch.setattr(writer_lease, "invoke_command", invoke)
    async with _real_doors(real_worker) as doors:
        requests, states = [], []
        try:
            for token in competing:
                requests.append(asyncio.create_task(doors.local.post("/api/coordination_status", headers={
                    "authorization": f"Bearer {token}",
                }, json={})))
                states.append(await asyncio.to_thread(snapshots.get, True, 5))
            response = await asyncio.wait_for(doors.local.post("/api/review_memory", headers={
                "authorization": f"Bearer {real_worker.local_token}",
            }, json={"mode": "queued-write", "ref": ref}), timeout=3)
            assert response.json().get("data", {}).get("queued_write", {}).get("ref") == ref, response.text
            assert states.count("ready") == len(competing) - 1
        finally:
            resume_counts.set()
            count_responses = await asyncio.gather(*requests)

    assert {"state": "unknown"} in [reply.json()["data"]["write_intake"] for reply in count_responses]
    # Unknown counts replace only their own key; the rest of the status survives.
    assert all(reply.json()["data"]["other_status"] == "kept" for reply in count_responses)


@pytest.mark.anyio
@pytest.mark.parametrize("withhold", [False, True])
async def test_exact_receipt_traces_final_authority_with_request_workers_exhausted(
    real_worker: _RealWorker, monkeypatch: pytest.MonkeyPatch, withhold: bool,
) -> None:
    import asyncio
    import json
    import threading

    from _public_call import public_call
    from anyio import to_thread

    from evermatter import (
        auth_sessions,
        call_ledger,
        metrics,
        write_intake,
        write_intake_access,
        write_intake_notice,
        writer_lease,
    )
    from evermatter.governance.authorization_transport import submit_exact_observation

    identifier = "c" * 32
    ref = write_intake.ref_for(identifier)
    normal_workers = to_thread.current_default_thread_limiter()
    borrower = object()
    acquired = False
    candidate_prepared = threading.Event()
    outcomes, counters = [], []
    classify = write_intake.authoritative_reference_request
    login_state = auth_sessions.origin_login_state_sync
    record_call, inc_counter = call_ledger.record_call, metrics.inc_counter

    def occupy_workers_after_authentication(*args):
        nonlocal acquired
        exact = classify(*args)
        if exact and not acquired:
            normal_workers.acquire_on_behalf_of_nowait(borrower)
            acquired = True
        return exact

    def issuer(who, *, require_owner=False):
        if withhold and require_owner and candidate_prepared.is_set():
            return auth_sessions.OriginLogin.UNREADABLE
        return login_state(who, require_owner=require_owner)

    def read_receipt(_command, vault, *, ref, **_kwargs):
        assert write_intake.drainer_for(vault) is not None
        caller = principal_module.effective_principal()
        with write_intake._write(vault, create=True) as database:
            database.execute(
                "INSERT INTO intake (id, command, principal, state, accepted_at, updated_at, next_attempt_at) "
                "VALUES (?, 'remember', ?, 'applied', 1, 1, 1)",
                (identifier, json.dumps(write_intake.principal_record(caller))),
            )
        result = write_intake.read(vault, ref=ref, principal=caller)
        candidate_prepared.set()
        return result

    def observe_ledger(**fields):
        if fields["tool"] == "review_memory":
            outcomes.append((fields["outcome"], fields["error_code"]))
        return record_call(**fields)

    def observe_counter(name, labels=None, value=1):
        if name == "evermatter_tool_calls_total" and labels.get("tool") == "review_memory":
            counters.append(labels["outcome"])
        inc_counter(name, labels, value)

    # One round: this test's issuer stays unreadable, and the request has 3 s.
    monkeypatch.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 0)
    monkeypatch.setattr(write_intake, "authoritative_reference_request", occupy_workers_after_authentication)
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync", issuer)
    monkeypatch.setattr(writer_lease, "invoke_command", read_receipt)
    monkeypatch.setattr(write_intake_notice, "save_notice", lambda *_args: "One unresolved save")
    monkeypatch.setattr(call_ledger, "record_call", observe_ledger)
    monkeypatch.setattr(metrics, "inc_counter", observe_counter)
    name, arguments = public_call("review_memory", {"mode": "queued-write", "ref": ref})
    request = _mcp_body(1)
    request["params"].update(name=name, arguments=arguments)
    app = real_worker.app
    async with app.router.lifespan_context(app), _real_doors(real_worker) as doors:
        original_tokens = normal_workers.total_tokens
        normal_workers.total_tokens = 1
        try:
            response = await asyncio.wait_for(doors.local.post("/mcp", headers={
                "authorization": f"Bearer {real_worker.local_token}",
                "accept": "application/json, text/event-stream",
                "mcp-protocol-version": PROTOCOL_VERSION,
                "mcp-method": "tools/call",
                "mcp-name": name,
            }, json=request), timeout=3)
            assert normal_workers.borrowed_tokens == 1
            assert candidate_prepared.is_set()
        finally:
            if acquired:
                normal_workers.release_on_behalf_of(borrower)
            normal_workers.total_tokens = original_tokens
        drained = threading.Event()
        submit_exact_observation(drained.set)
        assert await asyncio.to_thread(drained.wait, 5)

    assert response.status_code == 200, response.text
    result = response.json()["result"]["structuredContent"]
    assert "save_notice" not in result
    if withhold:
        # The final check could not read the issuer, so the lookup refuses retryably.
        assert result["error"]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
        assert ref not in response.text
        assert outcomes == [("refused", "QUEUED_WRITE_STATUS_UNAVAILABLE")]
        assert counters == ["failure"]
    else:
        assert result["queued_write"]["ref"] == ref
        assert outcomes == [("ok", None)]
        assert counters == ["success"]


@pytest.mark.anyio
async def test_an_ordinary_ledger_wait_cannot_delay_an_exact_refusal(
    real_worker: _RealWorker, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import threading

    from _public_call import public_call

    from evermatter import auth_sessions, call_ledger, write_intake, writer_lease
    from evermatter.governance.authorization_transport import submit_exact_observation

    # The ledger wait is under test. An instant login recheck keeps a loaded runner from spending its allowance first.
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, *, require_owner=False: auth_sessions.OriginLogin.VALID)
    first_ref = write_intake.ref_for("c" * 32)
    target_ref = write_intake.ref_for("d" * 32)
    ledger_held = threading.Event()
    release_ledger = threading.Event()
    target_dispatched = threading.Event()
    ordinary_reached_ledger = threading.Event()
    # A thread releases the fault even when the regression freezes the event loop.
    rescue = threading.Timer(3, release_ledger.set)
    rescue.daemon = True
    append_row, record_call = call_ledger.append_row, call_ledger.record_call

    def block_first_append(row, **kwargs):
        if row["tool"] == "review_memory" and not ledger_held.is_set():
            assert call_ledger._lock.locked()
            ledger_held.set()
            release_ledger.wait(7)
        return append_row(row, **kwargs)

    def observe_ordinary_ledger(**fields):
        if fields["tool"] == "ask_memory":
            ordinary_reached_ledger.set()
            rescue.start()
        return record_call(**fields)

    def invoke(command, vault, **kwargs):
        if command.name == "ask_memory":
            return {"answer": "synthetic"}
        ref = kwargs["ref"]
        if ref == target_ref:
            target_dispatched.set()
        return write_intake.read(vault, ref=ref, principal=principal_module.effective_principal())

    monkeypatch.setattr(call_ledger, "append_row", block_first_append)
    monkeypatch.setattr(call_ledger, "record_call", observe_ordinary_ledger)
    monkeypatch.setattr(writer_lease, "invoke_command", invoke)
    app = real_worker.app
    async with app.router.lifespan_context(app), _real_doors(real_worker) as doors:
        async def call(request_id, tool, arguments):
            name, arguments = public_call(tool, arguments)
            request = _mcp_body(request_id)
            request["params"].update(name=name, arguments=arguments)
            response = await doors.local.post("/mcp", headers={
                "authorization": f"Bearer {real_worker.local_token}",
                "accept": "application/json, text/event-stream",
                "mcp-protocol-version": PROTOCOL_VERSION,
                "mcp-method": "tools/call",
                "mcp-name": name,
            }, json=request)
            return response.json()["result"]["structuredContent"]

        pending = []
        try:
            first = await call(1, "review_memory", {"mode": "queued-write", "ref": first_ref})
            assert first["error"]["code"] == "QUEUED_WRITE_NOT_FOUND"
            assert await asyncio.to_thread(ledger_held.wait, 5)
            target = asyncio.create_task(call(2, "review_memory", {"mode": "queued-write", "ref": target_ref}))
            pending.append(target)
            assert await asyncio.to_thread(target_dispatched.wait, 5)
            ordinary = asyncio.create_task(call(3, "ask_memory", {"query": "synthetic question"}))
            pending.append(ordinary)
            assert (await target)["error"]["code"] == "QUEUED_WRITE_NOT_FOUND"
            assert ordinary_reached_ledger.is_set()
            assert not release_ledger.is_set()
        finally:
            release_ledger.set()
            rescue.cancel()
            await asyncio.gather(*pending)
            drained = threading.Event()
            submit_exact_observation(drained.set)
            assert await asyncio.to_thread(drained.wait, 5)
        assert "error" not in await ordinary


@pytest.mark.anyio
@pytest.mark.parametrize("surface", ["mcp", "rest"])
async def test_exact_receipt_refuses_retryably_at_cutoff_while_initial_host_check_stalls(
    real_worker: _RealWorker, monkeypatch: pytest.MonkeyPatch, surface: str,
) -> None:
    import asyncio
    import threading

    from _public_call import public_call

    from evermatter import call_ledger, write_intake, write_intake_access
    from evermatter.governance import connector_boundary
    from evermatter.governance.authorization_transport import submit_exact_observation

    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    release_view = connector_boundary.release_view
    record_call = call_ledger.record_call
    traces = []

    def stall_host(vault, principal):
        if principal.origin_session is not None:
            entered.set()
            release.wait(4)
            finished.set()
        return release_view(vault, principal)

    def observe_ledger(**fields):
        if fields["tool"] == "review_memory":
            traces.append((fields["outcome"], fields["error_code"], fields["duration_ms"]))
        return record_call(**fields)

    monkeypatch.setattr(connector_boundary, "release_view", stall_host)
    monkeypatch.setattr(call_ledger, "record_call", observe_ledger)
    # One round per lookup: the cutoff of a single round is under test, not the repeat.
    monkeypatch.setattr(write_intake_access, "_REFERENCE_REPEAT_SECONDS", 0)
    ref = write_intake.ref_for("c" * 32)
    headers = {"authorization": f"Bearer {real_worker.local_token}"}
    arguments = {"mode": "queued-write", "ref": ref}
    body, path = arguments, "/api/review_memory"
    if surface == "mcp":
        name, arguments = public_call("review_memory", arguments)
        body, path = _mcp_body(1), "/mcp"
        body["params"].update(name=name, arguments=arguments)
        headers.update({
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": PROTOCOL_VERSION,
            "mcp-method": "tools/call",
            "mcp-name": name,
        })
    app = real_worker.app
    async with app.router.lifespan_context(app), _real_doors(real_worker) as doors:
        loop = asyncio.get_running_loop()
        began = loop.time()
        polling = asyncio.create_task(doors.local.post(path, headers=headers, json=body))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            response = await asyncio.wait_for(asyncio.shield(polling), timeout=3)
            assert not finished.is_set()
            assert loop.time() - began >= write_intake_access._REFERENCE_RESPONSE_SECONDS
        finally:
            release.set()
            await polling
            assert await asyncio.to_thread(finished.wait, 5)
        drained = threading.Event()
        submit_exact_observation(drained.set)
        assert await asyncio.to_thread(drained.wait, 5)

    # The lookup read no row before the cutoff, so the caller may retry instead of seeing a missing receipt.
    assert response.status_code == (200 if surface == "mcp" else 503)
    data = response.json()
    if surface == "mcp":
        data = data["result"]["structuredContent"]
        assert traces == [("refused", "QUEUED_WRITE_STATUS_UNAVAILABLE", None)]
    assert data["error"]["code"] == "QUEUED_WRITE_STATUS_UNAVAILABLE"
    assert ref not in response.text


@pytest.mark.anyio
async def test_a_health_access_log_does_not_delay_the_exact_receipt_cutoff(
    real_worker: _RealWorker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio
    import threading

    from _public_call import public_call

    from evermatter import auth_sessions, logging_config, write_intake, writer_lease

    # The access log is under test. An instant login recheck keeps a loaded runner from spending its allowance first.
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, *, require_owner=False: auth_sessions.OriginLogin.VALID)
    entered, release, emitted = threading.Event(), threading.Event(), threading.Event()
    emit = logging_config._ReopeningRotatingFileHandler.emit

    def stall(handler, record):
        if getattr(record, "event", None) == "call_observation" and not entered.is_set():
            entered.set()
            release.wait(5)
            emitted.set()
        emit(handler, record)

    def invoke(command, vault, **kwargs):
        return write_intake.read(vault, ref=kwargs["ref"], principal=principal_module.effective_principal())

    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_DISABLE_ACCESS_LOG", raising=False)
    monkeypatch.setattr(logging_config._ReopeningRotatingFileHandler, "emit", stall)
    monkeypatch.setattr(writer_lease, "invoke_command", invoke)
    root = logging.getLogger()
    original_handlers, original_level = list(root.handlers), root.level
    handler = logging_config.configure_logging(tmp_path, queued=True)
    ref = write_intake.ref_for("c" * 32)
    name, arguments = public_call("review_memory", {"mode": "queued-write", "ref": ref})
    request = _mcp_body(1)
    request["params"].update(name=name, arguments=arguments)
    app = real_worker.app
    try:
        async with app.router.lifespan_context(app), _real_doors(real_worker) as doors:
            polling = asyncio.create_task(doors.local.post("/mcp", headers={
                "authorization": f"Bearer {real_worker.local_token}",
                "accept": "application/json, text/event-stream",
                "mcp-protocol-version": PROTOCOL_VERSION,
                "mcp-method": "tools/call",
                "mcp-name": name,
            }, json=request))
            try:
                assert await asyncio.to_thread(entered.wait, 4)
                health = await asyncio.wait_for(doors.worker.get("/health"), timeout=3)
                response = await asyncio.wait_for(asyncio.shield(polling), timeout=3)
                assert not emitted.is_set()
            finally:
                release.set()
                await polling
        assert health.status_code == response.status_code == 200
        assert response.json()["result"]["structuredContent"]["error"]["code"] == "QUEUED_WRITE_NOT_FOUND"
    finally:
        release.set()
        root.removeHandler(handler)
        handler.close()
        for previous in original_handlers:
            if previous not in root.handlers:
                root.addHandler(previous)
        root.setLevel(original_level)


@pytest.mark.anyio
async def test_a_large_local_body_leaves_no_grant_for_the_next_request_on_its_connection(
    oauth_worker: _Harness,
) -> None:
    """The manager forwards both listeners over one pooled worker connection.

    A local body larger than uvicorn's read buffer pauses the socket reader inside
    the local request, and the reader resumes in that request's context; the next
    request on the connection used to start with the local grant. The server here
    runs without uvicorn's per-request context reset, so only the gate stands
    between that grant and a public caller.
    """
    import asyncio
    import socket

    import uvicorn

    local_token, _ = await _issue_local(oauth_worker)
    public_token = await _issue_public(oauth_worker)
    listening = socket.socket()
    listening.bind(("127.0.0.1", 0))
    port = listening.getsockname()[1]
    worker = uvicorn.Server(
        uvicorn.Config(oauth_worker.worker, http="h11", access_log=False, reset_contextvars=False)
    )
    serving = asyncio.create_task(worker.serve(sockets=[listening]))
    try:
        async with asyncio.timeout(30):
            while not worker.started:
                await asyncio.sleep(0.01)
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", limits=httpx.Limits(max_connections=1)
        ) as upstream:
            ingress = ServiceIngress(ingress_key=KEY)
            ingress.resume(upstream)
            async with (
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=LocalListener(ingress)), base_url=LOCAL_BASE
                ) as local,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=ingress), base_url=ISSUER
                ) as public,
            ):
                large = await _post_mcp(local, local_token, 1, marker="x" * (1 << 20))
                oauth = await _post_mcp(public, public_token, 2)
            await ingress.aclose()
    finally:
        worker.should_exit = True
        await serving

    assert _seen(large)["grant_client"] == "home"
    after = _seen(oauth)
    assert after["grant_client"] is None
    assert after["local_owner"] is False


@pytest.mark.anyio
async def test_upload_over_local_ingress_preserves_the_bytes_and_nothing_else_opens_it(
    real_worker: _RealWorker, vault: Path
) -> None:
    payload = b"\x89PNG local bytes"

    def form() -> dict[str, Any]:
        return {
            "files": {"file": ("shot.png", payload, "image/png")},
            "data": {"scope": "Local", "category": "Attachments"},
        }

    async with _real_doors(real_worker) as doors:
        local = await doors.local.post(
            "/upload", headers={"authorization": f"Bearer {real_worker.local_token}"}, **form()
        )
        static_on_local = await doors.local.post(
            "/upload", headers={"authorization": f"Bearer {UPLOAD_TOKEN}"}, **form()
        )
        local_on_public = await doors.public.post(
            "/upload", headers={"authorization": f"Bearer {real_worker.local_token}"}, **form()
        )
        download = await doors.local.get(
            "/download",
            params={"path": "x"},
            headers={"authorization": f"Bearer {real_worker.local_token}"},
        )

    assert local.status_code == 201, local.text
    handle = local.json()
    assert (vault / handle["path"]).read_bytes() == payload
    assert handle["hash"] == hashlib.sha256(payload).hexdigest()
    assert static_on_local.status_code == 401
    assert local_on_public.status_code == 401
    assert download.status_code == 404


@pytest.mark.anyio
async def test_local_requests_are_logged_with_ingress_and_client_and_nothing_secret(
    real_worker: _RealWorker, managed: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _capture_rest_principal(managed)
    managed.delenv("EVERMATTER_DISABLE_ACCESS_LOG", raising=False)
    caplog.set_level(logging.DEBUG)
    async with _real_doors(real_worker) as doors:
        await doors.local.post(
            "/api/ask_memory",
            headers={"authorization": f"Bearer {real_worker.local_token}"},
            json={"query": "a private question"},
        )
        await doors.local.post(
            "/api/ask_memory",
            headers={"authorization": f"Bearer {real_worker.public_token}"},
            json={"query": "x"},
        )
        await doors.public.post(
            "/api/ask_memory", headers={"authorization": f"Bearer {REST_KEY}"}, json={"query": "x"}
        )

    access = [r for r in caplog.records if r.name == "exomem.access"]
    local_rows = [r for r in access if r.fields.get("ingress") == "local"]
    assert len(local_rows) == 1
    assert local_rows[0].fields["client_id"] == "home"
    # Every other row keeps the public record's shape: no ingress field at all.
    others = [r for r in access if r not in local_rows]
    assert others and all("ingress" not in r.fields for r in others)
    assert any("event=local_ingress_refused" in r.getMessage() for r in caplog.records)
    everything = "\n".join(
        f"{r.getMessage()} {getattr(r, 'fields', '')} {getattr(r, 'content', '')}"
        for r in caplog.records
    )
    for secret in (real_worker.local_token, real_worker.public_token, KEY, REST_KEY):
        assert secret not in everything
    assert "a private question" not in everything


@pytest.mark.anyio
async def test_owner_static_credentials_through_the_tunnel_are_logged_not_refused(
    real_worker: _RealWorker, managed: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _capture_rest_principal(managed)
    caplog.set_level(logging.INFO, logger="evermatter.local_ingress")
    tunnel = {"cf-ray": "8f00000000000000-AMS"}
    async with _real_doors(real_worker) as doors:
        rest = await doors.public.post(
            "/api/ask_memory",
            headers={**tunnel, "authorization": f"Bearer {REST_KEY}"},
            json={"query": "x"},
        )
        loopback = await doors.public.post(
            "/api/ask_memory", headers={"authorization": f"Bearer {REST_KEY}"}, json={"query": "x"}
        )
        upload = await doors.public.post(
            "/upload",
            headers={**tunnel, "authorization": f"Bearer {UPLOAD_TOKEN}"},
            files={"file": ("a.txt", b"bytes", "text/plain")},
            data={"scope": "Local", "category": "Tunnel"},
        )
        # The download checks its credential again after its awaits; the count must still see one use.
        download = await doors.public.get(
            "/download", params={"path": upload.json()["path"]},
            headers={**tunnel, "authorization": f"Bearer {UPLOAD_TOKEN}"},
        )

    assert rest.status_code == 200
    assert loopback.status_code == 200
    assert upload.status_code == 201, upload.text
    assert download.status_code == 200, download.text
    counted = [r.getMessage() for r in caplog.records if "owner_credential_transit" in r.getMessage()]
    assert counted == [
        "event=owner_credential_transit credential=rest_api_key transit=cloudflare",
        "event=owner_credential_transit credential=upload_token transit=cloudflare",
        "event=owner_credential_transit credential=upload_token transit=cloudflare",
    ]
    # Log-only: the unauthenticated /metrics.json, reachable through the
    # tunnel, must not tell anyone which owner credential is in use.
    async with _real_doors(real_worker) as doors:
        metrics = await doors.public.get("/metrics.json", headers=tunnel)
    assert metrics.status_code == 200
    assert "owner_credential" not in metrics.text


# ---- review round: bearer parsing agrees with the MCP SDK -----------------------


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (b"Bearer tok", "tok"),
        (b"bearer tok", "tok"),
        (b"Bearer  tok", None),
        (b"Bearer tok ", None),
        (b"Bearer\ttok", None),
        (b"Bearer ", None),
        (b"Basic tok", None),
    ],
)
def test_the_gate_reads_a_bearer_exactly_as_the_sdk_does(header: bytes, expected) -> None:
    assert local_ingress._bearer([(b"authorization", header)]) == expected


@pytest.mark.anyio
async def test_a_padded_bearer_is_refused_the_same_way_on_mcp_and_api(
    real_worker: _RealWorker, managed: pytest.MonkeyPatch
) -> None:
    """`Bearer  <token>`: the SDK reads a leading space into the token, so the
    gate must not strip it and admit what the SDK would then refuse."""
    kinds = _capture_rest_principal(managed)
    padded = {"authorization": f"Bearer  {real_worker.local_token}"}
    async with _real_doors(real_worker) as doors:
        mcp = await _post_mcp(doors.local, None, extra=padded)
        api = await doors.local.post("/api/ask_memory", headers=padded, json={"query": "x"})

    for response in (mcp, api):
        assert response.status_code == 401
        assert "resource_metadata" not in response.headers.get("www-authenticate", "")
    assert kinds == []


# ---- review round: the proof never reaches a descendant --------------------------


def test_the_worker_entry_claims_the_proof_before_anything_can_inherit_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    import subprocess
    import sys

    from evermatter import service_manager

    # The worker entry shortens the GIL switch interval for the whole process; later tests keep theirs.
    previous_interval = sys.getswitchinterval()
    request.addfinalizer(lambda: sys.setswitchinterval(previous_interval))

    if sys.platform != "linux":
        pytest.skip("Managed lifecycle is Linux-only")
    monkeypatch.setattr(local_ingress, "_PROOF_KEY", None)
    monkeypatch.setenv(INGRESS_KEY_ENV, KEY)
    seen: dict[str, object] = {}

    def fake_run(**_kwargs: object) -> None:
        # What any child the worker spawns (the media worker included) inherits.
        child = subprocess.run(
            [sys.executable, "-c", f"import os; print(os.environ.get({INGRESS_KEY_ENV!r}))"],
            capture_output=True,
            text=True,
            check=True,
        )
        seen["child"] = child.stdout.strip()
        seen["claimed"] = local_ingress._PROOF_KEY

    monkeypatch.setattr(server, "run", fake_run)
    directory = service_manager.private_directory(tmp_path / "private")
    assert service_manager.main(
        ["worker", "--socket", str(directory / "w.sock"), "--host", "127.0.0.1", "--port", "8765"]
    ) == 0

    assert seen == {"child": "None", "claimed": KEY}
    assert INGRESS_KEY_ENV not in os.environ
    # The claimed proof still arms a gate built after the claim.
    gate = local_ingress.LocalIngressMiddleware(lambda *a: None)
    assert gate._proven([b"local"], [KEY.encode()])


def test_the_media_child_environment_lacks_the_proof_after_the_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter import asr_runtime

    monkeypatch.setattr(local_ingress, "_PROOF_KEY", None)
    monkeypatch.setenv(INGRESS_KEY_ENV, KEY)
    local_ingress.claim_proof_key()
    assert INGRESS_KEY_ENV not in asr_runtime.cuda_runtime_child_env(os.environ)
