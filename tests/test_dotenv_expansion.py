"""How a `.env` file is read: with the environment when it may give settings, without it when it is only compared."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from evermatter import dotenv_guard, env_compat, folder_settings, setup_wizard


def _write(folder: Path, *lines: str) -> Path:
    path = folder / ".env"
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return path


def test_a_file_that_is_applied_takes_names_from_the_environment(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SYNTHETIC_NAME", "exported")
    monkeypatch.delenv("SYNTHETIC_ABSENT", raising=False)
    path = _write(
        tmp_path, "EVERMATTER_A=${SYNTHETIC_NAME}", "EXOMEM_B=x-${SYNTHETIC_NAME:-plain}", "EVERMATTER_C=${SYNTHETIC_ABSENT:-plain}",
        "EVERMATTER_D=${EVERMATTER_A}/d", "EVERMATTER_E=[${SYNTHETIC_ABSENT}]", "FASTMCP_ENV_FILE=/other.env",
        "fastmcp_env_file=/other.env",
    )
    assert env_compat.dotenv_settings(path)[0] == {
        "EVERMATTER_A": "exported", "EVERMATTER_B": "x-exported", "EVERMATTER_C": "plain", "EVERMATTER_D": "exported/d",
        "EVERMATTER_E": "[]",
    }
    assert capsys.readouterr().err == ""


def test_local_setup_expands_the_service_address(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHETIC_HOST", "memory.example")
    monkeypatch.setenv("EVERMATTER_FOLDER_ENV", str(tmp_path))
    _write(tmp_path, "EVERMATTER_BASE_URL=https://${SYNTHETIC_HOST}")
    said = setup_wizard._configured_mcp_url(mcp_url=None, force_stdio=False, cwd=tmp_path, environ={})
    assert said == "https://memory.example/mcp"


def test_a_file_that_is_only_compared_takes_home_names_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHETIC_NAME", "exported")
    monkeypatch.delenv("SYNTHETIC_ABSENT", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    path = _write(
        tmp_path, "BASE=/first", "EXOMEM_VAULT_PATH=${BASE}/vault", "BASE=/second", "FASTMCP_HOME=${HOME}/store",
        "KB_MCP_HOST=${SYNTHETIC_NAME}", "EVERMATTER_PORT=${SYNTHETIC_NAME:-1}", "EVERMATTER_LABEL=${SYNTHETIC_ABSENT:-plain}",
        "OTHER=1",
    )
    assert folder_settings.unread_settings(path) == {
        "EVERMATTER_VAULT_PATH": "/first/vault", "FASTMCP_HOME": f"{tmp_path}/store", "EVERMATTER_HOST": None,
        "EVERMATTER_PORT": None, "EVERMATTER_LABEL": "plain",
    }


def test_the_vault_guard_knows_a_vault_that_the_environment_names(tmp_path, monkeypatch):
    """The folder is a vault only by the file's own line, whose value is compared as text."""
    monkeypatch.setenv("SYNTHETIC_VAULT", str(tmp_path))
    path = _write(tmp_path, "EVERMATTER_VAULT_PATH=${SYNTHETIC_VAULT}")
    assert dotenv_guard.dotenv_load_guard(path) is None


@pytest.fixture(params=["//fileserver.example/share", r"\\fileserver.example\share", r"\/fileserver.example/share",
                        r"\??\UNC\fileserver.example\share"])
def network_path(request, monkeypatch):
    """A network path; the test fails when anything asks the system about it, as resolving it would on Windows."""

    def refusing(real):
        def ask(path, *args, **kwargs):
            if isinstance(path, (str, bytes, os.PathLike)):
                assert "fileserver" not in os.fsdecode(path), f"{real.__name__} touched {path!r}"
            return real(path, *args, **kwargs)
        return ask

    for module, names in ((os, ("stat", "lstat", "readlink", "scandir", "listdir", "open")),
                          (os.path, ("realpath", "exists", "isdir", "isfile"))):
        for name in names:
            monkeypatch.setattr(module, name, refusing(getattr(module, name)))
    return request.param


def test_the_vault_guard_compares_a_network_path_as_text(network_path, tmp_path):
    path = _write(tmp_path, f"EVERMATTER_VAULT_PATH={network_path}")
    assert dotenv_guard.dotenv_load_guard(path) == path


def test_the_store_comparison_compares_a_network_path_as_text(network_path, tmp_path, monkeypatch):
    from fastmcp import settings

    from evermatter import __main__ as cli

    monkeypatch.setattr(settings, "home", tmp_path / "store")
    monkeypatch.delenv("EVERMATTER_OAUTH_STORAGE_URL", raising=False)
    assert "is ignored" in cli._ignored_store({"FASTMCP_HOME": network_path})
    assert cli._ignored_store({"FASTMCP_HOME": f"{tmp_path}/other/../store/"}) is None
