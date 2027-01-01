"""The look for text in what a governed SQL statement totals, in the worker's own class, against plain SQLite."""

from __future__ import annotations

import random
import sqlite3
import time
from contextlib import closing

import pytest

from evermatter.query_engine import sql_policy, sql_totals, sql_worker

pytestmark = pytest.mark.skipif(not sql_policy.STRICT_NAMES, reason="the SQL mode needs Python 3.12 or later")
NUMBERS = [1, None, 2.5, 9007199254740993, "12", " 7 ", "-1.5e2", ".5", "5.", "+3", 0.1, "0.2", "9007199254740993", "2.50"]
ELSEWHERE = ["1:30:00", "45 min", "abc", "1,5", "1 2", "0x10", "1_000", "inf", "nan", "1e", "-", ".", "٣", b"1"]
COLUMNS = ["id", "g", "x", "y"]


@pytest.fixture
def table(tmp_path):
    """Makes the file with the table ``t(id, g, x, y)`` over the values of ``x``, as the parent hands it over."""
    def make(values, declared=""):
        path = tmp_path / "copy.db"
        path.unlink(missing_ok=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("PRAGMA journal_mode=OFF")
            conn.execute("PRAGMA synchronous=OFF")  # a test waits for no disk
            conn.execute(f"CREATE TABLE t(id, g, x {declared}, y)")
            conn.executemany("INSERT INTO t VALUES (?, ?, ?, ?)", ((i, i % 3, x, i / 2) for i, x in enumerate(values)))
        return path
    return make


def plain(path, statement: str):
    """The result names and rows of plain SQLite, its error, or None for a statement that runs too long."""
    with closing(sqlite3.connect(path)) as conn:
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
        until = time.monotonic() + 0.2
        conn.set_progress_handler(lambda: time.monotonic() > until, 10_000)
        try:
            cursor = conn.execute(statement)
            return [column[0] for column in cursor.description], [list(row) for row in cursor]
        except sqlite3.Error as error:
            return None if "interrupted" in str(error) else str(error)


def job_of(path, statement: str, views=(), mode="execute") -> dict:
    return {"path": str(path), "statement": statement, "mode": mode, "tables": {"t": COLUMNS},
            "catalogue": {"t": COLUMNS}, "names": ["t", *(name for name, _ in views)], "unread": [], "shape": None,
            "beside": 0, "views": list(views), "row_cap": 5000, "reserve": 0, "result_bytes": 1 << 22,
            "temp_bytes": 1 << 24}


def reply(path, statement: str, views=(), mode="execute", cpu_ms=20_000):
    """What the worker replies to one statement."""
    return sql_worker._Worker().execute(job=job_of(path, statement, views, mode), cpu_ms=cpu_ms, wall_ms=20_000)


def run(path, statement: str, views=(), mode="execute"):
    """The result names and rows of the worker, or its refusal."""
    found = reply(path, statement, views, mode)
    if "refusal" in found:
        return found["refusal"]
    if mode == "explain":
        return [step["detail"] for step in found["answer"]["plan"]]
    return [column["name"] for column in found["answer"]["columns"]], found["answer"]["rows"]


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
    "SELECT count(DISTINCT k), sum(DISTINCT k), sum(DISTINCT k COLLATE nocase), sum(DISTINCT -k) FROM "
    "(SELECT '1e2' k UNION ALL SELECT '1E2' UNION ALL SELECT 100 UNION ALL SELECT 'x' WHERE 0)",
    # A name that is the text of a total, in each spelling of a name and of an alias.
    "SELECT [SUM(x)], `sum(x)`, s.\"sum(x)\" FROM (SELECT sum(x) FROM t) s",
    "SELECT id % 2 AS k, sum(x) AS 'sum(x)' FROM t GROUP BY k ORDER BY \"sum(x)\"",
    "SELECT id % 2 AS k, sum(x) 'Sum(x)' FROM t GROUP BY k ORDER BY [sum(x)]",
    "SELECT a.\"sum(x)\", b.\"sum(x)\" FROM (SELECT sum(x) FROM t) a, (SELECT id AS \"sum(x)\" FROM t) b",
    "SELECT \"\"\"sum(x)\"\" + 1\" FROM (SELECT \"sum(x)\" + 1 FROM (SELECT sum(x) FROM t))",
    "SELECT \"sum(x) * 2\" FROM (SELECT sum(x) * 2 FROM t)",
    'WITH "total (km)" AS (SELECT id, sum(x) FROM t GROUP BY id) SELECT * FROM "total (km)" ORDER BY "sum(x)", id',
    "SELECT t.id FROM t JOIN (SELECT id, sum(x) FROM t GROUP BY id) s ON s.\"sum(x)\" = t.x",
    "SELECT 'sum(x)' || sum(x), 'sum(x)' = 'sum(x)' FROM t",
    # The argument of a total, or a part of it, that is itself the name of a total.
    "SELECT g, 100.0 * \"count(*)\" / n AS pct FROM (SELECT g, count(*), sum(count(*)) OVER () AS n FROM t GROUP BY g) "
    "ORDER BY g",
    'SELECT "round(x, 1)", mean FROM (SELECT round(x, 1), avg(round(x, 1)) OVER () AS mean FROM t)',
    'SELECT "sum(x):1" FROM (SELECT sum(x), sum(x) FROM t)',
    "SELECT id 'sum(x)', (SELECT sum(x) FROM t) FROM t ORDER BY \"sum(x)\"",
    "SELECT * FROM (SELECT id, sum(x) FROM t GROUP BY id) NATURAL JOIN (SELECT id, sum(x) FROM t GROUP BY id)",
    'SELECT * FROM t JOIN ((SELECT sum(x) FROM t) JOIN (SELECT avg(x) FROM t)) ON "avg(x)" < "sum(x)"',
    # An ORDER BY term means an alias before a column.
    'SELECT sum(x), id FROM (SELECT id AS x, y AS id, sum(x) FROM t GROUP BY id) GROUP BY "sum(x)" '
    'ORDER BY (("sum(x)") COLLATE nocase) DESC LIMIT 2',
    'SELECT sum(x), id AS "sum(x)" FROM (SELECT id AS x, id, sum(x) FROM t GROUP BY id) GROUP BY id '
    'ORDER BY"sum(x)" DESC LIMIT 2',
    'SELECT sum(y), "sum(y)", id FROM (SELECT y, id, -sum(y) AS "sum(y)" FROM t GROUP BY id) GROUP BY id '
    'UNION SELECT 1, 2, 3 ORDER BY "sum(y)" LIMIT 2',
    "SELECT sum(x), sum((x)), sum(t.x) FROM t UNION SELECT 1, 2, 3 ORDER BY sum(x), sum((x)), sum(t.x)",
    # Equal totals with other spaces are one total, which decides the order of the groups.
    "SELECT v FROM (SELECT id AS v, sum (id % 3) AS z FROM t GROUP BY id ORDER BY sum(id % 3) DESC) GROUP BY z LIMIT 1",
    # A name that the scalar subquery does not have means the column of the statement around it.
    'SELECT id, (SELECT sum(x) FROM t HAVING "sum(x)" > 2) FROM (SELECT id, sum(x) FROM t GROUP BY id) ORDER BY id',
    # Spaces, literals and words of the grammar that end a result column.
    "SELECT sum \ufeff(x), avg \v\ufeff(x) FROM t",
    "SELECT * FROM (SELECT \ufeffsum(x)\n\v FROM t)",
    "SELECT hex(sum(x) || x'61'), sum(x)+1. b, sum(x)IN(1,2), sum(x)'k', sum(x) \"k\" FROM t",
    "SELECT x IS DISTINCT FROM sum(x), CASE WHEN sum(x) THEN 1 END, CASE WHEN sum(x) THEN 1 END end FROM t",
    "SELECT sum(x -- a\n + 1 -- b\n), sum(x) FILTER (WHERE x > 1 -- c\n) OVER () FROM t GROUP BY id",
    "WITH RECURSIVE r(n) AS (SELECT sum(id) FROM t UNION ALL SELECT n + 1 FROM r WHERE n < 80) SELECT sum(n) FROM r",
    # A window total with a filter of its own, whose argument SQLite computes for each row.
    "SELECT id, sum(x) FILTER (WHERE id > 2) OVER (ORDER BY id), avg(x) FILTER (WHERE id % 2) OVER w, "
    "total(x) FILTER (WHERE x IS NULL) OVER () FROM t WINDOW w AS (ORDER BY id ROWS 2 PRECEDING)",
    "SELECT \"sum(x) FILTER (WHERE id > 2) OVER ()\" FROM (SELECT sum(x) FILTER (WHERE id > 2) OVER () FROM t)",
    "SELECT id, sum(x) FILTER (WHERE id > (SELECT sum(id) FILTER (WHERE id < 3) OVER () FROM t LIMIT 1)) OVER () FROM t",
    "SELECT sum(sum(x)) FILTER (WHERE sum(id) > 3) OVER (ORDER BY id % 4) FROM t GROUP BY id % 4",
    *(["SELECT sum(x ORDER BY id DESC) FROM t"] if sqlite3.sqlite_version_info >= (3, 44) else []),
])
def test_a_checked_statement_answers_as_sqlite_does_over_numbers(table, statement):
    path = table(NUMBERS)
    expected = plain(path, statement)
    assert type(expected) is tuple and run(path, statement) == expected
    steps = {row[3] for row in plain(path, "EXPLAIN QUERY PLAN " + statement)[1]}
    assert set(run(path, statement, mode="explain")) == steps


