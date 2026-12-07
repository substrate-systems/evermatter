"""`evermatter move-state`: rename the machine-local product directories to the new name.

OpenSpec change `rename-stored-identifiers-to-evermatter`, design D6. On POSIX the command renames
every location that `machine_paths` names from the `exomem` name to `evermatter` (`--undo` renames
them back) and leaves a symbolic link at each old path. Each rename is one `os.rename`, atomic and
free of extra disk. The machine's one name decision (`machine_paths.name_for`) flips with the state
home, so every reader follows at once, and the links carry a stale path of an older release or an
old hook to the same data. What opens a stale path securely fails closed through a link, never on an
empty store, which is why the service's own state root setting is rewritten rather than left on the
link. `--undo` removes the old-path links and leaves a link at each new path, so a process the scan
missed writes through it into the restored store instead of recreating a real directory that the
name decision would prefer over it. The command refuses on Windows: the managed service's pin there
lives in the app directory's `.env`, which the command does not rewrite, and the service's secure
directory walk refuses the reparse point a link would need.

The command moves nothing while the data may be in use. It stops the managed background service
first and starts it again afterwards, whatever happens between. It refuses when both names hold
data, when a rename would cross filesystems, while a service upgrade or install is unfinished or
running, and while another process holds a lock or a file under a location. A failed rename or
link rolls back every location already moved, so no location stays half-moved.
"""

from __future__ import annotations

import argparse
import errno
import os
import plistlib
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import machine_paths, service_state_binding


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
    if layout != "windows":  # the Windows mode config sits in the machine-wide directory, which never moves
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
    return MOVE if not os.path.lexists(move.dst) or machine_paths.links_to(move.dst, move.found) else CONFLICT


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
                found.append(f"pid {entry.name} ({Path(f'/proc/{entry.name}/comm').read_text().strip()})")
        except OSError:  # the process ended, or is not readable: neither holds our data
            continue
    return found


def _under_any(paths: list[str], roots: list[str]) -> bool:
    return any(_under(path, roots) for path in paths)


def _users_on_macos(roots: list[str]) -> list[str]:
    """The same check through `lsof`, which lists working directories as well as open files."""
    done = subprocess.run(
        ["lsof", "-nPw", "-u", str(os.getuid()), "-Fpcn"], capture_output=True, text=True, timeout=120, check=False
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
    return []  # the command refuses on Windows before this runs; no other layout has a scan


# --------------------------------------------------------------------------- #
# The managed service
# --------------------------------------------------------------------------- #


class ServiceError(Exception):
    """A service manager call failed; the message says which and why."""


def _call(command: list[str], timeout: int = 60) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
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


def _systemd_state(service_id: str) -> tuple[bool, int]:
    """Whether systemd counts the unit as up, and its main pid (0 for none).

    `ActiveState`, not the pid: a unit waiting to restart has no main pid yet and would start on its own mid-move.
    """
    out = _call(["systemctl", "--user", "show", service_id, "--property=ActiveState", "--property=MainPID"])
    values = dict(line.partition("=")[::2] for line in out.splitlines() if "=" in line)
    pid = values.get("MainPID", "0")
    return values.get("ActiveState") not in ("inactive", "failed"), int(pid) if pid.isdigit() else 0


def _launchd_state(service_id: str) -> tuple[bool, int]:
    try:
        out = _call(["launchctl", "print", f"gui/{os.getuid()}/{service_id}"])
    except ServiceError:
        return False, 0  # `launchctl print` fails for a job that is not loaded
    pids = [line.split("=", 1)[1].strip() for line in out.splitlines() if line.strip().startswith("pid =")]
    return True, int(pids[0]) if pids and pids[0].isdigit() else 0


def find_service() -> Service | None:
    """The installed service, or None. Raise `Refusal` when it exists but cannot be read."""
    layout = machine_paths.system()
    if layout == "windows":
        return None
    if layout == "macos":
        unit = Path.home() / "Library" / "LaunchAgents" / "com.exomem.plist"
    else:
        from . import managed_runtime

        unit = managed_runtime.default_unit_path()
    if not unit.is_file():
        return None
    platform = "Darwin" if layout == "macos" else "Linux"
    try:
        # A setting that cannot be read never counts as no setting: the service could start on an empty store.
        binding = service_state_binding.read(unit, platform)
        service_id = str(plistlib.loads(unit.read_bytes())["Label"]) if layout == "macos" else unit.name.removesuffix(".service")
    except (service_state_binding.BindingError, OSError, UnicodeError, ValueError, KeyError) as error:
        raise Refusal(
            f"Could not read the service unit {unit} or its state root setting ({error}). Nothing can prove which "
            "store the service uses, so fix the unit, then run it again."
        ) from error
    runtime = None
    if layout != "macos":
        from . import managed_runtime

        runtime = managed_runtime.runtime_dir(unit)
    try:
        running, pid = (_launchd_state if layout == "macos" else _systemd_state)(service_id)
    except ServiceError as error:
        return Service(unit, service_id, platform, binding, None, 0, runtime, str(error))
    return Service(unit, service_id, platform, binding, running, pid, runtime)


def _stop(service: Service) -> None:
    """Stop the service and prove it stopped: the service manager says so, and its main process is gone."""
    if service.platform == "Darwin":
        _call(["launchctl", "bootout", f"gui/{os.getuid()}/{service.service_id}"], timeout=120)
        state = _launchd_state
    else:
        _call(["systemctl", "--user", "stop", service.service_id], timeout=300)
        state = _systemd_state
    deadline = time.monotonic() + 30
    while state(service.service_id)[0] or _alive(service.pid):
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


def _start(service: Service) -> str:
    """Start the service again. Launchd loads the plist afresh, so a rewritten state root takes effect."""
    if service.platform == "Darwin":
        _call(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(service.unit)], timeout=120)
        _call(["launchctl", "kickstart", f"gui/{os.getuid()}/{service.service_id}"], timeout=120)
        running, pid = _launchd_state(service.service_id)
    else:
        _call(["systemctl", "--user", "start", service.service_id], timeout=300)
        running, pid = _systemd_state(service.service_id)
    return f"pid {pid}" if pid else ("starting" if running else "not running yet")


