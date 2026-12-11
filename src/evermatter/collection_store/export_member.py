"""The collection member of an export: a snapshot of the live store, checked against the vault's copy.

Every export writes one member at the vault copy's path (``replica.replica_path``). The member is a snapshot of
the live collection store taken under the export's quiescence, so a committed write that no publication has
copied yet still travels, and an export never publishes the copy (OpenSpec make-vault-store-canonical, D17).

The copy can hold rows that the live store lacks: another host's acknowledged writes under a multi-host lease,
or rows newer than a restored state root. The export reads the copy's head from its ``store_meta`` before the
snapshot and refuses unless the live store holds that head. It reads the head again afterwards, because another
host may have published in between. A store-mode export's hand-back publishes the snapshot's own head, which
is no change.
"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from . import authority, chain, connection, replica, schema, snapshot

#: The live store holds fewer rows than the vault's copy, or another store's rows.
BEHIND_COPY = "COLLECTION_STORE_BEHIND_COPY"
#: The vault's copy is there but cannot be read, so its head is unknown.
COPY_UNREADABLE = "COLLECTION_STORE_COPY_UNREADABLE"
#: The vault's copy moved past the snapshot while the export took it (the code that every export uses for a source that moved).
SOURCE_CHANGED = "SOURCE_CHANGED_DURING_EXPORT"
#: A cooperative bound on the snapshot, which costs a publication's work (one pass over the collection rows).
SNAPSHOT_SECONDS = 300.0


class MemberRefused(connection.CollectionStoreError):
    """The export's collection member cannot be taken; the code and reason name what the caller changes."""


@dataclass(frozen=True, slots=True)
class Head:
    """The head that a store records in its ``store_meta``."""

    store_id: str
    commit_seq: int
    head_hash: str | None


@dataclass(frozen=True, slots=True)
class Staged:
    """The snapshot in the export's scratch, its head, and the vault copy's head before the snapshot (None: no copy)."""

    path: Path
    head: Head
    copy: Head | None


def routes_live_store(vault_root: Path) -> bool:
    """Whether a file-mode vault routes collections to a live store on this host.

    A store that the vault's marker no longer routes to holds rows that already left it (a collections export
    retires them into files), and snapshotting it would put a store into the archive that the vault does not use.
    """
    root = Path(vault_root).resolve()
    return connection.store_path(root).exists() and authority.read_marker(root) is not None


def copy_head(vault_root: Path) -> Head | None:
    """The head of the vault's copy, or None when the vault holds no copy; a copy that cannot be read refuses."""
    path = replica.replica_path(Path(vault_root).resolve())
    if not os.path.lexists(path):
        return None
    try:
        # store_meta is a generic key and value table at every schema, so a copy of an older schema reads too.
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True,
                                     timeout=connection.BUSY_TIMEOUT_MS / 1000)) as reader:
            found = dict(reader.execute(
                "SELECT key, value FROM store_meta WHERE key IN (?, ?, ?)",
                (schema.META_STORE_ID, schema.META_COMMIT_SEQ, schema.META_STORE_HEAD_HASH)))
        return Head(found[schema.META_STORE_ID], int(found[schema.META_COMMIT_SEQ]),
                    found.get(schema.META_STORE_HEAD_HASH))
    except (sqlite3.Error, OSError, KeyError, ValueError) as error:
        raise MemberRefused(
            COPY_UNREADABLE,
            f"the vault's collection copy cannot be read ({type(error).__name__}). A sync may still be delivering "
            "it: wait until the sync finishes, then export again.") from error


def _holds(reader: sqlite3.Connection, copy: Head) -> bool:
    """Whether the store behind ``reader`` is the copy's store at the copy's head or past it."""
    store_id = reader.execute("SELECT value FROM store_meta WHERE key = ?", (schema.META_STORE_ID,)).fetchone()
    if store_id is None or store_id[0] != copy.store_id:
        return False
    # Every head of a store descends from its genesis, which no txns row carries.
    if copy.commit_seq == 0:
        return True
    # nosemgrep: ep-word-membership -- chain.head_relation returns these closed relation tokens.
    return chain.head_relation(reader, copy.commit_seq, copy.head_hash) in ("same", "ancestor")


def stage(vault_root: Path, directory: Path, *, seconds: float = SNAPSHOT_SECONDS) -> Staged:
    """Snapshot the live store into ``directory`` if it holds every row of the vault's copy.

    ``directory`` is the export's private scratch, which the caller removes. Call this under the export's
    quiescence, and in a store-mode export inside the drain's hold.
    """
    root = Path(vault_root).resolve()
    before = copy_head(root)
    if before is not None:
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            reader.execute("BEGIN")
            if not _holds(reader, before):
                raise MemberRefused(
                    BEHIND_COPY,
                    "this host's collection store is behind the vault's collection copy, which holds rows that the "
                    "store lacks (another host wrote them, or the state came from an older backup). Start the "
                    "service on the host that holds the writer lease, wait until it publishes, then export again.")
    try:
        # cleanup=False: the caller owns the scratch, and the proof is written into the file after this returns.
        with snapshot.staged_collection_snapshot(
            root, directory=directory, deadline=time.monotonic() + seconds, cleanup=False,
        ) as artifact:
            return Staged(artifact.path, Head(artifact.store_id, artifact.commit_seq, artifact.head_hash), before)
    except TimeoutError as error:
        raise MemberRefused(
            "COLLECTION_SNAPSHOT_DEADLINE", "the collection store took too long to copy for the export; "
            "export again when the host is less busy.") from error


def confirm(vault_root: Path, staged: Staged) -> None:
    """Refuse unless the vault's copy is still the snapshot's head or one of its ancestors."""
    after = copy_head(vault_root)
    if after is None:
        if staged.copy is None:
            return
        raise MemberRefused(SOURCE_CHANGED, "the vault's collection copy disappeared during the export")
    with closing(sqlite3.connect(f"{staged.path.as_uri()}?mode=ro", uri=True)) as reader:
        if not _holds(reader, after):
            raise MemberRefused(
                SOURCE_CHANGED, "another host published the vault's collection copy past the export's snapshot. "
                "Start the service on the host that holds the writer lease, then export again.")
