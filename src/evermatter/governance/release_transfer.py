"""The source half of a directed release: the ticket, the seal, the ciphertext and the transfer record.

The control plane delivers a ticket for one transfer, the approver's member seals it, the control plane collects the
ciphertext and reports the destination's outcome. All of it lives in one non-rebuildable state family beside the vault
(`reserved_paths.RELEASE_TRANSFER_DIRNAME`), so a restart or a restore of the vault or the governance store keeps it.

The transfer record is the spend of an approval: it is named by the approval's id and created without replacing, so one
approval seals one transfer for good. The ciphertext is written before the record, and the record is the commit point.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import cloud_cell, context_refs, private_state, reserved_paths
from . import bridges, release_payload, workspace_members
from . import policy as policy_module
from . import principal as principal_module
from .principal import RequestPrincipal
from .transaction import GovernanceError, fsync_directory

# The three states of a kept transfer. The release protocol fixes them and code implements each, so they are not a vocabulary.
SEALED = "sealed-awaiting-receipt"  # nosemgrep: ep-word-set -- the protocol's closed transfer states.
IMPORTED = "imported"
FAILED = "failed"
OUTCOMES = (IMPORTED, FAILED)  # nosemgrep: ep-word-set -- the outcomes the destination can report.
# The roles that may release and read a transfer's state; the membership protocol fixes the roles themselves.
APPROVER_ROLES = frozenset({"owner", "administrator"})  # nosemgrep: ep-word-set -- two of the closed membership roles.
# The ticket's field names are the control plane's contract (infra/contracts/cloud-workspace-claims-v1.json).
_TICKET_FIELDS = frozenset(  # nosemgrep: ep-word-set -- the ticket contract's closed field names.
    {"transfer_id", "approval_id", "destination", "purpose", "recipient", "expires_at"}
)
MAX_TICKET_BYTES = 4096
# A lesson is a few pages of text, so 256 KiB bounds what the seal reads, encrypts and keeps. It counts the approved
# draft's bytes, not the ciphertext, and the destination's import route imports this same name for its own cap.
MAX_PAYLOAD_BYTES = 256 * 1024
MAX_OUTCOME_BYTES = 256
_TEXT_LIMIT = 256
_AGE_TIMEOUT_SECONDS = 60


class ReleaseRefused(GovernanceError):
    """A refusal that leads with the sentence to repeat, then what to change, and keeps the code last."""

    def __init__(self, code: str, sentence: str, fix: str, *, status: int = 409, retry_after: int | None = None) -> None:
        # Not the parent's "CODE: reason": the first line of a release outcome is the sentence an agent repeats.
        RuntimeError.__init__(self, f"{sentence} {fix}\n\nDiagnostics: code={code}")
        self.code, self.reason, self.fix = code, sentence, fix
        self.status, self.retry_after = status, retry_after


def state_dir(vault_root: Path) -> Path:
    """The source's release-transfer state family, created owner-only."""
    return private_state.store(Path(vault_root), reserved_paths.RELEASE_TRANSFER_DIRNAME)


def state_unreadable() -> ReleaseRefused:
    return ReleaseRefused(
        "RELEASE_STATE_UNREADABLE", "This workspace cannot read its release state right now.",
        "Ask the workspace operator to check the release state on the cell.", status=503)


def _ticket_path(store: Path, transfer_id: str) -> Path:
    return store / f"ticket-{transfer_id}.json"


def _record_path(store: Path, approval_id: str) -> Path:
    return store / f"record-{approval_id}.json"


def _ciphertext_path(store: Path, transfer_id: str) -> Path:
    return store / f"ciphertext-{transfer_id}.age"


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        raise state_unreadable() from None
    try:
        parsed = json.loads(data)
    except ValueError:
        raise state_unreadable() from None
    if not isinstance(parsed, dict):
        raise state_unreadable()
    return parsed


