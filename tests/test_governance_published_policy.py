"""What an owner can do where the policy is published as a whole (schema v4), and what a leftover may not block."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest
import test_governance_active_tuple as active_tuple

from evermatter import reserved_paths
from evermatter.governance import cloud_rules, policy, store
from evermatter.governance import tool as governance_tool
from evermatter.governance.principal import owner_principal
from evermatter.governance.tool import GovernanceCrash, GovernanceError, op_govern_memory

RULE, SCOPE = active_tuple.RULE_ID, active_tuple.SCOPE_ID
GRANT = "01ARZ3NDEKTSV4RRFFQ69G5FB1"
GRANT_FILE = "grants/reader.yaml"
MINUTE = 60


class _Published:
    """A vault whose policy, one rule for an app on one scope, is a published generation."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.monkeypatch, self.now = monkeypatch, int(time.time())
        self.vault = tmp_path / "vault"
        documents = active_tuple._documents_with_suspension(suspended=False)
        active_tuple._write_workspace(self.vault, documents)
        migration = active_tuple._migrate_with_projection_items(
            self.vault, items=(), policy_documents=documents, now=self.now)
        active_tuple._configure_custody(
            monkeypatch, tmp_path / "custody", activation_epoch=1,
            activation_state_digest=migration.activation_state_digest, now=self.now)

    def act(self, operation: str, *, after: int, **arguments) -> dict:
        with reserved_paths._owner_authority_scope("govern_memory"):
            return op_govern_memory(self.vault, operation=operation, principal=owner_principal(),
                                    now=self.now + after, **arguments)

    def change(self, documents: dict[str, str], *, after: int) -> dict:
        proposed = self.act("propose", after=after, intent="Change who reads the notes", documents=documents)
        return self.act("commit", after=after, proposal_id=proposed["proposal_id"])

    def stop_before_publication(self, operation: str, *, after: int, **arguments) -> None:
        """The process ends after the operation stored its proposal and before the publication began."""

        def stopped(*_args, **_kwargs):
            raise GovernanceCrash("stopped")

        with self.monkeypatch.context() as patched:
            patched.setattr(governance_tool, "_commit", stopped)
            with pytest.raises(GovernanceCrash):
                self.act(operation, after=after, **arguments)
        assert self.proposals("pending")

    def proposals(self, status: str) -> list[str]:
        connection = store.open_authorization_session_connection(self.vault)
        try:
            return [row[0] for row in connection.execute(
                "SELECT proposal_id FROM governance_proposals WHERE status=? ORDER BY created_at", (status,))]
        finally:
            connection.close()

    @property
    def suspended(self) -> bool:
        return policy.load(self.vault).rules[0].options.get("suspended") is True

    def serve_cloud(self) -> None:
        self.monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")


@pytest.fixture
def published(tmp_path, monkeypatch) -> _Published:
    return _Published(tmp_path, monkeypatch)


def _grant_document(**changes) -> str:
    return json.dumps({"governance_version": 1, "id": GRANT, "scope_ids": [SCOPE], "audience": "external",
                       "ceiling": 5, **changes})


@pytest.mark.parametrize("cloud", [False, True], ids=["own server", "cloud"])
@pytest.mark.parametrize("then", ["undo", "named undo", "the same again"])
def test_a_leftover_that_ran_out_does_not_block_what_the_owner_asks_next(published, cloud, then) -> None:
    """The expired proposal was tried first on every later call, so each suspend and undo failed on it for good."""
    if cloud:
        published.serve_cloud()
    published.act("suspend", after=1, rule_ids=[RULE])
    (first,) = published.proposals("spent")
    if then == "the same again":
        published.act("undo", after=2)
        published.stop_before_publication("suspend", after=3, rule_ids=[RULE])
        done = published.act("suspend", after=20 * MINUTE, rule_ids=[RULE])
    else:
        # An undo is never refused on Cloud, so this leftover fails there only because its time is over.
        published.stop_before_publication("undo", after=3)
        named = {"proposal_id": first} if then == "named undo" else {}
        done = published.act("undo", after=20 * MINUTE, **named)
    assert done["status"] == "committed"
    assert published.suspended is (then == "the same again")
    assert published.proposals("pending") == [] and len(published.proposals("expired")) == 1


def test_a_leftover_resume_of_an_app_rule_does_not_block_a_cloud_cell(published) -> None:
    """The cell refuses to finish it, and until it was dropped the refusal answered every later suspend and undo."""
    published.act("suspend", after=1, rule_ids=[RULE])
    (first,) = published.proposals("spent")
    published.stop_before_publication("resume", after=2, rule_ids=[RULE])
    published.serve_cloud()
    with pytest.raises(GovernanceError, match=cloud_rules.CODE):  # the resume itself stays refused
        published.act("resume", after=3, rule_ids=[RULE])
    assert published.proposals("pending") == [] and len(published.proposals("expired")) == 1
    assert published.act("undo", after=4, proposal_id=first)["status"] == "committed"
    assert not published.suspended


def test_a_named_undo_is_not_held_up_by_a_resume_that_a_cloud_cell_refuses(published) -> None:
    """It answered "send that resume again to finish it", which the cell then refuses."""
    published.act("suspend", after=1, rule_ids=[RULE])
    (first,) = published.proposals("spent")
    published.stop_before_publication("resume", after=2, rule_ids=[RULE])
    published.serve_cloud()
    assert published.act("undo", after=3, proposal_id=first)["status"] == "committed"
    assert not published.suspended


