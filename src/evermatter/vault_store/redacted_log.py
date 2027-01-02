"""The change log's rows of a removed item: which rows they are, and what stands in their place.

OpenSpec remove-item-from-cloud-cell. A carry keeps every row of `store_audit`, because its sequence is the point that
each reader follows. The rows of the removed item keep their sequence, revision, operation, origin and time. Their path
becomes a token, their digest goes and their reason becomes one fixed text.

The token is an HMAC under a key that only the run holds, so nobody can guess a path and check it. It is never null,
because a row without a path means that the whole store was replaced. It never ends like a page, so a reader that
follows pages passes over it. One life of a path has one token, and a move keeps its pair of rows, so a reader that
follows a page through a move still finds both sides.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from bisect import bisect
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass

from .write import ENDS_A_LIFE, RESETS_EVERY_LIFE

REASON = "removed"
_PREFIX = "removed-"

#: One life of a path: the path, and how many lives of it ended before this one. A migration or a rollback ends every
#: life, because the vault ran in files in between, and nobody knows which page a path held after it.
Life = tuple[str, int]


def token(key: bytes, path: str, life: int) -> str:
    """What stands in the log for a removed path in one of its lives."""
    message = json.dumps([life, path], ensure_ascii=True).encode()
    return _PREFIX + hmac.new(key, message, hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class _Entry:
    seq: int
    operation: str
    from_path: str | None
    ends: bool
    life: int


class _Log:
    """The log's rows of the paths that a removal meets, each path read once through the index on the path."""

    def __init__(self, conn: sqlite3.Connection, staying: Collection[str]) -> None:
        self._conn = conn
        #: The paths that hold a page or a file which stays.
        self._staying = staying
        self._read: dict[str, tuple[_Entry, ...]] = {}
        self._resets = [seq for (seq,) in conn.execute(
            f"SELECT seq FROM store_audit WHERE {RESETS_EVERY_LIFE} ORDER BY seq"
        )]

    def entries(self, path: str) -> tuple[_Entry, ...]:
        if path not in self._read:
            ended, found = 0, []
            for seq, operation, from_path, ends in self._conn.execute(
                f"SELECT seq, operation, from_path, {ENDS_A_LIFE} FROM store_audit WHERE path = ? ORDER BY seq",
                (path,),
            ):
                found.append(_Entry(seq, operation, from_path, bool(ends), ended + bisect(self._resets, seq)))
                ended += bool(ends)
            self._read[path] = tuple(found)
        return self._read[path]

    def lives(self, path: str) -> set[Life]:
        return {(path, entry.life) for entry in self.entries(path)}

    def _at(self, seq: int) -> tuple[str | None, str | None]:
        row = self._conn.execute("SELECT path, from_path FROM store_audit WHERE seq = ?", (seq,)).fetchone()
        return row if row is not None else (None, None)

    def _life_of(self, path: str, seq: int) -> Life:
        return path, next(entry.life for entry in self.entries(path) if entry.seq == seq)

    def moved_on(self, life: Life) -> Life | None:
        """The life that a move continued this one in. A move writes the row of its new path right after the old one's."""
        last = next((entry for entry in self.entries(life[0]) if entry.life == life[1] and entry.ends), None)
        if last is None or last.operation != "move":
            return None
        path, from_path = self._at(last.seq + 1)
        return self._life_of(path, last.seq + 1) if path is not None and from_path == life[0] else None

    def came_from(self, life: Life) -> Iterator[Life]:
        """The lives that a move brought into this one."""
        for entry in self.entries(life[0]):
            if entry.life == life[1] and entry.from_path is not None:
                path, _ = self._at(entry.seq - 1)
                if path == entry.from_path:
                    yield self._life_of(path, entry.seq - 1)

    def belongs_to_staying(self, life: Life) -> bool:
        """Whether what lived here is a page or a file that stays, perhaps under another path today."""
        seen: set[Life] = set()
        while life not in seen:
            seen.add(life)
            following = self.moved_on(life)
            if following is None:
                last = [entry for entry in self.entries(life[0]) if entry.life == life[1]][-1]
                current = not self._resets or last.seq > self._resets[-1]
                return current and not last.ends and life[0] in self._staying
            life = following
        return False


def _removed_lives(log: _Log, paths: Iterable[str]) -> set[Life]:
    """Every life at the item's paths that is not a staying page's, with the lives that moves tie to it."""
    found: set[Life] = set()
    waiting = [life for path in paths for life in log.lives(path) if not log.belongs_to_staying(life)]
    while waiting:
        life = waiting.pop()
        if life in found:
            continue
        found.add(life)
        waiting.extend(log.came_from(life))
        following = log.moved_on(life)
        if following is not None:
            waiting.append(following)
    return found


def _names(log: _Log, paths: Iterable[str]) -> set[str]:
    """Every path at which the log knows the item. What lived at one of them and is no page that stays counts as the
    item, since the log cannot show that it was another page, and so do the paths that it had before and after."""
    found = set(paths)
    while more := {path for path, _life in _removed_lives(log, found)} - found:
        found |= more
    return found


def earlier_names(conn: sqlite3.Connection, paths: Collection[str], staying: Collection[str]) -> set[str]:
    """The other paths of the item, as the log tells them. `redactions` replaces exactly these and `paths`, so the two
    cannot disagree about a page that was moved, deleted and restored."""
    return _names(_Log(conn, staying), paths) - set(paths)


def redactions(
    conn: sqlite3.Connection, paths: Iterable[str], staying: Collection[str], key: bytes,
) -> dict[int, tuple[str, str | None]]:
    """The rows to redact, by sequence, with the path and the earlier path that each one gets.

    `paths` are the item's paths today. The log tells the earlier ones. `staying` holds the paths of every page and file that the
    store keeps. A row at one of `paths` stays as it is when it belongs to a page that stays, such as one that moved
    away before the item took its path. A row from before the last migration or rollback cannot show that, so it gets a
    token, and no reader of a page's bytes uses such a row (`write.RESETS_EVERY_LIFE`).
    """
    log = _Log(conn, staying)
    lives = _removed_lives(log, _names(log, paths))
    redacted: dict[int, tuple[str, str | None]] = {}
    for path, life in lives:
        for entry in log.entries(path):
            if entry.life != life:
                continue
            earlier = None
            if entry.from_path is not None:
                before = [each for each in log.entries(entry.from_path) if each.seq < entry.seq]
                earlier = token(key, entry.from_path, before[-1].life if before else 0)
            redacted[entry.seq] = (token(key, path, life), earlier)
    return redacted
