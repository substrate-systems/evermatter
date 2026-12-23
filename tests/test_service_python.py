"""The Python that a service runs on, and the doctor line about its SQLite."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from evermatter import doctor, service_python


@pytest.mark.parametrize(
    ("version", "fixed"),
    [((3, 44, 5), False), ((3, 44, 6), True), ((3, 45, 1), False), ((3, 50, 6), False), ((3, 50, 7), True),
     ((3, 51, 2), False), ((3, 51, 3), True), ((3, 53, 1), True)],
)
def test_only_a_sqlite_with_the_wal_reset_fix_counts(version: tuple[int, ...], fixed: bool) -> None:
    """A version taken for fixed would let two writers damage the store."""
    assert service_python.wal_reset_fixed(version) is fixed


def test_the_tool_judges_the_interpreter_that_runs_it(tmp_path: Path) -> None:
    """The scripts run this file under the service's own interpreter; the caller's SQLite says nothing about it."""
    ran = subprocess.run([sys.executable, "-I", service_python.__file__], capture_output=True, text=True, check=False)
    assert ran.stdout.strip() == sqlite3.sqlite_version
    assert ran.returncode == (0 if service_python.wal_reset_fixed(sqlite3.sqlite_version_info) else 3)
    assert service_python.sqlite_of(sys.executable) == sqlite3.sqlite_version_info
    assert service_python.sqlite_of(tmp_path / "removed") is None


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[int, ...] | None]:
    """An installed unit on `/service/bin/python`, with the SQLite that each interpreter reports."""
    monkeypatch.setattr(doctor.platform, "system", lambda: "Linux")
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    unit = tmp_path / "systemd" / "user" / "evermatter.service"
    unit.parent.mkdir(parents=True)
    unit.write_text('[Service]\nExecStart="/service/bin/python" -m evermatter --transport streamable-http\n')
    monkeypatch.setattr(doctor, "_posix_process_samples", lambda: [])
    reported: dict[str, tuple[int, ...] | None] = {}
    monkeypatch.setattr(service_python, "sqlite_of", lambda python: reported.get(str(python)))
    return reported


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX unit")
def test_doctor_names_the_sqlite_and_the_upgrade_that_replaces_it(service) -> None:
    """A failure here would stop the upgrade that repairs it, because upgrades run doctor before they start."""
    service["/service/bin/python"] = (3, 50, 4)
    check = doctor._check_service_sqlite()
    assert (check.id, check.status) == ("service.sqlite", "warn")
    assert "SQLite 3.50.4, too old for the Rust save core" in check.message
    assert "scripts/upgrade.sh" in check.remediation and "uv self update" in check.remediation

    service["/service/bin/python"] = (3, 53, 1)
    check = doctor._check_service_sqlite()
    assert check.status == "pass" and "SQLite 3.53.1" in check.message

    service["/service/bin/python"] = None
    assert doctor._check_service_sqlite().status == "warn"


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX unit")
def test_doctor_reports_the_build_that_the_worker_loaded(service, monkeypatch: pytest.MonkeyPatch) -> None:
    """uv can move the interpreter while the worker runs. Reading only the installed one would call an old worker new."""
    command = "/service/bin/python -m evermatter --transport streamable-http"
    monkeypatch.setattr(doctor, "_posix_process_samples", lambda: [(41, 1, "/other/python -m x", 1), (42, 1, command, 1)])
    monkeypatch.setattr(doctor.os, "readlink", {"/proc/42/exe": "/uv/cpython-3.13.12/bin/python3.13"}.__getitem__)
    service |= {"/service/bin/python": (3, 53, 1), "/uv/cpython-3.13.12/bin/python3.13": (3, 50, 4)}
    check = doctor._check_service_sqlite()
    assert check.status == "warn"
    assert "SQLite 3.50.4" in check.message
    assert check.remediation.startswith("Restart the service.")


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX unit")
def test_doctor_never_runs_a_service_wrapper_and_needs_no_service(service, tmp_path: Path) -> None:
    """Running an operator's own start script to ask for its SQLite would start a second service."""
    service["/service/start.sh"] = (3, 50, 4)
    unit = tmp_path / "systemd" / "user" / "evermatter.service"
    unit.write_text("[Service]\nExecStart=/service/start.sh --port 8765\n")
    assert doctor._check_service_sqlite() is None
    unit.unlink()
    assert doctor._check_service_sqlite() is None
