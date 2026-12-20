"""Text matching, excerpting, and transcript localization for find results."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from operator import itemgetter
from pathlib import Path

from . import recall_request
from .find_types import ParsedPage, RankingInputs
from .semantic_blocks import _HEADING_RE as ATX_HEADING
from .semantic_units import SemanticUnit

EXCERPT_RADIUS = 100  # chars on each side of the match
EXCERPT_MAX_LEN = 220
#: A matched chunk with less prose than this tells an agent nothing about the page. A recorded evaluation
#: found headings and stubs under this length as 51% of the excerpts that agents had to choose pages by.
MIN_CHUNK_EXCERPT_CHARS = 40
#: Places of one query word that an excerpt weighs; a word on every line is too common in the text to
#: place the excerpt anyway. Stem verification rejects at most four times this many places.
WINDOW_MAX_PLACES = 64
#: Distinct query words an excerpt weighs, so a long turn costs a bounded scan.
WINDOW_MAX_TERMS = 16
#: Skip oversized inputs whole. Truncating first could split a reference or a provenance carrier.
WINDOW_MAX_TEXT_CHARS = 256 * 1024
#: A longer query word is no word an excerpt can place: it would not fit a window with its context.
WINDOW_MAX_TERM_CHARS = 64
#: Characters an excerpt opens before the first query word it shows, when no line of the text starts nearer.
WINDOW_LEAD = 40


def excerpt_fold(text: str) -> str:
    """The one normalization excerpt selection applies to a query and a text."""
    return unicodedata.normalize("NFKC", text).casefold()


def _window_terms(query_norm: str) -> list[tuple[str, str, tuple[str, ...]]]:
    """Each distinct query word as `(surface, stem, forms)`, the forms a window looks for.

    A one-letter ASCII word places nothing: it starts too many words to say which part answers.
    """
    from . import bm25 as bm25_module

    terms: list[tuple[str, str, tuple[str, ...]]] = []
    seen: set[tuple[str, str]] = set()
    for surface, stem in bm25_module.query_word_stems(query_norm, max_chars=WINDOW_MAX_TERM_CHARS):
        if surface.isascii() and len(surface) < 2:
            continue
        key = (surface, stem)
        if key in seen:
            continue
        seen.add(key)
        forms = {surface}
        if surface.isascii() and surface.isalnum() and len(stem) >= 2:
            forms.add(stem)
        terms.append((surface, stem, tuple(sorted(forms))))
        if len(terms) >= WINDOW_MAX_TERMS:
            break
    return terms


def _places(
    lowered: str, form: str, found: dict[int, int], *, surface: str, stem: str,
    stem_word: Callable[[str], str],
) -> None:
    """Record where `form` starts a verified word of `lowered` (anywhere, for a non-ASCII form).

    An ASCII stem form counts only where the whole text word at that place stems back to it, or is the
    query's surface word. In-word hits therefore never spend one of the accepted places. Verification
    rejections stay bounded so a page dense in a shared prefix cannot keep the scan busy without bound.
    """
    if not form.isascii():
        start = 0
        while len(found) < WINDOW_MAX_PLACES:
            index = lowered.find(form, start)
            if index == -1:
                return
            found[index] = max(found.get(index, 0), index + len(form))
            start = index + 1
        return

    # str.find, not a look-behind regex: the regex cannot skip ahead on the literal and costs a full
    # scan per form; the word-start check is the one character before the hit.
    ascii_word = "0123456789abcdefghijklmnopqrstuvwxyz"
    rejections = 0
    start = 0
    while len(found) < WINDOW_MAX_PLACES and rejections < 4 * WINDOW_MAX_PLACES:
        index = lowered.find(form, start)
        if index == -1:
            return
        if index and lowered[index - 1] in ascii_word:
            start = index + 1
            continue
        end = index + len(form)
        start = end
        if form == surface and (end == len(lowered) or lowered[end] not in ascii_word):
            found[index] = end
            continue
        word_end = end
        while word_end < len(lowered) and word_end - index <= WINDOW_MAX_TERM_CHARS and lowered[word_end] in ascii_word:
            word_end += 1
        word = lowered[index:word_end]
        if len(word) <= WINDOW_MAX_TERM_CHARS and (word == surface or stem_word(word) == stem):
            found[index] = word_end
        else:
            rejections += 1


def query_excerpt(
    text: str,
    query_norm: str,
    *,
    limit: int = EXCERPT_MAX_LEN,
    lowered: str | None = None,
) -> str | None:
    """The part of `text`, about `limit` characters, that holds the most of the query; None when no query word occurs.

    Each distinct query word weighs one over the number of places it holds in this text. Windows anchored at each place rank by
    greatest summed weight of distinct words, then the smallest span covering those words from the anchor,
    then match density, then the earliest anchor. The excerpt opens no further back than the covering span
    permits, at the nearest line start inside that slack when one exists, and never cuts an ASCII word.
    """
    if len(text) > WINDOW_MAX_TEXT_CHARS:
        return None
    # A contraction and a later expansion can cancel in total length but shift every offset in between.
    if not text.isascii() and not unicodedata.is_normalized("NFKC", text):
        return None
    # Only ASCII can reuse the literal index's lowercase text as its case fold.
    if lowered is None or not text.isascii():
        lowered = text.casefold()
    if len(lowered) != len(text):
        return None  # Case folding moved the offsets; the caller's first-match excerpt stands.
    # A quoted match qualified the hit as a phrase. Reordered or stemmed words cannot replace it.
    if '"' in query_norm:
        for match in _NEEDLE_RE.finditer(query_norm):
            phrase = match.group(1)
            if phrase and len(phrase) <= limit:
                phrase = excerpt_fold(phrase.rstrip())
                start = lowered.find(phrase)
                if start >= 0:
                    return _window_text(text, start, start + len(phrase), limit)
    from .bm25 import stem_word

    terms = recall_request.memo(("excerpt-terms", query_norm), lambda: _window_terms(query_norm))
    places: list[tuple[int, int, int]] = []
    weights: list[float] = []
    for term, (surface, stem, forms) in enumerate(terms):
        found: dict[int, int] = {}
        for form in forms:
            _places(lowered, form, found, surface=surface, stem=stem, stem_word=stem_word)
        # Not corpus rarity: the excerpt path holds no corpus statistics in memory, and a lookup per
        # hit would break the find latency budget.
        weights.append(1.0 / len(found) if found else 0.0)
        places.extend((start, end, term) for start, end in found.items() if end - start <= limit)
    if not places:
        return None
    # Sweep backwards so a new match is always its term's first. Expire by end, since
    # overlapping terms can end in a different order than they start.
    by_end = sorted(places, key=itemgetter(1))
    places.sort(reverse=True)
    counts = [0] * len(weights)
    first_end: dict[int, int] = {}
    active: dict[int, float] = {}
    best: tuple[float, int, int, int] | None = None
    count = 0
    for i, (anchor, end, term) in enumerate(places):
        first_end[term] = end
        active[term] = weights[term]
        counts[term] += 1
        count += 1
        if i + 1 < len(places) and places[i + 1][0] == anchor:
            continue
        while by_end[-1][1] > anchor + limit:
            _, _, expired = by_end.pop()
            counts[expired] -= 1
            count -= 1
            if not counts[expired]:
                del first_end[expired], active[expired]
        score = round(sum(active.values()), 9)
        if best is not None and score < best[0]:
            continue
        candidate = (score, anchor - max(first_end.values()), count, -anchor)
        if best is None or candidate > best:
            best = candidate
    if best is None:
        return None
    first = -best[3]
    return _window_text(text, first, first - best[1], limit)


def _window_text(text: str, first: int, last: int, limit: int) -> str:
    lower = max(0, first - WINDOW_LEAD, last - limit // 2)
    line = text.rfind("\n", lower, first + 1)
    begin = line + 1 if line != -1 else min(first, lower)
    while (
        0 < begin < first
        and not text[begin - 1].isspace()
        and text[begin].isascii()
        and text[begin].isalnum()
    ):
        # Mid-word only where a word is a space-delimited ASCII run; a script without spaces has no word to cut.
        begin += 1
    finish = min(len(text), begin + limit)
    while (
        last < finish < len(text)
        and text[finish - 1].isascii() and text[finish - 1].isalnum()
        and text[finish].isascii() and text[finish].isalnum()
    ):
        finish -= 1
    snippet = text[begin:finish]
    if begin > 0:
        snippet = "…" + snippet.lstrip()
    if finish < len(text):
        snippet = snippet.rstrip() + "…"
    return collapse(snippet)


#: Reads quote syntax, not words. A phrase opens only where a word starts, so a quote inside a word
#: (`7"`, `key="value"`) stays a character and a query of one such word keeps its match.
_NEEDLE_RE = re.compile(r'(?<!\S)"\s*([^\s"][^"]*)"|\S+')


def literal_needles(query: str) -> list[str]:
    """The texts that a literal match of `query` must hold: each quoted phrase whole, then each other word.

    Every literal match and its excerpt split the query here, so they agree on what was asked for. The
    caller folds case. A query without a quoted phrase gives exactly its whitespace words.
    """
    return [
        match.group(0) if match.group(1) is None else match.group(1).rstrip()
        for match in _NEEDLE_RE.finditer(query)
    ]


def prose_units(
    vault_root: Path, page: ParsedPage, units: tuple[SemanticUnit, ...]
) -> tuple[SemanticUnit, ...]:
    """Keep canonical identities, omitting units whose fields overlap a carrier.

    The carriers are the ones this caller is never shown
    (`egress.carrier_spans_for_caller`): for a projected reader a carrier that
    a hand edit moved into a unit's code withholds that unit, and for the owner
    a carrier example in a unit's code stays a literal unit.
    """
    from .governance import egress

    spans = egress.carrier_spans_for_caller(vault_root, page.body, owner_path=page.rel_path)
    if not spans:
        return units
    return tuple(
        unit
        for unit in units
        if page.body[unit.span.start_offset:unit.span.end_offset] == unit.span.text
        and not any(
            start < unit.span.end_offset and unit.span.start_offset < end
            for start, end in spans
        )
    )


def transcript_ts_for_hit(
    page: ParsedPage, chunk: str | None, query_norm: str, *, passage_ts: float | None = None
) -> float | None:
    """Localize a text match inside a TIMED transcript -> seconds, or None.

    `passage_ts` is the time of the matched line in the hit's whole-line passage
    (`find_parts.passage_in`), and wins: the reported time is then one the passage shows.
    Without it, vector lane: the matched chunk is a semantic segment whose first timed line
    carries the segment start. BM25/keyword (no chunk, or a chunk without
    markers): anchor on the first query needle's position in the body and take
    the nearest PRECEDING timestamp marker. Only timed audio/video sidecars
    ever return a value; flat pages cost one media_type check.
    """
    if page.media_type not in ("audio", "video"):
        return None
    if passage_ts is not None:
        return passage_ts
    from . import semantic_segments as ss

    if chunk:
        for line in chunk.splitlines():
            m = ss.TIMED_LINE_RE.match(line)
            if m and m.group(2) is not None:
                return ss.ts_from_match(m)
    needles = literal_needles(query_norm or "")
    if not needles:
        return None
    body = page.body or ""
    if "[" not in body:
        return None
    pos = body.lower().find(needles[0])
    if pos == -1:
        return None
    offset = 0
    best: float | None = None
    for line in body.splitlines(keepends=True):
        if offset > pos:
            break
        m = ss.TIMED_LINE_RE.match(line)
        if m and m.group(2) is not None:
            best = ss.ts_from_match(m)
        offset += len(line)
    return best


def stem_tokens_present(page: ParsedPage | RankingInputs, query_norm: str) -> bool:
    """All-tokens-present check using Snowball stems on both sides.

    Recovers morphological matches that the literal substring gate misses.
    Used only as a fallback in hybrid mode; keyword mode keeps the strict
    substring gate. An ASCII token is stemmed whole, as it always was. A
    non-ASCII token is present when each of its words is (in any indexed form,
    so "zolvarn" finds "Zölvarn") and each unspaced run in it has a strict
    majority of its bigrams present.
    """
    if not query_norm:
        return True
    from . import bm25 as bm25_module

    text_stems = page.stem_set
    for tok in query_norm.split():
        if not tok:
            continue
        units = [] if tok.isascii() else bm25_module.token_units(tok, query=True)
        if not units:
            if bm25_module.stem_word(tok) not in text_stems:
                return False
            continue
        if not all(bm25_module.unit_present(unit, text_stems) for unit in units):
            return False
    return True


def _query_stems_for_anchor(query_norm: str) -> set[str]:
    from . import bm25 as bm25_module

    stems: set[str] = set()
    for token in query_norm.split():
        if token.isascii():
            stems.add(bm25_module.stem_word(token))
        else:
            stems.update(bm25_module.tokenize(token, query=True))
    return stems


def stem_anchored_excerpt(page: ParsedPage, query_norm: str) -> str:
    """Snippet anchored on the first body word whose stem matches the query."""
    from . import bm25 as bm25_module

    body = page.body_stripped
    if not body:
        return ""
    if (
        window := query_excerpt(body, query_norm, lowered=getattr(page, "body_norm", None))
    ) is not None:
        return window
    anchor_idx = -1
    anchor_len = 0
    if body.isascii() and query_norm.isascii():
        query_stems = {bm25_module.stem_word(t) for t in query_norm.split() if t}
        if not query_stems:
            return collapse(body[:EXCERPT_MAX_LEN])
        for m in re.finditer(r"[A-Za-z0-9]+", body):
            word = m.group(0)
            if bm25_module.stem_word(word.lower()) in query_stems:
                anchor_idx = m.start()
                anchor_len = len(word)
                break
    else:
        # Any script: the first body word or unspaced run carrying a query stem
        # in any indexed form (an accent-folded variant, a bigram of a run).
        query_stems = _query_stems_for_anchor(query_norm)
        if not query_stems:
            return collapse(body[:EXCERPT_MAX_LEN])
        span = bm25_module.first_stem_span(body, query_stems)
        if span is not None:
            anchor_idx, anchor_len = span
    if anchor_idx == -1:
        return collapse(body[:EXCERPT_MAX_LEN])
    start = max(0, anchor_idx - EXCERPT_RADIUS)
    end = min(len(body), anchor_idx + anchor_len + EXCERPT_RADIUS)
    snippet = body[start:end]
    if start > 0:
        snippet = "…" + snippet.lstrip()
    if end < len(body):
        snippet = snippet.rstrip() + "…"
    return collapse(snippet)


def _chunk_carries_prose(chunk: str) -> bool:
    """Whether a chunk holds enough text outside its Markdown heading lines to say what its page holds.

    A heading line is an ATX heading by the parser's own rule, so a `#tag` or a `#1 priority` line is prose.
    """
    prose = " ".join(
        line.strip() for line in chunk.splitlines() if line.strip() and ATX_HEADING.match(line) is None
    )
    return len(prose) >= MIN_CHUNK_EXCERPT_CHARS


def semantic_excerpt(
    page: ParsedPage,
    query_norm: str,
    best_chunk: str | None,
    keyword_excerpt: str | Callable[[], str | None] | None,
) -> str:
    """Prefer the matching chunk text, then fall back to the keyword excerpt."""
    if page.search_body != page.body:
        # A stored chunk may start inside a carrier, without its opening marker.
        return make_excerpt(page, query_norm) or stem_anchored_excerpt(page, query_norm)
    if best_chunk:
        body = best_chunk
        title_prefix = (page.title or "").strip()
        if title_prefix and body.startswith(title_prefix + "\n\n"):
            body = body[len(title_prefix) + 2:]
        if not _chunk_carries_prose(body):
            fallback = keyword_excerpt() if callable(keyword_excerpt) else keyword_excerpt
            if fallback:
                return fallback
        body = body.strip()
        if (window := query_excerpt(body, query_norm)) is not None:
            return window
        snippet = body[:EXCERPT_MAX_LEN].strip()
        if len(body) > EXCERPT_MAX_LEN:
            snippet = snippet.rstrip() + "…"
        return collapse(snippet)
    fallback = keyword_excerpt() if callable(keyword_excerpt) else keyword_excerpt
    return fallback or ""


def literal_tokens_present(page: ParsedPage | RankingInputs, query_norm: str) -> bool:
    """The exact substring predicate shared by excerpts and catalogue graph seeds."""
    return all(needle in page.title_norm or needle in page.body_norm for needle in literal_needles(query_norm))


def wikilink_targets(body: str) -> tuple[str, ...]:
    """Parser-derived targets, in source order, before request-time resolution."""
    from .vault import find_body_wikilinks

    return tuple(match.group(0)[2:-2].split("|", 1)[0].strip() for match in find_body_wikilinks(body))


@dataclass(frozen=True, slots=True)
class WikilinkReference:
    """One body wikilink: the page or file it names, plus how it was written."""

    target: str  # the name or path, without a heading fragment
    fragment: str | None  # text after `#`, e.g. a heading
    alias: str | None  # display text after `|`
    embed: bool  # written `![[...]]`


def wikilink_references(body: str) -> tuple[WikilinkReference, ...]:
    """The same wikilinks as `wikilink_targets`, with alias, embed flag and fragment.

    One grammar serves both: `find_body_wikilinks` owns the pattern and the code
    masking, so this reads the embed marker from the original text at the match
    offset and splits the matched text, with no second pattern.
    """
    from .vault import find_body_wikilinks

    references: list[WikilinkReference] = []
    for match in find_body_wikilinks(body):
        name, _bar, alias = match.group(0)[2:-2].partition("|")
        target, _hash, fragment = name.partition("#")
        references.append(
            WikilinkReference(
                target=target.strip(),
                fragment=fragment.strip() or None,
                alias=alias.strip() or None,
                embed=match.start() > 0 and body[match.start() - 1] == "!",
            )
        )
    return tuple(references)


def make_excerpt(page: ParsedPage, query_norm: str) -> str | None:
    """Return a short snippet anchored to the query, or None when the page lacks a needle of it."""
    body = page.body_stripped
    if not query_norm:
        snippet = body[:EXCERPT_MAX_LEN]
        return collapse(snippet)
    body_norm = page.body_norm
    needles = literal_needles(query_norm)
    if not needles:
        snippet = body[:EXCERPT_MAX_LEN]
        return collapse(snippet)
    if not literal_tokens_present(page, query_norm):
        return None
    if (window := query_excerpt(body, query_norm, lowered=body_norm)) is not None:
        return window
    anchor_idx = -1
    anchor_len = 0
    for needle in needles:
        idx = body_norm.find(needle)
        if idx != -1:
            anchor_idx = idx
            anchor_len = len(needle)
            break
    if anchor_idx == -1:
        snippet = body[:EXCERPT_MAX_LEN]
        return collapse(snippet)
    start = max(0, anchor_idx - EXCERPT_RADIUS)
    end = min(len(body), anchor_idx + anchor_len + EXCERPT_RADIUS)
    snippet = body[start:end]
    if start > 0:
        snippet = "…" + snippet.lstrip()
    if end < len(body):
        snippet = snippet.rstrip() + "…"
    return collapse(snippet)


def anchor_in(text: str, query_norm: str) -> tuple[int, int] | None:
    """Where the query first matches `text`: the first literal needle, else the first stem match.

    Returns `(start, length)`, or None when nothing in the text carries the query.
    """
    from . import bm25 as bm25_module

    lowered = text.lower()
    for needle in literal_needles(query_norm):
        index = lowered.find(needle)
        if index != -1:
            return index, len(needle)
    stems = _query_stems_for_anchor(query_norm)
    return bm25_module.first_stem_span(text, stems) if stems else None


def collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()
