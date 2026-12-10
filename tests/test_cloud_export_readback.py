"""The relay exposes only ranges of the protected attempt's committed ciphertext."""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from evermatter.cloud_export_readback import (
    CommittedExport,
    ReadbackRefused,
    ReadbackUnavailable,
    open_readback,
)

# What the executor logs for each refusal: the failed check, with a status code or header name and no value.
REFUSAL_REASONS = {
    "previous": "response header X-Amz-Version-Id differs",
    "whole-object": "response status 200",
    "different-host-header": "signer returned unexpected headers",
    "different-range": "signer returned unexpected headers",
    "mutable-version": "committed version id is missing or null",
}


@pytest.mark.parametrize("problem", [None, "previous", "whole-object", "different-host-header", "different-range",
                                     "mutable-version"])
def test_readback_checks_the_pinned_object_and_version_before_returning_bytes(problem: str | None, caplog) -> None:
    archive = CommittedExport("exports/cell-example/example.age", "null" if problem == "mutable-version" else "committed", 12)
    bucket = httpx.URL("https://storage.example/staging/")
    requests = []
    active = True

    def sign(target: str, requested_range: str) -> httpx.Headers:
        assert target == "https://storage.example/staging/exports/cell-example/example.age?versionId=committed"
        assert requested_range == "bytes=4-7"
        signed = httpx.Headers({"Authorization": "AWS4-HMAC-SHA256 synthetic-header-credential"})
        if problem == "different-host-header":
            signed["Host"] = "foreign.example"
        elif problem == "different-range":
            signed["Range"] = "bytes=0-3"
        return signed

    def storage(request: httpx.Request) -> httpx.Response:
        requests.append(request.headers["Range"])
        assert request.url.host == "storage.example"
        assert request.url.path == "/staging/exports/cell-example/example.age"
        assert request.url.params.multi_items() == [("versionId", archive.version_id)]
        assert request.headers["Host"] == "storage.example"
        assert request.headers["Authorization"] == "AWS4-HMAC-SHA256 synthetic-header-credential"
        return httpx.Response(200 if problem == "whole-object" else 206, headers={
            "X-Amz-Version-Id": "previous" if problem == "previous" else archive.version_id,
            "Content-Range": "bytes 4-7/12", "Content-Length": "4",
        }, stream=httpx.ByteStream(b"seal"))

    async def verify() -> None:
        nonlocal active
        async with httpx.AsyncClient(transport=httpx.MockTransport(storage)) as provider:
            def connect():
                return open_readback(
                    storage=provider, archive=archive, staging_bucket_url=bucket,
                    deadline=asyncio.get_running_loop().time() + 1, sign_read=sign, active=lambda: active,
                )
            if problem == "mutable-version":
                with pytest.raises(ReadbackRefused) as refused:
                    connect()
                assert str(refused.value) == REFUSAL_REASONS[problem]
                assert not requests
                return
            reader = connect()
            if problem is None:
                assert await reader.read(4, 4) == b"seal"
                assert await reader.read(4, 4) == b"seal"
                active = False
                with pytest.raises(ReadbackRefused):
                    await reader.read(4, 4)
                assert requests == ["bytes=4-7", "bytes=4-7"]
            else:
                with pytest.raises(ReadbackRefused) as refused:
                    await reader.read(4, 4)
                # The reason reaches the executor's log, so it names the check and leaks none of the request.
                assert str(refused.value) == REFUSAL_REASONS[problem]
                for secret in ("storage.example", "synthetic-header-credential", "example.age", "foreign.example"):
                    assert secret not in str(refused.value)
                assert requests == (["bytes=4-7"] if problem in ("previous", "whole-object") else [])

    with caplog.at_level(logging.INFO, logger="httpx"):
        asyncio.run(verify())
    assert "synthetic-header-credential" not in caplog.text
    if requests:
        assert "https://storage.example/staging/exports/cell-example/example.age?versionId=committed" in caplog.text


@pytest.mark.parametrize("expire_during", ["signer", "buffered-response"])
def test_a_range_cannot_cross_the_attempt_deadline(expire_during, monkeypatch) -> None:
    archive = CommittedExport("exports/cell-example/example.age", "committed", 4)
    elapsed = 0
    requests = []

    def sign(_target, _requested_range):
        nonlocal elapsed
        if expire_during == "signer":
            elapsed = 120
        return httpx.Headers({"Authorization": "AWS4-HMAC-SHA256 synthetic-header-credential"})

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
        async with httpx.AsyncClient(transport=httpx.MockTransport(storage)) as provider:
            reader = open_readback(storage=provider, archive=archive,
                                   staging_bucket_url=httpx.URL("https://storage.example/staging"),
                                   deadline=clock() + 60, sign_read=sign, active=lambda: True)
            with monkeypatch.context() as test_clock:
                test_clock.setattr(loop, "time", lambda: clock() + elapsed)
                with pytest.raises(ReadbackUnavailable):
                    await reader.read(0, 4)

    asyncio.run(verify())
    assert requests == ([] if expire_during == "signer" else ["bytes=0-3"])
