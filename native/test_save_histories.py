"""The engine and Python take turns on one vault for some ninety saves, and both twins hold the same after every tenth.

`write_conformance --history` tells what a history is. A long one runs by hand; this short one keeps the way there open.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:benchmarks:tests pytest -p conftest native/test_save_histories.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

from write_conformance import cli, histories, served  # noqa: E402

pytestmark = [
    pytest.mark.timeout(1500),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]
#: Two rounds of the deck: each ported command saves more than once, and the core may leave one of its saves to Python.
STEPS = 2 * sum(histories._DECK.values())


@pytest.mark.parametrize("layout", ["root", "nested"])
def test_many_saves_in_a_row_leave_what_python_leaves(layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A fault that needs the saves before it: a state that the route kept too long, or a name that was freed and used again."""
    arguments = ["--history", "1", "--steps", str(STEPS), "--candidate", "served", "--layout", layout,
                 "--out", str(tmp_path)]
    code = cli.main(arguments)
    told = capsys.readouterr()
    assert code == 0, told.out + told.err
    [one] = json.loads((tmp_path / "histories.json").read_text(encoding="utf-8"))
    assert (one["saves"], one["comparisons"], one["comparisons_that_differed"]) == (STEPS, -(-STEPS // histories.WINDOW), 0)
    assert one["second_writer"]["of_these_the_core_saved"] > 0
