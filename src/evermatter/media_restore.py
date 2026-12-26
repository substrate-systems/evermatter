"""Background restores of evicted originals for media reads (openspec change serve-media-moments, D1).

A media read that finds its original evicted never restores it inside the request. `answer` runs the checks that
need no transfer, starts at most one restore thread per original in this serving process, and raises
`MediaRestoring` at once. The thread hydrates the original through `media_store.hydrate_evicted`, retries only a
busy hydration slot within the restore wait, and then reopens the original as an owner read, so the eviction idle
window protects it until the caller retries. A failed restore answers the next read with its own error.

Progress and throughput live in this process's memory only: a service restart ends every thread, and the next read
starts the restore again.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from pathlib import Path

from . import disk_report, media_store, mode
from .originals import OriginalSnapshot

log = logging.getLogger(__name__)

RESTORING_CODE = "MEDIA_RESTORING"
RESTORE_EXPIRED_CODE = "MEDIA_RESTORE_EXPIRED"
# Setting, read like the other media settings (`EVERMATTER_<NAME>`, else the machine's config key, else the
# default): how long a restore keeps retrying a busy hydration slot before it gives up.
RESTORE_WAIT_SETTING = "media_restore_wait_seconds"
DEFAULT_RESTORE_WAIT_SECONDS = 600
# How often a restore that found the hydration slots busy asks again.
SLOT_RETRY_SECONDS = 0.5
# The finished restores whose throughput the estimate averages over.
RECENT_RESTORES = 8
# How long a restore moves bytes before its estimate uses its own rate instead of recent restores'.
LIVE_RATE_AFTER_SECONDS = 1.0


class MediaRestoring(media_store.MediaStoreError):
    """The original is being restored in the background; the caller retries the same read later.

    `estimate_seconds` comes from this restore's own rate once it has moved bytes for a second, else from recent
    restores in this process; `estimate_basis` names which ("this restore" or "recent restores"). Both are None while
    the restore waits for a hydration slot, or before either rate exists. It is never 0 while bytes remain to restore.
    """

    def __init__(self, remaining_bytes: int, estimate_seconds: int | None, estimate_basis: str | None = None) -> None:
        self.remaining_bytes = remaining_bytes
        self.estimate_seconds = estimate_seconds
        self.estimate_basis = None if estimate_seconds is None else estimate_basis
        super().__init__(RESTORING_CODE, "the original is being restored from the media store")


class _Restore:
    def __init__(self, vault: Path, target: Path, size: int) -> None:
        self.vault = vault
        self.target = target
        self.size = size
        self.restored = 0
        self.first_byte: float | None = None
        self.first_chunk = 0
        self.waiting = False
        self.failure: BaseException | None = None
        self.thread = threading.Thread(target=self._run, name="media-background-restore", daemon=True)

    def answer(self) -> MediaRestoring:
        remaining = max(0, self.size - self.restored)
        if self.waiting:
            return MediaRestoring(remaining, None)
        # Once under way, this restore's own rate: throughput swings several-fold between restores on a busy machine
        # or link, so a retry would otherwise repeat an estimate that the transfer has already shown wrong.
        if self.first_byte is not None and self.restored > self.first_chunk:
            elapsed = time.monotonic() - self.first_byte
            if elapsed >= LIVE_RATE_AFTER_SECONDS:
                return MediaRestoring(remaining, _seconds(remaining, self._timed_bytes() / elapsed), "this restore")
        return MediaRestoring(remaining, _estimate(remaining), "recent restores")

    def _timed_bytes(self) -> int:
        # The clock starts as the first chunk arrives, so that chunk's bytes moved before it; counting them would
        # make the rate optimistic.
        return self.restored - self.first_chunk

    def _advance(self, size: int) -> None:
        self.waiting = False
        if self.first_byte is None:
            self.first_byte = time.monotonic()
            self.first_chunk = size
        self.restored += size

    def _run(self) -> None:
        try:
            self._restore()
        except BaseException as error:  # noqa: BLE001 - recorded whole; the next read answers with it
            log.info("background restore of %s ended: %s", self.target.name, getattr(error, "code", type(error).__name__))
            with _REGISTRY:
                self.failure = error
            return
        with _REGISTRY:
            if _RESTORES.get(_key(self.target)) is self:
                del _RESTORES[_key(self.target)]

    def _restore(self) -> None:
        deadline = time.monotonic() + mode.int_setting(RESTORE_WAIT_SETTING, DEFAULT_RESTORE_WAIT_SECONDS)
        waits = 0
        while True:
            self.restored = 0
            self.first_byte = None
            self.first_chunk = 0
            try:
                hydrated = media_store.hydrate_evicted(self.vault, self.target, progress=self._advance)
            except media_store.HydrationCapacityBusy:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise media_store.MediaStoreError(
                        RESTORE_EXPIRED_CODE,
                        "the hydration slots stayed busy for the whole restore wait; retry the read to restore again",
                    ) from None
                self.waiting = True
                # Back off while the slots stay busy: every try writes the media ledger, and many restores may wait.
                time.sleep(min(SLOT_RETRY_SECONDS * 2 ** min(waits, 4), left))
                waits += 1
                continue
            except media_store.HydrationSpaceRefused as error:
                # The space refusal itself, with its figures, not the busy code that inline callers retry on. It is
                # explained here, with no lock held, so it says whether waiting helps and wakes the eviction worker.
                raise disk_report.explain_refusal(error.refusal) from None
            break
        # Timed from the first byte, as the live rate in `answer` is: a restore's fixed start cost is not transfer.
        if hydrated and self._timed_bytes() and self.first_byte is not None:
            _record_throughput(self._timed_bytes(), time.monotonic() - self.first_byte)
        # An owner read on the restored bytes, so the eviction idle window keeps them for the caller's retry.
        with media_store.open_original(self.vault, self.target, read=True):
            pass


_REGISTRY = threading.Lock()
_RESTORES: dict[str, _Restore] = {}
# Its own lock: an answer computes its estimate while it holds the registry.
_THROUGHPUT_LOCK = threading.Lock()
_THROUGHPUT: deque[tuple[int, float]] = deque(maxlen=RECENT_RESTORES)


def _key(target: Path) -> str:
    return str(target)


def _record_throughput(size: int, seconds: float) -> None:
    with _THROUGHPUT_LOCK:
        _THROUGHPUT.append((size, max(seconds, 1e-6)))


def _estimate(remaining: int) -> int | None:
    with _THROUGHPUT_LOCK:
        recent = list(_THROUGHPUT)
    if not recent:
        return None
    return _seconds(remaining, sum(size for size, _ in recent) / sum(seconds for _, seconds in recent))


def _seconds(remaining: int, rate: float) -> int:
    # Whole seconds, at least one: bytes still to restore never read as "done".
    return max(1, math.ceil(remaining / rate))


def answer(vault: Path, target: Path, snapshot: OriginalSnapshot) -> None:
    """Answer a background-restore read of the evicted original at `target`; always raises.

    A running restore answers `MediaRestoring` with a fresh estimate. A failed one answers its own error once and is
    forgotten, so the read after it starts again. Otherwise the checks that need no transfer refuse at once, and a
    new restore starts. Nothing here waits on the media ledger or the allocation lock.
    """
    key = _key(target)
    with _REGISTRY:
        running = _RESTORES.get(key)
        if running is not None and running.failure is None:
            raise running.answer()
        if running is not None:
            del _RESTORES[key]
    if running is not None:
        raise _for_this_caller(running.failure)
    media_store.require_restorable(vault, snapshot)
    with _REGISTRY:
        running = _RESTORES.get(key)
        if running is None:
            running = _RESTORES[key] = _Restore(vault, target, snapshot.binary_size or 0)
            running.thread.start()
        raise running.answer()


def _for_this_caller(failure: BaseException | None) -> BaseException:
    from .disk_report import SpaceRefusal

    assert failure is not None
    # A refusal for room says its figures only to the owner, so it is rebuilt for the caller who reads it.
    return failure.renewed() if isinstance(failure, SpaceRefusal) else failure


def retry_answer(restoring: MediaRestoring, *, what: str, arguments: dict):
    """`MEDIA_RESTORING` as a `read_media` caller gets it: the outcome, when to retry, and the exact call to repeat.

    `what` names the media in the outcome ("video", "recording"); `arguments` are the read's own, and those that are
    None are left out of the call to repeat.
    """
    from . import capabilities
    from .cli_ops import OpError

    arguments = {key: value for key, value in arguments.items() if value is not None}
    # Spelled for the surface serving this call: a public surface lists no `read_media` tool.
    retry = capabilities.active_call_text("read_media", arguments)
    estimate = restoring.estimate_seconds
    when = ("how long it takes is not known yet" if estimate is None
            else f"it should be ready in about {estimate} seconds, judged from {restoring.estimate_basis}")
    return OpError(
        RESTORING_CODE,
        f"The {what} is being restored to this computer from its media store; {when}.",
        f"Retry {retry} later.",
        details={"retry": capabilities.active_call_route("read_media", arguments),
                 "remaining_bytes": restoring.remaining_bytes,
                 "estimated_seconds": "unknown" if estimate is None else estimate,
                 "estimate_basis": restoring.estimate_basis or "unknown"},
    )
