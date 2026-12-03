"""Private coordination between managed workers and a managed stop."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

LOCK_NAME = "stop-reservation.lock"
INTENT_NAME = "stop-intent.json"
WORKER_SOCKET_NAME = "worker.sock"
STANDBY_SOCKET_NAME = "worker-standby.sock"
PROTOCOL = 1
_RECORD_LIMIT = 16384
LockIdentity = tuple[int, int]


def sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def read_record(path: Path) -> dict[str, Any] | None:
    """Read an atomic, bounded record from the private managed runtime."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("deployment record must be a private regular file")
        raw = handle.read(_RECORD_LIMIT + 1)
    if len(raw) > _RECORD_LIMIT:
        raise ValueError("deployment record is too large")
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("invalid deployment record")
    return value


def write_record(path: Path, value: dict[str, Any]) -> None:
    _publish_bytes(path, (json.dumps(value, sort_keys=True) + "\n").encode("utf-8"))


def _publish_bytes(path: Path, data: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".release-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        Path(temporary).unlink(missing_ok=True)


def process_start(pid: int) -> int:
    if type(pid) is not int or pid < 1:
        raise ValueError("a managed process needs a positive PID")
    tail = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
    # Field 22 is the start time in clock ticks. The process name can itself contain a parenthesis.
    if len(tail) < 20:
        raise ValueError("could not read managed process start time")
    return int(tail[19])


@dataclass(frozen=True)
class WorkerIdentity:
    pid: int
    started: int
    lock: LockIdentity


class StopPhase(StrEnum):
    PREPARED = "prepared"
    DISPATCH_POSSIBLE = "dispatch-possible"


@dataclass(frozen=True)
class StopIntent:
    """The one durable dispatch authority for one worker or bound unit."""

    attempt: str
    phase: StopPhase
    boot: str
    control_group: str
    worker: WorkerIdentity
    unit: str | None
    binding: str | None
    grace: int | None = None

    def applies(self, worker: WorkerIdentity, boot: str, control_group: str) -> bool:
        if self.boot != boot or self.control_group != control_group:
            return False
        return self.unit is not None or self.worker == worker


def _lock_field(value: Any) -> LockIdentity:
    if (
        not isinstance(value, list)
        or len(value) != 2
        or any(type(part) is not int or part < 0 for part in value)
    ):
        raise ValueError("could not verify the stop lock identity")
    return value[0], value[1]


def read_intent(directory: Path) -> StopIntent | None:
    record = read_record(directory / INTENT_NAME)
    if record is None:
        return None
    if record.get("protocol") != PROTOCOL:
        raise ValueError("unknown managed stop reservation protocol")
    try:
        worker = record["worker"]
        attempt, boot, group = (record[key] for key in ("attempt", "boot", "control_group"))
        unit, binding = record.get("unit"), record.get("binding")
        grace = record.get("grace")
        if (
            not all(isinstance(part, str) and part for part in (attempt, boot, group))
            or not isinstance(worker, dict)
            or type(worker.get("pid")) is not int
            or worker["pid"] < 1
            or type(worker.get("started")) is not int
            or worker["started"] < 0
            or (unit is None) != (binding is None)
            or (unit is not None and not all(isinstance(part, str) and part for part in (unit, binding)))
            or (grace is not None and (type(grace) is not int or grace < 0))
            or (unit is None) != (grace is None)
        ):
            raise ValueError("invalid managed stop reservation")
        return StopIntent(
            attempt,
            StopPhase(record["phase"]),
            boot,
            group,
            WorkerIdentity(worker["pid"], worker["started"], _lock_field(worker["lock"])),
            unit,
            binding,
            grace,
        )
    except (KeyError, TypeError) as error:
        raise ValueError("invalid managed stop reservation") from error


def write_intent(directory: Path, intent: StopIntent) -> None:
    write_record(directory / INTENT_NAME, {"protocol": PROTOCOL, **asdict(intent)})


def clear_intent(directory: Path, attempt: str) -> None:
    current = read_intent(directory)
    if current is None or current.attempt != attempt:
        raise ValueError("could not verify the stop reservation to clear")
    (directory / INTENT_NAME).unlink()
    sync_directory(directory)


@dataclass
class StopReservation:
    directory: Path
    intent: StopIntent
    descriptor: int | None

    def arm_dispatch(self) -> None:
        intent = replace(self.intent, phase=StopPhase.DISPATCH_POSSIBLE)
        write_intent(self.directory, intent)
        self.intent = intent

    def clear(self) -> None:
        """Clear a prepared attempt or one whose dispatch and exit are resolved."""
        clear_intent(self.directory, self.intent.attempt)

    def close(self) -> None:
        descriptor, self.descriptor = self.descriptor, None
        if descriptor is not None:
            os.close(descriptor)


def _prepare_stop(
    directory: Path, worker: WorkerIdentity, *, unit: str | None = None,
    binding: str | None = None, grace: int | None = None,
) -> StopIntent:
    if read_intent(directory) is not None:
        raise ValueError("a managed stop reservation already needs recovery")
    if process_start(worker.pid) != worker.started:
        raise ValueError("the serving worker changed before stop reservation")
    group = control_group(worker.pid)
    if process_start(worker.pid) != worker.started:
        raise ValueError("the serving worker changed before stop reservation")
    intent = StopIntent(uuid.uuid4().hex, StopPhase.PREPARED, boot_identity(), group, worker, unit, binding, grace)
    write_intent(directory, intent)
    return intent


def reserve_stop(directory: Path, worker: WorkerIdentity) -> StopReservation | None:
    """Prepare a stop under the exclusive lock, or leave serving work alone."""
    descriptor = try_lock(directory, worker.lock, exclusive=True)
    if descriptor is None:
        return None
    try:
        intent = _prepare_stop(directory, worker)
        return StopReservation(directory, intent, descriptor)
    except BaseException:
        os.close(descriptor)
        raise


def resume_stop(directory: Path, intent: StopIntent) -> StopReservation | None:
    descriptor = try_lock(directory, intent.worker.lock, exclusive=True)
    if descriptor is None:
        return None
    try:
        if read_intent(directory) != intent:
            raise ValueError("the managed stop reservation changed before recovery")
        return StopReservation(directory, intent, descriptor)
    except BaseException:
        os.close(descriptor)
        raise


@dataclass(frozen=True)
class WorkPermit:
    descriptor: int | None = None

    def close(self) -> None:
        if self.descriptor is not None:
            os.close(self.descriptor)

    def start_thread(self, target: Callable[[], None], *, name: str) -> threading.Thread:
        def run() -> None:
            try:
                target()
            finally:
                self.close()

        try:
            thread = threading.Thread(target=run, name=name, daemon=True)
            thread.start()
        except BaseException:
            self.close()
            raise
        return thread


@dataclass(frozen=True)
class WorkerReservation:
    directory: Path
    identity: WorkerIdentity
    boot: str
    control_group: str

    def claim(self) -> WorkPermit | None:
        descriptor = try_lock(self.directory, self.identity.lock, exclusive=False)
        if descriptor is None:
            return None
        try:
            intent = read_intent(self.directory)
            if intent is None or intent.phase is StopPhase.PREPARED:
                # With a shared lock, the old holder of a prepared intent cannot have dispatched a stop.
                return WorkPermit(descriptor)
            if not intent.applies(self.identity, self.boot, self.control_group):
                return WorkPermit(descriptor)
        except BaseException:
            os.close(descriptor)
            raise
        os.close(descriptor)
        return None


_worker_reservation: WorkerReservation | None = None
_unmanaged = WorkPermit()


def boot_identity() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()


def control_group(pid: int) -> str:
    for line in Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").splitlines():
        if line.startswith("0::/"):
            return line.removeprefix("0::")
    raise ValueError("could not read the managed control group")


def configure_worker(socket: Path) -> None:
    global _worker_reservation
    identity = register_worker(socket)
    _worker_reservation = WorkerReservation(socket.parent, identity, boot_identity(), control_group(identity.pid))


def worker_directory() -> Path | None:
    return None if _worker_reservation is None else _worker_reservation.directory


def claim_work() -> WorkPermit | None:
    reservation = _worker_reservation
    if reservation is None:
        return _unmanaged

    from . import service_standby

    if service_standby.in_standby():
        return _unmanaged
    return reservation.claim()


def start_work_thread(
    target: Callable[[], None], *, name: str,
) -> threading.Thread | None:
    """Keep the shared reservation until the work leaves its producer."""
    permit = claim_work()
    return None if permit is None else permit.start_thread(target, name=name)


def _worker_record(socket: Path) -> Path:
    return socket.with_name(f"{socket.name}.stop.json")


def register_worker(socket: Path) -> WorkerIdentity:
    pid = os.getpid()
    identity = WorkerIdentity(pid, process_start(pid), prepare_lock(socket.parent))
    write_record(_worker_record(socket), {
        "protocol": PROTOCOL,
        "pid": identity.pid,
        "started": identity.started,
        "lock": identity.lock,
    })
    return identity


def serving_worker(directory: Path, pid: int) -> WorkerIdentity | None:
    """Read the reservation capability for the serving PID reported by the supervisor."""
    started = process_start(pid)
    for socket in (WORKER_SOCKET_NAME, STANDBY_SOCKET_NAME):
        record = read_record(_worker_record(directory / socket))
        if record is None or record.get("pid") != pid or record.get("started") != started:
            continue
        if record.get("protocol") != PROTOCOL:
            raise ValueError("could not verify the serving worker's stop reservation")
        lock = _lock_field(record.get("lock"))
        if process_start(pid) != started:
            raise ValueError("the serving worker changed during stop verification")
        return WorkerIdentity(pid, started, lock)
    return None


def lock_identity(descriptor: int) -> LockIdentity:
    info = os.fstat(descriptor)
    return info.st_dev, info.st_ino


def _open_lock(directory: Path, *, create: bool) -> int:
    flags = os.O_RDWR | os.O_NOFOLLOW
    if create:
        flags |= os.O_CREAT
    descriptor = os.open(directory / LOCK_NAME, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_nlink != 1
        ):
            raise ValueError("the managed stop lock must be an owner-only regular file with one link")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def prepare_lock(directory: Path) -> LockIdentity:
    """Create the stable lock file without taking a reservation."""
    descriptor = _open_lock(directory, create=True)
    try:
        return lock_identity(descriptor)
    finally:
        os.close(descriptor)


def try_lock(directory: Path, identity: LockIdentity, *, exclusive: bool) -> int | None:
    """Return the held descriptor, or None when work and a stop contend.

    The caller closes the descriptor after work publishes or the stop settles.
    Each acquisition opens a separate file description, including within one process.
    """
    import fcntl

    descriptor = _open_lock(directory, create=False)
    try:
        if lock_identity(descriptor) != identity:
            raise ValueError("the managed stop lock identity changed")
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _verify_unit_lock(directory: Path, descriptor: int, worker: WorkerIdentity) -> None:
    import fcntl

    lock = _open_lock(directory, create=False)
    try:
        if lock_identity(lock) != worker.lock or lock_identity(descriptor) != worker.lock:
            raise ValueError("the managed stop lock identity changed")
    finally:
        os.close(lock)
    # The launcher keeps this same open description through the systemd job.
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unit_intent(directory: Path, descriptor: int, unit: str, binding: str, attempt: str) -> StopIntent:
    intent = read_intent(directory)
    if intent is None or (intent.unit, intent.binding, intent.attempt) != (unit, binding, attempt):
        raise ValueError("the recorded stop belongs to a different unit or binding")
    _verify_unit_lock(directory, descriptor, intent.worker)
    return intent


def _pidfd_functions():
    import signal

    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        return os.pidfd_open, signal.pidfd_send_signal

    import ctypes
    import errno

    # Some portable Python builds omit wrappers even on a host with glibc's pidfd API.
    library = ctypes.CDLL(None, use_errno=True)
    try:
        open_fd = library.pidfd_open
        send_signal = library.pidfd_send_signal
    except AttributeError as error:
        raise OSError(errno.ENOSYS, "the process-descriptor API is unavailable") from error
    open_fd.argtypes = [ctypes.c_int, ctypes.c_uint]
    open_fd.restype = ctypes.c_int
    send_signal.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
    send_signal.restype = ctypes.c_int

    def checked(function, *arguments):
        value = function(*arguments)
        if value < 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        return value

    return (
        lambda pid: checked(open_fd, pid, 0),
        lambda descriptor, sig: checked(send_signal, descriptor, sig, None, 0),
    )


def grace_for_unit_stop(directory: Path, unit: str, main_pid: int) -> None:
    """Give the main process its grace inside systemd's already accepted stop job."""
    import select
    import signal

    intent = read_intent(directory)
    if (
        intent is None or intent.unit != unit or intent.phase is not StopPhase.DISPATCH_POSSIBLE
        or intent.grace is None
        or intent.boot != boot_identity() or intent.control_group != control_group(os.getpid())
    ):
        return
    open_fd, send_signal = _pidfd_functions()
    try:
        started = process_start(main_pid)
        descriptor = open_fd(main_pid)
    except (FileNotFoundError, ProcessLookupError):
        return
    try:
        if control_group(main_pid) != intent.control_group or process_start(main_pid) != started:
            return
        send_signal(descriptor, signal.SIGTERM)
        select.select([descriptor], [], [], intent.grace)
    except (FileNotFoundError, ProcessLookupError):
        pass
    finally:
        os.close(descriptor)


def _busctl(*arguments: str) -> Any:
    command = ["busctl", "--user", "--json=short", *arguments]
    answer = subprocess.run(command, capture_output=True, check=True, timeout=5)
    result = json.loads(answer.stdout)
    if not isinstance(result, dict) or "data" not in result:
        raise ValueError("could not read the loaded managed unit")
    return result["data"]


_SYSTEMD = "org.freedesktop.systemd1"


def _systemd_unit(unit: str) -> str:
    [unit_path] = _busctl("call", _SYSTEMD, "/org/freedesktop/systemd1", f"{_SYSTEMD}.Manager", "LoadUnit", "s", unit)
    return unit_path


def _unit_property(unit_path: str, interface: str, property_name: str) -> Any:
    return _busctl("get-property", _SYSTEMD, unit_path, f"{_SYSTEMD}.{interface}", property_name)


def _unit_name(unit: str) -> str:
    return unit if unit.endswith(".service") else f"{unit}.service"


def _stop_bus_command() -> list[str]:
    executable = shutil.which("dbus-send")
    if executable is None:
        raise ValueError("dbus-send is required for a protected stop")
    bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if not bus:
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if not runtime:
            raise ValueError("the user bus address is unavailable")
        bus = f"unix:path={runtime}/bus"
    return [executable, f"--bus={bus}"]


def _request_unit_stop(unit: str) -> bool:
    """Return False only when systemd explicitly rejected the transaction."""
    result = subprocess.run(
        [
            *_stop_bus_command(), "--print-reply=literal", "--reply-timeout=5000",
            f"--dest={_SYSTEMD}", "/org/freedesktop/systemd1", f"{_SYSTEMD}.Manager.StopUnit",
            f"string:{_unit_name(unit)}", "string:fail",
        ],
        capture_output=True, text=True, timeout=6,
    )
    if result.returncode:
        # This named systemd error is emitted before the transaction queues any job.
        error_name = result.stderr.partition(":")[0]
        if error_name == f"Error {_SYSTEMD}.TransactionIsDestructive":
            return False
    if result.returncode or not result.stdout.strip().startswith("/org/freedesktop/systemd1/job/"):
        raise ValueError("systemd did not confirm the protected stop job")
    return True


def _unit_stop_state(unit_path: str) -> tuple[bool, bool]:
    job, _ = _unit_property(unit_path, "Unit", "Job")
    state = _unit_property(unit_path, "Unit", "ActiveState")
    return bool(job), state in {"inactive", "failed"}


def dispatch_unit_stop(intent: StopIntent, *, resume: bool) -> bool:
    """Submit one protected stop and wait for systemd to settle it."""
    if intent.unit is None or intent.phase != StopPhase.DISPATCH_POSSIBLE or intent.boot != boot_identity():
        raise ValueError("the stop is not armed for this boot and unit")
    unit = _unit_name(intent.unit)
    unit_path = _systemd_unit(unit)
    stop_timeout = _unit_property(unit_path, "Service", "TimeoutStopUSec")
    grace = intent.grace or 0
    # The manager applies TimeoutStopSec to the ExecStop helper and process exit separately.
    deadline = time.monotonic() + min(2 * stop_timeout / 1_000_000 + grace + 10, 300 + grace)
    queued = False
    if resume:
        queued, stopped = _unit_stop_state(unit_path)
        if stopped and not queued:
            return True
    if not queued and not _request_unit_stop(unit):
        return False
    while time.monotonic() < deadline:
        queued, stopped = _unit_stop_state(_systemd_unit(unit))
        if not queued:
            if stopped:
                return True
            raise ValueError("systemd settled the protected stop without stopping the unit")
        time.sleep(0.25)
    raise ValueError("systemd has not settled the protected stop within the wait budget")


def verify_unit_runtime(directory: Path, unit: str, unit_file: Path, python: Path) -> None:
    unit_path = _systemd_unit(_unit_name(unit))
    fragment = _unit_property(unit_path, "Unit", "FragmentPath")
    commands = _unit_property(unit_path, "Service", "ExecStart")
    if Path(fragment).resolve() != unit_file.resolve() or len(commands) != 1:
        raise ValueError("the loaded unit does not match the managed definition")
    executable, arguments = commands[0][:2]
    if executable != str(python) or arguments[1:4] != ["-m", "exomem.service_manager", "serve"]:
        raise ValueError("the loaded unit does not use the installed launcher")
    if arguments.count("--runtime-dir") != 1:
        raise ValueError("the loaded unit has no unique managed runtime")
    index = arguments.index("--runtime-dir") + 1
    if index == len(arguments):
        raise ValueError("the loaded unit has an empty managed runtime")
    runtime = Path(arguments[index])
    if not runtime.is_absolute() or runtime.resolve() != directory.resolve():
        raise ValueError("the loaded unit uses a different managed runtime")


def _helper_arguments(directory: Path, unit: str, python: Path) -> list[str]:
    return [str(python), "-I", str(directory / "stop-reservation-helper.py"), "grace", str(directory), unit]


def verify_unit_stop(directory: Path, unit: str, unit_file: Path, python: Path, *, prior_boot: bool = False) -> None:
    """Recheck the recorded launcher's loaded binding before sending or resuming a stop."""
    intent = read_intent(directory)
    if intent is None or intent.unit != unit or (intent.boot != boot_identity()) != prior_boot:
        raise ValueError("the recorded stop belongs to a different unit or boot")
    verify_unit_runtime(directory, unit, unit_file, python)
    unit_path = _systemd_unit(_unit_name(unit))
    helper = _unit_property(unit_path, "Service", "ExecStop")
    if len(helper) != 1 or helper[0][:2] != [str(python), _helper_arguments(directory, unit, python)]:
        raise ValueError("the loaded unit no longer uses the managed stop helper")
    group = _unit_property(unit_path, "Service", "ControlGroup")
    if group == intent.control_group and not prior_boot:
        return
    queued, stopped = _unit_stop_state(unit_path)
    main_pid = _unit_property(unit_path, "Service", "MainPID")
    if group not in ("", intent.control_group) or queued or not stopped or main_pid != 0:
        raise ValueError("the recorded stop belongs to a different unit control group")


def verify_unit_replacement(directory: Path, unit: str, unit_file: Path, python: Path, worker_pid: int) -> None:
    """Verify the current unit and worker independently of any obsolete stop intent."""
    verify_unit_runtime(directory, unit, unit_file, python)
    unit_path = _systemd_unit(_unit_name(unit))
    queued, stopped = _unit_stop_state(unit_path)
    group = _unit_property(unit_path, "Service", "ControlGroup")
    if (
        queued or stopped or _unit_property(unit_path, "Service", "MainPID") <= 0 or not group
        or worker_pid <= 0 or serving_worker(directory, worker_pid) is None
        or control_group(worker_pid) != group
    ):
        raise ValueError("the loaded unit does not have the recorded replacement worker")


def cgroup_members(directory: Path) -> set[int]:
    """Return every PID in a cgroup, or fail when the tree cannot be read."""
    members: set[int] = set()
    pending = [directory]
    while pending:
        group = pending.pop()
        try:
            with os.scandir(group) as entries:
                pending.extend(Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False))
            members.update(int(pid) for pid in (group / "cgroup.procs").read_text().split())
        except FileNotFoundError:
            # A missing process file proves nothing unless the cgroup also went away.
            try:
                group.stat()
            except FileNotFoundError:
                continue
            raise
    return members


