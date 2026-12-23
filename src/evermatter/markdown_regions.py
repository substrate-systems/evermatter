"""CommonMark-owned code locations, and comment spans outside them.

markdown-it owns code: fenced and indented blocks and inline code spans, at
exact original offsets. It is used only to say where code is; wikilink
scanning keeps its own line-regex masker on every page. `markup_regions` widens
the same locations to links, images and HTML, for a reader of prose that must
leave all of those alone.

`outside` is the one rule for "not code and not backslash-escaped". Origin
carriers apply it to each reserved opener directly (see `provenance`), so no
other comment can hide one. `comment_spans` is the provenance tag scanner's
view: every `<!--` outside code opens a span to its first `-->`.
"""

from __future__ import annotations

import re
import threading
from bisect import bisect_right
from collections import Counter, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from functools import cached_property, partial
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.parser_inline import ParserInline
from markdown_it.rules_inline import autolink, backtick, html_inline, image, link
from markdown_it.token import Token

Span = tuple[int, int]


@dataclass(frozen=True, slots=True)
class MarkdownRegions:
    code_spans: tuple[Span, ...] = ()
    comment_spans: tuple[Span, ...] = ()


class MarkdownPositionError(ValueError):
    """A parser-owned position could not be bound to the original document."""


# CommonMark's own line endings, which markdown-it numbers its token `map` lines by.
_LINE_ENDING = re.compile(r"\r\n|\r|\n")


def line_bounds(text: str) -> tuple[list[int], list[int]]:
    """The start and end offset of each line, numbered as markdown-it numbers token `map` lines."""
    starts, ends = [0], []
    for ending in _LINE_ENDING.finditer(text):
        ends.append(ending.start())
        starts.append(ending.end())
    ends.append(len(text))
    return starts, ends


def _may_have_code(text: str) -> bool:
    return any(marker in text for marker in ("`", "~", "\t", "    "))


@dataclass
class _InlineView:
    load_offsets: Callable[[], tuple[Span | None, ...]]

    @cached_property
    def offsets(self) -> tuple[Span | None, ...]:
        return self.load_offsets()

    def slice(self, start: int, length: int) -> _InlineView:
        return _InlineView(lambda: self.offsets[start : start + length])


class _Locations:
    def __init__(self, text: str, *, every_inline: bool = False) -> None:
        self.text = text
        # This parse also binds source positions for inline links, images and HTML.
        self.every_inline = every_inline
        self.starts, self.ends = line_bounds(text)
        self.code: list[Span] = []
        self.inert: list[Span] = []
        self.headings: list[Span] = []
        self.html_tags: list[Span] = []
        self.inline_view: _InlineView | None = None
        self.inline_views: deque[_InlineView | None] = deque()
        self.images: list[tuple[str, int, _InlineView | None]] = []
        # Whole `[...](...)` spans of inline links and images: destination surgery works
        # inside these, so an `](` in prose or code can never be taken for one.
        self.links: list[Span] = []

    def content_offsets(self, content: str, lines: list[int]) -> tuple[Span | None, ...]:
        """Align positions that have a unique match on their original physical line."""
        offsets = []
        pieces = content.split("\n")
        for index, piece in enumerate(pieces):
            if not piece and index == len(pieces) - 1:
                break
            line = lines[0] + index
            if line >= lines[1] or line >= len(self.starts):
                raise MarkdownPositionError("parser content exceeds its source lines")
            begin, end = self.starts[line], self.ends[line]
            physical = self.text[begin:end].replace("\0", "\ufffd")
            column = physical.find(piece)
            padding = 0
            selected = piece
            if column < 0:
                # Container indentation can expand a partially consumed tab.
                stripped = piece.lstrip(" \t")
                padding = len(piece) - len(stripped)
                column = physical.find(stripped) if stripped else len(physical)
                selected = stripped
            if column < 0 or (selected and physical.find(selected, column + 1) >= 0):
                # A list marker may duplicate its first line. A later span can still
                # have exact endpoints on lines that align independently.
                offsets.extend([None] * len(piece))
            else:
                offsets.extend((begin + column, begin + column) for _ in range(padding))
                offsets.extend(
                    (begin + column + char, begin + column + char + 1)
                    for char in range(len(piece) - padding)
                )
            if index < len(pieces) - 1:
                if line + 1 >= len(self.starts):
                    raise MarkdownPositionError("parser newline has no original line ending")
                offsets.append((end, self.starts[line + 1]))
        if len(offsets) != len(content):
            raise MarkdownPositionError("parser content mapping is incomplete")
        return tuple(offsets)

    def span(self, start: int, end: int) -> Span:
        offsets = self.inline_view.offsets if self.inline_view is not None else ()
        if not 0 <= start < end <= len(offsets):
            raise MarkdownPositionError("inline region has no original position")
        first, last = offsets[start], offsets[end - 1]
        if first is None or last is None:
            raise MarkdownPositionError("inline region endpoints have no unique original position")
        return first[0], last[1]


