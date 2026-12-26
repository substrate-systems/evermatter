"""Run an offline relayout or verify the latest committed move against its backup."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from .. import held_fs, kbdir, layout, state_migration, state_paths
from ..cli_ops import OpError
from ..collection_store import admission, authority, chain, connection, custody, owner, replica
from ..vault_store import availability, mode, read
from . import disk_entries, journal, plan, store_change, verify


def _finish(session, token, writer, pending: journal.Pending, *, reversing: bool = False) -> dict:
    """Run the phases after the commit, then admit readers.

    `reversing` finishes a move only for the revert that follows in the same run. The marker stays, so no reader sees
    a layout that is about to go, and that revert's own marker replaces it.
    """
    availability.require_no_governance_catalog(writer.root)
    store_change.finish_projection(writer, pending)
    store_change.finish_disk_entries(writer, pending)
    classes = store_change.finish_derivation(writer, pending, reversing=reversing)
    published = admission.publish_current_epoch(session, writer, token)
    if published.status != "published":
        raise OpError(
            "RELAYOUT_PUBLICATION_PENDING", "Finish publishing the collection replica with relayout --apply.",
            details={"publication": published.status, "reason": published.reason},
        )
    with read.snapshot(writer.root) as view:
        vacated = disk_entries.vacated_folders(writer.root, pending.source, (row.old_path for row in journal.placed_rows(view, pending)))
    disk_entries.remove_empty_folders(writer.root, vacated, writer.handle.require_write_authority)
    if not reversing:
        journal.clear(writer.root, pending, writer.handle.require_write_authority)
    return {
        "outcome": f"The vault now uses the {pending.target.value} layout.",
        "status": "relayout_complete",
        "operation": pending.operation,
        "layout": pending.target.value,
        **classes,
    }


def _taken_back(standing: journal.Pending | None, target: layout.Layout) -> bool:
    """Whether a run towards `target` reverts the committed move of the marker `standing`, and not only finishes it."""
    return standing is not None and standing.target is layout.Layout.ROOT and target is layout.Layout.NESTED


def _require_unused_backup(root: Path, backup: Path | None) -> Path:
    if backup is None or backup.exists() or backup.is_symlink():
        raise OpError("RELAYOUT_BACKUP_REQUIRED", "Give --backup an unused filename for the pre-revert backup.")
    if not custody.verify_backup_destination(root, backup).verified:
        raise OpError("RELAYOUT_BACKUP_REQUIRED", "Keep the pre-revert backup outside the vault and store directory.")
    return backup


def apply_route(
    root: Path, target: layout.Layout, *, backup: Path | None, reason: str, preview_digest: str | None = None,
) -> dict:
    """Move the vault to `target` with the offline writer, from whatever an earlier run left (design.md, "Every state
    has one way on")."""
    root = root.expanduser().resolve()
    pending = journal.load(root)
    backup = backup.expanduser() if backup is not None else None
    with layout.relayout_recovery(root):
        layout.bind(root)
        admission.require_owner(root, "relayout")
        if not mode.store_mode_active(root):
            raise OpError("VAULT_STORE_NOT_ACTIVE", "Activate store mode before relayout.")
        committed = False
        if pending is not None:
            with read.snapshot(root) as view:
                committed = pending.is_committed(view)
            if not committed:
                journal.require_unmoved(root, pending)
            # Refused before the run takes the lease, which a refusal inside a pending move keeps until it expires.
            if _taken_back(pending if committed else pending.takes_back, target):
                _require_unused_backup(root, backup)

        def move(session, token, writer, standing: journal.Pending | None = None) -> dict:
            """Plan and commit a move to `target`, which takes back the finished move `standing`."""
            draft = plan(root, target)
            if standing is not None:
                if draft.preview_digest is not None and draft.preview_digest != preview_digest:
                    raise OpError(
                        "POINTER_PREVIEW_REQUIRED",
                        "The revert also restores the links in append-only pages that the forward move changed. "
                        f"To agree, run --revert again with --preview-digest {draft.preview_digest}.",
                    )
                owner.backup(root, destination=_require_unused_backup(root, backup), replace_existing=False)
            landed = store_change.land(
                writer, draft, backup, reason=reason, preview_digest=preview_digest, replaces=standing,
            )
            return _finish(session, token, writer, landed)

        def settle_committed(session, token, writer, standing: journal.Pending) -> dict:
            if not _taken_back(standing, target):
                return _finish(session, token, writer, standing)
            _finish(session, token, writer, standing, reversing=True)
            layout.bind(root)
            return {**move(session, token, writer, standing), "backup": str(backup.absolute())}

        def begin(session, token, writer) -> dict:
            if pending is not None:
                standing = journal.withdraw(root, pending, writer.handle.require_write_authority)
                if standing is not None:
                    return settle_committed(session, token, writer, standing)
                if target is pending.source:
                    return {
                        "outcome": f"The vault keeps its {pending.source.value} layout.", "status": "relayout_cancelled",
                    }
            # No marker stands here, so a stop leaves a readable vault, whatever revision the owed work moves it to.
            store_change.require_settled(writer)
            return move(session, token, writer)

        if committed:
            result = admission.relayout_recovery_route(
                root, pending, lambda session, token, writer: settle_committed(session, token, writer, pending),
            )
        else:
            result = admission.store_mode_route(root, "relayout", begin)
    if result.get("layout") == layout.Layout.NESTED:
        result = {**result, **_without_the_root_copy(root), **_names_in_the_way(root)}
    return result


def _without_the_root_copy(root: Path) -> dict:
    """Remove the collection replica and marker that a move back left at the root, where they block the next move.

    No build reads a root copy beside the nested layout. The revert is complete, so a copy that cannot go is reported.
    """
    folder = authority.marker_path(root, layout=layout.Layout.ROOT).parent
    if not folder.exists():
        return {}
    try:
        remove_replica_route(root)
        if not folder.exists():
            return {}
        stays = "It holds other files; move them."
    except (
        connection.CollectionStoreError, held_fs.HeldFsError, OpError, OSError,
        state_migration.StateMigrationManifestError, state_migration.StateMigrationOfflineRequired,
    ) as error:
        stays = f"{error} Run evermatter doctor --remove-retained-replica."
    return {"root_copy": f"The folder {folder.name} at the vault root stays and blocks the next move. {stays}"}


def _names_in_the_way(root: Path) -> dict:
    """Name each entry at the vault root that a finished move back left under a name that the next move needs.

    A move leaves a file that it does not own, such as the relations file of a page that nobody holds any more. The next
    move takes each name inside the managed folder to the root, beside the names that the product creates there.
    """
    managed = kbdir.managed_root(root, layout=layout.Layout.NESTED)
    needed = layout.product_names(root) | {held_fs.vault_name_key(entry.name) for entry in managed.iterdir()}
    copy = authority.marker_path(root, layout=layout.Layout.ROOT).parent.name  # `root_copy` reports it
    names = sorted(
        entry.name for entry in root.iterdir()
        if entry.name != copy and not entry.name.startswith(".") and held_fs.vault_name_key(entry.name) in needed
    )
    if not names:
        return {}
    return {"root_entries": (
        f"These entries stay at the vault root: {', '.join(names)}. They hold files that the move did not place. The next "
        "relayout --apply refuses with \"Move the existing <name>\" until you move them."
    )}


def verify_route(root: Path, backup: Path) -> dict:
    """Check the completed move's bytes and graph, then independently derive the owned rows."""
    root = root.expanduser().resolve()
    active = layout.bind(root)
    admission.require_owner(root, "verify relayout")
    if not mode.store_mode_active(root):
        raise OpError("VAULT_STORE_NOT_ACTIVE", "Activate store mode before verifying a relayout.")
    with read.snapshot(root) as view:
        latest = journal.latest_audit(view)
        collection_head = chain.recorded_head(view.connection)
        if latest is None:
            raise OpError("RELAYOUT_NOT_COMMITTED", "Apply a relayout before verifying it.")
        operation, audit = latest
        move = journal.Pending(operation, layout.Layout(audit["source"]), layout.Layout(audit["target"]), audit["basis"], {})
    if active.layout is not move.target:
        raise OpError("RELAYOUT_LAYOUT_CHANGED", "Restore the layout record written by the committed relayout.")
    summary = verify.verify_bytes(root, backup.expanduser(), move)
    # The fresh derivation is a copy of the vault's derived rows: it stays in the vault's private state folder,
    # like the store migration's, and not in a shared temp folder that may be RAM-backed.
    work = state_paths.ensure_vault_state_dir(root)
    derived = verify.compare_derivation(
        root, move, work, expected_revision=summary["store_revision"], expected_collection_head=collection_head,
    )
    if derived.differences:
        raise OpError(
            "RELAYOUT_DERIVATION_CHANGED", "Resolve the derived rows that differ after relayout.",
            details={"differences": [asdict(item) for item in derived.differences]},
        )
    return {
        "outcome": "The relayout matches its backup and a fresh derivation.",
        "status": "verified",
        "operation": operation,
        **summary,
        "derived_tables_checked": len(derived.tables),
    }


def remove_replica_route(root: Path) -> dict:
    """The owner's explicit offline request to remove a retained collection replica."""
    root = root.expanduser().resolve()
    target = layout.bind(root).layout

    def remove(_session, _token, writer):
        with read.snapshot(root) as view:
            latest = journal.latest_audit(view)
            if latest is None:
                raise OpError("RELAYOUT_NOT_COMMITTED", "This store has no recorded relayout replica to remove.")
            _, audit = latest
            old = layout.Layout(audit["source"])
            collection = audit.get("collection_authority", {})
            retained, marker = collection.get("replica_sha256"), collection.get("previous_sha256")
            if audit.get("target") != target or old is target or not isinstance(retained, str) or not isinstance(marker, str):
                raise OpError("RELAYOUT_REPLICA_UNVERIFIED", "The current store has no verified retained replica.")
            published = replica.relayout_predecessor(view.connection)
        removed = disk_entries.remove_retained_replica(
            root, old, target, retained=retained, published=published, marker=marker,
            check=writer.handle.require_write_authority,
        )
        return {
            "outcome": "Removed the retained collection replica and marker." if removed
            else "The retained collection replica and marker are absent.",
            "status": "removed" if removed else "absent",
        }

    return admission.store_mode_route(root, "remove_retained_replica", remove)
