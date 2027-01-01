"""Which copies of an account may be opened after a removal, and when the older ones end."""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import cloud_removal_cases as cases  # noqa: E402

CELL, OTHER = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
EARLY, CLEAN, LATE = "2027-02-01T10:00:00+00:00", "2027-02-02T10:00:00+00:00", "2027-02-03T10:00:00+00:00"


def case(state: str = "closed", cell: str = CELL, clean: str | None = CLEAN, **more: str) -> dict:
    return {"case_id": "c", "cell_id": cell, "state": state, "clean_snapshot_at": clean, **more}


def source(number: int, *rows: dict) -> str:
    return json.dumps({"number": number, "rows": len(rows), "cases": rows})


def opens(tmp_path, monkeypatch, *, copy: str = EARLY, exported: str | None = None, table: str | None = None,
          flags: tuple[str, ...] = ("--exported-not-brought-back", "--table-not-brought-back")) -> bool:
    def sql(_statement, **_values):
        if table is None:
            raise cases.Refused("no database")
        return table

    monkeypatch.setattr(cases, "sql", sql)
    more = []
    if exported is not None:
        (tmp_path / "cases.json").write_text(exported)
        more = ["--exported", str(tmp_path / "cases.json")]
    return cases.main(["check", "--cell", CELL, "--copy-time", copy, *more, *flags]) == 0


@pytest.mark.parametrize(("state", "copy", "expected"), [
    *((state, EARLY, False) for state in sorted(cases.REMOVED | cases.PENDING)),
    *((state, EARLY, True) for state in sorted(cases.NEVER_MIND)),
    *((state, LATE, True) for state in sorted(cases.REMOVED | cases.NEVER_MIND)),
    ("closed", CLEAN, True), ("accepted", LATE, False),
])
def test_only_a_copy_from_the_removal_on_opens(tmp_path, monkeypatch, state, copy, expected):
    """Defect: a restore of an older copy brings a removed item back."""
    assert opens(tmp_path, monkeypatch, copy=copy, exported=source(1, case(state)), table=source(1)) is expected
    assert opens(tmp_path, monkeypatch, copy=copy, exported=source(1), table=source(1, case(state))) is expected


def test_an_account_without_a_case_is_held_up_by_no_one_else(tmp_path, monkeypatch):
    rows = source(4, case(cell=OTHER), case("accepted", OTHER))
    assert opens(tmp_path, monkeypatch, exported=rows)
    assert opens(tmp_path, monkeypatch, table=rows)


@pytest.mark.parametrize("broken", [
    "", "{}", "[]", json.dumps({"number": 1, "rows": 2, "cases": [case(cell=OTHER)]}), source(1, case("finished")),
    source(1, case(clean=None)), json.dumps({"rows": 0, "cases": []}), source(1, {**case(), "cell_id": "x"}),
])
def test_a_source_that_is_not_whole_is_no_answer(tmp_path, monkeypatch, broken):
    """Defect: an empty folder, or a file with a row missing, reads as "nothing was removed"."""
    assert not opens(tmp_path, monkeypatch, table=broken)
    assert not opens(tmp_path, monkeypatch, exported=broken)
    assert not opens(tmp_path, monkeypatch, exported=broken, table=source(1), flags=("--exported-not-brought-back",))


def test_a_source_that_was_brought_back_does_not_say_that_there_is_no_case(tmp_path, monkeypatch):
    whole = source(3)
    assert not opens(tmp_path, monkeypatch, exported=whole, table=whole, flags=())
    assert opens(tmp_path, monkeypatch, exported=whole, flags=("--exported-not-brought-back",))
    assert opens(tmp_path, monkeypatch, table=whole, flags=("--table-not-brought-back",))
    # A lower number says that the table lost something, whatever the operator believes.
    assert not opens(tmp_path, monkeypatch, exported=whole, table=source(2), flags=("--table-not-brought-back",))
    # A table from an older backup lacks the case. One that holds a case that the export lacks still counts.
    assert not opens(tmp_path, monkeypatch, exported=source(3, case()), table=source(1), flags=("--exported-not-brought-back",))
    assert not opens(tmp_path, monkeypatch, exported=source(3), table=source(2, case()), flags=("--exported-not-brought-back",))


