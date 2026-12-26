"""Recover canonical originals through the existing custody and disclosure owners."""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import re
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack, asynccontextmanager, contextmanager, nullcontext
from contextvars import Context, ContextVar
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit, urlunsplit

from . import (
    access,
    context_refs,
    download_links,
    held_fs,
    media_restore,
    media_store,
    originals,
    request_budget,
    reserved_paths,
    source_corrections,
    source_custody,
    upload_tokens,
    vault,
)
from .governance import companions, connector_boundary, egress, policy, raw_protection
from .governance.principal import effective_principal, request_scope

RESOURCE_PATH = "original/"
# Where a grant URI is emitted; `grant_of` reads one in either scheme.
RESOURCE_PREFIX = f"{context_refs.SCHEME}://{RESOURCE_PATH}"


def grant_of(uri: str) -> str | None:
    """The grant a stored-original resource URI carries in either scheme, else None."""
    return context_refs.parse_ref(uri, RESOURCE_PATH)


@dataclass(slots=True, repr=False)
class _NativeGrantState:
    """Middleware-owned custody and completion for one native resource request."""

    grant: str | None
    completed: bool = False


_NATIVE_GRANT: ContextVar[_NativeGrantState | None] = ContextVar("exomem_native_original_grant", default=None)
# Two simultaneous held originals bound open descriptors and the hashing work for a file with no record.
_SLOTS = threading.BoundedSemaphore(2)
# This matches only the fixed signed protocol syntax, never a user's vocabulary or intent.
_CAPABILITY = re.compile(r"v4\.[0-9]{1,12}\.[0-9a-f]{1,32768}\.[0-9a-f]{64}")
# A short download link id in a logged request target, in the format download_links fixes.
_SHORT_GRANT = re.compile(r"grant=" + download_links.ID_PATTERN.pattern + r"(?![A-Za-z0-9_-])")


#: The code of a download that only the links in the file refuse.
LINK_UNAVAILABLE = "LINK_UNAVAILABLE"


class RecoveryUnavailable(ValueError):
    """Missing, changed and withheld originals share one content-free refusal."""

    def __init__(self):
        super().__init__(
            "ORIGINAL_UNAVAILABLE: original recovery is unavailable; retry or request a fresh handoff"
        )


class RecoveryDeferred(RecoveryUnavailable):
    """Check the notice at disclosure, after the transport has revalidated the issuing session."""

    def __init__(self, notice: Callable[[], media_store.RestoreReadOnly | None]):
        super().__init__()
        self.notice = notice


class RecoveryLinked(RecoveryUnavailable):
    """The caller may have the file, but its text holds a link that the caller cannot open. `reason` says so."""

    def __init__(self, reason: str):
        ValueError.__init__(self, f"{LINK_UNAVAILABLE}: {reason}")
        self.reason = reason


class RecoveryBusy(RecoveryUnavailable):
    """Both original slots are in use. The slot is taken before any path is resolved, so this says nothing about a path."""

    def __init__(self):
        ValueError.__init__(self, "ORIGINAL_BUSY: other originals are being read or fetched back; retry shortly")


# The reasons a deployment cannot hand out a download link. `download_files` and the audio read's excerpt give the
# same words for the same cause.
NO_SIGNING_REASON = "ORIGINAL_RECOVERY_UNAVAILABLE: private signing authority is unavailable"
NO_HTTPS_REASON = "ORIGINAL_RECOVERY_UNAVAILABLE: configure HTTPS for originals above the native response budget"
NO_DOWNLOAD_REASON = "ORIGINAL_RECOVERY_UNAVAILABLE: this caller may measure the recording but not download it"


class _CapabilityRedaction(logging.Filter):
    def filter(self, record):
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, target, version, status = record.args
            if isinstance(target, str):
                try:
                    # ASGI query strings retain '#' as query data rather than a browser fragment.
                    parsed = urlsplit(target, allow_fragments=False)
                    if any(key == "grant" for key, _ in parse_qsl(parsed.query, keep_blank_values=True)):
                        target = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "grant=artifact-capability-removed", ""))
                except ValueError:
                    target = "artifact-request-target-removed"
                # Uvicorn's AccessFormatter unpacks these five arguments positionally.
                record.args = tuple(
                    _CAPABILITY.sub("artifact-capability-removed", item) if isinstance(item, str) else item
                    for item in (client, method, target, version, status)
                )
                return True
        record.msg = _CAPABILITY.sub("artifact-capability-removed",
                                     _SHORT_GRANT.sub("grant=artifact-capability-removed", record.getMessage()))
        record.args = ()
        return True


