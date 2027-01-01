"""A standing grant asked for without an id is a proposal that the owner confirms (governance/tool.py)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
import yaml
from fastmcp import Client
from test_govern_memory_tool import RULE_ID, SCOPE_ID, _committed_policy
from test_governance_companion_backfill import _input, _legacy_binary

from evermatter import commands, reserved_paths, server, writer_lease
from evermatter.governance import egress, policy, raw_protection, receipts
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.governance.tool import GovernanceError, op_govern_memory

ACCESS = {"scope_ids": [SCOPE_ID], "audience": "external", "ceiling": 5}
CHOSEN_ID = "01ARZ3NDEKTSV4RRFFQ69G5FB1"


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
    # A level is a number that means nothing to the person who decides on it.
    assert f"up to level 5, which opens titles and excerpts of up to {egress.PAGE_EXCERPT_MAX} characters a page" in (
        proposed["user_summary"])
    assert "governance.commit" in proposed["next_action"]
    assert waiting == ()
    assert "error" not in committed
    (grant,) = active
    assert (grant.id, grant.scope_ids, grant.audience, grant.ceiling) == (
        proposed["grant_id"], (SCOPE_ID,), "external", 5)
    assert policy.load(vault).grants == ()


def test_an_app_cannot_choose_the_id_of_a_standing_grant(vault: Path) -> None:
    """A call with an id activates at once, so an app that could send one would open access without a review."""
    _committed_policy(vault)

    async def scenario():
        async with Client(server.build_server(require_auth=False)) as client:
            listed = {tool.name for tool in await client.list_tools()}
            return listed, [await client.call_tool(name, arguments, raise_on_error=False) for name, arguments in (
                ("manage_memory", {"operation": "governance.grant_standing",
                                   "arguments": {**ACCESS, "grant_id": CHOSEN_ID}}),
                ("govern_memory", {"operation": "grant", "scope": "standing", "grant_id": CHOSEN_ID, **ACCESS}),
            )]

    try:
        listed, replies = asyncio.run(scenario())
    finally:
        writer_lease.reset_managers_for_tests()
    assert "govern_memory" not in listed
    public, flat = replies
    assert public.structured_content["error"]["code"] == "INVALID_OPERATION_ARGUMENTS", public
    assert flat.is_error, flat
    assert policy.load(vault).grants == ()
    chosen = _grant(vault, grant_id=CHOSEN_ID)  # the command line and the REST interface take the id
    assert "proposal_id" not in chosen
    assert [grant.id for grant in policy.load(vault).grants] == [CHOSEN_ID]


@pytest.mark.parametrize(("level", "opens"), [
    (6, "which opens whole pages"), (4, "wrote for it, or a summary that the owner approved"),
    (3, "no title and no text of a page, at most a notice with the scope's name and what its owner wrote for it"),
    (0, "which opens no title and no text of a page")])
def test_a_standing_grant_says_what_its_level_opens(vault: Path, level, opens) -> None:
    """Level 5 and level 6 look alike, though only one of them opens the whole page."""
    _committed_policy(vault)
    outcome = _grant(vault, ceiling=level)["outcome"]
    assert opens in outcome and ("notice" in outcome) == (level in (3, 4))


def test_a_rule_on_an_empty_folder_never_says_that_it_opens_nothing(vault: Path) -> None:
    """No page to compare read as "narrower", so a person consented to a grant that opened every page filed later."""
    empty = {"governance_version": 1, "id": "01ARZ3NDEKTSV4RRFFQ69G5FB7", "name": "Later",
             "paths": ["Knowledge Base/Notes/Later/**"]}
    grant = {"governance_version": 1, "id": CHOSEN_ID, "scope_ids": [empty["id"]], "audience": "external",
             "ceiling": 6}
    reply = op_govern_memory(
        vault, operation="propose", principal=owner_principal(), intent="Open what comes later",
        documents={"scopes/later.yaml": yaml.safe_dump(empty), "grants/later.yaml": yaml.safe_dump(grant)})
    assert reply["membership_preview"]["count"] == 0
    assert reply["outcome"].endswith("concern no page yet; pages added later follow these rules too")
    assert "nothing more" not in reply["outcome"]


def test_a_closed_page_does_not_hide_what_an_empty_folder_opens(vault: Path) -> None:
    """One counted page that a rule closes read as "opens nothing more", beside a grant on a folder still empty."""
    page = vault / "Knowledge Base/Notes/Filled/One.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ntype: note\ntitle: One\n---\n# One\n\nText.\n", encoding="utf-8")
    filled, later = "01ARZ3NDEKTSV4RRFFQ69G5FB8", "01ARZ3NDEKTSV4RRFFQ69G5FB7"
    documents = {
        "scopes/filled.yaml": {"id": filled, "name": "Filled", "paths": ["Knowledge Base/Notes/Filled/**"]},
        "scopes/later.yaml": {"id": later, "name": "Later", "paths": ["Knowledge Base/Notes/Later/**"]},
        "rules/filled.yaml": {"id": RULE_ID, "scope_ids": [filled], "audience": "external", "ceiling": 0},
        "grants/later.yaml": {"id": CHOSEN_ID, "scope_ids": [later], "audience": "external", "ceiling": 6}}
    reply = op_govern_memory(
        vault, operation="propose", principal=owner_principal(), intent="Close one folder, open what comes later",
        documents={name: yaml.safe_dump({"governance_version": 1, **body}) for name, body in documents.items()})
    assert reply["outcome"].endswith(
        "concern 1 page and would open nothing more than now on it; pages added later follow these rules too")


def test_a_proposed_change_is_never_reported_as_saved(vault: Path) -> None:
    """`governance.propose` answered "Saved", so a person believed in a rule that no commit had put in force."""
    _committed_policy(vault)

    async def scenario():
        async with Client(server.build_server(require_auth=False)) as client:
            async def propose(ceiling: int) -> dict:
                rule = yaml.safe_dump({"governance_version": 1, "id": RULE_ID, "scope_ids": [SCOPE_ID],
                                       "audience": "external", "ceiling": ceiling})
                reply = await client.call_tool("manage_memory", {"operation": "governance.propose", "arguments": {
                    "intent": "Change what the app reads", "documents": {"rules/confidential-patterns.yaml": rule}}},
                    raise_on_error=False)
                assert not reply.is_error, reply.content
                return reply.structured_content

            wider, narrower = await propose(5), await propose(0)
            before = policy.load(vault).rules
            reply = await client.call_tool("manage_memory", {
                "operation": "governance.commit", "arguments": {"proposal_id": narrower["proposal_id"]}})
            return wider, narrower, before, reply.structured_content, policy.load(vault).rules

    try:
        wider, narrower, before, committed, after = asyncio.run(scenario())
    finally:
        writer_lease.reset_managers_for_tests()
    assert wider["user_summary"].startswith("Not in force yet: ") and "may open more than now" in wider["user_summary"]
    assert "would open nothing more than now" in narrower["user_summary"]
    assert all("pages added later follow these rules too" in reply["user_summary"] for reply in (wider, narrower))
    assert "governance.commit" in narrower["next_action"]
    assert ([rule.ceiling for rule in before], [rule.ceiling for rule in after]) == ([1], [0])
    assert committed["user_summary"].startswith("Saved")


def test_a_previewed_companion_is_never_reported_as_saved(vault: Path) -> None:
    """The preview writes nothing, so "Saved" sent the person away before the commit that updates the page."""
    artifact_path, companion_path, _artifact, companion = _legacy_binary(vault)
    payload = _input(
        vault, artifact_class="binary", artifact_path=artifact_path, companion_path=companion_path)

    async def scenario():
        async with Client(server.build_server(require_auth=False)) as client:
            reply = await client.call_tool("manage_memory", {
                "operation": "governance.backfill_preview", "arguments": {"companion_input": payload}},
                raise_on_error=False)
            assert not reply.is_error, reply.content
            return reply.structured_content

    try:
        preview = asyncio.run(scenario())
    finally:
        writer_lease.reset_managers_for_tests()
    assert preview["user_summary"].startswith("Not written yet: this would update ")
    assert "governance.backfill_commit" in preview["next_action"] and preview["proposal_id"]
    assert (vault / companion_path).read_bytes() == companion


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
