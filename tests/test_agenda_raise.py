"""The dated plan rows that recall marks for the agent to raise unasked, and the rule that rides with them."""

import datetime as dt
import json

import pytest
from test_agenda import (  # noqa: F401 - `vault` is a fixture
    AGREED,
    CID,
    NOW,
    dated_plan,
    drawn,
    follow_work,
    item,
    plan,
    recall,
    titles,
    vault,
    visit,
)

from evermatter import agenda, time_zone_setting

VOUCHER = "Use the climbing voucher from Ada, valid until 30 December 2026"


def raised(block) -> list[str]:
    return [row["title"] for part in agenda.PARTS for row in block.get(part, ()) if row.get("raise")]


def test_a_voucher_near_its_day_is_marked_and_kept_behind_twelve_old_tasks(vault):  # noqa: F811
    """Marks ranked over the first twelve rows never reach a thing in its warning week behind a dozen old tasks."""
    root, writer = vault
    for number in range(1, 13):
        plan(writer, number, f"Old task {number}", window_end="2026-11-20")
    plan(writer, 13, VOUCHER, window_end="2026-12-16")

    for max_chars in (40000, 6000, 3000):
        block = agenda.prepare(root, max_chars)

        assert titles(block, "next_days") == [VOUCHER], max_chars
        assert VOUCHER in raised(block) and len(raised(block)) <= agenda.RAISED_ROWS, max_chars
        assert block["raise_rule"] == agenda.RAISE_RULE
        assert block["counts"]["overdue"] == 12 and block["cut"]["rows"] == 13 - sum(
            len(block.get(part, ())) for part in agenda.PARTS)


def test_two_marks_go_to_the_nearest_days_past_or_ahead_and_the_one_ahead_wins_a_tie(vault):  # noqa: F811
    root, writer = vault
    plan(writer, 1, "Four days ago", window_end="2026-12-07")
    plan(writer, 2, "Two days ago", window_end="2026-12-09")
    plan(writer, 3, "Three days ago", deadline="2026-12-08")
    plan(writer, 4, "In two days", deadline="2026-12-13")
    plan(writer, 5, "Tomorrow", window_end="2026-12-12")
    marked = raised(agenda.prepare(root, 40000))
    assert len(marked) == 3 and {"Tomorrow", "In two days"} < set(marked)


def test_the_third_mark_is_drawn_each_day_of_the_coming_items_so_daily_and_old_tasks_do_not_silence_a_voucher(
        vault):  # noqa: F811
    """With every mark on the nearest days, a plan with a task on each day marked a voucher in its last days alone. A draw
    that also takes the old tasks gives it one chance in as many as there are."""
    from test_agenda_follow_ups import reading

    root, writer = vault
    ids = {title: item(writer, CID, number, title, window_end=day) for number, (title, day) in enumerate((
        (VOUCHER, "2026-12-18"), *((f"Task of the {day}th", f"2026-12-{day}") for day in range(12, 18)),
        *((f"Old task {day}", f"2026-10-{day}") for day in range(20, 24))), 1)}

    drew_the_voucher = 0
    for day in range(11, 19):
        read = reading(root, NOW + dt.timedelta(days=day - 11))
        assert len(read.rows) == len(ids)
        away = {row.title: read.day.near(f"{row.ends}T00:00:00+00:00") for row in read.rows}
        nearest = sorted(ids, key=lambda title, away=away: (away[title], ids[title]))[:agenda.RAISED_NEAREST]
        rest = {title: row_id for title, row_id in ids.items() if title not in nearest}
        rest = {title: row_id for title, row_id in rest.items() if away[title] % 2 == 0} or rest
        [draw, *_] = drawn(f"2026-12-{day}", rest)
        assert {row.title for row in read.rows if row.raised} == {*nearest, draw}, day
        assert VOUCHER in nearest or day < 17
        drew_the_voucher += draw == VOUCHER
    assert drew_the_voucher


