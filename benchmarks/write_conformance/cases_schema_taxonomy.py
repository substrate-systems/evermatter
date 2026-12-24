"""The cases of the source kinds and the domains, which live in one overlay. `cases` adds them to its own.

After a save, a capture uses what it changed. The names of a row's attributes are in no alphabetical order, since a
preview keeps the caller's order.
"""

from __future__ import annotations

from typing import Any

from .cases import GOVERNED, READ, SAVED, Case, Edit, Step
from .cases_schema import _LADEN, Told, _inspect, _kept, _look, _restore, _save, _saved, _upsert

_KINDS, _DOMAINS = "source-kinds", "domains"
_OVERLAY = "_Schema/source-taxonomy.yaml"
_ANOTHER = "another_writer"  # `histories.ANOTHER`: that module needs the cases, so this one cannot import it

_KNOTS = {"label": "Knot list", "description": "a list of knots: \"bends\", no text\nof the rope",
          "aliases": ["knot lists", "Knotenliste ö", "on"]}
_SHOP = {"label": "Web shop", "attributes": {"sensitivity": ["dock-notes"], "requires_url": True, "path_label": "Shops"}}
_BEDS = {"label": "Herb beds", "aliases": ["beds of herbs"], "description": "1_000"}


def _seen(step: int) -> Told:
    """The hash that this earlier inspection told."""
    return lambda replies: replies[step]["content_hash"]


def _capture(title: str, kind: str, domain: str | None = None, *, expect: str = SAVED, **more: Any) -> Step:
    return Step("save_source", {"title": title, "content": f"An invented text about {title.lower()}.\n", "source_kind": kind,
                                **({"domain": domain} if domain else {}), **more}, expect)


def _hand(*edits: Edit) -> Step:
    """What another writer commits between two calls."""
    return Step(_ANOTHER, {}, READ, meanwhile=edits)


#: The vault of the fixture has an overlay without entries, and a case before this one may have left some.
_BARE = _hand(Edit(_OVERLAY))


def _refused(subject: str, code: str, proposal: dict[str, Any], after: Told) -> Step:
    return _save(subject, proposal, after, expect=code)


