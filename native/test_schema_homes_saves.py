"""The engine saves and restores homes, topic carriers and domain ties as Python does, and answers a proposal alike.

The first test runs the cases of `write_conformance/cases_schema_homes.py` in twins. The frame of these tests, and how to
run them, is that of ``test_schema_saves.py``.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from read_door_service import Service
from test_read_engine import built_engine  # noqa: F401
from test_save_route import _made as _by_writer
from test_save_route import service  # noqa: F401
from test_schema_saves import (  # noqa: F401
    COMMAND,
    REFUSED,
    TRAPS,
    _frame,
    _made,
    _proposed,
    _upsert,
    binary,
    coordinator_url,
    inputs,
    needs_engine,
    owner,
    vault_root,
)
from write_conformance import cases_schema_homes, cli

from evermatter import (
    homes,
    layout,
    note_types,
    save_state_schema,
    semantic_contract,
    topic_carriers,
    vocabulary_topics,
)
from evermatter.vault_store import rederive
from evermatter.vocabulary import registry, registry_specs
from tests.conftest import bind_root_vault

pytestmark = pytest.mark.timeout(1500)

HOMES, CARRIERS, TIES = homes.SPEC.name, topic_carriers.SPEC.name, vocabulary_topics.SPEC.name
ARGS, PAGE = "args_unported", "page_unported"
_PLACED = "create_note vault_layout"


#: The saves of each case that Python makes, by the command and the engine's name for the reason.
KEPT: dict[str, dict[str, int]] = {
    "homes": {f"{COMMAND} {ARGS}": 1, _PLACED: 5},  # a topic of another home, and the pages while there is a home
    "homes_by_project": {_PLACED: 1},
    "homes_refused": {f"{COMMAND} {ARGS}": 9},
    "homes_by_hand": {},
    "homes_meanwhile": {f"{COMMAND} registry_skew": 1},  # a page beside the overlay changed
    "homes_governed": {f"{COMMAND} governance": 3},
    "many_homes": {f"{COMMAND} {ARGS}": 1},  # the oldest version is gone
    "carriers": {},
    "carriers_by_project": {},
    "carriers_by_folder": {f"{COMMAND} {ARGS}": 1, _PLACED: 1, f"{COMMAND} registry_skew": 1},  # the last: no page is left in it
    "carriers_refused": {f"{COMMAND} {ARGS}": 7},
    "many_carriers": {f"{COMMAND} {ARGS}": 1},
    "ties": {},
    "ties_refused": {f"{COMMAND} {ARGS}": 6},
    "ties_of_the_gone": {f"{COMMAND} {ARGS}": 1},  # the restore of a tie to an entry out of service
    "many_ties": {f"{COMMAND} {ARGS}": 1},
}


def test_every_case_is_run():
    assert {case.id for case in cases_schema_homes.CASES} == {f"{COMMAND}/{name}" for name in KEPT}


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("cases", [
    ("homes",), ("homes_refused", "homes_meanwhile"), ("homes_by_hand",), ("homes_by_project", "homes_governed"),
    ("carriers", "carriers_by_project"), ("carriers_by_folder", "carriers_refused", "ties_of_the_gone"),
    ("ties", "ties_refused"), ("many_homes",), ("many_carriers",), ("many_ties",),
], ids="+".join)
def test_a_save_of_the_engine_stores_and_answers_what_python_does(
    cases: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    named = [part for case in cases for part in ("--case", f"{COMMAND}/{case}")]
    code = cli.main(["--candidate", "served", *named, "--layout", layout, "--out", str(tmp_path)])
    assert code == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = board["layouts"][layout]["commits"]
    by_core = made.pop("core", 0)
    kept: Counter[str] = Counter()
    for case in cases:
        kept.update({f"Python: {reason}": count for reason, count in KEPT[case].items()})
    assert made == dict(kept)
    assert by_core > 0


def _with(key: str, attributes: dict[str, Any], **row: Any) -> dict[str, Any]:
    return _upsert(key, attributes=attributes, **row)


#: Overlays that a person wrote: comments, line ends of another system, another order, and one without a last line end.
SHEDS = """# Where our own pages live.
entries:
  tool-shed:
    label: "Tool shed"
    description: >-
      the tools
      of the garden
    attributes: {topics: [hand-tools, 'on', "2026-03-06"], folder: Notes/Tool shed}
  "old-loft":
    status: deprecated
    label: Old loft
    attributes: {folder: Old loft, projects: [loft-ladder], topics: [ropes]}
