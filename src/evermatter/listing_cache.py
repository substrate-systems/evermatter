"""Folder listings that a process reuses while each folder's key holds, and the guard that stops reuse.

Two kinds of listing share one stamp, one racy rule and one guard (OpenSpec change
`drop-store-mode-tree-walks`, design D1 to D4):

- The full kind keeps every folder's file and folder names below a start folder. The artifact census
  and `artifact_census.vault_listing` read it, in every process, as they always did.
- The corpus kind keeps, for each owned folder that a store sweep listed in a server process, only the
  entries that a corpus walk can yield or must refuse, and a digest of every listed name. The sweep's next
  listing of the same folder, or a comparing read in a child process, is compared with it: a folder
  whose names changed while its key stayed shows that this filesystem does not move folder times.

The guard holds each server process's state for a vault: `unproven` until a probe on the vault's own
device passes, `on` after it, and `off` after a failed probe or any mismatch. A mismatch also writes
the vault's mismatch record, which every server process honours. This release only fills and
compares the corpus kind: no read takes it, and no state serves a corpus listing. A store-mode corpus
read only notes that it ran (`corpus_read_ran`), which may start the comparing child. The full kind
stops reusing listings in `off`.

A process becomes a server process for a vault through `serve`, which the service's activation
calls. Every other process, a CLI command among them, notes no read and walks as before.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from . import install_names, request_budget, vault

log = logging.getLogger(__name__)

#: A directory stamped this close to a walk may change again within the same
#: timestamp tick, unseen. Its listing is used once and read again on the next
#: walk. The margin covers coarse filesystem timestamps and the small backward
#: steps of a virtualized clock.
_CENSUS_RACY_NS = vault.GENERATION_RACY_WINDOW_NS
#: Vaults kept per process in each map, least recently used first out.
#: A process serves one vault; tests and tools that open several stay bounded.
_CENSUS_LIMIT = 8
#: The setting that caps one vault's corpus entries: its folders plus their kept entries.
MAX_ENTRIES_SETTING = "EVERMATTER_LISTING_CACHE_MAX_ENTRIES"
_DEFAULT_MAX_ENTRIES = 50_000
#: The highest cap that the setting can ask for, ten times the default: each server process holds up to eight
#: vaults' maps in memory, so a mistyped setting must not let them grow without bound.
_MAX_ENTRIES_LIMIT = 500_000

_Stamp = tuple[int, int, int, int]


def _stamp_of(info: os.stat_result) -> _Stamp:
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)


def _directory_stamp(directory: str) -> _Stamp:
    """Change detection for one directory's entries.

    Creating, removing or renaming an entry changes the directory's
    modification time. The change time is in the stamp too, because a tool
    that restores an old modification time cannot restore it.
    """
    return _stamp_of(os.stat(directory))


@dataclass(frozen=True, slots=True)
class _Listing:
    """The full kind: one directory's file and subdirectory names, as of `stamp`.

    `stamp` is `None` when the listing must be read again on the next walk:
    the directory changed too recently to trust its stamp, or it was
    unreadable.
    """

    stamp: _Stamp | None
    files: tuple[str, ...]
    directories: tuple[str, ...]


def _list_directory(path: str, racy_after: int) -> _Listing:
    # The stamp comes first: a change made while the entries are read moves it.
    try:
        stamp: _Stamp | None = _directory_stamp(path)
        files: list[str] = []
        directories: list[str] = []
        with os.scandir(path) as entries:
            for entry in entries:
                request_budget.checkpoint()
                try:
                    # Like the former `rglob("*")`: a symlinked directory is not walked.
                    if entry.is_dir(follow_symlinks=False):
                        directories.append(entry.name)
                    elif entry.is_file():
                        files.append(entry.name)
                except OSError:
                    continue
    except OSError:
        return _Listing(None, (), ())
    if stamp is not None and max(stamp[2:]) >= racy_after:
        stamp = None
    return _Listing(stamp, tuple(sorted(files)), tuple(sorted(directories)))


def _walk_listings(
    root: str,
    previous: Mapping[str, _Listing],
    racy_after: int,
    *,
    relist: Collection[str] = (),
    between: Callable[[], object] | None = None,
    start: str = "",
    without: Collection[str] = (),
) -> dict[str, _Listing]:
    """List every directory under the vault `root`, or under its relative `start`, reading again only those that changed.

    No directory in `without` is entered. A directory in `relist` is read again whatever its stamp says. `between`
    runs before each directory, so a background owner can yield to requests.
    While this process's cache for the vault is `off`, every directory is read again.
    """
    if _state_of(root) is State.OFF:
        previous = {}
    listings: dict[str, _Listing] = {}
    pending = [start]
    while pending:
        request_budget.checkpoint()
        relative = pending.pop()
        if between is not None:
            between()
        path = os.path.join(root, relative) if relative else root
        listing = None if relative in relist else previous.get(relative)
        if listing is not None and listing.stamp is not None:
            try:
                if _directory_stamp(path) != listing.stamp:
                    listing = None
            except OSError:
                listing = None
        else:
            listing = None
        if listing is None:
            listing = _list_directory(path, racy_after)
        listings[relative] = listing
        below = (f"{relative}/{name}" if relative else name for name in listing.directories)
        pending.extend(path for path in below if path not in without)
    return listings


class State(StrEnum):
    """A server process's cache state for one vault (design D3): a closed set that this module implements."""

    UNPROVEN = "unproven"
    ON = "on"
    OFF = "off"


