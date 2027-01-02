"""Linux managed-service lifecycle; public requests are forwarded by the ingress.

This module owns processes and deployment records, never vault or OAuth stores.
The supported daemon runs as a verified systemd user-unit MainPID.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import signal
import sqlite3
import stat
import tempfile
import threading
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import ExitStack, asynccontextmanager, closing, contextmanager
from pathlib import Path
from typing import Any

from . import managed_runtime, managed_stop, runtime_state

log = logging.getLogger(__name__)
_LEGACY_WORKER_BOOTSTRAP = Path(__file__).with_name("_legacy_worker_bootstrap.py")
# A target probe imports a freshly installed release from a cold page cache, often while staging
# loads the machine, so a limit sized for an idle machine fails a sound upgrade. Admission runs two
# probes under the supervisor lock, so a hung release holds it for twice this; keep it bounded.
COLD_RELEASE_PROBE_SECONDS = 60.0
#: glibc's heap-arena cap for every child this manager owns (`_owned_child_environment`).
MALLOC_ARENA_ENV = "MALLOC_ARENA_MAX"
MALLOC_ARENA_DEFAULT = "2"


class TargetProbeTimeout(TimeoutError):
    """A probe of a release's interpreter did not answer within its limit."""

    def __init__(self, timeout: float) -> None:
        super().__init__(
            f"the new release did not answer a check within {timeout:.0f} s; "
            "the machine may be busy or the release may hang"
        )


class StopRepairTargetError(ValueError):
    """The target cannot safely take over the serving worker's placement or repair."""


def _recorded_worker_placement(record: dict[str, Any]) -> str | None:
    if "worker_placement" not in record:
        return None
    placement = record["worker_placement"]
    if not managed_stop._sha256_field(placement):
        raise StopRepairTargetError("could not verify the recorded worker placement")
    return placement


def private_directory(path: Path) -> Path:
    """Create an owner-only directory without following its final symlink."""
    path = Path(os.path.abspath(path))
    if path.is_symlink():
        raise ValueError("managed directory must not be a symlink")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("managed directory must be private to its owner (0700)")
    return path


class ReleaseRecords:
    """Atomic, content-free deployment records outside the vault."""

    ACTIVE = "active.json"
    PENDING = "transition.json"

    def __init__(self, directory: Path):
        self.directory = directory

    def _read(self, name: str) -> dict[str, Any] | None:
        return managed_stop.read_record(self.directory / name)

    def _write(self, name: str, value: dict[str, Any]) -> None:
        managed_stop.write_record(self.directory / name, value)

    def active(self) -> dict[str, Any] | None:
        return self._read(self.ACTIVE)

    def pending(self) -> dict[str, Any] | None:
        return self._read(self.PENDING)

    @staticmethod
    def _store_moves_name(placement: str | None) -> str:
        return f"store-move-{placement or 'unbound'}.json"

    def store_move_interruptions(self, placement: str | None) -> int:
        record = self._read(self._store_moves_name(placement))
        if record is None:
            return 0
        count = record.get("interruptions")
        if type(count) is not int or count < 0:
            raise ValueError("could not read the interrupted store move count")
        return count

    def record_store_move_interruptions(self, placement: str | None, count: int) -> None:
        self._write(self._store_moves_name(placement), {"interruptions": count})

    def begin(
        self, target: dict[str, Any], *, worker_pid: int, identity: dict[str, Any] | None = None,
        stop_attempt: str | None = None, worker_placement: str | None = None,
        decline_store_migration: bool = False,
    ) -> None:
        if self.pending() is not None:
            raise RuntimeError("an unfinished transition already exists; resume it")
        self._write(
            self.PENDING,
            {
                "target": target,
                "worker_pid": worker_pid,
                "phase": "drained",
                "identity": identity or {},
                **({"stop_attempt": stop_attempt} if stop_attempt is not None else {}),
                **({"worker_placement": worker_placement} if worker_placement is not None else {}),
                **({"decline_store_migration": True} if decline_store_migration else {}),
            },
        )

    def phase(self, phase: str, **fields: Any) -> None:
        pending = self.pending()
        if pending is None:
            raise RuntimeError("no transition to update")
        self._write(self.PENDING, {**pending, **fields, "phase": phase})

    def accept(self, target: dict[str, Any], *, worker_placement: str | None = None) -> None:
        # Active is published first. A crash before receipt removal requires
        # explicit roll-forward; it never silently selects the prior release.
        if worker_placement is not None:
            target = {**target, "worker_placement": worker_placement}
            _recorded_worker_placement(target)
        self._write(self.ACTIVE, target)
        self.clear_pending()

    def clear_pending(self) -> None:
        (self.directory / self.PENDING).unlink(missing_ok=True)
        managed_stop.sync_directory(self.directory)


