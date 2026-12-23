"""The conditions an offline relayout needs before it changes the vault."""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from sqlite3 import Connection, DatabaseError

from .. import held_fs, held_operation, kbdir, layout
from ..cli_ops import OpError
from ..collection_store import chain, connection, custody, edit_back, schema
from ..vault_store import derivation, mode, ownership, projector, read, rollback
from . import disclosure as disclosure_module
from . import path_authority, reverse
from .inventory import unheld_files
from .plan import RelayoutPlan
from .sampled import SAMPLE_LIMIT

#: How the owner goes on from a file that another program changed. Before the marker the service takes the change in.
TAKE_IT_IN = (
    "Start the service, which takes the change in, stop it, back up the store again, then run the relayout again."
)
#: Behind the marker the service must not start, and the run writes the store's version of a page that has no file.
PUT_IT_ASIDE = (
    "Move that file out of the vault if it is still there, then run the same command again: it writes the stored "
    "version. Bring your change back when the service runs."
)


def require_projection_empty(tx: Connection, unsettled: Mapping[str, str] | None = None) -> None:
    if queued := tx.execute("SELECT path FROM store_projection_queue ORDER BY path LIMIT 1").fetchone():
        path = queued[0]
        reason = None if unsettled is None else unsettled.get(path, unsettled.get("*"))
        detail = f" The projector reported: {reason}" if reason else ""
        # Only the move itself passes what its own drain left, and it does so behind the marker.
        repair = (
            "Start the service until it has written the file, stop it, back up the store again, then run the command again."
            if unsettled is None else
            "Free disk space, let this user write to that file and its folder, and close each program that has the file "
            "open. Then run the same command again."
        )
        raise OpError("RELAYOUT_PROJECTION_QUEUED", f"Finish projecting {path} to continue the relayout.{detail} {repair}")


def require_nothing_held(tx: Connection) -> None:
    """Refuse behind the marker while a file waits for a person (`projector.answer_holds`)."""
    if held := tx.execute("SELECT path, kind, detected_at FROM store_held ORDER BY path LIMIT 1").fetchone():
        raise OpError(
            "RELAYOUT_HELD_ITEM",
            f"Another program changed or removed {held[0]}, so the relayout holds it (an outside {held[1]}, found "
            f"{held[2]}). {PUT_IT_ASIDE}",
        )


def require_files(root: Path, view: read.StoreSnapshot, *, behind_marker: bool) -> None:
    """Refuse a file that another program changed or removed since the service last looked, before the move holds it.

    Nobody can resolve a hold behind the marker. The rollback's inspection judges each page as the projector does. A
    relations file without a page or a projection is no part of the move. Behind the marker of a move that this one
    takes back, a changed binary or collection view stops nothing: `--verify` names the first, and the service takes
    the second in. A file that the store does not hold is in no plan, so the move leaves it at its old place. That is
    refused before the marker, while the service can still take it in. Behind the marker the move goes on and names it
    (`store_change.require_membership`).
    """
    conn = view.connection
    found = rollback.inspect(root, conn)
    relations = [
        rel for rel in found.edited_relations if rel in found.portable_relations
        or conn.execute("SELECT 1 FROM store_manifest WHERE path = ?", (rel,)).fetchone() is not None
    ]
    changed = sorted({*found.edited, *found.deleted, *found.vacated, *relations, *found.deleted_relations})
    if not behind_marker:
        changed += _changed_binaries(root, conn) + _changed_views(root, conn)
    if changed:
        others = f" and {len(changed) - 1} more" if len(changed) > 1 else ""
        take_it_in = f"{TAKE_IT_IN} {held_operation.REMOVE_THE_PAGE_TOO}" if found.deleted else TAKE_IT_IN
        raise OpError(
            "RELAYOUT_DISK_PAGE_CHANGED",
            f"Another program changed or removed {changed[0]}{others} while the service was stopped. "
            f"{PUT_IT_ASIDE if behind_marker else take_it_in}",
            details={"changed": changed[:SAMPLE_LIMIT], "changed_count": len(changed)},
        )
    if not behind_marker:
        require_none(
            unheld_files(root, conn), "The store does not hold these files", f"{TAKE_IT_IN} Or move them out of the vault.",
        )


def _changed_binaries(root: Path, conn: Connection) -> list[str]:
    """Each stored binary whose file is gone or has another size. `--verify` compares every digest."""
    changed = []
    for path, size in conn.execute("SELECT path, size FROM store_binaries ORDER BY path"):
        try:
            same = (root / path).lstat().st_size == size
        except OSError:
            same = False
        if not same:
            changed.append(path)
    return changed


