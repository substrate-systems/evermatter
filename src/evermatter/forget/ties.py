"""Which texts a link joins to a found place: ids, `[[links]]` and written paths, in both directions."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import unquote

from .letters import fold

if TYPE_CHECKING:
    from .databases import Row
    from .folders import File

_UUID_RE = re.compile(r"(?<![0-9a-fA-F-])[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}(?![0-9a-fA-F-])")
_WIKILINK_RE = re.compile(r"\[\[([^\[\]\n|#]{1,400})")
_FILE_ENDING_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{1,6}(?![A-Za-z0-9])")
#: Signs that no path holds, so a written path starts after the last of them.
_NOT_IN_PATH_RE = re.compile(r"[\n\t\"'`\[\]()|<>{}]")
_MAX_PATH_CHARS = 400
#: An entry of the activity log names its page after the bar, without a file ending.
_LOG_HEADING_RE = re.compile(r"^## \[[^\]\n]*\] [^|\n]*\|[ \t]*([^\n]+?)[ \t\r]*$", re.MULTILINE)
_NOTE_SUFFIX = ".md"
#: A file name inside a sentence can start at any of its last words.
_MAX_NAME_WORDS = 16


@dataclass(slots=True)
class Links:
    ids: set[str] = field(default_factory=set)
    #: Names and paths of files, folded and without the ending of a note.
    names: set[str] = field(default_factory=set)

    def add(self, text: str) -> None:
        self.ids.update(match.lower() for match in _UUID_RE.findall(text))
        if "[[" in text:
            self.names.update(plain_name(target) for target in _WIKILINK_RE.findall(text))
        if "## [" in text:
            self.names.update(plain_name(target) for target in _LOG_HEADING_RE.findall(text))
        if "." in text:
            for match in _FILE_ENDING_RE.finditer(text):
                before = _NOT_IN_PATH_RE.split(text[max(0, match.start() - _MAX_PATH_CHARS) : match.start()])[-1]
                self.names.update(_written_names(before + match[0]))

    def tails(self) -> Iterator[str]:
        return (name.rpartition("/")[2] for name in self.names)


def plain_name(path: str) -> str:
    return fold(path.strip().replace("\\", "/")).removesuffix(_NOTE_SUFFIX)


def _written_names(written: str) -> Iterator[str]:
    if "%" in written:
        written = unquote(written)
    folder, slash, tail = written.rpartition("/")
    if slash:
        yield plain_name(written)
    elif written.lower().endswith(_NOTE_SUFFIX):
        words = tail.split()
        for start in range(max(0, len(words) - _MAX_NAME_WORDS), len(words)):
            yield plain_name(" ".join(words[start:]))


@dataclass(slots=True)
class Text:
    """One text of the search: a file, or one row of a database."""

    file: File
    kind: str
    links: Links = field(default_factory=Links)
    ids: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    row: Row | None = None
    #: Many entries in one file, of which only the lines that name a found place are read.
    lines: bool = False
    found: bool = False
    #: A row that joins others and has no text of its own to read.
    silent: bool = False


#: How a text is tied, in the order in which the list gives them.
NAMED = "you named it"
LINKS_HERE = "it names a found place"
SAME_ENTRY = "it is another part or version of a found entry"
LINKED = "a found place names it"


class Ties:
    def __init__(self, texts: list[Text]) -> None:
        self._texts = texts
        self._by_id: dict[str, set[int]] = defaultdict(set)
        self._by_name: dict[str, set[int]] = defaultdict(set)
        for number, text in enumerate(texts):
            for identity in text.ids:
                self._by_id[identity].add(number)
            for name in text.names:
                self._by_name[name.rpartition("/")[2]].add(number)

    def _named(self, name: str) -> set[int]:
        """The texts that a written name means: by folder and name, else by the name alone, as a moved file keeps it."""
        candidates = self._by_name.get(name.rpartition("/")[2], set())
        if "/" not in name:
            return candidates
        exact = {
            number for number in candidates
            if any(_same_path(name, own) for own in self._texts[number].names)
        }
        return exact or candidates

    def resolve(self, reference: str) -> set[int]:
        """The texts that one page reference or path of the caller names."""
        found: set[int] = set()
        for identity in _UUID_RE.findall(reference):
            found |= self._by_id.get(identity.lower(), set())
        name = plain_name(reference)
        return found or {
            number for number in self._by_name.get(name.rpartition("/")[2], set())
            if "/" not in name or any(_same_path(name, own) for own in self._texts[number].names)
        }

    def tied(self, known: Iterable[int]) -> list[tuple[int, str]]:
        """Every text that is not found itself and that one link joins to a found or a named one."""
        texts = self._texts
        known = set(known)
        sources = self.sources(known)
        ties: dict[int, str] = {number: NAMED for number in known if not texts[number].found}
        names_one = self.names_a_source(sources)
        for number, text in enumerate(texts):
            if number not in sources and names_one(text.links):
                ties[number] = LINKS_HERE
        families = {
            (texts[number].file.path, texts[number].row.family)
            for number in sources | ties.keys()
            if texts[number].row is not None and texts[number].row.family is not None
        }
        for number, text in enumerate(texts):
            if text.row is not None and (text.file.path, text.row.family) in families and number not in sources:
                ties.setdefault(number, SAME_ENTRY)
        for number in sources:
            text = texts[number]
            # A list of everything names pages that have nothing to do with the statement.
            if text.lines:
                continue
            for target in self._outgoing(text) - sources:
                if not texts[target].lines:
                    ties.setdefault(target, LINKED)
        for number in [number for number in ties if texts[number].silent]:
            del ties[number]
        order = {NAMED: 0, LINKS_HERE: 1, SAME_ENTRY: 2, LINKED: 3}
        return sorted(
            ties.items(),
            # Logs come last: each read of a page adds a line to one, and a new last text moves no other.
            key=lambda item: (texts[item[0]].lines, order[item[1]], texts[item[0]].kind != "page", address(texts[item[0]])),
        )

    def names_a_source(self, sources: set[int]) -> Callable[[Links], bool]:
        """A test of whether some links name one of `sources`."""
        ids = {identity for number in sources for identity in self._texts[number].ids}
        tails = {name.rpartition("/")[2] for number in sources for name in self._texts[number].names}

        def names_one(links: Links) -> bool:
            return not ids.isdisjoint(links.ids) or any(
                name.rpartition("/")[2] in tails and not sources.isdisjoint(self._named(name)) for name in links.names
            )

        return names_one

    def sources(self, known: Iterable[int]) -> set[int]:
        """The found places and the pages that the caller named: the texts that ties start from."""
        # A log speaks of many pages, so the lines that hold a wording make no other text of it a found one.
        return {number for number, text in enumerate(self._texts) if text.found and not text.lines} | set(known)

    def _outgoing(self, text: Text) -> set[int]:
        targets: set[int] = set()
        for identity in text.links.ids:
            targets |= self._by_id.get(identity, set())
        for name in text.links.names:
            targets |= self._named(name)
        return targets


def _same_path(name: str, own: str) -> bool:
    return name == own or own.endswith("/" + name) or name.endswith("/" + own)


def address(text: Text) -> tuple[str, str, str]:
    row = text.row
    return text.file.folder.label, text.file.rel, "" if row is None else f"{row.table} {row.key!r}"
