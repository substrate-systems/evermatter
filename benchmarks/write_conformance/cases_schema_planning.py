"""The cases of the Planning values and of the statuses of a page. `cases` adds them to its own.

Each registry has an overlay of its own, which the vault of the fixture lacks, and a case may find what an earlier one left,
so it reads the hash first. After a save an item or a page uses what it changed. The names of a row's attributes, and the
parents of a kind, are in no alphabetical order, since the caller's order stays.
"""

from __future__ import annotations

from typing import Any

from .cases import (
    _AGREED,
    GOVERNED,
    READ,
    Case,
    Edit,
    Step,
    _edit,
    _page,
    _plan,
    _plans,
    _read,
    _recall,
    _search,
)
from .cases_schema import _LADEN, Told, _kept, _look, _restore, _save, _saved, _upsert

_VALUES, _STATUSES = "planning-values", "statuses"
_ANOTHER = "another_writer"  # `histories.ANOTHER`: that module needs the cases, so this one cannot import it
_NONE = "20260310T090021250000Z-00000000"


def _now(step: int) -> Told:
    """The hash that the look of ``step`` found."""
    return lambda replies: replies[step]["content_hash"]


def _hand(*edits: Edit) -> Step:
    """What another writer commits between two calls."""
    return Step(_ANOTHER, {}, READ, meanwhile=edits)


def _preview(subject: str, proposal: dict[str, Any]) -> Step:
    return _look("preview", subject, proposal=proposal)


def _with(key: str, label: str | None = None, **attributes: Any) -> dict[str, Any]:
    return _upsert(key, {**({"label": label} if label else {}), "attributes": attributes})


def _refused(subject: str, code: str, proposal: dict[str, Any], after: Told) -> Step:
    return _save(subject, proposal, after, expect=code)


def _ref(step: int) -> Any:
    """The item that this earlier step saved, as the parent of another one."""
    return lambda replies: "evermatter://plan/{collection_id}/{plan_id}".format(**replies[step])


def _all(subject: str) -> Step:
    return _look("inspect", subject, limit=200)


_BED = {"label": "Herb bed", "description": "a bed: \"thyme\", 1_000 seeds\nof the garden",
        "attributes": {"parents": ["work-item", "initiative", "outcome"]}}
_VALUES_FILE, _STATUSES_FILE = "_Schema/planning-values.yaml", "_Schema/statuses.yaml"


def _class(key: str, label: str, name: str, *aliases: str) -> dict[str, Any]:
    return _upsert(key, {"label": label, "aliases": list(aliases), "attributes": {"class": name}})


_RESTING, _GONE, _LATE = "Resting trowel guide", "Rusty trowel guide", "Later trowel guide"
_PAGES = (
    _page(_RESTING, 0x391, front="status: Resting shelf\n", text="A trowel rests on the shelf."),
    _page(_GONE, 0x392, front="status: 'Off'\n", text="A trowel rusts in the rain."),
    _page(_LATE, 0x393, front="status: resting\n", text="A trowel waits for the spring."),
)

#: What the engine writes of one entry, and what a person makes of it: a comment, line ends of another system, another order.
_WRITTEN = """schema_version: 1
entries:
  status.on-hold:
    status: active
    label: On hold
    attributes:
      class: open
      awaits: true
"""
_BY_HAND = """# The values of our own.
entries:
  # What waits.
  "status.on-hold":
    attributes: {awaits: yes, class: 'open'}
    label: "On hold"   # for a while
    description: >-
      it waits
      for a tool
  horizon.no: {}
schema_version: 1""".replace("\n", "\r\n")
_STATUS_WRITTEN = """entries:
  shelved:
    attributes:
      class: retired
    label: Shelved book
    status: active
schema_version: 1
"""
_STATUS_BY_HAND = """# The statuses of our own.
schema_version: 1
entries:
  shelved:
    status: active
    label: 'Shelved book'   # on the shelf
    aliases: [on the shelf, 'yes']
    attributes: {class: retired}""".replace("\n", "\r\n")


