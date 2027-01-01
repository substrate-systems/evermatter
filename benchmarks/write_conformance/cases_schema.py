"""The cases of the registries whose shipped entries are fixed. `cases` adds them to its own.

Each registry starts without an overlay. The names of a row's attributes are in no alphabetical order, since a preview
keeps the caller's order.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from .cases import GOVERNED, READ, Case, Edit, Replies, Step, _recall

_WHY = "An invented harbor word."
_FORMS, _UNITS, _NAMES, _PROVIDERS = (
    "document-forms", "measurement-units", "capture-date-name-formats", "sync-providers")

#: How a step finds the hash that its save expects, or the version that it restores.
Told = Callable[[Replies], str]


def _leaf(replies: Replies, step: int) -> dict[str, Any]:
    return replies[step]["diagnostics"]["leaf_result"]["saved"]


def _saved(step: int) -> Told:
    return lambda replies: _leaf(replies, step)["content_hash"]


def _kept(step: int) -> Told:
    """The version that the save of ``step`` replaced."""
    return lambda replies: _leaf(replies, step)["history"]["version"]


def _none(_replies: Replies) -> str:
    return "none"


def _door(operation: str, subject: str, given: Callable[[Replies], dict[str, Any]], expect: str = READ,
          meanwhile: Sequence[Edit] = ()) -> Step:
    # `SAVED` asks for a row or a page as the proof, and the reply of a registry names neither. A refusal still fails
    # the run, and the rows are compared as those of any step.
    return Step("manage_memory", lambda replies: {
        "operation": f"schema.{operation}", "detail": "full", "arguments": {"subject": subject, "why": _WHY, **given(replies)},
    }, expect, meanwhile=meanwhile)


def _save(subject: str, proposal: dict[str, Any], after: Told = _none, expect: str = READ,
          meanwhile: Sequence[Edit] = (), **more: Any) -> Step:
    return _door("save", subject, lambda replies: {"proposal": proposal, "expected_hash": after(replies), **more},
                 expect, meanwhile)


def _restore(subject: str, version: Told, after: Told, expect: str = READ, **more: Any) -> Step:
    return _door("restore", subject, lambda replies: {
        "version": version(replies), "expected_hash": after(replies), **more}, expect)


def _look(operation: str, subject: str, **given: Any) -> Step:
    return Step("inspect_memory", {"operation": f"schema.{operation}", "arguments": {"subject": subject, **given}}, READ)


def _inspect(subject: str) -> Step:
    return _look("inspect", subject)


_FORM = {"label": "Pilot chart", "description": "a chart that a pilot drew: \"depths\", no text\nof the work",
         "aliases": ["pilot charts", "Lotsenkarte ö", "on"]}
_CASK = {"label": "Herring cask", "aliases": ["herring casks"],
         "attributes": {"symbol": "hcask", "quantity": "volume", "offset": "0", "factor": "3/25"}}
_BUOY = {"label": "Buoy camera", "description": "The buoy camera names a picture after its shutter time.", "attributes": {
    "pattern": r"BUOY_(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})_(?P<hour>\d{2})(?P<minute>\d{2})(?P<second>\d{2})",
    "maker": "Buoy camera", "basis": "utc", "denotes": "capture"}}
_PIER = {"label": "Pier sync", "attributes": {"value": ".pier-sync/ID", "evidence": "root-entry"}}


def _upsert(key: str, row: dict[str, Any]) -> dict[str, Any]:
    return {"upsert": {key: row}}


_LADEN = 20  # `registry_history.HISTORY_KEEP`

CASES: tuple[Case, ...] = (
    Case("schema_memory/forms", (
        _inspect(_FORMS),
        _look("preview", _FORMS, proposal=_upsert("pilot-chart", _FORM)),
        _save(_FORMS, _upsert("pilot-chart", _FORM)),                                                              # 2
        _inspect(_FORMS), _recall("What does the pilot chart say?"),
        _save(_FORMS, _upsert("mooring-plan", {"label": "no", "description": "1_000"}), _saved(2)),                # 5
        _save(_FORMS, _upsert("pilot-chart", {"description": "a chart that a pilot drew by hand, " * 5}), _saved(5)),
        _save(_FORMS, {"alias": {"mooring-plan": ["mooring plans", "2026-03-06", "mooring plans"]}}, _saved(6)),   # 7
        _save(_FORMS, {"upsert": {"berth-plan": {"label": "Berth plan"}}, "deprecate": {"mooring-plan": "berth-plan"}},
              _saved(7)),                                                                                          # 8
        _save(_FORMS, {"remove": ["berth-plan"], "alias": {"pilot-chart": ["pilot map"]}}, _saved(8),
              expect="INVALID_REPLACEMENT"),
        _save(_FORMS, {"remove": ["pilot-chart", "mooring-plan"]}, _saved(8)),                                      # 10
        _inspect(_FORMS), _look("history", _FORMS),
        _restore(_FORMS, _kept(10), _saved(10)),                                                                   # 13
        _restore(_FORMS, _kept(2), _saved(13)),                                                                    # 14
        _inspect(_FORMS), _recall("What does the pilot chart say?"),
        _restore(_FORMS, _kept(13), _saved(14)),
        _inspect(_FORMS),
    )),
    Case("schema_memory/providers", (
        _look("preview", _PROVIDERS, proposal=_upsert("pier-sync", _PIER)),
        _save(_PROVIDERS, _upsert("pier-sync", _PIER)),                                                            # 1
        _save(_PROVIDERS, _upsert("quay-sync", {"label": "Quay sync", "attributes": {
            "value": "quay: # 'x'", "evidence": "root-file"}}), _saved(1)),                                        # 2
        _save(_PROVIDERS, _upsert("pier-sync", {"description": "Keeps the pier's folder alike."}), _saved(2)),     # 3
        _save(_PROVIDERS, {"alias": {"pier-sync": ["pier"]}}, _saved(3), expect="INVALID_REGISTRY_DELTA"),
        _save(_PROVIDERS, {"deprecate": {"quay-sync": None}}, _saved(3)),                                          # 5
        _inspect(_PROVIDERS), _recall("Which folder does the pier keep?"),
        _restore(_PROVIDERS, _kept(5), _saved(5)),                                                                 # 8
        _restore(_PROVIDERS, _kept(1), _saved(8)),                                                                 # 9
        # A version as a person pastes it.
        _restore(_PROVIDERS, lambda replies: f" {_kept(5)(replies)} ", _saved(9)),                                 # 10
        _inspect(_PROVIDERS),
    )),
    # Only Python judges a new unit or a new pattern. The engine then saves what leaves its meaning as it was.
    Case("schema_memory/units", (
        _save(_UNITS, _upsert("herring-cask", _CASK)),                                                             # 0
        _save(_UNITS, _upsert("sprat-cask", {"attributes": {
            "symbol": "scask", "quantity": "volume", "factor": "1/25", "offset": "0", "spellings": ["sc"]}}), _saved(0)),
        _save(_UNITS, _upsert("herring-cask", {"description": "The cask of the invented pier."}), _saved(1)),      # 2
        _save(_UNITS, {"alias": {"herring-cask": ["cask of herring"]}}, _saved(2)),                                # 3
        _save(_UNITS, {"deprecate": {"sprat-cask": None}}, _saved(3)),                                             # 4
        _inspect(_UNITS), _recall("How much herring is in a cask?"),
        _restore(_UNITS, _kept(4), _saved(4)),                                                                     # 7
        _restore(_UNITS, _kept(0), _saved(7)),                                                                     # 8
        # The two casks come back into a registry that has no unit of its own.
        _restore(_UNITS, _kept(4), _saved(8)),                                                                     # 9
        _inspect(_UNITS),
    )),
    Case("schema_memory/names", (
        _save(_NAMES, _upsert("buoy-camera", _BUOY)),                                                              # 0
        _save(_NAMES, _upsert("pier-camera", {**_BUOY, "label": "Pier camera", "attributes": {
            **_BUOY["attributes"], "pattern": _BUOY["attributes"]["pattern"].replace("BUOY", "PIER")}}), _saved(0)),
        _save(_NAMES, _upsert("buoy-camera", {"label": "Camera on the buoy"}), _saved(1)),                         # 2
        _save(_NAMES, _upsert("buoy-camera", {"description": "Another line."}), _saved(2)),                        # 3
        _save(_NAMES, {"remove": ["pier-camera"]}, _saved(3)),                                                     # 4
        _inspect(_NAMES), _recall("When did the buoy camera take a picture?"),
        _restore(_NAMES, _kept(4), _saved(4)),                                                                     # 7
        _restore(_NAMES, _kept(0), _saved(7)),                                                                     # 8
        _inspect(_NAMES),
    )),
    # A word that an entry has already, and one that is two letters away from another.
    Case("schema_memory/alike", (
        _look("preview", _FORMS, proposal=_upsert("excerpted", {"label": "Extract", "aliases": ["exerpt"]})),
        _save(_FORMS, _upsert("excerpted", {"label": "Extract", "aliases": ["exerpt"]}), _none, expect="STALE_REGISTRY"),
        _save(_FORMS, _upsert("abstrakt", {"label": "Abstract"}), lambda replies: replies[0]["expected_hash"]),
        _inspect(_FORMS),
    )),
    Case("schema_memory/many_versions", (
        _look("inspect", _PROVIDERS),
        *(_save(_PROVIDERS, _upsert("pier-sync", {**_PIER, "description": f"The state of day {day}."}),
                (lambda replies: replies[0]["content_hash"]) if day == 0 else _saved(day)) for day in range(_LADEN + 2)),
        _look("history", _PROVIDERS), _inspect(_PROVIDERS),
        _restore(_PROVIDERS, _kept(1), _saved(_LADEN + 2), expect="UNKNOWN_REGISTRY_VERSION"),
    )),
    # What Python alone saves or words.
    Case("schema_memory/refused", (
        _look("inspect", _FORMS),
        _save(_FORMS, _upsert("Pilot Chart", {}), lambda replies: replies[0]["content_hash"], expect="INVALID_REGISTRY_KEY"),
        _save(_FORMS, _upsert("excerpt", {"label": "Part"}), lambda replies: replies[0]["content_hash"], expect="PACK_ENTRY_FIXED"),
        _save(_FORMS, _upsert("net-plan", {"colour": "red"}), lambda replies: replies[0]["content_hash"],
              expect="INVALID_REGISTRY_DELTA"),
        _save(_FORMS, {"upsert": {"sail-plan": {"label": "Sail plan"}, "net-plan": {"label": "Net plan"}}},
              lambda replies: replies[0]["content_hash"]),                                                        # 4
        _save(_FORMS, _upsert("oar-plan", {"label": "Oar plan"}), _saved(4), why="See [[Harbor tide log]]."),     # 5
        _restore(_FORMS, lambda _replies: "20260310T090021250000Z-00000000", _saved(5), expect="UNKNOWN_REGISTRY_VERSION"),
        _save(_FORMS, _upsert("oar-plan", {"label": "Oar plan"}), _saved(5)),                                     # 7, the same bytes
        _save("sensitivity-classes", _upsert("dock-notes", {"label": "Dock notes", "description": "Notes of the dock."})),
        _inspect("sensitivity-classes"),
    ), python="Python refuses such a save, or the engine leaves its judgment to Python"),
    Case("schema_memory/meanwhile_page", (
        _look("inspect", _FORMS),
        _save(_FORMS, _upsert("keel-plan", {"label": "Keel plan"}), lambda replies: replies[0]["content_hash"],
              meanwhile=(Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | ice\n\nAn invented entry.\n\n"),)),
        _inspect(_FORMS),
    )),
    Case("schema_memory/governed", (
        _save(_FORMS, _upsert("pilot-chart", _FORM)), _inspect(_FORMS),
    ), GOVERNED, python="the engine gives the save of a registry back in a vault with an access policy"),
)
