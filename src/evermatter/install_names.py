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

import argparse
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

NEW, OLD = (
    "evermatter",
    "exomem",
)  # the closed pair of names this rename design fixes (D6, task 5.4)
JOURNAL_FOLDERS = ("local-imports", "cloud-imports")
LOCAL_IMPORT_JOURNALS = JOURNAL_FOLDERS[0]
CLOUD_IMPORT_CHECKPOINTS = JOURNAL_FOLDERS[1]

# A managed (`--seamless`) unit's runtime directory. These mirror ReleaseRecords.ACTIVE and PENDING,
# managed_stop.INTENT_NAME and managed_runtime.LAUNCHER_REFRESH_RECEIPT, because this file runs standalone;
# tests/test_install_names.py keeps them in step. Each open record names the old unit and paths, so a move
# waits until the step it names finishes.
MANAGED_ACTIVE_RECORD = "active.json"
MANAGED_OPEN_RECORDS = {
    "transition.json": "Finish it with `bash scripts/upgrade.sh --resume`",
    "stop-intent.json": "Finish the recorded stop with `bash scripts/upgrade.sh --refresh-launcher --resume-stopped-transition`",
    "launcher-refresh.json": "Finish it with `bash scripts/upgrade.sh --refresh-launcher --resume-stopped-transition`",
}
# The lock every managed upgrade, install and `evermatter move-state` takes (service_upgrade, _service-common.sh).
MANAGED_OPERATOR_LOCK = "operator.lock"


@dataclass(frozen=True)
class PosixInstall:
    name: str
    service_id: str
    unit_path: Path
    config_root: Path
    default_service_root: Path


#: The reparse tag that marks a Windows junction (a mount point): the package's one copy, kept in this stdlib-only
#: module so that the installer's standalone run and every walk read the same value. `stat` names it only on
#: Windows; the fallback is the value that Windows documents, so a modelled `lstat` reads alike on any platform.
JUNCTION_TAG = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def is_junction(info: os.stat_result) -> bool:
    """Whether an `lstat` result is a Windows junction's, by its reparse tag. No other platform reports a tag."""
    return getattr(info, "st_reparse_tag", None) == JUNCTION_TAG


