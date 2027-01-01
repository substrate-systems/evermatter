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
import sqlite3
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from . import originals, page_ids
from .kbdir import Layout, managed_join, managed_relative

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
    "fold-duplicate": CHANGED,
    "unfold-duplicate": CHANGED,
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
    "sample": NEITHER,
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

    def stamp(self, written: str) -> Stamp:
        """A bare date has no instant to display and sorts at the start of its recorded day."""
        if "T" in written:
            instant = dt.datetime.fromisoformat(written)
            if instant.tzinfo is None:
                raise ValueError("log timestamp has no offset")
            local = instant.astimezone(self.zone)
            return Stamp(local.astimezone(dt.UTC), local.date(), f"{local:%H:%M}")
        day = dt.date.fromisoformat(written)
        return Stamp(self._midnight(day).astimezone(dt.UTC), day, None)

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
            if self.changed is None or stamp.order > self.changed.order:
                self.changed = stamp
        elif self.kept is None or stamp.order < self.kept.order:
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
    #: Its current key: after `read_log`, that of today's layout. Old headings may lack the managed-root prefix.
    key: str
    #: Its last path outside the trash.
    home: str
    #: Its save was the one of an original file, or the one of a Source, which can hold a file.
    is_file: bool = False
    is_source: bool = False
    #: The log named it as a page, by an operation of the table. Any other name can be the one of a folder.
    is_page: bool = False
    facts: dict[object, Fact] = field(default_factory=dict)


@dataclass(eq=False)
class Row(Thing):
    collection_id: str
    key: str
    #: The page of its collection, followed through the log like any other.
    collection: Page
    canonical_path: str | None = None


class Import(NamedTuple):
    stamp: Stamp
    pages: tuple[Page, ...]


@dataclass
class LogReading:
    """What the log says of the asked days. `whole` is false when a file of it could not be read."""

    whole: bool
    store_unread: bool = False
    pages: list[Page] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    imports: list[Import] = field(default_factory=list)
    #: The page or folder of each entry whose operation the table does not name.
    others: list[Page] = field(default_factory=list)


def key_of(path: str) -> str:
    """The marked vault-relative key of a new log entry."""
    return "./" + path.removeprefix("./").removesuffix(".md")


def _entry_key(entry: Mapping[str, Any]) -> str:
    return key_of(entry["vault_path"]) if "vault_path" in entry else entry["path"]


def _page_key(entry: Mapping[str, Any]) -> str:
    """The key of what an entry saved. The entry of a kept file names the file, but later entries name its page."""
    if entry["op"] != "preserve":
        return _entry_key(entry)
    if "vault_path" in entry:
        return key_of(originals.sidecar_key(entry["vault_path"]))
    return originals.sidecar_key(entry["path"]).removesuffix(".md")


