"""The engine saves and restores a registry whose shipped entries are fixed as Python does, and answers a proposal alike.

The first tests run the cases of `write_conformance` in twins, as `test_served_saves.py` does. The engine's twin asks it for
each save as the service does: the command takes the vault's boundary in its leaf (`writer_lease.LeaseManager.invoke`).

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_schema_saves.py``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent.parent / "benchmarks"))

from test_managed_collections_migration import coordinator_url  # noqa: E402, F401
from test_note_plans import binary  # noqa: E402, F401
from test_read_page_parity import vault_root  # noqa: E402, F401
from write_conformance import cli, served  # noqa: E402

from evermatter import registry_history, save_state_rows, save_state_schema  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402
from evermatter.governance.principal import owner_principal, request_scope  # noqa: E402
from evermatter.vocabulary import contract, registry, registry_specs  # noqa: E402

COMMAND = "schema_memory"
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
pytestmark = pytest.mark.timeout(1500)


#: The saves of each case that Python makes, by the engine's name for the reason.
KEPT = {
    "forms": {"args_unported": 1},  # a chain of replacements that ends in no active entry
    "providers": {"args_unported": 1},  # a field that the registry does not take
    "units": {"args_unported": 4},  # Python judges a new unit, the aliases that its check reads, and a unit that comes back
    "names": {"args_unported": 3},  # and a new pattern, and the description that its check reads
    "alike": {"args_unported": 1},  # the hash of an older state
    "many_versions": {"args_unported": 1},  # the oldest version is gone
    "refused": {"args_unported": 8},
    "meanwhile_page": {},
    "governed": {"governance": 1},
}


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("cases", [("forms", "alike", "refused"), ("providers", "units", "names"),
                                   ("many_versions", "meanwhile_page", "governed")], ids="+".join)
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
    kept: dict[str, int] = {}
    for case in cases:
        for reason, count in KEPT[case].items():
            kept[f"Python: {COMMAND} {reason}"] = kept.get(f"Python: {COMMAND} {reason}", 0) + count
    assert made == kept
    assert by_core > 0


FORMS, PROVIDERS, UNITS, NAMES = "document-forms", "sync-providers", "measurement-units", "capture-date-name-formats"
#: What YAML 1.1 reads as something else than text, what a dump quotes or escapes, and what it folds.
TRAPS = (
    "on", "No", "y", "~", "null", "1_000", "0o17", "017", "0x1F", "1e3", "1.0e+3", ".5", "-.inf", ".NaN", "12:30:45", "=",
    "<<", "2026-03-06", "2026-03-06 07:08:09", "- plank", "? knot", "# rope", "rope # knot", "sail: blue", "sail:", "'oar'",
    '"oar"', "it's", "{a: b}", "[a, b]", "&anchor", "*anchor", "!tag", "%tag", "@pier", "`pier`", "|", ">", "--- a", "...",
    "tab\there", "two\nlines", "two\n\nlines\n\nmore", "a\u0085b", "a\u2028b", "a\u00a0b", "h\u00f6fen 港口", "\U0001f6a2 ship",
    "\ufeffmark", "back\\slash", "bell\u0007", "a " * 60 + "end", "word" * 40, "long line: " + "it's a pier, " * 12,
    "two  spaces " * 14, ("fold here " * 9 + "\n") * 3 + "last",
)
#: The renderer does not prove that it writes this line end as Python does.
REFUSED = {"a\u0085b": "edge_check"}
#: An overlay that a person wrote: comments, line ends of another system, another order, and a date that is text.
WRITTEN = """# The forms of our own.
entries:
  tide-table:
    label: "Tide table"
    aliases: ['tides', "2026-03-06"]
    description: >-
      a table
      of tides
  "old-chart":
    status: deprecated
    replaced_by: tide-table
    label: Old chart
schema_version: 1
""".replace("\n", "\r\n")
PIERS = """schema_version: 1
entries:
  pier-sync: {label: Pier sync, attributes: {value: .pier-sync/ID, evidence: root-entry}, status: active}
"""
CASKS = """schema_version: 1
entries:
  herring-cask:
    attributes: {symbol: hcask, quantity: volume, factor: 3/25, offset: '0'}
    label: Herring cask