def test_a_leftover_that_may_still_run_is_finished_first(published) -> None:
    """Dropping every leftover would lose an operation that the owner asked for a moment ago."""
    published.stop_before_publication("suspend", after=1, rule_ids=[RULE])
    (left,) = published.proposals("pending")
    assert published.act("suspend", after=2, rule_ids=[RULE])["operation"] == "suspend"
    assert published.proposals("spent") == [left]
    with pytest.raises(GovernanceCrash):
        published.act("resume", after=3, rule_ids=[RULE], crash_at="v4_after_policy_receipt_intent")
    published.serve_cloud()  # its publication began, so it ends, however late and wherever it is served
    assert published.act("resume", after=20 * MINUTE, rule_ids=[RULE])["status"] == "committed"
    assert published.proposals("expired") == [] and not published.suspended


def test_a_standing_grant_goes_through_a_proposal_and_the_refusals_name_the_way(published) -> None:
    """The refusal was "governance authoring requires schema v3, found v4", which helps neither person nor app."""
    wanted = {"scope": "standing", "scope_ids": [SCOPE], "audience": "external", "ceiling": 5}
    for more in ({}, {"grant_id": GRANT}, {"raw_release": {"version": 1}, "path": "Knowledge Base/Files/a.pdf"}):
        with pytest.raises(GovernanceError) as refused:
            published.act("grant", after=1, **{**wanted, **more})
        assert refused.value.code == "GRANT_NEEDS_A_PROPOSAL"
        assert refused.value.reason.startswith("Nothing was changed. ")
        assert "governance.propose" in refused.value.reason and "schema" not in refused.value.reason
        assert ("does not release a single original" in refused.value.reason) is ("raw_release" in more)
    published.change({GRANT_FILE: _grant_document()}, after=2)
    assert [grant.ceiling for grant in policy.load(published.vault).grants] == [5]

    with pytest.raises(GovernanceError) as refused:
        published.act("revoke", after=3, scope="standing", grant_id=GRANT)
    assert refused.value.code == "GRANT_NEEDS_A_PROPOSAL"
    path, document = re.search(r"document `([^`]+)` as `([^`]+)`", refused.value.reason).groups()
    assert path == GRANT_FILE
    published.change({path: document}, after=4)
    (grant,) = policy.load(published.vault).grants
    assert (grant.audience, grant.ceiling, grant.scope_ids) == ("owner", 0, (SCOPE,))
    with pytest.raises(GovernanceError, match="GRANT_UNKNOWN"):
        published.act("revoke", after=5, scope="standing", grant_id="01ARZ3NDEKTSV4RRFFQ69G5FB2")


def test_a_released_page_is_withdrawn_with_the_document_that_the_refusal_gives(published) -> None:
    """A release of one page has another audience field and no ceiling, so advice for a scope grant would not fit it."""
    digest = "0" * 64
    source = {"ref": "evermatter://memory/00000000-0000-4000-8000-000000000002", "path": "Knowledge Base/Notes/b.md"}
    published.change({GRANT_FILE: json.dumps({
        "governance_version": 1, "id": GRANT, "kind": "release", "path": "Knowledge Base/Notes/a.md",
        "ref": "evermatter://memory/00000000-0000-4000-8000-000000000001", "content_hash": digest,
        "to_audience": "external", "released_at": "2026-01-01T00:00:00+00:00", "why": "Example",
        "bridge_scope": "example",
        "bridge_of": [{**source, "content_hash": digest, "restriction_signature": digest}],
        "options": {"strip_provenance": [source["ref"]]}})}, after=1)
    with pytest.raises(GovernanceError) as refused:
        published.act("revoke", after=2, scope="standing", grant_id=GRANT)
    path, document = re.search(r"document `([^`]+)` as `([^`]+)`", refused.value.reason).groups()
    published.change({path: document}, after=3)
    (release,) = policy.load(published.vault).release_grants
    assert (release.id, release.to_audience) == (GRANT, "owner")


def test_a_cloud_cell_names_only_the_ways_that_its_published_policy_takes(published) -> None:
    """`list` told the owner to revoke a grant that this store does not revoke."""
    published.change({GRANT_FILE: _grant_document()}, after=1)
    published.serve_cloud()
    listed = published.act("list", after=2)["without_effect"]
    assert (listed["rules"], listed["grants"], listed["default_deny"]) == ([RULE], [GRANT], [SCOPE])
    assert "revoke" not in listed["message"]
    # Each way that the message names works here.
    published.act("suspend", after=3, rule_ids=[RULE])
    published.change({GRANT_FILE: _grant_document(audience="owner", ceiling=0)}, after=4)
    scope = dict(active_tuple._documents(ceiling=2))["scopes/private.yaml"].decode()
    published.change({"scopes/private.yaml": scope.replace("default_deny: true\n", "")}, after=5)
    assert "without_effect" not in published.act("list", after=6)
    with pytest.raises(GovernanceError) as refused:
        published.act("grant", after=7, scope="standing", scope_ids=[SCOPE], audience="external", ceiling=5)
    assert refused.value.code == cloud_rules.CODE
    assert refused.value.reason == f"Nothing was changed. {cloud_rules.GRANT_EXPLANATION}"
