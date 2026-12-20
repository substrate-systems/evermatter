"""Exact mentions of known Entity names in page prose.

The vault defines the names: an index is built from the titles and aliases of the Entities the
reader may see, so no word list in code decides what a person meant. A name matches after the
registry's own normalisation (`entity_recurrence.identity_key`), on word boundaries, as the
longest run of words that is a name. Text that is not prose (code, links, images, HTML,
headings, wikilinks) is never read, and a name that two Entities answer to matches nothing.

The caller supplies the Entity registry and decides which matches to use.
"""

from __future__ import annotations

import hashlib
import re
import threading
import unicodedata
from bisect import bisect_right
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from linkify_it import LinkifyIt

from . import entity_recurrence, entity_types, markdown_regions, media_engines
from .governance.principal import owner_local_producer
from .vocabulary import instances
from .vocabulary.registry import RegistryError

Span = tuple[int, int]
_MAX_LITERAL_TERM_BYTES = 64

#: Preserve nearby literal forms at the original edge and the stripped edge.
_MAX_EDGE = 4

#: A word is a run of non-whitespace characters. The class is fixed by Unicode, not a vocabulary.
_WORD = re.compile(r"\S+")


@dataclass(slots=True)
class _NameNode:
    children: dict[str, _NameNode] = field(default_factory=dict)
    key: str | None = None

    def follow(self, normalized: str) -> _NameNode | None:
        if " " not in normalized:
            return self.children.get(normalized)
        node = self
        for word in normalized.split(" "):
            child = node.children.get(word)
            if child is None:
                return None
            node = child
        return node


@dataclass(frozen=True, slots=True)
class NameIndex:
    """What the writer's Entities answer to, as normalised word runs."""

    #: A normalised name, its words joined by one space, to the paths of the Entities that answer to it.
    owners: Mapping[str, Sequence[str]]
    #: Each node admits just the next words present in a registered name.
    root: _NameNode
    #: A one-word name to its written forms (NFC) on the Entities that answer to it.
    forms: Mapping[str, frozenset[str]]
    #: The spellings each Entity answers to, for comparing its old and new names.
    names_by_path: Mapping[str, frozenset[str]]
    #: The core (`_core`) of the first word of every registered name, built once with the index.
    #: A word that starts a name has its core here, so the matcher passes over the rest.
    cores: frozenset[str]


@dataclass(frozen=True, slots=True)
class Mention:
    """One exact, unambiguous mention of an Entity's name."""

    path: str
    start: int
    end: int
    written: str
    words: int
    #: The normalised name that matched, as the index holds it.
    key: str = ""


@dataclass(frozen=True, slots=True)
class ProseRegions:
    mask: tuple[Span, ...]
    wikilinks: tuple[str, ...]
    link_spans: tuple[Span, ...]


def build_index(entries: Iterable[entity_recurrence.RegistryEntry]) -> NameIndex:
    """The name index of these registry entries: every title and alias, once per Entity.

    Build the search tree once per graph pass. Its cost is linear in the
    words of the registered names.
    """
    return index_spellings((entry.path, entry.names) for entry in entries)


def index_frontmatter(root: Path, pages: Iterable[tuple[str, Mapping[str, Any]]]) -> NameIndex:
    """Derive shared name facts from each Entity's canonical vocabulary instance."""
    with owner_local_producer(root, "entity_name_mentions"):
        configuration = cache(lambda: instances.configuration(root))
        definitions = instances.DefinitionsSelection(root, ("entity-types",), configured=configuration)
        by_instance: dict[str | None, list[tuple[str, Mapping[str, Any]]]] = {}
        for path, frontmatter in pages:
            if frontmatter.get(entity_types.NAME_MENTIONS_FIELD) == entity_types.NAME_MENTIONS_SKIP:
                continue  # The owner keeps this Entity's names out, as a retired Entity's are.
            try:
                scope = instances.page_scope(root, path, dict(frontmatter), configured=configuration)
            except RegistryError:
                continue
            by_instance.setdefault(scope, []).append((path, frontmatter))
        entries = []
        for scope, members in by_instance.items():
            try:
                registry = definitions.snapshot("entity-types", scope).typed
            except RegistryError:
                continue
            entries.extend(entity_recurrence.registry_from_frontmatter(members, entity_types=registry).entries)
    return build_index(entries)


