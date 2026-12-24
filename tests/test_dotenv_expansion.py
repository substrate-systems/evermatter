"""A `.env` in the working folder takes no exported value into a setting, whichever command or server reads it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from evermatter import dotenv_guard, env_compat

SECRET = "synthetic-exported-secret"


def _write(folder: Path, *lines: str) -> Path:
    path = folder / ".env"
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    return path


def test_a_line_takes_names_of_its_own_file_and_of_the_home_folder_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SYNTHETIC_TOKEN", SECRET)
    monkeypatch.setenv("HOME", str(tmp_path))
    path = _write(
        tmp_path, "HOST=memory.example", "EVERMATTER_BASE_URL=https://${HOST}/a", "HOST=other.example",
        "EXOMEM_LOG_DIR=${HOME}/logs", "EVERMATTER_HOST=${SYNTHETIC_TOKEN}", "EVERMATTER_NAME=x${EVERMATTER_HOST}",
        "EVERMATTER_LABEL=${SYNTHETIC_TOKEN:-plain}", "EVERMATTER_LATER=${AFTER}", "AFTER=1",
        "FASTMCP_ENV_FILE=/other.env",
    )

    settings, _ = env_compat.dotenv_settings(path)

    assert settings == {
        "HOST": "other.example", "EVERMATTER_BASE_URL": "https://memory.example/a", "AFTER": "1",
        "EVERMATTER_LOG_DIR": f"{tmp_path}/logs", "EVERMATTER_LABEL": "plain",
    }
    said = capsys.readouterr().err
    for setting, lacking in (("EVERMATTER_HOST", "SYNTHETIC_TOKEN"), ("EVERMATTER_NAME", "SYNTHETIC_TOKEN"),
                             ("EVERMATTER_LATER", "AFTER")):
        assert f"line for {setting} is left out: it needs {lacking}," in said, said
    assert SECRET not in said
    env_compat.dotenv_settings(path)
    assert capsys.readouterr().err == ""


def test_a_file_of_the_operator_keeps_its_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHETIC_TOKEN", SECRET)
    path = _write(tmp_path, "EVERMATTER_HOST=${SYNTHETIC_TOKEN}")
    assert env_compat.dotenv_settings(path, operator_file=True)[0] == {"EVERMATTER_HOST": SECRET}


@pytest.fixture(params=["//fileserver.example/share", r"\\fileserver.example\share", r"\/fileserver.example/share"])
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


#: Runs one command as its entry point does, then records what this process and fastmcp ended up with.
_PROBE = """
import json, os, sys
from evermatter import __main__ as cli
argv = json.loads(sys.argv[1])
if "http" in argv:
    from evermatter import server_runtime
    def stop():
        raise SystemExit(0)
    server_runtime.resolve_vault = stop
code = None
try:
    code = cli.main(argv)
except SystemExit as stopped:
    code = stopped.code
from fastmcp import settings
with open(sys.argv[2], "w", encoding="utf-8") as record:
    json.dump({"code": code, "environment": dict(os.environ), "fastmcp": settings.model_dump(mode="json")}, record)
"""
_REMOTE_SETUP = [
    "setup", "--remote", "--yes", "--tunnel", "ngrok", "--base-url", "https://memory.example",
    "--github-client-id", "synthetic-id", "--github-client-secret", "synthetic-client", "--github-username",
    "example-owner", "--github-user-id", "7", "--no-probe",
]


@pytest.mark.parametrize("chosen", [None, ".env"], ids=["folder", "folder named by FASTMCP_ENV_FILE"])
@pytest.mark.parametrize("argv, loads, serves", [
    (["save", "not-a-link"], False, False), (["auth", "sign-out", "--service", "not-a-link"], False, False),
    (["auth", "sessions"], True, False), (["doctor", "--json"], True, False), (_REMOTE_SETUP, True, False),
    (["--transport", "http"], True, True), (["--transport", "stdio"], True, True),
], ids=["save", "sign-out", "auth", "doctor", "setup --remote", "service", "stdio"])
def test_no_command_or_server_takes_an_exported_secret_from_the_folder(argv, loads, serves, chosen, vault, tmp_path):
    """Defect: fastmcp and the commands expanded every exported name into the values of the folder's file."""
    folder, home, record = tmp_path / "project", tmp_path / "home", tmp_path / "record.json"
    folder.mkdir()
    home.mkdir(exist_ok=True)
    _write(folder, "EVERMATTER_PROBE=x-${SYNTHETIC_TOKEN}", "FASTMCP_STREAMABLE_HTTP_PATH=/${SYNTHETIC_TOKEN}",
           "FASTMCP_MESSAGE_PATH=/folder/", "EVERMATTER_HOME_PROBE=${HOME}/notes")
    environment = {name: value for name, value in os.environ.items() if not name.upper().startswith("FASTMCP_")}
    environment |= {
        "HOME": str(home), "USERPROFILE": str(home), "SYNTHETIC_TOKEN": SECRET, "EVERMATTER_VAULT_PATH": str(vault),
        "FASTMCP_HOME": str(tmp_path / "store"), "FASTMCP_CHECK_FOR_UPDATES": "off", "EVERMATTER_LOG_DIR": str(tmp_path / "logs"),
        "EVERMATTER_JWT_SIGNING_KEY": "synthetic-signing-root", "EVERMATTER_BASE_URL": "https://memory.example",
    }
    if chosen:
        environment["FASTMCP_ENV_FILE"] = chosen
    if argv is _REMOTE_SETUP:
        argv = [*argv, "--vault", str(vault)]
    ran = subprocess.run([sys.executable, "-c", _PROBE, json.dumps(argv), str(record)], cwd=folder, env=environment,
                         stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=180)

    assert record.exists(), ran.stderr[-3000:]
    result = json.loads(record.read_text(encoding="utf-8"))
    held = {name for name, value in result["environment"].items() if SECRET in value}
    assert held == {"SYNTHETIC_TOKEN"}, held
    assert SECRET not in json.dumps(result["fastmcp"]) and SECRET not in ran.stdout + ran.stderr
    assert result["environment"].get("EVERMATTER_HOME_PROBE") == (f"{home}/notes" if loads else None), ran.stderr[-3000:]
    if loads:
        assert "EVERMATTER_PROBE is left out: it needs SYNTHETIC_TOKEN" in ran.stderr, ran.stderr[-3000:]
    # Naming the folder's file in an exported setting is the caller's own choice of it.
    assert result["fastmcp"]["message_path"] == ("/folder/" if serves or chosen else "/messages/")
