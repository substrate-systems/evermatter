"""The engine puts a page into the bin and brings it back (`files.delete`, `files.recover`) as Python does, or hands the
call back by name.

The harms to prevent are a page that is gone and does not lie in the bin, one in the bin that nobody can bring back, and
a recovery that writes over a newer page. The service answers the cases of `write_conformance/cases_lifecycle.py` twice, by
Python and by Python's door with the engine behind it, and every row, file, log line and reply is compared. The other tests
stop the engine at each step of its commit, and end the service before the side file has its name.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_lifecycle_saves.py``.
"""

from __future__ import annotations

import json
import os
import pickle
import time
from collections import Counter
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
    sent_after_a_start,
    service,
    template,
)
from test_store_second_writer import refusal
from write_conformance import cli, planned, score, served
from write_conformance.cases import LAYOUTS, READ, SAVED
from write_conformance.cases_lifecycle import CASES

from evermatter import save_protocol, save_route
from evermatter.stored_rows import STORE, Address

pytestmark = pytest.mark.timeout(1500)

DELETE, RECOVER = "files.delete", "files.recover"
#: What the first offer of a run to the engine writes before the engine answers: from there on a way back has to count its saves.
FIRST_OFFER = Address(STORE, "store_meta", ("save_rebuild:store",))
#: So that a layout is compared in parts that can run side by side.
PARTS = [CASES[at::3] for at in range(3)]
#: Each delete and recovery that the engine hands back, with the reason, by its case and the number of its step.
BACK = {
    **dict.fromkeys([("delete_linked", 5), ("delete_linked", 6), ("delete_successor", 2), ("delete_folder", 2), ("delete_superseded", 2),
                     ("delete_unconfirmed", 1)], "args_unported"),
    # A page that began to link to this one between the look and the commit.
    ("delete_linked_meanwhile", 3): "dependents",
    # Python makes two commits of a compiled note that comes back. A page with a number for a key in its header goes at step 26 and comes back at step 28.
    **dict.fromkeys([("delete_note", 4), ("delete_headers", 26), ("delete_headers", 28), ("delete_entity", 2), ("delete_other_name", 8),
                     *(("delete_refused", number) for number in (2, 5))], "page_unported"),
    **dict.fromkeys([("recover_twice", 5), ("delete_refused", 3), ("delete_refused", 4),
                     *(("delete_other_name", number) for number in (2, 3, 4))], "name_unresolved"),
    ("delete_governed", 1): "governance",
}
#: The same where one layout alone has it, or has another reason.
BACK_IN = {
    layout: dict.fromkeys([("recover_taken", 5), ("delete_same_name", 8)], reason)
    # Where a name is one page's, Python gives the page that comes back a number. Elsewhere it refuses the taken place.
    for layout, reason in (("root", "side_file"), ("nested", "page_unported"))
}


