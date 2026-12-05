"""Current Planning pages keep date scope, identity and disclosure together."""

from __future__ import annotations

import pytest
from test_collection_store_writer import CID, KEY, OTHER, manifest_path, manifest_text
from test_collection_store_writer import store as store
from test_governance_egress import _external, write_rule, write_scope

from exomem import planning, record_page
from exomem.cli_ops import OpError
from exomem.collection_store.preview import preview_store
from exomem.governance import scrubber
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

    with preview_store(planning_store.root, planning_store.handle):
        plan_memory(planning_store.root, "update", collection=CID, item_id=item["id"],
                    changes={"due_on": SECOND}, why="move the inspection")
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
        refusals = []
        for column in ("confidential_on", "no_such_field"):
            with pytest.raises(OpError) as refused:
                window(planning_store, FIRST, column=column)
            refusals.append((refused.value.code, refused.value.message.replace(column, "FIELD")))
    assert released["values"]["due_on"] == FIRST
    assert "venue" not in released["values"]
    assert "confidential_on" not in released["values"]
    assert "body" not in released
    assert released["item_version"] != initial["item_version"]
    withheld, missing = refusals
    assert withheld == missing
    assert "due_on" in missing[1] and "confidential_on" not in missing[1]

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


def test_a_window_over_row_specific_access_holds_only_the_readable_items(planning_store):
    write_scope(planning_store.root, paths=f"Planning/**/{KEY}.md")
    write_rule(planning_store.root, ceiling=0)
    with request_scope(_external()):
        assert window(planning_store, FIRST)["state"] == "none"
        (visible,) = window(planning_store, SECOND)["rows"]
        assert visible["plan_id"] == OTHER
        assert identity(planning_store, OTHER)["rows"][0]["plan_id"] == OTHER
        hidden = identity(planning_store, KEY)
        missing = identity(planning_store, "33333333-3333-4333-8333-333333333333")
        assert hidden["state"] == missing["state"] == "none"
        assert hidden["rows"] == missing["rows"] == []


def test_a_ready_index_answers_a_window_without_the_ordinary_query(planning_store, monkeypatch):
    # The ordinary query reads every item first, so a window that fell back to it would fail on a large collection.
    monkeypatch.setattr(planning, "query", lambda *_args, **_kwargs: pytest.fail("the window read the whole collection"))
    assert window(planning_store, FIRST)["rows"][0]["plan_id"] == KEY
    assert identity(planning_store, KEY)["rows"][0]["plan_id"] == KEY


def test_a_collection_without_an_index_answers_past_its_archived_items(store):
    from uuid import uuid4

    manifest = manifest_text("planning").removesuffix("---\n") + "    due_on: {type: date}\n---\n"
    store.create_collection(manifest_path("planning"), manifest, why="create the schedule", scaffold=False)
    store.append_record(
        CID, item_key=KEY, item={"title": "Check the fixtures", "kind": "outcome", "due_on": FIRST},
        body="Inspect the fixtures, then collect the keys.", why="plan the inspection",
    )
    for position in range(40):
        store.append_record(
            CID, item_key=str(uuid4()), why="keep an old inspection",
            item={"title": f"Inspect station {position}", "kind": "outcome", "due_on": FIRST, "status": "cancelled", "lifecycle": "archived"},
        )
    reply = window(store, FIRST)
    assert reply["state"] == "items"
    (item,) = reply["rows"]
    assert item["body"] == "Inspect the fixtures, then collect the keys."
    assert item == identity(store, KEY)["rows"][0]
    assert window(store, SECOND)["state"] == "none"


def test_an_access_rule_elsewhere_leaves_the_owners_window_whole(planning_store):
    before = window(planning_store, FIRST)
    write_scope(planning_store.root, paths="Notes/Elsewhere/**")
    write_rule(planning_store.root, ceiling=0)
    after = window(planning_store, FIRST)
    assert after["state"] == "items"
    assert after["rows"] == before["rows"]


def test_a_file_collection_answers_a_window_and_an_item(tmp_path):
    from test_planning_mutation import _manifest

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    path = "Knowledge Base/Planning/Work/_collection.md"
    manifest = _manifest().replace("    area:\n", "    due_on:\n      type: date\n    area:\n")
    planning.create_collection(tmp_path, path, manifest, why="create the schedule")
    for key, day in ((KEY, FIRST), (OTHER, SECOND)):
        planning.add(tmp_path, path, item={"title": f"Inspect on {day}", "kind": "outcome", "due_on": day},
                     body="Collect the keys.", plan_id=key, why="plan the inspection")

    def read(**scope):
        return plan_memory(tmp_path, "query", collection=path, bounded=True, **scope)

    page = read(date_column="due_on", date_from=FIRST, date_to=FIRST)
    assert page["state"] == "items"
    (item,) = page["rows"]
    assert (item["plan_id"], item["values"]["due_on"]) == (KEY, FIRST)
    assert item["body"] == "Collect the keys."
    assert read(plan_id=KEY)["rows"] == [item]
    assert read(date_column="due_on", date_from=FIRST, date_to=SECOND, limit=1)["state"] == "partial"
    with pytest.raises(OpError, match="due_on"):
        read(date_column="due", date_from=FIRST, date_to=FIRST)


