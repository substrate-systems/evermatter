"""Per-call phase timing for MCP calls.

Deliberately a leaf: standard library only, importing nothing from the rest of
the package. The phases worth timing live in the write path -- corpus context,
indexing, graph fan-out, commit -- and those modules must be able to import this
without dragging in `command_surface`, which pulls `writer_lease` behind it.
A timer that creates an import cycle does not get installed.

Why the store is keyed rather than a plain ContextVar value: spans are recorded
deep inside the sync wrapper running in FastMCP's threadpool, and ContextVar
mutations do not propagate back out to the middleware that writes the ledger
row. The token propagates *in*; the measurements come back through this map.
That is the same bridge the failure breadcrumb in `command_surface` uses, for
the same reason.

The gap this closes was measured. A live `edit_memory` recorded
`total_ms=24,394` with `boundary_wait_ms=7` and `boundary_hold_ms=3,348`: enough
to rule out lock contention, and nothing whatsoever about the other 21 seconds.
Two boundary clocks can prove a call was slow. They cannot locate the defect
between them.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import re
import threading
import time
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import Any

try:
    import resource
except ImportError:  # Windows has no resource module, so spans there carry no thread usage fields.
    resource = None

from . import recall_timing, request_budget

#: Unique per call, unlike the client-supplied request id, so concurrent calls
#: sharing a request id can never cross-attribute their measurements.
MCP_CALL_TOKEN: ContextVar[str | None] = ContextVar(
    "exomem_mcp_call_token", default=None
)

log = logging.getLogger(__name__)

_LOCK = threading.Lock()
_SPANS: dict[str, dict[str, Any]] = {}
#: How long a call that is not in flight keeps its spans after its last record: a call that
#: no middleware pops, such as a direct test harness, is dropped once it has gone quiet.
_TTL_SECONDS = 300.0
#: Calls that `in_flight` has opened and not yet closed. The sweep keeps their spans however
#: long they run: a request has no upper bound on its run, so no TTL can outlast every one.
_IN_FLIGHT: set[str] = set()
#: Leave room for command and egress timings after a restricted activation's
#: lexical stages while bounding the names each call can generate.
MAX_NAMES_PER_CALL = 96
#: The last of those slots. Spans under names past the bound are summed here, so
#: a call that ran out of names reports how many calls and how much time it
#: could not name instead of dropping them.
OVERFLOW_SPAN = "spans.overflow"
#: Spans a call always records under their own names, even after it has used every other slot. The
#: ledger's leaf and post-filter time come from these; summed into the overflow slot with a
#: generated name's time, they stopped saying where the call spent its seconds. The body and the
#: terminal filter record after their children, so a call with many child names would push them
#: out, and with the body its `UNSPANNED_MS` and the leaf's `OUTSIDE_BODY_MS`.
RESERVED_SPANS = ("command.leaf", "command.postfilter", "command.body", "command.terminal_filter")
#: Calls tracked at once, so a missed pop cannot leak indefinitely. The
#: middleware pops unconditionally; this and the TTL are independent guards for
#: paths that never reach it, such as a direct test harness.
MAX_CALLS = 256
NAME_MAX_CHARS = 64
#: Named integer measurements a span may carry beside its duration -- how many
#: texts an encode took, how many characters they held, how many items a loop
#: covered. Bounded like everything else here: a ledger row is hash-chained and
#: no single call may grow it without limit. Values are summed across a span's
#: calls, exactly as `ms` and `count` are, so an aggregated span still reports
#: one honest total.
MAX_FIELDS_PER_SPAN = 5
# CPU is fixed metadata, separate from the five caller measurements.
THREAD_CPU_US = "thread_cpu_us"
#: CPU of every thread in the process over the span. Wall far above both clocks
#: is a wait on a lock, I/O, SQLite or another process; process CPU far above
#: thread CPU says other threads ran meanwhile, not that they blocked this one.
PROCESS_CPU_US = "process_cpu_us"
#: How many times the executing thread blocked over the span (Linux voluntary context
#: switches). Read it against the off-CPU time, wall minus thread CPU: a thread waiting for
#: the GIL blocks once or twice per 5 ms switch interval, so a count near off-CPU ms / 5 or
#: above is GIL contention, and a count far below it is a few long waits (a lock, a SQLite
#: busy wait). Each disk read also counts once, so check I/O pressure first. Absent where the
#: platform does not count a thread's own waits.
THREAD_WAITS = "thread_waits"
#: The executing thread's user and kernel CPU over the span, from the same Linux usage reading as
#: `thread_waits`. Kernel time far above its share of `thread_cpu_us` is page reclaim or I/O setup.
THREAD_USER_US = "thread_user_us"
THREAD_SYSTEM_US = "thread_system_us"
#: Page faults the thread took over the span: a major one read the page from disk (memory under
#: reclaim), a minor one mapped a page already in memory.
THREAD_MAJOR_FAULTS = "thread_major_faults"
THREAD_MINOR_FAULTS = "thread_minor_faults"
#: How many times the kernel took the CPU from the thread while it could still run (involuntary
#: context switches): many of them say the host has more runnable threads than CPUs.
THREAD_PREEMPTIONS = "thread_preemptions"
CPU_FIELDS = frozenset({
    THREAD_CPU_US, PROCESS_CPU_US, THREAD_WAITS, THREAD_USER_US, THREAD_SYSTEM_US,
    THREAD_MAJOR_FAULTS, THREAD_MINOR_FAULTS, THREAD_PREEMPTIONS,
})
#: Milliseconds of the span that ran after its call's request deadline had passed. Only spans timed
#: by `span()`, recall stage spans and intervals closed by `record_span_since` measure it; on those,
#: absence means the span ended in time or the call had no budget. Other recorded spans never
#: carry it, so there its absence says nothing. `command.leaf` shows the command's whole overrun.
PAST_DEADLINE_MS = "past_deadline_ms"
#: On `command.body`: milliseconds that none of the command's top-level spans covered. A `span()`, a
#: recall stage, a `record_span_since` interval and a `record_span(..., covers=True)` count as
#: cover; any other `record_span` does not, so its time reads as unspanned.
UNSPANNED_MS = "unspanned_ms"
#: On `command.body`: how many of its runs had more child intervals than it could keep, so their
#: uncovered time is unknown and left out of `UNSPANNED_MS`.
UNSPANNED_UNKNOWN = "unspanned_unknown"
#: On `command.leaf`: milliseconds of the leaf outside its `command.body`, the
#: dispatcher's own share.
OUTSIDE_BODY_MS = "outside_body_ms"
#: Fixed fields every timed span may carry, outside the caller's five measurements.
METADATA_FIELDS = CPU_FIELDS | {PAST_DEADLINE_MS, UNSPANNED_MS, UNSPANNED_UNKNOWN, OUTSIDE_BODY_MS}
# RUSAGE_THREAD is Linux only; elsewhere the thread's waits and the other usage fields are not
# counted.
_RUSAGE_THREAD = getattr(resource, "RUSAGE_THREAD", None)
# These fixed measurements describe projection I/O as integer counts and byte totals.
PROJECTION_SAVE_ATTEMPTS = "save_attempts"
PROJECTION_SAVES = "saves"
PROJECTION_SAVED_BYTES = "saved_bytes"
PROJECTION_UNCHANGED = "unchanged"
PROJECTION_WRITE_FIELDS = (
    PROJECTION_SAVE_ATTEMPTS,
    PROJECTION_SAVES,
    PROJECTION_SAVED_BYTES,
    PROJECTION_UNCHANGED,
)
#: A field key is a measurement name, never a value. Structural rather than a
#: declared list, so a new count needs no registry edit, but a key carrying
#: content cannot pass: no slashes, dots, spaces, digits or capitals, which is
#: every shape a path, title or identifier takes. Without this,
#: `measured["<managed root>/Notes/<title>"] = 1` would reach a hash-chained
#: ledger row -- the same hole the closed phase vocabulary exists to prevent.
FIELD_KEY_PATTERN = re.compile(r"^[a-z_]{1,32}$")


#: Eviction is a *loss* of measurement, so it warns rather than informs -- but a
#: process that is evicting is evicting often, and one line per drop would bury
#: the condition it reports. One line per window, carrying the count since the
#: last one, says the same thing without becoming the noise.
EVICTION_LOG_INTERVAL_SECONDS = 60.0
_evictions_since_log = 0
_last_eviction_log = 0.0


def _evict_oldest_locked() -> None:
    """Drop the oldest tracked call to stay under `MAX_CALLS`.

    Reported, because this is the one way a live call's measurements disappear
    without anyone asking: everything else is a pop by the middleware or a TTL
    expiry. A diagnosis reading an empty `spans` list would otherwise be unable
    to tell "this call was not instrumented" from "this call was evicted".

    Called under `_LOCK`, which is what makes the counters below safe.
    """
    global _evictions_since_log, _last_eviction_log

    if not _SPANS:
        return
    # A call in flight goes last; among the rest, the one that recorded longest ago goes first.
    token = min(_SPANS, key=lambda key: (key in _IN_FLIGHT, float(_SPANS[key]["seen"])))
    dropped = _SPANS.pop(token, None)
    if dropped is None:
        return
    _evictions_since_log += 1
    now = time.monotonic()
    if now - _last_eviction_log < EVICTION_LOG_INTERVAL_SECONDS:
        return
    log.warning(
        "call span eviction dropped %d in-flight entr%s tracked=%d names=%d age_s=%.1f",
        _evictions_since_log,
        "y" if _evictions_since_log == 1 else "ies",
        len(_SPANS) + 1,
        len(dropped.get("names", {})),
        now - float(dropped["at"]),
    )
    _last_eviction_log = now
    _evictions_since_log = 0


def _sweep_locked(now: float) -> None:
    """Drop the calls that are not in flight and have recorded nothing for `_TTL_SECONDS`."""
    stale = [
        token
        for token, entry in _SPANS.items()
        if token not in _IN_FLIGHT and now - float(entry["seen"]) > _TTL_SECONDS
    ]
    for token in stale:
        _SPANS.pop(token, None)


def _entry_locked(token: str, now: float) -> dict[str, Any]:
    """This call's entry, created when absent, marked as active at `now`. Called under `_LOCK`."""
    _sweep_locked(now)
    entry = _SPANS.get(token)
    if entry is None:
        if len(_SPANS) >= MAX_CALLS:
            _evict_oldest_locked()
        entry = {"at": now, "names": {}}
        _SPANS[token] = entry
    entry["seen"] = now
    return entry


