"""A vault-added Planning status, from its save to its revert, through the tools.

The owner saves two statuses through `schema_memory`; `plan_memory` accepts
them, due-state and the audit read their planning class, and the archive rule
admits only the settled one. Restoring the registry removes both, yet the
items that use them still read and still take edits that leave the status
alone. Only a write that introduces a removed status refuses. A saved horizon
that YAML would read as a boolean still gets its scaffolded view.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from lifecycle_fixtures import (
    PLANNING_ID,
    PLANNING_PATH,
    initiative_ref,
    planning_manifest,
    report_event,
    seed_vault,
)
from test_vocabulary_registries import _govern, _reset_governance, _served

from evermatter import audit as audit_module
from evermatter import commands, planning
from evermatter import due_state as due_state_module
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError

FAMILY = "unreflected_outcomes"


def _open_titles(vault: Path) -> set[str]:
    report = audit_module.audit(vault, categories=[FAMILY])
    return {str((finding.meta or {}).get("plan_title")) for finding in report.findings}


def _guards(call, title: str) -> dict:
    query = call(
        "plan_memory", {"action": "query", "collection": PLANNING_PATH, "lifecycle": "all"}
    )
    row = next(row for row in query["rows"] if row["title"] == title)
    return {
        "collection": PLANNING_PATH,
        "plan_id": row["plan_id"],
        "expected_container_hash": query["snapshot"],
        "expected_item_version": row["item_version"],
    }


def _item(call, title: str) -> dict:
    """The collection and item id that a public edit takes; the server derives the guards."""
    query = call(
        "plan_memory", {"action": "query", "collection": PLANNING_PATH, "lifecycle": "all"}
    )
    row = next(row for row in query["rows"] if row["title"] == title)
    return {"collection": PLANNING_PATH, "item_id": row["id"]}


def _add(call, vault: Path, title: str, **fields) -> dict:
    item = {
        "title": title,
        "status": "planned",
        "commitment": "committed",
        "horizon": "week",
        "parent": initiative_ref(vault),
        **fields,
    }
    return call(
        "plan_memory",
        {"action": "add", "collection": PLANNING_PATH, "item": item, "why": f"queue {title}"},
    )


def _triage(call, title: str, status: str) -> dict:
    return call(
        "plan_memory",
        {
            "action": "triage",
            **_item(call, title),
            "transition": {"status": status},
            "why": status,
        },
    )


def _archive(call, title: str) -> dict:
    return call(
        "plan_memory",
        {
            "action": "update",
            **_item(call, title),
            "changes": {"lifecycle": "archived"},
            "why": "close it out",
        },
    )


def test_a_vault_status_is_used_classified_archived_and_reverted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    due_state_module.reset_emission_state()
    due_state_module.reconcile(vault)

    before = call("schema_memory", {"subject": "planning-values", "operation": "inspect"})
    saved = call(
        "schema_memory",
        {
            "subject": "planning-values",
            "operation": "save",
            "proposal": {
                "upsert": {
                    "status.on-hold": {"attributes": {"class": "open"}},
                    "status.parked": {"attributes": {"class": "dropped"}},
                    "horizon.off": {},
                }
            },
            "expected_hash": before["content_hash"],
            "why": "work waits on others, some is shelved, and some is off the plan",
        },
    )
    receipt = " ".join(saved["vocabulary_receipt"])
    assert "registered status.on-hold" in receipt
    assert "registered status.parked" in receipt

    # A new scaffolded collection gets a view for the saved horizon.
    later = "Knowledge Base/Planning/Later/_collection.md"
    created = call(
        "plan_memory",
        {
            "action": "create",
            "manifest_path": later,
            "manifest_text": planning_manifest(
                collection_id="7c1d2e3f-4a5b-4c6d-8e7f-90a1b2c3d4e5"
            ),
            "why": "plans for later",
        },
    )
    assert "error" not in created, created
    views = call("plan_memory", {"action": "inspect", "collection": later})["saved_views"]
    assert "off" in {view["name"] for view in views}

    # plan_memory accepts the vault status; due-state and the audit read it as open.
    assert "error" not in _add(call, vault, "Batch 1")
    assert "error" not in _triage(call, "Batch 1", "on-hold")
    reported = report_event(vault, "Batch 1")
    assert reported["due_state"]["categories"] == {FAMILY: 1}
    assert _open_titles(vault) == {"Batch 1"}

    # An open status cannot be archived.
    refused = _archive(call, "Batch 1")
    assert "error" in refused
    assert refused["error"]["code"] == "INVALID_PLAN"

    # A dropped status settles the item and admits the archive.
    assert "error" not in _triage(call, "Batch 1", "parked")
    assert _open_titles(vault) == set()
    assert due_state_module.served_entries(vault) == []
    assert "error" not in _archive(call, "Batch 1")

    assert "error" not in _add(call, vault, "Batch 2", status="on-hold")

    # The owner reverts the save.
    history = call("schema_memory", {"subject": "planning-values", "operation": "history"})
    restored = call(
        "schema_memory",
        {
            "subject": "planning-values",
            "operation": "restore",
            "version": history["versions"][0]["version"],
            "expected_hash": history["content_hash"],
            "why": "the owner keeps the shipped statuses",
        },
    )
    assert "removed horizon.off, status.on-hold, status.parked" in restored["vocabulary_receipt"][0]

    # Stored items keep their removed statuses and still read.
    rows = call("plan_memory", {"action": "query", "collection": PLANNING_PATH, "lifecycle": "all"})
    statuses = {row["title"]: (row["status"], row["lifecycle"]) for row in rows["rows"]}
    assert statuses["Batch 1"] == ("parked", "archived")
    assert statuses["Batch 2"] == ("on-hold", "active")
    inspected = call("plan_memory", {"action": "inspect", "collection": PLANNING_PATH})
    assert "UNREGISTERED_PLAN_VALUE" in {item["code"] for item in inspected["diagnostics"]}

    # An edit that leaves the status alone still writes; a new use refuses.
    renamed = call(
        "plan_memory",
        {
            "action": "update",
            **_item(call, "Batch 2"),
            "changes": {"title": "Batch 2b"},
            "why": "clarify the title",
        },
    )
    assert "error" not in renamed, renamed
    added = _add(call, vault, "Batch 3", status="on-hold")
    assert "error" in added
    assert added["error"]["code"] == "INVALID_PLAN"


def _save(call, upsert: dict, why: str) -> dict:
    before = call("schema_memory", {"subject": "planning-values", "operation": "inspect"})
    return call(
        "schema_memory",
        {
            "subject": "planning-values",
            "operation": "save",
            "proposal": {"upsert": upsert},
            "expected_hash": before["content_hash"],
            "why": why,
        },
    )


def _restore_latest(call, why: str) -> dict:
    history = call("schema_memory", {"subject": "planning-values", "operation": "history"})
    return call(
        "schema_memory",
        {
            "subject": "planning-values",
            "operation": "restore",
            "version": history["versions"][0]["version"],
            "expected_hash": history["content_hash"],
            "why": why,
        },
    )


def _update(call, title: str, changes: dict) -> dict:
    return call(
        "plan_memory",
        {"action": "update", **_item(call, title), "changes": changes, "why": "edit"},
    )


def test_plan_write_help_exposes_only_admitted_values_and_parent_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from evermatter.governance import principal

    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    _save(call, {
        "kind.milestone-review": {"attributes": {"parents": ["initiative"]}},
        "status.reconciling": {"attributes": {"class": "open"}},
    }, "use a review stage in the plan")

    def help_for(topic):
        return call("bootstrap", {"topic": topic})

    add = help_for("add_plan_item")["arguments"]["item"]["properties"]
    assert "milestone-review" in add["kind"]["description"]
    assert "milestone-review: initiative" in add["parent"]["description"]
    assert "active committed item requires a parent" in add["parent"]["description"]
    assert ("Without a parent, save a commitment with commitment committed, horizon inbox and status candidate or "
            "waiting, and its dates in window_start and window_end.") in add["parent"]["description"]
    parent = initiative_ref(vault)
    outcome = call("add_plan_item", {"collection": PLANNING_PATH, "why": "plan the review", "item": {
        "title": "Review the release", "kind": "milestone-review", "commitment": "committed",
        "status": "reconciling", "horizon": "week", "parent": parent,
    }})
    assert "error" not in outcome, outcome

    edit = help_for("edit_plan_item")
    assert "reconciling" in edit["arguments"]["status"]["description"]
    changes = edit["arguments"]["changes"]["properties"]
    assert "milestone-review: initiative" in changes["parent"]["description"]
    query = call("query_plan_items", {"collection": PLANNING_PATH})
    first = next(row for row in query["rows"] if row["title"] == "Review the release")
    updated = call("edit_plan_item", {
        **edit["example"], "collection": PLANNING_PATH, "plan_item": first["id"],
    })
    assert "error" not in updated, updated
    query = call("query_plan_items", {"collection": PLANNING_PATH})
    changed = next(row for row in query["rows"] if row["title"] == edit["example"]["changes"]["title"])
    assert (changed["kind"], changed["status"], changed["parent"]) == ("milestone-review", "reconciling", parent)

    _govern(vault, scope_path="_Schema/planning-values.yaml")
    _reset_governance()
    with principal.request_scope(principal.RequestPrincipal(audience_id="external", surface="mcp")):
        for topic in ("add_plan_item", "edit_plan_item"):
            restricted = json.dumps(commands.op_bootstrap(vault, topic=topic))
            assert "Shipped values only" in restricted
            assert "initiative" in restricted and "milestone-review" not in restricted
            assert "reconciling" not in restricted


def test_plan_write_help_answers_when_no_commitment_value_means_agreed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    (vault / "Knowledge Base/_Schema/planning-values.yaml").write_text(
        "schema_version: 1\nentries:\n  commitment.committed:\n"
        "    attributes: {agreed: false}\n", encoding="utf-8")

    parent = call("bootstrap", {"topic": "add_plan_item"})["arguments"]["item"]["properties"]["parent"]["description"]

    assert "active committed item requires a parent" in parent
    assert "Without a parent" not in parent


def _inbox_item(call, title: str, **fields: str) -> dict:
    """The collection and row id that the public edit takes, of one default inbox item."""
    added = call("add_plan_item", {"collection": PLANNING_PATH, "item": {"title": title, **fields}, "why": "keep it"})
    assert "error" not in added, added
    return {"collection": PLANNING_PATH, "plan_item": added["id"], "why": "it is finished"}


def _archived(call, title: str) -> dict:
    return next(row for row in call("plan_memory", {"action": "query", "collection": PLANNING_PATH,
                "lifecycle": "archived"})["rows"] if row["title"] == title)


def test_an_inbox_item_that_is_done_closes_in_one_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a finished to-do was refused for a commitment, a horizon and a parent that no longer say anything."""
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)

    finished = call("edit_plan_item", {**_inbox_item(call, "Return the ladder"), "status": "completed"})
    closed = call("edit_plan_item", {**_inbox_item(call, "Oil the hinge"), "status": "completed",
                                     "changes": {"lifecycle": "archived"}})

    assert "error" not in finished and "error" not in closed, (finished, closed)
    row = _archived(call, "Oil the hinge")
    # What was done says nothing about what had been planned, so both stay as the person left them.
    assert (row["status"], row["commitment"], row["horizon"]) == ("completed", "uncommitted", "inbox")


