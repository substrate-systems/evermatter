"""Current Planning pages keep date scope, identity and disclosure together."""

from __future__ import annotations

import pytest
from test_collection_store_writer import CID, KEY, OTHER, manifest_path, manifest_text
from test_collection_store_writer import store as store
from test_governance_egress import _external, write_rule, write_scope

from exomem.collection_store.preview import preview_store
from exomem.governance.principal import request_scope
from exomem.plan_memory import plan_memory

FIRST = "2027-01-03"
SECOND = "2027-01-04"


@pytest.fixture
def planning_store(store):
    manifest = manifest_text("planning")
    manifest = manifest.replace("    lifecycle: {type: string}", "    lifecycle: {type: string, filterable: true}")
    manifest = manifest.removesuffix("---\n") + """    due_on: {type: date, filterable: true, sortable: true}
    venue: {type: string, classification: location}
    confidential_on: {type: date, classification: location}
indexes:
  due_on:
    keys: [{field: due_on}]
  lifecycle_due_on:
    keys: [{field: lifecycle}, {field: due_on}]
---
"""
    store.create_collection(manifest_path("planning"), manifest, why="create the schedule", scaffold=False)
    store.append_record(
        CID, item_key=KEY, item={"title": "Check the fixtures", "kind": "outcome", "due_on": FIRST,
                                  "venue": "North test hall", "confidential_on": FIRST},
        body="Inspect the fixtures, then collect the keys.", why="plan the inspection",
    )
    store.append_record(
        CID, item_key=OTHER, item={"title": "Review the results", "kind": "outcome", "due_on": SECOND},
        why="plan the review",
    )
    return store


def query(store, **kwargs):
    with preview_store(store.root, store.handle):
        return plan_memory(store.root, "query", collection=CID, **kwargs)


def window(store, day, *, limit=None, column="due_on"):
    return query(store, bounded=True, limit=limit, date_column=column, date_from=day, date_to=day)


def identity(store, key):
    return query(store, bounded=True, plan_id=key)


def change(store, key, **values):
    legacy = query(store, plan_id=key)
    with preview_store(store.root, store.handle):
        return plan_memory(store.root, "update", collection=CID, item_id=legacy["rows"][0]["id"],
                           changes=values, why="revise the plan")


def test_a_moved_plan_keeps_its_identity_across_current_date_windows(planning_store):
    first = window(planning_store, FIRST)
    (item,) = first["rows"]
    assert first["state"] == "items"
    assert item["body"] == "Inspect the fixtures, then collect the keys."
    assert item["item_version"] == query(planning_store, plan_id=KEY)["rows"][0]["item_version"]

    change(planning_store, KEY, due_on=SECOND)
    old = window(planning_store, FIRST)
    assert old["state"] == "none" and old["rows"] == []
    second = window(planning_store, SECOND)
    assert {row["plan_id"] for row in second["rows"]} == {KEY, OTHER}

    current = identity(planning_store, KEY)["rows"][0]
    assert current in second["rows"]
    assert current["item_version"] != item["item_version"]
    assert current["values"]["due_on"] == SECOND
    assert current["values"]["lifecycle"] == "active"
    smaller = window(planning_store, SECOND, limit=1)
    assert smaller["state"] == "partial" and len(smaller["rows"]) == 1


def test_a_restricted_reader_sees_only_released_fields_and_versions(planning_store):
    initial = identity(planning_store, KEY)["rows"][0]
    with request_scope(_external()):
        (released,) = window(planning_store, FIRST)["rows"]
        unavailable = window(planning_store, FIRST, column="confidential_on")
        missing = window(planning_store, FIRST, column="no_such_field")
    assert released["values"]["due_on"] == FIRST
    assert "venue" not in released["values"]
    assert "confidential_on" not in released["values"]
    assert "body" not in released
    assert released["item_version"] != initial["item_version"]
    assert unavailable["state"] == missing["state"] == "unavailable"
    assert unavailable["scope"] == missing["scope"] is None

    change(planning_store, KEY, venue="South test hall")
    assert identity(planning_store, KEY)["rows"][0]["item_version"] != initial["item_version"]
    with request_scope(_external()):
        assert identity(planning_store, KEY)["rows"] == [released]


