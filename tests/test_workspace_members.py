"""A cell acts for a member only as the signed membership revision it applied says.

govern-workspaces-and-releases: the account service signs each revision with its own key, the gateway delivers it
with a system proof, and the cell keeps the latest. A request that names a member resolves against that revision,
never against the claim alone, and no path here resolves a member to the owner's audience.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import jwt
import pytest
from _public_call import public_call
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_governed_workspace_claims import (  # noqa: F401 - the fixtures that these tests build on, with their claims
    CELL_ID,
    LOGIN,
    TOKEN,
    _digest,
    _proof,
    cell_app,
    gateway_key,
)

from evermatter import cloud_origin, command_surface, state_paths, upload_tokens, writer_lease
from evermatter.governance import policy, workspace_members
from evermatter.governance import principal as principal_module
from evermatter.state_record_file import write_atomic

ROOT = Path(__file__).resolve().parents[1]
TENANT = "6f1c1b7e-2a4b-4c55-9d8e-0a1b2c3d4e5f"
OWNER = "0a1b2c3d-4e5f-4a6b-8c7d-9e8f7a6b5c4d"
ALICE = "3c2b1a09-8f7e-4d6c-9b5a-4e3d2c1b0a9f"
BOB = "5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b1a"
STRANGER = "9e8d7c6b-5a49-4382-a1b0-c9d8e7f6a5b4"
CONTEXT = "7e6d5c4b-3a29-4180-9f7e-6d5c4b3a2910"
OTHER_CONTEXT = "1f2e3d4c-5b6a-4798-8a9b-0c1d2e3f4a5b"
RESIDUAL = "01ARZ3NDEKTSV4RRFFQ69G5FB9"
SIDE = "01ARZ3NDEKTSV4RRFFQ69G5FBA"
SOLO = [{"actor": OWNER, "role": "owner"}]
SHARED = [{"actor": OWNER, "role": "owner"}, {"actor": ALICE, "role": "member"}, {"actor": BOB, "role": "administrator"}]
NOW = int(time.time())


@pytest.fixture
def membership_key(monkeypatch):
    key = Ed25519PrivateKey.generate()
    monkeypatch.setenv(cloud_origin.MEMBERSHIP_PUBLIC_KEY_ENV, key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode())
    return key


def _revision(key, number=1, members=SHARED, /, **claims):
    document = {"v": 1, "aud": workspace_members.AUDIENCE, "tenant": TENANT, "cell": CELL_ID, "revision": number,
                "revision_id": str(uuid.uuid4()), "members": members, **claims}
    return jwt.encode(document, key, algorithm="EdDSA", headers={"typ": "JWT"}).encode()


def _delivery(key, body, *, purpose="membership-revision"):
    return {cloud_origin.ORIGIN_HEADER: _proof(key, {**LOGIN, "request_sha256": _digest(body)}, version=1, purpose=purpose)}


def _run(app, scenario):
    async def wrapped():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://cell.local") as client:
                return await scenario(client)
    return asyncio.run(wrapped())


async def _deliver(client, gateway, body, **options):
    return await client.post("/membership-revision", content=body, headers=_delivery(gateway, body, **options))


async def _held(client, gateway):
    return await client.get("/membership-revision", headers=_delivery(gateway, b""))


def _member_claims(actor, revision, body):
    return {**LOGIN, "actor": actor, "context_id": CONTEXT, "membership_revision": revision, "request_sha256": _digest(body)}


async def _mcp(client, gateway, actor, revision, name, arguments, *, request_id=1, **claims):
    name, arguments = public_call(name, arguments)
    body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                       "params": {"name": name, "arguments": arguments}}).encode()
    return await client.post("/mcp", content=body, headers={
        "accept": "application/json, text/event-stream", "content-type": "application/json",
        "mcp-protocol-version": "2025-11-25",
        cloud_origin.ORIGIN_HEADER: _proof(gateway, {**_member_claims(actor, revision, body), **claims}, version=2),
    })


def _outcome(response):
    """The tool's answer as text, and whether the call failed."""
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    return result.get("isError", False), result["content"][0]["text"]


