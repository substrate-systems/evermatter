"""A plan item that ends keeps two days, each in the field that its plan reads, and the reply names both.

An agent sends `window_end`, the day to act by, and `last_day`. A plan may use other fields for these days, or have no
place for one of them. A day in a field that the plan does not read warns of nothing, and nobody hears that.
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
    _busy_call,
    _store_thread_held_with_intake_on,
    _until,
    call,
)
from test_collection_store_service import service as service  # noqa: F401 - the fixture, by name
from test_plan_put_off import before_the_field, of_the_example, put_off, row_of, served_plan
from test_plan_window_fields import PLAN, create_plan
from test_planning_mutation import _manifest as planning_manifest

from evermatter import (
    agenda,
    planning,
    records,
    structured_collections,
    time_zone_setting,
    write_intake,
)
from evermatter.cli_ops import OpError
from evermatter.plan_memory import plan_memory

VOUCHER = "Use the climbing voucher from Ada, valid until 30 December 2026"
BOOK, LAST = "2026-12-16", "2026-12-30"


@pytest.fixture(autouse=True)
def _on_the_day(monkeypatch):
    monkeypatch.setattr(agenda, "_now", lambda: NOW)


def own(dated: str = "", **fields: str) -> str:
    """A plan that declares these fields of its own, and this `dated`."""
    text = planning_manifest().replace("    area:\n      type: string\n", "    area:\n      type: string\n" + "".join(
        f"    {name}:\n      type: {kind}\n" for name, kind in fields.items()))
    return text.replace("lifecycle: active\n", f"lifecycle: active\ndated: {{{dated}}}\n" if dated else
                        "lifecycle: active\n", 1)


def add(vault, **item):
    """The reply and the stored item of one add."""
    reply = call(vault, "plan_memory", action="add", collection=PLAN, item={"title": VOUCHER, **item}, why=WHY)
    return reply["user_summary"], stored(vault)


def edit(vault, **changes):
    [row] = plan_memory(vault, "query", collection=PLAN)["rows"]
    reply = call(vault, "plan_memory", action="update", collection=PLAN, item_id=row["id"], changes=changes, why=WHY)
    return reply["user_summary"], stored(vault)


def stored(vault) -> dict:
    [row] = plan_memory(vault, "query", collection=PLAN)["rows"]
    return row


def manifest(vault):
    path = vault / PLAN
    return structured_collections.parse_manifest_bytes(vault, path, path.read_bytes())


def refused(vault, **item) -> str:
    before = (vault / PLAN).read_bytes()
    with pytest.raises(OpError) as error:
        plan_memory(vault, "add", collection=PLAN, item={"title": VOUCHER, **item}, why=WHY)
    assert (vault / PLAN).read_bytes() == before and not plan_memory(vault, "query", collection=PLAN)["rows"]
    return error.value.message


def test_a_plan_from_before_gains_the_field_for_the_last_day_and_the_reply_names_both_days(file_vault):  # noqa: F811
    create_plan(file_vault)

    summary, row = add(file_vault, window_end=BOOK, last_day=LAST)

    assert (row["window_end"], row["last_day"]) == (BOOK, LAST)
    assert manifest(file_vault).dated == structured_collections.DatedDeclaration(due="last_day")
    assert "This plan now has start and end date fields and a field for the last day of a thing that ends" in summary
    assert f"The day to act by is now {BOOK}, and the last day is {LAST}" in summary
    operations = [event["operation"] for event in records.agent_audit_history(file_vault, PLAN)["events"]]
    assert operations.count("plan_revise") == 1


@pytest.mark.parametrize("text", [before_the_field, of_the_example])
def test_the_agenda_reads_both_days_at_once_in_a_plan_from_before_and_in_a_new_one(service, text):  # noqa: F811
    """A new field that set the dates to warming would hide the plan's every date until it was indexed again."""
    row = served_plan(service.root, text())
    reply = put_off(service.root, row, window_end=BOOK, last_day=LAST)
    assert ("This plan now has" in reply["user_summary"]) is (text is before_the_field)

    [found] = reading(service.root, NOW).rows

    assert (found.ending, found.due, found.ends) == (True, BOOK, LAST)
    assert [item["title"] for item in agenda.prepare(service.root, 40000)["next_days"] if item["due"] == BOOK]


