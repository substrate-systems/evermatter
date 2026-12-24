"""A start reply takes the due list from the last build that the background finished.

It built the list itself, so a vault with a long list paid for it in the first reply of every conversation, and
a restart lost what the last process had built. These tests run the real build against a real projection.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
from pathlib import Path

import pytest
from test_due_state_stale_reuse import (  # noqa: F401 - the autouse fixture and the build counter
    REFRESH,
    _background_refresh,
    _prediction,
    _principal,
    _settle,
    builds,
)
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixture's dependency
)
from test_vault_store_importer import StoreThread
from test_vault_store_migration import build_indexes, migrate_apply
from test_vault_store_migration import vault as store_profile_vault  # noqa: F401

from evermatter import due_state, request_budget
from evermatter.governance import egress
from evermatter.governance.principal import local_owner_principal, request_scope
from evermatter.vault_store import write


@pytest.fixture(autouse=True)
def _no_ownership_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rotation's own save would make a list older than the newest change."""
    monkeypatch.setattr(due_state, "_schedule_ownership_rotation", lambda *_args, **_kwargs: None)


@pytest.fixture
def root(obligations_only: Path) -> Path:
    return obligations_only


def _reply(vault: Path, who=None) -> dict | None:
    """The due list as a start reply reads it, for the owner unless `who` is given, with time enough for one build."""
    who = who or local_owner_principal(surface="mcp")
    with (
        request_scope(who), request_budget.bound_to(50),
        request_budget.optional_read("due list", at_most=30.0),
    ):
        return due_state.served(vault, principal=who, last_build=True)
    raise AssertionError("the read of the list was cut")


def _built(vault: Path) -> dict | None:
    """What the reply holds once the background has built the list from the newest state."""
    _reply(vault)
    _settle()
    return _reply(vault)


def test_a_start_reply_never_builds_and_names_the_time_of_an_older_list(root: Path, builds: list[str]) -> None:  # noqa: F811
    _prediction(root, "one", check_by="2026-08-01")
    due_state.reconcile(root)
    first = _reply(root)
    assert first["total"] == 1 and "as_of" not in first
    _settle()

    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    before = dt.datetime.now(dt.UTC)
    second = _reply(root)
    assert second["top"] == first["top"], "the reply waited for a build, or lost the list"
    named = dt.datetime.strptime(second["as_of"], "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.UTC)
    assert before - dt.timedelta(minutes=5) < named <= before
    _settle()

    third = _reply(root)
    assert third["total"] == 2 and "as_of" not in third
    assert builds == [REFRESH, REFRESH]


@pytest.mark.parametrize("projection", ["kept", "of an older version"])
def test_a_restart_keeps_the_last_list_and_names_its_time(root: Path, projection: str) -> None:
    """The first replies after a restart had no list until the first build ended, which can take long under load."""
    _prediction(root, "one", check_by="2026-08-01")
    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)
    before = _reply(root)
    _settle()

    due_state.reset_serve_cache()  # as a new process: only the files are left
    if projection == "of an older version":
        stored = json.loads(due_state.state_path(root).read_text(encoding="utf-8"))
        due_state.state_path(root).write_text(json.dumps({**stored, "version": 1}), encoding="utf-8")
    after = _reply(root)

    assert before["total"] == 2
    assert {**after, "as_of": None} == {**before, "as_of": None} and after["as_of"]
    deadline = time.monotonic() + 30
    while (due_state._WARMING or due_state.load(root) is None) and time.monotonic() < deadline:
        time.sleep(0.01)
    _settle()
    assert _built(root) == before


def test_an_item_that_was_finished_since_has_left_the_last_list(root: Path) -> None:
    _prediction(root, "open", check_by="2026-08-01")
    _prediction(root, "finished", check_by="2026-07-01")
    due_state.reconcile(root)
    assert _reply(root)["total"] == 2
    _settle()

    _prediction(root, "finished", check_by="2026-07-01", verdict="confirmed")
    due_state.reconcile(root)
    after = _reply(root)

    assert [row["due_since"] for row in after["top"]] == ["2026-08-01"] and after["as_of"]


