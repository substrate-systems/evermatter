"""Authenticate a protected operation's exact worker through Kubernetes TokenReview."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from . import cloud_cell

_TOKEN_REVIEW_PATH = "/apis/authentication.k8s.io/v1/tokenreviews"
TOKEN_MAX_BYTES = 16 * 1024
_REVIEW_BYTES = 64 * 1024
# Kubernetes defines the prefix of a service account's username.
_ACCOUNT_PREFIX = "system:serviceaccount:"
# A cell's namespace ends in its cell ID, which `cloud_cell` defines by shape.
_NAMESPACE_CELL = re.compile(rf"({cloud_cell.CELL_ID_PATTERN})\Z")


@dataclass(frozen=True, slots=True)
class BoundWorker:
    """The service account and Pod identities recorded by the protected executor."""

    namespace: str
    service_account: str
    service_account_uid: str
    pod_name: str
    pod_uid: str


@dataclass(frozen=True, slots=True)
class ReviewedPod:
    """The namespace, service account and Pod that Kubernetes authenticated for one token."""

    namespace: str
    service_account: str
    service_account_uid: str
    pod_name: str
    pod_uid: str


class WorkerNotAuthenticated(Exception):
    """The presented credential does not authenticate the recorded worker."""


class WorkerReviewUnavailable(Exception):
    """Kubernetes could not supply a usable authentication result."""


async def review_token(api: httpx.AsyncClient, token: str, *, audience: str, deadline: float) -> ReviewedPod:
    """The Pod that Kubernetes authenticates for a token bound to `audience`.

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
    claims, username, account_uid = user.get("extra"), user.get("username"), user.get("uid")
    if not isinstance(claims, dict) or not isinstance(username, str) or not username.startswith(_ACCOUNT_PREFIX):
        raise WorkerNotAuthenticated
    # Neither a namespace nor a service account name holds a colon.
    namespace, _, account = username.removeprefix(_ACCOUNT_PREFIX).partition(":")
    pod_name, pod_uid = claims.get("authentication.kubernetes.io/pod-name"), claims.get("authentication.kubernetes.io/pod-uid")
    if (not namespace or not account or ":" in account or not isinstance(account_uid, str)
            or not (isinstance(pod_name, list) and len(pod_name) == 1 and isinstance(pod_name[0], str))
            or not (isinstance(pod_uid, list) and len(pod_uid) == 1 and isinstance(pod_uid[0], str))):
        raise WorkerNotAuthenticated
    if asyncio.get_running_loop().time() >= deadline:
        raise WorkerReviewUnavailable
    return ReviewedPod(namespace, account, account_uid, pod_name[0], pod_uid[0])


async def authenticate_worker(
    api: httpx.AsyncClient, token: str, expected: BoundWorker, *, audience: str, deadline: float,
) -> None:
    """Check the token against one mounted worker before establishing its session."""
    reviewed = await review_token(api, token, audience=audience, deadline=deadline)
    if reviewed != ReviewedPod(
        expected.namespace, expected.service_account, expected.service_account_uid, expected.pod_name, expected.pod_uid,
    ):
        raise WorkerNotAuthenticated


def cell_of_namespace(namespace: str, cell_namespaces: Callable[[str], tuple[str, ...]]) -> str:
    """The cell whose own namespace this is, or a refusal. The platform's naming rule decides which namespaces count."""
    found = _NAMESPACE_CELL.search(namespace)
    if found is None or namespace not in cell_namespaces(found[1]):
        raise WorkerNotAuthenticated
    return found[1]
