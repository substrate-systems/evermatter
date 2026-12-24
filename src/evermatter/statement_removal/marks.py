"""What a removal was asked to take out, and the refusals that never repeat it."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from ..cli_ops import OpError


@dataclass(frozen=True, slots=True)
class Cut:
    """One stretch of text that goes, from a page or, with ``version``, from a kept version of it.

    ``before`` and ``after`` are the text around it as it was read. The three together must stand
    exactly once in the text, so a page that changed since is refused and never guessed at.
    """

    page: str = field(repr=False)
    stretch: str = field(repr=False)
    before: str = field(default="", repr=False)
    after: str = field(default="", repr=False)
    version: str | None = None


@dataclass(frozen=True, slots=True)
class Whole:
    """A page that goes whole, with its history. ``content_hash`` binds the page as it was read.

    ``shown`` says that the person was shown all of it: see ``require_shown``.
    """

    page: str = field(repr=False)
    content_hash: str
    shown: bool


@dataclass(frozen=True, slots=True)
class Named:
    """A page that stays, whose title, file name or older paths hold a wording."""

    page: str = field(repr=False)


Mark = Cut | Whole | Named


class RemovalRefused(OpError):
    """A removal that changed nothing at the named place. It names no text and no path with words."""

    def __init__(self, code: str, message: str, remediation: str) -> None:
        super().__init__(code, message, remediation)


@dataclass(frozen=True, slots=True)
class PageMarks:
    """Every mark of one page, in the order that they were given."""

    page: str = field(repr=False)
    cuts: tuple[Cut, ...]
    whole: Whole | None

    def of(self, version: str | None) -> tuple[Cut, ...]:
        return tuple(cut for cut in self.cuts if cut.version == version)

    @property
    def versions(self) -> frozenset[str]:
        return frozenset(cut.version for cut in self.cuts if cut.version is not None)


def require_shown(whole: Mapping[str, bool]) -> None:
    """Refuse, before anything changes, to delete a thing whose words the person saw as a passage only.

    ``whole`` says of each thing whether it was shown in full. A recording counts as shown by its read-out text, and
    a saved original longer than one reply by its entries with the words, its name, its kind and its size.
    """
    if not all(whole.values()):
        raise RemovalRefused(
            "REMOVAL_NOT_SHOWN", "a thing that is marked to go whole was not shown in full",
            "Fetch the whole text first, show it to the person and mark it again.",
        )


def by_page(marks: Iterable[Mark]) -> tuple[PageMarks, ...]:
    grouped: dict[str, list[Mark]] = {}
    for mark in marks:
        if isinstance(mark, Cut) and not mark.stretch:
            raise RemovalRefused("REMOVAL_MARK_EMPTY", "a mark names no text", "Mark the text that goes.")
        grouped.setdefault(mark.page, []).append(mark)
    found = []
    for page, own in grouped.items():
        cuts = tuple(mark for mark in own if isinstance(mark, Cut))
        whole = next((mark for mark in own if isinstance(mark, Whole)), None)
        if whole is not None and cuts:
            raise RemovalRefused(
                "REMOVAL_MARK_CONFLICT", "one page is marked both to be cut and to go whole",
                "Mark the page one way.",
            )
        found.append(PageMarks(page, cuts, whole))
    require_shown({marked.page: marked.whole.shown for marked in found if marked.whole is not None})
    return tuple(found)


def spans(text: str, cuts: Sequence[Cut]) -> list[tuple[int, int]]:
    """Where each cut stands in ``text``, in order and without overlap."""
    found: list[tuple[int, int]] = []
    for cut in cuts:
        whole = cut.before + cut.stretch + cut.after
        at = text.find(whole)
        if at < 0:
            raise changed_since()
        if text.find(whole, at + 1) >= 0:
            raise RemovalRefused(
                "REMOVAL_MARK_AMBIGUOUS", "a mark fits more than one place in its page",
                "Give more of the text around the marked words.",
            )
        start = at + len(cut.before)
        found.append((start, start + len(cut.stretch)))
    found = sorted(set(found))
    for (_start, end), (following, _end) in zip(found, found[1:], strict=False):
        if following < end:
            raise RemovalRefused(
                "REMOVAL_MARK_CONFLICT", "two marks of one page overlap", "Mark each stretch once.",
            )
    return found


def changed_since() -> RemovalRefused:
    return RemovalRefused(
        "REMOVAL_PAGE_CHANGED", "a marked page or version changed since it was read",
        "Read the page again and mark it as it is now.",
    )


def path_key(path: str) -> str:
    """How progress names a place: a number of the path, which may itself hold a wording."""
    return hashlib.sha256(path.encode("utf-8")).hexdigest()