class Statements:
    """Random statements over ``t`` that nest totals and quote the names of their results."""

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)
        self.pick = self.random.choice

    def often(self, share: float) -> bool:
        return self.random.random() < share

    def quoted(self, name: str) -> str:
        name = name.swapcase() if self.often(0.1) and "'" not in name else name
        return "`" + name.replace("`", "``") + "`" if self.often(0.2) else '"' + name.replace('"', '""') + '"'

    def value(self, names: list[str], depth: int) -> str:
        if self.often(0.65):
            return self.pick(names)
        if depth < 3 and self.often(0.2):
            return f"({self.select(depth + 1, names, width=1)[0]})"
        left, right = self.value(names, depth + 1), self.value(names, depth + 1)
        return self.pick([f"{left} - {right}", f"{left} > {right}", f"round({left}, 1)", f"coalesce({left}, 0)",
                          f"CASE WHEN {left} THEN {right} END", "2"])

    def total(self, names: list[str], depth: int, window: bool = True) -> str:
        call = f"{self.pick(['sum', 'avg', 'total', 'SUM ', 'count'])}({self.pick(['', '', 'DISTINCT '])}" \
               f"{self.value(names, depth)})"
        call += f" FILTER (WHERE {self.value(names, depth)})" if self.often(0.2) else ""
        return call + (f" OVER (ORDER BY {self.value(names, depth)})" if window and self.often(0.2) else "")

    def result(self, names: list[str], depth: int) -> str:
        if self.often(0.3):
            return self.value(names, depth)
        total = self.total(names, depth)
        return self.pick([total, total, total, f"{total} * 1.5", f"{total} IS NOT NULL", f"{total} ISNULL",
                          f"CASE WHEN {total} > 1 THEN 1 ELSE {total} END",
                          f"sum({self.total(names, depth, False)}) OVER ()"])

    def source(self, depth: int) -> tuple[str, list[str]]:
        if depth > 2 or self.often(0.35):
            return "t", ["id", "g", "x", "y", "t.x"]
        inner, names = self.select(depth + 1)
        if self.often(0.2):
            inner = f"WITH c{depth} AS ({inner}) SELECT * FROM c{depth}"
        return f"({inner}) s{depth}", [*map(self.quoted, names), f"s{depth}.{self.quoted(names[0])}"]

    def select(self, depth: int = 0, around: tuple | list = (), width: int | None = None) -> tuple[str, list[str]]:
        """A statement and its result names. ``around`` has the names of the statements around it."""
        source, names = self.source(depth)
        results, called = [], []
        for _ in range(width or self.random.randint(1, 3)):
            result = self.result(names, depth)
            alias = self.pick(["k", "sum(x)", "total (km)"]) if self.often(0.2) else None
            results.append(result if alias is None else f"{result}{self.pick([' AS ', ' '])}" + self.pick(
                [self.quoted(alias), f"'{alias}'"]))
            called.append(alias or result.rpartition(".")[2].strip('`"') if result in names else alias or result)
        names = [*names, *around]
        statement = f"SELECT {', '.join(results)}{self.pick(['', ' /* ) */'])} FROM {source}"
        statement += f" WHERE {self.value(names, depth)}" if self.often(0.2) else ""
        statement += f" GROUP BY {self.pick(names)}" if self.often(0.4) else ""
        statement += f" UNION SELECT {', '.join('x' for _ in results)} FROM t" if width is None and self.often(0.1) else ""
        if self.often(0.4):
            name = self.quoted(self.pick(called))
            statement += f" ORDER BY {self.pick([name, name, f'({name})', self.pick(names), self.pick(results), '1'])}"
        return statement, called