@contextmanager
def _operator_lock(runtime: Path | None) -> Iterator[None]:
    """Hold the managed operator lock that the upgrade and install take, so neither runs during the move."""
    if runtime is None or os.name == "nt" or not runtime.is_dir():
        yield  # no managed runtime: no operator can hold it
        return
    import fcntl
    import stat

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


def _transition_receipt(service: Service) -> Path:
    """Where `scripts/_service-common.sh` (`exomem_transition_receipt_path`) keeps this unit's upgrade receipt."""
    root = os.environ.get("EXOMEM_TRANSITION_RECEIPT_ROOT", "").strip()
    if root:
        return Path(root) / f"{service.service_id}.json"
    if service.platform == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Exomem" / "transitions" / f"{service.service_id}.json"
    return machine_paths.resolved_state_home() / "transitions" / f"{service.service_id}.json"


def _unfinished_operation(service: Service) -> str | None:
    """A record of a service upgrade, install or stop that has not finished, or None.

    Each names the state root it works on; moving the store under it would strand that operation.
    """
    from . import managed_runtime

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


def _pin_target(pin: str, frm: str, to: str) -> str | None:
    """The pin rewritten to the new name, when it names a place in the state home that moves; else None.

    It matches the words of the path, never its resolution: a pin that reaches the state home through
    another link keeps working through the link this command leaves. The unresolved and the resolved state
    folder both count, because the installer writes the pin resolved.
    """
    if not pin:
        return None
    path = Path(os.path.normpath(Path(pin).expanduser()))
    base = machine_paths.state_base()
    for folder in dict.fromkeys((Path(os.path.normpath(base)), Path(os.path.realpath(base)))):
        if path.is_relative_to(folder / frm):
            return str(folder / to / path.relative_to(folder / frm))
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


def _make_link(link: Path, target: Path) -> None:
    os.symlink(os.path.relpath(target, link.parent), link)


