"""The cases of the semantic language: categories, kinds and the registries of labels, in one overlay. `cases` adds them.

A save changes how the units of a page are read, so pages that use a new word stand there before the save, and the searches
right after it have to find them. The names of a row's attributes are in no alphabetical order, since a preview keeps the
caller's order.
"""

from __future__ import annotations

from typing import Any

from .cases import _ROSTER, _TIDE, GOVERNED, READ, Case, Edit, Step, _create, _observe, _read
from .cases_schema import _LADEN, Told, _inspect, _kept, _look, _restore, _save, _saved, _upsert
from .cases_schema_taxonomy import _hand, _seen

_CATEGORIES, _KINDS, _VERDICTS, _DIMENSIONS = "categories", "kinds", "verdicts", "dimensions"
_BELIEFS, _MODALITIES, _MODES = "belief-levels", "modalities", "inference-modes"
_OVERLAY = "_Schema/semantic-language-registry.yaml"
#: The vault of the fixture has an overlay without entries, and a case before this one may have left some.
_BARE = _hand(Edit(_OVERLAY))

_WEAR = {"description": "where a rope is worn: \"chafe\", no text\nof the rope", "aliases": ["Wear and tear", "Größe 2 ö", "abrasion"],
         "attributes": {"traits": ["standing", "question"], "teach": "a place where a rope is worn",
                        "scope": {"projects": ["quay", "pier"], "page_types": ["insight", "pattern"]}}}
_MARK = {"description": "1_000"}
_HALF = {"description": "It held in part.", "attributes": {"labels": {"sv": "Till hälften", "en": "Half true", "fi": "on"}}}
_RIGGING = {"description": "What holds the mast.", "attributes": {
    "members": {"keys": ["occurred_at"], "families": ["support"], "kinds": ["claim", "belief"]},
    "labels": {"en": "Rigging", "de": "Takelage"}, "display": ["show_origin"]}}
#: Kinds that a person wrote. A save of a new one waits for the owner's review, which is Python's.
_BY_HAND = """kinds:
  splice_note:   # of the rigger
    heading_aliases: [Splice notes]
    labels: {fi: Pujos, EN: Splice note}
    description: "What a rigger wrote."
    traits: [standing, question]
    scope: {projects: [quay, pier], page_types: [insight]}
  bend_note: {description: A note of a bend.}
"""
_FILLED = Edit(_OVERLAY, "kinds: {}\n", _BY_HAND)


def _labels(key: str, **labels: str) -> dict[str, Any]:
    return _upsert(key, {"attributes": {"labels": labels}})


def _traits(key: str, *traits: str) -> dict[str, Any]:
    return _upsert(key, {"attributes": {"traits": list(traits)}})


def _found(category: str) -> Step:
    """The units of this category, which the vault's own registry names."""
    return Step("search_memory", {
        "query": "worn rope", "filters": {"unit.category": {"$eq": category}}, "options": {"result_level": "unit"}}, READ)


def _refused(subject: str, code: str, proposal: dict[str, Any], after: Told) -> Step:
    return _save(subject, proposal, after, expect=code)


