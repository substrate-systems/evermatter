"""Out-of-band upload/download routes for Evermatter."""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import io
import json
import logging
import mimetypes
import os
import secrets
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from email.utils import formatdate
from pathlib import Path
from typing import Any
from urllib.parse import quote

import anyio
from fastmcp import FastMCP
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from starlette.requests import ClientDisconnect, Request
from starlette.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
    StreamingResponse,
)

from . import (
    artifact_recovery,
    auth_sessions,
    cf_access,
    cloud_cell,
    disk_report,
    download_links,
    local_ingress,
    media_capacity,
    media_store,
    multipart_upload,
    originals,
    reserved_paths,
    upload_handoff,
    upload_page,
    upload_sessions,
    upload_stage,
    upload_tokens,
    wire_headers,
)
from .cloud_import_reply import ImportReplyRegistration
from .governance import egress, lifecycle
from .governance import principal as principal_module
from .vault import VaultPathError

#: Loopback uploads never cross the Cloudflare edge, whose ~100 MB cap sets the public
#: single-request limit (`upload_sessions.single_request_max_bytes`). A request is spooled to
#: temporary storage before the copy-time check, so this bound is refused early from
#: Content-Length; a whole export fits, a runaway client stops. The per-file cap bounds it.
DEFAULT_LOCAL_UPLOAD_MAX_BYTES = 1024 * 1024 * 1024
#: Multipart framing and form fields that ride with the file part. The early Content-Length checks
#: take it as the most a body carries beyond its file; only a client that pads its fields exceeds it.
_FORM_OVERHEAD_BYTES = 1024 * 1024
#: tus 1.0 (tus.io resumable-upload protocol): the extensions served. `upload_sessions`
#: holds the version, the secret header and the route, which an upload handoff advertises.
_TUS_EXTENSIONS = "creation,expiration,termination"
_TUS_PATCH_CONTENT_TYPE = "application/offset+octet-stream"
_SESSION_WRITE_BYTES = 1024 * 1024
#: The one `archive` mode: keep a zip as its members (`archive_members`).
ARCHIVE_MEMBERS = "members"
log = logging.getLogger(__name__)


_header_count = upload_sessions.header_count


@dataclass(frozen=True, slots=True)
class _AllowanceAnswer:
    """What the media allowance answers an upload before its bytes are kept: a refusal (413) or busy (503)."""

    status: int
    body: dict
    headers: dict[str, str]

    def response(self, *, unused_ticket: bool = False) -> JSONResponse:
        # A caller can use the retry advice in `reason` without repeating it to the person.
        reason = self.body["reason"].removesuffix(f" {upload_handoff.RETRY_REMEDY}").rstrip(".")
        retry = upload_handoff.say_ticket(reason, usable=True) if unused_ticket else self.body["reason"]
        return _upload_response({"outcome": upload_handoff.outcome_sentence(f"Not sent: {reason}."),
                                 **self.body, "reason": retry},
                                status=self.status, headers=self.headers)


class _AllowanceStop(Exception):  # deliberately no ValueError, which claim_upload callers answer as an unusable ticket
    """A ticket's before-body allowance answer, raised through `claim_upload` so the ticket stays usable."""

    def __init__(self, answer: _AllowanceAnswer) -> None:
        super().__init__(answer.body["code"])
        self.answer = answer


class _AllowanceSessionError(upload_sessions.SessionError):
    """A resumable session's allowance answer, with the headers that a busy answer carries."""

    def __init__(self, answer: _AllowanceAnswer) -> None:
        super().__init__(answer.body["code"], answer.body["reason"], answer.status, answer.headers)


async def _ticket_admission(
    vault_root: Path, request: Request, ticket: Mapping[str, Any], *, by_page: bool = False,
) -> None:
    """A ticket's admission, which `claim_upload` runs before it spends the ticket (D5).

    A send that this refuses keeps its ticket. It checks the ticket's size limit against Content-Length,
    the media allowance, the disk floor and the hold quota. A ticket that declares its file's size and name
    is checked on that declaration. Otherwise Content-Length less the framing allowance is the least the file
    can hold. A send with no Content-Length, as a Cloud gateway or a streaming proxy relays it, is admitted:
    `bounded_receive` cuts it at the cap while it streams, and that refusal puts the ticket back.
    `by_page` marks a send by a link, whose person picks the file: the agent's declaration says nothing of it.
    """
    lane, declared_file = ticket["lane"], None if by_page else ticket.get("declared_file")
    declared = _header_count(request.headers.get("content-length", ""))
    if declared is not None and declared > ticket["max_bytes"] + _FORM_OVERHEAD_BYTES:
        who = upload_tokens._principal_from_values(dict(ticket["principal"]))
        raise _AllowanceStop(_AllowanceAnswer(413, {
            "code": "TOO_LARGE", "reason": upload_handoff.over_ticket(ticket["max_bytes"], who, bound="save" in ticket),
        }, {}))
    if declared_file is not None:
        file_bytes = declared_file["size_bytes"]
        answer = await _allowance_refused(
            vault_root, file_bytes, declared_file["filename"], lane, before_body=True)
    else:
        # The least the file can hold; None with no length, or a body smaller than the framing allowance.
        file_bytes = (declared - _FORM_OVERHEAD_BYTES
                      if declared is not None and declared > _FORM_OVERHEAD_BYTES else None)
        answer = None if file_bytes is None else await _allowance_refused(
            vault_root, file_bytes, None, lane, most_bytes=declared, before_body=True)
    if answer is None:
        answer = await _room_refused(vault_root, file_bytes)
    if answer is None and file_bytes is not None:
        answer = await _quota_refused(vault_root, ticket, file_bytes)
    if answer is not None:
        raise _AllowanceStop(answer)


async def _room_refused(vault_root: Path, file_bytes: int | None) -> _AllowanceAnswer | None:
    """The answer for a file that the disk floor would refuse, read before a ticket is spent."""
    from .cli_ops import OpError, http_status_for

    try:
        await run_in_threadpool(media_capacity.require_room, vault_root, file_bytes)
    except OpError as exc:
        if exc.code != media_capacity.UPLOAD_SPACE_BUSY:
            raise
        return _AllowanceAnswer(
            http_status_for(exc.code), {"code": exc.code, "reason": _ticket_kept(exc.message)},
            disk_report.retry_headers(exc))
    return None


async def _quota_refused(vault_root: Path, ticket: Mapping[str, Any], file_bytes: int) -> _AllowanceAnswer | None:
    """The answer for a file that the ticket's holder has no hold quota for, read before the ticket is spent."""
    from . import held_uploads

    refusal = await run_in_threadpool(
        held_uploads.quota_refusal, vault_root, ticket["binding"], file_bytes,
        held_uploads.hold_limit(session=False, ticket_max_bytes=ticket["max_bytes"]),
        part_sent=ticket.get("part_sent") is True)
    if refusal is None:
        return None
    return _AllowanceAnswer(
        _held_upload_status(refusal.code), {"code": refusal.code, "reason": _ticket_kept(refusal.reason)}, {})


def _ticket_kept(reason: str) -> str:
    """A refusal raised before the claim, which says that the ticket was not used."""
    return upload_handoff.say_ticket(reason, usable=True)


def _held_upload_status(code: str) -> int:
    """The HTTP status of a hold's refusal."""
    from .cli_ops import http_status_for

    return {"TOO_LARGE": 413, "HELD_UPLOAD_NO_SPACE": 507}.get(code, http_status_for(code))


async def _allowance_refused(
    vault_root: Path, file_bytes: int | None, filename: str | None, lane: str, *, most_bytes: int | None = None,
    before_body: bool,
) -> _AllowanceAnswer | None:
    """The answer for an upload that the media allowance cannot hold now, read before its bytes are kept (D10).

    In the Evidence lane the file's name decides whether it charges the allowance. A multipart body names its
    file only in the body, so the multipart lanes ask once the form is read, before they hold or file a byte.
    The ticket lane asks before the body from the ticket's declaration. Without one, Content-Length
    can establish only a minimum Source size.
    A resumable session names its file at creation, before any byte. A request without a size carries nothing to
    admit here; offload's own admission then keeps its original local. In store mode an allowance that is still
    counting a large backlog answers busy (503 with `Retry-After`) and admits nothing when the check runs before
    the body (`before_body`), so the client keeps its bytes and its ticket. After the body it admits as unknown.
    """
    from . import media_allowance, media_store

    if file_bytes is None:
        return None
    reason = await run_in_threadpool(
        media_store.upload_refusal, vault_root, file_bytes, filename, lane, most_bytes=most_bytes,
        before_body=before_body)
    if reason is None:
        return None
    if isinstance(reason, media_store.UploadBusy):
        return _AllowanceAnswer(503, {
            "code": media_store.STORE_BUSY_CODE,
            "reason": f"the media allowance is still counting recent changes; retry after {reason.retry_after} seconds",
            **({"diagnostics": {"audit_rows": reason.rows}} if reason.rows is not None else {}),
        }, {"Retry-After": str(reason.retry_after)})
    return _AllowanceAnswer(413, {"code": media_allowance.MEDIA_ALLOWANCE_EXCEEDED, "reason": reason}, {})


def _flag(value: str) -> bool | None:
    """An `/upload` yes-or-no field: empty is no, `1` or `true` is yes, anything else is None."""
    value = value.strip()
    # nosemgrep: ep-word-membership -- `/upload` fixes these flag spellings.
    return bool(value) if value in ("", "1", "true") else None


def _upload_flags(raw_flag: str, archive: str) -> tuple[bool, bool, str | None]:
    """`raw_protection` and `archive` as `/upload` and a session take them.

    Returns whether raw protection is asked for, whether the archive is kept as
    its members, and the refusal when either value is malformed.
    """
    raw_protection, archive = _flag(raw_flag), archive.strip()
    if raw_protection is None:
        return False, False, "`raw_protection` must be 1"
    if archive and archive != ARCHIVE_MEMBERS:
        return False, False, f"`archive` must be {ARCHIVE_MEMBERS}"
    return raw_protection, bool(archive), None


def _diarize_upload_option(value: object, *, filename: str, members: bool) -> tuple[bool | None, str | None]:
    if value is None:
        return None, None
    # Multipart and Upload-Metadata use the literal spellings of a JSON boolean.
    if value not in ("true", "false"):
        return None, "`diarize` must be true or false"
    if members:
        return None, "archive=members takes no speaker-label choice"
    from . import media_engines, media_types

    artifact = _preserve_module()._sanitize_filename(filename)
    if media_engines.engine_for(media_types.media_type_for(artifact)) != media_engines.SPEECH:
        return None, "speaker labels apply to audio and video only"
    return value == "true", None


def _preserve_module():
    from . import preserve as preserve_module

    return preserve_module


def _media_processing_module():
    from . import media_processing

    return media_processing


def _preserve_under_guard(
    vault_root: Path,
    preserve_stream: Any,
    *,
    stream: Any,
    **kwargs: Any,
) -> dict:
    """Copy an upload into a private stage, then plan and install it under vault authority; return its receipt.

    The bytes are copied, hashed and fsynced once, before the boundary, so a large upload never holds
    it while it moves. The commit then renames the stage into place. Only the acquire waits out
    contention, and the commit body runs once. The derived fan-out runs after the release, before the
    receipt returns, and the receipt says whether it completed.
    """
    from . import writer_lease

    preserve_module = _preserve_module()
    artifact, _protected = preserve_module.evidence_artifact(
        vault_root, scope=kwargs["scope"], category=kwargs["category"], filename=kwargs["filename"],
        raw_protection=bool(kwargs.get("raw_protection")),
    )
    limit = kwargs["max_bytes"]
    staged_seen: list[tuple[str, int]] = []
    kept: list[dict] = []

    def attempt() -> Any:
        with upload_stage.stage(
            vault_root, stream, limit=limit, too_large=lambda: preserve_module.too_large(limit),
            pooled=preserve_module.pools_evidence_original(vault_root, artifact.name),
        ) as staged:
            staged_seen.append((staged.sha256, staged.size))

            def preserve() -> dict:
                kept[:] = [preserve_stream(vault_root, staged=staged, defer_fanout_to_terminal=True, **kwargs).as_dict()]
                return dict(kept[0])

            return _commit_on_writer(vault_root, writer_lease.UPLOAD_PRESERVE, preserve)

    with writer_lease.fanout_after_release(vault_root) as fanout:
        result = _restaged_once(attempt, stream)

    def recover() -> dict | None:
        # What the save itself says of the file that it stored spares a second read of the original. Its warnings
        # can name other folders, which this reply may not release. A save that raised after its commit said
        # nothing, so its file is looked up.
        if kept:
            return {**kept[0], "warnings": []}
        return _recovered_evidence_receipt(
            vault_root, scope=kwargs["scope"], category=kwargs["category"], filename=kwargs["filename"],
            sha256=staged_seen[-1][0] if staged_seen else "",
            size=staged_seen[-1][1] if staged_seen else None,
            content_type=kwargs.get("content_type"),
            raw_protection=bool(kwargs.get("raw_protection")),
            description=kwargs.get("description"),
            diarize=kwargs.get("diarize"),
        )

    recovered = _committed_reply_receipt(result, recover=recover)
    receipt = result if recovered is None else recovered
    return {**receipt, "derived_sync": fanout.derived_sync}


def _committed_reply_receipt(result: Any, *, recover: Callable[[], dict | None]) -> dict | None:
    """The receipt for a save reply that a committed store-mode save withheld, else None.

    On a store-mode vault the worker answers `{request_id, withheld, committed: true}` when the
    read that releases a committed save's reply gets no turn, so a door never indexes that reply
    for receipt fields it does not carry. The release answers None when this caller may not read what
    it saved: an upload token names no reader, so that is every raw-protected upload. A save that did
    not commit raises instead. The save's outcome is recovered where it wrote
    (`recover`); a save that nothing finds gets an honest `unknown` receipt, never `failed`.
    Its code is `REPLY_WITHHELD`; the worker's internal reason stays in diagnostics.
    """
    if result is None:
        withheld = {"state": "unavailable", "reason": "not_released"}
    elif (isinstance(result, Mapping) and result.get("committed") is True
            and isinstance(result.get("withheld"), Mapping)):
        withheld = dict(result["withheld"])
    else:
        return None
    recovered = recover()
    if recovered is not None:
        return recovered
    return {
        "state": "unknown",
        "code": "REPLY_WITHHELD",
        "reason": "the save committed but where it was filed is not known yet",
        "diagnostics": {"withheld": withheld},
    }


def _recovered_evidence_receipt(
    vault_root: Path, *, scope: str, category: str, filename: str, sha256: str,
    size: int | None, content_type: str | None, raw_protection: bool = False,
    description: str | None = None, diarize: bool | None = None,
) -> dict | None:
    """The receipt of a committed evidence save, recovered at its destination, or None.

    The artifact at the save's own name finds a save that stored its file (`stored`); that name
    lookup reads the save's own destination directly, without a read-admission check. The
    duplicate index's digest lookup finds a save that deduplicated by adding this family to an
    earlier page (`already_stored`), which the name lookup cannot see; it keeps the caller's
    read admission, so a page it may not read counts as absent.
    """
    from . import evidence_reuse

    preserve_module = _preserve_module()
    try:
        stored = preserve_module.stored_artifact(
            vault_root, scope=scope, category=category, filename=filename,
            sha256=sha256, raw_protection=raw_protection,
        )
        if stored is not None:
            # This save did the storing, so its receipt reads `stored`, not `already_stored`.
            receipt = stored.receipt(
                size=size, content_type=content_type or mimetypes.guess_type(stored.path)[0],
            )
            receipt.pop("duplicate_of", None)
            receipt["state"] = "stored"
            return receipt
        # A save that committed by handing its bytes over to an earlier page's family list left no
        # artifact at its own name, so only the digest lookup can find its outcome.
        _name, protected = preserve_module._artifact_name(
            vault_root, scope, category, filename, raw_protection=raw_protection,
        )
        receipt = evidence_reuse.reuse_receipt(
            vault_root, scope=scope, category=category, sha256=sha256, protected=protected,
            filename=filename, description=description, size=size, content_type=content_type,
        )
        if receipt is None:
            return None
        preserve_module.disclose_retained_speaker_choice(receipt, diarize)
        return receipt
    except Exception:  # noqa: BLE001 - a recovery that cannot answer reports the save unknown, never failed
        log.warning("a committed save's outcome could not be recovered at its destination", exc_info=True)
        return None


def _commit_on_writer(vault_root: Path, operation: str, commit: Any) -> Any:
    """Run one upload's commit under the absorbing vault guard, on the thread where the vault commits.

    In a store-mode vault only the store thread may commit, and a worker thread that took the guard
    itself is refused. Off that thread, the command dispatcher hops there, as it does for `save_evidence`.
    `operation` is a narrow-boundary command, so the dispatcher takes no boundary and never runs the commit again:
    only the guard's acquire waits out contention. The caller stages the bytes first, on its own
    thread, so the commit only plans and installs them.
    """
    from .command_surface import Command
    from .vault_store import media as store_media
    from .writer_lease import get_manager, invoke_command

    def leaf(root: Path) -> Any:
        with get_manager().absorbing_mutation_guard(root, operation=operation):
            return commit()

    if not store_media.off_store_thread(vault_root):
        # File mode commits here. The dispatcher would refuse this unkeyed write while the service warms up.
        return leaf(vault_root)
    return invoke_command(
        Command(name=operation, leaf=leaf, params=(), surfaces=frozenset(), cli_writes=True, response_detail="legacy"),
        vault_root,
    )


def _restaged_once(attempt: Any, stream: Any) -> Any:
    """Run one stage-and-commit attempt; when an identical upload published the shared original first, run it once more.

    The second stage confirms that winner before the boundary, so nothing hashes under it. One rerun is enough:
    once a winner exists, a later stage confirms it instead of racing it.
    """
    from . import add as add_module

    try:
        return attempt()
    except add_module.PooledOriginalRaceLost:
        stream.seek(0)
        return attempt()


def _preserve_members_under_guard(vault_root: Path, **kwargs: Any) -> tuple[dict, bool]:
    """Expand an archive's members outside the guard; commit its manifest under it, and fan it out after."""
    from . import archive_members, writer_lease

    def commit(manifest_commit: Any) -> Any:
        outcome = _commit_on_writer(vault_root, writer_lease.UPLOAD_MANIFEST, manifest_commit)
        # The manifest reply has no member index to recover by; a committed one answers honestly unknown.
        receipt = _committed_reply_receipt(outcome, recover=lambda: None)
        return (receipt, True) if receipt is not None else outcome

    with writer_lease.fanout_after_release(vault_root) as fanout:
        receipt, stored = archive_members.preserve_members(
            vault_root,
            commit=commit,
            defer_fanout_to_terminal=True,
            **kwargs,
        )
    return {**receipt, "derived_sync": fanout.derived_sync}, stored


def _capture_source_under_guard(
    vault_root: Path,
    source_schema: Any,
    *,
    title: str,
    filename: str,
    stream: Any,
    content_type: str | None,
    source_type: str | None,
    domain: str | None,
    add_module: Any,
    max_bytes: int,
    raw_protection: bool = False,
    diarize: bool | None = None,
) -> dict:
    """Capture an out-of-band upload as a Source, under vault authority; return its upload receipt.

    The bytes are copied into a private stage first, before the boundary: `add` writes the artifact
    and its page in one operation, and a half-consumed request stream cannot be replayed if that
    operation refuses. The capture takes the boundary only to plan and install the stage. Its derived
    fan-out runs after the release, before the receipt returns.

    A person may post from the upload form with no agent to ask, so a missing
    kind is recorded as `unclassified` rather than refused.
    """
    from . import table_calls, writer_lease

    kind_missing = not (source_type or "").strip()
    source_type = add_module.capture_kind(vault_root, source_type, unattended=True)
    inspected: list[Any] = [None]
    captured: list[dict] = []

    def attempt() -> Any:
        with upload_stage.stage(
            vault_root, stream, limit=max_bytes,
            too_large=lambda: ValueError("TOO_LARGE: upload exceeds the configured limit"),
            pooled=_source_pools_original(add_module, vault_root, filename),
        ) as staged:
            # Before the commit, which installs the stage where the file lives, and outside its boundary.
            inspected[0] = table_calls.file_inspection(staged.path, filename)

            def capture() -> dict:
                captured[:] = [add_module.add(
                    vault_root,
                    source_schema,
                    content="",
                    title=title,
                    source_type=source_type,
                    domain=domain,
                    artifact=add_module.SourceArtifact(
                        staged_path=staged.path,
                        filename=filename,
                        content_type=content_type,
                        staged=staged,
                        diarize=diarize,
                    ),
                    raw_protection=raw_protection,
                    defer_fanout_to_terminal=True, custody_before_commit=True, corpus_advisories=False,
                ).as_dict()]
                return dict(captured[0])

            return _commit_on_writer(vault_root, writer_lease.UPLOAD_CAPTURE, capture)

    with writer_lease.fanout_after_release(vault_root) as fanout:
        result = _restaged_once(attempt, stream)
    # A digest lookup cannot recover a Source capture's page: every upload writes its own page
    # even for bytes already stored, so a digest hit names another capture. The capture itself says what
    # it filed, and the receipt takes only the closed upload fields from it, as where no release runs.
    receipt = _committed_reply_receipt(result, recover=lambda: (
        _source_upload_receipt(vault_root, captured[0], inspected[0], kind_missing=kind_missing) if captured else None))
    if receipt is None:
        receipt = _source_upload_receipt(vault_root, result, inspected[0], kind_missing=kind_missing)
    return {**receipt, "derived_sync": fanout.derived_sync}


def _source_pools_original(add_module: Any, vault_root: Path, filename: str) -> bool:
    """Whether a Source artifact filed from `filename` pools, by the suffix `add` gives its stored name."""
    return add_module.pools_named_original(vault_root, f"artifact{add_module.source_artifact_suffix(filename)}")


