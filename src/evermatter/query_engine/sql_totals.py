"""The guard on what a statement of the governed SQL mode totals.

SQLite reads a text in ``sum``, ``avg`` or ``total`` as the number it starts with, or as 0, and says nothing. So the
worker runs the caller's statement with each argument of those calls inside one checking function, which gives a value
back unchanged or stops the statement. SQLite's own aggregates still add the values.

Python cannot replace the aggregates themselves: its window functions end the process on a frame that is empty before
the first row, and one over no rows answers NULL where ``total`` answers 0.0.

Two rules of SQLite need more than the check. It computes the argument of a window total for each row, also for one that
the call's own FILTER leaves out, so the filter moves into the argument: a total skips the NULL that such a row gives.
It names a result column without an alias by its text, so such a column with a check in it gets that text as its alias.

Stdlib only, as `sql_policy` is: the worker process imports it.
"""

from __future__ import annotations

import itertools
import re
from bisect import bisect_left, insort
from collections.abc import Iterator
from dataclasses import dataclass, field

#: SQLite's aggregates that read text as a number.
# nosemgrep: ep-word-set -- SQLite fixes these functions; no person's text is read with them.
TOTALS = frozenset({"sum", "avg", "total"})
#: A text that SQLite converts to a number as a whole.
_WHOLE = re.compile(r"[ \t\n\v\f\r]*[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?[ \t\n\v\f\r]*")
_SPACE = " \t\n\f\r"
#: A number of SQL, which can hold a point and the sign of its exponent.
_NUMBER = re.compile(r"(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\w*")
#: What ends each quoted token of SQLite. A doubled end stays inside the token, except in brackets.
_ENDS = {"'": "'", '"': '"', "`": "`", "[": "]"}
#: The words of SQLite's grammar that end a list of result columns. The set is closed: none of them can be a name there.
# nosemgrep: ep-word-set -- SQLite's grammar fixes these words; no person's text is read with them.
_LIST_ENDS = frozenset({"from", "where", "group", "having", "order", "limit", ";"})
# nosemgrep: ep-word-set -- SQLite's grammar fixes these words; no person's text is read with them.
_COMPOUNDS = frozenset({"union", "except", "intersect"})
#: The words of SQLite's grammar that a value or a name follows, so the word after them is no alias. The set is closed.
# nosemgrep: ep-word-set -- SQLite's grammar fixes these words; no person's text is read with them.
_VALUE_FOLLOWS = frozenset({"and", "or", "not", "is", "in", "between", "escape", "collate", "case", "when", "then", "else",
                            "from", "distinct"})
#: Those that do so only after a value. SQLite takes them for a name in any other place.
# nosemgrep: ep-word-set -- SQLite's grammar fixes these words; no person's text is read with them.
_BETWEEN = frozenset({"like", "glob", "match", "regexp", "over"})


def checked(value):
    """``value`` for SQLite's aggregates, or ValueError for a text that is more or less than a number.

    A blank text reads as NULL, which each total skips: as 0.0 it would round an integer sum and lower an average.
    """
    if type(value) is str and _WHOLE.fullmatch(value) is None:
        if not value.strip():
            return None
        raise ValueError("a total over text")
    if type(value) is bytes:
        raise ValueError("a total over bytes")
    return value


def tokens(sql: str) -> Iterator[tuple[int, int]]:
    """The start and end of each SQLite token of ``sql``, without the spaces and comments."""
    at, size = 0, len(sql)
    while at < size:
        start, first = at, sql[at]
        if first in _SPACE or first == "\ufeff":
            at += 1
            # SQLite takes a vertical tab for a space only after another one.
            while first in _SPACE and at < size and sql[at] in _SPACE + "\v":
                at += 1
            continue
        if sql.startswith("--", at) or sql.startswith("/*", at):
            end = "\n" if first == "-" else "*/"
            found = sql.find(end, at + 2)
            at = size if found < 0 else found + len(end)
            continue
        number = _NUMBER.match(sql, at)
        at += 1
        blob = first in "xX" and sql.startswith("'", at)
        if number is not None:
            at = number.end()
        elif first in _ENDS or blob:
            at, end = at + blob, "'" if blob else _ENDS[first]
            while True:
                found = sql.find(end, at)
                at = size if found < 0 else found + 1
                if found < 0 or end == "]" or not sql.startswith(end, at):
                    break
                at += 1
        elif _in_name(first):
            while at < size and _in_name(sql[at]):
                at += 1
        yield start, at


def _in_name(character: str) -> bool:
    return character.isalnum() or character in "_$" or character > "\x7f"


