"""The cases of previews of an observation: what a preview says, that it stores nothing, and the save that shows its token."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .cases import (
    _ALONE,
    _LONG,
    _OBSERVATIONS,
    _ROSTER,
    _TIDE,
    _UNICODE,
    READ,
    SAVED,
    Case,
    Replies,
    Step,
    _create,
    _edit,
    _read,
)

_COOP = "Marlowe Tide Cooperative"  # an Entity, whose page takes no review
#: A page of many units, of which two say the same.
_MANY = _OBSERVATIONS + "".join(f"- [finding] Plank {number} is oak #slipway\n" for number in range(40)) + (
    "- [finding] The saw is blunt #slipway ^saw\n- [finding] The saw is blunt #slipway\n"
    "\n## Decision\n- id: oak-first\n- category: requirement\n\nOak goes in before the frost.\n")


def _asked(note: str, text: str, **more: Any) -> dict[str, Any]:
    category = more.pop("category", "finding")
    given = {"note": note, "category": category, "text": text, "unlinked_reason": _ALONE, "detail": "full", **more}
    return {name: value for name, value in given.items() if value is not None}


def _saved(note: str, text: str, **more: Any) -> dict[str, Any]:
    """The same call without the length of its reply: the long one of a save says how old a file is on the real clock."""
    return {name: value for name, value in _asked(note, text, **more).items() if name != "detail"}


def _token(step: int) -> Callable[[Replies], str]:
    return lambda replies: replies[step]["semantic"]["transition_token"]


def _both(at: int, note: str, text: str, **more: Any) -> tuple[Step, Step]:
    """A preview, which is step ``at`` of its case, and the save of the same call with its token."""
    asked = _asked(note, text, **more)
    return (Step("add_observation", {**asked, "preview": True}, READ),
            Step("add_observation", lambda replies: {**_saved(note, text, **more), "review": _token(at)(replies)}, SAVED))


def _unit(step: int, words: str) -> Callable[[Replies], str]:
    """The reference of the unit with these words, from the units that an earlier step read."""
    return lambda replies: next(unit["unit_ref"] for unit in replies[step]["units"] if words in str(unit))


CASES = (
    # A page that needs no review, and one that does, each with a line.
    Case("add_observation/preview_line", (
        *_both(0, _COOP, "The boathouse has a new saw", tags=["slipway"]),
        *_both(2, _TIDE, "The ebb was slow at the slipway"),
        *_both(4, _UNICODE, "Teer schützt das Holz — 港口", context="im Frühjahr", category=["finding", "decision"]),
        *_both(6, _LONG, "The fog left by noon", anchor="fog-left"),
        _read(_COOP, "units"), _read(_TIDE, "history"),
    )),
    Case("add_observation/preview_many", (
        _create("Slipway planks", f"Planks lie in the yard.\n\n{_MANY}"),
        *_both(1, "Slipway planks", "The saw is blunt", tags=["slipway"]),
        *_both(3, "Slipway planks", "The last plank is ash", kind="hypothesis", verdict="confirmed", as_of="2026-02-01"),
        _read("Slipway planks", "units"),
    )),
    # A heading of its own, a verdict, the days, and the kind that a day gives.
    Case("add_observation/preview_heading", (
        *_both(0, _TIDE, "Larch keeps as long as oak", kind="hypothesis", verdict="confirmed", check_by="2026-05-01"),
        *_both(2, _TIDE, "The yard is shut", as_of="2026-02-01"),
        *_both(4, _COOP, "The yard is open again", as_of="2026-02-03", until="2026-02-09"),
        *_both(6, _ROSTER, "Tar is stirred warm\n\nIt sets by morning.", kind="decision", category="requirement"),
        _read(_TIDE, "units"),
    )),
    # What a reader finds at the end of the text.
    Case("add_observation/preview_suffix", (
        *_both(0, _TIDE, "The rope is hemp #slipway #rope (by the shed)"),
        *_both(2, _TIDE, "The rope is new #rope"),
        *_both(4, _COOP, "The rope is short (by a yard)", tags=["rope"]),
        *_both(6, _ROSTER, "The rope was cut #rope", as_of="2026-02-01"),  # the day has a sentence of its own
    )),
    # Links in the text and of the unit, and why a note has none.
    Case("add_observation/preview_links", (
        *_both(0, _TIDE, "Larch grows on the hill", kind="hypothesis", links=[{"relation": "supports", "page": _ROSTER}]),
        _create("Larch planks", f"Planks of larch.\n\n{_OBSERVATIONS}- [finding] They are red"),
        *_both(3, "Larch planks", "Larch needs light", kind="hypothesis", unlinked_reason=None,
               links=[{"relation": "supports", "page": _TIDE}, {"relation": "refines", "page": _ROSTER}]),
        *_both(5, _TIDE, f"The planks stand in [[{_ROSTER.lower()}]] and in [[No such page]]"),
        _create("Lone larch", f"A larch by the pier.\n\n{_OBSERVATIONS}- [finding] It has cones"),
        *_both(8, "Lone larch", "It lost its needles"),
        *_both(10, "Lone larch", "It is a larch", unlinked_reason=None),
        _read("Lone larch"),
    )),
    # Other words for a unit that stands, with a name and without one.
    Case("edit_note/preview_change", (
        _create("Yard bench", f"A bench in the yard.\n\n{_OBSERVATIONS}- [finding] The vice is loose #bench ^vice\n"
                              "- [finding] The plane is sharp #bench\n"),
        _read("Yard bench", "units"),
        _edit("Yard bench", "edit_observation", READ, observation=_unit(1, "vice"), text="The vice is tight", preview=True, detail="full"),
        _edit("Yard bench", "edit_observation", observation=_unit(1, "vice"), text="The vice is tight", review=_token(2)),
        _read("Yard bench", "units"),
        _edit("Yard bench", "edit_observation", READ, observation=_unit(4, "plane"), text="The plane is blunt", preview=True, detail="full"),
        _edit("Yard bench", "edit_observation", observation=_unit(4, "plane"), text="The plane is blunt", review=_token(5)),
        _read("Yard bench", "units"), _read("Yard bench", "history"),
    )),
)
