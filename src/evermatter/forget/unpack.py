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
from dataclasses import dataclass
from urllib.parse import unquote

#: The bounds of one file or one stored value. They are far above what the program writes itself.
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
MAX_MEMBERS = 50_000
MAX_DEPTH = 6
#: JSON up to this size is parsed, which names the field that holds the words. A larger one is read as text.
MAX_JSON_BYTES = 8 * 1024 * 1024
#: Packed bytes shorter than this that are no text are taken for a word or a key, not for an unread document.
_OPAQUE_BYTES = 256
_STEP_BYTES = 64 * 1024
#: Four letters of base64 hold three signs, and most short words read as base64 of something.
_LEAST_BASE64 = 8
#: Numbers belong to what a reply shows of an entry. A longer list of them is measured data.
_MOST_SHOWN_NUMBERS = 100

_ESCAPE_RE = re.compile(r'\\(?:(["\\/bfnrt])|u([0-9a-fA-F]{4}))')
_PLAIN_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": " ", "f": " ", "n": " ", "r": " ", "t": " "}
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
    stop: Callable[[], bool] | None = None

    def take(self, size: int) -> bool:
        self.unpacked -= size
        self.members -= 1
        spent = self.unpacked < 0 or self.members < 0 or (self.stop is not None and self.stop())
        self.cut = self.cut or spent
        return not spent


@dataclass(frozen=True, slots=True)
class Piece:
    text: str
    #: The field or packed part that holds the text; empty for the text of the file itself.
    where: str = ""
    #: The line of the file on which a packed part stands; None when the lines of `text` are the file's own.
    line: int | None = None
    #: Bytes that are no text, decoded only so that long wordings can be looked for in them.
    binary: bool = False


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


def pieces(data: bytes, allowance: Allowance, where: str = "", line: int | None = None, depth: int = 0) -> Iterator[Piece]:
    """Every text in `data`, packed ones included, until the allowance is spent."""
    if data.startswith(b"\x1f\x8b"):
        yield from _inflated(data, allowance, where, line, depth)
        return
    if data[:1] == b"\x80" and data[1:2] and data[1] <= 5 and data.endswith(b"."):
        yield from _stored_object(data, allowance, where, line, depth)
        return
    text = decoded(data)
    if text is not None:
        yield from texts(text, allowance, where, line, depth)
        return
    if data[:1] == b"\x78" and len(data) > 2 and int.from_bytes(data[:2], "big") % 31 == 0:
        yield from _inflated(data, allowance, where, line, depth)
        return
    allowance.opaque = True
    yield Piece(data.decode("utf-8", "replace"), where, 1 if line is None else line, binary=True)


def texts(text: str, allowance: Allowance, where: str = "", line: int | None = None, depth: int = 0) -> Iterator[Piece]:
    """`text` itself, then every text that is written or packed inside it."""
    yield Piece(text, where, line)
    if depth >= MAX_DEPTH:
        allowance.cut = allowance.cut or _ESCAPE_RE.search(text) is not None or _packed_whole(text) is not None
        return
    if text.lstrip()[:1] in ("{", "[", '"') and len(text) <= MAX_JSON_BYTES:
        try:
            document = json.loads(text)
        except (ValueError, RecursionError):
            pass
        else:
            yield from _leaves(document, allowance, where, line, depth, escaped="\\" in text)
            return
    # An escaped line break becomes a space, which compares as equal and keeps the lines of the file countable.
    if "\\" in text and (plain := _unescaped(text)) != text:
        if not allowance.take(len(plain)):
            return
        yield from texts(plain, allowance, where, line, depth + 1)
    if "%" in text and _PERCENT_RE.search(text) and (plain := _unquoted(text)) != text:
        if not allowance.take(len(plain)):
            return
        yield from texts(plain, allowance, where, line, depth + 1)
    yield from _base64_parts(text, allowance, where, line, depth)


