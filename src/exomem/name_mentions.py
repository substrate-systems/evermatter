"""Exact mentions of known Entity names in page prose, and the edits that link them.

The vault defines the names: an index is built from the titles and aliases of the Entities the
reader may see, so no word list in code decides what a person meant. A name matches after the
registry's own normalisation (`entity_recurrence.identity_key`), on word boundaries, as the
longest run of words that is a name. Text that is not prose (code, links, images, HTML,
headings, wikilinks) is never read, and a name that two Entities answer to matches nothing.

This module reads text only. Which Entities a page already links, and what a writer may see,
belong to the caller (`capture_sweep.unlinked_mentions`).
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from linkify_it import LinkifyIt

from . import entity_recurrence, markdown_regions

if TYPE_CHECKING:
    from .vault import TitleLinkView

Span = tuple[int, int]

#: How many punctuation characters a word may carry on each side of a name: `(`, `"`, `**`, `,`, `.`.
#: Inside a name the punctuation must match the name exactly.
_MAX_EDGE = 4

#: A word is a run of non-whitespace characters. The class is fixed by Unicode, not a vocabulary.
_WORD = re.compile(r"\S+")


@dataclass(frozen=True, slots=True)
class NameIndex:
    """What the writer's Entities answer to, as normalised word runs."""

    #: A normalised name, its words joined by one space, to the paths of the Entities that answer to it.
    owners: Mapping[str, Sequence[str]]
    #: The first word of a name to the most words in any name that starts with it.
    runs: Mapping[str, int]
    #: A one-word name to its written forms (NFC) on the Entities that answer to it.
    forms: Mapping[str, frozenset[str]]


@dataclass(frozen=True, slots=True)
class Mention:
    """One exact, unambiguous mention of an Entity's name."""

    path: str
    start: int
    end: int
    written: str
    words: int


@dataclass(frozen=True, slots=True)
class Edit:
    """One `replace_text` item: `old` occurs once and `new` links the mention inside it."""

    old: str
    new: str


def build_index(entries: Iterable[entity_recurrence.RegistryEntry], *, max_chars: int) -> NameIndex:
    """The name index of these registry entries: every title and alias, once per Entity.

    A name longer than `max_chars` is left out: it can never be offered, and it would cost scan time.
    One pass over the entries, with no per-name tokenising beyond the first word: it runs once per
    durable page write, so its cost is linear in the Entities the writer can see.
    """
    owners: dict[str, list[str]] = {}
    runs: dict[str, int] = {}
    forms: dict[str, set[str]] = {}
    for entry in entries:
        one_word = False
        for identity in entry.identities:
            if len(identity) > max_chars:
                continue
            # An Entity lists each of its names once, so a second path under a name is a second Entity.
            if (held := owners.get(identity)) is None:
                owners[identity] = [entry.path]
            else:
                held.append(entry.path)
            first, _, rest = identity.partition(" ")
            words = rest.count(" ") + 2 if rest else 1
            one_word = one_word or not rest
            if runs.get(first, 0) < words:
                runs[first] = words
        if one_word:
            for name in entry.names:
                written = name.strip()
                key = entity_recurrence.identity_key(written)
                if key in owners and " " not in key:
                    forms.setdefault(key, set()).add(unicodedata.normalize("NFC", written))
    return NameIndex(owners, runs, {key: frozenset(held) for key, held in forms.items()})


def prose_mask(text: str) -> tuple[Span, ...]:
    """Where `text` is not prose to read: markdown-it's code, links, HTML and headings, and wikilinks.

    Raises `markdown_regions.MarkdownPositionError` when a position cannot be bound; the
    caller offers nothing for that page.
    """
    from . import vault

    urls = LinkifyIt().match(text) or ()
    spans = [
        *markdown_regions.inert_spans(text),
        *(match.span() for match in vault.find_body_wikilinks(text)),
        *((match.index, match.last_index) for match in urls),
    ]
    merged: list[Span] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return tuple(merged)


