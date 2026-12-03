"""Use the serving cell's prepared recipient, bound to an exact gateway proof."""

import hashlib
import os
import shutil
import time
import uuid
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_cloud_upload_bridge import CELL_ID, LOGIN_A, TOKEN, _cell_with_keys, _run, _sign

from exomem import cloud_import_job, cloud_origin
from exomem.cloud_import_reply import (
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