def _reconcile_under_guard(
    manager: Any,
    vault_root: Path,
    binary_path: Path,
) -> Any:
    media_processing = _media_processing_module()
    if media_processing.classify_media(binary_path) is None:
        return None

    def commit_guard():
        # The upload has committed and a failed reconcile only logs, so it does not wait out contention.
        return manager.mutation_guard(vault_root, operation="upload_reconcile_commit", holder_kind="background")

    # The provenance hash of the binary reads every byte, so it runs outside the boundary:
    # reconcile takes `commit_guard` itself, only for the sidecar write.
    return media_processing.reconcile_media(vault_root, binary_path, explicit=False, commit_guard=commit_guard)


def _source_session_destination(vault_root: Path, target: dict, *, size: int, sha256: str) -> str:
    """Use the canonical Source validation before byte receipt and again before publication."""
    from . import add, schema, temporal

    safe_name = add.source_artifact_name(target["filename"])
    prepared = add.prepare_source_metadata(
        vault_root, schema.load_source_schema(vault_root),
        content=add._describe_artifact(safe_name, sha256, size),
        title=target["title"], source_type=target["source_type"],
        domain=target.get("domain"), url=target.get("url"),
    )
    folder = add.admit_source_destination(vault_root, prepared, temporal.render_date(temporal.now()))
    return folder.relative_to(vault_root).as_posix()


def _source_upload_receipt(vault_root: Path, result: dict, inspection: Any = None, *, kind_missing: bool) -> dict:
    """Return custody without exposing the canonical writer's corpus advisories.

    `inspection` is the staged file's (`table_calls.file_inspection`), from which the receipt names a data file's tables.
    `kind_missing` is the capture's own finding that the upload named no kind.
    """
    from . import source_coverage, table_calls

    # These fields are the closed upload protocol; corpus advisories require governed command release.
    receipt = {key: result[key] for key in ("path", "ref", "artifact_path", "hash", "hash_algorithm", "size")
               if key in result}
    receipt["semantic_compilation"] = source_coverage.compilation_guidance(vault_root, [result["path"]])
    if isinstance(artifact := result.get("artifact_path"), str) and (
        tables := table_calls.save_reply(vault_root, source_ref=artifact, inspection=inspection)
    ) is not None:
        receipt["tables"] = tables
    # An upload with no agent files an unnamed kind as `unclassified`, so its receipt says so: nothing else would.
    if kind_missing:
        receipt["kind_missing"] = "The file is stored without a kind. Ask your assistant to set what it is."
    return receipt


def _session_kind_missing(record: dict) -> bool:
    """Whether the session's upload named no kind. A session opened by an older release did not record it."""
    return record.get("kind_missing") is True


def _source_outcome_unknown() -> upload_sessions.CommitFailed:
    return upload_sessions.CommitFailed(
        "SOURCE_OUTCOME_UNKNOWN", "the Source outcome is unknown. Uploaded bytes remain held", retryable=True,
    )


def _source_receipt_releasable(
    vault_root: Path, who: principal_module.RequestPrincipal, receipt: object, lifecycle_view: lifecycle.ReceiptLifecycle,
) -> bool | None:
    from . import source_imports

    if not isinstance(receipt, dict):
        return False
    with principal_module.request_scope(who):
        return source_imports.upload_receipt_releasable(
            vault_root, page=receipt.get("path"), ref=receipt.get("ref"),
            artifact=receipt.get("artifact_path"), sha256=receipt.get("hash"),
            lifecycle_view=lifecycle_view,
        )


def _commit_source_session(vault_root: Path, part: Path, record: dict) -> dict:
    """Publish one Source through the maintained mutation replay protocol."""
    from . import add, schema, source_imports
    from .cli_ops import OpError
    from .command_surface import Command
    from .vault import BatchWriteError
    from .writer_lease import _PostCommitOutcomeUncertain, fanout_after_release, invoke_command

    delegated = upload_sessions.delegated_source(record["id"])
    capture = source_imports.resumable_capture(vault_root, record) if delegated else None
    published: list[dict] = []

    def recovered_receipt() -> dict | None:
        if capture is None:
            return None
        _require_source_origin(vault_root, record)
        recovered = capture.committed_upload_receipt(vault_root, size=record["length"])
        if recovered is None:
            return None
        # A recovered receipt replays an earlier commit, so this attempt cannot know its derived work.
        return {
            **_source_upload_receipt(vault_root, recovered, kind_missing=_session_kind_missing(record)),
            "derived_sync": "pending",
        }

    def publish(root: Path, *, target: dict, length: int, sha256: str, session_id: str) -> dict:
        def confirm_origin() -> None:
            _require_source_origin(root, record)

        if delegated:
            confirm_origin()
        if _source_session_destination(root, target, size=length, sha256=sha256) != target["destination"]:
            raise upload_sessions.CommitFailed(
                "SOURCE_DESTINATION_CHANGED", "the Source destination changed; uploaded bytes remain held", retryable=True,
            )
        try:
            # The command drains this deferred fan-out after its own boundary release, before it returns.
            result = add.add(
                root, schema.load_source_schema(root), defer_fanout_to_terminal=True, custody_before_commit=True,
                corpus_advisories=False, content="", title=target["title"],
                source_type=target["source_type"], domain=target.get("domain"), url=target.get("url"),
                artifact=add.SourceArtifact(
                    part, target["filename"], target.get("content_type"),
                    staged=staged, diarize=target.get("diarize"),
                ),
                raw_protection=target["raw_protection"], expected_sha256=sha256,
                _validate_inputs=confirm_origin if delegated else None,
                import_capture=capture,
            ).as_dict()
        except BatchWriteError as error:
            if error.code == "BATCH_ROLLBACK_INCOMPLETE":
                # Canonical bytes may remain, so the replay store must never execute this leaf again.
                raise _PostCommitOutcomeUncertain() from error
            raise
        published[:] = [_source_upload_receipt(root, result, kind_missing=_session_kind_missing(record))]
        return dict(published[0])

    if (recovered := recovered_receipt()) is not None:
        return recovered
    from . import table_calls

    # The held part stays until the session settles, so the tables are read from it outside the boundary.
    inspection = table_calls.file_inspection(part, record["target"]["filename"])
    # The session's bytes are copied into a private stage before `invoke_command` takes the boundary, so the
    # commit plans and installs without moving them. A replay that finds its result stored discards the stage.
    try:
        with fanout_after_release(vault_root) as fanout, part.open("rb") as stream, upload_stage.stage(
            vault_root, stream, limit=int(record["length"]),
            too_large=lambda: upload_sessions.CommitFailed("SOURCE_BYTES_CHANGED", "the held Source bytes grew; upload again"),
            pooled=_source_pools_original(add, vault_root, record["target"]["filename"]),
        ) as staged:
            result = invoke_command(
                Command(name="upload_source_session", leaf=publish, params=(), surfaces=frozenset(),
                        cli_writes=True, response_detail="legacy"),
                vault_root,
                target=record["target"], length=record["length"],
                sha256=record["sha256"], session_id=record["id"],
                idempotency_key=record["id"], public_idempotency_key=None,
            )
    except OpError as error:
        if error.code in (
            "MUTATION_OUTCOME_UNKNOWN", "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN",
            "MUTATION_ACKNOWLEDGEMENT_PENDING",
        ):
            if (recovered := recovered_receipt()) is not None:
                return recovered
            raise _source_outcome_unknown() from error
        raise upload_sessions.CommitFailed(
            error.code, "the Source mutation is not settled; uploaded bytes remain held", retryable=True,
        ) from error
    if not isinstance(result, dict) or not result.get("path") or not result.get("artifact_path") or not result.get("hash"):
        # Signed receipt recovery can prove a commit without recovering its complete leaf result.
        if (recovered := recovered_receipt()) is not None:
            return recovered
        # The attempt that stored the file answers what its own save returned, as `/upload` does. A replay stored
        # nothing itself, so its receipt stays withheld, and a delegated session proves its receipt above.
        if delegated or not published:
            raise _source_outcome_unknown()
        result = published[0]
    # Also project older cached results before they leave the transfer principal's scope.
    return {
        **_source_upload_receipt(vault_root, result, inspection, kind_missing=_session_kind_missing(record)),
        "derived_sync": fanout.derived_sync,
    }


def _require_source_origin(vault_root: Path, record: dict) -> principal_module.RequestPrincipal:
    try:
        return upload_handoff.source_principal(vault_root, record)
    except upload_handoff.SourceOriginBusy as error:
        raise upload_sessions.CommitFailed(
            "UPLOAD_ORIGIN_BUSY", "the issuing login cannot be checked yet", retryable=True,
        ) from error
    except ValueError as error:
        raise upload_sessions.CommitFailed("UPLOAD_HANDOFF_UNAVAILABLE", upload_handoff.UNAVAILABLE_REASON) from error


def commit_session(vault_root: Path, part: Path, record: dict) -> dict:
    """Preserve a verified session's bytes exactly as `/upload` would; return the receipt.

    Idempotent, so a commit that a stop interrupted can run again: a single file
    already stored at its target with the session's SHA-256 is `already_stored`,
    as an archive whose manifest is recorded already is. A refusal of the bytes
    or the target fails the session; anything else leaves it to a retry.
    """
    # The legacy lane token carries no caller identity. A delegated Source rechecks its stored issuer,
    # including retries in a fresh timer or process with no request context. Every commit runs under
    # the same transfer floor: the first attempt, a re-attempt by the server's own timer and startup
    # recovery alike.
    from . import document_containers, source_imports
    from .cli_ops import OpError

    delegated = upload_sessions.delegated_source(record["id"])
    held = record["target"].get("hold") is True
    capture = source_imports.resumable_capture(vault_root, record) if delegated and not held else None
    try:
        who = (_require_source_origin(vault_root, record) if delegated
               else principal_module.most_restrictive_principal(surface="transfer"))
        with principal_module.request_scope(who), media_capacity.commit_credit(record["id"]):
            # A committed Source allocates nothing more, so its receipt recovery never meets the floor.
            if capture is not None and capture.committed_upload_receipt(vault_root, size=record["length"]):
                return _commit_session(vault_root, part, record)
            try:
                if media_capacity.managed_allocations(vault_root):
                    copies = upload_sessions.commit_copy_count(vault_root, record["target"])
                    if copies:
                        extra_sizes = ()
                        if document_containers.is_container(record["target"]["filename"]):
                            with part.open("rb") as stream:
                                sizes = document_containers.commit_payload_sizes(stream)
                            spool_here = Path(tempfile.gettempdir()).stat().st_dev == vault_root.stat().st_dev
                            extra_sizes = sizes * (3 if spool_here else 2)
                        with media_capacity.upload_room(vault_root, reserve=True) as room:
                            if room is not None:
                                room.reserve_commit(
                                    record["length"], copies, incoming=0, offset=0, extra_sizes=extra_sizes,
                                )
            except OpError as error:
                if capture is not None and capture.publication_may_have_started(vault_root):
                    # A space refusal must not hide a publication that may have started. The retry
                    # reserves again, so the parked session holds no room meanwhile.
                    try:
                        media_capacity.release_commit_credit(vault_root, record["id"])
                    except Exception:  # noqa: BLE001 - expiry retires the credit again; the unknown outcome must still surface.
                        log.warning("upload session credit cleanup will retry at expiry", exc_info=True)
                    raise _source_outcome_unknown() from error
                raise upload_sessions.CommitFailed(error.code, error.message, retryable=True) from error
            return _commit_session(vault_root, part, record)
    except upload_sessions.CommitFailed as error:
        if capture is not None and error.code == "UPLOAD_HANDOFF_UNAVAILABLE" and not error.retryable:
            if capture.publication_may_have_started(vault_root):
                raise _source_outcome_unknown() from error
        raise


def _commit_session(vault_root: Path, part: Path, record: dict) -> dict:
    from . import archive_members
    from .cli_ops import OpError, error_dict
    from .writer_lease import get_manager

    preserve_module = _preserve_module()
    target = record["target"]
    manager = get_manager()
    try:
        lane = target.get("lane", upload_sessions.LANE)
        # Only a ticket's session holds, and a ticket may name the import lane too.
        if target.get("hold") and lane in upload_handoff.HANDOFF_LANES:
            return _commit_held_session(vault_root, part, record)
        if lane not in upload_tokens.UPLOAD_LANES or target.get("hold"):
            raise upload_sessions.CommitFailed("INVALID_UPLOAD", "the upload session lane is invalid")
        if lane == "source":
            receipt = _commit_source_session(vault_root, part, record)
        else:
            receipt = _commit_evidence_session(vault_root, part, record, manager, preserve_module)
    except archive_members.ArchiveError as exc:
        raise upload_sessions.CommitFailed(
            exc.code, exc.reason, retryable=exc.code in (archive_members.NO_SPACE, media_capacity.UPLOAD_SPACE_BUSY),
        ) from exc
    except preserve_module.PreserveError as exc:
        raise upload_sessions.CommitFailed(exc.code, exc.reason, retryable=exc.code == media_capacity.UPLOAD_SPACE_BUSY) from exc
    except OpError as exc:
        error = error_dict(exc)
        raise upload_sessions.CommitFailed(error["code"], error["message"], retryable=True) from exc
    try:
        # The Source receipt names its page; its artifact is what needs extraction. An unknown receipt
        # of a committed save names neither, so the reconcile has nothing to point at.
        artifact_rel = receipt.get("artifact_path") or receipt.get("path")
        if artifact_rel is not None:
            _reconcile_under_guard(manager, vault_root, vault_root / artifact_rel)
    except Exception:  # noqa: BLE001 - preserved originals remain recoverable
        log.warning("media reconciliation failed after upload; the original remains recoverable", exc_info=True)
    return receipt


def _commit_held_session(vault_root: Path, part: Path, record: dict) -> dict:
    """Hold a verified session's bytes for the issuing session and return the file handle.

    The commit runs under the issuing session's principal, so the lane's save in that session redeems the handle.
    A repeated commit finds its hold already named, so the quota counts the bytes once. The hold's limit is the
    session maximum: a session's held total may not pass its largest single hold, so one session-sized file fits.
    A ticket that names its destination then saves the hold there, as its one-shot send does, and an import
    ticket's hold takes the name that `imports.file` derives from the ticket token. The hold links the verified
    part rather than copying it, so the file stays one copy on disk until a save makes the vault's copy.
    """
    from . import held_uploads, write_intake_kept

    target = record["target"]
    bound = upload_handoff.bound_to_save(target)
    handoff = record["source_handoff"]
    status = upload_handoff.status_name_of(handoff["ticket_sha256"]) if bound else None
    secret = target.get("hold_secret") or held_uploads.session_secret(record["id"])
    handle = held_uploads.existing(vault_root, secret)
    try:
        if handle is None:
            # The session verified the part against its digest before this commit, and writes it no more.
            handle = held_uploads.hold_verified_file(
                vault_root, part, sha256=record["sha256"], lane=target["lane"], filename=target["filename"],
                content_type=target.get("content_type"), max_bytes=held_uploads.hold_limit(session=True),
                secret=secret, import_key=target.get("import_key"), status=status, part_sent=True,
            )
    except held_uploads.HeldUploadError as exc:
        # A quota or space refusal passes when the person's other holds are redeemed or expire; a mismatch does not.
        # The session's failure settles a destination ticket's status as refused.
        retryable = exc.code not in ("SOURCE_HASH_MISMATCH", "TOO_LARGE", "INVALID_UPLOAD")
        raise upload_sessions.CommitFailed(exc.code, exc.reason, retryable=retryable) from exc
    if status is None:
        return handle
    arrival = upload_sessions.Session(part.parent, record, vault_root) if record.get("arrival") else None
    token = write_intake_kept.arrival_session.set(arrival)
    try:
        if "save" in target:
            saved = _save_bound_on_arrival(vault_root, handle, target["save"], status,
                                           ticket_key=handoff["ticket_sha256"])
        else:
            saved = _save_on_arrival(vault_root, handle, target["destination"],
                                     key=_arrival_key(handoff["ticket_sha256"]),
                                     remember=_remembering(vault_root, status))
    except BaseException:
        # The save may have committed before the break, so its status is unknown, as for a one-shot send.
        if not arrival:
            upload_handoff.update_status(vault_root, status, state="unknown", code="UPLOAD_SEND_FAILED")
        raise
    finally:
        write_intake_kept.arrival_session.reset(token)
    diagnostics = saved.get("diagnostics") if isinstance(saved, Mapping) else None
    save_reply = saved.get("save") if isinstance(saved, Mapping) else None
    if not isinstance(save_reply, Mapping) and isinstance(diagnostics, Mapping):
        save_reply = diagnostics.get("save")
    # A covered save's kept row is still a retryable save failure: the session parks until its redeem path can finish.
    if (isinstance(save_reply, Mapping) and save_reply.get("state") in ("failed", "kept")
            and not record.get("kept_as")
            and upload_sessions.retries_itself(str(save_reply.get("code")))):
        if save_reply.get("state") == "kept":
            # A concurrent redeem may have saved. Leave the arrival state open for the parked session's wait.
            current = upload_handoff._status_record(vault_root, status)  # noqa: SLF001 - save the unfiltered receipt
            if recovered := _saved_send_outcome(status, current):
                return _held_session_recovery(vault_root, target, recovered)
        if arrival:
            held_uploads.release_arrival(vault_root, secret)
        raise upload_sessions.CommitFailed(
            str(save_reply["code"]), str(save_reply.get("reason") or "the save could not be preserved yet"),
            retryable=True)
    if arrival and save_reply and save_reply["state"] == "unknown":
        record["uncertain"] = True
        raise upload_sessions.CommitFailed("UPLOAD_STATUS_UNAVAILABLE", upload_handoff.SENT_UNKNOWN, retryable=True)
    if arrival and save_reply and save_reply["state"] in ("failed", "kept"):
        return saved  # Publish a manual remedy only after retries have durably ended.
    recovered = _record_send_outcome(vault_root, status, 201, saved)
    return _held_session_recovery(vault_root, target, recovered) if recovered else saved


def _held_session_recovery(vault_root: Path, target: Mapping, recovered: dict) -> dict:
    if "save" in target:
        # A save-bound session releases its cached receipt on each GET.
        return recovered
    # Older destination tickets have no per-GET receipt projection.
    return _project_saved_receipt(vault_root, principal_module.effective_principal(), recovered,
                                  title_requested=False, recheck=True)


def _commit_evidence_session(vault_root: Path, part: Path, record: dict, manager: Any, preserve_module: Any) -> dict:
    target = record["target"]
    try:
        with part.open("rb") as stream:
            if target.get("archive") == ARCHIVE_MEMBERS:
                receipt, _stored = _preserve_members_under_guard(
                    vault_root,
                    scope=target["scope"],
                    category=target["category"],
                    filename=target["filename"],
                    stream=stream,
                    max_bytes=int(record["length"]),
                    verified="session",
                    description=target.get("description"),
                    sha256=record["sha256"],
                )
            else:
                try:
                    receipt = _preserve_under_guard(
                        vault_root,
                        preserve_module.preserve_stream,
                        scope=target["scope"],
                        category=target["category"],
                        filename=target["filename"],
                        stream=stream,
                        description=target.get("description"),
                        max_bytes=int(record["length"]),
                        raw_protection=bool(target.get("raw_protection")),
                        media_pending=True,
                        diarize=target.get("diarize"),
                    )
                except preserve_module.PreserveError as exc:
                    stored = _stored_already(vault_root, record) if exc.code == "ARTIFACT_EXISTS" else None
                    if stored is None:
                        raise
                    # This door did not run the stored page's fan-out, so it cannot say that it completed.
                    receipt = {**stored, "derived_sync": "pending"}
    except preserve_module.PreserveError as exc:
        raise upload_sessions.CommitFailed(exc.code, exc.reason, retryable=exc.code == media_capacity.UPLOAD_SPACE_BUSY) from exc
    if receipt.get("code") == "REPLY_WITHHELD":
        # A committed reply the destination cannot account for is retried. The retry finds the stored
        # page and ends the session with its true receipt instead of recording the unknown one for good.
        raise upload_sessions.CommitFailed(
            "EVIDENCE_OUTCOME_UNKNOWN", "the Evidence outcome is unknown. Uploaded bytes remain held",
            retryable=True)
    return receipt


def _stored_already(vault_root: Path, record: dict) -> dict | None:
    """The `already_stored` receipt when the session's target holds exactly its bytes."""
    target = record["target"]
    preserve_module = _preserve_module()
    stored = preserve_module.stored_artifact(
        vault_root, scope=target["scope"], category=target["category"], filename=target["filename"],
        sha256=record["sha256"], raw_protection=bool(target.get("raw_protection")),
    )
    if stored is None:
        return None
    receipt = stored.receipt(size=int(record["length"]), content_type=mimetypes.guess_type(stored.path)[0])
    preserve_module.disclose_retained_speaker_choice(receipt, target.get("diarize"))
    return receipt


def resume_upload_sessions(vault_root: Path) -> None:
    """Drop expired upload sessions and resume the commits that a stop interrupted.

    Only the serving HTTP runtime's activation calls this. A standby owns nothing
    until promotion, and a stdio server serves no session route, so neither may
    commit an upload beside the worker that owns it.
    """
    try:
        # Before any resumed commit stages a new file, so a stage found now belongs to a process that is gone.
        upload_stage.sweep(vault_root)
    except OSError:
        log.warning("upload stage sweep failed; leftover stages stay until the next start", exc_info=True)
    committer = _admitted_committer(vault_root)
    for pending in upload_sessions.startup_sweep(vault_root):
        upload_sessions.start_commit(pending, committer)


def _admitted_committer(vault_root: Path) -> upload_sessions.Committer:
    """The commit of a session whose bytes all arrived, run as admitted work so a read-only vault lands it (D12).

    Only such a session reaches a commit: the mode refuses every part of one that still waits for bytes. The mark
    rides on the committer, so a reattempt from a timer thread carries it too.
    """
    from . import serving_vault

    def committer(part: Path, record: dict) -> dict:
        with serving_vault.admitted_work():
            return commit_session(vault_root, part, record)

    return committer


@dataclass(frozen=True)
class TransferConfig:
    upload_token: str | None
    upload_max_bytes: int
    large_upload_base: str | None
    cf_team: str | None
    cf_aud: str | None
    cf_jwks: Any | None
    principal_signing_root: str | None = None
    local_upload_max_bytes: int = DEFAULT_LOCAL_UPLOAD_MAX_BYTES

    @property
    def enabled(self) -> bool:
        return self.upload_token is not None or self.cf_jwks is not None


