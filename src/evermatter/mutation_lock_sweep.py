"""Remove the lock files of vaults that nothing uses, a little at a time.

Each vault path that a process opens leaves the files of its locks in `mutation-locks`: the
boundary, the identity gate, each reserved-identity domain, the receipts and the review state. A
name is a digest, so it does not tell whether its vault still exists; only idleness does. The
serving process removes a name at a second look: the first one, when no file of the name changed
for `IDLE_SECONDS`, marks it, and one at least `SECOND_LOOK_SECONDS` later removes it when nobody
opened it since. The mark is the lock file itself, emptied and with its old time put back.

The sweep changes a file only while it holds that file's lock, and every hold checks, after it
locked a file, that the file is still at its path (`mutation_lock._lock_file_in_place`). A process
of a release without that check is stopped by the mark: it leaves no fresh time when it opens a
file that has its byte, but it writes the byte into an empty one. The names of the served vault are
never touched. Every other name takes both looks, also one that this release does not recognise.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from enum import Enum, auto
from pathlib import Path
from typing import BinaryIO

from . import mutation_lock

log = logging.getLogger(__name__)

#: A name stays while one of its files changed within this time. A hold refreshes its lock file daily.
IDLE_SECONDS = 7 * 24 * 60 * 60.0
#: A marked name goes at the first look that comes at least this long after the mark.
SECOND_LOOK_SECONDS = 24 * 60 * 60.0
#: On Windows the sweep marks and removes nothing: there `st_ctime` is the creation time, so nothing tells how old a
#: mark is, and the files that stay cost nothing that matters.
_SWEEPS = os.name != "nt"
#: Directory entries that one pass looks at. A pass runs every few minutes, so a folder with hundreds of thousands of
#: files is through both looks within a few days.
PASS_LIMIT = 2048
#: A pass rests this long after each batch of entries, so that it never keeps the machine busy.
BATCH_SIZE = 128
BATCH_PAUSE_SECONDS = 1.0

#: A lock's own file, which every name has. The other files of the name are found from it.
_LOCK_FILE = re.compile(r"[0-9a-f]{64}\.lock")


def served_lock_names(vault_root: Path) -> frozenset[str]:
    """Each lock name of the served vault, and of any other vault that this process has locked."""
    from . import reserved_paths, review_state, writer_lease
    from .governance import receipts

    vault_root = Path(vault_root)
    vault_identity = mutation_lock.canonical_mutation_identity(vault_root)
    identities = (
        vault_root,
        receipts.receipt_lock_identity(vault_root),
        review_state.review_lock_identity(review_state.state_path(vault_root)),
        *(
            writer_lease.reserved_identity_lock_identity(label, vault_identity)
            for label in (writer_lease.IDENTITY_GATE_LABEL, *reserved_paths.identity_domains())
        ),
    )
    return mutation_lock.lock_names_used_here() | {
        mutation_lock.lock_name(mutation_lock.canonical_mutation_identity(identity)) for identity in identities
    }


def _lock_folders() -> tuple[Path, ...]:
    """The folders that hold mutation locks: the writer's state directory, and the state root for the review state."""
    from . import state_paths
    from .writer_lease import LeaseConfig

    roots = (LeaseConfig.from_env().state_dir, state_paths.state_store_root())
    return tuple(dict.fromkeys(mutation_lock.lock_folder(root) for root in roots))


def _entries(folders: tuple[Path, ...]) -> Iterator[Path]:
    for folder in folders:
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    yield Path(entry.path)
        except OSError:
            log.debug("a mutation lock folder could not be read", exc_info=True)


class _Due(Enum):
    MARK = auto()
    REMOVE = auto()


def _due(lock_path: Path, others: tuple[Path, ...]) -> _Due | None:
    """What a look at the name may do now; None when a file of it is too fresh or the mark too young.

    The change time of the lock file says when it was marked: the mark sets it to that moment, and no
    program can set it back. A marked file is empty and changed at least `IDLE_SECONDS` after its
    modification time. An empty file without that gap comes from a process or a mark that was cut
    short, so it is marked first, as any other.
    """
    now = time.time()
    try:
        lock = os.lstat(lock_path)
    except FileNotFoundError:
        return None
    found = [lock]
    for path in others:
        with suppress(FileNotFoundError):
            found.append(os.lstat(path))
    if not all(stat.S_ISREG(info.st_mode) and now - info.st_mtime > IDLE_SECONDS for info in found):
        return None
    if lock.st_size or lock.st_ctime - lock.st_mtime < IDLE_SECONDS:
        return _Due.MARK
    return _Due.REMOVE if now - lock.st_ctime >= SECOND_LOOK_SECONDS else None


