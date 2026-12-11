"""The source half of a directed release: the approval, the ticket, the seal, the ciphertext and the outcome.

govern-workspaces-and-releases: an export approval lets one transfer seal one draft for one destination and purpose.
These tests drive the seal through the governance tool of a switched cell, and the control plane's three source routes
through its HTTP app, with real age encryption. Each refusal must leave no ciphertext and no transfer record.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

import pytest
from test_governed_workspace_claims import (  # noqa: F401 - the fixtures that the imported ones request by name
    LOGIN,
    _digest,
    _proof,
    cell_app,
    gateway_key,
)
from test_workspace_members import (  # noqa: F401 - fixtures that these tests build on
    ALICE,
    BOB,
    CONTEXT,
    OWNER,
    SHARED,
    TENANT,
    _deliver,
    _govern,
    _mcp,
    _outcome,
    _revision,
    _run,
    gateway,
    membership_key,
    shared,
    switched,
    unswitched,
)

from evermatter import cloud_origin, download_links, reserved_paths
from evermatter.governance import (
    bridges,
    policy,
    release_payload,
    release_transfer,
    workspace_members,
)
from evermatter.governance import principal as principal_module
from evermatter.governance.principal import (
    RequestPrincipal,
    WorkspaceMember,
    library_scope,
    owner_principal,
)


# These wrap the imported fixtures under local names, so that ruff does not read each test's parameter as a redefinition.
@pytest.fixture
def cell(shared):  # noqa: F811
    return shared


@pytest.fixture
def proof_key(gateway):  # noqa: F811
    return gateway


@pytest.fixture
def revision_key(membership_key):  # noqa: F811
    return membership_key


@pytest.fixture
def switched_cell(switched):  # noqa: F811
    return switched


TRANSFER = "3f6c1d2e-9a4b-4c8d-8e7f-1a2b3c4d5e6f"
OTHER_TRANSFER = "8b7a6c5d-4e3f-4a2b-9c1d-0e9f8a7b6c5d"
APPROVAL = "01ARZ3NDEKTSV4RRFFQ69G5FC0"
SWITCH = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
DRAFT = "Knowledge Base/Notes/Drafts/lesson.md"
DRAFT_TEXT = "Check a result twice before sharing it with anyone outside the team.\n"
SOURCE = "Knowledge Base/Notes/Research/private-source.md"
SOURCE_TEXT = "---\nexomem_id: 00000000-0000-4000-8000-000000000301\ntitle: Private source\n---\nWhat the team learned.\n"
SOURCE_REF = "exomem://memory/00000000-0000-4000-8000-000000000301"
DESTINATION = "7d6e5f4a-3b2c-4d1e-8f9a-0b1c2d3e4f5a"
PURPOSE = "share-lesson"
GOVERNANCE = "Knowledge Base/_Governance"


@pytest.fixture(scope="module")
def age_keys(tmp_path_factory):
    """One age identity and its recipient, made with the binary that the cell image installs."""
    identity = tmp_path_factory.mktemp("age") / "identity.txt"
    subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)
    recipient = subprocess.run(["age-keygen", "-y", str(identity)], check=True, capture_output=True, text=True)
    return recipient.stdout.strip(), identity


def _ticket(age_keys, **overrides) -> bytes:
    ticket = {"transfer_id": TRANSFER, "approval_id": APPROVAL, "destination": DESTINATION, "purpose": PURPOSE,
              "recipient": age_keys[0], "expires_at": int(time.time()) + 3600, **overrides}
    return json.dumps(ticket).encode()


def _write(vault: Path, relative: str, text: str) -> Path:
    target = vault / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def _grant_document(vault: Path, name: str, text: str) -> Path:
    return _write(vault, f"{GOVERNANCE}/grants/{name}.yaml", text)


def _approve(vault: Path, *, draft_text: str = DRAFT_TEXT, bound_source: bool = False, **fields) -> None:
    """A draft, and the export approval that fingerprints its exact bytes (and the bound source's version)."""
    _write(vault, DRAFT, draft_text)
    bridge_of = "[]"
    if bound_source:
        _write(vault, SOURCE, SOURCE_TEXT)
        live = bridges.current_dependency(
            vault, SOURCE_REF, policy=policy.load(vault), audience=principal_module.UNNAMED_AUDIENCE_PROBE)
        assert live is not None
        bridge_of = (f"\n  - ref: '{live.ref}'\n    path: '{live.path}'\n    content_hash: {live.content_hash}\n"
                     f"    restriction_signature: {live.restriction_signature}")
    document = {"id": APPROVAL, "destination": DESTINATION, "purpose": PURPOSE,
                "content_hash": hashlib.sha256(draft_text.encode()).hexdigest(), **fields}
    _grant_document(vault, APPROVAL, (
        "governance_version: 1\nkind: export-approval\n" + f"id: {document['id']}\npath: '{DRAFT}'\n"
        f"destination: {document['destination']}\npurpose: {document['purpose']}\n"
        f"content_hash: {document['content_hash']}\nbridge_of: {bridge_of}\n"))
    policy._CACHE.clear()
    policy._LAST_GOOD.clear()
    assert not policy.load(vault).blocked and [item.id for item in policy.load(vault).export_approvals] == [APPROVAL]


def _held(vault: Path) -> list[str]:
    """Every file the source keeps for transfers, by name."""
    return sorted(path.name for path in release_transfer.state_dir(vault).iterdir())


def _owner_seal(vault: Path, transfer: str = TRANSFER):
    with library_scope(), reserved_paths._owner_authority_scope("govern_memory"):
        return release_transfer.seal(vault, transfer, owner_principal(surface="library"))


def _refusal(vault: Path, transfer: str = TRANSFER) -> release_transfer.ReleaseRefused:
    with pytest.raises(release_transfer.ReleaseRefused) as refused:
        _owner_seal(vault, transfer)
    return refused.value


@pytest.fixture
def workspace(vault, switched_cell, revision_key):
    """A vault whose cell holds membership revision 5, which names the workspace that a seal puts in its manifest."""
    _govern(vault)  # a second member needs a default-closed policy
    workspace_members.apply(vault, _revision(revision_key, 5))
    return vault


@pytest.fixture
def direct(vault, workspace, age_keys):
    """A vault with an approved draft and a delivered ticket, sealed by the owner in process."""
    _govern(vault)
    _approve(vault)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))
    return vault


