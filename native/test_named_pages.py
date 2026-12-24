"""The engine saves a page that other pages name as Python does.

`write_conformance` serves the cases of `cases_named_pages.py` twice and compares every row, file and reply. This module
says of each case which saves the engine made, so that a comparison of nothing fails, and why Python made the others.

Run it with the engine's two binaries: ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest
native/test_named_pages.py``. ``EVERMATTER_READ_ENGINE_BINARY`` names the engine. The test binary is built with cargo, or
is the one that ``EVERMATTER_SAVE_TEST_BINARY`` names.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_note_plans import LAYOUTS
from write_conformance import cli, planned, served
from write_conformance.cases import BY_ID

pytestmark = pytest.mark.timeout(1500)

#: The steps of each case that the engine saves. Python makes step 1, the first page after another writer's, whose folder
#: the index pages do not count yet.
RELATED = {
    "related_in_header": {0, *range(2, 8)}, "related_on_a_line": {0, *range(2, 8)}, "related_in_a_unit": {0, *range(2, 6)},
    "names_its_successor": {0, *range(2, 8)}, "related_by_several": {0, 2, 3}, "meanwhile_unrelated": {0, 2, 3, 4},
    "related_in_other_words": {0, 2, 4},
}
#: Why Python makes the other saves. The engine judges no relation that the registry does not hold.
GIVEN_BACK = {"vault_layout": {(case, 1) for case in RELATED},
              "page_unported": {("related_in_other_words", step) for step in (3, 5)}}


def compared(candidate: str, names: list[str], layout: str, out: Path) -> dict[str, Any]:
    """The report on these cases, in which nothing differs."""
    chosen = [part for name in names for part in ("--case", name)]
    status = cli.main(["--candidate", candidate, *chosen, "--layout", layout, "--out", str(out)])
    board = json.loads((out / "conformance.json").read_text(encoding="utf-8"))
    differing = {name: found["example"] for name, found in board["classes"].items()}
    assert (status, board["different"], board["broken"], differing) == (0, 0, [], {})
    return board


@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
@pytest.mark.parametrize("cases", [
    ("related_in_header",), ("related_on_a_line",), ("related_in_a_unit", "names_its_successor"),
    ("related_by_several", "meanwhile_unrelated", "related_in_other_words"),
], ids=lambda cases: cases[0])
@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_note_to_which_pages_relate_is_saved_as_python_saves_it(layout: str, cases: tuple[str, ...], tmp_path: Path) -> None:
    """Catches a receipt or an answer that leaves out, invents or misreads what another page says of the note."""
    board = compared("served", [f"create_note/{case}" for case in cases], layout, tmp_path / "run")
    given_back = {reason: {(case, step) for case, step in map(place, steps)}
                  for name, steps in board["uncompared_reasons"].items()
                  if not (reason := name.partition(": ")[2]).startswith("no save")}
    expected = {reason: {step for step in steps if step[0] in cases} for reason, steps in GIVEN_BACK.items()}
    assert given_back == {reason: steps for reason, steps in expected.items() if steps}
    made = board["layouts"][layout]["commits"]
    assert made.pop("core") == sum(len(RELATED[case]) for case in cases)
    assert sum(made.values()) == sum(map(len, expected.values()))


def place(step: str) -> tuple[str, int]:
    """The case and the number in a name like `create_note/linked#1 nested`."""
    case, _, number = step.partition(" ")[0].partition("#")
    return case.partition("/")[2], int(number)


#: Serves the cases as `write_conformance child` does, but the store thread starts no step of a name walk. Each comparison
#: is then of what the save itself left. At the end it says which walks are under way.
HELD = """
import json, os, sqlite3, sys
from pathlib import Path
from evermatter.collection_store import connection
from evermatter.vault_store import name_mention_pass as walks
from write_conformance import child
walks.schedule, walks.due_keys = (lambda *_: (False, None)), (lambda *_: [])
end = os._exit
def told(status):
    vault = Path(sys.argv[sys.argv.index("--work") + 1]) / "vault"
    with sqlite3.connect(connection.store_path(vault)) as held:
        found = held.execute("SELECT name_key, phase FROM graph_name_mention_pass ORDER BY 1").fetchall()
    print("UNDER WAY", json.dumps(found), flush=True)
    end(status)
os._exit = told
sys.exit(child.main(sys.argv[1:]))
"""
#: How many saves of each case the engine's transaction makes where the vault has its pages at the root.
NAMED = {"names_a_new_entity": 9, "renames_an_entity": 13, "named_by_many": 11, "named_after_many_candidates": 10}
#: In the other layout the headings of an index page count pages. `planned` has a form for a heading that grows by one, so
#: Python makes one save of each case in which another writer left several pages.
SEVERAL_LEFT = {"renames_an_entity", "named_by_many", "named_after_many_candidates"}


@pytest.mark.skipif(planned.BINARY not in os.environ, reason=f"{planned.BINARY} names no test binary")
@pytest.mark.parametrize("cases", [("names_a_new_entity", "renames_an_entity"), ("named_by_many", "named_after_many_candidates")],
                         ids=lambda cases: cases[0])
@pytest.mark.parametrize("held", [True, False], ids=["first_step", "drained"])
@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_pages_that_mention_an_entity_follow_its_names(
    layout: str, held: bool, cases: tuple[str, ...], tmp_path: Path, monkeypatch,
) -> None:
    """Catches a page that keeps the relation of an old name, or gets none to a new one, and a walk that Python's store
    thread cannot go on with."""
    if held:
        real = subprocess.run

        def run(command: list[str], **options: Any) -> Any:
            assert command[1:4] == ["-m", "write_conformance", "child"]
            return real([command[0], "-c", HELD, *command[4:]], **options)

        monkeypatch.setattr(cli.subprocess, "run", run)
    out = tmp_path / "run"
    made = compared("planned", [f"manage_memory/{case}" for case in cases], layout, out)["layouts"][layout]["commits"]
    by_python = {reason: count for reason, count in made.items() if reason != "core"}
    others = by_python.pop("Python: no governed write")
    assert others == sum(bool(step.meanwhile) for case in cases for step in BY_ID[f"manage_memory/{case}"].steps)
    assert all(reason.startswith("Python: an index line changes: '### ") for reason in by_python), by_python
    assert made["core"] + sum(by_python.values()) == sum(NAMED[case] for case in cases)
    assert len(by_python) == (0 if layout == "root" else len(SEVERAL_LEFT.intersection(cases)))
    if held:
        said = [line for role in ("reference", "candidate") for log in out.rglob(f"{role}.log")
                for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("UNDER WAY")]
        assert len(said) == 2 and len(set(said)) == 1
        assert ("tallow barge" in said[0]) == ("named_by_many" in cases)
