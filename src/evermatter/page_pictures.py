"""The pictures that a saved web page names: which ones its HTML holds, and the lines that name them in the page's text.

The HTML is hostile input. It is parsed by libxml2 with no network and its own depth limit, walked once, and nothing of it
runs. The caller bounds its size, and the work here grows in step with that size. The section speaks only of pictures that
were found: a script, a frame or a style can show others, so nothing here says that a page has none.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from . import acquisition_policy as policy
from .vocabulary.bootstrap import one_line

#: The fixed line that begins the section.
HEADING = "Pictures on this page"
#: The most pictures that one page names, and the most characters of a picture's words. Both only stop a runaway page:
#: an article has far fewer, and a long description of a chart is shorter.
MAX_PICTURES = 500
MAX_WORDS_CHARS = 2_000
#: A caption that several pictures share stands whole at the first of them, and with this many characters at the others.
REPEATED_WORDS_CHARS = 100
#: A picture without a caption that states a shorter side is an icon or a tracking pixel.
MIN_SIDE = 100
#: A wider file is passed over when a smaller one is offered, so that the named file stays one that can be kept.
MAX_WIDTH = 4096
#: The longest address that a save takes (`link_acquisition.MAX_URL_CHARS`). A longer one is never read against another.
_MAX_ADDRESS_CHARS = 2048
#: How many addresses are read against the page's. Each costs as much as the page's own address is long.
_MAX_READ = 2_000
#: A longer host is no host name: DNS allows 253 characters, and a port follows.
_MAX_HOST_CHARS = 260

# The HTML standard's own white space, and its grammar of `srcset` and of a dimension: formats, not vocabularies.
_SPACE = " \t\n\f\r"
_CANDIDATE = re.compile(rf"[{_SPACE},]*([^{_SPACE}]+)")
_DESCRIPTORS = re.compile(r"[^,(]*(?:\([^)]*\)?[^,(]*)*")
_WIDTH = re.compile(r"([0-9]+)w")
# One way to match each number, so that a long run of digits ends at once and is not tried at every split.
_DENSITY = re.compile(r"([0-9]+(?:\.[0-9]+)?|\.[0-9]+)x")
_HEIGHT = re.compile(r"[0-9]+h")
_SIDE = re.compile(rf"[{_SPACE}]*([0-9]+(?:\.[0-9]+)?)(?:px)?[{_SPACE}]*")
#: The characters that stay as they are in a path or a query. `%` stays, so an address that is encoded is not encoded twice.
_ADDRESS_SAFE = "%/:=&?~+!$,;'@()*"
#: Each mark that could open a heading, a link, code, markup or a block reference, as its character reference.
_MARKS = str.maketrans({mark: f"&#{ord(mark)};" for mark in "\\`[]<>#~^"})
#: The joiners that Persian, Indic scripts and emoji need. Every other character that does not print is dropped.
_JOINERS = "\u200c\u200d"


@dataclass(frozen=True, slots=True)
class Picture:
    """One picture of a page: its caption or alternative text, and its address when a save can take that address."""

    words: str
    address: str | None


@dataclass(frozen=True, slots=True)
class Found:
    """The pictures to name, in the order of the section, and whether the page's file holds others."""

    pictures: tuple[Picture, ...] = ()
    more: bool = False


NOTHING = Found()


class _File(NamedTuple):
    """One file that `srcset` offers. Of two, the one whose `rank` is greater is taken."""

    rank: tuple[bool, bool, bool, float]
    address: str


@dataclass(slots=True)
class _Figure:
    caption: str = ""
    pieces: list[str] = field(default_factory=list)
    room: int = MAX_WORDS_CHARS

    def add(self, text: str) -> None:
        """Keep one caption of the figure. Each is cleaned once, so the work grows in step with the page."""
        if self.room > 0 and (said := _plain(text)):
            self.pieces.append(said)
            self.room -= len(said) + 1


@dataclass(slots=True)
class _Sources:
    """The best file that the `source` elements of one `picture` offer, and the best that they keep for a lazy loader."""

    shown: _File | None = None
    lazy: _File | None = None


@dataclass(frozen=True, slots=True)
class _Image:
    address: str
    alt: str
    small: bool
    figure: _Figure | None


@dataclass(slots=True)
class _Part:
    """A part of the page: how much text it holds, and which of the page's images stand in it."""

    text: int
    first: int
    end: int = 0


@dataclass(slots=True)
class _Walk:
    images: list[_Image] = field(default_factory=list)
    main_parts: list[_Part] = field(default_factory=list)
    text: int = 0


