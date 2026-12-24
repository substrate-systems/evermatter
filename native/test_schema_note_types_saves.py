"""The engine saves and restores the types of notes as Python does, and answers a proposal of one alike.

The first test runs the cases of `write_conformance/cases_schema_note_types.py` in twins, as `test_schema_saves.py` does
with the other registries, and the next one those that `drawn.py` draws for a night. Then a real service makes a page of
a type that the engine saved, and changes the access policy in the middle of a save. The rest compares the two directly,
over overlays that no save of the service would leave.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_schema_note_types_saves.py``.
"""

from __future__ import annotations

import json
import os
import pickle
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_save_route import _made as _by_writer
from test_save_route import _on_core, built_engine, service  # noqa: F401
from test_schema_saves import (  # noqa: F401
    REFUSED,
    TRAPS,
    _frame,
    _made,
    _proposed,
    _upsert,
    inputs,
    owner,
)
from test_schema_taxonomy_saves import PROMOTED
from write_conformance import cli, drawn, served
from write_conformance.cases import BY_ID, OPEN
from write_conformance.score import OPENING

from evermatter import kbdir, layout, note_types, save_state_schema
from evermatter.vault_store import name_mention_pass, rederive
from evermatter.vocabulary import registry, registry_specs, usage

TYPES = "note-types"
pytestmark = pytest.mark.timeout(1500)

NESTED, ROOT = layout.Layout.NESTED, layout.Layout.ROOT
#: An overlay that a person wrote: comments, line ends of another system, rows and fields in an order of their own,
#: attributes that nobody sorted, fields that say nothing, and no line end at the end.
WRITTEN = """# The kinds of our own.
entries:
  tool-sheet:
    label: "Tool sheet"   # what a hand holds
    status: active
    description: >-
      a sheet
      of the shed
    attributes: {sources: optional, time_bounded: false, folder: Notes/Tool sheets, role: compiled}
  shelf-log:
    parent: production-log
    attributes: {folder: Shelf logs}
    guidance: 'on'
    label:
  old-sheet:
    replaced_by: tool-sheet
    status: deprecated
    attributes: {role: compiled, folder: Old sheets}
  leaf-print: {attributes: {role: source, folder: Prints, sources: required}}
  dune-print: {attributes: {role: source, folder: "Du\u0308nen"}}
  bare-word: {}
schema_version: 1""".replace("\n", "\r\n")
PLANTS = """schema_version: 1
entries:
  plant-sheet: {label: Plant sheet, attributes: {time_bounded: true, role: compiled, folder: Plants, sources: required}}
"""
#: Overlays without a type: what a save adds to each is the same text.
EMPTY = ("schema_version: 1\n", "schema_version: 1\nentries: {}\n", "entries: {}\nschema_version: 1  # ours\n")

ARGS, PAGE = "args_unported", "page_unported"
_AREA = {"role": "compiled", "folder": "Garden walks"}
_ROW = {"label": "Garden walk", "description": "A walk through an invented garden.", "attributes": _AREA}


def _walk(**row: Any) -> dict[str, Any]:
    return _upsert("garden-walk", **{**_ROW, **row})


def _with(**attributes: Any) -> dict[str, Any]:
    return _walk(attributes={**_AREA, **attributes})


def _below(parent: str, folder: str | None = "Garden walks", **attributes: Any) -> dict[str, Any]:
    """A type that says only its folder, and takes the rest from its parent."""
    return _walk(parent=parent, attributes={**({"folder": folder} if folder else {}), **attributes})


