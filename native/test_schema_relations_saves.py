"""The engine saves and restores the types of relations as Python does, and answers a proposal of one alike.

The first test runs the cases of `write_conformance/cases_schema_relations.py` in twins, as `test_schema_saves.py` does with
the other registries. The next one changes the access policy of a real service in the middle of a save. Then come the
saves that a night draws. The rest compares the two directly, over overlays that no save of the service would leave.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_schema_relations_saves.py``.
"""

from __future__ import annotations

import json
import os
import pickle
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from read_conformance import fixtures
from test_save_route import _made as _writers
from test_save_route import _on_core, built_engine, service  # noqa: F401
from test_schema_saves import (  # noqa: F401
    REFUSED,
    TRAPS,
    _frame,
    _made,
    _proposed,
    _upsert,
    binary,
    coordinator_url,
    inputs,
    owner,
    vault_root,
)
from write_conformance import cli, drawn, served
from write_conformance.cases import BY_ID, OPEN
from write_conformance.score import OPENING

from evermatter import kbdir, save_state_schema
from evermatter.governance import policy
from evermatter.vault_store import rederive
from evermatter.vocabulary import registry, registry_specs, usage

RELATIONS = "relations"
pytestmark = pytest.mark.timeout(1500)
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
ARGS, PAGE = "args_unported", "page_unported"

#: An overlay that a person wrote: comments, line ends of another system, fields and rows in an order of their own, a
#: label that is spelled otherwise than it reads, both parts of a scope, endpoints, and no line end at the end.
WRITTEN = """# The relations of our own.
extensions:
  shed.sharpens:
    status: active
    label: "Sharpens Well"   # what a stone does
    aliases: ['hones', "Sharpens-Well"]
    declared_behaviours: [lifts, associative]
    description: >-
      Makes the edge
      of a tool sharp
    scope: {page_types: [pattern, insight], projects: [Shed, 'on']}
    direction: directed
    parent: used_for
  garden.shades:
    parent: relates_to
    aliases: []
    direction: directed
    inverse: garden.shaded_by
    origins: [semantic_relation, markdown_relation]
    description: Keeps the sun off
    replaced_by: ''
  garden.shaded_by:
    inverse: garden.shades
    parent: relates_to
    description: 1_000
    source_kinds: [unit, file]
  shed.old_whets:
    description: Makes sharp
    replaced_by: shed.sharpens
    status: deprecated
    parent: used_for
  shed.old_leans:
    description: Leans on
    status: deprecated
    parent: relates_to
    presentation_role: association
  shed.stands_in:
    description: Stands in
    parent: located_at
    endpoints: {object: ['entity:*'], subject: ['role:entity', ' role:entity ']}
schema_version: 1""".replace("\n", "\r\n")
PLANTS = """extensions:
  garden.feeds: {parent: supports, description: Gives food to, aliases: [feeds]}
schema_version: 1
"""
#: Overlays with no relation, and what a save adds to each: the relations come last, or stay where they are.
EMPTY = ("schema_version: 1\n", "schema_version: 1\nextensions:\n", "extensions: {}\nschema_version: 1\n")

_ROW = {"parent": "used_for", "description": "Is planed with", "aliases": ["planed_with"],
        "attributes": {"direction": "directed"}}


def _planed(**row: Any) -> dict[str, Any]:
    return _upsert("shed.planed_with", **{**_ROW, **row})


def _with(**attributes: Any) -> dict[str, Any]:
    return _planed(attributes=attributes)


