"""A small vault qualifies by exhaustive equality and a large one by sampling."""

import pytest


@pytest.mark.parametrize(("size", "pass_expected"), [(29, False), (30, True), (299, True), (300, True)])
def test_inventory_threshold(size, pass_expected):
    from evermatter.cell_read_night import Progress

    evidence = Progress()
    for number in range(size):
        evidence.observe(number.to_bytes(4, "big"), True)
    assert evidence.complete(exhausted=True) is pass_expected
    assert not evidence.complete(exhausted=False)


def test_partial_small_inventory_and_duplicate_match_earn_no_switch():
    from evermatter.cell_read_night import Progress

    evidence = Progress()
    for number in range(30):
        evidence.observe(number.to_bytes(4, "big"), True)
    for _ in range(300):
        evidence.observe(b"same request", False)
    assert not evidence.complete(exhausted=True)
    assert not evidence.complete(exhausted=False)


def test_large_inventory_takes_margin_without_waiting_for_wrap():
    from evermatter.cell_read_night import MARGIN, TARGET, Progress

    evidence = Progress()
    for number in range(TARGET + MARGIN - 1):
        evidence.observe(number.to_bytes(4, "big"), True)
    assert not evidence.complete(exhausted=False)
    evidence.observe(b"final candidate", True)
    assert evidence.complete(exhausted=False)


def test_inventory_wraps_once_from_its_selected_date_position():
    from evermatter.cell_read_night import Cursor

    cursor = Cursor()
    paths = ["a.md", "b.md", "c.md", "d.md"]
    walked = list(iter(lambda: cursor.next(
        start=lambda: paths[2], first=lambda after: next((path for path in paths if path > after), None),
    ), None))
    assert walked == ["c.md", "d.md", "a.md", "b.md"]
