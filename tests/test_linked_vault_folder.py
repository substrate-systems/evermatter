"""A vault reached through a symlink serves the commands that take its path as typed."""

import sys

import pytest

from evermatter import __main__ as cli
from evermatter.kbdir import managed_root
from evermatter.tui.backend import EvermatterBackend
from evermatter.vault_store.mode import store_mode_active


@pytest.mark.parametrize("in_store", [
    pytest.param(True, id="store", marks=pytest.mark.skipif(
        sys.platform != "linux", reason="only a new vault on Linux brings its own coordinator")),
    pytest.param(False, id="files"),
])
def test_setup_commands_work_on_a_vault_reached_through_a_link(tmp_path, monkeypatch, capsys, in_store):
    # The store opens the vault folder without following a link, so each command has to resolve the path first.
    monkeypatch.delenv("EVERMATTER_VAULT_PATH", raising=False)
    if not in_store:
        monkeypatch.setenv("EVERMATTER_KEEP_VAULT_IN_FILES", "1")
    real, link = tmp_path / "real", tmp_path / "link"
    real.mkdir()
    link.symlink_to(real, target_is_directory=True)

    assert cli.main(["init", "--vault", str(link)]) == 0
    assert store_mode_active(real) is in_store
    assert cli.main(["personalize", "--vault", str(link), "--yes"]) in (0, None)
    terminal = EvermatterBackend(str(link))
    assert terminal.resolve_vault().root == real
    assert terminal.apply_packs(["technical"])

    recording = managed_root(real) / "Evidence" / "talks" / "talk.mp3"
    recording.parent.mkdir(parents=True)
    recording.write_bytes(b"ID3")
    capsys.readouterr()
    ran = cli.main(["backfill-media", "--vault", str(link), "--no-ocr", "--no-clip"])
    if in_store:
        # The service reads the recordings of a vault in the store, so the command names the operation that does.
        assert ran == 1
        assert "operation `media.process`" in capsys.readouterr().err
        return
    assert ran == 0
    assert list(recording.parent.glob("*.md"))
