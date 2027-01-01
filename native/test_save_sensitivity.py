"""The sensitivity classes of a new note and of a recap: what the engine saves, and what it leaves to Python by name.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_save_sensitivity.py``.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest
from read_door_service import Service
from test_collection_store_s1_gate import _until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_door_service import store_mode_service
from test_read_engine import built_engine  # noqa: F401
from test_save_route import ON, _made, _telling_writers, open_every_command, service  # noqa: F401
from test_save_state import Door, door  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_served import stored  # noqa: F401
from write_conformance import cli, served
from write_conformance.cases_sensitivity import CASES

from evermatter import save_audit, save_state_classes, sensitivity_classes
from evermatter.governance import policy

pytestmark = [
    pytest.mark.timeout(1500),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]

_SAVES = ("create_note", "edit_note", "save_episode")
#: Why the engine left the saves of each case to Python, in their order, and None for a save of its own.
_WRITERS: dict[str, list[str | None]] = {
    "sensitivity/note_none": [None] * 3,
    "sensitivity/recap_none": [None] * 6,
    "sensitivity/note_classes": [None] * 5,
    # The class of the second page also goes to the first one, whose link has waited for it, and to the third one.
    # The engine takes it to the first one in the same save, and leaves a new note that cites a page with a class to Python.
    "sensitivity/note_cited": [None, None, "class_scope", None],
    "sensitivity/page_marked": [None, "lineage_owed", None, "lineage_owed", None],
    # The core makes the removal too. A removal leaves the counts of the index pages to the next save, which is Python's.
    "sensitivity/page_removed": [None, None, None, "vault_layout", None, None, None],
    "sensitivity/note_unknown": ["args_unported", "args_unported", None],
    # A turn that declares other classes than the page has, or one that nobody knows, is Python's to refuse.
    "sensitivity/recap_classes": [*[None] * 4, *["args_unported"] * 2, *[None] * 3, *["args_unported"] * 2],
    "sensitivity/own_and_retired": ["args_unported", *[None] * 3, *["args_unported"] * 3, *[None] * 2],
    "sensitivity/policy_without_class": ["vault_layout", "vault_layout", None, None, "args_unported"],
    # The recap is in the caller's ledger at once, where Python first waits for the classes of its page.
    "sensitivity/policy_with_class": [*["vault_layout"] * 3, *["class_scope"] * 3],
}


def _board(tmp_path: Path, capsys: pytest.CaptureFixture[str], *chosen: str) -> dict:
    assert cli.main(["--candidate", "served", *chosen, "--out", str(tmp_path)]) == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    return board


@pytest.mark.parametrize("layout", ["root", "nested"])
def test_each_save_with_a_class_is_as_python_makes_it_or_is_pythons(
    layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """A header, a row or an answer that hides a class, and a save that comes back for another reason than it should."""
    board = _board(tmp_path, capsys, "--command", "sensitivity", "--layout", layout)
    left = {step: said.partition(": ")[2] for said, steps in board["uncompared_reasons"].items() for step in steps}
    ending = " nested" if layout == "nested" else ""
    writers = {
        case.id: [left.get(f"{case.id}#{number}{ending}") for number, step in enumerate(case.steps)
                  if step.tool in (*_SAVES, "manage_memory")]
        for case in CASES
    }
    assert writers == _WRITERS

    audits = {name.rpartition(" ")[2]: audit for name, audit in board["audits"].items()}
    made = sum(writer is None for of_case in _WRITERS.values() for writer in of_case)
    assert sum(sum(audit["saves"].values()) for audit in audits.values()) == board["layouts"][layout]["commits"]["core"] == made
    assert [audit["saves_unread"] for audit in audits.values()] == [{}, {}]
    for audit in audits.values():
        said = audit["state"] in save_audit.SOUND, audit["scope_basis"], audit["python"]["rows"]["different"]
        assert said == (True, None, 0), audit["examples"]
    assert all(audits["open"]["commands"][command]["rows"]["checked"] for command in _SAVES)
    assert audits["governed"]["commands"]["save_episode"]["text"]["checked"] > 0


def test_the_scope_rows_of_a_recap_in_a_governed_vault_are_the_ones_that_python_derives(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """A recap whose scopes the engine gets wrong."""
    (audit,) = _board(tmp_path, capsys, "--case", "sensitivity/policy_without_class", "--layout", "root")["audits"].values()
    assert (audit["state"] in save_audit.SOUND, audit["saves"]) == (True, {"save_episode": 2}), audit["examples"]
    assert audit["commands"]["save_episode"]["rows"]["checked"] > 0


def test_a_recap_is_stated_no_classes_once_the_vault_has_a_policy(door: Door) -> None:  # noqa: F811
    """The rules of classes that were read before the owner added a policy: the engine would save under them, with the
    answer that every client reads the page."""
    found = [door.now("source")["classes"]]

    def stands() -> bool:
        """Whether nothing else has the rules read again: that would hide a policy that has not."""
        found.append(door.now("source")["classes"])
        return found[-1] is found[-2] is not None

    _until(stands, seconds=30)
    assert found[-1] == save_state_classes.state(door.root)
    scope = policy.governance_root(door.root) / "scopes/quay-ledgers.yaml"
    scope.parent.mkdir(parents=True, exist_ok=True)
    scope.write_text('governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FE0\nname: Quay ledgers\npaths: ["Quay ledgers/**"]\n')
    assert door.now("source")["classes"] is None


def test_the_state_of_a_vault_with_a_policy_says_nothing_of_its_classes_and_names_no_scope(tmp_path: Path) -> None:
    """An answer that nothing restricts a page of a vault whose policy may restrict it, and a scope that a caller who
    may not know it reads in a refusal or a log line."""
    vault = tmp_path / "vault"  # noqa: F811
    (vault / "Knowledge Base").mkdir(parents=True)
    stated = save_state_classes.state(vault)
    assert stated is not None
    assert json.loads(stated["unclassified"]) == sensitivity_classes.report(
        vault, sensitivity_classes.Classification(), rel_path=None)

    scope = policy.governance_root(vault) / "scopes/quay-ledgers.yaml"
    scope.parent.mkdir(parents=True)
    # Even one that selects no class: the answer then says what the caller may read of that page.
    for selector in ('paths: ["Quay ledgers/**"]', "sensitivity: [financial]", "sensitivity: [", "no scope at all"):
        scope.write_text(f"governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FE0\nname: Quay ledgers\n{selector}\n")
        assert save_state_classes.state(vault) is None, selector


def test_the_owner_of_a_page_with_a_class_is_told_its_class(service) -> None:  # noqa: F811
    """The owner of a private recap who reads that it has no class, in the answer that the service finishes for the core."""
    def turn(number: int, **more: object) -> dict:
        reply = service.mcp("save_episode", {
            "subject": "Keel doctor round", "summary": f"Went through the invented bills, round {number}",
            "worked_on": [f"Read bill {number}"], **more,
        }, service.owner)
        assert "error" not in reply, (reply, service.tail())
        return reply

    def by_core(number: int, **more: object) -> dict | None:
        """The answer of a save of the core. The first ones after a start may be Python's, or wait in the queue."""
        before = _made(service, "save_episode")["core"]
        reply = turn(number, **more)
        return reply if _made(service, "save_episode")["core"] > before and "episode" in reply else None

    service.running(**ON)
    told: list[dict] = []
    with _telling_writers(service, "save_episode"):
        service.until(lambda: told.append(by_core(len(told), sensitivity=["Health"])) or told[-1], 120)
    first = told[-1]
    later = by_core(1000, episode=first["episode"])
    assert later, service.tail()
    for reply in (first, later):
        assert (reply["sensitivity"]["classes"], reply["sensitivity"]["basis"]) == (["health"], "declared")


