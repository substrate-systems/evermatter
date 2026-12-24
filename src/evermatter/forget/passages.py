"""What a reply shows of one stored text: the words with what stands around them, and what else the text says."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from . import unpack
from .databases import Row
from .folders import SECRET, UNKNOWN, Address, File
from .letters import Wordings, fold
from .ties import mark
from .unpack import Piece

#: An export up to this size is shown whole, and a longer paragraph by what stands around the words.
ENTRY_CHARS = 4000
_ENTRY_FIELDS = 100
_AROUND_CHARS = 400
_MAX_AROUND = 20
#: Shorter words stand in random bytes by chance.
_LEAST_LETTERS_IN_BYTES = 4
_NAMED_CHARS = 400
_LINK_CHARS = 500

HEADER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---", re.DOTALL)
TITLE_RE = re.compile(r"^title:([^\n]*)", re.MULTILINE)
#: Values that name something and say nothing: digests, references, paths, dates and numbers.
_NAMING_RE = re.compile(r"[0-9a-fA-F-]{16,}|[\w+.-]+:\S+|[^\n]*/[^\n/]*\.\w{1,6}|[\d\s:.,TZ+-]*|[\[\]{}]+")

_DIGEST_RE = re.compile(r"[0-9a-f]{40,}")
_WIDE_RE = re.compile(r"\s{2,}")
#: A line of a packed part that goes on in the next line.
_WRAPPED_RE = re.compile(r"\s*[A-Za-z0-9+/_-]{40,}\r?")

Hits = list[tuple[Piece, list[tuple[int, int]]]]


@dataclass(slots=True)
class Unit:
    """One text of the search as it was read: a file, a part of a long one, or one row of a database."""

    file: File
    kind: str
    at: Address
    pieces: list[Piece]
    #: The number that shows later whether the text changed.
    check: str
    #: Many entries, each on lines of its own.
    lines: bool = False
    row: Row | None = None
    #: What the database says of the page or collection of the row, asked for only while a folder is closed.
    looked_up: tuple[str, ...] = ()
    unread: bool = False
    #: Where the next part of a long file starts.
    next: Address | None = None

    @property
    def page(self) -> bool:
        return self.kind == "page" and self.row is None and not self.lines and bool(self.whole)

    @property
    def whole(self) -> str:
        """The text of the file itself."""
        first = self.pieces[0] if self.pieces else None
        return first.text if first is not None and first.where is None and not first.binary else ""

    @property
    def export(self) -> bool:
        """A file that nobody but its maker knows: what holds the words is shown, and the rest of it is not read."""
        from .folders import MEMORY

        return self.row is None and self.file.folder.role == MEMORY and (
            self.kind == UNKNOWN or self.kind.endswith(" file"))


@dataclass(slots=True)
class View:
    where: list[str] = field(default_factory=list)
    #: Each shown text with the name of its field or its line.
    parts: list[tuple[str, str]] = field(default_factory=list)
    #: Paragraphs that are shown whole.
    shown: set[int] = field(default_factory=set)
    #: Some of the text is not in `parts`.
    more: bool = False
    #: Why nothing is shown, and why other entries of the same part of a log are not.
    hidden: str = ""
    withheld: str = ""
    #: The check number of the shown entries of a log.
    check: str = ""

    @property
    def text(self) -> str:
        return "\n".join(labelled(where, text) for where, text in self.parts)


def labelled(where: object, text: str) -> str:
    """A text under the name of its field. With a colon behind it, the name would read as the scheme of an address, and
    the filter that every reply passes would then drop the whole text for one key in it."""
    return f"[{where}] {text}" if where else text


def identities(header: str) -> set[str]:
    """The ids that a page's header gives."""
    from .. import memory_refs

    named = (line.partition(":")[2].strip().strip("\"'") for line in header.splitlines()
             if line.startswith(memory_refs.IDENTITY_KEYS))
    return {identity for value in named if (identity := memory_refs.normalize_id(value)) is not None}


def spans(piece: Piece, wordings: Wordings, over: int = 0) -> set[tuple[int, int]]:
    """The lines of each wording in a text, without what ends in the first `over` lines: the part before has those."""
    if piece.where is not None and piece.line is not None and piece.line <= over:
        return set()
    found = wordings.spans(piece.text, least_letters=_LEAST_LETTERS_IN_BYTES if piece.binary else 0)
    return {span for span in found if span[1] > over} if over and piece.where is None else found


def hits(pieces: Iterable[Piece], wordings: Wordings, over: int = 0) -> Hits:
    """The texts that hold a wording, with the lines. What was opened stands for its packed or written form."""
    found: list[tuple[Piece, list[tuple[int, int]]]] = []
    around: list[int] = []
    superseded: set[int] = set()
    for piece in pieces:
        while around and found[around[-1]][0].depth >= piece.depth:
            around.pop()
        lines = spans(piece, wordings, over)
        if piece.variant and around:
            lines -= set(found[around[-1]][1])
        if lines:
            superseded.update(number for number in around if found[number][0].opened)
        around.append(len(found))
        found.append((piece, sorted(lines)))
    return [hit for number, hit in enumerate(found) if hit[1] and number not in superseded]


