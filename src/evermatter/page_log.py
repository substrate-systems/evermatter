"""The recorded changes of one page, from the live log and from the archives that rotation moved older entries to.

Rotation keeps the live log small, so a page's older changes stand in `_archive/logs/`. A reader of the live log alone
told of no cut when they had moved. This one reads on into the archives, newest first, and serves a long history in
parts: each part says from which date on it is complete and carries the token of the next one.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import logging
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

from . import vault
from .kbdir import managed_join, managed_relative
from .vault_store import read as store_read

log = logging.getLogger(__name__)

#: The characters of summaries that one reply holds, so that a page with years of changes cannot fill a conversation.
#: The newest entry is always served, however long it is. The read engine hands a longer history to Python.
PAGE_CHARS = 24_000
#: What one call reads of the archives. A call always reads at least one file, so each continuation moves on.
ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_SECONDS = 1.5
#: The head of an archive that holds the header of its first entry, which is its newest.
_HEAD_BYTES = 4096

_LIVE = ""
_TOKEN = "h1."

Entry = dict[str, str]
Keep = Callable[[list[Entry]], list[Entry]]


class StaleToken(ValueError):
    """A continuation that this history did not give, or whose place in the log is gone."""


class Changes(NamedTuple):
    """One part of a page's history."""

    entries: list[Entry]
    #: The token of the next part, or None when nothing older is left to read.
    more: str | None
    #: The date back to which `entries` is complete, when `more` is given and the date is known.
    since: str | None
    #: Whether a part of the log could not be read, so entries can be missing.
    unread: bool


class _Mark(NamedTuple):
    """The last entry a reply served: its digest, and how many equal entries stand below it in its file."""

    digest: str
    below: int


class _Archive(NamedTuple):
    name: str
    newest: str


def is_token(value: object) -> bool:
    """Whether a continuation is one of a page's history."""
    return isinstance(value, str) and value.startswith(_TOKEN)


def has_archives(root: Path) -> bool:
    """Whether rotation has moved older entries out of the live log."""
    return bool(vault._operation_archives(root))  # noqa: SLF001 - the one reader of the archive folder


def read(
    root: Path, path: str, *, more: str | None = None, keep: Keep | None = None, limit: int | None = None,
    max_seconds: float = MAX_SECONDS,
) -> Changes:
    """The changes of the page at `path`, newest first, from the start or from the place that `more` names.

    `keep` drops the entries that the caller may not see. It runs before anything is counted, cut or looked up by a
    token, so neither the length of a part nor its token tells of a dropped entry.
    """
    title = managed_relative(path.removesuffix(".md"))
    start, mark = _opened(more)
    deadline = time.monotonic() + max_seconds
    entries: list[Entry] = []
    size, spent, unread, first = 0, 0, False, True
    place: tuple[str, _Mark] | None = None
    for name, newest in _files(root, start):
        room = ARCHIVE_BYTES - spent
        if not first and (room <= 0 or time.monotonic() > deadline):
            return _stopped(entries, name, newest, unread, mark)
        text, cost = _text(root, name, room)
        if text is None and cost and not first:
            return _stopped(entries, name, newest, unread, mark)  # too big for what is left; the next call has room
        first = False
        spent += cost
        if text is None:
            unread = True
            continue
        rows = _rows(text, title)
        if keep is not None and rows:
            rows = keep(rows)
        begin = 0
        if mark is not None:
            found = _position(rows, mark)
            if found is None:
                if start != _LIVE:
                    raise StaleToken
                continue  # the live log was rotated since, so the place is in an archive now
            begin, mark = found + 1, None
        for index in range(begin, len(rows)):
            row = rows[index]
            full = bool(entries) and size + len(row["summary"]) > PAGE_CHARS
            if place is not None and (full or (limit is not None and len(entries) >= limit)):
                return Changes(entries, _sealed(*place), entries[-1]["date"], unread)
            entries.append(row)
            size += len(row["summary"])
            place = (name, _Mark(_digest(row), sum(1 for older in rows[index + 1:] if older == row)))
    if mark is not None:
        raise StaleToken
    return Changes(entries, None, None, unread)


def everything(root: Path, *, max_seconds: float) -> list[Entry]:
    """Every entry of the log, each with the `title` it stands under, newest first, as far back as the bounds reach."""
    deadline = time.monotonic() + max_seconds
    found: list[Entry] = []
    spent = 0
    for name, _newest in _files(root, _LIVE):
        if name != _LIVE and (spent >= ARCHIVE_BYTES or time.monotonic() > deadline):
            break
        text, cost = _text(root, name, ARCHIVE_BYTES - spent)
        spent += cost
        if text is not None:
            found.extend(vault.log_entries(text))
    return found


