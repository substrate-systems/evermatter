"""Real custody/session coverage for vocabulary-authority activation."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import test_authorization_session_wire_reconnect as wire
from starlette.testclient import TestClient

from evermatter import (
    commands,
    entity_types,
    init,
    vocabulary_admission,
    vocabulary_authority,
    vocabulary_control,
    writer_lease,
)
from evermatter.governance import (
    authorization_custody,
    authorization_serving_membership,
    authorization_session_authority,
    authorization_session_lifecycle,
    store,
)
from evermatter.governance.principal import RequestPrincipal, request_scope


def _publish_floor_two(custody: authorization_custody.AuthorizationCustody) -> None:
    """Publish the authenticated floor-two successor used by activation."""

    control = custody.control
    keyring = custody.keyring
    provisional = authorization_custody.AuthorizationControlRecord(
        version=2,
        keyring_id=control.keyring_id,
        cell_id=control.cell_id,
        logical_vault_id=control.logical_vault_id,
        registry_attachment_id=control.registry_attachment_id,
        attachment_epoch=control.attachment_epoch,
        governance_enrolled=True,
        activation_store_id=control.activation_store_id,
        activation_epoch=control.activation_epoch,
        activation_state_digest=control.activation_state_digest,
        serving_membership_epoch=control.serving_membership_epoch,
        serving_membership_digest="0" * 64,
        issued_at=control.issued_at,
        expires_at=control.expires_at,
        signing_key_id=control.signing_key_id,
        vocabulary_authority_floor=2,
    )
    attestation = authorization_serving_membership.ReplicaReadinessAttestation(
        version=1,
        epoch=1,
        replica_id=custody.local_replica_id,
        state="SERVING",
        software_version=authorization_custody.runtime_software_version(),
        schema_version=4,
        cell_id=control.cell_id,
        active_key_id=keyring.active_key_id,
        accepted_key_ids=(keyring.active_key_id,),
        control_digest=authorization_custody.control_attestation_digest(provisional),
        keyring_digest=authorization_custody.keyring_attestation_digest(keyring),
        attested_at=control.issued_at,
        expires_at=control.expires_at,
        issuance_stopped=False,
        no_in_flight=False,
        signing_key_id=keyring.active_key_id,
    )
    membership = authorization_serving_membership.encode_serving_membership(
        authorization_serving_membership.ServingMembershipEpoch(
            version=1,
            epoch=1,
            cell_id=control.cell_id,
            logical_vault_id=control.logical_vault_id,
            previous_epoch_digest=None,
            issued_at=control.issued_at,
            expires_at=control.expires_at,
            replicas=(attestation,),
            signing_key_id=keyring.active_key_id,
        ),
        verifier_keys={keyring.active_key_id: keyring.active_key.key},
    )
    target = authorization_custody.AuthorizationControlRecord(
        **{
            **{
                field: getattr(provisional, field)
                for field in provisional.__dataclass_fields__
            },
            "serving_membership_digest": authorization_serving_membership.serving_membership_digest(
                membership
            ),
        }
    )
    control_path = custody.control_path
    membership_path = Path(os.environ[authorization_custody.MEMBERSHIP_FILE_ENV])
    control_path.write_bytes(
        authorization_custody._signed_control_bytes(  # noqa: SLF001 - test fixture publication
            target, signing_key=keyring.active_key.key
        )
    )
    membership_path.write_bytes(membership)
    control_path.chmod(0o600)
    membership_path.chmod(0o600)


def _principal(context: authorization_session_lifecycle.AuthorizationSessionContext) -> RequestPrincipal:
    return RequestPrincipal(
        audience_id=context.principal_id,
        surface="test",
        authorization_session_id=context.session_id,
        issuer_family=context.issuer_family,
        verified_authorization_session=context,
    )


@dataclass
class _Activated:
    """A vault whose vocabulary authority runs v2, with a delegate's open authorization session."""

    vault: Path
    registry_path: Path
    registry_before: bytes
    now: int
    audience: str
    bearer: str
    replica: Any
    custody: authorization_custody.AuthorizationCustody
    context: authorization_session_lifecycle.AuthorizationSessionContext
    principal: RequestPrincipal
    authority: vocabulary_authority.VocabularyAuthority
    manager: writer_lease.LeaseManager
    control: vocabulary_control.VocabularyControl