@pytest.mark.parametrize("part", range(len(PARTS)))
@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
def test_the_service_stores_and_answers_each_case_as_python_does(
    layout: str, part: int, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a wrong row, file or answer, and a call that comes back for another reason. A call that both refuse leaves
    no row of the store and no file of the vault."""
    ours = [case for each in PARTS[part] for case in ("--case", each.id)]
    assert cli.main(["--candidate", "served", *ours, "--layout", layout, "--out", str(tmp_path)]) == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    steps = [step for file in tmp_path.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
    asked = {(step["at"][0].partition("/")[2], step["at"][1]): step for step in steps
             if step["tool"] == "manage_memory" and step["python_made"] != score.READS}
    names = {case.id.partition("/")[2] for case in PARTS[part]}
    assert {at: step["python_made"] for at, step in asked.items() if step["python_made"] is not None} == {
        at: why for at, why in {**BACK, **BACK_IN[layout]}.items() if at[0] in names}
    said = Counter(step["reply"]["user_summary"].partition(" ")[0] for step in asked.values() if step["python_made"] is None)
    assert min(said["Deleted"], said["Restored"]) > 0, said
    refused = [(at, step["changed"]) for at, step in asked.items() if step["says"] not in (SAVED, READ)]
    # Where the case has another writer in the middle of the call, the rows are that writer's.
    joined = {(case.id.partition("/")[2], number) for case in PARTS[part] for number, step in enumerate(case.steps) if step.meanwhile}
    for at, changed in refused:
        assert at in joined or not {
            address.table for address in changed if address.sink in ("store", "vault") and address != FIRST_OFFER}, at
    assert refused


# --- a process that dies ------------------------------------------------------------------------

SHED = "Shed papers"
PAGE = f"{SHED}/Kelp counting frame.md"
TEXT = "# Kelp counting frame\n\nThe invented frame has nine rows.\n"


def _call(operation: str, key: str, **arguments: Any) -> tuple[str, dict[str, Any], str]:
    return "manage_memory", {"operation": operation, "arguments": arguments}, key


@pytest.fixture
def core_dies(monkeypatch: pytest.MonkeyPatch, save_binary: str, tmp_path: Path) -> None:  # noqa: F811
    """The stand-in names a save by its public tool, and the engine knows this one by its command."""
    named = tmp_path / "engine"
    named.write_text("#!/bin/sh\n"
                     f"""sed -i 's/"command": "manage_memory"/"command": "manage_memory_file"/' "$EVERMATTER_SAVE_PLAN"\n"""
                     f'exec "{save_binary}" "$@"\n', encoding="utf-8")
    named.chmod(0o755)
    monkeypatch.setenv(planned.BINARY, str(named))
    for command in save_route.commands():
        monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{command.upper()}", "on")


def places(running: Process) -> list[str]:
    """Every place where the store holds the page."""
    assert running.ask("settle")
    return [path for (path,) in running.ask("rows", "SELECT path FROM store_pages WHERE CAST(body AS TEXT) = ? ORDER BY path", TEXT)]


def sides(running: Process) -> list[str]:
    return [path for (path,) in running.ask("rows", "SELECT path FROM store_binaries WHERE path LIKE '%Kelp counting frame%'")]


def _saved(running: Process, call: tuple[str, dict[str, Any], str]) -> None:
    """Have a core that does not die make the save."""
    said = running.ask("core", "none", save_protocol.new_token(), None, *call)
    assert "revision" in said, said


def _rests(running: Process) -> None:
    """Wait until the store has worked out what the last save owes. Until then a recovery is `dependents`."""
    until = time.monotonic() + 60
    while waits := running.ask("rows", "SELECT key FROM sensitivity_owed UNION SELECT path FROM store_derivation_queue"):
        assert time.monotonic() < until, waits
        time.sleep(0.2)


def _is_back(running: Process) -> bool:
    return (places(running), sides(running)) == ([PAGE], [])


@pytest.fixture
def paper(core_dies, service) -> Process:  # noqa: F811
    running, _restarted = service
    made = sent_after_a_start(running, _call("files.create", "frame", path=PAGE, content=TEXT, parents=True))
    assert refusal(made) is None, made
    assert places(running) == [PAGE]
    return running


@pytest.mark.parametrize("step", chain.PAGE_STEPS)
def test_a_delete_over_a_dead_core_puts_the_page_in_the_bin_once(paper: Process, step: str) -> None:
    """Catches a page that is in two places or in none, a second entry in the bin, and one that does not come back."""
    is_made, gone, token = step in chain.MADE, _call(DELETE, "frame-goes", path=PAGE, confirm=True), save_protocol.new_token()
    assert paper.ask("core", step, token, None, *gone) == {"died": KILLED}
    [place] = places(paper)
    assert (place.startswith("_trash/"), outcome(paper, token)) == (is_made, ["saved"] if is_made else [])
    assert refusal(reply := paper.ask("call", *gone)) in (None, LOST_REPLY), reply
    [entry] = places(paper)
    assert entry.startswith("_trash/") and sides(paper) == [f"{entry}.meta.json"]
    assert entry == place or not is_made
    back = _call(RECOVER, "frame-returns", trash_path=entry)
    if is_made:
        _rests(paper)
        _saved(paper, back)
    else:
        assert refusal(reply := paper.ask("call", *back)) is None, reply
    assert _is_back(paper)


@pytest.mark.parametrize("step", ["pages", "whole", *chain.MADE])
def test_a_recovery_over_a_dead_core_brings_the_page_back_once(paper: Process, step: str) -> None:
    """Catches a page that is in two places or in none, and a side file that stays behind."""
    _saved(paper, _call(DELETE, "frame-goes", path=PAGE, confirm=True))
    [entry] = places(paper)
    _rests(paper)
    back, token = _call(RECOVER, "frame-returns", trash_path=entry), save_protocol.new_token()
    assert paper.ask("core", step, token, None, *back) == {"died": KILLED}
    assert places(paper) == [PAGE if step in chain.MADE else entry]
    assert refusal(reply := paper.ask("call", *back)) in (None, LOST_REPLY), reply
    assert _is_back(paper)
