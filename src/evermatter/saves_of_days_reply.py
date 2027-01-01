"""`inspect_memory(operation="saves.on_day")`: what was kept and changed on some days, for the owner.

The reply counts each thing once, lists the newest ones by their present names, and says what its records
cannot show. It names nothing that is gone and nothing in a closed folder.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    access,
    capabilities,
    originals,
    page_ids,
    preserve,
    saves_of_days_rows,
    source_corrections,
    time_zone_setting,
    vault,
)
from .cli_ops import OpError
from .collection_store.connection import CollectionStoreError, CollectionStoreUnavailable
from .held_fs import vault_name_key
from .obsidian_links import link_label
from .saves_of_days import (
    CHANGED,
    KEPT,
    REMOVED,
    Days,
    Fact,
    Import,
    LogReading,
    Page,
    Paths,
    Stamp,
    Thing,
    read_log,
)
from .saves_of_days_rows import Item, Rows

#: The most days one call covers and the most items its reply lists. Bounds on the reading and on the reply.
MOST_DAYS = 31
MOST_ITEMS = 50
#: The most characters of a fact that its item shows.
MOST_FACT_CHARS = 160

_KEPT_KINDS = (("note", "notes"), ("fact", "facts"), ("file", "files"), ("row", "rows"))  # nosemgrep: ep-word-set -- the reply's own closed kinds, singular and plural.
_CHANGED_KINDS = (("page", "pages"), ("fact", "facts"), ("row", "rows"))  # nosemgrep: ep-word-set -- the reply's own closed kinds, singular and plural.

_LOST_PAGE = "a page that can no longer be found"
_NOT_COVERED = (
    "The list covers only what you may open. It can miss saves without a log entry or with an unreadable entry, evidence under raw protection, "
    "older imports without file paths, a replaced Source whose present version is not certain, a page that is gone or a kept file without labels if a rule for you could apply to it, "
    "waiting uploads, and waiting or failed saves from other sign-ins."
)
_UNCERTAIN = "The page is not certain."
_STORE_READ_FAILURES = (CollectionStoreError, CollectionStoreUnavailable, sqlite3.Error)


def reply(vault_root: Path, first: str | None = None, last: str | None = None,
          now: dt.datetime | None = None, *, continuation: str | None = None) -> dict[str, Any]:
    """What was kept and changed from `first` to `last`, two dates in the owner's time zone; by default today."""
    from . import write_intake
    from .governance.principal import effective_principal

    root = Path(vault_root)
    review = capabilities.active_call_text("review_memory", {"mode": "queued-write"})
    who = effective_principal()
    _require_owner(root, who, review)
    cursor = _cursor(continuation)
    if cursor:
        first = cursor["from"] if first is None else first
        last = cursor["to"] if last is None else last
    zone = time_zone_setting.current(root)
    days, today = _asked_days(first, last, zone, now or dt.datetime.now(dt.UTC))
    paths = None
    try:
        paths = Paths(root)
        log = read_log(root, days, paths)
    except _STORE_READ_FAILURES:
        log = LogReading(whole=False, store_unread=True)
    except (OSError, ValueError):
        log = LogReading(whole=False)  # Without the record of a relayout no older heading leads to its page.
    pages = _Pages(root, paths)
    rows = saves_of_days_rows.read_rows(root, days, log.rows, pages.may_hold, pages.admits_collection)
    start, end = days.bounds()
    queue = write_intake.accepted_saves(root, who, start.timestamp(), end.timestamp())
    try:
        pages.decide(log.pages)
        kept, changed, removed, items = _read_pages(pages, log.pages)
        imports = _visible_imports(pages, log.imports)
        others = (0 if rows.unread else rows.others) + sum(pages.find(page) is not None for page in log.others)
        if imports:
            kept["file"] += imports.fields()["count"]
            items.append(imports)
        items = sorted([*items, *rows.items], key=lambda item: item.stamp.order, reverse=True)
        # Only the lines of this reply are built: a name costs a read of its page, and the list can hold many more.
        offset = cursor.get("offset", 0)
        shown = [_shown(item) for item in items[offset:offset + MOST_ITEMS]]
    except _STORE_READ_FAILURES:
        log.whole = False
        log.store_unread = True
        kept, changed, removed, others, items, shown = Counter(), Counter(), 0, 0, [], []
    result: dict[str, Any] = {
        "outcome": " ".join((
            _lead(_when(days, today), days, log, rows, kept, changed, removed, others), *_queue_sentences(queue))),
        "from": days.first.isoformat(),
        "to": days.last.isoformat(),
        "time_zone": zone.name or "UTC",
        "not_covered": _NOT_COVERED,
    }
    result["limits"] = list(_limits(log, rows, zone))
    _page_result(result, items, shown, cursor)
    if any(count for name, count in queue.items() if name != "state"):
        result["next_call"] = review
    return result


