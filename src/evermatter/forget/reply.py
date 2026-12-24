"""The words of the reply: what the person can be told, what the assistant does next, and the lists in parts."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..stored_words import secret_names
from . import folders, passages
from .folders import HELPERS_ELSEWHERE, LAST, Address, File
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
#: How far back a part ends for the sake of a whole line, so that no word and no key is cut in two.
_LINE_CHARS = 500
_PATHS = 20
#: What the names of the fields with the words may take. A stored name can be as long as a text.
_WHERE_BYTES = 3_000
_NAME_CHARS = 200
_ROW_PARTS = 20
_NUMBERS_NAMED = 20

STRONGEST_ANSWER = (
    "The most you may ever claim after a removal: the words are gone from the places that were marked, and as whole words "
    "from the logs and lists that the program cleans itself. Each found place that was left unmarked still holds them, so "
    "name it. What the notes name can still be there or be missing from the lists, and a text with no link to these pages that "
    "says it in other words could still be there and was not read. For now nothing was removed."
)
NO_LINK = "Texts with no link to a found page were not read. They are in neither list."
LAST_LOOK = (
    "A page or save that was stored or moved while the search made its last look over the files can be missing from these lists."
)
UNKNOWN_FORMS = (
    "Words that another program stored in a spelling or packing that this search does not know can be missing from these lists."
)
WHOLE_WORDS = (
    "In keys and tokens, and in places whose text is never shown, only whole words were compared, so a longer word there can be "
    "missing from these lists."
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


def steps(*, more: bool, closed: int) -> list[str]:
    """What the assistant does next. `closed` places were listed so far without their text because of a closed folder."""
    return [
        *(["Call again with the same arguments and `next` from to_read until a reply gives none. "
           "`full` of a place, given as `next`, fetches that place whole."] if more else []),
        "Read every text under to_read yourself: it can say the same in other words.",
        "Drop lookalikes, such as another person or thing with a similar name.",
        "Mark the exact sentence in each place whose text is shown. Leave every other sentence unmarked.",
        *([f"{_count(closed, 'place')}{' so far' if more else ''} {'is' if closed == 1 else 'are'} named without the text, or "
           "without a part of it, because a folder is closed to assistants. While it is closed, no hidden sentence can be cut. "
           "Tell the person the two ways out. Either the owner opens the folder and you search again; while it is open, every "
           "assistant that uses this memory can read and find everything in it. Or a save, a bin entry or another thing that may "
           "go whole is marked whole, unseen. A removal never changes or deletes a file that stands in a closed or write-protected "
           "folder: the owner lifts the protection first."] if closed else []),
        "Tell the person that the wordings themselves also go, as whole words, from the titles and file names of the pages "
        "you mark, from links to them, and from logs and stored replies that nobody marks. A longer word that holds them "
        "stays, so give each form with an ending as a wording.",
        "Show the person the marked sentences, what remains of each text, each found place that you left unmarked and how many files "
        "were not checked.",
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


def _fitting(text: str, room: int) -> tuple[str, int]:
    """As much of the start of a text as takes `room` bytes in a reply, as it is said, and how many signs of it that are."""
    shown = text[:room]
    while (taken := size(said := passages.presentable(shown))) > room:
        shown = shown[: max(1, len(shown) * room // taken - 1)]
    if len(shown) < len(text):
        shown = text[: _whole_end(text, len(shown))]
        said = passages.presentable(shown)
    return said, len(shown)


def _whole_end(text: str, most: int) -> int:
    """How much of the start of a text is shown when it is cut at `most` signs, so that no word is cut in two."""
    if len(text) <= most:
        return len(text)
    near = max(1, most - _LINE_CHARS)
    return (max(text.rfind("\n", near, most), 0) or max(text.rfind(" ", near, most), 0) or most - 1) + 1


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
                reference |= {"table": entry.pop("table"), "row": entry.pop("row")}
            left = self._put(self.found, entry, text, at.offset, check, now, size(reference))
            if left is None:
                return at
            self.references.append(reference)
            why = entry.get("not_shown") or entry.get("other_entries_not_shown")
            (run.closed.add if why in folders.OF_A_CLOSED_FOLDER else run.closed.discard)(at.place)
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
        try:
            if self.scan.homes.closed:
                self.scan.homes.learn()
        except Stopped:
            return offset
        entry, text, now = self._time(
            lambda: self.place(place, full=True), place.at, {"kind": place.kind, "where": []})
        if entry is None:
            return offset
        if check != now[:16] and "not_shown" not in entry:
            raise Outdated
        for name in ("table", "row"):  # nosemgrep: ep-word-set -- what the first list has said of the place
            entry.pop(name, None)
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
        return named | ({} if file is None else self._place_of(file)) | {"not_shown": why}, "", ""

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
        said, length = _fitting(rest, max(self.room - base, _LEAST_BYTES))
        if rest or "read_with" not in entry:
            entry["text"] = said
        self.room -= size(entry) + beside
        listed.append(entry)
        if length == len(rest):
            return 0
        self.going_on = now
        entry["signs_left"] = len(rest) - length
        return offset + length

    def place(self, place: Place, *, full: bool = False) -> tuple[dict[str, Any], str, str]:
        """A found place as it is listed, its text and its present check number."""
        scan = self.scan
        file = scan.places.file(place.at.file)
        if file is None:
            return {"kind": place.kind}, GONE, ""
        entry: dict[str, Any] = {"kind": place.kind, "where": []}
        if place.at.start == 0 and not place.at.table and scan.named(file):
            entry["where"].append("folder name" if file.directory else "file name")
        hidden = folders.REBUILT if place.hidden == folders.REBUILT else scan.homes.unnamed(file)[0] or (
            "" if file.directory else scan.places.hidden(file))
        if hidden:
            return self._not_shown(entry, file, hidden, place)
        if file.directory or place.named:
            return entry | self._place_of(file, shown=True), "", place.check
        unit = scan.again(place.at, place.kind)
        if unit is None:
            return entry | self._place_of(file, shown=True), GONE, ""
        view = scan.shown(unit, full=full)
        if unit.row is not None:
            table = clean(unit.row.table.name)[:_NAME_CHARS]
            if not view.hidden or (scan.places.words(file) is not None and not passages.in_name(table, scan.wordings)):
                entry |= {"table": table, "row": self._row(
                    place.at.row, shown=not view.hidden and not secret_names().intersection(unit.row.table.key))}
        if view.hidden:
            return self._not_shown(entry, file, view.hidden, place)
        entry |= self._place_of(file, shown=True)
        now = view.check if unit.lines else unit.check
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
        text = passages.presentable(view.text)
        if scan.wordings.lines(view.text, whole=True) and not scan.wordings.lines(passages.without_keys(text)):
            return entry | {"not_shown": folders.SECRET}, "", now
        if (unit.lines or unit.export) and view.more:
            entry["rest"] = REST_NOT_READ
        if not full and not unit.page:
            if view.more or len(text) > _SHOWN_CHARS:
                entry["text_left_out"] = True
            text = text[: _whole_end(text, _SHOWN_CHARS)]
        return entry, text, now

    def _not_shown(self, entry: dict[str, Any], file: File, why: str, place: Place) -> tuple[dict[str, Any], str, str]:
        return entry | self._place_of(file) | {"not_shown": why}, "", self._sealed(place.check)

    def _sealed(self, check: str) -> str:
        """A check number that nobody can compare with one of a guessed text."""
        return hashlib.blake2b(check.encode(), key=self.scan.run.secret, digest_size=32).hexdigest()

    def _row(self, row: tuple[object, ...], *, shown: bool) -> list[object]:
        if len(row) > _ROW_PARTS:
            return [self._sealed(repr(row))]
        return [part if shown or part is None else self._sealed(repr(part))[:16] for part in row]

    def item(self, item: ToRead) -> tuple[dict[str, Any], str, str]:
        """A text to read as it is listed. A page is only named, because the assistant reads it with its own tool."""
        text, scan = item.text, self.scan
        file = scan.places.file(text.at.file)
        if file is None:
            return {"kind": text.kind, "why": item.why}, GONE, ""
        if scan.homes.unnamed(file)[0]:
            raise Withheld
        if text.hidden:
            return {"kind": text.kind, **self._place_of(file), "why": item.why, "not_shown": text.hidden}, "", ""
        entry: dict[str, Any] = {"kind": text.kind, **self._place_of(file, shown=True), "why": item.why}
        if text.page and item.only is None:
            return entry | {"read_with": "read_page"}, "", ""
        if text.lines:
            view = scan.entries_to_read(text)
            if view.withheld and not view.parts:
                raise Withheld
            if view.withheld:
                entry["other_entries_not_shown"] = view.withheld
            text = passages.presentable(view.text)
            return entry, text, passages.check_of(text)
        unit = scan.again(text.at, text.kind)
        if unit is None:
            return entry, GONE, ""
        if scan.withheld(unit):
            raise Withheld
        only = None if item.only is None else frozenset(item.only)
        return entry, passages.presentable(passages.all_of(unit, secrets=scan.keeps_secrets(unit), only=only)), unit.check

    def _place_of(self, file: File, *, shown: bool = False) -> dict[str, str]:
        """Where a file stands, as far as a reply may say it: of one in a closed folder that folder and the memory id."""
        # The program names some files that it can build again after a commit's token, so only their folder is said.
        path = file.rel.partition("/")[0] if self.scan.places.rank(file) == LAST else file.rel
        inside, wordings = self.scan.homes.unnamed(file)[1], self.scan.wordings
        if not inside and (shown or not passages.in_name(path, wordings)):
            return {"folder": file.folder.label, "path": clean(path)}
        inside = inside or path
        while passages.in_name(inside, wordings):
            inside = inside.rpartition("/")[0]
        page = file.regular and folders.kind(file) == "page"
        identity = next(iter(sorted(self.scan.homes.identities(file))), "") if page else ""
        return {"folder": file.folder.label, "inside": clean(inside)} | ({"memory_id": identity} if identity else {})

    def paths(self, addresses: list[Any]) -> list[dict[str, str]]:
        """Where the files stand that were not checked, as many as there is room for."""
        listed = []
        for address in addresses[:_PATHS]:
            file = self.scan.places.file(address.file)
            if file is not None:
                entry = self._place_of(file, shown=True)
                self.room -= size(entry) + 2
                if self.room < 0:
                    break
                listed.append(entry)
        return listed
