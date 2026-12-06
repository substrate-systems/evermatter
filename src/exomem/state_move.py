"""`evermatter move-state`: rename the machine-local product directories to the new name.

OpenSpec change `rename-stored-identifiers-to-evermatter`, design D6. The command renames the state
directory, the mode config file and the import journals from the `exomem` name to `evermatter`
(`--undo` renames them back). Each move is one `os.rename`: atomic, and free of extra disk. Readers
need no migration, because `machine_paths.resolve` follows whichever name exists.

The command moves nothing while an Evermatter process may hold the data:

- it stops a managed background service first (the routines of `scripts/_service-common.sh`, the
  ones `upgrade.sh` uses, reached through `bash`) and starts it again afterwards;
- it refuses while another process holds a lock under the state directory;
- it refuses when both names exist, or when a rename would cross filesystems.

A failed rename rolls back the locations already moved, so no location stays half-moved.
"""

from __future__ import annotations

import argparse
import errno
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import machine_paths


@dataclass(frozen=True)
class Move:
    """One rename: where the data is when the command plans, where it is when it runs, and where it goes."""

    label: str
    found: Path
    src: Path
    dst: Path
    #: The source's folder holds nothing else of ours, so an emptied one is removed (never the state home's).
    prune_parent: bool = False


def _rebased(path: Path, old_home: Path, new_home: Path) -> Path:
    """Where `path` sits once the state home moved from `old_home` to `new_home`."""
    try:
        return new_home / path.relative_to(old_home)
    except ValueError:
        return path


def plan(frm: str, to: str) -> list[Move]:
    """The renames, in the order they run, that take every location from the `frm` name to the `to` name."""
    home_from, home_to = machine_paths.state_home(frm), machine_paths.state_home(to)
    config_from = machine_paths.config_file(frm)
    moves = [
        Move("state directory", home_from, home_from, home_to),
        Move("mode config", config_from, config_from, machine_paths.config_file(to), prune_parent=True),
    ]
    journals_from, journals_to = machine_paths.journal_home(frm), machine_paths.journal_home(to)
    for folder in machine_paths.JOURNAL_FOLDERS:
        found = journals_from / folder
        src = _rebased(found, home_from, home_to)  # inside the state home on Linux and Windows
        dst = journals_to / folder
        if src != dst:  # equal on Linux: the state directory's own rename already carries the journals
            moves.append(Move(f"import journals ({folder})", found, src, dst, prune_parent=True))
    return moves


# --------------------------------------------------------------------------- #
# Preflight
# --------------------------------------------------------------------------- #


def _nearest_existing(path: Path) -> Path:
    while not os.path.lexists(path):
        path = path.parent
    return path


def _crosses_filesystems(move: Move) -> bool:
    # `lstat`: a symlink is renamed as itself, so its own device is its parent's.
    return os.lstat(move.found).st_dev != os.stat(_nearest_existing(move.dst.parent)).st_dev


def _held_lock(home: Path) -> Path | None:
    """A lock file under `home`'s state root that another process holds, or None."""
    from . import mutation_lock

    state = home / "state"
    for path in (*(state / "mutation-locks").glob("*.lock"), *state.glob("*/*.lock")):
        if mutation_lock.lock_file_is_held(path):
            return path
    return None


# --------------------------------------------------------------------------- #
# The managed service, through the shell routines `upgrade.sh` uses
# --------------------------------------------------------------------------- #


class ServiceError(Exception):
    """A service routine failed; the message says which and why."""


@dataclass(frozen=True)
class Service:
    unit: Path
    service_id: str
    transition_receipt: Path
    worker_pid: int


def _scripts_dir() -> Path | None:
    """The checkout's `scripts/`, present only where the package runs from a checkout."""
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    return scripts if (scripts / "_service-common.sh").is_file() else None


