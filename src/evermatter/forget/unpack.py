"""Stored bytes as texts to compare: JSON, base64, gzip and stored replies are opened, within fixed bounds.

Nothing here runs or rebuilds a stored object. What a bound leaves out is recorded on the `Allowance`,
so that the search counts the file as not checked instead of free of the words.
"""

from __future__ import annotations

import base64
import binascii
import codecs
import json
import pickletools
import re
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from urllib.parse import unquote

#: The bounds of one file or one stored value. They are far above what the program writes itself.
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 50_000
MAX_DEPTH = 6
#: JSON up to this size is parsed, which names the field that holds the words. A larger one is read as text.
MAX_JSON_BYTES = 8 * 1024 * 1024
#: Bytes shorter than this that are no text are taken for a word or a key, not for an unread document.
OPAQUE_BYTES = 256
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
# A run starts only where no run stands before it, so a long run is read once and not from each of its letters.
_BASE64_RUN_RE = re.compile(
    r"(?<![A-Za-z0-9+/_-])(?:[A-Za-z0-9+/]{40,}+\r?\n)++[A-Za-z0-9+/]*+={0,2}"
    r"|(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{12,}+={0,2}"
)
_BASE64_WHOLE_RE = re.compile(r"\s*+(?:[A-Za-z0-9+/_-]{40,}+\r?\n)*+[A-Za-z0-9+/_-]*+={0,2}\s*")
_HEX_RE = re.compile(r"[0-9a-fA-F-]+")


class Stopped(Exception):
    """The search has to end before this text is read."""


@dataclass(slots=True)
class Allowance:
    """What one file may still cost, and what was left unread because of it."""

    unpacked: int = MAX_UNPACKED_BYTES
    members: int = MAX_MEMBERS
    #: A bound stopped the reading.
    cut: bool = False
    #: Bytes were met that are no text and that nothing here opens.
    opaque: bool = False
    #: Says that the whole search has to end.
    stop: Callable[[], bool] = bool
    #: Names of fields whose values are compared and never shown.
    secrets: tuple[str, ...] = ()

    def look(self) -> None:
        if self.stop():
            raise Stopped

    def take(self, size: int) -> bool:
        self.look()
        self.unpacked -= size
        self.members -= 1
        self.cut = self.cut or self.unpacked < 0 or self.members < 0
        return not self.cut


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


def decoded(data: bytes) -> str | None:
    """`data` as text, or None when it is none."""
    encoding = "utf-8"
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    elif data.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    try:
        return data.decode(encoding)
    except UnicodeDecodeError:
        return None


