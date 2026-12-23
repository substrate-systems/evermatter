"""The conditions an offline relayout needs before it changes the vault."""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from sqlite3 import Connection, DatabaseError

from ..cli_ops import OpError
from ..collection_store import chain, connection, custody, schema
from ..vault_store import derivation, mode
from . import disclosure as disclosure_module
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
        occupied = dict.fromkeys(collision.outside_entry for collision in plan.collisions)
        shown = ", ".join(list(occupied)[:5]) + (f" and {len(occupied) - 5} more" if len(occupied) > 5 else "")
        raise OpError("RELAYOUT_PATH_COLLISION", f"Move the existing {shown} before relayout.")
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
    if disclosure is not None and disclosure.not_evaluated.get(disclosure_module.RESTORED_UNDER_CLASS_SCOPES):
        raise OpError(
            "RELAYOUT_DISCLOSURE_UNVERIFIED",
            "The retired Notes hub has no class lineage to restore under the sensitivity class scopes "
            f"{', '.join(disclosure.class_scopes)}. With the service stopped, remove those scopes from the policy, "
            "run --revert and --verify, then add them back before you start the service: while they are gone, "
            "class-restricted pages lose their restriction.",
        )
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


def _derivation_refusal(path: str, attempts: int, failed_code: str | None) -> str:
    """What the owner does about a queued derivation row, by whether it failed at the attempt cap."""
    if attempts < derivation.ATTEMPTS:
        return (
            f"Start the service until it finishes deriving {path}, stop it, back up the store again, "
            "then run the relayout again."
        )
    # The service retries a failed row at each start and never drops it until a retry lands, so waiting does not clear it.
    code = failed_code or derivation.FAILED
    clears = (
        "Free disk space on the store volume and start the service, which retries the row"
        if code == derivation.NO_ROOM
        else f"Start the service, repair {path} so that it derives (the service log names the error) and write it again"
    )
    return (
        f"Deriving {path} failed {attempts} times (code {code}), so waiting will not finish it. {clears}. "
        "When the queue is empty, stop the service, back up the store again, and run the relayout again."
    )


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
    # A failed row is listed first: waiting never finishes it.
    if queued := tx.execute(
        "SELECT path, attempts, failed_code FROM store_derivation_queue ORDER BY attempts >= ? DESC, path LIMIT 1",
        (derivation.ATTEMPTS,),
    ).fetchone():
        raise OpError("RELAYOUT_DERIVATION_PENDING", _derivation_refusal(*queued))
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
