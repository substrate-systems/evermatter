"""Which Records rows the words of a turn find: the matching rules, without a store, an index or a reply.

This module is the one statement of the rules. The word index only narrows the rows that `select` sees, and another
engine must give the same answer for the shared cases (`tests/fixtures/record_words/cases.json`). It holds no word
list: what is common comes from counts of rows, collections and pages, and from the stop words that the caller passes.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from . import bm25, working_set_index

NAME, LABEL, PHRASE = "name", "label", "phrase"
NAME_WORDS, LABEL_WORDS, PHRASE_WORDS = 40, 4, 8
#: Characters of an unspaced run that count as one word when a value's length is measured.
RUN_CHARACTERS_PER_WORD = 3
#: The shortest word that counts, in a script with capital letters and in any other.
CASED_CHARACTERS, UNCASED_CHARACTERS = 3, 2
#: The shortest part of a word that an apostrophe splits.
SPLIT_CHARACTERS = 4
TURN_WORDS = 32
#: A word is distinctive while at most this many rows and collections hold it.
WORD_ROWS, WORD_COLLECTIONS = 25, 2
#: At most this many collections are served because of words alone.
REACHED_BY_WORDS = 2


@dataclass(frozen=True)
class Word:
    """One word of the turn: how the person wrote it, and the unit that is compared."""

    text: str
    unit: bm25.TokenUnit


@dataclass(frozen=True)
class Value:
    """One indexed value of a row: its class, the stems of its spaced words and the bigrams of each unspaced run."""

    kind: str
    stems: frozenset[str]
    runs: tuple[frozenset[str], ...]


@dataclass(frozen=True)
class Row:
    collection: str
    row_id: int
    changed: int
    values: tuple[Value, ...]


class Match(NamedTuple):
    row: Row
    words: tuple[str, ...]


class Selection(NamedTuple):
    """The matching rows of each collection, best first, and how many further collections words would reach."""

    matches: dict[str, tuple[Match, ...]]
    omitted: int


def page_cap(pages: int) -> int:
    """The number of pages that may hold a word that counts as uncommon: 1 in 100, and never fewer than 20."""
    return max(20, -(-max(0, pages) // 100))


def _pieces(token: str) -> Iterable[str]:
    """The parts of one surface token that may count: hyphens split first, then apostrophes."""
    for part in token.split("-"):
        part = part.removesuffix("'s").strip("'")
        if "'" not in part:
            yield part
        elif not part.endswith("n't"):
            # An English contraction is no name. Elsewhere the apostrophe joins an article or an ending to a word.
            yield from (piece for piece in part.split("'") if len(piece) >= SPLIT_CHARACTERS)


def _long_enough(piece: str) -> bool:
    cased = piece.upper() != piece.lower()
    return len(piece) >= (CASED_CHARACTERS if cased else UNCASED_CHARACTERS)


def words_of(texts: Iterable[str], stopwords: Collection[str]) -> tuple[Word, ...]:
    """The different words of a turn that may find a row, in the order the person wrote them."""
    found: dict[tuple[str, ...], Word] = {}
    for text in texts:
        for token in working_set_index.tokens_of(text):
            if token in stopwords:
                continue
            for piece in _pieces(token):
                if piece in stopwords or piece.isnumeric() or not _long_enough(piece):
                    continue
                for unit in bm25.token_units(piece, query=True):
                    if unit.stems:
                        found.setdefault(unit.stems, Word(piece, unit))
    return tuple(found.values())[:TURN_WORDS]


def value_of(text: str, *, names_row: bool) -> Value | None:
    """The indexed form of a field's text, or None when it is too long to name anything."""
    units = bm25.token_units(text)
    length = sum(-(-(len(unit.stems) + 1) // RUN_CHARACTERS_PER_WORD) if unit.run else 1 for unit in units)
    if not length:
        return None
    if names_row and length <= NAME_WORDS:
        kind = NAME
    elif length <= LABEL_WORDS:
        kind = LABEL
    elif length <= PHRASE_WORDS:
        kind = PHRASE
    else:
        return None
    return Value(kind, frozenset(stem for unit in units if not unit.run for stem in unit.stems),
                 tuple(frozenset(bm25.run_content_stems(unit.stems)) for unit in units if unit.run))


def holds(value: Value, word: Word) -> bool:
    """Whether the value holds the word. Of two unspaced runs, more than half of the shorter stands in the longer."""
    if not word.unit.run:
        return any(stem in value.stems for stem in word.unit.stems)
    asked = frozenset(bm25.run_content_stems(word.unit.stems))
    return any(2 * len(asked & run) > min(len(asked), len(run)) for run in value.runs)


def select(words: Sequence[Word], rows: Iterable[Row], *, uncommon: Collection[Word] | None,
           named: Mapping[str, str] | Collection[str] = ()) -> Selection:
    """The rows that the words find.

    `uncommon` holds the words that few enough pages hold (`page_cap`), or None when the page counts could not be
    read. `named` holds the collections that the turn reached by another strong route.
    """
    rows = list(rows)
    holding = {word: [(row, value) for row in rows for value in row.values if holds(value, word)] for word in words}
    of_word = {word: {row for row, _value in held} for word, held in holding.items()}
    matching: set[Row] = set()
    if uncommon is not None:
        eligible = [word for word in words if word in uncommon]
        for word in eligible:
            held = of_word[word]
            if len(held) <= WORD_ROWS and len({row.collection for row in held}) <= WORD_COLLECTIONS:
                matching |= {row for row, value in holding[word] if value.kind != PHRASE}
        for at, word in enumerate(eligible):
            for other in eligible[at + 1:]:
                both = {row for row, value in holding[word] if holds(value, other)}
                if len(both) <= WORD_ROWS:
                    matching |= both
    for collection in named:
        for held in of_word.values():
            inside = {row for row in held if row.collection == collection}
            if len(inside) <= WORD_ROWS:
                matching |= inside

    def rank(row: Row) -> tuple[int, int, int]:
        return -sum(row in held for held in of_word.values()), -row.changed, -row.row_id

    grouped: dict[str, list[Row]] = {}
    for row in sorted(matching, key=rank):
        grouped.setdefault(row.collection, []).append(row)
    by_words = sorted((name for name in grouped if name not in named),
                      key=lambda name: (rank(grouped[name][0])[:2], name))
    served = [name for name in named if name in grouped] + by_words[:REACHED_BY_WORDS]
    return Selection(
        {name: tuple(Match(row, tuple(word.text for word in words if row in of_word[word])) for row in grouped[name])
         for name in served},
        len(by_words[REACHED_BY_WORDS:]))
