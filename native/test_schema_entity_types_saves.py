"""The engine saves and restores the types of Entities as Python does, and answers a proposal of one alike.

The first test runs the cases of `write_conformance/cases_schema_entity_types.py` in twins, as `test_schema_saves.py` does
with the other registries. The next one changes the access policy of a real service in the middle of a save. The rest
compares the two directly, over overlays that no save of the service would leave.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_schema_entity_types_saves.py``.
"""

from __future__ import annotations

import json
import os
import pickle
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_save_route import _made as _writers
from test_save_route import _on_core, built_engine, service  # noqa: F401
from test_schema_saves import (  # noqa: F401
    REFUSED,
    TRAPS,
    _frame,
    _proposed,
    _upsert,
    inputs,
    owner,
)
from write_conformance import cli, served
from write_conformance.cases import BY_ID

from evermatter import save_state_schema
from evermatter.vault_store import name_mention_pass, rederive
from evermatter.vocabulary import registry, registry_specs, usage

TYPES = "entity-types"
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
pytestmark = pytest.mark.timeout(1500)

#: An overlay that a person wrote: comments, line ends of another system, fields and rows in an order of their own, a
#: facet, a field that says nothing, and no line end at the end.
WRITTEN = """# The kinds of our own.
entity_types:
  tool:
    label: "Tool"   # what a hand holds
    status: active
    aliases: ['implement', "2026-03-06"]
    capture_guidance: >-
      a tool
      of the shed
    folder: Tools
    optional_frontmatter: [project, domain]
    frontmatter_values: {project: [Shed, 'on'], domain: [wood]}
    replaced_by: ''
  bookshelf:
    parent: concept
    folder: Book shelves
    label: Book shelf
    aliases: []
    capture_guidance: Where the books stand.
    self_identity: true
    cue_nouns: [shelf, shelf, ledge]
  old-rasp:
    status: deprecated
    replaced_by: tool
    parent: tool
    label: Old rasp
    folder: Rasps
    aliases: [rasp]
    claim_sections: [Verdict, Use]
    capture_guidance: A rasp.
facets:
  tool:
    weight: {value: text}
    maker: {cardinality: multi, value: wikilink}
  person: {bench: {}}
schema_version: 1""".replace("\n", "\r\n")
PLANTS = """entity_types:
  plant: {folder: Plants, label: Plant, aliases: [herb], capture_guidance: A plant of the garden.}
schema_version: 1
"""
#: Overlays with no type, and what a save adds to each: the types come last, or stay where they are.
EMPTY = ("schema_version: 1\n", "schema_version: 1\nentity_types:\n", "entity_types: {}\nschema_version: 1\nfacets:\n")

_ROW = {"label": "Garden bench", "guidance": "A bench that stands in an invented garden.", "aliases": ["benches"],
        "attributes": {"folder": "Garden benches"}}


def _bench(**row: Any) -> dict[str, Any]:
    return _upsert("garden-bench", **{**_ROW, **row})


def _with(**attributes: Any) -> dict[str, Any]:
    return _bench(attributes={"folder": "Garden benches", **attributes})