@contextmanager
def deployment_lock(directory: Path) -> Iterator[None]:
    import fcntl

    descriptor = os.open(directory / "manager.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("deployment lock must be owner-only")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("a managed supervisor already holds the deployment lock") from error
        yield
    finally:
        os.close(descriptor)


class Deadline:
    def __init__(self, seconds: float, *, clock: Callable[[], float] = time.monotonic):
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("deadline must be a positive finite number")
        self.clock = clock
        self.ends = clock() + seconds

    def remaining(self, maximum: float) -> float:
        remaining = min(maximum, self.ends - self.clock())
        if remaining <= 0:
            raise TimeoutError("managed upgrade deadline expired")
        return remaining


class OutsideWorker:
    """The processes the manager runs beside the worker, as the union of the providers that registered them.

    They are the manager's children but not the worker's tree, so the worker's exit proof neither waits for nor
    signals them: the read engine registers as one, and a sibling that the process split spawns registers as
    another. A provider has two methods. ``outside_worker()`` returns its processes' pids. ``hold_outside_worker()``
    is a context manager that returns the same set while none of those processes can be reaped or replaced, so
    that a scan of the process table taken inside it names exactly these pids and no process that inherited one.
    """

    def __init__(self) -> None:
        self._providers: list[Any] = []

    def register(self, provider: Any) -> None:
        if provider not in self._providers:
            self._providers.append(provider)

    def __call__(self) -> frozenset[int]:
        return frozenset().union(*(provider.outside_worker() for provider in self._providers))

    @contextmanager
    def held(self) -> Iterator[frozenset[int]]:
        """Every provider's pids, with every provider's processes held still until the block ends."""
        with ExitStack() as stack:
            yield frozenset().union(*(stack.enter_context(p.hold_outside_worker()) for p in self._providers))


def _descendants(
    *, ignore_sessions: frozenset[int] = frozenset(), outside: OutsideWorker | None = None
) -> dict[int, tuple[int, str]]:
    """Read the current descendant tree, including subreaper-adopted children.

    ``ignore_sessions`` excludes only a known childless standby. Serving
    descendants may start their own sessions or become adopted children;
    both remain in the exhaustive exit proof before migration and promotion.
    ``outside`` leaves out the processes its providers run beside the worker. The table is read while their
    reapers are held, so a provider never names a pid that the scan sees as another process, or the reverse.
    """
    if outside is None:
        return _scan_descendants(ignore_sessions)
    with outside.held() as beside:
        return _scan_descendants(ignore_sessions | beside)


def _scan_descendants(ignore_sessions: frozenset[int]) -> dict[int, tuple[int, str]]:
    processes: dict[int, tuple[int, str]] = {}
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            fields = (path / "stat").read_text().rsplit(")", 1)[1].split()
            pid = int(path.name)
            processes[pid] = (int(fields[1]), fields[0])
        except (FileNotFoundError, ProcessLookupError, IndexError, ValueError):
            continue
    owned: dict[int, tuple[int, str]] = {}
    parents = {os.getpid()}
    while True:
        new = {
            pid for pid, (parent, _) in processes.items() if parent in parents and pid not in owned
        }
        if not new:
            break
        owned.update({pid: processes[pid] for pid in new})
        parents = new
    if ignore_sessions:
        owned = {
            pid: value
            for pid, value in owned.items()
            if pid not in ignore_sessions
        }
    return owned


async def stop_owned_process(
    child: asyncio.subprocess.Process,
    *,
    timeout: float,
    include_adopted: bool = False,
    ignore_sessions: frozenset[int] = frozenset(),
    kill_after: float | None = None,
    outside: OutsideWorker | None = None,
    reap_group: bool = False,
) -> None:
    """Stop an owned process tree and require observed exit before returning.

    ``include_adopted`` is only for the single-purpose daemon after enabling
    Linux subreaper mode. A caller must never use it in a shared application.
    ``reap_group`` limits reaping to the child's group, for a probe that can
    time out while the serving worker is still running.

    ``kill_after`` opts in to escalation: that many seconds after SIGTERM, the
    group and each owned descendant still alive get SIGKILL, and so does each
    descendant first seen after that, once. ``timeout`` still bounds the whole
    stop, so the proof window is ``timeout - kill_after``. Without it the stop
    sends SIGTERM only.
    """
    deadline = Deadline(timeout)
    kill_at = None if kill_after is None else deadline.clock() + kill_after
    signalled: set[int] = set()
    killed: set[int] = set()
    group_killed = False
    if child.returncode is None or reap_group:
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    while True:
        escalate = kill_at is not None and deadline.clock() >= kill_at
        if escalate and not group_killed:
            group_killed = True
            log.warning(
                "owned process %s did not exit within %g seconds of SIGTERM; sending SIGKILL",
                child.pid, kill_after,
            )
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if reap_group and child.returncode is not None:
            # The event loop has reaped the leader. A subreaper can now reap its
            # adopted children without competing for the leader or the worker.
            try:
                while os.waitpid(-child.pid, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                pass
        owned = _descendants(ignore_sessions=ignore_sessions, outside=outside) if include_adopted else {}
        for pid, (_, state) in owned.items():
            if pid == child.pid:
                continue  # asyncio owns reaping this direct child
            if state == "Z":
                try:
                    os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    pass
            elif escalate and pid not in killed:
                # Once per process: a fork during the sweep is new and gets its own.
                try:
                    os.kill(pid, signal.SIGKILL)
                    killed.add(pid)
                except ProcessLookupError:
                    pass
            elif not escalate and pid not in signalled:
                try:
                    os.kill(pid, signal.SIGTERM)
                    signalled.add(pid)
                except ProcessLookupError:
                    pass
        group_alive = False
        try:
            os.killpg(child.pid, 0)
            group_alive = True
        except ProcessLookupError:
            pass
        if (
            child.returncode is not None
            and not group_alive
            and not _live_descendants(include_adopted, ignore_sessions, outside)
        ):
            return
        await asyncio.sleep(min(0.025, deadline.remaining(0.025)))


def _live_descendants(
    include_adopted: bool, ignore_sessions: frozenset[int] = frozenset(), outside: OutsideWorker | None = None
) -> bool:
    return bool(_descendants(ignore_sessions=ignore_sessions, outside=outside)) if include_adopted else False


#: A standby warms while the previous worker still serves, so its budget is
#: separate from the cutover budget and is measured in minutes, not seconds.
STANDBY_WARM_ENV = "EVERMATTER_STANDBY_WARM_SECONDS"
DEFAULT_STANDBY_WARM_SECONDS = 300.0
#: A cold worker warms the same catalogs a standby does, so its default budget
#: matches. It is a separate knob because it answers a separate question: how
#: long a hung cold worker stays invisible, with nothing else serving.
COLD_START_ENV = "EVERMATTER_COLD_START_SECONDS"
DEFAULT_COLD_START_SECONDS = 300.0
COLD_START_FLOOR_SECONDS = 120.0
#: A serving worker that exits on its own is restarted in place at most this
#: many times in any window of this length. One more exit inside the window
#: stops the supervisor instead, so the unit's cgroup cleanup and Restart= take
#: over, as they did for every crash before in-place restarts. Each restart
#: counted here reached readiness, so a window holds at most a few warm cycles;
#: the crashes that motivated this came about six minutes apart, two to a window.
RESTART_LIMIT = 3
RESTART_WINDOW_SECONDS = 600.0
#: How long a stopped worker's tree gets to prove exit outside the cutover.
STOP_ALLOWANCE_SECONDS = 10.0
#: The window from the pause to the stop's first signal. Until that signal the
#: upgrade can still be abandoned and admission handed back to the serving
#: worker; the stop and the migrator that follow each have their own budget.
CUTOVER_SECONDS = 40.0
#: The upgrade's stop sends SIGTERM, waits a grace, then sends SIGKILL and waits a
#: proof window for the exit. The grace is what remains of the cutover at the first
#: signal, but never less than this floor: after a drain of its whole attempt the
#: floor ends 40 s from the pause, inside the 45 s queue timeout, so a call queued
#: at the pause can still reach the promoted standby.
UPGRADE_STOP_GRACE_ENV = "EVERMATTER_UPGRADE_STOP_GRACE_SECONDS"
DEFAULT_UPGRADE_STOP_GRACE_SECONDS = 10.0
UPGRADE_STOP_GRACE_RANGE = (5.0, 120.0)
#: How long the stop waits for proof of exit after SIGKILL. A process that survives
#: SIGKILL this long is a kernel or hardware problem, so the transition fails into
#: recovery for an operator, as an unproven stop always has.
UPGRADE_STOP_PROOF_ENV = "EVERMATTER_UPGRADE_STOP_PROOF_SECONDS"
DEFAULT_UPGRADE_STOP_PROOF_SECONDS = 60.0
UPGRADE_STOP_PROOF_RANGE = (10.0, 600.0)
#: How long one drain attempt waits for active finite requests, inside the cutover
#: budget. A longer drain would expire the calls queued behind the pause, which have
#: 45 s (`IngressLimits.queue_timeout`), so a held drain is retried instead (D9 of
#: `unattended-managed-installs`): admission reopens, the standby stays warm, and up
#: to this many attempts start within a patience window equal to the warm budget.
DRAIN_SECONDS = 30.0
DRAIN_ATTEMPTS = 3
#: An attempt pauses only once no finite request has run longer than this; one that
#: has is likely to outlast the drain and hold the queued calls for all of it.
DRAIN_START_AGE_SECONDS = 5.0
#: How many of the requests that held a failed attempt its record names.
DRAIN_HOLDERS = 5
#: How long a promotion request without a migration may take. The supervisor
#: sends this budget in the request, and the standby spends at most
#: `service_standby.PROMOTION_REPROOF_SHARE` of it, 12 s, re-proving a snapshot
#: that moved. On a synthetic 13,000-page vault on a host at load 8 that
#: re-proof took 2.2 to 2.6 s, and the whole promotion 2.3 s. A host at load 20
#: has made the same re-proof about 2.4 times slower, so the bound leaves room
#: for that load and for vault growth. The 18 s after it keep the request clear
#: of the timeout, which discards the standby. A larger cap only delays noticing
#: a stuck standby, which ends in recovery either way.
PROMOTE_REQUEST_SECONDS = 30.0


def standby_warm_budget() -> float:
    """How long a candidate may warm beside the serving worker."""
    raw = os.environ.get(STANDBY_WARM_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        if math.isfinite(value) and value > 0:
            return value
    return DEFAULT_STANDBY_WARM_SECONDS


def cold_start_budget() -> float:
    """How long a cold worker may warm before its readiness window closes."""
    raw = os.environ.get(COLD_START_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        if math.isfinite(value) and value > 0:
            return value
    return DEFAULT_COLD_START_SECONDS


def _ranged_seconds(name: str, default: float, bounds: tuple[float, float]) -> float:
    """Read a setting in seconds; outside its range, warn once and use the default."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    low, high = bounds
    if math.isfinite(value) and low <= value <= high:
        return value
    # A warning, not a refusal: a typo in the unit's environment file must not
    # stop the service from starting.
    log.warning(
        "%s must be between %g and %g seconds; using the default of %g seconds",
        name, low, high, default,
    )
    return default


def upgrade_stop_grace_floor() -> float:
    """The least grace the upgrade's stop gives a worker between SIGTERM and SIGKILL."""
    return _ranged_seconds(
        UPGRADE_STOP_GRACE_ENV, DEFAULT_UPGRADE_STOP_GRACE_SECONDS, UPGRADE_STOP_GRACE_RANGE
    )


def upgrade_stop_proof_window() -> float:
    """How long the upgrade's stop waits for proof of exit after SIGKILL."""
    return _ranged_seconds(
        UPGRADE_STOP_PROOF_ENV, DEFAULT_UPGRADE_STOP_PROOF_SECONDS, UPGRADE_STOP_PROOF_RANGE
    )


#: The shape a replacement's own words must have to be recorded verbatim --
#: equivalent to a full match of `[A-Za-z0-9_. ():-]+`, bounded at 80
#: characters. `runtime_readiness` builds `reasons` and the repair phase from
#: fixed vocabularies, but it does so *in the replacement*, which during an
#: upgrade is by construction a different release than this supervisor. A
#: future or older worker that put an exception message, a traceback or a path
#: in `reasons` would otherwise reach an operator-facing handoff verbatim,
#: which is exactly what the failure path refuses to do with error text.
_REASON_CHARACTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_. ():-"
)
_REASON_MAX_CHARACTERS = 80
#: What an unrecognizable answer is recorded as. Saying the replacement
#: reported something unreadable is useful; repeating it is not.
UNRECOGNIZED_REASON = "unrecognized"


def _recognized_reason(value: str | None) -> str | None:
    """Admit a replacement's answer only in the shape a record may carry."""
    if value is None:
        return None
    if 0 < len(value) <= _REASON_MAX_CHARACTERS and set(value) <= _REASON_CHARACTERS:
        return value
    return UNRECOGNIZED_REASON


def unready_reason(payload: Any) -> str | None:
    """Name what an unready worker last reported waiting on, or ``None``.

    Observation only. Nothing in the handoff branches on this, no budget is
    derived from it, and no wait ends earlier or later because it is present,
    absent or unchanged. It exists so a failed handoff record says what the
    replacement was doing instead of only that it ran out of time.

    The values it looks for -- `reasons` entries, the lexical repair phase, the
    cutover component names -- come from vocabularies the readiness contract
    fixes. It does not trust that: the worker answering is a different release
    from this supervisor, so whatever it says is re-clamped here, and anything
    outside that shape is recorded as `UNRECOGNIZED_REASON` rather than
    repeated into the record.
    """
    if not isinstance(payload, dict):
        return None
    raw_reasons = payload.get("reasons")
    reason = (
        next((entry for entry in raw_reasons if isinstance(entry, str) and entry), None)
        if isinstance(raw_reasons, list)
        else None
    )
    phase = None
    retrieval = payload.get("retrieval")
    if isinstance(retrieval, dict):
        repair = retrieval.get("repair")
        if isinstance(repair, dict):
            raw_phase = repair.get("phase")
            if isinstance(raw_phase, str) and raw_phase and raw_phase != "idle":
                phase = raw_phase
    value = None
    if reason and phase:
        value = f"{reason} (repair: {phase})"
    elif reason or phase:
        value = reason or phase
    else:
        # A standby answers with cutover components rather than serving reasons.
        cutover = payload.get("cutover")
        components = cutover.get("components") if isinstance(cutover, dict) else None
        if isinstance(components, dict):
            waiting = [
                name
                for name, state in components.items()
                if isinstance(name, str) and state != "ready"
            ]
            if waiting:
                value = waiting[0]
    # One exit, so nothing -- including the composed string -- leaves unclamped.
    return _recognized_reason(value)


def cold_start_window(timeout: float | None = None, floor: float | None = None) -> float:
    """The window a replacement gets to report ready while nothing else serves.

    One source of truth for every wait that begins after the previous worker
    has stopped: the supervisor's cold start, its promotion and cold-start
    waits during a handoff, and the operator client's polling deadline. The
    floor is a parameter so a test can shrink the window without shortening the
    production one.
    """
    return max(
        COLD_START_FLOOR_SECONDS if floor is None else floor,
        cold_start_budget() if timeout is None else timeout,
    )


class Supervisor:
    """Serialize replacement while the ingress retains client connections."""

    def __init__(
        self,
        directory: Path,
        *,
        initial_target: dict[str, Any],
        ingress: Any,
        runtime: Any,
        identity: dict[str, Any],
        transition_timeout: float = 40,
        standby_warm_timeout: float | None = None,
        cold_start_timeout: float | None = None,
        cold_start_floor: float | None = None,
        restart_limit: int = RESTART_LIMIT,
        restart_window: float = RESTART_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        drain_timeout: float = DRAIN_SECONDS,
        drain_start_age: float = DRAIN_START_AGE_SECONDS,
        stop_drain_timeout: float = managed_stop.STOP_DRAIN_SECONDS,
        stop_grace_floor: float | None = None,
        stop_proof: float | None = None,
    ):
        self.records = ReleaseRecords(directory)
        self.initial_target = initial_target
        self.ingress = ingress
        self.runtime = runtime
        self.identity = identity
        self.transition_timeout = transition_timeout
        self.standby_warm_timeout = (
            standby_warm_budget() if standby_warm_timeout is None else standby_warm_timeout
        )
        self.cold_start_timeout = (
            cold_start_budget() if cold_start_timeout is None else cold_start_timeout
        )
        self.cold_start_floor = (
            COLD_START_FLOOR_SECONDS if cold_start_floor is None else cold_start_floor
        )
        self.drain_timeout = drain_timeout
        self.drain_start_age = drain_start_age
        self.stop_drain_timeout = stop_drain_timeout
        # Read once, so a bad value warns once per start, not once per upgrade.
        self.stop_grace_floor = (
            upgrade_stop_grace_floor() if stop_grace_floor is None else stop_grace_floor
        )
        self.stop_proof = upgrade_stop_proof_window() if stop_proof is None else stop_proof
        self.lock = asyncio.Lock()
        self.phase = "unavailable"
        self.transition_task: asyncio.Task | None = None
        #: Identifies the in-flight transition an operator is polling, and
        #: retains the finished one's outcome so a client that acknowledged and
        #: went away can still read what happened.
        self.transition_id: str | None = None
        self.last_transition: dict[str, Any] | None = None
        #: The read engine's supervisor (``read_engine_supervisor``), when this service runs one.
        self.read_engine: Any = None
        #: The read door's supervisor (``read_door_supervisor``), when this service runs one.
        self.read_door: Any = None
        #: The loopback listener's port once it serves; None while it is closed.
        self.local_port: int | None = None
        self.restart_limit = restart_limit
        self.restart_window = restart_window
        self.clock = clock
        #: When each in-place restart began, oldest first, inside the window.
        self._restarts: deque[float] = deque()
        #: The exit status of the last serving worker that exited on its own;
        #: None until one has.
        self.last_exit_code: int | None = None
        #: Whether a state migration ran after the current standby warmed. A
        #: standby retained across a failed attempt keeps this, so its
        #: promotion re-proves the snapshot even when the resume migrates nothing.
        self._standby_saw_migration = False

    def _replacement_budget(self) -> float:
        """How long a replacement may take to report ready with nothing serving."""
        return cold_start_window(self.cold_start_timeout, self.cold_start_floor)

    def budgets(self) -> dict[str, float]:
        """The upgrade's budgets in seconds, as this supervisor applies them.

        `service_upgrade._transition_budget()` adds these up for the operator's
        polling deadline, so the unit's settings reach the client from here.
        """
        return {
            "standby_warm_seconds": self.standby_warm_timeout,
            "cutover_seconds": min(self.transition_timeout, CUTOVER_SECONDS),
            "stop_grace_floor_seconds": self.stop_grace_floor,
            "stop_proof_seconds": self.stop_proof,
            "migration_seconds": MIGRATION_SECONDS,
            "cold_start_seconds": self._replacement_budget(),
        }

    def _exact_cleanup_armed(self) -> bool:
        return managed_stop.exact_cleanup_armed(managed_stop.read_intent(self.records.directory))

    def _hold_exact_cleanup(self) -> None:
        self.phase = "cleanup-held"
        self.ingress.unavailable()

    @asynccontextmanager
    async def _serving_target(
        self, *, verify_release: bool, rebind: bool = False,
    ) -> AsyncIterator[tuple[dict[str, Any], str | None]]:
        """Keep the accepted worker bound through restart and state checks.

        With `rebind`, the worker starts on the placement that the unit's environment proves now, and the
        caller records it. Otherwise the worker must prove the recorded placement.
        """
        active = self.records.active()
        expected = _recorded_worker_placement(active) if active is not None else None
        target = active if active is not None else self.initial_target
        protocol = target.get("stop_reservation_protocol")
        with ExitStack() as proof:
            if expected is not None:
                if protocol is not None and (type(protocol) is not int or protocol != managed_stop.PROTOCOL):
                    raise StopRepairTargetError("the recorded worker uses an unsupported stop protocol")
                target = {name: value for name, value in target.items() if name != "worker_placement"}
                environment = await self.runtime.prove_transition_environment(target, None if rebind else expected)
                if environment[managed_stop.EXPECTED_PLACEMENT_ENV] != expected:
                    log.warning("the managed vault or state directory changed since the last accepted start; "
                                "the worker starts on the new placement and the supervisor records it")
                    expected = environment[managed_stop.EXPECTED_PLACEMENT_ENV]
                proof.enter_context(self.runtime.pin_transition_environment(environment))
            if verify_release or expected is not None:
                target = await self.runtime.inspect(target)
                if expected is not None and target.get("stop_reservation_protocol") != protocol:
                    raise StopRepairTargetError("the recorded worker changed its stop protocol")
                self._migration_declared(target)
            yield target, expected

    async def _start_serving_worker(self, target: dict[str, Any]):
        """Hold or retire a provisional replacement when an exact cleanup is armed."""
        if self._exact_cleanup_armed():
            self._hold_exact_cleanup()
            return None
        try:
            client = await self.runtime.start(target, timeout=self._replacement_budget())
        except Exception:  # noqa: BLE001 - a worker can observe the intent first and refuse startup
            if not self._exact_cleanup_armed():
                raise
        else:
            if not self._exact_cleanup_armed():
                return client
        await self.runtime.stop(timeout=STOP_ALLOWANCE_SECONDS)
        self._hold_exact_cleanup()
        return None

    async def resume_cleanup_held_start(self) -> None:
        async with self.lock:
            if self.phase != "cleanup-held":
                return
            try:
                held = self._exact_cleanup_armed()
            except (OSError, ValueError):
                return  # Keep the known hold until the record can be checked again.
            if not held:
                await self.start()

    def _recover_prepared_stop(self) -> None:
        intent = managed_stop.read_intent(self.records.directory)
        if intent is None or intent.unit is not None or intent.phase is not managed_stop.StopPhase.PREPARED:
            return
        if self.identity.get("cgroup") != intent.control_group or not self.identity.get("boot"):
            return
        # The unit's startup proof establishes that this invocation starts with an empty cgroup.
        if self.identity["boot"] == intent.boot:
            try:
                if managed_stop.process_start(intent.worker.pid) == intent.worker.started:
                    return
            except FileNotFoundError:
                pass
        pending = self.records.pending()
        if pending is not None and pending.get("stop_attempt") != intent.attempt:
            return
        reservation = managed_stop.resume_stop(self.records.directory, intent)
        if reservation is None:
            return
        try:
            if pending is not None:
                self.records.clear_pending()
            reservation.clear()
        finally:
            reservation.close()

    async def start(self) -> None:
        try:
            self._recover_prepared_stop()
            intent = managed_stop.read_intent(self.records.directory)
            exact_cleanup = managed_stop.exact_cleanup_armed(intent)
        except (OSError, ValueError):
            log.warning("managed stop reservation requires recovery", exc_info=True)
            self.phase = "recovery-required"
            self.ingress.unavailable()
            return
        if exact_cleanup:
            self._hold_exact_cleanup()
            return
        if self.records.pending() is not None or (intent is not None and intent.unit is None):
            self.phase = "recovery-required"
            self.ingress.unavailable()
            return
        # A stop intent or launcher refresh receipt guards the worker's placement from its stop to its
        # replacement. With neither open, a moved vault or state directory is the operator's change.
        try:
            rebind = intent is None and not managed_runtime.launcher_recovery_required(self.records.directory)
        except OSError:
            rebind = False
        # The listeners are already open. A cold warm can outlast any queue
        # budget, so calls are refused at once as not dispatched until it ends.
        self.phase = "starting"
        self.ingress.unavailable()
        try:
            async with self._serving_target(verify_release=True, rebind=rebind) as (target, placement):
                # A window shorter than the cold worker's warm stops it mid-warm, and
                # the unit restarts into the same cold catalog.
                client = await self._start_serving_worker(target)
        except BaseException:
            # A refused or failed first start is not still starting.
            self.phase = "unavailable"
            raise
        if client is None:
            return
        self.records.accept(target, worker_placement=placement)
        self.ingress.resume(client)
        self.phase = "ready"

    def status(self) -> dict[str, Any]:
        import sys

        return {
            "ok": True,
            "phase": self.phase,
            "active": self.records.active(),
            "pending": self.records.pending(),
            "worker_pid": self.runtime.pid,
            "launcher_python": sys.executable,
            "stop_reservation_protocol": managed_stop.PROTOCOL,
            "unit": self.identity.get("unit"),
            "ingress": self.ingress.stats,
            "port": getattr(self.runtime, "port", None),
            "local_port": self.local_port,
            "transition": self.transition_id,
            "last_transition": self.last_transition,
            # Read by the staging operator, which refuses before it stages a release this supervisor cannot run.
            "upgrade_blocker": upgrade_blocker(),
            "lifecycle_state_compatibility": list(lifecycle_state_compatibility_ids()),
            "required_lifecycle_state_compatibility": list(required_lifecycle_state_compatibility_ids()),
            "budgets": self.budgets(),
            "worker_restarts": {
                "in_window": len(self._recent_restarts()),
                "limit": self.restart_limit,
                "window_seconds": self.restart_window,
                "last_exit_code": self.last_exit_code,
            },
            "read_engine": self._read_engine_status(),
            "read_door": self._read_door_status(),
        }

    def _read_door_status(self) -> dict[str, Any]:
        from . import read_door_supervisor

        return read_door_supervisor.status(self)

    def _read_engine_status(self) -> dict[str, Any]:
        from . import read_engine_supervisor

        if self.read_engine is not None:
            return self.read_engine.status()
        return read_engine_supervisor.unsupervised_status(*self.serving_release())

    def serving_release(self) -> tuple[str | None, str | None]:
        """The serving release's interpreter and version, which also locate that release's read engine."""
        target = self.records.active() or self.initial_target
        return tuple(str(value) if value else None for value in (target.get("python"), target.get("version")))

    def serving_python(self) -> str | None:
        return self.serving_release()[0]

    def _recent_restarts(self) -> deque[float]:
        now = self.clock()
        while self._restarts and now - self._restarts[0] >= self.restart_window:
            self._restarts.popleft()
        return self._restarts

    async def restart_worker(self) -> str | None:
        """Replace a worker that exited on its own while both listeners stay up.

        Ingress holds new calls under its admission budget meanwhile, as it does
        during a handoff. Returns None once a replacement serves, or when a
        transition that held the lock already dealt with the exit. Otherwise it
        returns why the supervisor has to stop instead: the restart budget is
        spent, the exited worker's descendants were not proven gone, or the
        replacement did not report ready. Stopping hands the unit's cgroup to
        systemd, whose cleanup and restart do not depend on this process.
        """
        async with self.lock:
            # The exit was seen before the lock. A transition holding it may
            # have replaced the worker or failed into recovery meanwhile, and
            # neither outcome is this restart's to overwrite.
            if self.phase != "ready" or self.runtime.pid:
                return None
            self.last_exit_code = getattr(self.runtime, "returncode", None)
            restarts = self._recent_restarts()
            if len(restarts) >= self.restart_limit:
                self.phase = "unavailable"
                return (
                    f"the worker exited {len(restarts) + 1} times in "
                    f"{self.restart_window:g} seconds"
                )
            restarts.append(self.clock())
            self.phase = "restarting"
            self.ingress.pause()
            log.warning(
                "managed worker exited with status %s; restarting it in place (%d of %d)",
                self.last_exit_code,
                len(restarts),
                self.restart_limit,
            )
            try:
                # The same proof a handoff runs before its replacement starts:
                # every descendant of the old worker has exited.
                await self.runtime.stop(timeout=STOP_ALLOWANCE_SECONDS)
            except Exception:  # noqa: BLE001 - an unproven exit is the unit's to clean
                self.phase = "unavailable"
                return "the exited worker's descendants were not proven stopped"
            try:
                async with self._serving_target(verify_release=False) as (target, _):
                    client = await self._start_serving_worker(target)
            except StopRepairTargetError as error:
                self.phase = "unavailable"
                return str(error)
            except Exception:  # noqa: BLE001 - one attempt; a full unit restart is the next
                self.phase = "unavailable"
                return "the restarted worker did not report ready"
            if client is None:
                return None
            self.ingress.resume(client)
            self.phase = "ready"
            return None

    def _environment_notes(self, handoff: dict[str, Any]) -> dict[str, Any]:
        """Carry an unreadable environment file into every handoff record.

        A child that silently inherited a stale environment is the failure this
        read exists to prevent, so the note belongs on the discarded and
        unsupported paths as much as on the one that promoted.
        """
        warnings = getattr(self.runtime, "environment_warnings", None)
        if warnings:
            handoff["environment"] = list(warnings)
        return handoff

    async def _warm_standby(
        self, target: dict[str, Any], *, resume: bool
    ) -> tuple[dict[str, Any], Any]:
        """Warm the candidate beside the serving worker under its own budget.

        Nothing here pauses, drains or signals the worker that is serving. A
        candidate that cannot reach cutover readiness inside the warm budget is
        discarded with the component it waited on recorded. The serving worker
        remains admitted when the candidate is rejected
        (`seamless-managed-worker-handoff` D7).
        """
        if resume:
            # A recorded transition has already stopped its worker; there is
            # nothing left to warm beside. Only a standby that an earlier
            # attempt of this transition retained can still be promoted.
            return await self._reuse_retained_standby(target)
        if not getattr(self.runtime, "standby_capable", False):
            return self._environment_notes(
                {"standby": "unsupported", "reason": "target release has no standby mode"}
            ), None
        try:
            standby = await self.runtime.start_standby(
                target, timeout=self.standby_warm_timeout
            )
        except TimeoutError:
            cleaned = await self._discard_standby("pending")
            return self._environment_notes(
                {
                    "standby": "discarded" if cleaned else "discard_failed",
                    "reason": "warm budget expired",
                    "waiting": getattr(self.runtime, "standby_waiting", None),
                }
            ), None
        except Exception:  # noqa: BLE001 - a candidate failure never touches the serving worker
            cleaned = await self._discard_standby("pending")
            return self._environment_notes(
                {
                    "standby": "discarded" if cleaned else "discard_failed",
                    "reason": "candidate could not warm",
                    "waiting": getattr(self.runtime, "standby_waiting", None),
                }
            ), None
        return self._environment_notes({"standby": "ready"}), standby

    async def _reuse_retained_standby(
        self, target: dict[str, Any]
    ) -> tuple[dict[str, Any], Any]:
        """Offer a resume the standby a failed attempt kept, or record why it starts cold.

        A retained standby that exited or lost cutover readiness is discarded,
        and the handoff record names the reason as `cold:<reason>`.
        """
        retained = getattr(self.runtime, "retained_standby", None)
        client, reason = (None, None) if retained is None else await retained(target)
        if client is not None:
            return self._environment_notes({"standby": "retained"}), client
        if reason is None:
            # Nothing was retained: the attempt had no standby, or this
            # supervisor restarted since and its standby went with it.
            return self._environment_notes(
                {"standby": "unsupported", "reason": "resuming a recorded transition"}
            ), None
        self._standby_saw_migration = False
        if not await self._discard_standby("retained"):
            return self._environment_notes(
                {"standby": "discard_failed", "reason": f"retained standby {reason}"}
            ), None
        return self._environment_notes({"standby": f"cold:{reason}"}), None

    async def _drain(
        self, handoff: dict[str, Any], standby: Any, expected: str | None,
    ) -> tuple[Deadline, float, int | None] | str:
        """Pause ingress and drain it, retrying a held drain with the standby kept warm.

        Returns the transition deadline and pause time of the attempt that drained,
        with ingress paused, and the exclusive stop lock that `_drain_background_work`
        took before that pause. Once the attempts or the patience window run out, or
        the standby stops on its own, it returns the error to report instead, with
        admission open again. `handoff["drain"]` records the attempts and the
        requests that held the last failed one, labelled only then. Raises
        `managed_stop.BackgroundWorkBusy` with admission open when background work
        outlasts its one budget, which all attempts share.
        """
        held = "active requests exceeded the drain budget; current worker is still serving"
        gone = "the standby exited before the drain finished; current worker is still serving"
        record: dict[str, Any] = {"attempts": 0, "holders": []}

        def standby_exited() -> bool:
            if standby is None or getattr(self.runtime, "standby_alive", True):
                return False
            handoff["reason"] = "exited before the drain finished"
            return True

        handoff["drain"] = record
        # The patience window equals the warm budget, and `_transition_budget()`
        # in `service_upgrade` grows by the same amount for the polling operator.
        patience = time.monotonic() + self.standby_warm_timeout
        # Only time spent waiting for background work counts against its budget; ingress waits do not.
        background_waited = 0.0
        while record["attempts"] < DRAIN_ATTEMPTS:
            while (age := self.ingress.oldest_age()) is not None and age >= self.drain_start_age:
                remaining = patience - time.monotonic()
                if remaining <= 0:
                    record["holders"] = self.ingress.holders(DRAIN_HOLDERS)
                    return held
                await asyncio.sleep(min(0.1, remaining))
            if time.monotonic() >= patience:
                return held
            # The standby can exit while it waits: before the first pause, between
            # attempts or during a drain. The serving worker must not be stopped for
            # a promotion that cannot happen, so every attempt checks before its
            # pause and again after its drain, which is the last point before the stop.
            if standby_exited():
                return gone
            # Taken here, after the wait for quiet ingress, so background work is held out only from
            # just before the pause to the stop, not for the whole patience window.
            waiting_since = time.monotonic()
            try:
                stop_lock = await self._drain_background_work(
                    expected,
                    max(
                        self.stop_drain_timeout - background_waited,
                        min(self.stop_drain_timeout, managed_stop.STOP_ANSWER_SECONDS),
                    ),
                )
            except managed_stop.BackgroundWorkBusy as error:
                error.waited_s = background_waited + time.monotonic() - waiting_since
                raise
            background_waited += time.monotonic() - waiting_since
            # A long request that started during that wait would hold this attempt's drain: wait for it first.
            if (age := self.ingress.oldest_age()) is not None and age >= self.drain_start_age:
                if stop_lock is not None:
                    os.close(stop_lock)
                continue
            deadline = Deadline(self.transition_timeout)
            paused_at = time.monotonic()
            self.ingress.pause()
            record["attempts"] += 1
            try:
                drained = await self.ingress.drain(deadline.remaining(self.drain_timeout))
            except TimeoutError:
                drained = False
            except BaseException:
                if stop_lock is not None:
                    os.close(stop_lock)
                raise
            if drained and not standby_exited():
                return deadline, paused_at, stop_lock
            if stop_lock is not None:
                os.close(stop_lock)
            if drained:
                self.ingress.resume()
                return gone
            # Labelled before the resume, while the requests that held it still run.
            record["holders"] = self.ingress.holders(DRAIN_HOLDERS)
            self.ingress.resume()
        return held

    async def _discard_standby(self, candidate: Any) -> bool:
        """Stop a candidate without ever signalling the worker that is serving.

        Any truthy ``candidate`` means one may exist; discarding when none does
        is a no-op in the runtime.
        """
        if not candidate:
            return True
        discard = getattr(self.runtime, "discard_standby", None)
        if discard is None:
            return False
        try:
            await discard(timeout=10)
        except Exception:  # noqa: BLE001 - a stuck candidate must not mask the outcome
            return False
        return True

    async def _store_default_kept(self, target: dict[str, Any], reason: str | None) -> dict[str, Any]:
        """Read the mode even when an owner or the interruption limit turns the move down."""
        try:
            held = await self.runtime.store_default_outcome(target)
            pages = held["pages"]
        except Exception:  # noqa: BLE001 - nothing moves either way; the record says what is unknown
            note = reason or "the move was declined"
            return {"state": "unknown", "in_store": None, "reason": f"{note}. The store records could not be read"}
        if pages:
            return {"state": "already-store"}
        if reason is not None:
            return {"state": "refused", "reason": reason, **_file_mode_collections(held)}
        return {"state": "declined", **_file_mode_collections(held)}

    async def _store_default_left(self, target: dict[str, Any], error: Exception) -> dict[str, Any]:
        """The outcome of a store move that failed or ran out of time, read from the vault's own records.

        The migrator can commit and then fail, or stop between the collections and the pages, so its error does
        not say what moved. Records that cannot be read are unknown, never a refusal.
        """
        from .vault_store.default_migration import journal_refusal

        reason = str(error) if isinstance(error, StoreMoveFailed) else journal_refusal(error)
        try:
            left = await self.runtime.store_default_outcome(target)
            state = "migrated" if left["pages"] else "refused"
        except Exception:  # noqa: BLE001 - the worker starts either way; the record says what is unknown
            return {"state": "unknown", "in_store": None, "reason": f"{reason}. The store records could not be read"}
        return {"state": state, "in_store": left, "reason": reason}

    async def _run_store_default_move(
        self, target: dict[str, Any], placement: str | None, interruptions: int,
    ) -> dict[str, Any]:
        # Charge before the migrator starts. A killed supervisor cannot clear the attempt and
        # accepting (or resuming) an upgrade does not clear this separate, per-placement record.
        try:
            self.records.record_store_move_interruptions(placement, interruptions + 1)
        except (OSError, ValueError):
            return await self._store_default_kept(target, _store_move_suspended("its attempt could not be recorded"))
        refused = False
        try:
            migration = await self.runtime.migrate_store_default(target, timeout=STORE_DEFAULT_MIGRATION_SECONDS)
        except Exception as error:  # noqa: BLE001 - the vault serves in the mode it is in
            refused = isinstance(error, StoreMoveFailed) and error.refused
            outcome = await self._store_default_left(target, error)
        else:
            outcome = {"state": "migrated", "migration": migration}
        # Only a move or a refusal that the migrator reported gives the attempt back. A timeout or a killed
        # migrator would otherwise cost the same outage at every upgrade.
        if outcome["state"] != "migrated" and not refused:
            return outcome
        try:
            self.records.record_store_move_interruptions(
                placement, 0 if outcome["state"] == "migrated" else interruptions)
        except (OSError, ValueError):
            log.warning("could not settle the recorded store move attempt")
        return outcome

    def _collections_note(self, handoff: dict[str, Any]) -> None:
        """Record the collections step a target that declares one was given, or why it was not.

        Absent for a target that declares no collections migration, so such an upgrade's
        record is what it was before the migration existed.
        """
        note = getattr(self.runtime, "collections_migration", None)
        if note is not None:
            handoff["migration"]["collections"] = dict(note)

    def _collections_requested(self) -> bool:
        """Whether the runtime decided this handoff's migrator runs the collections step."""
        note = getattr(self.runtime, "collections_migration", None)
        return isinstance(note, dict) and note.get("state") == "requested"

    def _migration_declared(self, target: dict[str, Any]) -> tuple[bool, str]:
        """Whether the staged target declares a state migration."""
        declared = getattr(self.runtime, "migration_required", None)
        if declared is None:
            return True, "target declaration unavailable"
        return declared(target)

    def _require_stop_repair_target(self, target: dict[str, Any], expected: str | None) -> None:
        active = self.records.active() or {}
        protocol = target.get("stop_reservation_protocol")
        if (
            (active.get("stop_reservation_protocol") != managed_stop.PROTOCOL and expected is None)
            or protocol == managed_stop.PROTOCOL
        ):
            return
        if not self.runtime.uses_store_catalogue():
            raise StopRepairTargetError("this file-mode vault needs a target that can recover deferred search repair")
        if protocol is not None:
            raise StopRepairTargetError(
                "the target uses an unsupported managed stop protocol; use a compatible launcher"
            )

    def _expected_worker_placement(self, pending: dict[str, Any] | None) -> str | None:
        directory = self.records.directory
        if pending is not None:
            placement = _recorded_worker_placement(pending)
            if placement is not None:
                return placement
            intent = managed_stop.read_intent(directory)
            if intent is not None and intent.attempt == pending.get("stop_attempt"):
                return intent.worker.placement
            return None
        active = self.records.active() or {}
        recorded = _recorded_worker_placement(active)
        if active.get("stop_reservation_protocol") == managed_stop.PROTOCOL:
            worker = managed_stop.serving_worker(directory, self.runtime.pid)
            placement = None if worker is None else worker.placement
            if recorded is not None and placement != recorded:
                raise StopRepairTargetError("the serving worker did not prove its recorded placement")
            return placement
        return recorded

    def _require_standby_placement(self, target: dict[str, Any], expected: str) -> None:
        if target.get("stop_reservation_protocol") is None:
            if not self.runtime.legacy_standby_matches(target, expected):
                raise StopRepairTargetError("legacy standby did not prove its vault and state directory")
            return
        standby_pid = self.runtime.standby_pid
        candidate = managed_stop.serving_worker(self.records.directory, standby_pid) if standby_pid else None
        if candidate is None or candidate.placement is None:
            raise StopRepairTargetError(
                "standby did not prove its vault and state directory. "
                "Stage a release that reports placement or use the offline upgrade procedure."
            )
        if candidate.placement != expected:
            raise StopRepairTargetError("standby uses a different vault or state directory")

    def _serving_stop_worker(self, expected: str | None) -> managed_stop.WorkerIdentity | None:
        """The serving worker a stop reservation would name, or None for a legacy launcher."""
        protocol = (self.records.active() or {}).get("stop_reservation_protocol")
        if protocol is None:
            return None
        if protocol != managed_stop.PROTOCOL:
            raise ValueError("the launcher does not support the serving worker's stop reservation")
        worker = managed_stop.serving_worker(self.records.directory, self.runtime.pid)
        if worker is None:
            raise ValueError("could not verify stop reservation for the serving worker")
        if worker.placement != expected:
            raise ValueError("the serving worker's placement changed before stop reservation")
        return worker

    async def _drain_background_work(self, expected: str | None, seconds: float) -> int | None:
        """Hold new background work back and wait up to `seconds` for the running units to end.

        Runs before the ingress pause, whose transition deadline is shorter than this bound. Returns
        the exclusive stop lock, which keeps background work out until the reservation takes it over.
        Raises `managed_stop.BackgroundWorkBusy` when the bound passes; work then resumes at once.
        """
        try:
            worker = self._serving_stop_worker(expected)
        except (OSError, ValueError):
            return None  # The reservation repeats these checks and reports the failure.
        if worker is None:
            return None
        drain = managed_stop.StopDrain(self.records.directory, worker, seconds)
        try:
            drain.begin()
            while (descriptor := drain.poll()) is None:
                await asyncio.sleep(managed_stop.STOP_DRAIN_POLL_SECONDS)
        except managed_stop.BackgroundWorkBusy:
            raise
        except (OSError, ValueError):
            log.warning("could not hold background work back for the stop", exc_info=True)
            return None
        finally:
            try:
                drain.withdraw()
            except OSError:
                log.warning("could not withdraw the stop marker; it expires on its own", exc_info=True)
        return descriptor

    def _reserve_serving_stop(
        self, target: dict[str, Any], *, standby: bool, expected: str | None, held: int | None = None,
    ) -> managed_stop.StopReservation | None:
        """Reserve the stop. `held` is the exclusive lock from `_drain_background_work`; this call owns it."""
        try:
            self._require_stop_repair_target(target, expected)
            directory = self.records.directory
            intent = managed_stop.read_intent(directory)
            worker = self._serving_stop_worker(expected)
            if worker is None:
                if intent is not None:
                    raise ValueError("a managed stop reservation already needs recovery")
                if standby and expected is not None:
                    self._require_standby_placement(target, expected)
                return None
            if standby and worker.placement is not None:
                self._require_standby_placement(target, worker.placement)
            if intent is not None:
                if (
                    intent.phase is not managed_stop.StopPhase.PREPARED or intent.unit is not None
                    or intent.worker != worker or intent.boot != managed_stop.boot_identity()
                    or self.records.pending() is not None
                ):
                    raise ValueError("a managed stop reservation already needs recovery")
                # The callee owns the lock from here and closes it when it fails; a second close could
                # hit a descriptor another thread has opened since.
                adopted, held = held, None
                abandoned = managed_stop.resume_stop(directory, intent, descriptor=adopted)
                if abandoned is None:
                    raise BlockingIOError("the serving worker has background work in progress")
                try:
                    abandoned.clear()
                    # The new reservation keeps the lock, so background work cannot slip in between.
                    held, abandoned.descriptor = abandoned.descriptor, None
                finally:
                    abandoned.close()
            adopted, held = held, None
            reservation = managed_stop.reserve_stop(directory, worker, descriptor=adopted)
            if reservation is None:
                raise BlockingIOError("the serving worker has background work in progress")
            return reservation
        finally:
            if held is not None:
                os.close(held)

    def _resume_reserved_stop(self, pending: dict[str, Any], *, expected: str | None) -> managed_stop.StopReservation | None:
        directory = self.records.directory
        intent = managed_stop.read_intent(directory)
        attempt = pending.get("stop_attempt")
        if intent is None and (attempt is None or pending.get("stop_proven") is True):
            return None
        if (
            intent is None or intent.unit is not None or intent.attempt != attempt
            or intent.phase is not managed_stop.StopPhase.DISPATCH_POSSIBLE
            or intent.worker.placement != expected
        ):
            raise ValueError("could not verify a dispatched managed stop reservation")
        reservation = managed_stop.resume_stop(directory, intent)
        if reservation is None:
            raise BlockingIOError("the worker has background work in progress")
        return reservation

    def _withdraw_prepared_stop(self, reservation: managed_stop.StopReservation) -> bool:
        try:
            pending = self.records.pending()
            if pending is not None and pending.get("stop_attempt") == reservation.intent.attempt:
                self.records.clear_pending()
            reservation.clear()
        except (OSError, ValueError):
            log.warning("could not withdraw the unstarted managed stop", exc_info=True)
            return False
        return True

    def _recover_serving_prepared_stop(self, pending: dict[str, Any]) -> bool:
        """Withdraw a pre-dispatch transition while its exact worker still serves."""
        directory = self.records.directory
        intent = managed_stop.read_intent(directory)
        if (
            self.phase != "ready" or intent is None or intent.unit is not None
            or intent.phase is not managed_stop.StopPhase.PREPARED
            or intent.attempt != pending.get("stop_attempt")
            or pending.get("phase") not in {"drained", "stopping"}
            or intent.boot != managed_stop.boot_identity()
            or intent.worker != managed_stop.serving_worker(directory, self.runtime.pid)
        ):
            return False
        reservation = managed_stop.resume_stop(directory, intent)
        if reservation is None:
            raise BlockingIOError("the serving worker has background work in progress")
        try:
            if not self._withdraw_prepared_stop(reservation):
                raise OSError("the unstarted stop could not be withdrawn")
        finally:
            reservation.close()
        return True

    async def upgrade(
        self, target: dict[str, Any] | None, *, resume: bool = False,
        lifecycle_state_compatibility: Any = None, decline_store_migration: bool = False,
    ) -> dict[str, Any]:
        if self.lock.locked():
            return {"ok": False, "error": "an upgrade is already in progress"}
        async with self.lock:
            try:
                recovering_launcher = managed_runtime.launcher_recovery_required(self.records.directory)
            except OSError:
                return {"ok": False, "error": "could not verify whether a launcher refresh needs recovery"}
            if recovering_launcher:
                return {"ok": False, "error": "finish the launcher refresh with explicit resume before staging a worker"}
            # A promotion record belongs to the transition that produced it.
            # Carried into a later attempt's handoff it would tell whoever
            # resumes that state was handed over when this attempt never
            # reached promotion -- the difference between a restart and a
            # rollback.
            if getattr(self.runtime, "promotion_record", None) is not None:
                self.runtime.promotion_record = None
            # Same reason: an earlier attempt's note would tell whoever resumes
            # that this replacement was waiting on something it never reached.
            if getattr(self.runtime, "replacement_waiting", None) is not None:
                self.runtime.replacement_waiting = None
            # Same reason: the collections step is decided again for this attempt.
            if getattr(self.runtime, "collections_migration", None) is not None:
                self.runtime.collections_migration = None
            self.decline_store_migration = decline_store_migration
            pending = self.records.pending()
            if pending is not None and pending.get("stop_attempt") is not None:
                try:
                    withdrawn = self._recover_serving_prepared_stop(pending)
                except (OSError, ValueError):
                    return {"ok": False, "error": "could not withdraw the unstarted stop; retry with the serving worker idle"}
                if withdrawn:
                    if resume:
                        # What the failed run recorded, before its record goes: the caller cannot pass either again.
                        target = pending["target"]
                        decline_store_migration = bool(pending.get("decline_store_migration"))
                        self.decline_store_migration = decline_store_migration
                    resume = False
                    pending = None
            if bool(pending) != resume:
                return {
                    "ok": False,
                    "error": "resume the recorded transition"
                    if pending
                    else "no transition to resume",
                }
            if resume:
                target = pending["target"]
                decline_store_migration = bool(pending.get("decline_store_migration"))
                self.decline_store_migration = decline_store_migration
            try:
                expected_placement = self._expected_worker_placement(pending)
                supervisor_placement = None
                if expected_placement is not None:
                    from .server_runtime import resolve_managed_placement

                    supervisor_placement = managed_stop.worker_placement(*resolve_managed_placement())
            except (OSError, RuntimeError, ValueError):
                return {
                    "ok": False,
                    "error": "could not verify that the supervisor and worker use the same vault and state directory. "
                    "Use offline launcher maintenance to check the binding.",
                }
            if supervisor_placement != expected_placement:
                return {
                    "ok": False,
                    "error": "the supervisor uses a different vault or state directory. "
                    "Use offline launcher maintenance to align the unit with the recorded worker placement.",
                }
            if (blocker := upgrade_blocker()) is not None:
                return {"ok": False, "error": blocker}
            operator_support = lifecycle_state_compatibility
            if not isinstance(operator_support, list) or not all(isinstance(item, str) for item in operator_support):
                operator_support = []
            if set(required_lifecycle_state_compatibility_ids()) - set(operator_support):
                return {"ok": False, "error": "use a compatible managed upgrade operator for the active artifact formats"}
            try:
                target = await self.runtime.inspect(target)
                if decline_store_migration and self.runtime.vault_store_first_start_declared(target):
                    from .server_runtime import LAST_FILE_MODE_RELEASE

                    return {
                        "ok": False,
                        "error": "this release no longer serves file mode, so the migration cannot be declined; "
                        f"the last release that serves file mode is {LAST_FILE_MODE_RELEASE}",
                    }
                store_default_declared = self.runtime.vault_store_default_declared(target)
                self.runtime.store_migration_owner = store_default_declared
                self._require_stop_repair_target(target, expected_placement)
                environment = None if expected_placement is None else await self.runtime.prove_transition_environment(
                    target, expected_placement,
                )
                prepare = getattr(self.runtime, "cancellation_cleanup_required", None)
                cleanup = prepare is not None and prepare(target)
                if not cleanup:
                    self._migration_declared(target)
            except StopRepairTargetError as error:
                return {"ok": False, "error": str(error)}
            except TargetProbeTimeout as error:
                return {"ok": False, "error": f"{error}; current admission unchanged"}
            except Exception as error:  # noqa: BLE001 - reject candidate failures before changing admission
                log.warning("refusing managed upgrade target: %s", error)
                return {
                    "ok": False,
                    "error": "target interpreter verification failed; current admission unchanged",
                }
            if resume:
                try:
                    self.records.phase(
                        pending["phase"], owned_exit_proven=False,
                        **({"worker_placement": expected_placement} if expected_placement is not None else {}),
                    )
                except OSError:
                    return {"ok": False, "error": "could not record the resume; no worker was started"}
            # A standby warm is minutes long and runs while the old worker is
            # still serving. The transition is in progress from here, which is
            # what a polling operator has to be able to see.
            self.phase = "upgrading"
            if not resume:
                self._standby_saw_migration = False
            if cleanup:
                handoff, standby = {"standby": "unsupported", "reason": "current-runtime upload cleanup required"}, None
                # The cleanup path promotes nothing, so a retained standby has no use.
                if resume and not await self._discard_standby("retained"):
                    handoff = {"standby": "discard_failed", "reason": "retained standby not needed"}
            else:
                with ExitStack() as standby_environment:
                    if environment is not None and target.get("stop_reservation_protocol") is None:
                        standby_environment.enter_context(self.runtime.pin_transition_environment(environment))
                    handoff, standby = await self._warm_standby(target, resume=resume)
            reused = handoff.get("standby") == "retained"
            if resume and handoff.get("standby") == "discard_failed":
                # Nothing serves on a resume, and a cold start beside a standby
                # whose exit is unproven would run two workers.
                self.phase = "recovery-required"
                return {
                    "ok": False,
                    "error": "the retained standby's exit is unproven; resume required",
                    "handoff": handoff,
                }
            if handoff.get("standby") in {"discarded", "discard_failed"}:
                # A rejected candidate must not turn a serving worker into a cold start.
                self.phase = "ready"
                return {
                    "ok": False,
                    "error": "standby could not reach cutover readiness; current worker is still serving",
                    "handoff": handoff,
                }
            # Bound before the try so the failure path can tell a handoff that
            # burned the whole replacement window from one that died at the
            # stop, without claiming a measurement it never took.
            stopped_at: float | None = None
            reservation: managed_stop.StopReservation | None = None
            if resume:
                # Nothing serves on a resume, so there is nothing to drain.
                try:
                    if standby is not None and expected_placement is not None:
                        self._require_standby_placement(target, expected_placement)
                    reservation = self._resume_reserved_stop(pending, expected=expected_placement)
                except (OSError, ValueError) as error:
                    await self._discard_standby(standby)
                    self.phase = "recovery-required"
                    message = str(error) if isinstance(error, StopRepairTargetError) else (
                        "could not verify the recorded stop; retry resume"
                    )
                    return {"ok": False, "error": message, "handoff": handoff}
                deadline = Deadline(self.transition_timeout)
                paused_at = time.monotonic()
                self.ingress.pause()
            else:
                try:
                    drained = await self._drain(handoff, standby, expected_placement)
                except managed_stop.BackgroundWorkBusy as error:
                    # Admission is open again; the marker is withdrawn, so the work goes on.
                    handoff["background_work"] = {
                        "waited_s": round(error.waited_s, 1) if error.waited_s is not None else None,
                        "holders": list(error.holders),
                    }
                    self.phase = "ready"
                    await self._discard_standby(standby)
                    return {"ok": False, "error": f"{error}; wait for it to finish and retry", "handoff": handoff}
                if isinstance(drained, str):
                    # Admission is already open again; the standby has no use left.
                    if standby is not None:
                        cleaned = await self._discard_standby(standby)
                        handoff["standby"] = "discarded" if cleaned else "discard_failed"
                        handoff.setdefault("reason", "the drain was held")
                    self.phase = "ready"
                    return {"ok": False, "error": drained, "handoff": handoff}
                # The window operators care about runs from the pause that drained:
                # nobody is served between it and the resume below.
                deadline, paused_at, held = drained
                try:
                    reservation = self._reserve_serving_stop(
                        target, standby=standby is not None, expected=expected_placement, held=held,
                    )
                except (OSError, ValueError) as error:
                    self.ingress.resume()
                    self.phase = "ready"
                    await self._discard_standby(standby)
                    message = "could not verify the serving worker's stop reservation; current worker is still serving"
                    if isinstance(error, BlockingIOError):
                        message = "the serving worker has background work in progress; wait for it to finish and retry"
                    elif isinstance(error, StopRepairTargetError):
                        message = str(error)
                    return {
                        "ok": False,
                        "error": message,
                        "handoff": handoff,
                    }
                handoff["stop_reservation"] = "held" if reservation is not None else "legacy"
                try:
                    self.records.begin(
                        target, worker_pid=self.runtime.pid, identity=self.identity,
                        stop_attempt=reservation.intent.attempt if reservation is not None else None,
                        worker_placement=expected_placement,
                        decline_store_migration=decline_store_migration,
                    )
                except OSError:
                    withdrawn = True
                    if reservation is not None:
                        try:
                            withdrawn = self._withdraw_prepared_stop(reservation)
                        finally:
                            reservation.close()
                    self.ingress.resume()
                    self.phase = "ready"
                    await self._discard_standby(standby)
                    return {
                        "ok": False,
                        "error": (
                            "could not record the transition; current worker is still serving"
                            if withdrawn else "could not withdraw the unstarted stop; current worker is still serving"
                        ),
                    }
            compatibility_refused = False
            cutover_started = False
            dispatch_possible = resume
            # A standby offered promotion may already own state; before that it owns nothing.
            promoting = False
            # The collections rerun keeps the record's `migrating` phase; this names it on failure.
            rerunning = False
            child_environment = ExitStack()
            try:
                if environment is not None:
                    child_environment.enter_context(self.runtime.pin_transition_environment(environment))
                # The cutover ends at the stop's first signal: until then the upgrade can be
                # abandoned and admission handed back to the serving worker. The stop, the
                # held-upload cleanup and the migrator each have their own budget after it.
                cutover = Deadline(deadline.remaining(CUTOVER_SECONDS))
                async with asyncio.timeout(cutover.remaining(CUTOVER_SECONDS)):
                    if reservation is not None and standby is not None and not self.runtime.standby_alive:
                        raise RuntimeError("the standby exited before stream detachment")
                    cutover_started = True
                    await self.ingress.detach_streams()
                    # Enrollment may have changed during standby warming or
                    # draining. Refuse before stopping the worker still serving.
                    # A verdict-reporting target replays the verdict it computed
                    # at inspect; state that changed since then is the worker's
                    # own gate's to refuse, failing the upgrade past the stop
                    # instead of refusing it here.
                    try:
                        if cleanup:
                            # Cleanup precedes target admission; all other incompatibilities were checked above.
                            migrate, reason = False, "current-runtime upload cleanup required"
                        else:
                            migrate, reason = self._migration_declared(target)
                    except Exception:  # noqa: BLE001 - pre-stop refusal keeps the serving worker
                        compatibility_refused = True
                        raise
                    # Resume always repeats the stop proof, including a timed-out
                    # migrator or failed candidate retained by this supervisor.
                    self.records.phase("stopping")
                    # A floor under the remainder: a long drain must not leave a loaded
                    # worker too little time for a clean shutdown before SIGKILL.
                    grace = max(self.stop_grace_floor, cutover.remaining(CUTOVER_SECONDS))
                    if reservation is not None and not resume:
                        if standby is not None and not self.runtime.standby_alive:
                            raise RuntimeError("the standby exited before the stop")
                        reservation.arm_dispatch()
                    dispatch_possible = True
                # Only this step escalates to SIGKILL; every other stop of an owned process
                # stays SIGTERM only, sized against the unit's own stop timeout. Ingress stays
                # paused through the proof window: the queue timeout bounds each queued call,
                # and one still queued at the promotion is served.
                await self.runtime.stop(timeout=grace + self.stop_proof, kill_after=grace)
                stopped_at = time.monotonic()
                if reservation is not None:
                    self.records.phase("stopped", worker_pid=0, stop_proven=True)
                    reservation.clear()
                    reservation.close()
                    reservation = None
                if cleanup:
                    self.records.phase("preparing", worker_pid=0)
                    await self.runtime.cleanup_cancellations(
                        self.records.active() or self.initial_target,
                        timeout=MIGRATION_SECONDS,
                    )
                    # Inspection cached the refusal before cleanup changed the manifest.
                    target = await self.runtime.inspect(target)
                    migrate, reason = self._migration_declared(target)
                    handoff["upload_cleanup"] = "complete"
                # The migrator is the only writer between the two workers,
                # and it runs only when the target declares a state
                # migration or a collections step. A skipped step is
                # recorded, never silent.
                collections = self._collections_requested()
                handoff["migration"] = {
                    "state": "ran" if migrate or collections else "skipped",
                    "reason": reason if migrate or not collections
                    else "collections step requested",
                }
                if migrate or collections:
                    self.records.phase("migrating", worker_pid=0)
                    if migrate and standby is not None:
                        self._standby_saw_migration = True
                    try:
                        # Its own budget from here, not the cutover's remainder.
                        await self.runtime.migrate(target, timeout=MIGRATION_SECONDS)
                    finally:
                        self._collections_note(handoff)
                else:
                    self._collections_note(handoff)
                # Outside the cutover budget: its one rerun first waits out a lease TTL.
                rerun = getattr(self.runtime, "rerun_pending_collections", None)
                if rerun is not None and collections:
                    rerunning = True
                    try:
                        await rerun(target)
                    finally:
                        self._collections_note(handoff)
                    rerunning = False
                # Nothing is serving from here, and no rollback remains: the only
                # question left is whether the replacement becomes ready, so it
                # gets the same window a cold start gets. Ending the wait sooner
                # buys nothing -- it converts "unavailable for another minute"
                # into "unavailable until an operator resumes", and the resume
                # runs into the same wall, killing the background repair it is
                # waiting on and restarting it from zero. Ingress stays paused:
                # `_queue` already answers a request that outlasts its own
                # budget with a bounded, explicit, undispatched refusal.
                replacement_budget = self._replacement_budget()
                if standby is not None:
                    self.records.phase("promoting", worker_pid=0)
                    promoting = True
                    # Only a state migration makes promotion re-run the whole
                    # source proof. The collections step writes the store, its
                    # marker and replica, the state manifest's descriptor and
                    # the coordinator's fence, none of which a graph snapshot
                    # proves, so it keeps the cheap checkpoint comparison. A
                    # retained standby also re-proves after a migration that
                    # an earlier attempt ran.
                    client, promotion = await self.runtime.promote_standby(
                        migrated=migrate or self._standby_saw_migration,
                        timeout=replacement_budget,
                    )
                    self._standby_saw_migration = False
                    handoff["promotion"] = promotion
                    if reused:
                        handoff["standby"] = "promoted_retained"
                else:
                    self.records.phase("starting", worker_pid=0)
                    client = await self.runtime.start(target, timeout=replacement_budget)
                handoff["ready_after_ms"] = round((time.monotonic() - stopped_at) * 1000.0, 1)
                self.runtime.store_migration_owner = False
                if store_default_declared:
                    # A move that a stop or a crash cut short can do it again, so a resume only restores service.
                    begun = resume and (self.records.pending() or {}).get("store_migration") is not None
                    declined = self.decline_store_migration
                    interruptions, suspended = 0, None
                    if not declined:
                        try:
                            interruptions = self.records.store_move_interruptions(expected_placement)
                        except (OSError, ValueError):
                            suspended = _store_move_suspended("its attempt record could not be read")
                        else:
                            if interruptions >= STORE_MOVE_INTERRUPTION_LIMIT:
                                suspended = _store_move_suspended(
                                    f"{STORE_MOVE_INTERRUPTION_LIMIT} attempts did not finish"
                                )
                    if declined or suspended:
                        handoff["vault_store"] = await self._store_default_kept(target, suspended)
                    else:
                        try:
                            plan = await self.runtime.store_default_plan(target)
                        except StoreMoveRefused as error:
                            handoff["vault_store"] = {
                                "state": "refused", "reason": str(error), **_file_mode_collections(error.in_store),
                            }
                        except TargetProbeTimeout as error:
                            handoff["vault_store"] = {
                                "state": "unknown", "in_store": None,
                                "reason": f"the target did not answer whether the vault can move: {error}",
                            }
                        except Exception:  # noqa: BLE001 - the verified worker still runs, and nothing moves
                            handoff["vault_store"] = {
                                "state": "unknown", "in_store": None,
                                "reason": "the target could not verify whether the vault can move",
                            }
                        else:
                            from .vault_store.default_migration import OWNER_MOVE_STEPS

                            expected = plan["downtime"]["expected_seconds"]
                            if plan.get("store_mode") is True:
                                handoff["vault_store"] = {"state": "already-store"}
                            elif begun:
                                handoff["vault_store"] = {
                                    "state": "refused", "reason": STORE_MOVE_NOT_REPEATED,
                                    **_file_mode_collections(plan.get("in_store")),
                                }
                            elif expected > STORE_DEFAULT_MIGRATION_SECONDS:
                                handoff["vault_store"] = {
                                    "state": "refused",
                                    "reason": f"the move would take about {expected:.0f} s, and an upgrade gives it "
                                    f"{STORE_DEFAULT_MIGRATION_SECONDS:.0f} s; {OWNER_MOVE_STEPS}",
                                    **_file_mode_collections(plan.get("in_store")),
                                }
                            else:
                                handoff["vault_store"] = {
                                    "state": "requested",
                                    "expected_downtime_seconds": expected,
                                    "expected_downtime_basis": plan["downtime"].get("basis"),
                                }
                                self.records.phase(
                                    "migrating",
                                    worker_pid=0,
                                    store_migration={
                                        "expected_seconds": expected,
                                        "bound_seconds": STORE_DEFAULT_MIGRATION_SECONDS,
                                        "basis": plan["downtime"].get("basis"),
                                        "started_at": time.time(),
                                    },
                                )
                                # A stop failure is transition failure, not a migration refusal: nothing may
                                # start beside the verified worker while its exit is unproven.
                                await self.runtime.stop(timeout=replacement_budget)
                                handoff["vault_store"].update(await self._run_store_default_move(
                                    target, expected_placement, interruptions,
                                ))
                                self.records.phase("starting", worker_pid=0)
                                client = await self.runtime.start(target, timeout=replacement_budget)
                self.records.phase("ready", worker_pid=self.runtime.pid)
                self.records.accept(target, worker_placement=expected_placement)
                self.ingress.resume(client)
                self.phase = "ready"
                handoff["unavailable_ms"] = round(
                    (time.monotonic() - paused_at) * 1000.0, 1
                )
                return {
                    "ok": True,
                    "phase": "ready",
                    "active": target,
                    "worker_pid": self.runtime.pid,
                    "handoff": handoff,
                }
            except asyncio.CancelledError:
                if reservation is not None and not dispatch_possible:
                    self._withdraw_prepared_stop(reservation)
                # The supervisor owns shutdown. A cancelled upgrade does not write a failed stop.
                raise
            except Exception as error:  # noqa: BLE001 - every post-stop failure must retain recovery state
                protected_before_stop = reservation is not None and not dispatch_possible
                if compatibility_refused or protected_before_stop or (not resume and not cutover_started):
                    # Leave the cutover timeout before cleanup; a slow discard
                    # must not turn a pre-stop refusal into worker downtime.
                    withdrawn = True
                    if not resume:
                        if protected_before_stop:
                            withdrawn = self._withdraw_prepared_stop(reservation)
                        else:
                            self.records.clear_pending()
                        self.ingress.resume()
                        self.phase = "ready"
                    else:
                        self.phase = "recovery-required"
                    await self._discard_standby(standby)
                    return {
                        "ok": False,
                        "error": (
                            "could not withdraw the unstarted stop; current worker is still serving"
                            if not withdrawn
                            else "candidate state compatibility changed; refused before stop"
                            if compatibility_refused
                            else "upgrade held before stop; current worker is still serving"
                            if protected_before_stop
                            else "upgrade failed before stream detachment; current worker is still serving"
                        ),
                    }
                self.phase = "recovery-required"
                self.ingress.unavailable()
                # The step that failed, before `failed` replaces the phase. A
                # resume that fails before its first step keeps the earlier one.
                pending = self.records.pending() or {}
                failed_step = "collections-rerun" if rerunning else pending.get("phase")
                if failed_step == "failed":
                    failed_step = pending.get("failed_step")
                error_kind = _recognized_reason(type(error).__name__)
                handoff.update(failed_step=failed_step, error_kind=error_kind)
                if (
                    standby is not None
                    and not promoting
                    and getattr(self.runtime, "standby_alive", False)
                ):
                    # Never offered promotion, it owns no state, so a resume
                    # can promote it without a second warm. A shutdown
                    # discards it with every other owned process.
                    handoff["standby"] = "retained"
                else:
                    await self._discard_standby(standby)
                    self._standby_saw_migration = False
                # A promotion that was accepted before the failure is the single
                # most useful fact for whoever resumes: it says the state was
                # handed over, so the next start is a restart, not a rollback.
                promotion = getattr(self.runtime, "promotion_record", None)
                if promotion is not None:
                    handoff["promotion"] = promotion
                # How long the replacement was given, and its own account of
                # what it was doing with it. A handoff that burned the whole
                # window on a background repair and one that died two seconds
                # after the stop need entirely different responses.
                if stopped_at is not None:
                    handoff["ready_after_ms"] = round(
                        (time.monotonic() - stopped_at) * 1000.0, 1
                    )
                # Its own key: `waiting` belongs to a discarded standby's
                # component, and the handoff that discards a candidate and then
                # fails to start its replacement is the incident shape -- both
                # facts matter to whoever reads the record, so neither
                # displaces the other.
                waiting = getattr(self.runtime, "replacement_waiting", None)
                if waiting:
                    handoff["replacement_waiting"] = waiting
                # Error text from subprocesses can contain configuration or vault content.
                self.records.phase(
                    "failed", worker_pid=self.runtime.pid, failed_step=failed_step,
                    error_kind=error_kind, owned_exit_proven=False,
                )
                try:
                    await self.runtime.stop(timeout=5)
                except Exception:  # noqa: BLE001 - never claim an unproven process exit
                    return {
                        "ok": False,
                        "error": "upgrade failed; owned process exit is unproven; resume required",
                        "handoff": handoff,
                    }
                if reservation is not None:
                    self.records.phase("failed", worker_pid=0, stop_proven=True, owned_exit_proven=True)
                    reservation.clear()
                else:
                    self.records.phase("failed", worker_pid=0, owned_exit_proven=True)
                return {
                    "ok": False,
                    "error": "upgrade failed after shutdown; worker is stopped; resume required",
                    "handoff": handoff,
                }
            finally:
                self.runtime.store_migration_owner = False
                child_environment.close()
                if reservation is not None:
                    reservation.close()


def _pass_through(output: Any) -> bytes:
    """Copy the migrator's recorded output on to this process's own; its bounded tail.

    The service journal keeps receiving the whole report, as it did when the child wrote
    there itself. Only the tail is kept, for the outcome.
    """
    import sys

    output.seek(0)
    tail = b""
    while chunk := output.read(65536):
        try:
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
        except (AttributeError, OSError, ValueError):
            pass  # an unwritable journal must not fail the handoff
        tail = (tail + chunk)[-_MIGRATOR_OUTPUT_MAX_BYTES:]
    return tail


def _migrator_outcome(output: bytes) -> dict[str, str]:
    """The collections outcome the migrator child reported, and its refusal code, as a record carries them.

    The child runs the target release, so its words are clamped here as a readiness
    reason is, never trusted or repeated in another shape. The code names what a
    step that raised ran into, such as a dead migrator's lease that has not expired.
    """
    for line in reversed(output.decode("utf-8", errors="replace").splitlines()):
        try:
            report = json.loads(line)
        except ValueError:
            continue
        try:
            step = report["data"]["collections"]
            outcome = step["outcome"]
        except (KeyError, TypeError):
            return {"outcome": UNRECOGNIZED_REASON}
        if not isinstance(outcome, str):
            return {"outcome": UNRECOGNIZED_REASON}
        recorded = {"outcome": _recognized_reason(outcome)}
        if isinstance(step.get("code"), str):
            recorded["code"] = _recognized_reason(step["code"])
        return recorded
    return {"outcome": UNRECOGNIZED_REASON}


def show_properties(output: str) -> dict[str, str]:
    """`systemctl show` output as one value per property.

    systemd prints a property once per entry when a unit declares several, as it does for
    `EnvironmentFiles=`; the entries are joined with a space, the form one line uses for many.
    """
    properties: dict[str, str] = {}
    for line in output.splitlines():
        name, separator, value = line.partition("=")
        if not separator:
            continue
        properties[name] = f"{properties[name]} {value}" if name in properties else value
    return properties


def verify_systemd_identity(
    unit: str,
    *,
    properties: dict[str, str] | None = None,
    environment_files: list[tuple[Path, bool]] | None = None,
    proc_root: Path = Path("/proc"),
    cgroup_root: Path = Path("/sys/fs/cgroup"),
) -> dict[str, Any]:
    """Require systemd's cleanup boundary and an empty prior invocation."""
    import re
    import subprocess

    if not re.fullmatch(r"[A-Za-z0-9_.@:-]+\.service", unit):
        raise ValueError("a systemd user service unit name is required")
    if properties is None:
        result = subprocess.run(
            [
                "systemctl",
                "--user",
                "show",
                unit,
                "--property=MainPID,ControlGroup,InvocationID,KillMode,SendSIGKILL,TimeoutStopUSec",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=5,
            check=True,
        )
        properties = show_properties(result.stdout)
        environment_files = managed_stop.unit_environment_files(managed_stop._systemd_unit(unit))
    if properties.get("MainPID") != str(os.getpid()):
        raise RuntimeError("managed serve must be the selected systemd unit MainPID")
    if (
        properties.get("KillMode") != "control-group"
        or properties.get("SendSIGKILL") != "yes"
        or properties.get("TimeoutStopUSec", "") in {"", "infinity", "0"}
    ):
        raise RuntimeError("systemd must enforce bounded control-group cleanup")
    invocation = properties.get("InvocationID", "")
    if not re.fullmatch("[0-9a-f]{32}", invocation) or invocation != os.environ.get(
        "INVOCATION_ID"
    ):
        raise RuntimeError("systemd invocation identity does not match this supervisor")
    group = properties.get("ControlGroup", "")
    if not group.startswith("/") or ".." in Path(group).parts or group == "/":
        raise RuntimeError("invalid service control group")
    own_groups = (proc_root / "self/cgroup").read_text().splitlines()
    if f"0::{group}" not in own_groups:
        raise RuntimeError("supervisor does not belong to the selected service cgroup")
    directory = cgroup_root / group.lstrip("/")
    try:
        members = managed_stop.cgroup_members(directory)
    except (OSError, ValueError) as error:
        raise RuntimeError("service cgroup cannot be inspected") from error
    if members != {os.getpid()}:
        raise RuntimeError("service cgroup has residual processes; prior cleanup is unproven")
    identity = {
        "unit": unit,
        "invocation": invocation,
        "cgroup": group,
        "boot": (proc_root / "sys/kernel/random/boot_id").read_text().strip(),
    }
    files = [str(path) for path, _ in environment_files or ()]
    if files:
        identity["environment_files"] = files
        # Retained for the single-file case every managed unit renders today.
        identity["environment_file"] = files[0]
    return identity


def enable_subreaper() -> None:
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "could not establish worker child ownership")


WORKER_PROTOCOL = 1

LOCAL_PORT_ENV = "EVERMATTER_LOCAL_PORT"

#: How long the supervisor waits for the migrator child once the old worker has stopped
#: (`move-structured-collections-to-sqlite` D3). Nothing serves meanwhile.
MIGRATION_SECONDS = 15.0
#: The default store migration is deliberately outside the handoff migrator window. Its own bound is
#: generous because the verified migration scales with vault size; the child still names its estimate first.
STORE_DEFAULT_MIGRATION_SECONDS = 3600.0
#: How long the plan of that move may take. The verified worker runs meanwhile, and requests wait for it.
STORE_PLAN_SECONDS = 60
#: Why a resume leaves the vault where it is, after an earlier attempt of the same upgrade began the move.
STORE_MOVE_NOT_REPEATED = "the move began in this upgrade and did not finish, and a resume does not repeat it"
STORE_MOVE_INTERRUPTION_LIMIT = 3


def _store_move_suspended(reason: str) -> str:
    from .vault_store.default_migration import OWNER_MOVE_STEPS

    return (f"VAULT_STORE_AUTOMATIC_MOVE_SUSPENDED: upgrades leave the move to the owner because {reason}. "
            f"To try again, {OWNER_MOVE_STEPS}")


class StoreMoveRefused(RuntimeError):
    """The target read that the vault is in files and said why it cannot move.

    No other failure of the plan is a refusal: the vault's mode was not read, so the outcome is unknown.
    ``in_store`` is what the records held then, or None.
    """

    def __init__(self, reason: str, in_store: dict[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.in_store = in_store


class StoreMoveFailed(RuntimeError):
    """The supervisor's content-free store migrator failure.

    ``refused`` says that nothing ran, or that the migrator itself reported why it stopped.
    """

    def __init__(self, reason: str, *, refused: bool = False) -> None:
        super().__init__(reason)
        self.refused = refused


def _file_mode_collections(held: Any) -> dict[str, Any]:
    """Keep the collection outcome when the pages still live in files."""
    if isinstance(held, dict) and held.get("pages") is False:
        if held.get("collections") or held.get("collections_unfinished") or held.get("collections_set_aside"):
            return {"in_store": held}
    return {}


#: What the migrator child leaves of that wait after its own deadline, which is absolute,
#: so its interpreter's start counts against its budget instead: the steps of a collections
#: cutover from its seal on, which finish once begun, its exit and this supervisor's proof
#: of that exit. On a test vault with about 3,900 items these took 3.0 to 3.3 s; this is
#: twice that, because replica publication grows with the store. The child abandons a
#: migration it has not sealed by then.
MIGRATION_FINISH_SECONDS = 6.0
#: The protected operator file, beside the unit's first service environment file (D1).
#: It is never an `EnvironmentFile=`, so neither systemd nor a worker ever loads it.
OPERATOR_ENV_FILE = "operator.env"
#: The one variable the supervisor takes from it, and gives only to the migrator child.
OPERATOR_TOKEN_ENV = "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN"
_OPERATOR_FILE_MAX_BYTES = 16384
#: The bounded tail of the migrator's output the supervisor reads for its outcome.
_MIGRATOR_OUTPUT_MAX_BYTES = 65536
#: Set to "1" in the standby's environment only when this handoff can run the collections
#: step (the target declares it and the operator file is usable), so that a standby that
#: cannot be finished never pays for a pre-import. It carries no credential.
STANDBY_COLLECTIONS_ENV = "EVERMATTER_STANDBY_COLLECTIONS_STEP"
#: What this supervisor records when its wait for the migrator ran out: the collections
#: outcome while a state migration may have been cut, otherwise the code beside the
#: outcome that the stopped migrator left.
MIGRATOR_TIMED_OUT = "timed_out"


def local_port_setting(
    public_port: int, environ: Any = None
) -> tuple[int | None, str | None]:
    """`(port, problem)` for the optional loopback listener.

    Unset is `(None, None)`. A malformed value or the public port itself is
    `(None, reason)`: the local listener is an optional door, so a bad value
    closes it with a reason rather than stopping the public listener.
    """
    raw = str((os.environ if environ is None else environ).get(LOCAL_PORT_ENV) or "").strip()
    if not raw:
        return None, None
    if not raw.isascii() or not raw.isdigit() or not 0 < int(raw) < 65536:
        return None, "malformed"
    if int(raw) == public_port:
        return None, "same-as-public"
    return int(raw), None


def bind_local_listener(port: int):
    """Bind the loopback listener before serving, so a busy port is an error
    the caller can report instead of uvicorn exiting the whole manager."""
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
    except OSError:
        sock.close()
        raise
    sock.set_inheritable(False)
    return sock


def remove_stale_socket(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("managed socket path contains an unexpected file")
    path.unlink()


def _collections_migration_pending(vault: Path) -> bool:
    """Whether the live store carries a published migration that a handoff's collections step finishes.

    A store that cannot be read requests nothing: the replacement meets it as any release would. A served
    import's migration is the store thread's to finish, so it requests no rerun either.
    """
    from .collection_store import authority, connection, served_import

    store = connection.store_path(vault)
    if not store.exists():
        return False
    try:
        with closing(connection.open_head_reader(store)) as reader:
            intent = authority.pending_create(reader)
    except Exception:  # noqa: BLE001 - see the docstring
        return False
    return intent is not None and intent["kind"] == authority.MIGRATE and not served_import.is_served(intent)


def vault_state_verdict(vault: Path | str) -> dict[str, str]:
    """Whether this release can serve the vault's machine-local state, under its own catalogs.

    The managed supervisor runs this under the *target* interpreter and reports the
    dict back, so the verdict comes from the release that would serve or migrate the
    state rather than from the launcher's own catalogs. That is what lets a launcher
    that predates a recorded optional format still start the worker that wrote it:
    the supervisor never interprets format ids itself. ``{"verdict": "serve"}``
    needs no migration, ``"migrate"`` runs the handoff's migrator step, and
    ``"refuse"`` means this release cannot use the recorded state at all.
    It runs inside ``inspect``'s probe budget, so its reads stay the bounded
    local ones below.
    """
    from . import state_migration
    from .collection_store import connection
    from .collection_store import schema as store_schema
    from .collection_store.authority import required_state_compatibility_ids
    from .governance import raw_protection

    root = Path(vault)
    try:
        # Optional ids this release predates partition as physical and fail
        # validation below; name them first so the refusal says what they are.
        unrecognized = state_migration.unrecognized_compatibility_ids(root)
        if unrecognized:
            return {
                "verdict": "refuse",
                "reason": "the vault records state formats this release does not "
                "recognize: " + ", ".join(unrecognized),
            }
        required = required_state_compatibility_ids(root)
        required |= raw_protection.required_compatibility(root)
        recorded = state_migration.recorded_descriptor_ids(root)
        physical, optional = state_migration.partition_state_descriptor_ids(recorded or ())
        required |= optional
        missing = required - set(state_migration.supported_state_compatibility_ids())
        if missing:
            return {
                "verdict": "refuse",
                "reason": "the vault requires state compatibility this release lacks: "
                + ", ".join(sorted(missing)),
            }
        if required_state_compatibility_ids(root):
            live = connection.recorded_schema(connection.store_path(root))
            if live is not None and live > store_schema.SCHEMA_VERSION:
                return {
                    "verdict": "refuse",
                    "reason": f"the collection store's schema {live} is newer than "
                    "this release reads",
                }
        if recorded is None:
            return {"verdict": "migrate", "reason": "state manifest records no descriptor set"}
        if not state_migration.migration_completed(root):
            return {"verdict": "migrate", "reason": "state manifest in-progress"}
        if physical != set(state_migration.declared_descriptor_ids()):
            return {"verdict": "migrate", "reason": "descriptors_changed"}
        return {"verdict": "serve", "reason": "declared_none"}
    except Exception:  # noqa: BLE001 - state this release cannot parse is a verdict of its own
        return {
            "verdict": "refuse",
            "reason": "the vault's state manifest is unreadable by this release",
        }


def lifecycle_state_compatibility_ids() -> tuple[str, ...]:
    """The lifecycle formats this launcher and its installed operator both implement."""
    from .artifact_lifecycle import LIFECYCLE_IDS
    from .service_upgrade import lifecycle_state_compatibility_ids as operator_ids

    return tuple(sorted(set(LIFECYCLE_IDS) & set(operator_ids())))


def required_lifecycle_state_compatibility_ids() -> tuple[str, ...]:
    from . import state_migration
    from .artifact_lifecycle import LIFECYCLE_IDS

    vault = os.environ.get("EVERMATTER_VAULT_PATH", "")
    if not vault:
        return ()
    recorded = state_migration.recorded_descriptor_ids(Path(vault)) or ()
    return tuple(sorted(set(recorded) & set(LIFECYCLE_IDS)))


def upgrade_blocker() -> str | None:
    """Why this supervisor cannot run an upgrade on the vault's state, with the fix, or None.

    The supervisor runs from the launcher venv, which a worker upgrade does not replace. When a
    newer worker records an optional state format that this release predates, the supervisor
    cannot read the state manifest, so it could orchestrate no upgrade over it: handoff steps
    still read state with the launcher's own code. Only an offline launcher upgrade changes
    that, and the message says so before any release is staged. Serving is not orchestrating:
    the recorded worker's own verdict, not this read, decides whether it starts.
    """
    vault = os.environ.get("EVERMATTER_VAULT_PATH", "")
    if not vault or not Path(vault).is_absolute():
        return None
    from importlib.metadata import PackageNotFoundError

    from . import state_migration
    from .install_info import installed_version

    unrecognized = state_migration.unrecognized_compatibility_ids(Path(vault))
    if not unrecognized:
        return None
    try:
        release = f"Evermatter {installed_version()}"
    except PackageNotFoundError:
        release = "a release whose installed version is unrecorded"
    return (f"the supervisor runs {release}, older than the vault's state, which records "
            f"{', '.join(unrecognized)}; upgrade the launcher venv offline, as \"A supervisor older than the "
            "vault's state\" in docs/managed-service-upgrades.md describes, then upgrade again; current admission "
            "unchanged")


def _require_store_schema(vault: Path, ceiling: int | None) -> None:
    """Refuse a candidate whose newest store schema is older than the vault's live store.

    Trusted enrollment or a verified restore supplies the required format boundary.
    An incidental private store does not enroll a file-only vault.
    """
    from .collection_store import authority, connection

    store = connection.store_path(vault)
    if not authority.required_state_compatibility_ids(vault):
        return
    live = connection.recorded_schema(store)
    if live is not None and (ceiling is None or ceiling < live):
        log.warning("candidate reads collection store schemas up to %s; the live store is at %s", ceiling, live)
        raise ValueError(f"candidate cannot read the collection store's schema {live}")


class WorkerRuntime:
    """Own every state-touching child through stop, migration and readiness.

    At most two owned worker trees exist at once: the one serving and, during an
    upgrade, the childless standby warming beside it. A failure before promotion
    may retain that standby until a resume promotes it or a shutdown stops it.
    Retiring the serving
    worker proves every descendant has exited, excluding only that standby.
    Only one of them ever owns state, and promotion is the single moment that
    changes.
    """

    def __init__(
        self,
        socket_path: Path,
        *,
        host: str,
        port: int,
        environment_file: Path | str | None = None,
        environment_files: Any = None,
        ingress_key: str | None = None,
    ):
        self.socket_path = socket_path
        self.host = host
        self.port = port
        self.ingress_key = ingress_key
        self.child: asyncio.subprocess.Process | None = None
        self.client: Any = None
        self.standby: asyncio.subprocess.Process | None = None
        self.standby_client: Any = None
        self.standby_socket = socket_path.with_name(
            f"{socket_path.stem}-standby{socket_path.suffix}"
        )
        self.standby_capable = False
        #: Each inspected release's accepted lifecycle launch arguments, by (interpreter, version).
        self._lifecycle_formats: dict[tuple[str, str], frozenset[str]] = {}
        # The exact verified candidate, its optional state support, its store schema ceiling,
        # the offline migrations its own migrator runs and its own state verdict.
        self._verified_state_compatibility: tuple[
            tuple[str, str, tuple[str, ...]],
            frozenset[str],
            int | None,
            frozenset[str] | None,
            dict[str, str] | None,
        ] | None = None
        #: The collections step decided for this handoff, then what the migrator reported.
        #: Content-free: a state, a fixed reason or the migrator's clamped outcome token.
        self.collections_migration: dict[str, Any] | None = None
        #: A collections migrator's output, kept open until its exit is proven.
        self._migrator_output: Any = None
        #: Whether this handoff's target declares a state migration, from `migration_required`.
        self._state_migration_declared = True
        self.standby_waiting: str | None = None
        #: What the replacement last reported waiting on after the old worker
        #: stopped. Recorded for the handoff; it gates nothing.
        self.replacement_waiting: str | None = None
        self.promotion_record: dict[str, Any] | None = None
        declared = environment_files if environment_files else (
            [environment_file] if environment_file else []
        )
        self.environment_files = tuple(Path(entry) for entry in declared)
        self.environment_warnings: list[str] = []
        self._transition_environment: dict[str, str] | None = None
        self._planned_store_operator_token: str | None = None
        #: Whether this transition's verified target must leave first-start store migration to the supervisor.
        self.store_migration_owner = False
        #: The read engine's socket, which children learn only while the manager supervises an engine.
        self.read_engine_socket: Path | None = None
        #: Where the worker listens for its read door, likewise only while the manager supervises one.
        self.read_door_control: Path | None = None
        #: Processes the manager runs beside the worker (the read engine and the read door). They are the manager's children
        #: but not the worker's tree, so the worker's exit proof neither waits for nor signals them.
        self.outside_worker = OutsideWorker()
        self._legacy_standby_placement: tuple[asyncio.subprocess.Process, str, str, str] | None = None

    @property
    def pid(self) -> int:
        return self.child.pid if self.child is not None and self.child.returncode is None else 0

    @property
    def returncode(self) -> int | None:
        """The serving worker's exit status once it has exited, before its stop is proven."""
        return self.child.returncode if self.child is not None else None

    def _note_replacement_waiting(self, response: Any) -> None:
        """Remember an unready replacement's own account of what it is doing.

        Deliberately total: any malformed, absent or unparseable answer leaves
        the last note alone rather than raising. An observation that could fail
        a handoff would be worse than no observation.
        """
        try:
            if response.status_code not in {200, 503}:
                return
            reason = unready_reason(response.json())
        except Exception:  # noqa: BLE001 - observing must never fail a handoff
            return
        if reason:
            self.replacement_waiting = reason

    def _standby_session(self) -> frozenset[int]:
        """Exclude only the live standby, which cannot own descendants. The exit proofs also pass ``outside_worker``."""
        candidate = self.standby
        return (
            frozenset({candidate.pid})
            if candidate is not None and candidate.returncode is None
            else frozenset()
        )

    def _child_environment(self) -> dict[str, str] | None:
        """Overlay the unit's current environment file for the child only.

        systemd read ``EnvironmentFile=`` once, when this supervisor started, so
        an edited service environment would otherwise reach a worker only after
        a full restart — which is exactly what a seamless upgrade avoids. The
        file is re-read at spawn time and applied to the child's environment;
        this process's own environment is never changed and no value is logged.
        """
        if not self.environment_files:
            return None
        from . import env_compat

        self.environment_warnings = []
        values: dict[str, str] = {}
        # The supervisor's environment as inherited, before the rename removed its alias names.
        sources: list[dict[str, str]] = [env_compat.inherited_environment()]
        for path in self.environment_files:
            try:
                text = managed_stop.read_environment_file(path)
            except (OSError, UnicodeDecodeError):
                # An operator has to see this: the child silently inheriting a
                # stale environment is what this read exists to prevent.
                self.environment_warnings.append(f"unreadable: {path.name}")
                log.warning("managed service environment file could not be read")
                continue
            parsed = self._parse_environment(text)
            sources.append(parsed)
            values.update(
                env_compat.canonical_settings(
                    parsed, source=f"the service environment file {path.name}"
                )
            )
        # The supervisor keeps its own placement while the worker takes the file's, so the
        # supervisor and its files are one source: a placement name that an alias spelling
        # sets differently from the `EVERMATTER_` spelling is a conflict, not an override.
        env_compat.refuse_placement_conflicts_across(
            sources, source="the supervisor environment and its service environment files"
        )
        if not values:
            return None
        return {**os.environ, **values}

    def _operator_credential(self) -> tuple[str | None, str | None]:
        """The operator credential from the protected operator file, or why there is none (D1).

        The file is ``OPERATOR_ENV_FILE`` beside the unit's first service environment file,
        and only ``OPERATOR_TOKEN_ENV`` is read from it. The supervisor reads it for the
        migrator child and the plan check before it, at the moment each needs it; no worker or standby ever gets it.

        The file must be a regular file of this user that no other user can read or write.
        That prevents a credential another local user could have read, replaced or pointed
        at through a symlink from cutting the coordinator's store fence. When it fires
        wrongly, the managed path does not migrate, the release completes in file mode with
        the reason in the handoff record, and the owner fixes the file or migrates offline.
        No value is ever logged or recorded.
        """
        if not self.environment_files:
            return None, "no service environment file"
        path = self.environment_files[0].parent / OPERATOR_ENV_FILE
        try:
            # O_NONBLOCK: a FIFO at this path must not hang the supervisor; fstat refuses it.
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        except FileNotFoundError:
            return None, "operator credential file missing"
        except OSError:
            return None, "operator credential file unreadable"
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None, "operator credential file is not a regular file"
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                return None, "operator credential file is not private to its owner"
            raw = handle.read(_OPERATOR_FILE_MAX_BYTES + 1)
        if len(raw) > _OPERATOR_FILE_MAX_BYTES:
            return None, "operator credential file unreadable"
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None, "operator credential file unreadable"
        from . import env_compat

        settings, conflicts = env_compat.rename_settings(self._parse_environment(text))
        if any(conflict.canonical == OPERATOR_TOKEN_ENV for conflict in conflicts):
            # A credential: two names that disagree give no operator credential, not a guess.
            return None, "operator credential file names the credential twice with different values"
        token = settings.get(OPERATOR_TOKEN_ENV, "").strip()
        if not token:
            return None, "operator credential file holds no operator credential"
        return token, None

    def _spawn_environment(self) -> dict[str, str] | None:
        """The child's environment with this manager's ingress proof applied.

        The proof is the manager's own to give: it overrides any value the
        service environment carries, and a manager with no local listener
        removes one, so no worker honours a stamp this manager did not make.
        """
        from .service_ingress import INGRESS_KEY_ENV

        environment = self._child_environment()
        inherited = os.environ if environment is None else environment
        if self.ingress_key:
            return {**inherited, INGRESS_KEY_ENV: self.ingress_key}
        if INGRESS_KEY_ENV not in inherited:
            return environment
        return {name: value for name, value in inherited.items() if name != INGRESS_KEY_ENV}

    def _owned_child_environment(self, overlay: dict[str, str] | None) -> dict[str, str]:
        """The environment of every child this manager owns: worker, standby and migrator.

        A CUDA library can crash the process that initializes it, and the worker loads the models
        that serve requests. The worker therefore sees no CUDA device; the disposable media child
        gets the deployment's device list back from the media supervisor.
        """
        from . import cuda_containment

        if self._transition_environment is not None:
            environment = {**self._transition_environment, **(overlay or {})}
        else:
            inherited = self._spawn_environment()
            if overlay:
                inherited = {**(os.environ if inherited is None else inherited), **overlay}
            environment = cuda_containment.hide_from_worker(os.environ if inherited is None else inherited)
            environment.pop(managed_stop.EXPECTED_PLACEMENT_ENV, None)
        # Set the cap before exec, when glibc reads it. Busy threads can otherwise retain
        # separate heaps long after a burst. Preserve the deployment's own tuning.
        environment.setdefault(MALLOC_ARENA_ENV, MALLOC_ARENA_DEFAULT)
        from .server_runtime import STORE_MIGRATION_OWNER_ENV

        if self.store_migration_owner:
            environment[STORE_MIGRATION_OWNER_ENV] = "supervisor"
        else:
            environment.pop(STORE_MIGRATION_OWNER_ENV, None)
        from .read_door import CONTROL_ENV
        from .read_engine_client import SOCKET_ENV

        # Only this manager names these sockets, so a value inherited from elsewhere never reaches a child.
        for name, path in ((SOCKET_ENV, self.read_engine_socket), (CONTROL_ENV, self.read_door_control)):
            if path is not None:
                environment[name] = os.fspath(path)
            else:
                environment.pop(name, None)
        return environment

    @contextmanager
    def pin_transition_environment(self, environment: dict[str, str]) -> Iterator[None]:
        """Use the proved environment for the lifetime of cutover subprocesses."""
        previous = self._transition_environment
        self._transition_environment = environment
        try:
            yield
        finally:
            self._transition_environment = previous
            self._planned_store_operator_token = None

    def _vault_setting(self) -> str:
        return (self._transition_environment or os.environ).get("EVERMATTER_VAULT_PATH", "")

    def _legacy_placement(self, target: dict[str, Any]) -> str | None:
        if target.get("stop_reservation_protocol") is None and self._transition_environment is not None:
            return self._transition_environment.get(managed_stop.EXPECTED_PLACEMENT_ENV)
        return None

    def _child_entrypoint(self, target: dict[str, Any], module: str) -> list[str]:
        if self._legacy_placement(target) is not None:
            return [target["python"], "-I", str(_LEGACY_WORKER_BOOTSTRAP)]
        return [target["python"], "-I", "-m", module]

    def _migration_command(self, target: dict[str, Any], *options: str) -> list[str]:
        vault = self._vault_setting()
        if not vault or not Path(vault).is_absolute():
            raise ValueError("managed service requires its installed absolute vault binding")
        if self._transition_environment is not None and target.get("stop_reservation_protocol") == managed_stop.PROTOCOL:
            code = (
                "import sys\n"
                # Release boundary: the migration runs under the target release's interpreter, which can be an earlier release; the D5 removal review flips it.
                "from exomem.state_migration import _run_managed_migration\n"
                "raise SystemExit(_run_managed_migration(sys.argv[1:]))"
            )
            return [target["python"], "-I", "-c", code, *options]
        # Release boundary: the migrator starts under the target release's interpreter; the D5 removal review flips it.
        return [*self._child_entrypoint(target, "exomem"), "maintain", "--vault", vault, *options]

    async def prove_transition_environment(self, target: dict[str, Any], expected: str | None) -> dict[str, str]:
        """Resolve the replacement's effective launch placement in its own interpreter.

        The worker's startup check then holds it to that placement: `expected` when given, else the proved one.
        """
        from . import env_compat

        environment = self._owned_child_environment(None)
        code = (
            "import json\n"
            # Release boundary: the placement proof runs under the target release's interpreter; the D5 removal review flips it.
            "from exomem.server_runtime import resolve_managed_placement\n"
            "print(json.dumps([str(path) for path in resolve_managed_placement()]))"
        )
        try:
            interpreter = target.get("python")
            if not isinstance(interpreter, str) or not Path(interpreter).is_absolute():
                raise ValueError("invalid placement probe interpreter")
            if target.get("stop_reservation_protocol") is None:
                code = _LEGACY_WORKER_BOOTSTRAP.read_text(encoding="utf-8")
            output = await self._interpreter_probe(interpreter, code, env=environment)
            if output is None or len(output) > 65536:
                raise ValueError("unavailable placement proof")
            paths = json.loads(output)
            if not isinstance(paths, list) or len(paths) != 2 or not all(
                isinstance(path, str) and Path(path).is_absolute() for path in paths
            ):
                raise ValueError("invalid placement proof")
        except TargetProbeTimeout as error:
            raise StopRepairTargetError(f"could not prove the replacement's vault and state directory: {error}") from error
        except (OSError, ValueError) as error:
            if target.get("stop_reservation_protocol") is None:
                raise StopRepairTargetError(
                    "could not prove the legacy replacement's vault and state directory; "
                    "check placement in service.env and the working directory's .env"
                ) from error
            raise StopRepairTargetError("could not prove the replacement's vault and state directory") from error
        placement = managed_stop.worker_placement(*map(Path, paths))
        if expected is not None and placement != expected:
            raise StopRepairTargetError("the replacement uses a different vault or state directory")
        # Pin the resolved paths as well as the environment. The worker rechecks the digest at startup.
        return {
            **env_compat.canonical_settings(environment, source="the managed worker environment"),
            "EVERMATTER_VAULT_PATH": paths[0],
            "EVERMATTER_STATE_ROOT": paths[1],
            managed_stop.EXPECTED_PLACEMENT_ENV: placement,
        }

    @staticmethod
    def _parse_environment(text: str) -> dict[str, str]:
        """Read systemd `KEY=value` assignments; never log a value."""
        from . import env_compat

        return env_compat.service_file_settings(text)

    @staticmethod
    async def _interpreter_probe(
        interpreter: str, code: str, *, env: dict[str, str] | None = None, timeout: float = COLD_RELEASE_PROBE_SECONDS,
        stop_tree: bool = False,
    ) -> bytes | None:
        probe = await asyncio.create_subprocess_exec(
            interpreter, "-I", "-c", code,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            **({"env": env} if env is not None else {}),
        )
        try:
            output, _ = await asyncio.wait_for(probe.communicate(), timeout)
        except BaseException as error:
            if stop_tree:
                await stop_owned_process(probe, timeout=5, kill_after=1, reap_group=True)
            elif probe.returncode is None:
                probe.kill()
                await probe.wait()
            if isinstance(error, TimeoutError):
                raise TargetProbeTimeout(timeout) from error
            raise
        return output if probe.returncode == 0 else None

    async def inspect(self, target: dict[str, Any]) -> dict[str, Any]:
        self._verified_state_compatibility = None
        from .install_info import distribution_probe
        from .service_upgrade import _STATE_DECLARATIONS_PROBE

        if not isinstance(target, dict) or not {"python", "version"} <= set(target):
            raise ValueError("target must identify an interpreter and exact release")
        if set(target) - {"python", "version", "state_descriptors", "stop_reservation_protocol"}:
            raise ValueError("target carries fields the managed protocol does not define")
        # A previous inspection can have recorded this field. Probe the actual
        # interpreter again before using it as authority for the stop protocol.
        interpreter, version = target["python"], target["version"]
        if (
            not isinstance(interpreter, str)
            or not Path(interpreter).is_absolute()
            or not os.access(interpreter, os.X_OK)
            or not isinstance(version, str)
            or not version
            or len(version) > 80
        ):
            raise ValueError("invalid target interpreter or version")
        # The probe also reports what this release can do and what its state
        # descriptors are, so the supervisor never has to run the migrator to
        # learn whether the target declares a migration.
        code = (
            "import json\n"
            # Release boundary: the target probe runs under the target release's interpreter, which rollback makes an earlier release; the D5 removal review flips it.
            "from exomem.service_manager import WORKER_PROTOCOL\n"
            "try:\n"
            "    from exomem.managed_stop import PROTOCOL as stop_reservation_protocol\n"
            "except ModuleNotFoundError as error:\n"
            "    if error.name != 'exomem.managed_stop':\n"
            "        raise\n"
            "    stop_reservation_protocol = None\n"
            "try:\n"
            "    from exomem.service_standby import STANDBY_ENV as _s\n"
            "    standby = True\n"
            "except Exception:\n"
            "    standby = False\n"
            # The newest collection store schema the target reads; a release without the store has none.
            "try:\n"
            "    from exomem.collection_store.schema import SCHEMA_VERSION as store_schema\n"
            "except Exception:\n"
            "    store_schema = None\n"
            + _STATE_DECLARATIONS_PROBE
            # The lifecycle formats the target's worker accepts as launch arguments; a release
            # before the argument accepts none, so its command must never carry one.
            + "try:\n"
            + "    from exomem.artifact_lifecycle import LIFECYCLE_IDS as _lifecycle_ids\n"
            + "    lifecycle_formats = sorted(_lifecycle_ids)\n"
            + "except ImportError:\n"
            + "    lifecycle_formats = []\n"
            # The target's verdict on this vault's state, computed by the target's own
            # release: the supervisor never interprets format ids itself, so a launcher
            # that predates a recorded format still starts the worker that wrote it.
            + "try:\n"
            + "    import os as _os\n"
            + "    from exomem.service_manager import vault_state_verdict as _verdict\n"
            + "    _vault = _os.environ.get('EVERMATTER_VAULT_PATH', '')\n"
            + "    state_verdict = _verdict(_vault) if _vault else None\n"
            + "except Exception:\n"
            + "    state_verdict = None\n"
            + distribution_probe("_installed")
            + 'print(json.dumps({"version":_installed,"protocol":WORKER_PROTOCOL,'
            '"standby":standby,"state_descriptors":descriptors,'
            '"supported_state_compatibility":compatibility,"store_schema":store_schema,'
            '"offline_migrations":migrations,"state_verdict":state_verdict,'
            '"lifecycle_formats":lifecycle_formats,"stop_reservation_protocol":stop_reservation_protocol}))'
        )
        output = await self._interpreter_probe(interpreter, code, env=self._transition_environment)
        if output is None or len(output) > 4096:
            raise ValueError("target cannot run the managed worker protocol")
        actual = json.loads(output)
        if not isinstance(actual, dict) or actual.get("version") != version:
            raise ValueError("target version differs")
        if actual.get("protocol") != WORKER_PROTOCOL:
            raise ValueError("target managed worker protocol differs")
        descriptors = actual.get("state_descriptors")
        if not isinstance(descriptors, list) or not all(
            isinstance(entry, str) and entry for entry in descriptors
        ):
            raise ValueError("target did not declare its state descriptors")
        declared = target.get("state_descriptors")
        if declared is not None and list(declared) != descriptors:
            raise ValueError("staged state-migration declaration does not match the target")
        compatibility = actual.get("supported_state_compatibility", [])
        if not isinstance(compatibility, list) or not all(
            isinstance(entry, str) and entry for entry in compatibility
        ):
            raise ValueError("target did not declare its state compatibility")
        store_schema = actual.get("store_schema")
        if store_schema is not None and (type(store_schema) is not int or store_schema < 0):
            raise ValueError("target did not declare its collection store schema")
        # None: the target's probe of its own declaration raised (recorded, not refused).
        migrations = actual.get("offline_migrations", [])
        if migrations is not None and (not isinstance(migrations, list) or not all(
            isinstance(entry, str) and entry for entry in migrations
        )):
            raise ValueError("target did not declare its offline migrations")
        verdict = actual.get("state_verdict")
        if not (
            isinstance(verdict, dict)
            and verdict.get("verdict") in {"serve", "migrate", "refuse"}  # nosemgrep: ep-word-membership -- the verdict token set is fixed by the worker probe protocol
            and isinstance(verdict.get("reason"), str)
        ):
            # A target that predates the verdict probe, or whose report is not a
            # verdict, leaves the supervisor's own read as the fallback.
            verdict = None
        self.standby_capable = actual.get("standby") is True
        formats = actual.get("lifecycle_formats")
        # Kept per exact release: a restart of an older active worker must not inherit a newer target's.
        self._lifecycle_formats[(interpreter, version)] = (
            frozenset(formats)
            if isinstance(formats, list) and all(isinstance(entry, str) and entry for entry in formats)
            else frozenset()
        )
        self._verified_state_compatibility = (
            (interpreter, version, tuple(descriptors)),
            frozenset(compatibility),
            store_schema,
            None if migrations is None else frozenset(migrations),
            verdict,
        )
        stop_protocol = actual.get("stop_reservation_protocol")
        if stop_protocol is not None and (type(stop_protocol) is not int or stop_protocol < 1):
            raise ValueError("target stop reservation protocol is invalid")
        return {
            "python": interpreter,
            "version": version,
            "state_descriptors": descriptors,
            **({"stop_reservation_protocol": stop_protocol} if stop_protocol is not None else {}),
        }

    async def _spawn(
        self,
        command: list[str],
        *,
        standby: bool = False,
        environment: dict[str, str] | None = None,
        stdout: int | None = None,
        stderr: int | None = None,
    ) -> None:
        """Start one owned child; ``environment`` is overlaid for that child alone."""
        occupied = self.standby if standby else self.child
        if occupied is not None:
            raise RuntimeError("previous owned process exit has not been proven")
        if standby:
            # The childless candidate warms while the serving tree remains live.
            if not self.pid:
                raise RuntimeError("standby requires a live serving worker")
        elif _descendants(ignore_sessions=self._standby_session(), outside=self.outside_worker):
            raise RuntimeError("previous owned process exit has not been proven")
        inherited = self._owned_child_environment(environment)
        pending = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *command,
                start_new_session=True,
                env=inherited,
                stdout=stdout,
                stderr=stderr,
            )
        )
        try:
            spawned = await asyncio.shield(pending)
        except asyncio.CancelledError:
            # Retain ownership even if cancellation arrives between fork and
            # subprocess construction. The failure path must stop this tree.
            spawned = await asyncio.shield(pending)
            if standby:
                self.standby = spawned
            else:
                self.child = spawned
            raise
        if standby:
            self.standby = spawned
        else:
            self.child = spawned

    async def stop(self, timeout: float, *, kill_after: float | None = None) -> None:
        """Stop the serving tree; only the upgrade's stopping step passes ``kill_after``."""
        ignore = self._standby_session()
        if self.child is not None:
            await stop_owned_process(
                self.child, timeout=timeout, include_adopted=True, ignore_sessions=ignore,
                kill_after=kill_after, outside=self.outside_worker,
            )
            self.child = None
            self._release_migrator_output()
        elif _descendants(ignore_sessions=ignore, outside=self.outside_worker):
            raise RuntimeError("untracked owned children require a service-manager cleanup")
        if self.client is not None:
            await self.client.aclose()
            self.client = None
        remove_stale_socket(self.socket_path)

    def cancellation_cleanup_required(self, target: dict[str, Any]) -> bool:
        """Permit current-runtime preparation only for the temporary cancellation format."""
        from . import state_migration
        from .collection_store.authority import required_state_compatibility_ids
        from .governance import raw_protection

        verified = self._verified_for(target)
        vault = self._vault_setting()
        if verified is None or not vault:
            return False
        root = Path(vault)
        recorded = state_migration.recorded_descriptor_ids(root) or ()
        cancellation = state_migration.HELD_UPLOAD_CANCELLATION_COMPATIBILITY_ID
        _, optional = state_migration.partition_state_descriptor_ids(recorded)
        # Only a recorded format the target lacks needs cleanup; every other upgrade skips the store reads.
        if cancellation not in optional or cancellation in verified[1]:
            return False
        required = optional | required_state_compatibility_ids(root) | raw_protection.required_compatibility(root)
        missing = required - verified[1]
        if missing != {cancellation}:
            raise ValueError("candidate lacks other required state formats")
        _require_store_schema(root, verified[2])
        return True

    async def cleanup_cancellations(self, active: dict[str, Any], timeout: float) -> None:
        """Run the active release's cleanup after owned-worker exit, before target admission."""
        deadline = Deadline(timeout)
        command = self._migration_command(
            active,
            "--migrate-state", "--offline", "--cleanup-held-upload-cancellations",
            "--deadline-monotonic", str(time.monotonic() + timeout), "--json",
        )
        await self._spawn(command)
        await asyncio.wait_for(self.child.wait(), deadline.remaining(timeout))
        if self.child.returncode != 0:
            raise RuntimeError("current-runtime held-upload cleanup remains incomplete")
        await self.stop(timeout=deadline.remaining(STOP_ALLOWANCE_SECONDS))

    async def migrate(self, target: dict[str, Any], timeout: float) -> None:
        deadline = Deadline(timeout)
        command = self._migration_command(target, "--migrate-state", "--offline", "--json")
        vault = Path(self._vault_setting())
        environment = None
        collections = (self.collections_migration or {}).get("state") == "requested"
        if collections:
            # Read again now: the file may have changed since the declaration was checked.
            token, problem = self._operator_credential()
            # Absolute, on CLOCK_MONOTONIC, which Linux shares between processes: the
            # child's interpreter start counts against it instead of the finishing reserve.
            publish_by = time.monotonic() + timeout - MIGRATION_FINISH_SECONDS
            if problem is None and publish_by <= time.monotonic():
                problem = "no migration budget left"
            if problem is not None:
                self.collections_migration = {"state": "skipped", "reason": problem}
                collections = False
            else:
                # The child abandons what it has not sealed by then, so this wait never
                # ends in a killed migrator that left a migration half done.
                command += ["--migrate-collections", "--deadline-monotonic", f"{publish_by:.3f}"]
                environment = {OPERATOR_TOKEN_ENV: token}
        before = None
        if collections and not self._state_migration_declared:
            from .collection_store import handoff_state

            try:
                before = handoff_state.left(vault)
            except Exception as error:  # noqa: BLE001 - without it a timed-out migrator fails the upgrade, as before
                log.warning("collection store state before the migrator could not be read (%s)", type(error).__name__)
        # A private unlinked file, not a pipe: a pipe could fill before the child exits, and a
        # descendant holding it open would keep its end from ever arriving. It is read only
        # once the child is gone, here or by the stop that follows a timed-out wait, so the
        # journal keeps what a migrator wrote until it was stopped. A failure here leaves the
        # service stopped, and the journal is the only place that names its cause.
        self._migrator_output = tempfile.TemporaryFile() if collections else None
        try:
            await self._spawn(command, environment=environment, stdout=self._migrator_output)
            await asyncio.wait_for(self.child.wait(), deadline.remaining(timeout))
        except TimeoutError:
            if before is None:
                # A state migration may be what the wait cut short, and nothing here can read
                # how far it got, so the upgrade fails into recovery.
                if collections:
                    self.collections_migration = {"state": "ran", "outcome": MIGRATOR_TIMED_OUT}
                raise
            await self._settle_stopped_migrator(vault, before)
            return
        except BaseException:
            self._release_migrator_output()
            raise
        if collections:
            self.collections_migration = {
                "state": "ran", **_migrator_outcome(self._release_migrator_output()),
            }
        if self.child.returncode != 0:
            raise RuntimeError("offline target preparation failed")
        # A completed migrator is not proof its children have stopped.
        await self.stop(timeout=deadline.remaining(timeout))

    async def store_default_plan(self, target: dict[str, Any]) -> dict[str, Any]:
        """Read the target release's upfront downtime estimate, or its refusal, without changing the vault.

        The verified worker keeps running meanwhile, so whatever would refuse the move refuses here, before a stop.
        """
        self._planned_store_operator_token = None
        token, problem = self._operator_credential()
        code = (
            "import json\n"
            f"problem = {problem!r}\n"
            # Release boundary: the estimate comes from the target release under the managed placement.
            "from exomem.server_runtime import resolve_managed_placement\n"
            "from exomem.vault_store import default_migration as move\n"
            "from exomem.writer_lease import configured_schema_fence_operator_client\n"
            "class CredentialRefused(RuntimeError): pass\n"
            "try:\n"
            "    root = resolve_managed_placement()[0]\n"
            "    held = move.in_store(root)\n"
            "except Exception:\n"
            "    plan = {'unread': 'the store records could not be read'}\n"
            "else:\n"
            "    try:\n"
            "        operator = None\n"
            # A vault in the store needs no credential, and the owner's choice counts before a missing one.
            "        if not held['pages']:\n"
            "            move.refuse_against_the_owner(root)\n"
            "            if problem:\n"
            "                raise CredentialRefused\n"
            "            operator = configured_schema_fence_operator_client()\n"
            "        plan = move.downtime_estimate(root)\n"
            # Older targets keep their own preflight. The target that can prove the move checks its exact route.
            "        probe = getattr(operator, 'probe_collection_store_fence_move', None)\n"
            "        if probe is not None:\n"
            "            probe()\n"
            "    except CredentialRefused:\n"
            "        plan = {'refused': problem}\n"
            "    except Exception as error:\n"
            "        describe = getattr(move, 'journal_refusal', None)\n"
            "        reason = describe(error) if describe else 'run the move preflight in a private terminal for details'\n"
            "        plan = {'refused': reason}\n"
            "    plan['in_store'] = held\n"
            "print(json.dumps(plan))"
        )
        environment = {**(self._transition_environment or os.environ), **({OPERATOR_TOKEN_ENV: token} if token else {})}
        output = await self._interpreter_probe(
            target["python"], code, env=environment, timeout=STORE_PLAN_SECONDS, stop_tree=True,
        )
        if output is None:
            raise RuntimeError("its interpreter failed")
        try:
            plan = json.loads(output)
            if "unread" in plan:
                raise RuntimeError(plan["unread"])
            if "refused" in plan:
                raise StoreMoveRefused(plan["refused"], plan.get("in_store"))
            seconds = plan["downtime"]["expected_seconds"]
        except (TypeError, ValueError, KeyError) as error:
            raise RuntimeError("the target reported no store migration downtime estimate") from error
        if not isinstance(seconds, (int, float)) or seconds < 0:
            raise RuntimeError("the target reported an invalid store migration downtime estimate")
        if not plan.get("store_mode"):
            self._planned_store_operator_token = token
        return plan

    async def store_default_outcome(self, target: dict[str, Any]) -> dict[str, Any]:
        """What the vault's records say is in the store, read by the target release while no migrator runs."""
        code = (
            "import json\n"
            # Release boundary: the target release reads the records that its own migrator wrote.
            "from exomem.server_runtime import resolve_managed_placement\n"
            "from exomem.vault_store.default_migration import in_store\n"
            "print(json.dumps(in_store(resolve_managed_placement()[0])))"
        )
        output = await self._interpreter_probe(target["python"], code, env=self._transition_environment, timeout=60)
        if output is None:
            raise RuntimeError("the target could not read the vault's records")
        return json.loads(output)

    async def migrate_store_default(self, target: dict[str, Any], timeout: float) -> dict[str, Any]:
        """Run the backup-first store migration under the verified target, outside the handoff migrator."""
        deadline = Deadline(timeout)
        token, self._planned_store_operator_token = self._planned_store_operator_token, None
        if token is None:
            token, problem = self._operator_credential()
            if problem is not None:
                raise StoreMoveFailed(problem, refused=True)
        command = self._migration_command(
            target, "--migrate-state", "--offline", "--migrate-store-default", "--json"
        )
        output = tempfile.TemporaryFile()
        try:
            # Only the rendered refusal goes to the journal. Libraries and older targets can write names to stderr.
            await self._spawn(
                command, environment={OPERATOR_TOKEN_ENV: token}, stdout=output, stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(self.child.wait(), deadline.remaining(timeout))
            except TimeoutError as error:
                # Never restart the verified worker beside a migrator that may still own the lease.
                await self.stop(timeout=5)
                raise StoreMoveFailed("default vault-store migration timed out") from error
            except BaseException:
                await self.stop(timeout=5)
                raise
            output.seek(0)
            payload = output.read().decode("utf-8", errors="replace")
        finally:
            output.close()
        try:
            envelope = json.loads(payload)
        except (TypeError, ValueError):
            envelope = {}
        if not isinstance(envelope, dict):
            envelope = {}
        failure = envelope.get("error")
        data = envelope.get("data")
        returncode = self.child.returncode if self.child is not None else None
        # A completed migrator is not proof its children have stopped, whichever way it exited.
        await self.stop(timeout=deadline.remaining(timeout))
        if returncode != 0:
            from .vault_store.migrate import PRIVATE_MOVE_PREFLIGHT

            message = failure.get("message") if isinstance(failure, dict) else None
            refused = isinstance(message, str)
            if refused and failure.get("journal_safe") is True:
                raise StoreMoveFailed(message, refused=True)
            raise StoreMoveFailed(f"Default vault-store migration failed. {PRIVATE_MOVE_PREFLIGHT}", refused=refused)
        result = data.get("vault_store") if isinstance(data, dict) else None
        if not isinstance(result, dict) or not result.get("status"):
            raise StoreMoveFailed("default vault-store migration reported no result")
        return result

    async def _settle_stopped_migrator(self, vault: Path, before: Any) -> None:
        """Classify a collections migrator this wait stopped by what it left, as it classifies itself.

        A cutover that published its store finishes once begun, and on a large store that
        can outlast the finishing reserve. Failing the upgrade then would make every resume
        repeat it. So a stopped migrator settles like any other: a pending store is served
        until a rerun, the next handoff or the owner's apply finishes it; nothing published
        completes in file mode; only a store set aside or unreadable fails the upgrade.
        """
        from .collection_store import handoff_state

        # The failure path's stop bound; an exit it cannot prove still fails the upgrade.
        await self.stop(timeout=5)
        found = handoff_state.published(before, handoff_state.left(vault)) or handoff_state.ABANDONED
        self.collections_migration = {"state": "ran", "outcome": found, "code": MIGRATOR_TIMED_OUT}
        if found == handoff_state.UNSAFE:
            raise RuntimeError("stopped migrator left the collection store unsafe to serve")

    async def rerun_pending_collections(self, target: dict[str, Any]) -> None:
        """Run the migrator once more when its collections step left a published store pending.

        Read from the store, not from the migrator's report. The migrator that failed keeps
        its unadmitted lease until the lease expires, so the rerun first waits out the
        service's lease TTL (`EVERMATTER_WRITER_LEASE_TTL`). One rerun and no more: each attempt
        costs a lease TTL of downtime, and a fault that persists does not clear on a second
        try. A store still pending after it is served, read-only behind a cut fence or in
        file mode before the cut, until the next handoff or the owner's apply finishes it,
        so this never fails the upgrade by itself.
        """
        note = self.collections_migration
        if not isinstance(note, dict) or note.get("state") != "ran":
            return
        if not _collections_migration_pending(Path(self._vault_setting())):
            return
        first = {name: note[name] for name in ("outcome", "code") if name in note}
        from .writer_lease import LeaseConfig

        try:
            ttl = LeaseConfig.from_env(self._transition_environment or self._spawn_environment() or os.environ).ttl_seconds
        except ValueError:
            self.collections_migration = {**note, "rerun_skipped": "lease configuration unreadable"}
            return
        await asyncio.sleep(ttl)
        self.collections_migration = {"state": "requested"}
        try:
            await self.migrate(target, timeout=MIGRATION_SECONDS)
        finally:
            rerun = self.collections_migration or {}
            if rerun.get("state") == "skipped":
                self.collections_migration = {**note, "rerun_skipped": rerun.get("reason")}
            else:
                self.collections_migration = {**rerun, "first_attempt": first}

    def _release_migrator_output(self) -> bytes:
        """Pass the exited migrator's output on to the journal and close it; its bounded tail."""
        output, self._migrator_output = getattr(self, "_migrator_output", None), None
        if output is None:
            return b""
        with output:
            return _pass_through(output)

    async def start(self, target: dict[str, Any], timeout: float):
        import httpx

        deadline = Deadline(timeout)
        # The record always names something: a replacement that never answered
        # its readiness probe is a fact an operator needs, not an absent field.
        self.replacement_waiting = "unreachable"
        remove_stale_socket(self.socket_path)
        await self._spawn(
            self._worker_command(target, self.socket_path, standby=False)
        )
        self.client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(self.socket_path), retries=0),
            base_url="http://localhost",
            trust_env=False,
            follow_redirects=False,
            timeout=None,
        )
        while True:
            if self.child.returncode is not None:
                raise RuntimeError("candidate worker exited before readiness")
            try:
                async with asyncio.timeout(deadline.remaining(2)):
                    health = await self.client.get("/health")
                    ready = await self.client.get("/health/ready")
                if health.status_code == 200 and health.json().get("version") != target["version"]:
                    raise RuntimeError("candidate is serving a different release")
                if (
                    health.status_code == 200
                    and ready.status_code == 200
                    and ready.json().get("status") == "ready"
                ):
                    if self._legacy_placement(target) is not None:
                        async with asyncio.timeout(deadline.remaining(2)):
                            await self._require_owned_socket(self.socket_path, self.child)
                    self.replacement_waiting = None
                    return self.client
                self._note_replacement_waiting(ready)
            except (httpx.HTTPError, TimeoutError):
                pass
            await asyncio.sleep(min(0.1, deadline.remaining(0.1)))


    def _worker_command(self, target: dict[str, Any], socket_path: Path, *, standby: bool):
        command = [
            # Release boundary: the worker starts under the target release's interpreter; the D5 removal review flips it.
            *self._child_entrypoint(target, "exomem.service_manager"),
            "worker",
            "--socket",
            str(socket_path),
            "--host",
            self.host,
            "--port",
            str(self.port),
        ]
        if standby:
            command.append("--standby")
        accepted = self._lifecycle_formats.get((target["python"], target["version"]), frozenset())
        for format_id in sorted(set(lifecycle_state_compatibility_ids()) & accepted):
            command.extend(["--lifecycle-state-compatibility", format_id])
        return command

    @staticmethod
    async def _require_owned_socket(path: Path, process: asyncio.subprocess.Process) -> None:
        """The guarded legacy process must own the socket where it reported readiness."""
        import socket
        import struct

        _, writer = await asyncio.open_unix_connection(path)
        try:
            peer = writer.get_extra_info("socket")
            pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if pid != process.pid or uid != os.getuid() or process.returncode is not None:
                raise RuntimeError("legacy worker readiness came from a different process")
        finally:
            writer.close()
            await writer.wait_closed()

    async def _probe(self, client: Any, target: dict[str, Any]) -> dict[str, Any]:
        """Read one worker's liveness and readiness pair."""
        health = await client.get("/health")
        ready = await client.get("/health/ready")
        if health.status_code == 200 and health.json().get("version") != target["version"]:
            raise RuntimeError("candidate is serving a different release")
        if health.status_code != 200 or ready.status_code not in {200, 503}:
            return {}
        payload = ready.json()
        return payload if isinstance(payload, dict) else {}

    def _verified_for(self, target: dict[str, Any]):
        """The verified probe of exactly this target, or None."""
        verified = self._verified_state_compatibility
        key = (
            target.get("python"), target.get("version"), tuple(target.get("state_descriptors") or ())
        )
        return verified if verified is not None and verified[0] == key else None

    def migration_required(self, target: dict[str, Any]) -> tuple[bool, str]:
        """Whether the staged target declares a state migration for this vault.

        The existing vault marker and recorded optional formats must first be
        supported by the verified target. A manifest that is not complete
        needs a migration, and so does a target whose descriptor set differs
        from the one the manifest was published with. Nothing here runs the
        migrator to find out (`seamless-managed-worker-handoff` D8).

        A target whose own migrator declares the collections migration also runs
        the migrator while this vault holds the standby's pre-import, if the
        protected operator file is usable (`move-structured-collections-to-sqlite`
        §10, D1). That decision is kept in ``collections_migration`` for the
        migrator and the handoff record, apart from this answer: promotion re-runs
        the whole source proof only after a state migration. A target that
        declares no such migration gets exactly the record it got before.
        """
        migrate, reason = self._state_migration_required(target)
        self._state_migration_declared = migrate
        self.collections_migration = None
        declared = self._collections_declared(target)
        if declared == "probe_failed":
            # The target's own probe raised, which is not the same fact as declaring nothing.
            self.collections_migration = {"state": "skipped", "reason": "target migration probe failed"}
        elif declared == "declared":
            from .collection_store import connection

            vault = Path(self._vault_setting())
            _, problem = self._operator_credential()
            if problem is None and not (
                connection.migration_staging_directories(vault) or _collections_migration_pending(vault)
            ):
                problem = "nothing staged"
            self.collections_migration = (
                {"state": "requested"} if problem is None else {"state": "skipped", "reason": problem}
            )
        return migrate, reason

    def vault_store_default_declared(self, target: dict[str, Any]) -> bool:
        """Whether the verified target declares the default store-mode migration."""
        verified = self._verified_for(target)
        if verified is None or verified[3] is None:
            return False
        from .collection_store import capability

        return capability.VAULT_STORE_DEFAULT_V1 in verified[3]

    def vault_store_first_start_declared(self, target: dict[str, Any]) -> bool:
        """Whether the verified target migrates a file-mode vault before its first serve."""
        verified = self._verified_for(target)
        if verified is None or verified[3] is None:
            return False
        from .collection_store import capability

        return capability.VAULT_STORE_FIRST_START_V1 in verified[3]

    def uses_store_catalogue(self) -> bool:
        """Whether the bound vault takes its retrieval input from the canonical store."""
        from . import find_corpus

        vault = Path(self._vault_setting())
        if not vault.is_absolute():
            return False
        try:
            return find_corpus.store_serves(vault)
        except (OSError, RuntimeError, sqlite3.Error):
            return False

    def _collections_declared(self, target: dict[str, Any]) -> str:
        """"declared", "none" or "probe_failed": what the verified target says of the collections step."""
        vault = self._vault_setting()
        verified = self._verified_for(target)
        if verified is None or not vault or not Path(vault).is_absolute():
            return "none"
        if verified[3] is None:
            return "probe_failed"
        from .collection_store import capability

        return "declared" if capability.COLLECTIONS_MIGRATE_V1 in verified[3] else "none"

    def standby_environment(self, target: dict[str, Any]) -> dict[str, str]:
        """What the standby's environment adds: whether this handoff could run the collections step.

        Set either way, so an inherited value never decides it. It carries no credential.
        """
        possible = self._collections_declared(target) == "declared" and self._operator_credential()[1] is None
        return {STANDBY_COLLECTIONS_ENV: "1" if possible else "0"}

    def _state_migration_required(self, target: dict[str, Any]) -> tuple[bool, str]:
        """`migration_required` for the vault's machine-local state families alone.

        The verdict is the target's own, reported under its interpreter by
        ``vault_state_verdict``: the supervisor never interprets optional format
        ids itself, so a launcher that predates a recorded format still starts
        the worker that wrote it. The launcher's own read remains only as the
        fallback for a target that cannot report.
        """
        vault = self._vault_setting()
        if not vault or not Path(vault).is_absolute():
            return True, "vault binding unavailable"
        verified = self._verified_for(target)
        if verified is not None and verified[4] is not None:
            verdict = verified[4]
            if verdict["verdict"] == "refuse":
                raise ValueError(
                    "candidate does not support required state compatibility: "
                    + verdict["reason"]
                )
            return verdict["verdict"] == "migrate", verdict["reason"]
        from . import state_migration
        from .collection_store.authority import required_state_compatibility_ids
        from .governance import raw_protection

        try:
            required = required_state_compatibility_ids(Path(vault))
            required |= raw_protection.required_compatibility(Path(vault))
            recorded = state_migration.recorded_descriptor_ids(Path(vault))
            physical, optional = state_migration.partition_state_descriptor_ids(recorded or ())
            required |= optional
        except state_migration.StateMigrationManifestError:
            # The launcher's own catalog predates the state, or the manifest is
            # unreadable: the migrator and the worker's own gate, both running
            # under the target's interpreter, decide instead.
            return True, "state manifest unreadable by supervisor"
        supported = verified[1] if verified is not None else frozenset()
        if required - supported:
            raise ValueError("candidate does not support required state compatibility")
        try:
            _require_store_schema(Path(vault), verified[2] if verified is not None else None)
        except state_migration.StateMigrationManifestError:
            return True, "state manifest unreadable by supervisor"
        if recorded is None:
            return True, "state manifest records no descriptor set"
        declared = target.get("state_descriptors")
        if not declared:
            return True, "target declares no descriptor set"
        try:
            complete = state_migration.migration_completed(Path(vault))
        except Exception:  # noqa: BLE001 - an unreadable manifest is the migrator's problem
            return True, "state manifest unreadable"
        if not complete:
            return True, "state manifest in-progress"
        if set(declared) != physical:
            return True, "descriptors_changed"
        return False, "declared_none"

    async def start_standby(self, target: dict[str, Any], timeout: float):
        """Warm a candidate beside the serving worker until it is cutover-ready.

        The standby binds its own socket and owns nothing: it takes no writer
        lease, publishes nothing and schedules no work until promotion. This
        never signals, pauses or inspects the worker that is serving.
        """
        import httpx

        if not self.standby_capable:
            raise RuntimeError("target release cannot run as a standby")
        deadline = Deadline(timeout)
        # The record always names something: a candidate that never answered its
        # readiness probe is a fact an operator needs, not an absent field.
        self.standby_waiting = "unreachable"
        self._legacy_standby_placement = None
        placement = self._legacy_placement(target)
        remove_stale_socket(self.standby_socket)
        await self._spawn(
            self._worker_command(target, self.standby_socket, standby=True),
            standby=True,
            environment=self.standby_environment(target),
        )
        self.standby_client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(self.standby_socket), retries=0),
            base_url="http://localhost",
            trust_env=False,
            follow_redirects=False,
            timeout=None,
        )
        while True:
            if self.standby.returncode is not None:
                raise RuntimeError("standby worker exited before cutover readiness")
            try:
                async with asyncio.timeout(deadline.remaining(2)):
                    payload = await self._probe(self.standby_client, target)
                cutover = payload.get("cutover") or {}
                components = cutover.get("components") or {}
                waiting = [name for name, state in components.items() if state != "ready"]
                if waiting:
                    self.standby_waiting = waiting[0]
                if cutover.get("cutover_ready") is True:
                    if placement is not None:
                        async with asyncio.timeout(deadline.remaining(2)):
                            await self._require_owned_socket(self.standby_socket, self.standby)
                        self._legacy_standby_placement = (
                            self.standby, target["python"], target["version"], placement,
                        )
                    self.standby_waiting = None
                    return self.standby_client
            except (httpx.HTTPError, TimeoutError, ValueError):
                pass
            await asyncio.sleep(min(0.1, deadline.remaining(0.1)))

    @property
    def standby_pid(self) -> int:
        return self.standby.pid if self.standby is not None and self.standby.returncode is None else 0

    @property
    def standby_alive(self) -> bool:
        """Whether a standby process is still running; it owns no state before promotion."""
        return bool(self.standby_pid)

    def legacy_standby_matches(self, target: dict[str, Any], expected: str) -> bool:
        proof = self._legacy_standby_placement
        return (
            self.standby_alive and proof is not None and proof[0] is self.standby
            and proof[1:] == (target["python"], target["version"], expected)
        )

    async def retained_standby(
        self, target: dict[str, Any], timeout: float = 5.0
    ) -> tuple[Any, str | None]:
        """The standby a failed attempt kept, while it still reports cutover readiness.

        Returns its client, or None and the reason it cannot be promoted. Returns
        None and None when no standby was retained.
        """
        import httpx

        if self.standby is None:
            return None, None
        if self.standby.returncode is not None:
            return None, "exited"
        if self.standby_client is None:
            return None, "unreachable"
        try:
            async with asyncio.timeout(timeout):
                payload = await self._probe(self.standby_client, target)
                if (payload.get("cutover") or {}).get("cutover_ready") is not True:
                    return None, "not cutover-ready"
                placement = self._legacy_placement(target)
                if placement is not None:
                    if not self.legacy_standby_matches(target, placement):
                        return None, "placement unproven"
                    try:
                        await self._require_owned_socket(self.standby_socket, self.standby)
                    except (OSError, RuntimeError):
                        return None, "socket owner unproven"
        except (httpx.HTTPError, TimeoutError, ValueError):
            return None, "unreachable"
        except RuntimeError:
            # `_probe` raises this only for a standby serving another release.
            return None, "different release"
        return self.standby_client, None

    async def discard_standby(self, timeout: float = 10) -> None:
        """Stop the candidate's tree without touching the serving worker's."""
        if self.standby is not None:
            # Standby cannot own descendants; adopted children belong to serving work.
            await stop_owned_process(
                self.standby,
                timeout=timeout,
                include_adopted=False,
            )
            self.standby = None
        if self.standby_client is not None:
            await self.standby_client.aclose()
            self.standby_client = None
        self._legacy_standby_placement = None
        remove_stale_socket(self.standby_socket)

    def _adopt_replacement(self) -> None:
        """Track the replacement tree for cleanup before it can activate."""
        if self.standby is None:
            return
        self.child, self.standby = self.standby, None
        self.client, self.standby_client = self.standby_client, None
        self._legacy_standby_placement = None
        self.socket_path, self.standby_socket = self.standby_socket, self.socket_path
        self.standby_waiting = None

    async def promote_standby(self, *, migrated: bool, timeout: float):
        """Hand state ownership to the warmed candidate and serve from it.

        Called only after the previous worker and its descendants have provably
        exited and after the migrator has run or been recorded as skipped.
        """
        import httpx

        if self.standby is None or self.standby_client is None:
            raise RuntimeError("no standby worker to promote")
        if self.child is not None or _descendants(
            ignore_sessions=self._standby_session(), outside=self.outside_worker
        ):
            raise RuntimeError("previous owned process exit has not been proven")
        # A promotion request can activate before its reply; cleanup must own the tree.
        self._adopt_replacement()
        deadline = Deadline(timeout)
        # A migrated promotion re-runs the whole source proof inside this POST
        # -- seconds on a large vault, and it grows with the corpus -- so the
        # call gets the cold-start budget this method is handed rather than a
        # fixed ten seconds. Capping it lower would time out the request while
        # the promotion it asked for was still running, and discard a standby
        # that was about to succeed. Without a migration the POST acquires
        # ownership and, when the snapshot moved, runs a re-proof the standby
        # bounds by a share of this cap, so it keeps a fixed cap that still
        # surfaces an unresponsive candidate; the readiness wait below gets the
        # whole budget either way.
        promote_budget = deadline.remaining(timeout if migrated else PROMOTE_REQUEST_SECONDS)
        async with asyncio.timeout(promote_budget):
            # The standby bounds its re-proof by a share of this budget, so it
            # ends well before the request times out and discards the standby.
            response = await self.client.post(
                "/control/promote",
                json={"migrated": bool(migrated), "request_seconds": promote_budget},
            )
        if response.status_code != 200:
            raise RuntimeError("standby refused promotion")
        # Ownership has already changed hands. Record that before waiting on
        # readiness so an exhausted wait cannot lose the fact that it happened.
        try:
            record = response.json()
            self.promotion_record = record
            self.replacement_waiting = "unreachable"
            while True:
                if self.child.returncode is not None:
                    raise RuntimeError("promoted worker exited before readiness")
                try:
                    async with asyncio.timeout(deadline.remaining(2)):
                        health = await self.client.get("/health")
                        ready = await self.client.get("/health/ready")
                    if (
                        health.status_code == 200
                        and ready.status_code == 200
                        and ready.json().get("status") == "ready"
                    ):
                        self.replacement_waiting = None
                        break
                    self._note_replacement_waiting(ready)
                except (httpx.HTTPError, TimeoutError, ValueError):
                    pass
                await asyncio.sleep(min(0.1, deadline.remaining(0.1)))
        except TimeoutError:
            # The promotion itself was accepted, so this process already holds
            # the writer lease: it is the serving worker that has not answered
            # yet, not a candidate to throw away.
            raise RuntimeError(
                "promotion was accepted but the worker did not report readiness "
                "inside the cold-start budget"
            ) from None
        return self.client, record


async def control_server(path: Path, supervisor: Supervisor) -> asyncio.Server:
    """Serve a bounded local-only JSON protocol; no public ASGI control route."""
    import socket
    import struct

    remove_stale_socket(path)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            peer = writer.get_extra_info("socket")
            _, uid, _ = struct.unpack(
                "3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
            if uid != os.getuid():
                raise ValueError("control peer is not the service owner")
            line = await asyncio.wait_for(reader.readline(), 5)
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("invalid control request")
            command = request.get("command")
            if command == "status":
                result = supervisor.status()
            elif command in {"upgrade", "resume"}:
                if supervisor.transition_task is not None and not supervisor.transition_task.done():
                    result = {"ok": False, "error": "an upgrade is already in progress"}
                else:
                    # A standby warm is minutes long, so the transition is
                    # acknowledged rather than awaited: holding the control
                    # connection open for it turns any client read timeout into
                    # a false failure while promotion proceeds regardless. The
                    # client polls `status` for the outcome.
                    transition = uuid.uuid4().hex
                    supervisor.transition_id = transition
                    supervisor.last_transition = None
                    task = asyncio.create_task(
                        supervisor.upgrade(
                            request.get("target"),
                            resume=command == "resume",
                            lifecycle_state_compatibility=request.get("lifecycle_state_compatibility"),
                            decline_store_migration=bool(request.get("decline_store_migration")),
                        )
                    )

                    def _record(finished: asyncio.Task, identifier: str = transition) -> None:
                        if finished.cancelled():
                            outcome: dict[str, Any] = {
                                "ok": False,
                                "error": "the transition was cancelled",
                            }
                        elif finished.exception() is not None:
                            # Error text from a transition can carry
                            # configuration or vault content; keep the shape.
                            outcome = {"ok": False, "error": "the transition failed"}
                        else:
                            outcome = finished.result()
                        supervisor.last_transition = {"transition": identifier, **outcome}

                    task.add_done_callback(_record)
                    supervisor.transition_task = task
                    result = {
                        "ok": True,
                        "accepted": True,
                        "transition": transition,
                        "phase": supervisor.phase,
                    }
            else:
                result = {"ok": False, "error": "unknown control command"}
        except (ValueError, TimeoutError, ConnectionError):
            result = {"ok": False, "error": "invalid or incomplete control request"}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    listener = await asyncio.start_unix_server(handle, path=str(path), limit=65536)
    os.chmod(path, 0o600)
    return listener


async def serve(
    supervisor: Supervisor, *, host: str, port: int, local_socket: Any = None
) -> None:
    """Keep ingress and control alive until the owning unit stops this daemon.

    ``local_socket`` is the pre-bound loopback listener, when one is
    configured. It serves the same ingress, so an upgrade pauses and drains
    both doors together, and it closes whenever the public listener does.
    """
    import contextlib

    import uvicorn

    from .service_ingress import LocalListener

    class _LocalServer(uvicorn.Server):
        # The public server owns the unit's signals; this one stops with it.
        @contextlib.contextmanager
        def capture_signals(self):  # type: ignore[override]
            yield

    class _ManagedServer(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):  # type: ignore[override]
            if threading.current_thread() is not threading.main_thread():
                yield
                return
            previous = signal.getsignal(signal.SIGTERM)

            def replay_term(signum, _frame):
                try:
                    protected = managed_stop.stopping_unit_intent(
                        supervisor.records.directory, supervisor.runtime.pid,
                    )
                except (OSError, ValueError):
                    protected = None
                if protected is None:
                    signal.signal(signal.SIGTERM, previous)
                    signal.raise_signal(signum)

            # Uvicorn replays SIGTERM after draining. The bound stop needs the supervisor's teardown too.
            signal.signal(signal.SIGTERM, replay_term)
            try:
                with super().capture_signals():
                    yield
            finally:
                signal.signal(signal.SIGTERM, previous)

    local_server = (
        _LocalServer(
            uvicorn.Config(
                LocalListener(supervisor.ingress),
                lifespan="off",
                access_log=False,
                timeout_graceful_shutdown=10,
            )
        )
        if local_socket is not None
        else None
    )

    async with await control_server(supervisor.records.directory / "control.sock", supervisor):
        server = _ManagedServer(
            uvicorn.Config(
                supervisor.ingress,
                host=host,
                port=port,
                lifespan="off",
                access_log=False,
                timeout_graceful_shutdown=10,
            )
        )

        stopped_because: str | None = None

        async def monitor() -> None:
            nonlocal stopped_because
            while True:
                await asyncio.sleep(0.25)
                if supervisor.phase in {"ready", "cleanup-held"} and not supervisor.runtime.pid:
                    # A crash is not a managed handoff, but the listeners
                    # outlive it: the worker is replaced in place. Only when
                    # that cannot be done safely does the supervisor stop, so
                    # the unit cleans the whole cgroup and applies Restart=.
                    try:
                        if supervisor.phase == "cleanup-held":
                            await supervisor.resume_cleanup_held_start()
                        else:
                            stopped_because = await supervisor.restart_worker()
                    except Exception as error:  # noqa: BLE001 - never keep serving a dead worker's queue
                        # The type, not the text: error text can carry configuration.
                        stopped_because = f"the worker could not be restarted ({type(error).__name__})"
                    if stopped_because is None:
                        continue
                    log.error("managed service stopping: %s", stopped_because)
                    supervisor.ingress.unavailable()
                    server.should_exit = True
                    return

        monitoring = asyncio.create_task(monitor())
        read_engine = getattr(supervisor, "read_engine", None)
        if read_engine is not None:
            read_engine.start()
        read_door = getattr(supervisor, "read_door", None)
        if read_door is not None:
            read_door.start()
        local_serving = None
        if local_server is not None:
            local_serving = asyncio.create_task(local_server.serve(sockets=[local_socket]))
            supervisor.local_port = local_socket.getsockname()[1]
        # The listeners open before the first worker is ready, so a cold warm
        # answers calls as not dispatched instead of leaving a closed port.
        serving = asyncio.create_task(server.serve())
        starting = asyncio.create_task(supervisor.start())
        try:
            await asyncio.wait({serving, starting}, return_when=asyncio.FIRST_COMPLETED)
            if starting.done():
                # A failed first start still stops the supervisor with its error.
                starting.result()
                await serving
            else:
                # The server ended while the first worker warmed: report its error.
                serving.result()
        finally:
            server.should_exit = True
            starting.cancel()
            await asyncio.gather(serving, starting, return_exceptions=True)
            if local_serving is not None:
                local_server.should_exit = True
                await asyncio.gather(local_serving, return_exceptions=True)
                supervisor.local_port = None
            monitoring.cancel()
            await asyncio.gather(monitoring, return_exceptions=True)
            if supervisor.transition_task is not None and not supervisor.transition_task.done():
                supervisor.transition_task.cancel()
                await asyncio.gather(supervisor.transition_task, return_exceptions=True)
            try:
                await asyncio.wait_for(supervisor.ingress.aclose(), 10)
            except TimeoutError:
                pass
            else:
                try:
                    managed_stop.confirm_unit_requests_drained(supervisor.records.directory, supervisor.runtime.pid)
                except (OSError, ValueError):
                    log.warning("could not prove request drain for the managed stop", exc_info=True)
            if read_door is not None:
                await read_door.stop()
            if read_engine is not None:
                # After the ingress drained, so no request still needs it; its stop never raises.
                await read_engine.stop()
            discard = getattr(supervisor.runtime, "discard_standby", None)
            if discard is not None:
                try:
                    await discard(timeout=5)
                except Exception:  # noqa: BLE001 - shutdown still has to stop the worker
                    pass
            try:
                await supervisor.runtime.stop(timeout=5)
            except Exception:  # noqa: BLE001 - the unit's cgroup cleanup takes what is left
                # A restart that gave up, or a first start that failed, already
                # names the reason worth reporting.
                start_failed = (
                    starting.done() and not starting.cancelled() and starting.exception() is not None
                )
                if stopped_because is None and not start_failed:
                    raise
        if stopped_because is not None:
            # A failed exit status, so the journal and a Restart=on-failure unit see it.
            raise RuntimeError(stopped_because)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    from .install_info import installed_version

    parser = argparse.ArgumentParser(prog="python -m evermatter.service_manager")
    commands = parser.add_subparsers(dest="command", required=True)
    daemon = commands.add_parser("serve", help="run the installed systemd managed service")
    daemon.add_argument("--runtime-dir", type=Path, required=True)
    daemon.add_argument("--worker-python", required=True)
    daemon.add_argument("--unit-name", required=True)
    daemon.add_argument("--host", default="127.0.0.1")
    daemon.add_argument("--port", type=int, default=8765)
    worker = commands.add_parser("worker", help="run the supervisor-owned private HTTP worker")
    worker.add_argument("--socket", type=Path, required=True)
    worker.add_argument("--host", required=True)
    worker.add_argument("--port", type=int, required=True)
    worker.add_argument("--lifecycle-state-compatibility", action="append", default=None)
    worker.add_argument(
        "--standby",
        action="store_true",
        help="warm beside the serving worker and own no state until promoted",
    )
    args = parser.parse_args(argv)
    if sys.platform != "linux":
        parser.error("managed services currently require Linux systemd user units")
    if args.command == "worker":
        from . import folder_settings
        from .fastmcp_env import server_import

        folder_settings.serve_http()
        with server_import():  # it loads fastmcp, which reads its settings once
            from . import local_ingress

        # First, before anything can spawn a child that would inherit it.
        local_ingress.claim_proof_key()
        from . import artifact_lifecycle

        artifact_lifecycle.claim_launcher_support(args.lifecycle_state_compatibility)
        from .runtime_resources import (
            bootstrap,
            configure_gil_switch_interval,
            preload_local_dotenv_policy,
        )

        # Native pools keep their first-import limits, even after environment changes.
        preload_local_dotenv_policy()
        bootstrap()
        configure_gil_switch_interval()
        from . import logging_config, server, thread_dump

        # `kill -USR1 <worker pid>` writes a per-thread CPU and stack dump to the log directory.
        thread_dump.install(logging_config.resolve_log_dir())
        private_directory(args.socket.parent)
        server.run(
            transport="streamable-http",
            host=args.host,
            port=args.port,
            worker_socket=args.socket,
            standby=args.standby,
        )
        return 0
    try:
        directory = private_directory(args.runtime_dir)
        # The standby socket is the longest name this directory has to hold.
        if len(os.fsencode(directory / managed_stop.STANDBY_SOCKET_NAME)) >= 104:
            raise ValueError("managed runtime directory is too long for Unix sockets")
        if not 0 < args.port < 65536:
            raise ValueError("port must be between 1 and 65535")
        with deployment_lock(directory):
            identity = verify_systemd_identity(args.unit_name)
            enable_subreaper()
            # A new service forgets what its conversations were told; a worker that restarts under this one keeps it.
            runtime_state.clear_emission(directory)
            import secrets

            from .service_ingress import ServiceIngress

            host = os.environ.get("EVERMATTER_HOST") or args.host
            local_port, problem = local_port_setting(args.port)
            if problem is not None:
                print(
                    f"managed service: {LOCAL_PORT_ENV} is {problem}; local listener closed",
                    file=sys.stderr,
                )
            local_socket = None
            if local_port is not None:
                try:
                    local_socket = bind_local_listener(local_port)
                except OSError as error:
                    print(
                        "managed service: local listener closed: "
                        f"{error.strerror or type(error).__name__}",
                        file=sys.stderr,
                    )
            # One proof per manager process; it never leaves this process
            # except in the environment of the workers it spawns.
            # A loopback readiness probe on the public port also needs proof when proxied over Unix.
            ingress_key = secrets.token_urlsafe(32)
            runtime = WorkerRuntime(
                directory / managed_stop.WORKER_SOCKET_NAME,
                host=host,
                port=args.port,
                environment_files=identity.get("environment_files"),
                ingress_key=ingress_key,
            )
            supervisor = Supervisor(
                directory,
                initial_target={"python": args.worker_python, "version": installed_version()},
                ingress=ServiceIngress(ingress_key=ingress_key),
                runtime=runtime,
                identity=identity,
            )
            from . import read_engine_defaults
            from .read_engine_supervisor import ReadEngineSupervisor

            read_engine_defaults.apply()
            supervisor.read_engine = ReadEngineSupervisor.for_service(directory, release=supervisor.serving_release)
            if supervisor.read_engine is not None:
                runtime.read_engine_socket = supervisor.read_engine.socket_path
                runtime.outside_worker.register(supervisor.read_engine)
            from . import read_door_supervisor

            read_door_supervisor.attach(supervisor, directory, host=host, port=args.port)
            asyncio.run(
                serve(supervisor, host=host, port=args.port, local_socket=local_socket)
            )
    except (OSError, ValueError, RuntimeError) as error:
        print(f"managed service: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