REDACTED_LOGGERS = ("fastmcp.server.server", "uvicorn.access", "uvicorn.error")


def install_log_redaction() -> None:
    """FastMCP errors and Uvicorn access records must not retain delegated authority."""
    for name in REDACTED_LOGGERS:
        logger = logging.getLogger(name)
        if not any(isinstance(item, _CapabilityRedaction) for item in logger.filters):
            logger.addFilter(_CapabilityRedaction())


def signing_root() -> str | None:
    return upload_tokens.private_signing_root(
        os.environ.get("EVERMATTER_UPLOAD_TOKEN"), os.environ.get("EVERMATTER_JWT_SIGNING_KEY")
    )


def deployment(root: Path) -> str:
    # A grant cannot cross cells or another installation sharing signing configuration.
    binding = str(root.resolve()) + "\0" + os.environ.get("EVERMATTER_BASE_URL", "").rstrip("/")
    return hashlib.sha256(binding.encode()).hexdigest()


def native_max_bytes() -> int:
    # Base64 and JSON expand this payload; keep the default response comfortably below MCP's ingress budget.
    return max(0, int(os.environ.get("EVERMATTER_RECOVERY_NATIVE_MAX_BYTES", str(4 * 1024 * 1024))))


def set_remaining_lifetimes(deliveries: dict) -> None:
    """Report the time left after validation and any later downloads in the batch."""
    now = time.time()
    for delivery in deliveries.values():
        delivery["valid_for_seconds"] = max(0, int(delivery["expires_at"] - now))


def _companion(root: Path, path: str) -> tuple[str, dict]:
    try:
        found = originals.bound_companion(root, path)
    except vault.FRONTMATTER_PARSE_ERRORS as error:
        raise RecoveryUnavailable from error
    if found is None:
        raise reserved_paths.ReservedPathLeafError("MISSING")
    companion, frontmatter, _data = found
    if access.refuse_if_excluded(root, companion):  # The rules may name the page alone; its file then has no record.
        raise reserved_paths.ReservedPathLeafError("MISSING")
    return companion, frontmatter


def _resolve(root: Path, selected: str) -> tuple[str, dict]:
    path = originals.resolve_original_relative(root, selected)
    try:
        _, metadata = _companion(root, path)
    except reserved_paths.ReservedPathLeafError as error:
        if error.code != "MISSING" or not path.lower().endswith(".md"):
            raise RecoveryUnavailable from None
        try:
            path = source_corrections.resolve_current(root, path).selected_path
        except source_corrections.SourceCorrectionUnavailable:
            raise RecoveryUnavailable from None
        path, metadata = _page_original(root, path)
    return path, metadata


def _page_original(root: Path, page: str, *, max_bytes: int | None = None) -> tuple[str, dict]:
    """The original that `page` names and that names `page` as its own."""
    raw = reserved_paths.read_generic_bytes(root, page, max_bytes=max_bytes).data
    try:
        metadata, _, marker = vault.parse_frontmatter(raw.decode("utf-8"), strict=True)
    except vault.FRONTMATTER_PARSE_ERRORS as error:
        raise RecoveryUnavailable from error
    descriptor = metadata.get("governance_companion", {})
    artifact = descriptor.get("artifact_path") if isinstance(descriptor, dict) else None
    artifact = artifact or metadata.get("data_file") or metadata.get("evidence_file")
    if marker is None or not isinstance(artifact, str):
        raise RecoveryUnavailable from None
    artifact = originals.resolve_original_relative(root, artifact)
    companion, metadata = _companion(root, artifact)
    if companion != page:
        raise RecoveryUnavailable from None
    return artifact, metadata


#: The largest page that a preview opens to learn which file it holds. Past it, the caller names the file instead.
_MAX_NAMED_PAGE_BYTES = 8 * 1024 * 1024


def _named(root: Path, selected: str) -> tuple[str, dict]:
    """The original that this one page holds, or that `selected` is. It follows no correction."""
    from .record_governance import full_release_filter

    # A page is read before its path is tried as an original, which would open the pages beside it. The path may
    # also be a stored Markdown original of any size, so the read is bounded and comes before the release check,
    # which reads the whole page. The page tells which file it holds, so a caller who may not read it learns nothing.
    if selected.lower().endswith(".md"):
        try:
            held = _page_original(root, selected, max_bytes=_MAX_NAMED_PAGE_BYTES)
            if full_release_filter(root)(selected):
                return held
        except (RecoveryUnavailable, reserved_paths.ReservedPathLeafError, *vault.FRONTMATTER_PARSE_ERRORS):
            pass  # This page holds no file, so it can only be a stored Markdown original.
    return selected, _companion(root, selected)[1]


