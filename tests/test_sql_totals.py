"""The check around what a governed SQL statement totals, in the worker's own class, against plain SQLite."""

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


def run(path, statement: str, views=(), mode="execute"):
    """The result names and rows of the worker, or its refusal."""
    job = {"path": str(path), "statement": statement, "mode": mode, "tables": {"t": COLUMNS},
           "catalogue": {"t": COLUMNS}, "names": ["t", *(name for name, _ in views)], "unread": [], "shape": None,
           "beside": 0, "views": list(views), "row_cap": 5000, "reserve": 0, "result_bytes": 1 << 22,
           "temp_bytes": 1 << 24}
    reply = sql_worker._Worker().execute(job=job, cpu_ms=20_000, wall_ms=20_000)
    if "refusal" in reply:
        return reply["refusal"]
    if mode == "explain":
        return [step["detail"] for step in reply["answer"]["plan"]]
    return [column["name"] for column in reply["answer"]["columns"]], reply["answer"]["rows"]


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
    """The names, the values and, under an ORDER BY of the statement's own, the order. A refusal is no such answer."""
    path, statements = table([1, None, 2.5, "12", " 7 ", "-1.5e2", 3, "4", 0]), Statements(20261227)
    compared = unclear = 0
    until = time.monotonic() + 30  # a slow machine compares fewer
    while compared < 1500 and time.monotonic() < until:
        statement, _ = statements.select()
        expected = plain(path, statement) if len(statement) < 1500 else None
        if type(expected) is not tuple or not sql_totals.Guard([statement]).calls:
            continue
        found = run(path, statement)
        if type(found) is dict and "can mean a total beside it" in found["expected"]:
            unclear += 1
            continue
        if type(found) is tuple and " ORDER BY " not in statement.rpartition(")")[2]:
            assert sorted(map(repr, found[1])) == sorted(map(repr, expected[1])), statement
            found, expected = found[0], expected[0]
        assert found == expected, statement
        compared += 1
    assert compared > 100 and unclear * 100 <= compared


#: SQLite's own list of its keywords (`sqlite3_keyword_name`).
KEYWORDS = """abort action add after all alter always analyze and as asc attach autoincrement before begin between by
cascade case cast check collate column commit conflict constraint create cross current current_date current_time
current_timestamp database default deferrable deferred delete desc detach distinct do drop each else end escape except
exclude exclusive exists explain fail filter first following for foreign from full generated glob group groups having if
ignore immediate in index indexed initially inner insert instead intersect into is isnull join key last left like limit
match materialized natural no not nothing notnull null nulls of offset on or order others outer over partition plan
pragma preceding primary query raise range recursive references regexp reindex release rename replace restrict returning
right rollback row rows savepoint select set table temp temporary then ties to transaction trigger unbounded union unique
update using vacuum values view virtual when where window with without""".split()


@pytest.mark.parametrize("form", [
    "SELECT sum(x) {} FROM t", "SELECT sum(x) {} id FROM t", "SELECT id {}, sum(x) FROM t", "SELECT sum(x) + {} FROM k",
    "SELECT sum(x) + k.{} FROM k", "SELECT {}, sum(x) FROM k", "SELECT {} {}, sum(x) FROM k", "SELECT sum(x), k.{} v FROM k",
    "SELECT sum(x) OVER {} FROM t WINDOW {} AS (ORDER BY id)", "SELECT CASE WHEN sum(x) THEN 1 END {} FROM t",
    "SELECT sum(x) + {} v FROM k", "SELECT sum(x) NOT {} FROM t", "SELECT 1 FROM k {}, (SELECT sum(x) FROM t)",
])
def test_no_word_of_the_grammar_is_misread_beside_a_total(table, form):
    """A word can be a keyword here and a name there. The check then answers as SQLite does, or refuses."""
    path, answered, refused = table([1, 2.5]), set(), set()
    for word in KEYWORDS:
        cte = f'WITH k("{word}", x) AS (SELECT id, x FROM t) ' if " k" in form else ""
        statement = cte + form.replace("{}", word)
        expected = plain(path, statement)
        if type(expected) is tuple:
            found = run(path, statement)
            assert found == expected or type(found) is dict, statement
            (answered if found == expected else refused).add(word)
    assert answered
    # The SQL mode allows no current date, with the check or without it.
    assert refused <= {"current_date", "current_time", "current_timestamp"}


