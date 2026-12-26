"""Remove partial links at the edges of an already selected search preview."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

LOOKAROUND = 2048


@dataclass(frozen=True, slots=True)
class _Link:
    start: int
    end: int
    label_start: int
    label_end: int


def _links(text: str, start: int, end: int) -> Iterator[_Link]:
    """Scan once. An address or label that crosses the window ends at its edge."""
    brackets: list[int] = []
    at = start
    while at < end:
        char = text[at]
        after = at + 1
        if char == "\\" and after < end and text[after] in r"\[]()!|<>":
            at += 2
            continue
        if char == "[" and text.startswith("[[", at, end):
            # A second opening pair starts a new candidate. Never retry a failed scan.
            stop = at + 2
            label = None
            while stop < end and not text.startswith(("[[", "]]"), stop, end):
                if text[stop] == "|" and label is None:
                    label = stop + 1
                stop += 1
            closed = text.startswith("]]", stop, end)
            if closed or stop == end < len(text):
                limit = stop + 2 if closed else end
                opening = at - (at > start and text[at - 1] == "!")
                yield _Link(opening, limit, stop if label is None else label, stop)
            at = stop + 2 if closed else stop
            continue
        if char == "[":
            brackets.append(at)
        elif char == "]" and brackets:
            opening = brackets.pop()
            if after < end and text[after] in "([":
                limit, closed = _destination(text, after, end)
                if closed or limit == end < len(text):
                    first = opening - (opening > start and text[opening - 1] == "!")
                    yield _Link(first, limit, opening + 1, at)
                at = limit
                continue
        elif char in "hHoOeE" and (
            at == start or not (text[at - 1].isalnum() or text[at - 1] == "_")
        ):
            # These are URL schemes, independent of how any vault resolves page names.
            head = text[at:min(at + 13, end)].lower()
            scheme = next((s for s in ("https://", "http://", "obsidian://", "evermatter://", "exomem://")
                           if head.startswith(s)), None)
            if scheme is not None:
                addr = at + len(scheme)
                stop = addr
                depth = 0
                while stop < end:
                    value = text[stop]
                    if value.isspace() or value in "\"'<>[]":
                        break
                    if value == ")" and depth == 0:
                        break
                    depth += (value == "(") - (value == ")")
                    stop += 1
                if stop > addr:
                    first = at
                    limit = stop
                    if at > start and text[at - 1] == "<" and stop < end and text[stop] == ">":
                        first -= 1
                        limit += 1
                    elif stop != end or end == len(text):
                        while limit > addr and text[limit - 1] in ".,;:!?":
                            limit -= 1
                    if limit > addr:
                        yield _Link(first, limit, limit, limit)
                at = stop
                continue
        at = after


def _destination(text: str, opening: int, end: int) -> tuple[int, bool]:
    """The end of an inline destination or reference identifier."""
    reference = text[opening] == "["
    depth = 1
    at = opening + 1
    while at < end:
        char = text[at]
        at += 1
        if char == "\\" and at < end:
            at += 1
        elif reference:
            if char == "]":
                return at, True
            if char == "[":
                return at - 1, False
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if not depth:
                return at, True
    return end, False


def _edge(text: str, cut: int) -> tuple[_Link | None, list[_Link]]:
    if not 0 < cut < len(text):
        return None, []
    start = max(0, cut - LOOKAROUND)
    end = min(len(text), cut + LOOKAROUND)
    if text.find("[", start, end) < 0 and text.find("://", start, end) < 0:
        return None, []
    links = list(_links(text, start, end))
    link = min((link for link in links if link.start < cut < link.end),
               key=lambda link: link.start, default=None)
    return link, links


def _label(
    text: str, start: int, end: int, link: _Link, links: list[_Link], match: tuple[int, int] | None,
) -> str:
    if match is None or match[1] <= start or match[0] >= end:
        return ""
    # A linked image has a label inside a label. Mask each delimiter and
    # destination once, then keep the part of the match inside the cut.
    visible = bytearray(end - start)

    def set_span(begin: int, stop: int, value: int) -> None:
        begin, stop = max(start, begin), min(end, stop)
        if begin < stop:
            visible[begin - start:stop - start] = bytes([value]) * (stop - begin)

    set_span(link.label_start, link.label_end, 1)
    for inner in links:
        if link.label_start <= inner.start < inner.end <= link.label_end:
            set_span(inner.start, inner.label_start, 0)
            set_span(inner.label_end, inner.end, 0)
    set_span(*match, 1)
    pieces = []
    previous = False
    for char, keep in zip(text[start:end], visible, strict=True):
        if keep:
            if pieces and not previous:
                pieces.append("…")
            pieces.append(char)
        previous = keep
    return "".join(pieces)


def trim_edges(
    text: str, start: int, end: int, match: tuple[int, int] | None = None,
) -> tuple[str, bool, bool]:
    """The slice without half links at its edges, and whether its left and right edge lost text."""
    left, left_links = _edge(text, start)
    right, right_links = _edge(text, end)
    middle_start = min(end, left.end) if left is not None else start
    middle_end = max(middle_start, right.start) if right is not None else end
    leading = _label(text, start, middle_start, left, left_links, match) if left is not None else ""
    trailing = _label(text, middle_end, end, right, right_links, match) if right is not None else ""
    return leading + text[middle_start:middle_end] + trailing, left is not None, right is not None
