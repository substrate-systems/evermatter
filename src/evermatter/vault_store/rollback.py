"""Return a store-mode vault to file mode (OpenSpec make-vault-store-canonical D8, task 1.5).

Rollback runs offline, as the owner. The store holds data that no file has: the audit trail, queued
projections and held corrections. Rollback therefore projects what is queued first, as the
service's projector does, refuses while a person's edit would be overwritten unless the owner
exports it, and exports the audit trail before it drops anything.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
from collections.abc import Callable, Sequence
from contextlib import closing, nullcontext, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .. import (
    epistemic_graph,
    held_fs,
    lexstore,
    log_events,
    memory_refs,
    state_migration,
    vault,
    vault_portability,
)
from ..cli_ops import OpError
from ..collection_store import admission, connection, custody, schema
from ..governance import trusted_views
from . import (
    alias_portability,
    availability,
    canonicity,
    marker,
    migrate,
    mode,
    ownership,
    projection,
    projector,
    read,
    rederive,
    relationship_files,
    relationships,
    sensitivity_lineage,
    write,
)
from .write import Origin

log = logging.getLogger(__name__)

#: The store-mode tables a rollback keeps: the mode row that it sets back to file, and the audit trail, which is append-only history.
_KEPT_TABLES = ("store_mode", "store_audit")  # nosemgrep: ep-word-set -- Table names that schema 15 fixes.
_EMPTIED_TABLES = tuple(table for table in schema.VAULT_STORE_TABLES if table not in _KEPT_TABLES)
#: The lineage debt rows describe the store's derived rows, which the rollback drops; the retired names, what left
#: them and the owner's assessments are durable store data and stay, as the audit trail does
#: (`sensitivity_lineage.RETIRED`, `REMOVALS`, `RETIRED_UNKNOWN`, `ASSESSMENTS`).
_EMPTIED_LINEAGE = (sensitivity_lineage.OWED,)
#: How many paths a refusal names.
_PATHS_REPORTED = 5


@dataclass(slots=True)
class Findings:
    """What stands between a store-mode vault and file mode."""

    #: How many queued intents are at paths that nothing holds: what a projection writes, removes
    #: or moves before the rollback goes on.
    queued: int = 0
    #: The oldest of them, which a report names.
    queued_first: list[str] = field(default_factory=list)
    #: Paths whose bytes on disk differ from the store's page: a person's edit that no import took in,
    #: or the file beside a held item. A file of Evermatter's that a queued intent replaces is not one.
    edited: list[str] = field(default_factory=list)
    #: Paths the store holds that the vault lacks: an outside delete.
    deleted: list[str] = field(default_factory=list)
    #: ``store_held`` rows: edits and deletes that an importer already set aside.
    held: list[tuple[str, str, bytes | None]] = field(default_factory=list)
    #: Files at paths whose page the store no longer holds, which a person changed after Evermatter
    #: removed or moved the page: held, or held once the queue is projected. The store's version
    #: of each is no file, so the rollback moves it into the trash.
    vacated: list[str] = field(default_factory=list)
    projected_blocks: list[str] = field(default_factory=list)
    edited_relations: list[str] = field(default_factory=list)
    deleted_relations: list[str] = field(default_factory=list)
    #: Every portable replacement destination, including a receipt of absence.
    portable_relations: dict[str, projector.OnDisk | None] = field(default_factory=dict)
    #: Manifest hashes for interrupted final replacements whose live sidecars are absent.
    resuming_relations: dict[str, str] = field(default_factory=dict)
    #: Managed sidecars whose canonical projection is absence.
    vacated_relations: dict[str, projector.OnDisk | None] = field(default_factory=dict)

    @property
    def unexported(self) -> int:
        return len(
            {*self.edited, *self.deleted, *self.vacated, *self.edited_relations, *self.deleted_relations,
             *(path for path, _, _ in self.held)}
        )


def inspect(vault_root: Path, conn: sqlite3.Connection) -> Findings:
    """Read the queue, the held rows and every stored page's file through ``conn``; it writes
    nothing.

    A queued path's file counts as a person's only when the projector would hold it, so a file
    that still has Evermatter's earlier bytes is what the projection replaces, not an edit. The queue is
    read in batches, with one set of statements for each batch, and a path is classified before its
    file is read: a folder intent's folder and a binary are never read as a page.
    """
    found = Findings()
    found.held = [
        (path, kind, body)
        for path, kind, body in conn.execute(
            "SELECT path, kind, body FROM store_held ORDER BY path"
        )
    ]
    revision, changed_at = conn.execute("SELECT revision, changed_at FROM store_mode WHERE id = 1").fetchone()
    view = read.StoreSnapshot(revision, conn)
    vacated: set[str] = set()
    after = ("", "")
    while batch := conn.execute(
        "SELECT path, operation, from_path, queued_at FROM store_projection_queue q "
        f"WHERE (queued_at, path) > (?, ?) AND {mode.UNHELD_INTENT} "
        "ORDER BY queued_at, path LIMIT ?",
        (*after, read.KEYS_PER_QUERY),
    ).fetchall():
        after = (batch[-1][3], batch[-1][0])
        found.queued += len(batch)
        named = _PATHS_REPORTED - len(found.queued_first)
        found.queued_first.extend(row[0] for row in batch[:named])
        written = [path for path, operation, _, _ in batch if operation != "delete" and _page(path)]
        # A removal's path, or a move's old one: a page file there goes unless the pass holds it.
        leaving = [
            rel
            for path, operation, from_path, _ in batch
            if (rel := path if operation == "delete" else from_path) is not None and _page(rel)
        ]
        stored = view.page_metas(written)
        differs = {
            rel: on_disk
            for rel in written
            if rel in stored and (on_disk := _disk_sha256(vault_root, rel)) != stored[rel].sha256
        }
        present = {
            rel: on_disk
            for rel in leaving
            if (on_disk := _disk_sha256(vault_root, rel)) is not None
        }
        held = projector.preview_holds(view, differs, present)
        for rel, on_disk in differs.items():
            if rel in held:
                (found.deleted if on_disk is None else found.edited).append(rel)
        vacated |= held & present.keys()
    # Every stored page that no unheld intent is about to write: its file has the store's bytes.
    for rel, sha256, projected in conn.execute(
        "SELECT p.path,p.sha256,m.sha256 FROM store_pages p LEFT JOIN store_manifest m"
        " ON m.path = p.path AND m.revision = p.revision WHERE NOT EXISTS (SELECT 1 FROM "
        f"store_projection_queue q WHERE q.path = p.path AND {mode.UNHELD_INTENT}) ORDER BY p.path"
    ):
        on_disk = _disk_sha256(vault_root, rel)
        if on_disk != sha256:
            if on_disk is not None and on_disk == projected and _has_projected_block(vault_root, rel, sha256):
                found.projected_blocks.append(rel)
            else:
                (found.deleted if on_disk is None else found.edited).append(rel)
    _inspect_relations(vault_root, conn, found, revision, _activation_id(conn, changed_at))
    # A held file whose page the store no longer holds.
    for (rel,) in conn.execute(
        "SELECT h.path FROM store_held h "
        "WHERE NOT EXISTS (SELECT 1 FROM store_pages p WHERE p.path = h.path)"
    ):
        if _page(rel) and _disk_sha256(vault_root, rel) is not None:
            vacated.add(rel)
    found.edited.sort()
    found.deleted.sort()
    found.vacated = sorted(vacated)
    return found


def _inspect_relations(
    root: Path, conn: sqlite3.Connection, found: Findings, revision: int, activation_id: str,
) -> None:
    portable: dict[str, tuple[str, str | None]] = {}
    recorded: dict[str, str | None] = {
        rel: digest for rel, digest in conn.execute(
            "SELECT path,sha256 FROM store_manifest WHERE path LIKE '%' || ?",
            (relationship_files.RELATIONS_FILE_SUFFIX,),
        ) if ownership.relation_source(rel) is not None
    }
    # A dry run can still inspect a store whose writer has yet to install the relationship tables.
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'store_unit_ids'").fetchone():
        for source, witness in relationship_files.export_pages(conn):
            rel = relationship_files.path_for(source)
            if ownership.relation_source(rel) == source:
                portable[rel] = (source, witness)
                recorded.setdefault(rel, None)
    for rel, _, _ in found.held:
        if ownership.relation_source(rel) is not None:
            recorded.setdefault(rel, None)
    for owned in ownership.iter_owned(root, include_relations=True):
        if owned.ownership is ownership.Ownership.RELATIONS:
            recorded.setdefault(owned.rel, None)
    if not recorded:
        return
    recovery = _RollbackRelationProjection(None, activation_id, phase="export")
    rel = "the vault's relations folder"
    try:
        with held_fs.acquire(projector.anchor(root)).require() as filesystem:
            for rel, digest in sorted(recorded.items()):
                receipt = projector.observe(filesystem, rel)
                vacated = rel not in portable
                receipts = found.vacated_relations if vacated else found.portable_relations
                receipts[rel] = receipt
                on_disk = None if receipt is None else receipt.sha256
                if not vacated and on_disk != digest:
                    source, witness = portable[rel]
                    with relationship_files.prepare_file(conn, source, revision, canonical_sha256=witness) as artifact:
                        if artifact is not None and digest is None and on_disk == artifact.sha256:
                            continue  # The live bytes already match this export's canonical output.
                        if (artifact is not None and digest is not None
                                and recovery.owns_replacement(filesystem, rel, artifact, digest, on_disk)):
                            if receipt is None:
                                found.resuming_relations[rel] = digest
                            continue
                if on_disk != digest or (vacated and receipt is not None):
                    (found.deleted_relations if on_disk is None else found.edited_relations).append(rel)
    except held_fs.HeldFsError as error:
        raise _relation_changed(rel) from error


def _relation_changed(rel: str, custody: str | None = None) -> OpError:
    recovery = "Keep the current file and make it a readable regular file."
    if custody is not None:
        recovery += f" If rollback moved it, its bytes are in {json.dumps(custody)}."
    return OpError(
        "VAULT_STORE_RELATIONS_CHANGED",
        f"The inspected version of {json.dumps(rel)} could not be verified for rollback",
        f"{recovery} Retry with a new export directory and use --export-held to keep any outside edit.",
    )


def _read_portable_edit(root: Path, rel: str, receipt: projector.OnDisk) -> bytes:
    """Copy only the exact version the owner agreed to export."""
    try:
        with held_fs.acquire(projector.anchor(root)).require() as filesystem:
            def capture(file: held_fs.HeldFile) -> bytes:
                if file.version() != receipt.version:
                    raise _relation_changed(rel)
                body = filesystem.read(file).require()
                if file.version() != receipt.version or hashlib.sha256(body).hexdigest() != receipt.sha256:
                    raise _relation_changed(rel)
                return body

            body = projector._with_file(filesystem, rel, capture)
    except held_fs.HeldFsError as error:
        raise _relation_changed(rel) from error
    if body is None:
        raise _relation_changed(rel)
    return body


def changed_files(vault_root: Path, view: read.StoreSnapshot, paths: Sequence[str]) -> list[str]:
    """Which of the stored pages at ``paths`` have a file that a person changed or removed and the store did not take
    in: the answer of ``inspect`` for a few pages, by the same rules."""
    conn, marks = view.connection, ",".join("?" * len(paths))
    held = {path for (path,) in conn.execute(f"SELECT path FROM store_held WHERE path IN ({marks})", paths)}  # noqa: S608
    queued = {
        path for (path,) in conn.execute(
            f"SELECT path FROM store_projection_queue q WHERE path IN ({marks}) AND {mode.UNHELD_INTENT}", paths  # noqa: S608
        )
    }
    waiting: dict[str, str | None] = {}
    for rel, sha256, projected in conn.execute(
        "SELECT p.path,p.sha256,m.sha256 FROM store_pages p LEFT JOIN store_manifest m"
        f" ON m.path = p.path AND m.revision = p.revision WHERE p.path IN ({marks})", paths  # noqa: S608
    ):
        on_disk = _disk_sha256(vault_root, rel)
        if on_disk == sha256:
            continue
        if rel in queued:
            waiting[rel] = on_disk
        elif on_disk is None or on_disk != projected or not _has_projected_block(vault_root, rel, sha256):
            held.add(rel)
    held |= projector.preview_holds(view, waiting, {})
    return [path for path in paths if path in held]


def persons_file(vault_root: Path, view: read.StoreSnapshot, rel: str) -> bool:
    """Whether a file stands at ``rel`` that the store neither wrote nor is about to write or remove: a person put it there."""
    known = view.connection.execute(
        "SELECT 1 FROM store_manifest WHERE path=? UNION ALL SELECT 1 FROM store_projection_queue WHERE path=?", (rel, rel)
    ).fetchone()
    return known is None and _disk_sha256(vault_root, rel) is not None


def _has_projected_block(root: Path, rel: str, canonical_sha: str) -> bool:
    try:
        raw = vault.read_disk_bytes_without_pinning(root / rel)
        canonical = relationship_files.strip_block(raw)
    except (OpError, FileNotFoundError):
        return False
    return canonical != raw and hashlib.sha256(canonical).hexdigest() == canonical_sha


def _page(rel: str) -> bool:
    """Whether ``rel`` names a page file: not a folder intent's folder, nor a binary."""
    return not write.is_folder_intent(rel) and ownership.classify(rel) is ownership.Ownership.PAGE