@contextmanager
def in_flight(token: str):
    """Keep the spans of call `token` while it runs, however long it records nothing.

    Once this closes, the sweep counts the TTL from the call's last record. Without it, a call that
    waited minutes inside one stage lost every span it had recorded before the wait.
    """
    with _LOCK:
        _IN_FLIGHT.add(token)
    try:
        yield
    finally:
        with _LOCK:
            _IN_FLIGHT.discard(token)


def is_in_flight(token: str) -> bool:
    """Whether call `token` is still running, so a sweep of its other per-call state keeps it."""
    with _LOCK:
        return token in _IN_FLIGHT


def record_span(
    name: str, elapsed_ms: float, fields: Mapping[str, Any] | None = None, *, covers: bool = False
) -> None:
    """Attribute `elapsed_ms` to phase `name` on the in-flight MCP call.

    A no-op outside an MCP call, so the same instrumentation is safe on CLI,
    watcher, and test paths that never mint a token.

    `fields` carries named integer measurements beside the duration, summed
    across the span's calls the way `ms` is. A duration alone cannot say
    whether an encode was slow because the model was cold or because it was
    handed the whole note body: 15.6 s with `texts=1` and 15.6 s with
    `texts=400` are different defects and read identically without this.

    `covers` says the interval ended now and ran for `elapsed_ms`, so it counts
    toward the open span's coverage (`UNSPANNED_MS`). A total summed over
    several intervals, or recorded later, must not pass it.
    """
    try:
        token = MCP_CALL_TOKEN.get()
        if token is None:
            return
        if covers and (parent := _CHILDREN.get()) is not None:
            ended = time.perf_counter()
            parent.add(ended - float(elapsed_ms) / 1000.0, ended)
        now = time.monotonic()
        clean = str(name)[:NAME_MAX_CHARS]
        with _LOCK:
            entry = _entry_locked(token, now)
            names: dict[str, list[float]] = entry["names"]
            slot = names.get(clean)
            # Reserved names keep a slot whatever the call's other names did.
            if slot is None and clean not in RESERVED_SPANS:
                unrecorded_reserved = sum(1 for name in RESERVED_SPANS if name not in names)
                if len(names) >= MAX_NAMES_PER_CALL - 1 - unrecorded_reserved:
                    clean, fields = OVERFLOW_SPAN, None
                    slot = names.get(clean)
            if slot is None:
                names[clean] = [1.0, float(elapsed_ms)]
            else:
                slot[0] += 1.0
                slot[1] += float(elapsed_ms)
            if fields:
                _merge_fields_locked(entry, clean, fields)
    except Exception:  # noqa: BLE001 - instrumentation must never break a call
        pass


