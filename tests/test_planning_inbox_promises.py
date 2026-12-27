"""A promise may stand committed in the inbox: nobody named a horizon or a parent for it.

The assistant writes `committed` only for what the person promised. Outside the
inbox the rules stay as they were, so a promise that is scheduled takes the
parent that its kind asks for.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from lifecycle_fixtures import PLANNING_PATH, initiative_ref, seed_vault
from test_agenda import CID, dated_plan, followed, item, key, recall, titles
from test_agenda import vault as store_vault  # noqa: F401 - the agenda's store fixture
from test_planning_values_workflow import _inbox_item, _restore_latest, _save
from test_vocabulary_registries import _served

PROMISE = {"commitment": "committed"}


def _add(call, title: str, **values) -> dict:
    return call("add_plan_item", {
        "collection": PLANNING_PATH, "item": {"title": title, **values}, "why": "keep the promise"})


def _edit(call, added: dict, **changes) -> dict:
    return call("edit_plan_item", {
        "collection": PLANNING_PATH, "plan_item": added["id"], "changes": changes, "why": "it moved"})


def _row(call, title: str) -> dict:
    rows = call("plan_memory", {"action": "query", "collection": PLANNING_PATH, "lifecycle": "all"})["rows"]
    return next(row for row in rows if row["title"] == title)


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    return vault, call


def test_a_loose_idea_keeps_its_defaults(files) -> None:
    _, call = files
    assert "error" not in _add(call, "Try the new bakery")
    row = _row(call, "Try the new bakery")
    assert (row["status"], row["commitment"], row["horizon"]) == ("candidate", "uncommitted", "inbox")


@pytest.mark.parametrize("status", ["candidate", "waiting", "cancelled", "completed"])
def test_a_promise_is_saved_in_the_inbox_without_a_parent(files, status: str) -> None:
    _, call = files
    added = _add(call, "Call about the keys", status=status, **PROMISE)
    assert "error" not in added, added
    row = _row(call, "Call about the keys")
    assert (row["status"], row["commitment"], row["horizon"]) == (status, "committed", "inbox")


def test_an_idea_becomes_a_promise_and_one_change_finishes_it(files) -> None:
    _, call = files
    promise = {"id": _inbox_item(call, "Call about the keys")["plan_item"]}
    promise = _edit(call, promise, **PROMISE)  # each reply carries the id for the next edit
    assert "error" not in promise, promise
    finished = _edit(call, promise, status="completed")
    assert "error" not in finished, finished
    row = _row(call, "Call about the keys")
    assert (row["status"], row["horizon"], row["lifecycle"]) == ("completed", "inbox", "active")


def test_a_vault_status_may_hold_a_promise_in_the_inbox(files) -> None:
    _, call = files
    _save(call, {"status.parked": {"attributes": {"class": "open"}}}, "parked items")
    assert "error" not in _add(call, "Call about the keys", status="parked", **PROMISE)


@pytest.mark.parametrize("values", [
    {"status": "candidate", "commitment": "considering"},
    {"status": "planned", "commitment": "committed"},
    {"status": "active", "commitment": "committed"},
    {"status": "blocked", "commitment": "committed"},
], ids=["considering", "planned", "active", "blocked"])
def test_the_other_inbox_rules_stay(files, values: dict) -> None:
    _, call = files
    refused = _add(call, "Call about the keys", **values)["error"]
    assert refused["code"] == "INVALID_PLAN"
    # A candidate names both commitments that it takes.
    assert ("commitment uncommitted or committed" in refused["message"]) == (values["status"] == "candidate")


def test_a_promise_that_leaves_the_inbox_takes_its_parent(files) -> None:
    vault, call = files
    promise = _add(call, "Call about the keys", **PROMISE)
    scheduled = {"status": "planned", "horizon": "week"}

    refused = _edit(call, promise, **scheduled)["error"]
    assert refused["code"] == "INVALID_PLAN_RELATION" and "kind: initiative" in refused["message"]

    assert "error" not in _edit(call, promise, **scheduled, parent=initiative_ref(vault))


def test_a_kind_that_the_vault_added_is_judged_by_the_vaults_registry_when_a_promise_leaves(files) -> None:
    vault, call = files
    _save(call, {"kind.errand": {"attributes": {"parents": ["initiative"]}}}, "errands")
    promise = _add(call, "Call about the keys", kind="errand", status="waiting", **PROMISE)
    assert "error" not in promise, promise

    assert _edit(call, promise, horizon="week")["error"]["code"] == "INVALID_PLAN_RELATION"
    assert "error" not in _edit(call, promise, horizon="week", parent=initiative_ref(vault))


def test_an_idea_of_a_removed_kind_still_leaves_the_inbox(files) -> None:
    _, call = files
    _save(call, {"kind.errand": {"attributes": {"parents": ["initiative"]}}}, "errands")
    idea = _add(call, "Try the new bakery", kind="errand", status="waiting")
    assert "error" not in idea, idea
    _restore_latest(call, "no errands")

    assert "error" not in _edit(call, idea, horizon="week")


def test_the_agenda_of_a_store_vault_raises_a_promise_and_never_an_idea(store_vault) -> None:  # noqa: F811
    root, writer = store_vault
    writer.revise_collection(CID, manifest_text=followed(dated_plan(), "{vault_owner_default: true}", ""),
                             why="mine", **writer.inspect_collection(CID)["lifecycle_guards"])
    item(writer, CID, 1, "Call about the keys", **PROMISE)
    item(writer, CID, 2, "Try the new bakery")

    packet = recall(root, turn="What do I have on today?", max_chars=12000)

    part = packet["agenda"]["agreed_undated"]
    assert [(row["title"], row["state"]) for row in part["rows"]] == [("Call about the keys", "candidate")]
    assert packet["agenda"]["counts"]["agreed_undated"] == 1
    assert "1 agreed follow-up" in packet["user_summary"] and "Not fully checked" not in packet["user_summary"]
    assert not any("Try the new bakery" in titles(packet["agenda"], name)
                   for name in ("today", "waiting", "overdue", "next_days"))

    container, version = writer.current_guards(CID, key(1))
    writer.update_record(CID, item_key=key(1), changes={"status": "completed"}, expected_container_hash=container,
                         expected_item_version=version, why="done")
    after = recall(root, turn="What do I have on today?", max_chars=12000)
    assert after["agenda"]["counts"]["agreed_undated"] == 0
