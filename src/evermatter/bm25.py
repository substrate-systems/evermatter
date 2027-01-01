"""BM25Okapi over compiled KB pages, with incremental per-process caches.

The assembled corpus is retained with a freshness checkpoint. A complete,
small change delta repairs only the changed/deleted paths; cold starts, policy
changes, incomplete histories, and large deltas fall back to a full walk. The
per-doc token cache remains keyed by path + mtime, mirroring
`find.FrontmatterCache`, so unchanged documents are not re-tokenized on either
path. `BM25Okapi` itself is still reconstructed from the retained token lists
whenever the corpus changes (`rank_bm25` has no incremental add/remove API),
but that in-memory global-stat step is cheap relative to walking, admitting,
and reading the vault.

Tokenizer v2 (`tokenize`, `token_units`) reads every script and is
byte-identical to v1 on ASCII text:

- ASCII text keeps the v1 fast path: lowercase, `[a-z0-9]+`, English Snowball,
  so "regulation" matches a page with "regulator" exactly as before.
- Other text is NFKC-normalised and casefolded, then split into maximal runs
  of letters, digits and combining marks. A run splits again wherever it
  crosses between an unspaced script (Han, kana, Hangul, Thai, Lao, Khmer,
  Myanmar; declared in `text_scripts`) and a spaced one.
- An unspaced run emits overlapping two-character bigrams (a character is a
  base plus its combining marks); a one-character run emits that character.
- A spaced word is stemmed by its script, never by a guessed language: ASCII
  by English Snowball, all-Cyrillic by Russian, all-Greek by Greek,
  all-Armenian by Armenian; anything else is left as written.
- On the INDEX side only, a Latin word whose accents fold away also emits the
  folded form, so "zolvarn" finds "Zölvarn" while "Zölvarn" still matches its
  exact surface. The query side emits surface forms only, so no query term is
  counted twice.

The same stemmer is exposed to find.py for its stem-aware gates.
"""

from __future__ import annotations

import functools
import heapq
import logging
import math
import operator
import re
import threading
import unicodedata
from bisect import bisect_left
from collections import Counter, OrderedDict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, NamedTuple

from . import find as find_module
from . import freshness, recall_policy, text_scripts, unicode_forms

if TYPE_CHECKING:
    import numpy as np

    WordPosting = tuple[int, int] | np.ndarray
    _PostingBuilder = tuple[int, int] | dict[int, int]

log = logging.getLogger(__name__)

#: Version of the token contract. Persisted token stores (the lexical
#: catalogue) carry it inside their own schema version.
TOKENIZER_VERSION = 2

_TOKEN_RE = re.compile(r"[a-z0-9]+")

_STEMMER_LOCAL = threading.local()

#: The kanji that turns a counter into a question word (何度, 何時, 何月).
_QUESTION_KANJI = "\u4f55"

#: Snowball stemmer for a word whose letters are all in one of these scripts.
_SCRIPT_STEMMERS = {"cyrillic": "russian", "greek": "greek", "armenian": "armenian"}

# Above this fraction of the retained corpus, bounded per-path repair gives way
# to the existing full walk. The measurement supporting the value lives in the
# worker result for the change that introduced incremental corpus repair.
MAX_INCREMENTAL_REPAIR_FRACTION = 0.10


class _CorpusCacheEntry(NamedTuple):
    """One assembled corpus plus the provenance needed for safe delta repair.

    Keep the first three fields in the historical positional order: residency
    diagnostics intentionally read ``entry[2]`` without allocating projections.
    """

    cache_identity: tuple
    bm25: Any
    paths: list[str]
    tokens_by_path: dict[str, list[str]]
    checkpoint: freshness.RecallFreshnessCheckpoint
    policy_identity: tuple[str, str]


def _get_stemmer(language: str = "english"):
    """This thread's Snowball stemmer for `language` (they are not thread-safe)."""
    stemmers = getattr(_STEMMER_LOCAL, "stemmers", None)
    if stemmers is None:
        stemmers = _STEMMER_LOCAL.stemmers = {}
    stemmer = stemmers.get(language)
    if stemmer is None:
        import snowballstemmer

        stemmer = stemmers[language] = snowballstemmer.stemmer(language)
    return stemmer


@lru_cache(maxsize=16384)
def stem_word(word: str) -> str:
    """Memoized single-word stem, chosen by the word's script.

    ASCII words get English Snowball, exactly as tokenizer v1 did. A word whose
    letters are all Cyrillic, all Greek or all Armenian gets that script's
    stemmer. Anything else is returned unchanged: stemming by a guessed
    language could give a query and a page two different stems of one word.
    """
    if word.isascii():
        return _get_stemmer().stemWord(word)
    language = _SCRIPT_STEMMERS.get(text_scripts.uniform_letter_script(word) or "")
    if language is None:
        return word
    return _get_stemmer(language).stemWord(word)


class TokenUnit(NamedTuple):
    """The stems one spaced word or one unspaced run contributed.

    Corroboration and pairing rules count units, not stems: an accented word's
    folded variant and a run's many bigrams are one piece of evidence.
    """

    stems: tuple[str, ...]
    run: bool


def _mark_class() -> str:
    """Regex class body of every combining mark (Unicode M*)."""
    return text_scripts.character_tables()[0]


@lru_cache(maxsize=1)
def _scanner() -> tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]:
    """(token runs, script parts of a run, characters of an unspaced part).

    A token starts with a letter or number (`[^\\W_]` is exactly Unicode L*
    and N*) and continues with letters, numbers and combining marks. A mark
    never starts a token: without a base it is a stray diacritic ("it´s",
    "‾" after NFKC), exactly as `working_set_index` rules. Underscore and
    every punctuation mark separate, as `[a-z0-9]+` always did.
    """
    marks = _mark_class()
    continua = text_scripts.continua_character_class()
    runs = re.compile(f"[^\\W_](?:[^\\W_]|[{marks}])*")
    parts = re.compile(
        f"(?P<run>(?![{marks}])[{continua}](?:[{continua}]|[{marks}])*)"
        f"|(?P<word>(?:[^{continua}]|[{marks}])+)"
    )
    characters = re.compile(f"[^{marks}][{marks}]*|[{marks}]+")
    return runs, parts, characters


def _is_token_character(character: str) -> bool:
    """Can `character` appear inside a token (after a letter)?"""
    return _scanner()[0].fullmatch("a" + character) is not None


