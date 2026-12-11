"""A Planning write that sets a window date adds the plan's window fields; nothing else is added.

An agent that books something for a day or a period writes `window_start` and `window_end`. A plan that was made
without them refused that write, so the booking went into a note or was dropped. The write now adds the two fields
itself, at any `proactive_capture` setting, because the person asked for the item.
"""

from __future__ import annotations

import pytest
from test_automatic_collection import WHY
from test_automatic_collection import file_vault as file_vault  # noqa: F401 - the fixture, by name
from test_automatic_collection import (
    silent_capture as silent_capture,  # noqa: F401 - autouse: capture is silent
)
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_planning_mutation import _manifest as planning_manifest

from evermatter import envelope, records, structured_collections
from evermatter.cli_ops import OpError
from evermatter.plan_memory import plan_memory

PLAN = "Knowledge Base/Planning/Roadmap/_collection.md"
ITEM = {"title": "Repaint the fence"}


def create_plan(vault, manifest=None) -> None:
    plan_memory(vault, "create", manifest_path=PLAN, manifest_text=manifest or planning_manifest(), why=WHY)


def declared(vault) -> list[str]:
    path = vault / PLAN
    return list(structured_collections.parse_manifest_bytes(vault, path, path.read_bytes()).schema.fields)


def add(vault, **item):
    return plan_memory(vault, "add", collection=PLAN, item={**ITEM, **item}, why=WHY)


def test_a_windowed_item_adds_both_window_fields_with_capture_off(file_vault):
    """Copying Records' `new_fields` gate would refuse the person's own booking under advisory or off capture."""
    create_plan(file_vault)
    envelope.set_disposition("proactive_capture", "off")

    reply = add(file_vault, window_start="2026-12-14", window_end="2026-12-16")

    assert reply["added_fields"] == ["window_start", "window_end"]
    assert {"window_start", "window_end"} <= set(declared(file_vault))
    saved = plan_memory(file_vault, "query", collection=PLAN)["rows"]
    assert [(row["title"], row["window_start"]) for row in saved] == [("Repaint the fence", "2026-12-14")]
    operations = [event["operation"] for event in records.agent_audit_history(file_vault, PLAN)["events"]]
    assert operations.count("plan_revise") == 1 and operations.index("plan_add") < operations.index("plan_revise")


def test_one_window_field_adds_the_pair(file_vault):
    """A start with no end still gives the plan both fields, so a later end date needs no second schema change."""
    create_plan(file_vault)

    reply = add(file_vault, window_start="2026-12-14")

    assert reply["added_fields"] == ["window_start", "window_end"]
    assert "window_end" in declared(file_vault)


def test_a_plan_that_declares_one_window_field_gains_only_the_other(file_vault):
    """Adding a field the manifest already declares would duplicate its key and corrupt the manifest."""
    create_plan(file_vault, planning_manifest().replace("    area:\n      type: string\n", "    area:\n      type: string\n    window_start:\n      type: date\n"))

    reply = add(file_vault, window_end="2026-12-16")

    assert reply["added_fields"] == ["window_end"]
    assert declared(file_vault).count("window_start") == 1 and "window_end" in declared(file_vault)


def test_an_item_without_window_dates_adds_nothing(file_vault):
    """A plain item must not widen the plan's schema."""
    create_plan(file_vault)

    reply = add(file_vault)

    assert "added_fields" not in reply and "window_start" not in declared(file_vault)


def test_a_bad_window_date_is_refused_and_adds_nothing(file_vault):
    """A refused write must leave the plan's schema as it was."""
    create_plan(file_vault)

    with pytest.raises(OpError):
        add(file_vault, window_start="next tuesday")

    assert "window_start" not in declared(file_vault)
    assert plan_memory(file_vault, "query", collection=PLAN)["rows"] == []