def note(changes: Changes, call: str | None, *, since: str | None) -> str | None:
    """What a reply says of the changes it does not hold, or None when it holds them all."""
    said = []
    if changes.more is not None:
        if since is None:
            said.append("Older parts of the change log were not searched yet.")
        elif changes.entries:
            said.append(f"These changes are complete back to {since}; there can be older ones.")
        else:
            said.append(f"No change was found back to {since}; older parts of the change log were not searched yet.")
        said.append(f"To read on, call {call}." if call else "To read on, read the history again with `history_more`.")
    if changes.unread:
        said.append("A part of the change log could not be read, so some changes can be missing here.")
    return " ".join(said) or None


def _stopped(entries: list[Entry], name: str, newest: str, unread: bool, mark: _Mark | None) -> Changes:
    if mark is not None:
        raise StaleToken  # the place was not found within the bounds
    return Changes(entries, _sealed(name, None), newest or None, unread)


def _files(root: Path, start: str) -> Iterator[_Archive]:
    """The live log and then the archives, newest first, from the file `start` on."""
    if start == _LIVE:
        yield _Archive(_LIVE, "")
    archives = _archives(root)
    if start != _LIVE:
        names = [archive.name for archive in archives]
        if start not in names:
            raise StaleToken
        archives = archives[names.index(start):]
    yield from archives


def _archives(root: Path) -> list[_Archive]:
    """The archives by the date of their newest entry. A file's own time is that of its last copy, so it only breaks ties."""
    times = {
        vault.relative_posix(path, root): vault._file_time(path) if at is None else at  # noqa: SLF001 - as the writer
        for path, at in vault._operation_archives(root).items()  # noqa: SLF001 - the one reader of the archive folder
    }
    heads = _heads(root, list(times))
    dated = sorted(((_first_date(heads.get(rel, b"")), times[rel], rel) for rel in times), reverse=True)
    return [_Archive(rel.rpartition("/")[2], newest) for newest, _at, rel in dated]


def _heads(root: Path, rels: list[str]) -> dict[str, bytes]:
    heads: dict[str, bytes] = {}
    if not rels:
        return heads
    if store_read.serves(root, managed_join("log.md")):
        with store_read.snapshot(root) as view:
            heads.update(view.body_prefixes(rels, _HEAD_BYTES))
    for rel in rels:
        if rel in heads:
            continue
        try:
            with (root / rel).open("rb") as source:
                heads[rel] = source.read(_HEAD_BYTES)
        except OSError:
            continue  # it sorts last, and its own read reports it
    return heads


def _first_date(head: bytes) -> str:
    entries = vault.log_entries(_lines(head.decode("utf-8", errors="ignore")))
    return entries[0]["date"] if entries else ""


def _text(root: Path, name: str, room: int) -> tuple[str | None, int]:
    """One file of the log and what it took of the archive bound; None for the text when it was not read.

    A file that was not read and still has a cost is larger than `room`.
    """
    if name == _LIVE:
        try:
            return vault.log_text(root) or "", 0
        except (OSError, UnicodeError):
            log.warning("the change log could not be read", exc_info=True)
            return None, 0
    try:
        data, _guard = vault.read_bounded_guarded_bytes(root, managed_join(f"_archive/logs/{name}"), limit=room)
        return _lines(data.decode("utf-8")), len(data)
    except vault.PathGuardError as error:
        if error.code == vault.PATH_GUARD_UNSAFE and room < ARCHIVE_BYTES:
            return None, room
        log.warning("an archive of the change log could not be read (%s)", error.code)
    except (OSError, UnicodeError):
        log.warning("an archive of the change log could not be read", exc_info=True)
    return None, 0


def _lines(text: str) -> str:
    return io.StringIO(text, newline=None).read()


def _rows(text: str, title: str) -> list[Entry]:
    if f"| {title}" not in text:
        return []  # most files name the page nowhere, and a search costs less than the split into entries
    return [
        {key: entry[key] for key in ("date", "op", "summary")}
        for entry in vault.log_entries(text) if entry["title"] == title
    ]


def _digest(entry: Entry) -> str:
    said = json.dumps([entry["date"], entry["op"], entry["summary"]], ensure_ascii=False)
    return hashlib.sha256(said.encode("utf-8")).hexdigest()[:32]


def _position(rows: list[Entry], mark: _Mark) -> int | None:
    """Where the marked entry stands. Of equal entries it is the one with as many equal ones below it as before."""
    equal = [index for index, row in enumerate(rows) if _digest(row) == mark.digest]
    if not equal:
        return None
    return equal[max(0, len(equal) - 1 - mark.below)]


def _sealed(name: str, mark: _Mark | None) -> str:
    said: list[Any] = [name, *(mark or ())]
    return _TOKEN + base64.urlsafe_b64encode(json.dumps(said).encode("utf-8")).decode("ascii").rstrip("=")


def _opened(more: str | None) -> tuple[str, _Mark | None]:
    if more is None:
        return _LIVE, None
    try:
        raw = more.removeprefix(_TOKEN)
        said = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except (ValueError, binascii.Error, RecursionError):
        raise StaleToken from None
    match said:
        case [str(name)]:
            return name, None
        case [str(name), str(digest), int(below)] if below >= 0:
            return name, _Mark(digest, below)
    raise StaleToken
