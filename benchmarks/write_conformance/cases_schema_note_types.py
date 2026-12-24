"""The cases of the types that a vault adds to the shipped types of notes. `cases` adds them to its own.

Each case may find an overlay of an earlier one, so it reads the hash first. After a save a note of the new type is made
and read, since the type decides its folder and what its header holds. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import GOVERNED, READ, SAVED, Case, Edit, Step, _create, _read, _recall, _search
from .cases_schema import _LADEN, Told, _kept, _look, _restore, _saved, _upsert
from .cases_schema import _inspect as _shown_registry
from .cases_schema import _save as _save_of

_TYPES = "note-types"
_OVERLAY = "_Schema/note-types.yaml"  # below the managed folder
#: What a new note gets of a type that takes none, or that is not there.
_NO_TYPE = "INVALID_NOTE"


def _now(step: int) -> Told:
    """The hash that the look of ``step`` found."""
    return lambda replies: replies[step]["content_hash"]


def _inspect() -> Step:
    return _shown_registry(_TYPES)


def _preview(proposal: dict[str, Any]) -> Step:
    return _look("preview", _TYPES, proposal=proposal)


def _save(proposal: dict[str, Any], after: Told, expect: str = READ, **more: Any) -> Step:
    return _save_of(_TYPES, proposal, after, expect, **more)


def _back(version: Told, after: Told, expect: str = READ) -> Step:
    return _restore(_TYPES, version, after, expect)


def _added(key: str, label: str, folder: str, *, parent: str | None = None, description: str = "An invented kind of page.",
           **attributes: Any) -> dict[str, Any]:
    """A type with an area of its own. Below a parent it says its folder alone, and takes the rest from there."""
    row = {"label": label, "description": description,
           "attributes": {**({} if parent else {"role": "compiled"}), "folder": folder, **attributes}}
    return _upsert(key, row if parent is None else {**row, "parent": parent})


def _note(title: str, type: str, expect: str = SAVED, **more: Any) -> Step:
    text = f"Seen from the shed.\n\n## Observations\n- [finding] The {title.lower()} held #harbor"
    return _create(title, text, expect, type=type, **more)


_TOOL = _added("tool-sheet", "Tool sheet", "Tool sheets", sources="optional", time_bounded=False,
               description="A sheet about one tool: its \"edge\" and its 'grip', # and what a hand found out. " * 2)
_LEAF = _added("leaf-study", "2026-03-06", "Notes/Leaf studies", parent="insight", description="on")

#: What the engine writes of a type, and what a person makes of it: a comment, line ends of another system, another order.
_VINE = _added("vine-sheet", "Vine sheet", "Vines", description="A sheet about a vine.")
_WRITTEN = """  vine-sheet:
    attributes:
      folder: Vines
      role: compiled
    description: A sheet about a vine.
    label: Vine sheet
    status: active
"""
_BY_HAND = """  # What climbs in the garden.
  vine-sheet:
    status: active
    label: "Vine sheet"   # one of them
    description: >-
      A sheet
      about a vine.
    attributes: {role: compiled, folder: Notes/Vines}
