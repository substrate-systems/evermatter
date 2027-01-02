"""The save sequences of `edit_note` that set one field in the header of a note (`set_fields`).

`native/test_note_fields.py` names each step that the engine gives back, and why. Everything here is invented.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .cases import (
    _LONG,
    _PYTHONS,
    _ROSTER,
    _UNICODE,
    READ,
    SAVED,
    TIDE,
    Case,
    Edit,
    Step,
    _edit,
    _line,
    _observe,
    _page,
    _read,
    _reply,
)

_BUOY, _FERRY, _SLUICE, _GANGWAY, _TIMBER, _ANCHOR, _CAPSTAN, _BOLLARD = (
    "Buoy paint notes", "Ferry bell notes", "Sluice gate notes", "Gangway plank notes", "Timber raft notes", "Anchor chain notes",
    "Capstan grease notes", "Bollard rope notes",
)
_COOPERATIVE = "Marlowe Tide Cooperative"


def _set(note: Any, field: str, value: Any, expect: str = SAVED, *, meanwhile: Sequence[Edit] = (), **more: Any) -> Step:
    return _edit(note, "set_fields", expect, meanwhile=meanwhile, fields={field: value}, **more)


def _made(*pages: Edit) -> Step:
    """Another writer's pages, which come while a field of a page that no case reads again is set."""
    return _set(_LONG, "watch_round", pages[0].page, meanwhile=pages)


#: A header with a field in each form. The one that stands last has `updated` above it.
_FORMS = """depth: 3
crew: [ada, "no"]
ropes:
- hemp
- wire
lamps:
  - bow
  - stern
signal:
note: said once
updated: 2026-03-01T08:00:00Z
buoy: red
"""