def checked_transfer_id(value: object) -> str:
    transfer_id = cloud_cell.canonical_app_id(value)
    if transfer_id is None:
        raise ReleaseRefused(
            "RELEASE_TRANSFER_ID_INVALID", "That is not a release transfer ID.",
            "Use the transfer ID that the release request returned.", status=400)
    return transfer_id


@dataclass(frozen=True, slots=True)
class Ticket:
    transfer_id: str
    approval_id: str
    destination: str
    purpose: str
    recipient: str
    expires_at: int


def is_bounded_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _TEXT_LIMIT and value.isprintable()


def parse_ticket(body: bytes, transfer_id: str) -> Ticket:
    """The ticket a delivery carries; any other field is refused so that the store never keeps identifiers it does not use."""
    refusal = ReleaseRefused(
        "RELEASE_TICKET_INVALID", "The release ticket is not valid.",
        "Deliver a ticket with exactly the transfer id, approval id, destination, purpose, recipient and expiry.",
        status=400)
    if len(body) > MAX_TICKET_BYTES:
        raise refusal
    try:
        data = json.loads(body)
    except ValueError:
        raise refusal from None
    if not isinstance(data, dict) or set(data) != _TICKET_FIELDS or data["transfer_id"] != transfer_id:
        raise refusal
    expires_at = data["expires_at"]
    recipient = data["recipient"]
    # An age X25519 recipient is 62 bech32 characters that start `age1`, the shape `cloud_import_job` also accepts.
    if (
        not policy_module.is_valid_document_id(data["approval_id"])
        or not all(is_bounded_text(data[name]) for name in ("destination", "purpose"))
        or not isinstance(recipient, str)
        or len(recipient) != 62 or not recipient.startswith("age1") or not recipient.isalnum()
        or isinstance(expires_at, bool) or not isinstance(expires_at, int) or expires_at <= 0
    ):
        raise refusal
    return Ticket(
        transfer_id=transfer_id, approval_id=data["approval_id"], destination=data["destination"],
        purpose=data["purpose"], recipient=recipient, expires_at=expires_at)


def _ticket(store: Path, transfer_id: str) -> Ticket | None:
    data = read_json(_ticket_path(store, transfer_id))
    if data is None:
        return None
    try:
        return parse_ticket(json.dumps(data).encode(), transfer_id)
    except ReleaseRefused:
        raise state_unreadable() from None


def accept_ticket(vault_root: Path, transfer_id: str, body: bytes) -> dict[str, str]:
    """Keep the delivered ticket; the same ticket delivered again changes nothing, and a different one for it is refused."""
    transfer_id = checked_transfer_id(transfer_id)
    ticket = parse_ticket(body, transfer_id)
    store = state_dir(vault_root)
    held = _ticket(store, transfer_id)
    if held is not None:
        if held != ticket:
            raise ReleaseRefused(
                "RELEASE_TICKET_CONFLICT", "This transfer already holds a different ticket.",
                "Start a new transfer instead of changing this one.")
        return {"transfer_id": transfer_id, "ticket": "held"}
    record = {
        "transfer_id": ticket.transfer_id, "approval_id": ticket.approval_id, "destination": ticket.destination,
        "purpose": ticket.purpose, "recipient": ticket.recipient, "expires_at": ticket.expires_at,
    }
    try:
        private_state.write_record(
            store, f"ticket-{transfer_id}", record, temp_suffix=".tmp", durable=True, create_only=True)
        private_state.sync_directory(store)
    except FileExistsError:
        pass  # a concurrent delivery of the same transfer won the link; the next read sees its ticket
    except OSError:
        raise state_unreadable() from None
    return {"transfer_id": transfer_id, "ticket": "held"}


