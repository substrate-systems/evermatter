"""The save sequence of notes in a vault that has relations of its own.

It runs after all other cases, since the vault keeps its relations. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import _ROSTER, READ, SAVED, Case, Step, _create, _edit, _observe, _read, _search

#: Relations that the engine knows as Python does: with a second name, below one that names where a claim comes from,
#: below one that says no more than that two pages are related, with ends of its own, and the same from both sides.
KNOWN: dict[str, dict[str, Any]] = {
    "harbor.leans_on": {"parent": "supports", "description": "Leans on another pier", "aliases": ["rests_upon"]},
    "harbor.drawn_after": {"parent": "derived_from", "description": "Was drawn after an older chart"},
    "harbor.lies_near": {"parent": "relates_to", "description": "Lies in sight of another pier",
                         "attributes": {"direction": "symmetric"}},
    "harbor.speaks_of": {"parent": "about_entity", "description": "Speaks of a cooperative",
                         "attributes": {"endpoints": {"subject": ["role:compiled"], "object": ["entity:organization"]}}},
    "harbor.seen_beside": {"parent": "observed_in", "description": "Was seen beside another pier"},
}
#: Relations that Python alone judges: two that hold for some pages only, one that is no longer in use, one by which a
#: note replaces another one, and one that no text of a page may state.
OTHERS: dict[str, dict[str, Any]] = {
    "harbor.of_harbor": {"parent": "supports", "description": "Holds in one project",
                          "attributes": {"scope": {"projects": ["harbor"]}}},
    "harbor.of_insight": {"parent": "supports", "description": "Holds for one type",
                           "attributes": {"scope": {"page_types": ["insight"]}}},
    "harbor.old_lean": {"parent": "supports", "description": "Leaned on a pier", "status": "deprecated",
                        "replaced_by": "harbor.leans_on"},
    "harbor.takes_over": {"parent": "supersedes", "description": "Takes the place of another pier"},
    "harbor.in_a_link": {"parent": "supports", "description": "Stands in a plain link",
                         "attributes": {"origins": ["wikilink"]}},
}


def registered(at: int) -> list[tuple[str, dict[str, Any]]]:
    """The calls that give a vault these relations. The first one is step ``at`` of its case."""
    return [
        ("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "relations"}}),
        ("manage_memory", {"operation": "schema.save", "arguments": {
            "subject": "relations", "proposal": {"upsert": {**KNOWN, **OTHERS}}, "why": "Invented relations of the piers.",
            "expected_hash": {"$reply": [at, "content_hash"]}}}),
    ]


def _registered() -> list[Step]:
    (look, asked), (save, given) = registered(0)
    values = given["arguments"]
    return [Step(look, asked, READ), Step(save, lambda replies: {
        **given, "arguments": {**values, "expected_hash": replies[0]["content_hash"]}}, READ)]


# The chart is a page of this case alone: earlier cases leave more pages with the titles of the fixture.
_PIER, _GAUGE, _CHART = "Leaning pier", "Tide gauge on the pier", "Chart of the pier channel"

CASES: tuple[Case, ...] = (
    Case("create_note/own_relation", (
        *_registered(),
        _create(_CHART, "Drawn from the quay.\n\n## Observations\n- [finding] The channel is two boats wide #harbor"),
        _create(_PIER, f"It leans.\n\n## Observations\n- [finding] Two posts are bent #harbor ^posts\n\n## Relations\n"
                f"- harbor.leans_on [[{_CHART}]]\n- rests_upon [[{_ROSTER}]]\n- harbor.lies_near [[{_ROSTER}]]\n"
                "- harbor.leans_on [[A pier nobody built]]", linked=True, detail="full"),
        _create(_GAUGE, f"Read each day.\n\n- Rests Upon: [[{_PIER}]], and [[{_CHART}]]\n- harbor.drawn_after [[{_ROSTER}]]\n\n"
                f"## Decision\n- category: decision\n- relations: rests_upon: [[{_PIER}#posts]]\n\nKeep the gauge",
                linked=True, detail="full"),
        _observe(_PIER, "A third post is bent", detail="full"),
        _observe(_PIER, "The tide bent it", links=[{"relation": "supports", "page": _CHART}]),
        _edit(_PIER, "replace_text", old_text="- rests_upon", new_text="- harbor.drawn_after", detail="full"),
        _edit(_PIER, "replace_text", old_text="- harbor.lies_near", new_text="- depends_on"),
        _edit(_GAUGE, "set_tags", tags=["quay"]),
        _edit(_GAUGE, "replace_text", old_text="Read each day", new_text="Read at noon", detail="full"),
        _read(_PIER), _read(_PIER, "units"), _read(_GAUGE), _read(_CHART), _search("which pier leans on the tide"),
    )),
)

#: Relations of the vault by which a page takes the sensitivity classes of the page that it names: one says so itself,
#: and one has it from its parent.
BRINGING: dict[str, dict[str, Any]] = {
    "harbor.rests_on": {"parent": "supports", "description": "Rests on what a bill says",
                             "attributes": {"behaviours": ["inherits_sensitivity"]}},
    "harbor.quotes": {"parent": "cites", "description": "Quotes another page"},
}
_BILL, _BOARD = "Tar bill of the pier", "Notice board of the pier"


def _adding(relations: dict[str, dict[str, Any]]) -> list[Step]:
    (look, asked), (save, given) = registered(0)
    return [Step(look, asked, READ), Step(save, lambda replies: {**given, "arguments": {
        **given["arguments"], "proposal": {"upsert": relations}, "expected_hash": replies[0]["content_hash"]}}, READ)]


def _moved(relation: str) -> list[Step]:
    """A note that rests on the bill by this relation, and that then lets go of the bill's class in two edits."""
    title, line = f"Note that {relation.partition('.')[2] or relation} a bill".replace("_", " "), f"- {relation} [[{_BILL}]]"
    return [
        _create(title, "Tar was bought.\n\n## Observations\n- [finding] Two barrels came #harbor\n\n## Relations\n" + line,
                linked=True, detail="full"),
        _observe(title, "A third barrel came", detail="full"),
        _edit(title, "replace_text", old_text=line, new_text=f"- supports [[{_BILL}]]", detail="full"),
        _read(title),
        _edit(title, "replace_text", old_text=f"[[{_BILL}]]", new_text=f"[[{_BOARD}]]", detail="full"),
        _read(title),
    ]


