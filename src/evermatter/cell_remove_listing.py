"""The entries of the pages that the product writes to list pages and events, and whose each entry is.

The listing pages are each generated index page, the log and the archives of the log. An entry of the log is its
heading with the text below it, and an entry of an index page is one line. An entry about the item is part of the item
and goes with it. An entry about another page is a place of its own.

A path can have had more than one page. When another page took the old path of a moved item, the log names both under
one heading. Each log entry that says that a page left the path gives the end of one page's time there, so an entry
belongs to the page that left next. When the log does not say who that was, the entry is unsure, and the owner decides.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum

from . import indexes, trash_metadata, unicode_forms
from .cell_remove_set import Index, link_key, plain
from .kbdir import managed_join

#: Where a rotation puts the older entries of the log (`vault._operation_log_paths`).
_ARCHIVES, _ARCHIVE_NAME = "_archive/logs/", re.compile(r"log-[^/]+\.md")
_LOG = "log"
#: The start of an entry as the writer and the rotation of the log know it (`vault.prepend_log_entry`).
_ENTRY = re.compile(r"^## \[", re.MULTILINE)
#: What an entry of an index page names: its first page link or its first path in code.
_SUBJECT = re.compile(r"\[\[([^\[\]]+)\]\]|`([^`]+)`")
#: The path that a move or a deletion gives a page, as the log writes it behind the arrow.
_DESTINATION = re.compile(r"""\s*(?:'([^'\n]+)'|"([^"\n]+)")""")


class Owner(StrEnum):
    """Whose an entry is."""

    ITEM = "item"
    OTHER = "other"
    UNSURE = "unsure"


@dataclass(frozen=True, slots=True)
class Entry:
    """One entry of a listing page. `text` is exactly what the page holds between `start` and `end`."""

    file: str
    start: int
    end: int
    text: str
    #: The day of a log entry, and the page that the entry is about, as it is written.
    date: str | None = None
    subject: str | None = None

    @property
    def title(self) -> str:
        return self.text.partition("\n")[0].strip()


def is_log(index: Index, path: str) -> bool:
    """Whether a page is the log or one of its archives."""
    below = path.removeprefix(managed_join(_ARCHIVES))
    return (below != path and _ARCHIVE_NAME.fullmatch(below) is not None
            or indexes.generated_listing_kind(index.cell.root, path) == _LOG)


def is_listing(index: Index, path: str) -> bool:
    return is_log(index, path) or indexes.generated_listing_kind(index.cell.root, path) is not None


def entries_of(index: Index, path: str, text: str) -> list[Entry]:
    """The entries of one listing page, in its order. Text above the first entry of a log counts by lines."""
    if not is_log(index, path):
        return list(_lines(path, text, 0, len(text)))
    starts = [match.start() for match in _ENTRY.finditer(text)]
    found = list(_lines(path, text, 0, starts[0] if starts else len(text)))
    for start, end in zip(starts, [*starts[1:], len(text)], strict=True):
        heading = text[start:end].partition("\n")[0].strip()
        date, closed, rest = heading.removeprefix("## [").partition("] ")
        _operation, bar, subject = rest.partition(" | ")
        found.append(Entry(path, start, end, text[start:end], date if closed else None,
                           subject.strip() if closed and bar else None))
    return found


def _lines(path: str, text: str, start: int, end: int) -> Iterator[Entry]:
    for line in text[start:end].splitlines(keepends=True):
        if line.strip():
            named = _SUBJECT.search(line) if line.lstrip().startswith(("- ", "* ", "+ ")) else None
            yield Entry(path, start, start + len(line), line, None, (named[1] or named[2]) if named else None)
        start += len(line)


def without(text: str, entries: Iterable[Entry]) -> str:
    """The page's text without these entries, and with every other character as it was."""
    for entry in sorted(entries, key=lambda entry: entry.start, reverse=True):
        text = text[:entry.start] + text[entry.end:]
    return text


@dataclass(frozen=True, slots=True)
class _Left:
    """A log entry that says that the page at a path left it, and the one page that this can have been."""

    at: int
    page: str | None


