"""The cases of an observation that gets links later: one that stands under a heading, and an edit that names its links.

A unit under a heading keeps its text when it gets a link, so such a save writes rows and no page. An edit that names links
leaves the unit with just these. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import (
    _ROSTER,
    _TIDE,
    _UNICODE,
    READ,
    SAVED,
    Case,
    Edit,
    Step,
    _create,
    _edit,
    _observe,
    _read,
    _unit,
)
from .cases_entity_links import KEEPER, entity

_LINES = "\n\n## Observations\n- [finding] The {0} is dry #slipway ^one\n- [finding] Das {0} ist alt — 港口 (im Herbst) ^two\n"


def _named(relation: str, page: str) -> dict[str, str]:
    return {"relation": relation, "page": page}


def _claimed(note: str, text: str, *links: dict[str, str], name: str) -> Step:
    """A claim under a heading, with a name of its own."""
    return _observe(note, text, kind="hypothesis", links=list(links) or None, anchor=name)


def _linked(note: str, unit: Any, *links: dict[str, str], expect: str = SAVED, **more: Any) -> Step:
    return _edit(note, "link_observation", expect, unit=unit, links=list(links), unlinked_reason=None, **{"kind": "hypothesis", **more})


def _edited(note: str, position: int, *links: dict[str, str], expect: str = SAVED, **more: Any) -> Step:
    """The step before it read the units of the page."""
    return _edit(note, "edit_observation", expect, observation=_unit(position), links=list(links),
                 **{"unlinked_reason": None, **more})


CASES: tuple[Case, ...] = (
    Case("edit_note/link_claim", (  # the page keeps its bytes, twice in a row, and the next edit of it is the core's again
        _create("Cradle log", "The cradle stands ready." + _LINES.format("cradle")),
        _claimed("Cradle log", "The cradle bears two boats", name="bears"),
        _linked("Cradle log", "bears", _named("supports", _TIDE)),
        _read("Cradle log", "units"),
        _linked("Cradle log", "bears", _named("supports", _TIDE), _named("refines", _ROSTER)),  # it has the first one
        _read("Cradle log"),
        _edit("Cradle log", "replace_text", old_text="stands ready", new_text="stands empty"),
        _read("Cradle log", "history"),
        _read(_ROSTER),
    )),
    Case("edit_note/link_claim_after_a_reason", (  # an edit says why the page stands alone, and the page keeps that text
        _create("Cleat log", "The cleat stands ready." + _LINES.format("cleat")),
        _claimed("Cleat log", "The cleat bears two boats", name="cleat"),
        _edit("Cleat log", "replace_text", old_text="stands ready", new_text="stands loose", unlinked_reason="No other page has a cleat."),
        _linked("Cleat log", "cleat", _named("supports", _TIDE)),
        _read("Cleat log"),
        _read("Cleat log", "history"),
    )),
    Case("edit_note/link_claim_to_an_entity", (
        entity("person", "Ilse Brandt"),
        _create("Cradle crew", "The crew is small." + _LINES.format("rope")),
        _claimed("Cradle crew", "The crew needs one more hand", name="hand"),
        _linked("Cradle crew", "hand", _named("about_entity", "Ilse Brandt")),
        _read("Cradle crew", "units"),
        _read("Ilse Brandt"),
    )),
    Case("edit_note/linked_line", (  # a line stays a line, and gets a name when it has none
        _create("Boathook log", "The boathook is soft.\n\n## Observations\n- [finding] The boathook is torn #slipway ^torn\n"
                              "- [finding] Der Haken ist blau — 港口 (im Herbst)\n- [finding] The boathook hangs low\n"),
        _linked("Boathook log", "torn", _named("supports", _TIDE), kind=None),  # the page keeps its bytes
        _read("Boathook log", "units"),
        _linked("Boathook log", "torn", _named("supports", _TIDE), _named("refines", _ROSTER), kind="observation"),
        _linked("Boathook log", None, _named("supports", _UNICODE), _named("refines", _TIDE), kind=None,
                span="Der Haken ist blau — 港口 (im Herbst)"),
        _read("Boathook log", "units"),
        _edit("Boathook log", "replace_text", old_text="is soft", new_text="is hard"),
        _linked("Boathook log", "torn", _named("supports", _TIDE), expect=READ, kind=None),  # nothing to add
        Step("save_source", {"title": "Boathook bill", "source_kind": "letter", "content": "Dear harbor,\n\none boathook.\n"}, SAVED),
        _linked("Boathook log", "torn", _named("derived_from", "Boathook bill"), kind=None),  # the page cites it
        _read("Boathook log", "history"),
        _read(_TIDE),
    )),
    Case("edit_note/links_of_a_line", (  # a line has no place for a link, so it gets a heading, and the others stay
        _create("Winch rope log", "The rope is new." + _LINES.format("rope")),
        _read("Winch rope log", "units"),
        _edited("Winch rope log", 1, _named("supports", _TIDE), kind="hypothesis", text="Das rope ist alt"),
        _read("Winch rope log", "units"),
        _edited("Winch rope log", 0, _named("refines", _ROSTER), _named("supports", _UNICODE), kind="claim",
                text="The rope is wet"),
        _read("Winch rope log"),
        _read(_TIDE),
    )),
    Case("edit_note/links_of_a_claim", (  # others, fewer, the same, and none
        _create("Slip chain log", "The chain is long." + _LINES.format("chain")),
        _claimed("Slip chain log", "The chain holds a barge", _named("supports", _TIDE), _named("refines", _ROSTER), name="barge"),
        _read("Slip chain log", "units"),
        _edited("Slip chain log", 2, _named("supports", _TIDE), _named("contradicts", _UNICODE), text="The chain holds two"),
        _read("Slip chain log", "units"),
        _edited("Slip chain log", 2, _named("contradicts", _UNICODE), text="The chain holds two"),  # the page keeps its bytes
        _read("Slip chain log", "units"),
        _edited("Slip chain log", 2, _named("contradicts", _UNICODE), text="The chain holds three"),
        _read("Slip chain log", "units"),
        _edited("Slip chain log", 2, text="The chain holds four", unlinked_reason="No other page has a chain."),
        _read("Slip chain log"),
        _read(_UNICODE),
    )),
    Case("edit_note/links_meanwhile", (  # another writer between the plan of the core and its commit
        _create("Bilge pump log", "The pump is loud." + _LINES.format("pump")),
        _claimed("Bilge pump log", "The pump clears a flood", name="flood"),
        Step("edit_note", {"note": "Bilge pump log", "action": "link_observation", "unit": "flood", "kind": "hypothesis",
                           "why": "An invented correction.", "links": [_named("supports", _TIDE)]}, SAVED,
             meanwhile=(Edit("Bilge pump log", "is loud", "is quiet"),)),
        _read("Bilge pump log"),
        _read("Bilge pump log", "units"),
    )),
    Case("edit_note/links_back", (  # Python refuses each of them, or makes it
        _create("Ballast log", "The ballast is stone." + _LINES.format("ballast")),
        _claimed("Ballast log", "The ballast keeps her even", _named("supports", _TIDE), name="even"),
        _linked("Ballast log", "even", _named("supports", _TIDE), expect=READ),  # nothing to add
        _linked("Ballast log", "even", _named("supports", "No such page"), expect="RELATIONSHIP_END_NOT_FOUND"),
        _read("Ballast log", "units"),
        _edited("Ballast log", 2, _named("supports", "No such page"), text="The ballast is gone",
                expect="RELATIONSHIP_END_NOT_FOUND"),
        _read("Ballast log", "units"),
        _edited("Ballast log", 2, _named("supersedes", _TIDE), text="The ballast is gone"),
        _read("Ballast log", "units"),
    )),
    Case("edit_note/relation_of_an_entity", (  # the page of an Entity that gains a relation to another: a promotion is kept
        entity("person", KEEPER),
        entity("organization", "Sandbar Rowing Club"),
        _edit(KEEPER, "replace_section", heading="Relations", new_text="- member_of [[Sandbar Rowing Club]]",
              create_missing=True, unlinked_reason=None),
        _read(KEEPER),
        _read("Sandbar Rowing Club"),
    )),
)