def is_link(path: Path) -> bool:
    """Whether `path` is a symbolic link or, on Windows, a directory junction. It never follows the path."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or is_junction(info)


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
            target = "\\\\" + target[len("\\\\?\\UNC\\") :]
        elif target.startswith("\\\\?\\"):
            target = target[len("\\\\?\\") :]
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


# --- explicit move/undo -----------------------------------------------------

SETTLE_SECONDS = 2.0


def _scalar_path(value: str) -> str:
    escaped = {" ": "\\x20", "\t": "\\x09", "\n": "\\x0a", "\r": "\\x0d", "\\": "\\x5c"}
    return "".join(escaped.get(char, char) for char in value)


def _exec_path(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _systemd_literal_path(value: str) -> str:
    # managed_stop._systemd_literal also doubles `%` in the stop drop-in's ExecStop words.
    return _exec_path(value).replace("%", "%%")


def _rename_unit(text: str, src_id: str, dst_id: str) -> str:
    """Rename the unit's own name where the installer renders it, keeping every other byte.

    That is the managed ExecStart's `--unit-name <id>.service` and the last word of the managed stop drop-in's
    ExecStop, which the installer and the unattended upgrade pass as the bare service id (managed_stop accepts
    either form). The next `install-helper` run accepts the drop-in only when it matches its own rendering.
    """
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        end = line[len(body) :]
        if body.startswith("ExecStart="):
            words = body.split(" ")
            for position in range(len(words) - 1):
                if words[position] == "--unit-name" and words[position + 1] == f"{src_id}.service":
                    words[position + 1] = f"{dst_id}.service"
            body = " ".join(words)
        elif body.startswith("ExecStop="):
            for old, new in ((f'"{src_id}"', f'"{dst_id}"'), (f'"{src_id}.service"', f'"{dst_id}.service"')):
                if body.endswith(" " + old):
                    body = body[: -len(old)] + new
                    break
        lines[index] = body + end
    return "".join(lines)


def _substitute(text: str, src: Path, dst: Path) -> str:
    pairs = []
    for encode in (str, _scalar_path, _exec_path, _systemd_literal_path, xml_escape):
        pairs.append((encode(str(src)), encode(str(dst))))
    for old, new in pairs:
        text = re.sub(re.escape(old) + r"(?=[/\"'<\s]|$)", lambda _m, n=new: n, text)
    return text


def _atomic_write(path: Path, data: bytes, mode: int | None = None) -> None:
    tmp = path.with_name(path.name + ".move-tmp")
    tmp.write_bytes(data)
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, encoding="utf-8", errors="replace", capture_output=True, check=False)


def _wait(predicate, seconds: float = 8.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


# How a move carries each `systemctl is-enabled` answer over to the renamed unit: the extra
# `enable`/`disable` arguments, or None when there is nothing to carry (`static` has no [Install]
# section, so the renamed unit is static too). Any other answer (`indirect`, `linked`, `masked`,
# `alias`, `generated`, `transient`) is set up outside this installer, so the move refuses it.
ENABLEMENT_ARGS: dict[str, list[str] | None] = {
    "enabled": [],
    "enabled-runtime": ["--runtime"],
    "disabled": None,
    "static": None,
}


def _linux_state(service: str) -> tuple[bool, str]:
    show = _run(["systemctl", "--user", "show", service, "--property", "ActiveState", "--value"])
    enabled = _run(["systemctl", "--user", "is-enabled", service])
    active = show.returncode == 0 and show.stdout.strip() in {"active", "activating"}
    return active, enabled.stdout.strip() or "disabled"


def _linux_pid(service: str) -> str:
    result = _run(["systemctl", "--user", "show", service, "--property", "MainPID", "--value"])
    return result.stdout.strip()


def _linux_active(service: str) -> bool:
    result = _run(["systemctl", "--user", "show", service, "--property", "ActiveState", "--value"])
    return result.returncode == 0 and result.stdout.strip() == "active"


def _darwin_loaded(label: str) -> bool:
    return _run(["launchctl", "print", f"gui/{os.getuid()}/{label}"]).returncode == 0


def _darwin_running(label: str) -> tuple[bool, str]:
    result = _run(["launchctl", "print", f"gui/{os.getuid()}/{label}"])
    pid = re.search(r"(?m)^\s*pid\s*=\s*([0-9]+)\s*$", result.stdout)
    running = result.returncode == 0 and pid is not None and "state = running" in result.stdout
    return running, pid.group(1) if pid else ""


def _managed_unit(text: str) -> bool:
    return (
        # nosemgrep: ep-lexical-intent -- matches the ExecStart line this installer renders for a managed unit, not free text.
        re.search(r"(?:^|\s)-m\s+(?:evermatter|exomem)\.service_manager\s+serve(?:\s|$)", text)
        is not None
    )


def _interpreter_from_unit(text: str) -> Path | None:
    match = re.search(r'^ExecStart="?([^"\s]*?/\.venv/bin/python)"?', text, re.MULTILINE)
    return Path(match.group(1)) if match else None


def _service_root_from_unit(text: str) -> Path | None:
    python = _interpreter_from_unit(text)
    if python is None or not str(python).endswith("/.venv/bin/python"):
        return None
    return python.parent.parent.parent


def _make_link(link: Path, target: Path) -> None:
    # Release boundary: an older release, an old hook, and console-script shebangs in the moved venv
    # still name the old paths; this link serves them until the Removal review.
    os.symlink(os.path.relpath(target, link.parent), link)


def _rewrite_pair(
    path: Path,
    pairs: list[tuple[Path, Path]],
    original: dict[Path, tuple[bytes, int]],
    units: tuple[str, str] | None = None,
) -> None:
    if not path.is_file() or path in original:
        return
    data, mode = path.read_bytes(), stat.S_IMODE(path.stat().st_mode)
    original[path] = (data, mode)
    text = data.decode("utf-8")
    for src, dst in pairs:
        text = _substitute(text, src, dst)
    if units is not None:
        text = _rename_unit(text, *units)
    _atomic_write(path, text.encode("utf-8"), mode)


def _moved(value: str, pairs: list[tuple[Path, Path]]) -> str:
    for src, dst in pairs:
        if _inside(Path(value), src):
            return str(dst) + os.path.normpath(value)[len(os.path.normpath(src)) :]
    return value


def _rewrite_record(
    path: Path, pairs: list[tuple[Path, Path]], original: dict[Path, tuple[bytes, int]]
) -> None:
    """Point every path a managed release record names inside a moving root at its new place.

    The supervisor and the unattended upgrade compare the recorded interpreter with the unit's as text, so a
    path left on the old link would read as a different release. Written as managed_stop.write_record writes.
    """
    if not path.is_file() or is_link(path) or path in original:
        return
    data, mode = path.read_bytes(), stat.S_IMODE(path.stat().st_mode)

    def move(value):
        if isinstance(value, dict):
            return {key: move(item) for key, item in value.items()}
        if isinstance(value, list):
            return [move(item) for item in value]
        return _moved(value, pairs) if isinstance(value, str) and os.path.isabs(value) else value

    record = json.loads(data.decode("utf-8"))
    moved = move(record)
    if moved == record:
        return
    original[path] = (data, mode)
    _atomic_write(path, (json.dumps(moved, sort_keys=True) + "\n").encode("utf-8"), mode)


def _managed_runtime_dir(unit_text: str) -> Path | None:
    """The `--runtime-dir` a managed unit's ExecStart passes its supervisor, or None."""
    for line in unit_text.splitlines():
        if not line.startswith("ExecStart="):
            continue
        try:
            words = shlex.split(line.partition("=")[2])
            found = Path(words[words.index("--runtime-dir") + 1])
        except (ValueError, IndexError):
            return None
        return found if found.is_absolute() else None
    return None