def test_random_statements_over_numbers_answer_as_sqlite_does(table):
    """No statement over numbers is refused, and each keeps its names, values and order of rows."""
    path, statements = table([1, None, 2.5, "12", " 7 ", "-1.5e2", 3, "4", 0]), Statements(20261227)
    compared = 0
    until = time.monotonic() + 30  # a slow machine compares fewer
    while compared < 1500 and time.monotonic() < until:
        statement, _ = statements.select()
        expected = plain(path, statement) if len(statement) < 1500 else None
        if type(expected) is not tuple or not sql_totals.names_a_total([statement]):
            continue
        assert run(path, statement) == expected, statement
        compared += 1
    assert compared > 100


def test_a_statement_at_its_bounds_still_runs(table):
    """The look runs the caller's own text, so it takes nothing of the bounds on nesting, length and program."""
    path = table([1, 2.5])
    deep = "SELECT sum(x" + " + id" * 197 + ") FROM t"
    long = "SELECT " + ", ".join(['sum(x) AS "a total of x", avg(id)'] * 900) + " FROM t"
    wide = "SELECT " + ", ".join(f"sum(x{' + id' * 90} + {n})" for n in range(60)) + " FROM t"
    large = f"WITH c AS NOT MATERIALIZED ({wide}) " + " UNION ALL ".join(["SELECT * FROM c"] * 3)
    for statement in (deep, long, large):
        with closing(sqlite3.connect(path)) as conn:
            sql_policy.apply_limits(conn, sql_policy.STATEMENT_LIMITS)
            steps = len(conn.execute("EXPLAIN " + statement).fetchall())
        assert run(path, statement) == plain(path, statement)
    assert steps > sql_policy.STATEMENT_OPS * 0.6