def load_transfer_config() -> TransferConfig:
    """Read upload/download auth and sizing config from the environment."""
    upload_token = os.environ.get("EVERMATTER_UPLOAD_TOKEN", "").strip() or None
    upload_max_bytes = upload_sessions.single_request_max_bytes()
    large_upload_base = (
        os.environ.get("EVERMATTER_LARGE_UPLOAD_BASE_URL", "").strip().rstrip("/") or None
    )
    cf_team = os.environ.get("EVERMATTER_CF_ACCESS_TEAM_DOMAIN", "").strip() or None
    cf_aud = os.environ.get("EVERMATTER_CF_ACCESS_AUD", "").strip() or None
    cf_jwks = cf_access.make_jwks_client(cf_team) if (cf_team and cf_aud) else None
    return TransferConfig(
        upload_token=upload_token,
        upload_max_bytes=upload_max_bytes,
        large_upload_base=large_upload_base,
        cf_team=cf_team,
        cf_aud=cf_aud,
        cf_jwks=cf_jwks,
        principal_signing_root=upload_tokens.private_signing_root(
            upload_token, os.environ.get("EVERMATTER_JWT_SIGNING_KEY"),
        ),
        local_upload_max_bytes=min(int(
            os.environ.get("EVERMATTER_LOCAL_UPLOAD_MAX_BYTES", str(DEFAULT_LOCAL_UPLOAD_MAX_BYTES))
        ), upload_sessions.max_bytes_from_env()),
    )


def _download_target(vault_root: Path, path: str) -> tuple[Path, str]:
    """Resolve a download by logical identity, including evicted and pooled originals."""
    return originals.resolve_original_path(vault_root, path)


def download_principal(
    request: Request, config: TransferConfig
) -> principal_module.RequestPrincipal:
    """Canonical audience for a `/download` caller (design D5).

    The public bearer and legacy v2 tokens carry an audience, nothing more. V3
    preserves the minting principal, its session and purpose included, using
    the server-private signing root. Cloudflare Access identities use the same normalized audience
    as REST. Every form still meets the live release decision for the bytes sent.

    Module-level (not a closure over the route) so the resolution contract is
    directly testable without reaching through a registered endpoint.
    """
    if config.upload_token is not None:
        header = request.headers.get("authorization", "")
        if header.startswith("Bearer "):
            presented = header[len("Bearer ") :].strip()
            # Bytes, not str: `compare_digest` raises on a non-ASCII str, and a
            # header is whatever bytes the caller sent.
            if secrets.compare_digest(presented.encode(), config.upload_token.encode()):
                return principal_module.owner_principal(surface="transfer")
            bound = upload_tokens.bound_principal(presented, upload_tokens.private_signing_root(
                config.upload_token, config.principal_signing_root,
            ))
            if bound is not None:
                return bound
            audience = upload_tokens.bound_audience(presented, config.upload_token)
            if audience == principal_module.OWNER_AUDIENCE:
                return principal_module.owner_principal(surface="transfer")
            if audience is not None:
                # The reserved `\x00` ids (the fail-closed floor, the unnamed
                # probe) are no grant target: a token carrying one decides as
                # the floor rather than as a resolved identity.
                if audience.startswith("\x00"):
                    return principal_module.most_restrictive_principal(surface="transfer")
                return principal_module.RequestPrincipal(
                    audience_id=audience, surface="transfer"
                )
    if config.cf_jwks is not None:
        claims = cf_access.verified_claims(
            request.headers.get("cf-access-jwt-assertion"),
            jwks_client=config.cf_jwks,
            team_domain=config.cf_team,
            audience=config.cf_aud,
        )
        if claims is not None:
            subject = str(claims.get("sub") or claims.get("email") or "").strip()
            issuer = str(claims.get("iss") or "").strip()
            if subject and issuer:
                return principal_module.RequestPrincipal(
                    audience_id=principal_module.normalize_audience(
                        subject=subject, issuer=issuer
                    ),
                    surface="transfer",
                )
    # Authorized (the route already checked) but unresolvable: an identity was
    # expected and did not resolve, so fail closed rather than open.
    return principal_module.most_restrictive_principal(surface="transfer")



_RECOVERY_HEADERS = {
    "cache-control": "no-store",
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
}
# A media element plays an attachment, but a page that isolates itself (COEP) loads it only with this header.
_PLAYS_IN_A_PAGE = {"cross-origin-resource-policy": "cross-origin"}


def repr_digest(sha256_hex: str) -> str:
    """The `Repr-Digest` field value (RFC 9530) for a representation whose SHA-256 is this hex digest.

    The digest covers the whole representation, so a ranged answer sends the same value as the full one.
    """
    return f"sha-256=:{base64.b64encode(bytes.fromhex(sha256_hex)).decode('ascii')}:"


def _restore_read_only(error: media_store.MediaStoreError) -> JSONResponse:
    return JSONResponse({"code": error.code, "reason": error.reason}, status_code=409, headers=_RECOVERY_HEADERS)


async def _issued_restore_notice(root: Path, capability: str, who, error: artifact_recovery.RecoveryDeferred,
                                 *, excerpt: bool = False, derivative: bool = False) -> JSONResponse:
    # The login and the signed link can both expire while the original is being staged.
    if (await auth_sessions.origin_session_active(who)
            and (notice := await run_in_threadpool(error.notice))
            and await auth_sessions.origin_session_active(who)):
        try:
            if excerpt:
                artifact_recovery.excerpt_claim(root, capability)
            elif derivative:
                # `claim()` refuses a pixel grant by design, so a box link rechecks its own grant kind.
                if artifact_recovery.pixel_claim(root, capability) is None:
                    raise artifact_recovery.RecoveryUnavailable
            else:
                artifact_recovery.claim(root, capability, delivery=upload_tokens.ARTIFACT_HTTPS)
        except artifact_recovery.RecoveryUnavailable:
            pass
        else:
            return _restore_read_only(notice)
    return JSONResponse({"code": "ORIGINAL_UNAVAILABLE", "reason": "original recovery is unavailable"},
                        status_code=404, headers=_RECOVERY_HEADERS)


def _hydration_too_large(error: BaseException | None) -> JSONResponse | None:
    """The final refusal for an original larger than the whole hydration capacity (D3, M4).

    A 4xx status and no `retry-after`: waiting never clears it, so no client retries it.
    """
    if not isinstance(error, media_store.MediaStoreError) or error.code != media_store.HYDRATION_TOO_LARGE_CODE:
        return None
    return JSONResponse({"code": media_store.HYDRATION_TOO_LARGE_CODE,
                         "reason": "the original is larger than this cell can bring back from its store"},
                        status_code=409, headers=_RECOVERY_HEADERS)


async def _cancel_on_disconnect(receive, scope: anyio.CancelScope) -> None:
    """Cancel `scope` when the client disconnects. A live client leaves `receive` waiting, so this never spins."""
    while (await receive())["type"] != "http.disconnect":
        pass
    scope.cancel()


class _HeldFileResponse(FileResponse):
    """A `FileResponse` that reads a held original from its handle, with no private copy (task 5.4.12).

    It keeps Starlette's header and range logic and replaces only the three body writers.
    `read_held` checks the file's version after each read, before the bytes are sent. A file that
    changes during the stream therefore stops the response, and the chunk that completes the body
    is sent only after its check passes, so a stopped response never looks complete.

    A client that disconnects stops the stream (task 5.4.12a). uvicorn drops `send` silently after a
    disconnect, so only `receive` reports it, and a stream left running would hold its download slot
    and `local_originals` pin for the rest of the span.

    Starlette 1.11 opens the path itself and passes the open file to the body writers, where an earlier version
    passes whether to send only the headers. Each writer here ignores that argument and asks `_headers_only`.
    """

    def __init__(self, held: reserved_paths.GenericFileCopy, *, media_type: str,
                 headers: dict[str, str] | None = None, filename: str | None = None):
        # The handle is the only source. A path that cannot open makes a Starlette body writer that this class
        # no longer overrides fail loudly, instead of opening the vault-relative name from the working directory.
        super().__init__("", headers=headers, media_type=media_type, filename=filename,
                         stat_result=held.source_stat)
        self.held = held
        self._headers_only = False

    @asynccontextmanager
    async def _open_file(self):
        """Give Starlette 1.11 the stat of the held original and no file.

        With a file it would also wait for the client's disconnect itself, beside `__call__` below.
        """
        yield None, self.held.source_stat

    async def __call__(self, scope, receive, send) -> None:
        """Stream the body until it ends or the client disconnects.

        A disconnect cancels the stream and returns normally, with no final chunk. The caller's `async with`
        then releases the handle, the pin and the slot. A read already running in a worker thread finishes first,
        so at most one chunk is read after the disconnect.
        """
        self._headers_only = scope["method"].upper() == "HEAD"
        failure: Exception | None = None
        async with anyio.create_task_group() as group:
            group.start_soon(_cancel_on_disconnect, receive, group.cancel_scope)
            try:
                await super().__call__(scope, receive, send)
            except Exception as error:  # noqa: BLE001 - raised again below, after the group exits
                # An error raised inside the group would reach the callers as an ExceptionGroup, which their
                # `except` clauses do not match. Only a cancellation may leave the group.
                failure = error
            group.cancel_scope.cancel()
        if failure is not None:
            raise failure

    async def _send_span(self, send, start: int, end: int, *, more_after: bool) -> None:
        """Send bytes `start` up to `end`; the last chunk ends the body unless `more_after`."""
        while True:
            length = min(self.chunk_size, end - start)
            chunk = await run_in_threadpool(reserved_paths.read_held, self.held, start, length)
            start += length
            done = start >= end
            await send({"type": "http.response.body", "body": chunk, "more_body": more_after or not done})
            if done:
                return

    async def _handle_simple(self, send, *_) -> None:
        await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
        if self._headers_only:
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        else:
            await self._send_span(send, 0, self.held.size, more_after=False)

    async def _handle_single_range(self, send, start: int, end: int, file_size: int, _) -> None:
        headers = MutableHeaders(raw=list(self.raw_headers))
        headers["content-range"] = f"bytes {start}-{end - 1}/{file_size}"
        headers["content-length"] = str(end - start)
        await send({"type": "http.response.start", "status": 206, "headers": headers.raw})
        if self._headers_only:
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        else:
            await self._send_span(send, start, end, more_after=False)

    async def _handle_multiple_ranges(self, send, ranges: list[tuple[int, int]], file_size: int, _) -> None:
        boundary = secrets.token_hex(13)
        content_length, header_for = self.generate_multipart(ranges, boundary, file_size, self.headers["content-type"])
        headers = MutableHeaders(raw=list(self.raw_headers))
        headers["content-type"] = f"multipart/byteranges; boundary={boundary}"
        headers["content-length"] = str(content_length)
        await send({"type": "http.response.start", "status": 206, "headers": headers.raw})
        if self._headers_only:
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return
        for start, end in ranges:
            await send({"type": "http.response.body", "body": header_for(start, end), "more_body": True})
            await self._send_span(send, start, end, more_after=True)
            await send({"type": "http.response.body", "body": b"\r\n", "more_body": True})
        await send({"type": "http.response.body", "body": f"--{boundary}--".encode("latin-1"), "more_body": False})


def _link_unavailable(reason: str) -> JSONResponse:
    return JSONResponse({"code": artifact_recovery.LINK_UNAVAILABLE, "reason": reason}, status_code=403,
                        headers=_RECOVERY_HEADERS)


def _original_busy() -> JSONResponse:
    return JSONResponse({"code": "ORIGINAL_BUSY", "reason": "other downloads are in progress; retry shortly"},
                        status_code=503, headers={**_RECOVERY_HEADERS, "retry-after": "5"})


def _derivative_headers(descriptor: dict, part, decoder: str, rotation: int, digest: str, length: int) -> dict[str, str]:
    """What a derivative response is of: its original, box, turn, scale and codecs, and the digest of its bytes."""
    left, top, width, height = part.box
    stem = Path(descriptor["file_name"]).stem
    name = f"{stem} {left},{top} {width}x{height}" + (f" turned {rotation}" if rotation else "") + ".png"
    identity = {
        "x-exomem-original-sha256": descriptor["sha256"],
        "x-exomem-source-box": f"{left},{top},{width},{height}",
        "x-exomem-rotation": str(rotation),
        "x-exomem-scale": f"{part.scale:g}",
        "x-exomem-encoder": part.encoder,
        "x-exomem-decoder": decoder,
        "x-exomem-lossy": "true" if part.lossy else "false",
    }
    if part.lossy_reason:
        identity["x-exomem-lossy-reason"] = part.lossy_reason
    headers = {
        **_RECOVERY_HEADERS,
        "content-disposition": "inline; filename*=utf-8''" + quote(name, safe=""),
        "content-length": str(length),
        "repr-digest": repr_digest(digest),
    }
    for key, value in identity.items():
        # Codec names and reasons are ASCII today; a header must never fail on one that is not.
        wire_headers.write(headers, key, value.encode("ascii", "replace").decode("ascii"))
    return headers


async def _send_derivative(vault_root: Path, capability: str, found: tuple, scope, receive, send) -> None:
    """Serve a pixel claim: hold the original under the whole-file checks, cut its box and send it as PNG (D1).

    Nothing is filed and the original's bytes never leave. A busy download slot or decode slot answers 503 with
    `Retry-After`; a box that cannot be cut answers 422; every other refusal is the whole-file route's 404.
    """
    from . import image_lineage, image_view, media_restore, media_store, request_budget

    descriptor, who, _, derivative = found
    delivery_deadline = artifact_recovery.request_deadline()
    deadline = delivery_deadline - request_budget.DELIVERY_RESERVE_SECONDS
    started = False

    def allows_pixels(copy: reserved_paths.GenericFileCopy) -> bool:
        return artifact_recovery.permits_pixels(vault_root, who, copy)

    def possible(path: str) -> bool:
        with principal_module.request_scope(who):
            return (egress.preview_may_materialize(vault_root, path, who)
                    and egress.release_allows_download(vault_root, path, principal=who))

    try:
        if time.monotonic() >= deadline:
            raise artifact_recovery.RecoveryBusy
        request = image_view.derivative_request(derivative)
        if not await auth_sessions.origin_session_active(who):
            raise artifact_recovery.RecoveryUnavailable
        async with artifact_recovery.staged(
            vault_root, descriptor["path"], who, expected=descriptor, preflight=possible,
            restore=media_store.RESTORE_BACKGROUND, delivery_deadline=deadline, additional_release=allows_pixels,
        ) as (held, _, proofs):
            with image_view.derivative_spool(vault_root) as spool:
                part, decoder, digest, length = await run_in_threadpool(
                    image_view.render_derivative, vault_root, held, descriptor, request, deadline, spool,
                )
                # Authority is live: the grant can expire, the session end or the release change while the box decodes.
                if artifact_recovery.pixel_claim(vault_root, capability) is None:
                    raise artifact_recovery.RecoveryUnavailable
                if not await auth_sessions.origin_session_active(who):
                    raise artifact_recovery.RecoveryUnavailable
                revision = await run_in_threadpool(
                    artifact_recovery.require_current, vault_root, held, who, byte_proofs=proofs,
                    additional_release=allows_pixels,
                )
                if not await auth_sessions.origin_session_active(who):
                    raise artifact_recovery.RecoveryUnavailable
                artifact_recovery.require_revision(
                    vault_root, who, held, revision, byte_proofs=proofs, additional_release=allows_pixels,
                )
                if artifact_recovery.pixel_claim(vault_root, capability) is None:
                    raise artifact_recovery.RecoveryUnavailable
                if time.monotonic() >= deadline:
                    raise artifact_recovery.RecoveryBusy
                image_lineage.rendered(vault_root, descriptor["path"], descriptor["sha256"], derivative, part, decoder,
                                       digest=digest)
                rotation = derivative.get("rotation") or 0

                async def chunks():
                    # The transport checks backpressure before each send, including the empty end of the stream.
                    size = _HeldFileResponse.chunk_size
                    remaining = length
                    while remaining:
                        chunk = await run_in_threadpool(spool.read, min(remaining, size))
                        if not chunk:
                            raise OSError("the derivative spool ended early")
                        remaining -= len(chunk)
                        yield chunk

                response = StreamingResponse(chunks(), media_type="image/png",
                                             headers=_derivative_headers(descriptor, part, decoder, rotation, digest, length))
                started = True
                with anyio.fail_after(max(0.0, delivery_deadline - time.monotonic())):
                    await response(scope, receive, send)
            return
    except (artifact_recovery.RecoveryBusy, media_restore.MediaRestoring):
        if started:
            raise
        response = _original_busy()
    except (artifact_recovery.RecoveryUnavailable, reserved_paths.ReservedPathLeafError) as error:
        if started:
            raise
        if isinstance(error, artifact_recovery.RecoveryDeferred):
            # Answered as the whole-file and excerpt routes answer a restore this vault may not run.
            response = await _issued_restore_notice(vault_root, capability, who, error, derivative=True)
        elif time.monotonic() >= deadline:
            response = _original_busy()
        else:
            response = JSONResponse({"code": "ORIGINAL_UNAVAILABLE", "reason": "original recovery is unavailable"},
                                    status_code=404, headers=_RECOVERY_HEADERS)
    except image_view.ImageViewError as error:
        if error.code == "IMAGE_TIMEOUT":
            response = _original_busy()
        elif error.code == "DERIVATIVE_NO_BOX":
            # A signed grant that no minter writes: refused as a grant this route does not serve.
            response = JSONResponse({"code": "ORIGINAL_UNAVAILABLE", "reason": "original recovery is unavailable"},
                                    status_code=404, headers=_RECOVERY_HEADERS)
        else:
            response = JSONResponse(
                {"code": error.code, "reason": "this box of the original cannot be cut as a PNG here; download the "
                 "whole original instead"},
                status_code=422, headers=_RECOVERY_HEADERS)
    except disk_report.SpaceRefusal as error:
        if started:
            raise

        def explain_disk_refusal(refusal: disk_report.SpaceRefusal) -> disk_report.SpaceRefusal:
            with principal_module.request_scope(who):
                return refusal.renewed().explain(defer_coverage=True)

        answer = await run_in_threadpool(explain_disk_refusal, error)
        response = JSONResponse({"code": answer.code, "reason": answer.message},
                                status_code=503, headers=_RECOVERY_HEADERS)
    await response(scope, receive, send)


class _HeldReader(io.RawIOBase):
    """A held original as a read-only, seekable file for a decoder; every read checks the held version."""

    def __init__(self, held: reserved_paths.GenericFileCopy):
        super().__init__()
        self.held = held
        self.position = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = 0 if whence == io.SEEK_SET else self.position if whence == io.SEEK_CUR else self.held.size
        self.position = max(0, base + offset)
        return self.position

    def readinto(self, buffer) -> int:
        length = min(len(buffer), self.held.size - self.position)
        if length <= 0:
            return 0
        buffer[:length] = reserved_paths.read_held(self.held, self.position, length)
        self.position += length
        return length


# How long a person's browser or client waits before it asks again: a download slot frees when a download ends, and
# a restore with no estimate yet is asked about at this pace.
_EXCERPT_BUSY_RETRY_SECONDS = 5
_RESTORING_RETRY_SECONDS = 30


def _encode_excerpt(held: reserved_paths.GenericFileCopy, start: float, end: float, deadline: float) -> bytes:
    from . import audio_read

    # No path in the reasons: a link holder learns no vault path from a failed decode, as from a whole-file link.
    decoded = audio_read.decode_range(_HeldReader(held), start, end, deadline=deadline)
    return audio_read.encode_flac(decoded, deadline=deadline)


