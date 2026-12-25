"""What the memory kept and changed on some days, read from the records of its saves.

`LOG_OPERATIONS` says what each operation of the log counts as. The names are the log's own protocol
names, never a vocabulary of the owner's. `vault.prepend_log_entry` takes them, and the test suite
refuses a name that the table does not hold.

`read_log` follows each page, fact and row through the log. `saves_of_days_reply` turns that into the answer.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from . import page_ids
from .kbdir import managed_split

KEPT, CHANGED, REMOVED, NEITHER = "kept", "changed", "removed", "neither"
#: Entries whose body says what they did: a fact by its operation, a row by its audit event.
FACT, ROW = "fact", "row"
#: Entries that move a page, take it away or bring it back. None of them is a save.
MOVED, TRASHED, RESTORED = "moved", "trashed", "restored"

LOG_OPERATIONS = {  # nosemgrep: ep-word-dict -- the log protocol's closed operation names, each with how it counts.
    "note": KEPT,
    "add": KEPT,
    "preserve": KEPT,
    "link": KEPT,
    "create_file": KEPT,
    "adopt-copy": KEPT,
    "edit": CHANGED,
    "multi_edit": CHANGED,
    "replace": CHANGED,
    "append_to_file": CHANGED,
    "create_file (overwrite)": CHANGED,
    "set_frontmatter_field": CHANGED,
    "observe": FACT,
    "record_memory": ROW,
    "plan_memory": ROW,
    "move_file": MOVED,
    "delete_file (trash)": TRASHED,
    "delete_directory (trash)": TRASHED,
    "recover_from_trash": RESTORED,
    "create_directory": NEITHER,
    "schema": NEITHER,
    "schema_memory": NEITHER,
    "maintain_memory": NEITHER,
    "adopt": NEITHER,
}

#: What each operation of an `observe` entry counts as.
FACT_OPERATIONS = {  # nosemgrep: ep-word-dict -- the closed operation names of `observe_memory` that write an entry.
    "add": KEPT,
    "insert": KEPT,
    "update": CHANGED,
    "supersede": CHANGED,
    "assess": NEITHER,
    "remove": REMOVED,
}

_FACT_ENTRY = "Structured semantic-unit "
_FACT_ENTRY_END = " via observe_memory."
_FACT_HEAD = " Unit "


def fact_entry_body(operation: str, unit_ref: str | None) -> str:
    """The body of an `observe` entry: its operation and the head of the unit's short id, never its words."""
    body = f"{_FACT_ENTRY}{operation}{_FACT_ENTRY_END}"
    return body if unit_ref is None else f"{body}{_FACT_HEAD}{page_ids.part_head(unit_ref)}."


def fact_of_entry(body: str) -> tuple[str, str | None]:
    """The operation of an `observe` entry and the head of its unit, None in an entry written before heads."""
    operation, _, rest = body.removeprefix(_FACT_ENTRY).partition(_FACT_ENTRY_END)
    head = rest.removeprefix(_FACT_HEAD).removesuffix(".")
    return operation, head if page_ids.is_part_head(head) else None


class Stamp(NamedTuple):
    """When something was written: an instant to sort by, the day that it counts for and its local time, if recorded."""

    order: dt.datetime
    day: dt.date
    time: str | None


@dataclass(frozen=True)
class Days:
    """The asked days, read in one time zone."""

    first: dt.date
    last: dt.date
    zone: dt.tzinfo

    def __contains__(self, stamp: Stamp) -> bool:
        return self.first <= stamp.day <= self.last

    def stamp(self, written: str, after: dt.datetime | None = None) -> Stamp:
        """The stamp of a written date or instant; a bare date sorts behind what was written before it."""
        if "T" in written:
            local = dt.datetime.fromisoformat(written).astimezone(self.zone)
            return Stamp(local, local.date(), f"{local:%H:%M}")
        day = dt.date.fromisoformat(written)
        start = self._midnight(day)
        return Stamp(start if after is None else max(start, after), day, None)

    def bounds(self) -> tuple[dt.datetime, dt.datetime]:
        """The first instant of the days and the first one after them."""
        return self._midnight(self.first), self._midnight(self.last + dt.timedelta(days=1))

    def _midnight(self, day: dt.date) -> dt.datetime:
        return dt.datetime.combine(day, dt.time(), self.zone)