def test_the_refusal_of_a_status_word_names_the_statuses_and_what_the_live_ones_need(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    item = _inbox_item(call, "Return the ladder")

    refused = call("edit_plan_item", {**item, "status": "done"})["error"]

    assert refused["code"] == "INVALID_PLAN"
    message = refused["message"]
    assert "status must be one of" in message.lower() and "completed, cancelled" in message
    assert "active and blocked need committed" in message and "completed need" not in message
    assert "planned, active and blocked need horizon week, month, quarter, year, multi-year" in message
    assert "error" not in call("edit_plan_item", {**item, "status": "completed"})


def test_a_refused_horizon_does_not_hide_the_missing_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a bad horizon was refused alone, and the corrected call then met the parent rule."""
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    item = _inbox_item(call, "Return the ladder")
    refused = call("edit_plan_item", {**item, "changes": {
        "status": "completed", "commitment": "committed", "horizon": "now"}})["error"]
    assert refused["code"] == "INVALID_PLAN"
    assert "orizon must be one of" in refused["message"]
    assert "kind work-item takes an active parent of kind: initiative" in refused["message"]


def test_the_parent_rule_of_a_finished_item_names_the_way_without_a_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    item = _inbox_item(call, "Return the ladder")
    changes = {"commitment": "committed", "horizon": "week"}
    refused = call("edit_plan_item", {**item, "changes": {**changes, "status": "completed"}})["error"]
    assert refused["code"] == "INVALID_PLAN_RELATION"
    assert "lifecycle archived" in refused["message"]
    refused = call("edit_plan_item", {**item, "changes": {**changes, "status": "planned"}})["error"]
    assert refused["code"] == "INVALID_PLAN_RELATION"
    assert "lifecycle archived" not in refused["message"]


def test_the_refusal_of_a_missing_parent_names_the_commitment_that_an_edit_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: an edit that sent a commitment beside other fields was told only that the item takes a parent."""
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    item = _inbox_item(call, "Return the ladder", status="planned", commitment="considering", horizon="week")
    changes = {"horizon": "month", "priority": "high"}

    refused = call("edit_plan_item", {**item, "changes": {**changes, "commitment": "committed"}})["error"]

    assert refused["code"] == "INVALID_PLAN_RELATION"
    assert "kind work-item takes an active parent of kind: initiative" in refused["message"]
    assert INBOX_WAY in refused["message"]
    assert "commitment committed needs a parent here; without that field the change saves" in refused["message"]
    assert "error" not in call("edit_plan_item", {**item, "changes": changes})


@pytest.mark.parametrize("cause", ["a status that needs it", "a stored commitment", "a wrong parent"])
def test_the_refusal_of_a_parent_blames_no_commitment_that_did_not_cause_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: str,
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    item = _inbox_item(call, "Return the ladder", **({"commitment": "committed"} if cause == "a stored commitment" else {}))
    changes = {"status": "active", "commitment": "committed", "horizon": "week"}
    if cause == "a stored commitment":
        changes = {"status": "planned", "horizon": "week"}
    elif cause == "a wrong parent":
        changes = {"status": "planned", "commitment": "considering", "horizon": "week",
                   "parent": collections.plan_ref(PLANNING_ID, _inbox_item(call, "Paint the shed")["plan_item"])}

    refused = call("edit_plan_item", {**item, "changes": changes})["error"]

    assert refused["code"] == "INVALID_PLAN_RELATION", refused
    assert "takes an active parent of kind" in refused["message"]
    assert "needs a parent here" not in refused["message"]


INBOX_WAY = "with horizon inbox and status candidate or waiting it needs none"


@pytest.mark.parametrize("kind", ["work-item", "initiative"])
@pytest.mark.parametrize("edit", [False, True], ids=["an add", "an edit"])
def test_a_promise_without_a_parent_is_saved_as_the_refusal_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, edit: bool,
) -> None:
    """Defect: a refused promise led the agent to store it as something that nobody had agreed."""
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    fields = {"kind": kind, "status": "active", "commitment": "committed", "horizon": "week"}

    def save(status: str | None = None) -> dict:
        sent = fields if status is None else {**fields, "horizon": "inbox", "status": status}
        if edit:
            return call("edit_plan_item", {**item, "changes": sent})
        return call("add_plan_item", {
            "collection": PLANNING_PATH, "item": {**sent, "title": f"Dinner with Ann, {status}"}, "why": "she said yes"})

    for status in ("candidate", "waiting"):
        if edit:
            item = _inbox_item(call, f"Dinner with Ann, {status}")
        refused = save()["error"]
        assert refused["code"] == "INVALID_PLAN_RELATION"
        assert INBOX_WAY in refused["message"]
        # No other commitment is offered: the promise stays one.
        assert "commitment" not in refused["message"].replace("commitment committed needs a parent here", "")
        assert "error" not in (saved := save(status)), saved


