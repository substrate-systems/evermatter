"""A Planning write that puts an item off gives the plan the field for it, so that the put-off holds in every plan.

A plan made from the shipped example named no such field, so a put-off had to move the item's own date. The agenda marks
an item from seven days before its date, so an item put off by a week was raised again at once.
"""

import datetime as dt

import pytest
from test_agenda import NOW
from test_agenda_follow_ups import reading
from test_automatic_collection import WHY
from test_automatic_collection import file_vault as file_vault  # noqa: F401 - the fixture, by name
from test_automatic_collection import (
    silent_capture as silent_capture,  # noqa: F401 - autouse: capture is silent
)
from test_collection_store_service import (
    RELEASE_PLAN,
    RELEASE_PLAN_ID,
    _busy_call,
    _store_thread_held_with_intake_on,
    _until,
    call,
)
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_plan_window_fields import PLAN, add, create_plan
from test_planning_mutation import _manifest as planning_manifest

from evermatter import (
    agenda,
    automatic_collection,
    planning,
    records,
    structured_collections,
    write_intake,
)
from evermatter.cli_ops import OpError
from evermatter.plan_memory import plan_memory

VOUCHER = "Use the climbing voucher from Ada, valid until 24 December 2026"
ADDED = {"owner": "owner", "deferred_until": "deferred_until", "deferral_note": "deferral_note"}


def before_the_field(extra: str = "", fields: str = "") -> str:
    """A plan as the example made it before it named a field for a put-off, in the store."""
    text = sqlite_text(manifest_text("planning").replace(CID, RELEASE_PLAN_ID).replace("title: Work", f"title: {RELEASE_PLAN}"))
    return text.replace("lifecycle: active\n", f"lifecycle: active\n{extra}", 1).replace(
        "    area: {type: string}\n", f"    area: {{type: string}}\n{fields}")


def of_the_example() -> str:
    example = structured_collections.manifest_authoring_contract(store=True)["examples"]["planning_work"]
    return example["manifest_text"].replace("title: Intended work", f"title: {RELEASE_PLAN}")


def served_plan(root, text: str) -> dict:
    """The one item, near its day, of a new plan in a served vault."""
    call(root, "plan_memory", action="create", manifest_path=manifest_path("planning").replace("Work", "Release"),
         manifest_text=text, why="plan the errands")
    call(root, "plan_memory", action="add", collection=RELEASE_PLAN, why="it ends",
         item={"title": VOUCHER, "window_end": "2026-12-11"})
    return row_of(root)


def row_of(root) -> dict:
    [row] = call(root, "plan_memory", action="query", collection=RELEASE_PLAN)["rows"]
    return row


def put_off(root, row: dict, **changes):
    return call(root, "plan_memory", action="update", collection=RELEASE_PLAN, item_id=row["id"], changes=changes,
                why="ask me again next Friday")


def marked_on(root) -> list[int]:
    """The days from 11 to 19 December on which the agenda marks the item."""
    return [NOW.day + days for days in range(9)
            if any(row.raised for row in reading(root, NOW + dt.timedelta(days=days)).rows)]


def declaration(vault):
    path = vault / PLAN
    return structured_collections.parse_manifest_bytes(vault, path, path.read_bytes()).follow_up


@pytest.mark.parametrize(("text", "added"), [(of_the_example, None), (before_the_field, list(ADDED))])
def test_an_item_put_off_is_not_raised_before_its_new_day_in_a_new_plan_and_in_an_old_one(service, text, added):
    """A move of the item's own date to the 18th leaves it within seven days of its day, so every chat still raised it."""
    root = service.root
    row = served_plan(root, text())
    assert marked_on(root) == [*range(11, 20)]

    reply = put_off(root, row, deferred_until="2026-12-18", deferral_note="ask me again next Friday")

    assert reply.get("added_fields") == added
    assert marked_on(root) == [18, 19]
    saved = row_of(root)
    assert (saved["window_end"], saved["deferred_until"]) == ("2026-12-11", "2026-12-18")