def _recorded(rule, token_types: frozenset[str], sinks: tuple[str, ...]):
    """`rule`, noting the original span of what it parsed in each `Locations.<sink>` when it made one of `token_types`."""

    def wrapped(state, silent):
        start, count = state.pos, len(state.tokens)
        matched = rule(state, silent)
        if matched and not silent and any(token.type in token_types for token in state.tokens[count:]):
            locations = state.env["locations"]
            span = locations.span(start, state.pos)
            for sink in sinks:
                getattr(locations, sink).append(span)
        return matched

    return wrapped


_record_code = partial(_recorded, token_types=frozenset({"code_inline"}), sinks=("code",))


def _record_image(state, silent):
    locations = state.env["locations"]
    start = state.pos
    locations.images.append((state.src, state.pos + 2, locations.inline_view))
    try:
        matched = image(state, silent)
    finally:
        locations.images.pop()
    if matched and not silent and locations.every_inline:
        span = locations.span(start, state.pos)
        locations.inert.append(span)
        locations.links.append(span)
    return matched


class _RegionInline(ParserInline):
    def parse(self, src, md, env, tokens):
        locations = env["locations"]
        previous = locations.inline_view
        if locations.images:
            parent, start, view = locations.images[-1]
            if parent[start : start + len(src)] != src:
                raise MarkdownPositionError("image label has no exact parent source")
            locations.inline_view = None if view is None else view.slice(start, len(src))
        else:
            try:
                locations.inline_view = locations.inline_views.popleft()
            except IndexError as error:
                raise MarkdownPositionError("inline content has no captured source") from error
        try:
            # Only recorded regions matter to these parsers. CommonMark links and
            # images require a destination or a reference from the block parser.
            link_candidate = "[" in src and ("](" in src or env.get("references"))
            if "`" in src or (locations.every_inline and ("<" in src or link_candidate)):
                return super().parse(src, md, env, tokens)
            return tokens
        finally:
            locations.inline_view = previous


def _block_span(locations: _Locations, token) -> Span:
    if token.map is None:
        raise MarkdownPositionError("block has no source lines")
    start, end = token.map
    return (
        locations.starts[start],
        locations.starts[end] if end < len(locations.starts) else len(locations.text),
    )


class _InlineHtmlSpans(HTMLParser):
    """Pair the inline HTML tags that CommonMark located, using the HTML parser's tag names."""

    def __init__(self) -> None:
        super().__init__()
        self.spans: list[Span] = []
        self._span: Span = (0, 0)
        self._open: dict[str, list[int]] = {}

    def record(self, text: str, span: Span) -> None:
        self._span = span
        self.feed(text[span[0] : span[1]])
        self.reset()  # Each fragment is one token. Keep the open tag positions across fragments.

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._open.setdefault(tag, []).append(self._span[0])

    def handle_endtag(self, tag: str) -> None:
        if opened := self._open.get(tag):
            self.spans.append((opened.pop(), self._span[1]))