def test_a_whole_body_edit_changes_the_readers_item_version(store):
    manifest = manifest_text("planning").removesuffix("---\n") + "    due_on: {type: date}\n---\n"
    store.create_collection(manifest_path("planning"), manifest, why="create the schedule", scaffold=False)
    store.append_record(
        CID, item_key=KEY, item={"title": "Check the fixtures", "kind": "outcome", "due_on": FIRST},
        body="Inspect the hinges.", why="plan the inspection",
    )
    with request_scope(_external()):
        (before,) = identity(store, KEY)["rows"]
    assert before["body"] == "Inspect the hinges."

    existing = query(store, plan_id=KEY)["rows"][0]
    with preview_store(store.root, store.handle):
        plan_memory(store.root, "update", collection=CID, item_id=existing["id"],
                    body="Inspect the hinges, then check the spacers.", why="revise the inspection")

    with request_scope(_external()):
        (after,) = identity(store, KEY)["rows"]
    assert after["body"] == "Inspect the hinges, then check the spacers."
    assert after["item_version"] != before["item_version"]


def test_row_specific_policy_refuses_the_window_but_admits_a_visible_key(planning_store):
    write_scope(planning_store.root, paths=f"Planning/**/{KEY}.md")
    write_rule(planning_store.root, ceiling=0)
    with request_scope(_external()):
        broad = window(planning_store, FIRST)
        assert broad["state"] == "unavailable" and broad["rows"] == []
        assert identity(planning_store, OTHER)["rows"][0]["plan_id"] == OTHER
        hidden = identity(planning_store, KEY)
        missing = identity(planning_store, "33333333-3333-4333-8333-333333333333")
        assert hidden["state"] == missing["state"] == "none"
        assert hidden["rows"] == missing["rows"] == []


def test_an_unindexed_small_collection_answers_from_current_rows(store):
    manifest = manifest_text("planning").removesuffix("---\n") + "    due_on: {type: date}\n---\n"
    store.create_collection(manifest_path("planning"), manifest, why="create the schedule", scaffold=False)
    store.append_record(
        CID, item_key=KEY, item={"title": "Check the fixtures", "kind": "outcome", "due_on": FIRST},
        body="Inspect the fixtures, then collect the keys.", why="plan the inspection",
    )
    store.append_record(
        CID, item_key=OTHER, item={"title": "Check the labels", "kind": "outcome", "due_on": SECOND},
        why="plan the label review",
    )
    first = window(store, FIRST)
    assert first["state"] == "items"
    (item,) = first["rows"]
    assert item["plan_id"] == KEY
    assert item["body"] == "Inspect the fixtures, then collect the keys."
    assert item["values"]["due_on"] == FIRST
    assert window(store, SECOND)["rows"][0]["plan_id"] == OTHER


def test_an_unindexed_collection_past_the_key_cap_has_no_census(store):
    from uuid import uuid4

    manifest = manifest_text("planning").removesuffix("---\n") + "    due_on: {type: date}\n---\n"
    store.create_collection(manifest_path("planning"), manifest, why="create the schedule", scaffold=False)
    for position in range(33):
        store.append_record(
            CID, item_key=str(uuid4()),
            item={"title": f"Inspect station {position}", "kind": "outcome", "due_on": FIRST},
            why="plan the inspection",
        )
    reply = window(store, FIRST)
    assert reply["state"] == "unavailable"
    assert reply["rows"] == []


def test_an_authorised_body_left_out_of_the_byte_budget_marks_the_page_partial(planning_store):
    for title in ("Inspect the drive", "Inspect the bearing"):
        planning_store.append_record(
            CID, item={"title": title, "kind": "outcome", "due_on": FIRST},
            body="Inspect the bolts.\n" * 1700, why="plan the inspection",
        )
    reply = window(planning_store, FIRST)
    assert reply["state"] == "partial"
    assert len(reply["rows"]) == 3
    assert sum("body" in row for row in reply["rows"]) == 2
    assert len({row["item_version"] for row in reply["rows"]}) == 3