"""


def _upsert(key: str, **row: Any) -> dict[str, Any]:
    return {"upsert": {key: row}}


#: Each proposal with its registry and the overlay that it meets, and the reason of one that Python answers.
PROPOSALS: list[tuple[str, str | None, Any, str | None]] = [
    *((FORMS, None, _upsert("knot-list", label="Knot list", description=trap), REFUSED.get(trap)) for trap in TRAPS),
    *((FORMS, WRITTEN, _upsert("tide-table", aliases=[trap, "tides", "Mooring"]), REFUSED.get(trap)) for trap in TRAPS),
    (FORMS, None, _upsert("knot-list"), None),
    (FORMS, None, _upsert("knot-list", label=" Knot list ", status="active", description=None), None),
    (FORMS, None, _upsert("excerpted", label="Abstract", aliases=["Full  Text", "excerpt"]), None),
    (FORMS, None, _upsert("excerpts", label="Exzerpt"), None),
    (FORMS, WRITTEN, _upsert("tide-tables"), None),
    (FORMS, WRITTEN, {"alias": {"tide-table": ["Old chart", "tide table"]}}, None),
    (FORMS, WRITTEN, {"deprecate": {"tide-table": "excerpt"}}, None),
    (FORMS, WRITTEN, {"deprecate": {"tide-table": None}}, "args_unported"),  # the old chart then leads nowhere
    (FORMS, WRITTEN, {"deprecate": {"old-chart": "tide-table"}}, None),
    (FORMS, WRITTEN, {"remove": ["old-chart"]}, None),
    (FORMS, WRITTEN, {"remove": ["old-chart"], "upsert": {"net-plan": {}}, "alias": {"tide-table": ["ebb"]}}, None),
    (FORMS, WRITTEN, _upsert("old-chart", status="active"), "args_unported"),
    (FORMS, WRITTEN, _upsert("old-chart", description="An invented chart."), None),
    (FORMS, None, {"remove": ["excerpt"]}, "args_unported"),
    (FORMS, None, {"remove": ["net-plan"]}, "args_unported"),
    (FORMS, None, {"upsert": {}}, None),
    (FORMS, None, {}, "args_unported"),
    (FORMS, None, {"rename": {"a": "b"}}, "args_unported"),
    (FORMS, None, ["net-plan"], "args_unported"),
    (FORMS, None, _upsert("Net plan"), "args_unported"),
    (FORMS, None, _upsert("n" * 65), "args_unported"),
    (FORMS, None, _upsert("excerpt", label="Part"), "args_unported"),
    (FORMS, None, _upsert("net-plan", colour="red"), "args_unported"),
    (FORMS, None, _upsert("net-plan", label=5), "args_unported"),
    (FORMS, None, _upsert("net-plan", attributes={"holds_work_text": True}), "args_unported"),
    (FORMS, None, {"upsert": {"sail-plan": {}, "net-plan": {}}}, "args_unported"),
    (FORMS, "entries: {a: {}}\n", _upsert("net-plan"), "page_unported"),
    (FORMS, "schema_version: 1\nentries: {excerpt: {}}\n", _upsert("net-plan"), "page_unported"),
    *((PROVIDERS, PIERS, _upsert("quay-sync", label="Quay", attributes={"value": value, "evidence": "root-file"}), reason)
      for value, reason in [("on", None), ("1_000", None), (".quay/a b", None), ("quay: x", None), ("höfen", None),
                            ("/quay", "args_unported"), ("../quay", "args_unported"), ("", "args_unported"),
                            ("quay//a", "args_unported"), ("a" * 300, "args_unported"), (7, "args_unported")]),
    (PROVIDERS, None, _upsert("quay-sync", attributes={"value": "q", "evidence": "a-guess"}), "args_unported"),
    (PROVIDERS, None, _upsert("quay-sync", attributes={"value": "q"}), "args_unported"),
    (PROVIDERS, PIERS, _upsert("pier-sync", attributes={"value": "other"}), "args_unported"),
    (PROVIDERS, PIERS, _upsert("pier-sync", attributes={"value": ".pier-sync/ID"}, label="Pier"), None),
    (PROVIDERS, PIERS, {"alias": {"pier-sync": ["pier"]}}, "args_unported"),
    (UNITS, CASKS, _upsert("herring-cask", description="1e3"), None),
    (UNITS, CASKS, {"remove": ["herring-cask"]}, None),
    (UNITS, CASKS, _upsert("herring-cask", label="Cask"), "args_unported"),
    (UNITS, None, _upsert("sprat-cask"), "args_unported"),
    (NAMES, None, _upsert("buoy-camera", description="A camera."), "args_unported"),
    ("sensitivity-classes", None, _upsert("dock-notes", label="Dock notes"), "args_unported"),
    ("entity-types", None, _upsert("sluice", description="A gate in a canal."), "args_unported"),
]


@pytest.fixture
def owner() -> Iterator[None]:
    with request_scope(owner_principal(surface="mcp")):
        yield


def _proposed(root: Path, name: str, proposal: Any) -> dict[str, Any]:
    """Python's answer to the proposal, and the text that its save would write."""
    spec = registry_specs()[name]
    snapshot = registry.load(spec, root)
    text = spec.adapter.render(registry.apply_delta(spec, snapshot, proposal)[0])
    return {"answer": contract.propose(root, spec, proposal), "text": text}


