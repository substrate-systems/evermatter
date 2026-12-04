"""Use the serving cell's prepared recipient, bound to an exact gateway proof."""

import asyncio
import hashlib
import json
import os
import shutil
import time
import uuid
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.applications import Starlette
from test_cloud_upload_bridge import CELL_ID, LOGIN_A, TOKEN, _cell_with_keys, _run, _sign

from exomem import cloud_import_job, cloud_origin
from exomem.cloud_import_registration import (
    REGISTRATION_PATH,
    ImportRegistrationTarget,
    RegistrationUnavailable,
    protected_import_registration_route,
    registration_request,
)
from exomem.cloud_import_reply import (
    REPLY_AUDIENCE,
    ImportReplyRegistration,
    ServingImportRegistration,
    _pod_key,
)
from exomem.cloud_worker_identity import BoundWorker

POD_UID = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
BINDING_ID = "c799d139-d8ba-4f2d-9261-7cae6e39682e"
REGISTRATION_ID = "56fdd835-5686-4e16-a4cc-81048fc800d1"


def _proof(key, import_id, *, purpose="import-recipient", cell_id=CELL_ID, pod_uid=POD_UID,
           registration_id=REGISTRATION_ID):
    claims = {
        **LOGIN_A,
        "cell_id": cell_id,
        "purpose": purpose,
        "target_sha256": hashlib.sha256(import_id.encode("ascii")).hexdigest(),
    }
    if purpose == "import-recipient":
        claims.update(serving_pod_uid=pod_uid, storage_binding_id=BINDING_ID, registration_id=registration_id)
    return {cloud_origin.ORIGIN_HEADER: _sign(key, claims, "exomem-cloud-origin", 60)}


@pytest.fixture
def registered(monkeypatch):
    monkeypatch.setenv(cloud_origin.SERVING_POD_UID_ENV, POD_UID)
    reply_key = Ed25519PrivateKey.generate()
    registration = ImportReplyRegistration(reply_key, POD_UID, BINDING_ID, REGISTRATION_ID, int(time.time()) + 60)
    services = SimpleNamespace(current=lambda: registration, lifespan=lambda inner: inner)
    monkeypatch.setattr(ServingImportRegistration, "from_env", lambda: services)
    return reply_key


@pytest.mark.skipif(os.name == "nt" or shutil.which("age-keygen") is None, reason="requires the Cloud age-keygen")
def test_only_the_proved_import_returns_its_signed_public_key(vault, monkeypatch, registered):
    import_id = str(uuid.uuid4())
    with _cell_with_keys(monkeypatch, upload_key=False, proof_key=True) as (key, app):
        async def scenario(client):
            route = "/import-recipient"
            params = {"import_id": import_id}
            proved = _proof(key, import_id)
            waiting = await client.get(route, params=params, headers=proved)
            assert waiting.status_code == 404
            assert waiting.json()["code"] == "IMPORT_KEY_NOT_READY"
            assert not (vault.parent / ".import-keys").exists()

            expected = cloud_import_job.prepare(vault.parent, import_id, CELL_ID)
            for wrong in (
                {"authorization": f"Bearer {TOKEN}"},
                _proof(key, str(uuid.uuid4())),
                _proof(key, import_id, purpose="download"),
                _proof(key, import_id, cell_id="aaaaaaaaaaaaaaaa"),
                _proof(key, import_id, pod_uid=str(uuid.uuid4())),
            ):
                refused = await client.get(route, params=params, headers=wrong)
                assert refused.status_code == 401
                assert expected not in refused.text

            response = await client.get(route, params=params, headers=proved)
            assert response.status_code == 200
            assert len(response.content) <= 1024
            reply = jwt.decode(response.json()["signed_recipient"], registered.public_key(),
                               algorithms=["EdDSA"], audience=REPLY_AUDIENCE)
            challenge = jwt.decode(proved[cloud_origin.ORIGIN_HEADER], options={"verify_signature": False})["jti"]
            assert reply["import_id"] == import_id
            assert reply["recipient"] == expected
            assert reply["challenge"] == challenge
            assert reply["registration_id"] == REGISTRATION_ID
            assert reply["storage_binding_id"] == BINDING_ID
            assert reply["serving_pod_uid"] == POD_UID
            assert response.headers["cache-control"] == "no-store"
            assert "AGE-SECRET-KEY" not in response.text

            stale = await client.get(route, params=params,
                                     headers=_proof(key, import_id, registration_id=str(uuid.uuid4())))
            assert stale.status_code == 503
            assert stale.json() == {"code": "IMPORT_REGISTRATION_NOT_READY"}

        _run(app, scenario)