def _is_name(word: str) -> bool:
    """Whether a token can name something. A string can too, but only as an alias."""
    return bool(word) and word[0] != "'" and (word[0] in _ENDS or _in_name(word[0]) and _NUMBER.match(word) is None)


def _folded(source: str) -> str:
    """``source`` as SQLite compares names: ASCII letters alone fold, so every offset stays."""
    return source.encode("utf-8", "surrogatepass").lower().decode("utf-8", "surrogatepass")


def _name(token: str) -> str:
    """What a quoted token holds, or the token itself."""
    end = _ENDS.get(token[0])
    return token if end is None else token[1:-1].replace(end * 2, end)


class _Source:
    """One statement or view body: its tokens, and the edits to it as (start, end, order, what stands there instead).

    What stands there is a list of texts and of spans of this same text; such a span takes the edits inside it.
    """

    def __init__(self, sql: str) -> None:
        self.sql, folded = sql, _folded(sql)
        self.spans = list(tokens(sql))
        self.words = [folded[start:end] for start, end in self.spans]
        self.closes: dict[int, int] = {}
        opened = []
        for index, word in enumerate(self.words):
            if word == "(":
                opened.append(index)
            elif word == ")" and opened:
                self.closes[opened.pop()] = index
        self.edits: list[tuple[int, int, int, list]] = []

    def word(self, index: int) -> str:
        """The folded token at ``index``, or an empty text outside the tokens."""
        return self.words[index] if 0 <= index < len(self.words) else ""

    def written(self, first: int, last: int) -> str:
        """The caller's own text from the token ``first`` to the token ``last``."""
        return self.sql[self.spans[first][0]:self.spans[last][1]]

    def edit(self, start: int, end: int, *parts) -> None:
        insort(self.edits, (start, end, len(self.edits), list(parts)))

    def render(self, start: int = 0, end: int | None = None) -> str:
        """The text from ``start`` to ``end`` with its edits."""
        out, at = [], start
        for index in range(bisect_left(self.edits, (start,)), len(self.edits)):
            first, last, _, parts = self.edits[index]
            if end is not None and first >= end:
                break
            if first < at:  # inside a part that moved
                continue
            out.append(self.sql[at:first])
            out += [part if type(part) is str else self.render(*part) for part in parts]
            at = last
        return "".join([*out, self.sql[at:end]])


@dataclass
class _Call:
    """One total, as positions of tokens: its name, its last token with FILTER and OVER, the start and the end of its
    argument, its closing parenthesis, and that of a FILTER that has to move into the argument."""

    first: int
    last: int
    argument: int
    end: int
    close: int
    filter: int | None


def _calls(source: _Source) -> Iterator[_Call]:
    words, closes = source.words, source.closes
    for index, close in sorted(closes.items()):
        called = source.word(index - 1) or "("
        if _name(called) not in TOTALS or called[0] == "'" or _names_columns(words[close + 1:close + 5]):
            continue
        argument = index + 2 if words[index + 1] in ("distinct", "all") else index + 1
        end = argument
        while end < close and words[end] != "order":
            end = closes.get(end, end) + 1
        filtered = closes.get(close + 2) if words[close + 1:close + 4] == ["filter", "(", "where"] else None
        last, moved = close if filtered is None else filtered, None
        window = source.word(last + 2)
        if source.word(last + 1) == "over" and (window == "(" or _is_name(window) and window not in _LIST_ENDS):
            last, moved = closes.get(last + 2, last + 2), filtered
        yield _Call(index - 1, last, argument, end, close, moved)


@dataclass
class _Level:
    """The whole text or one parenthesis of it, and the SELECT that it holds."""

    #: Whether a statement around it reads its result columns by name, and whether it can see that statement's columns.
    named: bool
    inner: bool
    #: Whether it lists tables.
    tables: bool = False
    clause: str = ""
    compound: bool = False
    #: The first token of the result column that is being read, and how many came before it.
    item: int | None = None
    count: int = 0
    #: The position of the first result column with this alias of the caller's, and of the first that is this column.
    aliases: dict[str, int] = field(default_factory=dict)
    columns: dict[str, int] = field(default_factory=dict)
    #: The names that the check wrote out.
    added: set[str] = field(default_factory=set)