def view(unit: Unit, wordings: Wordings, found: Hits, *, secrets: bool, full: bool = False) -> View:
    """What is shown of a page, a version, a row or an export that holds a wording."""
    shown = View()
    for piece, lines in found:
        shown.where.extend(_labels(unit, piece, lines))
    shown.where = list(dict.fromkeys(shown.where))
    if secrets and (kept := [hit for hit in found if _showable(hit[0], secrets)]) != found:
        found = kept
        if not found:
            return View(hidden=SECRET)
    if unit.page:
        shown.parts = [("", unit.whole)]
        found = [hit for hit in found if hit[0] is not unit.pieces[0]]
        if spans(unit.pieces[0], wordings):
            return shown
    texts = [piece for piece in unit.pieces if _says(piece, secrets)]
    small = unit.export and found and len(texts) <= _ENTRY_FIELDS and sum(
        len(piece.text) + len(str(piece.where or "")) for piece in texts) <= ENTRY_CHARS
    if full or small:
        shown.parts += [(str(piece.where or ""), piece.text) for piece in texts]
        # Where only the written form holds the words, as with two values of one line, it is shown too.
        texts_shown = set(map(id, texts))
        found = [hit for hit in found if id(hit[0]) not in texts_shown]
    for piece, lines in found:
        _passages(piece, lines, wordings, shown)
    return shown


def _says(piece: Piece, secrets: bool) -> bool:
    return not (piece.opened or piece.variant or piece.binary) and _showable(piece, secrets) and not _is_name(piece)


def _is_name(piece: Piece) -> bool:
    return piece.where is not None and piece.where.name == unpack.FIELD_NAME


def _showable(piece: Piece, secrets: bool) -> bool:
    """In a store with secrets, only a text of its own field: a written form can hold a secret as well."""
    return not piece.secret and not (secrets and (piece.opened or piece.binary))


def _labels(unit: Unit, piece: Piece, lines: list[tuple[int, int]]) -> Iterator[str]:
    label = str(piece.where or "")
    for line, _last in lines:
        if piece.binary:
            yield label or "bytes that are no text"
        elif not label:
            yield f"line {line}"
        else:
            place = label if piece.line is None or unit.row is not None else f"{label} in line {piece.line}"
            yield f"{place}, line {line}" if "\n" in piece.text else place


def _passages(piece: Piece, lines: list[tuple[int, int]], wordings: Wordings, shown: View) -> None:
    """The paragraphs that hold the words, or of a long one what stands around them."""
    found: list[list[str]] = []
    number = until = 0
    for first, last, text in paragraphs(piece.text):
        # Words with an empty line between them stand in two paragraphs, which are then shown as one.
        goes_on, begins = until >= first, number < len(lines) and lines[number][0] <= last
        while number < len(lines) and lines[number][0] <= last:
            until, number = max(until, lines[number][1]), number + 1
        if goes_on:
            found[-1].append(text)
        elif begins:
            found.append([text])
        elif number == len(lines):
            break
    texts: list[str] = []
    for held in found:
        text = "\n\n".join(held)
        if len(text) <= ENTRY_CHARS and not piece.binary:
            shown.shown.update(map(said, held))
            texts.append(text)
        else:
            texts.extend(around(text, wordings))
    if texts:
        shown.parts.append((str(piece.where or ""), "\n[…]\n".join(texts)))
    shown.more = True


def around(text: str, wordings: Wordings) -> list[str]:
    """What stands beside each wording in a text that is too long or too mixed to show."""
    # In the form that is compared, or an accent on its own and a wide gap make the words longer than is looked at.
    text = _WIDE_RE.sub(lambda gap: "\n" if "\n" in gap[0] else " ", unicodedata.normalize("NFC", text))
    beside = wordings.longest + 80

    def near(start: int, reach: int) -> str:
        return text[max(0, start - reach) : start + _AROUND_CHARS + reach]

    ranges: list[list[int]] = []
    for count, start in enumerate(
        start for start in range(0, len(text), _AROUND_CHARS)
        # What makes a link of the words can begin further away than what is shown.
        if wordings.lines(near(start, beside)) or (wordings.differ_in_names and wordings.lines(
            near(start, beside), names=True) and wordings.lines(near(start, _LINK_CHARS)))
    ):
        if count == _MAX_AROUND:
            break
        if ranges and start - beside <= ranges[-1][1]:
            ranges[-1][1] = start + _AROUND_CHARS + beside
        else:
            ranges.append([max(0, start - beside), start + _AROUND_CHARS + beside])
    return ["".join(sign if sign.isprintable() or sign == "\n" else " " for sign in text[start:end]).replace("\ufffd", " ")
            for start, end in ranges]