def _remove_link(link: Path) -> None:
    os.unlink(link)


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
    else:
        # Checked again here: a process may have created or removed a path since the preflight.
        if not os.path.lexists(move.src):
            raise OSError(errno.ENOENT, "it went away after the check", str(move.src))
        if os.path.lexists(move.dst):
            if not machine_paths.links_to(move.dst, move.src):
                raise OSError(errno.EEXIST, "the new path appeared after the check", str(move.dst))
            _remove_link(move.dst)  # the link a completed `--undo` left; this move replaces it
        move.dst.parent.mkdir(parents=True, exist_ok=True)
        os.rename(move.src, move.dst)
        try:
            _make_link(move.src, move.dst)
        except OSError:
            os.rename(move.dst, move.src)  # without its link the old path would reach nothing
            raise
    if move.prune_parent:
        _prune(move.src.parent)


def _revert(move: Move) -> None:
    """Undo `_apply` for one location that it completed."""
    _apply(Move(move.key, move.label, move.dst, move.dst, move.src, not move.undo, move.prune_parent, link_back=False))


def _describe(error: OSError) -> str:
    if error.errno == errno.EXDEV:
        return "the rename crosses filesystems"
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
        f"old `{machine_paths.LEGACY_NAME}` name to `{machine_paths.NAME}`, and leave a link at each old path. Stops the "
        "managed service first and starts it again afterwards. A machine that never runs this keeps working.",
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
    service: Service | None = None
    notes: list[str] = field(default_factory=list)
    #: Set when the service failed to start again after the move; the exit code reports it.
    failed_start: bool = False

    def pending(self) -> list[Move]:
        return [move for move in self.moves if self.statuses[move.key] == MOVE]


def _configured_vault() -> tuple[Path, str] | None:
    """The vault this machine is configured to serve, and what configured it, or None.

    `vault.resolve_local_vault`'s sources without its validation: what matters here is which
    directory the configuration claims, not whether the vault loads.
    """
    raw = os.environ.get("EXOMEM_VAULT_PATH", "").strip()
    if raw:
        return Path(raw).expanduser(), "EXOMEM_VAULT_PATH"
    from . import install_info

    root = install_info.managed_vault_root()
    return (root, "the managed install record") if root is not None else None