class Kind(StrEnum):
    """An entry's kind as its folder's listing reports it: a closed set that this module implements."""

    FOLDER = "folder"
    #: A symbolic link and, on Windows, a junction or mount point.
    LINK = "link"
    #: A file with a Markdown suffix whose path the store does not own as a page.
    MARKDOWN = "markdown"
    #: Any entry whose listed kind is neither a plain file nor a folder.
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class CorpusEntry:
    """The corpus kind: one owned folder's kept entries, as of `stamp`.

    `stamp` is `None` when the folder changed too recently, or during its listing, for the stamp to vouch
    for the entries. `ownership` is `ownership._ownership_key()` at the listing: an entry filled under
    another one is stale. `kept` holds each kept entry's name, as the listing spelled it, and kind.
    `digest` covers every listed name, kept or not.
    """

    stamp: _Stamp | None
    ownership: tuple
    kept: tuple[tuple[str, Kind], ...]
    digest: bytes


def _weight(entry: CorpusEntry) -> int:
    return 1 + len(entry.kept)


@dataclass
class _VaultEntries:
    """One vault's corpus entries, by vault-relative folder path, under the cap on folders plus kept entries."""

    folders: dict[str, CorpusEntry] = field(default_factory=dict)
    size: int = 0
    cap_reached_at: float | None = None

    def put(self, rel: str, entry: CorpusEntry, cap: int, now: float) -> None:
        old = self.folders.get(rel)
        if old is not None:
            # A folder or link that left the listing takes the entries below it along.
            before = {name for name, kind in old.kept if kind in (Kind.FOLDER, Kind.LINK)}
            for name in before - {name for name, kind in entry.kept if kind in (Kind.FOLDER, Kind.LINK)}:
                self._drop_below(f"{rel}/{name}" if rel else name)
        size = self.size - (0 if old is None else _weight(old)) + _weight(entry)
        if size <= cap:
            self.folders[rel] = entry
            self.size = size
            return
        # At the cap the cache admits no new folder, and drops a held one whose replacement does not fit. It
        # evicts no other folder: every read walks the folders in one order, so evicting would leave no hits.
        if self.cap_reached_at is None:
            self.cap_reached_at = now
        if old is not None:
            del self.folders[rel]
            self.size -= _weight(old)

    def _drop_below(self, rel: str) -> None:
        inside = rel + "/"
        for held in [key for key in self.folders if key == rel or key.startswith(inside)]:
            self.size -= _weight(self.folders.pop(held))


@dataclass
class _Guard:
    """One server process's cache state for one vault, its probe and its counts (design D3 and D4)."""

    root: Path
    state: State = State.UNPROVEN
    reason: str | None = None
    changed_at: float = field(default_factory=time.time)
    #: The probe's outcome ("passed", "failed" or "no target"), its time and the vault root's device.
    probe: dict | None = None
    #: The vault root's device on which the probe passed.
    probed_device: int | None = None
    whole_at: float | None = None
    whole_outcome: str | None = None
    #: The lease's end on the monotonic clock: one reconcile interval after a whole comparison found no mismatch.
    lease_until: float | None = None
    #: When, on the monotonic clock, the cache turned `on` or a whole comparison last ended (`_child_due`).
    compared_at: float | None = None
    #: When, on the monotonic clock, a sweep comparison last started or ended (`_child_due`).
    swept_at: float | None = None
    #: The store-mode corpus reads that this process noted (`corpus_read_ran`).
    corpus_reads: int = 0
    child_running: bool = False
    #: When, on the monotonic clock, the last comparing child ended, whatever its outcome (`_child_due`).
    child_ended_at: float | None = None
    #: The last comparing child's end, as wall-clock seconds, and its outcome, for status.
    child: dict | None = None
    #: A mismatch record that this process found and has not written yet (`_flush_record`).
    pending_record: dict | None = None
    record_attempts: int = 0