class _Names:
    """Writes out the name that SQLite gives a result column with a checked total, which is the column's own text.

    Without it the name would hold the check. SQLite reads an alias in some places where it does not read such a name,
    so a reference that would then change its meaning is made plain, or the name is ``unclear``.
    """

    def __init__(self, source: _Source, calls: list[int]) -> None:
        self.source, self.calls = source, calls
        self.unclear: str | None = None
        #: Whether a compound SELECT orders by a total.
        self.ordered = False
        levels, totals = [_Level(named=True, inner=False)], set(calls)
        for index, word in enumerate(source.words):
            level = levels[-1]
            if word == "(":
                levels.append(self._inside(level, index))
            elif word == ")":
                self._end_item(level, index)
                if len(levels) > 1:
                    levels.pop()
            elif word[0] in _ENDS:
                self._quoted(levels, index)
            # A word after a point or AS is a name, whatever it means elsewhere.
            elif source.word(index - 1) not in (".", "as"):
                self._keyword(level, index)
            if index in totals and any(outer.compound and outer.clause == "order" for outer in levels):
                self.ordered = True
        self._end_item(levels[-1], len(source.words))

    def _inside(self, level: _Level, index: int) -> _Level:
        """The level that the parenthesis at ``index`` opens."""
        before = self.source.word(index - 1)
        if before in ("as", "materialized"):  # a common table expression sees the columns of each place that reads it
            return _Level(named=True, inner=True)
        tables = (level.clause == "from" or level.tables and not level.clause) and before in ("from", ",", "join", "(")
        return _Level(named=tables, inner=level.inner or not tables, tables=tables)

    def _keyword(self, level: _Level, index: int) -> None:
        source, word = self.source, self.source.words[index]
        following = source.word(index + 1)
        if word == "select":
            level.clause, level.count = word, 0
            level.item = index + 2 if following in ("distinct", "all") else index + 1
        elif word == "," and level.item is not None:
            self._end_item(level, index)
            level.item = index + 1
        elif word in _COMPOUNDS and following in ("select", "all", "values"):
            self._end_item(level, index)
            level.clause, level.compound = word, True
        elif word == "from" and source.word(index - 1) == "distinct":  # IS DISTINCT FROM
            return
        elif word in _LIST_ENDS or word == "window" and source.word(index + 2) == "as":
            self._end_item(level, index)
            level.clause = word

    def _end_item(self, level: _Level, end: int) -> None:
        """Read the result column that ends before the token ``end``, and write its name out where it has a total."""
        first, level.item = level.item, None
        if first is None or first >= end or not level.named or level.compound:
            return  # a compound SELECT takes its names from its first SELECT
        level.count += 1
        source = self.source
        if _has_alias(source, first, end):
            level.aliases.setdefault(_name(source.words[end - 1]), level.count)
            return
        if all(source.word(at) == "." for at in range(first + 1, end, 2)):
            level.columns.setdefault(_name(source.words[end - 1]), level.count)
            return
        at = bisect_left(self.calls, first)
        if at == len(self.calls) or self.calls[at] >= end:
            return
        # SQLite's name goes on to the next token, so it holds a comment that stands before that token.
        stop = source.spans[end][0] if end < len(source.spans) else len(source.sql)
        name = source.sql[source.spans[first][0]:stop].strip(_SPACE + "\v")
        level.added.add(_folded(name))
        source.edit(source.spans[end - 1][1], source.spans[end - 1][1], ' AS "' + name.replace('"', '""') + '"')

    def _quoted(self, levels: list[_Level], index: int) -> None:
        """Keep the meaning of a quoted name that is also a name written out here."""
        source = self.source
        name, before = _name(source.words[index]), source.word(index - 1)
        if source.words[index][0] == "'" or before in (".", "as"):
            return
        if any(name in level.added and level.inner and level.item is None for level in levels):
            self.unclear = source.written(index, index)  # it may mean a column of a statement around this one
            return
        # An ORDER BY term that is a name alone, also in parentheses or with COLLATE, means an alias before a column.
        start, end = index, index + 1
        while source.word(end) == "collate" or source.closes.get(start - 1) == end:
            start, end = (start, end + 2) if source.word(end) == "collate" else (start - 1, end + 1)
        level = levels[-1 - (index - start)]
        if level.clause != "order" or name not in level.added or source.word(start - 1) not in ("by", ","):
            return
        if source.word(end) not in ("", ",", ";", ")", "asc", "desc", "nulls", "limit"):
            return
        place = level.aliases.get(name) or (level.columns.get(name) if level.compound else None)
        if place is not None:
            source.edit(*source.spans[index], f" {place}")
        elif level.compound:
            self.unclear = source.written(index, index)
        else:
            source.edit(source.spans[index][0], source.spans[index][0], "+")