def _prepare_regions(state) -> None:
    locations = state.env["locations"]
    views: deque[_InlineView | None] = deque()
    for token in state.tokens:
        if token.type in {"code_block", "fence"}:
            locations.code.append(_block_span(locations, token))
        elif token.type in {"html_block", "definition"} and locations.every_inline:
            locations.inert.append(_block_span(locations, token))
        elif token.type == "heading_open" and locations.every_inline:
            locations.headings.append(_block_span(locations, token))
        elif token.type == "inline":
            # Bind only inline syntax that can own a span. A plain list item can duplicate its marker.
            if "`" in token.content or (locations.every_inline and ("[" in token.content or "<" in token.content)):
                if token.map is None:
                    raise MarkdownPositionError("inline content has no source lines")
                # Literal brackets, including bare wikilinks, may produce no CommonMark span.
                # Bind character offsets only when a rule actually records one.
                views.append(_InlineView(partial(locations.content_offsets, token.content, token.map)))
            else:
                views.append(None)
    locations.inline_views = views


def _parser(*, links: bool = False) -> MarkdownIt:
    parser = MarkdownIt("commonmark", {"html": True, "inline_definitions": links})
    parser.inline = _RegionInline()
    parser.inline.ruler.at("backticks", _record_code(backtick))
    parser.inline.ruler.at("image", _record_image)
    if links:
        for name, rule, kinds, sinks in (
            ("link", link, {"link_open"}, ("inert", "links")),
            ("autolink", autolink, {"link_open"}, ("inert",)),
        ):
            parser.inline.ruler.at(name, _recorded(rule, frozenset(kinds), sinks))
        parser.inline.ruler.at(
            "html_inline", _recorded(html_inline, frozenset({"html_inline"}), ("html_tags",))
        )
    parser.core.ruler.before("inline", "regions", _prepare_regions)
    parser.core.ruler.disable("text_join")
    return parser


_PARSER = _parser()
_SPAN_PARSER = _parser(links=True)


def _merge(spans: list[Span]) -> tuple[Span, ...]:
    merged: list[Span] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return tuple(merged)


def _escaped(text: str, index: int) -> bool:
    slashes = 0
    while index > slashes and text[index - slashes - 1] == "\\":
        slashes += 1
    return slashes % 2 == 1


def code_spans(text: str) -> tuple[Span, ...]:
    """Every code region's exact original offsets; empty when no code marker exists."""
    if not _may_have_code(text):
        return ()
    locations = _Locations(text)
    _PARSER.parse(text, {"locations": locations})
    return _merge(locations.code)


@dataclass(frozen=True, slots=True)
class MarkupRegions:
    prose_exclusions: tuple[Span, ...]
    wikilink_exclusions: tuple[Span, ...]
    #: What `code_spans(text)` returns, read from the same parse: a caller that needs both
    #: pays for one parse.
    code: tuple[Span, ...] = ()


class BlockStructure:
    """The block-level parse of one text, made when a reader first asks for it.

    Readers of one text (table header rows, Obsidian block IDs) share it, so the text is parsed
    once. It holds block tokens only: no inline pass runs, and no reader here looks at one.
    """

    def __init__(self, text: str) -> None:
        self.text = text

    @cached_property
    def tokens(self) -> list[Token]:
        return _BLOCK_PARSER.parse(self.text)


def markup_regions(text: str, *, structure: BlockStructure | None = None) -> MarkupRegions:
    """Read the exact source regions that prose scanning and wikilink detection skip.

    Both skip code, links, images, raw HTML and comments. Prose also skips headings and
    table header rows, where an authored wikilink can still resolve, and Obsidian `%%`
    comments, which a reader never sees. Raises `MarkdownPositionError` when a parser
    position cannot be bound to the original text. `structure` is the same text's shared block parse.
    """
    if not text.strip():
        return MarkupRegions((), ())
    locations = _Locations(text, every_inline=True)
    _SPAN_PARSER.parse(text, {"locations": locations})
    code = _merge(locations.code)
    comments = _comments(text, code) if "<!--" in text else ()
    html = _InlineHtmlSpans()
    for span in locations.html_tags:
        html.record(text, span)
    excluded = _merge([*code, *locations.inert, *locations.html_tags, *html.spans, *comments])
    hidden = _comments(text, code, "%%", "%%") if "%%" in text else ()
    tables = table_header_spans(text, structure)
    return MarkupRegions(
        _merge([*excluded, *locations.headings, *hidden, *tables]), excluded,
        code if _may_have_code(text) else (),
    )


