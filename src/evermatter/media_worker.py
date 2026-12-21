"""Durable, disposable media extraction runtime.

When a media binary is uploaded without text, `preserve()` writes a `pending` stub sidecar
and the `/upload` route enqueues a job here. A single background thread (the GPU is
serialized) runs ASR/OCR/PDF extraction (`extract.extract_text`), writes the transcript into
the sidecar (`preserve.update_sidecar_extraction`) and re-embeds it — so the 201 returns
immediately and the binary becomes searchable shortly after.

The long-lived service is a lightweight supervisor. Product mode records jobs in a
SQLite ledger and starts one child process per vault on demand. The child serializes
heavy work, stays warm for a bounded burst, then exits so RAM and accelerator contexts
are returned to the host. Inline mode preserves a deterministic test/debug path.
"""

from __future__ import annotations

import base64
import collections
import contextlib
import functools
import hashlib
import importlib.util
import inspect
import logging
import os
import queue
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    __version__,
    asr_runtime,
    backoff,
    capture_metadata,
    cuda_containment,
    deferred_index,
    embeddings,
    epistemic_graph,
    extract,
    extraction_parts,
    foreground_activity,
    foreground_priority,
    graph_sync,
    index_sync,
    media_brakes,
    media_engines,
    media_jobs,
    media_publication,
    media_slot_client,
    media_types,
    originals,
    preserve,
    prior_extraction,
    provenance,
    recall_policy,
    resource_status,
    runtime_resources,
    scene_frames,
    semantic_segments,
    speech_tracks,
    transcript_links,
)
from .asr_facts import LANGUAGE_MODE_MULTILINGUAL, AsrFacts
from .backfill import iter_kb_files
from .capture_metadata import CaptureFacts
from .cli_ops import OpError
from .governance import projected_retrieval
from .governance.principal import owner_local_thread
from .kbdir import managed_root
from .media_jobs import (
    BLOCKED,
    FAILED,
    MediaJobStore,
    is_guarded_sidecar_sharing_violation,
    pid_alive,
)
from .media_jobs import (
    MediaJob as _Job,
)
from .media_worker_child import _reap_group
from .ocr_facts import OcrFacts, engine_with_ocr_text
from .vault import (
    MISSING_CONTENT_HASH,
    ContentHashMismatchError,
    DeferredGraphCompletion,
    PathGuardError,
    PlannedWrite,
    batch_atomic_write,
    content_hash,
    parse_frontmatter,
    post_commit_batch_fanout,
    read_guarded_text,
)
from .vault_store import mode as store_mode
from .writer_lease import TRANSIENT_WRITER_CODES, get_manager

log = logging.getLogger(__name__)

#: What a guarded unit (``MediaWorker._holding_boundary``) returns when it stopped before its
#: commit, and when a failure commit should try again. ``_BUSY`` is the helper's own answer when the
#: vault boundary stayed busy in a store-mode vault, which leaves the work for a later pass.
_STOPPED = object()
_RETRY = object()
_BUSY = object()
#: What `_commit_scene_work` returns when a deeper pass's batch failed and ended its request (D15).
_PASS_ENDED = object()
#: The boundary operation of every pending-page write.
_PRESENTATION = "background_media_pending_presentation"

_MEDIA_TYPE_RE = re.compile(r"(?m)^media_type:\s*(\S+)\s*$")
_EVIDENCE_FILE_RE = re.compile(r"(?m)^evidence_file:\s*(.+?)\s*$")
_PENDING_MARKER = "extracted_by: pending"
_MAX_IDENTITY_HASH_BYTES = 8 * 1024 * 1024


def _is_canonical_sidecar(sidecar: Path, binary: Path) -> bool:
    """Whether `sidecar` is the one sidecar `binary` owns (`<binary>.md`, beside it).

    Case-insensitive on the directory because a vault-relative `evidence_file:`
    need not match the on-disk casing.
    """
    if sidecar.name != binary.name + ".md":
        return False
    return os.path.normcase(str(sidecar.parent)) == os.path.normcase(str(binary.parent))
_COMPLETE = "complete"
_HANDOFF = "handoff"
_STALE = "stale"
_PREVIEW_SETTLEMENT = "preview_settlement"
_PREVIEW_SETTLEMENT_ATTEMPTS = 3
# A hydration failure that returns the job to the queue with no attempt spent (D3, M4).
_RETURNED = "returned"
#: What `MediaWorker._run_clip` reports of a video's scene frames: handed to the parent, which commits
#: them, or waiting for a vault boundary that stayed busy.
_SCENES_HANDED_OFF = "scenes_handed_off"
_SCENES_BUSY = "scenes_busy"
#: How long an inline worker waits before it runs again a re-detection that met a busy boundary.
_INLINE_SCENE_RETRY_SECONDS = 30.0
_RENDERER_ACTION = "check the timestamp renderer, then retry"
_FAILED_ACTION = "repair or replace the media artifact, then retry"
_TRACKS_ACTION = "reprocess the recording with its tracks"
_LANGUAGE_ACTION = (
    "choose a language the speech model supports and process the file again with reprocess, "
    "or correct EVERMATTER_ASR_LANGUAGE"
)
_COMPUTE_RUNTIME_ACTION = (
    "repair the CUDA/cuBLAS/cuDNN runtime or explicitly select bounded CPU, then retry"
)
_TRANSIENT_OPERATION_CODES = TRANSIENT_WRITER_CODES
_FOLLOWER_RECHECK_SECONDS = 5.0
#: A coordinator URL that answers but does not serve the lease contract returns
#: the same answer to every request, so the follower cadence buys nothing and
#: costs a request every five seconds per server process, indefinitely. Slow
#: enough that a stuck deployment is quiet; short enough that fixing the URL
#: takes effect without a restart (#550).
_CONTRACT_ABSENT_RECHECK_SECONDS = 300.0
_TRANSIENT_EXIT_CODE = 75
_LOCK_UNAVAILABLE_EXIT_CODE = 76
#: The child hit its data-segment limit. Under the brakes every child runs one job
#: and exits, so each counted failure starts in a fresh child.
_MEMORY_RECYCLE_EXIT_CODE = 77
#: The cell had no room for the next job's anonymous-memory budget.
_MEMORY_WAIT_EXIT_CODE = 78
#: The child started without write authority and claimed nothing. Unlike a transient
#: stop mid-job, repeating it at a fixed pace spawns a process every few seconds for
#: as long as the writer lease is elsewhere, so the supervisor backs off.
_AUTHORITY_UNAVAILABLE_EXIT_CODE = 79
#: The child claimed a job that needs more anonymous memory than the node slot it was
#: started under reserves (an interrupted job it recovered, say). It ran nothing and
#: counted no stop; the supervisor gives the slot back and asks for the right size.
_SLOT_TOO_SMALL_EXIT_CODE = 80
#: The child found the GPU busy for the speech engine and left only speech work pending. The
#: jobs are still pending: nothing is blocked, and the supervisor starts the next child later.
_GPU_BUSY_EXIT_CODE = 81
#: The exit statuses of the parent-child protocol above. A child that exits with one decided
#: what happens to its job itself; any other non-zero status ends the job as a crash does.
_PROTOCOL_EXIT_CODES = frozenset({
    _TRANSIENT_EXIT_CODE,
    _LOCK_UNAVAILABLE_EXIT_CODE,
    _MEMORY_RECYCLE_EXIT_CODE,
    _MEMORY_WAIT_EXIT_CODE,
    _AUTHORITY_UNAVAILABLE_EXIT_CODE,
    _SLOT_TOO_SMALL_EXIT_CODE,
    _GPU_BUSY_EXIT_CODE,
})
#: The POSIX signals that ask a process to end: a service manager's stop, an operator's kill,
#: a closed terminal. A child that dies by one was told to stop, which says nothing about its
#: job. SIGKILL is not one: the kernel's out-of-memory kill also sends it, and a file that drives
#: the child into it every time is a file that kills it. Windows has no SIGHUP.
_STOP_REQUEST_SIGNALS = frozenset(
    {signal.SIGTERM, signal.SIGINT, *((signal.SIGHUP,) if hasattr(signal, "SIGHUP") else ())}
)
#: Relaunch delay after consecutive authority refusals: from the follower cadence,
#: doubling to this ceiling, so a lease that frees up still starts work within it.
_AUTHORITY_BACKOFF_MAX_SECONDS = 60.0
#: How long the supervisor waits for room after a refusal or a memory stop. Long
#: enough for reclaim or a checkpoint to finish; a pending job costs only latency.
_MEMORY_WAIT_SECONDS = 15.0
#: The memory-blocked retry: first after a minute, doubling to half an hour while
#: pressure stays high, and back to a minute once pressure clears or a job completes.
#: A cell under lasting pressure is asked rarely, and a passing spike costs a minute.
_MEMORY_RECOVERY_SECONDS = 60.0
_MEMORY_RECOVERY_MAX_SECONDS = 1800.0
_TRANSIENT_RECHECK_SECONDS = 5.0
#: How long the supervisor waits before it asks again whether a busy GPU has freed up. Each ask
#: costs one child process, and another process holding the GPU can last for hours.
_GPU_BUSY_RECHECK_SECONDS = 60.0
#: A media child killed by a signal it did not get from the supervisor (a native library fault, the
#: kernel's memory killer) leaves its job to run again. The restart delay doubles from the plain
#: failure delay to this ceiling, so a job that always kills its child costs one start per ceiling.
_CHILD_CRASH_BACKOFF_MAX_SECONDS = 300.0
_LOCK_UNAVAILABLE_RECHECK_SECONDS = 30.0
#: How long the supervisor waits to read a layout that it could not read again. A child binds the layout before it
#: claims a job, so it would only exit; the read costs a few stats, and a record that a person fixes counts within it.
_LAYOUT_RECHECK_SECONDS = 30.0
#: How long the supervisor sleeps between passes.  Deliberately unchanged: the
#: cost being removed below is the store open, not the wakeup, and stretching
#: this is what would actually delay a job.
_SUPERVISE_POLL_SECONDS = 0.5
#: How often the supervisor checks the eviction target between jobs (D3, M3).
EVICTION_INTERVAL_SECONDS = 60.0


class _SceneRequest(NamedTuple):
    """A video's re-detection request as a job reads it before its scene work (D6).

    `count` is the number of requests made so far; a finish or failure clears only the request of that count.
    `window` is a deeper pass's range and gap (D15), None for a plain request.
    """

    waiting: bool
    count: int
    window: media_jobs.SceneWindow | None = None


class _EvictionRequest(NamedTuple):
    """A refused request's room: the free bytes it asks the volume to reach, when it was first asked (its one
    expiry), the earliest next pass, and whether the evictable copies were found to reach the target (None: unchecked)."""

    free_target: int
    asked_at: float
    ready_at: float
    covered: bool | None = None


#: Vaults whose refused write asked for an eviction pass, each with the largest free target that a refused request
#: still needs. A refusal answers at once and frees nothing itself; the supervisor takes the request on its next
#: poll, so the pass runs off the request. A request stays until the volume reaches its target, it expires, or the
#: copies cannot cover it.
_EVICTION_REQUESTS: dict[str, _EvictionRequest] = {}
_EVICTION_REQUESTS_LOCK = threading.Lock()
#: The supervisors of this process, by vault: only one of them can take a request made in this process.
_SUPERVISED: dict[str, int] = {}
#: A request outlives its refusal only this long. The caller retries within it or the need has changed, and a
#: stale target would make a later pass evict room that nobody asked for.
_EVICTION_REQUEST_TTL_SECONDS = 600.0
#: How long a request that a pass could not advance waits before the next pass: the store may answer, or a copy
#: may fall idle, by then.
_EVICTION_HELD_RETRY_SECONDS = 5.0


@contextlib.contextmanager
def _supervising(vault_root: Path):
    """Mark this process as running a supervisor for the vault, the only kind that takes an eviction request."""
    key = str(Path(vault_root).resolve())
    with _EVICTION_REQUESTS_LOCK:
        _SUPERVISED[key] = _SUPERVISED.get(key, 0) + 1
    try:
        yield
    finally:
        with _EVICTION_REQUESTS_LOCK:
            _SUPERVISED[key] -= 1
            if not _SUPERVISED[key]:
                del _SUPERVISED[key]


def eviction_worker_present(vault_root: Path) -> bool:
    """Whether a supervisor in this process takes eviction requests for the vault.

    A request lives in this process only. A refusal raised elsewhere (a media child, a command, or a process
    whose media runtime is off) cannot wake the worker, and must not say that it did.
    """
    with _EVICTION_REQUESTS_LOCK:
        return str(Path(vault_root).resolve()) in _SUPERVISED


def request_eviction(vault_root: Path, free_target: int) -> None:
    """Ask this process's supervisor for eviction passes until the volume has ``free_target`` bytes free.

    The target is absolute: the refusal's free space plus its shortfall. Requests for one vault coalesce into one,
    which keeps the largest target and the first ask's expiry; each vault holds one entry, so the registry is
    bounded by the vaults this process serves. A target that grew needs its coverage checked again.
    """
    key = str(Path(vault_root).resolve())
    if free_target <= 0:
        return
    now = _clock()
    with _EVICTION_REQUESTS_LOCK:
        held = _EVICTION_REQUESTS.get(key)
        if held is None or now - held.asked_at >= _EVICTION_REQUEST_TTL_SECONDS:
            _EVICTION_REQUESTS[key] = _EvictionRequest(int(free_target), now, now)
        else:
            grew = free_target > held.free_target
            _EVICTION_REQUESTS[key] = held._replace(
                free_target=max(held.free_target, int(free_target)), ready_at=min(held.ready_at, now),
                covered=None if grew else held.covered)


def _eviction_request(vault_root: Path) -> _EvictionRequest | None:
    """The request that the pass about to run must serve; None when nothing is waiting or it expired."""
    key = str(Path(vault_root).resolve())
    with _EVICTION_REQUESTS_LOCK:
        held = _EVICTION_REQUESTS.get(key)
        if held is not None and _clock() - held.asked_at >= _EVICTION_REQUEST_TTL_SECONDS:
            del _EVICTION_REQUESTS[key]
            return None
        return held


def _eviction_pending(vault_root: Path) -> bool:
    """Whether an unexpired request is due for a pass."""
    held = _eviction_request(vault_root)
    return held is not None and held.ready_at <= _clock()


def _settle_eviction(vault_root: Path, request: _EvictionRequest, *, reached: bool = False,
                     covered: bool | None = None, progressed: bool = False) -> None:
    """Record what a pass did for ``request``: drop it when its target is reached or its copies cannot cover it, wait
    a few seconds when the pass advanced nothing, or go on at once. A request that grew meanwhile is left as merged."""
    key = str(Path(vault_root).resolve())
    with _EVICTION_REQUESTS_LOCK:
        held = _EVICTION_REQUESTS.get(key)
        if held is None or held.free_target != request.free_target:
            return
        if reached or covered is False:
            del _EVICTION_REQUESTS[key]
        elif covered:
            _EVICTION_REQUESTS[key] = held._replace(covered=True)
        elif not progressed:
            _EVICTION_REQUESTS[key] = held._replace(ready_at=_clock() + _EVICTION_HELD_RETRY_SECONDS)


#: The handed-off offloads and scene frames one pass of the hand-off thread takes; the next pass takes the rest.
_HANDOFF_PASS_LIMIT = 32
#: Backstop for the writes a signature comparison cannot separate from its own.
#: Two of them: a foreign worker pid dying without writing anything at all, and
#: a commit that lands between `needs_worker()`'s read and the signature taken
#: after it -- or within the filesystem's mtime tick of it, measured at ~3.9ms
#: here -- which is then folded into the recorded signature and looks settled.
#: Neither can starve a job; both are bounded by this interval rather than by
#: the 0.5s pass.  It is a real net, not a formality: with the signature
#: defeated, this is the only thing that starts a worker at all.
#:
#: This is the floor.  Each idle re-check doubles the next interval up to
#: `_SUPERVISE_FORCED_RECHECK_MAX_SECONDS`, because the re-check opens the store
#: through the full SQLite owner path, which a 0.108.0 cloud cell paid every
#: 5 s for as long as it stayed idle.  Work, a store change or an in-process
#: enqueue put it back here.
_SUPERVISE_FORCED_RECHECK_SECONDS = 5.0
#: The idle back-off's ceiling, and so the longest a write the signature misses
#: can wait for a worker after a long quiet spell.
_SUPERVISE_FORCED_RECHECK_MAX_SECONDS = 60.0
#: SQLite writes land in the WAL and SHM long before the main file is
#: checkpointed, so a freshness signature that reads only the database file
#: would miss every enqueue it exists to catch.
_JOB_STORE_SUFFIXES = ("", "-wal", "-shm", "-journal")
#: The polling clock; a seam for tests.
_clock = time.monotonic


def _job_store_signature(store: MediaJobStore) -> tuple[object, ...] | None:
    """Stat the job store's SQLite family without opening or locking anything.

    `needs_worker()` opens the store, and opening it takes the reserved-identity
    mutation boundary twice -- once on the gate, once on the `media-jobs-store`
    domain.  On an idle cell that ran several times a second forever.  A store
    that nobody has written to cannot have acquired work, and every writer in
    every process moves this signature, so comparing it is a sound and lock-free
    way to skip the open.

    Returns `None` when the signature cannot be read, which callers must treat
    as "unknown" and fall back to the real check -- never as "unchanged".
    """
    try:
        signature: list[object] = []
        for suffix in _JOB_STORE_SUFFIXES:
            path = Path(f"{store.path}{suffix}")
            try:
                info = os.lstat(path)
            except FileNotFoundError:
                signature.append(None)
            else:
                signature.append((info.st_mtime_ns, info.st_size, info.st_ino))
        return tuple(signature)
    except OSError:
        return None


def _ledger_busy(error: BaseException) -> bool:
    """Whether `error` says only that the job ledger is busy now, so a later pass can outlast it.

    Opening the ledger can meet contention that is not SQLite's: the identity guard before it refuses
    with a retryable `OpError` while another holder keeps its domain. Every other error is a failure.
    """
    if isinstance(error, OpError):
        # The refusal's own declaration of "not now", as `MUTATION_BUSY` carries it.
        return error.details.get("status") == "retryable"
    # The lexical store's SQLite triage, reused rather than copied; imported only once an error needs it.
    from . import lexstore

    return isinstance(error, sqlite3.Error) and lexstore.classify_sqlite_error(error) == "transient"


def _module_findable(name: str | None) -> bool:
    """Whether `name` resolves without importing it; an unnamed wait keeps the old check."""
    if not name:
        return True
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _writer_authority_available() -> bool:
    """Derived from :func:`_probe_writer_authority`, never a second probe.

    The supervisor needs the refusing code to pick a recheck cadence and other
    callers need only the boolean. Keeping one seam means a test that stubs
    either reaches both; two independent probes meant a stub of this one left
    the real one running, and its assertion fired on the supervisor thread
    where pytest could only report it as a warning.
    """
    return _probe_writer_authority() is None


def _probe_writer_authority() -> str | None:
    """The code refusing write authority, or ``None`` when this replica holds it."""
    try:
        # cause="probe": an availability poll must not count as write activity
        # for the lease idle-release timer.
        get_manager().ensure_writer(cause="probe")
    except OpError as exc:
        if exc.code in _TRANSIENT_OPERATION_CODES:
            return exc.code
        raise
    return None


def _authority_recheck_seconds(code: str) -> float:
    if code == "WRITER_COORDINATOR_CONTRACT_ABSENT":
        return _CONTRACT_ABSENT_RECHECK_SECONDS
    return _FOLLOWER_RECHECK_SECONDS


@dataclass(frozen=True)
class _ProcessOutcome:
    state: str
    error: str | None = None
    blocked_reason: str | None = None


def _settle_known_preview(store: MediaJobStore, job: _Job, error: str | None) -> _ProcessOutcome:
    """Keep a known preview outcome when the exact-claim write has to wait."""
    try:
        store.finish_preview(job, error=error, recover_install=False)
    except (sqlite3.Error, OpError) as refusal:
        if not _ledger_busy(refusal):
            raise
        return _ProcessOutcome(_PREVIEW_SETTLEMENT, error)
    return _ProcessOutcome(_COMPLETE)


def _hydration_outcome(error: Exception) -> _ProcessOutcome:
    """Map a failure to bring a job's original onto the volume (D3, M4).

    Transport and capacity failures return the job, and an original larger than the
    whole capacity blocks it. Any other error, a verification mismatch included,
    propagates and fails the job.
    """
    from . import media_store

    assert isinstance(error, media_store.MediaStoreError)
    if error.code in media_store.RETRYABLE_HYDRATION_CODES:
        return _ProcessOutcome(_RETURNED, str(error))
    if error.code == media_store.HYDRATION_TOO_LARGE_CODE:
        return _ProcessOutcome(BLOCKED, str(error), media_jobs.HYDRATION_TOO_LARGE)
    raise error


#: How a failed offload settles: it waits for shared capacity or a busy writer and spends no attempt
#: (`_OFFLOAD_WAIT`), or it fails (`_OFFLOAD_FAIL`).
_OFFLOAD_WAIT = "wait"
_OFFLOAD_FAIL = "fail"
# What a page says, and a waiting job records, while its original changed under a result that was computed from it.
_ORIGINAL_CHANGED = "media identity changed"


def _offload_disposition(error: BaseException) -> str:
    """The one rule for an offload's failure, which the child and the serving process both settle by.

    The child's `run_child` also defers any stage's transient `OpError`, by the same codes.
    """
    from . import media_store

    if isinstance(error, media_store.MediaStoreError) and error.code == media_store.STORE_BUSY_CODE:
        return _OFFLOAD_WAIT  # D12, choice 3: a wait for the shared capacity spends no attempt
    if isinstance(error, media_store.StoreDeadlineExpired):
        return _OFFLOAD_WAIT  # a slow store answers on a later try; a configuration fault still fails
    if isinstance(error, OpError) and error.code in _TRANSIENT_OPERATION_CODES:
        return _OFFLOAD_WAIT
    return _OFFLOAD_FAIL


def _offload_wait_reason(error: BaseException) -> str:
    """The row's error while an offload waits: what it waits for, then the error's first line."""
    first = str(error).splitlines()[0] if str(error) else type(error).__name__
    return f"waiting for the media store: {first}"


def _stale_original_reason(identity: object | None) -> str:
    """Why a result of an original that changed, or that `identity` None says cannot be read, ended stale."""
    return media_jobs.STALE_ORIGINAL_UNREADABLE if identity is None else media_jobs.STALE_ORIGINAL_CHANGED


def _content_digest(path: Path) -> str | None:
    """Small-file optimistic identity used to protect a sidecar commit."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _target_digest(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _evidence_version_or_none(content: str) -> str | None:
    try:
        return provenance.evidence_version(content)
    except ValueError:
        # Invalid metadata retains exact-byte protection; two invalid versions never match.
        return None


def _basis_version_or_none(content: str) -> str | None:
    """The evidence version of the page a media result is computed from, without its custody keys.

    The offload commits the original's store reference to the page while an extraction of that original runs; the
    extraction neither reads nor writes custody keys (`originals.CUSTODY_FIELDS`), so that write leaves its result current.
    """
    try:
        return provenance.evidence_version(content, excluding=originals.CUSTODY_FIELDS)
    except ValueError:
        return None  # as `_evidence_version_or_none`: exact bytes still protect the page


def _sidecar_input_matches(content: str, expected_hash: str, expected_version: str | None) -> bool:
    """Whether `content` is the page a result was computed from: the same bytes, or the same basis version."""
    return content_hash(content) == expected_hash or (
        expected_version is not None and _basis_version_or_none(content) == expected_version
    )


def _sidecar_target_matches(content: str, target_hash: str, target_version: str | None) -> bool:
    """Whether `content` is the page a publication prepared: the same bytes, or the same evidence version."""
    return content_hash(content) == target_hash or (
        target_version is not None and _evidence_version_or_none(content) == target_version
    )


def _result_basis_holds(
    content: str,
    *,
    media_type: str,
    replaces: str | None,
    expected_hash: str,
    expected_version: str | None,
) -> bool:
    """Whether a computed result still applies to the sidecar as it stands now.

    An ordinary result applies to the exact sidecar it was computed from. A reprocess
    result replaces one extraction, so it applies while that extraction is still the
    sidecar's own, whatever else touched the sidecar during a long compute: the write
    itself still compares the bytes it replaces, so no edit is lost.
    """
    if replaces is None:
        return _sidecar_input_matches(content, expected_hash, expected_version)
    from . import media_processing

    return (
        media_processing.has_completed_transcript(content, media_type=media_type)
        and prior_extraction.extraction_digest(content) == replaces
    )


def _result_key(result: media_jobs.MediaJobResult) -> tuple[int, int]:
    """The identity of a recorded result: its job and the claim that produced it."""
    return (result.job_id, result.claim_revision)


def _result_replaces(result: media_jobs.MediaJobResult) -> str | None:
    """Set only by a reprocess: the extraction this result replaces."""
    return result.payload.get("replaces") if result.kind == "extraction" else None


def _result_basis_holds_for(result: media_jobs.MediaJobResult, content: str) -> bool:
    return _result_basis_holds(
        content,
        media_type=result.job.media_type,
        replaces=_result_replaces(result),
        expected_hash=result.sidecar_before_hash,
        expected_version=result.sidecar_before_evidence_version,
    )


@dataclass(frozen=True, slots=True)
class _StagedResult:
    """A result whose writes join the batch commit, with the receipts and parts it owes."""

    result: media_jobs.MediaJobResult
    writes: tuple[PlannedWrite, ...]
    receipts: list[deferred_index.DeferredReceipt]
    surplus: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class _TerminalResult:
    """A result that ends in a recorded failure and writes no page."""

    result: media_jobs.MediaJobResult
    state: str
    error: str


def _sidecar_is_pending(path: Path) -> bool:
    try:
        return "\nprocessing_state: pending\n" in path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False


def _stat_identity(path: Path) -> tuple[int, int, int, int, int] | None:
    """Cheap parent-media identity that is safe to revalidate while locked."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _binary_identity(
    path: Path,
    *,
    vault_root: Path | None = None,
) -> tuple[tuple[int, int, int, int, int], str | None] | None:
    """Stable media identity: bounded content hash, stat fallback for large files.

    A shared original has no file at its logical path: with `vault_root`, its identity is its immutable
    pool object, whose digest the filing's binding already records.
    """
    held, digest = path, None
    before = _stat_identity(path)
    if before is None and vault_root is not None:
        from . import originals

        shared = originals.pooled(vault_root, path)
        if shared is None:
            return None
        held, digest = shared.local_path, shared.binary_sha256
        before = _stat_identity(held)
    if before is None:
        return None
    if before[2] > _MAX_IDENTITY_HASH_BYTES:
        return (before, None)
    digest = digest or _content_digest(held)
    if digest is None or _stat_identity(held) != before:
        return None
    return (before, digest)