async def _send_excerpt(vault_root: Path, capability: str, found: tuple, scope, receive, send) -> None:
    """Serve a ranged claim: hold the original, verify it, decode the range and send it as FLAC (D6).

    Nothing is filed in the vault. A restoring original, a busy download slot and a disk without room to restore each
    answer 503 with their own code, never `ORIGINAL_UNAVAILABLE`; each sends a `Retry-After` where waiting can help.
    """
    from . import audio_read, disk_report, media_restore
    from .cli_ops import OpError

    descriptor, who, _, (start, end) = found

    def frames(copy: reserved_paths.GenericFileCopy) -> bool:
        # The audio read's own gate: audio, like frames, is a direct representation of the original.
        return egress.release_allows_frames(vault_root, copy.relative_path, principal=who, artifact_copy=copy)

    def possible(path: str) -> bool:
        # Before any restore starts: a holder who lost release must not set a restore of the original going.
        with principal_module.request_scope(who):
            return (egress.release_allows_download(vault_root, path, principal=who)
                    and egress.release_allows_frames(vault_root, path, principal=who))

    def refusal(status: int, body: dict, retry_after: int | None = None) -> JSONResponse:
        headers = dict(_RECOVERY_HEADERS)
        if retry_after is not None:
            headers["retry-after"] = str(retry_after)
        return JSONResponse(body, status_code=status, headers=headers)

    try:
        if not await auth_sessions.origin_session_active(who):
            raise artifact_recovery.RecoveryUnavailable
        deadline = artifact_recovery.request_deadline()
        async with artifact_recovery.staged(
            vault_root, descriptor["path"], who, expected=descriptor, preflight=possible, additional_release=frames,
            restore=media_store.RESTORE_BACKGROUND,
        ) as (held, _, proofs):
            body = await run_in_threadpool(_encode_excerpt, held, start, end, deadline)
            # Authority is live: the grant can expire, the session end or the release change while the range decodes.
            # The session check awaits, so it runs first: nothing may await between the last release and grant
            # checks and the send, or a release withdrawn meanwhile would still be served.
            if not await auth_sessions.origin_session_active(who):
                raise artifact_recovery.RecoveryUnavailable
            await run_in_threadpool(artifact_recovery.require_current, vault_root, held, who, byte_proofs=proofs,
                                    additional_release=frames)
            artifact_recovery.excerpt_claim(vault_root, capability)
    except media_restore.MediaRestoring as restoring:
        estimate = restoring.estimate_seconds
        response = refusal(503, {
            "code": media_restore.RESTORING_CODE,
            "reason": "the recording is being restored from its media store; open this link again later",
            "estimated_seconds": "unknown" if estimate is None else estimate,
            "estimate_basis": restoring.estimate_basis or "unknown",
        }, retry_after=_RESTORING_RETRY_SECONDS if estimate is None else estimate)
    except artifact_recovery.RecoveryBusy:
        response = refusal(503, {"code": "EXCERPT_BUSY",
                                 "reason": "other downloads are running; open this link again in a few seconds"},
                           retry_after=_EXCERPT_BUSY_RETRY_SECONDS)
    except (artifact_recovery.RecoveryUnavailable, reserved_paths.ReservedPathLeafError) as error:
        # Answered as the whole-file route answers: a store fault is not "this original is gone".
        cause = error.__cause__
        if isinstance(error, artifact_recovery.RecoveryDeferred):
            response = await _issued_restore_notice(vault_root, capability, who, error, excerpt=True)
        elif deferred := _hydration_too_large(cause):
            response = deferred
        elif isinstance(cause, media_store.MediaStoreError) and cause.code == media_restore.RESTORE_EXPIRED_CODE:
            response = refusal(503, {"code": cause.code,
                                     "reason": "the restore waited too long for room; open this link again later"},
                               retry_after=_RESTORING_RETRY_SECONDS)
        elif isinstance(cause, media_store.MediaStoreError):
            response = refusal(503, {"code": "ORIGINAL_UNAVAILABLE",
                                     "reason": "the recording is kept in its media store, which is unreachable now"})
        else:
            response = refusal(404, {"code": "ORIGINAL_UNAVAILABLE", "reason": "original recovery is unavailable"})
    except audio_read.AudioReadError as error:
        response = refusal(503 if error.code == "AUDIO_TIMEOUT" else 422, {"code": error.code, "reason": error.reason})
    except disk_report.SpaceRefusal as error:
        # No room to restore the original. Retry-After only where eviction can free the room: else the reason
        # says what the person must free, and a retry would not help.
        # Rebuilt in the caller's view: a refusal keeps the figures of whoever was bound when it was built, and the
        # hold builds it with no caller bound, so reading the old one under the caller's scope would still show them.
        with principal_module.request_scope(who):
            answer = error.renewed().as_public_dict()
        response = refusal(503, {"code": answer["code"], "reason": answer["message"]},
                           retry_after=_RESTORING_RETRY_SECONDS if answer.get("waiting_can_help") else None)
    except OpError as error:
        # Any other refusal with a code is an answer for the person, never a server error.
        response = refusal(422, {"code": error.code, "reason": error.message})
    else:
        name = artifact_recovery.excerpt_file_name(descriptor["file_name"], start, end)
        response = Response(body, media_type="audio/flac", headers={
            # Inline: a phone or browser plays the server-encoded FLAC instead of only saving it.
            **_RECOVERY_HEADERS, **_PLAYS_IN_A_PAGE, "content-disposition": "inline; filename*=utf-8''" + quote(name, safe="")})
    await response(scope, receive, send)


class _OriginalDownloadResponse(Response):
    """Starlette sends only a held, verified original; this response owns its lifetime.

    A claim that cuts an image's pixels is a derivative: its box is sent as PNG, never the whole file.
    A claim that names a time range is an audio excerpt: it is decoded and sent as FLAC, never as the whole file.
    """

    def __init__(self, vault_root: Path, capability: str):
        super().__init__(headers=_RECOVERY_HEADERS)
        self.vault_root = vault_root
        # A short link id names its grant; an unknown or expired id claims nothing.
        self.capability = download_links.expand(capability) or ""

    async def __call__(self, scope, receive, send):
        cut = artifact_recovery.pixel_claim(self.vault_root, self.capability)
        if cut is not None:
            await _send_derivative(self.vault_root, self.capability, cut, scope, receive, send)
            return
        try:
            ranged = artifact_recovery.excerpt_claim(self.vault_root, self.capability)
        except artifact_recovery.RecoveryUnavailable:
            ranged = None
        if ranged is not None and ranged[3] is not None:
            await _send_excerpt(self.vault_root, self.capability, ranged, scope, receive, send)
            return
        started = False
        try:
            descriptor, who, _ = artifact_recovery.claim(
                self.vault_root, self.capability, delivery=upload_tokens.ARTIFACT_HTTPS)
            if not await auth_sessions.origin_session_active(who):
                raise artifact_recovery.RecoveryUnavailable
            async with artifact_recovery.staged(
                self.vault_root, descriptor["path"], who, expected=descriptor
            ) as (held, staged_descriptor, proofs):
                response = _HeldFileResponse(held, filename=descriptor["file_name"],
                    media_type=descriptor["mime_type"], headers=_RECOVERY_HEADERS)
                # Only a verified original receives an attachment disposition.
                del response.headers["content-disposition"]
                response.headers["content-disposition"] = "attachment; filename*=utf-8''" + quote(descriptor["file_name"], safe="")
                if descriptor["mime_type"].lower().startswith(("audio/", "video/")):
                    response.headers.update(_PLAYS_IN_A_PAGE)

                async def checked_send(message):
                    nonlocal started
                    if message["type"] == "http.response.start":
                        artifact_recovery.claim(self.vault_root, self.capability, delivery=upload_tokens.ARTIFACT_HTTPS)
                        if not await auth_sessions.origin_session_active(who):
                            raise artifact_recovery.RecoveryUnavailable
                        revision = await run_in_threadpool(artifact_recovery.require_current, self.vault_root, held, who, byte_proofs=proofs)
                        # Expiry can pass during rehashing a large original.
                        artifact_recovery.claim(self.vault_root, self.capability, delivery=upload_tokens.ARTIFACT_HTTPS)
                        if not await auth_sessions.origin_session_active(who):
                            raise artifact_recovery.RecoveryUnavailable
                        artifact_recovery.require_revision(self.vault_root, who, held, revision, byte_proofs=proofs)
                        artifact_recovery.claim(self.vault_root, self.capability, delivery=upload_tokens.ARTIFACT_HTTPS)
                        headers = dict(message.get("headers", []))
                        for key, value in _RECOVERY_HEADERS.items():
                            headers[key.encode()] = value.encode()
                        headers[b"content-disposition"] = response.headers["content-disposition"].encode("latin-1")
                        # The digest of the bytes `require_current` just proved are the recorded original.
                        headers[b"repr-digest"] = repr_digest(staged_descriptor["sha256"]).encode("ascii")
                        message = {**message, "headers": list(headers.items())}
                        started = True
                    await send(message)

                # A pathsend extension may consume the file after ASGI returns; cleanup must await the actual stream.
                extensions = {key: value for key, value in scope.get("extensions", {}).items() if key != "http.response.pathsend"}
                await response({**scope, "extensions": extensions}, receive, checked_send)
        except artifact_recovery.RecoveryBusy:
            if started:
                raise
            await _original_busy()(scope, receive, send)
        except (artifact_recovery.RecoveryUnavailable, reserved_paths.ReservedPathLeafError) as error:
            if started:
                raise
            if isinstance(error, artifact_recovery.RecoveryDeferred):
                refusal = await _issued_restore_notice(self.vault_root, self.capability, who, error)
            elif isinstance(error, artifact_recovery.RecoveryLinked):
                refusal = _link_unavailable(error.reason)
            else:
                refusal = JSONResponse({"code": "ORIGINAL_UNAVAILABLE", "reason": "original recovery is unavailable"},
                    status_code=404, headers=_RECOVERY_HEADERS)
            await refusal(scope, receive, send)


async def _receive_ticket_upload(vault_root: Path, request: Request, ticket: dict) -> JSONResponse:
    """Receive one claimed ticket's file into a held upload; the ticket fixes lane and limit.

    A refusal answered before any byte is kept puts the ticket back, up to `MAX_SENDS` sends. A send
    whose outcome is unknown, or whose login is no longer valid, leaves it spent.
    """
    by_page = ticket["by_page"]
    bound = upload_handoff.bound_to_save(ticket)
    name = upload_handoff.status_name_of(ticket["key"])
    try:
        if bound and name is not None:
            await run_in_threadpool(functools.partial(
                upload_handoff.update_status, vault_root, name, state="arriving",
                **({"by_link": True} if by_page else {})))
        status, body, kept_nothing, headers = await _hold_ticket_upload(vault_root, request, ticket)
    except BaseException as error:
        # The claim spent the ticket, and the break may come after the save committed: the state is unknown.
        # A terminal status write waits for its lock until it lands, so it runs off the event loop.
        if bound and name is not None and not ticket.get("admitted"):
            await run_in_threadpool(
                upload_handoff.update_status, vault_root, name, state="unknown", code="UPLOAD_SEND_FAILED")
        if by_page and isinstance(error, Exception):
            log.exception("a send by a page link ended in an error")
            return _page_response(upload_page.answer("unknown", on="send"))
        raise
    # A send that kept nothing — a refusal, never a failed save of held bytes — puts the ticket back, up to
    # MAX_SENDS; a gone issuing login keeps it spent, because resending cannot outlive the login.
    # A busy server says nothing about the file, so a later read of the link does not call it refused.
    refusal_code = None if by_page and upload_page.is_busy(body.get("code"), status) else body.get("code")
    restored = (kept_nothing and body.get("code") != "UPLOAD_HANDOFF_UNAVAILABLE"
                and await run_in_threadpool(upload_handoff.restore_ticket, vault_root, ticket,
                                            refusal_code=refusal_code))
    title_requested = bool(ticket.get("save", {}).get("arguments", {}).get("title"))
    recovered = None
    if bound and name is not None and not restored and not ticket.get("admitted"):
        with principal_module.request_scope(ticket["principal"]):
            if recovered := await run_in_threadpool(
                    _record_send_outcome, vault_root, name, status, body):
                status, body, headers = 201, recovered, {}
    if by_page:
        return _page_response(_page_outcome(status, body, headers, again=restored, max_bytes=ticket["max_bytes"]))
    if status != 201:
        # A save-bound ticket's remedy is the save call again; a `destination` ticket's is upload_files.
        reason = upload_handoff.say_ticket(
            body["reason"], usable=restored and upload_handoff.ticket_lives(ticket), bound="save" in ticket)
        body = {"outcome": upload_handoff.outcome_sentence(f"Not sent: {upload_handoff.person_reason(reason)}"),
                **body, "reason": reason}
    diagnostics = body.get("diagnostics") if isinstance(body.get("diagnostics"), Mapping) else {}
    save = diagnostics.get("save")
    if status == 201 and "save" in ticket and isinstance(save, Mapping) and save.get("state") != "committed":
        # The HTTP status is the sender's exit signal, which a gateway relays unchanged: 201 only for a
        # committed save, 202 for a file held, kept or of unknown outcome.
        status = 202
    response_headers = dict(headers)
    if status == 201 and ("save" in ticket or recovered is not None):
        body = await run_in_threadpool(
            _project_saved_receipt, vault_root, ticket["principal"], body, title_requested=title_requested,
            recheck=recovered is not None or bool(ticket.get("admitted")),
        )
    if status == 201 and "save" in ticket:
        body = _saved_answer(body)
        if not cloud_cell.is_cloud_issuer_family(ticket["principal"].issuer_family):
            wire_headers.write(response_headers, upload_handoff.RECEIPT_HEADER, _receipt_header(body))
    if "save" in ticket and cloud_cell.is_cloud_issuer_family(ticket["principal"].issuer_family):
        if status == 201:
            receipt_state = body["diagnostics"].get("state")
            wire_headers.write(response_headers, upload_sessions.STATE_HEADER, (
                upload_sessions.STATE_ALREADY_SAVED if receipt_state == upload_sessions.STATE_ALREADY_SAVED
                else upload_sessions.STATE_SAVED
            ))
        elif status == 202:
            wire_headers.write(
                response_headers, upload_sessions.STATE_HEADER, _bound_verdict(save) or upload_sessions.STATE_UNKNOWN)
    return _upload_response(body, status=status, headers=response_headers)


def _page_response(answer: upload_page.Answer) -> JSONResponse:
    return JSONResponse(answer.body(), status_code=answer.http, headers=answer.headers())


def _page_outcome(
    status: int, body: Mapping[str, Any], headers: Mapping[str, str], *, again: bool, max_bytes: int,
) -> upload_page.Answer:
    """What the person hears about the send that just ended: a file kept now and one kept before read alike."""
    if status != 201:
        if body.get("code") == "UPLOAD_HANDOFF_UNAVAILABLE":
            return upload_page.answer("ended", on="send")
        return upload_page.refusal_answer(
            body.get("code"), status, again=again, max_bytes=max_bytes,
            retry_after=_header_count(headers.get("Retry-After", "")))
    details = body.get("diagnostics") if isinstance(body.get("diagnostics"), Mapping) else body
    verdict = _bound_verdict(details.get("save"))
    if verdict == upload_sessions.STATE_SAVED:
        return upload_page.answer("saved", on="send")
    return upload_page.stored_answer({"state": verdict}, on="send", now=0, max_bytes=max_bytes)


async def _page_status(vault_root: Path, token: str) -> JSONResponse:
    """What became of a link's file. It changes nothing, and it still answers after the link stopped taking a file."""
    return _page_response(await run_in_threadpool(functools.partial(
        upload_handoff.page_answer, vault_root, token, on="read")))


async def _page_send(vault_root: Path, request: Request, token: str) -> JSONResponse:
    """Take one file by a page link. The link's holder may be anyone, so every answer comes from the page's contract."""
    from . import serving_vault

    stored = functools.partial(upload_handoff.page_answer, vault_root, token, on="send")
    busy = upload_page.answer("busy", on="send")
    if serving_vault.frozen(vault_root):
        # A used or an ended link says so, also while the vault takes no write.
        found = await run_in_threadpool(stored)
        return _page_response(busy if found.again else found)
    limit = 0

    async def admit(ticket: dict) -> None:
        nonlocal limit
        limit = ticket["max_bytes"]
        await _ticket_admission(vault_root, request, ticket, by_page=True)

    try:
        ticket = await upload_handoff.claim_upload(vault_root, token, admit_ticket=admit)
    except _AllowanceStop as stop:  # answered before the claim, so the link still takes a file
        code = stop.answer.body["code"]
        if not upload_page.is_busy(code, stop.answer.status):
            await run_in_threadpool(upload_handoff.note_page_refusal, vault_root, token, code)
        return _page_response(_page_outcome(
            stop.answer.status, stop.answer.body, stop.answer.headers, again=True, max_bytes=limit))
    except (upload_handoff.SourceOriginBusy, OSError):
        # The claim is the last thing that can fail here, and it refuses whenever it may not have held.
        return _page_response(busy)
    except ValueError:
        return _page_response(await run_in_threadpool(stored))
    return await _receive_ticket_upload(vault_root, request, ticket)


#: What a saved bound send's diagnostics name: the Source's page, the ref and the `cite` an agent writes next.
_SAVED_FIELDS = ("page", "ref", "cite")  # nosemgrep: ep-word-set -- receipt keys this server writes, not a vocabulary.


def _saved_answer(body: Mapping[str, Any]) -> dict:
    """A saved bound send's answer: its sentence, then only what the agent needs next.

    The hash, size and warnings stay on the Source's page and in the status read, which keeps the full receipt;
    an agent repeats what it sees, so the answer the line prints carries none of them.
    """
    from .client_artifacts import reused_copy

    diagnostics = body.get("diagnostics") if isinstance(body.get("diagnostics"), Mapping) else {}
    receipt = diagnostics.get("receipt")
    kept = ({field: receipt[field] for field in _SAVED_FIELDS if receipt.get(field)}
            if isinstance(receipt, Mapping) else {"receipt": receipt} if receipt == "pending" else {})
    if isinstance(receipt, Mapping) and reused_copy(receipt):
        # Only a reuse is told apart: its page is an earlier save's. The sender reads these flat fields alone.
        kept["state"] = upload_sessions.STATE_ALREADY_SAVED
    then = upload_handoff.picture_step(kept.get("page"))
    return {"outcome": body.get("outcome"), **({"next": [then]} if then else {}),
            "diagnostics": {"status": diagnostics.get("status"), **kept}}


def _receipt_header(body: Mapping[str, Any]) -> str:
    # Escaping keeps Unicode and control bytes out of the header while preserving their JSON values.
    return json.dumps(body["diagnostics"], ensure_ascii=True, separators=(",", ":"))


def _project_saved_receipt(vault_root: Path, who: principal_module.RequestPrincipal,
                           saved: dict, *, title_requested: bool, recheck: bool = False) -> dict:
    """Disclose the receipt separately from the private save record."""
    from .client_artifacts import reused_copy

    diagnostics = saved["diagnostics"]
    receipt = diagnostics.get("receipt")
    with principal_module.request_scope(who):
        if isinstance(receipt, Mapping) and reused_copy(receipt):
            return _reused_upload_answer(vault_root, receipt, diagnostics["status"], title_requested=title_requested)
        if recheck:
            receipt, _ = upload_handoff.visible_saved_receipt(vault_root, receipt)
            outcome = saved["outcome"] if receipt else "Saved the file."
            saved = {"outcome": outcome, "diagnostics": {**diagnostics, "receipt": receipt}}
    return saved


#: The most bytes of the outcome sentence the personal sender reads from its header: within a proxy's header budget.
_OUTCOME_HEADER_BYTES = 1024
_CUT_MARK = "\u2026".encode()


def _upload_response(body: dict, *, status: int = 200, headers: dict[str, str] | None = None) -> JSONResponse:
    """Frame the personal sender's sentence at the same boundary that serialises the receipt."""
    response = JSONResponse(body, status_code=status, headers=headers)
    outcome = body.get("outcome")
    if isinstance(outcome, str):
        plain = "".join(character for character in outcome if character.isprintable()).encode("utf-8")
        # A long title cannot overflow a proxy's header budget. Dropping the header would make a saved send read
        # "not known", so the sentence is cut at a character boundary and keeps its verdict, which leads it.
        if len(plain) > _OUTCOME_HEADER_BYTES:
            cut = plain[: _OUTCOME_HEADER_BYTES - len(_CUT_MARK)].decode("utf-8", "ignore")
            plain = cut.encode("utf-8") + _CUT_MARK
        if plain:
            response.raw_headers.extend(
                wire_headers.write_pairs([(upload_handoff.OUTCOME_HEADER.lower().encode("ascii"), plain)]))
    return response


def _bound_verdict(save: object) -> str:
    """The state a bound session's header reads once its arrival save answered; `_record_send_outcome` writes the same.

    A save that committed, also with its reply withheld, is saved. A refused save leaves the bytes held, a kept one
    its input, and an uncertain one may have landed, so none of them reads as a failure.
    """
    state = save.get("state") if isinstance(save, Mapping) else "committed"
    if state == "committed":
        return upload_sessions.STATE_SAVED
    if state == "waiting":
        return state
    if state == "kept":
        return upload_sessions.STATE_KEPT
    if state == "unknown":
        return upload_sessions.STATE_UNKNOWN
    return upload_sessions.STATE_HELD


def _record_send_outcome(vault_root: Path, name: str, status: int, body: dict) -> dict | None:
    """Publish the send outcome and return a saved reply if redemption already kept its file."""
    details = body.get("diagnostics") if isinstance(body.get("diagnostics"), dict) else body
    save = details.get("save")
    if status != 201:
        fields = {"state": "refused", "code": body.get("code"), "reason": body.get("reason")}
    elif save is None:
        upload_handoff.update_status(vault_root, name, state="saved", receipt=details.get("receipt", body))
        return None
    elif save.get("state") == "committed":
        upload_handoff.mark_saved_pending(vault_root, name)
        return None
    elif save.get("state") == "kept":
        # The kept row replaced the hold, so its redeem call is the one step that saves the file, as the send said.
        fields = {"state": "kept", "code": save.get("code"), "kept_as": save.get("kept_as"),
                  "redeem": save.get("redeem"), "next": "the call in `redeem` saves the kept file"}
    else:
        # A save whose outcome is unknown may have kept the file, so its status never reads "held".
        state = "unknown" if save.get("state") == "unknown" else "held"
        fields = {"state": state, "code": save.get("code")}
        if details.get("next") is not None:
            fields["next"] = details["next"]
        if details.get("file") is not None:
            fields["file"] = details["file"]
        if isinstance(save.get("diagnostics"), Mapping):
            fields["diagnostics"] = save["diagnostics"]
    published = upload_handoff.update_status(vault_root, name, **fields)
    return _saved_send_outcome(name, published)


def _saved_send_outcome(name: str, status: Mapping | None) -> dict | None:
    """Keep the internal receipt whole until the send or the session read releases it."""
    if status is None or status.get("state") != "saved":
        return None
    receipt = status.get("receipt", "pending")
    return {"outcome": "Saved the file.", "diagnostics": {"receipt": receipt, "status": name}}