def _cursor(continuation: str | None) -> dict[str, Any]:
    if continuation is None:
        return {}
    try:
        cursor = json.loads(continuation)
        if (isinstance(cursor, dict) and set(cursor) == {"from", "to", "snapshot", "offset"}
                and all(isinstance(cursor[key], str) for key in ("from", "to", "snapshot"))
                and type(cursor["offset"]) is int and cursor["offset"] > 0):
            return cursor
    except (TypeError, ValueError):
        pass
    raise OpError("INVALID_SAVED_DAYS_CONTINUATION", "the continuation is invalid",
                  "Start the list again with the dates you want.")


def _page_result(result: dict[str, Any], items: Sequence[Item], shown: list[dict[str, Any]], cursor: dict[str, Any]) -> None:
    """Put the lines of this reply into `result`. Resume only if the list still holds the same things in the same order.

    The snapshot is taken over the counts and over each line's time and mark, never over its name: that would read
    the page of every line for each reply. A page that was renamed since shows its new name.
    """
    scope = {"from": result["from"], "to": result["to"]}
    offset = cursor.get("offset", 0)
    end = offset + MOST_ITEMS
    if cursor or end < len(items):
        marks = [[item.stamp.order.isoformat(), item.stamp.day.isoformat(), item.mark] for item in items]
        snapshot = hashlib.sha256(json.dumps([result, marks], sort_keys=True).encode()).hexdigest()
        if cursor and (cursor != {**scope, "offset": offset, "snapshot": snapshot} or offset >= len(items)):
            raise OpError("STALE_SAVED_DAYS_SNAPSHOT", "the list changed since the previous reply",
                          "Start the list again with the same dates.")
        if end < len(items):
            result["not_listed"] = len(items) - end
            result["continuation"] = json.dumps({**scope, "offset": end, "snapshot": snapshot}, sort_keys=True)
    result["items"] = shown


def _require_owner(root: Path, who: Any, review: str) -> None:
    """Refuse a login that something could be withheld from: the counts and names here cover the whole memory.

    `caller_restricted` decides it, never whether a release filter exists: inside a read of the store that filters
    the owner too.
    """
    from .governance import egress
    from .governance.principal import OWNER_AUDIENCE

    if who.resolved and who.audience_id == OWNER_AUDIENCE and not egress.caller_restricted(root, principal=who):
        return
    raise OpError("SAVED_DAYS_OWNER_ONLY", "only a login of the owner without limits can list what was kept on a day",
                  f"For the saves that this app sent itself, use {review}.")