def _decrypt(age_keys, ciphertext: bytes) -> tuple[dict, bytes]:
    plain = subprocess.run(["age", "-d", "-i", str(age_keys[1])], input=ciphertext, capture_output=True, check=True)
    manifest, _, content = plain.stdout.partition(b"\n")
    return json.loads(manifest), content


# ---------------------------------------------------------------- the policy kinds


def test_an_export_approval_is_not_a_release_grant_and_no_bridge_serves_it(vault, proof_key):
    _govern(vault)
    _approve(vault)

    loaded = policy.load(vault)
    with library_scope(), reserved_paths._owner_authority_scope("govern_memory"):
        served = bridges.resolve_approved_abstraction(vault, APPROVAL, policy=loaded, audience="external")

    assert loaded.release_grants == ()
    assert (served.allowed, served.reason) == (False, bridges.RELEASE_UNAPPROVED)


# ---------------------------------------------------------------- the seal, through the tool of a switched cell


def _govern_call(client, proof_key, actor, operation, transfer=TRANSFER, revision=5):
    return _mcp(client, proof_key, actor, revision, "govern_memory", {"operation": operation, "transfer_id": transfer})


def test_an_administrator_seals_the_approved_draft_and_only_the_destination_key_reads_it(cell, vault, proof_key, age_keys):
    _approve(vault)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))

    async def scenario(client):
        return await _govern_call(client, proof_key, BOB, "release")

    failed, text = _outcome(_run(cell, scenario))

    assert not failed
    assert json.loads(text)["user_summary"].startswith("The release is sealed and waiting for the destination.")
    ciphertext = (release_transfer.state_dir(vault) / f"ciphertext-{TRANSFER}.age").read_bytes()
    assert DRAFT_TEXT.encode() not in ciphertext
    manifest, content = _decrypt(age_keys, ciphertext)
    assert content == DRAFT_TEXT.encode()
    assert manifest == {
        "transfer_id": TRANSFER, "source_workspace": TENANT, "destination_workspace": DESTINATION,
        "content_sha256": hashlib.sha256(DRAFT_TEXT.encode()).hexdigest(), "purpose": PURPOSE}
    assert _held(vault) == [f"ciphertext-{TRANSFER}.age", f"record-{APPROVAL}.json", f"ticket-{TRANSFER}.json"]


