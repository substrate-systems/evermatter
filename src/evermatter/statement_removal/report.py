"""What a removal did, what waits, what stays and why, and what was lost, by place.

A place whose path holds a wording is named by its memory id or by the hash of that path.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from .marks import path_key
from .wordings import Wordings

#: What a cut page can no longer prove (specification: "Old numbers stay true or are named as lost").
LOST_VERSION_NUMBERS = "earlier version numbers"
LOST_UNDO_PROOF = "promotion undo proof"
LOST_EPISODE_TEXT = "exact earlier recap text"
LOST_APPROVAL = "skill approval"
LOST_ORIGINAL = "proof of the imported original"
LOST_CORRECTION = "number in a correction receipt"
LOST_GRANT = "number in a release grant"
LOST_ORIGIN_NOTES = "origin notes that bind this source"
LOST_POINTER_UNDO = "undo of a pointer correction"
LOST_OUTSIDE_LINKS = "links from outside to the old name"

#: Why a place stays as it was.
KEPT_CUSTODY = "a captured source that is held under custody"
KEPT_UNPROVEN = "the whole source is erased, but not every copy of it is proven gone"
KEPT_NAME = "no name without the words is as protected as this one"
KEPT_FOLDER = "its folder holds the words"
KEPT_ORIGINAL = "it belongs to an original file whose name it shares"
KEPT_ACCESS = "the access rules keep this page from being written"
KEPT_PROTECTION = "without the marked words an access rule would no longer cover this page"
KEPT_LINK = "a link in it could not be repaired without breaking its front matter"
KEPT_UNMARKED = "it still holds the words where no mark was"
KEPT_LETTERS = (
    "the letters stand there inside a longer word, which nothing marked; it can be the same word with an ending, "
    "which goes when it is marked or given as a wording"
)
KEPT_VALUE = "the collection does not accept the row without this value"
KEPT_DECLARED = "stored rows are read by this name or choice, so it stays"
KEPT_PATHS = "the file of a row keeps its name, and the history says where it was"
KEPT_TYPE = "rows are read by the declaration of their type, so it stays"
KEPT_FOLDER_ROWS = "its rows are found by the folder's name, so it stays"
KEPT_FILE = "the file of a row keeps its name"
KEPT_DERIVED = "its rows are derived from a saved original and stay with it"
#: Of a place whose text the person does not get to see, nobody says that whole words stand there, nor that they do not.
KEPT_UNSHOWN = "the text is not shown here, so it can hold the words or only their letters"

#: What has to happen before the same removal can finish a place.
WAITS_DELETION = "its deletion is not recorded as finished"
WAITS_ERASURE = "the erasure of this captured source is not settled"
WAITS_OUTSIDE_EDIT = "an edit made outside holds the words here and has to be resolved first"
WAITS_BIN = "its bin entry could not be found"
WAITS_BIN_FILES = "files of its bin entry are still there"
WAITS_VIEWS = "a file that shows the collection is not written again yet"
WAITS_COPY = "the copy of the record store is not written again yet"
WAITS_CONVERSION = "the conversion of this collection is not finished, and its archive cannot be cut before that"
WAITS_REPORT = "this part has not reported"


@dataclass(frozen=True)
class Outcome:
    """What one part says about one place: cleaned (`done`), not yet (`open`), or left as it is (`stays`).

    ``need`` says what an open place waits for, or why the other stays and who can clean it. ``shown`` is a text for
    the person and goes into no log or store. ``letters_only`` marks a place that may hold no removed statement.
    """

    place: str
    state: Literal["done", "open", "stays"]
    need: str | None = None
    shown: Any = field(default=None, repr=False)
    letters_only: bool = False


def stays(place: str, holds: bool, need: str, shown: Any = None) -> Outcome:
    """A place that is left as it is. ``holds`` says that whole words stand there, and not only their letters."""
    return Outcome(place, "stays", need, shown, letters_only=not holds)


def named(path: str, wordings: Wordings, *, memory_id: str | None = None) -> str:
    """How a report names a path: as it is, or by memory id or hash when the path itself holds a wording."""
    return (memory_id or f"path:{path_key(path)}") if wordings.in_name(path) else path


@dataclass
class Report:
    """The one report of a removal, without a removed word in any field.

    ``state`` lives in the removal's progress, so a run that continues reports what the earlier one
    did. What waits, and what the parts after the pages leave as it is, is asked anew in each run.
    """

    wordings: Wordings = field(repr=False)
    state: dict[str, Any]
    waiting: list[dict[str, Any]] = field(default_factory=list)
    staying: list[dict[str, Any]] = field(default_factory=list)
    _silent: set[str] = field(default_factory=set)

    def expect(self, parts: Iterable[str]) -> None:
        """The parts without whose outcomes the removal is not done."""
        self._silent.update(parts)

    def take(self, part: str, outcomes: Iterable[Outcome]) -> None:
        """What one part reports after its work."""
        for outcome in outcomes:
            if outcome.state != "done":
                self.add(self.waiting if outcome.state == "open" else self.staying, outcome.place,
                         outcome.need or "", letters_only=outcome.letters_only)
        self._silent.discard(part)

    @property
    def counts(self) -> dict[str, int]:
        return {what: sum(places.values()) for what, places in self.state.get("counts", {}).items()}

    @property
    def lost(self) -> list[dict[str, Any]]:
        return self.state.setdefault("lost", [])

    @property
    def kept(self) -> list[dict[str, Any]]:
        return self.state.setdefault("kept", [])

    @property
    def done(self) -> bool:
        """Whether every part has reported and nothing waits. A place that is named as staying does not hold it up."""
        return not self.waiting and not self._silent

    @property
    def outcome(self) -> str:
        if not self.done:
            return "The removal is not finished: run it again."
        if self.kept or self.staying:
            return "The marked text is gone, except in the places that are named as kept."
        return "The marked text is gone from its pages and their kept versions."

    def count(self, what: str, path: str, number: int = 1) -> None:
        """Count once for each place, so that a step which runs again counts the same."""
        if number:
            self.state.setdefault("counts", {}).setdefault(what, {})[path_key(path)] = number

    def add(
        self, to: list[dict[str, Any]], path: str, what: str, count: int = 1, *, letters_only: bool = False,
    ) -> None:
        found = {"place": named(path, self.wordings), "what": what, "count": count}
        if letters_only:
            found["holds"] = "the letters only"
        if found not in to:
            to.append(found)

    def named(self, to: list[dict[str, Any]], what: str) -> list[str]:
        """The places that a list names for one reason."""
        return [found["place"] for found in to if found["what"] == what]

    def as_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome, "counts": dict(sorted(self.counts.items())),
            "lost": self.lost, "kept": [*self.kept, *(found for found in self.staying if found not in self.kept)],
            "waiting": [*self.waiting, *({"place": part, "what": WAITS_REPORT} for part in sorted(self._silent))],
        }