def _govern(vault, *, open_scope=False):
    """A residual scope that denies by default; `open_scope` adds a scope that does not."""
    scopes = vault / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "residual.yaml").write_text(
        f"governance_version: 1\nid: {RESIDUAL}\nresidual: true\ndefault_deny: true\n", encoding="utf-8")
    if open_scope:
        (scopes / "side.yaml").write_text(f"governance_version: 1\nid: {SIDE}\nprojects: [side-project]\n", encoding="utf-8")
    assert not policy.load(vault).blocked


# These two wrap the imported fixtures under local names, so that ruff does not read each test's parameter as a redefinition.
@pytest.fixture
def gateway(gateway_key):  # noqa: F811
    return gateway_key


@pytest.fixture
def unswitched(cell_app):  # noqa: F811
    return cell_app


@pytest.fixture
def switched(unswitched, monkeypatch):
    monkeypatch.setenv(cloud_origin.WORKSPACE_CLAIMS_ENV, "1")
    return unswitched


@pytest.fixture
def resolved(monkeypatch):
    """Each principal, or refusal, that the cell's own resolution returned to its request."""
    seen = []
    real = principal_module.cloud_request_principal

    def spy(cell_id, *, surface):
        try:
            who = real(cell_id, surface=surface)
        except Exception as error:
            seen.append(error)
            raise
        seen.append(who)
        return who

    monkeypatch.setattr(principal_module, "cloud_request_principal", spy)
    return seen


@pytest.fixture
def shared(vault, switched, membership_key, gateway):
    """A switched cell that holds a default-closed policy and revision 5 with three members."""
    _govern(vault)

    async def scenario(client):
        return await _deliver(client, gateway, _revision(membership_key, 5))

    assert _run(switched, scenario).status_code == 200
    return switched


# ---------------------------------------------------------------- applying a revision


def test_a_unswitchedlies_a_signed_revision_and_reports_the_one_it_holds(unswitched, membership_key, gateway):
    body = _revision(membership_key, 3, SOLO)

    async def scenario(client):
        before = await _held(client, gateway)
        receipt = await _deliver(client, gateway, body)
        return before, receipt, await _held(client, gateway)

    before, receipt, held = _run(unswitched, scenario)

    assert before.status_code == 404
    claims = jwt.decode(body, options={"verify_signature": False})
    assert receipt.json() == {"revision": 3, "revision_id": claims["revision_id"], "applied": True}
    assert held.json() == {"revision": 3, "revision_id": claims["revision_id"]}


def test_a_cell_refuses_a_revision_that_the_account_service_did_not_sign(unswitched, membership_key, gateway):
    # The gateway's own key must not stand in for the account service's, or a gateway fault could add a member.
    forged = _revision(Ed25519PrivateKey.generate(), 1, SOLO)

    async def scenario(client):
        return await _deliver(client, gateway, forged), await _held(client, gateway)

    refused, held = _run(unswitched, scenario)

    assert (refused.status_code, refused.json()["code"]) == (403, "MEMBERSHIP_REVISION_REJECTED")
    assert held.status_code == 404


def test_a_cell_refuses_a_revision_for_another_cell(unswitched, membership_key, gateway):
    async def scenario(client):
        return await _deliver(client, gateway, _revision(membership_key, 1, SOLO, cell="otherabcdefgh2345"))

    refused = _run(unswitched, scenario)

    assert (refused.status_code, refused.json()["code"]) == (409, "MEMBERSHIP_REVISION_OTHER_CELL")


def test_a_cell_refuses_a_revision_for_another_tenant_once_one_is_bound(unswitched, membership_key, gateway):
    async def scenario(client):
        first = await _deliver(client, gateway, _revision(membership_key, 1, SOLO))
        other = await _deliver(client, gateway, _revision(membership_key, 2, SOLO, tenant=str(uuid.uuid4())))
        return first, other, await _held(client, gateway)

    first, other, held = _run(unswitched, scenario)

    assert first.status_code == 200
    assert (other.status_code, other.json()["code"]) == (409, "MEMBERSHIP_REVISION_OTHER_TENANT")
    assert held.json()["revision"] == 1