def test_a_sum_past_the_integer_range_stays_sqlites_own_error(table):
    refusal = run(table([2 ** 62, 2 ** 62]), "SELECT sum(x) FROM t")
    assert refusal["expected"] == "integer overflow"
    path = table([2 ** 62, 2 ** 62, 0.5])
    assert run(path, "SELECT sum(x) FROM t") == plain(path, "SELECT sum(x) FROM t")


@pytest.mark.parametrize("value", ELSEWHERE)
@pytest.mark.parametrize("statement", [
    "SELECT sum(x) FROM t", "SELECT avg(DISTINCT x) FROM t", "SELECT total(x) OVER (ORDER BY id) FROM t",
    "SELECT 1 FROM t GROUP BY id HAVING sum(x) > 5", 'SELECT "sum"(x) FROM t', "SELECT sum(coalesce(x, 0)) FROM t",
    "SELECT sum((SELECT x)) FROM t", "SELECT sum(y) FROM (SELECT x AS y FROM t)",
    "SELECT sum \v(x) FROM t", "SELECT sum\n\v(x) FROM t",
    "SELECT sum \ufeff(x) FROM t",
])
def test_one_text_that_is_no_number_stops_every_kind_of_total(table, statement, value):
    assert "text that is not a number" in run(table([1, value, 2]), statement)["expected"]