#: The two paths in the body of an entry that moves, trashes or recovers something, each written by `repr`.
_REPR = r"""('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""
_BOTH_ENDS = re.compile(rf"\w+ (directory )?{_REPR} → {_REPR} via ")
#: Older import entries can carry one destination per line in their body.
_IMPORT_PATH = re.compile(r"- .+ -> (.+) sha256=[0-9a-f]{64}")


class Paths:
    """The path of today for a path that the log holds. A relayout moves pages without an entry and records their paths."""

    def __init__(self, vault_root: Path) -> None:
        from . import relayout_record

        self._root = vault_root
        self._relayouts = relayout_record.load(vault_root)
        self._keys: dict[str, str] = {}

    def today(self, path: str) -> str:
        return self._relayouts.place_today(path)

    def holds(self, path: str) -> bool:
        from .vault_store import read as store_read

        return store_read.holds_file(self._root, path)

    def key(self, key: str) -> str:
        """The key of today. An old heading becomes exact only when no page outside the managed root shares its words."""
        if not self._relayouts.steps:
            return key
        if key not in self._keys:
            new = self.settled(key)
            shared = new != key and not key.startswith("./") and any(map(self.holds, (f"{key}.md", key)))
            self._keys[key] = key if shared else new
        return self._keys[key]

    def settled(self, key: str) -> str:
        """The key of today as the record of the relayouts alone gives it, without a look at what the memory holds.

        `key` gives this or `key` itself. So a caller can rule a key out first, and pay a lookup only for a likely one.
        """
        if not self._relayouts.steps:
            return key
        path = key[2:] if key.startswith("./") else managed_join(key, layout=Layout.NESTED)
        new = next((new for old in (f"{path}.md", path) if (new := self.today(old)) != old), None)
        return key if new is None else key_of(new)

    def places(self, key: str) -> tuple[str, ...]:
        """The paths that a key can stand for: a page or a file, below the managed root or outside it."""
        if key.startswith("./"):
            bases = [key[2:]]
        else:
            before = [managed_join(key, layout=Layout.NESTED)] if self._relayouts.steps else []
            bases = [*before, managed_join(key), key]
        return tuple(dict.fromkeys(self.today(path) for base in bases for path in (f"{base}.md", base)))

    def headings(self, path: str) -> tuple[str, ...]:
        """How an old heading can name a path: without the managed root, also the root from before a relayout."""
        now = managed_relative(path)
        return tuple(dict.fromkeys((now, managed_relative(path, layout=Layout.NESTED)))) if self._relayouts.steps else (now,)


class _Tracks:
    """The pages that the log speaks of, each under the key of today for its path at that point of the log."""

    def __init__(self, paths: Paths) -> None:
        self.paths = paths
        self.pages: dict[str, Page] = {}
        self.seen: list[Page] = []
        #: The Sources of other days that no entry of the asked days names: the settled key of each, with its key at
        #: this point of the log. They are no pages here, so the reply reads and decides nothing for them. A memory
        #: holds far more of them than a range of days does, and each page costs its reader a read and some lookups.
        self.sources: dict[str, str] = {}

    def get(self, key: str) -> Page | None:
        # `paths.key` can look a page up. It gives `key` or its settled form, so a key that names no page costs nothing.
        page = None
        if key in self.pages or self.paths.settled(key) in self.pages:
            page = self.pages.get(self.paths.key(key))
        if page is None and key.startswith("./"):
            for legacy in self.paths.headings(key[2:]):
                if legacy in self.pages and self._legacy_matches(key, legacy):
                    page = self.pages.pop(legacy)
                    self.pages[self.paths.key(key)] = page
                    page.key = page.home = key
                    break
        return page

    def at(self, key: str) -> Page:
        page = self.get(key)
        if page is None:
            page = self.pages[self.paths.key(key)] = Page(key, key, is_source=self._was_source(key))
            self.seen.append(page)
        return page

    def source_of_another_day(self, key: str) -> None:
        """Remember that a Source was saved at `key` outside the asked days. Its next save is then a revision."""
        page = self.get(key)
        if page is None:
            self.sources[self.paths.settled(key)] = key
        else:
            page.is_page = page.is_source = True

    def _was_source(self, key: str) -> bool:
        """Whether a Source of another day stands at `key`. It becomes a page of the asked days with this call."""
        found = next((name for name in (self.paths.key(key), self.paths.settled(key)) if name in self.sources), None)
        if found is None and key.startswith("./"):
            found = next((legacy for legacy in self.paths.headings(key[2:])
                          if legacy in self.sources and self._legacy_matches(key, legacy)), None)
        if found is None:
            return False
        del self.sources[found]
        return True

    def _legacy_matches(self, exact: str, legacy: str) -> bool:
        alternate = managed_join(legacy) if exact[2:] == legacy else legacy
        return alternate == exact[2:] or not any(map(self.paths.holds, (alternate + ".md", alternate)))

    def follow(self, entry: Mapping[str, Any], how: str) -> bool:
        """Move what an entry moved. The trash is a place like any other, from which a recovery brings a page back.

        False for an entry whose two places cannot be read, as one that somebody edited by hand can be: nothing moves.
        """
        ends = _BOTH_ENDS.match(entry["body"])
        if ends is None:
            return True
        try:
            places = ast.literal_eval(ends[2]), ast.literal_eval(ends[3])
        except (SyntaxError, ValueError):
            return False
        if not all(isinstance(place, str) for place in places):
            return False
        old, new = map(key_of, places)
        if how == RESTORED:
            new = _entry_key(entry)
        folder = ends[1] is not None or " kind=directory" in entry["body"]
        if not folder and self.get(old) is None:
            # An older kept Markdown file can have no page, so its own name moves.
            page_old, page_new = (key_of(originals.sidecar_key(place)) for place in places)
            if (file := self.get(page_old)) is not None and file.is_file:
                old, new = page_old, page_new
        for name in (old, *self.paths.headings(old[2:])):
            for key, below in self._below(name, folder=folder):
                if name != old and not self._legacy_matches(old + below, name + below):
                    continue
                page = self.pages.pop(key)
                page.key = new + below
                page.removed = how == TRASHED
                if not page.removed:
                    page.home = page.key
                self.pages[self.paths.key(page.key)] = page
            for key, below in self._sources_below(name, folder=folder):
                if name != old and not self._legacy_matches(old + below, name + below):
                    continue
                del self.sources[key]
                self.sources[self.paths.settled(new + below)] = new + below
        return True

    def _sources_below(self, old: str, *, folder: bool) -> list[tuple[str, str]]:
        """`_below` for the Sources of other days. It compares names and looks nothing up."""
        if not folder:
            now = self.paths.settled(old)
            return [(now, "")] if now in self.sources else []
        return [(key, named[len(old):]) for key, at in self.sources.items()
                if (named := next((name for name in (at, key) if name.startswith(f"{old}/")), None)) is not None]

    def _below(self, old: str, *, folder: bool) -> list[tuple[str, str]]:
        """The tracked keys at or below `old`, each with its rest. A relayout can stand between a page and a folder's move."""
        if not folder:
            if old not in self.pages and self.paths.settled(old) not in self.pages:
                return []
            now = self.paths.key(old)
            return [(now, "")] if now in self.pages else []
        found = []
        for key, page in self.pages.items():
            named = next((name for name in (page.key, key) if name.startswith(f"{old}/")), None)
            if named is not None:
                found.append((key, named[len(old):]))
            elif old in (page.key, key) and not page.is_page:
                found.append((key, ""))
        return found

    def settle(self) -> None:
        """Name every page by the layout of today."""
        for page in self.seen:
            page.key, page.home = self.paths.key(page.key), self.paths.key(page.home)