def test_a_member_who_is_not_an_approver_can_neither_seal_nor_read_a_transfer(cell, vault, proof_key, age_keys):
    _approve(vault)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))

    async def scenario(client):
        sealed_by_member = await _govern_call(client, proof_key, ALICE, "release")
        sealed = await _govern_call(client, proof_key, OWNER, "release")
        read_by_member = await _govern_call(client, proof_key, ALICE, "release-status")
        read_by_administrator = await _govern_call(client, proof_key, BOB, "release-status")
        return sealed_by_member, sealed, read_by_member, read_by_administrator

    by_member, sealed, read_by_member, read_by_administrator = (_outcome(item) for item in _run(cell, scenario))

    assert by_member[0] and "cannot release or read releases" in by_member[1]
    assert not sealed[0]
    assert read_by_member[0] and "cannot release or read releases" in read_by_member[1]
    assert not read_by_administrator[0] and "sealed-awaiting-receipt" in read_by_administrator[1]
    assert DESTINATION not in read_by_administrator[1]


def test_a_requester_whom_the_current_revision_demotes_is_refused_under_the_lease(direct, switched_cell, revision_key, age_keys):
    # The principal was resolved at revision 5, where Bob was an administrator; revision 6 is what the cell holds when it seals.
    demoted = [{"actor": OWNER, "role": "owner"}, {"actor": BOB, "role": "member"}]
    workspace_members.apply(direct, _revision(revision_key, 6, demoted))
    as_of_revision_five = RequestPrincipal(
        audience_id="bob", workspace_member=WorkspaceMember(BOB, CONTEXT, 5))

    with pytest.raises(release_transfer.ReleaseRefused) as refused, library_scope(), reserved_paths._owner_authority_scope(
        "govern_memory"
    ):
        release_transfer.seal(direct, TRANSFER, as_of_revision_five)

    assert refused.value.code == "RELEASE_NOT_AUTHORISED"
    assert _held(direct) == [f"ticket-{TRANSFER}.json"]


# ---------------------------------------------------------------- each refusal leaves no ciphertext and no record


def _nothing_sealed(vault: Path) -> bool:
    return not any(name.startswith(("ciphertext-", "record-")) for name in _held(vault))


def test_a_request_before_the_ticket_arrives_is_told_to_retry(vault, proof_key):
    _govern(vault)
    _approve(vault)

    refused = _refusal(vault)

    assert (refused.code, refused.status, refused.retry_after) == ("RELEASE_TICKET_PENDING", 503, 5)
    assert refused.reason == "This release is still being prepared."
    assert "Ask again in a few seconds" in str(refused).splitlines()[0]
    assert _nothing_sealed(vault)


def test_an_expired_ticket_is_refused(vault, proof_key, age_keys):
    _govern(vault)
    _approve(vault)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys, expires_at=int(time.time()) - 1))

    assert _refusal(vault).code == "RELEASE_TICKET_EXPIRED"
    assert _nothing_sealed(vault)


def test_an_approval_that_left_policy_before_the_seal_seals_nothing(direct):
    (direct / GOVERNANCE / "grants" / f"{APPROVAL}.yaml").unlink()
    policy._CACHE.clear()
    policy._LAST_GOOD.clear()

    assert _refusal(direct).code == "RELEASE_APPROVAL_MISSING"
    assert _nothing_sealed(direct)


