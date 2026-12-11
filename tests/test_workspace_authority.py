"""A workspace member's authority: its actor and context reach every shortcut, every reader's key and every commit.

govern-workspaces-and-releases tasks 1.2, 1.3, 1.8 and 1.9: once a workspace has a second member, no request that
names a member takes a whole-corpus shortcut, one member's work in one context never serves another context's state,
and a write or a queued save commits only while the cell's applied revision still lists its actor.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_context_catalogue import _built, _seed
from test_context_views import _ask
from test_governed_workspace_claims import cell_app as cell_app
from test_governed_workspace_claims import gateway_key as gateway_key
from test_workspace_members import (
    ALICE,
    BOB,
    CONTEXT,
    OTHER_CONTEXT,
    OWNER,
    SHARED,
    SOLO,
    _deliver,
    _govern,
    _hold,
    _mcp,
    _member_principal,
    _outcome,
    _revision,
    _run,
)
from test_workspace_members import gateway as gateway
from test_workspace_members import membership_key as membership_key
from test_workspace_members import switched as switched
from test_workspace_members import unswitched as unswitched
from test_write_intake import (
    _command,
    _hold_and_queue,
    _pages_titled,
    _read_past_busy,
    _remember_kwargs,
    _send,
    _wait_for_state,
)
from test_write_intake import drainer as drainer
from test_write_intake import managers as managers

from evermatter import cloud_origin, command_surface, entity_types, writer_lease
from evermatter import context_views as cv
from evermatter import working_set_runtime as runtime
from evermatter.governance import principal as principal_module

TRANSFERRED = [{"actor": ALICE, "role": "owner"}, {"actor": BOB, "role": "member"}]


def _owner_in(context):
    """The workspace owner acting as a member of the shared workspace, in one work context."""
    return replace(principal_module.owner_principal(surface="mcp"),
                   workspace_member=principal_module.WorkspaceMember(OWNER, context, 5))


# ---------------------------------------------------------------- shortcuts


def test_the_owner_loses_global_observation_once_a_second_member_joins_a_vault_without_a_connector_ceiling(
    vault, switched, membership_key, gateway
):
    """Catches the no-ceiling shortcut: with no connector configuration `unrestricted` said yes to every caller, so a
    member of a shared workspace could save entity types against global usage, hidden contributors included."""
    _govern(vault)
    save = {"subject": "entity-types", "operation": "save-entity-types", "proposal": entity_types.empty_proposal(),
            "why": "Keep the core types only."}

    async def scenario(client):
        await _deliver(client, gateway, _revision(membership_key, 1, SOLO))
        alone = await _mcp(client, gateway, OWNER, 1, "schema_memory", save)
        await _deliver(client, gateway, _revision(membership_key, 2))
        # Another reason, so that the call is not a retry of the first one.
        shared = await _mcp(client, gateway, OWNER, 2, "schema_memory", {**save, "why": "Keep the core types again."},
                            request_id=2)
        return alone, shared

    alone, shared = _run(switched, scenario)

    assert '"audience_restricted"' not in _outcome(alone)[1]
    assert '"audience_restricted"' in _outcome(shared)[1]


def test_a_policy_opened_after_a_second_member_joined_serves_no_member(vault, switched, membership_key, gateway):
    """Catches the empty-policy shortcuts: a scope without default_deny added after the members joined would let each
    of them read what the open policy releases to everyone."""
    _govern(vault)

    async def scenario(client):
        await _deliver(client, gateway, _revision(membership_key, 5))
        _govern(vault, open_scope=True)
        return await _mcp(client, gateway, ALICE, 5, "bootstrap", {"operation": {"kind": "instructions", "profile": "compact"}})

    failed, text = _outcome(_run(switched, scenario))

    assert failed and "no longer default-closed" in text


# ---------------------------------------------------------------- state keyed by actor and context


def test_a_view_continuation_from_one_work_context_is_refused_in_another(vault, monkeypatch):
    """Catches a view binding that omits the context: the same member's second context would page on through, and be
    served the cached brief and served entries of, a view that the first context opened."""
    _seed(vault)
    _built(vault)
    monkeypatch.setattr(cv, "VIEW_PAGE_SIZE", 2)
    _hold(vault, 5, SHARED, monkeypatch)
    token = _ask(vault, cv.MAP_REF, _owner_in(CONTEXT))["continuation"]
    assert token

    assert _ask(vault, cv.MAP_REF, _owner_in(CONTEXT), continuation=token)["items"]  # the control: its own context pages on
    with pytest.raises(ValueError, match="^INVALID_CONTINUATION"):
        _ask(vault, cv.MAP_REF, _owner_in(OTHER_CONTEXT), continuation=token)


def test_a_continuity_thread_from_one_work_context_does_not_carry_into_another(tmp_path, monkeypatch):
    """Catches a thread MAC keyed on the audience alone: the next turn in another context would resume the first
    context's conversation."""
    vault = tmp_path / "vault"
    vault.mkdir()
    _hold(vault, 5, SHARED, monkeypatch)
    with principal_module.request_scope(_owner_in(CONTEXT)):
        token = runtime.mint_continuity({}, identity="0:1", thread="berth-planning", salt="vault-salt")
        own = runtime.read_continuity_thread(token, identity="0:1", salt="vault-salt")
    with principal_module.request_scope(_owner_in(OTHER_CONTEXT)):
        other = runtime.read_continuity_thread(token, identity="0:1", salt="vault-salt")

    assert own[2] == runtime.CONTINUITY_APPLIED
    assert other == ("", None, runtime.CONTINUITY_STALE)


