"""`obs` finds a log under either product name (design D8, release one)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from benchmark_capabilities import require_posix_executable_scripts

from evermatter import logging_config, obs_cli


@pytest.fixture
def logs(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("alias,suffix", [("server", ".log"), ("cli", "-cli.log"), ("media", "-media.log")])
def test_a_log_under_the_new_name_alone_is_found(logs, alias, suffix):
    (logs / f"evermatter{suffix}").write_text("x", encoding="utf-8")

    assert obs_cli.resolve_log_file(alias) == logs / f"evermatter{suffix}"


def test_the_old_log_wins_while_it_exists(logs):
    (logs / "exomem.log").write_text("x", encoding="utf-8")
    (logs / "evermatter.log").write_text("x", encoding="utf-8")

    assert obs_cli.resolve_log_file("server") == logs / "exomem.log"


def test_an_empty_folder_keeps_the_name_that_is_written_today(logs):
    assert obs_cli.resolve_log_file("server") == logs / "exomem.log"


LOG_FOLDERS = [((), 0), ((0,), 0), ((1,), 1), ((0, 1), 0)]


@pytest.mark.parametrize("present,expected", LOG_FOLDERS, ids=["none", "old", "new", "both"])
def test_the_mac_log_folder_is_found_under_either_name(tmp_path, monkeypatch, present, expected):
    monkeypatch.setattr(logging_config.sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    folders = [tmp_path / "Library" / "Logs" / name for name in ("Exomem", "Evermatter")]
    for index in present:
        folders[index].mkdir(parents=True)

    assert logging_config._user_log_dir() == folders[expected]


@pytest.mark.parametrize("platform", ["darwin", "linux"])
@pytest.mark.parametrize("present,expected", LOG_FOLDERS, ids=["none", "old", "new", "both"])
def test_the_temporary_log_folder_is_found_under_either_name(tmp_path, monkeypatch, platform, present, expected):
    def no_home():
        raise RuntimeError("could not determine home directory")

    monkeypatch.setattr(logging_config.sys, "platform", platform)
    monkeypatch.setattr(logging_config.Path, "home", staticmethod(no_home))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    folders = [tmp_path / name / "logs" for name in ("exomem", "evermatter")]
    for index in present:
        folders[index].mkdir(parents=True)

    assert logging_config._user_log_dir() == folders[expected]


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
PWSH = shutil.which("pwsh")


@pytest.mark.skipif(os.name == "nt", reason="restart.ps1 is the Windows script")
@pytest.mark.parametrize("before,after", [("exomem", "exomem"), ("evermatter", "evermatter"), ("evermatter", "exomem")],
                         ids=["old", "new", "rolled-back"])
def test_restart_archives_and_tails_the_log_under_either_name(tmp_path, before, after):
    require_posix_executable_scripts()
    repo, bin_dir = tmp_path / "repo", tmp_path / "bin"
    for folder in (repo / "logs", bin_dir, tmp_path / "home"):
        folder.mkdir(parents=True)
    (repo / "scripts").symlink_to(SCRIPTS)
    log = repo / "logs" / f"{before}.log"
    log.write_text("the earlier session\n", encoding="utf-8")
    started = repo / "logs" / f"{after}.log"
    for name, body in {"uname": "echo Linux", "sleep": ":",
                       "systemctl": f"[ \"$2\" != restart ] || echo 'the new session' > '{started}'"}.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)

    done = subprocess.run(["bash", str(repo / "scripts" / "restart.sh")], capture_output=True, text=True, timeout=60,
                          env={"HOME": str(tmp_path / "home"), "PATH": f"{bin_dir}:{os.environ['PATH']}"})

    assert done.returncode == 0, done.stderr
    assert done.stdout.endswith("Log tail:\nthe new session\n")
    [archived] = (repo / "logs" / "archive").iterdir()
    assert archived.name.startswith(f"{before}-") and archived.read_text(encoding="utf-8") == "the earlier session\n"


@pytest.mark.skipif(PWSH is None, reason="pwsh is not available")
@pytest.mark.parametrize("product", ["exomem", "evermatter"])
def test_the_windows_restart_archives_a_log_under_its_own_name(tmp_path, product):
    log, archive = tmp_path / f"{product}.log", tmp_path / "archive"
    archive.mkdir()
    log.write_text("x", encoding="utf-8")
    for day in (1, 2):
        (archive / f"{product}-2030010{day}-000000.log").write_text("x", encoding="utf-8")
        os.utime(archive / f"{product}-2030010{day}-000000.log", (day, day))

    subprocess.run([PWSH, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
                    f". '{SCRIPTS / '_service-common.ps1'}'\n"
                    f"Backup-EvermatterAppLog -LogPath '{log}' -ArchiveDir '{archive}' -Keep 2"],
                   capture_output=True, text=True, timeout=300, check=True)

    names = sorted(path.name for path in archive.iterdir())
    assert not log.exists() and len(names) == 2 and all(name.startswith(f"{product}-") for name in names)
    assert f"{product}-20300101-000000.log" not in names
