"""Saves of notes in a vault whose own relation takes the name of a shipped one, with the engine and without it.

Python warns of such a relation at each save and saves. The engine has to make these saves too, with the same warning in
its answer. Where a text says the hidden name, both read the vault's own relation there. A link that a call gives under
that name is Python's. An error in the registry sends every save back, and Python refuses it.

Each save is served twice from copies of one small vault, by Python and by Python's door with the engine behind it
(`write_conformance`, candidate `served`), in both layouts.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest native/test_shadowed_relation.py``. Run as a program, the file is the
child that serves the cases.
"""

from __future__ import annotations

import os
import pickle
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "benchmarks"), str(HERE)]

SERVES = "EVERMATTER_READ_ENGINE_BINARY"
WHY = "An invented page that stands alone."
TIDE, MEMO, LEDGER = "Harbor tide log", "Dockside memo", "Sail loft ledger"
OVERLAY = "_Schema/relation-registry.yaml"
SAYS = "    description: What a thing leans on\n"
#: The vault's `vault.leans_on` answers to the name of a shipped relation, which Python lets stand and warns of.
REGISTRY = f"schema_version: 1\nextensions:\n  vault.leans_on:\n    parent: supports\n{SAYS}    aliases: [depends_on]\n"
#: What Python answers to a save beside a registry whose relation has no description.
FAULT = "missing_description"
#: How long a page's file has waited. SQLite reads the machine's own clock for it, which the twins do not share.
WAITED = tuple(f"$.reply.diagnostics.operational.projection.{name}:value" for name in ("age_seconds", "note"))
UNITS = "\n\n## Observations\n- [finding] The {} is dry ^one\n"


def _put_registry(_replies: list[Any]) -> dict[str, Any]:
    """Another writer's registry, which the read that takes these arguments then follows."""
    from write_conformance import between

    from evermatter.kbdir import managed_join
    from evermatter.vault_store.write import Origin, PagePut, StoreChange, commit

    change = StoreChange(Origin.GOVERNED, "another hand", puts=(PagePut(managed_join(OVERLAY), REGISTRY.encode()),))
    between.with_writer(Path(os.environ["EVERMATTER_VAULT_PATH"]), lambda writer: commit(writer, change))
    return {"page": TIDE}


def small_vault(_layout: str = "root", *_more: Any) -> list[tuple[str, Any]]:
    """The first saves of the vault, in place of the shared fixture's many, and then its registry."""
    pages = [("create_note", {"type": "insight", "title": title, "content": f"Words of the {title}.{UNITS.format(thing)}",
                              "unlinked_reason": WHY})
             for title, thing in ((TIDE, "quay"), (MEMO, "bell"), (LEDGER, "sail"))]
    return [*pages, ("read_page", _put_registry)]


def served_cases() -> list[Any]:
    from write_conformance.cases import READ, SAVED, Case, Edit, Step
    from write_conformance.histories import ANOTHER

    def remark(note: str, text: str, expect: str = SAVED, **more: Any) -> Step:
        given = {"note": note, "category": "finding", "text": text, "unlinked_reason": WHY, "detail": "full", **more}
        return Step("add_observation", {name: value for name, value in given.items() if value is not None}, expect)

    def note(title: str, content: str, tool: str = "create_note", expect: str = SAVED, **more: Any) -> Step:
        return Step(tool, {"title": title, "content": content + UNITS.format("oar"), "detail": "full", **more}, expect)

    return [
        Case("unused", (
            remark(TIDE, "The tide was low"),
            Step("edit_note", {"note": MEMO, "action": "set_fields", "fields": {"depth": 2}, "why": "An invented change.",
                               "unlinked_reason": WHY, "detail": "full"}, SAVED),
            # Both warn of a relation, and Python has an order for the two warnings.
            note("Oar beside the tide", f"The oar lies by the [[{TIDE}]].", type="insight"),
            note("Oar for the tide", f"The oar is for the tide.\n\n## Relations\n- supports [[{TIDE}]]", type="insight"),
            note("Later dockside memo", "The bell moved.", "supersede_note", note=MEMO, why="An invented change.", unlinked_reason=WHY),
        )),
        Case("used", (
            note("Oar on the tide", f"The oar waits for the tide.\n\n## Relations\n- depends_on [[{TIDE}]]", type="insight"),
            remark("Oar on the tide", "The oar is long"),
            remark(LEDGER, "The sail waits for the tide", kind="hypothesis", unlinked_reason=None,
                   links=[{"relation": "depends_on", "page": TIDE}]),
        )),
        Case("error", (
            Step(ANOTHER, {}, READ, meanwhile=(Edit(OVERLAY, SAYS, ""),)),
            Step("read_page", {"page": TIDE}, READ),
            # The note has a link: without one Python's refusal names the missing link, also when the call gives the reason.
            note("Oar in the loft", f"The oar hangs above the [[{TIDE}]].", expect=FAULT, type="insight"),
            remark(TIDE, "The tide was high", FAULT),
        )),
    ]


