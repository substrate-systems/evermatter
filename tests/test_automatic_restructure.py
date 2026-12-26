"""A restructure that the agent starts on its own is bounded by the server.

`restructure` takes `automatic: true`. The flag is honoured only inside the bounds of `evermatter.automatic_collection`; a
refusal changes nothing and the same call without the flag is unchanged. Cases drive the dispatcher that MCP, REST and
the CLI share, on a real temporary vault of each storage mode.
"""

from __future__ import annotations

import pytest
from conftest import initialize_vault_state_offline
from record_fixtures import LEDGER_COLLECTION_PATH, LEDGER_MANIFEST_TEXT
from test_automatic_collection import WHY, records_manifest
from test_automatic_collection import (
    silent_capture as silent_capture,  # noqa: F401 - autouse: capture is silent
)
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_collection_store_writer import store as store  # noqa: F401 - the fixture, by name
from test_planning_mutation import _manifest as planning_manifest
from test_restructure import make_file_work, make_store_work
from test_restructure import mode as mode  # noqa: F401 - the fixture, by name
from test_restructure import work as work  # noqa: F401 - the fixture, by name
from test_restructure_identity import TARGET, other
from test_single_purpose_tools_mcp import _call, _session
from test_single_purpose_tools_mcp import build as build  # noqa: F401 - the fixture, by name

from evermatter import automatic_collection, envelope, restructure
from evermatter.cli_ops import OpError
from evermatter.plan_memory import plan_memory

MAX_FIELDS = automatic_collection.MAX_FIELDS
RETIRE_COUNT = [{"step": "retire_field", "field": "count"}]
RENAME_COUNT = [{"step": "rename_field", "field": "count", "to": "number"}]


def retitle(title: str) -> list[dict]:
    return [{"step": "retitle", "title": title}]


def history(work) -> list[dict]:
    return work.operate("inspect", collection=work.collection_id)["shape_history"]["entries"]


@pytest.fixture
def agent_work(mode, tmp_path, request):
    """A two-row collection of this storage mode that the agent created on its own."""
    if mode == "store":
        return make_store_work(request.getfixturevalue("store"), automatic=True)
    return make_file_work(tmp_path, automatic=True)


def test_an_automatic_restructure_commits_and_its_history_entry_says_the_agent_did_it(agent_work):
    work = agent_work
    applied = work.restructure(steps=RETIRE_COUNT, automatic=True)

    assert applied["shape"]["origin"] == "automatic"
    assert history(work)[0]["id"] == applied["shape"]["id"]
    assert work.manifest()["item_schema"]["fields"]["count"]["retired"] is True


def test_an_automatic_restructure_names_no_origin(work):
    error = work.refused(steps=RETIRE_COUNT, automatic=True, origin="user_choice")

    assert error["code"] == "INVALID_RESTRUCTURE"


