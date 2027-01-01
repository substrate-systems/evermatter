"""`obs` finds a log under either product name (design D8, release one)."""

from __future__ import annotations

import tempfile

import pytest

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