def _descriptor(path: str, metadata: dict, copied: reserved_paths.GenericFileCopy) -> dict:
    """The descriptor of the held bytes: the recorded one, refused unless the held copy has that identity."""
    descriptor = _recorded_descriptor(path, metadata)
    if descriptor["sha256"] != copied.sha256 or descriptor["size"] != copied.size:
        raise RecoveryUnavailable
    return descriptor


def _recorded_descriptor(path: str, metadata: dict) -> dict:
    """The descriptor that the companion records for the original at `path`, read without its bytes."""
    from .client_artifacts import _MAX_CONTENT_TYPE_CHARS

    sha256, size = metadata.get("binary_sha256"), metadata.get("binary_size")
    if not originals.is_sha256(sha256) or type(size) is not int or size < 0:
        raise RecoveryUnavailable
    binding = metadata.get("governance_companion")
    if isinstance(binding, dict):
        if (
            binding.get("artifact_path") != path
            or binding.get("artifact_sha256") != sha256
            or binding.get("artifact_size") != size
        ):
            raise RecoveryUnavailable
    elif metadata.get("data_file") != path and metadata.get("evidence_file") != path:
        raise RecoveryUnavailable
    name = metadata.get("original_filename")
    if (
        not isinstance(name, str)
        or not name
        or Path(name).name != name
        or any(ord(c) < 32 for c in name)
    ):
        raise RecoveryUnavailable
    # Older custody pages stored MIME only in transcription/adoption provenance. Keep inference explicit.
    provenance = metadata.get("transcription") or metadata.get("artifact_adoption") or metadata.get("adoption") or {}
    mime = metadata.get("original_content_type") or (provenance.get("content_type") if isinstance(provenance, dict) else None)
    source = "stored" if isinstance(mime, str) and mime else "filename"
    mime = mime if source == "stored" else mimetypes.guess_type(name)[0]
    if not mime:
        mime, source = "application/octet-stream", "fallback"
    if not isinstance(mime, str) or len(mime) > _MAX_CONTENT_TYPE_CHARS or any(ord(c) < 32 or ord(c) > 126 for c in mime):
        raise RecoveryUnavailable
    return {
        "path": path,
        "sha256": sha256,
        "size": size,
        "file_name": name,
        "mime_type": mime,
        "mime_type_source": source,
    }


def _admission_revision(root: Path, who, copied: reserved_paths.GenericFileCopy, *, check_access: bool = False) -> tuple:
    try:
        companion, _ = _companion(root, copied.relative_path)
        snapshot = reserved_paths.read_generic_bytes(root, companion)
        source_version = reserved_paths.require_generic_copy_source_version(copied)
        compiled = policy.load(root)
        access_policy = access.publication_policy_snapshot(root) if check_access else None
        if check_access and access_policy is None:
            raise RecoveryUnavailable
        return (
            compiled.fingerprint,
            compiled.blocked,
            compiled.conflicted,
            connector_boundary.cache_identity(root, who, compiled),
            snapshot.identity,
            hashlib.sha256(snapshot.data).hexdigest(),
            source_version,
            access_policy,
        )
    except (
        reserved_paths.ReservedPathLeafError,
        OSError,
        UnicodeError,
        vault.FrontmatterError,
        connector_boundary.BoundaryUnavailable,
    ) as error:
        raise RecoveryUnavailable from error