def _asked_days(first: str | None, last: str | None, zone: time_zone_setting.Zone,
                now: dt.datetime) -> tuple[Days, dt.date]:
    """The days that a call asks for, and today in the same zone."""
    from .collection_store import import_time

    tz = import_time.zone(zone.name) if zone.name else None
    tz = tz or dt.UTC
    if first is None and last is not None:
        raise OpError("INVALID_DAYS", "`to` was given without `from`", "Give the first day in `from` too (`from_day` outside MCP).")
    today = now.astimezone(tz).date()
    start = today if first is None else _date("from", first)
    end = start if last is None else _date("to", last)
    if end < start:
        raise OpError("INVALID_DAYS", "`to` is before `from`", "Give the first day in `from` and the last one in `to`.")
    if (end - start).days >= MOST_DAYS:
        raise OpError("INVALID_DAYS", f"one call covers at most {MOST_DAYS} days", "Ask for a shorter range, one call each.")
    if start.year == dt.MINYEAR or end.year == dt.MAXYEAR:
        # The day before the first and the day after the last have no date, and the readers reckon with both.
        raise OpError("INVALID_DAYS", "the first and the last year of the calendar cannot be asked",
                      f"Ask for days from the year {dt.MINYEAR + 1} to the year {dt.MAXYEAR - 1}.")
    return Days(start, end, tz), today


def _date(name: str, value: str) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise OpError("INVALID_DAYS", f"`{name}` is not a date", f"Write `{name}` as year, month and day: 2026-12-24.") from None


class _Place(NamedTuple):
    """Where a page of the log is now, for a caller who may open it. None as the path: it is gone, or not certain."""

    path: str | None
    #: The paths that this answer rests on. The caller may open each of them.
    asked: tuple[str, ...]
    uncertain: bool = False
    #: Whether the page speaks for a Source that it replaced.
    for_another: bool = False


