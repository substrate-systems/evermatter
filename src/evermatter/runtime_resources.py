"""Portable limits for active native model compute.

This module stays dependency-light so process entrypoints can establish the
native environment before optional model runtimes import.
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import re
import sys
import threading
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)

CPU_THREADS_ENV = "EVERMATTER_CPU_THREADS"
SYNC_WORKERS_ENV = "EVERMATTER_SYNC_WORKERS"
ALLOW_NATIVE_OVERRIDES_ENV = "EVERMATTER_ALLOW_NATIVE_THREAD_OVERRIDES"
ONNX_SHARE_WEIGHTS_ENV = "EVERMATTER_ONNX_SHARE_WEIGHTS"
#: The memory the read engine may use, in MiB. Absent, the policy grants none and no engine runs.
READ_ENGINE_MEMORY_ENV = "EVERMATTER_READ_ENGINE_MEMORY_MB"
#: The memory the read door may hold, in MiB. The door runs only where a command's switch is on.
READ_DOOR_MEMORY_ENV = "EVERMATTER_READ_DOOR_MEMORY_MB"
READ_DOOR_MEMORY_DEFAULT_BYTES = 512 * 1024 * 1024
SYSTEMD_CPU_WEIGHT = 20
_NATIVE_ENV = {
    "OMP_NUM_THREADS": None,
    "MKL_NUM_THREADS": None,
    "OPENBLAS_NUM_THREADS": None,
    "BLIS_NUM_THREADS": None,
    "NUMEXPR_NUM_THREADS": None,
    "RAYON_NUM_THREADS": None,
    "TOKENIZERS_PARALLELISM": "false",
}
_background_priority_applied: bool | None = None
_MEMINFO = Path("/proc/meminfo")
_PROC_STATUS = Path("/proc/self/status")
_PROC_CGROUP = Path("/proc/self/cgroup")
_CGROUP_ROOT = Path("/sys/fs/cgroup")
_MODEL_WORK: ContextVar[tuple[str, threading.Event | None]] = ContextVar(
    "exomem_model_work", default=("foreground", None)
)
SEMANTIC_PREPARATION_BYTES = 64 * 1024 * 1024
SEMANTIC_SMALL_RESERVE_BYTES = 4 * 1024 * 1024
SEMANTIC_SOURCE_MAX_BYTES = 16 * 1024 * 1024
_preparation_lock = threading.Lock()
_preparation_bytes = 0
_preparation_peak = 0
_RESOURCE_POLICY_ENV = (
    CPU_THREADS_ENV,
    SYNC_WORKERS_ENV,
    ALLOW_NATIVE_OVERRIDES_ENV,
)


@dataclass(frozen=True)
class ComputePolicy:
    cpu_threads: int
    cpu_source: str
    sync_workers: int
    sync_source: str
    model_admission: int
    native_overrides_unsafe: bool
    #: Readers one store opens at once for its own reads, and the readers kept for the short internal
    #: readers beside them (``collection_store.reader_gate``). Each holds a WAL snapshot and its readers'
    #: page caches; a Records query's temporary tables go to files, so both grow with the sync workers,
    #: which the cell profile bounds.
    store_read_slots: int
    store_read_reserve: int
    #: The resident memory the read engine (``read_engine_supervisor``) may hold, or None: no grant, no engine.
    #: The supervisor restarts an engine that holds more.
    read_engine_memory_bytes: int | None = None
    read_engine_memory_source: str = "default"
    #: The same for the read door (``read_door_supervisor``), which has a default grant.
    read_door_memory_bytes: int | None = READ_DOOR_MEMORY_DEFAULT_BYTES
    read_door_memory_source: str = "default"


def _optional_grant(name: str, default: int | None) -> tuple[int | None, str]:
    """The memory grant of an optional process: the engine or the door. A value that is not a positive whole
    number grants nothing.

    Python serves without either, so a mistyped grant turns the process off and status shows the source as
    invalid; it never stops the service the way a bad worker count does.
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default, "default"
    try:
        megabytes = int(raw)
    except ValueError:
        return None, "invalid"
    if megabytes < 1:
        return None, "invalid"
    return megabytes * 1024 * 1024, "env"


def _positive_env(name: str, default: int, *, minimum: int) -> tuple[int, str]:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default, "default"
    try:
        value = int(raw)
    except ValueError as error:
        raise ValueError(f"{name} must be an integer >= {minimum}") from error
    if value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value, "env"


