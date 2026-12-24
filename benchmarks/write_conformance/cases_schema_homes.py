"""The cases of the homes, the topic carriers and the domain ties. `cases` adds them to its own.

Each case starts without an overlay of these registries, and so it ends without one. After a save, a page or a recall uses what it changed. The names of a row's
attributes are in no alphabetical order, since a preview keeps the caller's order.
"""

from __future__ import annotations

from typing import Any

from .cases import GOVERNED, SAVED, Case, Edit, Step, _create, _recall
from .cases_schema import _LADEN, _inspect, _kept, _look, _none, _restore, _save, _saved, _upsert
from .cases_schema_taxonomy import _capture, _hand, _refused, _seen

_HOMES, _CARRIERS, _TIES = "homes", "topic-carriers", "vocabulary-topics"
_LOG = Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | ice\n\nAn invented entry.\n\n")


_OVERLAYS = {_HOMES: "_Schema/homes.yaml", _CARRIERS: "_Schema/topic-carriers.yaml", _TIES: "_Schema/vocabulary-topics.yaml"}


def _gone(*subjects: str) -> Step:
    """Another writer removes the overlays that the case made, since the next case finds the same vault.

    Where the homes are among them, a read has to follow. Python's own list of the folders that a selector may name
    is as old as its last read of the homes, and a policy that moves while the engine saves sends that save back."""
    return _hand(*(Edit(_OVERLAYS[subject]) for subject in subjects))


def _row(attributes: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"attributes": attributes, **more}


def _listed(domain: str) -> Step:
    """The ties of one domain."""
    return _look("inspect", _TIES, context={"domain": domain})


def _page(title: str, domain: str | None = None, **more: Any) -> Step:
    """A new page, which goes to the home of its topic or its project."""
    given = {"domain": domain} if domain else {}
    return _create(title, f"An invented text about {title.lower()}.\n\n## Observations\n- [finding] It was seen #harbor",
                   SAVED, **given, **more)


_SHED = _row({"topics": ["travel"], "folder": "Notes/Tool shed"}, label="Tool shed",
             description="the tools of the garden: \"saws\", no text\nof a book")
_LOFT = _row({"projects": ["harbor"], "folder": "Rope loft"}, label="on")
_KNOT = _row({"match": "harbor", "topics": ["travel"], "origin": {"travel": "reviewed"}, "kind": "tag"},
             description="1_000")
_ROPE = _row({"match": "rope-work", "kind": "tag"})
_BENCHES = _row({"match": "Notes/Insights/Benches", "topics": ["media"], "origin": {"media": "reviewed"}, "kind": "folder"})
_FORM = _row({"topics": ["travel"], "registry": "document-forms", "key": "excerpt"}, description="No text of the work: a part")
_BOOK = _row({"topics": ["media", "travel"], "registry": "source-kinds", "key": "book"})