@pytest.mark.skipif(os.name == "nt" or shutil.which("age-keygen") is None, reason="requires the Cloud age-keygen")
def test_recipient_lookup_refuses_a_link_to_another_import_key(vault, monkeypatch, registered):
    import_id = str(uuid.uuid4())
    with _cell_with_keys(monkeypatch, upload_key=False, proof_key=True) as (key, app):
        other_id = str(uuid.uuid4())
        cloud_import_job.prepare(vault.parent, other_id, CELL_ID)
        prepared = vault.parent / ".import-keys"
        (prepared / import_id).symlink_to(prepared / other_id, target_is_directory=True)

        async def scenario(client):
            result = await client.get("/import-recipient", params={"import_id": import_id}, headers=_proof(key, import_id))
            assert result.status_code == 503
            assert result.json() == {"code": "IMPORT_KEY_UNAVAILABLE"}

        _run(app, scenario)


@pytest.mark.skipif(os.name == "nt", reason="requires the Cloud private mount semantics")
def test_a_restarted_serving_process_reopens_the_pod_reply_key(tmp_path):
    path = tmp_path / "identity.der"
    first = _pod_key(path)

    restarted = _pod_key(path)

    assert restarted.public_key().public_bytes_raw() == first.public_key().public_bytes_raw()
    assert path.stat().st_mode & 0o777 == 0o600


def test_registration_waits_for_the_independent_mount_authority():
    executor = "https://executor.example.test"
    worker = BoundWorker("synthetic-cell", "serving", str(uuid.uuid4()), "cell-0", POD_UID)
    target = ImportRegistrationTarget(CELL_ID, BINDING_ID, worker, str(uuid.uuid4()))
    expires = int(time.time()) + 600
    token = jwt.encode({"exp": expires}, "fixture-only-token-accepted-by-fake-api", algorithm="HS256")
    key = Ed25519PrivateKey.generate()
    mount_current = False
    persisted = []

    def token_review(_request):
        return httpx.Response(200, json={"status": {
            "authenticated": True,
            "audiences": [executor],
            "user": {
                "username": "system:serviceaccount:synthetic-cell:serving",
                "uid": worker.service_account_uid,
                "extra": {
                    "authentication.kubernetes.io/pod-name": [worker.pod_name],
                    "authentication.kubernetes.io/pod-uid": [POD_UID],
                },
            },
        }})

    def lookup(pod_uid):
        return target if pod_uid == POD_UID else None

    async def check_mount(candidate):
        assert candidate == target
        if not mount_current:
            raise RegistrationUnavailable
        return mount_current

    async def store(candidate, material):
        persisted.append((candidate, material.expires_at))
        return {"registration_id": REGISTRATION_ID}

    async def scenario():
        nonlocal mount_current
        async with httpx.AsyncClient(
            base_url="https://kubernetes.example.test", transport=httpx.MockTransport(token_review)
        ) as api:
            app = Starlette(routes=[protected_import_registration_route(
                api=api, audience=executor, target_for_pod=lookup,
                mount_is_current=check_mount, store_key=store, concurrency=2,
            )])
            request = registration_request(key, pod_uid=POD_UID, token=token.encode("ascii"))
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx.AsyncClient(base_url=executor, transport=httpx.ASGITransport(app=app)) as client:
                waiting = await client.post(REGISTRATION_PATH, json=request, headers=headers)
                assert waiting.status_code == 503
                assert persisted == []

                mount_current = True
                registered = await client.post(REGISTRATION_PATH, json=request, headers=headers)
                assert registered.status_code == 200
                assert registered.json() == {"registration_id": REGISTRATION_ID}
                assert persisted == [(target, expires)]

    asyncio.run(scenario())


