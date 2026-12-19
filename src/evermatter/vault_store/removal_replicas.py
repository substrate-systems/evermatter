"""The copies of a removed original in media stores (OpenSpec remove-saved-source, D4).

The commit lists each copy that the removed pages named (``copies``). Once no upload of the original runs, the list
also takes what a stopped upload left, and becomes ``versions``: the store, the object and the bytes' digest. An object
name is random, so a store deletes whole objects. Only filings of the same bytes can share one. The store's own table of
originals names those filings, and their pages say whether one lists the object, under the vault boundary that a
publication also holds.
"""

from __future__ import annotations

import json
import time
from contextlib import closing
from typing import TYPE_CHECKING, Any

from .. import held_fs, originals
from . import projector
from .removal_work import Task, Unfinished

if TYPE_CHECKING:
    from pathlib import Path

    from ..collection_store.writer import CollectionWriter
    from ..media_jobs import MediaJobStore
    from .removal import Marker

#: How long one check waits for a store that may be away. It runs outside the vault boundary.
PROBE_SECONDS = 2.0

#: Why a copy stays, for the reply: the store has no delete, its own collection deletes the copy, or the owner's choice.
NO_DELETE, COLLECTED, GIVEN_UP = "no_delete", "collected", "given_up"


def copies_named(fields: dict[str, Any], confirmed: dict[str, str]) -> list[list[str]]:
    """The copies that a removed page lists for an original of the confirmed set, as the marker keeps them."""
    digest = confirmed.get(originals.bound_path(fields) or "")
    if digest is None:
        return []
    return [[copy.store, copy.object, digest] for copy in _listed(fields)]


def _listed(fields: dict[str, Any]) -> tuple[originals.StoredObject, ...]:
    first = originals.stored_reference(fields.get("stored_object"))
    return ((first,) if first else ()) + originals.replica_references(fields.get(originals.REPLICAS))


def replicas(task: Task) -> None:
    """Delete each copy from its store. One in a store that is away waits, and needs no name of the Source."""
    from .. import media_store

    if "copies" in task.marker.work:
        task.store(lambda writer: _settle(task, writer))
    away: dict[str, None] = {}
    for copy in list(task.marker.work["versions"]):
        store, name, digest = copy
        if store in away:
            continue
        if media_store.store_reachable(task.root, store, time.monotonic() + PROBE_SECONDS) is False:
            away[store] = None
            continue
        try:
            kept = _delete(task, store, name, digest)
        except (media_store.MediaStoreError, held_fs.HeldFsError, OSError):
            away[store] = None
        else:
            task.update(lambda work, copy=copy, kept=kept: _settled(work, copy, kept))
        if task.stopped():
            raise Unfinished("the service stopped")
    if away:
        raise Unfinished(f"the media store {', '.join(away)} does not answer")


def _ledger(root: Path) -> MediaJobStore | None:
    from ..media_jobs import MediaJobStore

    ledger = MediaJobStore(root, create=False)
    return ledger if ledger.path.is_file() else None


def _settle(task: Task, writer: CollectionWriter) -> None:
    """Wait for an upload that runs, note the copies that only the ledger knows, and retire the original's own rows.

    An upload pins its original first and takes the boundary before it sends a byte, so after the commit none can start.
    """
    from ..media_jobs import holder_alive

    held = dict(task.originals)
    found = [tuple(copy) for copy in task.marker.work["copies"]]
    ledger = _ledger(task.root)
    if ledger is not None:
        config = originals.configuration(task.root)
        serving = originals.store_entry(config) if config is not None else None
        with task.read() as reader:
            free = task.binds(reader)["free"]
        ours = "binary_rel IN (SELECT value FROM json_each(:paths))"
        binds = {"paths": json.dumps(list(held)), "free": free}
        # A new original at the path keeps its own sealed records. An open record names an upload that stopped.
        records = f"{ours} AND (uploadable = 1 OR binary_rel IN (SELECT value FROM json_each(:free)))"
        with closing(ledger._connect()) as conn:
            if any(holder_alive(row[0], row[1]) for row in conn.execute(
                    f"SELECT pid, pid_start FROM media_access WHERE {ours}", binds)):  # noqa: S608 - fixed texts
                raise Unfinished("a copy of the original is still in use")
            found += [(row[0] or (serving.name if serving else ""), row[1], held[row[2]]) for row in conn.execute(
                f"SELECT store, object, binary_rel FROM media_protections WHERE {records} "  # noqa: S608
                "UNION SELECT store, object, binary_rel FROM media_replicas "
                "WHERE binary_rel IN (SELECT value FROM json_each(:free))", binds)]
            versions = [list(copy) for copy in dict.fromkeys(found)]
            # The marker first: a stop between the two leaves rows that the next pass reads again.
            with writer.handle.transaction(collection_free=True) as tx:
                task.update_in(tx, lambda work: work.update(versions=versions))
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(f"DELETE FROM media_protections WHERE {records}", binds)  # noqa: S608
                for table in ("media_replica_queue", "media_replicas"):
                    conn.execute(f"DELETE FROM {table} WHERE binary_rel IN "  # noqa: S608
                                 "(SELECT value FROM json_each(:free))", binds)

    def settled(work: dict[str, Any]) -> None:
        work.setdefault("versions", [list(copy) for copy in dict.fromkeys(found)])
        work.setdefault("kept", [])
        del work["copies"]

    with writer.handle.transaction(collection_free=True) as tx:
        task.update_in(tx, settled)


