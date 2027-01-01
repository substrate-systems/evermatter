"""Unicode normalisation whose time grows in step with the length of the text.

A long run of combining marks is taken apart and put in order before the library sees it. Marks of
different combining classes may change places without a change of meaning, and the sort is stable,
so the normalised text is the same.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Literal

#: A run this short costs nothing to order; ordinary text in any script stays far below it.
_LONG_RUN = 32

#: The ranges that hold every character that is, or is taken apart into, combining marks. Between them
#: lie the Han, kana, Yi and Hangul characters, so most text is passed over without the full pattern.
_MARK_RANGES = (
    (0x0300, 0x302F), (0x3099, 0x309A), (0xA66F, 0xABED), (0xFB1E, 0xFE2F), (0xFF9E, 0xFF9F), (0x101FD, 0x1E94A),
)


def _pattern(spans: tuple[tuple[int, int], ...] | list[tuple[int, int]], times: str) -> re.Pattern[str]:
    members = "".join(f"\\U{first:08x}-\\U{last:08x}" for first, last in spans)
    return re.compile(f"[{members}]{{{times}}}")


_POSSIBLE_RUN = _pattern(_MARK_RANGES, str(_LONG_RUN + 1))


@lru_cache(maxsize=2)
def _long_runs(apart: Literal["NFD", "NFKD"]) -> re.Pattern[str]:
    """A pattern for a run of more than `_LONG_RUN` characters that `apart` takes apart into marks.

    The two forms have a pattern each: a halfwidth sound mark is a mark in NFKD and a letter in NFD.
    """
    spans: list[tuple[int, int]] = []
    for first, last in _MARK_RANGES:
        for code in range(first, last + 1):
            if not unicodedata.combining(unicodedata.normalize(apart, chr(code))[0]):
                continue
            if spans and code == spans[-1][1] + 1:
                spans[-1] = (spans[-1][0], code)
            else:
                spans.append((code, code))
    return _pattern(spans, f"{_LONG_RUN + 1},")


def normalize(form: Literal["NFC", "NFD", "NFKC", "NFKD"], text: str) -> str:
    """The same text as `unicodedata.normalize(form, text)`, for any length of `text`."""
    if len(text) > _LONG_RUN and not text.isascii() and _POSSIBLE_RUN.search(text):
        apart: Literal["NFD", "NFKD"] = "NFKD" if "K" in form else "NFD"

        def ordered(run: re.Match[str]) -> str:
            marks = "".join([unicodedata.normalize(apart, char) for char in run[0]])
            return "".join(sorted(marks, key=unicodedata.combining))

        text = _long_runs(apart).sub(ordered, text)
    return unicodedata.normalize(form, text)
