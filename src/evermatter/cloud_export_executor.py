"""The protected executor's routes for one owner export (contain-cloud-controller-compromise D4, "Owner exports").

Three cell Jobs pack an export and this executor publishes it. Each Job's Pod sends its projected token to one of six
steps, and the executor never takes what a Pod or `cellctl` says about storage, only what it reads from Kubernetes:

- pause: `admit` reads the chains behind the cell's `/data` and the export's `/staging` mounts and opens the attempt;
  `capture` records that the copy finished.
- upload: `part` hands out one presigned part URL for the multipart upload.
- pack: `seal` reads the chain behind its `/data` mount, completes the upload from the provider's own part listing and
  names the version; `range` relays that version's ciphertext for the pack's full-length readback; `verified` publishes it.

Publication writes the version, its length, its digest and one download link pinned to that version in the attempt row.
The full-length digest readback is the integrity control for the bytes a part URL accepted: nothing here samples it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from uuid import UUID

import anyio
import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import cloud_cell, cloud_grant
from .cloud_executor_capacity import reserve_capacity, reserve_for_key
from .cloud_export_attempts import (
    Attempt,
    AttemptRefused,
    ExportStore,
    ExportStoreUnavailable,
    ExportTarget,
    same_staging,
)
from .cloud_export_protocol import (
    ADMIT,
    CAPTURE,
    CONTAINERS,
    DATA_MOUNT,
    EXPORT_PATH,
    MAX_PARTS,
    PACK_PHASE,
    PART,
    PAUSE_PHASE,
    PHASE_STEPS,
    PRESIGN_MAX_SECONDS,
    RANGE,
    SEAL,
    STAGING_MOUNT,
    VERIFIED,
    WORKER_SERVICE_ACCOUNT,
    pod_name_prefix,
    step_seconds,
)
from .cloud_export_readback import (
    CommittedExport,
    ReadbackRefused,
    ReadbackUnavailable,
    open_readback,
)
from .cloud_export_storage import (
    ExportStorage,
    StorageRefused,
    StorageUnavailable,
    UploadGone,
    object_key,
)
from .cloud_kubernetes import require_cell_namespace
from .cloud_restore_evidence import (
    MountedPod,
    PodExpectation,
    PodRefused,
    read_live_pod,
    read_mounted_pod,
)
from .cloud_restore_executor import PermissionRefused, PermissionUnavailable
from .cloud_storage_binding import volume_of
from .cloud_worker_identity import (
    TOKEN_MAX_BYTES,
    ReviewedPod,
    WorkerNotAuthenticated,
    WorkerReviewUnavailable,
    cell_of_namespace,
    review_token,
)

logger = logging.getLogger(__name__)

_REQUEST_BYTES = 1024
# An upload Pod asks for one URL per part and sends the part at once, so a URL stays valid for a short time only.
_PART_LINK_SECONDS = 15 * 60
# The cache serves a Pod's repeated part and range calls; 30 s bounds how long a deleted Pod keeps a cached identity.
_REVIEW_SECONDS = 30.0
_REVIEW_ENTRIES = 64
_SHA256 = re.compile(r"[a-f0-9]{64}")  # the wire format of a digest
# Kubernetes names a Job's Pod after the Job and five random characters from the name alphabet.
_POD_SUFFIX = r"[a-z0-9]{5}"
_PHASE_OF = {step: phase for phase, steps in PHASE_STEPS.items() for step in steps}
_FIELDS = {
    ADMIT: {"export_id"}, CAPTURE: {"export_id"}, PART: {"export_id", "part"},
    SEAL: {"export_id", "bytes", "sha256", "parts"}, RANGE: {"export_id", "offset", "length"},
    VERIFIED: {"export_id", "version"},
}
_NO_STORE = {"Cache-Control": "no-store"}


class Outcome(StrEnum):
    """What a step ends in. One value drives the status, the event and the metric."""

    OK = "ok"
    REFUSED = "refused"
    POD_REFUSED = "pod_refused"
    STORAGE_REFUSED = "storage_refused"
    ENDED = "ended"
    SEAL_PENDING = "seal_pending"
    UNAVAILABLE = "unavailable"
    BUSY = "busy"


# The cell client retries 429 and 503 and treats every other status as final, so each refusal says what must change.
_ANSWERS = {
    Outcome.REFUSED: (401, "EXPORT_EXECUTOR_REFUSED", None),
    Outcome.POD_REFUSED: (403, "EXPORT_EXECUTOR_POD_REFUSED", None),
    Outcome.STORAGE_REFUSED: (403, "EXPORT_EXECUTOR_STORAGE_REFUSED", None),
    Outcome.ENDED: (409, "EXPORT_ATTEMPT_ENDED", None),
    Outcome.BUSY: (429, "EXPORT_EXECUTOR_BUSY", "1"),
    Outcome.SEAL_PENDING: (503, "EXPORT_SEAL_PENDING", "2"),
    Outcome.UNAVAILABLE: (503, "EXPORT_EXECUTOR_UNAVAILABLE", "1"),
}


class _Stop(Exception):
    """A step that ends with a known outcome."""

    def __init__(self, outcome: Outcome) -> None:
        self.outcome = outcome


@dataclass(frozen=True, slots=True)
class _Ciphertext:
    data: bytes
    version: str
    offset: int
    total: int


@dataclass(frozen=True, slots=True)
class _Call:
    pod: ReviewedPod
    pod_uid: UUID
    cell_id: str
    export_id: UUID
    body: dict
    target: ExportTarget
    deadline: float


class _Lane:
    """The capacity of one kind of step, so that ranges cannot take the JSON steps' slots."""

    def __init__(self, capacity: int) -> None:
        if capacity < 2:
            raise ValueError("a lane needs capacity for more than one peer")
        self.capacity = anyio.CapacityLimiter(capacity)
        self.per_peer = capacity // 2
        self.by_peer: dict[str, int] = {}


