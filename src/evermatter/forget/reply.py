"""The words of the reply: what the person can be told, what the assistant does next, and the lists."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .folders import HELPERS_ELSEWHERE
from .scan import Place
from .ties import Text

#: The texts to read in one reply.
PART = 50
#: Shorter texts are repeated: naming the place where one stands takes as much room.
_LEAST_SHARED = 200
_MAX_COMPARED = 200


@dataclass(slots=True)
class ToRead:
    """One text that the assistant reads itself."""

    text: Text
    tie: str
    parts: list[tuple[str, str]] = field(default_factory=list)
    lines_not_shown: int = 0
    unread: bool = False


def choosing_steps(*, more: bool) -> list[str]:
    steps = [
        "Read every text under to_read yourself: it can say the same in other words.",
        "Drop lookalikes, such as another person or thing with a similar name.",
        "Mark the exact sentence in each place. Leave every other sentence unmarked.",
        "Show the person the marked sentences, what remains of each text and how many files were not checked.",
        "Ask the person before anything is removed. This release can find but not yet remove, so say that nothing was removed.",
        "Do not save what the person wants forgotten, nor a note that they asked.",
    ]
    if more:
        steps.insert(1, "Call again with the same arguments and `next` from to_read until no text is left to read.")
    return steps


STRONGEST_ANSWER = (
    "The most you may ever claim after a removal: the words are gone wherever they were found, and a text with no link "
    "to these pages that says it in other words could still be there and was not read. For now nothing was removed."
)
NO_LINK = "Texts with no link to a found page were not read. They are in neither list."


def summary(found: int, to_read: int, unchecked: int, *, elsewhere: bool, stopped: bool) -> str:
    """The sentences that the assistant can repeat to the person as they are."""
    said = [
        f"I found the words in {_count(found, 'place')}. {_count(to_read, 'linked text')} still "
        f"{'needs' if to_read == 1 else 'need'} reading, and {_count(unchecked, 'file')} could not be checked."
        if found else
        f"I did not find the words. {_count(to_read, 'linked text')} still {'needs' if to_read == 1 else 'need'} "
        f"reading, and {_count(unchecked, 'file')} could not be checked."
    ]
    if stopped:
        said.append("The search ran out of time before it had read everything.")
    if elsewhere:
        said.append(f"I could not search {HELPERS_ELSEWHERE}.")
    said.append("Nothing was removed.")
    return " ".join(said)


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def found_list(places: Sequence[Place]) -> tuple[list[dict[str, Any]], list[tuple[int, str]]]:
    """The found places as shown, and every long text with the number of the place that shows it."""
    shown: list[tuple[int, str]] = []
    listed = []
    for number, place in enumerate(places, 1):
        entry: dict[str, Any] = {
            "number": number, "kind": place.kind, "folder": place.file.folder.label, "path": clean(place.file.rel),
            "where": [clean(where) for where in place.where],
        }
        entry["text"] = _joined(place.parts, shown, number)
        if place.lines_not_shown:
            entry["entries_not_shown"] = place.lines_not_shown
        listed.append(entry)
    return listed, shown


def _joined(parts: Sequence[tuple[str, str]], shown: list[tuple[int, str]], number: int | None) -> str:
    """The parts as one text. A long part that an earlier place shows in full is named and not repeated."""
    lines = []
    for where, text in parts:
        text = clean(text)
        if len(text) >= _LEAST_SHARED:
            earlier = next((place for place, whole in shown if text == whole), None)
            if earlier is None and len(shown) <= _MAX_COMPARED:
                earlier = next((place for place, whole in shown if text in whole), None)
            if earlier is not None:
                text = f"(this text stands whole in found place {earlier})"
            elif number is not None:
                shown.append((number, text))
        lines.append(f"{clean(where)}: {text}" if where else text)
    return "\n".join(lines)


def read_list(items: Sequence[ToRead], shown: list[tuple[int, str]]) -> list[dict[str, Any]]:
    listed = []
    for item in items:
        file = item.text.file
        entry: dict[str, Any] = {
            "kind": item.text.kind, "folder": file.folder.label, "path": clean(file.rel), "why": item.tie,
        }
        if item.unread:
            entry["text"] = "(this text could not be read again; find again)"
        elif item.parts:
            entry["text"] = _joined(item.parts, shown, None)
        else:
            entry["read_with"] = "read_page"
        if item.lines_not_shown:
            entry["entries_not_shown"] = item.lines_not_shown
        listed.append(entry)
    return listed


def not_checked(unchecked: Mapping[str, int], *, elsewhere: bool) -> dict[str, Any]:
    listed: dict[str, Any] = {
        "files": sum(unchecked.values()), "by_kind": dict(sorted(Counter(unchecked).items())),
    }
    if elsewhere:
        listed["not_searched"] = [HELPERS_ELSEWHERE]
    return listed


def clean(text: str) -> str:
    """`text` without half characters, which a file name or a damaged text can hold and a reply cannot."""
    return text.encode("utf-8", "replace").decode("utf-8")
