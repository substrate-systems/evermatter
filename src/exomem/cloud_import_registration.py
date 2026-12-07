"""Register a serving Pod's import reply key (contain-cloud-controller-compromise D4, "Protected import recipients").

The Pod sends its projected service account token, a reply key and a proof that it holds the key. The protected
executor checks the proof, has Kubernetes authenticate the token, reads the Pod and its storage from the Kubernetes
API and records the key against the cell's protected storage binding. The first Pod on a binding installs a
generation; the same Pod renews it with the same key; a replacement Pod withdraws the old generation in the same
write. The store writes only what the executor read from Kubernetes, never what the Pod or `cellctl` supplies.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import ipaddress
import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

import anyio
import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import cloud_cell
from .cloud_restore_evidence import PodExpectation, PodRefused, read_live_pod, read_mounted_pod
from .cloud_restore_executor import PermissionRefused, PermissionUnavailable
from .cloud_storage_binding import StoredBinding, volume_of
from .cloud_worker_identity import (
    TOKEN_MAX_BYTES,
    ReviewedPod,
    WorkerNotAuthenticated,
    WorkerReviewUnavailable,
    review_token,
)

REGISTRATION_PATH = "/internal/v1/import-recipient/register"
# The closed facts of the platform's own serving template: cellctl renders them and admission pins the account.
SERVING_SERVICE_ACCOUNT = "exomem-import-serving"
SERVING_POD_NAME = "cell-0"
SERVING_CONTAINER = "exomem"
SERVING_MOUNT_PATH = "/data"
SERVING_MOUNT_READ_ONLY = False
_AUDIENCE = "exomem-import-recipient-registration"
_PROOF_SECONDS = 10
_REGISTRATION_TIMEOUT = 3
_REGISTRATION_REQUEST_BYTES = 2048
# The protected registration protocol fixes the JWT fields.
_PROOF_FIELDS = frozenset({"aud", "iat", "exp", "pod_uid", "token_sha256"})
# A cell's namespace ends in its cell ID, which `cloud_cell` defines by shape.
_NAMESPACE_CELL = re.compile(rf"({cloud_cell.CELL_ID_PATTERN})\Z")

logger = logging.getLogger(__name__)


class RegistrationOutcome(StrEnum):
    """What a registration request ends in. One value drives the status, the event and the metric."""

    INSTALLED = "installed"
    RENEWED = "renewed"
    REFUSED = "refused"
    POD_REFUSED = "pod_refused"
    STORAGE_REFUSED = "storage_refused"
    CONFLICT = "conflict"
    PENDING = "pending"
    UNAVAILABLE = "unavailable"
    BUSY = "busy"


# The serving client retries every status but 200, so a refusal only needs to say what must change.
_ANSWERS = {
    RegistrationOutcome.REFUSED: (401, "IMPORT_REGISTRATION_REFUSED"),
    RegistrationOutcome.POD_REFUSED: (403, "IMPORT_REGISTRATION_POD_REFUSED"),
    RegistrationOutcome.STORAGE_REFUSED: (403, "IMPORT_REGISTRATION_STORAGE_REFUSED"),
    RegistrationOutcome.CONFLICT: (409, "IMPORT_REGISTRATION_KEY_CONFLICT"),
    RegistrationOutcome.BUSY: (429, "IMPORT_REGISTRATION_BUSY"),
    RegistrationOutcome.PENDING: (503, "IMPORT_REGISTRATION_NOT_READY"),
    RegistrationOutcome.UNAVAILABLE: (503, "IMPORT_REGISTRATION_NOT_READY"),
}
_NO_STORE = {"Cache-Control": "no-store"}


@dataclass(frozen=True, slots=True)
class VerifiedServingReplyKey:
    """A reply key whose holder Kubernetes authenticated, and the expiry of the token that did."""

    public_key: bytes
    expires_at: int
    pod: ReviewedPod


@dataclass(frozen=True, slots=True)
class ImportRegistrationTarget:
    """One read of a cell's protected binding and of the serving registration that the cell row holds."""

    cell_id: str
    binding: StoredBinding
    pod_uid: UUID | None
    registration_id: UUID | None
    reply_key: bytes | None


class ServingStore(Protocol):
    """The executor's writes to the cell row (`cloud_serving_registration.ServingRegistrations`)."""

    async def target(self, cell_id: str) -> ImportRegistrationTarget | None:
        """The cell's current binding and registration, or None while the cell has no live binding."""
        ...

    async def install(
        self, target: ImportRegistrationTarget, *, pod_uid: UUID, pod_ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
        key: bytes, expires_at: int,
    ) -> dict | None:
        """Withdraw the registration that `target` shows and install a new generation, or None when the row moved."""
        ...

    async def renew(self, target: ImportRegistrationTarget, *, key: bytes, expires_at: int) -> dict | None:
        """Extend the registration that `target` shows under its generation, or None when the row moved."""
        ...


class RegistrationUnavailable(Exception):
    """A trusted registration dependency is temporarily unavailable."""