def _latin_fold(word: str) -> str | None:
    """`word` with its combining marks removed, when that changes a Latin word.

    Restricted to Latin: dropping marks destroys an Indic word and conflates
    Cyrillic й with и.
    """
    if word.isascii() or text_scripts.uniform_letter_script(word) != "latin":
        return None
    folded = unicode_forms.normalize(
        "NFC",
        "".join(
            character
            for character in unicode_forms.normalize("NFD", word)
            if unicodedata.category(character) != "Mn"
        ),
    )
    return folded if folded != word else None


@lru_cache(maxsize=16384)
def _word_unit(word: str, query: bool) -> TokenUnit:
    surface = stem_word(word)
    folded = None if query else _latin_fold(word)
    if folded is None:
        return TokenUnit((surface,), False)
    variant = stem_word(folded)
    stems = (surface,) if variant == surface else (surface, variant)
    return TokenUnit(stems, False)


def _run_unit(run: str, characters: re.Pattern[str]) -> TokenUnit:
    parts = characters.findall(run)
    if len(parts) < 2:
        return TokenUnit((run,), True)
    return TokenUnit(tuple(left + right for left, right in zip(parts, parts[1:], strict=False)), True)


#: Stretches of raw text between ASCII separators. An all-ASCII stretch is
#: exactly one v1 word; only a stretch holding a non-ASCII character is
#: normalised and scanned, so English prose with a typographic dash pays the
#: scanner only around the dash.
_STRETCH_RE = re.compile("[A-Za-z0-9\u0080-\U0010ffff]+")


def _normalized_tokens(stretch: str) -> list[str]:
    """Letter/number tokens of one non-ASCII stretch, after the raw-text
    table, NFKC and casefolding."""
    table = text_scripts.character_tables()[1]
    normalized = unicode_forms.normalize("NFKC", stretch.translate(table)).casefold()
    return _scanner()[0].findall(normalized)


def _nonascii_units(token: str, query: bool) -> list[TokenUnit]:
    """Units of one normalised token that holds a non-ASCII character."""
    _runs, parts, characters = _scanner()
    return [
        _run_unit(part.group(), characters)
        if part.lastgroup == "run"
        else _word_unit(part.group(), query)
        for part in parts.finditer(token)
    ]


def _scan_units(text: str, query: bool) -> list[TokenUnit]:
    """Units of non-ASCII `text`."""
    units: list[TokenUnit] = []
    for stretch in _STRETCH_RE.findall(text):
        if stretch.isascii():
            units.append(TokenUnit((stem_word(stretch.lower()),), False))
            continue
        for token in _normalized_tokens(stretch):
            if token.isascii():
                units.append(TokenUnit((stem_word(token),), False))
            else:
                units.extend(_nonascii_units(token, query))
    return units


def _scan_stems(text: str, query: bool) -> list[str]:
    """`_scan_units` flattened, without building a unit per ASCII word."""
    stems: list[str] = []
    for stretch in _STRETCH_RE.findall(text):
        if stretch.isascii():
            stems.append(stem_word(stretch.lower()))
            continue
        for token in _normalized_tokens(stretch):
            if token.isascii():
                stems.append(stem_word(token))
            else:
                for unit in _nonascii_units(token, query):
                    stems.extend(unit.stems)
    return stems


def token_units(text: str, *, query: bool = False) -> list[TokenUnit]:
    """The stems of `text` grouped by the word or unspaced run they came from.

    `query=True` is the query side: surface forms only, no folded variants.
    Flattening the units gives `tokenize(text, query=query)`.
    """
    if text.isascii():
        return [TokenUnit((stem_word(w),), False) for w in _TOKEN_RE.findall(text.lower())]
    return _scan_units(text, query)


class WrittenWord(NamedTuple):
    """One spaced word, or one whole unspaced run, before stemming.

    `forms` holds the word, then its accent-folded form on the index side when it has one.
    """

    forms: tuple[str, ...]
    run: bool


@lru_cache(maxsize=16384)
def _written(stretch: str, query: bool) -> tuple[WrittenWord, ...]:
    words: list[WrittenWord] = []
    for token in [stretch.lower()] if stretch.isascii() else _normalized_tokens(stretch):
        if token.isascii():
            words.append(WrittenWord((token,), False))
            continue
        for part in _scanner()[1].finditer(token):
            word, run = part.group(), part.lastgroup == "run"
            folded = None if run or query else _latin_fold(word)
            words.append(WrittenWord((word,) if folded is None else (word, folded), run))
    return tuple(words)


@lru_cache(maxsize=2)
def _broken_run(gap: str) -> re.Pattern[str]:
    continua = text_scripts.continua_character_class()
    return re.compile(f"([{continua}][{_mark_class()}]*){gap}(?=[{continua}])")


def unwrapped(text: str, *, spaced: bool = False) -> str:
    """`text` with each unspaced run in one piece that a single line break cuts in two: a sign breaks it anywhere.

    `spaced` joins a run across any white space.
    """
    return text if text.isascii() else _broken_run(r"\s+" if spaced else r"[ \t]*\r?\n[ \t]*").sub(r"\1", text)


def written_words(text: str, *, query: bool = False) -> Iterator[WrittenWord]:
    """The words of `text` as written: split, case-folded and accent-folded as `token_units` does, never stemmed."""
    return (word for stretch in _STRETCH_RE.finditer(text) for word in _written(stretch.group(), query))


def tokenize(text: str, *, query: bool = False) -> list[str]:
    """The stems of `text`, in order: index side by default, query side on request.

    On ASCII text both sides equal tokenizer v1 (lowercase, `[a-z0-9]+`,
    English Snowball). See the module docstring for everything else.
    """
    if text.isascii():
        return [stem_word(w) for w in _TOKEN_RE.findall(text.lower())]
    return _scan_stems(text, query)


def word_forms(word: str) -> tuple[str, ...]:
    """Index-side stems of one word: its stem, plus the stem of its
    accent-folded form when it is a Latin word with marks. An ASCII word is
    stemmed whole, exactly as `stem_word` always stemmed it. Symbols separate
    before NFKC, as in `tokenize`, so "Zorblex™" is `zorblex`."""
    if word.isascii():
        return (stem_word(word),)
    table = text_scripts.character_tables()[1]
    parts = unicode_forms.normalize("NFKC", word.translate(table)).casefold().split()
    return tuple(
        dict.fromkeys(stem for part in parts for stem in _word_unit(part, False).stems)
    )


