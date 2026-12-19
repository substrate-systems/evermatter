"""The installer-owned name decision and its bash, PowerShell and hook mirrors."""

from __future__ import annotations

import importlib.util
import os
import shutil
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import install_names, logging_config, machine_paths, mode
from evermatter.governance import authorization_custody

ROOT = Path(__file__).resolve().parents[1]
PWSH = shutil.which("pwsh")

POSIX_STATES = [
    ("fresh", install_names.NEW),
    ("old-unit", install_names.OLD),
    ("new-unit", install_names.NEW),
    ("both-units", install_names.NEW),
    ("moved", install_names.NEW),
    ("old-service-env", install_names.OLD),
    ("old-service-root", install_names.OLD),
    ("leftover-link", install_names.NEW),
]


def _load_hook(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "src" / "evermatter" / "_hooks" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _posix_fixture(platform: str, state: str, root: Path) -> tuple[Path, dict[str, str]]:
    home = root / "home"
    home.mkdir()
    environ = {
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_DATA_HOME": str(root / "data"),
    }
    old = install_names.posix_install(platform, install_names.OLD, home, environ)
    new = install_names.posix_install(platform, install_names.NEW, home, environ)
    if state in ("old-unit", "both-units"):
        old.unit_path.parent.mkdir(parents=True, exist_ok=True)
        old.unit_path.write_text("unit", encoding="utf-8")
    if state in ("new-unit", "both-units", "moved"):
        new.unit_path.parent.mkdir(parents=True, exist_ok=True)
        new.unit_path.write_text("unit", encoding="utf-8")
    if state == "moved":
        new.config_root.mkdir(parents=True)
        old.config_root.parent.mkdir(parents=True, exist_ok=True)
        old.config_root.symlink_to(new.config_root)
        new.default_service_root.mkdir(parents=True)
        if platform == "Linux":
            old.default_service_root.parent.mkdir(parents=True, exist_ok=True)
            old.default_service_root.symlink_to(new.default_service_root)
        # On Darwin the service root sits under the config root, so the config-root link already carries it.
    if state == "old-service-env":
        old.config_root.mkdir(parents=True)
        (old.config_root / "service.env").write_text("EVERMATTER_PORT=8765\n", encoding="utf-8")
    if state == "old-service-root":
        old.default_service_root.mkdir(parents=True)
    if state == "leftover-link":
        old.config_root.parent.mkdir(parents=True, exist_ok=True)
        old.config_root.symlink_to(new.config_root)
    return home, environ


@pytest.mark.parametrize("platform", ["Linux", "Darwin"])
@pytest.mark.parametrize(("state", "expected"), POSIX_STATES, ids=[state for state, _ in POSIX_STATES])
def test_posix_name_and_every_mirror_agree(
    platform: str,
    state: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home, environ = _posix_fixture(platform, state, tmp_path)

    decided = install_names.posix_name(platform, home, environ)
    install = install_names.current_posix_install(platform, home, environ)
    assert decided == expected
    assert install.name == expected

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if platform == "Darwin":
        uname = bin_dir / "uname"
        uname.write_text("#!/bin/sh\nif [ \"$1\" = -m ]; then echo x86_64; else echo Darwin; fi\n", encoding="utf-8")
        uname.chmod(uname.stat().st_mode | stat.S_IXUSR)
    shell_env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "XDG_CONFIG_HOME": environ["XDG_CONFIG_HOME"],
        "XDG_DATA_HOME": environ["XDG_DATA_HOME"],
    }
    script = (
        '. "$1/_service-common.sh"; '
        'printf "%s\\n" "$(evermatter_installer_name)" "$(evermatter_config_root)" '
        '"$(evermatter_default_service_root)" "$(evermatter_unit_file)"'
    )
    shell = subprocess.run(
        ["bash", "-c", script, "bash", str(ROOT / "scripts")],
        env=shell_env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    assert shell == [
        install.name,
        str(install.config_root),
        str(install.default_service_root),
        str(install.unit_path),
    ]

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", environ["XDG_CONFIG_HOME"])
    monkeypatch.setenv("XDG_DATA_HOME", environ["XDG_DATA_HOME"])
    monkeypatch.delenv("EVERMATTER_SERVICE_ENV", raising=False)
    credentials = _load_hook("evermatter_local_credentials")
    assert credentials.service_env_path(platform=platform) == install.config_root / "service.env"


WINDOWS_STATES = [
    ("fresh", install_names.NEW),
    ("old", install_names.OLD),
    ("new", install_names.NEW),
    ("both", install_names.NEW),
    ("moved", install_names.NEW),
    ("undone", install_names.OLD),
]


def _windows_fixture(state: str, root: Path) -> None:
    new, old = root / install_names.NEW, root / install_names.OLD
    if state in ("old", "both", "undone"):
        old.mkdir(parents=True)
    if state in ("new", "both", "moved"):
        new.mkdir(parents=True)
    if state == "moved":
        old.symlink_to(new, target_is_directory=True)
    if state == "undone":
        new.symlink_to(old, target_is_directory=True)


@pytest.mark.parametrize(("state", "expected"), WINDOWS_STATES, ids=[state for state, _ in WINDOWS_STATES])
def test_windows_machine_dir_and_hook_mirrors_agree(state: str, expected: str, tmp_path: Path) -> None:
    root = tmp_path / "machine"
    root.mkdir()
    _windows_fixture(state, root)

    decided = install_names.windows_machine_dir(root)
    assert decided == root / expected
    for hook in ("evermatter_capture_nudge", "evermatter_retrieve_nudge"):
        assert _load_hook(hook)._windows_machine_dir(root) == decided, hook


@pytest.mark.skipif(PWSH is None, reason="pwsh is not available")
def test_windows_machine_dir_powershell_mirror_agrees(tmp_path: Path) -> None:
    rows, expected = [], []
    for state, name in WINDOWS_STATES:
        root = tmp_path / state
        root.mkdir()
        _windows_fixture(state, root)
        rows.append(str(root))
        expected.append(str(root / name))
    script = (
        f". '{ROOT / 'scripts' / '_service-common.ps1'}'\n"
        "foreach ($root in @(" + ", ".join(f"'{row}'" for row in rows) + ")) {\n"
        "    Get-EvermatterMachineDir -Root $root\n"
        "}\n"
    )

    out = subprocess.run(
        [PWSH, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=300,
        check=True,
    ).stdout.split()

    assert out == expected


@pytest.mark.parametrize(("state", "expected"), [("old", install_names.OLD), ("fresh", install_names.NEW)])
def test_windows_python_readers_follow_the_machine_dir_decision(
    state: str,
    expected: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "machine"
    root.mkdir()
    if state == "old":
        (root / install_names.OLD).mkdir()
    monkeypatch.setenv("PROGRAMDATA", str(root))
    monkeypatch.delenv("ALLUSERSPROFILE", raising=False)
    monkeypatch.delenv("EVERMATTER_CONFIG_PATH", raising=False)
    monkeypatch.setattr(machine_paths, "system", lambda: "windows")
    monkeypatch.setattr(logging_config, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(authorization_custody, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(authorization_custody, "_windows_program_data_root", lambda: root)

    assert mode.config_path() == root / expected / "config.json"
    assert logging_config._user_log_dir() == root / expected / "logs"
    assert authorization_custody._standalone_host_control_root() == root / expected / "standalone-host-control-v1"


def test_the_managed_record_names_match_the_runtime_that_writes_them() -> None:
    """install_names runs standalone under the installed interpreter, so it mirrors these names. Fails when a
    runtime renames a record and the move would stop seeing an unfinished operation."""
    from evermatter import managed_runtime, managed_stop
    from evermatter.service_manager import ReleaseRecords

    assert install_names.MANAGED_ACTIVE_RECORD == ReleaseRecords.ACTIVE
    assert set(install_names.MANAGED_OPEN_RECORDS) == {
        ReleaseRecords.PENDING,
        managed_stop.INTENT_NAME,
        managed_runtime.LAUNCHER_REFRESH_RECEIPT,
    }
