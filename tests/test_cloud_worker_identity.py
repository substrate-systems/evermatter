"""The protected executor checks the identity of the worker recorded in its attempt."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from evermatter.cloud_worker_identity import (
    BoundWorker,
    WorkerNotAuthenticated,
    WorkerReviewUnavailable,
    authenticate_worker,
)


def test_the_same_service_account_cannot_stand_in_for_another_worker() -> None:
    worker = BoundWorker("cell-example", "pack", "account-uid", "pack-job", "original-pod")
    audience = "https://executor.example"

    def token_review(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/apis/authentication.k8s.io/v1/tokenreviews"
        assert json.loads(request.content)["spec"] == {"token": "test-credential", "audiences": [audience]}
        return httpx.Response(201, json={"status": {
            "authenticated": True,
            "audiences": [audience],
            "user": {"username": "system:serviceaccount:cell-example:pack", "uid": "account-uid", "extra": {
                "authentication.kubernetes.io/pod-name": ["pack-job"],
                "authentication.kubernetes.io/pod-uid": ["original-pod"],
            }},
        }})

    async def review_workers() -> None:
        deadline = asyncio.get_running_loop().time() + 1
        async with httpx.AsyncClient(base_url="https://kubernetes.example", transport=httpx.MockTransport(token_review)) as api:
            await authenticate_worker(api, "test-credential", worker, audience=audience, deadline=deadline)
            with pytest.raises(WorkerNotAuthenticated):
                await authenticate_worker(api, "test-credential", replace(worker, pod_uid="replacement-pod"),
                                          audience=audience, deadline=deadline)
            with pytest.raises(WorkerNotAuthenticated):
                await authenticate_worker(api, "test-credential", replace(worker, service_account_uid="replacement-account"),
                                          audience=audience, deadline=deadline)

    asyncio.run(review_workers())


def test_an_unavailable_review_does_not_follow_a_redirect_with_the_worker_credential() -> None:
    worker = BoundWorker("cell-example", "pack", "account-uid", "pack-job", "pod-uid")
    requests = []

    def redirected_review(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.host)
        return httpx.Response(307, headers={"Location": "https://other.example/review"})

    async def review_worker() -> None:
        async with httpx.AsyncClient(base_url="https://kubernetes.example", follow_redirects=True,
                                     transport=httpx.MockTransport(redirected_review)) as api:
            with pytest.raises(WorkerReviewUnavailable):
                await authenticate_worker(api, "test-credential", worker, audience="https://executor.example",
                                          deadline=asyncio.get_running_loop().time() + 1)

    asyncio.run(review_worker())
    assert requests == ["kubernetes.example"]
