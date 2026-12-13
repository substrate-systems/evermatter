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
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import Counter, deque
from typing import Any

from . import call_spans

log = logging.getLogger(__name__)

#: A call at least this long gets the block. Not a latency target: the point where a second of someone
#: else's CPU or a collector pause stops being noise inside the call's own time.
SLOW_CALL_MS = 2000.0
SAMPLE_INTERVAL_SECONDS = 1.0
RETENTION_SECONDS = 180.0
#: Threads named per call, and the characters kept of a name. Thread names are labels that code gives them.
TOP_THREADS = 3
_NAME_CHARS = 64
_TASKS = "/proc/self/task"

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
        self.has_proc = os.path.isdir(_TASKS)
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
    for entry in os.listdir(_TASKS):
        try:
            with open(f"{_TASKS}/{entry}/stat", "rb") as stat:
                raw = stat.read()
        except OSError:
            continue  # the thread ended between the listing and the read
        # The name sits in parentheses and may hold spaces or parentheses: split at the last one.
        head, _, tail = raw.rpartition(b")")
        fields = tail.split()
        tid = int(entry)
        name = python_names.get(tid) or "native:" + head.partition(b"(")[2].decode("utf-8", "replace")
        threads[tid] = (int(fields[11]) + int(fields[12]), name[:_NAME_CHARS])
    return threads


def start(interval: float = SAMPLE_INTERVAL_SECONDS) -> bool:
    """Start the process's one sampler and keep collector accounting on; whether this call started it.

    Off with `EVERMATTER_DISABLE_CPU_SAMPLER`, which the test suite sets: a daemon thread that outlives
    the test that started it breaks the thread census.
    """
    global _sampler

    if os.environ.get("EVERMATTER_DISABLE_CPU_SAMPLER"):
        return False
    with _lock:
        if _sampler is not None and _sampler.thread.is_alive():
            return False
        call_spans.track_gc()
        _sampler = _Sampler(interval)
        _sampler.thread.start()
        return True


def stop(timeout: float = 5.0) -> None:
    """End the sampler and wait for its thread. The collector accounting stays on."""
    global _sampler

    with _lock:
        sampler, _sampler = _sampler, None
    if sampler is not None:
        sampler.stopped.set()
        sampler.thread.join(timeout)


def attribution(total_ms: float, gc_before: tuple[int, float, int, int, int]) -> dict[str, Any] | None:
    """The `slow_call` block for a call of `total_ms` that began with `gc_before` (`call_spans.gc_state()`), else None."""
    if total_ms < SLOW_CALL_MS:
        return None
    ended = time.monotonic()
    began = ended - total_ms / 1000.0
    block: dict[str, Any] = {
        "gc_pause_ms": None, "gc_collections": None, "cpu_by_thread": None, "cpu_window_ms": None,
    }
    sampler = _sampler
    if sampler is None or not sampler.thread.is_alive():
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
    threads, window_ms, unavailable = _busiest_threads(sampler, began, ended)
    block.update(cpu_by_thread=threads, cpu_window_ms=window_ms)
    if unavailable is not None:
        block["unavailable"] = unavailable
    return block


def _busiest_threads(sampler: _Sampler, began: float, ended: float) -> tuple[list | None, float | None, str | None]:
    samples = list(sampler.samples)
    if len(samples) < 2:
        return None, None, "no_samples"
    first = min(samples, key=lambda sample: abs(sample[0] - began))
    last = min(samples, key=lambda sample: abs(sample[0] - ended))
    tolerance = 2 * sampler.interval
    if last[0] <= first[0] or abs(first[0] - began) > tolerance or abs(last[0] - ended) > tolerance:
        # The call is older than the retained samples, or the sampler stalled around it.
        return None, None, "samples_do_not_cover_the_call"
    tick_ms = 1000.0 / os.sysconf("SC_CLK_TCK")
    # Pool workers share one name ("AnyIO worker thread"), so a name alone cannot say which thread or how
    # many: each entry also carries its thread id and the count of threads alive at the window's end with its name.
    same_name = Counter(name for _, name in last[1].values())
    spent = []
    for tid, (ticks, name) in last[1].items():
        # A thread that began inside the window had no CPU before it.
        used = ticks - first[1].get(tid, (0, ""))[0]
        if used > 0:
            spent.append((used, tid, name))
    spent.sort(key=lambda item: item[0], reverse=True)
    top = [
        {"name": name, "tid": tid, "cpu_ms": round(used * tick_ms), "same_name_threads": same_name[name]}
        for used, tid, name in spent[:TOP_THREADS]
    ]
    return top, round((last[0] - first[0]) * 1000.0), None