class _Pages:
    """Where the pages of the log are now and what they are called, for this caller.

    Each path gets the release decision that a read of the page gets. A page that this withholds has no place here, so
    nothing that is counted or said can come from it. A page that is gone is decided by its last path alone.
    A kept file and the page that describes it are one saved thing under the page's name, and need both decisions.
    """

    def __init__(self, root: Path, paths: Paths | None) -> None:
        from .governance import egress, lifecycle, policy

        self._root = root
        self._paths = paths
        self._plane = {"policy": policy.load(root), "tombstones": lifecycle.tombstoned_paths(root)}
        self._outside = access.outside_excluded(root, None)
        self._release = egress.stored_row_filter(root)
        self._held: dict[str, bool] = {}
        #: The release level of a path: `RELEASE_FLOOR` for a held page that may be named, and its own when it is gone.
        self._levels: dict[str, int] = {}
        self._whole: dict[str, bool] = {}
        self._places: dict[int, _Place | None] = {}
        self._pairs: dict[tuple[str, bool], tuple[str, ...]] = {}
        self._read: dict[str, tuple[Mapping[str, Any], str]] = {}
        self._facts: dict[str, dict[str, str]] = {}

    def may_hold(self, path: str) -> bool:
        """Whether the path alone leaves the page open: no closed folder and no raw protection."""
        from .governance import raw_protection

        return (self._outside is None or self._outside(path)) and not raw_protection.marked(path)

    def decide(self, found: Iterable[Page]) -> None:
        """Decide the pages of a whole list at once, then find each of them."""
        found = list(found)
        self._decide([half for page in found for path in self._places_of(page, page.key) if self._holds(path)
                      for half in self._pair(path, page.is_file)])
        for page in found:
            self.find(page)
        with_facts = [place for page in found if page.facts and (place := self.find(page)) is not None]
        self._decide_whole([path for place in with_facts for path in place.asked])

    def _places_of(self, page: Page, key: str) -> tuple[str, ...]:
        """The paths that a key of this page can stand for. A kept Markdown file has another name than its page."""
        places = self._paths.places(key)
        if not page.is_file:
            return places
        return *places, *(file for path in places for file in preserve.markdown_originals(path))

    def _pair(self, path: str, kept_file: bool = False) -> tuple[str, ...]:
        """The page of a kept file and the file, for the path of either; for any other path, the path alone.

        `kept_file` says that the log calls the saved thing a file.
        """
        if (path, kept_file) not in self._pairs:
            file = path
            page = self._page_of(path, kept_file)
            if page is None and (file := self._file_of(path, kept_file)) is not None:
                page = path
            self._pairs[path, kept_file] = (path,) if page is None else (page, file)
        return self._pairs[path, kept_file]

    def _page_of(self, file: str, kept_file: bool) -> str | None:
        """The page that describes a file, if one stands beside it."""
        from .governance import membership

        beside = [path for path in membership.page_places(file) if self._holds(path)]
        if originals.is_note_path(file):
            for path in beside:
                if self._named_file(path) == file:
                    return path
            # Any note can have a name that ends in `-notes`, so without the word of the log such a page proves nothing.
            beside = [path for path in beside if kept_file or path == f"{file}.md"]
        if not beside:
            return None
        try:
            found = {vault_name_key(page.rel_path)
                     for page in membership.describing_pages(self._root, file, proven=True)}
        except membership.MembershipUnresolved:
            return beside[0]  # Nobody can read the page now, so it is no saved thing of its own.
        return next((path for path in beside if vault_name_key(path) in found), None)

    def _file_of(self, page: str, kept_file: bool) -> str | None:
        """The file that a page describes: the one that it names, or for an older page one that it is named after."""
        if not originals.is_note_path(page) or not self.may_hold(page) or not self._holds(page):
            return None
        if (named := self._named_file(page)) is not None:
            return named
        after = (page[:-3], *(preserve.markdown_originals(page) if kept_file else ()))
        return next((file for file in after if self._holds(file) and self._page_of(file, kept_file) == page), None)

    def _named_file(self, page: str) -> str | None:
        """The file that a page beside it names. A page elsewhere only refers to the file."""
        from .governance import membership

        named = originals.note_original(self._parsed(page)[0])
        named = None if named is None else self._paths.today(named)
        return named if named is not None and named != page and page in membership.page_places(named) else None

    def _holds(self, path: str) -> bool:
        if path not in self._held:
            self._held[path] = self._paths.holds(path)
        return self._held[path]

    def _decide(self, paths: Iterable[str]) -> None:
        from .governance import egress

        new = [path for path in dict.fromkeys(paths) if path not in self._levels]
        self._levels.update(dict.fromkeys(new, egress.LEVEL_NONE))
        allowed = [path for path in new if self.may_hold(path)]
        held = [path for path in allowed if self._holds(path)]
        for path in held if self._release is None else egress.admitted(self._release, held):
            self._levels[path] = egress.RELEASE_FLOOR
        for path in allowed:
            # The labels of a lost page, or of a file that has none, are unknown. The list shows neither one's content,
            # so there a rule withholds it only when it is about this caller.
            if self._levels[path] < egress.RELEASE_FLOOR and not (originals.is_note_path(path) and self._holds(path)):
                self._levels[path] = egress.release_level_for_mention(self._root, path, **self._plane)

    def open(self, path: str) -> bool:
        from .governance import egress

        self._decide([path])
        return self._levels[path] >= egress.RELEASE_FLOOR

    def _decide_whole(self, paths: Iterable[str]) -> None:
        from .governance import egress

        paths = [path for path in dict.fromkeys(paths) if path not in self._whole]
        read = {path for path in paths if originals.is_note_path(path) and self._holds(path)}
        whole = egress.release_among(self._root, sorted(read), level=egress.LEVEL_FULL, require_unstripped=True) if read else ()
        for path in paths:
            self._whole[path] = path in whole if path in read else (
                egress.release_level_for_mention(self._root, path, **self._plane) >= egress.LEVEL_FULL)

    def whole(self, place: _Place) -> bool:
        """Whether the caller may read every word there. Else its facts are not even counted."""
        self._decide_whole(place.asked)
        return all(self._whole[path] for path in place.asked)

    def find(self, page: Page) -> _Place | None:
        """The present place of a page, or of the page that speaks for a replaced Source; None when it is withheld."""
        if id(page) not in self._places:
            self._places[id(page)] = self._find(page)
        return self._places[id(page)]

    def _find(self, page: Page) -> _Place | None:
        last = self._places_of(page, page.home)
        if not all(map(self.may_hold, last)):
            return None
        held = tuple(path for path in self._places_of(page, page.key) if self._holds(path))
        # A page in the trash is judged by its copy there and by the path that it had.
        pairs = [self._pair(path, page.is_file) for path in ((*held, *last) if page.removed else held or last)]
        asked = tuple(dict.fromkeys(half for pair in pairs for half in pair))
        if not all(map(self.open, asked)):
            return None
        # Some disks answer to every spelling of one name.
        standing = list({vault_name_key(pair[0]): pair[0] for pair in reversed(pairs) if self._holds(pair[0])}.values())
        if page.removed or len(standing) != 1:
            return _Place(None, asked, uncertain=not page.removed and len(standing) > 1)
        try:
            speaking = source_corrections.speaking_path(self._root, standing[0])
        except source_corrections.SourceCorrectionUnavailable:
            return None
        said = self._pair(speaking)
        if not all(map(self.open, (speaking, *said))):
            return None
        return _Place(speaking, tuple(dict.fromkeys((*asked, *said))), for_another=speaking != standing[0])

    def admits_collection(self, page: Page) -> bool:
        """Whether the caller may know of a collection, at the place where the log leaves its definition."""
        return self.find(page) is not None

    def is_file(self, page: Page, path: str | None) -> bool:
        """Whether a saved thing is a file: its save was one, or the page of a saved Source keeps an original."""
        if page.is_file or not page.is_source or path is None:
            return page.is_file
        return originals.note_original(self._parsed(path)[0]) is not None

    def title(self, path: str) -> str:
        if not path.endswith(".md"):
            return Path(path).name
        frontmatter, body = self._parsed(path)
        return " ".join(vault.resolve_display_title(frontmatter, body, path).split())

    def facts(self, path: str) -> dict[str, str]:
        """The words of each fact of a page, by the head of its short id. Raises ValueError when they cannot be read."""
        from . import semantic_index

        if path not in self._facts:
            units = semantic_index.selected_parent_index_state(self._root, path).document.units
            self._facts[path] = {page_ids.part_head(unit.unit_ref): unit.content for unit in units if unit.unit_ref}
        return self._facts[path]

    def _parsed(self, path: str) -> tuple[Mapping[str, Any], str]:
        if path not in self._read:
            try:
                text, _guard = vault.read_guarded_text(self._root, self._root / path)
                self._read[path] = vault.parse_frontmatter(text)[:2]
            except (OSError, ValueError):
                self._read[path] = {}, ""
        return self._read[path]