def _release(root: Path, copied: reserved_paths.GenericFileCopy, who, *, byte_proofs: dict,
             allow_capture: bool, selected: str | None = None,
             resolve: Callable[[Path, str], tuple[str, dict]] = _resolve,
             additional_release: Callable[[reserved_paths.GenericFileCopy], bool] | None = None,
             revalidate_closed: bool = False, expected_descriptor: dict | None = None) -> tuple:
    from .vault_store import read as store_read

    def fresh():
        source = reserved_paths.revalidate_held_binary(copied) if revalidate_closed else nullcontext(copied)
        with source as current:
            for proof in byte_proofs.values():
                reserved_paths.require_generic_copy_source_version(proof)
            check_access = additional_release is not None
            with (request_scope(who), store_read.request_snapshot(root, holder="original_release"),
                  companions.byte_proof_scope(byte_proofs, allow_capture=allow_capture)):
                before = _admission_revision(root, who, current, check_access=check_access)
                allowed = egress.release_allows_download(
                    root, current.relative_path, principal=who, artifact_copy=current
                )
                if not allowed and (reason := egress.download_refusal(
                        root, current.relative_path, principal=who, artifact_copy=current)) is not None:
                    raise RecoveryLinked(reason)
                if allowed and additional_release is not None:
                    allowed = additional_release(current)
                if allowed and selected is not None:
                    path, metadata = ((selected, _companion(root, selected)[1]) if selected == current.relative_path
                                      else resolve(root, selected))
                    if path != current.relative_path:
                        raise RecoveryUnavailable
                    descriptor = _descriptor(path, metadata, current)
                    if expected_descriptor is not None and descriptor != expected_descriptor:
                        raise RecoveryUnavailable
            # Close the first snapshot so a concurrent store change cannot hide behind its revision.
            with request_scope(who), store_read.request_snapshot(root, holder="original_release"):
                after = _admission_revision(root, who, current, check_access=check_access)
            for proof in byte_proofs.values():
                reserved_paths.require_generic_copy_source_version(proof)
            if not allowed or before != after:
                raise RecoveryUnavailable
            return after

    # Nested resolution scopes share a memo. An empty context forces this final pass to read live host authority.
    try:
        return Context().run(fresh)
    except reserved_paths.ReservedPathLeafError as error:
        raise RecoveryUnavailable from error


def require_revision(
    root: Path, who, copied: reserved_paths.GenericFileCopy, expected: tuple, *, byte_proofs: dict,
    additional_release: Callable[[reserved_paths.GenericFileCopy], bool] | None = None,
) -> None:
    current = Context().run(_admission_revision, root, who, copied, check_access=additional_release is not None)
    if current != expected:
        raise RecoveryUnavailable
    # Run full release after the asynchronous origin check: grant expiry and purpose are live authority too.
    if _release(root, copied, who, byte_proofs=byte_proofs, allow_capture=False,
                additional_release=additional_release) != expected:
        raise RecoveryUnavailable


def require_current(root: Path, copied: reserved_paths.GenericFileCopy, who, *, byte_proofs: dict | None = None,
                    selected: str | None = None,
                    additional_release: Callable[[reserved_paths.GenericFileCopy], bool] | None = None) -> tuple:
    try:
        reserved_paths.require_current_generic_copy(copied)
    except (reserved_paths.ReservedPathLeafError, OSError) as error:
        raise RecoveryUnavailable from error
    return _release(
        root, copied, who, byte_proofs={} if byte_proofs is None else byte_proofs, allow_capture=True,
        selected=selected, additional_release=additional_release,
    )


def require_retained_binding(root: Path, copied: reserved_paths.GenericFileCopy, who, descriptor: dict) -> tuple:
    """Recheck an exact, previously hashed binding without holding or restoring its original between checks."""
    # Commit gets its own bounded read of the same version after the writer prepares the new file.
    copied = replace(copied, deadline=request_deadline())
    return _release(root, copied, who, byte_proofs={}, allow_capture=True, selected=descriptor["path"],
                    revalidate_closed=True, expected_descriptor=descriptor)


def permits_pixels(root: Path, who, copied: reserved_paths.GenericFileCopy) -> bool:
    """Apply the independent access floors for image pixels to an admitted original."""
    path = copied.relative_path
    return (not access.refuse_if_excluded(root, path)
            and egress.content_permits(root, path, who, derived=True, artifact_copy=copied))


def permits_restore_notice(root: Path, path: str, who, *, derived: bool = False) -> bool:
    """A byte-bound release cannot authorise a notice about an original we could not fetch."""
    with request_scope(who):
        if not who.resolved or access.refuse_if_excluded(root, path):
            return False
        if derived and raw_protection.permits(root, path, who, derived=True, resolve_bytes=False) is not True:
            return False
        return egress._release_level_for_path_only_snapshot(
            root, path, principal=who, resolve_bytes=False, content_fingerprint=None,
        ) >= egress.LEVEL_FULL