class Subjects:
    """Tells the entries of the item from the entries of other pages. `pages` are the vault paths of the set."""

    def __init__(self, index: Index, pages: Collection[str], earlier: Collection[str]) -> None:
        self._index, self._pages = index, pages
        #: Each path that the item has or had, by the name that an entry gives it.
        self._paths: dict[str, set[str]] = {}
        for path in (*pages, *earlier):
            self._paths.setdefault(link_key(path), set()).add(plain(path))
            stem, dot, _ending = link_key(path).rpartition(".")
            if dot and not path.endswith(".md") and "/" in stem:
                # Some writers leave out the ending of a file.
                self._paths.setdefault(stem, set()).add(plain(path))
        self._order: dict[tuple[str, int], int] = {}
        #: The log from its oldest entry on. Only an entry that names a path of the item keeps its text here.
        self._history: list[str] = []
        self._left: dict[str, list[_Left]] = {}
        names = [repr(path) for paths in self._paths.values() for path in paths]
        read: list[tuple[bool, str, str, str, list[tuple[int, str]]]] = []
        for path in sorted(path for path in index.pages if is_log(index, path)):
            text = index.cell.body(path).decode("utf-8", "replace")
            # Each file has its newest entry first.
            dated = [entry for entry in reversed(entries_of(index, path, text)) if entry.date is not None]
            if dated:
                texts = [unicode_forms.normalize("NFC", entry.text) for entry in dated]
                live = indexes.generated_listing_kind(index.cell.root, path) == _LOG
                read.append((live, str(dated[0].date)[:10], str(dated[-1].date)[:10], path, [
                    (entry.start, text if any(name in text for name in names) else "")
                    for entry, text in zip(dated, texts, strict=True)
                ]))
        # An archive's name says nothing of its age. Its days do, because a rotation moves one unbroken stretch of the
        # log. Two archives of one and the same day have no order. The live log is newer than each archive.
        read.sort(key=lambda log: log[:4])
        spans = [log[:3] for log in read]
        self._ordered = len(set(spans)) == len(spans)
        for _live, _first, _last, path, entries in read:
            for start, text in entries:
                self._order[path, start] = len(self._history)
                self._history.append(text)

    def owner(self, entry: Entry) -> Owner:
        """Whose this entry is."""
        if entry.subject is None:
            return Owner.OTHER
        key = link_key(entry.subject.split("|", 1)[0].split("#", 1)[0])
        claimants = self._index.claimants(key)
        ours = [path for path in claimants if path in self._pages]
        paths = self._paths.get(key, set())
        if not paths and not ours:
            return Owner.OTHER
        if not paths:
            # A short name that the item answers to, alone or with other pages.
            return Owner.ITEM if len(ours) == len(claimants) else Owner.UNSURE
        at = self._order.get((entry.file, entry.start)) if self._ordered else None
        owners = {self._owner_at(path, at, claimants) for path in paths}
        return owners.pop() if len(owners) == 1 else Owner.UNSURE

    def _owner_at(self, path: str, at: int | None, claimants: list[str]) -> Owner:
        """Whose the page at `path` was when the log got its entry number `at`. None is an entry without an order."""
        departures = self._departures(path)
        alone = all(page in self._pages for page in claimants)
        if alone and all(left.page is not None for left in departures):
            return Owner.ITEM
        # A page that was here and whose way out is not in the log could have been here at any time.
        known = {left.page for left in departures}
        if at is None or any(page not in known and path not in self._now_at(page) for page in claimants
                             if path in self._was_at(page)):
            return Owner.UNSURE
        for left in departures:
            if left.at >= at:
                return Owner.UNSURE if left.page is None else Owner.ITEM if left.page in self._pages else Owner.OTHER
        # Nobody left since, so the page that is there now was there then.
        now = {page in self._pages for page in claimants if path in self._now_at(page)}
        return Owner.UNSURE if len(now) != 1 else Owner.ITEM if now.pop() else Owner.OTHER

    def _departures(self, path: str) -> list[_Left]:
        if path not in self._left:
            found = []
            leaving, arriving = f"{path!r} → ", f" → {path!r}"
            for at, body in enumerate(self._history):
                _before, leaves, after = body.partition(leaving)
                target = _DESTINATION.match(after) if leaves else None
                if target is None:
                    continue
                destination = target[1] or target[2]
                restored = f"{destination!r}{arriving}"
                if trash_metadata.is_inside_trash(destination) and any(restored in later for later in self._history[at:]):
                    continue  # It came back from the Trash to the same path, so its time there went on.
                pages = [page for page in self._index.claimants(link_key(path)) if plain(destination) in self._was_at(page)]
                # A page and its deleted copies are one owner.
                found.append(_Left(at, pages[0] if len({page in self._pages for page in pages}) == 1 else None))
            self._left[path] = found
        return self._left[path]

    def _now_at(self, page: str) -> set[str]:
        """The paths of a page and of its original now."""
        facts = self._index.pages[page]
        return {plain(facts.path)} | ({plain(facts.original)} if facts.original and not facts.trashed else set())

    def _was_at(self, page: str) -> set[str]:
        """Every path that a page and its original have or had."""
        facts = self._index.pages[page]
        before = {plain(each) for each in (*facts.earlier, self._index.origin(page) or "", facts.original or "") if each}
        return self._now_at(page) | before
