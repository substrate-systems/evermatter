"""The phrases by which a removal finds copied words of an item (OpenSpec remove-item-from-cloud-cell, "A searched phrase").

Text becomes words: Unicode NFKC, case folding, and no punctuation or repeated space. A word counts three, and a
character of a script that writes no spaces counts one. A phrase is the shortest run from one start that counts 24,
which is eight words or 24 characters of such a script. So the same start in two texts always gives the same phrase,
and a quote of eight words holds one wherever it was cut out. A whole text that counts from 12 to 23 is one phrase. A
shorter one is not searched, and `Phrases.unsearched` names it.

A text is read in one pass. The phrases of the item are in memory, and nothing else is.
"""

from __future__ import annotations

import html
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import islice
from typing import Any
from urllib.parse import unquote, unquote_plus

from . import text_scripts, unicode_forms

#: What a phrase counts, and what a whole text must count to be one phrase.
PHRASE_COUNT, SHORTEST_COUNT = 24, 12
_WORD_COUNT = 3
#: A phrase has at least this many words, because one word counts at most three.
_HEAD = SHORTEST_COUNT // _WORD_COUNT
_ASCII_WORD = re.compile(r"[a-z0-9]+")
_JSON_ESCAPE = re.compile(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)", re.DOTALL)
_PERCENT = re.compile(r"%[0-9a-fA-F]{2}")
#: The apostrophes that stand inside a word, which writers and programs exchange for each other.
_APOSTROPHE = re.compile("(?<=\\w)['\u2019\u02bc](?=\\w)")


@dataclass(frozen=True, slots=True)
class Found:
    """What one text holds of the item."""

    #: The numbers of the phrases, as `Phrases` counts them.
    phrases: frozenset[int]
    #: The words that match, each unbroken passage once, in the order of the text. They are in the searched form.
    passages: tuple[str, ...]
    #: How many words of the text match none.
    other_words: int
    #: Where the passages are: the numbers of their first word and of the word behind their last one.
    spans: tuple[tuple[int, int], ...] = ()


@lru_cache(maxsize=1)
def _unspaced_and_words() -> tuple[re.Pattern[str], dict[int, None]]:
    """The pattern of one word in any script, and the table that deletes the characters that no reader sees."""
    marks, _symbols = text_scripts.character_tables()
    unspaced = text_scripts.continua_character_class()
    letter = f"(?:[^\\W_]|[{marks}])"
    unseen = {
        code: None for first, last in text_scripts.MARK_PLANES for code in range(first, last + 1)
        if unicodedata.category(chr(code)) == "Cf"
    }
    unseen |= {code: None for first, last in text_scripts.VARIATION_SELECTORS for code in range(first, last + 1)}
    return re.compile(f"(?=[{unspaced}]){letter}|(?:(?![{unspaced}]){letter})+"), unseen


def words(text: str) -> list[str]:
    """The words of `text` in the searched form. A character of a script without spaces is a word of its own."""
    if text.isascii():
        return _ASCII_WORD.findall(_APOSTROPHE.sub("", text.lower()))
    pattern, unseen = _unspaced_and_words()
    folded = unicode_forms.normalize("NFKC", unicode_forms.normalize("NFKC", text.translate(unseen)).casefold())
    return pattern.findall(_APOSTROPHE.sub("", folded))


def _counts(word: str) -> int:
    return 1 if len(word) == 1 and not word.isascii() and text_scripts.is_scriptio_continua(word) else _WORD_COUNT


def count(found: Sequence[str]) -> int:
    """What a text of these words counts."""
    return sum(map(_counts, found))


def shown(found: Sequence[str]) -> str:
    """The words as one line, without spaces between characters of a script that writes none."""
    line = ""
    for before, word in zip(("", *found), found, strict=False):
        line += (" " if line and not (_counts(before) == _counts(word) == 1) else "") + word
    return line


def _runs(found: Sequence[str]) -> Iterable[tuple[str, ...]]:
    """Each phrase of a text, from every start that has one."""
    values = [_counts(word) for word in found]
    if sum(values) < PHRASE_COUNT:
        if sum(values) >= SHORTEST_COUNT:
            yield tuple(found)
        return
    end = held = 0
    for start in range(len(found)):
        while held < PHRASE_COUNT and end < len(found):
            held += values[end]
            end += 1
        if held < PHRASE_COUNT:
            return
        yield tuple(found[start:end])
        held -= values[start]