_LOCK = threading.Lock()
_GUARDS: OrderedDict[str, _Guard] = OrderedDict()
_CORPUS: OrderedDict[str, _VaultEntries] = OrderedDict()


@functools.lru_cache(maxsize=64)
def _key(vault_root: str) -> str:
    return os.path.normcase(os.path.realpath(vault_root))


def _guard(vault_root: Path | str) -> _Guard | None:
    return _GUARDS.get(_key(os.fspath(vault_root))) if _GUARDS else None


def _state_of(vault_root: Path | str) -> State | None:
    guard = _guard(vault_root)
    return None if guard is None else guard.state


def _max_entries() -> int:
    try:
        value = int(os.environ.get(MAX_ENTRIES_SETTING, _DEFAULT_MAX_ENTRIES))
    except ValueError:
        return _DEFAULT_MAX_ENTRIES
    return min(value, _MAX_ENTRIES_LIMIT) if value > 0 else _DEFAULT_MAX_ENTRIES


def _entries(key: str) -> _VaultEntries:
    """One vault's corpus entries; call with `_LOCK` held."""
    found = _CORPUS.get(key)
    if found is None:
        found = _CORPUS[key] = _VaultEntries()
        while len(_CORPUS) > _CENSUS_LIMIT:
            _CORPUS.popitem(last=False)
    else:
        _CORPUS.move_to_end(key)
    return found


def name_digest(names: Collection[str]) -> bytes:
    """The digest of a folder's listed names: their set, never their order or kind."""
    joined = "\0".join(sorted(names)).encode("utf-8", "surrogateescape")
    return hashlib.blake2b(joined, digest_size=16).digest()


def _listed_kind(item: os.DirEntry) -> Kind | None:
    """An entry's kind from its listing alone, or None for a plain file. On Windows the listing's own stat
    carries the reparse tag, so a junction costs no call; elsewhere no junction exists."""
    try:
        if item.is_symlink():
            return Kind.LINK
        if item.is_dir(follow_symlinks=False):
            if os.name == "nt" and install_names.is_junction(item.stat(follow_symlinks=False)):
                return Kind.LINK
            return Kind.FOLDER
        if item.is_file(follow_symlinks=False):
            return None
    except OSError:
        pass
    return Kind.OTHER


def _mismatched(held: CorpusEntry | None, first: _Stamp, last: _Stamp, digest: bytes, racy_after: int) -> bool:
    """Whether a listing shows a change that left its folder's key in place (design D3, Comparison).

    The stats before and after the listing equal the held key, the held entry is not racy and the folder's
    times are older than the racy window: no change moved the key, yet the names differ.
    """
    return (
        held is not None
        and held.stamp is not None
        and first == held.stamp
        and last == held.stamp
        and max(held.stamp[2:]) < racy_after
        and held.digest != digest
    )