def _disk_sha256(vault_root: Path, rel: str) -> str | None:
    """The hash of the page file at ``rel``, or None when no file is there.

    On POSIX the file is streamed: a rename over an open file is always allowed, so the open
    blocks no writer. Windows refuses a replacement of a file that ``open`` holds, so there the
    page is read whole without pinning it (``vault.read_disk_bytes_without_pinning``); only pages
    come here.
    """
    path = vault_root / rel
    try:
        if os.name == "nt":  # the two platforms whose open differs, as in `vault`
            return hashlib.sha256(vault.read_disk_bytes_without_pinning(path)).hexdigest()
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except FileNotFoundError:
        return None


def _drain(root: Path, writer, destination: Path, *, activation_id: str) -> dict[str, str]:
    """Project every queued intent under this step's lease, recording relation sidecars in the export's custody."""
    return projector.drain(
        root, writer, relation_files=_RollbackRelationProjection(destination, activation_id),
    )


def dry_run(vault_root: Path) -> dict:
    """What a rollback would find, read-only and without a lease."""
    root = Path(vault_root).resolve()
    admission.require_owner(root, "store-mode rollback")
    current = mode.state(root)
    if current == mode.FILE_MODE:
        debt = _owed(root)
        if debt is None:
            raise _not_active(root)
        return {"status": "dry-run", debt: True, "note": _OWED_NOTES[debt]}
    if current == mode.INTERRUPTED_ACTIVATION:
        return {
            "status": "dry-run",
            "interrupted_activation": True,
            "note": "the vault is in file mode; the apply step finishes what an earlier run left, such as the recorded id",
        }
    if current == mode.INTERRUPTED_ROLLBACK:
        return {
            "status": "dry-run",
            "interrupted_rollback": True,
            "note": "the store is already in file mode; the apply step compacts it, drops the recorded id and "
                    "rebuilds the sidecars",
        }
    path = connection.store_path(root)
    reader, _ = connection._open_read_only(path, connection.BUSY_TIMEOUT_MS)
    with closing(reader), connection.pinned_read(path, "store-mode rollback preview"):
        # A concurrent save must not change the pages or their relationship samples halfway through inspection.
        reader.execute("BEGIN")
        found = inspect(root, reader)
    return {
        "status": "dry-run",
        # The apply projects these first; a file system that refuses one stops it there.
        "queued_projections": found.queued,
        "would_project": {"count": found.queued, "first": found.queued_first},
        "held": len(found.held),
        "edited_on_disk": _named(sorted({*found.edited, *found.edited_relations})),
        "deleted_on_disk": _named(sorted({*found.deleted, *found.deleted_relations})),
        "changed_after_removal": _named(found.vacated),
        "refusal": "VAULT_STORE_HELD_ITEMS" if found.unexported else None,
        "needs_export_held": bool(found.unexported),
    }