def test_a_list_from_before_a_changed_release_answer_is_never_served(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    withheld = _prediction(root, "one", check_by="2026-08-01")
    due_state.reconcile(root)
    assert _reply(root)["total"] == 1
    _settle()

    monkeypatch.setattr(egress, "release_walk_filter", lambda *_args, **_kwargs: lambda path: path != withheld)
    with pytest.raises(due_state.ListBeingBuilt):
        _reply(root)
    _settle()
    assert _reply(root) is None


def test_the_kept_file_is_only_for_a_caller_who_may_see_the_whole_vault(root: Path) -> None:
    _prediction(root, "one", check_by="2026-08-01")
    due_state.reconcile(root)
    guest = _principal()
    with request_scope(guest):
        assert egress.owner_only_aggregate(root, principal=guest) is not None
    assert _reply(root, guest)["total"] == 1
    _settle()
    assert not due_state.last_list_path(root).exists()

    _reply(root)
    _settle()
    due_state.reset_serve_cache()
    assert due_state._read_last_list(root, (str(root), "aud-1", True, None, True), guest) is None
    owner = local_owner_principal(surface="mcp")
    assert due_state._read_last_list(root, (str(root), None, True, None, True), owner) is not None


def test_reads_that_are_cut_leave_one_request_for_a_build(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _prediction(root, "one", check_by="2026-08-01")
    due_state.reconcile(root)
    _reply(root)
    _settle()
    _prediction(root, "two", check_by="2026-08-02")
    due_state.reconcile(root)

    build, started, go_on, runs = due_state._build_last_list, threading.Event(), threading.Event(), []

    def held(*args) -> None:
        runs.append(threading.current_thread().name)
        started.set()
        assert go_on.wait(30)
        build(*args)

    def over(*_args, **_kwargs):
        raise request_budget.ReadBudgetExhausted("due list")

    monkeypatch.setattr(due_state, "_build_last_list", held)
    who = local_owner_principal(surface="mcp")
    try:
        with monkeypatch.context() as patched:
            patched.setattr(due_state, "_rows_still_due", over)
            for _ in range(3):
                with request_scope(who), request_budget.bound_to(50) as budget:
                    with request_budget.optional_read("due list", at_most=1.0):
                        due_state.served(root, principal=who, last_build=True)
                    assert budget.truncated == ["due list"]
                assert started.wait(30)
    finally:
        go_on.set()
    _settle()

    assert runs == [REFRESH]
    assert _reply(root)["total"] == 2


def test_a_start_reply_asks_again_only_for_the_pages_changed_since_the_build(
    store_profile_vault: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Each reply asked the release plane for every page behind the list, and whether each page still exists."""
    root = store_profile_vault
    late = [_prediction(root, slug, check_by="2026-08-01") for slug in ("one", "two", "three")]
    build_indexes(root)
    assert migrate_apply(root) == 0
    thread = StoreThread(root)
    asked: list[list[str]] = []
    hold = due_state._verdicts_hold

    def counted(vault, keep, paths, verdicts):
        asked.append(sorted(paths))
        return hold(vault, keep, asked[-1], verdicts)

    try:
        due_state.reconcile(root)
        before = _built(root)
        monkeypatch.setattr(due_state, "_verdicts_hold", counted)
        assert _reply(root) == before
        body = (root / late[0]).read_text(encoding="utf-8") if (root / late[0]).exists() else "# One\n"
        change = write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(late[0], (body + "\nA later line.\n").encode()),),
        )
        thread.run(lambda writing: write.commit(writing, change))
        _reply(root)
    finally:
        _settle()
        thread.close()

    assert before["categories"]["prediction_window"] == len(late)
    assert asked == [[], [late[0]]]
