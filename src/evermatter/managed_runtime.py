"""Where a managed service keeps its runtime records, read from its installed unit.

The command-line tool and doctor run outside the service. The unit's `ExecStart` is the one place that names
the runtime directory, so they read it there instead of guessing a location.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
import sys
from pathlib import Path
from typing import Any

#: The report of the latest unattended install. `scripts/upgrade.sh` writes the file by this name; keep them in step.
UNATTENDED_REPORT = "unattended-install.json"
LAUNCHER_REFRESH_RECEIPT = "launcher-refresh.json"
_MAX_REPORT_BYTES = 64 * 1024


def default_unit_path() -> Path:
    """The decided installer's Linux unit path."""
    try:
        from . import install_names
    except ImportError:  # service-transition-receipt.py can load this file standalone with runpy
        import importlib.util

        spec = importlib.util.spec_from_file_location("install_names", Path(__file__).with_name("install_names.py"))
        install_names = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = install_names
        spec.loader.exec_module(install_names)
    install = install_names.current_posix_install("Linux", Path.home(), os.environ)
    return install.unit_path


def launcher_recovery_required(runtime: Path) -> bool:
    """Treat every entry at the bound recovery path as held, including invalid records."""
    try:
        (runtime / LAUNCHER_REFRESH_RECEIPT).lstat()
    except FileNotFoundError:
        return False
    return True


def launcher_expected_placement(runtime: Path) -> tuple[Path, Path] | None:
    """The vault and state directory captured before a launcher refresh stopped the unit."""
    if sys.platform != "linux":
        return None  # The launcher receipt belongs to the systemd user unit.
    path = runtime / LAUNCHER_REFRESH_RECEIPT
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as receipt:
        info = os.fstat(receipt.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("launcher recovery placement is not in an owner-only regular file")
        raw = receipt.read(_MAX_REPORT_BYTES + 1)
    if len(raw) > _MAX_REPORT_BYTES:
        raise ValueError("launcher recovery placement exceeds the receipt limit")
    try:
        record = json.loads(raw)
        if not isinstance(record, dict) or type(record.get("schema_version")) is not int or record["schema_version"] != 1:
            raise ValueError("unrecognized receipt version")
        placement = tuple(record[field] for field in ("vault_root", "state_root"))
        if any(not isinstance(value, str) or "\0" in value or not Path(value).is_absolute() for value in placement):
            raise ValueError("invalid placement paths")
    except (ValueError, KeyError) as error:
        raise ValueError("launcher recovery placement could not be verified") from error
    # Keep the canonical names the launcher recorded. Resolving them again could accept a new symlink.
    return Path(placement[0]), Path(placement[1])


def runtime_dir(unit: Path | None = None) -> Path | None:
    """The runtime directory the managed unit passes its supervisor, or None when there is no such unit."""
    from .env_compat import is_module_command  # not at module level: service-transition-receipt.py runs this file standalone (runpy)

    try:
        text = (unit or default_unit_path()).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    for line in text.splitlines():
        if not line.startswith("ExecStart="):
            continue
        try:
            words = shlex.split(line.partition("=")[2])
            module_arg = 2 if words[1:2] == ["-I"] else 1
            if not is_module_command(words[module_arg:], "evermatter.service_manager", "serve"):
                continue
            found = Path(words[words.index("--runtime-dir") + 1])
        except (ValueError, IndexError):
            return None
        return found if found.is_absolute() else None
    return None


def active_worker_python(runtime: Path | None = None) -> str | None:
    """The interpreter of the worker release the supervisor serves, or None when it records none."""
    from .service_manager import ReleaseRecords

    runtime = runtime or runtime_dir()
    if runtime is None:
        return None
    try:
        active = ReleaseRecords(runtime).active()
    except (OSError, ValueError):
        return None
    python = (active or {}).get("python")
    return python if isinstance(python, str) and python else None


def read_unattended_report(runtime: Path) -> dict[str, Any] | None:
    """The latest unattended install's report, or None when none was written.

    Raises ValueError for a report another user could read or change, or one that is not a JSON object.
    """
    path = runtime / UNATTENDED_REPORT
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("the report is not an owner-only regular file")
    if info.st_size > _MAX_REPORT_BYTES:
        raise ValueError("the report is larger than any report this tool writes")
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict):
        raise ValueError("the report is not a JSON object")
    return report
