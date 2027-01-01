"""The save sequences of a new Entity page (`connect_memory`, operation `create-entity`). `cases` adds them to its own.

Tools, plants and places, all invented. The cases of one fixture share a vault, so each has names of its own.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

from evermatter import entity_types

from .cases import (
    _ROSTER,
    _TIDE,
    GOVERNED,
    READ,
    SAVED,
    Case,
    Edit,
    Replies,
    Step,
    _create,
    _edit,
    _read,
    _recall,
    _search,
    _shown,
)
from .cases_entity_links import COOPERATIVE, own_type

_TEXT = "An invented name of the harbor."
_UNIT = "\n\n## Observations\n- [finding] It is dry #harbor"


def made(kind: str, name: str, expect: str = SAVED, *, meanwhile: Sequence[Edit] = (), external: bool = False,
         **more: Any) -> Step:
    """A call that creates one Entity. ``more`` are its other arguments; one that is a function gets the replies."""
    def arguments(replies: Replies) -> dict[str, Any]:
        given = {key: value(replies) if callable(value) else value for key, value in more.items()}
        return {"operation": "connections.create_entity",
                "arguments": {"entity_type": kind, "name": name, "summary": _TEXT, **given}}

    return Step("manage_memory", arguments if any(map(callable, more.values())) else arguments({}),  # type: ignore[arg-type]
                expect, external, meanwhile)


def _distinct(step: int) -> Callable[[Replies], dict[str, str]]:
    """The caller's word that the Entity is another thing than the pages that this earlier step named."""
    return lambda replies: {"outcome": "distinct", "candidate_fingerprint": _print(replies[step])}


def _print(reply: dict[str, Any]) -> str:
    """The fingerprint of a preparation, or the one that a refusal names in its words."""
    if "identity_preparation" in reply:
        return reply["identity_preparation"]["candidate_fingerprint"]
    return re.search(r"candidate_fingerprint: ([0-9a-f]{64})", str(reply))[1]  # type: ignore[index]


def found(name: str) -> Step:
    return Step("inspect_memory", {"operation": "connections.resolve_entity", "arguments": {"name": name}}, READ)


#: One new page of each type that ships, by the registry's own list.
_EACH = tuple(made(kind, f"Tarred {kind.replace('-', ' ')} hook") for kind in entity_types.core_registry().active_ids)

