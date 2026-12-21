"""Name the threads that used CPU while one slow command ran.

The call ledger's spans say how much CPU the command's own thread and the whole process used.
When the process figure is far above the thread's, the row cannot say who ran meanwhile. This
module reads the Linux task accounting that `thread_dump` reads (user plus system ticks and start
time for each task under `/proc/self/task`) at the start of a command and, for a command that
ran 10 seconds or more, once more at the end. The difference is the command's thread sample.

The cost is bounded for fast commands: one snapshot serves every command that starts within a
second of it, so the whole process reads the directory at most once a second. Only a slow
command reads it again. Everything runs on the command's worker thread, outside the ledger lock,
and a failure leaves the call's result as it was.

A thread that starts or ends inside the window is named too. A thread that is still alive at the end and
was born after the start snapshot is counted from its start. A thread that ends inside the window is read
from a short record of exits, one per thread, that each exiting thread adds (`install` hooks the thread
start). A thread appears once in a sample: from its task line when the end snapshot still lists it, which
happens for a moment after its exit is recorded, and from its record when it is gone. What no label explains
stays in `residual_cpu_ms`.

The sample describes CPU that overlapped the command. It does not prove that another thread
delayed it.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any, NamedTuple

from . import call_spans, thread_dump, thread_roles

log = logging.getLogger(__name__)

#: A snapshot younger than this serves every command that starts within it.
SHARE_SECONDS = 1.0
#: A command whose wall time reaches this takes the exit snapshot and records a sample. Above every
#: tool's measured median on a live desktop, so a typical call pays only the shared start snapshot.
SLOW_COMMAND_SECONDS = 10.0
#: Other threads named in one sample; the rest are counted as an omitted tail.
MAX_OTHER_THREADS = 6
LABEL_CHARS = 32
#: Exits the record keeps. An older exit drops out, and a sample whose window needed it says `partial`.
MAX_EXITS = 1024

SOURCE = "proc_task"
COMPLETE, PARTIAL, UNAVAILABLE = "complete", "partial", "unavailable"

_TASK_DIR = "/proc/self/task"
_ON_LINUX = sys.platform.startswith("linux")
_TICKS_PER_SECOND = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


class _Snapshot(NamedTuple):
    taken: float  # time.monotonic()
    process_ns: int  # time.process_time_ns() at the same moment
    #: None when the task directory could not be listed. Tasks exist only when they could be read.
    tasks: dict[int, thread_roles.TaskStat] | None
    #: True when a task that is still there could not be read, so its CPU is not counted.
    incomplete: bool
    #: The number of the latest recorded thread exit at the read.
    exit_seq: int


class _Exit(NamedTuple):
    """One thread's end, written by that thread: who it was and the whole CPU it used."""

    seq: int
    native_id: int
    started_ticks: int  # With native_id, the thread's identity: Linux reuses ids.
    name: str
    shared: bool
    cpu_ns: int


class _Start(NamedTuple):
    snapshot: _Snapshot
    began: float  # time.monotonic()
    thread_ns: int  # time.thread_time_ns()


_lock = threading.Lock()
_shared: _Snapshot | None = None
# Held by a snapshot while it reads the task directory and the exit number, and by an exit while it adds its
# record, so each record is wholly before or wholly after a snapshot. A thread's record comes before it leaves
# the task directory, so a snapshot can hold both; the sample matches them by identity and counts the thread once.
_exit_lock = threading.Lock()
_exits: deque[_Exit] = deque()
_exit_seq = 0


def _read_task(native_id: str) -> thread_roles.TaskStat:
    """One task's start time, CPU ticks and OS-level name; raises OSError, ValueError or IndexError."""
    with open(f"{_TASK_DIR}/{native_id}/stat", encoding="utf-8") as handle:
        return thread_roles.parse_task_stat(handle.read())


def _read_tasks() -> tuple[dict[int, thread_roles.TaskStat] | None, bool]:
    """Every task now, and whether one that is still there was unreadable. None when the directory is."""
    try:
        entries = os.listdir(_TASK_DIR)
    except OSError:
        return None, True
    tasks: dict[int, thread_roles.TaskStat] = {}
    incomplete = False
    for entry in entries:
        try:
            tasks[int(entry)] = _read_task(entry)
        except FileNotFoundError:
            continue  # The thread exited between the listing and the read; its CPU is in the process total.
        except (OSError, ValueError, IndexError):
            incomplete = True
    return tasks, incomplete


