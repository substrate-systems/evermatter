"""Whole names of Records rows, independent of the word lookup's stems."""

from __future__ import annotations

import os
import re
import unicodedata
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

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
    return _folded(frozenset(activation_conventions.load_conventions(root).conventions.stopwords))


@lru_cache(maxsize=16)
def _folded(words: frozenset[str]) -> frozenset[str]:
    return frozenset(map(fold, words))


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKC", text.translate(_REMOVE)).casefold()
    if text.isascii():
        return text
    return unicodedata.normalize("NFC", "".join(
        c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c)))


@lru_cache(maxsize=16)
def _stop_stems(stops: frozenset[str]) -> frozenset[str]:
    return frozenset(stem for stop in stops for stem in bm25.tokenize(stop))


def context_stems(text: str, stops: frozenset[str], *, query: bool = False) -> set[str]:
    """The project's word stems and content pairs, excluding the stems of vault stopwords."""
    return {stem for unit in bm25.token_units(text, query=query)
            for stem in (bm25.run_content_stems(unit.stems) if unit.run else unit.stems)
            if not stem.isdecimal()} - _stop_stems(stops)


def inside_short_run(text: str, span: Stretch) -> bool:
    """A name of at most three characters with an unspaced letter touching it."""
    chars = [c for c in span.text if not unicodedata.category(c).startswith("M")]
    if len(chars) > RUN_CHARACTERS_PER_WORD or not all(text_scripts.is_scriptio_continua(c) for c in chars):
        return False
    before = span.start - 1
    while before >= 0 and unicodedata.category(text[before]).startswith("M"):
        before -= 1
    return any(0 <= at < len(text) and text_scripts.is_scriptio_continua(text[at]) and text[at].isalnum()
               for at in (before, span.end))


def outside_names(text: str, spans: Sequence[Stretch], source: int, stops: frozenset[str]) -> set[str]:
    """Read the words between occurrences of this name, never joining their two edges."""
    outside = set()
    end = 0
    for span in spans:
        if span.source != source:
            continue
        if span.start > end:
            outside.update(context_stems(text[end:span.start], stops, query=True))
        end = max(end, span.end)
    outside.update(context_stems(text[end:], stops, query=True))
    return outside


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
    #: Written as a weak name must be: with a capital away from the start of a sentence, or as the whole text.
    weak: bool
    #: Whether a weak name that finds no row here is still worth a title lookup. One common word in small letters is not.
    likely: bool


#: How the key of a piece joins the words before it: as further words, as the next character of one unspaced run, or only
#: by keying the whole stretch, because a character there changes its neighbour.
_WORDS, _RUN, _WHOLE = range(3)


class _Piece(NamedTuple):
    """One spaced word, or one character of an unspaced run, with its marks: offsets in the original spelling."""

    start: int
    end: int
    run: bool
    #: None when the piece is too long for a key.
    key: str | None
    joins: int
    #: Where its last apostrophe stands, 0 for none.
    quote: int


@lru_cache(maxsize=1)
def _splitter() -> re.Pattern[str]:
    signs = re.escape(APOSTROPHES)
    more = signs + bm25._mark_class()
    continua = text_scripts.continua_character_class()
    # One apostrophe is a letter to Python. It goes on a piece and never starts one. The first form is the third for a
    # plain word, which needs no look at each character.
    return re.compile(f"[0-9A-Za-z]++(?![^\\x00-\\x7f]|[{signs}])|(?![{signs}])(?:(?P<run>(?=[{continua}])[^\\W_][{more}]*)"
                      f"|[^\\W_](?:(?![{continua}])[^\\W_]|[{more}])*)")


@lru_cache(maxsize=16384)
def _form(found: str, run: bool) -> tuple[int, str | None, bool, int]:
    """The length of one piece without the apostrophes at its end, its key, whether a piece that touches it can change
    that key, and where its last apostrophe stands."""
    if found.isascii() and found.isalnum() and len(found) <= MAX_CHARS:
        return len(found), found.lower(), False, 0
    raw = found.rstrip(APOSTROPHES)
    quote = max(0, *(raw.rfind(sign) for sign in APOSTROPHES))
    if len(raw) > MAX_CHARS:
        return len(raw), None, True, quote
    folded, key = fold(raw), next(iter(keys(raw, ())), "")
    if not key or "\u1161" <= key[0] <= "\u11ff":
        steady = False  # Such a second letter of a Hangul syllable takes the one before it in.
    elif run:
        steady = (key == folded and text_scripts.is_scriptio_continua(key[0])
                  and len(bm25._scanner()[2].findall(key)) == 1)
    else:
        steady = not text_scripts.contains_scriptio_continua(folded)
    return len(raw), key, not steady, quote