def _read_pages(pages: _Pages, found: Iterable[Page]) -> tuple[Counter, Counter, int, list[Item]]:
    """The kept and changed things of the log by kind, the number of removed ones, and an item for each."""
    kept: Counter = Counter()
    changed: Counter = Counter()
    removed = 0
    items: list[Item] = []
    placed = [(page, place) for page in found if (page.stamp or page.facts) and (place := pages.find(page)) is not None]
    # One saved thing stands at a path: a replaced Source and the page that speaks for it, or a kept file and its page.
    # The page that stands there speaks first, then a save before a change, and the newest of these.
    at: dict[str, Page] = {}
    for page, place in sorted(((page, place) for page, place in placed if page.stamp is not None and place.path is not None),
                              key=lambda one: (one[1].for_another, one[0].kept is None, -one[0].stamp.order.timestamp())):
        at.setdefault(place.path, page)
    for page, place in placed:
        path, uncertain = place.path, place.uncertain
        if page.stamp is not None and (path is None or at[path] is page):
            if page.removed:
                removed += 1
            elif page.kept is not None:
                kept["file" if pages.is_file(page, path) else "note"] += 1
            else:
                changed["page"] += 1
            items.append(Item(page.stamp, lambda page=page, path=path, uncertain=uncertain:
                              _page_fields(pages, page, path, uncertain),
                              ["page", REMOVED if page.removed else _did(page), path or page.key, uncertain]))
        for fact in page.facts.values() if page.facts and pages.whole(place) else ():
            gone = page.removed or fact.removed and not _still_there(pages, fact, path)
            if gone:
                removed += 1
            else:
                (changed if fact.kept is None else kept)["fact"] += 1
            items.append(Item(fact.stamp, lambda fact=fact, path=path, gone=gone, key=page.key if uncertain else None:
                              _fact_fields(pages, fact, path, gone, key),
                              ["fact", REMOVED if gone else _did(fact), path or page.key, fact.head, uncertain]))
    return kept, changed, removed, items