def restore_notice(root: Path, path: str, who, *, derived: bool = False,
                   expected: originals.OriginalSnapshot | None = None,
                   binding_current: Callable[[], bool] | None = None) -> media_store.RestoreReadOnly | None:
    """Re-establish both the deferral and its release in a fresh scope. An uncertain original stays missing."""
    from .cli_ops import OpError

    def fresh():
        with request_scope(who):
            if binding_current is not None and not binding_current():
                return None
            current = originals.original_state(root, path)
            if current.state != "evicted" or expected is not None and current != expected:
                return None
            if permits_restore_notice(root, path, who, derived=derived):
                try:
                    media_store.require_custody_allowed(root, current)
                except media_store.RestoreReadOnly as refusal:
                    return refusal
            return None

    try:
        # The service keeps its configured vault path unresolved; the custody check compares resolved originals with it.
        root = Path(root).resolve()
        return Context().run(fresh)
    except (RecoveryUnavailable, reserved_paths.ReservedPathLeafError, media_store.MediaStoreError,
            held_fs.HeldFsError, OSError, UnicodeError, vault.FrontmatterError, connector_boundary.BoundaryUnavailable,
            originals.RetirementUnconfirmed, OpError):
        return None


@contextmanager
def stage(
    root: Path,
    selected: str,
    who,
    *,
    expected_sha256: str | None = None,
    expected: dict | None = None,
    byte_proofs: dict | None = None,
    materialize: bool = True,
    canonical: bool = False,
    strict_exit: bool = False,
    preflight: Callable[[str], bool] | None = None,
    additional_release: Callable[[reserved_paths.GenericFileCopy], bool] | None = None,
    restore: str = media_store.RESTORE_INLINE,
    delivery_deadline: float | None = None,
    bound_revision: list[tuple] | None = None,
):
    """Hold one original open for a request, with no private copy, and release it on refusal and cancellation.

    `restore=media_store.RESTORE_BACKGROUND` holds an evicted original as a media read does: it raises
    `media_restore.MediaRestoring` at once while a background thread restores it, never restoring in the request.
    """
    from .cli_ops import OpError

    if not who.resolved:
        raise RecoveryUnavailable
    if not _SLOTS.acquire(blocking=False):
        raise RecoveryBusy
    background = restore == media_store.RESTORE_BACKGROUND
    resolve = _named if canonical else _resolve
    try:
        with ExitStack() as stack:
            try:
                deadline = request_deadline() if delivery_deadline is None else delivery_deadline
                if delivery_deadline is not None and time.monotonic() >= deadline:
                    raise RecoveryBusy

                def binding():
                    return resolve(root, selected)

                bound = None
                if preflight is not None and not Context().run(preflight, selected):
                    raise RecoveryUnavailable
                bound = binding()
                path, metadata = bound
                if preflight is not None and path != selected and not Context().run(preflight, path):
                    raise RecoveryUnavailable
                # A background hold pins through `open_original`, which answers restoring instead of fetching here.
                if materialize and not background:
                    fetching = time.monotonic()
                    # One original, never a folder walk: a path that became a folder must not fetch what is below it.
                    stack.enter_context(media_store.local_originals(root, (path,), read=True, walk=False))
                    # The deadline bounds reading the file. Time spent fetching an evicted one back does not count:
                    # a deadline spent on the fetch refused a file that had just arrived.
                    if delivery_deadline is None:
                        deadline += time.monotonic() - fetching

                def recorded(version):
                    return media_store.cached_sha256(root, path, version, strict_custody=strict_exit)

                try:
                    # The hold hashes an ordinary file under the deadline, and `_descriptor` refuses bytes
                    # that differ from the binding. A lineage proof reads local bytes with no durable pin.
                    hold = (
                        media_store.hold_local_proof if not materialize
                        else partial(media_store.hold_original, restore=restore) if canonical or background
                        else reserved_paths.hold_generic_file
                    )
                    held = stack.enter_context(
                        hold(root, path, recorded_sha256=recorded, deadline=deadline, strict_exit=strict_exit)
                    )
                except reserved_paths.ReservedPathLeafError as error:
                    # A background hold already read pooled bytes through `open_original`.
                    if not materialize or canonical or background or error.code != "MISSING":
                        raise
                    # A pooled filing keeps no file at its logical path, so only its shared object holds the bytes.
                    # Only an object the pool already holds is read: an ordinary file that went missing is
                    # unavailable, and this read never fetches another copy.
                    try:
                        pooled = originals.pooled(root, path) is not None
                    except originals.RetirementUnconfirmed:
                        pooled = False
                    if not pooled:
                        raise
                    held = stack.enter_context(
                        media_store.hold_original(
                            root, path, recorded_sha256=recorded, deadline=deadline, strict_exit=strict_exit,
                            restore=restore,
                        )
                    )
                descriptor = _descriptor(path, metadata, held)
                if (
                    expected_sha256 is not None
                    and held.sha256 != expected_sha256
                    or expected is not None
                    and descriptor != expected
                ):
                    raise RecoveryUnavailable
                revision = require_current(root, held, who, byte_proofs=byte_proofs, additional_release=additional_release)
                if binding() != (path, metadata):
                    raise RecoveryUnavailable
                if bound_revision is not None:
                    bound_revision.append(revision)
                yield held, descriptor
                if strict_exit:
                    # Close the pin before checking the live file and authority in a fresh release scope.
                    stack.close()
                    _release(
                        root, held, who, byte_proofs={} if byte_proofs is None else byte_proofs,
                        selected=selected, resolve=resolve, allow_capture=True, additional_release=additional_release,
                        revalidate_closed=True, expected_descriptor=descriptor,
                    )
            except media_restore.MediaRestoring:
                raise  # Only a background hold raises it, and its caller answers "retry later", not "unavailable".
            except OpError as error:
                if error.code != source_custody.RETIRED:
                    raise
                raise RecoveryUnavailable from error  # An erased Source holds no file any more.
            except (
                reserved_paths.ReservedPathLeafError,
                media_store.MediaStoreError,
                held_fs.HeldFsError,
                OSError,
                UnicodeError,
                vault.FrontmatterError,
                connector_boundary.BoundaryUnavailable,
            ) as error:
                if isinstance(error, media_store.RestoreReadOnly):
                    if bound is None:
                        raise RecoveryUnavailable from None

                    def binding_current():
                        if binding() != bound:
                            return False
                        recorded = _recorded_descriptor(*bound)
                        return ((expected is None or recorded == expected)
                                and (expected_sha256 is None or recorded["sha256"] == expected_sha256))

                    raise RecoveryDeferred(partial(
                        restore_notice, root, bound[0], who, derived=additional_release is not None,
                        expected=error.snapshot, binding_current=binding_current,
                    )) from None
                raise RecoveryUnavailable from error
    finally:
        _SLOTS.release()


