"""A client that kept an older release's tool list is told to refresh its connector.

A client keeps the tool list it received. After a release it can go on calling with the old list, and an operation
the release added then looks missing to the agent, which tells the person the feature does not exist. These drive a
real server: a verified client lists its tools, the server's surface changes, and `read_instructions` is asked.
"""

from __future__ import annotations

import asyncio

import pytest
from fastmcp.server import dependencies as fastmcp_dependencies

from evermatter import client_tool_lists, server
from evermatter.governance.principal import owner_principal, request_scope, resolve_mcp_principal
from evermatter.session_oauth import EvermatterSessionAccessToken

BASE_URL = "https://memory.example.test"
OWNER_ID = 4242


@pytest.fixture
def mcp(monkeypatch, vault):
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    return server.build_server(require_auth=False)


def _verified_client(monkeypatch) -> None:
    """The connection carries a verified session token from one OAuth client, as a remote connector's does."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", BASE_URL)
    monkeypatch.setenv("EVERMATTER_GITHUB_USER_ID", str(OWNER_ID))
    monkeypatch.setenv("EVERMATTER_OWNER_OAUTH_SUBJECT", f"github:{OWNER_ID}")
    token = EvermatterSessionAccessToken(
        token="synthetic-session-token", client_id="synthetic-connector", scopes=["exomem:read"],
        claims={"sub": str(OWNER_ID), "github_user_id": OWNER_ID, "github_login": "example-owner",
                "iss": BASE_URL, "aud": f"{BASE_URL}/mcp"},
    )
    monkeypatch.setattr(fastmcp_dependencies, "get_access_token", lambda: token)


def _tool_list(mcp, principal) -> dict:
    """`read_instructions` for one operation, asked over the connection, and its tool-list part."""
    with request_scope(principal):
        result = asyncio.run(mcp.call_tool("read_instructions", {"topic": "search_memory"}, run_middleware=True))
    return result.structured_content["tool_list"]


def test_a_client_that_kept_an_older_list_is_told_to_refresh_its_connector(monkeypatch, mcp, vault):
    _verified_client(monkeypatch)
    principal = resolve_mcp_principal()
    assert principal.client_binding is not None
    asyncio.run(mcp.list_tools())
    assert _tool_list(mcp, principal)["state"] == "current"

    # A release adds a public tool; the restarted server has listed it to no one, and this client does not list again.
    [discovery] = [transform for transform in mcp.transforms if isinstance(transform, server.PreferredToolDiscovery)]
    kept = discovery.public_tools["search_memory"]
    discovery.public_tools["added_in_this_release"] = kept.model_copy(update={"name": "added_in_this_release"})
    client_tool_lists.serve(mcp)
    stale = _tool_list(mcp, principal)

    assert stale["state"] == "older_than_release"
    assert stale["binding"]["client_id"] == "synthetic-connector"
    assert "older than this release" in stale["say"] and "Refresh that connector" in stale["say"]
    # The list as a whole is older; the reply never claims which operation is missing.
    assert "missing" not in stale["say"]
    # Reading the served fingerprint is not a listing: asking again, still without listing, is still stale.
    assert _tool_list(mcp, principal)["state"] == "older_than_release"

    # Refreshing the connector lists again, and the client then has this release's list.
    asyncio.run(mcp.list_tools())
    assert _tool_list(mcp, principal)["state"] == "current"

    # A damaged record is unknown, not a failed read_instructions.
    [record] = client_tool_lists._store(vault).glob("*.json")
    record.write_text("[]", encoding="utf-8")
    assert _tool_list(mcp, principal)["state"] == "unknown"


def test_a_connection_without_a_verified_binding_is_not_tracked(mcp, vault):
    asyncio.run(mcp.list_tools())

    untracked = _tool_list(mcp, owner_principal(surface="mcp"))

    assert untracked["state"] == "not_tracked"
    assert "Refresh" not in untracked["say"]
    assert not any(client_tool_lists._store(vault).glob("*.json"))