def test_a_last_day_kept_as_text_is_saved_and_the_reply_says_that_it_warns_of_nothing(file_vault):  # noqa: F811
    create_plan(file_vault, own(last_day="string"))
    summary, row = add(file_vault, last_day="the end of December")
    assert row["last_day"] == "the end of December" and manifest(file_vault).dated is None
    assert "last_day is no date field, so that day gives no warning" in summary


def test_a_plan_with_its_own_due_field_gets_the_last_day_there(file_vault):  # noqa: F811
    create_plan(file_vault, own("due: deadline", deadline="date"))

    summary, row = add(file_vault, window_end=BOOK, last_day=LAST)

    assert (row["window_end"], row["deadline"]) == (BOOK, LAST) and "last_day" not in row
    assert "last_day" not in manifest(file_vault).schema.fields
    assert "This plan keeps the last day in deadline" in summary

    later, row = edit(file_vault, last_day="2027-02-28")
    assert row["deadline"] == "2027-02-28" and f"act by is now {BOOK}, and the last day is 2027-02-28" in later


def test_a_last_day_never_overwrites_the_only_day_to_act_by(file_vault):  # noqa: F811
    """An item from before holds the day to book in the due field; a last day there would lose it."""
    create_plan(file_vault, own("due: deadline", deadline="date"))
    add(file_vault, deadline=BOOK)

    with pytest.raises(OpError) as error:
        edit(file_vault, last_day=LAST)

    assert stored(file_vault)["deadline"] == BOOK
    assert "day to act by as window_end and the last day, 2026-12-30, as deadline" in error.value.message
    summary, row = edit(file_vault, window_end=BOOK, deadline=LAST)
    assert (row["window_end"], row["deadline"]) == (BOOK, LAST)
    assert f"The day to act by is now {BOOK}, and the last day is {LAST}" in summary


def test_a_plan_that_uses_last_day_for_something_else_keeps_it_as_it_is(file_vault):  # noqa: F811
    create_plan(file_vault, own("due: deadline", deadline="date", last_day="date"))
    summary, row = add(file_vault, last_day="2026-12-20", window_end=BOOK)
    assert row["last_day"] == "2026-12-20" and row.get("deadline") is None and "keeps" not in summary


def test_an_older_item_that_gets_a_day_to_act_by_shows_that_it_is_also_the_last_day(file_vault):  # noqa: F811
    """The due day of an item from before is its day to act by, so the agent has to see that it now reads as the end."""
    create_plan(file_vault, own("due: deadline", deadline="date"))
    add(file_vault, deadline=BOOK)
    assert f"{BOOK} is now the day to act by and the last day" in edit(file_vault, window_end=BOOK)[0]


def test_both_days_go_to_the_end_and_the_due_day_that_the_plan_names(file_vault):  # noqa: F811
    create_plan(file_vault, own("starts: begins, ends: finishes, due: deadline",
                                begins="date", finishes="date", deadline="date"))

    summary, row = add(file_vault, window_end=BOOK, deadline=LAST)

    assert (row["finishes"], row["deadline"]) == (BOOK, LAST) and "window_end" not in manifest(file_vault).schema.fields
    assert "This plan keeps the day to act by in finishes" in summary


@pytest.mark.parametrize(("dated", "fields", "needs"), [
    ("starts: begins, due: deadline", {"begins": "date", "deadline": "date"}, "as dated.ends"),
    ("due: window_end", {"window_start": "date", "window_end": "date"}, "as dated.due"),
    ("starts: begins, ends: deadline, due: deadline", {"begins": "date", "deadline": "date"}, "as dated.due"),
])
def test_a_plan_without_a_place_for_both_days_refuses_them_and_says_what_to_add(  # noqa: F811
        file_vault, dated, fields, needs):
    create_plan(file_vault, own(dated, **fields))

    reason = refused(file_vault, window_end=BOOK, last_day=LAST)

    assert all(part in reason for part in (BOOK, LAST, needs))
    summary, row = add(file_vault, window_end=BOOK)
    assert row["window_end"] == BOOK
    assert (f"{BOOK} gives no warning" in summary) is ("due: window_end" not in dated)


