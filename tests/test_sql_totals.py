"""The check around what a governed SQL statement totals, against SQLite's own aggregates."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from evermatter.query_engine import sql_totals

NUMBERS = [1, None, 2.5, 9007199254740993, "12", " 7 ", "-1.5e2", ".5", "5.", "+3", 0.1, "0.2", "9007199254740993"]
ELSEWHERE = ["1:30:00", "45 min", "abc", "", " ", "1,5", "1 2", "0x10", "1_000", "inf", "nan", "1e", "-", ".", "٣", b"1"]


def run(statement: str, values, *, checked: bool, held=()):
    """The labels and rows of ``statement`` over a table ``t(id, x)``, or None when the check stopped it."""
    guard = sql_totals.Guard([statement], held)
    met = []

    def check(value):
        if not sql_totals.is_number(value):
            met.append(value)
            raise ValueError
        return value

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE t(id, x)")
        conn.executemany("INSERT INTO t VALUES (?, ?)", enumerate(values))
        conn.create_function(guard.name, 1, check, deterministic=True)
        sent = guard.around(statement) if checked else statement
        assert not checked or guard.calls
        try:
            cursor = conn.execute(sent)
            rows = cursor.fetchall()
        except sqlite3.OperationalError:
            assert met, sent
            return None
        return [guard.label(column[0]) for column in cursor.description], rows


@pytest.mark.parametrize("statement", [
    "SELECT sum(x), avg(x), total(x) FROM t",
    "SELECT sum(x), avg(x), total(x) FROM t WHERE 0",
    "SELECT SUM ( DISTINCT x ), avg(ALL x), sum(DISTINCT(x)) FROM t",
    "SELECT id % 3, sum(x) FROM t GROUP BY id % 3 HAVING sum(x) > 0 ORDER BY sum(x) DESC",
    "SELECT total(x) FILTER (WHERE id > 99), sum(x) FILTER (WHERE id < 3) FROM t",
    "SELECT id, total(x) OVER (ORDER BY id ROWS BETWEEN 2 PRECEDING AND 1 PRECEDING) FROM t",
    "SELECT id, sum(x) OVER w, avg(x) OVER w FROM t WINDOW w AS (ORDER BY id ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING)",
    "SELECT sum(x -- the ) of a comment\n), /* sum( */ sum(x) FROM t",
    'SELECT "sum"(x), [sum](x), `sum`(x) FROM t',
    "SELECT ')sum(x)' || sum(x), sum((SELECT sum(x) FROM t) + id) FROM t",
    'SELECT "sum(x)" + 1 FROM (SELECT sum(x) FROM t)',
    "WITH total(x) AS (SELECT x FROM t), sum(x) AS NOT MATERIALIZED (SELECT 1) SELECT sum(x) AS s, total(x) FROM total",
    "SELECT max(x), sum(coalesce(x, 0)), count(*) AS sum FROM t",
    *(["SELECT sum(x ORDER BY id DESC) FROM t"] if sqlite3.sqlite_version_info >= (3, 44) else []),
])
def test_a_checked_statement_answers_as_sqlite_does_over_numbers(statement):
    assert run(statement, NUMBERS, checked=True) == run(statement, NUMBERS, checked=False)


def test_a_sum_past_the_integer_range_stays_sqlites_own_error():
    statement = "SELECT sum(x) FROM t"
    with pytest.raises(AssertionError):  # `run` met no text, so the error is SQLite's
        run(statement, [2 ** 62, 2 ** 62], checked=True)
    assert run(statement, [2 ** 62, 2 ** 62, 0.5], checked=True) == run(statement, [2 ** 62, 2 ** 62, 0.5], checked=False)


@pytest.mark.parametrize("value", ELSEWHERE)
@pytest.mark.parametrize("statement", [
    "SELECT sum(x) FROM t", "SELECT avg(DISTINCT x) FROM t", "SELECT total(x) OVER (ORDER BY id) FROM t",
    "SELECT 1 FROM t GROUP BY id HAVING sum(x) > 5", 'SELECT "sum"(x) FROM t',
    "SELECT sum(y) FROM (SELECT x AS y FROM t)",
])
def test_one_text_that_is_no_number_stops_every_kind_of_total(statement, value):
    assert run(statement, [1, value, 2], checked=True) is None


def test_a_statement_that_totals_nothing_and_a_declared_name_stay_as_they_are():
    statement = 'SELECT "sum(x)", \'sum(x)\', sum FROM t -- sum(x)'
    guard = sql_totals.Guard([statement], {"Sum(x)"})
    assert guard.around(statement) == statement and not guard.calls


def test_the_check_takes_a_name_that_no_statement_holds():
    statement = "SELECT sum(x) AS __is_number_ FROM t"
    guard = sql_totals.Guard([statement], ())
    assert guard.name not in statement and guard.label(guard.around(statement)) == statement
