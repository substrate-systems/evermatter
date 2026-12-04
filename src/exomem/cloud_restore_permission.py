"""Verify the executor's consumed permission before opening a restore writer."""

from __future__ import annotations

import asyncio
import json
import os
import ssl
import time
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from . import cloud_cell, cloud_grant, cloud_origin
from .cloud_mount import MountFingerprint
from .cloud_worker_identity import TOKEN_MAX_BYTES
from .originals import is_sha256

RESTORE_EXECUTOR_URL_ENV = "EXOMEM_CLOUD_RESTORE_EXECUTOR_URL"
RESTORE_POD_UID_ENV = "EXOMEM_CLOUD_RESTORE_POD_UID"
RESTORE_PERMISSION_PATH = "/internal/v1/restore/permission"
RESTORE_JOB_SECONDS = 900
_CREDENTIAL_PATH = Path("/run/exomem/restore-authority")
# One attempt is bounded by `_EXCHANGE_TIMEOUT`; the whole exchange by the budget and the attempt count.
_EXCHANGE_TIMEOUT = 4
_RETRY_BUDGET = 60.0
_RETRY_DELAY = 0.5
_RETRY_AFTER_CAP = 5.0
_MAX_ATTEMPTS = 10
# The executor says "try again" with these two statuses (RFC 9110); its refusals (403) and malformed requests (400) are final.
_RETRY_STATUSES = frozenset({429, 503})
_RECEIPT_BYTES = cloud_origin.MAX_TOKEN_CHARS + 128


def _canonical_id(value: object) -> str:
    if identifier := cloud_cell.canonical_app_id(value):
        return identifier
    raise ValueError("the permission contains an invalid identifier")


def _snapshot_id(value: object) -> str:
    if isinstance(value, str) and is_sha256(value):
        return value
    raise ValueError("the permission contains an invalid snapshot ID")


CanonicalId = Annotated[str, BeforeValidator(_canonical_id)]
_SnapshotId = Annotated[str, BeforeValidator(_snapshot_id)]
_StorageIdentity = Annotated[str, Field(min_length=1, max_length=512)]