def _mark(handle: BinaryIO) -> None:
    """Empty the locked lock file and put its old time back."""
    # Any open by any release that goes on to hold the lock writes its byte into the empty file, and the byte cancels
    # the removal. The one exception is `lock_file_is_held`, the check of a state move: it writes nothing, and it need
    # not, because it does no work under the lock.
    #
    # What still breaks it: a process without the check of `_lock_file_in_place` that opened the lock file, and either
    # has not written its byte yet at the second look's last check or opened it before the mark and stood still for the
    # whole day since, locks the file after its removal.
    before = os.fstat(handle.fileno())
    os.ftruncate(handle.fileno(), 0)
    os.utime(handle.fileno(), ns=(before.st_atime_ns, before.st_mtime_ns))


class _InUse(Exception):
    """Another process or thread has one of the name's locks, or its file changed under the sweep."""


@contextmanager
def _locked(path: Path) -> Iterator[BinaryIO | None]:
    """Hold the OS lock of the existing file at ``path``, without waiting; None when there is no such file."""
    try:
        handle = path.open("r+b")
    except FileNotFoundError:
        yield None
        return
    with handle:
        if not mutation_lock._try_os_lock(handle):
            raise _InUse()
        try:
            if not mutation_lock._lock_file_in_place(handle, path):
                raise _InUse()
            yield handle
        finally:
            # Not only by the close: a child that another thread forked meanwhile shares this lock.
            mutation_lock._release_os_lock(handle)


def look_at(lock_path: Path) -> bool:
    """Take one look at a lock name: mark it, remove every file of it, or leave it; whether it was removed.

    The locks are taken in the order of a hold: the metadata mutex, then the lock. A holder record
    carries no process, so the lock says whether its holder lives: a record that is still there once
    the lock is ours belongs to a process that died. The lock file goes last, so a removal that is
    cut short leaves a name that a later pass still finds.
    """
    metadata_lock, record, waiters = mutation_lock.companion_paths(lock_path)
    others = (metadata_lock, record, waiters)
    try:
        if _due(lock_path, others) is None:
            return False
        with ExitStack() as held:
            # A file that appears from here on is not ours to remove: only what is locked goes.
            metadata_handle = held.enter_context(_locked(metadata_lock))
            lock_handle = held.enter_context(_locked(lock_path))
            waiters_handle = held.enter_context(_locked(waiters))
            if lock_handle is None:
                return False
            # Only what the files say under their locks counts.
            due = _due(lock_path, others)
            if due is _Due.MARK:
                _mark(lock_handle)
            if due is not _Due.REMOVE:
                return False
            record.unlink(missing_ok=True)
            if waiters_handle is not None:
                waiters.unlink()
            if metadata_handle is not None:
                metadata_lock.unlink()
            lock_path.unlink()
            return True
    except _InUse:
        return False
    except OSError:
        log.debug("an idle mutation lock could not be marked or removed", exc_info=True)
        return False


class LockFolderSweep:
    """The serving process's walk through the lock folder, one bounded pass at a time.

    The open directory listing is the place where the last pass stopped. A restart begins again at
    the front, where the names that an earlier process removed are gone and its marks still count.
    """

    def __init__(self, vault_root: Path) -> None:
        self._vault_root = Path(vault_root)
        self._listing: Iterator[Path] | None = None

    def close(self) -> None:
        self._listing, listing = None, self._listing
        close = getattr(listing, "close", None)
        if close is not None:
            close()

    def run_pass(self, stop: threading.Event) -> int:
        """Look at the next `PASS_LIMIT` entries and return the names removed. Never raises, holds no vault boundary."""
        if not _SWEEPS:
            return 0
        looked = removed = 0
        try:
            served = served_lock_names(self._vault_root)
            if self._listing is None:
                self._listing = _entries(_lock_folders())
            while looked < PASS_LIMIT:
                path = next(self._listing, None)
                if path is None:
                    self.close()
                    break
                looked += 1
                if _LOCK_FILE.fullmatch(path.name) and path.stem not in served and look_at(path):
                    removed += 1
                if looked % BATCH_SIZE == 0 and stop.wait(BATCH_PAUSE_SECONDS):
                    break
        except Exception:  # noqa: BLE001 - upkeep must never end the loop that it runs in
            log.warning("the mutation lock sweep could not finish", exc_info=True)
            self.close()
        if removed:
            log.info("removed idle mutation locks names=%d entries_seen=%d", removed, looked)
        return removed