@contextmanager
def _reserve_for_key(in_flight: dict[str, int], key: str, limit: int) -> Iterator[None]:
    held = in_flight.get(key, 0)
    if held >= limit:
        raise anyio.WouldBlock
    in_flight[key] = held + 1
    try:
        yield
    finally:
        if in_flight[key] == 1:
            del in_flight[key]
        else:
            in_flight[key] -= 1


@contextmanager
def _reserve_capacity(capacity: anyio.CapacityLimiter) -> Iterator[None]:
    capacity.acquire_nowait()
    try:
        yield
    finally:
        capacity.release()


def registration_request(key: Ed25519PrivateKey, *, pod_uid: str, token: bytes) -> dict[str, str]:
    public = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    now = int(time.time())
    proof = jwt.encode({
        "aud": _AUDIENCE, "iat": now, "exp": now + _PROOF_SECONDS,
        "pod_uid": pod_uid, "token_sha256": hashlib.sha256(token).hexdigest(),
    }, key, algorithm="EdDSA", headers={"typ": "JWT"})
    return {"reply_key": base64.urlsafe_b64encode(public).decode("ascii"), "proof": proof}


async def verify_registration_request(
    *, api: httpx.AsyncClient, token: str, body: object, audience: str, deadline: float,
) -> VerifiedServingReplyKey:
    """Check the proof offline, then have Kubernetes authenticate the Pod that holds the key and the token."""
    # The private registration request includes only the key and its proof of possession.
    if not isinstance(body, dict) or set(body) != {"reply_key", "proof"}:
        raise WorkerNotAuthenticated
    encoded, proof = body["reply_key"], body["proof"]
    # Ed25519 SubjectPublicKeyInfo is 44 DER bytes, or 60 base64 characters.
    if not isinstance(encoded, str) or len(encoded) != 60 or not isinstance(proof, str) or len(proof) > 1024:
        raise WorkerNotAuthenticated
    try:
        public = base64.b64decode(encoded, altchars=b"-_", validate=True)
        if len(public) != 44 or base64.urlsafe_b64encode(public).decode("ascii") != encoded:
            raise WorkerNotAuthenticated
        key = serialization.load_der_public_key(public)
        if not isinstance(key, Ed25519PublicKey) or jwt.get_unverified_header(proof).get("typ") != "JWT":
            raise WorkerNotAuthenticated
        claims = jwt.decode(
            proof, key, algorithms=["EdDSA"], audience=_AUDIENCE, options={"require": sorted(_PROOF_FIELDS)},
        )
        if set(claims) != _PROOF_FIELDS or claims["aud"] != _AUDIENCE or not isinstance(claims["pod_uid"], str):
            raise WorkerNotAuthenticated
        if not (type(claims["iat"]) is int and type(claims["exp"]) is int
                and 0 < claims["exp"] - claims["iat"] <= _PROOF_SECONDS):
            raise WorkerNotAuthenticated
        if not isinstance(token, str) or not token.isascii() or not 1 <= len(token) <= TOKEN_MAX_BYTES:
            raise WorkerNotAuthenticated
        if claims["token_sha256"] != hashlib.sha256(token.encode("ascii")).hexdigest():
            raise WorkerNotAuthenticated
    except (binascii.Error, ValueError, TypeError, OverflowError, jwt.PyJWTError, RecursionError):
        raise WorkerNotAuthenticated from None
    pod = await review_token(api, token, audience=audience, deadline=deadline)
    # The key's holder named its own Pod; the Pod that Kubernetes authenticated must be that one.
    if claims["pod_uid"] != pod.pod_uid:
        raise WorkerNotAuthenticated
    try:
        expires_at = jwt.decode(token, options={"verify_signature": False})["exp"]
    except (KeyError, jwt.PyJWTError, ValueError, OverflowError, RecursionError):
        raise WorkerNotAuthenticated from None
    if type(expires_at) is not int or expires_at <= time.time() or asyncio.get_running_loop().time() >= deadline:
        raise WorkerNotAuthenticated
    return VerifiedServingReplyKey(public, expires_at, pod)


async def _registration_body(request: Request) -> object:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > _REGISTRATION_REQUEST_BYTES:
            raise WorkerNotAuthenticated
        content.extend(chunk)
    try:
        return json.loads(content)
    except (ValueError, RecursionError):
        raise WorkerNotAuthenticated from None


def _serving_cell(pod: ReviewedPod, cell_namespace: Callable[[str], str]) -> tuple[str, UUID]:
    """The cell and Pod UID of the serving Pod that Kubernetes authenticated, or a refusal."""
    found = _NAMESPACE_CELL.search(pod.namespace)
    pod_uid = cloud_cell.canonical_app_id(pod.pod_uid)
    if (found is None or pod_uid is None or cell_namespace(found[1]) != pod.namespace
            or pod.service_account != SERVING_SERVICE_ACCOUNT or pod.pod_name != SERVING_POD_NAME):
        raise WorkerNotAuthenticated
    return found[1], UUID(pod_uid)


