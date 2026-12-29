"""The look for text in what a statement of the governed SQL mode totals.

SQLite reads a text in ``sum``, ``avg`` or ``total`` as the number it starts with, or as 0, and says nothing. The worker
therefore runs a statement twice. In the first run the three totals are the Python functions of this module, which stop
at a text that is not a number. The second run is the caller's statement on SQLite's own functions, and its rows are the
answer, so this look can refuse a statement but never change an answer. Python cannot say what a total over no row is,
so a condition on a total can take the look past rows that the second run reads. The rows of both runs are therefore
compared, and the reply says when they part.

Stdlib only, as `sql_policy` is: the worker process imports it.
"""

from __future__ import annotations

import math
import re

#: SQLite's aggregates that read text as a number.
# nosemgrep: ep-word-set -- SQLite's grammar fixes these words; no person's text is read with them.
TOTALS = ("sum", "avg", "total")
#: A text that SQLite converts to a number as a whole.
_WHOLE = re.compile(r"\s*[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\s*", re.ASCII)
_NAMED = re.compile(rf"\b(?:{'|'.join(TOTALS)})\b", re.IGNORECASE)
#: What a window needs to hold no row at its first one, where Python's window functions end the process. The words are
#: looked for in the whole text, also in a name or a value: one too many costs the look, one too few the process.
# nosemgrep: ep-word-search -- SQLite's grammar fixes these words; no person's text is read with them.
_MAY_BE_EMPTY = re.compile(r"\b(?:filter|preceding|following|exclude)\b")
_BOUND = r"(?:unbounded|[0-9.]+)"
#: The frames that hold the current row, so they are never empty.
# nosemgrep: ep-word-search -- SQLite's grammar fixes these words; no person's text is read with them.
_NEVER_EMPTY = re.compile(
    rf"\bbetween\s+(?:{_BOUND}\s+preceding|current\s+row)\s+and\s+(?:current\s+row|{_BOUND}\s+following)\b"
    rf"|\b(?:rows|range|groups)\s+{_BOUND}\s+preceding\b")
#: What the reply says beside the rows of a statement whose totals the look could not read.
UNCHECKED = ("The totals of this statement were not checked for text that is not a number, which SQLite reads wrongly. "
             "Before you use them, look for such text: SELECT DISTINCT <column> ... WHERE <column> GLOB '*[^-0-9.]*' "
             "OR <column> GLOB '*?-*' OR <column> GLOB '*.*.*' OR <column> NOT GLOB '*[0-9]*'.")


def names_a_total(texts: list[str]) -> bool:
    return any(map(_NAMED.search, texts))


def same_rows(looked: list[list], answered: list[list]) -> bool:
    """Whether both runs read the same rows, as far as their results tell."""
    return len(looked) == len(answered) and all(
        a == b or (a is None and b == 0)  # a total over no row
        or (float in (type(a), type(b)) and {type(a), type(b)} <= {int, float}
            and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9))
        for one, other in zip(looked, answered, strict=True) for a, b in zip(one, other, strict=True))


class _Text(ValueError):
    """A total met a value that it would read as another number."""


def _number(name: str, value):
    """The number that SQLite takes ``value`` for, or `_Text`."""
    if type(value) is bytes:
        raise _Text
    if _WHOLE.fullmatch(value):
        try:
            return int(value)
        except ValueError:
            return float(value)
    if name != "avg" and not value.strip():
        return 0.0  # it adds nothing to a sum, but an average would count it
    raise _Text


class Look:
    """The three totals on ``conn`` as functions that look for text. ``found`` is what they met first: the name of
    the total and the value."""

    def __init__(self, conn, texts: list[str]) -> None:
        self.found: tuple[str, str | bytes] | None = None
        # nosemgrep: ep-lexical-intent -- this reads the frame keywords of an SQL statement, never a person's words.
        windows = not any(_MAY_BE_EMPTY.search(_NEVER_EMPTY.sub("", text.lower())) for text in texts)
        for name in TOTALS:
            if windows:
                conn.create_window_function(name, 1, self._total(name))
            else:
                conn.create_aggregate(name, 1, self._total(name))

    def _total(look, name: str):  # noqa: N805 - `self` is the total inside
        class Total:
            def __init__(self) -> None:
                self.sum, self.lost, self.count = 0, 0.0, 0

            def step(self, value, sign: int = 1) -> None:
                if value is None:
                    return
                if type(value) not in (int, float):
                    try:
                        value = _number(name, value)
                    except _Text:
                        look.found = look.found or (name, value)
                        raise
                self.add(value if sign > 0 else -value)
                self.count += sign

            def add(self, value) -> None:
                """As SQLite adds: whole numbers exactly, and from the first other one on with what rounding lost."""
                if type(self.sum) is int:
                    if type(value) is int:
                        self.sum += value
                        return
                    self.sum = float(self.sum)
                before, self.sum = self.sum, self.sum + value
                large, small = (before, value) if abs(before) > abs(value) else (value, before)
                self.lost += (large - self.sum) + small

            def inverse(self, value) -> None:
                self.step(value, -1)

            def value(self):
                if not self.count:
                    return 0.0 if name == "total" else None
                exact = self.sum if type(self.sum) is int or math.isnan(self.lost) else self.sum + self.lost
                return exact / self.count if name == "avg" else float(exact) if name == "total" else exact

            finalize = value

        return Total
