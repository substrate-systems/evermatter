"""A vault reached through a symlink serves the commands that take its path as typed."""

from evermatter import __main__ as cli
from evermatter.kbdir import managed_root
from evermatter.tui.backend import EvermatterBackend


def test_setup_commands_work_on_a_vault_reached_through_a_link(tmp_path, monkeypatch):
    # The store opens the vault folder without following a link, so each command has to resolve the path first.
    monkeypatch.delenv("EVERMATTER_VAULT_PATH", raising=False)
    real, link = tmp_path / "real", tmp_path / "link"
    real.mkdir()
    link.symlink_to(real, target_is_directory=True)

    assert cli.main(["init", "--vault", str(link)]) == 0
    assert cli.main(["personalize", "--vault", str(link), "--yes"]) in (0, None)
    terminal = EvermatterBackend(str(link))
    assert terminal.resolve_vault().root == real
    assert terminal.apply_packs(["technical"])

    recording = managed_root(real) / "Evidence" / "talks" / "talk.mp3"
    recording.parent.mkdir(parents=True)
    recording.write_bytes(b"ID3")
    assert cli.main(["backfill-media", "--vault", str(link), "--no-ocr", "--no-clip"]) == 0
    assert list(recording.parent.glob("*.md"))