@pytest.mark.parametrize("level", ["advisory", "off"])
def test_an_automatic_restructure_needs_silent_capture(work, level):
    envelope.set_disposition("proactive_capture", level)
    manifest = work.manifest()

    error = work.refused(steps=RETIRE_COUNT, automatic=True)

    assert error["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED"
    assert error["bound"] == "proactive_capture" and error["disposition"] == level
    # Under advisory the agent proposes and restructures after the user confirms; under off only when the user asked.
    way = error["message"].split("; ")[-1]
    assert way == (
        "restructure without `automatic` only if the user asked for it" if level == "off"
        else "propose the change in plain words to the user, and restructure without `automatic` after they confirm"
    )
    assert work.manifest() == manifest
    # What the owner asked for stays served: the same steps, without the flag, still apply.
    assert work.restructure(steps=RETIRE_COUNT)["shape"]["origin"] == "user_choice"


def room_in_one_call(work):
    """Put the collection near the field cap without crossing the separate step cap."""
    room = MAX_FIELDS - len(work.manifest()["item_schema"]["fields"])
    while room >= restructure.MAX_STEPS:
        work.restructure(steps=[
            {"step": "add_field", "field": f"seed_{room}_{n}", "type": "string"}
            for n in range(restructure.MAX_STEPS - 1)
        ])
        room -= restructure.MAX_STEPS - 1
    return room


def test_a_change_that_adds_fields_past_the_field_bound_is_refused_and_applies_without_the_flag(agent_work):
    work = agent_work
    room = room_in_one_call(work)
    over = [{"step": "add_field", "field": f"extra{n}", "type": "string"} for n in range(room + 1)]
    manifest = work.manifest()

    error = work.refused(steps=over, automatic=True)

    assert error["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED" and error["bound"] == "fields"
    assert error["fields"] == MAX_FIELDS + 1
    assert work.manifest() == manifest
    assert work.restructure(steps=over)["shape"]["origin"] == "user_choice"


def test_a_change_that_adds_fields_up_to_the_field_bound_is_accepted(agent_work):
    work = agent_work
    room = room_in_one_call(work)
    at_bound = [{"step": "add_field", "field": f"extra{n}", "type": "string"} for n in range(room)]

    assert work.restructure(steps=at_bound, automatic=True)["shape"]["origin"] == "automatic"


def test_a_collection_the_owner_made_takes_fields_past_the_bound_automatically(work):
    # The bound stops an agent's own collections from sprawling; an owner's collection is as wide as the owner made it.
    room = room_in_one_call(work)
    over = [{"step": "add_field", "field": f"extra{n}", "type": "string"} for n in range(room + 1)]

    applied = work.restructure(steps=over, automatic=True)

    assert applied["shape"]["origin"] == "automatic"
    assert len(work.manifest()["item_schema"]["fields"]) == MAX_FIELDS + 1


def test_a_user_design_protects_every_step_but_an_addition(mode, tmp_path, request):
    work = (
        make_store_work(request.getfixturevalue("store"), origin="user_design") if mode == "store"
        else make_file_work(tmp_path, origin="user_design")
    )
    manifest = work.manifest()

    error = work.refused(steps=RETIRE_COUNT, automatic=True)

    assert error["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED"
    assert error["bound"] == "decision" and error["decided_by"] == "user_design"
    assert work.manifest() == manifest
    added = work.restructure(steps=[{"step": "add_field", "field": "note", "type": "string"}], automatic=True)
    assert added["shape"]["origin"] == "automatic"


def test_an_automatic_step_may_not_change_what_the_user_chose_or_undo_it(work):
    chosen = work.restructure(steps=[{"step": "add_field", "field": "note", "type": "string"}])
    fields = work.manifest()["item_schema"]["fields"]

    own_field = work.refused(steps=[{"step": "retire_field", "field": "note"}], automatic=True)
    undo = work.refused(undo=chosen["shape"]["id"], automatic=True)

    assert own_field["bound"] == undo["bound"] == "decision"
    assert own_field["decision"] == undo["decision"] == chosen["shape"]["id"]
    assert work.manifest()["item_schema"]["fields"] == fields
    # What the user decided nothing about stays open to the agent.
    assert work.restructure(steps=RENAME_COUNT, automatic=True)["shape"]["origin"] == "automatic"


def test_an_automatic_merge_may_not_rename_a_field_the_user_chose(store):
    work = make_store_work(store)
    work.restructure(steps=[{"step": "add_field", "field": "price", "type": "number"}])
    target = other(store, "view-per-row")
    rows, target_rows = work.rows(), target.rows()

    renamed = work.refused(steps=[{"step": "merge_into", "target": TARGET, "mapping": {"price": "cost"}}], automatic=True)

    assert renamed["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED" and renamed["bound"] == "decision"
    assert (work.rows(), target.rows()) == (rows, target_rows)
    # A merge that keeps every name changes none of what the user chose.
    merged = work.restructure(steps=[{"step": "merge_into", "target": TARGET}], automatic=True)
    assert merged["shape"]["origin"] == "automatic"


@pytest.mark.parametrize("steps", [RETIRE_COUNT, retitle("Plants"), [{"step": "retire"}]])
def test_an_automatic_step_takes_nothing_the_user_made_out_of_sight(work, steps):
    manifest = work.manifest()

    refused = work.refused(steps=steps, automatic=True)

    assert refused["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED" and refused["bound"] == "decision"
    assert work.manifest() == manifest
    # A rename keeps every value where a read finds it, and a detail that the agent added is the agent's to set aside.
    work.restructure(steps=RENAME_COUNT, automatic=True)
    work.restructure(steps=[{"step": "add_field", "field": "note", "type": "string"}], automatic=True)
    aside = work.restructure(steps=[{"step": "retire_field", "field": "note"}], automatic=True)
    assert aside["shape"]["origin"] == "automatic"
    assert work.restructure(steps=[{"step": "retire"}])["shape"]["origin"] == "user_choice"


def test_an_agents_own_list_is_not_put_away_once_the_user_decided_about_it(agent_work):
    chosen = agent_work.restructure(steps=[{"step": "add_field", "field": "note", "type": "string"}])

    refused = agent_work.refused(steps=[{"step": "retire"}], automatic=True)

    assert refused["bound"] == "decision" and refused["decision"] == chosen["shape"]["id"]


def test_what_the_user_decided_travels_with_the_rows_of_an_automatic_merge(store):
    work = make_store_work(store)
    work.restructure(steps=[{"step": "add_field", "field": "price", "type": "number"}])
    store.create_collection(manifest_path().replace("Work", "Estimates"), manifest_text().replace(CID, TARGET).replace(
        "title: Work\n", "title: Estimates\n"), why=WHY, scaffold=False, automatic=True)
    target = make_store_work(store, created=False, collection_id=TARGET)
    work.restructure(steps=[{"step": "merge_into", "target": TARGET}], automatic=True)

    field = target.refused(steps=[{"step": "retire_field", "field": "price"}], automatic=True)
    whole = target.refused(steps=[{"step": "retire"}], automatic=True)

    assert field["bound"] == whole["bound"] == "decision"
    assert field["decision"] == history(target)[0]["id"]


def test_the_agent_undoes_its_own_move_though_the_user_had_decided_a_field(store):
    work = make_store_work(store)
    work.restructure(steps=[{"step": "add_field", "field": "price", "type": "number"}])
    target = other(store, "view-per-row")
    for steps in ([{"step": "merge_into", "target": TARGET}],
                  [{"step": "split_out", "where": {"field": "title", "op": "eq", "value": "b"}, "title": "Later"}]):
        before = work.rows(), target.rows()
        moved = work.restructure(steps=steps, automatic=True)["shape"]

        assert work.restructure(undo=moved["id"], automatic=True)["shape"]["undoes"] == moved["id"]
        assert (work.rows(), target.rows()) == before


def test_a_merge_done_again_carries_the_users_decision_again(store):
    work = make_store_work(store)
    work.restructure(steps=[{"step": "add_field", "field": "price", "type": "number"}])
    target = other(store, "view-per-row")
    merged = work.restructure(steps=[{"step": "merge_into", "target": TARGET}], automatic=True)["shape"]
    undone = work.restructure(undo=merged["id"])["shape"]
    work.restructure(undo=undone["id"])

    refused = target.refused(steps=[{"step": "rename_field", "field": "price", "to": "cost"}], automatic=True)

    assert refused["bound"] == "decision" and refused["decision"] == history(target)[0]["id"]


def test_an_automatic_merge_into_a_list_the_user_designed_is_refused(store):
    work = make_store_work(store)
    store.create_collection(manifest_path().replace("Work", "Estimates"), manifest_text().replace(CID, TARGET).replace(
        "title: Work\n", "title: Estimates\n"), why=WHY, scaffold=False, origin="user_design")
    target = make_store_work(store, created=False, collection_id=TARGET)
    rows = work.rows()

    refused = work.refused(steps=[{"step": "merge_into", "target": TARGET}], automatic=True)

    assert refused["bound"] == "decision" and refused["decided_by"] == "user_design"
    assert work.rows() == rows and target.rows() == {}
    assert work.restructure(steps=[{"step": "merge_into", "target": TARGET}])["shape"]["origin"] == "user_choice"


def test_an_automatic_merge_counts_on_the_list_that_takes_the_rows(store):
    work = make_store_work(store)
    target = other(store, "view-per-row")
    for name, to in (("count", "one"), ("one", "two"), ("two", "count")):
        target.restructure(steps=[{"step": "rename_field", "field": name, "to": to}], automatic=True)

    refused = work.refused(steps=[{"step": "merge_into", "target": TARGET}], automatic=True)

    assert refused["bound"] == "daily" and refused["restructures"] == automatic_collection.MAX_RESTRUCTURES_PER_WINDOW


def test_the_fourth_automatic_restructure_of_a_collection_in_a_day_is_refused_and_a_plain_one_is_not(agent_work):
    work = agent_work
    for title in ["Plants", "Garden", "Yard"][: automatic_collection.MAX_RESTRUCTURES_PER_WINDOW]:
        work.restructure(steps=retitle(title), automatic=True)

    error = work.refused(steps=retitle("Beds"), automatic=True)

    assert error["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED"
    assert error["bound"] == "daily" and error["restructures"] == automatic_collection.MAX_RESTRUCTURES_PER_WINDOW
    assert work.restructure(steps=retitle("Beds"))["shape"]["origin"] == "user_choice"


def test_an_undo_and_a_field_addition_do_not_count_toward_the_daily_bound(agent_work):
    work = agent_work
    applied = [work.restructure(steps=retitle(title), automatic=True) for title in ["Plants", "Garden"]]
    work.restructure(undo=applied[-1]["shape"]["id"], automatic=True)
    work.restructure(steps=[{"step": "add_field", "field": "note", "type": "string"}], automatic=True)
    work.restructure(steps=[{"step": "add_field", "field": "more", "type": "string"}], automatic=True)

    # Two restructures counted, so a third still fits; the undo and both additions did not use the room.
    assert work.restructure(steps=retitle("Yard"), automatic=True)["shape"]["origin"] == "automatic"
    assert work.refused(steps=retitle("Beds"), automatic=True)["bound"] == "daily"


def test_an_automatic_undo_of_an_undo_counts_toward_the_daily_bound_and_a_plain_undo_does_not(agent_work):
    """Two sessions that undo each other's last change flip the shape back and forth; the bound must stop that."""
    work = agent_work
    work.restructure(steps=retitle("Plants"), automatic=True)
    second = work.restructure(steps=retitle("Garden"), automatic=True)
    undo = work.restructure(undo=second["shape"]["id"], automatic=True)
    third = work.restructure(steps=retitle("Yard"), automatic=True)

    flipped = work.refused(undo=undo["shape"]["id"], automatic=True)

    assert flipped["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED"
    assert flipped["bound"] == "daily" and flipped["restructures"] == automatic_collection.MAX_RESTRUCTURES_PER_WINDOW
    assert work.restructure(undo=third["shape"]["id"], automatic=True)["shape"]["origin"] == "automatic"


def test_a_restructure_older_than_a_day_leaves_room(agent_work, monkeypatch):
    work = agent_work
    for title in ["Plants", "Garden", "Yard"]:
        work.restructure(steps=retitle(title), automatic=True)
    monkeypatch.setattr(automatic_collection, "window_start", lambda: "9999-01-01T00:00:00Z")

    assert work.restructure(steps=retitle("Beds"), automatic=True)["shape"]["origin"] == "automatic"


def test_a_split_that_creates_a_collection_passes_the_creation_bounds(store):
    work = make_store_work(store)
    for index in range(1, automatic_collection.MAX_PER_WINDOW + 1):
        title = f"Ledger {index}"
        store.create_collection(
            manifest_path().replace("Work", title), records_manifest(title, index), why=WHY, scaffold=False, automatic=True
        )
    split = [{"step": "split_out", "where": {"field": "title", "op": "eq", "value": "b"}, "title": "Later"}]
    rows = work.rows()

    error = work.refused(steps=split, automatic=True)

    assert error["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED"
    assert error["bound"] == "daily" and error["creation"] is True
    assert work.rows() == rows
    assert work.restructure(steps=split)["shape"]["origin"] == "user_choice"


SERVED_SPLIT = [{"step": "split_out", "where": {"field": "title", "op": "eq", "value": "Canonical"}, "title": "Apart"}]


def served_collections(root) -> list[str]:
    from contextlib import closing

    from evermatter.collection_store import connection

    with closing(connection.open_reader(connection.store_path(root))) as reader:
        return sorted(cid for (cid,) in reader.execute("SELECT collection_id FROM collections"))


def test_a_served_automatic_split_may_be_the_last_automatic_creation_of_the_day(service):
    # The split's admitted create counts among the day's creations; the moves after it must not count it again.
    from test_collection_store_service import CID as SERVED
    from test_collection_store_service import call, titles

    root = service.root
    call(root, "record_memory", action="append", collection=SERVED, item={"title": "Kept"}, why=WHY)
    for index in range(1, automatic_collection.MAX_PER_WINDOW):
        title = f"Ledger {index}"
        call(root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", title),
             manifest_text=records_manifest(title, index).replace("strategy: markdown-items\n", "strategy: sqlite\n"),
             why=WHY, scaffold=False, automatic=True)

    applied = call(root, "record_memory", action="restructure", collection=SERVED, why=WHY, steps=SERVED_SPLIT,
                   automatic=True)

    (inverse,) = applied["shape"]["inverse"]
    assert applied["shape"]["origin"] == "automatic"
    assert (titles(root, SERVED), titles(root, inverse["target"])) == (["Kept"], ["Canonical"])


def test_a_served_automatic_split_that_a_bound_refuses_makes_no_collection(service):
    from test_collection_store_service import CID as SERVED
    from test_collection_store_service import call, titles

    root = service.root
    envelope.set_disposition("proactive_capture", "advisory")
    held = served_collections(root)

    with pytest.raises(OpError) as refused:
        call(root, "record_memory", action="restructure", collection=SERVED, why=WHY, steps=SERVED_SPLIT,
             automatic=True)

    assert refused.value.as_public_dict()["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED"
    assert (served_collections(root), titles(root, SERVED)) == (held, ["Canonical"])


def test_the_public_door_takes_automatic_on_a_records_restructure(build, vault):
    arguments = {"collection": LEDGER_COLLECTION_PATH, "why": WHY}

    async def scenario(client):
        await _call(client, "manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": LEDGER_COLLECTION_PATH, "manifest_text": LEDGER_MANIFEST_TEXT, "why": WHY}})
        return await _call(client, "manage_memory", {"operation": "records.restructure", "arguments": {
            **arguments, "steps": [{"step": "add_field", "field": "note", "type": "string"}], "automatic": True}})

    applied = _session(build(), scenario)

    assert applied["outcome"] == "committed" and applied["shape"]["origin"] == "automatic"


def test_a_planning_collection_restructures_automatically_inside_the_bounds_only(tmp_path):
    root = tmp_path / "planning-vault"
    (root / "Knowledge Base").mkdir(parents=True)
    (root / "Knowledge Base/log.md").write_text("# Existing log\n")
    initialize_vault_state_offline(root, source="automatic planning restructure fixture")
    collection = "Knowledge Base/Planning/Work/_collection.md"
    plan_memory(root, "create", manifest_path=collection, manifest_text=planning_manifest(), why=WHY)

    for steps in ([{"step": "add_field", "field": "note", "type": "string"}],
                  [{"step": "rename_field", "field": "note", "to": "remark"}]):
        applied = plan_memory(root, "restructure", collection=collection, why=WHY, steps=steps, automatic=True)
    envelope.set_disposition("proactive_capture", "advisory")
    with pytest.raises(OpError) as refused:
        plan_memory(
            root, "restructure", collection=collection, why=WHY, steps=[{"step": "retitle", "title": "Plan"}],
            automatic=True,
        )

    assert applied["shape"]["origin"] == "automatic"
    assert refused.value.as_public_dict()["code"] == "AUTOMATIC_RESTRUCTURE_REFUSED"
