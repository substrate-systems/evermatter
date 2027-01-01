"""Which copies of an account may be opened after a removal, and when the older ones end."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import cloud_removal_cases as cases  # noqa: E402

CELL, OTHER = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
EARLY, CLEAN, LATE = "2027-02-01T10:00:00+00:00", "2027-02-02T10:00:00+00:00", "2027-02-03T10:00:00+00:00"


def case(state: str = "closed", cell: str = CELL, clean: str | None = CLEAN) -> dict:
    return {"case_id": "c", "cell_id": cell, "state": state, "clean_snapshot_at": clean}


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


def version(key: str, at: str, *, latest: bool = False) -> dict:
    return {"Key": key, "LastModified": at, "IsLatest": latest}


def test_the_last_day_counts_from_the_moment_that_a_copy_was_hidden():
    """Defect: the account holder hears a day on which the item can still be recovered."""
    clean = cases.moment(CLEAN)
    listing = {
        "Versions": [version("old", EARLY), version("kept", EARLY, latest=True), version("later", LATE)],
        "DeleteMarkers": [version("old", "2027-02-02T12:00:00+00:00", latest=True), version("later", LATE, latest=True)],
    }
    assert cases.expiry(listing, {}, clean) == (1, dt.date(2027, 3, 9))
    unfinished = {"Uploads": [{"Key": "old", "Initiated": EARLY}, {"Key": "new", "Initiated": LATE}]}
    assert cases.expiry({}, unfinished, clean) == (1, dt.date(2027, 2, 6))
    listing["Versions"].pop(0)
    assert cases.expiry(listing, {}, clean) == (0, None)
    with pytest.raises(cases.Refused):
        cases.expiry({**listing, "IsTruncated": True}, {}, clean)
    with pytest.raises(cases.Refused):
        cases.expiry({"Versions": [version("old", EARLY)]}, {}, clean)


def test_a_time_of_the_backup_tool_is_read():
    assert cases.moment("2027-02-01T10:00:00.123456789Z").microsecond == 123456
