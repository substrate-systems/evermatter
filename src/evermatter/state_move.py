"""`evermatter move-state`: rename the machine-local product directories to the new name.

OpenSpec change `rename-stored-identifiers-to-evermatter`, design D6. On Linux, macOS and Windows
the command renames every location that `machine_paths` names from the `exomem` name to
`evermatter` (`--undo` renames them back) and leaves a link at each old path: a symbolic link on
POSIX, a directory junction on Windows. Each rename is one `os.rename`, atomic and free of extra
disk. The machine's one name decision (`machine_paths.name_for`) flips with the state home, so
every reader follows at once, and the links carry a stale path of an older release or an old hook
to the same data. What opens a stale path securely fails closed through a link, never on an empty
store, which is why each service's own state root setting is rewritten rather than left on the
link. `--undo` removes the old-path links and leaves a link at each new path, so a process the
scan missed writes through it into the restored store instead of recreating a real directory that
the name decision would prefer over it. The Windows machine-wide folder under %ProgramData% (the
mode config, logs and custody root) is planned to move through the installer path (task 5.4), not
this command; only the per-user locations move here.

The command moves nothing while the data may be in use. It finds every installed unit that runs the
product — systemd user units, launchd agents, and every Windows service whose application runs the
product, whatever its name — and stops each one whose state lies inside a moving location: its pin
names one, or it has no pin and follows the state home. Each is started again afterwards, whatever
happens between. A unit that merely wears the name but runs no product entry point and pins nothing
is left alone, and a unit pinned outside the moving locations is left running: neither touches the
state. The pins change all together or not at all: a
failed rewrite restores every pin already written before the renames revert, so no service restarts
onto a pin that names a store the rollback emptied. The command refuses when both names hold data,
when a rename would cross filesystems, while a service upgrade or install is unfinished or running,
while another process holds a lock or a file under a location, and while a unit names a moving path
where the command cannot rewrite it (an ExecStart argument, another environment setting or an
unreadable pin). A failed rename or link rolls back every location already moved, so no location
stays half-moved; on Windows a rename refused over open handles lands in that rollback too.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import functools
import glob
import importlib.metadata
import os
import plistlib
import re
import shlex
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import durable_write, env_compat, machine_paths, managed_runtime, service_state_binding


@dataclass(frozen=True)
class Move:
    """One location's rename, in the direction the command runs."""

    #: A stable key: `state-home`, `mode-config` or `journals:<folder>`.
    key: str
    label: str
    #: Where the data sits before the command changes anything.
    found: Path
    #: Where it sits when its rename runs. It differs from `found` only for the Windows journals,
    #: which sit inside the state home and so are reached under its new name once it has moved.
    src: Path
    dst: Path
    undo: bool
    #: The source's folder holds nothing else of ours, so a folder the move empties is removed.
    prune_parent: bool = False
    #: An undo also leaves a link at the new path, so a process the scan missed writes through it
    #: into the restored store instead of recreating a real directory the name rule would prefer.
    #: A revert of a forward move restores the old layout exactly, so `_revert` passes False.
    link_back: bool = True

    @property
    def old(self) -> Path:
        """The location under the old name, where the link sits once the location has moved."""
        return self.dst if self.undo else self.src

    @property
    def new(self) -> Path:
        return self.src if self.undo else self.dst


def plan(undo: bool = False) -> list[Move]:
    """The renames this machine's layout needs, in the order they run."""
    base, layout = machine_paths.state_base(), machine_paths.system()
    old_home, new_home = base / machine_paths.LEGACY_NAME, base / machine_paths.NAME
    pairs: list[tuple[str, str, Path, Path, Path, bool]] = [("state-home", "state directory", old_home, old_home, new_home, False)]
    if layout != "windows":  # the Windows mode config sits in the machine-wide directory, which this command does not move
        # The whole directory moves, so the link stays valid when the mode writer atomically replaces the file.
        old_config, new_config = (machine_paths.config_dir(name) for name in (machine_paths.LEGACY_NAME, machine_paths.NAME))
        pairs.append(("mode-config", "mode config directory", old_config, old_config, new_config, False))
    old_journals, new_journals = (machine_paths.journal_home(name) for name in (machine_paths.LEGACY_NAME, machine_paths.NAME))
    for folder in machine_paths.JOURNAL_FOLDERS:
        found = old_journals / folder
        src = _rebased(found, old_home, new_home)
        if src != new_journals / folder:  # equal on Linux: the state home's own rename carries the journals
            pairs.append((f"journals:{folder}", f"import journals ({folder})", found, src, new_journals / folder, True))
    if not undo:
        return [Move(key, label, found, src, dst, False, prune) for key, label, found, src, dst, prune in pairs]
    # Undo runs last first, so the Windows journals go back while the state home still has the new name.
    return [Move(key, label, dst, dst, src, True, prune) for key, label, _found, src, dst, prune in reversed(pairs)]


def _rebased(path: Path, old_home: Path, new_home: Path) -> Path:
    try:
        return new_home / path.relative_to(old_home)
    except ValueError:
        return path


# --------------------------------------------------------------------------- #
# What each location holds now
# --------------------------------------------------------------------------- #

MOVE, ABSENT, DONE, CONFLICT = "move", "absent", "already moved", "conflict"


def classify(move: Move) -> str:
    """Whether the location still needs this move, has none to make, or holds data under both names."""
    if not os.path.lexists(move.found):
        return ABSENT
    if move.undo:
        # Undone already: `found` (the new path) is the reverse link `--undo` leaves — straight back to a
        # real old directory, or into the forward link chain a moved linked state home keeps at `dst`.
        if (
            machine_paths.links_to(move.found, move.dst) and not machine_paths.is_link(move.dst)
        ) or machine_paths.links_through(move.found, move.dst):
            return DONE
        # The old path is free, or holds the link this command left there.
        return MOVE if not os.path.lexists(move.dst) or machine_paths.links_to(move.dst, move.found) else CONFLICT
    # Moved already — unless `dst` is the reverse link an `--undo` left pointing at `found`, which
    # resolves to the same place but marks the machine as NOT moved.
    if machine_paths.links_to(move.found, move.dst) and not machine_paths.links_through(move.dst, move.found):
        return DONE
    # The new path is free, or holds the link a completed `--undo` left there.
    if not os.path.lexists(move.dst) or machine_paths.links_to(move.dst, move.found):
        return MOVE
    return MOVE if move.key == "mode-config" and _only_helper_files(move.dst, move.found) else CONFLICT


def _is_helper_file(entry: os.DirEntry[str]) -> bool:
    """A name the Cloud upload and download helper keeps in its folder, `~/.evermatter`: its script or its downloads."""
    # `downloads` is where the shipped skill of earlier releases put downloaded files.
    if entry.name == "originals" or entry.name == "downloads":
        return entry.is_dir(follow_symlinks=False)
    # A killed hook can leave its script's partial copy, named `<script>.<process id>`.
    stem, _, suffix = entry.name.rpartition(".")
    name = stem if suffix.isdigit() else entry.name
    return name.startswith("upload-block") and name.endswith(".sh") and entry.is_file(follow_symlinks=False)


def _only_helper_files(new: Path, old: Path) -> bool:
    """Whether the new config folder holds the helper's files alone, so the old folder can take its name.

    The helper makes that folder also on a machine whose local install still uses the old name. Both must
    be real directories, and no name may be in both.
    """
    if any(machine_paths.is_link(path) or not os.path.isdir(path) for path in (old, new)):
        return False
    try:
        with os.scandir(new) as entries:
            return all(_is_helper_file(entry) and not os.path.lexists(old / entry.name) for entry in entries)
    except OSError:
        return False


def _move_helper_files(source: Path, target: Path) -> None:
    """Move the helper's files from one config folder to the other, leaving everything else."""
    with os.scandir(source) as entries:
        names = [entry.name for entry in entries if _is_helper_file(entry)]
    if not names:
        return
    target.mkdir(mode=0o700, exist_ok=True)
    for name in names:
        os.rename(source / name, target / name)


def _holding(path: Path, limit: int = 20000) -> str:
    """A short account of what `path` holds, so a person can choose which side to keep."""
    if machine_paths.is_link(path):
        return f"a link to {os.path.realpath(path)}"
    if not path.is_dir():
        return f"a file of {path.lstat().st_size} bytes"
    count, size, pending = 0, 0, [path]
    while pending and count < limit:
        try:
            entries = list(os.scandir(pending.pop()))
        except OSError:
            continue
        for entry in entries:
            count += 1
            try:
                size += entry.stat(follow_symlinks=False).st_size
            except OSError:
                pass
            if entry.is_dir(follow_symlinks=False):
                pending.append(Path(entry.path))
    try:
        names = sorted(entry.name for entry in os.scandir(path))
    except OSError:
        names = []
    shown = ", ".join(names[:5]) + (", ..." if len(names) > 5 else "")
    total = f"at least {count} entries" if pending else f"{count} entries"
    return f"a folder with {total}, {size / 1e6:.1f} MB ({shown or 'empty'})"


def _nearest_existing(path: Path) -> Path:
    while not os.path.lexists(path):
        path = path.parent
    return path


def _crosses_filesystems(move: Move) -> bool:
    # `lstat`: a symbolic link is renamed as itself, so its own device is its folder's.
    return os.lstat(move.found).st_dev != os.stat(_nearest_existing(move.dst.parent)).st_dev


# --------------------------------------------------------------------------- #
# Who may be using the data
# --------------------------------------------------------------------------- #


def _held_lock(home: Path) -> Path | None:
    """A lock file under `home`'s state root that another process holds, or None."""
    from . import mutation_lock

    state = home / "state"
    for path in (*(state / "mutation-locks").glob("*.lock"), *state.glob("*/*.lock")):
        if mutation_lock.lock_file_is_held(path):
            return path
    return None


def _under(path: str, roots: list[str]) -> bool:
    return any(path == root or path.startswith(root + os.sep) for root in roots)