def pieces(
    data: bytes, allowance: Allowance, where: Field | None = None, line: int | None = None, depth: int = 0,
    secret: bool = False,
) -> Iterator[Piece]:
    """Every text in `data`, packed ones included, until the allowance is spent."""
    if data.startswith(b"\x1f\x8b"):
        yield from _inflated(data, allowance, where, line, depth, secret)
        return
    if data[:1] == b"\x80" and data[1:2] and data[1] <= 5 and data.endswith(b"."):
        yield from _stored_object(data, allowance, where, line, depth, secret)
        return
    text = decoded(data)
    if text is not None:
        # Two bytes for each letter and no mark in front: it decodes, and no word in it can be found.
        if 0 < data.count(0) < len(data) <= 4 * data.count(0) and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
            allowance.opaque = True
        yield from texts(text, allowance, where, line, depth, secret)
        return
    if data[:1] == b"\x78" and len(data) > 2 and int.from_bytes(data[:2], "big") % 31 == 0:
        yield from _inflated(data, allowance, where, line, depth, secret)
        return
    allowance.opaque = True
    yield Piece(data.decode("utf-8", "replace"), where, 1 if line is None else line, True, depth, secret=secret)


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
    yield Piece(text, where, line, depth=depth, opened=document is not None or packed is not None, secret=secret)
    if document is not None:
        yield from _leaves(document, allowance, where, line, depth, secret)
        return
    # An escaped line break becomes a space, which compares as equal and keeps the lines of the file countable.
    if (plain := _unquoted(_unescaped(text))) != text:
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
    if text.lstrip()[:1] not in ("{", "[", '"') or len(text) > MAX_JSON_BYTES:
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
    rounds = 0
    while stack:
        rounds += 1
        if not rounds % ROUNDS:
            allowance.look()
        path, value, hidden = stack.pop()
        if isinstance(value, dict):
            value = _Pairs(value.items())
        if isinstance(value, list):
            if id(value) in seen:
                continue
            seen.add(id(value))
        if isinstance(value, _Pairs):
            for number, (key, item) in enumerate(reversed(value)):
                if not number % ROUNDS:
                    allowance.look()
                name = key if isinstance(key, str) else type(key).__name__
                field = Field(name, path)
                stack.append((field, item, hidden or name in allowance.secrets))
                yield Piece(name, Field(FIELD_NAME, path), line or 1, depth=depth + 1, secret=hidden)
        elif isinstance(value, list):
            many = len(value) > _MOST_SHOWN_NUMBERS
            for number in range(len(value), 0, -1):
                if not number % ROUNDS:
                    allowance.look()
                item = value[number - 1]
                if not (many and isinstance(item, (int, float))):
                    stack.append((Field(f" {number}", path) if path else Field(f"entry {number}"), item, hidden))
        elif isinstance(value, (int, float)):
            yield Piece(json.dumps(value), path or Field("text"), line, depth=depth + 1, secret=hidden)
        elif isinstance(value, (str, bytes)) and value:
            if not allowance.take(len(value)):
                return
            # A field's own lines are counted, so the place reads "content, line 3".
            read = texts if isinstance(value, str) else pieces
            if isinstance(value, str) or depth + 1 < MAX_DEPTH:
                yield from read(value, allowance, path or Field("text"), line, depth + 1, hidden)  # type: ignore[operator]


def _packed_label(where: Field | None) -> Field:
    return Field(", packed", where) if where else Field("packed part")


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
    if len(text) < _LEAST_BASE64 or _HEX_RE.fullmatch(text) or not _BASE64_WHOLE_RE.fullmatch(text):
        return None
    return _unpacked_base64("".join(text.split()))