def paragraphs(text: str) -> Iterator[tuple[int, int, str]]:
    """The paragraphs of a text with their first and last line. Each field of a page's header is one of its own."""
    lines = text.split("\n")
    header = HEADER_RE.match(text)
    fields = 0 if header is None else header[0].count("\n") + 1
    start = None
    for number, line in enumerate(lines, 1):
        if number <= fields or not line.strip():
            if start is not None:
                yield start, number - 1, "\n".join(lines[start - 1 : number - 1])
                start = None
            if line.strip():
                yield number, number, line
        elif start is None:
            start = number
    if start is not None:
        yield start, len(lines), "\n".join(lines[start - 1 :])


def said(paragraph: str) -> int:
    """What a paragraph says, whatever its line breaks."""
    return mark(" ".join(fold(paragraph).split()))


def sayings(unit: Unit, *, secrets: bool) -> Iterator[tuple[Piece, str]]:
    """Every paragraph of a text that says something: more than names, numbers and the choices that its table declares."""
    declaration = unit.row.table.declaration if unit.row is not None else ""
    for piece in unit.pieces:
        if not _says(piece, secrets):
            continue
        for _first, _last, text in paragraphs(piece.text):
            value = text.partition(": ")[2] or text if HEADER_RE.match(piece.text) else text
            value = value.strip().strip("\"'")
            if len(value) <= _NAMED_CHARS and (
                _NAMING_RE.fullmatch(value) or f"'{value}'" in declaration or (unit.row is None and " " not in value)
            ):
                continue
            yield piece, text


# Files of many entries.


def lines_with(unit: Unit, wordings: Wordings) -> set[int]:
    """The lines of a file of many entries that hold a wording, counted from the first of this part."""
    numbers: set[int] = set()
    lines, over = unit.whole.split("\n"), unit.at.over
    # A packed part that goes on beyond those lines was seen by the part before only to its end.
    wrapped = over
    while wrapped and _WRAPPED_RE.fullmatch(lines[wrapped - 1]):
        wrapped -= 1
    for piece in unit.pieces:
        for start, end in spans(piece, wordings, over if piece.line is None else wrapped):
            inside = piece.where is not None and piece.line is None
            numbers.update((1,) if inside else range(start, end + 1) if piece.line is None else (piece.line,))
    return numbers


def entries(unit: Unit, numbers: Iterable[int]) -> Iterator[tuple[int, str]]:
    """The first line and the text of each entry that one of the lines belongs to. In an activity log it has several lines."""
    lines = unit.whole.split("\n")
    starts = [number for number, line in enumerate(lines, 1) if line.startswith("## [")]
    kept = 0
    for number in sorted(numbers):
        if number <= kept:
            continue
        start, kept = number, number
        if (entry := bisect_right(starts, number)):
            start = starts[entry - 1]
            kept = starts[entry] - 1 if entry < len(starts) else len(lines)
        yield start, "\n".join(lines[start - 1 : kept]).rstrip()


def readable(text: str, pieces: list[Piece], wordings: Wordings, *, full: bool) -> str:
    """One entry as a person reads it, its fields by name, without its keys."""
    kept = any(piece.secret for piece in pieces)
    if pieces[0].opened:
        text = "\n".join(labelled(piece.where, piece.text) for piece in pieces if _says(piece, False)) or ("" if kept else text)
    if not wordings.lines(text) and (found := hits([piece for piece in pieces if _showable(piece, kept)], wordings)):
        text = found[0][0].text
    if full or len(text) <= ENTRY_CHARS:
        return text
    return "\n[…]\n".join(around(text, wordings)) or text[:ENTRY_CHARS]


def check_of(*parts: object) -> str:
    checked = hashlib.sha256()
    for part in parts:
        checked.update(part if isinstance(part, bytes) else repr(part).encode("utf-8", "replace"))
    return checked.hexdigest()


def all_of(unit: Unit, *, secrets: bool, only: frozenset[int] | None = None) -> str:
    """A text to read, or those of its paragraphs that `only` names. Digests say nothing to a person."""
    shown = View()
    if only is None:
        shown.parts = [(str(piece.where or ""), piece.text) for piece in unit.pieces
                       if _says(piece, secrets) and not _DIGEST_RE.fullmatch(piece.text)]
        return shown.text
    texts: dict[int, tuple[Piece, list[str]]] = {}
    left = set(only)
    for piece, text in sayings(unit, secrets=secrets):
        if said(text) in left:
            left.discard(said(text))
            texts.setdefault(id(piece), (piece, []))[1].append(text)
    shown.parts = [(str(piece.where or ""), "\n\n".join(paragraphs_)) for piece, paragraphs_ in texts.values()]
    return shown.text