def _pieces(text: str, left: int) -> tuple[list[_Piece], int, bool]:
    """The pieces of the first `left` words of `text`, how many words are left after them, and whether that cut it."""
    pieces: list[_Piece] = []
    new = tuple.__new__  # A long text has many pieces, and the class's own constructor is slow.
    end = size = 0
    run_before = loose_before = False
    for found in _splitter().finditer(text):
        start, run = found.start(), found.lastindex is not None
        size = size + 1 if run and pieces and end == start else int(run)
        if not run or size % RUN_CHARACTERS_PER_WORD == 1:
            if not left:
                return pieces, 0, True
            left -= 1
        length, key, loose, quote = _form(found[0], run)
        if not pieces or start == end + 1 and text[end] == " ":
            joins = _WORDS
        elif end == start or not (gap := text[end:start].translate(_REMOVE)):
            joins = _WHOLE if loose or loose_before else _RUN if run and run_before else _WORDS
        else:
            joins = (_WORDS if gap.isascii() or len(gap) > MAX_CHARS or not any(c.isalnum() for c in fold(gap))
                     else _WHOLE)
        end, run_before, loose_before = start + length, run, loose
        pieces.append(new(_Piece, (start, end, run, key, joins, quote and start + quote)))
    return pieces, left, False


def held_stretches(texts: Sequence[str], stops: Collection[str], ask: Callable[[list[str], dict[str, str]], bool],
                   *, ends: list[int] | None = None) -> tuple[dict[str, list[Stretch]], bool]:
    """The stretches of `texts` whose key an index holds, by key in the order of the text, and whether that is not all.

    `ask` writes for each key the first key of the index that is not before it, and says whether it could answer all. The
    walk takes a further word only while some key of the index begins with the words so far, so a long text costs few
    questions. It never joins the end of one text to the start of the next. If given, `ends` receives the last
    offset read in each text so that evidence for the stretches can be read under the same bound.
    """
    read, whole, left, cut = [], [], TURN_WORDS, False
    for text in texts:
        pieces, left, short = _pieces(text, left)
        cut = cut or short
        read.append(pieces)
        whole.append(not cut)
        if ends is not None:
            ends.append(pieces[-1].end if pieces else 0)
    held: list[tuple[int, int, int, int, int, str]] = []
    nearest: dict[str, str] = {}
    # Each open stretch: its text, its first and last piece, its key, its size in words, the pieces of its last run, and
    # the characters that its key holds of that run, 0 when they are unknown.
    quoted = any(piece.quote for pieces in read for piece in pieces)
    # Most pieces begin no key, so they are asked for first and open no stretch.
    finished = ask(list({piece.key for pieces in read for piece in pieces if piece.key}), nearest)
    begins = {key for key, found in nearest.items() if found.startswith(key)} | {None, ""}
    level = [(source, at, at, piece.key, 1, int(piece.run), int(piece.run))
             for source, pieces in enumerate(read) for at, piece in enumerate(pieces)
             if piece.key in begins or piece.quote or at + 1 < len(pieces) and pieces[at + 1].joins == _WHOLE]
    while level and finished:
        wanted = dict.fromkeys([stretch[3] for stretch in level])
        # A last word is also tried without what follows its last apostrophe.
        shorter = [(source, first, last, quote, key) for source, first, last, *_ in level * quoted
                   if (quote := read[source][last].quote)
                   for key in keys(texts[source][read[source][first].start:quote], ())]
        wanted.update((stretch[4], None) for stretch in shorter)
        fresh = [key for key in wanted if key and key not in nearest]
        finished = not fresh or ask(fresh, nearest)
        held += [(source, read[source][first].start, quote, first, last, key)
                 for source, first, last, quote, key in shorter if nearest.get(key) == key]
        longer = []
        for source, first, last, key, size, run, joined in level:
            found = nearest.get(key, "") if key else ""
            pieces = read[source]
            if key and not found.startswith(key) and (last + 1 == len(pieces) or pieces[last + 1].joins != _WHOLE):
                continue
            if key and found == key:
                held.append((source, pieces[first].start, pieces[last].end, first, last, key))
            if last + 1 == len(pieces):
                continue
            start, end, runs, own, joins, _quote = pieces[last + 1]
            # A run of one character is keyed by it, and a longer one by its pairs, so "ab" goes on from "a" without a space.
            alone = joins == _RUN and joined < 2
            if key and not alone and joins != _WHOLE and found != key and found[len(key)] != " ":
                continue
            run = int(runs) + (run if runs and pieces[last].end == start else 0)
            size += not runs or run % RUN_CHARACTERS_PER_WORD == 1
            begin = pieces[first].start
            if size > MAX_WORDS or start - begin > MAX_CHARS:
                continue
            if own is None or end - begin > MAX_CHARS:
                key, joined = None, int(runs)
            elif joins == _WHOLE or joins == _RUN and not joined:
                key, joined = next(iter(keys(texts[source][begin:end], ())), ""), 0
            elif joins == _RUN:
                key, joined = f"{key}{own}" if alone else f"{key} {pieces[last].key}{own}", joined + 1
            else:
                key, joined = f"{key} {own}" if key and own else key or own, int(runs)
            longer.append((source, first, last + 1, key, size, run, joined))
        level = longer
    stretches: dict[str, list[Stretch]] = {}
    for source, _start, end, first, last, key in sorted(held):
        if not key.replace(" ", "").isdecimal():
            stretches.setdefault(key, []).append(
                _stretch(source, texts[source], read[source], first, last, end, stops, whole[source]))
    return stretches, cut or not finished


