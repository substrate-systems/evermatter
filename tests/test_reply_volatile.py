"""What the comparison of two replies does not count: the clock fields of a coverage, while they follow from a time that
it does count."""

import json
from datetime import datetime

import pytest

from evermatter import reply_judge

COVERAGE = {"computed_at": "2026-03-04T10:20:30Z", "last_success": "2026-03-04T10:00:00Z",
            "last_success_age_seconds": 1230, "stored": 12}
#: The same coverage, computed 75 seconds later.
LATER = {**COVERAGE, "computed_at": "2026-03-04T10:21:45Z", "last_success_age_seconds": 1305}
NEVER = {**COVERAGE, "last_success": "unknown", "last_success_age_seconds": "unknown"}


def _without(name):
    return {key: value for key, value in LATER.items() if key != name}


def window(stamp):
    second = datetime.fromisoformat(stamp).timestamp()
    return second, second + 0.9


def differs(python, engine, place="coverage"):
    """Whether the judge counts a difference between two replies that hold these blocks."""
    times = (window(COVERAGE["computed_at"])[0], window(LATER["computed_at"])[1])
    return bool(reply_judge.classify(*({"reply": {place: block, "rows": []}, "intents": {}, "observed": times}
                                      for block in (python, engine))))


@pytest.mark.parametrize(("ours", "theirs"), [
    (COVERAGE, LATER), (NEVER, {**NEVER, "computed_at": "2026-03-04T10:21:45Z"}),
    ("on the first page of this read", "on the first page of this read"),
])
def test_the_same_coverage_at_two_moments_is_no_difference(ours, theirs):
    assert not differs(ours, theirs) and not differs(theirs, ours)


@pytest.mark.parametrize("wrong", [
    {**LATER, "last_success_age_seconds": 1304},
    {**LATER, "last_success_age_seconds": 1230},
    {**LATER, "last_success_age_seconds": "1305"},
    {**LATER, "last_success_age_seconds": 1305.0},
    {**LATER, "last_success_age_seconds": "unknown"},
    {**LATER, "last_success_age_seconds": None},
    {**LATER, "computed_at": "2026-03-04T10:21:46Z"},
    {**LATER, "computed_at": "2026-03-04 10:21:45"},
    {**LATER, "computed_at": 1772619705},
    {**LATER, "computed_at": None},
    # Its age follows, but from another success.
    {**LATER, "last_success": "2026-03-04T10:01:15Z", "last_success_age_seconds": 1230},
    {**LATER, "last_success": "unknown", "last_success_age_seconds": "unknown"},
    {**LATER, "stored": 13},
    _without("computed_at"), _without("last_success"), _without("last_success_age_seconds"),
], ids=str)
def test_a_coverage_whose_age_does_not_follow_from_its_last_success_is_a_difference(wrong):
    """Catches a clock field that nobody looks at any more, because it may differ."""
    assert differs(COVERAGE, wrong) and differs(wrong, COVERAGE)


@pytest.mark.parametrize("wrong", [
    {**NEVER, "last_success_age_seconds": 0}, {**NEVER, "computed_at": None},
    {key: value for key, value in NEVER.items() if key != "last_success_age_seconds"},
], ids=str)
def test_without_a_last_success_only_an_unknown_age_follows(wrong):
    assert differs(NEVER, wrong) and differs(wrong, NEVER)


def test_the_same_names_at_any_other_place_are_compared():
    assert differs(COVERAGE, LATER, "schedule")
    nested = [{"coverage": block} for block in (COVERAGE, LATER)]
    assert differs(*nested, "source")


def test_the_clock_has_to_be_that_of_its_own_read():
    def view(coverage, when):
        return {"reply": {"coverage": coverage}, "intents": {}, "observed": window(when["computed_at"])}

    assert not reply_judge.classify(view(COVERAGE, COVERAGE), view(LATER, LATER))
    assert reply_judge.classify(view(COVERAGE, COVERAGE), view(LATER, COVERAGE))
    assert reply_judge.classify(view(COVERAGE, COVERAGE), view({"last_success": COVERAGE["last_success"]}, LATER))