@pytest.mark.parametrize("field", ["destination", "purpose"])
def test_a_ticket_for_another_destination_or_purpose_than_the_approval_is_refused(vault, proof_key, age_keys, field):
    _govern(vault)
    _approve(vault)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys, **{field: "someone-else"}))

    assert _refusal(vault).code == "RELEASE_TICKET_MISMATCH"
    assert _nothing_sealed(vault)


def test_exports_switched_off_refuse_every_seal_whatever_the_approvals_say(direct):
    _grant_document(direct, SWITCH, f"governance_version: 1\nid: {SWITCH}\nkind: transfer-switch\ndirection: export\nenabled: false\n")
    policy._CACHE.clear()
    policy._LAST_GOOD.clear()

    assert _refusal(direct).code == "RELEASE_EXPORTS_OFF"
    assert _nothing_sealed(direct)


def test_a_draft_that_changed_after_approval_is_refused(direct):
    _write(direct, DRAFT, DRAFT_TEXT + "One more sentence.\n")

    assert _refusal(direct).code == "RELEASE_STALE"
    assert _nothing_sealed(direct)


def test_a_source_that_changed_after_approval_is_refused(vault, proof_key, age_keys):
    _govern(vault)
    _approve(vault, bound_source=True)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))
    _write(vault, SOURCE, SOURCE_TEXT + "A later edit.\n")

    assert _refusal(vault).code == "RELEASE_STALE"
    assert _nothing_sealed(vault)


def test_a_source_that_is_unchanged_lets_the_seal_through(vault, workspace, age_keys):
    _govern(vault)
    _approve(vault, bound_source=True)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))

    sealed = _owner_seal(vault)

    assert sealed["state"] == "sealed-awaiting-receipt"


def test_a_vault_with_no_membership_revision_is_not_a_workspace_and_seals_nothing(vault, proof_key, age_keys):
    _govern(vault)
    _approve(vault)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))

    assert _refusal(vault).code == "RELEASE_NOT_A_WORKSPACE"
    assert _nothing_sealed(vault)


def test_the_manifest_names_the_workspace_and_no_cell_or_pod(direct, age_keys):
    _owner_seal(direct)

    ciphertext = (release_transfer.state_dir(direct) / f"ciphertext-{TRANSFER}.age").read_bytes()
    plain = subprocess.run(["age", "-d", "-i", str(age_keys[1])], input=ciphertext, capture_output=True, check=True)

    assert _decrypt(age_keys, ciphertext)[0]["source_workspace"] == TENANT
    assert b"cellabcdefgh2345" not in plain.stdout


def test_a_draft_over_the_payload_cap_is_refused_and_one_at_the_cap_seals(vault, workspace, age_keys):
    _govern(vault)
    at_cap = "x" * (release_transfer.MAX_PAYLOAD_BYTES - 1) + "\n"
    _approve(vault, draft_text=at_cap + "x")
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))

    refused = _refusal(vault)

    assert refused.code == "RELEASE_TOO_LARGE" and "256 KiB" in refused.reason
    assert _nothing_sealed(vault)
    _approve(vault, draft_text=at_cap)
    assert _owner_seal(vault)["state"] == "sealed-awaiting-receipt"


def test_one_approval_seals_one_transfer_even_after_the_governance_store_is_restored(direct, age_keys):
    document = (direct / GOVERNANCE / "grants" / f"{APPROVAL}.yaml").read_bytes()
    sealed = _owner_seal(direct)
    # The approver revokes the approval, then the governance store comes back from an older backup that still holds it.
    (direct / GOVERNANCE / "grants" / f"{APPROVAL}.yaml").unlink()
    (direct / GOVERNANCE / "grants" / f"{APPROVAL}.yaml").write_bytes(document)
    policy._CACHE.clear()
    policy._LAST_GOOD.clear()
    release_transfer.accept_ticket(direct, OTHER_TRANSFER, _ticket(age_keys, transfer_id=OTHER_TRANSFER))

    spent = _refusal(direct, OTHER_TRANSFER)

    assert sealed["state"] == "sealed-awaiting-receipt"
    assert spent.code == "RELEASE_APPROVAL_SPENT"
    assert not (release_transfer.state_dir(direct) / f"ciphertext-{OTHER_TRANSFER}.age").exists()


