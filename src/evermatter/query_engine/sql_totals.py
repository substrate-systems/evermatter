"""The guard on what a statement of the governed SQL mode totals.

SQLite reads a text in ``sum``, ``avg`` or ``total`` as the number it starts with, or as 0, and says nothing. So the
worker runs the caller's statement with each argument of those calls inside one checking function, which gives a value
back unchanged or stops the statement. SQLite's own aggregates still add the values.

Python cannot replace the aggregates themselves: its window functions end the process on a frame that is empty before
the first row, and one over no rows answers NULL where ``total`` answers 0.0.

Two rules of SQLite need more than the check. It computes the argument of a window total for each row, also for one that
the call's own FILTER leaves out, so the filter moves into the argument: a total skips the NULL that such a row gives.
It names a result column without an alias by its text, so a quoted name that is the text of a changed part changes in
the same way, wherever the statement or a saved view spells it.

Stdlib only, as `sql_policy` is: the worker process imports it.
"""

from __future__ import annotations

import itertools
import re
from bisect import bisect_left, insort
from collections.abc import Iterable, Iterator

#: SQLite's aggregates that read text as a number.
# nosemgrep: ep-word-set -- SQLite fixes these functions; no person's text is read with them.
TOTALS = frozenset({"sum", "avg", "total"})
#: A text that SQLite converts to a number as a whole.
_WHOLE = re.compile(r"[ \t\n\v\f\r]*[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?[ \t\n\v\f\r]*")
_SPACE = " \t\n\f\r"
#: What ends each quoted token of SQLite. A doubled end stays inside the token, except in brackets.
_ENDS = {"'": "'", '"': '"', "`": "`", "[": "]"}


def checked(value, blank_too: bool = False):
    """``value`` for SQLite's aggregates, or ValueError for a text that is more or less than a number.

    With ``blank_too``, a blank text reads as NULL, which a sum skips: as 0.0 it would round an integer sum.
    """
    if type(value) is str and _WHOLE.fullmatch(value) is None:
        if blank_too and not value.strip():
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


def _folded(text: str) -> str:
    """``text`` as SQLite compares names: ASCII letters alone fold, so every offset stays."""
    return text.encode("utf-8", "surrogatepass").lower().decode("utf-8", "surrogatepass")


def _name(token: str) -> str:
    """What a quoted token holds, or the token itself."""
    end = _ENDS.get(token[0])
    return token if end is None else token[1:-1].replace(end * 2, end)


def _quoted(name: str, like: str) -> str:
    """``name`` between the quotes of the token ``like``."""
    end = _ENDS[like[0]]
    return like[0] + name.replace(end, end * 2) + end


class _Text:
    """One statement or view body, and the edits to it: (start, end, order, what stands there instead).

    What stands there is a list of texts and of spans of this same text; such a span takes the edits inside it.
    """

    def __init__(self, sql: str) -> None:
        self.sql, self.folded = sql, _folded(sql)
        self.spans = list(tokens(sql))
        self.words = [self.folded[start:end] for start, end in self.spans]
        self.starts = {start for start, _ in self.spans}
        self.ends = {end: index for index, (_, end) in enumerate(self.spans)}
        self.edits: list[tuple[int, int, int, list]] = []

    def edit(self, start: int, end: int, *parts) -> None:
        insort(self.edits, (start, end, len(self.edits), list(parts)))

    def render(self, start: int = 0, end: int | None = None, sql: str | None = None) -> str:
        """The text from ``start`` to ``end`` with its edits; ``sql`` is another spelling of the whole text."""
        sql = self.sql if sql is None else sql
        end = len(sql) if end is None else end
        out, at = [], start
        for index in range(bisect_left(self.edits, (start,)), len(self.edits)):
            first, last, _, parts = self.edits[index]
            if first >= end:
                break
            if first < at:  # inside a part that moved
                continue
            out.append(sql[at:first])
            out += [part if type(part) is str else self.render(*part, sql) for part in parts]
            at = last
        return "".join([*out, sql[at:end]])

    def changed(self, name: str) -> tuple[int, int] | None:
        """Where this text holds ``name`` as whole tokens with an edit among them."""
        at = self.folded.find(name)
        while at >= 0:
            end = at + len(name)
            if at in self.starts and end in self.ends:
                first = bisect_left(self.edits, (at,))
                # A call that has its own FILTER goes on after its parenthesis, so the name is not its whole text.
                goes_on = self.words[self.ends[end] + 1:self.ends[end] + 2] == ["filter"]
                if not goes_on and first < len(self.edits) and self.edits[first][0] < end:
                    return at, end
            at = self.folded.find(name, at + 1)
        return None


