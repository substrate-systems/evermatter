"""Bounded staging and persistence for client-provided remote file handles."""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import logging
import mimetypes
import os
import re
import socket
import ssl
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import partial, wraps
from pathlib import Path, PurePosixPath
from queue import Empty, Queue
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit

from . import (
    access,
    capabilities,
    duplicates,
    evidence_reuse,
    evidence_title,
    memory_refs,
    request_budget,
    sensitivity_classes,
    source_result_attribution,
    table_calls,
)
from .asr_facts import LANGUAGE_MODE_MULTILINGUAL
from .cli_ops import OpError
from .mutation_terminal import as_reused, unapplied_parts
from .preserve import (
    _ADOPTION_RECEIPT_FIELD,
    _ADOPTION_RECEIPT_FIELDS,
    _ADOPTION_RECEIPT_VERSION,
    DESTINATION_ACCEPTED_FORM,
    DuplicateArtifact,
    PreserveError,
    destination_segment_refusal,
    diarize_pin,
    disclose_retained_speaker_choice,
    preserve_stream,
    validate_raw_capture,
)
from .speech_tracks import Track, TrackDeclarationError, declaration
from .vault import (
    FrontmatterError,
    PathGuard,
    PathGuardError,
    kb_root,
    parse_frontmatter,
    read_bounded_guarded_bytes,
    read_guarded_text,
    walk_vault_md,
    with_newline,
)
from .writer_lease import (
    active_manager,
    active_mutation_request_id,
    mark_active_mutation_committed,
    parts_unconfirmed,
)

if TYPE_CHECKING:
    from . import held_uploads

MAX_FILES = 8
#: The per-file and per-call caps on a Cloud cell. The artifact broker's grants
#: carry exactly this `max_bytes`, so raising it is a gateway change. A standalone server
#: takes larger files: see `fetch_budget`.
MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_TOTAL_BYTES = MAX_FILE_BYTES
MAX_REDIRECTS = 3
_CHUNK_SIZE = 1024 * 1024
#: The longest wait for one read: a pull that receives nothing for this long has stalled.
_TIMEOUT_SECONDS = 20.0
#: The fixed allowance of one file's pull, and of one call's pulls.
_RETRIEVAL_DEADLINE_SECONDS = 20.0
_BATCH_DEADLINE_SECONDS = 60.0
#: The slowest average rate a standalone server's pull may keep beyond its fixed allowance:
#: 2 Mbit/s, below any broadband link, so only a pull that trickles or stalls runs out.
MIN_BYTES_PER_SECOND = 256 * 1024
#: A Cloud cell's default staged-file ceiling: 200 MiB is about 17 s of the 25 s that one 50 s call leaves for a
#: commit, at the ~12 MiB/s that apply measured (the batch re-reads its copy 15 times); a measured volume replaces it.
_CLOUD_ADOPTION_CEILING = 200 * 1024 * 1024
ADOPTION_CEILING_ENV = "EVERMATTER_ADOPTION_MAX_FILE_BYTES"
_MAX_FILE_ID_CHARS = 256
#: Why a hand-over of a file that was there already reports a text or field as `not_recorded`.
_PAGE_UNCHANGED = "the original was already preserved; its page is unchanged"
#: Why a hand-over reports the text of a file that its adoption leaves out as `not_recorded`.
_FILE_NOT_SELECTED = "the hand-over did not select this file, so neither the file nor its text was saved"
_MAX_CONTENT_TYPE_CHARS = 255
_MAX_ADOPTION_KEY_CHARS = 512
_MAX_ADOPTION_TRIGGER_CHARS = 64
_monotonic = time.monotonic
_log = logging.getLogger(__name__)
_DNS_WORKERS = threading.BoundedSemaphore(4)
_RETRIEVAL_WORKERS = threading.BoundedSemaphore(4)


#: The origin headers a fetch failure or a response carries to its caller: the signals that `link-acquisition` maps.
#: The artifact broker returns exactly these from an origin, so a Cloud cell reads the same signals a server reads.
# nosemgrep: ep-word-set -- the closed set of protocol header names a fetch forwards as policy signals.
SIGNAL_HEADERS = (
    "retry-after", "cf-mitigated", "www-authenticate", "tdm-reservation", "tdm-policy", "content-type", "content-length",
)
#: The closed set of causes that a `SafeFetchError` may name, set where the fetcher knows the protocol or socket fact.
# nosemgrep: ep-word-set -- closed set of fetcher fault kinds that `link_acquisition` maps to outcomes, not vocabulary.
CAUSES = frozenset({
    "dns", "not_public", "too_large", "redirects", "downgrade", "timeout", "tls", "reset", "status", "robots",
    "robots_unavailable", "tdm_reserved", "not_expected", "busy", "restarted", "cancelled",
})