def test_sealing_the_same_transfer_again_answers_the_record_and_keeps_the_ciphertext(direct):
    first = _owner_seal(direct)
    ciphertext = (release_transfer.state_dir(direct) / f"ciphertext-{TRANSFER}.age").read_bytes()

    again = _owner_seal(direct)

    assert again["state"] == first["state"] and again["sealed_at"] == first["sealed_at"]
    assert (release_transfer.state_dir(direct) / f"ciphertext-{TRANSFER}.age").read_bytes() == ciphertext


# ---------------------------------------------------------------- source identity


SOURCE_PAGE = "Knowledge Base/Notes/source-page.md"
ATTACHMENT = "Knowledge Base/Notes/chart.png"
GRANT = "v4.1900000000." + "ab" * 8 + "." + "cd" * 32
IDENTITY_CASES = {
    "a wikilink to a page": "See [[source-page]] for the background.\n",
    "a wikilink embed of a file": "![[chart.png]]\n",
    "a Markdown link to a vault file": "See [the source](../source-page.md).\n",
    "a Markdown embed of a vault file": "![chart](../chart.png)\n",
    "a memory reference": "Taken from exomem://memory/00000000-0000-4000-8000-000000000999.\n",
    "a collection row reference": "Row abcdefg.abcd holds the figure.\n",
    "source frontmatter": "---\ntitle: Private\n---\nA lesson.\n",
    "a signed grant": f"Fetch it with {GRANT} before noon.\n",
    "a download link": "Fetch it at https://cell.example/download?grant=anything now.\n",
}


@pytest.mark.parametrize("draft_text", IDENTITY_CASES.values(), ids=IDENTITY_CASES.keys())
def test_a_draft_that_names_anything_of_the_source_vault_is_refused_at_the_seal(vault, proof_key, age_keys, draft_text):
    _govern(vault)
    _write(vault, SOURCE_PAGE, "# Source page\n\nPrivate background.\n")
    _write(vault, ATTACHMENT, "not really a picture")
    _approve(vault, draft_text=draft_text)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))

    refused = _refusal(vault)

    assert refused.code == "RELEASE_SOURCE_IDENTITY"
    assert "Remove it from the draft" in refused.fix
    assert _nothing_sealed(vault)


LISTS_THE_VAULT = "a wikilink embed of a file"


@pytest.mark.parametrize(
    "draft_text", [text for name, text in IDENTITY_CASES.items() if name != LISTS_THE_VAULT],
    ids=[name for name in IDENTITY_CASES if name != LISTS_THE_VAULT])
def test_only_a_wikilink_to_an_attachment_makes_the_check_list_the_vault(vault, proof_key, monkeypatch, draft_text):
    # The check's cost follows the payload: no resolver of another kind may walk the vault.
    _write(vault, SOURCE_PAGE, "# Source page\n\nPrivate background.\n")
    _write(vault, ATTACHMENT, "not really a picture")

    def listing(_root):
        raise AssertionError("the check listed the vault")

    monkeypatch.setattr(release_payload, "_vault_files", listing)

    assert release_payload.source_identity(vault, DRAFT, draft_text.encode()) is not None
    assert release_payload.source_identity(vault, DRAFT, DRAFT_TEXT.encode()) is None


def test_a_short_download_id_that_the_server_holds_is_refused_at_the_seal(vault, proof_key, age_keys, monkeypatch):
    monkeypatch.setattr(download_links, "_serving", True)
    link = download_links.shorten("a-grant", int(time.time()) + 600)
    _govern(vault)
    _approve(vault, draft_text=f"Open {link} to see it.\n")
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))

    assert _refusal(vault).code == "RELEASE_SOURCE_IDENTITY"


