"""Which pictures hold the words of a query, and where they stand among the other pictures.

A search restricted to pictures ranks by picture similarity, which cannot read. A picture whose own text holds
every word of the query as a whole word is an exact answer, so it leads. Every second place stays with the other
pictures: a common word that many pictures hold cannot push away the photo that shows what was asked for.

A picture's own text is what an extraction or a reader took from it. Its title, file name, folder, tags, caption
and notes are words about it and do not count.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypeVar

from . import bm25, media_readings, preserve

if TYPE_CHECKING:
    from .find_types import ParsedPage, RankingInputs

#: Pages that one search opens to tell a reading from a caption. The stored row holds both as body text.
MAX_READINGS_OPENED = 32

T = TypeVar("T")


@dataclass(frozen=True)
class QueryWords:
    """The words of a query as written: each spaced word, and each run of a script without spaces."""

    words: frozenset[str]
    runs: frozenset[str]

    @classmethod
    def of(cls, query: str) -> QueryWords:
        written = bm25.written_words(query, query=True)
        return cls(
            frozenset(word.forms[0] for word in written if not word.run),
            frozenset(word.forms[0] for word in written if word.run),
        )

    def held_by(self, text: str) -> bool:
        """Whether `text` holds every word whole and every run unbroken, in any order. No words are held by none."""
        asked = self.words | self.runs
        if not asked or (text.isascii() and any(word not in text.lower() for word in asked)):
            return False
        written = bm25.written_words(text)
        held = {form for word in written if not word.run for form in word.forms}
        runs = [word.forms[0] for word in written if word.run]
        return self.words <= held and all(any(asked in run for run in runs) for asked in self.runs)


def own_text(body_norm: str) -> str:
    """The extracted text in a page's searched body, without the marks that stand for text nobody read."""
    from . import extract

    # The searched body is stripped, and a boundary that ends the page is one only with its newline.
    text = preserve.extracted_text(f"{body_norm}\n", lowered=True)
    for mark in (extract.NO_TEXT_DETECTED, extract.UNREAD_SPEECH):
        text = text.replace(mark, " ")
    return text


@dataclass
class WordsOnPictures:
    """One search's answer to "does this picture hold the words?", read from the pages behind each result.

    `pages` names, for each result that a word lane found, the pages that lane matched: the picture's own page,
    or a frame or a further part of a video. A result leaves it when it is asked for, so an empty `pages` means
    that no later result can hold the words.
    """

    query: QueryWords
    pages: dict[str, set[str]]
    row_of: Callable[[str], RankingInputs | None]
    page_of: Callable[[str], ParsedPage | None]
    holders: set[str] = field(default_factory=set)
    _opened: int = 0

    def held(self, result: str) -> bool:
        # Path order, so that the bound on opened pages falls on the same pages in every engine.
        if any(self._on_page(page) for page in sorted(self.pages.pop(result, ()))):
            self.holders.add(result)
        return result in self.holders

    def _on_page(self, path: str) -> bool:
        row = self.row_of(path)
        if row is None:
            return False
        text = own_text(row.body_norm)
        if self.query.held_by(text):
            return True
        if self._opened >= MAX_READINGS_OPENED or not self.query.held_by(row.body_norm):
            return False
        self._opened += 1
        page = self.page_of(path)
        readings = media_readings.current_texts(page.body, page.frontmatter) if page is not None else []
        return bool(readings) and self.query.held_by("\n".join([text, *readings]))


def alternate(items: Iterable[T], leads: Callable[[T], bool], more: Callable[[], object]) -> Iterator[T]:
    """The items that lead and the others by turns, a leading one first, each kind in the order it came.

    When one kind runs out, the rest of the other follows. It reads only as far as the next place needs, and it
    stops looking for leading items once `more()` is false.
    """
    source = iter(items)
    waiting: dict[bool, deque[T]] = {True: deque(), False: deque()}

    def take(kind: bool) -> list[T]:
        while not waiting[kind]:
            if kind and not more():
                return []
            for item in source:
                waiting[leads(item)].append(item)
                break
            else:
                return []
        return [waiting[kind].popleft()]

    turn = True
    while True:
        if taken := take(turn):
            turn = not turn
        elif not (taken := take(not turn)):
            return
        yield from taken
