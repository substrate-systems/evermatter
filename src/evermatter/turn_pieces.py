"""The pieces that a long message is read in for meaning.

The encoder's cost grows with the tokens it reads, and a recall has a fixed time. So one reading takes a short
text (`PIECE_TOKENS`), and a recall makes at most `MAX_PIECES` of them for a message, whatever its length. A message
that fits one piece is read once, whole, as it is written.

A longer one is cut at sentence ends and line breaks, and read in this order: its end, its start, then backwards from
the end. People paste a log or tell a story first and ask last, or ask first and paste below. The cut needs no encoder
and no vocabulary: sizes are estimated from the characters, so every process cuts a message at the same places.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import NamedTuple

from . import text_scripts

#: The estimated tokens of one piece: what one reading took when a message was read at its start alone.
PIECE_TOKENS = 40
#: The most readings of one message. Each costs the same, so this number is the bound on a long message's cost.
MAX_PIECES = 4
#: A piece shorter than this says too little alone ("any ideas?"), so a break does not end it.
LEAST_TOKENS = 6
#: How far from each end of the text the cut looks, in characters. An estimated token is at most 5 letters and the
#: space after it, so this holds `MAX_PIECES` whole pieces of ordinary text, and a pasted book costs no more.
_REACH = PIECE_TOKENS * MAX_PIECES * 8
#: A run of letters, a run of digits, or one sign. A longer run is cut, so an encoded blob is no single huge word.
_ATOM = re.compile(r"[^\W\d_]{1,40}|\d{1,40}|[^\w\s]|_")


class Pieces(NamedTuple):
    """The texts to read, the most telling first, and whether they cover the whole message."""

    texts: tuple[str, ...]
    whole: bool


class _Atom(NamedTuple):
    start: int
    end: int
    size: int
    #: 2 after a line break, 1 after a sentence end, otherwise 0.
    opens: int


def _atoms(text: str) -> list[_Atom]:
    from .working_set_runtime import _SENTENCE_BREAK

    atoms: list[_Atom] = []
    at, last = 0, ""
    for match in _ATOM.finditer(text):
        word, start = match.group(), match.start()
        gap = text[at:start]
        opens = 0
        if atoms:
            if "\n" in gap or "\r" in gap:
                opens = 2
            # An ASCII stop inside "3.5" or "app.log" ends nothing; the stops of unspaced scripts need no space.
            elif _SENTENCE_BREAK.fullmatch(last) and (gap or not last.isascii()):
                opens = 1
        if word[0].isalpha() and text_scripts.contains_scriptio_continua(word):
            atoms.extend(_Atom(start + i, start + i + 1, 1, opens if i == 0 else 0) for i in range(len(word)))
        else:
            per_token = 5 if word[0].isalpha() else 3
            atoms.append(_Atom(start, match.end(), -(-len(word) // per_token), opens))
        at, last = match.end(), word[-1]
    return atoms


def _start_of_last(atoms: list[_Atom], stop: int, *, ends_message: bool) -> int:
    """Where the piece that ends before atom `stop` starts: as far back as it holds, moved up to a break."""
    held, at, cut = 0, stop, None
    while at > 0 and held + atoms[at - 1].size <= PIECE_TOKENS:
        at -= 1
        held += atoms[at].size
        if atoms[at].opens and held >= LEAST_TOKENS:
            cut = at
            # A question on its own line below a pasted text is read without the lines above it.
            if ends_message and atoms[at].opens == 2:
                return at
    return at if at == 0 or cut is None else cut


def _stop_of_first(atoms: list[_Atom], limit: int) -> int:
    """Where the piece that starts the text stops, never past atom `limit`."""
    held, at, cut = 0, 0, None
    while at < limit and held + atoms[at].size <= PIECE_TOKENS:
        held += atoms[at].size
        at += 1
        if at < limit and atoms[at].opens and held >= LEAST_TOKENS:
            cut = at
    return at if at == limit or cut is None else cut


@lru_cache(maxsize=4)
def split(text: str, most: int = MAX_PIECES) -> Pieces:
    """The pieces of `text` to read, at most `most` (two or more): the end, the start, then backwards from the end.

    A text that fits one piece comes back as it is.
    """
    written, text = text, text.strip()
    far = len(text) > 2 * _REACH
    tail = text[-_REACH:] if far else text
    atoms = _atoms(tail)
    if not far and sum(atom.size for atom in atoms) <= PIECE_TOKENS:
        return Pieces((written,), True)

    def words(source: str, held: list[_Atom], start: int, stop: int) -> str:
        return source[held[start].start:held[stop - 1].end]

    back: list[str] = []
    stop = len(atoms)
    while stop > 0 and len(back) < most - 1:
        start = _start_of_last(atoms, stop, ends_message=not back)
        back.append(words(tail, atoms, start, stop))
        stop = start
    if stop == 0 and not far:
        return Pieces((back[0], *back[:0:-1][:1], *back[1:-1]), True)
    head = text[:_REACH] if far else text
    opening = _atoms(head) if far else atoms
    limit = len(opening) if far else stop
    first_stop = _stop_of_first(opening, limit)
    first = words(head, opening, 0, first_stop)
    return Pieces(tuple(dict.fromkeys((*back[:1], first, *back[1:]))), not far and first_stop == limit)


def of_message(turn: str, focus: str = "") -> Pieces:
    """The pieces of `turn` that a recall reads for meaning. A client's `focus` beside a long message is a reading of
    its own, so the message then gets one reading less. A short message is read as it is, with or without one."""
    pieces = split(turn)
    return split(turn, MAX_PIECES - 1) if focus.strip() and len(pieces.texts) > 1 else pieces


def read_part(turn: str, pieces: Pieces, read: int) -> str:
    """Which characters of `turn` the first `read` of its `pieces` hold, as a reply names them, or "" when that is the
    whole message or nothing. The pieces read are always one run from the start and one up to the end."""
    if not read or (pieces.whole and read >= len(pieces.texts)):
        return ""
    text = turn.strip()
    stop, first = len(text), 0
    for at, piece in enumerate(pieces.texts[:read]):
        if at == 1 and text.startswith(piece):
            first = len(piece)
        else:
            stop = text.rindex(piece, 0, stop)
    last = len(text) - stop
    return f"first {first} and last {last} characters" if first else f"last {last} characters"