def test_the_way_without_a_parent_names_the_statuses_that_the_registry_calls_finished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the refusal always named the two shipped statuses, so an item that the owner's own finished status
    fits was sent to one that says something else."""
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    before = call("schema_memory", {"subject": "planning-values", "operation": "inspect"})
    call("schema_memory", {
        "subject": "planning-values", "operation": "save", "expected_hash": before["content_hash"],
        "proposal": {"upsert": {"status.on-hold": {"attributes": {"class": "open"}},
                                "status.parked": {"attributes": {"class": "dropped"}}}},
        "why": "some work is shelved",
    })
    item = _inbox_item(call, "Return the ladder")
    refused = call("edit_plan_item", {**item, "changes": {
        "commitment": "committed", "horizon": "week", "status": "parked"}})["error"]
    assert refused["code"] == "INVALID_PLAN_RELATION"
    assert "lifecycle archived and a finished status (completed, cancelled, parked)" in refused["message"]


def test_a_refusal_of_every_value_fits_the_message_and_ends_with_a_whole_rule(tmp_path: Path) -> None:
    """Defect: with several refused values the rules beside them took the message past the length that every Planning
    refusal keeps."""
    with pytest.raises(collections.CollectionError) as refused:
        planning.normalize_item({
            "title": "Return the ladder", "kind": "work-item", "lifecycle": "active", "status": "done-soon",
            "priority": "urgent", "commitment": "maybe", "horizon": "sometime", "health": "fine",
        }, vault_root=tmp_path, apply_defaults=False)
    message = refused.value.reason
    assert len(message.encode("utf-8")) <= collections.REFUSAL_MESSAGE_MAX_BYTES, message
    for name in ("status", "priority", "commitment", "horizon", "health"):
        assert f"{name} must be one of: " in message
    assert message.endswith("planned, active and blocked need horizon outside inbox")


def test_a_refused_value_that_breaks_no_other_rule_is_named_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    item = _inbox_item(call, "Return the ladder")
    message = call("edit_plan_item", {**item, "changes": {"priority": "urgent"}})["error"]["message"]
    assert "riority must be one of" in message
    assert "commitment" not in message and "parent" not in message


def test_a_status_may_come_beside_the_other_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect: a status move with the fields that it needs was refused for its shape, though it said one thing."""
    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    item = _inbox_item(call, "Return the ladder")
    changes = {"commitment": "considering", "horizon": "month"}
    refused = call("edit_plan_item", {**item, "status": "planned", "changes": {**changes, "status": "waiting"}})
    assert refused["error"]["code"] == "INVALID_ARGUMENT"
    landed = call("edit_plan_item", {**item, "status": "planned", "changes": changes, "body": "It is Ada's."})
    assert "error" not in landed, landed
    row = next(row for row in call("plan_memory", {"action": "query", "collection": PLANNING_PATH})["rows"]
               if row["title"] == "Return the ladder")
    assert (row["status"], row["commitment"], row["horizon"]) == ("planned", "considering", "month")
    neither = call("edit_plan_item", item)
    assert neither["error"]["code"] == "INVALID_ARGUMENT"


