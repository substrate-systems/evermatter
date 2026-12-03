"""The relay exposes only ranges of the protected attempt's committed ciphertext."""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from exomem.cloud_export_readback import (
    CommittedExport,
    ReadbackRefused,
    ReadbackUnavailable,
    open_readback,
)
from exomem.cloud_worker_identity import BoundWorker


@pytest.mark.parametrize("problem", [None, "previous", "query-authentication", "different-host", "different-object",
                                    "different-bucket", "different-host-header", "mutable-version"])
def test_readback_checks_the_pinned_object_and_version_before_returning_bytes(problem: str | None, caplog) -> None:
    archive = CommittedExport("exports/cell-example/example.age", "null" if problem == "mutable-version" else "committed", 12)
    worker = BoundWorker("cell-example", "pack", "account-uid", "pack-job", "pod-uid")
    audience = "https://executor.example"
    bucket = httpx.URL("https://storage.example/staging/")
    reviewed = []
    requests = []
    active = True

    def token_review(request: httpx.Request) -> httpx.Response:
        reviewed.append(request.url.path)
        return httpx.Response(201, json={"status": {
            "authenticated": True, "audiences": [audience],
            "user": {"username": "system:serviceaccount:cell-example:pack", "uid": "account-uid", "extra": {
                "authentication.kubernetes.io/pod-name": ["pack-job"],
                "authentication.kubernetes.io/pod-uid": ["pod-uid"],
            }},
        }})

    def sign(target: httpx.URL, requested_range: str) -> httpx.Request:
        assert str(target) == "https://storage.example/staging/exports/cell-example/example.age?versionId=committed"
        assert requested_range == "bytes=4-7"
        if problem == "query-authentication":
            target = target.copy_add_param("X-Amz-Signature", "synthetic-query-credential")
        elif problem == "different-host":
            target = target.copy_with(host="foreign.example")
        elif problem == "different-object":
            target = target.copy_with(path="/staging/exports/cell-example/another.age")
        elif problem == "different-bucket":
            target = target.copy_with(path="/different/exports/cell-example/example.age")
        signed = httpx.Request("GET", target, headers={
            "Authorization": "AWS4-HMAC-SHA256 synthetic-header-credential",
            "Range": requested_range, "Accept-Encoding": "identity",
        })
        if problem == "different-host-header":
            signed.headers["Host"] = "foreign.example"
        return signed

    def storage(request: httpx.Request) -> httpx.Response:
        requests.append(request.headers["Range"])
        assert request.url.params["versionId"] == archive.version_id
        assert request.headers["Authorization"] == "AWS4-HMAC-SHA256 synthetic-header-credential"
        return httpx.Response(206, headers={
            "X-Amz-Version-Id": "previous" if problem == "previous" else archive.version_id,
            "Content-Range": "bytes 4-7/12", "Content-Length": "4",
        }, stream=httpx.ByteStream(b"seal"))

    async def verify() -> None:
        nonlocal active
        async with (
            httpx.AsyncClient(base_url="https://kubernetes.example", transport=httpx.MockTransport(token_review)) as kube,
            httpx.AsyncClient(transport=httpx.MockTransport(storage)) as provider,
        ):
            connect = open_readback(kubernetes_api=kube, storage=provider, worker_token="test-worker-token",
                                         expected_worker=worker, audience=audience, archive=archive,
                                         staging_bucket_url=bucket,
                                         deadline=asyncio.get_running_loop().time() + 1, sign_read=sign, active=lambda: active)
            if problem == "mutable-version":
                with pytest.raises(ReadbackRefused):
                    await connect
                assert not requests
                return
            reader = await connect
            if problem is None:
                assert await reader.read(4, 4) == b"seal"
                assert await reader.read(4, 4) == b"seal"
                active = False
                with pytest.raises(ReadbackRefused):
                    await reader.read(4, 4)
                assert requests == ["bytes=4-7", "bytes=4-7"]
            else:
                with pytest.raises(ReadbackRefused):
                    await reader.read(4, 4)
                assert requests == (["bytes=4-7"] if problem == "previous" else [])

    with caplog.at_level(logging.INFO, logger="httpx"):
        asyncio.run(verify())
    assert reviewed == ([] if problem == "mutable-version" else ["/apis/authentication.k8s.io/v1/tokenreviews"])
    assert "synthetic-query-credential" not in caplog.text
    assert "synthetic-header-credential" not in caplog.text
    if requests:
        assert "https://storage.example/staging/exports/cell-example/example.age?versionId=committed" in caplog.text


@pytest.mark.parametrize("expire_during", ["signer", "buffered-response"])
def test_a_range_cannot_cross_the_attempt_deadline(expire_during, monkeypatch) -> None:
    archive = CommittedExport("exports/cell-example/example.age", "committed", 4)
    worker = BoundWorker("cell-example", "pack", "account-uid", "pack-job", "pod-uid")
    audience = "https://executor.example"
    elapsed = 0
    requests = []

    def review(_request):
        return httpx.Response(201, json={"status": {
            "authenticated": True, "audiences": [audience],
            "user": {"username": "system:serviceaccount:cell-example:pack", "uid": "account-uid", "extra": {
                "authentication.kubernetes.io/pod-name": ["pack-job"],
                "authentication.kubernetes.io/pod-uid": ["pod-uid"],
            }},
        }})

    def sign(target, requested_range):
        nonlocal elapsed
        if expire_during == "signer":
            elapsed = 120
        return httpx.Request("GET", target, headers={
                                 "Range": requested_range, "Accept-Encoding": "identity",
                                 "Authorization": "AWS4-HMAC-SHA256 synthetic-header-credential",
                             })

    def storage(request):
        nonlocal elapsed
        requests.append(request.headers["Range"])
        elapsed = 120
        return httpx.Response(206, headers={
            "X-Amz-Version-Id": "committed", "Content-Range": "bytes 0-3/4", "Content-Length": "4",
        }, stream=httpx.ByteStream(b"seal"))

    async def verify() -> None:
        loop = asyncio.get_running_loop()
        clock = loop.time
        async with (
            httpx.AsyncClient(base_url="https://kubernetes.example", transport=httpx.MockTransport(review)) as kube,
            httpx.AsyncClient(transport=httpx.MockTransport(storage)) as provider,
        ):
            reader = await open_readback(kubernetes_api=kube, storage=provider, worker_token="test-worker-token",
                                         expected_worker=worker, audience=audience, archive=archive,
                                         staging_bucket_url=httpx.URL("https://storage.example/staging"),
                                         deadline=clock() + 60, sign_read=sign, active=lambda: True)
            with monkeypatch.context() as test_clock:
                test_clock.setattr(loop, "time", lambda: clock() + elapsed)
                with pytest.raises(ReadbackUnavailable):
                    await reader.read(0, 4)

    asyncio.run(verify())
    assert requests == ([] if expire_during == "signer" else ["bytes=0-3"])
