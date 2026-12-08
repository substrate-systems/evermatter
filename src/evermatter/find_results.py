"""Text matching, excerpting, and transcript localization for find results."""

from __future__ import annotations

import functools
import re
import unicodedata
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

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
    for surface, stem in bm25_module.query_word_stems(query_norm):
        if (surface.isascii() and len(surface) < 2) or len(surface) > WINDOW_MAX_TERM_CHARS:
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


@functools.lru_cache(maxsize=1024)
def _word_start_pattern(form: str) -> re.Pattern[str]:
    """Where `form` starts a word: no ASCII letter or digit right before it."""
    return re.compile(r"(?<![0-9a-z])" + re.escape(form))


def _places(
    lowered: str, form: str, found: dict[int, int], *, surface: str, stem: str
) -> None:
    """Record where `form` starts a verified word of `lowered` (anywhere, for a non-ASCII form).

    An ASCII stem form counts only where the whole text word at that place stems back to it, or is the
    query's surface word. In-word hits therefore never spend one of the accepted places. Verification
    rejections stay bounded so a page dense in a shared prefix cannot keep the scan busy without bound.
    """
    from . import bm25 as bm25_module

    if not form.isascii():
        start = 0
        while len(found) < WINDOW_MAX_PLACES:
            index = lowered.find(form, start)
            if index == -1:
                return
            found[index] = max(found.get(index, 0), index + len(form))
            start = index + 1
        return

    rejections = 0
    for match in _word_start_pattern(form).finditer(lowered):
        if len(found) >= WINDOW_MAX_PLACES or rejections >= 4 * WINDOW_MAX_PLACES:
            return
        index = match.start()
        end = index + len(form)
        word_end = end
        while word_end < len(lowered) and lowered[word_end] in "0123456789abcdefghijklmnopqrstuvwxyz":
            word_end += 1
        word = lowered[index:word_end]
        if word == surface or bm25_module.stem_word(word) == stem:
            found[index] = max(found.get(index, 0), end)
        else:
            rejections += 1


def query_excerpt(
    text: str,
    query_norm: str,
    *,
    limit: int = EXCERPT_MAX_LEN,
    lowered: str | None = None,
    rarity: Mapping[str, float] | None = None,
) -> str | None:
    """The part of `text`, about `limit` characters, that holds the most of the query; None when no query word occurs.

    Each distinct query word weighs its corpus rarity when the caller already holds that in memory, and
    otherwise one over the number of places it holds in this text. Windows anchored at each place rank by
    greatest summed weight of distinct words, then the smallest span covering those words from the anchor,
    then match density, then the earliest anchor. The excerpt opens no further back than the covering span
    permits, at the nearest line start inside that slack when one exists, and never cuts an ASCII word.
    """
    lowered = excerpt_fold(text) if lowered is None else lowered
    if len(lowered) != len(text):
        return None  # Case folding moved the offsets; the caller's first-match excerpt stands.
    places: list[tuple[int, int, int]] = []
    weights: list[float] = []
    for term, (surface, stem, forms) in enumerate(_window_terms(query_norm)):
        found: dict[int, int] = {}
        for form in forms:
            _places(lowered, form, found, surface=surface, stem=stem)
        textual = 1.0 / len(found) if found else 0.0
        weights.append(textual if rarity is None else float(rarity.get(stem, textual)))
        places.extend((start, end, term) for start, end in found.items())
    if not places:
        return None
    places.sort()
    # Two pointers: the window anchored at a place starts at the first place sharing its start and ends
    # before the first later place that overruns `limit`; both ends only move forward.
    first_end_queue: list[deque[int]] = [deque() for _ in weights]
    best: tuple[float, int, int, int, int, int] | None = None
    left = right = 0
    while left < len(places):
        anchor = places[left][0]
        right = max(right, left)
        while right < len(places) and places[right][1] <= anchor + limit:
            first_end_queue[places[right][2]].append(right)
            right += 1
        present = sorted(queue[0] for queue in first_end_queue if queue)
        if present:
            distinct_weight = 0.0
            for index in present:
                distinct_weight += weights[places[index][2]]
            span = max(places[index][1] for index in present) - anchor
            weight = round(distinct_weight, 9)
            candidate = (weight, -span, right - left, -anchor, anchor, anchor + span)
            if best is None or candidate[:4] > best[:4]:
                best = candidate
        while left < len(places) and places[left][0] == anchor:
            if left < right:
                first_end_queue[places[left][2]].popleft()
            left += 1
    if best is None:
        return None
    _weight, _negative_span, _density, _negative_anchor, first, last = best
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
    if finish < len(text):
        cut = text.rfind(" ", last, finish)
        finish = cut if cut != -1 else finish
    snippet = text[begin:finish]
    if begin > 0:
        snippet = "…" + snippet.lstrip()
    if finish < len(text):
        snippet = snippet.rstrip() + "…"
    return collapse(snippet)


