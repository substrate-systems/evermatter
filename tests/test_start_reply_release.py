"""Compare the first and kept lists with a strict release decision on every page."""

from pathlib import Path

import pytest
from test_connector_boundary import configured_boundary  # noqa: F401
from test_due_state_stale_reuse import _background_refresh, _prediction, _settle  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_start_reply_due_list import LATE, _Pages, _reply
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_readers import EXTERNAL

from evermatter import access, due_state, request_budget
from evermatter.governance import egress, lifecycle, policy
from evermatter.governance.principal import local_owner_principal, request_scope


def _compare(root, who, monkeypatch, expected):
    def read():
        due_state.reset_serve_cache()
        first = _reply(root, who)
        _settle()
        with request_scope(who), request_budget.bound_to(50), request_budget.optional_read("due list", at_most=30):
            kept = due_state._start_list(root, today=None, principal=who, purpose=None)
            assert {row["path"] for row in kept.rows} == expected
            return first, kept.rows, kept.promoted
        pytest.fail("the read ran out of time")

    with monkeypatch.context() as strict:
        strict.setattr(egress, "due_list_filter", egress.release_walk_filter)
        before = read()
    assert read() == before


@pytest.fixture(params=["files", "store"])
def storage(request, vault: Path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(due_state, "_schedule_ownership_rotation", lambda *args, **kwargs: None)
    pages = _Pages(vault, stored=request.param == "store")
    yield pages
    _settle()
    if pages.thread is not None:
        pages.thread.close()


def test_reader_lists_match_with_a_trashed_and_an_excluded_page(storage, monkeypatch):
    root = storage.root
    shown = storage.due("shown", LATE)
    hidden = storage.due("hidden", LATE)
    removed = storage.due("removed", LATE)
    excluded = storage.due("excluded", LATE)
    storage.withhold(hidden)
    access.access_config_path(root).write_text('excluded: ["Notes/Insights/excluded.md"]\n')
    assert access.refuse_if_excluded(root, excluded)
    storage.begin("tags: [secret]")
    due_state.reconcile(root)
    owner = local_owner_principal(surface="mcp")
    _compare(root, owner, monkeypatch, {shown, hidden, removed})
    _compare(root, EXTERNAL, monkeypatch, {shown, removed})

    storage.move(removed, "Knowledge Base/_trash/removed.md")
    # A tombstone also withholds a page whose bytes are still there.
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda _: frozenset({hidden, removed}))
    _compare(root, owner, monkeypatch, {shown})
    _compare(root, EXTERNAL, monkeypatch, {shown})


def test_a_rule_that_names_the_owner_still_withholds_the_page(storage, monkeypatch):
    root = storage.root
    shown = storage.due("shown", LATE)
    storage.withhold(storage.due("hidden", LATE))
    storage.begin("tags: [secret]")
    due_state.reconcile(root)
    rule = policy.governance_root(root) / "rules/secret-external.yaml"
    rule.write_text(rule.read_text().replace("audience: external", "audience: owner"))
    _compare(root, local_owner_principal(surface="mcp"), monkeypatch, {shown})


def test_a_limited_connector_keeps_only_its_own_items(storage, configured_boundary, monkeypatch):  # noqa: F811
    root = storage.root
    _, authenticate = configured_boundary
    shown = storage.due("shown", LATE)
    hidden = _prediction(root, "hidden", check_by=LATE)
    page = root / hidden
    page.write_text(page.read_text().replace("type: insight\n", "type: insight\nproject: private-project\n"))
    storage.begin(None)
    due_state.reconcile(root)
    _compare(root, authenticate("full"), monkeypatch, {shown, hidden})
    _compare(root, authenticate("limited"), monkeypatch, {shown})
