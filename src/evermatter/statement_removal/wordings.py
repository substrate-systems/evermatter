"""The words to remove: what holds them, and what becomes of a text that no mark names.

``forget.letters`` compares, for the search and for the removal. A text holds a wording wherever its letters stand,
also inside a longer word. Taken out by themselves are whole words only: John Smith goes, John Smithson stays, and
the report says that his name still holds the letters. In a script that puts no spaces between words every match is
whole. The path of a page that goes loses the letters too. The words live in memory for one call.
"""

from __future__ import annotations

import gzip
import json
import re
import unicodedata
import zlib
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from .. import text_scripts
from ..forget import letters, passages, ties, unpack
from .marks import RemovalRefused

#: The fixed words that stand where something was removed.
REMOVED = "removed on request"

_GZIP = b"\x1f\x8b"
#: A file is read in parts of this size; each part begins with the end of the one before it.
_PART_BYTES = 4 * 1024 * 1024
_OVERLAP_BYTES = 64 * 1024
_NAME_BEFORE = ("/", "-", "_", "[[")
_NAME_AFTER = re.compile(r"[-_|]|\.\w|\]\]")


class Wordings:
    """The spellings that a removal takes out. Its ``repr`` says how many there are, never which."""

    __slots__ = ("_count", "_letters")

    def __init__(self, texts: Iterable[str]) -> None:
        kept = [text for text in texts if text.strip()]
        if not kept:
            raise RemovalRefused(
                "REMOVAL_WORDINGS_REQUIRED", "a removal needs the words that it takes out",
                "Pass the words again: they are not kept anywhere.",
            )
        self._count, self._letters = len(kept), letters.Wordings(kept)

    def __repr__(self) -> str:
        return f"<Wordings: {self._count}>"

    def __reduce__(self) -> Any:
        raise TypeError("wordings are held in memory only")

    def holds(self, value: Any) -> bool:
        """Whether the letters of a wording stand in any text, key or number of ``value``, packed ones included."""
        return any(map(self._in, _pieces(value)))

    def in_name(self, path: str) -> bool:
        return self._letters.in_name(path)

    def in_file(self, path: Path, *, whole: bool = False) -> bool | None:
        """Whether a file's name or content holds a wording; None for one that cannot be read whole.

        With ``whole`` only one that stands there as whole words counts, or that may do so in a file that is no text.
        """
        if self.stand_in_name(path.name) if whole else self.in_name(path.name):
            return True

        def held(piece: unpack.Piece) -> bool:
            return self._in(piece) and (not whole or piece.binary or bool(self._whole(piece.text, names=False)))

        try:
            with path.open("rb") as stream:
                packed = stream.read(len(_GZIP)) == _GZIP
            with gzip.open(path) if packed else path.open("rb") as stream:
                tail, complete = b"", True
                while part := stream.read(_PART_BYTES):
                    allowance = unpack.Allowance()
                    text = tail + part
                    if any(map(held, unpack.pieces(_whole_letters(text, later=bool(tail)), allowance))):
                        return True
                    complete = complete and not allowance.cut
                    tail = text[-_OVERLAP_BYTES:]
                return False if complete else None
        except FileNotFoundError:
            return False
        except (OSError, EOFError, zlib.error):
            return None

    def stand_in(self, value: Any) -> bool:
        """Whether a wording stands in ``value`` as whole words, so that ``replaced`` or ``redacted`` takes it out."""
        return any(self._whole(piece.text, names=False) for piece in _pieces(value) if self._in(piece))

    def stand_in_name(self, name: str, *, inside: bool = False) -> bool:
        """Whether ``without`` takes something out of a name; with ``inside`` also letters within a longer word."""
        return bool(self._whole(name, names=True, inside=inside))

    def replaced(self, text: str) -> str:
        """``text`` with the fixed words where a wording stands, and every other letter as it was."""
        return _put(text, self._whole(text, names=False), REMOVED) if self.holds(text) else text

    def without(self, name: str, *, inside: bool = False) -> str:
        """A name without its wordings and the separators that only they needed; it may be empty."""
        left = name
        while found := self._whole(left, names=True, inside=inside):
            left = _put(left, found, "")
        if left == name:
            return name
        return re.sub(r"-{2,}", "-", re.sub(r"\s{2,}", " ", left)).strip(" \t-_,;:.")

    def redacted(self, value: Any) -> Any:
        """``value`` with each text that a wording stands in replaced whole, and each such number by nothing."""
        if isinstance(value, dict):
            result: dict[Any, Any] = {}
            for key, item in value.items():
                kept = self.redacted(key) if isinstance(key, str) else key
                while kept != key and kept in result:
                    kept += "'"  # Two keys that both held a wording stay two entries.
                result[kept] = self.redacted(item)
            return result
        if isinstance(value, (list, set, frozenset)) or type(value) is tuple:
            return type(value)(self.redacted(item) for item in value)
        if not self.stand_in(value):
            return value
        if isinstance(value, (bytes, bytearray)):
            return REMOVED.encode()
        return REMOVED if isinstance(value, str) else None

    def _in(self, piece: unpack.Piece) -> bool:
        if passages.spans(piece, self._letters):
            return True
        if piece.binary or not self._letters.differ_in_names:
            return False
        links = ties.Links()
        links.add(piece.text)
        return self._letters.in_names(links.tails())

    def _whole(self, text: str, *, names: bool, inside: bool = False) -> list[tuple[int, int]]:
        """Where a wording stands in ``text`` with no letter of a longer word beside it, in order, none overlapping.

        With ``inside`` such a letter does not matter, and a letter that a match reaches in part goes whole.
        """
        parts: list[str] = []
        clusters: list[tuple[int, int]] = []
        for start, cluster in _clusters(text):
            parts.append(letters.fold(cluster))
            clusters += [(start, start + len(cluster))] * len(parts[-1])
        folded = "".join(parts)
        found = []
        for form in self._letters._forms:  # noqa: SLF001 - the one set of spellings that is compared
            at = 0
            while match := form.pattern.search(folded, at):
                start, end = match.span()
                whole = inside or not _inside_a_word(folded, start) and not _inside_a_word(folded, end)
                if whole and (names or not form.names_only or _names_a_file(folded, start, end)):
                    found.append((clusters[start][0], clusters[end - 1][1]))
                at = end if whole else start + 1
        merged: list[tuple[int, int]] = []
        for start, end in sorted(found):
            if merged and start < merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
        return merged