def _leaves(
    document: object, allowance: Allowance, where: str, line: int | None, depth: int, *, escaped: bool,
) -> Iterator[Piece]:
    """Every string of a parsed document. A key needs its own reading only where the text may write it escaped."""
    stack: list[tuple[str, object]] = [(where, document)]
    while stack:
        path, value = stack.pop()
        if isinstance(value, dict):
            for key, item in reversed(value.items()):
                stack.append((f"{path} > {key}" if path else str(key), item))
                if escaped and not (str(key).isascii() and str(key).isprintable()):
                    yield Piece(str(key), f"{path} > name of a field" if path else "name of a field", line or 1)
        elif isinstance(value, list):
            stack.extend(
                (f"{path} {number}" if path else f"entry {number}", item)
                for number, item in reversed(list(enumerate(value, 1)))
                if len(value) <= _MOST_SHOWN_NUMBERS or not isinstance(item, (int, float))
            )
        elif isinstance(value, (int, float)):
            yield Piece(json.dumps(value), path or "text", line)
        elif isinstance(value, str) and value:
            if not allowance.take(len(value)):
                return
            # A field's own lines are counted, so the place reads "content, line 3".
            yield from texts(value, allowance, path or "text", line, depth + 1)


def packed_label(where: str) -> str:
    return f"{where}, packed" if where else "packed part"


def _unescaped(text: str) -> str:
    plain = _ESCAPE_RE.sub(
        lambda match: _PLAIN_ESCAPES[match[1]] if match[1] else _one_line(chr(int(match[2], 16))), text,
    )
    if _SURROGATE_RE.search(plain):
        plain = plain.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return plain


def _one_line(character: str) -> str:
    return " " if character in "\r\n" else character


def _unquoted(text: str) -> str:
    return unquote(re.sub("%0[aAdD]", " ", text))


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
    if data.startswith(b"\x1f\x8b") or len(data) >= _OPAQUE_BYTES:
        return data
    text = decoded(data)
    return data if text and not _CONTROL_RE.search(text) else None


def _base64_parts(text: str, allowance: Allowance, where: str, line: int | None, depth: int) -> Iterator[Piece]:
    label = packed_label(where)
    if (data := _packed_whole(text)) is not None:
        if allowance.take(len(data)):
            yield from pieces(data, allowance, label, line or 1, depth + 1)
        return
    counted, position = 1, 0
    for match in _BASE64_RUN_RE.finditer(text):
        for data in _run_parts(match[0]):
            if not allowance.take(len(data)):
                return
            counted += text.count("\n", position, match.start())
            position = match.start()
            yield from pieces(data, allowance, label, line or counted, depth + 1)


def _run_parts(run: str) -> list[bytes]:
    """What one run of base64 letters holds. The line after a packed line can be ordinary text, so each is tried."""
    lines = run.split()
    whole = None if _HEX_RE.fullmatch(run) else _unpacked_base64("".join(lines))
    if len(lines) < 2 or (whole is not None and (whole.startswith(b"\x1f\x8b") or decoded(whole) is not None)):
        return [] if whole is None else [whole]
    parts = [part for item in lines if not _HEX_RE.fullmatch(item) and (part := _unpacked_base64(item)) is not None]
    return parts or ([] if whole is None else [whole])


def _inflated(data: bytes, allowance: Allowance, where: str, line: int | None, depth: int) -> Iterator[Piece]:
    label = f"{where}, unpacked" if where else "unpacked"
    unpacked, position, cut = bytearray(), 0, False
    while data[position : position + 1] and not cut:
        # 47 reads a gzip or a zlib header.
        stream = zlib.decompressobj(47)
        # Fed in steps, so that a file of many small parts is not copied whole for each of them.
        while not stream.eof and position < len(data) and not cut:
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
    yield from pieces(bytes(unpacked), allowance, label, line, depth + 1)


def _stored_object(data: bytes, allowance: Allowance, where: str, line: int | None, depth: int) -> Iterator[Piece]:
    """The texts of a pickled reply. The stream is listed, never loaded, so nothing in it can run."""
    label = where or "stored reply"
    try:
        for _opcode, argument, _position in pickletools.genops(data):
            if not isinstance(argument, (str, bytes, bytearray)) or not argument:
                continue
            if not allowance.take(len(argument)):
                return
            if isinstance(argument, str):
                yield from texts(argument, allowance, label, line, depth + 1)
            elif depth < MAX_DEPTH:
                yield from pieces(bytes(argument), allowance, label, line, depth + 1)
    except Exception:  # noqa: BLE001 - a damaged stream raises whatever its opcode readers raise
        allowance.opaque = True
        yield Piece(data.decode("utf-8", "replace"), where, line or 1, binary=True)