def test_only_a_plan_row_whose_end_or_due_day_is_near_is_marked(vault):  # noqa: F811
    """A mark on a running window or a booked visit would have the agent warn of something that is not ending."""
    root, writer = vault
    plan(writer, 1, "Paint the fence", window_start="2026-12-10", window_end="2027-03-01")
    plan(writer, 2, "Call the plumber", window_start="2026-12-14")
    plan(writer, 3, "Ask for the refund", status="waiting", window_end="2027-01-20")
    visit(writer, 4, "Dentist", "2026-12-12T10:00:00Z", finishes="2026-12-12")
    block = agenda.prepare(root, 40000)
    assert raised(block) == [] and "raise_rule" not in block
    assert titles(block, "waiting") == ["Ask for the refund"] and "Dentist" in titles(block, "next_days")

    plan(writer, 5, "Await the extension", status="waiting", window_end="2026-12-09")
    plan(writer, 6, "Return the form", status="completed", window_end="2026-12-11")
    assert raised(agenda.prepare(root, 40000)) == ["Await the extension"]


def test_a_deferral_holds_the_mark_back_until_its_day_and_never_hides_the_row(vault):  # noqa: F811
    root, writer = vault
    follow_work(writer)
    item(writer, CID, 1, VOUCHER, window_end="2026-12-16", snooze_until="2026-12-13")
    item(writer, CID, 2, "Return the drill", window_end="2026-12-17", snooze_until="2026-12-11")
    block = agenda.prepare(root, 40000)
    assert titles(block, "next_days") == [VOUCHER, "Return the drill"]
    assert raised(block) == ["Return the drill"]


def test_an_instant_counts_by_the_owners_day_and_dates_of_both_kinds_rank_together(vault, monkeypatch):  # noqa: F811
    monkeypatch.setattr(agenda, "RAISED_ROWS", agenda.RAISED_NEAREST)  # the nearest ones alone, without the draw
    root, writer = vault
    time_zone_setting.set_zone(root, "Europe/Athens")
    text = dated_plan().replace("deadline: {type: date}", "deadline: {type: datetime}")
    writer.revise_collection(CID, manifest_text=text, why="due at a time",
                             **writer.inspect_collection(CID)["lifecycle_guards"])
    # 23:30 UTC on the 12th is the 13th in Athens, so it is a day further than the end on the 12th.
    plan(writer, 1, "At night", deadline="2026-12-12T23:30:00Z")
    plan(writer, 2, "By day", window_end="2026-12-12")
    plan(writer, 3, "Yesterday", window_end="2026-12-10")
    plan(writer, 4, "Three days ago", window_end="2026-12-08")
    assert sorted(raised(agenda.prepare(root, 40000))) == ["By day", "Yesterday"]


def test_two_marked_items_leave_three_agreed_ones_their_room_at_the_default_size(vault):  # noqa: F811
    """A rule paid out of the agreed items' room left one of them, or none, in every reply that marked something."""
    from evermatter._hooks import evermatter_retrieve_nudge as hook

    root, writer = vault
    follow_work(writer)
    agreed = [f"Agreed errand {number}" for number in range(1, 4)]
    for number, title in enumerate(agreed, 1):
        item(writer, CID, number, title, who="me", **AGREED)
    for marked, title in enumerate((None, VOUCHER, "Return the drill", "Renew the pass")):
        if title:
            plan(writer, 3 + marked, title, window_end=f"2026-12-{13 + marked}")
        packet = recall(root, turn="How do I make a lentil soup?", max_chars=6000)
        assert packet["budget"]["used_chars"] <= 6000
        block = packet["agenda"]
        assert len(raised(block)) == marked and ("raise_rule" in block) == bool(marked)
        assert sorted(titles(block[agenda.AGREED_UNDATED], "rows")) == agreed
        shown = hook._agenda_in_room({"agenda": block}, 6000, 6000)
        assert all(title in shown for title in agreed) and shown.count("raise)") == marked
        assert (agenda.RAISE_RULE in shown) == bool(marked) and agenda.MOVE in shown


def test_the_marks_and_the_rule_cost_no_row_and_leave_with_the_last_marked_one(vault):  # noqa: F811
    from test_agenda_follow_ups import reading

    root, writer = vault
    follow_work(writer)
    for number in range(1, 12):
        plan(writer, number, f"Old task {number}", window_end="2026-11-20")
    plan(writer, 12, VOUCHER, window_end="2026-12-16")
    for number in range(13, 16):
        item(writer, CID, number, f"Agreed errand {number}", who="me", **AGREED)
    read = reading(root)
    unmarked = reading(root)
    for row in unmarked.rows:
        row.raised = False

    for cap in range(4000, 0, -25):
        block, plain = agenda.block_for(read, cap), agenda.block_for(unmarked, cap)
        shown, before = (sum(len(one.get(part, ())) for part in agenda.PARTS) for one in (block, plain))
        assert shown == before or abs(shown - before) == 1, cap  # another row stays, with a title of its own length
        assert ("raise_rule" in block) == bool(raised(block)), cap
        # A row without a mark never stands while a marked one is cut.
        assert len(raised(block)) == min(shown, agenda.RAISED_ROWS), cap
        found = block[agenda.AGREED_UNDATED]
        assert found.get("more", 0) == 3 - len(found.get("rows", ())), cap
        if [row["id"] for row in block.get("next_days", ())] == [row["id"] for row in plain.get("next_days", ())]:
            assert found == plain[agenda.AGREED_UNDATED], cap  # the part keeps the room that it has without a mark


