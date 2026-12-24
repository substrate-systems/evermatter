"""Which Records rows the words of a turn find: the matching rules, without a store, an index or a reply.

This module is the one statement of the rules. The word index only narrows the rows that `select` sees, and another
engine must give the same answer for the shared cases (`tests/fixtures/record_words/cases.json`). It holds no word
list: what is common comes from counts of rows, collections and pages, and from the stop words that the caller passes.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations, groupby
from types import MappingProxyType
from typing import NamedTuple

from . import bm25, text_scripts, working_set_index

NAME, LABEL, PHRASE = "name", "label", "phrase"
#: Signs that people type for an apostrophe and that `normalize` does not fold.
_APOSTROPHES = str.maketrans(dict.fromkeys("\u00b4\u2018\u02bc`", "'"))
NAME_WORDS, LABEL_WORDS, PHRASE_WORDS = 40, 4, 8
#: Characters of an unspaced run that count as one word when a value's length is measured.
RUN_CHARACTERS_PER_WORD = 3
#: The shortest word that counts, in a script with capital letters and in any other.
CASED_CHARACTERS, UNCASED_CHARACTERS = 3, 2
#: The shortest part of a word that an apostrophe splits.
SPLIT_CHARACTERS = 4
#: What one turn may look up: words, and stems over all words (a long unspaced sentence is one word of many stems).
TURN_WORDS, TURN_STEMS = 64, 256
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
    """One row of the store. Its collection, number and last change identify it."""

    collection: str
    row_id: int
    changed: int
    values: tuple[Value, ...] = field(compare=False)


class Turn(NamedTuple):
    """The words that are looked up, and whether the turn held more than the bounds allow."""

    words: tuple[Word, ...]
    cut: bool


class Match(NamedTuple):
    row: Row
    words: tuple[str, ...]


class Selection(NamedTuple):
    """The matching rows of each collection, best first, and how many further collections words would reach.

    ``left_out`` holds the words, uncommon on pages, that no row of `matches` holds although rows do: more rows or
    collections than the bound hold the word, or its rows stand in a further collection. ``telling`` holds the words of
    `matches` that are uncommon on pages. Nothing may say that memory has nothing for a word of either. ``left_in`` gives,
    for each word of ``left_out``, the collections whose rows hold it, those with the most of the known rows first, and
    ``open_ended`` holds the words that more rows hold than were read, so that further collections may hold them.
    """

    matches: dict[str, tuple[Match, ...]]
    omitted: int
    left_out: tuple[str, ...] = ()
    telling: frozenset[str] = frozenset()
    left_in: Mapping[str, Mapping[str, int]] = MappingProxyType({})
    open_ended: frozenset[str] = frozenset()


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


def _segments(piece: str) -> Iterable[str]:
    """The stretches of one piece with and without spaces between words, so "我的Zorblex线" gives the brand itself."""
    return ("".join(part) for _unspaced, part in groupby(piece, key=text_scripts.is_scriptio_continua))


def words_of(texts: Iterable[str], stopwords: Collection[str]) -> Turn:
    """The different words of `texts` that may find a row, in the order the person wrote them.

    What matters most comes first in `texts` (the caller's focus, then the turn), because the bounds cut the end.
    """
    words: list[Word] = []
    seen: set[str] = set()
    room = TURN_STEMS
    for piece in (piece for text in texts for token in working_set_index.tokens_of(text.translate(_APOSTROPHES))
                  if token not in stopwords for piece in _pieces(token)):
        for surface in _segments(piece):
            if surface in stopwords or surface.isdecimal() or not _long_enough(surface):
                continue
            for unit in bm25.token_units(surface, query=True):
                if unit.run:
                    stems = bm25.run_content_stems(unit.stems)
                    if any(stems == word.stems for word in words):
                        continue
                else:
                    # The unaccented form of a word is the same word.
                    stems = unit.stems
                    forms = {stem for form in bm25.token_units(surface) for stem in form.stems}.union(stems)
                    if forms & seen:
                        continue
                    seen |= forms
                if not stems:
                    continue
                if len(words) == TURN_WORDS or not room:
                    return Turn(tuple(words), True)
                words.append(Word(surface, stems[:room], unit.run))
                if len(stems) > room:
                    return Turn(tuple(words), True)
                room -= len(stems)
    return Turn(tuple(words), False)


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

    A spaced word has one stem. Of two unspaced runs, more than half of the shorter must stand in the longer, and a
    value may hold the word in several runs: "空调（遥控器）".
    """
    if not word.run:
        return tuple(stem for stem in word.stems if stem in value.stems)
    asked = frozenset(word.stems)
    held = frozenset().union(*(run for run in value.runs if 2 * len(asked & run) > min(len(asked), len(run))))
    return tuple(stem for stem in word.stems if stem in held)


def matched_text(word: Word, stems: Collection[str]) -> str:
    """What to tell the person: the word, or the longest stretch of an unspaced run that the row holds."""
    if not word.run:
        return word.text
    best = current = previous = ""
    for stem in word.stems:
        if stem not in stems:
            current = previous = ""
            continue
        overlap = next((size for size in range(len(stem) - 1, 0, -1) if previous.endswith(stem[:size])), 0)
        # Two stretches can end and start with the same character without standing together in the turn.
        current = joined if overlap and (joined := current + stem[overlap:]) in word.text else stem
        previous = stem
        best = max(best, current, key=len)
    return best


class Late(Exception):
    """The caller's time ran out before the rows were judged. There is no part of a result: a count could be too low."""


def select(words: Sequence[Word], rows: Iterable[Row], *, uncommon: Collection[str] | None,
           named: Collection[str] = (), late: Callable[[], bool] = lambda: False,
           doubted: Collection[str] = ()) -> Selection:
    """The rows that the words find.

    `uncommon` holds the stems that few enough pages hold (`page_cap`), or None when the page counts could not be
    read. `named` holds the collections that the turn reached by another strong route. Every bound counts the rows
    that hold a stem, or two stems in one value, so an index can answer it by reading one row more than the bound.
    `late` is asked before each row, and `Late` is raised once it says yes. `doubted` holds the collections whose rows
    may no longer be as given: they find rows, which the caller reads again, but `left_out` never rests on them.
    """
    rows = list(rows)
    few = frozenset(uncommon or ())
    places: dict[str, list[int]] = {}
    for at, word in enumerate(words):
        for stem in word.stems:
            places.setdefault(stem, []).append(at)
    # Rows stand here by their number: a row's own hash covers every stem of every value.
    held: dict[int, list[tuple[Value, dict[int, tuple[str, ...]]]]] = {}
    of_stem: dict[str, set[int]] = {stem: set() for stem in places}
    of_pair: dict[tuple[str, str], set[int]] = {}
    for number, row in enumerate(rows):
        if late():
            raise Late
        for value in row.values:
            present = value.stems.union(*value.runs) & places.keys()
            for stem in present:
                of_stem[stem].add(number)
            uncommon_at: dict[int, list[str]] = {}
            for stem in present & few:
                for at in places[stem]:
                    uncommon_at.setdefault(at, []).append(stem)
            # Two stems of one unspaced run make no pair, and such a run can hold hundreds of them.
            for stems, later in combinations(uncommon_at.values(), 2):
                for one in stems:
                    for two in later:
                        of_pair.setdefault((min(one, two), max(one, two)), set()).add(number)
            by_word = {at: stems for at in sorted({at for stem in present for at in places[stem]})
                       if (stems := shared(value, words[at]))}
            if by_word:
                held.setdefault(number, []).append((value, by_word))
    distinctive = {stem for stem in few & places.keys() if len(of_stem[stem]) <= WORD_ROWS
                   and len({rows[number].collection for number in of_stem[stem]}) <= WORD_COLLECTIONS}

    def reaches(value: Value, by_word: dict[int, tuple[str, ...]]) -> bool:
        """Whether this value alone finds its row, whatever else the turn reached."""
        if value.kind != PHRASE and any(stem in distinctive for stems in by_word.values() for stem in stems):
            return True
        pairing = [(at, uncommon_ones) for at, stems in by_word.items() if (uncommon_ones := [s for s in stems if s in few])]
        # A stem that both words have is one name said twice, and no pair.
        return any(len(of_pair[min(one, two), max(one, two)]) <= WORD_ROWS
                   for (at, stems), (other, later) in combinations(pairing, 2)
                   for one in stems if one not in words[other].stems for two in later if two not in words[at].stems)

    def spoken(number: int) -> dict[int, set[str]]:
        """The words that the row holds, each with its stems. A word that adds no stem to the earlier ones is left out."""
        by_word: dict[int, set[str]] = {}
        for _value, stems_of in held[number]:
            for at, stems in stems_of.items():
                by_word.setdefault(at, set()).update(stems)
        known: set[str] = set()
        kept = {}
        for at in sorted(by_word):
            if by_word[at] - known:
                kept[at] = by_word[at]
            known |= by_word[at]
        return kept

    inside = {(stem, name): sum(rows[number].collection == name for number in holding)
              for stem, holding in of_stem.items() for name in named}
    #: The matching rows, each with its place in the order and the words that it holds.
    found: dict[int, tuple[tuple[bool, int, int, int], dict[int, set[str]]]] = {}
    for number, values in held.items():
        if late():
            raise Late
        row = rows[number]
        alone = any(reaches(value, by_word) for value, by_word in values)
        if alone or row.collection in named and any(inside[stem, row.collection] <= WORD_ROWS for _value, by_word in values
                                                    for stems in by_word.values() for stem in stems):
            said = spoken(number)
            # Rows that the words find by themselves come first, so naming a collection never moves them down.
            found[number] = (not alone, -len(said), -row.changed, -row.row_id), said

    def match(number: int) -> Match:
        return Match(rows[number], tuple(dict.fromkeys(
            matched_text(words[at], stems) for at, stems in found[number][1].items())))

    grouped: dict[str, list[int]] = {}
    for number in sorted(found, key=lambda number: found[number][0]):
        grouped.setdefault(rows[number].collection, []).append(number)
    by_words = sorted((name for name in grouped if name not in named),
                      key=lambda name: (found[grouped[name][0]][0][:3], name))
    served = [name for name in named if name in grouped] + by_words[:REACHED_BY_WORDS]

    def stems_in(names: Iterable[str]) -> set[str]:
        return {stem for name in names for number in grouped[name] for stems in found[number][1].values() for stem in stems}

    unshown = {stem for stem in few & places.keys() if any(rows[number].collection not in doubted for number in of_stem[stem])}
    unshown &= unshown - distinctive | stems_in(name for name in by_words[REACHED_BY_WORDS:] if name not in doubted)
    unshown -= stems_in(served)
    left_in: dict[str, dict[str, int]] = {}
    open_ended: set[str] = set()
    for word in words:
        if stems := [stem for stem in word.stems if stem in unshown]:
            # Of an unspaced run only one stem is named: the rows were counted by stem, so perhaps no row holds the rest.
            said = stems[0] if word.run else word.text
            known = Counter(name for number in of_stem[stems[0]] if (name := rows[number].collection) not in doubted)
            left_in[said] = dict(sorted(known.items(), key=lambda held_in: (-held_in[1], held_in[0])))
            if len(of_stem[stems[0]]) > WORD_ROWS:
                open_ended.add(said)
            unshown -= {*stems}
    telling = {matched_text(words[at], stems) for name in served for number in grouped[name]
               for at, stems in found[number][1].items() if stems & few}
    return Selection({name: tuple(match(number) for number in grouped[name]) for name in served},
                     len(by_words[REACHED_BY_WORDS:]), tuple(left_in), frozenset(telling), left_in, frozenset(open_ended))
