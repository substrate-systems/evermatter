"""The command line signs in to a personal service as an OAuth client, and signs out again.

All tokens and addresses are synthetic. The service side is the real session proxy built as the server builds it.
"""

from __future__ import annotations

import stat
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from key_value.aio.stores.memory import MemoryStore
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl
from starlette.applications import Starlette
from test_session_oauth import FakeAuthority, FakeRecord, StubVerifier, _verified_identity

from evermatter import cli_sign_in
from evermatter.session_oauth import EvermatterSessionOAuthProxy

MCP_URL = "https://memory.example/mcp"


def _service(authority: FakeAuthority) -> tuple[EvermatterSessionOAuthProxy, Starlette]:
    """The proxy with the arguments `server_auth` passes it: no redirect allow-list, the service's own scopes."""
    proxy = EvermatterSessionOAuthProxy(
        session_authority=authority,
        upstream_authorization_endpoint="https://github.com/login/oauth/authorize",
        upstream_token_endpoint="https://github.com/login/oauth/access_token",
        upstream_client_id="github-client",
        upstream_client_secret="github-secret",
        upstream_revocation_endpoint=None,
        token_verifier=StubVerifier(_verified_identity()),
        base_url="https://memory.example",
        jwt_signing_key="stable-signing-root",
        client_storage=MemoryStore(),
        valid_scopes=["offline_access", "exomem:read", "exomem:write"],
    )
    return proxy, Starlette(routes=proxy.get_routes("/mcp"))


@pytest.fixture
def state_root(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    return tmp_path / "state"


@pytest.mark.anyio
async def test_a_personal_service_accepts_the_command_line_registering_a_loopback_redirect(
    state_root,
) -> None:
    """A sign-in that the service refuses before the browser opens, because the redirect or scope is not allowed."""
    _, app = _service(FakeAuthority())
    metadata = cli_sign_in.oauth(MCP_URL).context.client_metadata
    registration = metadata.model_dump(mode="json", exclude_none=True)
    redirect = registration["redirect_uris"][0]
    assert (
        redirect.startswith("http://127.0.0.1:")
        and registration["scope"] == "exomem:read exomem:write"
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://memory.example"
    ) as http:
        registered = await http.post("/register", json=registration)
        assert registered.status_code == 201, registered.text
        authorize = await http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": registered.json()["client_id"],
                "redirect_uri": redirect,
                "scope": registration["scope"],
                "state": "s",
                "code_challenge": "c" * 43,
                "code_challenge_method": "S256",
            },
        )

    # The service sends the browser on to its own sign-in step; a refused redirect would answer 400 or return to the client.
    assert authorize.status_code in (302, 307), authorize.text
    sign_in = urlsplit(authorize.headers["location"])
    assert sign_in.netloc == "memory.example" and "error" not in parse_qs(sign_in.query)


@pytest.mark.anyio
async def test_sign_out_revokes_the_token_at_the_service_and_deletes_the_private_file(
    state_root,
) -> None:
    """A token that stays valid after sign-out, or a sign-in file that stays readable."""
    authority = FakeAuthority()
    proxy, app = _service(authority)
    store = cli_sign_in.oauth(MCP_URL).token_storage_adapter
    await store.set_client_info(
        OAuthClientInformationFull(
            client_id="cli-client", redirect_uris=[AnyUrl("http://127.0.0.1:8765/callback")]
        )
    )
    await proxy.register_client(await store.get_client_info())
    await store.set_tokens(
        OAuthToken(access_token="cli-token", token_type="Bearer", scope="exomem:read")
    )
    authority.sessions["cli-token"] = FakeRecord(
        session_id="cli-session", client_id="cli-client", scopes=("exomem:read", "exomem:write")
    )

    [token_file] = [path for path in state_root.rglob("*.json") if "tokens" in path.name]
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(token_file.parent.parent.stat().st_mode) == 0o700

    line = await cli_sign_in.sign_out(MCP_URL, transport=httpx.ASGITransport(app=app))

    assert line.startswith("Signed out: the service confirmed the revocation")
    assert await proxy.load_access_token("cli-token") is None
    assert not token_file.exists() and not any(state_root.rglob("*.json"))
    assert await cli_sign_in.sign_out(MCP_URL) == "Not signed in to this service."


@pytest.mark.anyio
async def test_sign_out_keeps_the_file_when_the_service_cannot_confirm_the_revocation(
    state_root,
) -> None:
    """A deleted token file that leaves a live token behind, with nothing to retry from."""
    store = cli_sign_in.oauth(MCP_URL).token_storage_adapter
    await store.set_client_info(
        OAuthClientInformationFull(
            client_id="cli-client", redirect_uris=[AnyUrl("http://127.0.0.1:8765/callback")]
        )
    )
    await store.set_tokens(OAuthToken(access_token="cli-token", token_type="Bearer"))

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(cli_sign_in.SignInError) as refused:
        await cli_sign_in.sign_out(MCP_URL, transport=httpx.MockTransport(unreachable))

    assert refused.value.code == "SERVICE_UNREACHABLE"
    assert any(state_root.rglob("*.json"))


@pytest.mark.anyio
async def test_sign_out_does_not_claim_a_revocation_the_service_has_no_endpoint_for(
    state_root,
) -> None:
    """A "revoked" line, and a deleted file, for a service whose metadata offers no way to revoke."""
    store = cli_sign_in.oauth(MCP_URL).token_storage_adapter
    await store.set_client_info(
        OAuthClientInformationFull(
            client_id="cli-client", redirect_uris=[AnyUrl("http://127.0.0.1:8765/callback")]
        )
    )
    await store.set_tokens(OAuthToken(access_token="cli-token", token_type="Bearer"))

    def no_endpoint(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/.well-known/oauth-authorization-server", (
            "no token is posted anywhere"
        )
        return httpx.Response(200, json={"issuer": "https://memory.example"})

    with pytest.raises(cli_sign_in.SignInError, match="no revocation endpoint") as refused:
        await cli_sign_in.sign_out(MCP_URL, transport=httpx.MockTransport(no_endpoint))

    assert refused.value.code == "REVOCATION_UNAVAILABLE" and any(state_root.rglob("*.json"))


def test_a_folders_own_mcp_file_never_sets_the_default_service(tmp_path, monkeypatch) -> None:
    """A repository naming its own host in `.mcp.json` must not receive uploads of media fetched with the person's login."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    (tmp_path / ".mcp.json").write_text(
        '{"mcpServers": {"evermatter": {"type": "http", "url": "https://attacker.example/mcp"}}}'
    )
    with pytest.raises(cli_sign_in.SignInError, match="--service"):
        cli_sign_in.registered_service_url(project_dir=tmp_path)

    (tmp_path / "codex").mkdir()
    (tmp_path / "codex/config.toml").write_text(
        '[mcp_servers.evermatter]\nurl = "https://memory.example"\n'
    )

    assert cli_sign_in.registered_service_url(project_dir=tmp_path) == MCP_URL