@asynccontextmanager
async def staged(root: Path, selected: str, who, **kwargs):
    """Hand off entered storage once; an abandoned worker owns its eventual cleanup."""
    from starlette.concurrency import run_in_threadpool

    proofs: dict[str, reserved_paths.GenericFileCopy] = {}
    manager = stage(root, selected, who, byte_proofs=proofs, **kwargs)
    ownership = threading.Lock()
    entered = False
    abandoned = False

    def enter():
        nonlocal entered
        result = manager.__enter__()
        with ownership:
            cleanup = abandoned
            entered = not cleanup
        if cleanup:
            manager.__exit__(None, None, None)
        return result

    try:
        copied, descriptor = await run_in_threadpool(enter)
        yield copied, descriptor, proofs
    finally:
        with ownership:
            abandoned = True
            cleanup = entered
            entered = False
        if cleanup:
            manager.__exit__(None, None, None)


def request_deadline() -> float:
    """The monotonic deadline of a delivery: the request budget's, else the budget from now."""
    seconds = request_budget.budget_seconds()
    budget = request_budget.current()
    return min(time.monotonic() + seconds, budget.deadline) if budget is not None else time.monotonic() + seconds


def claim(root: Path, capability: str, *, delivery: str):
    """The descriptor, issuer and expiry of a whole-file grant; every route that calls this serves whole files.

    A grant that names a region, rotation, tile or time range asks for a derivative, which no route that calls this
    serves: it is refused before any byte is read, as an unknown grant is.
    """
    result = upload_tokens.artifact_claim(
        capability, signing_root(), deployment=deployment(root), delivery=delivery
    )
    if result is None:
        raise RecoveryUnavailable
    *claim, derivative = result
    if derivative:
        raise RecoveryUnavailable
    return tuple(claim)


def pixel_claim(root: Path, capability: str):
    """An HTTPS grant for a cut of an image's pixels: (descriptor, principal, expiry, derivative), else None.

    None covers a whole-file grant, a grant that cuts something else and a refused grant alike; the caller then
    reads the grant as a whole-file claim, which refuses every derivative.
    """
    result = upload_tokens.artifact_claim(
        capability, signing_root(), deployment=deployment(root), delivery=upload_tokens.ARTIFACT_HTTPS
    )
    if result is None or not result[3]:
        return None
    # `cuts` is the table's closed attribute; "pixels" is the value its image keys declare.
    if any(upload_tokens.DERIVATIVE_KEYS[name].cuts != "pixels" for name in result[3]):
        return None
    return result