def test_a_cell_refuses_a_revision_that_is_not_newer(unswitched, membership_key, gateway):
    # A replayed older delivery would otherwise bring back a member whom a later revision removed.
    async def scenario(client):
        newer = await _deliver(client, gateway, _revision(membership_key, 4, SOLO))
        older = await _deliver(client, gateway, _revision(membership_key, 3, SOLO))
        equal = await _deliver(client, gateway, _revision(membership_key, 4, SOLO))
        return newer, older, equal, await _held(client, gateway)

    newer, older, equal, held = _run(unswitched, scenario)

    assert newer.status_code == 200
    assert [response.json()["code"] for response in (older, equal)] == ["MEMBERSHIP_REVISION_STALE"] * 2
    assert held.json()["revision"] == 4


def test_a_cell_answers_a_redelivered_revision_with_its_receipt_and_changes_nothing(
    vault, unswitched, membership_key, gateway
):
    # The control plane that lost a receipt reconciles by delivering the same document again.
    body = _revision(membership_key, 2, SOLO)
    record = workspace_members.record_path(vault)

    async def scenario(client):
        first = await _deliver(client, gateway, body)
        stored = (record.read_bytes(), record.stat().st_mtime_ns, record.stat().st_ino)
        again = await _deliver(client, gateway, body)
        return first, again, stored

    first, again, stored = _run(unswitched, scenario)

    assert again.status_code == 200 and again.json() == first.json()
    assert (record.read_bytes(), record.stat().st_mtime_ns, record.stat().st_ino) == stored


@pytest.mark.parametrize("claims", [
    {"members": [{"actor": OWNER, "role": "owner"}, {"actor": ALICE, "role": "owner"}]},
    {"members": [{"actor": ALICE, "role": "member"}]},
    {"members": [{"actor": OWNER, "role": "owner"}, {"actor": OWNER, "role": "member"}]},
    {"members": [{"actor": OWNER, "role": "owner"}, {"actor": ALICE, "role": "root"}]},
    {"members": [{"actor": "owner", "role": "owner"}]},
    {"revision": True},
    {"revision": 0},
    {"revision_id": "not-an-id"},
])
def test_a_cell_refuses_a_revision_that_is_not_one_workspace_with_one_owner(
    unswitched, membership_key, gateway, claims
):
    async def scenario(client):
        return await _deliver(client, gateway, _revision(membership_key, 1, SOLO, **claims))

    refused = _run(unswitched, scenario)

    assert (refused.status_code, refused.json()["code"]) == (422, "MEMBERSHIP_REVISION_INVALID")


def test_a_cell_that_does_not_read_member_claims_refuses_a_second_member(vault, unswitched, membership_key, gateway):
    # An unswitched cell serves every request as the owner, so a second member there would act as the owner.
    _govern(vault)

    async def scenario(client):
        return await _deliver(client, gateway, _revision(membership_key, 1)), await _held(client, gateway)

    refused, held = _run(unswitched, scenario)

    assert (refused.status_code, refused.json()["code"]) == (409, "MEMBERSHIP_SECOND_MEMBER_REFUSED")
    assert held.status_code == 404


@pytest.mark.parametrize("open_scope", [False, True], ids=["no governance", "a scope that does not deny by default"])
def test_a_switched_cell_with_an_open_policy_refuses_a_second_member(
    vault, switched, membership_key, gateway, open_scope
):
    # Open policy shows a new member every object without a private owner.
    if open_scope:
        _govern(vault, open_scope=True)

    async def scenario(client):
        return await _deliver(client, gateway, _revision(membership_key, 1))

    refused = _run(switched, scenario)

    assert (refused.status_code, refused.json()["code"]) == (409, "MEMBERSHIP_SECOND_MEMBER_REFUSED")


def test_a_switched_cell_with_a_default_closed_policy_accepts_a_second_member(vault, switched, membership_key, gateway):
    _govern(vault)

    async def scenario(client):
        return await _deliver(client, gateway, _revision(membership_key, 1))

    accepted = _run(switched, scenario)

    assert accepted.status_code == 200 and accepted.json()["revision"] == 1