def _shell(scripts: Path, body: str, *args: str, timeout: int = 60) -> str:
    """Run `body` with the service routines loaded; return its output, or raise `ServiceError`."""
    script = f'set -euo pipefail; . "$1/_service-common.sh"; shift; {body}'
    try:
        done = subprocess.run(
            ["bash", "-c", script, "bash", str(scripts), *args],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ServiceError(f"{type(error).__name__}: {error}") from error
    if done.returncode != 0:
        raise ServiceError((done.stderr or done.stdout).strip() or f"exit status {done.returncode}")
    return done.stdout.strip()


def _installed_unit_without_scripts() -> Path | None:
    """The unit file that a machine with no checkout scripts has, so the command can refuse to guess."""
    if sys.platform == "darwin":
        unit = Path.home() / "Library" / "LaunchAgents" / "com.exomem.plist"
    else:
        from . import managed_runtime

        unit = managed_runtime.default_unit_path()
    return unit if unit.is_file() else None


def _find_service(scripts: Path) -> Service | None:
    body = (
        'unit="$(exomem_unit_file)" || exit 0; [[ -f "$unit" ]] || exit 0; '
        'id="$(exomem_service_id "$unit")"; '
        'printf "%s\\n" "$unit" "$id" "$(exomem_transition_receipt_path "$id")" "$(exomem_service_worker_pid "$id")"'
    )
    lines = _shell(scripts, body).splitlines()
    if not lines:
        return None
    unit, service_id, receipt, pid = lines
    return Service(Path(unit), service_id, Path(receipt), int(pid))


def _stop_service(scripts: Path, service: Service) -> None:
    """Stop the service as `upgrade.sh` does and prove its worker and port are gone."""
    body = (
        'exomem_stop_service "$2"; port="$(exomem_service_port "$1")"; '
        'exomem_assert_service_stopped "$3" "$port" "$2"'
    )
    _shell(scripts, body, str(service.unit), service.service_id, str(service.worker_pid), timeout=300)


def _start_service(scripts: Path, service: Service) -> str:
    body = 'exomem_start_service "$1" "$2"; exomem_wait_worker_pid 60 "$2"'
    return _shell(scripts, body, str(service.unit), service.service_id, timeout=150)


def _repin_service(scripts: Path, service: Service, old_home: Path, new_home: Path) -> str | None:
    """Point the service's pinned state root at the moved directory; return the new root, or None.

    A managed install pins its state root in the unit's environment. A pin that names a place inside the
    moved state home would otherwise point at nothing, and the service would start on an empty store.
    A pin elsewhere, or no pin, stays as it is.
    """
    try:
        bound = Path(_shell(scripts, 'exomem_bind_service_state_root "$1" "$2" "" select', str(service.unit), sys.executable))
        relative = bound.relative_to(old_home)
    except (ServiceError, ValueError):
        return None
    target = new_home / relative
    _shell(scripts, 'exomem_bind_service_state_root "$1" "$2" "$3" rebind', str(service.unit), sys.executable, str(target))
    return str(target)


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


class Refusal(Exception):
    """The command stopped before it changed anything; the message says what to change."""


def _rename(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.rename(src, dst)


def _prune(folder: Path) -> None:
    try:
        folder.rmdir()  # only an empty folder goes
    except OSError:
        pass


def _run_moves(moves: list[Move]) -> tuple[list[Move], Move | None, OSError | None]:
    """Rename in order and stop at the first failure. Return the moves done, the one that failed and why."""
    done: list[Move] = []
    for move in moves:
        try:
            _rename(move.src, move.dst)
        except OSError as error:
            return done, move, error
        done.append(move)
        if move.prune_parent:
            _prune(move.src.parent)
    return done, None, None


def _roll_back(done: list[Move]) -> list[Move]:
    """Rename the done moves back, last first. Return the ones that could not go back."""
    stranded: list[Move] = []
    for move in reversed(done):
        try:
            _rename(move.dst, move.src)
        except OSError:
            stranded.append(move)
    return stranded


def _describe(error: OSError | None) -> str:
    if error is not None and error.errno == errno.EXDEV:
        return "the rename crosses filesystems"
    return (error.strerror or str(error)) if error is not None else "unknown error"


@dataclass
class Transaction:
    """What the renames did, as one row per location, and why they stopped when they did."""

    rows: list[str]
    failure: str | None
    notes: list[str]


def _row(status: str, move: Move) -> str:
    return f"  {status:<12}{move.label}: {move.found} -> {move.dst}"


def _control(args: argparse.Namespace) -> tuple[Service | None, Path | None]:
    """Find the service this command must stop, or refuse when it cannot be sure none runs."""
    if os.name == "nt":
        if not args.service_stopped:
            raise Refusal("This command cannot stop a Windows service. Stop the Evermatter service, then run it with --service-stopped.")
        return None, None
    scripts = _scripts_dir()
    if scripts is None:
        unit = _installed_unit_without_scripts()
        if unit is not None and not args.service_stopped:
            raise Refusal(
                f"The service unit {unit} exists, and this install has no checkout scripts to stop it. "
                "Stop the service yourself, then run it with --service-stopped."
            )
        return None, None
    try:
        service = _find_service(scripts)
    except ServiceError as error:
        raise Refusal(f"Could not read the service state: {error}") from error
    if service is not None:
        if os.path.lexists(service.transition_receipt):
            raise Refusal(
                f"An interrupted service upgrade left {service.transition_receipt}. Finish it with "
                "`bash scripts/upgrade.sh --resume-stopped-transition`, then run it again."
            )
        if service.worker_pid and args.service_stopped:
            raise Refusal(f"--service-stopped was given, but the service worker (pid {service.worker_pid}) is running.")
    return service, scripts


def _transact(
    present: list[Move], service: Service | None, scripts: Path | None, home_old: Path, home_new: Path, *, uncontrolled: bool
) -> Transaction:
    state = next((move for move in present if move.label == "state directory"), None)
    notes: list[str] = []
    if state is not None:
        held = _held_lock(state.found)
        if held is not None:
            return Transaction([_row("not moved", move) for move in present], f"another process holds {held}; stop it and run it again", notes)
    done, failed, error = _run_moves(present)
    if failed is not None:
        stranded = _roll_back(done)
        rows = []
        for move in present:
            if move in stranded:
                rows.append(_row("LEFT MOVED", move))
            elif move in done:
                rows.append(_row("rolled back", move))
            else:
                rows.append(_row("FAILED" if move == failed else "not moved", move))
        reason = f"could not rename {failed.src} ({_describe(error)})"
        if stranded:
            reason += "; the rollback of the locations marked LEFT MOVED failed too, so move them back yourself"
        return Transaction(rows, reason, notes)
    if state is not None and service is not None and scripts is not None:
        try:
            target = _repin_service(scripts, service, home_old, home_new)
        except ServiceError as repin_error:
            stranded = _roll_back(done)
            rows = [_row("LEFT MOVED" if move in stranded else "rolled back", move) for move in present]
            return Transaction(rows, f"could not rebind the service's state root ({repin_error})", notes)
        if target is not None:
            notes.append(f"service: state root binding now {target}")
    elif state is not None and uncontrolled:
        notes.append(f"service: if one is installed and pins its state root under {home_old}, set it to the same place under {home_new}")
    override = os.environ.get("EXOMEM_STATE_ROOT")
    if state is not None and override and Path(override).resolve(strict=False).is_relative_to(home_old):
        notes.append(f"EXOMEM_STATE_ROOT in this environment still names {override}; update it to the new path")
    return Transaction([_row("moved", move) for move in present], None, notes)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="evermatter move-state",
        description=f"Rename the machine-local state directory, the mode config file and the import journals from the "
        f"old `{machine_paths.LEGACY_NAME}` name to `{machine_paths.NAME}`. Stops the managed service first and starts "
        "it again afterwards. Readers follow whichever name exists, so a machine that never runs this keeps working.",
    )
    parser.add_argument("--undo", action="store_true", help="rename every location back to the old name")
    parser.add_argument("--dry-run", action="store_true", help="list what would move and change nothing")
    parser.add_argument(
        "--service-stopped",
        action="store_true",
        help="you stopped the Evermatter service yourself, or run none; needed where this command cannot stop it",
    )
    return parser


def _preflight(present: list[Move], frm: str, to: str) -> None:
    conflicts = [move for move in present if os.path.lexists(move.dst)]
    if conflicts:
        rows = "\n".join(f"  both exist  {move.label}: {move.found} and {move.dst}" for move in conflicts)
        raise Refusal(
            f"Both the `{frm}` and the `{to}` name exist for {len(conflicts)} location(s). Keep the one you need "
            f"under `{to}`, rename or remove the other yourself, and run it again.\n{rows}"
        )
    crossing = [move for move in present if _crosses_filesystems(move)]
    if crossing:
        rows = "\n".join(f"  crosses     {move.label}: {move.found} -> {move.dst}" for move in crossing)
        raise Refusal(
            "A rename would cross filesystems, which is not atomic and needs a copy. Put both names on one "
            f"filesystem and run it again.\n{rows}"
        )


def main(argv: list[str]) -> int:
    args = _parser().parse_args(argv)
    frm, to = (machine_paths.NAME, machine_paths.LEGACY_NAME) if args.undo else (machine_paths.LEGACY_NAME, machine_paths.NAME)
    try:
        return _main(args, frm, to)
    except Refusal as refusal:
        print(f"Nothing moved. {refusal}", file=sys.stderr)
        return 2
    except RuntimeError:  # `Path.home()` names no home
        print("Nothing moved. This account has no home directory. Set HOME and run it again.", file=sys.stderr)
        return 2


def _main(args: argparse.Namespace, frm: str, to: str) -> int:
    present = [move for move in plan(frm, to) if os.path.lexists(move.found)]
    if not present:
        print(f"Nothing to move: no location carries the `{frm}` name.")
        return 0
    _preflight(present, frm, to)
    if args.dry_run:
        print(f"Would move {len(present)} location(s) from the `{frm}` name to `{to}`. Nothing changed.")
        print("\n".join(_row("would move", move) for move in present))
        return 0

    service, scripts = _control(args)
    notes: list[str] = []
    stopped = service is not None and service.worker_pid > 0 and not args.service_stopped
    if stopped:
        assert service is not None and scripts is not None
        try:
            _stop_service(scripts, service)
        except ServiceError as error:
            raise Refusal(f"The service did not stop cleanly, so its state was left alone: {error}") from error
        notes.append(f"service: stopped (worker pid {service.worker_pid}) before the move")

    home_old = machine_paths.state_home(frm).resolve(strict=False)
    result = _transact(present, service, scripts, home_old, machine_paths.state_home(to), uncontrolled=scripts is None)
    notes += result.notes
    code = 0 if result.failure is None else 1
    if stopped:  # on every path: a rolled-back move leaves the old state for the service to start on
        try:
            notes.append(f"service: started again (worker pid {_start_service(scripts, service)})")  # type: ignore[arg-type]
        except ServiceError as error:
            code = 1
            notes.append(f"service: did NOT start again ({error}); start it yourself")

    moved = sum(1 for row in result.rows if row.startswith("  moved"))
    if result.failure is None:
        again = "" if args.undo else " Undo it with `evermatter move-state --undo`."
        print(f"Moved {moved} location(s) from the `{frm}` name to `{to}`.{again}")
    else:
        print(f"Not moved: {result.failure}.", file=sys.stderr)
    out = sys.stdout if result.failure is None else sys.stderr
    print("\n".join([*result.rows, *(f"  {note}" for note in notes)]), file=out)
    return code