class SweepComparison:
    """One store sweep's comparison of its owned listings with the corpus kind, over one vault (design D3).

    The sweep's owned walk (`ownership.iter_owned`) hands each owned folder's listing to `compare`, which compares
    it with the held entry and then holds it. `finish` ends the pass; a pass that compared every owned folder that
    it met, with no mismatch, is a whole comparison and renews the lease. Nothing here writes state on the sweep's
    thread: a state change and the mismatch record go to the guard's background thread.
    """

    def __init__(self, guard: _Guard, vault_root: Path | str) -> None:
        from . import kbdir
        from .vault_store import ownership

        managed = kbdir.bound()
        self._guard = guard
        self._key = _key(os.fspath(guard.root))
        self._owns = functools.partial(ownership.owns_folder, managed=managed)
        self._is_page = ownership.page_classifier(managed)
        self._ownership = ownership._ownership_key(managed)
        self._top = kbdir.managed_root_key(layout=managed.layout)
        self._cap = _max_entries()
        self._compared: set[str] = set()
        self._expected: set[str] = set()
        self._broken = False
        self._mismatch: str | None = None

    def compare(
        self, directory: str, rel: str, before: os.stat_result, items: list[os.DirEntry], anchor: bool = False,
    ) -> None:
        """Compare one owned folder's fresh listing with its held entry, then hold the listing.

        `before` is the folder's stat taken before the listing: the `lstat` that judged it as an entry, or the
        `stat` of a walk's anchor. The stat after the listing is the one call that a comparison adds.
        """
        try:
            after = os.stat(directory) if anchor else os.lstat(directory)
        except OSError:
            self._broken = True
            return
        names: list[str] = []
        kept: list[tuple[str, Kind]] = []
        owned_below: list[str] = []
        for item in items:
            name = item.name
            names.append(name)
            kind = _listed_kind(item)
            below = f"{rel}/{name}" if rel else name
            if kind is None:
                # A page is dropped unstatted by every corpus walk, and a plain non-Markdown file is never yielded.
                if not vault.is_markdown_name(name) or self._is_page(below):
                    continue
                kind = Kind.MARKDOWN
            elif kind is Kind.FOLDER and self._owns(below):
                owned_below.append(below)
            kept.append((name, kind))
        digest = name_digest(names)
        racy_after = time.time_ns() - _CENSUS_RACY_NS
        first, last = _stamp_of(before), _stamp_of(after)
        steady = first == last and after.st_ino != 0 and max(last[2:]) < racy_after
        entry = CorpusEntry(last if steady else None, self._ownership, tuple(kept), digest)
        guard = self._guard
        with _LOCK:
            entries = _entries(self._key)
            held = entries.folders.get(rel)
            mismatch = held is not None and held.ownership == self._ownership and _mismatched(
                held, first, last, digest, racy_after
            )
            entries.put(rel, entry, self._cap, time.time())
            self._compared.add(rel)
            self._expected.update(owned_below)
        if rel == self._top and guard.probed_device not in (None, last[0]):
            _background(_device_moved, guard, last[0])
        if mismatch:
            self._mismatch = rel
            _background(_mismatch_found, guard, rel, last[0])

    def finish(self) -> None:
        """End the pass: a whole comparison with no mismatch renews the lease on the background thread."""
        _swept(self._guard)
        whole = (
            not self._broken
            and self._mismatch is None
            and self._top in self._compared
            and self._expected <= self._compared
        )
        if whole:
            _background(_whole_compared, self._guard)


def serve(vault_root: Path) -> None:
    """Make this process a server process for the vault: its store sweeps fill and compare the corpus kind.

    The probe runs on the guard's background thread, off the request path; reads meanwhile see `unproven`.
    """
    key = _key(os.fspath(vault_root))
    with _LOCK:
        guard = _GUARDS.get(key)
        if guard is None:
            guard = _GUARDS[key] = _Guard(Path(vault_root))
            while len(_GUARDS) > _CENSUS_LIMIT:
                _GUARDS.popitem(last=False)
    _background(_probe, guard)


def corpus_read_ran(vault_root: Path | str) -> None:
    """Note that a store-mode corpus read or census walk ran in this process (design D3).

    The read takes no listing cache in this release: it neither fills nor compares. In `on`, when no comparison
    ran within one reconcile interval, it starts a comparing read in a child process, so the lease follows a vault
    that no watcher sweeps. The read's own cost is a counter and a check under the lock; the child runs on its own
    thread.
    """
    guard = _guard(vault_root)
    if guard is None:
        return
    with _LOCK:
        guard.corpus_reads += 1
        # One step under the lock: two reads at once start one child.
        if guard.state is not State.ON or guard.child_running or not _child_due(guard, time.monotonic()):
            return
        guard.child_running = True
    thread = threading.Thread(target=_child_comparison, args=(guard,), name="evermatter-listing-child", daemon=True)
    with _LOCK:
        _CHILDREN.add(thread)
    thread.start()


def sweep_comparison(vault_root: Path | str) -> SweepComparison | None:
    """The comparison that a store sweep's owned walk feeds (`ownership.iter_owned`), or None outside a server
    process and in `off`."""
    guard = _guard(vault_root)
    if guard is None or guard.state is State.OFF:
        return None
    _swept(guard)
    return SweepComparison(guard, vault_root)


def fresh(vault_root: Path | str, rel: str, info: os.stat_result) -> CorpusEntry | None:
    """The serving rule of design D1: the held entry of an owned folder when `info`, its fresh `lstat`, still
    vouches for it. No read serves it in this release.

    The key is unchanged, the entry is not racy, it was filled under the current ownership key, the folder has an
    inode, and its device is the one that the probe passed on.
    """
    from . import kbdir
    from .vault_store import ownership

    guard = _guard(vault_root)
    if guard is None:
        return None
    with _LOCK:
        held = _CORPUS.get(_key(os.fspath(guard.root)), _VaultEntries()).folders.get(rel)
    if held is None or held.stamp is None or held.ownership != ownership._ownership_key(kbdir.bound()):
        return None
    if info.st_ino == 0 or info.st_dev != guard.probed_device or _stamp_of(info) != held.stamp:
        return None
    return held