def test_registry_parents_bind_only_the_writes_that_depend_on_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance.principal import RequestPrincipal, request_scope
    from evermatter.plan_memory import plan_memory

    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    _save(call, {"kind.epic": {"attributes": {"parents": ["outcome"]}}}, "epics sit under outcomes")
    query = call("plan_memory", {"action": "query", "collection": PLANNING_PATH})
    outcome = next(row["plan_id"] for row in query["rows"] if row["kind"] == "outcome")
    added = _add(
        call, vault, "Epic", kind="epic", parent=collections.plan_ref(PLANNING_ID, outcome)
    )
    assert "error" not in added, added

    # The owner removes the kind, then registers it again under other parents.
    _restore_latest(call, "drop epics")
    _save(
        call,
        {
            "kind.epic": {"attributes": {"parents": ["initiative"]}},
            "kind.story": {"attributes": {"parents": ["epic"]}},
        },
        "epics again, with stories under them",
    )

    # The epic stored under the outcome still reads.
    rows = call("plan_memory", {"action": "query", "collection": PLANNING_PATH, "lifecycle": "all"})
    assert "Epic" in {row["title"] for row in rows["rows"]}
    inspected = call("plan_memory", {"action": "inspect", "collection": PLANNING_PATH})
    assert "INVALID_PLAN_RELATION" not in {item["code"] for item in inspected["diagnostics"]}

    # Changing the epic's kind would strand its story, so it refuses.
    epic = collections.plan_ref(PLANNING_ID, _guards(call, "Epic")["plan_id"])
    assert "error" not in _add(call, vault, "Story", kind="story", parent=epic)
    rekinded = _update(call, "Epic", {"kind": "initiative"})
    assert "error" in rekinded
    assert rekinded["error"]["code"] == "INVALID_PLAN_RELATION"

    # With both kinds removed, an edit that cannot tighten a parent rule still writes.
    _restore_latest(call, "drop epics and stories")
    assert "error" not in _update(call, "Epic", {"commitment": "considering"})

    # A caller who cannot read the vault's definitions cannot re-parent or re-kind.
    guards = _guards(call, "Epic")
    _govern(vault, scope_path="_Schema/planning-values.yaml")
    _reset_governance()
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        for changes in ({"parent": initiative_ref(vault)}, {"kind": "initiative"}):
            with pytest.raises(OpError) as refused:
                plan_memory(vault, "update", **guards, changes=changes, why="move the epic")
            assert refused.value.code == "PLANNING_VALUES_UNAVAILABLE"
    assert _guards(call, "Epic") == guards