def _changed_views(root: Path, conn: Connection) -> list[str]:
    """Each published collection view whose file has other bytes. One that is gone is written again by the move."""
    found: list[str] = []
    after: str | None = ""
    while after is not None:
        views, after = edit_back.changed_views(conn, root, after=after)
        found.extend(
            path for path, (stat, _identity, published) in views.items()
            if stat is not None and _digest(root / path) != published
        )
    return found


def require_views_unchanged(root: Path, conn: Connection) -> None:
    """Refuse behind the marker a pending collection view whose file another program changed.

    The publication would keep that file as a candidate, which only the running service can resolve.
    """
    for path, *known in conn.execute(
        "SELECT path, published_sha256, pending_sha256 FROM projection_state "
        "WHERE state = 'pending' AND kind <> 'history' ORDER BY path"
    ):
        found = _digest(root / path)
        if found is not None and found not in known:
            raise OpError(
                "RELAYOUT_DISK_PAGE_CHANGED", f"Another program changed the collection view {path}. {PUT_IT_ASIDE}",
            )


def require_none(files: list[str], problem: str, go_on: str, *, code: str = "RELAYOUT_FILE_NOT_STORED") -> None:
    """Refuse `files` by name, with the `problem` and the repair `go_on`. By default the store does not know them."""
    if files:
        shown = "; ".join(files[:SAMPLE_LIMIT])
        more = f"; and {len(files) - SAMPLE_LIMIT} more" if len(files) > SAMPLE_LIMIT else ""
        raise OpError(
            code, f"{problem} ({len(files)}): {shown}{more}. {go_on}",
            details={"files": files[:SAMPLE_LIMIT], "file_count": len(files)},
        )


def _digest(path: Path) -> str | None:
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except FileNotFoundError:
        return None


def require_collection_projection_empty(tx: Connection) -> None:
    if view := tx.execute("SELECT path FROM projection_state WHERE state <> 'current' ORDER BY path LIMIT 1").fetchone():
        raise OpError("RELAYOUT_PROJECTION_QUEUED", f"Finish projecting the collection view {view[0]} before relayout.")


def require_plan(plan: RelayoutPlan) -> None:
    """Require a complete placement and a full comparison of disclosure membership."""
    listing = f"relayout --plan --target {plan.target.value}"  # without a target, the plan is the one for `root`
    if plan.collisions:
        occupied = {collision.outside_entry: collision.name for collision in plan.collisions}
        wrapper = kbdir.managed_root_key(layout=layout.Layout.NESTED)
        if plan.target is layout.Layout.ROOT and wrapper in occupied:
            own = held_fs.vault_name_key(wrapper) in layout.product_names(None) or plan.registry.has_area(wrapper)
            repair = (
                f"Return the vault to files with evermatter store-mode rollback, rename the folder {wrapper}, set "
                f"EVERMATTER_KB_DIRNAME to its new name, start the service, {path_authority.SETTLE_MARKERS}, which gives "
                "the receipts the new name, stop the service, run evermatter store-mode migrate, back up the store, then run "
                "this command again."
                if own else
                f"Start the service, rename the folder {occupied[wrapper]} inside {wrapper}, stop the service, back up "
                "the store again, then run this command again."
            )
            raise OpError(
                "RELAYOUT_PATH_COLLISION",
                f"The managed folder {wrapper} has the name of a folder that the vault root needs after the move, so nothing "
                f"could tell a file that comes back to its old place from one at its new place. {repair}",
            )
        shown = ", ".join(list(occupied)[:5]) + (f" and {len(occupied) - 5} more" if len(occupied) > 5 else "")
        raise OpError("RELAYOUT_PATH_COLLISION", f"Move the existing {shown} before relayout.")
    again = reverse.REVERT_AGAIN
    require_none(
        [item.current_path for item in plan.unmappable if item.reason == reverse.PAGE_WAS_DELETED],
        "These files came back to their old places after their pages were deleted, and the move back would show them to "
        "every reader of their folder",
        f"Start the service and move each file out of the vault, without deleting it with Evermatter. {again}",
        code="RELAYOUT_PAGE_DELETED",
    )
    if plan.unmappable:
        # The move takes a recorded page back to its old place from anywhere, so the file that stands there gives way.
        first = next((item for item in plan.unmappable if layout.at_former_place(item.current_path)), plan.unmappable[0])
        if plan.target is layout.Layout.NESTED and first.also:
            raise OpError(
                "RELAYOUT_UNMAPPABLE",
                f"{first.current_path} and {first.also[0]} cannot both get their places in the managed folder. Start the "
                f"service and give {first.current_path} another place, or move it out of the vault. {again}",
            )
        raise OpError("RELAYOUT_UNMAPPABLE", f"Resolve the placement of {first.current_path} in {listing}.")
    if (plan.registry_findings or plan.diagnostics.get("unreadable_files")
            or plan.links.counts.unreadable_pages or plan.collection_links.counts.unreadable_pages):
        raise OpError("RELAYOUT_UNMAPPABLE", f"Fix the unmappable files or unreadable inputs named by {listing}.")
    disclosure = plan.disclosure
    if disclosure is not None:
        if disclosure.authority.unresolved:
            raise OpError("RELAYOUT_DISCLOSURE_UNVERIFIED", disclosure.authority.unresolved)
        if changes := disclosure.authority.changes:
            # The deleted copy lies in the trash, and its own change can come first. Its recovery ends both changes, while
            # nothing opens the blocked place once that copy has left the trash.
            blocked = (item for item in changes if item.rule == path_authority.TOMBSTONE_AT_NEW_PATH)
            change = next(blocked, changes[0])
            if change.rule == path_authority.LIFECYCLE_TOMBSTONE:
                # The owner settles all of them in one start of the service.
                require_none(
                    [item.path for item in changes if item.rule == change.rule],
                    "Removal markers of deleted pages name these files, and the move would part the files from them",
                    path_authority.MOVE_OUT_MARKED, code="RELAYOUT_PATH_AUTHORITY_CHANGED",
                )
            raise OpError("RELAYOUT_PATH_AUTHORITY_CHANGED", change.resolution())
    if disclosure is not None and disclosure.not_evaluated.get(disclosure_module.RESTORED_UNDER_CLASS_SCOPES):
        raise OpError(
            "RELAYOUT_DISCLOSURE_UNVERIFIED",
            "The retired Notes hub has no class lineage to restore under the sensitivity class scopes "
            f"{', '.join(disclosure.class_scopes)}. With the service stopped, remove those scopes from the policy, "
            "run --revert and --verify, then add them back before you start the service: while they are gone, "
            "class-restricted pages lose their restriction.",
        )
    if disclosure is None or disclosure.differences is None or disclosure.unevaluated_governed():
        raise OpError("RELAYOUT_DISCLOSURE_UNVERIFIED", f"Resolve the disclosure gaps named by {listing}.")
    if disclosure.untranslatable:
        raise OpError("RELAYOUT_PATH_REFERENCE", "Replace the untranslatable path selectors with identity references.")
    if disclosure.differences:
        raise OpError("RELAYOUT_DISCLOSURE_CHANGED", f"Resolve the scope or access changes named by {listing}.")
    if plan.links.unrestored or plan.collection_links.unrestored:
        raise OpError("RELAYOUT_LINK_UNVERIFIED", "Resolve the audited spans listed under unrestored_link_offsets.")
    if plan.links.failures or plan.collection_links.failures or plan.pointers.failures:
        raise OpError("RELAYOUT_POINTER_UNVERIFIED", f"Resolve the link and pointer failures named by {listing}.")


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