def protected_import_registration_route(
    *,
    api: httpx.AsyncClient,
    audience: str,
    cell_namespace: Callable[[str], str],
    store: ServingStore,
    concurrency: int,
    observe: Callable[[RegistrationOutcome, float], None],
) -> Route:
    """Expose the private executor's one serving registration operation."""
    if type(concurrency) is not int or concurrency < 2:
        raise ValueError("registration needs capacity for more than one peer")
    capacity = anyio.CapacityLimiter(concurrency)
    per_peer_limit = concurrency // 2
    in_flight_by_peer: dict[str, int] = {}

    async def register_key(
        verified: VerifiedServingReplyKey, cell_id: str, pod_uid: UUID,
    ) -> tuple[RegistrationOutcome, dict | None]:
        pod, key, expires_at = verified.pod, verified.public_key, verified.expires_at
        target = await store.target(cell_id)
        if target is None:
            return RegistrationOutcome.PENDING, None
        outcome = RegistrationOutcome.RENEWED
        if target.pod_uid == pod_uid and target.registration_id is not None:
            if target.reply_key != key:
                # The key lives in the Pod's memory volume, which survives its containers. A second key is a defect.
                return RegistrationOutcome.CONFLICT, None
            # Renewal rechecks only the Pod: its volumes are immutable, so another volume means another Pod UID.
            await read_live_pod(api, pod.namespace, SERVING_POD_NAME, pod_uid)
            receipt = await store.renew(target, key=key, expires_at=expires_at)
        else:
            mounted = await read_mounted_pod(api, PodExpectation(
                cell_id, pod.namespace, SERVING_POD_NAME, pod_uid,
                SERVING_CONTAINER, SERVING_MOUNT_PATH, SERVING_MOUNT_READ_ONLY,
            ))
            if mounted.volume != volume_of(target.binding):
                raise PermissionRefused("the volume under the serving Pod's data mount is not the one its binding names")
            try:
                pod_ip = ipaddress.ip_address(mounted.pod_ip or "")
            except ValueError:
                raise PermissionUnavailable("the serving Pod has no address yet") from None
            outcome = RegistrationOutcome.INSTALLED
            receipt = await store.install(target, pod_uid=pod_uid, pod_ip=pod_ip, key=key, expires_at=expires_at)
        if receipt is None:
            # The row moved after it was read. The same Pod and key can have installed it first, in which case
            # this attempt renews that generation; the same Pod with another key is a conflict; anything else
            # leaves the registration pending.
            target = await store.target(cell_id)
            if target is None or target.pod_uid != pod_uid or target.registration_id is None:
                return RegistrationOutcome.PENDING, None
            if target.reply_key != key:
                return RegistrationOutcome.CONFLICT, None
            outcome = RegistrationOutcome.RENEWED
            receipt = await store.renew(target, key=key, expires_at=expires_at)
        return (outcome, receipt) if receipt is not None else (RegistrationOutcome.PENDING, None)

    async def verify_and_register(request: Request, token: str, deadline: float) -> tuple[RegistrationOutcome, dict | None]:
        verified = await verify_registration_request(
            api=api, token=token, body=await _registration_body(request), audience=audience, deadline=deadline,
        )
        cell_id, pod_uid = _serving_cell(verified.pod, cell_namespace)
        return await register_key(verified, cell_id, pod_uid)

    async def decide(request: Request) -> tuple[RegistrationOutcome, dict | None]:
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not values[0].startswith("Bearer ") or len(values[0]) > TOKEN_MAX_BYTES + 7:
            return RegistrationOutcome.REFUSED, None
        if request.client is None:
            return RegistrationOutcome.UNAVAILABLE, None
        # Run this route on a direct private listener with forwarded headers disabled.
        try:
            with _reserve_for_key(in_flight_by_peer, request.client.host, per_peer_limit), _reserve_capacity(capacity):
                deadline = asyncio.get_running_loop().time() + _REGISTRATION_TIMEOUT
                async with asyncio.timeout_at(deadline):
                    return await verify_and_register(request, values[0][7:], deadline)
        except anyio.WouldBlock:
            return RegistrationOutcome.BUSY, None
        except WorkerNotAuthenticated:
            return RegistrationOutcome.REFUSED, None
        except PodRefused:
            return RegistrationOutcome.POD_REFUSED, None
        except PermissionRefused:
            return RegistrationOutcome.STORAGE_REFUSED, None
        except (TimeoutError, WorkerReviewUnavailable, PermissionUnavailable, RegistrationUnavailable):
            return RegistrationOutcome.UNAVAILABLE, None
        except Exception as error:  # noqa: BLE001 -- a defect must still answer, so that the Pod asks again.
            logger.error("import registration failed: %s", type(error).__name__)
            return RegistrationOutcome.UNAVAILABLE, None

    async def register(request: Request) -> Response:
        started = time.monotonic()
        outcome, receipt = await decide(request)
        observe(outcome, time.monotonic() - started)
        if receipt is not None:
            return JSONResponse(receipt, headers=_NO_STORE)
        status, code = _ANSWERS[outcome]
        return JSONResponse({"code": code}, status_code=status,
                            headers={**_NO_STORE, **({"Retry-After": "1"} if status == 429 else {})})

    return Route(REGISTRATION_PATH, register, methods=["POST"])