class Phrases:
    """Every phrase of an item's texts. Each text counts for itself and is never joined with another."""

    def __init__(self, texts: Iterable[str]) -> None:
        self._numbers: dict[tuple[str, ...], int] = {}
        #: The phrases by their first words, so that one look tells whether any phrase starts at a word.
        self._heads: dict[tuple[str, ...], list[tuple[str, ...]]] = {}
        #: The position of each text that is too short to be searched, a text without a word included.
        self.unsearched: tuple[int, ...] = ()
        short = []
        for at, text in enumerate(texts):
            found = words(text)
            runs = 0
            for run in _runs(found):
                runs += 1
                if run not in self._numbers:
                    self._numbers[run] = len(self._numbers)
                    self._heads.setdefault(run[:_HEAD], []).append(run)
            if not runs:
                short.append(at)
        self.unsearched = tuple(short)

    def __len__(self) -> int:
        return len(self._numbers)

    def runs(self) -> list[tuple[str, ...]]:
        """Every phrase as its words, in the order of its number."""
        return list(self._numbers)

    @classmethod
    def of_runs(cls, runs: Iterable[Sequence[str]]) -> Phrases:
        """The same phrases again, with the same numbers."""
        made = cls(())
        for run in map(tuple, runs):
            made._numbers[run] = len(made._numbers)
            made._heads.setdefault(run[:_HEAD], []).append(run)
        return made

    def find(self, text: str) -> Found | None:
        """What `text` holds of the item, or None when it holds no phrase."""
        found = self.read(text)
        return found if found.phrases else None

    def read(self, text: str) -> Found:
        """What `text` holds of the item, and how many other words. A text without a phrase has other words alone."""
        found = words(text)
        heads = zip(*(islice(found, at, None) for at in range(_HEAD)), strict=False)
        if not self._heads or self._heads.keys().isdisjoint(heads):
            return Found(frozenset(), (), len(found))
        numbers: set[int] = set()
        spans: list[list[int]] = []
        for start in range(len(found) - _HEAD + 1):
            for run in self._heads.get(tuple(found[start:start + _HEAD]), ()):
                end = start + len(run)
                if tuple(found[start:end]) != run:
                    continue
                numbers.add(self._numbers[run])
                if spans and start <= spans[-1][1]:
                    spans[-1][1] = max(spans[-1][1], end)
                else:
                    spans.append([start, end])
        return Found(
            frozenset(numbers),
            tuple(dict.fromkeys(shown(found[start:end]) for start, end in spans)),
            len(found) - sum(end - start for start, end in spans),
            tuple((start, end) for start, end in spans),
        )


def holds_words(text: str, wanted: Sequence[str]) -> bool:
    """Whether `text` holds these words one after the other. A title is found this way, and never inside a word."""
    if not wanted:
        return False
    found = words(text)
    first, length = wanted[0], len(wanted)
    return any(
        word == first and found[at:at + length] == list(wanted) for at, word in enumerate(found)
    )


def decoded(text: str) -> Any:
    """The JSON value in a text, or the text itself. A file with a JSON value on each line counts as one list."""
    if text.lstrip()[:1] not in ("{", "[", '"'):
        return text
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        pass
    try:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    except (ValueError, RecursionError):
        return text


def strings(value: Any) -> Iterator[str]:
    """Every string in a value, with the strings of a JSON text inside a string."""
    waiting = [value]
    while waiting:
        each = waiting.pop()
        if isinstance(each, Mapping):
            waiting += [*each.keys(), *each.values()]
        elif isinstance(each, list | tuple):
            waiting += each
        elif isinstance(each, str):
            inner = decoded(each)
            if inner is each:
                yield each
            else:
                waiting.append(inner)


def _unescaped(text: str) -> str:
    """`text` without the escapes of a JSON or YAML string. A line break and the like end a word, as in the text."""
    def plain(match: re.Match[str]) -> str:
        mark = match[1]
        return chr(int(mark[1:], 16)) if len(mark) > 1 else " " if mark in "nrtbf" else mark

    # An escaped character outside the first plane is two escapes, which are one character only together.
    return _JSON_ESCAPE.sub(plain, text).encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def readings(text: str) -> Iterator[str]:
    """`text` as it stands, and as a program reads it: JSON, an address and HTML can each hide a name or a word, also
    one inside the other. A piece that was cut out of such a text is read in the same way."""
    waiting, seen = [text], set()
    while waiting:
        each = waiting.pop()
        if each in seen:
            continue
        seen.add(each)
        yield each
        waiting += strings(each)
        if "\\" in each:
            waiting.append(_unescaped(each))
        if _PERCENT.search(each):
            waiting += [unquote(each), unquote_plus(each)]
        if "&" in each:
            waiting.append(html.unescape(each))
