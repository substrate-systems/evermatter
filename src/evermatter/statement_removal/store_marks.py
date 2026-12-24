"""The places of the record store that a mark can name, each by its ids, and a mark on one of them."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TypeVar

from .marks import RemovalRefused, changed_since

#: The names and positions that lead to one value; empty for the body of a row or the whole text of a held entry.
Path = tuple[str | int, ...]


@dataclass(frozen=True, slots=True)
class RowValue:
    """A value or, without a path, the body of one version of a row. ``newest`` is the row's version when it was read."""

    item: str
    version: int
    newest: int
    path: Path = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class PastValue:
    """A value that an event stated for an earlier time and that no version of the row holds."""

    item: str
    transition: str
    path: Path = field(repr=False)


@dataclass(frozen=True, slots=True)
class Reason:
    """The reason of an event, or the reason that the imported file history gave for it."""

    transition: str


@dataclass(frozen=True, slots=True)
class ReceiptText:
    transition: str
    path: Path = field(repr=False)


@dataclass(frozen=True, slots=True)
class Description:
    """One version of the collection's description. ``newest`` is the current version when it was read."""

    version: int
    newest: int


@dataclass(frozen=True, slots=True)
class LogText:
    """The text of a log file around its rows: ``text`` before them or ``suffix`` after them."""

    part: str


@dataclass(frozen=True, slots=True)
class HeldText:
    """A held entry: a value of its candidate, ``("why",)`` for its reason, or its stored text without a path."""

    held: str
    path: Path = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class Original:
    """The file that an imported row (``item``) or an imported log (``log``) came from."""

    kind: str
    identity: str


@dataclass(frozen=True, slots=True)
class KeptVersion:
    """A value of a row's version from before the import, which stays in a file of its own."""

    item: str
    version: str
    path: Path = field(repr=False)


@dataclass(frozen=True, slots=True)
class ArchivedFile:
    """A row file that the conversion ``transaction`` put into the archive."""

    transaction: int
    path: str = field(repr=False)


Place = (RowValue | PastValue | Reason | ReceiptText | Description | LogText | HeldText | Original | KeptVersion
         | ArchivedFile)


@dataclass(frozen=True, slots=True)
class StoreMark:
    """One stretch of text that goes from ``place``, with the text around it as it was read.

    A value that is no text is marked whole: ``stretch`` is the value as JSON writes it.
    """

    place: Place
    stretch: str = field(repr=False)
    before: str = field(default="", repr=False)
    after: str = field(default="", repr=False)


Marked = dict[Place, tuple[StoreMark, ...]]
_P = TypeVar("_P")


def by_place(marks: Iterable[StoreMark]) -> Marked:
    found: dict[Place, list[StoreMark]] = {}
    for mark in marks:
        if not mark.stretch:
            raise RemovalRefused("REMOVAL_MARK_EMPTY", "a mark names no text", "Mark the text that goes.")
        if isinstance(mark.place, (RowValue, Description)) and mark.place.version > mark.place.newest:
            raise changed_since()
        found.setdefault(mark.place, []).append(mark)
    return {place: tuple(own) for place, own in found.items()}


def of_kind(marked: Marked, kind: type[_P]) -> list[tuple[_P, tuple[StoreMark, ...]]]:
    return [(place, marks) for place, marks in marked.items() if isinstance(place, kind)]