def _merge_fields_locked(
    entry: dict[str, Any], name: str, fields: Mapping[str, Any]
) -> None:
    """Sum `fields` into this span's running totals. Called under `_LOCK`."""
    store: dict[str, dict[str, int]] = entry.setdefault("fields", {})
    totals = store.get(name)
    if totals is None:
        if len(store) >= MAX_NAMES_PER_CALL and name not in RESERVED_SPANS:
            return
        totals = {}
        store[name] = totals
    for key, value in fields.items():
        clean_key = str(key)
        if not FIELD_KEY_PATTERN.match(clean_key):
            _warn_rejected_field_key(clean_key)
            continue
        measurements = len(totals.keys() - METADATA_FIELDS)
        if (clean_key not in METADATA_FIELDS and clean_key not in totals
                and measurements >= MAX_FIELDS_PER_SPAN):
            continue
        try:
            totals[clean_key] = totals.get(clean_key, 0) + int(value)
        except (TypeError, ValueError):
            # A field that is not a count is not a measurement; drop it rather
            # than put an uninterpretable value in a hash-chained row.
            continue


def _warn_rejected_field_key(key: str) -> None:
    """Say that a field key was dropped, without repeating the key itself.

    The key is the thing suspected of carrying content, so the warning reports
    its shape and length rather than its text -- a log line is operator-readable
    and lives outside the vault, exactly like the ledger row this refused.
    """
    log.warning(
        "span field key rejected: %d chars, not [a-z_]{1,32}", len(key)
    )


