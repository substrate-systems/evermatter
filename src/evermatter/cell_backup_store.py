"""Check the databases of a stopped cell or a frozen clone before accepting its backup or restore."""

from __future__ import annotations

import os
import stat
from contextlib import closing
from pathlib import Path


class IncompleteStore(ValueError):
    """The Job must not publish the snapshot or start the restored volume."""


def members(root: Path, vault: Path) -> dict[str, int]:
    """Use the final vault identity even when the host tree is staged on another mount."""
    if os.environ.get("EVERMATTER_CLOUD_STORE_BACKUP_CHECKS") != "1":
        return {}
    from . import cell_lease, machine_paths, state_migration, state_paths
    from .collection_store import connection, derived_rows, schema
    from .vault_store import mode, readonly

    home = root / "host"
    base = home / ".local/state"
    directory = base / machine_paths.name_for(base, home) / "state" / state_paths.vault_state_key(vault)
    if directory.resolve() != root.resolve() / directory.relative_to(root):
        raise IncompleteStore
    manifest = directory / state_migration.MANIFEST_NAME
    store = directory / connection.STORE_FILENAME
    coordinator = directory / cell_lease.DATABASE_NAME
    derived = directory / derived_rows.FILENAME
    if manifest.is_symlink() or store.is_symlink():
        raise IncompleteStore
    recorded = state_migration._load_manifest(directory, vault_root=vault)
    expects_store = recorded is not None and state_migration.VAULT_STORE_COMPATIBILITY_ID in recorded["descriptors"]
    active = False
    if store.is_file():
        with readonly.clone_reads():
            reader, version = readonly.open_reader(store)
            with closing(reader):
                if version >= schema.VAULT_STORE_SCHEMA_VERSION:
                    row = reader.execute("SELECT mode FROM store_mode WHERE id = 1").fetchone()
                    active = row is not None and row[0] == mode.STORE_MODE
    if active != expects_store:
        raise IncompleteStore
    if not active:
        return {}

    required = {str(manifest): manifest.stat().st_size}
    for path in (store, coordinator, derived):
        if path == derived and not path.exists():
            continue  # Derived rows can rebuild from the import log.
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


def check_restore(root: Path, vault: Path) -> None:
    try:
        members(root, vault)
    except Exception as error:  # noqa: BLE001 - a missing or unreadable store must leave the restore held
        raise IncompleteStore from error
