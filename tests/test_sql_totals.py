"""The check around what a governed SQL statement totals, against SQLite's own aggregates."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from evermatter.query_engine import sql_totals

NUMBERS = [1, None, 2.5, 9007199254740993, "12", " 7 ", "-1.5e2", ".5", "5.", "+3", 0.1, "0.2", "9007199254740993"]
ELSEWHERE = ["1:30:00", "45 min", "abc", "1,5", "1 2", "0x10", "1_000", "inf", "nan", "1e", "-", ".", "٣", b"1"]


def run(statement: str, values, *, checked: bool, held=()):
    """The labels and rows of ``statement`` over a table ``t(id, x)``, or None when the check stopped it."""
    guard = sql_totals.Guard([statement], held)
    met = []

    def check(value, blank_too=0):
        try:
            return sql_totals.checked(value, bool(blank_too))
        except ValueError:
            met.append(value)
            raise

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE t(id, x)")
        conn.executemany("INSERT INTO t VALUES (?, ?)", enumerate(values))
        conn.create_function(guard.name, -1, check, deterministic=True)
        sent = guard.sent[0] if checked else statement
        assert not checked or guard.calls
        try:
            cursor = conn.execute(sent)
            rows = cursor.fetchall()
        except sqlite3.OperationalError:
            assert met, sent
            return None
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sent)]
        assert not any(guard.name in guard.label(step) for step in plan)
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
    # A name that quotes the text of a total, in each spelling of a name and of an alias.
    "SELECT [SUM(x)], `sum(x)`, s.\"sum(x)\" FROM (SELECT sum(x) FROM t) s",
    "SELECT id % 2 AS k, sum(x) AS 'sum(x)' FROM t GROUP BY k ORDER BY \"sum(x)\"",
    "SELECT id % 2 AS k, sum(x) 'Sum(x)' FROM t GROUP BY k ORDER BY [sum(x)]",
    "SELECT a.\"sum(x)\", b.\"sum(x)\" FROM (SELECT sum(x) FROM t) a, (SELECT id AS \"sum(x)\" FROM t) b",
    "SELECT \"\"\"sum(x)\"\" + 1\" FROM (SELECT \"sum(x)\" + 1 FROM (SELECT sum(x) FROM t))",
    "SELECT \"sum(x) * 2\" FROM (SELECT sum(x) * 2 FROM t)",
    'WITH "total (km)" AS (SELECT id, sum(x) FROM t GROUP BY id) SELECT * FROM "total (km)" ORDER BY "sum(x)", id',
    "SELECT t.id FROM t JOIN (SELECT id, sum(x) FROM t GROUP BY id) s ON s.\"sum(x)\" = t.x",
    "SELECT 'sum(x)' || sum(x), 'sum(x)' = 'sum(x)' FROM t",
    # A window total with a filter of its own, whose argument SQLite computes for each row.
    "SELECT id, sum(x) FILTER (WHERE id > 2) OVER (ORDER BY id), avg(x) FILTER (WHERE id % 2) OVER w, "
    "total(x) FILTER (WHERE x IS NULL) OVER () FROM t WINDOW w AS (ORDER BY id ROWS 2 PRECEDING)",
    "SELECT \"sum(x) FILTER (WHERE id > 2) OVER ()\" FROM (SELECT sum(x) FILTER (WHERE id > 2) OVER () FROM t)",
    "SELECT id, sum(x) FILTER (WHERE id > (SELECT sum(id) FILTER (WHERE id < 3) OVER () FROM t LIMIT 1)) OVER () FROM t",
    "SELECT sum(sum(x)) FILTER (WHERE sum(id) > 3) OVER (ORDER BY id % 4) FROM t GROUP BY id % 4",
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


@pytest.mark.parametrize(("statement", "rows"), [
    ("SELECT id, sum(x) FILTER (WHERE x <> 'unknown') OVER (ORDER BY id) FROM t", [(0, 12.0), (1, 12.0), (2, 19.0)]),
    ("SELECT sum(x) FILTER (WHERE x <> 'unknown') FROM t", [(19.0,)]),
])
def test_text_that_a_totals_own_filter_leaves_out_is_not_read(statement, rows):
    assert run(statement, ["12", "unknown", "7"], checked=True)[1] == rows
    assert run(statement.replace("<> 'unknown'", "<> '7'"), ["12", "unknown", "7"], checked=True) is None


@pytest.mark.parametrize("blank", ["", " ", "\t\n"])
def test_a_blank_text_is_no_part_of_a_sum_and_stops_an_average(blank):
    exact = 9007199254740993
    assert run("SELECT sum(x), total(x) FROM t", [exact, blank], checked=True)[1] == [(exact, float(exact))]
    assert run("SELECT avg(x) FROM t", [1, blank], checked=True) is None


def test_a_statement_that_totals_nothing_and_a_held_name_stay_as_they_are():
    for statement in ('SELECT "sum(x)", \'sum(x)\', sum FROM t -- sum(x)', 'SELECT id FROM "Total (km)"'):
        guard = sql_totals.Guard([statement], ())
        assert guard.sent == [statement] and not guard.calls
    guard = sql_totals.Guard(['SELECT sum(x) FROM "sum(x)"'], {"Sum(x)"})
    assert guard.sent[0].endswith('FROM "sum(x)"') and guard.calls == 1


def test_a_name_of_a_view_changes_in_the_statement_that_reads_it():
    guard = sql_totals.Guard(['SELECT "sum(x)" FROM v', "SELECT sum(x) FROM t"], {"v", "t"})
    statement, view = guard.sent
    assert view.removeprefix("SELECT ").removesuffix(" FROM t") == statement.split('"')[1]


@pytest.mark.parametrize("text", ["__is_number" + "_" * 250, "__IS_NUMBER0", "[" * 1500 + "(", '"' * 1500 + "("])
def test_the_check_takes_a_short_name_that_no_statement_holds(text):
    statement = 'SELECT sum(x) AS "' + text.replace('"', '""') + '" FROM t'
    guard = sql_totals.Guard([statement], ())
    assert guard.name not in statement.lower() and len(guard.name) < 20 and guard.label(guard.sent[0]) == statement