class Guard:
    """The statement and the saved views of one run, with the check around what they total.

    ``texts`` holds the statement and each view body; ``sent`` holds them as they run. ``held`` names the relations and
    the declared columns: such a name keeps its spelling even when it reads as a total.
    """

    def __init__(self, texts: list[str], held: Iterable[str]) -> None:
        parsed = [_Text(sql) for sql in texts]
        self.name = next(name for name in map("__is_number{}".format, itertools.count())
                         if not any(name in text.folded for text in parsed))
        self._open, self._close = f" {self.name}(", f"/*{self.name}*/)"
        self._close_sum = f"/*{self.name}*/,1)"
        #: How many arguments the check stands around.
        self.calls = 0
        #: What runs in place of a part whose own words moved, and that part as the caller wrote it.
        self._moved: list[tuple[str, str]] = []
        moves = [(text, *span) for text in parsed for span in self._wrap(text)]
        self._rename(parsed, {_folded(name) for name in held})
        self._moved += [(text.render(start, end), text.sql[start:end]) for text, start, end in moves]
        self._moved.sort(key=lambda pair: -len(pair[0]))
        self.sent = [text.render() for text in parsed]

    def _wrap(self, text: _Text) -> Iterator[tuple[int, int]]:
        """Put the check around the argument of each total, and give the span of each call whose FILTER moved."""
        words, spans = text.words, text.spans
        closes, opened = {}, []
        for index, word in enumerate(words):
            if word == "(":
                opened.append(index)
            elif word == ")" and opened:
                closes[opened.pop()] = index
        for index, close in closes.items():
            called = words[index - 1] if index else "("
            total = _name(called)
            if called[0] == "'" or total not in TOTALS or _names_columns(words[close + 1:close + 5]):
                continue
            # nosemgrep: ep-lexical-intent -- a token of SQL's own grammar; no person's text is read with it.
            first = index + 2 if words[index + 1] in ("distinct", "all") else index + 1
            last = first
            # nosemgrep: ep-lexical-intent -- a token of SQL's own grammar; no person's text is read with it.
            while last < close and words[last] != "order":
                last = closes.get(last, last) + 1
            self.calls += 1
            start, end = spans[first][0], spans[last][0]
            check = self._close if total == "avg" else self._close_sum
            after = closes.get(close + 2) if words[close + 1:close + 4] == ["filter", "(", "where"] else None
            if after is None or words[after + 1:after + 2] != ["over"]:
                text.edit(start, start, self._open)
                text.edit(end, end, check)
                continue
            text.edit(start, start, " CASE WHEN ", (spans[close + 4][0], spans[after][0]), " THEN" + self._open)
            text.edit(end, end, check + " END")
            text.edit(spans[close + 1][0], spans[after][1])
            yield spans[index - 1][0], spans[after][1]

    def _rename(self, texts: list[_Text], held: set[str]) -> None:
        """Change each quoted name that is the text of a changed part, an alias of that spelling among them."""
        found: dict[str, list[tuple[_Text, int]]] = {}
        for text in texts:
            for index, word in enumerate(text.words):
                # SQLite also takes a string for an alias. After AS or a parenthesis it is no value.
                # nosemgrep: ep-lexical-intent -- a token of SQL's own grammar; no person's text is read with it.
                if word[0] in _ENDS and "(" in word and (word[0] != "'" or text.words[index - 1] in ("as", ")")):
                    found.setdefault(_name(word), []).append((text, index))
        # A name can quote a shorter one, whose edit then is part of its own text.
        for name in sorted(found.keys() - held, key=len):
            place = next(((text, span) for text in texts if (span := text.changed(name))), None)
            if place is None:
                continue
            source, (start, end) = place
            for text, index in found[name]:
                first, last = text.spans[index]
                token = text.sql[first:last]
                spelled = _name(token)
                sent = source.render(start, end, source.sql[:start] + spelled + source.sql[end:])
                text.edit(first, last, _quoted(sent, token))
                if f" THEN{self._open}" in sent:
                    self._moved += [(sent, spelled), (_quoted(sent, token), token)]

    def label(self, name: str) -> str:
        """A name or a message of SQLite's as the caller's own statement gives it."""
        if self.name not in name:
            return name
        for sent, written in self._moved:
            name = name.replace(sent, written)
        return name.replace(self._open, "").replace(self._close_sum, "").replace(self._close, "")


def _names_columns(following: list[str]) -> bool:
    """Whether a parenthesis lists the columns of a common table expression: ``total(x) AS (``."""
    if following[:1] != ["as"]:
        return False
    return next((word for word in following[1:] if word not in ("not", "materialized")), None) == "("