def test_an_authorised_body_left_out_of_the_byte_budget_marks_the_page_partial(planning_store):
    # Each body fits a flat reply alone; the client sees both the structured copy and the escaped text copy.
    for title in ("Inspect the drive", "Inspect the bearing"):
        planning_store.append_record(
            CID, item={"title": title, "kind": "outcome", "due_on": FIRST},
            body="Inspect the bolts.\n" * 650, why="plan the inspection",
        )
    reply = window(planning_store, FIRST)
    assert reply["state"] == "partial"
    assert len(reply["rows"]) == 3
    assert sum("body" in row for row in reply["rows"]) == 2
    assert len({row["item_version"] for row in reply["rows"]}) == 3
    assert record_page.mcp_bytes(reply) + record_page.wrapper_reserve() <= record_page.BUDGET_BYTES


def test_an_item_too_long_for_the_page_leaves_the_other_items_on_it(planning_store):
    planning_store.append_record(
        CID, item={"title": "Inspect the drive", "kind": "outcome", "due_on": FIRST, "venue": "North hall " * 1700},
        why="plan the inspection",
    )
    planning_store.append_record(
        CID, item={"title": "Review the bearing", "kind": "outcome", "due_on": FIRST}, why="plan the review",
    )
    reply = window(planning_store, FIRST)
    assert reply["state"] == "partial"
    assert {row["values"]["title"] for row in reply["rows"]} == {"Check the fixtures", "Review the bearing"}


def test_an_indexed_window_keeps_the_items_after_one_too_large_for_any_page(planning_store):
    planning_store.append_record(
        CID, item={"title": "Inspect the drive", "kind": "outcome", "due_on": FIRST, "venue": "North hall " * 2900},
        why="plan the inspection",
    )
    for number in range(20):
        planning_store.append_record(CID, item={"title": f"Review bay {number:02}", "kind": "outcome",
                                                "due_on": SECOND}, why="plan the review")
    reply = query(planning_store, bounded=True, date_column="due_on", date_from=FIRST, date_to=SECOND)
    assert reply["state"] == "partial"
    assert "Inspect the drive" not in {row["values"]["title"] for row in reply["rows"]}
    assert sum(row["values"]["due_on"] == SECOND for row in reply["rows"]) == 21


def test_an_indexed_window_keeps_the_items_after_one_whose_fields_outgrow_any_page(store):
    manifest = manifest_text("planning").removesuffix("---\n") + """    due_on: {type: date, filterable: true}
    venue: {type: string}
    notes: {type: string}
indexes:
  lifecycle_due_on:
    keys: [{field: lifecycle}, {field: due_on}]
---
"""
    manifest = manifest.replace("    lifecycle: {type: string}", "    lifecycle: {type: string, filterable: true}")
    store.create_collection(manifest_path("planning"), manifest, why="create the schedule", scaffold=False)
    # Each field fits alone; together they outgrow the reader's per-row bound.
    store.append_record(CID, item={"title": "Inspect the drive", "kind": "outcome", "due_on": FIRST,
                                   "venue": "North hall " * 1800, "notes": "Bring the gauge. " * 1200},
                        why="plan the inspection")
    for number in range(20):
        store.append_record(CID, item={"title": f"Review bay {number:02}", "kind": "outcome", "due_on": SECOND},
                            why="plan the review")
    reply = query(store, bounded=True, date_column="due_on", date_from=FIRST, date_to=SECOND)
    assert reply["state"] == "partial"
    assert sum(row["values"]["due_on"] == SECOND for row in reply["rows"]) == 20


def test_a_page_ends_at_the_first_item_that_misses_the_space_left(planning_store):
    # Each long item fits an empty page alone, but not after another one, so the page stops there.
    for title in ("Inspect the drive", "Inspect the bearing"):
        planning_store.append_record(
            CID, item={"title": title, "kind": "outcome", "due_on": FIRST, "venue": "North hall " * 1000},
            why="plan the inspection",
        )
    reply = query(planning_store, bounded=True, date_column="due_on", date_from=FIRST, date_to=SECOND)
    assert reply["state"] == "partial"
    assert {row["values"]["due_on"] for row in reply["rows"]} == {FIRST}