def find_mentions(text: str, index: NameIndex, mask: Sequence[Span]) -> list[Mention]:
    """The unambiguous name mentions in `text`, in page order, longest match first and never overlapping.

    A name that two Entities answer to takes its words (a shorter name inside it is not read) and
    yields no mention. A name never spans a line break.
    """
    if not index.owners:
        return []
    words = [(found.start(), found.end()) for found in _WORD.finditer(text)]
    starts = [start for start, _end in mask]
    normal: dict[str, str] = {}

    def norm(piece: str) -> str:
        if piece not in normal:
            normal[piece] = entity_recurrence.identity_key(piece)
        return normal[piece]

    def blocked(position: int) -> bool:
        start, end = words[position]
        owner = bisect_right(starts, end - 1) - 1
        # A scheme the link parser does not support still does not make this token prose.
        return (owner >= 0 and mask[owner][1] > start) or "://" in text[start:end]

    mentions: list[Mention] = []
    position = 0
    while position < len(words):
        if blocked(position):
            position += 1
            continue
        first = text[slice(*words[position])]
        leads, trails = _trims(first), _trims(first, trailing=True)
        longest = max(
            (index.runs.get(norm(first[lead : len(first) - trail]), 0)
             for lead in leads for trail in trails if lead + trail < len(first)),
            default=0,
        )
        match = None
        for length in range(min(longest, len(words) - position), 0, -1):
            match = _run_match(text, words, position, length, index, norm, blocked)
            if match is not None:
                break
        if match is None:
            position += 1
            continue
        key, start, end, length = match
        position += length
        paths = index.owners[key]
        if len(paths) == 1:
            (path,) = paths
            mentions.append(Mention(path, start, end, text[start:end], len(key.split())))
    return mentions


def _trims(word: str, *, trailing: bool = False) -> list[int]:
    """How many characters may be cut from one edge of `word`: only punctuation, up to `_MAX_EDGE`.

    A letter, a digit or a combining mark stops the cut: a mark belongs to the letter before it.
    """
    edge = word[::-1] if trailing else word
    cuts = [0]
    for char in edge[:_MAX_EDGE]:
        if char.isalnum() or unicodedata.category(char).startswith("M"):
            break
        cuts.append(cuts[-1] + 1)
    return cuts


def _run_match(text, words, position, length, index, norm, blocked):  # noqa: ANN001 -- one helper of `find_mentions`
    """`(name key, start, end, words used)` of the name that these `length` words spell, or None."""
    last = position + length - 1
    first = text[slice(*words[position])]
    final = text[slice(*words[last])]
    if length == 1:
        for lead in _trims(first):
            for trail in _trims(first, trailing=True):
                if lead + trail >= len(first):
                    continue
                shown = first[lead : len(first) - trail]
                key = norm(shown)
                # A one-word name matches only in its written form: a vault that titles an Entity with a
                # common word (`Signal`) must not link every sentence that uses it. A shape rule over the
                # vault's own names, not a list of words; names of two or more words ignore case.
                if key in index.owners and unicodedata.normalize("NFC", shown) in index.forms.get(key, ()):
                    start, end = words[position]
                    return key, start + lead, end - trail, 1
        return None
    if any(blocked(at) for at in range(position + 1, last + 1)):
        return None
    for at in range(position, last):
        # One name is one line: a break would put the link across two lines.
        if "\n" in text[words[at][1] : words[at + 1][0]]:
            return None
    middle = [norm(text[slice(*words[at])]) for at in range(position + 1, last)]
    if not all(middle):
        return None
    for lead in _trims(first):
        head = norm(first[lead:])
        for trail in _trims(final, trailing=True):
            tail = norm(final[: len(final) - trail])
            key = " ".join((head, *middle, tail))
            if key in index.owners:
                return key, words[position][0] + lead, words[last][1] - trail, length
    return None


