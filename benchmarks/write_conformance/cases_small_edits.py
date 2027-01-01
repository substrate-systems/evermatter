"""The cases of small edits of a stored note: a relation for a line, a unit removed, a row filled in."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from .cases import (
    _CHECKLIST,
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
    _line,
    _observe,
    _page,
    _read,
    _reply,
    _search,
    _unit,
)

#: Lines with a name and one without, of which one is not ASCII.
_LINES = """- [finding] Two planks were rotten #slipway ^planks
- [finding] Teer schützt das Holz — 港口 #slipway (im Frühjahr) ^tar
- [decision] Oak goes in before the frost #slipway
"""
#: Lines of the same words, of which the first has a name.
_TWINS = "- [finding] The bell hangs loose #slipway ^belled\n" + "- [finding] The bell hangs loose #slipway\n" * 2
#: The steps of a method, with a unit among them.
_OAR_CARE = """# Oar care

1. Wash the blade in fresh water.
2. Rub it with oil.
3. Hang it up.

## Checks
- [requirement] No crack along the blade #oar ^no-crack
- The leather sits tight.
"""


def _with_lines(note: str) -> Step:
    """The cases run in one vault, one after the other, so each one brings the lines that it needs."""
    return _edit(note, "replace_text", old_text=_OBSERVATIONS, new_text=_OBSERVATIONS + _LINES)


def _with_rows(note: str, rows: str) -> Step:
    return _edit(note, "replace_section", heading="Tasting", new_text=rows, create_missing=True)


def _link(note: str, page: str, expect: str = SAVED, *, relation: str = "supports", **more: Any) -> Step:
    """A line takes no relation, so it becomes a claim of the named kind that has one."""
    return _edit(note, "link_observation", expect, **{
        "links": [{"relation": relation, "page": page}], "kind": "hypothesis", "unlinked_reason": None, **more})


def _remove(note: str, words: str, expect: str = SAVED, **more: Any) -> Step:
    return _edit(note, "remove_observation", expect, observation=_saying(words), **more)


def _saying(words: str) -> Callable[[Replies], str]:
    """The reference of the unit with these words, from the units that the step before read."""
    return lambda replies: next(
        unit["unit_ref"] for unit in replies[-1]["units"] if words in json.dumps(unit, ensure_ascii=False))


def _fill(note: Any, row: str, take: str, expect: str = SAVED, **more: Any) -> Step:
    return _edit(note, "fill_row", expect, row=row, take=take, **more)


def _retire(note: str, line: int, text: str) -> Step:
    """Another line in the place of one, whose reference the third step of the case read."""
    return _edit(note, "replace_text", old_text=_LINES.splitlines()[line], new_text=f"- [finding] {text} #slipway",
                 retire_units=lambda replies: [_unit(line, 2)(replies), "*"])


#: The headers and the prose of pages that link to two lines of a page `{0}`, each in a way that leaves no row of the graph.
_LINKING = {
    "Oar rack": ('related: ["[[{0}#planks]]", "[[{0}#^tar]]"]\n', "It hangs high."),
    "Sail rack": ('sources: ["[[{0}#planks|the planks]]", "[[{0}#tar]]"]\n', "It hangs high."),
    "Mast rack": ('summary: "About [[{0}#planks]] and [[{0}#tar]]"\n', "It hangs high."),
    "Rope rack": ("", "In code: `[[{0}#planks]]` and `[[{0}#^tar]]`."),
    "Keel rack": ("", "With a second mark: [[{0}##planks]] and [[{0}##^tar]]."),
}


def _linked_lines() -> tuple[Step, ...]:
    """Two lines of a page leave it, one replaced and one removed, while another page names them; then a line that the page
    itself names. Python makes the page after the ones of another writer, which the index pages do not count yet."""
    racks = tuple(_create(rack, f"The {rack.lower()} is full.\n\n## Observations\n{_LINES}") for rack in _LINKING)
    linking = [_page(f"{rack} log", 0x2A0 + at, front=front.format(rack), text=text.format(rack))
               for at, (rack, (front, text)) in enumerate(_LINKING.items())]
    own = _page("Boom rack", 0x2AF, text=f"Its own words name [[##planks]].\n\n{_LINES}")
    left = [step for rack in _LINKING for step in (
        _read(rack, "units"),
        _edit(rack, "replace_text", old_text=_LINES.splitlines()[1], new_text="- [finding] The tar is gone #slipway",
              retire_units=lambda replies: [_saying("schützt das Holz")(replies)]),
        _read(rack, "units"), _remove(rack, "Two planks"), _read(rack),
    )]
    return (*racks, _observe(_ROSTER, "The racks were counted", meanwhile=(*linking, own)),
            _create("Rack filler page", "It stands by the racks.\n\n## Observations\n- [finding] It is new #slipway"),
            *left, _read("Boom rack", "units"), _remove("Boom rack", "Two planks"), _read("Boom rack"))


CASES: Sequence[Case] = (
    Case("edit_note/link_line", (  # twice in a row, and the second line is not ASCII
        _with_lines(_ROSTER), _link(_ROSTER, _TIDE, unit="planks"),
        _link(_ROSTER, _LONG, relation="refines", span="schützt das Holz"),
        _read(_ROSTER), _read(_ROSTER, "units"), _read(_TIDE), _read(_ROSTER, "history"),
    )),
    Case("edit_note/remove_line", (  # twice in a row: a line that is not ASCII, and one without a name
        _with_lines(_CHECKLIST), _read(_CHECKLIST, "units"), _remove(_CHECKLIST, "schützt das Holz"),
        _read(_CHECKLIST, "units"), _remove(_CHECKLIST, "Oak goes in"), _read(_CHECKLIST), _read(_CHECKLIST, "history"),
    )),
    Case("edit_note/remove_twin", (  # the lines of the same words without a name are counted without the one that goes
        _edit(_CHECKLIST, "replace_text", old_text=_OBSERVATIONS, new_text=_OBSERVATIONS + _TWINS),
        _read(_CHECKLIST, "units"), _remove(_CHECKLIST, "#belled"), _read(_CHECKLIST, "units"), _read(_CHECKLIST),
        _read(_CHECKLIST, "history"),
    )),
    Case("edit_note/fill_row", (  # twice in a row, on a page that others link to, and one row is not ASCII
        _with_rows(_TIDE, "- Smoked eel (2019) [take: ]\n- Größe Krabbe — 港口 [take:]\n- Old net [take: worn]"),
        _fill(_TIDE, "smoked  EEL", "Mild — naïve ½"), _fill(_TIDE, "größe krabbe - 港口", f"As told in [[{_ROSTER}]]"),
        _fill(_TIDE, "old net", "gone", overwrite=True), _read(_TIDE), _read(_TIDE, "history"), _read(_ROSTER),
    )),
    Case("edit_note/lapsed_review", (  # the reason of a note that stood alone does not outlive a link that comes and goes
        _create("Lone slip", "The planks lie dry.\n\n## Observations\n- [finding] The slip faces north #slipway"),
        _edit("Lone slip", "replace_text", old_text="lie dry", new_text=f"lie dry, as [[{_TIDE}]] says"),
        _edit("Lone slip", "replace_text", old_text=f", as [[{_TIDE}]] says", new_text=""),
        _edit("Lone slip", "replace_text", old_text="lie dry", new_text="lie wet", unlinked_reason=None),
        _read("Lone slip"), _read("Lone slip", "history"),
    )),
    Case("edit_note/meanwhile_line", (
        _with_lines(_LONG), _link(_LONG, _TIDE, unit="planks", meanwhile=(_line(_LONG),)), _read(_LONG),
        _read(_LONG, "units"), _remove(_LONG, "schützt das Holz", meanwhile=(_line(_LONG),)), _read(_LONG),
    )),
    Case("edit_note/meanwhile_row", (
        _with_rows(_LONG, "- Long oar [take: ]"), _fill(_LONG, "long oar", "fine", meanwhile=(_line(_LONG),)), _read(_LONG),
    )),
    Case("edit_note/retired_lines", (  # Python names the page whose link to a line then leads nowhere
        _create("Boom slip", "The boom is short.\n\n## Observations\n" + _LINES),
        _create("Boom yard", "As [[Boom slip#^planks]] says.\n\n## Observations\n- [finding] The yard lies west #slipway"),
        _read("Boom slip", "units"), _retire("Boom slip", 1, "The tar is gone"), _retire("Boom slip", 0, "The planks are gone"),
        _read("Boom slip"), _read("Boom slip", "history"), _read("Boom yard"),
    )),
    Case("edit_note/linked_lines", _linked_lines()),  # Python names the pages whose links then lead nowhere
    Case("edit_note/small_edits_reviewed", (  # a review that belongs to no such edit, which Python judges
        _create("Reviewed slip", f"Rows as in [[{_TIDE}]].\n\n- Hand winch [take: ]\n\n## Observations\n" + _LINES, linked=True),
        _link("Reviewed slip", _TIDE, "LIFECYCLE_TRANSITION_INVALID_TOKEN", unit="planks", review="no-such-review"),
        _read("Reviewed slip", "units"),
        _remove("Reviewed slip", "schützt das Holz", "INVALID_OPERATION_ARGUMENTS", review="no-such-review"),
        _fill("Reviewed slip", "hand winch", "fine", "LIFECYCLE_TRANSITION_INVALID_TOKEN", review="no-such-review"),
        _read("Reviewed slip"),
    )),
    Case("edit_note/small_edits_back", (  # Python words each refusal
        _with_lines(_UNICODE), _with_rows(_UNICODE, "- Hand pump [take: ]\n- Hand saw [take: ]"), _read(_UNICODE),
        _fill(_UNICODE, "hand", "fine", "AMBIGUOUS_ROW"), _fill(_UNICODE, "foot pump", "fine", "ROW_NOT_FOUND"),
        _read(_UNICODE, "units"), _remove(_UNICODE, "Two planks", "STALE_PAGE_REVISION", expected_revision=1),
        _fill(_UNICODE, "hand pump", "fine"),
        _fill(_reply(2, "id"), "hand saw", "fine", "STALE_EDIT"),
        _link(_UNICODE, "No such page", "RELATIONSHIP_END_NOT_FOUND", unit="planks"),
        _read(_UNICODE),
    )),
    # Several changes in one save: of a note, and of a method, whose page Python reads by rules of its own.
    Case("edit_note/several_texts", (
        _create("Net counts", "Two nets, two floats, one cork.\n\n## Observations\n- [finding] One net is torn #harbor"),
        _edit("Net counts", "replace_text", edits=[
            {"old_text": "Two nets", "new_text": "Three nets"}, {"old_text": "two floats", "new_text": "Three floats"},
            {"old_text": "Three", "new_text": "Four", "replace_all": True},
            {"old_text": "torn", "new_text": "mended"}]),
        _read("Net counts"),
        _create("Net mending", "Take the needle. Tie each knot twice.", type="skill",
                fields={"summary": "How to mend a net."}),
        _edit(_reply(3, "path"), "replace_text", edits=[
            {"old_text": "Take", "new_text": "Pick up"}, {"old_text": "twice", "new_text": "once"}]),
        Step("read_page", lambda replies: {"page": replies[3]["path"]}, READ),
    )),
    # The page of a skill names no type. Python asks no relation of it, and one that it states goes to Python. A link to
    # it connects a note.
    Case("edit_note/skill", (
        _create("Oar racks", "Oars dry on their racks.\n\n## Observations\n- [finding] One rack is short #harbor"),
        _create("Oar care", _OAR_CARE, type="skill", fields={"summary": "How to look after an oar."}),
        _edit(_reply(1, "path"), "replace_text", old_text="Hang it up.", new_text="Hang it on the [[Oar racks]]."),
        _edit("Oar racks", "replace_text", unlinked_reason=None, old_text="on their racks", new_text=lambda replies: (
            f"as [[{replies[1]['path'].removesuffix('.md')}]] says")),
        _read("Oar racks"),
        _edit(_reply(1, "path"), "replace_text", old_text="with oil", new_text="with [[Oar oil of the island]]"),
        _edit(_reply(1, "path"), "replace_section", heading="Checks", new_text="- [requirement] No splinter #oar\n"),
        _edit(_reply(1, "path"), "set_tags", tags=["oar", "care"]),
        _edit(_reply(1, "path"), "replace_text", old_text="# Oar care", new_text="# The care of an oar"),
        _edit(_reply(1, "path"), "replace_text", old_text="## Checks",
              new_text="## Relations\n- relates_to [[Oar racks]]\n\n## Checks"),
        _edit(_reply(1, "path"), "replace_text", old_text="Wash the blade", new_text="Rinse the blade"),
        Step("read_page", lambda replies: {"page": replies[1]["path"]}, READ),
        _edit("Oar racks", "replace_text", unlinked_reason=None, old_text="Oars dry", new_text="Wet oars dry"),
        _search("care of an oar"),
    )),
)
