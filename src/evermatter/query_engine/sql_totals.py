"""The look for text in what a statement of the governed SQL mode totals.

SQLite reads a text in ``sum``, ``avg`` or ``total`` as the number it starts with, or as 0, and says nothing. The worker
therefore runs a statement twice. In the first run the three totals are the Python functions of this module, which stop
at a text that is not a number; its rows are thrown away. The second run is the caller's statement on SQLite's own
functions, so this look can refuse a statement but never change an answer.

Stdlib only, as `sql_policy` is: the worker process imports it.
"""

from __future__ import annotations

import re

#: SQLite's aggregates that read text as a number.
TOTALS = ("sum", "avg", "total")
#: A text that SQLite converts to a number as a whole.
_WHOLE = re.compile(r"\s*[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\s*", re.ASCII)
#: What a window needs to be empty at its first row, where Python's window functions end the process.
_MAY_BE_EMPTY = re.compile(r"filter|preceding|following|exclude")
_NEVER_EMPTY = re.compile(r"between\s+unbounded\s+preceding\s+and\s+current\s+row")
#: What the reply says beside the rows of a statement whose totals the look could not read.
UNCHECKED = "The totals of this statement were not checked for text that is not a number, which SQLite reads wrongly."


def names_a_total(texts: list[str]) -> bool:
    return any(total in text.lower() for text in texts for total in TOTALS)


class _Text(ValueError):
    """A total met a value that it would read as another number."""


def _number(name: str, value):
    """The number that SQLite takes ``value`` for, or `_Text`."""
    if type(value) is not str:
        if type(value) is bytes:
            raise _Text
        return value
    if _WHOLE.fullmatch(value):
        try:
            return int(value)
        except ValueError:
            return float(value)
    if name != "avg" and not value.strip():
        return 0  # nothing to a sum, but an average would count it
    raise _Text


class Look:
    """The three totals on ``conn`` as functions that look for text. ``found`` is what they met: the name of the total
    and whether the text was blank."""

    def __init__(self, conn, texts: list[str]) -> None:
        self.found: tuple[str, bool] | None = None
        windows = not any(_MAY_BE_EMPTY.search(_NEVER_EMPTY.sub("", text.lower())) for text in texts)
        for name in TOTALS:
            if windows:
                conn.create_window_function(name, 1, self._total(name))
            else:
                conn.create_aggregate(name, 1, self._total(name))

    def _total(look, name: str):  # noqa: N805 - `self` is the total inside
        class Total:
            def __init__(self) -> None:
                self.sum, self.count = 0, 0

            def step(self, value, sign: int = 1) -> None:
                if value is None:
                    return
                try:
                    self.sum += sign * _number(name, value)
                except _Text:
                    look.found = look.found or (name, isinstance(value, str) and not value.strip())
                    raise
                self.count += sign

            def inverse(self, value) -> None:
                self.step(value, -1)

            def value(self):
                if not self.count:
                    return 0.0 if name == "total" else None
                return self.sum / self.count if name == "avg" else float(self.sum) if name == "total" else self.sum

            finalize = value

        return Total