def edits_for(
    text: str,
    raw: str,
    mentions: Sequence[Mention],
    replacements: Sequence[str],
    mask: Sequence[Span],
    *,
    max_chars: int,
    shown: Callable[[str], TitleLinkView] | None = None,
) -> list[tuple[int, Edit]]:
    """`(index into mentions, edit)` in the order a `replace_text` call applies them; a mention with no unique anchor is left out.

    Each edit replaces the smallest span around its mention that occurs once in `raw` (the written
    page, frontmatter included, so the count is never lower than the body's own) by that span with the
    mention swapped for its replacement. The span grows one word at a time, within the mention's line
    and between the masked regions around it. Edits run from the last mention to the first, and each
    is counted against the page with every subset of the edits that run before it. This lets the
    caller omit any of the offered edits. A span longer than `max_chars` is never used.

    The span must occur once at the intended position in the stored page and its title-rendered body.
    """
    original = raw.replace("\r\n", "\n")
    if not original.endswith(text):
        return []  # Without the same body, its mention positions do not identify stored bytes.
    body_start = len(original) - len(text)
    states = [(original, shown(text) if shown else None)]

    def unique(start: int, end: int) -> bool:
        old = text[start:end]
        for stored, view in states:
            if not _only_at(stored, old, body_start + start):
                return False
            if view is not None:
                shown_start, shown_end = view.shown_range(start, end)
                if shown_end - shown_start != len(old) or not _only_at(view.text, old, shown_start):
                    return False
        return True

    limit = len(text)
    edits: list[tuple[int, Edit]] = []
    order = sorted(range(len(mentions)), key=lambda i: mentions[i].start, reverse=True)
    for position, at in enumerate(order):
        found = _anchor(text, mentions[at], replacements[at], mask, unique, limit, max_chars)
        if found is None:
            continue
        edit, limit = found
        edits.append((at, edit))
        if position + 1 < len(order):
            # Keep the states that omit this edit and add the states that include it. The offer's
            # five-edit cap means at most four earlier edits can contribute, giving at most 16 states.
            start = body_start + limit
            included = []
            for stored, _view in states:
                changed = stored[:start] + edit.new + stored[start + len(edit.old):]
                included.append((changed, shown(changed[body_start:]) if shown else None))
            states.extend(included)
    return edits


def _anchor(
    text: str, mention: Mention, replacement: str, mask: Sequence[Span], unique: Callable[[int, int], bool],
    limit: int, max_chars: int,
) -> tuple[Edit, int] | None:
    """The shortest unique anchor in the visible prose around the mention, within the edit limit."""
    if mention.end > limit or mention.end - mention.start > max_chars:
        return None
    if unique(mention.start, mention.end):
        return Edit(text[mention.start:mention.end], replacement), mention.start
    line_end = text.find("\n", mention.end)
    low, high = text.rfind("\n", 0, mention.start) + 1, min(len(text) if line_end < 0 else line_end, limit)
    owner = bisect_right([end for _start, end in mask], mention.start) - 1
    if owner >= 0:
        low = max(low, mask[owner][1])
    owner = bisect_left([start for start, _end in mask], mention.end)
    if owner < len(mask):
        high = min(high, mask[owner][0])
    words = [found.span() for found in _WORD.finditer(text, low, high)]
    lefts = [mention.start, *sorted({a for a, _b in words if a < mention.start}, reverse=True)]
    rights = [mention.end, *sorted({b for _a, b in words if b > mention.end})]
    best: Span | None = None
    right = len(rights) - 1
    for start in lefts:
        # After moving left, a wider right edge cannot beat the shortest anchor already found.
        # Each edge moves in one direction, so there is no cross product of word pairs.
        while right >= 0 and rights[right] - start > max_chars:
            right -= 1
        while right >= 0 and unique(start, rights[right]):
            end = rights[right]
            if best is None or end - start < best[1] - best[0]:
                best = (start, end)
            right -= 1
        if right < 0:
            break
    if best is None:
        return None
    start, end = best
    new = text[start:mention.start] + replacement + text[mention.end:end]
    return Edit(text[start:end], new), start


def _only_at(text: str, fragment: str, start: int) -> bool:
    """Check the intended occurrence even when two copies of the fragment overlap."""
    return text.find(fragment) == start and text.find(fragment, start + 1) < 0