def indexed_forms(stem: str) -> tuple[str, ...]:
    """The index-side stems that stand where the query side has `stem`, in index order.

    The index keeps a Latin word with marks as its stem followed by the stem of its accent-folded form, so a
    phrase of query-side stems matches the index only with both. Such a stem is the word itself, because
    `stem_word` leaves a non-ASCII Latin word unchanged. Any other stem is its own only form and is never
    stemmed again.
    """
    return _word_unit(stem, False).stems if _latin_fold(stem) is not None else (stem,)


def first_stem_span(text: str, stems) -> tuple[int, int] | None:
    """`(start, length)` in `text` of the first word or run carrying one of
    `stems` on its index side, or None. Offsets are into `text` as given; inside
    an unspaced run the matching bigram itself is located when normalisation
    kept the run's length."""
    runs = _scanner()[0]
    for match in runs.finditer(text):
        word = match.group()
        for unit in token_units(word):
            hit = next((stem for stem in unit.stems if stem in stems), None)
            if hit is None:
                continue
            if unit.run:
                normalized = unicode_forms.normalize("NFKC", word).casefold()
                offset = normalized.find(hit)
                if offset >= 0 and len(normalized) == len(word):
                    return match.start() + offset, len(hit)
            return match.start(), len(word)
    return None


def run_content_stems(stems) -> tuple[str, ...]:
    """The distinct bigrams of an unspaced run that carry its content.

    Japanese writes particles and inflections in hiragana, so a bigram that
    touches hiragana mostly records grammar: "会議の議事録はいつ共有" shares
    議事, 事録 and 共有 with "議事録は翌日までに共有します" and almost none of
    its particle bigrams. The content is the bigrams without hiragana and
    without the question kanji 何; a run with no such bigram keeps its
    hiragana-free ones, and a run whose every bigram holds hiragana keeps them
    all. Runs in other scripts have no hiragana and keep every bigram.
    """
    distinct = tuple(dict.fromkeys(stems))
    content = tuple(
        stem for stem in distinct if not any(text_scripts.is_hiragana(ch) for ch in stem)
    )
    # 何 (what) builds question words with a counter (何度, 何時, 何月): like a
    # particle it asks rather than names, so "パンは何度で焼きますか" is about パン.
    named = tuple(stem for stem in content if _QUESTION_KANJI not in stem)
    return named or content or distinct


def unit_present(unit: TokenUnit, stems) -> bool:
    """Does text holding `stems` contain this unit?

    A word is present when any of its forms is. An unspaced run is present
    when a strict majority of its content bigrams are (`run_content_stems`):
    requiring all of them would demand the query's exact phrasing, while any
    one of them would accept a page sharing a single particle bigram.
    """
    if not unit.run:
        return any(stem in stems for stem in unit.stems)
    content = run_content_stems(unit.stems)
    return 2 * sum(1 for stem in content if stem in stems) > len(content)


# Back-compat alias for callers that still import _tokenize.
_tokenize = tokenize


#: Consecutive warm declines on an unclassified SQLite error after which warm
#: treats the sidecar as retired and warms the Python rung. A lock or sync lag
#: is proven transient and never counts; an unclassified error is not, and
#: without a bound warm would decline for the process lifetime.
UNKNOWN_ERROR_RETIREMENT = 5
_UNKNOWN_ERROR_STREAKS: dict[Path, int] = {}
_UNKNOWN_ERROR_LOCK = threading.Lock()


def _unknown_error_streak(vault_root: Path, error_class: str | None) -> int:
    """Advance (or, for anything but an unclassified error, end) the streak."""
    key = Path(vault_root).resolve()
    with _UNKNOWN_ERROR_LOCK:
        if error_class != "unknown":
            _UNKNOWN_ERROR_STREAKS.pop(key, None)
            return 0
        streak = _UNKNOWN_ERROR_STREAKS.get(key, 0) + 1
        _UNKNOWN_ERROR_STREAKS[key] = streak
        return streak


def idf_term(pages: int, count: int) -> float:
    """A word's Okapi idf before the floor, as `rank_bm25.BM25Okapi` 0.2.2 computes it."""
    return math.log(pages - count + 0.5) - math.log(count + 0.5)


class _TermsByCount(dict):
    """`idf_term` by count for one corpus size, each computed when a lookup first meets its count."""

    def __init__(self, pages: int) -> None:
        super().__init__()
        self.pages = pages

    def __missing__(self, count: int) -> float:
        term = self[count] = idf_term(self.pages, count)
        return term


def idf_terms(pages: int, counts: Iterable[int]) -> Iterator[float]:
    """`idf_term` of each count. A corpus holds few distinct counts, so each is computed once and shared."""
    return map(_TermsByCount(pages).__getitem__, counts)


def idf_sum(terms: Iterable[float]) -> float:
    """The terms' sum as the library takes it: from 0, left to right, so another order gives another last bit."""
    return functools.reduce(operator.add, terms, 0)