def read(html: bytes, *, pages: Sequence[str], can_be_saved: Callable[[str], bool]) -> Found:
    """The pictures that the page's HTML names in its main part. Raises what the parser raises: the caller goes on without.

    `pages` are the addresses of the page, first the one that served the file, which a relative address is read against.
    `can_be_saved` says whether `save_source` takes an address.
    """
    from lxml import etree

    from . import page_text

    parser = etree.HTMLParser(encoding="utf-8", no_network=True, remove_comments=True, remove_pis=True, huge_tree=False)
    root = etree.fromstring(page_text.decode(html).encode("utf-8", errors="replace"), parser)
    if root is None:
        return NOTHING
    body = root.find("body")
    walk = _walk(root if body is None else body)
    named = next((element.get("href") for element in root.iter("base") if element.get("href")), None)
    base = (named and len(named) <= _MAX_ADDRESS_CHARS and _address(named, pages[0])) or pages[0]
    if len(base) > _MAX_ADDRESS_CHARS:  # encoded, it can be longer than it was written
        base = pages[0]
    own = {_address(page, page) for page in pages}
    return _chosen(_main_images(walk), base, own, can_be_saved)


def _main_images(walk: _Walk) -> list[_Image]:
    """The images of the one main part with the most text, when it holds at least half of the page's; else of the page."""
    # Of two parts with the same text, such as an `article` in a `main`, the one with more images is taken.
    part = max(walk.main_parts, key=lambda part: (part.text, part.end - part.first), default=None)
    if part is None or not part.text or part.text * 2 < walk.text:
        return walk.images
    return walk.images[part.first:part.end]


def _walk(body: Any) -> _Walk:
    """Read the tree once, in the order of the page."""
    from lxml import etree
    from lxml.html import defs

    walk = _Walk()
    open_parts: list[_Part] = []
    figures: list[_Figure] = []
    sources: list[_Sources] = []
    captions: list[tuple[_Figure | None, list[str]]] = []
    unread = 0  # open elements whose text is not text of the page

    def text(value: str | None) -> None:
        if value and not unread:
            walk.text += sum(map(len, value.split()))
            if captions:
                captions[-1][1].append(value)

    for event, element in etree.iterwalk(body, events=("start", "end")):
        tag = element.tag
        # nosemgrep: ep-lexical-intent, ep-word-membership -- element names and a role that HTML and ARIA fix.
        main = tag in ("article", "main") or "main" in element.get("role", "").lower().split()
        # nosemgrep: ep-word-membership -- element names that the HTML standard fixes.
        silent = tag in ("script", "style", "noscript", "template")
        if event == "start":
            unread += silent
            if main:
                open_parts.append(_Part(walk.text, len(walk.images)))
            if captions and (tag == "br" or tag in defs.block_tags):
                captions[-1][1].append(" ")  # two lines of a caption stay two words
            if tag == "figure":
                figures.append(_Figure())
            elif tag == "figcaption":
                captions.append((figures[-1] if figures else None, []))
            elif tag == "picture":
                sources.append(_Sources())
            elif tag == "source" and sources:
                kept = not element.get("type") or policy.content_row(element.get("type")) is not None
                sources[-1].shown = _better(sources[-1].shown, _widest(element.get("srcset"), kept))
                sources[-1].lazy = _better(sources[-1].lazy, _widest(element.get("data-srcset"), kept))
            elif tag == "img":
                image = _image(element, sources[-1] if sources else _Sources(), figures[-1] if figures else None)
                if image is not None:
                    walk.images.append(image)
            text(element.text)
            continue
        unread -= silent
        if main:
            part = open_parts.pop()
            part.text, part.end = walk.text - part.text, len(walk.images)
            walk.main_parts.append(part)
        if tag == "figure":
            figure = figures.pop()
            figure.caption = _plain(" ".join(figure.pieces))
        elif tag == "picture":
            sources.pop()
        elif tag == "figcaption":
            figure, pieces = captions.pop()
            if figure is not None:
                figure.add("".join(pieces))
        if element is not body:
            text(element.tail)
    return walk


def _image(element: Any, sources: _Sources, figure: _Figure | None) -> _Image | None:
    """One `img` with the address it shows, or None when it has none of its own."""
    shown = _better(_widest(element.get("srcset")), sources.shown)
    lazy = _better(_widest(element.get("data-srcset")), sources.lazy)
    address = (shown and shown.address) or (lazy and lazy.address) or _own(element.get("data-src")) or _own(element.get("src"))
    if not address:
        return None
    sides = [_SIDE.fullmatch(element.get(side, "")) for side in ("width", "height")]
    small = any(side is not None and float(side[1]) < MIN_SIDE for side in sides)
    return _Image(address, element.get("alt", ""), small, figure)


def _own(address: str | None) -> str:
    """The address, or nothing when it is absent or is the picture itself (`data:`)."""
    address = (address or "").strip(_SPACE)
    return "" if address[:5].lower() == "data:" else address


def _offered(srcset: str) -> Iterator[tuple[str, str]]:
    """Each address and its descriptors, split as the HTML standard does: an address itself can hold commas."""
    at = 0
    while (found := _CANDIDATE.match(srcset, at)) is not None:
        at, address = found.end(), found[1]
        if address.endswith(","):
            yield address.rstrip(","), ""
            continue
        descriptors = _DESCRIPTORS.match(srcset, at)
        assert descriptors is not None  # the pattern also matches nothing
        at = descriptors.end()
        yield address, descriptors[0]