def test_a_reply_with_marked_items_stays_within_its_own_limit(vault):  # noqa: F811
    root, writer = vault
    follow_work(writer)
    for number in range(1, 8):
        plan(writer, number, f"Errand {number}", window_end="2026-12-13")
    for number in range(8, 11):
        item(writer, CID, number, f"Agreed errand {number}", who="me", **AGREED)
    for max_chars in (500, 700, 1000, 1200, 1500, 2000, 2500, 3000, 4000, 6000):
        packet = recall(root, turn="How do I make a lentil soup?", max_chars=max_chars)
        assert packet["budget"]["used_chars"] <= max_chars, (max_chars, packet["budget"])


def test_a_reply_down_to_its_counts_drops_the_marks_and_the_rule(vault):  # noqa: F811
    from evermatter import recall_fit

    root, writer = vault
    plan(writer, 1, VOUCHER, window_end="2026-12-16")
    short = recall_fit.fit({"user_summary": "Found.", "agenda": agenda.prepare(root, 6000)}, {}, 1).packet["agenda"]
    assert short["counts"]["next_days"] == 1 and short["cut"] == {"rows": 1}
    assert "raise" not in json.dumps(short)


@pytest.mark.parametrize("phrase", ["once per conversation", "asks about something else", "crisis turn", "autonomous",
                                    "deferred_until", "leave the item's date", "write nothing"])
def test_the_rule_holds_each_of_its_parts(phrase):
    assert phrase in agenda.RAISE_RULE


def test_the_hook_shows_the_marks_with_their_rule_and_cuts_the_marked_lines_last():
    """The hook is a hook client's only view: a marked line cut before an old task, or a rule beside no marked line,
    would hide the thing that ends or order the agent to name items it cannot see."""
    from evermatter._hooks import evermatter_retrieve_nudge as hook

    old = [{"title": f"Old task {number}", "in": "Work", "ends": "2026-11-20", "id": f"r{number}"} for number in range(6)]
    follow_ups = [{"title": f"Agreed errand {number}", "id": f"a{number}"} for number in range(3)]
    block = {"counts": {"overdue": 6, "next_days": 1, agenda.AGREED_UNDATED: 3}, "raise_rule": agenda.RAISE_RULE,
             "overdue": old, "next_days": [{"title": VOUCHER, "ends": "2026-12-16", "id": "v", "raise": True}],
             agenda.AGREED_UNDATED: {"rows": follow_ups, "move": agenda.MOVE}}

    lines = hook._format_agenda_block(block, 100000).splitlines()
    assert VOUCHER in lines[1] and "raise)" in lines[1]
    assert lines[2] == f"- agenda raise rule: {agenda.RAISE_RULE}" and not any("raise)" in line for line in lines[3:])

    for extra, marks in ((0, 0), (600, 0), (1050, 0), (1050, 300), (1050, 1500)):
        for cap in range(2600, 0, -20):
            text = hook._format_agenda_block(block, cap, extra, marks)
            assert len(text) <= cap + extra + marks
            assert "Old task" not in text or VOUCHER in text, (cap, text)
            assert agenda.RAISE_RULE not in text or VOUCHER in text, (cap, text)
            assert (agenda.MOVE in text) == ("Agreed errand" in text), (cap, text)
    # At the hook's default ceiling the rule and the voucher show on the busiest day.
    shown = hook._agenda_in_room({"agenda": block}, 6000, 6000)
    assert agenda.RAISE_RULE in shown and VOUCHER in shown

    for client in range(400, 4000, 50):
        text = hook._format_session_context({"map": {"items": [], "generation": "g1"}, "agenda": block}, 6000, "",
                                            client_max_chars=client)[0]
        assert agenda.RAISE_RULE not in text or VOUCHER in text, (client, text)