def _move_linux(
    src: PosixInstall, dst: PosixInstall, move_service_root: bool, undo: bool, actions: list
) -> list[tuple[Path, Path]]:
    moved = _linux_roots(src, dst, move_service_root)
    for source, target in moved:
        if undo:
            if links_to(target, source):
                target_text = os.readlink(target)
                target.unlink()
                actions.append(("link", target, target_text))
            elif os.path.lexists(target):
                raise RuntimeError(f"destination still exists: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(source, target)
            actions.append(("rename", target, source))
        else:
            if os.path.lexists(target):
                raise RuntimeError(f"destination already exists: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(source, target)
            actions.append(("rename", target, source))
            _make_link(source, target)
            actions.append(("newlink", source, None))
    return moved


def _linux_roots(
    src: PosixInstall, dst: PosixInstall, move_service_root: bool
) -> list[tuple[Path, Path]]:
    moved = [(src.config_root, dst.config_root)]
    if move_service_root:
        moved.append((src.default_service_root, dst.default_service_root))
    return moved


def _dropins(install: PosixInstall) -> Path:
    return install.unit_path.with_name(install.unit_path.name + ".d")


def _inside(path: Path, root: Path) -> bool:
    path_text, root_text = os.path.normpath(path), os.path.normpath(root)
    return path_text == root_text or path_text.startswith(root_text + os.sep)


def _darwin_entries(root: Path) -> list[Path]:
    return (
        [entry for entry in root.iterdir() if entry.name not in JOURNAL_FOLDERS]
        if root.is_dir()
        else []
    )


def _move_darwin(
    src: PosixInstall, dst: PosixInstall, undo: bool, actions: list
) -> list[tuple[Path, Path]]:
    moved = []
    if undo:
        # Undoing, the links sit in the old root (`dst`) and point into the new root (`src`).
        for link in _darwin_entries(dst.config_root):
            target = (
                Path(os.path.normpath(link.parent / os.readlink(link))) if is_link(link) else None
            )
            if target is None or not _inside(target, src.config_root):
                continue
            target_text = os.readlink(link)
            link.unlink()
            actions.append(("link", link, target_text))
            os.rename(target, link)
            actions.append(("rename", link, target))
            moved.append((target, link))
    else:
        dst.config_root.mkdir(parents=True, exist_ok=True)
        actions.append(("mkdir", dst.config_root, None))
        for entry in _darwin_entries(src.config_root):
            target = dst.config_root / entry.name
            if os.path.lexists(target):
                raise RuntimeError(f"destination already exists: {target}")
            os.rename(entry, target)
            actions.append(("rename", target, entry))
            _make_link(entry, target)
            actions.append(("newlink", entry, None))
            moved.append((entry, target))
    return moved


def _rollback(actions: list) -> list[str]:
    errors = []
    for kind, path, extra in reversed(actions):
        try:
            if kind == "rename":
                if os.path.lexists(path):
                    os.rename(path, extra)
            elif kind == "newlink" and is_link(path):
                path.unlink()
            elif kind == "link" and not os.path.lexists(path):
                os.symlink(extra, path)
            elif kind == "mkdir":
                try:
                    path.rmdir()
                except OSError:
                    pass
            elif kind == "restore":
                _atomic_write(path, *extra)
            elif kind == "remove":
                if os.path.lexists(path):
                    path.unlink()
        except OSError as error:
            errors.append(f"{path}: {error}")
    return errors


def _unattended_run_units(install: PosixInstall, name: str) -> list[str]:
    """The transient units an unattended upgrade of this install runs as (scripts/_unattended-upgrade.sh).

    This release's upgrade.sh names the unit `<name>-unattended-upgrade-<id>.service`; earlier releases always
    used the `exomem` prefix.
    """
    return sorted({f"{prefix}-unattended-upgrade-{install.service_id}.service" for prefix in (name, OLD)})


def _posix_move(direction: str, platform: str, receipt: str | None) -> int:
    moving = direction == "move"
    src_name, dst_name = (OLD, NEW) if moving else (NEW, OLD)
    src = posix_install(platform, src_name, Path.home(), os.environ)
    dst = posix_install(platform, dst_name, Path.home(), os.environ)
    decided = posix_name(platform, Path.home(), os.environ)
    if os.path.lexists(src.unit_path) and os.path.lexists(dst.unit_path):
        print(_torn_message(platform, Path.home()))
        return 1
    if moving and decided == NEW and os.path.lexists(dst.unit_path):
        print("This install already uses the new names.")
        return 0
    if decided != src_name or not os.path.lexists(src.unit_path):
        print(f"Cannot {direction} this install: no {src_name} service unit is installed.")
        return 1
    if not moving and os.path.lexists(dst.unit_path):
        print("Cannot undo the move: the old service unit already exists.")
        return 1
    unit_text = src.unit_path.read_text(encoding="utf-8")
    runtime: Path | None = None
    if _managed_unit(unit_text):
        runtime = _managed_runtime_dir(unit_text)
        if runtime is None or not os.path.isdir(runtime) or is_link(runtime):
            print(
                f"Cannot {direction} this install: its managed runtime directory could not be read from {src.unit_path}."
            )
            return 1
    if not moving:
        if platform == "Linux":
            evidence = links_to(dst.config_root, src.config_root)
        else:
            evidence = any(
                is_link(entry) and _inside(entry.parent / os.readlink(entry), src.config_root)
                for entry in _darwin_entries(dst.config_root)
            )
        if not evidence:
            print("This install was not moved from the old names, so there is nothing to undo.")
            return 1
    locks = _lock_units(src, dst, runtime)
    if isinstance(locks, str):
        print(f"Cannot {direction} this install: {locks}")
        return 1
    try:
        # Checked under the unit and operator locks, so no install or upgrade can leave a record after this check.
        if receipt and os.path.lexists(receipt):
            print("Cannot move this install: a failed install transition is waiting to resume.")
            return 1
        for name, finish in MANAGED_OPEN_RECORDS.items() if runtime is not None else ():
            if os.path.lexists(runtime / name):
                print(
                    f"Cannot {direction} this install: the managed service has an unfinished operation "
                    f"({runtime / name}). {finish}, then ask for the {direction} again."
                )
                return 1
        # A run from this release holds the unit's installer lock throughout. One from an earlier release holds the
        # operator lock only while it stops and stages, so its transient unit is the evidence that it still runs.
        run_units = _unattended_run_units(src, src_name) if platform == "Linux" else []
        for run_unit in run_units:
            if _run(["systemctl", "--user", "is-active", run_unit]).returncode == 0:
                print(
                    f"Cannot {direction} this install: an unattended upgrade is running as {run_unit}. Wait for it to "
                    f"finish (follow it with: journalctl --user -u {run_unit} -f), then ask for the {direction} again."
                )
                return 1
        enable_args: list[str] | None = None
        if platform == "Linux":
            active, enablement = _linux_state(src.service_id)
            if enablement not in ENABLEMENT_ARGS:
                print(
                    f"Cannot {direction} this install: systemd reports {src.service_id}.service as '{enablement}', "
                    "which was set up outside this installer. Make it plainly enabled or disabled first."
                )
                return 1
            enable_args = ENABLEMENT_ARGS[enablement]
        else:
            active = _darwin_loaded(src.service_id)
        unit_bytes = src.unit_path.read_bytes()
        unit_mode = stat.S_IMODE(src.unit_path.stat().st_mode)
        service_root = _service_root_from_unit(unit_text)
        move_service_root = service_root == src.default_service_root
        if platform == "Linux":
            missing = [
                source
                for source, _target in _linux_roots(src, dst, move_service_root)
                if not os.path.isdir(source)
            ]
            if missing:
                print(
                    f"Cannot {direction} this install: {missing[0]} is missing. "
                    "Repair it with `bash scripts/install-service.sh`, then ask for the move again."
                )
                return 1
        if moving:
            occupied = [dst.config_root] + ([dst.default_service_root] if move_service_root else [])
            if platform == "Darwin":
                occupied = [
                    dst.config_root / entry.name for entry in _darwin_entries(src.config_root)
                ]
            else:
                occupied.append(_dropins(dst))
            occupied = [path for path in occupied if os.path.lexists(path)]
            if occupied:
                print(f"Cannot move this install: destination already exists: {occupied[0]}")
                return 1
        elif platform == "Linux" and os.path.lexists(_dropins(dst)):
            print(f"Cannot undo the move: {_dropins(dst)} already exists.")
            return 1
        actions: list = []
        original: dict[Path, tuple[bytes, int]] = {}
        try:
            if active:
                if platform == "Linux":
                    stopped = _run(
                        ["systemctl", "--user", "stop", src.service_id]
                    ).returncode == 0 and _wait(lambda: not _linux_active(src.service_id))
                else:
                    stopped = _run(
                        ["launchctl", "bootout", f"gui/{os.getuid()}/{src.service_id}"]
                    ).returncode == 0 and _wait(lambda: not _darwin_loaded(src.service_id))
                if not stopped:
                    if platform == "Linux":
                        _run(["systemctl", "--user", "start", src.service_id])
                    else:
                        _run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(src.unit_path)])
                    raise RuntimeError("could not stop the service; nothing moved")
            if platform == "Linux":
                _move_linux(src, dst, move_service_root, not moving, actions)
            else:
                _move_darwin(src, dst, not moving, actions)
            pairs = [(src.config_root, dst.config_root)]
            if move_service_root:
                pairs.append((src.default_service_root, dst.default_service_root))
            for name in ("service.env", "launchd-environment.xml"):
                _rewrite_pair(dst.config_root / name, pairs, original)
            if runtime is not None:
                _rewrite_record(
                    Path(_moved(str(runtime), pairs)) / MANAGED_ACTIVE_RECORD, pairs, original
                )
            units = (src.service_id, dst.service_id)
            text = unit_text
            for old_path, new_path in pairs:
                text = _substitute(text, old_path, new_path)
            if platform == "Linux":
                text = _rename_unit(text, *units)
            if platform == "Darwin":
                # The installer renders this plist from its own template; plistlib would reformat it, and the
                # undo must restore the exact bytes, so only the Label value is edited in place.
                text = re.sub(  # nosemgrep: ep-regex-over-markup -- see the comment above.
                    r"(<key>Label</key>\s*<string>)com\." + re.escape(src_name) + r"(</string>)",
                    r"\1com." + dst_name + r"\2",
                    text,
                )
            _atomic_write(dst.unit_path, text.encode("utf-8"), unit_mode)
            actions.append(("remove", dst.unit_path, None))
            if platform == "Linux":
                if os.path.isdir(_dropins(src)) and not is_link(_dropins(src)):
                    os.rename(_dropins(src), _dropins(dst))
                    actions.append(("rename", _dropins(dst), _dropins(src)))
                    for conf in sorted(_dropins(dst).glob("*.conf")):
                        _rewrite_pair(conf, pairs, original, units)
                if enable_args is not None:
                    _run(["systemctl", "--user", "disable", src.service_id, *enable_args])
                src.unit_path.unlink()
                actions.append(("restore", src.unit_path, (unit_bytes, unit_mode)))
                reloaded = _run(["systemctl", "--user", "daemon-reload"]).returncode == 0
                if enable_args is not None:
                    reloaded = (
                        _run(
                            ["systemctl", "--user", "enable", dst.service_id, *enable_args]
                        ).returncode
                        == 0
                        and reloaded
                    )
                if active:
                    if _run(
                        ["systemctl", "--user", "start", dst.service_id]
                    ).returncode != 0 or not _wait(lambda: _linux_active(dst.service_id), 3):
                        raise RuntimeError("the renamed service did not start")
                    pid = _linux_pid(dst.service_id)
                    time.sleep(SETTLE_SECONDS)
                    if not _linux_active(dst.service_id) or _linux_pid(dst.service_id) != pid:
                        raise RuntimeError("the renamed service did not stay running")
                if not reloaded:
                    raise RuntimeError("systemd could not reload or enable the renamed service")
            else:
                src.unit_path.unlink()
                actions.append(("restore", src.unit_path, (unit_bytes, unit_mode)))
                if active:
                    if (
                        _run(
                            ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(dst.unit_path)]
                        ).returncode
                        != 0
                    ):
                        raise RuntimeError("the renamed service did not bootstrap")
                    running, pid = _darwin_running(dst.service_id)
                    if not running:
                        raise RuntimeError("the renamed service did not start")
                    time.sleep(SETTLE_SECONDS)
                    later, later_pid = _darwin_running(dst.service_id)
                    if not later or later_pid != pid:
                        raise RuntimeError("the renamed service did not stay running")
        except (OSError, RuntimeError, ValueError, UnicodeError) as error:
            if platform == "Linux":
                _run(["systemctl", "--user", "stop", dst.service_id])
                _run(["systemctl", "--user", "disable", dst.service_id, *(enable_args or [])])
            else:
                _run(["launchctl", "bootout", f"gui/{os.getuid()}/{dst.service_id}"])
            errors = []
            for path, (data, mode) in original.items():
                if os.path.lexists(path):
                    try:
                        _atomic_write(path, data, mode)
                    except OSError as restore_error:
                        errors.append(f"{path}: {restore_error}")
            errors += _rollback(actions)
            errors += _reactivate(platform, src, active, enable_args)
            if errors:
                print(
                    f"The {direction} failed ({error}) and rollback also failed: {'; '.join(errors)}. The service is stopped."
                )
                return 2
            print(
                f"The {direction} failed at activation: {error}. Everything was put back, and the install runs under its old names."
            )
            return 1
        # A failed run under the old names would stay in the failed-units list, because the next run resets only
        # its own name. Its journal and the run report keep the outcome.
        for run_unit in run_units:
            _run(["systemctl", "--user", "reset-failed", run_unit])
        if moving:
            print("Moved this install to the new names.")
            print(f"Unit: {dst.unit_path}")
            print(f"Config root: {dst.config_root}")
            if move_service_root:
                print(f"Service root: {dst.default_service_root}")
            else:
                print(f"Service root stayed in place: {service_root}")
            if runtime is not None:
                print(f"Managed runtime: {_moved(str(runtime), pairs)}")
            if platform == "Darwin":
                print("Journal folders stayed in place under the old Application Support root.")
            print("Undo: bash scripts/install-service.sh --undo-move-to-new-names")
        else:
            print("Moved this install back to the old names.")
            if platform == "Linux" and move_service_root:
                try:
                    src.default_service_root.parent.rmdir()
                except OSError:
                    pass
            elif platform == "Darwin":
                try:
                    src.config_root.rmdir()
                except OSError:
                    pass
        return 0
    finally:
        for descriptor in locks:
            os.close(descriptor)