def _systemd_literal(argument: str) -> str:
    # The Exec prefix disables environment substitution. Percent specifiers still expand after unquoting.
    rendered = argument.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    if "\n" in rendered or "\r" in rendered:
        raise ValueError("a managed unit command cannot contain a line break")
    return f'"{rendered}"'


def preflight_grace_helper() -> None:
    """Check host support before the installer writes a managed unit."""
    _stop_bus_command()
    for command in ("busctl", "systemctl"):
        if shutil.which(command) is None:
            raise ValueError(f"{command} is required for a protected stop")
    open_fd, _ = _pidfd_functions()
    os.close(open_fd(os.getpid()))


def install_grace_helper(directory: Path, unit: str, unit_file: Path, python: Path) -> None:
    """Install the one managed drop-in and verify it through the loaded unit."""
    helper = directory / "stop-reservation-helper.py"
    dropin = unit_file.with_name(f"{unit_file.name}.d") / "40-evermatter-stop-reservation.conf"
    arguments = _helper_arguments(directory, unit, python)
    unit_name = _unit_name(unit)
    if any(not path.is_absolute() for path in (directory, unit_file, python)) or unit_file.name != unit_name:
        raise ValueError("the selected unit does not match the managed definition")
    preflight_grace_helper()

    unit_path = _systemd_unit(unit_name)
    fragment = _unit_property(unit_path, "Unit", "FragmentPath")
    if Path(fragment).resolve() != unit_file.resolve():
        raise ValueError("the loaded unit does not match the managed definition")
    main_pid = _unit_property(unit_path, "Service", "MainPID")
    group = _unit_property(unit_path, "Service", "ControlGroup")
    existing = _unit_property(unit_path, "Service", "ExecStop")
    if existing and (len(existing) != 1 or existing[0][:2] != [str(python), arguments]):
        raise ValueError("the unit already defines a different ExecStop command")

    source = Path(__file__).read_bytes()
    quoted = " ".join(map(_systemd_literal, arguments))
    config = f"[Service]\nExecStop=:{quoted}\n".encode()
    if helper.is_symlink() or dropin.is_symlink() or dropin.parent.is_symlink():
        raise ValueError("the managed stop helper and drop-in must use local files")
    old_helper = helper.read_bytes() if helper.exists() else None
    old_dropin = dropin.read_bytes() if dropin.exists() else None
    if old_dropin is not None and old_dropin != config:
        raise ValueError("the existing managed stop drop-in differs from the supported definition")
    if old_helper == source and old_dropin == config and existing:
        return

    reload = ["systemctl", "--user", "daemon-reload"]
    created_dropin = not dropin.parent.exists()
    dropin.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        _publish_bytes(helper, source)
        _publish_bytes(dropin, config)
        subprocess.run(reload, check=True, timeout=10)
        loaded = _unit_property(unit_path, "Service", "ExecStop")
        if (
            len(loaded) != 1 or loaded[0][:2] != [str(python), arguments]
            or _unit_property(unit_path, "Service", "MainPID") != main_pid
            or _unit_property(unit_path, "Service", "ControlGroup") != group
        ):
            raise ValueError("the loaded stop helper or service binding could not be verified")
    except Exception:
        for path, old in ((helper, old_helper), (dropin, old_dropin)):
            if old is None:
                path.unlink(missing_ok=True)
                sync_directory(path.parent)
            else:
                _publish_bytes(path, old)
        if created_dropin:
            dropin.parent.rmdir()
            sync_directory(dropin.parent.parent)
        subprocess.run(reload, check=True, timeout=10)
        raise