def thread_waits() -> int | None:
    """The executing thread's voluntary context switches so far; None where they are not counted."""
    usage = _thread_usage()
    return None if usage is None else usage.ru_nvcsw


def _thread_usage() -> Any:
    """The executing thread's resource usage so far.

    None where the platform does not count it per thread.
    """
    return None if _RUSAGE_THREAD is None else resource.getrusage(_RUSAGE_THREAD)


def cpu_started() -> tuple[int, int, Any, float] | None:
    """The thread and process CPU clocks, the thread's resource usage and the monotonic time at
    span start.

    None outside an MCP call.
    """
    if MCP_CALL_TOKEN.get() is None:
        return None
    return time.thread_time_ns(), time.process_time_ns(), _thread_usage(), time.monotonic()


def cpu_fields(started: tuple[int, int, Any, float]) -> dict[str, int]:
    """The metadata fields for a span that began at `started`.

    They are CPU, the thread's usage and the time past the deadline.
    """
    thread_ns, process_ns, usage, began = started
    fields = {
        THREAD_CPU_US: (time.thread_time_ns() - thread_ns) // 1000,
        PROCESS_CPU_US: (time.process_time_ns() - process_ns) // 1000,
    }
    if usage is not None:
        # One reading at each end serves every usage field.
        now = _thread_usage()
        fields[THREAD_WAITS] = now.ru_nvcsw - usage.ru_nvcsw
        fields[THREAD_USER_US] = round((now.ru_utime - usage.ru_utime) * 1_000_000)
        fields[THREAD_SYSTEM_US] = round((now.ru_stime - usage.ru_stime) * 1_000_000)
        fields[THREAD_MAJOR_FAULTS] = now.ru_majflt - usage.ru_majflt
        fields[THREAD_MINOR_FAULTS] = now.ru_minflt - usage.ru_minflt
        fields[THREAD_PREEMPTIONS] = now.ru_nivcsw - usage.ru_nivcsw
    fields.update(past_deadline_fields(began))
    return fields


