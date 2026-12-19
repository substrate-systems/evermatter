"""The conditions an offline relayout needs before it changes the vault."""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from sqlite3 import Connection, DatabaseError

from ..cli_ops import OpError
from ..collection_store import chain, connection, custody, schema
from ..vault_store import mode
from .plan import RelayoutPlan


def require_projection_empty(tx: Connection, unsettled: Mapping[str, str] | None = None) -> None:
    if queued := tx.execute("SELECT path FROM store_projection_queue ORDER BY path LIMIT 1").fetchone():
        path = queued[0]
        reason = None if unsettled is None else unsettled.get(path, unsettled.get("*"))
        detail = f" The projector reported: {reason}" if reason else ""
        raise OpError("RELAYOUT_PROJECTION_QUEUED", f"Finish projecting {path} to continue the relayout.{detail}")


def require_collection_projection_empty(tx: Connection) -> None:
    if view := tx.execute("SELECT path FROM projection_state WHERE state <> 'current' ORDER BY path LIMIT 1").fetchone():
        raise OpError("RELAYOUT_PROJECTION_QUEUED", f"Finish projecting the collection view {view[0]} before relayout.")


def require_plan(plan: RelayoutPlan) -> None:
    """Require a complete placement and a full comparison of disclosure membership."""
    if plan.collisions:
        collision = plan.collisions[0]
        raise OpError("RELAYOUT_PATH_COLLISION", f"Move the existing {collision.outside_entry} before relayout.")
    if plan.unmappable:
        raise OpError("RELAYOUT_UNMAPPABLE", f"Resolve the placement of {plan.unmappable[0].current_path} in relayout --plan.")
    if (plan.registry_findings or plan.diagnostics.get("unreadable_files")
            or plan.links.counts.unreadable_pages or plan.collection_links.counts.unreadable_pages):
        raise OpError("RELAYOUT_UNMAPPABLE", "Fix the unmappable files or unreadable inputs named by relayout --plan.")
    disclosure = plan.disclosure
    if disclosure is not None:
        if disclosure.authority.unresolved:
            raise OpError("RELAYOUT_DISCLOSURE_UNVERIFIED", disclosure.authority.unresolved)
        if disclosure.authority.changes:
            raise OpError("RELAYOUT_PATH_AUTHORITY_CHANGED", disclosure.authority.changes[0].resolution())
    if disclosure is None or disclosure.differences is None or disclosure.unevaluated_governed():
        raise OpError("RELAYOUT_DISCLOSURE_UNVERIFIED", "Resolve the disclosure gaps named by relayout --plan.")
    if disclosure.untranslatable:
        raise OpError("RELAYOUT_PATH_REFERENCE", "Replace the untranslatable path selectors with identity references.")
    if disclosure.differences:
        raise OpError("RELAYOUT_DISCLOSURE_CHANGED", "Resolve the scope or access changes named by relayout --plan.")
    if plan.links.unrestored or plan.collection_links.unrestored:
        raise OpError("RELAYOUT_LINK_UNVERIFIED", "Resolve the audited spans listed under unrestored_link_offsets.")
    if plan.links.failures or plan.collection_links.failures or plan.pointers.failures:
        raise OpError("RELAYOUT_POINTER_UNVERIFIED", "Resolve the link and pointer failures named by relayout --plan.")


def _store_stamp(tx: Connection) -> tuple | None:
    row = tx.execute(
        "SELECT mode, revision, changed_at, "
        "(SELECT value FROM store_meta WHERE key = ?), (SELECT value FROM store_meta WHERE key = ?) "
        "FROM store_mode WHERE id = 1",
        (schema.META_STORE_ID, schema.META_INSTANCE_ID),
    ).fetchone()
    return tuple(row) if row is not None else None


def require_store(root: Path, tx: Connection, backup: Path) -> int:
    """Require a quiescent store and a backup of this activation at its current revision."""
    current = _store_stamp(tx)
    if current is None or current[0] != mode.STORE_MODE:
        raise OpError("VAULT_STORE_NOT_ACTIVE", "Activate store mode before relayout.")
    if held := tx.execute("SELECT path FROM store_held ORDER BY path LIMIT 1").fetchone():
        raise OpError("RELAYOUT_HELD_ITEM", f"Resolve the held item {held[0]} before relayout.")
    if candidate := tx.execute("SELECT view_path FROM held_candidates ORDER BY held_id LIMIT 1").fetchone():
        subject = candidate[0] or "the held collection candidate"
        raise OpError("RELAYOUT_HELD_ITEM", f"Resolve {subject} before relayout.")
    require_projection_empty(tx)
    require_collection_projection_empty(tx)
    # Verification compares the backup's derived graph with the moved store's, so the backup must be derived too.
    if queued := tx.execute("SELECT path FROM store_derivation_queue ORDER BY path LIMIT 1").fetchone():
        raise OpError(
            "RELAYOUT_DERIVATION_PENDING",
            f"Start the service until it finishes deriving {queued[0]}, stop it, back up the store again, "
            "then run the relayout again.",
        )
    store = connection.store_path(root)
    if not custody.verify_backup_destination(root, backup).verified or not backup.is_file() or backup.samefile(store):
        raise OpError("RELAYOUT_BACKUP_REQUIRED", "Supply a backup of the current store outside the vault and store directory.")
    try:
        saved, _ = connection._open_read_only(backup, connection.BUSY_TIMEOUT_MS)
        with closing(saved):
            recorded = _store_stamp(saved)
            saved_collection = chain.recorded_head(saved)
    except (DatabaseError, OSError, ValueError) as error:
        raise OpError("RELAYOUT_BACKUP_INVALID", "Supply a readable SQLite backup of the current store.") from error
    if recorded != current:
        raise OpError("RELAYOUT_BACKUP_STALE", "Back up this store at its current revision before relayout.")
    if saved_collection != chain.recorded_head(tx):
        raise OpError("RELAYOUT_BACKUP_STALE", "Back up this collection store at its current head before relayout.")
    if shutil.disk_usage(store.parent).free < store.stat().st_size:
        raise OpError("RELAYOUT_DISK_SPACE", "Free disk space on the store volume before relayout.")
    return current[1]