CASES: tuple[Case, ...] = (
    Case("edit_note/fields_values", (
        _set(TIDE, "severity", "low tide"),
        _set(TIDE, "pier_words", "north: \"old\" # and [new]"),
        _set(TIDE, "pier_name", "Größe der 港口 — ½"),
        _set(TIDE, "is_open", "yes"), _set(TIDE, "opened", "2026-03-01"), _set(TIDE, "bell_time", "12:30"),
        _set(TIDE, "said", "it's \"so\" \\ there"), _set(TIDE, "left_out", ""), _set(TIDE, "padded", " a "),
        _set(TIDE, "boats", 12), _set(TIDE, "below", -3), _set(TIDE, "has_lamp", True), _set(TIDE, "has_bell", False),
        _set(TIDE, "crew", ["ada", "no", "a, b", "ü", "7"]), _set(TIDE, "crew_away", []), _set(TIDE, "tags", ["harbor", "ebb"]),
        _read(TIDE), _read(TIDE, "history"),
    )),
    Case("edit_note/fields_old_forms", (  # each form of the old value goes, and the field moves to the end
        _made(_page(_BUOY, 0xF0, front=_FORMS)),
        _set(_BUOY, "depth", 4), _set(_BUOY, "crew", ["ada"]), _set(_BUOY, "ropes", ["hemp"]), _set(_BUOY, "lamps", "bow"),
        _set(_BUOY, "signal", True), _set(_BUOY, "buoy", "green"), _set(_BUOY, "signal", "lit"), _set(_BUOY, "lamps", False),
        _set(_BUOY, "note", "said twice"), _set(_BUOY, "Depth", 5),
        _read(_BUOY), _read(_BUOY, "history"),
    )),
    Case("edit_note/fields_old_words", (  # what YAML reads is what the old value was
        _made(_page(_FERRY, 0xF1, front="rung: yes\ncount: 1_000\nmode: 0o17\nhour: 12:30\ntone: ~\nrange: 0x1F\nday: 2026-03-01\n"
                                       "pace: 1.5\nseen: 2026-03-01 08:00:00\nparts: {a: 1}\nmixed: [a, 1]\nlink: '[[Bell]]'\n"
                                       "again: 1\nfolded: >\n  two\n  words\n")),
        _set(_FERRY, "rung", "no"), _set(_FERRY, "count", 1001), _set(_FERRY, "mode", "loud"), _set(_FERRY, "hour", "13:30"),
        _set(_FERRY, "tone", "low"), _set(_FERRY, "range", 32),
        _set(_FERRY, "day", "2026-03-02"), _set(_FERRY, "pace", 2), _set(_FERRY, "seen", "late"), _set(_FERRY, "parts", "none"),
        _set(_FERRY, "mixed", ["a"]), _set(_FERRY, "link", "none"), _set(_FERRY, "again", True),
        _read(_FERRY),
        _set(_FERRY, "folded", "one", "RELATION_REVIEW_STABLE_ID_REQUIRED"),
        _read(_FERRY),
    )),
    Case("edit_note/fields_same_twice", (  # Python keeps no history of the second save
        _set(_ROSTER, "severity", "low"), _set(_ROSTER, "severity", "low"), _read(_ROSTER), _read(_ROSTER, "history"),
        _set(_ROSTER, "severity", "high"), _read(_ROSTER, "history"),
    )),
    Case("edit_note/fields_reviewed", (
        _set(_ROSTER, "lamp_oil", "whale", preview=True, detail="full", expect=READ),
        _set(_ROSTER, "lamp_oil", "whale", review=lambda replies: replies[0]["semantic"]["transition_token"]),
        _read(_ROSTER), _read(_ROSTER, "history"),
    )),
    Case("edit_note/fields_on_a_save", (
        _observe(_UNICODE, "The kettle was cold at noon"), _set(_UNICODE, "kettle", "cold"),
        _observe(_UNICODE, "The kettle was warm at dusk"), _set(_UNICODE, "kettle", "warm"),
        _read(_UNICODE), _set(_reply(-1, "id"), "kettle", "hot"),
        _read(_UNICODE), _read(_UNICODE, "history"),
    )),
    Case("edit_note/fields_places", (  # what says where a page belongs, and whether it is current
        _made(_page(_SLUICE, 0xF2)),
        _set(_SLUICE, "status", "active"), _set(_SLUICE, "project", "harbor"), _set(_SLUICE, "projects", ["harbor"]),
        _set(_SLUICE, "status", "concluded"),
        _set(_SLUICE, "status", "draft"), _set(_SLUICE, "severity", "low"), _set(_SLUICE, "status", "active"),
        _set(_SLUICE, "project", "lantern-works"), _set(_SLUICE, "status", "Draft"),
        _read(_SLUICE), _read(_SLUICE, "history"),
    )),
    Case("edit_note/fields_archived", (  # a page that leaves the current notes, while others still link to it
        _made(_page(_CAPSTAN, 0xF6)),
        _observe(_CAPSTAN, "The capstan turned at noon"), _observe(_ROSTER, f"As the [[{_CAPSTAN}]] say"),
        _set(_CAPSTAN, "status", "archived", unlinked_reason=None), _read(_CAPSTAN), _read(_CAPSTAN, "history"),
        _set(_CAPSTAN, "severity", "low", unlinked_reason=None), _observe(_ROSTER, "The capstan is gone"),
        _read(_CAPSTAN), _read(_ROSTER),
    )),
    Case("edit_note/fields_python_keeps", (
        _made(_page(_GANGWAY, 0xF3)),
        _set(_GANGWAY, "type", "pattern"), _set(_GANGWAY, "entity_type", "person", "KIND_CHANGE_NEEDS_MOVE"), _set(_GANGWAY, "aliases", ["Plank notes"]),
        _set(_GANGWAY, "learned_aliases", ["Board notes"]), _set(_GANGWAY, "topics", ["planks"]),
        _set(_GANGWAY, "outcome", "splendid", "INVALID_OUTCOME"), _set(_GANGWAY, "sensitivity", ["health"]),
        _set(_GANGWAY, "sources", [f"[[{TIDE}]]"], "UNRESOLVED_SOURCE_CITATION"), _set(_GANGWAY, "views", "all"), _set(_GANGWAY, "supersedes", "Harbor"),
        _set(_GANGWAY, "title", "Plank notes"), _set(_GANGWAY, "updated", "now", "INVALID_SET"), _set(_GANGWAY, "evermatter_id", "none", "INVALID_SET"),
        _set(_GANGWAY, "moved_from", "none", "INVALID_SET"), _set(_GANGWAY, "confidence", "high", "EXCLUDED_FIELD"),
        _read(_GANGWAY),
    )),
    Case("edit_note/fields_names", (  # of a note, and of an Entity without a unit, whose names other pages may mention
        _made(_page(_BOLLARD, 0xF7)),
        _set(_BOLLARD, "aliases", ["Bollard rope list", "Rope: the list"]), _set(_BOLLARD, "aliases", "Rope list"),
        _set(_BOLLARD, "aliases", [_BOLLARD, " "]), _set(_BOLLARD, "aliases", []),
        _set(_BOLLARD, "aliases", ["Rope list", _COOPERATIVE.lower()], "ENTITY_EXISTS"), _set(_BOLLARD, "aliases", "Marlowe Co-op", "ENTITY_EXISTS"),
        _set(_BOLLARD, "Aliases", ["Rope list"]), _set(_BOLLARD, "aliases", []),
        _set(_COOPERATIVE, "aliases", ["Marlowe Co-op", "Tide fishers"], unlinked_reason=None),
        _set(_COOPERATIVE, "aliases", ["Tide fishers"], unlinked_reason=None),
        _read(_BOLLARD), _read(_BOLLARD, "history"), _read(_COOPERATIVE), _read(_COOPERATIVE, "history"), _read(TIDE),
    )),
    Case("edit_note/fields_other_values", (
        _made(_page(_TIMBER, 0xF4)),
        _set(_TIMBER, "depth", None), _set(_TIMBER, "depth", 1.5), _set(_TIMBER, "depth", {"low": 1}), _set(_TIMBER, "depth", ["a", 1]),
        _set(_TIMBER, "depth", "two\nlines"), _set(_TIMBER, "depth", f"[[{TIDE}]]"), _set(_TIMBER, "a b: c", "low", "INVALID_FRONTMATTER"),
        _edit(_TIMBER, "set_fields", "INVALID_ARGUMENT", fields={"depth": 1, "width": 2}),
        _set(_TIMBER, "depth", 1, "INVALID_ARGUMENT", tags=["harbor"]),
        _set("No such raft", "depth", 1, "NOT_FOUND"),
        _read(_TIMBER),
    )),
    Case("edit_note/fields_other_folders", (
        Step("save_source", {"title": "Raft buyer letter", "source_kind": "letter", "content": "The raft is sold.\n"}, SAVED),
        _set("Raft buyer letter", "severity", "low", "APPEND_ONLY"),
        _set("Marlowe Tide Cooperative", "severity", "low"),
        _set("Marlowe Tide Cooperative", "birth_date", "soon", "INVALID_LIFE_DATE"),
    ), python=_PYTHONS),
    Case("edit_note/fields_meanwhile", (  # another hand changes the page between the plan and the commit
        _made(_page(_ANCHOR, 0xF5, front="depth: 5\n")),
        _set(_ANCHOR, "depth", 6, meanwhile=(_line(_ANCHOR),)),
        _set(_ANCHOR, "depth", 7, meanwhile=(Edit(_ANCHOR, "depth: 6", "depth: 8"),)),
        _read(_ANCHOR), _read(_ANCHOR, "history"),
    )),
)
