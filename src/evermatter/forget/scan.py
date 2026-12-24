"""The reading of every file: which texts hold a wording, what they link to, and what could not be read.

A `Run` is what a search knows so far. It lives in this process alone and holds numbers, ids and digests,
so that the next call goes on from the last place read. A `Scan` is one call that takes a run further.
"""

from __future__ import annotations

import os
import re
import secrets
import stat
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace

from ..stored_words import secret_names
from . import databases, folders, passages, unpack
from .folders import Address, File, Places
from .homes import Header, Homes
from .letters import Wordings
from .passages import Unit
from .ties import Links, Text, Ties, ends, mark, plain_name
from .unpack import Piece, Stopped

#: A file up to this size is read as one text; a larger one in parts that end at a line break.
WINDOW_BYTES = 8 * 1024 * 1024
#: Bytes that are no text are searched up to this size; the rest of a larger file is not checked.
MAX_BINARY_BYTES = 64 * 1024 * 1024
_ATTEMPTS = 3
#: Texts and links that one file may add, and as many places again. A file with more is counted as not checked.
MAX_TEXTS = 100_000
#: The pass after the last one, which looks once more over what the program cannot build again.
AGAIN = folders.LAST + 1
#: How many times as long as a wording its written form can be: letters of several bytes, escaped or packed.
_WRITTEN_OUT = 12

_HEX_DIGEST_RE = re.compile(r"[0-9a-f]{64}")


@dataclass(slots=True)
class Place:
    """One stored place that holds a wording."""

    at: Address
    kind: str
    #: The number that shows later whether the place changed.
    check: str
    #: Why it is listed without its text; empty when it is shown.
    hidden: str = ""
    #: Only the name of the file or folder holds a wording, so nothing of it is read again.
    named: bool = False


@dataclass(slots=True)
class Run:
    """One search over all its calls."""

    #: What the calls of the search have in common, as a digest.
    asked: str
    name: str = field(default_factory=lambda: secrets.token_hex(8))
    lock: threading.Lock = field(default_factory=threading.Lock)
    rank: int = 0
    #: The files and folders that this pass has read, and where it stands inside the next one.
    done: set[int] = field(default_factory=set)
    inside: tuple[int, object] | None = None
    #: Databases with tables that are left for the last pass.
    derived: set[int] = field(default_factory=set)
    files: int = 0
    places: list[Place] = field(default_factory=list)
    ties: Ties = field(default_factory=Ties)
    unread: dict[Address, str] = field(default_factory=dict)
    #: Documents whose words are read out onto a page of their own.
    media: list[tuple[Address, str, int, int]] = field(default_factory=list)
    #: What such pages speak for, by page: originals whose text they hold, and those with their only copy in a separate store.
    originals: dict[tuple[int, ...], tuple[frozenset[int], dict[int, str]]] = field(default_factory=dict)
    #: Each file as it looked when it was read, and how the one that is being read looked at its start.
    looks: dict[int, tuple[tuple[int, ...], object]] = field(default_factory=dict)
    reading: tuple[int, ...] = ()
    began: object = None
    #: What the headers of pages say of their places, kept only while a folder is closed.
    homes: dict[int, Header] = field(default_factory=dict)
    #: How many texts with a wording, and how many other texts and links, the file that is being read has added.
    added: Counter[bool] = field(default_factory=Counter)
    #: How many of the places earlier replies have listed. Their numbers stay.
    handed: int = 0
    #: Texts to read that stand in a closed folder, by their number in the list.
    withheld: set[int] = field(default_factory=set)
    #: Places that were listed without their text, or a part of it, because of a closed folder, by their number in the list.
    closed: set[int] = field(default_factory=set)
    #: Whether a database was read.
    databases: bool = False
    read: bool = False
    #: Whether the last call already used all its time on the text that comes next.
    stuck: bool = False
    asked_at: float = 0.0
    #: Makes the check numbers of places that are not shown mean nothing outside this search.
    secret: bytes = field(default_factory=lambda: secrets.token_bytes(16))
    #: The same for the number of the lists up to a place.
    key: bytes = b""

    @property
    def elsewhere(self) -> dict[int, str]:
        return {original: kind for _spoken, stored in self.originals.values() for original, kind in stored.items()}


class Unchecked(Exception):
    """The file cannot be read."""