def _result_binary_identity(
    identity: tuple[tuple[int, int, int, int, int], str | None]
) -> dict[str, object]:
    return {"stat": list(identity[0]), "sha256": identity[1]}


def _within_result_limit(text: str, name: str) -> str:
    """`text`, or as much of its start as one result carries, then a line that says the rest is cut.

    The original keeps the whole content; the cut is visible on the page and in the log.
    """
    limit = media_jobs.MAX_EXTRACTED_TEXT_BYTES
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    marker = (
        f"\n\n[... truncated: kept the first {limit:,} of {len(raw):,} bytes of extracted text; "
        "the whole content is in the original ...]"
    )
    kept = raw[: limit - len(marker.encode("utf-8"))].decode("utf-8", errors="ignore").rstrip()
    log.warning(
        "extracted text of %s is %d bytes, over the %d-byte limit of one result; kept its start", name, len(raw), limit
    )
    return kept + marker


class MediaWorker:
    """Media supervisor with process-default and inline execution modes."""

    def __init__(
        self,
        vault_root: Path,
        *,
        execution_mode: str | None = None,
        idle_seconds: float | None = None,
    ) -> None:
        from . import media_store

        self._vault_root = vault_root
        #: The owner census that consecutive offloads share; it ends when this worker has no job left (D10).
        self._offload_batch = media_store.OffloadBatch(vault_root)
        selected = execution_mode or media_engines.worker_mode()
        if selected not in {"process", "inline"}:
            raise ValueError("media worker mode must be process or inline")
        self._execution_mode = selected
        self._idle_seconds = idle_seconds if idle_seconds is not None else idle_seconds_setting()
        self._q: queue.Queue[_Job | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._clip_index = embeddings.get_clip_index(vault_root)
        self._store = MediaJobStore(vault_root) if selected == "process" else None
        self._wake = threading.Event()
        self._stop_event = threading.Event()
        self._child: subprocess.Popen | None = None
        self._child_exit_proven = True
        # The node media-slot lease: None unless cellctl rendered its URL into this cell.
        self._slot = media_slot_client.SlotClient.from_env()
        #: The anonymous bytes of the slot the next child is started under.
        self._leased_anon_bytes: int | None = None
        self._asr_runtime_failure: str | None = None
        #: The GPU preflight verdict, taken once per worker lifetime before the first child starts.
        self._gpu_preflight: cuda_containment.Preflight | None = None
        #: The supervisor killed the running child itself, so its signal exit is not a crash.
        self._child_stopped = False
        #: When this process last committed a result batch (`_clock`), for the spacing between batches.
        self._last_batch_at: float | None = None
        #: When the progress floor opens, from the last read of the queue; None until a gated drain reads it.
        self._floor_opens_at: float | None = None
        #: Results that failed to publish alone, with when. They stay out of batches until they are
        #: retried alone, so one result cannot spoil the rest. An entry ends when its result ends.
        self._set_aside: dict[tuple[int, int], float] = {}
        #: The results of a failed batch, still to be bisected, in batch order.
        self._suspects: list[tuple[int, int]] = []
        #: The thread that completes the handed-off offloads and scene frames, one result at a time.
        self._handoff_thread: threading.Thread | None = None
        #: A stop of the dead child that the ledger has not recorded yet: its kind, cell and settings.
        self._unrecorded_stop: tuple[str, media_brakes.CellMemory, media_brakes.Settings] | None = None
        #: The child whose abort `_record_allocation_abort` counted as a memory stop, so a replayed exit counts once.
        self._allocation_abort_of: int | None = None
        self._memory_hold_until = 0.0
        self._memory_recovery_at = 0.0
        self._memory_recovery_interval = _MEMORY_RECOVERY_SECONDS
        #: The code of the layout failure that the supervisor last warned about; None while the layout reads.
        self._layout_failure: str | None = None
        self._authority_backoff = _FOLLOWER_RECHECK_SECONDS
        self._child_started_at = 0.0
        self._engine_waits: list[_Job] = []
        #: The thread that writes the boot-time diarization readiness line; None before `start`.
        self._readiness_thread: threading.Thread | None = None
        #: The rows `requeue_runtime_blocks` handed over, taken one per step, and how many of them
        #: have returned to the queue so far. A deque: the start thread appends while the supervisor pops.
        self._runtime_requeues: collections.deque[_Job] = collections.deque()
        self._runtime_requeued = 0
        # The last pressure reading was high; the supervisor then reads it every pass
        # so the memory-blocked retry backs off only while pressure lasts.
        self._pressure_high = False

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            if self._execution_mode == "process":
                assert self._store is not None
                recovered = self._store.recover_transient_failures()
                if recovered:
                    log.info(
                        "media worker: recovered %d transient coordination failure(s)",
                        recovered,
                    )
                sharing_recovered = self._store.recover_sharing_failures()
                if sharing_recovered:
                    log.info(
                        "media worker: recovered %d sidecar sharing failure(s)",
                        sharing_recovered,
                    )
                # A file that killed the media process under another release gets one more
                # try under this one, which may carry the fix.
                crash_returns = self._store.recover_crash_blocks(
                    __version__, stop_limit=media_brakes.settings().stop_limit
                )
                if crash_returns:
                    log.info(
                        "media worker: returned %d file(s) that crashed the media process under "
                        "another release to the queue",
                        crash_returns,
                    )
                # Read here, converged on the supervisor thread: presenting a dropped
                # job as pending writes its sidecar, which must not hold up startup.
                self._engine_waits = self._store.engine_waits()
                if media_brakes.enabled():
                    self._recover_memory_verdicts()
                    self._memory_recovery_at = _clock() + self._memory_recovery_interval
                target = self._supervise
                name = "exomem-media-supervisor"
            else:
                target = self._run
                name = "exomem-media-inline"
            self._thread = threading.Thread(
                target=owner_local_thread(target), name=name, daemon=True
            )
            self._thread.start()
            log.info("media extraction %s runtime started", self._execution_mode)
            # Explicit opt-in is honored only for inline/debug mode. Product process
            # mode starts no child and loads no model until durable work exists.
            if self._execution_mode == "inline" and extract.asr_prewarm_enabled():
                threading.Thread(
                    target=extract.prewarm, name="exomem-asr-prewarm", daemon=True
                ).start()
            # Boot-time diarization readiness line — the soft-fail design otherwise hides a
            # broken stack entirely. Its own thread: with profiles enrolled it imports the voice
            # embedder in a throwaway interpreter, seconds that must not hold this lock or startup.
            self._readiness_thread = threading.Thread(
                target=extract.log_diarization_readiness,
                args=(self._vault_root,),
                kwargs={"check_embedder": True},
                name="exomem-diarization-readiness",
                daemon=True,
            )
            self._readiness_thread.start()

    def enqueue(
        self,
        *,
        binary_path: Path,
        sidecar_path: Path,
        media_type: str,
        do_ocr: bool = True,
        do_clip: bool = False,
        do_reembed: bool = False,
    ) -> None:
        if not self._is_automatic_media_sidecar(sidecar_path):
            return
        job = _Job(
            id=None,
            binary_path=binary_path,
            sidecar_path=sidecar_path,
            media_type=media_type,
            do_ocr=do_ocr,
            do_clip=do_clip,
            do_reembed=do_reembed,
        )
        if self._execution_mode == "process":
            assert self._store is not None
            self._store.enqueue(job)
            self._wake.set()
        else:
            self._q.put(job)

    def _identity(self, job: _Job) -> tuple[tuple[int, int, int, int, int], str | None] | None:
        return _binary_identity(job.binary_path, vault_root=self._vault_root)

    def _is_automatic_media_sidecar(self, sidecar: Path) -> bool:
        """Gate automatic work without opening a structured-only sidecar."""
        if not recall_policy.is_structured_only_path(self._vault_root, sidecar):
            return True
        try:
            rel = sidecar.relative_to(self._vault_root).as_posix()
        except ValueError:
            return False
        self._clip_index.purge_markdown_paths_if_present([rel])
        return False

    def stop(self) -> bool:
        """Stop the worker and report whether it and its publication work exited."""
        self._stop_event.set()
        self._wake.set()
        if self._execution_mode == "inline":
            self._q.put(None)
        child = self._child
        if child is not None and child.poll() is None:
            with contextlib.suppress(OSError):
                child.terminate()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        handoff = self._handoff_thread
        if handoff is not None and handoff is not threading.current_thread():
            handoff.join(timeout=5)  # an offload in progress ends before the store shuts down, or the wait ends
        if thread is not None and thread.is_alive():
            return False
        handoff = self._handoff_thread
        return self._child_exit_proven and (handoff is None or not handoff.is_alive())

    def join(self, timeout: float | None = None) -> None:
        """Block until the queue drains — used in tests."""
        if self._execution_mode == "inline":
            self._q.join() if timeout is None else _join_with_timeout(self._q, timeout)
            return
        assert self._store is not None
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            counts = self._store.counts()
            if (
                counts["pending"] == 0
                and counts["running"] == 0
                and self._store.pending_result_count() == 0
            ):
                return
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("media worker queue did not drain")
            time.sleep(0.02)

    def _run(self) -> None:
        while True:
            job = self._q.get()
            try:
                if job is None:
                    return
                try:
                    self._process(job)
                finally:
                    self._queue_waiting_redetection(job)
                if self._q.empty():
                    self._offload_batch.end()
                _evict(self._vault_root)
            except Exception:  # noqa: BLE001 — a bad job must never kill the worker
                log.exception("media worker job crashed: %s", getattr(job, "binary_path", "?"))
            finally:
                self._q.task_done()

    def _process_preview(self, job: _Job, store: MediaJobStore, *, deadline: float | None) -> _ProcessOutcome:
        from . import media_previews, media_store, originals, reserved_paths

        if job.preview_finish_error is not None:
            store.finish_preview(job, error=job.preview_finish_error)
        elif media_engines.preview_generation_enabled():
            try:
                installed = media_previews.generate(self._vault_root, job, store, deadline=deadline)
            except media_previews.InitialRecordUnavailable:
                store.return_for_retry(job, "preview record unavailable")
            except Exception as error:  # noqa: BLE001 - a preview failure ends only this claim
                if (isinstance(error, media_store.MediaStoreError)
                        and error.code in media_store.RETRYABLE_HYDRATION_CODES):
                    store.return_for_retry(job, error.code)
                elif ((isinstance(error, OpError) and error.code in _TRANSIENT_OPERATION_CODES)
                      or _ledger_busy(error)):
                    store.retry_preview(job)
                elif (isinstance(error, (reserved_paths.ReservedPathLeafError, originals.RetirementUnconfirmed))
                      or (isinstance(error, media_store.MediaStoreError)
                          and error.code in {"MEDIA_ORIGINAL_CHANGED", "MEDIA_ORIGINAL_UNVERIFIED"})):
                    return _ProcessOutcome(_PREVIEW_SETTLEMENT, "preview original unavailable")
                else:
                    log.warning("media preview unavailable (%s)", type(error).__name__)
                    store.finish_preview(job, error="preview unavailable")
            else:
                return _ProcessOutcome(_PREVIEW_SETTLEMENT, None if installed else "preview unavailable")
        else:
            store.retry_preview(job)
        return _ProcessOutcome(_COMPLETE)

    def _process(self, job: _Job, *, deadline: float | None = None) -> _ProcessOutcome:
        from . import held_fs, media_store, originals, reserved_paths

        if job.media_type == media_jobs.PREVIEW_MEDIA_TYPE:
            store = self._store or MediaJobStore(self._vault_root, create=False)
            outcome = self._process_preview(job, store, deadline=deadline)
            if outcome.state == _PREVIEW_SETTLEMENT:
                return _settle_known_preview(store, job, outcome.error)
            return outcome

        offload_error = None
        # Offload runs before extraction can hand a blocked result to the parent.
        # A store outage leaves its generation pending while extraction continues.
        if job.do_offload:
            if (handed := self._hand_offload_to_parent(job)) is not None:
                return handed
            try:
                media_store.offload(self._vault_root, job.binary_path, batch=self._offload_batch, job=job)
            except (media_store.MediaStoreError, held_fs.HeldFsError, reserved_paths.ReservedPathLeafError, OSError) as error:
                offload_error = error
            else:
                if self._store is not None:
                    self._store.complete_offload(job)
        admitted = self._is_recall_admitted_media_sidecar(job.sidecar_path)
        if not admitted and originals.available(self._vault_root, job.binary_path):  # a removal's transcript went with it, in the deletion fan-out
            self._discard_speech_progress(job)
        if not admitted and not job.do_offload:
            if self._store is not None:
                self._store.complete(job)
            return _ProcessOutcome(_COMPLETE)
        outcome = _ProcessOutcome(_COMPLETE)
        if admitted:
            # The read pin spans all processing, including child result capture.
            # Re-embedding reads only the sidecar and needs no original bytes.
            if job.do_ocr or job.do_clip:
                # A shared original is pinned too: its pool object outlives any one filing only while held.
                pinned = (originals.binding_for(self._vault_root) is not None
                          or originals.pooled(self._vault_root, job.binary_path) is not None)
                original = (media_store.open_original(self._vault_root, job.binary_path, job=job)
                            if pinned else contextlib.nullcontext())
                with contextlib.ExitStack() as held:
                    try:
                        held.enter_context(original)
                    except media_store.MediaStoreError as error:
                        outcome = _hydration_outcome(error)
                    else:
                        outcome = self._process_original(job)
            elif job.do_reembed:
                self._run_reembed(job)
            # After the extraction that it compares: a claim that still extracts leaves it to that text's publication.
            if job.do_match and not job.do_ocr and outcome.state == _COMPLETE:
                outcome = self._run_match(job)
        if outcome.state == _HANDOFF:
            return outcome
        if offload_error is not None:
            if _offload_disposition(offload_error) == _OFFLOAD_WAIT:
                if not (job.do_ocr or job.do_clip or job.do_reembed):
                    return _ProcessOutcome(_RETURNED, _offload_wait_reason(offload_error))
                # The other stages ran, so the row keeps only its offload stage when it completes.
                return outcome
            raise offload_error
        return outcome

    def _hands_work_to_parent(self) -> bool:
        """Whether this process, a child with a job ledger, cannot commit to the vault's store and leaves that to the parent."""
        from .vault_store import media as store_media

        return self._store is not None and not store_media.hop_available(self._vault_root)

    def _hand_offload_to_parent(self, job: _Job) -> _ProcessOutcome | None:
        """Leave an offload to the serving process when this one cannot publish it; None when it can.

        A store-mode vault commits the reference that an offload publishes only on the store thread,
        which the media child does not have. The parent offloads the original itself, so a result
        of kind ``offload`` carries no payload: the parent reads the original, as a claim does.
        """
        if not self._hands_work_to_parent():
            return None
        expected_binary = self._identity(job)
        if expected_binary is None:
            return None  # the offload itself says what it found, as before
        if not self._store.record_result(
            job,
            kind="offload",
            sidecar_before_hash=content_hash(""),  # an offload reads no sidecar; the result requires the field
            binary_identity=_result_binary_identity(expected_binary),
            payload={},
        ):
            return _ProcessOutcome(_RETURNED, "the offload hand-off to the serving process was not recorded")
        return _ProcessOutcome(_HANDOFF)

    def _process_original(self, job: _Job) -> _ProcessOutcome:
        outcome = _ProcessOutcome(_COMPLETE)
        if job.do_ocr and (media_engines.stage_enabled(job.media_type) or job.diarize is not None):
            outcome = self._run_extraction(job)
        if outcome.state == _HANDOFF:
            return outcome
        if job.do_clip:
            # A handed-off result ends the claim, so a claim whose extraction came out blocked or stale
            # keeps the CLIP vectors and gives up the frames, which only add to them.
            frames_end_the_claim = outcome.state == _COMPLETE or not self._hands_work_to_parent()
            scenes = self._run_clip(job) if frames_end_the_claim else self._run_clip(job, hand_off_frames=False)
            if scenes == _SCENES_HANDED_OFF:
                return _ProcessOutcome(_HANDOFF)  # the parent completes the CLIP stage's frames; the other stages queue
            if scenes == _SCENES_BUSY and (returned := self._retry_scene_work(job, outcome)) is not None:
                return returned
        if job.do_reembed:
            self._run_reembed(job)
        return outcome

    def _retry_scene_work(self, job: _Job, outcome: _ProcessOutcome) -> _ProcessOutcome | None:
        """Run later a re-detection that met a busy vault boundary (D6); the outcome that does, or None.

        A claim with only its picture stage returns to the queue, which waits before the next claim. Any
        other claim keeps its other stages' outcome, and the check after it settles queues the picture
        stage again (`_queue_waiting_redetection`). An inline worker queues the video again after
        `_INLINE_SCENE_RETRY_SECONDS`.
        """
        if self._store is not None:
            if outcome.state == _COMPLETE and not (job.do_ocr or job.do_reembed or job.do_match or job.do_offload):
                return _ProcessOutcome(_RETURNED, "the vault boundary stayed busy for the scene frames")
            return None
        # The timer queues the video, so the check after this claim must not queue it a second time at once.
        self._queue_waiting_redetection(job, now=False)
        timer = threading.Timer(
            _INLINE_SCENE_RETRY_SECONDS,
            functools.partial(self._queue_redetection, job.binary_path, job.sidecar_path, job.media_type),
        )
        timer.daemon = True
        timer.start()
        return None

    def _run_match(self, job: _Job) -> _ProcessOutcome:
        """Compare the text just published on this job's page with the pages it may belong to (D3 step 2).

        The links go to the serving process, which adds them (`_complete_links_handoff`). A comparison
        that fails ends here, as one that finds nothing does; one that the index cannot answer returns
        the stage to the queue.
        """
        rel = self._rel(job.sidecar_path)
        try:
            links = transcript_links.compare_published(self._vault_root, rel)
        except Exception as error:  # noqa: BLE001 - logged as D7 says; the claim's other stages still complete
            transcript_links.log_failure(log, error, "transcript comparison after publication failed for %s", rel)
            return _ProcessOutcome(_COMPLETE)
        if links is None:
            return _ProcessOutcome(_RETURNED, "the full-text index could not answer the transcript comparison")
        if not links:
            return _ProcessOutcome(_COMPLETE)
        payload = {"links": [{"recording": recording, "transcripts": list(found)} for recording, found in links]}
        if self._store is None:
            self._commit_links(payload)
            return _ProcessOutcome(_COMPLETE)
        identity = self._identity(job)
        try:
            before, _guard = read_guarded_text(self._vault_root, job.sidecar_path)
        except (OSError, UnicodeError, PathGuardError):
            return _ProcessOutcome(_COMPLETE)
        if identity is None or not self._store.record_result(
            job,
            kind="links",
            sidecar_before_hash=content_hash(before),
            binary_identity=_result_binary_identity(identity),
            payload=payload,
        ):
            return _ProcessOutcome(_RETURNED, "the transcript links were not recorded")
        return _ProcessOutcome(_HANDOFF)

    def _commit_links(self, payload: dict[str, Any]) -> bool | None:
        """Add the links of a comparison after publication under one hold; None while the boundary stays busy.

        The checks run again under the hold (`transcript_links.link_writes`). A page that changed between the
        read and the commit gains nothing now; the next comparison of its text decides again.
        """
        def commit():
            writes = tuple(transcript_links.link_writes(
                self._vault_root, [(entry["recording"], entry["transcripts"]) for entry in payload["links"]]
            ))
            if not writes:
                return False
            receipts = deferred_index.add_full_receipts(self._vault_root, [self._rel(write.path) for write in writes])
            try:
                handoff, epoch_published = self._commit_deferred(writes)
            except ContentHashMismatchError:
                deferred_index.clear_full_receipts(self._vault_root, receipts)
                return False
            except PathGuardError as error:
                if error.code != "PATH_GUARD_CONTENT":
                    raise
                deferred_index.clear_full_receipts(self._vault_root, receipts)
                return False
            return handoff, receipts, epoch_published

        committed = self._holding_boundary("background_media_link_commit", commit)
        if committed is _BUSY:
            return None
        if committed is False:
            return False
        handoff, receipts, epoch_published = committed
        self._complete_deferred_graph_completion(handoff, receipts, epoch_published=epoch_published)
        return True

    def _is_recall_admitted_media_sidecar(self, sidecar: Path) -> bool:
        """Recheck semantic admission and purge stale CLIP rows when it is lost."""
        if recall_policy.is_recall_candidate(self._vault_root, sidecar):
            return True
        try:
            rel = sidecar.relative_to(self._vault_root).as_posix()
        except ValueError:
            return False
        self._clip_index.purge_markdown_paths_if_present([rel])
        return False

    def _run_reembed(self, job: _Job) -> None:
        """Re-embed a sidecar so semantic segmentation re-runs with late signals.

        Enqueued AFTER a video's frame-OCR jobs (FIFO ⇒ runs once they're done),
        so segment boundaries can use visual + OCR events. Soft-fails; the
        earlier embed (transcript+speaker signals only) remains valid.
        """
        try:
            # A re-embed changes no canonical byte, so it takes no vault boundary: encoding
            # runs with none held, and the embedding store's own write transaction
            # re-checks the sidecar's signature, admission and policy identity.
            if not self._is_recall_admitted_media_sidecar(job.sidecar_path):
                return
            outcome = index_sync.refresh_embeddings(self._vault_root, [job.sidecar_path])
            log.info(
                "re-embed of %s (post-frame-OCR segmentation): %s (%s)",
                job.sidecar_path.name, outcome.outcome, outcome.code,
            )
        except OpError as exc:
            if exc.code in _TRANSIENT_OPERATION_CODES:
                raise
            log.exception("re-embed failed for %s", job.sidecar_path.name)
        except Exception:  # noqa: BLE001 — enrichment, never fatal
            log.exception("re-embed failed for %s", job.sidecar_path.name)

    def _speech_progress(self, job: _Job) -> int | None:
        """How many audio samples of a speech job's original the engine transcribed, else None."""
        if not _speech_job(job):
            return None
        from . import media_processing, onnx_asr_runtime

        # The engine's own key for the original: the offset is read from the record it names.
        # The engine resolves a shared original's view to its pool object, so the key names that object.
        held = media_processing.held_path(self._vault_root, job.binary_path)
        rel = onnx_asr_runtime.binary_rel(self._vault_root, held)
        return None if rel is None else onnx_asr_runtime.progress_offset(self._vault_root, rel)

    def _discard_speech_progress(self, job: _Job) -> None:
        """Forget the partial transcript of a speech job that leaves the queue with its file kept.

        A removed file loses its transcript in the deletion fan-out; this covers the
        other ends: a purged sidecar, a terminal failure and a replaced input.
        """
        if not _speech_job(job):
            return
        from . import media_processing, onnx_asr_runtime

        rel = onnx_asr_runtime.binary_rel(
            self._vault_root, media_processing.held_path(self._vault_root, job.binary_path)
        )
        if rel is not None:
            with contextlib.suppress(OSError):
                onnx_asr_runtime.discard_progress(self._vault_root, rel)

    def _run_extraction(self, job: _Job) -> _ProcessOutcome:
        # A startup/watcher race may complete the transcript after this job was
        # queued or even claimed. Re-read before ASR; the final commit repeats
        # this check under mutation authority to close the compute-window race.
        from . import media_processing, media_store

        if not self._is_recall_admitted_media_sidecar(job.sidecar_path):
            return _ProcessOutcome(_COMPLETE)
        try:
            claimed_content, guard = read_guarded_text(self._vault_root, job.sidecar_path)
        except (OSError, UnicodeError, PathGuardError):
            return _ProcessOutcome(_STALE, "input identity unavailable")
        completed = media_processing.has_completed_transcript(
            claimed_content, media_type=job.media_type
        )
        # Only an explicit request extracts over a completed transcript.
        reprocessing = completed and job.reprocess and job.do_ocr
        if completed and not reprocessing:
            return _ProcessOutcome(_COMPLETE)
        replaces = prior_extraction.extraction_digest(claimed_content) if reprocessing else None
        # A request names the language, the set of languages or the multilingual mode; failing that, the sidecar keeps
        # the last request's. A set rides in `language` as its codes, with the mode; only the bare mode has no language.
        if job.language is not None or job.language_mode == LANGUAGE_MODE_MULTILINGUAL:
            language = job.language
            multilingual = job.language is None and job.language_mode == LANGUAGE_MODE_MULTILINGUAL
        else:
            language, multilingual = preserve.asr_language_pin(claimed_content)
        diarize = job.diarize if job.diarize is not None else preserve.diarize_pin(claimed_content)
        expected_sidecar = guard.expected_content_hash
        expected_evidence_version = _basis_version_or_none(claimed_content)
        expected_binary = self._identity(job)
        supplied: transcript_links.Supplied | None = None
        if expected_sidecar is None or expected_binary is None:
            log.warning("extraction skip %s: input identity unavailable", job.binary_path.name)
            return _ProcessOutcome(_STALE, "input identity unavailable")
        if job.media_type in {"audio", "video"} and self._asr_runtime_failure is not None:
            committed = self._block_compute_runtime_failure(
                job,
                expected_sidecar=expected_sidecar,
                expected_evidence_version=expected_evidence_version,
                expected_binary=expected_binary,
                error=self._asr_runtime_failure,
            )
            return self._publication_outcome(
                committed, BLOCKED, self._asr_runtime_failure
            )
        if job.tracks_unreadable is not None:
            return self._fail_unreadable_tracks(
                job, job.tracks_unreadable, expected_sidecar, expected_evidence_version, expected_binary
            )
        try:
            if job.diarize is not None and not media_engines.stage_enabled(job.media_type):
                raise extract.EngineDisabled(media_engines.SPEECH, "the speech engine is switched off")
            kwargs = {"media_type": job.media_type, "vault_root": self._vault_root}
            signature = inspect.signature(extract.extract_text)
            parameters = signature.parameters.values()
            accepts_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)
            if accepts_kwargs or "timestamps" in signature.parameters:
                kwargs["timestamps"] = job.media_type in {"audio", "video"}
            if language is not None:
                kwargs["language"] = language
            if multilingual:
                kwargs["multilingual"] = True
            if diarize is not None:
                kwargs["diarize"] = diarize
            # A request's declaration wins over the one the sidecar records; the commit then records it.
            tracks = speech_tracks.as_data(job.tracks) if job.tracks is not None else preserve.speech_tracks_pin(claimed_content)
            if tracks is not None:
                kwargs["tracks"] = tracks
            # The second OCR reader never reads a video's scene frame.
            if (accepts_kwargs or "scene_frame" in signature.parameters) and preserve.is_scene_frame(claimed_content):
                kwargs["scene_frame"] = True
            with media_store.logical_view(self._vault_root, job.binary_path) as view:
                supplied = self._compare_before_transcription(
                    job, view, claimed_content, reprocessing=reprocessing, diarize=diarize, tracks=tracks
                )
                if supplied is None:
                    result = extract.extract_text(view, **kwargs)
                else:
                    result = extract.ExtractResult(text=supplied.text, media_type=job.media_type, engine=supplied.engine)
                    result.capture = capture_metadata.read(view, job.media_type)
        except extract.TimestampRenderingUnavailable as e:
            error = f"{type(e).__name__}: {e}"
            log.warning("timestamp rendering unavailable for %s: %s", job.binary_path.name, e)
            committed = self._commit_processing_failure(
                job,
                expected_sidecar=expected_sidecar,
                expected_evidence_version=expected_evidence_version,
                expected_binary=expected_binary,
                state=BLOCKED,
                error=error,
                next_action=_RENDERER_ACTION,
            )
            return self._publication_outcome(committed, BLOCKED, error)
        except extract.ExtractionUnavailable as e:
            error = f"{type(e).__name__}: {e}"
            log.warning("extraction unavailable for %s: %s", job.binary_path.name, e)
            module = e.missing_module if media_engines.stage_available(job.media_type) else None
            committed = self._commit_processing_failure(
                job,
                expected_sidecar=expected_sidecar,
                expected_evidence_version=expected_evidence_version,
                expected_binary=expected_binary,
                state=BLOCKED,
                error=error,
                next_action=media_engines.unavailable_next_action(module),
                blocked_reason=media_jobs.ENGINE_UNAVAILABLE,
                blocked_context=module,
            )
            return self._publication_outcome(committed, BLOCKED, error)
        except extract.EngineDisabled as e:
            # The media waits, shown as pending, and returns when the engine is enabled.
            error = f"{type(e).__name__}: {e}"
            log.info("%s waits for the %s engine: %s", job.binary_path.name, e.engine, e)
            committed = self._commit_processing_failure(
                job,
                expected_sidecar=expected_sidecar,
                expected_evidence_version=expected_evidence_version,
                expected_binary=expected_binary,
                state=BLOCKED,
                error=error,
                next_action=media_jobs.WAIT_ACTION,
                blocked_reason=media_jobs.ENGINE_DISABLED,
                blocked_context=e.engine,
                presented_pending=True,
            )
            return self._publication_outcome(committed, BLOCKED, error)
        except speech_tracks.TrackDeclarationError as e:
            # The sidecar's own declaration (a hand edit) names the mistake when the extraction reads it.
            log.warning("unreadable declaration of tracks for %s: %s", job.binary_path.name, e)
            return self._fail_unreadable_tracks(
                job, f"{type(e).__name__}: {e}", expected_sidecar, expected_evidence_version, expected_binary
            )
        except (extract.UnsupportedLanguage, extract.MultilingualUnsupported) as e:
            error = f"{type(e).__name__}: {e}"
            log.warning("unsupported language for %s: %s", job.binary_path.name, e)
            committed = self._commit_processing_failure(
                job,
                expected_sidecar=expected_sidecar,
                expected_evidence_version=expected_evidence_version,
                expected_binary=expected_binary,
                state=FAILED,
                error=error,
                next_action=(
                    media_jobs.MULTILINGUAL_UNSUPPORTED_ACTION
                    if isinstance(e, extract.MultilingualUnsupported)
                    else _LANGUAGE_ACTION
                ),
                retryable=False,
            )
            return self._publication_outcome(committed, FAILED, error)
        except (runtime_resources.ModelBusyError, asr_runtime.ASRGpuBusy):
            raise
        except MemoryError:
            raise  # a memory stop returns the job to pending; never an artifact failure
        except asr_runtime.ASRComputeRuntimeError as e:
            error = f"{type(e).__name__}: {e}"
            # Ledger first: a crash can leave only a stale sidecar, never a job
            # that starts ASR again before the runtime is repaired or CPU is explicit.
            self._asr_runtime_failure = error
            committed = self._block_compute_runtime_failure(
                job,
                expected_sidecar=expected_sidecar,
                expected_evidence_version=expected_evidence_version,
                expected_binary=expected_binary,
                error=error,
            )
            return self._publication_outcome(committed, BLOCKED, error)
        except Exception as e:  # noqa: BLE001 — a corrupt file shouldn't re-loop forever
            error = f"{type(e).__name__}: {e}"
            log.exception("extraction failed for %s", job.binary_path.name)
            self._discard_speech_progress(job)
            committed = self._commit_processing_failure(
                job,
                expected_sidecar=expected_sidecar,
                expected_evidence_version=expected_evidence_version,
                expected_binary=expected_binary,
                state=FAILED,
                error=error,
                next_action=_FAILED_ACTION,
            )
            return self._publication_outcome(committed, FAILED, error)
        if (
            reprocessing
            and result.diarization_error is not None
            and prior_extraction.replacement(claimed_content, media_type=job.media_type) == prior_extraction.REFUSE
        ):
            # Labels were asked for and the diarizer gave none: a transcript without them must not
            # replace one that has them. The job fails with the reason and the sidecar stays as it is.
            error = f"{extract.DiarizationUnavailable.__name__}: {result.diarization_error}"
            log.warning("reprocess of %s kept its labelled transcript: %s", job.binary_path.name, result.diarization_error)
            committed = self._commit_processing_failure(
                job,
                expected_sidecar=expected_sidecar,
                expected_evidence_version=expected_evidence_version,
                expected_binary=expected_binary,
                state=FAILED,
                error=error,
                next_action=media_jobs.LABELS_KEPT_ACTION,
                retryable=False,
            )
            return self._publication_outcome(committed, FAILED, error)
        text = _within_result_limit(result.sidecar_text, job.sidecar_path.name)
        result.capture = capture_metadata.with_name_date(
            self._vault_root, result.capture, job.media_type, capture_metadata.given_name(parse_frontmatter(claimed_content)[0], job.binary_path.name)
        )
        if preserve._has_ambiguous_legacy_preserved_notes(claimed_content):
            return _ProcessOutcome(
                BLOCKED,
                "AMBIGUOUS_SIDECAR_BOUNDARY: unmarked nonempty preserved notes have no machine-owned boundary",
            )
        def basis_holds(content: str) -> bool:
            return _result_basis_holds(
                content,
                media_type=job.media_type,
                replaces=replaces,
                expected_hash=expected_sidecar,
                expected_version=expected_evidence_version,
            )

        committed = False
        for commit_attempt in range(3):
            try:
                committed = self._commit_sidecar_extraction(
                    job,
                    expected_sidecar=expected_sidecar,
                    expected_evidence_version=expected_evidence_version,
                    expected_binary=expected_binary,
                    text=text,
                    engine=result.engine,
                    speakers=result.speakers,
                    speaker_verification=result.speaker_verification or "unavailable",
                    asr=result.asr,
                    ocr=result.ocr,
                    capture=result.capture,
                    replaces=replaces,
                    supplied=supplied,
                )
            except preserve.PreserveError as exc:
                if exc.code != "AMBIGUOUS_SIDECAR_BOUNDARY":
                    raise
                error = f"{exc.code}: {exc.reason}"
                return _ProcessOutcome(BLOCKED, error)
            if committed:
                break
            try:
                latest, _guard = read_guarded_text(self._vault_root, job.sidecar_path)
            except (OSError, UnicodeError, PathGuardError):
                break
            if self._identity(job) != expected_binary or not basis_holds(latest):
                break
            if commit_attempt < 2:
                time.sleep(0.02)
        if not committed:
            stale_parts: list[str] = []
            try:
                latest, _guard = read_guarded_text(self._vault_root, job.sidecar_path)
            except (OSError, UnicodeError, PathGuardError):
                sidecar_changed = True
            else:
                sidecar_changed = not basis_holds(latest)
            binary_changed = self._identity(job) != expected_binary
            if binary_changed and reprocessing:
                # The request named a file that has since been replaced. The sidecar keeps
                # its text; reconciliation processes the new file in the ordinary way.
                log.info("reprocess dropped for %s: media identity changed", job.binary_path.name)
                return _ProcessOutcome(_COMPLETE)
            if sidecar_changed:
                stale_parts.append(
                    "transcript changed" if reprocessing else "sidecar content changed"
                )
            if binary_changed:
                stale_parts.append("media identity changed")
            if binary_changed and not sidecar_changed:
                if self._store is not None:
                    current_identity = self._identity(job)
                    if current_identity is not None and self._store.record_result(
                        job,
                        kind="pending",
                        sidecar_before_hash=expected_sidecar,
                        sidecar_before_evidence_version=expected_evidence_version,
                        binary_identity=_result_binary_identity(current_identity),
                        payload={
                            "error": "media identity changed",
                            "next_action": "wait for media reconciliation",
                        },
                    ):
                        return _ProcessOutcome(_HANDOFF)
                if self._store is None:
                    current_identity = self._identity(job)
                    if current_identity is not None:
                        self._commit_processing_failure(
                            job,
                            expected_sidecar=expected_sidecar,
                            expected_evidence_version=expected_evidence_version,
                            expected_binary=current_identity,
                            state=media_jobs.PENDING,
                            error="media identity changed",
                            next_action="wait for media reconciliation",
                            presented_pending=True,
                        )
            detail = ", ".join(stale_parts) or "commit precondition changed"
            return _ProcessOutcome(_STALE, f"stale extraction: {detail}")
        log.info(
            "extracted %s via %s (%d chars)", job.binary_path.name, result.engine, len(result.text)
        )
        return self._publication_outcome(committed, _COMPLETE, None)

    def _fail_unreadable_tracks(
        self,
        job: _Job,
        reason: str,
        expected_sidecar: str,
        expected_evidence_version: str | None,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None],
    ) -> _ProcessOutcome:
        """Fail a job whose declaration of tracks cannot be read, whether the job row or the sidecar holds it.

        The declaration is wrong, not the media: every retry reads the same one, so only a new declaration
        repairs it. The error names that remedy as well, because a reprocess over a complete transcript
        keeps only the error, on the job row.
        """
        error = f"{reason}; {_TRACKS_ACTION}"
        committed = self._commit_processing_failure(
            job,
            expected_sidecar=expected_sidecar,
            expected_evidence_version=expected_evidence_version,
            expected_binary=expected_binary,
            state=FAILED,
            error=error,
            next_action=_TRACKS_ACTION,
            retryable=False,
        )
        return self._publication_outcome(committed, FAILED, error)

    def _publication_outcome(
        self, committed: bool, state: str, error: str | None
    ) -> _ProcessOutcome:
        if not committed:
            return _ProcessOutcome(_STALE)
        if self._store is not None:
            return _ProcessOutcome(_HANDOFF, error)
        return _ProcessOutcome(state, error)

    def _block_compute_runtime_failure(
        self,
        job: _Job,
        *,
        expected_sidecar: str,
        expected_evidence_version: str | None = None,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None],
        error: str,
    ) -> bool:
        try:
            committed = self._commit_processing_failure(
                job,
                expected_sidecar=expected_sidecar,
                expected_evidence_version=expected_evidence_version,
                expected_binary=expected_binary,
                state=BLOCKED,
                error=error,
                next_action=_COMPUTE_RUNTIME_ACTION,
            )
            return committed
        except Exception:  # noqa: BLE001 - durable ledger authority must survive sidecar lag
            log.warning("compute failure sidecar publish deferred for %s", job.binary_path, exc_info=True)
            return False

    def converge_compute_runtime_blocked(self, job: _Job) -> bool:
        """Repair blocked compute presentation without constructing an ASR model."""
        if job.state != BLOCKED or not media_jobs.is_compute_runtime_error(job.last_error):
            return False
        try:
            content, guard = read_guarded_text(self._vault_root, job.sidecar_path)
        except (OSError, UnicodeError, PathGuardError):
            return False
        expected_sidecar = guard.expected_content_hash
        expected_binary = self._identity(job)
        if expected_sidecar is None or expected_binary is None:
            return False
        return self._block_compute_runtime_failure(
            job,
            expected_sidecar=expected_sidecar,
            expected_evidence_version=_basis_version_or_none(content),
            expected_binary=expected_binary,
            error=str(job.last_error),
        )

    def publish_over_budget(self, job: _Job, context: str) -> bool:
        """Show the tenant that the file exceeds this deployment's processing budget.

        `context` is what the verdict depended on (`media_brakes.context`, or
        `media_brakes.timeout_context` for a file that outran the watchdog).
        """
        expected_sidecar = _content_digest(job.sidecar_path)
        expected_binary = self._identity(job)
        if expected_sidecar is None or expected_binary is None:
            return False
        return self._commit_processing_failure(
            job,
            expected_sidecar=expected_sidecar,
            expected_binary=expected_binary,
            state=BLOCKED,
            error=media_jobs.OVER_BUDGET_ERROR,
            next_action=media_jobs.OVER_BUDGET_ACTION,
            # Only a changed cell limit, engine budget or longer job timeout lets it
            # try again, so the sidecar must not offer a retry the ledger refuses.
            retryable=False,
            blocked_reason=media_jobs.OVER_BUDGET,
            blocked_context=context,
        )

    def publish_crash_block(self, job: _Job, error: str, context: str) -> bool:
        """Show that the file crashed the media process the stop limit of times.

        `error` and `context` are the `media_jobs.crash_verdict` pair the ledger recorded.
        """
        expected_sidecar = _content_digest(job.sidecar_path)
        expected_binary = self._identity(job)
        if expected_sidecar is None or expected_binary is None:
            return False
        return self._commit_processing_failure(
            job,
            expected_sidecar=expected_sidecar,
            expected_binary=expected_binary,
            state=BLOCKED,
            error=error,
            next_action=media_jobs.CHILD_CRASHED_ACTION,
            blocked_reason=media_jobs.CHILD_CRASHED,
            blocked_context=context,
        )

    def _room_for_next_job(self) -> bool:
        """Pressure is low and the next pending job's budget fits under the ceiling."""
        assert self._store is not None
        cell = media_brakes.read_cell()
        config = media_brakes.settings(cell=cell)
        self._note_pressure(media_brakes.pressure_exceeded(cell, config))
        if self._pressure_high:
            return False
        job = self._store.next_pending()
        if job is None:
            return True  # nothing to admit; a child finds no claim and exits idle
        return media_brakes.admits(cell, _budget_for(job, config), config)

    def _converge_engines(self, waits: list[_Job]) -> None:
        """Converge engine-blocked jobs (`engine_waits`) with this start's engines.

        A job whose engine is now available, or whose wait for a disabled engine has
        ended, returns to pending; one parked for a missing module returns once that
        module is found. An inferred job for a newly disabled engine loses its
        stage and its sidecar returns to pending. An explicit speaker choice
        keeps its queued extraction until the engine is available again.
        """
        assert self._store is not None
        enabled = media_engines.enabled_engines()
        requeued = dropped = 0
        for job in waits:
            if job.blocked_reason == media_jobs.ENGINE_DISABLED:
                if job.blocked_context in enabled:
                    requeued += self._store.requeue_engine_wait(job)
            elif not media_engines.stage_enabled(job.media_type):
                if job.diarize is None and self._present_pending(job):
                    dropped += self._store.drop_extraction_stage(job)
            elif _module_findable(job.blocked_context) and media_engines.stage_available(job.media_type):
                requeued += self._store.requeue_engine_wait(job)
        if requeued or dropped:
            log.info(
                "media worker: requeued %d job(s) whose engine is available, "
                "dropped %d whose engine is switched off",
                requeued,
                dropped,
            )

    def present_runtime_requeue(self, job: _Job) -> bool:
        """Show the media of a job that `requeue_runtime_block` is about to return as pending.

        Call this holding the presentation boundary (`_holding_boundary`), once a read under it
        found the row still blocked: a write after the claim would make the child's extraction
        stale. A completed transcript never showed the block (`mark_processing_unavailable` leaves
        it alone), so it stays as it is.
        """
        try:
            return self._holds_completed_transcript(job) or self._show_pending(job)
        except Exception:  # noqa: BLE001 - a sidecar that cannot be shown must not strand the requeue
            log.warning("media worker: pending presentation failed for %s", job.sidecar_path.name, exc_info=True)
            return False

    def requeue_runtime_blocks(self) -> None:
        """Return the work that a start without a media runtime blocked to the queue, one row at a time.

        Call it once this start has recorded its runtime as available and run its startup reconcile.
        The supervisor takes one row per pass, so the start does not wait one page commit per row and
        a stop leaves at most the row in hand. Inline mode has no supervisor and takes every row here;
        a held ledger ends that sweep, and the rows left wait for the next start with a runtime.
        """
        store = self._store
        if store is None:
            if not media_jobs.job_store_path(self._vault_root).exists():
                return
            store = MediaJobStore(self._vault_root, create=False)
        self._runtime_requeues.extend(store.runtime_blocked_jobs())
        if self._execution_mode == "process":
            self._wake.set()
            return
        while self._requeue_next_runtime_block(store):
            pass

    def _requeue_next_runtime_block(self, store: MediaJobStore) -> bool:
        """Requeue the next row that `requeue_runtime_blocks` handed over. True while rows remain."""
        try:
            job = self._runtime_requeues.popleft()
        except IndexError:
            return False
        self._runtime_requeued += self._requeue_runtime_block(store, job)
        if self._runtime_requeues:
            return True
        if self._runtime_requeued:
            log.info("media worker: requeued %d job(s) a start without a media runtime blocked", self._runtime_requeued)
        self._runtime_requeued = 0
        return False

    def _requeue_runtime_block(self, store: MediaJobStore, job: _Job) -> bool:
        """Show a handed-over row's media as pending while the row is still blocked, then requeue it.

        The row is read again under the guard of the page write. A retry needs that guard to return the
        row to pending, and a child claims only a pending row, so a row that changed since the handover
        keeps its page, and no page is written for a row that runs. Without the guard, the page keeps
        its blocked text and the row returns anyway; the requeue checks the row itself.

        A busy ledger (see `_ledger_busy`) puts the row back first in line, and its error reaches
        the caller, so the supervisor tries the row again after one poll. Any other error leaves the row
        blocked for the next start with a runtime, and the rows after it still run. Before the page is
        shown, the page still says blocked; after it, that one page is ahead of its row, as a stop at
        that point leaves it.
        """
        try:
            def present():
                current = store.current_runtime_block(job)
                if current is None:
                    return _STOPPED
                self.present_runtime_requeue(current)
                return current

            try:
                # A boundary that stays busy shows nothing: the row returns with its blocked page.
                if self._holding_boundary(_PRESENTATION, present) is _STOPPED:
                    return False
            except (OSError, OpError):
                # No page was written: the guard was refused, or the read failed before the page.
                log.warning("media worker: pending presentation deferred for %s", job.sidecar_path.name, exc_info=True)
            return store.requeue_runtime_block(job)
        except Exception as error:  # noqa: BLE001 - one row's ledger error must not strand the rows after it
            if _ledger_busy(error):
                self._runtime_requeues.appendleft(job)
                raise
            log.warning("media worker: requeue of %s deferred to the next start", job.sidecar_path.name, exc_info=True)
            return False

    def _holding_boundary(self, operation: str, unit: Any) -> Any:
        """Run ``unit`` holding the vault mutation boundary (``vault_store.media.holding_boundary``,
        on the store thread in a store-mode vault) and return what it returns, or ``_BUSY`` with
        nothing of ``unit`` run when the boundary stays busy."""
        from .vault_store import media as store_media
        from .vault_store import projector as store_projector

        # The worker re-takes the boundary per unit; a keyed write that waits
        # in line or at the boundary takes it first (batch work slows, never
        # starves a writer).
        get_manager().yield_to_waiting_writes(self._vault_root)

        def guard() -> contextlib.AbstractContextManager[Any]:
            return get_manager().mutation_guard(
                self._vault_root, operation=operation, holder_kind="background"
            )

        try:
            return store_media.holding_boundary(self._vault_root, operation, unit, guard)
        except store_projector.BoundaryBusy:
            return _BUSY

    def _present_pending(self, job: _Job) -> bool:
        """Show a blocked job's media as pending. True once no sidecar shows the block."""
        try:
            shown = self._holding_boundary(_PRESENTATION, lambda: self._show_pending(job))
        except (OSError, UnicodeError, OpError, preserve.PreserveError):
            # The page keeps its blocked text. The engine caller then keeps the job blocked, so the next
            # start shows it again.
            log.warning("media worker: pending presentation deferred for %s", job.sidecar_path.name, exc_info=True)
            return False
        # A boundary that stays busy leaves the page as a refused guard does.
        return False if shown is _BUSY else shown

    def _show_pending(self, job: _Job) -> bool:
        """`_present_pending` for a caller that holds the presentation boundary."""
        if not job.sidecar_path.exists() or not self._is_recall_admitted_media_sidecar(job.sidecar_path):
            return True
        return preserve.update_sidecar_processing_pending(
            self._vault_root,
            job.sidecar_path,
            attempts=max(1, job.attempts),
            next_action=media_jobs.WAIT_ACTION,
        )

    def _context_for(self, cell: media_brakes.CellMemory, config: media_brakes.Settings):
        def context(job: _Job) -> str:
            return media_brakes.context(cell, _budget_for(job, config), config)

        return context

    def _verdict_lifted(self, cell: media_brakes.CellMemory, config: media_brakes.Settings):
        context = self._context_for(cell, config)

        def lifted(job: _Job, recorded: str | None) -> bool:
            return media_brakes.verdict_lifted(recorded, current=context(job), config=config)

        return lifted

    def _recover_memory_verdicts(self) -> tuple[int, bool]:
        """Return jobs whose memory verdict may no longer hold; report the pressure.

        Memory-blocked jobs return only while pressure is low. Returns (how many
        returned, whether pressure was high).
        """
        assert self._store is not None
        cell = media_brakes.read_cell()
        if cell.problem is not None:
            # No trustworthy limit to compare with: an unreadable cgroup must not look
            # like a changed limit and send every over-budget file round again.
            return 0, True
        config = media_brakes.settings(cell=cell)
        pressure = media_brakes.pressure_exceeded(cell, config)
        recovered = self._store.recover_memory_verdicts(
            lifted=self._verdict_lifted(cell, config),
            include_memory_blocked=not pressure,
        )
        if recovered:
            log.info("media worker: returned %d memory-blocked job(s) to pending", recovered)
        return recovered, pressure

    def _note_pressure(self, exceeded: bool) -> None:
        """Record a pressure reading; pressure that clears resets the retry backoff."""
        if exceeded:
            self._pressure_high = True
        elif self._pressure_high:
            self._pressure_high = False
            self._reset_memory_recovery()

    def _reset_memory_recovery(self) -> None:
        self._memory_recovery_interval = _MEMORY_RECOVERY_SECONDS
        self._memory_recovery_at = min(self._memory_recovery_at, _clock() + _MEMORY_RECOVERY_SECONDS)

    def _stop_child(self, child: subprocess.Popen, kind: str) -> None:
        """Stop the media child and its tools; record a stop of `kind` for its job.

        A pressure stop is a memory stop. A watchdog stop spends the time budget
        instead: it counts apart, waits for no memory, and after the stop limit the
        file is over budget, shown to the tenant as the memory over-budget outcome is.
        """
        assert self._store is not None
        cell = media_brakes.read_cell()
        config = media_brakes.settings(cell=cell)
        if kind == media_brakes.TIMEOUT:
            log.warning(
                "media worker: media child ran past %.0fs; stopping it",
                config.job_timeout_seconds,
            )
        else:
            log.warning(
                "media worker: memory pressure %s (anon %s B%s); stopping the media child",
                f"{cell.pressure_avg10:.1f}%" if cell.pressure_avg10 is not None else "unread",
                cell.anon,
                f", brakes unavailable: {cell.problem}" if cell.problem else "",
            )
        self._child_stopped = True
        self._unrecorded_stop = (kind, cell, config)
        with contextlib.suppress(OSError):
            os.killpg(child.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(timeout=5)
        if child.returncode is not None:
            _reap_group(child.pid)
        self._record_stop()

    def _record_allocation_abort(self, child_pid: int, returncode: int | None) -> bool:
        """Count the abort of a child that ran a PDF as a hard-limit memory stop; say whether it was one.

        PDFium answers an allocation that fails under the child's data limit by aborting the process,
        where every other engine raises `MemoryError`. The exit shows only the signal, so the abort of a
        child that ran a PDF job under the brakes is read as that stop. Without it the job would start
        a child again for ever instead of ending over budget. An abort of another cause reads the same;
        the stop limit then ends the job, and the log names the signal.
        """
        assert self._store is not None
        if self._allocation_abort_of == child_pid:
            return True
        if returncode != -signal.SIGABRT or self._child_stopped:
            return False
        jobs = [job for job in self._store.running_jobs() if job.media_type == "pdf"]
        if not jobs:
            return False
        cell = media_brakes.read_cell()
        config = media_brakes.settings(cell=cell)
        context = self._context_for(cell, config)
        for job in jobs:
            verdict = self._store.record_memory_stop(
                job, kind=media_brakes.HARD_LIMIT, stop_limit=config.stop_limit, context=context(job)
            )
            log.warning(
                "media worker: the child that ran %s died by SIGABRT under its data limit; job now %s",
                job.binary_path.name,
                verdict,
            )
            if verdict == media_jobs.OVER_BUDGET:
                self.publish_over_budget(job, context(job))
        self._allocation_abort_of = child_pid
        return True

    def _record_crash_stops(self, returncode: int | None) -> None:
        """Count a death of the media child that the supervisor did not cause against each job it ran.

        The caller passes only a child that died without its own cleanup, so it still owns the runtime
        record and the running jobs are its own. The recovery after this returns each job to run again,
        so without the count a file that kills its child would start a child for ever at the head of
        the queue. After the stop limit of crashes under one release the job is blocked as crashed and
        the jobs behind it run. A preview job keeps its own attempt limit. A recorded stop takes the job
        out of running, so a replayed exit counts it once.
        """
        assert self._store is not None
        if returncode is None or returncode == 0 or returncode in _PROTOCOL_EXIT_CODES:
            return
        stop_requested = returncode < 0 and -returncode in _STOP_REQUEST_SIGNALS
        if self._child_stopped or self._stop_event.is_set() or stop_requested:
            return
        signal_name = cuda_containment.signal_name(-returncode) if returncode < 0 else None
        stop_limit = media_brakes.settings().stop_limit
        error, context = media_jobs.crash_verdict(
            signal_name=signal_name,
            exit_status=None if returncode < 0 else returncode,
            release=__version__,
        )
        for job in self._store.running_jobs():
            if job.media_type == media_jobs.PREVIEW_MEDIA_TYPE:
                continue
            verdict = self._store.record_crash_stop(
                job,
                release=__version__,
                stop_limit=stop_limit,
                error=error,
                context=context,
                progress=self._speech_progress(job),
            )
            if verdict == media_jobs.CHILD_CRASHED:
                log.error(
                    "media worker: the media process kept dying while it ran %s (last %s); "
                    "blocked until a retry or another release",
                    job.binary_path.name,
                    signal_name or f"exit status {returncode}",
                )
                self.publish_crash_block(job, error, context)

    def _record_stop(self) -> None:
        """Record the stop that `_stop_child` made for each job its child ran, once.

        A held ledger leaves the stop unrecorded, and the child's exit records it before the exit
        returns the job. A recorded stop takes the job out of running, so a second pass counts it once.
        """
        assert self._store is not None
        if self._unrecorded_stop is None:
            return
        kind, cell, config = self._unrecorded_stop
        if kind == media_brakes.TIMEOUT:
            exceeded = media_brakes.timeout_context(config)
            for job in self._store.running_jobs():
                if job.media_type == media_jobs.PREVIEW_MEDIA_TYPE:
                    self._store.defer_preview_acknowledgement(job, "preview worker timed out")
                    continue
                verdict = self._store.record_timeout_stop(
                    job,
                    stop_limit=config.stop_limit,
                    context=exceeded,
                    progress=self._speech_progress(job),
                )
                if verdict == media_jobs.OVER_BUDGET:
                    log.warning(
                        "media worker: %s ran past the job timeout %d times; now over budget",
                        job.binary_path.name,
                        config.stop_limit,
                    )
                    self.publish_over_budget(job, exceeded)
        else:
            context = self._context_for(cell, config)
            for job in self._store.running_jobs():
                if job.media_type == media_jobs.PREVIEW_MEDIA_TYPE:
                    self._store.defer_preview_acknowledgement(job, "preview worker exceeded memory")
                    continue
                self._store.record_memory_stop(
                    job,
                    kind=kind,
                    stop_limit=config.stop_limit,
                    context=context(job),
                    progress=self._speech_progress(job),
                )
            self._memory_hold_until = _clock() + _MEMORY_WAIT_SECONDS
        self._unrecorded_stop = None

    def _commit_sidecar_extraction(
        self,
        job: _Job,
        *,
        expected_sidecar: str,
        expected_evidence_version: str | None = None,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None],
        text: str,
        engine: str,
        speakers: list[dict] | None = None,
        speaker_verification: str | None = None,
        asr: AsrFacts | None = None,
        ocr: OcrFacts | None = None,
        capture: CaptureFacts | None = None,
        replaces: str | None = None,
        supplied: transcript_links.Supplied | None = None,
    ) -> bool:
        if self._store is not None:
            payload: dict[str, object] = {
                "text": text,
                "engine": engine_with_ocr_text(engine, ocr),
                "speakers": speakers or [],
                "speaker_verification": speaker_verification or "unavailable",
            }
            if asr is not None and asr.reported:
                payload["asr"] = asr.as_payload()
            if ocr is not None:
                payload.update(media_jobs.extraction_ocr_fields(replace(
                    ocr, low_confidence_text=preserve._cap_low_confidence_text(ocr.low_confidence_text)
                )))
            if capture is not None:
                payload.update(media_jobs.extraction_capture_fields(capture))
            if replaces is not None:
                payload["replaces"] = replaces
            if supplied is not None:
                payload["supplied"] = supplied.payload()
            return self._store.record_result(
                job,
                kind="extraction",
                sidecar_before_hash=expected_sidecar,
                sidecar_before_evidence_version=expected_evidence_version,
                binary_identity=_result_binary_identity(expected_binary),
                payload=payload,
            )
        def commit():
            if not self._is_recall_admitted_media_sidecar(job.sidecar_path):
                return _STOPPED
            try:
                before, guard = read_guarded_text(self._vault_root, job.sidecar_path)
            except (OSError, UnicodeError, PathGuardError):
                return _STOPPED
            from . import media_processing

            if (
                self._identity(job) != expected_binary
                or not _result_basis_holds(
                    before,
                    media_type=job.media_type,
                    replaces=replaces,
                    expected_hash=expected_sidecar,
                    expected_version=expected_evidence_version,
                )
            ):
                log.warning("extraction result stale for %s; newer canonical input preserved", job.sidecar_path.name)
                return _STOPPED
            if replaces is None and media_processing.has_completed_transcript(
                before, media_type=job.media_type
            ):
                return _STOPPED
            if supplied is not None and not transcript_links.supply_holds(
                self._vault_root, self._rel(job.sidecar_path), parse_frontmatter(before)[0], supplied.payload()
            ):
                return _STOPPED
            writes, surplus = self._extraction_writes(
                job,
                before,
                guard,
                text=text,
                engine=engine,
                speakers=speakers,
                speaker_verification=speaker_verification,
                asr=asr,
                ocr=ocr,
                capture=capture,
                reprocessing=replaces is not None,
                supplied=None if supplied is None else supplied.payload(),
            )
            receipts = deferred_index.add_full_receipts(
                self._vault_root,
                [write.path.relative_to(self._vault_root).as_posix() for write in writes],
            )
            try:
                handoff, epoch_published = self._commit_deferred(writes)
            except ContentHashMismatchError:
                return _STOPPED
            except PathGuardError as error:
                if error.code != "PATH_GUARD_CONTENT":
                    raise
                return _STOPPED
            return handoff, receipts, surplus, epoch_published

        committed = self._holding_boundary("background_media_extraction_commit", commit)
        if committed is _STOPPED or committed is _BUSY:
            return False
        handoff, receipts, surplus, epoch_published = committed
        self._complete_deferred_graph_completion(handoff, receipts, epoch_published=epoch_published)
        self._retire_surplus_parts(surplus)
        # The transcript is published: a multitrack recording's track records are no longer needed to resume.
        self._discard_speech_progress(job)
        return True

    def _extraction_writes(
        self,
        job: _Job,
        before: str,
        guard: object,
        *,
        text: str,
        engine: str,
        speakers: list[dict] | None,
        speaker_verification: str | None,
        asr: AsrFacts | None,
        ocr: OcrFacts | None,
        capture: CaptureFacts | None,
        reprocessing: bool,
        supplied: dict[str, Any] | None = None,
    ) -> tuple[tuple[PlannedWrite, ...], tuple[Path, ...]]:
        """The writes for a job's finished extraction (`prior_extraction.extraction_writes`).

        `supplied` is the record of a transcript whose text this is: the sidecar takes its links in the same write.
        """
        return prior_extraction.extraction_writes(
            self._vault_root,
            job.sidecar_path,
            before,
            guard,
            binary_path=job.binary_path,
            text=text,
            engine=engine,
            speakers=speakers,
            speaker_verification=speaker_verification,
            diarize=job.diarize,
            speech_tracks=job.tracks,
            attempts=max(1, job.attempts),
            asr=asr,
            ocr=ocr,
            capture=capture,
            reprocessing=reprocessing,
            links=None if supplied is None else transcript_links.matched_fields(
                self._vault_root, supplied["transcripts"], text_from=supplied["text_from"]
            ),
        )

    def _rel(self, path: Path) -> str:
        return path.relative_to(self._vault_root).as_posix()

    def _compare_before_transcription(
        self,
        job: _Job,
        original: Path,
        claimed_content: str,
        *,
        reprocessing: bool,
        diarize: bool | None,
        tracks: object,
    ) -> transcript_links.Supplied | None:
        """A transcript whose text this automatic speech job takes instead of transcribing, or None (D3 step 1).

        Only a first transcription compares: never a request to transcribe again, a resumed run, a page that
        already has `transcripts`, or a recording whose speaker labels or separate microphones were asked for (D5).
        """
        if (
            job.media_type not in media_engines.SPEECH_KINDS
            or reprocessing
            or job.reprocess
            or diarize
            or tracks is not None
            or extract._diarize_enabled()
            or self._speech_progress(job)
            or transcript_links.TRANSCRIPTS in parse_frontmatter(claimed_content)[0]
        ):
            return None
        try:
            return transcript_links.compare_before_transcription(
                self._vault_root, self._rel(job.sidecar_path), original
            )
        except (runtime_resources.ModelBusyError, asr_runtime.ASRGpuBusy, MemoryError):
            raise
        except Exception as error:  # noqa: BLE001 - logged as D7 says; the recording is still transcribed
            transcript_links.log_failure(log, error, "transcript comparison failed for %s; transcribing", job.binary_path.name)
            return None

    def _reprocesses_completed(self, job: _Job) -> bool:
        """Whether this job re-extracts a transcript that is complete, so it must not touch the sidecar."""
        return job.reprocess and job.do_ocr and self._holds_completed_transcript(job)

    def _holds_completed_transcript(self, job: _Job) -> bool:
        from . import media_processing

        try:
            content, _guard = read_guarded_text(self._vault_root, job.sidecar_path)
        except (OSError, UnicodeError, PathGuardError):
            return False
        return media_processing.has_completed_transcript(content, media_type=job.media_type)

    def _commit_processing_failure(
        self,
        job: _Job,
        *,
        expected_sidecar: str,
        expected_evidence_version: str | None = None,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None],
        state: str,
        error: str,
        next_action: str,
        retryable: bool = True,
        blocked_reason: str | None = None,
        blocked_context: str | None = None,
        presented_pending: bool = False,
    ) -> bool:
        """Retain a failure and publish it against the same validated snapshot."""
        if self._reprocesses_completed(job):
            # The complete transcript is the one thing a failed re-extraction must not damage,
            # so the failure lives on the job alone and the sidecar bytes stay as they are.
            if self._store is None:
                return True
            return self._store.mark(
                job, state, error, blocked_reason=blocked_reason, blocked_context=blocked_context
            )
        if self._store is not None:
            payload: dict[str, object] = {
                "error": error,
                "next_action": next_action,
                "retryable": retryable,
            }
            if presented_pending:
                payload["presented_state"] = media_jobs.PENDING
            return self._store.record_result(
                job,
                kind="failure",
                sidecar_before_hash=expected_sidecar,
                sidecar_before_evidence_version=expected_evidence_version,
                binary_identity=_result_binary_identity(expected_binary),
                payload=payload,
                terminal_state=state,
                blocked_reason=blocked_reason,
                blocked_context=blocked_context,
            )
        for _attempt in range(3):

            def commit():
                if not self._is_recall_admitted_media_sidecar(job.sidecar_path):
                    return _STOPPED
                try:
                    before, guard = read_guarded_text(self._vault_root, job.sidecar_path)
                except (OSError, UnicodeError, PathGuardError):
                    return _STOPPED
                from . import media_processing

                if (
                    self._identity(job) != expected_binary
                    or not _sidecar_input_matches(before, expected_sidecar, expected_evidence_version)
                ):
                    log.warning("processing failure stale for %s; newer canonical input preserved", job.sidecar_path.name)
                    return _STOPPED
                if media_processing.has_completed_transcript(before, media_type=job.media_type):
                    return _STOPPED
                if presented_pending:
                    target = preserve.render_sidecar_processing_pending(
                        before, attempts=max(1, job.attempts), next_action=next_action
                    )
                else:
                    target = preserve.render_sidecar_processing_failure(
                        before,
                        state=state,
                        attempts=max(1, job.attempts),
                        error=error,
                        retryable=retryable,
                        next_action=next_action,
                    )
                receipts = deferred_index.add_full_receipts(
                    self._vault_root,
                    [job.sidecar_path.relative_to(self._vault_root).as_posix()],
                )
                try:
                    handoff, epoch_published = self._commit_deferred(
                        (PlannedWrite(job.sidecar_path, target, expected_hash=content_hash(before), guard=guard),)
                    )
                except ContentHashMismatchError:
                    return _RETRY
                except PathGuardError as conflict:
                    if conflict.code != "PATH_GUARD_CONTENT":
                        raise
                    return _RETRY
                return handoff, receipts, epoch_published

            committed = self._holding_boundary("background_media_failure_commit", commit)
            if committed is _RETRY:
                continue
            if committed is _STOPPED or committed is _BUSY:
                return False
            handoff, receipts, epoch_published = committed
            self._complete_deferred_graph_completion(handoff, receipts, epoch_published=epoch_published)
            return True
        return False

    def _commit_deferred(
        self,
        writes: tuple[PlannedWrite, ...],
        *,
        publication_intents: list[object] | None = None,
    ) -> tuple[DeferredGraphCompletion, bool]:
        """Commit media writes and publish their graph epoch inside the caller's one boundary hold.

        The epoch used to take the boundary a second time, and a foreground write could be
        refused that take, which left the graph floor ahead of its checkpoint and sent the
        next write to a whole-vault rebuild. The flag says whether the epoch is published.
        """
        handoff = preserve.commit_media_sidecar_writes(
            self._vault_root,
            writes,
            post_commit_fanout=False,
            defer_graph_completion=True,
            publication_intents_out=publication_intents,
        )
        assert isinstance(handoff, DeferredGraphCompletion)
        return handoff, self._publish_epoch_in_hold(handoff)

    def _publish_epoch_in_hold(self, handoff: DeferredGraphCompletion) -> bool:
        """Publish a committed batch's graph epoch inside the hold that committed it; True once published."""
        if handoff.checkpoint is None:
            return True  # a store-mode commit carries its graph rows; no epoch is owed
        try:
            return self._publish_deferred_epoch(handoff)
        except Exception:  # noqa: BLE001 - the pages are committed; the completion recovers the epoch
            log.warning("media graph epoch not published inside the commit hold", exc_info=True)
            return False

    def _publish_deferred_epoch(self, token: DeferredGraphCompletion) -> bool:
        """Write the batch's graph floor and checkpoint; the caller holds the vault boundary.

        True once the checkpoint is durable. False when the floor or checkpoint moved since the
        content commit, so the epoch needs recovery instead. The checkpoint stays a separate
        transaction from the media pages (a rollback of pages must not drag an open checkpoint
        file down with it on Windows), yet it rides the commit's own boundary hold: a second take
        could be refused by a foreground write and leave the floor ahead of the checkpoint.
        """
        assert token.checkpoint is not None
        floor_path = graph_sync.floor_path(self._vault_root)
        checkpoint_path = graph_sync.checkpoint_path(self._vault_root)
        try:
            floor_raw = graph_sync._read_bounded_bytes(
                floor_path, limit=graph_sync._FLOOR_READ_LIMIT, vault_root=self._vault_root
            )
        except FileNotFoundError:
            return False
        floor = graph_sync.GraphSyncGenerationFloor.parse(floor_raw)
        if floor is None or floor.generation != token.checkpoint.generation:
            return False
        floor_content = floor_raw.decode("utf-8")
        try:
            checkpoint_raw = graph_sync._read_bounded_bytes(
                checkpoint_path, limit=graph_sync._CHECKPOINT_READ_LIMIT, vault_root=self._vault_root
            )
        except FileNotFoundError:
            predecessor = None
            checkpoint_hash = MISSING_CONTENT_HASH
        else:
            predecessor = graph_sync.GraphSyncCheckpoint.parse(checkpoint_raw)
            checkpoint_hash = (
                content_hash(checkpoint_raw.decode("utf-8")) if predecessor is not None else None
            )
        if predecessor != token.predecessor or checkpoint_hash is None:
            return False
        batch_atomic_write(
            [
                PlannedWrite(floor_path, floor_content, expected_hash=content_hash(floor_content)),
                PlannedWrite(
                    checkpoint_path, token.checkpoint.render(), expected_hash=checkpoint_hash
                ),
            ],
            vault_root=self._vault_root,
            post_commit_fanout=False,
        )
        return True

    def _complete_deferred_graph_completion(
        self,
        token: DeferredGraphCompletion,
        receipts: list[deferred_index.DeferredReceipt],
        *,
        publication_intents: tuple[object, ...] | list[object] = (),
        recover_on_mismatch: bool = False,
        parent_receipted_handoff: bool = False,
        epoch_published: bool = False,
    ) -> bool:
        """Publish the epoch (unless the commit's own hold already did), then fan out the batch."""
        publication_intents = tuple(publication_intents)
        if token.checkpoint is None:
            # A store-mode commit: the graph rows committed with the page, so no fan-out is owed.
            deferred_index.clear_full_receipts(self._vault_root, receipts)
            return True
        completed = False
        index_reports: list[object] = []
        registered_checkpoint: graph_sync.GraphSyncCheckpoint | None = None
        try:
            needs_recovery = False
            if not epoch_published:
                with get_manager().mutation_guard(
                    self._vault_root,
                    operation="background_media_graph_completion",
                    holder_kind="background",
                ):
                    needs_recovery = not self._publish_deferred_epoch(token)
            if needs_recovery:
                if not recover_on_mismatch or not index_sync.recover_full_receipt_graph_epoch(
                    self._vault_root, build=False
                ):
                    return False
            fanout_scope = (
                epistemic_graph.parent_receipted_graph_handoff(
                    self._vault_root,
                    state_root=get_manager()
                    ._mutation_coordinator_for(self._vault_root)
                    .state_root,
                    receipts=tuple(receipts),
                )
                if parent_receipted_handoff
                else contextlib.nullcontext()
            )
            with fanout_scope:
                if parent_receipted_handoff:
                    registered_checkpoint = graph_sync.read_checkpoint(self._vault_root)
                try:
                    completed = post_commit_batch_fanout(
                        self._vault_root,
                        list(token.replaced),
                        index_reports if parent_receipted_handoff else None,
                        None,
                        # The checkpoint names the pages this batch created; the fan-out must
                        # report the same set or the incremental refresh refuses the batch.
                        created_paths=[
                            self._vault_root / rel for rel in token.checkpoint.created_paths
                        ],
                        publication_intents=publication_intents,
                    )
                finally:
                    if (
                        parent_receipted_handoff
                        and registered_checkpoint is not None
                        and graph_sync.read_checkpoint(self._vault_root)
                        == registered_checkpoint
                        and any(
                            isinstance(report, index_sync.IndexSyncReport)
                            and any(
                                component.component == "epistemic_graph"
                                and component.outcome == "registered"
                                for component in report.components
                            )
                            for report in index_reports
                        )
                    ):
                        graph_sync.start_registered_detached(
                            self._vault_root,
                            state_root=get_manager()
                            ._mutation_coordinator_for(self._vault_root)
                            .state_root,
                            expected_checkpoint=registered_checkpoint,
                        )
            if completed is True:
                deferred_index.clear_full_receipts(self._vault_root, receipts)
                completed = True
                return True
        except Exception:  # noqa: BLE001 - canonical media is already committed
            log.exception("media deferred graph completion failed")
        finally:
            if not completed and publication_intents:
                from . import file_watcher

                file_watcher.abort_publication_intents(
                    publication_intents, force_paths=token.replaced
                )
        return False

    def _run_clip(self, job: _Job, *, hand_off_frames: bool = True) -> str | None:
        """CLIP-embed an image (one vector) or a video (per-keyframe vectors) so it's
        findable by visual content — video at the specific moment, not as one blur.

        `_SCENES_HANDED_OFF` when a video's scene frames went to the parent, which commits them;
        `_SCENES_BUSY` when a re-detection could not take the vault boundary; else None.
        """
        try:
            request = self._scene_request(job)
        except (ValueError, OSError, sqlite3.Error):
            # Without the request the job cannot tell which scene work it owes, so it stores no vectors.
            log.exception("CLIP skip %s: its scene state could not be read", job.binary_path.name)
            return None
        return self._embed_pictures(job, request, hand_off_frames=hand_off_frames)

    def _scene_request(self, job: _Job) -> _SceneRequest | None:
        """The video's re-detection request as this job reads it before its scene work; None without scene work.

        Raises ValueError, OSError or sqlite3.Error when the scene state cannot be read.
        """
        if job.media_type != "video" or not embeddings.clip_enabled() or not scene_frames.scene_frames_enabled():
            return None
        # A verdict or a failed re-detection of other bytes ends here, also for frames without a hash (D5, D6).
        state = self._scene_store().settle_scene_state(
            self._scene_rel(job), scene_frames.recorded_video_sha256(self._vault_root, job.sidecar_path)
        )
        return _SceneRequest(
            bool(state and state["requested"]), state["request"] if state else 0, state["window"] if state else None
        )

    def _queue_waiting_redetection(self, job: _Job, *, now: bool = True) -> bool:
        """Once a claim of a video has settled, queue its picture stage for a re-detection that no job runs (D6);
        whether it did.

        A request made while the claim ran merged its job into the claimed row, which the settlement may
        have ended or failed, whatever the claim's stages. Each settler calls this: the child or inline
        worker after its claim, the parent after a hand-off or a publication, and the startup scan for a
        claim that a stopped worker never settled. The store answers True at most once per request
        (`requeue_waiting_redetection`), so a job that keeps failing does not loop. `now=False` only spends
        that answer, for a caller that queues the video itself.
        """
        if job.media_type != "video":
            return False
        if self._store is None and not media_jobs.job_store_path(self._vault_root).is_file():
            return False  # an inline worker's vault without a job store has no request
        try:
            due = self._scene_store().requeue_waiting_redetection(
                job.binary_path, job.media_type, live_jobs=self._store is not None
            )
        except (ValueError, OSError, sqlite3.Error):
            log.warning("scene re-detection of %s: its waiting request could not be read", job.binary_path.name, exc_info=True)
            return False
        if due and now:
            self._queue_redetection(job.binary_path, job.sidecar_path, job.media_type)
        return due and now

    def _queue_redetection(self, binary_path: Path, sidecar_path: Path, media_type: str) -> None:
        """Queue the picture stage of a video whose re-detection waits, as `redetect-scenes` queues it (D6).

        The merge keeps a failed row's state, which no worker claims, so that row returns to pending with
        every stage it holds, as `retry` returns it. A blocked row keeps its block and its stop counts: a
        crash or a timeout ends there, and `status` reports the request waiting with the row's next step.
        """
        self.enqueue(binary_path=binary_path, sidecar_path=sidecar_path, media_type=media_type, do_ocr=False, do_clip=True)
        if self._store is not None:
            self._store.retry(binary_path=binary_path, media_type=media_type, include_failed=True, include_blocked=False)

    def _scene_rel(self, job: _Job) -> str:
        """The video's vault-relative path, as its scene state names it."""
        return job.binary_path.resolve().relative_to(self._vault_root.resolve()).as_posix()

    def _embed_pictures(self, job: _Job, request: _SceneRequest | None, *, hand_off_frames: bool) -> str | None:
        """The work of `_run_clip`; `request` is the re-detection request that a video's scene work reads."""
        is_video = job.media_type == "video"
        # Each outcome below that does not run the video's scene work ends a re-detection that
        # waits for it, with its reason, except changed bytes: the job of the new bytes runs it (D6).
        # The count fences each ending to the request this job read; without one, the ending reads it then.
        count = request.count if request is not None else None
        if not embeddings.clip_enabled():
            # A job queued before CLIP was turned off skips it, as the scan does.
            if is_video:
                self._fail_redetection(job, None, "picture search is off")
            return None
        if not self._is_recall_admitted_media_sidecar(job.sidecar_path):
            if is_video:
                self._fail_redetection(job, None, "the video is no longer available for picture search", request=count)
            return None
        from . import face_scan, face_store, media_processing, media_store, scene_work

        work: scene_work.SceneWork | None = None
        frames: list | None = None
        # The face step reads the pictures this step decodes: each video keyframe it embeds, or the image.
        faces_on = face_store.active(self._vault_root)
        keyframes: list[tuple[float, object]] | None = [] if faces_on and is_video else None
        faces = None
        # Every outcome but scene work commits the faces: with faces off, the commit drops the faces of
        # changed bytes. Scene work commits them only for the pictures it decoded.
        commit_faces = True
        expected_binary = self._identity(job)
        if expected_binary is None:
            log.warning("CLIP skip %s: media identity unavailable", job.binary_path.name)
            if is_video:
                self._fail_redetection(job, None, "the video could not be read", request=count)
            return None
        if request is not None and request.waiting and request.window is not None:
            return self._run_deeper_pass(job, request, expected_binary, hand_off=hand_off_frames)
        try:
            rel = job.binary_path.resolve().relative_to(self._vault_root.resolve()).as_posix()
        except (ValueError, OSError) as e:
            log.warning("CLIP skip %s: %s", job.binary_path.name, e)
            return None
        try:
            with media_store.logical_view(self._vault_root, job.binary_path) as view:
                if request is not None:
                    work = self._plan_scene_work(job, rel, view, request, faces_on=faces_on)
                    frames = work.vectors
                    # Faces off: the commit drops the faces of changed bytes, as it does outside scene work.
                    faces, commit_faces = work.faces, work.faces_scanned or not faces_on
                elif is_video and keyframes is not None:
                    frames = embeddings.embed_video_frames(view, keyframes_out=keyframes)
                elif is_video:
                    frames = embeddings.embed_video_frames(view)
                else:
                    vec = embeddings.embed_image(view)
                if faces_on and work is None:
                    # Never raises: a face failure leaves the CLIP result as it is.
                    faces = face_scan.detect(self._vault_root, view, keyframes)
                    keyframes = None
        except embeddings.ClipUnavailable as e:
            log.warning("CLIP unavailable for %s: %s", job.binary_path.name, e)
            if is_video:
                self._fail_redetection(job, rel, f"the video's pictures could not be read: {e}", request=count)
            return None
        except runtime_resources.ModelBusyError:
            raise
        except Exception:  # noqa: BLE001 — a bad image must not kill the worker
            log.exception("CLIP embedding failed for %s", job.binary_path.name)
            if is_video:
                self._fail_redetection(job, rel, "the video's pictures could not be read", request=count)
            return None
        # The CLIP commit writes only the CLIP index, which no semantic input or canonical
        # page reads, so it must not advance the commit generation and stale the stamps of
        # concurrent writes. Scene frames take their own mutation_guard, after this one is released.
        clip_guard = get_manager().projection_guard(
            self._vault_root, operation="background_media_clip_commit"
        )
        face_page: tuple[str, float] | None = None
        ended: str | None = None
        with clip_guard:
            if not self._is_recall_admitted_media_sidecar(job.sidecar_path):
                ended = "the video is no longer available for picture search"
            elif self._identity(job) != expected_binary:
                log.warning(
                    "CLIP result stale for %s; changed media was not indexed",
                    job.binary_path.name,
                )
                return None
            else:
                try:
                    mtime = media_processing.held_path(self._vault_root, job.binary_path).stat().st_mtime
                except OSError as e:
                    log.warning("CLIP skip %s: %s", job.binary_path.name, e)
                    ended = "the video could not be read"
                else:
                    if is_video and frames is not None:
                        self._clip_index.upsert_frames(rel, frames, mtime)
                        log.info("CLIP-indexed %s (%d keyframes)", job.binary_path.name, len(frames))
                    elif not is_video:
                        self._clip_index.upsert(rel, vec, mtime)
                        log.info("CLIP-indexed %s", job.binary_path.name)
                    if commit_faces:
                        face_page = (rel, mtime)
        if ended is not None:
            if is_video:
                self._fail_redetection(job, rel, ended, request=count)
            return None
        # The faces commit after the guard is released, so a foreground write never waits for grouping. They
        # carry the scanned bytes' mtime; a change since then has its own CLIP job, which scans them again.
        # Without faces the commit only drops faces of changed bytes, by mtime, so it needs no identity check.
        if face_page is not None and (faces is None or self._identity(job) == expected_binary):
            face_scan.commit(self._vault_root, face_page[0], faces, mtime=face_page[1])
        if work is None:
            if is_video:
                self._fail_redetection(job, rel, "scene frames are off", request=count)
            return None
        # The frames take their own holds once the projection guard is released: encoding them
        # ran with no boundary held, and only the commit of their files holds it.
        return self._persist_scene_work(job, rel, work, expected_binary=expected_binary, hand_off=hand_off_frames)

    def _run_deeper_pass(
        self,
        job: _Job,
        request: _SceneRequest,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None],
        *,
        hand_off: bool,
    ) -> str | None:
        """Run a deeper pass (D15): plan its frames, then per batch of 40 store the picture rows and commit the frames.

        The rows of a batch go first, at that batch's times only, so a stop between them leaves picture
        times without a frame, which the next run of the pass or completion fills. The stored vectors and
        frames stay. A store-mode media child cannot commit, so it stores the rows per batch and hands all
        the frames to the parent at the end. `status` reads the counts written after each batch.
        """
        from . import media_store, scene_work

        assert request.window is not None
        rel = self._scene_rel(job)
        store = self._scene_store()
        window, count = request.window, request.count
        child = self._hands_work_to_parent()
        started = time.time()
        encoded = committed = 0

        def progress(**extra: Any) -> None:
            try:
                store.record_pass_progress(rel, count, encoded=encoded, committed=committed, **extra)
            except (ValueError, sqlite3.Error):
                log.warning("deeper pass of %s: its progress could not be recorded", job.binary_path.name, exc_info=True)

        if scene_frames.picture_sample_capacity(self._vault_root) is not None:
            # The vault turned exact after the request: its catalog binds the picture samples to the whole set.
            self._fail_redetection(job, rel, "this vault's catalog cannot add frames to a video", request=count)
            return None
        handed: list[scene_work.Candidate] = []
        try:
            with media_store.logical_view(self._vault_root, job.binary_path) as view:
                frames = scene_frames.frame_set(self._vault_root, job.binary_path)
                if frames.stale:
                    # Frames of other bytes go with the next ordinary job of the new bytes, not with a pass.
                    self._fail_redetection(
                        job, rel, "the video changed since its frames were detected; ask again once its job ends",
                        request=count,
                    )
                    return None
                progress(step="detecting", started_at=started)
                plan = scene_work.deepen(
                    view, frames, window.start_ms / 1000, window.end_ms / 1000, window.max_gap_ms / 1000,
                    ceiling=embeddings.scene_ceiling(),
                )
                progress(step="adding_frames")
                first = max((frame.index for frame in frames.current), default=-1) + 1
                for start in range(0, len(plan.scenes), scene_frames.FRAME_BATCH):
                    batch = scene_work.encode_batch(
                        view, plan.scenes[start:start + scene_frames.FRAME_BATCH], first_index=first + start
                    )
                    encoded += len(batch.vectors or ())
                    if batch.vectors and not self._store_pass_rows(job, batch.vectors, expected_binary):
                        if self._same_bytes(job, expected_binary):
                            self._fail_redetection(
                                job, rel, "the video is no longer available for picture search", request=count,
                                added=committed,
                            )
                        return None  # changed bytes leave the request waiting for the job of the new bytes
                    if child:
                        handed.extend(batch.candidates or ())
                        progress()
                        continue
                    batch.request, batch.digest = count, frames.video_sha256
                    status = self._commit_scene_work(job, rel, batch, expected_binary) if batch.candidates else None
                    committed += batch.committed
                    progress()
                    if status is _BUSY:
                        return _SCENES_BUSY  # the request stays waiting; the rerun adds only frames still missing
                    if status is _PASS_ENDED:
                        return None  # the commit ended the request with its reason
        except embeddings.ClipUnavailable as error:
            self._fail_redetection(
                job, rel, f"the video's pictures could not be read: {error}", request=count, added=committed
            )
            return None
        except runtime_resources.ModelBusyError:
            raise
        except Exception:  # noqa: BLE001 — a bad video must not kill the worker
            log.exception("deeper pass of %s failed", job.binary_path.name)
            self._fail_redetection(job, rel, "the video's pictures could not be read", request=count, added=committed)
            return None
        work = scene_work.SceneWork(
            scene_work.DEEPEN, False, candidates=handed, request=count, digest=frames.video_sha256,
            deeper={"left_out": plan.left_out, "started_at": started, "video_seconds": plan.length},
            committed=committed,
        )
        if child and handed:
            if not hand_off:
                log.info("deeper pass frames for %s dropped: this claim has another outcome to settle", job.binary_path.name)
                return None
            return _SCENES_HANDED_OFF if self._hand_scene_work_to_parent(job, work, expected_binary) else None
        self._finish_deeper_pass(rel, work)
        return None

    def _store_pass_rows(
        self,
        job: _Job,
        vectors: list[tuple[float, Any]],
        expected_binary: tuple[tuple[int, int, int, int, int], str | None],
    ) -> bool:
        """Store one deeper-pass batch's picture rows at their times only, as `_embed_pictures` stores a video's rows."""
        from . import media_processing

        clip_guard = get_manager().projection_guard(self._vault_root, operation="background_media_clip_commit")
        with clip_guard:
            if not self._is_recall_admitted_media_sidecar(job.sidecar_path) or self._identity(job) != expected_binary:
                return False
            try:
                mtime = media_processing.held_path(self._vault_root, job.binary_path).stat().st_mtime
            except OSError:
                return False
            self._clip_index.add_frames(self._scene_rel(job), vectors, mtime)
        return True

    def _finish_deeper_pass(self, rel: str, work: Any) -> None:
        """End a deeper pass with its report: frames added, frames the ceiling left out, and the time it took.

        The report also keeps the video's length, so a later request whose range ends past the video can
        tell that the stored frames meet it (`media_processing.redetect_scenes`).
        """
        facts = work.deeper or {}
        started = facts.get("started_at")
        report = media_jobs.redetection_report(
            "done", added=work.committed, left_out=int(facts.get("left_out") or 0),
            seconds=time.time() - started if isinstance(started, (int, float)) else None,
        )
        if isinstance(facts.get("video_seconds"), (int, float)):
            report["video_seconds"] = round(float(facts["video_seconds"]), 3)
        self._scene_store().finish_redetection(rel, report, work.request)
        log.info("deeper pass of %s: added %d frame(s), left out %s", rel, work.committed, report.get("left_out"))

    def _scene_store(self) -> MediaJobStore:
        """The store of the video's scene state (verdict, re-detection); an inline worker opens it too."""
        return self._store if self._store is not None else MediaJobStore(self._vault_root)

    def _plan_scene_work(self, job: _Job, rel: str, view: Any, request: _SceneRequest, *, faces_on: bool) -> Any:
        """Read the video's stored frames and vectors, then decode and encode this job's scene work."""
        from . import face_scan, scene_work

        frames = scene_frames.frame_set(self._vault_root, job.binary_path)

        def scan(keyframes: list[tuple[float, object]]) -> list | None:
            return face_scan.detect(self._vault_root, view, keyframes)

        work = scene_work.plan(
            view,
            frames,
            self._clip_index.frame_timestamps(rel),
            capacity=scene_frames.picture_sample_capacity(self._vault_root),
            redetect=request.waiting,
            scan_faces=scan if faces_on else None,
        )
        work.request = request.count
        return work

    def _persist_scene_work(
        self,
        job: _Job,
        rel: str,
        work: Any,
        *,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None],
        hand_off: bool = True,
    ) -> str | None:
        """Record what the job's scene work found, then commit its frames here or hand them to the parent.

        Soft-fails entirely: the video's vectors are already upserted, so a frame persistence failure
        only costs the viewable frames, never the search index. A store-mode vault commits frames only
        on the store thread, which the media child does not have (`_hand_scene_work_to_parent`).
        """
        from . import scene_work

        store = self._scene_store()
        if work.kind == scene_work.REBUILD:
            if work.missed:
                # A stored time the video does not show: the scan skips the video until it is re-detected (D5).
                store.record_scene_verdict(rel, scene_frames.recorded_video_sha256(self._vault_root, job.sidecar_path))
                log.warning(
                    "scene frames: %d stored frame time(s) of %s are not in the video; it needs re-detection",
                    work.missed, job.binary_path.name,
                )
        elif work.kind == scene_work.DETECT:
            # No frame of these bytes is left, so no stored time can miss. A re-detection ends the
            # verdict only once its frames commit (`finish_redetection`), so a failed one keeps it.
            store.clear_scene_verdict(rel)
        if work.kind == scene_work.UNCHANGED:
            store.finish_redetection(
                rel, media_jobs.redetection_report("unchanged", kept=len(work.detected_ms or ())), work.request
            )
            log.info("scene re-detection: %s is unchanged", job.binary_path.name)
            return None
        if not work.writes_frames():
            return None
        if self._hands_work_to_parent():
            if not hand_off:
                log.info("scene frames for %s dropped: this claim has another outcome to settle", job.binary_path.name)
                return None
            return _SCENES_HANDED_OFF if self._hand_scene_work_to_parent(job, work, expected_binary) else None
        status = self._commit_scene_work(job, rel, work, expected_binary)
        return _SCENES_BUSY if status is _BUSY else None

    def _commit_scene_work(
        self,
        job: _Job,
        rel: str,
        work: Any,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None] | None,
    ) -> object:
        """Commit a video's scene work in bounded holds; `_BUSY` when the vault boundary stayed busy, and
        `_PASS_ENDED` when a deeper pass's batch failed and ended its request.

        Frames of other bytes go first, then the added frames in batches, each in its own hold
        (`scene_work.commit`, D5). A re-detection then trashes the frames that no scene matches, one
        per hold, and records its report (D6). A failed batch or changed media stops the work before
        anything is trashed.
        """
        from . import media_store, scene_work

        root, video = self._vault_root, job.binary_path
        redetect = work.kind == scene_work.REDETECT
        deepen = work.kind == scene_work.DEEPEN

        def remove(chunk: list) -> object:
            def unit() -> bool:
                if not self._scene_frames_hold(job, expected_binary):
                    return False
                scene_frames.remove_scene_frames(root, video, chunk)
                return True

            return self._holding_boundary("background_media_scene_frame_remove", unit)

        def add(batch: list, digest: str | None) -> object:
            try:
                prepared = scene_frames.prepare_scene_frames(
                    root,
                    video,
                    [(scene, jpeg) for scene, jpeg, _index in batch],
                    parent_clip_samples=work.clip_samples if work.exact_v4 else None,
                    indices=[index for _scene, _jpeg, index in batch],
                    video_sha256=digest,
                )
            except Exception:  # noqa: BLE001 — persistence is strictly additive
                log.exception("scene frame persistence failed for %s", video.name)
                prepared = None
            return self._commit_prepared_scene_frames(job, prepared, expected_binary) if prepared else None

        try:
            done = scene_work.commit(root, video, work, remove=remove, add=add)
        except (OSError, ValueError) as error:
            log.warning("scene frames for %s skipped: %s", video.name, error)
            if redetect or deepen:
                self._fail_redetection(
                    job, rel, f"the video could not be read: {error}", request=work.request,
                    **({"added": work.committed} if deepen else {}),
                )
            return _PASS_ENDED if deepen else None
        trashed = 0
        try:
            if done.stopped_by is _BUSY:
                log.info("scene frames for %s wait: the vault boundary stayed busy", video.name)
                return _BUSY
            if deepen:
                # A deeper pass adds frames and trashes none; its caller ends the request (D15).
                work.committed += len(done.written)
                if done.finished:
                    return None
                if self._same_bytes(job, expected_binary):
                    self._fail_redetection(
                        job, rel, "a batch of new frames could not be saved", request=work.request,
                        added=work.committed,
                    )
                return _PASS_ENDED
            kept = len(done.frames.matched_times() & set(work.detected_ms or ())) if redetect else 0
            if not done.finished:
                # A failed step removes no further frame; frames of earlier batches stay (D5, D6). Changed
                # bytes leave the request waiting: the job for the new bytes runs it.
                if redetect and self._same_bytes(job, expected_binary):
                    self._fail_redetection(
                        job, rel, "a batch of new frames could not be saved", request=work.request,
                        kept=kept, added=len(done.written), replaced=done.replaced,
                    )
                return None
            if not redetect:
                return None
            # The holds above proved the bytes unchanged, so the hash taken first still names them.
            frames = scene_frames.frame_set(root, video, digest=done.digest)
            victims = scene_frames.frames_to_trash(frames, work.detected_ms or ())
            linked = scene_frames.linked_frames(root, victims)
            stayed: list[str] = []
            for frame in (frame for frame in victims if frame.jpg.name not in linked):
                # One frame per hold: moving a frame reads every page's links, so a hold of many
                # frames would keep a foreground save waiting past its deadline (D6).
                def unit(frame=frame) -> bool | None:
                    if not self._scene_frames_hold(job, expected_binary):
                        return None
                    try:
                        # A link made since the check above keeps its frame, as `delete_file` refuses it.
                        return scene_frames.trash_scene_frame(root, frame)
                    except Exception:  # noqa: BLE001 — one frame that cannot move must not stop the rest
                        log.warning("scene re-detection of %s: %s stayed", video.name, frame.jpg.name, exc_info=True)
                        stayed.append(frame.jpg.name)
                        return True

                with contextlib.ExitStack() as pinned:
                    if frame.picture:
                        try:
                            # The trash moves the bytes, so an evicted JPEG is fetched before the hold: a slow
                            # store would otherwise keep a foreground save waiting past its deadline.
                            pinned.enter_context(media_store.local_originals(root, (frame.jpg,), walk=False))
                        except Exception:  # noqa: BLE001 — a store that cannot serve one frame must not stop the rest
                            log.warning("scene re-detection of %s: %s stayed", video.name, frame.jpg.name, exc_info=True)
                            stayed.append(frame.jpg.name)
                            continue
                    moved = self._holding_boundary("background_media_scene_frame_trash", unit)
                if moved is _BUSY:
                    log.info("scene re-detection of %s waits: the vault boundary stayed busy", video.name)
                    return _BUSY
                if moved is None:
                    # Changed bytes leave the request waiting for their own job; a page that left recall ends it.
                    if self._same_bytes(job, expected_binary):
                        self._fail_redetection(
                            job, rel, "the video is no longer available for picture search", request=work.request,
                            kept=kept, added=len(done.written), replaced=done.replaced, trashed=trashed,
                            linked=sorted(linked),
                        )
                    return None
                if moved is False:
                    linked.add(frame.jpg.name)
                elif frame.jpg.name not in stayed:
                    trashed += 1
            counts = {"kept": kept, "added": len(done.written), "replaced": done.replaced,
                      "trashed": trashed, "linked": sorted(linked)}
            if stayed:
                self._fail_redetection(
                    job, rel, f"{len(stayed)} frame(s) could not be moved to the trash",
                    request=work.request, stayed=stayed, **counts,
                )
            else:
                unrepaired = sorted(
                    frame.jpg.name for frame in frames.current if not frame.picture and frame not in victims
                )
                report = media_jobs.redetection_report("done", **counts, unrepaired=unrepaired)
                self._scene_store().finish_redetection(rel, report, work.request)
            log.info(
                "scene re-detection of %s: kept %d, added %d, trashed %d, kept %d linked frame(s)",
                video.name, kept, len(done.written), trashed, len(linked),
            )
            return None
        finally:
            if (done.written or trashed) and semantic_segments.semantic_segments_enabled():
                # One re-embed of the video's page, queued after every added frame's OCR (FIFO), so
                # semantic segmentation sees the visual and OCR boundary events, also after a failed batch.
                self.enqueue(
                    binary_path=video, sidecar_path=job.sidecar_path, media_type=job.media_type,
                    do_ocr=False, do_clip=False, do_reembed=True,
                )

    def _fail_redetection(
        self, job: _Job, rel: str | None, reason: str, *, request: int | None = None, **counts: Any
    ) -> None:
        """End the video's waiting re-detection as failed, with the reason that `status` reports.

        `request` is the count of requests that the job read (`_scene_request`); a request made since
        stays waiting. None, for a job that read none, ends the request that waits now.
        """
        if self._store is None and not media_jobs.job_store_path(self._vault_root).is_file():
            return  # an inline worker's vault without a job store has no request
        try:
            rel = rel if rel is not None else self._scene_rel(job)
            store = self._scene_store()
            state = store.scene_state(rel)
            if state is None or not state["requested"]:
                return
            page_sha256 = scene_frames.recorded_video_sha256(self._vault_root, job.sidecar_path)
            report = media_jobs.redetection_report("failed", reason=reason, **counts)
            if store.fail_redetection(rel, report, page_sha256, state["request"] if request is None else request):
                log.warning("scene re-detection of %s failed: %s", job.binary_path.name, reason)
        except (ValueError, sqlite3.Error):
            log.warning("scene re-detection of %s: its failure could not be recorded", job.binary_path.name, exc_info=True)

    def _same_bytes(
        self, job: _Job, expected_binary: tuple[tuple[int, int, int, int, int], str | None] | None
    ) -> bool:
        """Whether the video still has the bytes that the scene work read; changed bytes get their own job."""
        return expected_binary is None or self._identity(job) == expected_binary

    def _scene_frames_hold(
        self,
        job: _Job,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None] | None,
    ) -> bool:
        """Whether the video and its sidecar are still the ones that the frames were decoded from."""
        if not self._is_recall_admitted_media_sidecar(job.sidecar_path):
            return False
        if expected_binary is not None and self._identity(job) != expected_binary:
            log.warning(
                "scene-frame result stale for %s; changed media was not persisted",
                job.binary_path.name,
            )
            return False
        return True

    def _hand_scene_work_to_parent(
        self,
        job: _Job,
        work: Any,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None],
    ) -> bool:
        """Record the encoded frames for the parent to commit; True once recorded.

        Soft-fails like the commit does: a frame set that cannot be recorded costs only the viewable frames.
        """
        from . import scene_work

        if not self._scene_frames_hold(job, expected_binary):
            return False
        try:
            content, _guard = read_guarded_text(self._vault_root, job.sidecar_path)
            payload: dict[str, object] = {
                "frames": [
                    {
                        "rep_ts": float(scene.rep_ts),
                        "jpeg": None if jpeg is None else base64.b64encode(jpeg).decode("ascii"),
                        "place": place,
                    }
                    for scene, jpeg, place in work.candidates or []
                ],
                "clip_samples": [
                    {"ms": sample.frame_timestamp_ms, "vector": list(sample.vector)}
                    for sample in work.clip_samples or ()
                ],
            }
            if work.kind == scene_work.REDETECT:
                payload["detected_ms"] = list(work.detected_ms or ())
            if work.kind == scene_work.DEEPEN:
                payload["deeper"] = work.deeper
            payload["request"] = work.request
            if work.digest is not None:
                payload["video_sha256"] = work.digest  # the parent's commit hashes the video no second time
            recorded = self._store.record_result(
                job,
                kind="scene_frames",
                sidecar_before_hash=content_hash(content),
                binary_identity=_result_binary_identity(expected_binary),
                payload=payload,
            )
        except Exception:  # noqa: BLE001 — persistence is strictly additive
            log.exception("scene frame hand-off failed for %s", job.binary_path.name)
            return False
        if not recorded:
            log.warning("scene frames for %s were not handed to the parent", job.binary_path.name)
        return recorded

    def _commit_prepared_scene_frames(
        self,
        job: _Job,
        prepared: scene_frames.PreparedSceneFrames,
        expected_binary: tuple[tuple[int, int, int, int, int], str | None] | None,
    ) -> object:
        """Publish prepared frames under one hold, fan them out, and queue each for OCR; closes ``prepared``.

        The committed `[(jpg, sidecar)]`, empty when a moved page claims every name; `_BUSY` when the
        vault boundary stayed busy, so the caller may try again; None when the batch failed or the
        media changed.
        """
        publication_intents: list[object] = []

        def commit():
            if not self._scene_frames_hold(job, expected_binary):
                return None
            # Dropped here as well as in the commit, so no receipt names a frame that a moved page reserves.
            prepared.drop_reserved()
            if not prepared.written:
                return []
            # A full-index receipt per frame sidecar is durable before the files exist, so a crash
            # between the commit and the fan-out leaves the replay that finishes it.
            receipts = deferred_index.add_full_receipts(
                self._vault_root,
                [
                    sidecar.relative_to(self._vault_root).as_posix()
                    for _jpg, sidecar in prepared.written
                ],
            )
            try:
                frames, handoff = scene_frames.commit_scene_frames(
                    prepared, deferred=True, publication_intents_out=publication_intents
                )
            except Exception:  # noqa: BLE001 — persistence is strictly additive
                # The receipts stay: a refusal after the frames were published leaves them to the replay.
                log.exception("scene frame persistence failed for %s", job.binary_path.name)
                return None
            if handoff is None or not frames:
                deferred_index.clear_full_receipts(self._vault_root, receipts)
                return [] if not prepared.written else None
            return frames, handoff, receipts, self._publish_epoch_in_hold(handoff)

        try:
            committed = self._holding_boundary("background_media_scene_frame_commit", commit)
        finally:
            prepared.close()
        if committed is _BUSY:
            log.info(
                "scene frames for %s wait: the vault boundary stayed busy", job.binary_path.name
            )
            return _BUSY
        if committed is None or isinstance(committed, list):
            return committed
        written, handoff, receipts, epoch_published = committed
        # The frames are committed. Their index fan-out runs with no boundary held.
        self._complete_deferred_graph_completion(
            handoff,
            receipts,
            publication_intents=publication_intents,
            epoch_published=epoch_published,
        )
        for jpg, sidecar in written:
            self.enqueue(
                binary_path=jpg,
                sidecar_path=sidecar,
                media_type="image",
                do_ocr=True,
                do_clip=False,
            )
        # The caller queues the page's re-embed once, after its last batch (`_commit_scene_work`).
        if written:
            log.info(
                "scene frames: wrote %d frame(s) for %s", len(written), job.binary_path.name
            )
        return list(written)

    def _layout_unreadable(self) -> bool:
        """Whether a child would refuse this vault's layout, which it binds before it claims a job.

        Without this read the supervisor started a child every two seconds for as long as jobs waited, each one an
        interpreter start and a traceback. `layout.managed_of` keeps no failure, so a fixed record reads at once.
        """
        from . import layout

        try:
            layout.managed_of(self._vault_root)
        except Exception as failure:  # noqa: BLE001 - the child's bind fails on the store's open-ended read errors too
            code = str(getattr(failure, "code", None) or type(failure).__name__)
            if code != self._layout_failure:
                log.warning(
                    "media worker: media jobs wait until the vault's layout can be read; rechecking every %.0fs: %s %s",
                    _LAYOUT_RECHECK_SECONDS,
                    failure,
                    getattr(failure, "remediation", None) or "",
                )
            self._layout_failure = code
            return True
        if self._layout_failure is not None:
            log.info("media worker: the vault's layout reads again; media jobs resume")
            self._layout_failure = None
        return False

    def _launch_child(self) -> subprocess.Popen:
        args = [
            sys.executable,
            "-m",
            "evermatter.media_worker_child",
            "--vault",
            str(self._vault_root),
            "--parent-pid",
            str(os.getpid()),
            "--idle-seconds",
            str(self._idle_seconds),
        ]
        if self._leased_anon_bytes is not None:
            args += ["--leased-anon-bytes", str(self._leased_anon_bytes)]
        log.info("media worker: starting disposable child")
        from . import cell_lease

        env = self._guard_gpu(asr_runtime.cuda_runtime_child_env(cell_lease.child_environment(os.environ)))
        if media_brakes.enabled():
            # OpenBLAS reserves data segment for one thread per host CPU when numpy
            # loads (about 40 MiB each), so the child's VmData limit would follow the
            # node instead of the engine. The serialized child needs one thread.
            env.setdefault("OPENBLAS_NUM_THREADS", "1")
        return subprocess.Popen(  # noqa: S603 - fixed interpreter/module command
            args,
            env=env,
            # Under the memory brakes, a pressure stop kills the child's whole group,
            # so a Tesseract run it started cannot outlive it and keep the memory.
            start_new_session=media_brakes.enabled(),
        )

    def _guard_gpu(self, env: dict[str, str]) -> dict[str, str]:
        """Give the child its GPU devices only if a throwaway process initialized CUDA without a fault.

        One verdict per worker lifetime: a repaired driver needs a service restart anyway, and a probe
        costs seconds of CUDA initialization. A failed verdict leaves the child with no device and the
        reason, so an explicit CUDA request blocks with it and an automatic one runs on the CPU.
        A host with no CUDA device to initialize gets the verdict "not tested", never "passed".
        """
        if self._gpu_preflight is None:
            verdict = cuda_containment.check_gpu(env, driver_present=resource_status.find_nvidia_smi() is not None)
            if not verdict.ok:
                log.error("media worker: GPU preflight failed (%s); media runs without the GPU", verdict.reason)
            self._gpu_preflight = verdict
            self._record_status(
                MediaJobStore.record_gpu_preflight,
                verdict.result,
                verdict.reason,
                serving_worker_cuda_hidden=cuda_containment.hidden_from_worker(),
            )
        if self._gpu_preflight.ok:
            return env
        failure = f"GPU preflight {self._gpu_preflight.reason}; media processing runs without the GPU until the service restarts"
        return cuda_containment.deny_gpu_to_child(env, failure)

    def _record_status(self, record: Callable[..., Any], *args: object, **kwargs: object) -> Any:
        """Write a status fact; a status record must never keep the supervisor or a child from running."""
        if self._store is None:
            return None
        try:
            return record(self._store, *args, **kwargs)
        except Exception:  # noqa: BLE001 - see above
            log.warning("media worker: could not record a status fact", exc_info=True)
            return None

    def _supervise(self) -> None:
        with _supervising(self._vault_root):
            self._supervise_loop()

    def _supervise_loop(self) -> None:
        assert self._store is not None
        relaunch_after = 0.0
        eviction_at = _clock() + EVICTION_INTERVAL_SECONDS
        eviction: threading.Thread | None = None
        #: The last child exited because the GPU is busy, and the supervisor waits to ask again.
        gpu_hold = False
        #: The store signature this wait last looked at for work that needs no GPU.
        hold_signature: tuple[object, ...] | None = None
        #: Children in a row that died by a signal nobody here sent.
        crashes = 0
        # The store signature this supervisor last saw answer "no work", and
        # when to stop trusting it.  `None` means "ask the store".
        idle_signature: tuple[object, ...] | None = None
        forced_recheck_at = 0.0
        recheck_interval = _SUPERVISE_FORCED_RECHECK_SECONDS
        #: When a pass first found the job ledger held, while it stays held; `None` while it is free.
        ledger_held_since: float | None = None
        brakes = media_brakes.enabled()
        #: A GPU wait is recorded that no idle pass has re-checked yet; a restart can keep one for waiting jobs.
        gpu_wait_recorded = bool(
            self._record_status(
                MediaJobStore.reset_runtime_status, serving_worker_cuda_hidden=cuda_containment.hidden_from_worker()
            )
        )
        try:
            waits, self._engine_waits = self._engine_waits, []
            if waits:
                try:
                    self._converge_engines(waits)
                except Exception:  # noqa: BLE001 - convergence retries at the next start
                    log.warning("media worker: engine convergence deferred", exc_info=True)
            while not self._stop_event.is_set():
                requeuing = False
                try:
                    if _clock() >= eviction_at or _eviction_pending(self._vault_root):
                        # A pass may wait on the store, so it runs beside this watchdog, one pass at a time.
                        if eviction is None or not eviction.is_alive():
                            eviction = threading.Thread(target=_evict, args=(self._vault_root,),
                                                        name="exomem-media-eviction", daemon=True)
                            eviction.start()
                        eviction_at = _clock() + EVICTION_INTERVAL_SECONDS
                    child = self._child
                    running = child is not None and child.poll() is None
                    if brakes and (running or self._pressure_high):
                        cell = media_brakes.read_cell()
                        config = media_brakes.settings(cell=cell)
                        self._note_pressure(media_brakes.pressure_exceeded(cell, config))
                    if brakes and running:
                        assert child is not None
                        if self._pressure_high:
                            self._stop_child(child, media_brakes.PRESSURE)
                        elif _clock() - self._child_started_at >= config.job_timeout_seconds:
                            # A hang or a file too long for the timeout must not hold the
                            # queue: after the stop limit it is over budget.
                            self._stop_child(child, media_brakes.TIMEOUT)
                    if brakes and _clock() >= self._memory_recovery_at:
                        pressure = True
                        try:
                            recovered, pressure = self._recover_memory_verdicts()
                            if recovered:
                                idle_signature = None
                        except Exception:  # noqa: BLE001 - recovery retries on the next tick
                            log.warning("media worker: memory recovery deferred", exc_info=True)
                        self._pressure_high = pressure
                        self._memory_recovery_interval = (
                            min(self._memory_recovery_interval * 2, _MEMORY_RECOVERY_MAX_SECONDS)
                            if pressure
                            else _MEMORY_RECOVERY_SECONDS
                        )
                        self._memory_recovery_at = _clock() + self._memory_recovery_interval
                    # Retry polling without replaying child-exit bookkeeping.
                    try:
                        if child is not None:
                            signature = _job_store_signature(self._store)
                            settled = (
                                idle_signature is not None
                                and signature is not None
                                and signature == idle_signature
                                and _clock() < forced_recheck_at
                            )
                            if not settled:
                                if self._store.has_parent_work():
                                    # A retained result may make no write; retry next pass.
                                    idle_signature = None
                                    self._drain_parent_results(gated=True)
                                else:
                                    # Capture after close; the check can change the WAL.
                                    idle_signature = _job_store_signature(self._store)
                                    # Sidecar-only edits and folded writes need a fixed backstop.
                                    forced_recheck_at = _clock() + _SUPERVISE_FORCED_RECHECK_SECONDS
                    except OpError as exc:
                        if exc.code not in _TRANSIENT_OPERATION_CODES:
                            raise
                        idle_signature = None
                        log.info("media worker: parent poll deferred after %s", exc.code)
                    if child is not None and child.poll() is not None:
                        returncode = child.returncode
                        child_pid = child.pid
                        self._release_slot()  # idempotent, so a held ledger below does not hold the node slot
                        # The ledger next: when it is held, the child stays in place and the next pass
                        # replays this exit whole. Each of these writes holds when it runs twice. A stop
                        # is recorded first, so the recovery below does not return its job uncounted.
                        self._record_stop()
                        aborted = brakes and self._record_allocation_abort(child_pid, returncode)
                        owns_runtime = self._store.worker_pid() == child_pid
                        if owns_runtime and not aborted:
                            # A child that still owns the runtime died without its own cleanup.
                            self._record_crash_stops(returncode)
                        recovered = self._store.recover_interrupted() if owns_runtime else 0
                        if owns_runtime:
                            self._store.clear_worker(child_pid)
                        self._child = None
                        # The exit is handled whole and cannot replay; a later child that reuses the pid is another exit.
                        self._allocation_abort_of = None
                        idle_signature = None
                        gpu_hold = False
                        crashed = returncode is not None and returncode < 0 and not self._child_stopped and not aborted
                        crashes_before, crashes = crashes, crashes + 1 if crashed else 0
                        if crashed:
                            # After the recovery, so the record names the job that the next child claims.
                            self._record_status(
                                MediaJobStore.record_child_crash, crashes, cuda_containment.signal_name(-returncode)
                            )
                        elif crashes_before:
                            self._record_status(MediaJobStore.clear_child_crashes)
                        if returncode == _MEMORY_RECYCLE_EXIT_CODE or aborted:
                            delay = 0.5
                        elif returncode == _MEMORY_WAIT_EXIT_CODE:
                            delay = _MEMORY_WAIT_SECONDS
                            log.info("media child found no memory room; retrying after %.1fs", delay)
                        elif returncode == _SLOT_TOO_SMALL_EXIT_CODE:
                            delay = 0.5  # the slot is already released; the next ask is sized again
                            log.info("media child found its node slot too small; asking again")
                        elif returncode == _AUTHORITY_UNAVAILABLE_EXIT_CODE:
                            delay = self._authority_backoff
                            self._authority_backoff = min(delay * 2, _AUTHORITY_BACKOFF_MAX_SECONDS)
                            log.info(
                                "media child found no writer authority; retrying after %.1fs",
                                delay,
                            )
                        elif returncode == _GPU_BUSY_EXIT_CODE:
                            delay = _GPU_BUSY_RECHECK_SECONDS
                            gpu_hold = gpu_wait_recorded = True
                            hold_signature = _job_store_signature(self._store)  # the child ran everything it could
                            log.info("media child found the GPU busy; retrying after %.1fs", delay)
                        elif returncode in {_TRANSIENT_EXIT_CODE, _LOCK_UNAVAILABLE_EXIT_CODE}:
                            delay = (
                                _LOCK_UNAVAILABLE_RECHECK_SECONDS
                                if returncode == _LOCK_UNAVAILABLE_EXIT_CODE
                                else _TRANSIENT_RECHECK_SECONDS
                            )
                            log.info(
                                "media child deferred work; retrying after %.1fs",
                                delay,
                            )
                        elif crashed:
                            delay = backoff.capped_doubling(2.0, _CHILD_CRASH_BACKOFF_MAX_SECONDS, crashes - 1)
                            log.error(
                                "media child died with signal %d (%d in a row); recovered %d job(s); retrying after %.0fs",
                                -returncode,
                                crashes,
                                recovered,
                                delay,
                            )
                        elif returncode:
                            delay = 2.0
                            log.warning(
                                "media child exited %s; recovered %d job(s)",
                                returncode,
                                recovered,
                            )
                        else:
                            delay = 0.5
                            if brakes:
                                self._reset_memory_recovery()  # the child's job completed
                        if returncode != _AUTHORITY_UNAVAILABLE_EXIT_CODE:
                            self._authority_backoff = _FOLLOWER_RECHECK_SECONDS
                        relaunch_after = max(_clock() + delay, self._memory_hold_until)
                        recheck_interval = _SUPERVISE_FORCED_RECHECK_SECONDS
                    try:
                        if gpu_hold:
                            # Every path that queues work writes the store, so a changed signature is the cue to look.
                            # Work that needs no GPU ends the wait early: the child that takes it asks the GPU once
                            # more on the way, so one probe is the whole cost.
                            signature = _job_store_signature(self._store)
                            if signature is None or signature != hold_signature:
                                if self._store.next_pending(skip_media_types=media_engines.SPEECH_KINDS) is not None:
                                    relaunch_after = min(relaunch_after, max(_clock(), self._memory_hold_until))
                                    gpu_hold = False
                                else:
                                    hold_signature = _job_store_signature(self._store)  # after the read: it can write the WAL
                        if self._child is None and _clock() >= relaunch_after:
                            now = _clock()
                            signature = _job_store_signature(self._store)
                            if (
                                idle_signature is not None
                                and signature is not None
                                and signature != idle_signature
                            ):
                                # Someone wrote the store since the last idle answer.
                                recheck_interval = _SUPERVISE_FORCED_RECHECK_SECONDS
                            settled = (
                                idle_signature is not None
                                and signature is not None
                                and signature == idle_signature
                                and now < forced_recheck_at
                            )
                            parent_work = not settled and self._store.has_parent_work()
                            # A drain that left results waiting for a quiet gap in foreground writes
                            # falls through, so the next job starts and the supervisor keeps polling.
                            if parent_work and self._drain_parent_results(gated=True):
                                recheck_interval = _SUPERVISE_FORCED_RECHECK_SECONDS
                            elif not settled and self._store.needs_worker():
                                idle_signature = None
                                recheck_interval = _SUPERVISE_FORCED_RECHECK_SECONDS
                                refusal = _probe_writer_authority()
                                if brakes and not self._room_for_next_job():
                                    # No child starts into pressure or without room for its
                                    # job: it would only be stopped or exit unrun.
                                    relaunch_after = _clock() + _MEMORY_WAIT_SECONDS
                                elif refusal is not None:
                                    relaunch_after = _clock() + _authority_recheck_seconds(
                                        refusal
                                    )
                                elif self._layout_unreadable():
                                    relaunch_after = _clock() + _LAYOUT_RECHECK_SECONDS
                                elif brakes and self._slot is not None and not self._ask_slot():
                                    # No node slot yet, or no answer: wait as a memory-blocked job waits.
                                    relaunch_after = _clock() + _MEMORY_WAIT_SECONDS
                                else:
                                    try:
                                        self._child_stopped = False
                                        self._child = self._launch_child()
                                        self._child_started_at = _clock()
                                    except OSError:
                                        self._release_slot()
                                        log.exception("media worker: could not start child")
                                        relaunch_after = _clock() + 5.0
                            elif not settled and not parent_work:
                                # Nothing to do.  Record the signature AFTER the check,
                                # not the one read before it: `needs_worker()` opens the
                                # store, and that open writes to the WAL, so a
                                # before-signature would never match again and the skip
                                # would never engage.
                                if gpu_wait_recorded:
                                    # No work is pending, so no speech job waits for a GPU: end the record of that wait.
                                    self._record_status(MediaJobStore.clear_gpu_wait)
                                    gpu_wait_recorded = False
                                idle_signature = _job_store_signature(self._store)
                                forced_recheck_at = _clock() + recheck_interval
                                recheck_interval = min(
                                    recheck_interval * 2, _SUPERVISE_FORCED_RECHECK_MAX_SECONDS
                                )
                    except OpError as exc:
                        if exc.code not in _TRANSIENT_OPERATION_CODES:
                            raise
                        idle_signature = None
                        relaunch_after = max(relaunch_after, _clock() + _authority_recheck_seconds(exc.code))
                        log.info("media worker: dispatch deferred after %s", exc.code)
                    # One handed-over row per pass, after the child watch above. The next pass starts at once
                    # while rows remain, and a stop ends the sweep after the row in hand.
                    requeuing = not self._stop_event.is_set() and self._requeue_next_runtime_block(self._store)
                except Exception as exc:  # noqa: BLE001 - retry only the ledger availability failures below
                    # A child can hand back its claim while the ledger still refuses writes. The next
                    # pass reopens it and retains the existing claim and PID recovery order.
                    readonly = (
                        isinstance(exc, sqlite3.OperationalError)
                        and getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_READONLY
                    )
                    if not readonly and not _ledger_busy(exc):
                        raise
                    # Wait a poll before asking again. Without a completed pass there is no idle answer to cache.
                    idle_signature = None
                    # The first held pass warns, the passes after it log at debug, and the first free pass
                    # warns again, so a long hold writes two warnings.
                    first = ledger_held_since is None
                    if first:
                        ledger_held_since = _clock()
                    log.log(
                        logging.WARNING if first else logging.DEBUG,
                        "media worker: the job ledger is %s; supervisor pass retried after %.1fs "
                        "(child running: %s, handed-over rows waiting: %d)",
                        "read-only" if readonly else "held",
                        _SUPERVISE_POLL_SECONDS,
                        self._child is not None and self._child.poll() is None,
                        len(self._runtime_requeues),
                        exc_info=first,
                    )
                else:
                    if ledger_held_since is not None:
                        log.warning(
                            "media worker: the job ledger is free again; supervisor passes resumed after %.1fs",
                            _clock() - ledger_held_since,
                        )
                        ledger_held_since = None
                if self._wake.wait(0 if requeuing else _SUPERVISE_POLL_SECONDS):
                    # Cleared only once it has fired, so a wake that lands
                    # after a timed-out wait is still seen on the next one. A
                    # second enqueue between the wait and the clear wrote the
                    # store before it set the wake, so the next pass sees it.
                    self._wake.clear()
                    # An in-process enqueue: ask the store on the next pass
                    # even if the signature missed its write, rather than
                    # leave it to a backed-off re-check.
                    idle_signature = None
                    recheck_interval = _SUPERVISE_FORCED_RECHECK_SECONDS
        finally:
            child = self._child
            if child is not None and child.poll() is None:
                if brakes and self._slot is not None:
                    # The node slot goes back to another cell next, and the child's tools share
                    # its session and keep their memory until killed. Kill the group while its
                    # leader is still unreaped, so the group ID cannot belong to another process.
                    with contextlib.suppress(OSError):
                        os.killpg(child.pid, signal.SIGKILL)
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        child.wait(timeout=5)
                    if child.returncode is not None:
                        _reap_group(child.pid)
                else:
                    with contextlib.suppress(OSError):
                        child.terminate()
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        child.wait(timeout=5)
            if child is not None and child.poll() is None:
                self._child_exit_proven = False
            self._child = None
            self._release_slot()

    def _ask_slot(self) -> bool:
        """Whether the node lease holds a slot for the job the next child will claim.

        The job is the one `claim_next` takes (`next_pending` is its read-only twin). The
        child recovers interrupted jobs first, so it may claim a heavier one than this
        sees; it then refuses it (`_SLOT_TOO_SMALL_EXIT_CODE`) and this asks again.
        """
        assert self._store is not None and self._slot is not None
        config = media_brakes.settings(cell=media_brakes.read_cell())
        job = self._store.next_pending()
        budget = config.default_budget if job is None else _budget_for(job, config)
        # The names only reach the service log; the bytes and the timeout are what it grants.
        engines = "-".join(
            name or media_brakes.DEFAULT_BUDGET_KEY for name in ([] if job is None else _engines_loaded(job))
        )
        if self._slot.acquire(
            engines or media_brakes.DEFAULT_BUDGET_KEY, budget.anon_bytes, config.job_timeout_seconds
        ):
            self._leased_anon_bytes = budget.anon_bytes
            return True
        return False

    def _release_slot(self) -> None:
        self._leased_anon_bytes = None
        if self._slot is not None:
            self._slot.release()

    def _drain_parent_results(self, *, gated: bool = False) -> bool:
        """Publish bounded child results while the disposable child remains alive.

        A gated drain (the supervisor's) publishes only when `_publication_due` allows. It returns
        False when it left finished results waiting for a quiet gap, so the supervisor keeps
        starting children meanwhile.
        """
        assert self._store is not None
        for blocked in self._store.blocked_compute_presentations_needing_convergence(
            limit=32
        ):
            if blocked.state == BLOCKED and media_jobs.is_compute_runtime_error(
                blocked.last_error
            ):
                try:
                    self.converge_compute_runtime_blocked(blocked)
                except Exception:  # noqa: BLE001 - retained for the next parent pass
                    log.warning("media parent blocked presentation deferred", exc_info=True)
        if gated and not self._publication_due():
            return False
        self._start_handoff()
        # Set-aside results can fill the front of the queue; the window leaves room for a whole batch behind them.
        results = self._store.pending_results(
            limit=media_publication.BATCH_RESULT_LIMIT + len(self._set_aside), handoff=False
        )
        if results:
            self._publish_parent_results(results)
            # A published failure leaves a row that no worker claims; a result still pending makes this a no-op.
            for job in {result.job.binary_path: result.job for result in results}.values():
                self._queue_waiting_redetection(job)
        self._floor_opens_at = None  # the queue changed; the next gated drain reads it again
        return True

    def _start_handoff(self) -> None:
        """Start the thread that completes the results only this process can commit (`media_jobs.HANDOFF_KINDS`).

        One thread runs at a time and works through the results that waited when it started. An offload
        copies a whole original, so it runs beside the supervisor, which keeps watching the child.
        """
        assert self._store is not None
        thread = self._handoff_thread
        if thread is not None and thread.is_alive():
            return
        keys = self._store.pending_result_keys(limit=_HANDOFF_PASS_LIMIT, handoff=True)
        if not keys:
            return
        self._handoff_thread = threading.Thread(
            target=self._complete_handoffs, args=(keys,), name="exomem-media-handoff", daemon=True
        )
        self._handoff_thread.start()

    def _complete_handoffs(self, keys: list[tuple[int, int]]) -> None:
        """Complete the results that these keys name, loading one payload at a time."""
        assert self._store is not None
        try:
            for key in keys:
                if self._stop_event.is_set():
                    return
                try:
                    for result in self._store.pending_results(limit=1, keys=[key], handoff=True):
                        self._complete_handoff(result)
                        self._queue_waiting_redetection(result.job)
                except Exception:  # noqa: BLE001 - the result stays recorded; the next pass completes it
                    log.warning("media handoff deferred for job %s", key[0], exc_info=True)
        finally:
            self._offload_batch.end()
            self._wake.set()  # the stages that the hand-off left queued are claimable now

    def _complete_handoff(self, result: media_jobs.MediaJobResult) -> None:
        assert self._store is not None
        if result.job.claim_revision != result.claim_revision:
            self._store.discard_result(result)  # a newer claim owns the job; this packet is superseded
        elif result.kind == "offload":
            self._complete_offload_handoff(result)
        elif result.kind == "links":
            self._complete_links_handoff(result)
        else:
            self._complete_scene_frames_handoff(result)

    def _complete_links_handoff(self, result: media_jobs.MediaJobResult) -> None:
        """Add the links that the child's comparison found, then end the stage. A busy boundary leaves the result for the next pass."""
        assert self._store is not None
        if self._commit_links(result.payload) is None:
            return
        if not self._store.finalize_result(result, requeue_remaining=True):
            self._store.discard_result(result)  # the claim moved on; a result that nothing settles would repeat

    def _complete_offload_handoff(self, result: media_jobs.MediaJobResult) -> None:
        """Offload the original that the child left to this process, then settle the claim as the child would."""
        from . import media_store

        assert self._store is not None
        job = result.job
        try:
            media_store.offload(self._vault_root, job.binary_path, batch=self._offload_batch, job=job)
        except Exception as error:  # noqa: BLE001 - an offload's failure is settled by `_offload_disposition`
            if _offload_disposition(error) == _OFFLOAD_WAIT:
                settled = self._store.return_result_for_retry(result, _offload_wait_reason(error))
            else:
                log.warning("media offload of %s failed", job.binary_path.name, exc_info=True)
                settled = self._store.terminalize_result(
                    result, state=media_jobs.FAILED, error=f"{type(error).__name__}: {error}"
                )
        else:
            self._store.complete_offload(job)
            settled = self._store.finalize_result(result, requeue_remaining=True)
        if not settled:
            self._store.discard_result(result)  # the claim moved on; a result that nothing settles would repeat

    def _complete_scene_frames_handoff(self, result: media_jobs.MediaJobResult) -> None:
        """Commit the scene work that the child encoded, then settle the CLIP stage as the child would.

        Scene frames are additive: the video's CLIP vectors are already stored, so a frame set that is
        stale or cannot be committed is dropped and the stage still ends. A busy boundary leaves the
        result for the next pass, which commits what is still missing.
        """
        from . import scene_work

        assert self._store is not None
        job = result.job
        current = self._identity(job)
        if current is not None and _result_binary_identity(current) == result.binary_identity:
            try:
                rel = self._rel(job.binary_path)
                payload = result.payload
                detected = payload.get("detected_ms")
                deeper = payload.get("deeper")
                samples = tuple(
                    projected_retrieval.ProjectionClipSample(sample["ms"], tuple(sample["vector"]))
                    for sample in payload["clip_samples"]
                )
                kind = (
                    scene_work.DEEPEN if deeper is not None
                    else scene_work.REDETECT if detected is not None else scene_work.DETECT
                )
                work = scene_work.SceneWork(
                    kind,
                    scene_frames.picture_sample_capacity(self._vault_root) is not None,
                    candidates=[
                        (
                            embeddings.Scene(frame["rep_ts"], frame["rep_ts"], frame["rep_ts"], 0.0),
                            None if frame["jpeg"] is None else base64.b64decode(frame["jpeg"]),
                            frame["place"],
                        )
                        for frame in payload["frames"]
                    ],
                    clip_samples=samples or None,
                    detected_ms=None if detected is None else tuple(detected),
                    request=payload["request"],
                    digest=payload.get("video_sha256"),
                    deeper=deeper,
                )
                status = self._commit_scene_work(job, rel, work, current)
                if status is _BUSY:
                    return  # the recorded result waits for the next pass
                if deeper is not None and status is None:
                    # A pass that a busy boundary split over several drains counts every frame it holds now.
                    held = scene_frames.frame_set(self._vault_root, job.binary_path).times()
                    planned = {scene_frames.frame_timestamp_ms(scene.rep_ts) for scene, _jpeg, _place in work.candidates}
                    work.committed = len(planned & held)
                    self._finish_deeper_pass(rel, work)
            except Exception:  # noqa: BLE001 - persistence is strictly additive
                log.exception("scene frame persistence failed for %s", job.binary_path.name)
        else:
            log.warning("scene-frame result stale for %s; changed media was not persisted", job.binary_path.name)
        if not self._store.finalize_result(result, requeue_remaining=True):
            self._store.discard_result(result)  # the claim moved on; a result that nothing settles would repeat

    def _publication_due(self) -> bool:
        """Whether a batch may take the boundary now: foreground writes are quiet, or a result has waited its floor.

        The spacing and the quiet gap read no store. The queue is read only while foreground writes
        are busy, and then once per floor, because the floor's opening time follows from one read.
        """
        assert self._store is not None
        now = _clock()
        since_last = None if self._last_batch_at is None else now - self._last_batch_at
        if since_last is not None and since_last < media_publication.MIN_BATCH_SPACING_SECONDS:
            return False
        if foreground_activity.idle_seconds(self._vault_root) >= media_publication.QUIET_GAP_SECONDS:
            return True
        if self._floor_opens_at is None:
            try:
                count, oldest = self._store.pending_result_facts()
            except sqlite3.Error:
                # The gate only defers publication to be polite to foreground writes. A queue it cannot
                # read must not hold results back; the drain reads the same store and handles the error.
                return True
            if not count:
                return True  # no result waits, or the count is unknown; the drain reads the queue itself
            self._floor_opens_at = now + media_publication.floor_wait_seconds(
                oldest_age_seconds=0.0 if oldest is None else max(0.0, time.time() - oldest),
                since_last_batch_seconds=since_last,
            )
        return now >= self._floor_opens_at

    def _plan_parent_results(self, results: list[media_jobs.MediaJobResult]) -> list[media_jobs.MediaJobResult]:
        """Settle the results that need no sidecar commit; return those that still need one."""
        planned: list[media_jobs.MediaJobResult] = []
        for result in results:
            try:
                if (publishing := self._plan_parent_result(result)) is not None:
                    planned.append(publishing)
            except Exception:  # noqa: BLE001 - durable result custody is retried
                log.warning("media parent publication deferred for job %s", result.job_id, exc_info=True)
        return planned

    def _publish_parent_results(self, results: list[media_jobs.MediaJobResult]) -> None:
        """Publish drained results as one batch: one hold, one commit, one generation advance, one fan-out.

        A batch lands whole or rolls back, and a batch that rolls back leaves its results pending.
        The next passes bisect exactly those results, one half a pass, until a result that cannot
        publish stands alone; it is set aside, which only keeps it out of the batches of the others.
        Isolating it costs one failed hold a pass, never a burst of holds. A set-aside result retries
        alone in the first pass that has no other batch to publish, and otherwise at the first pass
        after it has waited the progress floor. One set-aside result retries per pass, longest first.
        """
        suspects = (
            self._plan_parent_results(self._store.pending_results(limit=len(self._suspects), keys=self._suspects))
            if self._suspects
            else []
        )
        if suspects:
            rank = {key: place for place, key in enumerate(self._suspects)}
            suspects.sort(key=lambda result: rank[_result_key(result)])
            batch = suspects[: max(1, len(suspects) // 2)]
        else:
            self._suspects = []
            batch = [r for r in self._plan_parent_results(results) if _result_key(r) not in self._set_aside]
            batch = batch[: media_publication.BATCH_RESULT_LIMIT]  # the read window also holds room for set-aside results
        if batch:
            self._publish_or_isolate(batch)
        self._retry_set_aside(nothing_else_ran=not batch)

    def _retry_set_aside(self, *, nothing_else_ran: bool) -> None:
        """Retry one set-aside result alone, the one that waited longest; forget the ended ones.

        It retries in a pass that had no other batch, and in any pass once it has waited the progress
        floor, so a busy queue cannot hold it back forever.
        """
        now = _clock()
        waited = sorted(self._set_aside.items(), key=lambda item: item[1])  # oldest attempt first
        due = [
            key for key, since in waited[: media_publication.BATCH_RESULT_LIMIT]
            if nothing_else_ran or now - since >= media_publication.MAX_DEFER_SECONDS
        ]
        if not due:
            return
        waiting = self._store.pending_results(limit=len(due), keys=due)
        for key in set(due) - {_result_key(result) for result in waiting}:
            del self._set_aside[key]  # its result ended: published, failed or superseded
        planned = self._plan_parent_results(waiting)
        if planned:
            planned.sort(key=lambda result: self._set_aside[_result_key(result)])
            self._publish_or_isolate(planned[:1])

    def _publish_or_isolate(self, batch: list[media_jobs.MediaJobResult]) -> None:
        """Publish `batch`; when it fails, bisect its results, or set a lone result aside."""
        keys = [_result_key(result) for result in batch]
        try:
            finished = self._publish_batch(batch)
        except Exception as error:  # noqa: BLE001 - durable result custody is retried
            if not _ledger_busy(error):
                self._suspects = keys if len(batch) > 1 else [key for key in self._suspects if key != keys[0]]
                if len(batch) == 1:
                    self._set_aside[keys[0]] = _clock()
                log.warning(
                    "media parent batch of %d rolled back; %s",
                    len(batch), "bisecting its results" if len(batch) > 1 else "the result is set aside", exc_info=True,
                )
                return
            finished = None
        if finished is None:
            # The boundary was busy and nothing ran: the same batch is due again, whole.
            log.info("media parent publication waits: the boundary is busy (%d results)", len(batch))
            return
        # Every attempted result either ended or stayed pending without failing the batch, so none is suspect.
        self._suspects = [key for key in self._suspects if key not in keys]
        for result in finished:
            self._set_aside.pop(_result_key(result), None)

    def _plan_parent_result(self, result: media_jobs.MediaJobResult) -> media_jobs.MediaJobResult | None:
        """Settle a result that needs no sidecar commit, with no boundary held.

        Returns the result when it still needs one, and None when this ended it (superseded, stale,
        already committed, or republished for a changed binary). A stale result that becomes its job's
        failure returns as that failure, so this batch shows it on the page.
        """
        job = result.job
        if job.claim_revision != result.claim_revision:
            # A prior version could retry a terminal result. Never let an old
            # packet publish into its successor's claim, but do release it so
            # it cannot starve the new work indefinitely.
            self._store.discard_result(result)
            return
        current_binary = self._identity(job)
        try:
            current_content, _guard = read_guarded_text(self._vault_root, job.sidecar_path)
        except (OSError, UnicodeError, PathGuardError):
            return self._settle_stale_result(result, media_jobs.STALE_SIDECAR_UNREADABLE)
        current_sidecar = content_hash(current_content)
        binary_changed = (
            current_binary is None
            or _result_binary_identity(current_binary) != result.binary_identity
        )
        replaces = _result_replaces(result)

        def basis_holds(content: str) -> bool:
            return _result_basis_holds_for(result, content)

        prepared_target = (
            result.target_hash is not None
            and result.target_size is not None
            and result.receipt_revision is not None
            and _sidecar_target_matches(current_content, result.target_hash, result.target_evidence_version)
        )
        if prepared_target:
            receipt = deferred_index.DeferredReceipt(
                job.sidecar_path.relative_to(self._vault_root).as_posix(),
                result.receipt_revision,
            )
            if store_mode.store_mode_active(self._vault_root):
                # A store commit carried the page's graph rows with it, so the prepared sidecar
                # (a crash between the commit and its finalize) has no fan-out left to run.
                deferred_index.clear_full_receipts(self._vault_root, [receipt])
                self._finish_prepared_target(result, expected_sidecar=current_sidecar)
                return
            coordinator = get_manager()._mutation_coordinator_for(self._vault_root)
            index_reports: list[object] = []
            registered_checkpoint: graph_sync.GraphSyncCheckpoint | None = None
            with epistemic_graph.parent_receipted_graph_handoff(
                self._vault_root,
                state_root=coordinator.state_root,
                receipts=(receipt,),
            ):
                if not index_sync.recover_full_receipt_graph_epoch(
                    self._vault_root, build=False
                ):
                    return
                registered_checkpoint = graph_sync.read_checkpoint(self._vault_root)
                try:
                    completed = post_commit_batch_fanout(
                        self._vault_root, [job.sidecar_path], index_reports, None
                    )
                finally:
                    if (
                        registered_checkpoint is not None
                        and graph_sync.read_checkpoint(self._vault_root)
                        == registered_checkpoint
                        and any(
                            isinstance(report, index_sync.IndexSyncReport)
                            and any(
                                component.component == "epistemic_graph"
                                and component.outcome == "registered"
                                for component in report.components
                            )
                            for report in index_reports
                        )
                    ):
                        graph_sync.start_registered_detached(
                            self._vault_root,
                            state_root=coordinator.state_root,
                            expected_checkpoint=registered_checkpoint,
                        )
            if completed is not True:
                return
            deferred_index.clear_full_receipts(
                self._vault_root, [receipt]
            )
            self._finish_prepared_target(result, expected_sidecar=current_sidecar)
            return
        if binary_changed and replaces is not None:
            # The request named a file that has since been replaced. The sidecar keeps its
            # text; reconciliation processes the new file in the ordinary way.
            self._store.finalize_result(result, requeue_remaining=True, ocr_complete=True)
            return
        from . import media_processing

        if binary_changed:
            # A result of bytes that the original no longer holds, or that cannot be read now, never ends the job
            # with its own outcome, whatever its kind: the page says pending, and a fresh claim reads the original as
            # it is. A transcript written since the result was computed stays as it is, and the changed original is
            # reconciliation's.
            if not basis_holds(current_content) and media_processing.has_completed_transcript(
                current_content, media_type=job.media_type
            ):
                self._store.finalize_result(result, requeue_remaining=True, ocr_complete=True)
            else:
                self._publish_pending_for_changed_binary(
                    result, expected_sidecar=current_sidecar, reason=_stale_original_reason(current_binary)
                )
            return
        if not basis_holds(current_content):
            if replaces is not None:
                # The extraction this result replaces is no longer the sidecar's own, so
                # publishing would overwrite text that was never compared. The sidecar keeps
                # what it holds, a completed transcript that a failure must not overwrite; the
                # job fails and a new request recomputes.
                self._store.terminalize_result(
                    result,
                    state=media_jobs.FAILED,
                    error="stale extraction: the transcript changed while the recording was "
                    "processed again",
                )
            elif media_processing.has_completed_transcript(
                current_content, media_type=job.media_type
            ):
                # The OCR stage is done; a queued CLIP or re-embed stage still runs.
                self._store.finalize_result(result, requeue_remaining=True, ocr_complete=True)
            else:
                return self._settle_stale_result(result, media_jobs.STALE_SIDECAR_CHANGED, page=current_content)
            return
        if not self._supply_holds(result, current_content):
            # The transcript changed, or its readers did, since the comparison: the job runs again and
            # compares again or transcribes (D4, D6), as often as a stale result may. A failed run again of a
            # completed page leaves its text as it is, so that failure stays on the job.
            return self._settle_stale_result(
                result, media_jobs.STALE_SUPPLY_CHANGED, page=None if replaces is not None else current_content
            )
        if result.kind == "pending" and media_jobs.stale_returns_spent(job):
            # The child saw the original change under it on every run it may have: the job ends failed, on the page.
            return self._settle_stale_result(result, media_jobs.STALE_ORIGINAL_CHANGED, page=current_content)
        return result

    def _settle_stale_result(
        self,
        result: media_jobs.MediaJobResult,
        reason: str,
        *,
        page: str | None = None,
    ) -> media_jobs.MediaJobResult | None:
        """End a result that cannot publish while its original stays as it was: its page changed or could not be read,
        the transcript that supplied its text changed, or the child saw the original change under it.

        The job runs again on the current page after the retry wait, each run spending an attempt, until it has used
        `media_jobs.STALE_RESULT_RETURNS`; then it fails. A failure result failed its job already. The failed job's
        result moves onto the current `page` and returns, so this batch shows the failure on the page. Without a
        `page`, one that cannot be read or whose completed text a run again keeps, the job fails in the ledger, and the
        start scan runs it again once its page waits for text (`media_jobs.rearm_stale_result`).
        """
        job = result.job
        if result.kind != "failure" and self._store.return_result_for_retry(
            result, reason, attempt_limit=media_jobs.STALE_RESULT_RETURNS
        ):
            log.info("media worker: returned %s to the queue: %s", job.binary_path, reason)
            return None
        if page is None:
            if self._store.terminalize_result(result, state=media_jobs.FAILED, error=reason):
                log.warning("media worker: %s failed: %s", job.binary_path, reason)
            return None
        if not self._store.restage_as_failure(
            result,
            error=reason,
            sidecar_before_hash=content_hash(page),
            sidecar_before_evidence_version=_basis_version_or_none(page),
        ):
            return None  # another claim owns the job now
        if result.kind != "failure":
            log.warning("media worker: %s failed: %s", job.binary_path, reason)
        restaged = self._store.pending_results(limit=1, keys=[_result_key(result)])
        return restaged[0] if restaged else None

    def _supply_holds(self, result: media_jobs.MediaJobResult, content: str) -> bool:
        supplied = result.payload.get("supplied") if result.kind == "extraction" else None
        return supplied is None or transcript_links.supply_holds(
            self._vault_root, self._rel(result.job.sidecar_path), parse_frontmatter(content)[0], supplied
        )

    def _stage_parent_result(
        self, result: media_jobs.MediaJobResult, taken: set[Path]
    ) -> _StagedResult | _TerminalResult | None:
        """Prepare one result's writes under the batch's hold; None leaves it pending for the next batch."""
        job = result.job
        replaces = _result_replaces(result)
        if not self._is_recall_admitted_media_sidecar(job.sidecar_path):
            return None
        before, guard = read_guarded_text(self._vault_root, job.sidecar_path)
        if _result_binary_identity(self._identity(job) or ((-1,) * 5, None)) != result.binary_identity:
            return None
        if not _result_basis_holds_for(result, before):
            return None
        if not self._supply_holds(result, before):
            return None  # the next plan returns the job (`_plan_parent_result`)
        writes: tuple[PlannedWrite, ...] = ()
        surplus: tuple[Path, ...] = ()
        try:
            if result.kind == "extraction":
                asr = result.payload.get("asr")
                writes, surplus = self._extraction_writes(
                    job,
                    before,
                    guard,
                    text=str(result.payload["text"]),
                    engine=str(result.payload["engine"]),
                    speakers=list(result.payload.get("speakers", [])),
                    speaker_verification=str(result.payload.get("speaker_verification", "unavailable")),
                    asr=AsrFacts.from_payload(asr) if asr is not None else None,
                    ocr=media_jobs.extraction_ocr(result.payload),
                    capture=media_jobs.extraction_capture(result.payload),
                    reprocessing=replaces is not None,
                    supplied=result.payload.get("supplied"),
                )
                target = writes[0].content
            elif result.payload.get("presented_state") == media_jobs.PENDING:
                target = preserve.render_sidecar_processing_pending(
                    before,
                    attempts=max(1, job.attempts),
                    next_action=str(result.payload["next_action"]),
                )
            else:
                target = preserve.render_sidecar_processing_failure(
                    before,
                    state=media_jobs.PENDING if result.kind == "pending" else job.state,
                    attempts=max(1, job.attempts),
                    error=str(result.payload["error"]),
                    retryable=bool(result.payload.get("retryable", True)),
                    next_action=str(result.payload["next_action"]),
                )
        except preserve.PreserveError as exc:
            if exc.code == "AMBIGUOUS_SIDECAR_BOUNDARY":
                return _TerminalResult(result, media_jobs.BLOCKED, f"{exc.code}: {exc.reason}")
            return _TerminalResult(result, media_jobs.FAILED, f"{type(exc).__name__}: {exc}")
        if not writes:
            writes = (
                PlannedWrite(job.sidecar_path, target, expected_hash=content_hash(before), guard=guard),
            )
        if any(write.path in taken for write in writes):
            return None  # two results meet on one page; the next batch takes this one
        rel = job.sidecar_path.relative_to(self._vault_root).as_posix()
        receipts = deferred_index.add_full_receipts(
            self._vault_root,
            [write.path.relative_to(self._vault_root).as_posix() for write in writes],
        )
        receipt = next(item for item in receipts if item.rel_path == rel)
        if not self._store.persist_prepared_result(
            result,
            target_hash=_target_digest(target),
            target_evidence_version=_evidence_version_or_none(target),
            target_size=len(target.encode("utf-8")),
            receipt_revision=receipt.revision,
        ):
            deferred_index.clear_full_receipts(self._vault_root, receipts)
            return None
        taken.update(write.path for write in writes)
        return _StagedResult(result, writes, receipts, surplus)

    def _publish_batch(self, results: list[media_jobs.MediaJobResult]) -> list[media_jobs.MediaJobResult] | None:
        """Commit up to one hold's worth of `results` together, then fan out once.

        Inside one boundary hold: stage each result, commit every write as one batch and publish the
        graph epoch. Outside it: one fan-out for the batch, then each result ends. Results that did
        not fit the hold's size or time cap stay pending for the next batch. Returns the results this
        call ended, or None when the boundary was busy and nothing ran.
        """
        publication_intents: list[object] = []
        staged: list[_StagedResult] = []
        terminals: list[_TerminalResult] = []

        entered = False

        def publish():
            nonlocal entered
            entered = True
            deadline = _clock() + media_publication.BATCH_HOLD_SECONDS
            taken: set[Path] = set()
            for result in results:
                if staged and _clock() >= deadline:
                    break
                try:
                    item = self._stage_parent_result(result, taken)
                except Exception:  # noqa: BLE001 - one result's staging stops only itself
                    # Staging is per result, so the failure names its result. It stays pending, and the
                    # others commit in the same hold without a second one.
                    log.warning("media parent staging failed for job %s", result.job_id, exc_info=True)
                    continue
                if isinstance(item, _TerminalResult):
                    terminals.append(item)
                elif item is not None:
                    staged.append(item)
            if not staged:
                return None
            return self._commit_deferred(
                tuple(write for item in staged for write in item.writes),
                publication_intents=publication_intents,
            )

        try:
            published = self._holding_boundary("background_media_parent_publication", publish)
        finally:
            if entered:
                # A hold that ran advanced the commit generation, whatever it staged and even if it
                # rolled back: the next batch waits out the spacing.
                self._last_batch_at = _clock()
        if published is _BUSY:
            return None  # a busy boundary leaves the prepared results for the next drain
        for terminal in terminals:
            self._store.terminalize_result(terminal.result, state=terminal.state, error=terminal.error)
        ended = [terminal.result for terminal in terminals]
        if published is None:
            return ended
        handoff, epoch_published = published
        if not self._complete_deferred_graph_completion(
            handoff,
            [receipt for item in staged for receipt in item.receipts],
            publication_intents=publication_intents,
            recover_on_mismatch=True,
            parent_receipted_handoff=True,
            epoch_published=epoch_published,
        ):
            return ended
        for item in staged:
            self._retire_surplus_parts(item.surplus)
            self._store.finalize_result(
                item.result,
                requeue_remaining=item.result.kind in {"extraction", "pending"},
                queue_match=_queues_match(self._vault_root, item.result),
                retry_reason=_ORIGINAL_CHANGED if item.result.kind == "pending" else None,
            )
            if item.result.kind == "extraction":
                self._discard_speech_progress(item.result.job)
            ended.append(item.result)
        return ended

    def _finish_prepared_target(
        self, result: media_jobs.MediaJobResult, *, expected_sidecar: str
    ) -> None:
        """End a result whose prepared sidecar is already published and fanned out."""
        job = result.job
        pending_target = _sidecar_is_pending(job.sidecar_path)
        current_binary = self._identity(job)
        binary_changed = (
            current_binary is None
            or _result_binary_identity(current_binary) != result.binary_identity
        )
        if binary_changed and not pending_target:
            self._publish_pending_for_changed_binary(
                result, expected_sidecar=expected_sidecar, reason=_stale_original_reason(current_binary)
            )
            return
        # A pending page that a changed original or a pending result left runs the job again after the retry wait.
        retry = pending_target and (binary_changed or result.kind == "pending")
        self._store.finalize_result(
            result,
            requeue_remaining=retry or result.kind in {"extraction", "pending"},
            keep_ocr=pending_target,
            queue_match=not pending_target and _queues_match(self._vault_root, result),
            retry_reason=_ORIGINAL_CHANGED if retry else None,
        )

    def _retire_surplus_parts(self, surplus: tuple[Path, ...]) -> None:
        """Retire the surplus part pages; a stored part that stays is logged, not raised."""
        kept = extraction_parts.retire(self._vault_root, surplus)
        if kept:
            log.info("%s", extraction_parts.kept_note(kept))

    def _publish_pending_for_changed_binary(
        self, result: media_jobs.MediaJobResult, *, expected_sidecar: str | None, reason: str
    ) -> bool:
        """Show that the result's original changed or could not be read, then settle the job.

        The page says pending and the job runs again on the original as it is, after the retry wait and spending
        its attempt. Once the job has used `media_jobs.STALE_RESULT_RETURNS`, the page and the job say it failed with
        `reason`. The result's own outcome, of bytes the original may no longer hold, never reaches the page.
        """
        job = result.job
        if expected_sidecar is None:
            return False
        exhausted = media_jobs.stale_returns_spent(job)
        publication_intents: list[object] = []
        def publish():
            try:
                before, guard = read_guarded_text(self._vault_root, job.sidecar_path)
            except (OSError, UnicodeError, PathGuardError):
                return _STOPPED
            if content_hash(before) != expected_sidecar:
                return _STOPPED
            target = preserve.render_sidecar_processing_failure(
                before,
                state=media_jobs.FAILED if exhausted else media_jobs.PENDING,
                attempts=max(1, job.attempts),
                error=reason if exhausted else _ORIGINAL_CHANGED,
                retryable=True,
                next_action=media_jobs.STALE_RESULT_ACTION if exhausted else "wait for media reconciliation",
            )
            rel = job.sidecar_path.relative_to(self._vault_root).as_posix()
            [receipt] = deferred_index.add_full_receipts(self._vault_root, [rel])
            if not self._store.persist_prepared_result(
                result,
                target_hash=_target_digest(target),
                target_evidence_version=_evidence_version_or_none(target),
                target_size=len(target.encode("utf-8")),
                receipt_revision=receipt.revision,
            ):
                deferred_index.clear_full_receipts(self._vault_root, [receipt])
                return _STOPPED
            handoff, epoch_published = self._commit_deferred(
                (PlannedWrite(job.sidecar_path, target, expected_hash=content_hash(before), guard=guard),),
                publication_intents=publication_intents,
            )
            return handoff, receipt, epoch_published

        published = self._holding_boundary("background_media_parent_pending_publication", publish)
        if published is _STOPPED or published is _BUSY:
            return False
        handoff, receipt, epoch_published = published
        if not self._complete_deferred_graph_completion(
            handoff,
            [receipt],
            publication_intents=publication_intents,
            recover_on_mismatch=True,
            parent_receipted_handoff=True,
            epoch_published=epoch_published,
        ):
            return False
        if exhausted:
            if self._store.terminalize_result(result, state=media_jobs.FAILED, error=reason):
                log.warning("media worker: %s failed: %s", job.binary_path, reason)
                return True
            return False
        return self._store.finalize_result(
            result, requeue_remaining=True, keep_ocr=True, retry_reason=_ORIGINAL_CHANGED
        )

    def scan_pending(self, stop: threading.Event | None = None) -> int:
        """Restart recovery: re-enqueue pending OCR + CLIP-index un-indexed images.

        ``stop`` is the runtime's shutdown: it ends the two walks between two files.
        """
        from . import media_store

        queued = media_store.enqueue_offloads(self._vault_root)
        # The walks cover every managed file and every unplaced original: as a bulk pass their per-file
        # yields park for a recall in flight. The offload queue, eviction and drain keep their own passes.
        with foreground_priority.bulk(stop=stop):
            queued += self._scan_pending_ocr() + self._scan_unindexed_images()
        media_store.evict_to_target(self._vault_root)
        _drain(self._vault_root)
        return queued

    def _scan_pending_ocr(self) -> int:
        """Re-enqueue every `extracted_by: pending` sidecar under the KB. Returns count."""
        from . import media_processing, originals

        kb = managed_root(self._vault_root)
        if not kb.is_dir():
            return 0
        n = 0
        skipped_strays = 0
        pending_parents: dict[str, bool] = {}  # insertion-ordered dedup
        # A request runs ahead of each file when the start-up scan runs as a bulk pass.
        for sidecar in foreground_priority.yielding_in_bulk(iter_kb_files(kb)):
            if sidecar.suffix.lower() != ".md":
                continue
            if not self._is_automatic_media_sidecar(sidecar):
                continue
            try:
                text = sidecar.read_text(encoding="utf-8")
            except OSError:
                continue
            head = text[:800]
            if _PENDING_MARKER not in head:
                continue
            ef = _EVIDENCE_FILE_RE.search(head)
            if not ef:
                continue
            binary = self._vault_root / ef.group(1).strip()
            # Enqueue only the sidecar this binary actually owns. A stray copy —
            # a Syncthing `.sync-conflict-*.md`, a manual duplicate — still carries
            # `evidence_file:` pointing back here, and queueing it minted a SECOND
            # job for the same binary (the job key includes the sidecar path), so
            # two workers extracted one binary into two different sidecars.
            if not _is_canonical_sidecar(sidecar, binary):
                skipped_strays += 1
                continue
            # Reconciliation renders a preserved stub and queues it itself. A job
            # claimed against the stub went stale as soon as it did.
            if media_processing.awaits_reconciliation(self._vault_root, binary, text):
                continue
            mt_match = _MEDIA_TYPE_RE.search(head)
            media_type = mt_match.group(1) if mt_match else extract.media_type_for(binary)
            if not media_engines.stage_enabled(media_type):
                continue  # the engine is off: the sidecar waits without a job
            if media_type and originals.available(self._vault_root, binary):
                existing = (
                    self._store.get_by_binary(binary)
                    if self._store is not None
                    else None
                )
                if existing is None or not existing.do_ocr:
                    self.enqueue(binary_path=binary, sidecar_path=sidecar, media_type=media_type)
                    n += 1
                elif existing.state == FAILED and self._store.rearm_stale_result(existing):
                    n += 1  # a stale result failed it and left this page waiting, as earlier releases did
                # A governance companion can push `parent_media` far past the head, so read the whole frontmatter.
                parent = scene_frames.frame_page_parent(text)
                if parent:
                    pending_parents[parent] = True
        # Deduped parent re-embeds AFTER the pending frame children above, so
        # semantic segmentation re-runs once their OCR completes (gate on only).
        if pending_parents and semantic_segments.semantic_segments_enabled():
            for parent_rel in pending_parents:
                parent_sidecar = self._vault_root / (parent_rel + ".md")
                parent_binary = self._vault_root / parent_rel
                if parent_sidecar.exists() and originals.available(self._vault_root, parent_binary):
                    self.enqueue(
                        binary_path=parent_binary,
                        sidecar_path=parent_sidecar,
                        media_type=extract.media_type_for(parent_binary) or "video",
                        do_ocr=False,
                        do_clip=False,
                        do_reembed=True,
                    )
                    n += 1
        if n:
            log.info("media worker: re-enqueued %d pending extraction(s)", n)
        if skipped_strays:
            log.warning(
                "media worker: skipped %d non-canonical sidecar copy/copies "
                "(duplicate .md alongside a governed binary)",
                skipped_strays,
            )
        return n

    def _scan_unindexed_images(self) -> int:
        """CLIP-queue KB images that have a sidecar but aren't indexed yet.

        Sidecar-LESS images (pre-feature files) are skipped on purpose: `find()` can't
        surface a CLIP match without a `<image>.md` sidecar, so indexing them here would be
        wasted work. The deliberate `evermatter backfill-media` pass writes their sidecars
        (+ OCR + CLIP) — this incremental scan only tops up already-sidecar'd images.
        """
        from . import serving_vault

        # A missing vector is fresh work, unlike a sidecar that already requests OCR.
        if serving_vault.frozen(self._vault_root):
            return 0
        kb = managed_root(self._vault_root)
        if not kb.is_dir():
            return 0
        clip_enabled = embeddings.clip_enabled()
        n = 0
        from itertools import chain

        from . import media_processing

        unplaced = (item.path for item in media_processing.unplaced_originals(self._vault_root))
        verdicts: dict[str, str] = {}
        requested: set[str] = set()
        if clip_enabled and scene_frames.scene_frames_enabled():
            try:
                store = self._scene_store()
                verdicts = store.scene_verdicts()
                # A request that no job carries any more (an inline queue, a claim that ended busy or failed) runs again.
                requested = set(store.requested_redetections())
            except sqlite3.Error:
                log.warning("media worker: the scene re-detection state could not be read", exc_info=True)
        frame_rows: list[str] = []
        for f in foreground_priority.yielding_in_bulk(chain(iter_kb_files(kb), unplaced)):
            mt = extract.media_type_for(f)
            if mt not in media_types.VISUAL_KINDS:
                continue
            sidecar = f.with_name(f.name + ".md")
            if not self._is_automatic_media_sidecar(sidecar):
                continue
            if not clip_enabled:
                continue
            if not sidecar.exists():
                continue  # no sidecar → not findable; backfill-media handles these
            try:
                rel = f.resolve().relative_to(self._vault_root.resolve()).as_posix()
            except (ValueError, OSError):
                continue
            # Video keys on per-keyframe rows so a legacy single-vector video
            # (frame_ts NULL) is re-queued for per-keyframe indexing; image = any row.
            indexed = self._clip_index.has_frames(rel) if mt == "video" else self._clip_index.has(rel)
            # Scene-frame children (sidecar carries `parent_media`) never get their own
            # ClipIndex rows: the parent video's per-scene vectors own visual search. A
            # governance companion can push the field past any fixed head, so parse the frontmatter.
            if mt != "video":
                if indexed and not f.parent.name.endswith(scene_frames.FRAMES_DIR_SUFFIX):
                    # Frames live in frames folders (a closed name format), so an indexed image elsewhere skips the
                    # read; an unindexed one is still read, so no frame is ever queued for a vector of its own.
                    continue
                try:
                    parent = scene_frames.frame_page_parent(sidecar.read_text(encoding="utf-8"))
                except OSError:
                    continue
                if parent:
                    if indexed:
                        frame_rows.append(rel)  # an earlier scan indexed it as a picture of its own
                    continue
            if indexed and rel not in requested:
                continue
            if rel in verdicts and rel not in requested and verdicts[rel] == (scene_frames.recorded_video_sha256(self._vault_root, sidecar) or ""):
                # A rebuild met a stored time the video does not show: only re-detection or new bytes change it (D5).
                continue
            # A plain merge keeps a row's state and stop counts; only the request's one requeue resets a failed row.
            if not (rel in requested and self._queue_waiting_redetection(_Job(f, sidecar, mt))):
                self.enqueue(binary_path=f, sidecar_path=sidecar, media_type=mt, do_ocr=False, do_clip=True)
            n += 1
        if frame_rows:
            dropped = self._clip_index.purge_paths_if_present(frame_rows)
            log.info("media worker: dropped %d scene frame(s) indexed as pictures of their own", dropped)
        if n:
            log.info("media worker: CLIP-queued %d un-indexed image(s)/video(s)", n)
        return n


def _queues_match(vault_root: Path, result: media_jobs.MediaJobResult) -> bool:
    """Whether publishing this result queues the comparison of its text (D3 step 2).

    Text that a transcript supplied is compared already, and a request to transcribe again skips both steps.
    """
    payload = result.payload
    return (
        result.kind == "extraction"
        and "supplied" not in payload
        and "replaces" not in payload
        and transcript_links.worth_comparing(vault_root, result.job.media_type, str(payload.get("text", "")))
    )


def _speech_job(job: _Job) -> bool:
    """Whether the job's extraction stage runs the speech engine, which resumes a stopped run."""
    return job.do_ocr and media_engines.engine_for(job.media_type) == media_engines.SPEECH


def _engines_loaded(job: _Job) -> list[str | None]:
    """The budget entries of what the job's child loads: the stage's engine and the CLIP tower.

    The tower loads when the CLIP stage runs and image search is on, as `_run_clip` decides.
    """
    if job.media_type == media_jobs.PREVIEW_MEDIA_TYPE:
        return [media_engines.PREVIEWS]
    engines: list[str | None] = [media_engines.engine_for(job.media_type)] if job.do_ocr else []
    if job.do_clip and embeddings.clip_enabled():
        engines.append(media_brakes.CLIP_BUDGET_KEY)
    return engines


def _budget_for(job: _Job, config: media_brakes.Settings) -> media_brakes.Budget:
    """The budget of everything the job's child loads, or the default."""
    return config.budget_for_loaded(_engines_loaded(job))


def _join_with_timeout(q: queue.Queue, timeout: float) -> None:
    """queue.join() honoring a timeout (queue has no native timed join)."""
    import time

    deadline = time.monotonic() + timeout
    while q.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.02)


def idle_seconds_setting() -> float:
    """How long a media child waits without work before it exits and closes every file it holds."""
    try:
        return max(0.1, float(os.environ.get("EVERMATTER_MEDIA_IDLE_SECONDS") or "300"))
    except ValueError:
        return 300.0


def _evict(vault_root: Path) -> None:
    """Check the eviction target after a job or on the timer; a failure never stops the worker (D3, M3).

    A pass serves the request that a refusal made, so it frees that room even when the target asks for none. The
    request stays until its room is free, so the agent never has to retry. Its copies are checked once.
    """
    from . import media_store

    request = _eviction_request(vault_root)
    try:
        if request is not None and request.covered is None:
            covered = media_store.room_covers(vault_root, request.free_target)
            _settle_eviction(vault_root, request, covered=covered)
            request = request._replace(covered=covered) if covered else None
        count = media_store.evict_to_target(vault_root, free_target=None if request is None else request.free_target)
        if request is not None:
            usage = shutil.disk_usage(vault_root)
            _settle_eviction(vault_root, request, reached=usage.free >= min(request.free_target, usage.total),
                             progressed=count > 0)
    except Exception:  # noqa: BLE001 - the next job or tick checks again
        log.warning("media worker: eviction deferred", exc_info=True)
        if request is not None:
            _settle_eviction(vault_root, request)
    _drain(vault_root)


def _claimable_job(vault_root: Path) -> _Job | None:
    """The job that the worker would claim now, or None: the oldest pending job, unless the GPU or the brakes hold it."""
    store = MediaJobStore(vault_root)
    waits = store.gpu_waiting() or store.speech_waits_for_subtitles()
    job = store.next_pending(skip_media_types=media_engines.SPEECH_KINDS if waits else ())
    if job is None or not media_brakes.enabled():
        return job
    cell = media_brakes.read_cell()
    config = media_brakes.settings(cell=cell)
    # The supervisor starts no child into pressure or without room for its job (`_room_for_next_job`).
    held = media_brakes.pressure_exceeded(cell, config) or not media_brakes.admits(cell, _budget_for(job, config), config)
    return None if held else job


def _drain(vault_root: Path) -> None:
    """Hydrate a turned-off store's evicted originals that fit and count the rest, on the same tick (D12).

    The same tick refreshes a served store's storage record.
    """
    from . import media_storage_record, media_store

    try:
        media_store.drain_tick(vault_root, claimable=lambda: _claimable_job(vault_root))
    except Exception:  # noqa: BLE001 - the next tick tries again
        log.warning("media worker: drain deferred", exc_info=True)
    try:
        media_storage_record.refresh(vault_root)  # The backup Job copies it for Home (task 4.9); it is due every quarter hour.
    except Exception:  # noqa: BLE001 - the record ages out and the report says unknown; the next tick tries again
        log.warning("media worker: storage record deferred", exc_info=True)


def run_child(
    vault_root: Path,
    *,
    parent_pid: int,
    idle_seconds: float,
    leased_anon_bytes: int | None = None,
) -> int:
    """Claim and process durable jobs until idle or the parent disappears.

    `leased_anon_bytes`, set when the parent holds a node media slot, is what that slot
    reserves; the child claims no job that needs more.
    """
    from . import layout

    # The child is its own process, and no vault resolution runs in it. Unbound, it would read a `root` vault's
    # managed paths under the `nested` root and find no sidecar or original. A layout it cannot read stops the child.
    layout.bind(vault_root)
    store = MediaJobStore(vault_root)
    store.recover_interrupted()
    recovered_compute = store.recover_compute_runtime_failures()
    if recovered_compute:
        log.info("media worker: marked %d retained CUDA runtime failure(s) blocked", recovered_compute)
    if not _writer_authority_available():
        log.info("media worker: writer authority unavailable; leaving work queued")
        return _AUTHORITY_UNAVAILABLE_EXIT_CODE
    store.set_worker(os.getpid(), idle_seconds)
    # Process mode makes scene-frame follow-up enqueue durable in this same ledger;
    # the nested supervisor is never started because the child calls _process directly.
    worker = MediaWorker(vault_root, execution_mode="process", idle_seconds=idle_seconds)
    last_work = _clock()
    idle_signature: tuple[object, ...] | None = None
    forced_recheck_at = 0.0
    brakes = media_brakes.enabled()
    config = media_brakes.settings(cell=media_brakes.read_cell()) if brakes else None
    refusal: list[int] = []
    #: Set once the speech engine found the GPU busy. This child then leaves speech work pending and
    #: claims the rest, so one busy GPU neither blocks the jobs behind it nor stays on the books.
    gpu_busy = False
    #: The jobs this child returned to pending for that reason; it asks the GPU about each only once.
    deferred_for_gpu: set[int] = set()
    supervisor_recovers = False

    def budget_of(job: _Job) -> media_brakes.Budget:
        assert config is not None
        return _budget_for(job, config)

    def fail(job: _Job, error: str | None) -> None:
        if job.media_type == media_jobs.PREVIEW_MEDIA_TYPE:
            store.finish_preview(job, error="preview worker failed")
            return
        worker._discard_speech_progress(job)
        store.mark(job, FAILED, error)

    def admit(job: _Job) -> bool:
        """Claim only what fits the node slot and the cell now; the supervisor checked before spawning."""
        assert config is not None
        if leased_anon_bytes is not None and budget_of(job).anon_bytes > leased_anon_bytes:
            refusal.append(_SLOT_TOO_SMALL_EXIT_CODE)
            return False
        if not media_brakes.admits(media_brakes.read_cell(), budget_of(job), config):
            refusal.append(_MEMORY_WAIT_EXIT_CODE)
            return False
        return True

    try:
        if extract.asr_prewarm_enabled():
            prewarm_error = extract.prewarm()
            if isinstance(prewarm_error, asr_runtime.ASRComputeRuntimeError):
                worker._asr_runtime_failure = f"{type(prewarm_error).__name__}: {prewarm_error}"
        # No import check here: the parent's line made it under this interpreter, and another would
        # cost every child start an interpreter that loads torch.
        extract.log_diarization_readiness(vault_root)
        while _parent_alive(parent_pid):
            now = _clock()
            signature = _job_store_signature(store)
            settled = (
                idle_signature is not None
                and signature is not None
                and signature == idle_signature
                and now < forced_recheck_at
                # Check for eligible work once more before the idle exit.
                and now - last_work < idle_seconds
            )
            job = (
                None
                if settled
                else store.claim_next(
                    admit if brakes else None,
                    skip_media_types=(
                        media_engines.SPEECH_KINDS if gpu_busy or store.speech_waits_for_subtitles() else ()
                    ),
                )
            )
            if refusal:
                log.info("media worker: admission refused the next job (exit %d); child exiting", refusal[0])
                return refusal[0]
            if job is None:
                worker._offload_batch.end()
                if gpu_busy:
                    log.info("media worker: only speech work is left and the GPU is busy; child exiting")
                    return _GPU_BUSY_EXIT_CODE
                if not settled:
                    idle_signature = _job_store_signature(store)
                    forced_recheck_at = _clock() + _SUPERVISE_FORCED_RECHECK_SECONDS
                if not settled and _clock() - last_work >= idle_seconds:
                    log.info("media worker: idle deadline reached; child exiting")
                    return 0
                time.sleep(min(0.25, idle_seconds))
                continue
            if job.id in deferred_for_gpu:
                # The claim skips speech work once the GPU is busy; a job back here anyway would spin.
                store.defer(job, free_hydration_slot=True)
                return _GPU_BUSY_EXIT_CODE
            idle_signature = None
            last_work = _clock()
            try:
                if config is not None:
                    media_brakes.apply_hard_limit(budget_of(job), config)
                try:
                    if job.media_type == media_jobs.PREVIEW_MEDIA_TYPE:
                        deadline = None if config is None else last_work + config.job_timeout_seconds
                        outcome = worker._process_preview(job, store, deadline=deadline)
                    else:
                        outcome = worker._process(job)
                finally:
                    if config is not None:
                        media_brakes.lift_hard_limit()
            except MemoryError as exc:
                assert job.id is not None
                if job.media_type == media_jobs.PREVIEW_MEDIA_TYPE:
                    store.finish_preview(job, error="preview worker exceeded memory")
                    return _MEMORY_RECYCLE_EXIT_CODE
                if config is None:
                    log.exception("media child job crashed: %s", job.binary_path)
                    fail(job, f"{type(exc).__name__}: {exc}")
                    worker._queue_waiting_redetection(job)
                    continue
                context = media_brakes.context(media_brakes.read_cell(), budget_of(job), config)
                verdict = store.record_memory_stop(
                    job,
                    kind=media_brakes.HARD_LIMIT,
                    stop_limit=config.stop_limit,
                    context=context,
                    progress=worker._speech_progress(job),
                )
                log.warning(
                    "media worker: %s hit the data limit (%s); job now %s",
                    job.binary_path.name,
                    type(exc).__name__,
                    verdict,
                )
                if verdict == media_jobs.OVER_BUDGET:
                    worker.publish_over_budget(job, context)
                return _MEMORY_RECYCLE_EXIT_CODE
            except runtime_resources.ModelBusyError:
                assert job.id is not None
                store.defer(job)
                log.info("media worker: deferred %s after model admission refusal", job.binary_path)
                return _TRANSIENT_EXIT_CODE
            except asr_runtime.ASRGpuBusy as exc:
                assert job.id is not None
                # The GPU wait has no known end: the job gives up its hydration slot but keeps its original.
                store.defer(job, free_hydration_slot=True)
                gpu_busy = True
                deferred_for_gpu.add(job.id)
                store.note_gpu_wait(str(exc))
                log.info("media worker: deferred %s while the GPU is busy: %s", job.binary_path, exc)
                continue  # it ran nothing, so no fresh child is needed before the next job
            except OpError as exc:
                assert job.id is not None
                if exc.code in _TRANSIENT_OPERATION_CODES:
                    store.defer(job)
                    log.info(
                        "media worker: deferred %s after transient %s",
                        job.binary_path,
                        exc.code,
                    )
                    if exc.code == "MUTATION_LOCK_UNAVAILABLE":
                        return _LOCK_UNAVAILABLE_EXIT_CODE
                    return _TRANSIENT_EXIT_CODE
                log.exception("media child job crashed: %s", job.binary_path)
                fail(job, f"{type(exc).__name__}: {exc}")
            except PermissionError as exc:
                assert job.id is not None
                error = f"{type(exc).__name__}: {exc}"
                if is_guarded_sidecar_sharing_violation(exc, job.sidecar_path):
                    if store.defer_sharing_violation(job, error):
                        log.info(
                            "media worker: deferred %s after Windows sidecar sharing denial",
                            job.binary_path,
                        )
                        return _LOCK_UNAVAILABLE_EXIT_CODE
                    log.error(
                        "media worker: sidecar sharing retry limit exhausted for %s",
                        job.binary_path,
                    )
                else:
                    log.exception("media child job crashed: %s", job.binary_path)
                fail(job, error)
            except Exception as exc:  # noqa: BLE001 - preserve worker availability
                log.exception("media child job crashed: %s", job.binary_path)
                assert job.id is not None
                fail(job, f"{type(exc).__name__}: {exc}")
            else:
                assert job.id is not None
                if job.do_ocr and media_engines.engine_for(job.media_type) == media_engines.SPEECH:
                    store.clear_gpu_wait()  # the speech engine got the GPU, so nothing waits for it
                if outcome.state == _HANDOFF:
                    # Durable result custody now belongs to the long-lived parent.
                    # In particular, do not run later CLIP/re-embed stages or
                    # complete this claim in the disposable process.
                    # A hand-off can also fail the row with no result to settle, so the check runs here too.
                    worker._queue_waiting_redetection(job)
                    if brakes:
                        return 0  # one job per child under the brakes
                    continue
                if outcome.state == _PREVIEW_SETTLEMENT:
                    # Known outcomes settle outside the failure handler. Only an unknown result needs receipt recovery.
                    storage_error_logged = False
                    for attempt in range(_PREVIEW_SETTLEMENT_ATTEMPTS):
                        if attempt:
                            if not _parent_alive(parent_pid):
                                return 0
                            time.sleep(0.25 * 2 ** (attempt - 1))
                        try:
                            outcome = _settle_known_preview(store, job, outcome.error)
                        except sqlite3.Error as write_error:
                            if not storage_error_logged:
                                log.warning(
                                    "media worker: preview settlement could not write the ledger (%s)",
                                    getattr(write_error, "sqlite_errorname", type(write_error).__name__),
                                    exc_info=True,
                                )
                                storage_error_logged = True
                        if outcome.state != _PREVIEW_SETTLEMENT:
                            break
                    else:
                        supervisor_recovers = True
                        return _TRANSIENT_EXIT_CODE
                elif outcome.state == BLOCKED:
                    store.mark(job, BLOCKED, outcome.error, blocked_reason=outcome.blocked_reason)
                elif outcome.state == FAILED:
                    fail(job, outcome.error)
                elif outcome.state == _RETURNED:
                    store.return_for_retry(job, outcome.error)
                    log.info("media worker: returned %s to the queue: %s", job.binary_path, outcome.error)
                elif outcome.state == _STALE:
                    try:
                        current_content = job.sidecar_path.read_text(encoding="utf-8")
                    except (OSError, UnicodeError):
                        current_content = ""
                    from . import media_processing

                    binary_only_stale = (
                        "media identity changed" in (outcome.error or "")
                        and "sidecar content changed" not in (outcome.error or "")
                    )
                    if job.reprocess and job.do_ocr:
                        # A completed transcript is the point of a reprocess, so it does not
                        # mean the request is done; the job fails and says why.
                        fail(job, outcome.error or "stale extraction commit")
                    elif media_processing.has_completed_transcript(
                        current_content, media_type=job.media_type
                    ):
                        # This claim already ran its CLIP and re-embed stages; a
                        # stage queued while it ran stays.
                        store.complete(job)
                    elif binary_only_stale:
                        worker._discard_speech_progress(job)
                        store.discard(job)
                    else:
                        fail(job, outcome.error or "stale extraction commit")
                else:
                    store.complete(job)
            worker._queue_waiting_redetection(job)
            _evict(vault_root)
            if brakes:
                # One job per child: the next starts fresh, with no growth from this
                # one, and the supervisor's watchdog times exactly one job.
                return 0
        log.info("media worker: parent exited; child stopping")
        return 0
    finally:
        if not supervisor_recovers:
            store.clear_worker(os.getpid())


def _parent_alive(parent_pid: int) -> bool:
    if parent_pid <= 0:
        return True
    return pid_alive(parent_pid)
