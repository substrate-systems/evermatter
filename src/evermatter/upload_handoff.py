"""Single-use byte-upload tickets delegated by a verified MCP session."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import hashlib
import json
import logging
import math
import os
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from filelock import FileLock, Timeout

from . import (
    artifact_recovery,
    auth_sessions,
    cloud_cell,
    cloud_origin,
    file_routes,
    held_uploads,
    media_types,
    private_state,
    upload_page,
    upload_sessions,
    upload_tokens,
    wire_headers,
)
from .governance import principal, raw_protection

log = logging.getLogger(__name__)

TOKEN_PREFIX = "exomem-upload:"
RESUMABLE_PREFIX = "exomem-upload-resumable:"
#: Lanes a ticket may name. The import lane is a ticket's alone: bearer tokens and `evermatter attach` stay on the two lanes.
HANDOFF_LANES = (*upload_tokens.UPLOAD_LANES, held_uploads.IMPORT_LANE)
_TICKET_BYTES = 32
#: The wire format fixes a ticket's nonce at 256 bits, as this many lowercase hexadecimal characters.
NONCE_CHARS = 2 * _TICKET_BYTES
STORE_DIRNAME = "upload-handoffs"
# A downgraded worker can only look up a nonce in the legacy store.
_SOURCE_TICKET_STORE = "source-upload-handoffs"
UNAVAILABLE_REASON = "no usable upload handoff"
#: The upload route's content-free refusal for a ticket it cannot use: a new upload is always a valid way on.
TICKET_UNUSABLE_REASON = f"{UNAVAILABLE_REASON}; request a new one with upload_files"
#: Every refused `/upload` claim's reason: neutral, because a save-bound send cannot use `upload_files`.
REFUSED_CLAIM_REASON = f"{UNAVAILABLE_REASON}. Request a new handoff before trying again"
#: A one-shot ticket's sends: a send that keeps nothing leaves the ticket usable, up to this many sends in all.
MAX_SENDS = 5
#: A claimed ticket is spent when its send may have kept bytes, so such a refusal says so.
SPENT_REMEDY = "This upload is used now; a retry needs a new one from upload_files."
#: The spent remedy of a bound send's refusal: its upload came from the save call, never `upload_files`.
BOUND_SPENT_REMEDY = "This upload is used now; call the save again for a new one."
#: What a refusal says when its send kept nothing and the ticket was put back.
RETRY_REMEDY = "Nothing was kept and this upload still works: fix the cause and send the file again."
#: The private store of per-ticket status records. It is never the ticket store: `claim_upload`
#: deletes a ticket record to spend it, while its status lives on to the record's `expires`.
STATUS_STORE_DIRNAME = "upload-status"
#: A page link's own record stands in the status store under this prefix and the digest of its secret. The claim
#: deletes the ticket's record, and the page still has to say what became of the file.
_PAGE_RECORD = "page-"
_now = time.time


class SourceOriginBusy(ValueError):
    """The issuing login could not be checked. Retry without replacing the ticket."""

    def __init__(self) -> None:
        super().__init__("UPLOAD_ORIGIN_BUSY: the issuing login cannot be checked yet")


class SourceTicketSpent(ValueError):
    """The service removed a ticket but could not confirm durable consumption."""


def _unavailable() -> ValueError:
    return ValueError("UPLOAD_HANDOFF_UNAVAILABLE: " + UNAVAILABLE_REASON)


def _no_web_session(save_command: str | None) -> ValueError:
    """The refusal for a caller that cannot send a file's bytes over HTTP, written for the agent that receives it.

    The server never opens a path itself, so the only way on for a text file is to send its text inline. The
    agent cannot change its connection, so the text names the argument to use, by the public tool the agent called.
    """
    if save_command == "capture_source":
        inline = "in `content` with save_source"
    elif save_command == "preserve_artifacts":
        inline = "in `text`, with the file name in `name`, with save_evidence"
    else:
        inline = "with save_source `content`, or with save_evidence `text` and `name`"
    return ValueError(
        "UPLOAD_HANDOFF_UNAVAILABLE: this connection cannot take a file by its path or by a link. "
        f"For a text file, read it and send its whole text now {inline}. "
        "A PDF, image or other binary file cannot be kept over this connection: "
        "tell the user it is not saved, and that Evermatter's HTTP connection can keep it")


def parse_ticket(value: object, *, resumable: bool = False) -> str | None:
    """Return the canonical nonce from an upload ticket, or None for any other shape."""
    prefix = RESUMABLE_PREFIX if resumable else TOKEN_PREFIX
    if not isinstance(value, str) or not value.startswith(prefix):
        return None
    nonce = value[len(prefix):]
    try:
        if len(nonce) == NONCE_CHARS and bytes.fromhex(nonce).hex() == nonce:
            return nonce
    except ValueError:
        pass
    return None


def settle_consumption(vault_root: Path) -> None:
    """Flush deletions by excluded older workers before cancellation format activation."""
    store = private_state.store(vault_root, STORE_DIRNAME)
    with FileLock(store / ".lock", timeout=0):
        private_state.sync_directory(store)


def parse_handoff_token(value: object) -> str | None:
    """Return a handoff's upload token in either published form, or None.

    A personal cell issues its ticket directly. A Cloud cell wraps the same
    ticket in the gateway's routing envelope. Recognition grants no authority:
    the receiving endpoint verifies whichever form arrives.
    """
    if (parse_ticket(value) is not None or parse_ticket(value, resumable=True) is not None
            or cloud_origin.envelope_nonce(value) is not None):
        return value  # type: ignore[return-value]
    return None


def ticket_nonce(value: object) -> str | None:
    """The nonce of an upload token in any published form, or None; it names the upload without proving it."""
    return parse_ticket(value) or parse_ticket(value, resumable=True) or cloud_origin.envelope_nonce(value)


def hold_secret(nonce: str) -> str:
    """The secret of the hold that a ticket's upload becomes, derived so `imports.file` can name it from the token alone."""
    digest = hashlib.sha256(f"exomem-import-hold:{nonce}".encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def recover_bound_session(
    vault_root: Path, token: str, *, length: int, sha256: str,
) -> tuple[upload_sessions.Session, str] | None:
    """Reopen one existing session under the same ticket and a still-authorised login."""
    nonce = parse_ticket(token)
    if nonce is None:
        return None
    try:
        existing = upload_sessions.find_bound_session(
            vault_root, ticket_sha256=hashlib.sha256(nonce.encode("ascii")).hexdigest(), length=length, sha256=sha256,
        )
        if existing is None:
            return None
        session, _ = existing
        # Rechecks the issuing login: a personal login's state, or on Cloud the proof that binds this request.
        source_principal(vault_root, session.record)
    except SourceOriginBusy:
        raise
    except (upload_sessions.SessionError, ValueError, KeyError, TypeError):
        return None
    return existing


def upload_endpoint(value: str) -> str:
    """Accept only the fixed upload path over HTTPS or literal loopback HTTP."""
    import ipaddress

    # Delimiters also reject an empty query or fragment, which urlsplit omits.
    if (not isinstance(value, str) or "?" in value or "#" in value
            or any(character.isspace() for character in value)):
        raise ValueError("INVALID_UPLOAD_HANDOFF: upload_url must name a secure /upload endpoint")
    try:
        parsed = urlsplit(value)
        loopback = parsed.hostname is not None and ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        loopback = False
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme == "https" or (parsed.scheme == "http" and loopback)
        ) and bool(parsed.hostname) and parsed.path == "/upload" and not (
            parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment
        )
        if not valid or (parsed.port is not None and not 0 < parsed.port < 65536):
            raise ValueError
    except ValueError:
        raise ValueError("INVALID_UPLOAD_HANDOFF: upload_url must name a secure /upload endpoint") from None
    return value


def status_name(ticket_key: str) -> str:
    """The bearer-free name of a ticket's status record: the ticket digest's first 16 hex."""
    return "upload-" + ticket_key[:16]


_STATUS_LOCK_SECONDS = 5
#: The states of an upload in parts that can still change when its session ends.
_UNSETTLED = ("arriving", "waiting")
#: The states that end a destination status; a write of one waits for the status lock until it lands.
_FINAL_STATES = frozenset({"saved", "kept", "held", "failed", "refused", "unknown"})  # nosemgrep: ep-word-set -- this module's own closed status states, listed in the spec.
#: What a waiting save adds to a status record; any later state replaces them.
_WAITING_FIELDS = ("code", "reason", "retry")  # nosemgrep: ep-word-set -- the status-record fields this module writes for a waiting save.
#: What a held, kept or uncertain status adds; a saved status drops them, so it names no step and no file left to save.
_UNSAVED_FIELDS = ("next", "file", "kept_as", "redeem")  # nosemgrep: ep-word-set -- the status-record fields an upload carries until it is saved.
#: What a status keeps, privately, while its file arrives: when the send began, and that its last byte has come.
_ARRIVAL_FIELDS = ("arriving_since", "arrived")  # nosemgrep: ep-word-set -- the status-record fields this module writes for a running send.


def _write_status(vault_root: Path, name: str, record: dict, *, required: bool = False) -> None:
    """Write the new status without reading any other upload's receipt.

    A `required` record raises when it cannot be written: a page link answers from it.
    """
    try:
        store = private_state.store(vault_root, STATUS_STORE_DIRNAME)
        private_state.write_record(store, name, record, temp_suffix=".part")
    except OSError:
        if required:
            raise


def _ticket_end(record: Mapping[str, Any]) -> float:
    """When the ticket itself ends: before its record does, where a link spends the same upload."""
    return float(record.get("ticket_expires", record["expires"]))