@dataclass(frozen=True)
class CorpusStatistics:
    """One admitted corpus's Okapi figures, as `rank_bm25.BM25Okapi` 0.2.2 derives them.

    It keeps only what scoring a candidate needs, so a retained copy costs one
    vocabulary-sized mapping rather than every document's term counts. The idf
    floor's average sums in the library's first-seen order of the words, so every
    score matches it exactly; the document frequencies are only looked up.
    """

    pages: int
    average_length: float
    document_frequency: Mapping[str, int]
    idf_floor: float
    # rank_bm25's BM25Okapi defaults, which every admitted ranking has used.
    k1: float = 1.5
    b: float = 0.75

    @classmethod
    def of(cls, tokens_by_path: Mapping[str, Sequence[str]]) -> CorpusStatistics:
        frequency: dict[str, int] = {}
        length = 0
        for path in sorted(tokens_by_path):
            document = tokens_by_path[path]
            length += len(document)
            for word in dict.fromkeys(document):
                frequency[word] = frequency.get(word, 0) + 1
        return cls.from_counts(len(tokens_by_path), length, frequency)

    @classmethod
    def from_counts(
        cls, pages: int, length: int, frequency: dict[str, int], terms_sum: float | None = None
    ) -> CorpusStatistics:
        """The figures of a corpus of `pages` documents with `length` tokens in all.

        The idf floor averages `idf_term` over the words in the order `of` gives, which is the first-seen
        order of the words over the documents sorted by path; another order gives a different last bit.
        Without `terms_sum`, `frequency` holds each word's document count in that order. A caller that
        keeps the terms in that order passes their `idf_sum` as `terms_sum`, and `frequency` is then only
        looked up.
        """
        if terms_sum is None:
            terms_sum = idf_sum(idf_terms(pages, frequency.values()))
        return cls(
            pages=pages,
            average_length=length / pages if pages else 0.0,
            document_frequency=MappingProxyType(frequency),
            idf_floor=0.25 * (terms_sum / len(frequency)) if frequency else 0.0,
        )

    def _idf(self, word: str) -> float:
        count = self.document_frequency.get(word)
        if count is None:
            return 0
        idf = idf_term(self.pages, count)
        return self.idf_floor if idf < 0 else idf

    def score(
        self,
        candidates: Mapping[str, Sequence[str]],
        query_tokens: Sequence[str],
        k: int,
        **filters: Any,
    ) -> list[tuple[str, float]]:
        """Rank candidates of this corpus that hold a query token, best first."""
        return self.score_counts(
            ((path, len(document), Counter(document)) for path, document in candidates.items()),
            query_tokens, k, **filters,
        )

    def score_counts(
        self,
        documents: Iterable[tuple[str, int, Mapping[str, int]]],
        query_tokens: Sequence[str],
        k: int,
        *,
        min_matched_terms: int = 1,
        term_units: Sequence[Sequence[object]] | None = None,
        corroboration_tokens: Sequence[str] | None = None,
        corroboration_groups: Sequence[Sequence[str]] | None = None,
    ) -> list[tuple[str, float]]:
        """`score` over `(path, length, counts)`, where `counts` holds every word the
        query and its filters name that the page holds, and no word it lacks."""
        if not query_tokens or not self.average_length:
            return []
        wanted = set(query_tokens)
        idfs = [(word, self._idf(word) or 0) for word in query_tokens]
        units = _scoring_units(term_units)
        counted = set(corroboration_tokens) if corroboration_tokens is not None else wanted
        groups = [frozenset(group) for group in corroboration_groups or () if group]
        scored = []
        for path, length, counts in documents:
            if not wanted.intersection(counts):
                continue
            if min_matched_terms > 1 or groups:
                # Eligibility and scoring share one document counter; groups
                # remain alternatives to the distinct-unit count.
                matched = (
                    sum(len(stems.intersection(counts)) >= needed for stems, needed in units)
                    if term_units is not None and corroboration_tokens is None
                    else len(counted.intersection(counts))
                )
                if not (
                    (min_matched_terms > 1 and matched >= min_matched_terms)
                    or any(group.issubset(counts) for group in groups)
                ):
                    continue
            norm = self.k1 * (1 - self.b + self.b * length / self.average_length)
            total = 0.0
            for word, idf in idfs:
                frequency = counts.get(word) or 0
                total += idf * (frequency * (self.k1 + 1) / (frequency + norm))
            scored.append((path, float(total)))
        # The k smallest by this key are `sorted(...)[:k]`; paths are unique, so no tie is left open.
        return heapq.nsmallest(max(0, k), scored, key=lambda item: (-item[1], item[0]))


def _scoring_units(term_units: Sequence[Sequence[object]] | None) -> Iterable[tuple[set[str], int]]:
    units: dict[int, tuple[set[str], int]] = {}
    for stem, unit, needed in term_units or ():
        stems, _needed = units.setdefault(int(unit), (set(), int(needed)))
        stems.add(str(stem))
    return units.values()


def query_words(
    query_tokens: Sequence[str],
    *,
    term_units: Sequence[Sequence[object]] | None = None,
    corroboration_tokens: Sequence[str] | None = None,
    corroboration_groups: Sequence[Sequence[str]] | None = None,
) -> frozenset[str]:
    """Every word `CorpusStatistics.score_counts` reads from a page's counts."""
    return frozenset((
        *query_tokens,
        *(str(stem) for stem, *_rest in term_units or ()),
        *(corroboration_tokens or ()),
        *(word for group in corroboration_groups or () for word in group),
    ))


#: Bound retained page-word slots per admitted corpus; a slot is one page
#: holding one word. Total bytes depend on the number of posting lists
#: and their overhead; the slot limit does not bound those bytes.
#: A word past the limit is counted for its request and not kept.
POSTINGS_SLOTS_MAX = 1 << 18


def _record_posting(found: dict[str, _PostingBuilder], word: str, page: int, count: int) -> None:
    previous = found.get(word)
    if isinstance(previous, dict):
        previous[page] = count
    elif previous is None or previous[0] == page:
        found[word] = (page, count)
    else:
        found[word] = {previous[0]: previous[1], page: count}


def _posting_size(posting: WordPosting | _PostingBuilder) -> int:
    return 1 if isinstance(posting, tuple) else len(posting)


