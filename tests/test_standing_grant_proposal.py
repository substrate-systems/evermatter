"""A standing grant asked for without an id is a proposal that the owner confirms (governance/tool.py)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastmcp import Client
from test_govern_memory_tool import SCOPE_ID, _committed_policy

from evermatter import commands, reserved_paths, server, writer_lease
from evermatter.governance import policy, raw_protection, receipts
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.governance.tool import GovernanceError, op_govern_memory

ACCESS = {"scope_ids": [SCOPE_ID], "audience": "external", "ceiling": 5}


@pytest.fixture(autouse=True)
def _dispatcher_authority():
    with reserved_paths._owner_authority_scope("govern_memory"):
        yield


def _grant(vault: Path, **arguments) -> dict:
    return op_govern_memory(
        vault, operation="grant", scope="standing", principal=owner_principal(), **{**ACCESS, **arguments})


def _commit(vault: Path, proposal: dict) -> dict:
    return op_govern_memory(
        vault, operation="commit", principal=owner_principal(), proposal_id=proposal["proposal_id"])


def test_the_public_tool_proposes_a_standing_grant_and_a_commit_activates_it(vault: Path) -> None:
    """The operation asked for an id that its own fields refuse, so no app could ever use it."""
    _committed_policy(vault)

    async def scenario():
        async with Client(server.build_server(require_auth=False)) as client:
            async def call(operation: str, arguments: dict) -> dict:
                reply = await client.call_tool(
                    "manage_memory", {"operation": operation, "arguments": arguments}, raise_on_error=False)
                assert not reply.is_error, reply.content
                return reply.structured_content

            proposed = await call("governance.grant_standing", ACCESS)
            waiting = policy.load(vault).grants
            committed = await call("governance.commit", {"proposal_id": proposed["proposal_id"]})
            active = policy.load(vault).grants
            withdrawn = await call("governance.revoke_standing", {"grant_id": proposed["grant_id"]})
            return proposed, waiting, committed, active, withdrawn

    try:
        proposed, waiting, committed, active, _withdrawn = asyncio.run(scenario())
    finally:
        writer_lease.reset_managers_for_tests()
    # The first words an app repeats to the person must not say that the access is already open.
    assert proposed["user_summary"].startswith("Not granted yet: ")
    assert "governance.commit" in proposed["next_action"]
    assert waiting == ()
    assert "error" not in committed
    (grant,) = active
    assert (grant.id, grant.scope_ids, grant.audience, grant.ceiling) == (
        proposed["grant_id"], (SCOPE_ID,), "external", 5)
    assert policy.load(vault).grants == ()


def test_the_same_active_grant_is_named_and_not_proposed_again(vault: Path) -> None:
    """An app that asks twice would pile up grants, and withdrawing one of them would withdraw nothing."""
    _committed_policy(vault)
    first = _grant(vault)
    _commit(vault, first)
    before = receipts.event_records(vault)
    again = _grant(vault, scope_ids=[SCOPE_ID, SCOPE_ID])
    assert (again["status"], again["grant_id"]) == ("active", first["grant_id"])
    assert "proposal_id" not in again
    assert again["outcome"].startswith("Already granted")
    assert receipts.event_records(vault) == before
    other = _grant(vault, ceiling=4)
    assert other["grant_id"] != first["grant_id"] and other["proposal_id"]


@pytest.mark.parametrize(("arguments", "code"), [
    ({"scope_ids": ["01ARZ3NDEKTSV4RRFFQ69G5FC9"]}, "SCOPE_UNKNOWN"),
    ({"scope_ids": []}, "INVALID_STANDING_GRANT"),
    ({"audience": " "}, "INVALID_STANDING_GRANT"),
    ({"ceiling": 7}, "INVALID_STANDING_GRANT"),
    ({"raw_release": {"version": 1}}, "INVALID_RAW_RELEASE"),
])
def test_a_proposal_refuses_what_a_grant_refuses(vault: Path, arguments, code) -> None:
    """A proposal that its commit cannot carry out sends the owner to confirm nothing."""
    _committed_policy(vault)
    with pytest.raises(GovernanceError) as refused:
        _grant(vault, **arguments)
    assert refused.value.code == code


def test_a_whole_original_is_released_only_after_the_owner_commits(vault: Path) -> None:
    """A release of a protected original widens access as much as a scope grant, so it waits the same way."""
    reader = RequestPrincipal("external", surface="mcp", issuer_family="test-issuer")
    with request_scope(owner_principal(surface="library")):
        saved = commands.op_preserve_evidence(
            vault, scope="Archive", category="Raw", filename="readings.csv",
            content="day,reading\n2026-10-01,12\n", raw_protection=True)
        release = {
            "path": saved["path"],
            "raw_release": {"version": 1, "surface": reader.surface, "issuer_family": reader.issuer_family,
                            "purpose": None, "includes_location": True}}
        proposed = _grant(vault, scope_ids=None, ceiling=None, **release)
        content = (vault / saved["path"]).read_bytes()
        assert not raw_protection.permits(vault, saved["path"], reader, snapshot=content)
        _commit(vault, proposed)
        assert raw_protection.permits(vault, saved["path"], reader, snapshot=content)
        assert _grant(vault, scope_ids=None, ceiling=None, **release)["grant_id"] == proposed["grant_id"]
