"""Open a renamed or moved vault folder with the state it had at its old path (OpenSpec design D15).

A vault's machine-local state lies in a directory whose name is a hash of the folder's path, so a folder that a person
renames has none. A vault on files builds its state again. A store holds pages, so its state directory follows the
folder instead, and only for a vault that brought its own coordinator (``embedded_lease``): its lease database records
the folder that it was last opened in, and no other process grants its lease.

A copy is not a move. While the old folder still holds the vault, or anything about the move is unclear, this changes
nothing and the start refuses as before. When the old folder is gone, a copy from an earlier day would look moved, and
its old files would replace newer pages as if a person had just edited them. The store's audit trail knows the hash of
every earlier version, so a folder that holds one is refused too. A person's own edits after a rename have hashes that
the trail does not know, and they come in as always.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from .. import embedded_lease, state_migration, state_paths
from .. import vault as vault_module
from ..collection_store import connection, schema
from . import marker, mode, ownership

log = logging.getLogger(__name__)

#: How long a start waits for another start that moves the same state directory.
_LOCK_SECONDS = 30.0

#: Each earlier version of a page: bytes that the store recorded at a path and that are not what its file should hold now.
#: A path with a queued write or move is left out, because a kill can leave its file behind the store.
_EARLIER_VERSIONS = """
    SELECT DISTINCT a.path, a.sha256 FROM store_audit a
    LEFT JOIN store_pages p ON p.path = a.path
    LEFT JOIN store_manifest m ON m.path = a.path
    LEFT JOIN store_held h ON h.path = a.path
    WHERE a.path IS NOT NULL AND a.sha256 IS NOT NULL
      AND a.sha256 IS NOT p.sha256 AND a.sha256 IS NOT m.sha256 AND a.sha256 IS NOT h.sha256
      AND NOT EXISTS (SELECT 1 FROM store_projection_queue q WHERE a.path IN (q.path, q.from_path))
    ORDER BY a.path
"""


def take_over(vault_root: Path) -> bool:
    """Move the state directory of this renamed vault to the folder's new path; whether the vault has it now.

    It needs all of these: the folder's replica names one store, exactly one state directory of this machine holds
    that store and its claim, the folder that the directory was made for no longer holds this vault, no process holds
    its lease, and the store is whole. A kill leaves the directory at its old or its new path, and the next start
    finishes from either.
    """
    root = state_paths.resolved_vault_path(vault_root)
    if not embedded_lease.local_install() or connection.store_path(root).is_file():
        return False
    found = marker.read_replica(root)
    if not found.readable or found.store_id is None or not found.order.known:
        return False
    held = [directory for directory in _state_directories() if _holds(directory, found)]
    if len(held) != 1:
        return False
    source, target = held[0], state_paths.vault_state_dir(root)
    try:
        own = embedded_lease.own_vault(source / embedded_lease.DATABASE_NAME)
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        own = None
    if own is None or (own.folder != root and _still_there(own.folder, found)):
        return False
    try:
        with state_migration._migration_lock(source, timeout_seconds=_LOCK_SECONDS):
            if source.is_dir():
                _move(source, target, root, found, own.folder)
    except FileNotFoundError:
        pass  # another start moved it between the search and the lock
    return connection.store_path(root).is_file()


def _state_directories() -> Iterator[Path]:
    try:
        with os.scandir(state_paths.state_store_root()) as entries:
            found = sorted(entry.path for entry in entries if entry.is_dir(follow_symlinks=False))
    except OSError:
        return
    yield from (Path(path) for path in found if (Path(path) / connection.STORE_FILENAME).is_file())


def _holds(directory: Path, found: marker.Replica) -> bool:
    """Whether ``directory`` holds the store that the folder's replica came from, and its claim where that says store."""
    try:
        with closing(connection.open_head_reader(directory / connection.STORE_FILENAME)) as reader:
            store_id = reader.execute(
                "SELECT value FROM store_meta WHERE key = ?", (schema.META_STORE_ID,)).fetchone()
            here = marker.standing(marker.read_meta(reader))
    except (connection.CollectionStoreError, sqlite3.Error, OSError):
        return False
    if store_id != (found.store_id,):
        return False
    if found.state != marker.STORE:
        return here.order.known and not here.order.bit
    decision = found.order.decision
    return here.holds and decision is not None and decision.id == here.claim


def _still_there(folder: Path, found: marker.Replica) -> bool:
    """Whether ``folder`` still holds this vault, or may: only a folder without it proves that the vault moved."""
    there = marker.read_replica(folder)
    if there.state == marker.ABSENT:
        return vault_module.holds_schema(folder)
    return there.store_id in (None, found.store_id)


