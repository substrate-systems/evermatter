"""Run the read engine, ``evermatter-read``, beside the worker, and restart it when it fails.

The service manager owns one supervisor when the switch asks for an engine and the resource policy grants it
memory (``for_service``). The supervisor starts the engine from the serving release, probes it, restarts it
with a growing back-off after any exit, and replaces it when the serving release changes. A failed engine
costs nothing but speed: the worker's client falls back and Python serves.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from . import read_engine_client

log = logging.getLogger(__name__)

PROBE_SECONDS = 5.0
#: Probes while starting come faster, so readiness shows within a fraction of a second.
STARTING_PROBE_SECONDS = 0.1
READY_SECONDS = 10.0
#: Consecutive failed probes of a healthy engine before it is replaced.
PROBE_FAILURES = 3
BACKOFF_FIRST_SECONDS = 0.5
BACKOFF_MAX_SECONDS = 30.0
#: An engine that stayed healthy this long resets the back-off.
BACKOFF_RESET_SECONDS = 60.0
STOP_SECONDS = 2.0
#: What a native program needs of its environment: where to find things, how to write text and time, and crash output.
_ENGINE_ENVIRONMENT = (
    "HOME", "LANG", "LC_ALL", "LC_CTYPE", "LD_LIBRARY_PATH", "PATH", "RUST_BACKTRACE", "TMPDIR", "TZ", "XDG_RUNTIME_DIR")
#: Between two looks for an exit where Python cannot wait for one without reaping it.
REAP_POLL_SECONDS = 0.2


def resident_bytes(pid: int) -> int | None:
    """A process's resident set from ``/proc``, or None when it cannot be read."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