class Clock:
    """Says when a call has to stop. What a call reads first may take nearly all its time, so every call gets further."""

    def __init__(self, left: Callable[[], float | None], reserve: float, last: float) -> None:
        self._left, self._reserve, self._last = left, reserve, last
        self.moved = self.spent = False
        self.limited = left() is not None

    def __call__(self) -> bool:
        left = self._left()
        self.spent = left is not None and left <= (self._reserve if self.moved else self._last)
        return self.spent

    def last(self) -> bool:
        left = self._left()
        return left is not None and left <= self._last


class Scan:
    """One call of a search."""

    def __init__(self, run: Run, wordings: Wordings, places: Places, clock: Clock) -> None:
        self.run, self.wordings, self.places, self.clock = run, wordings, places, clock
        self.homes = Homes(places, run.homes, self._look)
        self._handed = {place.at: place for place in run.places[: run.handed]}

    def go(self, known: tuple[str, ...]) -> bool:
        """Read on until everything is read and tied, or until the call has to stop."""
        run = self.run
        try:
            while run.rank <= AGAIN:
                for file in self.places.walk(run.done, self._look):
                    again = run.rank == folders.LAST and mark(repr(file.address)) in run.derived
                    if run.rank == AGAIN:
                        self._look_again(file)
                    elif again or self.places.rank(file) == run.rank:
                        self.file(file)
                self._settle(None)
                if run.rank == AGAIN:
                    for gone in [address for key, (address, _look) in run.looks.items() if key not in run.done]:
                        self._forget(gone)
                run.rank, run.done, run.inside = run.rank + 1, set(), None
            if not run.read:
                self._judge_documents()
                run.read = True
            run.ties.go(self._look, known, self._speaks_of_a_found_page)
            run.looks, run.media = {}, []
            if not self.homes.closed:
                run.homes.clear()
        except Stopped:
            return False
        return True

    def _look(self) -> None:
        if self.clock():
            raise Stopped

    def _whole_unit(self, read: Callable[[], object]) -> bool:
        """Read one text, or give it up when it alone took longer than a call for the second time."""
        try:
            read()
        except Stopped:
            if self.clock.moved or not self.run.stuck:
                self.run.stuck = not self.clock.moved
                raise
            self.clock.moved, self.run.stuck = True, False
            return False
        self.clock.moved, self.run.stuck = True, False
        return True

    def file(self, file: File) -> None:
        run, address = self.run, file.address
        key = mark(repr(address))
        if key in run.done:
            return
        self._look()
        kind = "folder" if file.directory else folders.kind(file)
        at = Address(address)
        named = self.named(file)
        if file.directory:
            # The folder's own number marks that all in it was read.
            if (own := mark(f"name {key}")) not in run.done:
                run.done.add(own)
                if named:
                    self._list(Place(at, kind, passages.check_of(file.rel), named=True))
            return
        # A record store is read once for its rows and once more for what it derives from them.
        first = run.rank != folders.LAST or self.places.rank(file) == run.rank
        self._settle(key)
        if run.inside is None:
            run.reading, run.began = address, _looks(file)
            run.added.clear()
        try:
            if not databases.side_file(file.path):
                run.files += first and run.inside is None and key not in run.looks
                self._contents(file, kind, named)
        except Stopped:
            raise
        except Exception:  # noqa: BLE001 - whatever a stored file makes its reader raise, the other files are still read
            run.unread[at] = kind
        if named and first and not any(place.at.file == address for place in run.places):
            hidden = folders.REBUILT if run.rank == folders.LAST else self.places.hidden(file)
            self._list(Place(at, kind, passages.check_of(file.rel, file.size), hidden, named=True))
        if run.rank != folders.LAST:
            run.looks[key] = address, run.began
        run.done.add(key)
        run.inside = None

    def named(self, file: File) -> bool:
        """Whether a wording stands in the name of a file. Some that the program builds again are named after a token."""
        name = file.path.name
        return self.wordings.in_name(name) and passages.in_name(name, self.wordings, never=self.places.rank(file) == folders.LAST)

    def _look_again(self, file: File) -> None:
        """Read a file that is new or was written since it was read. What the program builds again changes all the time."""
        run, key = self.run, mark(repr(file.address))
        if key in run.done or self.places.rank(file) == folders.LAST:
            return
        if file.directory:
            if not any(place.at.file == file.address for place in run.places):
                self.file(file)
            return
        if key in run.looks and run.looks[key][1] == _looks(file):
            run.done.add(key)
            return
        if run.inside is None:
            self._forget(file.address)
        self.file(file)

    def _forget(self, file: tuple[int, ...]) -> None:
        """Drop what the first reading of a file kept, but for places that a reply has listed."""
        run = self.run
        run.places[run.handed :] = [place for place in run.places[run.handed :] if place.at.file != file]
        run.ties.drop(file)
        run.media = [document for document in run.media if document[0].file != file]
        run.unread = {at: kind for at, kind in run.unread.items() if at.file != file}
        run.originals.pop(file, None)
        run.added.clear()

    def _settle(self, key: int | None) -> None:
        """Drop the half of a file that an earlier call read, when it is gone or another file has come before it."""
        if self.run.inside is not None and self.run.inside[0] != key:
            self._forget(self.run.reading)
            self.run.inside = None

    def _list(self, place: Place) -> None:
        """Add a place, or renew the one that an earlier reply has listed at the same address."""
        if (listed := self._handed.get(place.at)) is not None:
            listed.kind, listed.check, listed.hidden, listed.named = place.kind, place.check, place.hidden, place.named
        else:
            self.run.places.append(place)

    # What a file holds.

    def _contents(self, file: File, kind: str, named: bool) -> None:
        from .. import media_types

        if not file.regular:
            mode = os.lstat(file.path).st_mode
            # A pipe, a socket and a device keep nothing. A folder is here only when it could not be listed.
            if not (self._read_under_its_own_name(file) if stat.S_ISLNK(mode) else not stat.S_ISDIR(mode) and not stat.S_ISREG(mode)):
                raise Unchecked
            return
        media = media_types.media_type_for(file.rel) if file.folder.role == folders.MEMORY else None
        if media is not None:
            digest = _HEX_DIGEST_RE.search(file.path.name)
            document = Address(file.address), f"{media} file", mark(file.rel), mark(digest[0]) if digest else 0
        if media is not None and file.path.suffix.lower() in _never_text():
            # Its words are the text that was read out of it, which stands on its page.
            self.run.media.append(document)
            self.run.ties.add(replace(self._text(Unit(file, document[1], document[0], [], "")), found=named, hidden=folders.ON_ITS_PAGE))
            return
        if databases.may_be_database(file.path, file.size):
            try:
                self._database(file, kind)
                return
            except databases.NotADatabase:
                pass
        at: Address | None = Address(file.address)
        inside = self.run.inside
        if inside is not None and inside[0] == mark(repr(file.address)) and isinstance(inside[1], Address):
            at = inside[1]
        while at is not None:
            part = at
            units: list[Unit] = []

            def read(part: Address = part, units: list[Unit] = units) -> None:
                unit = self.unit(file, kind, part)
                self._keep(unit, named)
                units.append(unit)

            if not self._whole_unit(read):
                raise Unchecked
            [unit] = units
            if media is not None and (media in media_types.DOC_READERS or unit.unread):
                if unit.at.start == 0:
                    self.run.media.append(document)
            elif unit.unread and self.run.rank != folders.LAST:
                self.run.unread[Address(file.address)] = kind
            if self.run.rank == folders.LAST and self.run.places and self.run.places[-1].at.file == file.address:
                return
            at = unit.next
            self.run.inside = (mark(repr(file.address)), at)
            if at is not None:
                self._look()

    def _keep(self, unit: Unit, named: bool = False) -> None:
        """Remember what the search found in one text."""
        run, file = self.run, unit.file
        if run.rank == folders.LAST:
            if any(passages.spans(piece, self.wordings, by=passages.by_words) for piece in unit.pieces):
                self._list(Place(Address(file.address), unit.kind, unit.check, folders.REBUILT))
            return
        text, place = self._text(unit), None
        if unit.lines:
            if numbers := self._lines(unit) if self._holds_letters(unit) else set():
                shown = self.shown(unit, numbers, reading=True)
                check = passages.check_of(*(entry for _line, entry in passages.entries(unit, numbers)))
                place = Place(unit.at, unit.kind, check, shown.hidden)
                text.found = True
        else:
            if self._hits(unit) or named:
                shown = self.shown(unit, reading=True)
                place = Place(unit.at, unit.kind, unit.check, shown.hidden)
                text.found = True
                if unit.page:
                    text.beside = () if text.hidden else tuple(
                        passages.said(text_) for _a, _b, text_ in passages.paragraphs(unit.whole))
                elif not shown.hidden and not unit.export:
                    beside = (passages.said(text_) for _piece, text_ in passages.sayings(unit, secrets=self.keeps_secrets(unit)))
                    text.beside = tuple(paragraph for paragraph in beside if paragraph not in shown.shown)
        # Most rows of a large file name nothing and are named by nothing.
        versions = unit.row is not None and len(unit.row.table.key) > 1 and not text.silent
        if not (text.found or text.ids or text.names or text.link_ids or text.links or versions):
            return
        # Counted apart, so that rows which only name other pages push no found place out.
        run.added[False] += len(text.link_ids) + len(text.links) + (not text.found)
        run.added[True] += text.found
        if run.added[text.found] > MAX_TEXTS:
            run.unread[Address(file.address)] = unit.kind
            return
        if run.added[False] > MAX_TEXTS:
            run.unread[Address(file.address)] = unit.kind
            text.link_ids, text.links = frozenset(), ()
        # A store that nobody vouches for is one place, however many of its rows hold the words.
        if place is not None and not (self.places.hidden(file) and run.places and run.places[-1].at.file == unit.at.file):
            self._list(place)
        run.ties.add(text)

    # Which words count. What no reply shows whatever folder is open may hold a key, and tells of whole words alone.

    def _holds_letters(self, unit: Unit) -> bool:
        """Whether a wording stands in the text at all. Most texts hold none, and nothing more is asked of them."""
        return any(passages.spans(piece, self.wordings, unit.at.over) for piece in unit.pieces)

    def _hits(self, unit: Unit) -> passages.Hits:
        return passages.hits(
            unit.pieces, self.wordings, unit.at.over, never=bool(self._never(unit)), secrets=self.keeps_secrets(unit),
        ) if self._holds_letters(unit) else []

    def _lines(self, unit: Unit) -> set[int]:
        """The lines of a file of many entries that hold a wording."""
        def letters_count(entry: str, alone: bool) -> bool:
            pieces = self._pieces(entry)
            if self._entry_withheld(unit, entry, pieces, reading=True):
                return False
            # Beside a key only the fields that are shown are compared by letters, and not the line as it is written.
            return not passages.hold_a_key(pieces, self.wordings.look) or (alone and bool(passages.hits(pieces, self.wordings, secrets=True)))

        return passages.lines_with(unit, self.wordings, None if self._never(unit) else letters_count)

    def _pieces(self, entry: str) -> list[Piece]:
        return list(unpack.texts(entry, unpack.Allowance(stop=self.clock)))

    def withheld(self, unit: Unit) -> str:
        """Why the access rule keeps a text back, as the folders stand now."""
        return self.homes.withheld(
            unit.file, self.places.words(unit.file), unit.pieces, looked_up=unit.looked_up,
            whole=lambda: self._all_of(unit.file, unit.kind))

    def _entry_withheld(self, unit: Unit, entry: str, pieces: list[Piece], *, reading: bool = False) -> str:
        """Why one entry of a text of many is not shown. While `reading`, folders are not asked yet."""
        words = self.places.words(unit.file)
        if reason := self.places.whose(unit.file, _names_memory(pieces, words), words):
            return reason
        if _can_hold_a_key(unit.file, entry, pieces):
            return folders.SECRET
        return "" if reading else self.homes.withheld(
            unit.file, words, pieces, entry=entry, whole=lambda: self._all_of(unit.file, unit.kind))

    def _all_of(self, file: File, kind: str) -> Iterator[list[Piece] | None]:
        """Every text of a file, and None for what cannot be read."""
        if databases.may_be_database(file.path, file.size):
            try:
                with databases.opened(file.path, self.clock, records=self.places.records(file)) as database:
                    for row in (row for table in database.tables for row in database.rows(table, None)):
                        unit = self.row_unit(file, kind, row)
                        yield from (unit.pieces, None) if unit.unread else (unit.pieces,)
                        self._look()
                    if database.partial or database.end or database.computed or not database.reached():
                        yield None
                return
            except databases.NotADatabase:
                pass
        at: Address | None = Address(file.address)
        while at is not None:
            unit = self.unit(file, kind, at)
            yield from (unit.pieces, None) if unit.unread else (unit.pieces,)
            at = unit.next
            self._look()

    def shown(
        self, unit: Unit, numbers: set[int] | None = None, *, full: bool = False, reading: bool = False,
    ) -> passages.View:
        """What a reply shows of a found text, or why it shows nothing of it. While `reading`, folders are not asked yet."""
        hidden = self._hidden(unit) or ("" if reading or unit.lines else self.withheld(unit))
        if hidden:
            return passages.View(hidden=hidden)
        if not unit.lines:
            return passages.view(unit, self.wordings, self._hits(unit), secrets=self.keeps_secrets(unit), full=full)
        view, checks = passages.View(more=True), []
        numbers = self._lines(unit) if numbers is None else numbers
        first = unit.at.line - 1
        reasons = set()
        for line, entry in passages.entries(unit, numbers):
            pieces, text = self._pieces(entry), ""
            if not (reason := self._entry_withheld(unit, entry, pieces, reading=reading)):
                text = passages.readable(entry, pieces, self.wordings, full=full)
            if not text:
                reasons.add(reason or folders.SECRET)
                continue
            checks.append(_check(pieces, entry))
            view.where += [f"line {number + first}" for number in sorted(numbers) if line <= number <= line + entry.count("\n")]
            view.parts.append((f"line {line + first}", text))
        # Of the entries that are shown alone, or a guess at the others could be tried on the number.
        view.check = passages.check_of(*checks)
        if reasons:
            # The reason that the owner can lift is said first.
            why = min(reasons, key=lambda reason: (reason not in folders.OF_A_CLOSED_FOLDER, reason))
            view.hidden, view.withheld = ("", why) if view.parts else (why, "")
        return view

    def _hidden(self, unit: Unit) -> str:
        """Why a text is not shown, as far as its file and the text itself say it."""
        return self.places.hidden(unit.file) or self._kept(unit)

    def _never(self, unit: Unit) -> str:
        """Why no reply shows a text whatever folder is open."""
        return self.places.unvouched(unit.file) or self._kept(unit)

    def _kept(self, unit: Unit) -> str:
        """Why the text itself is never shown: a key stands in it, or it belongs to another memory."""
        file, words = unit.file, self.places.words(unit.file)
        cells = unit.row.cells.values() if unit.row is not None else ()
        if any(value in secret_names() for value in cells if isinstance(value, str)):
            return folders.SECRET
        if unit.lines:
            return ""
        if unit.row is None and _can_hold_a_key(file, unit.whole, unit.pieces):
            return folders.SECRET
        return "" if words is None else self.places.whose(
            file, next(_values(unit.pieces, words.memory), "") if words.memory else "", words)

    def keeps_secrets(self, unit: Unit) -> bool:
        """Whether a key can stand in the text beside its own field, as in the written form of a document."""
        words = self.places.words(unit.file)
        return (words is not None and bool(words.secrets)) or any(
            piece.secret or ((piece.opened or piece.binary) and any(name in piece.text for name in secret_names()))
            for piece in unit.pieces)

    # What a text links to and which page it is.

    @staticmethod
    def _links(unit: Unit, look: Callable[[], object] = bool) -> Links:
        links = Links()
        for piece in unit.pieces:
            if not (piece.binary or piece.secret or piece.opened):
                links.add(piece.text, look)
        return links

    def _text(self, unit: Unit) -> Text:
        links = self._links(unit, self._look)
        if links.cut:
            unit.unread = True
            self.run.unread[Address(unit.at.file)] = unit.kind
        ids: set[str] = set()
        names = {plain_name(unit.file.rel)} if unit.row is None else set()
        for piece in unit.pieces:
            if not (piece.binary or piece.opened) and (header := passages.HEADER_RE.match(piece.text)) is not None:
                self._header(unit.file, piece, header[1], ids, names)
        family, silent = None, False
        if unit.row is not None:
            family = unit.row.family and mark(repr((unit.at.file, unit.row.family)))
            for name in unit.row.names:
                (names if name.lower().endswith(".md") else ids).add(plain_name(name))
            silent = next(passages.sayings(unit, secrets=self.keeps_secrets(unit)), None) is None
        return Text(
            unit.at, unit.kind, frozenset(map(mark, ids)), tuple(map(ends, names)), frozenset(map(mark, links.ids)),
            tuple(map(ends, links.names)), family, unit.lines, unit.page, self._hidden(unit), silent=silent,
        )

    def _header(self, file: File, piece: Piece, header: str, ids: set[str], names: set[str]) -> None:
        from .. import originals

        ids.update(passages.identities(header))
        if (title := passages.TITLE_RE.search(header)) is not None:
            names.add(plain_name(title[1].strip().strip("\"'")).replace("/", " "))
        if piece.where is None and file.folder.role == folders.MEMORY and any(
            key in header for key in (*originals.SCALAR_POINTERS, originals.NESTED_PATH_KEY)
        ):
            self._companion(file, piece.text)

    def _companion(self, file: File, page: str) -> None:
        """Note what the page of a saved original says about it: its read-out text, and where its bytes are."""
        from .. import extract, media_types, originals, preserve
        from ..vault import FrontmatterError, parse_frontmatter

        try:
            fields = parse_frontmatter(page)[0]
        except (FrontmatterError, ValueError):
            return
        original = originals.bound_path(fields)
        if original is None:
            return
        spoken: set[int] = set()
        stored: dict[int, str] = {}
        if preserve.extracted_text(page).replace(extract.NO_TEXT_DETECTED, "").strip():
            spoken.add(mark(original))
            if (binding := originals.binary_binding(fields)) is not None:
                spoken.add(mark(binding.sha256))
        if originals.stored_reference(fields.get("stored_object")) is not None and not os.path.lexists(
            self.places.vault_root / original
        ):
            media = media_types.media_type_for(original)
            stored[mark(original)] = folders.UNKNOWN if media is None else f"{media} file"
        self.run.originals[file.address] = frozenset(spoken), stored

    def _judge_documents(self) -> None:
        """Count the documents that no read-out text speaks for, now that every page was read."""
        read_out = {number for spoken, _stored in self.run.originals.values() for number in spoken}
        for at, kind, path, digest in self.run.media:
            if path not in read_out and digest not in read_out:
                self.run.unread[at] = kind

    def _read_under_its_own_name(self, file: File) -> bool:
        """Whether a link leads to a file or folder of the same searched folder, which is read there."""
        try:
            target = file.path.resolve(strict=True)
        except (OSError, RuntimeError):
            return False
        return target.is_relative_to(file.folder.path.resolve())

    # Reading one text, also a second time for a reply.

    def unit(self, file: File, kind: str, at: Address) -> Unit:
        """A file as one text, or the part of a long one that starts at `at`."""
        allowance = unpack.Allowance(stop=self.clock)
        with folders.opened(file) as stream:
            stream.seek(at.start)
            data = stream.read(WINDOW_BYTES + 1)
            after, cut = None, False
            lines = at.start > 0
            if not lines and len(data) > WINDOW_BYTES:
                lines = b"\n" in data and unpack.decoded(data[: data.rfind(b"\n") + 1]) is not None
                if not lines:
                    data += stream.read(MAX_BINARY_BYTES - len(data) + 1)
                    cut = len(data) > MAX_BINARY_BYTES
                    data = data[:MAX_BINARY_BYTES]
            if lines and len(data) > WINDOW_BYTES:
                # A line longer than a part is cut, and words across the cut are not seen.
                cut = b"\n" not in data[:WINDOW_BYTES]
                data = data[: WINDOW_BYTES if cut else data.rfind(b"\n", 0, WINDOW_BYTES) + 1]
                begin, over = (len(data), 0) if cut else self._overlap(data)
                cut = cut or not over
                after = replace(at, start=at.start + begin, line=at.line + data.count(b"\n", 0, begin), over=over)
        pieces = list(unpack.pieces(data, allowance))
        unit = Unit(file, kind, at, pieces, _check(pieces, data), unread=cut or allowance.cut or allowance.opaque, next=after)
        # A document that is written over several lines is one entry, wherever it is kept.
        unit.lines = bool(unit.whole) and (lines or (_by_lines(file, kind) and not (
            pieces[0].opened and "\n" in unit.whole.strip())))
        return unit

    def _overlap(self, data: bytes) -> tuple[int, int]:
        """Where the next part begins, whole lines before the end of this one, so that no wording is cut, and how many they are."""
        begin, over, letters = len(data), 0, 0
        while letters < _WRITTEN_OUT * self.wordings.longest:
            begin, end = data.rfind(b"\n", 0, begin - 1) + 1, begin
            letters += len(b"".join(data[begin:end].split()))
            over += 1
            if begin < len(data) // 2:
                return len(data), 0
        return begin, over

    def row_unit(self, file: File, kind: str, row: databases.Row) -> Unit:
        allowance, pieces = unpack.Allowance(stop=self.clock), []
        for name, value in row.cells.items():
            secret, where = name in allowance.secrets, unpack.Field(name)
            if isinstance(value, databases.Damaged):
                allowance.opaque, value = True, value.raw
            if isinstance(value, bytes):
                pieces.extend(unpack.pieces(value, allowance, where, secret=secret))
            else:
                pieces.extend(unpack.values(value, allowance, where, secret=secret))
        key = [value for name, value in zip(row.table.key, row.key, strict=False) if name not in allowance.secrets] or row.number
        check = passages.check_of(row.table.name, key, _check(pieces, sorted(row.cells.items())))
        return Unit(file, kind, Address(file.address, mark(row.table.name), row.address), pieces, check, row=row,
                    unread=row.unread or allowance.cut or allowance.opaque)

    def again(self, at: Address, kind: str) -> Unit | None:
        """The text at an address as it is now, or None when it is gone."""
        file = self.places.file(at.file)
        if file is None:
            return None
        try:
            if not at.table:
                return self._after_the_last_page(file, kind, at) if at.row else self.unit(file, kind, at)
            with databases.opened(file.path, self.clock, records=self.places.records(file)) as database:
                table = next((table for table in database.tables if mark(table.name) == at.table), None)
                row = None if table is None else database.row(table.name, at.row)
                if row is None:
                    return None
                unit, words = self.row_unit(file, kind, row), self.places.words(file)
                if words is not None and self.homes.closed:
                    unit.looked_up = tuple(
                        text for column, query in words.home.lookups if row.stored.get(column) is not None
                        for text in database.asked(query, row.stored[column]))
                return unit
        except Stopped:
            raise
        except Exception:  # noqa: BLE001 - whatever the file makes its reader raise, it cannot be read again
            return None

    # Databases.

    def _database(self, file: File, kind: str) -> None:
        run = self.run
        kept = len(run.places), len(run.ties.texts), run.inside
        for _attempt in range(_ATTEMPTS):
            with databases.opened(file.path, self.clock, records=self.places.records(file)) as database:
                run.databases = True
                self._tables(file, kind, database)
                reached: list[bool] = []
                whole = run.rank == folders.LAST or (
                    self._whole_unit(lambda database=database, reached=reached: reached.append(database.reached())) and reached[0])
                partial, end = database.partial or not whole, database.end
                # The owner of a declared store knows what such a column says.
                partial = partial or (database.computed and self.places.words(file) is None)
            if not database.changed:
                break
            del run.places[kept[0] :]
            run.ties.drop(file.address, kept[1])
            run.inside = kept[2]
        else:
            raise Unchecked
        if end and run.rank != folders.LAST:
            unit = self._after_the_last_page(file, kind, Address(file.address, row=("end",), start=end))
            if unit.pieces:
                run.unread[Address(file.address)] = kind
                self._keep(unit)
        if partial:
            run.unread[Address(file.address)] = kind

    def _after_the_last_page(self, file: File, kind: str, at: Address) -> Unit:
        data = databases.bytes_after(file.path, at.start)
        pieces = list(unpack.left_over(data, unpack.Allowance(stop=self.clock)))
        return Unit(file, kind, at, pieces, passages.check_of(data), unread=True)

    def _tables(self, file: File, kind: str, database: databases.Database) -> None:
        run, key = self.run, mark(repr(file.address))
        last = run.rank == folders.LAST
        if database.rebuilt and not last:
            run.derived.add(key)
        whole = self.places.rank(file) == folders.LAST
        names = {mark(table.name) for table in database.tables}
        inside = run.inside[1] if run.inside is not None and run.inside[0] == key else None
        resumed = inside if isinstance(inside, tuple) and inside[0] in names else None
        # Where the last row read is gone, its table is read again, and no row of it is kept twice.
        seen = {kept.at for kept in (*run.ties.texts, *run.places) if kept.at.file == file.address} if inside is not None else set()
        for table in database.tables:
            number, after = mark(table.name), None
            if (whole or table.name in database.rebuilt) is not last:
                continue
            if resumed is not None:
                if resumed[0] != number:
                    continue
                after, resumed = resumed[1], None
            for row in database.rows(table, after):
                if Address(file.address, number, row.address) not in seen and not self._whole_unit(
                    lambda row=row: self._row(file, kind, row)
                ):
                    run.unread[Address(file.address)] = kind
                run.inside = (key, (number, row.after))
                if last and run.places and run.places[-1].at.file == file.address and run.places[-1].hidden == folders.REBUILT:
                    return
                self._look()

    def _row(self, file: File, kind: str, row: databases.Row) -> None:
        unit = self.row_unit(file, kind, row)
        if unit.unread and self.run.rank != folders.LAST:
            self.run.unread[Address(file.address)] = kind
        self._keep(unit)

    # The entries of a log that speak of a found page.

    def _speaks_of_a_found_page(self, text: Text) -> bool:
        found: list[bool] = []

        def read() -> None:
            view = self.entries_to_read(text)
            found.append(bool(view.parts or view.withheld))

        self._whole_unit(read)
        return not found or found[0]

    def entries_to_read(self, text: Text) -> passages.View:
        """The entries that name a found place and hold no wording themselves, and whether a closed folder keeps some back."""
        unit = self.again(text.at, text.kind)
        view = passages.View()
        if unit is None or not unit.lines:
            return view
        first, found = unit.at.line - 1, self._lines(unit)
        for line, entry in passages.entries(unit, self._lines_that_tie(unit)):
            pieces = self._pieces(entry)
            if not found.isdisjoint(range(line, line + entry.count("\n") + 1)) or self._entry_withheld(unit, entry, pieces, reading=True):
                continue
            if reason := self._entry_withheld(unit, entry, pieces):
                view.withheld = reason
            else:
                view.parts.append((f"line {line + first}", passages.readable(entry, pieces, self.wordings, full=True)))
        return view

    def _lines_that_tie(self, unit: Unit) -> Iterator[int]:
        for number, line in enumerate(unit.whole.split("\n")[unit.at.over :], unit.at.over + 1):
            links = Links()
            for piece in unpack.texts(line, unpack.Allowance(stop=self.clock)):
                links.add(piece.text)
            if (links.ids or links.names) and self.run.ties.names_a_source(
                frozenset(map(mark, links.ids)), tuple(map(ends, links.names))
            ):
                yield number


