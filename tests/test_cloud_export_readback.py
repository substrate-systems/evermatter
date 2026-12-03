"""The relay exposes only ranges of the protected attempt's committed ciphertext."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from exomem.cloud_export_readback import CommittedExport, ReadbackRefused, open_readback
from exomem.cloud_worker_identity import BoundWorker


@pytest.mark.parametrize("provider_version", ["committed", "previous"])
def test_readback_requires_the_committed_version_on_every_range(provider_version: str) -> None:
    archive = CommittedExport("exports/cell-example/example.age", "committed", 12)
    worker = BoundWorker("cell-example", "pack", "account-uid", "pack-job", "pod-uid")
    audience = "https://executor.example"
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

    def sign(committed: CommittedExport, requested_range: str) -> str:
        assert committed == archive and requested_range == "bytes=4-7"
        return "https://storage.example/exports/cell-example/example.age?versionId=committed"

    def storage(request: httpx.Request) -> httpx.Response:
        requests.append(request.headers["Range"])
        assert request.url.params["versionId"] == archive.version_id
        return httpx.Response(206, headers={
            "X-Amz-Version-Id": provider_version, "Content-Range": "bytes 4-7/12", "Content-Length": "4",
        }, stream=httpx.ByteStream(b"seal"))

    async def verify() -> None:
        nonlocal active
        async with (
            httpx.AsyncClient(base_url="https://kubernetes.example", transport=httpx.MockTransport(token_review)) as kube,
            httpx.AsyncClient(transport=httpx.MockTransport(storage)) as provider,
        ):
            reader = await open_readback(kubernetes_api=kube, storage=provider, worker_token="test-worker-token",
                                         expected_worker=worker, audience=audience, archive=archive,
                                         deadline=asyncio.get_running_loop().time() + 1, sign_read=sign, active=lambda: active)
            if provider_version == archive.version_id:
                assert await reader.read(4, 4) == b"seal"
                assert await reader.read(4, 4) == b"seal"
                active = False
                with pytest.raises(ReadbackRefused):
                    await reader.read(4, 4)
                assert requests == ["bytes=4-7", "bytes=4-7"]
            else:
                with pytest.raises(ReadbackRefused):
                    await reader.read(4, 4)
                assert requests == ["bytes=4-7"]

    asyncio.run(verify())
    assert reviewed == ["/apis/authentication.k8s.io/v1/tokenreviews"]