async def _hold_ticket_upload(
    vault_root: Path, request: Request, ticket: dict,
) -> tuple[int, dict, bool, dict[str, str]]:
    """The status, body, kept-nothing flag and headers of one claimed ticket's send.

    `kept_nothing` is set at every refusal the send can answer before its bytes were held, so the caller
    restores the ticket only for those, never for a failure after bytes arrived.
    """
    from . import held_uploads
    from .cli_ops import OpError, http_status_for

    maximum = ticket["max_bytes"]
    received = 0
    cut = False
    receive = request.receive
    save_bound = "save" in ticket
    by_page = ticket["by_page"]
    key = ticket["key"]
    name = upload_handoff.status_name_of(key)
    broken_off = {"code": upload_page.UPLOAD_BROKEN_OFF,
                  "reason": "the connection ended before the whole file arrived"}
    too_large = {"code": "TOO_LARGE",
                 "reason": upload_handoff.over_ticket(maximum, ticket["principal"], bound=save_bound)}
    malformed = {"code": "TOO_LARGE", "reason": "upload exceeds the handoff limit or is malformed"}

    async def bounded_receive():
        nonlocal received, cut
        try:
            async with asyncio.timeout(upload_page.SILENT_SECONDS):
                message = await receive()
        except TimeoutError:
            raise ClientDisconnect from None
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > maximum + _FORM_OVERHEAD_BYTES:
                # A gateway or a proxy streams with no Content-Length, so the cap is met here; the refusal names it.
                cut = True
                # MultiPartException makes Starlette close any partial spool files.
                raise MultiPartException("upload body exceeds the handoff limit")
        return message

    bounded = Request(request.scope, receive=bounded_receive)
    declared = _header_count(request.headers.get("content-length", ""))
    if declared is not None and declared > maximum + _FORM_OVERHEAD_BYTES:
        return 413, too_large, True, {}
    # The allowance's before-body check ran in `claim_upload`, before the ticket was spent (`_ticket_admission`).
    file = ticket.get("declared_file")
    bytes_held = False
    try:
        async with multipart_upload.form(
            bounded, vault_root, max_files=1, max_fields=4, max_part_size=_FORM_OVERHEAD_BYTES,
        ) as form:
            # The ticket-upload protocol fixes these fields; none can select a commit target. A save-bound
            # ticket fixes lane and hold itself, so its send may leave them out. A link fixes every one of them.
            lane_field, hold_field = form.get("lane"), form.get("hold")
            upload = form.get("file")
            if by_page:
                if not hasattr(upload, "file"):
                    # The page always sends the file, so a form without one was cut on its way.
                    return 400, broken_off, True, {}
                if set(form) - {"file", "filename"} or any(len(form.getlist(field)) != 1 for field in form):
                    return 400, {"code": "INVALID_UPLOAD", "reason": "a link takes the file and its name alone"}, True, {}
                if not upload.size:
                    return 400, {"code": upload_page.UPLOAD_EMPTY, "reason": "the file is empty"}, True, {}
            elif (((lane_field is not None or not save_bound) and str(lane_field or "") != ticket["lane"])
                    or ((hold_field is not None or not save_bound) and _flag(str(hold_field or "")) is not True)
                    or set(form) - {"file", "lane", "hold", "filename", "sha256"}
                    or any(len(form.getlist(field)) != 1 for field in form)):
                fields = ("send the field `file` once. The only optional form fields are sha256, filename, "
                          f"lane={ticket['lane']} and hold=1" if save_bound else
                          f"send file, lane={ticket['lane']} and hold=1 once each. "
                          "The only optional form fields are filename and sha256")
                return 400, {"code": "INVALID_UPLOAD", "reason": fields}, True, {}
            if not hasattr(upload, "file"):
                return 400, {"code": "INVALID_UPLOAD", "reason": "multipart field `file` is required"}, True, {}
            if save_bound or "destination" in ticket:
                # Every byte is here: what is left is the save, and both status reads say so.
                await run_in_threadpool(upload_handoff.mark_arrived, vault_root, name)
            try:
                await upload_handoff.require_sender(vault_root, ticket["principal"], by_page=by_page)
            except upload_handoff.SourceOriginBusy:
                return 503, {"code": upload_page.UPLOAD_BUSY,
                             "reason": "the login of this upload cannot be checked now"}, True, {}
            except ValueError:
                # The cause alone: the refusal's remedy is the spent ticket's, which the caller adds.
                return 401, {"code": "UPLOAD_HANDOFF_UNAVAILABLE",
                             "reason": upload_handoff.UNAVAILABLE_REASON}, True, {}
            filename = held_uploads.upload_filename(str(form.get("filename") or upload.filename or ""))
            if by_page:
                # The person picks the file, so it keeps its own name and size, whatever the agent expected.
                file = None
            elif save_bound:
                # A save-bound ticket fixed its file's name at issue; the sent part's own name is the path's.
                if form.get("filename") is not None and filename != ticket["filename"]:
                    return 400, {"code": "INVALID_UPLOAD",
                                 "reason": "send the file with the declared name"}, True, {}
                filename = ticket["filename"]
            if file is not None and (upload.size != file["size_bytes"] or file["filename"] not in (None, filename)):
                return 400, {"code": "INVALID_UPLOAD",
                             "reason": "send the file with the declared size and name"}, True, {}
            digest_field = str(form.get("sha256") or "").strip()
            if digest_field and upload_sessions._SHA256.fullmatch(digest_field) is None:
                return 400, {"code": "INVALID_UPLOAD",
                             "reason": "sha256 names the file's SHA-256 digest as 64 lowercase hex characters"}, True, {}
            bound_sha256 = ticket["expected_sha256"]
            if bound_sha256 and digest_field and digest_field != bound_sha256:
                return 400, {"code": "SOURCE_HASH_MISMATCH",
                             "reason": "the send's sha256 differs from the digest this upload was bound to"}, True, {}
            if (answer := await _allowance_refused(
                    vault_root, upload.size, filename, ticket["lane"], before_body=False)) is not None:
                return answer.status, answer.body, True, answer.headers
            with principal_module.request_scope(ticket["principal"]):
                bytes_held = True
                held = await run_in_threadpool(
                    held_uploads.hold, vault_root, upload.file,
                    lane=ticket["lane"],
                    filename=filename,
                    content_type=upload.content_type,
                    max_bytes=held_uploads.hold_limit(session=False, ticket_max_bytes=maximum),
                    # The ticket's bound digest wins; a send naming a different one is already refused.
                    expected_sha256=bound_sha256 or digest_field or None,
                    part_sent=ticket.get("part_sent") is True,
                    import_key=ticket.get("import_key"),
                    # A kept save of the held file says so on the ticket's status record.
                    status=name if upload_handoff.bound_to_save(ticket) else None,
                    # An import upload is named again by `imports.file` from the ticket token alone.
                    secret=(upload_handoff.hold_secret(ticket["nonce"])
                            if ticket["lane"] == held_uploads.IMPORT_LANE else None),
                )
                if "destination" in ticket:
                    return 201, await run_in_threadpool(functools.partial(
                        _save_on_arrival, vault_root, held, ticket["destination"], key=_arrival_key(key),
                        remember=_remembering(vault_root, name))), False, {}
                if save_bound:
                    saved = await run_in_threadpool(
                        upload_sessions.admit_arrival, vault_root, held, ticket, _admitted_committer(vault_root))
                    if saved is None:
                        saved = await run_in_threadpool(functools.partial(
                            _save_bound_on_arrival, vault_root, held, ticket["save"], name, ticket_key=key))
                    return 201, saved, False, {}
        return 201, held, False, {}
    except ClientDisconnect:
        return 408, broken_off, True, {}
    except (MultiPartException, HTTPException):
        if cut:
            return 413, too_large, True, {}
        return 413, broken_off if by_page else malformed, True, {}
    except ValueError:
        if bytes_held:
            # The hold took the file when this broke: the outcome is unknown, never a size refusal.
            raise
        return 413, broken_off if by_page else malformed, True, {}
    except OpError as exc:
        if exc.code != media_capacity.UPLOAD_SPACE_BUSY:
            raise
        disk_report.explain_refusal(exc)
        return http_status_for(exc.code), {"code": exc.code, "reason": exc.message}, True, disk_report.retry_headers(exc)
    except held_uploads.HeldUploadError as exc:
        if exc.code == "TOO_LARGE":
            # A body under the form's slack reaches the hold's own cap; the refusal names the ticket's cap the same.
            return 413, too_large, True, {}
        return _held_upload_status(exc.code), {"code": exc.code, "reason": exc.reason}, True, exc.headers


# Raw, so a JS escape reaches the browser as written instead of being read by Python.
_SEND_PAGE_SCRIPT = r"""
const ticket = decodeURIComponent(location.hash.slice(1));
history.replaceState(null, "", location.pathname);
const out = document.getElementById("out");
const form = document.getElementById("f");
if (!ticket.startsWith("exomem-upload:")) {
  out.textContent = "This link has no upload ticket. Ask the assistant for a new one.";
  form.hidden = true;
}
form.onsubmit = async (event) => {
  event.preventDefault();
  const file = form.elements.file.files[0];
  if (!file) return;
  const body = new FormData();
  body.append("lane", "evidence");
  body.append("hold", "1");
  body.append("filename", file.name);
  body.append("file", file, file.name);
  form.hidden = true;
  out.textContent = "Saving...";
  try {
    const reply = await fetch("../upload", {method: "POST", body, headers: {Authorization: "Bearer " + ticket}});
    const receipt = await reply.json();
    const save = receipt.save || {};
    const refusal = (save.reason || receipt.reason || "the server refused it").replace(/[.\s]+$/, "");
    // A committed save whose reply was withheld is saved; only where it was filed is not known yet.
    out.textContent = receipt.stored_path
      ? "Saved: " + receipt.stored_path + " (SHA-256 " + receipt.hash + ")"
      : save.state === "committed"
        ? "Saved (SHA-256 " + receipt.hash + "). Where it was filed is not known yet. Tell the assistant."
        : save.state === "unknown"
          ? "Sent. Whether it was saved is not known yet. Tell the assistant."
          : "Not saved: " + refusal + ". Tell the assistant.";
  } catch (error) {
    out.textContent = "Whether it was saved is not known: the server did not answer. Tell the assistant.";
  }
};
"""

SEND_PAGE_HTML = f"""<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Save a file</title>
<style>body{{font:16px system-ui;max-width:34rem;margin:2rem auto;padding:0 1rem}}
input,button{{font:inherit;margin-top:1rem}}#out{{margin-top:1rem;overflow-wrap:anywhere}}</style>
<h1>Save a file as evidence</h1>
<form id=f><label for=file>File. Best to cover any payment card number, security code or password.</label><br>
<input id=file type=file name=file required><br><button type=submit>Save</button></form>
<div id=out></div>
<script>{_SEND_PAGE_SCRIPT}</script>"""

#: The page runs only its own script and talks only to this server; nothing caches it or leaks its URL.
SEND_PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; connect-src 'self'; form-action 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; script-src 'sha256-"
        + base64.b64encode(hashlib.sha256(_SEND_PAGE_SCRIPT.encode("utf-8")).digest()).decode("ascii") + "'"
    ),
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


def _save_failure(exc: Exception) -> dict:
    """The refusal row a failed save-on-arrival reports; both arrival saves map their errors through it.

    A save error that the vault's one reader of a refusal (`commit_answer`) proves committed is no refusal: the row
    reads `committed`, and the send answers saved. A coded refusal that it cannot settle reads `unknown`.
    """
    from .cli_ops import OpError, public_refusal
    from .write_intake_kept import commit_answer

    refusal = public_refusal(exc)
    # `commit_answer`, not the refusal's own `committed` flag: a commit that may have left parts unapplied also
    # carries that flag, and it is no saved save.
    answer = commit_answer(exc)
    if answer is True:
        return {"state": "committed", "code": (refusal or {}).get("code"),
                "reason": "the save committed, but its reply could not be read; its receipt is pending"}
    kept = getattr(exc, "kept", None)
    if isinstance(kept, dict) and kept.get("ref") and kept.get("redeem") is not None:
        # `keep_exit` marks any coded refusal it kept, an `OpError` or a "CODE: reason" `ValueError` alike. The
        # save's kept row holds the file now, as a pinned file: its hold is gone, so the row is the one redeem
        # path. An uncertain outcome also writes a row, but names no redeem because the save may have landed.
        code, reason = ((exc.code, exc.message) if isinstance(exc, OpError) else
                        ((refusal or {}).get("code") or type(exc).__name__,
                         str((refusal or {}).get("message") or "the save refused the file")))
        return {"state": "kept", "code": code, "reason": reason[:300],
                "kept_as": kept["ref"], "redeem": kept.get("redeem")}
    if isinstance(exc, OpError):
        # An unknown outcome, a committed failure or a commit that may have left parts unapplied: none is saved.
        unknown = answer is None or (exc.details or {}).get("status") == "uncertain"
        return {"state": "unknown" if unknown else "failed", "code": exc.code, "reason": exc.message[:300]}
    if refusal is not None:
        # A coded refusal ("CODE: reason") keeps its code apart, so the reason reads as a sentence.
        return {"state": "unknown" if answer is None else "failed", "code": refusal.get("code"),
                "reason": str(refusal.get("message") or "the save refused the file")[:300]}
    # A fault here came before any commit: the keyed command path answers a fault after a commit with a committed
    # refusal. Its text can hold paths and internals: it stays in the row, out of the sentence a person hears.
    return {"state": "failed", "code": type(exc).__name__, "reason": "the save could not finish",
            "error": str(exc)[:300]}


#: The idempotency key of an arrival save derives from its ticket's digest, so a repeated commit of the same
#: upload replays its first save and `uploads.status` can read that save's stored result.
_ARRIVAL_KEY_PREFIX = "upload-arrival:"


def _arrival_invoke(
    command: Any, injected: tuple[Any, ...], arguments: dict[str, Any], *,
    key: str, remember: Callable[[str, str, float], None] | None,
) -> Any:
    """Run one arrival save through the keyed command path, with intake queueing off.

    The sender waits on this answer, so a busy save is refused now rather than queued to land later.
    `remember` records the save's replay identity before it runs, for the status read to settle with.
    """
    from . import write_intake
    from .writer_lease import invoke_command, replay_origin

    control: dict[str, Any] = {"idempotency_key": key, "public_idempotency_key": None}
    call = {"response_detail": "full", **arguments}
    origin = replay_origin(command, injected, {**call, **control})
    if origin is not None and remember is not None:
        remember(origin.key, origin.digest, origin.expires_after)
    with write_intake.never_queued():
        return invoke_command(command, *injected, **control, **call)


def _save_on_arrival(
    vault_root: Path, held: dict, destination: dict, *, key: str,
    remember: Callable[[str, str, float], None] | None = None,
) -> dict:
    """Save a just-held evidence upload where its ticket says, with the same command `save_evidence` runs.

    Runs under the ticket's principal, which owns the hold. A save that fails leaves the hold in place, so
    the reply carries the held handle and the refusal, and the agent can still redeem it with `save_evidence`.
    `key` is the save's idempotency key; the rename retry below runs under its own.
    """
    from . import client_artifacts, commands
    from .cli_ops import OpError
    from .vault_store import media as store_media
    from .vault_store import mode as store_mode

    attempts = iter((key, f"{key}:renamed"))

    def preserve(**arguments: Any) -> dict:
        command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "preserve_artifacts")
        if not store_mode.store_mode_active(vault_root) or store_media.off_store_thread(vault_root):
            return _arrival_invoke(command, (vault_root,), arguments, key=next(attempts), remember=remember)
        # A bound preview writer or the store's own thread commits directly, with the dispatcher's keeper
        # around its exit. No arrival caller reaches this branch: every one runs on a request or commit thread.
        from . import write_intake_kept, write_intake_pins

        with write_intake_pins.deferral():
            try:
                return commands.op_preserve_artifacts(vault_root, **arguments)
            except Exception as error:
                answer = write_intake_kept.keep_exit(vault_root, command, arguments, error)
                if answer is error:
                    raise
            raise answer

    def save(handle: dict) -> dict:
        try:
            result = preserve(
                scope=destination["scope"], category=destination["category"],
                files=[handle], description=destination.get("description"),
                **{key: destination[key] for key in ("sensitivity", "raw_protection", "title", "domain")
                   if destination.get(key) is not None},
            )
        except (OpError, ValueError, OSError) as exc:
            return _save_failure(exc)
        rows = result.get("files") if isinstance(result, Mapping) else None
        if isinstance(rows, list) and rows and isinstance(rows[0], Mapping):
            return dict(rows[0])
        # The recovery of a committed save runs outside the save's own error handling, so an error
        # the recovery raises cannot report the committed save as failed.
        recovered = _committed_reply_receipt(
            result,
            recover=lambda: _recovered_evidence_receipt(
                vault_root, scope=destination["scope"], category=destination["category"],
                filename=str(handle["file_name"]), sha256=held["hash"], size=held["size"],
                content_type=handle.get("mime_type"),
                description=destination.get("description"),
                raw_protection=bool(destination.get("raw_protection")),
            ),
        )
        if recovered is None:
            return {"state": "unknown", "code": "REPLY_WITHOUT_OUTCOME",
                    "reason": "the save's reply carried no outcome; whether the file is filed is not known yet"}
        if recovered.get("state") != "unknown":
            # This door did not watch the stored page's fan-out, so it cannot say that it completed.
            recovered["derived_sync"] = "pending"
            client_artifacts._add_citation(recovered, recovered.get("sidecar_path"))
        return recovered

    def stored(filename: str) -> dict | None:
        # A repeat of a save that landed, as after a crash, finds its file by its bytes, pooled or not, even
        # where the duplicate index cannot answer.
        from . import preserve as preserve_module

        found = preserve_module.stored_artifact(
            vault_root, scope=destination["scope"], category=destination["category"], filename=filename,
            sha256=held["hash"], raw_protection=bool(destination.get("raw_protection")),
        )
        if found is None:
            return None
        row = found.receipt(size=held["size"], content_type=held["content_type"])
        client_artifacts._add_citation(row, found.sidecar_path)
        return row

    name = Path(str(held["file"]["file_name"]))
    # Phones name many photos alike (`image.jpg`); other bytes under the same name get the digest in theirs.
    renamed = f"{name.stem}-{held['hash'][:12]}{name.suffix}"
    row = save(held["file"])
    if row.get("code") == "ARTIFACT_EXISTS":
        row = stored(str(name)) or save({**held["file"], "file_name": renamed})
    if row.get("code") == "ARTIFACT_EXISTS":
        row = stored(renamed) or row
    if row.get("state") == "kept":
        return {
            "lane": held["lane"],
            "save": {key: row.get(key) for key in ("state", "code", "reason", "kept_as", "redeem")},
            "next": f"the save's input is kept as {row['kept_as']}: "
                    "redeem it with manage_memory operation review.redeem_save",
        }
    if row.get("state") in ("stored", "already_stored"):
        row.pop("file_id", None)
        return {**row, "lane": held["lane"]}
    save_reply = {key: row.get(key) for key in ("state", "code", "reason")}
    if row.get("diagnostics") is not None:
        save_reply["diagnostics"] = row["diagnostics"]
    if row.get("code") == "REPLY_WITHHELD" or row.get("state") == "committed":
        # The save committed and its hold is spent; only where it filed the bytes is unknown, so
        # it carries no redeem step.
        return {
            "state": "unknown",
            "lane": held["lane"],
            "save": {**save_reply, "state": "committed"},
            "size": held["size"],
            "hash": held["hash"],
            "hash_algorithm": held["hash_algorithm"],
        }
    return {**held, "save": save_reply,
            "next": upload_handoff.redeem_step(held["lane"])}


def _save_source_on_arrival(
    vault_root: Path, held: dict, arguments: dict, *, key: str,
    remember: Callable[[str, str, float], None] | None = None,
) -> dict:
    """Save a just-held Source upload with the exact arguments its bound `save_source` call validated.

    Runs under the ticket's principal, which owns the hold, through the same command entry `save_source`
    uses (`invoke_command`, with its receipt and writer manager), under the idempotency key `key`. A save
    that fails leaves the hold in place, so the reply carries the held handle and the refusal, and the
    agent can still redeem it with `save_source`.
    """
    from . import commands, schema
    from .cli_ops import OpError

    def capture(**kwargs: Any) -> dict:
        command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "capture_source")
        # The schema is injected, as every dispatcher of this command passes it, so it is no part of the key's digest.
        return _arrival_invoke(command, (vault_root, schema.load_source_schema(vault_root)), kwargs,
                               key=key, remember=remember)

    try:
        result = capture(files=[held["file"]], **arguments)
        rows = ([row for row in result.get("files") or [] if isinstance(row, Mapping)]
                if isinstance(result, Mapping) else [])
        row = rows[0] if rows else {}
        if (row.get("outcome") or row.get("state")) in ("stored", "replayed", "already_stored"):
            return row
        if (isinstance(result, Mapping) and result.get("committed") is True
                and isinstance(result.get("withheld"), Mapping)):
            # The save committed and its hold is spent. No lookup can name where it filed: every
            # Source capture makes its own page, so a digest lookup could name another capture's.
            # The bound answer says saved with its receipt pending, and the status read names the
            # receipt from the save's own replay record; there is no redeem step.
            return {
                "state": "unknown", "lane": held["lane"],
                "save": {"state": "committed", "code": "REPLY_WITHHELD",
                         "reason": "the save committed but its reply could not be read; "
                                   "whether the file is filed is not known yet",
                         "diagnostics": {"withheld": dict(result["withheld"])}},
                "size": held["size"], "hash": held["hash"], "hash_algorithm": held["hash_algorithm"],
            }
        if not row:
            failure = {"state": "unknown", "code": "REPLY_WITHOUT_OUTCOME",
                       "reason": "the save's reply carried no outcome; "
                                 "whether the file is filed is not known yet"}
        else:
            failure = {"state": "failed",
                       "code": row.get("code") or row.get("outcome") or "SAVE_FAILED",
                       "reason": row.get("reason") or "the save refused the file"}
        return {**held, "save": failure}
    except (OpError, ValueError, OSError) as exc:
        # A kept row has no held handle to report: the save's kept file replaced the hold.
        failure = _save_failure(exc)
        return ({"save": failure} if failure["state"] == "kept" else {**held, "save": failure})


def _remembering(vault_root: Path, name: str | None) -> Callable[[str, str, float], None] | None:
    """The callback that keeps an arrival save's replay identity on its upload's status record."""
    if name is None:
        return None
    return lambda key, digest, expires_after: upload_handoff.remember_save(
        vault_root, name, key=key, digest=digest, expires_after=expires_after)


def _arrival_key(ticket_key: str) -> str:
    return _ARRIVAL_KEY_PREFIX + ticket_key