def _move(source: Path, target: Path, root: Path, found: marker.Replica, last: Path) -> None:
    """With the source's lock held: rebind the state directory to ``root`` and rename it to the new path."""
    database = source / embedded_lease.DATABASE_NAME
    fences = embedded_lease.fenced_vaults(database)
    with closing(sqlite3.connect(database, isolation_level=None, timeout=5)) as leases:
        # Nobody is granted the lease while this transaction is open.
        leases.execute("BEGIN IMMEDIATE")
        if leases.execute("SELECT 1 FROM leases WHERE holder IS NOT NULL AND expires_at > ?",
                          (time.time(),)).fetchone() is not None:
            raise in_use()
        if len(fences) != 1 or not _whole(source, found) or not _discard_fresh(target):
            return
        if found.state == marker.STORE and (older := _earlier_pages(source, root)):
            raise older_copy(older, last, source, found.order)
        manifest = state_migration._load_manifest(source)
        if manifest is None:
            return
        manifest["vault_identity"] = state_paths.vault_state_key(root)
        state_migration._write_manifest(source, manifest)
        os.rename(source, target)
        state_migration._fsync_directory(target.parent)
        leases.execute("ROLLBACK")
    mode.forget_read_mode(root)
    log.info("The vault's folder has a new name or place on this computer, so its saved state moved with it.")


def _whole(source: Path, found: marker.Replica) -> bool:
    """Whether the store in ``source`` reads without damage and is the one that its lease database fences."""
    try:
        with closing(sqlite3.connect(f"{(source / connection.STORE_FILENAME).as_uri()}?mode=ro", uri=True)) as store:
            if store.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                return False
        with closing(sqlite3.connect(
                f"{(source / embedded_lease.DATABASE_NAME).as_uri()}?mode=ro", uri=True)) as leases:
            return leases.execute("SELECT store_id FROM lease_collection_store_fences").fetchall() == [(found.store_id,)]
    except sqlite3.Error:
        return False


def _earlier_pages(source: Path, root: Path) -> int:
    """How many pages in the folder ``root`` hold an earlier version than the store in ``source`` saved last."""
    earlier: dict[str, set[str]] = {}
    with closing(sqlite3.connect(f"{(source / connection.STORE_FILENAME).as_uri()}?mode=ro", uri=True)) as store:
        for path, sha256 in store.execute(_EARLIER_VERSIONS):
            if ownership.classify(path) is ownership.Ownership.PAGE:
                earlier.setdefault(path, set()).add(sha256)
    found = 0
    for path, hashes in earlier.items():
        try:
            found += hashlib.sha256((root / path).read_bytes()).hexdigest() in hashes
        except (FileNotFoundError, NotADirectoryError):
            continue
    return found


def _discard_fresh(target: Path) -> bool:
    """Remove the empty state that a refused start made at the new path; False when anything else is there."""
    try:
        names = os.listdir(target)
    except FileNotFoundError:
        return True
    fresh = {state_migration.MANIFEST_NAME, state_migration._LOCK_NAME}
    if not all(name in fresh or name.startswith(f".{state_migration.MANIFEST_NAME}.") for name in names):
        return False
    for name in names:
        (target / name).unlink(missing_ok=True)
    target.rmdir()
    return True


def in_use() -> connection.CollectionStoreError:
    """The refusal of a renamed folder whose vault another process still has open under the old name."""
    from .availability import STORE_ELSEWHERE

    return connection.CollectionStoreError(
        STORE_ELSEWHERE,
        "This vault's folder has a new name or place, and another Evermatter window or service still has the vault open "
        "under the old one. Close it, or wait ten seconds if it has just ended, then try again.")


def older_copy(pages: int, last: Path, state: Path, order: marker.Order) -> connection.CollectionStoreError:
    """The refusal of a folder from an earlier day, while ``last``, where the vault was last open, no longer holds it."""
    from .availability import STORE_ELSEWHERE

    claim = marker.LEGACY_CLAIM if order.decision is None else order.decision.id
    return connection.CollectionStoreError(
        STORE_ELSEWHERE,
        f"This folder is an older copy of the vault: {pages} of its pages hold an earlier version than the one saved "
        f"last. Nothing was changed. The vault was last open in {last}, which does not hold it now. Connect the disk "
        "that the folder is on, or bring the folder back from the trash or from a newer backup, and open the vault "
        f"there. Until then the newest pages stay saved in {state}. To go on with this older copy instead, without the "
        f"newer pages, run `evermatter store-mode release --apply --claim {claim} --why REASON`.")
