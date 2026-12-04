"""The protected executor's part of a restore permission.

The executor authenticates the exact worker its journal admitted, asks Substrate to sign the permission
over a bounded request, checks the signature as the cell will, and consumes it once in the journal before
it returns the receipt (contain-cloud-controller-compromise D4, "Restore execution"). Substrate signs
only when its own read of the journal agrees, so a compromised cell controller cannot obtain a permission
for a worker or a storage binding the journal does not hold.

This module holds the exchange. The executor service supplies the journal, the pinned Substrate and
Kubernetes clients, the worker's names and the mounted-storage evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, NamedTuple, Protocol
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field

from . import cloud_cell, cloud_origin
from .cloud_mount import MountFingerprint
from .cloud_restore_permission import CanonicalId, RestorePermission, verify_permission
from .cloud_worker_identity import (
    BoundWorker,
    WorkerNotAuthenticated,
    WorkerReviewUnavailable,
    authenticate_worker,
)

SUBSTRATE_PERMISSION_PATH = "/api/exomem/cloud/restore-permissions"
EXECUTOR_SIGNATURE_HEADER = "x-exomem-executor-signature"
_SUBSTRATE_TIMEOUT = 1.5
_RETRY_DELAY = 0.1
_REPLY_BYTES = cloud_origin.MAX_TOKEN_CHARS + 128
_REVIEW_SECONDS = 1.0
# The steps up to Substrate's signature share this budget, so the permission is signed only while the journal's
# own consume bound can still follow it within the worker's retry window.
PRE_SIGNING_SECONDS = 3.5


class PermissionRefused(Exception):
    """The journal, Substrate or the worker's credential does not hold this exact worker. Do not retry."""


class PermissionUnavailable(Exception):
    """A dependency could not answer in time. The same worker process may ask again."""


class PermissionRequest(BaseModel):
    """What the worker names. Its credential, not this body, proves who it is."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    cell_id: Annotated[str, Field(pattern=rf"^{cloud_cell.CELL_ID_PATTERN}$")]
    operation_id: CanonicalId
    pod_uid: CanonicalId
    process_nonce: CanonicalId


class MountEvidence(NamedTuple):
    """The mounted storage the node observer reports for the admitted writer.

    `physical_device_id` is qualified by its provider; Substrate signs it as it is."""

    physical_device_id: str
    fingerprint: MountFingerprint


class WorkerNames(NamedTuple):
    """The names of the worker the executor started; the journal holds its UIDs."""

    namespace: str
    service_account: str
    pod_name: str


class Fence(Protocol):
    @property
    def writer_id(self) -> UUID: ...
    @property
    def attempt_id(self) -> UUID: ...
    @property
    def cell_id(self) -> str: ...
    @property
    def fence_generation(self) -> int: ...
    @property
    def storage_binding_id(self) -> UUID: ...
    @property
    def worker_pod_uid(self) -> UUID | None: ...
    @property
    def worker_account_uid(self) -> UUID | None: ...


class Journal(Protocol):
    """The protected writer-fence journal. `cloud_writer_fence.WriterFenceJournal` implements it."""

    async def active(self, cell_id: str) -> Fence | None: ...

    async def consume_grant(
        self, fence: Fence, *, pod_uid: UUID, account_uid: UUID, process_nonce: UUID, grant_id: UUID, receipt: str,
    ) -> str | None: ...

    async def read_consumed_grant(
        self, fence: Fence, *, pod_uid: UUID, account_uid: UUID, process_nonce: UUID,
    ) -> str | None: ...


@dataclass(frozen=True, slots=True)
class SubstrateSigner:
    """Ask Substrate for a signature. The client carries the pinned TLS; the secret is the executor's alone."""

    client: httpx.AsyncClient
    url: str
    secret: str

    async def sign(self, request: dict[str, object], *, deadline: float | None = None) -> str:
        """The signed permission. `deadline` is a loop time; a second attempt starts only while it still fits."""
        # Signing has no side effect, so a lost reply is safe to ask again with the same body.
        body = json.dumps(request, separators=(",", ":"), sort_keys=True).encode()
        signature = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        loop = asyncio.get_running_loop()
        for attempt in (1, 2):
            remaining = _SUBSTRATE_TIMEOUT if deadline is None else min(_SUBSTRATE_TIMEOUT, deadline - loop.time())
            if remaining <= 0:
                break
            try:
                return await self._post(body, signature, remaining)
            except (TimeoutError, httpx.TransportError):
                if attempt == 1:
                    await asyncio.sleep(_RETRY_DELAY)
        raise PermissionUnavailable("Substrate did not answer")

    async def _post(self, body: bytes, signature: str, timeout: float) -> str:
        reply = bytearray()
        async with asyncio.timeout(timeout), self.client.stream(
            "POST", self.url, content=body, follow_redirects=False,
            headers={EXECUTOR_SIGNATURE_HEADER: f"v1={signature}", "content-type": "application/json"},
        ) as response:
            if response.status_code == 409:
                raise PermissionRefused("Substrate's journal does not hold this worker for a current restore")
            if not response.is_success:
                raise PermissionUnavailable("Substrate refused the request")
            async for part in response.aiter_bytes(chunk_size=_REPLY_BYTES):
                if len(reply) + len(part) > _REPLY_BYTES:
                    raise PermissionUnavailable("Substrate's reply exceeded its bound")
                reply.extend(part)
        try:
            document = json.loads(reply)
        except ValueError:
            raise PermissionUnavailable("Substrate returned an invalid reply") from None
        if not isinstance(document, dict) or set(document) != {"grant"} or not isinstance(document["grant"], str):
            raise PermissionUnavailable("Substrate returned an invalid reply")
        return document["grant"]