def test_a_file_window_holding_an_item_too_large_for_the_ordinary_reply_is_partial(tmp_path):
    from test_planning_mutation import _manifest

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    path = "Knowledge Base/Planning/Work/_collection.md"
    manifest = _manifest().replace("    area:\n", "    due_on:\n      type: date\n    venue:\n      type: string\n    area:\n")
    planning.create_collection(tmp_path, path, manifest, why="create the schedule")
    # The large item comes first, so a page that stopped at it would hide the small one.
    for key, venue in ((KEY, "North hall " * 2900), (OTHER, "South hall")):
        planning.add(tmp_path, path, item={"title": f"Inspect {key[:4]}", "kind": "outcome", "due_on": FIRST,
                                           "venue": venue}, plan_id=key, why="plan the inspection")
    page = plan_memory(tmp_path, "query", collection=path, bounded=True, date_column="due_on",
                       date_from=FIRST, date_to=FIRST)
    assert page["state"] == "partial"
    assert [row["plan_id"] for row in page["rows"]] == [OTHER]


def test_an_unindexed_window_holding_an_item_too_large_for_the_ordinary_reply_keeps_the_rest(store):
    manifest = manifest_text("planning").removesuffix("---\n") + (
        "    due_on: {type: date}\n    venue: {type: string}\n---\n")
    store.create_collection(manifest_path("planning"), manifest, why="create the schedule", scaffold=False)
    # The large item comes first, so a page that stopped at it would hide the small one.
    for key, venue in ((KEY, "North hall " * 2900), (OTHER, "South hall")):
        store.append_record(CID, item_key=key, item={"title": f"Inspect {key[:4]}", "kind": "outcome",
                                                     "due_on": FIRST, "venue": venue}, why="plan the inspection")
    page = window(store, FIRST)
    assert page["state"] == "partial"
    assert [row["plan_id"] for row in page["rows"]] == [OTHER]


def test_a_busy_unindexed_window_answers_the_start_of_the_window(store):
    manifest = manifest_text("planning").removesuffix("---\n") + (
        "    due_on: {type: date}\n    venue: {type: string}\n---\n")
    store.create_collection(manifest_path("planning"), manifest, why="create the schedule", scaffold=False)
    for number in range(12):
        store.append_record(CID, item={"title": f"Inspect bay {number:02}", "kind": "outcome", "due_on": FIRST,
                                       "venue": "North hall " * 300}, why="plan the inspection")
    page = window(store, FIRST)
    assert page["state"] == "partial"
    assert page["rows"]


def test_a_page_stays_within_the_budget_after_the_scrubber_masks_credentials(planning_store):
    # The terminal scrubber replaces each credential-shaped token with a longer marker before the client sees it.
    for number in range(40):
        planning_store.append_record(
            CID, item={"title": f"Rotate key {number}", "kind": "outcome", "due_on": FIRST},
            body=("Rotate ghp_" + "A" * 36 + " today.\n") * 12, why="plan the rotation",
        )
    reply = window(planning_store, FIRST, limit=100)
    cleaned, _blocked = scrubber.scrub_value(reply)
    assert reply["state"] == "partial"
    assert record_page.mcp_bytes(cleaned) + record_page.wrapper_reserve() <= record_page.BUDGET_BYTES


def test_a_window_holds_an_item_timed_during_its_last_day(store, tmp_path):
    from test_planning_mutation import _manifest

    timed = f"{FIRST}T21:30:00-05:00"
    manifest = manifest_text("planning").removesuffix("---\n") + "    starts_at: {type: datetime}\n    note: {type: string}\n---\n"
    store.create_collection(manifest_path("planning"), manifest, why="create the schedule", scaffold=False)
    store.append_record(CID, item_key=KEY, item={"title": "Call the station", "kind": "outcome", "starts_at": timed,
                                                  "note": "Saturday"}, why="plan the call")
    assert [row["plan_id"] for row in window(store, FIRST, column="starts_at")["rows"]] == [KEY]
    assert window(store, SECOND, column="starts_at")["state"] == "none"
    open_ended = query(store, bounded=True, date_column="starts_at", date_from=FIRST, date_to="9999-12-31")
    assert [row["plan_id"] for row in open_ended["rows"]] == [KEY]
    with pytest.raises(OpError, match="type date or datetime"):
        window(store, FIRST, column="note")

    (tmp_path / "Knowledge Base").mkdir()
    (tmp_path / "Knowledge Base" / "log.md").write_text("# Log\n", encoding="utf-8")
    path = "Knowledge Base/Planning/Work/_collection.md"
    planning.create_collection(tmp_path, path, _manifest().replace("    area:\n", "    starts_at:\n      type: datetime\n    area:\n"),
                               why="create the schedule")
    planning.add(tmp_path, path, item={"title": "Call the station", "kind": "outcome", "starts_at": timed},
                 plan_id=KEY, why="plan the call")
    page = plan_memory(tmp_path, "query", collection=path, bounded=True, date_column="starts_at", date_from=FIRST, date_to=FIRST)
    assert [row["plan_id"] for row in page["rows"]] == [KEY]