def query_matches(page: ParsedPage | RankingInputs, query_norm: str) -> bool:
    """Whether `make_excerpt` gives the page an excerpt: an empty query, or every query word in its text."""
    return not query_norm.split() or literal_tokens_present(page, query_norm)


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
    page: ParsedPage, chunk: str | None, query_norm: str
) -> float | None:
    """Localize a text match inside a TIMED transcript -> seconds, or None.

    Vector lane: the matched chunk is a semantic segment whose first timed line
    carries the segment start. BM25/keyword (no chunk, or a chunk without
    markers): anchor on the first query token's position in the body and take
    the nearest PRECEDING timestamp marker. Only timed audio/video sidecars
    ever return a value; flat pages cost one media_type check.
    """
    if page.media_type not in ("audio", "video"):
        return None
    from . import semantic_segments as ss

    if chunk:
        for line in chunk.splitlines():
            m = ss.TIMED_LINE_RE.match(line)
            if m and m.group(2) is not None:
                return ss.ts_from_match(m)
    tokens = query_norm.split() if query_norm else []
    if not tokens:
        return None
    body = page.body or ""
    if "[" not in body:
        return None
    pos = body.lower().find(tokens[0])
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


def stem_anchored_excerpt(
    page: ParsedPage, query_norm: str, *, rarity: Mapping[str, float] | None = None
) -> str:
    """Snippet anchored on the first body word whose stem matches the query."""
    from . import bm25 as bm25_module

    body = page.body_stripped
    if not body:
        return ""
    if (
        window := query_excerpt(body, query_norm, lowered=getattr(page, "body_norm", None), rarity=rarity)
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
    rarity: Mapping[str, float] | None = None,
) -> str:
    """Prefer the matching chunk text, then fall back to the keyword excerpt."""
    if page.search_body != page.body:
        # A stored chunk may start inside a carrier, without its opening marker.
        return make_excerpt(page, query_norm, rarity=rarity) or stem_anchored_excerpt(page, query_norm, rarity=rarity)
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
        if (window := query_excerpt(body, query_norm, rarity=rarity)) is not None:
            return window
        snippet = body[:EXCERPT_MAX_LEN].strip()
        if len(body) > EXCERPT_MAX_LEN:
            snippet = snippet.rstrip() + "…"
        return collapse(snippet)
    fallback = keyword_excerpt() if callable(keyword_excerpt) else keyword_excerpt
    return fallback or ""


def literal_tokens_present(page: ParsedPage | RankingInputs, query_norm: str) -> bool:
    """The exact substring predicate shared by excerpts and catalogue graph seeds."""
    return all(tok in page.title_norm or tok in page.body_norm for tok in query_norm.split())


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


def make_excerpt(
    page: ParsedPage, query_norm: str, *, rarity: Mapping[str, float] | None = None
) -> str | None:
    """Return a short snippet anchored to the query, or None when no token matches."""
    body = page.body_stripped
    if not query_norm:
        snippet = body[:EXCERPT_MAX_LEN]
        return collapse(snippet)
    body_norm = page.body_norm
    tokens = query_norm.split()
    if not tokens:
        snippet = body[:EXCERPT_MAX_LEN]
        return collapse(snippet)
    if not literal_tokens_present(page, query_norm):
        return None
    if (window := query_excerpt(body, query_norm, lowered=body_norm, rarity=rarity)) is not None:
        return window
    anchor_idx = -1
    anchor_len = 0
    for tok in tokens:
        idx = body_norm.find(tok)
        if idx != -1:
            anchor_idx = idx
            anchor_len = len(tok)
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
    """Where the query first matches `text`: the first literal token, else the first stem match.

    Returns `(start, length)`, or None when nothing in the text carries the query.
    """
    from . import bm25 as bm25_module

    lowered = text.lower()
    for token in query_norm.split():
        index = lowered.find(token)
        if index != -1:
            return index, len(token)
    stems = _query_stems_for_anchor(query_norm)
    return bm25_module.first_stem_span(text, stems) if stems else None


def collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()
