"""Check the databases of a stopped cell or a frozen clone before accepting its backup or restore."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path


class IncompleteStore(ValueError):
    """The Job must not publish the snapshot or start the restored volume."""


def _published(vault: Path) -> dict[str, str]:
    """The marker in the vault's replica of the store; empty with no replica.

    Nothing writes the volume here and a publication replaces the file whole, so ``immutable`` reads it exactly.
    """
    from .collection_store import replica
    from .vault_store import marker

    path = replica.replica_path(vault)
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?immutable=1", uri=True)) as copy:
        return marker.read_meta(copy)


def _files_own_the_pages(vault: Path, held: dict[str, str], *, recorded: bool, present: bool) -> bool:
    """Whether a volume without a store-mode row really is in file mode, and has not lost its store or its log.

    ``held`` is the marker in the volume's own store. ``recorded`` says that the manifest names the vault store, as
    after a conversion that was killed before its commit. The replica in the vault is the second witness, because a
    conversion publishes its claim there before it commits a page. The store's log holds the claim and the pages
    together until the store first closes, so a store that lost its log does not hold the published claim.
    """
    from .vault_store import marker

    if recorded and not present:
        return False
    try:
        claim = marker.order(_published(vault))
    except (sqlite3.Error, OSError):
        # A damaged copy alone says nothing about a vault on files, but it cannot excuse a missing store.
        return present and not recorded
    if not claim.bit:
        return True
    here = marker.standing(held)
    if claim.known and here.order.known and here.order.n > claim.n:
        return True  # This store left store mode after that claim.
    return recorded and claim.decision is not None and claim.decision.id == here.claim


def members(root: Path, vault: Path) -> dict[str, int]:
    """The files that a complete snapshot of this volume must hold; empty for a vault whose pages and collections are files.

    Use the final vault identity even when the host tree is staged on another mount.
    """
    if os.environ.get("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS") != "1":
        return {}
    from . import embedded_lease, machine_paths, state_migration, state_paths
    from .collection_store import connection, derived_rows, schema
    from .vault_store import marker, mode, readonly

    home = root / "host"
    base = home / ".local/state"
    directory = base / machine_paths.name_for(base, home) / "state" / state_paths.vault_state_key(vault)
    if directory.resolve() != root.resolve() / directory.relative_to(root):
        raise IncompleteStore
    manifest = directory / state_migration.MANIFEST_NAME
    store = directory / connection.STORE_FILENAME
    coordinator = directory / embedded_lease.DATABASE_NAME
    derived = directory / derived_rows.FILENAME
    if manifest.is_symlink() or store.is_symlink():
        raise IncompleteStore
    recorded = state_migration._load_manifest(directory, vault_root=vault)
    expects_store = recorded is not None and state_migration.VAULT_STORE_COMPATIBILITY_ID in recorded["descriptors"]
    active = False
    held: dict[str, str] = {}
    if store.is_file():
        with readonly.clone_reads():
            reader, version = readonly.open_reader(store)
            with closing(reader):
                held = marker.read_meta(reader)
                if version >= schema.VAULT_STORE_SCHEMA_VERSION:
                    row = reader.execute("SELECT mode FROM store_mode WHERE id = 1").fetchone()
                    active = row is not None and row[0] == mode.STORE_MODE
    if active and not expects_store:
        raise IncompleteStore
    # A cell on files may already keep its collections in this store, with rows that no file holds.
    routed = recorded is not None and bool(
        state_migration._COLLECTION_STORE_COMPATIBILITY_IDS.intersection(recorded["descriptors"]))
    if routed and not store.is_file():
        raise IncompleteStore
    if not active and not _files_own_the_pages(root / "vault", held, recorded=expects_store, present=store.is_file()):
        raise IncompleteStore
    if not (expects_store or routed):
        return {}

    required = {str(manifest): manifest.stat().st_size}
    for path in (store, coordinator, derived):
        if path == derived and not path.exists():
            continue  # Derived rows can rebuild from the import log.
        if path == coordinator and not expects_store and not path.exists():
            continue  # A cell on files can take its leases from another coordinator.
        if not path.is_symlink() and not path.exists():
            raise IncompleteStore
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or not info.st_size:
            raise IncompleteStore
        required[str(path)] = info.st_size
        wal = path.with_name(path.name + "-wal")
        if wal.exists() and wal.lstat().st_size:
            if wal.is_symlink():
                raise IncompleteStore
            required[str(wal)] = wal.stat().st_size
    return required


def damaged(required: dict[str, int]) -> bool:
    """Whether a page of the store or its coordinator is broken, by ``quick_check`` over all of both files.

    ``required`` is the answer of ``members``. The volume can be mounted read-only, where a database with a log and
    no ``-shm`` does not open. The coordinator is small, so a private copy of it and its log is read instead.
    A word index that disagrees with its text is no damage: the cell serves with it and can rebuild it.
    """
    from . import embedded_lease
    from .collection_store import connection
    from .vault_store import readonly

    def sound(database: sqlite3.Connection) -> bool:
        # A broken page is named by its tree and number; only the check of a full-text index names FTS5.
        return all(fault == "ok" or "fts5" in fault.lower() for (fault,) in database.execute("PRAGMA quick_check"))

    try:
        for path in map(Path, required):
            if path.name == connection.STORE_FILENAME:
                with readonly.clone_reads():
                    reader, _version = readonly.open_reader(path)
                    with closing(reader):
                        if not sound(reader):
                            return True
            elif path.name == embedded_lease.DATABASE_NAME:
                with tempfile.TemporaryDirectory() as scratch:
                    for source in (path, path.with_name(path.name + "-wal")):
                        if source.exists():
                            shutil.copyfile(source, Path(scratch) / source.name)
                    with closing(sqlite3.connect(Path(scratch) / path.name)) as copy:
                        if not sound(copy):
                            return True
    except (sqlite3.Error, connection.CollectionStoreError):
        return True
    return False


def check_restore(root: Path, vault: Path, *, own_clone: bool = False) -> None:
    """Refuse a copy that lacks a part of the store, or that has a broken page.

    ``own_clone`` is the frozen volume of the attempt that goes back. The cell served with its pages as they are, and
    no copy is newer, so only a missing part or a store that cannot be read refuses it.
    """
    try:
        required = members(root, vault)
        broken = not own_clone and damaged(required)
    except Exception as error:  # noqa: BLE001 - a missing or unreadable store must leave the restore held
        raise IncompleteStore from error
    if broken:
        raise IncompleteStore