def index_spellings(
    entries: Iterable[tuple[str, Iterable[str]]],
) -> NameIndex:
    """Build from canonical Entity facts or from the spellings a graph held."""
    owners: dict[str, list[str]] = {}
    forms: dict[str, set[str]] = {}
    names_by_path: dict[str, frozenset[str]] = {}
    for path, names in entries:
        by_identity: dict[str, set[str]] = {}
        for name in names:
            key = entity_recurrence.identity_key(name)
            if key:
                spelling = key if " " in key else unicodedata.normalize("NFC", name.strip())
                by_identity.setdefault(key, set()).add(spelling)
        names_by_path[path] = frozenset(name for forms in by_identity.values() for name in forms)
        for key, names in by_identity.items():
            owners.setdefault(key, []).append(path)
            if " " not in key:
                forms.setdefault(key, set()).update(names)
    root = _NameNode()
    for key in owners:
        node = root
        for word in key.split(" "):
            node = node.children.setdefault(word, _NameNode())
        node.key = key
    return NameIndex(
        owners, root, {key: frozenset(held) for key, held in forms.items()}, names_by_path,
        frozenset(_core(word) for word in root.children),
    )


def changed_spellings(
    before: Mapping[str, frozenset[str]], after: Mapping[str, frozenset[str]],
) -> dict[str, dict[str, frozenset[str]]]:
    """Per Entity, the identity keys whose ownership or exact single-word spelling changed, each with
    the spellings of it that the Entity had before and has now."""
    changed: dict[str, dict[str, frozenset[str]]] = {}
    for path in before.keys() | after.keys():
        old, new = before.get(path, frozenset()), after.get(path, frozenset())
        if keys := {entity_recurrence.identity_key(name) for name in old ^ new}:
            changed[path] = {
                key: frozenset(name for name in old | new if entity_recurrence.identity_key(name) == key)
                for key in keys
            }
    return changed


def walk_index(names: NameIndex, spellings: Mapping[str, Iterable[str]]) -> NameIndex:
    """An index of just these keys, each with its spellings now and the given ones it had before.

    It finds every page whose rows a change of these names can move: one where a key takes words
    under the old or the new names, whether or not one Entity answers to it.
    """
    return index_spellings(
        (key, {*held, *(names.forms.get(key, ()) if " " not in key else (key,) if key in names.owners else ())})
        for key, held in spellings.items()
    )


def candidate_query(identity: str) -> str:
    """An FTS all-words query where punctuation cannot become query syntax."""
    return " ".join(_candidate_term(word) for word in identity.split())


def _candidate_term(word: str) -> str:
    raw = word.encode("utf-8")
    if len(raw) <= _MAX_LITERAL_TERM_BYTES:
        return raw.hex()
    # A digest keeps the FTS token bounded. Only the exact matcher confirms a hit.
    return "h" + hashlib.blake2s(raw, digest_size=16).hexdigest()


def candidate_terms(body: str, *, regions: ProseRegions | None = None) -> str:
    """Index a superset of the words the exact matcher can accept."""
    try:
        words = _visible_words(body, (regions if regions is not None else prose_regions(body)).mask)
    except markdown_regions.MarkdownPositionError:
        return ""
    return " ".join(sorted({
        _candidate_term(part)
        for word in _lookup_words(body, words)
        for part in entity_recurrence.identity_key(word).split()
    }))


def lookup_words(text: str) -> Iterator[str]:
    """Spellings that could start a name. The matcher's exact pass decides which names occur."""
    yield from _lookup_words(text, _visible_words(text, ()))