#: What the apply step does about each debt of ``marker.rollback_owes``.
_OWED_NOTES = {
    marker.HAND_BACK_OWED: "the store is already in file mode; the apply step publishes that to the vault's replica",
    marker.CLEAN_UP_OWED: "the vault is in file mode, but an earlier rollback did not finish its clean-up, so the "
                          "text of the dropped pages can still be in the store file; the apply step compacts it",
}


#: What SQLite answers when the content of a file is broken. No other error shows that.
_DAMAGE = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})

#: What to do about a damaged store of a vault that is in file mode. The newest backup is often one from the time
#: in store mode: with it the vault is in store mode again, and the next rollback writes its old pages.
_DAMAGED_STORE = (
    "SQLite says that the store file is damaged. The pages are in the vault's files and need no restore. Stop every "
    "program that uses the store and keep a copy of the store's files: they can hold the only current Records and "
    "Planning rows. Restore the state root only from a backup that was made after this vault went back to files. An "
    "older backup holds older pages and would put them over the files."
)


def _damaged(error: BaseException) -> bool:
    return getattr(error, "sqlite_errorcode", 0) & 0xFF in _DAMAGE


def _owed(root: Path) -> str | None:
    """``marker.rollback_owes``, or a refusal that says why the store of this state root cannot tell.

    It names a restore only when SQLite says that the file is damaged: a sound store that this account or this
    release cannot open holds the only current rows of the collections, and a restore would replace them.
    """
    try:
        return marker.rollback_owes(root)
    except (connection.CollectionStoreError, sqlite3.Error, OSError) as error:
        code, _ = admission.failure_reason(error)
        cause = ", ".join(filter(None, (mode._reason(error), getattr(error, "sqlite_errorname", None))))
        if code == "COLLECTION_STORE_SCHEMA_NEWER":
            remedy = ("Run this command with the Evermatter release that wrote the store, or with a later one. The "
                      "store is not damaged, so do not replace it with a backup.")
        elif _damaged(error):
            remedy = _DAMAGED_STORE
        else:
            remedy = ("Run this command as the account that runs the service, with the service's environment. "
                      "SQLite does not say that the store is damaged, so do not replace it: it can hold the only "
                      "current Records and Planning rows.")
        raise OpError(
            code,
            f"the store of this state root cannot be read ({cause}), so this command cannot tell "
            "whether an earlier rollback is unfinished",
            f"Nothing was changed. {remedy}",
        ) from error


def _not_active(root: Path) -> OpError:
    """The refusal of a state root that has nothing to roll back. It says nothing of the vault's other state roots
    unless the replica does: one that says store names the way on of the root that holds the pages."""
    elsewhere = marker.conflict(root)
    if elsewhere is not None:
        return OpError(
            "VAULT_STORE_NOT_ACTIVE",
            "this state root is not in store mode, but the vault's replica says that another one holds the pages",
            f"EVERMATTER_STATE_ROOT names the state root. {availability.elsewhere_remedy(elsewhere.order)}",
        )
    right_root = ("If the vault should be in store mode, set EVERMATTER_STATE_ROOT to the directory that holds its "
                  "store.")
    found = marker.read_replica(root).state
    if found == marker.UNREADABLE:
        return OpError(
            "VAULT_STORE_NOT_ACTIVE",
            "this state root is not in store mode, so it has nothing to roll back; the vault's replica cannot be "
            "read, so this command cannot tell whether another state root holds the pages",
            f"Let the program that syncs the vault finish, then run this command again. {right_root}",
        )
    if found == marker.ABSENT and mode.file_store_records(root, marker.CLEAN_UP_KEY):
        return OpError(
            "VAULT_STORE_NOT_ACTIVE",
            "this state root is not in store mode, but an earlier rollback still owes its clean-up, so the text of "
            "the dropped pages can still be in the store file; the vault's replica is missing, so this command "
            "cannot tell whether another state root holds the pages",
            f"Let the program that syncs the vault bring the replica back, then run this command again. {right_root}",
        )
    return OpError(
        "VAULT_STORE_NOT_ACTIVE",
        "this state root is not in store mode, so it has nothing to roll back",
        f"Start the service. {right_root}",
    )


def _named(paths: list[str]) -> dict:
    return {"count": len(paths), "first": paths[:_PATHS_REPORTED]}


def apply_route(
    vault_root: Path, *, export_to: Path, why: str, export_held: bool = False, export_aliased: bool = False,
    rebuild: bool = True,
) -> dict:
    """Return the vault to file mode as the offline owner, exporting the audit trail and any held edits first.

    ``rebuild=False`` leaves the lexical, graph and reference sidecars to the service's first start, which
    rebuilds them while readiness shows its catalogue progress: a Cloud cell's init container must stay short.
    """
    if not isinstance(why, str) or not why.strip():
        raise ValueError("a store-mode rollback needs a reason")
    root = Path(vault_root).resolve()
    admission.require_owner(root, "store-mode rollback")
    unfinished = None
    if mode.state(root) == mode.FILE_MODE:
        # An earlier run dropped the id, but its hand-back did not end or its clean-up failed.
        unfinished = _owed(root)
        if unfinished is None:
            raise _not_active(root)
    destination = Path(export_to)
    placement = custody.verify_backup_destination(root, destination)
    if not placement.verified:
        raise OpError(
            "VAULT_STORE_EXPORT_DESTINATION", f"the export cannot go there: {placement.reason}"
        )
    result = admission.store_mode_route(
        root,
        "store-mode rollback",
        lambda session, token, writer: _rollback(
            root, session, token, writer, destination=destination, why=why,
            export_held=export_held, export_aliased=export_aliased, rebuild=rebuild,
            unfinished=unfinished is not None,
        ),
    )
    migrate.refresh_review_advice(root, result)
    # What the replica says once the hand-back ran: "store" here means the republish is still owed.
    return {**result, "vault_marker": marker.read_replica(root).state}