def test_a_cell_without_the_revision_key_applies_nothing(unswitched, gateway, monkeypatch):
    monkeypatch.delenv(cloud_origin.MEMBERSHIP_PUBLIC_KEY_ENV, raising=False)

    async def scenario(client):
        return await _deliver(client, gateway, _revision(Ed25519PrivateKey.generate(), 1, SOLO))

    refused = _run(unswitched, scenario)

    assert (refused.status_code, refused.json()["code"]) == (503, "MEMBERSHIP_KEY_NOT_CONFIGURED")


# ---------------------------------------------------------------- the two proofs reach different routes


def test_a_membership_proof_cannot_call_an_mcp_tool_and_an_mcp_proof_cannot_apply_a_revision(
    shared, membership_key, gateway
):
    revision = _revision(membership_key, 9, SOLO)
    tools = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()

    async def scenario(client):
        as_tool = await client.post("/mcp", content=tools, headers={
            "accept": "application/json, text/event-stream", "content-type": "application/json",
            "mcp-protocol-version": "2025-11-25", **_delivery(gateway, tools)})
        mcp_proof = {cloud_origin.ORIGIN_HEADER: _proof(
            gateway, _member_claims(OWNER, 5, revision), version=2)}
        as_revision = await client.post("/membership-revision", content=revision, headers=mcp_proof)
        return as_tool, as_revision, await _held(client, gateway)

    as_tool, as_revision, held = _run(shared, scenario)

    assert (as_tool.status_code, as_tool.json()["code"]) == (401, "CLOUD_PROOF_REQUIRED")
    assert (as_revision.status_code, as_revision.json()["code"]) == (401, "MEMBERSHIP_PROOF_REQUIRED")
    assert held.json()["revision"] == 5


def test_a_membership_proof_binds_the_revision_that_the_gateway_forwarded(shared, membership_key, gateway):
    # A captured proof must not carry another revision within its 60 seconds.
    signed = _revision(membership_key, 6, SOLO)
    swapped = _revision(membership_key, 7, SOLO)

    async def scenario(client):
        refused = await client.post("/membership-revision", content=swapped, headers=_delivery(gateway, signed))
        return refused, await _held(client, gateway)

    refused, held = _run(shared, scenario)

    assert refused.status_code == 401
    assert held.json()["revision"] == 5


# ---------------------------------------------------------------- resolving a request against the revision


def _by_actor(seen):
    """Each actor's resolved audiences: a request resolves its principal more than once, and every time alike."""
    audiences: dict[str, set[str]] = {}
    for principal in seen:
        audiences.setdefault(principal.workspace_member.actor, set()).add(principal.audience_id)
    return audiences


