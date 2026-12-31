"""Unicode normalisation whose time grows in step with the length of the text.

A long run of combining marks is put in order before the library sees it. Marks of different
combining classes may change places without a change of meaning, and the sort is stable, so the
normalised text is the same.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Literal

#: A run this short costs nothing to order; ordinary text in any script stays far below it.
_LONG_RUN = 32


#: No combining mark lies below U+0300, so most text is passed over without the full pattern.
_POSSIBLE_RUN = re.compile(f"[\u0300-\U0010ffff]{{{_LONG_RUN + 1}}}")


@lru_cache(maxsize=1)
def _long_runs() -> re.Pattern[str]:
    """A pattern for a run of more than `_LONG_RUN` combining marks."""
    marks = [code for code in range(0x110000) if unicodedata.combining(chr(code))]
    spans: list[list[int]] = []
    for code in marks:
        if spans and code == spans[-1][1] + 1:
            spans[-1][1] = code
        else:
            spans.append([code, code])
    members = "".join(f"\\U{first:08x}-\\U{last:08x}" for first, last in spans)
    return re.compile(f"[{members}]{{{_LONG_RUN + 1},}}")


def normalize(form: Literal["NFC", "NFD", "NFKC", "NFKD"], text: str) -> str:
    """The same text as `unicodedata.normalize(form, text)`, for any length of `text`."""
    if len(text) > _LONG_RUN and not text.isascii() and _POSSIBLE_RUN.search(text):
        text = _long_runs().sub(
            lambda run: "".join(sorted(run[0], key=unicodedata.combining)), text
        )
    return unicodedata.normalize(form, text)