@dataclass(eq=False, kw_only=True)
class Thing:
    """What the records say of one page, fact or row: its first save and its last change in the days, and its removal."""

    kept: Stamp | None = None
    changed: Stamp | None = None
    removed: bool = False

    def count(self, how: str, stamp: Stamp) -> None:
        if how == CHANGED:
            self.changed = stamp
        elif self.kept is None:
            self.kept = stamp

    @property
    def stamp(self) -> Stamp | None:
        return self.kept or self.changed


@dataclass(eq=False)
class Fact(Thing):
    #: The head of its short id, None in an entry written before heads.
    head: str | None


@dataclass(eq=False)
class Page(Thing):
    #: Its path as the log writes it: below the managed root, without `.md`.
    key: str
    #: Its last path outside the trash.
    home: str
    #: Its save was the one of an original file, or the one of a Source, which can hold a file.
    is_file: bool = False
    is_source: bool = False
    facts: dict[object, Fact] = field(default_factory=dict)


@dataclass(eq=False)
class Row(Thing):
    collection_id: str
    key: str
    manifest_path: str


class Import(NamedTuple):
    stamp: Stamp
    #: None when the entry holds no number.
    files: int | None


@dataclass
class LogReading:
    """What the log says of the asked days. `whole` is false when a file of it could not be read."""

    whole: bool
    pages: list[Page] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    imports: list[Import] = field(default_factory=list)
    #: The titles of the entries whose operation the table does not name.
    others: list[str] = field(default_factory=list)
    #: The entries whose date cannot be read, which no day can count.
    undated: int = 0


def key_of(path: str) -> str:
    """The title that an entry gives a vault path."""
    below = managed_split(path)
    return (path if below is None else below).removesuffix(".md")