ARGS, PAGE = "args_unported", "page_unported"
#: Each proposal with the overlay that it meets, and the reason of one that Python answers.
PROPOSALS: list[tuple[str | None, Any, str | None]] = [
    *((None, _bench(guidance=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((WRITTEN, _bench(label=f"Bench {trap}"), REFUSED.get(trap)) for trap in TRAPS),
    *((WRITTEN, _with(cue_nouns=[trap, "seat"]), REFUSED.get(trap)) for trap in TRAPS),
    *((text, _bench(), None) for text in (None, WRITTEN, PLANTS, *EMPTY)),
    # A row that a person wrote keeps its order and its other fields.
    (WRITTEN, _upsert("tool", label="Hand tool"), None),
    (WRITTEN, _upsert("tool", guidance="no"), None),
    (WRITTEN, _upsert("tool", aliases=["implement", "gear"]), None),
    (WRITTEN, _upsert("tool", attributes={"self_identity": True}), None),
    (WRITTEN, _upsert("bookshelf", attributes={"self_identity": True}), None),
    (WRITTEN, _upsert("bookshelf", attributes={"self_identity": False}), None),
    (WRITTEN, _upsert("bookshelf", attributes={"cue_nouns": []}), None),
    (WRITTEN, _upsert("bookshelf", attributes={"cue_nouns": None}), None),
    (WRITTEN, _upsert("bookshelf", attributes={"claim_sections": ["Verdict", "verdict", "Use"]}), None),
    (WRITTEN, _upsert("bookshelf", parent="concept"), None),
    (WRITTEN, _upsert("old-rasp", label="Older rasp"), None),
    (WRITTEN, {"alias": {"bookshelf": ["book ledge", "book ledge", " "]}}, None),
    (WRITTEN, {"deprecate": {"bookshelf": "library"}}, None),
    (WRITTEN, {"deprecate": {"bookshelf": None}}, None),
    (WRITTEN, {"deprecate": {"old-rasp": "tool"}}, None),
    (WRITTEN, {"upsert": {"garden-bench": _ROW}, "deprecate": {"bookshelf": "garden-bench"}}, None),
    (WRITTEN, {"upsert": {}}, None),
    (PLANTS, {"deprecate": {"plant": None}}, None),
    # Each attribute, and a parent of either kind.
    (None, _with(cue_nouns=["bench", "seat"]), None),
    (None, _with(cue_nouns=["benches"]), None),
    (None, _with(optional_frontmatter=["project", "domain", "project"]), None),
    (None, _with(frontmatter_values={"domain": ["oak", "elm", "oak"]}, optional_frontmatter=["domain"]), None),
    (None, _with(frontmatter_values={}), None),
    (None, _with(claim_sections=["Verdict", "Use of it"]), None),
    (None, _with(self_identity=True), None),
    (None, _with(self_identity=None), None),
    (None, _with(self_identity="yes"), None),
    (None, _bench(parent="decision"), None),
    (None, _bench(parent="person", attributes={"folder": "Garden benches", "optional_frontmatter": ["domain"]}), None),
    (WRITTEN, _bench(parent="tool"), None),
    (PLANTS, _bench(parent="plant"), None),
    # A name that another type nearly has.
    (WRITTEN, _bench(aliases=["toolz", "librari"]), None),
    (WRITTEN, _bench(label="Persons"), None),
    (PLANTS, _bench(attributes={"folder": "Plantas"}), None),
    # A name that is taken: by the id, the label, the folder or an alias.
    (WRITTEN, _upsert("tools", label="Kit", guidance="A kit.", attributes={"folder": "Kits"}), ARGS),
    (WRITTEN, _bench(label="book  SHELVES"), ARGS),
    (WRITTEN, _bench(attributes={"folder": "tools"}), ARGS),
    (WRITTEN, _bench(aliases=["rasps"]), ARGS),
    (WRITTEN, _bench(aliases=["people"]), ARGS),
    (WRITTEN, _bench(aliases=["Garden bench"]), ARGS),
    (WRITTEN, _bench(aliases=["bench seat", "bench-seat"]), ARGS),
    (WRITTEN, _bench(aliases=["\u6e2f\u53e3"]), ARGS),  # letters that no name counts
    (WRITTEN, _bench(label="\u6e2f\u53e3"), None),
    (WRITTEN, {"alias": {"tool": ["ledge", "old rasp"]}}, ARGS),
    # Keys that YAML reads as something else than text, and letters whose case is more than one letter.
    *((WRITTEN, _upsert(key, **_ROW), None) for key in ("on", "null", "y", "n" * 60 + "-end")),
    *((PLANTS, _bench(label=label, aliases=["benches", label + " x"]), None) for label in (
        "\u0130stanbul", "Stra\u00dfe", "\u212aelvin", "\u03a3\u039f\u03a6\u039f\u03a3", "\ufb01ne bench")),
    (PLANTS, _with(claim_sections=["\u03a3\u039f\u03a6\u039f\u03a3", "\u0130ts use"]), None),
    (PLANTS, _bench(aliases=["her\u212a", "HERB\u0130"]), None),
    (PLANTS.replace("Plants,", "Stra\u00dfe,"), _bench(attributes={"folder": "STRASSE"}), ARGS),
    (PLANTS.replace("label: Plant,", "label: 5, status: ' Active ',"), _upsert("plant", aliases=["seedling"]), None),
    # Folders that are no safe part of a path.
    *((None, _bench(attributes={"folder": folder}), ARGS) for folder in (
        "", " ", "a/b", "a\\b", "..", ".", "bench.", "CON", "com1.txt", "nul", "a:b", "a\tb", "a?", "\uff21bench", None)),
    *((None, _bench(attributes={"folder": folder}), None) for folder in ("on", "B\u00e4nke", "1e3", "con-bench", "a.b", "it's", "bench ")),
    (None, _bench(attributes={}), ARGS),
    (None, _bench(label=""), ARGS),
    (None, _bench(guidance=" "), ARGS),
    # What Python finds wrong with an attribute.
    *((None, _with(**attributes), ARGS) for attributes in (
        {"cue_nouns": "bench"}, {"cue_nouns": [5]}, {"optional_frontmatter": ["colour"]}, {"claim_sections": 5},
        {"frontmatter_values": {"domain": ["oak"]}}, {"traits": ["person"]}, {"weight": 5},
        {"optional_frontmatter": ["domain"], "frontmatter_values": {"domain": []}},
        {"optional_frontmatter": ["domain"], "frontmatter_values": {"domain": "oak"}},
        {"optional_frontmatter": ["domain"], "frontmatter_values": {"domain": ["a\nb"]}},
        # The frame of a call loses the order of two fields.
        {"optional_frontmatter": ["domain", "repo"], "frontmatter_values": {"repo": ["b"], "domain": ["a"]}})),
    (None, _bench(parent="garden-bench"), ARGS),
    (None, _bench(parent="shed"), ARGS),
    (WRITTEN, _bench(parent="old-rasp"), ARGS),
    (WRITTEN, _bench(parent="bookshelf"), ARGS),
    (None, _bench(status="deprecated", replaced_by="shed"), ARGS),
    (None, _bench(status="retired"), ARGS),
    (None, _bench(status="deprecated", replaced_by="library"), None),
    (None, _bench(description="A seat."), ARGS),
    (WRITTEN, _upsert("tool", attributes={"folder": "Kits"}), ARGS),
    (WRITTEN, _upsert("tool", parent="concept"), ARGS),
    (WRITTEN, _upsert("bookshelf", parent="library"), ARGS),
    (WRITTEN, _upsert("old-rasp", status="active"), ARGS),
    (WRITTEN, _upsert("person", label="Human"), ARGS),
    (WRITTEN, _upsert("Garden bench"), ARGS),
    (WRITTEN, {"alias": {"person": ["folk"]}}, ARGS),
    (WRITTEN, {"deprecate": {"tool": None}}, ARGS),  # it is a parent, it has facets, and a rasp was replaced by it
    (WRITTEN, {"deprecate": {"old-rasp": None}}, ARGS),
    (WRITTEN, {"deprecate": {"bookshelf": "shed"}}, ARGS),
    # The uses of a key that leaves, and the order of two rows.
    (WRITTEN, {"remove": ["bookshelf"]}, ARGS),
    (PLANTS, {"remove": ["plant"]}, ARGS),
    (WRITTEN, {"remove": []}, None),
    (None, {"upsert": {"sieve": _ROW, "awl": _ROW}}, ARGS),
    # Overlays that Python finds a fault in, or that the engine does not read.
    *((text, _bench(), PAGE) for text in (
        "entity_types: {}\n", "schema_version: 2\nentity_types: {}\n", "schema_version: 1\nentity_types: [a]\n",
        "schema_version: 1\nnotes: {}\n", "[]\n",
        PLANTS.replace("Plants,", "'Plants/a',"), PLANTS.replace("aliases: [herb], ", ""),
        PLANTS.replace("label: Plant,", "label: Plant, colour: red,"), PLANTS.replace("  plant:", "  Plant:"),
        PLANTS.replace("  plant:", "  5:"), PLANTS.replace("  plant:", "  person:"),
        PLANTS.replace("label: Plant,", "label: Plant, parent: shed,"),
        PLANTS.replace("label: Plant,", "label: Plant, label: Plant,"),
        PLANTS.replace("[herb]", "&a [herb]"),
        *(f"{PLANTS}facets: {facets}\n" for facets in (
            "[a]", "{shed: {weight: {}}}", "{plant: {}}", "{plant: {status: {}}}", "{plant: {exomem_a: {}}}",
            "{plant: {Weight: {}}}", "{plant: {weight: {unit: kg}}}", "{plant: {weight: {value: number}}}",
            "{plant: {weight: {cardinality: many}}}", f"{{plant: {{{', '.join(f'weight_{at}: {{}}' for at in range(17))}}}}}")))),
]


#: The saves of each case that Python makes, by the engine's name for the reason.
KEPT = {
    "types_new": {},
    "types_alike": {},
    "types_changed": {ARGS: 1},  # a chain of replacements that ends in no active type
    "types_by_hand": {ARGS: 1},  # the hash of an older state
    "types_many_versions": {ARGS: 1},  # the oldest version is gone
    "types_refused": {ARGS: 19},
    "types_governed": {"governance": 1},
}


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("cases", [("types_new", "types_alike"), ("types_changed", "types_governed"),
                                   ("types_by_hand", "types_refused"), ("types_many_versions",)], ids="+".join)
def test_a_save_of_a_type_stores_and_answers_what_python_does(
    cases: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    ids = [f"schema_memory/{case}" for case in cases]
    named = [part for case in ids for part in ("--case", case)]
    code = cli.main(["--candidate", "served", *named, "--layout", layout, "--out", str(tmp_path)])
    assert code == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = board["layouts"][layout]["commits"]
    by_core = made.pop("core", 0)
    kept: dict[str, int] = {}
    for case in cases:
        for reason, count in KEPT[case].items():
            kept[f"Python: schema_memory {reason}"] = kept.get(f"Python: schema_memory {reason}", 0) + count
    assert made == kept
    assert by_core > 0
    # What the twins agree on is also what a caller needs: the page of a new type is found by its name, and each save tells
    # the readers of the overlay and of the names of Entities to read again.
    steps = [step for file in tmp_path.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
    found, moved = 0, 0
    pages: dict[str, set[str]] = {}
    for step in steps:
        case, number = step["at"]
        asked, reply = BY_ID[case].steps[number], step["reply"]
        if step["tool"] == "recall_context":
            names = [page for page in pages.get(case, ()) if page in asked.arguments["turn"]]
            assert all(f'"title": "{name}"' in json.dumps(reply["turn_slice"], ensure_ascii=False) for name in names), (step["at"], reply)
            found += len(names)
        elif step["tool"] == "manage_memory" and step["python_made"] is None:
            keys = {address.key for address in step["changed"] if address.table == "store_meta"}
            assert {(rederive.OVERLAY_REVISION,), (name_mention_pass.ENTITY_NAMES,)} <= keys, step["at"]
            moved += 1
        elif "/Entities/" in f"/{reply.get('path')}" and step["tool"] == "manage_memory":
            pages.setdefault(case, set()).add(Path(reply["path"]).stem)
    assert found > 0
    assert moved == by_core


@needs_engine
def test_a_policy_that_comes_between_gives_the_save_of_a_type_to_python(service) -> None:  # noqa: F811
    """Catches a type that the core stores under a policy that does not stand any more, and one that is then lost."""
    def asked(operation: str, **arguments: Any) -> dict[str, Any]:
        tool = "inspect_memory" if operation == "inspect" else "manage_memory"
        reply = service.mcp(tool, {"operation": f"schema.{operation}", "arguments": {"subject": TYPES, **arguments}}, service.owner)
        assert "error" not in reply, (reply, service.tail())
        return reply

    def saved(key: str, label: str, folder: str) -> dict[str, int]:
        before = _writers(service, "schema_memory")
        row = {"label": label, "guidance": "An invented thing of the shed.", "attributes": {"folder": folder}}
        asked("save", proposal={"upsert": {key: row}}, why="An invented thing.", expected_hash=asked("inspect")["content_hash"])
        return dict(_writers(service, "schema_memory") - before)

    _on_core(service, service.pages[0])
    assert saved("trowel", "Trowel", "Trowels") == {"core": 1}
    (service.root / "fault").write_text("policy")
    assert saved("bucket", "Bucket", "Buckets") == {"conflict": 1}
    keys = {entry["key"] for entry in asked("inspect")["entries"]}
    assert {"trowel", "bucket"} <= keys


def _made(binary: str, folder: Path, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:  # noqa: F811
    """What the engine makes of the calls (`src/schema/grammar/proof.rs`)."""
    (folder / "calls.json").write_text(json.dumps(calls), encoding="utf-8")
    subprocess.run(  # noqa: S603
        [binary, "--ignored", "--exact", "schema::grammar::proof::answer_the_proposals"], check=True, timeout=120,
        env={**os.environ, "EVERMATTER_SCHEMA_CALLS": str(folder)})
    return json.loads((folder / "made.json").read_text(encoding="utf-8"))


def _wrong(binary, inputs, tmp_path, proposals) -> list[str]:  # noqa: F811
    roots: dict[str | None, Path] = {}
    for text in {text: None for text, _proposal, _reason in proposals}:
        roots[text] = tmp_path / f"overlay-{len(roots)}"
        overlay = registry_specs()[TYPES].overlay(roots[text])
        overlay.parent.mkdir(parents=True)
        if text is not None:
            overlay.write_bytes(text.encode())
    made = _made(binary, tmp_path, [_frame(roots[text], inputs, TYPES, proposal=proposal) for text, proposal, _ in proposals])
    wrong = []
    for (text, proposal, reason), ours in zip(proposals, made, strict=True):
        theirs = {"refused": reason} if reason else _proposed(roots[text], TYPES, proposal)
        is_sound = reason or theirs["answer"]["valid"]
        # Text, since two objects are equal whose fields are in another order.
        if not is_sound or json.dumps(ours, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
            wrong.append(f"{text!r}\n{proposal}\npython {theirs}\nengine {ours}")
    return wrong


def test_a_proposal_of_a_type_is_answered_as_python_answers_it(binary, inputs, owner, tmp_path):  # noqa: F811
    wrong = _wrong(binary, inputs, tmp_path, PROPOSALS)
    assert not wrong, f"{len(wrong)} of {len(PROPOSALS)}\n\n" + "\n\n".join(wrong)


def test_a_proposal_names_how_many_pages_use_a_type(binary, inputs, owner, tmp_path, monkeypatch):  # noqa: F811
    counted = usage.Usage(True, {"tool": 3, "library": 2})
    monkeypatch.setattr(usage, "entity_types", lambda _root, _snapshot: counted)
    near = [(WRITTEN, _bench(aliases=["toolz", "librari", "persom"]), None)]
    assert not _wrong(binary, inputs, tmp_path, near)


def test_the_engine_gives_back_what_only_python_judges(binary, inputs, owner, tmp_path):  # noqa: F811
    spec = registry_specs()[TYPES]
    overlay = spec.overlay(tmp_path / "shed")
    overlay.parent.mkdir(parents=True)
    overlay.write_bytes(WRITTEN.encode())
    now = registry.load(spec, tmp_path / "shed").content_hash
    save = {"proposal": _bench(), "why": "An invented bench.", "expected_hash": now}
    back = {"version": "20260306T090000000000Z-00000000", "why": save["why"], "expected_hash": now}
    asked: list[tuple[str, dict[str, Any], str]] = [
        *(("schema.save", {**save, name: value}, ARGS) for name, value in [
            ("review", {"garden-bench": "distinct"}), ("registry_scope", "shed"), ("_promotion", {"key": "garden-bench"}),
            ("vocabulary_ref", "a"), ("vocabulary_fingerprint", "b"), ("why", " "), ("expected_hash", "none"),
            ("proposal", {"remove": ["bookshelf"]}), ("version", back["version"])]),
        ("schema.restore", {**back, "proposal": save["proposal"]}, ARGS),
        ("schema.restore", {**back, "version": "../entity-types"}, ARGS),
        ("schema.restore", {**back, "expected_hash": "none"}, ARGS),
    ]
    calls = [_frame(tmp_path / "shed", inputs, TYPES, operation, **arguments) for operation, arguments, _reason in asked]
    good = _frame(tmp_path / "shed", inputs, TYPES, proposal=save["proposal"])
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


def test_the_state_carries_every_name_and_the_counts_of_a_proposal_alone(owner, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(usage, "entity_types", lambda _root, _snapshot: usage.Usage(True, {"tool": 3}))

    def stated(operation: str) -> dict[str, Any]:
        return save_state_schema.state(tmp_path, {"operation": operation, "arguments": {"subject": TYPES}})["registry"]

    assert stated("schema.preview")["grammar_state"]["counts"] == {"tool": 3}
    assert stated("schema.save")["grammar_state"]["counts"] is None
    assert (stated("schema.save")["grammar"], stated("schema.save")["holds_labels"]) == ("entity_types", False)