def _check(pieces: list[Piece], stored: object) -> str:
    """The number of a text as it is stored, or without the keys in it, which nobody may try a guess on."""
    if any(piece.secret for piece in pieces):
        stored = [(str(piece.where), piece.text) for piece in pieces if not (piece.secret or piece.opened or piece.binary)]
    return passages.check_of(stored)


def _can_hold_a_key(file: File, text: str, pieces: list[Piece]) -> bool:
    """Whether a text that is no document names a key, which can then stand anywhere in it. A page is a person's own text."""
    return bool(text) and not pieces[0].opened and not file.rel.lower().endswith(".md") and (
        any(piece.secret for piece in pieces) or any(name in text for name in secret_names()))


def _names_memory(pieces: list[Piece], words: folders.StoredWords | None) -> str:
    """The memory that one line of a shared log names; empty when it names none."""
    return next(_values(pieces, words.memory), "") if words is not None and words.memory else ""


def _values(pieces: list[Piece], name: str) -> Iterator[str]:
    """The values of one named field at the top of a document or row."""
    return (piece.text for piece in pieces if piece.where is not None and piece.where.parent is None and piece.where.name == name)


def _never_text() -> frozenset[str]:
    from .. import media_types

    return media_types.AUDIO_EXTS | media_types.VIDEO_EXTS | media_types.IMAGE_EXTS | media_types.PDF_EXTS


def _looks(file: File) -> object:
    """What tells without reading that a file was written since. A database is written in the files beside it too."""
    if not databases.may_be_database(file.path, file.size):
        return file.look
    return {suffix: look for suffix, look in databases.state(file.path).items() if suffix != "-shm"}


def _by_lines(file: File, kind: str) -> bool:
    if kind == "page":
        return False
    return kind == "program log" or file.rel.endswith((".jsonl", ".log")) or folders.is_list(file)
