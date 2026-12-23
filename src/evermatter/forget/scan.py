"""One file of the search: where a wording stands in it, its links, and whether it could be read."""

from __future__ import annotations

import hashlib
import os
import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from . import databases, folders, unpack
from .databases import Row
from .folders import File
from .letters import Wordings
from .ties import Links, Text, plain_name

#: A file up to this size is read as one text; a larger one in parts that end at a line break.
WINDOW_BYTES = 8 * 1024 * 1024
#: Bytes that are no text are searched up to this size; the rest of a larger file is not checked.
MAX_BINARY_BYTES = 64 * 1024 * 1024
#: A file that is no page is shown whole up to this many characters, else by its matching lines.
MAX_WHOLE_CHARS = 64 * 1024
#: The lines of one log that a reply shows, newest last.
MAX_SHOWN_LINES = 200
#: Shorter words stand in random bytes by chance.
LEAST_LETTERS_IN_BYTES = 4
_AROUND = 80
#: A shorter value stays visible beside what it holds as base64, because it can be a plain word.
_LEAST_PACKED_SHOWN = 64
#: Values that name something and say nothing: digests, references, paths, dates and numbers.
_NAMING_RE = re.compile(r"[0-9a-fA-F-]{16,}|[\w+.-]+:\S+|[^\n]*/[^\n/]*\.\w{1,6}|[\d\s:.,TZ+-]*|[\[\]{}]+")
_DIGEST_RE = re.compile(r"[0-9a-f]{40,}")

_HEADER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.DOTALL)
_TITLE_RE = re.compile(r"^title:[ \t]*(.+?)[ \t]*$", re.MULTILINE)
_HEX_DIGEST_RE = re.compile(r"[0-9a-f]{64}")


@dataclass(slots=True)
class Place:
    """One stored place that holds a wording."""

    file: File
    kind: str
    where: list[str]
    #: What is shown: the name of each field, empty for a file's own text, with its whole text.
    parts: list[tuple[str, str]]
    #: The number that shows later whether the place changed.
    check: str
    row: Row | None = None
    lines_not_shown: int = 0


@dataclass(slots=True)
class Reading:
    where: list[str] = field(default_factory=list)
    parts: list[tuple[str, str]] = field(default_factory=list)
    checked: hashlib._Hash = field(default_factory=hashlib.sha256)
    lines_not_shown: int = 0
    unread: bool = False


class Unchecked(Exception):
    """The file cannot be read."""