def _users_on_linux(roots: list[str]) -> list[str]:
    """This account's processes with a working directory or an open file under one of `roots`."""
    found = []
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if entry.stat(follow_symlinks=False).st_uid != os.getuid():
                continue
            paths = [os.readlink(f"/proc/{entry.name}/cwd")]
            paths += [os.readlink(fd.path) for fd in os.scandir(f"/proc/{entry.name}/fd")]
            if _under_any(paths, roots):
                # A process name may not be UTF-8; `replace` keeps it printable instead of failing the scan.
                comm = Path(f"/proc/{entry.name}/comm").read_text(encoding="utf-8", errors="replace").strip()
                found.append(f"pid {entry.name} ({comm})")
        except OSError:  # the process ended, or is not readable: neither holds our data
            continue
    return found


def _under_any(paths: list[str], roots: list[str]) -> bool:
    return any(_under(path, roots) for path in paths)


def _users_on_macos(roots: list[str]) -> list[str]:
    """The same check through `lsof`, which lists working directories as well as open files."""
    done = subprocess.run(
        ["lsof", "-nPw", "-u", str(os.getuid()), "-Fpcn"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",  # a path in another encoding must not abort the check; it compares as replaced
        timeout=120,
        check=False,
    )
    found, pid, command = [], "", ""
    for line in done.stdout.splitlines():
        kind, value = line[:1], line[1:]
        if kind == "p":
            pid, command = value, ""
        elif kind == "c":
            command = value
        elif kind == "n" and pid != str(os.getpid()) and _under(value, roots):
            label = f"pid {pid} ({command})"
            if label not in found:
                found.append(label)
    return found


def _users(moves: list[Move]) -> list[str]:
    """The processes that use a location to move, as far as this platform shows them.

    A process the check misses keeps working: a rename keeps open files and working directories on the
    same data, and a path it opens later goes through the link to the moved location. So a miss never
    splits the state; this check exists so that the move does not run under a live writer.
    """
    roots = [os.path.realpath(move.found) for move in moves]
    layout = machine_paths.system()
    if layout == "linux" and os.path.isdir("/proc"):
        return _users_on_linux(roots)
    if layout == "macos":
        try:
            return _users_on_macos(roots)
        except (OSError, subprocess.TimeoutExpired):
            return []
    return []  # Windows relies on the rename itself failing on open handles; no other layout has a scan


# --------------------------------------------------------------------------- #
# The managed service
# --------------------------------------------------------------------------- #


class ServiceError(Exception):
    """A service manager call failed; the message says which and why."""


def _call(command: list[str], timeout: int = 60) -> str:
    try:
        # Service managers print ASCII keys; `replace` keeps a localised message readable instead of failing.
        done = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ServiceError(f"`{' '.join(command)}`: {error}") from error
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip() or f"exit status {done.returncode}"
        raise ServiceError(f"`{' '.join(command)}`: {detail}")
    return done.stdout


@dataclass
class Service:
    """The installed service unit, what it pins, and whether it runs."""

    unit: Path
    service_id: str
    platform: str  # `uname -s`, as the binding reader takes it
    binding: service_state_binding.Binding
    #: None when the service manager could not say; the command then needs --service-stopped.
    running: bool | None
    pid: int
    runtime: Path | None  # the managed runtime directory, on a managed systemd unit
    state_error: str = ""
    #: A state root set where the unit file cannot be rewritten: systemd's merged `Environment=` (the
    #: env file overrides it) or NSSM's `AppEnvironmentExtra` (the `.env` overrides it).
    env_pin: str = ""


def effective_pin(service: Service) -> str:
    """The state root the service actually uses: the binding file's pin wins, and the environment
    pin counts only when the file is silent. That is each platform's own rule — systemd's
    `EnvironmentFile=` overrides `Environment=` (drop-ins included), and the server loads the
    Windows `.env` over NSSM's `AppEnvironmentExtra`."""
    return service.binding.existing or service.env_pin


def _systemd_show(service_id: str) -> tuple[str, int]:
    """The unit's `ActiveState` word and `MainPID` (0 for none) from `systemctl --user show`."""
    out = _call(["systemctl", "--user", "show", service_id, "--property=ActiveState", "--property=MainPID"])
    values = dict(line.partition("=")[::2] for line in out.splitlines() if "=" in line)
    pid = values.get("MainPID", "0")
    return values.get("ActiveState", ""), int(pid) if pid.isdigit() else 0


def _systemd_state(service_id: str) -> tuple[bool, int]:
    """Whether systemd counts the unit as up, and its main pid (0 for none).

    `ActiveState`, not the pid: a unit waiting to restart has no main pid yet and would start on its own mid-move.
    """
    state, pid = _systemd_show(service_id)
    return state not in ("inactive", "failed"), pid


def _systemd_active(service_id: str) -> tuple[bool, int]:
    """The stricter proof `_start` uses: only `ActiveState=active` with a real `MainPID` is up. A
    crash-looping `Restart=always` unit sits at `activating`/`auto-restart` with `MainPID=0` between
    tries, and that is not started."""
    state, pid = _systemd_show(service_id)
    return state == "active" and pid != 0, pid


def _unit_show(service_id: str) -> dict[str, list[str]]:
    """What systemd will actually run for a unit — drop-ins merged — keyed by property name.

    `systemctl --user show` merges the unit file and its `.d` drop-ins, so a pin or an argument
    a drop-in sets shows up here even when the unit file itself is silent.
    """
    out = _call(
        [
            "systemctl", "--user", "show", service_id,
            "--property=Environment", "--property=EnvironmentFiles",
            "--property=ExecStart", "--property=WorkingDirectory",
        ]
    )
    props: dict[str, list[str]] = {}
    for line in out.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props.setdefault(key.strip(), []).append(value)
    return props


def _unit_cat(service_id: str) -> str:
    """The unit's backing files in the order systemd loads them, from `systemctl --user cat`.

    The command works without the service running, but not without the user manager: it is the
    fallback for a stopped service whose merged `show` view cannot be read, never a partial
    reimplementation of systemd's unit search path. Its `# /path` lines are file separators, not
    unit text; comment lines in the files themselves may look alike and dropping them changes nothing.
    """
    out = _call(["systemctl", "--user", "cat", service_id])
    if not re.search(r"(?m)^# /", out):
        raise ServiceError(f"`systemctl --user cat {service_id}`: no backing unit files")
    return "\n".join(line for line in out.splitlines() if not line.startswith("# /")) + "\n"


def _execstart_words(props: dict[str, list[str]]) -> list[str]:
    """The argument words every merged `ExecStart=` record launches, from `argv[]=` fields."""
    return [
        word
        for record in props.get("ExecStart", [])
        for argv in re.findall(r"argv\[\]=([^;]*)", record)
        for word in _words(argv)
    ]


def _unit_logical_lines(text: str) -> list[str]:
    """The logical lines of systemd unit text: a final unescaped backslash joins the next line as a
    space, and whole comment lines inside such a continuation are ignored, as systemd.syntax(7) says."""
    lines: list[str] = []
    pending: str | None = None
    for physical in text.splitlines():
        if physical.lstrip().startswith(("#", ";")):
            continue
        current = physical if pending is None else pending + physical
        trailing = len(current) - len(current.rstrip("\\"))
        if trailing % 2:
            pending = current[:-1] + " "
            continue
        lines.append(current)
        pending = None
    if pending is not None:
        lines.append(pending)
    return lines


_EXEC_KEYS = ("ExecStart", "ExecStartPre", "ExecStartPost")


def _exec_vectors(text: str, unit: str = "") -> list[list[str]]:
    """The argument vectors a unit file and its drop-ins set, merged the way systemd applies them:
    each `ExecStart*` directive keeps one list, an empty `ExecStart=` line clears it, and a drop-in's
    values come after the unit file's."""
    merged: dict[str, list[list[str]]] = {key: [] for key in _EXEC_KEYS}
    for line in _unit_logical_lines(text):
        key, sep, value = line.strip().partition("=")
        if not sep or key.strip() not in merged:
            continue
        words = _expand_unit_words(_words(value), key.strip(), unit)
        if words:
            merged[key.strip()].append(words)
        else:
            merged[key.strip()] = []
    return [vector for key in _EXEC_KEYS for vector in merged[key]]


def _environment_words(text: str, unit: str = "") -> list[str]:
    """The `Environment=` assignments of merged unit text: each directive appends, and an empty one resets."""
    merged: list[str] = []
    for line in _unit_logical_lines(text):
        key, sep, value = line.strip().partition("=")
        if not sep or key.strip() != "Environment":
            continue
        words = _expand_unit_words(_words(value), "Environment", unit)
        if words:
            merged.extend(words)
        else:
            merged.clear()
    return merged


def _launchd_state(service_id: str) -> tuple[bool, int]:
    """Whether the job is loaded, and its pid (0 when `launchctl print` names none). A loaded job counts
    as up for detection and stop even without a pid: the shipped plist is KeepAlive, so launchd starts a
    crashed job again from the environment it loaded, and only a reload puts the rewritten pin in force."""
    try:
        out = _call(["launchctl", "print", f"gui/{os.getuid()}/{service_id}"])
    except ServiceError:
        return False, 0  # `launchctl print` fails for a job that is not loaded
    pids = [line.split("=", 1)[1].strip() for line in out.splitlines() if line.strip().startswith("pid =")]
    return True, int(pids[0]) if pids and pids[0].isdigit() else 0


def _launchd_active(service_id: str) -> tuple[bool, int]:
    """Whether the job truly runs after a start: loaded with a pid, never loaded and waiting to respawn."""
    loaded, pid = _launchd_state(service_id)
    return loaded and pid != 0, pid


@functools.cache
def _product_entry_names() -> tuple[str, ...]:
    """The names a unit's argv[0] or `-m` may carry for this product, read live from the installed
    distributions' console scripts — never a hand-kept copy that drifts from the packaged entry
    points. `kb-mcp` counts only when an installed entry point defines it; the runnable modules
    exomem, evermatter and kb_mcp always do."""
    modules = set(env_compat.IMPORT_NAMES)
    try:
        points = importlib.metadata.entry_points(group="console_scripts")
    except Exception:  # noqa: BLE001 - any broken distribution's metadata: the module names still identify units
        points = ()
    scripts = {
        point.name
        for point in points
        if point.value.split(":", 1)[0].split(".", 1)[0] in modules
    }
    return tuple(sorted(scripts | modules))


#: Unit-file name prefixes that mark a service as the product's even when its ExecStart is a wrapper.
UNIT_NAME_PREFIXES = ("exomem", "evermatter")
#: The launchd label prefix the installer writes (scripts/_service-common.sh renders `com.exomem.*`).
LAUNCHD_LABEL_PREFIXES = ("com.exomem", "com.evermatter")
#: The managed unit's own names — the systemd unit name, the launchd label — whose pin the command
#: must read or refuse: the managed service is the one the state belongs to. A unit that merely
#: wears the prefix runs the left-alone path below instead.
MANAGED_SERVICE_NAMES = ("exomem", "com.exomem", "com.evermatter")

_SETTING_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _unit_directory() -> Path:
    """The systemd user unit directory the installer writes to (the `~/.config/systemd/user` tree)."""
    return _unit_config_home() / "systemd" / "user"


def _unit_config_home() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(config) if config else Path.home() / ".config"


def _xdg_path_list(name: str, default: tuple[str, ...]) -> list[Path]:
    """A colon-separated XDG directory list, ignoring relative entries as the basedir specification does."""
    raw = os.environ.get(name, "")
    entries = [Path(part) for part in raw.split(":") if part and os.path.isabs(part)]
    return entries or [Path(part) for part in default]


def _deduplicated_paths(paths: list[Path]) -> list[Path]:
    return list(dict.fromkeys(paths))


def _default_user_unit_search_paths() -> list[Path]:
    """systemd.unit(5)'s documented user unit load path when `systemd-analyze` cannot answer."""
    home = Path.home()
    config_home = _unit_config_home()
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    runtime_path = Path(runtime) if runtime and os.path.isabs(runtime) else None
    data_home_raw = os.environ.get("XDG_DATA_HOME", "").strip()
    data_home = Path(data_home_raw) if data_home_raw and os.path.isabs(data_home_raw) else home / ".local" / "share"
    paths: list[Path] = [config_home / "systemd" / "user.control"]
    if runtime_path is not None:
        paths += [
            runtime_path / "systemd" / "user.control",
            runtime_path / "systemd" / "transient",
            runtime_path / "systemd" / "generator.early",
        ]
    paths.append(config_home / "systemd" / "user")
    paths += [directory / "systemd" / "user" for directory in _xdg_path_list("XDG_CONFIG_DIRS", ("/etc/xdg",))]
    paths.append(Path("/etc/systemd/user"))
    if runtime_path is not None:
        paths += [runtime_path / "systemd" / "user"]
    paths.append(Path("/run/systemd/user"))
    if runtime_path is not None:
        paths.append(runtime_path / "systemd" / "generator")
    paths.append(data_home / "systemd" / "user")
    paths += [directory / "systemd" / "user" for directory in _xdg_path_list("XDG_DATA_DIRS", ("/usr/local/share", "/usr/share"))]
    paths += [Path("/usr/local/lib/systemd/user"), Path("/usr/lib/systemd/user")]
    if runtime_path is not None:
        paths.append(runtime_path / "systemd" / "generator.late")
    return _deduplicated_paths(paths)


def _fallback_user_unit_search_paths() -> list[Path]:
    """The documented default load path, with `SYSTEMD_UNIT_PATH`'s override and trailing-colon append rule."""
    default = _default_user_unit_search_paths()
    configured = os.environ.get("SYSTEMD_UNIT_PATH")
    if configured is None:
        return default
    paths = [Path(part) for part in configured.split(":") if part]
    if configured.endswith(":"):
        paths += default
    return _deduplicated_paths(paths)


def _user_unit_search_paths() -> list[Path]:
    """The user manager's unit load path, asked from systemd first and otherwise built from systemd.unit(5)."""
    try:
        out = _call(["systemd-analyze", "--user", "unit-paths"], timeout=30)
    except ServiceError:
        return _fallback_user_unit_search_paths()
    paths = [Path(line.strip()) for line in out.splitlines() if line.strip()]
    return _deduplicated_paths(paths) or _fallback_user_unit_search_paths()


def _systemd_unit_candidates(unit_paths: list[Path]) -> list[Path]:
    """Every service unit in the load path, deduplicated by name with an earlier path masking a later one."""
    found: dict[str, Path] = {}
    for directory in unit_paths:
        try:
            units = sorted(directory.glob("*.service"))
        except OSError:
            continue
        for unit in units:
            found.setdefault(unit.name, unit)
    return [found[name] for name in sorted(found)]


def _unit_drop_in_files(unit_name: str, unit_paths: list[Path]) -> list[Path]:
    """The unit's `.conf` drop-ins in application order: equal names earlier in the load path win,
    while different names apply together in name order regardless of which directory holds them."""
    found: dict[str, Path] = {}
    for directory in unit_paths:
        drop_ins = directory / f"{unit_name}.d"
        try:
            entries = sorted(drop_ins.glob("*.conf"))
        except OSError:
            continue
        for entry in entries:
            found.setdefault(entry.name, entry)
    return [found[name] for name in sorted(found)]


def _unit_in_user_config(unit: Path) -> bool:
    """Whether the unit file sits under this account's XDG config home, the only unit location the user owns."""
    try:
        unit.absolute().relative_to(_unit_config_home().absolute())
    except ValueError:
        return False
    return True


def _words(value: str) -> list[str]:
    """One directive or parameter string's argument vector; systemd's ExecStart prefixes come off."""
    value = value.lstrip("@-:+! \t")
    try:
        return shlex.split(value)
    except ValueError:
        return value.split()


def _runs_product(words: list[str]) -> bool:
    """Whether an argument vector launches the product: argv[0]'s basename is a console script name,
    or a `-m` argument names one of the product's runnable modules. A checkout path named `exomem`
    handed to another program as data does not count."""
    if not words:
        return False
    argv0 = words[0].rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if argv0.removesuffix(".exe").removesuffix(".bat").removesuffix(".cmd") in _product_entry_names():
        return True
    for index, word in enumerate(words):
        if word == "-m" and index + 1 < len(words) and words[index + 1].split(".")[0] in _product_entry_names():
            return True
    return False


def _moving_args_in(words: list[str], moves: list[Move]) -> list[str]:
    """The argument words that name a path inside a location that moves — where nothing rewrites them."""
    found = []
    for word in words:
        name, sep, value = word.partition("=")
        # `NAME=value` and `--flag=value` words name the path in the value; `--flag value` is caught by the next word.
        token = value if sep and (_SETTING_NAME.fullmatch(name.strip()) or name.startswith("-")) else word
        if _path_in_moves(token, moves) is not None:
            found.append(word.strip())
    return found


def _env_moving_args(lines: list[str], moves: list[Move]) -> list[str]:
    """The non-pin settings in a dotenv or unit env file that name a path inside a moving location."""
    found = []
    for line in lines:
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or not _SETTING_NAME.fullmatch(name) or name in service_state_binding.NAMES:
            continue  # blanks and comments hold no value; the pin lines themselves are rewritten
        if _path_in_moves(value.strip().strip('"').strip("'"), moves) is not None:
            found.append(f"{name}={value.strip()}")
    return found


def _unit_moving_args(text: str, moves: list[Move], skip_keys: tuple[str, ...] = (), unit: str = "") -> list[str]:
    """The words of merged systemd unit text that name a moving path outside its EnvironmentFile.

    `EnvironmentFile=` is skipped: its path resolves through the link the move leaves, and the pin
    the file holds is the one thing this command rewrites. `Environment=` and the `ExecStart*` keys
    are list settings whose empty assignment resets earlier values; scanning the merged values keeps
    a reset drop-in from accusing a command or variable systemd no longer runs. `skip_keys` drops
    directives the merged `systemctl --user show` view already covered, so a path is never reported twice.
    """
    merged: dict[str, list[str]] = {}
    for line in _unit_logical_lines(text):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")) or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        key = key.strip()
        if key == "EnvironmentFile" or key in skip_keys:
            continue
        words = _expand_unit_words(_words(value), key, unit)
        if key == "Environment" or key in _EXEC_KEYS:
            if words:
                merged.setdefault(key, []).extend(words)
            else:
                merged[key] = []
        else:
            merged.setdefault(key, []).extend(words)
    return [
        f"{key}: {word}"
        for key, words in merged.items()
        for word in _moving_args_in(words, moves)
    ]


def _plist_moving_args(payload: dict, moves: list[Move]) -> list[str]:
    """The plist's program arguments and non-pin environment values that name a moving path."""
    words = [str(arg) for arg in payload.get("ProgramArguments", [])]
    workdir = payload.get("WorkingDirectory")
    if isinstance(workdir, str):
        words.append(workdir)
    for key, value in payload.get("EnvironmentVariables", {}).items():
        if str(key) not in service_state_binding.NAMES:
            words.append(f"{key}={value}")
    return _moving_args_in(words, moves)


def _windows_service_parameters(name: str) -> dict[str, str] | None:
    """NSSM's Parameters values for the service (Application, AppParameters, AppDirectory), or None.

    The registry read mirrors Get-EvermatterServiceAppDirectory in scripts/_service-common.ps1: it needs
    no elevation, and a service that is not installed or was not installed by NSSM reads as absent.
    """
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Services\{name}\Parameters")
    except OSError:
        return None
    with key:
        params = {}
        for value_name in ("Application", "AppParameters", "AppDirectory", "AppEnvironmentExtra"):
            try:
                raw = winreg.QueryValueEx(key, value_name)[0]
            except OSError:
                continue
            # AppEnvironmentExtra is REG_MULTI_SZ: one `NAME=value` per line.
            lines = raw if isinstance(raw, list) else [raw]
            params[value_name] = os.path.expandvars("\n".join(str(line) for line in lines))
    return params


def _windows_args(command_line: str) -> list[str]:
    """One Windows command line's argument vector, by CommandLineToArgvW's rules: whitespace
    separates outside quotes, a quoted part with spaces stays one argument, and `\"` is a literal
    quote while `\\` before a quote halves to one backslash. NSSM's `AppParameters` is such a line."""
    args, current, backslashes, quoted, started = [], [], 0, False, False
    for char in command_line:
        if char == "\\":
            backslashes += 1
            started = True
            continue
        if char == '"':
            current.extend("\\" * (backslashes // 2))
            if backslashes % 2:
                current.append('"')
            else:
                quoted = not quoted
            backslashes = 0
            started = True
            continue
        current.extend("\\" * backslashes)
        backslashes = 0
        if char in " \t" and not quoted:
            if started:
                args.append("".join(current))
                current, started = [], False
            continue
        current.append(char)
        started = True
    current.extend("\\" * backslashes)
    if started:
        args.append("".join(current))
    return args


def _sc_exe_argv(*args: str) -> list[str]:
    """An `sc.exe` call as an argv list. The installer grants the user start and stop rights, so
    `sc.exe stop|start|query` runs unelevated (scripts/install-service.ps1, scripts/upgrade.ps1)."""
    return ["sc.exe", *args]


def _sc_state_code(stdout: str) -> int | None:
    """The numeric STATE code in `sc.exe query` output, or None when it cannot be found."""
    match = re.search(r"(?m)^\s*STATE\s*:\s*(\d+)", stdout)
    return int(match.group(1)) if match else None


def _sc_state(stdout: str) -> bool | None:
    """Whether `sc.exe query` shows the service up, from the numeric STATE code (1 is stopped; every
    other code, pending included, counts as up). Output it cannot parse means the state is unknown —
    None — and unknown refuses like an unreadable POSIX state unless --service-stopped is given."""
    code = _sc_state_code(stdout)
    return None if code is None else code != 1


def _windows_service_names() -> list[str]:
    """Every service name under the machine's Services registry key — readable without elevation."""
    try:
        import winreg
    except ImportError:
        return []  # the windows layout never reaches here off Windows; the seam stays for tests
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services")
    except OSError:
        return []
    with key:
        names, index = [], 0
        while True:
            try:
                names.append(winreg.EnumKey(key, index))
            except OSError:
                break
            index += 1
    return names


def _windows_state(service_id: str) -> tuple[bool | None, int]:
    out = _call(_sc_exe_argv("query", service_id), timeout=60)
    # The SCM state is the proof Windows offers; a leftover worker process makes the rename fail.
    return _sc_state(out), 0


def _windows_active(service_id: str) -> tuple[bool, int]:
    """The stricter proof `_start` uses: only `STATE: 4 RUNNING` is up — a pending state means the
    service has not reached, or has already left, its run state."""
    out = _call(_sc_exe_argv("query", service_id), timeout=60)
    return _sc_state_code(out) == 4, 0


def _windows_services(pending: list[Move]) -> tuple[list[Service], list[str]]:
    """The installed services that run the product, each with its `.env` binding and SCM state.

    Every service with an NSSM `Parameters` subkey is inspected, whatever the service is called.
    A service that runs no product entry point is left alone — unless its own parameters name a
    path that moves, which refuses like any other unit's.
    """
    services, left_alone, problems = [], [], []
    for name in _windows_service_names():
        try:
            params = _windows_service_parameters(name)
        except OSError as error:
            problems.append(f"{name}: its service parameters cannot be read ({error})")
            continue
        if params is None:
            continue  # no Parameters subkey at all: nothing to inspect
        if not params.get("Application", "").strip():
            continue  # a Parameters key with no Application is not NSSM: the service script never installed it
        args = [params.get("Application", ""), *_windows_args(params.get("AppParameters", ""))]
        if not _runs_product(args):
            unrewritable = _moving_args_in(args, pending)
            for word in unrewritable:
                problems.append(f"{name}: {word} (service parameter) names a path that moves; set it yourself")
            if not unrewritable:
                left_alone.append(f"service: {name} is left alone (it runs no product entry point)")
            continue
        extra = [line for line in params.get("AppEnvironmentExtra", "").splitlines() if "=" in line]
        env_pin = ""
        for line in extra:  # the last setting wins, as a dotenv reader takes it
            key, _, value = line.partition("=")
            if key.strip() in service_state_binding.NAMES:
                env_pin = value.strip().strip('"').strip("'")
        app_directory = params.get("AppDirectory", "").strip()
        if not app_directory:
            problems.append(f"{name}: its service parameters name no AppDirectory, so its .env state root cannot be read")
            continue
        env = Path(app_directory) / ".env"
        try:
            binding = service_state_binding.read(env, "Windows") if env.is_file() else service_state_binding.read_env_file(env, "Windows")
        except (service_state_binding.BindingError, OSError, UnicodeError) as error:
            problems.append(f"{name}: could not read {env} or its state root setting ({error})")
            continue
        for word in _moving_args_in(args, pending):
            problems.append(f"{name}: {word} (service parameter) names a path that moves; set it yourself")
        for line in _env_moving_args([*binding._lines, *extra], pending):
            problems.append(f"{name}: {line} in {env} or its AppEnvironmentExtra names a path that moves; set it yourself")
        if len(problems):
            continue  # the run refuses on this service; its state is not needed
        if not binding.existing and not env_pin:
            # A pinless Windows service runs as LocalSystem: it does not follow this user's state home.
            left_alone.append(f"service: {name} is left alone (it runs as LocalSystem and does not follow this user's state home)")
            continue
        try:
            running, pid = _windows_state(name)
        except ServiceError as error:
            services.append(Service(env, name, "Windows", binding, None, 0, None, str(error), env_pin))
            continue
        services.append(Service(env, name, "Windows", binding, running, pid, None, env_pin=env_pin))
    if problems:
        raise Refusal(
            "Installed units stand in the way; fix each, then run it again.\n  " + "\n  ".join(problems)
        )
    return services, left_alone


def _service_state(service_id: str, platform: str) -> tuple[bool | None, int]:
    if platform == "Darwin":
        return _launchd_state(service_id)
    if platform == "Windows":
        return _windows_state(service_id)
    return _systemd_state(service_id)


# systemd's specifier grammar is closed — `%` plus one ASCII letter or digit, or `%%` — so this pair scan finds every specifier.
_SPECIFIER = re.compile(r"%[A-Za-z0-9%]")


def _unit_value_description(context: str, value: str, unit: str) -> str:
    description = f"{context} {value!r}"
    return f"{description} of unit {unit}" if unit else description


def _absolute_environment_path(name: str) -> str:
    """An XDG or HOME path only when the variable is set and absolute, as the XDG basedir rules require."""
    value = os.environ.get(name, "")
    return value if value and os.path.isabs(value) else ""


def _unit_owner_home() -> str:
    home = _absolute_environment_path("HOME")
    if home:
        return home
    import pwd  # Linux-only caller; importing here keeps the module importable on Windows

    return pwd.getpwuid(os.getuid()).pw_dir


def _user_manager_specifier(code: str, description: str) -> str:
    """One user-manager specifier systemd.unit(5) defines for values that can carry a state path."""
    home = _unit_owner_home()
    state_home = _absolute_environment_path("XDG_STATE_HOME") or str(Path(home) / ".local" / "state")
    if code == "%":
        return "%"
    if code == "h":
        return home
    if code == "S":
        return state_home
    if code == "E":
        return _absolute_environment_path("XDG_CONFIG_HOME") or str(Path(home) / ".config")
    if code == "C":
        return _absolute_environment_path("XDG_CACHE_HOME") or str(Path(home) / ".cache")
    if code == "L":
        return str(Path(state_home) / "log")
    if code == "t":
        runtime = _absolute_environment_path("XDG_RUNTIME_DIR")
        if runtime:
            return runtime
        raise service_state_binding.BindingError(
            f"systemd specifier %t in {description} has no value because XDG_RUNTIME_DIR is not an absolute path"
        )
    if code == "u":
        import pwd  # Linux-only caller; importing here keeps the module importable on Windows

        # systemd deliberately does not honour USER here: the account behind the manager's uid decides.
        return pwd.getpwuid(os.getuid()).pw_name
    if code == "U":
        return str(os.getuid())
    thing = "path" if "path" in description else "value"
    raise service_state_binding.BindingError(
        f"unsupported systemd specifier %{code} in {description}; write the {thing} without it"
    )


def _expand_unit_specifiers(value: str, *, context: str = "the unit value", unit: str = "") -> str:
    """The user-manager specifiers that plausibly carry a state path; unit, instance and process
    specifiers stay unsupported because guessing them would compare the wrong path."""
    parts, tail = [], 0
    for match in _SPECIFIER.finditer(value):
        description = _unit_value_description(context, value, unit)
        if "%" in value[tail:match.start()]:
            raise service_state_binding.BindingError(f"a bare % in {description} is not valid systemd")
        replacement = _user_manager_specifier(match.group(0)[1], description)
        parts.extend((value[tail:match.start()], replacement))
        tail = match.end()
    if "%" in value[tail:]:
        description = _unit_value_description(context, value, unit)
        raise service_state_binding.BindingError(f"a bare % in {description} is not valid systemd")
    parts.append(value[tail:])
    return "".join(parts)


def _expand_unit_words(words: list[str], key: str, unit: str) -> list[str]:
    """Specifier-expanded words from one unit directive, after unquoting so an expansion with spaces stays in its word."""
    return [_expand_unit_specifiers(word, context=f"the {key} value", unit=unit) for word in words]


def _env_file_path(value: str, *, unit_text: bool, unit: str = "") -> Path:
    """An `EnvironmentFile=` value's path: the optional `-` (ignore-missing) prefix comes off and
    `\\xNN` escapes decode the way the unit file means them. Specifiers expand only for unit-file
    text; `systemctl show` has already resolved them, so a literal percent there stays literal."""
    decoded = re.sub(r"\\x([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), value.strip().lstrip("-"))
    return Path(_expand_unit_specifiers(decoded, context="the EnvironmentFile path", unit=unit) if unit_text else decoded)


def _environment_file_matches(path: Path, ignore_errors: bool) -> list[tuple[Path, bool]]:
    """The files one `EnvironmentFile=` entry reads. systemd accepts a wildcard expression there;
    its matches are read sorted at the entry's own place in the directive order, and no match reads nothing."""
    if not glob.has_magic(str(path)):
        return [(path, ignore_errors)]
    return [(Path(match), ignore_errors) for match in sorted(glob.glob(str(path)))]


def _env_file_entries(props: dict[str, list[str]], text: str, unit: str = "") -> list[tuple[Path, bool]]:
    """Every `EnvironmentFile=` entry the unit loads, as (path, ignore-errors) pairs in the order
    systemd applies them — the unit file's, then each drop-in's.

    `systemctl show` reports that merged list, marking each `-` prefix as `(ignore_errors=yes)`; the
    ` (ignore_errors=` marker, never a bare space, ends an entry, so a path with spaces stays whole.
    When the merged view cannot be read, the unit's own files are the record: the same list in the
    same order, where an empty `EnvironmentFile=` clears the entries before it.
    """
    found: list[tuple[Path, bool]] = []
    if "EnvironmentFiles" in props:
        for value in props["EnvironmentFiles"]:
            for raw, flag in re.findall(r"(.*?)\s*\(ignore_errors=(yes|no)\)", value) or [(value, "no")]:
                if raw.strip():
                    found.extend(_environment_file_matches(_env_file_path(raw, unit_text=False), flag == "yes" or raw.strip().startswith("-")))
        return found
    for line in _unit_logical_lines(text):
        key, sep, value = line.strip().partition("=")
        if not sep or key.strip() != "EnvironmentFile":
            continue
        if value.strip():
            found.extend(_environment_file_matches(_env_file_path(value, unit_text=True, unit=unit), value.strip().startswith("-")))
        else:
            found.clear()  # an empty `EnvironmentFile=` resets the list, as systemd applies it
    return found


def _env_file_binding(
    entries: list[tuple[Path, bool]], platform: str, unit: Path
) -> tuple[service_state_binding.Binding, list[tuple[Path, list[str]]]]:
    """Every `EnvironmentFile=` entry merged into one binding, plus each file's lines for the
    moving-path scan. systemd applies the files in order, so the last file to set a state root
    setting decides the service's pin; the returned binding keeps that file's own lines so `write`
    rewrites the file the pin came from. A `-` entry that cannot be read is skipped — that is what
    the prefix means — and any other unreadable entry fails the whole read."""
    binding = service_state_binding.Binding(platform, unit, "")
    read: list[tuple[Path, list[str]]] = []
    for env_path, ignore_errors in entries:
        try:
            entry = service_state_binding.read_env_file(env_path, platform)
        except (service_state_binding.BindingError, OSError, UnicodeError):
            if ignore_errors:
                continue
            raise
        read.append((env_path, entry._lines))
        if any(line.partition("=")[0].strip() in service_state_binding.NAMES for line in entry._lines):
            binding = entry
    return binding, read


def _foreign_mentions(
    text: str,
    props: dict[str, list[str]] | None,
    env_words: list[str],
    env_files: list[tuple[Path, bool]],
    pending: list[Move],
    unit: str = "",
) -> tuple[bool, list[str]]:
    """Whether a unit that is not the product provably uses the moved state — and what could not be
    read in finding out. Only readable settings count: a state-root setting it carries, or a setting
    that names a moving path. What cannot be read proves nothing and never blocks the move, but is
    named so the report can say the unit was left alone on partial evidence — with an EnvironmentFile
    entry's own `-` prefix honoured, an absent file reported as skipped rather than unreadable."""
    mentioned, notes = False, []
    if any(word.partition("=")[0].strip() in service_state_binding.NAMES for word in env_words):
        mentioned = True
    words = [*_execstart_words(props or {})]
    if props is not None:
        words += [value.strip() for value in props.get("WorkingDirectory", []) if value.strip()]
        words += [word for word in env_words if word.partition("=")[0].strip() not in service_state_binding.NAMES]
    if _moving_args_in(words, pending):
        mentioned = True
    if _unit_moving_args(text, pending, unit=unit):
        mentioned = True
    for env_path, ignore_errors in dict.fromkeys(env_files):
        try:
            lines = env_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            # `-` marks ignore-errors: systemd skips the file, absent or unreadable, and so does the report.
            notes.append(f"{env_path} is absent and skipped" if ignore_errors else f"could not read {env_path}")
            continue
        if any(line.partition("=")[0].strip() in service_state_binding.NAMES for line in lines):
            mentioned = True
        if _env_moving_args(lines, pending):
            mentioned = True
    return mentioned, notes


def find_services(pending: list[Move], service_stopped: bool = False) -> tuple[list[Service], list[str]]:
    """Every installed unit the move touches, and a `service:` line for each one it leaves alone.

    A unit is collected when its arguments launch the product, its name is the managed unit's own,
    or its state root setting — read through the binding — lies inside a location that moves. A unit
    that merely wears the product's name prefix but launches none of it and pins nothing is left
    alone, unless its own arguments name a moving path. A unit whose state root setting cannot be
    read, or that names a moving path where the command cannot rewrite it, makes the command refuse
    before anything stops — nothing can prove which store it uses or that it would keep working.
    """
    layout = machine_paths.system()
    if layout == "windows":
        return _windows_services(pending)
    if layout == "macos":
        candidates = sorted(
            path
            for prefix in LAUNCHD_LABEL_PREFIXES
            for path in (Path.home() / "Library" / "LaunchAgents").glob(f"{prefix}*.plist")
        )
    else:
        unit_paths = _user_unit_search_paths()
        candidates = _systemd_unit_candidates(unit_paths)
    services, left_alone, problems = [], [], []
    for unit in candidates:
        text, env_pin, props = "", "", {}
        if layout == "macos":
            try:
                payload = plistlib.loads(unit.read_bytes())
            except (OSError, ValueError):
                payload = None
            service_id = str(payload["Label"]) if payload is not None and "Label" in payload else unit.stem
            platform = "Darwin"
            runs = payload is not None and _runs_product(
                [str(arg) for arg in payload.get("ProgramArguments", [])]
            )
            pin_named = payload is not None and any(
                name in payload.get("EnvironmentVariables", {}) for name in service_state_binding.NAMES
            )
            if payload is not None and not runs and not pin_named and service_id not in MANAGED_SERVICE_NAMES:
                unrewritable = _plist_moving_args(payload, pending)
                for word in unrewritable:
                    problems.append(f"{service_id}: {word} names a path that moves; set it yourself")
                if not unrewritable:
                    left_alone.append(_left_alone_note(service_id))
                continue
        else:
            unit_unreadable = False
            text = ""
            try:
                text = unit.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                unit_unreadable = True  # keep it only when the name claims it, so the pin read below reports
            # A drop-in is part of the unit: systemd applies each `<unit>.d/*.conf` in name order
            # after the unit file, so a drop-in can repoint ExecStart or a pin the file itself holds.
            for drop_in in _unit_drop_in_files(unit.name, unit_paths):
                try:
                    text += "\n" + drop_in.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    unit_unreadable = True
            service_id = unit.name.removesuffix(".service")
            try:
                vectors = _exec_vectors(text, service_id)
            except service_state_binding.BindingError as error:
                problems.append(str(error))
                continue
            platform = "Linux"
            show_failed = False
            try:
                props = _unit_show(service_id)
            except ServiceError as show_error:
                show_failed = True
                if not service_stopped:
                    props = None
                else:
                    try:
                        text = _unit_cat(service_id)
                    except ServiceError as cat_error:
                        problems.append(
                            f"Could not read the merged unit for {service_id} (systemctl --user show failed: "
                            f"{show_error}; systemctl --user cat failed: {cat_error}). Nothing can prove which "
                            "store the service uses. Start the systemd user manager so its bus is reachable, "
                            "then run it again; if the unit is loaded only while the service runs, start it and "
                            "run it again without --service-stopped."
                        )
                        continue
                    # `cat` prints the backing unit and every drop-in in load order; parsing that text is
                    # systemd's merge, never this command's partial reread of one sibling drop-in directory.
                    try:
                        vectors = _exec_vectors(text, service_id)
                    except service_state_binding.BindingError as error:
                        problems.append(str(error))
                        continue
                    unit_unreadable = False
                    show_failed = False  # `cat` answered what systemd loads, though `show` could not answer
                    props = {}
            env_words = [word for value in (props or {}).get("Environment", []) for word in _words(value)]
            # `show` reports the merged `Environment=`, drop-ins included; when it cannot be read the
            # merged unit text is the record, in the same order, each later setting winning.
            try:
                pin_words = env_words if "Environment" in (props or {}) else _environment_words(text, service_id)
            except service_state_binding.BindingError as error:
                problems.append(str(error))
                continue
            for word in pin_words:
                key, _, value = word.partition("=")
                # `EnvironmentFile=` wins over `Environment=`; a drop-in setting shows here all the same.
                if key.strip() in service_state_binding.NAMES:
                    env_pin = value.strip().strip('"').strip("'")
            try:
                env_entries = _env_file_entries(props or {}, text, service_id)
            except service_state_binding.BindingError as error:
                problems.append(str(error))
                continue
            has_env_file = bool(env_entries)
            runs = any(_runs_product(vector) for vector in vectors) or _runs_product(_execstart_words(props or {}))
            if not runs and service_id not in MANAGED_SERVICE_NAMES and not unit.name.startswith(UNIT_NAME_PREFIXES):
                # A unit that is not the product's blocks only on proof: a readable state-root
                # setting, or a moving path its settings name. What cannot be read proves nothing —
                # a failed `systemctl --user show` or an unreadable env file leaves the unit alone,
                # and the report says so.
                try:
                    mentioned, notes = _foreign_mentions(text, props, env_words, env_entries, pending, service_id)
                except service_state_binding.BindingError as error:
                    problems.append(str(error))
                    continue
                if not mentioned:
                    if unit_unreadable:
                        notes.append(f"could not read {unit}")
                    if show_failed:
                        notes.append("could not read what systemd runs for it")
                    if notes or has_env_file:
                        detail = "it runs no product entry point"
                        detail += "; " + "; ".join(notes) if notes else " and holds no state root setting"
                        left_alone.append(f"service: {service_id} is left alone ({detail})")
                    continue
                if props is None:
                    problems.append(
                        f"Could not read what systemd runs for {service_id} (systemctl --user show failed). "
                        "Its unit file names the state root or a moving path, so nothing can prove which "
                        "store the service uses. Stop the service and run it again with --service-stopped, "
                        "or run it where the systemd user bus is reachable."
                    )
                    continue
            elif props is None:
                problems.append(
                    f"Could not read what systemd runs for {service_id} (systemctl --user show failed). "
                    "Nothing can prove which store the service uses. Stop the service and run it again "
                    "with --service-stopped, or run it where the systemd user bus is reachable."
                )
                continue
            workdirs = [value.strip() for value in props.get("WorkingDirectory", []) if value.strip()]
            other_env = [word for word in env_words if word.partition("=")[0].strip() not in service_state_binding.NAMES]
            for word in _moving_args_in([*_execstart_words(props), *workdirs, *other_env], pending):
                problems.append(
                    f"{service_id}: {word} in its effective unit settings names a path that moves; set it yourself"
                )
            try:
                unrewritable = _unit_moving_args(
                    text,
                    pending,
                    skip_keys=tuple(
                        key for key in ("Environment", "ExecStart", "WorkingDirectory") if props.get(key)
                    ),
                    unit=service_id,
                )
            except service_state_binding.BindingError as error:
                problems.append(str(error))
                continue
            for word in unrewritable:
                problems.append(f"{service_id}: {word} names a path that moves; set it yourself")
        try:
            # A setting that cannot be read never counts as no setting: the service could start on an empty store.
            if platform == "Linux" and env_entries:
                binding, env_reads = _env_file_binding(env_entries, platform, unit)
            elif platform == "Linux" and not has_env_file and (
                env_pin or service_id not in MANAGED_SERVICE_NAMES
            ):
                # No EnvironmentFile anywhere: a pin the environment carries is the whole pin, and a
                # unit without one has no setting to read — not a second refusal for the first one's cause.
                binding = service_state_binding.Binding(platform, unit, "")
                env_reads = []
            else:
                binding = service_state_binding.read(unit, platform)
                env_reads = [(binding.path, binding._lines)]
        except (service_state_binding.BindingError, OSError, UnicodeError, ValueError, KeyError) as error:
            if platform == "Linux" and runs and not has_env_file and not env_pin:
                # No pin anywhere means no setting: the unit follows the state home, and its state moves with it.
                binding = service_state_binding.Binding(platform, unit, "")
                env_reads = []
            else:
                problems.append(
                    f"Could not read the service unit {unit} or its state root setting ({error}). "
                    "Nothing can prove which store the service uses."
                )
                continue
        if platform == "Linux" and not _unit_in_user_config(unit):
            pin = binding.existing or env_pin
            if _pin_target_in_moves(pin, pending) is not None:
                problems.append(
                    f"{service_id}: its unit file {unit} is outside the user unit configuration directory, "
                    f"and its state root setting {pin} moves. The command does not rewrite a system-wide or "
                    f"vendor unit; move the unit or an overriding drop-in into {_unit_directory()}, then run it again"
                )
                continue
        if platform == "Linux" and not binding.existing and _pin_target_in_moves(env_pin, pending) is not None:
            # Only an Environment= pin that no EnvironmentFile pin overrides decides the store.
            problems.append(
                f"{service_id}: its environment pins the state root {env_pin}, which moves; a drop-in or "
                "the unit's Environment= sets it, so the drop-in must be changed, then run it again"
            )
        if platform == "Darwin":
            for word in _plist_moving_args(binding._payload, pending):
                problems.append(f"{service_id}: {word} names a path that moves; set it yourself")
        else:
            for env_path, env_lines in env_reads:
                for line in _env_moving_args(env_lines, pending):
                    problems.append(
                        f"{service_id}: {line} in {env_path} names a path that moves; set it yourself"
                    )
        if len(problems):
            continue  # the run refuses on this unit; its state is not needed
        runtime = managed_runtime.runtime_dir(unit) if platform == "Linux" else None
        service = Service(unit, service_id, platform, binding, None, 0, runtime, env_pin=env_pin)
        if not runs and _pin_target_in_moves(effective_pin(service), pending) is None:
            left_alone.append(_left_alone_note(service_id, effective_pin(service)))
            continue
        try:
            running, pid = _service_state(service_id, platform)
        except ServiceError as error:
            service.state_error = str(error)
            services.append(service)
            continue
        service.running, service.pid = running, pid
        services.append(service)
    if problems:
        raise Refusal(
            "Installed units stand in the way; fix each, then run it again.\n  " + "\n  ".join(problems)
        )
    return services, left_alone


def _left_alone_note(service_id: str, pin: str = "") -> str:
    """The dry-run and report line for a unit the move does not touch."""
    if pin:
        return f"service: {service_id} is left alone (its state root setting {pin} is not in a location that moves)"
    return f"service: {service_id} is left alone (it runs no product entry point and holds no state root setting)"


def _stop(service: Service) -> None:
    """Stop the service and prove it stopped: the service manager says so, and its main process is gone."""
    if service.platform == "Darwin":
        _call(["launchctl", "bootout", f"gui/{os.getuid()}/{service.service_id}"], timeout=120)
        state = _launchd_state
    elif service.platform == "Windows":
        _call(_sc_exe_argv("stop", service.service_id), timeout=120)
        state = _windows_state
    else:
        _call(["systemctl", "--user", "stop", service.service_id], timeout=300)
        state = _systemd_state
    deadline = time.monotonic() + 30
    # `is not False`: a state the manager cannot parse is not proof the service went down.
    while state(service.service_id)[0] is not False or _alive(service.pid):
        if time.monotonic() > deadline:
            raise ServiceError(f"{service.service_id} still runs 30 seconds after the stop")
        time.sleep(0.5)


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


#: How long after a start the manager must still count the service running, and the outer bound on
#: waiting for that report. Module-level so tests can shrink the wait.
_START_STABLE_SECONDS = 1.5
_START_DEADLINE_SECONDS = 5.0


def _start(service: Service) -> str:
    """Start the service again and prove it stays up: the manager counts it truly running — `active`
    with a real main pid, never a restart delay or a pending state — and it is still that same
    process when the stable window ends. Launchd loads the plist afresh, so a rewritten state root
    takes effect."""
    if service.platform == "Darwin":
        _call(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(service.unit)], timeout=120)
        _call(["launchctl", "kickstart", f"gui/{os.getuid()}/{service.service_id}"], timeout=120)
        state = _launchd_active
    elif service.platform == "Windows":
        _call(_sc_exe_argv("start", service.service_id), timeout=120)
        state = _windows_active
    else:
        _call(["systemctl", "--user", "start", service.service_id], timeout=300)
        state = _systemd_active
    # The deadline bounds how long the service may take to come up; the stable window then runs in
    # full from the first running sample, so a slow start is judged on the same window as a fast one.
    deadline = time.monotonic() + _START_DEADLINE_SECONDS
    stable_at = 0.0
    first_pid: int | None = None
    while True:
        now = time.monotonic()
        running, pid = state(service.service_id)
        if running:
            if first_pid is None:
                first_pid = pid  # this same main process must still be there when the window ends
                stable_at = now + _START_STABLE_SECONDS
            elif pid != first_pid:
                break  # it came up, died and returned under another main pid inside the window
            if now >= stable_at:
                return f"pid {pid}" if pid else "up"
        elif first_pid is not None or now >= deadline:
            break  # it came up and fell straight back, or never came up
        time.sleep(0.25)
    raise ServiceError(f"{service.service_id} did not stay up after the start")


@contextmanager
def _operator_lock(runtime: Path | None) -> Iterator[None]:
    """Hold the managed operator lock that the upgrade and install take, so neither runs during the move."""
    if runtime is None or os.name == "nt" or not runtime.is_dir():
        yield  # no managed runtime: no operator can hold it
        return
    import fcntl

    path = runtime / "operator.lock"
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise Refusal(f"Could not open the service operator lock {path} ({error}).") from error
    with os.fdopen(descriptor, "r+b") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Refusal(f"The service operator lock {path} is not an owner-only file of this account.")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise Refusal(f"A service upgrade or install holds {path}. Let it finish, then run it again.") from error
        yield


@contextmanager
def _operator_locks(runtimes: list[Path | None]) -> Iterator[None]:
    """Every distinct managed unit's operator lock held at once, so no upgrade races the move."""
    with ExitStack() as stack:
        for runtime in dict.fromkeys(runtime for runtime in runtimes if runtime is not None):
            stack.enter_context(_operator_lock(runtime))
        yield


def _transition_receipt(service: Service) -> Path:
    """Where `scripts/_service-common.sh` (`evermatter_transition_receipt_path`) keeps this unit's upgrade receipt."""
    root = os.environ.get("EVERMATTER_TRANSITION_RECEIPT_ROOT", "").strip()
    if root:
        return Path(root) / f"{service.service_id}.json"
    if service.platform == "Darwin":
        return machine_paths.installer().config_root / "transitions" / f"{service.service_id}.json"
    return machine_paths.resolved_state_home() / "transitions" / f"{service.service_id}.json"


def _unfinished_operation(service: Service) -> str | None:
    """A record of a service upgrade, install or stop that has not finished, or None.

    Each names the state root it works on; moving the store under it would strand that operation.
    """
    receipt = _transition_receipt(service)
    if os.path.lexists(receipt):
        return f"An interrupted service upgrade left {receipt}. Finish it with `bash scripts/upgrade.sh --resume-stopped-transition`"
    if service.runtime is not None:
        for name, finish in (
            (managed_runtime.LAUNCHER_REFRESH_RECEIPT, "`bash scripts/upgrade.sh --refresh-launcher --resume-stopped-transition`"),
            ("transition.json", "`bash scripts/upgrade.sh --resume`"),
            ("stop-intent.json", "the recorded managed stop"),
        ):
            if os.path.lexists(service.runtime / name):
                return f"The managed service has an unfinished operation ({service.runtime / name}). Finish it with {finish}"
    return None


# --------------------------------------------------------------------------- #
# The service's state root setting
# --------------------------------------------------------------------------- #


def _move_roots(move: Move) -> list[tuple[Path, Path]]:
    """(spelling that moves away, spelling it moves to) pairs for one location: literal, then through
    its resolved parent. `move.undo` is the move's one direction decision, so the pin follows the data
    backwards in an undo rather than always towards the new product name.

    The resolved folder counts as well as the literal one, because the installer writes a pin resolved.
    """
    before, after = (move.new, move.old) if move.undo else (move.old, move.new)
    return list(
        dict.fromkeys(
            (
                (Path(os.path.normpath(before)), Path(os.path.normpath(after))),
                (Path(os.path.realpath(before.parent)) / before.name, Path(os.path.realpath(after.parent)) / after.name),
            )
        )
    )


def _pin_target_in_moves(pin: str, moves: list[Move]) -> str | None:
    """The pin rewritten to the moved path, when it names a place inside a location that moves; else None.

    It matches the words of the path, never its resolution: a pin that reaches a location through
    another link keeps working through the link this command leaves.
    """
    if not pin:
        return None
    try:
        path = Path(os.path.normpath(Path(pin).expanduser()))
    except (OSError, ValueError):
        return None
    for move in moves:
        for old_root, new_root in _move_roots(move):
            if path.is_relative_to(old_root):
                return str(new_root / path.relative_to(old_root))
    return None


def _path_in_moves(token: str, moves: list[Move]) -> Path | None:
    """The location that moves which `token` names inside, or None; like `_pin_target_in_moves`, for any word."""
    token = token.strip().strip('"').strip("'")
    if not token:
        return None
    try:
        path = Path(token).expanduser()
    except (OSError, ValueError):
        return None
    if not path.is_absolute():
        return None
    path = Path(os.path.normpath(path))
    for move in moves:
        if any(path.is_relative_to(old_root) for old_root, _ in _move_roots(move)):
            return move.old
    return None


def _strands_pin(pin: str, moves: list[Move]) -> bool:
    """Whether the pin reaches the state home that `--undo` moves without naming it, so no link would keep it valid.

    Only a real directory counts: when the state home is itself a link, `--undo` renames the link and the
    directory it points to stays where the pin finds it.
    """
    homes = [os.path.realpath(move.found) for move in moves if move.key == "state-home" and not machine_paths.is_link(move.found)]
    return bool(pin) and _under(os.path.realpath(Path(pin).expanduser()), homes)


# --------------------------------------------------------------------------- #
# The renames
# --------------------------------------------------------------------------- #


class Refusal(Exception):
    """The command stopped before it renamed anything; the message says what to change."""


def _junction(link: Path, target: Path) -> None:
    """A directory junction through the supported API. `cmd /c mklink` re-parses user paths, and
    `&`, `^` and `%` are legal in Windows user names — so no shell ever sees them."""
    import _winapi

    _winapi.CreateJunction(str(target), str(link))


def _make_link(link: Path, target: Path) -> None:
    if machine_paths.system() == "windows":
        _junction(link, target)
        return
    os.symlink(os.path.relpath(target, link.parent), link)


def _remove_link(link: Path) -> None:
    # A symlink is removed by unlink; a junction is a directory entry and goes by rmdir (never its target).
    if stat.S_ISLNK(os.lstat(link).st_mode):
        os.unlink(link)
    else:
        os.rmdir(link)


def _prune(folder: Path) -> None:
    try:
        folder.rmdir()  # only an empty folder goes
    except OSError:
        pass


def _apply(move: Move) -> None:
    """Rename one location and leave the links this direction leaves, or put it back and raise."""
    if move.undo:
        if os.path.lexists(move.dst):
            _remove_link(move.dst)  # `classify` proved `dst` is a link; it is the one the move left
        try:
            move.dst.parent.mkdir(parents=True, exist_ok=True)
            os.rename(move.src, move.dst)
        except OSError:
            if not os.path.lexists(move.dst):
                _make_link(move.dst, move.src)
            raise
        if move.link_back:
            try:
                _make_link(move.src, move.dst)
            except OSError:
                os.rename(move.dst, move.src)  # without its link a missed process could recreate the new path
                raise
        elif move.key == "mode-config":
            # Putting a move back: the helper's files return to the name it uses. Where that fails they
            # stay beside the config file, and the next run takes them from there.
            with contextlib.suppress(OSError):
                _move_helper_files(move.dst, move.src)
    else:
        # Checked again here: a process may have created or removed a path since the preflight.
        if not os.path.lexists(move.src):
            raise OSError(errno.ENOENT, "it went away after the check", str(move.src))
        joined = False
        if os.path.lexists(move.dst):
            if machine_paths.links_to(move.dst, move.src):
                _remove_link(move.dst)  # the link a completed `--undo` left; this move replaces it
            elif move.key == "mode-config" and _only_helper_files(move.dst, move.src):
                joined = True
            else:
                raise OSError(errno.EEXIST, "the new path appeared after the check", str(move.dst))
        try:
            if joined:
                _move_helper_files(move.dst, move.src)
                move.dst.rmdir()
            move.dst.parent.mkdir(parents=True, exist_ok=True)
            os.rename(move.src, move.dst)
            try:
                _make_link(move.src, move.dst)
            except OSError:
                os.rename(move.dst, move.src)  # without its link the old path would reach nothing
                raise
        except OSError:
            if joined:
                with contextlib.suppress(OSError):
                    _move_helper_files(move.src, move.dst)
            raise
    if move.prune_parent:
        _prune(move.src.parent)


def _revert(move: Move) -> None:
    """Undo `_apply` for one location that it completed."""
    _apply(Move(move.key, move.label, move.dst, move.dst, move.src, not move.undo, move.prune_parent, link_back=False))


def _describe(error: OSError) -> str:
    if error.errno == errno.EXDEV:
        return "the rename crosses filesystems"
    if getattr(error, "winerror", None) in (32, 33):
        # ERROR_SHARING_VIOLATION / ERROR_LOCK_VIOLATION: Windows refuses to rename a directory
        # another process holds open, so the check that scans processes has no Windows form.
        return "another process holds it, or a file in it, open"
    return error.strerror or str(error)


@dataclass
class Outcome:
    rows: list[str] = field(default_factory=list)
    failure: str | None = None
    moved: int = 0
    left_moved: bool = False


def _row(status: str, move: Move) -> str:
    return f"  {status:<14}{move.label}: {move.found} -> {move.dst}"


def _transact(moves: list[Move], statuses: dict[str, str], pin_step: Callable[[], str | None]) -> Outcome:
    """Apply every move, then the pin step; on any failure revert what was done, last first."""
    done: list[Move] = []
    failed: Move | None = None
    reason = ""
    for move in moves:
        if statuses[move.key] != MOVE:
            continue
        try:
            _apply(move)
        except OSError as error:
            failed, reason = move, f"could not move {move.found} ({_describe(error)})"
            break
        done.append(move)
    if failed is None and done:
        reason = pin_step() or ""
    if not reason:
        return Outcome([_row("moved" if move in done else statuses[move.key], move) for move in moves], None, len(done))
    stranded = []
    for move in reversed(done):
        try:
            _revert(move)
        except OSError:
            stranded.append(move)
    rows = []
    for move in moves:
        if move in stranded:
            rows.append(_row("LEFT MOVED", move))
        elif move in done:
            rows.append(_row("rolled back", move))
        else:
            rows.append(_row("FAILED" if move == failed else statuses[move.key] if statuses[move.key] != MOVE else "not moved", move))
    if stranded:
        reason += "; the rollback of the locations marked LEFT MOVED failed too, so move them back yourself"
    return Outcome(rows, reason, len(stranded), bool(stranded))


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="evermatter move-state",
        description=f"Rename the machine-local state directory, the mode config directory and the import journals from the "
        f"old `{machine_paths.LEGACY_NAME}` name to `{machine_paths.NAME}`, and leave a link at each old path. Stops "
        "every installed service that runs the product first and starts it again afterwards. A machine that never "
        "runs this keeps working.",
    )
    parser.add_argument(
        "--undo",
        action="store_true",
        help="rename every location back to the old name and leave a link at each new path",
    )
    parser.add_argument("--dry-run", action="store_true", help="list what would move and what would happen to the service")
    parser.add_argument(
        "--service-stopped",
        action="store_true",
        help="you stopped the Evermatter service yourself, or run none",
    )
    return parser


@dataclass
class Run:
    """One run's plan and everything it has to report, kept for a refusal as well as for success."""

    args: argparse.Namespace
    frm: str
    to: str
    moves: list[Move]
    statuses: dict[str, str] = field(default_factory=dict)
    services: list[Service] = field(default_factory=list)
    #: `service:` lines for units the move leaves alone — part of the report either way it ends.
    left_alone: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: Set when a service failed to start again after the move; the exit code reports it.
    failed_start: bool = False
    #: Services whose pin could not be put back during a rollback: they are left stopped, and the
    #: run reports partly moved — their pin still names the store the rollback emptied.
    skip_start: set[str] = field(default_factory=set)
    stranded_pins: bool = False

    def pending(self) -> list[Move]:
        return [move for move in self.moves if self.statuses[move.key] == MOVE]


def _check(run: Run, *, scan: bool) -> None:
    """Refuse unless every location can move now. It runs before the service stops and again after."""
    run.statuses = {move.key: classify(move) for move in run.moves}
    for move in run.pending():
        if move.key == "mode-config":
            # The old config directory must hold the mode config file and nothing else of another
            # kind; the helper's files reach it after an `--undo`. A vault
            # rooted at the home directory keeps its infrastructure tree at that same path —
            # `.exomem` is the shipped schema dir's name — and renaming it would cut the vault off.
            try:
                # A temporary left by an interrupted config write is the config's own and moves with it,
                # as does an editor's `~` backup of the config file.
                extra = sorted(
                    entry.name
                    for entry in os.scandir(move.old)
                    if entry.name != machine_paths.CONFIG_FILE
                    and not durable_write.is_temporary_name(entry.name, machine_paths.CONFIG_FILE)
                    and not (entry.name == machine_paths.CONFIG_FILE + "~" and entry.is_file(follow_symlinks=False))
                    and not _is_helper_file(entry)
                )
            except OSError:
                extra = []
            if extra:
                raise Refusal(
                    f"{move.old} holds more than the mode config file ({', '.join(extra)}): it may be the "
                    "infrastructure tree of a vault rooted at the home directory, and the mode config cannot "
                    "move or take that name. Move the vault's root off the home directory, then run it again."
                )
    conflicts = [move for move in run.moves if run.statuses[move.key] == CONFLICT]
    if conflicts:
        rows = "\n".join(
            f"  {move.label}:\n    {move.found}: {_holding(move.found)}\n    {move.dst}: {_holding(move.dst)}" for move in conflicts
        )
        raise Refusal(
            f"Both the `{run.frm}` and the `{run.to}` name hold data for {len(conflicts)} location(s). Keep the one you "
            f"need, rename or remove the other yourself, and run it again.\n{rows}"
        )
    crossing = [move for move in run.pending() if _crosses_filesystems(move)]
    if crossing:
        rows = "\n".join(_row("crosses", move) for move in crossing)
        raise Refusal(f"A rename would cross filesystems, which needs a copy. Put both names on one filesystem and run it again.\n{rows}")
    for service in run.services:
        unfinished = _unfinished_operation(service)
        if unfinished:
            raise Refusal(f"{unfinished}, then run it again.")
        pin = effective_pin(service)
        if (
            run.args.undo
            and _pin_target_in_moves(pin, run.moves) is None
            and _strands_pin(pin, run.pending())
        ):
            raise Refusal(
                f"The {service.service_id} service's state root setting ({pin}, in "
                f"{service.binding.path}) reaches the state directory through another path, and no link will "
                f"be left to keep it valid. Set it to the `{run.to}` path yourself, then run it again."
            )
    home = next((move.found for move in run.pending() if move.key == "state-home"), None)
    # The process check below sees only this account's processes; the lock probe also sees a lock whose holder it cannot read.
    held = _held_lock(home) if home is not None else None
    if held is not None:
        raise Refusal(f"Another process holds {held}. Stop it and run it again.")
    users = _users(run.pending()) if scan else []
    if users:
        raise Refusal(f"These processes use the data: {', '.join(users)}. Close them and run it again.")


def _service_plan(run: Run) -> tuple[list[Service], list[str]]:
    """The services this run stops — those whose state lies inside a location that moves — and each one's line."""
    services = run.services
    if not services:
        return [], ["service: none installed"]
    moving = [
        s
        for s in services
        # One effective pin decides which store the service uses — the binding file's pin first.
        if _pin_target_in_moves(effective_pin(s), run.moves) is not None or not effective_pin(s)
    ]
    loose = [s for s in services if s not in moving]
    if run.args.service_stopped:
        running = [s.service_id for s in moving if s.running]
        if running:
            raise Refusal(f"--service-stopped was given, but the service {', '.join(running)} runs.")
        stops = []
    else:
        unknown = next((s for s in moving if s.running is None), None)
        if unknown is not None:
            raise Refusal(
                f"Could not read whether the service {unknown.service_id} runs ({unknown.state_error}). Stop it "
                "yourself, then run it with --service-stopped."
            )
        stops = [s for s in moving if s.running]
    lines = [
        f"service: {service.service_id} is stopped before the move and started again after it"
        if service in stops
        else f"service: {service.service_id} is not running and stays stopped"
        for service in moving
    ]
    lines += [f"service: {service.service_id} is left alone (its state root setting does not move)" for service in loose]
    return stops, lines


def _pin_notes(run: Run) -> list[str]:
    """One line per installed unit's state root setting: its rewritten path, or why it is left."""
    lines = []
    for service in run.services:
        # The pin written is the file's when set; a registry/environment pin is copied into the file.
        pin = effective_pin(service)
        target = _pin_target_in_moves(pin, run.moves)
        if target is not None:
            lines.append(
                f"service: {service.service_id} state root setting {pin} -> {target} "
                f"(in {service.binding.path})"
            )
        elif pin:
            lines.append(
                f"service: {service.service_id} state root setting {pin} "
                "is not in a location that moves; it stays"
            )
        else:
            lines.append(f"service: {service.service_id} has no state root setting; it follows the state home")
    return lines


def main(argv: list[str]) -> int:
    args = _parser().parse_args(argv)
    frm, to = (machine_paths.NAME, machine_paths.LEGACY_NAME) if args.undo else (machine_paths.LEGACY_NAME, machine_paths.NAME)
    try:
        run = Run(args, frm, to, plan(args.undo))
    except RuntimeError:  # `Path.home()` names no home
        print("Nothing moved. This account has no home directory. Set HOME and run it again.", file=sys.stderr)
        return 2
    try:
        return _main(run)
    except Refusal as refusal:
        print("\n".join([f"Nothing moved. {refusal}", *(f"  {note}" for note in run.notes)]), file=sys.stderr)
        return 1 if run.failed_start else 2


def _main(run: Run) -> int:
    run.statuses = {move.key: classify(move) for move in run.moves}
    if not run.pending() and CONFLICT not in run.statuses.values():
        print(f"Nothing to move: no location holds data under the `{run.frm}` name that still needs to move.")
        return 0
    run.services, run.left_alone = find_services(run.pending(), run.args.service_stopped)
    stops, service_lines = _service_plan(run)
    service_lines += run.left_alone
    pin_lines = _pin_notes(run)
    if run.args.dry_run:
        _check(run, scan=not stops)
        lines = [_row("would move" if run.statuses[move.key] == MOVE else run.statuses[move.key], move) for move in run.moves]
        print(f"Would move {len(run.pending())} location(s) from the `{run.frm}` name to `{run.to}`. Nothing changed.")
        print("\n".join([*lines, *(f"  {line}" for line in service_lines), *(f"  {line}" for line in pin_lines)]))
        return 0
    run.notes.extend(run.left_alone)

    with _operator_locks([service.runtime for service in run.services]):
        _check(run, scan=not stops)
        stopped: list[Service] = []
        try:
            for service in stops:
                stopped.append(service)  # before the stop: a stop that fails half-way still gets a start
                try:
                    _stop(service)
                except ServiceError as error:
                    raise Refusal(
                        f"The {service.service_id} service did not stop cleanly, so its state was left alone: {error}"
                    ) from error
                run.notes.append(f"service: stopped {service.service_id} (pid {service.pid}) before the move")
            if stopped:
                _check(run, scan=True)  # the services are down: nothing may use the data now
            outcome = _transact(run.moves, run.statuses, lambda: _rewrite_pins(run))
        finally:
            for service in stopped:
                if service.service_id in run.skip_start:
                    run.failed_start = True
                    run.notes.append(
                        f"service: {service.service_id} was NOT started again — its state root could not be "
                        "put back; point it at the restored store and start it yourself"
                    )
                    continue
                try:
                    run.notes.append(f"service: started again ({service.service_id}, {_start(service)})")
                except ServiceError as error:
                    run.failed_start = True
                    run.notes.append(f"service: {service.service_id} did NOT start again ({error}); start it yourself")
    if outcome.failure is None and not run.args.undo:
        # The new state home anchors the machine's name decision, also when no state home existed to move.
        machine_paths.state_home(machine_paths.NAME).mkdir(mode=0o700, parents=True, exist_ok=True)
    if outcome.failure is None:
        run.notes.extend(_environment_pin_notes(run.moves))
    report = "\n".join([*outcome.rows, *(f"  {note}" for note in run.notes)])
    if outcome.failure is None:
        again = "" if run.args.undo else " Undo it with `evermatter move-state --undo`."
        print(f"Moved {outcome.moved} location(s) from the `{run.frm}` name to `{run.to}`.{again}\n{report}")
        return 1 if run.failed_start else 0
    status = "Partly moved" if outcome.left_moved or run.stranded_pins else "Rolled back, nothing is moved"
    print(f"{status}: {outcome.failure}.\n{report}", file=sys.stderr)
    return 1


def _environment_pin_notes(moves: list[Move]) -> list[str]:
    """One note per state-root name this shell exports that still names a moved location.

    It reads the environment as the user set it: package import renames an `EXOMEM_` name into its
    `EVERMATTER_` one, and a hint that named only the new name would leave the old export in place,
    holding a different value the next run refuses as a placement conflict.
    """
    canonical, *aliases = env_compat.names_for("EVERMATTER_STATE_ROOT")
    environment = env_compat.inherited_environment()
    notes: list[str] = []
    for name in (canonical, *aliases):
        target = _pin_target_in_moves(environment.get(name, ""), moves)
        if target is None:
            continue
        if name == canonical:
            notes.append(f"{name} in this environment names {environment[name]}; set it to {target}")
        else:
            notes.append(
                f"{name} in this environment names {environment[name]}; replace it with "
                f"{canonical}={target} and unset {name}"
            )
    return notes


def _rewrite_pins(run: Run) -> str | None:
    """Point each service's state root setting at its moved directory, all together or not at all.

    A setting left on the old path does NOT keep working through the link the move leaves: the service's
    secure opens refuse to follow it, so a failed rewrite would leave the service failing closed on its
    store. The pins change as one transaction: each binding's original bytes are kept, and a failed write
    restores every pin already written before `_transact` reverts the renames — a unit never restarts
    onto a pin that names a store the rollback emptied.
    """
    written: list[Service] = []
    failure = ""
    for service in run.services:
        # The file pin is rewritten when set; a pin that lives only in the service manager's
        # environment (NSSM's AppEnvironmentExtra) is written into the file, which the server loads over it.
        target = _pin_target_in_moves(effective_pin(service), run.moves)
        if target is None:
            continue
        try:
            service_state_binding.write(service.binding, target)
        except OSError as error:
            failure = f"could not set the {service.service_id} service's state root to {target} ({error})"
            break
        written.append(service)
        run.notes.append(f"service: {service.service_id} state root setting now {target}")
    if not failure:
        return None
    for service in written:
        original = service.binding._original  # captured when the binding was read, before any rename ran
        try:
            if original is None:
                service.binding.path.unlink()
            else:
                service_state_binding.restore(service.binding, original)
        except OSError as error:
            failure += f"; and the {service.service_id} service's state root could not be put back ({error})"
            run.stranded_pins = True
            run.skip_start.add(service.service_id)
        else:
            run.notes.append(
                f"service: {service.service_id} state root setting back on {service.binding.existing}"
            )
    return failure
