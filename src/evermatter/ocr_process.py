"""Run one external reading program inside limits, at a low priority, and end it with its child processes.

The limit that decides is processor time, so a busy machine does not stop a program that works. A program that
hangs is one whose processor time did not grow over many looks in a row. Looks are counted and not the clock, so the
time that a machine sleeps does not count, and a program that gets little of a crowded machine goes on. A look that
cannot measure counts for nothing; while none can, the clock ends the program instead. The program stays in the
process group of its caller, so whoever stops the media process and its tools as a group still reaches it.

Each platform measures, lowers and ends a process its own way; `_Posix` and `_Windows` hold those parts.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Protocol

log = logging.getLogger(__name__)

#: The niceness of a reading, the value `runtime_resources.lower_background_priority` gives the media process.
_LOW_NICENESS = 10
#: The wait between two looks at a running program.
_POLL_SECONDS = 1.0
#: A program that did no work over this many looks in a row hangs: ten minutes of looks.
_IDLE_LOOKS = 600
#: Without a measure, a program ends when this many times its limit has passed on the clock since the last one.
_UNMEASURED_LIMITS = 4
_END_WAIT_SECONDS = 10.0
_PROC = Path("/proc")


@dataclass(frozen=True)
class Limit:
    #: Seconds of processor time, over the program and its children.
    processor: float
    #: Where the caller's own time ends, on the monotonic clock; None when it has no end.
    until: float | None = None


@dataclass(frozen=True)
class Finished:
    returncode: int
    stdout: str
    stderr: str
    #: Processor seconds at the last look, so up to one look less than the whole run took.
    processor: float


class Stopped(Exception):
    """The program reached a limit and was ended with its children."""

    def __init__(self, reason: str, processor: float, *, of_job: bool = False) -> None:
        super().__init__(reason)
        self.processor = processor
        #: The end of the job's own time (`Limit.until`) stopped it, and not the program's limit.
        self.of_job = of_job


class _Platform(Protocol):
    def options(self) -> dict[str, Any]:
        """The `Popen` options that this platform needs at the start."""

    def started(self, process: subprocess.Popen[bytes], limit: Limit) -> None:
        """What is set on the running process."""

    def processor_seconds(self, process: subprocess.Popen[bytes]) -> float | None:
        """Processor time so far, or None when the platform does not say."""

    def end(self, process: subprocess.Popen[bytes]) -> None:
        """End the process and its child processes."""


class _Posix:
    def options(self) -> dict[str, Any]:
        return {}

    def started(self, process: subprocess.Popen[bytes], limit: Limit) -> None:
        with contextlib.suppress(OSError):  # it may have ended already
            # The media process lowered itself and its children inherit that: only a higher priority is lowered.
            if os.getpriority(os.PRIO_PROCESS, process.pid) < _LOW_NICENESS:
                os.setpriority(os.PRIO_PROCESS, process.pid, _LOW_NICENESS)
        with contextlib.suppress(ImportError, AttributeError, OSError, ValueError):
            import resource

            # Linux only: if this process dies, nobody watches the program, and the kernel then ends it. The signal
            # of the first bound says why the program ended; the second bound ends one that ignores it.
            seconds = int(limit.processor) + 5
            resource.prlimit(process.pid, resource.RLIMIT_CORE, (0, 0))
            resource.prlimit(process.pid, resource.RLIMIT_CPU, (seconds, seconds + 5))

    def processor_seconds(self, process: subprocess.Popen[bytes]) -> float | None:
        table = _process_table()
        if process.pid not in table:
            return None
        return sum(table[pid][1] for pid in (process.pid, *_descendants(table, process.pid)))

    def end(self, process: subprocess.Popen[bytes]) -> None:
        # Each process is held still before its children are listed, so none can start another or lose its parent.
        process.send_signal(signal.SIGSTOP)
        held: list[int] = []
        while new := [pid for pid in _descendants(_process_table(), process.pid) if pid not in held]:
            for pid in new:
                _signal(pid, signal.SIGSTOP)
            held += new
        process.kill()
        for pid in held:
            _signal(pid, signal.SIGKILL)


class _Windows:
    _BELOW_NORMAL = 0x00004000
    _NO_WINDOW = 0x08000000

    def options(self) -> dict[str, Any]:
        # A class, not a step: under a media process that is below normal already, it changes nothing.
        return {"creationflags": self._BELOW_NORMAL}

    def started(self, process: subprocess.Popen[bytes], limit: Limit) -> None:
        return None

    def processor_seconds(self, process: subprocess.Popen[bytes]) -> float | None:
        import ctypes

        times = [ctypes.c_uint64() for _ in range(4)]  # created, ended, kernel, user, in units of 100 ns
        handle = ctypes.c_void_p(int(process._handle))  # type: ignore[attr-defined]  # noqa: SLF001 - Popen has no public handle
        if not ctypes.windll.kernel32.GetProcessTimes(handle, *map(ctypes.byref, times)):  # type: ignore[attr-defined]
            return None
        return (times[2].value + times[3].value) / 1e7

    def end(self, process: subprocess.Popen[bytes]) -> None:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(  # noqa: S603 - fixed system tool, a process number
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],  # noqa: S607 - Windows finds it in its system folder
                capture_output=True, timeout=_END_WAIT_SECONDS, creationflags=self._NO_WINDOW,
            )
        with contextlib.suppress(OSError):
            process.kill()


def _platform() -> _Platform:
    return _Windows() if os.name == "nt" else _Posix()


def _signal(pid: int, number: int) -> None:
    with contextlib.suppress(OSError):
        os.kill(pid, number)


def _process_table() -> dict[int, tuple[int, float]]:
    """Each process's parent and processor seconds; empty when the platform does not list them."""
    if (_PROC / "self" / "stat").exists():
        return _table_from_proc()
    try:
        listed = subprocess.run(
            ["ps", "-A", "-o", "pid=,ppid=,time="],  # noqa: S607 - the system's own tool, fixed arguments
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=_END_WAIT_SECONDS,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return _table_from_ps(listed)


def _table_from_proc() -> dict[int, tuple[int, float]]:
    tick = os.sysconf("SC_CLK_TCK")
    table: dict[int, tuple[int, float]] = {}
    for entry in os.listdir(_PROC):
        if not entry.isdigit():
            continue
        try:
            stat = (_PROC / entry / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue  # it ended meanwhile
        # The name in parentheses may hold spaces. After it: state, parent, ..., and at 11 to 14 the user and system
        # time of the process and of the children it has waited for (proc_pid_stat(5)).
        fields = stat.rpartition(")")[2].split()
        table[int(entry)] = (int(fields[1]), sum(map(int, fields[11:15])) / tick)
    return table


def _table_from_ps(listed: str) -> dict[int, tuple[int, float]]:
    table: dict[int, tuple[int, float]] = {}
    for line in listed.splitlines():
        try:
            pid, parent, spent = line.split()
            days, _, clock = spent.rpartition("-")  # [[days-]hours:]minutes:seconds
            seconds = 0.0
            for part in clock.split(":"):
                seconds = seconds * 60 + float(part)
            table[int(pid)] = (int(parent), int(days or 0) * 86400 + seconds)
        except ValueError:
            continue
    return table


def _descendants(table: Mapping[int, tuple[int, float]], root: int) -> list[int]:
    children: dict[int, list[int]] = {}
    for pid, (parent, _seconds) in table.items():
        children.setdefault(parent, []).append(pid)
    found: list[int] = []
    waiting = [root]
    while waiting:
        below = children.get(waiting.pop(), [])
        found += below
        waiting += below
    return found


def run(command: Sequence[str], limit: Limit, *, env: Mapping[str, str] | None = None) -> Finished:
    """Run `command` and return what it wrote. Raises `Stopped` when it reached `limit` or hangs.

    The output goes to files: a child that outlives the program could hold a pipe open for ever.
    """
    platform = _platform()
    cpu_bound = -getattr(signal, "SIGXCPU", 0) or None
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(  # noqa: S603 - the caller's resolved program
            list(command), stdout=out, stderr=err, env=None if env is None else dict(env), **platform.options()
        )
        spent, idle, seen = 0.0, 0, time.monotonic()
        try:
            with _ended_before_this_process(lambda: _end(platform, process)):
                platform.started(process, limit)
                while True:
                    left = _POLL_SECONDS if limit.until is None else min(_POLL_SECONDS, limit.until - time.monotonic())
                    try:
                        returncode = process.wait(timeout=max(0.0, left))
                        break
                    except subprocess.TimeoutExpired:
                        pass
                    measured, now = platform.processor_seconds(process), time.monotonic()
                    if measured is not None:
                        idle, seen = 0 if measured > spent else idle + 1, now
                        spent = max(spent, measured)
                    if spent >= limit.processor:
                        raise Stopped(f"stopped after {spent:.0f} s of processor time, its limit", spent)
                    if idle >= _IDLE_LOOKS:
                        raise Stopped(f"stopped because it did no work over {idle} looks", spent)
                    if now - seen >= limit.processor * _UNMEASURED_LIMITS:
                        # Work that nobody measured counts as the whole limit: a caller that adds up passes ends too.
                        raise Stopped("stopped by the clock, because nothing measured its work", limit.processor)
                    if limit.until is not None and now >= limit.until:
                        raise Stopped("stopped at the end of the time that its job has", spent, of_job=True)
        except BaseException:
            _end(platform, process)
            raise
        if returncode == cpu_bound:
            raise Stopped("ended by the kernel at its limit", limit.processor)
        return Finished(returncode, _text(out), _text(err), spent)


@contextlib.contextmanager
def _ended_before_this_process(end: Callable[[], None]) -> Iterator[None]:
    """While the program runs, a plain SIGTERM of this process ends the program first and this process as before."""
    if threading.current_thread() is not threading.main_thread() or signal.getsignal(signal.SIGTERM) != signal.SIG_DFL:
        yield
        return

    def stop(number: int, _frame: object) -> None:
        end()
        signal.signal(number, signal.SIG_DFL)
        os.kill(os.getpid(), number)

    signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)


def _end(platform: _Platform, process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    platform.end(process)
    try:
        process.wait(timeout=_END_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        log.warning("a reading program did not exit after it was ended (process %d)", process.pid)


def _text(stream: BinaryIO) -> str:
    stream.seek(0)
    return stream.read().decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
