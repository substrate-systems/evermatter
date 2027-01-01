"""Policy for one app on a Cloud cell, where every connected app is the owner (governance/cloud_rules.py)."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
import test_governance_active_tuple as active_tuple
from test_govern_memory_tool import (
    PATTERN_GLOB,
    RULE_ID,
    SCOPE_ID,
    _committed_policy,
    _proposal_documents,
)

from evermatter import capabilities, doctor, reserved_paths
from evermatter.governance import cloud_rules, policy, receipts, store
from evermatter.governance.principal import owner_principal
from evermatter.governance.tool import GovernanceError, op_govern_memory

GRANT_ID = "01ARZ3NDEKTSV4RRFFQ69G5FB1"
OTHER_ID = "01ARZ3NDEKTSV4RRFFQ69G5FB2"
RESTRICTED = "Knowledge Base/Notes/Patterns/kill-switch-for-risky-releases.md"


@pytest.fixture(autouse=True)
def _dispatcher_authority():
    with reserved_paths._owner_authority_scope("govern_memory"):
        yield


def _serve_cloud(monkeypatch):
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")


def _call(vault: Path, operation: str, **arguments) -> dict:
    return op_govern_memory(vault, operation=operation, principal=owner_principal(), **arguments)


def _change(vault: Path, documents: dict[str, str]) -> dict:
    proposed = _call(vault, "propose", intent="Change who reads the pattern notes", documents=documents)
    return _call(vault, "commit", proposal_id=proposed["proposal_id"])


def _scope(*lines: str) -> str:
    return "\n".join(("governance_version: 1", f"id: {SCOPE_ID}", f'paths: ["{PATTERN_GLOB}"]', *lines, ""))


def _rule(rule_id: str = RULE_ID, *, audience: str = "external", ceiling: int = 1, suspended: bool = False) -> str:
    return (f'governance_version: 1\nid: {rule_id}\nscope_ids: ["{SCOPE_ID}"]\naudience: {audience}\n'
            f"ceiling: {ceiling}\n" + ("options: {suspended: true}\n" if suspended else ""))


def _grant() -> str:
    return (f'governance_version: 1\nid: {GRANT_ID}\nscope_ids: ["{SCOPE_ID}"]\naudience: external\nceiling: 5\n')


def _state(vault: Path) -> tuple:
    """Every policy file, every row of the governance store, and the receipts."""
    root = policy.governance_root(vault)
    files = {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    with sqlite3.connect(store.sidecar_path(vault)) as connection:
        return files, list(connection.iterdump()), receipts.event_records(vault)


def _app_rule_stored(vault: Path) -> None:
    """The rule for one app that the vault held before it moved to Cloud."""
    _committed_policy(vault)


@pytest.mark.parametrize("arguments", [
    {"operation": "propose", "documents": {"rules/one-app.yaml": _rule(OTHER_ID)}},
    {"operation": "propose", "documents": {"rules/confidential-patterns.yaml": _rule(ceiling=3)}},
    {"operation": "propose", "documents": {"grants/one-app.yaml": _grant()}},
    {"operation": "propose", "documents": {"scopes/confidential-patterns.yaml": _scope("default_deny: true")}},
    {"operation": "grant", "scope": "standing", "grant_id": GRANT_ID, "scope_ids": [SCOPE_ID],
     "audience": "external", "ceiling": 5},
    {"operation": "grant", "scope": "standing", "scope_ids": [SCOPE_ID], "audience": "external", "ceiling": 5},
], ids=["new rule", "changed rule", "new grant", "default_deny", "standing grant", "standing grant without an id"])
def test_a_cloud_cell_refuses_policy_for_one_app_before_it_writes(vault: Path, monkeypatch, arguments) -> None:
    """A stored rule that no Cloud caller matches reads as protection, though each app still opens the pages."""
    _app_rule_stored(vault)
    before = _state(vault)
    _serve_cloud(monkeypatch)
    if arguments["operation"] == "propose":
        arguments = {**arguments, "intent": "Keep one app out of the pattern notes"}
    with pytest.raises(GovernanceError) as refused:
        _call(vault, arguments["operation"], **{key: value for key, value in arguments.items() if key != "operation"})
    assert refused.value.code == cloud_rules.CODE
    reason = refused.value.reason
    if arguments["operation"] == "grant" or "grants/one-app.yaml" in arguments["documents"]:
        # A grant opens pages, so the words about closing them to one app would answer another question.
        assert reason.startswith("Nothing was changed. On Evermatter Cloud nobody but you signs in to your memory, "
                                 "so a grant for another audience opens nothing.")
        assert "disconnect" not in reason
        # An id that the call made up means nothing to the person, so only a sent one is named.
        sent = arguments["operation"] == "propose" or "grant_id" in arguments
        assert ("Without effect here" in reason) is sent and (GRANT_ID in reason) is sent
    else:
        assert reason.startswith(
            "Nothing was changed. On Evermatter Cloud every app you connect signs in as you, so a rule for one app has "
            "no effect. To stop one app, disconnect it on Home. An import that it started can still run for up to one "
            "hour. A rule for `owner` closes the pages to all your own apps, this one included. Without effect here: ")
    assert _state(vault) == before


def test_a_cloud_cell_refuses_to_commit_what_an_older_release_proposed(vault: Path, monkeypatch) -> None:
    """A proposal lives for minutes, so one from before an upgrade could still store a rule without effect."""
    _app_rule_stored(vault)
    proposed = _call(vault, "propose", intent="Keep one app out", documents={"rules/one-app.yaml": _rule(OTHER_ID)})
    before = _state(vault)
    _serve_cloud(monkeypatch)
    with pytest.raises(GovernanceError, match=cloud_rules.CODE):
        _call(vault, "commit", proposal_id=proposed["proposal_id"])
    assert _state(vault) == before


def test_a_cloud_cell_lets_an_owner_withdraw_an_old_rule_in_every_way(vault: Path, monkeypatch) -> None:
    """A check that reads every change as a new rule would hold the owner to a rule that protects nothing."""
    _app_rule_stored(vault)
    _call(vault, "grant", scope="standing", grant_id=GRANT_ID, scope_ids=[SCOPE_ID], audience="external", ceiling=5)
    _serve_cloud(monkeypatch)
    assert _call(vault, "revoke", scope="standing", grant_id=GRANT_ID)["status"] == "committed"
    assert _call(vault, "undo")["status"] == "committed"  # an undo restores what was there, the grant included
    assert [grant.id for grant in policy.load(vault).grants] == [GRANT_ID]
    assert _call(vault, "suspend", rule_ids=[RULE_ID])["status"] == "committed"
    before = _state(vault)
    with pytest.raises(GovernanceError, match=cloud_rules.CODE):
        _call(vault, "resume", rule_ids=[RULE_ID])
    assert _state(vault) == before
    assert _call(vault, "undo")["status"] == "committed"
    assert "suspended" not in policy.load(vault).rules[0].options
    assert _change(vault, {"rules/confidential-patterns.yaml": _rule(suspended=True)})["status"] == "committed"
    assert _change(vault, {"rules/confidential-patterns.yaml": _rule(audience="owner")})["status"] == "committed"
    assert policy.load(vault).rules[0].audience == "owner"


def test_a_cloud_cell_still_takes_rules_for_the_owner_beside_an_old_app_rule(vault: Path, monkeypatch) -> None:
    """The refusal compares with what is stored; one old entry must not close policy authoring as a whole."""
    _app_rule_stored(vault)
    _change(vault, {"scopes/confidential-patterns.yaml": _scope("default_deny: true")})
    _serve_cloud(monkeypatch)
    assert _change(vault, {"rules/every-app.yaml": _rule(OTHER_ID, audience="owner")})["status"] == "committed"
    # The rest of a scope that carries an old `default_deny` may change, and the setting may go.
    assert _change(vault, {"scopes/confidential-patterns.yaml": _scope("default_deny: true", "name: Patterns")})
    assert _change(vault, {"scopes/confidential-patterns.yaml": _scope("name: Patterns")})["status"] == "committed"
    assert not policy.load(vault).scopes[SCOPE_ID].default_deny


def test_list_marks_the_entries_without_effect_only_on_cloud(vault: Path, monkeypatch) -> None:
    """An owner who lists an old rule and sees no mark goes on trusting it."""
    _app_rule_stored(vault)
    _call(vault, "grant", scope="standing", grant_id=GRANT_ID, scope_ids=[SCOPE_ID], audience="external", ceiling=5)
    _change(vault, {"scopes/confidential-patterns.yaml": _scope("default_deny: true"),
                    "rules/every-app.yaml": _rule(OTHER_ID, audience="owner")})
    personal = _call(vault, "list")
    _serve_cloud(monkeypatch)
    marked = _call(vault, "list")
    found = marked.pop("without_effect")
    assert found.pop("message").endswith(
        "To withdraw them: suspend the rule; revoke the grant; propose the scope without `default_deny`.")
    assert found == {"rules": [RULE_ID], "grants": [GRANT_ID], "default_deny": [SCOPE_ID]}
    assert marked == personal
    _call(vault, "suspend", rule_ids=[RULE_ID])
    left = _call(vault, "list")["without_effect"]
    assert "rules" not in left and "suspend" not in left["message"]


@pytest.mark.parametrize(("operation", "target"), [
    ("explain", {"path": RESTRICTED}), ("simulate", {"paths": [RESTRICTED]})])
def test_a_cloud_cell_does_not_judge_what_one_app_reads(vault: Path, monkeypatch, operation, target) -> None:
    """The kernel's answer for a named app says "withheld", which no request on a cell ever meets."""
    _app_rule_stored(vault)
    assert _call(vault, operation, audience="external", **target)["enabled"] is True
    _serve_cloud(monkeypatch)
    with pytest.raises(GovernanceError) as refused:
        _call(vault, operation, audience="external", **target)
    assert refused.value.code == cloud_rules.CODE
    assert "Nothing was changed" not in refused.value.reason
    assert _call(vault, operation, audience="owner", **target)["enabled"] is True