def test_a_plan_that_names_its_own_field_keeps_it_and_says_which_one_it_is(service):
    """A second field for the same thing would leave two days, and only one of them would hold the item back."""
    root = service.root
    row = served_plan(root, before_the_field("follow_up: {owner: who, deferred_until: later}\n",
                                             "    who: {type: string}\n    later: {type: date}\n"))

    with pytest.raises(OpError) as refused:
        put_off(root, row, deferred_until="2026-12-18")
    assert "in later" in refused.value.message and "deferred_until" not in row_of(root)
    with pytest.raises(OpError) as refused:
        call(root, "plan_memory", action="add", collection=RELEASE_PLAN, why="it ends",
             item={"title": "Return the drill", "deferred_until": "2026-12-18"})
    assert "in later" in refused.value.message

    assert "added_fields" not in put_off(root, row_of(root), later="2026-12-18")
    assert marked_on(root) == [18, 19]


def test_a_day_in_a_field_that_the_plan_does_not_read_is_saved_and_the_reply_says_so(service):
    """The plan may use `deferred_until` for something else, so the write stands; silence would promise a put-off."""
    root = service.root
    row = served_plan(root, before_the_field(
        "follow_up: {owner: who, deferred_until: later}\n",
        "    who: {type: string}\n    later: {type: date}\n    deferred_until: {type: date}\n"))

    reply = put_off(root, row, deferred_until="2026-12-18")

    assert "The item is not put off yet: this plan keeps that day in later" in reply["user_summary"]
    assert row_of(root)["deferred_until"] == "2026-12-18" and marked_on(root) == [*range(11, 20)]
    for changes in ({"later": "2026-12-18", "deferred_until": "2026-12-19"}, {"deferred_until": None}):
        assert "not put off" not in put_off(root, row_of(root), **changes)["user_summary"]


def test_a_put_off_that_a_busy_store_queues_gives_the_plan_its_field_when_it_is_saved(service, monkeypatch):
    """The item is edited after the plan gains the field, also when both wait behind another save."""
    root = service.root
    row = served_plan(root, before_the_field())
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            queued = _busy_call(root, "plan_memory", "principal:session-a", action="update", collection=RELEASE_PLAN,
                                item_id=row["id"], changes={"deferred_until": "2026-12-18"}, why="ask me again next Friday")
            assert queued["state"] == "queued"
        ref = queued["queued_write"]["ref"]
        _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] == "applied")
    finally:
        write_intake.stop(root)
    assert row_of(root)["deferred_until"] == "2026-12-18"
    assert marked_on(root) == [18, 19]


def test_a_busy_store_refuses_a_put_off_that_the_plan_cannot_take_as_the_direct_call_does(service, monkeypatch):
    root = service.root
    row = served_plan(root, before_the_field("", "    owner: {type: link}\n"))
    day = {"deferred_until": "2026-12-18"}
    puts = [dict(action="update", collection=RELEASE_PLAN, why=WHY, item_id=row["id"], changes=day),
            dict(action="add", collection=RELEASE_PLAN, why=WHY, item={"title": "Return the drill", **day})]

    def refusals(save):
        found = []
        for put in puts:
            with pytest.raises(OpError) as refused:
                save(put)
            found.append((refused.value.code, refused.value.message))
        return found

    direct = refusals(lambda put: call(root, "plan_memory", **put))
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            queued = _busy_call(root, "plan_memory", "principal:session-a", action="add", collection=RELEASE_PLAN, why=WHY,
                                item={"title": "Another"})
            assert queued["state"] == "queued"
            assert refusals(lambda put: _busy_call(root, "plan_memory", "principal:session-b", **put)) == direct
    finally:
        write_intake.stop(root)