def _activate_v2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Activated:
    """Activate v2 for a delegate session that the policy withholds the entity type registry from."""
    vault = tmp_path / "vault"
    init.init_vault(vault)
    registry_path = entity_types.extension_registry_path(vault)
    registry_path.write_text("schema_version: 1\nentity_types: {}\n", encoding="utf-8")
    registry_before = registry_path.read_bytes()
    audience, issuer = wire._service_identity()
    governance = vault / "Knowledge Base" / "_Governance"
    (governance / "scopes").mkdir(parents=True)
    (governance / "rules").mkdir()
    (governance / "scopes" / "vocabulary-session.yaml").write_text(
        "governance_version: 1\n"
        f"id: {wire.SCOPE_ID}\n"
        f'paths: ["{registry_path.relative_to(vault / "Knowledge Base").as_posix()}"]\n',
        encoding="utf-8",
    )
    (governance / "rules" / "vocabulary-session.yaml").write_text(
        "governance_version: 1\n"
        f"id: {wire.RULE_ID}\n"
        f'scope_ids: ["{wire.SCOPE_ID}"]\n'
        f"audience: {audience}\n"
        "ceiling: 0\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "lease"))
    wire._configure_v4_authority(vault, tmp_path / "custody", monkeypatch)
    (tmp_path / "custody").chmod(0o700)
    # Taken after authority setup, which stamps issued_at from its own clock;
    # a slow vault init must not leave now behind issued_at.
    now = int(time.time())
    _publish_floor_two(authorization_custody.load_authorization_custody(vault, now=now))

    with pytest.raises(vocabulary_admission.VocabularyAdmissionError):
        vocabulary_admission.require_mutation_admission(vault, now=now)
    vocabulary_admission.require_session_open_admission(vault, now=now)

    replica = wire._build_replica(vault, monkeypatch)
    with TestClient(replica) as client:
        opened = wire._call(
            client,
            1,
            {"operation": "session", "session_action": "open", "ttl_seconds": 600},
        )
        issued = opened["diagnostics"]["issued_credential"]
        assert isinstance(issued, dict)
        bearer = issued["bearer"]
        assert isinstance(bearer, str)

    custody = authorization_custody.load_authorization_custody(vault, now=now)
    connection = store.open_authorization_session_connection(vault)
    try:
        context = authorization_session_lifecycle.resume_session(
            connection,
            custody=custody,
            bearer=bearer,
            principal_id=audience,
            issuer_family=issuer,
            now=now,
        )
    finally:
        connection.close()
    principal = _principal(context)
    authority = vocabulary_authority.VocabularyAuthority(vault)
    manager = writer_lease.LeaseManager(
        writer_lease.LeaseConfig(state_dir=tmp_path / "lease")
    )
    control = vocabulary_control.VocabularyControl(
        authority,
        owner_decision_callback=lambda intent: vocabulary_authority._trusted_owner_decision_for_adapter(  # noqa: SLF001
            owner_id="owner",
            ceremony_id=f"control-{intent.binding_digest[:20]}",
            binding_digest=intent.binding_digest,
            expires_at=now + 60,
        ),
        deployment_floor_callback=lambda _intent: vocabulary_authority._deployment_floor_for_adapter(  # noqa: SLF001
            runtime="vocabulary-authority/v2", generation=custody.control.activation_epoch
        ),
        activation_guard_factory=lambda root: manager.mutation_guard(
            root,
            operation="vocabulary-authority-activation",
            holder_kind="vocabulary-authority-control",
            activation_admission=True,
        ),
    )
    assert control.activate(principal=principal, body={}).mode == "v2"
    return _Activated(
        vault, registry_path, registry_before, now, audience, bearer, replica, custody, context, principal, authority,
        manager, control,
    )


def test_floor_two_pending_session_activation_and_session_revocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    activated = _activate_v2(tmp_path, monkeypatch)
    vault, registry_path, registry_before, now = (
        activated.vault, activated.registry_path, activated.registry_before, activated.now,
    )
    audience, bearer, replica, custody, context = (
        activated.audience, activated.bearer, activated.replica, activated.custody, activated.context,
    )
    principal, authority, manager, control = (
        activated.principal, activated.authority, activated.manager, activated.control,
    )

    with TestClient(replica) as client:
        token = wire._mint_route_grant_token(
            vault, bearer=bearer, paths=(registry_path.relative_to(vault).as_posix(),)
        )
        disclosed = wire._call(
            client,
            2,
            {
                "operation": "grant",
                "token": token,
                "duration_seconds": 60,
                "authorization_session_credential": bearer,
            },
        )
        assert disclosed["diagnostics"]["operational"]["status"] == "committed"

    schema_command = next(
        command for command in commands.PRODUCT_COMMANDS if command.name == "schema_memory"
    )
    venue = {
        "folder": "Venues",
        "label": "Venue",
        "aliases": [],
        "capture_guidance": "Capture a stable place for recurring events.",
        "status": "active",
        "parent": "concept",
    }
    venue_arguments = {
        "operation": "save-entity-types",
        "proposal": {"schema_version": 1, "entity_types": {"venue": venue}},
        "expected_hash": entity_types.load_entity_types(vault).extension_hash,
        "why": "Register the exact reviewed structural meaning.",
        "response_detail": "full",
    }
    with request_scope(principal), pytest.raises(vocabulary_authority.VocabularyAuthorityDenied) as denied:
        manager.invoke(
            schema_command,
            (vault,),
            venue_arguments,
            idempotency_key="venue-type-v1",
            read_only=False,
        )
    assert isinstance(denied.value.details.get("vocabulary_request_id"), str)
    assert registry_path.read_bytes() == registry_before
    assert entity_types.load_entity_types(vault).resolve("venue") is None

    authority_id = control.grant(
        principal=principal,
        body={
            "actions": ["entity_type.add"],
            "scope": "vault",
            "expires_at": now + 60,
        },
    )
    from evermatter.vocabulary_effects import Effect

    eligible = vocabulary_authority.CanonicalOperation.from_effects(
        operation_id="native-preparation", command_digest="a" * 64, image_digest="b" * 64,
        effects=(Effect("entity_type.add", registry_path.relative_to(vault).as_posix(), "venue"),),
        registry_digests={"entity_types": "c" * 64}, target_digests={},
    )
    before_preparation = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    with request_scope(principal):
        assert authority.check_eligible(eligible, principal=principal, now=now) == "eligible"
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == before_preparation
    with request_scope(principal):
        committed = manager.invoke(
            schema_command,
            (vault,),
            venue_arguments,
            idempotency_key="venue-type-v1",
            read_only=False,
        )
    operational = committed["diagnostics"]["operational"]
    assert operational["state"] == "committed"
    assert isinstance(operational.get("receipt_id"), str) and operational["receipt_id"]
    assert "venue:" in registry_path.read_text(encoding="utf-8")
    assert entity_types.load_entity_types(vault).resolve("venue") is not None

    from evermatter.vocabulary.contract import admission_refusal, capture_admission
    from evermatter.vocabulary.registry import RegistryError

    with request_scope(principal):
        assert admission_refusal(vault, entity_types.SPEC)["reason"] == "audience_restricted"

    # Disclosure binds the current overlay bytes independently of vocabulary authority.
    token = wire._mint_route_grant_token(
        vault, bearer=bearer, paths=(registry_path.relative_to(vault).as_posix(),)
    )
    with TestClient(replica) as client:
        disclosed = wire._call(
            client,
            3,
            {
                "operation": "grant",
                "token": token,
                "duration_seconds": 60,
                "authorization_session_credential": bearer,
            },
        )
    assert disclosed["diagnostics"]["operational"]["status"] == "committed"
    registry_before_revocation = registry_path.read_bytes()
    control.revoke(principal=principal, body={"authority_id": authority_id})
    guild = {
        "folder": "Guilds",
        "label": "Guild",
        "aliases": [],
        "capture_guidance": "Capture a durable membership organization.",
        "status": "active",
        "parent": "organization",
    }
    guild_arguments = {
        "operation": "save-entity-types",
        "proposal": {"schema_version": 1, "entity_types": {"venue": venue, "guild": guild}},
        "expected_hash": entity_types.load_entity_types(vault).extension_hash,
        "why": "Register a second exact structural meaning.",
    }
    with request_scope(principal), pytest.raises(vocabulary_authority.VocabularyAuthorityDenied):
        manager.invoke(
            schema_command,
            (vault,),
            guild_arguments,
            idempotency_key="guild-type-v1",
            read_only=False,
        )
    assert entity_types.load_entity_types(vault).resolve("guild") is None
    assert registry_path.read_bytes() == registry_before_revocation

    with request_scope(principal):
        witness = capture_admission(vault, entity_types.SPEC, registry_path.read_bytes())
        with monkeypatch.context() as expired:
            expired.setattr(time, "time", lambda: now + 120)
            with pytest.raises(RegistryError, match="publication admission is unavailable"):
                witness.recheck()

    connection = store.open_authorization_session_connection(vault)
    try:
        assert authorization_session_authority.revoke_session_grants(
            connection, context=context, audience=audience, now=now,
        ) > 0
        with request_scope(principal), pytest.raises(
            RegistryError, match="publication admission is unavailable",
        ):
            witness.recheck()
        rotated = authorization_session_lifecycle.rotate_verified_session(
            connection, custody=custody, context=context, now=now, ttl_seconds=60
        )
        with pytest.raises(vocabulary_authority.VocabularyAuthorityUnavailable):
            authority.status(principal, now=now)
        authorization_session_lifecycle.close_verified_session(
            connection, custody=custody, context=rotated.context, now=now
        )
    finally:
        connection.close()
    with pytest.raises(vocabulary_authority.VocabularyAuthorityUnavailable):
        authority.status(_principal(rotated.context), now=now)
    after_close = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    with request_scope(_principal(rotated.context)), pytest.raises(vocabulary_authority.VocabularyAuthorityUnavailable):
        authority.check_eligible(eligible, principal=_principal(rotated.context), now=now)
    assert {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()} == after_close


@dataclass
class _ClassPolicyDelegate:
    activated: _Activated
    schema_command: Any

    def save(self, extension: str, parent: str, alias: str) -> dict:
        from evermatter import relation_registry

        return {
            "operation": "save-relations",
            "subject": "relations",
            "proposal": {"upsert": {extension: {
                "parent": parent, "description": f"A {parent} relation", "aliases": [alias],
            }}},
            "expected_hash": relation_registry.load_registry(self.activated.vault).extension_hash,
            "why": "Register the reviewed relation.",
        }

    def invoke(self, arguments: dict, key: str) -> Any:
        with request_scope(self.activated.principal):
            return self.activated.manager.invoke(
                self.schema_command, (self.activated.vault,), arguments, idempotency_key=key, read_only=False,
            )

    def refused(self, arguments: dict, key: str) -> Any:
        from evermatter import sensitivity_classes

        with pytest.raises(sensitivity_classes.SensitivityError) as refused:
            self.invoke(arguments, key)
        assert refused.value.code == sensitivity_classes.REMOVAL_CODE
        return refused.value

    def inherits(self, relation: str) -> bool:
        from evermatter.vault_store import sensitivity_lineage

        return sensitivity_lineage.claim_rules(self.activated.vault).inherits(relation)


def _class_policy_delegate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _ClassPolicyDelegate:
    """A v2 delegate under a class policy, holding a relation grant, after one save that leaves the claim rules."""
    from evermatter import relation_registry, sensitivity_classes
    from evermatter.governance import raw_protection
    from evermatter.governance.principal import effective_principal

    activated = _activate_v2(tmp_path, monkeypatch)
    # A class scope compiles only in store mode, which this custody fixture does not run; this stands in for one.
    monkeypatch.setattr(
        sensitivity_classes, "owner_must_make", lambda _root: not raw_protection.is_owner(effective_principal()),
    )
    activated.control.grant(
        principal=activated.principal,
        body={"actions": ["relation_type.add"], "scope": "vault", "expires_at": activated.now + 60},
    )
    delegate = _ClassPolicyDelegate(
        activated, next(command for command in commands.PRODUCT_COMMANDS if command.name == "schema_memory"),
    )
    delegate.invoke(delegate.save("science.needs", "depends_on", "needs_result"), "needs-v1")
    assert relation_registry.load_registry(activated.vault).resolve("needs_result") is not None
    return delegate


def test_a_delegate_without_an_exact_approval_cannot_change_which_relations_carry_a_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: a delegate refused a claim-rule change could not learn that the owner's exact approval of these
    bytes admits it, and a relation grant must still not cover it. The owner's own save is proven in
    `test_sensitivity_lineage`, on a store-mode vault."""
    delegate = _class_policy_delegate(tmp_path, monkeypatch)

    refusal = delegate.refused(delegate.save("science.quotes", "cites", "quotes_result"), "quotes-v1")
    assert "exact approval of these registry bytes" in str(refusal)
    assert "a vocabulary grant does not cover it" in str(refusal)
    assert refusal.__cause__.details["vocabulary_request_id"] in str(refusal)
    assert not delegate.inherits("quotes_result")


def test_a_delegate_with_the_owners_exact_approval_changes_the_claim_rules_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: in a v2 vault the owner holds no writing session, so refusing every delegate claim-rule change left
    nobody able to make one, even with the owner's exact approval of the bytes. The retry runs at a later moment, so
    its history snapshot and log entry differ from the refused attempt's; the approval must still match."""
    delegate = _class_policy_delegate(tmp_path, monkeypatch)
    activated = delegate.activated
    quotes = delegate.save("science.quotes", "cites", "quotes_result")
    request_id = delegate.refused(quotes, "quotes-v1").__cause__.details["vocabulary_request_id"]
    with request_scope(activated.principal):
        approved = activated.authority.inspect_request_for_owner(request_id, principal=activated.principal)
    activated.control.approve_request(principal=activated.principal, body={"request_id": request_id})

    delegate.invoke(quotes, "quotes-v1")
    assert delegate.inherits("quotes_result")

    # The approval is spent: its operation reads as committed, and the next claim-rule change needs its own.
    with request_scope(activated.principal):
        assert activated.authority.check_eligible(approved, principal=activated.principal) == "committed"
    delegate.refused(delegate.save("science.echoes", "cites", "echoes_result"), "echoes-v1")
    assert not delegate.inherits("echoes_result")


def test_an_exact_approval_of_other_bytes_does_not_change_the_claim_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect: an owner's exact approval of one claim-rule change must not admit a different one."""
    delegate = _class_policy_delegate(tmp_path, monkeypatch)
    activated = delegate.activated
    quotes = delegate.refused(delegate.save("science.quotes", "cites", "quotes_result"), "quotes-v1")
    activated.control.approve_request(
        principal=activated.principal, body={"request_id": quotes.__cause__.details["vocabulary_request_id"]},
    )

    delegate.refused(delegate.save("science.echoes", "cites", "echoes_result"), "echoes-v1")
    assert not delegate.inherits("echoes_result")
    assert not delegate.inherits("quotes_result")