def test_an_offer_hears_the_time_of_the_newest_removal(tmp_path, monkeypatch, capsys):
    def first_time(*rows: dict) -> str:
        monkeypatch.setattr(cases, "sql", lambda *_: source(1, *rows))
        status = cases.main(["floor", "--cell", CELL, "--table-not-brought-back"])
        said = capsys.readouterr().out.strip()
        assert bool(said) is (status == 0)
        return said

    assert first_time(case(clean=EARLY), case(clean=LATE), case(clean=CLEAN), case("undone", clean=None)) == LATE
    assert first_time(case(cell=OTHER)) == cases.NO_REMOVAL
    assert first_time(case(clean=EARLY), case("accepted", clean=None)) == ""


def test_the_word_of_the_account_holder_opens_a_copy_when_both_records_are_lost(tmp_path, monkeypatch):
    """Defect: nobody can restore an account whose records are lost, or an item that its owner named comes back."""
    none = ("--owner-answer", "k7m2-q9x4=none")
    assert not opens(tmp_path, monkeypatch, flags=())
    assert opens(tmp_path, monkeypatch, flags=none)
    assert opens(tmp_path, monkeypatch, table=source(1), flags=none), "a table that was brought back says nothing"
    for said in ("k7m2-q9x4=the letter", "k7m2-q9x4=None, but the letter"):
        assert not opens(tmp_path, monkeypatch, flags=("--owner-answer", said))
    # A case that a source still names counts more than what the account holder remembers.
    assert not opens(tmp_path, monkeypatch, table=source(1, case()), flags=none)
    for incomplete in ("none", "=none", "k7m2-q9x4="):
        with pytest.raises(SystemExit):
            opens(tmp_path, monkeypatch, flags=("--owner-answer", incomplete))


class Database:
    """The table with its counter, as far as the two commands that write it go."""

    def __init__(self, number: int, *rows: dict) -> None:
        self.number, self.rows, self.wrote = number, {row["case_id"]: row for row in rows}, 0

    def sql(self, statement: str, **values: str) -> str:
        if statement.startswith("SELECT"):
            return source(self.number, *self.rows.values())
        self.wrote += 1
        if "INSERT" in statement:
            assert re.findall(r":'(row\d+)'", statement) == [name for name in values if name.startswith("row")]
            for name, value in values.items():
                if name.startswith("row"):
                    row = json.loads(value)
                    self.rows.setdefault(row["case_id"], row)
                    self.number += 1
            self.number = max(self.number, int(values["number"]))
        else:
            for name in values["cases"].split(","):
                self.rows[name] = {**self.rows[name], "state": "undone"}
                self.number += 1
        return ""


def load(tmp_path, monkeypatch, database: Database, exported: str) -> bool:
    (tmp_path / "cases.json").write_text(exported)
    monkeypatch.setattr(cases, "sql", database.sql)
    return cases.main(["load", "--exported", str(tmp_path / "cases.json")]) == 0


def test_the_cases_that_a_table_lost_come_back_from_the_export(tmp_path, monkeypatch, capsys):
    """Defect: a restored control database forgets a removal, or a load writes an old state over a newer one."""
    old, lost, other = case(case_id="a"), case(case_id="b", clean=LATE), case("rolled_back", OTHER, None, case_id="d")
    exported = source(9, old, lost, other)
    # The session of the database writes the same time in another zone.
    database = Database(2, {**old, "clean_snapshot_at": "2027-02-02T12:00:00+02:00"})
    assert load(tmp_path, monkeypatch, database, exported) and capsys.readouterr().out == "loaded=2\n"
    assert set(database.rows) == {"a", "b", "d"} and database.number == 9 and database.rows["b"] == lost
    assert load(tmp_path, monkeypatch, database, exported) and database.wrote == 1, "a second load has nothing to do"

    newer = Database(12, {**old, "state": "undone"}, lost, other)
    assert load(tmp_path, monkeypatch, newer, exported) and not newer.wrote
    stale = Database(1, {**old, "state": "accepted"})
    assert not load(tmp_path, monkeypatch, stale, exported) and not stale.wrote
    for broken in ("", source(9, old, old), json.dumps({"number": 9, "rows": 2, "cases": [old]})):
        empty = Database(0)
        assert not load(tmp_path, monkeypatch, empty, broken) and not empty.wrote


