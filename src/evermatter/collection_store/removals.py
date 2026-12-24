"""Removal events: which older events and descriptions a removal cut, and the number each must fit now.

A removal is a content-free control transition in its collection's chain. Its receipt names each cut event as
``old:new`` and each cut collection description as ``version:old:new``. ``old`` is the number the store keeps;
``new`` is the number of what is stored after the cut, over the fixed list that ``FORMAT`` stands for.
A list that one receipt cannot hold continues in the collection's next events, as ``part`` of ``parts``.

This module reads removals. `statement_removal.store_history` makes them, with the cut that each one names.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .. import mutation_terminal

OPERATION = "statement_remove"
#: The version of the fixed list that `history.removed_event_number` and `history.removed_description_number`
#: cover. A list with other content takes the next number, and this one keeps its meaning.
FORMAT = 1
EVENTS = "removed_events"
DESCRIPTIONS = "removed_descriptions"

_EVENT = mutation_terminal.CONTROL_ID_PATTERNS[EVENTS]
_DESCRIPTION = mutation_terminal.CONTROL_ID_PATTERNS[DESCRIPTIONS]


def number(kind: str, material: Mapping) -> str:
    """The number of what a removal left, separate from every other token and bound to the format."""
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(f"evermatter-removed-{kind}:v{FORMAT}\0{encoded}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Part:
    """One receipt's share of a removal."""

    txn_id: int
    commit_seq: int
    part: int
    parts: int
    events: tuple[tuple[str, str], ...]
    descriptions: tuple[tuple[int, str, str], ...]

    @property
    def last(self) -> bool:
        return self.part == self.parts

    def follows(self, before: Part | None) -> bool:
        """Whether this part starts a removal, or continues the open one that ``before`` is the end of."""
        if before is None or before.last:
            return self.part == 1
        return (self.part, self.parts) == (before.part + 1, before.parts)


@dataclass(frozen=True, slots=True)
class Named:
    """What the newest removal says about one event or description.

    ``before`` is the transaction of the first removal that names it: a removal can cut only what came earlier.
    """

    old: str
    new: str
    before: int
    commit_seq: int


@dataclass(slots=True)
class Removed:
    events: dict[str, Named] = field(default_factory=dict)
    descriptions: dict[int, Named] = field(default_factory=dict)
    #: The first transaction of a removal whose last part is not stored yet; its parts do not count.
    open_at: int | None = None


def _split(pattern, value):
    found = pattern.fullmatch(value)
    if found is None:
        raise ValueError("a removal names an entry in an unknown form")
    return found.groups()


def part(txn: Mapping) -> Part:
    """Read one stored or pending removal event; raise ValueError for a list this release cannot check."""
    receipt = json.loads(txn["receipt_json"])
    counts, ids = receipt["counts"], receipt["ids"]
    if counts.get("format") != FORMAT:
        raise ValueError("a removal has a format that this release cannot check")
    if set(counts) - {"format", "part", "parts"} or set(ids) - {EVENTS, DESCRIPTIONS}:
        raise ValueError("a removal says something that this release cannot check")
    position, parts = counts.get("part", 1), counts.get("parts", 1)
    if not 1 <= position <= parts:
        raise ValueError("a removal's part is outside its list")
    return Part(txn["txn_id"], txn["commit_seq"], position, parts,
                tuple(_split(_EVENT, value) for value in ids.get(EVENTS, ())),
                tuple((int(version), old, new) for version, old, new in
                      (_split(_DESCRIPTION, value) for value in ids.get(DESCRIPTIONS, ()))))


def combine(parts: Sequence[Part]) -> Removed:
    """What the removals name together, in chain order; the newest number of each entry counts."""
    removed, group = Removed(), []
    for current in parts:
        if not current.follows(group[-1] if group else None):
            raise ValueError("a removal's list is not complete")
        group.append(current)
        if not current.last:
            continue
        start, named = group[0].txn_id, set()
        for piece in group:
            for target, entries in ((removed.events, ((old, old, new) for old, new in piece.events)),
                                    (removed.descriptions, piece.descriptions)):
                for key, old, new in entries:
                    if key in named:
                        raise ValueError("a removal names one entry twice")
                    named.add(key)
                    earlier = target.get(key)
                    if earlier is not None and earlier.old != old:
                        raise ValueError("two removals disagree about a stored number")
                    target[key] = Named(old, new, earlier.before if earlier else start, piece.commit_seq)
        group = []
    removed.open_at = group[0].txn_id if group else None
    return removed
