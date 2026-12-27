"""The guard on what a statement of the governed SQL mode totals.

SQLite reads a text in ``sum``, ``avg`` or ``total`` as the number it starts with, or as 0, and says nothing. So the
worker runs the caller's statement with each argument of those calls inside one checking function, which gives a value
back unchanged or stops the statement. SQLite's own aggregates still add the values.

Python cannot replace the aggregates themselves: its window functions end the process on a frame that is empty before
the first row, and one over no rows answers NULL where ``total`` answers 0.0.

Stdlib only, as `sql_policy` is: the worker process imports it.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from .sql_policy import quote

#: SQLite's aggregates that read text as a number.
# nosemgrep: ep-word-set -- SQLite fixes these functions; no person's text is read with them.
TOTALS = frozenset({"sum", "avg", "total"})
#: A text that SQLite converts to a number as a whole.
_WHOLE = re.compile(r"[ \t\n\v\f\r]*[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?[ \t\n\v\f\r]*")
_SPACE = " \t\n\f\r"
#: What ends each quoted token of SQLite. A doubled end stays inside the token, except in brackets.
_ENDS = {"'": "'", '"': '"', "`": "`", "[": "]"}


def is_number(value) -> bool:
    """Whether SQLite's aggregates read the whole of ``value``: a number, NULL, or a text that is only a number."""
    if type(value) is str:
        return _WHOLE.fullmatch(value) is not None
    return type(value) is not bytes


def tokens(sql: str) -> Iterator[tuple[int, int]]:
    """The start and end of each SQLite token of ``sql``, without the spaces and comments."""
    at, size = 0, len(sql)
    while at < size:
        start, first = at, sql[at]
        if first in _SPACE:
            at += 1
            continue
        if sql.startswith("--", at) or sql.startswith("/*", at):
            end = "\n" if first == "-" else "*/"
            found = sql.find(end, at + 2)
            at = size if found < 0 else found + len(end)
            continue
        at += 1
        if first in _ENDS:
            end = _ENDS[first]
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


def _name(token: str) -> str:
    """The name that a token writes, without its quotes."""
    if token[0] == "[":
        return token[1:-1]
    return token[1:-1].replace(token[0] * 2, token[0]) if token[0] in '"`' else token


class Guard:
    """The statement and the saved views of one run, with the check around what they total.

    ``held`` names the declared columns: such a name keeps its spelling even when it reads as a call.
    """

    def __init__(self, texts: list[str], held) -> None:
        name = "__is_number"
        while any(name in text for text in texts):
            name += "_"
        self.name = name
        self._open, self._close = f" {name}(", f"/*{name}*/)"
        self._held = {column.lower() for column in held}
        #: How many arguments the check stands around.
        self.calls = 0

    def around(self, sql: str) -> str:
        """``sql`` with the check around the argument of each call of ``sum``, ``avg`` and ``total``."""
        spans = list(tokens(sql))
        words = [sql[start:end] for start, end in spans]
        lowered = [word.lower() for word in words]
        edits: list[tuple[int, int, str]] = []
        # For each open parenthesis, where the argument of a total starts and ends; None for any other parenthesis.
        opened: list[list[int | None] | None] = []
        for index, word in enumerate(lowered):
            if word == "(":
                called = index > 0 and words[index - 1][0] != "'" and _name(words[index - 1]).lower() in TOTALS
                first = index + 2 if lowered[index + 1:index + 2] in (["distinct"], ["all"]) else index + 1
                opened.append([spans[first][0], None] if called and first < len(spans) else None)
            elif word == "order" and opened and opened[-1] is not None:
                opened[-1][1] = spans[index][0]
            elif word == ")" and opened:
                argument = opened.pop()
                if argument is not None and not _names_columns(lowered[index + 1:index + 5]):
                    start, end = argument[0], argument[1] or spans[index][0]
                    edits += [(start, start, self._open), (end, end, self._close)]
                    self.calls += 1
            elif word[0] in '"`[' and "(" in word and _name(words[index]).lower() not in self._held:
                # SQLite names a column without an alias by its text, so a name that quotes a total changes with it.
                named = _name(words[index])
                if (changed := self.around(named)) != named:
                    edits.append((*spans[index], quote(changed)))
        parts, at = [], 0
        for start, end, text in sorted(edits):
            parts += [sql[at:start], text]
            at = end
        return "".join([*parts, sql[at:]])

    def label(self, name: str) -> str:
        """The name of a result column as the caller's own statement gives it."""
        return name.replace(self._open, "").replace(self._close, "")


def _names_columns(following: list[str]) -> bool:
    """Whether a parenthesis lists the columns of a common table expression: ``total(x) AS (``."""
    if following[:1] != ["as"]:
        return False
    return next((word for word in following[1:] if word not in ("not", "materialized")), None) == "("