def _rollback(
    root: Path, session, token, writer, *, destination: Path, why: str, export_held: bool, export_aliased: bool = False,
    rebuild: bool = True, unfinished: bool = False,
) -> dict:
    conn = writer.connection
    authority_check = lambda: session.require(token)  # noqa: E731 - the one closure both id calls share
    migrate.remove_stale_staging(root)
    row = conn.execute("SELECT mode, revision, changed_at FROM store_mode WHERE id = 1").fetchone()
    if row is None or row[0] != mode.STORE_MODE:
        return _rerun(
            root, writer, authority_check, committed=row is not None, unfinished=unfinished, rebuild=rebuild)
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise OpError(
            "VAULT_STORE_EXPORT_DESTINATION",
            "the export directory must be new or empty",
            "Give --export-to a new directory and keep the earlier one: when a rollback that stopped wrote it, it "
            "can hold the only copy of an edit that the rollback replaced.",
        )
    timings: dict[str, float] = {}
    started = time.perf_counter()
    activation_id = _activation_id(conn, row[2])
    rewritten, aliased_referrers = alias_portability.rewrite_before_projection(
        root, writer, why=why, export_aliased=export_aliased,
    )
    (revision,) = conn.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
    unsettled = _drain(root, writer, destination, activation_id=activation_id)
    timings["project_s"] = time.perf_counter() - started
    started = time.perf_counter()
    found = inspect(root, conn)
    timings["inspect_s"] = time.perf_counter() - started
    require_projected(found, unsettled, "Nothing was rolled back.")
    if found.unexported and not export_held:
        paths = sorted(
            {*found.edited, *found.deleted, *found.vacated, *found.edited_relations,
             *found.deleted_relations, *(p for p, _, _ in found.held)}
        )
        gone = found.deleted or any(body is None for _, _, body in found.held)
        renamed = (
            " If you renamed a page, it comes back under its old name, beside your file. To keep one name, give the "
            "file its old name, or start the service until it has taken the rename in, stop it and run this command "
            "again."
        ) if gone else ""
        raise OpError(
            "VAULT_STORE_HELD_ITEMS",
            f"{found.unexported} file(s) hold a person's edit or delete that the store has not taken in, e.g. "
            f"{', '.join(paths[:_PATHS_REPORTED])}",
            "Run again with --export-held to keep those edits in the export and project the store's version."
            f"{renamed}",
        )
    started = time.perf_counter()
    exported, relation_digests = _export(
        root, conn, destination, found, why=why, revision=revision, activation_id=activation_id,
        authority_check=authority_check, aliased_referrers=aliased_referrers,
    )
    _verify_exported_relations(root, relation_digests)
    timings["export_s"] = time.perf_counter() - started
    started = time.perf_counter()
    with writer.handle.transaction() as tx:
        _drop_store_mode(tx, root, revision=revision + 1, why=why)
    timings["drop_s"] = time.perf_counter() - started
    result = _finish(root, writer, authority_check, timings, rebuild=rebuild)
    return {"status": "rolled-back", "revision": revision + 1, "export": exported,
            "aliased_pages_rewritten": rewritten,
            "migration_loss": vault_portability.MARKDOWN_EXPORT_MIGRATION_LOSS, **result}


def require_projected(found: Findings, unsettled: dict[str, str], nothing_done: str) -> None:
    """Refuse while a drain left queued intents, naming each with the projector's reason."""
    if not found.queued:
        return
    named = [f"{path}: {unsettled.get(path, unsettled.get('*', 'not projected'))}"
             for path in found.queued_first]
    raise OpError(
        "VAULT_STORE_PROJECTION_PENDING",
        f"{found.queued} queued file(s) could not be projected, so their files lack the "
        f"store's bytes: {'; '.join(named)}",
        "Make each named file or folder writable by Evermatter, or move away what stands in its "
        f"place, then run this command again. {nothing_done}",
    )


def held_versions(root: Path, found: Findings) -> tuple[dict[str, bytes], dict[str, bytes]]:
    """The person's bytes that the store's version replaces, by path: each held body or edited file, and
    a file on disk that differs from its held body as well. A rollback and an export keep both."""
    kept: dict[str, bytes] = {path: body for path, _, body in found.held if body is not None}
    beside: dict[str, bytes] = {}
    for rel in (*found.edited, *found.vacated, *found.edited_relations):
        receipt = found.portable_relations.get(rel) or found.vacated_relations.get(rel)
        on_disk = (
            _read_portable_edit(root, rel, receipt) if receipt is not None
            else vault.read_disk_bytes_without_pinning(root / rel)
        )
        if rel not in kept:
            kept[rel] = on_disk
        elif kept[rel] != on_disk:
            beside[rel] = on_disk
    return kept, beside


def _activation_id(conn: sqlite3.Connection, fallback: str) -> str:
    decision = marker.order(marker.read_meta(conn)).decision
    return decision.id if decision else fallback


def _rerun(root: Path, writer, authority_check, *, committed: bool, unfinished: bool, rebuild: bool = True) -> dict:
    """Finish what an earlier run left: the id alone, or a committed rollback that stopped before its last steps.

    ``unfinished`` says that ``marker.rollback_owes`` named a debt when this run began, so the id is gone already.
    The route's admission has published the replica when this step runs; the compaction and the rebuild may remain.

    ``committed`` says the store's mode row exists, so a rollback committed and only the compaction, the id or the
    sidecar rebuild remain. Without a row, an activation died before its commit, the store holds nothing of
    store mode, and only the id remains. Without the id either, the vault is plainly in file mode.
    An activation that died after it claimed the store, but before its commit, leaves the claim:
    this run decides file over it, so the next hand-back publishes that and the other roots start.
    """
    recorded = state_migration.recorded_descriptor_ids(root) or ()
    if state_migration.VAULT_STORE_COMPATIBILITY_ID not in recorded and not unfinished:
        raise _not_active(root)
    with writer.handle.transaction() as tx:
        marker.clear(tx, root)
        if committed:  # a release that records no debt may have made that commit
            marker.owe_clean_up(tx)
    if committed:
        return {"status": "rolled-back", **_finish(root, writer, authority_check, {}, rebuild=rebuild)}
    _drop_id(root, authority_check)
    return {"status": "interrupted-activation-cleared"}


def _drop_id(root: Path, authority_check) -> None:
    try:
        state_migration.record_vault_store_compatibility(
            root, authority_check=authority_check, active=False
        )
    except (OSError, RuntimeError) as error:
        raise OpError(
            "VAULT_STORE_ID_RETAINED",
            f"the vault state still records vault-store-v1: {error}",
            "Run this command again; a release up to 0.164.1 refuses the vault while the id stays.",
        ) from error