def table_header_spans(text: str, structure: BlockStructure | None = None) -> tuple[Span, ...]:
    """The source line of each table's header row: its cells name columns, not what a column holds.

    The parser decides what a table is, so a pipe in prose, in code or in a fence is no table.
    """
    if "|" not in text:
        return ()
    starts, ends = line_bounds(text)
    return _merge([
        (starts[token.map[0]], ends[token.map[1] - 1])
        for token in (structure if structure is not None else BlockStructure(text)).tokens
        if token.type == "thead_open" and token.map is not None
    ])


def outside(text: str, index: int, code: tuple[Span, ...]) -> bool:
    """Whether `index` is neither inside code nor backslash-escaped."""
    owner = bisect_right([start for start, _end in code], index) - 1
    return not (owner >= 0 and index < code[owner][1]) and not _escaped(text, index)


def _comments(
    text: str, code: tuple[Span, ...], opener: str = "<!--", closer: str = "-->",
) -> tuple[Span, ...]:
    """Comment spans outside code. An unclosed comment runs to the end, as the renderer hides it."""
    comments: list[Span] = []
    cursor = 0
    for found in re.finditer(re.escape(opener), text):
        start = found.start()
        if start < cursor or not outside(text, start, code):
            continue
        end = text.find(closer, start + len(opener))
        cursor = len(text) if end < 0 else end + len(closer)
        comments.append((start, cursor))
    return tuple(comments)


def scan_markdown(text: str) -> MarkdownRegions:
    """Locate code, then comment spans outside it, at exact original offsets."""
    code = code_spans(text)
    if "<!--" not in text:
        return MarkdownRegions(code)
    return MarkdownRegions(code, _comments(text, code))


@dataclass(frozen=True, slots=True)
class LocalLink:
    """A CommonMark link or image whose destination is a file path, not a URL."""

    target: str  # percent-decoded path, without the `#fragment`
    fragment: str | None
    image: bool  # written `![...](...)`


# One plain parser for link destinations and code text. The region parser above is
# customised to locate code at exact offsets and is not reused, so these parses never
# pay for that bookkeeping.
_LINK_PARSER = MarkdownIt("commonmark")
# Table header rows and Obsidian block IDs are block structure, so their reader skips the inline pass.
_BLOCK_PARSER = MarkdownIt("commonmark").enable("table").disable("inline")
# These fixed markdown-it token kinds own inline or following block IDs.
_INLINE_ID_BLOCKS = frozenset(("paragraph_open", "heading_open"))  # nosemgrep: ep-word-set -- parser protocol.
_FOLLOWING_ID_BLOCKS = frozenset(("table_open", "fence", "code_block"))  # nosemgrep: ep-word-set -- parser protocol.


@dataclass(frozen=True, slots=True)
class BlockName:
    name: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class BlockPlacement:
    kind: str
    level: int
    start: int
    end: int
    name: str | None = None


@dataclass(frozen=True, slots=True)
class ObsidianBlocks:
    names: tuple[BlockName, ...]
    first_paragraph_end: int | None
    placements: tuple[BlockPlacement, ...] = ()

    @property
    def first_paragraph_marker(self) -> BlockName | None:
        return next((marker for marker in self.names if marker.start == self.first_paragraph_end), None)

    def without_names(self, text: str) -> str:
        pieces = []
        start = 0
        for marker in self.names:
            pieces.append(text[start:marker.start])
            start = marker.end
        pieces.append(text[start:])
        return "".join(pieces).strip()


def is_block_name(value: str) -> bool:
    """Obsidian block IDs use only ASCII letters, digits and hyphens."""
    return bool(value) and value.isascii() and all(character.isalnum() or character == "-" for character in value)


def physical_block_name(preferred: str, choices: Iterable[str]) -> str | None:
    """Resolve a physical block name without guessing among several replacements."""
    names = tuple(dict.fromkeys(name for name in choices if is_block_name(name)))
    if preferred in names:
        return preferred
    return names[0] if len(names) == 1 else None