schema_version: 1""".replace("\n", "\r\n")
TAGGED = """# What carries what.
schema_version: 1
entries:
  rope-tag:
    attributes: {topics: [travel, media], origin: {travel: reviewed, media: inferred}, kind: tag, match: rope-work}
  alpha-key:   # a project
    description: The first plan.
    attributes: {match: project-alpha, kind: project, topics: [travel], origin: {travel: inferred}, rejected: [media]}
  shelf-folder:
    status: deprecated
    attributes: {kind: folder, match: "Sources/Book shelf"}
""".replace("\n", "\r\n")
TIED = """entries:
  excerpt-tie: {attributes: {topics: [travel], key: excerpt, registry: document-forms}, description: "1e3"}
  book-tie:
    status: deprecated   # no longer
    attributes: {registry: source-kinds, key: book, topics: [media, travel, media]}
schema_version: 1"""

_BENCH = {"topics": ["wood-work", "benches"], "folder": "Notes/Work bench", "projects": ["bench-plan"]}
_KNOT = {"match": "knot-list", "topics": ["travel"], "origin": {"travel": "reviewed"}, "kind": "tag"}
_FORM = {"topics": ["travel"], "registry": "document-forms", "key": "abstract"}


def _bench(**attributes: Any) -> dict[str, Any]:
    return _with("work-bench", {**_BENCH, **attributes})


def _knot(**attributes: Any) -> dict[str, Any]:
    return _with("knot-tag", {**_KNOT, **attributes})


def _tie(**attributes: Any) -> dict[str, Any]:
    return _with("form-tie", {**_FORM, **attributes})


def _without(attributes: dict[str, Any], name: str) -> dict[str, Any]:
    return {key: value for key, value in attributes.items() if key != name}


#: Each proposal with its registry and the overlay that it meets, and the reason of one that Python answers.
PROPOSALS: list[tuple[str, str | None, Any, str | None]] = [
    *((HOMES, None, _with("work-bench", _BENCH, label=trap, description=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((HOMES, SHEDS, _upsert("tool-shed", description=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((CARRIERS, None, _with("knot-tag", _KNOT, description=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((TIES, None, _with("form-tie", _FORM, description=trap), REFUSED.get(trap)) for trap in TRAPS),
    # Homes.
    (HOMES, None, _bench(), None),
    (HOMES, SHEDS, _bench(), None),
    (HOMES, None, _with("work-bench", {"folder": "Work bench", "topics": ["wood-work"]}), None),
    (HOMES, None, _with("work-bench", {"projects": ["bench-plan"], "folder": "Notes/Work bench/Höfe 港口"}), None),
    (HOMES, None, _bench(topics=["no", "1e3", "on", "2026-03-06", "wood-work", "wood-work"]), None),
    (HOMES, SHEDS, _with("tool-shed", {"topics": ["hand-tools", "saws"]}), None),
    (HOMES, SHEDS, _upsert("tool-shed", label="Shed"), None),
    (HOMES, SHEDS, {"deprecate": {"tool-shed": None}}, None),
    (HOMES, SHEDS, {"deprecate": {"tool-shed": "old-loft"}}, ARGS),
    (HOMES, SHEDS, _bench(topics=["ropes"], projects=["loft-ladder"]), None),  # those of a home out of service
    (HOMES, SHEDS, _with("tool-sheds", {"folder": "Tool sheds", "topics": ["rakes"]}, label="Tool shed"), None),
    (HOMES, SHEDS, _with("tool-shed", {"folder": "Tool shed"}), ARGS),
    (HOMES, SHEDS, _bench(topics=["hand-tools"]), ARGS),
    (HOMES, SHEDS, _bench(folder="Notes/tOOL SHED"), ARGS),
    (HOMES, SHEDS, _bench(folder="Notes/Old loft"), ARGS),  # a folder stays with a home out of service
    (HOMES, SHEDS.replace("Notes/Tool shed", "Notes/Gerätestraße"), _bench(folder="GERÄTESTRASSE"), ARGS),
    *((HOMES, None, _bench(folder=folder), ARGS) for folder in (
        "Notes/Insights", "insights", "Notes", "Notes/Sources", "Notes/Bench/Templates", "Notes/index.md",
        "Notes/Bench/Hub.MD", "Other/Bench", "/Notes/Bench", "Notes//Bench", "Notes/Bench/", "Notes/./Bench", "Notes/../Bench",
        "Notes/_Bench", "Notes/Work\\Bench", "", ".", "Notes/" + "b" * 256, "Notes/" + "ö" * 128, 7, None)),
    (HOMES, None, _bench(folder="Notes/" + "b" * 255), None),
    (HOMES, None, _bench(folder="Notes/Insights/Benches"), None),
    (HOMES, None, _bench(folder="notes"), None),  # a folder of that name in the one of the notes
    (HOMES, None, _with("work-bench", {"folder": "Work bench"}), ARGS),
    (HOMES, None, _with("work-bench", {"topics": ["wood-work"]}), ARGS),
    *((HOMES, None, _bench(topics=topics), ARGS) for topics in (
        "wood-work", ["Wood work"], [""], [7], ["w" * 65], ["wood_work"], None, {"wood-work": []}, ["é"])),
    (HOMES, None, _bench(topics=["w" * 64], projects=[]), None),
    (HOMES, None, _bench(colour="red"), ARGS),
    (HOMES, None, _with("work-bench", _BENCH, aliases=["bench"]), ARGS),
    (HOMES, SHEDS, {"remove": ["tool-shed"]}, ARGS),
    (HOMES, "schema_version: 1\nentries: {a: {attributes: {folder: Insights, topics: [b]}}}\n", _bench(), PAGE),
    (HOMES, "schema_version: 1\nentries: {a: &x {attributes: {folder: Shed, topics: [b]}}}\n", _bench(), PAGE),
    # Carriers.
    (CARRIERS, None, _knot(), None),
    (CARRIERS, TAGGED, _knot(), None),
    (CARRIERS, TAGGED, _knot(rejected=["media", "photography"]), None),
    (CARRIERS, None, _with("alpha-key", {"kind": "project", "topics": ["travel"], "match": "project-alpha",
                                         "origin": {"travel": "inferred"}}), None),
    (CARRIERS, None, _with("empty-tag", {"match": "seed box", "kind": "tag"}), ARGS),
    (CARRIERS, None, _with("empty-tag", {"match": "seed-box", "kind": "tag"}), None),
    (CARRIERS, TAGGED, _upsert("rope-tag", description="Ropes and knots."), None),
    (CARRIERS, TAGGED, {"deprecate": {"rope-tag": None}}, None),  # the order of its origins is that of the text
    (CARRIERS, TAGGED, {"deprecate": {"rope-tag": "alpha-key"}}, ARGS),
    (CARRIERS, TAGGED, _with("rope-tag", {"topics": ["media"], "origin": {"media": "reviewed"}, "rejected": ["travel"]}), None),
    (CARRIERS, None, _knot(topics=["travel", "media"], origin={"travel": "reviewed", "media": "inferred"}), ARGS),
    (CARRIERS, TAGGED, _knot(match="rope-work"), ARGS),
    (CARRIERS, TAGGED, _with("rope-tag", {"match": "rope-works"}), ARGS),
    (CARRIERS, TAGGED, _with("other-shelf", {"kind": "folder", "match": "sources/book SHELF"}), ARGS),
    (CARRIERS, TAGGED, _with("rope-key", {"kind": "project", "match": "rope-work"}), ARGS),  # no such project
    (CARRIERS, TAGGED.replace("shelf-folder", "alpha-tag").replace('folder, match: "Sources/Book shelf"', "tag, match: project-alpha"),
     _upsert("alpha-tag", description="A tag may be called like a project."), None),
    *((CARRIERS, None, _knot(match=match), reason) for match, reason in (
        ("on", None), ("1e3", None), ("höfen/港口", None), ("a#b", None), ("strasse", None), ("#knot", ARGS), ("Knot", ARGS),
        ("knot_list", ARGS), (" knot", ARGS), ("straße", ARGS), ("", ARGS), (7, ARGS), ("k" * 256, None), ("k" * 257, ARGS))),
    *((CARRIERS, None, _with("shelf-folder", {"kind": "folder", "match": match}), ARGS) for match in (
        "Sources/Nobody", "/Sources", "Sources//Shelf", "Sources/_Shelf", "Sources/..", "Sources/a\\b", "Sources", "Notes")),
    (CARRIERS, None, _knot(kind="colour"), ARGS),
    (CARRIERS, None, _knot(topics=["knot-lore"], origin={"knot-lore": "reviewed"}), ARGS),  # no registered topic
    (CARRIERS, None, _knot(topics=["Travel"], origin={"Travel": "reviewed"}), ARGS),
    (CARRIERS, None, _knot(rejected=["travel"]), ARGS),
    *((CARRIERS, None, _knot(origin=origin), ARGS) for origin in (
        {}, None, {"media": "reviewed"}, {"travel": "guessed"}, {"travel": 1}, {"travel": ["reviewed"]}, ["travel"], "reviewed")),
    (CARRIERS, None, _with("alpha-key", _without(_KNOT, "match")), ARGS),
    (CARRIERS, TAGGED, {"remove": ["rope-tag"]}, ARGS),
    (CARRIERS, "schema_version: 1\nentries: {a: {attributes: {kind: tag, match: A}}}\n", _knot(), PAGE),
    # Ties.
    (TIES, None, _tie(), None),
    (TIES, TIED, _tie(), None),
    (TIES, None, _tie(registry="source-kinds", key="book"), None),
    (TIES, TIED, _tie(topics=["photography", "travel", "travel"]), None),
    (TIES, TIED, _with("excerpt-tie", {"topics": ["media"]}), None),
    (TIES, TIED, {"deprecate": {"excerpt-tie": None}}, None),
    (TIES, TIED, _tie(key="excerpt"), ARGS),
    (TIES, TIED, _tie(registry="source-kinds", key="book"), ARGS),  # also one out of service
    (TIES, TIED, _with("excerpt-tie", {"key": "abstract"}), ARGS),
    (TIES, None, _tie(key="nobody"), ARGS),
    (TIES, None, _tie(registry="source-kinds", key="other"), ARGS),  # out of service, with nothing in its place
    (TIES, None, _tie(topics=["knot-lore"]), ARGS),
    (TIES, None, _tie(topics=["travel", "knot-lore"]), ARGS),
    *((TIES, None, _tie(topics=topics), ARGS) for topics in ([], None, "travel", [7], ["Travel"])),
    *((TIES, None, _tie(registry=name), ARGS) for name in (TIES, "nobody", 7, None)),
    *((TIES, None, _tie(key=key), ARGS) for key in ("", " abstract", "a" * 129, 7, None)),
    (TIES, None, _with("form-tie", _FORM, label="Tie"), ARGS),
    (TIES, TIED, {"remove": ["excerpt-tie"]}, ARGS),
    (TIES, f"{TIED}\n".replace("source-kinds, key: book", "document-forms, key: excerpt"), _tie(), PAGE),
    # Each of them.
    *((name, None, {"upsert": {}}, None) for name in (HOMES, CARRIERS, TIES)),
    *((name, None, _upsert("Work bench"), ARGS) for name in (HOMES, CARRIERS, TIES)),
    *((name, None, {"upsert": {"work-bench": {}, "rope-tag": {}}}, ARGS) for name in (HOMES, CARRIERS, TIES)),
]


def _written(root: Path, name: str, text: str | None) -> Path:
    overlay = registry_specs()[name].overlay(root)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    if text is not None:
        overlay.write_bytes(text.encode())
    return root


def test_a_proposal_is_answered_as_python_answers_it(binary, inputs, owner, tmp_path):  # noqa: F811
    roots: dict[tuple[str, str | None], Path] = {}
    for name, text, _proposal, _reason in PROPOSALS:
        if (name, text) not in roots:
            roots[name, text] = _written(tmp_path / f"written-{len(roots)}", name, text)
    made = _made(binary, tmp_path, [_frame(roots[name, text], inputs, name, proposal=proposal)
                                    for name, text, proposal, _reason in PROPOSALS])
    wrong = []
    for (name, text, proposal, reason), ours in zip(PROPOSALS, made, strict=True):
        theirs = {"refused": reason} if reason else _proposed(roots[name, text], name, proposal)
        if not reason and theirs["answer"]["findings"]:
            wrong.append((name, proposal, theirs["answer"]["findings"], ours))
            continue
        # Text, since two objects are equal whose fields are in another order.
        if json.dumps(ours, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
            wrong.append((name, proposal, theirs, ours))
    assert not wrong, "\n\n".join(f"{name} {proposal}\npython {theirs}\nengine {ours}" for name, proposal, theirs, ours in wrong)
    answered = Counter(name for name, _text, _proposal, reason in PROPOSALS if reason is None)
    assert min(answered[name] for name in (HOMES, CARRIERS, TIES)) > len(TRAPS) // 2


#: In a vault without a folder around its notes, what a home may not have, since something else does.
AT_THE_TOP = ["Work bench", "Notes/Work bench", "Records", "rECORDS", "Notes/Planning", "Records/Tools", "Notes/Records/Tools",
              "Entities", "Notes/Entities/Tools", "Evidence", "Notes/evidence/Tools", "Notes/Insights/Tools", "Notes/Profiles",
              "Notes/Profiles/Tools", "Notes/patterns/Tools", "Notes/Skills/Tools", "Notes/Tool shed"]


def test_a_vault_without_a_folder_of_notes_shares_its_top(binary, inputs, owner, tmp_path, monkeypatch):  # noqa: F811
    """Homes, the areas of the types and the layers of the collections are then beside each other, and a carrier's folder
    has two spellings."""
    root = bind_root_vault(tmp_path / "top", monkeypatch)
    _written(root, HOMES, SHEDS.replace("Notes/Tool shed", "Notes/Records").replace("tool-shed:", "tool-shed:\r\n    status: deprecated"))
    asked = [(HOMES, _bench(folder=folder)) for folder in AT_THE_TOP] + [(HOMES, _upsert("tool-shed", status="active"))]
    shelves = """schema_version: 1