def test_a_plain_lesson_about_a_known_word_seals(vault, workspace, age_keys):
    # Words that merely resemble a page title are not references: only a resolver's match refuses.
    _govern(vault)
    _write(vault, SOURCE_PAGE, "# Source page\n")
    _approve(vault, draft_text="The source of an error is often the page you did not read.\n")
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))

    assert _owner_seal(vault)["state"] == "sealed-awaiting-receipt"


# ---------------------------------------------------------------- the three source routes


def _step(proof_key, transfer=TRANSFER, body=b"", *, purpose="release-transfer", **claims):
    extra = {"source_workspace_sha256": _digest(b"source")} if purpose == "release-import" else {}
    return {cloud_origin.ORIGIN_HEADER: _proof(proof_key, {
        **LOGIN, "target_sha256": _digest(transfer.encode()), "request_sha256": _digest(body), **extra, **claims,
    }, version=1, purpose=purpose)}


async def _post(client, proof_key, path_transfer, step, body, **options):
    return await client.post(f"/release-transfer/{path_transfer}/{step}", content=body,
                             headers=_step(proof_key, options.pop("proves", path_transfer), body, **options))


async def _collect(client, proof_key, transfer=TRANSFER, **options):
    return await client.get(f"/release-transfer/{transfer}/ciphertext",
                            headers=_step(proof_key, options.pop("proves", transfer), b"", **options))


def test_the_control_plane_delivers_the_ticket_collects_the_ciphertext_and_reports_the_outcome(
    cell, vault, proof_key, age_keys
):
    _approve(vault)
    ticket = _ticket(age_keys)

    async def scenario(client):
        delivered = await _post(client, proof_key, TRANSFER, "ticket", ticket)
        redelivered = await _post(client, proof_key, TRANSFER, "ticket", ticket)
        early = await _collect(client, proof_key)
        sealed = await _govern_call(client, proof_key, BOB, "release")
        collected = await _collect(client, proof_key)
        imported = json.dumps({"outcome": "imported"}).encode()
        reported = await _post(client, proof_key, TRANSFER, "outcome", imported)
        reported_again = await _post(client, proof_key, TRANSFER, "outcome", imported)
        contradicted = await _post(client, proof_key, TRANSFER, "outcome", json.dumps({"outcome": "failed"}).encode())
        gone = await _collect(client, proof_key)
        status = await _govern_call(client, proof_key, BOB, "release-status")
        return delivered, redelivered, early, sealed, collected, reported, reported_again, contradicted, gone, status

    delivered, redelivered, early, sealed, collected, reported, reported_again, contradicted, gone, status = _run(
        cell, scenario)

    assert (delivered.status_code, redelivered.status_code) == (200, 200)
    assert (early.status_code, early.json()["code"], early.headers["retry-after"]) == (409, "RELEASE_NOT_SEALED", "5")
    assert not _outcome(sealed)[0]
    assert collected.status_code == 200 and _decrypt(age_keys, collected.content)[1] == DRAFT_TEXT.encode()
    assert (reported.status_code, reported_again.status_code) == (200, 200)
    assert (contradicted.status_code, contradicted.json()["code"]) == (409, "RELEASE_OUTCOME_CONFLICT")
    assert (gone.status_code, gone.json()["code"]) == (410, "RELEASE_CIPHERTEXT_DISCARDED")
    assert not (release_transfer.state_dir(vault) / f"ciphertext-{TRANSFER}.age").exists()
    assert "imported" in _outcome(status)[1]


def test_a_different_ticket_for_a_transfer_that_holds_one_is_refused(cell, vault, proof_key, age_keys):
    first, second = _ticket(age_keys), _ticket(age_keys, destination="another-destination")

    async def scenario(client):
        return await _post(client, proof_key, TRANSFER, "ticket", first), await _post(client, proof_key, TRANSFER, "ticket", second)

    kept, refused = _run(cell, scenario)

    assert kept.status_code == 200
    assert (refused.status_code, refused.json()["code"]) == (409, "RELEASE_TICKET_CONFLICT")