CASES: tuple[Case, ...] = (
    Case("schema_memory/homes", (
        _inspect(_HOMES),
        _look("preview", _HOMES, proposal=_upsert("tool-shed", _SHED)),
        _save(_HOMES, _upsert("tool-shed", _SHED)),                                                                # 2
        _inspect(_HOMES), _page("Saw of the shed", "travel"),
        _save(_HOMES, _upsert("rope-loft", _LOFT), _saved(2)),                                                     # 5
        _page("Rope of the loft", project="harbor", type="research-note"),
        _save(_HOMES, _upsert("tool-shed", _row({"topics": ["travel", "garden-tools"]})), _saved(5)),              # 7
        _save(_HOMES, _upsert("work-bench", _row({"folder": "Work bench", "topics": ["travel"]})), _saved(7),
              expect="HOME_TOPIC_TAKEN"),
        _save(_HOMES, {"deprecate": {"tool-shed": None}}, _saved(7)),                                              # 9
        _save(_HOMES, _upsert("work-bench", _row({"folder": "Work bench", "topics": ["travel"]})), _saved(9)),     # 10
        _inspect(_HOMES), _page("Plane of the bench", "travel"), _recall("What was seen of the plane?"),
        _look("history", _HOMES),
        _restore(_HOMES, _kept(10), _saved(10)),                                                                   # 15
        _inspect(_HOMES),
        _restore(_HOMES, _kept(5), _saved(15)),                                                                    # 17
        _inspect(_HOMES), _page("Chisel of the shed", "travel"),
        _restore(_HOMES, _kept(2), _saved(17)),                                                                    # 20
        _inspect(_HOMES), _page("Rake of nobody", "travel"),
        _gone(_HOMES), _inspect(_HOMES),
    )),
    Case("schema_memory/homes_by_project", (
        _save(_HOMES, _upsert("rope-loft", _LOFT)),                                                                # 0
        _page("Hitch of the loft", project="harbor", type="research-note"),
        _save(_HOMES, _upsert("deep-shelf", _row({"folder": "Notes/Rope loft/Höfe", "topics": ["no"]})), _saved(0)),
        _inspect(_HOMES),
        _gone(_HOMES), _inspect(_HOMES),
    )),
    # What Python alone saves or words.
    Case("schema_memory/homes_refused", (
        _save(_HOMES, _upsert("tool-shed", _SHED)),                                                                # 0
        _refused(_HOMES, "HOME_FOLDER_TAKEN", _upsert("work-bench", _row({"folder": "tOOL shed", "topics": ["a"]})), _saved(0)),
        _refused(_HOMES, "HOME_FOLDER_TAKEN", _upsert("work-bench", _row({"folder": "Insights", "topics": ["a"]})), _saved(0)),
        _refused(_HOMES, "HOME_FOLDER_RESERVED", _upsert("work-bench", _row({"folder": "Notes/Sources", "topics": ["a"]})), _saved(0)),
        _refused(_HOMES, "IMMUTABLE_REGISTRY_MEANING", _upsert("tool-shed", _row({"folder": "Notes/Tool house"})), _saved(0)),
        _refused(_HOMES, "STALE_REGISTRY", _upsert("rope-loft", _LOFT), lambda _replies: "0" * 64),
        _refused(_HOMES, "INVALID_REGISTRY_KEY", _upsert("Rope Loft", _LOFT), _saved(0)),
        _save(_HOMES, _upsert("rope-loft", _LOFT), _saved(0), why="See [[Harbor tide log]]."),                     # 7
        _restore(_HOMES, lambda _replies: "20260310T090021250000Z-00000000", _saved(7), expect="UNKNOWN_REGISTRY_VERSION"),
        _save(_HOMES, {"remove": ["rope-loft"]}, _saved(7)),
        _inspect(_HOMES),
        _gone(_HOMES), _inspect(_HOMES),
    )),
    Case("schema_memory/carriers", (
        _recall("What do we know about travel?"),
        _look("preview", _CARRIERS, proposal=_upsert("harbor-tag", _KNOT)),
        _save(_CARRIERS, _upsert("harbor-tag", _KNOT)),                                                            # 2
        _inspect(_CARRIERS), _recall("What do we know about travel?"),
        _save(_CARRIERS, _upsert("rope-tag", _ROPE), _saved(2)),                                                   # 5
        _save(_CARRIERS, _upsert("harbor-tag", _row({
            "topics": ["travel", "media"], "origin": {"travel": "reviewed", "media": "inferred"}})), _saved(5)),   # 6
        _recall("What do we know about media?"),
        _save(_CARRIERS, _upsert("harbor-tag", _row({
            "topics": ["media"], "rejected": ["travel"], "origin": {"media": "inferred"}})), _saved(6)),           # 8
        _inspect(_CARRIERS), _recall("What do we know about travel?"),
        _save(_CARRIERS, {"deprecate": {"harbor-tag": None}}, _saved(8)),                                          # 11
        _recall("What do we know about media?"), _look("history", _CARRIERS),
        _restore(_CARRIERS, _kept(11), _saved(11)),                                                                # 14
        _restore(_CARRIERS, _kept(5), _saved(14)),                                                                 # 15
        _inspect(_CARRIERS), _recall("What do we know about travel?"),
        _restore(_CARRIERS, _kept(2), _saved(15)),                                                                 # 18
        _inspect(_CARRIERS), _recall("What do we know about travel?"),
        _gone(_CARRIERS),
    )),
    Case("schema_memory/carriers_by_project", (
        _page("Keel of the harbor", project="harbor", type="research-note"),
        _save(_CARRIERS, _upsert("harbor-project", _row({
            "kind": "project", "match": "harbor", "topics": ["travel"], "origin": {"travel": "inferred"}}))),      # 1
        _inspect(_CARRIERS), _recall("What do we know about travel?"),
        _save(_CARRIERS, _upsert("harbor-tag", _KNOT), _saved(1)),                                                 # 4, a tag of that name
        _inspect(_CARRIERS),
        _gone(_CARRIERS),
    )),
    # A home makes the folder in both layouts. Without that home, the folder groups by nothing else.
    Case("schema_memory/carriers_by_folder", (
        _save(_HOMES, _upsert("work-bench", _row({"folder": "Notes/Insights/Benches", "topics": ["travel"]}))),    # 0
        _page("Vice of the bench", "travel"),
        _save(_CARRIERS, _upsert("bench-folder", _BENCHES)),
        _gone(_HOMES), _recall("What do we know about travel?"),
        _look("preview", _CARRIERS, proposal=_upsert("bench-folder", _BENCHES)),
        _save(_CARRIERS, _upsert("bench-folder", _BENCHES)),                                                       # 6
        _inspect(_CARRIERS), _recall("What do we know about media?"),
        _save(_CARRIERS, _upsert("bench-folder", {"description": "All of the benches."}), _saved(6),
              meanwhile=(Edit("Vice of the bench"),)),                                                             # 9, now it is empty
        _inspect(_CARRIERS), _gone(_CARRIERS),
    )),
    Case("schema_memory/carriers_refused", (
        _save(_CARRIERS, _upsert("harbor-tag", _KNOT)),                                                            # 0
        _refused(_CARRIERS, "CARRIER_DUPLICATE", _upsert("other-tag", _KNOT), _saved(0)),
        _refused(_CARRIERS, "INVALID_CARRIER_TAG", _upsert("other-tag", _row({"kind": "tag", "match": "Rope work"})), _saved(0)),
        _refused(_CARRIERS, "IMMUTABLE_REGISTRY_MEANING", _upsert("harbor-tag", _row({"match": "pier"})), _saved(0)),
        _save(_CARRIERS, _upsert("lore-tag", _row({
            "kind": "tag", "match": "lore", "topics": ["knot-lore"], "origin": {"knot-lore": "reviewed"}})), _saved(0)),
        _save(_CARRIERS, _upsert("nobody", _row({"kind": "project", "match": "no-such-plan"})), _saved(0)),
        _save(_CARRIERS, _upsert("notes-folder", _row({"kind": "folder", "match": "Notes/Insights"})), _saved(0)),
        _refused(_CARRIERS, "STALE_REGISTRY", _upsert("rope-tag", _ROPE), lambda _replies: "0" * 64),
        _inspect(_CARRIERS),
        _gone(_CARRIERS),
    )),
    Case("schema_memory/ties", (
        _look("preview", _TIES, proposal=_upsert("form-tie", _FORM)),
        _save(_TIES, _upsert("form-tie", _FORM)),                                                                  # 1
        _inspect(_TIES), _listed("travel"), _listed("media"),
        _save(_TIES, _upsert("book-tie", _BOOK), _saved(1)),                                                       # 5
        _listed("travel"), _listed("media"),
        _save(_TIES, _upsert("form-tie", _row({"topics": ["photography"]})), _saved(5)),                           # 8
        _listed("photography"),
        _save(_TIES, {"deprecate": {"book-tie": None}}, _saved(8)),                                                # 10
        _listed("travel"), _look("history", _TIES),
        _restore(_TIES, _kept(10), _saved(10)),                                                                    # 13
        _listed("travel"),
        _restore(_TIES, _kept(5), _saved(13)),                                                                     # 15
        _inspect(_TIES), _listed("travel"),
        _restore(_TIES, _kept(1), _saved(15)),                                                                     # 18
        _inspect(_TIES), _capture("Oars of the pier", "book"), _recall("What do we know about travel?"),
        _gone(_TIES),
    )),
    Case("schema_memory/ties_refused", (
        _save(_TIES, _upsert("form-tie", _FORM)),                                                                  # 0
        _refused(_TIES, "TIE_DUPLICATE", _upsert("other-tie", _FORM), _saved(0)),
        _refused(_TIES, "IMMUTABLE_REGISTRY_MEANING", _upsert("form-tie", _row({"key": "abstract"})), _saved(0)),
        _save(_TIES, _upsert("lore-tie", _row({**_BOOK["attributes"], "topics": ["knot-lore"]})), _saved(0)),   # 3
        _save(_TIES, _upsert("nobody", _row({**_BOOK["attributes"], "key": "no-such-kind"})), _saved(3)),          # 4
        _refused(_TIES, "INVALID_TIE_REGISTRY", _upsert("own-tie", _row({**_BOOK["attributes"], "registry": _TIES})), _saved(4)),
        _refused(_TIES, "STALE_REGISTRY", _upsert("book-tie", _BOOK), lambda _replies: "0" * 64),
        _inspect(_TIES),
        _gone(_TIES),
    )),
    # Python judges a tie by the entry that it names. That one goes out of service, and a restore meets it so.
    Case("schema_memory/ties_of_the_gone", (
        _inspect("document-forms"),
        _save("document-forms", _upsert("tide-table", {"label": "Tide table"}), _seen(0)),                         # 1
        _save(_TIES, _upsert("tide-tie", _row({**_FORM["attributes"], "key": "tide-table"}))),                     # 2
        _save(_TIES, _upsert("tide-tie", _row({"topics": ["media"]})), _saved(2)),                                 # 3
        _save("document-forms", {"deprecate": {"tide-table": None}}, _saved(1)),                                   # 4
        _restore(_TIES, _kept(3), _saved(3)),                                                                      # 5
        _inspect(_TIES),
        _gone(_TIES),
    )),
    # A person wrote these overlays: comments, another order, and a quote that no dump would set.
    Case("schema_memory/homes_by_hand", (
        _save(_HOMES, _upsert("tool-shed", _SHED)), _save(_CARRIERS, _upsert("harbor-tag", _KNOT)),
        _save(_TIES, _upsert("form-tie", _FORM)),                                                                  # 2
        _hand(Edit(_OVERLAYS[_HOMES], "entries:\n", "# Where our pages live.\nentries:   # each with a folder\n"),
              Edit(_OVERLAYS[_CARRIERS], "      kind: tag\n      match: harbor\n", "      match: 'harbor'  # by hand\n      kind: tag\n"),
              Edit(_OVERLAYS[_TIES], "schema_version: 1\n", "schema_version: 1  # the first")),
        _inspect(_HOMES), _inspect(_CARRIERS), _inspect(_TIES),
        _save(_HOMES, _upsert("rope-loft", _LOFT), _seen(4)), _save(_CARRIERS, _upsert("rope-tag", _ROPE), _seen(5)),
        _save(_TIES, _upsert("book-tie", _BOOK), _seen(6)),                                                        # 9
        _inspect(_HOMES), _inspect(_CARRIERS), _inspect(_TIES),
        _gone(_HOMES, _CARRIERS, _TIES), _inspect(_HOMES),
    )),
    Case("schema_memory/homes_meanwhile", (
        _save(_HOMES, _upsert("tool-shed", _SHED), meanwhile=(_LOG,)),                                             # 0
        _save(_CARRIERS, _upsert("harbor-tag", _KNOT), meanwhile=(_LOG,)),
        _save(_TIES, _upsert("form-tie", _FORM), meanwhile=(_LOG,)),
        _save(_HOMES, _upsert("rope-loft", _LOFT), _saved(0),
              meanwhile=(Edit("_Schema/context-roles.yaml", "# Context roles", "# The context roles"),)),
        _inspect(_HOMES), _inspect(_CARRIERS), _inspect(_TIES),
        _gone(_HOMES, _CARRIERS, _TIES), _inspect(_HOMES),
    )),
    *(Case(f"schema_memory/many_{name}", (
        *(_save(subject, _upsert("own-entry", {**row, "description": f"The state of day {day}."}),
                _none if day == 0 else _saved(day - 1)) for day in range(_LADEN + 2)),
        _look("history", subject), _inspect(subject),
        _restore(subject, _kept(1), _saved(_LADEN + 1), expect="UNKNOWN_REGISTRY_VERSION"),
        _restore(subject, _kept(_LADEN), _saved(_LADEN + 1)),
        _gone(subject), _inspect(subject),
    )) for name, subject, row in (("homes", _HOMES, _SHED), ("carriers", _CARRIERS, _KNOT), ("ties", _TIES, _FORM))),
    Case("schema_memory/homes_governed", (
        _save(_HOMES, _upsert("tool-shed", _SHED)), _save(_CARRIERS, _upsert("harbor-tag", _KNOT)),
        _save(_TIES, _upsert("form-tie", _FORM)), _inspect(_HOMES), _inspect(_CARRIERS), _inspect(_TIES),
    ), GOVERNED, python="the engine gives the save of a registry back in a vault with an access policy"),
)