#: Each proposal with the overlay that it meets, and the reason of one that Python answers.
PROPOSALS: list[tuple[str | None, Any, str | None]] = [
    *((None, _planed(description=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((WRITTEN, _planed(description=f"Planed {trap}"), REFUSED.get(trap)) for trap in TRAPS),
    *((WRITTEN, _with(scope={"projects": [trap, "bench"]}), REFUSED.get(trap)) for trap in TRAPS),
    *((text, _planed(), None) for text in (None, WRITTEN, PLANTS, *EMPTY)),
    # A row that a person wrote keeps its order and its other fields.
    (WRITTEN, {"alias": {"shed.sharpens": ["Whets-Fine", "hones", "whets  fine", " ", ":"]}}, None),
    (WRITTEN, {"alias": {"garden.shades": ["shades:", "on"]}}, None),
    (WRITTEN, {"alias": {"garden.shaded_by": []}}, None),
    (WRITTEN, {"alias": {"shed.old_whets": ["whetted"]}}, None),
    (WRITTEN, {"alias": {"shed.old_leans": ["leaned_on"]}}, None),
    (WRITTEN, _upsert("shed.sharpens"), None),
    (WRITTEN, _upsert("shed.sharpens", label="Hones"), None),
    (WRITTEN, _upsert("garden.shades", label="Cools Down", aliases=["cools_down"]), None),
    (WRITTEN, _upsert("garden.shades", attributes={"presentation_role": "support"}), None),
    (WRITTEN, _upsert("shed.old_leans", attributes={"presentation_role": None}), None),
    (WRITTEN, _upsert("garden.shades", attributes={"inverse": "garden.shaded_by"}, parent="relates_to"), None),
    (WRITTEN, _upsert("shed.sharpens", attributes={"behaviours": ["associative", "lifts"]}), None),
    (WRITTEN, {"deprecate": {"garden.shades": "relates_to"}}, None),
    (WRITTEN, {"deprecate": {"shed.old_whets": "shed.sharpens"}}, None),
    (WRITTEN, {"upsert": {"shed.planed_with": _ROW}, "deprecate": {"garden.shades": "shed.planed_with"}}, None),
    (WRITTEN, {"upsert": {"shed.planed_with": _ROW}, "alias": {"shed.planed_with": ["planes"]}}, None),
    (WRITTEN, {"upsert": {"shed.planed_with": _ROW}, "deprecate": {"shed.planed_with": "uses"}}, None),
    (WRITTEN, _upsert("garden.shades", status="deprecated", replaced_by="uses"), None),
    (WRITTEN, {"upsert": {}}, None),
    (PLANTS, {"deprecate": {"garden.feeds": "supports"}}, None),
    # Each attribute.
    *((None, _with(direction="directed", **attributes), None) for attributes in (
        {"inverse": "used_by"}, {"inverse": None}, {"inverse": ""}, {"origins": ["markdown_relation", "collection_link", "markdown_relation"]},
        {"origins": []}, {"family": "use"}, {"source_kinds": ["unit", "file"]}, {"target_kinds": [" page "]},
        {"behaviours": ["sources", "lifts", "lifts"]}, {"behaviours": []}, {"behaviours": ["fallback"]}, {"presentation_role": "support"},
        {"presentation_role": ""}, {"endpoints": None}, {"scope": {}}, {"scope": {"page_types": ["pattern", "insight"]}},
        {"scope": {"projects": []}},
        {"target_kinds": ["file"], "scope": {"projects": ["Shed"]}, "origins": ["wikilink"], "behaviours": ["membership"]})),
    # A direction that is said, one that the parent gives, and one of which Python tells.
    (None, _planed(attributes={}), None),
    (None, _planed(parent="relates_to"), None),
    (None, _planed(parent="relates_to", attributes={"direction": "symmetric"}), None),
    (None, _planed(parent="relates_to", attributes={"direction": None}), None),
    (None, _planed(parent="relates_to", attributes={}), ARGS),
    # A parent with behaviours, one that keeps its own, one that binds a field, and one with endpoints.
    *((None, _planed(parent=parent, attributes={"direction": "directed", "behaviours": ["lifts"]}), None)
      for parent in ("mentions", "knows", "supersedes", "member_of", "works_at", "links_to")),
    (None, _planed(parent="member_of"), None),
    # Names that are written otherwise than they read, and names that another relation nearly has.
    (None, _planed(label="Planed With", aliases=["Planed-With", "Planed\u2003 By:"]), None),
    (None, _planed(label="Planed With", aliases=["planed"]), ARGS),
    (None, _planed(aliases=["\u212aeen on"]), None),  # a letter whose small form is ASCII
    (WRITTEN, _planed(aliases=["honed", "suports"]), None),
    (PLANTS, _upsert("garden.feed", **{**_ROW, "aliases": []}), None),
    (WRITTEN, _upsert("shed.sharpen_s", **_ROW), None),
    (None, _planed(aliases=["planed_with", "PLANED WITH"]), None),
    # A name that is taken: by a key, a shipped spelling or an alias, and one that is no name.
    *((WRITTEN, _planed(aliases=[alias]), ARGS) for alias in (
        "uses", "Used For", "core.uses", "hones", "Sharpens well", "garden.shades", "shed.planed_with", "h\u00f6hlt", "2x")),
    (WRITTEN, {"alias": {"garden.shades": ["hones"]}}, ARGS),
    *((None, _upsert(key, **_ROW), ARGS) for key in (
        "planed_with", "shed.planed-with", "Shed.planed_with", "shed.planed_with.x", "core.uses", "uses", "shed.", "")),
    *((None, _upsert(key, **_ROW), None) for key in ("on.off", "shed.y", "n1.e_3", "s." + "n" * 70)),
    # What Python finds wrong with a new relation.
    *((None, _with(direction="directed", **attributes), ARGS) for attributes in (
        {"inverse": "shed.planed_with"}, {"inverse": "shed.no_such"}, {"inverse": " "}, {"origins": "wikilink"}, {"origins": ["a_guess"]},
        {"family": "support"}, {"source_kinds": ["A page"]}, {"target_kinds": [5]}, {"behaviours": ["shines"]}, {"behaviours": "lifts"},
        {"presentation_role": "Main role"}, {"presentation_role": 5}, {"scope": None}, {"scope": ["projects"]}, {"scope": {"rooms": ["a"]}},
        {"scope": {"projects": "Shed"}}, {"generic": True}, {"frontmatter_fields": {"plane": "forward"}}, {"declared_behaviours": ["lifts"]},
        # Python asks the types of Entities. The frame of a call loses the order of two parts.
        {"endpoints": {"subject": ["entity:*"], "object": ["entity:*"]}}, {"endpoints": {}},
        {"scope": {"projects": ["Shed"], "page_types": ["pattern"]}})),
    (None, _with(direction="sideways"), ARGS),
    (None, _planed(parent=None), ARGS),
    (None, _planed(parent="planes"), ARGS),
    (WRITTEN, _planed(parent="shed.sharpens"), ARGS),
    (None, _planed(description=" "), ARGS),
    (None, _planed(guidance="Ask."), ARGS),
    (None, _planed(status="retired"), ARGS),
    (None, _planed(replaced_by="uses"), ARGS),
    (None, _planed(status="deprecated"), ARGS),
    (None, _planed(status="deprecated", parent="relates_to"), ARGS),
    (None, _planed(status="deprecated", replaced_by="uses"), None),
    # A meaning is fixed, and so is a deprecation.
    *((WRITTEN, _upsert("garden.shades", **row), ARGS) for row in (
        {"parent": "uses"}, {"description": "Is taller than"}, {"attributes": {"direction": "symmetric"}},
        {"attributes": {"inverse": "uses"}}, {"attributes": {"origins": ["semantic_relation", "markdown_relation"]}},
        {"attributes": {"scope": {"projects": ["Shed"]}}}, {"attributes": {"behaviours": ["lifts"]}},
        {"attributes": {"source_kinds": ["file"]}}, {"replaced_by": "uses"}, {"status": "deprecated"})),
    (WRITTEN, _upsert("shed.sharpens", attributes={"behaviours": ["lifts", "associative"]}), ARGS),
    (WRITTEN, _upsert("shed.old_whets", status="active"), ARGS),
    (WRITTEN, {"deprecate": {"shed.old_whets": "uses"}}, ARGS),
    # A deprecation names a replacement, also of a relation without a specific parent.
    (WRITTEN, {"deprecate": {"garden.shades": None}}, ARGS),
    (WRITTEN, {"deprecate": {"shed.old_leans": None}}, ARGS),
    (WRITTEN, {"deprecate": {"shed.sharpens": ""}}, ARGS),
    (WRITTEN, {"deprecate": {"garden.shades": "garden.shades"}}, ARGS),
    (WRITTEN, {"deprecate": {"garden.shades": "shed.old_leans"}}, ARGS),
    (WRITTEN, {"deprecate": {"garden.shades": "shed.no_such"}}, ARGS),
    (WRITTEN, {"deprecate": {"garden.shades": "shed.old_whets"}}, None),
    (WRITTEN, {"deprecate": {"shed.no_such": "uses"}}, ARGS),
    (WRITTEN, {"deprecate": {"uses": "used_for"}}, ARGS),
    (WRITTEN, {"alias": {"uses": ["wields"]}}, ARGS),
    # The endpoints of a relation that the save touches, the uses of a key that leaves, and the order of two rows.
    (WRITTEN, {"alias": {"shed.stands_in": ["stood_in"]}}, ARGS),
    (WRITTEN, {"remove": ["garden.shades"]}, ARGS),
    (PLANTS, {"remove": ["garden.feeds"]}, ARGS),
    (WRITTEN, {"remove": []}, None),
    (None, {"upsert": {"shed.saws": _ROW, "shed.files": _ROW}}, ARGS),
    # A ring of three inverses.
    ("schema_version: 1\nextensions:\n  a.b: {parent: uses, description: b}\n  a.c: {parent: uses, description: c, inverse: a.b}\n",
     _upsert("a.d", parent="uses", description="d", attributes={"inverse": "a.c", "direction": "directed"}), None),
    # Overlays that Python finds a fault in, or that the engine does not read. A row that a saved overlay may carry, with
    # a warning, is one of them.
    *((text, _planed(), PAGE) for text in (
        "extensions: {}\n", "schema_version: 2\nextensions: {}\n", "schema_version: 1\nextensions: [a]\n",
        "schema_version: 1\nnotes: {}\n", "[]\n",
        *(PLANTS.replace(*change) for change in (
            ("supports,", "supports, family: use,"), ("[feeds]", "[uses]"), ("supports,", "supports, colour: red,"),
            ("supports,", "supports, label: gives,"), ("supports,", "supports, declared_behaviours: [shines],"),
            ("supports,", "supports, declared_behaviours: null,"), ("supports,", "supports, endpoints: {subject: [a]},"),
            ("supports,", "supports, frontmatter_fields: {food: forward},"), ("supports", "eats"), ("garden.feeds", "feeds"),
            ("garden.feeds", "core.supports"), ("garden.feeds", "5"), ("Gives food to", "''"), ("[feeds]", "[feeds, Feeds]"),
            ("[feeds]", "&a [feeds]"), ("supports,", "supports, parent: supports,"), ("supports,", "supports, status: ' active',"),
            ("supports,", "supports, status: deprecated,"), ("supports,", "supports, inverse: no_such,"), ("[feeds]", "feeds"))),
        "schema_version: 1\nextensions:\n  a.b: {parent: uses, description: b, inverse: a.c}\n"
        "  a.c: {parent: uses, description: c, inverse: a.d}\n  a.d: {parent: uses, description: d, inverse: a.b}\n")),
]


#: The saves of each case that Python makes, by the engine's name for the reason.
KEPT = {
    "relations_new": {},
    "relations_changed": {ARGS: 1},  # a deprecation without a replacement
    "relations_by_hand": {ARGS: 1},  # the hash of an older state
    "relations_many_versions": {ARGS: 1},  # the oldest version is gone
    "relations_refused": {ARGS: 18},
    "relations_governed": {"governance": 1},
}


def _edges(reply: Any) -> list[tuple[str, str | None, str | None]]:
    """How a graph reads its edges: the label on the page, the relation that it stands for, and where that comes from."""
    if isinstance(reply, list):
        return [edge for each in reply for edge in _edges(each)]
    if not isinstance(reply, dict):
        return []
    own = [(reply["raw_relation"], reply.get("relation_type"), reply.get("registry_status"))] if "raw_relation" in reply else []
    return own + [edge for each in reply.values() for edge in _edges(each)]


@needs_engine
@pytest.mark.parametrize("layout", fixtures.LAYOUTS)
@pytest.mark.parametrize("cases", [("relations_new", "relations_governed"), ("relations_changed",),
                                   ("relations_by_hand", "relations_refused"), ("relations_many_versions",)], ids="+".join)
def test_a_save_of_a_relation_stores_and_answers_what_python_does(
    cases: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    named = [part for case in cases for part in ("--case", f"schema_memory/{case}")]
    code = cli.main(["--candidate", "served", *named, "--layout", layout, "--out", str(tmp_path)])
    assert code == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = {reason: count for reason, count in board["layouts"][layout]["commits"].items() if "create_note" not in reason}
    by_core = made.pop("core", 0)
    kept = sum((Counter({f"Python: schema_memory {reason}": count for reason, count in KEPT[case].items()}) for case in cases), Counter())
    assert made == dict(kept)
    assert by_core > 0
    # What the twins agree on is also what a caller needs: each save of the engine tells the readers of the overlay to read
    # again, and an edge that a page had before is read by the relation that the save added, changed or took back.
    steps = [step for file in tmp_path.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
    saved = [step for step in steps if step["tool"] == "manage_memory" and step["python_made"] is None]
    assert len(saved) == by_core
    for step in saved:
        assert (rederive.OVERLAY_REVISION,) in {address.key for address in step["changed"] if address.table == "store_meta"}, step["at"]
    for case in {"relations_new", "relations_changed"} & set(cases):
        read: dict[str, set[tuple[str | None, str | None]]] = {}
        for step in steps:
            if step["at"][0] == f"schema_memory/{case}" and step["tool"] == "inspect_memory":
                asked = BY_ID[step["at"][0]].steps[step["at"][1]].arguments
                if callable(asked):  # a graph around the page of an earlier step
                    for label, relation, status in _edges(step["reply"]):
                        read.setdefault(label, set()).add((relation, status))
        moved = {label for label, ways in read.items() if len(ways) > 1}
        assert moved, (case, read)


@needs_engine
def test_a_policy_that_comes_between_gives_the_save_of_a_relation_to_python(service) -> None:  # noqa: F811
    """Catches a relation that the core stores under a policy that does not stand any more, and one that is then lost."""
    def asked(operation: str, **arguments: Any) -> dict[str, Any]:
        tool = "inspect_memory" if operation == "inspect" else "manage_memory"
        reply = service.mcp(tool, {"operation": f"schema.{operation}", "arguments": {"subject": RELATIONS, **arguments}}, service.owner)
        assert "error" not in reply, (reply, service.tail())
        return reply

    def saved(key: str, description: str) -> dict[str, int]:
        before = _writers(service, "schema_memory")
        asked("save", proposal=_upsert(key, parent="used_for", description=description, attributes={"direction": "directed"}),
              why="An invented relation.", expected_hash=asked("inspect")["content_hash"])
        return dict(_writers(service, "schema_memory") - before)

    _on_core(service, service.pages[0])
    assert saved("shed.whets", "Makes sharp") == {"core": 1}
    (service.root / "fault").write_text("policy")
    assert saved("shed.tars", "Keeps the water out of") == {"conflict": 1}
    after = asked("save", proposal={"alias": {"shed.whets": ["hones"], "shed.tars": ["pitches"]}}, why="Two invented names.",
                  expected_hash=asked("inspect")["content_hash"])
    assert "shed.whets" in json.dumps(after) and "shed.tars" in json.dumps(after), "both relations are there"


@needs_engine
def test_the_engine_makes_the_drawn_saves_of_relations(tmp_path: Path) -> None:
    built, layout = tmp_path / "built", fixtures.NESTED  # `_Draw` finds no note in the other one
    cli._child(["--work", str(built), "--build", OPEN, "--layout", layout], tmp_path / "build.log", "0")  # noqa: SLF001
    vault, state = built / "vault", built / "state"
    store = cli._copy_store(vault, state)  # noqa: SLF001
    # The first number changes a relation of a vault that has none, so its first step makes one.
    draw = drawn._Draw(store, 7)  # noqa: SLF001
    drawn_cases = [draw.relation_saved(number) for number in range(1002, 1011)]
    verbs = Counter(verb for steps in drawn_cases for verb in steps[-1]["arguments"]["arguments"]["proposal"])
    assert set(verbs) == {"upsert", "alias", "deprecate"}, verbs
    assert drawn_cases[0][0]["tool"] == "manage_memory" and all(steps[0]["tool"] == "inspect_memory" for steps in drawn_cases[1:])
    file = tmp_path / "cases.jsonl"
    file.write_text("".join(json.dumps({"id": f"manage_memory/{at}", "steps": steps}) + "\n" for at, steps in enumerate(drawn_cases)),
                    encoding="utf-8")

    run = cli.run_copy(["--saves", str(file)], vault, state, tmp_path, check=True, layout=layout, candidate=cli.SERVED)

    saves = [step for step in run.steps if step.at != OPENING and step.tool == "manage_memory"]
    assert not run.broken and len(saves) == len(drawn_cases) + 1, run.broken
    assert [(step.at, step.diffs) for step in run.steps if step.diffs] == []
    assert [(step.at, step.python_made) for step in saves if step.python_made is not None] == []


@needs_engine
def test_a_night_draws_other_relations_each_time(tmp_path: Path) -> None:
    """Fifty saves that differ, the same ones for the same seed, whether or not the vault has relations of its own."""
    built = tmp_path / "built"
    cli._child(["--work", str(built), "--build", OPEN, "--layout", fixtures.NESTED], tmp_path / "build.log", "0")  # noqa: SLF001
    store = cli._copy_store(built / "vault", built / "state")  # noqa: SLF001
    first, again, other = (drawn._Draw(store, seed) for seed in (7, 7, 8))  # noqa: SLF001
    cases = [first.relation_saved(number) for number in range(1000, 1050)]
    assert cases == [again.relation_saved(number) for number in range(1000, 1050)]
    assert cases != [other.relation_saved(number) for number in range(1000, 1050)]
    saves = [json.dumps(steps[-1]["arguments"]["arguments"]["proposal"], sort_keys=True) for steps in cases]
    assert len(set(saves)) == 50 and all(len(steps) == 2 for steps in cases)
    assert drawn._own_relations(WRITTEN.encode()) == ["garden.shaded_by", "garden.shades", "shed.sharpens"]  # noqa: SLF001


def _wrong(binary, inputs, tmp_path, proposals) -> list[str]:  # noqa: F811
    roots: dict[str | None, Path] = {}
    for text in {text: None for text, _proposal, _reason in proposals}:
        roots[text] = tmp_path / f"overlay-{len(roots)}"
        overlay = registry_specs()[RELATIONS].overlay(roots[text])
        overlay.parent.mkdir(parents=True)
        if text is not None:
            overlay.write_bytes(text.encode())
    made = _made(binary, tmp_path, [_frame(roots[text], inputs, RELATIONS, proposal=proposal) for text, proposal, _ in proposals])
    wrong = []
    for (text, proposal, reason), ours in zip(proposals, made, strict=True):
        theirs = {"refused": reason} if reason else _proposed(roots[text], RELATIONS, proposal)
        is_sound = reason or theirs["answer"]["valid"]
        # Text, since two objects are equal whose fields are in another order.
        if not is_sound or json.dumps(ours, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
            wrong.append(f"{text!r}\n{proposal}\npython {theirs}\nengine {ours}")
    return wrong


def test_a_proposal_of_a_relation_is_answered_as_python_answers_it(binary, inputs, owner, tmp_path):  # noqa: F811
    wrong = _wrong(binary, inputs, tmp_path, PROPOSALS)
    assert not wrong, f"{len(wrong)} of {len(PROPOSALS)}\n\n" + "\n\n".join(wrong)


def test_a_proposal_names_how_many_edges_use_a_relation(binary, inputs, owner, tmp_path, monkeypatch):  # noqa: F811
    counted = usage.Usage(True, {"garden.shades": 3, "supports": 2})
    monkeypatch.setattr(usage, "relations", lambda _root, _snapshot: counted)
    near = [(WRITTEN, _planed(aliases=["shads", "suports"]), None),
            (WRITTEN, {"alias": {"garden.shades": ["cools_down"]}}, None)]
    assert not _wrong(binary, inputs, tmp_path, near)


def test_the_engine_gives_back_what_only_python_judges(binary, inputs, owner, tmp_path):  # noqa: F811
    spec = registry_specs()[RELATIONS]
    overlay = spec.overlay(tmp_path / "shed")
    overlay.parent.mkdir(parents=True)
    overlay.write_bytes(WRITTEN.encode())
    now = registry.load(spec, tmp_path / "shed").content_hash
    save = {"proposal": _planed(), "why": "An invented relation.", "expected_hash": now}
    back = {"version": "20260306T090000000000Z-00000000", "why": save["why"], "expected_hash": now}
    asked: list[tuple[str, dict[str, Any], str]] = [
        *(("schema.save", {**save, name: value}, ARGS) for name, value in [
            ("review", {"shed.planed_with": "distinct"}), ("registry_scope", "shed"), ("_promotion", {"key": "shed.planed_with"}),
            ("vocabulary_ref", "a"), ("vocabulary_fingerprint", "b"), ("why", " "), ("expected_hash", "none"),
            ("proposal", {"remove": ["garden.shades"]}), ("version", back["version"])]),
        ("schema.restore", {**back, "proposal": save["proposal"]}, ARGS),
        ("schema.restore", {**back, "version": "../relation-registry"}, ARGS),
        ("schema.restore", {**back, "expected_hash": "none"}, ARGS),
    ]
    calls = [_frame(tmp_path / "shed", inputs, RELATIONS, operation, **arguments) for operation, arguments, _reason in asked]
    good = _frame(tmp_path / "shed", inputs, RELATIONS, proposal=save["proposal"])
    stated = good["state"]["schema"]

    def changed(**fields: Any) -> dict[str, Any]:
        return {**good, "state": {**good["state"], "schema": {**stated, "registry": {**stated["registry"], **fields}}}}

    for change, reason in [
        # The engine reads another overlay than the door did, then one that the two read unlike each other.
        ({**good, "text": good["text"] + "\r\n"}, "conflict"),
        (changed(digest="0"), PAGE),
        (changed(is_clean=False), PAGE),
        # The door names a grammar that this engine does not have, or states it with other values.
        (changed(grammar="lattice"), "registry_skew"),
        (changed(grammar_state={**stated["registry"]["grammar_state"], "colours": []}), "registry_skew"),
        (changed(grammar="fixed"), "registry_skew"),
        ({**good, "state": {**good["state"], "schema": {"is_open": False, "registry": None}}}, "governance"),
    ]:
        calls.append(change)
        asked.append(("changed", {}, reason))
    made = _made(binary, tmp_path, [*calls, good])
    assert set(made.pop()) == {"answer", "text"}
    assert made == [{"refused": reason} for _operation, _arguments, reason in asked]


def _stated(root: Path, operation: str = "schema.save") -> dict[str, Any]:
    return save_state_schema.state(root, {"operation": operation, "arguments": {"subject": RELATIONS}})


def test_the_state_carries_the_counts_of_a_proposal_alone(owner, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(usage, "relations", lambda _root, _snapshot: usage.Usage(True, {"garden.shades": 3}))
    assert _stated(tmp_path, "schema.preview")["registry"]["grammar_state"]["counts"] == {"garden.shades": 3}
    saved = _stated(tmp_path)["registry"]
    assert saved["grammar_state"]["counts"] is None
    # The relations have a promotion, so every save of theirs has Python's and the engine's readers read all edges again.
    assert (saved["grammar"], saved["holds_labels"]) == ("relations", False)


def test_a_policy_with_a_class_goes_back_before_the_guard_of_a_save_is_left_out(owner, vault_root):  # noqa: F811
    """The engine never asks `commit_guard`. It acts only under a policy with a class, and no such vault is served."""
    assert _stated(vault_root)["is_open"]
    scope = kbdir.managed_root(vault_root) / "_Governance" / "scopes" / "shed.yaml"
    scope.parent.mkdir(parents=True)
    scope.write_text("governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB2\nname: Shed\nsensitivity: [identity]\n"
                     "default_deny: false\n", encoding="utf-8")
    assert policy.load(vault_root).class_scope_ids
    assert _stated(vault_root) == {"is_open": False, "registry": None}


def test_a_guard_that_the_engine_does_not_know_goes_back(owner, tmp_path, monkeypatch):  # noqa: F811
    specs = registry_specs()
    assert save_state_schema._is_served(tmp_path, specs[RELATIONS])  # noqa: SLF001
    for change in ({"commit_guard": lambda *_: None}, {"commit_guard": None}, {"cross_registry": lambda *_: []}):
        assert not save_state_schema._is_served(tmp_path, replace(specs[RELATIONS], **change)), change  # noqa: SLF001