class SafeFetchError(Exception):
    """A stable, content-free artifact retrieval failure.

    `cause`, `status` and `headers` carry the protocol signals of the failure (`CAUSES`, the origin's HTTP status and its
    `SIGNAL_HEADERS`), so a caller that must tell failures apart never reads the reason text.
    """

    def __init__(
        self, code: str, reason: str, *, cause: str | None = None, status: int | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.cause = cause
        self.status = status
        self.headers: dict[str, str] = dict(headers or {})


def _cause_of(error: BaseException | None) -> str | None:
    """The cause that a socket or TLS exception names; None when it names none of them."""
    if isinstance(error, ssl.SSLError):
        return "tls"
    if isinstance(error, (ConnectionResetError, BrokenPipeError, http.client.RemoteDisconnected, http.client.IncompleteRead)):
        return "reset"
    if isinstance(error, TimeoutError):  # socket.timeout is TimeoutError
        return "timeout"
    return None


def signal_headers(response: http.client.HTTPResponse) -> dict[str, str]:
    """The `SIGNAL_HEADERS` that `response` carries, lower-cased by name."""
    found = {}
    for name in SIGNAL_HEADERS:
        value = response.getheader(name)
        if value is not None:
            found[name] = value[:512]
    return found


@dataclass(frozen=True)
class FetchResponse:
    """The final successful response of a fetch, shown to its gate before one body byte is read."""

    url: str
    status: int
    headers: Mapping[str, str]
    redirects: int


@dataclass
class FetchBudget:
    max_file_bytes: int = MAX_FILE_BYTES
    max_total_bytes: int = MAX_TOTAL_BYTES
    total_bytes: int = 0
    #: Each byte a pull receives moves its deadlines `1 / min_bytes_per_second` seconds
    #: later. Zero keeps them fixed, as a cell and the artifact broker's own deadline expect.
    min_bytes_per_second: int = 0
    #: A Cloud cell's broker pulls, held to the broker grant's 100 MiB and fixed deadlines even
    #: when this budget admits session-sized held files (add-cloud-upload-sessions D5). One
    #: instance per call, so its total counts every pull of the call. None: pulls take this budget.
    pull_cap: FetchBudget | None = None

    def validate_content_length(self, length: int) -> None:
        if length < 0 or length > self.max_file_bytes or self.total_bytes + length > self.max_total_bytes:
            raise SafeFetchError("TOO_LARGE", "download exceeds the size limit", cause="too_large")

    def consume(self, size: int) -> None:
        self.validate_content_length(size)
        self.total_bytes += size

    def extended(self, deadline: float, received: int) -> float:
        """`deadline` once `received` bytes have arrived."""
        if not self.min_bytes_per_second:
            return deadline
        return deadline + received / self.min_bytes_per_second


def fetch_budget() -> FetchBudget:
    """The limits of one call's pulls on this runtime.

    A standalone server serves upload sessions, so it takes a file handle, and a
    call's handles together, as large as a session may be. It bounds a pull by a
    minimum rate rather than a fixed time: a fixed time either stops a healthy
    multi-gigabyte pull or lets a trickle run as long. A Cloud cell keeps
    the broker-bound cap and fixed deadlines — unless its session switch is on,
    when a held handle can be as large as a session commits (add-cloud-upload-sessions D5).
    Its broker pulls still go through `pull_cap`, the broker's 100 MiB and fixed deadlines.
    """
    from .cloud_cell import cloud_mode_enabled

    if cloud_mode_enabled():
        from .cloud_origin import upload_sessions_enabled

        if not upload_sessions_enabled():
            return FetchBudget()
        from .upload_sessions import max_bytes_from_env

        cap = max_bytes_from_env()
        return FetchBudget(max_file_bytes=cap, max_total_bytes=cap, pull_cap=FetchBudget())
    from .upload_sessions import max_bytes_from_env

    cap = max_bytes_from_env()
    return FetchBudget(
        max_file_bytes=cap, max_total_bytes=cap, min_bytes_per_second=MIN_BYTES_PER_SECOND
    )


def adoption_ceiling() -> int:
    """The largest staged file one adoption copies, on every runtime.

    A staged file is already on the volume, so the gateway's client-pull cap does not apply to it.
    `EVERMATTER_ADOPTION_MAX_FILE_BYTES` sets it. Without that, a Cloud cell takes `_CLOUD_ADOPTION_CEILING`
    and any other server keeps the largest upload session, as before.
    """
    raw = os.environ.get(ADOPTION_CEILING_ENV, "").strip()
    if raw.isascii() and raw.isdigit() and int(raw) > 0:
        return int(raw)
    if raw:
        _log.warning("%s is not a positive integer; using the default", ADOPTION_CEILING_ENV)
    from .cloud_cell import cloud_mode_enabled

    if cloud_mode_enabled():
        return _CLOUD_ADOPTION_CEILING
    from .upload_sessions import max_bytes_from_env

    return max_bytes_from_env()


def adoption_budget() -> FetchBudget:
    """An adoption-keyed call's limits: this runtime's deadlines with the cell cap on every server,
    because replaying the call re-verifies the stored file in memory."""
    return replace(fetch_budget(), max_file_bytes=MAX_FILE_BYTES, max_total_bytes=MAX_TOTAL_BYTES)


@dataclass(frozen=True)
class StagedArtifact:
    file_id: str
    path: Path
    size: int
    sha256: str
    content_type: str | None
    filename: str
    #: The claimed hold behind a local client's held upload, so a command that
    #: stores nothing can put it back.
    held: object | None = None
    diarize: bool | None = None
    #: The declaration of tracks the file handle gave, read before anything is written (`speech_tracks.declaration`).
    tracks: tuple[Track, ...] | None = None
    #: The file handle's `download_url` as the call sent it, which a kept save's stored call names.
    reference: str = ""
    #: The pinned file of a kept save that a redeem staged: its row owns the bytes.
    pinned: str | None = None
    #: The ticket status follows the upload from its hold through pinned custody.
    upload_status: str | None = None


@dataclass(frozen=True)
class AdoptionEnvelope:
    """Validated semantic selection supplied by the active agent."""

    key_digest: str
    trigger: str
    selected_file_id: str

    def seed(self, *, lane: str, destination: str) -> dict[str, object]:
        return {
            "key_digest": self.key_digest,
            "trigger": self.trigger,
            "selected_file_id": self.selected_file_id,
            "lane": lane,
            "destination": destination,
        }


@dataclass(frozen=True)
class AdoptionReceiptSnapshot:
    """One parsed portable receipt bound to the exact page bytes read."""

    receipt: dict[str, object]
    page_guard: PathGuard
    source_ref: str | None = None


def remaining_retrieval_timeout(
    deadline: float, *, clock: Callable[[], float] | None = None
) -> float:
    """Return the remaining absolute retrieval budget or fail content-free."""
    remaining = deadline - (clock or _monotonic)()
    if remaining <= 0:
        raise SafeFetchError("SAFE_FETCH_FAILED", "download retrieval timed out", cause="timeout")
    return min(_TIMEOUT_SECONDS, remaining)


def _cancel_connection(connection: http.client.HTTPConnection) -> None:
    """Interrupt a timed-out HTTP response before its buffered reader is closed."""
    sock = connection.sock
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except (AttributeError, OSError):
            pass
        try:
            sock.close()
        except (AttributeError, OSError):
            pass
    try:
        connection.close()
    except (OSError, http.client.HTTPException):
        pass


def _bounded_retrieval_call(
    operation: Callable[[], object], *, deadline: float, cancel: Callable[[], None] | None = None,
    slots: threading.BoundedSemaphore | None = None, longest: float | None = None,
) -> object:
    """Run a blocking HTTP operation within the remaining wall-clock budget.

    A caller with other traffic brings its own `slots`, so that it never holds up the file and link fetches, and
    `longest` when its peer may take more time than an origin.
    """
    def timed_out() -> SafeFetchError:
        if cancel is not None:
            try:
                cancel()
            except (AttributeError, OSError, http.client.HTTPException):
                pass
        return SafeFetchError("SAFE_FETCH_FAILED", "download retrieval timed out", cause="timeout")

    try:
        return request_budget.bounded_blocking_call(
            operation, remaining=lambda: min(longest or _TIMEOUT_SECONDS, deadline - _monotonic()),
            slots=slots or _RETRIEVAL_WORKERS,
        )
    except TimeoutError as error:
        raise timed_out() from error


def validate_download_url(value: object):
    """Parse an HTTPS download URL without ever reflecting it into errors."""
    try:
        parsed = urlsplit(str(value))
        _ = parsed.port
    except (TypeError, ValueError) as error:
        raise SafeFetchError("SAFE_FETCH_FAILED", "download URL is not allowed") from error
    if parsed.scheme.lower() != "https":
        raise SafeFetchError("SAFE_FETCH_FAILED", "download URL must use HTTPS")
    if not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.fragment:
        raise SafeFetchError("SAFE_FETCH_FAILED", "download URL is not allowed")
    try:
        parsed.hostname.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise SafeFetchError("SAFE_FETCH_FAILED", "download URL is not allowed") from error
    return parsed


def validate_redirect_url(current_url: str, location: str):
    """Resolve and validate one redirect target under the same hostile-input rules.

    A fragment is never sent to an origin, so one on the target is dropped, not refused; a hop
    from https to plain http is refused under its own cause rather than as a malformed URL.
    """
    resolved = urljoin(current_url, location)
    parts = urlsplit(resolved)
    if parts.scheme.lower() == "http" and urlsplit(current_url).scheme.lower() == "https":
        # `downgrade` names the cause for every caller; the link path's own wording comes from classify.
        raise SafeFetchError("SAFE_FETCH_FAILED", "download URL must use HTTPS", cause="downgrade")
    return validate_download_url(parts._replace(fragment="").geturl())


def _bounded_resolve(
    resolver: Callable[[], list[str]], *, deadline: float, slots: threading.BoundedSemaphore | None = None
) -> list[str]:
    """Bound one blocking resolver call without retaining unbounded workers."""
    workers = slots or _DNS_WORKERS
    timeout = remaining_retrieval_timeout(deadline)
    if not workers.acquire(timeout=timeout):
        raise SafeFetchError("SAFE_FETCH_FAILED", "download destination could not be resolved", cause="timeout")
    result: Queue[tuple[bool, object]] = Queue(maxsize=1)

    def _resolve() -> None:
        try:
            result.put((True, resolver()))
        except Exception as error:  # noqa: BLE001 - normalized below
            result.put((False, error))
        finally:
            workers.release()

    threading.Thread(target=_resolve, daemon=True).start()
    try:
        succeeded, value = result.get(timeout=remaining_retrieval_timeout(deadline))
    except Empty as error:
        raise SafeFetchError("SAFE_FETCH_FAILED", "download destination could not be resolved", cause="timeout") from error
    if not succeeded:
        raise SafeFetchError("SAFE_FETCH_FAILED", "download destination could not be resolved", cause="dns") from value
    return value  # type: ignore[return-value]


def resolve_public_addresses(
    host: str,
    port: int,
    *,
    resolver: Callable[..., list[str]] | None = None,
    deadline: float | None = None,
    slots: threading.BoundedSemaphore | None = None,
) -> tuple[str, ...]:
    """Return DNS answers only when every answer is globally routable."""
    def resolve() -> list[str]:
        if resolver is None:
            return [entry[4][0] for entry in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
        return resolver(host, port)

    try:
        answers = _bounded_resolve(resolve, deadline=deadline, slots=slots) if deadline is not None else resolve()
    except OSError as error:
        raise SafeFetchError("SAFE_FETCH_FAILED", "download destination could not be resolved", cause="dns") from error
    public: list[str] = []
    try:
        for answer in answers:
            address = ipaddress.ip_address(answer)
            if not address.is_global:
                raise SafeFetchError("SAFE_FETCH_FAILED", "download destination is not public", cause="not_public")
            rendered = str(address)
            if rendered not in public:
                public.append(rendered)
    except (TypeError, ValueError) as error:
        raise SafeFetchError("SAFE_FETCH_FAILED", "download destination is not public", cause="not_public") from error
    if not public:
        raise SafeFetchError("SAFE_FETCH_FAILED", "download destination is not public", cause="not_public")
    return tuple(public)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a validated address while retaining the URL hostname for TLS."""

    def __init__(
        self, address: str, port: int, *, server_hostname: str, timeout: float
    ) -> None:
        super().__init__(address, port=port, timeout=timeout, context=ssl.create_default_context())
        self._server_hostname = server_hostname

    def connect(self) -> None:
        self.sock = socket.create_connection((self.host, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self._server_hostname)


def fallback_filename(sha256: str, content_type: str | None) -> str:
    """Generate a deterministic, sanitized filename for unnamed attachments."""
    extension = mimetypes.guess_extension((content_type or "").split(";", 1)[0].strip()) or ".bin"
    return f"attachment-{sha256[:16]}.{extension.lstrip('.')}"


def _file_id(file: Mapping[str, object]) -> str:
    value = file.get("file_id")
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > _MAX_FILE_ID_CHARS:
        raise SafeFetchError("INVALID_FILE", "file_id is required")
    return value.strip()


def _content_type(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SafeFetchError("INVALID_FILE", "content type is invalid")
    content_type = value.split(";", 1)[0].strip() or None
    if content_type is not None and len(content_type) > _MAX_CONTENT_TYPE_CHARS:
        raise SafeFetchError("INVALID_FILE", "content type is invalid")
    return content_type


def _validate_destination(scope: str, category: str) -> None:
    """Refuse a malformed destination before a single handle is fetched.

    A whole-call refusal rather than per-file rows: the destination is one
    property of the call, not of any file in it, and a caller that mistyped it
    has nothing to salvage from a partial batch.
    """
    for field, value in (("scope", scope), ("category", category)):
        reason = destination_segment_refusal(value, field=field)
        if reason is not None:
            raise OpError(
                "INVALID_PRESERVE",
                reason,
                "Supply the segment as one path segment and nest with `category`.",
                details={
                    "field": field,
                    "reason": reason,
                    "accepted_form": DESTINATION_ACCEPTED_FORM,
                },
            )


def _yaml_page_path_safe(value: str) -> bool:
    return not any(
        0x7F <= ord(char) <= 0x9F or ord(char) in {0x2028, 0x2029}
        for char in value
    )


def _redeem_held(
    file: Mapping[str, object], budget: FetchBudget, *, vault_root: Path | None, lane: str | None,
    batch_part: str | None = None,
) -> StagedArtifact:
    """Claim a local client's held upload instead of fetching anything."""
    from . import held_uploads, upload_handoff

    _file_id(file)  # refused before the claim
    if vault_root is None:
        raise SafeFetchError("HELD_UPLOAD_UNAVAILABLE", held_uploads.UNAVAILABLE_REASON)
    try:
        held = held_uploads.redeem(
            vault_root,
            str(file.get("download_url")),
            lane=lane,
            admit=budget.validate_content_length,
            **({"batch_part": batch_part} if batch_part is not None else {}),
        )
    except held_uploads.HeldUploadError as error:
        raise SafeFetchError(error.code, error.reason) from None
    if (status := _status_of(held)) is not None:
        # Claimed and not yet stored: the status reads as running, never as an expired hold.
        upload_handoff.mark_redeeming(vault_root, status)
    try:
        budget.consume(held.size)
        return _held_artifact(file, held)
    except BaseException:
        if held_uploads.restore(vault_root, held) and status is not None:
            upload_handoff.mark_held_again(vault_root, status, float(held.record["expires"]))
        raise


def _held_artifact(file: Mapping[str, object], held: held_uploads.Redeemed) -> StagedArtifact:
    content_type = held.content_type or _content_type(file.get("mime_type"))
    filename = (
        str(file.get("file_name") or "").strip()
        or held.filename
        or fallback_filename(held.sha256, content_type)
    )
    return StagedArtifact(
        _file_id(file), held.path, held.size, held.sha256, content_type, filename, held=held,
        upload_status=_status_of(held),
    )


def peek_held(vault_root: Path, file: Mapping[str, object], *, lane: str) -> StagedArtifact | None:
    """The file that a live held upload would stage, without a claim. None for a handle that says more of its file."""
    from . import held_uploads

    if file.get("diarize") is not None or file.get("tracks") is not None:
        return None
    held = held_uploads.peek(vault_root, file.get("download_url"), lane=lane)
    return None if held is None else _held_artifact(file, held)


def _release_staged(
    vault_root: Path, staged: Mapping[int, StagedArtifact], outcomes: list[dict | None], *, release_batch: bool = False,
) -> None:
    """Remove staged bytes, putting back each claimed hold whose file was not stored.

    A hold is spent only by storing its file (or finding it already stored); a
    per-file failure after the claim leaves the handle redeemable until expiry.
    An unstored file of a covered save waits for the save's exit instead, whose
    kept row takes it as a pinned file (`write_intake_pins`).
    """
    from . import upload_handoff, write_intake_pins

    for index, artifact in staged.items():
        outcome = outcomes[index] if index < len(outcomes) else None
        stored = outcome is not None and outcome.get("outcome") in {"stored", "replayed"}
        receipt = _stored_receipt(artifact, outcome) if stored else None
        if getattr(artifact.held, "batch", False) and not release_batch:
            continue
        if artifact.pinned is not None:
            if receipt is not None and artifact.upload_status is not None:
                # The intake row can be redeemed before the original arrival finishes publishing its answer.
                upload_handoff.update_status(vault_root, artifact.upload_status, state="saved", receipt=receipt)
            continue  # the kept row releases the pinned bytes
        release = partial(_release_one, vault_root, artifact, receipt)
        if receipt is not None and artifact.reference:
            write_intake_pins.note_stored(write_intake_pins.Stored(
                artifact.reference, artifact.sha256, receipt,
            ))
        waiting = write_intake_pins.Waiting(
            artifact.reference, artifact.path, artifact.size, artifact.sha256,
            artifact.content_type, artifact.filename, release, artifact.upload_status, _hold_of(artifact),
        )
        if not stored and artifact.reference and write_intake_pins.defer(waiting):
            continue
        release()


def _hold_of(artifact: StagedArtifact) -> Mapping[str, str] | None:
    """The ownership fields of the hold that an artifact was claimed from, if it was claimed from one."""
    from . import held_uploads

    record = artifact.held.record if artifact.held is not None else None
    return (held_uploads.owner_fields(record) or None) if isinstance(record, Mapping) else None


def _release_one(vault_root: Path, artifact: StagedArtifact, receipt: dict[str, object] | None) -> None:
    """Remove a stored file's staged bytes, or put an unstored hold back; its upload status says which."""
    from . import held_uploads, upload_handoff

    status = artifact.upload_status
    try:
        if artifact.held is not None and receipt is None:
            if held_uploads.restore(vault_root, artifact.held) and status is not None:
                upload_handoff.mark_held_again(vault_root, status, float(artifact.held.record["expires"]))
        elif getattr(artifact.held, "batch", False):
            held_uploads.spend_batch(artifact.held)
        else:
            artifact.path.unlink(missing_ok=True)
    except OSError:
        pass
    if receipt is not None and status is not None:
        # Every save of a hold marks its status, so a hold gone with no `saved` status can only have expired.
        upload_handoff.mark_saved(vault_root, status, receipt)


def _stored_receipt(
    artifact: StagedArtifact, outcome: Mapping[str, object]
) -> dict[str, object]:
    """Where a stored file is now, as its receipt names it: a Source page or its original."""
    path = outcome.get("page") or outcome.get("stored_path")
    return {
        key: value
        for key, value in (
            ("file_id", artifact.file_id), ("ref", outcome.get("ref")), ("path", path),
            ("page", outcome.get("page")), ("sidecar_path", outcome.get("sidecar_path")),
            ("stored_path", outcome.get("stored_path")), ("cite", outcome.get("cite")),
            ("state", outcome.get("state") if reused_copy(outcome) else None),
            ("hash", outcome.get("hash")), ("hash_algorithm", outcome.get("hash_algorithm")),
        )
        if value
    }


def _status_of(held: object) -> str | None:
    record = getattr(held, "record", None)
    status = record.get("status") if isinstance(record, Mapping) else None
    return status if isinstance(status, str) else None


def _stage_pinned(
    file: Mapping[str, object], budget: FetchBudget, *, vault_root: Path | None
) -> StagedArtifact:
    """Stage a kept save's pinned file for the redeem that runs now; its bytes stay in place."""
    from . import write_intake_pins

    if vault_root is None:
        raise SafeFetchError("KEPT_FILE_UNAVAILABLE", _KEPT_FILE_UNAVAILABLE)
    try:
        pinned = write_intake_pins.resolve(vault_root, str(file.get("download_url")))
    except write_intake_pins.Unavailable:
        raise SafeFetchError("KEPT_FILE_UNAVAILABLE", _KEPT_FILE_UNAVAILABLE) from None
    budget.validate_content_length(pinned.size)
    budget.consume(pinned.size)
    content_type = pinned.content_type or _content_type(file.get("mime_type"))
    filename = (
        str(file.get("file_name") or "").strip()
        or pinned.filename
        or fallback_filename(pinned.sha256, content_type)
    )
    return StagedArtifact(
        _file_id(file), pinned.path, pinned.size, pinned.sha256, content_type, filename,
        pinned=pinned.id, upload_status=pinned.status,
    )


_NO_ADDRESS = (
    "the app sent no web address for this file, so its bytes did not arrive. If you run shell commands on the computer that "
    "holds it, save again with upload={path} in place of files. Else save again with upload={}, and in the same answer say "
    "that the file is not kept yet and give the person the link"
)
_KEPT_FILE_UNAVAILABLE = "this kept file is no longer kept: attach the file again"


def stage_artifact(
    file: Mapping[str, object],
    budget: FetchBudget,
    *,
    batch_deadline: float | None = None,
    vault_root: Path | None = None,
    lane: str | None = None,
    index: int = 0,
    directory: Path | None = None,
    reserve_bytes: Callable[[int], None] | None = None,
    batch_part: str | None = None,
) -> StagedArtifact:
    """Download one handle to a private temporary file before vault mutation.

    A local client's held upload (`evermatter-held:`) is claimed from machine-local
    state instead; it never reaches the network code below.
    """
    from . import write_intake_pins
    from .cloud_cell import cloud_mode_enabled
    from .held_uploads import is_held_reference

    diarize = file.get("diarize")
    if diarize is not None and not isinstance(diarize, bool):
        raise SafeFetchError("INVALID_FILE", "diarize must be true or false")
    tracks = _declared_tracks(file.get("tracks"))
    pinned_input = write_intake_pins.is_handle(file.get("download_url"))
    held_input = is_held_reference(file.get("download_url"))
    address = str(file.get("download_url") or "")
    if not (held_input or pinned_input) and ("://" not in address or address.lower().startswith("file:")):
        # The app that holds the file did not put its address in place of the path or name that the assistant wrote.
        raise SafeFetchError("INVALID_FILE", _NO_ADDRESS)
    cloud = not (held_input or pinned_input) and cloud_mode_enabled()
    if directory is not None and (held_input or pinned_input or cloud):
        raise SafeFetchError("INTAKE_INPUTS_UNAVAILABLE", "this original has no intake custody handoff")
    if pinned_input:
        artifact = _stage_pinned(file, budget, vault_root=vault_root)
    elif held_input:
        artifact = _redeem_held(file, budget, vault_root=vault_root, lane=lane, batch_part=batch_part)
    elif cloud:
        from .cloud_artifact_transport import stage_cloud_artifact

        pull = budget.pull_cap or budget
        artifact = stage_cloud_artifact(
            file, pull, index=index, lane=lane, batch_deadline=batch_deadline
        )
        if pull is not budget:
            # The pull counted itself against the broker's cap; the call's own total counts it too.
            budget.consume(artifact.size)
    elif directory is None:
        artifact = stage_direct_artifact(file, budget, batch_deadline=batch_deadline)
    else:
        artifact = stage_direct_artifact(
            file, budget, batch_deadline=batch_deadline, directory=directory, reserve_bytes=reserve_bytes,
            staging_vault=vault_root,
        )
    if diarize is not None:
        artifact = replace(artifact, diarize=diarize)
    if isinstance(file.get("download_url"), str):
        artifact = replace(artifact, reference=file["download_url"])
    return artifact if tracks is None else replace(artifact, tracks=tracks)


def _declared_tracks(value: object) -> tuple[Track, ...] | None:
    """A file handle's declaration of tracks, read; a refusal names what to change."""
    if value is None:
        return None
    try:
        tracks = declaration(value)
    except TrackDeclarationError as error:
        raise SafeFetchError("INVALID_FILE", str(error)) from error
    if not tracks:
        raise SafeFetchError(
            "INVALID_FILE", "declare at least one track, or omit tracks; to clear a declaration, reprocess with tracks: []"
        )
    return tracks


def stage_direct_artifact(
    file: Mapping[str, object],
    budget: FetchBudget,
    *,
    batch_deadline: float | None = None,
    allowed_ports: frozenset[int] | None = None,
    cancelled: threading.Event | None = None,
    directory: Path | None = None,
    reserve_bytes: Callable[[int], None] | None = None,
    staging_vault: Path | None = None,
    user_agent: str | None = None,
    max_redirects: int = MAX_REDIRECTS,
    final_redirect_limit: Callable[[str | None], int] | None = None,
    gate: Callable[[FetchResponse], int | None] | None = None,
    redirect_gate: Callable[[FetchResponse], None] | None = None,
    truncate: bool = False,
) -> StagedArtifact:
    """Canonical safe fetch, also used by the isolated artifact broker.

    A link fetch (`link-acquisition`) adds six optional arguments. `user_agent` names the fetcher to the origin.
    `max_redirects` is the most redirects the loop follows; `final_redirect_limit` then takes the final response's
    content type and returns how many of them that response may have taken, because a podcast enclosure passes more
    measurement redirects than a page and the type is known only at the end. `gate` sees the final successful
    response before one body byte is read, and returns a byte cap to enforce while streaming — a cap of zero stages
    an empty artifact and reads no body — or raises. `redirect_gate` sees each hop's target and the redirect
    response's signals before the hop is requested, and ends the fetch by raising. `truncate` cuts a body at the
    budget instead of failing, for a reader that takes a prefix, as a crawler takes a cut robots.txt.
    """
    file_id = _file_id(file)
    current_url = str(file.get("download_url") or "")
    redirects = 0
    destination: Path | None = None
    file_deadline = _monotonic() + _RETRIEVAL_DEADLINE_SECONDS
    call_deadline = batch_deadline or float("inf")
    # The call keeps the time its earlier files earned.
    deadline = min(file_deadline, budget.extended(call_deadline, budget.total_bytes))
    try:
        while True:
            if cancelled is not None and cancelled.is_set():
                raise SafeFetchError("SAFE_FETCH_FAILED", "download retrieval cancelled")
            remaining_retrieval_timeout(deadline)
            parsed = validate_download_url(current_url)
            host = (parsed.hostname or "").encode("idna").decode("ascii")
            port = parsed.port or 443
            if allowed_ports is not None and port not in allowed_ports:
                raise SafeFetchError("SAFE_FETCH_FAILED", "download port is not allowed")
            addresses = resolve_public_addresses(host, port, deadline=deadline)
            remaining_retrieval_timeout(deadline)
            target = parsed.path or "/"
            if parsed.query:
                target += f"?{parsed.query}"
            response = None
            selected_connection = None
            last_error: Exception | None = None
            for address in addresses:
                connection = _PinnedHTTPSConnection(
                    address,
                    port,
                    server_hostname=host,
                    timeout=remaining_retrieval_timeout(deadline),
                )
                try:
                    connection.putrequest("GET", target, skip_host=True, skip_accept_encoding=True)
                    host_header = host if port == 443 else f"{host}:{port}"
                    connection.putheader("Host", host_header)
                    connection.putheader("Accept-Encoding", "identity")
                    if user_agent is not None:
                        connection.putheader("User-Agent", user_agent)
                    connection.endheaders()
                    response = _bounded_retrieval_call(
                        connection.getresponse,
                        deadline=deadline,
                        cancel=partial(_cancel_connection, connection),
                    )
                    selected_connection = connection
                    remaining_retrieval_timeout(deadline)
                    break
                except SafeFetchError:
                    _cancel_connection(connection)
                    if response is not None:
                        response.close()
                    connection.close()
                    raise
                except (OSError, ssl.SSLError, http.client.HTTPException) as error:
                    last_error = error
                    connection.close()
            if response is None:
                raise SafeFetchError(
                    "SAFE_FETCH_FAILED", "download could not be retrieved", cause=_cause_of(last_error)
                ) from last_error
            status = response.status
            if status in {301, 302, 303, 307, 308}:
                location = response.getheader("Location")
                signals = signal_headers(response)
                response.close()
                selected_connection.close()
                if not location or redirects >= max_redirects:
                    raise SafeFetchError("SAFE_FETCH_FAILED", "download redirected too many times", cause="redirects")
                parsed_next = validate_redirect_url(current_url, location)
                if redirect_gate is not None:
                    redirect_gate(FetchResponse(parsed_next.geturl(), status, signals, redirects + 1))
                current_url = parsed_next.geturl()
                redirects += 1
                continue
            if not 200 <= status < 300:
                signals = signal_headers(response)
                response.close()
                selected_connection.close()
                raise SafeFetchError(
                    "SAFE_FETCH_FAILED", "download response was not successful", cause="status", status=status,
                    headers=signals,
                )
            content_length = response.getheader("Content-Length")
            try:
                response_content_type = _content_type(response.getheader("Content-Type"))
            except SafeFetchError:
                response.close()
                selected_connection.close()
                raise
            try:
                if final_redirect_limit is not None and redirects > final_redirect_limit(response_content_type):
                    raise SafeFetchError("SAFE_FETCH_FAILED", "download redirected too many times", cause="redirects")
                cap = None if gate is None else gate(
                    FetchResponse(current_url, status, signal_headers(response), redirects)
                )
            except BaseException:
                response.close()
                selected_connection.close()
                raise
            if cap is not None:
                budget.max_file_bytes = min(budget.max_file_bytes, cap)
            declared_size: int | None = None
            if cap == 0:
                # The row the gate picked keeps no body: an empty staged artifact stands for it, and nothing is read.
                response.close()
                selected_connection.close()
                fd, raw_path = tempfile.mkstemp(
                    prefix="exomem-artifact-", **({} if directory is None else {"dir": directory}))
                empty = Path(raw_path)
                try:
                    os.chmod(empty, 0o600)
                except OSError:
                    pass
                os.close(fd)
                empty_digest = hashlib.sha256().hexdigest()
                content_type = response_content_type or _content_type(file.get("mime_type"))
                filename = str(file.get("file_name") or "").strip() or fallback_filename(
                    empty_digest, content_type)
                return StagedArtifact(file_id, empty, 0, empty_digest, content_type, filename)
            if content_length is not None and not truncate:
                try:
                    declared_size = int(content_length)
                    budget.validate_content_length(declared_size)
                except (ValueError, SafeFetchError) as error:
                    response.close()
                    selected_connection.close()
                    if isinstance(error, SafeFetchError):
                        raise
                    raise SafeFetchError("SAFE_FETCH_FAILED", "download response is invalid") from error
            destination_dir = {} if directory is None else {"dir": directory}
            fd, raw_path = tempfile.mkstemp(prefix="exomem-artifact-", **destination_dir)
            destination = Path(raw_path)
            try:
                os.chmod(destination, 0o600)
            except OSError:
                pass
            digest = hashlib.sha256()
            written = 0
            try:
                try:
                    with os.fdopen(fd, "wb") as output:
                        sink = output
                        if staging_vault is not None:
                            from .media_capacity import MeteredSink

                            sink = MeteredSink(staging_vault, output, device=os.fstat(output.fileno()).st_dev,
                                               size=declared_size or budget.max_file_bytes)
                        while True:
                            if cancelled is not None and cancelled.is_set():
                                raise SafeFetchError("SAFE_FETCH_FAILED", "download retrieval cancelled")
                            if selected_connection.sock is not None:
                                selected_connection.sock.settimeout(remaining_retrieval_timeout(deadline))
                            block = _bounded_retrieval_call(
                                partial(response.read, _CHUNK_SIZE),
                                deadline=deadline,
                                cancel=partial(_cancel_connection, selected_connection),
                            )
                            remaining_retrieval_timeout(deadline)
                            if not block:
                                break
                            if truncate and written + len(block) > budget.max_file_bytes:
                                # A prefix reader takes a cut file: stop at the budget rather than fail.
                                block = block[: budget.max_file_bytes - written]
                                written += len(block)
                                digest.update(block)
                                sink.write(block)
                                break
                            written += len(block)
                            budget.validate_content_length(written)
                            if reserve_bytes is not None:
                                reserve_bytes(len(block))
                            digest.update(block)
                            sink.write(block)
                            deadline = min(
                                budget.extended(file_deadline, written),
                                budget.extended(call_deadline, budget.total_bytes + written),
                            )
                except SafeFetchError:
                    _cancel_connection(selected_connection)
                    raise
            finally:
                response.close()
                selected_connection.close()
            if declared_size is not None and written != declared_size:
                raise SafeFetchError(
                    "SAFE_FETCH_FAILED", "download Content-Length did not match streamed bytes"
                )
            budget.consume(written)
            content_type = response_content_type or _content_type(file.get("mime_type"))
            filename = str(file.get("file_name") or "").strip() or fallback_filename(
                digest.hexdigest(), content_type
            )
            return StagedArtifact(file_id, destination, written, digest.hexdigest(), content_type, filename)
    except (OSError, http.client.HTTPException) as error:
        if destination is not None:
            destination.unlink(missing_ok=True)
        raise SafeFetchError("SAFE_FETCH_FAILED", "download could not be retrieved", cause=_cause_of(error)) from error
    except BaseException:
        if destination is not None:
            destination.unlink(missing_ok=True)
        raise


def _failed(file_id: str, error: SafeFetchError | PreserveError) -> dict[str, str]:
    # Whole: these reasons are our own texts, and the way out stands at their end.
    reason = "artifact already exists" if error.code == "ARTIFACT_EXISTS" else error.reason
    return {"file_id": file_id, "outcome": "failed", "code": error.code, "reason": reason}


#: Once any file commits, the batch's identity is settled and a repeat of the identical call
#: replays it, so a busy file is retried by a new call that names only the failed files.
_BUSY_FILE_REASON = (
    "The boundary was busy; this file was not stored. "
    "Retry it in a new call that names only the failed files."
)


def _busy_failed(file_id: str) -> dict[str, str]:
    """A file's commit refused before it began: failed with the retryable busy code, so the batch keeps its other files."""
    return {"file_id": file_id, "outcome": "failed", "code": "MUTATION_BUSY", "reason": _BUSY_FILE_REASON}


def _refused_before_commit(error: OpError, *, body_started: bool) -> bool:
    # `_mutation_busy` reports committed false even when raised after the canonical commit
    # (e.g. at catalog publication), so only a busy raised before the file's body ran is safe.
    return (
        not body_started
        and error.code == "MUTATION_BUSY"
        and error.details.get("committed") is False
    )


def store_busy_refusal(error: OpError, *, several: bool = True) -> OpError:
    """Add a file capture's resend answer to a collection-store busy refusal, keeping its own remedy.

    Among several files it claims nothing about what was saved: the store's `committed: false` covers its one
    refused call, not the files that the capture committed before it, so the refusal carries `committed: null`.
    A capture of one file has no earlier file, so the store's own `committed: false` stays: the arrival save reads
    it as a refusal that kept nothing and retries it, where `null` would make it "not known yet".
    """
    if error.code != "COLLECTION_STORE_BUSY":
        return error
    resend = "Send the same files again; a file already kept comes back `already_stored`."
    details = {**error.details, "committed": None} if several else dict(error.details)
    return OpError(error.code, f"{error.message} — {resend}", details=details,
                   remediation=" ".join(part for part in (error.remediation, resend) if part))


@contextmanager
def batch_refusal(files: object, adoption: object = None) -> Iterator[None]:
    """Answer a refusal of a capture batch the way its command does, for `capture_source` and `preserve_artifacts`.

    A store-busy refusal gets its resend answer (`store_busy_refusal`). Several files commit one by one, so one
    that fails after a commit leaves which of them it stored unconfirmed (`writer_lease.parts_unconfirmed`). That
    wrap stays outside the capture's own refusal, which the intake seam reads as its cause to keep the other files.
    An adoption call sends the whole list but stores only the file it selects, so its list is never several parts.
    """
    several = isinstance(files, list) and len(files) > 1 and adoption is None
    with parts_unconfirmed() if several else nullcontext():
        try:
            yield
        except OpError as error:
            raise store_busy_refusal(error, several=several) from error


#: The three terminal states one preserved file can end in. `outcome` mirrors
#: them for one release -- an existing client branching on `stored`/`failed`
#: keeps working, and `already_stored` reports `outcome="stored"` beside a
#: `duplicate_of` naming what was already there.
_PRESERVE_STATES = ("stored", "already_stored", "failed")


def _batch_result(rows: list[dict | None]) -> dict:
    """One ordered outcome per input file, each with a terminal state."""
    files: list[dict] = []
    for row in rows:
        if row is None:
            continue
        files.append(row if "state" in row else {**row, "state": row["outcome"]})
    return _unless_written({
        "files": files,
        "summary": {
            state: sum(row["state"] == state for row in files) for state in _PRESERVE_STATES
        },
    })


def _bounded_file_id(file: object) -> str:
    if not isinstance(file, Mapping):
        return ""
    value = file.get("file_id")
    return value[:_MAX_FILE_ID_CHARS] if isinstance(value, str) else ""


def _validate_adoption(value: object) -> AdoptionEnvelope:
    if not isinstance(value, Mapping) or set(value) != {"key", "trigger", "selected_file_id"}:
        raise SafeFetchError(
            "INVALID_ADOPTION",
            "adoption must contain exactly key, trigger, and selected_file_id",
        )
    key = value.get("key")
    trigger = value.get("trigger")
    selected_file_id = value.get("selected_file_id")
    if (
        not isinstance(key, str)
        or not key
        or key != key.strip()
        or len(key) > _MAX_ADOPTION_KEY_CHARS
        or any(ord(char) < 32 for char in key)
    ):
        raise SafeFetchError("INVALID_ADOPTION", "adoption key is invalid")
    try:
        encoded_key = key.encode("utf-8")
    except UnicodeEncodeError as error:
        raise SafeFetchError("INVALID_ADOPTION", "adoption key is invalid") from error
    if (
        not isinstance(trigger, str)
        or not trigger.strip()
        or len(trigger.strip()) > _MAX_ADOPTION_TRIGGER_CHARS
        or any(ord(char) < 32 for char in trigger)
    ):
        raise SafeFetchError("INVALID_ADOPTION", "adoption trigger is invalid")
    try:
        selected = _file_id({"file_id": selected_file_id})
    except SafeFetchError as error:
        raise SafeFetchError("INVALID_ADOPTION", "selected_file_id is invalid") from error
    return AdoptionEnvelope(
        key_digest=hashlib.sha256(encoded_key).hexdigest(),
        trigger=trigger.strip(),
        selected_file_id=selected,
    )


def _selected_index(files: list[Mapping[str, object]], envelope: AdoptionEnvelope) -> int:
    selected_index: int | None = None
    for index, file in enumerate(files):
        if not isinstance(file, Mapping):
            continue
        try:
            file_id = _file_id(file)
        except SafeFetchError:
            continue
        if file_id == envelope.selected_file_id:
            if selected_index is not None:
                raise SafeFetchError(
                    "INVALID_ADOPTION",
                    "selected_file_id must match exactly one supplied handle",
                )
            selected_index = index
    if selected_index is None:
        raise SafeFetchError(
            "INVALID_ADOPTION",
            "selected_file_id must match exactly one supplied handle",
        )
    return selected_index


def _adoption_error_result(
    files: list[Mapping[str, object]], error: SafeFetchError | PreserveError
) -> dict:
    outcomes = [_failed(_bounded_file_id(file), error) for file in files[:MAX_FILES]]
    summary = {"stored": 0, "failed": len(files)}
    if len(files) > len(outcomes):
        summary["omitted"] = len(files) - len(outcomes)
    return {"files": outcomes, "summary": summary}


def _oversized_adoption_result(
    files: list[Mapping[str, object]],
    envelope: AdoptionEnvelope,
    selected_index: int,
) -> dict:
    represented = list(range(MAX_FILES))
    if selected_index >= MAX_FILES:
        represented[-1] = selected_index
    error = SafeFetchError("TOO_MANY_FILES", "too many files in one request")
    outcomes = [
        _failed(envelope.selected_file_id, error)
        if index == selected_index
        else {"file_id": _bounded_file_id(files[index]), "outcome": "unselected"}
        for index in represented
    ]
    return {
        "files": outcomes,
        "summary": {
            "stored": 0,
            "replayed": 0,
            "failed": 1,
            "unselected": len(files) - 1,
            "omitted": len(files) - len(outcomes),
        },
    }


def _adoption_outcomes(
    files: list[Mapping[str, object]], selected_index: int
) -> list[dict[str, object] | None]:
    return [
        None
        if index == selected_index
        else {"file_id": _bounded_file_id(file), "outcome": "unselected"}
        for index, file in enumerate(files)
    ]


def _wrote(duplicate: DuplicateArtifact | None) -> bool:
    """Whether storing a file changed the vault: a miss stores it, and a reuse that adds a family edits its page."""
    return duplicate is None or duplicate.family_added


def _unless_written(result: dict) -> dict:
    """`result` as the settled reuse terminal reads it when no row stored a file, added a family or restored a member blob, and one reused or replayed a copy.

    A call that wrote nothing reports `mutated: false` and is never marked committed, so the reply states the outcome
    and carries no durable-write text.
    """
    # Only Source-bound rows contribute; Evidence and calls outside a capture frame remain unchanged.
    if source_result_attribution.active():
        for row in result.get("files") or ():
            refs = source_result_attribution.recipe(row).sources
            state = row.get("state", row.get("outcome"))
            summary = result.get("summary")
            if refs and isinstance(summary, dict) and state in summary:
                source_result_attribution.bind(summary, refs, paths=((state,),), action="count")
    reused = False
    for row in result.get("files") or ():
        if row.get("outcome") == "stored" and not reused_copy(row):
            return result
        reused = reused or row.get("outcome") == "stored" or row.get("outcome") == "replayed"
    return as_reused(result) if reused else result


def reused_copy(row: Mapping[str, object]) -> bool:
    """Whether a file row found its exact bytes already saved and wrote nothing: no family added, no member restored."""
    return (row.get("state") == "already_stored" and not row.get("family_added")
            and not (row.get("archive") or {}).get("restored"))


def _call_sensitivity(vault_root: Path, reports: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """One `sensitivity` report for a call that stored pages.

    Every file of one call takes the same declaration. The ceiling is per page, so a call that stored several
    pages states the governance state without naming one page's ceiling.
    """
    if len(reports) == 1:
        return dict(reports[0])
    return {**reports[0], "disclosure": sensitivity_classes.disclosure(vault_root, None)}


def _finish_adoption(outcomes: list[dict[str, object] | None]) -> dict:
    final = [outcome for outcome in outcomes if outcome is not None]
    return _unless_written({
        "files": final,
        "summary": {
            "stored": sum(
                item.get("outcome") == "stored" and item.get("state") != "already_stored"
                for item in final
            ),
            "already_stored": sum(item.get("state") == "already_stored" for item in final),
            "replayed": sum(item.get("outcome") == "replayed" for item in final),
            "failed": sum(item.get("outcome") == "failed" for item in final),
            "unselected": sum(item.get("outcome") == "unselected" for item in final),
        },
    })


def _media_commit_guard(manager, vault_root: Path, operation: str):  # noqa: ANN001, ANN202
    """The per-file media boundary, as a guard `reconcile_media` opens itself.

    Built the way `commands._process_media` builds its own, and for the same
    reason: handing the guard to `reconcile_media` instead of wrapping the call
    in it narrows the held boundary to the sidecar write, so the index and
    graph fan-out the sidecar triggers no longer runs inside the critical
    section of a batch whose receipt the client is still waiting for.
    """

    def guard():  # noqa: ANN202
        # Not absorbing: this runs after the evidence committed, and a failed reconcile only warns.
        return manager.mutation_guard(
            vault_root,
            request_id=active_mutation_request_id(),
            operation=operation,
            holder_kind="command",
        )

    return guard


def _subtitles_first(staged: Mapping[int, Any]) -> list[tuple[int, Any]]:
    """The staged files of one call with its subtitles first, so their extraction is queued before any recording.

    A recording filed with its subtitles then finds their text when it is compared (`transcript_links`).
    Each outcome keeps its own index, so the reply lists the files in the caller's order.
    """
    from . import media_types

    return sorted(staged.items(), key=lambda item: media_types.media_type_for(item[1].filename) != media_types.SUBTITLES)


def _schedule_media(  # noqa: ANN001
    manager, vault_root: Path, stored: str | None, warnings: list[str], *, kept: str, operation: str
) -> None:
    """Queue media processing for a file this call just committed, so its page gets the document's text.

    Run after the commit, under its own per-file guard named `operation`. Waiting for the file watcher instead
    left a corrected Source unprocessed when its one event was missed and the bounded sweep had not reached it.
    A failure only warns, naming what stays recoverable (`kept`): the committed file stays authoritative, and
    the watcher and sweep still retry it.
    """
    if not stored:
        return
    try:
        from . import media_processing

        if media_processing.classify_media(vault_root / stored) is not None:
            media_processing.reconcile_media(
                vault_root,
                vault_root / stored,
                explicit=False,
                commit_guard=_media_commit_guard(manager, vault_root, operation),
                defer_fanout_to_terminal=True,
            )
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - the committed original stays, recoverable
        # The warning tells the caller; the log keeps the cause, which the warning cannot carry.
        _log.warning("media reconciliation failed after %s for %s", operation, stored, exc_info=True)
        warnings.append(f"media reconciliation failed; {kept} remains recoverable")


def _destination(vault_root: Path, *parts: str) -> str:
    from .vault import respell_new_path

    # The spelling the capture lands under, so a receipt names the folder written.
    return respell_new_path(
        vault_root,
        kb_root(vault_root).joinpath(*parts).relative_to(vault_root).as_posix(),
        leaf_is_folder=True,
    )


def _source_destination(
    vault_root: Path, source_fields: Mapping[str, object]
) -> str:
    from . import source_taxonomy, vocabulary_resolution

    try:
        # `capture_source` resolved the kind before staging; there is no fallback.
        raw_kind = source_fields.get("source_type")
        raw_domain = source_fields.get("domain")
        if not isinstance(raw_kind, str) or (
            raw_domain is not None and not isinstance(raw_domain, str)
        ):
            raise source_taxonomy.TaxonomyError("source classification is invalid")
        if raw_domain is not None:
            # The same binding `add` commits under, so the pre-fetch destination
            # and the committed one cannot differ in spelling.
            binding = vocabulary_resolution.resolve_source_domain(
                vault_root, kind=raw_kind, domain=raw_domain
            )
            return _destination(vault_root, *binding.segments)
        taxonomy = source_taxonomy.load_taxonomy(vault_root)
        # The writer's resolution, so the receipt names the folder `add` commits under.
        kind = taxonomy.resolve_kind_for_write(raw_kind)
    except source_taxonomy.TaxonomyError as error:
        raise SafeFetchError("INVALID_SOURCE", str(error)) from error
    except vocabulary_resolution.VocabularyResolutionError as error:
        raise SafeFetchError(
            error.code, vocabulary_resolution.capture_refusal_reason(vault_root, error)
        ) from error
    return _destination(vault_root, *source_taxonomy.source_segments(kind))


def _receipt_error(code: str, reason: str) -> SafeFetchError:
    return SafeFetchError(code, reason)


def _portable_logical_path(value: object) -> PurePosixPath | None:
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        return None
    if re.match(r"^[A-Za-z]:", value):
        return None
    parts = tuple(value.split("/"))
    logical = PurePosixPath(value)
    if logical.is_absolute() or any(part in {"", ".", ".."} for part in parts):
        return None
    return logical


def _canonical_page_lane(vault_root: Path, page_path: Path) -> str | None:
    roots = {
        "source": kb_root(vault_root) / "Sources",
        "evidence": kb_root(vault_root) / "Evidence",
    }
    for lane, root in roots.items():
        try:
            page_path.relative_to(root)
        except ValueError:
            continue
        return lane
    return None


def _expected_companion_paths(stored: PurePosixPath, *, lane: str) -> tuple[PurePosixPath, ...]:
    from .governance import raw_protection
    from .preserve import _sidecar_paths

    return tuple(PurePosixPath(path.as_posix()) for path in _sidecar_paths(
        Path(stored), protected=raw_protection.marked(stored.as_posix()), source=lane == "source"
    ))


def _validate_receipt(
    value: object,
    *,
    page_path: Path,
    vault_root: Path,
) -> dict[str, object]:
    if not isinstance(value, Mapping) or not set(_ADOPTION_RECEIPT_FIELDS).issubset(value):
        raise _receipt_error("ADOPTION_KEY_REUSED", "stored adoption receipt is incomplete")
    receipt = {field: value[field] for field in _ADOPTION_RECEIPT_FIELDS}
    if (
        type(receipt["version"]) is not int
        or receipt["version"] != _ADOPTION_RECEIPT_VERSION
        or receipt["committed"] is not True
    ):
        raise _receipt_error("ADOPTION_KEY_REUSED", "stored adoption receipt is invalid")
    for field in (
        "key_digest",
        "trigger",
        "selected_file_id",
        "lane",
        "destination",
        "stored_path",
        "page_path",
        "hash_algorithm",
        "hash",
        "media_id",
    ):
        if not isinstance(receipt[field], str) or not str(receipt[field]).strip():
            raise _receipt_error("ADOPTION_KEY_REUSED", "stored adoption receipt is invalid")
    if receipt["content_type"] is not None and not isinstance(receipt["content_type"], str):
        raise _receipt_error("ADOPTION_KEY_REUSED", "stored adoption receipt is invalid")
    if (
        type(receipt["size"]) is not int
        or receipt["size"] < 0
        or receipt["size"] > MAX_FILE_BYTES
        or re.fullmatch(r"[0-9a-f]{64}", str(receipt["key_digest"])) is None
        or re.fullmatch(r"[0-9a-f]{64}", str(receipt["hash"])) is None
        or receipt["hash_algorithm"] != "sha256"
        or receipt["media_id"] != f"sha256:{receipt['hash']}"
    ):
        raise _receipt_error("ADOPTION_KEY_REUSED", "stored adoption receipt is invalid")
    actual_lane = _canonical_page_lane(vault_root, page_path)
    if actual_lane is None or receipt["lane"] != actual_lane:
        raise _receipt_error("ADOPTION_KEY_REUSED", "stored adoption receipt lane is inconsistent")
    actual_page = page_path.relative_to(vault_root).as_posix()
    if receipt["page_path"] != actual_page:
        raise _receipt_error("ADOPTION_KEY_REUSED", "stored adoption receipt page is inconsistent")
    stored = _portable_logical_path(receipt["stored_path"])
    page = _portable_logical_path(receipt["page_path"])
    destination = _portable_logical_path(receipt["destination"])
    if stored is None or page is None or destination is None:
        raise _receipt_error("ADOPTION_KEY_REUSED", "stored adoption receipt path is invalid")
    lane_root = _portable_logical_path(
        _destination(vault_root, "Sources" if actual_lane == "source" else "Evidence")
    )
    assert lane_root is not None
    destination_depth = len(destination.parts) - len(lane_root.parts)
    valid_depth = (
        1 <= destination_depth <= 2
        if actual_lane == "source"
        else destination_depth == 2
    )
    if (
        destination.parts[: len(lane_root.parts)] != lane_root.parts
        or not valid_depth
        or stored.parent != destination
        or page.parent != destination
        or page not in _expected_companion_paths(stored, lane=actual_lane)
    ):
        raise _receipt_error(
            "ADOPTION_KEY_REUSED", "stored adoption receipt companion pairing is inconsistent"
        )
    return receipt


def _verify_canonical_artifact(
    vault_root: Path, receipt: Mapping[str, object]
) -> None:
    from . import held_fs, media_store, originals, reserved_paths

    stored_path = str(receipt["stored_path"])
    try:
        try:
            content, _guard = read_bounded_guarded_bytes(
                vault_root,
                stored_path,
                limit=int(receipt["size"]),
                expected_hash=str(receipt["hash"]),
            )
        except (FileNotFoundError, PathGuardError):
            # A shared original keeps no file at its path; its filing binds the object that holds the bytes.
            # `pooled` answers only where no file holds the path, so a file that differs still fails below.
            filing = originals.pooled(vault_root, stored_path)
            if filing is None:
                raise
            head = media_store.pooled_head(vault_root, stored_path, filing)
            if (head.size, head.sha256) != (receipt["size"], receipt["hash"]):
                raise ValueError("stored adoption artifact differs from its receipt") from None
            return
    except (
        FileNotFoundError,
        OSError,
        PathGuardError,
        ValueError,
        media_store.MediaStoreError,
        held_fs.HeldFsError,
        reserved_paths.ReservedPathLeafError,
    ) as error:
        raise _receipt_error(
            "ADOPTION_REPLAY_UNVERIFIABLE",
            "stored adoption artifact could not be reverified",
        ) from error
    if len(content) != receipt["size"]:
        raise _receipt_error(
            "ADOPTION_REPLAY_UNVERIFIABLE",
            "stored adoption artifact could not be reverified",
        )


def _find_adoption_receipt(
    vault_root: Path, key_digest: str
) -> AdoptionReceiptSnapshot | None:
    """Locate portable receipt truth from canonical vault-owned pages."""
    matches: list[AdoptionReceiptSnapshot] = []
    opened = access.indexable_filter(vault_root)[1]
    for page in walk_vault_md(vault_root):
        if _canonical_page_lane(vault_root, page) is None:
            continue
        if opened is not None and not opened(page.relative_to(vault_root).as_posix()):
            continue
        try:
            source, page_guard = read_guarded_text(vault_root, page)
        except (FileNotFoundError, OSError, PathGuardError, UnicodeDecodeError):
            continue
        _loose, _body, raw_frontmatter = parse_frontmatter(source)
        if (
            raw_frontmatter is None
            or f"{_ADOPTION_RECEIPT_FIELD}:" not in raw_frontmatter
            or key_digest not in raw_frontmatter
        ):
            continue
        try:
            frontmatter, _body, marker = parse_frontmatter(source, strict=True)
        except FrontmatterError as error:
            raise _receipt_error(
                "ADOPTION_KEY_REUSED", "stored adoption receipt cannot be parsed"
            ) from error
        if marker is None:
            continue
        value = frontmatter.get(_ADOPTION_RECEIPT_FIELD)
        if not isinstance(value, Mapping) or value.get("key_digest") != key_digest:
            continue
        receipt = _validate_receipt(value, page_path=page, vault_root=vault_root)
        identity = memory_refs.read_identity(frontmatter).id
        source_ref = memory_refs.memory_ref(identity) if identity is not None else None
        matches.append(AdoptionReceiptSnapshot(receipt, page_guard, source_ref))
    if len(matches) > 1:
        raise _receipt_error("ADOPTION_KEY_REUSED", "adoption key has multiple stored receipts")
    return matches[0] if matches else None


def _existing_receipt(
    vault_root: Path,
    envelope: AdoptionEnvelope,
    *,
    lane: str,
    destination: str,
    raw_protection: bool = False,
) -> AdoptionReceiptSnapshot | None:
    snapshot = _find_adoption_receipt(vault_root, envelope.key_digest)
    if snapshot is None:
        return None
    receipt = snapshot.receipt
    from .governance.raw_protection import marked

    validate_raw_capture(destination=str(receipt["stored_path"]), raw_protection=raw_protection)
    if marked(str(receipt["stored_path"])) != raw_protection:
        raise _receipt_error("ADOPTION_KEY_REUSED", "adoption key was reused with different raw protection")
    expected = {
        "trigger": envelope.trigger,
        "selected_file_id": envelope.selected_file_id,
        "lane": lane,
        "destination": destination,
    }
    if any(receipt[field] != value for field, value in expected.items()):
        raise _receipt_error(
            "ADOPTION_KEY_REUSED",
            "this adoption.key already names another file or destination; give this hand-over its own key, "
            "such as the file name plus a version",
        )
    _verify_canonical_artifact(vault_root, receipt)
    return snapshot


def _effective_content_type(artifact: StagedArtifact, *, lane: str) -> str | None:
    if artifact.content_type is not None or lane == "source":
        return artifact.content_type
    return mimetypes.guess_type(artifact.filename)[0]


def _revision_filename(
    vault_root: Path, *, scope: str, category: str, filename: str, raw_protection: bool
) -> str:
    """The name an Evidence artifact is stored under: `filename`, or the next free `-2`, `-3` beside it.

    A hand-over under a name that holds other bytes is a revision, kept beside the first because
    Evidence is append-only. `artifact_pair` is the collision rule the Source lane already uses.
    """
    from .add import artifact_pair
    from .preserve import _artifact_name, evidence_folder

    safe, protected = _artifact_name(
        vault_root, scope, category, filename, raw_protection=raw_protection
    )
    if not safe:
        return filename  # `preserve` refuses an empty name, so this call does too
    stored = Path(safe)
    artifact, _page = artifact_pair(
        evidence_folder(vault_root, scope, category),
        stored.stem,
        stored.suffix,
        vault_root=vault_root,
        protected=protected,
    )
    return artifact.name


def _earlier_source(
    vault_root: Path, sha256: str, *, raw_protection: bool, title: str | None = None,
    sent: Mapping[str, object] | None = None,
) -> tuple[DuplicateArtifact | None, bool]:
    """The Source anywhere in the lane that keeps these exact bytes as a file, and whether the index could answer.

    With `sent`, the capture's own fields, the answer names those that the page does not hold.

    An owner-only capture is never matched: its pairing is proved by the protection layer, which answers
    for an Evidence page and has no Source form, so a protected hand-over always stores its own copy.
    """
    if raw_protection:
        return None, True
    lookup = duplicates.find_duplicate(
        vault_root, sha256=sha256, lane=duplicates.SOURCES, protected=False, keeps_original=True
    )
    if lookup.hit is None:
        return None, lookup.available
    return _as_stored(vault_root, lookup.hit, sha256, title=title, sent=sent), True


def _as_stored(
    vault_root: Path, hit: duplicates.Duplicate, sha256: str, *, title: str | None = None,
    sent: Mapping[str, object] | None = None,
) -> DuplicateArtifact:
    """The found Source page as a stored artifact; with `sent`, it names the capture's fields that the page lacks."""
    left_out: tuple[dict[str, str | None], ...] = ()
    if sent is not None:
        from .add import fields_left_out

        held = str(hit.payload.frontmatter.get("title") or "")
        named = title is not None and (held == title.strip() or held.startswith(_batch_title(title.strip(), "")))
        left_out = fields_left_out(vault_root, hit, title=None if named else title, **sent)
    return DuplicateArtifact(hash=sha256, path=hit.payload.artifact_path or "", sidecar_path=hit.path, ref=hit.ref,
                             fields_not_applied=left_out)


def _batch_title(title: str, filename: str) -> str:
    """One title per file of a batch, because each becomes its own page."""
    return f"{title} — {filename}"


def _transcription_outcome(vault_root: Path, page: str, text: str) -> dict[str, object]:
    """Whether the page of a file that was there already holds the caller's text of it: that page is never changed."""
    from . import extraction_parts
    from .transcript_links import UNREADABLE

    try:
        content, _guard = read_guarded_text(vault_root, vault_root / page)
        held = extraction_parts.whole_text(vault_root, vault_root / page, content)
    except UNREADABLE:
        _log.warning("%s cannot be read whole, so its text counts as another one", page)
        held = None
    if held == with_newline(text, "\n").strip():
        return {"state": "recorded", "page": page}
    return {"state": "not_recorded", "reason": _PAGE_UNCHANGED}


def _earlier_source_outcome(
    vault_root: Path, artifact: StagedArtifact, duplicate: DuplicateArtifact, transcript: str | None,
) -> dict[str, object]:
    """The answer of a file that an earlier Source keeps, with whether that page holds the caller's text of it."""
    out = _already_stored_outcome(artifact, duplicate, lane="source")
    if transcript:
        out["transcription"] = _transcription_outcome(vault_root, duplicate.sidecar_path, transcript)
    return out


def _with_unavailable_warning(payload: Mapping[str, object], available: bool, subject: str) -> dict[str, object]:
    """`payload` with the duplicate-check warning when the index could not answer, so the row says the check did not run."""
    if available:
        return source_result_attribution.carry(payload, dict(payload))
    return source_result_attribution.carry(payload, {
        **payload, "warnings": [*(payload.get("warnings") or ()), duplicates.unavailable_warning(subject)],
    })


def _already_stored_outcome(
    artifact: StagedArtifact, duplicate: DuplicateArtifact, *, lane: str
) -> dict[str, object]:
    """The hand-over's answer when its exact bytes are already stored: the earlier copy, nothing written."""
    out = {
        "file_id": artifact.file_id,
        **duplicate.receipt(
            size=artifact.size, content_type=_effective_content_type(artifact, lane=lane)
        ),
        # A stored row names its page as `page`; the earlier copy's page answers the same question.
        "page": duplicate.sidecar_path,
    }
    disclose_retained_speaker_choice(out, artifact.diarize, artifact.tracks)
    return source_result_attribution.bind(out, (duplicate.ref,)) if lane == "source" else out


def _validate_staged_adoption(
    artifact: StagedArtifact, envelope: AdoptionEnvelope
) -> None:
    if artifact.held is not None and (artifact.held.record or {}).get("import_key") is not None:
        raise SafeFetchError("INVALID_IMPORT_IDENTITY", "Save this held Source without adoption.")
    if (
        artifact.file_id != envelope.selected_file_id
        or not artifact.filename.strip()
        or type(artifact.size) is not int
        or artifact.size < 0
        or re.fullmatch(r"[0-9a-f]{64}", artifact.sha256) is None
        or artifact.content_type is not None
        and (not artifact.content_type or len(artifact.content_type) > _MAX_CONTENT_TYPE_CHARS)
    ):
        raise SafeFetchError("INVALID_FILE", "staged file metadata is invalid")


def _assert_replay_identity(
    vault_root: Path,
    snapshot: AdoptionReceiptSnapshot,
    artifact: StagedArtifact,
    *,
    lane: str,
) -> None:
    receipt = snapshot.receipt
    identity = {
        "hash_algorithm": "sha256",
        "hash": artifact.sha256,
        "size": artifact.size,
        "content_type": _effective_content_type(artifact, lane=lane),
        "media_id": f"sha256:{artifact.sha256}",
    }
    if any(receipt[field] != value for field, value in identity.items()):
        raise _receipt_error(
            "ADOPTION_KEY_REUSED",
            "this adoption.key already names other bytes; give this revision its own key, "
            "such as the file name plus a version",
        )
    _verify_canonical_artifact(vault_root, receipt)
    try:
        snapshot.page_guard.recheck(vault_root)
    except PathGuardError as error:
        raise _receipt_error(
            "ADOPTION_REPLAY_UNVERIFIABLE",
            "stored adoption receipt changed during replay",
        ) from error


def _replayed_outcome(
    receipt: Mapping[str, object], *, diarize: bool | None, tracks: object = None,
    source_refs: tuple[str, ...] | None = None,
) -> dict[str, object]:
    out = {
        "file_id": receipt["selected_file_id"],
        "outcome": "replayed",
        "stored_path": receipt["stored_path"],
        "path": receipt["stored_path"],
        "page": receipt["page_path"],
        "size": receipt["size"],
        "hash": receipt["hash"],
        "hash_algorithm": receipt["hash_algorithm"],
        "media_id": receipt["media_id"],
        "content_type": receipt["content_type"],
        "warnings": [],
        "adoption": dict(receipt),
    }
    disclose_retained_speaker_choice(out, diarize, tracks)
    return source_result_attribution.bind(out, source_refs) if source_refs is not None else out


def _replayed_page(
    vault_root: Path, found: AdoptionReceiptSnapshot, artifact: StagedArtifact, *, lane: str, protected: bool,
) -> duplicates.Duplicate | None:
    """The page of a hand-over that its adoption key finds, or None where the caller may not read it in full."""
    # `_assert_replay_identity` has read the original's bytes already.
    return duplicates.named_duplicate(
        vault_root, str(found.receipt["page_path"]), sha256=artifact.sha256, lane=lane, protected=protected,
        keeps_original=True, rehash=False,
    )


def _replayed_source(
    vault_root: Path, found: AdoptionReceiptSnapshot, artifact: StagedArtifact, *, title: str,
    sent: Mapping[str, object], transcript: str | None,
) -> dict[str, object]:
    """The answer of a hand-over that its adoption key finds, with what its page lacks of this call.

    Without `fields_not_applied`, the answer says that the page was not compared. An owner-only page never is.
    """
    out = _replayed_outcome(
        found.receipt, diarize=artifact.diarize, tracks=artifact.tracks, source_refs=(found.source_ref,))
    hit = _replayed_page(vault_root, found, artifact, lane=duplicates.SOURCES, protected=False)
    if hit is not None:
        earlier = _as_stored(vault_root, hit, artifact.sha256, title=title, sent=sent)
        out["fields_not_applied"] = list(earlier.fields_not_applied)
        if transcript:
            out["transcription"] = _transcription_outcome(vault_root, hit.path, transcript)
    return out


def _replayed_evidence(
    vault_root: Path, found: AdoptionReceiptSnapshot, artifact: StagedArtifact, *, protected: bool,
    sensitivity: Sequence[str] | None,
) -> dict[str, object]:
    """`_replayed_source` for Evidence, whose hand-over carries no field of its page but the sensitivity."""
    out = _replayed_outcome(found.receipt, diarize=artifact.diarize, tracks=artifact.tracks)
    hit = _replayed_page(vault_root, found, artifact, lane=duplicates.EVIDENCE, protected=protected)
    if hit is not None:
        out["fields_not_applied"] = list(evidence_reuse.fields_left_out(
            vault_root, hit, filename=artifact.filename, description=None, sensitivity=sensitivity))
    return out


def _stored_outcome(
    artifact: StagedArtifact,
    payload: Mapping[str, object],
    *,
    source: bool,
) -> dict[str, object]:
    receipt = payload.get("adoption")
    if not isinstance(receipt, Mapping):
        raise RuntimeError("canonical artifact writer omitted its adoption receipt")
    outcome: dict[str, object] = {
        "file_id": artifact.file_id,
        "outcome": "stored",
        "stored_path": receipt["stored_path"],
        "size": receipt["size"],
        "hash": receipt["hash"],
        "hash_algorithm": receipt["hash_algorithm"],
        "media_id": receipt["media_id"],
        "content_type": receipt["content_type"],
        "warnings": list(payload.get("warnings") or []),
        "adoption": dict(receipt),
    }
    if isinstance(payload.get("document_container"), Mapping):
        outcome["document_container"] = dict(payload["document_container"])
    if source:
        outcome.update(
            {
                "path": receipt["stored_path"],
                "page": receipt["page_path"],
                "ref": payload.get("ref"),
            }
        )
        source_result_attribution.bind(outcome, (payload.get("ref"),))
    return outcome


def _name_tables(vault_root: Path, outcome: dict[str, object], artifact: StagedArtifact) -> None:
    """Name a stored Source file's tables in its outcome. A Source save keeps the file as it came without inspecting
    it, so its staged copy is read (`table_calls.file_inspection`)."""
    stored_path = outcome.get("stored_path")
    if isinstance(stored_path, str) and (tables := table_calls.save_reply(
        vault_root, source_ref=stored_path, inspection=table_calls.file_inspection(artifact.path, artifact.filename),
    )) is not None:
        outcome["tables"] = tables


def _adoption_inputs(
    files: list[Mapping[str, object]], adoption: object
) -> tuple[AdoptionEnvelope, int] | dict:
    if not isinstance(files, list) or not files:
        error = SafeFetchError("INVALID_ADOPTION", "adoption requires supplied file handles")
        return _adoption_error_result(files if isinstance(files, list) else [], error)
    try:
        envelope = _validate_adoption(adoption)
        selected_index = _selected_index(files, envelope)
    except SafeFetchError as error:
        return _adoption_error_result(files, error)
    if len(files) > MAX_FILES:
        return _oversized_adoption_result(files, envelope, selected_index)
    return envelope, selected_index


def _capture_source_adoption(
    vault_root: Path,
    *,
    source_schema: object,
    title: str,
    files: list[Mapping[str, object]],
    adoption: object,
    source_fields: Mapping[str, object],
    transcriptions: object = None,
) -> dict:
    from . import add as add_module

    prepared = _adoption_inputs(files, adoption)
    if isinstance(prepared, dict):
        return prepared
    envelope, selected_index = prepared
    transcripts = _transcriptions_by_file(transcriptions, files)
    transcript, transcript_warnings = _redacted_transcript(transcripts, selected_index)
    outcomes = _adoption_outcomes(files, selected_index)
    for index in transcripts.keys() - {selected_index}:
        outcomes[index]["transcription"] = {"state": "not_recorded", "reason": _FILE_NOT_SELECTED}
    try:
        destination = _source_destination(vault_root, source_fields)
    except SafeFetchError as error:
        outcomes[selected_index] = _failed(envelope.selected_file_id, error)
        return _finish_adoption(outcomes)
    selected = files[selected_index]
    try:
        validate_raw_capture(destination=destination, raw_protection=bool(source_fields.get("raw_protection")))
        receipt = _existing_receipt(
            vault_root, envelope, lane="source", destination=destination,
            raw_protection=bool(source_fields.get("raw_protection")),
        )
    except (PreserveError, SafeFetchError) as error:
        outcomes[selected_index] = _failed(envelope.selected_file_id, error)
        return _finish_adoption(outcomes)

    artifact: StagedArtifact | None = None
    try:
        try:
            if not isinstance(selected.get("download_url"), str) or not selected[
                "download_url"
            ].strip():
                raise SafeFetchError("INVALID_FILE", "download_url is required")
            _content_type(selected.get("mime_type"))
            artifact = stage_artifact(
                selected,
                adoption_budget(),
                batch_deadline=_monotonic() + _BATCH_DEADLINE_SECONDS,
                vault_root=vault_root,
                lane="source",
                index=selected_index,
            )
            _validate_staged_adoption(artifact, envelope)
            from .source_capture import verify_sha256

            verify_sha256(source_fields.get("expected_sha256"), artifact.sha256)
        except SafeFetchError as fetch_error:
            error = fetch_error
            if receipt is not None:
                error = SafeFetchError(
                    "ADOPTION_REPLAY_UNVERIFIABLE",
                    "previous adoption bytes could not be reverified",
                )
            outcomes[selected_index] = _failed(envelope.selected_file_id, error)
            return _finish_adoption(outcomes)

        if receipt is not None:
            try:
                _assert_replay_identity(vault_root, receipt, artifact, lane="source")
            except SafeFetchError as error:
                outcomes[selected_index] = _failed(artifact.file_id, error)
                return _finish_adoption(outcomes)
            outcomes[selected_index] = _replayed_source(
                vault_root, receipt, artifact, title=title, sent=source_fields, transcript=transcript)
            return _finish_adoption(outcomes)

        manager = active_manager()
        payload: dict | None = None
        duplicate: DuplicateArtifact | None = None
        try:
            with manager.absorbing_mutation_guard(
                vault_root,
                request_id=active_mutation_request_id(),
                operation="capture_source_adoption_commit",
            ):
                raced = _existing_receipt(
                    vault_root, envelope, lane="source", destination=destination,
                    raw_protection=bool(source_fields.get("raw_protection")),
                )
                if raced is not None:
                    _assert_replay_identity(vault_root, raced, artifact, lane="source")
                    payload = None
                else:
                    # Looked up and committed under this one acquisition: a lookup made before the boundary
                    # lets two identical hand-overs both find nothing, and both store.
                    duplicate, available = _earlier_source(
                        vault_root, artifact.sha256, raw_protection=bool(source_fields.get("raw_protection")),
                        title=title, sent=source_fields,
                    )
                    if duplicate is None:
                        result = add_module.add(
                            vault_root,
                            source_schema,
                            content="",
                            title=title,
                            artifact=add_module.SourceArtifact(
                                staged_path=artifact.path,
                                filename=artifact.filename,
                                content_type=artifact.content_type,
                                diarize=artifact.diarize,
                                tracks=artifact.tracks,
                            ),
                            adoption_seed=envelope.seed(
                                lane="source", destination=destination
                            ),
                            transcript=transcript,
                            **source_fields,
                        )
                        payload = _with_unavailable_warning(result.as_dict(), available, "this file")
            if raced is not None:
                outcomes[selected_index] = _replayed_source(
                    vault_root, raced, artifact, title=title, sent=source_fields, transcript=transcript)
            elif duplicate is not None:
                # Nothing is written: the earlier copy answers, and the call settles without a commit.
                outcomes[selected_index] = _earlier_source_outcome(vault_root, artifact, duplicate, transcript)
            else:
                mark_active_mutation_committed()
                outcomes[selected_index] = _stored_outcome(
                    artifact, {**payload, "warnings": [*transcript_warnings, *(payload.get("warnings") or ())]}, source=True
                )
                if transcript:
                    outcomes[selected_index]["transcription"] = {"state": "recorded", "page": payload["path"]}
                _name_tables(vault_root, outcomes[selected_index], artifact)
        except (SafeFetchError, PreserveError) as error:
            outcomes[selected_index] = _failed(artifact.file_id, error)
        except add_module.AddError as error:
            outcomes[selected_index] = _failed(
                artifact.file_id, SafeFetchError(error.code, error.reason)
            )
        finished = _finish_adoption(outcomes)
        if isinstance(payload, dict) and "vocabulary_resolution" in payload:
            finished["vocabulary_resolution"] = payload["vocabulary_resolution"]
        if isinstance(payload, dict) and "sensitivity" in payload:
            finished["sensitivity"] = payload["sensitivity"]
        return finished
    finally:
        if artifact is not None:
            # A held upload is spent only by storing it; any refusal after the claim puts it back.
            _release_staged(vault_root, {selected_index: artifact}, outcomes)


def _preserve_evidence_adoption(
    vault_root: Path,
    *,
    scope: str,
    category: str,
    files: list[Mapping[str, object]],
    adoption: object,
    raw_protection: bool = False,
    sensitivity: tuple[str, ...] | None = None,
) -> dict:
    prepared = _adoption_inputs(files, adoption)
    if isinstance(prepared, dict):
        return prepared
    envelope, selected_index = prepared
    outcomes = _adoption_outcomes(files, selected_index)
    # `_validate_destination` refuses the whole call; only the YAML-safety check
    # below is a per-file outcome, because it guards how the page renders rather
    # than where the artifact lands.
    _validate_destination(scope, category)
    try:
        if not all(_yaml_page_path_safe(value) for value in (scope, category)):
            raise SafeFetchError(
                "INVALID_PRESERVE", "adoption destination contains unsafe characters"
            )
    except SafeFetchError as error:
        outcomes[selected_index] = _failed(envelope.selected_file_id, error)
        return _finish_adoption(outcomes)
    destination = _destination(vault_root, "Evidence", scope, category)
    selected = files[selected_index]
    try:
        validate_raw_capture(destination=destination, raw_protection=raw_protection)
        receipt = _existing_receipt(
            vault_root, envelope, lane="evidence", destination=destination, raw_protection=raw_protection,
        )
    except (PreserveError, SafeFetchError) as error:
        outcomes[selected_index] = _failed(envelope.selected_file_id, error)
        return _finish_adoption(outcomes)

    artifact: StagedArtifact | None = None
    try:
        try:
            if not isinstance(selected.get("download_url"), str) or not selected[
                "download_url"
            ].strip():
                raise SafeFetchError("INVALID_FILE", "download_url is required")
            _content_type(selected.get("mime_type"))
            budget = adoption_budget()
            artifact = stage_artifact(
                selected,
                budget,
                batch_deadline=_monotonic() + _BATCH_DEADLINE_SECONDS,
                vault_root=vault_root,
                lane="evidence",
                index=selected_index,
            )
            _validate_staged_adoption(artifact, envelope)
        except SafeFetchError as fetch_error:
            error = fetch_error
            if receipt is not None:
                error = SafeFetchError(
                    "ADOPTION_REPLAY_UNVERIFIABLE",
                    "previous adoption bytes could not be reverified",
                )
            outcomes[selected_index] = _failed(envelope.selected_file_id, error)
            return _finish_adoption(outcomes)

        try:
            protected = validate_raw_capture(
                artifact.filename, destination=destination, raw_protection=raw_protection
            )
        except PreserveError as error:
            outcomes[selected_index] = _failed(artifact.file_id, error)
            return _finish_adoption(outcomes)

        if receipt is not None:
            try:
                _assert_replay_identity(vault_root, receipt, artifact, lane="evidence")
            except SafeFetchError as error:
                outcomes[selected_index] = _failed(artifact.file_id, error)
                return _finish_adoption(outcomes)
            outcomes[selected_index] = _replayed_evidence(
                vault_root, receipt, artifact, protected=protected, sensitivity=sensitivity)
            return _finish_adoption(outcomes)

        manager = active_manager()
        duplicate: DuplicateArtifact | None = None
        payload: dict | None = None
        try:
            with manager.absorbing_mutation_guard(
                vault_root,
                request_id=active_mutation_request_id(),
                operation="preserve_artifacts_adoption_commit",
            ):
                raced = _existing_receipt(
                    vault_root, envelope, lane="evidence", destination=destination, raw_protection=raw_protection,
                )
                payload = None
                if raced is not None:
                    _assert_replay_identity(vault_root, raced, artifact, lane="evidence")
                else:
                    # Looked up under the same hold that stores a miss: two identical hand-overs, under
                    # another key, name or family, cannot both find nothing.
                    held = evidence_reuse.reuse(
                        vault_root, scope=scope, category=category, sha256=artifact.sha256, protected=protected,
                        filename=artifact.filename, sensitivity=sensitivity,
                    )
                    duplicate = held.duplicate
                    if duplicate is None:
                        with artifact.path.open("rb") as stream:
                            result = preserve_stream(
                                vault_root,
                                scope=scope,
                                category=category,
                                filename=_revision_filename(
                                    vault_root, scope=scope, category=category,
                                    filename=artifact.filename, raw_protection=raw_protection,
                                ),
                                stream=stream,
                                content_type=artifact.content_type,
                                max_bytes=budget.max_file_bytes,
                                adoption_seed=envelope.seed(
                                    lane="evidence", destination=destination
                                ),
                                raw_protection=raw_protection,
                                media_pending=True,
                                diarize=artifact.diarize,
                                tracks=artifact.tracks,
                                sensitivity=sensitivity,
                            )
                        payload = _with_unavailable_warning(result.as_dict(), held.available, "this file")
            if raced is not None:
                outcomes[selected_index] = _replayed_evidence(
                    vault_root, raced, artifact, protected=protected, sensitivity=sensitivity)
                return _finish_adoption(outcomes)

            if _wrote(duplicate):
                mark_active_mutation_committed()
            if duplicate is not None:
                outcomes[selected_index] = _already_stored_outcome(artifact, duplicate, lane="evidence")
                return _finish_adoption(outcomes)
            assert payload is not None
            warnings = list(payload.get("warnings") or [])
            receipt_payload = payload.get("adoption")
            if not isinstance(receipt_payload, Mapping):
                raise RuntimeError("canonical artifact writer omitted its adoption receipt")
            _schedule_media(
                manager, vault_root, str(receipt_payload["stored_path"]), warnings,
                kept="evidence", operation="preserve_artifacts_media",
            )
            payload = dict(payload)
            payload["warnings"] = warnings
            outcomes[selected_index] = _stored_outcome(
                artifact, payload, source=False
            )
        except (PreserveError, SafeFetchError) as error:
            outcomes[selected_index] = _failed(artifact.file_id, error)
        finished = _finish_adoption(outcomes)
        report = payload.get("sensitivity") if payload is not None else None
        if isinstance(report, Mapping) and (outcomes[selected_index] or {}).get("outcome") == "stored":
            finished["sensitivity"] = dict(report)
        return finished
    finally:
        if artifact is not None:
            # A held upload is spent only by storing it; any refusal after the claim puts it back.
            _release_staged(vault_root, {selected_index: artifact}, outcomes)


def _names_unapplied_files(batch: Callable[..., dict]) -> Callable[..., dict]:
    """Name the files a batch reply did not apply: each failed file. A stored, replayed or unselected one is not named."""

    @wraps(batch)
    def call(*args: Any, **kwargs: Any) -> dict:
        result = batch(*args, **kwargs)
        files = result.get("files") if isinstance(result, dict) else None
        if not isinstance(files, list):
            return result
        unapplied = unapplied_files(files)
        return result if unapplied is None else {**result, "unapplied": unapplied}

    return call


def unapplied_files(files: Sequence[Any]) -> dict[str, Any] | None:
    """The `unapplied` key of a Source reply's per-file outcomes: each failed file, else None."""
    # The artifact receipt protocol fixes the file outcome names compared here.
    return unapplied_parts(
        [index for index, file in enumerate(files) if isinstance(file, Mapping) and file.get("outcome") == "failed"])


@_names_unapplied_files
def capture_source_artifacts(
    vault_root: Path,
    *,
    source_schema: object,
    title: str,
    files: list[Mapping[str, object]],
    adoption: Mapping[str, object] | None = None,
    import_key: str | None = None,
    transcriptions: object = None,
    **source_fields: object,
) -> dict:
    """Stage remote files first, then capture each as a Source under a guard.

    The Evidence twin of this function is `preserve_artifacts`. They share
    staging deliberately — one implementation of hostile-URL handling, redirect
    and byte bounds, and per-file outcomes — and differ only in where the bytes
    are committed and what describes them. The lane is the command's, never the
    transport's: nothing here reads a MIME type or an extension to decide it.
    """
    if adoption is not None:
        return _capture_source_adoption(
            vault_root,
            source_schema=source_schema,
            title=title,
            files=files,
            adoption=adoption,
            source_fields=source_fields,
            transcriptions=transcriptions,
        )

    # Before anything is staged: a malformed transcription refuses the call, as it does for Evidence.
    transcripts = _transcriptions_by_file(transcriptions, files)
    if not isinstance(files, list) or not files:
        return {"files": [], "summary": {"stored": 0, "failed": 0}}
    if len(files) > MAX_FILES:
        error = SafeFetchError("TOO_MANY_FILES", "too many files in one request")
        return {
            "files": [
                _failed(str(file.get("file_id") or "") if isinstance(file, Mapping) else "", error)
                for file in files
            ],
            "summary": {"stored": 0, "failed": len(files)},
        }

    from .write_intake_inputs import BorrowedSource, attempt, current_source_attempt

    if (manifest := current_source_attempt(vault_root)) is not None:
        if isinstance(manifest, BorrowedSource):
            return _commit_staged_sources(
                vault_root, source_schema=source_schema, title=title, staged=manifest.files,
                outcomes=manifest.refusals, source_fields=source_fields, import_key=import_key,
                transcripts=transcripts,
            )
        with attempt(vault_root, manifest) as prepared:
            outcomes = _source_attempt_outcomes(files, manifest, prepared)
            return _commit_staged_sources(
                vault_root, source_schema=source_schema, title=title, staged=prepared,
                outcomes=outcomes, source_fields=source_fields, import_key=import_key,
                transcripts=transcripts,
            )

    staged, outcomes = stage_source_inputs(vault_root, files)
    return _commit_staged_sources(
        vault_root, source_schema=source_schema, title=title, staged=staged, outcomes=outcomes,
        source_fields=source_fields, import_key=import_key, transcripts=transcripts,
    )


def _source_attempt_outcomes(
    files: list[Mapping[str, object]], manifest: Mapping[str, Any], prepared: Mapping[int, StagedArtifact],
) -> list[dict | None]:
    unavailable = SafeFetchError("INTAKE_INPUTS_UNAVAILABLE", "the retained originals do not match the save")
    outcomes: list[dict | None] = [None] * len(files)
    for entry in manifest.get("refused", ()):
        index = entry.get("index")
        if type(index) is not int or not 0 <= index < len(files) or index in prepared or outcomes[index] is not None:
            raise unavailable
        if entry.get("outcome") != "failed" or entry.get("file_id") != str(files[index].get("file_id") or ""):
            raise unavailable
        outcomes[index] = _failed(entry["file_id"], SafeFetchError(entry["code"], entry["reason"]))
    from .write_intake_inputs import STORED_OUTCOMES

    # A retry of a partly stored batch: an earlier replay of this receipt stored these files.
    for entry in manifest.get("settled", ()):
        index = entry.get("index")
        if type(index) is not int or not 0 <= index < len(files) or index in prepared or outcomes[index] is not None:
            raise unavailable
        if entry.get("outcome") not in STORED_OUTCOMES or entry.get("file_id") != str(files[index].get("file_id") or ""):
            raise unavailable
        outcomes[index] = {key: value for key, value in entry.items() if key != "index"}
    if prepared.keys() != {index for index, outcome in enumerate(outcomes) if outcome is None} or any(
        _file_id(files[index]) != artifact.file_id for index, artifact in prepared.items()
    ):
        raise unavailable
    return outcomes


def batch_part(key: str, index: int) -> str:
    """What names the claim of one held upload to a retry of its batch."""
    return f"{key}:{index}"


def stage_source_inputs(
    vault_root: Path,
    files: list[Mapping[str, object]],
    *,
    directory: Path | None = None,
    reserve_bytes: Callable[[int], None] | None = None,
    lane: str = "source",
    batch_key: str | None = None,
    settled: Mapping[int, StagedArtifact] | None = None,
) -> tuple[dict[int, StagedArtifact], list[dict | None]]:
    """Stage one validated list of file handles for a save of ``lane``, with its file-by-file refusals.

    A file in ``settled`` is stored already, so its handle is not read again.
    """
    budget = fetch_budget()
    batch_deadline = _monotonic() + _BATCH_DEADLINE_SECONDS
    staged: dict[int, StagedArtifact] = {}
    outcomes: list[dict | None] = [None] * len(files)
    for index, file in enumerate(files):
        if settled is not None and index in settled:
            staged[index] = settled[index]
            continue
        if not isinstance(file, Mapping):
            outcomes[index] = _failed("", SafeFetchError("INVALID_FILE", "file handle is invalid"))
            continue
        try:
            _file_id(file)
            if not isinstance(file.get("download_url"), str) or not file["download_url"].strip():
                raise SafeFetchError("INVALID_FILE", "download_url is required")
            _content_type(file.get("mime_type"))
            target = {} if directory is None else {"directory": directory, "reserve_bytes": reserve_bytes}
            if batch_key is not None:
                target["batch_part"] = batch_part(batch_key, index)
            staged[index] = stage_artifact(
                file, budget, batch_deadline=batch_deadline, vault_root=vault_root, lane=lane, index=index, **target,
            )
        except SafeFetchError as error:
            file_id = str(file.get("file_id") or "") if isinstance(file, Mapping) else ""
            outcomes[index] = _failed(file_id, error)

    return staged, outcomes


def _redacted_transcript(transcripts: Mapping[int, str] | None, index: int) -> tuple[str | None, list[str]]:
    """The supplied text for the file at `index` with card numbers and credentials removed, and its warnings."""
    text = (transcripts or {}).get(index)
    if not text:
        return None, []
    from .preserve import redact_capture_text

    _content, _caption, kept, warnings = redact_capture_text(text=text)
    return (kept if kept and kept.strip() else None), warnings


def _commit_staged_sources(
    vault_root: Path,
    *,
    source_schema: object,
    title: str,
    staged: Mapping[int, StagedArtifact],
    outcomes: list[dict | None],
    source_fields: Mapping[str, object],
    import_key: str | None = None,
    correction_speech_original: Path | None = None,
    transcripts: Mapping[int, str] | None = None,
) -> dict:
    """Capture each staged file as a Source under the mutation guard, releasing the staged bytes.

    `transcripts` holds the text a client supplied for the file at each position; the page records it as
    `client-transcription`, after card numbers and credentials are removed as for Evidence.

    A correction names its predecessor, so it never meets an earlier Source that holds the same bytes.
    """
    from . import add as add_module
    from . import (
        document_identity,
        image_lineage,
        media_jobs,
        source_capture,
        source_corrections,
        source_imports,
    )
    from .write_intake_inputs import saved_by_core

    resolution: dict | None = None
    sensitivity_reports: list[dict] = []
    manager = active_manager()
    refusals: list[OpError] = []
    wrote_import_receipt = False
    # Files that an earlier attempt of this batch stored still count toward the batch, so its titles stay the same.
    settled = sum(1 for outcome in outcomes if outcome is not None and outcome.get("outcome") == "stored")
    try:
        for index, artifact in _subtitles_first(staged):
            body_started = False
            key = import_key
            try:
                if (
                    not artifact.file_id
                    or len(artifact.file_id) > _MAX_FILE_ID_CHARS
                    or artifact.content_type is not None
                    and len(artifact.content_type) > _MAX_CONTENT_TYPE_CHARS
                ):
                    raise SafeFetchError("INVALID_FILE", "staged file metadata is invalid")
                # One title per artifact, because each becomes its own source
                # page. A batch would otherwise land several pages under one
                # name and rely on uniquify to tell them apart.
                item_title = title if len(staged) + settled == 1 else _batch_title(title, artifact.filename)
                if (leaf := saved_by_core(vault_root, index, item_title)) is not None:
                    resolution = resolution or leaf.get("vocabulary_resolution")
                    sensitivity_reports += [leaf["sensitivity"]] if "sensitivity" in leaf else []
                    continue
                # Read before the guard, so a slow or hostile PDF never holds the mutation boundary.
                claimed_url = source_fields.get("url")
                identity = (
                    document_identity.inspect(artifact.path, claimed_url if isinstance(claimed_url, str) else None)
                    if document_identity.is_pdf(artifact.filename) else None
                )
                held_key = (artifact.held.record or {}).get("import_key") if artifact.held is not None else None
                if held_key is not None and (
                    len(outcomes) != 1 or source_fields.get("correction") is not None
                    or import_key is not None and import_key != held_key
                ):
                    raise SafeFetchError("INVALID_IMPORT_IDENTITY", "Use the held Source's import ID in a single-file capture.")
                key = import_key or held_key
                derivative = source_fields.get("derivative")
                if derivative is not None:
                    if key is not None:
                        raise SafeFetchError("INVALID_DERIVATIVE", "Use a new attachment without an import ID.")
                    key = source_imports.derivative_key(
                        artifact, item_title, dict(source_fields), (transcripts or {}).get(index),
                    )
                if key is not None:
                    source_imports.require_single_original(add_module.source_artifact_name(artifact.filename))
                transcript, transcript_warnings = _redacted_transcript(transcripts, index)
                import_capture = (
                    source_imports.ImportCapture.bind(vault_root, key, artifact, title=item_title, source_fields=source_fields)
                    if key is not None else None
                )
                with manager.absorbing_mutation_guard(
                    vault_root,
                    request_id=active_mutation_request_id(),
                    operation="capture_source_artifacts_commit",
                ):
                    body_started = True
                    resumed = None
                    if import_capture is not None:
                        previous, repaired, resumed = import_capture.lookup(vault_root, artifact)
                        if repaired:
                            wrote_import_receipt = True
                            mark_active_mutation_committed()
                        if previous is not None:
                            duplicate = _as_stored(
                                vault_root, previous, artifact.sha256, title=title, sent=source_fields)
                            outcomes[index] = _earlier_source_outcome(vault_root, artifact, duplicate, transcript)
                            if repaired:
                                warnings = list(outcomes[index].get("warnings", []))
                                _schedule_media(
                                    manager, vault_root, duplicate.path, warnings,
                                    kept="the original", operation="capture_source_media",
                                )
                                if warnings:
                                    outcomes[index]["warnings"] = warnings
                                import_capture.finish(vault_root)
                            continue
                    # Looked up and committed under this one acquisition, so two identical hand-overs
                    # cannot both find nothing.
                    # A second recipe for the same PNG needs its own filing. Only its receipt proves a retry.
                    if derivative is not None or source_fields.get("correction") is not None or resumed is not None:
                        duplicate, available = None, True
                    else:
                        duplicate, available = _earlier_source(
                            vault_root, artifact.sha256, raw_protection=bool(source_fields.get("raw_protection")),
                            title=title, sent=source_fields,
                        )
                    if duplicate is None:
                        diarize, tracks, language_pin = artifact.diarize, artifact.tracks, None
                        if (
                            correction_speech_original is not None
                            and media_jobs.job_store_path(vault_root).is_file()
                        ):
                            # A request can update the queue while we copy the original.
                            store = media_jobs.MediaJobStore(vault_root, create=False)
                            pending = store.get_by_binary(correction_speech_original, readonly=True)
                            if pending is not None and pending.do_ocr and pending.diarize is not None:
                                diarize = pending.diarize
                            if pending is not None and pending.do_ocr and pending.tracks is not None:
                                tracks = pending.tracks
                            multilingual = pending is not None and pending.language_mode == LANGUAGE_MODE_MULTILINGUAL
                            if pending is not None and pending.do_ocr and (pending.language is not None or multilingual):
                                language_pin = (pending.language, multilingual)
                        capture = dict(
                            content="", title=item_title, artifact=add_module.SourceArtifact(
                                staged_path=artifact.path,
                                filename=artifact.filename,
                                content_type=artifact.content_type,
                                diarize=diarize,
                                tracks=tracks,
                                language_pin=language_pin,
                                reused_page=(
                                    source_fields["correction"].old_source if correction_speech_original is not None else None
                                ),
                            ),
                            identity_check=identity.frontmatter() if identity is not None else None,
                            import_capture=import_capture,
                            _import_resume=resumed,
                            transcript=transcript,
                            **source_fields,
                        )
                        try:
                            result = add_module.add(vault_root, source_schema, **capture)
                        except image_lineage.ParentChanged:
                            result = add_module.add(vault_root, source_schema, _derivative_declared_only=True, **capture)
                    elif import_capture is not None:
                        admitted = duplicates.named_duplicate(
                            vault_root, duplicate.sidecar_path, sha256=artifact.sha256,
                            lane=duplicates.SOURCES, protected=import_capture.protected, keeps_original=True,
                        )
                        if admitted is None or admitted.ref != duplicate.ref:
                            raise SafeFetchError("IMPORT_RECEIPT_UNAVAILABLE", "The duplicate Source could not be verified.")
                        import_capture.commit_duplicate(vault_root, admitted)
                        wrote_import_receipt = True
                        mark_active_mutation_committed()
                if _wrote(duplicate):
                    mark_active_mutation_committed()
                if duplicate is not None:
                    outcomes[index] = _earlier_source_outcome(vault_root, artifact, duplicate, transcript)
                    continue
                payload = _with_unavailable_warning(result.as_dict(), available, "this file")
                if payload.get("artifact_path"):
                    warnings = list(payload.get("warnings") or [])
                    _schedule_media(
                        manager, vault_root, str(payload["artifact_path"]), warnings,
                        kept="the original", operation="capture_source_media",
                    )
                    payload = {**payload, "warnings": warnings}
                # Every file shares one domain request; the first commit's
                # record is the one that chose the destination.
                resolution = resolution or payload.get("vocabulary_resolution")
                if isinstance(payload.get("sensitivity"), dict):
                    sensitivity_reports.append(payload["sensitivity"])
                # A compact terminal reads `stored_path`, `media_id` and the other
                # receipt fields through a bounded projection. A committed row
                # whose field does not read keeps its state, loses that field and
                # names it in `unverified_fields`; it never becomes a failure.
                # The projection keeps `path`, `page` and `ref` beside them.
                stored_path = payload.get("artifact_path")
                outcomes[index] = {
                    "file_id": artifact.file_id,
                    "outcome": "stored",
                    "stored_path": stored_path,
                    "path": stored_path,
                    "page": payload["path"],
                    "ref": payload["ref"],
                    "size": payload.get("size"),
                    "hash": payload.get("hash"),
                    "hash_algorithm": payload.get("hash_algorithm"),
                    "media_id": None,
                    "content_type": artifact.content_type,
                    "warnings": [*transcript_warnings, *(payload.get("warnings") or [])],
                }
                if transcript:
                    outcomes[index]["transcription"] = {"state": "recorded", "page": payload["path"]}
                _name_tables(vault_root, outcomes[index], artifact)
                if isinstance(payload.get("document_container"), Mapping):
                    outcomes[index]["document_container"] = dict(payload["document_container"])
                if identity is not None:
                    outcomes[index]["identity"] = identity.reply()
                    # Stored with the row, so a replayed reply offers the same next step.
                    outcomes[index]["correctable"] = source_corrections.can_record(vault_root, payload["ref"])
                source_result_attribution.bind(outcomes[index], (result.ref,))
                if import_capture is not None:
                    import_capture.finish(vault_root)
            except (SafeFetchError, PreserveError) as error:
                outcomes[index] = _failed(artifact.file_id, error)
            except source_capture.SourceCaptureError as error:
                if key is None:
                    raise
                code, _, reason = str(error).partition(":")
                outcomes[index] = _failed(artifact.file_id, SafeFetchError(code, reason.strip()))
            except add_module.AddError as error:
                outcomes[index] = _failed(
                    artifact.file_id, SafeFetchError(error.code, error.reason)
                )
            except OpError as error:
                if not _refused_before_commit(error, body_started=body_started):
                    raise
                outcomes[index] = _busy_failed(artifact.file_id)
                refusals.append(error)
    finally:
        _release_staged(vault_root, staged, outcomes)
    if staged and len(refusals) == len(staged):
        # Nothing began, so the call stays retryable under its own key instead of recording a failure.
        raise refusals[0]

    resolved = [outcome for outcome in outcomes if outcome is not None]
    already_stored = sum(1 for outcome in resolved if outcome.get("state") == "already_stored")
    stored = sum(1 for outcome in resolved if outcome.get("outcome") == "stored") - already_stored
    out: dict = {
        "files": resolved,
        "summary": {"stored": stored, "failed": len(resolved) - stored - already_stored},
    }
    if already_stored:
        # Only when a copy was reused, so a call that stores every file keeps its summary as it was.
        out["summary"]["already_stored"] = already_stored
    if resolution is not None:
        out["vocabulary_resolution"] = resolution
    if sensitivity_reports:
        out["sensitivity"] = _call_sensitivity(vault_root, sensitivity_reports)
    if source_fields.get("custody_only") is True:
        # The resolved mark (a correction carries its predecessor's): the outcome line says so.
        out["custody_only"] = True
    return out if wrote_import_receipt else _unless_written(out)


def _original_beside(vault_root: Path, page: str, stored: str, sha256: object) -> str | None:
    """Where the original of the card `page` stands when that card records it in another folder.

    None unless the file beside the card holds the recorded bytes and the caller may read it: a card that moved
    without its original still names the right place.
    """
    from . import media_store, reserved_paths, source_corrections

    beside = PurePosixPath(page).with_name(PurePosixPath(stored).name)
    if (
        beside.as_posix() == stored
        or PurePosixPath(page) not in _expected_companion_paths(beside, lane="source")
        or not source_corrections.may_read(vault_root, beside.as_posix())
    ):
        return None
    digest = hashlib.sha256()
    try:
        with media_store.open_original(vault_root, beside.as_posix()) as original:
            while chunk := original.stream.read(1 << 20):
                digest.update(chunk)
    except (OSError, ValueError, reserved_paths.ReservedPathLeafError, media_store.MediaStoreError):
        return None
    return beside.as_posix() if digest.hexdigest() == sha256 else None


def capture_source_correction(
    vault_root: Path,
    *,
    source_schema: object,
    title: str,
    correction: Mapping[str, object],
    **source_fields: object,
) -> dict:
    """Correct a binary Source's metadata with no new upload: its stored original becomes the successor's.

    A field the call sets wins, and every field it omits (kind, url, domain, projects, tags, document form
    and the reason for capture) carries over from the predecessor, so a call that names only what was wrong
    keeps the rest. The predecessor's original is copied under a held handle and hashed as it is copied. A copy
    whose SHA-256 differs from the one the predecessor recorded is refused with `SOURCE_ORIGINAL_CHANGED` and
    nothing is written. The successor then commits through the ordinary capture, so every correction guard
    applies: the historical page hash, one successor per predecessor, canonical identity, authority and egress.
    """
    from . import add as add_module
    from . import (
        media_engines,
        media_store,
        media_types,
        reserved_paths,
        source_capture,
        source_corrections,
    )
    from .governance import raw_protection as raw_guard

    plan = source_corrections.prepare_correction(vault_root, correction)
    metadata, _body, _front = parse_frontmatter(plan.old_source)
    carried = add_module.correction_carry(plan.old_source)
    source_fields = {**source_fields, **{name: value for name, value in carried.items() if source_fields.get(name) is None}}
    if source_fields.get("source_type") is None:
        raise add_module.kind_required(vault_root, supplied=None)
    recorded, stored, filename = (metadata.get(name) for name in ("binary_sha256", "evidence_file", "original_filename"))
    if isinstance(stored, str) and stored and (place := _original_beside(vault_root, plan.old_path, stored, recorded)):
        raise source_corrections.card_outdated(plan.old_path, stored, place)
    if (
        not all(isinstance(value, str) and value for value in (recorded, stored, filename))
        # The page is vault data: an original outside its own folder is some other file's bytes.
        or PurePosixPath(stored).parent != PurePosixPath(plan.old_path).parent
    ):
        raise ValueError(
            "SOURCE_CORRECTION_CONTENT_REQUIRED: this Source holds no stored original to reuse; "
            "correct it with content, or send the corrected file"
        )
    expected = source_fields.get("expected_sha256")
    if expected is not None and expected != recorded:
        raise source_capture.SourceCaptureError(
            "SOURCE_HASH_MISMATCH: expected_sha256 differs from the stored original this correction reuses"
        )
    unreadable = (
        "SOURCE_ORIGINAL_CHANGED: the stored original of this Source cannot be read; "
        "correct it with the corrected file instead"
    )
    # The card can be released while its original is not: a copy would then hand out the withheld bytes.
    if not source_corrections.may_read(vault_root, stored):
        raise ValueError(unreadable)
    descriptor, name = tempfile.mkstemp(prefix="exomem-correction-", suffix=Path(str(filename)).suffix)
    staged_path = Path(name)
    digest = hashlib.sha256()
    try:
        # The storage-aware reader: in shared original storage no file holds the logical path, and the
        # bytes come from the pool object its filing binds. The SHA-256 check below still decides reuse.
        with os.fdopen(descriptor, "wb") as copy, media_store.open_original(vault_root, stored) as original:
            size = 0
            while chunk := original.stream.read(1 << 20):
                digest.update(chunk)
                copy.write(chunk)
                size += len(chunk)
    except (OSError, reserved_paths.ReservedPathLeafError, media_store.MediaStoreError):
        staged_path.unlink(missing_ok=True)
        raise ValueError(unreadable) from None
    if digest.hexdigest() != recorded:
        staged_path.unlink(missing_ok=True)
        raise ValueError(
            "SOURCE_ORIGINAL_CHANGED: the stored original no longer matches the SHA-256 this Source recorded; "
            "correct it with the corrected file instead"
        )
    ingested = metadata.get("ingested_into")
    staged = StagedArtifact(
        "stored-original", staged_path, size, digest.hexdigest(),
        str(metadata["original_content_type"]) if metadata.get("original_content_type") else None, str(filename),
        diarize=diarize_pin(plan.old_source),
    )
    original_path = vault_root.resolve() / stored
    speech_original = (
        original_path if media_types.media_type_for(original_path) in media_engines.SPEECH_KINDS else None
    )
    return _commit_staged_sources(
        vault_root, source_schema=source_schema, title=title, staged={0: staged}, outcomes=[None],
        correction_speech_original=speech_original,
        source_fields={
            **source_fields,
            # The plan read above, so `add` commits what was checked here.
            "correction": plan,
            # A successor is never less protected than its predecessor.
            "raw_protection": bool(source_fields.get("raw_protection")) or raw_guard.marked(plan.old_path),
            "ingested_into": [str(entry) for entry in ingested] if isinstance(ingested, list) else [],
        },
    )


_EVIDENCE_SOURCE_ACCESS: ContextVar[Callable[[], tuple[bool, list[str]]] | None] = ContextVar(
    "evidence_source_access", default=None,
)


@contextmanager
def evidence_source_access(resolve: Callable[[], tuple[bool, list[str]]]) -> Iterator[None]:
    """Resolve restrictions on related Sources inside the Evidence commit guard."""
    token = _EVIDENCE_SOURCE_ACCESS.set(resolve)
    try:
        yield
    finally:
        _EVIDENCE_SOURCE_ACCESS.reset(token)


def current_evidence_source_access() -> Callable[[], tuple[bool, list[str]]] | None:
    """Return the resolver without reading Source access outside the commit guard."""
    return _EVIDENCE_SOURCE_ACCESS.get()


@_names_unapplied_files
def preserve_artifacts(
    vault_root: Path,
    *,
    scope: str,
    category: str,
    files: list[Mapping[str, object]],
    adoption: Mapping[str, object] | None = None,
    transcriptions: list[Mapping[str, object]] | tuple = (),
    raw_protection: bool = False,
    archive: str | None = None,
    description: str | None = None,
    sensitivity: Sequence[str] | None = None,
    title: str | None = None,
    domain: str | None = None,
) -> dict:
    """Stage remote files first, then preserve each append-only artifact under a narrow guard.

    A transcription is written only with its original: as the extracted text
    of the original's own page, in the same write that stores the bytes. An
    original that is already stored or that fails records no transcription.

    `description` is one caption for every file in the call. Like a
    transcription, it is written only with a newly stored original.

    `title` titles the page of a one-file call, else the first sentence of `description` does. Several files keep
    their names, because one caption fits every file and one title would make the pages indistinguishable; a
    `title` sent with several files is named in each stored file's warnings. `domain` is one subject domain for
    every file; each new original's page holds its key in `topics`. Like the caption, neither is recorded on an
    original that is already stored, and the outcome says so.

    `sensitivity` is one list of sensitivity classes for every file in the call, recorded on each new original's
    page. An original that is already stored keeps the classes its page holds, and the outcome names the
    declaration it did not take.

    With `archive="members"` each file is a held zip, kept as its members
    exactly as `/upload` with `archive=members` keeps it; see `_preserve_members`.
    """
    if archive not in (None, "members"):
        raise OpError(
            "INVALID_PRESERVE",
            f"archive {archive!r} is not supported",
            'Pass archive="members" to keep a held zip as its members, or omit archive.',
            details={"field": "archive", "accepted_values": ["members"]},
        )
    if archive is not None and (adoption is not None or transcriptions):
        # Either would be dropped silently: an adoption commits the zip's own bytes,
        # and a members preservation has no original page to carry a transcription.
        raise OpError(
            "INVALID_PRESERVE",
            "archive=members takes neither adoption nor transcriptions",
            "Preserve the held zip with archive alone, or drop archive to keep the zip as one file.",
            details={"field": "archive", "accepted_form": "archive with scope, category and held files"},
        )
    for field, label, supplied in (
        ("description", "a caption", description), ("title", "`title`", title), ("domain", "`domain`", domain),
    ):
        if (archive is not None or adoption is not None) and supplied is not None:
            # Either would drop it silently: an adoption commits the handed file's own page,
            # and a members preservation has no original page to carry a caption, a title or a domain.
            raise OpError(
                "INVALID_PRESERVE",
                f"{label} is not accepted with an adoption or archive=members",
                f"Drop {label if field != 'description' else 'the caption'}, or save the file without adoption or archive.",
                details={"field": field},
            )
    # Before anything is staged: an unknown class refuses the whole call and nothing is fetched or written.
    declared_sensitivity = None if sensitivity is None else sensitivity_classes.validated(vault_root, sensitivity)
    if archive is not None and declared_sensitivity:
        # A members preservation has no original page to carry a class, and the members' pages are not classified here.
        raise OpError(
            "INVALID_PRESERVE",
            "a sensitivity class is not accepted with archive=members",
            "Drop the class, or save the file without archive and classify its page.",
            details={"field": "sensitivity"},
        )
    caption_warnings: list[str] = []
    if description is not None:
        from .preserve import redact_capture_text

        _content, description, _text, caption_warnings = redact_capture_text(description=description)
    # Before anything is staged: an over-long `title` refuses the whole call.
    chosen_title = evidence_title.capture_title(title, description)
    one_file = isinstance(files, list) and len(files) == 1
    page_title = chosen_title if one_file else None
    if adoption is not None:
        if transcriptions:
            _refuse_transcriptions("transcriptions are not accepted with an adoption")
        return _preserve_evidence_adoption(
            vault_root,
            scope=scope,
            category=category,
            files=files,
            adoption=adoption,
            raw_protection=raw_protection,
            sensitivity=declared_sensitivity,
        )
    # Before the empty-batch shortcut: a malformed destination is a property of
    # the call, so `files=[]` with `scope="a/b"` must refuse rather than report
    # a successful batch of nothing.
    _validate_destination(scope, category)
    transcribed = _transcriptions_by_file(transcriptions, files)
    if not isinstance(files, list) or not files:
        return _batch_result([])
    if len(files) > MAX_FILES:
        error = SafeFetchError("TOO_MANY_FILES", "too many files in one request")
        return _batch_result(
            [
                _failed(str(file.get("file_id") or "") if isinstance(file, Mapping) else "", error)
                for file in files
            ]
        )
    budget = fetch_budget()
    batch_deadline = _monotonic() + _BATCH_DEADLINE_SECONDS
    staged: dict[int, StagedArtifact] = {}
    outcomes: list[dict | None] = [None] * len(files)
    from .write_intake_inputs import BorrowedSource, current_source_attempt, saved_by_core

    if is_claimed := isinstance(borrowed := current_source_attempt(vault_root), BorrowedSource):
        # The save core's door claimed the upload before it asked the core (`save_state_files.hold_evidence`).
        staged, outcomes = {**borrowed.files}, borrowed.refusals
    for index, file in enumerate([] if is_claimed else files):
        if not isinstance(file, Mapping):
            outcomes[index] = _failed("", SafeFetchError("INVALID_FILE", "file handle is invalid"))
            continue
        try:
            _file_id(file)
            if not isinstance(file.get("download_url"), str) or not file["download_url"].strip():
                raise SafeFetchError("INVALID_FILE", "download_url is required")
            _content_type(file.get("mime_type"))
            if archive is not None:
                from . import write_intake_pins
                from .held_uploads import is_held_reference

                if file.get("diarize") is not None or file.get("tracks") is not None:
                    raise SafeFetchError("INVALID_FILE", "archive=members takes no speaker-label choice or tracks")
                # A kept save's pinned file is the held upload that its refused call sent.
                if not (is_held_reference(file["download_url"])
                        or write_intake_pins.is_handle(file["download_url"])):
                    # The manifest records what verified the zip's SHA-256 (`upload` or `session`);
                    # a fetched attachment had neither, so only a held upload can be kept as members.
                    raise SafeFetchError(
                        "INVALID_FILE",
                        "archive=members takes a held upload: send the zip with "
                        + capabilities.active_call_text("transfer_artifact", {"operation": "upload", "hold": True})
                        + " and pass that handle",
                    )
            staged[index] = stage_artifact(
                file, budget, batch_deadline=batch_deadline, vault_root=vault_root, lane="evidence", index=index
            )
        except SafeFetchError as error:
            file_id = str(file.get("file_id") or "") if isinstance(file, Mapping) else ""
            outcomes[index] = _failed(file_id, error)

    manager = active_manager()
    refusals: list[OpError] = []
    body_started = False
    sensitivity_reports: list[Mapping[str, object]] = []

    @contextmanager
    def commit_guard() -> Iterator[None]:
        nonlocal body_started
        with manager.absorbing_mutation_guard(
            vault_root,
            request_id=active_mutation_request_id(),
            operation="preserve_artifacts_commit",
        ):
            body_started = True
            yield

    try:
        for index, artifact in _subtitles_first(staged):
            body_started = False
            try:
                if (
                    not artifact.file_id
                    or len(artifact.file_id) > _MAX_FILE_ID_CHARS
                    or artifact.content_type is not None
                    and len(artifact.content_type) > _MAX_CONTENT_TYPE_CHARS
                ):
                    raise SafeFetchError("INVALID_FILE", "staged file metadata is invalid")
                if archive is not None:
                    # A zip kept as members has no original to look up: its blobs are per-family
                    # content-addressed members, and the same archive in one family is one manifest.
                    outcomes[index] = _preserve_members(
                        vault_root, artifact, scope=scope, category=category, guard=commit_guard
                    )
                    continue
                if (leaf := saved_by_core(vault_root, index, page_title)) is not None:
                    sensitivity_reports += [leaf["sensitivity"]] if "sensitivity" in leaf else []
                    continue
                transcription = transcribed.get(index)
                with commit_guard():
                    resolve_access = current_evidence_source_access()
                    current_protection, current_sensitivity = (
                        resolve_access() if resolve_access is not None else (raw_protection, declared_sensitivity)
                    )
                    protected = validate_raw_capture(
                        artifact.filename, destination=_destination(vault_root, "Evidence", scope, category),
                        raw_protection=current_protection,
                    )
                    # A retry under a new identity must report what is already there rather than write a
                    # second copy of one fact into an append-only tree, and two identical files, in this
                    # batch or two calls, must not both find nothing. So the lookup runs under the same hold
                    # that stores a miss.
                    held = evidence_reuse.reuse(
                        vault_root, scope=scope, category=category, sha256=artifact.sha256, protected=protected,
                        filename=artifact.filename, description=description, sensitivity=current_sensitivity,
                        title=page_title if title is not None else None, domain=domain,
                    )
                    if held.duplicate is None:
                        with artifact.path.open("rb") as stream:
                            result = preserve_stream(
                                vault_root,
                                scope=scope,
                                category=category,
                                filename=artifact.filename,
                                stream=stream,
                                content_type=artifact.content_type,
                                max_bytes=budget.max_file_bytes,
                                raw_protection=current_protection,
                                media_pending=True,
                                diarize=artifact.diarize,
                                tracks=artifact.tracks,
                                description=description,
                                sensitivity=current_sensitivity,
                                title=page_title,
                                domain=domain,
                                **(
                                    {"text": transcription, "text_origin": "client"}
                                    if transcription
                                    else {}
                                ),
                            )
                # A reused copy writes nothing unless it adds a family to its page, and the audit chain does not
                # advance. An all-duplicate batch, which is what retrying under a new identity produces, is
                # marked unwritten by `_batch_result`, so it settles with the request and receipt identity and
                # without a commit.
                if _wrote(held.duplicate):
                    mark_active_mutation_committed()
                if held.duplicate is not None:
                    outcomes[index] = {
                        "file_id": artifact.file_id,
                        **held.duplicate.receipt(size=artifact.size, content_type=artifact.content_type),
                    }
                    disclose_retained_speaker_choice(outcomes[index], artifact.diarize, artifact.tracks)
                    if (kept_text := _redacted_transcript(transcribed, index)[0]) is not None:
                        outcomes[index]["transcription"] = _transcription_outcome(
                            vault_root, held.duplicate.sidecar_path, kept_text)
                    left_out = {entry["field"] for entry in held.duplicate.fields_not_applied}
                    if description is not None:
                        outcomes[index]["caption"] = (
                            {"state": "not_recorded", "reason": _PAGE_UNCHANGED} if "description" in left_out
                            else {"state": "recorded", "page": held.duplicate.sidecar_path})
                    for field in ("title", "domain"):
                        if field in left_out:
                            outcomes[index][field] = {"state": "not_recorded", "reason": _PAGE_UNCHANGED}
                    _add_citation(outcomes[index], held.duplicate.sidecar_path)
                    continue
                payload = result.as_dict()
                warnings = list(payload.get("warnings") or [])
                if not held.available:
                    warnings.append(duplicates.unavailable_warning("this file"))
                _schedule_media(
                    manager, vault_root, payload.get("path") or payload.get("stored_path"), warnings,
                    kept="evidence", operation="preserve_artifacts_media",
                )
                stored_path = payload.get("stored_path") or payload.get("path")
                outcomes[index] = {
                    "file_id": artifact.file_id,
                    "outcome": "stored",
                    "state": "stored",
                    "stored_path": stored_path,
                    "path": stored_path,
                    "sidecar_path": payload.get("sidecar_path"),
                    "ref": payload.get("ref"),
                    "size": payload.get("size"),
                    "hash": payload.get("hash"),
                    "hash_algorithm": payload.get("hash_algorithm"),
                    "media_id": payload.get("media_id"),
                    "content_type": payload.get("content_type"),
                    "warnings": warnings,
                }
                if isinstance(payload.get("document_container"), Mapping):
                    outcomes[index]["document_container"] = dict(payload["document_container"])
                if isinstance(payload.get("sensitivity"), Mapping):
                    sensitivity_reports.append(payload["sensitivity"])
                if transcription:
                    outcomes[index]["transcription"] = {
                        "state": "recorded",
                        "page": payload.get("sidecar_path"),
                    }
                if description is not None:
                    outcomes[index]["caption"] = {"state": "recorded", "page": payload.get("sidecar_path")}
                    outcomes[index]["warnings"] = [*caption_warnings, *outcomes[index]["warnings"]]
                if title is not None and not one_file:
                    # One title cannot tell several pages apart, so each keeps its file name; say so.
                    outcomes[index]["warnings"] = [*outcomes[index]["warnings"], one_title_warning(len(files))]
                _add_citation(outcomes[index], payload.get("sidecar_path"))
                if isinstance(payload.get("tables"), Mapping):
                    outcomes[index]["tables"] = payload["tables"]
            except (PreserveError, SafeFetchError) as error:
                outcomes[index] = _failed(artifact.file_id, error)
            except OpError as error:
                if not _refused_before_commit(error, body_started=body_started):
                    raise
                outcomes[index] = _busy_failed(artifact.file_id)
                refusals.append(error)
    finally:
        _release_staged(vault_root, staged, outcomes)
    if staged and len(refusals) == len(staged):
        # Nothing began, so the call stays retryable under its own key instead of recording a failure.
        raise refusals[0]
    result = _batch_result(outcomes)
    if sensitivity_reports:
        result["sensitivity"] = _call_sensitivity(vault_root, sensitivity_reports)
    return result


#: Characters that end or split a wikilink target (`#` heading, `|` alias, brackets), so a path holding one cannot be cited.
_WIKILINK_DELIMITERS = frozenset("#|[]")


def one_title_warning(count: int) -> str:
    return (f"`title` names one file and this call saved {count}, so each page keeps its file name. "
            "Save each file in its own call to title it.")


def _add_citation(outcome: dict, page_path: object) -> None:
    """Give a kept original the wikilink that text about it carries, as an observation cites a Source."""
    if not (isinstance(page_path, str) and page_path.endswith(".md") and isinstance(outcome.get("stored_path"), str)):
        return
    if _WIKILINK_DELIMITERS & set(page_path):
        outcome["warnings"] = [*(outcome.get("warnings") or []),
                               "No cite: the file name holds a wikilink delimiter; cite its page by its ref."]
        return
    outcome["cite"] = f"[[{page_path[: -len('.md')]}|{Path(outcome['stored_path']).name}]]"


def _preserve_members(
    vault_root: Path,
    artifact: StagedArtifact,
    *,
    scope: str,
    category: str,
    guard: Callable[[], object],
) -> dict:
    """Keep one held zip as its members, exactly as `/upload` with `archive=members` keeps it.

    Members and manifest are always owner-only, whatever `raw_protection` says. A zip
    already kept in this family is `already_stored` and writes no member again; an
    import reads the members through the returned manifest `path`.
    """
    from . import archive_members

    try:
        with artifact.path.open("rb") as stream:
            receipt, stored = archive_members.preserve_members(
                vault_root,
                guard=guard,
                scope=scope,
                category=category,
                filename=artifact.filename,
                stream=stream,
                max_bytes=artifact.size,
                verified="upload",
                sha256=artifact.sha256,
            )
    except archive_members.ArchiveError as error:
        return _failed(artifact.file_id, SafeFetchError(error.code, error.reason))
    if stored or receipt["archive"].get("restored"):
        # A replay that restores no blob wrote nothing, so `_unless_written` settles it like any other reuse.
        mark_active_mutation_committed()
    receipt.pop("sidecar_path", None)
    return {"file_id": artifact.file_id, **receipt}


#: More than a day of unbroken speech, so it stops a runaway and no real recording. It also keeps a transcription of one
#: byte per character inside the 4 MiB that one request may hold. A text longer than a page goes on part pages.
MAX_TRANSCRIPTION_CHARS = 2_000_000


def _refuse_transcriptions(
    reason: str, remediation: str = "Name each transcription by the `file_id` of one supplied file.",
) -> None:
    raise OpError("INVALID_PRESERVE", reason, remediation, details={"field": "transcriptions", "reason": reason})


def _transcriptions_by_file(
    transcriptions: object, files: object
) -> dict[int, str]:
    """Validate transcriptions against the supplied files, before anything is staged.

    Each transcription is bound to the position of the one file its `file_id`
    names, never to the label itself: a label is caller-editable, so when
    transcriptions are supplied every file's `file_id` must be unique.
    """
    if not transcriptions:
        return {}
    if not isinstance(transcriptions, (list, tuple)) or len(transcriptions) > MAX_FILES:
        _refuse_transcriptions(f"transcriptions must be a list of at most {MAX_FILES} objects")
    supplied: dict[str, int] = {}
    for index, file in enumerate(files if isinstance(files, (list, tuple)) else ()):
        if isinstance(file, Mapping) and isinstance(file.get("file_id"), str):
            label = file["file_id"].strip()
            if label in supplied:
                _refuse_transcriptions(
                    "file_id values must be unique when transcriptions are supplied"
                )
            supplied[label] = index
    by_file: dict[int, str] = {}
    for item in transcriptions:
        file_id = item.get("file_id") if isinstance(item, Mapping) else None
        text = item.get("text") if isinstance(item, Mapping) else None
        if (
            not isinstance(item, Mapping)
            or set(item) != {"file_id", "text"}
            or not isinstance(file_id, str)
            or not isinstance(text, str)
            or not text.strip()
        ):
            _refuse_transcriptions("each transcription is {file_id, text} with non-empty text")
        if len(text) > MAX_TRANSCRIPTION_CHARS:
            _refuse_transcriptions(
                f"a transcription has {len(text):,} characters, and one may have at most {MAX_TRANSCRIPTION_CHARS:,}",
                "Save the file without this transcription, and save the text as a file of its own.",
            )
        file_id = file_id.strip()
        if file_id not in supplied:
            _refuse_transcriptions("a transcription names no supplied file")
        if supplied[file_id] in by_file:
            _refuse_transcriptions("a file has more than one transcription")
        by_file[supplied[file_id]] = text
    return by_file