class CorpusPostings:
    """Each page's length in one admitted corpus and, for the words asked so
    far, the pages holding each word with its count.

    The counts are those `Counter(stemmed.split())` gives, so ranking from
    them equals ranking from each candidate's text. A ranking then reads no
    page text for a word it has met before, however many pages hold that
    word. It belongs to one admitted corpus's rows: whoever adds counts reads
    them from the rows that corpus's statistics were built on.

    `page_terms` maps each page to its distinct terms and their counts, when
    the corpus keeps them: a new word is then counted from those, and no page
    text is read at all. A corpus too large to keep them has its new words
    counted by the caller from each page's text.
    """

    def __init__(
        self,
        lengths: Mapping[str, int],
        page_terms: Mapping[str, tuple[Sequence[str], Sequence[int]]] | None = None,
    ) -> None:
        import numpy as np

        # Dense ids are local to this admitted snapshot and sort in path order for ties.
        self._paths = sorted(lengths)
        self._lengths = np.fromiter((lengths[path] for path in self._paths), dtype=np.intp, count=len(lengths))
        self._page_terms = page_terms
        self._postings: OrderedDict[str, WordPosting] = OrderedDict()
        self._slots = 0
        self._lock = threading.Lock()

    @property
    def keeps_page_terms(self) -> bool:
        return self._page_terms is not None

    def missing(self, words: Iterable[str]) -> list[str]:
        """The words with no kept postings, in sorted order."""
        with self._lock:
            return sorted(word for word in set(words) if word not in self._postings)

    def counted(
        self,
        documents: Iterable[tuple[str, Sequence[str]]],
        words: Iterable[str],
        document_frequency: Mapping[str, int],
    ) -> dict[str, WordPosting] | None:
        """Count `words` over `documents`, pages of the corpus that should include
        every page holding any of them, and keep what fits.

        A word's postings are complete when they name as many pages as the
        corpus's own `document_frequency` says hold it. Returns the postings of
        every word given, or None when some word's are not complete: those are
        never kept, and the caller counts from each candidate's text instead.
        """
        wanted = set(words)
        found: dict[str, _PostingBuilder] = {}
        for path, document in documents:
            if hits := wanted.intersection(document):
                page = self._slot(path)
                for word in hits:
                    _record_posting(found, word, page, document.count(word))
        return self._keep(found, wanted, document_frequency)

    def counted_from_page_terms(
        self, words: Iterable[str], document_frequency: Mapping[str, int],
    ) -> dict[str, WordPosting] | None:
        """`counted` over the corpus's own page terms, which hold every page; None when it keeps none."""
        held = self._page_terms
        if held is None:
            return None
        wanted = set(words)
        found: dict[str, _PostingBuilder] = {}
        for page_id, path in enumerate(self._paths):
            terms, counts = held[path]
            for word in wanted.intersection(terms):
                _record_posting(found, word, page_id, counts[terms.index(word)])
        return self._keep(found, wanted, document_frequency)

    def _keep(
        self, found: dict[str, _PostingBuilder], wanted: set[str], document_frequency: Mapping[str, int],
    ) -> dict[str, WordPosting] | None:
        import numpy as np

        if any((_posting_size(found[word]) if word in found else 0) != document_frequency.get(word, 0)
               for word in wanted):
            return None
        postings: dict[str, WordPosting] = {}
        pair = np.dtype((np.intp, 2))
        while found:
            word, pages = found.popitem()
            if isinstance(pages, tuple):
                postings[word] = pages
            else:
                # One array per word, ordered by ID for queries that probe a few pages.
                packed = np.fromiter(((page, pages[page]) for page in sorted(pages)), dtype=pair, count=len(pages))
                packed.flags.writeable = False
                postings[word] = packed
        with self._lock:
            for word, pages in postings.items():
                slots = _posting_size(pages)
                if word in self._postings or slots > POSTINGS_SLOTS_MAX:
                    continue
                while self._postings and self._slots + slots > POSTINGS_SLOTS_MAX:
                    self._slots -= _posting_size(self._postings.popitem(last=False)[1])
                self._postings[word] = pages
                self._slots += slots
        return postings

    def kept(self, words: Iterable[str]) -> dict[str, WordPosting]:
        """The kept postings of `words`, marked as recently used."""
        with self._lock:
            held = {}
            for word in set(words):
                pages = self._postings.get(word)
                if pages is not None:
                    self._postings.move_to_end(word)
                    held[word] = pages
            return held

    def score(
        self,
        statistics: CorpusStatistics,
        paths: Sequence[str],
        postings: Mapping[str, WordPosting],
        query_tokens: Sequence[str],
        k: int,
        *,
        min_matched_terms: int = 1,
        term_units: Sequence[Sequence[object]] | None = None,
        corroboration_tokens: Sequence[str] | None = None,
        corroboration_groups: Sequence[Sequence[str]] | None = None,
    ) -> list[tuple[str, float]]:
        """Score unique admitted MATCH paths, with the scalar scorer's order of operations."""
        if not paths or not query_tokens or not statistics.average_length or k <= 0:
            return []
        import numpy as np

        # On a handful of pages, batch the term arithmetic instead of dispatching
        # separate array operations for each small posting.
        if len(paths) <= 16:
            return _score_few_candidates(
                statistics,
                self._candidate_counts(paths, postings), query_tokens, k,
                min_matched_terms=min_matched_terms, term_units=term_units,
                corroboration_tokens=corroboration_tokens, corroboration_groups=corroboration_groups,
            )

        corpus_size = len(self._paths)
        candidates = (
            np.arange(corpus_size, dtype=np.intp) if len(paths) == corpus_size else
            np.fromiter((self._slot(path) for path in paths), dtype=np.intp, count=len(paths))
        )
        dense = len(paths) * 4 >= corpus_size
        size = corpus_size if dense else len(paths)
        if not dense:
            candidates.sort()

        # Dense queries can index directly by corpus ID. Otherwise project postings
        # onto the candidate IDs before any eligibility or scoring pass.
        local = {}
        for word, posting in postings.items():
            if isinstance(posting, tuple):
                ids, frequency = np.asarray([posting[0]]), np.asarray([posting[1]])
            else:
                ids, frequency = posting.T
            if dense:
                local[word] = ids, frequency
            elif ids.size < size:
                index = np.searchsorted(candidates, ids).clip(max=size - 1)
                take = candidates[index] == ids
                local[word] = index[take], frequency[take]
            else:
                index = np.searchsorted(ids, candidates).clip(max=ids.size - 1)
                take = ids[index] == candidates
                local[word] = np.flatnonzero(take), frequency[index[take]]
        wanted = set(query_tokens)

        def term_counts(words: Iterable[str]) -> np.ndarray:
            counts = np.zeros(size, dtype=np.intp)
            for word in words:
                if (posting := local.get(word)) is not None:
                    counts[posting[0]] += 1
            return counts

        eligible = term_counts(wanted) > 0
        groups = [frozenset(group) for group in corroboration_groups or () if group]
        if min_matched_terms > 1 or groups:
            corroborated = np.zeros(size, dtype=bool)
            if min_matched_terms > 1:
                if term_units is not None and corroboration_tokens is None:
                    matched = np.zeros(size, dtype=np.intp)
                    for stems, needed in _scoring_units(term_units):
                        matched += term_counts(stems) >= needed
                else:
                    matched = term_counts(set(corroboration_tokens) if corroboration_tokens is not None else wanted)
                corroborated |= matched >= min_matched_terms
            for group in groups:
                corroborated |= term_counts(group) == len(group)
            eligible &= corroborated
        selected = candidates[eligible[candidates]] if dense else np.flatnonzero(eligible)
        if not selected.size:
            return []
        if dense:
            eligible.fill(False)
            eligible[selected] = True

        k1, b = statistics.k1, statistics.b
        lengths = self._lengths if dense else self._lengths[candidates]
        norm = k1 * (1 - b + b * lengths / statistics.average_length)
        scores = np.zeros(size)
        # Do not reduce across terms: reordering additions can turn an exact tie into a different rank.
        for word in query_tokens:
            if (posting := local.get(word)) is None:
                continue
            ids, frequency = posting
            matched = eligible[ids]
            ids, frequency = ids[matched], frequency[matched]
            scores[ids] += statistics._idf(word) * (frequency * (k1 + 1) / (frequency + norm[ids]))
        ranked = selected[np.lexsort((selected, -scores[selected]))[:k]]
        return [(self._paths[slot if dense else candidates[slot]], float(scores[slot])) for slot in ranked]

    def _slot(self, path: str) -> int:
        """The corpus ID of `path`; refuses a path outside the corpus rather than crediting its neighbour."""
        page = bisect_left(self._paths, path)
        if page == len(self._paths) or self._paths[page] != path:
            raise LookupError(f"{path!r} is not in this corpus")
        return page

    def _candidate_counts(
        self, paths: Sequence[str], postings: Mapping[str, WordPosting],
    ) -> Iterator[tuple[str, int, dict[str, int]]]:
        rows: dict[int, dict[str, int]] = {self._slot(path): {} for path in paths}
        for word, posting in postings.items():
            if isinstance(posting, tuple):
                page, frequency = posting
                if page in rows:
                    rows[page][word] = frequency
            elif len(posting) <= len(rows):
                for page, frequency in posting.tolist():
                    if page in rows:
                        rows[page][word] = frequency
            else:
                ids = posting[:, 0]
                for page, counts in rows.items():
                    index = bisect_left(ids, page)
                    if index < len(ids) and ids[index] == page:
                        counts[word] = int(posting[index, 1])
        for page, counts in rows.items():
            yield self._paths[page], int(self._lengths[page]), counts