class Scan:
    """The state of one search over many files."""

    def __init__(self, wordings: Wordings, stop: Callable[[], bool]) -> None:
        self.wordings = wordings
        self.stop = stop
        self.places: list[Place] = []
        self.texts: list[Text] = []
        self.unchecked: Counter[str] = Counter()
        self.unchecked_paths: list[tuple[str, str]] = []
        self.files = 0
        #: Documents whose words are read out onto a page of their own.
        self._media: list[tuple[File, str]] = []
        self._read_out: set[str] = set()
        self._elsewhere: dict[str, tuple[File, str]] = {}

    def leave(self, file: File, kind: str) -> None:
        self.unchecked[kind] += 1
        self.unchecked_paths.append((file.folder.label, file.rel))

    def file(self, file: File) -> None:
        kind = "folder" if file.directory else folders.kind(file)
        named = self.wordings.in_name(file.path.name if "/" in file.rel else file.rel)
        if file.directory:
            if named:
                self._place(file, kind, ["folder name"], [], _digest(file.rel))
            return
        if _beside_a_database(file):
            return
        self.files += 1
        before = len(self.places)
        try:
            self._contents(file, kind, named)
        except (Unchecked, OSError):
            self.leave(file, kind)
        if named and not any(place.file is file for place in self.places[before:]):
            self._place(file, kind, ["file name"], [], _digest(f"{file.rel}\n{file.size}"))

    def finish(self) -> None:
        """Count the documents that no read-out text speaks for, once every page was read."""
        local = {file.rel for file, _kind in self._media}
        for file, kind in self._media:
            digest = _HEX_DIGEST_RE.search(file.path.name)
            if file.rel not in self._read_out and (digest is None or digest[0] not in self._read_out):
                self.leave(file, kind)
        for original, (page, kind) in self._elsewhere.items():
            if original not in local and not os.path.lexists(page.folder.path / original):
                self.unchecked[kind] += 1
                self.unchecked_paths.append((page.folder.label, original))

    def _place(
        self, file: File, kind: str, where: list[str], parts: list[tuple[str, str]], check: str,
        *, row: Row | None = None, lines_not_shown: int = 0,
    ) -> None:
        self.places.append(Place(file, kind, where, parts, check, row, lines_not_shown))

    def _contents(self, file: File, kind: str, named: bool) -> None:
        from .. import media_types

        if not file.regular:
            if not self._read_under_its_own_name(file):
                raise Unchecked
            return
        media = media_types.media_type_for(file.rel) if file.folder.memory else None
        document = f"{media} file"
        if media is not None and file.path.suffix.lower() in _never_text():
            # Its words are the text that was read out of it, which stands on its page.
            self._media.append((file, document))
            if named:
                self._text(file, document).found = True
            return
        if databases.may_be_database(file.path, file.size):
            try:
                self._database(file, kind)
                return
            except databases.NotADatabase:
                pass
            except databases.Unreadable:
                raise Unchecked from None
        if not file.size:
            self._text(file, kind)
            return
        text = self._text(file, kind)
        reading = self._read(file, kind, text)
        if media is not None and (media in media_types.DOC_READERS or reading.unread):
            self._media.append((file, document))
        elif reading.unread and not folders.rebuilt(file):
            self.leave(file, kind)
        if not text.lines and self.wordings.in_names(text.links.tails()):
            reading.where.append("a link")
        if reading.where:
            text.found = True
            where = [*(["file name"] if named else []), *reading.where]
            self._place(file, kind, where, reading.parts, reading.checked.hexdigest(),
                        lines_not_shown=reading.lines_not_shown)
        elif named:
            text.found = True
            self._place(file, kind, ["file name"], self.whole(file), reading.checked.hexdigest())

    def _read_under_its_own_name(self, file: File) -> bool:
        """Whether a link leads to a file or folder of the same searched folder, which is read there."""
        try:
            target = file.path.resolve(strict=True)
        except (OSError, RuntimeError):
            return False
        return target.is_relative_to(file.folder.path.resolve())

    def _text(self, file: File, kind: str, row: Row | None = None) -> Text:
        text = Text(file, kind, row=row, lines=row is None and _by_lines(file, kind))
        if row is None:
            text.names.add(plain_name(file.rel))
        if not folders.rebuilt(file):
            self.texts.append(text)
        return text

    # Files.

    def _read(self, file: File, kind: str, text: Text) -> Reading:
        reading = Reading()
        with _opened(file) as stream:
            data = stream.read(WINDOW_BYTES + 1)
            if len(data) <= WINDOW_BYTES:
                self._whole(data, file, kind, text, reading)
            elif unpack.decoded(data[: data.rfind(b"\n") + 1] or data) is None or b"\n" not in data:
                data += stream.read(MAX_BINARY_BYTES - len(data) + 1)
                if len(data) > MAX_BINARY_BYTES:
                    reading.unread = True
                self._whole(data[:MAX_BINARY_BYTES], file, kind, text, reading)
            else:
                text.lines = kind != "page"
                self._windows(stream, data, text, reading)
        return reading

    def _whole(self, data: bytes, file: File, kind: str, text: Text, reading: Reading) -> None:
        allowance = unpack.Allowance(stop=self.stop)
        pieces = list(unpack.pieces(data, allowance))
        reading.unread = reading.unread or allowance.cut or allowance.opaque
        self._note(file, pieces, text)
        whole = pieces[0].text if pieces and not pieces[0].where and not pieces[0].binary else ""
        parsed = any(piece.where and piece.line is None for piece in pieces)
        # A document that is written over several lines is one entry, wherever it is kept.
        text.lines = text.lines and bool(whole) and not (parsed and "\n" in whole.strip())
        if text.lines:
            self._lines(whole, pieces, 1, reading)
            return
        reading.where = _where(self._hits(pieces), pieces)
        reading.checked.update(data)
        if reading.where:
            reading.parts = [("", whole)] if kind == "page" and whole else self._parts(pieces)

    def _windows(self, stream, data: bytes, text: Text, reading: Reading) -> None:  # noqa: ANN001
        first = 1
        while data:
            if self.stop():
                raise Unchecked
            end = data.rfind(b"\n") + 1 or len(data)
            window, rest = data[:end], data[end:]
            allowance = unpack.Allowance(stop=self.stop)
            pieces = list(unpack.pieces(window, allowance))
            reading.unread = reading.unread or allowance.cut or allowance.opaque
            self._note(text.file, pieces, text)
            self._lines(pieces[0].text, pieces, first, reading)
            first += window.count(b"\n")
            more = stream.read(WINDOW_BYTES)
            data = rest + more

    def _lines(self, whole: str, pieces: list[unpack.Piece], first: int, reading: Reading) -> None:
        """Keep the lines of a file of many entries that hold a wording."""
        numbers: set[int] = set()
        for piece in pieces:
            for start, end in self._spans(piece):
                inside = piece.where and piece.line is None
                numbers.update((1,) if inside else range(start, end + 1) if piece.line is None else (piece.line,))
        if self.wordings.differ_in_names:
            numbers.update(number for number, line in enumerate(whole.split("\n"), 1) if self._link_holds(line))
        self.keep_lines(whole, numbers, first, reading)

    @staticmethod
    def keep_lines(whole: str, numbers: Iterable[int], first: int, reading: Reading) -> None:
        """Keep each line, or in an activity log the whole entry that the line belongs to."""
        lines = whole.split("\n")
        starts = [number for number, line in enumerate(lines, 1) if line.startswith("## [")]
        kept = 0
        for number in sorted(numbers):
            reading.where.append(f"line {number + first - 1}")
            if number <= kept:
                continue
            start, kept = number, number
            if (entry := bisect_right(starts, number)):
                start = starts[entry - 1]
                kept = starts[entry] - 1 if entry < len(starts) else len(lines)
            text = "\n".join(lines[start - 1 : kept]).rstrip()
            reading.parts.append((f"line {start + first - 1}", text))
            reading.checked.update(text.encode("utf-8", "surrogatepass") + b"\n")
        if (over := len(reading.parts) - MAX_SHOWN_LINES) > 0:
            reading.lines_not_shown += over
            del reading.parts[:over]

    def _link_holds(self, text: str) -> bool:
        links = Links()
        links.add(text)
        return self.wordings.in_names(links.tails())

    def _spans(self, piece: unpack.Piece) -> set[tuple[int, int]]:
        return self.wordings.spans(piece.text, least_letters=LEAST_LETTERS_IN_BYTES if piece.binary else 0)

    def _hits(self, pieces: list[unpack.Piece]) -> list[tuple[unpack.Piece, int]]:
        return [(piece, start) for piece in pieces for start, _end in sorted(self._spans(piece))]

    def _note(self, file: File, pieces: Iterable[unpack.Piece], text: Text) -> None:
        """Remember what the texts link to and which page they are."""
        for piece in pieces:
            if piece.binary:
                continue
            text.links.add(piece.text)
            if (header := _HEADER_RE.match(piece.text)) is not None:
                self._header(file, piece, header[1], text)

    def _header(self, file: File, piece: unpack.Piece, header: str, text: Text) -> None:
        from .. import memory_refs, originals

        identities = [line.partition(":") for line in header.splitlines() if line.startswith(memory_refs.IDENTITY_KEYS)]
        text.ids.update(
            identity for _key, _colon, value in identities
            if (identity := memory_refs.normalize_id(value.strip().strip("\"'"))) is not None
        )
        if (title := _TITLE_RE.search(header)) is not None:
            text.names.add(plain_name(title[1].strip("\"'")).replace("/", " "))
        if not piece.where and file.folder.memory and any(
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
        if preserve.extracted_text(page).replace(extract.NO_TEXT_DETECTED, "").strip():
            self._read_out.add(original)
            if (binding := originals.binary_binding(fields)) is not None:
                self._read_out.add(binding.sha256)
        if originals.stored_reference(fields.get("stored_object")) is not None:
            media = media_types.media_type_for(original)
            self._elsewhere[original] = (file, folders.UNKNOWN if media is None else f"{media} file")

    # What is shown.

    def whole(self, file: File) -> list[tuple[str, str]]:
        """The text of a file that is read whole, as a reply shows it."""
        with _opened(file) as stream:
            data = stream.read(WINDOW_BYTES)
        pieces = list(unpack.pieces(data, unpack.Allowance()))
        if folders.kind(file) == "page" and pieces and not pieces[0].where and not pieces[0].binary:
            return [("", pieces[0].text)]
        return self._parts(pieces, all_parts=True)

    def row(self, row: Row) -> list[tuple[str, str]]:
        return self._parts(_row_pieces(row, unpack.Allowance()), all_parts=True, of_row=True)

    def tied_lines(self, file: File, tied: Callable[[Links], bool]) -> Reading:
        """The entries of a log that `tied` accepts and that hold no wording themselves."""
        reading, first = Reading(), 1
        with _opened(file) as stream:
            data = stream.read(WINDOW_BYTES)
            while data and not self.stop():
                end = data.rfind(b"\n") + 1 or len(data)
                whole = data[:end].decode("utf-8", "replace")
                entries = Reading()
                self.keep_lines(whole, self._lines_where(whole, tied), first, entries)
                for label, text in entries.parts:
                    if not any(self.wordings.lines(piece.text) for piece in unpack.texts(text, unpack.Allowance())):
                        reading.parts.append((label, text))
                reading.lines_not_shown += entries.lines_not_shown
                first += whole.count("\n")
                data = data[end:] + stream.read(WINDOW_BYTES)
        return reading

    @staticmethod
    def _lines_where(whole: str, tied: Callable[[Links], bool]) -> Iterator[int]:
        for number, line in enumerate(whole.split("\n"), 1):
            links = Links()
            for piece in unpack.texts(line, unpack.Allowance()):
                links.add(piece.text)
            if (links.ids or links.names) and tied(links):
                yield number

    def _parts(
        self, pieces: list[unpack.Piece], *, all_parts: bool = False, of_row: bool = False,
    ) -> list[tuple[str, str]]:
        """The fields of a file or row with their texts: all of them, or in a large one those that hold a wording."""
        texts: dict[str, unpack.Piece] = {}
        for piece in pieces:
            texts.setdefault(piece.where, piece)
        # What was opened is shown opened, and the packed or written form of it only where it was not.
        for where in _written_forms(texts):
            del texts[where]
        if not all_parts and sum(len(piece.text) for piece in texts.values()) > MAX_WHOLE_CHARS:
            texts = {where: piece for where, piece in texts.items() if self._spans(piece)}
        if of_row:
            # The digests of a row say nothing to a person. One that holds a wording stays.
            texts = {where: piece for where, piece in texts.items()
                     if _DIGEST_RE.fullmatch(piece.text) is None or self._spans(piece)}
        return [(where, self._shown(piece)) for where, piece in texts.items()]

    def _shown(self, piece: unpack.Piece) -> str:
        if not piece.binary and (len(piece.text) <= MAX_WHOLE_CHARS or _HEADER_RE.match(piece.text)):
            return piece.text
        lines = piece.text.split("\n")
        shown = []
        for number in sorted({start for start, _end in self._spans(piece)})[:MAX_SHOWN_LINES]:
            line = " ".join(lines[number - 1 : number + 1])
            shown.extend(self._around(line) if len(line) > MAX_WHOLE_CHARS or piece.binary else [line])
        return "\n".join(shown)

    def _around(self, line: str) -> Iterator[str]:
        """The words beside each wording in a line that is too long or too mixed to show."""
        step = MAX_WHOLE_CHARS // 64
        for start in range(0, len(line), step):
            part = line[max(0, start - _AROUND) : start + step + _AROUND]
            if self.wordings.lines(part):
                yield "".join(character if character.isprintable() else " " for character in part).replace("\ufffd", " ")

    # Databases.

    def _database(self, file: File, kind: str) -> None:
        contents = databases.read(file.path, self.stop)
        unread = bool(contents.partial)
        # A store that holds the pages itself lists the search tables that it derives from them and may drop.
        derived = {row.cells.get("name") for row in contents.rows if row.table == "store_mode_objects"}
        declared = {row.key[1]: row.cells["sql"] for row in contents.rows if row.table == "sqlite_master"}
        whole = folders.rebuilt(file)
        for row in contents.rows:
            if self.stop():
                unread = True
                break
            rebuilt = whole or row.table in derived
            allowance = unpack.Allowance(stop=self.stop)
            pieces = _row_pieces(row, allowance)
            unread = unread or allowance.cut or (allowance.opaque and not rebuilt)
            text = Text(file, kind, row=row) if rebuilt else self._text(file, kind, row)
            if not rebuilt:
                self._note(file, pieces, text)
                text.silent = not _says_something(pieces, str(declared.get(row.table, "")))
                for name in row.names:
                    identity = name if not name.lower().endswith(".md") else None
                    text.ids.update({identity} if identity else ())
                    text.names.update(() if identity else {plain_name(name)})
            where = _where(self._hits(pieces), pieces)
            if self.wordings.in_names(text.links.tails()):
                where.append("a link")
            if where:
                text.found = True
                check = hashlib.sha256(repr((row.table, row.key, sorted(row.cells.items()))).encode("utf-8", "replace"))
                self._place(file, kind, where, self._parts(pieces, of_row=True), check.hexdigest(), row=row)
        if unread:
            self.leave(file, kind)


def _never_text() -> frozenset[str]:
    from .. import media_types

    return media_types.AUDIO_EXTS | media_types.VIDEO_EXTS | media_types.IMAGE_EXTS | media_types.PDF_EXTS


def _row_pieces(row: Row, allowance: unpack.Allowance) -> list[unpack.Piece]:
    pieces: list[unpack.Piece] = []
    for column, value in row.cells.items():
        read = unpack.texts if isinstance(value, str) else unpack.pieces
        pieces.extend(read(value, allowance, column, 1))
    return pieces


def _says_something(pieces: list[unpack.Piece], declaration: str) -> bool:
    """Whether a row holds more than names, numbers and the choices that its own table declares."""
    texts = {piece.where: piece for piece in reversed(pieces)}
    written = _written_forms(texts)
    return any(
        where not in written and not piece.binary and _NAMING_RE.fullmatch(piece.text) is None
        and f"'{piece.text}'" not in declaration
        for where, piece in texts.items()
    )


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


def _beside_a_database(file: File) -> bool:
    for suffix in databases.SIDECARS:
        if file.rel.endswith(suffix):
            main = file.path.with_name(file.path.name.removesuffix(suffix))
            return main.is_file() and databases.may_be_database(main, main.stat().st_size)
    return False


def _by_lines(file: File, kind: str) -> bool:
    if kind == "page":
        return False
    return file.folder.lines or file.rel.endswith((".jsonl", ".log")) or folders.is_list(file)


def _written_forms(texts: Mapping[str, unpack.Piece]) -> set[str]:
    """The names among `texts` whose own text is the JSON or base64 form of others of them."""
    forms = set()
    for where, piece in texts.items():
        first = piece.text.lstrip()[:1]
        if first in ("{", "[", '"') and any(
            other != where and (where == "" or other.startswith((f"{where} ", f"{where},"))) for other in texts
        ) or (len(piece.text) >= _LEAST_PACKED_SHOWN and " " not in piece.text and unpack.packed_label(where) in texts):
            forms.add(where)
    return forms


def _where(hits: list[tuple[unpack.Piece, int]], pieces: list[unpack.Piece]) -> list[str]:
    """The labels of the hits, each once. A field names a place better than the file's own line."""
    texts: dict[str, unpack.Piece] = {}
    for piece, _line in hits:
        texts.setdefault(piece.where, piece)
    written = _written_forms(texts)
    labels = []
    for piece, line in hits:
        if piece.where in written:
            continue
        if piece.binary:
            labels.append(piece.where or "bytes that are no text")
        elif piece.line is None and not piece.where:
            labels.append(f"line {line}")
        else:
            label = piece.where if piece.line is None or pieces[0].where else f"{piece.where} in line {piece.line}"
            labels.append(f"{label}, line {line}" if "\n" in piece.text else label)
    return list(dict.fromkeys(labels))


def _opened(file: File):  # noqa: ANN202
    """The file for reading, or `Unchecked` when a link or a pipe has taken its place since it was listed."""
    flags = os.O_RDONLY
    for name in ("O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC", "O_BINARY"):  # nosemgrep: ep-word-set -- Names of `os`.
        flags |= getattr(os, name, 0)
    try:
        return os.fdopen(os.open(file.path, flags), "rb")
    except OSError:
        raise Unchecked from None