def test_a_clock_tick_in_a_summary_changes_only_the_minute_that_the_reader_put_there():
    def view(stamp, due="10:20", place="records"):
        entry = {"read_at": stamp, "summary": f"Due {due}, read at {stamp[11:16]} UTC."}
        return {"reply": {place: {"entries": [entry]}}, "intents": {}, "observed": window(stamp)}

    first, second = COVERAGE["computed_at"], LATER["computed_at"]
    assert not reply_judge.classify(view(first), view(second))
    assert reply_judge.classify(view(first), view(second, due="10:21"))
    assert reply_judge.classify(view(first, place="rows"), view(second, place="rows"))


@pytest.mark.parametrize("form", ["json", "csv", "markdown"])
def test_a_rendered_stamp_can_move_but_no_stamp_in_a_row_can(form, monkeypatch):
    from datetime import UTC

    from evermatter import query_data, record_formats

    def view(stamp, row="2020-01-01T00:00:00Z"):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.fromisoformat(stamp).astimezone(UTC)

        monkeypatch.setattr(record_formats.dt, "datetime", Clock)
        table = query_data.QueryDataResult("", "csv", 1, 1, 1, ["generated_at"], [{"generated_at": row}])
        rendered = record_formats._render_query(table, "things", "version", {}, (), form)
        return {"reply": {"rendered": rendered}, "intents": {}, "observed": window(stamp)}

    first, second = COVERAGE["computed_at"], LATER["computed_at"]
    assert not reply_judge.classify(view(first), view(second))
    assert reply_judge.classify(view(first), view(second, row=second))
    assert reply_judge.classify(view(first), {**view(second), "observed": window(first)})


def test_a_disk_warning_keeps_its_cause_and_only_the_time_that_could_have_passed():
    def warning(free, minutes, floor=1):
        return {"reply": {"disk_warning": (
            f"Evermatter's disk has {free} GiB free; saves stop at {floor} GiB. "
            f"A queued save has waited {minutes} minutes.")}, "intents": {}}

    before = warning(2, 40)
    after = warning(3, 41)
    times = ((100.0, 100.2), (101.0, 101.2))
    assert not reply_judge.classify(before, after, observed=times)
    assert reply_judge.classify(before, warning(2, 42), observed=times)
    assert reply_judge.classify(before, warning(2, 41, floor=2), observed=times)
    assert reply_judge.classify(before, {"reply": {"disk_warning": "A queued save has waited 41 minutes."},
                                         "intents": {}}, observed=times)
    assert before == warning(2, 40) and after == warning(3, 41)


def _map(minted, *, mac="a" * 64, when=1000, **place):
    """A part of the vault map whose next token was made at `minted`, as a read at `when` saw it."""
    held = {"generation": "1f", "offset": 40, "v": 1, **place, "minted": minted}
    token = f"{json.dumps(held, sort_keys=True, separators=(',', ':')).encode().hex()}.{mac}"
    return {"reply": {"generation": "1f", "items": [], "continuation": token}, "intents": {}, "observed": (when, when + 1.5)}


def test_a_place_on_the_map_is_the_same_whenever_its_token_was_made():
    """Catches a map that differs from itself because two processes made its next token at two moments, and a token that
    nobody compares any more."""
    ours = _map(1000)
    assert not reply_judge.classify(ours, _map(1002, mac="b" * 64, when=1001))
    for wrong in (_map(1002, mac="b" * 64, when=1001, offset=41), _map(1002, mac="b" * 64, when=1001, generation="2f"),
                  _map(990, mac="b" * 64, when=1001), _map(1002, mac="b", when=1001), _map("1002", mac="b" * 64, when=1001)):
        assert reply_judge.classify(ours, wrong) and reply_judge.classify(wrong, ours)