def _score_few_candidates(
    statistics: CorpusStatistics,
    documents: Iterable[tuple[str, int, dict[str, int]]],
    query_tokens: Sequence[str],
    k: int,
    *,
    min_matched_terms: int,
    term_units: Sequence[Sequence[object]] | None,
    corroboration_tokens: Sequence[str] | None,
    corroboration_groups: Sequence[Sequence[str]] | None,
) -> list[tuple[str, float]]:
    import numpy as np

    wanted = set(query_tokens)
    counted = wanted if corroboration_tokens is None else set(corroboration_tokens)
    groups = [frozenset(group) for group in corroboration_groups or () if group]
    units = _scoring_units(term_units) if corroboration_tokens is None else ()
    # A stem can count for several distinct units; keep duplicates here.
    single, compound = [], []
    for stems, needed in units:
        if len(stems) == needed == 1:
            single.extend(stems)
        else:
            compound.append((stems, needed))

    paths, lengths, frequencies = [], [], []
    for path, length, counts in documents:
        if wanted.isdisjoint(counts):
            continue
        if min_matched_terms > 1 or groups:
            matched = 0
            if min_matched_terms > 1:
                if term_units is not None and corroboration_tokens is None:
                    matched = sum(word in counts for word in single) + sum(
                        len(stems.intersection(counts)) >= needed for stems, needed in compound
                    )
                else:
                    matched = len(counted.intersection(counts))
            if not ((min_matched_terms > 1 and matched >= min_matched_terms)
                    or any(group.issubset(counts) for group in groups)):
                continue
        paths.append(path)
        lengths.append(length)
        frequencies.append([counts.get(word, 0) for word in query_tokens])
    if not paths:
        return []
    k1, b = statistics.k1, statistics.b
    norm = k1 * (1 - b + b * np.asarray(lengths) / statistics.average_length)
    freq = np.asarray(frequencies)
    idfs = np.asarray([statistics._idf(word) for word in query_tokens])
    contributions = idfs * (freq * (k1 + 1) / (freq + norm[:, None]))
    # Accumulate in query order, including the scalar scorer's initial +0.0.
    contributions[:, 0] += 0.0
    totals = np.add.accumulate(contributions, axis=1)[:, -1]
    return sorted(zip(paths, map(float, totals), strict=True), key=lambda item: (-item[1], item[0]))[:k]


def score_token_corpus(
    tokens_by_path: dict[str, list[str]],
    query_tokens: list[str],
    k: int,
    *,
    allowed_paths: set[str] | None = None,
) -> list[tuple[str, float]]:
    """Score one admitted corpus; candidate filters never change its statistics."""
    candidates = (
        tokens_by_path
        if allowed_paths is None
        else {path: tokens for path, tokens in tokens_by_path.items() if path in allowed_paths}
    )
    return CorpusStatistics.of(tokens_by_path).score(candidates, query_tokens, k)