def _write_ciphertext(path: Path, data: bytes) -> None:
    """Keep the ciphertext whole: a durable temp file, a rename, then a flush of the folder."""
    descriptor, raw = tempfile.mkstemp(prefix=f"{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(raw)
    try:
        with os.fdopen(descriptor, "wb") as sink:
            sink.write(data)
            sink.flush()
            os.fsync(sink.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    fsync_directory(path.parent)


def _encrypt(recipient: str, plaintext: bytes) -> bytes:
    """Encrypt to the ticket's age recipient with the `age` binary that the import path also runs."""
    try:
        result = subprocess.run(
            ["age", "-r", recipient], input=plaintext, capture_output=True, check=True, timeout=_AGE_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        raise ReleaseRefused(
            "RELEASE_ENCRYPTION_FAILED", "The release was not sealed because this workspace could not encrypt it.",
            "Retry in a few seconds; if it fails again, ask the workspace operator to check `age` on the cell.",
            status=503) from None
    return result.stdout


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def is_approver(root: Path, who: RequestPrincipal) -> bool:
    """Whether this requester may release and read transfers, by the membership revision the cell holds now."""
    member = who.workspace_member
    if member is None:
        # A request with no member is the owner of a cell that holds one member (`cloud_request_principal` refuses it otherwise).
        return who.resolved and who.audience_id == principal_module.OWNER_AUDIENCE
    applied = workspace_members.applied(root)
    if applied is None or member.membership_revision > applied.revision:
        raise workspace_members.pending()
    role = applied.members.get(member.actor)
    if role is None:
        raise workspace_members.removed()
    return role in APPROVER_ROLES


def _source_workspace(root: Path) -> str:
    """The workspace (tenant) ID that the applied membership revision names; the manifest carries it and no cell ID."""
    applied = workspace_members.applied(root)
    if applied is None:
        raise ReleaseRefused(
            "RELEASE_NOT_A_WORKSPACE", "This vault is not a workspace, so it cannot seal a release.",
            "Release from a workspace that has members.", status=409)
    return applied.tenant


def refuse_unauthorised() -> ReleaseRefused:
    return ReleaseRefused(
        "RELEASE_NOT_AUTHORISED", "You cannot release or read releases in this workspace.",
        "Ask a workspace owner or administrator to do it.", status=403)


def _record(store: Path, ticket: Ticket) -> dict[str, Any] | None:
    return read_json(_record_path(store, ticket.approval_id))


def seal(vault_root: Path, transfer_id: str, who: RequestPrincipal) -> dict[str, Any]:
    """Seal the transfer under the writer lease: refuse unless every condition holds now, else write ciphertext, then record."""
    from ..writer_lease import get_manager

    root = Path(vault_root)
    transfer_id = checked_transfer_id(transfer_id)
    with get_manager().absorbing_mutation_guard(root, operation="release_seal"):
        store = state_dir(root)
        ticket = _ticket(store, transfer_id)
        if ticket is None:
            raise ReleaseRefused(
                "RELEASE_TICKET_PENDING", "This release is still being prepared.",
                "Ask again in a few seconds with the same transfer ID.", status=503, retry_after=5)
        kept = _record(store, ticket)
        if kept is not None and kept.get("transfer_id") == transfer_id:
            if not is_approver(root, who):
                raise refuse_unauthorised()
            return _status_view(kept, "This release is already sealed.")
        if ticket.expires_at <= int(time.time()):
            raise ReleaseRefused(
                "RELEASE_TICKET_EXPIRED", "This release was not sealed because its ticket has expired.",
                "Start a new release from the control plane; the old ticket cannot be renewed.")
        with policy_module.outside_request_policy_snapshot():
            current = policy_module.load(root)
        approval = next((item for item in current.export_approvals if item.id == ticket.approval_id), None)
        if approval is None:
            raise ReleaseRefused(
                "RELEASE_APPROVAL_MISSING", "This release was not sealed because its export approval is not in policy.",
                "Ask an administrator to write a new export approval, then start a new release.")
        if kept is not None:
            raise ReleaseRefused(
                "RELEASE_APPROVAL_SPENT", "This release was not sealed because its export approval already sealed another transfer.",
                "Ask an administrator for a new export approval; an approval seals one transfer.")
        if approval.destination != ticket.destination or approval.purpose != ticket.purpose:
            raise ReleaseRefused(
                "RELEASE_TICKET_MISMATCH",
                "This release was not sealed because the ticket does not match its export approval.",
                "Start a new release for the destination and purpose that the approval names.")
        if not current.transfers_enabled("export"):
            raise ReleaseRefused(
                "RELEASE_EXPORTS_OFF", "This release was not sealed because exports are switched off in this workspace.",
                "Ask an administrator to switch exports on in policy.")
        content = _approved_content(root, approval, current)
        if not is_approver(root, who):
            raise refuse_unauthorised()
        if len(content) > MAX_PAYLOAD_BYTES:
            raise ReleaseRefused(
                "RELEASE_TOO_LARGE",
                f"This release was not sealed because the approved draft is larger than {MAX_PAYLOAD_BYTES // 1024} KiB.",
                "Shorten the draft or split it into smaller drafts, then ask an administrator for a new export approval.")
        identity = release_payload.source_identity(root, approval.path, content)
        if identity is not None:
            raise ReleaseRefused(
                "RELEASE_SOURCE_IDENTITY", f"This release was not sealed because the approved draft {identity}.",
                "Remove it from the draft, then ask an administrator for a new export approval.")
        source_workspace = _source_workspace(root)
        content_sha256 = hashlib.sha256(content).hexdigest()
        manifest = json.dumps({
            "transfer_id": transfer_id, "source_workspace": source_workspace,
            "destination_workspace": ticket.destination, "content_sha256": content_sha256, "purpose": ticket.purpose,
        }, sort_keys=True, separators=(",", ":")).encode("ascii")
        ciphertext = _encrypt(ticket.recipient, manifest + b"\n" + content)
        try:
            _write_ciphertext(_ciphertext_path(store, transfer_id), ciphertext)
            record = {
                "transfer_id": transfer_id, "approval_id": approval.id, "state": SEALED, "purpose": ticket.purpose,
                "content_sha256": content_sha256, "sealed_at": now_iso(),
            }
            # The record links in without replacing, so the approval cannot seal twice even if the lease were lost.
            private_state.write_record(
                store, f"record-{approval.id}", record, temp_suffix=".tmp", durable=True, create_only=True)
            private_state.sync_directory(store)
        except FileExistsError:
            _ciphertext_path(store, transfer_id).unlink(missing_ok=True)
            raise ReleaseRefused(
                "RELEASE_APPROVAL_SPENT", "This release was not sealed because its export approval already sealed another transfer.",
                "Ask an administrator for a new export approval; an approval seals one transfer.") from None
        except OSError:
            raise state_unreadable() from None
    return _status_view(record, "The release is sealed and waiting for the destination.")


def _approved_content(root: Path, approval: policy_module.ExportApproval, current: policy_module.Policy) -> bytes:
    """The exact approved bytes, after the draft and every bound source still match what the approval fingerprints."""
    stale = ReleaseRefused(
        "RELEASE_STALE", "This release was not sealed because the draft or a source it used has changed since approval.",
        "Review the draft again and ask an administrator for a new export approval.")
    content = bridges.exact_bytes(root, approval.path)
    if content is None or hashlib.sha256(content).hexdigest() != approval.content_hash:
        raise stale
    for dependency in approval.bridge_of:
        live = bridges.current_dependency(
            root, dependency.ref, policy=current, audience=principal_module.UNNAMED_AUDIENCE_PROBE)
        # The signature is taken for the unnamed audience, so it binds the source's scopes and constraints and no one audience's rules.
        if live is None or (live.path, live.ref, live.content_hash, live.restriction_signature) != (
            dependency.path, context_refs.stored(dependency.ref), dependency.content_hash,
            dependency.restriction_signature,
        ):
            raise stale
    return content


_STATE_SENTENCES = {
    SEALED: "The release is sealed and the destination has not reported a result yet.",
    IMPORTED: "The destination imported the release.",
    FAILED: "The destination could not import the release.",
}


def _status_view(record: dict[str, Any], sentence: str | None = None) -> dict[str, Any]:
    state = record["state"]
    view: dict[str, Any] = {
        "outcome": sentence or _STATE_SENTENCES[state],
        "state": state,
        "transfer_id": record["transfer_id"],
        "approval_id": record["approval_id"],
        "purpose": record["purpose"],
        "sealed_at": record["sealed_at"],
    }
    if state == SEALED:
        view.update(next_step="Check this release's state again later; it stays sealed until the destination reports.")
    return view


def status(vault_root: Path, transfer_id: str, who: RequestPrincipal) -> dict[str, Any]:
    """The state of one sealed transfer, readable only by a workspace owner or administrator."""
    root = Path(vault_root)
    transfer_id = checked_transfer_id(transfer_id)
    if not is_approver(root, who):
        raise refuse_unauthorised()
    store = state_dir(root)
    ticket = _ticket(store, transfer_id)
    record = None if ticket is None else _record(store, ticket)
    if record is None or record.get("transfer_id") != transfer_id:
        raise ReleaseRefused(
            "RELEASE_NOT_SEALED", "No sealed release has this transfer ID.",
            "Seal the release first, or check the transfer ID.", status=404)
    return _status_view(record)


def collect(vault_root: Path, transfer_id: str) -> bytes:
    """The ciphertext of a sealed transfer that has no outcome yet."""
    root = Path(vault_root)
    transfer_id = checked_transfer_id(transfer_id)
    store = state_dir(root)
    ticket = _ticket(store, transfer_id)
    record = None if ticket is None else _record(store, ticket)
    if record is None or record.get("transfer_id") != transfer_id:
        raise ReleaseRefused(
            "RELEASE_NOT_SEALED", "This transfer is not sealed.", "Ask again after the source member seals it.",
            status=409, retry_after=5)
    if record["state"] != SEALED:
        raise ReleaseRefused(
            "RELEASE_CIPHERTEXT_DISCARDED", "This transfer already has an outcome, so its ciphertext is gone.",
            "Read the outcome instead of collecting again.", status=410)
    try:
        return _ciphertext_path(store, transfer_id).read_bytes()
    except OSError:
        raise state_unreadable() from None


def report_outcome(vault_root: Path, transfer_id: str, body: bytes) -> dict[str, str]:
    """Hold the destination's outcome and discard the ciphertext; the first outcome stands."""
    from ..writer_lease import get_manager

    root = Path(vault_root)
    transfer_id = checked_transfer_id(transfer_id)
    invalid = ReleaseRefused(
        "RELEASE_OUTCOME_INVALID", "The outcome is not valid.", 'Report {"outcome": "imported"} or {"outcome": "failed"}.',
        status=400)
    if len(body) > MAX_OUTCOME_BYTES:
        raise invalid
    try:
        data = json.loads(body)
    except ValueError:
        raise invalid from None
    if not isinstance(data, dict) or set(data) != {"outcome"} or data["outcome"] not in OUTCOMES:
        raise invalid
    outcome = data["outcome"]
    with get_manager().absorbing_mutation_guard(root, operation="release_outcome"):
        store = state_dir(root)
        ticket = _ticket(store, transfer_id)
        record = None if ticket is None else _record(store, ticket)
        if record is None or record.get("transfer_id") != transfer_id:
            raise ReleaseRefused(
                "RELEASE_NOT_SEALED", "This transfer is not sealed, so it has no outcome to report.",
                "Report the outcome after the source member seals it.", status=409)
        if record["state"] != SEALED and record["state"] != outcome:
            raise ReleaseRefused(
                "RELEASE_OUTCOME_CONFLICT", "This transfer already holds a different outcome.",
                "Keep the first outcome; it cannot change.")
        if record["state"] == SEALED:
            try:
                private_state.write_record(
                    store, f"record-{record['approval_id']}", {**record, "state": outcome}, temp_suffix=".tmp",
                    durable=True)
                private_state.sync_directory(store)
            except OSError:
                raise state_unreadable() from None
        # The record is the commit; a crash before this unlink leaves bytes that `collect` no longer serves, and a repeat report removes them.
        _ciphertext_path(store, transfer_id).unlink(missing_ok=True)
    return {"transfer_id": transfer_id, "state": outcome}
