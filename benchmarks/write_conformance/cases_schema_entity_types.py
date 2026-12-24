"""The cases of the types that a vault adds to the shipped types of Entities. `cases` adds them to its own.

Each case may find an overlay of an earlier one, so it reads the hash first. After a save an Entity of the new type is made
and asked for by its name, since the type decides its folder and what its name means. Everything here is invented.
"""

from __future__ import annotations

from typing import Any

from .cases import GOVERNED, READ, Case, Edit, Replies, Step, _read, _recall, _search
from .cases_entity_links import entity
from .cases_schema import Told, _kept, _look, _restore, _saved, _upsert
from .cases_schema import _inspect as _shown_registry
from .cases_schema import _save as _save_of

_TYPES = "entity-types"
_OVERLAY = "_Schema/entity-types.yaml"  # below the managed folder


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


def _row(label: str, folder: str, *aliases: str, guidance: str = "An invented thing of the workshop.", parent: str | None = None,
         **attributes: Any) -> dict[str, Any]:
    row = {"label": label, "guidance": guidance, "aliases": list(aliases), "attributes": {"folder": folder, **attributes}}
    return row if parent is None else {**row, "parent": parent}


def _added(key: str, label: str, folder: str, *aliases: str, **more: Any) -> dict[str, Any]:
    return _upsert(key, _row(label, folder, *aliases, **more))


_MALLET, _ALMANAC, _FERN, _GLADE = "Ash mallet", "Moss almanac", "Bracken fern", "Heron glade"
_TOOL = _added("tool", "Tool", "Tools", "implement", "2026-03-06", guidance="on")
_BOOK = _added("almanac", "Almanac", "Almanacs", "yearbook", parent="concept", cue_nouns=["almanac", "yearbook", "no"],
               optional_frontmatter=["language", "domain"], frontmatter_values={"language": ["Welsh", "1_000"]},
               claim_sections=["Verdict", "Summary"], self_identity=True,
               guidance="A book that comes out each year: its tables, \"tides\" and 'moons', # and what a keeper wrote in it. " * 2)

#: What the engine writes of a plant, and what a person makes of it: a comment, line ends of another system, another order.
_PLANT = _added("plant", "Plant", "Plants", "herb", guidance="A plant of the garden.")
_WRITTEN = """  plant:
    folder: Plants
    label: Plant
    aliases:
    - herb
    capture_guidance: A plant of the garden.
    status: active
"""
_BY_HAND = """  # What grows in the garden.
  plant:
    status: active
    label: "Plant"   # one of them
    aliases: [herb, 'on']
    optional_frontmatter: [domain]
    capture_guidance: >-
      A plant
      of the garden.
    folder: Plants
facets:
  plant:
    bed: {cardinality: multi}""".replace("\n", "\r\n")

_LADEN = 20  # `registry_history.HISTORY_KEEP`


def _hash_or_none(replies: Replies) -> str:
    return replies[0]["content_hash"]


