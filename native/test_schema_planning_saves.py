"""The engine saves and restores the Planning values and the statuses of a page as Python does, and answers a proposal alike.

The first test runs the cases of `write_conformance/cases_schema_planning.py` in twins, as `test_schema_saves.py` does with
the other registries. The next one saves in a real service, reads at once, and changes the access policy in the middle of a
save. One runs the saves that a night draws. The rest compares the two directly, over overlays that no save would leave.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_schema_planning_saves.py``.
"""

from __future__ import annotations

import json
import os
import pickle
from pathlib import Path
from typing import Any

import pytest
import yaml
from read_conformance import fixtures
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_save_route import _made as _writers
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
from write_conformance import cli, drawn, served
from write_conformance.cases import OPEN
from write_conformance.score import OPENING

from evermatter import save_state_schema
from evermatter.vault_store import name_mention_pass, rederive
from evermatter.vocabulary import registry, registry_specs

VALUES, STATUSES = "planning-values", "statuses"
SUBJECTS = (VALUES, STATUSES)
ARGS, PAGE = "args_unported", "page_unported"
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
pytestmark = pytest.mark.timeout(1500)

#: Overlays that a person wrote: comments, line ends of another system, rows and fields in an order of their own, a field
#: that says nothing, and no line end at the end.
VALUES_WRITTEN = """# The values of our own.
entries:
  status.on-hold:
    label: "On hold"   # for a while
    attributes: {class: 'open', awaits: yes}
    description: >-
      it waits
      for a tool
  kind.herb-bed: {attributes: {parents: [work-item, initiative]}, label: '2026-03-06', replaced_by: ''}
  horizon.no:
    status: active
  kind.old-bed:
    status: deprecated
    replaced_by: kind.herb-bed
    attributes: {parents: [outcome]}
  commitment.chalked: {attributes: {agreed: false}}
schema_version: 1""".replace("\n", "\r\n")
STATUSES_WRITTEN = """# The statuses of our own.
schema_version: 1
entries:
  shelved:
    status: active
    label: 'Shelved book'   # on the shelf
    aliases: [on the shelf, "yes"]
    attributes: {class: retired}
  in-bloom: {attributes: {class: live}, description: '1_000'}
  faded:
    attributes: {class: superseded}
    replaced_by: shelved
    status: deprecated""".replace("\n", "\r\n")
VALUES_PLAIN = "schema_version: 1\nentries:\n  horizon.spring: {label: Spring}\n"
STATUSES_PLAIN = "schema_version: 1\nentries:\n  shelved: {label: Shelved book, attributes: {class: retired}}\n"
#: Overlays with no entry, and what a save adds to each: the rows come last, or stay where they are.
EMPTY = ("schema_version: 1\n", "entries: {}\nschema_version: 1\n")
_CASED = ("\u0130stanbul", "Stra\u00dfe", "\u212aelvin", "\u03a3\u039f\u03a6\u039f\u03a3", "\ufb01ne shelf")


def _with(key: str, **attributes: Any) -> dict[str, Any]:
    return _upsert(key, attributes=attributes)


def _status(key: str = "in-review", name: str = "pending", **row: Any) -> dict[str, Any]:
    return _upsert(key, **row, attributes={"class": name})


_SPRING = _upsert("horizon.spring", label="Spring")
_VALUE = _upsert("status.lent-out", label="Lent out", attributes={"class": "open", "awaits": False})