def _has_alias(source: _Source, first: int, end: int) -> bool:
    """Whether the result column from the token ``first`` to before the token ``end`` ends with an alias."""
    last, before = source.word(end - 1), source.word(end - 2)
    if end - first < 2 or not (_is_name(last) or last[0] == "'"):
        return False
    if before == "as":
        return True
    if last in ("isnull", "notnull"):
        return False
    words = [source.words[at] for at in range(first, end) if source.word(at - 1) != "."]
    if last == "end" and words.count("case") >= words.count("end"):
        return False
    # An alias follows a whole value. A word after a point is a name.
    earlier = source.word(end - 3)
    if earlier == ".":
        return True
    return _ends_value(before) and before not in _VALUE_FOLLOWS and not (before in _BETWEEN and _ends_value(earlier))


def _ends_value(word: str) -> bool:
    """Whether a value can end with the token ``word``: a parenthesis, a name, a number or a string."""
    return word != "" and (word[0] == ")" or word[0] in _ENDS or _NUMBER.match(word) is not None or _in_name(word[0]))


def _names_columns(following: list[str]) -> bool:
    """Whether a parenthesis lists the columns of a common table expression: ``total(x) AS (``."""
    if following[:1] != ["as"]:
        return False
    return next((word for word in following[1:] if word not in ("not", "materialized")), None) == "("


class Guard:
    """The statement and the saved views of one run, with the check around what they total.

    ``texts`` holds the statement and each view body; ``sent`` holds them as they run. The check gets the number of the
    total as its second argument, and ``totals`` gives for that number the text it stands in and its spelling there.
    """

    def __init__(self, texts: list[str]) -> None:
        #: How many arguments the check stands around.
        self.calls = 0
        self.totals: list[tuple[int, list[str]]] = []
        #: The text and the name of a result column that the check cannot keep, because the name may mean another one.
        self.unclear: tuple[int, str] | None = None
        self.name, self.sent = "", texts
        if not any(total in _folded(sql) for sql in texts for total in TOTALS):
            return  # a statement without a total needs no parse
        parsed = [_Source(sql) for sql in texts]
        self.name = next(name for name in map("__is_number{}".format, itertools.count())
                         if not any(name in word for source in parsed for word in source.words))
        for which, source in enumerate(parsed):
            calls = list(_calls(source))
            if calls:
                names = _Names(source, [call.first for call in calls])
                if names.unclear is not None:
                    self.unclear = which, names.unclear
                self._wrap(which, source, calls, names.ordered)
        self.sent = [source.render() for source in parsed]

    def _wrap(self, which: int, source: _Source, calls: list[_Call], ordered: bool) -> None:
        """Put the check around the argument of each call. With ``ordered``, equal arguments must stay equal: SQLite
        compares an ORDER BY term of a compound SELECT with its result columns, so one number serves each function."""
        numbers: dict[str | tuple[str, ...], int] = {}
        following = [*(call.first for call in calls[1:]), len(source.words)]
        for call, after in zip(calls, following, strict=True):
            written = source.written(call.first, call.last)
            # SQLite computes equal totals once, whatever the spaces in them.
            alike = [source.written(at, at) if source.words[at][0] == "'" else source.words[at]
                     for at in range(call.first, call.last + 1)]
            number = numbers.setdefault(_name(alike[0]) if ordered else tuple(alike), len(self.totals))
            if number == len(self.totals):
                self.totals.append((which, []))
            if not self.totals[number][1] or ordered and written not in self.totals[number][1]:
                self.totals[number][1].append(written)
            self.calls += 1
            start, end = source.spans[call.argument][0], source.spans[call.end][0]
            opened, closed = f" {self.name}(", f"\n,{number})"
            if not ordered and after >= call.end and "select" not in source.words[call.argument:call.end]:
                # SQLite sorts each number before each text, and a text that a number is written as is that number, so
                # the check itself runs for another text alone. An argument with a query or a total in it stands once.
                value = f"({source.written(call.argument, call.end - 1)})"
                opened = f" CASE WHEN{value}>=''AND CAST({value}+0 AS TEXT)<>{value}THEN{opened}"
                closed += f"ELSE{value}END "
            if call.filter is not None:
                condition = source.spans[call.close + 4][0], source.spans[call.filter][0]
                opened, closed = f"\nTHEN{opened}", closed + " END "
                source.edit(start, start, " CASE WHEN ", condition, opened)
                source.edit(source.spans[call.close + 1][0], source.spans[call.filter][1])
            else:
                source.edit(start, start, opened)
            source.edit(end, end, closed)
