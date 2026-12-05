"""Authenticate a protected operation's exact worker through Kubernetes TokenReview."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass

import httpx

_TOKEN_REVIEW_PATH = "/apis/authentication.k8s.io/v1/tokenreviews"
TOKEN_MAX_BYTES = 16 * 1024
_REVIEW_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class BoundWorker:
    """The service account and Pod identities recorded by the protected executor."""

    namespace: str
    service_account: str
    service_account_uid: str
    pod_name: str
    pod_uid: str


class WorkerNotAuthenticated(Exception):
    """The presented credential does not authenticate the recorded worker."""


class WorkerReviewUnavailable(Exception):
    """Kubernetes could not supply a usable authentication result."""


async def authenticate_worker(
    api: httpx.AsyncClient, token: str, expected: BoundWorker, *, audience: str, deadline: float,
) -> None:
    """Check the token against one mounted worker before establishing its session.

    The API client uses the executor's own credential and pinned cluster TLS.
    The caller supplies the protected attempt's monotonic deadline.
    """
    if not isinstance(token, str) or not token or len(token) > TOKEN_MAX_BYTES or not token.isascii() or not token.isprintable():
        raise WorkerNotAuthenticated
    request = {
        "apiVersion": "authentication.k8s.io/v1",
        "kind": "TokenReview",
        "spec": {"token": token, "audiences": [audience]},
    }
    try:
        body = bytearray()
        async with asyncio.timeout_at(deadline), api.stream(
            "POST", _TOKEN_REVIEW_PATH, json=request, follow_redirects=False,
        ) as response:
            if not response.is_success:
                raise WorkerReviewUnavailable
            async for chunk in response.aiter_bytes(chunk_size=8192):
                if len(body) + len(chunk) > _REVIEW_BYTES:
                    raise WorkerReviewUnavailable
                body.extend(chunk)
        review = json.loads(body)
    except (TimeoutError, httpx.HTTPError, ValueError, RecursionError):
        # A TokenReview may echo its request credential. Keep the body and
        # the underlying HTTP exception out of diagnostics.
        raise WorkerReviewUnavailable from None

    if not isinstance(review, dict) or not isinstance(status := review.get("status"), dict) or status.get("error"):
        raise WorkerReviewUnavailable
    user = status.get("user")
    if status.get("authenticated") is not True or status.get("audiences") != [audience] or not isinstance(user, dict):
        raise WorkerNotAuthenticated
    claims = user.get("extra")
    if (user.get("username") != f"system:serviceaccount:{expected.namespace}:{expected.service_account}"
            or user.get("uid") != expected.service_account_uid or not isinstance(claims, dict)
            or claims.get("authentication.kubernetes.io/pod-name") != [expected.pod_name]
            or claims.get("authentication.kubernetes.io/pod-uid") != [expected.pod_uid]):
        raise WorkerNotAuthenticated
    if asyncio.get_running_loop().time() >= deadline:
        raise WorkerReviewUnavailable
