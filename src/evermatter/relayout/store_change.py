"""Build the canonical store change from one checked relayout plan."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Collection
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from sqlite3 import Connection

from .. import extraction_parts, kbdir, layout, pointer_write, relayout_record, vault
from ..cli_ops import OpError
from ..collection_store import authority, chain, connection, replica, views
from ..collection_store.writer import CollectionWriter
from ..header_links import quoted_text
from ..vault_store import (
    availability,
    derivation,
    name_mention_pass,
    projector,
    read,
    rederive,
    relayout_rows,
    scope_pass,
    sensitivity_lineage,
    write,
)
from . import (
    collection_move,
    disclosure,
    disk_entries,
    inventory,
    journal,
    part_move,
    preflight,
    repoint,
    reverse_links,
)
from .facts import INGESTED_INTO
from .links import LinkEdit
from .plan import READ_KEY, RelayoutPlan
from .pointers import PointerEdit
from .sampled import SAMPLE_LIMIT

#: The audit's key for the sensitivity classes of every item before the move, each item under its new path. The commit
#: writes it, so a run that resumes after a stop compares with the same classes.
CLASSES = "sensitivity_classes"
#: The audit's key for the last owner assessment of a removed item before the move (`_lost_classes`).
ASSESSED = "sensitivity_assessed"
#: The audit's key of a move that took back one whose pages did not all derive. The graph in its backup is incomplete.
UNDERIVED = "takes_back_underived"
#: How each command goes on after a move that lost a class.
REVERT_IT = "Keep the service stopped and run store-mode relayout --revert, which gives every lost class back."
#: How the owner goes on from a page that does not derive, while no marker keeps the service out.
REPAIR_IT = (
    "Start the service, repair what does not derive and write it again, stop the service, back up the store again, "
    "then run the relayout again."
)


@dataclass(frozen=True, slots=True)
class Prepared:
    change: write.StoreChange
    transfer: write.LayoutTransfer
    pointer_writes: tuple[pointer_write.PointerWrite, ...]


def land(
    writer: CollectionWriter, draft: RelayoutPlan, backup: Path | None, *, reason: str,
    preview_digest: str | None = None, replaces: journal.Pending | None = None,
) -> journal.Pending:
    """Publish the marker and commit the prepared store change once under the offline writer.

    `replaces` is the marker of a finished move that this one takes back before that move admits a reader. No other
    marker stands: a run withdraws one without a commit first (`journal.withdraw`). The store owes no derived row
    (`settle`): the move compares the classes that each item holds before and after it, and an owed recheck holds a
    class that it would remove without any move. A move that takes one back compares with the classes from before that
    one, so it may start from pages that do not derive.
    """
    root = Path(writer.root)
    if journal.load(root) != replaces:
        raise OpError("RELAYOUT_MARKER_CHANGED", "Another relayout is pending. Run store-mode relayout again.")
    with layout.relayout_recovery(root):
        with read.snapshot(root) as view:
            if backup is None:
                raise OpError("RELAYOUT_BACKUP_REQUIRED", "Supply a backup of this store before applying the relayout.")
            availability.require_no_governance_catalog(root)
            preflight.require_plan(draft)
            revision = preflight.require_store(root, view.connection, backup, derived=replaces is None)
            if replaces is None and _owes_derivation(view.connection, root):
                raise OpError(
                    "RELAYOUT_DERIVATION_PENDING",
                    "Start the service until its background work ends, stop it, back up the store again, then run the relayout again.",
                )
            preflight.require_files(root, view, behind_marker=replaces is not None)
            pending = journal.Pending.create(root, draft.current, draft.target, revision, replaces)
            try:
                prepared = build(
                    root, draft, view, operation=pending.operation, reason=reason,
                    takes_back=None if replaces is None else replaces.operation,
                )
            except pointer_write.PointerWriteError as error:
                raise OpError(error.code, error.reason) from error
            try:
                pointer_write.require_preview(
                    draft.moved, prepared.pointer_writes, preview_digest,
                    preview_call=f"store-mode relayout --plan --target {draft.target.value}",
                )
            except pointer_write.PointerWriteError as error:
                raise OpError(error.code, error.reason.replace("`preview_digest`", "`--preview-digest`")) from error
        journal.write_new(root, pending, writer.handle.require_write_authority, replaces=replaces)
        write.commit(writer, prepared.change, layout_transfer=prepared.transfer)
    return pending


def settle(writer: CollectionWriter) -> str | None:
    """Derive what the store owes: every page first, because the lineage waits for that pass.

    Return the page that does not derive, with its error, or None when every one did. A file that cannot be read is no
    such page: the store counts it as unknown.
    """
    root = Path(writer.root)
    failed: Exception | None = None
    # A batch that fails rolls back. The second walk takes one page at a time, so it stops at the page that fails.
    for pages in (None, 1):
        try:
            while rederive.settle(root, writer, pages=pages) == rederive.ADVANCED:
                pass
            while sensitivity_lineage.settle(root, writer) == rederive.ADVANCED:
                pass
            return None
        except (OpError, connection.CollectionStoreError):
            raise
        except Exception as error:  # noqa: BLE001 - any content can fail a parser, and the refusal names it
            failed = error
    if rederive.pending(writer.connection, root) == rederive.IDLE:
        # The lineage raises once every part that can derive has done so, and the first page that still owes it failed.
        errors = failed.exceptions if isinstance(failed, ExceptionGroup) else (failed,)
        owed = sensitivity_lineage.page_debt(writer.connection, 1)
        what = f"The sensitivity of {owed[0]}" if owed else "The sensitivity of a row or a file"
        return f"{what} does not derive: {'; '.join(map(str, errors))}."
    return f"{rederive.next_page(writer.connection, root)} does not derive: {failed}."


def require_settled(writer: CollectionWriter) -> None:
    """Derive what the store owes before a marker stands, because the repair of a page needs the running service."""
    if failed := settle(writer):
        raise OpError("RELAYOUT_DERIVATION_PENDING", f"{failed} {REPAIR_IT}")


def _owes_derivation(conn: Connection, root: Path) -> bool:
    return (_queued_derivation(conn) is not None or rederive.pending(conn, root) != rederive.IDLE
            or sensitivity_lineage.pending(conn, root, retries=False) == rederive.READY)


def _queued_derivation(conn: Connection) -> str | None:
    row = conn.execute("SELECT path FROM store_derivation_queue ORDER BY path LIMIT 1").fetchone()
    return None if row is None else row[0]


def finish_projection(writer: CollectionWriter, pending: journal.Pending) -> None:
    """Drain the committed move while the marker still excludes every other reader."""
    root = Path(writer.root)
    with layout.relayout_recovery(root):
        with read.snapshot(root) as view:
            destination = _committed_managed(root, pending, view)
        # Nobody can resolve a hold while the marker keeps the service out, so the file itself answers it.
        projector.answer_holds(root, writer)
        unsettled = projector.drain(root, writer, destination=destination)
        with writer.handle.transaction(collection_free=True) as tx:
            preflight.require_nothing_held(tx)
            preflight.require_projection_empty(tx, unsettled)
            relayout_rows.record_projection_mtimes(tx, pending.basis + 1)


def _committed_managed(root: Path, pending: journal.Pending, view: read.StoreSnapshot) -> kbdir.Managed:
    if journal.load(root) != pending:
        raise OpError("RELAYOUT_MARKER_CHANGED", "The pending relayout marker changed during recovery.")
    if not pending.is_committed(view):
        raise OpError("RELAYOUT_NOT_COMMITTED", "Commit the store change before resuming the relayout.")
    # The disk reader may still see the source layout. The committed page names the target.
    record_path = f"{layout.schema_folder(pending.target)}/{layout.RECORD_NAME}"
    page = view.page(record_path)
    if page is None:
        raise OpError("RELAYOUT_LAYOUT_CHANGED", "The store has no layout record at the pending destination.")
    record = layout._parse_record(page.body.decode("utf-8"), record_path, root)
    if record.layout is not pending.target:
        raise OpError("RELAYOUT_LAYOUT_CHANGED", "The committed layout disagrees with the pending relayout record.")
    return kbdir.Managed(record.layout, record.unmanaged)


def recovery_marker(root: Path, pending: journal.Pending) -> dict:
    """The committed collection authority before any recovery step may take a writer."""
    with layout.relayout_recovery(root), read.snapshot(root) as view:
        target = _committed_managed(root, pending, view)
        collection = journal.read_audit(view, pending).get("collection_authority")
        if collection is None:
            raise OpError("RELAYOUT_COLLECTION_MARKER_CHANGED", "Recover the collection authority recorded by this relayout.")
        return collection_move.recover_authority(root, view.connection, pending.source, target, collection)


def finish_disk_entries(writer: CollectionWriter, pending: journal.Pending) -> None:
    """Move the disk-owned inputs after projection, while the marker excludes readers."""
    root = Path(writer.root)
    check = writer.handle.require_write_authority
    with layout.relayout_recovery(root), read.snapshot(root) as view:
        _require_projected(root, pending, view)
        audit = journal.read_audit(view, pending)
        collection = audit.get("collection_authority")
        target = None
        retained = {}
        if collection is not None:
            if not isinstance(collection, dict) or not isinstance(digest := collection.get("replica_sha256"), str):
                raise OpError("RELAYOUT_AUDIT_INVALID", "Recover the replica digest in the relayout audit before continuing.")
            destination = layout.managed_of(root)
            if destination.layout is not pending.target:
                raise OpError("RELAYOUT_LAYOUT_CHANGED", "Restore the projected layout before admitting collections.")
            target = collection_move.recover_authority(root, view.connection, pending.source, destination, collection)
            retained = collection.get("retained_destination", {})
    if target is not None and not collection_move.authority_installed(
        root, pending.target, target, retained=retained.get("marker_sha256"),
    ):
        # The marker follows the seed. A resumed operation may already have published a newer replica there.
        disk_entries.copy_replica(root, pending.source, pending.target, digest, check, retained=retained.get("replica_sha256"))
    disk_entries.move(root, pending.source, pending.target, pending.disk, check)
    collection_move.install_files(root, pending.source, pending.target, audit["file_manifests"], check)
    part_move.finish(root, audit["part_moves"], check)
    if target is not None:
        collection_move.install_authority(
            root, pending.source, pending.target, collection["previous_sha256"], target, check,
            retained=retained.get("marker_sha256"),
        )


def _require_projected(root: Path, pending: journal.Pending, view: read.StoreSnapshot) -> None:
    if journal.load(root) != pending:
        raise OpError("RELAYOUT_MARKER_CHANGED", "The pending relayout marker changed during recovery.")
    if not pending.is_committed(view):
        raise OpError("RELAYOUT_NOT_COMMITTED", "Commit the store change before finishing the relayout.")
    preflight.require_projection_empty(view.connection)


def finish_derivation(writer: CollectionWriter, pending: journal.Pending, *, reversing: bool = False) -> dict:
    """Derive every page again under the projected layout and its installed policy, then prove who may read the vault.

    A move to `root` stops when an item lost a class. A move back must never stop there, because no command leads on
    from it, so it gives the class back. `reversing` finishes a move that the same run takes back: no reader sees it,
    so neither a class that it lost nor a page that does not derive stops the run that restores it. That run compares
    with the classes in this move's audit, so an audit without them must derive. Return the classes that the move added
    or gave back, and the files that came or went since the plan.
    """
    root = Path(writer.root)
    with layout.relayout_recovery(root), read.snapshot(root) as view:
        _require_projected(root, pending, view)
        audit = journal.read_audit(view, pending)
        collection = audit.get("collection_authority")
        moved = {row.old_path: row.new_path for row in journal.placed_rows(view, pending)}
        reverted = audit.get("reverts")
        restored = {} if reverted is None else journal.committed_audit(view, reverted).get("retired", {})
    disk_entries.require_moved(root, pending.source, pending.target, pending.disk)
    revertible = pending.target is layout.Layout.ROOT and CLASSES in audit
    passes_over = reversing and revertible
    go_on = "Run the same command again. If it stops here again: " + (
        "run store-mode relayout --revert, which does not need it." if revertible else disk_entries.RESTORE_IT
    )
    with layout.relayout_recovery(root):
        destination = layout.bind(root)
        if destination.layout is not pending.target:
            raise OpError("RELAYOUT_LAYOUT_CHANGED", "Restore the projected layout record before deriving the relayout.")
        disclosure.require_basis(root, audit["disclosure_basis"], audit.get(disclosure.POLICY_FILES))
        if collection is not None:
            collection_move.require_authority(root, destination, collection["target"])
            with read.snapshot(root) as view:
                preflight.require_views_unchanged(root, view.connection)
            views.drain_pending(writer)
            with read.snapshot(root) as view:
                preflight.require_collection_projection_empty(view.connection)
        with derivation.scope(root):
            derivation.started(root, writer)
        drained = derivation.drain(root, writer)
        # Class scopes read the lineage at the new paths. Their pass cannot settle while that lineage is owed.
        if (failed := settle(writer)) and not passes_over:
            raise OpError("RELAYOUT_DERIVATION_PENDING", f"{failed} {go_on}")
        kept = _give_lost_classes_back(writer, audit) if pending.target is layout.Layout.NESTED else []
        retry = scope_pass.Retry()
        # A completed sweep can still owe a retry for rows it observed before the lineage settled.
        while scope_pass.pending(writer.connection, root, retry) == rederive.READY:
            scope_pass.settle(root, writer, retry)
        with read.snapshot(root) as view:
            queued = _queued_derivation(view.connection)
            if queued is not None and not passes_over:
                raise OpError("RELAYOUT_DERIVATION_PENDING", f"{queued} did not derive. {go_on}")
            walks = name_mention_pass.figures(view.connection, derivation.ATTEMPTS)
            owed = drained.failed or walks != (0, 0) or _owes_derivation(view.connection, root) or (
                scope_pass.pending(view.connection, root, retry) != rederive.IDLE
            )
            if drained.stopped or (owed and not passes_over):
                raise OpError("RELAYOUT_DERIVATION_PENDING", f"The derivation did not finish. {go_on}")
            if not reversing:
                require_classes(
                    view.connection, audit, go_on=REVERT_IT if pending.target is layout.Layout.ROOT else disk_entries.RESTORE_IT,
                )
            added = sensitivity_lineage.added_classes(view.connection, audit[CLASSES]) if CLASSES in audit else []
            report = {
                name: _class_sample(view.connection, found)
                for name, found in (("classes_added", added), ("classes_given_back", kept)) if found
            }
        report.update(require_membership(root, audit, moved, restored))
    return report


def require_membership(root: Path, audit: dict, moved: dict[str, str], restored: Collection[str]) -> dict:
    """Prove who may read the vault after a move, and report each file that came or went since the plan.

    One that came stands where it stood. Below the former managed folder of a `root` vault only the unrestricted owner
    reads it (`layout.at_former_place`).
    """
    came, gone = disclosure.require_membership(root, audit, moved, restored)
    with read.snapshot(root) as view:
        came = sorted({*came, *inventory.unheld_files(root, view.connection)})
    return {
        name: {"count": len(files), "sample": files[:SAMPLE_LIMIT], "note": note}
        for name, files, note in (
            ("files_not_placed", came, "The relayout left these files where they are. The service takes in the ones that lie "
                                       "in its managed folder."),
            ("files_gone", gone, "Another program removed these files during the relayout. They were outside the managed "
                                 "folder, so no copy is in the store."),
        ) if files
    }


def _lost_classes(conn: Connection, audit: dict) -> list[tuple[str, str]]:
    """Each class that an item held before the move and holds no longer, by item key.

    The owner releases a class by assessing a removed item, which no move does. So a class that an assessment after the
    move released is not compared. The audit of an earlier release recorded no classes to compare with.
    """
    released = sensitivity_lineage.released_since(conn, audit.get(ASSESSED, 0))
    return sensitivity_lineage.lost_classes(
        conn, {cls: items for cls, items in audit.get(CLASSES, {}).items() if cls not in released},
    )


def _give_lost_classes_back(writer: CollectionWriter, audit: dict) -> list[tuple[str, str]]:
    with writer.handle.transaction() as tx:
        lost = _lost_classes(tx, audit)
        sensitivity_lineage.keep_classes(tx, lost)
    return lost


def _class_sample(conn: Connection, found: list[tuple[str, str]]) -> dict:
    return {"count": len(found), "sample": [
        {"item": sensitivity_lineage.item_label(conn, key), "class": cls} for key, cls in found[:20]
    ]}


def require_classes(conn: Connection, audit: dict, *, go_on: str) -> None:
    """Refuse a move after which an item lacks a sensitivity class that it held before. `go_on` says what to do then.

    An added class is allowed: it withholds more.
    """
    lost = _lost_classes(conn, audit)
    if not lost:
        return
    found = _class_sample(conn, lost)
    first = found["sample"][0]
    raise OpError(
        "RELAYOUT_CLASS_LOST",
        f"{first['item']} no longer holds the sensitivity class {first['class']} that it held before the relayout, and "
        f"{len(lost) - 1} more such losses exist. {go_on}",
        details={"lost": found["sample"], "lost_count": found["count"]},
    )


def _link_texts(draft: RelayoutPlan) -> tuple[tuple[str, str, str], ...]:
    """Each link text that the move writes over another one, with the old path of its page.

    A link that becomes plain text has no new spelling.
    """
    found = [(edit.page, edit.old, edit.new) for edit in draft.pointers.edits if edit.field == INGESTED_INTO]
    for edit in (*draft.links.edits, *draft.collection_links.edits):
        if edit.unlinks:
            continue
        found.append((edit.page, edit.old, edit.new))
        if edit.region == "frontmatter":
            # The edit holds the text as YAML writes it and not the quote around it, so each quote's reading counts.
            for quote in "'\"":
                old, new = quoted_text(quote, edit.old), quoted_text(quote, edit.new)
                if old is not None and new is not None:
                    found.append((edit.page, old, new))
    return tuple(dict.fromkeys(found))


def build(
    root: Path, draft: RelayoutPlan, view: read.StoreSnapshot, *, operation: str, reason: str,
    takes_back: str | None = None,
) -> Prepared:
    """Prepare page moves, binary moves and the two records from the plan's store revision.

    `takes_back` is the operation of an unfinished move that this one reverts. No reader saw that move, so this one
    owes the classes from before it, and not those that it left.
    """
    reading = draft.diagnostics.get(READ_KEY)
    if not isinstance(reading, dict) or reading.get("store_revision") != view.revision:
        raise OpError("RELAYOUT_STORE_CHANGED", "Run relayout --plan again against the current store revision.")
    basis = draft.disclosure.basis if draft.disclosure is not None else None
    disclosure.require_basis(root, basis, go_on="Run the same command again.")
    earlier = None if takes_back is None else journal.committed_audit(view, takes_back).get(CLASSES)
    underived = takes_back is not None and _owes_derivation(view.connection, root)
    classes = sensitivity_lineage.held_classes(view.connection) if earlier is None else earlier
    prefix = kbdir.managed_join("", layout=draft.current)
    pages = list(view.pages(prefix))
    binaries = list(view.binaries(prefix))
    missing = ({page.path for page in pages} | {binary.path for binary in binaries}) - draft.moved.keys() - set(draft.retired)
    if missing:
        raise OpError("RELAYOUT_UNMAPPABLE", f"The plan has no destination for {min(missing)}.")

    old_schema, new_schema = layout.schema_folder(draft.current), layout.schema_folder(draft.target)
    old_history = f"{old_schema}/{relayout_record.RECORD_NAME}"
    old_layout = f"{old_schema}/{layout.RECORD_NAME}"
    unmanaged = tuple(sorted(item.name for item in draft.outside)) if draft.target is layout.Layout.ROOT else ()
    planned_records = {old_layout: layout.record_text(draft.target, unmanaged).encode()}

    links: dict[str, list[LinkEdit]] = defaultdict(list)
    for edit in draft.links.edits:
        links[edit.page].append(edit)
    pointers: dict[str, list[PointerEdit]] = defaultdict(list)
    for edit in draft.pointers.edits:
        pointers[edit.page].append(edit)
    bodies = view.bodies({*links, *pointers, old_history, *draft.retired})
    planned_records[old_history] = relayout_record.with_relayout(
        bodies.get(old_history), operation,
        (
            (draft.facts[path].exomem_id if path in draft.facts else None, path, draft.moved[path])
            for path in sorted(draft.moved)
        ),
        reverts=draft.reverts,
    )

    moves: list[write.PageMove] = []
    puts: list[write.PagePut] = []
    proofs: list[tuple[pointer_write.PointerWrite, str]] = []
    inverses: dict[str, list[dict]] = {}
    link_images = {}
    scalar_positions = {}
    history = {} if draft.reverts is None else journal.committed_audit(view, draft.reverts)
    expectations: dict[str, write.Expect] = {}
    deletes: list[write.PageDelete] = []
    retired: dict[str, dict[str, str]] = {}
    for page in pages:
        current = page.path
        if current in draft.retired:
            # The audit keeps the page's exact bytes, which the revert writes back and the verify compares.
            expectations[current] = write.Expect(revision=page.revision, sha256=page.sha256)
            deletes.append(write.PageDelete(current))
            retired[current] = journal.keep_page(page.sha256, bodies[current])
            continue
        destination = draft.moved[current]
        body = planned_records.pop(current, None)
        if current in links or current in pointers:
            old = bodies[current]
            restore = repoint.recorded_scalars(history, draft.restored_from.get(current))
            body, inverse = repoint.prepare(current, old, links=links[current], pointers=pointers[current], restore=restore)
            inverses[current] = [asdict(edit) for edit in inverse]
            if links[current]:
                link_images[current] = reverse_links.capture_links(body, links[current], inverse)
            if pointers[current]:
                scalar_positions[current] = repoint.scalar_positions(body, inverse)
            if body != old and vault.in_append_only_tree(current, layout=draft.current):
                proof = _prove_repoints(root, draft, current, old, body, links[current], pointers[current], reason)
                proofs.append((replace(proof, path=destination), pointer_write.new_record_id()))
        expectations[current] = write.Expect(revision=page.revision, sha256=page.sha256)
        if current != destination:
            expectations[destination] = write.Expect(absent=True)
            moves.append(write.PageMove(current, destination, body=body))
        elif body is not None:
            puts.append(write.PagePut(destination, body))

    for current, body in planned_records.items():
        destination = f"{new_schema}/{Path(current).name}"
        expectations[destination] = write.Expect(absent=True)
        puts.append(write.PagePut(destination, body))
    for path, body in journal.kept_pages(history, draft.restored).items():
        expectations[path] = write.Expect(absent=True)
        puts.append(write.PagePut(path, body))

    binary_moves = []
    for binary in binaries:
        destination = draft.moved[binary.path]
        if binary.path == destination:
            continue
        expectations[binary.path] = write.Expect(revision=binary.revision, sha256=binary.sha256)
        expectations[destination] = write.Expect(absent=True)
        binary_moves.append(write.BinaryMove(binary.path, destination, binary.sha256, binary.size))

    def prove_part(path: str, original: bytes, updated: bytes, part_links: list[LinkEdit], part_pointers: list[PointerEdit]):
        if vault.in_append_only_tree(path, layout=draft.current):
            proof = _prove_repoints(root, draft, path, original, updated, part_links, part_pointers, reason)
            proofs.append((replace(proof, path=draft.moved[path]), pointer_write.new_record_id()))

    source_layout = layout.managed_of(root)
    parts = part_move.prepare(root, draft, source_layout, prove_part, history)
    audit = {
        "schema_version": 1,
        "source": draft.current.value,
        "target": draft.target.value,
        "basis": view.revision,
        "disclosure_basis": basis,
        disclosure.POLICY_FILES: disclosure.policy_files(root),
        disclosure.DISK_MEMBERSHIP: draft.disclosure.disk_membership if draft.disclosure is not None else {},
        "scope_membership": draft.disclosure.scope_membership if draft.disclosure is not None else None,
        "tier_membership": draft.disclosure.tiers.membership if draft.disclosure is not None else None,
        "path_authority": draft.disclosure.authority.membership if draft.disclosure is not None else None,
        "binding_membership": draft.disclosure.binding_membership(draft.target) if draft.disclosure is not None else {},
        CLASSES: sensitivity_lineage.moved_classes(classes, draft.moved, gone=draft.retired),
        ASSESSED: sensitivity_lineage.last_assessment(view.connection),
        UNDERIVED: underived,
        "links": [asdict(edit) for edits in links.values() for edit in edits],
        "pointers": [asdict(edit) for edits in pointers.values() for edit in edits],
        "inverse_edits": inverses,
        "link_images": link_images,
        "scalar_positions": scalar_positions,
        "reverts": draft.reverts,
        "restored_from": {page: prior for page, prior in draft.restored_from.items() if pointers.get(page)},
        "part_moves": parts,
        "retired": retired,
        "governed_pointer_writes": [pointer_write.record_document(proof, record_id) for proof, record_id in proofs],
    }
    destination = kbdir.Managed(draft.target, unmanaged)
    previous = None
    collection_transfer = None
    manifest_origins = []
    if (marker := authority.read_marker(root)) is not None:
        retained = {}
        last = journal.latest_audit(view)
        if last is not None:
            _, last_audit = last
            if (last_audit.get("source"), last_audit.get("target")) == (draft.target.value, draft.current.value):
                prior = last_audit.get("collection_authority", {})
                retained = {"marker_sha256": prior.get("previous_sha256"), "replica_sha256": prior.get("replica_sha256")}
        collection_move.require_marker_destination(root, draft.target, retained.get("marker_sha256"))
        digest = replica.relayout_predecessor(view.connection)
        disk_entries.require_replica(root, draft.current, draft.target, digest, retained=retained.get("replica_sha256"))
        previous = authority.parse_marker(root, marker)
        target = authority.parse_marker(
            root, json.dumps(authority.relayout_marker(previous, draft.current, draft.target)), managed=destination,
        )
        manifests = collection_move.prepare(
            root, view.connection, previous, target, draft.moved, source=source_layout, destination=destination,
            history=history.get("collection_authority", {}).get("manifests", {}),
            link_edits=draft.collection_links.edits,
        )
        projections = authority.relayout_projection_paths(
            view.connection, previous, target, root=root, source=source_layout, destination=destination,
        )
        for manifest in manifests:
            if draft.moved.get(manifest.before.path) != manifest.after.path:
                raise OpError("RELAYOUT_COLLECTION_PATH", f"Resolve the placement of {manifest.before.path} before relayout.")
        for path, target_path in projections.items():
            if draft.moved.get(path, target_path) != target_path:
                raise OpError("RELAYOUT_COLLECTION_PATH", f"Keep {path} within its collection before relayout.")
        collection_transfer = collection_move.Transfer(
            manifests, projections, target, hashlib.sha256(marker).hexdigest(), chain.recorded_head(view.connection),
            retained_marker=retained.get("marker_sha256"),
        )
        versions = dict(view.connection.execute("SELECT collection_id, manifest_version FROM collections"))
        manifest_origins = [
            relayout_record.manifest_origin_entry(
                move.before.collection_id, versions[move.before.collection_id], move.before.path, source_layout,
            )
            for move in manifests
        ]
        audit["collection_authority"] = {
            "previous_sha256": collection_transfer.previous_sha256,
            "previous_head": collection_transfer.previous_head,
            "previous_unmanaged": source_layout.unmanaged,
            "replica_sha256": digest,
            "retained_destination": retained,
            "target": target,
            "manifests": {
                move.before.collection_id: {
                    "previous_path": move.before.path,
                    "previous_version": versions[move.before.collection_id],
                    "previous_sha256": move.before.manifest_version.hash,
                    "target_sha256": move.after.manifest_version.hash,
                    "inverse_edits": [asdict(edit) for edit in move.inverse],
                    "scalar_positions": repoint.scalar_positions(move.body, move.inverse) if move.inverse else [],
                    "link_image": move.link_image,
                }
                for move in manifests
            },
            # A logical view, such as a log frame, may have no file to list in the relayout record.
            "additional_projections": {path: new for path, new in projections.items() if path not in draft.moved},
        }
    file_manifests = collection_move.prepare_files(root, draft, previous, destination, history)
    audit["file_manifests"] = file_manifests
    declaration_paths = set(file_manifests)
    if collection_transfer is not None:
        declaration_paths.update(move.before.path for move in collection_transfer.manifests)
    for edit in draft.collection_links.edits:
        if edit.page not in declaration_paths and extraction_parts.source_page_for(PurePosixPath(edit.page)) is None:
            raise OpError("RELAYOUT_COLLECTION_LINK_PENDING", f"Resolve the collection-owned link edit in {edit.page} before relayout.")
    return Prepared(
        write.StoreChange(
            write.Origin.GOVERNED, reason, puts=tuple(puts), moves=tuple(moves), deletes=tuple(deletes),
            binary_moves=tuple(binary_moves), expect=expectations,
            refresh=(
                *(draft.moved[path] for path in file_manifests),
                *(f'{move["target"]}/{leaf}' for move in parts.values() for leaf in move["pages"]),
            ),
            meta_entries=(
                (relayout_record.COMMITTED_OPERATION, operation),
                (relayout_record.audit_key(operation), json.dumps(audit, ensure_ascii=False, sort_keys=True)),
                *manifest_origins,
            ),
        ),
        write.LayoutTransfer(
            source_layout, destination, view.revision, draft.moved, _link_texts(draft), collection_transfer,
        ),
        tuple(proof for proof, _ in proofs),
    )


def _prove_repoints(
    root: Path, draft: RelayoutPlan, current: str, before: bytes, after: bytes,
    links: list[LinkEdit], pointers: list[PointerEdit], reason: str,
) -> pointer_write.PointerWrite:
    # The planner resolved each rewritten target against the destination namespace.
    pairs = {(vault.split_wikilink_target(edit.old)[0], vault.split_wikilink_target(edit.new)[0]) for edit in links}
    original = before.decode("utf-8")
    path_values: dict[str, list[pointer_write.PathValue]] = defaultdict(list)
    for edit in repoint.pointer_declarations(current, original, pointers):
        # A frontmatter locator starts at a mapping key, which YAML gives as text.
        field, *locator = edit.locator
        path_values[str(field)].append((tuple(locator), edit.old, edit.new))
    return pointer_write.plan(
        root, current, original, after.decode("utf-8"),
        pointer_write.Declared(
            fields=path_values.keys(), moves=draft.moved,
            path_values={field: tuple(values) for field, values in path_values.items()},
        ),
        reason=reason, same_page=lambda old, new: (old, new) in pairs,
    )