@dataclass(frozen=True, slots=True)
class RestorePermissionIssuer:
    journal: Journal
    signer: SubstrateSigner
    kubernetes_api: httpx.AsyncClient
    audience: str
    grant_public_key: str
    worker_names: Callable[[Fence], WorkerNames]
    mount_evidence: Callable[[Fence], Awaitable[MountEvidence]]
    grant_next_public_key: str = ""

    async def issue(self, request: PermissionRequest, token: str) -> str:
        """The consumed receipt for this worker process. A repeat by the same process returns the same receipt.

        A step that runs out of time before the journal consumes the permission leaves the journal unchanged,
        so the same process can ask again.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + PRE_SIGNING_SECONDS
        try:
            async with asyncio.timeout_at(deadline):
                fence = await self.journal.active(request.cell_id)
                pod_uid, account_uid = (fence.worker_pod_uid, fence.worker_account_uid) if fence else (None, None)
                if (fence is None or pod_uid is None or account_uid is None
                        or str(fence.attempt_id) != request.operation_id or str(pod_uid) != request.pod_uid):
                    raise PermissionRefused("the journal holds no such restore worker")
                process_nonce = UUID(request.process_nonce)
                names = self.worker_names(fence)
                worker = BoundWorker(
                    names.namespace, names.service_account, str(account_uid), names.pod_name, str(pod_uid),
                )
                try:
                    await authenticate_worker(
                        self.kubernetes_api, token, worker, audience=self.audience,
                        deadline=min(deadline, loop.time() + _REVIEW_SECONDS),
                    )
                except WorkerNotAuthenticated:
                    raise PermissionRefused("the credential does not authenticate the admitted worker") from None
                except WorkerReviewUnavailable:
                    raise PermissionUnavailable("Kubernetes could not review the credential") from None

                identity = {"pod_uid": pod_uid, "account_uid": account_uid, "process_nonce": process_nonce}
                if receipt := await self.journal.read_consumed_grant(fence, **identity):
                    return receipt
                evidence = await self.mount_evidence(fence)
                signed = await self.signer.sign({
                    "cell_id": request.cell_id, "operation_id": request.operation_id,
                    "writer_id": str(fence.writer_id), "fence_generation": fence.fence_generation,
                    "pod_uid": str(pod_uid), "account_uid": str(account_uid),
                    "process_nonce": request.process_nonce, "storage_binding_id": str(fence.storage_binding_id),
                    "physical_device_id": evidence.physical_device_id,
                    "fingerprint": evidence.fingerprint.model_dump(mode="json"),
                }, deadline=deadline)
        except TimeoutError:
            raise PermissionUnavailable("the permission could not be signed in time") from None
        permission = self._verified(signed, request, fence)
        if loop.time() > deadline:
            # Verification used the last of the signing budget. Nothing is consumed, so the same process asks again.
            raise PermissionUnavailable("too little time remains to record the permission")
        # Consume runs on its own bound (`WriterFenceJournal`'s 2 s), outside the signing budget. If that bound
        # drops the connection while the commit is in flight, the timeout reaches the caller as unavailable, and
        # the same process reads the committed receipt on its retry.
        receipt = await self.journal.consume_grant(
            fence, **identity, grant_id=UUID(permission.jti), receipt=signed,
        )
        if receipt is None:
            # An overlapping request from the same process can commit its own permission first.
            receipt = await self.journal.read_consumed_grant(fence, **identity)
        if receipt is None:
            raise PermissionRefused("the journal refused the permission: expired, cancelled or already consumed")
        return receipt

    def _verified(self, signed: str, request: PermissionRequest, fence: Fence) -> RestorePermission:
        try:
            permission = verify_permission(
                signed, cell_id=request.cell_id, operation_id=request.operation_id, pod_uid=request.pod_uid,
                process_nonce=request.process_nonce, public_key=self.grant_public_key,
                next_public_key=self.grant_next_public_key,
            )
        except ValueError:
            raise PermissionUnavailable("Substrate returned a permission that the cell would refuse") from None
        # The worker checks neither value, and the journal binds neither to the receipt: check them here.
        if (permission.fence_generation != fence.fence_generation
                or permission.destination.storage_binding_id != str(fence.storage_binding_id)):
            raise PermissionUnavailable("Substrate signed a permission for another writer generation or storage")
        return permission