def past_deadline_fields(began: float) -> dict[str, int]:
    """`past_deadline_ms` for an interval from `began` (monotonic) to now; empty if in time."""
    budget = request_budget.current()
    if budget is None:
        return {}
    # The call's own deadline, not a part's nearer one (`leaving`, `capped`): the row asks
    # which stage kept the caller waiting past the request budget.
    past = time.monotonic() - max(began, budget.request.deadline)
    return {PAST_DEADLINE_MS: int(past * 1000)} if past > 0 else {}


@recall_timing.collect_span
@contextmanager
def span(
    name: str,
    fields: dict[str, Any] | None = None,
    *,
    observations: list[dict[str, Any]] | None = None,
    uncovered: bool = False,
):
    """Time one named phase of the current MCP call.

    Records on the way out whatever happened, the exception path included: a
    phase that raised after eighteen seconds is exactly the one worth seeing.
    Aggregated by name, so a phase entered once per changed path reports
    `count` and a total instead of hundreds of rows.

    The `fields` dict is yielded so the body can fill it with what it learned
    -- how many items it covered, how many characters it encoded -- and it is
    read on the way out. A caller that measures nothing but time passes
    nothing and the span is shaped exactly as it always was.

    `uncovered` adds `UNSPANNED_MS`, the span's time that none of its direct
    children covered; `command.body` asks for it.
    """
    started = time.perf_counter()
    cpu = cpu_started()
    covered: dict[str, int] = {}
    try:
        with covering(covered if uncovered else None):
            yield fields
    finally:
        measured = {
            **(fields or {}), **covered, **(cpu_fields(cpu) if cpu is not None else {}),
        }
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        record_span(name, elapsed_ms, measured)
        # A REST activation has no MCP ledger token.
        # Keep the same duration in its host log without caller fields.
        if observations is not None:
            observations.append({"name": name, "ms": round(elapsed_ms, 3)})


@contextmanager
def entered(name: str, manager: Any, *, observations: list[dict[str, Any]] | None = None):
    """Enter `manager` under it, recording only the time its entry took as `name`.

    For a guard whose acquisition is the question: the body's time stays with
    the enclosing span, so a slow acquisition and a slow body read apart.
    """
    with contextlib.ExitStack() as stack:
        with span(name, observations=observations):
            value = stack.enter_context(manager)
        yield value


def timed(name: str):
    """Attribute every call of the decorated function to phase `name`.

    A decorator rather than an inline `with` at each site: these are long
    existing functions, and reindenting a body to wrap it makes the diff about
    whitespace instead of about the measurement. Aggregation means a function
    called many times within one request reports `count` and a total.
    """

    def decorate(func):
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any):
            with span(name):
                return func(*args, **kwargs)

        return wrapper

    return decorate


def mark(name: str) -> None:
    """Stamp a monotonic point on the in-flight call for a later site to close.

    `span()` needs both ends of an interval in one frame. Some intervals do not
    have that: the gap between canonical bytes landing and the mutation row
    reaching `canonically_committed` spans two modules and two call frames, and
    it is exactly where the 0.83.1 deploy left ~32 s per write unattributed.

    Marks live in the same token-keyed map as the spans, for the reason the
    module docstring gives: a ContextVar set deep inside the write path is not
    a reliable channel back out.
    """
    try:
        token = MCP_CALL_TOKEN.get()
        if token is None:
            return
        now = time.monotonic()
        clean = str(name)[:NAME_MAX_CHARS]
        with _LOCK:
            entry = _entry_locked(token, now)
            marks: dict[str, float] = entry.setdefault("marks", {})
            if clean not in marks and len(marks) >= MAX_NAMES_PER_CALL:
                return
            marks[clean] = now
    except Exception:  # noqa: BLE001 - instrumentation must never break a call
        pass