@pytest.mark.parametrize("extra", [{"destination_cell": "cell-b"}, {"pod": "pod-0"}])
def test_a_ticket_that_carries_any_other_identifier_is_refused_so_the_store_keeps_none(cell, vault, proof_key, age_keys, extra):
    body = json.dumps({**json.loads(_ticket(age_keys)), **extra}).encode()

    async def scenario(client):
        return await _post(client, proof_key, TRANSFER, "ticket", body)

    refused = _run(cell, scenario)

    assert (refused.status_code, refused.json()["code"]) == (400, "RELEASE_TICKET_INVALID")
    assert _held(vault) == []


def test_a_proof_for_one_transfer_delivers_collects_and_reports_nothing_of_another(cell, vault, proof_key, age_keys):
    _approve(vault)
    release_transfer.accept_ticket(vault, TRANSFER, _ticket(age_keys))
    other_body = _ticket(age_keys, transfer_id=OTHER_TRANSFER)

    async def scenario(client):
        await _govern_call(client, proof_key, BOB, "release")
        delivered = await _post(client, proof_key, OTHER_TRANSFER, "ticket", other_body, proves=TRANSFER)
        collected = await _collect(client, proof_key, TRANSFER, proves=OTHER_TRANSFER)
        reported = await _post(client, proof_key, TRANSFER, "outcome", b'{"outcome":"failed"}', proves=OTHER_TRANSFER)
        return delivered, collected, reported

    answers = _run(cell, scenario)

    assert [answer.status_code for answer in answers] == [401, 401, 401]
    assert [answer.json()["code"] for answer in answers] == ["RELEASE_PROOF_REQUIRED"] * 3
    assert _held(vault) == [f"ciphertext-{TRANSFER}.age", f"record-{APPROVAL}.json", f"ticket-{TRANSFER}.json"]


def test_only_the_release_transfer_proof_reaches_the_release_transfer_routes(cell, vault, proof_key, age_keys, revision_key):
    ticket = _ticket(age_keys)
    member_proof = {cloud_origin.ORIGIN_HEADER: _proof(proof_key, {
        **LOGIN, "actor": OWNER, "context_id": CONTEXT, "membership_revision": 5, "request_sha256": _digest(ticket)}, version=2)}

    async def scenario(client):
        by_purpose = {
            purpose: await _post(client, proof_key, TRANSFER, "ticket", ticket, purpose=purpose)
            for purpose in ("release-import", "membership-revision", "import-recipient", "mcp")
        }
        by_member = await client.post(f"/release-transfer/{TRANSFER}/ticket", content=ticket, headers=member_proof)
        # The same release-transfer proof must not apply a membership revision or look up an import recipient.
        revision = _revision(revision_key, 9, SHARED)
        as_revision = await client.post("/membership-revision", content=revision,
                                        headers=_step(proof_key, TRANSFER, revision))
        return by_purpose, by_member, as_revision

    by_purpose, by_member, as_revision = _run(cell, scenario)

    assert {purpose: answer.status_code for purpose, answer in by_purpose.items()} == dict.fromkeys(by_purpose, 401)
    assert by_member.status_code == 401
    assert as_revision.status_code == 401
    assert _held(vault) == []


def test_a_sealed_export_with_no_outcome_stays_sealed_awaiting_receipt(direct, monkeypatch):
    _owner_seal(direct)
    now = time.time
    monkeypatch.setattr(release_transfer.time, "time", lambda: now() + 10 * 86400)

    with library_scope(), reserved_paths._owner_authority_scope("govern_memory"):
        shown = release_transfer.status(direct, TRANSFER, owner_principal(surface="library"))

    assert shown["state"] == "sealed-awaiting-receipt"
    assert shown["outcome"] == "The release is sealed and the destination has not reported a result yet."