# ---------------------------------------------------------------- the commit fence


def test_a_write_commits_after_a_revision_removes_another_member_and_is_refused_after_one_removes_its_actor(
    tmp_path, monkeypatch
):
    """Catches a write that commits on the revision its request resolved against: a revision applied while the write
    waited for the boundary decides, and only a revision that removes the writer refuses it."""
    runs = []

    def leaf(vault, **kwargs):  # noqa: ANN001, ANN003, ARG001
        runs.append(1)
        return {"written": len(runs)}

    command = SimpleNamespace(name="mutate", leaf=leaf, read_only=False, executor="cell")
    vault = tmp_path / "vault"
    (vault / "Knowledge Base").mkdir(parents=True)
    manager = writer_lease.LeaseManager(writer_lease.LeaseConfig(state_dir=tmp_path / "state"))
    monkeypatch.setattr(writer_lease, "get_manager", lambda: manager)
    monkeypatch.setattr(command_surface, "mcp_request_id", lambda: str(uuid.uuid4()))
    monkeypatch.setattr(command_surface, "mcp_idempotency_key", lambda: None)
    monkeypatch.setattr(command_surface, "_request_dependencies", lambda: None)
    bound = command_surface.bind_vault(leaf, vault, command=command)
    alice = _member_principal(ALICE)  # resolved against revision 5

    _hold(vault, 6, [{"actor": OWNER, "role": "owner"}, {"actor": ALICE, "role": "member"}], monkeypatch)  # Bob removed
    with principal_module.request_scope(alice):
        bound(note="the first note")
    _hold(vault, 7, [{"actor": OWNER, "role": "owner"}, {"actor": BOB, "role": "member"}], monkeypatch)  # Alice removed
    with principal_module.request_scope(alice):
        refused = bound(note="the second note")

    assert runs == [1]
    assert refused["error"]["code"] == "WORKSPACE_MEMBER_REMOVED"


def _cloud_owner_of_the_shared_workspace(monkeypatch):
    """The Cloud owner, signed in through one client, acting as a member at revision 5: the one member a busy cell queues."""
    monkeypatch.setattr(principal_module, "cloud_owner_binding_matches", lambda _cell: True)
    origin = cloud_origin.Origin("tenant", "cell-123", "app", "login-2", "family", "https://cell.invalid")
    return replace(
        principal_module.cloud_owner_principal(origin.cell_id, surface="mcp"),
        client_binding=origin.client_binding(), origin_session=origin.session(),
        workspace_member=principal_module.WorkspaceMember(OWNER, CONTEXT, 5),
    )


def test_a_queued_save_of_an_actor_that_a_later_revision_removed_fails_with_nothing_written(
    vault, managers, drainer, monkeypatch
):
    """Catches a queued save that replays without its member: it would run as the workspace owner after the revision
    that removed its actor, past the commit fence."""
    _writer, holder = managers
    member = _cloud_owner_of_the_shared_workspace(monkeypatch)
    _hold(vault, 5, SHARED, monkeypatch)

    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 31), principal=member),
        monkeypatch=monkeypatch, then=lambda: _hold(vault, 6, TRANSFERRED, monkeypatch),
    )
    failed = _wait_for_state(vault, receipt["queued_write"]["ref"], "failed")

    assert failed["error"]["code"] == "WORKSPACE_MEMBER_REMOVED"
    assert _pages_titled(vault, "Queued save 31") == []


def test_a_queued_save_that_meets_a_cell_behind_its_revision_stays_queued_and_lands_once_the_revision_arrives(
    vault, managers, drainer, monkeypatch
):
    """Catches a transient membership refusal that ends a queued save: a cell restored behind the revision that its
    request resolved against, or one failed read of the record, would lose the save instead of retrying it."""
    _writer, holder = managers
    member = _cloud_owner_of_the_shared_workspace(monkeypatch)
    _hold(vault, 5, SHARED, monkeypatch)

    (receipt,) = _hold_and_queue(
        holder, vault, lambda: _send(_command("remember"), vault, _remember_kwargs(vault, 32), principal=member),
        monkeypatch=monkeypatch, then=lambda: _hold(vault, 4, SHARED, monkeypatch),  # the cell is back at revision 4
    )
    ref = receipt["queued_write"]["ref"]
    deadline = time.monotonic() + 30
    while (waiting := _read_past_busy(vault, ref)["queued_write"])["state"] in ("queued", "applying") \
            and waiting.get("last_wait_reason") != "WORKSPACE_MEMBERSHIP_PENDING":
        assert time.monotonic() < deadline, f"the replay never met the pending revision: {waiting}"
        time.sleep(0.1)
    _hold(vault, 6, SHARED, monkeypatch)
    landed = _wait_for_state(vault, ref, "applied")

    assert waiting.get("last_wait_reason") == "WORKSPACE_MEMBERSHIP_PENDING"  # still open, not failed
    assert landed["attempts"] >= 2
    assert len(_pages_titled(vault, "Queued save 32")) == 1
