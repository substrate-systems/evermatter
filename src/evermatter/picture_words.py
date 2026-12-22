"""Which pictures hold the words of a query, and where they stand among the other pictures.

A search restricted to pictures ranks by picture similarity, which cannot read. A picture whose own text holds
every word of the query as a whole word answers it, so it leads. Every second place stays with the other pictures:
a common word that many pictures hold cannot push away the photo that shows what was asked for.

A picture's own text is what an extraction or a reader took from it. Its title, file name, folder, tags, caption
and notes are words about it and do not count.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from itertools import islice
from typing import TYPE_CHECKING, TypeVar

from . import bm25, media_readings, preserve

if TYPE_CHECKING:
    from .find_types import ParsedPage, RankingInputs

#: Pages in which one search looks for the words, the best places in the word lanes first. A page behind that many
#: others shares few words with the query, and the bound keeps the cost of a search off the size of the library.
MAX_PAGES_CHECKED = 256
#: Pages of those that one search opens to tell a reading from a caption. The stored row holds both as body text.
MAX_READINGS_OPENED = 32

T = TypeVar("T")


@dataclass(frozen=True)
class QueryWords:
    """The words of a query as written: each spaced word, and each run of a script without spaces."""

    words: frozenset[str]
    runs: frozenset[str]

    @cached_property
    def stems(self) -> frozenset[str]:
        """The stems of the spaced words. A page whose text holds the words has all of them among its own."""
        return frozenset(map(bm25.stem_word, self.words))

    @classmethod
    def of(cls, query: str) -> QueryWords:
        written = list(bm25.written_words(query, query=True))
        return cls(
            frozenset(word.forms[0] for word in written if not word.run),
            frozenset(word.forms[0] for word in written if word.run),
        )

    def held_by(self, text: str, *, spaced: bool = False) -> bool:
        """Whether `text` holds every word whole and every run unbroken, in any order. No words are held by none.

        `spaced` also takes a run with spaces in it: the searched body has a space where a reading breaks its line.
        """
        words, runs = set(self.words), set(self.runs)
        # A recording's transcript is long, so the reading ends with the last word that is asked for.
        for written in bm25.written_words(bm25.unwrapped(text, spaced=spaced)) if words or runs else ():
            if written.run:
                runs = {run for run in runs if run not in written.forms[0]}
            else:
                words.difference_update(written.forms)
            if not words and not runs:
                return True
        return False


def own_text(body_norm: str) -> str:
    """The extracted text in a page's searched body, without the marks that stand for text nobody read."""
    from . import extract

    # The searched body is stripped, and a boundary that ends the page is one only with its newline.
    text = preserve.extracted_text(f"{body_norm}\n", lowered=True)
    for mark in (extract.NO_TEXT_DETECTED, extract.UNREAD_SPEECH):
        text = text.replace(mark, " ")
    return text


def pages_to_check(rankings: Sequence[Sequence[str]], members: Mapping[str, set[str]]) -> list[tuple[str, str]]:
    """The first `MAX_PAGES_CHECKED` pages that the word lanes matched, each behind the result it stands for.

    A result's own page, or a frame or a further part of a video, are its `members`. Results come by their better
    place in the lanes and then by path, and the pages of one result by path, so every engine checks the same pages.
    """
    place: dict[str, int] = {}
    for ranking in rankings:
        for at, result in enumerate(ranking):
            place[result] = min(at, place.get(result, at))
    pages = ((result, page) for result in sorted(place, key=lambda r: (place[r], r)) for page in sorted(members[result]))
    return list(islice(pages, MAX_PAGES_CHECKED))


def holders(
    query: str,
    pages: Iterable[tuple[str, str]],
    row_of: Callable[[str], RankingInputs | None],
    page_of: Callable[[str], ParsedPage | None],
) -> set[str]:
    """The results that hold every word of `query`, each on one of its `pages_to_check`."""
    asked = QueryWords.of(query)
    found: set[str] = set()
    opened = 0
    for result, path in pages:
        row = row_of(path)
        if result in found or row is None or not asked.stems <= row.stem_set:
            continue
        text = own_text(row.body_norm)
        if asked.held_by(text):
            found.add(result)
        # The searched body holds the readings beside the words about the picture, so it can rule out the file.
        elif opened < MAX_READINGS_OPENED and asked.held_by(row.body_norm, spaced=True):
            opened += 1
            page = page_of(path)
            readings = media_readings.sure_texts(page.body, page.frontmatter) if page is not None else []
            # Two line breaks keep a run from joining across two texts.
            if readings and asked.held_by("\n\n".join([text, *readings])):
                found.add(result)
    return found


def by_turns(items: Iterable[T], leads: Callable[[T], bool], leading: int) -> Iterator[T]:
    """The items that lead and the others by turns, a leading one first, each kind in the order it came.

    When one kind runs out, the rest of the other follows. `leading` says how many items lead at most: past the last
    of them, it reads only as far as the next place needs.
    """
    source = iter(items)
    waiting: dict[bool, deque[T]] = {True: deque(), False: deque()}

    def take(kind: bool) -> list[T]:
        nonlocal leading
        while not waiting[kind]:
            if kind and leading <= 0:
                return []
            for item in source:
                first = leads(item)
                leading -= first
                waiting[first].append(item)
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