def test_doctor_counts_the_entries_without_effect_only_on_cloud(vault: Path, monkeypatch) -> None:
    """The operator has to learn, without reading a customer's policy, that some of it protects nothing."""
    _app_rule_stored(vault)
    _change(vault, {"scopes/confidential-patterns.yaml": _scope("default_deny: true")})
    assert doctor._check_cloud_rules_without_effect(vault) is None
    _serve_cloud(monkeypatch)
    found = doctor._check_cloud_rules_without_effect(vault)
    assert (found.id, found.status) == ("governance.cloud_rules_without_effect", "warn")
    assert found.details == {"rules": 1, "default_deny": 1}
    assert SCOPE_ID not in str(found) and RULE_ID not in str(found) and "external" not in str(found)
    _call(vault, "suspend", rule_ids=[RULE_ID])
    _change(vault, {"scopes/confidential-patterns.yaml": _scope()})
    assert doctor._check_cloud_rules_without_effect(vault) is None
    (policy.governance_root(vault) / "rules/broken.yaml").write_text("id: [", encoding="utf-8")
    policy.forget(vault)  # doctor starts as its own process, with no last good policy to fall back on
    unread = doctor._check_cloud_rules_without_effect(vault)
    assert unread.status == "warn" and "not counted" in unread.message