def _lookup_words(text: str, words: Sequence[Span]) -> Iterator[str]:
    separated = _dash_words(text, words)
    seen: set[str] = set()
    for start, end in (*words, *separated):
        word = text[start:end]
        if word in seen:
            continue
        seen.add(word)
        trails = _trims(word, trailing=True)
        for lead in _trims(word):
            for trail in trails:
                if lead + trail < len(word):
                    yield word[lead:len(word) - trail]


#: Pages whose prose regions stay cached, so that the lexical rows, the name-candidate check and
#: the graph rows of one page share one parse. Bounded: a bulk rebuild only misses.
_REGION_CACHE_SIZE = 256
_REGIONS: OrderedDict[bytes, ProseRegions] = OrderedDict()
_REGIONS_LOCK = threading.Lock()


def media_text_spans(text: str, frontmatter: Mapping[str, Any]) -> tuple[Span, ...]:
    """Where a model wrote the page's text: the extraction of an image, a recording or a video.

    Screen fragments, labels and speech are no author's prose, so they name nothing. The page
    declares its kind in `media_type`, which `media_types` fixes, and the engine that reads the
    kind says whether a model ran. `preserve.machine_text_span` finds the extraction by the
    sidecar's own boundaries, so the caption and the owner's notes still derive. Document kinds,
    including scanned PDFs that OCR reads, are not covered; design D7 names that risk.
    """
    kind = frontmatter.get("media_type")
    engine = media_engines.engine_for(kind) if isinstance(kind, str) else None
    if engine not in media_engines.MODEL_ENGINES:
        return ()
    from . import preserve  # Imported here: preserve reaches audit, which reaches this module.

    start, end = preserve.machine_text_span(text)
    return ((start, end),) if end > start else ()


def page_prose_regions(
    text: str, carriers: Mapping[str, Sequence[Span]] | None, *, frontmatter: Mapping[str, Any],
) -> ProseRegions:
    """The same positional prose for the graph and its candidate lookup, parsed once per page.

    This is the one place that decides which page text the matcher reads. The graph rows, the
    lexical candidate terms and a name walk's check all come through it, in both modes, so text
    that a model extracted is no prose to read in any of them.
    """
    carriers = carriers or {}
    excluded = (
        *carriers.get("owned", ()),
        *carriers.get("withheld", ()),
        *media_text_spans(text, frontmatter),
    )
    key = hashlib.blake2b(
        repr(excluded).encode() + b"\0" + text.encode("utf-8", "surrogatepass"), digest_size=16,
    ).digest()
    with _REGIONS_LOCK:
        found = _REGIONS.get(key)
        if found is not None:
            _REGIONS.move_to_end(key)
            return found
    regions = prose_regions(text, excluded=excluded)
    with _REGIONS_LOCK:
        _REGIONS[key] = regions
        if len(_REGIONS) > _REGION_CACHE_SIZE:
            _REGIONS.popitem(last=False)
    return regions


def prose_regions(text: str, *, excluded: Sequence[Span] = ()) -> ProseRegions:
    """Where `text` is not prose to read: markdown-it's code, links, HTML and headings, and wikilinks.

    Raises `markdown_regions.MarkdownPositionError` when a position cannot be bound; the
    caller offers nothing for that page.
    """
    from . import vault

    structure = markdown_regions.BlockStructure(text)  # One block parse for the table rows and the block IDs.
    markup = markdown_regions.markup_regions(text, structure=structure)
    hidden = markup.wikilink_exclusions
    hidden_starts = [start for start, _end in hidden]
    links = []
    for match in vault.find_body_wikilinks(text):
        at = bisect_right(hidden_starts, match.end() - 1) - 1
        if at < 0 or hidden[at][1] <= match.start():
            links.append(match)
    markers = (
        markdown_regions.obsidian_blocks(text, structure=structure, code=markup.code).names
        if "^" in text else ()
    )
    spans = [
        *excluded,
        *markup.prose_exclusions,
        *(match.span() for match in links),
        *((marker.start, marker.end) for marker in markers),
        *((match.index, match.last_index) for match in (_linkify().match(text) or ())),
    ]
    return ProseRegions(
        merge_masks(spans), tuple(match.group(1).strip() for match in links),
        tuple(match.span() for match in links
              if not any(start < match.end() and end > match.start() for start, end in excluded)),
    )


