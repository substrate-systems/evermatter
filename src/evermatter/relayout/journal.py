"""The durable marker that keeps readers out while an offline layout move finishes."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from .. import held_fs, layout, relayout_record
from ..cli_ops import OpError
from ..vault_store import projector, read
from . import disk_entries


@dataclass(frozen=True, slots=True)
class Pending:
    operation: str
    source: layout.Layout
    target: layout.Layout
    basis: int
    disk: Mapping[str, disk_entries.Witness]
    #: The marker of the move that this one reverts before that move admitted any reader. It stands again when this
    #: one is withdrawn before its commit.
    takes_back: Pending | None = None

    @classmethod
    def create(
        cls, root: Path, source: layout.Layout, target: layout.Layout, basis: int, takes_back: Pending | None = None,
    ) -> Pending:
        return cls(uuid4().hex, source, target, basis, disk_entries.capture(root, source, target), takes_back)

    def document(self) -> dict:
        # Only a move that takes one back writes the field, so an earlier release's marker still reads.
        return {
            **({} if self.takes_back is None else {"takes_back": self.takes_back.document()}),
            "version": 1,
            "operation": self.operation,
            "source": self.source.value,
            "target": self.target.value,
            "basis": self.basis,
            "disk": dict(self.disk),
        }

    def bytes(self) -> bytes:
        return (json.dumps(self.document(), sort_keys=True) + "\n").encode("utf-8")

    def is_committed(self, snapshot: read.StoreSnapshot) -> bool:
        """Whether the store holds this move. A marker without its commit has changed nothing, at any revision."""
        saved = snapshot.connection.execute(
            "SELECT value FROM store_meta WHERE key = ?", (relayout_record.COMMITTED_OPERATION,),
        ).fetchone()
        return saved is not None and saved[0] == self.operation


def read_audit(view: read.StoreSnapshot, pending: Pending) -> dict:
    """Read the exact operation, direction and store basis the pending marker names."""
    audit = committed_audit(view, pending.operation)
    if (audit.get("basis"), audit.get("source"), audit.get("target")) != (
        pending.basis, pending.source.value, pending.target.value,
    ):
        raise _audit_invalid()
    return audit


def _audit_invalid() -> OpError:
    return OpError("RELAYOUT_AUDIT_INVALID", f"The audit of this relayout is damaged. {disk_entries.RESTORE_IT}")


def committed_audit(view: read.StoreSnapshot, operation: str) -> dict:
    """Read one committed move's private audit from the held store snapshot."""
    saved = view.connection.execute(
        "SELECT value FROM store_meta WHERE key = ?", (relayout_record.audit_key(operation),),
    ).fetchone()
    try:
        audit = json.loads(saved[0]) if saved is not None else {}
        if audit.get("schema_version") != 1:
            raise ValueError
        return audit
    except (AttributeError, TypeError, ValueError) as error:
        raise _audit_invalid() from error


def keep_page(sha256: str, body: bytes) -> dict[str, str]:
    """The audit's entry for a page that the move removes: its digest and its exact bytes."""
    return {"sha256": sha256, "body": base64.b64encode(body).decode("ascii")}


def kept_pages(audit: dict, wanted: Iterable[str]) -> dict[str, bytes]:
    """The exact bytes that a move's audit kept for each page in `wanted`, each checked against its digest."""
    kept = audit.get("retired", {})
    found = {}
    for path in wanted:
        try:
            body = base64.b64decode(kept[path]["body"], validate=True)
            if hashlib.sha256(body).hexdigest() != kept[path]["sha256"]:
                raise ValueError
        except (KeyError, TypeError, ValueError, binascii.Error) as error:
            raise OpError(
                "RELAYOUT_AUDIT_INVALID",
                f"The bytes that the audit kept for {path} are damaged. {disk_entries.RESTORE_IT}",
            ) from error
        found[path] = body
    return found


def latest_audit(view: read.StoreSnapshot) -> tuple[str, dict] | None:
    row = view.connection.execute(
        "SELECT value FROM store_meta WHERE key = ?", (relayout_record.COMMITTED_OPERATION,),
    ).fetchone()
    return None if row is None else (row[0], committed_audit(view, row[0]))


def placed_rows(view: read.StoreSnapshot, pending: Pending) -> tuple[relayout_record.OperationRow, ...]:
    record = view.page(f"{layout.schema_folder(pending.target)}/{relayout_record.RECORD_NAME}")
    if record is None:
        raise OpError("RELAYOUT_RECORD_INVALID", f"The committed layout has no relayout record. {disk_entries.RESTORE_IT}")
    return relayout_record.operation_rows(record.body, pending.operation)


