"""The collection member of an export: a snapshot of the live store, checked against the vault's copy.

Every export writes one member at the vault copy's path (``replica.replica_path``). The member is a snapshot of
the live collection store taken under the export's quiescence, so a committed write that no publication has
copied yet still travels, and an export never publishes the copy (OpenSpec make-vault-store-canonical, D17).

The copy can hold rows that the live store lacks: writes that another state root published, on this machine or on
the machine the vault moved from, or rows newer than a restored state root. The export reads the copy's head from
its ``store_meta`` before the snapshot and refuses unless the live store holds that head. It reads the head again
afterwards, because another state root may have published, or a sync delivered a newer copy, in between. A
store-mode export's hand-back publishes the snapshot's own head, which is no change. Last, the member passes
the check that a restore runs on it, so no export reports an archive that a restore refuses.
"""

from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from . import authority, chain, connection, replica, schema, snapshot, takeover

#: The live store holds fewer rows than the vault's copy, or another store's rows.
BEHIND_COPY = "COLLECTION_STORE_BEHIND_COPY"
#: The live store records a divergence, which a restore refuses (the importer's own code).
DIVERGED = takeover.DIVERGED
#: A restore's check refuses the member for its structure (the code that snapshot validation uses).
SNAPSHOT_INVALID = "COLLECTION_SNAPSHOT_INVALID"
#: The vault's copy is there but cannot be read, so its head is unknown.
COPY_UNREADABLE = "COLLECTION_STORE_COPY_UNREADABLE"
#: The vault's copy moved past the snapshot while the export took it (the code that every export uses for a source that moved).
SOURCE_CHANGED = "SOURCE_CHANGED_DURING_EXPORT"
#: A cooperative bound on the snapshot, which costs a publication's work (one pass over the collection rows).
SNAPSHOT_SECONDS = 300.0

#: A remedy for each cause: which cause holds is a fact about the person's hosts that this host cannot see.
BEHIND_COPY_REASON = (
    "this host's collection store lacks rows that the vault's collection copy holds, and an export from it would "
    "drop them. If another host wrote them, export on the host that holds the writer lease: its store holds them. "
    "If this host's state came from a backup older than the copy, start Evermatter on this host, then export again. "
    "The start takes the copy's rows in, or reports a divergence. Adopt-local resolves that divergence: it continues "
    "from this host's store and keeps the copy as evidence, which its reconcile step holds as corrections.")
DIVERGED_REASON = (
    "this host's collection store records a divergence from the vault's collection copy, so a restore of this "
    "export would refuse the store. Resolve it with adopt-local, which continues from this host's store past the "
    "other copy: preview it with `inspect_memory` operation `maintenance.adopt_local`, apply it with "
    "`manage_memory`, then export again.")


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
    root = Path(vault_root).resolve()
    # lexists, not is_file: anything at the copy's path that is not a readable copy may be one still arriving.
    if not os.path.lexists(replica.replica_path(root)):
        return None
    try:
        found = replica.read_copy_meta(root, (schema.META_STORE_ID, schema.META_COMMIT_SEQ, schema.META_STORE_HEAD_HASH))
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
                raise MemberRefused(BEHIND_COPY, BEHIND_COPY_REASON)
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
    """Refuse unless the vault's copy is still the snapshot's head or one of its ancestors, and a restore accepts the member.

    Call it on the member as the archive carries it, after any proof is written into it.
    """
    after = copy_head(vault_root)
    if after is None:
        if staged.copy is not None:
            raise MemberRefused(SOURCE_CHANGED, "the vault's collection copy disappeared during the export")
    else:
        with closing(sqlite3.connect(f"{staged.path.as_uri()}?mode=ro", uri=True)) as reader:
            if not _holds(reader, after):
                raise MemberRefused(
                    SOURCE_CHANGED, "another host published the vault's collection copy past the export's snapshot. "
                    "Export on the host that holds the writer lease: its store holds the newer rows.")
    _require_restorable(vault_root, staged)


def _require_restorable(vault_root: Path, staged: Staged) -> None:
    """Refuse with the importer's own code unless the importer's own check accepts the member.

    The check is ``vault_portability.checked_collection_replica``, which ``prepare_restore`` and the operator's
    file-mode export run too, so no second rule here can drift from what a restore accepts.
    """
    # Imported here, as in owner.adopt_replica_preview: vault_portability reaches this package when it loads.
    from .. import structured_collections as collections
    from .. import vault_portability

    root = Path(vault_root).resolve()
    try:
        with vault_portability.checked_collection_replica(root, source_path=staged.path):
            pass
    except connection.CollectionStoreError as error:
        if error.code == takeover.DIVERGED:
            raise MemberRefused(DIVERGED, DIVERGED_REASON) from error
        raise MemberRefused(error.code, f"a restore would refuse this host's collection store: {error.reason}") from error
    except vault_portability.PortabilityError as error:
        raise MemberRefused(SNAPSHOT_INVALID, f"a restore would refuse this host's collection store: {error.reason}") from error
    except (chain.StoreChainError, collections.CollectionError, sqlite3.Error, ValueError) as error:
        raise MemberRefused(
            SNAPSHOT_INVALID, f"a restore would refuse this host's collection store ({type(error).__name__})") from error