def _snapshot() -> _Snapshot:
    """Read every task now. Never raises: an unreadable directory is a snapshot without tasks."""
    with _exit_lock:
        taken, process_ns = time.monotonic(), time.process_time_ns()
        tasks, incomplete = _read_tasks()
        exit_seq = _exit_seq
    return _Snapshot(taken, process_ns, tasks, incomplete, exit_seq)


def _note_exit(thread: threading.Thread) -> None:
    """Record a thread that is ending. Runs on that thread, so its own clock is its whole CPU."""
    global _exit_seq
    native_id = threading.get_native_id()
    try:
        started_ticks = _read_task(str(native_id)).started_ticks
    except (OSError, ValueError, IndexError):
        return  # Without its start time it cannot be told from a task still listed; its CPU stays in the residual.
    cpu_ns, shared = time.thread_time_ns(), thread_roles.marked_shared()
    with _exit_lock:
        _exit_seq += 1
        _exits.append(_Exit(_exit_seq, native_id, started_ticks, thread.name, shared, cpu_ns))
        while len(_exits) > MAX_EXITS:
            _exits.popleft()


def _exits_between(after: int, upto: int) -> tuple[list[_Exit], bool]:
    """The recorded exits numbered after `after` up to `upto`, and whether some of them already dropped out."""
    with _exit_lock:
        found = [record for record in _exits if after < record.seq <= upto]
    return found, len(found) < upto - after


def install() -> bool:
    """Record the CPU of every thread that starts from now on and ends. Call before the serving threads start.

    A thread that started earlier, or that is not a Python thread (a native library's pool), is not recorded
    and stays in the residual. False where /proc does not exist.
    """
    return _ON_LINUX and thread_dump.watch_thread_exits(_note_exit)


def _shared_snapshot() -> _Snapshot:
    """The snapshot a command start uses: the shared one while young, else a fresh one that replaces it."""
    global _shared
    with _lock:
        current = _shared
        if current is None or time.monotonic() - current.taken >= SHARE_SECONDS:
            current = _shared = _snapshot()
        return current


def _wanted() -> bool:
    if not _ON_LINUX or call_spans.MCP_CALL_TOKEN.get() is None:
        return False
    from . import call_ledger
    from .privacy_log import content_private_logging_enabled

    return call_ledger.enabled() and not content_private_logging_enabled()


def label(name: str) -> str:
    """A thread name cut at its first segment that holds a digit, at most 32 characters."""
    # A shape rule, not a vocabulary: segments are split at a dash, underscore or dot, and per-run ids such as
    # pool indexes or job hashes hold a digit, so cutting at their segment keeps them out of the ledger without
    # listing any thread name.
    cut, segment = len(name), 0
    for index, char in enumerate(name):
        if char in "-_.":
            segment = index + 1
        elif char.isdigit():
            cut = segment
            break
    return name[:cut].rstrip("-_. :")[:LABEL_CHARS] or "thread"


def _begin() -> _Start | None:
    """Mark the start of a command. None when there is nothing to sample; never raises."""
    try:
        if not _wanted():
            return None
        return _Start(_shared_snapshot(), time.monotonic(), time.thread_time_ns())
    except Exception:  # noqa: BLE001 - observing a call must never change it
        log.debug("thread CPU start skipped", exc_info=True)
        return None


def _ms(ticks: int) -> int:
    return round(ticks * 1000 / _TICKS_PER_SECOND)