_THREAD = threading.local()


def _linkify() -> LinkifyIt:
    """This thread's matcher. Building one costs a regex compile, and match state lives on the instance."""
    matcher = getattr(_THREAD, "linkify", None)
    if matcher is None:
        matcher = _THREAD.linkify = LinkifyIt()
    return matcher


def merge_masks(spans: Iterable[Span]) -> tuple[Span, ...]:
    """Join the masks an anchor may not cross."""
    merged: list[Span] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return tuple(merged)


def prose_mask(text: str) -> tuple[Span, ...]:
    """Regions whose text must not become an authored link."""
    return prose_regions(text).mask


def find_mentions(text: str, index: NameIndex, mask: Sequence[Span]) -> list[Mention]:
    """The unambiguous name mentions in `text`, in page order, longest match first and never overlapping.

    A name that two Entities answer to takes its words (a shorter name inside it is not read) and
    yields no mention. A name never spans a line break.
    """
    if not index.owners:
        return []
    candidates = _candidate_spans(text, index, mask)
    # Prefer the full registered spelling over a shorter match at the same
    # position. An ambiguous longer spelling still occupies its words.
    through = 0
    mentions = []
    for key, start, end in sorted(candidates, key=lambda match: (match[1], -match[2])):
        if start < through:
            continue
        through = end
        paths = index.owners[key]
        if len(paths) == 1:
            (path,) = paths
            mentions.append(Mention(path, start, end, text[start:end], len(key.split()), key))
    return mentions


def _candidate_spans(text: str, index: NameIndex, mask: Sequence[Span]) -> list[tuple[str, int, int]]:
    words = _visible_words(text, mask)
    candidates = _find_spans(text, index, words)
    separated = _dash_words(text, words)
    if separated != words:
        candidates.extend(_find_spans(text, index, separated))
    return candidates


def keys_in_prose(rel_path: str, source: str, index: NameIndex) -> frozenset[str]:
    """The names of ``index`` whose words a page's prose holds, read from its source as its graph
    rows read it. A name-change walk re-derives a candidate page only when this holds a walk's key.
    """
    from . import semantic_contract, vault

    if not index.owners:
        return frozenset()
    logical = source.replace("\r\n", "\n").replace("\r", "\n")
    frontmatter, body, _ = vault.parse_frontmatter(logical)
    body, carriers = semantic_contract.authored_body(body, rel_path)
    try:
        regions = page_prose_regions(body, carriers, frontmatter=frontmatter)
    except markdown_regions.MarkdownPositionError:
        return frozenset()  # The graph offers no mention for such a page either.
    return frozenset(key for key, _start, _end in _candidate_spans(body, index, regions.mask))


def _visible_words(text: str, mask: Sequence[Span]) -> list[Span]:
    """Find words inside prose runs, including words adjacent to markup."""
    position = 0
    words = []
    for start, end in (*mask, (len(text), len(text))):
        for found in _WORD.finditer(text, position, start):
            # "://" separates a URI's scheme; linkify masks the addresses it recognises, and this
            # drops the rest (an unknown scheme), whose words are an address, never prose.
            if "://" not in found.group():
                words.append(found.span())
        position = end
    return words


def _dash_words(text: str, words: Sequence[Span]) -> list[Span]:
    """Treat typographic dash punctuation as a prose boundary, keeping hyphenated words."""
    separated = []
    for start, end in words:
        word = text[start:end]
        if word.isascii():
            separated.append((start, end))
            continue
        for offset, mark in enumerate(word, start):
            if ord(mark) > 127 and unicodedata.category(mark) == "Pd":
                if offset > start:
                    separated.append((start, offset))
                start = offset + 1
        if end > start:
            separated.append((start, end))
    return separated