def test_the_first_policy_of_a_cloud_cell_may_not_name_one_app(vault: Path, monkeypatch) -> None:
    """A vault with no policy has no store yet; the refusal must create neither."""
    _serve_cloud(monkeypatch)
    with pytest.raises(GovernanceError, match=cloud_rules.CODE):
        _call(vault, "propose", intent="Keep one app out", documents=_proposal_documents())
    assert policy.load(vault).empty
    with sqlite3.connect(store.sidecar_path(vault)) as connection:
        tables = connection.execute("SELECT name FROM sqlite_master WHERE name='governance_proposals'").fetchall()
        assert not tables or connection.execute("SELECT COUNT(*) FROM governance_proposals").fetchone() == (0,)


def test_the_short_list_sends_the_steps_that_it_cannot_take_to_another_app(monkeypatch) -> None:
    # Failure caught: an app that can only pause a rule was told to propose a scope and to revoke a grant.
    monkeypatch.setattr(capabilities, "current_tool_list", lambda: capabilities.OPENAI_LIST)

    note = cloud_rules.withdrawal_note(["rules", "grants", "default_deny"], revocable=True)

    assert "suspend the rule; in another app connected to this memory, revoke the grant; in another app" in note


def test_a_cell_with_a_published_policy_refuses_and_withdraws_the_same_way(tmp_path, monkeypatch) -> None:
    """The immutable policy generation has its own commit and suspend paths, so each needs its own check."""
    now = int(time.time())
    vault = tmp_path / "vault"
    documents = active_tuple._documents_with_suspension(suspended=False)
    active_tuple._write_workspace(vault, documents)
    migration = active_tuple._migrate_with_projection_items(vault, items=(), policy_documents=documents, now=now)
    active_tuple._configure_custody(
        monkeypatch, tmp_path / "custody", activation_epoch=1,
        activation_state_digest=migration.activation_state_digest, now=now)
    changed = {rel: text.decode() for rel, text in active_tuple._documents(ceiling=1)}
    rule = active_tuple.RULE_ID
    older = _call(vault, "propose", intent="Lower the ceiling", documents=changed, now=now + 1)

    _serve_cloud(monkeypatch)
    before = policy.load(vault).fingerprint
    with pytest.raises(GovernanceError, match=cloud_rules.CODE):
        _call(vault, "commit", proposal_id=older["proposal_id"], now=now + 2)
    with pytest.raises(GovernanceError, match=cloud_rules.CODE):
        _call(vault, "propose", intent="Lower the ceiling", documents=changed, now=now + 2)
    assert policy.load(vault).fingerprint == before

    suspended = _call(vault, "suspend", rule_ids=[rule], now=now + 3)
    assert policy.load(vault).rules[0].options["suspended"] is True
    with pytest.raises(GovernanceError, match=cloud_rules.CODE):
        _call(vault, "resume", rule_ids=[rule], now=now + 4)
    _call(vault, "undo", event_id=suspended["event_id"], now=now + 5)
    assert policy.load(vault).fingerprint == before
