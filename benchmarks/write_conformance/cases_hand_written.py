"""The saves that write into a text that a person wrote in too.

An edit of a section keeps the lines around it, and a save of a page keeps the lines of the index pages that a person
added to. Python makes the steps that end in a refusal. `native/test_hand_written_text.py` compares many more texts.
"""

from __future__ import annotations

from .cases import (
    _CAPTURED,
    _RECENT,
    ANOTHER,
    READ,
    SAVED,
    Case,
    Edit,
    Step,
    _create,
    _edit,
    _read,
)
from .cases_sources import _keep

_LISTS = "Mooring lists"
#: Empty lines that a person left, two headings that a reader takes for one, one that stands twice, and an underlined one.
_SECTIONS = """The mooring is old.

## Open items
- Mend the gate


## open_items
- Oil the lock

Knots to learn
--------------
The bowline.


## Rota
First week.

## Rota
Second week.

## Observations
- [finding] The mooring is old #harbor
"""


def _put(heading: str, new_text: str, position: str = "append", expect: str = SAVED) -> Step:
    return _edit(_LISTS, "replace_section", expect, heading=heading, new_text=new_text, position=position)


def _rows(form: str) -> str:
    """More lines than a list keeps. A person added to the newest, to one in the middle, and to the oldest one."""
    said = {60: " — the keeper asks why", 30: "\n  - ask the keeper", 1: " — keep this line"}
    return "".join(f"- 2026-02-{number // 3 + 1:02} — {form.format(number)}{said.get(number, '')}\n" for number in range(60, 0, -1))


def _written(into: Edit, form: str) -> Edit:
    """Another writer's lines on top of a list."""
    return into._replace(new=f"{into.old}{_rows(form)}")


_ACTIVITY = _written(_RECENT, "`Notes/Insights/pier-{0}` (insight, mobile via evermatter) — \"Pier {0}\"")
_LETTERS = _written(_CAPTURED, "[[Sources/Letters/2026-02-01-pier-letter-{0}]]")


def _by_another(*edits: Edit) -> Step:
    return Step(ANOTHER, {}, READ, meanwhile=edits)


CASES: tuple[Case, ...] = (
    Case("edit_note/hand_written_sections", (
        _create(_LISTS, _SECTIONS),
        _put("Open items", "- Paint the post"), _put("open_items", "- Grease the hinge\n"), _put("## Open items", "First of all.", "prepend"),
        _put("knots to learn", "The reef knot."), _put("Knots to learn", "The clove hitch.\n", "replace"),
        _put("Rota", "Third week.", expect="AMBIGUOUS_MATCH"), _put("OPEN-ITEMS", "- Lost", expect="AMBIGUOUS_MATCH"),
        _put("open_items", "```\nAn open block", expect="INVALID_EDIT"), _put("open_items", "", "replace"),
        _read(_LISTS), _read(_LISTS, "history"),
    )),
    Case("create_note/hand_written_rows", (
        _by_another(_ACTIVITY),
        _create("Post paint method", "## Observations\n- [finding] Paint holds on a dry post #harbor\n"),
        _create("Post oil method", "## Observations\n- [finding] Oil lasts for a winter #harbor\n"),
        _read("Post oil method"),
    )),
    Case("save_source/hand_written_rows", (
        _by_another(_ACTIVITY, _LETTERS), _keep("Post paint price", "Nine coins for a pot."), _keep("Post oil price", "Two coins for a can."),
        _read("Post oil price"),
    )),
)