def test_a_statement_at_its_bounds_has_room_for_the_check(table):
    """The bounds on nesting, length and program hold for the caller's own statement."""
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
    (b"12", False), (None, True), ("12", True), ("2.5", True), (" 1.5e1 ", True), ("", True), ("12 min", False), (7, True), (-0.5, True),
], ids=["bytes", "null", "digits", "decimal-digits", "spaced-digits", "blank", "text", "integer", "float"])
def test_the_check_holds_for_each_kind_of_value_and_declared_type(table, declared, value, answers):
    """SQLite converts a stored value to its column's type, and a comparison may convert it again."""
    path = table([1, value, 2], declared)
    for statement in ("SELECT sum(x), avg(x), total(x) FROM t", "SELECT sum((x)) FROM t", "SELECT sum(coalesce(x, 0)) FROM t",
                      "SELECT sum((SELECT x)) FROM t"):
        found = run(path, statement)
        if not answers:
            assert "text that is not a number" in found["expected"]
        else:
            assert found == plain(path, statement.replace("(x)", "(nullif(x, ''))"))[1:] or \
                   found[1] == plain(path, statement.replace("x", "nullif(x, '')"))[1]


@pytest.mark.parametrize(("statement", "rows"), [
    ("SELECT id, sum(x) FILTER (WHERE x <> 'unknown') OVER (ORDER BY id) FROM t", [[0, 12], [1, 12], [2, 19]]),
    ("SELECT sum(x) FILTER (WHERE x <> 'unknown') FROM t", [[19]]),
])
def test_text_that_a_totals_own_filter_leaves_out_is_not_read(table, statement, rows):
    path = table(["12", "unknown", "7"])
    assert run(path, statement)[1] == rows
    assert "sum(x) FILTER" in run(path, statement.replace("<> 'unknown'", "<> '7'"))["expected"]


@pytest.mark.parametrize("blank", ["", " ", "\t\n"])
def test_each_total_skips_a_blank_text(table, blank):
    """A person leaves a cell blank. Read as 0 it would lower an average, and as 0.0 it would round an integer sum."""
    statement = "SELECT sum(x), avg(x), total(x), sum(coalesce(x, 0)), avg(x) FILTER (WHERE id < 9) OVER () FROM t"
    exact = 9007199254740993
    assert run(table([exact, blank]), statement.replace(" OVER ()", ""))[1] == [
        [exact, float(exact), float(exact), exact, float(exact)]]
    assert run(table([4, blank, None, 8]), "SELECT sum(x), avg(x), total(x) FROM t")[1] == [[12, 6.0, 12.0]]
    assert run(table([blank, blank]), "SELECT sum(x), avg(x), total(x), avg(x) OVER (ORDER BY id) FROM t LIMIT 1"
               .replace("sum(x), avg(x), total(x)", "sum(x) OVER (), avg(x) OVER (), total(x) OVER ()"))[1] == [
        [None, None, 0.0, None]]
    assert run(table([blank, blank]), "SELECT sum(x), avg(x), total(x) FROM t")[1] == [[None, None, 0.0]]


@pytest.mark.parametrize(("statement", "named"), [
    ("SELECT Sum( x ) FROM t", "Sum( x )"),
    ("SELECT count(*), avg(id), total(y), avg(x), sum(id) FROM t", "avg(x)"),
    ("SELECT sum(DISTINCT x) FROM t", "sum(DISTINCT x)"),
    ("SELECT sum(x) FILTER (WHERE id = 0), sum(x) FILTER (WHERE id = 1) FROM t", "sum(x) FILTER (WHERE id = 1)"),
    ("SELECT sum(id) OVER w, total(x) OVER w FROM t WINDOW w AS (ORDER BY id)", "total(x) OVER w"),
    ("SELECT avg(x) FILTER (WHERE id) OVER (ORDER BY id) FROM t", "avg(x) FILTER (WHERE id) OVER (ORDER BY id)"),
    ("WITH c AS (SELECT sum(id), sum(x) FROM t) SELECT * FROM c", "sum(x)"),
    ("SELECT sum(coalesce((SELECT avg(x) FROM t), 0)) FROM t", "avg(x)"),
    ("SELECT id FROM t GROUP BY id HAVING sum(id) > 0 AND sum(t.x) > 0", "sum(t.x)"),
    ("SELECT sum(x), avg(id) FROM t UNION SELECT 1, 2 ORDER BY sum(t.x)", "sum(x) or sum(t.x)"),
    (f"SELECT sum(coalesce(x, '{'a' * 200}')) FROM t", f"sum(coalesce(x, '{'a' * 102}…"),
], ids=["plain", "several", "distinct", "filter", "window", "window-filter", "common-table", "nested", "having",
        "compound-order", "long"])