#: What a relation can do beyond its meaning (`relation_registry.RELATION_BEHAVIOURS`), but for the one by which a note
#: replaces another one: `OTHERS` has such a relation.
BEHAVIOURS = (
    "associative", "bears_on", "corrects", "earlier_than_target", "fallback", "inherits_sensitivity", "later_than_target",
    "lifts", "membership", "names_assessed_claim", "names_subject", "opposes", "plain_link", "settles", "sources",
)
#: A relation of the vault for each of them, and one below each of two shipped relations that no other case has as a parent.
DOING: dict[str, dict[str, Any]] = {
    **{f"harbor.as_{behaviour}": {"parent": "supports", "description": f"Does what {behaviour} says",
                                   "attributes": {"behaviours": [behaviour]}} for behaviour in BEHAVIOURS},
    "harbor.under_cites": {"parent": "cites", "description": "Quotes a line of another page"},
    "harbor.under_blocks": {"parent": "blocks", "description": "Keeps another page from its end"},
}
_LEDGER, _SHED, _ASKED = "Rope ledger of the pier", "Rope shed of the pier", "Rope that nobody paid"
_ALL_THREE = "Note that settles and quotes a ledger"
_THREE = ("harbor.as_settles", "harbor.under_cites", "harbor.as_inherits_sensitivity")


#: What Python answers to a relation that says too little to stand in a note without a word of the author.
_WEAK = {"harbor.as_fallback": "FALLBACK_RELATION_NEEDS_REVIEW", "harbor.as_plain_link": "PLAIN_LINK_REFUSED"}


def _doing(relation: str) -> Step:
    title = f"Note by {relation.partition('.')[2]}".replace("_", " ")
    return _create(title, f"Rope was bought.\n\n## Observations\n- [finding] Two coils came #harbor\n\n## Relations\n"
                   f"- {relation} [[{_LEDGER}]]\n- supports [[{_SHED}]]",
                   _WEAK.get(relation, SAVED), linked=True, detail="full")


#: The shipped relation comes first: a step that differs there too is no fault of the vault's own relations.
CLASSED: tuple[Case, ...] = (
    Case("create_note/own_relation_class", (
        *_adding(BRINGING),
        _create(_BILL, "What the tar cost.\n\n## Observations\n- [finding] The tar was paid #harbor", sensitivity=["financial"]),
        _create(_BOARD, "What hangs there.\n\n## Observations\n- [finding] The board is wet #harbor"),
        *(step for relation in ("derived_from", *BRINGING) for step in _moved(relation)),
        _read(_BILL),
    )),
    Case("create_note/own_relation_behaviours", (
        *_adding(DOING),
        _create(_LEDGER, "What the rope cost.\n\n## Observations\n- [finding] The rope was paid #harbor",
                sensitivity=["financial"]),
        _create(_SHED, "What lies there.\n\n## Observations\n- [finding] The shed is dry #harbor"),
        _create(_ASKED, "Still open.\n\n## Observations\n- [question] Who pays for the rope #harbor ^who"),
        *(_doing(relation) for relation in DOING),
        _create(_ALL_THREE, "Rope was bought.\n\n## Observations\n- [finding] Two coils came #harbor\n\n## Relations\n"
                + "\n".join(f"- {relation} [[{_LEDGER}]]" for relation in _THREE), linked=True, detail="full"),
        _observe(_ALL_THREE, "A third coil came", detail="full"),
        *(_edit(_ALL_THREE, "replace_text", old_text=f"- {relation} [[{_LEDGER}]]", new_text=f"- supports [[{page}]]",
                detail="full") for relation, page in zip(_THREE, (_LEDGER, _SHED, _ASKED), strict=True)),
        _edit(_ALL_THREE, "replace_text", old_text=f"- supports [[{_LEDGER}]]", new_text="- supports [[Dockside mooring checklist]]",
              detail="full"),
        _create("Note that settles a question", f"Settled.\n\n## Decision\n- category: decision\n"
                f"- relations: harbor.as_settles: [[{_ASKED}#who]]\n\nThe harbor pays\n\n## Relations\n"
                f"- harbor.as_settles [[{_ASKED}]]", linked=True, detail="full"),
        _read(_ALL_THREE), _read(_ASKED, "units"), _read(_LEDGER),
    )),
)
