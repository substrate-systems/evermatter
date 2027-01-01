"""The engine creates an Entity page (`connections.create_entity`) as Python does, or hands the call back by name.

The harm to prevent is two pages for one thing. The service answers the cases of `write_conformance/cases_entity.py` twice,
by Python and by Python's door with the engine behind it, and every row, file, log line and reply is compared. The other
tests stop the engine at each step of its commit, and send one name twice at the same time.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_note_hub.py``.
"""

from __future__ import annotations

import json
import os
import pickle
from pathlib import Path
from typing import Any

import pytest
import test_save_chain as chain
from hard_kill import KILLED
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_commit import save_binary  # noqa: F401
from test_store_save_settling import (  # noqa: F401
    LOST_REPLY,
    Process,
    outcome,
    service,
    template,
)
from test_store_second_writer import refusal
from write_conformance import cli, planned, served
from write_conformance.cases import LAYOUTS
from write_conformance.cases_entity import CASES, made

from evermatter import save_protocol, save_route

pytestmark = pytest.mark.timeout(1500)

#: Each step of a case that the engine hands back, with the reason. It makes every other save of the cases.
BACK: dict[tuple[str, int], str] = {
    **{("refused_fields", step): "args_unported" for step in range(1, 8)},
    ("slugs", 2): "name_unresolved", ("slugs", 3): "args_unported", ("slugs", 4): "args_unported",
    **{("same_name", step): "args_unported" for step in (1, 2, 3)},
    ("namesake", 1): "answered", ("namesake", 3): "args_unported", ("namesake", 4): "answered", ("namesake", 6): "args_unported",
    ("aliases", 2): "answered", **{("aliases", step): "args_unported" for step in (3, 4, 5, 6)}, ("aliases", 11): "answered",
    ("connected", 2): "args_unported", ("connected", 3): "name_unresolved",
    ("connected", 4): "args_unported", ("connected", 5): "args_unported",
    ("hiding_text", 1): "args_unported", ("hiding_text", 2): "args_unported", ("hiding_text", 3): "page_unported",
    ("own_type", 1): "vault_layout",  # the index does not name the new folder yet
    ("meanwhile_same_name", 1): "registry_skew", ("meanwhile_same_name", 2): "registry_skew",
    ("inactive", 5): "answered",
    ("guest", 1): "not_owner",
    ("governed", 0): "governance",
}
#: So that a layout is compared in parts that can run side by side.
PARTS = [CASES[at::4] for at in range(4)]


@pytest.mark.parametrize("part", range(len(PARTS)))
@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
def test_the_service_stores_and_answers_each_case_as_python_does(
    layout: str, part: int, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a wrong row, file or answer, a second page of one name, and a call that comes back for another reason."""
    ours = [case for each in PARTS[part] for case in ("--case", each.id)]
    assert cli.main(["--candidate", "served", *ours, "--layout", layout, "--out", str(tmp_path)]) == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    assert board["layouts"][layout]["commits"]["core"] > 0
    creates = {(case.id, number) for case in PARTS[part] for number, step in enumerate(case.steps)
               if step.tool == "manage_memory" and _operation(step) == "connections.create_entity"}
    steps = [step for file in tmp_path.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
    found = {(step["at"][0].partition("/")[2], step["at"][1]): step["python_made"] for step in steps
             if tuple(step["at"][:2]) in creates}
    assert len(found) == len(creates) > 0
    assert found == {at: BACK.get(at) for at in found}


def _operation(step: Any) -> str:
    """An argument that names an earlier reply only fills in a decision, which only a new Entity takes."""
    return "connections.create_entity" if callable(step.arguments) else step.arguments["operation"]


# --- a process that dies ------------------------------------------------------------------------

NAME = "Kelp counting frame"
CALL = (*made("concept", NAME)[:2], "kelp-frame")


@pytest.fixture
def entity_dies(monkeypatch: pytest.MonkeyPatch, save_binary: str, tmp_path: Path) -> None:  # noqa: F811
    """The stand-in names a save by its public tool, and the engine knows this one by its command."""
    named = tmp_path / "engine"
    named.write_text("#!/bin/sh\n"
                     f"""sed -i 's/"command": "manage_memory"/"command": "connect_memory"/' "$EVERMATTER_SAVE_PLAN"\n"""
                     f'exec "{save_binary}" "$@"\n', encoding="utf-8")
    named.chmod(0o755)
    monkeypatch.setenv(planned.BINARY, str(named))
    for command in save_route.commands():
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")


def pages(running: Process) -> list[Any]:
    assert running.ask("settle")
    return running.ask("rows", "SELECT path FROM store_pages WHERE CAST(body AS TEXT) LIKE ?", f"%# {NAME}%")


@pytest.mark.parametrize("step", chain.PAGE_STEPS)
def test_an_entity_over_a_dead_core_is_there_once(entity_dies, service, step: str) -> None:  # noqa: F811
    """Catches a half save, a name that a dead core keeps, and a second Entity after a reply that was lost."""
    running, _restarted = service
    token = save_protocol.new_token()
    assert running.ask("core", step, token, None, *CALL) == {"died": KILLED}
    is_made = step in chain.MADE
    assert (len(pages(running)), outcome(running, token)) == (int(is_made), ["saved"] if is_made else [])
    assert refusal(reply := running.ask("call", *CALL)) in (None, LOST_REPLY), reply
    [[path]] = pages(running)
    assert outcome(running, token) in (["saved"], ["cancelled"], [])
    # Another request with the name finds the first Entity.
    assert refusal(running.ask("call", *CALL[:2], "another-key")) == "ENTITY_EXISTS"
    assert pages(running) == [[path]]
