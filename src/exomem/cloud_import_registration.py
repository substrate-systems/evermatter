"""Verify proof of possession for a serving Pod's import reply key."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import time
from dataclasses import dataclass

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .cloud_worker_identity import (
    TOKEN_MAX_BYTES,
    BoundWorker,
    WorkerNotAuthenticated,
    authenticate_worker,
)

REGISTRATION_PATH = "/internal/v1/import-recipient/register"
_AUDIENCE = "exomem-import-recipient-registration"
_PROOF_SECONDS = 10
# The protected registration protocol fixes the JWT fields.
_PROOF_FIELDS = frozenset({"aud", "iat", "exp", "pod_uid", "token_sha256"})


@dataclass(frozen=True, slots=True)
class VerifiedServingReplyKey:
    public_key: bytes
    expires_at: int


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
