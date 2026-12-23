"""The engine keeps a text as a file of its own as Python does: the same rows, bytes and answer.

The service does not put `save_evidence` to the engine yet. It holds the vault's boundary for the whole of
`preserve_evidence`, so `save_route` hands each such save to Python as `wide_boundary`, and `save_door` leaves the advice
of a note to a save that has none. Both are for the owner of those modules to change. Until then this file, run as a
script, is a child of `write_conformance` in which both sides already have those two changes (`as_it_is_to_be`), and the
comparison is that of `test_served_saves.py`. Once the service has them, `as_it_is_to_be` goes, and a row there is enough.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:benchmarks pytest native/test_evidence_saves.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

COMMAND = "preserve_evidence"


def as_it_is_to_be() -> None:
    """Take the boundary only for Python's own save, and leave no advice of a note to this command's."""
    from evermatter import commands, save_door, writer_lease

    preserve, advised = commands.op_preserve, save_door._advised

    def guarded(vault_root: Path, *arguments: Any, **options: Any) -> dict[str, Any]:
        with writer_lease.get_manager().mutation_guard(vault_root, operation=COMMAND):
            return preserve(vault_root, *arguments, **options)

    def without_advice(root: Path, terminal: Any, said: Any) -> dict[str, Any]:
        trace = writer_lease.active_mutation_trace()
        return terminal["leaf_result"] if trace is not None and trace[1] == COMMAND else advised(root, terminal, said)

    writer_lease._NARROW_BOUNDARY_COMMANDS |= {COMMAND}
    commands.op_preserve, save_door._advised = guarded, without_advice


if __name__ == "__main__":
    from write_conformance import child

    as_it_is_to_be()
    raise SystemExit(child.main(sys.argv[1:]))

import pytest  # noqa: E402
from write_conformance import cases, cli, served  # noqa: E402

pytestmark = [
    pytest.mark.timeout(900),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]


def _child(arguments: list[str], log: Path, hash_seed: str) -> None:
    """`cli._child` with this file as the child."""
    path = os.pathsep.join([str(cli.PACKAGE.parent), *filter(None, [os.environ.get("PYTHONPATH")])])
    with log.open("w", encoding="utf-8") as stream:
        done = subprocess.run([sys.executable, __file__, *arguments], stdout=stream, stderr=subprocess.STDOUT, check=False,
                              env={**os.environ, "PYTHONPATH": path, "PYTHONHASHSEED": hash_seed}, timeout=600)
    assert done.returncode == 0, log.read_text(encoding="utf-8")[-3000:]


#: Why the engine hands a save of each case to Python, and nothing for a case that is the engine's whole.
KEPT_BY_PYTHON = {
    "save_evidence/original": {"args_unported"},  # a dataset
    "save_evidence/plain_text": set(),
    "save_evidence/described": set(),
    "save_evidence/domain": {"args_unported"},  # a new domain
    "save_evidence/after_a_source": set(),
    "save_evidence/given_back": {"args_unported", "case_twin", "page_unported"},
}


def test_every_case_is_named_here() -> None:
    assert {case.id for case in cases.CASES if case.command == "save_evidence"} == set(KEPT_BY_PYTHON)


@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("case", KEPT_BY_PYTHON)
def test_a_kept_text_is_stored_and_answered_as_python_does(
    case: str, layout: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """A row, a byte or a field of the answer that the engine gets wrong, and a call that it hands back for a new reason."""
    monkeypatch.setattr(cli, "_child", _child)
    code = cli.main(["--candidate", "served", "--case", case, "--layout", layout, "--out", str(tmp_path / "out")])
    board = json.loads((tmp_path / "out" / "conformance.json").read_text(encoding="utf-8"))
    assert (code, board["different"], board["broken"]) == (0, 0, []), "\n".join(capsys.readouterr())
    made = board["layouts"][layout]["commits"]
    assert made.pop("core") > 0
    # The recap before two of the saves is the engine's own or Python's: `test_served_saves.py` judges it.
    reasons = {name.removeprefix("Python: save_evidence ") for name in made if "save_episode" not in name}
    assert reasons == KEPT_BY_PYTHON[case]
    for audit in board["audits"].values():
        assert (audit["state"], audit["saves_unread"], audit["python"]["rows"]["different"]) == ("checked_pages_equal", {}, 0), audit
