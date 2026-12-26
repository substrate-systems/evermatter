"""Which pictures hold the words of a query, and where they stand among the other pictures.

A search restricted to pictures ranks by picture similarity, which cannot read. A picture whose own text holds
every word of the query as a whole word answers it, so it leads. Every second turn goes to the next picture of the
order as it was: a common word that many pictures hold cannot push away the photo that shows what was asked for.

A picture's own text is what an extraction or a reader took from it. Its title, file name, folder, tags, caption
and notes are words about it and do not count.
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from itertools import chain, islice
from typing import TYPE_CHECKING, TypeVar

from . import (
    bm25,
    media_readings,
    preserve,
    published_admission,
    request_budget,
    semantic_segments,
    speaker_names,
)

if TYPE_CHECKING:
    from .find_types import ParsedPage, RankingInputs

#: Pages in which one search looks for the words, the best places in the word lanes first. A page behind that many
#: others shares few words with the query, and the bound keeps the cost of a search off the size of the library.
MAX_PAGES_CHECKED = 256
#: Pages of those that one search opens to tell a reading from a caption. The stored row holds both as body text.
MAX_READINGS_OPENED = 32
#: What a reply names as cut short when the call's deadline stopped the look for the words.
STAGE = "words_on_picture"

T = TypeVar("T")


def enabled() -> bool:
    """Whether a search restricted to pictures is led by the words on them, and ranks equal pictures by path.

    Off by default: the search then looks for no words, decides no release ahead of the ranking, and keeps its order.
    """
    return os.environ.get("EVERMATTER_SEARCH_PICTURE_WORDS", "off").strip().casefold() == "on"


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


def _spoken(line: str) -> str:
    """A transcript's line without its time and its speaker's label."""
    if label := speaker_names.label_span(line):
        return line[label[1]:]
    timed = semantic_segments.parse_timed_lines(line)
    return timed[0].text if timed else line


def own_text(body_norm: str, *, transcript: bool = False) -> str:
    """The extracted text in a page's searched body, without the marks that stand for text nobody read.

    A `transcript` also loses the times and the speakers' labels that its lines begin with: nobody said them.
    """
    from . import extract

    # The searched body is stripped, and a boundary that ends the page is one only with its newline.
    text = preserve.extracted_text(f"{body_norm}\n", lowered=True)
    for mark in (extract.NO_TEXT_DETECTED, extract.UNREAD_SPEECH):
        text = text.replace(mark, " ")
    return "\n".join(map(_spoken, text.split("\n"))) if transcript and "[" in text else text


def pages_to_check(
    rankings: Sequence[Sequence[str]], members: Mapping[str, set[str]], released: Callable[[str], bool] | None = None
) -> list[tuple[str, str]]:
    """The first `MAX_PAGES_CHECKED` pages that the word lanes matched, each behind the result it stands for.

    A result's own page, or a frame or a further part of a video, are its `members`. Results come by their better
    place in the lanes and then by path, and the pages of one result by path, so every engine checks the same pages.

    A page that `released` refuses, or whose result it refuses, is left out before the bound: the caller must not
    learn from the order what such a page holds.
    """
    place: dict[str, int] = {}
    for ranking in rankings:
        for at, result in enumerate(ranking):
            place[result] = min(at, place.get(result, at))
    pages = ((result, page) for result in sorted(place, key=lambda r: (place[r], r)) for page in sorted(members[result]))
    if released is None:
        return list(islice(pages, MAX_PAGES_CHECKED))
    # A store then decides the pages together.
    published_admission.announce(chain.from_iterable(islice(((r, p) for r in place for p in members[r]), MAX_PAGES_CHECKED)))
    checked: list[tuple[str, str]] = []
    for result, page in pages:
        if len(checked) == MAX_PAGES_CHECKED or request_budget.cut_at_deadline(STAGE):
            break
        if released(result) and (page == result or released(page)):
            checked.append((result, page))
    return checked


def holders(
    query: str,
    pages: Iterable[tuple[str, str]],
    row_of: Callable[[str], RankingInputs | None],
    page_of: Callable[[str], ParsedPage | None],
) -> set[str]:
    """The results that hold every word of `query`, each on one of its `pages_to_check`.

    At the call's deadline the look stops, and the results that it did not reach count as others.
    """
    asked = QueryWords.of(query)
    found: set[str] = set()
    opened = 0
    for result, path in pages:
        if request_budget.cut_at_deadline(STAGE):
            break
        row = row_of(path)
        if result in found or row is None or not asked.stems <= row.stem_set:
            continue
        # A further part of a long transcript is a page of its own, and names no kind of file.
        text = own_text(row.body_norm, transcript=row.media_type == "video" or row.part_of is not None)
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


def by_turns(
    items: Iterable[T],
    leads: Callable[[T], bool],
    leading: int,
    released: Callable[[T], bool] | None = None,
    added: Callable[[T], bool] = lambda _item: False,
) -> Iterator[T]:
    """The next item that leads, then the next item of the list whatever its kind, and so on by turns.

    So an item that leads never comes later than in the list, and an item at place `r` never later than `2r`.
    `leading` says how many items lead at most: past the last of them, the list goes on as it was, read as needed.

    An item that `released` refuses is not shown to the caller, so it takes no turn: it passes before the item that
    does. The rest then stands as if the list had never held it, and no gap tells the caller what it holds.

    An item that leads and that `added` names is in the list only because it leads. The list without these is the
    one that the second turn reads and whose places `r` counts, so an added item waits there for a first turn.
    """
    source = iter(items)
    passed: deque[T] = deque()
    waiting: deque[T] = deque()
    end = object()
    while leading > 0:
        if waiting:
            leading -= 1
            yield waiting.popleft()
        else:
            for item in source:
                if leads(item):
                    leading -= 1
                    yield item
                    break
                passed.append(item)
            else:
                break
        taken = False
        while not taken:
            item = passed.popleft() if passed else next(source, end)
            if item is end:
                yield from waiting
                return
            if added(item):
                waiting.append(item)
                continue
            leading -= leads(item)
            taken = released is None or released(item)
            yield item
    yield from passed
    yield from source
