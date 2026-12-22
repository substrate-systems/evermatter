"""Which Records rows the words of a turn find: the matching rules, without a store, an index or a reply.

This module is the one statement of the rules. The word index only narrows the rows that `select` sees, and another
engine must give the same answer for the shared cases (`tests/fixtures/record_words/cases.json`). It holds no word
list: what is common comes from counts of rows, collections and pages, and from the stop words that the caller passes.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from . import bm25, working_set_index

NAME, LABEL, PHRASE = "name", "label", "phrase"
#: Signs that people type for an apostrophe and that `normalize` does not fold.
_APOSTROPHES = str.maketrans({"\u00b4": "'", "`": "'"})
NAME_WORDS, LABEL_WORDS, PHRASE_WORDS = 40, 4, 8
#: Characters of an unspaced run that count as one word when a value's length is measured.
RUN_CHARACTERS_PER_WORD = 3
#: The shortest word that counts, in a script with capital letters and in any other.
CASED_CHARACTERS, UNCASED_CHARACTERS = 3, 2
#: The shortest part of a word that an apostrophe splits.
SPLIT_CHARACTERS = 4
#: What one turn may look up: words, and stems over all words (a long unspaced sentence is one word of many stems).
TURN_WORDS, TURN_STEMS = 32, 64
#: A stem is distinctive while at most this many rows and collections hold it.
WORD_ROWS, WORD_COLLECTIONS = 25, 2
#: At most this many collections are served because of words alone.
REACHED_BY_WORDS = 2


@dataclass(frozen=True)
class Word:
    """One word of the turn: how the person wrote it, and its stems. An unspaced run has one stem for each bigram."""

    text: str
    stems: tuple[str, ...]
    run: bool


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
            # An English contraction is no name. Elsewhere the apostrophe joins an article or an ending to a word, and
            # the word is the longest part, the later of two.
            longest = max(reversed(part.split("'")), key=len)
            if len(longest) >= SPLIT_CHARACTERS:
                yield longest


def _long_enough(piece: str) -> bool:
    cased = piece.upper() != piece.lower()
    return len(piece) >= (CASED_CHARACTERS if cased else UNCASED_CHARACTERS)


def words_of(texts: Iterable[str], stopwords: Collection[str]) -> tuple[Word, ...]:
    """The different words of a turn that may find a row, in the order the person wrote them.

    A stem belongs to the first word that has it, so a name that is said twice stays one word.
    """
    words: list[Word] = []
    seen: set[str] = set()
    for text in texts:
        for token in working_set_index.tokens_of(text.translate(_APOSTROPHES)):
            if token in stopwords:
                continue
            for piece in _pieces(token):
                if piece in stopwords or piece.isdecimal():
                    continue
                units = bm25.token_units(piece, query=True)
                for unit in units:
                    surface = piece if len(units) == 1 else "".join(unit.stems)
                    if not _long_enough(surface):
                        continue
                    if unit.run:
                        stems = tuple(stem for stem in bm25.run_content_stems(unit.stems) if stem not in seen)
                        forms = set(stems)
                    else:
                        # The unaccented form of a word is the same word.
                        forms = {stem for form in bm25.token_units(surface) for stem in form.stems} | set(unit.stems)
                        stems = () if forms & seen else unit.stems
                    stems = stems[:TURN_STEMS - sum(len(word.stems) for word in words)]
                    if stems and len(words) < TURN_WORDS:
                        seen |= forms
                        words.append(Word(piece, stems, unit.run))
    return tuple(words)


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


def shared(value: Value, word: Word) -> tuple[str, ...]:
    """The stems by which the value holds the word; none when it does not hold it.

    A spaced word has one stem. Of two unspaced runs, more than half of the shorter must stand in the longer.
    """
    if not word.run:
        return tuple(stem for stem in word.stems if stem in value.stems)
    asked = frozenset(word.stems)
    for run in value.runs:
        if 2 * len(asked & run) > min(len(asked), len(run)):
            return tuple(stem for stem in word.stems if stem in run)
    return ()


def matched_text(word: Word, stems: Collection[str]) -> str:
    """What to tell the person: the word, or the longest stretch of an unspaced run that the row holds."""
    if not word.run:
        return word.text
    best = current = ""
    for at in range(len(word.text) - 1):
        pair = word.text[at:at + 2]
        current = (current + pair[1] if current else pair) if pair in stems else ""
        best = max(best, current, key=len)
    return best or word.text


def select(words: Sequence[Word], rows: Iterable[Row], *, uncommon: Collection[str] | None,
           named: Collection[str] = ()) -> Selection:
    """The rows that the words find.

    `uncommon` holds the stems that few enough pages hold (`page_cap`), or None when the page counts could not be
    read. `named` holds the collections that the turn reached by another strong route. Every bound counts the rows
    that hold a stem, or two stems in one value, so an index can answer it by reading one row more than the bound.
    """
    rows = list(rows)
    held: dict[Row, list[tuple[Value, dict[int, tuple[str, ...]]]]] = {}
    of_stem: dict[str, set[Row]] = {stem: set() for word in words for stem in word.stems}
    of_pair: dict[tuple[str, str], set[Row]] = {}
    for row in rows:
        for value in row.values:
            tokens = value.stems.union(*value.runs)
            spoken = [[stem for stem in word.stems if stem in tokens] for word in words]
            for stems in spoken:
                for stem in stems:
                    of_stem[stem].add(row)
            for at, stems in enumerate(spoken):
                for later in spoken[at + 1:]:
                    for pair in ((one, two) for one in stems for two in later):
                        of_pair.setdefault(pair, set()).add(row)
            by_word = {at: stems for at, word in enumerate(words) if (stems := shared(value, word))}
            if by_word:
                held.setdefault(row, []).append((value, by_word))

    def distinctive(stem: str) -> bool:
        return stem in uncommon and len(of_stem[stem]) <= WORD_ROWS and len(
            {row.collection for row in of_stem[stem]}) <= WORD_COLLECTIONS

    def reaches(value: Value, by_word: dict[int, tuple[str, ...]]) -> bool:
        """Whether this value alone finds its row, whatever else the turn reached."""
        if uncommon is None:
            return False
        if value.kind != PHRASE and any(distinctive(stem) for stems in by_word.values() for stem in stems):
            return True
        return any(one in uncommon and two in uncommon and len(of_pair[one, two]) <= WORD_ROWS
                   for at, stems in by_word.items() for other, later in by_word.items() if at < other
                   for one in stems for two in later)

    inside = {(stem, name): sum(row.collection == name for row in holding)
              for stem, holding in of_stem.items() for name in named}
    found: dict[Row, bool] = {}
    for row, values in held.items():
        if any(reaches(value, by_word) for value, by_word in values):
            found[row] = True
        elif row.collection in named and any(inside[stem, row.collection] <= WORD_ROWS
                                             for _value, by_word in values for stems in by_word.values() for stem in stems):
            found[row] = False

    def rank(row: Row) -> tuple[bool, int, int, int]:
        # Rows that the words find by themselves come first, so naming a collection never moves them down.
        return not found[row], -len({at for _value, by_word in held[row] for at in by_word}), -row.changed, -row.row_id

    def match(row: Row) -> Match:
        parts = {at: matched_text(words[at], stems) for _value, by_word in held[row] for at, stems in by_word.items()}
        return Match(row, tuple(parts[at] for at in sorted(parts)))

    grouped: dict[str, list[Row]] = {}
    for row in sorted(found, key=rank):
        grouped.setdefault(row.collection, []).append(row)
    by_words = sorted((name for name in grouped if name not in named), key=lambda name: (rank(grouped[name][0])[:3], name))
    served = [name for name in named if name in grouped] + by_words[:REACHED_BY_WORDS]
    return Selection({name: tuple(match(row) for row in grouped[name]) for name in served},
                     len(by_words[REACHED_BY_WORDS:]))