def _export(
    root: Path,
    conn: sqlite3.Connection,
    destination: Path,
    found: Findings,
    *,
    why: str,
    revision: int,
    activation_id: str,
    authority_check: Callable[[], None],
    aliased_referrers: list[dict] | None = None,
) -> tuple[dict, dict[str, str]]:
    """Make the audit trail and each held edit durable in ``destination``, then project the store's version over them.

    A held edit's body goes to ``held/<path>``. A file whose bytes differ from the store's page and from its
    held body goes to ``on-disk/<path>`` (or to ``held/<path>`` when nothing is held for it), so each version
    that the projection overwrites stays in the export. A vacated file, whose page the store no
    longer holds, is exported the same way and then moved into the vault's trash, as file mode's
    delete moves a file: the store's version of it is no file. It moves by one rename, never a copy
    and a removal, so a write that lands after the export's copy is in the moved file; a move that
    is refused stops the rollback in store mode. ``export.json`` names where each one went.
    A present relation sidecar moves to a named sibling custody slot. The export records each slot
    before its move under ``relation-projections/``. File-mode migration skips those slots.
    ``export.json`` is written before the first file is projected, so it lists every edit about to be overwritten.
    A crash during the projection leaves those bytes listed only in that first export directory: a rerun finds
    the files already projected, so its own export names none of them.
    """
    audit = [
        {
            "seq": seq,
            "revision": rev,
            "path": path,
            "operation": operation,
            "origin": origin,
            "sha256": sha256,
            "reason": reason,
            "at": at,
            "from_path": from_path,
        }
        for seq, rev, path, operation, origin, sha256, reason, at, from_path in conn.execute(
            "SELECT seq, revision, path, operation, origin, sha256, reason, at, from_path "
            "FROM store_audit ORDER BY seq"
        )
    ]
    projection.write_file(
        destination,
        "audit.jsonl",
        "".join(json.dumps(entry, sort_keys=True) + "\n" for entry in audit).encode(),
        durable=True,
    )
    projection.write_file(
        destination,
        "sensitivity-retired.jsonl",
        "".join(json.dumps(entry, sort_keys=True) + "\n" for entry in sensitivity_lineage.retired_rows(conn)).encode(),
        durable=True,
    )
    projection.write_file(
        destination,
        "sensitivity-removals.jsonl",
        "".join(json.dumps(entry, sort_keys=True) + "\n" for entry in sensitivity_lineage.removal_evidence(conn)).encode(),
        durable=True,
    )
    projection.write_file(
        destination,
        "sensitivity-assessments.jsonl",
        "".join(json.dumps(entry, sort_keys=True) + "\n" for entry in sensitivity_lineage.assessments(conn)).encode(),
        durable=True,
    )
    canonicity_rows = canonicity.rows(conn)
    projection.write_file(
        destination,
        "canonicity.jsonl",
        "".join(json.dumps(entry, sort_keys=True) + "\n" for entry in canonicity_rows).encode(),
        durable=True,
    )
    kept, beside = held_versions(root, found)
    for rel, body in kept.items():
        projection.write_file(destination / "held", rel, body, durable=True)
    for rel, body in beside.items():
        projection.write_file(destination / "on-disk", rel, body, durable=True)
    relation_files = len(found.portable_relations)
    held_deletes = sorted(
        {*found.deleted, *found.deleted_relations,
         *(path for path, kind, _ in found.held if kind == "delete")}
    )
    absent_from_store = _trash_paths(root, found.vacated)
    recovery = _RollbackRelationProjection(destination, activation_id, phase="export")
    summary = {
        "exported_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reason": why,
        "store_revision": revision,
        "audit_rows": len(audit),
        "canonicity_rows": len(canonicity_rows),
        "relation_files": relation_files,
        "unit_aliases": alias_portability.export(conn, destination),
        "unrewritten_unit_aliases": len(aliased_referrers or ()),
        "held_edits": sorted(kept),
        "on_disk_beside_held": sorted(beside),
        "held_deletes": held_deletes,
        # Where each file whose page the store no longer holds goes: a free path in the trash.
        "absent_from_store": absent_from_store,
        "relations_custody": recovery.custody,
        # A file on its way out moves here first. What is left at the end still held bytes that a writer changed.
        "pages_custody": {},
        # Files that a person changed after the export read them, under ``changed/``.
        "changed_during_rollback": [],
        # Pages where a person saved a file in the meantime: it stays, and the store's version is under ``not-installed/``.
        "not_installed": [],
    }
    if aliased_referrers:
        projection.write_file(
            destination, alias_portability.UNREWRITTEN_NAME,
            ((json.dumps(row, sort_keys=True) + "\n").encode("utf-8") for row in aliased_referrers),
            durable=True,
        )

    def write_summary() -> None:
        projection.write_file(
            destination, "export.json", json.dumps(summary, indent=2, sort_keys=True).encode(), durable=True,
        )

    write_summary()
    if found.vacated_relations:
        with held_fs.acquire(projector.anchor(root)).require() as filesystem:
            for rel, receipt in found.vacated_relations.items():
                if receipt is None:
                    _vacate_portable_relation(filesystem, rel, None, None, authority_check)
                else:
                    recovery.remove(filesystem, rel, receipt, authority_check)
    with read.snapshot(root, join_request=False) as view:
        relation_digests = _export_relationships(
            root, view.connection, destination, revision, found, recovery, authority_check,
        )
    if recovery.custody:
        write_summary()
    # The rebuild starts from the store's state: each file that differs gets the store's bytes, and the edit stays in the export.
    replaced = (*found.edited, *found.projected_blocks)
    if replaced or found.deleted:
        summary["pages_custody"] = {rel: _page_slot(rel) for rel in replaced}
        write_summary()
        exported = {
            rel: {hashlib.sha256(versions[rel]).hexdigest() for versions in (kept, beside) if rel in versions}
            for rel in replaced
        }

        def write_remaining() -> None:
            summary["pages_custody"] = {
                rel: slot for rel, slot in summary["pages_custody"].items() if os.path.lexists(root / slot)}
            write_summary()

        try:
            _install_pages(root, conn, destination, found, exported, summary, authority_check)
        except BaseException:
            with suppress(Exception):  # Why a page was refused matters more, and the summary before it names every slot.
                write_remaining()
            raise
        write_remaining()
    for rel, trashed in absent_from_store.items():
        try:
            projector.move_into_custody(root, rel, trashed)
        except (projector.Deferred, held_fs.HeldFsError, OSError) as error:
            reason = getattr(error, "code", None) or f"{type(error).__name__}: {error}"
            raise OpError(
                "VAULT_STORE_TRASH_REFUSED",
                f"{rel} could not be moved to {trashed}: {reason}. Its page is no longer in the "
                "store, so file mode must not find it there; nothing was rolled back",
                f"Make {rel} a regular file that Evermatter can move, and its trash folder writable, "
                "or move the file out of the vault yourself. Then run this command again with a "
                "new export directory; the vault stays in store mode until then.",
            ) from error
    return {
        "directory": str(destination),
        "audit_rows": len(audit),
        "canonicity_rows": len(canonicity_rows),
        "relation_files": relation_files,
        "unit_aliases": summary["unit_aliases"],
        "unrewritten_unit_aliases": summary["unrewritten_unit_aliases"],
        "held_edits": len(kept),
        "on_disk_beside_held": len(beside),
        "held_deletes": len(summary["held_deletes"]),
        "moved_to_trash": len(absent_from_store),
        "changed_during_rollback": len(summary["changed_during_rollback"]),
        "not_installed": len(summary["not_installed"]),
    }, relation_digests


def _page_slot(rel: str) -> str:
    """A free sibling dot name for the file at ``rel``: on its volume, and outside the ownership walk."""
    return f"{rel.rpartition('/')[0]}/.{uuid4().hex}.prior.held".removeprefix("/")