def main(argv: list[str]) -> int:
    import argparse
    import hashlib
    import importlib.util
    import sys

    parser = argparse.ArgumentParser(description="Coordinate the stop of a managed systemd unit.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("capability")
    commands.add_parser("preflight-helper")
    commands.add_parser("assert-cgroup-empty").add_argument("directory", type=Path)
    binding_digest = commands.add_parser("binding-digest")
    binding_digest.add_argument("path", type=Path)
    binding_digest.add_argument("state_root", type=Path)
    binding_digest.add_argument("vault", type=Path)
    binding_digest.add_argument("port", type=int)
    for name in ("install-helper", "verify-unit-runtime", "verify-unit-stop", "verify-unit-replacement"):
        bridge = commands.add_parser(name)
        bridge.add_argument("directory", type=Path)
        bridge.add_argument("unit")
        bridge.add_argument("unit_file", type=Path)
        bridge.add_argument("python", type=Path)
        if name == "verify-unit-stop":
            bridge.add_argument("--prior-boot", action="store_true")
        if name == "verify-unit-replacement":
            bridge.add_argument("worker_pid", type=int)
    for name in ("status", "prepare-unit", "arm-unit", "dispatch-unit", "clear-unit", "grace"):
        command = commands.add_parser(name)
        command.add_argument("directory", type=Path)
        if name != "status":
            command.add_argument("unit")
        if name in ("prepare-unit", "arm-unit", "dispatch-unit", "clear-unit"):  # nosemgrep: ep-word-membership -- closed CLI commands that verify the held unit lock
            command.add_argument("binding")
            command.add_argument("descriptor", type=int)
        if name == "prepare-unit":
            command.add_argument("worker_pid", type=int)
            command.add_argument("control_group")
            command.add_argument("grace", type=int)
        if name in ("arm-unit", "dispatch-unit", "clear-unit"):  # nosemgrep: ep-word-membership -- closed CLI commands that use an existing stop attempt
            command.add_argument("attempt")
        if name == "dispatch-unit":
            command.add_argument("--resume", action="store_true")
        if name == "grace":
            command.add_argument("main_pid", type=int, nargs="?")
    args = parser.parse_args(argv)
    try:
        if args.command == "preflight-helper":
            preflight_grace_helper()
            return 0
        if args.command == "assert-cgroup-empty":
            try:
                members = cgroup_members(args.directory)
            except (OSError, ValueError) as error:
                raise ValueError(f"could not verify that the service cgroup is empty: {error}") from error
            if members:
                raise ValueError("the service cgroup still has processes. Maintenance refused.")
            return 0
        if args.command == "capability":
            spec = importlib.util.find_spec("exomem.managed_stop")
            if spec is None:
                print("legacy")
            else:
                from exomem.managed_stop import PROTOCOL as installed_protocol

                print("supported" if installed_protocol == PROTOCOL else "unsupported")
            return 0
        if args.command == "status":
            intent = read_intent(args.directory)
            print(json.dumps(None if intent is None else asdict(intent)))
            return 0
        if args.command == "binding-digest":
            binding = [str(path.resolve()) for path in (args.path, args.state_root, args.vault)]
            print(hashlib.sha256(json.dumps([*binding, args.port]).encode()).hexdigest())
            return 0
        if args.command == "verify-unit-runtime":
            verify_unit_runtime(args.directory, args.unit, args.unit_file, args.python)
            return 0
        if args.command == "verify-unit-stop":
            verify_unit_stop(args.directory, args.unit, args.unit_file, args.python, prior_boot=args.prior_boot)
            return 0
        if args.command == "verify-unit-replacement":
            verify_unit_replacement(args.directory, args.unit, args.unit_file, args.python, args.worker_pid)
            return 0
        if args.command == "install-helper":
            install_grace_helper(args.directory, args.unit, args.unit_file, args.python)
            return 0
        if args.command == "grace":
            main_pid = args.main_pid or int(os.environ.get("MAINPID", "0"))
            if main_pid:
                grace_for_unit_stop(args.directory, args.unit, main_pid)
            return 0
        if args.command == "prepare-unit":
            worker = serving_worker(args.directory, args.worker_pid)
            if worker is None or args.grace < 0 or control_group(worker.pid) != args.control_group:
                raise ValueError("could not verify stop reservation for the serving unit")
            _verify_unit_lock(args.directory, args.descriptor, worker)
            intent = _prepare_stop(
                args.directory, worker, unit=args.unit, binding=args.binding, grace=args.grace,
            )
            print(intent.attempt)
            return 0
        intent = _unit_intent(args.directory, args.descriptor, args.unit, args.binding, args.attempt)
        if args.command == "arm-unit":
            if intent.boot != boot_identity():
                raise ValueError("a prior boot's stop cannot dispatch")
            next_intent = replace(intent, phase=StopPhase.DISPATCH_POSSIBLE)
            if next_intent != intent:
                write_intent(args.directory, next_intent)
        elif args.command == "dispatch-unit":
            if dispatch_unit_stop(intent, resume=args.resume):
                return 0
            if not args.resume:
                # The manager confirmed that this first dispatch queued nothing.
                write_intent(args.directory, replace(intent, phase=StopPhase.PREPARED))
            return 3
        elif args.command == "clear-unit":
            clear_intent(args.directory, intent.attempt)
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as error:
        print(f"managed stop: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
