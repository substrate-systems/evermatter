"""`obs` finds a log under either product name (design D8, release one)."""

from __future__ import annotations

import pytest

from evermatter import obs_cli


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