#: In the worker, the owner adds a policy while the core holds the store for a save: once the file ``arrives`` is there,
#: and right before the core is told which policy stands. A core that first asks for the place of a page has not got there.
_ARRIVES = """
import os
from pathlib import Path
from evermatter import save_protocol
from evermatter.governance import policy

confirmed = save_protocol._confirmed

def arriving(question, confirm, place):
    arrives = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("arrives")
    if arrives.exists():
        scope = policy.governance_root(Path(os.environ["EVERMATTER_VAULT_PATH"])) / "scopes/oar-ledgers.yaml"
        scope.parent.mkdir(parents=True, exist_ok=True)
        scope.write_text(arrives.read_text())
        arrives.unlink()
    return confirmed(question, confirm, place)

save_protocol._confirmed = arriving
"""


@pytest.fixture
def own_service(tmp_path: Path, built_engine) -> Iterator[Service]:  # noqa: F811
    """A service with a vault of its own, since the policy that a test leaves in one changes who makes the later saves."""
    with store_mode_service(tmp_path / "cell", built_engine) as found:
        open_every_command(found)
        yield found


def test_a_policy_that_comes_after_the_state_was_read_is_never_answered_as_none(own_service: Service) -> None:
    """A page that the engine saves with the answer that governance is off, though the owner has just added a policy."""
    packages = next((own_service.root / "release").glob("lib/python*/site-packages"))
    (packages / "policy_arrives.py").write_text(_ARRIVES)
    (packages / "z_policy_arrives.pth").write_text(
        "import os, sys; 'EVERMATTER_LOG_DIR' in os.environ and __import__('policy_arrives')\n")

    def save(title: str, classes: list[str]) -> dict:
        reply = own_service.mcp("create_note", {
            "title": title, "type": "insight", "content": "Two oars.\n\n## Observations\n- [finding] Two oars are left #harbor",
            "sensitivity": classes, "unlinked_reason": "An invented note stands alone.",
        }, own_service.owner)
        assert "error" not in reply, (reply, own_service.tail())
        return reply

    def core_saved() -> bool:
        before = _made(own_service, "create_note")["core"]
        save(f"Oar count number {sum(_made(own_service, 'create_note').values())}", [])
        return _made(own_service, "create_note")["core"] > before

    own_service.running(**ON)
    own_service.owner = own_service.token()
    with _telling_writers(own_service, "create_note"):
        own_service.until(core_saved, 120)
    before = _made(own_service, "create_note")
    (own_service.root / "arrives").write_text(
        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FE1\nname: Oar ledgers\nsensitivity: [health]\n")
    save("Oar count after the policy", [])
    # A save that waits in the queue is counted once it is made.
    own_service.until(lambda: _made(own_service, "create_note") != before, 60)
    assert _made(own_service, "create_note") - before == Counter({"conflict": 1})
    save("Oar doctor bill", ["health"])
    own_service.until(lambda: sum((_made(own_service, "create_note") - before).values()) > 1, 60)
    assert _made(own_service, "create_note") - before == Counter({"conflict": 1, "vault_layout": 1})

    def stored() -> bool:  # noqa: F811 - it is counted when the core hands it back, and Python then makes it
        page = own_service.mcp("read_page", {"page": "Oar doctor bill"}, own_service.owner)
        return page.get("frontmatter", {}).get("sensitivity") == ["health"]

    own_service.until(stored, 60)
