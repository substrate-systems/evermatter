"""Use the serving cell's prepared recipient, bound to an exact gateway proof."""

import hashlib
import os
import shutil
import uuid

import pytest
from test_cloud_upload_bridge import CELL_ID, LOGIN_A, TOKEN, _cell_with_keys, _run, _sign

from exomem import cloud_import_job, cloud_origin


def _proof(key, import_id, *, purpose="import-recipient", cell_id=CELL_ID):
    claims = {
        **LOGIN_A,
        "cell_id": cell_id,
        "purpose": purpose,
        "target_sha256": hashlib.sha256(import_id.encode("ascii")).hexdigest(),
    }
    return {cloud_origin.ORIGIN_HEADER: _sign(key, claims, "exomem-cloud-origin", 60)}


@pytest.mark.skipif(os.name == "nt" or shutil.which("age-keygen") is None, reason="requires the Cloud age-keygen")
def test_only_the_proved_import_returns_its_prepared_public_key(vault, monkeypatch):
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
            ):
                refused = await client.get(route, params=params, headers=wrong)
                assert refused.status_code == 401
                assert expected not in refused.text

            response = await client.get(route, params=params, headers=proved)
            assert response.status_code == 200
            assert response.json() == {"import_id": import_id, "recipient": expected}
            assert response.headers["cache-control"] == "no-store"
            assert "AGE-SECRET-KEY" not in response.text

        _run(app, scenario)


@pytest.mark.skipif(os.name == "nt", reason="requires the Cloud filesystem")
def test_recipient_lookup_refuses_a_link_to_another_import_key(vault, monkeypatch):
    import_id = str(uuid.uuid4())
    prepared = vault.parent / ".import-keys"
    other_identity = prepared / str(uuid.uuid4()) / "identity"
    other_identity.parent.mkdir(parents=True)
    other_identity.write_bytes(b"the identity of another import")
    (prepared / import_id).symlink_to(other_identity.parent, target_is_directory=True)

    with _cell_with_keys(monkeypatch, upload_key=False, proof_key=True) as (key, app):
        async def scenario(client):
            result = await client.get("/import-recipient", params={"import_id": import_id}, headers=_proof(key, import_id))
            assert result.status_code == 503
            assert result.json() == {"code": "IMPORT_KEY_UNAVAILABLE"}

        _run(app, scenario)