def _pieces(value: Any) -> Iterator[unpack.Piece]:
    if isinstance(value, str):
        yield from unpack.texts(value, unpack.Allowance())
    elif isinstance(value, (bytes, bytearray)):
        yield from unpack.pieces(bytes(value), unpack.Allowance())
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _pieces(key)
            yield from _pieces(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _pieces(item)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield unpack.Piece(json.dumps(value))


def _whole_letters(data: bytes, *, later: bool) -> bytes:
    """A part of a file without the letters that it cuts in two, which would make a text look like none."""
    start, end = 0, len(data)
    while later and start < min(3, end) and data[start] & 0xC0 == 0x80:
        start += 1
    for back in range(1, min(4, end)):
        if data[-back] >= 0xC0:
            end -= back if back < 2 + (data[-back] >= 0xE0) + (data[-back] >= 0xF0) else 0
            break
        if data[-back] < 0x80:
            break
    return data[start:end]


def _clusters(text: str) -> Iterator[tuple[int, str]]:
    """Each letter with the signs that are composed with it, and where it starts."""
    start = 0
    for end in range(1, len(text) + 1):
        if end == len(text) or not _joins(text[end]):
            yield start, text[start:end]
            start = end


def _joins(sign: str) -> bool:
    return not sign.isascii() and (unicodedata.category(sign)[0] == "M" or "\u1160" <= sign <= "\u11ff")


def _inside_a_word(text: str, at: int) -> bool:
    """Whether the letters on both sides of a place belong to one word. The underscore of a file name parts words.

    Beside a letter of a script without spaces no word can be told from the next one, so the place parts two words.
    """
    if not 0 < at < len(text):
        return False
    before, after = text[at - 1], text[at]
    if _joins(after):
        return True
    if text_scripts.is_scriptio_continua(before) or text_scripts.is_scriptio_continua(after):
        return False
    return after.isalnum() and (before.isalnum() or _joins(before))


def _names_a_file(text: str, start: int, end: int) -> bool:
    """A file name drops accents. In running text one such word is another word: Zoe is not Zoë."""
    return text[max(0, start - 2):start].endswith(_NAME_BEFORE) or _NAME_AFTER.match(text, end) is not None


def _put(text: str, spans: Iterable[tuple[int, int]], new: str) -> str:
    kept, at = [], 0
    for start, end in spans:
        kept += (text[at:start], new)
        at = end
    return "".join((*kept, text[at:]))
