"""How a wikilink stands in a page's header: read through its value's YAML quoting, and written so that it reads back.

A link's bytes are its text in the body. In the header they are YAML first: `'[[Anna''s page]]'` names
`Anna's page`. The reader and every writer of a header link go through `LinkQuoting`, so the index, a rewrite and
the pointer-write proof agree on what one link says.
"""

from __future__ import annotations

import bisect
import json
from collections.abc import Sequence
from dataclasses import dataclass

import yaml


def quoted_text(style: str, text: str) -> str | None:
    """What `text`, written inside a YAML scalar quoted with `style`, reads back as; None when it does not read.

    A plain or block scalar reads as written. A link's text in a quoted value can hold an escape, such as
    `''` for an apostrophe, so it is read before it is resolved.
    """
    if style not in ("'", '"'):
        return text
    try:
        value = yaml.safe_load(f"{style}{text}{style}")
    except yaml.YAMLError:
        return None
    return value if isinstance(value, str) else None


def escaped(style: str, text: str) -> str:
    """`text` as it must stand inside a YAML scalar of `style` to read back as itself."""
    if style == "'":
        return text.replace("'", "''")
    if style == '"':
        return json.dumps(text, ensure_ascii=False)[1:-1]
    return text


def _single_quoted(text: str) -> str:
    return "'" + escaped("'", text) + "'"


def written_forms(name: str) -> tuple[str, ...]:
    """`name` and its other spellings inside a quoted header value."""
    return tuple(dict.fromkeys((name, escaped("'", name), escaped('"', name))))


@dataclass(frozen=True, slots=True)
class Value:
    """A header value that holds a link: its span in the page, its quoting and what it reads as."""

    start: int
    end: int
    #: `'` or `"`; "" for a plain value; `[` for an unquoted `[[link]]`, which YAML reads as a nested list.
    style: str
    text: str


class LinkQuoting:
    """The quoting of each link in `text`. A page without a header that YAML reads has none."""

    def __init__(self, text: str) -> None:
        from .vault import _FM_PATTERN

        self._text = text
        header = _FM_PATTERN.match(text)
        self._span = (0, 0) if header is None else header.span(1)
        self._values: list[Value] | None = None

    def value_at(self, at: int) -> Value | None:
        """The header value whose quoting a link at `at` stands in; None in the body, a comment or a block value."""
        start, end = self._span
        if not start <= at < end:
            return None
        if self._values is None:
            self._values = self._scan()
        index = bisect.bisect_right(self._values, at, key=lambda value: value.start) - 1
        found = self._values[index] if index >= 0 else None
        return found if found is not None and at < found.end else None

    def _scan(self) -> list[Value]:
        base, stop = self._span
        try:
            tokens = list(yaml.scan(self._text[base:stop]))
        except yaml.YAMLError:
            return []
        found: list[Value] = []
        opened: list[int] = []
        for token in tokens:
            start, end = base + token.start_mark.index, base + token.end_mark.index
            if isinstance(token, yaml.ScalarToken):
                if token.style not in ("|", ">") and "[[" in self._text[start:end]:
                    found.append(Value(start, end, token.style or "", token.value))
            elif isinstance(token, yaml.FlowSequenceStartToken):
                opened.append(start)
            elif isinstance(token, yaml.FlowSequenceEndToken) and opened:
                at = opened.pop()
                # The inner list of `[[link]]` closes first, so its brackets touch the outer ones.
                if self._text[at : at + 2] == "[[" and self._text[end - 2 : end] == "]]" and "\n" not in self._text[at:end]:
                    found.append(Value(at, end, "[", self._text[at:end]))
        return sorted(found, key=lambda value: value.start)

    def read(self, at: int, raw: str) -> str:
        """What `raw`, part of a link at `at`, reads as."""
        if "''" not in raw and "\\" not in raw:
            return raw
        value = self.value_at(at)
        meant = None if value is None else quoted_text(value.style, raw)
        return raw if meant is None else meant

    def splice(self, edits: Sequence[tuple[int, int, str]]) -> str:
        """The page with the text of each `(start, end)`, part of a link, replaced so that it reads as given.

        An unquoted value that would no longer read as its own text becomes a single-quoted one.
        """
        unquoted: dict[Value, list[tuple[int, int, str]]] = {}
        changes: list[tuple[int, int, str]] = []
        for start, end, new in edits:
            value = self.value_at(start)
            if value is None:
                changes.append((start, end, new))
            elif value.style in ("'", '"'):
                changes.append((start, end, escaped(value.style, new)))
            else:
                unquoted.setdefault(value, []).append((start, end, new))
        for value, inside in unquoted.items():
            written = _replaced(self._text, value.start, value.end, inside)
            if _reads_unquoted(value.style, written):
                changes.extend(inside)
            else:
                changes.append((value.start, value.end, _single_quoted(written)))
        return _replaced(self._text, 0, len(self._text), sorted(changes))


def _replaced(text: str, start: int, end: int, edits: Sequence[tuple[int, int, str]]) -> str:
    pieces: list[str] = []
    for low, high, new in edits:
        pieces += (text[start:low], new)
        start = high
    pieces.append(text[start:end])
    return "".join(pieces)


def _reads_unquoted(style: str, written: str) -> bool:
    """Whether an unquoted value reads as the same text that it would read as in quotes."""
    try:
        read = yaml.safe_load(f"k: {written}")["k"]
        meant = yaml.safe_load(f"k: {_single_quoted(written)}")["k"]
    except (yaml.YAMLError, ValueError, TypeError, KeyError):
        return False
    return read == ([[meant[2:-2].strip()]] if style == "[" else meant)
