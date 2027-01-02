"""A plain question about an indexed date column reads the index and answers as the whole scan does.

The scan compares dates as the text they were written as; the index holds days and instants. Every
case where the two could part is in the rows here: equal dates, written days that an offset moves
away from the instant, several spellings of one instant, and rows without a date.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import random
from contextlib import contextmanager

import pytest
from test_collection_store_summary import bulk, summary_text
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_collection_store_writer import store as store
from test_record_query_selection import answer, query
from test_records_bulk_upsert import _evidence

from evermatter.query_engine import day_index, legacy, runtime, sqlite

INDEXES = "indexes:\n  by_day: {keys: [{field: date}]}\n  by_at: {keys: [{field: at, direction: desc}]}\n"
FIRST = dt.datetime(2026, 3, 1)
OFFSETS = ("Z", "+00:00", "+14:00", "-12:00", "+23:59", "-23:59", "+05:30")


def row(number: int, chance: random.Random) -> dict:
    # Every eighth row shares one day and every sixteenth one instant; the others spread over four months.
    when = FIRST + (dt.timedelta(days=50) if number % 8 == 0 else dt.timedelta(minutes=chance.randrange(172_800)))
    found = {"title": f"Row {number:03d}", "count": number % 5}
    if number % 9:
        found["date"] = when.date().isoformat() if number % 10 else None
    if number % 11:
        text = when.isoformat(sep=chance.choice("T ")) + chance.choice(("", ".5", ",250000"))
        found["at"] = text + ("Z" if number % 16 == 0 else chance.choice(OFFSETS)) if number % 12 else None
    return found


def make(store, *, summary=True, count=480, last=()):
    fields = "    count: {type: integer}\n    date: {type: date}\n    at: {type: datetime}\n"
    text = manifest_text().replace("    count: {type: integer}\n", fields).replace("item_schema:", INDEXES + "item_schema:")
    store.create_collection(manifest_path(), summary_text(text) if summary else text, why="create", scaffold=False)
    _evidence(store.root)
    chance = random.Random(7)
    bulk(store, [*(row(number, chance) for number in range(count)), *last])


def questions(count: int):
    chance = random.Random(11)

    def bound(field):
        day = (FIRST + dt.timedelta(days=chance.randrange(-5, 125))).date().isoformat()
        return day if field == "date" or chance.random() < 0.6 else day + chance.choice(
            ("T12:00:00Z", " 06:30:00+14:00", "T00:00:00", "T23", "x"))

    for _ in range(count):
        field = chance.choice(("date", "at"))
        asked = {"limit": chance.choice((1, 3, 20)), "offset": chance.choice((0, 0, 2, 45)), "date_column": field}
        if chance.random() < 0.7:
            asked |= {"sort_by": field, "descending": chance.random() < 0.5}
        if "sort_by" not in asked or chance.random() < 0.6:
            asked |= {side: bound(field) for side in chance.choice(
                (("date_from",), ("date_to",), ("date_from", "date_to")))}
        elif chance.random() < 0.3:
            asked["filters"] = [{"column": field, "op": chance.choice(("gt", "lt")), "value": bound(field)}]
        yield asked


@contextmanager
def narrowings(decline=False):
    """Count the questions that the index narrows, or send every question to the whole scan."""
    made = []
    narrow = day_index.narrow

    def counted(*args, **options):
        found = None if decline else narrow(*args, **options)
        made.append(found is not None)
        return found

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(day_index, "narrow", counted)
        yield made


def selections(store, asked, *, decline=False):
    found = []
    with narrowings(decline) as made:
        for at, one in enumerate(asked):
            with runtime.read_session(store.root, store.handle.path) as session:
                admitted = session.admit(CID)
                plan = legacy.normalize(columns_available=admitted.fields, **one)
                found.append(sqlite.execute_legacy(admitted, plan, path="Items", format="sqlite", lead=20 * (at % 2)))
    return found, sum(made)


def test_the_index_answers_generated_questions_as_the_whole_scan_does(store):
    make(store)
    asked = list(questions(400))
    expected, _ = selections(store, asked, decline=True)
    actual, narrowed = selections(store, asked)
    for one, new, old in zip(asked, actual, expected, strict=True):
        assert new == old, one
    assert narrowed > len(asked) // 2


def test_a_whole_reply_and_its_next_pages_are_the_same(store):
    make(store)
    for asked in ({"sort_by": "at", "descending": True, "limit": 3}, {"sort_by": "date", "limit": 3},
                  {"sort_by": "at", "columns": ["title", "at"], "limit": 3, "date_column": "at", "date_from": "2026-04-02"},
                  {"date_from": "2026-05-01", "date_to": "2026-05-09", "limit": 3},
                  {"sort_by": "date", "descending": True, "columns": ["title"], "limit": 3}):
        following = {}
        for _ in range(3):
            with narrowings(decline=True):
                expected = query(store, **asked, **following)
            with narrowings() as made:
                actual = query(store, **asked, **following)
            assert made == [True], (asked, following)
            assert actual.continuation and answer(actual) == answer(expected)
            following = {"continuation": actual.continuation}


@pytest.mark.parametrize("asked", [
    {"sort_by": "date", "aggregate": "count"}, {"sort_by": "count"}, {"limit": 3},
    {"sort_by": "date", "filters": [{"column": "count", "op": "gte", "value": 1}]},
    {"sort_by": "date", "filters": [{"column": "date", "op": "missing"}]},
    {"sort_by": "date", "date_column": "date", "date_from": "20260401"},
    {"sort_by": "date", "date_column": "date", "date_from": "2026"},
    {"sort_by": "date", "date_column": "at", "date_from": "2026-04-01"},
])
def test_a_question_the_index_cannot_decide_takes_the_whole_scan(store, asked):
    make(store, count=60)
    assert selections(store, [asked])[1] == 0


def test_a_date_kept_in_another_spelling_keeps_the_whole_scan(store):
    """The scan reads 20260501 as a number and sorts it before every date; the index knows only its day."""
    make(store, count=60, last=[{"title": "Compact", "date": "20260501"}])
    asked = [{"sort_by": "date", "limit": 3}]
    assert selections(store, asked) == selections(store, asked, decline=True)
    assert selections(store, [{"sort_by": "at", "limit": 3}])[1] == 1


def test_an_hour_of_24_stays_on_its_written_day(store):
    late = [{"title": f"Late {number}", "at": f"2026-07-0{number}T24:00:00{OFFSETS[number]}"} for number in range(1, 7)]
    make(store, count=60, last=late)
    asked = [{"sort_by": "at", "descending": down, "limit": 2, "offset": skip, "date_column": "at", "date_to": "2026-07-04"}
             for down in (True, False) for skip in (0, 2)]
    asked += [{"limit": 9, "date_column": "at", "date_from": f"2026-07-0{day}"} for day in range(1, 7)]
    assert selections(store, asked) == (selections(store, asked, decline=True)[0], len(asked))


def test_a_queued_read_charges_as_many_rows_as_the_whole_scan(store):
    make(store, count=120)
    charged = []
    for decline in (True, False):
        with narrowings(decline) as made, runtime.read_session(store.root, store.handle.path) as session:
            session.queued_records = True
            admitted = session.admit(CID)
            plan = legacy.normalize(columns_available=admitted.fields, sort_by="at", limit=3)
            found = sqlite.execute_legacy(admitted, plan, path="Items", format="sqlite", lead=0)
            charged.append((found, session._estimated_visits))
        assert made == [not decline]
    assert charged[0] == charged[1] and charged[0][1] >= 120


def test_rows_the_asker_may_not_see_keep_the_whole_scan(store):
    make(store, count=60)
    with runtime.read_session(store.root, store.handle.path) as session:
        admitted = dataclasses.replace(session.admit(CID), membership_sql="i.row_id % 2 = 0", visible_count=30)
        plan = legacy.normalize(columns_available=admitted.fields, sort_by="at", limit=3)
        assert day_index.narrow(admitted, plan, [], lead=0) is None


def test_a_collection_shown_as_one_page_per_row_keeps_the_whole_scan(store):
    """Its rows are stored as JSON, which has no native index, and come in the order of their pages."""
    make(store, summary=False, count=60)
    asked = list(questions(20))
    assert selections(store, asked) == (selections(store, asked, decline=True)[0], 0)