CASES: tuple[Case, ...] = (
    # A person edits the overlay before a save that is stale by it. These two come first, since they know the bytes that the
    # first save leaves in a vault without an overlay.
    Case("schema_memory/values_by_hand", (
        _all(_VALUES),
        _save(_VALUES, _upsert("status.on-hold", {"label": "On hold", "attributes": {"class": "open", "awaits": True}}), _now(0)),
        _hand(Edit(_VALUES_FILE, _WRITTEN, _BY_HAND)),
        _refused(_VALUES, "STALE_REGISTRY", _upsert("horizon.spring", {}), _saved(1)),
        _all(_VALUES),
        _save(_VALUES, _upsert("horizon.spring", {"label": "Spring"}), _now(4),
              meanwhile=(Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | glue\n\nAn invented entry.\n\n"),)),  # 5
        _all(_VALUES), _plan("Prune the roses", kind="outcome", status="on-hold", commitment="committed", horizon="no"),
        _save(_VALUES, _upsert("status.on-hold", {"label": "Waits"}), _saved(5)),                                  # 8
        # The very bytes that the person wrote come back.
        _restore(_VALUES, _kept(5), _saved(8)),                                                                    # 9
        _all(_VALUES), _plans(),
    )),
    Case("schema_memory/statuses_by_hand", (
        _hand(_page("Oak shelf guide", 0x396, front="status: on the shelf\n", text="A shelf of oak.")),
        _all(_STATUSES),
        _save(_STATUSES, _upsert("shelved", {"label": "Shelved book", "attributes": {"class": "retired"}}), _now(1)),
        _hand(Edit(_STATUSES_FILE, _STATUS_WRITTEN, _STATUS_BY_HAND)),
        _refused(_STATUSES, "STALE_REGISTRY", _class("lent", "Lent book", "pending"), _saved(2)),
        _all(_STATUSES), _recall("What does the Oak shelf guide say?"),
        _save(_STATUSES, _class("lent", "Lent book", "pending"), _now(5),
              meanwhile=(Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | glue\n\nAn invented entry.\n\n"),)),  # 7
        _recall("What does the Oak shelf guide say?"), _all(_STATUSES),
        _restore(_STATUSES, _kept(7), _saved(7)),                                                                  # 10
        _all(_STATUSES), _recall("What does the Oak shelf guide say?"),
    )),
    Case("schema_memory/values_new", (
        _all(_VALUES),
        _preview(_VALUES, _upsert("kind.herb-bed", _BED)),
        _save(_VALUES, _upsert("kind.herb-bed", _BED), _now(0)),                                                   # 2
        _all(_VALUES), _plan("Rake the garden", kind="outcome", **_AGREED),                                        # 4
        _plan("Sow the thyme", kind="herb-bed", parent=_ref(4), **_AGREED), _plans(),
        _save(_VALUES, _upsert("status.on-hold", {"label": "On hold", "attributes": {"class": "open", "awaits": True}}),
              _saved(2)),                                                                                          # 7
        _plan("Mend the rake", kind="outcome", status="on-hold", commitment="committed", horizon="quarter"),
        _recall("What am I waiting for?"), _plans(),
        _save(_VALUES, _with("status.composted", "Composted", **{"class": "dropped"}), _saved(7)),                 # 11
        _save(_VALUES, _with("commitment.pencilled", agreed=False), _saved(11)),                                   # 12
        _save(_VALUES, _upsert("horizon.off", {}), _saved(12)),                                                    # 13
        _save(_VALUES, _upsert("priority.some-day", {"label": "1e3"}), _saved(13)),                                # 14
        _save(_VALUES, _upsert("health.drying", {"description": "no"}), _saved(14)),                               # 15
        _plan("Turn the compost", kind="outcome", status="composted",
              commitment="pencilled", horizon="off", priority="some-day", health="drying"),
        _plans(), _all(_VALUES), _look("history", _VALUES),
        # Back to a vault without values of its own, whose items stay as they are, and forward again.
        _restore(_VALUES, _kept(2), _saved(15)),                                                                   # 20
        _all(_VALUES), _plans(), _recall("What am I waiting for?"),
        _plan("Mend the fork", kind="outcome", status="on-hold", commitment="committed", horizon="quarter",
              expect="INVALID_PLAN"),
        _restore(_VALUES, _kept(20), _saved(20)),                                                                  # 25
        _all(_VALUES), _plans(),
        _plan("Mend the spade", kind="outcome", status="on-hold", commitment="committed", horizon="quarter"),
    )),
    Case("schema_memory/values_changed", (
        _all(_VALUES),
        _save(_VALUES, _with("status.lent-out", "Lent out", **{"class": "open", "awaits": False}), _now(0)),       # 1
        _save(_VALUES, _upsert("status.lent-out", {"label": "Lent to a neighbour"}), _saved(1)),                   # 2
        _save(_VALUES, _with("status.lent-out", awaits=True), _saved(2)),                                          # 3
        _plan("Fetch the ladder", kind="outcome", status="lent-out", commitment="committed", horizon="quarter"),
        _recall("What am I waiting for?"),
        _save(_VALUES, {**_with("status.given-away", **{"class": "dropped"}), "deprecate": {"status.lent-out": "waiting"}},
              _saved(3), expect="INVALID_REPLACEMENT"),
        _save(_VALUES, {**_with("status.with-friends", **{"class": "open"}), "deprecate": {"status.lent-out": "status.with-friends"}},
              _saved(3)),                                                                                          # 7
        _refused(_VALUES, "INVALID_REPLACEMENT", {"deprecate": {"status.with-friends": "horizon.week"}}, _saved(7)),
        _save(_VALUES, {"deprecate": {"status.with-friends": None}}, _saved(7), expect="INVALID_REPLACEMENT"),
        _all(_VALUES), _plans(),
        _save(_VALUES, _upsert("status.lent-out", {"description": "a tool that a neighbour has, " * 6}), _saved(7)),  # 12
        _restore(_VALUES, _kept(12), _saved(12)),                                                                  # 13
        _restore(_VALUES, _kept(2), _saved(13)),                                                                   # 14
        _all(_VALUES), _plans(),
        _save(_VALUES, {"deprecate": {"status.lent-out": None}}, _saved(14)),                                      # 17
        _all(_VALUES),
    )),
    Case("schema_memory/values_many_versions", (
        _all(_VALUES),
        *(_save(_VALUES, _upsert("health.wilting", {"description": f"The state of day {day}."}),
                _now(0) if day == 0 else _saved(day)) for day in range(_LADEN + 2)),
        _look("history", _VALUES), _all(_VALUES),
        _restore(_VALUES, _kept(1), _saved(_LADEN + 2), expect="UNKNOWN_REGISTRY_VERSION"),
        _restore(_VALUES, _kept(_LADEN), _saved(_LADEN + 2)),
    )),
    # What Python alone saves or words. The saves that no code stands beside are made.
    Case("schema_memory/values_refused", (
        _all(_VALUES),
        *(_refused(_VALUES, code, proposal, _now(0)) for code, proposal in (
            ("INVALID_PLANNING_CLASS", _with("status.oiled", **{"class": "shiny"})),
            ("INVALID_PLANNING_CLASS", _upsert("status.oiled", {})),
            ("INVALID_PLANNING_CLASS", _with("horizon.spring", **{"class": "open"})),
            ("INVALID_PLANNING_PARENTS", _with("kind.trellis", parents=["pergola"])),
            ("INVALID_PLANNING_PARENTS", _upsert("kind.trellis", {})),
            ("INVALID_PLANNING_AWAITS", _with("horizon.spring", awaits=True)),
            ("INVALID_PLANNING_AGREED", _with("commitment.chalked", agreed="yes")),
            ("PACK_ENTRY_FIXED", _upsert("status.active", {"label": "Going"})),
            ("INVALID_REGISTRY_KEY", _upsert("spring", {})),
            ("INVALID_REGISTRY_KEY", _upsert("horizon.Spring", {})),
            ("INVALID_REGISTRY_DELTA", _upsert("horizon.spring", {"aliases": ["bloom"]})))),
        _refused(_VALUES, "STALE_REGISTRY", _upsert("horizon.spring", {}), lambda _replies: "0" * 64),
        _save(_VALUES, _with("status.sanded", "Sanded", **{"class": "open"}), _now(0), why="See [[Harbor tide log]]."),  # 13
        _refused(_VALUES, "IMMUTABLE_REGISTRY_MEANING", _with("status.sanded", **{"class": "done"}), _saved(13)),
        _save(_VALUES, _with("status.sanded", "Sanded", **{"class": "open"}), _saved(13)),                         # 15, the same bytes
        _save(_VALUES, {"upsert": {"horizon.spring": {}, "horizon.autumn": {}}}, _saved(15)),                      # 16
        _save(_VALUES, {"remove": ["horizon.spring"]}, _saved(16)),                                                # 17
        _restore(_VALUES, lambda _replies: _NONE, _saved(17), expect="UNKNOWN_REGISTRY_VERSION"),
        _all(_VALUES),
    ), python="Python refuses such a save, or the engine leaves its judgment to Python"),
    # Pages carry the labels before the registry has them, so each save moves a page to another lifecycle class.
    Case("schema_memory/statuses_new", (
        _hand(*_PAGES),
        _all(_STATUSES), _recall(f"What does the {_RESTING} say?"), _recall(f"What does the {_GONE} say?"),        # 1 to 3
        _preview(_STATUSES, _class("resting", "Resting shelf", "retired", "on the shelf", "no")),
        _save(_STATUSES, _class("resting", "Resting shelf", "retired", "on the shelf", "no"), _now(1)),            # 5
        _recall(f"What does the {_RESTING} say?"), _recall(f"What does the {_LATE} say?"), _read(_RESTING),
        _search("trowel rests on the shelf"), _all(_STATUSES),
        _save(_STATUSES, _class("off", "Off", "abandoned"), _saved(5)),                                            # 11
        _recall(f"What does the {_GONE} say?"), _read(_GONE), _search("trowel rusts"),
        _save(_STATUSES, _class("in-review", "In review", "pending"), _saved(11)),                                 # 15
        _save(_STATUSES, _class("outgrown", "Outgrown", "superseded"), _saved(15)),                                # 16
        _save(_STATUSES, _class("in-bloom", "In bloom", "live"), _saved(16)),                                      # 17
        _edit(_LATE, "replace_text", old_text="A trowel waits", new_text="An old trowel waits"),
        _recall(f"What does the {_LATE} say?"), _all(_STATUSES), _look("history", _STATUSES),
        # Without the statuses the labels are nobody's again.
        _restore(_STATUSES, _kept(5), _saved(17)),                                                                 # 22
        _recall(f"What does the {_RESTING} say?"), _recall(f"What does the {_GONE} say?"), _read(_RESTING), _all(_STATUSES),
        _restore(_STATUSES, _kept(22), _saved(22)),                                                                # 27
        _recall(f"What does the {_RESTING} say?"), _recall(f"What does the {_GONE} say?"), _all(_STATUSES),
    )),
    Case("schema_memory/statuses_changed", (
        _hand(_page("Birch plane guide", 0x395, front="status: Oiled\n", text="A plane of birch.")),
        _all(_STATUSES),
        _save(_STATUSES, _class("oiled", "Oiled", "live"), _now(1)),                                               # 2
        _save(_STATUSES, _upsert("oiled", {"label": "Freshly oiled", "description": "a tool with oil on it, " * 6}), _saved(2)),
        _recall("What does the Birch plane guide say?"),
        _save(_STATUSES, {"alias": {"oiled": ["greased", "on", "greased"]}}, _saved(3)),                        # 5
        _preview(_STATUSES, _class("oilde", "Oilde", "live", "freshly oile")),
        _save(_STATUSES, {**_class("worn-out", "Worn out", "retired"), "deprecate": {"oiled": "worn-out"}}, _saved(5)),  # 7
        _recall("What does the Birch plane guide say?"), _read("Birch plane guide"), _all(_STATUSES),
        _refused(_STATUSES, "MISSING_REPLACEMENT", {"deprecate": {"worn-out": None}}, _saved(7)),
        _restore(_STATUSES, _kept(7), _saved(7)),                                                                  # 12
        _recall("What does the Birch plane guide say?"),
        _restore(_STATUSES, _kept(3), _saved(12)),                                                                 # 14
        _all(_STATUSES),
        _save(_STATUSES, {"deprecate": {"oiled": "archived"}}, _saved(14)),                                        # 16
        _recall("What does the Birch plane guide say?"), _all(_STATUSES),
    )),
    Case("schema_memory/statuses_many_versions", (
        _all(_STATUSES),
        *(_save(_STATUSES, _class("waxed", f"Waxed {day}", "live"), _now(0) if day == 0 else _saved(day))
          for day in range(_LADEN + 2)),
        _look("history", _STATUSES), _all(_STATUSES),
        _restore(_STATUSES, _kept(1), _saved(_LADEN + 2), expect="UNKNOWN_REGISTRY_VERSION"),
        _restore(_STATUSES, _kept(_LADEN), _saved(_LADEN + 2)),
    )),
    Case("schema_memory/statuses_refused", (
        _all(_STATUSES),
        *(_refused(_STATUSES, code, proposal, _now(0)) for code, proposal in (
            ("STATUS_LABEL_COLLISION", _class("painted", "Archived", "live")),
            ("STATUS_LABEL_COLLISION", _class("painted", "Painted", "live", "DRAFT")),
            ("INVALID_REGISTRY_KEY", _class("painted", "Painted", "live", "2 coats")),
            ("INVALID_STATUS_CLASS", _class("painted", "Painted", "shiny")),
            ("INVALID_STATUS_CLASS", _upsert("painted", {"label": "Painted"})),
            ("INVALID_REPLACEMENT", _upsert("painted", {"replaced_by": "active", "attributes": {"class": "live"}})),
            ("PACK_ENTRY_FIXED", _upsert("active", {"label": "Going"})),
            ("INVALID_REGISTRY_KEY", _class("Painted", "Painted", "live")),
            ("INVALID_REGISTRY_DELTA", _upsert("painted", {"guidance": "Ask.", "attributes": {"class": "live"}})),
            ("MISSING_REPLACEMENT", _upsert("painted", {"status": "deprecated", "attributes": {"class": "live"}})))),
        _refused(_STATUSES, "STALE_REGISTRY", _class("painted", "Painted", "live"), lambda _replies: "0" * 64),
        _save(_STATUSES, _class("painted", "Painted", "live", "coated"), _now(0), why="See [[Harbor tide log]]."),  # 12
        _refused(_STATUSES, "STATUS_LABEL_COLLISION", _class("coated", "Coated twice", "live"), _saved(12)),
        _refused(_STATUSES, "IMMUTABLE_REGISTRY_MEANING", _class("painted", "Painted", "retired"), _saved(12)),
        _save(_STATUSES, {"upsert": {"primed": {"attributes": {"class": "live"}}, "bare": {"attributes": {"class": "live"}}}},
              _saved(12)),                                                                                         # 15
        _save(_STATUSES, {"remove": ["bare"]}, _saved(15)),                                                        # 16
        _restore(_STATUSES, lambda _replies: _NONE, _saved(16), expect="UNKNOWN_REGISTRY_VERSION"),
        _all(_STATUSES),
    ), python="Python refuses such a save, or the engine leaves its judgment to Python"),
    Case("schema_memory/values_governed", (
        _all(_VALUES), _save(_VALUES, _upsert("horizon.spring", {}), _now(0)),
        _all(_STATUSES), _save(_STATUSES, _class("resting", "Resting shelf", "retired"), _now(2)), _all(_STATUSES),
    ), GOVERNED, python="the engine gives the save of a registry back in a vault with an access policy"),
)
