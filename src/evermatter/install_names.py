"""The installer's one name decision for its units, configuration and service runtime.

The POSIX decision is anchored on the installed unit, not on a directory: a directory anchor would
flip on an unmoved install, because `$XDG_DATA_HOME/evermatter` already exists for the CLI bin
directory and, on case-insensitive macOS, `Application Support/evermatter` (move-state's journal
home) is the same folder as `Application Support/Evermatter`. The machine-wide Windows folder is
directory-anchored instead, because the LocalSystem service and every account's CLI share it
(OpenSpec change `rename-stored-identifiers-to-evermatter`, design D6).

This module is stdlib-only and imports nothing from the package: the installer recovery paths run
it as a standalone file under the service's interpreter.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

NEW, OLD = "evermatter", "exomem"  # the closed pair of names this rename design fixes (D6, task 5.4)
JOURNAL_FOLDERS = ("local-imports", "cloud-imports")
LOCAL_IMPORT_JOURNALS = JOURNAL_FOLDERS[0]
CLOUD_IMPORT_CHECKPOINTS = JOURNAL_FOLDERS[1]


@dataclass(frozen=True)
class PosixInstall:
    name: str
    service_id: str
    unit_path: Path
    config_root: Path
    default_service_root: Path


def is_link(path: Path) -> bool:
    """Whether `path` is a symbolic link or, on Windows, a directory junction. It never follows the path."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return junction is not None and getattr(info, "st_reparse_tag", None) == junction


def links_to(link: Path, target: Path) -> bool:
    """Whether `link` is a link that resolves to where `target` resolves."""
    return is_link(link) and os.path.realpath(link) == os.path.realpath(target)


def links_through(path: Path, waypoint: Path) -> bool:
    """Whether following `path`'s own links reaches the `waypoint` path itself, not merely where it resolves."""
    waypoint, seen, current = Path(os.path.normpath(waypoint)), set(), path
    while is_link(current):
        if current in seen:
            return False
        seen.add(current)
        target = os.readlink(current)
        if target.startswith("\\\\?\\UNC\\"):
            target = "\\\\" + target[len("\\\\?\\UNC\\"):]
        elif target.startswith("\\\\?\\"):
            target = target[len("\\\\?\\"):]
        current = Path(os.path.normpath(current.parent / target))
        if current == waypoint:
            return True
    return False


def posix_install(platform: str, name: str, home: Path, environ: Mapping[str, str]) -> PosixInstall:
    """The installer-owned paths for one product name on Linux or Darwin (`uname -s` spelling)."""
    config_text = environ.get("XDG_CONFIG_HOME", "").strip()
    data_text = environ.get("XDG_DATA_HOME", "").strip()
    config_base = Path(config_text) if config_text else home / ".config"
    data_base = Path(data_text) if data_text else home / ".local" / "share"
    if platform == "Darwin":
        config_root = home / "Library" / "Application Support" / name.capitalize()
        return PosixInstall(
            name=name,
            service_id=f"com.{name}",
            unit_path=home / "Library" / "LaunchAgents" / f"com.{name}.plist",
            config_root=config_root,
            default_service_root=config_root / "service",
        )
    return PosixInstall(
        name=name,
        service_id=name,
        unit_path=config_base / "systemd" / "user" / f"{name}.service",
        config_root=config_base / name,
        default_service_root=data_base / name / "service",
    )


def _unlinked(path: Path) -> bool:
    return os.path.lexists(path) and not is_link(path) and not is_link(path.parent)


def posix_name(platform: str, home: Path, environ: Mapping[str, str]) -> str:
    """The installer's one POSIX product name, anchored on the installed unit."""
    new = posix_install(platform, NEW, home, environ)
    old = posix_install(platform, OLD, home, environ)
    if os.path.lexists(new.unit_path):
        return NEW
    if os.path.lexists(old.unit_path):
        return OLD
    if _unlinked(old.config_root / "service.env") or _unlinked(old.default_service_root):
        return OLD
    return NEW


def current_posix_install(platform: str, home: Path, environ: Mapping[str, str]) -> PosixInstall:
    return posix_install(platform, posix_name(platform, home, environ), home, environ)


def _is_real_directory(path: Path) -> bool:
    return os.path.isdir(path) and not is_link(path)


def windows_machine_dir(root: Path) -> Path:
    """The machine-wide Windows folder under `root` (%PROGRAMDATA%, never one account's state home)."""
    new, old = root / NEW, root / OLD
    if _is_real_directory(new) or (links_to(old, new) and not links_through(new, old)):
        return new
    if os.path.lexists(old):
        return old
    return new