def test_days_in_the_wrong_order_are_saved_and_named(file_vault):  # noqa: F811
    """A person may finish after a deadline, so the order refuses nothing; an agent that moved one day alone sees it."""
    create_plan(file_vault)
    add(file_vault, window_end=BOOK, last_day=LAST)

    summary, row = edit(file_vault, window_end="2027-01-17")

    assert row["window_end"] == "2027-01-17" and f"act by, 2027-01-17, is after the last day, {LAST}" in summary
    assert "day to act by" not in edit(file_vault, priority="high")[0]


def test_a_date_in_a_field_with_a_time_is_the_owners_day(file_vault):  # noqa: F811
    """Midnight in UTC is the day before for an owner west of it, who would hear of the last day a day early."""
    time_zone_setting.set_zone(file_vault, "America/New_York")
    create_plan(file_vault, own("due: deadline", deadline="datetime"))

    summary, row = add(file_vault, window_end=BOOK, last_day=LAST)

    assert row["deadline"] == "2026-12-30T00:00:00-05:00" and f"the last day is {LAST}" in summary


@pytest.mark.parametrize(("until", "said"), [
    ("2026-12-20", "2026-12-20 is after 2026-12-16, the day to act by, and nothing reminds you before it; the item ends on "
                   "2026-12-30"),
    ("2027-01-05", "after 2026-12-16, the day to act by, and after its last day, 2026-12-30"),
    ("2026-12-16", None),
])
def test_a_put_off_names_each_day_still_ahead_that_it_passes(file_vault, monkeypatch, until, said):  # noqa: F811
    create_plan(file_vault)
    add(file_vault, window_end=BOOK, last_day=LAST)
    summary = edit(file_vault, deferred_until=until)[0]
    assert said in summary if said else "reminds" not in summary

    monkeypatch.setattr(agenda, "_now", lambda: dt.datetime(2026, 12, 18, 9, tzinfo=dt.UTC))
    assert "reminds" not in edit(file_vault, deferred_until="2026-12-21")[0]


def test_a_curation_step_names_the_field_that_the_plan_reads(file_vault):  # noqa: F811
    """A sealed step is written as it stands, so a day there would stay in a field that warns of nothing."""
    create_plan(file_vault, own("due: deadline", deadline="date", window_start="date", window_end="date"))
    with pytest.raises(structured_collections.CollectionError) as error:
        planning.prepare(file_vault, "add", {"collection": PLAN, "why": WHY, "expected_container_hash": None, "item": {
            "title": VOUCHER, "window_end": BOOK, "last_day": LAST}})
    assert "keeps the last day in deadline" in error.value.reason


def test_a_busy_store_refuses_a_last_day_without_a_place_as_the_direct_call_does(service, monkeypatch):  # noqa: F811
    """A queued save would be refused only at its replay, when the person is gone."""
    root = service.root
    row = served_plan(root, before_the_field("dated: {due: deadline}\n", "    deadline: {type: date}\n"))
    put_off(root, row, window_end=None, deadline=BOOK)
    puts = [dict(action="update", collection=RELEASE_PLAN, why=WHY, item_id=row_of(root)["id"], changes={"last_day": LAST}),
            dict(action="add", collection=RELEASE_PLAN, why=WHY, item={"title": "Another voucher", "last_day": LAST})]

    def refusals(save):
        found = []
        for put in puts:
            with pytest.raises(OpError) as error:
                save(put)
            found.append((error.value.code, error.value.message))
        return found

    direct = refusals(lambda put: call(root, "plan_memory", **put))
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            assert refusals(lambda put: _busy_call(root, "plan_memory", "principal:session-b", **put)) == direct
            both = _busy_call(root, "plan_memory", "principal:session-a", **{
                **puts[0], "changes": {"last_day": LAST, "window_end": BOOK}})
            assert both["state"] == "queued"
        _until(lambda: write_intake.read(root, ref=both["queued_write"]["ref"])["queued_write"]["state"] == "applied")
    finally:
        write_intake.stop(root)
    assert (row_of(root)["window_end"], row_of(root)["deadline"]) == (BOOK, LAST)