class BM25Index:
    """Per-process BM25 corpus over KB markdown files.

    Lazy: nothing happens until `search()` is called. Caches the built
    index keyed by (vault_root, max_mtime, scope). Rebuilds when the
    vault has any file newer than the cached max mtime.
    """

    def __init__(self) -> None:
        self._cache: dict[tuple[Path, str], _CorpusCacheEntry] = {}
        #: Searches served: the use signal the idle reaper watches.
        self._hits = 0
        # Per-doc token cache, shared across scopes (a file's tokens don't depend
        # on scope; KB ⊆ vault). Mirrors find.FrontmatterCache's mtime
        # invalidation: a doc is Snowball-tokenized once and reused until its
        # mtime advances, so a rebuild only re-stems the docs that changed.
        # Stale entries for deleted files linger harmlessly — the corpus is
        # assembled only from currently-walked paths; clear() flushes them.
        self._tokens: dict[Path, tuple[float, list[str]]] = {}
        # Diagnostics for the most recent _build(): how many docs were actually
        # (re)tokenized vs reused from cache. Lets tests assert incrementality
        # without timing the wall clock.
        self.last_tokenized: int = 0
        self.last_reused: int = 0
        # Serializes corpus builds: the background warm thread and a racing
        # request must produce ONE build (the loser waits, then reuses).
        self._build_lock = threading.Lock()

    def _doc_tokens(self, path: Path, page) -> list[str]:
        """Tokens for `page`, reusing the cache while the file's mtime is unchanged."""
        cached = self._tokens.get(path)
        if cached is not None and cached[0] == page.mtime:
            self.last_reused += 1
            return cached[1]
        tokens = _tokenize(page.lexical_text)
        self._tokens[path] = (page.mtime, tokens)
        self.last_tokenized += 1
        return tokens

    @staticmethod
    def _derive_bm25(tokens_by_path: dict[str, list[str]]) -> tuple[Any, list[str]]:
        """Recompute corpus-global BM25 maths without touching the filesystem."""
        if not tokens_by_path:
            # rank_bm25 chokes on empty corpora; return a sentinel.
            return None, []
        from rank_bm25 import BM25Okapi

        paths = list(tokens_by_path)
        return BM25Okapi([tokens_by_path[path] for path in paths]), paths

    def _build(
        self, vault_root: Path, scope: str
    ) -> tuple[Any, list[str], dict[str, list[str]]]:
        """Walk the KB (or full vault), tokenize each file, build BM25Okapi.

        Returns the BM25 index, its parallel paths, and the retained per-path
        token corpus. Reuses cached per-doc tokens for unchanged files (see
        `_doc_tokens`), so only changed docs are re-tokenized.
        """
        walk = _recall_walk(vault_root, scope)

        self.last_tokenized = 0
        self.last_reused = 0
        tokens_by_path: dict[str, list[str]] = {}
        for md in walk:
            page = find_module._CACHE.get(md, vault_root)
            if page is None:
                continue
            tokens = self._doc_tokens(md, page)
            if not tokens:
                continue
            tokens_by_path[page.rel_path] = tokens
        bm25, paths = self._derive_bm25(tokens_by_path)
        return bm25, paths, tokens_by_path

    @staticmethod
    def _relative_path(vault_root: Path, path: str) -> str | None:
        """Return a delta path's vault spelling without resolving or stat'ing it."""
        try:
            return Path(path).relative_to(vault_root).as_posix()
        except ValueError:
            return None

    @staticmethod
    def _repair_limit(document_count: int) -> int:
        """Maximum delta size worth repairing for the retained corpus."""
        return max(1, int(document_count * MAX_INCREMENTAL_REPAIR_FRACTION))

    def _repair(
        self,
        vault_root: Path,
        scope: str,
        cached: _CorpusCacheEntry,
        target_freshness: tuple,
        policy_identity: tuple[str, str],
    ) -> _CorpusCacheEntry | None:
        """Repair one cached corpus, or return ``None`` when proof is absent."""
        if cached.policy_identity != policy_identity:
            return None

        delta = freshness.recall_delta_since(vault_root, scope, cached.checkpoint)
        delta_policy_identity = (
            delta.to.policy_version,
            delta.to.access_policy_fingerprint,
        )
        if (
            not delta.complete
            or delta.to.triple != target_freshness
            or delta_policy_identity != policy_identity
        ):
            return None

        changed_count = len(delta.changed) + len(delta.deleted)
        if changed_count > self._repair_limit(len(cached.tokens_by_path)):
            return None

        self.last_tokenized = 0
        self.last_reused = 0
        tokens_by_path = dict(cached.tokens_by_path)

        for raw_path in delta.deleted:
            rel_path = self._relative_path(vault_root, raw_path)
            if rel_path is None:
                return None
            tokens_by_path.pop(rel_path, None)

        for raw_path in delta.changed:
            path = Path(raw_path)
            rel_path = self._relative_path(vault_root, raw_path)
            if rel_path is None:
                return None
            if not recall_policy.is_recall_candidate(vault_root, path):
                tokens_by_path.pop(rel_path, None)
                continue
            page = find_module._CACHE.get(path, vault_root)
            if page is None:
                tokens_by_path.pop(rel_path, None)
                continue
            tokens = self._doc_tokens(path, page)
            if not tokens:
                tokens_by_path.pop(rel_path, None)
                tokens_by_path.pop(page.rel_path, None)
                continue
            if page.rel_path != rel_path:
                tokens_by_path.pop(rel_path, None)
            tokens_by_path[page.rel_path] = tokens

        repaired_bm25, repaired_paths = self._derive_bm25(tokens_by_path)
        return _CorpusCacheEntry(
            (*delta.to.triple, *policy_identity),
            repaired_bm25,
            repaired_paths,
            tokens_by_path,
            delta.to,
            policy_identity,
        )

    def _fresh_corpus(
        self, vault_root: Path, scope: str, freshness_key: tuple | None
    ) -> tuple[Any, list[str]]:
        """Return cached corpus state, repaired or rebuilt when identity moves.

        The key is find's digest-strength `_walk_freshness_key` triple — the
        historical `current_max > cached_max` comparison missed deletes,
        renames, and replacements carrying an older mtime. Callers inside a
        `find` request pass the request snapshot's key; out-of-request callers
        compute it from the live registry. A small complete delta repairs only
        its paths. Every unprovable case retains the full-build behavior.
        """
        if freshness_key is None:
            freshness_key = corpus_key(vault_root, scope)
        policy_identity = recall_policy.recall_policy_identity(vault_root)
        cache_identity = (*freshness_key, *policy_identity)
        cache_key = (vault_root, scope)
        cached = self._cache.get(cache_key)
        if cached is None or cached.cache_identity != cache_identity:
            with self._build_lock:
                # Double-check: a concurrent builder may have stored a fresh
                # corpus while this thread waited on the lock.
                cached = self._cache.get(cache_key)
                if cached is None or cached.cache_identity != cache_identity:
                    repaired = None
                    if cached is not None:
                        repaired = self._repair(
                            vault_root,
                            scope,
                            cached,
                            freshness_key,
                            policy_identity,
                        )
                    if repaired is not None:
                        log.debug(
                            "bm25: repaired index for %s scope=%s", vault_root, scope
                        )
                        cached = repaired
                    else:
                        log.debug(
                            "bm25: rebuilding index for %s scope=%s", vault_root, scope
                        )
                        checkpoint = freshness.recall_checkpoint(vault_root, scope)
                        build_policy_identity = (
                            checkpoint.policy_version,
                            checkpoint.access_policy_fingerprint,
                        )
                        bm25, paths, tokens_by_path = self._build(vault_root, scope)
                        cached = _CorpusCacheEntry(
                            (*checkpoint.triple, *build_policy_identity),
                            bm25,
                            paths,
                            tokens_by_path,
                            checkpoint,
                            build_policy_identity,
                        )
                    self._cache[cache_key] = cached
        return cached.bm25, cached.paths

    def search(
        self,
        vault_root: Path,
        query: str,
        k: int,
        *,
        scope: str = "kb",
        freshness: tuple | None = None,
        allowed_paths: set[str] | None = None,
        admitted_paths: set[str] | None = None,
        repair: bool = True,
    ) -> list[tuple[str, float]]:
        """Return top-k `(rel_path, bm25_score)` for `query`. Empty query → [].

        Backend ladder: the FTS5 lexical sidecar serves the lane when
        available (posting-list cost instead of scoring all N docs); any
        unavailability — kill switch, FTS5 absent, sidecar failure — falls
        through to the in-process BM25Okapi rung below, which remains the
        reference implementation and the `EVERMATTER_LEXICAL_BACKEND=python`
        target. Interface identical either way.
        """
        if not query.strip():
            return []
        from . import lexstore

        # A store-mode vault's FTS5 rows are the store's own (`lexstore.store_rows_serve`).
        indexed = lexstore.search_bm25(
            vault_root,
            query,
            k,
            scope=scope,
            freshness=freshness,
            allowed_paths=allowed_paths,
            admitted_paths=admitted_paths,
            repair=repair,
        )
        if indexed is not None:
            return indexed
        # Counted only where the python corpus actually serves: a sidecar-served
        # query touches nothing the reaper could reclaim here.
        self._hits += 1
        bm25, paths = self._fresh_corpus(vault_root, scope, freshness)
        if bm25 is None or not paths:
            return []
        tokens = tokenize(query, query=True)
        if not tokens:
            return []
        if admitted_paths is not None:
            corpus = self._cache[(vault_root, scope)].tokens_by_path
            return score_token_corpus(
                {path: doc for path, doc in corpus.items() if path in admitted_paths},
                tokens, k, allowed_paths=allowed_paths,
            )
        scores = bm25.get_scores(tokens)
        ranked = sorted(
            (
                (path, score)
                for path, score in zip(paths, scores, strict=True)
                if (allowed_paths is None or path in allowed_paths)
                and bool(
                    set(tokens)
                    & set(self._tokens[vault_root / path][1])
                )
            ),
            key=lambda item: (-item[1], item[0]),
        )[:k]
        # Rank-BM25's epsilon fallback can make every matching score
        # non-positive in a tiny corpus. Token overlap, not score sign, is the
        # relevance proof; otherwise a valid lone structured manifest vanishes.
        return [(p, float(s)) for p, s in ranked]

    def warm(self, vault_root: Path, scope: str = "kb") -> str:
        """Build (or freshness-check) whichever backend serves this lane —
        the startup warm-up hook, so the first hybrid find doesn't pay the
        first-build cliff (sidecar sync/population under FTS5; the corpus
        stemming build on the in-process rung).

        Returns the rung warmed: ``"fts5"``, ``"python"``, or ``"declined"``
        when FTS5 owns the lane but could not serve this pass (locked, busy,
        or not yet synced). A declined warm builds nothing: the whole-corpus
        Python index is the memory the sidecar exists to avoid, and a
        transient must not buy it. The next warm retries through FTS5. Only
        an absent sidecar (unsupported or retired), the explicit python
        backend, or `UNKNOWN_ERROR_RETIREMENT` consecutive unclassified
        sidecar errors warm the Python rung.
        """
        from . import lexstore

        # A store-mode vault's probe reads the store's own rows, so it builds no sidecar.
        if lexstore.search_bm25(vault_root, "warm", 1, scope=scope) is not None:
            # FTS5 serves: the probe query ran the sync check and faulted the
            # index in. The rank-bm25 corpus stays cold on purpose — not
            # holding N token lists resident is part of the backend's win;
            # a mid-process FTS5 retirement pays one rebuild, lazily.
            _unknown_error_streak(vault_root, None)
            return "fts5"
        if lexstore.cache_token(vault_root) == "fts5":
            streak = _unknown_error_streak(vault_root, lexstore.last_bm25_error_class())
            if streak < UNKNOWN_ERROR_RETIREMENT:
                log.info("bm25: lexical sidecar busy or unsynced (scope=%s); warm declined", scope)
                return "declined"
            if streak == UNKNOWN_ERROR_RETIREMENT:
                log.warning(
                    "bm25: lexical sidecar failed %d consecutive warms with unclassified "
                    "errors; treated as retired, warming the in-process rung",
                    streak,
                )
        self._fresh_corpus(vault_root, scope, None)
        return "python"

    def unload_cache(self) -> bool:
        """Drop rebuildable in-process BM25 corpus/token caches."""
        with self._build_lock:
            loaded = bool(self._cache or self._tokens)
            self._cache.clear()
            self._tokens.clear()
            self.last_tokenized = 0
            self.last_reused = 0
            return loaded

    def cache_status(self) -> dict:
        """No-allocation residency status for the Python BM25 rung."""
        with self._build_lock:
            doc_count = sum(len(entry[2]) for entry in self._cache.values())
            token_count = sum(len(tokens) for _mtime, tokens in self._tokens.values())
            return {
                "loaded": bool(self._cache or self._tokens),
                "hits": self._hits,
                "corpora": len(self._cache),
                "documents": doc_count,
                "tokenized_documents": len(self._tokens),
                "tokens": token_count,
            }

    def clear(self) -> None:
        self.unload_cache()