@pytest.mark.parametrize("declared", ["", "TEXT", "INTEGER", "REAL", "NUMERIC", "BLOB", "TEXT COLLATE NOCASE"])
@pytest.mark.parametrize(("value", "answers"), [
    (b"12", False), (None, True), ("12", True), ("2.5", True), (" 1.5e1 ", True), ("12 min", False), (7, True), (-0.5, True),
], ids=["bytes", "null", "digits", "decimal-digits", "spaced-digits", "text", "integer", "float"])
def test_the_look_holds_for_each_kind_of_value_and_declared_type(table, declared, value, answers):
    """SQLite converts a stored value to its column's type before a total reads it."""
    path = table([1, value, 2], declared)
    for statement in ("SELECT sum(x), avg(x), total(x) FROM t", "SELECT sum(coalesce(x, 0)) FROM t", "SELECT sum((SELECT x)) FROM t"):
        found = run(path, statement)
        assert found == plain(path, statement) if answers else "text that is not a number" in found["expected"]


@pytest.mark.parametrize(("statement", "rows"), [
    # Each of these came back wrong, or was refused, while the check rewrote the caller's statement.
    ("SELECT sum(DISTINCT k) FROM (SELECT '5' COLLATE RTRIM AS k UNION ALL SELECT '5 ')", [[5]]),
    ("SELECT CAST(5 AS total(10))", [[5]]),
    ("WITH c(x, z) AS (VALUES (1, 9), (2, 8)) SELECT sum(x), z AS \"sum(x)\" FROM c GROUP BY x HAVING \"sum(x)\" = 8", [[2, 8]]),
    ("WITH c(x, z) AS (VALUES (1, 9), (2, 8)) SELECT *, sum(x), z AS \"sum(x)\" FROM c GROUP BY x ORDER BY \"sum(x)\" LIMIT 1",
     [[2, 8, 2, 8]]),
    ("WITH c(end) AS (VALUES (7)) SELECT count(*) FROM (SELECT CASE WHEN sum(end) THEN 1 END FROM c) "
     "NATURAL JOIN (SELECT 2 AS \"CASE WHEN sum(end) THEN 1 END\")", [[0]]),
    ("SELECT sum(x) FILTER (WHERE x <> 'unknown') FROM t", [[19]]),
    ("SELECT sum(x) FILTER (WHERE x <> 'unknown') OVER 'w' FROM t WINDOW 'w' AS () LIMIT 1", [[19]]),
    ("SELECT id, sum(x) OVER (ORDER BY id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) FROM t WHERE id < 2",
     [[0, None], [1, 12]]),
])
def test_the_answer_is_always_that_of_the_callers_own_statement(table, statement, rows):
    path = table(["12", "unknown", "7"])
    assert run(path, statement)[1] == rows == plain(path, statement)[1]


@pytest.mark.parametrize("statement", [
    "SELECT id, sum(x) FILTER (WHERE id > 5) OVER (ORDER BY id) FROM t",
    "SELECT id, sum(x) OVER (ORDER BY id) FROM t WHERE 'filter' = 'filter'",
    "SELECT id, sum(x) OVER (ORDER BY id ROWS BETWEEN 2 PRECEDING AND 1 PRECEDING) FROM t",
    "SELECT id, total(x) OVER (ORDER BY id ROWS BETWEEN 1 FOLLOWING AND 2 FOLLOWING) FROM t",
    "SELECT id, sum(x) OVER (ORDER BY id ROWS UNBOUNDED PRECEDING EXCLUDE CURRENT ROW) FROM t",
])
def test_a_window_that_can_be_empty_is_answered_with_a_note(table, statement):
    """Python's window functions end the process on such a frame, so the reply says that nobody looked."""
    path = table([1, "45 min", 2])
    assert run(path, statement) == plain(path, statement)
    assert reply(path, statement)["answer"]["note"] == sql_totals.UNCHECKED


FRAMES = [f"{unit} {frame}" for unit in ("ROWS", "RANGE", "GROUPS") for frame in (
    "UNBOUNDED PRECEDING", "2 PRECEDING", "0 PRECEDING", *(
        f"BETWEEN {start} AND {end}" for start in ("UNBOUNDED  PRECEDING", "2 PRECEDING", "CURRENT ROW")
        for end in ("CURRENT ROW", "1 FOLLOWING", "UNBOUNDED FOLLOWING")))]


