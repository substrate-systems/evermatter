"""A new page whose text the caller writes: the engine saves it as Python does, or names why Python has to.

The cases are in `write_conformance.cases_file_create`, and the unit tests of `note/file.rs` name each argument that gives
a call back. Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest native/test_note_file.py``.
"""

from __future__ import annotations

import json
import os
import pickle
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

from read_conformance.fixtures import NESTED  # noqa: E402
from write_conformance import cli, drawn, served  # noqa: E402
from write_conformance.cases_file_create import CASES  # noqa: E402

pytestmark = pytest.mark.timeout(1500)
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")

_PAGE, _NAME, _ARGS = "page_unported", "name_unresolved", "args_unported"
#: A call that the public tool answers before its save.
_UNASKED = "no save that it is asked for"
#: Who made each new page of a case, in the order of its steps: the engine (None), or Python, and the engine's reason.
MADE: dict[str, list[str | None]] = {
    "linked": [None],
    "left_open": [None],
    # Python makes a folder, warns of an open link, and refuses a unit on a page without a type.
    "untyped": [_PAGE, None, _NAME, None, None, None, _PAGE],
    "plain_types": [_PAGE, None, None, None, None],
    "windows": [_PAGE, _PAGE, _PAGE, None],
    "unicode": [None],
    "long": [None],
    "folders": [None, None, _PAGE, None, None],
    "twice": [None, _NAME, _NAME],
    "relations": [None, None, _ARGS],  # Python refuses a relation that says only that the pages are related
    "field": [_PAGE, None, None, None, None, None],
    "field_type": [None],
    "meanwhile_linked": [None],
    "governed": ["governance"],
    "back": [
        None, _ARGS, _ARGS, _UNASKED, "not_owner", _PAGE, _NAME, _PAGE, _PAGE, _PAGE, _PAGE, _PAGE, _NAME, _ARGS, _ARGS,
        _PAGE, _PAGE, _PAGE, _PAGE, _NAME, _NAME, _PAGE, _ARGS,
    ],
}


def _parts() -> list[tuple[str, ...]]:
    """The cases in three parts of about one length, so that workers share them."""
    names = list(MADE)
    return [tuple(names[part::3]) for part in range(3)]


def _new_pages(run: Path) -> dict[str, list[str | None]]:
    made: dict[str, list[str | None]] = {}
    asks = {(case.id, at) for case in CASES for at, step in enumerate(case.steps) if _creates(step.arguments)}
    for file in sorted(run.rglob("candidate.pickle")):
        for step in pickle.loads(file.read_bytes())["steps"]:  # noqa: S301 - this run wrote it
            if tuple(step["at"]) in asks:
                made.setdefault(step["at"][0].removeprefix("manage_memory_file/create_"), []).append(step["python_made"])
    return made


def _creates(arguments: Any) -> bool:
    if callable(arguments):
        arguments = arguments([{"path": "Quay/Oar.md"}] * 9)
    return arguments.get("operation") == "files.create"


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("part", _parts(), ids=lambda part: part[0])
def test_the_engine_makes_the_page_that_python_makes_or_says_why_not(
    part: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a row, a byte or a word of the answer that differs, and a page that goes back for another reason."""
    chosen = [word for name in part for word in ("--case", f"manage_memory_file/create_{name}")]
    assert cli.main(["--candidate", "served", "--layout", layout, "--out", str(tmp_path), *chosen]) == 0, \
        "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = _new_pages(tmp_path)
    assert made == {name: MADE[name] for name in part}
    ours = sum(each is None for reasons in made.values() for each in reasons)
    assert board["layouts"][layout]["commits"]["core"] >= ours > 0


#: How many drawn pages the test saves: each of the five forms, more than once.
_DRAWN = 25


def _drawn(store: Path, seed: int, count: int, file: Path) -> list[dict[str, Any]]:
    """The new pages alone among the cases that a run of the ``seed`` draws, with the numbers that they have there."""
    draw, first = drawn._Draw(store, seed), 1000 + list(drawn._ROUND).index(drawn._Draw.file_created)
    numbers = range(first, first + count * drawn.ROUND, drawn.ROUND)
    cases = [{"id": f"manage_memory/{number}", "steps": draw.file_created(number)} for number in numbers]
    file.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")
    return cases


@needs_engine
def test_drawn_pages_are_saved_by_the_engine_and_leave_what_python_leaves(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a table or a file that a night's run does not read, and a kind of page that the engine hands back there."""
    copy, out, file = tmp_path / "copy", tmp_path / "out", tmp_path / "drawn.jsonl"
    cli._child(["--work", str(copy), "--build", "open", "--layout", NESTED], tmp_path / "build.log", "0")
    store = cli._copy_store(copy / "vault", copy / "state")
    cases = _drawn(store, 1, _DRAWN, file)
    told = [case["steps"][-1]["arguments"]["arguments"] for case in cases]
    assert len({page["path"] for page in told}) == len({page["content"] for page in told}) == _DRAWN
    assert sum("[[" in page["content"] for page in told) * 3 >= _DRAWN
    code = cli.main(["--saves", str(file), "--candidate", "served", "--check", "--vault", str(copy / "vault"),
                     "--state-root", str(copy / "state"), "--out", str(out)])
    board = json.loads((out / "conformance.json").read_text(encoding="utf-8"))
    assert code == 0, capsys.readouterr().out + json.dumps(board, ensure_ascii=False)[:6000]
    assert board["kept"] * 5 >= _DRAWN * 4, board["uncompared_reasons"]


def test_every_case_of_a_new_page_has_its_reasons_here() -> None:
    assert [case.id.removeprefix("manage_memory_file/create_") for case in CASES] == list(MADE)


def test_a_folder_is_stated_only_while_a_page_may_stand_there(tmp_path: Path) -> None:
    """Catches a folder that Python would refuse or warn of, for which the engine would then make the page."""
    from evermatter import kbdir, save_state_files

    managed = tmp_path / kbdir.managed_root_rel()
    for folder in ("Workshop/Jigs", "Planer skill/Parts", "Loud", "Sources/Letters", ".hidden/Below", "_Schema/Below"):
        (managed / folder).mkdir(parents=True)
    (managed / "Planer skill" / "SKILL.md").write_text("Text.\n", encoding="utf-8")
    (managed / "Loud" / "Quay.MD").write_text("Text.\n", encoding="utf-8")
    found = {kbdir.managed_relative(folder) for folder in save_state_files.on_disk(tmp_path)}
    assert found == {"Workshop", "Workshop/Jigs"}