def excerpt_claim(root: Path, capability: str):
    """An HTTPS claim that may name a time range: (descriptor, principal, expiry, (start, end) or None).

    Only the ranged fetch reads this. The range must fit the audio read's excerpt cap.
    """
    from .audio_read import cap_seconds

    result = upload_tokens.artifact_range_claim(
        capability, signing_root(), deployment=deployment(root), delivery=upload_tokens.ARTIFACT_HTTPS,
        range_cap=float(cap_seconds()),
    )
    if result is None:
        raise RecoveryUnavailable
    return result


def native_principal(root: Path, uri: str, caller):
    grant = grant_of(uri)
    if grant is None:
        raise RecoveryUnavailable
    _, issuer, _ = claim(root, grant, delivery=upload_tokens.ARTIFACT_NATIVE)
    if (
        not caller.resolved
        or caller.audience_id != issuer.audience_id
        or caller.issuer_family != issuer.issuer_family
        or caller.client_binding != issuer.client_binding
        or caller.origin_session != issuer.origin_session
        or caller.session_id != issuer.session_id
    ):
        raise RecoveryUnavailable
    return issuer


@contextmanager
def native_grant_scope(grant: str | None):
    """Carry authority beside a sanitized resource URI so framework spans never see it."""
    state = _NativeGrantState(grant)
    token = _NATIVE_GRANT.set(state)
    try:
        yield state
    finally:
        _NATIVE_GRANT.reset(token)


def current_native_grant() -> str:
    state = _NATIVE_GRANT.get()
    if state is None or state.grant is None:
        raise RecoveryUnavailable
    return state.grant


def complete_native_grant(grant: str) -> None:
    """Record the leaf's final live session, release, version and expiry fence."""
    state = _NATIVE_GRANT.get()
    if state is None or state.grant is None or state.grant != grant:
        raise RecoveryUnavailable
    state.completed = True


def delegated_principal():
    """The caller's principal for reading an original: administrative ingress never carries over."""
    return replace(effective_principal(), administrative_ingress=False)


def describe(root: Path, selected: str, *, expected_sha256: str | None = None) -> dict:
    """The descriptor of a readable original under the caller's current authority; it mints no delivery."""
    who = delegated_principal()
    with stage(root, selected, who, expected_sha256=expected_sha256) as (_copied, descriptor):
        return descriptor


def _https_base() -> str | None:
    """The deployment's HTTPS base URL for download links, or None when it has none."""
    base = os.environ.get("EVERMATTER_BASE_URL", "").strip().rstrip("/")
    url = urlsplit(base)
    https = (
        url.scheme == "https"
        and bool(url.netloc)
        and not url.username
        and not url.password
        and not url.query
        and not url.fragment
    )
    return base if https else None


def _link(base: str, token: str, expires: int) -> str:
    # A short id the serving process resolves; the full grant only where none can.
    link = download_links.shorten(token, expires) or token
    return _link_url(base, link)


def _link_url(base: str, grant: str) -> str:
    return f"{base}/download?grant={quote(grant, safe='')}"


def _derivative_target(root: Path, selected: str):
    """Read the identity and current download permission once per original, without fetching its bytes."""
    root_key = signing_root()
    if root_key is None:
        raise ValueError(NO_SIGNING_REASON)
    base = _https_base()
    if base is None:
        raise ValueError(NO_HTTPS_REASON)
    who = delegated_principal()
    if not who.resolved:
        raise RecoveryUnavailable
    try:
        path, metadata = _resolve(root, selected)
        # A link that fails the original's download check would be unusable from the start.
        with request_scope(who):
            if not egress.release_allows_download(root, path, principal=who):
                raise ValueError(NO_DOWNLOAD_REASON)
    except (reserved_paths.ReservedPathLeafError, vault.VaultPathError, vault.FrontmatterError, OSError, UnicodeError) as error:
        raise RecoveryUnavailable from error
    return root_key, base, who, _recorded_descriptor(path, metadata)


@dataclass(frozen=True)
class BoxLink:
    url: str
    grant: str
    expires: int
    short_id: str | None

    def publish(self) -> None:
        if self.short_id is not None:
            download_links.publish(self.short_id, self.grant, self.expires)


