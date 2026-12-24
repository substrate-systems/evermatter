"""Which texts a link joins to a found place: ids, `[[links]]` and written paths, in both directions.

A search can take several calls, and a path can be made of the words that are to be forgotten. So a text
is remembered by digests of its names and links, and what the lists need is read again when it is shown.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from hashlib import blake2b
from typing import TYPE_CHECKING
from urllib.parse import unquote

from .letters import fold
from .unpack import ROUNDS

if TYPE_CHECKING:
    from .folders import Address

UUID_RE = re.compile(r"(?<![0-9a-fA-F-])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![0-9a-fA-F-])")
WIKILINK_RE = re.compile(r"\[\[([^\[\]\n|#]{1,400})")
_FILE_ENDING_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{1,6}(?![A-Za-z0-9])")
#: Signs that no path holds, so a written path starts after the last of them.
NOT_IN_PATH_RE = re.compile(r"[\n\t\"'`\[\]()|<>{}]")
_MAX_PATH_CHARS = 400
#: An entry of the activity log names its page after the bar, without a file ending.
LOG_HEADING_RE = re.compile(r"^## \[[^\]\n]*+\] [^|\n]*+\|([^\n]++)", re.MULTILINE)
_NOTE_SUFFIX = ".md"
#: A file name inside a sentence can start at any of its last words.
_MAX_NAME_WORDS = 16
#: Folders of a path that are compared, counted from its end.
_MAX_FOLDERS = 16
#: Links of one text. A text with more is counted as not checked.
MAX_LINKS = 100_000


def mark(text: str) -> int:
    """A number that stands for a text and does not give it back."""
    return int.from_bytes(blake2b(text.encode("utf-8", "surrogatepass"), digest_size=8).digest(), "big")


@dataclass(slots=True)
class Links:
    ids: set[str] = field(default_factory=set)
    #: Names and paths of files, folded and without the ending of a note.
    names: set[str] = field(default_factory=set)
    #: There were more links than are kept.
    cut: bool = False

    def add(self, text: str, look: Callable[[], object] = bool) -> None:
        found = [(UUID_RE, lambda match: self.ids.add(match[0].lower()))]
        if "[[" in text:
            found.append((WIKILINK_RE, lambda match: self.names.add(plain_name(match[1]))))
        if "## [" in text:
            found.append((LOG_HEADING_RE, lambda match: self.names.add(plain_name(match[1]))))
        if "." in text:
            found.append((_FILE_ENDING_RE, lambda match: self.names.update(_written_names(text, match))))
        for pattern, keep in found:
            for number, match in enumerate(pattern.finditer(text)):
                if not number % ROUNDS:
                    look()
                if len(self.ids) + len(self.names) >= MAX_LINKS:
                    self.cut = True
                    return
                keep(match)


def plain_name(path: str) -> str:
    return fold(path.strip().replace("\\", "/")).removesuffix(_NOTE_SUFFIX)


def _written(text: str, ending: re.Match[str]) -> str:
    """What stands before a file ending and can belong to its path; empty when nothing there is written as a path."""
    before = text[max(0, ending.start() - _MAX_PATH_CHARS) : ending.start()]
    if ending[0].lower() != _NOTE_SUFFIX and "/" not in before and "%" not in before:
        return ""
    return NOT_IN_PATH_RE.split(before)[-1] + ending[0]


def _written_names(text: str, ending: re.Match[str]) -> Iterator[str]:
    written = _written(text, ending)
    if "%" in written:
        written = unquote(written)
    if "/" in written:
        yield plain_name(written)
    elif ending[0].lower() == _NOTE_SUFFIX:
        words = written.split()
        for start in range(max(0, len(words) - _MAX_NAME_WORDS), len(words)):
            yield plain_name(" ".join(words[start:]))


def linked_names(text: str) -> Iterator[tuple[int, int]]:
    """Where in a text the names of files stand that it links to or writes out."""
    for pattern in (WIKILINK_RE, LOG_HEADING_RE):
        for match in pattern.finditer(text):
            yield match.start(1) + match[1].rfind("/") + 1, match.end(1)
    for ending in _FILE_ENDING_RE.finditer(text):
        written = _written(text, ending)
        if "/" in written or ending[0].lower() == _NOTE_SUFFIX:
            tail = written[written.rfind("/") + 1 :]
            words = tail.split(maxsplit=max(0, len(tail.split()) - _MAX_NAME_WORDS)) if "/" not in written else [tail]
            yield ending.end() - len(words[-1] if words else tail), ending.end()


#: A name as digests: of the whole path first, then of each shorter end of it, its file name last.
Name = tuple[int, ...]


def ends(name: str) -> Name:
    parts = name.split("/")
    kept = [mark("/".join(parts[start:])) for start in range(max(1, len(parts) - _MAX_FOLDERS), len(parts))]
    return (mark(name), *kept)


@dataclass(slots=True)
class Text:
    """One text of the search: a file, a part of a long one, or one row of a database."""

    at: Address
    kind: str
    ids: frozenset[int] = frozenset()
    names: tuple[Name, ...] = ()
    link_ids: frozenset[int] = frozenset()
    links: tuple[Name, ...] = ()
    #: Rows of one database that share it are one entry with its versions.
    family: int | None = None
    #: Many entries in one file, of which only those that name a found place are read.
    lines: bool = False
    #: A page, which the assistant reads with its own tool.
    page: bool = False
    #: Why its text is not shown; empty when it is.
    hidden: str = ""
    found: bool = False
    #: A row that joins others and has no text of its own to read.
    silent: bool = False
    #: The paragraphs of a found text as digests: all of a page, which is shown whole, else those beside the shown passage.
    beside: tuple[int, ...] = ()


#: How a text is tied, in the order in which the list gives them.
NAMED = "you named it"
LINKS_HERE = "it names a found place"
SAME_ENTRY = "it is another part or version of a found entry"
LINKED = "a found place names it"
BESIDE = "it is the rest of a found place, which no shown page says"
_ORDER = {why: number for number, why in enumerate((NAMED, BESIDE, LINKS_HERE, SAME_ENTRY, LINKED))}


@dataclass(slots=True)
class ToRead:
    """One text that the assistant reads itself."""

    text: Text
    why: str
    #: The paragraphs to show; None for all of them.
    only: tuple[int, ...] | None = None


@dataclass(slots=True)
class Names:
    """The names of many texts, asked whether a link means one of them."""

    ids: set[int] = field(default_factory=set)
    whole: set[int] = field(default_factory=set)
    ends: set[int] = field(default_factory=set)
    files: set[int] = field(default_factory=set)

    def add(self, names: Sequence[Name], ids: frozenset[int] = frozenset()) -> None:
        self.ids |= ids
        for name in names:
            self.whole.add(name[0])
            self.ends.update(name)
            self.files.add(name[-1])

    def same_path(self, name: Name) -> bool:
        """Whether one of the two paths ends with the other."""
        return name[0] in self.ends or not self.whole.isdisjoint(name)


@dataclass(slots=True)
class Ties:
    """The ties of all texts of a search. It goes through them four times and can stop after any text."""

    texts: list[Text] = field(default_factory=list)
    #: Paragraphs that a shown page says, and later each one that an entry of the list says.
    said: set[int] = field(default_factory=set)
    items: list[ToRead] = field(default_factory=list)
    done: bool = False
    #: The numbers of the caller's known pages that were met.
    met: set[int] = field(default_factory=set)
    _all: Names = field(default_factory=Names)
    _sources: Names = field(default_factory=Names)
    _targets: Names = field(default_factory=Names)
    #: File names that a found place links to where no text has that path, as when a file was moved.
    _moved: set[int] = field(default_factory=set)
    _named: set[int] = field(default_factory=set)
    _here: set[int] = field(default_factory=set)
    _families: set[int] = field(default_factory=set)
    _round: int = 0
    _next: int = 0

    def add(self, text: Text) -> None:
        self.texts.append(text)

    def drop(self, file: tuple[int, ...], start: int = 0) -> None:
        """Forget the texts of a file from number `start` on, because it is read again."""
        self.texts[start:] = [text for text in self.texts[start:] if text.at.file != file]

    def go(self, look: Callable[[], object], known: Sequence[str], entries: Callable[[Text], bool]) -> None:
        """Tie the texts, on from where an earlier call stopped. `entries` says whether a log has an entry to read."""
        asked = [(number, {mark(match.lower()) for match in UUID_RE.findall(page)}, ends(plain_name(page)))
                 for number, page in enumerate(known, 1)]
        steps = (self._learn, lambda number, text: self._source(number, text, asked),
                 lambda number, text: self._names_a_source(number, text, entries), self._list)
        while self._round < len(steps):
            while self._next < len(self.texts):
                steps[self._round](self._next, self.texts[self._next])
                self._next += 1
                look()
            self._round, self._next = self._round + 1, 0
        if not self.done:
            # Logs come last: each read of a page adds a line to one, and a new last text moves no other.
            self.items.sort(key=lambda item: (item.text.lines, _ORDER[item.why], not item.text.page))
            self._let_go()
            self.done = True

    def _let_go(self) -> None:
        """Keep of all texts only what tells later whether the line of a log names a found place."""
        kept = Names()
        for text in self.texts:
            kept.add([name for name in text.names if name[-1] in self._sources.files])
        self._all, self._targets, self.texts = kept, Names(), []
        for numbers in (self.said, self._moved, self._named, self._here, self._families):
            numbers.clear()

    def _learn(self, _number: int, text: Text) -> None:
        self._all.add(text.names)
        if text.page:
            self.said.update(text.beside)

    def _source(self, number: int, text: Text, asked: list[tuple[int, set[int], Name]]) -> None:
        own = Names()
        if asked:
            own.add(text.names)
        for page, ids, name in asked:
            if not text.ids.isdisjoint(ids) or (not ids and own.same_path(name)):
                self.met.add(page)
                self._named.add(number)
        # A log speaks of many pages, so the lines that hold a wording make no other text of it a found one.
        if not (text.found and not text.lines) and number not in self._named:
            return
        self._sources.add(text.names, text.ids)
        if text.family is not None:
            self._families.add(text.family)
        # A list of everything names pages that have nothing to do with the statement.
        if not text.lines:
            self._targets.add(text.links, text.link_ids)
            self._moved.update(name[-1] for name in text.links if not self._all.same_path(name))

    def names_a_source(self, ids: frozenset[int], links: Sequence[Name]) -> bool:
        return not self._sources.ids.isdisjoint(ids) or any(
            self._sources.same_path(name) or (name[-1] in self._sources.files and not self._all.same_path(name))
            for name in links
        )

    def _is_source(self, number: int, text: Text) -> bool:
        return (text.found and not text.lines) or number in self._named

    def _names_a_source(self, number: int, text: Text, entries: Callable[[Text], bool]) -> None:
        if self._is_source(number, text) or not self.names_a_source(text.link_ids, text.links):
            return
        if text.lines and not text.hidden and not entries(text):
            return
        self._here.add(number)
        if text.family is not None:
            self._families.add(text.family)

    def _list(self, number: int, text: Text) -> None:
        if text.found and not text.page:
            beside = tuple(paragraph for paragraph in dict.fromkeys(text.beside) if paragraph not in self.said)
            self.said.update(beside)
            if beside:
                self.items.append(ToRead(text, BESIDE, beside))
        if text.silent or (text.found and not (text.lines and number in self._here)):
            return
        why = None
        if number in self._named:
            why = NAMED
        elif number in self._here:
            why = LINKS_HERE
        elif text.family is not None and text.family in self._families:
            why = SAME_ENTRY
        elif not text.lines and (not self._targets.ids.isdisjoint(text.ids) or any(
            self._targets.same_path(name) or name[-1] in self._moved for name in text.names
        )):
            why = LINKED
        if why is not None and not (text.hidden and any(
            item.text.hidden and item.text.at.file == text.at.file for item in self.items[-1:]
        )):
            self.items.append(ToRead(text, why))