def _stretch(source: int, text: str, pieces: list[_Piece], first: int, last: int, end: int, stops: Collection[str],
             whole: bool) -> Stretch:
    real = run = 0
    for at in range(first, last + 1):
        piece = pieces[at]
        run = int(piece.run) + (run if piece.run and at > first and pieces[at - 1].end == piece.start else 0)
        real += (run % RUN_CHARACTERS_PER_WORD == 1 if piece.run
                 else fold(text[piece.start:end if at == last else piece.end]) not in stops)
    start = pieces[first].start
    raw = text[start:end]
    # nosemgrep: ep-lexical-intent -- the signs that end a sentence, and no words
    initial = not first or any(c in ".!?。！？\n" for c in text[pieces[first - 1].end:start])
    alone = not first and last + 1 == len(pieces) and whole
    weak = raw.lower() == raw.upper() or any(c.isupper() for c in raw) and (not initial or alone)
    return Stretch(source, start, end, raw, real, weak, real > 1 or weak or alone)


def stands(text: str, start: int, end: int, spelling: str, same: Callable[[str], str] = str) -> bool:
    """Whether `spelling` is written at this stretch of `text`, with the signs around it that its key leaves out."""
    name, written = same(spelling), same(text[start:end])
    before, after = same(text[max(0, start - MAX_CHARS):start]), same(text[end:end + MAX_CHARS])
    at = name.find(written)
    while at >= 0:
        if before.endswith(name[:at]) and after.startswith(name[at + len(written):]):
            return True
        at = name.find(written, at + 1)
    return False


def _under(spelling: str, key: str, *, article: bool) -> str:
    """The part of a stored spelling that this key stands for: all of it, or what follows its article."""
    while spelling and keys(spelling, ())[:1] != (key,):
        spelling = spelling.partition(" ")[2] if article else ""
    return spelling


def meant(text: str, span: Stretch, key: str, spellings: Collection[str], *, strong: bool,
          ) -> list[tuple[str, frozenset[str]]]:
    """The names of one key that the turn means at this stretch, each as it is told and with its stored spellings.

    Names that differ only in their signs share a key. The one written in the turn comes first, the longest if several
    stand at one place. A weak name means no other. A strong name keeps each other one after it, because the turn can
    leave a sign out, or end the sentence with one. Without a written one it means every spelling, as one name. A strong
    name is read without its case, accents and apostrophes, and the turn may leave the title's article out.
    """
    same = fold if strong else str
    names: dict[str, tuple[str, list[str]]] = {}
    for spelling in sorted(spellings):
        if name := _under(spelling, key, article=strong) or (spelling if strong else ""):
            names.setdefault(same(name), (name, []))[1].append(spelling)
    written = {form for form, (name, _) in names.items() if stands(text, span.start, span.end, name, same)}
    if not written:
        return [(span.text, frozenset(spellings))] if strong else []
    longest = max(map(len, written))
    told = sorted(names, key=lambda form: (form not in written, -len(form) if form in written else 0))
    return [(span.text if form == same(span.text) else names[form][0], frozenset(names[form][1])) for form in told
            if strong or form in written and len(form) == longest]


@dataclass(frozen=True)
class Group:
    """One name of the turn in one collection."""

    key: str
    #: The name as the turn writes it, or as a row does when the turn writes another spelling.
    text: str
    #: The fields that hold it, and those of them whose rows are shown. A part of the key that many rows share shows none.
    fields: tuple[str, ...]
    shown: tuple[str, ...]
    #: The stored spellings that the turn means.
    spellings: frozenset[str]
    #: The distinct rows that hold one of these spellings in one of these fields.
    count: int

    def held_in(self, record) -> tuple[str, ...]:
        """The fields through which a row with these current values is shown."""
        return tuple(name for name in self.shown if isinstance(record.get(name), str) and record[name] in self.spellings)