CASES: tuple[Case, ...] = (
    Case("connect_memory/each_type", (
        *_EACH, _read("Tarred concept hook"), _search("tarred hook"), _recall("What is the tarred concept hook?"),
        found("tarred  CONCEPT hook"),
    )),
    Case("connect_memory/fields", (  # each field that a type takes, and one that it does not take
        made("person", "Cask cooper", affiliation="Barrel yard", relationship="supplier", domain="wood",
             why_in_kb="The yard asks for casks.\n\nTwice a year.", tags=["Barrel Yard", "oak_wood", "oak-wood"]),
        made("concept", "Barrel bilge", domain="wood", tags=["2026", "oak's"]),
        made("library", "Hoopgauge", language="Rust", repo="hoops/gauge", license="MIT", used_in=["Barrel yard", "true"]),
        made("decision", "Buy oak staves", decided="2026-03-01", decision_status="accepted", project="harbor"),
        made("organization", "Stave guild", affiliation="not a field of the type", slug="guild-of-staves"),
        made("concept", "Barrel hoop", affiliation=""),
        _read("Cask cooper"), _read("Hoopgauge"), _read("Buy oak staves"), _read("Stave guild"),
    )),
    Case("connect_memory/refused_fields", (
        made("decision", "Buy oak hoops", decided="2026-03-02"),
        made("decision", "Buy elm staves", "INVALID_LINK", decision_status="maybe"),
        made("decision", "Buy ash staves", decision_status="proposed", project="stave-yard"),  # a new project
        made("person", "Hoop smith", affiliation="[[Barrel yard]]"),  # a header reads it as a list
        made("sloop", "Barrel sloop", "ENTITY_TYPE_UNKNOWN"),
        made("concept", "Barrel slug", "INVALID_SLUG", slug="Not A Slug"),
        made("concept", "Barrel lid", "ENTITY_FACET_UNDECLARED", facets={"wood": "oak"}),
        made("concept", "Barrel tap", ref="Barrel bilge"),
    )),
    Case("connect_memory/names", (  # what no file name holds, a long name, and a name in another script
        made("concept", "Tide: rope / chain?"), made("concept", "Fender [cork]"), made("concept", "Mast step..."),
        made("concept", "Kettle" + " of the long pier" * 9), made("concept", "潮汐表"), made("concept", "Näher am Kai"),
        made("concept", "index"), made("concept", "Naming rope 🪢"),
        _read("Tide: rope / chain?"), _read("潮汐表"),
    )),
    Case("connect_memory/slugs", (  # a file name of the caller's own may stand in another folder, but not in this one
        made("concept", "Rake for the pan", slug="pan-rake"), made("library", "Rake for the pit", slug="pan-rake"),
        made("concept", "Rake for the pond", "ENTITY_EXISTS", slug="pan-rake"),
        made("concept", "Rake for the pool", slug="pool-rake", connections=["Rake for the pit"]),
        made("concept", "  Rake for the port "), found("Rake for the pit"), _search("rake for the pan"),
    )),
    Case("connect_memory/same_name", (
        made("concept", "Bollard cap"), made("concept", "Bollard cap", "ENTITY_EXISTS"),
        made("concept", "bollard CAP", "ENTITY_EXISTS"), made("concept", "Ｂollard  cap", "ENTITY_EXISTS"),
        _read("Bollard cap"), found("Bollard cap"),
    )),
    Case("connect_memory/namesake", (  # of another type: a decision, and the same one after a third page came
        made("concept", "Heron crane"), made("library", "Heron crane", READ),
        made("library", "Heron crane", identity_decision=_distinct(1)),
        made("organization", "Heron crane", "STALE_IDENTITY_DECISION", identity_decision=_distinct(1)),
        made("organization", "Heron crane", READ), made("organization", "heron crane", identity_decision=_distinct(4)),
        made("person", "No such crane", "STALE_IDENTITY_DECISION", identity_decision=_distinct(4)),
        found("heron crane"),
    )),
    Case("connect_memory/aliases", (
        made("organization", "Quay ropewalk", aliases=["Ropewalk yard", "The long shed", "QUAY  ropewalk", "縄工場"]),
        found("the LONG shed"), made("concept", "The long shed", READ), made("organization", "Ropewalk yard", "ENTITY_EXISTS"),
        made("concept", "Hemp store", "ENTITY_EXISTS", aliases=["ropewalk yard"]),
        made("concept", "Watch list", "ENTITY_EXISTS", aliases=[_ROSTER]),  # a note answers to it
        made("concept", "Hemp loft", "INVALID_LINK", aliases=["x" * 65]),
        _read("Quay ropewalk"), _recall("Who runs the long shed?"),
        # The caller decides with the fingerprint of the refusal or of the preparation: about a note, an Entity and a namesake.
        made("concept", "Watch list", aliases=[_ROSTER], identity_decision=_distinct(5)),
        made("concept", "Hemp store", aliases=["ropewalk yard"], identity_decision=_distinct(4)),
        made("library", "Quay ropewalk", READ, aliases=["縄工場"]),
        made("library", "Quay ropewalk", aliases=["縄工場"], identity_decision=_distinct(11)),
        found("ropewalk yard"), _read("Watch list"),
    )),
    Case("connect_memory/related", (  # two Entities with a relation between them
        made("organization", "Lantern works"), made("person", "Lantern maker", relations=[{"kind": "works_at", "target": "Lantern works"}]),
        made("organization", "Lantern office", relations=[
            {"kind": "part_of", "target": "[[Lantern works]]"}, {"kind": "part_of", "target": "lantern works"}]),
        _read("Lantern maker"), _read("Lantern works"), found("Lantern maker"),
    )),
    Case("connect_memory/connected", (  # to a note, to a name that no page has, and to an Entity
        made("concept", "Lamp oil", connections=[f"[[{_TIDE}]]", "  ", _ROSTER, _TIDE]),
        made("concept", "Lamp wick", connections=["No such lamp"], summary=f"See [[{_TIDE}]] and [[No such wick]]."),
        made("concept", "Lamp glass", connections=[_TIDE, COOPERATIVE]),
        made("concept", "Lamp hook", relations=[{"kind": "part_of", "target": "No such lamp hook"}]),
        made("concept", "Lamp post", relations=[{"kind": "relates_to", "target": COOPERATIVE}]),
        made("concept", "Lamp cord", summary="It names [[Lamp cord]] itself.", connections=["Lamp cord"]),
        _read("Lamp oil"), _read("Lamp wick"), _read(_TIDE),
    )),
    Case("connect_memory/hiding_text", (  # an open fence, and a heading of its own
        made("concept", "Open crate", summary="A crate.\n\n```text\nopen", connections=[_TIDE]),
        made("concept", "Shut crate", "INVALID_LINK", summary="A crate.\n\n```text\nopen", relations=[{"kind": "part_of", "target": COOPERATIVE}]),
        made("concept", "Red crate", "INVALID_LINK", summary="A crate.\n\n## Relations\n\n- part_of [[Open crate]]"),
        made("concept", "Blue crate", summary="A crate.\n\n- [finding] It floats #harbor"),
    )),
    Case("connect_memory/name_of_a_note", (  # a note elsewhere has the file name
        _create("Salt pan", f"Rake it as [[{_TIDE}]] says." + _UNIT, linked=True), made("concept", "Salt pan"),
        _shown(1), found("Salt pan"),
    )),
    Case("connect_memory/own_type", (
        own_type(), made("venue", "Net loft hall"), made("Event Venue", "Sail loft hall"), made(" Venues ", "Oar loft hall"),
        _read("Net loft hall"),
    )),
    Case("connect_memory/meanwhile_same_name", (  # another writer takes the name, or the alias, between the plan and the commit
        made("concept", "Gull nest"),
        made("concept", "Gull roost", "ENTITY_EXISTS", meanwhile=(Edit("Gull nest", "title: Gull nest", "title: Gull roost"),)),
        made("concept", "Gull shelf", "ENTITY_EXISTS", aliases=["Gull ledge"],
             meanwhile=(Edit("Gull nest", "tags: []", "aliases: [Gull ledge]\ntags: []"),)),
        made("concept", "Gull perch"), found("Gull roost"), found("Gull ledge"), found("Gull shelf"),
    )),
    Case("connect_memory/inactive", (  # an Entity that left the current ones has the name
        made("library", "Ebb gate"), _edit("Ebb gate", "set_fields", fields={"status": "archived"}, unlinked_reason=None),
        made("concept", "Ebb gate"), found("Ebb gate"),
        made("concept", "Ebb door", aliases=["Ebb hatch"]), made("library", "Ebb hatch", READ),
    )),
    Case("connect_memory/guest", (
        made("concept", "Host berth"), made("concept", "Guest berth", external=True), found("Guest berth"),
    )),
    Case("connect_memory/governed", (made("concept", "Pilot berth"), found("Pilot berth")),
         GOVERNED, python="the engine gives a new Entity back in a vault with an access policy"),
)
