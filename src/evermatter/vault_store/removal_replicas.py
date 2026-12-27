"""The copies of a removed original in media stores (OpenSpec remove-saved-source, D4).

The commit lists each copy that the removed pages named (``copies``). Once no upload of the original runs, the list
also takes what a stopped upload left, and becomes ``versions``: the store, the object and the bytes' digest. An object
name is random, so a store deletes whole objects. Only filings of the same bytes can share one, and the page of such a
filing lists it. That page is read in the store, under the vault boundary that a publication also holds.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing
from sqlite3 import Connection
from typing import TYPE_CHECKING, Any

from .. import held_fs, originals
from . import projector, removal, removal_stays
from .removal_work import Task, Unfinished

if TYPE_CHECKING:
    from pathlib import Path

    from ..collection_store.writer import CollectionWriter
    from ..media_jobs import MediaJobStore
    from .removal import Marker

#: How long one check waits for a store that may be away. It runs outside the vault boundary.
PROBE_SECONDS = 2.0

#: Why a copy stays, for the reply.
NO_DELETE = "Evermatter cannot delete in this store"
COLLECTED = "the store deletes it once no backup names it"
GIVEN_UP = "the owner gave this store up"
WAITING = "Evermatter has yet to confirm that the store deleted it"
UNFILED = "no page lists it now, and this removal does not delete it"
_SHARED = "another filing lists the object"


def copies_named(fields: dict[str, Any], confirmed: Mapping[str, str]) -> list[tuple[str, str, str]]:
    """The copies that a removed page lists for an original of the confirmed set, as the marker keeps them."""
    digest = confirmed.get(originals.bound_path(fields) or "")
    if digest is None and (original := originals.binary_binding(fields)) is not None:
        digest = original.sha256
    if digest is None:
        return []
    return [(copy.store, copy.object, digest) for copy in _listed(fields)]


def _listed(fields: dict[str, Any]) -> tuple[originals.StoredObject, ...]:
    first = originals.stored_reference(fields.get("stored_object"))
    return ((first,) if first else ()) + originals.replica_references(fields.get(originals.REPLICAS))


def staying(root: Path, copies: Iterable[tuple[str, str, str]]) -> Iterator[removal_stays.Entry]:
    """An entry for each of these copies that is in a store without a delete. A store that is away can have one."""
    from .. import media_store

    for copy in copies:
        try:
            why = _no_delete(root, copy[0], media_store.store_for(root, copy[0]))
        except media_store.MediaStoreError:
            why = WAITING
        if why is not None:
            yield stay(copy, why)


def _no_delete(root: Path, store: str, backend: object) -> str | None:
    """Why a copy stays in ``store``, or None when the store deletes it for a removal."""
    from .. import media_store

    if getattr(backend, "delete", None) is not None:
        return None
    entry = originals.store_entry(media_store._settings(root), store)
    # The collection of the store that serves eviction deletes a released name.
    return NO_DELETE if entry is None or not entry.serves_eviction else COLLECTED


def replicas(task: Task) -> None:
    """Delete each copy from its store. One in a store that is away waits, and needs no name of the Source."""
    from .. import media_store

    if "copies" in task.marker.work:
        task.store(lambda writer: _settle(task, writer))
    away: dict[str, None] = {}
    for copy in list(task.marker.work["versions"]):
        store, name, digest = copy
        reachable = store not in away and media_store.store_reachable(
            task.root, store, time.monotonic() + PROBE_SECONDS) is not False
        try:
            kept = _delete(task, store, name, digest, reachable=reachable)
        except (media_store.MediaStoreError, held_fs.HeldFsError, OSError):
            kept = WAITING
        if kept == WAITING:
            away[store] = None
        _settled(task, copy, kept)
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
        del work["copies"]

    with writer.handle.transaction(collection_free=True) as tx:
        task.update_in(tx, settled)


def _delete(task: Task, store: str, name: str, digest: str, *, reachable: bool) -> str | None:
    """Delete one copy that no other original shares, and return why it stays when it does.

    The vault boundary, which a publication also takes, is held from that read until the copy is gone. This thread holds
    it and not the store thread, so a slow media store does not stop the store's reads and its index work.
    """
    from .. import media_store

    with projector._holding_boundary(task.root, "source_removal"):
        ledger = _ledger(task.root)
        if _shared(task, ledger, store, name, digest):
            return _SHARED
        backend = media_store.store_for(task.root, store)
        why = _no_delete(task.root, store, backend)
        if not reachable and why != NO_DELETE:
            return WAITING
        if ledger is not None:
            _forget_damage(ledger, store, name)
        if why is None:
            backend.delete(name)
        elif why == COLLECTED:
            if ledger is None:
                return NO_DELETE
            media_store._release_name(ledger, name)
        return why


def _shared(task: Task, ledger: MediaJobStore | None, store: str, name: str, digest: str) -> bool:
    """Whether the page of another filing lists this copy. One whose frontmatter cannot be read keeps the copy."""
    from ..media_jobs import holder_alive

    with task.read() as conn:
        # A page without fields can still be a damaged companion, so its first bytes are searched for the name.
        for (fields,) in conn.execute(
            "SELECT frontmatter_json FROM store_pages "
            "WHERE instr(COALESCE(frontmatter_json, CAST(substr(body, 1, 65536) AS TEXT)), ?)", (name,),
        ):
            if fields is None:
                raise Unfinished("a page that names a copy of the original cannot be read")
            if any((copy.store, copy.object) == (store, name) for copy in _listed(json.loads(fields))):
                return True
        filed = bool(removal.filing(conn, (digest,)))
    if filed and ledger is not None:
        # An offload of another filing takes a hold on the copy that it is going to list.
        with closing(ledger._connect(readonly=True)) as conn:
            if any(holder_alive(*row) for row in conn.execute(
                    "SELECT a.pid, a.pid_start FROM media_protections p JOIN media_access a USING (binary_rel) "
                    "WHERE p.object = ?", (name,))):
                raise Unfinished("another original with the same bytes is about to use a copy")
    return False


def _settled(task: Task, copy: list[str], kept: str | None) -> None:
    def write(writer: CollectionWriter) -> None:
        with writer.handle.transaction(collection_free=True) as tx:
            def own(work: dict[str, Any]) -> None:
                # The owner may have given up the store while the check was running.
                if copy not in work["versions"]:
                    if kept is None:
                        _set_copy(work, copy, kept)
                    return
                if kept != WAITING:
                    work["versions"].remove(copy)
                _set_copy(work, copy, kept, own=True)

            task.update_in(tx, own)
            for marker_id, work in _tracking(tx, (copy[2],), except_id=task.marker.id):
                if _set_copy(work, copy, kept):
                    _write_work(tx, marker_id, work)

    task.store(write)


def _set_copy(work: dict[str, Any], copy: list[str], why: str | None, *, own: bool = False) -> bool:
    """Apply one version's proof wherever the list covers it, whether shared or on its own."""
    entries = work["stays"]
    shared = next((entry for entry in entries if entry["kind"] == removal_stays.SHARED and entry["at"] == copy[2]), None)
    replica = next((entry for entry in entries if entry["kind"] == removal_stays.REPLICA and entry["at"] == copy[:2]), None)
    named = shared is not None and copy in shared.get("copies", ())
    if not (own or named or replica):
        return False
    if replica is not None:
        entries.remove(replica)
    if why == _SHARED:
        if shared is None:
            entries.append({"kind": removal_stays.SHARED, "at": copy[2], "copies": [copy]})
        elif not named:
            shared.setdefault("copies", []).append(copy)
    else:
        if named:
            shared["copies"].remove(copy)
        if why is not None:
            # A failed check cannot replace a known reason that the copy stays.
            entries.append(replica if why == WAITING and replica is not None else stay(copy, why))
    return True


