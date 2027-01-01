"""An item that ends holds a day to act by and a last day; recall marks it first, and names it when a cut takes its row."""

import datetime as dt
import json

import pytest
from test_agenda import (  # noqa: F401 - `vault` is a fixture
    NOW,
    drawn,
    plan,
    recall,
    titles,
    vault,
)
from test_agenda_follow_ups import reading
from test_agenda_raise import raised

from evermatter import agenda, recall_fit
from evermatter._hooks import evermatter_retrieve_nudge as hook

VOUCHER = "Use the climbing voucher from Ada, valid until 30 December 2026"


def busy(writer, per_day: int, first: int = 1, last: int = 31) -> None:
    """Tasks due on each day of the month, one date each."""
    for day in range(first, last + 1):
        for number in range(per_day):
            plan(writer, 100 + day * 10 + number, f"Task {number} of the {day}th", deadline=f"2026-12-{day:02d}")


def marked_on(root, day: int) -> set[str]:
    return {row.title for row in reading(root, NOW + dt.timedelta(days=day - NOW.day)).rows if row.raised}


def test_a_voucher_is_marked_on_each_day_before_its_day_to_act_by_and_before_its_last_day(vault):  # noqa: F811
    """The draw of today gave it one chance in as many as there are coming tasks, until two days before its day."""
    root, writer = vault
    busy(writer, 2)
    plan(writer, 1, VOUCHER, window_end="2026-12-12", deadline="2026-12-27")
    marked = {day for day in range(4, 31) if VOUCHER in marked_on(root, day)}
    assert {*range(5, 28)} <= marked and not marked & {4, 30}


def test_five_slipped_items_do_not_take_the_mark_of_a_voucher_in_its_last_week(vault):  # noqa: F811
    root, writer = vault
    busy(writer, 2)
    for number in range(1, 6):
        plan(writer, number, f"Slipped {number}", window_end="2026-12-01", deadline="2027-02-11")
    plan(writer, 6, VOUCHER, window_end="2026-11-30", deadline="2026-12-15")
    for day in range(11, 16):
        marked = marked_on(root, day)
        assert VOUCHER in marked and not any(title.startswith("Slipped") for title in marked), day


def test_two_things_that_end_share_the_third_mark_by_the_days_draw(vault):  # noqa: F811
    root, writer = vault
    busy(writer, 2)
    pair = {plan_title: None for plan_title in ("The voucher", "The ticket")}
    for number, title in enumerate(pair, 1):
        plan(writer, number, title, window_end="2026-12-18", deadline="2026-12-18")
        (pair[title],) = writer.handle.connection.execute("SELECT max(row_id) FROM items").fetchone()
    for day in range(11, 17):
        assert marked_on(root, day) & pair.keys() == {drawn(f"2026-12-{day}", pair)[0]}, day
    assert marked_on(root, 18) >= pair.keys()


def test_three_things_that_end_today_take_all_three_marks_and_one_that_ended_none_before_tomorrow(vault):  # noqa: F811
    root, writer = vault
    busy(writer, 1)
    for number in range(1, 4):
        plan(writer, number, f"Voucher {number}", window_end="2026-12-20", deadline="2026-12-20")
    assert marked_on(root, 20) == {"Voucher 1", "Voucher 2", "Voucher 3"}
    assert marked_on(root, 21) >= {"Task 0 of the 21th", "Task 0 of the 22th"}


def test_its_row_gives_the_day_to_act_by_as_due_and_stands_at_that_day(vault):  # noqa: F811
    root, writer = vault
    plan(writer, 1, "Return the drill", deadline="2026-12-15")
    plan(writer, 2, VOUCHER, window_end="2026-12-14", deadline="2026-12-30")
    block = agenda.prepare(root, 40000)
    assert titles(block, "next_days") == [VOUCHER, "Return the drill"]
    assert (block["next_days"][0]["due"], block["next_days"][0]["ends"]) == ("2026-12-14", "2026-12-30")


def test_a_cut_keeps_the_voucher_and_one_line_names_the_marked_items_without_a_row(vault):  # noqa: F811
    """The cut took the last marked row, and in a busy plan that is the voucher, which then warned nobody."""
    root, writer = vault
    plan(writer, 1, "Return the drill", deadline="2026-12-11")
    plan(writer, 2, "Renew the pass", deadline="2026-12-11")
    plan(writer, 3, VOUCHER, window_end="2026-12-16", deadline="2026-12-30")
    read, lines = reading(root), set()
    for cap in range(2000, 0, -10):
        block = agenda.block_for(read, cap)
        shown, line = raised(block), block.get("raise", "")
        assert not shown or VOUCHER in shown, cap
        if line:
            lines.add(line.partition(": ")[0])
            missing = {"Return the drill", "Renew the pass", VOUCHER} - {*shown}
            assert all(json.dumps(title)[:50] in line for title in missing), (cap, line)
            assert line.count("2026-") == len(missing) and ("act by 2026-12-16" in line) is (VOUCHER in missing)
            assert ("raise_rule" in block) is bool(shown)
        elif len(shown) < 3:
            assert cap < 400, cap
    assert lines == {agenda.RAISE_MORE[:-2], agenda.RAISE_ALONE[:-2]}