def _still_there(pages: _Pages, fact: Fact, path: str | None) -> bool:
    try:
        return path is not None and fact.head in pages.facts(path)
    except ValueError:
        return False


def _did(thing: Thing) -> str:
    return CHANGED if thing.kept is None else KEPT


def _page_fields(pages: _Pages, page: Page, path: str | None, uncertain: bool) -> dict[str, Any]:
    if page.removed:
        return {"did": REMOVED, "kind": "file" if page.is_file else "page"}
    if path is None:
        if uncertain:
            return {"did": _did(page), "kind": "page", "name": page.key, "note": _UNCERTAIN}
        return {"did": _did(page), "kind": "page", "name": _LOST_PAGE}
    kind = "page" if page.kept is None else "file" if pages.is_file(page, path) else "note"
    return {"did": _did(page), "kind": kind, "name": pages.title(path)}


def _fact_fields(pages: _Pages, fact: Fact, path: str | None, gone: bool, uncertain_key: str | None) -> dict[str, Any]:
    if gone:
        return {"did": REMOVED, "kind": "fact"}
    said = {"did": _did(fact), "kind": "fact"}
    if uncertain_key is not None:
        return {**said, "name": "a fact", "page": uncertain_key, "note": _UNCERTAIN}
    if path is None:
        return {**said, "name": f"a fact on {_LOST_PAGE}"}
    title = pages.title(path)
    if fact.head is None:
        return {**said, "name": "a fact", "page": title}
    try:
        words = pages.facts(path).get(fact.head)
    except ValueError:
        return {**said, "name": "a fact whose words cannot be read now", "page": title}
    if words is None:
        return {**said, "name": f"a fact, no longer found under {title}"}
    return {**said, "name": _fact_words(words), "page": title}


def _fact_words(content: str) -> str:
    """The words of a fact as a person reads them: links by their label, on one line, at most `MOST_FACT_CHARS`."""
    # The writer stores a link by its full path; without an alias, the person reads the page's name.
    text = re.sub(
        r"!?\[\[([^\[\]]+)\]\]", lambda link: link_label(link[1]).rpartition("/")[2] if "|" not in link[1]
        else link_label(link[1]), content,
    )
    text = " ".join(text.split())
    if len(text) > MOST_FACT_CHARS:
        head = text[: MOST_FACT_CHARS - 1]
        text = (head.rpartition(" ")[0] or head).rstrip(" ,;:") + "…"
    return text


def _visible_imports(pages: _Pages, imports: Sequence[Import]) -> Item | None:
    shown: dict[str, Stamp] = {}
    for entry in imports:
        for page in entry.pages:
            place = pages.find(page)
            if place is None or place.path is None:
                continue
            previous = shown.get(place.path)
            if previous is None or entry.stamp.order > previous.order:
                shown[place.path] = entry.stamp
    if not shown:
        return None
    return Item(max(shown.values(), key=lambda stamp: stamp.order), lambda: {
        "did": KEPT, "kind": "import", "name": "files that an import copied", "count": len(shown)},
        ["import", sorted(shown)])


def _shown(item: Item) -> dict[str, Any]:
    fields = item.fields()
    for key in ("name", "page", "collection"):
        if isinstance(value := fields.get(key), str) and len(value) > MOST_FACT_CHARS:
            fields[key] = value[:MOST_FACT_CHARS - 1].rstrip() + "…"
    did = fields.pop("did")
    return {"day": item.stamp.day.isoformat(), "time": item.stamp.time or "time not recorded",
            "did": "since removed" if did == REMOVED else did, **fields}