def _delete(task: Task, store: str, name: str, digest: str) -> str | None:
    """Delete one copy that no other original shares, and return why it stays when it does.

    The vault boundary, which a publication also takes, is held from that read until the copy is gone. This thread holds
    it and not the store thread, so a slow media store does not stop the store's reads and its index work.
    """
    from .. import media_store

    with projector._holding_boundary(task.root, "source_removal"):
        ledger = _ledger(task.root)
        if _shared(task, ledger, store, name, digest):
            return None
        backend = media_store.store_for(task.root, store)
        if ledger is not None:
            _forget_damage(ledger, store, name)
        if (delete := getattr(backend, "delete", None)) is not None:
            delete(name)
            return None
        entry = originals.store_entry(media_store._settings(task.root), store)
        if ledger is None or entry is None or not entry.serves_eviction:
            return NO_DELETE
        # The collection of the store that serves eviction deletes a released name.
        media_store._release_name(ledger, name)
        return COLLECTED


def _shared(task: Task, ledger: MediaJobStore | None, store: str, name: str, digest: str) -> bool:
    """Whether another filing of the same bytes lists this copy. One whose page cannot be read keeps the copy."""
    from .. import reserved_paths
    from ..media_jobs import holder_alive
    from ..vault import parse_frontmatter

    with task.read() as conn:
        filings = [path for (path,) in conn.execute("SELECT path FROM store_binaries WHERE sha256 = ?", (digest,))]
    for path in filings:
        try:
            # Each page that can belong to the filing: the page of one in the Trash still names the path it came from.
            for _, data in originals.companion_candidates(task.root, path):
                fields, _, _ = parse_frontmatter(data.decode("utf-8"), custody=True)
                if any((copy.store, copy.object) == (store, name) for copy in _listed(fields)):
                    return True
        except (ValueError, reserved_paths.ReservedPathLeafError) as error:
            raise Unfinished("another original with the same bytes cannot be read") from error
    if filings and ledger is not None:
        # An offload of another filing takes a hold on the copy that it is going to list.
        with closing(ledger._connect(readonly=True)) as conn:
            if any(holder_alive(*row) for row in conn.execute(
                    "SELECT a.pid, a.pid_start FROM media_protections p JOIN media_access a USING (binary_rel) "
                    "WHERE p.object = ?", (name,))):
                raise Unfinished("another original with the same bytes is about to use a copy")
    return False


def _settled(work: dict[str, Any], copy: list[str], kept: str | None) -> None:
    work["versions"] = [other for other in work["versions"] if other != copy]
    if kept is not None:
        work["kept"].append([*copy[:2], kept])


def _forget_damage(ledger: MediaJobStore, store: str, name: str) -> None:
    with closing(ledger._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        digests = conn.execute("SELECT DISTINCT ciphertext_sha256 FROM media_damaged_versions "
                               "WHERE store = ? AND object = ? AND ciphertext_sha256 IS NOT NULL", (store, name)).fetchall()
        conn.execute("DELETE FROM media_damaged_versions WHERE store = ? AND object = ?", (store, name))
        # A row of the digest table exists while a record carries the digest (`media_replicas._initialize`).
        conn.executemany("DELETE FROM media_damaged_digests WHERE ciphertext_sha256 = ?1 AND NOT EXISTS "
                         "(SELECT 1 FROM media_damaged_versions WHERE ciphertext_sha256 = ?1) AND NOT EXISTS "
                         "(SELECT 1 FROM media_replicas WHERE ciphertext_sha256 = ?1)", digests)


def stores_away(marker: Marker) -> list[str]:
    """The media stores that still have to delete a copy. The owner can give one of them up."""
    return sorted({store for store, _, _ in marker.work.get("versions", ())})


def give_up(task: Task, store: str) -> None:
    """The owner says that ``store`` never comes back: its copies count as kept, with no end date."""

    def change(work: dict[str, Any]) -> None:
        lost = [copy for copy in work["versions"] if copy[0] == store]
        work["versions"] = [copy for copy in work["versions"] if copy[0] != store]
        work["kept"].extend([*copy[:2], GIVEN_UP] for copy in lost)

    task.update(change)
