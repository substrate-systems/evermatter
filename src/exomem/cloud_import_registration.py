"""Verify proof of possession for a serving Pod's import reply key."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass

import anyio
import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import cloud_cell
from .cloud_worker_identity import (
    TOKEN_MAX_BYTES,
    BoundWorker,
    WorkerNotAuthenticated,
    WorkerReviewUnavailable,
    authenticate_worker,
)

REGISTRATION_PATH = "/internal/v1/import-recipient/register"
_AUDIENCE = "exomem-import-recipient-registration"
_PROOF_SECONDS = 10
_REGISTRATION_TIMEOUT = 3
_REGISTRATION_REQUEST_BYTES = 2048
# The protected registration protocol fixes the JWT fields.
_PROOF_FIELDS = frozenset({"aud", "iat", "exp", "pod_uid", "token_sha256"})


@dataclass(frozen=True, slots=True)
class VerifiedServingReplyKey:
    public_key: bytes
    expires_at: int


@dataclass(frozen=True, slots=True)
class ImportRegistrationTarget:
    cell_id: str
    storage_binding_id: str
    worker: BoundWorker
    node_uid: str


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
    *,
    api: httpx.AsyncClient,
    token: str,
    body: object,
    expected: BoundWorker,
    audience: str,
    deadline: float,
) -> VerifiedServingReplyKey:
    """Authenticate one Pod before trusting its key or the token's expiry."""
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
        if set(claims) != _PROOF_FIELDS or claims["aud"] != _AUDIENCE or claims["pod_uid"] != expected.pod_uid:
            raise WorkerNotAuthenticated
        if not (type(claims["iat"]) is int and type(claims["exp"]) is int
                and 0 < claims["exp"] - claims["iat"] <= _PROOF_SECONDS):
            raise WorkerNotAuthenticated
        if not isinstance(token, str) or not token.isascii() or not 1 <= len(token) <= TOKEN_MAX_BYTES:
            raise WorkerNotAuthenticated
        if claims["token_sha256"] != hashlib.sha256(token.encode("ascii")).hexdigest():
            raise WorkerNotAuthenticated
    except (binascii.Error, ValueError, TypeError, jwt.PyJWTError, RecursionError):
        raise WorkerNotAuthenticated from None
    await authenticate_worker(api, token, expected, audience=audience, deadline=deadline)
    try:
        expires_at = jwt.decode(token, options={"verify_signature": False})["exp"]
    except (KeyError, jwt.PyJWTError, ValueError, RecursionError):
        raise WorkerNotAuthenticated from None
    if type(expires_at) is not int or expires_at <= time.time() or asyncio.get_running_loop().time() >= deadline:
        raise WorkerNotAuthenticated
    return VerifiedServingReplyKey(public, expires_at)


async def _registration_body(request: Request) -> tuple[dict, str]:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > _REGISTRATION_REQUEST_BYTES:
            raise WorkerNotAuthenticated
        content.extend(chunk)
    try:
        body = json.loads(content)
        if not isinstance(body, dict) or not isinstance(proof := body.get("proof"), str):
            raise WorkerNotAuthenticated
        # This claimed Pod only selects a candidate. TokenReview and the signed proof identify it.
        selector = jwt.decode(proof, options={"verify_signature": False}).get("pod_uid")
    except (jwt.PyJWTError, ValueError, RecursionError):
        raise WorkerNotAuthenticated from None
    pod_uid = cloud_cell.canonical_app_id(selector)
    if pod_uid is None:
        raise WorkerNotAuthenticated
    return body, pod_uid


def protected_import_registration_route(
    *,
    api: httpx.AsyncClient,
    audience: str,
    target_for_pod: Callable[[str], ImportRegistrationTarget | None],
    mount_is_current: Callable[[ImportRegistrationTarget], Awaitable[bool]],
    store_key: Callable[[ImportRegistrationTarget, VerifiedServingReplyKey], Awaitable[dict | None]],
    concurrency: int,
) -> Route:
    """Expose the private executor's one serving registration operation."""
    if type(concurrency) is not int or concurrency < 2:
        raise ValueError("registration needs capacity for more than one node")
    verification_capacity = anyio.CapacityLimiter(concurrency)
    mount_capacity = anyio.CapacityLimiter(concurrency)
    per_source_limit = concurrency // 2
    in_flight_by_peer: dict[str, int] = {}
    in_flight_by_node: dict[str, int] = {}
    headers = {"Cache-Control": "no-store"}

    def unavailable() -> JSONResponse:
        return JSONResponse({"code": "IMPORT_REGISTRATION_NOT_READY"}, status_code=503, headers=headers)

    def refused() -> JSONResponse:
        return JSONResponse({"code": "IMPORT_REGISTRATION_REFUSED"}, status_code=401, headers=headers)

    async def verify_and_store(request: Request, token: str, deadline: float) -> JSONResponse:
        with ExitStack() as node_lease:
            with _reserve_capacity(verification_capacity):
                body, pod_uid = await _registration_body(request)
                # Read the platform's indexed Pod observation here. The node I/O follows TokenReview.
                target = target_for_pod(pod_uid)
                if target is None or target.worker.pod_uid != pod_uid or not target.node_uid:
                    return unavailable()
                node_lease.enter_context(_reserve_for_key(in_flight_by_node, target.node_uid, per_source_limit))
                verified = await verify_registration_request(
                    api=api, token=token, body=body, expected=target.worker, audience=audience, deadline=deadline,
                )
            # A stalled mount must leave the verification pool free.
            with _reserve_capacity(mount_capacity):
                if not await mount_is_current(target):
                    return unavailable()
                receipt = await store_key(target, verified)
                return JSONResponse(receipt, headers=headers) if receipt is not None else unavailable()

    async def register(request: Request) -> JSONResponse:
        values = request.headers.getlist("authorization")
        if len(values) != 1 or not values[0].startswith("Bearer ") or len(values[0]) > TOKEN_MAX_BYTES + 7:
            return refused()
        if request.client is None:
            return unavailable()
        # Run this route on a direct private listener with forwarded headers disabled.
        try:
            with _reserve_for_key(in_flight_by_peer, request.client.host, per_source_limit):
                deadline = asyncio.get_running_loop().time() + _REGISTRATION_TIMEOUT
                async with asyncio.timeout_at(deadline):
                    return await verify_and_store(request, values[0][7:], deadline)
        except anyio.WouldBlock:
            return JSONResponse({"code": "IMPORT_REGISTRATION_BUSY"}, status_code=429,
                                headers={**headers, "Retry-After": "1"})
        except WorkerNotAuthenticated:
            return refused()
        except (TimeoutError, WorkerReviewUnavailable, RegistrationUnavailable):
            return unavailable()

    return Route(REGISTRATION_PATH, register, methods=["POST"])