def test_a_plan_that_holds_the_field_but_does_not_name_it_gains_the_declaration(service):
    """The day was stored in a field that nothing reads, so the item came up all the same."""
    root = service.root
    row = served_plan(root, before_the_field("", "    deferred_until: {type: date}\n"))

    reply = put_off(root, row, deferred_until="2026-12-18")
    assert reply["added_fields"] == ["owner", "deferral_note"]
    assert "This plan now has a field for the day that you put an item off to" in reply["user_summary"]

    assert row_of(root)["deferred_until"] == "2026-12-18"
    _until(lambda: marked_on(root) == [18, 19])  # The dates are indexed again, since rows already hold the field.


@pytest.mark.parametrize(("changes", "warned"), [
    ({"deferred_until": "2026-12-18"}, True),
    ({"deferred_until": "2026-12-11"}, False),
    ({"deferred_until": "2026-12-18", "window_end": "2026-12-24"}, False),
])
def test_a_put_off_past_the_last_day_names_that_day(service, monkeypatch, changes, warned):
    """The item ends on the 11th; a person who says "next Friday" may not have that in mind."""
    root = service.root
    monkeypatch.setattr(agenda, "_now", lambda: NOW)
    row = served_plan(root, of_the_example())

    summary = put_off(root, row, **changes)["user_summary"]

    assert ("2026-12-18 is after its last day, 2026-12-11, so nothing reminds you before it ends" in summary) is warned


def test_a_new_item_put_off_past_its_last_day_names_that_day(file_vault, monkeypatch):
    monkeypatch.setattr(agenda, "_now", lambda: NOW)
    create_plan(file_vault)
    reply = call(file_vault, "plan_memory", action="add", collection=PLAN, why=WHY, item={
        "title": "Use the voucher", "window_end": "2026-12-11", "deferred_until": "2026-12-18"})
    assert "after its last day, 2026-12-11" in reply["user_summary"]


def test_a_put_off_in_the_plans_own_field_names_the_last_day(service, monkeypatch):
    """Defect: the reply judged `deferred_until`, which this plan does not read, and said nothing about `later`."""
    monkeypatch.setattr(agenda, "_now", lambda: NOW)
    root = service.root
    row = served_plan(root, before_the_field(
        "follow_up: {owner: who, deferred_until: later}\n",
        "    who: {type: string}\n    later: {type: date}\n    deferred_until: {type: date}\n"))

    both = put_off(root, row, later="2026-12-10", deferred_until="2026-12-18")["user_summary"]
    late = put_off(root, row_of(root), later="2026-12-18")["user_summary"]

    assert "nothing reminds you" not in both
    assert "2026-12-18 is after its last day, 2026-12-11, so nothing reminds you before it ends" in late


def test_a_write_that_only_names_the_fields_in_follow_up_says_so(service):
    """Every field is there, so the write adds none, and the plan still changes."""
    root = service.root
    row = served_plan(root, before_the_field(
        "", "    owner: {type: string}\n    deferred_until: {type: date}\n    deferral_note: {type: string}\n"))

    reply = put_off(root, row, deferred_until="2026-12-18")

    assert "added_fields" not in reply
    assert "This plan now has a field for the day that you put an item off to" in reply["user_summary"]
    assert "This plan now has" not in put_off(root, row_of(root), deferred_until="2026-12-19")["user_summary"]


def test_the_owner_answer_that_a_plan_already_gives_stays_as_it_is(file_vault):
    """Only the person says whose items a plan holds, so a put-off adds nothing to that answer and takes nothing away."""
    create_plan(file_vault, planning_manifest().replace(
        "lifecycle: active\n", "lifecycle: active\nfollow_up:\n  vault_owner_default: true\n", 1))

    assert add(file_vault, deferred_until="2026-12-18")["added_fields"] == ["deferred_until", "deferral_note"]

    found = declaration(file_vault)
    assert (found.owner, found.vault_owner_default, found.deferred_until) == (None, True, "deferred_until")