def test_a_removal_is_undone_only_when_every_item_that_comes_back_is_named(tmp_path, monkeypatch):
    """Defect: the last copy brings back an item that its owner never agreed to, or it can never be opened."""
    rows = [case(case_id="a", item_id="i1", clean=EARLY), case(case_id="b", item_id="i2"),
            case("live_removed", case_id="c", item_id="i3", clean=LATE), case("closed", OTHER, case_id="d", item_id="i4")]

    def undone(database: Database, *items: str) -> bool:
        monkeypatch.setattr(cases, "sql", database.sql)
        named = [part for item in items for part in ("--item", item)]
        return cases.main(["undone", "--cell", CELL, "--copy-time", EARLY, *named]) == 0

    database = Database(4, *rows)
    for wrong in (("i2",), ("i2", "i3", "i1"), ("i2", "i4")):
        assert not undone(database, *wrong) and not database.wrote
    assert not opens(tmp_path, monkeypatch, table=source(4, *database.rows.values()))
    assert undone(database, "i3", "I2")
    assert {name for name, row in database.rows.items() if row["state"] == "undone"} == {"b", "c"}
    assert opens(tmp_path, monkeypatch, table=source(6, *database.rows.values()))
    assert not undone(database, "i2"), "nothing later than the copy is left"
    assert not undone(Database(5, *rows, case("accepted", case_id="e", item_id="i5", clean=None)), "i2", "i3")


PREFIX = f"cells/{CELL}/"
NOTHING = {"Prefix": PREFIX}


def version(key: str, at: str, *, latest: bool = False) -> dict:
    return {"Key": PREFIX + key, "LastModified": at, "IsLatest": latest}


def test_the_last_day_counts_from_the_moment_that_a_copy_was_hidden():
    """Defect: the account holder hears a day on which the item can still be recovered."""
    clean = cases.moment(CLEAN)
    listing = {
        "Prefix": PREFIX, "Versions": [version("old", EARLY), version("kept", EARLY, latest=True), version("later", LATE)],
        "DeleteMarkers": [version("old", "2027-02-02T12:00:00+00:00", latest=True), version("later", LATE, latest=True)],
    }
    assert cases.expiry(CELL, listing, NOTHING, clean) == (1, dt.date(2027, 3, 9))
    unfinished = {**NOTHING, "Uploads": [{"Key": PREFIX + name, "Initiated": at} for name, at in (("old", EARLY), ("new", LATE))]}
    assert cases.expiry(CELL, NOTHING, unfinished, clean) == (1, dt.date(2027, 2, 6))
    listing["Versions"].pop(0)
    assert cases.expiry(CELL, listing, NOTHING, clean) == (0, None)
    for wrong in ({**listing, "IsTruncated": True}, {**listing, "NextToken": "more"}, {}, {"Prefix": "cells/"},
                  {"Prefix": f"cells/{OTHER}/"}, {**NOTHING, "Versions": [{**version("old", EARLY), "Key": "elsewhere"}]},
                  {**NOTHING, "Versions": [version("old", EARLY)]}, unfinished):
        with pytest.raises(cases.Refused):
            cases.expiry(CELL, wrong, NOTHING, clean)
    with pytest.raises(cases.Refused):
        cases.expiry(CELL, NOTHING, listing, clean)


def test_a_time_of_the_backup_tool_is_read():
    assert cases.moment("2027-02-01T10:00:00.123456789Z").microsecond == 123456