def obsidian_blocks(
    text: str, *, placements: bool = False,
    structure: BlockStructure | None = None, code: tuple[Span, ...] | None = None,
) -> ObsidianBlocks:
    """Read block IDs at CommonMark block boundaries, with exact marker offsets.

    A caller that already parsed `text` passes its shared `structure` and `code` (`MarkupRegions.code`).
    """
    starts, ends = line_bounds(text)
    if code is None:
        code = code_spans(text)
    names = []
    blocks: list[BlockPlacement] = []
    first_paragraph = None
    preceding: dict[int, tuple[str, int, int | None]] = {}
    for token in (structure if structure is not None else BlockStructure(text)).tokens:
        if token.map is None or not token.block or token.type == "inline":
            continue
        begin, stop = token.map
        prior = preceding.get(token.level)
        preceding[token.level] = token.type, stop, None
        if token.type == "paragraph_open" and stop == begin + 1 and prior is not None:
            kind, end, previous_block = prior
            line = text[starts[begin]:ends[begin]].strip()
            name = line.removeprefix("^")
            if (
                kind in _FOLLOWING_ID_BLOCKS
                and line.startswith("^") and is_block_name(name) and begin > end
                and not text[starts[end]:starts[begin]].strip()
            ):
                # The ID sits between blank lines. Removing its line and one separator
                # restores the original paragraph break.
                marker_end = starts[stop] if stop < len(starts) else len(text)
                names.append(BlockName(name, starts[begin - 1], marker_end))
                if previous_block is not None:
                    blocks[previous_block] = replace(blocks[previous_block], name=name)
                continue
        if token.type not in _INLINE_ID_BLOCKS:
            if placements and token.type in _FOLLOWING_ID_BLOCKS:
                preceding[token.level] = token.type, stop, len(blocks)
                blocks.append(BlockPlacement(token.type, token.level, starts[begin], ends[stop - 1]))
            continue  # These inline containers can carry a trailing marker on their own last line.
        line = text[starts[stop - 1]:ends[stop - 1]].rstrip()
        last = starts[stop - 1] + len(line)
        prefix, separator, name = line.rpartition(" ^")
        marker = starts[stop - 1] + len(prefix)
        block_name = None
        if separator and is_block_name(name) and outside(text, marker + 1, code):
            names.append(BlockName(name, marker, last))
            last = marker
            block_name = name
        if placements:
            blocks.append(BlockPlacement(token.type, token.level, starts[begin], last, block_name))
        if token.type == "paragraph_open" and first_paragraph is None:
            first_paragraph = last
    return ObsidianBlocks(tuple(names), first_paragraph, tuple(blocks))


def retain_block_names(before: str, after: str) -> str:
    """Carry existing names to unambiguous blocks in a structured replacement."""
    old = obsidian_blocks(before, placements=True).placements
    new = obsidian_blocks(after, placements=True).placements
    same_layout = tuple((block.kind, block.level) for block in old) == tuple((block.kind, block.level) for block in new)
    used_names = {block.name for block in new if block.name is not None}
    used_places = {index for index, block in enumerate(new) if block.name is not None}
    old_keys = [(block.kind, before[block.start:block.end]) for block in old]
    current: dict[tuple[str, str], list[int]] = {}
    for index, block in enumerate(new):
        current.setdefault((block.kind, after[block.start:block.end]), []).append(index)
    counts = Counter(old_keys)
    matches = {
        index: positions[0] for index, key in enumerate(old_keys)
        if counts[key] == 1 and len(positions := current.get(key, ())) == 1
    }
    edits: list[tuple[int, str]] = []

    def keep(name: str, position: int) -> None:
        if name in used_names or position in used_places:
            return
        target = new[position]
        suffix = f" ^{name}"
        if target.kind in _FOLLOWING_ID_BLOCKS:
            # This block already carried a standalone name in the previous revision.
            suffix = f"\n\n^{name}\n"
        edits.append((target.end, suffix))
        used_places.add(position)
        used_names.add(name)

    for index, position in matches.items():
        if name := old[index].name:
            keep(name, position)
    if same_layout and len(matches) == len(old) - 1:
        (changed,) = set(range(len(old))) - matches.keys()
        # An unchanged block can move into the edited block's old position.
        if changed not in matches.values() and (name := old[changed].name):
            keep(name, changed)
    for offset, suffix in sorted(edits, reverse=True):
        after = after[:offset] + suffix + after[offset:]
    return after


