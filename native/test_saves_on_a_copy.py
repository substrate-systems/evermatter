"""The saves of the engine on a copy of a store, compared by the rows that each one touched, and undone.

A run on a real store reads only those rows. Here the vault is small, so whole images say whether any was missed: the one
before the first save, with every recorded change applied to it, has to be the one after the last save.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:benchmarks:tests pytest -p conftest native/test_saves_on_a_copy.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

from read_conformance.fixtures import NESTED  # noqa: E402
from write_conformance import cli, drawn, served  # noqa: E402

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]


#: At least one save of each command, and of each kind of change that a save makes: a new page, a changed one, one that is
#: gone, a new table, a row that is withdrawn, and a page of another writer between the plan and the commit.
CASES = (
    "add_observation/linked", "add_observation/twice", "add_observation/meanwhile_linked_page", "create_note/cited",
    "create_note/entity", "edit_note/remove_observation", "supersede_note/plain", "save_episode/new_and_revised",
    "add_record/new_collection", "edit_record/plain", "change_records/retract", "add_plan_item/plain", "edit_plan_item/plain",
    "manage_memory_file/append_long",
)


def _board(folder: Path) -> dict:
    return json.loads((folder / "conformance.json").read_text(encoding="utf-8"))


def test_the_capture_misses_no_row_of_a_save_of_the_engine(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A row that the capture does not see is one that a run on a real store calls equal."""
    code = cli.main(["--captured", "--candidate", "served", "--out", str(tmp_path / "out"),
                     *(part for case in CASES for part in ("--case", case))])
    told = capsys.readouterr()
    why = _board(tmp_path / "out")["broken"][:5] if code == 1 else []
    assert code == 0, "\n".join([*why, told.out[-3000:], told.err])


def test_drawn_saves_leave_what_python_leaves_and_the_copy_as_it_was(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A run on a real store draws its saves there, begins none after its time, and prints no text of the copy."""
    copy, out = tmp_path / "copy", tmp_path / "out"
    cli._child(["--work", str(copy), "--build", "open", "--layout", NESTED], tmp_path / "build.log", "0")
    arguments = ["--draw", str(drawn.ROUND), "--candidate", "served", "--check", "--vault", str(copy / "vault"),
                 "--state-root", str(copy / "state"), "--out", str(out), "--seconds", "700"]
    code = cli.main(arguments)
    told = capsys.readouterr()
    assert code == 0, told.out + told.err + json.dumps(_board(out), ensure_ascii=False)[:6000]
    drawn_ones = [json.loads(line) for line in (out / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(drawn_ones) == drawn.ROUND
    assert told.out.startswith(f"cases: {drawn.ROUND} of {drawn.ROUND}; ")
    pages = {step["arguments"]["note"] for case in drawn_ones for step in case["steps"] if step["tool"] == "add_observation"}
    assert pages and not any(page in told.out for page in pages)
    # Of the saves that Python made too, the engine has to have made most, else the run says little.
    board = _board(out)
    assert board["matched"] > board["uncompared"], told.out