def _install_pages(
    root: Path, conn: sqlite3.Connection, destination: Path, found: Findings, exported: dict[str, set[str]],
    summary: dict, authority_check: Callable[[], None],
) -> None:
    """Put the store's version of each page on disk, and lose no save that lands after the export read the files.

    The current file first moves to its slot by one rename, and only then is compared with ``exported``, the hashes of
    the versions that the export holds, and with Evermatter's own bytes. So a save after the inspection is in the
    slot, and its bytes go to ``changed/<path>``. The store's version is installed only where no file stands: a save
    after the move keeps its path, and the store's version goes to ``not-installed/<path>`` instead.
    A slot goes once the export holds its bytes; one that a writer still changes stays, named in ``pages_custody``.
    A kill between the move and the install leaves the bytes in that slot, and the next run finds the page deleted.
    """
    slots = summary["pages_custody"]
    with held_fs.acquire(projector.anchor(root)).require() as filesystem:
        for rel in (*found.edited, *found.deleted, *found.projected_blocks):
            body, *own = conn.execute(
                "SELECT p.body, p.sha256, m.sha256 FROM store_pages p LEFT JOIN store_manifest m ON m.path = p.path "
                "WHERE p.path = ?", (rel,),
            ).fetchone()
            slot, taken = slots.get(rel), None
            try:
                authority_check()
                if slot is not None:
                    taken = _take_page(filesystem, rel, slot)
                    if taken is None:
                        # The person deleted the file since: the store's version returns, as for an earlier delete.
                        summary["held_deletes"] = sorted({*summary["held_deletes"], rel})
                    elif taken.sha256 not in {*own, *exported[rel]}:
                        unexpected = projector._with_file(filesystem, slot, lambda file: filesystem.read(file).require())
                        assert unexpected is not None
                        projection.write_file(destination / "changed", rel, unexpected, durable=True)
                        summary["changed_during_rollback"].append(rel)
                if not _install_page(filesystem, rel, body, taken, authority_check):
                    projection.write_file(destination / "not-installed", rel, body, durable=True)
                    summary["not_installed"].append(rel)
            except BaseException as error:
                where = _put_back(filesystem, rel, slot)  # A lost lease or an interrupt leaves no page missing either.
                if not isinstance(error, (projector.Deferred, held_fs.HeldFsError, OSError)):
                    raise
                raise _page_refused(rel, where, error) from error
            if taken is not None:
                try:
                    projector._unlink(filesystem, slot, taken, authority_check)
                except (projector.Deferred, held_fs.HeldFsError, OSError):
                    pass  # The bytes are safe where they are, and the summary names the slot.


def _take_page(filesystem: held_fs.HeldFilesystem, rel: str, slot: str) -> projector.OnDisk | None:
    """Move the file at ``rel`` to ``slot``, whatever its bytes are now; None when no file is there."""
    try:
        projector.take_into_custody(filesystem, rel, slot)
    except held_fs.HeldFsError as error:
        if error.code != "MISSING":
            raise
        return None
    return projector.observe(filesystem, slot)


def _install_page(
    filesystem: held_fs.HeldFilesystem, rel: str, body: bytes, taken: projector.OnDisk | None,
    authority_check: Callable[[], None],
) -> bool:
    """Write the store's version at ``rel`` unless a file stands there; return whether it did and was still there.

    An editor that saves by a rename can replace the page between the install and the check after it. Its
    file stays, as one that lands a moment earlier does.
    """
    installed: list[held_fs.StableIdentity] = []
    try:
        projector._publish(
            filesystem, rel, body, None, authority_check, rename_new=True,
            permissions=None if taken is None else taken.permissions, after_install=installed.append,
        )
    except projector.Deferred:
        if not installed:
            raise
        return False
    except held_fs.HeldFsError as error:
        if error.code != ("MISSING" if installed else "DESTINATION_EXISTS"):
            raise
        return False
    return True


def _put_back(filesystem: held_fs.HeldFilesystem, rel: str, slot: str | None) -> str:
    """Move the file in ``slot`` back to ``rel`` if nothing stands there; else return what the person does with it."""
    if slot is None:
        return ""
    try:
        projector.take_into_custody(filesystem, slot, rel)
    except (projector.Deferred, held_fs.HeldFsError, OSError) as kept:
        code = getattr(kept, "code", None)
        if code == "DESTINATION_EXISTS":
            # After an install that a later step failed, the file at the path is the store's own.
            return (" The file at that path now must stay: it is newer, or it is the store's version. "
                    f"{json.dumps(slot)} is the older one that was there before; keep it until you have compared the two.")
        if code != "MISSING":  # Missing: the file never left its path.
            return f" The file that was there is now {json.dumps(slot)}; move it back first."
    return ""


def _page_refused(rel: str, where: str, error: Exception) -> OpError:
    """The refusal for a page that could not be replaced; ``where`` says what to do with a file that stayed in its slot."""
    reason = getattr(error, "code", None) or f"{type(error).__name__}: {error}"
    return OpError(
        "VAULT_STORE_PAGE_REFUSED",
        f"the store's version of {json.dumps(rel)} could not be put on disk: {reason}; the vault stays in store mode",
        f"Make it a regular file in a folder that Evermatter can write, and free disk space if there is none.{where} "
        "Then run this command again with a new export directory, and keep this one: it holds the edits of the "
        "pages that were replaced before it stopped.",
    )


def _export_relationships(
    root: Path,
    conn: sqlite3.Connection,
    destination: Path,
    revision: int,
    found: Findings,
    recovery: _RollbackRelationProjection,
    authority_check: Callable[[], None],
) -> dict[str, str]:
    """Keep each identity and current edge on disk before dropping its canonical rows."""
    if conn.execute(f"SELECT 1 FROM {relationships.unit_source(conn)} LIMIT 1").fetchone() is None:
        return {}
    factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        history = conn.execute(
            "SELECT h.*,r.source_unit_id,r.relation_type,r.target_unit_id,r.target_page_path,r.target_page_ref"
            f" FROM {trusted_views.source(conn, 'store_relationship_history')} h"
            f" JOIN {relationships.edge_source(conn)} r ON r.id=h.relationship_id"
            " ORDER BY h.revision,h.relationship_id,h.action"
        )
        projection.write_file(
            destination, "relationship-history.jsonl",
            ((json.dumps(dict(row), sort_keys=True) + "\n").encode() for row in history),
            durable=True,
        )
    finally:
        conn.row_factory = factory
    reference_paths = []
    digests = {}
    inspected = found.portable_relations
    anchor = held_fs.acquire(projector.anchor(root)).require() if inspected else nullcontext()
    with anchor as filesystem:
        for source, witness in relationship_files.export_pages(conn):
            rel = relationship_files.path_for(source)
            if ownership.relation_source(rel) != source:
                if next(relationships.outgoing_on(conn, source), None) is not None:
                    raise OpError(
                        "INVALID_RELATIONS_FILE", "a stored relationship has an unsafe source path",
                    )
                # Owned source files already include active far-end locators. The explicit
                # export keeps the remaining reference identities without writing beside them.
                reference_paths.append(source)
                continue
            if rel not in inspected or filesystem is None:
                raise _relation_changed(rel)
            with relationship_files.prepare_file(conn, source, revision, canonical_sha256=witness) as artifact:
                assert artifact is not None
                projection.write_file(destination / "relationships", rel, artifact.data.open(), durable=True)
                disk = inspected[rel]
                if rel in found.resuming_relations:
                    if recovery.resume(filesystem, rel, artifact, found.resuming_relations[rel], authority_check) is None:
                        raise _relation_changed(rel)
                elif disk is not None and disk.sha256 == artifact.sha256:
                    authority_check()
                    if projector.witness(filesystem, rel) != disk.version:
                        raise _relation_changed(rel)
                else:
                    recovery.publish(filesystem, rel, artifact, disk, authority_check)
                digests[rel] = artifact.sha256
    if reference_paths:
        rows = conn.execute(
            f"SELECT id,parent_path,anchor,parent_ref FROM {relationships.unit_source(conn)} "
            "WHERE parent_path IN (SELECT value FROM json_each(?)) ORDER BY parent_path,anchor,id",
            (json.dumps(reference_paths),),
        )
        projection.write_file(
            destination, "reference-unit-ids.jsonl",
            ((json.dumps({"id": unit_id, "parent_path": path, "anchor": anchor,
                          "parent_ref": reference}) + "\n").encode()
             for unit_id, path, anchor, reference in rows),
            durable=True,
        )
    return digests


