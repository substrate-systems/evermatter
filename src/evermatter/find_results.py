"""Text matching, excerpting, and transcript localization for find results."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import preview_links
from .find_types import ParsedPage, RankingInputs
from .semantic_blocks import _HEADING_RE as ATX_HEADING
from .semantic_units import SemanticUnit

EXCERPT_RADIUS = 100  # chars on each side of the match
EXCERPT_MAX_LEN = 220
#: A matched chunk with less prose than this tells an agent nothing about the page. A recorded evaluation
#: found headings and stubs under this length as 51% of the excerpts that agents had to choose pages by.
MIN_CHUNK_EXCERPT_CHARS = 40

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
    anchor_idx = -1
    anchor_len = 0
    if body.isascii() and query_norm.isascii():
        query_stems = {bm25_module.stem_word(t) for t in query_norm.split() if t}
        if not query_stems:
            return leading_excerpt(body)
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
            return leading_excerpt(body)
        span = bm25_module.first_stem_span(body, query_stems)
        if span is not None:
            anchor_idx, anchor_len = span
    if anchor_idx == -1:
        return leading_excerpt(body)
    start = max(0, anchor_idx - EXCERPT_RADIUS)
    end = min(len(body), anchor_idx + anchor_len + EXCERPT_RADIUS)
    return _preview(body, start, end, (anchor_idx, anchor_idx + anchor_len),
                    left_mark=start > 0, right_mark=end < len(body))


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
    keyword_excerpt: str | None,
    *,
    chunk_page: ParsedPage | None = None,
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
        if keyword_excerpt and not _chunk_carries_prose(body):
            return keyword_excerpt
        source_page = chunk_page or page
        return _chunk_preview(body, source_page.search_body, (source_page.title or "").strip(), query_norm)
    return keyword_excerpt or ""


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
        return leading_excerpt(body)
    body_norm = page.body_norm
    needles = literal_needles(query_norm)
    if not needles:
        return leading_excerpt(body)
    if not literal_tokens_present(page, query_norm):
        return None
    anchor_idx = -1
    anchor_len = 0
    for needle in needles:
        idx = body_norm.find(needle)
        if idx != -1:
            anchor_idx = idx
            anchor_len = len(needle)
            break
    if anchor_idx == -1:
        return leading_excerpt(body)
    start = max(0, anchor_idx - EXCERPT_RADIUS)
    end = min(len(body), anchor_idx + anchor_len + EXCERPT_RADIUS)
    return _preview(body, start, end, (anchor_idx, anchor_idx + anchor_len),
                    left_mark=start > 0, right_mark=end < len(body))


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


def _preview(
    body: str,
    start: int,
    end: int,
    match: tuple[int, int] | None = None,
    *,
    left_mark: bool = False,
    right_mark: bool = False,
) -> str:
    snippet, left, right = preview_links.trim_edges(body, start, end, match)
    if left or left_mark:
        snippet = "…" + snippet.lstrip()
    if right or right_mark:
        # A leading preview had no marker on main. An empty slice has no room for one.
        if (start < end and body[start:end].strip()) or right_mark:
            snippet = snippet.rstrip() + "…"
    return collapse(snippet)


def _visible_match(body: str, query_norm: str) -> tuple[int, int] | None:
    match = anchor_in(body, query_norm) if query_norm else None
    return (match[0], match[0] + match[1]) if match is not None else None


def leading_excerpt(body: str) -> str:
    return _preview(body, 0, min(len(body), EXCERPT_MAX_LEN))


def collapsed_excerpt(body: str, query_norm: str) -> str:
    """Datasets and transcripts choose their cut after collapsing whitespace."""
    body = collapse(body)
    end = min(len(body), EXCERPT_MAX_LEN)
    snippet, _, right = preview_links.trim_edges(body, 0, end, _visible_match(body[:end], query_norm))
    return snippet.rstrip() + "…" if right else snippet


def compact_excerpt(excerpt: str, limit: int, query_norm: str) -> str:
    text = " ".join(excerpt.split())
    if len(text) <= limit:
        return text
    # Keep the existing whole-word cut, even when it backs up inside a link.
    end = len(text[:limit].rsplit(" ", 1)[0])
    snippet, _, _ = preview_links.trim_edges(text, 0, end, _visible_match(text[:end], query_norm))
    return snippet.rstrip() + " …"


def _chunk_preview(body: str, source: str, source_title: str, query_norm: str) -> str:
    more = len(body) > EXCERPT_MAX_LEN
    body = body.strip()
    end = min(len(body), EXCERPT_MAX_LEN)
    prefix = source_title + "\n\n"
    # The parent's preview can include the part's indexed title. Keep it in the
    # cut budget, but locate the actual chunk without the synthetic prefix.
    offset = len(prefix) if source_title and body.startswith(prefix) else 0
    if offset < end:
        piece = body[offset:]
        at = source.find(piece)
        visible = body[offset:end]
        if at < 0:
            source, at = _folded_chunk_window(source, piece)
            visible = collapse(visible)
        if at >= 0:
            match = _visible_match(visible, query_norm)
            focus = (at + match[0], at + match[1]) if match else None
            snippet = _preview(source, at, at + len(visible), focus, right_mark=more)
            return collapse(body[:offset] + snippet)
    return _preview(body, 0, end, _visible_match(body[:end], query_norm), right_mark=more)


def _folded_chunk_window(source: str, piece: str) -> tuple[str, int]:
    """Locate a word-packed chunk without making a whitespace-folded copy of the page."""
    if len(piece) > preview_links.LOOKAROUND or " " not in piece:
        return "", -1
    head = piece.split(" ", 1)[0]
    if not head:
        return "", -1
    at = 0
    for _ in range(8):
        at = source.find(head, at)
        if at < 0:
            break
        after = collapse(source[at:at + len(piece) + preview_links.LOOKAROUND + 1])
        if after.startswith(piece):
            before = collapse(source[max(0, at - preview_links.LOOKAROUND):at])
            prefix = before + (" " if before and source[at - 1].isspace() else "")
            return prefix + after, len(prefix)
        at += len(head)
    return "", -1


def collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()
