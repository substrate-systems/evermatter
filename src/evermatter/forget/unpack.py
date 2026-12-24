"""Stored bytes as texts to compare: JSON, base64, gzip and stored replies are opened, within fixed bounds.

Nothing here runs a stored object. What a bound leaves out is recorded on the `Allowance`,
so that the search counts the file as not checked instead of free of the words.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import io
import json
import pickle
import pickletools
import re
import zlib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from urllib.parse import unquote

from ..stored_words import secret_names

#: The bounds of one file or one stored value. They are far above what the program writes itself.
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 50_000
MAX_DEPTH = 6
#: What a reader may make of one file: values, names, and each step of a stored object. A step can take one byte in a
#: file and a hundred in memory, so the bytes alone say nothing of the cost.
MAX_OBJECTS = 250_000
#: JSON up to this size is parsed, which names the field that holds the words. A larger one is read as text, and so is
#: one of more values than `MAX_OBJECTS`.
MAX_JSON_BYTES = 8 * 1024 * 1024
#: Bytes shorter than this that nothing opens are taken for a word or a key, not for an unread document.
OPAQUE_BYTES = 256
#: A long word can read as base64 of so few bytes that they look like letters of an old encoding by chance.
_LEAST_OLD_BYTES = 24
_STEP_BYTES = 64 * 1024
#: Four letters of base64 hold three signs, and most short words read as base64 of something.
_LEAST_BASE64 = 8
#: Numbers belong to what a reply shows of an entry. A longer list of them is measured data.
_MOST_SHOWN_NUMBERS = 100
#: Loops over data look at the stop once in so many rounds.
ROUNDS = 1024
#: Stands in place of a field name where the name itself is the text.
FIELD_NAME = "name of a field"
_LABEL_NAMES = 6
_LABEL_CHARS = 80

_FOLDED_RE = re.compile(r"\\\r?\n[ \t]*+(\\ )?(\S*+)")
_ESCAPE_RE = re.compile(r'\\(?:(["\\/])|([abefnrtv0N_LP ])|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|U([0-9a-fA-F]{8}))')
_PERCENT_RE = re.compile(r"%[0-9a-fA-F]{2}")
_SURROGATE_RE = re.compile("[\ud800-\udfff]")
_CONTROL_RE = re.compile("[\x00-\x08\x0e-\x1a\x1c-\x1f]")
_LETTERS_RE = re.compile(r"[^\W\d_]{4}")
_CONTROL_BYTES_RE = re.compile(rb"[\x00-\x08\x0e-\x1f\x7f]")
_PLAIN_BYTES_RE = re.compile(rb"[\t\n\r\x20-\x7e]+")
# A run starts only where no run stands before it, so a long run is read once and not from each of its letters.
_BASE64_RUN_RE = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{12,}+={0,2}")
#: A line of nothing but such letters, as it stands in a header, a mail or a program: indented, quoted or with a comma.
_BASE64_LINE_RE = re.compile(r"^[ \t>\"']*+([A-Za-z0-9+/_-]{4,}+={0,2})[ \t\r\"',\\]*+$", re.MULTILINE)
_BASE64_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/_-"
#: Lines this wide are written by a packer. Shorter ones of one length can also be a list of codes.
_PACKED_WIDTH = 40
_HEX_RE = re.compile(r"[0-9a-fA-F-]+")
#: How packed or encrypted bytes begin that nothing here opens: bzip2, xz, zstd, lz4, zip, 7z.
_PACKED_MARKS = (b"BZh", b"\xfd7zXZ", b"\x28\xb5\x2f\xfd", b"\x04\x22\x4d\x18", b"PK\x03\x04", b"7z\xbc\xaf")


class Stopped(Exception):
    """The search has to end before this text is read."""


@dataclass(slots=True)
class Allowance:
    """What one file may still cost, and what was left unread because of it."""

    unpacked: int = MAX_UNPACKED_BYTES
    members: int = MAX_MEMBERS
    objects: int = MAX_OBJECTS
    #: A bound stopped the reading.
    cut: bool = False
    #: Bytes were met that are no text and that nothing here opens.
    opaque: bool = False
    #: Says that the whole search has to end.
    stop: Callable[[], bool] = bool
    #: Names of fields whose values are compared and never shown.
    secrets: frozenset[str] = field(default_factory=secret_names)

    def look(self) -> None:
        if self.stop():
            raise Stopped

    def take(self, size: int) -> bool:
        self.look()
        self.unpacked -= size
        self.members -= 1
        self.cut = self.cut or self.unpacked < 0 or self.members < 0
        return not self.cut

    def count(self, objects: int = 1) -> bool:
        """Charge values before a reader makes them. Without room for them nothing more of the file is read."""
        if self.objects // ROUNDS != (self.objects - objects) // ROUNDS:
            self.look()
        self.objects -= objects
        self.cut = self.cut or self.objects < 0
        return self.objects >= 0


@dataclass(frozen=True, slots=True, eq=False)
class Field:
    """The name of a field inside the field `parent`. It is written out only for a reply, so depth costs nothing."""

    name: str
    parent: Field | None = None

    def __str__(self) -> str:
        names: list[str] = []
        field: Field | None = self
        while field is not None and len(names) < _LABEL_NAMES:
            names.append(field.name if len(field.name) <= _LABEL_CHARS else field.name[:_LABEL_CHARS] + "…")
            field = field.parent
        label = names.pop() if field is None else f"… > {names.pop()}"
        for name in reversed(names):
            # An entry of a list and a packed part are told by a number or a comma.
            label += name if name.startswith((" ", ",")) else f" > {name}"
        return label


@dataclass(frozen=True, slots=True, eq=False)
class Piece:
    text: str
    #: The field or packed part that holds the text; None for the text of the file itself.
    where: Field | None = None
    #: The line of the file on which a packed part stands; None when the lines of `text` are the file's own.
    line: int | None = None
    #: Bytes that are no text, decoded only so that long wordings can be looked for in them.
    binary: bool = False
    #: How deep the text is packed. The pieces inside this one follow it and are deeper.
    depth: int = 0
    #: The text is the packed or written form of the pieces that follow.
    opened: bool = False
    #: The text before this one with its escapes written out, line for line.
    variant: bool = False
    secret: bool = False


class _Pairs(list):  # type: ignore[type-arg]
    """The names and values of one object, also those that the object gives twice."""

    __slots__ = ()

    def __setitem__(self, name: object, value: object) -> None:  # type: ignore[override]
        super().append((name, value))

    def append(self, value: object) -> None:
        """A damaged stream can add to an object as to a list."""
        super().append(("", value))

    def extend(self, values: Iterable[object]) -> None:
        super().extend(("", value) for value in values)


#: The marks that begin a text of several bytes for each letter. The one of UTF-32 begins like the one of UTF-16.
_MARKS = (
    (codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"), (b"", "utf-8"),
)


def decoded(data: bytes) -> str | None:
    """`data` as text, or None when it is none."""
    for mark, encoding in _MARKS:
        if data.startswith(mark):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                continue
    return None


def _is_marked(data: bytes) -> bool:
    return any(data.startswith(mark) for mark, _encoding in _MARKS[1:-1])


_GZIP = b"\x1f\x8b"


def _starts_a_pickle(data: bytes) -> bool:
    return data[:1] == b"\x80" and data[1:2] != b"" and data[1] <= pickle.HIGHEST_PROTOCOL


def _starts_zlib(data: bytes) -> bool:
    return data[:1] == b"\x78" and len(data) > 2 and int.from_bytes(data[:2], "big") % 31 == 0


def _in_two_bytes(data: bytes) -> str | None:
    """Text with two bytes for each letter and no mark in front, or None. Its zero bytes stand beside plain letters,
    and whether at even or odd places says the order."""
    if not (zeros := data.count(0)) or _is_marked(data):
        return None
    whole = data[: len(data) // 2 * 2]
    first = whole[::2].count(0)
    if 16 * zeros < len(whole) or min(first, zeros - first) * 8 > zeros:
        return None
    try:
        text = whole.decode("utf-16-be" if first * 2 > zeros else "utf-16-le")
    except UnicodeDecodeError:
        return None
    return None if not text or _CONTROL_RE.search(text) else text


def pieces(
    data: bytes, allowance: Allowance, where: Field | None = None, line: int | None = None, depth: int = 0,
    secret: bool = False,
) -> Iterator[Piece]:
    """Every text in `data`, packed ones included, until the allowance is spent."""
    if data.startswith(_GZIP):
        yield from _inflated(data, allowance, where, line, depth, secret)
        return
    if _starts_a_pickle(data):
        yield from _stored_object(data, allowance, where, line, depth, secret)
        return
    text, two_bytes = decoded(data), _in_two_bytes(data)
    if _starts_zlib(data) and (text is None or _CONTROL_RE.search(text)):
        yield from _inflated(data, allowance, where, line, depth, secret)
    elif two_bytes is not None:
        # The order of the bytes is a guess, so they are also searched as they are and count as no text.
        yield from texts(two_bytes, allowance, where, line, depth, secret)
        yield from _as_bytes(data, allowance, where, line, depth, secret)
    elif text is None:
        yield from _as_bytes(data, allowance, where, line, depth, secret)
    else:
        if len(data) <= 4 * data.count(0) and data.strip(b"\0") and not _is_marked(data):
            # It decodes, and between so many zero bytes no word can be found.
            allowance.opaque = True
        yield from texts(text, allowance, where, line, depth, secret)


def texts(
    text: str, allowance: Allowance, where: Field | None = None, line: int | None = None, depth: int = 0,
    secret: bool = False,
) -> Iterator[Piece]:
    """`text` itself, then every text that is written or packed inside it."""
    allowance.look()
    if depth >= MAX_DEPTH:
        yield Piece(text, where, line, depth=depth, secret=secret)
        allowance.cut = allowance.cut or _ESCAPE_RE.search(text) is not None or _packed_whole(text) is not None
        return
    document = _document(text)
    packed = _packed_whole(text) if document is None else None
    # A short word can look like packed bytes by chance, so it stays a text of its own.
    opened = document is not None or (packed is not None and _surely_packed(packed))
    yield Piece(text, where, line, depth=depth, opened=opened, secret=secret)
    if document is not None:
        yield from _leaves(document, allowance, where, line, depth, secret)
        return
    # An escaped line break becomes a space, which compares as equal and keeps the lines of the file countable.
    if (plain := _unquoted(_unescaped(_undoubled(text)))) != text:
        if allowance.take(len(plain)):
            for number, piece in enumerate(texts(plain, allowance, where, line, depth + 1, secret)):
                yield piece if number else replace(piece, variant=True)
    elif packed is None:
        yield from _base64_parts(text, allowance, where, line, depth, secret)
    if packed is not None and allowance.take(len(packed)):
        yield from pieces(packed, allowance, _packed_label(where), line or 1, depth + 1, secret)


def values(value: object, allowance: Allowance, where: Field, *, secret: bool = False) -> Iterator[Piece]:
    """The texts of one value of a row: a text, a number or a decoded object."""
    yield from _leaves(value, allowance, where, None, 0, secret)


def _document(text: str) -> object:
    if text.lstrip()[:1] not in ("{", "[", '"') or len(text) > MAX_JSON_BYTES or (
        text.count(",") + text.count("[") + text.count("{") > MAX_OBJECTS
    ):
        return None
    try:
        return json.loads(text, object_pairs_hook=_Pairs)
    except (ValueError, RecursionError):
        return None


def _leaves(
    document: object, allowance: Allowance, where: Field | None, line: int | None, depth: int, secret: bool,
) -> Iterator[Piece]:
    """Every name, number and text of a parsed document. An object that a crafted file repeats is read once."""
    stack: list[tuple[Field | None, object, bool]] = [(where, document, secret)]
    seen: set[int] = set()
    while stack:
        path, value, hidden = stack.pop()
        if isinstance(value, (dict, list, tuple)):
            if id(value) in seen:
                continue
            seen.add(id(value))
            if not allowance.count(len(value)):
                return
        if isinstance(value, dict):
            value = _Pairs(value.items())
        if isinstance(value, _Pairs):
            # An entry of names and values can say in one field which key the other one holds.
            hidden = hidden or any(isinstance(item, str) and item in allowance.secrets for _key, item in value)
            for key, item in reversed(value):
                name = key if isinstance(key, str) else type(key).__name__
                stack.append((Field(name, path), item, hidden or name in allowance.secrets))
                yield from texts(name, allowance, Field(FIELD_NAME, path), line or 1, depth + 1, hidden)
        elif isinstance(value, (list, tuple)):
            many = len(value) > _MOST_SHOWN_NUMBERS
            for number in range(len(value), 0, -1):
                item = value[number - 1]
                if not (many and isinstance(item, (int, float))):
                    stack.append((Field(f" {number}", path) if path else Field(f"entry {number}"), item, hidden))
            if many and (listed := ", ".join(_written_number(item, allowance) for item in value if isinstance(item, (int, float)))):
                yield Piece(listed, path or Field("text"), line, depth=depth + 1, opened=True, secret=hidden)
        elif isinstance(value, (int, float)):
            yield Piece(_written_number(value, allowance), path or Field("text"), line, depth=depth + 1, secret=hidden)
        elif isinstance(value, (str, bytes, bytearray)) and value:
            value = bytes(value) if isinstance(value, bytearray) else value
            if not allowance.take(len(value)):
                return
            # A field's own lines are counted, so the place reads "content, line 3".
            read = texts if isinstance(value, str) else pieces
            if isinstance(value, bytes) and depth + 1 >= MAX_DEPTH:
                allowance.cut = True
            else:
                yield from read(value, allowance, path or Field("text"), line, depth + 1, hidden)  # type: ignore[operator]


def _written_number(value: float, allowance: Allowance) -> str:
    try:
        # A large number is stored with its digits, and written with an exponent.
        return f"{value:.1f}" if isinstance(value, float) and value.is_integer() else json.dumps(value)
    except ValueError:  # Python writes out no number of so many digits
        allowance.opaque = True
        return ""


def _packed_label(where: Field | None) -> Field:
    return Field(", packed", where) if where else Field("packed part")


def _undoubled(text: str) -> str:
    """The text with the quotes that YAML and a table of commas write twice inside a quoted value."""
    return text.replace("''", "'").replace('""', '"')


def _unescaped(text: str) -> str:
    """The text with the escapes of JSON and YAML written out. Its line breaks stay as many as they were."""
    if "\\" not in text:
        return text
    if "\\\n" in text or "\\\r\n" in text:
        text = _FOLDED_RE.sub(lambda match: f"{' ' if match[1] else ''}{match[2]}\n", text)
    plain = _ESCAPE_RE.sub(_written_out, text)
    if _SURROGATE_RE.search(plain):
        plain = plain.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return plain


def _written_out(match: re.Match[str]) -> str:
    if match[1]:
        return match[1]
    if match[2]:
        return " "
    code = int(match[3] or match[4] or match[5], 16)
    return " " if code in (10, 13) or code > 0x10FFFF else chr(code)


def _unquoted(text: str) -> str:
    return unquote(re.sub("%0[aAdD]", " ", text)) if _PERCENT_RE.search(text) else text


def _packed_whole(text: str) -> bytes | None:
    if len(text) < _LEAST_BASE64 or _HEX_RE.fullmatch(text):
        return None
    body = text.strip()
    first = body.partition("\n")[0]
    if not first or (rows := next(_packed_rows(body), None)) is None:
        return _unpacked_base64(body) if first == body and not body.rstrip("=").strip(_BASE64_LETTERS) else None
    return _unpacked_base64("".join(rows[2])) if rows[:2] == (0, len(body)) else None


def _packed_rows(text: str) -> Iterator[tuple[int, int, list[str]]]:
    """Where lines of one length stand that can be one packed text, with a last line that can be shorter."""
    rows: list[str] = []
    start = end = 0
    for match in _BASE64_LINE_RE.finditer(text):
        if not (rows and match.start() == end + 1 and len(match[1]) <= len(rows[0]) == len(rows[-1])):
            if len(rows) > 1:
                yield start, end, rows
            rows, start = [], match.start()
        rows.append(match[1])
        end = match.end()
    if len(rows) > 1:
        yield start, end, rows


def _unpacked_base64(run: str, *, damaged: bool = False) -> bytes | None:
    letters = run.rstrip("=").replace("-", "+").replace("_", "/")
    if len(letters) % 4 == 1:
        if not damaged:
            return None
        letters = letters[:-1]
    try:
        data = base64.b64decode(letters + "=" * (-len(letters) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None
    return data if _surely_packed(data) or _opens(data) or _LETTERS_RE.search(data.decode("utf-8", "replace")) else None


def _surely_packed(data: bytes) -> bool:
    if data.startswith(_GZIP) or len(data) >= OPAQUE_BYTES or (_starts_a_pickle(data) and data.endswith(pickle.STOP)):
        return True
    text = decoded(data)
    return bool(text) and not _CONTROL_RE.search(text)


def _opens(data: bytes) -> bool:
    return data.startswith(_GZIP) or _starts_a_pickle(data) or _starts_zlib(data) or _in_two_bytes(data) is not None


def _base64_parts(
    text: str, allowance: Allowance, where: Field | None, line: int | None, depth: int, secret: bool,
) -> Iterator[Piece]:
    label, counted, position = _packed_label(where), 1, 0
    for number, (start, run) in enumerate(_base64_runs(text)):
        if not number % ROUNDS:
            allowance.look()
        for data in run:
            if not allowance.take(len(data)):
                return
            counted += text.count("\n", position, start)
            position, opaque = start, allowance.opaque
            yield from pieces(data, allowance, label, line or counted, depth + 1, secret)
            if len(data) < _LEAST_OLD_BYTES and not (_opens(data) or data.startswith(_PACKED_MARKS)):
                allowance.opaque = opaque


def packed_lines(text: str) -> Iterator[tuple[int, int]]:
    """The first and the last line of each text that is packed over several lines."""
    line, position = 1, 0
    for start, end, rows in _packed_rows(text):
        begun = _begun(text, position, start)
        if _rows_parts(begun, rows):
            first = line + text.count("\n", position, start)
            line, position = first + text.count("\n", start, end), end
            yield first - bool(begun), line


def _begun(text: str, position: int, start: int) -> str:
    """The first letters of a packed text can stand behind the name of a field, on a line that is thereby shorter."""
    before = text[position : max(position, start - 1)].rpartition("\n")[2].rstrip(" \t\r\"\',\\")
    return before[len(before.rstrip(_BASE64_LETTERS)) :]


def _base64_runs(text: str) -> Iterator[tuple[int, list[bytes]]]:
    """What each run of base64 letters holds, and where it starts: over several lines first, then inside one line."""
    position = 0
    for start, end, rows in _packed_rows(text):
        begun = _begun(text, position, start)
        yield from _single_runs(text, position, start - len(begun) if begun else start)
        yield start, _rows_parts(begun, rows)
        position = end
    yield from _single_runs(text, position, len(text))


def _single_runs(text: str, start: int, end: int) -> Iterator[tuple[int, list[bytes]]]:
    for match in _BASE64_RUN_RE.finditer(text, start, end):
        if not _HEX_RE.fullmatch(match[0]) and (data := _unpacked_base64(match[0])) is not None:
            yield match.start(), [data]


def _rows_parts(begun: str, rows: list[str]) -> list[bytes]:
    """What lines of base64 letters hold. A line beside packed ones can be ordinary text, so they are tried with and without it."""
    whole = "".join(rows)
    if _HEX_RE.fullmatch(whole):
        return []
    for run in (begun + whole, whole, "".join(rows[:-1])):
        data = _unpacked_base64(run, damaged=True)
        if data is not None and (_opens(data) or decoded(data) is not None):
            return [data]
    parts = [data for row in rows if not _HEX_RE.fullmatch(row) and (data := _unpacked_base64(row)) is not None]
    if any(decoded(part) is not None for part in parts):
        return parts
    packed = len(rows[0]) >= _PACKED_WIDTH or all(any(map(kind, whole)) for kind in (str.isupper, str.islower, str.isdigit))
    data = _unpacked_base64(begun + whole, damaged=True) or _unpacked_base64(whole, damaged=True)
    return [data] if packed and data is not None else []


def _inflated(
    data: bytes, allowance: Allowance, where: Field | None, line: int | None, depth: int, secret: bool,
) -> Iterator[Piece]:
    unpacked, position, start, cut = bytearray(), 0, 0, False
    while data[position : position + 1] and not cut:
        start = position
        # 47 reads a gzip or a zlib header.
        stream = zlib.decompressobj(47)
        # Fed in steps, so that a file of many small parts is not copied whole for each of them.
        while not stream.eof and position < len(data) and not cut:
            allowance.look()
            step = data[position : position + _STEP_BYTES]
            position += len(step)
            try:
                unpacked += stream.decompress(step, max(1, allowance.unpacked - len(unpacked) + 1))
            except zlib.error:
                break
            cut = len(unpacked) > allowance.unpacked
        if cut:
            allowance.cut = True
            del unpacked[allowance.unpacked :]
        elif not stream.eof:
            break
        position -= len(stream.unused_data)
        start = position
        if data[position : position + 2] != _GZIP or not allowance.take(0):
            break
    if start == 0 and not unpacked:
        # It only began like a packed text.
        text = decoded(data)
        yield from _as_bytes(data, allowance, where, line, depth, secret) if text is None else texts(
            text, allowance, where, line, depth, secret)
        return
    yield from left_over(data[start:], allowance, where, line, depth, secret)
    if not unpacked:
        return
    if depth >= MAX_DEPTH:
        allowance.cut = True
        return
    if cut:
        # A cut inside a character would make the readable part look like no text.
        while unpacked and unpacked[-1] >= 0x80:
            unpacked.pop()
    allowance.take(len(unpacked))
    if where is None and decoded(unpacked) is None and not _opens(unpacked):
        allowance.opaque = True
    label = Field(", unpacked", where) if where else Field("unpacked")
    yield from pieces(bytes(unpacked), allowance, label, line, depth + 1, secret)


def _stored_object(
    data: bytes, allowance: Allowance, where: Field | None, line: int | None, depth: int, secret: bool,
) -> Iterator[Piece]:
    """The texts of a pickled reply under their names, and its bytes, because a stream can drop what it holds."""
    try:
        end, stream = _without_hashes(data, allowance)
        loader = _Loader(io.BytesIO(stream), allowance)
        document = loader.load()
    except Stopped:
        raise
    except Exception:  # noqa: BLE001 - a damaged stream raises whatever its opcode readers raise
        yield from _as_bytes(data, allowance, where, line, depth, secret)
        allowance.opaque = True
        return
    yield Piece(data[:end].decode("utf-8", "replace"), where, line or 1, True, depth, opened=True, secret=secret)
    where = where or Field("stored reply")
    yield from _leaves(document, allowance, where, line, depth, secret)
    yield from _leaves(loader.names, allowance, Field(", names", where), line, depth, secret)
    yield from left_over(data[end:], allowance, where, line, depth, secret)


class _StandIn(list):  # type: ignore[type-arg]
    """Any object that a stream asks for: a list of what the stream gives it. It is never equal to another one."""

    __slots__ = ()
    __hash__ = object.__hash__

    def __new__(cls, *values: object, **named: object) -> _StandIn:
        made = super().__new__(cls)
        list.extend(made, (*values, _Pairs(named.items())))
        return made

    def __init__(self, *_values: object, **_named: object) -> None:
        """`list` would empty the object again."""

    def __setitem__(self, name: object, value: object) -> None:  # type: ignore[override]
        self.append(_Pairs([(name, value)]))

    def __setstate__(self, state: object) -> None:
        self.append(state)

    add = list.append


class _Loader(pickle.Unpickler):
    """The standard reader of pickles, which can run nothing here.

    It is safe because a stream reaches code only through a name, and every name gives `_StandIn`, which keeps
    what it gets. `pickle` itself refuses a persistent id, and `_without_hashes` a number of the extension registry.
    """

    def __init__(self, stream: io.BytesIO, allowance: Allowance) -> None:
        super().__init__(stream)
        self.names: list[str] = []

        def charged(kind: type) -> type:
            """A stream can give one long list to each of its objects, which all copy it."""
            def new(cls: type, *values: object, **named: object) -> object:
                given = len(values) + len(named) + (sum(map(len, filter(_is_list, values))) if kind is _Pairs else 0)
                if not allowance.count(given):
                    raise pickle.UnpicklingError
                return kind.__new__(cls, *values, **named)

            return type(kind.__name__, (kind,), {"__slots__": (), "__new__": new})

        self._pairs, self._stand_in = charged(_Pairs), charged(_StandIn)

    def find_class(self, module: str, name: str) -> type:
        if module == __name__:
            return self._pairs if name == _Pairs.__name__ else self._stand_in
        self.names.append(f"{module}.{name}")
        return self._stand_in


def _is_list(value: object) -> bool:
    return isinstance(value, (list, tuple))


def _without_hashes(data: bytes, allowance: Allowance) -> tuple[int, bytes]:
    """Where the stream ends, and the stream with a plain list in the place of every dict and set.

    A crafted key takes a dict hours to hash, and nothing can stop it. The walk also checks each length, that no
    entry of the memo has a number so high that `pickle` reserves the whole memory for it, and how much there is to make.
    """
    pairs, items = (f"c{__name__}\n{kind.__name__}\n)R".encode() for kind in (_Pairs, _StandIn))
    instead = {"EMPTY_DICT": pairs, "EMPTY_SET": items, "DICT": b"l", "FROZENSET": b"l", "PROTO": b"", "FRAME": b""}
    kept, start, skipped = [data[:2]], 2, False
    for number, (opcode, argument, position) in enumerate(pickletools.genops(data)):
        if skipped:
            start, skipped = position, False
        if opcode.name.startswith("EXT") or ("PUT" in opcode.name and argument > number) or not allowance.count():
            raise pickle.UnpicklingError
        if opcode.name in instead:
            kept += data[start:position], instead[opcode.name]
            skipped = True
    return position + 1, b"".join([*kept, data[start : position + 1]])


def _as_bytes(
    data: bytes, allowance: Allowance, where: Field | None, line: int | None, depth: int, secret: bool,
) -> Iterator[Piece]:
    """Bytes that nothing here opens. A short one inside a row or a text is a key or a number and leaves nothing unread,
    unless it begins like a packed text or most of its bytes are plain letters, as in a text of an old encoding."""
    old = not _CONTROL_BYTES_RE.search(data) and 4 * len(_PLAIN_BYTES_RE.sub(b"", data)) <= len(data)
    allowance.opaque = allowance.opaque or where is None or len(data) >= OPAQUE_BYTES or old or data.startswith(_PACKED_MARKS)
    yield Piece(data.decode("cp1252" if old else "utf-8", "replace"), where, line or 1, True, depth, secret=secret)


def left_over(
    data: bytes, allowance: Allowance, where: Field | None = None, line: int | None = None, depth: int = 0, secret: bool = False,
) -> Iterator[Piece]:
    """What follows the end of a packed text or stored object. Zero bytes only fill a block."""
    if data.strip(b"\0"):
        label = Field(", after its end", where) if where else Field("after the end")
        yield from _as_bytes(data, allowance, label, line, depth, secret)
        allowance.opaque = True
