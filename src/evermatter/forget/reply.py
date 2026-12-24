"""The words of the reply: what the person can be told, what the assistant does next, and the lists in parts."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import folders, passages
from .folders import HELPERS_ELSEWHERE, LAST, Address, File
from .passages import Unit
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
#: What the names of the fields with the words may take. A stored name can be as long as a text.
_WHERE_BYTES = 3_000
_NAME_CHARS = 200
_ROW_PARTS = 20
_NUMBERS_NAMED = 20

STRONGEST_ANSWER = (
    "The most you may ever claim after a removal: the words are gone wherever they were found as whole words, but "
    "for what the notes say can still be there, and a text with no link to these pages that says it in other words "
    "could still be there and was not read. For now "
    "nothing was removed."
)
NO_LINK = "Texts with no link to a found page were not read. They are in neither list."
LAST_LOOK = (
    "A page or save that was stored or moved while the search made its last look over the files can be missing from these lists."
)
DELETED_ROWS = "Bytes of rows that were deleted earlier can still stand in a database file."
KEPT_BACK = (
    "Texts that belong to a folder closed to assistants, or that name no page while one is closed, are linked to a found place "
    "too. They are not listed and count as not read."
)
TOO_SLOW = "too slow to show: this text takes longer to read than one call may last"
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
    """The bytes of a value in the reply, which is JSON in UTF-8."""
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8", "surrogatepass"))


def numbers(listed: Sequence[int]) -> str:
    """Numbers of what the call gave, as many as a sentence can hold."""
    named = ", ".join(map(str, listed[:_NUMBERS_NAMED]))
    return named if len(listed) <= _NUMBERS_NAMED else f"{named} and {len(listed) - _NUMBERS_NAMED} more"


def _fitting(text: str, room: int) -> str:
    """As much of the start of a text as takes `room` bytes in a reply."""
    text = text[:room]
    while (taken := size(text)) > room:
        text = text[: max(1, len(text) * room // taken - 1)]
    return text


class Withheld(Exception):
    """A text to read belongs to a closed folder."""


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
            entry, text, now = self._time(lambda place=place: self.place(place), place.at, {"kind": place.kind, "where": []})
            if entry is None:
                return at
            entry = {"number": at.place + 1, **entry}
            if "text_left_out" in entry:
                del entry["text_left_out"]
                entry["full"] = f"{run.name}:p{at.place}:0:0:{now[:16]}"
            reference = {"number": at.place + 1, "check": now or self._sealed(place.check)}
            if "table" in entry:
                reference |= {"table": entry.pop("table"), "row": self._row(place.at.row, shown="not_shown" not in entry)}
            left = self._put(self.found, entry, text, at.offset, check, now, size(reference))
            if left is None:
                return at
            self.references.append(reference)
            at = Position(at.place, at.item, left) if left else Position(at.place + 1, at.item)
            if left:
                return at
        while complete and at.item < len(run.ties.items) and len(self.to_read) < PART:
            item = run.ties.items[at.item]
            try:
                entry, text, now = self._time(
                    lambda item=item: self.item(item), item.text.at, {"kind": item.text.kind, "why": item.why})
            except Withheld:
                run.withheld.add(at.item)
                at = Position(at.place, at.item + 1)
                continue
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
        entry, text, now = self._time(
            lambda: self.place(place, full=True), place.at, {"kind": place.kind, "where": []})
        if entry is None:
            return offset
        if check != now[:16] and "not_shown" not in entry:
            raise Outdated
        entry.pop("table", None)
        return self._put(self.found, {"number": number + 1, **entry}, text, offset, check, now, 0) or None

    def _time(
        self, read: Callable[[], tuple[dict[str, Any], str, str]], at: Address, named: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, str]:
        """Read one text for the list, or nothing when the time is up. One that alone takes a whole call is only named."""
        if (self.found or self.to_read) and self.scan.clock.last():
            return None, "", ""
        try:
            return read()
        except Withheld:
            raise
        except Stopped:
            if self.found or self.to_read:
                return None, "", ""
            why = TOO_SLOW
        except Exception:  # noqa: BLE001 - whatever the text makes its reader raise, the others are still listed
            why = GONE
        file = self.scan.places.file(at.file)
        return named | ({} if file is None else self._named(file)) | {"not_shown": why}, "", ""

    def _put(
        self, listed: list[dict[str, Any]], entry: dict[str, Any], text: str, offset: int, check: str, now: str, beside: int,
    ) -> int | None:
        """Add an entry with the text from `offset` on. Gives where its rest starts, 0 without one, None without room."""
        if offset and "not_shown" not in entry:
            if check != now[:16]:
                raise Outdated
            entry["goes_on"] = "this is the next part of the text"
        else:
            offset = 0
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
        entry: dict[str, Any] = {"kind": place.kind, "where": []}
        if place.at.start == 0 and not place.at.table and scan.wordings.in_name(file.path.name):
            entry["where"].append("folder name" if file.directory else "file name")
        if file.directory or place.named:
            hidden = self._kept_back(file) or ("" if file.directory else scan.places.hidden(file))
            hidden = folders.REBUILT if place.hidden == folders.REBUILT else hidden
            if not hidden:
                return entry | self._stands(file), "", place.check
        else:
            hidden = folders.REBUILT if place.hidden == folders.REBUILT else scan.places.hidden(file)
        if hidden:
            return self._not_shown(entry, file, hidden, place)
        unit = scan.again(place.at, place.kind)
        if unit is None:
            return entry | self._stands(file), GONE, ""
        view = scan.shown(unit, full=full)
        table = {} if unit.row is None else {"table": clean(unit.row.table.name)[:_NAME_CHARS]}
        if view.hidden:
            return self._not_shown(entry | {name: text for name, text in table.items() if not scan.wordings.in_name(text)},
                                   file, view.hidden, place)
        entry |= self._stands(file) | table
        now = unit.check
        if unit.lines:
            now = passages.check_of(*(text for _line, text in passages.entries(unit, passages.lines_with(unit, scan.wordings))))
        if view.withheld:
            entry["other_entries_not_shown"] = view.withheld
        room, where = _WHERE_BYTES, list(map(clean, view.where))
        for label in where[:PART]:
            room -= size(label)
            if room < 0:
                break
            entry["where"].append(label)
        if (left := len(where) + ("file name" in entry["where"]) - len(entry["where"])) > 0:
            entry["where_left_out"] = left
        text = view.text
        if (unit.lines or unit.export) and view.more:
            entry["rest"] = REST_NOT_READ
        if not full and not unit.page:
            if view.more or len(text) > _SHOWN_CHARS:
                entry["text_left_out"] = True
            text = text[:_SHOWN_CHARS]
        return entry, text, now

    def _not_shown(self, entry: dict[str, Any], file: File, why: str, place: Place) -> tuple[dict[str, Any], str, str]:
        return entry | self._named(file, look=True) | {"not_shown": why}, "", self._sealed(place.check)

    def _sealed(self, check: str) -> str:
        """A check number that nobody can compare with one of a guessed text."""
        return hashlib.blake2b(check.encode(), key=self.scan.run.secret, digest_size=32).hexdigest()

    def _row(self, row: tuple[object, ...], *, shown: bool) -> list[object]:
        if len(row) > _ROW_PARTS:
            return [self._sealed(repr(row))]
        return [self._sealed(part)[:16] if isinstance(part, str) and part.startswith("sha256:") and not shown else part
                for part in row]

    def _kept_back(self, file: File) -> str:
        """Why the access rule lets only the kind and the folder of a file be said, judged without opening it."""
        return self.scan.withheld(Unit(file, "", Address(file.address), [], ""))

    def item(self, item: ToRead) -> tuple[dict[str, Any], str, str]:
        """A text to read as it is listed. A page is only named, because the assistant reads it with its own tool."""
        text, scan = item.text, self.scan
        file = scan.places.file(text.at.file)
        if file is None:
            return {"kind": text.kind, "why": item.why}, GONE, ""
        own = file.folder.role == folders.MEMORY and scan.places.words(file) is None
        if scan.places.hidden(file) == folders.CLOSED or (own and self._kept_back(file)):
            raise Withheld
        if text.hidden:
            return {"kind": text.kind, **self._named(file, look=True), "why": item.why, "not_shown": text.hidden}, "", ""
        entry: dict[str, Any] = {"kind": text.kind, **self._stands(file), "why": item.why}
        if text.page and item.only is None:
            return entry | {"read_with": "read_page"}, "", ""
        if text.lines:
            view = scan.entries_to_read(text)
            if view.withheld and not view.parts:
                raise Withheld
            if view.withheld:
                entry["other_entries_not_shown"] = view.withheld
            return entry, view.text, passages.check_of(view.text)
        unit = scan.again(text.at, text.kind)
        if unit is None:
            return entry, GONE, ""
        if scan.withheld(unit):
            raise Withheld
        only = None if item.only is None else frozenset(item.only)
        return entry, passages.all_of(unit, secrets=scan.keeps_secrets(file), only=only), unit.check

    def _stands(self, file: File) -> dict[str, str]:
        # The program names some files that it can build again after a commit's token, so only their folder is said.
        rebuilt = self.scan.places.rank(file) == LAST
        return {"folder": file.folder.label, "path": clean(file.rel.partition("/")[0] if rebuilt else file.rel)}

    def _named(self, file: File, *, look: bool = False) -> dict[str, str]:
        """Where a file stands that is not shown: without its path when that holds a wording, by its memory id instead."""
        in_name = self.scan.wordings.in_name
        if not in_name((stands := self._stands(file))["path"]):
            return stands
        inside = file.rel
        while in_name(inside):
            inside = inside.rpartition("/")[0]
        page = look and file.folder.role == folders.MEMORY and folders.kind(file) == "page"
        identity = next(iter(sorted(self.scan.homes.identities(file))), "") if page else ""
        return {"folder": file.folder.label, "inside": clean(inside)} | ({"memory_id": identity} if identity else {})

    def paths(self, addresses: list[Any]) -> list[dict[str, str]]:
        """Where the files stand that were not checked, as many as there is room for."""
        listed = []
        for address in addresses[:_PATHS]:
            file = self.scan.places.file(address.file)
            if file is not None:
                entry = self._named(file) if self._kept_back(file) else self._stands(file)
                self.room -= size(entry) + 2
                if self.room < 0:
                    break
                listed.append(entry)
        return listed