def _check(run: Run, *, scan: bool) -> None:
    """Refuse unless every location can move now. It runs before the service stops and again after."""
    run.statuses = {move.key: classify(move) for move in run.moves}
    configured = _configured_vault()
    if configured is not None:
        from .vault import SHIPPED_SCHEMA_DIRNAME

        vault, source = configured
        for move in run.pending():
            if move.key == "mode-config" and os.path.realpath(move.old) == os.path.realpath(
                vault / SHIPPED_SCHEMA_DIRNAME
            ):
                raise Refusal(
                    f"{move.old} is the `{SHIPPED_SCHEMA_DIRNAME}` infrastructure tree of the vault configured at "
                    f"{vault} by {source}; the mode config cannot move or take that name. Move the vault's root "
                    "off the home directory, then run it again."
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
    service = run.service
    if service is not None:
        unfinished = _unfinished_operation(service)
        if unfinished:
            raise Refusal(f"{unfinished}, then run it again.")
        if run.args.undo and _pin_target(service.binding.existing, run.frm, run.to) is None and _strands_pin(service.binding.existing, run.pending()):
            raise Refusal(
                f"The service's state root setting ({service.binding.existing}, in {service.binding.path}) reaches the "
                "state directory through another path, and no link will be left to keep it valid. Set it to the "
                f"`{run.to}` path yourself, then run it again."
            )
    home = next((move.found for move in run.pending() if move.key == "state-home"), None)
    # The process check below sees only this account's processes; the lock probe also sees a lock whose holder it cannot read.
    held = _held_lock(home) if home is not None else None
    if held is not None:
        raise Refusal(f"Another process holds {held}. Stop it and run it again.")
    users = _users(run.pending()) if scan else []
    if users:
        raise Refusal(f"These processes use the data: {', '.join(users)}. Close them and run it again.")


def _service_plan(run: Run) -> tuple[bool, str]:
    """Whether this run stops the service, and the sentence that says what happens to it."""
    service = run.service
    if service is None:
        return False, "service: none installed"
    if run.args.service_stopped:
        if service.running:
            raise Refusal(f"--service-stopped was given, but the service {service.service_id} runs.")
        return False, f"service: {service.service_id} is stopped (--service-stopped) and stays stopped"
    if service.running is None:
        raise Refusal(
            f"Could not read whether the service {service.service_id} runs ({service.state_error}). Stop it yourself, "
            "then run it with --service-stopped."
        )
    if service.running:
        return True, f"service: {service.service_id} is stopped before the move and started again after it"
    return False, f"service: {service.service_id} is not running and stays stopped"


def _pin_note(run: Run) -> str | None:
    service = run.service
    if service is None:
        return None
    target = _pin_target(service.binding.existing, run.frm, run.to)
    if target is not None:
        return f"service: state root setting {service.binding.existing} -> {target} (in {service.binding.path})"
    if service.binding.existing:
        return f"service: state root setting {service.binding.existing} is not in a location that moves; it stays"
    return None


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
    if machine_paths.system() == "windows":
        raise Refusal("The move is not available on Windows yet; this machine keeps working on its current paths.")
    run.statuses = {move.key: classify(move) for move in run.moves}
    if not run.pending() and CONFLICT not in run.statuses.values():
        print(f"Nothing to move: no location holds data under the `{run.frm}` name that still needs to move.")
        return 0
    run.service = find_service()
    stops, service_line = _service_plan(run)
    pin_line = _pin_note(run)
    if run.args.dry_run:
        _check(run, scan=not stops)
        lines = [_row("would move" if run.statuses[move.key] == MOVE else run.statuses[move.key], move) for move in run.moves]
        print(f"Would move {len(run.pending())} location(s) from the `{run.frm}` name to `{run.to}`. Nothing changed.")
        print("\n".join([*lines, f"  {service_line}", *([f"  {pin_line}"] if pin_line else [])]))
        return 0

    service = run.service
    with _operator_lock(service.runtime if service is not None else None):
        _check(run, scan=not stops)
        stopped = False
        try:
            if stops:
                assert service is not None
                stopped = True  # set first: a stop that fails half-way still gets a start
                try:
                    _stop(service)
                except ServiceError as error:
                    raise Refusal(f"The service did not stop cleanly, so its state was left alone: {error}") from error
                run.notes.append(f"service: stopped (pid {service.pid}) before the move")
                _check(run, scan=True)  # the service is down: nothing may use the data now
            outcome = _transact(run.moves, run.statuses, lambda: _rewrite_pin(run))
        finally:
            if stopped:
                assert service is not None
                try:
                    run.notes.append(f"service: started again ({_start(service)})")
                except ServiceError as error:
                    run.failed_start = True
                    run.notes.append(f"service: did NOT start again ({error}); start it yourself")
    if outcome.failure is None and not run.args.undo:
        # The new state home anchors the machine's name decision, also when no state home existed to move.
        machine_paths.state_home(machine_paths.NAME).mkdir(mode=0o700, parents=True, exist_ok=True)
    for setting in ("EXOMEM_STATE_ROOT", "EVERMATTER_STATE_ROOT"):
        target = _pin_target(os.environ.get(setting, ""), run.frm, run.to)
        if outcome.failure is None and target:
            run.notes.append(f"{setting} in this environment names {os.environ[setting]}; set it to {target}")
    report = "\n".join([*outcome.rows, *(f"  {note}" for note in run.notes)])
    if outcome.failure is None:
        again = "" if run.args.undo else " Undo it with `evermatter move-state --undo`."
        print(f"Moved {outcome.moved} location(s) from the `{run.frm}` name to `{run.to}`.{again}\n{report}")
        return 1 if run.failed_start else 0
    status = "Partly moved" if outcome.left_moved else "Rolled back, nothing is moved"
    print(f"{status}: {outcome.failure}.\n{report}", file=sys.stderr)
    return 1


def _rewrite_pin(run: Run) -> str | None:
    """Point the service's state root setting at the moved directory. Return why it failed; that rolls the move back.

    A setting left on the old path does NOT keep working through the link the move leaves: the service's
    secure opens refuse to follow it, so a failed rewrite would leave the service failing closed on its
    store. The move is undone instead, exactly as `--undo` does on a pin failure.
    """
    service = run.service
    if service is None:
        return None
    target = _pin_target(service.binding.existing, run.frm, run.to)
    if target is None:
        return None
    try:
        service_state_binding.write(service.binding, target)
    except OSError as error:
        return f"could not set the service's state root to {target} ({error})"
    run.notes.append(f"service: state root setting now {target}")
    return None