@pytest.fixture(scope="module", params=["root", "nested"])
def twins(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """The steps of each twin by case and number, and how they differ."""
    if SERVES not in os.environ:
        pytest.skip(f"{SERVES} names no engine")
    from write_conformance import cli
    from write_conformance.cases import BY_ID

    out, chosen = tmp_path_factory.mktemp("shadowed"), served_cases()
    path = os.pathsep.join(str(HERE.parent / name) for name in ("src", "tests", "benchmarks", "native"))

    def run(arguments: list[str], log: Path, hash_seed: str, _seconds: int = 0) -> None:
        environment = {**os.environ, "PYTHONPATH": path, "EVERMATTER_DISABLE_EMBEDDINGS": "1", "PYTHONHASHSEED": hash_seed}
        with log.open("w", encoding="utf-8") as stream:
            done = subprocess.run([sys.executable, str(Path(__file__).resolve()), *arguments], check=False, stdout=stream,  # noqa: S603
                                  stderr=stream, timeout=900, env=environment)
        assert done.returncode == 0, log.read_text(encoding="utf-8")[-4000:]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "_child", run)
        for case in chosen:
            patch.setitem(BY_ID, case.id, case)
        found = cli.run_fixture("open", request.param, [case.id for case in chosen], cli.SERVED, out)
    assert found.broken == [], "\n".join(found.broken)
    steps = {role: {tuple(step["at"]): step for step in pickle.loads((out / f"{role}.pickle").read_bytes())["steps"]}  # noqa: S301
             for role in ("reference", "candidate")}
    told = {tuple(step.at): [f"{diff.cls} | {diff.example}" for diff in step.diffs if diff.cls not in WAITED]
            for step in found.steps}
    return {"python": steps["reference"], "engine": steps["candidate"], "told": told}


def of(twins: dict[str, Any], case: str, what: str, side: str = "engine") -> list[Any]:
    """What each step of a case has under this name."""
    return [step[what] for at, step in sorted(twins[side].items()) if at[0] == case]


def differences(twins: dict[str, Any], case: str) -> dict[int, list[str]]:
    return {at[1]: found for at, found in twins["told"].items() if at[0] == case and found}


def test_the_engine_saves_beside_a_warning_as_python_does(twins) -> None:
    """A person saves in a vault whose own relation hides a shipped one. Catches a vault that sends every save back to
    Python for that, and an answer that leaves the warning out or lists it in another place."""
    assert of(twins, "unused", "says", "python") == ["saved"] * 5
    assert of(twins, "unused", "python_made") == [None] * 5
    assert differences(twins, "unused") == {}
    contracts = [twins[side]["unused", 0]["reply"]["diagnostics"]["leaf_result"]["semantic"]["contract_result"]
                 for side in ("python", "engine")]
    assert [[found["code"] for found in contract["warnings"]] for contract in contracts] == [["core_shadowed"]] * 2


def test_a_save_that_uses_the_hidden_relation_reads_the_vaults_own(twins) -> None:
    """The name then means the vault's own relation. Catches an engine that reads the shipped one there."""
    assert of(twins, "used", "says", "python")[:2] == ["saved"] * 2
    assert of(twins, "used", "says") == of(twins, "used", "says", "python")
    *in_text, in_call = of(twins, "used", "python_made")
    assert in_text == [None] * 2 and in_call is not None
    assert differences(twins, "used") == {}


def test_a_registry_with_an_error_sends_the_save_back(twins) -> None:
    """The vault's relation loses its description, for which Python refuses a new note and a remark on a page that it saved
    before. Catches an engine that saves one of them."""
    assert of(twins, "error", "says", "python")[2:] == [FAULT] * 2
    assert of(twins, "error", "python_made")[2:] == ["registry_skew"] * 2
    assert differences(twins, "error") == {}


def main(given: list[str]) -> int:
    """A twin of the service, in a process of its own."""
    from read_conformance import fixtures
    from write_conformance import child
    from write_conformance.cases import BY_ID

    fixtures.steps = small_vault
    BY_ID.update({case.id: case for case in served_cases()})
    return child.main(given)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
