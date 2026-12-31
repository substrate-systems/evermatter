"""Private coordination between managed workers and a managed stop."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from enum import StrEnum
from io import StringIO
from pathlib import Path
from typing import Any

LOCK_NAME = "stop-reservation.lock"
INTENT_NAME = "stop-intent.json"
STOP_WANTED_NAME = "stop-wanted.json"
STOP_HOLDERS_NAME = "stop-holders.json"
#: How long a stop waits for background work to reach the end of the units it is running. Work that can end early is told
#: that the stop waits (`WorkPermit.stop`), so the bound is for a unit that cannot.
STOP_DRAIN_SECONDS = 60.0
# A stop that dies mid-wait leaves its marker. Its process identity frees the work at once; the expiry is the backstop.
_STOP_WANTED_SLACK_SECONDS = 30.0
STOP_DRAIN_POLL_SECONDS = 0.05
#: How often a worker with open permits looks for a waiting stop: one failed open of a small file, however many permits.
STOP_WATCH_SECONDS = 0.1
#: What a repeated wait keeps of a bound that earlier waits used up: the worker needs a moment to end or name its work.
STOP_ANSWER_SECONDS = 1.0
WORKER_SOCKET_NAME = "worker.sock"
STANDBY_SOCKET_NAME = "worker-standby.sock"
EXPECTED_PLACEMENT_ENV = "EVERMATTER_MANAGED_EXPECTED_PLACEMENT"
PROTOCOL = 1
_RECORD_LIMIT = 16384
_ENVIRONMENT_FILE_LIMIT = 1024 * 1024
_STOP_HELPER_LIMIT = 1024 * 1024
_STOP_DROPIN_LIMIT = 64 * 1024
_SUPERVISOR_PROC_LIMIT = 2 * 1024 * 1024
_BUSCTL_TIMEOUT_SECONDS = 5
# The stop helper looks up the unit, PID and control group. Reserve one more second for local setup.
_STOP_HELPER_SETUP_SECONDS = 3 * _BUSCTL_TIMEOUT_SECONDS + 1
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
    repair_key: str | None = field(default=None, compare=False)
    placement: str | None = field(default=None, compare=False)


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
    requests_drained: bool = False
    helper_sha256: str | None = None
    exact_worker: bool = False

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


def _worker_identity(record: dict[str, Any], pid: int, started: int) -> WorkerIdentity:
    repair_key, placement = record.get("repair_key"), record.get("placement")
    for digest in (None if repair_key == "" else repair_key, placement):
        if digest is not None and not _sha256_field(digest):
            raise ValueError("invalid managed worker placement")
    return WorkerIdentity(pid, started, _lock_field(record.get("lock")), repair_key, placement)


def _sha256_field(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)


def _lexical_repair_key(vault_root: Path) -> str:
    return hashlib.sha256(os.fsencode(vault_root.resolve())).hexdigest()


def worker_placement(vault: Path, state_root: Path) -> str:
    return hashlib.sha256(json.dumps([str(vault.resolve()), str(state_root.resolve())]).encode()).hexdigest()


def _lexical_record(directory: Path, key: str) -> Path:
    return directory / f"lexical-stop-repair-{key}.json"


def lexical_repair_record(directory: Path, vault_root: Path) -> Path:
    return _lexical_record(directory, _lexical_repair_key(vault_root))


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
        requests_drained = record.get("requests_drained", False)
        helper_sha256 = record.get("helper_sha256")
        exact_worker = record.get("exact_worker", False)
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
            or type(requests_drained) is not bool
            or (helper_sha256 is not None and (unit is None or not _sha256_field(helper_sha256)))
            or type(exact_worker) is not bool or (exact_worker and unit is None)
        ):
            raise ValueError("invalid managed stop reservation")
        return StopIntent(
            attempt,
            StopPhase(record["phase"]),
            boot,
            group,
            _worker_identity(worker, worker["pid"], worker["started"]),
            unit,
            binding,
            grace,
            requests_drained,
            helper_sha256,
            exact_worker,
        )
    except (KeyError, TypeError) as error:
        raise ValueError("invalid managed stop reservation") from error


def write_intent(directory: Path, intent: StopIntent) -> None:
    write_record(directory / INTENT_NAME, {"protocol": PROTOCOL, **asdict(intent)})


def clear_intent(directory: Path, attempt: str) -> None:
    current = read_intent(directory)
    if current is None or current.attempt != attempt:
        raise ValueError("could not verify the stop reservation to clear")
    if current.phase == StopPhase.PREPARED and current.boot == boot_identity():
        worker = current.worker
        # A rejected or undispatched stop leaves this worker to process its in-memory claims.
        if worker.repair_key and _still_serving(current):
            _settle_repair_record(_lexical_record(directory, worker.repair_key), current.attempt, None)
    (directory / INTENT_NAME).unlink()
    sync_directory(directory)


@dataclass
class StopReservation:
    directory: Path
    intent: StopIntent
    descriptor: int | None

    def arm_dispatch(self) -> None:
        # This path is called after the managed ingress has drained and detached its streams.
        self.intent = _arm_stop(self.directory, self.intent, requests_drained=True)

    def clear(self) -> None:
        """Clear a prepared attempt or one whose dispatch and exit are resolved."""
        clear_intent(self.directory, self.intent.attempt)

    def close(self) -> None:
        descriptor, self.descriptor = self.descriptor, None
        if descriptor is not None:
            os.close(descriptor)


def _prepare_stop(
    directory: Path, worker: WorkerIdentity, *, unit: str | None = None,
    binding: str | None = None, grace: int | None = None, exact_worker: bool = False,
) -> StopIntent:
    if read_intent(directory) is not None:
        raise ValueError("a managed stop reservation already needs recovery")
    if process_start(worker.pid) != worker.started:
        raise ValueError("the serving worker changed before stop reservation")
    group = control_group(worker.pid)
    if process_start(worker.pid) != worker.started:
        raise ValueError("the serving worker changed before stop reservation")
    helper_sha256 = None
    if unit is not None:
        helper_sha256 = hashlib.sha256(_read_stop_helper_source()).hexdigest()
        if _installed_helper_digest(directory) != helper_sha256:
            raise ValueError("the installed stop helper differs from the verified launcher helper")
    intent = StopIntent(
        uuid.uuid4().hex, StopPhase.PREPARED, boot_identity(), group, worker, unit, binding, grace,
        helper_sha256=helper_sha256, exact_worker=exact_worker,
    )
    write_intent(directory, intent)
    return intent


def _arm_stop(directory: Path, intent: StopIntent, *, requests_drained: bool = False) -> StopIntent:
    if intent.phase == StopPhase.DISPATCH_POSSIBLE:
        return intent
    worker = intent.worker
    if not _still_serving(intent):
        raise ValueError("the serving worker changed before stop dispatch")
    key = worker.repair_key
    if key is None:
        raise ValueError("the serving worker does not prove its repair mode")
    if key:
        record = _lexical_record(directory, key)
        previous = read_record(record)
        if previous is None or previous.get("stop_attempt") != intent.attempt:
            write_record(record, {
                "lag_only": False,
                "owner": None,
                "stop_attempt": intent.attempt,
                "previous_lag_only": None if previous is None else previous.get("lag_only") is True,
            })
    if process_start(worker.pid) != worker.started:
        raise ValueError("the serving worker changed before stop dispatch")
    armed = replace(intent, phase=StopPhase.DISPATCH_POSSIBLE, requests_drained=requests_drained)
    write_intent(directory, armed)
    return armed


def _still_serving(intent: StopIntent) -> bool:
    worker = intent.worker
    try:
        return (control_group(worker.pid) == intent.control_group and process_start(worker.pid) == worker.started)
    except (OSError, ValueError):
        return False


def _worker_generation_exited(worker: WorkerIdentity) -> bool:
    try:
        return process_start(worker.pid) != worker.started
    except (FileNotFoundError, ProcessLookupError):
        return True


def exact_cleanup_armed(intent: StopIntent | None) -> bool:
    """Whether this boot may still submit the recorded exact cleanup."""
    return (
        intent is not None and intent.exact_worker and intent.phase is StopPhase.DISPATCH_POSSIBLE
        and intent.boot == boot_identity()
    )


def stopping_unit_intent(directory: Path, worker_pid: int) -> StopIntent | None:
    """A stop replay only applies to the bound unit, boot and serving process."""
    intent = read_intent(directory)
    if (
        intent is None or intent.unit is None or intent.phase != StopPhase.DISPATCH_POSSIBLE
        or intent.boot != boot_identity() or intent.control_group != control_group(os.getpid())
        or worker_pid <= 0 or control_group(worker_pid) != intent.control_group
        or serving_worker(directory, worker_pid) is None
    ):
        return None
    return intent


def confirm_unit_requests_drained(directory: Path, worker_pid: int) -> None:
    """The serving supervisor has closed and joined its ingress before stopping its worker."""
    intent = stopping_unit_intent(directory, worker_pid)
    if intent is None or serving_worker(directory, worker_pid) != intent.worker:
        return
    # The unit stop coordinator can only clear after this supervisor has exited.
    write_intent(directory, replace(intent, requests_drained=True))


def _exclusive(directory: Path, lock: LockIdentity, descriptor: int | None) -> int | None:
    """Take the exclusive lock, or adopt one that a stop drain already holds on the same lock file."""
    if descriptor is None:
        return try_lock(directory, lock, exclusive=True)
    if lock_identity(descriptor) != lock:
        os.close(descriptor)
        raise ValueError("the managed stop lock identity changed")
    return descriptor


def reserve_stop(directory: Path, worker: WorkerIdentity, *, descriptor: int | None = None) -> StopReservation | None:
    """Prepare a stop under the exclusive lock, or leave serving work alone.

    A `descriptor` from `StopDrain` is the exclusive lock already held; the reservation takes it over.
    """
    descriptor = _exclusive(directory, worker.lock, descriptor)
    if descriptor is None:
        return None
    try:
        intent = _prepare_stop(directory, worker)
        return StopReservation(directory, intent, descriptor)
    except BaseException:
        os.close(descriptor)
        raise


def resume_stop(directory: Path, intent: StopIntent, *, descriptor: int | None = None) -> StopReservation | None:
    descriptor = _exclusive(directory, intent.worker.lock, descriptor)
    if descriptor is None:
        return None
    try:
        if read_intent(directory) != intent:
            raise ValueError("the managed stop reservation changed before recovery")
        return StopReservation(directory, intent, descriptor)
    except BaseException:
        os.close(descriptor)
        raise


def _boot_clock() -> float:
    # Comparable across processes within one boot, and it keeps counting through a suspend.
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class BackgroundWorkBusy(BlockingIOError):
    """A stop waited its whole bound and background work still held the lock."""

    def __init__(self, holders: tuple[str, ...] = ()) -> None:
        self.holders = holders
        # Seconds the stop waited for background work, when its caller measured them.
        self.waited_s: float | None = None
        named = f" ({', '.join(holders)})" if holders else ""
        super().__init__(f"the serving worker has background work in progress{named}")


@dataclass
class StopDrain:
    """Hold new background work back while a stop waits for the running units to end.

    A shared-lock holder never blocks a new shared claim, so a stop that only retries its exclusive
    lock can wait forever on a busy vault. The marker makes `WorkerReservation.claim` refuse new work
    for this worker, so the lock comes free once the permits already granted close. The worker answers
    it: it tells the work that holds a permit, and names that work for `holders` (`_watch_for_stops`).
    """

    directory: Path
    worker: WorkerIdentity
    seconds: float = STOP_DRAIN_SECONDS
    #: A lock descriptor the caller opened (the shell's inherited one); None opens a new one.
    unit_descriptor: int | None = None
    token: str = field(default_factory=lambda: uuid.uuid4().hex)
    ends: float = field(default=0.0, init=False)
    posted: bool = field(default=False, init=False)

    def begin(self) -> None:
        self.ends = _boot_clock() + self.seconds
        stopper = os.getpid()
        write_record(self.directory / STOP_WANTED_NAME, {
            "protocol": PROTOCOL,
            "token": self.token,
            "boot": boot_identity(),
            "worker": [self.worker.pid, self.worker.started],
            "stopper": [stopper, process_start(stopper)],
            "expires": self.ends + _STOP_WANTED_SLACK_SECONDS,
        })
        self.posted = True

    def poll(self) -> int | None:
        """The held exclusive lock, or None to poll again; raises `BackgroundWorkBusy` once the bound passes."""
        if self.unit_descriptor is None:
            descriptor = try_lock(self.directory, self.worker.lock, exclusive=True)
        else:
            try:
                _verify_unit_lock(self.directory, self.unit_descriptor, self.worker)
                descriptor = self.unit_descriptor
            except BlockingIOError:
                descriptor = None
        if descriptor is not None:
            return descriptor
        if _boot_clock() >= self.ends:
            raise BackgroundWorkBusy(self.holders())
        return None

    def holders(self) -> tuple[str, ...]:
        try:
            record = read_record(self.directory / STOP_HOLDERS_NAME)
        except (OSError, ValueError):
            return ()
        names = None if record is None or record.get("token") != self.token else record.get("holders")
        if not isinstance(names, list):
            return ()
        return tuple(name for name in names if isinstance(name, str) and name)

    def wait(self) -> int:
        """Block until the exclusive lock is held. The marker is withdrawn either way."""
        self.begin()
        try:
            while (descriptor := self.poll()) is None:
                time.sleep(STOP_DRAIN_POLL_SECONDS)
            return descriptor
        finally:
            self.withdraw()

    def withdraw(self) -> None:
        """Let background work claim again. A held exclusive lock still excludes it until the stop settles."""
        if not self.posted:
            return
        self.posted = False
        for name in (STOP_WANTED_NAME, STOP_HOLDERS_NAME):
            path = self.directory / name
            try:
                record = read_record(path)
            except (OSError, ValueError):
                record = None
            if record is not None and record.get("token") == self.token:
                path.unlink(missing_ok=True)
        sync_directory(self.directory)


def _stop_wanted(reservation: WorkerReservation) -> str | None:
    """The token of a live stop marker aimed at this worker, else None.

    A marker that cannot be read, or whose stop process, boot or expiry has passed, holds nothing back:
    the exclusive lock alone keeps a stop safe, and the marker only lets it win the lock.
    """
    try:
        record = read_record(reservation.directory / STOP_WANTED_NAME)
        if record is None or record.get("protocol") != PROTOCOL or record.get("boot") != reservation.boot:
            return None
        token, worker = record.get("token"), record.get("worker")
        stopper, expires = record.get("stopper"), record.get("expires")
        if (
            not isinstance(token, str) or not token
            or worker != [reservation.identity.pid, reservation.identity.started]
            or not isinstance(expires, (int, float)) or _boot_clock() >= expires
            or not isinstance(stopper, list) or len(stopper) != 2 or type(stopper[0]) is not int
            or process_start(stopper[0]) != stopper[1]
        ):
            return None
    except (OSError, ValueError):
        return None
    return token


@dataclass
class _OpenWork:
    """The work under one open permit, as a waiting stop sees it."""

    name: str
    stop: threading.Event
    reservation: WorkerReservation


_permits_guard = threading.Lock()
# The work under each open permit, by descriptor.
_open_permits: dict[int, _OpenWork] = {}
# The one thread that looks for a waiting stop; it ends once no permit is open.
_stop_watch: threading.Thread | None = None
# The permit's stop signal, on a thread that `WorkPermit.start_thread` started.
_work = threading.local()


def work_stop() -> threading.Event | None:
    """The event that is set while a stop waits for the background work of this thread; None outside such work.

    Work that can end early hands it to `foreground_priority.cancellable`. It clears when the stop is withdrawn.
    """
    return getattr(_work, "stop", None)


def _open_permit(descriptor: int, reservation: WorkerReservation, name: str) -> WorkPermit:
    global _stop_watch
    from .foreground_priority import StopEvent

    work = _OpenWork(name, StopEvent(), reservation)
    with _permits_guard:
        _open_permits[descriptor] = work
        if _stop_watch is None or not _stop_watch.is_alive():
            _stop_watch = threading.Thread(target=_watch_for_stops, name="exomem-stop-watch", daemon=True)
            try:
                _stop_watch.start()
            except RuntimeError:
                _stop_watch = None
                logging.getLogger(__name__).warning("background work cannot be told of a waiting stop", exc_info=True)
    return WorkPermit(descriptor, work.stop)


def _watch_for_stops() -> None:
    """While work holds a permit: tell it when a stop waits, and tell the stop what it waits for.

    Its own thread, because one long unit asks for no second permit and may reach no point where it could look.
    """
    global _stop_watch
    published: tuple[str, list[str]] | None = None
    while True:
        time.sleep(STOP_WATCH_SECONDS)
        with _permits_guard:
            open_work = list(_open_permits.values())
            if not open_work:
                _stop_watch = None
                return
        for reservation in {work.reservation for work in open_work}:
            held = [work for work in open_work if work.reservation == reservation]
            token = _stop_wanted(reservation)
            if token is None:
                for work in held:
                    work.stop.clear()
                continue
            holders = (token, sorted(work.name for work in held))
            if holders != published:
                _publish_holders(reservation.directory, *holders)
                published = holders
            for work in held:
                if not work.stop.is_set():  # setting it wakes every parked bulk pass
                    work.stop.set()


def _publish_holders(directory: Path, token: str, holders: list[str]) -> None:
    try:
        write_record(directory / STOP_HOLDERS_NAME, {"token": token, "holders": holders})
    except OSError:
        logging.getLogger(__name__).debug("could not publish the background work a stop waits for", exc_info=True)


@dataclass(frozen=True)
class WorkPermit:
    descriptor: int | None = None
    #: Set while a stop waits for this permit to close; None where no stop can wait for it.
    stop: threading.Event | None = None

    def close(self) -> None:
        if self.descriptor is not None:
            with _permits_guard:
                _open_permits.pop(self.descriptor, None)
            os.close(self.descriptor)

    def stop_waits(self) -> bool:
        return self.stop is not None and self.stop.is_set()

    def start_thread(self, target: Callable[[], None], *, name: str) -> threading.Thread:
        def run() -> None:
            _work.stop = self.stop
            try:
                target()
            finally:
                self.close()

        if self.descriptor is not None:
            with _permits_guard:
                if self.descriptor in _open_permits:
                    _open_permits[self.descriptor].name = name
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

    def claim(self, *, past_stop_marker: bool = False, name: str | None = None) -> WorkPermit | None:
        """Return a permit, or None when the work has to wait for a stop or for a reservation it cannot verify.

        `past_stop_marker` lets a short unit through a waiting stop's marker; the exclusive lock still refuses it.
        `name` is what a stop that waits for this work calls it, else the name of the thread that does the work.
        """
        if not past_stop_marker and _stop_wanted(self) is not None:
            return None
        try:
            descriptor = try_lock(self.directory, self.identity.lock, exclusive=False)
        except (OSError, ValueError):
            # A missing or replaced lock cannot exclude a stop. The work waits; the read that offered it goes on.
            logging.getLogger(__name__).warning("the managed stop lock could not be verified; background work waits")
            return None
        if descriptor is None:
            return None
        # A marker posted between the first check and the lock: refuse now, not after the stop waits out one more unit.
        if not past_stop_marker and _stop_wanted(self) is not None:
            os.close(descriptor)
            return None
        try:
            intent = read_intent(self.directory)
            if (
                intent is None or intent.phase is StopPhase.PREPARED
                # With a shared lock, the old holder of a prepared intent cannot have dispatched a stop.
                or not intent.applies(self.identity, self.boot, self.control_group)
            ):
                return _open_permit(descriptor, self, name or threading.current_thread().name)
        except (OSError, ValueError):
            os.close(descriptor)
            logging.getLogger(__name__).warning("the managed stop intent could not be read; background work waits")
            return None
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


def configure_worker(socket: Path, vault_root: Path, *, placement: str) -> None:
    from .find_corpus import store_serves

    global _worker_reservation
    repair_key = "" if store_serves(vault_root) else _lexical_repair_key(vault_root)
    identity = register_worker(socket, repair_key=repair_key, placement=placement)
    _worker_reservation = WorkerReservation(socket.parent, identity, boot_identity(), control_group(identity.pid))


def worker_directory() -> Path | None:
    return None if _worker_reservation is None else _worker_reservation.directory


def settle_stop_repair(vault_root: Path, *, lag_only: bool | None) -> None:
    """Reduce this worker's fallback only once its repair producers have quiesced."""
    worker = _worker_reservation
    if worker is None:
        return
    intent = read_intent(worker.directory)
    if (
        intent is None or intent.phase != StopPhase.DISPATCH_POSSIBLE or not intent.requests_drained
        or intent.worker != worker.identity or not intent.applies(worker.identity, worker.boot, worker.control_group)
    ):
        return
    _settle_repair_record(lexical_repair_record(worker.directory, vault_root), intent.attempt, lag_only)


