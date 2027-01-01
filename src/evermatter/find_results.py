"""Text matching, excerpting, and transcript localization for find results."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import preview_links, text_scripts
from .find_types import ParsedPage, RankingInputs
from .markdown_regions import heading_line
from .semantic_units import SemanticUnit

EXCERPT_RADIUS = 100  # chars on each side of the match
EXCERPT_MAX_LEN = 220
#: A matched chunk with less prose than this tells an agent nothing about the page. A recorded evaluation
#: found headings and stubs under this length as 51% of the excerpts that agents had to choose pages by.
MIN_CHUNK_EXCERPT_CHARS = 40

#: Reads quote syntax, not words. A phrase opens only where a word starts, so a quote inside a word
#: (`7"`, `key="value"`) stays a character and a query of one such word keeps its match.
_NEEDLE_RE = re.compile(r'(?<!\S)"\s*([^\s"][^"]*)"|\S+')
#: How many places in a page are tried for a chunk whose white space the index changed.
_PLACES = 16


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


def stem_anchored_excerpt(page: ParsedPage, query_norm: str, *, whole_links: bool = False) -> str:
    """Snippet anchored on the first body word whose stem matches the query.

    `whole_links`: see `_preview`.
    """
    from . import bm25 as bm25_module

    body = page.body_stripped
    if not body:
        return ""
    anchor_idx = -1
    anchor_len = 0
    if body.isascii() and query_norm.isascii():
        query_stems = {bm25_module.stem_word(t) for t in query_norm.split() if t}
        if not query_stems:
            return leading_excerpt(body, whole_links=whole_links, query_norm=query_norm)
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
            return leading_excerpt(body, whole_links=whole_links, query_norm=query_norm)
        span = bm25_module.first_stem_span(body, query_stems)
        if span is not None:
            anchor_idx, anchor_len = span
    if anchor_idx == -1:
        return leading_excerpt(body, whole_links=whole_links, query_norm=query_norm)
    start = max(0, anchor_idx - EXCERPT_RADIUS)
    end = min(len(body), anchor_idx + anchor_len + EXCERPT_RADIUS)
    return _preview(
        body, start, end, lambda: (anchor_idx, anchor_idx + anchor_len),
        whole_links=whole_links, query_norm=query_norm, left=start > 0, right=end < len(body),
    )


def _chunk_carries_prose(chunk: str) -> bool:
    """Whether a chunk holds enough text outside its Markdown heading lines to say what its page holds.

    A heading line is an ATX heading by the parser's own rule, so a `#tag` or a `#1 priority` line is prose.
    """
    prose = " ".join(
        line.strip() for line in chunk.splitlines() if line.strip() and heading_line(line) is None
    )
    return len(prose) >= MIN_CHUNK_EXCERPT_CHARS


def semantic_excerpt(
    page: ParsedPage,
    query_norm: str,
    best_chunk: str | None,
    keyword_excerpt: str | None,
    *,
    chunk_page: ParsedPage | None = None,
    whole_links: bool = False,
) -> str:
    """Prefer the matching chunk text, then fall back to the keyword excerpt.

    `chunk_page` holds the chunk when that is not `page`. `whole_links`: see `_preview`.
    """
    if page.search_body != page.body:
        # A stored chunk may start inside a carrier, without its opening marker.
        return make_excerpt(page, query_norm, whole_links=whole_links) or stem_anchored_excerpt(
            page, query_norm, whole_links=whole_links
        )
    if best_chunk:
        body = best_chunk
        title_prefix = (page.title or "").strip()
        if title_prefix and body.startswith(title_prefix + "\n\n"):
            body = body[len(title_prefix) + 2:]
        if keyword_excerpt and not _chunk_carries_prose(body):
            return keyword_excerpt
        return _chunk_preview(body, chunk_page or page, query_norm, whole_links=whole_links)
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


def make_excerpt(page: ParsedPage, query_norm: str, *, whole_links: bool = False) -> str | None:
    """Return a short snippet anchored to the query, or None when the page lacks a needle of it.

    `whole_links`: see `_preview`. A caller that only asks for None leaves it out.
    """
    body = page.body_stripped
    if not query_norm:
        return leading_excerpt(body, whole_links=whole_links, query_norm=query_norm)
    body_norm = page.body_norm
    needles = literal_needles(query_norm)
    if not needles:
        return leading_excerpt(body, whole_links=whole_links, query_norm=query_norm)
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
        return leading_excerpt(body, whole_links=whole_links, query_norm=query_norm)
    start = max(0, anchor_idx - EXCERPT_RADIUS)
    end = min(len(body), anchor_idx + anchor_len + EXCERPT_RADIUS)
    return _preview(
        body, start, end, lambda: (anchor_idx, anchor_idx + anchor_len),
        whole_links=whole_links, query_norm=query_norm, left=start > 0, right=end < len(body),
    )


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
    match: Callable[[], tuple[int, int] | None] | None = None,
    *,
    whole_links: bool,
    query_norm: str = "",
    left: bool = False,
    right: bool = False,
) -> str:
    """The cut `body[start:end]`, with an ellipsis on the sides that `left` and `right` name.

    `whole_links` offers a trim that keeps the matching words. It is off unless the
    caller of a search asks for it: `whole_links_for_caller` says for whom that is safe.
    """
    snippet = body[start:end]
    trimmed = _offer_trim(body, start, end, query_norm, match) if whole_links else None
    if trimmed is not None:
        snippet, cut_left, cut_right = trimmed
        left, right = left or cut_left, right or cut_right
    if left:
        snippet = "…" + snippet.lstrip()
    if right:
        snippet = snippet.rstrip() + "…"
    return collapse(snippet)


def _offer_trim(
    body: str, start: int, end: int, query_norm: str,
    match: Callable[[], tuple[int, int] | None] | None = None,
) -> tuple[str, bool, bool] | None:
    """Accept only a readable proposal in which each matched word of the plain window still stands.

    What still stands anywhere in the preview is not lost, however often the cut link repeats it.
    """
    from . import bm25

    proposed = preview_links.trim(body, start, end, match)
    if proposed is None or not query_norm:
        return proposed

    plain, kept = collapse(body[start:end]), collapse(proposed[0])
    before, after = plain.lower(), kept.lower()
    if any(
        needle not in after and _asked_for_in(before, needle)
        for needle in literal_needles(query_norm)
    ):
        return None
    wanted = _query_stems_for_anchor(query_norm) | set(bm25.tokenize(query_norm, query=True))
    if wanted.intersection(bm25.tokenize(plain)).difference(bm25.tokenize(kept)):
        return None
    return proposed


#: A shorter needle counts only at the start of a word: the "is" of a question stands in every "history".
_ANYWHERE = 4


def _asked_for_in(text: str, needle: str) -> bool:
    """Whether `needle` stands in `text` as more than the letters of another word.

    A longer one counts inside a compound, as the literal lane matches it, and one of an unspaced script
    counts anywhere, since nothing marks where a word starts there.
    """
    at = text.find(needle)
    if len(needle) >= _ANYWHERE or text_scripts.is_scriptio_continua(needle[0]):
        return at >= 0
    while at > 0 and text[at - 1].isalnum():
        at = text.find(needle, at + max(1, len(needle)))
    return at >= 0


def whole_links_for_caller(vault_root: Path) -> bool:
    """Whether the previews of this request's caller leave half a link out at their cuts.

    Only an unrestricted owner's do (`egress.caller_restricted`). A guest, an owner whom a connector
    boundary limits, any caller while that boundary cannot be read, and a caller that no surface
    bound keep the cut that the release gate has always read: every piece between two ellipses stands
    in the page word for word, and a cut link carries the brackets by which the gate marks it.

    An owner whom only a file rule limits (`audience: owner`) does get the new cut. It leaves text
    out of the old cut and adds none, so it is always a part of what that owner was shown before. The
    reply that shows links by title can show this owner a half link that it used to remove
    (`page_names._title_link_renderer`); a whole link to the same page was always shown there.
    """
    from .governance import egress
    from .governance.principal import effective_principal

    return not egress.caller_restricted(vault_root, principal=effective_principal())


def _match_in(body: str, start: int, end: int, query_norm: str) -> tuple[int, int] | None:
    """Where the query first matches `body[start:end]`, as a start and an end in `body`."""
    found = anchor_in(body[start:end], query_norm) if query_norm else None
    return None if found is None else (start + found[0], start + found[0] + found[1])


def leading_excerpt(body: str, *, whole_links: bool = False, query_norm: str = "") -> str:
    return _preview(body, 0, min(len(body), EXCERPT_MAX_LEN), whole_links=whole_links, query_norm=query_norm)


def collapsed_excerpt(text: str, query_norm: str, *, whole_links: bool = False) -> str:
    """The start of a dataset's rows or of a transcript passage, counted without extra white space.

    `whole_links`: see `_preview`. The links are read in `text` itself, which still has its lines.
    """
    body = collapse(text)
    shown = body[:EXCERPT_MAX_LEN]
    if not whole_links or not preview_links.near(body, len(shown)):
        return shown
    span = _collapsed_span(text, shown)
    if span is None:
        return shown
    start, end = span
    trimmed = _offer_trim(text, start, end, query_norm, lambda: _match_in(text, start, end, query_norm))
    return shown if trimmed is None else collapse(trimmed[0].rstrip() + "…")


def compact_excerpt(excerpt: str, limit: int, query_norm: str | None) -> str:
    """At most `limit` characters of an excerpt, cut after a whole word.

    With a query, half a link is left out at that cut. None keeps the cut as it is (`_preview`).
    """
    text = " ".join(excerpt.split())
    if len(text) <= limit:
        return text
    shown = text[:limit].rsplit(" ", 1)[0]
    if query_norm is not None and preview_links.near(text, len(shown)):
        if span := _collapsed_span(excerpt, shown):
            start, end = span
            trimmed = _offer_trim(excerpt, start, end, query_norm, lambda: _match_in(excerpt, start, end, query_norm))
            if trimmed is not None:
                shown = collapse(trimmed[0])
    return shown + " …"


def _chunk_preview(body: str, page: ParsedPage, query_norm: str, *, whole_links: bool) -> str:
    """The start of a stored chunk of `page`.

    The index can cut a long paragraph inside a link and collapses its white space, so the links are
    read in the page, where the chunk stands. A chunk that the page does not hold is read alone.
    """
    more = len(body) > EXCERPT_MAX_LEN
    body = body.strip()
    end = min(len(body), EXCERPT_MAX_LEN)
    if whole_links and any(mark in body[: preview_links.REACH] for mark in "[])"):
        # The preview of a parent can start with the title that the index gave the part.
        prefix = (page.title or "").strip() + "\n\n"
        titled = len(prefix) if prefix.strip() and body.startswith(prefix) else 0
        source = page.body_stripped
        if place := _place(source, body[titled:end]):
            shown = _preview(
                source, *place, lambda: _match_in(source, *place, query_norm),
                whole_links=True, query_norm=query_norm, right=more,
            )
            return collapse(body[:titled] + shown)
    return _preview(
        body, 0, end, lambda: _match_in(body, 0, end, query_norm),
        whole_links=whole_links, query_norm=query_norm, right=more,
    )


def _place(source: str, shown: str) -> tuple[int, int] | None:
    """Where `source` holds `shown`, with any white space between its words."""
    words = shown.split()
    if not words:
        return None
    if (at := source.find(shown)) >= 0:
        return at, at + len(shown)
    for head in dict.fromkeys((" ".join(words[:2]), "\n".join(words[:2]), words[0])):
        at = -1
        for _ in range(_PLACES):
            if (at := source.find(head, at + 1)) < 0:
                break
            if (end := _spread(source, at, words)) >= 0:
                return at, end
    return None


def _collapsed_span(source: str, shown: str) -> tuple[int, int] | None:
    """Map a whitespace-collapsed prefix back to its bounds in the source."""
    start = _SPACE.match(source).end()
    end = _spread(source, start, shown.split())
    if end >= 0:
        return start, end + shown.endswith(" ")


_SPACE = re.compile(r"\s*")


def _spread(source: str, at: int, words: list[str]) -> int:
    """Where `words` end when they stand in `source` at `at`, else -1."""
    end = at
    for word in words:
        if not source.startswith(word, at):
            return -1
        end = at + len(word)
        at = _SPACE.match(source, end).end()
        if at == end:
            at = len(source)
    return end


def collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()