#: The two paths in the body of an entry that moves, trashes or recovers something, each written by `repr`.
_REPR = r"""('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""
_BOTH_ENDS = re.compile(rf"\w+ (directory )?{_REPR} → {_REPR} via ")
#: Imports older than their provenance say their number in their fixed sentence.
_IMPORTED = re.compile(r"Copied (\d+) selected file")


class _Tracks:
    """The pages that the log speaks of, each under its present key."""

    def __init__(self) -> None:
        self.pages: dict[str, Page] = {}
        self.seen: list[Page] = []

    def at(self, key: str) -> Page:
        page = self.pages.get(key)
        if page is None:
            page = self.pages[key] = Page(key, key)
            self.seen.append(page)
        return page

    def follow(self, entry: Mapping[str, Any], how: str) -> None:
        """Move what an entry moved. The trash is a place like any other, from which a recovery brings a page back."""
        ends = _BOTH_ENDS.match(entry["body"])
        if ends is None:
            return
        old, new = key_of(ast.literal_eval(ends[2])), key_of(ast.literal_eval(ends[3]))
        if how == RESTORED:
            new = entry["path"]
        for key in self._below(old, folder=ends[1] is not None or " kind=directory" in entry["body"]):
            page = self.pages.pop(key)
            page.key = new + key[len(old):]
            page.removed = how == TRASHED
            if not page.removed:
                page.home = page.key
            self.pages[page.key] = page

    def _below(self, old: str, *, folder: bool) -> list[str]:
        if not folder:
            return [old] if old in self.pages else []
        return [key for key in self.pages if key.startswith(f"{old}/")]


def read_log(vault_root: Path, days: Days) -> LogReading:
    """The pages, facts, rows and imports that the log says were kept or changed in `days`, as they stand now."""
    from . import vault

    files = list(vault.operation_log_files(vault_root))
    reading = LogReading(whole=None not in files)
    tracks = _Tracks()
    rows: dict[tuple[str, str], Row] = {}
    chunks: set[str] = set()
    clock: dt.datetime | None = None
    for entry in _oldest_first(files):
        try:
            stamp = days.stamp(entry["date"], clock)
        except ValueError:
            reading.undated += 1
            continue
        clock = stamp.order
        how, inside = LOG_OPERATIONS.get(entry["op"]), stamp in days
        if how in (MOVED, TRASHED, RESTORED):
            tracks.follow(entry, how)
        elif how == FACT:
            how = _read_fact(tracks, entry, stamp, inside)
        elif how == ROW:
            how = _read_row(rows, entry, stamp) if inside else NEITHER
        elif entry["op"] == "adopt-copy":
            provenance = entry.get("provenance") or {}
            chunk = provenance.get("import_chunk")
            if inside and (chunk is None or chunk not in chunks):
                stated = _IMPORTED.match(entry["body"])
                files_filed = provenance.get("files", int(stated[1]) if stated else None)
                reading.imports.append(Import(stamp, files_filed if type(files_filed) is int else None))
            chunks.add(chunk)
        elif how in (KEPT, CHANGED) and (inside or entry["op"] == "add"):
            page = tracks.at(entry["path"])
            if inside:
                # A revision of a Source logs `add` once more.
                page.count(CHANGED if page.is_source else how, stamp)
            page.is_source = page.is_source or entry["op"] == "add"
            page.is_file = page.is_file or entry["op"] == "preserve"
        if inside and how is None:
            reading.others.append(entry["path"])
    reading.pages = [page for page in tracks.seen if page.stamp or any(fact.stamp for fact in page.facts.values())]
    reading.rows = [row for row in rows.values() if row.stamp]
    return reading


def _oldest_first(files: list[list[dict[str, Any]] | None]) -> Iterator[dict[str, Any]]:
    """Every entry, from the oldest file to the live log. An archive's name tells no order, its newest entry does.

    New entries stand on top, but at the end of a log that has no line of dashes under its head.
    """
    live, *archives = [entries or [] for entries in files]
    archives.sort(key=lambda entries: max((entry["date"] for entry in entries), default=""))
    for entries in (*archives, live):
        times = [entry["date"] for entry in entries if "T" in entry["date"]]
        yield from entries if times and times[0] < times[-1] else reversed(entries)


def _read_fact(tracks: _Tracks, entry: Mapping[str, Any], stamp: Stamp, inside: bool) -> str | None:
    """Count one `observe` entry; returns what its operation counts as, None for an unknown one."""
    operation, head = fact_of_entry(entry["body"])
    how = FACT_OPERATIONS.get(operation)
    if how == REMOVED:
        page = tracks.pages.get(entry["path"])
        if head is not None and page is not None and head in page.facts:
            page.facts[head].removed = True
    elif inside and how in (KEPT, CHANGED):
        facts = tracks.at(entry["path"]).facts
        fact = facts.setdefault(object() if head is None else head, Fact(head))
        fact.count(how, stamp)
        fact.removed = False
    return how


def _read_row(rows: dict[tuple[str, str], Row], entry: Mapping[str, Any], stamp: Stamp) -> str | None:
    """Count the audit event of one row; returns what it counts as, None when the event cannot be read."""
    try:
        event = json.loads(entry["body"][entry["body"].index("{"):])
        collection_id, key, manifest_path = event["collection_id"], event["item_key"], event["manifest_path"]
        before, after = event["before_item_hash"], event["after_item_hash"]
    except (ValueError, KeyError, TypeError):
        return None
    if key is None or after is None:
        return NEITHER
    row = rows.setdefault((collection_id, key), Row(collection_id, key, manifest_path))
    how = KEPT if before is None else CHANGED
    row.count(how, stamp)
    return how
