"""Nothing in the policy widens what a workspace member's authority and the walls of its work context deny.

add-governed-vault-consolidation task 3.2: a member of a shared workspace meets the wall decision before any rule,
grant, purpose, bridge or exact release is read, so none of them reads a walled scope for a context that holds no
matter. Each test reads the walled page through search and a page read, once with the scope open (the control: the
mechanism does give the member the page) and once with the scope walled (the page is gone).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from test_governance_bridges import (
    BRIDGE_PATH,
    SCOPE_A,
    SOURCE_PATH,
    _release_document,
    _restriction_signature,
    _write_bridge_fixture,
    _write_policy,
)
from test_workspace_members import ALICE, CONTEXT, OWNER, RESIDUAL, SHARED, _hold

from evermatter import commands, reserved_paths
from evermatter import find as find_module
from evermatter.governance import egress, membership, policy
from evermatter.governance import principal as principal_module
from evermatter.governance.principal import library_scope, request_scope

SCOPE_ID = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
RULE_ID = "01ARZ3NDEKTSV4RRFFQ69G5FC2"
PURPOSE_RULE_ID = "01ARZ3NDEKTSV4RRFFQ69G5FC3"
GRANT_ID = "01ARZ3NDEKTSV4RRFFQ69G5FC4"
PAGE = "Knowledge Base/Matters/alpha/harbour.md"
CANARY = "Harbour canary alpha: the berth plan for the first client."
AUDIENCE = principal_module.normalize_audience(subject=ALICE, issuer=principal_module.MEMBER_ISSUER)


def _forget_policy():
    policy._CACHE.clear()
    policy._LAST_GOOD.clear()
    membership.clear_memo()
    egress.clear_decision_memo()
    find_module.clear_cache()


@pytest.fixture(autouse=True)
def _fresh_policy_caches():
    with reserved_paths._owner_authority_scope("govern_memory"), library_scope():
        _forget_policy()
        yield
        _forget_policy()


def _member(actor=ALICE, **claims):
    """A request of `actor` in one work context that holds no matter, in the shared workspace at revision 5."""
    audience = AUDIENCE if actor == ALICE else principal_module.OWNER_AUDIENCE
    return principal_module.RequestPrincipal(
        audience_id=audience, surface="mcp",
        workspace_member=principal_module.WorkspaceMember(actor, CONTEXT, 5), **claims)


def _scope(vault: Path, *, walled: bool, scope_id=SCOPE_ID, path="Matters/alpha/**"):
    _write_policy(vault, "scopes", "alpha", (
        f"governance_version: 1\nid: {scope_id}\npaths: [\"{path}\"]\ndefault_deny: true\n"
        + ("walled: true\n" if walled else "")))
    _forget_policy()


def _shared_vault(vault: Path, monkeypatch, *, walled: bool):
    """A two-member workspace whose policy denies by default, with one page in a scope that `walled` may wall."""
    _write_policy(vault, "scopes", "residual",
                  f"governance_version: 1\nid: {RESIDUAL}\nresidual: true\ndefault_deny: true\n")
    (vault / PAGE).parent.mkdir(parents=True, exist_ok=True)
    (vault / PAGE).write_text(f"---\ntype: note\n---\n{CANARY}\n", encoding="utf-8")
    _scope(vault, walled=walled)
    _hold(vault, 5, SHARED, monkeypatch)


def _rule(vault: Path, rule_id=RULE_ID, scope_id=SCOPE_ID, extra=""):
    _write_policy(vault, "rules", rule_id, (
        f"governance_version: 1\nid: {rule_id}\nscope_ids: [{scope_id}]\naudience: \"{AUDIENCE}\"\nceiling: 6\n{extra}"))
    _forget_policy()


def _reads(vault: Path, who, page=PAGE, query="harbour canary berth") -> tuple[bool, bool]:
    """Whether search finds `page`, and whether a page read returns its text, for one request."""
    with request_scope(who):
        hits = commands.op_find(vault, query=query, mode="keyword", graph=False, limit=10)
        try:
            commands.op_get(vault, path=page)
            read = True
        except ValueError:  # NOT_FOUND
            read = False
    return page in [hit.get("path") for hit in hits], read


def test_a_rule_alone_reads_the_scope_until_it_is_walled(vault, monkeypatch):
    """The control for the tests below: the member's own rule is what opens the page, and the wall closes it."""
    _shared_vault(vault, monkeypatch, walled=False)
    _rule(vault)
    assert _reads(vault, _member()) == (True, True)

    _scope(vault, walled=True)

    assert _reads(vault, _member()) == (False, False)