def test_two_members_of_a_shared_workspace_resolve_to_two_audiences_and_never_the_owners(
    shared, gateway, resolved
):
    async def scenario(client):
        for actor in (ALICE, BOB):
            await _mcp(client, gateway, actor, 5, "bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}})

    _run(shared, scenario)

    audiences = _by_actor(resolved)
    assert set(audiences) == {ALICE, BOB}
    assert all(len(own) == 1 for own in audiences.values())
    assert audiences[ALICE] != audiences[BOB]
    assert principal_module.OWNER_AUDIENCE not in audiences[ALICE] | audiences[BOB]
    assert {p.workspace_member.context_id for p in resolved} == {CONTEXT}


def test_a_member_whose_role_is_owner_resolves_to_the_owner_audience(shared, gateway, resolved):
    async def scenario(client):
        await _mcp(client, gateway, OWNER, 5, "bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}})

    _run(shared, scenario)

    assert _by_actor(resolved) == {OWNER: {principal_module.OWNER_AUDIENCE}}


def test_a_request_that_claims_a_revision_newer_than_the_applied_one_is_unavailable(shared, gateway, resolved):
    # The gateway confirmed a revision that this cell has not applied yet; acting on the older one could keep a removed member.
    async def scenario(client):
        return await _mcp(client, gateway, ALICE, 6, "bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}})

    failed, text = _outcome(_run(shared, scenario))

    assert failed and "Retry in a few seconds" in text
    assert isinstance(resolved[0], workspace_members.WorkspaceAccessUnavailable)


def test_a_member_whom_the_applied_revision_does_not_list_is_refused(shared, gateway):
    async def scenario(client):
        return await _mcp(client, gateway, STRANGER, 5, "bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}})

    failed, text = _outcome(_run(shared, scenario))

    assert failed and "no longer a member of this workspace" in text


def test_a_request_whose_tenant_is_not_the_revisions_tenant_resolves_to_no_audience(shared, gateway, resolved):
    async def scenario(client):
        return await _mcp(client, gateway, ALICE, 5, "bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}},
                          tenant_id=OWNER)

    _run(shared, scenario)

    assert [(who.audience_id, who.resolved) for who in resolved] == [(principal_module.MOST_RESTRICTIVE_AUDIENCE, False)]


def test_a_cell_that_has_not_registered_its_vault_serves_no_content(shared, monkeypatch, gateway):
    # The revision is read from the vault the server registered; without one no record can say who may act.
    monkeypatch.setattr(workspace_members, "_SERVING_ROOT", None)

    async def scenario(client):
        return await _mcp(client, gateway, OWNER, 5, "bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}})

    failed, text = _outcome(_run(shared, scenario))

    assert failed and "cannot be read" in text


def test_a_member_is_unavailable_on_a_cell_that_has_applied_no_revision(vault, switched, gateway):
    async def scenario(client):
        return await _mcp(client, gateway, ALICE, 1, "bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}})

    failed, text = _outcome(_run(switched, scenario))

    assert failed and "Retry in a few seconds" in text


def test_a_shared_workspace_on_a_cell_that_lost_its_switch_serves_no_content(shared, monkeypatch, gateway):
    # With the switch off the cell serves the bare bearer as the owner, which must not reach a shared workspace.
    monkeypatch.delenv(cloud_origin.WORKSPACE_CLAIMS_ENV)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": dict(zip(
        ("name", "arguments"), public_call("bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}}),
        strict=True))}).encode()

    async def scenario(client):
        return await client.post("/mcp", content=body, headers={
            "accept": "application/json, text/event-stream", "content-type": "application/json",
            "mcp-protocol-version": "2025-11-25", "authorization": f"Bearer {TOKEN}"})

    failed, text = _outcome(_run(shared, scenario))

    assert failed and cloud_origin.WORKSPACE_CLAIMS_ENV in text


def test_a_workspace_with_one_member_serves_the_bare_bearer_as_before(unswitched, membership_key, gateway):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": dict(zip(
        ("name", "arguments"), public_call("bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}}),
        strict=True))}).encode()

    async def scenario(client):
        await _deliver(client, gateway, _revision(membership_key, 1, SOLO))
        return await client.post("/mcp", content=body, headers={
            "accept": "application/json, text/event-stream", "content-type": "application/json",
            "mcp-protocol-version": "2025-11-25", "authorization": f"Bearer {TOKEN}"})

    failed, _ = _outcome(_run(unswitched, scenario))

    assert not failed


# ---------------------------------------------------------------- two members do not share a retry identity


def _hold(vault, number, members, monkeypatch):
    """The cell serves `vault` and holds this revision, as if the gateway had delivered it, for a test that binds its principal itself."""
    monkeypatch.setattr(workspace_members, "_SERVING_ROOT", vault)
    state_paths.ensure_vault_state_dir(vault)
    revision = workspace_members.Revision(TENANT, CELL_ID, number, str(uuid.uuid4()),
                                          {entry["actor"]: entry["role"] for entry in members})
    write_atomic(workspace_members.record_path(vault), revision.stored())


def _member_principal(actor, context=CONTEXT):
    return replace(
        principal_module.owner_principal(surface="mcp"),
        audience_id=f"member-{actor}", issuer_family="cell-family",
        client_binding=cloud_origin.Origin(**LOGIN).client_binding(),
        workspace_member=principal_module.WorkspaceMember(actor, context, 5))