@pytest.mark.parametrize("window", ["()", "(ORDER BY id)", "(PARTITION BY g ORDER BY id)",
                                    *(f"(ORDER BY id {frame})" for frame in FRAMES)])
def test_a_window_that_holds_its_current_row_is_looked_at(table, window):
    """Such a frame is never empty, so Python's window functions can run it."""
    statement = f"SELECT id, sum(x) OVER {window}, avg(y) OVER {window} FROM t"
    path = table([1, "4", None, 2.5])
    assert run(path, statement) == plain(path, statement) and "note" not in reply(path, statement)["answer"]
    assert "text that is not a number" in run(table([1, "45 min", 2]), statement)["expected"]


@pytest.mark.parametrize("blank", ["", "  "])
def test_an_average_refuses_a_blank_text_and_a_sum_does_not(table, blank):
    """A person leaves a cell blank. SQLite would count it as 0, which lowers an average and leaves a sum as it is."""
    path = table([4, blank, None, 8])
    assert run(path, "SELECT sum(x), total(x) FROM t")[1] == [[12, 12.0]]
    refusal = run(path, "SELECT avg(x) FROM t")
    assert "blank text" in refusal["expected"] and "avg(nullif(trim(<column>), ''))" in refusal["repair"]
    assert run(path, "SELECT avg(nullif(trim(x), '')) FROM t")[1] == [[6.0]]


@pytest.mark.parametrize(("statement", "named"), [
    ("SELECT count(*), avg(id), total(y), avg(x), sum(id) FROM t", "avg"), ("SELECT Sum( x ) FROM t", "sum"),
    ("SELECT id FROM t GROUP BY id HAVING total(t.x) > 0", "total"),
    ("WITH c(x) AS (VALUES ('1:30:00')) SELECT CAST(SUM(x) AS MATERIALIZED(10)) FROM c", "sum"),
])
def test_a_refusal_names_the_kind_of_total_that_failed_and_its_repair(table, statement, named):
    refusal = run(table([1, "45 min", 2]), statement)
    assert (refusal["code"], refusal["expected"]) == (
        "QUERY_SQL_INVALID",
        f"{named}() in this statement reads text that is not a number, such as a time or an amount with its unit")
    assert refusal["repair"].startswith("Read the distinct values of the column first") and "CAST" in refusal["repair"]


def test_a_total_inside_a_view_is_looked_at_and_nothing_of_the_view_shows(table):
    """The reader may not be allowed to read the view's statement."""
    views = [("used", "SELECT g, sum(x) FROM t GROUP BY g"), ("top", 'SELECT "sum(x)" AS best, g FROM used')]
    for statement in ("SELECT * FROM used", "SELECT best FROM top"):
        refusal = run(table([1, "45 min", 2]), statement, views)
        assert refusal["expected"].startswith("sum() in a saved view behind this statement reads text")
        assert refusal["repair"].startswith("Repair that view. ")
        assert "used" not in str(refusal) and "sum(x)" not in str(refusal)
    path = table([1, "45", 2])
    assert run(path, "SELECT best FROM top ORDER BY g", views)[1] == [[1], [45], [2]]


LOOKS = ["SELECT sum(x) FROM t r WHERE (SELECT total(y) FROM t i WHERE i.id = r.id AND i.id < 2) = 0",
         "WITH d AS (SELECT x, (SELECT total(y) FROM t i WHERE i.id = r.id AND i.id < 2) AS y FROM t r) "
         "SELECT avg(x), count(*) FROM d WHERE y < 7",
         "SELECT sum(x) FROM t WHERE (SELECT sum(k) FROM (SELECT 0.1 AS k UNION ALL SELECT 0.2 UNION ALL SELECT 0.3)) <= 0.6"]


@pytest.mark.parametrize("statement", LOOKS, ids=["total-of-nothing", "in-a-table-expression", "rounding"])
def test_a_look_that_read_other_rows_than_the_answer_says_so(table, statement):
    """Python's total over no row is NULL and SQLite's is 0.0, so a condition can hide the text from the look."""
    path = table([12, 7, 30, "45 min"])
    found = reply(path, statement)
    if "refusal" in found:
        assert "text that is not a number" in found["refusal"]["expected"]
    else:
        assert found["answer"]["note"] == sql_totals.UNCHECKED
        assert found["answer"]["rows"] == plain(path, statement)[1]