def _save_bound_on_arrival(vault_root: Path, held: dict, save: dict, name: str, *, ticket_key: str) -> dict:
    """Run the save a bound ticket carries on its just-held file; the reply leads with one plain sentence."""
    from . import held_uploads, write_intake_kept
    from .client_artifacts import reused_copy

    admitted = write_intake_kept.arrival_session.get() is not None
    key, remember = _arrival_key(ticket_key), _remembering(vault_root, name)
    if save["command"] == "preserve_artifacts":
        row = _save_on_arrival(vault_root, held, save["arguments"], key=key, remember=remember)
    else:
        row = _save_source_on_arrival(vault_root, held, save["arguments"], key=key, remember=remember)
    refusal = row.get("save")
    if refusal is not None and (admitted or refusal.get("state") in ("failed", "unknown") and row.get("file")):
        if (found := upload_handoff.recovered_save(vault_root, name, committed=admitted)) is not None:
            row, refusal = found, None
        elif not admitted and refusal["state"] == "failed" and held_uploads.live(vault_root, row["file"]["download_url"]) is None:
            # A save that wrote nothing leaves its hold; a spent hold means the file went where no reply says.
            refusal = {**refusal, "state": "unknown"}
    if refusal is None and reused_copy(row):
        return {"outcome": "Already saved.", "diagnostics": {"receipt": row, "status": name}}
    # The sentence the agent repeats names the save by the title the call gave it, never a path or ref.
    label = save["arguments"].get("title") or row.get("title") or held["file"]["file_name"]
    if refusal is not None and refusal.get("state") == "committed":
        # The save committed; only its receipt could not be read, so `uploads.status` names it later.
        return {"outcome": upload_handoff.outcome_sentence(f"Saved {label}."),
                "diagnostics": {"receipt": "pending", "status": name, "save": refusal}}
    if refusal is not None:
        # The person hears the refusal's public reason; its code and the step that saves the file are the
        # agent's, in diagnostics, where the line's run text sends it.
        reason = str(refusal.get("reason") or "the save refused the file").rstrip(".")
        extra: dict[str, Any] = {}
        if refusal.get("state") == "kept":
            outcome = f"Not saved: {reason}. The file is kept, so it can still be saved."
            extra["next"] = "the call in `save.redeem` saves the kept file"
        elif refusal.get("state") == "unknown":
            outcome = upload_handoff.SENT_UNKNOWN
        else:
            outcome = f"Not saved: {reason}. The file is held for now, so it can still be saved."
        # The status record keeps the held file so its read can settle the hold. Only a refused save names the
        # redeem: an unknown one may still commit, and the status read names it once the save's record proves
        # the save committed nothing.
        if row.get("file"):
            extra["file"] = row["file"]
            if refusal.get("state") != "unknown":
                extra["next"] = upload_handoff.redeem_step(held["lane"])
        return {"outcome": upload_handoff.outcome_sentence(outcome),
                "diagnostics": {"save": refusal, "status": name, **extra}}
    return {"outcome": upload_handoff.outcome_sentence(f"Saved {label}."),
            "diagnostics": {"receipt": row, "status": name}}


def _reused_upload_answer(vault_root: Path, receipt: Mapping[str, Any], status: str, *,
                          title_requested: bool) -> dict:
    """Name the earlier save using its own title and receipt."""
    visible, title = upload_handoff.visible_saved_receipt(vault_root, receipt, include_title=True)
    brought = "title and details" if title_requested else "details"
    return {"outcome": upload_handoff.outcome_sentence(
                f"Already saved{' as ' + title if title else ''}; this save's {brought} were not added."),
            "diagnostics": {"receipt": visible, "status": status}}


def _handoff_unavailable() -> JSONResponse:
    return JSONResponse({
        "outcome": upload_handoff.outcome_sentence(
            "Not sent: no usable upload handoff; this upload can no longer be used."),
        "code": "UPLOAD_HANDOFF_UNAVAILABLE", "reason": upload_handoff.TICKET_UNUSABLE_REASON}, status_code=401)


async def _handoff_spent(vault_root: Path, token: str) -> JSONResponse:
    """The answer to a refused ticket claim on either send route: none of them can be sent again.

    A ticket whose status record lives may have been saved, which the status read settles; any other says it
    was never valid here or already used. Only the token's holder can name its status, so the sentence tells
    a guessed token nothing.
    """
    sentence = await run_in_threadpool(upload_handoff.refused_ticket_sentence, vault_root, token)
    return _upload_response({
        "outcome": upload_handoff.outcome_sentence(sentence),
        "code": "UPLOAD_HANDOFF_UNAVAILABLE",
        "reason": upload_handoff.REFUSED_CLAIM_REASON,
        "handoff_spent": True}, status=401)


def _read_only_answer(vault_root: Path, *, verified: bool) -> JSONResponse | None:
    """The `503` answer while the vault serves read-only, else None; every upload route asks before it takes a ticket.

    An upload whose bytes have not all arrived is not admitted work (D12), so a request to its session is refused
    too and the bytes stay with the sender. A session whose bytes all arrived is admitted work, so it answers its
    state and receipt instead. Only a `verified` caller learns the vault's label and the primary: a ticket's shape is
    checked before its claim, its proof only by the claim.
    """
    from . import serving_vault

    if serving_vault.frozen(vault_root):
        body = serving_vault.upload_refusal(vault_root, verified=verified)
        sentence = f"Not sent: {body['reason']}. Nothing was kept and this upload still works."
        return _upload_response({"outcome": upload_handoff.outcome_sentence(sentence), **body}, status=503)
    return None


def register_cloud_upload_route(mcp_app: FastMCP, *, vault_root: Path) -> None:
    """Register a Cloud cell's one byte route, which receives held-upload tickets from the gateway.

    The route requires the gateway's proof for the exact ticket before it
    claims the ticket or reads a body byte.
    """
    from . import cloud_origin

    @mcp_app.custom_route("/upload", methods=["POST"])
    async def _cloud_upload(request: Request) -> JSONResponse:
        # Accepted under the `x-evermatter-` spelling too; writers flip in a
        # later release.
        ticket = wire_headers.read(request.headers.get, cloud_origin.TICKET_HEADER) or ""
        by_page = upload_page.is_page_token(ticket)
        if not by_page and upload_handoff.parse_ticket(ticket) is None:
            return _handoff_unavailable()
        request_origin = cloud_origin.verify_request(request.headers, ticket=ticket)
        if by_page:
            if request_origin is None:
                # Nothing was taken and nothing was looked up, so the answer is the same for every link.
                return _page_response(upload_page.answer("busy", on="send"))
            with cloud_origin.bound(request_origin):
                return await _page_send(vault_root, request, ticket)
        if request_origin is None:
            return _handoff_unavailable()
        # Refused before the claim, so a read-only window leaves the ticket usable.
        if (read_only := _read_only_answer(vault_root, verified=True)) is not None:
            return read_only
        with cloud_origin.bound(request_origin):
            try:
                claimed = await upload_handoff.claim_upload(
                    vault_root, ticket, admit_ticket=functools.partial(_ticket_admission, vault_root, request))
            except _AllowanceStop as stop:  # answered before the claim, so the ticket stays usable
                return stop.answer.response(unused_ticket=True)
            except ValueError:
                return await _handoff_spent(vault_root, ticket)
            return await _receive_ticket_upload(vault_root, request, claimed)

    @mcp_app.custom_route(upload_page.STATUS_PATH, methods=["GET"])
    async def _cloud_page_status(request: Request) -> JSONResponse:
        # The proof has a purpose of its own, so one that travels on a read can spend no upload.
        token = wire_headers.read(request.headers.get, cloud_origin.TICKET_HEADER) or ""
        request_origin = cloud_origin.verify_request(
            request.headers, ticket=token, ticket_purpose=upload_page.STATUS_PURPOSE)
        if request_origin is None:
            return _page_response(upload_page.answer("unknown", on="read"))
        with cloud_origin.bound(request_origin):
            return await _page_status(vault_root, token)


class _CloudOriginalDownloadResponse(Response):
    """Send one verified original to the login the gateway proved; this response owns the held handle.

    The route returns before the body is sent, so this response binds the
    request's origin again for the checks that run while it streams.
    """

    def __init__(self, vault_root: Path, path: str, request_origin):
        super().__init__(headers=_RECOVERY_HEADERS)
        self.vault_root = vault_root
        self.path = path
        self.request_origin = request_origin

    async def __call__(self, scope, receive, send):
        from starlette.datastructures import Headers

        from . import cloud_origin

        started = False
        try:
            with cloud_origin.bound(self.request_origin):
                who = cloud_origin.with_origin(
                    principal_module.cloud_owner_principal(self.request_origin.origin.cell_id, surface="mcp"))
                if not await auth_sessions.origin_session_active(who):
                    raise artifact_recovery.RecoveryUnavailable
                async with artifact_recovery.staged(self.vault_root, self.path, who) as (held, descriptor, proofs):
                    # Every answer, including a refused range, names the whole file's identity.
                    identity = {
                        **_RECOVERY_HEADERS,
                        "repr-digest": repr_digest(descriptor["sha256"]),
                        "content-disposition": "attachment; filename*=utf-8''" + quote(descriptor["file_name"], safe=""),
                    }
                    # The identity headers go out under both spellings: the
                    # gateway relays only the exomem ones to older clients.
                    wire_headers.write(identity, "x-exomem-sha256", descriptor["sha256"])
                    wire_headers.write(identity, "x-exomem-size", str(descriptor["size"]))
                    ranges = Headers(scope=scope).getlist("range")
                    if len(ranges) > 1 or "," in "".join(ranges):
                        # One slice is the contract; repeated Range headers or a multipart answer are not offered.
                        response = PlainTextResponse(status_code=416, headers={"content-range": f"bytes */{descriptor['size']}"})
                    else:
                        response = _HeldFileResponse(held, media_type=descriptor["mime_type"])

                    async def checked_send(message):
                        nonlocal started
                        if message["type"] == "http.response.start":
                            if not await auth_sessions.origin_session_active(who):
                                raise artifact_recovery.RecoveryUnavailable
                            revision = await run_in_threadpool(
                                artifact_recovery.require_current, self.vault_root, held, who, byte_proofs=proofs)
                            artifact_recovery.require_revision(self.vault_root, who, held, revision, byte_proofs=proofs)
                            headers = dict(message.get("headers", []))
                            headers.update({key.encode(): value.encode("latin-1") for key, value in identity.items()})
                            message = {**message, "headers": list(headers.items())}
                            started = True
                        await send(message)

                    # A pathsend extension may consume the file after ASGI returns; cleanup must await the actual stream.
                    extensions = {key: value for key, value in scope.get("extensions", {}).items() if key != "http.response.pathsend"}
                    await response({**scope, "extensions": extensions}, receive, checked_send)
        except (artifact_recovery.RecoveryUnavailable, reserved_paths.ReservedPathLeafError) as error:
            if started:
                raise
            # An evicted original whose store cannot supply it is retryable; anything else says nothing about the path.
            if isinstance(error, artifact_recovery.RecoveryDeferred):
                with cloud_origin.bound(self.request_origin):
                    if await auth_sessions.origin_session_active(who) and (notice := await run_in_threadpool(error.notice)):
                        await _restore_read_only(notice)(scope, receive, send)
                        return
            if isinstance(error, artifact_recovery.RecoveryBusy):
                refusal = _original_busy()
            elif deferred := _hydration_too_large(error.__cause__):
                refusal = deferred
            elif isinstance(error.__cause__, media_store.MediaStoreError):
                refusal = JSONResponse({"code": "ORIGINAL_UNAVAILABLE", "reason": "the original is stored off this cell and the store is unreachable"},
                    status_code=503, headers=_RECOVERY_HEADERS)
            else:
                refusal = JSONResponse({"code": "ORIGINAL_NOT_FOUND", "reason": "no preserved original is readable at that path"},
                    status_code=404, headers=_RECOVERY_HEADERS)
            await refusal(scope, receive, send)


def register_cloud_download_route(mcp_app: FastMCP, *, vault_root: Path) -> None:
    """Register a Cloud cell's exact-original download, which only the gateway can reach.

    The route requires the gateway's proof for the exact path before it
    resolves the path or reads a byte.
    """
    from . import cloud_origin

    def unavailable() -> JSONResponse:
        return JSONResponse({"code": "DOWNLOAD_UNAVAILABLE", "reason": "this download is not available"},
                            status_code=401, headers=_RECOVERY_HEADERS)

    @mcp_app.custom_route("/download", methods=["GET"])
    async def _cloud_download(request: Request) -> Response:
        paths = request.query_params.getlist("path")
        if len(paths) != 1 or not paths[0]:
            return unavailable()
        request_origin = cloud_origin.verify_request(request.headers, download_path=paths[0])
        if request_origin is None:
            return unavailable()
        return _CloudOriginalDownloadResponse(vault_root, paths[0], request_origin)


def register_cloud_import_recipient_route(
    mcp_app: FastMCP, *, vault_root: Path,
    current_registration: Callable[[], ImportReplyRegistration | None] | None = None,
) -> None:
    """Sign the prepared public key only for a proved lookup at the current registration."""
    from . import cloud_import_job, cloud_origin
    from .vault import is_import_id

    def registration_pending() -> JSONResponse:
        return JSONResponse({"code": "IMPORT_REGISTRATION_NOT_READY"}, status_code=503, headers=_RECOVERY_HEADERS)

    @mcp_app.custom_route("/import-recipient", methods=["GET"])
    async def _cloud_import_recipient(request: Request) -> JSONResponse:
        ids = request.query_params.getlist("import_id")
        proof = (cloud_origin.verify_import_recipient(request.headers, ids[0])
                 if len(ids) == 1 and is_import_id(ids[0]) else None)
        if proof is None:
            return JSONResponse({"code": "IMPORT_RECIPIENT_PROOF_REQUIRED"}, status_code=401, headers=_RECOVERY_HEADERS)
        if current_registration is None:
            return registration_pending()
        registration = current_registration()
        if registration is None or not registration.matches(proof):
            return registration_pending()
        try:
            recipient = await run_in_threadpool(cloud_import_job.read_import_recipient, vault_root.parent, proof.import_id)
        except FileNotFoundError:
            return JSONResponse({"code": "IMPORT_KEY_NOT_READY"}, status_code=404, headers=_RECOVERY_HEADERS)
        except (OSError, ValueError):
            return JSONResponse({"code": "IMPORT_KEY_UNAVAILABLE"}, status_code=503, headers=_RECOVERY_HEADERS)
        registration = current_registration()
        signed = registration.sign(proof, recipient) if registration is not None else None
        if signed is None:
            return registration_pending()
        return JSONResponse({"signed_recipient": signed}, headers=_RECOVERY_HEADERS)


def _tus_headers(
    session: upload_sessions.Session | None = None, *, state: str | None = None, **extra: str
) -> dict[str, str]:
    headers = {
        "Tus-Resumable": upload_sessions.TUS_VERSION, "Cache-Control": "no-store", **extra
    }
    if session is not None:
        headers["Upload-Expires"] = formatdate(session.expires, usegmt=True)
        state = state or session.record["state"]
        if state == upload_sessions.COMMITTED and upload_handoff.bound_to_save(session.record["target"]):
            receipt = session.record.get("receipt")
            save = (receipt.get("save") or (receipt.get("diagnostics") or {}).get("save")
                    if isinstance(receipt, Mapping) else None)
            state = _bound_verdict(save)
        wire_headers.write(headers, upload_sessions.STATE_HEADER, state)
    return headers

#: What a spent session-route ticket's refusal tells the caller, unless a save call issued the ticket.
_NEW_HANDOFF_REMEDY = "Request a new handoff before trying again"


def _tus_refusal(code: str, reason: str, status: int, *, handoff_spent: bool = False, **extra: str) -> JSONResponse:
    """A session route's refusal; `handoff_spent` marks one whose `reason` already names the spent ticket's remedy."""
    body: dict[str, str | bool] = {
        "outcome": upload_handoff.outcome_sentence(f"Not sent: {upload_handoff.person_reason(reason)}"),
        "code": code, "reason": reason,
    }
    if handoff_spent:
        body["handoff_spent"] = True
    return _upload_response(body, status=status, headers=_tus_headers(**extra))

def _tus_options(session_max_bytes: int) -> Response:
    return Response(
        status_code=204,
        headers=_tus_headers(
            **{
                "Tus-Version": upload_sessions.TUS_VERSION,
                "Tus-Extension": _TUS_EXTENSIONS,
                "Tus-Max-Size": str(session_max_bytes),
            }
        ),
    )


def _tus_version_refused(request: Request) -> JSONResponse | None:
    if request.headers.get("tus-resumable") == upload_sessions.TUS_VERSION:
        return None
    return _tus_refusal(
        "TUS_VERSION_UNSUPPORTED",
        f"`Tus-Resumable: {upload_sessions.TUS_VERSION}` is required",
        412,
        **{"Tus-Version": upload_sessions.TUS_VERSION},
    )


def _tus_metadata(header: str) -> dict[str, str] | None:
    """`Upload-Metadata`: comma-separated `key base64(value)` pairs; None if malformed."""
    pairs: dict[str, str] = {}
    for item in header.split(","):
        if not item.strip():
            continue
        key, _, encoded = item.strip().partition(" ")
        if not key or key in pairs:
            return None
        try:
            pairs[key] = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
    return pairs


