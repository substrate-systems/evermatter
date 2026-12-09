"""The executor's exchange for a restore permission (contain-cloud-controller-compromise D4).

Substrate's signer, a real PostgreSQL journal and loopback TLS are proved together outside this file. Here
a stand-in signs with a throwaway key and an in-memory journal keeps the once-only rule, so the executor's
own decisions can be checked one at a time.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from evermatter import cloud_grant
from evermatter.cloud_restore_executor import (
    EXECUTOR_SIGNATURE_HEADER,
    PermissionRefused,
    PermissionRequest,
    PermissionUnavailable,
    RestorePermissionIssuer,
    SubstrateSigner,
    WorkerNames,
)

CELL = "cellabcdefgh2345"
TENANT = str(uuid4())
SECRET = "executor-secret-for-tests-0123456789"
AUDIENCE = "https://executor.example"
WORKER_TOKEN = "worker.projected.token"
PHYSICAL_DEVICE_ID = "device-fixture"


@dataclass(frozen=True)
class Fence:
    writer_id: UUID = field(default_factory=uuid4)
    attempt_id: UUID = field(default_factory=uuid4)
    cell_id: str = CELL
    fence_generation: int = 4
    storage_binding_id: UUID = field(default_factory=uuid4)
    worker_pod_uid: UUID | None = field(default_factory=uuid4)
    worker_account_uid: UUID | None = field(default_factory=uuid4)


class Journal:
    """Keeps the one consumed permission per fence, as the journal's trigger does."""

    def __init__(self, fence: Fence, *, refuse_consume: bool = False) -> None:
        self.fence = fence
        self.refuse_consume = refuse_consume
        self.consumed: tuple[UUID, UUID, str] | None = None
        self.consume_calls = 0

    async def active(self, cell_id: str) -> Fence | None:
        return self.fence if cell_id == CELL else None

    async def consume_grant(self, fence, *, pod_uid, account_uid, process_nonce, grant_id, receipt):
        self.consume_calls += 1
        if self.refuse_consume or (self.consumed and self.consumed[:2] != (process_nonce, grant_id)):
            return None
        self.consumed = (process_nonce, grant_id, receipt)
        return receipt

    async def read_consumed_grant(self, fence, *, pod_uid, account_uid, process_nonce):
        return self.consumed[2] if self.consumed and self.consumed[0] == process_nonce else None


class Substrate:
    """Signs what a request names, as Substrate does after its own journal read."""

    def __init__(self, *, generation_offset: int = 0, lose_first_reply: bool = False) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.generation_offset = generation_offset
        self.lose_first_reply = lose_first_reply
        self.requests: list[tuple[bytes, httpx.Headers]] = []

    @property
    def public_key(self) -> str:
        return (
            self.key.public_key()
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode()
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.content, request.headers))
        if self.lose_first_reply and len(self.requests) == 1:
            raise httpx.ReadError("the response ended early", request=request)
        body = json.loads(request.content)
        now = int(time.time())
        grant = jwt.encode(
            {
                "aud": cloud_grant.GRANT_AUDIENCE, "iat": now, "exp": now + 600, "jti": str(uuid4()),
                "tenant_id": TENANT, "cell_id": body["cell_id"], "operation": "restore",
                "operation_id": body["operation_id"], "pod_uid": body["pod_uid"],
                "fence_generation": body["fence_generation"] + self.generation_offset,
                "process_nonce": body["process_nonce"],
                "source": {
                    "kind": "restic", "snapshot_id": "b" * 64, "repository_generation": 3,
                    "repository": f"s3:https://objects.example/bucket/cells/{CELL}/repo-3",
                },
                "destination": {
                    "storage_binding_id": body["storage_binding_id"], "namespace_uid": str(uuid4()),
                    "claim_uid": str(uuid4()), "volume_uid": str(uuid4()), "csi_handle": "volume-2",
                    "physical_device_id": body["physical_device_id"],
                },
            },
            self.key, algorithm="EdDSA",
        )
        return httpx.Response(200, json={"grant": grant})


async def _worker_names(_fence) -> WorkerNames:
    return WorkerNames("cell-example", "restore", "restore-job")


def _issuer(
    journal: Journal, substrate: Substrate, *, authenticated: bool = True, key: str | None = None, next_key: str = "",
) -> RestorePermissionIssuer:
    fence = journal.fence

    def token_review(request: httpx.Request) -> httpx.Response:
        names = WorkerNames("cell-example", "restore", "restore-job")
        return httpx.Response(201, json={"status": {
            "authenticated": authenticated, "audiences": [AUDIENCE],
            "user": {"username": f"system:serviceaccount:{names.namespace}:{names.service_account}",
                     "uid": str(fence.worker_account_uid), "extra": {
                "authentication.kubernetes.io/pod-name": [names.pod_name],
                "authentication.kubernetes.io/pod-uid": [str(fence.worker_pod_uid)],
            }},
        }})

    async def physical_device_id(_fence, _names) -> str:
        return PHYSICAL_DEVICE_ID

    return RestorePermissionIssuer(
        journal=journal,
        signer=SubstrateSigner(
            httpx.AsyncClient(transport=httpx.MockTransport(substrate)), "https://substrate.example/permit", SECRET,
        ),
        kubernetes_api=httpx.AsyncClient(
            base_url="https://kubernetes.example", transport=httpx.MockTransport(token_review),
        ),
        audience=AUDIENCE, grant_public_key=key or substrate.public_key, grant_next_public_key=next_key,
        worker_names=_worker_names,
        physical_device_id=physical_device_id,
    )


