"""What a removal records so that a second run ends in the same state. It holds no words.

Every place is named by the hash of the path that its mark gave, since a path may hold a wording.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from .marks import path_key


def _keep(_state: dict[str, Any]) -> None:
    """The caller holds the state itself."""


@dataclass
class Progress:
    """The record of one removal. ``save`` makes ``state`` durable before the step that it names runs.

    ``state`` is plain JSON: hand the saved value back to continue a removal that was cut off. The pages keep theirs
    under ``places``, ``numbers``, ``report`` and ``sources``; every other part puts its own keys beside them.
    """

    state: dict[str, Any] = field(default_factory=dict)
    save: Callable[[dict[str, Any]], None] = _keep

    def get(self, key: str, default: Any = None) -> Any:
        return self.state.get(key, default)

    def put(self, key: str, value: Any) -> None:
        """Note something that is not about one page, durably before the caller goes on."""
        if self.state.get(key) != value:
            self.state[key] = value
            self.save(self.state)

    def place(self, path: str) -> dict[str, Any]:
        return self.state.setdefault("places", {}).setdefault(path_key(path), {})

    def places(self) -> dict[str, dict[str, Any]]:
        return self.state.setdefault("places", {})

    @property
    def numbers(self) -> dict[str, str]:
        """The new check number of each version whose bytes changed, by its old one."""
        return self.state.setdefault("numbers", {})

    def record(self, place: dict[str, Any], **values: Any) -> None:
        if any(place.get(key, _keep) != value for key, value in values.items()):
            place.update(values)
            self.save(self.state)

    def done(self, place: dict[str, Any], step: str) -> bool:
        return step in place.get("done", ())

    def finish(self, place: dict[str, Any], step: str) -> None:
        if not self.done(place, step):
            place.setdefault("done", []).append(step)
            self.save(self.state)

    def number(self, before: str, after: str) -> None:
        if before != after:
            self.numbers[before] = after

    def current_number(self, number: str) -> str:
        """The number that a version has now, through every step that changed it."""
        seen = {number}
        while (following := self.numbers.get(number)) is not None and following not in seen:
            seen.add(following)
            number = following
        return number


def present_path(place: dict[str, Any], marked: str) -> str | None:
    """Where the page marked at ``marked`` is now, when it got another path.

    A place holds only the new name and how many folders up it went: the folder it kept may hold a wording.
    """
    if "name" not in place:
        return None
    folder = PurePosixPath(marked)
    for _ in range(place["up"] + 1):
        folder = folder.parent
    return (folder / place["name"]).as_posix()