#: Each proposal that Python takes, with the overlay that it meets, and the reason of one that the engine gives back.
PROPOSALS: list[tuple[str | None, Any, str | None]] = [
    *((None, _walk(description=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((WRITTEN, _walk(label=f"Walk {trap}", guidance=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((text, _walk(), None) for text in (None, WRITTEN, PLANTS, *EMPTY)),
    # A row that a person wrote is written whole. The others stay as they are.
    (WRITTEN, _upsert("tool-sheet", label="Sheet of tools"), None),
    (WRITTEN, _upsert("tool-sheet", guidance="no"), None),
    (WRITTEN, _upsert("tool-sheet", attributes={"sources": "required"}), None),
    (WRITTEN, _upsert("tool-sheet", attributes={"role": "compiled", "folder": "Notes/Tool sheets"}), None),
    (WRITTEN, _upsert("shelf-log", description="1_000"), None),
    (WRITTEN, _upsert("shelf-log", parent="production-log", label=" Shelf log "), None),
    (WRITTEN, _upsert("bare-word", label="Bare word"), None),
    (WRITTEN, _upsert("bare-word", attributes={"sources": "required"}), None),
    (WRITTEN, _upsert("old-sheet", label="Older sheet"), None),
    (WRITTEN, _upsert("leaf-print", description="A print of a leaf."), None),
    (WRITTEN, {"upsert": {}}, None),
    (WRITTEN, {"remove": []}, None),
    (WRITTEN, {"deprecate": {"shelf-log": None}}, None),
    (WRITTEN, {"deprecate": {"shelf-log": "production-log"}}, None),
    (WRITTEN, {"deprecate": {"leaf-print": "tool-sheet"}}, None),
    (WRITTEN, {"deprecate": {"old-sheet": "tool-sheet"}}, None),
    (WRITTEN, {"upsert": {"garden-walk": _ROW}, "deprecate": {"shelf-log": "garden-walk"}}, None),
    # Each attribute, in the caller's order, and each parent that ships, whose attributes the answer names.
    (None, _walk(attributes={"sources": "required", "time_bounded": True, "role": "compiled", "folder": "Notes/Walks"}), None),
    (None, _walk(attributes={}), None),
    (None, _walk(attributes={"sources": "required"}), None),
    (None, _walk(attributes={"time_bounded": False}), None),
    *((None, _with(role=role), None) for role in ("source", "evidence", "entity")),
    (None, _walk(attributes={"role": "source"}), None),
    *((None, _below(parent), None) for parent in (
        "research-note", "insight", "failure", "pattern", "experiment", "production-log", "procedure", "profile", "entity",
        "source", "evidence")),
    *((None, _below(parent, None), None) for parent in ("skill", "record", "plan", "source")),
    (None, _below("insight", sources="optional", time_bounded=True), None),
    (None, _below("source", role="compiled"), None),
    (WRITTEN, _below("tool-sheet"), None),
    (PLANTS, _below("plant-sheet"), None),
    (None, _walk(status="deprecated", replaced_by="insight"), None),
    (None, _walk(status="deprecated"), None),
    # Folders that name one area. Two types of another role than `compiled` may share one, also with an area of that role.
    *((None, _with(folder=folder), None) for folder in (
        "Notes/Garden walks", "./Walks/", "Notes/Notes", "on", "1e3", "2026-03-06", "Wände", "a\\b", "it's", " Walks", "log")),
    (None, _with(role="source", folder="Sources"), None),
    (None, _with(role="source", folder="Insights"), None),
    (None, _with(role="evidence", folder="Data"), None),
    (WRITTEN, _with(role="entity", folder="prints"), None),
    # A name that another type nearly has, and one that it has.
    (None, _walk(label="Insights", attributes={"role": "compiled", "folder": "Patern"}), None),
    (WRITTEN, _upsert("tool-sheets", label="Shelf logs"), None),
    (PLANTS, _with(folder="Plant"), None),
    # Keys that YAML reads as something else than text.
    *((WRITTEN, _upsert(key, **_ROW), None) for key in ("on", "null", "y", "n" * 60 + "-end")),
    # Python takes these, and the engine leaves them to it: a row of a role that is null, a value that is no text.
    (None, _with(folder=None), ARGS),
    (WRITTEN, {"upsert": {"sieve-sheet": {}, "awl-sheet": {}}}, ARGS),  # the frame loses the order of two rows
    (WRITTEN, _walk(parent="insight", attributes={"role": None}), None),
]
#: The proposals in which Python finds a fault, all of which the engine gives back.
FAULTS: list[tuple[str | None, Any]] = [
    # A folder that a type has, in any letter case, with or without the folder above it.
    *((None, _with(folder=folder)) for folder in ("Insights", "insights", "Notes/PATTERNS", "Profiles")),
    *((WRITTEN, _with(folder=folder)) for folder in ("Tool sheets", "tool SHEETS", "Notes/Shelf logs", "old sheets")),
    (PLANTS.replace("Plants,", "Straße,"), _with(folder="STRASSE")),
    # A folder that is no area.
    *((None, _with(folder=folder)) for folder in ("", ".", "..", "Notes", "/Walks", "Walks/Long", "notes/Walks", 5, ["Walks"])),
    # A folder that the router passes over.
    *((None, _with(folder=folder)) for folder in ("Sources", "Notes/Evidence", "DATA", "_Schema", "trash\\old", "Index.md", "hub.md")),
    # A folder without a role, a role without a folder, and the values that no attribute has.
    (None, _walk(attributes={"folder": "Garden walks"})),
    (None, _walk(attributes={"role": "compiled"})),
    (None, _below("insight", None)),
    (None, _below("record")),
    (None, _below("skill", role="compiled")),
    *((None, _with(**attributes)) for attributes in (
        {"role": "collection"}, {"role": "Compiled"}, {"role": ""}, {"sources": "often"}, {"sources": None}, {"time_bounded": "yes"},
        {"time_bounded": 1}, {"time_bounded": None}, {"index_row": "walk"}, {"profile": True}, {"partition": "project"},
        {"skill_folder": "Skills"}, {"statuses": ["draft"]})),
    # A parent that is none.
    (None, _below("garden-walk")),
    (None, _below("shed-walk")),
    (None, _below("collection")),
    (WRITTEN, _below("shelf-log")),
    (WRITTEN, _below("old-sheet")),
    # What a type means stays.
    (WRITTEN, _upsert("tool-sheet", attributes={"folder": "Tool sheets"})),
    (WRITTEN, _upsert("tool-sheet", attributes={"role": "source"})),
    (WRITTEN, _upsert("tool-sheet", attributes={"time_bounded": True})),
    (WRITTEN, _upsert("tool-sheet", parent="insight")),
    (WRITTEN, _upsert("shelf-log", parent="insight")),
    (WRITTEN, _upsert("old-sheet", status="active")),
    (WRITTEN, {"deprecate": {"old-sheet": None}}),
    (WRITTEN, {"deprecate": {"tool-sheet": None}}),  # the old sheet then leads nowhere
    (WRITTEN, {"deprecate": {"shelf-log": "shed-walk"}}),
    (PLANTS + "  fern-sheet: {parent: plant-sheet, attributes: {folder: Ferns}}\n", {"deprecate": {"plant-sheet": None}}),
    (None, _walk(status="retired")),
    (None, _walk(status="deprecated", replaced_by="shed-walk")),
    # What ships stays, and no type has another name.
    (None, _upsert("insight", label="Thought")),
    (None, {"deprecate": {"insight": "pattern"}}),
    (None, _walk(aliases=["stroll"])),
    (WRITTEN, {"alias": {"tool-sheet": ["sheet"]}}),
    (None, _walk(colour="red")),
    (None, _walk(label=5)),
    (None, _upsert("Garden walk")),
    (None, _upsert("n" * 65)),
    (WRITTEN, {"remove": ["shed-walk"]}),
    (WRITTEN, {"remove": ["insight"]}),
]
#: Overlays in which Python finds a fault, or that the engine does not read.
UNREAD = (
    "entries: {}\n", "schema_version: 2\nentries: {}\n", "schema_version: 1\nentries: [a]\n", "schema_version: 1\nentries:\n",
    "schema_version: 1\nnotes: {}\n", "[]\n", "schema_version: true\n",
    PLANTS.replace("Plants,", "Sources,"), PLANTS.replace("Plants,", "insights,"), PLANTS.replace("Plants,", "a/b,"),
    PLANTS.replace("folder: Plants, ", ""), PLANTS.replace("role: compiled, ", ""), PLANTS.replace("true,", "1,"),
    PLANTS.replace("label: Plant sheet,", "label: 5,"), PLANTS.replace("label:", "colour:"),
    PLANTS.replace("label:", "aliases: [], label:"),
    PLANTS.replace("label: Plant sheet,", "label: 2026-03-06,"), PLANTS.replace("sources:", "statuses:"),
    PLANTS.replace("  plant-sheet:", "  Plant sheet:"), PLANTS.replace("  plant-sheet:", "  5:"),
    PLANTS.replace("  plant-sheet:", "  insight:"),
    PLANTS.replace("label:", "parent: shed-walk, label:"), PLANTS.replace("label:", "label: Plant, label:"),
    PLANTS.replace("role: compiled", "role: &a compiled"),
    PLANTS + "  fern-sheet: {parent: moss-sheet, attributes: {folder: Ferns}}\n"
    "  moss-sheet: {parent: insight, attributes: {folder: Moss}}\n",
)


#: The saves of each case that Python makes, by command and the engine's name for the reason, in each layout. No engine
#: makes a note of a type that takes none, or of a type whose folder is not known when the save begins.
_OVERLAYS, _NOTES, _FOLDERS = f"schema_memory {ARGS}", f"create_note {ARGS}", "create_note vault_layout"
KEPT: dict[str, tuple[dict[str, int], dict[str, int]]] = {  # case: (root, nested)
    "notes_new": ({_NOTES: 1, _FOLDERS: 1}, {_NOTES: 1, _FOLDERS: 4}),
    "notes_alike": ({}, {_FOLDERS: 2}),
    "notes_changed": ({_OVERLAYS: 1, _NOTES: 2, _FOLDERS: 1}, {_OVERLAYS: 1, _NOTES: 2, _FOLDERS: 4}),
    "notes_roles": ({_NOTES: 3}, {_NOTES: 3, _FOLDERS: 1}),
    "notes_by_hand": ({_OVERLAYS: 1, _FOLDERS: 1}, {_OVERLAYS: 1, _FOLDERS: 4}),
    "notes_many_versions": ({_OVERLAYS: 1}, {_OVERLAYS: 1, _FOLDERS: 1}),
    "notes_refused": ({_OVERLAYS: 19}, {_OVERLAYS: 19}),
    "notes_governed": ({"schema_memory governance": 1},) * 2,
}
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")


@needs_engine
@pytest.mark.parametrize("place", ["root", "nested"])
@pytest.mark.parametrize("cases", [("notes_new",), ("notes_changed", "notes_governed"), ("notes_roles", "notes_alike"),
                                   ("notes_by_hand", "notes_refused"), ("notes_many_versions",)], ids="+".join)
def test_a_save_of_a_type_stores_and_answers_what_python_does(
    cases: tuple[str, ...], place: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    named = [part for case in cases for part in ("--case", f"schema_memory/{case}")]
    code = cli.main(["--candidate", "served", *named, "--layout", place, "--out", str(tmp_path)])
    assert code == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = board["layouts"][place]["commits"]
    assert made.pop("core", 0) > 0
    kept: Counter[str] = Counter()
    for case in cases:
        kept.update(KEPT[case][place == "nested"])
    assert made == {f"Python: {reason}": count for reason, count in kept.items()}
    # What the twins agree on is also what a caller needs: a page of a new type is filed in its folder and is found by its
    # name, and each save tells the readers of the overlay to read again.
    steps = [step for file in tmp_path.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
    moved = [step for step in steps if step["tool"] == "manage_memory" and step["python_made"] is None]
    assert moved
    for step in moved:
        keys = {address.key for address in step["changed"] if address.table == "store_meta"}
        assert {(rederive.OVERLAY_REVISION,), (name_mention_pass.ENTITY_NAMES,)} <= keys, step["at"]
    filed: set[tuple[str, str]] = set()
    for step in steps:
        case, number = step["at"]
        asked = BY_ID[case].steps[number]
        if step["tool"] == "create_note" and asked.expect == "saved":
            filed.add((asked.arguments["title"], step["reply"]["path"]))
    folders = {"notes_new": ("Ash mallet", "Tool sheets"), "notes_changed": ("Dune path", "Routes"),
               "notes_roles": ("Lock gate", "Lock trials"), "notes_alike": ("Resin pot", "Resins"),
               "notes_by_hand": ("Bay ivy", "Vines"), "notes_many_versions": ("Yew lathe", "Lathes")}
    for title, folder in (folders[case] for case in cases if case in folders):
        assert any(name == title and folder in Path(path).parts for name, path in filed), (title, filed)


@needs_engine
def test_the_engine_makes_the_drawn_saves_of_types(tmp_path: Path) -> None:
    """Catches a drawer that asks for what the engine hands back, so that a night compares Python with itself."""
    place = "nested"  # `_Draw` finds the pages of a vault by its folder of notes, which the other layout does not have
    built = tmp_path / "built"
    cli._child(["--work", str(built), "--build", OPEN, "--layout", place], tmp_path / "build.log", "0")  # noqa: SLF001
    vault, state = built / "vault", built / "state"
    store = cli._copy_store(vault, state)  # noqa: SLF001

    def draw(seed: int, count: int) -> list[list[dict[str, Any]]]:
        drawer = drawn._Draw(store, seed)  # noqa: SLF001
        # The first number asks for a change, and the vault has no type of its own: the first step makes one.
        return [drawer.note_type_saved(999 + drawn.ROUND * at) for at in range(count)]

    many = draw(7, 50)
    assert many == draw(7, 50) and many != draw(8, 50)
    assert len({json.dumps(steps[-1]["arguments"]) for steps in many}) == 50
    assert all(len(steps) == 2 and steps[-1]["arguments"]["operation"] == "schema.save" for steps in many)
    assert [step["arguments"]["operation"] for step in many[0]] == ["schema.save"] * 2
    known: set[str] = set()
    changed = 0
    for steps in many:
        [key] = steps[-1]["arguments"]["arguments"]["proposal"]["upsert"]
        changed += key in known
        known.add(key)
    assert changed == 16

    file = tmp_path / "cases.jsonl"
    lines = [json.dumps({"id": f"manage_memory/{at}", "steps": steps}) for at, steps in enumerate(many[:13])]
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    run = cli.run_copy(["--saves", str(file)], vault, state, tmp_path, check=True, layout=place, candidate=cli.SERVED)
    saves = [step for step in run.steps if step.at != OPENING and step.tool == "manage_memory"]
    assert not run.broken and len(saves) == 14, run.broken
    assert [(step.at, step.diffs) for step in run.steps if step.diffs] == []
    assert [(step.at, step.python_made) for step in saves if step.python_made is not None] == []


@needs_engine
def test_a_service_goes_on_from_a_save_of_the_engine(service) -> None:  # noqa: F811
    """Catches a new note or a reader that does not know the type of a moment ago, a key that is recorded for no review,
    and a type that the core stores under a policy that came after its plan."""
    def asked(operation: str, **arguments: Any) -> dict[str, Any]:
        tool = "inspect_memory" if operation == "inspect" else "manage_memory"
        reply = service.mcp(tool, {"operation": f"schema.{operation}", "arguments": {"subject": TYPES, **arguments}}, service.owner)
        assert "error" not in reply, (reply, service.tail())
        return reply

    def saved(key: str, label: str, folder: str) -> dict[str, int]:
        before = _by_writer(service, "schema_memory")
        asked("save", proposal=_upsert(key, label=label, attributes={"role": "compiled", "folder": folder}),
              why="An invented kind of page.", expected_hash=asked("inspect")["content_hash"])
        return dict(_by_writer(service, "schema_memory") - before)

    _on_core(service, service.pages[0])
    assert saved("trowel-sheet", "Trowel sheet", "Trowels") == {"core": 1}
    made = service.mcp("create_note", {
        "title": "Ash trowel", "type": "trowel-sheet", "unlinked_reason": "It stands alone.",
        "content": "A trowel.\n\n## Observations\n- [finding] The ash trowel held #shed"}, service.owner)
    assert Path(made.get("path", "")).parent.name == "Trowels", made
    assert "trowel-sheet" in str(service.mcp("read_page", {"page": made["path"]}, service.owner))
    assert [TYPES, "trowel-sheet"] in service.run(PROMOTED)
    (service.root / "fault").write_text("policy")  # the last one, since the policy stays
    assert saved("bucket-sheet", "Bucket sheet", "Buckets") == {"conflict": 1}
    assert {"trowel-sheet", "bucket-sheet"} <= {entry["key"] for entry in asked("inspect")["entries"]}


def _serve(monkeypatch: pytest.MonkeyPatch, kind: layout.Layout) -> layout.Layout:
    """Bind the layout for this process, as the service of a vault does (`layout.bind`)."""
    monkeypatch.setattr(kbdir, "_BOUND", kbdir.Managed(kind))
    monkeypatch.setattr(layout, "_SERVED", None)
    return kind


@pytest.fixture(params=[NESTED, ROOT])
def kind(request, inputs, monkeypatch) -> layout.Layout:  # noqa: F811
    return _serve(monkeypatch, request.param)


def _roots(tmp_path: Path, texts: list[str | None], kind: layout.Layout = NESTED) -> dict[str | None, Path]:
    """A bare vault of this layout for each overlay."""
    roots: dict[str | None, Path] = {}
    for text in dict.fromkeys(texts):
        root = roots[text] = tmp_path / f"{kind}-{len(roots)}"
        root.mkdir()
        layout.write_record(root, kind)
        overlay = registry_specs()[TYPES].overlay(root)
        overlay.parent.mkdir(parents=True, exist_ok=True)
        if text is not None:
            overlay.write_bytes(text.encode())
    return roots


def _wrong(binary, inputs, tmp_path, proposals, kind: layout.Layout = NESTED) -> list[str]:  # noqa: F811
    roots = _roots(tmp_path, [text for text, _proposal, _reason in proposals], kind)
    made = _made(binary, tmp_path, [_frame(roots[text], inputs, TYPES, proposal=proposal) for text, proposal, _ in proposals])
    wrong = []
    for (text, proposal, reason), ours in zip(proposals, made, strict=True):
        theirs = _proposed(roots[text], TYPES, proposal)
        is_sound = theirs["answer"]["valid"]
        # Text, since two objects are equal whose fields are in another order.
        if not is_sound or json.dumps(ours) != json.dumps({"refused": reason} if reason else theirs):
            wrong.append(f"{text!r}\n{proposal}\npython {theirs}\nengine {ours}")
    return wrong


def _is_refused(root: Path, proposal: Any) -> bool:
    try:
        return not _proposed(root, TYPES, proposal)["answer"]["valid"]
    except (registry.RegistryError, TypeError):  # a list is no value that Python looks up
        return True


def test_a_proposal_of_a_type_is_answered_as_python_answers_it(kind, binary, inputs, owner, tmp_path):  # noqa: F811
    # Beside the folders of the other roles, an area of theirs is taken in one layout only.
    shared = ("Insights", "prints")
    proposals = [
        one for one in PROPOSALS
        if kind is NESTED or not any(f'"folder": "{folder}"' in json.dumps(one[1]) for folder in shared)
    ]
    wrong = _wrong(binary, inputs, tmp_path, proposals, kind)
    assert not wrong, f"{len(wrong)} of {len(proposals)}\n\n" + "\n\n".join(wrong)


def test_a_proposal_with_a_fault_goes_back(kind, binary, inputs, owner, tmp_path):  # noqa: F811
    roots = _roots(tmp_path, [text for text, _proposal in FAULTS], kind)
    made = _made(binary, tmp_path, [_frame(roots[text], inputs, TYPES, proposal=proposal) for text, proposal in FAULTS])
    wrong = [(proposal, ours) for (_text, proposal), ours in zip(FAULTS, made, strict=True) if ours != {"refused": ARGS}]
    assert not wrong
    assert [proposal for text, proposal in FAULTS if not _is_refused(roots[text], proposal)] == []


#: Proposals on `WRITTEN` whose folder a type of another role or a collection has, in a vault whose areas lie side by side.
AREAS: list[tuple[Any, bool]] = [
    (_with(folder="Prints"), True),
    (_with(folder="PRINTS"), True),
    (_with(folder="D\u00dcNEN"), True),  # the same letter in another form
    (_with(folder="Entities"), True),
    (_with(folder="Records"), True),
    (_with(folder="planning"), True),
    (_with(role="source", folder="Insights"), True),
    (_with(role="evidence", folder="Tool sheets"), True),
    (_with(role="source", folder="records"), True),
    (_below("source", "Entities"), True),
    (_with(role="source", folder="prints"), False),
    (_with(role="source", folder="Sources"), False),
    ({**_with(folder="Records"), "deprecate": {"garden-walk": None}}, False),
]


def test_an_area_that_another_role_has_is_free_in_one_layout_only(kind, binary, inputs, owner, tmp_path):  # noqa: F811
    root = _roots(tmp_path, [WRITTEN], kind)[WRITTEN]
    made = _made(binary, tmp_path, [_frame(root, inputs, TYPES, proposal=proposal) for proposal, _ in AREAS])
    for (proposal, is_taken), ours in zip(AREAS, made, strict=True):
        theirs = _proposed(root, TYPES, proposal)
        assert theirs["answer"]["valid"] is not (is_taken and kind is ROOT), proposal
        assert ours == (theirs if theirs["answer"]["valid"] else {"refused": ARGS}), proposal


def test_a_type_that_stands_in_a_taken_area_stays_until_somebody_edits_it(binary, inputs, owner, tmp_path, monkeypatch):  # noqa: F811
    """Python judges the area only of the types that a delta touches, and not of one that is retired."""
    _serve(monkeypatch, ROOT)
    text = PLANTS.replace("Plants,", "Records,")
    root = _roots(tmp_path, [text], ROOT)[text]
    proposals = [_walk(), _upsert("plant-sheet", label="Sheet"), {"deprecate": {"plant-sheet": None}}]
    made = _made(binary, tmp_path, [_frame(root, inputs, TYPES, proposal=proposal) for proposal in proposals])
    theirs = [_proposed(root, TYPES, proposal) for proposal in proposals]
    assert [one["answer"]["valid"] for one in theirs] == [True, False, True]
    assert made == [theirs[0], {"refused": ARGS}, theirs[2]]


def test_an_overlay_that_python_judges_goes_back(binary, inputs, owner, tmp_path):  # noqa: F811
    roots = _roots(tmp_path, list(UNREAD))
    made = _made(binary, tmp_path, [_frame(roots[text], inputs, TYPES, proposal=_walk()) for text in UNREAD])
    assert [(text, ours) for text, ours in zip(UNREAD, made, strict=True) if ours != {"refused": PAGE}] == []


def test_a_proposal_names_how_many_pages_use_a_type(binary, inputs, owner, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(usage, "note_types", lambda _root, _snapshot: usage.Usage(True, {"tool-sheet": 3, "insight": 2}))
    near = [(WRITTEN, _upsert("tool-sheep", label="Insigt"), None)]
    assert not _wrong(binary, inputs, tmp_path, near)


def test_the_engine_gives_back_what_only_python_judges(binary, inputs, owner, tmp_path):  # noqa: F811
    root = _roots(tmp_path, [WRITTEN])[WRITTEN]
    now = registry.load(registry_specs()[TYPES], root).content_hash
    save = {"proposal": _walk(), "why": "An invented walk.", "expected_hash": now}
    back = {"version": "20260306T090000000000Z-00000000", "why": save["why"], "expected_hash": now}
    asked: list[tuple[str, dict[str, Any], str]] = [
        *(("schema.save", {**save, name: value}, ARGS) for name, value in [
            ("review", {"garden-walk": "distinct"}), ("registry_scope", "shed"), ("_promotion", {"key": "garden-walk"}),
            ("vocabulary_ref", "a"), ("vocabulary_fingerprint", "b"), ("why", " "), ("expected_hash", "none"),
            ("proposal", {"remove": ["shelf-log"]}), ("version", back["version"])]),
        ("schema.restore", {**back, "proposal": save["proposal"]}, ARGS),
        ("schema.restore", {**back, "version": "../note-types"}, ARGS),
        ("schema.restore", {**back, "expected_hash": "none"}, ARGS),
    ]
    calls = [_frame(root, inputs, TYPES, operation, **arguments) for operation, arguments, _reason in asked]
    good = _frame(root, inputs, TYPES, proposal=save["proposal"])
    stated = good["state"]["schema"]["registry"]

    def changed(**fields: Any) -> dict[str, Any]:
        return {**good, "state": {**good["state"], "schema": {"is_open": True, "registry": {**stated, **fields}}}}

    for change, reason in [
        # The engine reads another overlay than the door did, then one that the two read unlike each other.
        ({**good, "text": good["text"] + "\r\n"}, "conflict"),
        (changed(digest="0"), PAGE),
        (changed(is_clean=False), PAGE),
        # The door names a grammar that this engine does not have, states it with other values, or takes an attribute of
        # which the engine knows no check.
        (changed(grammar="lattice"), "registry_skew"),
        (changed(grammar_state={**stated["grammar_state"], "colours": []}), "registry_skew"),
        (changed(grammar="fixed"), "registry_skew"),
        (changed(attributes=[*stated["attributes"], "stem"]), "registry_skew"),
        ({**good, "state": {**good["state"], "schema": {"is_open": False, "registry": None}}}, "governance"),
    ]:
        calls.append(change)
        asked.append(("changed", {}, reason))
    made = _made(binary, tmp_path, [*calls, good])
    assert set(made.pop()) == {"answer", "text"}
    assert made == [{"refused": reason} for _operation, _arguments, reason in asked]


def test_the_state_carries_the_layout_and_the_counts_of_a_proposal_alone(owner, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(usage, "note_types", lambda _root, _snapshot: usage.Usage(True, {"tool-sheet": 3}))

    def stated(operation: str, kind: layout.Layout) -> dict[str, Any]:
        root = tmp_path / operation / _serve(monkeypatch, kind)
        root.mkdir(parents=True)
        layout.write_record(root, kind)
        return save_state_schema.state(root, {"operation": operation, "arguments": {"subject": TYPES}})["registry"]

    asked, saved = stated("schema.preview", NESTED), stated("schema.save", ROOT)
    assert (asked["grammar_state"]["counts"], asked["grammar_state"]["layers"]) == ({"tool-sheet": 3}, None)
    assert (saved["grammar_state"]["counts"], saved["grammar_state"]["layers"]) == (None, ["planning", "records"])
    assert (saved["grammar"], saved["holds_labels"]) == ("note_types", False)


def test_the_attributes_of_the_pack_that_an_answer_names_stand_in_one_order():
    """The engine loses their order in the frame of a call, and puts them in this one."""
    order = ["role", "folder", "time_bounded", "sources"]
    for entry in registry.pack_entries(note_types.PACK):
        named = [name for name in entry.attributes if name in note_types.SPEC.attributes]
        assert named == [name for name in order if name in named], entry.key