async def _serve_session_create(
    vault_root: Path,
    request: Request,
    *,
    token: str,
    delegated: bool,
    lane: str | None,
    credential_binding: Callable[[Request], str] | None,
    session_max_bytes: int,
    precheck_commit_room: bool,
    bound_ticket: bool = False,
    supersede_older: bool = False,
) -> Response:
    """POST /upload/sessions after the caller's credential or proof check (add-cloud-upload-sessions).

    `precheck_commit_room` is the Cloud gate (D6): `claim_upload` spends the ticket, so the commit-peak
    room check runs inside `admit`, before that spend; a personal server keeps its late checks, which
    already settle a spent ticket's status. With `supersede_older`, a Cloud cell's open retires an older
    receiving session of the same binding, digest and target, whose room that check counts as free; a
    personal server keeps every open session until it expires.
    """
    declared = _header_count(request.headers.get("upload-length", ""))
    metadata = _tus_metadata(request.headers.get("upload-metadata", ""))
    if declared is None or metadata is None:
        return _tus_refusal(
            "INVALID_UPLOAD", "`Upload-Length` and a well-formed `Upload-Metadata` are required", 400
        )
    # The keys an upload handoff advertises: one list, so the two never disagree. A ticket fixes its lane,
    # which the claim below reads, and the rest of the target.
    required = (upload_sessions.BOUND_TICKET_METADATA if bound_ticket
                else upload_sessions.TICKET_METADATA if lane is None
                else upload_sessions.required_metadata(lane))
    missing = [key for key in required if not metadata.get(key, "").strip()]
    if missing:
        return _tus_refusal(
            "INVALID_UPLOAD", f"`Upload-Metadata` lacks {', '.join(missing)}", 400
        )
    preserve_module = _preserve_module()
    from . import add, held_uploads
    from .cli_ops import OpError, error_dict, http_status_for

    raw_protection, members, flag_refusal = _upload_flags(
        metadata.get("raw_protection", ""), metadata.get("archive", "")
    )
    target = {
        "lane": lane,
        "filename": metadata.get("filename", "").strip(),
        "scope": metadata.get("scope", "").strip(),
        "category": metadata.get("category", "").strip(),
        "description": metadata.get("description", "").strip() or None,
        "raw_protection": raw_protection,
        "archive": ARCHIVE_MEMBERS if members else None,
    }
    diarize, diarize_refusal = _diarize_upload_option(
        metadata.get("diarize"), filename=target["filename"], members=members,
    )
    refusals = [
        refusal
        for refusal in (
            preserve_module.destination_segment_refusal(target["scope"], field="scope") if lane == "evidence" else None,
            preserve_module.destination_segment_refusal(target["category"], field="category") if lane == "evidence" else None,
            flag_refusal,
            diarize_refusal,
            "archive=members preserves Evidence directly" if members and lane == "source" else None,
        )
        if refusal
    ]
    if refusals:
        return _tus_refusal("INVALID_UPLOAD", "; ".join(refusals), 400)
    sha256 = metadata["sha256"].strip()
    ticket = None
    commit = functools.partial(commit_session, vault_root)

    def opened(session: upload_sessions.Session, secret: str) -> Response:
        return Response(
            status_code=201,
            headers=_tus_headers(
                session,
                Location=f"{upload_sessions.SESSIONS_PATH}/{session.id}",
                # One spelling only: the Cloud gateway rewrites this header to a capsule-bound value, so a second
                # spelling would carry a conflicting value to any path that relays it. A credential has one name.
                **{upload_sessions.SECRET_HEADER: secret},
            ),
        )

    async def check_destination(hold: bool = False) -> None:
        nonlocal target
        if hold:
            # A held session stores no Source: `save_source` redeems its handle with every field.
            target = {
                "lane": lane, "hold": True, "filename": target["filename"], "raw_protection": False,
                "content_type": metadata.get("content_type", "").strip() or None,
            }
        elif lane == "source":
            target = {
                "lane": lane,
                "filename": target["filename"],
                "raw_protection": raw_protection,
                "title": metadata.get("title", "").strip() or target["filename"],
                "source_type": add.capture_kind(vault_root, metadata.get("source_kind") or None, unattended=True),
                "domain": metadata.get("domain", "").strip() or None,
                "url": metadata.get("url", "").strip() or None,
                "content_type": metadata.get("content_type", "").strip() or None,
            }
            target["destination"] = await run_in_threadpool(
                _source_session_destination, vault_root, target, size=declared, sha256=sha256,
            )
        elif members:
            folder = preserve_module.evidence_folder(vault_root, target["scope"], target["category"])
            preserve_module.admit_destination(vault_root, folder, directory=True, members=True)
            preserve_module.validate_raw_capture(target["filename"], raw_protection=True)
        else:
            artifact, _ = preserve_module.evidence_artifact(
                vault_root, scope=target["scope"], category=target["category"],
                filename=target["filename"], raw_protection=raw_protection,
            )
            # The destination decision comes before existence, which it never reveals.
            preserve_module.admit_destination(vault_root, artifact)
            if artifact.exists() or originals.pooled(vault_root, artifact) is not None:
                raise upload_sessions.SessionError(
                    "ARTIFACT_EXISTS",
                    f"{artifact.relative_to(vault_root).as_posix()!r} already exists; "
                    "Evidence is append-only, so pick a new filename",
                    409,
                )
            if (collision := preserve_module.case_collision(vault_root, artifact)) is not None:
                raise upload_sessions.SessionError("ARTIFACT_EXISTS", collision, 409)
        if diarize is not None:
            target["diarize"] = diarize
        if (answer := await _allowance_refused(
                vault_root, declared, target["filename"], lane, before_body=True)) is not None:
            raise _AllowanceSessionError(answer)

    async def admit_source(who: principal_module.RequestPrincipal, ticket_record: dict) -> None:
        nonlocal lane
        if declared > session_max_bytes:
            raise upload_sessions.SessionError("TOO_LARGE", f"a session holds at most {session_max_bytes:,} bytes", 413)
        bound_sha256 = ticket_record.get("expected_sha256")
        if bound_sha256 and sha256 != bound_sha256:
            # As `/upload` refuses a `sha256` field that differs, before any part moves or the ticket is spent.
            raise upload_sessions.SessionError(
                "SOURCE_HASH_MISMATCH",
                _ticket_kept("the send's sha256 differs from the digest this upload was bound to"), 400)
        lane = ticket_record["lane"]
        if metadata.get("lane", lane) != lane:
            raise upload_sessions.SessionError("INVALID_UPLOAD", f"a {lane} ticket cannot select another lane", 400)
        if members:
            raise upload_sessions.SessionError("INVALID_UPLOAD", "archive=members preserves Evidence directly", 400)
        held = ticket_record.get("hold") is True or "save" in ticket_record
        if "save" in ticket_record:
            target["filename"] = ticket_record["filename"]
        if held and (raw_protection or diarize is not None):
            # As the one-shot hold route refuses them: the save that redeems the hold sets them.
            raise upload_sessions.SessionError(
                "INVALID_UPLOAD", "a held upload takes raw_protection and diarize when its save redeems it", 400)
        with principal_module.request_scope(who):
            try:
                await check_destination(held)
                if held and (destination := ticket_record.get("destination")) is not None:
                    # A save on arrival is decided at open, not after every part has arrived. Its name is not
                    # checked for existence: the save renames a file that clashes.
                    artifact, _ = preserve_module.evidence_artifact(
                        vault_root, scope=destination["scope"], category=destination["category"],
                        filename=target["filename"], raw_protection=False,
                    )
                    preserve_module.admit_destination(vault_root, artifact)
                if held and ticket_record.get("filename") is not None:
                    # A bound ticket's file name is fixed at mint: a session that names another is no send of it.
                    if target["filename"] != ticket_record["filename"]:
                        raise upload_sessions.SessionError(
                            "INVALID_UPLOAD", "send the file with the declared name", 400)
                if held and (bound_save := ticket_record.get("save")) is not None \
                        and bound_save["command"] == "preserve_artifacts":
                    args = bound_save["arguments"]
                    artifact, _ = preserve_module.evidence_artifact(
                        vault_root, scope=args["scope"], category=args["category"],
                        filename=target["filename"], raw_protection=False,
                    )
                    preserve_module.admit_destination(vault_root, artifact)
            except (OpError, ValueError) as exc:
                error = error_dict(exc)
                raise upload_sessions.SessionError(error["code"], error["message"], 400) from exc
        if held:
            # What the held session's commit needs beyond the hold: the save on arrival, or the import identity.
            target.update({key: ticket_record[key] for key in ("destination", "import_key", "save")
                           if key in ticket_record})
        if "save" in ticket_record:
            # A save-bound ticket was issued with no size, so the hold quota its commit meets is checked
            # here, before the spend, and its refusal leaves the ticket usable.
            quota = await run_in_threadpool(
                held_uploads.quota_refusal, vault_root, ticket_record["binding"], declared,
                held_uploads.hold_limit(session=True), part_sent=True)
            if quota is not None:
                raise upload_sessions.SessionError(
                    quota.code, _ticket_kept(quota.reason), _held_upload_status(quota.code))
        # The session's own room check runs after the claim; this one keeps a ticket that room cannot serve.
        if (answer := await _room_refused(vault_root, declared)) is not None:
            raise _AllowanceSessionError(answer)
        if precheck_commit_room:
            await run_in_threadpool(
                upload_sessions.require_commit_room, vault_root, declared, target,
                replaces=upload_sessions.supersedes(ticket_record["binding"], sha256, target))

    async def refused(code: str, reason: str, status: int, *, before_record: bool = False,
                      **headers: str) -> JSONResponse:
        # A refusal proved before session creation can give the ticket back. A spent ticket settles its status.
        if ticket is None:
            return _tus_refusal(code, reason, status, **headers)
        if before_record and await run_in_threadpool(upload_handoff.restore_ticket, vault_root, ticket, refusal_code=code):
            return _tus_refusal(code, upload_handoff.say_ticket(
                reason, usable=upload_handoff.ticket_lives(ticket), bound="save" in ticket), status, **headers)
        name = upload_handoff.status_name_of(ticket["source_handoff"]["ticket_sha256"])
        await run_in_threadpool(upload_handoff.end_arrival, vault_root, name, state="refused", code=code, reason=reason)
        # A save-bound ticket came from the save call, so calling it again is its remedy, as on `/upload`.
        spent = (upload_handoff.say_ticket(reason, usable=False, bound=True) if "save" in ticket
                 else f"{reason}. {_NEW_HANDOFF_REMEDY}")
        return _tus_refusal(code, spent, status, handoff_spent=True, **headers)

    try:
        if delegated:
            try:
                ticket = await upload_handoff.claim_upload(
                    vault_root, token, resumable=not bound_ticket, session=bound_ticket,
                    size_bytes=declared, sha256=sha256, admit=admit_source,
                )
            except upload_handoff.SourceOriginBusy:
                return _tus_refusal("UPLOAD_ORIGIN_BUSY", "the issuing login cannot be checked yet", 503)
            except upload_handoff.SourceTicketSpent:
                return _tus_refusal("UPLOAD_HANDOFF_UNAVAILABLE",
                                    f"{upload_handoff.TICKET_UNUSABLE_REASON}. {_NEW_HANDOFF_REMEDY}", 503,
                                    handoff_spent=True)
            except ValueError:
                if not bound_ticket:
                    return _tus_refusal("UPLOAD_HANDOFF_UNAVAILABLE", upload_handoff.TICKET_UNUSABLE_REASON, 401)
                try:
                    existing = await run_in_threadpool(
                        upload_handoff.recover_bound_session, vault_root, token, length=declared, sha256=sha256,
                    )
                except upload_handoff.SourceOriginBusy:
                    return _tus_refusal("UPLOAD_ORIGIN_BUSY", "the issuing login cannot be checked yet", 503)
                if existing is not None:
                    await run_in_threadpool(upload_sessions.keep_status, vault_root, existing[0].record)
                    return opened(*existing)
                # The answer `/upload` gives every refused claim, so the sender reads one sentence on both routes.
                spent = await _handoff_spent(vault_root, token)
                spent.headers.update(_tus_headers())
                return spent
        else:
            await check_destination()
        if ticket is not None and ticket["lane"] == held_uploads.IMPORT_LANE:
            # `imports.file` names the hold from the ticket token alone, as for a one-shot send.
            target["hold_secret"] = upload_handoff.hold_secret(ticket["nonce"])
        session, secret = await run_in_threadpool(
            upload_sessions.create,
            vault_root,
            binding=ticket["binding"] if ticket is not None else await cf_access.in_thread(
                request.headers, credential_binding, request),
            length=declared,
            sha256=sha256,
            target=target,
            max_bytes=session_max_bytes,
            source_handoff=ticket["source_handoff"] if ticket is not None else None,
            recover_open=bound_ticket,
            supersede=supersede_older,
            kind_missing=lane == "source" and not metadata.get("source_kind", "").strip(),
        )
    except preserve_module.PreserveError as exc:
        return await refused(exc.code, exc.reason, 400)
    except (OpError, ValueError) as exc:
        error = error_dict(exc)
        if isinstance(exc, OpError):
            # A typed refusal from `create`, raised before any session record exists.
            space = error["code"] == media_capacity.UPLOAD_SPACE_BUSY
            return await refused(
                error["code"], error["message"], http_status_for(error["code"]) if space else 400,
                before_record=True, **disk_report.retry_headers(exc))
        return await refused(error["code"], error["message"], 400, before_record=True)
    except add.AddError as exc:
        return await refused(exc.code, exc.reason, 400)
    except upload_sessions.SessionError as exc:
        return await refused(exc.code, exc.reason, exc.status, before_record=True, **exc.headers)
    except OSError:
        if ticket is None:
            raise
        log.exception("could not create a delegated upload session")
        return await refused("UPLOAD_SESSION_BUSY", "the service did not confirm session creation", 503)
    await run_in_threadpool(upload_sessions.start_commit, session, commit)
    return opened(session, secret)


async def _serve_upload_session(
    vault_root: Path, request: Request, *, session_max_bytes: int, source_lifecycle: lifecycle.ReceiptLifecycle,
    cloud: bool = False,
) -> Response:
    """HEAD/PATCH/GET/DELETE on one session after its caller's credential or proof check."""
    commit = _admitted_committer(vault_root)
    if request.method != "GET" and (refused := _tus_version_refused(request)) is not None:
        return refused
    try:
        session = await run_in_threadpool(
            upload_sessions.open_session,
            vault_root,
            request.path_params["session_id"],
            # Accepted under the `evermatter-` spelling too; writers flip in
            # a later release.
            wire_headers.read(request.headers.get, upload_sessions.SECRET_HEADER),
        )
    except upload_sessions.SessionError as exc:
        # Behind the gateway a bare 404 or 410 proves nothing; the mark says this cell knows the session is gone.
        # One spelling only: the gateway consumes this mark and must never relay it, so it has no second name.
        gone = {upload_sessions.CELL_REFUSAL_HEADER: upload_sessions.SESSION_GONE} if cloud and exc.gone else {}
        return _tus_refusal(exc.code, exc.reason, exc.status, **gone)
    who = None
    if upload_sessions.delegated_source(session.id):
        try:
            who = await run_in_threadpool(upload_handoff.source_principal, vault_root, session.record)
        except upload_handoff.SourceOriginBusy:
            return _tus_refusal("UPLOAD_ORIGIN_BUSY", "the issuing login cannot be checked yet", 503)
        except ValueError:
            return _tus_refusal("UPLOAD_SESSION_NOT_FOUND", "no upload session answers this request", 404)
    # A Cloud session answers only the login that opened it; `source_principal` checks that only while an origin
    # is bound, so the route requires it here and a dropped binding refuses instead of skipping the check.
    if cloud:
        from . import cloud_origin

        if who is None or not cloud_origin.matches(who):
            return _tus_refusal("UPLOAD_SESSION_NOT_FOUND", "no upload session answers this request", 404)
    # After the session's secret check, so only its sender learns the primary; the next chunk stays with them.
    # A finished session is admitted work: it answers its own state and receipt, and names no primary (D12).
    if (read_only := _read_only_answer(vault_root, verified=True)) is not None and upload_sessions.awaits_bytes(session):
        return read_only
    # A commit that a stop interrupted, or that can be retried, resumes when its session is read.
    await run_in_threadpool(upload_sessions.start_commit, session, commit)
    state = session.record["state"]
    if request.method == "GET":
        view = session.view()
        if (who is not None and state == upload_sessions.COMMITTED
                and session.record["target"].get("hold") is not True):
            released = await run_in_threadpool(
                _source_receipt_releasable, vault_root, who, view.get("receipt"), source_lifecycle,
            )
            if released is not True:
                view = {
                    "state": upload_sessions.RETRYABLE, "offset": session.length, "length": session.length,
                    "code": (upload_sessions.SOURCE_RECEIPT_PENDING if released is None else "SOURCE_OUTCOME_UNKNOWN"),
                    "reason": ("the Source receipt check is pending" if released is None
                               else "the Source receipt cannot be released"),
                }
        # A view without a receipt leads with a one-sentence outcome, as every reply does.
        outcome = view.get("outcome") or {
            upload_sessions.COMMITTED: "The file is kept.",
            upload_sessions.FAILED: f"Not kept: {view.get('reason') or 'the save failed'}",
            upload_sessions.RETRYABLE: "Whether it was saved is not known yet.",
        }.get(view.get("state"), "The file is not kept yet.")
        # The header carries the view's state, so a receipt holdback reads `retryable` like the
        # body. A bound session's committed read names the arrival save's verdict: the served
        # line's exit signal is this header, not a word in the outcome.
        headers = _tus_headers(session, state=str(view.get("state") or state))
        bound_save = session.record["target"].get("save")
        if (headers[upload_sessions.STATE_HEADER] == upload_sessions.STATE_SAVED and who is not None
                and bound_save is not None and isinstance(view.get("receipt"), Mapping)):
            answer = await run_in_threadpool(
                _project_saved_receipt, vault_root, who, view["receipt"],
                title_requested=bool(bound_save["arguments"].get("title")), recheck=True,
            )
            answer = _saved_answer(answer)
            outcome = answer["outcome"]
            view = {**view, "outcome": outcome, "receipt": answer}
            if not cloud:
                wire_headers.write(headers, upload_handoff.RECEIPT_HEADER, _receipt_header(answer))
        return _upload_response({"outcome": upload_handoff.outcome_sentence(outcome), **view}, headers=headers)
    if request.method == "HEAD":
        if state == upload_sessions.FAILED:
            return Response(status_code=410, headers=_tus_headers(session))
        try:
            held = await run_in_threadpool(upload_sessions.held_offset, session)
        except upload_sessions.SessionError as exc:
            return _tus_refusal(exc.code, exc.reason, exc.status)
        return Response(
            status_code=200,
            headers=_tus_headers(
                session, **{"Upload-Offset": str(held), "Upload-Length": str(session.length)}
            ),
        )
    if request.method == "DELETE":
        try:
            await run_in_threadpool(upload_sessions.delete, session)
        except upload_sessions.SessionError as exc:
            return _tus_refusal(exc.code, exc.reason, exc.status)
        return Response(status_code=204, headers=_tus_headers())
    if request.headers.get("content-type", "").split(";", 1)[0].strip() != _TUS_PATCH_CONTENT_TYPE:
        return _tus_refusal(
            "INVALID_UPLOAD", f"a part is sent as `{_TUS_PATCH_CONTENT_TYPE}`", 415
        )
    offset = _header_count(request.headers.get("upload-offset", ""))
    raw_length = request.headers.get("content-length", "")
    length = _header_count(raw_length) if raw_length else None
    if offset is None or (raw_length and length is None):
        return _tus_refusal("INVALID_UPLOAD", "`Upload-Offset` is required", 400)
    try:
        patch = await run_in_threadpool(upload_sessions.Patch, session, offset, length)
    except upload_sessions.SessionError as exc:
        return _tus_refusal(exc.code, exc.reason, exc.status)
    refusal: upload_sessions.SessionError | None = None
    buffered = bytearray()
    try:
        try:
            async for chunk in request.stream():
                buffered += chunk
                if len(buffered) >= _SESSION_WRITE_BYTES:
                    await run_in_threadpool(patch.write, bytes(buffered))
                    buffered.clear()
        except ClientDisconnect:
            pass  # keep what arrived: the client resumes from the offset it is told
        if buffered:
            await run_in_threadpool(patch.write, bytes(buffered))
    except upload_sessions.SessionError as exc:
        refusal = exc
    finally:
        new_offset, complete = await run_in_threadpool(patch.close)
    if new_offset > offset:
        await run_in_threadpool(upload_sessions.keep_status, vault_root, session.record)
    if refusal is not None:
        return _tus_refusal(
            refusal.code, refusal.reason, refusal.status, **refusal.headers, **{"Upload-Offset": str(new_offset)}
        )
    if complete:
        await run_in_threadpool(upload_sessions.start_commit, session, commit)
    return Response(
        status_code=204, headers=_tus_headers(session, **{"Upload-Offset": str(new_offset)})
    )


def _session_ticket(token: str) -> bool | None:
    """Whether `token` opens an upload in parts as a save-bound one-request ticket; None when it is no ticket.

    A save-bound one-request ticket also opens an upload in parts; `claim_upload` refuses any other here.
    """
    if upload_handoff.parse_ticket(token, resumable=True) is not None:
        return False
    return True if upload_handoff.parse_ticket(token) is not None else None


def register_cloud_upload_session_routes(mcp_app: FastMCP, *, vault_root: Path) -> None:
    """A Cloud cell's resumable session routes, behind the gateway's proofs (add-cloud-upload-sessions).

    Creation takes a resumable or save-bound cell ticket under `x-exomem-cloud-upload-ticket` and
    requires the `upload` proof bound to sha256 of the full ticket, as `/upload` does. The sender
    route requires the `upload-sender` proof, which binds no ticket, and reads none. Every session
    request requires the `upload-session` proof for the session id in its path before any body byte
    is read; the cell secret the gateway forwards is then checked as on a personal server.
    """
    from . import cloud_origin

    session_max_bytes = upload_sessions.max_bytes_from_env()
    source_lifecycle = lifecycle.receipt_lifecycle(vault_root)

    @mcp_app.custom_route(upload_sessions.SESSIONS_PATH, methods=["POST", "OPTIONS"])
    async def _cloud_create_upload_session(request: Request) -> Response:
        if request.method == "OPTIONS":
            return _tus_options(session_max_bytes)
        # Accepted under the `x-evermatter-` spelling too, as `/upload` reads it; a conflicting pair reads empty.
        ticket = wire_headers.read(request.headers.get, cloud_origin.TICKET_HEADER) or ""
        bound_ticket = _session_ticket(ticket)
        if bound_ticket is None:
            return _handoff_unavailable()
        request_origin = cloud_origin.verify_request(request.headers, ticket=ticket)
        if request_origin is None:
            return _handoff_unavailable()
        # Refused before the claim, so a read-only window leaves the ticket usable.
        if (read_only := _read_only_answer(vault_root, verified=True)) is not None:
            return read_only
        if (refused := _tus_version_refused(request)) is not None:
            return refused
        with cloud_origin.bound(request_origin):
            return await _serve_session_create(
                vault_root, request, token=ticket, delegated=True, lane=None,
                credential_binding=None, session_max_bytes=session_max_bytes, precheck_commit_room=True,
                bound_ticket=bound_ticket, supersede_older=True,
            )

    # Registered before the session route, whose `{session_id}` would otherwise take `sender`.
    @mcp_app.custom_route(upload_handoff.SENDER_PATH, methods=["GET"])
    async def _cloud_upload_sender(request: Request) -> Response:
        """The sender in its Cloud form; the gateway admitted the login, and no ticket reaches a read."""
        if cloud_origin.verify_request(request.headers, sender=True) is None:
            return _handoff_unavailable()
        script = await run_in_threadpool(upload_handoff.render_sender, cloud=True)
        return PlainTextResponse(script, headers={"Cache-Control": "no-store"})

    @mcp_app.custom_route(
        f"{upload_sessions.SESSIONS_PATH}/{{session_id}}",
        methods=["HEAD", "PATCH", "DELETE", "GET", "OPTIONS"],
    )
    async def _cloud_upload_session(request: Request) -> Response:
        if request.method == "OPTIONS":
            return _tus_options(session_max_bytes)
        session_id = request.path_params["session_id"]
        request_origin = cloud_origin.verify_request(request.headers, session_id=session_id)
        if request_origin is None:
            return _handoff_unavailable()
        # The read-only answer comes inside, after the session's secret and login checks (D10, D12).
        with cloud_origin.bound(request_origin):
            return await _serve_upload_session(
                vault_root, request, session_max_bytes=session_max_bytes, source_lifecycle=source_lifecycle, cloud=True,
            )