def resolve_policy() -> ComputePolicy:
    """Read the compute envelope without importing model runtimes."""
    from . import cloud_cell

    cloud_cell.resource_policy()
    cpu_threads, cpu_source = _positive_env(CPU_THREADS_ENV, 1, minimum=1)
    sync_workers, sync_source = _positive_env(SYNC_WORKERS_ENV, 8, minimum=2)
    store_read_reserve = max(1, sync_workers // 8)
    read_engine_memory_bytes, read_engine_memory_source = _optional_grant(READ_ENGINE_MEMORY_ENV, None)
    read_door_memory_bytes, read_door_memory_source = _optional_grant(
        READ_DOOR_MEMORY_ENV, READ_DOOR_MEMORY_DEFAULT_BYTES)
    return ComputePolicy(
        cpu_threads=cpu_threads,
        cpu_source=cpu_source,
        sync_workers=sync_workers,
        sync_source=sync_source,
        model_admission=min(4, sync_workers // 2),
        native_overrides_unsafe=os.environ.get(ALLOW_NATIVE_OVERRIDES_ENV) == "1",
        # A read holds its sync worker while it waits for a slot and while it reads, so the slots bound the store
        # reads that run beside the store thread at once; they keep no worker free. The reserve and one more stay
        # below the workers, so the reads that run never take every worker.
        store_read_slots=max(1, sync_workers - store_read_reserve - 1),
        store_read_reserve=store_read_reserve,
        read_engine_memory_bytes=read_engine_memory_bytes,
        read_engine_memory_source=read_engine_memory_source,
        read_door_memory_bytes=read_door_memory_bytes,
        read_door_memory_source=read_door_memory_source,
    )


def preload_local_dotenv_policy() -> None:
    """Load only local resource keys before native runtime bootstrap.

    Hosted and cloud cells keep their inherited environment authoritative;
    local servers later load the full cwd ``.env`` through
    ``initialize_runtime`` as usual. Cloud mode's "no `.env` file is loaded"
    (design D1.6) covers every loader, not only the server's, so this early,
    pre-bootstrap read is gated the same way `initialize_runtime` gates its
    own later one. Never from inside a vault, for the same reason: a `.env`
    a remote writer planted there must not configure even resource policy.
    """
    from . import cloud_cell

    if cloud_cell.hosted_mode_enabled() or cloud_cell.cloud_mode_enabled():
        return
    from .dotenv_guard import working_directory_dotenv

    dotenv_path = working_directory_dotenv()
    if dotenv_path is None or not dotenv_path.is_file():
        return
    from .env_compat import dotenv_settings

    # Its conflicts are settled where the full file loads: this reads resource tunables only.
    values, _ = dotenv_settings(dotenv_path)
    for name in _RESOURCE_POLICY_ENV:
        value = values.get(name)
        if value is not None:
            os.environ[name] = value


def bootstrap() -> ComputePolicy:
    """Install the native-thread environment before a heavy runtime imports."""
    policy = resolve_policy()
    if policy.native_overrides_unsafe:
        return policy
    for name, fixed_value in _NATIVE_ENV.items():
        os.environ[name] = fixed_value or str(policy.cpu_threads)
    return policy


#: CPython hands the GIL to a waiting thread only after the holder has run this long. A request
#: thread that releases the GIL around each short SQLite or file call waits that long once per
#: call while any CPU-bound Python thread runs. The served worker runs several such threads (whole-vault
#: passes), so a save with tens of thousands of calls waited tens of seconds. Measured on a
#: request-like thread beside three CPU-bound threads: median 3.7 s at the default 5 ms against 32 ms at 1 ms,
#: at the cost of about a third of the background throughput.
GIL_SWITCH_ENV = "EVERMATTER_GIL_SWITCH_INTERVAL_MS"
_GIL_SWITCH_DEFAULT_MS = 1.0
#: Below this the interpreter spends its time switching, not running.
_GIL_SWITCH_FLOOR_MS = 0.05


def configure_gil_switch_interval() -> float:
    """Shorten the GIL switch interval for a served worker; return the seconds now in force.

    `EVERMATTER_GIL_SWITCH_INTERVAL_MS` sets it. Unset, malformed or not finite and positive means the
    default. A value of 5 restores CPython's own interval.
    """
    milliseconds = _GIL_SWITCH_DEFAULT_MS
    raw = os.environ.get(GIL_SWITCH_ENV, "").strip()
    if raw:
        try:
            parsed = float(raw)
        except ValueError:
            parsed = 0.0
        if math.isfinite(parsed) and parsed > 0:
            milliseconds = max(parsed, _GIL_SWITCH_FLOOR_MS)
    sys.setswitchinterval(milliseconds / 1000.0)
    return sys.getswitchinterval()


def configure_torch(torch: Any | None = None) -> None:
    """Apply explicit PyTorch limits when the optional runtime is installed."""
    if torch is None:
        try:
            import torch as torch_module
        except ModuleNotFoundError as exc:
            if exc.name != "torch":
                raise
            return

        torch = torch_module
    policy = resolve_policy()
    torch.set_num_threads(policy.cpu_threads)
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        # PyTorch rejects a later inter-op change. The entrypoint bootstrap and
        # direct callers keep this before parallel work in the ordinary path.
        pass


def configure_onnx_session_options(options: Any, *, default_threads: int | None = None) -> None:
    """Make ONNX's otherwise independent pools obey the common budget.

    `default_threads` is a session's own default while `EVERMATTER_CPU_THREADS` is
    unset, never more than the CPUs this process may use; an explicit budget
    always wins.
    """
    policy = resolve_policy()
    threads = policy.cpu_threads
    from . import cloud_cell

    if default_threads is not None and policy.cpu_source == "default" and cloud_cell.resource_policy() != "service-v1":
        threads = max(1, min(default_threads, effective_online_cpus()))
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    # Waiting threads spin by default, which takes processor time from the person's other programs.
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.add_session_config_entry("session.inter_op.allow_spinning", "0")


def configure_onnx_media_session_options(options: Any, *, default_threads: int) -> None:
    """Size a media model session for a small, quiet footprint.

    The arena stays off. Prepacking stays on unless weights are shared, as for
    the embedder: prepacked copies are private to a process.
    """
    configure_onnx_session_options(options, default_threads=default_threads)
    options.enable_cpu_mem_arena = False
    if onnx_share_weights_enabled():
        options.add_session_config_entry("session.disable_prepacking", "1")


def onnx_share_weights_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Whether served ONNX sessions should retain file-backed shared weights.

    Cloud cells opt in by default because several isolated processes share one
    node. A personal or hosted server keeps ONNX Runtime's prepacked fast path.
    The explicit binary override wins when valid. Empty values are unset;
    malformed values warn and fall back to the deployment-mode default.
    """
    values = os.environ if env is None else env
    from . import cloud_cell

    default = cloud_cell.cloud_mode_enabled(values) and not cloud_cell.hosted_mode_enabled(values)
    raw = values.get(ONNX_SHARE_WEIGHTS_ENV)
    if raw is None or not str(raw).strip():
        return default
    value = str(raw).strip()
    if value not in {"0", "1"}:
        log.warning(
            "invalid %s=%r; using deployment default %s",
            ONNX_SHARE_WEIGHTS_ENV,
            raw,
            default,
        )
        return default
    return value == "1"


class StopSignal(Protocol):
    """What a model-turn wait polls to end early: a `threading.Event`, or any object that answers
    `is_set()` the same way."""

    def is_set(self) -> bool: ...


class ModelBusyError(RuntimeError):
    """Retryable refusal when admitted model work would consume general capacity."""

    code = "MODEL_BUSY"

    def as_semantic_validation_error(self) -> dict[str, object]:
        return {
            "code": self.code,
            "message": str(self),
            "remediation": "Retry shortly; model compute is at its admitted capacity.",
        }


class ModelAdmissionGate:
    """Bounded model admission with serialized, owner-thread-reentrant execution.

    Admission and execution are separate on purpose. A bulk encode is one unit of
    admitted work, so it holds one admission for its whole length, but it takes
    the execution slot one batch at a time (`admission` around several
    `execution` turns): between two batches, another caller runs.
    """

    def __init__(self, capacity: int) -> None:
        from . import cloud_cell

        self._fair = cloud_cell.resource_policy() == "service-v1"
        self._capacity = capacity
        self._admitted = threading.BoundedSemaphore(capacity)
        self._admission_lock = threading.Lock()
        self._admitted_count = 0
        self._execution = threading.RLock()
        self._local = threading.local()
        self._turns = threading.Condition()
        self._turn_owner: int | None = None
        self._turn_depth = 0
        self._waiters: list[tuple[object, str]] = []
        self._foreground_turns = 0

    @contextlib.contextmanager
    def admission(self):
        """Hold one admission, refusing rather than waiting when none is free.

        Reentrant for its owner thread: an execution turn inside a held
        admission is not admitted twice.
        """
        held = getattr(self._local, "admitted", 0)
        if held == 0:
            if not self._admitted.acquire(blocking=False):
                raise ModelBusyError("model compute is busy; retry shortly")
            with self._admission_lock:
                self._admitted_count += 1
        self._local.admitted = held + 1
        try:
            yield
        finally:
            self._local.admitted = held
            if held == 0:
                with self._admission_lock:
                    self._admitted_count -= 1
                self._admitted.release()

    @contextlib.contextmanager
    def execution(
        self, *, wait: bool = True, work_class: str | None = None,
        cancel_event: StopSignal | None = None,
    ):
        with self.admission():
            if self._fair:
                selected, cancellation = _MODEL_WORK.get()
                with self._fair_execution(
                    wait=wait, work_class=work_class or selected,
                    cancel_event=cancel_event if cancel_event is not None else cancellation,
                ):
                    yield
                return
            if not self._execution.acquire(blocking=wait):
                raise ModelBusyError("model compute is busy; retry shortly")
            try:
                yield
            finally:
                self._execution.release()

    def _next_waiter(self) -> object | None:
        foreground = next((token for token, kind in self._waiters if kind == "foreground"), None)
        bulk = next((token for token, kind in self._waiters if kind == "bulk"), None)
        if bulk is not None and (foreground is None or self._foreground_turns >= 8):
            return bulk
        return foreground

    @contextlib.contextmanager
    def _fair_execution(self, *, wait: bool, work_class: str, cancel_event: StopSignal | None):
        if work_class not in {"foreground", "bulk"}:
            raise ValueError("unknown model work class")
        owner = threading.get_ident()
        token = object()
        with self._turns:
            if self._turn_owner == owner:
                self._turn_depth += 1
            else:
                self._waiters.append((token, work_class))
                try:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise ModelBusyError("model compute is stopping")
                        if self._turn_owner is None and self._next_waiter() is token:
                            self._waiters.remove((token, work_class))
                            self._turn_owner, self._turn_depth = owner, 1
                            self._foreground_turns = (
                                self._foreground_turns + 1
                                if work_class == "foreground" and any(kind == "bulk" for _, kind in self._waiters)
                                else 0
                            )
                            break
                        if not wait:
                            raise ModelBusyError("model compute is busy; retry shortly")
                        self._turns.wait(timeout=0.1 if cancel_event is not None else None)
                finally:
                    if (token, work_class) in self._waiters:
                        self._waiters.remove((token, work_class))
                        self._turns.notify_all()
        try:
            yield
        finally:
            with self._turns:
                self._turn_depth -= 1
                if self._turn_depth == 0:
                    self._turn_owner = None
                    self._turns.notify_all()

    def waiting_counts(self) -> dict[str, int]:
        """Content-free fair waiters; each already occupies model admission."""
        with self._turns:
            return {kind: sum(item == kind for _, item in self._waiters) for kind in ("foreground", "bulk")}

    def admitted_count(self) -> int:
        with self._admission_lock:
            return self._admitted_count


_gate_lock = threading.Lock()
_gate: ModelAdmissionGate | None = None
_gate_capacity: int | None = None
_gate_profile: str | None = None


def _process_gate() -> ModelAdmissionGate:
    global _gate, _gate_capacity, _gate_profile
    from . import cloud_cell

    capacity = resolve_policy().model_admission
    profile = cloud_cell.resource_policy()
    with _gate_lock:
        if _gate is None or _gate_capacity != capacity or _gate_profile != profile:
            _gate = ModelAdmissionGate(capacity)
            _gate_capacity = capacity
            _gate_profile = profile
        return _gate


def model_execution(*, wait: bool = True, cancel_event: StopSignal | None = None):
    """Return the process-wide model gate for an embedding, reranker, CLIP, or ASR call."""
    return _process_gate().execution(wait=wait, cancel_event=cancel_event)


def model_admission():
    """One process-wide admission held across a bulk encode's execution turns."""
    return _process_gate().admission()


@contextlib.contextmanager
def model_work(work_class: str, *, cancel_event: threading.Event | None = None):
    """Classify one existing caller, without widening its admission budget."""
    if work_class not in {"foreground", "bulk"}:
        raise ValueError("unknown model work class")
    token = _MODEL_WORK.set((work_class, cancel_event))
    try:
        yield
    finally:
        _MODEL_WORK.reset(token)


class PreparationBudgetExceeded(RuntimeError):
    """This parent cannot be prepared inside the deployment envelope."""


class PreparationCapacityBusy(RuntimeError):
    """Another admitted parent temporarily occupies preparation capacity."""


#: The general charge excludes carriage returns, which its readers can normalize on input.
_GENERAL_LINE_ENDS = "\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"
#: The vector charge also covers lines split on a lone carriage return.
_LINE_ENDS = _GENERAL_LINE_ENDS + "\r"


def _source_line_bound(source: str, *, lone_cr: bool = False) -> int:
    lines = 1 + sum(source.count(marker) for marker in _GENERAL_LINE_ENDS)
    if lone_cr:
        lines += source.count("\r") - source.count("\r\n")
    return lines


#: What reading and cutting a page for its vectors takes at most: per source byte, per byte of the
#: text in memory, per line, per link, and per list item or heading, which can each become a
#: statement with its own record. Each is above the largest peak that a dense page of that kind
#: reached. `tests/test_long_pages_get_vectors.py` measures the peaks again.
#: A change here also raises `embedding_index.PARKED_ATTEMPTS`, or a page that was refused under the
#: older charge is never tried again.
_PAGE_SOURCE_COPIES = 13
_PAGE_TEXT_COPIES = 8
_PAGE_LINE_BYTES = 1024
_PAGE_LINK_BYTES = 512
_PAGE_ENTRY_BYTES = 8192
_PAGE_ENTRY_RE = re.compile(rf"(?:\A|(?<=[{_LINE_ENDS}]))[^\S{_LINE_ENDS}]*(?:[-*+]|\d+[.)]|#{{1,6}})\s")
#: The first heading of each level. A heading keeps its whole section twice, subheadings included.
_PAGE_HEADING_RES = tuple(re.compile(rf"(?:\A|(?<=[{_LINE_ENDS}]))#{{{level}}}\s") for level in range(1, 7))
_PAGE_SECTION_COPIES = 2
#: The chunker lists the words of a piece. The source copies cover one word in six characters. Each word beyond
#: that is charged here.
_PAGE_WORD_RE = re.compile(r"\S+")
_PAGE_WORD_BYTES = 96
#: A row of relations is split character by character, and each of its targets becomes several objects.
_PAGE_RELATIONS_RE = re.compile(
    rf"(?:\A|(?<=[{_LINE_ENDS}]))[^\S{_LINE_ENDS}]*[-*+][^\S{_LINE_ENDS}](?:[^\S{_LINE_ENDS}]|[_-])*relations[ _-]*:([^{_LINE_ENDS}]*)",
    re.IGNORECASE,
)
_PAGE_RELATION_CHARACTER_BYTES = 80
_PAGE_RELATION_BYTES = 1024
#: What one vector's text row takes beside the vector.
_VECTOR_ROW_BYTES = 1024


def _window_vectors_bytes(windows: int, vector_dim: int) -> int:
    """What the segmenter holds beside the text of its windows: up to three copies of each vector."""
    return windows * (_VECTOR_ROW_BYTES + 3 * vector_dim * 4)


def text_in_memory(text: str) -> int:
    """What `text` takes in memory. One character outside Latin-1 widens every other one too."""
    width = 4 if re.search("[\U00010000-\U0010ffff]", text) else 2 if re.search("[\u0100-\uffff]", text) else 1
    return width * len(text)


def sections_in_memory(text: str) -> int:
    """What the sections of `text` take that its headings keep."""
    # Sections of one level never overlap, so each level holds at most the text from its first heading on.
    first = [heading.start() for level in _PAGE_HEADING_RES if (heading := level.search(text))]
    return _PAGE_SECTION_COPIES * text_in_memory(text) // max(1, len(text)) * sum(len(text) - start for start in first)


def _vector_page_bytes(source: str) -> int:
    """The bound on parsing `source`, cutting it into chunks and reading its statements."""
    entries = sum(1 for _ in _PAGE_ENTRY_RE.finditer(source))
    relations = _PAGE_RELATIONS_RE.findall(source)
    short_words = max(0, sum(1 for _ in _PAGE_WORD_RE.finditer(source)) - len(source) // 6)
    return (
        _PAGE_SOURCE_COPIES * len(source.encode("utf-8"))
        + _PAGE_TEXT_COPIES * text_in_memory(source)
        + sections_in_memory(source)
        + sum(_PAGE_RELATION_CHARACTER_BYTES * len(row) + _PAGE_RELATION_BYTES * row.count(",") for row in relations)
        + _PAGE_WORD_BYTES * short_words
        + _PAGE_LINK_BYTES * source.count("[[")
        + _PAGE_LINE_BYTES * _source_line_bound(source, lone_cr=True)
        + _PAGE_ENTRY_BYTES * entries
    )


def _yaml_expanded_cost(
    text: str, *, maximum: int, check: Callable[[], None] | None = None,
) -> int:
    """Bound alias/merge expansion from parser events before construction.

    libyaml constructors flatten repeated merges recursively. Byte size alone
    cannot bound that work. Count expanded node/scalar weight, allowing ordinary
    aliases while refusing cyclic or over-budget graphs without constructing
    their objects. This is a budget check, not another YAML parser.
    """
    import yaml

    from . import vault

    anchors: dict[str, int] = {}
    frames: list[tuple[str | None, int]] = []
    total = 0
    try:
        for event in yaml.parse(text, Loader=vault._YAML_SAFE_LOADER):
            if check is not None:
                check()
            anchor = getattr(event, "anchor", None)
            if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
                if anchor:
                    anchors.pop(anchor, None)
                frames.append((anchor, 512))
                continue
            if isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
                anchor, cost = frames.pop()
            elif isinstance(event, yaml.ScalarEvent):
                cost = 512 + 4 * len(event.value.encode("utf-8"))
            elif isinstance(event, yaml.AliasEvent):
                if anchor not in anchors:
                    raise PreparationBudgetExceeded("semantic YAML expansion is unbounded")
                cost = anchors[anchor]
                anchor = None
            else:
                continue
            if anchor:
                anchors[anchor] = cost
            if frames:
                parent, weight = frames[-1]
                frames[-1] = parent, weight + cost
                used = weight + cost
            else:
                total += cost
                used = total
            if used > maximum:
                raise PreparationBudgetExceeded("semantic YAML expansion budget exceeded")
    except yaml.YAMLError:
        # The existing safe parser owns malformed-YAML handling. Nothing was
        # constructed here; its byte/line allowance remains reserved.
        return 0
    return total


class SemanticPreparation:
    """One checked parent reservation, including optional old-vector reuse.

    This bounds transient preparation, not native inference or corpus caches;
    those retain their existing controls and measured cgroup acceptance.
    """

    def __init__(
        self, source_bytes: int, *, bulk: bool, limit_bytes: int | None = None,
        check: Callable[[], None] | None = None,
    ) -> None:
        self.limit = (
            SEMANTIC_PREPARATION_BYTES - SEMANTIC_SMALL_RESERVE_BYTES
            if bulk else SEMANTIC_SMALL_RESERVE_BYTES
        )
        if limit_bytes is not None:
            self.limit = min(self.limit, limit_bytes)
        self.check = check
        # A margin beside the vectors of the page's own texts, which `check_projections` charges, reused or not.
        self.reuse_allowance = (4 if bulk else 1) * 1024 * 1024
        self.reserved = 0
        self.source = ""
        self.signature: Any = None
        self.mtime_ns: int | None = None
        self.mtime: float | None = None
        self.guard: Any = None
        self.source_bytes = source_bytes
        self.parser_bytes = 0
        #: What reading and cutting the page takes when it is only prepared for its vectors. None for
        #: every other reader, which `parser_bytes` and the general charges cover.
        self.vector_page_bytes: int | None = None
        #: The gaps scored at once when the page's topics are scored in batches (`reserve_topics`).
        self.topic_batch: int | None = None

    def reserve(self, amount: int) -> None:
        global _preparation_bytes, _preparation_peak
        if self.check is not None:
            self.check()
        with _preparation_lock:
            extra = max(0, amount - self.reserved)
            if amount > self.limit:
                raise PreparationBudgetExceeded("semantic preparation budget exceeded")
            if _preparation_bytes + extra > SEMANTIC_PREPARATION_BYTES:
                raise PreparationCapacityBusy("semantic preparation capacity busy")
            self.reserved += extra
            _preparation_bytes += extra
            _preparation_peak = max(_preparation_peak, _preparation_bytes)

    def reserve_source(self, source_bytes: int, *, source_limit: int | None = None) -> None:
        maximum = min(SEMANTIC_SOURCE_MAX_BYTES, source_limit) if source_limit is not None else SEMANTIC_SOURCE_MAX_BYTES
        if source_bytes > maximum:
            raise PreparationBudgetExceeded("semantic source budget exceeded")
        self.reserve(8 * source_bytes + 65536)
        self.source_bytes = source_bytes

    def reserve_parser(
        self, source: str, *, yaml_text: str | None = None, json_bytes: int = 0, vector_page: int | None = None,
    ) -> None:
        # YAML's dense nodes and alias expansion need their existing larger charge.
        # JSON has no aliases; its node/string copies use a separate conservative charge.
        yaml_bytes = len(yaml_text.encode("utf-8")) if yaml_text is not None else 0
        extra = 512 * yaml_bytes + 64 * json_bytes
        self.parser_bytes = 8 * len(source.encode("utf-8")) + 4096 * _source_line_bound(source) + extra
        self.vector_page_bytes = None if vector_page is None else vector_page + extra
        parse = self._lower(self.parser_bytes, self.vector_page_bytes)
        self.reserve(parse)
        if yaml_text is not None:
            expanded = _yaml_expanded_cost(yaml_text, maximum=(self.limit - parse) // 2, check=self.check)
            self.parser_bytes += 2 * expanded
            if self.vector_page_bytes is not None:
                self.vector_page_bytes += 2 * expanded
            self.reserve(parse + 2 * expanded)

    @staticmethod
    def _lower(general: int, vectors: int | None) -> int:
        """The general charge, or the one for a page that is only prepared for vectors where that is less.

        Taking the lower one means that no page is refused which the general charge admits. Neither is a proof:
        the one for vectors is measured on the kinds of page that `tests/test_long_pages_get_vectors.py` lists,
        and the general one undercounts a page that is mostly links, long rows of relation targets or lines that end
        in a lone carriage return. Such a page is admitted at the general charge, as it was before the lower one.
        """
        return general if vectors is None else min(general, vectors)

    def hold(self, source: bytes, *, vectors: bool = False) -> None:
        """Decode the source and charge the parser for it, before anything parses it.

        `vectors` is for a caller that only prepares the page's vectors. It is charged what reading
        and cutting such a page takes, where that is less than the bound that covers every reader.
        """
        from . import claims, find_corpus, media_readings, provenance, semantic_blocks

        self.source = source.decode("utf-8")
        frontmatter = find_corpus.FRONTMATTER_PATTERN.match(self.source)
        # The claim reader, the reader of an origin comment and the one of block names each parse the Markdown of the
        # page. The lower charge does not count that, so a page that one of them may parse keeps the general one.
        # A reading can reveal an escaped origin marker after JSON decoding. Search neutralises its angle brackets,
        # so an HTML comment opener must already be in the stored text.
        parsed = (
            claims.claim_level_enabled()
            or ("<!--" in self.source and (
                provenance.may_have_origin(self.source)
                or (r"\u" in self.source and media_readings.may_have_block(self.source))
            ))
            or semantic_blocks.may_read_block_names(self.source)
        )
        vector_page = _vector_page_bytes(self.source) if vectors and not parsed else None
        self.reserve_parser(self.source, yaml_text=frontmatter.group(1) if frontmatter else None, vector_page=vector_page)

    def check_page(self, page: Any, *, vector_dim: int) -> None:
        """Charge the cut before the chunker allocates it."""
        self.reserve(self._page_charge(page, vector_dim=vector_dim))

    def reserve_topics(self, page: Any, *, vector_dim: int) -> int | None:
        """Reserve for a chunker that encodes a window for each timed line.

        Returns how many gaps the chunker may score at once, or None for all of them. The bulk limit alone
        decides, whatever limit this caller has, so the calls to the encoder do not depend on who prepares
        the page. A page that this caller cannot hold, or that finds the capacity in use, is refused as
        `reserve` refuses it.
        """
        charge = self._page_charge(page, vector_dim=vector_dim)
        if charge <= SEMANTIC_PREPARATION_BYTES - SEMANTIC_SMALL_RESERVE_BYTES:
            self.reserve(charge)
            return None
        from . import semantic_segments

        windows, characters = semantic_segments.topic_batch_size(page.body or "")
        # The windows are strings of up to four bytes per character, once in the segmenter and once with
        # the encoder's prefix. Stored vectors are read for reuse only after the cut, so the batch takes
        # the place of their allowance and is gone when they come.
        self.reserve(
            self._page_charge(page, vector_dim=0) - self.reuse_allowance
            + _window_vectors_bytes(windows, vector_dim) + 8 * characters
        )
        self.topic_batch = semantic_segments.TOPIC_BATCH_GAPS
        return self.topic_batch

    def _page_charge(self, page: Any, *, vector_dim: int) -> int:
        """The bound on cutting the page.

        The general charge counts an upper bound of paragraphs, hard-split pieces and one possible
        unit per line, four bytes per codepoint, and eight vector copies across encoding, reuse assembly,
        both projections and publication blobs.
        `vector_page_bytes` already holds the page's text and lines, so only the title is added, which
        every chunk repeats: at most one chunk per line and per 250 characters.
        Pass the width only before timed segmentation, which encodes one window of lines per line, and
        a few at the ends, and holds up to three copies of those vectors. For every other page
        `check_projections` charges the vectors of the actual cut before any encode.
        """
        body = page.body or ""
        chunks = body.count("\n") + (len(body) + 249) // 250 + 1
        titles = 4 * chunks * len((page.title or "").encode("utf-8"))
        general = (
            self.parser_bytes + 4 * len(body.encode("utf-8")) + titles
            + (chunks + _source_line_bound(self.source)) * (4096 + 8 * max(1, vector_dim) * 4)
        )
        vectors = self.vector_page_bytes
        if vectors is not None:
            vectors += titles
            if vector_dim:
                windows = _source_line_bound(body) + 8
                vectors += 8 * max(text_in_memory(body), len(body.encode("utf-8")))
                vectors += _window_vectors_bytes(windows, vector_dim)
        return self._lower(general, vectors) + self.reuse_allowance

    def check_projections(self, chunks: list[str], units: list[Any], *, vector_dim: int) -> None:
        """Charge the bounded, actual shape before reuse, encoding or blobs.

        A page that is only prepared for vectors has at most two copies of a vector alive at once: the
        fresh vectors and the array that joins them with reused ones, or the finished array and the
        unit rows made from it.
        """
        count = len(chunks) + len(units)
        text_bytes = sum(len(text.encode("utf-8")) for text in chunks)
        text_bytes += sum(len(unit.content.encode("utf-8")) for unit in units)
        width = 4 * max(1, vector_dim)
        general = self.parser_bytes + 4 * text_bytes + count * (4096 + 8 * width)
        vectors = self.vector_page_bytes
        if vectors is not None:
            vectors += 2 * text_bytes + count * (_VECTOR_ROW_BYTES + 2 * width)
        self.reserve(self._lower(general, vectors) + self.reuse_allowance)

    @contextlib.contextmanager
    def set_apart(self, amount: int):
        """Keep `amount` of this reservation through a `release` of the rest."""
        with parser_preparation(0) as kept:
            self.hand_over(kept, amount)
            yield
            kept.hand_over(self, amount)

    def hand_over(self, other: SemanticPreparation, amount: int) -> None:
        """Move `amount` of this reservation to `other`, for what outlives the preparation."""
        with _preparation_lock:
            moved = min(amount, self.reserved)
            self.reserved -= moved
            other.reserved += moved

    def release(self) -> None:
        global _preparation_bytes
        with _preparation_lock:
            _preparation_bytes -= self.reserved
            self.reserved = 0


@contextlib.contextmanager
def parser_preparation(
    source_bytes: int, *, limit_bytes: int | None = None,
    check: Callable[[], None] | None = None,
):
    """Hold the shared reservation while a bounded source is read and parsed.

    The full file size selects the existing policy; only bytes read are charged.
    """
    bulk = source_bytes > 1024 or _MODEL_WORK.get()[0] == "bulk"
    preparation = SemanticPreparation(source_bytes, bulk=bulk, limit_bytes=limit_bytes, check=check)
    try:
        yield preparation
    finally:
        preparation.release()


@contextlib.contextmanager
def semantic_preparation(
    vault_root: Path, path: Path, *, source_limit: int | None = None,
    limit_bytes: int | None = None, check: Callable[[], None] | None = None,
    expected_hash: str | None = None, vectors: bool = False,
):
    """Reserve before source/parse allocations; never wait for memory capacity.

    `vectors` is for a caller that only prepares the page's vectors (`SemanticPreparation.hold`).
    """
    from . import freshness, vault
    from .vault_store import read

    if check is not None:
        check()
    with read.request_snapshot(vault_root):
        if check is not None:
            check()  # the snapshot may have waited on the store
        rel = path.relative_to(vault_root).as_posix()
        stored = read.owned_meta(vault_root, rel)
        signature = None if stored is not None else freshness.stat_signature(path)
        info = None if stored is not None else path.stat()
        source_bytes = stored.size if stored is not None else info.st_size
        with parser_preparation(source_bytes, limit_bytes=limit_bytes, check=check) as preparation:
            preparation.reserve_source(source_bytes, source_limit=source_limit)
            if check is not None:
                check()
            source, preparation.guard = vault.read_bounded_guarded_bytes(
                vault_root, rel, limit=source_bytes,
                **({"expected_hash": expected_hash} if expected_hash is not None else {}),
            )
            if len(source) != source_bytes or (
                stored is None and freshness.stat_signature(path) != signature
            ):
                raise OSError("semantic input changed during preparation")
            preparation.signature = signature
            preparation.mtime_ns = stored.mtime_ns if stored is not None else info.st_mtime_ns
            preparation.mtime = stored.mtime if stored is not None else info.st_mtime
            preparation.hold(source, vectors=vectors)
            yield preparation


def semantic_preparation_status() -> dict[str, int]:
    with _preparation_lock:
        return {
            "budget_bytes": SEMANTIC_PREPARATION_BYTES,
            "small_reserve_bytes": SEMANTIC_SMALL_RESERVE_BYTES,
            "source_max_bytes": SEMANTIC_SOURCE_MAX_BYTES,
            "reserved_bytes": _preparation_bytes,
            "peak_reserved_bytes": _preparation_peak,
        }


def lifespan(inner=None):
    """Wrap local and hosted FastMCP lifespans with the shared sync-worker limit."""

    @asynccontextmanager
    async def _lifespan(server):
        import anyio

        anyio.to_thread.current_default_thread_limiter().total_tokens = resolve_policy().sync_workers
        if inner is None:
            yield {}
            return
        async with inner(server) as state:
            yield state

    return _lifespan


def lower_background_priority(*, platform: str | None = None) -> bool:
    """Best-effort lower priority for disposable media work, reporting success."""
    global _background_priority_applied
    chosen = platform or os.name
    try:
        if chosen == "nt":
            import ctypes

            handle = ctypes.windll.kernel32.GetCurrentProcess()
            _background_priority_applied = bool(
                ctypes.windll.kernel32.SetPriorityClass(handle, 0x00004000)
            )  # BELOW_NORMAL_PRIORITY_CLASS
        elif chosen == "posix":
            os.nice(10)
            _background_priority_applied = True
        else:
            _background_priority_applied = False
    except OSError:
        _background_priority_applied = False
    return _background_priority_applied


def available_memory() -> int | None:
    """Bytes of memory a new process can have, or None when the host does not say.

    `MemAvailable` where the kernel reports it (Linux); elsewhere the free
    physical pages, which leave out reclaimable cache and so read low.
    """
    try:
        with open(_MEMINFO, encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return None


def cgroup_memory_headroom(*, cache_in_use: bool = True) -> int | None:
    """Bytes this process's cgroup may still grow before its nearest limit, or None.

    The limit is the smaller of `memory.high` (throttle) and `memory.max` (hard cap). Use is
    the working set: `memory.current` less `inactive_file`, the cache the kernel reclaims
    before it throttles. With `cache_in_use=False` the recently read file cache is left out too:
    the kernel also drops it before it kills a process, at the price of reading it again. None
    where the host has no cgroup v2 hierarchy or the cgroup sets no limit.
    """
    reclaimable = {"inactive_file"} if cache_in_use else {"inactive_file", "active_file"}
    try:
        line = next(
            entry for entry in _PROC_CGROUP.read_text(encoding="ascii").splitlines()
            if entry.startswith("0::")
        )
        group = _CGROUP_ROOT / line[3:].lstrip("/")
        limits = []
        for name in ("memory.high", "memory.max"):
            try:
                value = (group / name).read_text(encoding="ascii").strip()
            except OSError:
                continue
            if value != "max":
                limits.append(int(value))
        if not limits:
            return None
        used = int((group / "memory.current").read_text(encoding="ascii").strip())
        try:
            for stat in (group / "memory.stat").read_text(encoding="ascii").splitlines():
                key, _, amount = stat.partition(" ")
                if key in reclaimable:
                    used -= int(amount)
        except OSError:
            pass
        return min(limits) - used
    except (OSError, StopIteration, ValueError):
        return None


def memory_short(floor_bytes: int, *, cache_in_use: bool = True) -> bool | None:
    """Whether the host or this process's cgroup has less than `floor_bytes` to give.

    None when neither reports, so a caller chooses its own default. `cache_in_use` is
    `cgroup_memory_headroom`'s.
    """
    readings = [value for value in (available_memory(), cgroup_memory_headroom(cache_in_use=cache_in_use))
                if value is not None]
    if not readings:
        return None
    return min(readings) < floor_bytes


def peak_rss_bytes() -> int | None:
    """This process's peak resident memory in bytes, or None when the host does not say.

    `VmHWM` where the kernel reports it (Linux); elsewhere `ru_maxrss`, which is
    bytes on macOS and kilobytes on the other Unixes.
    """
    try:
        with open(_PROC_STATUS, encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        import resource

        peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except (ImportError, OSError, ValueError):
        return None
    return peak if sys.platform == "darwin" else peak * 1024


def effective_online_cpus() -> int:
    """Use the process-visible CPU set, with one as a safe fallback."""
    try:
        count = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        count = os.cpu_count() or 1
    return max(1, count)


def systemd_cpu_quota(online_cpus: int | None = None) -> str:
    """Reserve at least half the host and cap one cell at four cores."""
    online = max(1, online_cpus if online_cpus is not None else effective_online_cpus())
    return f"{min(400, 50 * online)}%"


def status() -> dict[str, object]:
    """Return allocation-free compute budgets and scheduling posture."""
    policy = resolve_policy()
    online_cpus = effective_online_cpus()
    return {
        **policy.__dict__,
        "semantic_preparation": semantic_preparation_status(),
        "background_priority": {
            "requested": "media-child-best-effort-lowered",
            "current_process": (
                "applied"
                if _background_priority_applied is True
                else "not_applied"
                if _background_priority_applied is False
                else "unverified"
            ),
        },
        "systemd": {
            "cpu_weight": SYSTEMD_CPU_WEIGHT,
            "cpu_quota": systemd_cpu_quota(online_cpus),
            "online_cpus": online_cpus,
        },
    }


def evaluate_active_envelope(
    *,
    cpu_samples: list[float] | None,
    duration_seconds: float,
    quota_percent: int,
    health_latencies: list[float] | None,
) -> dict[str, object]:
    """Evaluate deterministic process-tree CPU and probe observations for the release gate."""
    if not cpu_samples or len(cpu_samples) < 2:
        return {"ok": False, "failures": ["CPU metrics are unreadable"]}
    if duration_seconds <= 0:
        return {"ok": False, "failures": ["CPU sample duration is unreadable"]}
    failures: list[str] = []
    cpu_cores = (cpu_samples[-1] - cpu_samples[0]) / duration_seconds
    allowed_cores = quota_percent / 100 + 0.25
    if cpu_cores > allowed_cores:
        failures.append(f"cpu rate {cpu_cores:.2f} cores exceeds {allowed_cores:.2f}")
    if not health_latencies:
        failures.append("health/status probe metrics are unreadable")
    elif max(health_latencies) >= 1:
        failures.append("health/status probe latency exceeds 1 second")
    return {"ok": not failures, "failures": failures}