def _verify_exported_relations(root: Path, expected: dict[str, str]) -> None:
    """Observe the managed sidecars once more before committing file mode."""
    if expected:
        rel = "the vault's relations folder"
        try:
            with held_fs.acquire(projector.anchor(root)).require() as filesystem:
                for rel, digest in expected.items():
                    receipt = projector.observe(filesystem, rel)
                    if receipt is None or receipt.sha256 != digest:
                        raise _relation_changed(rel)
        except held_fs.HeldFsError as error:
            raise _relation_changed(rel) from error
    # List membership last so a sidecar created during hashing reaches the cutover check.
    paths = {
        owned.rel for owned in ownership.iter_owned(root, include_relations=True)
        if owned.ownership is ownership.Ownership.RELATIONS
    }
    if changed := paths.symmetric_difference(expected):
        raise _relation_changed(min(changed))


def _vacate_portable_relation(
    filesystem: held_fs.HeldFilesystem,
    rel: str,
    receipt: projector.OnDisk | None,
    custody: str | None,
    authority_check: Callable[[], None],
) -> None:
    expected = None if receipt is None else receipt.version

    def check() -> None:
        authority_check()
        if projector.witness(filesystem, rel) != expected:
            raise _relation_changed(rel, custody)

    try:
        if receipt is not None:
            assert custody is not None
            projector._rename(filesystem, rel, custody, receipt, check)
            displaced = projector.observe(filesystem, custody)
            if displaced is None or (displaced.identity, displaced.sha256) != (receipt.identity, receipt.sha256):
                raise _relation_changed(rel, custody)
        authority_check()
        if projector.witness(filesystem, rel) is not None:
            raise _relation_changed(rel, custody)
    except (projector.Deferred, held_fs.HeldFsError, OSError) as error:
        raise _relation_changed(rel, custody) from error


def _publish_new_relation(
    filesystem: held_fs.HeldFilesystem,
    rel: str,
    artifact: relationship_files.PreparedFile,
    check: Callable[[], None],
) -> projector.OnDisk:
    try:
        return projector._publish(
            filesystem, rel, artifact.data, None, check, sha256=artifact.sha256, rename_new=True,
        )
    except (projector.Deferred, held_fs.HeldFsError, OSError) as error:
        raise _relation_changed(rel) from error


class _RollbackRelationProjection:
    """Keep sidecar replacements recoverable if rollback stops between capture and install."""

    def __init__(self, destination: Path | None, activation_id: str, *, phase: str = "queue") -> None:
        self._destination = destination / "relation-projections" if destination is not None else None
        self._activation_id = activation_id
        self._phase = phase
        self.custody: dict[str, str] = {}

    def publish(
        self, filesystem: held_fs.HeldFilesystem, rel: str, artifact: relationship_files.PreparedFile,
        disk: projector.OnDisk | None, check: Callable[[], None],
    ) -> projector.OnDisk:
        if disk is None:
            return _publish_new_relation(filesystem, rel, artifact, check)
        key, prior, stage = self._slots(rel, artifact.sha256)
        staged = projector.observe(filesystem, stage)
        if staged is None:
            _publish_new_relation(filesystem, stage, artifact, check)
            staged = projector.observe(filesystem, stage)
        if staged is None or staged.sha256 != artifact.sha256:
            raise _relation_changed(stage)
        if projector.witness(filesystem, prior) is not None:
            # An earlier capture owns the stable slot. Preserve this newly present version separately.
            key, prior, _ = self._slots(rel, uuid4().hex)
        self._record(key, rel, prior, disk.sha256, stage=stage, intended_sha256=artifact.sha256)
        _vacate_portable_relation(filesystem, rel, disk, prior, check)
        return self._install(filesystem, rel, prior, stage, staged, check)

    def resume(
        self, filesystem: held_fs.HeldFilesystem, rel: str, artifact: relationship_files.PreparedFile,
        manifest_sha256: str, check: Callable[[], None],
    ) -> projector.OnDisk | None:
        key, prior, stage = self._slots(rel, artifact.sha256)
        receipts = self._receipts(filesystem, prior, stage, manifest_sha256, artifact.sha256)
        if receipts is None:
            return None
        saved, staged = receipts
        if staged is None:
            return None
        self._record(key, rel, prior, saved.sha256, stage=stage, intended_sha256=artifact.sha256)

        def validate_prior() -> None:
            check()
            if projector.witness(filesystem, prior) != saved.version:
                raise _relation_changed(rel, prior)

        return self._install(filesystem, rel, prior, stage, staged, validate_prior)

    def owns_replacement(
        self, filesystem: held_fs.HeldFilesystem, rel: str, artifact: relationship_files.PreparedFile,
        manifest_sha256: str, live_sha256: str | None,
    ) -> bool:
        _, prior, stage = self._slots(rel, artifact.sha256)
        receipts = self._receipts(filesystem, prior, stage, manifest_sha256, artifact.sha256)
        if receipts is None:
            return False
        _, staged = receipts
        return (live_sha256 is None and staged is not None) or (live_sha256 == artifact.sha256 and staged is None)

    @staticmethod
    def _receipts(
        filesystem: held_fs.HeldFilesystem, prior: str, stage: str, prior_sha256: str, intended_sha256: str,
    ) -> tuple[projector.OnDisk, projector.OnDisk | None] | None:
        saved = projector.observe(filesystem, prior)
        if saved is None or saved.sha256 != prior_sha256:
            return None
        staged = projector.observe(filesystem, stage)
        if staged is not None and staged.sha256 != intended_sha256:
            return None
        return saved, staged

    def remove(
        self, filesystem: held_fs.HeldFilesystem, rel: str, disk: projector.OnDisk, check: Callable[[], None],
    ) -> None:
        # An editor can recreate the same bytes after a removal. Give each capture its own slot.
        key, prior, _ = self._slots(rel, uuid4().hex)
        self._record(key, rel, prior, disk.sha256)
        _vacate_portable_relation(filesystem, rel, disk, prior, check)

    def _slots(self, rel: str, revision_witness: str) -> tuple[str, str, str]:
        # Migration can reuse a path and revision. Only this store activation may resume the slot.
        key = hashlib.sha256(f"{self._activation_id}\0{self._phase}\0{rel}\0{revision_witness}".encode()).hexdigest()
        # Sibling dot files stay on the source volume and outside the ownership walk.
        folder = rel.rpartition("/")[0]
        return key, f"{folder}/.{key}.prior.held", f"{folder}/.{key}.stage.held"

    def _record(
        self, key: str, rel: str, prior: str, prior_sha256: str, *,
        stage: str | None = None, intended_sha256: str | None = None,
    ) -> None:
        assert self._destination is not None
        receipt = {
            "phase": self._phase, "path": rel, "custody": prior, "prior_sha256": prior_sha256,
            "stage": stage, "intended_sha256": intended_sha256,
        }
        projection.write_file(
            self._destination, f"{key}.json", json.dumps(receipt, sort_keys=True).encode(), durable=True,
        )
        self.custody[rel] = prior

    @staticmethod
    def _install(
        filesystem: held_fs.HeldFilesystem, rel: str, prior: str, stage: str,
        staged: projector.OnDisk, check: Callable[[], None],
    ) -> projector.OnDisk:
        def validate() -> None:
            check()
            if projector.witness(filesystem, rel) is not None or projector.witness(filesystem, stage) != staged.version:
                raise _relation_changed(rel, prior)

        try:
            projector._rename(filesystem, stage, rel, staged, validate)
            installed = projector.observe(filesystem, rel)
            if installed is None or (installed.identity, installed.sha256) != (staged.identity, staged.sha256):
                raise _relation_changed(rel, prior)
            return installed
        except (projector.Deferred, held_fs.HeldFsError, OSError) as error:
            raise _relation_changed(rel, prior) from error


