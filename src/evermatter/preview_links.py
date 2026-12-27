"""Leave half a link out at the cuts of a search preview.

Only a link that closes is a link here: a wikilink as `vault.iter_body_wikilinks` reads it, a
`[label](target)` with its closing parenthesis, and an address after its scheme, each in one
paragraph and outside code. Anything else is text, and a cut in it stays as it is.
`tests/fixtures/preview_links.json` holds the cases that this module, that reader and
`native/read-engine/src/search/preview_links.rs` share.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import NamedTuple
from unicodedata import category

from . import vault

#: How far from a cut a link is looked for, in characters. A cut in a longer link stays as it is.
REACH = 2048

#: How many brackets are read back to the start of a label, and how many `](` are tried for its end.
_BRACKETS, _ENDS = 16, 4

_GAP = re.compile(r"\n[^\S\n]*\n")
_FENCE = re.compile(r"\n {0,3}(`{3,}|~{3,})([^\n]*)")
#: Inline code as `vault._mask_code_spans` reads it: as many marks at its end as at its start.
_CODE = re.compile(r"`(`*+)[^\n`]++`\1")
_WIKILINK = re.compile(r"\[\[[^\]\n|][^\]\n]*+\]\]")
_ESCAPED = re.compile(rf"\\(?!{_WIKILINK.pattern})[\\!\[\]()]")
#: The rest of a target, which may hold one level of its own parentheses, and its end.
_TARGET = re.compile(r"(?:[^()\n]++|\([^()\n]*+\))*+\)")
#: An address, after a character that cannot belong to its scheme.
# nosemgrep: ep-lexical-intent -- The pattern reads the fixed syntax of an address, not a meaning.
_ADDRESS = re.compile(
    r"(?:^|[^A-Za-z0-9+.-])((?:[A-Za-z][A-Za-z0-9+.-]*+://|(?ai:mailto:|file:/))"
    r"(?:[^\s\"'<>\[\]()]++|\([^\s\"'<>\[\]()]*+\))++)"
)


class _Link(NamedTuple):
    """Where a link stands, and the label that a reader sees of it; empty when it has none."""

    start: int
    label: int
    label_end: int
    end: int


def trim(
    text: str, start: int, end: int, match: Callable[[], tuple[int, int] | None] | None = None,
) -> tuple[str, bool, bool] | None:
    """`text[start:end]` without the half links at its ends, and whether each end cut one.

    None when neither end cuts a link, and when the links leave no other word to show: the cut then
    stays as it is. A cut link keeps the part of its label that the cut shows, up to a whole word,
    and the `match`. An ellipsis stands wherever text went, so every piece between two of them
    stands in `text` word for word.
    """
    left, right = _half(text, start, start, end), _half(text, end, start, end)
    if not left and not right:
        return None
    shown = bytearray(b"x" * (end - start))

    def mark(first: int, last: int, value: bytes) -> None:
        first, last = max(first, start) - start, min(last, end) - start
        if first < last:
            shown[first:last] = value * (last - first)

    def pieces() -> list[str]:
        return [
            text[start + run.start():start + run.end()] for run in re.finditer(b"x+", shown)
        ]

    for first, last in left + right:
        mark(first, last, b"-")
    if not any(char.isalnum() for piece in pieces() for char in piece):
        return None
    if match is not None and (found := match()) is not None:
        first, last = max(start, found[0]), min(end, found[1])
        if first < last and b"-" in shown[first - start:last - start]:
            # A match can stand on its own as words. Restoring syntax could put half a link back.
            if not all(char.isalnum() or char.isspace() or category(char).startswith("M")
                       for char in text[first:last]):
                return None
            mark(first, last, b"x")
    kept = [piece for piece in pieces() if not piece.isspace()]
    return "…".join(kept), bool(left), bool(right)


def near(text: str, cut: int) -> bool:
    """The cheap question before a link is read: can `cut` fall into one?"""
    low, high = max(0, cut - REACH), min(len(text), cut + REACH)
    if not low < cut < high:
        return False
    if text.find("](", low, high) >= 0:
        if text.rfind("[", low, cut + 1) >= 0 and text.find(")", cut, high) >= 0:
            return True
    opening, closing = text.rfind("[[", low, cut + 2), text.find("]]", cut - 1, high)
    if opening >= 0 and closing >= 0 and text.find("\n", opening, closing) < 0:
        return True
    first, last = _word(text, cut, low, high)
    return first < cut < last and text.find(":", first, last) >= 0


def _word(text: str, cut: int, low: int, high: int) -> tuple[int, int]:
    """The run of characters around `cut` that no white space breaks."""
    before, after = text[low:cut], text[cut:high]
    first = cut if before[-1].isspace() else cut - len(before.rsplit(None, 1)[-1])
    last = cut if after[0].isspace() else cut + len(after.split(None, 1)[0])
    return first, last


def _half(text: str, cut: int, start: int, end: int) -> list[tuple[int, int]]:
    """What the links that `cut` falls into lose: all but the label, and its broken word."""
    links = _across(text, cut)
    if not links:
        return []
    spans = [
        span for link in links
        for span in ((link.start, link.label), (link.label_end, link.end))
    ]
    _, label, label_end, _ = max(links)
    if label < cut < label_end:
        first, last = _word(text, cut, label, label_end)
        rest = text[max(start, label):first] if cut == end else text[last:min(end, label_end)]
        # Without another word of the label the broken one stays, as in any text. An address does not.
        if first < cut < last and (rest.strip() or _ADDRESS.search(text[first:last])):
            spans.append((first, last))
    return spans


def _across(text: str, cut: int) -> list[_Link]:
    """The links that `cut` falls into: one, and one in its label, such as a picture."""
    if not near(text, cut):
        return []
    low = max(0, cut - REACH)
    region = text[low:cut + REACH]
    if "`" in region:
        region = _without_code(text, low, region)
    links = _bracketed(region, cut - low) or _address(region, cut - low, cut + REACH < len(text))
    if not links or _fenced(text, low + links[0].start, low + links[0].end):
        return []
    return [_Link(*(low + place for place in link)) for link in links]


def _without_code(text: str, low: int, region: str) -> str:
    """`region`, which starts at `low`, with its inline code blanked. Code pairs from the start of its line."""
    start = 0
    if text.count("`", text.rfind("\n", 0, low) + 1, low) % 2:
        close = region.find("`") + 1
        start = 0 if "\n" in region[:close] else close
    return " " * start + _CODE.sub(lambda code: " " * len(code[0]), region[start:])


def _fenced(text: str, start: int, end: int) -> bool:
    """Whether `text[start:end]` touches a code block, as `vault._mask_code_spans` reads one."""
    end = text.find("\n", end) if text.find("\n", end) >= 0 else len(text)
    if not any(text.find(mark, 0, end) >= 0 and text.find(mark * 3, 0, end) >= 0 for mark in "`~"):
        return False
    fence = ""
    for line in _FENCE.finditer("\n" + text[:end]):
        if line.start() > start:
            return True
        marks, rest = line.groups()
        if not fence:
            fence = marks
        elif marks.startswith(fence) and not rest.strip():
            fence = ""
    return bool(fence)


def _bracketed(text: str, cut: int) -> list[_Link]:
    links = _wikilink(text, cut)
    if "](" not in text:
        return links
    if "\\" in text:
        text = _ESCAPED.sub("xx", text)
    first, last = (links[0].start, links[0].end) if links else (cut, cut)
    while link := _markdown(text, first, last):
        links = [link, *(links if last <= link.label_end else ())]
        first, last = link.start, link.end
        if text[first] != "!":
            break  # Only a picture stands in the label of another link.
    return links


def _wikilink(text: str, cut: int) -> list[_Link]:
    """The wikilink around `cut`. None holds a `]` or a line end, so it is read from the last one on."""
    at = cut - text.startswith("]]", cut - 1)
    first, last = max(text.rfind("]", 0, at), text.rfind("\n", 0, at)) + 1, text.find("]]", at) + 2
    if last < 2 or text.find("[[", first, cut + 2) < 0:
        return []
    for match in vault.iter_wikilinks(vault._WIKILINK_PATTERN, text[first:last]):
        opening, bar, end = (first + place for place in (match.start(), match.end(1), match.end()))
        start = opening - (text[opening - 1:opening] == "!")
        if start < cut < end:
            return [_Link(start, bar + 1 if text[bar] == "|" else end - 2, end - 2, end)]
    return []


def _markdown(text: str, first: int, last: int) -> _Link | None:
    """The nearest Markdown link around `text[first:last]`, which stands in its target or its label."""
    around = []
    if (at := text.rfind("](", 0, first + 1)) >= 0:
        link = _ending(text, at)
        if link is not None and link.end > last:
            around.append(link)
    at = last
    for _ in range(_ENDS):
        if (at := text.find("](", at)) < 0:
            break
        link = _ending(text, at)
        if link is not None and link.start < first:
            around.append(link)
        if link is not None and (link.start < first or text[link.start] != "!"):
            break  # It holds the place, or it is a link of its own, which no label can hold.
        at = at + 2 if link is None else link.end
    return max(around, default=None)


def _ending(text: str, label_end: int) -> _Link | None:
    """The Markdown link whose label ends at the `](` of `label_end`."""
    opening = _opening(text, label_end)
    target = _TARGET.match(text, label_end + 2)
    if opening < 0 or not target or _WIKILINK.match(text, opening) or _GAP.search(text, opening, label_end):
        return None
    return _Link(opening - (text[opening - 1:opening] == "!"), opening + 1, label_end, target.end())


def _opening(text: str, at: int) -> int:
    """The `[` that is open at `at`, or -1 when the brackets before it do not pair."""
    depth = 0
    for _ in range(_BRACKETS):
        opening = text.rfind("[", 0, at)
        closing = text.rfind("]", max(opening, 0), at)
        if closing >= 0:
            depth, at = depth + 1, closing
        elif opening < 0 or not depth:
            return opening
        else:
            depth, at = depth - 1, opening
    return -1


def _address(text: str, cut: int, more: bool) -> list[_Link]:
    first, last = _word(text, cut, 0, len(text))
    if ":" not in text[first:last]:
        return []
    for match in _ADDRESS.finditer(text[first:last]):
        start, end = first + match.start(1), first + match.end(1)
        if more and end == len(text):
            continue  # Its end is out of reach.
        if text[start - 1:start] == "<" and text.startswith(">", end):
            start, end = start - 1, end + 1
        else:
            end = start + len(text[start:end].rstrip(".,;:!?"))
        if start < cut < end:
            return [_Link(start, end, end, end)]
    return []