#: Each proposal with the overlay that it meets, and the reason of one that Python answers.
VALUE_PROPOSALS: list[tuple[str | None, Any, str | None]] = [
    *((None, _upsert("horizon.spring", description=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((VALUES_WRITTEN, _upsert("horizon.spring", label=f"Spring {trap}"), REFUSED.get(trap)) for trap in TRAPS),
    *((text, proposal, None) for text in (None, VALUES_WRITTEN, VALUES_PLAIN, *EMPTY) for proposal in (_VALUE, _SPRING)),
    # A row that a person wrote gets the order of an entry, and the rows keep theirs.
    (VALUES_WRITTEN, _upsert("status.on-hold", label="Waits"), None),
    (VALUES_WRITTEN, _upsert("status.on-hold", description="no"), None),
    (VALUES_WRITTEN, _upsert("kind.herb-bed", description="A bed."), None),
    (VALUES_WRITTEN, _upsert("horizon.no", label="No day"), None),
    (VALUES_WRITTEN, _upsert("kind.old-bed", label="Older bed"), None),
    (VALUES_WRITTEN, _with("status.on-hold", awaits=False), None),
    (VALUES_WRITTEN, _with("status.on-hold", awaits=None), None),
    (VALUES_WRITTEN, {"deprecate": {"status.on-hold": "status.active"}}, None),
    (VALUES_WRITTEN, {"deprecate": {"status.on-hold": None}}, None),
    (VALUES_WRITTEN, {"deprecate": {"kind.old-bed": "kind.herb-bed"}}, None),
    (VALUES_WRITTEN, {**_with("kind.new-bed", parents=["outcome"]), "deprecate": {"kind.herb-bed": "kind.new-bed"}}, None),
    (VALUES_WRITTEN, {"upsert": {}}, None),
    (VALUES_WRITTEN, {"remove": []}, None),
    # Each field, and the caller's order of the parents.
    (None, _with("kind.trellis", parents=["work-item", "outcome", "initiative"]), None),
    (VALUES_WRITTEN, _with("kind.trellis", parents=["work-item", "herb-bed"]), None),
    (None, _with("status.sanded", **{"class": "done"}), None),
    (None, _with("status.sanded", **{"class": "dropped"}), None),
    (None, _with("status.sanded", **{"class": "open"}, awaits=True), None),
    (None, _with("kind.trellis", parents=[]), None),
    (None, _with("commitment.chalked", agreed=True), None),
    (VALUES_WRITTEN, _with("commitment.chalked", agreed=True), None),
    (None, _upsert("commitment.chalked"), None),
    *((None, _upsert(f"{field}.oiled"), None) for field in ("priority", "health", "horizon")),
    *((VALUES_WRITTEN, _upsert(f"horizon.{value}"), None) for value in ("on", "null", "y", "n" * 60 + "-end")),
    *((VALUES_PLAIN, _upsert("horizon.autumn", label=label), None) for label in _CASED),
    # What Python finds wrong with an attribute, and with a kind or a field that is not there.
    *((None, _with(key, **attributes), ARGS) for key, attributes in (
        ("status.oiled", {}), ("status.oiled", {"class": "shiny"}), ("status.oiled", {"class": ["open"]}),
        ("status.oiled", {"class": "open", "awaits": "yes"}), ("status.oiled", {"class": "open", "weight": 5}),
        ("horizon.oiled", {"class": "open"}), ("horizon.oiled", {"awaits": True}), ("horizon.oiled", {"agreed": True}),
        ("horizon.oiled", {"parents": ["outcome"]}), ("commitment.oiled", {"agreed": 1}), ("commitment.oiled", {"agreed": "yes"}),
        ("kind.oiled", {}), ("kind.oiled", {"parents": "outcome"}),
        ("kind.oiled", {"parents": ["pergola"]}), ("kind.oiled", {"parents": ["kind.outcome"]}), ("kind.oiled", {"parents": [5]}))),
    *((None, _upsert(key), ARGS) for key in (
        "spring", "season.spring", "horizon.Spring", "horizon.", ".spring", "horizon.spring.late", "horizon.a b", "horizon.-a", "Horizon.a",
        "horizon.1", "horizon.2026-03-06")),
    (None, _upsert("horizon.spring", aliases=["bloom"]), ARGS),
    (None, _upsert("horizon.spring", guidance="Ask."), ARGS),
    (None, _upsert("horizon.spring", parent="horizon.week"), ARGS),
    (None, _upsert("horizon.spring", status="retired"), ARGS),
    (None, _upsert("status.active", label="Going"), ARGS),
    (VALUES_WRITTEN, {"alias": {"horizon.no": ["never"]}}, ARGS),
    # What stays of an entry, and what may replace one.
    (VALUES_WRITTEN, _with("status.on-hold", **{"class": "done"}), ARGS),
    (VALUES_WRITTEN, _with("kind.herb-bed", parents=["initiative"]), ARGS),
    (VALUES_WRITTEN, {"deprecate": {"status.on-hold": "horizon.no"}}, ARGS),
    (VALUES_WRITTEN, {"deprecate": {"status.on-hold": "status.nowhere"}}, ARGS),
    (VALUES_WRITTEN, {"deprecate": {"status.on-hold": "status.on-hold"}}, ARGS),
    (VALUES_WRITTEN, {"deprecate": {"kind.herb-bed": None}}, ARGS),  # an old bed was replaced by it
    (VALUES_WRITTEN, _upsert("kind.old-bed", status="active"), ARGS),
    (VALUES_WRITTEN, {"remove": ["horizon.no"]}, ARGS),
    (None, {"upsert": {"horizon.spring": {}, "horizon.autumn": {}}}, ARGS),
    # Overlays that Python finds a fault in, or that the engine does not read.
    *((text, _VALUE, PAGE) for text in (
        "entries: {}\n", "schema_version: 2\nentries: {}\n", "schema_version: 1\nentries: [a]\n", "schema_version: 1\nentries:\n", "schema_version: 1\nnotes: {}\n", "[]\n",
        *(f"schema_version: 1\nentries:\n  {row}\n" for row in (
            "spring: {}", "5: {}", "horizon.Spring: {}", "season.spring: {}", "horizon.week: {}", "horizon.spring: [a]",
            "horizon.spring: {aliases: [bloom]}", "horizon.spring: {colour: red}", "horizon.spring: {label: 5}",
            "horizon.spring: {label: a, label: a}", "horizon.spring: &a {}", "horizon.spring: {status: retired}",
            "horizon.spring: {status: deprecated, replaced_by: status.active}", "horizon.spring: {attributes: {agreed: true}}",
            "horizon.spring: {attributes: {weight: 5}}", "status.oiled: {}", "status.oiled: {attributes: {class: shiny}}",
            "status.oiled: {attributes: {class: open, awaits: 1}}", "kind.oiled: {attributes: {parents: [pergola]}}")))),
]

STATUS_PROPOSALS: list[tuple[str | None, Any, str | None]] = [
    *((None, _status(description=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((STATUSES_WRITTEN, _status(description=f"A page {trap}"), REFUSED.get(trap)) for trap in TRAPS),
    *((text, _status(label="In review", aliases=["reviewed", "no"]), None) for text in (None, STATUSES_WRITTEN, STATUSES_PLAIN, *EMPTY)),
    *((None, _status(name=name), None) for name in ("live", "retired", "pending", "superseded", "abandoned")),
    (STATUSES_WRITTEN, _upsert("shelved", label="Back on the shelf"), None),
    (STATUSES_WRITTEN, _upsert("shelved", aliases=["on the shelf", "stowed"]), None),
    (STATUSES_WRITTEN, _upsert("in-bloom", description="no"), None),
    (STATUSES_WRITTEN, _upsert("faded", label="Faded print"), None),
    (STATUSES_WRITTEN, {"alias": {"shelved": ["stowed", "stowed", " "]}}, None),
    (STATUSES_WRITTEN, {"deprecate": {"in-bloom": "active"}}, None),
    (STATUSES_WRITTEN, {"deprecate": {"in-bloom": "shelved"}}, None),
    (STATUSES_WRITTEN, {**_status(), "deprecate": {"in-bloom": "in-review"}}, None),
    (STATUSES_WRITTEN, {"upsert": {}}, None),
    (STATUSES_PLAIN, _status(status="deprecated", replaced_by="draft"), None),
    (STATUSES_WRITTEN, {"deprecate": {"shelved": "archived"}}, None),  # a faded page was replaced by it
    # A name that another status nearly has, and names in other letters.
    (STATUSES_WRITTEN, _status(aliases=["shelve", "activ", "a/b"]), None),
    *((STATUSES_WRITTEN, _status(key), None) for key in ("on", "null", "y", "n" * 60 + "-end")),
    # A name that is taken: by a key, a label or an alias, whatever its case and its spaces, and twice by one row.
    *((STATUSES_WRITTEN, _status(**row), ARGS) for row in (
        {"key": "yes"}, {"label": "ACTIVE"}, {"label": "shelved  book"}, {"label": "Shelved-Book"}, {"aliases": ["archived"]},
        {"aliases": ["In_Bloom"]}, {"aliases": ["on the shelf"]}, {"key": "shelved-book"}, {"key": "on-the-shelf"})),
    # Names that are no token.
    *((None, _status(aliases=[name]), ARGS) for name in ("2 coats", "\u6e2f\u53e3", "-")),
    (None, _status(label="2 coats"), ARGS),
    # What Python finds wrong with a row, and what stays of one.
    *((None, _upsert("in-review", attributes=attributes), ARGS) for attributes in (
        {}, {"class": "shiny"}, {"class": 5}, {"class": ["live"]}, {"class": "live", "weight": 5})),
    *((None, _status(key), ARGS) for key in ("In-review", "in review", "5", "", "-a")),
    (None, _status(guidance="Ask."), ARGS),
    (None, _status(parent="draft"), ARGS),
    (None, _status(status="retired"), ARGS),
    (None, _status(replaced_by="draft"), ARGS),
    (None, _status(status="deprecated"), ARGS),
    (None, _status(status="deprecated", replaced_by="nowhere"), ARGS),
    (None, _upsert("active", label="Going"), ARGS),
    (None, {"alias": {"active": ["going"]}}, ARGS),
    (STATUSES_WRITTEN, _status("shelved", "live"), ARGS),
    (STATUSES_WRITTEN, {"deprecate": {"in-bloom": None}}, ARGS),
    (STATUSES_WRITTEN, {"deprecate": {"in-bloom": "nowhere"}}, ARGS),
    (STATUSES_WRITTEN, _upsert("faded", status="active"), ARGS),
    (STATUSES_WRITTEN, {"remove": ["in-bloom"]}, ARGS),
    (None, {"upsert": {"oiled": {"attributes": {"class": "live"}}, "aired": {"attributes": {"class": "live"}}}}, ARGS),
    *((text, _status(), PAGE) for text in (
        "entries: {}\n", "schema_version: 2\nentries: {}\n", "schema_version: 1\nentries: [a]\n", "schema_version: 1\nentries:\n", "[]\n",
        *(f"schema_version: 1\nentries:\n  {row}\n" for row in (
            "5: {}", "oiled: {}", "Oiled: {attributes: {class: live}}", "active: {attributes: {class: live}}",
            "oiled: {attributes: {class: shiny}}", "oiled: {label: Draft, attributes: {class: live}}",
            "oiled: {aliases: [2 coats], attributes: {class: live}}", "oiled: {status: deprecated, attributes: {class: live}}",
            "oiled: {replaced_by: draft, attributes: {class: live}}", "oiled: {colour: red, attributes: {class: live}}",
            "oiled: {attributes: &a {class: live}}")))),
]


def _wrong(binary, inputs, tmp_path: Path, name: str, proposals) -> list[str]:  # noqa: F811
    spec, roots = registry_specs()[name], {}
    for text in {text: None for text, _proposal, _reason in proposals}:
        roots[text] = tmp_path / f"overlay-{len(roots)}"
        overlay = spec.overlay(roots[text])
        overlay.parent.mkdir(parents=True)
        if text is not None:
            overlay.write_bytes(text.encode())
    made = _made(binary, tmp_path, [_frame(roots[text], inputs, name, proposal=proposal) for text, proposal, _ in proposals])
    wrong = []
    for (text, proposal, reason), ours in zip(proposals, made, strict=True):
        try:
            theirs = {"refused": reason} if reason else _proposed(roots[text], name, proposal)
        except registry.RegistryError as error:
            theirs = {"answer": {"valid": False}, "error": str(error)}
        is_sound = reason or theirs["answer"]["valid"]
        # Text, since two objects are equal whose fields are in another order.
        if not is_sound or json.dumps(ours, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
            wrong.append(f"{text!r}\n{proposal}\npython {theirs}\nengine {ours}")
    return wrong


@pytest.mark.parametrize(("name", "proposals"), [(VALUES, VALUE_PROPOSALS), (STATUSES, STATUS_PROPOSALS)], ids=SUBJECTS)
def test_a_proposal_is_answered_as_python_answers_it(binary, inputs, owner, tmp_path, name, proposals):  # noqa: F811
    wrong = _wrong(binary, inputs, tmp_path, name, proposals)
    assert not wrong, f"{len(wrong)} of {len(proposals)}\n\n" + "\n\n".join(wrong)


@pytest.mark.parametrize(("name", "written", "proposal", "gone"), [
    (VALUES, VALUES_WRITTEN, _VALUE, "horizon.no"), (STATUSES, STATUSES_WRITTEN, _status(), "in-bloom")], ids=SUBJECTS)
def test_the_engine_gives_back_what_only_python_judges(  # noqa: PLR0913
    binary, inputs, owner, tmp_path, name, written, proposal, gone):  # noqa: F811
    spec, root = registry_specs()[name], tmp_path / "shed"
    overlay = spec.overlay(root)
    overlay.parent.mkdir(parents=True)
    overlay.write_bytes(written.encode())
    now = registry.load(spec, root).content_hash
    save = {"proposal": proposal, "why": "An invented word.", "expected_hash": now}
    back = {"version": "20260306T090000000000Z-00000000", "why": save["why"], "expected_hash": now}
    [key] = proposal["upsert"]
    asked: list[tuple[str, dict[str, Any], str]] = [
        *(("schema.save", {**save, field: value}, ARGS) for field, value in [
            ("review", {key: "distinct"}), ("registry_scope", "shed"), ("_promotion", {"key": key}),
            ("vocabulary_ref", "a"), ("vocabulary_fingerprint", "b"), ("why", " "), ("expected_hash", "none"),
            ("proposal", {"remove": [gone]}), ("version", back["version"])]),
        ("schema.restore", {**back, "proposal": save["proposal"]}, ARGS),
        ("schema.restore", {**back, "version": f"../{name}"}, ARGS),
        ("schema.restore", {**back, "expected_hash": "none"}, ARGS),
    ]
    calls = [_frame(root, inputs, name, operation, **arguments) for operation, arguments, _reason in asked]
    good = _frame(root, inputs, name, proposal=save["proposal"])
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


def test_the_state_carries_the_rules_of_each_registry_that_the_engine_names_nowhere(owner, tmp_path):  # noqa: F811
    def stated(name: str) -> dict[str, Any]:
        return save_state_schema.state(tmp_path, {"operation": "schema.save", "arguments": {"subject": name}})["registry"]

    values, statuses = stated(VALUES), stated(STATUSES)
    assert (values["grammar"], values["holds_labels"]) == ("planning_values", False)
    assert (statuses["grammar"], statuses["holds_labels"]) == ("statuses", False)
    shipped = {entry.key: entry for entry in registry.pack_entries(f"{VALUES}.yaml")}
    assert set(values["grammar_state"]["fields"]) == {key.partition(".")[0] for key in shipped}
    assert set(values["grammar_state"]["attributes"]) == {name for entry in shipped.values() for name in entry.attributes}
    classes = statuses["grammar_state"]["classes"]
    packed = {entry.key: entry.attributes["class"] for entry in registry.pack_entries(f"{STATUSES}.yaml")}
    assert set(classes) == set(packed.values())
    assert {name: packed[status] for name, status in classes.items()} == {name: name for name in classes}


#: The saves of each case that Python makes, by the engine's name for the reason.
KEPT = {
    "values_by_hand": {ARGS: 1},  # the hash of an older state
    "values_new": {},
    "values_changed": {ARGS: 3},  # a replacement in no field, one in another field, and an entry that replaces one and leaves
    "values_many_versions": {ARGS: 1},  # the oldest version is gone
    "values_refused": {ARGS: 18},
    "values_governed": {"governance": 2},
    "statuses_by_hand": {ARGS: 1},
    "statuses_new": {},
    "statuses_changed": {ARGS: 1},  # a deprecation without a replacement
    "statuses_many_versions": {ARGS: 1},
    "statuses_refused": {ARGS: 17},
}


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("cases", [
    ("values_by_hand", "values_refused"), ("values_new", "values_governed"), ("values_changed", "values_many_versions"),
    ("statuses_by_hand", "statuses_refused"), ("statuses_new",), ("statuses_changed", "statuses_many_versions")], ids="+".join)
def test_a_save_stores_and_answers_what_python_does(
    cases: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    named = [part for case in cases for part in ("--case", f"schema_memory/{case}")]
    code = cli.main(["--candidate", "served", *named, "--layout", layout, "--out", str(tmp_path)])
    assert code == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    told = "Python: schema_memory "
    made = board["layouts"][layout]["commits"]
    assert made["core"] > 0
    kept: dict[str, int] = {}
    for case in cases:
        for reason, count in KEPT[case].items():
            kept[f"{told}{reason}"] = kept.get(f"{told}{reason}", 0) + count
    assert {reason: count for reason, count in made.items() if reason.startswith(told)} == kept
    # Each save tells the readers of the overlay and of the names of Entities to read again, and a recall right after the
    # first status finds that its page is not current, until the restore takes the status away.
    steps = [step for file in tmp_path.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
    ours = [step for step in steps if step["tool"] == "manage_memory" and step["python_made"] is None]
    assert ours
    for step in ours:
        keys = {address.key for address in step["changed"] if address.table == "store_meta"}
        assert {(rederive.OVERLAY_REVISION,), (name_mention_pass.ENTITY_NAMES,)} <= keys, step["at"]
    recalls = {step["at"][1]: '"current": false' in json.dumps(step["reply"]) for step in steps
               if tuple(step["at"])[0] == "schema_memory/statuses_new" and step["tool"] == "recall_context"}
    if "statuses_new" in cases:
        assert {at: recalls[at] for at in (2, 6, 23, 28)} == {2: False, 6: True, 23: False, 28: True}


def _asked(service, tool: str, **arguments: Any) -> dict[str, Any]:  # noqa: F811
    reply = service.mcp(tool, arguments, service.owner)
    assert "error" not in reply, (reply, service.tail())
    return reply


def _registry(service, operation: str, subject: str, **arguments: Any) -> dict[str, Any]:  # noqa: F811
    tool = "inspect_memory" if operation == "inspect" else "manage_memory"
    return _asked(service, tool, operation=f"schema.{operation}", arguments={"subject": subject, **arguments})


def _saved(service, subject: str, proposal: dict[str, Any]) -> dict[str, int]:  # noqa: F811
    before = _writers(service, "schema_memory")
    _registry(service, "save", subject, proposal=proposal, why="An invented word.",
              expected_hash=_registry(service, "inspect", subject)["content_hash"])
    return dict(_writers(service, "schema_memory") - before)


@needs_engine
def test_a_policy_that_comes_between_gives_the_save_to_python(service) -> None:  # noqa: F811
    """Catches an entry that the core stores under a policy that does not stand any more, and one that is then lost."""
    _on_core(service, service.pages[0])
    assert _saved(service, STATUSES, _status(label="In review")) == {"core": 1}
    assert _saved(service, VALUES, _VALUE) == {"core": 1}
    (service.root / "fault").write_text("policy")
    assert _saved(service, VALUES, _SPRING) == {"conflict": 1}
    assert {"status.lent-out", "horizon.spring"} <= {entry["key"] for entry in _registry(service, "inspect", VALUES, limit=200)["entries"]}
    assert "in-review" in {entry["key"] for entry in _registry(service, "inspect", STATUSES, limit=200)["entries"]}


@pytest.mark.parametrize("subject", SUBJECTS)
def test_a_night_draws_other_saves_each_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, subject: str) -> None:
    """Fifty cases of one seed, on a store with no entry of its own and on one that has some."""
    def drawing(own: list[str]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        draw = object.__new__(drawn._Draw)  # noqa: SLF001
        draw._store, draw._chance, draw._turns, draw._made = tmp_path, drawn.random.Random(3), drawn.Counter(), {}  # noqa: SLF001
        monkeypatch.setattr(draw, "_own_entries", lambda _subject: own)
        kind = draw.planning_value_saved if subject == VALUES else draw.status_saved
        return [tuple(kind(number)) for number in range(1000, 1050)]

    for own in ([], ["one", "other"]):
        cases = drawing(own)
        assert cases == drawing(own)
        assert len({json.dumps(case) for case in cases}) == len(cases)
        proposals = []
        for propose, save in cases:
            asked = save["arguments"]["arguments"]
            assert propose["arguments"]["operation"], save["arguments"]["operation"] == ("schema.preview", "schema.save")
            assert asked["proposal"] == propose["arguments"]["arguments"]["proposal"]
            proposals.append(asked["proposal"]["upsert"])
        before: set[str] = set(own)
        for turn, upsert in enumerate(proposals):
            assert (set(upsert) <= before) == (turn % 3 == 2), upsert
            before |= set(upsert)
    assert drawn._ROUND[drawn._Draw.planning_value_saved] == drawn._ROUND[drawn._Draw.status_saved] == 1  # noqa: SLF001


OWN_VALUES = {"horizon.spring": {"label": "Spring"}, "status.lent-out": {"attributes": {"class": "open", "awaits": True}}}
OWN_STATUSES = {"shelved": {"label": "Shelved book", "attributes": {"class": "retired"}}}


@needs_engine
@pytest.mark.parametrize("has_own", [False, True], ids=["bare", "with_own_entries"])
def test_the_engine_makes_the_drawn_saves(tmp_path: Path, has_own: bool) -> None:
    """The saves of a night, each kind six times, by the rows that each one touched and by whole images of the vault.

    The drawer finds no note in the fixture whose knowledge folder is the root."""
    built, layout = tmp_path / "built", fixtures.NESTED
    cli._child(["--work", str(built), "--build", OPEN, "--layout", layout], tmp_path / "build.log", "0")  # noqa: SLF001
    vault, state = built / "vault", built / "state"
    draw = drawn._Draw(cli._copy_store(vault, state), 7)  # noqa: SLF001
    lines, number = [], 1000

    def add(steps: list[dict[str, Any]]) -> None:
        lines.append(json.dumps({"id": f"{steps[-1]['tool']}/{number + len(lines)}", "steps": steps}))

    if has_own:
        for subject, entries in ((VALUES, OWN_VALUES), (STATUSES, OWN_STATUSES)):
            for key, row in entries.items():
                proposal = {"upsert": {key: row}}
                add([drawn._step("inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": subject}}, drawn.READ),  # noqa: SLF001
                     drawn._step("manage_memory", {"operation": "schema.save", "arguments": {  # noqa: SLF001
                         "subject": subject, "proposal": proposal, "why": "An invented word.",
                         "expected_hash": drawn._reply(0, "content_hash")}}, drawn.READ)])  # noqa: SLF001
        draw._own_entries = lambda subject: sorted(OWN_VALUES if subject == VALUES else OWN_STATUSES)  # noqa: SLF001
    for turn in range(12):
        add((draw.status_saved if turn % 2 else draw.planning_value_saved)(number + len(lines)))
    file = tmp_path / "cases.jsonl"
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    run = cli.run_copy(["--saves", str(file)], vault, state, tmp_path, check=True, layout=layout, candidate=cli.SERVED)

    saves = [step for step in run.steps if step.at != OPENING and step.tool == "manage_memory"]
    assert not run.broken and len(saves) == len(lines), run.broken
    assert [(step.at, step.diffs) for step in run.steps if step.diffs] == []
    assert [(step.at, step.python_made) for step in saves if step.python_made is not None] == []


def test_a_drawer_finds_the_entries_that_a_store_has(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlite3

    store = tmp_path / "store.sqlite"
    with sqlite3.connect(store) as conn:
        conn.execute("CREATE TABLE store_pages (path TEXT, body BLOB)")
        conn.execute("INSERT INTO store_pages VALUES (?, ?)", (
            "Shed/_Schema/statuses.yaml", yaml.safe_dump({"schema_version": 1, "entries": {**OWN_STATUSES, "faded": {"status": "deprecated"}}}).encode()))
    conn.close()
    monkeypatch.setattr(drawn, "reader", sqlite3.connect)
    draw = object.__new__(drawn._Draw)  # noqa: SLF001
    draw._store = store  # noqa: SLF001
    assert (draw._own_entries(STATUSES), draw._own_entries(VALUES)) == (["shelved"], [])  # noqa: SLF001