def read_page(vault_root: Path, secret: str) -> dict | None:
    """A page link's own record, or None for a link that was never given here or whose last read has ended.

    It raises `OSError` or `ValueError` for a record that cannot be read now, which says nothing about its file.
    """
    store = private_state.store(vault_root, STATUS_STORE_DIRNAME)
    try:
        page = json.loads((store / f"{_PAGE_RECORD}{upload_page.digest(secret)}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    try:
        if float(page["expires"]) <= _now() or page["deployment"] != artifact_recovery.deployment(vault_root):
            return None
        if not all(isinstance(page[field], str) for field in ("ticket", "status", "binding")) or (
                type(page["max_bytes"]) is not int):
            raise ValueError
        return {**page, "principal": upload_tokens._principal_from_values(dict(page["principal"]))}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("the page record is unreadable") from None


def _end_link(vault_root: Path, stored: Path, record: Mapping[str, Any], **fields: object) -> None:
    """End one link that received nothing. The caller holds the ticket store's lock, so no send can claim it meanwhile.

    `fields` go into the upload's status, for what its owner reads.
    """
    private_state.remove(stored)
    with contextlib.suppress(OSError):
        private_state.remove(
            private_state.store(vault_root, STATUS_STORE_DIRNAME) / f"{_PAGE_RECORD}{record.get('page')}.json")
    _change_status(vault_root, status_name(stored.stem), lambda status: (
        {**status, "ticket_expires": _now(), **fields} if status.get("state") == "not_received" else None))


def withdraw(vault_root: Path, name: str) -> int | None:
    """End an upload of this login that has no whole file, with its ticket and its link; None when there is none.

    The answer is the number of bytes that it had, which an upload in parts may have some of. The ticket store's lock
    keeps every send from claiming the upload meanwhile. An upload whose send already runs is busy, since its file may
    still be saved. An unknown upload and one of another login read alike.
    """
    bindings = held_uploads._bindings()
    busy = held_uploads.HeldUploadError(
        "HELD_UPLOAD_BUSY", "A file is arriving for this upload, so it cannot be ended now. Check its status shortly.")
    try:
        status = _read_ticket_status(vault_root, name)
        if not held_uploads.owned_by(status, bindings) or float(status["expires"]) <= _now():
            return None
        for folder in (STORE_DIRNAME, _SOURCE_TICKET_STORE):
            store = private_state.store(vault_root, folder)
            with FileLock(store / ".lock", timeout=_STATUS_LOCK_SECONDS):
                for stored in store.glob(f"{name.removeprefix('upload-')}*.json"):
                    record = json.loads(stored.read_text(encoding="utf-8"))
                    if held_uploads.owned_by(record, bindings) and float(record["expires"]) > _now():
                        _end_link(vault_root, stored, record, withdrawn=True)
                        return 0
        # No ticket is left, so its status says now whether a send took it.
        status = _read_ticket_status(vault_root, name)
        state = status.get("state")
        if state == "arriving" and upload_sessions.arrival_record(vault_root, name) is None:
            if (received := upload_sessions.withdraw_receiving(vault_root, name, bindings)) is not None:
                return received
            raise busy
        # A send has claimed this upload a moment ago, and its `arriving` is not written yet.
        if state == "not_received" and float(status.get("ticket_expires", 0)) > _now():
            raise busy
    except Timeout:
        raise busy from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, upload_sessions.SessionError):
        pass
    return None


def note_page_refusal(vault_root: Path, token: str, code: str | None) -> None:
    """Keep why a page send was refused before it was claimed, so a later read of the link says the same."""
    with contextlib.suppress(OSError, ValueError):
        secret = upload_page.parse_token(token)
        page = None if secret is None else read_page(vault_root, secret)
        if page is not None:
            _change_status(vault_root, page["status"], lambda record: (
                {**record, "last_refusal": code} if record.get("state") == "not_received" else None))


def page_answer(vault_root: Path, token: object, *, on: str) -> upload_page.Answer:
    """What the holder of a link hears about its upload: on a read, or on a send that could not take the upload.

    It reads the state that `uploads.status` reads, under the login that opened the upload, and changes nothing. An
    unknown, a malformed and an ended token read alike.
    """
    secret = upload_page.parse_token(token)
    try:
        page = None if secret is None else read_page(vault_root, secret)
    except (OSError, ValueError):
        return upload_page.no_answer() if on == "read" else upload_page.answer("unknown", on=on)
    if page is None:
        return upload_page.answer("ended", on=on)
    who = page["principal"]
    if cloud_cell.is_cloud_issuer_family(who.issuer_family) and not cloud_origin.matches(who):
        return upload_page.answer("ended", on=on)
    with principal.request_scope(who):
        status = _current_status(vault_root, page["status"])
    if status["state"] == "not_found" and _status_is_there(vault_root, page["status"]):
        if on == "read":
            return upload_page.no_answer()
        status = {"state": "unknown"}
    elif status["state"] == "unknown" and status.get("arrived"):
        # The save runs, or its answer was lost and the file's status settles by itself: every byte is here.
        status = {"state": "arriving", "arrived": True}
    found = upload_page.stored_answer(status, on=on, now=_now(), max_bytes=page["max_bytes"])
    if not found.again:
        return found
    # Only the login's life lets the link take a file, so a page never asks for a send that the server refuses.
    try:
        _require_sender(vault_root, who, auth_sessions.origin_login_state_sync(
            who, outlive_access_token=held_uploads.names_login(page)))
    except SourceOriginBusy:
        return upload_page.no_answer() if on == "read" else upload_page.answer("busy", on=on)
    except ValueError:
        return upload_page.answer("ended", on=on)
    return found


def _status_is_there(vault_root: Path, name: str) -> bool:
    """Whether a live status stands under `name` although it could not be resolved, or one that cannot be read."""
    try:
        return float(_read_ticket_status(vault_root, name)["expires"]) > _now()
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        return True


def sweep_status_entry(path: Path, now: float) -> None:
    """Remove an expired status after checking for a concurrent expiry extension."""
    if path.suffix != ".json":
        return

    def expired() -> bool:
        try:
            until = float(json.loads(path.read_text(encoding="utf-8"))["expires"])
            return not math.isfinite(until) or until <= now
        except (ValueError, KeyError, TypeError):
            return True
        except OSError:
            return False

    if expired():
        with contextlib.suppress(Timeout), FileLock(path.parent / ".lock", timeout=0):
            if expired():
                private_state.remove(path)


def _change_status(vault_root: Path, name: str, change: Callable[[dict], dict | None], *,
                   terminal: bool = False) -> dict | None:
    """Rewrite one status record with `change(record)` under the status store's lock; `None` keeps it.

    The lock keeps a part's expiry extension from writing back a record that a commit has since
    settled. Return the resulting record so the sender can report a save that already finished.
    """
    try:
        store = private_state.store(vault_root, STATUS_STORE_DIRNAME)
        # A terminal write waits for the lock until it lands; a non-terminal write may skip after the short wait.
        # The lock covers one small read and write, so the wait is short; a stuck holder would pin this thread.
        with FileLock(store / ".lock", timeout=-1 if terminal else _STATUS_LOCK_SECONDS):
            try:
                record = json.loads((store / f"{name}.json").read_text(encoding="utf-8"))
            except FileNotFoundError:
                # A later redemption can still settle the session after the original ticket expired.
                if not (session := upload_sessions.arrival_record(vault_root, name)):
                    return None
                record = {**held_uploads.owner_fields(session), "expires": session["expires"], "save_bound": True}
            if not isinstance(record, dict):
                return None
            changed = change(record)
            # A redeem may save while the arrival is still publishing its earlier refusal.
            if changed is None or (record.get("state") == "saved" and changed.get("state") != "saved"):
                return record
            private_state.write_record(store, name, changed, temp_suffix=".part")
            return changed
    except (OSError, ValueError, TypeError, upload_sessions.SessionError):
        return None


def status_name_of(ticket_key: str | None) -> str | None:
    """The status record's name for a ticket digest (None when there is no digest)."""
    return status_name(ticket_key) if isinstance(ticket_key, str) else None


def visible_saved_receipt(
    vault_root: Path, receipt: object, *, record: bool = True, include_title: bool = False,
) -> tuple[object, str | None]:
    """Release the receipt and, when asked, read its title from the disclosed page snapshot."""
    from . import request_budget, source_imports, vault
    from .collection_store.connection import CollectionStoreError
    from .governance import egress, lifecycle, policy

    if not isinstance(receipt, Mapping):
        return receipt, None
    page = receipt.get("page") or receipt.get("sidecar_path")
    if page is not None and (not isinstance(page, str) or not page.casefold().endswith(".md")):
        return _withheld_receipt(receipt), None
    originals = dict.fromkeys(path for path in (receipt.get("stored_path"), receipt.get("path"))
                              if isinstance(path, str) and path and path != page)
    if page is None and (not originals or receipt.get("cite") or receipt.get("ref")):
        return _withheld_receipt(receipt), None
    title = None
    try:
        checkpoint = source_imports.receipt_read_checkpoint()
        lifecycle_view = lifecycle.receipt_lifecycle(vault_root)
        with request_budget.checking(checkpoint), policy.request_policy_snapshot():
            proof = lifecycle_view.snapshot(checkpoint)
            if proof is None:
                return _withheld_receipt(receipt), None
            compiled = policy.load(vault_root)
            # A status check must never open the original, even to prove a content-bound grant.
            if any(egress._release_level_for_path_only_snapshot(
                vault_root, path, policy=compiled, tombstones=proof.tombstones, resolve_bytes=False,
            ) != policy.DISCLOSURE_MAX for path in originals):
                return _withheld_receipt(receipt), None
            if page is not None:
                raw, guard = vault.read_bounded_guarded_bytes(vault_root, page, limit=source_imports.MAX_RECEIPT_PAGE_BYTES)
                if egress.release_level_for(vault_root, page, record=record, policy=compiled,
                                            tombstones=proof.tombstones, page_snapshot=raw) != policy.DISCLOSURE_MAX:
                    return _withheld_receipt(receipt), None
                guard.recheck(vault_root)
                if include_title:
                    title = vault.display_title_from_bytes(raw, page)
            if lifecycle_view.current(proof, checkpoint):
                return receipt, title
    except (OSError, ValueError, CollectionStoreError, lifecycle.LifecycleError, request_budget.ReadBudgetExhausted):
        pass
    return _withheld_receipt(receipt), None


def _withheld_receipt(receipt: Mapping) -> dict:
    from .client_artifacts import reused_copy

    if reused_copy(receipt):
        return {"state": upload_sessions.STATE_ALREADY_SAVED}
    return {}


def bound_to_save(record: Mapping) -> bool:
    """Whether a ticket carries a save to run on arrival (`destination` or `save`)."""
    return "destination" in record or "save" in record


def update_status(vault_root: Path, name: str, **fields: object) -> dict | None:
    """Merge fields into the status record `name`, when one exists.

    Only a bound ticket records a status, so the claim, refusal and receipt writes all no-op
    on every other ticket shape.
    """
    if fields.get("state") == "held" and "hold_expires" not in fields:
        # A held file lasts one hold TTL from its arrival, not from the ticket's issue.
        fields = {**fields, "hold_expires": _now() + held_uploads.HOLD_TTL_SECONDS}
    if fields.get("state") == "arriving":
        fields = {"arriving_since": _now(), **fields}

    return _change_status(vault_root, name, lambda record: _merged(record, fields),
                          terminal=fields.get("state") in _FINAL_STATES)


def _merged(record: dict, fields: Mapping[str, object]) -> dict | None:
    """`record` with `fields` written over it, or None when the write would move a settled upload back."""
    # A claim moves only a ticket that has received nothing; a settled upload never reads as arriving again.
    if fields.get("state") == "arriving" and record.get("state") != "not_received":
        return None
    if record.get("state") == "waiting" and "state" in fields:
        # A save that waited and then settled no longer reports why it waited.
        record = {key: value for key, value in record.items() if key not in _WAITING_FIELDS}
    if "state" in fields:
        # A send that ended, or that begins again, leaves nothing of the one before it, and only its claim says
        # whether it came by the link.
        gone = (*_ARRIVAL_FIELDS, *(("by_link",) if fields["state"] in ("arriving", "not_received") else ()))
        record = {key: value for key, value in record.items() if key not in gone}
    if fields.get("state") == "saved":
        record = {key: value for key, value in record.items() if key not in (*_UNSAVED_FIELDS, *_WAITING_FIELDS)}
    changed = {**record, **fields}
    if fields.get("state") in _FINAL_STATES and record.get("replay"):
        # The settle reads the save's own replay record, so the status never outlives that record.
        until = max(float(identity["until"]) for identity in record["replay"])
        changed["expires"] = min(float(changed.get("expires", until)), until)
    return changed


def extend_status(vault_root: Path, name: str, until: float) -> bool:
    """Mark the opened parts session as arriving and keep its status through `until`."""
    def extend(record: dict) -> dict | None:
        state = record.get("state")
        expires = float(record.get("expires", 0))
        if state == "not_received":
            return {**record, "state": "arriving", "arriving_since": _now(), "expires": max(expires, until)}
        if state in _UNSETTLED and expires < until:
            return {**record, "expires": until}
        return None

    return _change_status(vault_root, name, extend) is not None


def mark_arrived(vault_root: Path, name: str) -> None:
    """Say, privately, that the last byte of a running send has come: what is left is the save."""
    _change_status(vault_root, name, lambda record: (
        {**record, "arrived": True} if record.get("state") == "arriving" else None))


def end_arrival(vault_root: Path, name: str, *, state: str, code: str, reason: str) -> None:
    """Settle a status that still reads arriving or waiting when its parts session ends.

    If the save kept the file in intake, the pin survives the session and its reference stays available.
    """
    def settled(record: dict) -> dict | None:
        if record.get("state") not in (*_UNSETTLED, "not_received"):
            return None
        kept = {key: value for key, value in record.items() if key not in (*_WAITING_FIELDS, *_ARRIVAL_FIELDS)}
        if isinstance(kept.get("kept_as"), str):
            return {**kept, "state": "kept", "expired_custody": {"state": state, "code": code, "reason": reason}}
        return {**kept, "state": state, "code": code, "reason": reason}

    _change_status(vault_root, name, settled, terminal=True)


def settle_arrival(root: Path, session: dict) -> tuple[dict | str | None, bool]:
    """Read the save's own evidence. A missing replay identity proves nothing."""
    name = session["source_handoff"]["status"]
    try:
        ticket = _read_ticket_status(root, name)
        if ticket.get("binding") != session["binding"]:
            return None, True
        receipt = ticket.get("receipt", "pending") if ticket.get("state") == "saved" else None
        terminal, committed, uncertain, _ = _replayed(ticket)
        if terminal is not None:
            return _first_row(terminal) or receipt or "pending", False
        if committed or receipt is not None:
            return receipt or "pending", False
        return None, uncertain or not ticket.get("replay")
    except (OSError, ValueError):
        return None, True


def arrival_receipt(session: dict, receipt: dict | str) -> dict:
    return {"outcome": "Saved the file.", "diagnostics": {
        "status": session["source_handoff"]["status"], "receipt": receipt}}


class UnprovenRemedy(OSError):
    """The live session still owns the file because its remedy cannot be verified."""


def release_remedy(root: Path, session: dict, part: Path, *, expired: bool) -> bool:
    """Finish a permanent refusal under the session lock. Only a released hold needs the private bytes."""
    from . import write_intake_kept, write_intake_pins

    details = session.get("receipt", {}).get("diagnostics", {})
    save = details.get("save", {})
    ref = session.get("kept_as") or save.get("kept_as")
    if "receipt" in details or session["state"] == upload_sessions.FAILED:
        return False
    name, target = session["source_handoff"]["status"], session["target"]
    # A redeem can finish as soon as the row commits, even before its publication hook.
    receipt, _ = settle_arrival(root, session)
    custody = write_intake_pins.upload_custody(root, ref, arrival=True) if ref and receipt is None else "missing"
    if receipt is not None or custody == "saved":
        fields = {"state": "saved"}
    elif custody == "kept":
        fields = {"state": "kept", "kept_as": ref, "redeem": write_intake_kept.redeem_call(ref),
                  "next": "the call in `redeem` saves the kept file"}
    elif custody == "missing":
        with held_uploads.job_binding(session["binding"]):
            try:
                handle = held_uploads.existing(root, target["hold_secret"])
                if handle is None and not expired and part.is_file():
                    handle = held_uploads.hold_verified_file(
                        root, part, sha256=session["sha256"], lane=target["lane"], filename=target["filename"],
                        content_type=target["content_type"], max_bytes=held_uploads.hold_limit(session=True),
                        secret=target["hold_secret"], status=name, part_sent=True,
                        login=session.get(held_uploads.LOGIN_FIELD))
            except (OSError, held_uploads.HeldUploadError) as error:
                raise UnprovenRemedy("the session still owns the file") from error
        if handle is None:
            raise UnprovenRemedy("the held file cannot be verified")
        fields = {"state": "held", "file": handle["file"], "next": redeem_step(target["lane"]),
                  "hold_expires": datetime.fromisoformat(handle["expires_at"]).timestamp()}
    else:
        raise UnprovenRemedy("the kept save cannot be checked yet")
    if fields["state"] == "saved":
        session["receipt"] = arrival_receipt(session, receipt or "pending")
    else:
        published = update_status(root, name, **fields, code=save.get("code"), expires=session["expires"])
        if published and published["state"] == "saved":
            session["receipt"] = arrival_receipt(session, published["receipt"])
            fields = {"state": "saved"}
    if session.get("remedy") != fields:
        session["remedy"] = fields
        upload_sessions._write_record(part.parent, session)  # noqa: SLF001 - durably transfer custody before unlink
    return fields["state"] == "held"


def arrival_wait(expires: float) -> str:
    deadline = datetime.fromtimestamp(expires, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    return f"The file arrived but is not saved yet, so Evermatter will keep trying to save it automatically until {deadline}."


def wait_for_save(vault_root: Path, name: str, *, code: str, reason: str) -> None:
    """Say on a status that every byte of its upload in parts arrived and the save waits, with why and what retries it.

    The retry wording follows the session's own: a read of the session retries a parked save, and the server
    also retries one that waits only for a busy or warming vault.
    """
    def waiting(record: dict) -> dict | None:
        # Pinning publishes kept before the parts session can publish its retry.
        if record.get("state") not in (*_UNSETTLED, "kept"):
            return None
        action = "send the file again with the same upload values"
        retry = (f"To retry the save, {action}. The server keeps every byte until the upload expires, "
                 "including after a restart." if upload_sessions.retries_itself(code) else
                 f"Once the cause is resolved, {action} to retry the save. The server keeps every byte "
                 "until the upload expires.")
        return {**{key: value for key, value in record.items() if key not in ("next", "file", *_ARRIVAL_FIELDS)},
                "state": "waiting", "code": code, "reason": reason, "retry": retry}

    _change_status(vault_root, name, waiting)


def remember_save(vault_root: Path, name: str, *, key: str, digest: str, expires_after: float) -> None:
    """Keep, privately on the status record, the replay identity an arrival save runs under.

    `uploads.status` reads that save's stored result through it when the send's own answer was
    withheld or unknown. An Evidence save that retries under a new name adds a second identity.
    """
    identity = {"key": key, "digest": digest, "until": _now() + expires_after}

    def remember(record: dict) -> dict:
        # A parked save can reuse its claim on every retry. Keep each claim once, with its current expiry.
        previous = [
            entry for entry in record.get("replay", [])
            if isinstance(entry, Mapping) and (entry.get("key"), entry.get("digest")) != (key, digest)
        ]
        return {**record, "replay": [*previous, identity]}

    _change_status(vault_root, name, remember, terminal=True)


def mark_saved(vault_root: Path, name: str, receipt: Mapping[str, Any]) -> None:
    """Say on a status record that a save of its held file stored it, by whichever call redeemed the hold.

    A redemption can beat publication of its remedy. A running arrival records its own fuller receipt.
    """
    _change_status(vault_root, name, lambda record: None if (
        record.get("state") == "arriving"
        and (upload_sessions.arrival_record(vault_root, name) or {}).get("state") != upload_sessions.COMMITTED
    ) else _merged(
        {key: value for key, value in record.items() if key not in ("code", "reason")},
        {"state": "saved", "receipt": dict(receipt)}), terminal=True)


def mark_saved_pending(vault_root: Path, name: str) -> None:
    """Say that the arrival save committed while its receipt was withheld; a receipt already written stays."""
    def pending(record: dict) -> dict | None:
        if record.get("state") == "saved" and isinstance(record.get("receipt"), Mapping):
            return None
        return {**{key: value for key, value in record.items() if key not in _UNSAVED_FIELDS},
                "state": "saved", "receipt": "pending"}

    _change_status(vault_root, name, pending, terminal=True)


def mark_redeeming(vault_root: Path, name: str) -> None:
    """Say that a save claimed the held file this status names, so the status never reads as an expired hold.

    Only a `held` status moves: an arrival save claims its own hold while its status reads arriving, and the
    arrival settles that status itself.
    """
    _change_status(vault_root, name, lambda record: (
        {**record, "state": _REDEEMING} if record.get("state") == "held" else None))


def mark_held_again(vault_root: Path, name: str, hold_expires: float) -> None:
    """Put a status back to `held` when the save that claimed its hold stored nothing and the hold was restored."""
    _change_status(vault_root, name, lambda record: (
        {**record, "state": "held", "hold_expires": hold_expires} if record.get("state") == _REDEEMING else None),
        terminal=True)


def mark_kept(vault_root: Path, name: str, ref: str) -> None:
    """Say on a status record that its file is kept with the save `ref`: no hold expiry ends it."""
    _change_status(vault_root, name, lambda record: {
        **{key: value for key, value in record.items() if key not in ("hold_expires", "file", *_ARRIVAL_FIELDS)},
        "state": "kept", "kept_as": ref,
    })


def refused_ticket_sentence(vault_root: Path, token: str) -> str:
    """What a refused claim of `token` says: a ticket whose status record lives may have saved its file.

    Only a bound ticket records a status, and the record outlives the ticket by a hold's life. A token with none
    was never issued here, or was a plain ticket whose own send answered with its file.
    """
    secret = parse_ticket(token)
    if secret is None:
        return SENT_NOT_VALID
    name = status_name(hashlib.sha256(secret.encode("ascii")).hexdigest())
    try:
        store = private_state.store(vault_root, STATUS_STORE_DIRNAME)
        expires = float(json.loads((store / f"{name}.json").read_text(encoding="utf-8"))["expires"])
    except (OSError, ValueError, KeyError, TypeError):
        return SENT_NOT_VALID
    return SENT_SPENT if math.isfinite(expires) and expires > _now() else SENT_NOT_VALID


def read_status(vault_root: Path, name: object) -> dict:
    """Release an upload status and its receipt under the caller's current disclosure decision.

    The answer leads with `outcome`, one sentence the agent can repeat to the person as it stands; the fields after
    it are for the agent: `state` to branch on, and the step that `next` or `retry` names.
    """
    from . import capabilities, write_intake_kept

    record = _current_status(vault_root, name)
    status = _shown_status(record)
    title = None
    if status.get("state") == "saved" and "receipt" in status:
        status["receipt"], title = visible_saved_receipt(vault_root, status["receipt"], record=False,
                                                         include_title=True)
        receipt = status["receipt"]
        if isinstance(receipt, Mapping) and (step := picture_step(
                receipt.get("page") or receipt.get("sidecar_path"), by_link=record.get("by_link") is True)):
            status["next"] = [step]
    if "redeem" in status and isinstance(status.get("kept_as"), str) and not capabilities.has_doors():
        # The record holds the redeem as the arrival wrote it, for a list with the doors.
        status["redeem"] = write_intake_kept.redeem_call(status["kept_as"])
    if record.get("by_link") and not record.get("titled"):
        # Then the page's title is the name that the file had with whoever used the link, so no sentence repeats it.
        title = None
    outcome = _status_outcome(status, title, arrived=record.get("arrived") is True)
    return {"outcome": outcome_sentence(outcome + (_BY_LINK if status.get("by_link") else "")), **status}


def name_note(receipt: object) -> str:
    """The sentence on a shortened file name, when the save of `receipt` reports one."""
    told = receipt.get("warnings") if isinstance(receipt, Mapping) else None
    return f" {media_types.CUT_NAME_NOTE}" if media_types.CUT_NAME_NOTE in (told or ()) else ""


#: What a status adds when the file came by the page link, so the agent knows that the person sent it.
_BY_LINK = " It came by the link."


def _status_outcome(status: Mapping[str, Any], title: str | None, *, arrived: bool = False) -> str:
    """What became of the file, in the person's terms: no step, handle, path or call, which stay in the fields."""
    from .client_artifacts import reused_copy

    state = status.get("state")
    reason = str(status.get("reason") or "").rstrip(".")
    if state == "saved":
        receipt = status.get("receipt")
        kept = "Already kept" if isinstance(receipt, Mapping) and reused_copy(receipt) else "Kept"
        # A title only the disclosure check released; a pending or withheld receipt names no page.
        return (f"{kept} as {title}." if title else f"{kept}.") + name_note(receipt)
    if state == "held" or state == "kept":
        return f"Not kept yet: {reason or 'the save did not finish'}. The file is held for now, so it can still be saved."
    if state == "failed" or state == "refused":
        return f"Not kept: {reason or 'the save failed'}."
    if state == "waiting":
        if "retry_until" in status:
            return arrival_wait(status["retry_until"])
        return f"Not kept yet: {reason or 'the save cannot run now'}, so the save waits for a retry."
    if state == "arriving":
        return ("Not kept yet: the file has arrived and is being saved." if arrived else
                "Not kept yet: the file is still arriving.")
    if state == "not_received":
        return "Not kept yet: no file has arrived."
    if state == "expired":
        return f"Not kept: this upload {'was ended' if status.get('withdrawn') else 'expired'} before a file arrived."
    if state == "not_found":
        return "Not known: no upload with this status is readable here."
    if state == "unknown" and reason:
        return reason + "."
    if status.get("next") == _SAVE_AGAIN:
        return "Not known yet: save the file again; if it is already kept, that save says so."
    # `unknown` that can still change, and a save of a held file that is still running.
    return "Not known yet: check again shortly."


def picture_step(page: object, *, by_link: bool = False) -> dict[str, str] | None:
    """What follows a kept picture: its meaning, on the pages of the people and work it concerns.

    A send takes several calls, and an agent then forgets the second half of the task, so the answer names it.
    The step of a picture that came `by_link` names no page: an Evidence page carries the picked file's own name,
    also under a title, and whoever used the link chose that name.
    """
    if not isinstance(page, str) or media_types.media_type_for(page.removesuffix(".md")) != "image":
        return None
    name = page.removesuffix(".md")
    # A file's name can come from a stranger. One that closes the link or starts a line would speak as this step.
    named = not by_link and name.isprintable() and not set(name) & set("[]|#^")
    link = f"[[{name}]]" if named else "a link to this answer's page"
    return {"step": "meaning", "text": (
        "The picture is kept. Unless you saved what it says, do so now, as capture allows, on the page of each person "
        "the user knows and each piece of work it concerns: a handle or number, a date, a decision, a promise, and "
        f"why the user showed it. Put {link} into that text. Skip a passing joke, a stranger "
        "and what a page already says with this link.")}


#: What a status record keeps for this module alone.
_PRIVATE_FIELDS = ("binding", held_uploads.LOGIN_FIELD, "expires", "ticket_expires", "hold_expires", "replay", "save_bound", "titled", "expired_custody",  # nosemgrep: ep-word-set -- the status-record fields this module hides.
                   *_ARRIVAL_FIELDS)


def _status_record(vault_root: Path, name: object) -> dict:
    """The bound session's view of one upload ticket's state, or the one shared not-found answer."""
    return _shown_status(_current_status(vault_root, name))


def _shown_status(record: Mapping[str, Any]) -> dict:
    """A status without the fields that only this module reads."""
    hidden = _PRIVATE_FIELDS + (("kept_as",) if record.get("state") == "waiting" else ())
    return {key: value for key, value in record.items() if key not in hidden}


def _current_status(vault_root: Path, name: object) -> dict:
    """One upload's status as it reads now, private fields included, or the one shared not-found answer.

    Unknown, expired and other sessions' records answer identically, so a foreign session learns
    nothing; a record never carries the ticket secret or another session's held handle.
    """
    answer = {"status": "", "state": "not_found"}
    try:
        # The name is a store stem, so it must keep the issued shape exactly.
        if (not isinstance(name, str) or len(name) != len("upload-") + 16
                or not name.startswith("upload-")
                or any(character not in "0123456789abcdef" for character in name[7:])):
            return answer
        # Check the owner after reading the ticket so a concurrent admission cannot leak a handle.
        record = {}
        with contextlib.suppress(OSError, ValueError):
            record = _read_ticket_status(vault_root, name)
        session = None
        unreadable = False
        try:
            session = upload_sessions.arrival_record(vault_root, name)
        except (OSError, upload_sessions.SessionError) as error:
            # A bound ticket's hold can still belong to an unreadable live session.
            if (record.get("save_bound") or isinstance(error, upload_sessions.SessionError)) and record.get(
                    "state") in ("held", _REDEEMING, "unknown", "arriving"):
                unreadable = True
                record = {**held_uploads.owner_fields(record), "expires": record["expires"],
                          "state": "unknown", "next": _READ_AGAIN}
        if session:
            ticket = record if record.get("binding") == session["binding"] else {}
            record = {**_arrival_status(session, ticket),
                      **{field: ticket[field] for field in ("by_link", "titled") if ticket.get(field)}}
        if float(record.get("expires", 0)) <= _now():
            # The serving sweep checks expiry under the status lock before it removes a record.
            return answer
        if held_uploads.owned_by(record, held_uploads.caller_bindings(principal.effective_principal())):
            # An unused ticket past its expiry can no longer be sent: say so, not "not yet".
            if record.get("state") == "not_received" and float(record.get("ticket_expires", 0)) <= _now():
                return {"status": name, "state": "expired",
                        **({"withdrawn": True} if record.get("withdrawn") is True else {})}
            settled = {} if unreadable or (session and record["state"] == "unknown") else _settled(vault_root, record)
            if settled.get("state", record.get("state")) != record.get("state"):
                # The record's code and reason described the state the settle replaced.
                record = {key: value for key, value in record.items() if key not in ("code", "reason")}
            if settled.get("state") == "saved":
                record = {key: value for key, value in record.items() if key not in _UNSAVED_FIELDS}
            record = {**record, **settled}
            if record.get("state") == "kept" and isinstance(record.get("expired_custody"), Mapping):
                record = _expired_pin_status(vault_root, record)
            answer = {"status": name, **record}
            if record.get("state") == "held" and "hold_expires" in record:
                # The store cannot see a later save of the hold, so it shows the hold's window, not a guess.
                answer["hold_until"] = datetime.fromtimestamp(
                    float(record["hold_expires"]), UTC).isoformat(timespec="seconds")
            return answer
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return answer


def _arrival_status(session: dict, ticket: dict) -> dict:
    """The session owns the outcome. A later redemption can advance its remedy."""
    state = session["state"]
    receipt = session.get("receipt", {}).get("diagnostics", {}).get("receipt")
    base = {**held_uploads.owner_fields(session), "expires": session["expires"]}
    if receipt is not None:
        return {**base, "state": "saved", "receipt": receipt, "replay": ticket.get("replay", [])}
    if ticket.get("state") == "saved":
        return {**ticket, **base}
    if state == upload_sessions.COMMITTED:
        remedy = session.get("remedy", {})
        if not session.get("retired") and remedy.get("state") != "kept":
            return {**base, "state": "unknown", "next": _READ_AGAIN}
        if ticket.get("state") in ("kept", _REDEEMING) or (
                ticket.get("state") == "held" and remedy.get("state") != "held"):
            return {**ticket, **base}
        return {**base, **remedy}
    if state == upload_sessions.FAILED:
        if session.get("uncertain"):
            return {**base, "state": "unknown", "code": session["code"],
                    "reason": "It may not have been saved; look for it before you send it again."}
        return {**base, "state": "failed", "code": session["code"], "reason": session["reason"]}
    if session.get("uncertain") or state != upload_sessions.RETRYABLE:
        return {**base, "state": "unknown", "next": _READ_AGAIN, **({} if session.get("uncertain") else {"arrived": True}),
                "cancel": "To discard the waiting copy, pass this status name to cancel_uploads in uploads."}
    return {**base, "state": "waiting", "retry_until": session["expires"]}


def _expired_pin_status(vault_root: Path, record: dict) -> dict:
    """Resolve the candidate pin when the parts session can no longer retry it."""
    from .write_intake_pins import upload_custody

    custody = upload_custody(vault_root, record["kept_as"])
    if custody == "kept":
        return record
    fields = {key: value for key, value in record.items() if key not in _UNSAVED_FIELDS}
    if custody == "missing":
        ended = record["expired_custody"]
        if ended["state"] == "failed":
            ended = {**ended, "reason": "the upload ended and its kept file is no longer available"}
        return {**fields, **ended}
    return {**fields, "state": "unknown", "next": _READ_AGAIN}


#: What a status reads while a save of its held file runs.
_REDEEMING = "redeeming"
#: The next step of an `unknown` that can still change: the save may still finish, or the store may read again.
_READ_AGAIN = "The save's outcome is not readable yet: read this status again shortly."
#: The next step of an `unknown` that nothing will settle. A new save of the same bytes is the way out. It says the
#: file is already saved only when it can read the earlier save, so the text promises no more than that.
_SAVE_AGAIN = ("This upload's outcome can no longer be read: keep the same file again with a new upload. If this "
               "upload kept it, the new save says that the file is already saved when it can tell.")


def _replayed(record: Mapping[str, Any]) -> tuple[Mapping[str, Any] | None, bool, bool, bool]:
    """What the arrival save's own replay records prove: its stored result, whether an attempt committed, whether
    an attempt is unsettled, and whether the store could not be read now.

    The stored result is the canonical wrapper of a save that committed, or of one that found its file already
    saved: that save wrote nothing, so its result settles and never commits, and its row names the earlier page.
    """
    from . import mutation_terminal
    from .writer_lease import get_manager

    replay = [identity for identity in record.get("replay") or [] if isinstance(identity, Mapping)]
    committed = uncertain = unreadable = False
    try:
        store = get_manager().idempotency
        for identity in reversed(replay):
            key, digest = str(identity.get("key") or ""), str(identity.get("digest") or "")
            terminal = store.completed_terminal(key, digest)
            if mutation_terminal.is_canonical_terminal(terminal) and (
                    terminal.get("state") == "committed"
                    or mutation_terminal.is_reused_capture(terminal["leaf_result"])):
                return terminal, committed, uncertain, unreadable
            earlier = store.earlier_attempt_committed(key, digest)
            committed = committed or earlier is True
            uncertain = uncertain or earlier is None
    except Exception:  # noqa: BLE001 - an unreadable replay store proves nothing, so the status stays unknown, never failed
        uncertain = unreadable = True
    return None, committed, uncertain, unreadable


def _first_row(terminal: Mapping[str, Any]) -> dict:
    """The first file row of a stored result, without the held file's id, or {} when it names none."""
    leaf = terminal["leaf_result"]
    rows = leaf.get("files") if isinstance(leaf, Mapping) else None
    receipt = dict(rows[0]) if isinstance(rows, list) and rows and isinstance(rows[0], Mapping) else {}
    receipt.pop("file_id", None)
    return receipt


def recovered_save(vault_root: Path, name: str, *, committed: bool) -> dict | None:
    """Recover a reuse or confirmed session receipt from the original claim, never a lookup by bytes."""
    from . import mutation_terminal

    try:
        record = _read_ticket_status(vault_root, name)
    except (OSError, ValueError):
        return None
    terminal = _replayed(record)[0]
    if terminal is None or not (committed or mutation_terminal.is_reused_capture(terminal["leaf_result"])):
        return None
    return _first_row(terminal) or None


def _read_ticket_status(vault_root: Path, name: str) -> dict:
    store = private_state.store(vault_root, STATUS_STORE_DIRNAME)
    record = json.loads((store / f"{name}.json").read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError("the ticket status is unreadable")
    return record


def _settled(vault_root: Path, record: Mapping[str, Any]) -> dict:
    """The fields an ended upload's status reads as now; it writes nothing.

    An arrival save whose answer was withheld or unknown is settled from its own replay record: a
    committed result, or one that found the file already saved, reads `saved` with its receipt. A save
    that committed nothing reads `held` with the redeem step only while its hold is still there. A held
    file whose hold window passed with no save of it reads `failed`, because every save of a hold marks
    its status. Anything else stays `unknown`: a later read is its next step only while the save can still
    finish or the store could not be read, and a new save of the same file is the next step of the rest.
    """
    state = record.get("state")
    hold_ended = float(record.get("hold_expires") or 0) and float(record["hold_expires"]) <= _now()
    if state == _REDEEMING:
        # A save claimed the hold; its outcome is not on the record yet, so it is never read as failed. Past the
        # hold, that save can no longer mark this status, so no later read settles it.
        return ({"state": "unknown", "next": _SAVE_AGAIN} if hold_ended else
                {"next": "A save of the held file is running: read this status again shortly."})
    pending = state == "saved" and record.get("receipt") == "pending"
    # A bound save can lose its final reply before the arrival records its outcome. Destination uploads
    # poll for a complete receipt, so they keep their recorded state until the arrival publishes it.
    in_flight = state in _UNSETTLED and record.get("save_bound") is True and bool(record.get("replay"))
    if state not in ("held", "unknown") and not pending and not in_flight:
        return {}
    # A save that found its file already saved spent the hold, so the replay is read before the hold.
    terminal, committed, uncertain, unreadable = _replayed(record)
    if terminal is not None:
        return {"state": "saved", "receipt": _first_row(terminal) or "pending"}
    if committed or pending:
        return {"state": "saved", "receipt": "pending"}
    if in_flight:
        # A recorded wait still has its retry step. An arrival save whose verdict is unreadable gives the read step.
        return {} if state == "waiting" else {"state": "unknown", "next": _READ_AGAIN}
    if state == "held" and hold_ended:
        return {"state": "failed", "code": "HELD_UPLOAD_EXPIRED",
                "reason": "the held file expired before a save kept it; send it again"}
    if state == "held" or (record.get("replay") and not uncertain):
        # No attempt committed: the file is held when its hold is still there, and the save can run again.
        handle = held_uploads.live(vault_root, (record.get("file") or {}).get("download_url"))
        if handle is not None:
            return {} if state == "held" else {
                "state": "held", "file": handle["file"], "hold_until": handle["expires_at"],
                "next": redeem_step(handle["lane"])}
    # The arrival save has ended, and its hold is gone or its replay cannot tell: nothing will write the outcome
    # later, so only a store that could not be read now is worth reading again.
    return {"state": "unknown", "next": _READ_AGAIN if unreadable else _SAVE_AGAIN}


def redeem_step(lane: str) -> str:
    """The save call that keeps a held file of `lane`, as a status or a send answer names it."""
    tool, _ = _public_call(held_uploads.LANE_COMMANDS[lane])
    # The closing clause: on real models, an agent that redeemed a held file told the person each step it took.
    return (f"{tool} with this `file` in `files` keeps it before the hold expires; then tell the person whether "
            "it is saved, not the steps that led there or the file's hash or size")


def _public_call(command: str) -> tuple[str, dict]:
    """The public tool name and arguments that spell one internal command."""
    from . import operation_entries

    return operation_entries.spell_call(command, {}, "public")


#: The read_instructions topic that describes the send as an HTTP interface.
SEND_TOPIC = "uploads.request"


def send_request_help() -> dict:
    """The request that a one-request ticket takes, for an agent that has no skill and so no upload block.

    An interface and no command: a reader of the packaged text sees all of it, it is the same for every caller but for the
    name of the status read, and it holds no value of a ticket. An agent with the skill uses the block, so no reply carries this text.
    """
    return {
        "topic": SEND_TOPIC,
        "use": ("Only for a client without the Evermatter skill. Where the skill is installed, do what it says of a file on a "
                "disk: its upload block, where it has one, also sends a large file in parts."),
        "request": {
            "method": "POST",
            "address": ("the reply's `send.url`, or for several files that of the file's own ticket in `tickets`; follow no "
                        "redirect"),
            "headers": {"Authorization": "the word Bearer, a space and the `send.ticket` beside that address"},
            "body": "multipart/form-data, encoded by the client's own form support, which also writes the header with its boundary",
            "fields": {
                "file": "the file's bytes, with its file name",
                "lane": "after upload_files only: the lane that you asked for",
                "hold": "after upload_files only: 1",
                "filename": "after upload_files only, and only if you gave a filename there: the same name",
            },
        },
        "answer": {
            "outcome": ("The sentence for the person, whether the file is saved or refused; `reason` and `code` are only for "
                        "you. Where `unclear` applies, settle that first."),
            "no_connection": ("Where no connection to the address opens, nothing was sent and this app cannot send the file. Do "
                              "the upload reply's next step for such an app now, before you answer the person."),
            "stored_path": "The file is saved as Evidence.",
            "file": ("The file is held and not saved yet. Do the step in the `next` beside it; with none there, pass this value "
                     "in `files` of the save that the upload reply's `next` names."),
            "unclear": ("The file may be saved after no answer, a server error with no `outcome`, an answer that is not JSON or "
                        "has none of these fields, a `save.state` of `unknown`, or the refusal of a ticket that was already "
                        f"used. Send and save nothing yet. Read {file_routes.status_read()} with the upload "
                        "reply's `diagnostics.status` or `status`; for several files, with the `status` of the file's own ticket "
                        "in `tickets`. If there is no status, but the reply or that ticket has `saves_to`, look for the file "
                        "in the memory, and if it is not there say that the outcome is not known. With no status and no "
                        "`saves_to`, the file was only to be held, so it is not saved."),
            "too_large": ("The code TOO_LARGE also comes for a form without its boundary. Check the file's size before you call "
                          "it too large."),
        },
        "if_the_client_or_person_refuses": ("A send that the client or the person refused stays refused: send neither the file nor its text in another "
                    "way, and say at most how the person can add it."),
        "limits": ("Send each ticket's file once, only to that reply's own address. The ticket is a secret: show it to nobody, "
                   "but a `page` link that a reply gives for the person is theirs. One request usually takes up to 100 MB; "
                   "`max_bytes` can name the larger limit for parts. Send several files one at a time. A larger file, a reply with `resumable` and an import need the skill's block, and some servers "
                   "take no larger file: take the reply's next step instead."),
    }


#: The end of a send step whose request an app without the skill can make by itself, for one file or for each of several.
_DESCRIBED = ("With no such skill, and if this app can send a file in a web request of its own, "
              f"read_instructions(topic='{SEND_TOPIC}') describes that request. An app that can send neither way takes the "
              "next step instead.")

#: Where the packaged block lives, named for an agent that has not loaded the skill: a place to read, never a command.
_BLOCK_PLACE = "the upload block in the Evermatter skill's upload-block reference; load the skill first if it is not loaded"


def _send_step(what: str, *, lane: bool = True, described: bool = False) -> dict:
    """The send step of every ticket lane: the packaged upload block sends the file, and no text here is a command.

    The block's arguments are the reply's `send` values and the caller's own words: the file's path and, for a call
    to a tool that takes a lane, the lane and the file's name that the caller asked for. No lane or name of the reply is named,
    so no server text reaches the caller's shell as a word of the run command. A save-bound ticket (`lane` false) takes
    no lane. The step names where the block lives, because an agent that has not loaded the skill otherwise writes its
    own send. `described` is for one file in one request, whose send `SEND_TOPIC` describes to an app without the skill.
    """
    words = ("`send.url`, `send.ticket`, the file's path, and the lane and file name that you asked for in this call"
             if lane else "`send.url`, `send.ticket` and the file's path, and no lane or file name")
    return {
        "step": "send",
        "text": (f"Send {what} once with {_BLOCK_PLACE}. Give it {words}. "
                 f"A send that keeps nothing leaves this upload usable for up to {MAX_SENDS} sends; a send that "
                 f"fails after the file arrives uses it up. Tell the person only the outcome that the block prints. "
                 + (_DESCRIBED if described else "With no shell or no such skill, take the next step instead.")),
    }


#: The sentences the served sender prints; the first one a failure leads with. A failure before any
#: byte of the file is sent leads with `_NOT_KEPT` and its reason in the person's terms, so the agent can repeat it
#: as it stands; the personal line fills it with printf, so its reasons are kept apart from it. It says "this time"
#: because a rerun can fail after an earlier run kept the file, and a plain "Not kept" would deny that save.
_NOT_KEPT = "Not kept this time: %s."
_FILE_UNREADABLE = "the file could not be read"
_NO_REACH = "this sandbox could not reach Evermatter"
_REFUSED = "Evermatter refused this send"
#: The personal line checks the sender's digest before it runs it, so every personal send needs one of the two.
_NO_DIGEST = "this sandbox has no sha256sum or shasum"
_SENT_FILE = _NOT_KEPT % _FILE_UNREADABLE
_SENT_CHANGED = _NOT_KEPT % "the file changed after its upload began"
_SENT_FOLDER = _NOT_KEPT % "this sandbox could not open a private folder for the upload"
_SENT_NETWORK = _NOT_KEPT % _NO_REACH
_SENT_PART = ("Not sent: a part of the file could not be sent. The file is not kept yet; "
              "run the same line again to resume.")
SENT_UNKNOWN = "Whether it was saved is not known yet."
_SENT_OPEN = _NOT_KEPT % "the upload could not start"
_RETRY_OPEN = "diagnostics: run the same line again to open or resume the upload"
#: A save-bound upload's way out of a refusal that repeats on every rerun: the new ticket gets its own folder.
_SAVE_ONCE_MORE = "call the same save once more for a new upload"
_NO_RERUN = ("diagnostics: running the same line again gets the same answer; if the status read finds the file "
             f"not saved, {_SAVE_ONCE_MORE}")
_SENT_REFUSED = _NOT_KEPT % _REFUSED
_SENT_NO_DIGEST = _NOT_KEPT % _NO_DIGEST
_SENT_RUNNING = "This upload is already running; wait for it to finish."
#: A rerun whose credential was spent: the line says the upload may have been saved; the status read
#: that answers it sits on the `diagnostics:` line, where mechanics belong.
SENT_SPENT = "This upload was already used or has expired; it may have been saved."
#: A refused send whose ticket left no status here: it was never issued, or it was a plain ticket whose own send
#: already answered. No save of it can be pending, so the sentence names none.
SENT_NOT_VALID = "Not sent: this upload was never valid here, or it was already used; ask for a new upload."
#: Failures before the personal sender runs still name the status read for a repeat: an upgrade can change the
#: sender's digest after a previous attempt saved the file.
_READ_STATUS = 'diagnostics: inspect_memory operation="uploads.status"'
#: The gateway's own answers on the Cloud line, which carry no `outcome` of the cell's. A 429 and a 503 share
#: one sentence that names no time: the gateway puts it in `Retry-After`, which only a curl from 7.84 on can
#: print, and as a number of seconds or a date.
_CLOUD_TICKET_REFUSED = "Evermatter Cloud refused this upload ticket."
_CLOUD_TOO_LARGE = "Not sent. File exceeds Evermatter Cloud's limit."
_CLOUD_BUSY = "Evermatter Cloud is unavailable. Try again later."
_CLOUD_SAVED = "Saved the file."
_CLOUD_ALREADY_SAVED = "Already saved. This attempt added no details."
_CLOUD_RETAINED = "Not saved. The file is still available."
#: The gateway's own refusal ended a kept Cloud upload: its ticket cannot open another, and the status read on the
#: next line says whether the file was saved.
_CLOUD_ENDED = "This upload has ended, and it may have been saved. If it was not, save the file again."


class _GatewayAnswer(NamedTuple):
    """One of the gateway's own answers, which both Cloud clients print as a sentence of their own."""

    statuses: tuple[int, ...]
    sentence: str
    #: The gateway refuses the ticket or the file with it, so it is the gateway's only on the requests that carry
    #: them: the one-request send and the session open. A session's own routes may give the same status otherwise.
    carried: bool
    #: The one-request line follows it with the status read: only a refused ticket may be one that an earlier run
    #: spent on a save. The sender follows each with the status read, because a part or a commit may come before.
    status_read: bool


#: The one table both Cloud clients render the gateway's own answers from.
_GATEWAY_ANSWERS = (
    _GatewayAnswer((401,), _CLOUD_TICKET_REFUSED, carried=True, status_read=True),
    _GatewayAnswer((413,), _CLOUD_TOO_LARGE, carried=True, status_read=False),
    _GatewayAnswer((429, 503), _CLOUD_BUSY, carried=False, status_read=False),
)


def _gateway_arms(pattern: Callable[[int, _GatewayAnswer], str], action: Callable[[_GatewayAnswer], str],
                  separator: str = "", *, carried: bool | None = None) -> str:
    """The shell case arms for the gateway's own answers: `pattern` matches one status, `action` runs on a match.

    `carried` keeps only the answers whose `carried` is that value; None keeps them all.
    """
    return separator.join("|".join(pattern(status, answer) for status in answer.statuses) + f"){action(answer)};;"
                          for answer in _GATEWAY_ANSWERS if carried in (None, answer.carried))


#: Where a personal server serves the sender; deployments already pass `GET /upload/sessions/*`.
SENDER_PATH = upload_sessions.SESSIONS_PATH + "/sender"
#: The sender's first line, which tells a reader of the served file what it is. The served line runs a fetched
#: file only when its SHA-256 is the one the line pins, so a login page, a portal or a changed sender never runs.
SENDER_MARKER = "#evermatter"
_SENDER_FILE = "upload_sender.sh"
#: The sender's private folder for one upload is this prefix and the SHA-256 of its ticket, under `$TMPDIR`.
UPLOAD_FOLDER = "evermatter-upload-"
#: The copy of the sender that the Cloud form keeps in that folder for a rerun.
KEPT_SENDER = "sender"
#: The personal sender prints this whole JSON value without parsing it in the shell.
RECEIPT_HEADER = "Exomem-Upload-Receipt"
OUTCOME_HEADER = "Exomem-Upload-Outcome"

def outcome_sentence(text: object) -> str:
    """Keep the plain outcome on one line for clients and shell output."""
    return " ".join(str(text).split()).replace('"', "'").replace("\\", "/")


def _sh(text: str) -> str:
    """One shell word in single quotes: the form the sender and both lines take every literal in."""
    return "'" + text.replace("'", "'\\''") + "'"


def personal_base(base_url: str | None = None) -> str:
    """The personal server's public base URL, the one source for its send routes and its sender."""
    return (base_url if base_url is not None else os.environ.get("EVERMATTER_BASE_URL", "")).rstrip("/")


def render_sender(*, cloud: bool = False) -> str:
    """The sender script with this server's caps and sentences filled in, exactly as the route serves it.

    It takes the server's base as an argument, so its bytes do not depend on a login's resource. `cloud` renders
    the form a Cloud cell serves (add-cloud-upload-sessions D8). It ends without a newline: the line reads it
    through `$(...)`, which strips trailing newlines, and hashes what it read, so the served bytes are the hashed
    bytes.
    """
    from importlib.resources import files

    one, most = ticket_limit(), upload_sessions.max_bytes_from_env()
    fills = {
        "CLOUD": "1" if cloud else "''", "UPLOAD_FOLDER": _sh(UPLOAD_FOLDER), "KEPT_SENDER": _sh(KEPT_SENDER),
        "ONE_REQUEST_BYTES": str(one), "SESSION_BYTES": str(most),
        "PART_BYTES": str(upload_sessions.PART_BYTES), "TUS_VERSION": _sh(upload_sessions.TUS_VERSION),
        "SECRET_HEADER": _sh(upload_sessions.SECRET_HEADER), "STATE_HEADER": _sh(upload_sessions.STATE_HEADER),
        "STATE_SAVED": _sh(upload_sessions.STATE_SAVED), "STATE_FAILED": _sh(upload_sessions.FAILED),
        "STATE_RETRYABLE": _sh(upload_sessions.RETRYABLE), "STATE_RECEIVING": _sh(upload_sessions.RECEIVING),
        "STATE_VERIFYING": _sh(upload_sessions.VERIFYING), "STATE_COMMITTING": _sh(upload_sessions.COMMITTING),
        "SENT_FILE": _sh(_SENT_FILE), "SENT_CHANGED": _sh(_SENT_CHANGED),
        "SENT_FOLDER": _sh(_SENT_FOLDER), "SENT_NETWORK": _sh(_SENT_NETWORK),
        # The sender's printf fills the measured size into the one %s.
        "SENT_TOO_LARGE": _sh(_NOT_KEPT % f"the file is %s bytes, over Evermatter's limit of {max(one, most):,} bytes"),
        "SENT_PART": _sh(_SENT_PART), "SENT_UNKNOWN": _sh(SENT_UNKNOWN), "SENT_OPEN": _sh(_SENT_OPEN),
        "SENT_REFUSED": _sh(_SENT_REFUSED), "SENT_NO_DIGEST": _sh(_SENT_NO_DIGEST), "SENT_SPENT": _sh(SENT_SPENT),
        "SENT_RUNNING": _sh(_SENT_RUNNING), "READ_STATUS": _sh(_READ_STATUS),
        "RECEIPT_HEADER": _sh(RECEIPT_HEADER),
        "OUTCOME_HEADER": _sh(OUTCOME_HEADER),
        "RETRY_OPEN": _sh(_RETRY_OPEN), "RETRY_STATUSES": _RETRY_STATUSES,
        "STATE_ALREADY_SAVED": _sh(upload_sessions.STATE_ALREADY_SAVED), "STATE_HELD": _sh(upload_sessions.STATE_HELD),
        "STATE_KEPT": _sh(upload_sessions.STATE_KEPT), "CLOUD_SAVED": _sh(_CLOUD_SAVED),
        "CLOUD_ALREADY_SAVED": _sh(_CLOUD_ALREADY_SAVED), "CLOUD_RETAINED": _sh(_CLOUD_RETAINED),
        "CLOUD_ENDED": _sh(_CLOUD_ENDED), "NO_RERUN": _sh(_NO_RERUN),
        "GATEWAY_ANSWERS": 'case $1/$2 in '
        + _gateway_arms(lambda status, answer: f"{status}/{'?*' if answer.carried else '*'}",
                        lambda answer: f" say {_sh(answer.sentence)} ", " ")
        + " *) return 1 ;; esac",
        "ENDED": _ended_test('header {} "$2"', "$1"),
        # A bare 401, 404 or 410 may be the gateway's for the moment, as may a "try later" status.
        "RERUN_STATUSES": "|".join(map(str, _TERMINAL_REFUSALS)) + "|" + _RETRY_STATUSES,
    }
    script = files(__package__).joinpath(_SENDER_FILE).read_text(encoding="utf-8").rstrip("\n")
    for name, value in fills.items():
        script = script.replace(f"@@{name}@@", value)
    if "@@" in script or not script.startswith(SENDER_MARKER + "\n"):
        raise RuntimeError("the upload sender template and its fills disagree")
    return script


def _bound_reply(
    lane: str, endpoint: str, filename: str | None, status: str, cap: int, ttl: int, *, credential: str | None,
    home: str | None, page: str | None = None,
) -> dict:
    """A bound upload's reply: the plain outcome first, the upload values in `send`, the rest in diagnostics.

    `send` holds the two values the packaged upload block needs and no command: the skill's own text writes the
    command, and a server text never does. A personal server and a Cloud cell that serves sessions take a file
    above one request's cap in parts, up to a session's cap; any other Cloud cell takes one request.

    `page` is the link for the person. Without a `credential` it is the only way to send: the call named no path.
    """
    # The picture's meaning is lost with the picture in a client that can only look at it.
    picture = filename is not None and media_types.media_type_for(filename) == "image"
    if credential is None:
        return {
            "outcome": outcome_sentence("The file is not kept yet. The person sends it with the link."),
            "page": page,
            "next": [file_routes.page_step(lane, home=home, picture=picture, from_path=False), _status_step(status)],
            "diagnostics": {
                "status": status, "lane": lane, "ttl_seconds": upload_page.SEND_SECONDS, "max_bytes": cap,
                **({"filename": filename} if filename is not None else {}),
                "hold": True, "committed": False, "handoff_status": "handoff_prepared",
            },
        }
    if home is None or cloud_origin.upload_sessions_enabled():
        cap = max(cap, upload_sessions.max_bytes_from_env())
    return {
        "outcome": outcome_sentence("The file is not kept yet."),
        "send": _send(endpoint, credential),
        **({"page": page} if page is not None else {}),
        "next": [_send_step("the file", lane=False, described=True),
                 file_routes.page_step(lane, home=home, picture=picture) if page is not None else
                 file_routes.no_send_step(lane, home=home, picture=picture, described=True),
                 _status_step(status)],
        "diagnostics": {
            "status": status, "lane": lane, "upload_url": endpoint, "ttl_seconds": ttl, "max_bytes": cap,
            "filename": filename, "hold": True, "committed": False,
            "handoff_status": "handoff_prepared", "if_transfer_fails": TRANSFER_FAILURE,
        },
    }


def _send(endpoint: str, ticket: str) -> dict:
    """The values an upload reply hands the agent: the ticket's own address and the ticket."""
    return {"url": endpoint, "ticket": ticket}


def _attachment_step(saved_to: dict | None) -> dict:
    """The first step of every ticket reply: an agent holding a file handle needs no ticket."""
    if saved_to is not None:
        text = (f"Holding the file as an attachment? Skip this ticket: pass it in `files` of "
                f"save_evidence with scope {saved_to['scope']} and category {saved_to['category']}.")
    else:
        text = ("Holding the file as an attachment? Skip this ticket: pass it in `files` of "
                "save_source with a title, or save_evidence with scope and category.")
    return {"step": "attachments", "text": text}


#: How an agent reads a failed transfer, in every upload and download reply and the tool guide's copy.
TRANSFER_FAILURE = (
    "Evermatter answered this call, so it is up. A transfer from your sandbox that fails before any HTTP "
    "status, such as a failed name lookup or a refused connection, is the sandbox's network, not an "
    "Evermatter outage. After a timeout the outcome is unknown: report it as unknown."
)


def _outcome(lane: str, saved_to: dict | None, resumable: bool, resumable_hold: bool = False) -> str:
    """One line the agent can repeat to the person: the file is not kept yet, and what keeps it."""
    if lane == held_uploads.IMPORT_LANE:
        return "The archive is not kept yet; it is imported once it is sent."
    if saved_to is not None:
        return "The file is not kept yet; it is saved as proof as soon as it arrives."
    if resumable_hold:
        return "The file is not kept yet; it is held once its upload finishes, and kept when it is saved."
    if resumable:
        return "The file is not kept yet; it is kept once its upload finishes."
    return "The file is not kept yet; it is kept once it is sent and saved."


def say_evidence_by_place(reply: dict) -> dict:
    """The reply to a call that gave a scope and a category and no lane: it says the lane that the call now has."""
    return {
        **reply,
        "outcome": reply["outcome"] + " It goes to Evidence, because the call gave a scope and a category and no lane.",
        "warnings": [*reply.get("warnings", ()), "Where the send asks for the lane of this call, give it evidence."],
    }


def place_refusal(lane: str, place: Sequence[str]) -> str | None:
    """What to change when a lane cannot take the `place` fields (`scope`, `category`) that a call gave, else None."""
    given = " and ".join(f"`{name}`" for name in place)
    if lane == held_uploads.IMPORT_LANE:
        return f"lane import takes no scope or category: leave {given} out"
    if lane != "evidence":
        return (f"only lane evidence takes `scope` and `category`: leave {given} out to keep lane {lane}, or send "
                "lane evidence with both")
    missing = next((name for name in ("scope", "category") if name not in place), None)
    return None if missing is None else (
        f"`{missing}` is missing: add it, because lane evidence takes `scope` and `category` together")


#: What a destination upload's terminal and waiting states mean, repeated where the reply names them.
_STATUS_ENDINGS = (
    "`saved` means the file is kept: cite it, and leave the state's name and the hash out of your answer. "
    "`held` means the bytes are held until `hold_until`; the `save` step that `next` names keeps them. `waiting` means the server retries the save; read this status again. "
    "`unknown` means the save may have landed; check whether the file is already kept before resending."
)


def _status_step(name: str) -> dict:
    """The read that reports a page ticket's state; its name cannot redeem the ticket."""
    from . import capabilities

    call = {"tool": "inspect_memory", "arguments": {"operation": "uploads.status", "arguments": {"status": name}}}
    if not capabilities.has_doors():
        call = {"tool": "check_progress", "arguments": {"of": "upload", "id": name}}
    return {"step": "status", **call,
            "text": ("Read this upload's state when the person says that the file is sent, or when your own send did not "
                     "say what became of it; after a send that did, skip this read. " + _STATUS_ENDINGS)}


def _batch_status_step() -> dict:
    """The same read for a batch, whose tickets hold one status name each."""
    from . import capabilities

    return {"step": "status", "tool": "inspect_memory" if capabilities.has_doors() else "check_progress", "text": (
        f"Read one file's state with {file_routes.status_read()}, for the `status` of its ticket in `tickets`. "
        + _STATUS_ENDINGS)}


def _import_steps(token: str) -> list[dict]:
    """The steps after an import ticket: send the archive, then repeat `imports.file` with the token."""
    return [
        _send_step("the tar or zip"),
        file_routes.no_send_step(held_uploads.IMPORT_LANE, home=None),
        {"step": "import", "tool": "manage_memory",
         "arguments": {"operation": "imports.file", "arguments": {"upload": token}},
         "text": "Repeat this call until `filing` is `done`; a call that is cut short resumes where it stopped."},
    ]


def _destination_steps(way_on: dict) -> list[dict]:
    """The steps after an evidence ticket that names its destination: the send saves the file, so nothing follows it.

    `way_on` is the step for a client that cannot send: the ticket's page, or what else keeps the file.
    """
    step = _send_step("the file", described=True)
    return [{**step, "text": step["text"] + " The server saves the file as Evidence on arrival and returns its "
                                            "stored_path, hash and `cite` wikilink."}, way_on]


def _file_steps(lane: str, home: str | None) -> list[dict]:
    """The steps after a source or evidence ticket: send the file once, then save the held handle."""
    from . import operation_entries

    # The public tool that carries the command which commits this lane's hold; it raises when none does.
    tool, _ = operation_entries.spell_call(held_uploads.LANE_COMMANDS[lane], {}, "public")
    return [
        _send_step("the file", described=True),
        file_routes.no_send_step(lane, home=home, described=True),
        {"step": "save", "tool": tool,
         "text": "Pass the `file` that the send returns in `files`. Check each saved row's `hash` against "
                 "expected_sha256 before you tell the person it is saved."},
    ]


#: The gateway's own refusal that ends a kept Cloud upload, with its two codes: an ended login on a 401, and on a
#: 404 or 410 a session that the cell marked gone (add-cloud-upload-sessions D9). The gateway never relays a cell's.
SESSION_REFUSAL_HEADER = "Exomem-Upload-Refusal"
SESSION_AUTHORITY_ENDED = "UPLOAD_SESSION_AUTHORITY_ENDED"
#: Each status with the one code of that refusal that ends a kept Cloud upload there. The sender and the three-step
#: open line both test it through `_ended_test`.
_TERMINAL_REFUSALS = {401: SESSION_AUTHORITY_ENDED, 404: upload_sessions.SESSION_GONE, 410: upload_sessions.SESSION_GONE}
#: The statuses after which a rerun can get another answer: those that HTTP defines as "try later" (RFC 9110,
#: RFC 6585), and the 409 of a session that is busy or committing. Any other refusal repeats on every rerun.
_RETRY_STATUSES = "408|409|423|425|429|5??"

def _ended_test(read: str, status: str) -> str:
    """Shell that succeeds only when the gateway's own refusal ends a kept Cloud upload (design D9).

    `read` formats a command that prints one response header, given its lowercase name. The status and its code
    go together, and a conflicting pair of spellings ends nothing: a bare 401, 404 or 410 may be the gateway's for
    the moment.
    """
    legacy, renamed = (name.lower() for name in wire_headers.spellings(SESSION_REFUSAL_HEADER))
    pairs = "|".join(f"{code}/{name}" for code, name in _TERMINAL_REFUSALS.items())
    return (f"a=$({read.format(legacy)}); b=$({read.format(renamed)}); "
            '[ -z "$a" ] || [ -z "$b" ] || [ "$a" = "$b" ] || a=-; '
            f'case "{status}/${{a:-$b}}" in {pairs}) true;; *) false;; esac')


def over_ticket(maximum: int, who: principal.RequestPrincipal, *, bound: bool = False) -> str:
    """Why a send was larger than its ticket, and how to send that file instead.

    `bound` marks a save-bound ticket, whose upload block sends a larger file in parts on a personal server.
    """
    if cloud_cell.is_cloud_issuer_family(who.issuer_family):
        if bound:
            return (f"this file cannot be kept on Evermatter Cloud yet, which keeps files of at most "
                    f"{maximum:,} bytes")
        return f"the upload exceeds this ticket's {maximum:,} bytes"
    if bound:
        return (f"one request takes a file of at most {maximum:,} bytes; "
                "the upload block sends a larger file in parts")
    return (f"the upload exceeds this ticket's {maximum:,} bytes. Ask upload_files again with the file's size_bytes "
            "and filename, and a larger file is sent in parts")


def _may_open(root: Path, who: principal.RequestPrincipal) -> bool:
    """Whether a login may open an upload by what it is, apart from whether it is still signed in."""
    # Audience alone identifies the owner across clients; it cannot identify a session.
    return (who.resolved and who.surface == "mcp" and bool(who.issuer_family) and who.client_binding is not None
            and who.origin_session is not None and raw_protection._authority(root, who)[0])


async def _active(root: Path, who: principal.RequestPrincipal) -> bool:
    return _may_open(root, who) and await auth_sessions.origin_session_active(who)


def _require_sender(root: Path, who: principal.RequestPrincipal, state: auth_sessions.OriginLogin) -> None:
    if not _may_open(root, who):
        raise _unavailable()
    _require_source_login(state)


async def require_sender(root: Path, who: principal.RequestPrincipal, record: Mapping[str, Any]) -> None:
    """Refuse a send whose upload belongs to a login that has ended, and say so while nobody can read which it is.

    One rule for a ticket and a link: an upload whose `record` names its login outlives the access token of the call
    that opened it. One that names none, as an earlier release wrote it, ends with that token.
    """
    _require_sender(root, who, await auth_sessions.origin_login_state(
        who, outlive_access_token=held_uploads.names_login(record)))


def _require_source_login(state: auth_sessions.OriginLogin) -> None:
    if state is auth_sessions.OriginLogin.UNREADABLE:
        raise SourceOriginBusy
    if state is not auth_sessions.OriginLogin.VALID:
        raise _unavailable()


def _require_source_governance(root: Path, who: principal.RequestPrincipal) -> None:
    try:
        if who.surface == "mcp" and raw_protection.has_unrestricted_access(root, who, report_unreadable=True):
            return
    except raw_protection.AuthorityUnreadable:
        raise SourceOriginBusy from None
    raise _unavailable()


async def _check_source_authority(root: Path, who: principal.RequestPrincipal) -> None:
    _require_source_governance(root, who)
    if cloud_cell.is_cloud_issuer_family(who.issuer_family):
        # A cell stores no login to revalidate; the gateway's proof of this request carries it.
        if not cloud_origin.matches(who):
            raise _unavailable()
        return
    _require_source_login(await auth_sessions.origin_login_state(who, require_owner=True))


def prepare_upload(
    vault_root: Path, *, lane: str, expected_sha256: str | None,
    base_url: str | None = None, max_bytes: int | None = None, import_identity: str | None = None,
    size_bytes: int | None = None, filename: str | None = None, held_only: bool = False,
    destination: Mapping[str, str | None] | None = None, description: str | None = None,
    others: tuple[int, ...] = (), others_charged: int = 0, batch_in_parts: bool = False,
    save: Mapping[str, Any] | None = None, path: str | None = None,
) -> dict:
    """Issue one upload handoff; the caller's current session owns its result.

    A ticket without a `destination` stores no `description`; the reply says where it goes. ``others`` holds the
    sizes of the other files of one batch, so that the disk floor and the hold quota admit the batch whole;
    ``others_charged`` is the part of them that the media allowance charges.

    A `destination` (`scope`, `category` and an optional `description`) makes an evidence ticket save on
    arrival: the send stores the file there and returns its receipt, so no second call redeems a hold. Such
    a ticket may omit `expected_sha256`, because a person who picks the file on a page has no digest to give.

    A `save` (`{"command", "arguments"}`, the validated arguments of one save call) binds the ticket to that
    save: the arrival runs the same command the caller ran, under the ticket's principal. A bound ticket
    declares no size: the packaged upload block sends the file at `path`, by one request or, on a personal
    server, in parts through `/upload/sessions`, which accepts the same ticket. A Cloud cell takes one request.
    Without a `path` only the person can reach the file, so the reply holds the link and no ticket.

    An upload of one request that is saved on arrival has a link for the person, whose page token spends the same
    upload. A Cloud cell gives one only when its gateway sent a pass with this request.
    """
    async def prepare():
        from . import source_imports
        from .source_capture import validate_sha256

        saved_to, destination_warnings = _destination(lane, destination)
        bound_save = None
        if save is not None:
            if saved_to is not None:
                raise ValueError("INVALID_UPLOAD_HANDOFF: a handoff carries destination or save, not both")
            command = save.get("command") if isinstance(save, Mapping) else None
            arguments = save.get("arguments") if isinstance(save, Mapping) else None
            if not isinstance(command, str) or not command or not isinstance(arguments, Mapping):
                raise ValueError("INVALID_UPLOAD_HANDOFF: a bound save needs a `command` and its `arguments`")
            bound_save = {"command": command, "arguments": dict(arguments)}
        if description is not None and saved_to is None:
            destination_warnings = [*destination_warnings, description_note(lane)]
        bound = saved_to is not None or bound_save is not None
        expected = None if expected_sha256 is None and bound else validate_sha256(expected_sha256)
        import_key = None
        if import_identity is not None:
            if lane != "source":
                raise ValueError("INVALID_IMPORT_IDENTITY: use a held Source upload")
            import_key = source_imports.issuer_key(import_identity)
        if lane not in HANDOFF_LANES:
            raise ValueError(f"INVALID_MODE: upload lane must be one of {HANDOFF_LANES}")
        who = replace(principal.effective_principal(), administrative_ingress=False)
        cloud = cloud_cell.is_cloud_issuer_family(who.issuer_family)
        if cloud and lane == held_uploads.IMPORT_LANE:
            # A Cloud cell takes an import as an encrypted archive from the person's own computer; this unpacker is not on that path.
            raise ValueError(
                "UPLOAD_LANE_UNAVAILABLE: lane import is for a personal server. "
                "On a computer, the person brings a folder to Evermatter Cloud through the skill's import steps, or "
                f"through their {file_routes.ON_HOME} the folder: {file_routes.home_url()}")
        if who.client_binding is None or who.origin_session is None:
            if cloud:
                raise ValueError("UPLOAD_HANDOFF_UNAVAILABLE: this Evermatter Cloud request has no verified gateway origin")
            raise _no_web_session(bound_save["command"] if bound_save else None)
        limit = ticket_limit(max_bytes)
        if limit <= 0:
            raise _unavailable()
        if size_bytes is not None and (type(size_bytes) is not int or size_bytes < 0):
            raise ValueError("INVALID_UPLOAD_HANDOFF: size_bytes must be a nonnegative file size")
        # The literal name must fit one shell command when the handoff names it. A bound call names it
        # without size_bytes: the upload block measures the file itself.
        if filename is not None and ((size_bytes is None and bound_save is None)
                                     or not filename
                                     or filename != held_uploads.upload_filename(filename)
                                     or filename.splitlines() != [filename] or "\0" in filename):
            raise ValueError("INVALID_UPLOAD_HANDOFF: give a single-line filename without folders or "
                             "surrounding spaces, or omit both fields")
        if bound_save is not None and (size_bytes is not None or (path and filename is None)):
            raise ValueError("INVALID_UPLOAD_HANDOFF: a save's upload from a `path` needs the `filename`, "
                             "and takes no size_bytes")
        if lane == held_uploads.IMPORT_LANE and size_bytes is not None:
            from .import_upload import too_large_to_import

            if (refusal := too_large_to_import(size_bytes)) is not None:
                raise ValueError(refusal)
        # A file larger than one request goes in parts through a session, on every lane of a personal
        # server, and on a Cloud cell whose session switch is on. A caller's `max_bytes` stays a ceiling.
        resumable = (
            size_bytes is not None and size_bytes > limit and max_bytes is None
            and (not cloud or cloud_origin.upload_sessions_enabled())
        )
        # A held session ends as a held handle that the lane's save redeems, as a one-shot send does. Only a
        # Source without a hold or an import identity commits itself, with the fields its session names.
        resumable_hold = resumable and (held_only or lane != "source" or import_key is not None
                                        or bound_save is not None)
        if resumable:
            try:
                await _check_source_authority(vault_root, who)
            except SourceOriginBusy:
                raise
            except ValueError:
                raise ValueError(
                    f"UPLOAD_HANDOFF_UNAVAILABLE: this login cannot open an upload in parts, which a file above "
                    f"{limit:,} bytes needs. The owner's own login can, or send a file of at most {limit:,} bytes"
                ) from None
        elif not await _active(vault_root, who):
            raise _unavailable()
        if size_bytes is not None and size_bytes > limit:
            if cloud and not resumable:
                raise ValueError(f"TOO_LARGE: Evermatter Cloud takes a file of at most {limit:,} bytes in one upload, "
                                 f"and this file is {size_bytes:,} bytes. It cannot be kept on Cloud yet.")
            if not resumable:
                raise ValueError(f"TOO_LARGE: this handoff holds at most {limit:,} bytes")
            if size_bytes > upload_sessions.max_bytes_from_env():
                raise ValueError(upload_sessions.too_large(size_bytes))
            if expected is None and bound_save is None:
                raise ValueError(
                    f"INVALID_UPLOAD_HANDOFF: the send page takes a file of at most {limit:,} bytes. A larger file is "
                    "sent in parts, and parts need the file's SHA-256: ask again with expected_sha256 for a file of "
                    "this size")
            limit = size_bytes
        # The name decides whether a one-shot upload charges the allowance; a resumable session names its file
        # at creation, where the allowance is checked again before any byte.
        if size_bytes is not None and filename is None and not resumable:
            raise ValueError("INVALID_UPLOAD_HANDOFF: give the filename with size_bytes")
        route = page_pass = None
        if cloud:
            # The gateway's capsule names its own fixed endpoint and bounds the ticket's life.
            request_origin = cloud_origin.current()
            route = request_origin.route if request_origin is not None else None
            page_pass = request_origin.page_pass if request_origin is not None else None
        home = file_routes.home_url() if cloud else None
        linked = bound and not resumable and (not cloud or cloud_origin.gives_link())
        if bound_save is not None and not path and not linked:
            # Nothing could ever send this file, so no upload opens and the person's own page is the way, also on a cell
            # whose gateway has no upload route at all.
            return {
                "outcome": outcome_sentence("The file is not kept. The person can add it on their Home page."),
                "next": [file_routes.no_send_step(lane, home=home)],
                "diagnostics": {"lane": lane, "committed": False, "handoff_status": "no_upload"},
            }
        if cloud:
            if route is None:
                raise _unavailable()
            endpoint = upload_endpoint(route.upload_url)
        else:
            base = personal_base(base_url)
            if not base:
                raise _no_web_session(bound_save["command"] if bound_save else None)
            endpoint = upload_endpoint(base + "/upload")
        # The file arrives with no token, so the ticket carries the login that only this request proves.
        owner = held_uploads.caller_fields(who)
        if not owner:
            raise _unavailable()
        bindings = held_uploads.owners(owner)
        if size_bytes is not None:
            from . import media_allowance, media_store

            refusal = await asyncio.to_thread(
                media_store.upload_refusal, vault_root, size_bytes, filename, lane, before_body=True,
                together=others_charged)
            if isinstance(refusal, media_store.UploadBusy):
                from .cli_ops import OpError

                raise OpError(media_store.STORE_BUSY_CODE, "The media allowance is still being counted.",
                              f"Ask for the upload again in {refusal.retry_after} seconds.",
                              details={"retry_after_ms": refusal.retry_after * 1000})
            if refusal is not None:
                raise ValueError(f"{media_allowance.MEDIA_ALLOWANCE_EXCEEDED}: {refusal}")
        if resumable and cloud:
            # The ticket is spent when the session opens; the cell names its room now, before that.
            check_target = {
                "lane": lane, "filename": filename or "",
                **({"hold": True} if resumable_hold else {}),
                **({"destination": saved_to} if saved_to is not None else {}),
            }
            # An older send of this file that the open will supersede counts as free room, or its retry never gets a ticket.
            replaces = upload_sessions.supersedes(bindings, expected, check_target, forecast=True)
            try:
                await asyncio.to_thread(
                    upload_sessions.require_commit_room, vault_root, size_bytes, check_target, replaces=replaces)
            except upload_sessions.SessionError as error:
                raise ValueError(f"{error.code}: {error.reason}") from None
        # A ticket the send would be refused for gets no ticket: the disk floor, then the hold quota.
        await asyncio.to_thread(
            _admit_issue, vault_root, bindings, size_bytes, limit, others,
            held=resumable_hold or not resumable, session=resumable_hold, saves_on_arrival=saved_to is not None,
            part_sent=resumable or batch_in_parts)
        # Lowercase hex survives the terminal scrubber without reducing the ticket's 256-bit entropy.
        secret = secrets.token_hex(_TICKET_BYTES)
        key = hashlib.sha256(secret.encode("ascii")).hexdigest()
        name = status_name(key) if bound else None
        if route is not None:
            token = cloud_origin.handoff_token(route, secret, resumable=resumable)
        else:
            token = (RESUMABLE_PREFIX if resumable else TOKEN_PREFIX) + secret
        page_secret = secrets.token_hex(_TICKET_BYTES) if linked else None
        page_url = (None if page_secret is None else
                    page_endpoint(endpoint) + "#" + upload_page.page_token(page_secret, page_pass))
        # Name the next step before writing a ticket.
        if bound_save is not None:
            # A bound reply carries its own outcome and its `send` values.
            steps = []
        elif resumable:
            # A file above one request is kept by a background commit as its last part arrives. Only a hold that a
            # later call names keeps it waiting: imports.file, or a save that takes fields this ticket does not carry.
            arrival = ""
            if saved_to is not None:
                arrival = (" The server saves the file as its last part arrives: read the `status` step until it says "
                           "`saved`, with the stored file's hash; a `waiting` status's `reason` says why the save waits. "
                           + _STATUS_ENDINGS)
            elif resumable_hold and lane != held_uploads.IMPORT_LANE:
                arrival = (" The save step after it copies and checks the whole file, so it can take a while: wait "
                           "for its receipt." + (" Ask upload_files with `scope` and `category` instead, and the "
                                                 "file is saved as its last part arrives." if lane == "evidence" else ""))
            elif lane != held_uploads.IMPORT_LANE:
                arrival = " The server keeps the Source as its last part arrives."
            send = _send_step("the file")
            steps = [{**send, "text": send["text"] + arrival},
                     file_routes.no_send_step(lane, home=home, too_large=True)]
            if lane == held_uploads.IMPORT_LANE:
                steps.append(_import_steps(token)[-1])
            elif resumable_hold and saved_to is None:
                steps.append({**_file_steps(lane, home)[-1],
                              "text": "Pass the `file` that the send returns in `files`. The save copies and checks the "
                                      "whole file and can take a while: wait for its receipt. Check each saved row's "
                                      "`hash` against expected_sha256 before you tell the person it is saved."})
        elif saved_to is not None:
            steps = _destination_steps(
                file_routes.page_step(lane, home=home) if page_url is not None
                else file_routes.no_send_step(lane, home=home, described=True))
        elif lane == held_uploads.IMPORT_LANE:
            steps = _import_steps(token)
        else:
            steps = _file_steps(lane, None if page_pass is not None else home)
        store = private_state.store(vault_root, _SOURCE_TICKET_STORE if resumable else STORE_DIRNAME)
        with FileLock(store / ".lock"):
            now = _now()
            count, links = 0, []
            for stored in store.glob("*.json"):
                try:
                    record = json.loads(stored.read_text(encoding="utf-8"))
                    if float(record["expires"]) <= now:
                        private_state.remove(stored)
                    elif held_uploads.owned_by(record, bindings):
                        # Once its ticket has ended, an upload is only an open link, which blocks no other upload.
                        if _ticket_end(record) > now:
                            count += 1
                        else:
                            links.append((float(record["expires"]), stored, record))
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    private_state.remove(stored)
            if count >= held_uploads.HOLD_MAX_COUNT:
                raise ValueError("UPLOAD_HANDOFF_QUOTA: redeem or let previous handoffs expire")
            ttl = upload_tokens.DEFAULT_TTL
            if route is not None:
                ttl = min(ttl, math.floor(route.expires - now))
                if ttl < 1:
                    raise _unavailable()
            ticket_expires = now + ttl
            # The record stands until the later end, and the ticket's own end is a field in it.
            expires = ticket_expires if page_secret is None else max(ticket_expires, now + upload_page.SEND_SECONDS)
            issuer = {"principal": asdict(who), **owner,
                      "deployment": artifact_recovery.deployment(vault_root)}
            if page_secret is not None:
                links.sort(key=lambda link: link[0])
                while len(links) >= upload_page.OPEN_LINKS_MAX:
                    _, stored, record = links.pop(0)
                    _end_link(vault_root, stored, record)
                # The link and its status stand before the upload does, so a failed write opens nothing.
                private_state.write_record(
                    private_state.store(vault_root, STATUS_STORE_DIRNAME),
                    _PAGE_RECORD + upload_page.digest(page_secret),
                    {**issuer, "ticket": key, "status": name, "max_bytes": limit,
                     "expires": expires + upload_page.READ_AFTER_SECONDS}, temp_suffix=".part")
            # A bound ticket records a status wherever it was issued.
            if name is not None:
                _write_status(vault_root, name, {
                    **owner, "expires": expires + (
                        held_uploads.HOLD_TTL_SECONDS if page_secret is None else upload_page.READ_AFTER_SECONDS),
                    "ticket_expires": expires, "state": "not_received", "save_bound": bound_save is not None,
                    "titled": bound_save is not None and bool(bound_save["arguments"].get("title")),
                }, required=page_secret is not None)
            private_state.write_record(store, key, {
                **issuer, "expires": expires, "lane": lane,
                **({"ticket_expires": ticket_expires, "page": upload_page.digest(page_secret)}
                   if page_secret is not None else {}),
                "expected_sha256": expected, "max_bytes": limit,
                **({"import_key": import_key} if import_key is not None else {}),
                **({"size_bytes": size_bytes} if resumable else {}),
                **({"hold": True} if resumable_hold else {}),
                **({"filename": filename} if bound else {}),
                **({"part_sent": True} if resumable or batch_in_parts else {}),
                **({"declared_file": {"size_bytes": size_bytes, "filename": filename}}
                   if size_bytes is not None and not resumable else {}),
                **({"destination": saved_to} if saved_to is not None else {}),
                **({"save": bound_save} if bound_save is not None else {}),
                **({"status": name} if name is not None else {}),
            }, temp_suffix=".part")
        if bound_save is not None:
            reply = _bound_reply(lane, endpoint, filename, name, limit, ttl, credential=token if path else None,
                                 home=home, page=page_url)
            if destination_warnings:
                reply["warnings"] = destination_warnings
            return reply
        return {
            # `token` and `upload_url` stay for `evermatter attach --handoff-file`, which reads this reply as its descriptor.
            "token": token, "upload_url": endpoint, "send": _send(endpoint, token),
            **({"page": page_url} if page_url is not None else {}),
            "ttl_seconds": ttl, "hold": resumable_hold or not resumable, "lane": lane,
            "expected_sha256": expected, "max_bytes": limit,
            **({"filename": filename} if filename is not None and not resumable else {}),
            "handoff_status": "handoff_prepared", "committed": False,
            "outcome": _outcome(lane, saved_to, resumable, resumable_hold),
            "if_transfer_fails": TRANSFER_FAILURE,
            # An import archive is filed by imports.file, never by the file-handle saves, so it has no attachment route.
            "next": steps if lane == held_uploads.IMPORT_LANE else [
                _attachment_step(saved_to), *steps, *([_status_step(name)] if name is not None else [])],
            **({"status": name} if name is not None else {}),
            **({"saves_to": saved_to} if saved_to is not None else {}),
            **({"warnings": destination_warnings} if destination_warnings else {}),
            **({"size_bytes": size_bytes,
                "resumable": upload_sessions.handoff(endpoint.removesuffix("/upload"), lane=lane, ticket=True)}
               if resumable else {}),
        }

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(prepare())
    # Synchronous command leaves can run on the ASGI loop; retain their verified request context.
    context = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(context.run, lambda: asyncio.run(prepare())).result()


#: What a batch item may name; the same fields as one ticket call, without the lane, hold, scope and category it shares.
_BATCH_ITEM_FIELDS = ("filename", "size_bytes", "expected_sha256", "description")
#: The parts of a ticket reply that a batch says once for all its files.
_SHARED_REPLY_PARTS = ("next", "outcome", "if_transfer_fails")


def prepare_batch(
    vault_root: Path, items: Sequence[Mapping[str, object]], *, lane: str, scope: str | None = None,
    category: str | None = None, held_only: bool = False, base_url: str | None = None, max_bytes: int | None = None,
    description: str | None = None,
) -> dict:
    """Issue one ticket per file of a batch, or none: the floor and the quota admit the files together.

    Each item names its file (`filename` and `size_bytes`, which every ticket of a batch declares) and may
    give `expected_sha256` and `description`. The lane, hold, scope and category are shared, and a
    `description` beside the items goes to each item that has none of its own. A ticket that fails
    after earlier ones were issued takes them back, so the reply either lists every ticket or says why none exists.
    """
    from .cli_ops import OpError

    if lane not in HANDOFF_LANES or lane == held_uploads.IMPORT_LANE:
        raise ValueError("INVALID_MODE: `uploads` takes lane source or evidence")
    if not isinstance(items, (list, tuple)) or not 1 <= len(items) <= held_uploads.UPLOAD_BATCH_MAX:
        raise ValueError(f"INVALID_MODE: `uploads` takes 1 to {held_uploads.UPLOAD_BATCH_MAX} files")
    destination = {"scope": scope, "category": category} if scope is not None and category is not None else None
    limit = ticket_limit(max_bytes)
    who = replace(principal.effective_principal(), administrative_ingress=False)
    cloud = cloud_cell.is_cloud_issuer_family(who.issuer_family)
    cap = upload_sessions.max_bytes_from_env()
    for index, item in enumerate(items):
        name = f"uploads[{index}]"
        if not isinstance(item, Mapping) or set(item) - set(_BATCH_ITEM_FIELDS):
            raise ValueError(f"INVALID_MODE: {name} takes only {', '.join(_BATCH_ITEM_FIELDS)}")
        if not isinstance(item.get("filename"), str) or type(item.get("size_bytes")) is not int:
            raise ValueError(f"INVALID_MODE: {name} needs `filename` and `size_bytes`; give both for every file")
        size = item["size_bytes"]
        # Cloud has no parts route; elsewhere the server's per-file cap wins over a caller's request cap.
        if size > limit and cloud:
            raise ValueError(
                f"TOO_LARGE: {name} is {size:,} bytes and Evermatter Cloud takes a file of at most {limit:,} "
                f"bytes in one upload. Send a file of at most {limit:,} bytes; no ticket was issued")
        if size > cap:
            refusal = upload_sessions.too_large(size, name)
            raise ValueError(f"{refusal}; no ticket was issued")
        if size > limit and max_bytes is not None:
            raise ValueError(
                f"TOO_LARGE: {name} is {size:,} bytes and this handoff holds at most {limit:,} bytes with "
                "max_bytes set. Send it with its own upload_files call without max_bytes, which sends it in parts; "
                "no ticket was issued")
    described = ""
    if description is not None and description.strip():
        own = [item.get("description") for item in items]
        bare = [text is None or isinstance(text, str) and not text.strip() for text in own]
        items = [{**item, "description": description} if none else item for item, none in zip(items, bare, strict=True)]
        described = _shared_description(sum(bare), len(items), stored=destination is not None)
    sizes = [item["size_bytes"] for item in items]
    from . import media_store

    charged = media_store.allowance_charges(vault_root, lane, [(item["filename"], item["size_bytes"]) for item in items])
    batch_in_parts = any(item["size_bytes"] > limit and not cloud and max_bytes is None for item in items)
    issued: list[dict] = []
    try:
        for index, item in enumerate(items):
            issued.append(prepare_upload(
                vault_root, lane=lane, expected_sha256=item.get("expected_sha256"), base_url=base_url,
                max_bytes=max_bytes, size_bytes=item["size_bytes"], filename=item["filename"], held_only=held_only,
                destination=None if destination is None else {**destination, "description": item.get("description")},
                description=None if destination is not None else item.get("description"),
                others=tuple(sizes[:index] + sizes[index + 1:]),
                others_charged=sum(charged) - charged[index], batch_in_parts=batch_in_parts))
    except BaseException as error:
        for reply in issued:
            revoke_ticket(vault_root, reply["token"])
        if isinstance(error, ValueError):
            code, _, reason = str(error).partition(": ")
            raise ValueError(f"{code}: no ticket was issued for these {len(items)} files; uploads[{len(issued)}] "
                             f"({items[len(issued)]['filename']}) was refused: {reason}") from error
        if isinstance(error, OpError):
            error.remediation = f"No ticket was issued for these {len(items)} files. {error.remediation or ''}".strip()
        raise
    reply = _batch_reply(issued, lane, home=file_routes.home_url() if cloud else None)
    reply["outcome"] += described
    return reply


def _shared_description(used: int, count: int, *, stored: bool) -> str:
    """What a batch's outcome says about the one `description` that stood beside its files."""
    if not used:
        return " The description beside the files was not used, because each file has its own."
    whose = (f"all {count} files" if used == count > 1 else "the file" if count == 1 else
             f"the {used} files without one of their own" if used > 1 else "the one file without its own")
    return f" The description counts for {whose}" + ("." if stored else ", but the upload does not store it.")


def _batch_reply(issued: list[dict], lane: str, *, home: str | None) -> dict:
    """One reply for a batch: each ticket as its own handoff descriptor, then the step that sends them all."""
    first = issued[0]
    # Each reply's steps are the closed set this module builds (send, page or no_send, save, status), each at most once,
    # so they are indexed by their own step token.
    by_step = [{step["step"]: step for step in reply["next"]} for reply in issued]
    # One step for a client that cannot send: the pages of the tickets that have one, or what else keeps a file.
    paged = any("page" in reply for reply in issued)  # nosemgrep: ep-lexical-intent -- a reply dict key test, not text.
    in_parts = any("resumable" in reply for reply in issued)  # nosemgrep: ep-lexical-intent -- a reply dict key test, not text.
    way_on = (file_routes.batch_page_step(described=not in_parts, home=home) if paged
              else next(step["no_send"] for step, reply in zip(by_step, issued, strict=True)
                        if ("resumable" in reply) is in_parts))  # nosemgrep: ep-lexical-intent -- a reply dict key test, not text.
    tickets = []
    for reply in issued:
        shared = ("outcome", "if_transfer_fails") if in_parts else _SHARED_REPLY_PARTS
        tickets.append({key: value for key, value in reply.items() if key not in shared})
    count = len(issued)
    steps = [
        first["next"][0],
        {"step": "send",
         "text": (f"Send the {count} files once each with the skill's upload block, in the order of `uploads`. Give it "
                  f"the `send.url` and `send.ticket` of that file's ticket in `tickets`, the file's path, and the "
                  f"lane and file name that you asked for in this call. A file above one request goes in parts, "
                  f"which the block does by itself. Each upload works on its own: a send that keeps nothing leaves its upload usable for "
                  f"up to {MAX_SENDS} sends; a send that fails after its file arrives uses up only that upload. "
                  + ("With no shell or no such skill, take the next step instead." if in_parts else _DESCRIBED))},
        way_on,
        *([by_step[0]["save"]] if not in_parts and "save" in by_step[0] else []),
        *([_batch_status_step()] if any("status" in steps for steps in by_step) else []),
    ]
    saved = "saves_to" in first
    return {
        "outcome": (f"These {count} files are not kept yet; "
                    + ("each is saved as proof as soon as it arrives." if saved
                       else "each is kept once it is sent and saved.")),
        "handoff_status": "handoff_prepared", "committed": False, "lane": lane, "hold": first["hold"],
        "upload_url": first["upload_url"], "tickets": tickets, "next": steps,
        "if_transfer_fails": TRANSFER_FAILURE,
    }


def revoke_ticket(vault_root: Path, token: str) -> None:
    """Delete an unsent ticket and its status record; a failed batch takes back the tickets it issued."""
    resumable = parse_ticket(token, resumable=True) is not None
    nonce = ticket_nonce(token)
    if nonce is None:
        return
    key = hashlib.sha256(nonce.encode("ascii")).hexdigest()
    # An unrevoked ticket was never shown to the caller and expires on its own, so a failed removal is not an error.
    with contextlib.suppress(OSError):
        store = private_state.store(vault_root, _SOURCE_TICKET_STORE if resumable else STORE_DIRNAME)
        status_store = private_state.store(vault_root, STATUS_STORE_DIRNAME)
        with FileLock(store / ".lock"):
            with contextlib.suppress(OSError, ValueError, AttributeError):
                page = json.loads((store / f"{key}.json").read_text(encoding="utf-8")).get("page")
                private_state.remove(status_store / f"{_PAGE_RECORD}{page}.json")
            private_state.remove(store / f"{key}.json")
        private_state.remove(status_store / f"{status_name(key)}.json")


def ticket_limit(max_bytes: int | None = None) -> int:
    """The most bytes one request of a ticket may carry: listener and edge caps, the client budget, and the caller's own cap.

    A file above this limit goes in parts on a personal server, so this is the routing limit, not the largest file
    the server keeps. `upload_sessions` owns both request settings and the per-file cap.
    """
    from .client_artifacts import fetch_budget

    limit = min(upload_sessions.ticket_request_max_bytes(), fetch_budget().max_file_bytes)
    if max_bytes is not None:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("INVALID_UPLOAD_HANDOFF: max_bytes must be positive")
        limit = min(limit, max_bytes)
    return limit


def _admit_issue(
    vault_root: Path, bindings: tuple[str, ...], size_bytes: int | None, limit: int, others: tuple[int, ...] = (), *,
    held: bool, session: bool = False, saves_on_arrival: bool = False, part_sent: bool = False,
) -> None:
    """Refuse at issue a ticket whose send the disk floor or the hold quota would refuse.

    The floor applies with or without a declared size; the quota needs the size and only a send that ends as a
    held file meets it. The refusals are the ones the send would meet, so the agent hears them before any byte moves.
    ``limit`` is the ticket's own limit; a held resumable ``session`` holds under the session limit instead, as its
    commit does. ``part_sent`` says that this ticket or another ticket of its batch sends a file in parts, so the
    held bytes share the session cap. ``others`` are the other files of the same batch. The floor holds them together with this one, because every
    original stays on the volume. The quota does so only for files that stay held together: a ticket that saves on
    arrival releases its hold with a save that succeeds, so its send meets the quota alone.
    """
    from . import media_capacity

    media_capacity.require_room(vault_root, size_bytes, more=others if size_bytes is not None else ())
    if held and size_bytes is not None:
        held_together = () if saves_on_arrival else others
        refusal = held_uploads.quota_refusal(
            vault_root, bindings, size_bytes + sum(held_together),
            held_uploads.hold_limit(session=session, ticket_max_bytes=limit),
            count=1 + len(held_together), part_sent=part_sent)
        if refusal is not None:
            raise ValueError(f"{refusal.code}: {refusal.reason}")


def description_note(lane: str) -> str:
    """The reply line for a `description` that a ticket does not store: the save and the field that take it.

    A save with a `description` field takes it there. Otherwise the line says so and names the field that keeps free
    text about why the file is kept, spelled the way the caller's tool spells it.
    """
    from . import operation_entries

    if lane not in held_uploads.LANE_COMMANDS or lane == held_uploads.IMPORT_LANE:
        return "`description` is not stored: an import upload takes none."
    command = held_uploads.LANE_COMMANDS[lane]
    tool, arguments = operation_entries.spell_call(command, {"description": "x"}, "public")
    if "description" in arguments:
        return f"`description` is not stored with this upload: give it to {tool} as `description` when you save the file."
    _, spelled = operation_entries.spell_call(command, {"why_captured": "x"}, "public")
    free_text = next((name for name in spelled if name != "options"), None)
    return (f"`description` is not stored with this upload, and {tool} has no `description` field."
            + (f" Put what you would say about the file in its `{free_text}`, which keeps why the file is worth keeping."
               if free_text else ""))


def _destination(
    lane: str, destination: Mapping[str, str | None] | None,
) -> tuple[dict[str, str | None] | None, list[str]]:
    """The checked Evidence destination a ticket saves to on arrival, and any redaction warning for its caption."""
    if destination is None:
        return None, []
    from . import preserve

    if lane != "evidence":
        raise ValueError("INVALID_UPLOAD_HANDOFF: scope and category save an evidence upload on arrival; use lane evidence")
    for field in ("scope", "category"):
        reason = preserve.destination_segment_refusal(destination.get(field), field=field)
        if reason is not None:
            raise ValueError(f"INVALID_PRESERVE: {reason}")
    _content, caption, _text, warnings = preserve.redact_capture_text(description=destination.get("description"))
    return {"scope": destination["scope"], "category": destination["category"], "description": caption}, warnings


def page_endpoint(upload_url: str) -> str:
    """The page a person opens to send one file with a ticket, beside the upload route it posts to."""
    return upload_url.rstrip("/") + "/send"


async def claim_upload(
    vault_root: Path, token: str, *, resumable: bool = False, session: bool = False,
    size_bytes: int | None = None, sha256: str | None = None,
    admit: Callable[[principal.RequestPrincipal, dict], Awaitable[None]] | None = None,
    admit_ticket: Callable[[dict], Awaitable[None]] | None = None,
) -> dict:
    """Consume the ticket before byte receipt, after delegated admission if supplied.

    `session` claims a save-bound one-request ticket for an upload in parts: only the owner's own login
    may open one, and `admit` checks the session's size, quota, allowance and room before the spend, so
    each of those refusals, the owner's included, leaves the ticket usable.

    `admit_ticket` is a plain ticket's admission, called with the whole ticket record under the ticket's
    principal after its checks and before the ticket is spent, so that what it raises leaves the ticket
    usable. It raises no `ValueError`, which the routes answer as an unusable ticket. The claimed ticket
    carries that record as `issued`, which `restore_ticket` puts back when the send keeps nothing.

    The page token of a link claims the same record, for one request only, and so spends the same upload. The
    claimed upload carries the record's `key`, since a page token does not give the ticket's nonce.
    """
    page_secret = None if resumable or session else upload_page.parse_token(token)
    secret = parse_ticket(token, resumable=resumable)
    if page_secret is not None:
        try:
            page = read_page(vault_root, page_secret)
        except (OSError, ValueError):
            page = None
        if page is None:
            raise _unavailable()
        key = page["ticket"]
    elif secret is not None:
        key = hashlib.sha256(secret.encode("ascii")).hexdigest()
    else:
        raise _unavailable()
    store_name = _SOURCE_TICKET_STORE if resumable else STORE_DIRNAME
    store = private_state.store(vault_root, store_name)
    path = store / f"{key}.json"
    with FileLock(store / ".lock"):
        try:
            from .source_capture import validate_sha256

            record = json.loads(path.read_text(encoding="utf-8"))
            who = upload_tokens._principal_from_values(dict(record["principal"]))
            # Only a ticket that saves on arrival may go without a digest: a person picks its file on a page,
            # or the send's own `sha256` field or `Upload-Metadata` carries it.
            if record["expected_sha256"] is not None or not bound_to_save(record):
                validate_sha256(record["expected_sha256"])
            bound_size = record["max_bytes"]
            if resumable:
                if (record["size_bytes"] != bound_size or size_bytes != bound_size
                        or (record["expected_sha256"] is not None and sha256 != record["expected_sha256"])
                        or not raw_protection.is_owner(who)):
                    raise _unavailable()
            elif "size_bytes" in record:
                raise _unavailable()
            if session and "save" not in record:
                # Only a save-bound ticket also opens an upload in parts. A Cloud cell routes one here only while it
                # serves sessions, as its create is the only route that claims a session.
                raise _unavailable()
            # The ticket of an upload with a link ends before its record, which stands until the link's own end.
            until = float(record["expires"] if page_secret is not None else _ticket_end(record))
            if (not math.isfinite(until) or until <= _now()
                    or (page_secret is not None and record.get("page") != upload_page.digest(page_secret))
                    or record["deployment"] != artifact_recovery.deployment(vault_root)
                    or record["binding"] != held_uploads.principal_binding(who)
                    or record["lane"] not in HANDOFF_LANES
                    or type(bound_size) is not int
                    or not 0 < bound_size <= upload_sessions.max_bytes_from_env()):
                raise _unavailable()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise _unavailable() from None
    if resumable or session:
        try:
            await _check_source_authority(vault_root, who)
        except SourceOriginBusy:
            raise
        except ValueError:
            # Another login's proof gets the refusal that `/upload` gives it, which says nothing of this upload: the
            # parts rule and the size below are the owner's to hear, and false for another login.
            if not session or (cloud_cell.is_cloud_issuer_family(who.issuer_family) and not cloud_origin.matches(who)):
                raise
            limit = record["max_bytes"]
            raise upload_sessions.SessionError(
                "UPLOAD_PARTS_OWNER_ONLY",
                f"a file above {limit:,} bytes goes in parts, which only the owner's own login can send. "
                f"Nothing was kept, and this upload still works for a file of at most {limit:,} bytes", 403) from None
        if admit is not None:
            await admit(who, record)
    else:
        await require_sender(vault_root, who, record)
    if not resumable and not session and admit_ticket is not None:
        # The ticket's refusals are the ticket holder's own: a refusal for room says no more than that holder may hear.
        with principal.request_scope(who):
            await admit_ticket(record)
    with FileLock(store / ".lock"):
        try:
            if json.loads(path.read_text(encoding="utf-8")) != record or until <= _now():
                raise _unavailable()
            path.unlink()
        except (OSError, ValueError, KeyError, TypeError):
            raise _unavailable() from None
        try:
            # Refuse before accepting bytes if consumption cannot survive a crash;
            # otherwise replay can recreate a cancelled import's upload identity.
            private_state.sync_directory(store)
        except OSError:
            if resumable:
                raise SourceTicketSpent(TICKET_UNUSABLE_REASON) from None
            raise _unavailable() from None
    return {**record, "principal": who, "nonce": secret, "key": key, "issued": record, "ticket_store": store_name,
            "by_page": page_secret is not None,
            **({"source_handoff": {"principal": record["principal"], **held_uploads.owner_fields(record),
                                  "deployment": record["deployment"], "ticket_sha256": key,
                                  "status": status_name_of(key)}} if resumable or session or "save" in record else {})}


def restore_ticket(vault_root: Path, ticket: dict, *, refusal_code: str | None) -> bool:
    """Put a spent ticket's send back, up to `MAX_SENDS`, when its send kept nothing and the record still holds.

    A send that kept nothing leaves the ticket usable, so `issued` (the stored record) goes back with a send
    count that bounds how many refusals one ticket absorbs. A live record of the same key stops the restore.
    """
    issued = ticket.get("issued")
    key = ticket.get("key")
    # The ticket goes back to the store it was claimed from: a save-bound ticket opens either route.
    store_name = ticket.get("ticket_store")
    if not isinstance(issued, dict) or not isinstance(key, str) or store_name not in (
            STORE_DIRNAME, _SOURCE_TICKET_STORE):
        return False
    store = private_state.store(vault_root, store_name)
    try:
        with FileLock(store / ".lock"):
            sends = int(issued.get("sends", 0)) + 1
            if (sends >= MAX_SENDS or not math.isfinite(float(issued["expires"]))
                    or float(issued["expires"]) <= _now() or (store / f"{key}.json").exists()):
                return False
            private_state.write_record(store, key, {**issued, "sends": sends}, temp_suffix=".part")
            private_state.sync_directory(store)
            if bound_to_save(ticket):
                # Record the refusal while the ticket lock still bars the next claim.
                update_status(vault_root, status_name(key), state="not_received", last_refusal=refusal_code)
            return True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ticket_lives(ticket: Mapping[str, Any]) -> bool:
    """Whether a send that was put back is of use to who sent it: the link's upload outlives the ticket in the reply."""
    return ticket.get("by_page") is True or _ticket_end(ticket) > _now()


def person_reason(reason: str) -> str:
    """A refusal's reason as the person hears it: a bound send's new-save step is the agent's.

    The run text and `reason` carry that step, so the first line, which the agent repeats, ends at the cause.
    """
    return reason.removesuffix(f" {BOUND_SPENT_REMEDY}").rstrip(". ") + "."


def say_ticket(reason: str, *, usable: bool, bound: bool = False) -> str:
    """The refused send's plain next step: send again when nothing was kept, else ask for a new upload.

    `bound` marks a ticket a one-step save call minted: its new upload comes from calling the save
    again, so the remedy never points at `upload_files`.
    """
    remedy = RETRY_REMEDY if usable else BOUND_SPENT_REMEDY if bound else SPENT_REMEDY
    return reason.rstrip() + (" " if reason.rstrip().endswith(".") else ". ") + remedy


def source_principal(vault_root: Path, record: dict) -> principal.RequestPrincipal:
    """Reconstruct a personal Source session's authority from its private, issued record."""
    try:
        from .source_capture import validate_sha256

        authority = record["source_handoff"]
        who = upload_tokens._principal_from_values(dict(authority["principal"]))
        validate_sha256(authority["ticket_sha256"])
        if (authority["deployment"] != artifact_recovery.deployment(vault_root)
                or not authority["binding"] or authority["binding"] != record["binding"]
                or authority["binding"] != held_uploads.principal_binding(who)):
            raise _unavailable()
    except (KeyError, TypeError, ValueError, AttributeError):
        raise _unavailable() from None
    _require_source_governance(vault_root, who)
    if cloud_cell.is_cloud_issuer_family(who.issuer_family):
        # `origin_revalidates_in_background` reports a Cloud principal has nothing to recheck: a
        # cell stores no login. Inside a request the proof must bind it; outside one — a pending
        # commit, a timer retry, startup recovery — the stored binding and governance carry it.
        if cloud_origin.current() is not None and not cloud_origin.matches(who):
            raise _unavailable()
        return who
    _require_source_login(auth_sessions.origin_login_state_sync(who, require_owner=True))
    return who