def record_span_since(
    name: str, mark_name: str, *, outside_body: bool = False, thread_cpu_from_ns: int | None = None,
) -> None:
    """Record the interval from `mark_name` to now as span `name`.

    A no-op when the mark was never stamped: the mark's own site is soft, so a
    missing mark means that path did not run, not that this one should guess.
    `outside_body` adds `OUTSIDE_BODY_MS`: the interval less the `command.body`
    time recorded since the previous such interval, so a retried leaf counts each
    body once.
    A caller whose mark and close are on one thread passes its `time.thread_time_ns()` at the mark,
    and the span then says how much of the interval that thread spent on the CPU.
    """
    try:
        token = MCP_CALL_TOKEN.get()
        if token is None:
            return
        now = time.monotonic()
        body_ms = None
        with _LOCK:
            entry = _SPANS.get(token)
            started = (entry or {}).get("marks", {}).get(str(mark_name)[:NAME_MAX_CHARS])
            if outside_body and entry is not None and (body := entry["names"].get("command.body")):
                body_ms = body[1] - entry.get("body_ms_counted", 0.0)
                entry["body_ms_counted"] = body[1]
        if started is None:
            return
        elapsed_ms = (now - float(started)) * 1000.0
        fields = past_deadline_fields(float(started))
        if body_ms is not None:
            fields[OUTSIDE_BODY_MS] = int(max(0.0, elapsed_ms - body_ms))
        if thread_cpu_from_ns is not None:
            fields[THREAD_CPU_US] = (time.thread_time_ns() - thread_cpu_from_ns) // 1000
        record_span(name, elapsed_ms, fields, covers=True)
    except Exception:  # noqa: BLE001 - instrumentation must never break a call
        pass


LEXICAL_QUERY = "lexical.query"


class LexicalStage(StrEnum):
    """The ranked stages that the service records and the latency harness attributes."""

    ADMISSION = "lexical.query.admission"
    CATALOGUE_ROWS = "lexical.query.catalogue_rows"
    MATCH = "lexical.query.match"
    STATISTICS = "lexical.query.statistics"
    POSTINGS = "lexical.query.postings"
    SCORING = "lexical.query.scoring"


#: Measurement keys the shared read seams report into an open `meter`, so a
#: seam and the span that collects from it spell each name once.
#: Catalogue rows a maintained-catalogue read returned, and its wall time.
CATALOGUE_ROWS = "rows_read"
CATALOGUE_MS = "catalogue_ms"
#: Unit-parent pages read from Markdown and parsed, and their wall time.
PAGES_PARSED = "pages_parsed"
HYDRATION_MS = "hydration_ms"
#: Move semantic preflight wall time and attempts, including refused attempts.
MOVE_PREFLIGHT_MS = "move_preflight_ms"
MOVE_PREFLIGHTS = "move_preflights"
#: A carry rung's work: the request's admitted pages, the rows its per-stem
#: counts scanned, the candidate rows its corroboration test examined, whether
#: admitted ranking statistics were rebuilt rather than reused, and how many
#: pages that rebuild tokenized (a small count is an incremental rebuild).
#: Unit ranking statistics report their rebuild's interpreted parents the same way.
ADMITTED_PAGES = "admitted"
STEM_ROWS = "stem_rows"
CANDIDATES = "candidates"
STATS_REBUILT = "stats_rebuilt"
PAGES_TOKENIZED = "pages_tokenized"
UNIT_PARENTS_INTERPRETED = "unit_parents_interpreted"
#: Collection views whose release the store decided afresh, and those it served from a kept
#: decision (`OperationAuthorization.projection_decision`): a loss of sharing shows as
#: decisions without kept hits.
VIEWS_DECIDED = "views_decided"
VIEWS_KEPT = "views_kept"
# One store read can answer many paths.
# A later stage can replay those answers without deciding a view.
STORE_READS = "store_reads"
STORE_REPLAYS = "store_replays"
SKILL_VIEW_FIELDS = (VIEWS_DECIDED, VIEWS_KEPT, STORE_READS, STORE_REPLAYS)

