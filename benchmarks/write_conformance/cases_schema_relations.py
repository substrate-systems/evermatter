"""The cases of the relations that a vault adds to the shipped ones. `cases` adds them to its own.

Each case may find an overlay of an earlier one, so it reads the hash first. Pages that use a relation stand there before
the relation does, and the graph around them is read before and after each save: a relation decides how a stored edge is
read, and no save of a page follows that would write the edge again. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import GOVERNED, READ, TIDE, Case, Edit, Step, _create, _read, _search
from .cases_schema import Told, _kept, _look, _restore, _saved, _upsert
from .cases_schema import _inspect as _shown_registry
from .cases_schema import _save as _save_of

_RELATIONS = "relations"
_OVERLAY = "_Schema/relation-registry.yaml"  # below the managed folder


def _now(step: int) -> Told:
    """The hash that the look of ``step`` found."""
    return lambda replies: replies[step]["content_hash"]


_FIRST = _now(0)


def _inspect() -> Step:
    return _shown_registry(_RELATIONS)


def _preview(proposal: dict[str, Any]) -> Step:
    return _look("preview", _RELATIONS, proposal=proposal)


def _save(proposal: dict[str, Any], after: Told, expect: str = READ, **more: Any) -> Step:
    return _save_of(_RELATIONS, proposal, after, expect, **more)


def _back(version: Told, after: Told, expect: str = READ) -> Step:
    return _restore(_RELATIONS, version, after, expect)


def _added(key: str, parent: str, description: str, *aliases: str, direction: str | None = "directed", **attributes: Any) -> dict[str, Any]:
    said = {} if direction is None else {"direction": direction}
    return _upsert(key, {"parent": parent, "description": description, "aliases": list(aliases), "attributes": {**said, **attributes}})


def _related(title: str, *relations: str, to: str = TIDE) -> Step:
    """A page whose edges have these labels, whatever the registry knows of them now."""
    edges = "\n".join(f"- {relation} [[{to}]]" for relation in relations)
    return _create(title, f"An invented thing of the shed.\n\n## Observations\n\n- [finding] The {title} hangs dry #shed\n\n"
                          f"## Relations\n\n{edges}")


def _graph(step: int) -> tuple[Step, Step]:
    """The edges of the page that this earlier step saved, and the graph two steps around it."""
    def given(operation: str, depth: int) -> Step:
        return Step("inspect_memory", lambda replies: {
            "operation": f"connections.{operation}", "arguments": {"path": replies[step]["path"], "depth": depth}}, READ)

    return given("context", 1), given("graph_context", 2)


def _resolved(name: str) -> Step:
    return Step("inspect_memory", {"operation": "connections.resolve_relation", "arguments": {"requested_relation": name}}, READ)


_HONES = _added("shed.hones", "used_for", "Makes the edge sharp of", "sharpens", "whets")
_BESIDE = _added("shed.hangs_beside", "relates_to", "Hangs on the same rail as", "hangs near", direction="symmetric")
_FED = _added("garden.fed_by", "relates_to", "Gets its water from", "watered by")
_FEEDS = _added("garden.feeds", "relates_to", "Gives water to", "waters", inverse="garden.fed_by")
_LIFTS = _added("garden.props_up", "supports", "Holds the stem of", "stakes", behaviours=["lifts", "associative"],
                origins=["semantic_relation", "markdown_relation"], presentation_role="support")

#: What the engine writes of a relation, and what a person makes of it: a comment, line ends of another system, another order.
_BINDS = _added("books.binds", "part_of", "Holds the leaves of", "sews")
_WRITTEN = """  books.binds:
    parent: part_of
    description: Holds the leaves of
    direction: directed
    aliases:
    - sews
    status: active
"""
_BY_HAND = """  # What a binder does.
  books.binds:
    status: active
    aliases: [sews, 'on']   # as the shed says it
    direction: "directed"
    description: >-
      Holds the leaves
      of
    parent: part_of