def _request(fence: Fence, **changes: str) -> PermissionRequest:
    values = {"cell_id": CELL, "operation_id": str(fence.attempt_id), "pod_uid": str(fence.worker_pod_uid),
              "process_nonce": str(uuid4())} | changes
    return PermissionRequest(**values)


def test_a_worker_that_asks_again_after_a_lost_reply_gets_the_receipt_it_already_holds() -> None:
    fence, substrate = Fence(), Substrate()
    journal = Journal(fence)
    issuer = _issuer(journal, substrate)
    request = _request(fence)

    first = asyncio.run(issuer.issue(request, WORKER_TOKEN))
    again = asyncio.run(issuer.issue(request, WORKER_TOKEN))

    assert first == again == journal.consumed[2]
    assert len(substrate.requests) == 1, "a repeat must not mint a second permission"
    headers = substrate.requests[0][1]
    assert headers["x-evermatter-executor-signature"] == headers[EXECUTOR_SIGNATURE_HEADER]
    bound = json.loads(substrate.requests[0][0])
    assert (bound["fence_generation"], bound["storage_binding_id"]) == (4, str(fence.storage_binding_id))
    assert (bound["pod_uid"], bound["account_uid"]) == (str(fence.worker_pod_uid), str(fence.worker_account_uid))


@pytest.mark.parametrize("who", ["another attempt", "another pod", "another credential"])
def test_the_executor_asks_substrate_for_nothing_when_the_worker_is_not_the_admitted_one(who: str) -> None:
    fence, substrate = Fence(), Substrate()
    journal = Journal(fence)
    request = _request(fence, **{"another attempt": {"operation_id": str(uuid4())},
                                 "another pod": {"pod_uid": str(uuid4())}, "another credential": {}}[who])
    issuer = _issuer(journal, substrate, authenticated=who != "another credential")

    with pytest.raises(PermissionRefused):
        asyncio.run(issuer.issue(request, WORKER_TOKEN))

    assert substrate.requests == [] and journal.consumed is None


def test_a_permission_that_loses_to_cancellation_is_never_returned() -> None:
    fence, substrate = Fence(), Substrate()
    journal = Journal(fence, refuse_consume=True)

    with pytest.raises(PermissionRefused):
        asyncio.run(_issuer(journal, substrate).issue(_request(fence), WORKER_TOKEN))

    assert journal.consume_calls == 1 and journal.consumed is None


def test_a_permission_signed_with_the_staged_next_key_is_accepted() -> None:
    # Substrate rotates its signing key by staging the next one in the cells first; the executor must follow.
    fence, substrate, retired = Fence(), Substrate(), Substrate()
    journal = Journal(fence)

    with pytest.raises(PermissionUnavailable):
        asyncio.run(_issuer(journal, substrate, key=retired.public_key).issue(_request(fence), WORKER_TOKEN))
    receipt = asyncio.run(
        _issuer(journal, substrate, key=retired.public_key, next_key=substrate.public_key).issue(
            _request(fence), WORKER_TOKEN),
    )

    assert receipt == journal.consumed[2]


def test_a_permission_for_another_fence_generation_is_not_consumed() -> None:
    # The cell's verifier checks neither the generation nor the storage binding, so the executor must.
    fence, substrate = Fence(), Substrate(generation_offset=1)
    journal = Journal(fence)

    with pytest.raises(PermissionUnavailable):
        asyncio.run(_issuer(journal, substrate).issue(_request(fence), WORKER_TOKEN))

    assert journal.consume_calls == 0


def test_substrate_is_asked_again_with_the_same_signed_body_after_a_lost_reply() -> None:
    fence, substrate = Fence(), Substrate(lose_first_reply=True)
    journal = Journal(fence)

    asyncio.run(_issuer(journal, substrate).issue(_request(fence), WORKER_TOKEN))

    assert len(substrate.requests) == 2 and substrate.requests[0] == substrate.requests[1]
    body, header = substrate.requests[0]
    assert header[EXECUTOR_SIGNATURE_HEADER] == "v1=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def test_an_overlapping_request_of_the_same_process_returns_the_receipt_that_committed_first() -> None:
    fence, other = Fence(), "receipt committed by the overlapping request"

    class Racing(Journal):
        async def consume_grant(self, fence, *, process_nonce, **_):
            self.consumed = (process_nonce, uuid4(), other)  # the other request committed between our read and write
            return None

    assert asyncio.run(_issuer(Racing(fence), Substrate()).issue(_request(fence), WORKER_TOKEN)) == other