def test_a_standing_grant_does_not_read_a_walled_scope(vault, monkeypatch):
    """Catches a grant that is decided before the wall: a standing grant to the member would reopen the matter that
    the member's context has not selected."""
    _shared_vault(vault, monkeypatch, walled=False)
    _write_policy(vault, "grants", "standing", (
        f"governance_version: 1\nid: {GRANT_ID}\nkind: standing\nscope_ids: [{SCOPE_ID}]\n"
        f"audience: \"{AUDIENCE}\"\nceiling: 6\n"))
    _forget_policy()
    assert _reads(vault, _member()) == (True, True)  # the grant alone opens the scope

    _scope(vault, walled=True)

    assert _reads(vault, _member()) == (False, False)


def test_a_declared_purpose_does_not_read_a_walled_scope(vault, monkeypatch):
    """Catches a purpose that opens a walled scope: a rule that names the purpose the member declares must not be
    reached while the wall holds."""
    _shared_vault(vault, monkeypatch, walled=False)
    _rule(vault)
    _rule(vault, PURPOSE_RULE_ID, extra="purpose: audit\npurpose_condition: matches\n")
    assert _reads(vault, _member(purpose="audit")) == (True, True)

    _scope(vault, walled=True)

    assert _reads(vault, _member(purpose="audit")) == (False, False)


def _approve_bridge(vault: Path, *, scope_paths: list[str], walled: bool):
    """The scope over `scope_paths`, and the exact release of the bridge page for the member, signed over that policy."""
    paths = ", ".join(f'"{path}"' for path in scope_paths)
    _write_policy(vault, "scopes", "private", (
        f"governance_version: 1\nid: {SCOPE_A}\npaths: [{paths}]\ndefault_deny: true\n"
        + ("walled: true\n" if walled else "")))
    _forget_policy()
    release = _release_document().replace("to_audience: external", f"to_audience: {AUDIENCE}")
    release = release.replace("a" * 64, hashlib.sha256((vault / BRIDGE_PATH).read_bytes()).hexdigest(), 1)
    release = release.replace("b" * 64, hashlib.sha256((vault / SOURCE_PATH).read_bytes()).hexdigest(), 1)
    release = release.replace("c" * 64, _restriction_signature(vault, audience=AUDIENCE), 1)
    _write_policy(vault, "grants", "bridge-release", release)
    _forget_policy()


def _bridge_workspace(vault: Path, monkeypatch):
    """The bridge fixture of the governance tests, with the member as the audience whose rule opens the scope."""
    _hold(vault, 5, SHARED, monkeypatch)
    _write_bridge_fixture(vault, approval=False, source_ceiling=6, audience=AUDIENCE)


def test_an_approved_bridge_does_not_read_its_walled_source(vault, monkeypatch):
    """Catches a bridge release that reads through the wall: the member may read the abstraction, never the source it
    summarises, once a wall holds the source's scope."""
    _bridge_workspace(vault, monkeypatch)
    _approve_bridge(vault, scope_paths=[SOURCE_PATH], walled=False)
    assert _reads(vault, _member(), SOURCE_PATH, "Private source title RESTRICTED-SENTINEL") == (True, True)

    _approve_bridge(vault, scope_paths=[SOURCE_PATH], walled=True)

    assert _reads(vault, _member(), SOURCE_PATH, "Private source title RESTRICTED-SENTINEL") == (False, False)
    # The release is live: only the walled source stays out.
    assert _reads(vault, _member(), BRIDGE_PATH, "unlimited evening capacity") == (True, True)


def test_an_exact_release_inside_a_walled_scope_does_not_read_it(vault, monkeypatch):
    """Catches an exact release that is decided before the wall: a page approved for the member, in a scope that the
    member's context has not selected, stays out."""
    _bridge_workspace(vault, monkeypatch)
    _approve_bridge(vault, scope_paths=[SOURCE_PATH, BRIDGE_PATH], walled=False)
    assert _reads(vault, _member(), BRIDGE_PATH, "unlimited evening capacity") == (True, True)

    _approve_bridge(vault, scope_paths=[SOURCE_PATH, BRIDGE_PATH], walled=True)

    assert _reads(vault, _member(), BRIDGE_PATH, "unlimited evening capacity") == (False, False)


def test_the_owner_of_a_shared_workspace_does_not_read_a_walled_scope(vault, monkeypatch):
    """Catches an owner shortcut that skips the wall: the owner role is restricted once a second member joins, and the
    wall holds for it as for any member."""
    _shared_vault(vault, monkeypatch, walled=False)
    assert _reads(vault, _member(OWNER)) == (True, True)

    _scope(vault, walled=True)

    assert _reads(vault, _member(OWNER)) == (False, False)

