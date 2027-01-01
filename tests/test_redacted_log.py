"""What stands in the change log for a removed item (OpenSpec remove-item-from-cloud-cell, the token of a redacted row)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing

import pytest

from evermatter.vault_store import ownership, redacted_log

KEY, OTHER_KEY = bytes(32), bytes(range(32))
ITEM, EARLIER, STAYING = "Knowledge Base/Sources/Scan.md", "Knowledge Base/Sources/First.md", "Knowledge Base/Notes/Tides.md"


@pytest.fixture
def log() -> Iterator[sqlite3.Connection]:
    """A change log alone, with the columns that the rules read."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE store_audit(seq INTEGER PRIMARY KEY, operation TEXT, path TEXT, from_path TEXT)")
        yield conn


def say(log: sqlite3.Connection, *rows: tuple[str, str | None] | tuple[str, str | None, str | None]) -> None:
    log.executemany("INSERT INTO store_audit(operation, path, from_path) VALUES (?, ?, ?)",
                    [(*row, None)[:3] for row in rows])


def redact(log: sqlite3.Connection, paths=(ITEM,), staying=(STAYING,), key=KEY):
    return redacted_log.redactions(log, set(paths), frozenset(staying), key)


def test_a_token_names_nothing_and_no_reader_takes_it_for_a_page():
    """Defect: a token that somebody who guesses a path can check, or that a reader follows as a page."""
    token = redacted_log.token(KEY, ITEM, 0)
    assert token == redacted_log.token(KEY, ITEM, 0)
    others = {redacted_log.token(OTHER_KEY, ITEM, 0), redacted_log.token(KEY, ITEM, 1), redacted_log.token(KEY, EARLIER, 0)}
    assert token not in others and len(others) == 3
    assert "Scan" not in token and not ownership.is_markdown(token) and not token.casefold().endswith(".md")


def test_a_move_keeps_its_two_sides_and_each_life_has_a_token_of_its_own(log):
    """Defect: a reader that follows a move finds one side only, or two lives of a path look like one."""
    say(log, ("migrate", None), ("write", EARLIER), ("move", EARLIER), ("move", ITEM, EARLIER), ("write", ITEM),
        ("write", STAYING))
    found = redact(log)
    first, second = redacted_log.token(KEY, EARLIER, 1), redacted_log.token(KEY, ITEM, 1)
    assert found == {2: (first, None), 3: (first, None), 4: (second, first), 5: (second, None)}


def test_a_page_that_stays_keeps_its_rows_at_a_path_that_the_item_had_later(log):
    """Defect: the history of another page is redacted because the item took its old path."""
    say(log, ("migrate", None), ("write", ITEM), ("move", ITEM), ("move", STAYING, ITEM), ("write", ITEM))
    assert set(redact(log)) == {5}


def test_an_earlier_path_that_another_page_holds_today_keeps_that_pages_rows(log):
    """Defect: a page that took the item's old path loses its rows, and the projector then doubts its file."""
    say(log, ("migrate", None), ("write", EARLIER), ("move", EARLIER), ("move", ITEM, EARLIER), ("write", EARLIER))
    assert set(redact(log, paths=(ITEM, EARLIER), staying=(EARLIER,))) == {2, 3, 4}


def test_a_deleted_life_of_the_path_goes_too(log):
    """Defect: a row of an earlier page at the item's path stays and names the path."""
    say(log, ("migrate", None), ("write", ITEM), ("delete", ITEM), ("write", ITEM))
    found = redact(log)
    assert set(found) == {2, 3, 4}
    assert found[2] == found[3] != found[4]


def test_rows_from_before_a_rollback_get_a_token_even_where_a_page_stays_now(log):
    """Defect: a row whose page nobody knows is taken for the page that stays, and keeps the item's path."""
    say(log, ("migrate", None), ("write", ITEM), ("rollback", None), ("migrate", None), ("write", ITEM))
    assert set(redact(log, staying=(ITEM,))) == {2}


def test_a_log_without_the_item_and_an_empty_one_give_nothing(log):
    """Defect: a helper that needs a row to start from."""
    assert redact(log) == {} and redacted_log.earlier_names(log, {ITEM}, {STAYING}) == set()
    say(log, ("migrate", None), ("write", STAYING))
    assert redact(log) == {} and redacted_log.earlier_names(log, {ITEM}, {STAYING}) == set()


def test_the_names_before_each_move_are_known_and_no_name_of_another_page(log):
    """Defect: a mention under an old path is missed, or the old path of a page that stays is taken for the item's."""
    say(log, ("migrate", None), ("write", "a.md"), ("move", "a.md"), ("move", EARLIER, "a.md"), ("move", EARLIER),
        ("move", ITEM, EARLIER), ("move", "b.md"), ("move", STAYING, "b.md"))
    assert redacted_log.earlier_names(log, {ITEM}, {STAYING}) == {"a.md", EARLIER}


def test_a_page_that_was_moved_deleted_and_restored_has_the_same_names_for_the_search_and_the_log(log):
    """Defect: the log's rows of an old path are redacted, and a mention of that path elsewhere is carried unseen."""
    say(log, ("migrate", None), ("write", EARLIER), ("move", EARLIER), ("move", ITEM, EARLIER), ("delete", ITEM),
        ("write", ITEM), ("write", STAYING))
    assert redacted_log.earlier_names(log, {ITEM}, {STAYING}) == {EARLIER}
    assert set(redact(log)) == {2, 3, 4, 5, 6}


def test_a_deleted_page_at_an_old_path_of_the_item_leaves_no_row_with_that_path(log):
    """Defect: a row of a page that nobody can tell from the item keeps the item's old path."""
    say(log, ("migrate", None), ("write", EARLIER), ("delete", EARLIER), ("write", EARLIER), ("move", EARLIER),
        ("move", ITEM, EARLIER))
    assert set(redact(log)) == {2, 3, 4, 5, 6}