def _settle_repair_record(record: Path, attempt: str, lag_only: bool | None) -> None:
    fallback = read_record(record)
    if fallback is None or fallback.get("stop_attempt") != attempt or "previous_lag_only" not in fallback:
        return
    previous = fallback.get("previous_lag_only")
    if previous is not None and type(previous) is not bool:
        return
    if previous is None and lag_only is None:
        record.unlink()
        sync_directory(record.parent)
    else:
        write_record(record, {"lag_only": previous is not False and lag_only is not False, "owner": None})


def claim_work(*, past_stop_marker: bool = False, name: str | None = None) -> WorkPermit | None:
    reservation = _worker_reservation
    if reservation is None:
        return _unmanaged

    from . import service_standby

    if service_standby.in_standby():
        return _unmanaged
    return reservation.claim(past_stop_marker=past_stop_marker, name=name)


def start_work_thread(
    target: Callable[[], None], *, name: str,
) -> threading.Thread | None:
    """Keep the shared reservation until the work leaves its producer."""
    permit = claim_work()
    return None if permit is None else permit.start_thread(target, name=name)


def _worker_record(socket: Path) -> Path:
    return socket.with_name(f"{socket.name}.stop.json")


def register_worker(
    socket: Path, *, repair_key: str | None = None, placement: str | None = None,
) -> WorkerIdentity:
    pid = os.getpid()
    identity = WorkerIdentity(pid, process_start(pid), prepare_lock(socket.parent), repair_key, placement)
    write_record(_worker_record(socket), {
        "protocol": PROTOCOL,
        "pid": identity.pid,
        "started": identity.started,
        "lock": identity.lock,
        "repair_key": identity.repair_key,
        "placement": identity.placement,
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
        identity = _worker_identity(record, pid, started)
        if process_start(pid) != started:
            raise ValueError("the serving worker changed during stop verification")
        return identity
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


def grace_for_unit_stop(directory: Path, unit: str) -> None:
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
    unit_path = _systemd_unit(_unit_name(unit))
    main_pid = _unit_property(unit_path, "Service", "MainPID")
    if type(main_pid) is not int or main_pid < 0:
        raise ValueError("could not read the loaded managed unit's main process")
    if not main_pid:
        return
    if _unit_property(unit_path, "Service", "ControlGroup") != intent.control_group:
        raise ValueError("the loaded unit no longer matches the managed stop control group")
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
    answer = subprocess.run(command, capture_output=True, check=True, timeout=_BUSCTL_TIMEOUT_SECONDS)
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


def unit_environment_files(unit_path: str) -> list[tuple[Path, bool]]:
    files = [(Path(name), optional) for name, optional in _unit_property(unit_path, "Service", "EnvironmentFiles")]
    if any(not path.is_absolute() for path, _ in files):
        raise ValueError("the loaded environment files need absolute paths")
    return files


def _read_bounded_regular_file(path: Path, limit: int, label: str, *, follow_symlinks: bool = False) -> bytes:
    # Nonblocking open and fstat check the target actually opened before reading any bytes.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    if not follow_symlinks:
        flags |= os.O_NOFOLLOW
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        raise FileNotFoundError(f"{label} is missing") from None
    except OSError:
        raise OSError(f"{label} could not be opened") from None
    with os.fdopen(descriptor, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError(f"{label} must be a regular file")
        if info.st_size > limit:
            raise OSError(f"{label} is too large")
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise OSError(f"{label} is too large")
    return raw


def read_environment_file(path: Path) -> str:
    """Read a bounded UTF-8 environment file from one checked regular descriptor, with CRLF line ends as LF."""
    raw = _read_bounded_regular_file(path, _ENVIRONMENT_FILE_LIMIT, "the managed EnvironmentFile",
                                     follow_symlinks=True)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise OSError("the managed EnvironmentFile must be UTF-8") from None
    return text.replace("\r\n", "\n")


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
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6,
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


def _verify_unit_stop_timeout(stop_timeout: int, grace: int) -> None:
    # D-Bus exposes TimeoutStopUSec as uint64, with its maximum value meaning infinity.
    if type(stop_timeout) is not int or not 0 < stop_timeout < (1 << 64) - 1:
        raise ValueError("set a finite positive TimeoutStopSec for the loaded managed unit")
    minimum = grace + _STOP_HELPER_SETUP_SECONDS
    if stop_timeout < minimum * 1_000_000:
        raise ValueError(f"set the loaded TimeoutStopSec to at least {minimum}s for helper setup and {grace}s of grace")


def dispatch_unit_stop(directory: Path, intent: StopIntent, *, resume: bool, observe_only: bool = False) -> bool:
    """Submit one protected stop and wait for systemd to settle it."""
    if intent.unit is None or intent.phase != StopPhase.DISPATCH_POSSIBLE or intent.boot != boot_identity():
        raise ValueError("the stop is not armed for this boot and unit")
    unit = _unit_name(intent.unit)
    unit_path = _systemd_unit(unit)
    stop_timeout = _unit_property(unit_path, "Service", "TimeoutStopUSec")
    grace = intent.grace or 0
    started = time.monotonic()
    queued = False
    if resume or observe_only:
        queued, stopped = _unit_stop_state(unit_path)
        if stopped and not queued:
            return True
    if not queued:
        # A lost ordinary unit stop can be observed. Only an armed exact cleanup fences admission for redispatch.
        if observe_only or (resume and not intent.exact_worker):
            return False
        if intent.exact_worker and not _still_serving(intent):
            raise ValueError("the replacement worker changed before cleanup stop dispatch")
        _verify_unit_stop_timeout(stop_timeout, grace)
        expected = intent.helper_sha256 or hashlib.sha256(_read_stop_helper_source()).hexdigest()
        if _installed_helper_digest(directory) != expected:
            raise ValueError("the installed stop helper changed before dispatch")
        if not _request_unit_stop(unit):
            return False
    # The manager applies TimeoutStopSec to the ExecStop helper and process exit separately.
    deadline = started + min(2 * stop_timeout / 1_000_000 + grace + 10, 300 + grace)
    while time.monotonic() < deadline:
        queued, stopped = _unit_stop_state(_systemd_unit(unit))
        if not queued:
            if stopped:
                return True
            raise ValueError("systemd settled the protected stop without stopping the unit")
        time.sleep(0.25)
    raise ValueError("systemd has not settled the protected stop within the wait budget")


def _unit_option(arguments: list[str], name: str) -> str:
    values = []
    for index, argument in enumerate(arguments[:-1]):
        if argument == name:
            values.append(arguments[index + 1])
    values.extend(argument.partition("=")[2] for argument in arguments if argument.startswith(f"{name}="))
    if len(values) != 1 or not values[0] or arguments[-1] == name:
        raise ValueError(f"the loaded unit has no unique {name} value")
    return values[0]


def _verified_unit_runtime(
    directory: Path, unit: str, unit_file: Path, python: Path, *, port: int | None = None,
) -> tuple[str, list[str], bool]:
    unit_path = _systemd_unit(_unit_name(unit))
    fragment = _unit_property(unit_path, "Unit", "FragmentPath")
    commands = _unit_property(unit_path, "Service", "ExecStart")
    if Path(fragment).resolve() != unit_file.resolve() or len(commands) != 1:
        raise ValueError("the loaded unit does not match the managed definition")
    executable, arguments = commands[0][:2]
    isolated = arguments[1:2] == ["-I"]
    start = 2 if isolated else 1
    if (executable != str(python) or arguments[:1] != [executable]
            # Both names: a unit from before the rename says exomem; the D5 removal review drops it.
            or arguments[start:start + 3] not in (
                ["-m", "evermatter.service_manager", "serve"], ["-m", "exomem.service_manager", "serve"])):
        raise ValueError("the loaded unit does not use the installed launcher")
    runtime = Path(_unit_option(arguments, "--runtime-dir"))
    if not runtime.is_absolute() or runtime.resolve() != directory.resolve():
        raise ValueError("the loaded unit uses a different managed runtime")
    if port is not None and int(_unit_option(arguments, "--port")) != port:
        raise ValueError("the loaded unit uses a different listener port")
    return unit_path, arguments, isolated


def verify_unit_runtime(directory: Path, unit: str, unit_file: Path, python: Path, *, port: int | None = None) -> str:
    unit_path, _, _ = _verified_unit_runtime(directory, unit, unit_file, python, port=port)
    return unit_path


def _placement_names() -> set[str]:
    # Release boundary: the scripts run this file's verify commands under the installed interpreter, which can be an earlier release; the D5 removal review flips it.
    from exomem.env_compat import CANONICAL_PREFIX, PLACEMENT_SETTINGS, names_for

    return {name for key in PLACEMENT_SETTINGS for name in names_for(CANONICAL_PREFIX + key)}


def _file_placement(text: str, aliases: set[str]) -> dict[str, str]:
    from dotenv import dotenv_values

    if any(character in text for character in ("\r", "\0", "\ufeff")):
        raise ValueError("the managed binding needs literal placement values")

    def quoted(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    # The installer renders every value as a double-quoted assignment, including multiline options.
    generated = dotenv_values(stream=StringIO(text), interpolate=False)
    if all(value is not None and name.isascii() and name.isidentifier() for name, value in generated.items()):
        if text == "".join(f"{name}={quoted(value)}\n" for name, value in generated.items()):
            return {name: value for name, value in generated.items() if name in aliases}

    placements = {}
    for line in text.split("\n"):
        entry = line.strip(" \t")
        if entry.endswith("\\"):
            raise ValueError("the managed binding needs literal placement values")
        if not entry or entry.startswith(("#", ";")):
            continue
        name, separator, value = entry.partition("=")
        name = name.strip(" \t")
        if not separator:
            continue
        value = value.strip(" \t")
        quote = value[:1]
        parsed = dotenv_values(stream=StringIO(entry), interpolate=False)
        decoded = parsed.get(name)
        if quote in ('"', "'"):
            if len(value) < 2 or value[-1] != quote or decoded is None:
                raise ValueError("the managed binding needs literal placement values")
            if quote == "'" and quote in value[1:-1]:
                raise ValueError("the managed binding needs literal placement values")
        if name not in aliases and not (parsed.keys() & aliases):
            continue
        if decoded is None:
            raise ValueError("the managed binding needs literal placement values")
        if quote == '"':
            # The installer escapes only backslashes and double quotes. Other dotenv escapes can differ.
            rendered = quoted(decoded)
        elif quote == "'":
            rendered = "'" + decoded + "'"
        else:
            if "\\" in value:
                raise ValueError("the managed binding needs literal placement values")
            rendered = decoded
        if value != rendered:  # In particular, systemd keeps an inline comment on an unquoted value.
            raise ValueError("the managed binding needs literal placement values")
        placements[name] = decoded
    return placements


def _matches_placement(actual: dict[str, str], expected: dict[str, Path]) -> bool:
    return all(Path(actual.get(key, "")).is_absolute() and Path(actual[key]).resolve() == path
               for key, path in expected.items())


def _literal_unit_environment_files(unit_path: str) -> list[tuple[Path, bool]]:
    files = unit_environment_files(unit_path)
    # D-Bus provides configured names before systemd applies POSIX globbing and escapes.
    if any(any(character in os.fspath(path) for character in "*?[\\") for path, _ in files):
        raise ValueError("replace EnvironmentFile= patterns with explicit absolute paths before refreshing the launcher")
    return files


def _loaded_unit_settings(
    unit_path: str, files: list[tuple[Path, bool]], names: set[str], *, observe_file: Callable[[str], None] | None = None,
) -> dict[str, str]:
    effective = {}
    inherited = _busctl("get-property", _SYSTEMD, "/org/freedesktop/systemd1", f"{_SYSTEMD}.Manager", "Environment")
    for assignments in (inherited, _unit_property(unit_path, "Service", "Environment")):
        for entry in assignments:
            name, separator, value = entry.partition("=")
            if separator and name in names:
                effective[name] = value
    # systemd applies its environment file after inline settings and removes unsets last.
    for path, optional in files:
        if not optional or path.is_file():
            text = read_environment_file(path)
            effective.update(_file_placement(text, names))
            if observe_file is not None:
                observe_file(text)
    for entry in _unit_property(unit_path, "Service", "UnsetEnvironment"):
        name, separator, value = entry.partition("=")
        if name in effective and (not separator or value == effective[name]):
            del effective[name]
    return effective


# These are native loader inputs and CPython startup settings that can redirect code loading.
_LOADER_SETTINGS = frozenset({"LD_AUDIT", "LD_LIBRARY_PATH", "LD_PRELOAD"})
_PYTHON_IMPORT_SETTINGS = frozenset({
    "PYTHONEXECUTABLE", "PYTHONHOME", "PYTHONPATH", "PYTHONPLATLIBDIR", "PYTHONPYCACHEPREFIX",
    "PYTHONUSERBASE", "__PYVENV_LAUNCHER__",
})

_LAUNCHER_MODULE_PROBE = """
import json
import site
import sys
from importlib.machinery import PathFinder
from pathlib import Path

prefix = Path(sys.prefix).resolve()
IMPORT_NAMES = ('evermatter', 'exomem')  # a venv from before the rename holds the package as exomem; the D5 removal review drops it
name = next((n for n in IMPORT_NAMES if PathFinder.find_spec(n) is not None), 'evermatter')
package = PathFinder.find_spec(name)
if prefix == Path(sys.base_prefix).resolve() or package is None or package.submodule_search_locations is None:
    sys.exit(2)
module = PathFinder.find_spec(name + '.service_manager', package.submodule_search_locations)
if module is None or module.origin is None:
    sys.exit(2)
source = Path(module.origin).resolve(strict=True)
if not source.is_file() or not source.is_relative_to(prefix):
    sys.exit(2)
# Python 3.14 lists the venv prefix twice; any other entry adds system or user site-packages.
if sys.argv[1] and (set(site.PREFIXES) != {sys.prefix} or any(PathFinder.find_spec(n, [sys.argv[1]]) is not None for n in IMPORT_NAMES)):
    sys.exit(2)
print(json.dumps(str(source)))
"""


def verify_unit_launcher(directory: Path, unit: str, unit_file: Path, python: Path, *, main_pid: int) -> None:
    """Verify the installed supervisor import and, after launch, the same running process."""
    unit_path, arguments, isolated = _verified_unit_runtime(directory, unit, unit_file, python)
    if main_pid < 0 or _unit_property(unit_path, "Service", "MainPID") != main_pid:
        raise ValueError("the unit's main process changed before its launcher was verified")
    if any(_unit_property(unit_path, "Service", name) for name in ("RootDirectory", "RootImage", "PAMName")):
        raise ValueError("the loaded unit uses an unsupported launcher environment")

    names = set(_LOADER_SETTINGS if isolated else _LOADER_SETTINGS | _PYTHON_IMPORT_SETTINGS)
    files = _literal_unit_environment_files(unit_path)
    if any(_loaded_unit_settings(unit_path, files, names).values()):
        raise ValueError("the loaded unit can redirect launcher imports")

    cwd = ""
    if not isolated:
        working_directory = Path(_unit_property(unit_path, "Service", "WorkingDirectory"))
        if not working_directory.is_absolute() or not working_directory.is_dir():
            raise ValueError("the legacy launcher needs a verifiable working directory")
        cwd = str(working_directory.resolve())

    mismatch = "the running supervisor does not match the verified launcher"
    proc = Path(f"/proc/{main_pid}")
    try:
        started = process_start(main_pid) if main_pid else None
    except OSError:
        raise ValueError(mismatch) from None
    # The probe prints ASCII JSON; a replaced byte yields a path that fails the identity checks below.
    result = subprocess.run([str(python), "-I", "-c", _LAUNCHER_MODULE_PROBE, cwd], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=5, cwd="/", env={})
    try:
        module = Path(json.loads(result.stdout))
        if result.returncode or not module.is_absolute():
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("could not verify the installed launcher import") from None

    if main_pid:
        try:
            group = _unit_property(unit_path, "Service", "ControlGroup")
            if not group or control_group(main_pid) != group or not (proc / "exe").samefile(python):
                raise ValueError(mismatch)
            label = "the running supervisor's process record"
            actual = _read_bounded_regular_file(proc / "cmdline", _SUPERVISOR_PROC_LIMIT, label)
            if actual != b"\0".join(map(os.fsencode, arguments)) + b"\0":
                raise ValueError(mismatch)
            raw = _read_bounded_regular_file(proc / "environ", _SUPERVISOR_PROC_LIMIT, label)
            for entry in raw.split(b"\0"):
                name, separator, value = entry.partition(b"=")
                if separator and value and os.fsdecode(name) in names:
                    raise ValueError("the running supervisor can redirect launcher imports")
            if (not (proc / "root" / module.relative_to("/")).samefile(module)
                    or (cwd and not (proc / "cwd").samefile(cwd))):
                raise ValueError(mismatch)
        except OSError:
            raise ValueError(mismatch) from None

    current_unit, current_arguments, _ = _verified_unit_runtime(directory, unit, unit_file, python)
    if (current_unit != unit_path or current_arguments != arguments
            or _unit_property(unit_path, "Service", "MainPID") != main_pid):
        raise ValueError("the unit changed during launcher verification")
    try:
        if main_pid and process_start(main_pid) != started:
            raise ValueError(mismatch)
    except OSError:
        raise ValueError(mismatch) from None


def verify_unit_binding(
    directory: Path, unit: str, unit_file: Path, python: Path, binding: Path, vault: Path, state_root: Path,
    *, main_pid: int = 0, worker_pid: int = 0, port: int | None = None, held_cleanup: str | None = None,
) -> WorkerIdentity | None:
    """Prove that the backup, loaded unit and any current workers use the same vault."""
    # Release boundary: the scripts run this file's verify commands under the installed interpreter, which can be an earlier release; the D5 removal review flips it.
    from exomem.env_compat import (
        CANONICAL_PREFIX,
        canonical_settings,
        refuse_placement_conflicts_across,
    )
    from exomem.service_manager import WorkerRuntime
    from exomem.state_paths import ENV_HOSTED_STATE_ROOT, ENV_STATE_ROOT

    unit_path = verify_unit_runtime(directory, unit, unit_file, python, port=port)
    files = _literal_unit_environment_files(unit_path)
    if not binding.is_file() or binding.resolve() not in {path.resolve() for path, _ in files}:
        raise ValueError("the loaded unit uses a different environment file")
    aliases = _placement_names()
    # The placement digest covers these two settings, as worker_placement() does; the hosted root is checked below.
    expected = {CANONICAL_PREFIX + "VAULT_PATH": vault.resolve(), ENV_STATE_ROOT: state_root.resolve()}
    child_files = []

    def observe_file(text: str) -> None:
        parsed = WorkerRuntime._parse_environment(text)
        child_files.append({name: value for name, value in parsed.items() if name in aliases})

    effective = _loaded_unit_settings(unit_path, files, aliases, observe_file=observe_file)
    loaded = canonical_settings(effective, source="the loaded unit environment")
    if not _matches_placement(loaded, expected):
        raise ValueError("the loaded unit uses a different vault or state root")
    refuse_placement_conflicts_across([effective, *child_files], source="the loaded unit and worker environment")
    child = dict(loaded)
    for assignments in child_files:
        child.update(canonical_settings(assignments, source="the worker environment file"))
    if not _matches_placement(child, expected):
        raise ValueError("the supervisor would launch the worker with a different vault or state root")
    hosted_roots = dict.fromkeys(environment.get(ENV_HOSTED_STATE_ROOT, "").strip() for environment in (loaded, child))
    for hosted_root in hosted_roots:
        if not hosted_root:
            continue
        # A PID alone cannot prove that the launcher is ready. Keep placement on the independent worker.
        # Release boundary: D5 retires the installed release's exomem import.
        result = subprocess.run(
            [
                sys.executable, "-I", "-c",
                "from exomem.state_paths import _hosted_state_root_for, state_store_root; "
                "_hosted_state_root_for(state_store_root() / 'vault-leaf')",
            ],
            env={ENV_HOSTED_STATE_ROOT: hosted_root, ENV_STATE_ROOT: str(expected[ENV_STATE_ROOT])},
            capture_output=True, timeout=5,
        )
        if result.returncode:
            raise ValueError(
                "set EVERMATTER_HOSTED_STATE_ROOT to an absolute path and EVERMATTER_STATE_ROOT to its "
                "vault-state directory before refreshing the launcher"
            )
    if main_pid != _unit_property(unit_path, "Service", "MainPID"):
        raise ValueError("the unit's main process changed before its binding was verified")
    if held_cleanup is not None:
        intent = read_intent(directory)
        queued, stopped = _unit_stop_state(unit_path)
        group = _unit_property(unit_path, "Service", "ControlGroup")
        if (
            intent is None or not intent.exact_worker or intent.phase is not StopPhase.DISPATCH_POSSIBLE
            or intent.attempt != held_cleanup or intent.unit != unit or intent.boot != boot_identity()
            or main_pid <= 0 or worker_pid or queued or stopped or not group
            or intent.control_group != group or control_group(main_pid) != group
            or not _worker_generation_exited(intent.worker)
            or main_pid != _unit_property(unit_path, "Service", "MainPID")
        ):
            raise ValueError("could not verify the supervisor waiting for cleanup recovery")
        return None
    if not main_pid:
        queued, stopped = _unit_stop_state(unit_path)
        if worker_pid or queued or not stopped:
            raise ValueError("the unit is still starting or running")
        return None
    if not worker_pid or worker_pid == main_pid:
        raise ValueError("the loaded supervisor did not identify its running worker")
    group = _unit_property(unit_path, "Service", "ControlGroup")
    if not group or control_group(main_pid) != group or control_group(worker_pid) != group:
        raise ValueError("the running process is outside the loaded unit's control group")
    worker = serving_worker(directory, worker_pid)
    if worker is None or worker.placement is None:
        raise ValueError(
            "the worker does not prove its running binding; stage a compatible worker, or use offline "
            "launcher maintenance when the supervisor requires it"
        )
    if worker.placement != worker_placement(vault, state_root):
        raise ValueError("the running worker uses a different vault or state root")
    if main_pid != _unit_property(unit_path, "Service", "MainPID"):
        raise ValueError("the supervisor changed during the worker binding check")
    return worker


def _helper_arguments(directory: Path, unit: str, python: Path) -> list[str]:
    return [str(python), "-I", str(directory / "stop-reservation-helper.py"), "grace", str(directory), unit]


def _read_stop_helper_source() -> bytes:
    return _read_bounded_regular_file(Path(__file__), _STOP_HELPER_LIMIT, "the managed stop helper source",
                                      follow_symlinks=True)


def _installed_helper_digest(directory: Path) -> str:
    helper = directory / "stop-reservation-helper.py"
    descriptor = os.open(helper, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("the installed stop helper must be a private regular file")
        contents = source.read(_STOP_HELPER_LIMIT + 1)
        if len(contents) > _STOP_HELPER_LIMIT:
            raise ValueError("the installed stop helper is too large")
        return hashlib.sha256(contents).hexdigest()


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


def _read_previous_installation(path: Path, limit: int, label: str) -> bytes | None:
    try:
        return _read_bounded_regular_file(path, limit, label)
    except FileNotFoundError:
        return None


def install_grace_helper(directory: Path, unit: str, unit_file: Path, python: Path, *, grace: int | None = None) -> None:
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

    source = _read_stop_helper_source()
    quoted = " ".join(map(_systemd_literal, arguments))
    exec_config = f"[Service]\nExecStop=:{quoted}\n".encode()
    if helper.is_symlink() or dropin.is_symlink() or dropin.parent.is_symlink():
        raise ValueError("the managed stop helper and drop-in must use local files")
    old_helper = _read_previous_installation(helper, _STOP_HELPER_LIMIT, "the managed stop helper")
    old_dropin = _read_previous_installation(dropin, _STOP_DROPIN_LIMIT, "the managed stop drop-in")
    config = old_dropin if old_dropin is not None else exec_config
    previous_timeout = 0
    if config != exec_config:
        # Accept only the exact format this installer writes for the optional timeout.
        timeout_prefix = exec_config + b"TimeoutStopSec="
        seconds = config.removeprefix(timeout_prefix).removesuffix(b"s\n")
        if not (seconds.isdigit() and len(seconds) <= 20 and config == timeout_prefix + seconds + b"s\n"):
            raise ValueError("the existing managed stop drop-in differs from the supported definition")
        previous_timeout = int(seconds)
    if grace is not None:
        if grace < 0:
            raise ValueError("the managed stop grace must be non-negative")
        stop_timeout = _unit_property(unit_path, "Service", "TimeoutStopUSec")
        # Preserve a longer configured timeout. The managed drop-in only supplies missing headroom.
        minimum = grace + _STOP_HELPER_SETUP_SECONDS
        if stop_timeout < minimum * 1_000_000:
            config = exec_config + f"TimeoutStopSec={max(minimum, previous_timeout)}s\n".encode()
    if old_helper == source and old_dropin == config and existing:
        if grace is not None:
            _verify_unit_stop_timeout(stop_timeout, grace)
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
        if grace is not None:
            _verify_unit_stop_timeout(_unit_property(unit_path, "Service", "TimeoutStopUSec"), grace)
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
    for name in ("install-helper", "verify-unit-runtime", "verify-unit-stop", "verify-unit-replacement",
                 "verify-unit-binding", "verify-unit-launcher"):
        bridge = commands.add_parser(name)
        bridge.add_argument("directory", type=Path)
        bridge.add_argument("unit")
        bridge.add_argument("unit_file", type=Path)
        bridge.add_argument("python", type=Path)
        if name == "install-helper":
            bridge.add_argument("--grace", type=int)
        if name == "verify-unit-stop":
            bridge.add_argument("--prior-boot", action="store_true")
        if name == "verify-unit-replacement":
            bridge.add_argument("worker_pid", type=int)
        if name == "verify-unit-launcher":
            bridge.add_argument("--main-pid", type=int, required=True)
        if name == "verify-unit-binding":
            bridge.add_argument("binding", type=Path)
            bridge.add_argument("vault", type=Path)
            bridge.add_argument("state_root", type=Path)
            bridge.add_argument("--main-pid", type=int, default=0)
            bridge.add_argument("--worker-pid", type=int, default=0)
            bridge.add_argument("--port", type=int, required=True)
            bridge.add_argument("--held-cleanup")
            bridge.add_argument("--worker-generation", action="store_true")
    drain = commands.add_parser("drain-unit")
    drain.add_argument("directory", type=Path)
    drain.add_argument("descriptor", type=int)
    drain.add_argument("worker_pid", type=int)
    drain.add_argument("--seconds", type=float, default=STOP_DRAIN_SECONDS)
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
            command.add_argument("--exact-worker-start", type=int)
        if name in ("arm-unit", "dispatch-unit", "clear-unit"):  # nosemgrep: ep-word-membership -- closed CLI commands that use an existing stop attempt
            command.add_argument("attempt")
        if name == "dispatch-unit":
            mode = command.add_mutually_exclusive_group()
            mode.add_argument("--resume", action="store_true")
            mode.add_argument("--observe-only", action="store_true")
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
        # Release boundary: capability runs this file under the installed launcher venv, which can hold the package as exomem; the D5 removal review flips it.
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
        if args.command == "verify-unit-launcher":
            verify_unit_launcher(args.directory, args.unit, args.unit_file, args.python, main_pid=args.main_pid)
            return 0
        if args.command == "verify-unit-stop":
            verify_unit_stop(args.directory, args.unit, args.unit_file, args.python, prior_boot=args.prior_boot)
            return 0
        if args.command == "verify-unit-replacement":
            verify_unit_replacement(args.directory, args.unit, args.unit_file, args.python, args.worker_pid)
            return 0
        if args.command == "verify-unit-binding":
            worker = verify_unit_binding(
                args.directory, args.unit, args.unit_file, args.python, args.binding, args.vault, args.state_root,
                main_pid=args.main_pid, worker_pid=args.worker_pid, port=args.port, held_cleanup=args.held_cleanup,
            )
            if args.worker_generation:
                if worker is None:
                    raise ValueError("no serving worker generation was verified")
                print(worker.pid, worker.started)
            return 0
        if args.command == "install-helper":
            install_grace_helper(args.directory, args.unit, args.unit_file, args.python, grace=args.grace)
            return 0
        if args.command == "grace":
            grace_for_unit_stop(args.directory, args.unit)
            return 0
        if args.command == "drain-unit":
            worker = serving_worker(args.directory, args.worker_pid)
            if worker is None:
                raise ValueError("could not verify stop reservation for the serving unit")
            try:
                StopDrain(args.directory, worker, args.seconds, unit_descriptor=args.descriptor).wait()
            except BackgroundWorkBusy as error:
                print(f"managed stop: {error}", file=sys.stderr)
                return 3
            return 0
        if args.command == "prepare-unit":
            worker = serving_worker(args.directory, args.worker_pid)
            if worker is None or args.grace < 0 or control_group(worker.pid) != args.control_group:
                raise ValueError("could not verify stop reservation for the serving unit")
            exact = args.exact_worker_start is not None
            if exact and worker.started != args.exact_worker_start:
                raise ValueError("the worker generation changed after launcher verification")
            _verify_unit_lock(args.directory, args.descriptor, worker)
            unit_path = _systemd_unit(_unit_name(args.unit))
            _verify_unit_stop_timeout(_unit_property(unit_path, "Service", "TimeoutStopUSec"), args.grace)
            intent = _prepare_stop(
                args.directory, worker, unit=args.unit, binding=args.binding, grace=args.grace,
                exact_worker=exact,
            )
            print(intent.attempt)
            return 0
        intent = _unit_intent(args.directory, args.descriptor, args.unit, args.binding, args.attempt)
        if args.command == "arm-unit":
            if intent.boot != boot_identity():
                raise ValueError("a prior boot's stop cannot dispatch")
            _arm_stop(args.directory, intent)
        elif args.command == "dispatch-unit":
            if dispatch_unit_stop(args.directory, intent, resume=args.resume, observe_only=args.observe_only):
                return 0
            if args.observe_only and _worker_generation_exited(intent.worker):
                # There is no queued stop and the recorded worker generation no longer exists.
                return 4
            if not args.resume and not args.observe_only:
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