def test_a_put_off_names_no_owner_and_the_reply_tells_the_person_of_the_field(file_vault):
    create_plan(file_vault)

    reply = call(file_vault, "plan_memory", action="add", collection=PLAN, why=WHY,
                 item={"title": "Repaint the fence", "deferred_until": "2026-12-18"})

    assert "This plan now has a field for the day that you put an item off to" in reply["user_summary"]
    found = declaration(file_vault)
    assert (found.owner, found.vault_owner, found.vault_owner_default) == ("owner", None, False)
    [row] = plan_memory(file_vault, "query", collection=PLAN)["rows"]
    assert row.get("owner") is None


@pytest.mark.parametrize("wrong", [{"deferred_until": "next Friday"},
                                   {"deferred_until": "2026-12-18", "status": "no-such-status"},
                                   {"deferred_until": "2026-12-18", "colour": "red"},
                                   {"deferral_note": "no day named"}])
def test_a_put_off_that_is_refused_leaves_the_plan_as_it_was(file_vault, wrong):
    create_plan(file_vault)
    before = (file_vault / PLAN).read_bytes()
    events = records.agent_audit_history(file_vault, PLAN)["events"]

    with pytest.raises(OpError):
        add(file_vault, **wrong)

    assert (file_vault / PLAN).read_bytes() == before
    assert records.agent_audit_history(file_vault, PLAN)["events"] == events


def test_a_plan_whose_own_field_stands_in_the_way_is_refused_with_what_to_change(service):
    """The plan's `owner` links a page, which no `follow_up` takes. The bare refusal named neither the field nor a way out."""
    root = service.root
    row = served_plan(root, before_the_field("", "    owner: {type: link}\n"))

    with pytest.raises(OpError) as refused:
        put_off(root, row, deferred_until="2026-12-18")

    assert "follow_up" in refused.value.message and "revise the plan" in refused.value.message


def test_the_remedy_of_a_refusal_that_cannot_add_the_field_is_a_valid_revision(file_vault):
    """A curation step cannot add a field to a plan, so its refusal must say exactly what the plan needs."""
    create_plan(file_vault)

    with pytest.raises(structured_collections.CollectionError) as refused:
        planning.prepare(file_vault, "add", {"collection": PLAN, "why": WHY, "expected_container_hash": None,
                                             "item": {"title": "Repaint the fence", "deferred_until": "2026-12-18"}})

    assert "edit_plan_item" in refused.value.reason and declaration(file_vault) is None
    assert ("add owner as a string field and deferred_until as a date field and deferral_note as a string field and "
            "follow_up: {owner: owner, deferred_until: deferred_until, deferral_note: deferral_note}"
            ) in refused.value.reason


def test_the_declaration_is_added_without_moving_other_content():
    text = planning_manifest().replace("lifecycle: active\n", "lifecycle: active  # mine\nfollow_up:\n  owner: area\n", 1)

    revised = automatic_collection.with_roles(text, "follow_up", {"deferred_until": "deferred_until"})

    assert revised == text.replace("follow_up:\n  owner: area\n",
                                   "follow_up: {owner: area, deferred_until: deferred_until}\n")


@pytest.mark.parametrize(("before", "after"), [
    ("follow_up:\n  # who acts\n  owner: area  # one of us\n  # the end\n",
     "follow_up:\n  # who acts\n  owner: area  # one of us\n  deferred_until: deferred_until\n  # the end\n"),
    ("follow_up:  # who acts\n  owner: area\n",
     "follow_up:  # who acts\n  owner: area\n  deferred_until: deferred_until\n"),
    ("follow_up:  # who acts\n  {owner: area}\n",
     "follow_up: {owner: area, deferred_until: deferred_until} # who acts\n"),
])
def test_the_declaration_keeps_the_persons_comments(before, after):
    """Defect: the comments went with the old value, or kept the value below its key, where the read engine misses it."""
    text = planning_manifest().replace("lifecycle: active\n", f"lifecycle: active\n{before}", 1)

    revised = automatic_collection.with_roles(text, "follow_up", {"deferred_until": "deferred_until"})

    assert revised == text.replace(before, after)