""".replace("\n", "\r\n")

_LADEN = 20  # `registry_history.HISTORY_KEEP`

CASES: tuple[Case, ...] = (
    Case("schema_memory/relations_new", (
        _inspect(),
        _related("Ash whetstone", "shed.hones", "sharpens", "shed.hangs_beside"), *_graph(1), _resolved("shed.hones"),
        _preview(_HONES),
        _save(_HONES, _FIRST),                                                                                      # 6
        *_graph(1), _resolved("shed.hones"), _resolved("whets"), _read("Ash whetstone"),
        _save(_BESIDE, _saved(6)),                                                                                  # 12
        *_graph(1), _resolved("hangs near"), _inspect(),
        _related("Yew strop", "whets", "hangs_near", to="Ash whetstone"), *_graph(17),
        _look("history", _RELATIONS), _search("ash whetstone"),
        # Back to a vault without the relations, whose pages keep their edges, and forward again.
        _back(_kept(6), _saved(12)),                                                                                # 22
        *_graph(1), *_graph(17), _resolved("shed.hones"), _inspect(),
        _save(_added("shed.hones", "supports", "Makes sharp", "whets"), _saved(22)),                                # 29
        *_graph(1), *_graph(17),
        _back(_kept(22), _saved(29)),                                                                               # 34
        *_graph(1), *_graph(17), _inspect(),
    )),
    Case("schema_memory/relations_changed", (
        _inspect(),
        _related("Moss trough", "garden.feeds", "waters", "stakes"), *_graph(1),
        _save(_FED, _FIRST),                                                                                        # 4
        _save(_FEEDS, _saved(4)),                                                                                   # 5
        *_graph(1),
        _save(_LIFTS, _saved(5)),                                                                                   # 8
        *_graph(1), _inspect(),
        _save({"alias": {"garden.feeds": ["soaks", "Soaks", "drips on"]}}, _saved(8)),                              # 12
        _related("Clay jug", "soaks", "drips_on", to="Moss trough"), *_graph(13),
        _save(_upsert("garden.feeds", {"label": "Soaks"}), _saved(12)),                                             # 16
        _save({"deprecate": {"garden.props_up": "supports"}}, _saved(16)),                                          # 17
        *_graph(1), _resolved("stakes"),
        _save({"deprecate": {"garden.feeds": None}}, _saved(17), expect="MISSING_REPLACEMENT"),
        _save({"deprecate": {"garden.feeds": "garden.fed_by"}}, _saved(17)),                                        # 22
        *_graph(1), *_graph(13), _inspect(), _look("history", _RELATIONS),
        _back(_kept(22), _saved(22)),                                                                               # 29
        *_graph(1), *_graph(13), _inspect(),
    )),
    # A person edits the overlay before a save that is stale already. The next save then meets a comment and other line ends.
    Case("schema_memory/relations_by_hand", (
        _inspect(),
        _related("Oak awl", "books.binds", "sews"),
        _save(_BINDS, _FIRST),                                                                                      # 2
        *_graph(1),
        _save(_added("books.gilds", "supports", "Puts gold on"), lambda _replies: "0" * 64, expect="STALE_REGISTRY",
              meanwhile=(Edit(_OVERLAY, _WRITTEN, _BY_HAND),)),
        _inspect(), *_graph(1),
        _save({"alias": {"books.binds": ["stitches"]}}, _now(6)),                                                   # 9
        *_graph(1), _inspect(),
        _save(_added("books.gilds", "supports", "Puts gold on"), _saved(9)),                                        # 13
        _back(_kept(13), _saved(13)),                                                                               # 14
        _inspect(), *_graph(1),
    )),
    Case("schema_memory/relations_many_versions", (
        _inspect(),
        *(_save(_added("shed.turns", "used_for", "Turns the wood of") if day == 0 else {"alias": {"shed.turns": [f"spins {day}"]}},
                _FIRST if day == 0 else _saved(day)) for day in range(_LADEN + 2)),
        _look("history", _RELATIONS), _inspect(),
        _back(_kept(1), _saved(_LADEN + 2), expect="UNKNOWN_REGISTRY_VERSION"),
    )),
    # What Python alone saves or words.
    Case("schema_memory/relations_refused", (
        _inspect(),
        _save(_added("tools.planes", "used_for", "Makes the face flat of", "smooths"), _FIRST),                     # 1
        *(_save(proposal, _saved(1), expect=code) for proposal, code in (
            (_added("tools.uses", "used_for", "Takes in hand", "uses"), READ),
            (_added("tools.smooths", "used_for", "Makes smooth", "smooths"), READ),
            (_added("tools.saws", "used_for", "Cuts", inverse="tools.no_such"), READ),
            (_added("tools.saws", "tools.planes", "Cuts"), READ),
            ({"alias": {"uses": ["wields"]}}, "INVALID_REGISTRY_KEY"),
            (_added("saws", "used_for", "Cuts"), "INVALID_REGISTRY_KEY"),
            (_upsert("tools.planes", {"description": "Makes round"}), "IMMUTABLE_REGISTRY_MEANING"),
            (_upsert("tools.planes", {"attributes": {"direction": "symmetric"}}), "IMMUTABLE_REGISTRY_MEANING"))),
        _save(_added("tools.saws", "used_for", "Cuts"), lambda _replies: "0" * 64, expect="STALE_REGISTRY"),        # 10
        _save(_added("tools.saws", "used_for", "Cuts"), _saved(1), why="See [[Harbor tide log]]."),                 # 11
        _save(_added("tools.saws", "used_for", "Cuts"), _saved(11)),                                                # 12, the same bytes
        _save(_added("tools.lies_on", "relates_to", "Lies on", direction=None), _saved(12)),                        # 13, with a notice
        _save(_added("tools.stands_on", "relates_to", "Stands on",
                     endpoints={"subject": ["entity:*"], "object": ["entity:*"]}), _saved(13)),                     # 14
        _save({"alias": {"tools.stands_on": ["stood on"]}}, _saved(14)),                                            # 15
        _save(_added("tools.files", "used_for", "Files down", scope={"projects": ["Shed"], "page_types": ["insight"]}), _saved(15)),
        _save({"upsert": {"tools.bores": {"parent": "used_for", "description": "Bores"},
                          "tools.awls": {"parent": "used_for", "description": "Pricks"}}}, _saved(16)),             # 17
        _save({"remove": ["tools.bores"]}, _saved(17)),                                                             # 18
        _back(lambda _replies: "20260310T090021250000Z-00000000", _saved(18), expect="UNKNOWN_REGISTRY_VERSION"),
        _inspect(),
    )),
    Case("schema_memory/relations_governed", (
        _inspect(), _save(_HONES, _FIRST), _inspect(),
    ), GOVERNED, python="the engine gives the save of a registry back in a vault with an access policy"),
)