def _sample(start: _Start, end: _Snapshot, command_native_id: int, command_ns: int) -> dict[str, Any]:
    """The bounded sample for a command that began at `start` and whose exit snapshot is `end`."""
    window_ms = round((end.taken - start.snapshot.taken) * 1000)
    if start.snapshot.tasks is None or end.tasks is None:
        return {"source": SOURCE, "coverage": UNAVAILABLE, "window_ms": window_ms}
    names = {
        thread.native_id: thread.name for thread in threading.enumerate() if thread.native_id is not None
    }
    exits, dropped = _exits_between(start.snapshot.exit_seq, end.exit_seq)
    ended = {(record.native_id, record.started_ticks): record for record in exits}
    deltas: list[tuple[int, str, bool]] = []  # (cpu_ms, label, shared)
    counted_ticks = 0
    for native_id, task in end.tasks.items():
        earlier = start.snapshot.tasks.get(native_id)
        # A native id can be reused by a new thread: only the same id with the same start time is one thread.
        matched = earlier is not None and earlier.started_ticks == task.started_ticks
        if native_id == command_native_id:
            # Counted over the process figure's window, not the command's: the shared start snapshot can predate
            # the command, and a command thread born since that snapshot spent all its CPU inside the window.
            counted_ticks += max(task.cpu_ticks - (earlier.cpu_ticks if matched else 0), 0)
            continue
        if matched:
            ticks = task.cpu_ticks - earlier.cpu_ticks
        elif start.snapshot.incomplete:
            continue  # It may be a thread whose earlier counters were among the unreadable ones.
        else:
            ticks = task.cpu_ticks  # Born after the start snapshot, so all of its CPU is inside the window.
        counted_ticks += max(ticks, 0)
        if ticks > 0:
            # A thread whose exit is recorded is still listed for a moment, and has already left
            # `threading.enumerate`, so the record names it.
            if (record := ended.get((native_id, task.started_ticks))) is not None:
                deltas.append((_ms(ticks), label(record.name), record.shared))
            else:
                thread_label = label(names.get(native_id) or task.os_name)
                deltas.append((_ms(ticks), thread_label, thread_roles.is_shared(native_id, task.started_ticks)))
    counted_ms = _ms(counted_ticks)
    # A thread that ended inside the window and is gone from /proc is read from its record, which holds its
    # whole CPU. What it used before the start snapshot, which that snapshot read from its task line, is taken
    # off: otherwise a long-lived thread that ends here would show all its life as this call's CPU.
    gone_ns: dict[tuple[str, bool], int] = {}
    for record in exits:
        listed = end.tasks.get(record.native_id)
        if listed is not None and listed.started_ticks == record.started_ticks:
            continue  # Counted from its task line above; counting its record too would charge it twice.
        earlier = start.snapshot.tasks.get(record.native_id)
        if earlier is not None and earlier.started_ticks == record.started_ticks:
            used_ns = record.cpu_ns - earlier.cpu_ticks * 1_000_000_000 // _TICKS_PER_SECOND
        elif start.snapshot.incomplete:
            continue  # It may be a thread whose earlier counters were among the unreadable ones.
        else:
            used_ns = record.cpu_ns
        key = (label(record.name), record.shared)
        gone_ns[key] = gone_ns.get(key, 0) + max(used_ns, 0)
    for (gone_label, shared), total_ns in gone_ns.items():
        if (used_ms := round(total_ns / 1_000_000)) > 0:
            counted_ms += used_ms
            deltas.append((used_ms, gone_label, shared))
    deltas.sort(key=lambda item: item[0], reverse=True)
    command_ms = (command_ns - start.thread_ns) // 1_000_000
    process_ms = (end.process_ns - start.snapshot.process_ns) // 1_000_000
    # What no thread above explains stays here. Ticks round, so the residual can fall a tick below zero; it is
    # clamped there, never reported negative.
    residual_ms = max(0, process_ms - counted_ms)
    threads = []
    for cpu_ms, name, shared in deltas[:MAX_OTHER_THREADS]:
        entry: dict[str, Any] = {"label": name, "cpu_ms": cpu_ms}
        if shared:
            entry["shared"] = True
        threads.append(entry)
    return {
        "source": SOURCE,
        "coverage": PARTIAL if start.snapshot.incomplete or end.incomplete or dropped else COMPLETE,
        "window_ms": window_ms,
        "resolution_ms": _ms(1),
        "command_cpu_ms": command_ms,
        "process_cpu_ms": process_ms,
        "threads": threads,
        "omitted_threads": max(0, len(deltas) - MAX_OTHER_THREADS),
        "residual_cpu_ms": residual_ms,
    }


def _finish(start: _Start | None) -> None:
    """Record the sample on the call's ledger facts when the command was slow. Never raises."""
    if start is None or time.monotonic() - start.began < SLOW_COMMAND_SECONDS:
        return
    from . import call_ledger

    try:
        command_ns = time.thread_time_ns()
        sample = _sample(start, _snapshot(), threading.get_native_id(), command_ns)
    except Exception:  # noqa: BLE001 - observing a call must never change it
        log.debug("thread CPU sample failed", exc_info=True)
        sample = {"source": SOURCE, "coverage": UNAVAILABLE, "window_ms": None}
    call_ledger.note_cpu_sample(sample)


def sampled(func: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a synchronous command worker so a slow call leaves a thread CPU sample on its ledger row."""

    def run(**kwargs: Any) -> Any:
        start = _begin()
        try:
            return func(**kwargs)
        finally:
            _finish(start)

    # The caller sets name, signature and annotations on the result, as it did on `func`; `functools.wraps`
    # would add `__wrapped__`, which the tool framework's own introspection could follow past those.
    run.__module__ = func.__module__
    return run