def _frame(root: Path, inputs: dict[str, Any], name: str, operation: str = "schema.preview", **arguments: Any) -> dict[str, Any]:
    call = {"operation": operation, "arguments": {"subject": name, **arguments}}
    page = registry_specs()[name].overlay(root)
    # A frame carries its text as it is. `read_text` would make every line end the same.
    text = page.read_bytes().decode("utf-8") if page.exists() else None
    return {"args": call, "page": page.relative_to(root).as_posix(), "text": text,
            "state": {"inputs": inputs, "schema": save_state_schema.state(root, call)}, "given": {
                "at_ns": 1_772_787_600_000_000_000, "day": "2026-03-06", "release": "0", "audience": "o", "surface": "mcp",
                "request_id": "r", "receipt_id": None, "idempotency_key": None, "ids": ["0" * 32], "turn_ns": None}}


def _kept(root: Path, inputs: dict[str, Any], back: dict[str, Any], text: str) -> dict[str, Any]:
    """The call that restores the version of the forms with this text."""
    version = registry_history.history_dir(root, registry_specs()[FORMS].stem) / f"{back['version']}.yaml"
    held = f"{registry_history._HEADER_PREFIX}{{}}\n{text}"  # noqa: SLF001
    return {**_frame(root, inputs, FORMS, "schema.restore", **back), "kept": {version.relative_to(root).as_posix(): held}}


def _made(binary: str, folder: Path, calls: list[dict[str, Any]]) -> list[dict[str, Any]]:  # noqa: F811
    """What the engine makes of the calls (`src/schema/proof.rs`)."""
    (folder / "calls.json").write_text(json.dumps(calls), encoding="utf-8")
    subprocess.run(  # noqa: S603
        [binary, "--ignored", "--exact", "schema::proof::answer_the_proposals"], check=True, timeout=120,
        env={**os.environ, "EVERMATTER_SCHEMA_CALLS": str(folder)})
    return json.loads((folder / "made.json").read_text(encoding="utf-8"))


@pytest.fixture
def inputs(vault_root) -> dict[str, Any]:  # noqa: F811
    with closing(sqlite3.connect(f"{connection.store_path(vault_root).as_uri()}?mode=ro", uri=True)) as conn:
        return save_state_rows.state(vault_root, conn)


def test_a_proposal_is_answered_as_python_answers_it(binary, inputs, owner, tmp_path):  # noqa: F811
    """Python answers a proposal at the read door, which asks no save of the engine. So this compares the two directly,
    over overlays that no save of the service would leave, with the text that a save of the same proposal writes."""
    roots = {}
    for at, text in enumerate({text for _name, text, _proposal, _reason in PROPOSALS if text}):
        roots[text] = tmp_path / f"written-{at}"
    roots[None] = tmp_path / "bare"
    calls = []
    for name, text, proposal, _reason in PROPOSALS:
        overlay = registry_specs()[name].overlay(roots[text])
        overlay.parent.mkdir(parents=True, exist_ok=True)
        if text:
            overlay.write_bytes(text.encode())
        calls.append(_frame(roots[text], inputs, name, proposal=proposal))
    made = _made(binary, tmp_path, calls)
    wrong = []
    for (name, text, proposal, reason), ours in zip(PROPOSALS, made, strict=True):
        theirs = {"refused": reason} if reason else _proposed(roots[text], name, proposal)
        # Text, since two objects are equal whose fields are in another order.
        if json.dumps(ours, ensure_ascii=False) != json.dumps(theirs, ensure_ascii=False):
            wrong.append((name, proposal, theirs, ours))
    assert not wrong, "\n\n".join(f"{name} {proposal}\npython {theirs}\nengine {ours}" for name, proposal, theirs, ours in wrong)


