"""What the comparison of two replies does not count: the clock fields of a coverage, while they follow from a time that
it does count."""

import pytest

from evermatter import reply_judge

COVERAGE = {"computed_at": "2026-03-04T10:20:30Z", "last_success": "2026-03-04T10:00:00Z",
            "last_success_age_seconds": 1230, "stored": 12}
#: The same coverage, computed 75 seconds later.
LATER = {**COVERAGE, "computed_at": "2026-03-04T10:21:45Z", "last_success_age_seconds": 1305}
NEVER = {**COVERAGE, "last_success": "unknown", "last_success_age_seconds": "unknown"}


def _without(name):
    return {key: value for key, value in LATER.items() if key != name}


def differs(python, engine, place="coverage"):
    """Whether the judge counts a difference between two replies that hold these blocks."""
    return bool(reply_judge.classify(*({"reply": {place: block, "rows": []}, "intents": {}} for block in (python, engine))))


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
