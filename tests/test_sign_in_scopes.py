"""A signed-in app writes only when the person approved the write scope. Every app still reads.

The calls go through real HTTP requests to one real command, which reads or writes as its arguments say.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
import test_remote_owner_http as remote
from test_remote_owner_http import bound_host as bound_host

from evermatter import command_surface, commands, server
from evermatter.auth_sessions import SessionAuthority, SessionIdentity
from evermatter.governance.authorization_transport import AuthorizationSessionMiddleware

TOOL = "manage_memory_file"
NOTES = "Knowledge Base/Notes"
READ, WRITE, OFFLINE = "exomem:read", "exomem:write", "offline_access"
WHO = {"client_id": "remote-client",
       "identity": SessionIdentity(github_user_id=remote.BOUND_ID, github_login="example-owner")}


@pytest.fixture
def service(vault: Path, tmp_path: Path, bound_host: pytest.MonkeyPatch) -> remote._Harness:
    harness = remote.oauth_harness.__wrapped__(vault, tmp_path)
    mcp = server.EvermatterFastMCP("sign-in-scopes", auth=harness.app.state.fastmcp_server.auth)
    mcp.add_middleware(AuthorizationSessionMiddleware(vault))
    command = next(found for found in commands.product_commands_for("mcp", expose_tier2=True) if found.name == TOOL)
    mcp.tool(command_surface.bind_vault(command.leaf, vault, name=TOOL, command=command))
    return replace(harness, app=mcp.http_app(stateless_http=True, json_response=True))


async def _ask(client: httpx.AsyncClient, bearer: str, **arguments: Any) -> str:
    response = await client.post(
        "/mcp",
        headers={
            "accept": "application/json", "authorization": f"Bearer {bearer}",
            "mcp-protocol-version": remote.PROTOCOL_VERSION, "mcp-method": "tools/call", "mcp-name": TOOL,
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": TOOL, "arguments": arguments,
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": remote.PROTOCOL_VERSION,
                "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name": "remote-client", "version": "1"},
            },
        }},
    )
    assert response.status_code == 200, response.text
    return json.dumps(response.json()["result"])


async def _from_before(authority: SessionAuthority, collection: str, key: str) -> None:
    """Store the record as a release that did not apply the scopes stored it."""
    stored = await authority._storage.get(key, collection=collection)
    stored.pop("reads_only", None)
    await authority._storage.put(key, stored, collection=collection)


async def _signed_in(authority: SessionAuthority, how: str) -> str:
    if how == "both scopes":
        return (await authority.issue(scopes=[READ, WRITE], **WHO))[0]
    if how == "no scopes":
        return (await authority.issue(scopes=[], **WHO))[0]
    if how == "read alone":
        return (await authority.issue(scopes=[READ], **WHO))[0]
    if how == "read alone, for one hour":
        return (await authority.issue_expiring(scopes=[READ], ttl_seconds=3600, **WHO))[0]
    if how == "read alone, before scopes applied":
        bearer, record = await authority.issue(scopes=[READ], **WHO)
        await _from_before(authority, authority.sessions_collection, record.session_id)
        return bearer
    approved, *renewals = _RENEWED[how]
    bearer, record, refresh = await authority.issue_offline(scopes=approved, **WHO)
    if how.endswith("before scopes applied"):
        await _from_before(authority, authority.refresh_families_collection, record.family_id)
    for scopes in renewals:
        bearer, _, refresh = await authority.rotate_refresh(refresh, client_id=WHO["client_id"], scopes=scopes)
    return bearer


#: The scopes the person approved, then the scopes that each renewal names.
_RENEWED = {
    "renewal alone": ([OFFLINE],),
    "read alone, renewable": ([OFFLINE, READ],),
    "read alone, renewed": ([OFFLINE, READ], [OFFLINE, READ]),
    "read alone, renewed without naming it": ([OFFLINE, READ], [OFFLINE]),
    "read alone, renewed twice without naming it": ([OFFLINE, READ], [OFFLINE], [OFFLINE]),
    "read alone, renewed, before scopes applied": ([OFFLINE, READ], [OFFLINE, READ]),
    "both scopes, renewed without naming them": ([OFFLINE, READ, WRITE], [OFFLINE]),
    "both scopes, renewed for reading alone": ([OFFLINE, READ, WRITE], [OFFLINE, READ]),
}


_WRITES = {
    "both scopes": True,
    "no scopes": True,
    "renewal alone": True,
    "read alone": False,
    "read alone, for one hour": False,
    "read alone, renewable": False,
    "read alone, renewed": False,
    "read alone, renewed without naming it": False,
    "read alone, renewed twice without naming it": False,
    "both scopes, renewed without naming them": True,
    "both scopes, renewed for reading alone": False,
    "read alone, before scopes applied": True,
    "read alone, renewed, before scopes applied": True,
}


@pytest.mark.anyio
@pytest.mark.parametrize("how", _WRITES)
async def test_an_app_writes_when_its_sign_in_allows_it(service: remote._Harness, vault: Path, how: str) -> None:
    bearer = await _signed_in(service.authority, how)
    kept, made = vault / NOTES / "kept.txt", vault / NOTES / "made.txt"
    kept.write_text("Kept.\n", encoding="utf-8")
    create = {"operation": "create", "path": f"{NOTES}/made.txt", "content": "Made.\n"}

    async with remote._client(service) as client:
        listed = await _ask(client, bearer, operation="list", path=NOTES)
        checked = await _ask(client, bearer, operation="create", path=f"{NOTES}/checked.md", content="# Checked\n\nText.\n",
                             validate_only=True)
        created = await _ask(client, bearer, **create)
        deleted = await _ask(client, bearer, operation="delete", path=f"{NOTES}/kept.txt", confirm=True)

    assert "kept.txt" in listed
    assert "draft_token" in checked and "SIGN_IN_READS_ONLY" not in listed + checked, checked
    assert not (vault / NOTES / "checked.md").exists()
    assert (made.exists(), kept.exists()) == ((True, False) if _WRITES[how] else (False, True)), (created, deleted)
    if not _WRITES[how]:
        for refused in (created, deleted):
            assert "SIGN_IN_READS_ONLY" in refused and "Nothing was saved: " in refused
            assert WRITE in refused  # what the person approves next time