def _lease_holds(guard: _Guard) -> bool:
    return guard.lease_until is not None and time.monotonic() < guard.lease_until


def _swept(guard: _Guard) -> None:
    with _LOCK:
        guard.swept_at = time.monotonic()


def _child_due(guard: _Guard, now: float) -> bool:
    """Whether a comparing child is due; call with `_LOCK` held.

    It is due when no whole comparison ended, no child ended and no sweep compared within one reconcile interval,
    so at most one child runs per interval, whatever its outcome.
    """
    interval = _interval_seconds()
    if guard.compared_at is not None and now - guard.compared_at < interval:
        return False
    if guard.child_ended_at is not None and now - guard.child_ended_at < interval:
        return False
    # A watcher waits one interval after its pass's other work ends, so a sweep counts for two: one interval of
    # slack keeps a child from starting beside the next sweep.
    return guard.swept_at is None or now - guard.swept_at >= 2 * interval


def _interval_seconds() -> float:
    from . import mode

    return mode.watcher_policy().reconcile_interval_seconds


_TASKS: queue.Queue = queue.Queue()
_WORKER: threading.Thread | None = None
#: The comparing children's threads that may still run, for `settle`.
_CHILDREN: set[threading.Thread] = set()


def _background(task: Callable[..., None], *args: Any) -> None:
    """Run `task` on the guard's one background thread, in submission order."""
    global _WORKER
    with _LOCK:
        if _WORKER is None or not _WORKER.is_alive():
            _WORKER = threading.Thread(target=_work, name="evermatter-listing-guard", daemon=True)
            _WORKER.start()
    _TASKS.put((task, args))


def _work() -> None:
    while True:
        task, args = _TASKS.get()
        try:
            task(*args)
        except Exception:  # noqa: BLE001 - a guard task that fails leaves the state as it was
            log.warning("listing cache: a guard task failed", exc_info=True)
        finally:
            _TASKS.task_done()


def settle(timeout: float = 30.0) -> bool:
    """Wait until every comparing child has ended and the guard's background thread has run every task submitted
    so far, or `timeout` seconds pass.

    True when it has. For a test, and for a caller that reads the state that a task sets. A record write that waits
    for its retry is not a task yet (`_flush_record`).
    """
    with _LOCK:
        children = list(_CHILDREN)
    # Return before reading the clock when nothing runs: a test that replaces `time.monotonic` with a finite
    # sequence still tears down through `settle`.
    if not children and not _TASKS.unfinished_tasks:
        return True
    deadline = time.monotonic() + timeout
    for child in children:
        child.join(max(0.0, deadline - time.monotonic()))
        if child.is_alive():
            return False
    with _TASKS.all_tasks_done:
        while _TASKS.unfinished_tasks:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            _TASKS.all_tasks_done.wait(remaining)
    return True


def _set_state(guard: _Guard, state: State, reason: str | None = None) -> None:
    with _LOCK:
        if guard.state is not state or guard.reason != reason:
            guard.state, guard.reason, guard.changed_at = state, reason, time.time()
            if state is State.ON:
                guard.compared_at = time.monotonic()
            if state is not State.ON:
                guard.lease_until = None


def _probe(guard: _Guard) -> None:
    """The startup probe (design D3): `on` only when the vault's own device moves a folder's key on a change.

    The mismatch record blocks every way to `on`: after a passing probe the cache turns `on` only when no record
    exists or waits to be written, or when the stored record names another device and this process removes it
    unchanged. With no probe target the cache stays `unproven`, or turns `off` when a record exists.
    """
    root = guard.root
    try:
        device = os.stat(root).st_dev
    except OSError:
        return
    target = _probe_target(root, device)
    passed = None if target is None else _probe_passes(target)
    found, record = _read_record(root)
    at = _iso(time.time())
    if passed is None:
        guard.probe = {"outcome": "no target", "at": at, "device": device}
    else:
        guard.probe = {"outcome": "passed" if passed else "failed", "at": at, "device": device}
    if passed is False:
        _set_state(guard, State.OFF, "probe failed")
    elif guard.pending_record is not None:
        # A mismatch that this process found and could not record yet blocks `on` as the stored record does.
        _set_state(guard, State.OFF, "mismatch")
    elif record is not None and (passed is None or record.get("device") == device or not _clear_record(root, found)):
        _set_state(guard, State.OFF, "mismatch record")
    elif passed:
        guard.probed_device = device
        _set_state(guard, State.ON)


