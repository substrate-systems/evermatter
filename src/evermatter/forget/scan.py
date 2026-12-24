"""The reading of every file: which texts hold a wording, what they link to, and what could not be read.

A `Run` is what a search knows so far. It lives in this process alone and holds numbers, ids and digests,
so that the next call goes on from the last place read. A `Scan` is one call that takes a run further.
"""

from __future__ import annotations

import os
import re
import secrets
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace

from . import databases, folders, passages, unpack
from .folders import Address, File, Places
from .letters import Wordings
from .passages import Unit
from .ties import Links, Text, Ties, ends, mark, plain_name
from .unpack import Piece, Stopped

#: A file up to this size is read as one text; a larger one in parts that end at a line break.
WINDOW_BYTES = 8 * 1024 * 1024
#: Bytes that are no text are searched up to this size; the rest of a larger file is not checked.
MAX_BINARY_BYTES = 64 * 1024 * 1024
_ATTEMPTS = 3

_TITLE_RE = re.compile(r"^title:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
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
    #: Only the name of the file or folder holds a wording.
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
    #: Originals whose only copy is in a separate store, by kind.
    elsewhere: dict[int, str] = field(default_factory=dict)
    #: Documents whose words are read out onto a page of their own, and what such pages speak for.
    media: list[tuple[Address, str, int, int]] = field(default_factory=list)
    read_out: set[int] = field(default_factory=set)
    read: bool = False
    #: Whether the last call already used all its time on the text that comes next.
    stuck: bool = False
    #: The place in the lists whose text the last call had no time to show.
    slow: object = None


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

    def go(self, known: tuple[str, ...]) -> bool:
        """Read on until everything is read and tied, or until the call has to stop."""
        run = self.run
        try:
            while run.rank <= folders.LAST:
                for file in self.places.walk(run.done, self._look):
                    again = run.rank == folders.LAST and mark(repr(file.address)) in run.derived
                    if again or self.places.rank(file) == run.rank:
                        self.file(file)
                run.rank, run.done, run.inside = run.rank + 1, set(), None
            if not run.read:
                self._judge_documents()
                run.read = True
            run.ties.go(self._look, known, self._speaks_of_a_found_page)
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
        named = self.wordings.in_name(file.path.name)
        if file.directory:
            # The folder's own number marks that all in it was read.
            if (own := mark(f"name {key}")) not in run.done:
                run.done.add(own)
                if named:
                    run.places.append(Place(at, kind, passages.check_of(file.rel), named=True))
            return
        if not _beside_a_database(file):
            # A record store is read once for its rows and once more for what it derives from them.
            first = self.places.rank(file) == run.rank
            run.files += first and run.inside is None
            try:
                self._contents(file, kind, named)
            except (Unchecked, OSError):
                run.unread[at] = kind
            if named and first and not any(place.at.file == address for place in run.places):
                hidden = folders.REBUILT if run.rank == folders.LAST else self.places.hidden(file)
                run.places.append(Place(at, kind, passages.check_of(file.rel, file.size), hidden, named=True))
        run.done.add(key)
        run.inside = None

    # What a file holds.

    def _contents(self, file: File, kind: str, named: bool) -> None:
        from .. import media_types

        if not file.regular:
            if not self._read_under_its_own_name(file):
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
            except databases.Unreadable:
                raise Unchecked from None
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
            if any(passages.spans(piece, self.wordings) for piece in unit.pieces):
                run.places.append(Place(Address(file.address), unit.kind, unit.check, folders.REBUILT))
            return
        text, place = self._text(unit), None
        if unit.lines:
            if numbers := passages.lines_with(unit, self.wordings):
                shown = self.shown(unit, numbers)
                check = passages.check_of(*(entry for _line, entry in passages.entries(unit, numbers)))
                place = Place(unit.at, unit.kind, check, shown.hidden)
                text.found = True
        else:
            found = passages.hits(unit.pieces, self.wordings)
            linked = self.wordings.in_names(self._links(unit).tails())
            if found or linked or named:
                shown = self.shown(unit)
                place = Place(unit.at, unit.kind, unit.check, shown.hidden, named=not found and not linked)
                text.found = True
                if unit.page and not text.hidden:
                    run.ties.said.update(passages.said(text_) for _a, _b, text_ in passages.paragraphs(unit.whole))
                elif not shown.hidden and not unit.export:
                    beside = (passages.said(text_) for _piece, text_ in passages.sayings(unit, secrets=self.keeps_secrets(file)))
                    text.beside = tuple(paragraph for paragraph in beside if paragraph not in shown.shown)
        # A store that nobody vouches for is one place, however many of its rows hold the words.
        if place is not None and not (self.places.hidden(file) and run.places and run.places[-1].at.file == unit.at.file):
            run.places.append(place)
        run.ties.add(text)

    def shown(self, unit: Unit, numbers: set[int] | None = None, *, full: bool = False) -> passages.View:
        """What a reply shows of a found text, or why it shows nothing of it."""
        if (hidden := self._hidden(unit)):
            return passages.View(hidden=hidden)
        if not unit.lines:
            shown = passages.view(
                unit, self.wordings, passages.hits(unit.pieces, self.wordings), secrets=self.keeps_secrets(unit.file), full=full)
            if self.wordings.in_names(self._links(unit).tails()):
                shown.where.append("a link")
            return shown
        view = passages.View(more=True)
        words = self.places.words(unit.file)
        numbers = passages.lines_with(unit, self.wordings) if numbers is None else numbers
        first = unit.at.line - 1
        reasons = set()
        for line, entry in passages.entries(unit, numbers):
            if reason := self.places.whose(unit.file, _names_memory(entry, words), words):
                reasons.add(reason)
                continue
            view.where += [f"line {number + first}" for number in sorted(numbers) if line <= number <= line + entry.count("\n")]
            view.parts.append((f"line {line + first}", passages.readable(entry, self.wordings, full=full)[0]))
        if reasons:
            view.hidden, view.withheld = ("", min(reasons)) if view.parts else (min(reasons), "")
        return view

    def _hidden(self, unit: Unit) -> str:
        file, words = unit.file, self.places.words(unit.file)
        if hidden := self.places.hidden(file):
            return hidden
        if words is None:
            return ""
        cells = unit.row.cells if unit.row is not None else None
        if cells is not None and any(value in words.secrets for value in cells.values() if isinstance(value, str)):
            return folders.SECRET
        if words.page and any(self.places.closed(page) for page in _values(unit, words.page)):
            return folders.CLOSED
        if unit.lines:
            return ""
        return self.places.whose(file, next(_values(unit, words.memory), "") if words.memory else "", words)

    def keeps_secrets(self, file: File) -> bool:
        words = self.places.words(file)
        return words is not None and bool(words.secrets)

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
            silent = next(passages.sayings(unit, secrets=self.keeps_secrets(unit.file)), None) is None
        return Text(
            unit.at, unit.kind, frozenset(map(mark, ids)), tuple(map(ends, names)), frozenset(map(mark, links.ids)),
            tuple(map(ends, links.names)), family, unit.lines, unit.page, self._hidden(unit), silent=silent,
        )

    def _header(self, file: File, piece: Piece, header: str, ids: set[str], names: set[str]) -> None:
        from .. import memory_refs, originals

        for line in header.splitlines():
            if line.startswith(memory_refs.IDENTITY_KEYS):
                identity = memory_refs.normalize_id(line.partition(":")[2].strip().strip("\"'"))
                ids.update({identity} if identity is not None else ())
        if (title := _TITLE_RE.search(header)) is not None:
            names.add(plain_name(title[1].strip("\"'")).replace("/", " "))
        if piece.where is None and file.folder.role == folders.MEMORY and any(
            key in header for key in (*originals.SCALAR_POINTERS, originals.NESTED_PATH_KEY)
        ):
            self._companion(piece.text)

    def _companion(self, page: str) -> None:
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
        if preserve.extracted_text(page).replace(extract.NO_TEXT_DETECTED, "").strip():
            self.run.read_out.add(mark(original))
            if (binding := originals.binary_binding(fields)) is not None:
                self.run.read_out.add(mark(binding.sha256))
        if originals.stored_reference(fields.get("stored_object")) is not None and not os.path.lexists(
            self.places.vault_root / original
        ):
            media = media_types.media_type_for(original)
            self.run.elsewhere[mark(original)] = folders.UNKNOWN if media is None else f"{media} file"

    def _judge_documents(self) -> None:
        """Count the documents that no read-out text speaks for, now that every page was read."""
        for at, kind, path, digest in self.run.media:
            if path not in self.run.read_out and digest not in self.run.read_out:
                self.run.unread[at] = kind

    def _read_under_its_own_name(self, file: File) -> bool:
        """Whether a link leads to a file or folder of the same searched folder, which is read there."""
        try:
            target = file.path.resolve(strict=True)
        except (OSError, RuntimeError):
            return False
        return target.is_relative_to(file.folder.path.resolve())

    # Reading one text, also a second time for a reply.

    def _allowance(self, file: File) -> unpack.Allowance:
        words = self.places.words(file)
        return unpack.Allowance(stop=self.clock, secrets=() if words is None else words.secrets)

    def unit(self, file: File, kind: str, at: Address) -> Unit:
        """A file as one text, or the part of a long one that starts at `at`."""
        allowance = self._allowance(file)
        with _opened(file) as stream:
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
                after = replace(at, start=at.start + len(data), line=at.line + data.count(b"\n"))
        pieces = list(unpack.pieces(data, allowance))
        unit = Unit(file, kind, at, pieces, passages.check_of(data), unread=cut or allowance.cut or allowance.opaque, next=after)
        # A document that is written over several lines is one entry, wherever it is kept.
        unit.lines = lines or (bool(unit.whole) and _by_lines(file, kind) and not (
            pieces[0].opened and "\n" in unit.whole.strip()))
        return unit

    def row_unit(self, file: File, kind: str, row: databases.Row) -> Unit:
        allowance, pieces = self._allowance(file), []
        for name, value in row.cells.items():
            secret, where = name in allowance.secrets, unpack.Field(name)
            if isinstance(value, bytes) and len(value) < unpack.OPAQUE_BYTES and unpack.decoded(value) is None:
                # The program's own key: too short for a document, and no wording can stand in it.
                continue
            if isinstance(value, bytes):
                pieces.extend(unpack.pieces(value, allowance, where, secret=secret))
            else:
                pieces.extend(unpack.values(value, allowance, where, secret=secret))
        check = passages.check_of(row.table.name, row.key, sorted(row.cells.items()))
        return Unit(file, kind, Address(file.address, mark(row.table.name), row.address), pieces, check, row=row,
                    unread=row.unread or allowance.cut or allowance.opaque)

    def again(self, at: Address, kind: str) -> Unit | None:
        """The text at an address as it is now, or None when it is gone."""
        file = self.places.file(at.file)
        if file is None:
            return None
        try:
            if not at.table:
                return self.unit(file, kind, at)
            with databases.opened(file.path, self.clock) as database:
                table = next((table for table in database.tables if mark(table.name) == at.table), None)
                row = None if table is None else database.row(table.name, at.row)
                return None if row is None else self.row_unit(file, kind, row)
        except (Unchecked, OSError, databases.Unreadable, databases.NotADatabase):
            return None

    # Databases.

    def _database(self, file: File, kind: str) -> None:
        run = self.run
        kept = len(run.places), len(run.ties.texts), run.inside
        for _attempt in range(_ATTEMPTS):
            with databases.opened(file.path, self.clock) as database:
                self._tables(file, kind, database)
                partial = database.partial
            if not database.changed:
                break
            del run.places[kept[0] :]
            run.ties.drop(kept[1])
            run.inside = kept[2]
        else:
            raise Unchecked
        if partial:
            run.unread[Address(file.address)] = kind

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
        seen = {text.at for text in run.ties.texts if text.at.file == file.address} if inside is not None else set()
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
        self._whole_unit(lambda: found.append(bool(self.entries_to_read(text).parts)))
        return not found or found[0]

    def entries_to_read(self, text: Text) -> passages.View:
        """The entries that name a found place and hold no wording themselves."""
        unit = self.again(text.at, text.kind)
        view = passages.View()
        if unit is None or not unit.lines:
            return view
        words, first = self.places.words(unit.file), unit.at.line - 1
        for line, entry in passages.entries(unit, self._lines_that_tie(unit.whole)):
            pieces = list(unpack.texts(entry, unpack.Allowance(stop=self.clock)))
            if not any(passages.spans(piece, self.wordings) for piece in pieces) and not self.places.whose(
                unit.file, _names_memory(entry, words), words
            ):
                view.parts.append((f"line {line + first}", passages.readable(entry, self.wordings, full=True)[0]))
        return view

    def _lines_that_tie(self, whole: str) -> Iterator[int]:
        for number, line in enumerate(whole.split("\n"), 1):
            links = Links()
            for piece in unpack.texts(line, unpack.Allowance(stop=self.clock)):
                links.add(piece.text)
            if (links.ids or links.names) and self.run.ties.names_a_source(
                frozenset(map(mark, links.ids)), tuple(map(ends, links.names))
            ):
                yield number


def _names_memory(entry: str, words: folders.StoredWords | None) -> str:
    """The memory that one line of a shared log names; empty when it names none."""
    if words is None or not words.memory or not entry.startswith("{"):
        return ""
    return next((piece.text for piece in unpack.texts(entry, unpack.Allowance())
                 if piece.where is not None and piece.where.parent is None and piece.where.name == words.memory), "")


def _values(unit: Unit, name: str) -> Iterator[str]:
    """The values of one named field at the top of a document or row."""
    return (piece.text for piece in unit.pieces if piece.where is not None and piece.where.parent is None and piece.where.name == name)


def _never_text() -> frozenset[str]:
    from .. import media_types

    return media_types.AUDIO_EXTS | media_types.VIDEO_EXTS | media_types.IMAGE_EXTS | media_types.PDF_EXTS


def _beside_a_database(file: File) -> bool:
    for suffix in databases.SIDECARS:
        if file.rel.endswith(suffix):
            main = file.path.with_name(file.path.name.removesuffix(suffix))
            return main.is_file() and databases.may_be_database(main, main.stat().st_size)
    return False


def _by_lines(file: File, kind: str) -> bool:
    if kind == "page":
        return False
    return kind == "program log" or file.rel.endswith((".jsonl", ".log")) or folders.is_list(file)


def _opened(file: File):  # noqa: ANN202
    """The file for reading, or `Unchecked` when a link or a pipe has taken its place since it was listed."""
    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC", "O_BINARY"):  # nosemgrep: ep-word-set -- Names of `os`.
        flags |= getattr(os, name, 0)
    try:
        return os.fdopen(os.open(file.path, flags), "rb")
    except OSError:
        raise Unchecked from None