@pytest.mark.parametrize(("today", "said"), [("2026-12-16", "act by 2026-12-16"), ("2026-12-17", "ends 2026-12-30")])
def test_the_line_names_the_first_day_that_is_not_past(today, said):
    row = {"title": VOUCHER * 2, "due": "2026-12-16", "ends": "2026-12-30", "raise": True}
    line = agenda.raise_line([row], today, ruled=False)
    assert line == f'{agenda.RAISE_ALONE}"{(VOUCHER * 2)[:59]}…", {said}'


def block() -> dict:
    """An agenda whose engine cut one marked item already."""
    return {"day": "2026-12-11 in Europe/Athens", "counts": {"today": 2, "next_days": 1}, "raise_rule": agenda.RAISE_RULE,
            "raise": f'{agenda.RAISE_MORE}"Renew the pass", 2026-12-11', "cut": {"rows": 1},
            "today": [{"title": "Return the drill", "due": "2026-12-11", "id": "d", "raise": True},
                      {"title": "Sweep the yard", "due": "2026-12-11", "id": "s"}],
            "next_days": [{"title": VOUCHER, "due": "2026-12-16", "ends": "2026-12-30", "id": "v", "raise": True}]}


def test_a_fitted_reply_drops_the_rows_before_the_line_and_the_line_before_the_counts():
    line = recall_fit._raise_line(block())
    assert line.startswith(agenda.RAISE_ALONE) and line.count("2026-") == 3
    assert recall_fit._agenda_in(block(), recall_fit._RAISED, "")["raise"] == block()["raise"]
    named = recall_fit._agenda_in(block(), recall_fit._NAMED, line)
    assert named["raise"] == line and "raise_rule" not in named and not any(part in named for part in agenda.PARTS)
    counts = recall_fit._agenda_in(block(), recall_fit._COUNTS, "")
    assert "raise" not in counts and counts["counts"] == block()["counts"]


def test_every_small_reply_names_the_voucher_or_has_no_room_for_it(vault):  # noqa: F811
    root, writer = vault
    busy(writer, 3, 9, 14)
    plan(writer, 1, VOUCHER, window_end="2026-12-16", deadline="2026-12-30")
    named = []
    for max_chars in (500, 800, 1200, 1500, 2000, 3000, 6000):
        packet = recall(root, turn="How do I make a lentil soup?", max_chars=max_chars)
        assert packet["budget"]["used_chars"] <= max_chars, packet["budget"]
        found = packet["agenda"]
        assert found["counts"]
        if "climbing voucher" in json.dumps(found):
            named.append(max_chars)
            assert "raise_rule" in found or "crisis turn" in found["raise"]
    assert {2000, 3000, 6000} <= {*named}, named


def test_the_hook_prints_one_line_for_what_the_server_and_its_own_cut_leave_out():
    """The hook runs without the package, so it keeps its own copy of the words and of the line."""
    assert (hook._AGENDA_RAISE_MORE, hook._AGENDA_RAISE_ALONE, hook._AGENDA_RAISE_TITLE) == (
        agenda.RAISE_MORE, agenda.RAISE_ALONE, agenda.RAISE_TITLE)
    rows = [row for part in agenda.PARTS for row in block().get(part, ())] + [
        {"title": "x" * 70, "starts": "2026-12-01", "ends": "2026-12-12"}, {"title": "Past", "ends": "2026-12-01"}]
    for ruled in (True, False):
        for before in ("", block()["raise"]):
            assert (hook._agenda_raise_line(rows, "2026-12-11", before, ruled=ruled)
                    == agenda.raise_line(rows, "2026-12-11", ruled=ruled, before=before))

    whole = hook._format_agenda_block(block(), 100000).splitlines()
    assert VOUCHER in whole[1] and "Return the drill" in whole[2] and agenda.RAISE_RULE in whole[3]
    assert whole[4] == f'- agenda raise: {block()["raise"]}' and "Sweep the yard" in whole[5]

    seen = set()
    for cap in range(2400, 0, -10):
        text = hook._format_agenda_block(block(), cap)
        assert len(text) <= cap, cap
        if "- agenda raise:" in text:
            [line] = [line for line in text.splitlines() if line.startswith("- agenda raise:")]
            assert (agenda.RAISE_RULE in text) is (agenda.RAISE_MORE in line), (cap, text)
            assert text.count("Renew the pass") == text.count("Return the drill") == text.count("climbing voucher") == 1
            seen.add(agenda.RAISE_ALONE in line)
        assert "Return the drill" not in text or "climbing voucher" in text, (cap, text)
    assert seen == {True, False}