def test_slow_node_cannot_take_all_import_registration_slots():
    executor = "https://executor.example.test"
    slow_node, healthy_node = str(uuid.uuid4()), str(uuid.uuid4())
    targets = [
        ImportRegistrationTarget(
            CELL_ID, BINDING_ID,
            BoundWorker("synthetic-cell", "serving", str(uuid.uuid4()), "cell-0", str(uuid.uuid4())),
            node,
        )
        for node in (slow_node, slow_node, healthy_node)
    ]
    by_pod = {target.worker.pod_uid: target for target in targets}

    async def scenario():
        checking_slow_node = asyncio.Event()
        release_slow_node = asyncio.Event()
        sibling_in_review = asyncio.Event()
        release_sibling_review = asyncio.Event()

        async def token_review(request):
            token = json.loads(request.content)["spec"]["token"]
            pod_uid = jwt.decode(token, options={"verify_signature": False})["pod"]
            worker = by_pod[pod_uid].worker
            if pod_uid == targets[1].worker.pod_uid:
                sibling_in_review.set()
                await release_sibling_review.wait()
            return httpx.Response(200, json={"status": {
                "authenticated": True,
                "audiences": [executor],
                "user": {
                    "username": "system:serviceaccount:synthetic-cell:serving",
                    "uid": worker.service_account_uid,
                    "extra": {
                        "authentication.kubernetes.io/pod-name": [worker.pod_name],
                        "authentication.kubernetes.io/pod-uid": [pod_uid],
                    },
                },
            }})

        async def check_mount(target):
            if target.node_uid == slow_node:
                checking_slow_node.set()
                await release_slow_node.wait()
            return True

        async def store(target, _material):
            return {"pod_uid": target.worker.pod_uid}

        async with httpx.AsyncClient(
            base_url="https://kubernetes.example.test", transport=httpx.MockTransport(token_review)
        ) as api:
            app = Starlette(routes=[protected_import_registration_route(
                api=api, audience=executor, target_for_pod=by_pod.get,
                mount_is_current=check_mount, store_key=store, concurrency=2,
            )])

            async def submit(target, peer):
                pod_uid = target.worker.pod_uid
                token = jwt.encode({"exp": int(time.time()) + 600, "pod": pod_uid},
                                   "fixture-only-token-accepted-by-fake-api", algorithm="HS256")
                body = registration_request(Ed25519PrivateKey.generate(), pod_uid=pod_uid, token=token.encode("ascii"))
                transport = httpx.ASGITransport(app=app, client=(peer, 12345))
                async with httpx.AsyncClient(base_url=executor, transport=transport) as client:
                    return await client.post(REGISTRATION_PATH, json=body, headers={"Authorization": f"Bearer {token}"})

            first = asyncio.create_task(submit(targets[0], "192.0.2.1"))
            sibling = sibling_review = None
            try:
                async with asyncio.timeout(2):
                    await checking_slow_node.wait()
                    same_peer = await submit(targets[2], "192.0.2.1")
                    sibling = asyncio.create_task(submit(targets[1], "192.0.2.2"))
                    sibling_review = asyncio.create_task(sibling_in_review.wait())
                    await asyncio.wait((sibling, sibling_review), return_when=asyncio.FIRST_COMPLETED)
                    other_node = await submit(targets[2], "192.0.2.3")
                assert other_node.status_code == 200
                assert not sibling_in_review.is_set()
                for busy in (same_peer, sibling.result()):
                    assert busy.status_code == 429
                    assert busy.headers["Retry-After"] == "1"
            finally:
                release_slow_node.set()
                release_sibling_review.set()
                if sibling_review is not None:
                    sibling_review.cancel()
                await asyncio.gather(*(task for task in (sibling, sibling_review) if task is not None),
                                     return_exceptions=True)
                assert (await first).status_code == 200
            assert (await submit(targets[1], "192.0.2.2")).status_code == 200

    asyncio.run(scenario())