def block_headings(text: str) -> tuple[tuple[int, int, str], ...]:
    """The offset, depth and inline text of each top-level CommonMark heading."""
    offsets, _ = line_bounds(text)
    tokens = _LINK_PARSER.parse(text)
    return tuple(
        (offsets[token.map[0]], int(token.tag[1:]), tokens[index + 1].content)
        for index, token in enumerate(tokens)
        if token.type == "heading_open" and token.level == 0 and token.map is not None
    )


def inline_code(text: str) -> tuple[str, ...]:
    """The text of each inline code span in `text`, in source order, as CommonMark reads it."""
    if "`" not in text:
        return ()
    return tuple(
        child.content
        for token in _LINK_PARSER.parse(text)
        for child in token.children or ()
        if child.type == "code_inline"
    )


def local_links(text: str) -> tuple[LocalLink, ...]:
    """Links and images in `text` that name a local file, in source order.

    markdown-it owns what is a link, so code spans, reference definitions and
    escapes follow CommonMark. A destination with a URL scheme or a network
    location, and a bare `#fragment`, is not a file and is left out.
    """
    if "](" not in text and "]:" not in text:
        # An inline link or image has "](", a reference one has a "[label]:" definition, and an
        # autolink always names a scheme: no other text holds a local link, so it needs no parse.
        return ()
    links: list[LocalLink] = []

    def visit(tokens) -> None:  # noqa: ANN001
        for token in tokens:
            if token.type == "link_open":
                destination = token.attrGet("href")
            elif token.type == "image":
                destination = token.attrGet("src")
            else:
                destination = None
            if isinstance(destination, str) and destination:
                parts = urlsplit(destination)
                if not parts.scheme and not parts.netloc and parts.path:
                    links.append(
                        LocalLink(
                            target=unquote(parts.path),
                            fragment=unquote(parts.fragment) or None,
                            image=token.type == "image",
                        )
                    )
            if token.children:
                visit(token.children)

    visit(_LINK_PARSER.parse(text))
    return tuple(links)


@dataclass(frozen=True, slots=True)
class ExternalLink:
    """A CommonMark link whose destination is a network location, as written."""

    url: str
    label: str  # the link's visible text


def external_links(text: str) -> tuple[ExternalLink, ...]:
    """Links in `text` that name a network location, in source order and first-seen per URL.

    markdown-it owns what is a link, so code spans, reference definitions and escapes follow
    CommonMark. A destination with a scheme and a network location is external; a file path, a
    bare `#fragment` and an image are not.
    """
    found: dict[str, str] = {}

    def visit(tokens) -> None:  # noqa: ANN001
        url: str | None = None
        label: list[str] = []
        for token in tokens:
            if token.type == "link_open":
                href = token.attrGet("href")
                parts = urlsplit(href) if isinstance(href, str) and href else None
                url = href if parts is not None and parts.scheme and parts.netloc else None
                label = []
            elif token.type == "link_close":
                if url is not None:
                    found.setdefault(url, "".join(label).strip())
                url = None
            elif url is not None and token.type in {"text", "code_inline"}:  # nosemgrep: ep-word-set -- markdown-it's own token types, fixed by the parser
                label.append(token.content)
            if token.children:
                visit(token.children)

    visit(_LINK_PARSER.parse(text))
    return tuple(ExternalLink(url, label) for url, label in found.items())


def _address_parser() -> MarkdownIt:
    """CommonMark that keeps each address as written and also reads a bare `http` or `https` address in prose."""
    parser = MarkdownIt("commonmark", {"linkify": True}).enable(["linkify", "table"])
    # markdown-it percent-encodes a destination, which no longer equals the address as it was written.
    parser.normalizeLink = lambda url: url  # type: ignore[method-assign]
    parser.linkify.set({"fuzzy_link": False, "fuzzy_email": False, "fuzzy_ip": False})
    parser.core.ruler.before("inline", "addresses_only", _keep_inline_with_addresses)
    return parser