#: A probe folder this old belongs to a process that ended mid-probe: a probe outwaits a few racy windows.
_STALE_PROBE_SECONDS = 600


def _probe_target(root: Path, device: int) -> Path | None:
    """The probe's own subfolder of the vault's machine-local state folder, when that folder is writable and on
    the vault's device. The probe never writes into the vault."""
    from . import state_paths

    try:
        state = state_paths.vault_state_dir(root)
        if os.stat(state).st_dev != device or not os.access(state, os.W_OK):
            return None
    except Exception:  # noqa: BLE001 - a state folder that cannot be placed or read is no probe target
        return None
    return state / "listing-probe" / str(os.getpid())


def _probe_passes(target: Path) -> bool:
    try:
        # A folder of a process that ended mid-probe under this process id holds that probe's entries.
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True, exist_ok=True)
        # Wait until the folder's own times are older than the racy window, so a moved time is the probe's.
        for _ in range(3):
            info = os.lstat(target)
            wait = max(info.st_mtime_ns, info.st_ctime_ns) + _CENSUS_RACY_NS - time.time_ns()
            if wait <= 0:
                break
            time.sleep(wait / 1e9)
        before = os.lstat(target)
        entry = target / "entry"
        entry.touch()
        entry.unlink()
        after = os.lstat(target)
    except OSError:
        return False
    finally:
        shutil.rmtree(target, ignore_errors=True)
        _remove_stale_probes(target.parent)
    return (
        _stamp_of(before) != _stamp_of(after)
        and after.st_ino != 0
        and abs(time.time_ns() - after.st_mtime_ns) <= _CENSUS_RACY_NS
    )


def _remove_stale_probes(probes: Path) -> None:
    """Remove the probe folders that processes left when they ended mid-probe, then the probes' folder when no
    probe runs. Another process's running probe keeps its young folder."""
    try:
        with os.scandir(probes) as listing:
            for item in listing:
                with contextlib.suppress(OSError):
                    # A running probe moves its folder's modification time when it makes and removes its entry.
                    if time.time() - item.stat(follow_symlinks=False).st_mtime > _STALE_PROBE_SECONDS:
                        shutil.rmtree(item.path, ignore_errors=True)
        probes.rmdir()
    except OSError:
        pass


def _device_moved(guard: _Guard, device: int) -> None:
    """The vault root lies on another device now: the cache is `unproven` again until a probe passes there."""
    if guard.probed_device in (None, device):
        return
    guard.probed_device = None
    _set_state(guard, State.UNPROVEN, "vault device changed")
    _probe(guard)


def _mismatch_found(guard: _Guard, rel: str, device: int) -> None:
    _set_state(guard, State.OFF, "mismatch")
    with _LOCK:
        if guard.pending_record is None:
            guard.pending_record = {"device": device, "at": _iso(time.time()), "folder": rel}
            guard.record_attempts = 0
    _flush_record(guard)


#: The first wait before a mismatch record's write is retried, and the longest one.
_RECORD_RETRY_FIRST_SECONDS = 1.0
_RECORD_RETRY_MAX_SECONDS = 300.0


def _flush_record(guard: _Guard) -> None:
    """Write the guard's pending mismatch record; on failure, retry it on the guard thread with back-off until it
    is written. A store busy with a writer refuses the write (`projector.BoundaryBusy`), and a record that is never
    written would let the next process turn `on`."""
    with _LOCK:
        record = guard.pending_record
        # A guard that this process no longer holds (`clear`, or evicted) has no process left to protect.
        current = _GUARDS.get(_key(os.fspath(guard.root))) is guard
    if record is None or not current:
        return
    try:
        _write_record(guard.root, record)
    except Exception:  # noqa: BLE001 - every failed write is retried; the record keeps blocking `on` meanwhile
        with _LOCK:
            guard.record_attempts += 1
            delay = min(_RECORD_RETRY_MAX_SECONDS, _RECORD_RETRY_FIRST_SECONDS * 2 ** (guard.record_attempts - 1))
        log.warning("listing cache: the mismatch record waits %.0f s for its next write", delay, exc_info=True)
        retry = threading.Timer(delay, _background, (_flush_record, guard))
        retry.daemon = True
        retry.start()
        return
    with _LOCK:
        if guard.pending_record is record:
            guard.pending_record = None
            guard.record_attempts = 0