#: The meter open on this thread of control, innermost first: the counts a
#: span collects from code several calls below it. A ContextVar rather than a
#: parameter, because the counts come from catalogue and Markdown seams that
#: every caller shares; only a span that opened a meter receives them.
_METER: ContextVar[dict[str, float] | None] = ContextVar("exomem_span_meter", default=None)


@contextmanager
def meter(*keys: str):
    """Collect the named counts that calls below this point report.

    The yielded dict starts at zero for every key and is what a span hands to
    `record_span` as its fields, so the keys are the span's fixed field names
    (at most `MAX_FIELDS_PER_SPAN`). `measure` adds only to a key the
    innermost meter declared: a seam that reports a count nobody asked for
    costs one lookup and adds nothing.
    """
    measured: dict[str, float] = dict.fromkeys(keys[:MAX_FIELDS_PER_SPAN], 0)
    handle = _METER.set(measured)
    try:
        yield measured
    finally:
        _METER.reset(handle)


def measure(key: str, value: float = 1) -> None:
    """Add `value` to `key` of the innermost open meter, if it declared `key`."""
    try:
        measured = _METER.get()
        if measured is not None and key in measured:
            measured[key] += value
    except Exception:  # noqa: BLE001 - instrumentation must never break a call
        pass


@contextmanager
def measure_ms(key: str):
    """Add the elapsed wall milliseconds of the block to `key` (see `measure`)."""
    started = time.perf_counter()
    try:
        yield
    finally:
        measure(key, (time.perf_counter() - started) * 1000.0)


#: Process-wide garbage-collection pauses since the first `gc_window`:
#: `[collections, pause seconds]`. A collection stops every thread, so a call
#: is delayed by any pause inside its own wall interval, whichever thread's
#: allocation triggered it; one global total read at both ends says that.
_GC_TOTALS = [0, 0.0]
#: When the running collection started. Collections never overlap: one runs
#: at a time, holding the interpreter.
_GC_STARTED: list[float | None] = [None]
#: Open `gc_window`s. The callback stays installed for the process, so with
#: none open it returns at once: no clock read and no work in a collection
#: that nothing measures.
_GC_WINDOWS = [0]
_GC_INSTALL_LOCK = threading.Lock()
_GC_INSTALLED = False


def _on_gc(phase: str, _info: Mapping[str, Any]) -> None:
    # Runs inside every collection, so it only stamps and adds.
    if phase == "start":
        _GC_STARTED[0] = time.perf_counter() if _GC_WINDOWS[0] else None
        return
    started = _GC_STARTED[0]
    if started is not None:
        _GC_TOTALS[1] += time.perf_counter() - started
        _GC_TOTALS[0] += 1
        _GC_STARTED[0] = None


def _install_gc_callback() -> None:
    global _GC_INSTALLED

    if _GC_INSTALLED:
        return
    with _GC_INSTALL_LOCK:
        if not _GC_INSTALLED:
            import gc

            gc.callbacks.append(_on_gc)
            _GC_INSTALLED = True


@contextmanager
def gc_window():
    """Record the collector's pauses inside the block as `runtime.gc`.

    The span's duration is the pause time and its `collections` field the
    number of collections. Nothing is recorded when no collection ran, so a
    call that paid no pause carries no such span.
    """
    _install_gc_callback()
    with _GC_INSTALL_LOCK:
        _GC_WINDOWS[0] += 1
    collections, paused = _GC_TOTALS[0], _GC_TOTALS[1]
    try:
        yield
    finally:
        with _GC_INSTALL_LOCK:
            _GC_WINDOWS[0] -= 1
        ran = _GC_TOTALS[0] - collections
        if ran > 0:
            record_span(
                "runtime.gc",
                (_GC_TOTALS[1] - paused) * 1000.0,
                {"collections": ran},
            )