class _PermissionShape(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class BoundMount(_PermissionShape):
    storage_binding_id: CanonicalId
    namespace_uid: CanonicalId
    claim_uid: CanonicalId
    volume_uid: CanonicalId
    csi_handle: _StorageIdentity
    physical_device_id: _StorageIdentity
    fingerprint: MountFingerprint


class ResticSource(_PermissionShape):
    kind: Literal["restic"]
    snapshot_id: _SnapshotId
    repository: _StorageIdentity
    repository_generation: Annotated[int, Field(gt=0)] | None


class CloneSource(_PermissionShape):
    kind: Literal["clone"]
    snapshot_uid: CanonicalId
    physical_snapshot_id: _StorageIdentity
    physical_source_volume_id: _StorageIdentity
    mount: BoundMount


class RestorePermission(_PermissionShape):
    aud: str
    iat: int
    exp: int
    jti: CanonicalId
    tenant_id: CanonicalId
    cell_id: str
    operation: Literal["restore"]
    operation_id: CanonicalId
    pod_uid: CanonicalId
    fence_generation: Annotated[int, Field(gt=0)]
    process_nonce: CanonicalId
    source: Annotated[ResticSource | CloneSource, Field(discriminator="kind")]
    destination: BoundMount


_RESTORE_FIELDS = frozenset(RestorePermission.model_fields)


def verify_permission(
    signed: object, *, cell_id: str, operation_id: str, pod_uid: str, process_nonce: str, public_key: str,
    next_public_key: str = "",
) -> RestorePermission:
    """Verify the signature, time window and exact worker before using its payload.

    A staged next key verifies too, as it does for every other grant, so Substrate can rotate its signing key.
    """
    keys = [cloud_origin.load_public_key(public_key, cloud_grant.GRANT_PUBLIC_KEY_ENV, cloud_grant.GRANT_KEY_INVALID)]
    if next_public_key.strip():
        keys.append(cloud_origin.load_public_key(
            next_public_key, cloud_grant.GRANT_NEXT_PUBLIC_KEY_ENV, cloud_grant.GRANT_KEY_INVALID,
        ))
    claims = cloud_origin.signed_claims(
        signed, keys=keys, cell_id=cell_id, audience=cloud_grant.GRANT_AUDIENCE,
        fields=_RESTORE_FIELDS, lifetime=RESTORE_JOB_SECONDS,
    )
    if claims is None or claims["exp"] <= time.time():
        raise ValueError("the restore permission is unavailable or expired")
    permission = RestorePermission.model_validate(claims)
    if (permission.operation_id, permission.pod_uid, permission.process_nonce) != (operation_id, pod_uid, process_nonce):
        raise ValueError("the restore permission names another worker")
    return permission


async def _exchange(
    client: httpx.AsyncClient, url: httpx.URL, *, token: str, cell_id: str, operation_id: str, pod_uid: str,
    process_nonce: str,
) -> object:
    reply = bytearray()
    async with asyncio.timeout(_EXCHANGE_TIMEOUT), client.stream(
        "POST", url, headers={"Authorization": f"Bearer {token}"},
        json={"cell_id": cell_id, "operation_id": operation_id, "pod_uid": pod_uid, "process_nonce": process_nonce},
        follow_redirects=False,
    ) as response:
        response.raise_for_status()
        async for part in response.aiter_bytes(chunk_size=_RECEIPT_BYTES):
            if len(reply) + len(part) > _RECEIPT_BYTES:
                raise ValueError("the restore permission reply exceeded its bound")
            reply.extend(part)
    document = json.loads(reply)
    if not isinstance(document, dict) or set(document) != {"grant"}:
        raise ValueError("the restore authority returned an invalid receipt")
    return document["grant"]


def _retry_after(response: httpx.Response) -> float:
    """The executor's delay in seconds, capped; a missing or unreadable header is the ordinary retry delay."""
    try:
        return min(max(float(int(response.headers.get("retry-after", ""))), 0.0), _RETRY_AFTER_CAP)
    except ValueError:
        return _RETRY_DELAY


async def _exchange_with_retries(client: httpx.AsyncClient, url: httpx.URL, **request: str) -> object:
    """Ask again only as the same process, so the journal can return its committed receipt."""
    loop = asyncio.get_running_loop()
    give_up = loop.time() + _RETRY_BUDGET
    attempt = 0
    while True:
        attempt += 1
        try:
            return await _exchange(client, url, **request)
        except httpx.HTTPStatusError as error:
            if error.response.status_code not in _RETRY_STATUSES:
                raise
            delay = _retry_after(error.response)
            if attempt >= _MAX_ATTEMPTS or loop.time() + delay >= give_up:
                raise
        except (TimeoutError, httpx.TransportError):
            delay = _RETRY_DELAY
            if attempt >= _MAX_ATTEMPTS or loop.time() + delay >= give_up:
                raise
        await asyncio.sleep(delay)


async def request_permission(cell_id: str, operation_id: str) -> RestorePermission:
    """Request the consumed receipt over the executor's pinned private TLS."""
    url = httpx.URL(os.environ.get(RESTORE_EXECUTOR_URL_ENV, ""))
    if (url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment
            or url.raw_path != RESTORE_PERMISSION_PATH.encode("ascii")):
        raise ValueError("the restore authority address is invalid")
    pod_uid = _canonical_id(os.environ.get(RESTORE_POD_UID_ENV))
    process_nonce = str(uuid4())
    with (_CREDENTIAL_PATH / "token").open("rb") as stream:
        token = stream.read(TOKEN_MAX_BYTES + 1)
    if len(token) > TOKEN_MAX_BYTES or not token.isascii() or not cloud_grant.valid_token_shape(token.decode("ascii")):
        raise ValueError("the restore worker credential is unavailable")
    tls = ssl.create_default_context(cafile=str(_CREDENTIAL_PATH / "ca.pem"))
    request = {"token": token.decode("ascii"), "cell_id": cell_id, "operation_id": operation_id,
               "pod_uid": pod_uid, "process_nonce": process_nonce}
    async with httpx.AsyncClient(verify=tls, timeout=_EXCHANGE_TIMEOUT, trust_env=False) as client:
        signed = await _exchange_with_retries(client, url, **request)
    return verify_permission(
        signed, cell_id=cell_id, operation_id=operation_id, pod_uid=pod_uid,
        process_nonce=process_nonce, public_key=os.environ.get(cloud_grant.GRANT_PUBLIC_KEY_ENV, ""),
        next_public_key=os.environ.get(cloud_grant.GRANT_NEXT_PUBLIC_KEY_ENV, ""),
    )