def _whole_compared(guard: _Guard) -> None:
    """A whole comparison found no mismatch: the lease runs one reconcile interval, unless a record exists."""
    _found, record = _read_record(guard.root)
    if record is not None:
        _set_state(guard, State.OFF, "mismatch record")
        return
    with _LOCK:
        guard.whole_at, guard.whole_outcome = time.time(), "no mismatch"
        guard.compared_at = time.monotonic()
        # A whole comparison never turns the cache on: only the probe does. It renews the lease of an `on` cache.
        if guard.state is State.ON:
            guard.lease_until = guard.compared_at + _interval_seconds()


def _read_record(root: Path) -> tuple[str | None, dict | None]:
    """The vault's mismatch record as stored and as read, or (None, None) when it has none."""
    from .vault_store import read

    with read.snapshot(root) as view:
        stored = read.listing_mismatch_value(view.connection)
    return stored, record_from(stored)


def record_from(stored: str | None) -> dict | None:
    """The mismatch record that `stored` holds, or None for none. A record that cannot be read still blocks
    every way to `on`, so it reads as an unreadable record, never as none."""
    if stored is None:
        return None
    try:
        record = json.loads(stored)
    except ValueError:
        record = None
    return record if isinstance(record, dict) else {"unreadable": True}


def _write_record(root: Path, record: dict) -> None:
    from .vault_store import projector, read

    def work(writer) -> None:
        # The vault store's own `store_meta` key, which no revision tracks, like the unowned sweep's record.
        with writer.handle.transaction(collection_free=True) as tx:
            tx.execute(
                "INSERT INTO store_meta(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (read.LISTING_MISMATCH, json.dumps(record, sort_keys=True)),
            )

    projector.store_thread_runner(root, operation="listing_cache_mismatch")(work)


def _clear_record(root: Path, stored: str | None) -> bool:
    """Remove the mismatch record only if it still holds what this process read, so a newer one stays."""
    from .vault_store import projector, read

    removed = []

    def work(writer) -> None:
        with writer.handle.transaction(collection_free=True) as tx:
            cursor = tx.execute(
                "DELETE FROM store_meta WHERE key = ? AND value = ?", (read.LISTING_MISMATCH, stored)
            )
            removed.append(cursor.rowcount == 1)

    projector.store_thread_runner(root, operation="listing_cache_mismatch")(work)
    return bool(removed and removed[0])


def _cross_process_key() -> list:
    """What a child's report must match: the ownership key's parts that a fresh interpreter reproduces, and the
    release, which fixes the parts that it cannot."""
    from . import __version__
    from .vault_store import ownership

    return [ownership.portable_ownership_key(), __version__]


#: The child's whole program: the comparing read lives in `child_report`, which the child prints as JSON.
_CHILD = "import sys; from evermatter import listing_cache; listing_cache.child_main(sys.argv[1])"