def _lock_units(
    src: PosixInstall, dst: PosixInstall, runtime: Path | None = None
) -> list[int] | str:
    """Hold both units' installer locks (`<unit>.install.lock`, as install-service.sh and upgrade.sh take them).

    A managed install's operator lock is held too, so no upgrade runs while its paths move.
    A symlinked lock path is refused, as the installer refuses it. A str is the reason a lock is unavailable.
    """
    if os.name != "posix":
        return []
    import fcntl  # POSIX-only; this module is also imported on Windows for the machine-wide folder

    held: list[int] = []
    paths = [f"{src.unit_path}.install.lock", f"{dst.unit_path}.install.lock"]
    if runtime is not None:
        paths.append(str(runtime / MANAGED_OPERATOR_LOCK))

    def release(reason: str) -> str:
        for descriptor in held:
            os.close(descriptor)
        return reason

    try:
        src.unit_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        return release(f"could not create {src.unit_path.parent} ({error.strerror}).")
    for path in paths:
        try:
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError as error:
            return release(
                f"could not open its lock file {path} ({error.strerror}); the lock must be a regular file, not a link."
            )
        held.append(descriptor)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return release(
                f"its lock file {path} is not a regular file that this account owns with mode 0600. "
                "Give it that owner and mode, then ask again."
            )
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return release(
                "another installer, upgrade or name move holds its lock. Let it finish, then ask again."
            )
    return held