def test_a_refusal_names_the_total_that_failed_as_the_caller_wrote_it(table, statement, named):
    refusal = run(table([1, "45 min", 2]), statement)
    assert refusal["code"] == "QUERY_SQL_INVALID"
    assert refusal["expected"] == f"{named} reads text that is not a number, such as a time or an amount with its unit"
    assert refusal["repair"].startswith("Read the distinct values of the column first.") and "CAST" in refusal["repair"]


VIEWS = [("used", "SELECT g, sum(x) FROM t GROUP BY g"), ("top", 'SELECT "sum(x)" AS best, g FROM used')]


@pytest.mark.parametrize("statement", [
    "SELECT * FROM used", "SELECT g FROM top WHERE best > 0", "SELECT best FROM top",
    'SELECT (SELECT sum(x) FROM t WHERE id = 0), "sum(x)" FROM used',
    'SELECT u."sum(x)", o."sum(x)" FROM used u, (SELECT sum(x) FROM t WHERE id = 0) o',
], ids=["the-view", "a-view-over-it", "its-column", "the-same-total", "the-same-name"])
def test_a_total_inside_a_view_is_named_by_the_view_alone(table, statement):
    """The reader may not be allowed to read the view's statement, so nothing of it shows."""
    refusal = run(table([1, "45 min", 2]), statement, VIEWS)
    assert refusal["expected"].startswith('a total in the saved view "used" reads text that is not a number')
    assert "Repair that view" in refusal["repair"] and "query the collection directly" in refusal["repair"]
    assert "sum(" not in str(refusal) and '"top"' not in str(refusal)
    assert run(table([1, "45", 2]), statement, VIEWS)[1]


AROUND = "(SELECT id, sum(x) FROM t GROUP BY id)"


@pytest.mark.parametrize("statement", [
    f'SELECT id, (SELECT k FROM (SELECT sum(x), 7 AS k FROM t HAVING "sum(x)" > 2)) FROM {AROUND}',
    f'SELECT id, (SELECT * FROM (SELECT sum(x) FROM t WHERE "sum(x)" > t.id)) FROM {AROUND}',
    f'SELECT id, (WITH c AS (SELECT sum(x) FROM t HAVING "sum(x)" > 2) SELECT * FROM c) FROM {AROUND}',
    f'WITH c AS (SELECT sum(x) FROM t HAVING "sum(x)" > 2) SELECT id, (SELECT * FROM c) FROM {AROUND}',
    'SELECT g, sum(id) FROM t GROUP BY g UNION SELECT id AS "sum(id)", 9 FROM t ORDER BY "sum(id)" LIMIT 2',
])
def test_a_name_that_the_check_could_change_the_meaning_of_is_refused(table, statement):
    """SQLite reads the name as a column of the statement around it, or of a later SELECT, and an alias would hide it."""
    path = table([1, "12", 2.5])
    assert type(plain(path, statement)) is tuple
    refusal = run(path, statement)
    assert "can mean a total beside it or another column" in refusal["expected"] and "with AS" in refusal["repair"]
    if "UNION" not in statement:
        named = statement.replace("SELECT sum(x)", "SELECT sum(x) AS s")
        assert run(path, named)[1] == plain(path, statement)[1]
    saved = run(path, "SELECT * FROM v", [("v", statement)])
    assert saved["expected"].startswith('a name in the saved view "v"') and "sum(" not in str(saved)


def test_a_statement_that_totals_nothing_stays_as_it_is():
    for statement in ('SELECT "sum(x)", \'sum(x)\', sum FROM t -- sum(x)', 'SELECT id FROM "Total (km)"'):
        guard = sql_totals.Guard([statement])
        assert guard.sent == [statement] and not guard.calls


@pytest.mark.parametrize("text", ["__is_number" + "_" * 250, "__IS_NUMBER0", "[" * 1500 + "(", '"' * 1500 + "("])
def test_the_check_takes_a_short_name_that_no_statement_holds(table, text):
    statement = 'SELECT sum(x) AS "' + text.replace('"', '""') + '" FROM t'
    guard = sql_totals.Guard([statement])
    assert guard.name not in statement.lower() and len(guard.name) < 20
    assert run(table([1, "2"]), statement) == ([text], [[3]])