def read_log(vault_root: Path, days: Days, paths: Paths | None = None) -> LogReading:
    """The pages, facts, rows and imports that the log says were kept or changed in `days`, as they stand now."""
    from . import vault
    from .collection_store.connection import CollectionStoreError, CollectionStoreUnavailable

    files = []
    store_unread = False
    try:
        files.extend(vault.operation_log_files(vault_root))
    except (CollectionStoreError, CollectionStoreUnavailable, sqlite3.Error):
        store_unread = True
        files.append(None)
    except (OSError, ValueError):
        files.append(None)
    reading = LogReading(whole=None not in files, store_unread=store_unread)
    tracks = _Tracks(paths or Paths(vault_root))
    rows: dict[tuple[str, str], Row] = {}
    chunks: set[str] = set()
    for entry in _oldest_first(files):
        try:
            stamp = days.stamp(entry["date"])
        except ValueError:
            continue
        how, inside = LOG_OPERATIONS.get(entry["op"]), stamp in days
        if how in (MOVED, TRASHED, RESTORED):
            # A move that cannot be followed leaves its page under a name that it no longer has.
            reading.whole = tracks.follow(entry, how) and reading.whole
        elif how == FACT:
            how = _read_fact(tracks, entry, stamp, inside)
        elif how == ROW:
            how = _read_row(rows, tracks, entry, stamp, inside)
        elif entry["op"] == "adopt-copy":
            provenance = entry.get("provenance") or {}
            chunk = provenance.get("import_chunk")
            if inside and (not isinstance(chunk, str) or chunk not in chunks):
                copied = provenance.get("paths")
                if not isinstance(copied, list):
                    copied = [match[1] for line in entry["body"].splitlines() if (match := _IMPORT_PATH.fullmatch(line))]
                pages = tuple(tracks.at(key_of(path)) for path in copied if isinstance(path, str))
                for page in pages:
                    page.is_page = True
                reading.imports.append(Import(stamp, pages))
            if isinstance(chunk, str):
                chunks.add(chunk)
        elif how in (KEPT, CHANGED) and inside:
            page = tracks.at(_page_key(entry))
            page.is_page = True
            # A revision of a Source logs `add` again, at the same path. Its body names the hashes of the page before
            # and after, so two revisions of one second are two entries and a repeated write of one revision is one.
            page.count(CHANGED if page.is_source else how, stamp)
            page.is_source = page.is_source or entry["op"] == "add"
            page.is_file = page.is_file or entry["op"] == "preserve"
        elif entry["op"] == "add":
            tracks.source_of_another_day(_page_key(entry))
        if inside and how is None:
            reading.others.append(tracks.at(_entry_key(entry)))
    tracks.settle()
    reading.pages = tracks.seen
    reading.rows = [row for row in rows.values() if row.stamp]
    for row in reading.rows:
        if row.canonical_path is not None:
            row.canonical_path = tracks.paths.today(row.canonical_path)
    return reading


