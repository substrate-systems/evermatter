"""Verify that the restore worker retries as the same process and as the executor asks."""

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from evermatter import cloud_executor_client, cloud_restore_permission


def _worker(tmp_path, monkeypatch, serve):
    """The worker's environment and the sleeps it asks for, with the executor answering through `serve`."""
    operation_id, pod_uid = str(uuid4()), str(uuid4())
    cell_id = "aaaaaaaaaaaaaaaa"
    monkeypatch.setattr(cloud_restore_permission, "_CREDENTIAL_PATH", tmp_path)
    monkeypatch.setattr(cloud_restore_permission.ssl, "create_default_context", lambda **_: True)
    monkeypatch.setenv(cloud_restore_permission.RESTORE_POD_UID_ENV, pod_uid)
    monkeypatch.setenv(cloud_restore_permission.RESTORE_EXECUTOR_URL_ENV,
                       "https://executor.example.test" + cloud_restore_permission.RESTORE_PERMISSION_PATH)
    (tmp_path / "token").write_text("header.body.signature")
    bodies, sleeps = [], []

    def answer(request):
        bodies.append(json.loads(request.content))
        return serve(len(bodies), request)

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        cloud_restore_permission.httpx, "AsyncClient",
        lambda **options: async_client(transport=httpx.MockTransport(answer), **options),
    )

    async def record_sleep(delay):
        sleeps.append(delay)

    # Only this module's sleep: a server loop that an earlier test left behind would spin on a shared one.
    monkeypatch.setattr(
        cloud_restore_permission, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": record_sleep}),
    )

    def verify(signed, **identity):
        assert signed == "committed receipt"
        assert identity["cell_id"] == cell_id
        assert identity["operation_id"] == operation_id
        assert identity["pod_uid"] == pod_uid
        assert identity["process_nonce"] == bodies[0]["process_nonce"]

    monkeypatch.setattr(cloud_restore_permission, "verify_permission", verify)
    return cell_id, operation_id, bodies, sleeps


def test_restore_worker_reuses_its_nonce_when_the_permission_reply_is_lost(tmp_path, monkeypatch):
    def serve(attempt, request):
        if attempt == 1:
            raise httpx.ReadError("the response ended early", request=request)
        return httpx.Response(200, json={"grant": "committed receipt"})

    cell_id, operation_id, bodies, sleeps = _worker(tmp_path, monkeypatch, serve)
    asyncio.run(cloud_restore_permission.request_permission(cell_id, operation_id))

    assert len(bodies) == 2
    assert bodies[0] == bodies[1]
    assert sleeps == [cloud_executor_client.RETRY_DELAY]


@pytest.mark.parametrize(("retry_after", "waited"), [("2", 2.0), ("30", cloud_executor_client.RETRY_AFTER_CAP)])
def test_restore_worker_waits_as_long_as_a_busy_executor_asks_and_retries_as_the_same_process(
    tmp_path, monkeypatch, retry_after, waited,
):
    def serve(attempt, _request):
        if attempt == 1:
            return httpx.Response(503, headers={"retry-after": retry_after})
        return httpx.Response(200, json={"grant": "committed receipt"})

    cell_id, operation_id, bodies, sleeps = _worker(tmp_path, monkeypatch, serve)
    asyncio.run(cloud_restore_permission.request_permission(cell_id, operation_id))

    assert len(bodies) == 2
    assert bodies[0] == bodies[1]
    assert sleeps == [waited]


def test_restore_worker_does_not_retry_a_refusal(tmp_path, monkeypatch):
    cell_id, operation_id, bodies, sleeps = _worker(tmp_path, monkeypatch, lambda *_: httpx.Response(403))

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(cloud_restore_permission.request_permission(cell_id, operation_id))

    assert len(bodies) == 1
    assert sleeps == []
