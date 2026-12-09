"""Use the serving cell's prepared recipient, bound to an exact gateway proof."""

import asyncio
import hashlib
import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from types import SimpleNamespace

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.applications import Starlette
from test_cloud_upload_bridge import CELL_ID, LOGIN_A, TOKEN, _cell_with_keys, _run, _sign

from evermatter import cloud_import_job, cloud_origin
from evermatter.cloud_import_registration import (
    REGISTRATION_PATH,
    protected_import_registration_route,
    registration_request,
)
from evermatter.cloud_import_reply import (
    REPLY_AUDIENCE,
    ImportReplyRegistration,
    ServingImportRegistration,
    _pod_key,
)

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


EXECUTOR = "https://executor.example.test"
NAMESPACE = f"synthetic-{CELL_ID}"


def _cell_namespaces(cell_id: str) -> tuple[str, ...]:
    return (f"synthetic-{cell_id}",)


@dataclass(frozen=True)
class _Reviewed:
    """What Kubernetes' TokenReview says about the token's Pod."""

    namespace: str = NAMESPACE
    account: str = "exomem-import-serving"
    pod_name: str = "cell-0"
    pod_uid: str = POD_UID


class _UntouchedStore:
    """A store that fails the test when the route reaches the database."""

    def __init__(self):
        self.reads = []

    async def target(self, cell_id):
        self.reads.append(cell_id)
        return None

    async def install(self, *_args, **_kwargs):
        raise AssertionError("an unauthenticated request reached the database")

    renew = install


def _review_reply(reviewed: _Reviewed) -> httpx.Response:
    return httpx.Response(200, json={"status": {
        "authenticated": True,
        "audiences": [EXECUTOR + REGISTRATION_PATH],
        "user": {
            "username": f"system:serviceaccount:{reviewed.namespace}:{reviewed.account}",
            "uid": str(uuid.uuid4()),
            "extra": {
                "authentication.kubernetes.io/pod-name": [reviewed.pod_name],
                "authentication.kubernetes.io/pod-uid": [reviewed.pod_uid],
            },
        },
    }})


def _token() -> str:
    return jwt.encode({"exp": int(time.time()) + 600, "jti": str(uuid.uuid4())},
                      "fixture-only-token-accepted-by-fake-api", algorithm="HS256")


def _route_app(api: httpx.AsyncClient, store, *, concurrency: int = 2) -> Starlette:
    return Starlette(routes=[protected_import_registration_route(
        api=api, audience=EXECUTOR + REGISTRATION_PATH, cell_namespaces=_cell_namespaces, store=store,
        concurrency=concurrency, observe=lambda _outcome, _seconds: None,
    )])


@pytest.mark.parametrize("reviewed, proof_pod_uid, hashed_token", [
    (_Reviewed(), str(uuid.uuid4()), None),
    (_Reviewed(), POD_UID, "another credential"),
    (_Reviewed(account="default"), POD_UID, None),
    (_Reviewed(pod_name="cell-1"), POD_UID, None),
    (_Reviewed(namespace="kube-system"), POD_UID, None),
], ids=["proof for another Pod", "token hash mismatch", "wrong service account", "wrong Pod name",
        "not a cell namespace"])
def test_a_registration_is_refused_before_it_reaches_the_database_unless_kubernetes_authenticates_the_serving_pod(
    reviewed, proof_pod_uid, hashed_token,
):
    """Defect: the route trusts the Pod's own claims, or another workload's token, and reads or writes the cell row
    for a caller that Kubernetes did not authenticate as the cell's serving Pod."""
    token = _token()
    store = _UntouchedStore()
    body = registration_request(Ed25519PrivateKey.generate(), pod_uid=proof_pod_uid,
                                token=(hashed_token or token).encode("ascii"))

    async def scenario():
        async with httpx.AsyncClient(
            base_url="https://kubernetes.example.test", transport=httpx.MockTransport(lambda _request: _review_reply(reviewed)),
        ) as api:
            transport = httpx.ASGITransport(app=_route_app(api, store), client=("192.0.2.1", 12345))
            async with httpx.AsyncClient(base_url=EXECUTOR, transport=transport) as client:
                return await client.post(REGISTRATION_PATH, json=body, headers={"Authorization": f"Bearer {token}"})

    response = asyncio.run(scenario())

    assert response.status_code == 401
    assert response.json() == {"code": "IMPORT_REGISTRATION_REFUSED"}
    assert store.reads == []


def test_one_pod_cannot_take_all_registration_slots():
    """Defect: one serving Pod that retries in a loop, or a few that hang, take every registration slot, so the
    other cells' Pods get no answer and their recipients lapse."""
    store = _UntouchedStore()

    async def scenario():
        in_review = {}
        release = asyncio.Event()

        async def token_review(request):
            peer = jwt.decode(json.loads(request.content)["spec"]["token"], options={"verify_signature": False})["peer"]
            in_review.setdefault(peer, asyncio.Event()).set()
            await release.wait()
            return _review_reply(_Reviewed())

        async with httpx.AsyncClient(
            base_url="https://kubernetes.example.test", transport=httpx.MockTransport(token_review),
        ) as api:
            app = _route_app(api, store)

            async def submit(peer):
                token = jwt.encode({"exp": int(time.time()) + 600, "peer": peer},
                                   "fixture-only-token-accepted-by-fake-api", algorithm="HS256")
                body = registration_request(Ed25519PrivateKey.generate(), pod_uid=POD_UID, token=token.encode("ascii"))
                transport = httpx.ASGITransport(app=app, client=(peer, 12345))
                async with httpx.AsyncClient(base_url=EXECUTOR, transport=transport) as client:
                    return await client.post(REGISTRATION_PATH, json=body, headers={"Authorization": f"Bearer {token}"})

            held = [asyncio.create_task(submit("192.0.2.1"))]
            try:
                async with asyncio.timeout(2):
                    await in_review.setdefault("192.0.2.1", asyncio.Event()).wait()
                    same_peer = await submit("192.0.2.1")
                    held.append(asyncio.create_task(submit("192.0.2.2")))
                    await in_review.setdefault("192.0.2.2", asyncio.Event()).wait()
                    every_slot_taken = await submit("192.0.2.3")
                release.set()
                answered = await asyncio.gather(*held)
            finally:
                release.set()
                await asyncio.gather(*held, return_exceptions=True)
            for busy in (same_peer, every_slot_taken):
                assert busy.status_code == 429
                assert busy.headers["Retry-After"] == "1"
            # Both held requests passed authentication and reached the database, which holds no binding yet.
            assert [r.status_code for r in answered] == [503, 503]

    asyncio.run(scenario())