CASES: tuple[Case, ...] = (
    Case("schema_memory/words", (
        _BARE,
        _create("Worn rope watch", "A worn rope hung there.\n\n## Observations\n- [rope_wear] The worn rope lay by the pier\n"
                                   "- [wear_and_tear] The worn rope frayed twice\n\n## Splice notes\n\nThe worn rope was cut.\n"),
        _observe(_TIDE, "The worn rope held the ebb", category="rope_wear"),
        _found("rope_wear"),
        _look("preview", _CATEGORIES, proposal=_upsert("rope_wear", _WEAR)),
        _save(_CATEGORIES, _upsert("rope_wear", _WEAR)),                                                           # 5
        _found("rope_wear"), _found("Wear and tear"), _read("Worn rope watch", "units"), _inspect(_CATEGORIES),
        _observe(_ROSTER, "The worn rope has a keeper", category="abrasion"),
        _save(_CATEGORIES, _upsert("tide_mark", _MARK), _saved(5)),                                                # 11
        _save(_CATEGORIES, {"alias": {"tide_mark": ["ebb mark", "Ebb-Mark", "zinc mark"]}}, _saved(11)),           # 12
        _save(_CATEGORIES, _traits("rope_wear", "position"), _saved(12)),                                          # 13
        _found("rope_wear"),
        _save(_CATEGORIES, _traits("fact", "standing"), _saved(13)),                                               # 15
        _save(_CATEGORIES, _traits("fact"), _saved(15)),                                                           # 16
        _save(_CATEGORIES, {"deprecate": {"rope_wear": "tide_mark"}}, _saved(16)),                                 # 17
        _found("rope_wear"), _found("tide_mark"), _read("Worn rope watch", "units"),
        _save(_CATEGORIES, {"upsert": {"new_mark": {"description": "Another mark."}}, "alias": {"tide_mark": ["flood mark"]}},
              _saved(17)),                                                                                         # 21
        _inspect(_CATEGORIES), _look("history", _CATEGORIES),
        _restore(_CATEGORIES, _kept(17), _saved(21)),                                                              # 24
        _found("rope_wear"),
        _restore(_CATEGORIES, _kept(11), _saved(24)),                                                              # 26
        _found("tide_mark"), _inspect(_CATEGORIES),
        _restore(_CATEGORIES, _kept(26), _saved(26)),                                                              # 29
        _inspect(_CATEGORIES), _read("Worn rope watch", "units"),
    )),
    Case("schema_memory/labels", (
        _BARE,
        _observe(_TIDE, "The worn rope would hold", kind="hypothesis", verdict="confirmed"),
        _save(_VERDICTS, _upsert("half_true", _HALF)),                                                             # 2
        _observe(_ROSTER, "The worn rope half held", kind="hypothesis", verdict="half_true"), _read(_ROSTER, "units"),
        _save(_VERDICTS, _labels("confirmed", fi="Vahvistettu", en="Held"), _saved(2)),                            # 5
        _save(_VERDICTS, _labels("confirmed", en="Confirmed"), _saved(5)),                                         # 6
        _inspect(_VERDICTS),
        _save(_VERDICTS, _upsert("half_true", {"description": "It held a little. " * 9}), _saved(6)),              # 8
        _save(_VERDICTS, {"deprecate": {"half_true": None}}, _saved(8)),                                           # 9
        _read(_ROSTER, "units"),
        _save(_DIMENSIONS, _upsert("rigging", _RIGGING), _saved(9)),                                               # 11
        _look("preview", _DIMENSIONS, proposal=_upsert("rigging", {"attributes": {"display": []}})),
        _save(_DIMENSIONS, _upsert("rigging", {"attributes": {"display": [], "members": {"kinds": ["*"]}}}), _saved(11)),  # 13
        _save(_BELIEFS, _upsert("doubted", {"description": "Hardly.", "attributes": {"labels": {"en": "Doubted"}}}), _saved(13)),  # 14
        _save(_MODALITIES, _upsert("might", {"description": "It might."}), _saved(14)),                            # 15
        _save(_MODES, _labels("analogy", de="Analogieschluss", sv="Analogislut"), _saved(15)),                     # 16
        *(_inspect(name) for name in (_DIMENSIONS, _BELIEFS, _MODALITIES, _MODES)),
        _create("Doubted rope watch", "The rope might hold.\n\n## Claim\n\nThe worn rope might hold.\n\n- modality: might\n- credence: doubted\n"),
        _restore(_VERDICTS, _kept(9), _saved(16)),                                                                 # 22, before the others
        _inspect(_VERDICTS), _inspect(_DIMENSIONS), _read(_ROSTER, "units"),
        _restore(_MODES, _kept(22), _saved(22)),                                                                   # 26
        _inspect(_MODES),
    )),
    # A shipped entry without its last label leaves no row, and a section without a row goes.
    Case("schema_memory/labels_taken_back", (
        _BARE,
        _save(_VERDICTS, _labels("refuted", fi="Kumottu")),                                                        # 1
        _save(_VERDICTS, _labels("refuted", en="Refuted"), _saved(1)),                                             # 2
        _save(_CATEGORIES, _traits("goal", "standing"), _saved(2)),                                                # 3
        _save(_CATEGORIES, _traits("goal"), _saved(3)),                                                            # 4
        _inspect(_VERDICTS), _inspect(_CATEGORIES),
        _restore(_VERDICTS, _kept(4), _saved(4)),                                                                  # 7
        _inspect(_CATEGORIES),
    )),
    Case("schema_memory/headings", (
        _BARE,
        _create("Spliced rope watch", "A rope was spliced.\n\n## Observations\n- [finding] The rope was spliced\n\n## Splice notes\n\nThe worn rope was cut.\n\n## Bend note\n\nThe bend held.\n"),
        _look("preview", _KINDS, proposal=_upsert("splice_note", {"description": "What a rigger wrote."})),
        _save(_KINDS, _upsert("splice_note", {"description": "What a rigger wrote."})),                            # 3, a preview of what it takes over
        _save(_CATEGORIES, _upsert("tide_mark", _MARK)),                                                           # 4
        _hand(_FILLED), _inspect(_KINDS),
        _save(_KINDS, _upsert("splice_note", {"description": "What a rigger wrote of a splice."}), _seen(6)),      # 7
        _read("Spliced rope watch", "units"),
        _save(_KINDS, {"alias": {"splice_note": ["Long splice", "Älg"]}}, _saved(7)),                              # 9
        _save(_KINDS, _traits("splice_note", "question"), _saved(9)),                                              # 10
        _save(_KINDS, _upsert("splice_note", {"attributes": {"scope": {"projects": ["quay"], "page_types": ["insight"]}}}), _saved(10)),
        _read("Spliced rope watch", "units"),
        _save(_KINDS, {"deprecate": {"bend_note": "splice_note"}}, _saved(11)),                                    # 13
        _read("Spliced rope watch", "units"), _inspect(_KINDS),
        _save(_CATEGORIES, _upsert("rope_wear", _WEAR), _saved(13)),                                               # 16
        _save(_VERDICTS, _upsert("half_true", _HALF), _saved(16)),                                                 # 17
        _save(_KINDS, _labels("claim", fi="Väite"), _saved(17)),                                                   # 18, one more spelling of a heading
        _restore(_KINDS, _kept(13), _saved(17)),                                                                   # 19, a kind is active again, and two sections go
        _restore(_KINDS, _kept(7), _saved(19)),                                                                    # 20, a wider scope
        _inspect(_KINDS), _inspect(_CATEGORIES), _read("Spliced rope watch", "units"),
    )),
    # Another writer's lines, with other line ends and no end of the last one, and an entry in the log between the plan and the commit.
    Case("schema_memory/words_by_hand", (
        _BARE,
        _save(_CATEGORIES, _upsert("tide_mark", _MARK)),                                                           # 1
        _hand(Edit(_OVERLAY, "kinds: {}\nschema_version: 1\n",
                   "# Our own words.\r\nverdicts:\r\n  half_true: {labels: {EN: Half}, description: 'held\r\n    in part'}\r\n"
                   "kinds: {}\r\nschema_version: 1")),
        _inspect(_VERDICTS),
        _save(_CATEGORIES, _upsert("rope_wear", _WEAR), _seen(3),
              meanwhile=(Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | ice\n\nAn invented entry.\n\n"),)),  # 4
        _inspect(_VERDICTS), _inspect(_CATEGORIES),
        _restore(_VERDICTS, _kept(4), _saved(4)),                                                                  # 7
        _inspect(_CATEGORIES),
    )),
    Case("schema_memory/many_words", (
        _inspect(_CATEGORIES),
        *(_save(_CATEGORIES, _upsert("day_mark", {"description": f"The state of day {day}."}),
                _seen(0) if day == 0 else _saved(day)) for day in range(_LADEN + 2)),
        _look("history", _CATEGORIES), _inspect(_CATEGORIES),
        _restore(_CATEGORIES, _kept(1), _saved(_LADEN + 2), expect="UNKNOWN_REGISTRY_VERSION"),
        _restore(_CATEGORIES, _kept(_LADEN), _saved(_LADEN + 2)),
    )),
    # What Python alone saves or words.
    Case("schema_memory/words_refused", (
        _BARE,
        _inspect(_CATEGORIES),
        _refused(_CATEGORIES, "STALE_REGISTRY", _upsert("tide_mark", _MARK), lambda _replies: "0" * 64),
        _refused(_CATEGORIES, "INVALID_REGISTRY_KEY", _upsert("Tide mark", _MARK), _seen(1)),
        _refused(_CATEGORIES, "INVALID_REGISTRY_DELTA", _upsert("tide_mark", {"colour": "red"}), _seen(1)),
        _refused(_CATEGORIES, "PACK_ENTRY_FIXED", _upsert("fact", {"description": "A fact."}), _seen(1)),
        _refused(_VERDICTS, "PACK_ENTRY_FIXED", _upsert("refuted", {"description": "It fell."}), _seen(1)),
        _save(_CATEGORIES, _upsert("tide_mark", {**_MARK, "attributes": {"teach": "a" * 161}}), _seen(1)),          # 7, a finding
        _save(_CATEGORIES, _upsert("tide_mark", _MARK), _seen(1)),                                                 # 8
        _refused(_CATEGORIES, "MISSING_REPLACEMENT", {"deprecate": {"tide_mark": None}}, _saved(8)),
        _save(_CATEGORIES, {"upsert": {"ebb_mark": _MARK, "flood_mark": _MARK}}, _saved(8)),                         # 10
        _save(_CATEGORIES, _upsert("noon_mark", _MARK), _saved(10), why="See [[Harbor tide log]]."),               # 11
        _restore(_CATEGORIES, lambda _replies: "20260310T090021250000Z-00000000", _saved(11), expect="UNKNOWN_REGISTRY_VERSION"),
        _save(_CATEGORIES, _upsert("noon_mark", _MARK), _saved(11)),                                               # 13, the same bytes
        _save(_CATEGORIES, {"remove": ["ebb_mark"]}, _saved(11)),                                                  # 14
        # Python saves a word that a shipped entry has, and warns that it ignores it. The next save meets that warning.
        _save(_CATEGORIES, _upsert("dusk_mark", {**_MARK, "aliases": ["facts"]}), _saved(14)),                     # 15
        _save(_VERDICTS, _upsert("half_true", _HALF), _saved(15)),                                                 # 16
        _inspect(_CATEGORIES),
    )),
    Case("schema_memory/words_governed", (
        _BARE,
        _save(_CATEGORIES, _upsert("tide_mark", _MARK)), _inspect(_CATEGORIES),
    ), GOVERNED, python="the engine gives the save of a registry back in a vault with an access policy"),
)