""".replace("\n", "\r\n")

CASES: tuple[Case, ...] = (
    Case("schema_memory/notes_new", (
        _inspect(), _preview(_TOOL),
        _save(_TOOL, _now(0)),                                                                                      # 2
        _note("Ash mallet", "tool-sheet"), _read("Ash mallet"), _recall("What do we know of the Ash mallet?"),
        _preview(_LEAF),
        _save(_LEAF, _saved(2)),                                                                                    # 7
        _note("Heron fern", "leaf-study", project="harbor"), _read("Heron fern"), _note("Yew chisel", "tool-sheet"),
        _inspect(), _look("history", _TYPES), _search("ash mallet"),
        # Back to the vault without the two, whose pages stay, and forward again.
        _back(_kept(2), _saved(7)),                                                                                 # 14
        _inspect(), _read("Ash mallet"), _note("Elm rasp", "tool-sheet", _NO_TYPE), _search("ash mallet"),
        _back(_kept(14), _saved(14)),                                                                               # 19
        _note("Elm rasp", "tool-sheet"), _note("Moss frond", "leaf-study"), _inspect(),
        _back(_kept(7), _saved(19)),                                                                                # 23, before the second
        _inspect(), _note("Oak plane", "tool-sheet"), _recall("What do we know of the Oak plane?"),
    )),
    Case("schema_memory/notes_changed", (
        _inspect(),
        _save(_added("route-sheet", "Route sheet", "Routes", sources="required", time_bounded=True), _now(0)),      # 1
        _note("Dune path", "route-sheet"), _read("Dune path"),
        _save(_upsert("route-sheet", {"label": "Sheet of a route"}), _saved(1)),                                    # 4
        _save(_upsert("route-sheet", {"description": "The way to a place, 1e3 steps long."}), _saved(4)),           # 5
        _save(_upsert("route-sheet", {"guidance": "Say where it begins. " * 8}), _saved(5)),                        # 6
        _save(_upsert("route-sheet", {"attributes": {"sources": "optional"}}), _saved(6)),                          # 7
        _note("Quay path", "route-sheet"), _inspect(),
        _save({**_added("trail-sheet", "Trail sheet", "Trails", parent="failure"), "deprecate": {"route-sheet": "trail-sheet"}},
              _saved(7)),                                                                                           # 10
        _note("Reed path", "route-sheet", _NO_TYPE), _read("Quay path"),
        _note("Reed path", "trail-sheet", fields={"severity": "minor"}), _read("Reed path"),
        _save({"deprecate": {"trail-sheet": None}}, _saved(10), expect="INVALID_REPLACEMENT"),                      # 15
        _look("history", _TYPES), _inspect(),
        _back(_kept(10), _saved(10)),                                                                               # 18
        _note("Moor path", "route-sheet"), _inspect(),
        _save({"deprecate": {"route-sheet": None}}, _saved(18)),                                                    # 21
        _note("Fen path", "route-sheet", _NO_TYPE), _search("moor path"), _inspect(),
    )),
    # A role that is not `compiled` has no area of its own, and a type may have no role.
    Case("schema_memory/notes_roles", (
        _inspect(),
        _save(_upsert("map-print", {"label": "Map print", "attributes": {"folder": "Map prints", "role": "source"}}), _now(0)),
        _save(_upsert("quay-word", {"guidance": "A word of the quay."}), _saved(1)),                                # 2
        _save(_added("barge-study", "Barge study", "Barges", parent="research-note"), _saved(2)),                   # 3
        _note("Barge hull", "barge-study", project="harbor"), _read("Barge hull"),
        _note("Quay stone", "quay-word", _NO_TYPE), _note("Pier map", "map-print", _NO_TYPE),
        _save(_added("lock-trial", "Lock trial", "Lock trials", parent="experiment"), _saved(3)),                   # 8
        _note("Lock gate", "lock-trial", fields={"started": "2026-02-03", "duration": "nine days", "domain": "equipment"}),
        _read("Lock gate"), _inspect(),
    )),
    # A person edits the overlay before a save that is stale already. The next save then meets comments and other line ends.
    Case("schema_memory/notes_by_hand", (
        _inspect(),
        _save(_VINE, _now(0)),                                                                                      # 1
        _note("Bay ivy", "vine-sheet"),
        # The engine gives this save back for its hash, whoever wrote in between.
        _save(_added("hedge-sheet", "Hedge sheet", "Hedges", parent="vine-sheet"), lambda _replies: "0" * 64,
              expect="STALE_REGISTRY", meanwhile=(Edit(_OVERLAY, _WRITTEN, _BY_HAND),)),
        _inspect(), _read("Bay ivy"),
        _save(_added("hedge-sheet", "Hedge sheet", "Hedges", parent="vine-sheet"), _now(4)),                        # 6
        _note("Bay box", "hedge-sheet"), _note("Bay hop", "vine-sheet"), _read("Bay box"),
        _back(_kept(6), _saved(6)),                                                                                 # 10, as the hand left it
        _inspect(), _note("Bay pea", "vine-sheet"),
        _save(_upsert("vine-sheet", {"guidance": "Say what it climbs."}), _saved(10)),                              # 13
        _inspect(), _look("history", _TYPES),
    )),
    # Names that a type nearly has. Another writer's entry in the log comes between.
    Case("schema_memory/notes_alike", (
        _inspect(),
        _preview(_added("insigt", "Pattern", "Failure sheets")),
        _save(_added("insigt", "Pattern", "Failure sheets"), _now(0),
              meanwhile=(Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | glue\n\nAn invented entry.\n\n"),)),  # 2
        _note("Glue pot", "insigt"), _inspect(),
        _save(_added("resin-sheet", "Resin sheet", "Resins"), _saved(2)),                                           # 5
        _note("Resin pot", "resin-sheet"), _inspect(),
    )),
    Case("schema_memory/notes_many_versions", (
        _inspect(),
        *(_save(_added("lathe-sheet", "Lathe sheet", "Lathes") if day == 0
                else _upsert("lathe-sheet", {"description": f"The state of day {day}."}),
                _now(0) if day == 0 else _saved(day)) for day in range(_LADEN + 2)),
        _look("history", _TYPES), _inspect(), _note("Yew lathe", "lathe-sheet"),
        _back(_kept(1), _saved(_LADEN + 2), expect="UNKNOWN_REGISTRY_VERSION"),
        _back(_kept(_LADEN), _saved(_LADEN + 2)),
        _inspect(),
    )),
    # What Python alone saves or words. An area that a type of another role has is taken in one layout alone.
    Case("schema_memory/notes_refused", (
        _inspect(),
        *(_save(proposal, _now(0), expect=code) for proposal, code in (                                             # 1
            (_added("sieve-sheet", "Sieve", "insights"), "NOTE_TYPE_FOLDER_TAKEN"),
            (_added("sieve-sheet", "Sieve", "Sieves/Small"), "INVALID_NOTE_TYPE_FOLDER"),
            (_added("sieve-sheet", "Sieve", "Evidence"), "NOTE_TYPE_FOLDER_RESERVED"),
            (_added("sieve-sheet", "Sieve", "Sieves", role="collection"), "INVALID_NOTE_TYPE_ROLE"),
            (_added("sieve-sheet", "Sieve", "Sieves", sources="often"), "INVALID_NOTE_TYPE_ATTRIBUTE"),
            (_upsert("insight", {"label": "Thought"}), "PACK_ENTRY_FIXED"),
            (_upsert("Sieve sheet", {}), "INVALID_REGISTRY_KEY"),
            (_upsert("sieve-sheet", {"colour": "red"}), "INVALID_REGISTRY_DELTA"))),
        _save(_added("sieve-sheet", "Sieve", "Sieves", parent="no-such-sheet"), _now(0), expect="INVALID_NOTE_TYPE_FOLDER"),  # 9
        _save(_added("sieve-sheet", "Sieve", "Sieves"), lambda _replies: "0" * 64, expect="STALE_REGISTRY"),
        _save(_added("sieve-sheet", "Sieve", "Sieves"), _now(0), why="See [[Harbor tide log]]."),                   # 11
        _save(_added("sieve-sheet", "Sieve", "Sieves"), _saved(11)),                                                # 12, the same bytes
        _save({"upsert": {"trowel-sheet": {"label": "Trowel"}, "spade-sheet": {"label": "Spade"}}}, _saved(12)),    # 13
        _save({"remove": ["spade-sheet"]}, _saved(13)),                                                             # 14
        _save(_added("riddle-sheet", "Riddle", "Riddles", parent="sieve-sheet"), _saved(14), why="See [[Harbor tide log]]."),  # 15
        _save(_added("mesh-sheet", "Mesh", "Meshes", parent="riddle-sheet"), _saved(15), expect="INVALID_NOTE_TYPE_FOLDER"),
        _save(_upsert("sieve-sheet", {"attributes": {"folder": "Strainers"}}), _saved(15), expect="IMMUTABLE_REGISTRY_MEANING"),
        _save(_upsert("sieve-sheet", {"attributes": {"time_bounded": True}}), _saved(15), expect="IMMUTABLE_REGISTRY_MEANING"),
        _back(lambda _replies: "20260310T090021250000Z-00000000", _saved(15), expect="UNKNOWN_REGISTRY_VERSION"),
        _inspect(),
    ), python="Python refuses such a save, or the engine leaves its judgment to Python"),
    Case("schema_memory/notes_governed", (
        _inspect(), _save(_TOOL, _now(0)), _inspect(),
    ), GOVERNED, python="the engine gives the save of a registry back in a vault with an access policy"),
)