def test_a_restricted_reconcile_does_not_reopen_an_item_a_vault_status_settled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope

    vault, call = _served(tmp_path, monkeypatch)
    seed_vault(vault)
    _save(call, {"status.shipped": {"attributes": {"class": "done"}}}, "shipped work is done")
    # Bootstrap names the vault status, which the planning block does not list.
    served = call("bootstrap", {"section": "vocabulary"})["vocabulary"]
    assert "status.shipped" in served["planning-values"]["new"]
    assert "error" not in _add(call, vault, "Batch 1")
    assert "error" not in _triage(call, "Batch 1", "shipped")
    due_state_module.reset_emission_state()
    due_state_module.reconcile(vault)

    # A caller who cannot read the vault's definitions reports an outcome on it.
    _govern(vault, scope_path="_Schema/planning-values.yaml")
    _reset_governance()
    # The owner reports the outcome: a restricted audience holds no write authority over records.
    with request_scope(owner_principal(surface="mcp")):
        report_event(vault, "Batch 1")
    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        served = commands.op_bootstrap(vault, profile="compact", section="vocabulary")
        assert served["vocabulary"]["planning-values"] == {"unavailable": "audience_restricted"}
        due_state_module.reconcile(vault)

    # The stored projection still holds the owner's classification: settled.
    with request_scope(owner_principal(surface="mcp")):
        assert due_state_module.served_entries(vault) == []