def _unpacked_base64(run: str) -> bytes | None:
    letters = run.rstrip("=").replace("-", "+").replace("_", "/")
    if len(letters) % 4 == 1:
        return None
    try:
        data = base64.b64decode(letters + "=" * (-len(letters) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None
    if data.startswith(b"\x1f\x8b") or len(data) >= OPAQUE_BYTES:
        return data
    text = decoded(data)
    return data if text and not _CONTROL_RE.search(text) else None


def _base64_parts(
    text: str, allowance: Allowance, where: Field | None, line: int | None, depth: int, secret: bool,
) -> Iterator[Piece]:
    label, counted, position = _packed_label(where), 1, 0
    for number, match in enumerate(_BASE64_RUN_RE.finditer(text)):
        if not number % ROUNDS:
            allowance.look()
        for data in _run_parts(match[0]):
            if not allowance.take(len(data)):
                return
            counted += text.count("\n", position, match.start())
            position = match.start()
            yield from pieces(data, allowance, label, line or counted, depth + 1, secret)


def _run_parts(run: str) -> list[bytes]:
    """What one run of base64 letters holds. The line after a packed line can be ordinary text, so each is tried."""
    lines = run.split()
    whole = None if _HEX_RE.fullmatch(run) else _unpacked_base64("".join(lines))
    if len(lines) < 2 or (whole is not None and (whole.startswith(b"\x1f\x8b") or decoded(whole) is not None)):
        return [] if whole is None else [whole]
    parts = [part for item in lines if not _HEX_RE.fullmatch(item) and (part := _unpacked_base64(item)) is not None]
    return parts or ([] if whole is None else [whole])


def _inflated(
    data: bytes, allowance: Allowance, where: Field | None, line: int | None, depth: int, secret: bool,
) -> Iterator[Piece]:
    unpacked, position, cut = bytearray(), 0, False
    while data[position : position + 1] and not cut:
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
            allowance.opaque = True
            break
        position -= len(stream.unused_data)
        if data[position : position + 2] != b"\x1f\x8b" or not allowance.take(0):
            break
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
    label = Field(", unpacked", where) if where else Field("unpacked")
    yield from pieces(bytes(unpacked), allowance, label, line, depth + 1, secret)


def _stored_object(
    data: bytes, allowance: Allowance, where: Field | None, line: int | None, depth: int, secret: bool,
) -> Iterator[Piece]:
    """The texts of a pickled reply under their names. The stream is listed, never loaded, so nothing in it can run."""
    try:
        listed = _listed(data, allowance)
    except Stopped:
        raise
    except Exception:  # noqa: BLE001 - a damaged stream raises whatever its opcode readers raise
        allowance.opaque = True
        yield Piece(data.decode("utf-8", "replace"), where, line or 1, True, depth, secret=secret)
        return
    document = listed[0] if len(listed) == 1 else listed
    yield from _leaves(document, allowance, where or Field("stored reply"), line, depth, secret)


def _listed(data: bytes, allowance: Allowance) -> list[object]:
    """What a pickle puts on its stack, as names with values and lists. A call that it asks for becomes the list of its parts."""
    stack: list[object] = []
    kept: list[object] = []
    memo: dict[object, object] = {}
    mark = object()
    for number, (opcode, argument, _position) in enumerate(pickletools.genops(data)):
        if not number % ROUNDS:
            allowance.look()
        name = opcode.name
        if name in ("MEMOIZE", "PUT", "BINPUT", "LONG_BINPUT"):  # nosemgrep: ep-word-set -- opcodes of the pickle format
            memo[len(memo) if argument is None else argument] = stack[-1]
        elif name in ("GET", "BINGET", "LONG_BINGET"):  # nosemgrep: ep-word-set -- opcodes of the pickle format
            stack.append(memo[argument])
        elif name == "MARK":
            stack.append(mark)
        elif isinstance(argument, (str, bytes, bytearray, int, float)) and not opcode.stack_before and opcode.stack_after:
            stack.append(bytes(argument) if isinstance(argument, bytearray) else argument)
        else:
            taken = []
            if pickletools.markobject in opcode.stack_before:
                while (value := stack.pop()) is not mark:
                    taken.append(value)
            for _ in range(sum(item not in (pickletools.markobject, pickletools.stackslice) for item in opcode.stack_before)):
                taken.append(stack.pop())
            taken.reverse()
            if name in ("SETITEM", "SETITEMS"):  # nosemgrep: ep-word-set -- opcodes of the pickle format
                # The object is taken last from below its new items, so it stands first.
                target = taken.pop(0)
                pairs = list(zip(taken[::2], taken[1::2], strict=True))
                target.extend(pairs if isinstance(target, _Pairs) else map(list, pairs))  # type: ignore[attr-defined]
                stack.append(target)
            elif name in ("APPEND", "APPENDS", "ADDITEMS"):  # nosemgrep: ep-word-set -- opcodes of the pickle format
                target = taken.pop(0)
                target.extend(taken)  # type: ignore[attr-defined]
                stack.append(target)
            elif name == "DUP":
                stack.extend(taken * 2)
            elif name == "EMPTY_DICT":
                stack.append(_Pairs())
            elif name == "DICT":
                stack.append(_Pairs(zip(taken[::2], taken[1::2], strict=True)))
            elif opcode.stack_after:
                stack.append(taken)
            elif name in ("POP", "POP_MARK", "STOP"):  # nosemgrep: ep-word-set -- opcodes of the pickle format
                # What a stream drops can still be words that stand in it.
                kept.extend(taken)
    return kept + stack
