"""Where a slow call's CPU went: the `slow_call` block of a call-ledger row.

A call that took `SLOW_CALL_MS` or more says where the process spent its time besides the call's own work:
the pause time and collection counts of the garbage collector, and the busiest threads by CPU time. A call's
spans name what the call itself did, so two readings of "slow" that they cannot tell apart are separated
here: the process was stopped (collector pauses) or something else was using the CPU (another thread).

The threads come from one sampler thread, started by the service, that reads every thread's cumulative CPU
ticks from `/proc/self/task` once a second and keeps the last `RETENTION_S` seconds. A slow call's end diffs
the two samples nearest its start and its end, so no call reads `/proc` and a fast call does nothing. The
sampler cannot read a CPU that it does not run beside: where `/proc` has no per-thread table, or the sampler
does not run, the thread list is `None` with the reason in `unavailable`, never an empty list or a zero.

A thread that ended inside the window counts: each thread's CPU is read at the last sample that saw it.
Its CPU after that sample is unseen, so `partial` says so, and so does a sampler that missed a beat inside
the window. A thread that began and ended between two samples is never seen. `partial` is absent when
nothing shows that, which never proves that the list is complete.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import Counter, deque
from itertools import pairwise
from typing import Any

from . import call_spans, thread_dump
from .mode import _truthy

log = logging.getLogger(__name__)

#: A call at least this long gets the block. Not a latency target: the point where a second of someone
#: else's CPU or a collector pause stops being noise inside the call's own time.
SLOW_CALL_MS = 2000.0
SAMPLE_INTERVAL_SECONDS = 1.0
RETENTION_SECONDS = 180.0
#: Threads named per call, and the characters kept of a name. Thread names are labels that code gives them.
TOP_THREADS = 3
_NAME_CHARS = 64

_lock = threading.Lock()
_sampler: _Sampler | None = None


class _Sampler:
    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.started_at = time.monotonic()
        #: `(monotonic time, {thread id: (cumulative ticks, thread name)})`, oldest first.
        self.samples: deque[tuple[float, dict[int, tuple[int, str]]]] = deque(
            maxlen=int(RETENTION_SECONDS / interval) + 2
        )
        self.has_proc = os.path.isdir(thread_dump.TASKS)
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, name="exomem-cpu-sampler", daemon=True)

    def _run(self) -> None:
        while True:
            if self.has_proc:
                try:
                    sample = (time.monotonic(), _read_threads())
                    # `deque.append` is atomic, and a reader copies under the GIL with `list`.
                    self.samples.append(sample)
                except Exception:  # noqa: BLE001 - a missed sample must not end the sampler
                    log.debug("cpu sample failed", exc_info=True)
            if self.stopped.wait(self.interval):
                return


def _read_threads() -> dict[int, tuple[int, str]]:
    """Every thread's cumulative CPU ticks (user plus system) and its Python name, or the kernel's for a native one."""
    python_names = {thread.native_id: thread.name for thread in threading.enumerate()}
    threads: dict[int, tuple[int, str]] = {}
    for entry in os.listdir(thread_dump.TASKS):
        tid = int(entry)
        if (task := thread_dump.task_cpu(tid)) is None:
            continue  # the thread ended between the listing and the read
        ticks, kernel_name = task
        threads[tid] = (ticks, (python_names.get(tid) or f"native:{kernel_name}")[:_NAME_CHARS])
    return threads


def start(interval: float = SAMPLE_INTERVAL_SECONDS) -> bool:
    """Start the process's one sampler and keep collector accounting on; whether this call started it.

    Off with `EVERMATTER_DISABLE_CPU_SAMPLER`, which the test suite sets: a daemon thread that outlives
    the test that started it breaks the thread census. Without a per-thread `/proc` table there is nothing
    to sample, so the thread never starts, and a slow call reports the collector alone.
    """
    global _sampler

    if _truthy(os.environ.get("EVERMATTER_DISABLE_CPU_SAMPLER")):
        return False
    with _lock:
        if _sampler is not None and (not _sampler.has_proc or _sampler.thread.is_alive()):
            return False
        call_spans.track_gc()
        _sampler = _Sampler(interval)
        if _sampler.has_proc:
            _sampler.thread.start()
        return True


def stop(timeout: float = 5.0) -> None:
    """End the sampler and wait for its thread. The collector accounting stays on."""
    global _sampler

    with _lock:
        sampler, _sampler = _sampler, None
    if sampler is not None and sampler.has_proc:
        sampler.stopped.set()
        sampler.thread.join(timeout)


def attribution(total_ms: float, gc_before: tuple[int, float, int, int, int]) -> dict[str, Any] | None:
    """The `slow_call` block for a call of `total_ms` that began with `gc_before` (`call_spans.gc_state()`), else None.

    Never raises: it runs as an argument of the ledger row, outside the ledger's own guard, and a fault in
    a diagnostic must not fail the call that it describes. It must read at the call's end, not later in the
    ledger's worker, so the guard lives here and not around the row.
    """
    try:
        return _attribution(total_ms, gc_before)
    except Exception:  # noqa: BLE001 - a diagnostic must never fail a call
        log.debug("slow-call attribution failed", exc_info=True)
        return {
            "gc_pause_ms": None, "gc_collections": None, "cpu_by_thread": None, "cpu_window_ms": None,
            "unavailable": "attribution_failed",
        }


def _attribution(total_ms: float, gc_before: tuple[int, float, int, int, int]) -> dict[str, Any] | None:
    if total_ms < SLOW_CALL_MS:
        return None
    ended = time.monotonic()
    began = ended - total_ms / 1000.0
    block: dict[str, Any] = {
        "gc_pause_ms": None, "gc_collections": None, "cpu_by_thread": None, "cpu_window_ms": None,
    }
    sampler = _sampler
    if sampler is None or (sampler.has_proc and not sampler.thread.is_alive()):
        block["unavailable"] = "sampler_not_running"
        return block
    if began < sampler.started_at:
        # Pauses and CPU before the sampler's first sample are unseen, so the totals would be partial.
        block["unavailable"] = "sampler_started_during_call"
        return block
    after = call_spans.gc_state()
    block["gc_pause_ms"] = round((after[1] - gc_before[1]) * 1000.0, 3)
    block["gc_collections"] = [after[2] - gc_before[2], after[3] - gc_before[3], after[4] - gc_before[4]]
    if not sampler.has_proc:
        block["unavailable"] = "no_per_thread_cpu"
        return block
    block.update(_thread_cpu(sampler, began, ended))
    return block


def _thread_cpu(sampler: _Sampler, began: float, ended: float) -> dict[str, Any]:
    """The block's thread fields for a call from `began` to `ended`, or the one `unavailable` reason."""
    samples = list(sampler.samples)
    if len(samples) < 2:
        return {"unavailable": "no_samples"}
    first = min(samples, key=lambda sample: abs(sample[0] - began))
    last = min(samples, key=lambda sample: abs(sample[0] - ended))
    tolerance = 2 * sampler.interval
    if last[0] <= first[0] or abs(first[0] - began) > tolerance or abs(last[0] - ended) > tolerance:
        # The call is older than the retained samples, or the sampler stalled around it.
        return {"unavailable": "samples_do_not_cover_the_call"}
    window = [sample for sample in samples if first[0] <= sample[0] <= last[0]]
    # Each thread at the last sample of the window that saw it, so a thread that ended inside the window still
    # shows the CPU it had used by then (a thread seen only at the end would hide a spinner that exited).
    latest: dict[int, tuple[int, str]] = {}
    for _, threads in window:
        latest.update(threads)
    exited = sum(1 for tid in latest if tid not in last[1])
    # Pool workers share one name ("AnyIO worker thread"), so a name alone cannot say which thread or how
    # many: each entry also carries its thread id and the count of threads seen in the window with its name.
    same_name = Counter(name for _, name in latest.values())
    tick_ms = 1000.0 / os.sysconf("SC_CLK_TCK")
    spent = []
    for tid, (ticks, name) in latest.items():
        # A thread that began inside the window had no CPU before it.
        used = ticks - first[1].get(tid, (0, ""))[0]
        if used > 0:
            spent.append((used, tid, name))
    spent.sort(key=lambda item: item[0], reverse=True)
    fields: dict[str, Any] = {
        "cpu_by_thread": [
            {"name": name, "tid": tid, "cpu_ms": round(used * tick_ms), "same_name_threads": same_name[name]}
            for used, tid, name in spent[:TOP_THREADS]
        ] or None,
        "cpu_window_ms": round((last[0] - first[0]) * 1000.0),
        "threads_exited": exited,
    }
    if not spent:
        # No tick in the window: an empty list would read as "no CPU", which a window this coarse cannot say.
        fields["unavailable"] = "no_thread_cpu_seen"
    if exited or any(after - before > 1.5 * sampler.interval for before, after in pairwise(s[0] for s in window)):
        fields["partial"] = True
    return fields
