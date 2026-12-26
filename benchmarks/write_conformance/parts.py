"""A long value of a changed row, told by what the row held before.

A save that adds a line to a page, or an entry to a state file, gives a whole text a new value, and a run keeps every step of
two twins. So of such a value it keeps the bytes that the row did not hold before, the places of all the others in the old
value, and the hash of the whole, which `whole` checks when it puts the value together again.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from evermatter.stored_rows import Address, Row

#: A value up to this length is kept as it is.
LONG = 4096
#: A piece that was there before is told without this many bytes at each end. What the step draws at random is shorter, so
#: it stands whole among the new bytes, also when a part of it was there before.
_MARGIN = 128
_LINES = re.compile(rb"[^\n}]*[\n}]|[^\n}]+")

Changed = Mapping[Address, "Row | None"]


class Told(NamedTuple):
    """A value as its new bytes and, between them, the start and the end of each piece that the value before it held."""

    text: bool
    sha256: bytes
    pieces: tuple[bytes | tuple[int, int], ...]


def told(changed: Changed, was: Changed) -> dict[Address, Row | None]:
    """The changed rows with each long value told by the row that stood there before, where one did."""
    found: dict[Address, Row | None] = {}
    for address, row in changed.items():
        old = was.get(address)
        found[address] = row if row is None or old is None or len(old) != len(row) else tuple(map(_against, row, old))
    return found


def whole(row: Row, was: Row | None) -> Row:
    """The row that `told` took apart, from the row that stood there before."""
    if not any(isinstance(value, Told) for value in row):
        return row
    if was is None:
        raise ValueError("a row was told by one that is not there")
    return tuple(_joined(value, old) if isinstance(value, Told) else value for value, old in zip(row, was, strict=True))


def new_bytes(rows: Iterable[Row | None]) -> bytes:
    """What these rows hold, without what a long value held before."""
    found: list[bytes] = []
    for value in (value for row in rows if row is not None for value in row):
        if isinstance(value, Told):
            found += [piece for piece in value.pieces if isinstance(piece, bytes)]
        else:
            found.append(value if isinstance(value, bytes) else _bytes(str(value)))
    return b"\n".join(found)


def _bytes(value: str | bytes) -> bytes:
    return value if isinstance(value, bytes) else value.encode("utf-8", "surrogatepass")


def _against(value: Any, old: Any) -> Any:
    if type(value) is not type(old) or not isinstance(value, (bytes, str)) or len(value) <= LONG:
        return value
    new = _bytes(value)
    return Told(isinstance(value, str), hashlib.sha256(new).digest(), tuple(_pieces(new, _bytes(old))))


def _joined(value: Told, old: Any) -> str | bytes:
    before = _bytes(old)
    made = b"".join(piece if isinstance(piece, bytes) else before[slice(*piece)] for piece in value.pieces)
    if hashlib.sha256(made).digest() != value.sha256:
        raise ValueError("a value was told by another one than stood there before")
    return made.decode("utf-8", "surrogatepass") if value.text else made


def _pieces(new: bytes, old: bytes) -> Iterable[bytes | tuple[int, int]]:
    where: dict[bytes, int] = {}
    at = 0
    for line in _LINES.findall(old):
        where.setdefault(line, at)
        at += len(line)
    runs: list[list[int]] = []  # the place in the new value, the place in the old one, and the length
    at, follows = 0, None
    for line in _LINES.findall(new):
        if follows is not None and old.startswith(line, follows):
            runs[-1][2] += len(line)
            follows += len(line)
        elif (found := where.get(line)) is not None:
            runs.append([at, found, len(line)])
            follows = found + len(line)
        else:
            follows = None
        at += len(line)
    done = 0
    for here, there, length in runs:
        if length <= 2 * _MARGIN:
            continue
        yield new[done:here + _MARGIN]
        yield there + _MARGIN, there + length - _MARGIN
        done = here + length - _MARGIN
    yield new[done:]