CASES: tuple[Case, ...] = (
    Case("schema_memory/kinds", (
        _BARE,
        _look("preview", _KINDS, proposal=_upsert("knot-list", _KNOTS)),
        _save(_KINDS, _upsert("knot-list", _KNOTS)),                                                               # 2
        _inspect(_KINDS), _capture("Knots of the pier", "knot-list"),
        _save(_KINDS, _upsert("web-shop", _SHOP), _saved(2)),                                                      # 5
        _capture("Rope from a shop", "web-shop", expect="INVALID_SOURCE"),
        _capture("Rope from a shop", "web-shop", url="https://ropes.example/coil"),
        _save(_KINDS, _upsert("knot-list", {"description": "a list of knots that a rigger wrote, " * 5}), _saved(5)),  # 8
        _save(_KINDS, _upsert("book", {"description": "A bound book."}), _saved(8)),                                # 9
        _capture("A book of plants", "book"),
        _save(_KINDS, {"alias": {"knot-list": ["bend list", "Größe 2 bends", "bend list"]}}, _saved(9)),              # 11
        _inspect(_KINDS), _capture("Bends of the pier", "bend list"),
        _save(_KINDS, {"upsert": {"bend-chart": {"label": "Bend chart"}}, "deprecate": {"knot-list": "bend-chart"}},
              _saved(11)),                                                                                         # 14
        _capture("Hitches of the pier", "knot-list"),
        _save(_KINDS, {"deprecate": {"web-shop": None}}, _saved(14)),                                              # 16
        _inspect(_KINDS), _look("history", _KINDS),
        _restore(_KINDS, _kept(16), _saved(16)),                                                                   # 19
        _inspect(_KINDS),
        _restore(_KINDS, _kept(5), _saved(19)),                                                                    # 21
        _inspect(_KINDS), _capture("Splices of the pier", "knot-list"),
        _restore(_KINDS, _kept(21), _saved(21)),                                                                   # 24
        _inspect(_KINDS),
    )),
    Case("schema_memory/topics", (
        _BARE,
        _save(_DOMAINS, _upsert("quay-gardens", {"label": "Quay gardens"})),                                       # 1
        _capture("Soil of the quay", "article", "quay-gardens", url="https://quay.example/soil"),
        _save(_DOMAINS, _upsert("herb-beds", {**_BEDS, "parent": "quay-gardens"}), _saved(1)),                     # 3
        _save(_DOMAINS, _upsert("dune-mint", {"label": "Dune mint", "parent": "herb-beds"}), _saved(3)),           # 4
        _inspect(_DOMAINS), _capture("Mint of the dune", "letter", "dune-mint"),
        _save(_DOMAINS, _upsert("travel", {"description": "Ways to a place."}), _saved(4)),                        # 7
        _save(_DOMAINS, {"alias": {"herb-beds": ["plots of herbs"]}}, _saved(7)),                                  # 8
        _capture("Thyme of the plot", "letter", "plots of herbs"),
        _save(_DOMAINS, {"deprecate": {"dune-mint": "herb-beds"}}, _saved(8)),                                     # 10
        _inspect(_DOMAINS), _capture("More mint of the dune", "letter", "dune-mint"),
        _restore(_DOMAINS, _kept(10), _saved(10)),                                                                 # 13
        _restore(_DOMAINS, _kept(3), _saved(13)),                                                                  # 14
        _inspect(_DOMAINS), _capture("Reeds of the quay", "letter", "quay-gardens"),
    )),
    # Each save keeps the section of the other registry, and a restore through one of them brings back both.
    Case("schema_memory/both_sections", (
        _BARE,
        _save(_KINDS, _upsert("knot-list", _KNOTS)),                                                               # 1
        _save(_DOMAINS, _upsert("quay-gardens", {"label": "Quay gardens"}), _saved(1)),                            # 2
        _save(_KINDS, _upsert("web-shop", _SHOP), _saved(2)),                                                      # 3
        _save(_DOMAINS, _upsert("herb-beds", {**_BEDS, "parent": "quay-gardens"}), _saved(3)),                     # 4
        _inspect(_KINDS), _inspect(_DOMAINS), _capture("Knots of the garden", "knot-list", "herb-beds"),
        _restore(_KINDS, _kept(4), _saved(4)),                                                                     # 8
        _inspect(_DOMAINS),
        _restore(_DOMAINS, _kept(2), _saved(8)),                                                                   # 10
        _inspect(_KINDS), _inspect(_DOMAINS), _capture("Splices of the garden", "knot-list"),
        _restore(_KINDS, _kept(10), _saved(10)),                                                                   # 14
        _inspect(_KINDS), _inspect(_DOMAINS),
    )),
    # Another writer makes one row a text alone, with a comment.
    Case("schema_memory/written_by_hand", (
        _BARE,
        _save(_KINDS, _upsert("knot-list", _KNOTS)),                                                               # 1
        _hand(Edit(_OVERLAY, "domains: {}\n", "domains:\n  quay-gardens: Gardens of the quay  # by hand\n")),
        _inspect(_DOMAINS),
        _save(_KINDS, _upsert("tide-table", {"label": "Tide table"}), _seen(3),
              meanwhile=(Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | ice\n\nAn invented entry.\n\n"),)),  # 4
        _save(_DOMAINS, _upsert("quay-gardens", {"description": "Beds beside the quay."}), _saved(4)),             # 5
        _capture("Tides of the quay", "tide-table", "quay-gardens"),
        _inspect(_KINDS), _inspect(_DOMAINS),
        _restore(_KINDS, _kept(4), _saved(5)),                                                                     # 9
        _inspect(_DOMAINS),
    )),
    # Python answers each of these proposals with what is wrong in it, and saves nothing.
    Case("schema_memory/clashing", (
        _inspect(_KINDS),
        _save(_KINDS, _upsert("books", {"label": "Shelf"}), _seen(0)),
        _save(_KINDS, _upsert("volumes", {"aliases": ["book"]}), _seen(0)),
        _save(_KINDS, _upsert("volumes", {"attributes": {"path_label": "bOOKS"}}), _seen(0)),
        _save(_DOMAINS, _upsert("journeys", {"aliases": ["travel"]}), _seen(0)),
        _save(_DOMAINS, _upsert("journeys", {"attributes": {"path_label": "tRAVEL"}}), _seen(0)),
        _save(_DOMAINS, _upsert("journeys", {"parent": "no-such-place"}), _seen(0)),
        _inspect(_KINDS),
    ), python="Python answers each of these saves with its findings"),
    # A save keeps the value that the owner gave to a domain. One that would move it, and a restore too, is Python's.
    Case("schema_memory/owner_value", (
        _BARE,
        _save(_DOMAINS, _upsert("quay-gardens", {"label": "Quay gardens"})),                                       # 1
        _save(_KINDS, _upsert("knot-list", _KNOTS), _saved(1)),                                                    # 2
        _hand(Edit(_OVERLAY, "    label: Quay gardens\n    status: active\n",
                   "    label: Quay gardens\n    status: active\n    proactive_capture: 'off'\n")),
        _inspect(_DOMAINS),
        _save(_DOMAINS, _upsert("quay-gardens", {"description": "Beds beside the quay."}), _seen(4)),              # 5
        _save(_KINDS, _upsert("web-shop", _SHOP), _saved(5)),                                                      # 6
        _refused(_DOMAINS, "OWNER_SETTING_ONLY", _upsert("quay-gardens", {"attributes": {"proactive_capture": "silent"}}),
                 _saved(6)),
        _save(_DOMAINS, {"deprecate": {"quay-gardens": None}}, _saved(6)),                                         # 8
        _inspect(_DOMAINS),
        _restore(_DOMAINS, _kept(8), _saved(8)),                                                                   # 10
        _restore(_KINDS, _kept(6), _saved(10)),                                                                    # 11
        _restore(_KINDS, _kept(2), _saved(11)),                                                                    # 12
        _inspect(_DOMAINS),
    )),
    Case("schema_memory/many_kinds", (
        _inspect(_KINDS),
        *(_save(_KINDS, _upsert("knot-list", {**_KNOTS, "description": f"The state of day {day}."}),
                _seen(0) if day == 0 else _saved(day)) for day in range(_LADEN + 2)),
        _look("history", _KINDS), _inspect(_KINDS),
        _restore(_KINDS, _kept(1), _saved(_LADEN + 2), expect="UNKNOWN_REGISTRY_VERSION"),
        _restore(_KINDS, _kept(_LADEN), _saved(_LADEN + 2)),
    )),
    # What Python alone saves or words.
    Case("schema_memory/kinds_refused", (
        _BARE,
        _inspect(_KINDS),
        _refused(_KINDS, "STALE_REGISTRY", _upsert("knot-list", _KNOTS), lambda _replies: "0" * 64),
        _refused(_KINDS, "INVALID_REGISTRY_KEY", _upsert("Knot List", {}), _seen(1)),
        _refused(_KINDS, "INVALID_REGISTRY_DELTA", _upsert("knot-list", {"colour": "red"}), _seen(1)),
        _save(_KINDS, _upsert("knot-list", {"attributes": {"requires_url": "yes"}}), _seen(1)),                   # 5
        _refused(_KINDS, "PACK_ENTRY_FIXED", {"remove": ["book"]}, _saved(5)),
        _save(_KINDS, {"upsert": {"knot-list": {}, "bend-chart": {}}}, _saved(5)),                                  # 7
        _save(_KINDS, _upsert("rope-list", {"label": "Rope list"}), _saved(7), why="See [[Harbor tide log]]."),    # 8
        _restore(_KINDS, lambda _replies: "20260310T090021250000Z-00000000", _saved(8), expect="UNKNOWN_REGISTRY_VERSION"),
        _save(_KINDS, _upsert("rope-list", {"label": "Rope list"}), _saved(8)),                                    # 10, now with its folder
        _save(_KINDS, _upsert("rope-list", {"label": "Rope list"}), _saved(10)),                                   # 11, the same bytes
        _save(_KINDS, {"remove": ["rope-list"]}, _saved(10)),                                                      # 12
        _inspect(_KINDS),
    )),
    # A page beside the overlay, by which Python judged the save, changes between the plan and the commit.
    Case("schema_memory/meanwhile_schema", (
        _BARE,
        _save(_KINDS, _upsert("knot-list", _KNOTS)),                                                               # 1
        _save(_KINDS, _upsert("bend-chart", {}), _saved(1),
              meanwhile=(Edit("_Schema/context-roles.yaml", "# Context roles", "# The context roles"),)),          # 2
        _inspect(_KINDS),
    )),
    Case("schema_memory/taxonomy_governed", (
        _BARE,
        _save(_DOMAINS, _upsert("quay-gardens", {"label": "Quay gardens"})), _inspect(_DOMAINS),
    ), GOVERNED, python="the engine gives the save of a registry back in a vault with an access policy"),
)
