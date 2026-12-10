r"""`evermatter move-state` on real NTFS junctions — runs only in the windows-held-filesystem CI job.

The POSIX module fakes the Windows layout off-Windows; these cases prove the parts only a real
junction proves: that `os.readlink`'s `\\?\`-prefixed junction target is normalised into the link
comparison, and that a write through the old path lands in the moved store. Only the service-control
seam is stubbed (`_windows_service_names` returns nothing, so `sc.exe` is never reached).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from evermatter import __main__ as cli
from evermatter import machine_paths, state_move

pytestmark = pytest.mark.skipif(os.name != "nt", reason="real NTFS junctions need a Windows host")


@pytest.fixture
def windows_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    local = tmp_path / "LocalAppData"
    local.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "ProgramData"))
    for name in (
        "EVERMATTER_CONFIG_PATH",
        "EXOMEM_CONFIG_PATH",
        "EVERMATTER_STATE_ROOT",
        "EXOMEM_STATE_ROOT",
        "EVERMATTER_VAULT_PATH",
        "EXOMEM_VAULT_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    # No installed service: the service-control seam stays out of the test entirely.
    monkeypatch.setattr(state_move, "_windows_service_names", lambda: [])
    return local


def _install_old_layout(local: Path) -> None:
    old = local / "exomem"
    (old / "state").mkdir(parents=True)
    (old / "state" / "marker").write_text("index data", encoding="utf-8")
    for folder in machine_paths.JOURNAL_FOLDERS:
        journal = old / "exomem" / folder
        journal.mkdir(parents=True)
        (journal / "journal.jsonl").write_text("{}\n", encoding="utf-8")


def _status() -> str:
    return {move.key: state_move.classify(move) for move in state_move.plan()}["state-home"]


def test_forward_undo_and_forward_again_on_real_junctions(
    windows_machine: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Each step's name decision, classification and a write through the link all land where they should."""
    _install_old_layout(windows_machine)
    old_home, new_home = windows_machine / "exomem", windows_machine / "evermatter"

    assert cli.main(["move-state"]) == 0
    capsys.readouterr()
    assert machine_paths.name() == machine_paths.NAME
    assert _status() == state_move.DONE
    # The junction at the old path reaches the moved store — its `\\?\` target normalises into the compare.
    assert machine_paths.links_through(old_home, new_home)
    (old_home / "state" / "through-old").write_text("one", encoding="utf-8")
    assert (new_home / "state" / "through-old").read_text(encoding="utf-8") == "one"

    assert cli.main(["move-state", "--undo"]) == 0
    capsys.readouterr()
    assert machine_paths.name() == machine_paths.LEGACY_NAME
    assert _status() == state_move.MOVE  # a reverse link at the new name; the data sits at the old
    assert machine_paths.links_through(new_home, old_home)
    (new_home / "state" / "through-new").write_text("two", encoding="utf-8")
    assert (old_home / "state" / "through-new").read_text(encoding="utf-8") == "two"

    assert cli.main(["move-state"]) == 0
    capsys.readouterr()
    assert machine_paths.name() == machine_paths.NAME
    assert _status() == state_move.DONE
    assert machine_paths.links_through(old_home, new_home)
    (old_home / "state" / "through-old-2").write_text("three", encoding="utf-8")
    assert (new_home / "state" / "through-old-2").read_text(encoding="utf-8") == "three"
    assert (new_home / "state" / "marker").read_text(encoding="utf-8") == "index data"
