"""Verify that the restore worker retries a lost reply as the same process."""

import asyncio
import json
from uuid import uuid4

import httpx

from exomem import cloud_restore_permission


def test_restore_worker_reuses_its_nonce_when_the_permission_reply_is_lost(tmp_path, monkeypatch):
    operation_id, pod_uid = str(uuid4()), str(uuid4())
    cell_id = "aaaaaaaaaaaaaaaa"
    monkeypatch.setattr(cloud_restore_permission, "_CREDENTIAL_PATH", tmp_path)
    monkeypatch.setattr(cloud_restore_permission.ssl, "create_default_context", lambda **_: True)
    monkeypatch.setenv(cloud_restore_permission.RESTORE_POD_UID_ENV, pod_uid)
    monkeypatch.setenv(cloud_restore_permission.RESTORE_EXECUTOR_URL_ENV,
                       "https://executor.example.test" + cloud_restore_permission.RESTORE_PERMISSION_PATH)
    (tmp_path / "token").write_text("header.body.signature")
    bodies = []

    def serve(request):
        body = json.loads(request.content)
        bodies.append(body)
        if len(bodies) == 1:
            raise httpx.ReadError("the response ended early", request=request)
        return httpx.Response(200, json={"grant": "committed receipt"})

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        cloud_restore_permission.httpx, "AsyncClient",
        lambda **options: async_client(transport=httpx.MockTransport(serve), **options),
    )

    def verify(signed, **identity):
        assert signed == "committed receipt"
        assert identity["cell_id"] == cell_id
        assert identity["operation_id"] == operation_id
        assert identity["pod_uid"] == pod_uid
        assert identity["process_nonce"] == bodies[0]["process_nonce"]

    monkeypatch.setattr(cloud_restore_permission, "verify_permission", verify)
    asyncio.run(cloud_restore_permission.request_permission(cell_id, operation_id))

    assert len(bodies) == 2
    assert bodies[0] == bodies[1]
