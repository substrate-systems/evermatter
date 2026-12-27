"""The due list of an owner who may read everything asks no release decision for each page. Every other reader's list, and
an owner's under a rule, a tombstone or a blocked policy, is the one that a strict decision on every page gives."""

from pathlib import Path

import pytest
from test_connector_boundary import configured_boundary  # noqa: F401
from test_due_state_stale_reuse import (  # noqa: F401 - an autouse fixture
    _background_refresh,
    _prediction,
    _settle,
)
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixture's dependency
)
from test_vault_store_importer import StoreThread
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external

from evermatter import access, due_state
from evermatter import find as find_module
from evermatter.governance import egress, lifecycle, policy
from evermatter.governance.principal import local_owner_principal, request_scope

LATE = "2026-08-01"


def _owner():
    return local_owner_principal(surface="mcp")


def _due(root: Path, slug: str, mark: str = "") -> str:
    """A page with an item that is due since `LATE`."""
    rel = _prediction(root, slug, check_by=LATE)
    page = root / rel
    page.write_text(page.read_text().replace("status: active\n", f"status: active\n{mark}"))
    return rel


@pytest.fixture(params=["files", "store"])
def ready(request, vault: Path, monkeypatch):  # noqa: F811
    """Takes the storage mode and builds the projection, once the test has written its pages."""
    monkeypatch.setattr(due_state, "_schedule_ownership_rotation", lambda *_args, **_kwargs: None)
    threads = []

    def begin():
        find_module.clear_cache()
        if request.param == "store":
            build_indexes(vault)
            assert migrate_apply(vault) == 0
            threads.append(StoreThread(vault))
        due_state.reconcile(vault)

    yield begin
    _settle()
    for thread in threads:
        thread.close()


def _list(root: Path, who):
    due_state.reset_serve_cache()
    with request_scope(who):
        first = due_state.served_entries(root, principal=who)
        assert due_state.served_entries(root, principal=who) == first  # the kept build answers the same
    return first


def _same(root: Path, who, expected: set[str], monkeypatch) -> None:
    """The list is the one of a strict decision on every page, and names exactly these pages."""
    with monkeypatch.context() as strict:
        strict.setattr(egress, "due_list_filter", egress.stored_row_filter)
        before = _list(root, who)
    assert {row["path"] for row in before} == expected
    assert _list(root, who) == before


def test_a_full_owner_needs_no_release_decision_for_each_page(vault, ready, monkeypatch):  # noqa: F811
    paths = {_due(vault, "first"), _due(vault, "second", "tags: [secret]\n")}
    restrict_external(vault, "tags: [secret]")
    ready()
    decide, asked = egress._decide_path, []

    def counted(root, path, **kwargs):
        asked.append(path)
        return decide(root, path, **kwargs)

    monkeypatch.setattr(egress, "_decide_path", counted)
    assert {row["path"] for row in _list(vault, _owner())} == paths
    assert paths.isdisjoint(asked), asked


def test_each_reader_keeps_the_list_of_the_strict_walk(vault, ready, monkeypatch):  # noqa: F811
    shown, hidden = _due(vault, "shown"), _due(vault, "hidden", "tags: [secret]\n")
    removed, excluded = _due(vault, "removed"), _due(vault, "excluded")
    access.access_config_path(vault).write_text('excluded: ["Notes/Insights/excluded.md"]\n')
    assert access.refuse_if_excluded(vault, excluded)
    restrict_external(vault, "tags: [secret]")
    ready()
    _same(vault, _owner(), {shown, hidden, removed}, monkeypatch)
    _same(vault, EXTERNAL, {shown, removed}, monkeypatch)
    # A tombstone withholds a page from everybody, the owner too, also while its bytes are still there.
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda _: frozenset({hidden, removed}))
    _same(vault, _owner(), {shown}, monkeypatch)
    _same(vault, EXTERNAL, {shown}, monkeypatch)


@pytest.mark.parametrize("governed", [False, True], ids=["no policy", "a policy for others"])
def test_a_folder_that_was_closed_after_its_item_became_due_leaves_the_owners_list(vault, ready, governed, monkeypatch):  # noqa: F811
    """Catches a quick list that shows, names or counts a page from before its folder was closed: the owner has closed it to
    every reader."""
    shown, closed = _due(vault, "shown"), _due(vault, "closed", "tags: [secret]\n")
    if governed:
        restrict_external(vault, "tags: [secret]")
    ready()
    assert {row["path"] for row in _list(vault, _owner())} == {shown, closed}, "control: both were due"
    access.access_config_path(vault).write_text('excluded: ["Notes/Insights/closed.md"]\n')
    assert access.refuse_if_excluded(vault, closed)
    _same(vault, _owner(), {shown}, monkeypatch)
    # A finding over several pages names and counts only those that the filter keeps.
    with request_scope(_owner()):
        keep = egress.due_list_filter(vault, principal=_owner())
    assert keep is not None and keep(shown) and not keep(closed)


def test_a_rule_that_names_the_owner_still_withholds_the_page(vault, ready, monkeypatch):  # noqa: F811
    shown = _due(vault, "shown")
    _due(vault, "hidden", "tags: [secret]\n")
    restrict_external(vault, "tags: [secret]")
    rule = policy.governance_root(vault) / "rules/secret-external.yaml"
    rule.write_text(rule.read_text().replace("audience: external", "audience: owner"))
    ready()
    _same(vault, _owner(), {shown}, monkeypatch)


@pytest.mark.parametrize("withheld_by", ["a rule for the owner", "a tombstone", "a closed folder"])
def test_what_is_withheld_after_the_list_was_kept_leaves_the_kept_list(vault, ready, withheld_by, monkeypatch):  # noqa: F811
    """Catches a kept list that answers an owner without asking what withholds a page now. A rule and a tombstone are asked
    again on each use of the list; a closed folder is part of the key that the list is kept under."""
    shown, held = _due(vault, "shown"), _due(vault, "held", "tags: [secret]\n")
    restrict_external(vault, "tags: [secret]")
    ready()
    due_state.reset_serve_cache()
    with request_scope(_owner()):
        assert {row["path"] for row in due_state.served_entries(vault, principal=_owner())} == {shown, held}
        assert due_state._SERVE_CACHE, "control: the list was kept"
        if withheld_by == "a rule for the owner":
            rule = policy.governance_root(vault) / "rules/secret-external.yaml"
            rule.write_text(rule.read_text().replace("audience: external", "audience: owner"))
        elif withheld_by == "a tombstone":
            monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda _: frozenset({held}))
        else:
            access.access_config_path(vault).write_text('excluded: ["Notes/Insights/held.md"]\n')
            assert access.refuse_if_excluded(vault, held)
        assert {row["path"] for row in due_state.served_entries(vault, principal=_owner())} == {shown}


def test_a_limited_connector_keeps_only_its_own_items(vault, ready, configured_boundary, monkeypatch):  # noqa: F811
    _, authenticate = configured_boundary
    shown = _due(vault, "shown")
    hidden = _due(vault, "hidden", "project: private-project\n")
    ready()
    _same(vault, authenticate("full"), {shown, hidden}, monkeypatch)
    _same(vault, authenticate("limited"), {shown}, monkeypatch)