def _trash_paths(root: Path, rels: list[str]) -> dict[str, str]:
    """A free trash path for each of ``rels``, named as file mode's delete names one."""
    from ..delete_file import free_trash_path, planned_trash_path

    now = datetime.now()
    chosen: dict[str, str] = {}
    taken: set[Path] = set()
    for rel in rels:
        planned = root / planned_trash_path(root, rel, now)
        free = free_trash_path(planned, lambda slot: slot in taken or os.path.lexists(slot))
        taken.add(free)
        chosen[rel] = free.relative_to(root).as_posix()
    return chosen


def _drop_store_mode(tx: sqlite3.Connection, root: Path, *, revision: int, why: str) -> None:
    objects = tx.execute("SELECT name, type FROM store_mode_objects").fetchall()
    # Triggers go first, then indexes, then tables; dropping a virtual table drops its shadow tables with it.
    for kind, statement in (
        ("trigger", "DROP TRIGGER"),
        ("index", "DROP INDEX"),
        ("virtual", "DROP TABLE"),
        ("table", "DROP TABLE"),
    ):
        for name, recorded in objects:
            if recorded == kind:
                tx.execute(f'{statement} IF EXISTS "{name}"')
    for table in _EMPTIED_TABLES:
        tx.execute(f"DELETE FROM {table}")
    for table in _EMPTIED_LINEAGE:
        if tx.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone():
            tx.execute(f"DELETE FROM {table}")  # noqa: S608 - a closed table name
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    tx.execute(
        "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) "
        "VALUES (?, NULL, 'rollback', ?, NULL, ?, ?)",
        (revision, Origin.ROLLBACK.value, why, now),
    )
    tx.execute(
        "UPDATE store_mode SET mode = ?, revision = ?, changed_at = ? WHERE id = 1",
        (mode.FILE_MODE, revision, now),
    )
    marker.clear(tx, root)
    marker.owe_clean_up(tx)
    rederive.clear(tx)


#: An export gives the store file another name, and so does the adoption of a replica that another host published.
_BEFORE_A_NEW_NAME = ("Do that before you run `evermatter collections export` or serve the vault from another host: "
                      "the store file can then get another name, and no command cleans it up there.")


def _compact(writer) -> dict[str, str]:
    """Return the freed pages to the disk, so that no dropped text stays in the store file or in its log.

    VACUUM commits the compacted store to the log. The file keeps the old pages until all of the log is copied over
    them, which is why a checkpoint follows. ``marker.CLEAN_UP_KEY`` goes after both. A stop before it goes costs one
    more compaction.

    A compaction that finds no room leaves the log as long as it grew. The checkpoint after it empties the log, so
    that the vault state, which is on the same disk, can still give up the id.
    """
    compacted = False
    try:
        writer.handle.require_write_authority()  # a statement on the connection itself asks for no lease
        writer.connection.execute("VACUUM")
        compacted = True
        if writer.handle.checkpoint():
            with writer.handle.transaction() as tx:
                marker.clean_up_done(tx)
            return {"vacuum": "done"}
        code = "LOG_IN_USE"
        owed = ("The store is compacted, but another program reads it, so its log could not be emptied and the text "
                "of the dropped pages can still be in its files. Stop every program that reads the store, then run "
                f"this command again. {_BEFORE_A_NEW_NAME}")
    except sqlite3.Error as error:
        code = getattr(error, "sqlite_errorname", None) or type(error).__name__
        with suppress(Exception):
            writer.handle.checkpoint()
        owed = ("The vault serves its files, but the clean-up of the store file did not finish, so the text of the "
                "dropped pages can still be in it. ")
        owed += _DAMAGED_STORE if _damaged(error) else (
            "Make room on the disk of the state root and in the directory for temporary files, then run this command "
            f"again. {_BEFORE_A_NEW_NAME}")
    except (connection.CollectionStoreError, OpError) as error:  # a lease check: before the compaction or after it
        code = error.code
        owed = ("The vault serves its files, but this command lost its right to write to the store before the "
                "clean-up ended, so the text of the dropped pages can still be in the store's files. Stop the service "
                "and every other program that writes to the vault, then run this command again. "
                f"{_BEFORE_A_NEW_NAME}")
    log_events.log_event(log, logging.WARNING, "vault_store_compaction_failed", fields={"code": code})
    return {"vacuum": "done" if compacted else f"failed: {code}", "clean_up": owed}


def _finish(
    root: Path, writer, authority_check, timings: dict[str, float], *, rebuild: bool = True,
) -> dict:
    """After the commit: compact the store, drop the id, and bring the sidecars current with their owners.

    The id goes last of the first two. A run that stops before or inside the compaction then leaves
    ``mode.INTERRUPTED_ROLLBACK``, which this command and a cell's next start finish. A compaction that fails does
    not keep the id, because a release that does not know the id refuses the vault: ``marker.CLEAN_UP_KEY`` keeps
    that debt. A lost writer lease does keep it: only the lease's holder may change the vault state that records
    the id. The vault then serves its files in ``mode.INTERRUPTED_ROLLBACK`` as well.

    Each step's outcome is reported. A failure does not undo the rollback, which already committed; a rerun
    repeats the compaction, the id and the rebuilds.
    """
    started = time.perf_counter()
    report: dict = _compact(writer)
    timings["vacuum_s"] = time.perf_counter() - started
    try:
        _drop_id(root, authority_check)
    except OpError as error:
        report["compatibility_id"] = f"retained: {error.code}"
    started = time.perf_counter()
    if not rebuild:
        left = "pending: the service rebuilds it at its first start"
        report["sidecars"] = {"lexical": left, "graph": left, "references": left}
        return {**report, "timings": {name: round(seconds, 2) for name, seconds in timings.items()}}
    report["sidecars"] = {
        "lexical": _rebuild_lexical(root),
        "graph": _rebuild_graph(root),
        "references": _rebuild_references(root),
    }
    timings["rebuild_s"] = time.perf_counter() - started
    return {**report, "timings": {name: round(seconds, 2) for name, seconds in timings.items()}}


def _rebuild_lexical(root: Path) -> str:
    """Reconcile the lexical sidecar with the files that the projection rewrote, then ask its owner whether it serves them.

    The owner's atomic rebuild trusts the freshness registry, which saw none of the projection's writes, so it
    declines until something reconciles: its reconcile seam is the one that heals an edit made around the system.
    """
    try:
        lexstore.ensure_fresh(root)
        proof = lexstore.runtime_retrieval_catalog_proof(
            root, require_live_projection=False, schedule_repair=False
        )
    except Exception as error:  # noqa: BLE001 - the service rebuilds a sidecar that this could not
        return f"pending: {type(error).__name__}"
    return "current" if proof else "pending: the index does not yet prove current"


def _rebuild_graph(root: Path) -> str:
    try:
        built = epistemic_graph.EpistemicGraphIndex(root).rebuild_all()
    except Exception as error:  # noqa: BLE001 - the service rebuilds a sidecar that this could not
        return f"pending: {type(error).__name__}"
    return "disabled" if built.get("disabled") else "rebuilt"


def _rebuild_references(root: Path) -> str:
    try:
        memory_refs.ReferenceIndex(root).rebuild_all()
    except Exception as error:  # noqa: BLE001 - the service rebuilds a sidecar that this could not
        return f"pending: {type(error).__name__}"
    return "rebuilt"