CASES: tuple[Case, ...] = (
    Case("schema_memory/types_new", (
        _inspect(), _preview(_TOOL),
        _save(_TOOL, _hash_or_none),                                                                                # 2
        _recall(f"Where is the {_MALLET}?"), entity("implement", _MALLET), _recall(f"Where is the {_MALLET}?"),
        _preview(_BOOK),
        _save(_BOOK, _saved(2)),                                                                                    # 7
        entity("almanac", _ALMANAC), _recall(f"What does the {_ALMANAC} say?"), _read(_ALMANAC), _read(_MALLET),
        _inspect(), _look("history", _TYPES), _search("moss almanac"),
        # Back to a vault without the types, whose folders and pages stay, and forward again.
        _back(_kept(2), _saved(7)),                                                                                 # 15
        _recall(f"Where is the {_MALLET}?"), _read(_MALLET), _inspect(),
        _save(_added("tool", "Hand tool", "Tools", "implement"), _saved(15)),                                       # 19
        _recall(f"Where is the {_MALLET}?"), _read(_MALLET), _search("ash mallet"),
        _back(_kept(15), _saved(19)),                                                                               # 23
        _recall(f"What does the {_ALMANAC} say?"), _recall(f"Where is the {_MALLET}?"), _inspect(),
    )),
    Case("schema_memory/types_changed", (
        _inspect(),
        _save(_added("glade", "Glade", "Glades", "clearing"), _hash_or_none),                                       # 1
        entity("clearing", _GLADE), _recall(f"Who walks in the {_GLADE}?"),
        _save(_upsert("glade", {"label": "Forest glade"}), _saved(1)),                                              # 4
        _recall(f"Who walks in the {_GLADE}?"),
        _save(_upsert("glade", {"guidance": "A place without trees, 1e3 steps wide."}), _saved(4)),                 # 6
        _save({"alias": {"glade": ["lawn", "off", "lawn"]}}, _saved(6)),                                            # 7
        _save(_upsert("glade", {"attributes": {"self_identity": True}}), _saved(7)),                                # 8
        _recall(f"Who walks in the {_GLADE}?"),
        _save(_upsert("glade", {"attributes": {"self_identity": False}}), _saved(8)),                               # 10
        _save(_upsert("glade", {"attributes": {"cue_nouns": ["glade", "lawn"], "claim_sections": ["Verdict"]}}), _saved(10)),
        _save({**_added("meadow", "Meadow", "Meadows"), "deprecate": {"glade": "meadow"}}, _saved(11)),             # 12
        _recall(f"Who walks in the {_GLADE}?"), _read(_GLADE), entity("meadow", "Curlew meadow"),
        _recall("Who walks in the Curlew meadow?"),
        _save({"deprecate": {"meadow": None}}, _saved(12), expect="INVALID_REPLACEMENT"),
        _inspect(), _look("history", _TYPES),
        _back(_kept(12), _saved(12)),                                                                               # 20
        _recall(f"Who walks in the {_GLADE}?"), _inspect(),
        _save({"deprecate": {"glade": None}}, _saved(20)),                                                          # 23
        _recall(f"Who walks in the {_GLADE}?"), _inspect(),
    )),
    # A person edits the overlay before a save that is stale already. The next save then meets comments, facets and other line ends.
    Case("schema_memory/types_by_hand", (
        _inspect(),
        _save(_PLANT, _hash_or_none),                                                                               # 1
        entity("herb", _FERN),
        # The engine gives this save back for its hash, whoever wrote in between.
        _save(_added("shrub", "Shrub", "Shrubs", parent="plant"), lambda _replies: "0" * 64, expect="STALE_REGISTRY",
              meanwhile=(Edit(_OVERLAY, _WRITTEN, _BY_HAND),)),
        _inspect(), _recall(f"Where does the {_FERN} grow?"),
        _save(_added("shrub", "Shrub", "Shrubs", parent="plant"), _now(4)),                                         # 6
        entity("shrub", "Dune gorse"), _recall("Where does the Dune gorse grow?"), _read(_FERN),
        _save(_upsert("plant", {"label": "Garden plant"}), _saved(6)),                                              # 10
        _recall(f"Where does the {_FERN} grow?"),
        _back(_kept(6), _saved(10)),                                                                                # 12
        _inspect(), _recall("Where does the Dune gorse grow?"),
    )),
    # Names that a type nearly has are taken. Another writer's page and entry in the log come between.
    Case("schema_memory/types_alike", (
        _inspect(),
        _preview(_added("libary", "Libary", "Libaries", "packagee")),
        _save(_added("bookcase", "Bookcase", "Bookcases", "bookcase shelf"), _hash_or_none),                        # 2
        _preview(_added("bookcase-two", "Bookcases", "Bookcase twos")),
        _save(_added("bookcade", "Bookcade", "Bookcades"), _saved(2),
              meanwhile=(Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | glue\n\nAn invented entry.\n\n"),)),  # 4
        entity("bookcase", "Oak bookcase"), entity("bookcade", "Elm bookcade"),
        _recall("What stands in the Oak bookcase?"), _recall("What stands in the Elm bookcade?"), _inspect(),
    )),
    Case("schema_memory/types_many_versions", (
        _inspect(),
        *(_save(_added("lathe", "Lathe", "Lathes") if day == 0 else _upsert("lathe", {"guidance": f"The state of day {day}."}),
                _hash_or_none if day == 0 else _saved(day)) for day in range(_LADEN + 2)),
        _look("history", _TYPES), _inspect(),
        entity("lathe", "Yew lathe"), _recall("Who turns the Yew lathe?"),
        _back(_kept(1), _saved(_LADEN + 2), expect="UNKNOWN_REGISTRY_VERSION"),
    )),
    # What Python alone saves or words.
    Case("schema_memory/types_refused", (
        _inspect(),
        *(_save(proposal, _hash_or_none) for proposal in (
            _added("sieve", "Library", "Sieves"), _added("sieve", "Sieve", "People"), _added("sieve", "Sieve", "Sieves", "adr"),
            _added("adrs", "Sieve", "Sieves"), _added("sieve", "Sieve", "a/b"), _added("sieve", "Sieve", "NUL"),
            _added("sieve", "Sieve", "Sieves", parent="no-such"), _added("sieve", "Sieve", "Sieves", guidance=""),
            _added("sieve", "Sieve", "Sieves", optional_frontmatter=["colour"]))),
        _save(_added("person", "Human being", "People"), _hash_or_none, expect="PACK_ENTRY_FIXED"),
        _save(_added("Sieve", "Sieve", "Sieves"), _hash_or_none, expect="INVALID_REGISTRY_KEY"),
        _save(_added("sieve", "Sieve", "Sieves"), lambda _replies: "0" * 64, expect="STALE_REGISTRY"),
        _save(_added("sieve", "Sieve", "Sieves"), _hash_or_none, why="See [[Harbor tide log]]."),                   # 13
        _save(_added("sieve", "Sieve", "Sieves"), _saved(13)),                                                      # 14, the same bytes
        _save({"upsert": {"trowel": _row("Trowel", "Trowels"), "spade": _row("Spade", "Spades")}}, _saved(14)),     # 15
        _save({"remove": ["spade"]}, _saved(15)),                                                                   # 16
        _save(_added("chisel", "Chisel", "Chisels", optional_frontmatter=["repo", "domain"],
                     frontmatter_values={"repo": ["shed"], "domain": ["oak"]}), _saved(16)),                        # 17
        _save(_upsert("sieve", {"attributes": {"folder": "Riddles"}}), _saved(17), expect="IMMUTABLE_REGISTRY_MEANING"),
        _back(lambda _replies: "20260310T090021250000Z-00000000", _saved(17), expect="UNKNOWN_REGISTRY_VERSION"),
        entity("chisel", "Boxwood chisel"), _recall("Who holds the Boxwood chisel?"), _inspect(),
    ), python="Python refuses such a save, or the engine leaves its judgment to Python"),
    Case("schema_memory/types_governed", (
        _inspect(), _save(_TOOL, _hash_or_none), _inspect(),
    ), GOVERNED, python="the engine gives the save of a registry back in a vault with an access policy"),
)
