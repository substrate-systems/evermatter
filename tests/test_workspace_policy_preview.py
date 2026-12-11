"""The policy preview names the members of the applied workspace revision whose visible set a change alters.

add-governed-vault-consolidation design, "Resolve the effective boundary and affected actors in the existing policy
preview before changing configuration": the owner who proposes a policy change sees which members it reaches.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_governance_bridges import _write_policy
from test_workspace_members import ALICE, BOB, OWNER, _hold

from evermatter import reserved_paths
from evermatter.governance import principal as principal_module
from evermatter.governance import tool
from evermatter.governance.principal import owner_principal

SCOPE_ID = "01ARZ3NDEKTSV4RRFFQ69G5FD1"
PATTERNS = "Knowledge Base/Notes/Patterns/**"
OWNER_MEMBER = {"actor": OWNER, "role": "owner"}


@pytest.fixture(autouse=True)
def _governance_dispatcher_authority():
    with reserved_paths._owner_authority_scope("govern_memory"):
        yield


def _audience(actor):
    return principal_module.normalize_audience(subject=actor, issuer=principal_module.MEMBER_ISSUER)


def _scope(*, default_deny=True):
    return f"governance_version: 1\nid: {SCOPE_ID}\npaths: [\"{PATTERNS}\"]\n" + ("default_deny: true\n" if default_deny else "")


def _rule(rule_id, actor, ceiling):
    return (f"governance_version: 1\nid: {rule_id}\nscope_ids: [{SCOPE_ID}]\n"
            f"audience: \"{_audience(actor)}\"\nceiling: {ceiling}\n")


def _propose(vault: Path, documents: dict[str, str]) -> dict:
    return tool.op_govern_memory(
        vault, operation="propose", principal=owner_principal(), intent="Change who reads the pattern notes",
        documents=documents, selector_paths=[PATTERNS], duration="standing")


def test_a_rule_change_names_the_one_member_of_two_whom_it_reaches(vault, monkeypatch):
    """Catches a preview that names no one, or everyone: Bob's ceiling drops and Alice's stays, so only Bob is named."""
    _write_policy(vault, "scopes", "patterns", _scope())
    _write_policy(vault, "rules", "alice", _rule("01ARZ3NDEKTSV4RRFFQ69G5FD2", ALICE, 6))
    _write_policy(vault, "rules", "bob", _rule("01ARZ3NDEKTSV4RRFFQ69G5FD3", BOB, 6))
    _hold(vault, 5, [OWNER_MEMBER, {"actor": ALICE, "role": "member"}, {"actor": BOB, "role": "member"}], monkeypatch)

    proposal = _propose(vault, {"rules/bob.yaml": _rule("01ARZ3NDEKTSV4RRFFQ69G5FD3", BOB, 0)})

    assert proposal["affected_members"] == {
        "count": 1, "members": [{"actor": BOB, "role": "member"}], "truncated": False}


def test_a_vault_without_members_previews_as_before(vault):
    """Catches a preview that changes for a vault that holds no membership revision: its fields stay exactly these."""
    _write_policy(vault, "scopes", "patterns", _scope())

    proposal = _propose(vault, {"rules/bob.yaml": _rule("01ARZ3NDEKTSV4RRFFQ69G5FD3", BOB, 0)})

    assert set(proposal) == {"interpretation", "canonical_yaml", "membership_preview", "consequences", "overlaps",
                             "hint_diagnostics", "duration", "reversal", "proposal_id", "expires_at"}


def test_the_list_of_affected_members_stops_at_fifty_and_the_count_does_not(vault, monkeypatch):
    """Catches an unbounded list: opening a closed scope reaches each of 60 members but not the owner, and the preview names 50."""
    _write_policy(vault, "scopes", "patterns", _scope())
    actors = [f"00000000-0000-4000-8000-{number:012d}" for number in range(60)]
    _hold(vault, 5, [OWNER_MEMBER, *({"actor": actor, "role": "member"} for actor in actors)], monkeypatch)

    proposal = _propose(vault, {"scopes/patterns.yaml": _scope(default_deny=False)})

    affected = proposal["affected_members"]
    assert (affected["count"], len(affected["members"]), affected["truncated"]) == (60, 50, True)