def test_the_engine_gives_back_what_only_python_judges(binary, inputs, owner, tmp_path):  # noqa: F811
    root = tmp_path / "bare"
    overlay = registry_specs()[FORMS].overlay(root)
    overlay.parent.mkdir(parents=True)
    overlay.write_bytes(WRITTEN.encode())
    save = {"proposal": _upsert("net-plan"), "why": "An invented net.",
            "expected_hash": registry.load(registry_specs()[FORMS], root).content_hash}
    back = {"version": "20260306T090000000000Z-00000000", "why": save["why"], "expected_hash": save["expected_hash"]}
    asked: list[tuple[str, dict[str, Any], str]] = [
        *(("schema.save", {**save, name: value}, "args_unported") for name, value in [
            ("review", {"net-plan": "distinct"}), ("registry_scope", "harbor"), ("_promotion", {"key": "net-plan"}),
            ("vocabulary_ref", "a"), ("vocabulary_fingerprint", "b"), ("why", " "), ("why", None),
            ("expected_hash", "none"), ("expected_hash", None), ("version", back["version"])]),
        ("schema.restore", {**back, "proposal": save["proposal"]}, "args_unported"),
        ("schema.restore", {**back, "version": "../document-forms"}, "args_unported"),
        ("schema.inspect", {}, "args_unported"),
    ]
    calls = [_frame(root, inputs, FORMS, operation, **arguments) for operation, arguments, _reason in asked]
    good = _frame(root, inputs, FORMS, proposal=save["proposal"])
    stated = good["state"]["schema"]
    for change, reason in [
        # The engine reads another overlay than the door did, then one that the two read unlike each other.
        ({**good, "text": good["text"] + "# more\n"}, "conflict"),
        ({**good, "state": {**good["state"], "schema": {**stated, "registry": {**stated["registry"], "digest": "0"}}}}, "page_unported"),
        ({**good, "state": {**good["state"], "schema": {**stated, "registry": {**stated["registry"], "is_clean": False}}}}, "page_unported"),
        ({**good, "state": {**good["state"], "schema": {"is_open": False, "registry": None}}}, "governance"),
        # The version that a person wrote. One that a save wrote passes every check, and stops at the log, which this store lacks.
        (_kept(root, inputs, back, WRITTEN), "page_unported"),
        (_kept(root, inputs, back, _proposed(root, FORMS, save["proposal"])["text"]), "vault_layout"),
    ]:
        calls.append(change)
        asked.append(("changed", {}, reason))
    made = _made(binary, tmp_path, [*calls, good])
    assert set(made.pop()) == {"answer", "text"}
    assert made == [{"refused": reason} for _operation, _arguments, reason in asked]


def test_the_save_that_passes_the_limit_of_a_registry_goes_back(binary, inputs, owner, tmp_path):  # noqa: F811
    """Catches a registry that the engine fills past its limit: Python then refuses every later save of it."""
    spec, proposal = registry_specs()[FORMS], _upsert("tide-table")
    calls, proposed = [], []
    for count in (spec.cap - 1, spec.cap):
        overlay = spec.overlay(root := tmp_path / f"holds-{count}")
        overlay.parent.mkdir(parents=True)
        rows = "".join(f"  plan-{number}: {{label: Plan {number}}}\n" for number in range(count))
        overlay.write_text(f"schema_version: 1\nentries:\n{rows}", encoding="utf-8")
        calls.append(_frame(root, inputs, FORMS, proposal=proposal))
        proposed.append(_proposed(root, FORMS, proposal))
    fits, passes = _made(binary, tmp_path, calls)
    assert fits == proposed[0]
    assert [answer["answer"]["valid"] for answer in proposed] == [True, False]
    assert passes == {"refused": "args_unported"}


def test_only_a_registry_with_fixed_entries_is_stated(owner, tmp_path):
    def is_stated(name: str) -> bool:
        return save_state_schema.state(tmp_path, {"arguments": {"subject": name}})["registry"] is not None

    assert {name for name in registry_specs() if is_stated(name)} == {FORMS, PROVIDERS, UNITS, NAMES}