@pytest.mark.parametrize("statement", [
    "SELECT g, sum(x) FROM t GROUP BY g", "SELECT sum(x), total(x), avg(x) FROM t", "SELECT g, sum(x) || ' EUR' FROM t GROUP BY g",
    "SELECT sum(x - (SELECT avg(x) FROM t)) FROM t", "SELECT sum(id + 0) || ' EUR', sum(CASE id WHEN 1 THEN '' ELSE id END) || '' FROM t",
    "SELECT id, sum(x) OVER (ORDER BY id), avg(x) OVER (ORDER BY id ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) FROM t",
])
def test_amounts_that_balance_to_zero_need_no_note(table, statement):
    """Defect: the look rounded in its own way, so a settled account came back as not checked."""
    draw = random.Random(7)
    for _ in range(20):
        amounts = [round(draw.uniform(-500, 500), 2) for _ in range(18)] + [0, 0, 0, 0, 0, 0, 0, 12, "0.1"]
        path = table([*amounts, *(-float(amount) for amount in amounts)])
        assert run(path, statement) == plain(path, statement) and "note" not in reply(path, statement)["answer"]


def test_the_note_names_a_search_that_finds_the_text(table):
    """The distinct values of a long column stop at the row limit, so the text could stay out of sight."""
    found = ["45 min", "1:30:00", "unknown", "<5", "8-10", "2026-01-02", "1.234.567", "5-", "-", " "]
    path = table([*(f"{n / 100:.2f}" for n in range(6000)), -3, 0.5, None, "-7", *found])
    search = sql_totals.UNCHECKED.partition("SELECT DISTINCT <column> ... ")[2].rstrip(".").replace("<column>", "x")
    assert run(path, f"SELECT DISTINCT x FROM t {search}")[1] == [[text] for text in found]


def test_a_total_over_no_row_needs_no_note(table):
    path = table([1, 2])
    for statement in ("SELECT total(x) FROM t WHERE id > 9", "SELECT sum(y), avg(y) FROM t",
                      "SELECT id, (SELECT total(x) FROM t i WHERE i.id > r.id) FROM t r"):
        assert run(path, statement) == plain(path, statement) and "note" not in reply(path, statement)["answer"]


def test_a_look_that_runs_out_of_time_leaves_the_answer_with_a_note(table, monkeypatch):
    """Defect: the look used up the time of a statement that was answered before."""
    path = table([1] * 300)
    statement = "SELECT a.id, sum(b.y) FROM t a JOIN t b ON b.id <= a.id GROUP BY a.id"
    monkeypatch.setattr(sql_worker, "LOOK_SHARE", 0)
    found = reply(path, statement)
    assert found["answer"]["note"] == sql_totals.UNCHECKED and found["answer"]["rows"] == plain(path, statement)[1]


def test_the_look_keeps_to_its_share_of_the_time(table):
    """Defect: the clock was read so rarely that the look took more than twice its share."""
    path = table(["12.50"] * 60_000)
    clock = sql_worker._Clock(30, 60_000)
    job = job_of(path, "SELECT sum(x), avg(x), total(x), sum(x), avg(x), total(x) FROM t")
    assert sql_worker._Worker()._look(job, clock, [job["statement"]]) is None
    assert clock.used_ms() < 75


def test_a_statement_that_runs_out_of_time_itself_is_refused_for_its_cost(table):
    assert reply(table([1] * 200), "SELECT sum(a.id) FROM t a, t b, t c, t d", cpu_ms=50)["refusal"]["kind"] == "cost"


@pytest.mark.parametrize(("name", "named"), [("summary", False), ("consumption", False), ("total_price", False), ("Total", True)])
def test_only_the_whole_name_of_a_total_costs_a_second_run(name, named):
    assert sql_totals.names_a_total([f"SELECT count(*) AS {name} FROM t"]) is named