def _reactivate(
    platform: str, install: PosixInstall, active: bool, enable_args: list[str] | None
) -> list[str]:
    """Bring the restored unit back as it was; each failure is returned, so the report stays honest."""
    errors = []
    if platform == "Linux":
        if _run(["systemctl", "--user", "daemon-reload"]).returncode != 0:
            errors.append("systemctl --user daemon-reload failed")
        if (
            enable_args is not None
            and _run(["systemctl", "--user", "enable", install.service_id, *enable_args]).returncode
            != 0
        ):
            errors.append(f"could not re-enable {install.service_id}.service")
        if active and (
            _run(["systemctl", "--user", "start", install.service_id]).returncode != 0
            or not _wait(lambda: _linux_active(install.service_id), 3)
        ):
            errors.append(f"{install.service_id}.service did not start again")
    elif active and (
        _run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(install.unit_path)]).returncode
        != 0
        or not _darwin_running(install.service_id)[0]
    ):
        errors.append(f"{install.service_id} did not start again")
    return errors


def _torn_message(platform: str, home: Path) -> str:
    """Both units are installed: an earlier move or undo stopped part-way. Name both and the repair."""
    old = posix_install(platform, OLD, home, os.environ)
    new = posix_install(platform, NEW, home, os.environ)
    if platform == "Linux":
        data_moved = links_to(old.config_root, new.config_root)
    else:
        data_moved = any(
            is_link(entry) and _inside(entry.parent / os.readlink(entry), new.config_root)
            for entry in _darwin_entries(old.config_root)
        )
    keep, drop = (new, old) if data_moved else (old, new)
    if platform == "Linux":
        repair = (
            f"systemctl --user disable --now {drop.service_id}.service && rm -- '{drop.unit_path}' && "
            f"systemctl --user daemon-reload && systemctl --user enable --now {keep.service_id}.service"
        )
    else:
        repair = (
            f"launchctl bootout gui/$(id -u)/{drop.service_id}; rm -- '{drop.unit_path}' && "
            f"launchctl bootstrap gui/$(id -u) '{keep.unit_path}'"
        )
    finish = "move" if data_moved else "undo"
    return (
        f"Both {old.unit_path} and {new.unit_path} are installed: an earlier {finish} stopped part-way. "
        f"The data is under the {keep.name} names, so finish the {finish} by removing the {drop.name} unit: {repair}"
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("direction", choices=("move", "undo"))
    parser.add_argument("--platform", required=True, choices=("Linux", "Darwin"))
    parser.add_argument("--transition-receipt")
    args = parser.parse_args(argv)
    return _posix_move(args.direction, args.platform, args.transition_receipt)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