def _child_comparison(guard: _Guard) -> None:
    """A comparing read in a child process (design D3), so the server process runs no reconcile walk. It runs on
    its own thread, and hands its report to the guard's background thread."""
    report = None
    try:
        done = subprocess.run(
            [sys.executable, "-P", "-c", _CHILD, os.fspath(guard.root)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=max(60.0, _interval_seconds()), check=False,
        )
        lines = done.stdout.strip().splitlines()
        if done.returncode == 0 and lines:
            report = json.loads(lines[-1])
        else:
            log.warning("listing cache: the comparing read ended with code %s", done.returncode)
    except (OSError, subprocess.SubprocessError, ValueError):
        log.warning("listing cache: the comparing read failed", exc_info=True)
    finally:
        with _LOCK:
            guard.child_running = False
            guard.child_ended_at = time.monotonic()
            if report is None:
                guard.child = {"ended_at": time.time(), "outcome": "failed"}
            _CHILDREN.discard(threading.current_thread())
    if report is not None:
        _background(compare_report, guard, report)


def compare_report(guard: _Guard, report: dict) -> None:
    """Compare a child's comparing read with the held entries. A report under another layout or release is
    discarded."""
    from . import kbdir
    from .vault_store import ownership

    outcome = _compared_report(guard, report, ownership._ownership_key(kbdir.bound()))
    with _LOCK:
        guard.child = {"ended_at": time.time(), "outcome": outcome}


def _compared_report(guard: _Guard, report: dict, current: tuple) -> str:
    if report.get("ownership") != _cross_process_key():
        return "another layout or release"
    racy_after = time.time_ns() - _CENSUS_RACY_NS
    key = _key(os.fspath(guard.root))
    for rel, first, last, digest in report["folders"]:
        with _LOCK:
            held = _CORPUS.get(key, _VaultEntries()).folders.get(rel)
        if held is not None and held.ownership != current:
            continue
        if _mismatched(held, tuple(first), tuple(last), bytes.fromhex(digest), racy_after):
            _mismatch_found(guard, rel, last[0])
            return "mismatch"
    if not report.get("whole"):
        return "not whole"
    _whole_compared(guard)
    return "no mismatch"


def child_report(vault_root: Path) -> dict:
    """List every owned folder, each between two stats, and report its digest with the cross-process key.

    The child holds no cache and writes no state.
    """
    from . import layout
    from .vault_store import ownership

    root = Path(vault_root)
    layout.bind(root)
    folders: list[list] = []
    unread: list[str] = []

    def collect(directory: str, rel: str, before: os.stat_result, items: list, anchor: bool = False) -> None:
        try:
            after = os.stat(directory) if anchor else os.lstat(directory)
        except OSError:
            unread.append(rel)
            return
        folders.append(
            [rel, list(_stamp_of(before)), list(_stamp_of(after)), name_digest([item.name for item in items]).hex()]
        )

    def skipped(item: ownership.Skipped) -> None:
        if item.reason is ownership.SkipReason.UNREADABLE:
            unread.append(item.rel)

    for _owned in ownership.iter_owned(root, on_skip=skipped, on_listing=collect):
        pass
    return {"ownership": _cross_process_key(), "folders": folders, "whole": not unread}


def child_main(vault_root: str) -> None:
    print(json.dumps(child_report(Path(vault_root))))


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")


_UNKNOWN = "unknown"
#: What a process that serves no corpus read says of its own reads.
_NO_CACHE = "This process's reads take no listing cache. Each server process reports its own cache state."
#: What a server process says of its hits and misses while no read takes the cache.
_NOT_COUNTED = "not counted: no read takes the listing cache in this release"


def status(vault_root: Path, record: dict | str | None) -> dict:
    """This process's listing cache for the vault, read at the call, and the vault's mismatch record (design D4).

    `record` is the mismatch record that the caller read from the store: a dict, None when none exists, or
    "unknown". A server process reports its own in-memory values, each "unknown" before its first
    measurement; any other process says that its own reads take no cache.
    """
    now = time.time()
    shown = "none" if record is None else record
    guard = _guard(vault_root)
    if guard is None:
        return {"process": _NO_CACHE, "mismatch_record": shown, "as_of": _iso(now)}
    with _LOCK:
        entries = _CORPUS.get(_key(os.fspath(guard.root)))
        held = None if entries is None else (len(entries.folders), entries.size - len(entries.folders))
        cap_at = None if entries is None else entries.cap_reached_at
        whole = None if guard.whole_at is None else {"at": _iso(guard.whole_at), "outcome": guard.whole_outcome}
        if guard.lease_until is not None:
            until = time.time() + guard.lease_until - time.monotonic()
            lease: dict | str = {"until": _iso(until), "holds": _lease_holds(guard)}
        else:
            lease = _UNKNOWN if whole is None else "none"
        child = None if guard.child is None else {"ended_at": _iso(guard.child["ended_at"]), "outcome": guard.child["outcome"]}
        reads, pending = guard.corpus_reads, guard.pending_record
    return {
        "process": "server",
        "state": guard.state.value,
        "reason": guard.reason,
        "state_changed_at": _iso(guard.changed_at),
        # This release fills and compares the cache from sweeps and comparing children; no read takes it.
        "serves_corpus_reads": False,
        "probe": guard.probe or _UNKNOWN,
        "last_whole_comparison": whole or _UNKNOWN,
        "last_comparing_child": child or _UNKNOWN,
        "lease": lease,
        "folders_held": _UNKNOWN if held is None else held[0],
        "entries_held": _UNKNOWN if held is None else held[1],
        "cap": _UNKNOWN if entries is None else (
            {"state": "cap reached", "limit": _max_entries(), "reached_at": _iso(cap_at)}
            if cap_at is not None else {"state": "not reached", "limit": _max_entries()}
        ),
        "corpus_reads": reads,
        "hits": _NOT_COUNTED,
        "misses": _NOT_COUNTED,
        "mismatch_record": shown,
        "pending_mismatch_record": "none" if pending is None else pending,
        "as_of": _iso(now),
    }


def clear() -> None:
    """Forget every guard and corpus entry of this process, for a test that rebuilds a vault in place."""
    with _LOCK:
        _GUARDS.clear()
        _CORPUS.clear()
    _key.cache_clear()
