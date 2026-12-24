"""The words of the reply: what the person can be told, what the assistant does next, and the lists in parts."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import passages
from .folders import HELPERS_ELSEWHERE, LAST, File
from .scan import Place, Scan
from .ties import ToRead
from .unpack import Stopped

#: The texts to read in one reply.
PART = 50
#: The size of a whole reply as JSON. It leaves room below 64 KB for what a connection wraps around it.
LIMIT_BYTES = 56 * 1024
#: The text of one place that is shown before the call asks for the place in full.
_SHOWN_CHARS = 12_000
#: No text is cut shorter than this at the end of a part. It waits for the next one instead.
_LEAST_BYTES = 2_000
_PATHS = 20

STRONGEST_ANSWER = (
    "The most you may ever claim after a removal: the words are gone wherever they were found as whole words, and a "
    "text with no link to these pages that says it in other words could still be there and was not read. For now "
    "nothing was removed."
)
NO_LINK = "Texts with no link to a found page were not read. They are in neither list."
REST_NOT_READ = "the rest of this file was not read for other words"
GONE = "(this text could not be read again; find again)"


@dataclass(frozen=True, slots=True)
class Position:
    """How far the lists have been handed out: places, texts to read, and signs of the entry that comes next."""

    place: int = 0
    item: int = 0
    offset: int = 0


class Outdated(Exception):
    """The text that a part of the list goes on with has changed."""


def steps(*, more: bool) -> list[str]:
    return [
        *(["Call again with the same arguments and `next` from to_read until a reply gives none. "
           "`full` of a place, given as `next`, fetches that place whole."] if more else []),
        "Read every text under to_read yourself: it can say the same in other words.",
        "Drop lookalikes, such as another person or thing with a similar name.",
        "Mark the exact sentence in each place. Leave every other sentence unmarked.",
        "Tell the person that the wordings themselves also go, as whole words, from the titles and file names of the pages "
        "you mark, from links to them, and from logs and stored replies that nobody marks. A longer word that holds them "
        "stays, so give each form with an ending as a wording.",
        "Show the person the marked sentences, what remains of each text and how many files were not checked.",
        "Ask the person before anything is removed. This release can find but not yet remove, so say that nothing was removed.",
        "Do not save what the person wants forgotten, nor a note that they asked.",
    ]


def summary(found: int, to_read: int, unchecked: int, *, elsewhere: bool, complete: bool) -> str:
    """The sentences that the assistant can repeat to the person as they are."""
    files = f"{_count(unchecked, 'file')} could not be checked"
    if complete:
        words = f"I found the words in {_count(found, 'place')}." if found else "I did not find the words."
        said = [f"{words} {_count(to_read, 'linked text')} still {'needs' if to_read == 1 else 'need'} reading, and {files}."]
    else:
        words = f"So far I found the words in {_count(found, 'place')}." if found else "No place that I read so far holds the words."
        said = ["The search ran out of time and is not complete yet.", words,
                f"{_count(unchecked, 'file')} still {'needs' if unchecked == 1 else 'need'} reading or could not be checked."]
    if elsewhere:
        said.append(f"I could not search {HELPERS_ELSEWHERE}.")
    return " ".join([*said, "Nothing was removed."])


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def not_checked(unchecked: Mapping[str, int], *, elsewhere: bool, states: int) -> dict[str, Any]:
    listed: dict[str, Any] = {
        "files": sum(unchecked.values()), "by_kind": dict(sorted(Counter(unchecked).items())),
    }
    left = [HELPERS_ELSEWHERE] if elsewhere else []
    if states:
        left.append(f"{_count(states, 'state folder')} of another memory, or of this one before its folder was moved")
    if left:
        listed["not_searched"] = left
    return listed


def clean(text: str) -> str:
    """`text` without half characters, which a file name or a damaged text can hold and a reply cannot."""
    return text.encode("utf-8", "replace").decode("utf-8")


def size(value: object) -> int:
    return len(json.dumps(value))


def _fitting(text: str, room: int) -> str:
    """As much of the start of a text as takes `room` bytes in a reply."""
    text = text[:room]
    while (taken := size(text)) > room:
        text = text[: max(1, len(text) * room // taken - 1)]
    return text


class Part:
    """One reply's share of the lists."""

    def __init__(self, scan: Scan, room: int) -> None:
        self.scan, self.room = scan, room
        self.found: list[dict[str, Any]] = []
        self.references: list[dict[str, Any]] = []
        self.to_read: list[dict[str, Any]] = []
        #: The check number of the text that the next part goes on with.
        self.going_on = ""

    def fill(self, at: Position, *, check: str, complete: bool) -> Position:
        """Add places, then texts to read, from `at` on while there is room and time. Gives where the next part starts."""
        run = self.scan.run
        while at.place < len(run.places):
            place = run.places[at.place]
            entry, text, now = self._time(lambda place=place: self.place(place), at)
            if entry is None:
                return at
            entry = {"number": at.place + 1, **entry}
            if "text_left_out" in entry:
                del entry["text_left_out"]
                entry["full"] = f"{run.name}:p{at.place}:0:0:{place.check[:16]}"
            reference = {"number": at.place + 1, "check": now or place.check}
            if "table" in entry:
                reference |= {"table": entry.pop("table"), "row": list(place.at.row)}
            left = self._put(self.found, entry, text, at.offset, check, place.check, size(reference))
            if left is None:
                return at
            self.references.append(reference)
            at = Position(at.place, at.item, left) if left else Position(at.place + 1, at.item)
            if left:
                return at
        while complete and at.item < len(run.ties.items) and len(self.to_read) < PART:
            item = run.ties.items[at.item]
            entry, text, now = self._time(lambda item=item: self.item(item), at)
            if entry is None:
                return at
            left = self._put(self.to_read, entry, text, at.offset, check, now, 0)
            if left is None:
                return at
            at = Position(at.place, at.item, left) if left else Position(at.place, at.item + 1)
            if left:
                return at
        return at

    def whole(self, number: int, offset: int, check: str) -> int | None:
        """List one place with all of its text. Gives where the rest starts, None without one."""
        place = self.scan.run.places[number]
        entry, text, now = self._time(lambda: self.place(place, full=True), (number, offset))
        if entry is None:
            return offset
        if check != now[:16] or place.hidden:
            raise Outdated
        entry.pop("table", None)
        return self._put(self.found, {"number": number + 1, **entry}, text, offset, check, now, 0) or None

    def _time(self, read: Any, at: object) -> tuple[dict[str, Any] | None, str, str]:
        """Read one text for the list, or nothing when the time is up. One that is too slow for a whole call is listed so."""
        run = self.scan.run
        if (self.found or self.to_read) and self.scan.clock.last():
            return None, "", ""
        try:
            read_ = read()
        except Stopped:
            if self.found or self.to_read:
                return None, "", ""
            if run.slow != at:
                run.slow = at
                return None, "", ""
            read_ = {"kind": "unknown"}, "(this text takes longer to read than one call may last)", ""
        run.slow = None
        return read_

    def _put(
        self, listed: list[dict[str, Any]], entry: dict[str, Any], text: str, offset: int, check: str, now: str, beside: int,
    ) -> int | None:
        """Add an entry with the text from `offset` on. Gives where its rest starts, 0 without one, None without room."""
        if offset:
            if check != now[:16]:
                raise Outdated
            entry["goes_on"] = "this is the next part of the text"
        rest, base = clean(text[offset:]), size(entry) + beside + 40
        if (self.found or self.to_read) and self.room < base + min(size(rest), _LEAST_BYTES):
            return None
        shown = _fitting(rest, max(self.room - base, _LEAST_BYTES))
        if rest or "read_with" not in entry:
            entry["text"] = shown
        self.room -= size(entry) + beside
        listed.append(entry)
        if len(shown) == len(rest):
            return 0
        self.going_on = now
        entry["signs_left"] = len(rest) - len(shown)
        return offset + len(shown)

    def place(self, place: Place, *, full: bool = False) -> tuple[dict[str, Any], str, str]:
        """A found place as it is listed, its text and its present check number."""
        scan = self.scan
        file = scan.places.file(place.at.file)
        if file is None:
            return {"kind": place.kind}, GONE, ""
        entry: dict[str, Any] = {"kind": place.kind, **self._stands(file), "where": []}
        named = place.at.start == 0 and not place.at.table and scan.wordings.in_name(file.path.name)
        if named:
            entry["where"].append("folder name" if file.directory else "file name")
        if file.directory or place.hidden:
            return entry | ({"not_shown": place.hidden} if place.hidden else {}), "", place.check
        unit = scan.again(place.at, place.kind)
        if unit is None:
            return entry, GONE, ""
        if unit.row is not None:
            entry["table"] = clean(unit.row.table.name)
        view = scan.shown(unit, full=full)
        now = unit.check
        if unit.lines:
            now = passages.check_of(*(text for _line, text in passages.entries(unit, passages.lines_with(unit, scan.wordings))))
        if view.hidden:
            return entry | {"not_shown": view.hidden}, "", now
        if view.withheld:
            entry["other_entries_not_shown"] = view.withheld
        entry["where"] += list(map(clean, view.where[:PART]))
        text = view.text
        if (unit.lines or unit.export) and view.more:
            entry["rest"] = REST_NOT_READ
        if not full and not unit.page:
            if view.more or len(text) > _SHOWN_CHARS:
                entry["text_left_out"] = True
            text = text[:_SHOWN_CHARS]
        return entry, text, now

    def item(self, item: ToRead) -> tuple[dict[str, Any], str, str]:
        """A text to read as it is listed. A page is only named, because the assistant reads it with its own tool."""
        text, scan = item.text, self.scan
        file = scan.places.file(text.at.file)
        if file is None:
            return {"kind": text.kind, "why": item.why}, GONE, ""
        entry: dict[str, Any] = {"kind": text.kind, **self._stands(file), "why": item.why}
        if text.hidden:
            return entry | {"not_shown": text.hidden}, "", ""
        if text.page and item.only is None:
            return entry | {"read_with": "read_page"}, "", ""
        if text.lines:
            shown = scan.entries_to_read(text).text
            return entry, shown, passages.check_of(shown)
        unit = scan.again(text.at, text.kind)
        if unit is None:
            return entry, GONE, ""
        only = None if item.only is None else frozenset(item.only)
        return entry, passages.all_of(unit, secrets=scan.keeps_secrets(file), only=only), unit.check

    def _stands(self, file: File) -> dict[str, str]:
        # The program names some files that it can build again after a commit's token, so only their folder is said.
        rebuilt = self.scan.places.rank(file) == LAST
        return {"folder": file.folder.label, "path": clean(file.rel.partition("/")[0] if rebuilt else file.rel)}

    def paths(self, addresses: list[Any]) -> list[dict[str, str]]:
        """Where the files stand that were not checked, as many as there is room for."""
        listed = []
        for address in addresses[:_PATHS]:
            file = self.scan.places.file(address.file)
            if file is not None:
                entry = self._stands(file)
                self.room -= size(entry) + 2
                if self.room < 0:
                    break
                listed.append(entry)
        return listed