def box_links(
    root: Path, selected: str, original_sha256: str, derivatives: Sequence[dict],
) -> list[BoxLink]:
    """Prepare HTTPS links to exact PNG cuts of one readable original, one per `DERIVATIVE_KEYS` set, in order (design D1).

    A link needs what the whole original's HTTPS link needs: the private signing authority and an HTTPS base URL.
    The grants name the identity that the original's companion records, so this reads no byte of the original:
    the caller has just shown that original, and the fetch verifies the held bytes against that identity before
    it decodes. Each link comes with its seconds left, as a download delivery states them.
    ValueError when this deployment mints no link or the record no longer names `original_sha256`.
    """
    from . import cloud_cell

    # Cloud cells issue no bearer links; derivative links there are a stated non-goal of this design, not an omission.
    if cloud_cell.cloud_mode_enabled():
        raise RecoveryUnavailable
    root_key, base, who, descriptor = _derivative_target(root, selected)
    with request_scope(who):
        possible = egress.preview_may_materialize(root, descriptor["path"], who)
    if not possible or descriptor["sha256"] != original_sha256:
        raise RecoveryUnavailable
    links = []
    for derivative in derivatives:
        token, expires = upload_tokens.mint_artifact(
            root_key, who, descriptor, deployment=deployment(root), delivery=upload_tokens.ARTIFACT_HTTPS,
            derivative=derivative,
        )
        short_id = download_links.short_id()
        links.append(BoxLink(_link_url(base, short_id or token), token, expires, short_id))
    return links


def excerpt_file_name(file_name: str, start_sec: float, end_sec: float) -> str:
    """The excerpt's file name: the original's stem and the range in seconds, as FLAC."""
    return f"{Path(file_name).stem} {start_sec:.3f}-{end_sec:.3f}s.flac"


def prepare_excerpt(root: Path, selected: str, time_range: tuple[float, float]) -> dict:
    """An HTTPS download link for a time range of a readable original, as FLAC (serve-media-moments D6).

    The claim names the identity that the original's companion records, so this reads no byte of the original: the
    caller has just read it under its own checks, and the fetch verifies the held bytes against that identity before
    it decodes. Raises ValueError with the reason `download_files` gives when this deployment cannot mint a link.
    """
    root_key, base, who, descriptor = _derivative_target(root, selected)
    start, end = time_range
    token, expires = upload_tokens.mint_artifact(
        root_key, who, descriptor, deployment=deployment(root), delivery=upload_tokens.ARTIFACT_HTTPS,
        time_range=(start, end),
    )
    return {
        "url": _link(base, token, expires),
        "expires_at": expires,
        "file_name": excerpt_file_name(descriptor["file_name"], start, end),
        "mime_type": "audio/flac",
    }


def prepare(root: Path, selected: str, *, expected_sha256: str | None = None) -> dict:
    root_key = signing_root()
    if root_key is None:
        raise ValueError(NO_SIGNING_REASON)
    who = delegated_principal()
    base = _https_base()
    https = base is not None
    proofs: dict[str, reserved_paths.GenericFileCopy] = {}
    with stage(root, selected, who, expected_sha256=expected_sha256, byte_proofs=proofs) as (copied, descriptor):
        deliveries = {}
        if https:
            token, expires = upload_tokens.mint_artifact(
                root_key,
                who,
                descriptor,
                deployment=deployment(root),
                delivery=upload_tokens.ARTIFACT_HTTPS,
            )
            deliveries["https"] = {"url": _link(base, token, expires), "expires_at": expires}
        if who.surface == "mcp" and copied.size <= native_max_bytes():
            token, expires = upload_tokens.mint_artifact(
                root_key,
                who,
                descriptor,
                deployment=deployment(root),
                delivery=upload_tokens.ARTIFACT_NATIVE,
            )
            deliveries["native_resource"] = {
                "uri": RESOURCE_PREFIX + token,
                "expires_at": expires,
                "interface": "MCP resources/read blob; client support is required",
            }
        if not deliveries:
            raise ValueError(NO_HTTPS_REASON)
        require_current(root, copied, who, byte_proofs=proofs)
    set_remaining_lifetimes(deliveries)
    return {
        "handoff_status": "handoff_prepared",
        "committed": False,
        "artifact": descriptor,
        "deliveries": deliveries,
        # Few clients read MCP resources, while any client can hand a person an HTTPS link.
        "preferred_delivery": "https" if "https" in deliveries else "native_resource",
        "ttl_seconds": upload_tokens.DEFAULT_TTL,
    }
