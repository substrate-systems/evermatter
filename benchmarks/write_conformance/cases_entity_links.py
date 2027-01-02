"""The save sequences of notes that relate to an Entity page, and of observations with a link in their context.

They run after the cases of `cases.py`, on the same vault. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import (
    _LONG,
    _PYTHONS,
    _ROSTER,
    READ,
    SAVED,
    Case,
    Step,
    _create,
    _edit,
    _observe,
    _read,
    _search,
    _unit,
)

_MEMO = "Dockside memo"  # a `create_note` case gives the tide log a namesake
COOPERATIVE = "Marlowe Tide Cooperative"
KEEPER, METHOD = "Wren Tarrow", "Tide bell method"
PILOT, LOFT, CREW = "Osk Fennimore", "Net mending loft", "Fogbank rowing crew"
#: A type that the vault adds below a shipped one. The names stand in no order of the alphabet.
VENUE = {"schema_version": 1, "entity_types": {"venue": {
    "parent": "concept", "label": "Venue", "folder": "Venues", "aliases": ["event venue"], "status": "active",
    "capture_guidance": "An invented place where people meet.",
}}}


def entity(kind: str, name: str) -> Step:
    return Step("manage_memory", {"operation": "connections.create_entity", "arguments": {
        "entity_type": kind, "name": name, "summary": "An invented name of the harbor.",
    }}, SAVED)


def own_type() -> Step:
    """No page shows this save, which the oracle asks of one. The next step needs the type."""
    return Step("manage_memory", {"operation": "schema.save_entity_types", "arguments": {
        "proposal": VENUE, "why": "An invented kind of place.",
    }}, READ)


def _to(relation: str, page: str) -> dict[str, Any]:
    return {"relation": relation, "page": page}


def _replaced(note: str, old: str, new: str, *links: dict[str, Any], **more: Any) -> Step:
    return _edit(note, "supersede_observation", span=old, text=new, links=list(links), **more)


def _related(note: str, text: str, *links: dict[str, Any], **more: Any) -> Step:
    return _observe(note, text, links=list(links), **more)


CASES: tuple[Case, ...] = (
    Case("add_observation/entity_of_any_type", (  # its own type, and a relation that takes each of them
        entity("person", KEEPER),
        _related(_ROSTER, "The keeper reads the rota aloud", _to("about_entity", KEEPER)),
        _related(_ROSTER, "The cooperative prints the rota", _to("about_entity", COOPERATIVE)),
        _read(_ROSTER, "units"), _read(KEEPER), _read(COOPERATIVE), _search("prints the rota"),
    )),
    Case("add_observation/entities_in_one_call", (
        _related(_ROSTER, "The keeper sold the rota", _to("supports", COOPERATIVE), _to("about_entity", KEEPER)),
        _read(_ROSTER, "units"), _read(KEEPER), _read(COOPERATIVE),
    )),
    Case("add_observation/entity_and_symmetric_relation", (
        _related(_MEMO, "The cooperative counted another tide", _to("contradicts", COOPERATIVE)),
        _observe(COOPERATIVE, "The log counted another tide", links=[_to("contradicts", _MEMO)]),
        _observe(_MEMO, "Both counts stand"), _read(_MEMO), _read(COOPERATIVE, "units"),
    )),
    Case("add_observation/linked_context", (
        _observe(_MEMO, "The first gauge stuck", context=f"at [[{_ROSTER}]]"),
        _observe(_MEMO, "The second gauge stuck", context=f"  between [[{_LONG.lower()}]] and [[{_ROSTER}]] "),
        _observe(_MEMO, "The third gauge stuck", context=f"see [[{_LONG}#Observations|the (long) watch]]"),
        _related(_MEMO, "The fourth gauge stuck", _to("supports", _ROSTER), context=f"with [[{COOPERATIVE}|the boats]]"),
        _read(_MEMO), _read(_MEMO, "units"), _read(_ROSTER), _read(_LONG), _read(COOPERATIVE), _search("third gauge stuck"),
    )),
    Case("add_observation/lost_context", (
        _observe(_MEMO, "The fifth gauge stuck", context="at [[No such gauge house]]"), _read(_MEMO, "units"),
        _observe(_MEMO, "A gauge of an outside hand", context=f"at [[{_ROSTER}]]", external=True), _read(_MEMO),
    ), python=_PYTHONS),
    Case("edit_note/entity_of_any_type", (
        entity("organization", CREW), entity("person", PILOT),
        _observe(_ROSTER, "The crew reads the rota aloud"),
        _replaced(_ROSTER, "The crew reads the rota aloud", "The crew sings the rota", _to("about_entity", CREW)),
        _observe(_ROSTER, "The pilot reads the rota"),
        _replaced(_ROSTER, "The pilot reads the rota", "The pilot hums the rota", _to("about_entity", PILOT),
                  context=f"after [[{_MEMO}]]"),
        _read(_ROSTER), _read(_ROSTER, "units"), _read(CREW), _read(PILOT), _read(_MEMO), _search("hums the rota"),
    )),
    Case("edit_note/entity_of_added_type", (
        own_type(), entity("event venue", LOFT),
        _observe(_ROSTER, "The rota lies in the loft"),
        _replaced(_ROSTER, "The rota lies in the loft", "The rota hangs in the loft", _to("about_entity", LOFT)),
        _read(_ROSTER, "units"), _read(LOFT),
    )),
    Case("edit_note/two_entities", (
        _observe(_ROSTER, "The pilot sold the rota"),
        _replaced(_ROSTER, "The pilot sold the rota", "The pilot lent the rota",
                  _to("supports", PILOT), _to("about_entity", CREW)),
        _read(_ROSTER, "units"),
        _edit(_ROSTER, "edit_observation", observation=_unit(-1), text="The pilot lent the old rota"),
        _edit(_ROSTER, "replace_section", heading="Loft", new_text=f"[[{PILOT}]] has the key.", create_missing=True),
        _read(_ROSTER), _read(_ROSTER, "units"), _read(CREW), _read(PILOT),
    )),
    Case("edit_note/entity_and_symmetric_relation", (
        _observe(_MEMO, "The crew counted another tide"),
        _replaced(_MEMO, "The crew counted another tide", "The crew counted two tides", _to("contradicts", CREW)),
        _edit(_MEMO, "set_tags", tags=["harbor", "counted"]), _read(_MEMO), _read(CREW, "units"),
    )),
    Case("create_note/entity", (
        _create(METHOD, f"[[{COOPERATIVE}]] rings it.\n\n## Observations\n"
                        f"- [finding] The bell follows the tide #harbor (at [[{_MEMO}]])", linked=True),
        _read(METHOD), _read(METHOD, "units"), _read(COOPERATIVE), _read(_MEMO),
    )),
    Case("edit_note/entity_that_does_not_fit", (
        _observe(_LONG, "The fog hired a pilot"),
        _replaced(_LONG, "The fog hired a pilot", "The fog hired a crew", _to("works_at", CREW)), _read(_LONG, "units"),
    )),
    # The page keeps the relation that does not fit, so each later save of it is Python's too.
    Case("add_observation/entity_that_does_not_fit", (
        _related(_LONG, "The fog hired nobody", _to("works_at", COOPERATIVE)),
        _observe(_LONG, "The fog came back"), _read(_LONG, "units"), _read(COOPERATIVE),
    ), python=_PYTHONS),
)
