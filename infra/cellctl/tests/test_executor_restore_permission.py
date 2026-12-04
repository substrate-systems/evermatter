"""The restore permission route over the real writer-fence journal: what a worker sees when the exchange is cut short."""

from __future__ import annotations

import asyncio
import json
import time
from base64 import b32encode
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from exomem import cloud_executor_service as service
from exomem import cloud_grant, cloud_restore_executor
from exomem.cloud_mount import MountFingerprint
from exomem.cloud_restore_executor import (
    EXECUTOR_SIGNATURE_HEADER,
    MountEvidence,
    RestorePermissionIssuer,
    SubstrateSigner,
    WorkerNames,
)
from exomem.cloud_restore_permission import RESTORE_PERMISSION_PATH
from exomem.cloud_writer_fence import WriterFenceJournal
from prometheus_client import CollectorRegistry

from tests.test_writer_fence import _bind

AUDIENCE = "https://executor.example.test" + RESTORE_PERMISSION_PATH
NAMES = WorkerNames("cell-example", "restore", "restore-job")
EVIDENCE = MountEvidence(
    "device-fixture",
    MountFingerprint(mount_id="18446744073709551615", device_major=8, device_minor=17, inode="2", read_only=False),
)


class Substrate:
    """Signs what the executor names, as Substrate does after its own journal read, after an optional delay."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.delay = 0.0
        self.requests = 0

    @property
    def public_key(self) -> str:
        return self.key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        await asyncio.sleep(self.delay)
        assert request.headers[EXECUTOR_SIGNATURE_HEADER]
        body, now = json.loads(request.content), int(time.time())
        grant = jwt.encode({
            "aud": cloud_grant.GRANT_AUDIENCE, "iat": now, "exp": now + 600, "jti": str(uuid4()),
            "tenant_id": str(uuid4()), "cell_id": body["cell_id"], "operation": "restore",
            "operation_id": body["operation_id"], "pod_uid": body["pod_uid"],
            "fence_generation": body["fence_generation"], "process_nonce": body["process_nonce"],
            "source": {"kind": "restic", "snapshot_id": "b" * 64, "repository_generation": 3,
                       "repository": f"s3:https://objects.example/bucket/cells/{body['cell_id']}/repo-3"},
            "destination": {
                "storage_binding_id": body["storage_binding_id"], "namespace_uid": str(uuid4()),
                "claim_uid": str(uuid4()), "volume_uid": str(uuid4()), "csi_handle": "volume-2",
                "physical_device_id": body["physical_device_id"], "fingerprint": body["fingerprint"],
            },
        }, self.key, algorithm="EdDSA")
        return httpx.Response(200, json={"grant": grant})


@asynccontextmanager
async def _worker_route(cell_db):
    """The route over the executor's own database role, with an admitted worker, and what a test needs to ask."""
    cell, pod, account, nonce = b32encode(uuid4().bytes[:10]).decode().lower(), uuid4(), uuid4(), uuid4()
    substrate = Substrate()
    async with asyncpg.create_pool(cell_db.dsn(role="exomem_executor"), min_size=1, max_size=2) as pool:
        journal = WriterFenceJournal(pool)
        fence = await journal.open(
            writer_id=uuid4(), attempt_id=uuid4(), cell_id=cell, operation="restore",
            storage_binding_id=await _bind(pool, cell), permit_until=datetime.now(UTC) + timedelta(minutes=1),
        )
        assert fence is not None and await journal.bind_worker(fence, pod_uid=pod, account_uid=account) is not None

        def token_review(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(201, json={"status": {
                "authenticated": True, "audiences": [AUDIENCE],
                "user": {"username": f"system:serviceaccount:{NAMES.namespace}:{NAMES.service_account}",
                         "uid": str(account), "extra": {
                    "authentication.kubernetes.io/pod-name": [NAMES.pod_name],
                    "authentication.kubernetes.io/pod-uid": [str(pod)],
                }},
            }})

        async def evidence(_fence) -> MountEvidence:
            return EVIDENCE

        issuer = RestorePermissionIssuer(
            journal=journal,
            signer=SubstrateSigner(
                httpx.AsyncClient(transport=httpx.MockTransport(substrate)), "https://substrate.example.test/permit",
                "s" * 40,
            ),
            kubernetes_api=httpx.AsyncClient(
                base_url="https://kubernetes.example.test", transport=httpx.MockTransport(token_review),
            ),
            audience=AUDIENCE, grant_public_key=substrate.public_key, worker_names=lambda _fence: NAMES,
            mount_evidence=evidence,
        )
        app = service.restore_app(issuer, CollectorRegistry())
        body = {"cell_id": cell, "operation_id": str(fence.attempt_id), "pod_uid": str(pod), "process_nonce": str(nonce)}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://executor") as client:
            async def ask() -> httpx.Response:
                return await client.post(RESTORE_PERMISSION_PATH, json=body, headers={"authorization": "Bearer w.t.s"})

            async def stored_receipt() -> str | None:
                return await journal.read_consumed_grant(fence, pod_uid=pod, account_uid=account, process_nonce=nonce)

            yield ask, stored_receipt, substrate


async def test_a_worker_whose_consume_reply_is_lost_gets_the_committed_receipt_on_its_retry(
    cell_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    commit = asyncpg.transaction.Transaction.commit
    lost: list[bool] = []

    async def commit_then_lose_the_connection(self) -> None:
        await commit(self)
        lost.append(True)
        self._connection.terminate()
        raise asyncpg.ConnectionDoesNotExistError("connection was closed in the middle of operation")

    async with _worker_route(cell_db) as (ask, stored_receipt, substrate):
        with monkeypatch.context() as patch:
            patch.setattr(asyncpg.transaction.Transaction, "commit", commit_then_lose_the_connection)
            first = await ask()
        committed = await stored_receipt()
        retried = await ask()

    assert lost == [True]
    assert first.status_code == 503 and "retry-after" in first.headers
    assert committed is not None, "the journal must hold the permission although the reply was lost"
    assert retried.status_code == 200 and retried.json() == {"grant": committed}
    assert substrate.requests == 1, "the retry must not mint a second permission"


async def test_a_worker_is_told_to_retry_when_substrate_is_too_slow_and_nothing_is_consumed(
    cell_db, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cloud_restore_executor, "PRE_SIGNING_SECONDS", 0.3)
    async with _worker_route(cell_db) as (ask, stored_receipt, substrate):
        substrate.delay = 1.0
        slow = await ask()
        unconsumed = await stored_receipt()
        substrate.delay = 0.0
        retried = await ask()

    assert slow.status_code == 503 and "retry-after" in slow.headers
    assert unconsumed is None
    assert retried.status_code == 200