@pytest.mark.parametrize("explicit", [False, True], ids=["implicit retry identity", "explicit idempotency key"])
def test_the_same_command_from_two_members_or_two_contexts_through_one_client_writes_once_for_each(tmp_path, monkeypatch, explicit):
    """Catches a retry scope that two members share: the second member's save would come back as the first one's replay."""
    runs = []

    def leaf(vault, **kwargs):  # noqa: ANN001, ANN003, ARG001
        runs.append(1)
        return {"written": len(runs)}

    command = SimpleNamespace(name="mutate", leaf=leaf, read_only=False, executor="cell")
    vault = tmp_path / "vault"
    (vault / "Knowledge Base").mkdir(parents=True)
    manager = writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=tmp_path / "state"))
    monkeypatch.setattr(writer_lease, "get_manager", lambda: manager)
    # One client and one MCP session carry the same call; nothing but the member tells the two senders apart.
    monkeypatch.setattr(command_surface, "mcp_request_id", lambda: str(uuid.uuid4()))
    monkeypatch.setattr(command_surface, "mcp_idempotency_key", lambda: "same-key-from-one-client" if explicit else None)
    monkeypatch.setattr(command_surface, "_request_dependencies", lambda: None)
    bound = command_surface.bind_vault(leaf, vault, command=command)
    _hold(vault, 5, SHARED, monkeypatch)  # the membership fence at commit admits both senders

    def send(actor, context):
        with principal_module.request_scope(_member_principal(actor, context)):
            return bound(note="the same text")

    send(ALICE, CONTEXT)
    send(BOB, CONTEXT)
    send(ALICE, OTHER_CONTEXT)
    send(ALICE, CONTEXT)

    assert len(runs) == 3  # each member's work context writes once; Alice's repeat in her first context replays


def test_a_member_principal_keeps_its_member_through_a_signed_download_capability():
    """Catches a capability that drops the member: the download would then act without the actor and context that its retry and cache keys need."""
    member = _member_principal(ALICE)

    token = upload_tokens.mint_principal("signing-root-for-the-member-tests", member)
    carried = upload_tokens.bound_principal(token, "signing-root-for-the-member-tests")

    assert carried.workspace_member == member.workspace_member
    assert carried.audience_id == member.audience_id


# ---------------------------------------------------------------- the wire contract


def test_the_cell_matches_the_workspace_claims_contract():
    """Catches a cell constant that drifts from the contract the gateway and account service sign against."""
    contract = json.loads((ROOT / "infra/contracts/cloud-workspace-claims-v1.json").read_text())
    proofs, revision = contract["proofs"], contract["membership_revision"]

    assert contract["headers"]["origin_proof"] == cloud_origin.ORIGIN_HEADER
    assert proofs["audience"] == "exomem-cloud-origin"
    assert proofs["lifetime_seconds"] == cloud_origin._PROOF_LIFETIME
    assert set(proofs["common_fields"]) | {"purpose"} == set(cloud_origin._PROOF_FIELDS)
    assert tuple(proofs["member"]["fields"]) == tuple(cloud_origin.Member.__dataclass_fields__)
    assert set(proofs["system_purposes"]) - {"rule"} == set(cloud_origin.SYSTEM_PURPOSES)
    assert proofs["system_purposes"]["membership-revision"]["fields"] == ["purpose", "request_sha256"]
    assert proofs["purposes"]["mcp"]["fields"] == ["purpose", "request_sha256"]
    assert revision["audience"] == workspace_members.AUDIENCE
    assert revision["public_key_env"] == cloud_origin.MEMBERSHIP_PUBLIC_KEY_ENV
    assert tuple(revision["member"]["roles"]) == workspace_members.ROLES
    assert revision["limits"] == {"max_members": workspace_members.MAX_MEMBERS,
                                  "max_body_bytes": workspace_members.MAX_REVISION_BYTES}
    assert set(revision["claims"]) == set(workspace_members._SIGNED_FIELDS)
    assert set(revision["receipt"]) == set(workspace_members.Revision("t", "c", 1, "i", {}).receipt())