class _Reviews:
    """TokenReview with a short cache, so that a part or range call costs no Kubernetes request."""

    def __init__(self, api: httpx.AsyncClient, audience: str, clock: Callable[[], float]) -> None:
        self._api, self._audience, self._clock = api, audience, clock
        self._entries: dict[bytes, tuple[float, ReviewedPod]] = {}

    async def review(self, token: str, deadline: float) -> ReviewedPod:
        key = hashlib.sha256(token.encode("utf-8", errors="replace")).digest()
        found = self._entries.get(key)
        if found is not None and found[0] > self._clock():
            return found[1]
        pod = await review_token(self._api, token, audience=self._audience, deadline=deadline)
        now = self._clock()
        if len(self._entries) >= _REVIEW_ENTRIES:
            self._entries = {k: v for k, v in self._entries.items() if v[0] > now}
        if len(self._entries) < _REVIEW_ENTRIES:
            self._entries[key] = (now + _REVIEW_SECONDS, pod)
        return pod


def _integer(value: object, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise WorkerNotAuthenticated
    return value


async def _json_body(request: Request, step: str) -> dict:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > _REQUEST_BYTES:
            raise WorkerNotAuthenticated
        content.extend(chunk)
    try:
        body = json.loads(content)
    except (ValueError, RecursionError):
        raise WorkerNotAuthenticated from None
    if not isinstance(body, dict) or set(body) != _FIELDS[step] or cloud_cell.canonical_app_id(body["export_id"]) is None:
        raise WorkerNotAuthenticated
    return body


class ProtectedExports:
    """The six steps. Build the routes with `routes()`."""

    def __init__(
        self,
        *,
        api: httpx.AsyncClient,
        audience: str,
        cell_namespaces: Callable[[str], tuple[str, ...]],
        grant_env: Mapping[str, str],
        store: ExportStore,
        storage: ExportStorage,
        relay: httpx.AsyncClient,
        link_seconds: int,
        observe: Callable[[str, Outcome, float, int], None],
        json_capacity: int = 16,
        range_capacity: int = 4,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api, self._cell_namespaces, self._grant_env = api, cell_namespaces, grant_env
        self._store, self._storage, self._relay = store, storage, relay
        self._link_seconds = min(link_seconds, PRESIGN_MAX_SECONDS)
        self._observe = observe
        self._reviews = _Reviews(api, audience, clock)
        self._json, self._ranges = _Lane(json_capacity), _Lane(range_capacity)
        self._steps: dict[str, Callable[[_Call], Awaitable[dict | _Ciphertext]]] = {
            ADMIT: self._admit, CAPTURE: self._capture, PART: self._part, SEAL: self._seal, RANGE: self._range,
            VERIFIED: self._verified,
        }

    def routes(self) -> list[Route]:
        return [Route(f"{EXPORT_PATH}/{step}", self._handler(step), methods=["POST"]) for step in self._steps]

    def _handler(self, step: str) -> Callable[[Request], Awaitable[Response]]:
        async def handle(request: Request) -> Response:
            started = time.monotonic()
            outcome, result = await self._decide(step, request)
            relayed = len(result.data) if isinstance(result, _Ciphertext) else 0
            self._observe(step, outcome, time.monotonic() - started, relayed)
            if isinstance(result, _Ciphertext):
                return Response(result.data, media_type="application/octet-stream", headers={
                    **_NO_STORE, "X-Export-Version": result.version, "X-Export-Offset": str(result.offset),
                    "X-Export-Total": str(result.total),
                })
            if result is not None:
                return JSONResponse(result, headers=_NO_STORE)
            status, code, retry = _ANSWERS[outcome]
            return JSONResponse({"code": code}, status_code=status,
                                headers={**_NO_STORE, **({"Retry-After": retry} if retry else {})})
        return handle

    async def _decide(self, step: str, request: Request) -> tuple[Outcome, dict | _Ciphertext | None]:
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not values[0].startswith("Bearer ") or len(values[0]) > TOKEN_MAX_BYTES + 7:
            return Outcome.REFUSED, None
        if request.client is None:
            return Outcome.UNAVAILABLE, None
        lane = self._ranges if step == RANGE else self._json
        try:
            deadline = asyncio.get_running_loop().time() + step_seconds(step)
            async with asyncio.timeout_at(deadline):
                # A forged token may hold only its own address's per-client slots — never a shared lane slot — so
                # the per-client slot covers the TokenReview and the shared slot only real work.
                with reserve_for_key(lane.by_peer, request.client.host, lane.per_peer):
                    pod = await self._reviews.review(values[0][7:], deadline)
                    # Run this route on a direct private listener with forwarded headers disabled.
                    with reserve_capacity(lane.capacity):
                        return Outcome.OK, await self._run(step, request, pod, deadline)
        except anyio.WouldBlock:
            return Outcome.BUSY, None
        except _Stop as stop:
            return stop.outcome, None
        except (WorkerNotAuthenticated, cloud_grant.OperationRefused):
            return Outcome.REFUSED, None
        except PodRefused:
            return Outcome.POD_REFUSED, None
        except (PermissionRefused, ReadbackRefused) as refused:
            # The client's answer stays one code; the log names the check. Both reasons are fixed phrases.
            logger.warning("protected export %s refused by storage: %s", step, refused)
            return Outcome.STORAGE_REFUSED, None
        except (TimeoutError, WorkerReviewUnavailable, PermissionUnavailable, ExportStoreUnavailable,
                StorageUnavailable, ReadbackUnavailable):
            return Outcome.UNAVAILABLE, None
        except Exception as error:  # noqa: BLE001 -- a defect must still answer, so that the Pod asks again.
            logger.error("protected export %s failed: %s", step, type(error).__name__)
            return Outcome.UNAVAILABLE, None

    async def _run(self, step: str, request: Request, pod: ReviewedPod, deadline: float) -> dict | _Ciphertext:
        body = await _json_body(request, step)
        export_id = UUID(body["export_id"])
        cell_id = cell_of_namespace(pod.namespace, self._cell_namespaces)
        pod_uid = cloud_cell.canonical_app_id(pod.pod_uid)
        if (pod_uid is None or pod.service_account != WORKER_SERVICE_ACCOUNT or not re.fullmatch(
                re.escape(pod_name_prefix(str(export_id), _PHASE_OF[step])) + _POD_SUFFIX, pod.pod_name)):
            raise WorkerNotAuthenticated
        target = await self._store.target(export_id)
        if (target is None or target.cell_id != cell_id or target.recipient is None or not target.enrolled
                or target.cell_state == "deleted"):
            raise WorkerNotAuthenticated
        try:
            return await self._steps[step](_Call(pod, UUID(pod_uid), cell_id, export_id, body, target, deadline))
        except AttemptRefused as refused:
            # Substrate's guard saw what this route's read could not: the window closed, the cell was deleted, or the
            # export or its source binding moved after the read. Nothing heals, so the attempt ends and its objects go.
            logger.warning("protected export %s refused by the control database: %s", step, refused.reason)
            await self._store.end(export_id)
            raise _Stop(Outcome.ENDED) from None

    # -- shared checks -------------------------------------------------------------------------------------------

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    @staticmethod
    def _wanted(target: ExportTarget) -> bool:
        # A requested export that cellctl has not failed or expired. After publication only the request decides.
        published = target.attempt is not None and target.attempt.published
        return target.requested_state == "requested" and (published or target.observed_state not in ("failed", "expired"))

    def _open_attempt(self, call: _Call) -> Attempt:
        """The attempt, once it exists and can still advance."""
        attempt = call.target.attempt
        if attempt is None:
            raise _Stop(Outcome.REFUSED)
        if attempt.ended or attempt.published or not self._wanted(call.target) or self._now() >= attempt.authority_until:
            raise _Stop(Outcome.ENDED)
        return attempt

    async def _end(self, call: _Call) -> None:
        await self._store.end(call.export_id)

    async def _refuse_storage(self, call: _Call, reason: str) -> PermissionRefused:
        # Mounting another volume than the one recorded cannot heal, so the attempt ends and its objects go.
        await self._end(call)
        return PermissionRefused(reason)

    async def _mount(self, call: _Call, phase: str, path: str) -> MountedPod:
        return await read_mounted_pod(self._api, PodExpectation(
            cell_id=call.cell_id, namespace=call.pod.namespace, namespaces=self._cell_namespaces(call.cell_id),
            pod_name=call.pod.pod_name, pod_uid=call.pod_uid, container=CONTAINERS[phase], mount_path=path,
            read_only=False,
        ))

    async def _live(self, call: _Call) -> None:
        # A Pod's volumes cannot change, so a later call of the same Pod UID needs only the Pod itself.
        await require_cell_namespace(self._api, self._cell_namespaces(call.cell_id), call.pod.namespace)
        await read_live_pod(self._api, call.pod.namespace, call.pod.pod_name, call.pod_uid)

    # -- pause ---------------------------------------------------------------------------------------------------

    async def _admit(self, call: _Call) -> dict:
        target = call.target
        grant = cloud_grant.authorize_encrypted_export(
            grant=target.operation_grant, cell_id=call.cell_id, operation_id=str(call.export_id), env=self._grant_env,
        )
        if grant.recipient != target.recipient:
            raise _Stop(Outcome.REFUSED)
        attempt = target.attempt
        if not self._wanted(target) or attempt is not None and attempt.ended:
            raise _Stop(Outcome.ENDED)
        if attempt is not None and attempt.pause_pod_uid != call.pod_uid:
            raise PodRefused("another pause Pod already opened this export's attempt")
        if target.binding is None:
            raise PermissionRefused("the cell has no protected storage binding")
        data = await self._mount(call, PAUSE_PHASE, DATA_MOUNT)
        if data.volume != volume_of(target.binding):
            raise PermissionRefused("the volume under the pause's data mount is not the one its binding names")
        staging = (await self._mount(call, PAUSE_PHASE, STAGING_MOUNT)).volume
        # Staging is a second claim of the cell's own namespace. The cell's volume as staging would let the pack
        # encrypt vault files that no pause copied.
        if staging.volume_uid == data.volume.volume_uid or staging.namespace_uid != data.volume.namespace_uid:
            raise PermissionRefused("the pause's staging mount is not a separate volume of the cell's namespace")
        if attempt is None:
            attempt = await self._store.open_attempt(
                target, pause_pod_uid=call.pod_uid, staging=staging,
                authority_until=datetime.fromtimestamp(grant.expires_at, UTC),
            )
            if attempt is None:
                # An overlapping call opened it first; it is ours only if the same Pod did.
                reread = await self._store.target(call.export_id)
                attempt = reread.attempt if reread is not None else None
                if attempt is None or attempt.pause_pod_uid != call.pod_uid:
                    raise PodRefused("another pause Pod already opened this export's attempt")
        if attempt.staging is None or not same_staging(attempt.staging, staging):
            raise await self._refuse_storage(call, "the pause's staging mount is not the one recorded for this export")
        return {"admitted": True}

    async def _capture(self, call: _Call) -> dict:
        attempt = self._open_attempt(call)
        if attempt.pause_pod_uid != call.pod_uid:
            raise PodRefused("another pause Pod opened this export's attempt")
        binding = call.target.binding
        if binding is None or binding.storage_binding_id != attempt.source_binding_id:
            await self._end(call)
            raise _Stop(Outcome.ENDED)
        await self._live(call)
        if await self._store.record_capture(call.export_id, call.pod_uid) is None:
            raise _Stop(Outcome.ENDED)
        return {"captured": True}

    # -- upload --------------------------------------------------------------------------------------------------

    async def _part(self, call: _Call) -> dict:
        attempt = self._open_attempt(call)
        part = _integer(call.body["part"], 1, MAX_PARTS)
        if attempt.captured_at is None:
            raise _Stop(Outcome.UNAVAILABLE)  # the pause has not finished its copy: ask again
        if attempt.upload_pod_uid == call.pod_uid:
            # One attempt's upload binding is immutable, so the remaining thousand parts reread it rather than
            # rewrite the same row. The first part, or one whose first answer was lost before this read, still binds.
            bound = attempt
        else:
            bound = await self._store.bind_upload(call.export_id, call.pod_uid)
            if bound is None:
                raise _Stop(Outcome.ENDED)
            if bound.upload_pod_uid != call.pod_uid:
                raise PodRefused("another upload Pod already sent this export's parts")
        upload_id = bound.upload_id
        if upload_id is None:
            created = await self._storage.create(call.cell_id, str(call.export_id))
            recorded = await self._store.record_upload(call.export_id, call.pod_uid, created)
            if recorded is None or recorded.upload_id is None:
                raise _Stop(Outcome.ENDED)
            upload_id = recorded.upload_id
        remaining = int((attempt.authority_until - self._now()).total_seconds())
        if remaining <= 0:
            raise _Stop(Outcome.ENDED)
        return {"url": self._storage.presign_part(
            call.cell_id, str(call.export_id), upload_id, part, expires_in=min(_PART_LINK_SECONDS, remaining),
        )}

    # -- pack ----------------------------------------------------------------------------------------------------

    async def _seal(self, call: _Call) -> dict:
        attempt = self._open_attempt(call)
        sealed = (_integer(call.body["bytes"], 1, 2**62), call.body["sha256"], _integer(call.body["parts"], 1, MAX_PARTS))
        if not isinstance(sealed[1], str) or not _SHA256.fullmatch(sealed[1]):
            raise WorkerNotAuthenticated
        if attempt.upload_id is None:
            raise _Stop(Outcome.SEAL_PENDING)  # the upload Pod has not started its parts
        if attempt.pack_pod_uid is not None and attempt.pack_pod_uid != call.pod_uid:
            raise PodRefused("another pack Pod already sealed this export")
        if attempt.pack_pod_uid is None:
            mounted = await self._mount(call, PACK_PHASE, DATA_MOUNT)
            if attempt.staging is None or not same_staging(mounted.volume, attempt.staging):
                raise await self._refuse_storage(call, "the pack's data mount is not the staging volume the pause recorded")
        else:
            await self._live(call)
        recorded = await self._store.record_seal(
            call.export_id, call.pod_uid, sealed_bytes=sealed[0], sealed_sha256=sealed[1], sealed_parts=sealed[2],
        )
        if recorded is None:
            raise _Stop(Outcome.ENDED)
        if recorded.pack_pod_uid != call.pod_uid:
            raise PodRefused("another pack Pod already sealed this export")
        if (recorded.sealed_bytes, recorded.sealed_sha256, recorded.sealed_parts) != sealed:
            # A second, different seal for one attempt is a defect or an attack; neither completes.
            await self._end(call)
            raise _Stop(Outcome.ENDED)
        if recorded.version_id is None:
            recorded = await self._complete(call, recorded)
        assert recorded.version_id is not None and recorded.sealed_bytes is not None
        return {"object_key": object_key(call.cell_id, str(call.export_id)), "version": recorded.version_id,
                "bytes": recorded.sealed_bytes, "sha256": recorded.sealed_sha256}

    async def _complete(self, call: _Call, attempt: Attempt) -> Attempt:
        """Complete the upload from the provider's part listing, never from what the uploader reported."""
        assert attempt.upload_id is not None and attempt.sealed_bytes is not None and attempt.sealed_parts is not None
        cell_id, export_id = call.cell_id, str(call.export_id)
        try:
            version = await self._complete_listed(call, attempt)
        except UploadGone:
            # A completion whose answer was lost, or an upload that the bucket cancelled: the key tells which.
            version = await self._settle_lost(call, attempt)
        length = await self._storage.head(cell_id, export_id, version)
        if length != attempt.sealed_bytes:
            await self._end(call)
            raise _Stop(Outcome.ENDED)
        recorded = await self._store.record_version(call.export_id, call.pod_uid, version)
        if recorded is None or recorded.version_id != version:
            raise _Stop(Outcome.ENDED)
        return recorded

    async def _complete_listed(self, call: _Call, attempt: Attempt) -> str:
        assert attempt.upload_id is not None and attempt.sealed_parts is not None
        listed = sorted(await self._storage.list_parts(call.cell_id, str(call.export_id), attempt.upload_id),
                        key=lambda part: part.number)
        if [part.number for part in listed] != list(range(1, attempt.sealed_parts + 1)) \
                or sum(part.size for part in listed) != attempt.sealed_bytes:
            raise _Stop(Outcome.SEAL_PENDING)  # the uploader is still sending, or sent other sizes: the pack asks again
        try:
            return await self._storage.complete(call.cell_id, str(call.export_id), attempt.upload_id, listed)
        except StorageRefused:
            await self._end(call)
            raise _Stop(Outcome.ENDED) from None

    async def _settle_lost(self, call: _Call, attempt: Attempt) -> str:
        assert attempt.sealed_bytes is not None
        try:
            version = await self._storage.reconcile_version(call.cell_id, str(call.export_id), attempt.sealed_bytes)
        except StorageRefused:
            version = None
        if version is None:
            await self._end(call)
            raise _Stop(Outcome.ENDED)
        return version

    async def _range(self, call: _Call) -> _Ciphertext:
        attempt = self._open_attempt(call)
        if attempt.pack_pod_uid != call.pod_uid:
            raise PodRefused("another pack Pod sealed this export")
        if attempt.version_id is None or attempt.sealed_bytes is None:
            raise _Stop(Outcome.REFUSED)
        offset, length = call.body["offset"], call.body["length"]
        archive = CommittedExport(object_key(call.cell_id, str(call.export_id)), attempt.version_id, attempt.sealed_bytes)
        reader = open_readback(
            storage=self._relay, archive=archive, staging_bucket_url=self._storage.bucket_url, deadline=call.deadline,
            sign_read=self._storage.sign_read, active=lambda: True,
        )
        return _Ciphertext(await reader.read(offset, length), attempt.version_id, offset, attempt.sealed_bytes)

    async def _verified(self, call: _Call) -> dict:
        attempt = call.target.attempt
        if attempt is None:
            raise _Stop(Outcome.REFUSED)
        if attempt.pack_pod_uid != call.pod_uid:
            raise PodRefused("another pack Pod sealed this export")
        version = call.body["version"]
        if not isinstance(version, str) or attempt.version_id is None or version != attempt.version_id:
            raise _Stop(Outcome.REFUSED)
        if attempt.published:
            return {"published": True}  # a repeat of a call whose answer was lost
        attempt = self._open_attempt(call)
        binding = call.target.binding
        if binding is None or binding.storage_binding_id != attempt.source_binding_id:
            await self._end(call)
            raise _Stop(Outcome.ENDED)
        await require_cell_namespace(self._api, self._cell_namespaces(call.cell_id), call.pod.namespace)
        expires_at = self._now() + timedelta(seconds=self._link_seconds)
        link = self._storage.presign_get(call.cell_id, str(call.export_id), version, expires_in=self._link_seconds)
        published = await self._store.publish(
            call.export_id, call.pod_uid, version, link_url=link, link_expires_at=expires_at,
        )
        if published is None:
            reread = await self._store.target(call.export_id)
            current = reread.attempt if reread is not None else None
            if current is None or not current.published or current.version_id != version:
                raise _Stop(Outcome.ENDED)
        return {"published": True}