def _parse(fields: dict) -> Pending:
    version, operation, basis = fields["version"], fields["operation"], fields["basis"]
    source, target = layout.Layout(fields["source"]), layout.Layout(fields["target"])
    if (type(version) is not int or version != 1 or type(basis) is not int or basis < 0
            or not isinstance(operation, str) or UUID(operation).hex != operation or source is target):
        raise ValueError
    witnesses = fields["disk"]
    if not isinstance(witnesses, dict) or not disk_entries.valid_names(witnesses):
        raise ValueError
    disk: dict[str, disk_entries.Witness] = {}
    for name, value in witnesses.items():
        if value is None:
            disk[name] = None
        elif value == []:
            disk[name] = ()
        elif isinstance(value, list) and len(value) == 2 and type(value[0]) is int and type(value[1]) in (int, str):
            disk[name] = (value[0], value[1])
        else:
            raise ValueError
    taken_back = fields.get("takes_back")
    return Pending(operation, source, target, basis, disk, None if taken_back is None else _parse(taken_back))


def _decode(body: bytes | None) -> Pending:
    try:
        if body is None:
            raise ValueError
        pending = _parse(json.loads(body))
        if pending.bytes() != body:
            raise ValueError
        return pending
    except (KeyError, TypeError, ValueError) as error:
        raise OpError(
            "RELAYOUT_MARKER_INVALID", f"The marker of the pending relayout is damaged. {disk_entries.RESTORE_IT}",
        ) from error


def load(root: Path) -> Pending | None:
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        existing = projector.observe(fs, layout.RELAYOUT_PENDING, keep_body=True)
    return None if existing is None else _decode(existing.body)


def write_new(
    root: Path, pending: Pending, check_authority: Callable[[], None], *, replaces: Pending | None = None,
) -> None:
    """Publish the marker before the canonical transaction, or put back one that a withdrawn move had replaced.

    `replaces` is the marker that stands now. It gives way in one step, so no reader is admitted between the two.
    """
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        existing = None if replaces is None else _observed(fs, replaces)
        projector._publish(
            fs, layout.RELAYOUT_PENDING, pending.bytes(), existing, check_authority, rename_new=existing is None,
        )
    if os.name == "nt":
        # The projector skips directory flushes on Windows. The marker must reach disk before the store commit.
        marker = root / layout.RELAYOUT_PENDING
        held_fs.flush_directory_path(marker.parent).require()
        held_fs.flush_directory_path(marker.parent.parent).require()


def _observed(fs: held_fs.HeldFilesystem, pending: Pending) -> projector.OnDisk:
    """The marker on disk, only while it is still this operation's."""
    existing = projector.observe(fs, layout.RELAYOUT_PENDING, keep_body=True)
    if existing is None or _decode(existing.body) != pending:
        raise OpError("RELAYOUT_MARKER_CHANGED", "The pending relayout marker changed during recovery.")
    return existing


def clear(root: Path, pending: Pending, check_authority: Callable[[], None]) -> None:
    """Remove only the marker whose operation has finished projecting and moving its disk files."""
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        projector._unlink(fs, layout.RELAYOUT_PENDING, _observed(fs, pending), check_authority)


def require_unmoved(root: Path, pending: Pending) -> None:
    """Require the vault tree of a marker whose move the store does not hold to be the one from before that move.

    An entry that is not at its old place shows that the store is older than the vault tree, and no reader may see the
    two together. The run checks this before it takes the writer, because the writer reads the collections of the
    store at the places that the layout record on disk gives them.
    """
    together = "restore the vault tree and the store from the same time, then run the command again."
    try:
        found = disk_entries.capture(root, pending.source, pending.target, names=pending.disk.keys())
    except OpError as error:
        raise OpError("RELAYOUT_DISK_CHANGED", f"{error.message} If the store is older than the vault tree, {together}") from error
    gone = [name for name, witness in pending.disk.items() if witness is not None and found[name] is None]
    if gone:
        raise OpError("RELAYOUT_DISK_CHANGED", f"The entry {min(gone)} is no longer at its old place: {together}")
    # A vault without those entries still has the layout record, which the move writes at its new place.
    record = f"{layout.schema_folder(pending.target)}/{layout.RECORD_NAME}"
    if os.path.lexists(root / record):
        raise OpError("RELAYOUT_DISK_CHANGED", f"The layout record is already at its new place {record}: {together}")


def withdraw(root: Path, pending: Pending, check_authority: Callable[[], None]) -> Pending | None:
    """Remove the marker of a move that the store does not hold, and return the move that it had taken back, if any.

    Such a marker has changed nothing (`require_unmoved`), so it gives way at any store revision.
    """
    with read.snapshot(root) as view:
        if pending.is_committed(view):
            raise OpError("RELAYOUT_RESUME_REQUIRED", "The relayout has committed. Run the same command again.")
    if pending.takes_back is None:
        clear(root, pending, check_authority)
    else:
        write_new(root, pending.takes_back, check_authority, replaces=pending)
    return pending.takes_back