entries:
  a-shelf: {status: deprecated, attributes: {kind: folder, match: Insights/Shelf}}
  b-shelf: {status: deprecated, attributes: {kind: folder, match: %s}}
"""
    frames = [_frame(root, inputs, name, proposal=proposal) for name, proposal in asked]
    theirs: list[dict[str, Any] | None] = []
    for name, proposal in asked:
        try:
            made = _proposed(root, name, proposal)
        except registry.RegistryError:
            made = None
        theirs.append(None if made is None or made["answer"]["findings"] else made)
    for match, is_same in (("Notes/Insights/Shelf", True), ("insights/shelf", True), ("Notes/Insight/Shelf", False)):
        _written(root, CARRIERS, shelves % match)
        frames.append(_frame(root, inputs, CARRIERS, proposal=_knot()))
        assert bool(registry.load(topic_carriers.SPEC, root).findings) is is_same, match
        theirs.append(None if is_same else _proposed(root, CARRIERS, _knot()))
    made = _made(binary, tmp_path, frames)
    names = [*AT_THE_TOP, "the old one", "Notes/Insights/Shelf", "insights/shelf", "Notes/Insight/Shelf"]
    assert {name: "refused" not in ours for name, ours in zip(names, made, strict=True)} == {
        name: each is not None for name, each in zip(names, theirs, strict=True)}
    for ours, each in zip(made, theirs, strict=True):
        assert each is None or json.dumps(ours, ensure_ascii=False) == json.dumps(each, ensure_ascii=False)
    assert 4 <= sum(each is None for each in theirs) <= len(theirs) - 4


def test_a_service_goes_on_from_a_save_of_the_engine(service: Service) -> None:  # noqa: F811
    """Catches a read that does not know what was saved a moment ago, and an engine that saves under rules of access that
    came after its plan."""
    def called(tool: str, operation: str, subject: str, **arguments: Any) -> dict[str, Any]:
        reply = service.mcp(tool, {"operation": operation, "arguments": {"subject": subject, **arguments}}, service.owner)
        assert "error" not in reply, (reply, service.tail())
        return reply

    def saved(subject: str, key: str, attributes: dict[str, Any]) -> dict[str, int]:
        before = _by_writer(service, COMMAND)
        held = called("inspect_memory", "schema.inspect", subject)["content_hash"]
        called("manage_memory", "schema.save", subject, expected_hash=held, why="An invented word.", proposal=_with(key, attributes))
        rows = {row["key"]: row for row in called("inspect_memory", "schema.inspect", subject)["entries"]}
        assert rows[key]["attributes"].items() >= attributes.items()
        return dict(_by_writer(service, COMMAND) - before)

    tied: list[str] = []

    def by_core() -> bool:
        tied.append(sorted(registry.effective_entries(registry_specs()["document-forms"], None))[len(tied)])
        return saved(TIES, f"tie-{'abcdefgh'[len(tied)]}", {**_FORM, "key": tied[-1]}) == {"core": 1} or bool(time.sleep(2))

    service.until(by_core, 120)
    assert saved(CARRIERS, "knot-tag", _KNOT) == {"core": 1}
    assert saved(HOMES, "work-bench", {**_BENCH, "topics": ["travel"]}) == {"core": 1}
    page = service.mcp("create_note", {
        "title": "Plane of the bench", "type": "insight", "domain": "travel", "unlinked_reason": "An invented page stands alone.",
        "content": "The invented plane is green.\n\n## Observations\n- [finding] It was seen #bench"}, service.owner)
    assert "/Work bench/" in page["path"], page

    (service.root / "fault").write_text("policy")
    assert saved(HOMES, "late-shed", {"folder": "Late shed", "topics": ["late"]}) == {"conflict": 1}
    assert saved(CARRIERS, "late-tag", {"kind": "tag", "match": "late"}) == {"governance": 1}
    assert saved(TIES, "late-tie", {**_FORM, "key": "full-text"} if "full-text" not in tied else _FORM) == {"governance": 1}


def test_what_the_rows_of_a_page_read_is_stated(owner, tmp_path):  # noqa: F811
    """The engine says of each grammar whether its overlay moves the rows' own revision (`Grammar::feeds_rows`). Python
    decides that by `rederive`, and both must agree, or the state is not given."""
    for name, is_source in ((HOMES, True), (CARRIERS, True), (TIES, False)):
        spec = registry_specs()[name]
        overlay = spec.overlay(tmp_path).relative_to(tmp_path).as_posix()
        assert rederive.is_overlay_source(tmp_path, overlay) is is_source, name
        assert save_state_schema._GRAMMARS[type(spec.adapter)].feeds_rows is is_source, name  # noqa: SLF001


def test_the_folders_that_the_engine_leaves_to_the_router_are_those_of_python(owner, tmp_path):  # noqa: F811
    """`compiled_route_exempt` has a set of file names inside it, which no state can read. The engine refuses each name
    that ends as they do."""
    state = save_state_schema._homes(tmp_path, homes.SPEC, {"arguments": {}, "operation": "schema.save"})  # noqa: SLF001
    for part in ("Shed", "Sources", "sources", "_Trash", "TEMPLATES", "data", "Data shed", "index", "markdown",
                 *(file for file in ("index.md", "Log.md", "HUB.md"))):
        is_kept = part.casefold() in state["exempt"] or part.casefold().endswith(".md")
        assert semantic_contract.compiled_route_exempt(f"Notes/{part}") is is_kept, part
    assert set(state["shipped"]) == set(note_types.shipped_registry().folders)
    assert (state["areas"], state["counts"], state["claims"]) == (None, None, ["folder"])


def test_a_folder_is_read_as_the_layout_reads_it():
    """The state gives the parts of `layout.translate_path`, and the engine's own test has what it makes of them."""
    areas = layout.Areas(frozenset({"Tools"}))
    read = [("Notes/Tools/Saws", "Tools/Saws"), ("Knowledge Base/Notes/Tools", "Tools"), ("Notes/tools", "Notes/tools"),
            ("Knowledge Base/Tools", "Tools"), ("Notes/Books", "Notes/Books"), ("Notes", "Notes"),
            ("Tools/Notes/Tools", "Tools/Notes/Tools")]
    for written, expected in read:
        assert layout.translate_path(written, layout.Layout.ROOT, areas) == expected, written