def _oldest_first(files: list[list[dict[str, Any]] | None]) -> Iterator[dict[str, Any]]:
    """Every entry, from the oldest file to the live log, and in each file in the order in which it was written.

    `vault.operation_log_files` knows that order from how the writer places an entry. The stamps do not tell it: an
    entry can carry an earlier time than the one written before it. An archive's name tells no order between the
    files, its newest entry does.
    """
    live, *archives = [entries or [] for entries in files] or [[]]
    archives.sort(key=lambda entries: max((entry["date"] for entry in entries), default=""))
    for entries in (*archives, live):
        yield from reversed(entries)


def _read_fact(tracks: _Tracks, entry: Mapping[str, Any], stamp: Stamp, inside: bool) -> str | None:
    """Count one `observe` entry; returns what its operation counts as, None for an unknown one."""
    operation, head = fact_of_entry(entry["body"])
    how = FACT_OPERATIONS.get(operation)
    if how == REMOVED:
        page = tracks.get(_entry_key(entry))
        if head is not None and page is not None and head in page.facts:
            page.facts[head].removed = True
    elif inside and how in (KEPT, CHANGED):
        page = tracks.at(_entry_key(entry))
        page.is_page = True
        facts = page.facts
        fact = facts.setdefault(object() if head is None else head, Fact(head))
        fact.count(how, stamp)
        fact.removed = False
    return how


def _read_row(rows: dict[tuple[str, str], Row], tracks: _Tracks, entry: Mapping[str, Any], stamp: Stamp,
              inside: bool) -> str:
    """Count a readable audit event. Without its identity there is no row to admit."""
    try:
        event = json.loads(entry["body"][entry["body"].index("{"):])
        collection_id, key, manifest_path = event["collection_id"], event["item_key"], event["manifest_path"]
        before, after = event["before_item_hash"], event["after_item_hash"]
    except (ValueError, KeyError, TypeError):
        return NEITHER
    if key is None:
        return NEITHER
    if not all(isinstance(value, str) for value in (collection_id, key, manifest_path)):
        return NEITHER
    identity = collection_id, key
    row = rows.get(identity)
    if row is None:
        if not inside or after is None:
            return NEITHER
        row = rows[identity] = Row(
            collection_id, key, tracks.at(key_of(manifest_path)))
    if (at := tracks.get(key_of(manifest_path))) is not None:
        row.collection = at
    if isinstance(canonical := event.get("canonical_path"), str) and canonical:
        row.canonical_path = canonical
    row.removed = after is None and before is not None
    if row.removed or after is None or not inside:
        return NEITHER
    how = KEPT if before is None else CHANGED
    row.count(how, stamp)
    return how