def stay(copy: Iterable[str], why: str) -> removal_stays.Entry:
    store, name, digest = copy
    return {"kind": removal_stays.REPLICA, "at": [store, name], "of": digest, "why": why}


def _tracking(tx: Connection, digests: Iterable[str], *, except_id: int = 0) -> list[tuple[int, dict[str, Any]]]:
    """Read only removal markers that track one of these originals or replica versions."""
    return [(marker_id, json.loads(work)) for marker_id, work in tx.execute(
        f"SELECT id, work FROM {removal.MARKERS} WHERE id <> ? AND EXISTS ("  # noqa: S608 - a fixed name
        "SELECT 1 FROM json_each(work, '$.stays') s WHERE coalesce(s.value->>'of', s.value->>'at') "
        "IN (SELECT value FROM json_each(?)))", (except_id, json.dumps(sorted(set(digests)))),
    )]


def _write_work(tx: Connection, marker_id: int, work: dict[str, Any]) -> None:
    tx.execute(f"UPDATE {removal.MARKERS} SET work = ? WHERE id = ?",  # noqa: S608 - a fixed name
               (json.dumps(work, separators=(",", ":")), marker_id))


def last_filing(tx: Connection, digests: Iterable[str]) -> list[list[str]]:
    """Carry earlier shared versions into the removal of their last filing in the same commit."""
    unbound = set(digests)
    unbound.difference_update(removal.filing(tx, unbound))
    if not unbound:
        return []
    copies = {}
    for marker_id, work in _tracking(tx, unbound):
        shared = [copy for entry in work["stays"]
                  if entry["kind"] == removal_stays.SHARED and entry["at"] in unbound
                  for copy in entry.get("copies", ())]
        for copy in shared:
            _set_copy(work, copy, WAITING)
            copies[tuple(copy)] = copy
        if shared:
            _write_work(tx, marker_id, work)
    return list(copies.values())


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


def stores_away(marker: Marker, closed: frozenset[str] | None = frozenset()) -> list[str]:
    """The media stores that still have to delete a copy. The owner can give one of them up. ``closed`` leaves out the
    copies of files in closed folders."""
    return sorted({store for store, _, digest in marker.work.get("versions", ())
                   if removal_stays.seen(marker.work["where"], (digest,), closed)})


def give_up(task: Task, store: str) -> None:
    """The owner says that ``store`` never comes back: its copies count as kept, with no end date."""

    for copy in task.marker.work["versions"]:
        if copy[0] == store:
            _settled(task, copy, GIVEN_UP)
