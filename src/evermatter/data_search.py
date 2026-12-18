"""`search` for `dataset.query`: find the members of one JSON document by a word in their path or value.

A person's words rarely match a data file's names for its data, so the search returns where a word occurs and
leaves the choice to the caller. Members that differ only in their place in a list or under a numeric key
(an id) form one entry: the common path, the number of members, and the first member with its value and its
exact path. Entries with the fewest path steps come first, because a total sits above its details.

A member is a scalar, or an empty list or object. The name of an outer member is part of the path of every
member inside it, so it matches all of them; searching for an inner name, or giving `record_path`, narrows that.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

#: A longer string value is cut to this many characters and ends in an ellipsis. Its exact path reads it whole.
VALUE_MAX_CHARS = 256
#: What stands for a place in a list or a numeric key in the common path of an entry.
WILDCARD = "*"


@dataclass
class _Entry:
    depth: int
    members: int
    first_path: str | None
    first_value: Any


@dataclass(frozen=True)
class Found:
    #: The entries, fewest path steps first, then in the order of their first member in the document.
    entries: list[dict[str, Any]]
    #: Members inside the searched part of the document.
    searched: int
    #: Members whose path or value holds the text.
    matched: int


def can_spell(name: str) -> bool:
    """Whether a member name has a place in an exact path: a name that is empty or holds a dot or a bracket has none."""
    return bool(name) and not any(mark in name for mark in ".[]")


def search(part: Any, text: str, *, prefix: str = "", steps: int = 0) -> Found:
    """The members of `part` whose path below it, or value, holds `text` in any letter case.

    `prefix` is the exact path of `part` in its document and `steps` the number of its steps; an entry's paths
    start with it, so each exact path works as `record_path` in the next call.
    """
    needle = text.lower()
    entries: dict[str, _Entry] = {}
    searched = 0

    def member(value: Any, path: str, pattern: str, spellable: bool, depth: int) -> None:
        nonlocal searched
        if isinstance(value, dict) and value:
            for key, inner in value.items():
                step = WILDCARD if key.isdecimal() else key
                member(inner, _join(path, key), _join(pattern, step), spellable and can_spell(key), depth + 1)
        elif isinstance(value, list) and value:
            for place, inner in enumerate(value):
                member(inner, _join(path, str(place)), _join(pattern, WILDCARD), spellable, depth + 1)
        else:
            searched += 1
            if needle in path.lower() or (value is not None and needle in _text(value).lower()):
                entry = entries.get(pattern)
                if entry is None:
                    entries[pattern] = _Entry(steps + depth, 1, _join(prefix, path) if spellable else None, value)
                else:
                    entry.members += 1

    member(part, "", "", True, 0)
    ordered = sorted(entries.items(), key=lambda item: item[1].depth)  # stable: ties keep document order
    return Found(
        [
            {"pattern": _join(prefix, pattern), "members": entry.members, "path": entry.first_path,
             "value": _shown(entry.first_value)}
            for pattern, entry in ordered
        ],
        searched,
        sum(entry.members for entry in entries.values()),
    )


def _join(path: str, step: str) -> str:
    return f"{path}.{step}" if path and step else path or step


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _shown(value: Any) -> Any:
    if isinstance(value, str) and len(value) > VALUE_MAX_CHARS:
        return value[:VALUE_MAX_CHARS] + "\u2026"
    return value