def corpus_key(vault_root: Path, scope: str) -> tuple:
    """Projected three-field recall triple for lexical sidecars."""
    return freshness.recall_triple(vault_root, scope)


def _recall_walk(vault_root: Path, scope: str):
    return recall_policy.iter_recall_markdown(
        vault_root, find_module._corpus_walk(vault_root, scope)
    )


_INDEX = BM25Index()


def search(
    vault_root: Path,
    query: str,
    k: int,
    *,
    scope: str = "kb",
    freshness: tuple | None = None,
    allowed_paths: set[str] | None = None,
    admitted_paths: set[str] | None = None,
    repair: bool = True,
) -> list[tuple[str, float]]:
    """Module-level convenience using the per-process singleton."""
    return _INDEX.search(
        vault_root,
        query,
        k,
        scope=scope,
        freshness=freshness,
        allowed_paths=allowed_paths,
        admitted_paths=admitted_paths,
        repair=repair,
    )


def warm(vault_root: Path, scope: str = "kb") -> str:
    """Module-level warm-up hook using the per-process singleton."""
    return _INDEX.warm(vault_root, scope)


def unload_cache() -> bool:
    """Evict the singleton BM25 corpus/token cache without touching vault files."""
    return _INDEX.unload_cache()


def cache_status() -> dict:
    """No-allocation residency status for the singleton BM25 cache."""
    return _INDEX.cache_status()


def clear_cache() -> None:
    """Test hook: flush the singleton cache between tests."""
    _INDEX.clear()