def _lead(when: str, days: Days, log: LogReading, rows: Rows, kept: Counter, changed: Counter, removed: int,
          others: int) -> str:
    """The sentence of counts. A record that could not be read gives no number, and the sentence says so."""
    if not log.whole:
        if log.store_unread:
            return f"{when}: the number of saves is not known, because the store could not be read."
        return f"{when}: the number of saves is not known, because a file of the log of saves could not be read."
    unknown = "The number of rows is not known, because the store could not be read." if rows.unread else _missing_rows(rows)
    if not rows.unread:
        kept["row"], changed["row"] = rows.counts[KEPT], rows.counts[CHANGED]
        removed += rows.counts[REMOVED]
    clauses = [f"{things} {how}" for counts, kinds, how in ((kept, _KEPT_KINDS, KEPT), (changed, _CHANGED_KINDS, CHANGED))
               if (things := _and([_number(counts[one], one, many) for one, many in kinds if counts[one]]))]
    if removed:
        clauses.append(f"{_number(removed, 'thing', 'things')} since removed")
    if others:
        clauses.append(_number(others, "other change", "other changes"))
    if clauses:
        return " ".join(filter(None, (f"{when}: {', '.join(clauses)}.", unknown)))
    return unknown or f"No saves are recorded for {'that day' if days.first == days.last else 'those days'}."


def _missing_rows(rows: Rows) -> str:
    if not rows.missing:
        return ""
    return f"The rows of {_number(rows.missing, 'collection', 'collections')} are not counted, because {'it' if rows.missing == 1 else 'they'} could not be read."


def _when(days: Days, today: dt.date) -> str:
    first, last = days.first, days.last
    year = f" {last.year}" if last.year != today.year or first.year != last.year else ""
    end = f"{last.day} {last:%B}{year}"
    if first == last:
        return f"On {end}"
    start = f"{first.day}"
    if (first.year, first.month) != (last.year, last.month):
        start += f" {first:%B}"
    if first.year != last.year:
        start += f" {first.year}"
    return f"From {start} to {end}"


def _queue_sentences(queue: Mapping[str, Any]) -> Iterable[str]:
    """What became of the saves that this app sent and that did not land, by the day on which they were accepted."""
    if queue["state"] != "ready":
        yield "How many saves of this app failed is not known."
        return
    said = []
    for name, one, many in (("failed", "failed", "failed"), ("waiting", "waits", "wait"),
                            ("unconfirmed", "is not confirmed", "are not confirmed")):
        if count := queue[name]:
            subject = str(count) if said else f"{_number(count, 'save', 'saves')} of this app"
            said.append(f"{subject} {one if count == 1 else many}")
    if said:
        yield f"{_and(said)}."
    if count := queue["passed_over"]:
        subject = f"{count} more" if said else f"{_number(count, 'save', 'saves')} of this app"
        if count == 1:
            yield f"{subject} was refused, and a later save changed the same place. The review shows whether it still matters."
        else:
            yield f"{subject} were refused, and later saves changed the same places. The review shows whether they still matter."


def _limits(log: LogReading, rows: Rows, zone: time_zone_setting.Zone) -> Iterable[str]:
    if log.store_unread:
        yield "The store could not be read, so the list can lack items."
    elif not log.whole:
        yield "A file of the log of saves could not be read, so the list can lack items."
    if rows.unread:
        yield "The store could not be read, so the list can lack rows."
    elif rows.missing:
        yield "The rows of a collection that could not be read are not in the list."
    if zone.name is None:
        yield f"The days are in UTC, because {zone.why}."
    yield "Read not_covered before drawing a conclusion about a missing save."


def _number(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _and(parts: Sequence[str]) -> str:
    return " and ".join(filter(None, (", ".join(parts[:-1]), *parts[-1:])))
