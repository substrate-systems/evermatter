"""The engine keeps a text as a file of its own as Python does: the same rows, bytes and answer.

The comparison is that of `test_served_saves.py`, case by case, with the reason of each save that Python keeps.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:benchmarks pytest native/test_evidence_saves.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

import pytest  # noqa: E402
from write_conformance import cases, cli, served  # noqa: E402

from evermatter import save_audit  # noqa: E402

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]


#: Why the engine hands a save of each case to Python, and nothing for a case that is the engine's whole.
KEPT_BY_PYTHON = {
    "save_evidence/original": {"args_unported"},  # a dataset
    "save_evidence/plain_text": set(),
    "save_evidence/described": set(),
    "save_evidence/domain": {"args_unported"},  # a new domain
    "save_evidence/after_a_source": set(),
    "save_evidence/given_back": {"args_unported", "case_twin", "page_unported"},
    "save_evidence/full_log": set(),
}


def test_every_case_is_named_here() -> None:
    assert {case.id for case in cases.CASES if case.command == "save_evidence"} == set(KEPT_BY_PYTHON)


@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("case", KEPT_BY_PYTHON)
def test_a_kept_text_is_stored_and_answered_as_python_does(
    case: str, layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """A row, a byte or a field of the answer that the engine gets wrong, and a call that it hands back for a new reason."""
    code = cli.main(["--candidate", "served", "--case", case, "--layout", layout, "--out", str(tmp_path / "out")])
    board = json.loads((tmp_path / "out" / "conformance.json").read_text(encoding="utf-8"))
    assert (code, board["different"], board["broken"]) == (0, 0, []), "\n".join(capsys.readouterr())
    made = board["layouts"][layout]["commits"]
    assert made.pop("core") > 0
    # The recap before two of the saves is the engine's own or Python's: `test_served_saves.py` judges it.
    reasons = {name.removeprefix("Python: save_evidence ") for name in made if "save_episode" not in name}
    assert reasons == KEPT_BY_PYTHON[case]
    for audit in board["audits"].values():
        assert (audit["state"] in save_audit.SOUND, audit["saves_unread"], audit["python"]["rows"]["different"]) == (True, {}, 0), audit