def _keep_inline_with_addresses(state) -> None:  # noqa: ANN001
    """Empty each inline block that can hold no address, so the inline rules, most of a parse, skip it."""
    by_reference = any("://" in item["href"] for item in state.env.get("references", {}).values())
    for token in state.tokens:
        if token.type == "inline" and "://" not in token.content and not (by_reference and "[" in token.content):
            token.content = ""


_ADDRESS_PARSER = _address_parser()
#: The address matcher keeps its match state on the instance, so one thread parses at a time.
_ADDRESS_PARSER_LOCK = threading.Lock()


def _address_blocks(text: str) -> str:
    """The part of `text` that has to be parsed for its addresses: the paragraphs that hold one, or the whole text.

    A paragraph that starts at the margin reads the same alone, unless a fence, raw HTML or a reference
    definition elsewhere on the page can change what it is. An indented one can be code or continue a list.
    """
    if any(marker in text for marker in ("```", "~~~", "<", "]:", "\r", "\0")):
        return text
    blocks = [block for block in _BLANK_LINES.split(text) if "://" in block]
    return text if any(block[0] in " \t" for block in blocks) else "\n\n".join(blocks)


#: One or more blank lines, as CommonMark separates blocks.
_BLANK_LINES = re.compile(r"\n(?:[ \t]*\n)+")


def web_addresses(text: str) -> tuple[str, ...]:
    """The `http` and `https` addresses that `text` cites, as written, in source order and first-seen each.

    A Markdown link gives its destination, and a bare address in prose gives itself. An address in code, in
    raw HTML or of an image is not cited.
    """
    if "://" not in text:
        return ()
    with _ADDRESS_PARSER_LOCK:
        tokens = _ADDRESS_PARSER.parse(_address_blocks(text))
    found: dict[str, None] = {}
    for token in tokens:
        for child in token.children or ():
            href = child.attrGet("href") if child.type == "link_open" else None
            if isinstance(href, str) and href.partition("://")[0].lower() in ("http", "https"):
                found.setdefault(href)
    return tuple(found)


def inline_destination_spans(text: str) -> tuple[Span, ...]:
    """Exact original offsets of every inline link or image destination, in source order.

    markdown-it owns what is a link, so code spans and escapes follow CommonMark. An
    angle-wrapped `](<...>)` destination reports its inside without the brackets. A
    reference-style `[label]:` target is a block definition, not an inline destination,
    and is left out.
    """
    if "](" not in text:
        return ()
    locations = _Locations(text, every_inline=True)
    _SPAN_PARSER.parse(text, {"locations": locations})
    spans: dict[int, Span] = {}
    for start, end in locations.links:
        cursor = start
        while (opening := text.find("](", cursor, end)) >= 0:
            begin = cursor = opening + 2
            if text[begin] == "<":
                begin += 1
                close = text.find(">", begin, end)
                stop = close if close >= 0 else end
            else:
                depth = 0
                stop = begin
                while stop < end:
                    char = text[stop]
                    if char in " \t\r\n" or (char == ")" and depth == 0):
                        break
                    if char == "(":
                        depth += 1
                    elif char == ")":
                        depth -= 1
                    stop += 1
            if begin not in spans:
                spans[begin] = (begin, stop)
    return tuple(spans.values())


# Obsidian's inline tag token: `#` opened at a line start or after whitespace, then
# letters, digits, `_`, `-` and `/`. This checks a token's shape inside text the
# CommonMark scan has already cleared of code and comments; it reads no meaning.
_INLINE_TAG = re.compile(r"(?<!\S)#([\w/-]+)")


def inline_tags(text: str) -> tuple[str, ...]:
    """Inline `#tags` outside code, comments and escapes, in first-seen order.

    A token of digits alone is not a tag (`#1984`), and a heading needs a space after
    its marks, so `# Title` never matches. Normalization stays with the caller.
    """
    if "#" not in text:
        return ()
    regions = scan_markdown(text)
    comments = regions.comment_spans
    tags: dict[str, None] = {}
    for match in _INLINE_TAG.finditer(text):
        start = match.start()
        if not outside(text, start, regions.code_spans):
            continue
        if any(open_ <= start < close for open_, close in comments):
            continue
        token = match.group(1)
        if not token.isdigit():
            tags.setdefault(token, None)
    return tuple(tags)