def pop_call_spans(token: str | None) -> list[dict[str, Any]]:
    """Pop this call's phase timings, slowest first.

    Unconditional, like the failure breadcrumb: call it once per completed call
    and an uninstrumented one simply yields an empty list.
    """
    try:
        if token is None:
            return []
        with _LOCK:
            _sweep_locked(time.monotonic())
            entry = _SPANS.pop(token, None)
        if not entry:
            return []
        measured: dict[str, dict[str, int]] = entry.get("fields", {})
        spans = []
        for name, slot in entry["names"].items():
            shaped: dict[str, Any] = {
                "name": name,
                "count": int(slot[0]),
                "ms": round(slot[1], 2),
            }
            # Omitted entirely when a span measured only time, so the shape of
            # every existing span -- and every ledger row already written -- is
            # exactly what it was.
            totals = measured.get(name)
            if totals:
                shaped["fields"] = dict(totals)
            spans.append(shaped)
        spans.sort(key=lambda item: float(item["ms"]), reverse=True)
        return spans
    except Exception:  # noqa: BLE001 - instrumentation must never break a call
        return []


def reset() -> None:
    """Drop all in-flight measurements. For tests that assert on isolation."""
    global _evictions_since_log, _last_eviction_log

    with _LOCK:
        _SPANS.clear()
        _IN_FLIGHT.clear()
        _evictions_since_log = 0
        _last_eviction_log = 0.0


#: The direct children of the innermost open span in this context. A thread that runs in a copy of
#: the context, as the request's lanes do, adds its spans to the same parent.
_CHILDREN: ContextVar[_Children | None] = ContextVar("evermatter_span_children", default=None)
#: Intervals one span keeps for its children before it merges them; past this its uncovered time
#: is unknown (`UNSPANNED_UNKNOWN`).
MAX_CHILD_INTERVALS = 4096


class _Children:
    """The intervals of one open span's direct children. Children on other threads may overlap."""

    __slots__ = ("intervals", "lock", "lost")

    def __init__(self) -> None:
        self.intervals: list[tuple[float, float]] = []
        self.lock = threading.Lock()
        self.lost = False

    def add(self, started: float, ended: float) -> None:
        with self.lock:
            if self.lost:
                return
            if len(self.intervals) >= MAX_CHILD_INTERVALS:
                self.intervals = _merged(self.intervals)
                if len(self.intervals) >= MAX_CHILD_INTERVALS:
                    self.lost = True
                    return
            self.intervals.append((started, ended))

    def uncovered_seconds(self, started: float, ended: float) -> float | None:
        """The part of `started..ended` that no child covered; None when a child went uncounted."""
        with self.lock:
            if self.lost:
                return None
            merged = _merged(self.intervals)
        covered = sum(max(0.0, min(end, ended) - max(begin, started)) for begin, end in merged)
        return max(0.0, ended - started - covered)


class _Untracked(_Children):
    """Children of a span that reports no uncovered time: they stop at it and are not kept."""

    __slots__ = ()

    def add(self, started: float, ended: float) -> None:
        return


def _merged(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    # A union, not a sum: children on two threads can run at once.
    merged: list[tuple[float, float]] = []
    for begin, end in sorted(intervals):
        if merged and begin <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((begin, end))
    return merged


@contextmanager
def covering(into: dict[str, int] | None = None):
    """Count this interval toward its parent span's coverage; put its own uncovered time in `into`.

    Every timed span enters this, `span()` and the recall stage spans alike, so a body's uncovered
    time is measured against top-level spans of both kinds. `into` gets `UNSPANNED_MS`, the whole
    interval when no child ran, or `UNSPANNED_UNKNOWN` when too many children ran to keep.
    """
    parent = _CHILDREN.get()
    # Without `into` the children are still shadowed, so they never count as this span's parent's.
    children = _Children() if into is not None else _Untracked()
    marker = _CHILDREN.set(children)
    started = time.perf_counter()
    try:
        yield
    finally:
        ended = time.perf_counter()
        try:
            _CHILDREN.reset(marker)
        except ValueError:
            # A span inside an abandoned generator closes in another context; the
            # measurement never breaks a call.
            pass
        if parent is not None:
            parent.add(started, ended)
        if into is not None:
            uncovered = children.uncovered_seconds(started, ended)
            if uncovered is None:
                into[UNSPANNED_UNKNOWN] = 1
            else:
                into[UNSPANNED_MS] = int(uncovered * 1000)