def register_transfer_routes(
    mcp_app: FastMCP,
    *,
    vault_root: Path,
    media_worker: Any | None,
) -> TransferConfig:
    """Register /upload and /download routes and return their config."""
    config = load_transfer_config()
    source_lifecycle = lifecycle.receipt_lifecycle(vault_root)
    artifact_recovery.install_log_redaction()

    def _upload_lane(request: Request) -> str:
        """The lane a request's upload capability is bound to.

        Read off the token rather than the form, so the destination is whatever
        was fixed at mint time. A shared static secret or a Cloudflare Access
        identity carries no lane and falls back to evidence, which is where
        every upload landed before lanes existed. A local client token is not
        a lane capability either.
        """
        if local_ingress.current_grant() is not None:
            return "evidence"
        if config.upload_token is not None:
            header = request.headers.get("authorization", "")
            if header.startswith("Bearer "):
                presented = header[len("Bearer ") :].strip()
                if not secrets.compare_digest(presented.encode(), config.upload_token.encode()):
                    lane = upload_tokens.lane_for_token(presented, config.upload_token)
                    if lane is not None:
                        return lane
        return "evidence"

    async def _authorized(request: Request, *, scope: str = "upload", recheck: bool = False) -> bool:
        # A `recheck` repeats a check this request already passed, so it notes the owner's credential only once.
        if scope == "upload" and local_ingress.current_grant() is not None:
            # Local ingress: the gate in front of this route verified this
            # request's local client token, the only credential it accepts.
            return True
        if config.upload_token is not None:
            header = request.headers.get("authorization", "")
            if header.startswith("Bearer "):
                presented = header[len("Bearer ") :].strip()
                if secrets.compare_digest(presented.encode(), config.upload_token.encode()):
                    if not recheck:
                        local_ingress.note_owner_credential("upload_token", request.headers)
                    return True
                if scope == "download":
                    # Only a capability naming its minting principal opens
                    # `/download`. One minted before that binding names nobody,
                    # so it is refused rather than guessed to be the owner.
                    if (upload_tokens.bound_audience(presented, config.upload_token)
                            or upload_tokens.bound_principal(presented, config.principal_signing_root) is not None):
                        return True
                elif upload_tokens.verify(presented, config.upload_token, scope=scope):
                    return True
                if scope == "upload" and upload_tokens.lane_for_token(
                    presented, config.upload_token
                ):
                    return True
        # A download changes nothing and is also opened from a link on another page.
        assertion = request.headers.get(cf_access.ASSERTION_HEADER)
        if config.cf_jwks is not None and assertion and (
            scope == "download" or not cf_access.from_another_site(request.headers)
        ):
            if await cf_access.in_thread(
                request.headers,
                cf_access.verify,
                assertion,
                jwks_client=config.cf_jwks,
                team_domain=config.cf_team,
                audience=config.cf_aud,
            ):
                return True
        return False

    @mcp_app.custom_route("/upload", methods=["POST"])
    async def _upload(request: Request) -> JSONResponse:
        header = request.headers.get("authorization", "")
        presented = header[len("Bearer "):].strip() if header.startswith("Bearer ") else ""
        if upload_page.is_page_token(presented):
            return await _page_send(vault_root, request, presented)
        if presented.startswith(upload_handoff.TOKEN_PREFIX):
            # Refused before the claim, so a read-only window leaves the ticket usable, as on a Cloud cell.
            if (read_only := _read_only_answer(vault_root, verified=False)) is not None:
                return read_only
            try:
                ticket = await upload_handoff.claim_upload(
                    vault_root, presented, admit_ticket=functools.partial(_ticket_admission, vault_root, request))
            except _AllowanceStop as stop:  # answered before the claim, so the ticket stays usable
                return stop.answer.response(unused_ticket=True)
            except ValueError:
                return await _handoff_spent(vault_root, presented)
            return await _receive_ticket_upload(vault_root, request, ticket)
        if not config.enabled and local_ingress.current_grant() is None:
            return JSONResponse(
                {
                    "code": "UPLOAD_DISABLED",
                    "reason": "uploads are off: set EVERMATTER_UPLOAD_TOKEN (or configure "
                    "Cloudflare Access via EVERMATTER_CF_ACCESS_TEAM_DOMAIN + EVERMATTER_CF_ACCESS_AUD)",
                },
                status_code=503,
            )
        if not await _authorized(request):
            return JSONResponse(
                {"code": "UNAUTHORIZED", "reason": "missing or invalid upload credential"},
                status_code=401,
            )
        if (read_only := _read_only_answer(vault_root, verified=True)) is not None:
            return read_only
        from .cli_ops import OpError, http_status_for

        max_bytes = (
            config.local_upload_max_bytes
            if local_ingress.current_grant() is not None
            else config.upload_max_bytes
        )
        declared = _header_count(request.headers.get("content-length", ""))
        if declared is not None and declared > max_bytes + _FORM_OVERHEAD_BYTES:
            # Refuse before the multipart parser spools the whole body to disk.
            return JSONResponse(
                {"code": "TOO_LARGE", "reason": f"upload exceeds the {max_bytes:,}-byte limit of one request; "
                 f"send a larger file in parts through {upload_sessions.SESSIONS_PATH}"},
                status_code=413,
            )
        try:
            # `max_part_size` bounds form fields only; the copy loops bound the file.
            async with multipart_upload.form(request, vault_root, max_part_size=config.upload_max_bytes) as form:
                return await _accept_upload(request, form, max_bytes)
        except MultiPartException as exc:
            return JSONResponse(
                {
                    "code": "TOO_LARGE",
                    "reason": f"upload rejected (exceeds {config.upload_max_bytes:,}-byte "
                    f"limit or malformed): {exc}",
                },
                status_code=413,
            )
        except OpError as exc:
            if exc.code != media_capacity.UPLOAD_SPACE_BUSY:
                raise
            disk_report.explain_refusal(exc)
            return JSONResponse({"code": exc.code, "reason": exc.message}, status_code=http_status_for(exc.code),
                                headers=disk_report.retry_headers(exc))

    async def _accept_upload(request: Request, form: FormData, max_bytes: int) -> JSONResponse:
        from .cli_ops import OpError, error_dict, http_status_for
        from .writer_lease import get_manager, record_caller_refusal

        upload = form.get("file")
        if not hasattr(upload, "read"):
            return JSONResponse(
                {"code": "INVALID_UPLOAD", "reason": "multipart field `file` is required"},
                status_code=400,
            )
        scope = str(form.get("scope") or "").strip()
        category = str(form.get("category") or "").strip()
        description = str(form.get("description") or "").strip() or None
        text = str(form.get("text") or "").strip() or None
        filename = str(form.get("filename") or "").strip() or (
            getattr(upload, "filename", "") or ""
        )
        raw_protection, archive, flag_refusal = _upload_flags(
            str(form.get("raw_protection") or ""), str(form.get("archive") or "")
        )
        if flag_refusal is not None:
            return JSONResponse({"code": "INVALID_UPLOAD", "reason": flag_refusal}, status_code=400)
        hold = _flag(str(form.get("hold") or ""))
        if hold is None:
            return JSONResponse({"code": "INVALID_UPLOAD", "reason": "`hold` must be 1"}, status_code=400)
        if archive and (hold or _upload_lane(request) == "source"):
            return JSONResponse(
                {"code": "INVALID_UPLOAD", "reason": "archive=members preserves Evidence directly"},
                status_code=400,
            )
        lane = str(form.get("lane") or "evidence").strip() if hold else _upload_lane(request)
        if (answer := await _allowance_refused(
                vault_root, getattr(upload, "size", None), filename, lane, before_body=False)) is not None:
            return answer.response()
        if hold:
            # `preserve-attachment-originals`: hold the bytes for a file-handle
            # command instead of preserving them. Only a verified local grant
            # can hold; nothing reaches the vault here.
            from . import held_uploads

            if raw_protection:
                return JSONResponse(
                    {
                        "code": "INVALID_UPLOAD",
                        "reason": "a held upload takes `raw_protection` when its command redeems it",
                    },
                    status_code=400,
                )
            if form.get("diarize") is not None:
                return JSONResponse(
                    {"code": "INVALID_UPLOAD", "reason": "set `diarize` on the file handle when redeeming it"},
                    status_code=400,
                )
            from .client_artifacts import fetch_budget

            try:
                held = await run_in_threadpool(
                    held_uploads.hold,
                    vault_root,
                    upload.file,
                    lane=lane,
                    filename=filename,
                    content_type=getattr(upload, "content_type", None),
                    # A hold is only worth what its redeeming command can fetch.
                    max_bytes=min(max_bytes, fetch_budget().max_file_bytes),
                )
            except held_uploads.HeldUploadError as exc:
                return JSONResponse(
                    {"code": exc.code, "reason": exc.reason},
                    status_code=_held_upload_status(exc.code),
                    headers=exc.headers,
                )
            return JSONResponse(held, status_code=201)
        from . import add as add_module
        from . import archive_members

        preserve_module = _preserve_module()
        diarize, diarize_refusal = _diarize_upload_option(
            form.get("diarize"), filename=filename, members=archive,
        )
        if diarize_refusal is not None:
            return JSONResponse({"code": "INVALID_UPLOAD", "reason": diarize_refusal}, status_code=400)
        try:
            preserve_module.validate_diarize_text(diarize, text)
            manager = get_manager()
            if archive:
                receipt, stored = await run_in_threadpool(
                    _preserve_members_under_guard,
                    vault_root,
                    scope=scope,
                    category=category,
                    filename=filename,
                    stream=upload.file,
                    max_bytes=max_bytes,
                    verified="upload",
                    description=description,
                )
                return JSONResponse(receipt, status_code=201 if stored else 200)
            if lane == "source":
                # The lane came off the token; the title is ordinary data and may
                # come off the form, falling back to the filename so a capture is
                # never refused for want of a label.
                from . import schema as schema_module

                title = str(form.get("title") or "").strip() or filename
                result = await run_in_threadpool(
                    _capture_source_under_guard,
                    vault_root,
                    schema_module.load_source_schema(vault_root),
                    title=title,
                    filename=filename,
                    stream=upload.file,
                    content_type=getattr(upload, "content_type", None),
                    source_type=str(form.get("source_kind") or "").strip() or None,
                    domain=str(form.get("domain") or "").strip() or None,
                    add_module=add_module,
                    max_bytes=max_bytes,
                    raw_protection=raw_protection,
                    diarize=diarize,
                )
            else:
                result = await run_in_threadpool(
                    _preserve_under_guard,
                    vault_root,
                    preserve_module.preserve_stream,
                    scope=scope,
                    category=category,
                    filename=filename,
                    stream=upload.file,
                    content_type=getattr(upload, "content_type", None),
                    description=description,
                    text=text,
                    max_bytes=max_bytes,
                    raw_protection=raw_protection,
                    media_pending=True,
                    diarize=diarize,
                )
        except preserve_module.PreserveError as exc:
            status = {
                "ARTIFACT_EXISTS": 409,
                "TOO_LARGE": 413,
                "INVALID_PRESERVE": 400,
            }.get(exc.code, 400)
            return JSONResponse(
                {"code": exc.code, "reason": exc.reason, "missing": exc.missing},
                status_code=status,
            )
        except add_module.AddError as exc:
            return JSONResponse(
                {"code": exc.code, "reason": exc.reason, "missing": exc.missing},
                status_code=413 if exc.code == "TOO_LARGE" else http_status_for(exc.code),
            )
        except archive_members.ArchiveError as exc:
            return JSONResponse(
                {"code": exc.code, "reason": exc.reason},
                status_code={archive_members.TOO_LARGE: 413, archive_members.NO_SPACE: 507}.get(exc.code, 400),
            )
        except (OpError, ValueError) as exc:
            record_caller_refusal(exc, tool="upload", targets=[str(vault_root)])
            error = error_dict(exc)
            return JSONResponse(
                {"code": error["code"], "reason": error["message"]},
                status_code=http_status_for(error["code"]),
                headers=disk_report.retry_headers(exc) if isinstance(exc, OpError) else None,
            )

        # An unknown receipt of a committed save names no path; the reconcile has nothing to point at.
        artifact_rel = result.get("artifact_path") or result.get("path")
        if artifact_rel is not None:
            try:
                await run_in_threadpool(
                    _reconcile_under_guard,
                    manager,
                    vault_root,
                    vault_root / artifact_rel,
                )
            except Exception:  # noqa: BLE001 - preserved evidence remains recoverable
                log.warning(
                    "media reconciliation failed for %s; evidence remains recoverable",
                    artifact_rel,
                    exc_info=True,
                )
        return JSONResponse(result, status_code=201)

    def _credential_binding(request: Request) -> str:
        """Which credential opened a session, for its per-binding quota; never the credential."""
        grant = local_ingress.current_grant()
        if grant is not None:
            return f"mcp-local:{grant.session_id}"
        if config.cf_jwks is not None:
            claims = cf_access.verified_claims(
                request.headers.get("cf-access-jwt-assertion"),
                jwks_client=config.cf_jwks,
                team_domain=config.cf_team,
                audience=config.cf_aud,
            )
            if claims:
                identity = str(claims.get("sub") or claims.get("email") or "")
                return "cf-access:" + hashlib.sha256(identity.encode()).hexdigest()
        header = request.headers.get("authorization", "")
        return "bearer:" + hashlib.sha256(header.encode("utf-8", "replace")).hexdigest()

    session_max_bytes = upload_sessions.max_bytes_from_env()

    @mcp_app.custom_route(upload_sessions.SESSIONS_PATH, methods=["POST", "OPTIONS"])
    async def _create_upload_session(request: Request) -> Response:
        if request.method == "OPTIONS":
            return _tus_options(session_max_bytes)
        authorization = request.headers.get("authorization", "")
        token = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
        kind = _session_ticket(token)
        bound_ticket = kind is True
        delegated = kind is not None
        if not delegated:
            if not config.enabled and local_ingress.current_grant() is None:
                return _tus_refusal("UPLOAD_DISABLED", "uploads are off", 503)
            if not await _authorized(request):
                return _tus_refusal("UNAUTHORIZED", "missing or invalid upload credential", 401)
        # A ticket is refused before its claim, so a read-only window leaves it usable.
        if (read_only := _read_only_answer(vault_root, verified=not delegated)) is not None:
            return read_only
        if (refused := _tus_version_refused(request)) is not None:
            return refused
        return await _serve_session_create(
            vault_root, request, token=token, delegated=delegated,
            lane=None if delegated else _upload_lane(request),
            credential_binding=_credential_binding, session_max_bytes=session_max_bytes,
            precheck_commit_room=False, bound_ticket=bound_ticket,
        )

    # Registered before the session route, whose `{session_id}` would otherwise take `sender`.
    @mcp_app.custom_route(upload_handoff.SENDER_PATH, methods=["GET"])
    async def _upload_sender(request: Request) -> Response:
        """The sender script a save's upload line runs: public, the same for every ticket, never cached."""
        script = await run_in_threadpool(upload_handoff.render_sender)
        return PlainTextResponse(script, headers={"Cache-Control": "no-store"})

    @mcp_app.custom_route(
        f"{upload_sessions.SESSIONS_PATH}/{{session_id}}",
        methods=["HEAD", "PATCH", "DELETE", "GET", "OPTIONS"],
    )
    async def _upload_session(request: Request) -> Response:
        if request.method == "OPTIONS":
            return _tus_options(session_max_bytes)
        return await _serve_upload_session(
            vault_root, request, session_max_bytes=session_max_bytes, source_lifecycle=source_lifecycle,
        )

    @mcp_app.custom_route("/upload/send", methods=["GET"])
    async def _upload_send_page(request: Request) -> HTMLResponse:
        # The page is the same bytes for every ticket: the ticket stays in the URL fragment, which no request carries.
        return HTMLResponse(SEND_PAGE_HTML, headers=SEND_PAGE_HEADERS)

    @mcp_app.custom_route(upload_page.STATUS_PATH, methods=["GET"])
    async def _upload_page_status(request: Request) -> JSONResponse:
        # The token is the whole credential: no token, one of another kind and an ended one get the same answer.
        header = request.headers.get("authorization", "")
        return await _page_status(vault_root, header.removeprefix("Bearer ").strip())

    @mcp_app.custom_route("/upload", methods=["GET"])
    async def _upload_form(request: Request) -> HTMLResponse:
        q = request.query_params

        def _attr(name: str) -> str:
            return (q.get(name) or "").replace('"', "&quot;")

        html = f"""<!doctype html><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Evermatter upload</title>
<style>body{{font:16px system-ui;max-width:34rem;margin:2rem auto;padding:0 1rem}}
label{{display:block;margin:.75rem 0 .2rem}}input,textarea{{width:100%;padding:.5rem;font:inherit}}
button{{margin-top:1rem;padding:.6rem 1rem;font:inherit}}#out{{margin-top:1rem;white-space:pre-wrap}}</style>
<h1>Add evidence to the KB</h1>
<form id=f>
<label>File <small>(max {config.upload_max_bytes // (1024 * 1024)} MB; a public link may be capped lower by the proxy)</small></label><input type=file name=file required>
<label>Scope</label><input name=scope value="{_attr('scope')}" placeholder="e.g. Rental" required>
<label>Category</label><input name=category value="{_attr('category')}" placeholder="e.g. 01 - Check-in" required>
<label>Filename (optional)</label><input name=filename value="{_attr('filename')}">
<label>Description (optional)</label><input name=description value="{_attr('description')}">
<label>Extracted text (optional - makes the file searchable)</label><textarea name=text rows=4 placeholder="OCR / transcribed text"></textarea>
<label>Upload token (blank if behind Cloudflare Access)</label><input name=token type=password>
<button type=submit>Upload</button></form>
<div id=out></div>
<script>
f.onsubmit=async e=>{{e.preventDefault();const fd=new FormData(f);const t=fd.get('token');fd.delete('token');
const h={{}};if(t)h['Authorization']='Bearer '+t;out.textContent='Uploading...';
try{{const r=await fetch('/upload',{{method:'POST',body:fd,headers:h}});
out.textContent=r.status+' '+await r.text();}}catch(err){{out.textContent='Error: '+err}}}};
</script>"""
        return HTMLResponse(html)

    @mcp_app.custom_route("/download", methods=["GET"])
    async def _download(request: Request):
        if "grant" in request.query_params:
            grants = request.query_params.getlist("grant")
            if len(grants) != 1 or "path" in request.query_params:
                return JSONResponse({"code": "ORIGINAL_UNAVAILABLE", "reason": "original recovery is unavailable"},
                    status_code=404, headers=_RECOVERY_HEADERS)
            grant = download_links.expand(grants[0])
            if grant is None:
                return JSONResponse({"code": "DOWNLOAD_LINK_EXPIRED",
                    "reason": "this download link has expired or the server restarted; ask the agent for a fresh link"},
                    status_code=404, headers=_RECOVERY_HEADERS)
            return _OriginalDownloadResponse(vault_root, grant)
        response = await _download_legacy(request)
        for key, value in _RECOVERY_HEADERS.items():
            response.headers[key] = value
        return response

    async def _download_legacy(request: Request):
        if not config.enabled:
            return JSONResponse(
                {
                    "code": "DOWNLOAD_DISABLED",
                    "reason": "downloads are off: set EVERMATTER_UPLOAD_TOKEN (or configure "
                    "Cloudflare Access via EVERMATTER_CF_ACCESS_TEAM_DOMAIN + EVERMATTER_CF_ACCESS_AUD)",
                },
                status_code=503,
            )
        if not await _authorized(request, scope="download"):
            return JSONResponse(
                {"code": "UNAUTHORIZED", "reason": "missing or invalid download credential"},
                status_code=401,
            )
        who = await cf_access.in_thread(request.headers, download_principal, request, config)
        if not await auth_sessions.origin_session_active(who):
            return JSONResponse(
                {"code": "UNAUTHORIZED", "reason": "missing or invalid download credential"},
                status_code=401,
            )
        path = request.query_params.get("path", "")
        if not path.strip():
            return JSONResponse(
                {"code": "INVALID_PATH", "reason": "query param `path` (vault-relative) is required"},
                status_code=400,
            )
        # Spelled exactly as the resolver spells a path it cannot find.
        requested = path.strip().replace("\\", "/").lstrip("/")
        try:
            abs_path, rel = _download_target(vault_root, path)
            # Release gate on the download TARGET after path resolution but before
            # the response snapshot is opened or its bytes are read (design D1: the
            # transfer routes bypass `invoke_command`, so they carry the gate
            # explicitly). A download hands over the item's COMPLETE bytes, so only
            # full disclosure authorizes one — otherwise any ceiling could be
            # escaped by asking for the artifact instead of the text.
            #
            # Raised as the route's own NOT_FOUND rather than a new code, so a
            # withheld artifact is byte-identical to one that never existed:
            # a distinct "forbidden" reply would itself be an existence oracle.
            try:
                if not egress.release_allows_download(vault_root, rel, principal=who):
                    raise VaultPathError("NOT_FOUND", f"path does not exist: {rel}")
                # The grant route's pin: hydrate only after the release gate, and
                # keep eviction out until the bytes are read.
                with media_store.local_originals(vault_root, (rel,), read=True):
                    try:
                        # An ordinary file is served as it stands, and the release gate below judges its bytes.
                        snapshot = reserved_paths.read_generic_bytes(vault_root, rel)
                    except reserved_paths.ReservedPathLeafError as error:
                        if error.code != "MISSING":
                            raise
                        # A pooled filing keeps no file at its logical path, so only its shared object holds the bytes.
                        snapshot = media_store.read_original_bytes(vault_root, rel)
            except reserved_paths.ReservedPathLeafError:
                raise VaultPathError("NOT_FOUND", f"path does not exist: {rel}") from None
            except originals.RetirementUnconfirmed as error:
                # Named by the request's spelling, as NOT_FOUND is: the release gate passed only this path.
                return JSONResponse(
                    {"code": error.code, "reason": f"the Trash retirement of the original that {requested} names "
                     "could not be confirmed; empty or restore that Trash entry first"},
                    status_code=409,
                )
            except media_store.MediaStoreError as error:
                if isinstance(error, media_store.RestoreReadOnly):
                    active = await auth_sessions.origin_session_active(who)
                    # A legacy `<original>.md` page pins its original too, so the deferral names that original,
                    # whose own release the notice checks; the page path holds no evicted binding.
                    try:
                        held = Path(error.snapshot.path).resolve().relative_to(Path(vault_root).resolve()).as_posix()
                    except ValueError:
                        held = None
                    notice = await run_in_threadpool(
                        artifact_recovery.restore_notice, vault_root, held, who, expected=error.snapshot,
                    ) if active and held is not None else None
                    if not active or not await _authorized(request, scope="download", recheck=True):
                        return JSONResponse({"code": "UNAUTHORIZED", "reason": "missing or invalid download credential"},
                                            status_code=401)
                    if notice is None:
                        raise VaultPathError("NOT_FOUND", f"path does not exist: {rel}") from None
                    return _restore_read_only(notice)
                return _hydration_too_large(error) or JSONResponse(
                    {"code": "ORIGINAL_UNAVAILABLE", "reason": "the stored original is unavailable; retry later"},
                    status_code=503,
                )
            # The credential is checked again after the awaits, as the restore branch does: it can expire mid-request.
            if not await auth_sessions.origin_session_active(who) or not await _authorized(
                request, scope="download", recheck=True,
            ):
                return JSONResponse(
                    {"code": "UNAUTHORIZED", "reason": "missing or invalid download credential"},
                    status_code=401,
                )
            if not egress.release_allows_download(
                vault_root, rel, principal=who, snapshot=snapshot.data
            ):
                # The caller may see this file, so only its links are left to tell, and those one answer covers.
                if (reason := egress.download_refusal(
                        vault_root, rel, principal=who, snapshot=snapshot.data)) is not None:
                    return _link_unavailable(reason)
                raise VaultPathError("NOT_FOUND", f"path does not exist: {rel}")
        except VaultPathError as exc:
            if exc.code in ("NOT_FOUND", "NOT_A_FILE"):
                # Missing, withheld, reserved and folder all answer with ONE
                # body built from the request. On a case-insensitive filesystem
                # the resolver re-spells an existing path to its on-disk casing,
                # so echoing its spelling would tell a withheld file from a
                # missing one — and reveal what the withheld file is really
                # called. A folder is never a download, and naming it one would
                # confirm that a folder inside a withheld scope exists.
                return JSONResponse(
                    {"code": "NOT_FOUND", "reason": f"path does not exist: {requested}"},
                    status_code=404,
                )
            # A fixed reason: the resolver's own names the absolute server path
            # a traversal reached, or the target an escaping symlink points at.
            return JSONResponse(
                {"code": "INVALID_PATH", "reason": "path is not a vault-relative file path"},
                status_code=400,
            )
        filename = quote(abs_path.name, safe="")
        return Response(
            snapshot.data,
            media_type="application/octet-stream",
            headers={"content-disposition": f"attachment; filename*=utf-8''{filename}"},
        )

    return config