def test_a_windowed_add_refused_for_another_value_leaves_the_plan_and_its_audit_log_as_they_were(file_vault):
    """Declaring the fields before the item was judged left a schema change and a revise for a refused write."""
    create_plan(file_vault)
    manifest = (file_vault / PLAN).read_bytes()
    events = records.agent_audit_history(file_vault, PLAN)["events"]

    with pytest.raises(OpError):
        add(file_vault, window_start="2026-12-14", status="no-such-status")

    assert (file_vault / PLAN).read_bytes() == manifest
    assert records.agent_audit_history(file_vault, PLAN)["events"] == events


def test_the_reply_tells_the_person_which_fields_the_write_added(file_vault):
    """Only the structured `added_fields` named the schema change, so the agent never told the person about it."""
    from test_collection_store_service import call

    create_plan(file_vault)

    reply = call(file_vault, "plan_memory", action="add", collection=PLAN, why=WHY,
                 item={**ITEM, "window_start": "2026-12-14"})

    assert "Added window_start and window_end to this plan" in reply["user_summary"]


def test_a_curation_step_with_window_dates_on_a_plan_without_them_names_the_remedy(file_vault):
    """A sealed step cannot declare fields; refusing its dates as undeclared left the agent no way to save them."""
    from evermatter import planning

    create_plan(file_vault)

    with pytest.raises(structured_collections.CollectionError) as refused:
        planning.prepare(file_vault, "add", {"collection": PLAN, "item": {**ITEM, "window_start": "2026-12-14"},
                                              "why": WHY, "expected_container_hash": None})

    assert "add_plan_item" in refused.value.reason and "window_end" in refused.value.reason
    assert "window_start" not in declared(file_vault)


def test_another_undeclared_field_is_still_refused_and_adds_nothing(file_vault):
    """Planning's window fields are the only ones that a write may add: a colour is the person's to declare."""
    create_plan(file_vault)

    with pytest.raises(OpError):
        add(file_vault, window_start="2026-12-14", colour="red")

    assert not {"colour", "window_start", "window_end"} & set(declared(file_vault))


def test_a_plan_whose_fields_cannot_be_edited_in_place_is_refused_naming_the_window_fields(file_vault):
    """A silent skip would drop the dates; the refusal must say which two fields the owner adds by a revise."""
    head = planning_manifest().split("  fields:\n")[0]
    names = "title kind status lifecycle priority commitment horizon health area parent".split()
    flow = head + "  fields: {title: {type: string, required: true}, " + ", ".join(f"{name}: {{type: string}}" for name in names[1:]) + "}\n---\n"
    create_plan(file_vault, flow)

    with pytest.raises(OpError) as refused:
        add(file_vault, window_start="2026-12-14")

    assert "window_start" in refused.value.message and "window_end" in refused.value.message
    assert "window_start" not in declared(file_vault)


def test_a_served_plan_gains_the_window_fields_on_an_add_and_on_an_edit_by_item_id(service):
    """A store collection takes the revision through its own writer; an item id bound before it must stay valid."""
    from test_collection_store_service import RELEASE_PLAN, RELEASE_PLAN_ID
    from test_collection_store_service import call as served_call
    from test_collection_store_summary import sqlite_text
    from test_collection_store_writer import CID, manifest_path, manifest_text

    root = service.root
    text = sqlite_text(manifest_text("planning").replace(CID, RELEASE_PLAN_ID).replace("title: Work", f"title: {RELEASE_PLAN}"))
    served_call(root, "plan_memory", action="create", manifest_path=manifest_path("planning").replace("Work", "Release"),
                manifest_text=text, why="plan the releases")
    served_call(root, "plan_memory", action="add", collection=RELEASE_PLAN, why="plan it", item={"title": "Cut the release"})
    [row] = served_call(root, "plan_memory", action="query", collection=RELEASE_PLAN)["rows"]

    edited = served_call(root, "plan_memory", action="update", collection=RELEASE_PLAN, item_id=row["id"],
                         changes={"window_start": "2026-12-14", "window_end": "2026-12-14"}, why="it is booked")

    assert edited["added_fields"] == ["window_start", "window_end"]
    [saved] = served_call(root, "plan_memory", action="query", collection=RELEASE_PLAN)["rows"]
    assert (saved["window_start"], saved["window_end"]) == ("2026-12-14", "2026-12-14")
