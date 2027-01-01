"""The recent restores' throughput, kept per vault in a one-line state file so that it survives a restart (D12).

Every hydration of an evicted original from the media store records its timed bytes and seconds here when it ends:
the background restore of a read, an owner's inline read, a job's hydration and the drain. The file keeps the last
`RECENT_RESTORES` entries as `<bytes>:<seconds>` separated by spaces. A read of the estimate reads the file, so a
started service has the throughput that earlier processes measured without loading anything at start.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import state_paths
from .state_record_file import RecordUnreadable, read_line, write_atomic

log = logging.getLogger(__name__)

RECORD_NAME = ".media-restore-throughput"
# The finished restores whose throughput the estimate averages over.
RECENT_RESTORES = 8
# Eight entries of a 19-digit byte count and a seconds figure fit well inside this; the cap rejects anything else.
MAX_RECORD_BYTES = 512
MAX_DIGITS = 19

# Serializes this process's read-modify-write. Two processes that record at the same instant can lose one entry; an
# estimate over the remaining entries is still an estimate, so no cross-process lock is worth its wait here.
_LOCK = threading.Lock()


def record_path(vault: Path) -> Path:
    return state_paths.vault_state_dir(Path(vault)) / RECORD_NAME


def _parse(line: str) -> list[tuple[int, float]]:
    entries: list[tuple[int, float]] = []
    for entry in line.split():
        size, _, seconds = entry.partition(":")
        if not (size.isascii() and size.isdecimal() and len(size) <= MAX_DIGITS):
            raise RecordUnreadable("the restore throughput record is not in its format")
        try:
            elapsed = float(seconds)
        except ValueError:
            raise RecordUnreadable("the restore throughput record is not in its format") from None
        if not elapsed > 0 or elapsed == float("inf"):
            raise RecordUnreadable("the restore throughput record is not in its format")
        entries.append((int(size), elapsed))
    return entries[-RECENT_RESTORES:]


def _read(vault: Path) -> list[tuple[int, float]]:
    path = record_path(vault)
    try:
        return _parse(read_line(path, max_bytes=MAX_RECORD_BYTES, name="restore throughput record"))
    except RecordUnreadable as error:
        if path.exists():
            # A damaged record means no throughput: the estimate reads unknown, and the next restore rewrites it.
            log.info("restore throughput ignored: %s", error)
        return []


def record(vault: Path, size: int, seconds: float) -> None:
    """Add one finished restore's timed bytes and seconds; a record that cannot be written costs only the estimate."""
    if size <= 0:
        return
    with _LOCK:
        entries = [*_read(vault), (size, max(seconds, 1e-6))][-RECENT_RESTORES:]
        try:
            write_atomic(record_path(vault), " ".join(f"{bytes_}:{elapsed:.6f}" for bytes_, elapsed in entries))
        except OSError as error:
            log.info("restore throughput not recorded: %s", type(error).__name__)


def rate(vault: Path) -> float | None:
    """Bytes a second over the recent restores on this vault, or None when none is recorded."""
    with _LOCK:
        entries = _read(vault)
    if not entries:
        return None
    return sum(size for size, _ in entries) / sum(seconds for _, seconds in entries)


class Meter:
    """Times a hydration's chunks from the first one's arrival, and passes each chunk's size on to `progress`."""

    def __init__(self, progress: Callable[[int], None] | None = None) -> None:
        self._progress = progress
        self.first_byte: float | None = None
        self.first_chunk = 0
        self.moved = 0

    def __call__(self, size: int) -> None:
        if self.first_byte is None:
            self.first_byte = time.monotonic()
            self.first_chunk = size
        self.moved += size
        if self._progress is not None:
            self._progress(size)

    def record(self, vault: Path) -> None:
        """Record the timed part: the clock starts as the first chunk arrives, so that chunk's bytes are not timed."""
        timed = self.moved - self.first_chunk
        if self.first_byte is not None and timed > 0:
            record(vault, timed, time.monotonic() - self.first_byte)
