"""Whole names of Records rows, independent of the word lookup's stems."""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import activation_conventions, bm25, text_scripts
from .record_words import RUN_CHARACTERS_PER_WORD

MAX_CHARS = 300
MAX_WORDS = 8
TURN_WORDS = 512
MAX_ROWS = 5
MAX_COLLECTIONS = 3
APOSTROPHES = "'\u2019\u2018\u02bc\u00b4\uff07`"
_REMOVE = str.maketrans("", "", APOSTROPHES)


def enabled() -> bool:
    return os.environ.get("EVERMATTER_RECALL_ROW_NAMES", "").strip().casefold() != "off"


def stopwords(root: Path) -> frozenset[str]:
    return frozenset(fold(word) for word in activation_conventions.load_conventions(root).conventions.stopwords)


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKC", text.translate(_REMOVE)).casefold()
    if text.isascii():
        return text
    return unicodedata.normalize("NFC", "".join(
        c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)))


def keys(text: str, stops: Collection[str]) -> tuple[str, ...]:
    if len(text) > MAX_CHARS:
        return ()
    runs, parts, characters = bm25._scanner()
    words = []
    for token in runs.findall(fold(text)):
        for part in parts.finditer(token):
            words.append(" ".join(bm25._run_unit(part[0], characters).stems) if part["run"] else part[0])
    if not words:
        return ()
    first = 0
    while len(words) - first > 2 and words[first] in stops:
        first += 1
    whole = " ".join(words)
    return (whole, " ".join(words[first:])) if first else (whole,)


@dataclass(frozen=True)
class Stretch:
    source: int
    start: int
    end: int
    text: str
    real: int
    weak: bool


def _pieces(text: str):
    """Keep offsets in the original spelling, including marks inside a word."""
    start, run = None, False
    for at, c in enumerate(text):
        # nosemgrep: ep-lexical-intent -- apostrophe signs, punctuation and no words
        if c in APOSTROPHES or unicodedata.category(c).startswith("M"):
            continue
        follows = text_scripts.is_scriptio_continua(c)
        if start is not None and (run or follows or not c.isalnum()):
            yield start, at, run
            start = None
        if start is None and c.isalnum():
            start, run = at, follows
    if start is not None:
        yield start, len(text), run


def stretches(texts: Sequence[str], stops: Collection[str]) -> tuple[dict[str, list[Stretch]], bool]:
    """The lookup never joins the end of the focus to the start of the message."""
    found: dict[str, list[Stretch]] = {}
    left, cut = TURN_WORDS, False
    for source, text in enumerate(texts):
        pieces = []
        run_size = 0
        for start, end, run in _pieces(text):
            run_size = run_size + 1 if run and pieces and pieces[-1][1] == start else int(run)
            if not run or run_size % RUN_CHARACTERS_PER_WORD == 1:
                if not left:
                    cut = True
                    break
                left -= 1
            # nosemgrep: ep-lexical-intent -- apostrophe signs, punctuation and no words
            while end > start and text[end - 1] in APOSTROPHES:
                end -= 1
            pieces.append((start, end, run))
        for i, (start, _, _) in enumerate(pieces):
            before = text[pieces[i - 1][1]:start] if i else ""
            initial = not i or any(c in ".!?。！？\n" for c in before)
            size = real = run_size = 0
            for j in range(i, len(pieces)):
                at, end, run = pieces[j]
                run_size = run_size + 1 if run and j > i and pieces[j - 1][1] == at else int(run)
                if not run or run_size % RUN_CHARACTERS_PER_WORD == 1:
                    size += 1
                if size > MAX_WORDS:
                    break
                apostrophe = max((k for k in range(at, end) if text[k] in APOSTROPHES), default=at)
                for last in ([apostrophe, end] if apostrophe > at else [end]):
                    raw = text[start:last]
                    variants = keys(raw, stops)
                    if not variants or variants[0].replace(" ", "").isdecimal():
                        continue
                    weight = int(run_size % RUN_CHARACTERS_PER_WORD == 1) if run else int(fold(text[at:last]) not in stops)
                    weak = (raw.lower() == raw.upper() or
                            (any(c.isupper() for c in raw) and (not initial or (i == 0 and j + 1 == len(pieces) and not cut))))
                    found.setdefault(variants[0], []).append(Stretch(source, start, last, raw, real + weight, weak))
                real += int(run_size % RUN_CHARACTERS_PER_WORD == 1) if run else int(fold(text[at:end]) not in stops)
    return found, cut


@dataclass(frozen=True)
class Group:
    field: str
    key: str
    text: str
    count: int
    weak: bool
    counted: bool

    def holds(self, value, stops):
        return (not self.counted and isinstance(value, str) and self.key in keys(value, stops)
                and (not self.weak or value == self.text))