def _widest(srcset: str | None, kept: bool = True) -> _File | None:
    """The widest file that `srcset` offers. `kept` says whether a picture save keeps files of its type."""
    best = None
    for address, descriptors in _offered(srcset or ""):
        address, width, density = _own(address), None, 1.0
        for descriptor in descriptors.split():
            if (found := _WIDTH.fullmatch(descriptor)) is not None:
                width = float(found[1])
            elif (found := _DENSITY.fullmatch(descriptor)) is not None:
                density = float(found[1])
            elif _HEIGHT.fullmatch(descriptor) is None:
                address = ""  # the standard drops a file with a descriptor that it does not know
        if not address:
            continue
        size = density if width is None else width
        fits = width is None or width <= MAX_WIDTH
        best = _better(best, _File((kept, fits, width is not None, size if fits else -size), address))
    return best


def _better(first: _File | None, second: _File | None) -> _File | None:
    if first is None or second is None:
        return first or second
    return second if second.rank > first.rank else first


def _address(address: str, base: str) -> str | None:
    """`address` made absolute and written in ASCII, as a request sends it, without its fragment; None when it names no host."""
    try:
        parts = urlsplit(urljoin(base, address))
        if not parts.netloc or len(parts.netloc) > _MAX_HOST_CHARS:
            return None
        host = parts.netloc.encode("idna").decode("ascii")
        if quote(host, safe=":@[]") != host:
            return None
        return urlunsplit(
            (parts.scheme, host, quote(parts.path, safe=_ADDRESS_SAFE), quote(parts.query, safe=_ADDRESS_SAFE), ""))
    except ValueError:  # a broken address, or a host that IDNA refuses
        return None


def _chosen(
    images: Sequence[_Image], base: str, own: set[str | None], can_be_saved: Callable[[str], bool],
) -> Found:
    """The pictures to name: each address once, first those with words, at most `MAX_PICTURES`."""
    worded: list[tuple[str, str]] = []
    bare: list[tuple[str, str]] = []
    for image in images:
        words = image.figure.caption if image.figure is not None else ""
        if image.small and not words:
            continue
        words = words or _plain(image.alt)
        (worded if words else bare).append((image.address, words))

    def saved(address: str) -> bool:
        return len(address) <= _MAX_ADDRESS_CHARS and can_be_saved(address)

    named: dict[str, str] = {}
    more = False
    # A page with very many pictures without words still names the ones that have words.
    for read_so_far, (written, words) in enumerate((*worded, *bare)):
        # Several images of one `picture` can share one long address, so such an address stays as it is written.
        address = written if len(written) > _MAX_ADDRESS_CHARS else _address(written, base)
        if read_so_far == _MAX_READ:
            more = more or address not in named
            break
        if address is None or address in own or address in named:
            continue
        if len(named) == MAX_PICTURES:
            more = True
            break
        if words or saved(address):
            named[address] = words
        else:
            more = True  # without words and without an address to save, a line would say nothing
    shown: set[str] = set()
    pictures = []
    for address, words in named.items():
        pictures.append(Picture(one_line(words, REPEATED_WORDS_CHARS) if words in shown else words,
                                address if saved(address) else None))
        shown.add(words)
    return Found(tuple(pictures), more)


def _plain(text: str) -> str:
    """A site's words on one line, without characters that do not print, such as the ones that turn the writing direction."""
    line = " ".join(text.split())
    return one_line("".join(mark for mark in line if mark.isprintable() or mark in _JOINERS), MAX_WORDS_CHARS)


def _line(picture: Picture) -> str:
    """One line of the section. The address stands as code, which opens no link and keeps each of its characters."""
    words = picture.words.translate(_MARKS)
    address = f"`{picture.address}`" if picture.address else ""
    return f"- {' — '.join(part for part in (words, address) if part)}"


def _first_line(count: int, more: bool) -> str:
    named = "1 picture of this page is named" if count == 1 else f"{count} pictures of this page are named"
    return f"{named} at the end of this text{', and more were found' if more else ''}."


def with_section(text: str, found: Found, *, limit: int, before: str = "") -> tuple[str, int]:
    """`before`, the line that leads to the section, `text` and the section, and how many pictures the section names.

    The section is cut to the lines that still fit in `limit` characters. When none fits, and when nothing was found, the
    result is `before` and `text` alone, and 0.
    """
    lines = [_line(picture) for picture in found.pictures]
    length = sum(len(line) + 1 for line in lines)
    for count in range(len(lines), 0, -1):
        # The lengths alone decide, so that only the section that fits is put together.
        parts = [part for part in (before, _first_line(count, found.more or count < len(lines)), text, HEADING) if part]
        if sum(len(part) + 2 for part in parts) + length - 1 <= limit:
            return "\n\n".join((*parts, "\n".join(lines[:count]))), count
        length -= len(lines[count - 1]) + 1
    return "\n\n".join(part for part in (before, text) if part), 0


def reply_sentence(count: int) -> str:
    """What the reply of a save says about the pictures that its text names."""
    return "The saved text names 1 picture of the page, which is not kept." if count == 1 else (
        f"The saved text names {count} pictures of the page, which are not kept.")