def _held_refusal(root: Path, path: str, kind: str) -> str:
    """How the owner answers a held item before the marker, and which answer removes the page of a file that is gone."""
    if kind == projector.HELD_DELETE and ownership.classify(path, layout.managed_of(root)) is ownership.Ownership.PAGE:
        found = f"Resolve the held item {path} before relayout. Its file is gone."
        answer = held_operation.how_to_answer(
            "a choice: keep-mine removes the page, and keep-store writes its file back"
        )
    else:
        found = f"Resolve the held item {path} before relayout."
        answer = (
            f"{held_operation.how_to_answer('one of the choices that the list gives')} An item without a choice says why."
        )
    return f"{found} Start the service. {answer} Then stop the service, back up the store again and run the relayout again."


def require_store(root: Path, tx: Connection, backup: Path, *, derived: bool = True) -> int:
    """Require a quiescent store and a backup of this activation at its current revision.

    `derived` is False for a move that takes back an unfinished one, which may hold pages that do not derive.
    """
    current = _store_stamp(tx)
    if current is None or current[0] != mode.STORE_MODE:
        raise OpError("VAULT_STORE_NOT_ACTIVE", "Activate store mode before relayout.")
    if held := tx.execute("SELECT path, kind FROM store_held ORDER BY path LIMIT 1").fetchone():
        raise OpError("RELAYOUT_HELD_ITEM", _held_refusal(root, *held))
    if candidate := tx.execute("SELECT view_path FROM held_candidates ORDER BY held_id LIMIT 1").fetchone():
        subject = candidate[0] or "the held collection candidate"
        raise OpError("RELAYOUT_HELD_ITEM", f"Resolve {subject} before relayout.")
    require_projection_empty(tx)
    require_collection_projection_empty(tx)
    # Verification compares the backup's derived graph with the moved store's, so the backup must be derived too.
    # A failed row is listed first: waiting never finishes it.
    if derived and (queued := tx.execute(
        "SELECT path, attempts, failed_code FROM store_derivation_queue ORDER BY attempts >= ? DESC, path LIMIT 1",
        (derivation.ATTEMPTS,),
    ).fetchone()):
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