class ReadEngineSupervisor:
    #: What this supervises, as logs and status name it. ``read_door_supervisor`` supervises the door the same way.
    NAME = "engine"
    #: Where the child's stderr goes: the service's own journal, unless a subclass reads it (``_started``).
    STDERR: int | None = None

    def __init__(
        self,
        socket_path: Path,
        *,
        binary: Callable[[], Path | None],
        memory_bytes: int,
        absence: Callable[[], str] = lambda: "not_installed",
        probe_seconds: float = PROBE_SECONDS,
        ready_seconds: float = READY_SECONDS,
        backoff_first: float = BACKOFF_FIRST_SECONDS,
        backoff_max: float = BACKOFF_MAX_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.socket_path = socket_path
        self._binary = binary
        self._absence = absence
        self.memory_bytes = memory_bytes
        self.probe_seconds = probe_seconds
        self.ready_seconds = ready_seconds
        self.backoff_first = backoff_first
        self.backoff_max = backoff_max
        self.clock = clock
        self.state = "starting"
        self.reason: str | None = None
        self.process: subprocess.Popen | None = None
        #: Resolves when ``process`` has exited and been reaped.
        self._exited: asyncio.Future | None = None
        #: Held while the engine is reaped and while its pid is read, so ``pid`` never names a reaped process.
        self._reap_lock = threading.Lock()
        self.restarts = 0
        #: How many of the restarts each reason caused.
        self.restarts_by_reason: Counter[str] = Counter()
        self.last_exit: dict[str, Any] | None = None
        self.engine: dict[str, Any] | None = None
        self.rss_bytes: int | None = None
        self._task: asyncio.Task | None = None

    @classmethod
    def for_service(
        cls, runtime_dir: Path, *, release: Callable[[], tuple[str | None, str | None]], **options: Any
    ) -> ReadEngineSupervisor | None:
        """The service's supervisor, or None when no engine may run: switched off, granted no memory, or on a platform
        without a build. Of a release that has none it waits for one, because the next release may bring it.

        ``release`` names the serving release's interpreter and version; the engine comes from that release, so its
        protocol always matches the worker's client.
        """
        found, policy = _availability(*release())
        if found.state == "absent" and found.reason != "platform":
            found = read_engine_client.permission(policy=policy)
        if found.state is not None:
            log.info("read engine %s: %s", found.state, found.reason)
            return None
        return cls(
            runtime_dir / read_engine_client.SOCKET_NAME,
            binary=lambda: _installed(read_engine_client.engine_binary(*release())),
            absence=lambda: read_engine_client.absence(read_engine_client.engine_binary(*release())),
            memory_bytes=policy.read_engine_memory_bytes,
            **options,
        )

    def installed(self) -> bool:
        """Whether the serving release has the program."""
        return self._binary() is not None

    @property
    def pid(self) -> int | None:
        with self.hold_outside_worker() as pids:
            return next(iter(pids), None)

    def outside_worker(self) -> frozenset[int]:
        """The engine's pid while it runs. It is the manager's child, never part of the worker's tree."""
        with self.hold_outside_worker() as pids:
            return pids

    @contextmanager
    def hold_outside_worker(self) -> Iterator[frozenset[int]]:
        """The engine's pid, with the engine unreaped until the block ends.

        The manager reads the process table inside the block, so the table and this pid agree: an engine that
        exited stays a zombie under its pid, and a restarted engine cannot appear half-way through.
        """
        with self._reap_lock:
            process = self.process
            yield frozenset() if process is None or process.returncode is not None else frozenset({process.pid})

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "reason": self.reason,
            "summary": f"{self.NAME} {self.state}" + (f": {self.reason}" if self.reason else ""),
            "pid": self.pid,
            "socket": str(self.socket_path),
            "memory_grant_bytes": self.memory_bytes,
            "rss_bytes": self.rss_bytes,
            "restarts": self.restarts,
            "restarts_by_reason": dict(self.restarts_by_reason),
            "last_exit": self.last_exit,
            self.NAME: self.engine,
        }

    # -- what is supervised ------------------------------------------------------------------------------

    def _command(self, binary: Path) -> list[str]:
        """The child's command. It holds the other end of its stdin, and exits when this manager's end closes."""
        return [
            os.fspath(binary),
            "--socket", os.fspath(self.socket_path),
            "--memory-grant-bytes", str(self.memory_bytes),
            "--watch-stdin",
        ]

    def _environment(self) -> dict[str, str]:
        """The child's environment. The engine reads the vault's text and signs nobody in, so it gets no setting of the
        service, and with them none of its secrets."""
        return {name: os.environ[name] for name in _ENGINE_ENVIRONMENT if name in os.environ}

    def _probe(self) -> dict[str, Any]:
        """The child's own report. Raises ``EngineFailure`` when it does not answer."""
        return read_engine_client.probe(self.socket_path, 1.0)

    def _answered(self, found: dict[str, Any]) -> None:
        """Act on a good probe's report. The engine's needs nothing."""

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        """Stop supervising and end the engine. Never raises: shutdown continues whatever the engine does."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        try:
            await self._end()
            if self.process is not None:
                log.warning("read %s is still ending", self.NAME)
        except Exception:  # noqa: BLE001 - the unit's cgroup cleanup takes what is left
            log.warning("read %s did not stop cleanly", self.NAME, exc_info=True)

    async def run(self) -> None:
        """Keep one engine running until cancelled."""
        backoff = self.backoff_first
        while True:
            started = self.clock()
            try:
                binary = self._binary()
                if binary is None:
                    # The serving release has no engine. The next one may, or this one's is fetched later.
                    self.state, self.reason = "absent", self._absence()
                    await asyncio.sleep(self.probe_seconds)
                    continue
                self.state, self.reason = ("starting" if self.restarts == 0 else "restarting"), None
                outcome = await self._run_once(binary)
            except Exception as error:  # noqa: BLE001 - whatever failed here, the next engine is still started
                log.warning("the supervision of the read %s failed", self.NAME, exc_info=True)
                outcome = "supervision_failed"
                self.last_exit = {"reason": outcome, "error": type(error).__name__, "returncode": None}
                self.engine = self.rss_bytes = None
            healthy_for = self.clock() - started
            if outcome == "release_changed":
                continue
            self.restarts += 1
            self.restarts_by_reason[outcome] += 1
            self.state, self.reason = "restarting", outcome
            backoff = self.backoff_first if healthy_for >= BACKOFF_RESET_SECONDS else backoff
            log.warning("read %s restarting in %.1f s: %s", self.NAME, backoff, outcome)
            await asyncio.sleep(backoff)
            backoff = min(self.backoff_max, backoff * 2)

    def _spawn(self, binary: Path) -> asyncio.Future:
        """Start an engine and record it before this loop runs anything else.

        Deliberately not ``asyncio.create_subprocess_exec``: it awaits after the fork, and in that gap the
        worker's exit proof, on this loop, would find an engine it cannot tell apart from the worker's tree.
        """
        loop = asyncio.get_running_loop()
        exited = loop.create_future()
        # The pid is recorded under the lock that a scan of the process table holds (``hold_outside_worker``),
        # so a scan never finds the new engine before this manager names it.
        with self._reap_lock:
            process = subprocess.Popen(
                self._command(binary),
                env=self._environment(),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=self.STDERR,
                start_new_session=True,
            )

            def reap() -> None:
                # Wait for the exit without reaping: the pid stays the engine's, as a zombie, until the reap below
                # marks it gone under the same lock that ``pid`` reads, so no later process inherits the exclusion.
                try:
                    # Some platforms' Python lacks waitid; there the loop below is the only wait.
                    if hasattr(os, "waitid"):
                        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
                except ChildProcessError:
                    pass
                while True:
                    # Never waits inside the lock, which ``pid`` takes too.
                    with self._reap_lock:
                        if process.poll() is not None:
                            break
                    time.sleep(REAP_POLL_SECONDS)
                try:
                    loop.call_soon_threadsafe(lambda: exited.done() or exited.set_result(process.returncode))
                except RuntimeError:  # the loop closed first; nothing waits any more
                    pass

            # One thread blocks in waitid for the engine's life, as asyncio's own child watcher does without pidfd.
            try:
                threading.Thread(target=reap, name=f"read-{self.NAME}-reaper", daemon=True).start()
            except RuntimeError:  # no thread is left, and nobody else would ever end this engine
                process.kill()
                process.stdin.close()
                # A killed process ends at once, unless the system holds it in a call. The loop waits no longer for that.
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=STOP_SECONDS)
                raise
            self.process, self._exited = process, exited
        return exited

    def _started(self, process: subprocess.Popen) -> None:
        """Act on a new child before this loop runs anything else. The engine's needs nothing. A failure ends the child."""

    async def _run_once(self, binary: Path) -> str:
        """Start one engine and watch it; return why it ended."""
        try:
            exited = self._spawn(binary)
        except OSError as error:
            self.last_exit = {"reason": "spawn_failed", "error": type(error).__name__, "returncode": None}
            return "spawn_failed"
        process = self.process
        try:
            self._started(process)
            outcome = await self._watch(process, exited, binary)
        finally:
            await self._end()
        while self.process is process:  # Never a second engine beside one that the kernel still holds.
            await self._end()
        self.last_exit = {"reason": outcome, "returncode": process.returncode}
        self.engine = None
        self.rss_bytes = None
        return outcome

    async def _watch(self, process: subprocess.Popen, exited: asyncio.Future, binary: Path) -> str:
        ready_by = self.clock() + self.ready_seconds
        failures = 0
        while True:
            interval = self.probe_seconds if self.state == "healthy" else STARTING_PROBE_SECONDS
            await asyncio.wait({exited}, timeout=interval)
            if exited.done():
                return "exited"
            try:
                found = await asyncio.to_thread(self._probe)
            except read_engine_client.EngineFailure:
                if self.state != "healthy":
                    if self.clock() >= ready_by:
                        return "not_ready"
                    continue
                failures += 1
                if failures >= PROBE_FAILURES:
                    return "unresponsive"
                continue
            failures = 0
            self.state, self.reason, self.engine = "healthy", None, found
            self._answered(found)
            self.rss_bytes = resident_bytes(process.pid)
            if self.rss_bytes is not None and self.rss_bytes > self.memory_bytes:
                return "memory"
            if self._binary() != binary:
                return "release_changed"

    async def _end(self) -> None:
        """End the engine: close its stdin so it exits, then kill its process group if it has not.

        Neither wait is without a limit: a process stuck in the kernel outlasts SIGKILL. ``process`` then still names it,
        and the reaper's thread waits on.
        """
        process, exited = self.process, self._exited
        if process is None or exited is None:
            return
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(asyncio.shield(exited), STOP_SECONDS)
        except TimeoutError:
            with self._reap_lock:
                # Unreaped, the engine still holds its pid and process group, so the signal cannot reach another.
                if process.returncode is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
            if not (await asyncio.wait({exited}, timeout=STOP_SECONDS))[0]:
                return
        if self.process is process:
            self.process, self._exited = None, None


def _installed(binary: Path) -> Path | None:
    return binary if os.access(binary, os.X_OK) else None


def _availability(python: str | None, version: str | None) -> tuple[read_engine_client.Availability, Any]:
    from . import runtime_resources

    try:
        policy = runtime_resources.resolve_policy()
    except Exception:  # noqa: BLE001 - a policy the worker refuses must not stop the manager or its status
        return read_engine_client.Availability("off", "policy_unreadable"), None
    return read_engine_client.availability(python=python, version=version, policy=policy), policy


def unsupervised_status(python: str | None, version: str | None = None) -> dict[str, Any]:
    """The manager's report when it runs no engine: why not, for the serving release."""
    found = _availability(python, version)[0]
    if found.state is None:
        # The manager decides once, when it starts; a setting that allows an engine since then takes effect at the
        # next service start.
        found = read_engine_client.Availability("off", "decided_at_service_start")
    return found.status()