def _find_spans(text: str, index: NameIndex, words: Sequence[Span]) -> list[tuple[str, int, int]]:
    @cache
    def norm(piece: str) -> str:
        return entity_recurrence.identity_key(piece)

    @cache
    def tail_keys(word: str) -> tuple[tuple[int, str], ...]:
        return tuple((trail, norm(word[:len(word) - trail])) for trail in _trims(word, trailing=True))

    spans = []
    position = 0
    while position < len(words):
        first = text[slice(*words[position])]
        # An ASCII word is its own normal form in lower case, and every cut of it keeps its core, so
        # a core that no registered name starts with rules the word out. Other words take the walk.
        if first.isascii() and _core(first).lower() not in index.cores:
            position += 1
            continue
        match = _longest_match(text, words, position, index, norm, tail_keys)
        if match is None:
            position += 1
            continue
        key, start, end, length = match
        position += length
        spans.append((key, start, end))
    return spans


def _is_core(char: str) -> bool:
    """A letter, a digit or a combining mark: what stops a cut at the edge of a word."""
    return char.isalnum() or unicodedata.category(char).startswith("M")


def _core(word: str) -> str:
    """The word between its first and last `_is_core` character, edge punctuation cut off."""
    if word.isalnum():
        return word
    start, end = 0, len(word)
    while start < end and not _is_core(word[start]):
        start += 1
    while end > start and not _is_core(word[end - 1]):
        end -= 1
    return word[start:end]


def _trims(word: str, *, trailing: bool = False) -> list[int]:
    """Try the whole word, its bare core, and nearby literal punctuation.

    A letter, a digit or a combining mark stops the cut. The two windows keep
    a punctuation run from multiplying the number of slices quadratically.
    """
    count = 0
    for char in reversed(word) if trailing else iter(word):
        if _is_core(char):
            break
        count += 1
    first = min(_MAX_EDGE, count) + 1
    return [*range(first), *range(max(first, count - _MAX_EDGE), count + 1)]


def _longest_match(  # noqa: ANN001 -- one helper of find_mentions
    text, words, position, index, norm, tail_keys,
):
    """The longest registered name at this word, with its original offsets."""
    first_start, first_end = words[position]
    first = text[first_start:first_end]
    leads = _trims(first)
    best = _single_word(first, first_start, first_end, leads, index, norm)
    prefixes = [
        (lead, node) for lead in leads
        if (node := index.root.follow(norm(first[lead:]))) is not None and node.children
    ]
    for at in range(position + 1, len(words)):
        start, end = words[at]
        gap = text[words[at - 1][1]:start]
        if not prefixes or not gap.isspace() or "\n" in gap or "\r" in gap:
            break
        tails = tail_keys(text[start:end])
        match = next(
            ((node.key, first_start + lead, end - trail, at - position + 1)
             for lead, prefix in prefixes for trail, tail in tails
             if (node := prefix.follow(tail)) is not None and node.key is not None),
            None,
        )
        if match is not None:
            best = match
        # An internal word keeps its punctuation. The final word can lose its trailing edge.
        full = tails[0][1]
        prefixes = [
            (lead, node) for lead, prefix in prefixes
            if (node := prefix.follow(full)) is not None and node.children
        ]
    return best


def _single_word(first, start, end, leads, index, norm):  # noqa: ANN001 -- one helper of find_mentions
    # The registered spelling distinguishes a one-word Entity from the ordinary word.
    if not index.forms:
        return None
    for lead in leads:
        for trail in _trims(first, trailing=True):
            if lead + trail < len(first):
                shown = first[lead:len(first) - trail]
                key = norm(shown)
                if unicodedata.normalize("NFC", shown) in index.forms.get(key, ()):
                    return key, start + lead, end - trail, 1
    return None
