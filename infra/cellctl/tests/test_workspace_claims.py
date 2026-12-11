"""The membership key and the claims switch reach exactly the cells the chart's list selects."""

from __future__ import annotations

import dataclasses

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from cellctl import main, reconcile
from cellctl.manifests import render_statefulset

from .test_artifact_transport import CELL_ID, OTHER_CELL_ID, _digest
from .test_manifests import _spec
from .test_reconcile import _cluster_config

UNLISTED_CELL_ID = "cccccccccccccccc"
CLAIMS_ENV = "EXOMEM_CLOUD_WORKSPACE_CLAIMS"
KEY_ENV = "EXOMEM_CLOUD_MEMBERSHIP_PUBLIC_KEY"


def _public_pem(private_key=None) -> str:
    key = private_key or ed25519.Ed25519PrivateKey.generate()
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")


def _claims(membership_key: str, proof_key: str, cell_ids=(CELL_ID,)) -> reconcile.ClusterConfig:
    return dataclasses.replace(_cluster_config(), workspace_claim_cell_ids=tuple(cell_ids),
                               membership_public_key=membership_key, upload_public_key=proof_key)


def _container_env(spec) -> dict[str, str | None]:
    pod = render_statefulset(spec)["spec"]["template"]["spec"]
    return {entry["name"]: entry.get("value") for entry in pod["containers"][0]["env"]}


def test_a_listed_cell_gets_the_switch_and_the_key_and_every_other_cell_gets_neither() -> None:
    key = _public_pem()
    env = _container_env(_spec(membership_public_key=key))
    assert env[CLAIMS_ENV] == "1"
    assert env[KEY_ENV] == key
    plain = _container_env(_spec())
    assert CLAIMS_ENV not in plain and KEY_ENV not in plain


def test_an_older_image_reads_the_exomem_spelling_and_a_newer_one_the_evermatter_spelling() -> None:
    key = _public_pem()
    old = _container_env(_spec(membership_public_key=key))
    assert {CLAIMS_ENV, KEY_ENV} <= set(old)
    digest = "sha256:" + "1" * 64
    new = _container_env(_spec(membership_public_key=key, image="registry.example/exomem-cell@" + digest,
                               image_releases={digest: "v0.206.0"}))
    assert {"EVERMATTER_CLOUD_WORKSPACE_CLAIMS", "EVERMATTER_CLOUD_MEMBERSHIP_PUBLIC_KEY"} <= set(new)
    assert not {CLAIMS_ENV, KEY_ENV} & set(new)


def test_the_environment_loads_the_list_and_the_key(monkeypatch) -> None:
    key, proof = _public_pem(), _public_pem()
    for name, value in (("CELLCTL_B2_BUCKET_NAME", "bucket"), ("CELLCTL_B2_ENDPOINT", "https://s3.example"),
                        ("CELLCTL_CELL_DATA_BACKUP_BUCKET_NAME", "backup-bucket"),
                        ("CELLCTL_CELL_DATA_STAGING_BUCKET_NAME", "staging-bucket"),
                        ("CELLCTL_CELL_DATA_ENDPOINT", "https://s3.cell-data.example")):
        monkeypatch.setenv(name, value)
    off = main.build_cluster_config()
    assert off.workspace_claim_cell_ids == () and off.membership_public_key == ""
    monkeypatch.setenv("CELLCTL_WORKSPACE_CLAIM_CELL_IDS", f'["{CELL_ID}"]')
    monkeypatch.setenv("CELLCTL_MEMBERSHIP_PUBLIC_KEY", key)
    monkeypatch.setenv("CELLCTL_UPLOAD_PUBLIC_KEY", proof)
    config = main.build_cluster_config()
    assert config.membership_public_key_for_cell(CELL_ID) == key
    assert config.membership_public_key_for_cell(UNLISTED_CELL_ID) == ""


def test_a_listed_cell_without_the_proof_key_or_the_membership_key_is_refused() -> None:
    # Without the proof key the cell would serve every request as the owner.
    with pytest.raises(ValueError, match="workspace claim activation"):
        _claims(_public_pem(), "")
    with pytest.raises(ValueError, match="workspace claim activation"):
        _claims("", _public_pem())


@pytest.mark.parametrize("cell_ids", [("bad",), (CELL_ID, CELL_ID), CELL_ID])
def test_invalid_cell_lists_are_refused(cell_ids) -> None:
    with pytest.raises(ValueError, match="workspace claim activation"):
        _claims(_public_pem(), _public_pem(), cell_ids=cell_ids)


def test_a_malformed_membership_key_is_refused_without_echoing_it() -> None:
    wrong_algorithm = _public_pem(rsa.generate_private_key(public_exponent=65537, key_size=2048))
    for bad in ("not a key", wrong_algorithm):
        with pytest.raises(ValueError, match="Ed25519 public key") as raised:
            _claims(bad, _public_pem())
        assert bad not in str(raised.value)
        with pytest.raises(ValueError, match="Ed25519 public key"):
            _spec(membership_public_key=bad)


def test_listing_a_cell_moves_only_that_cells_digest() -> None:
    proof, key = _public_pem(), _public_pem()
    baseline = _claims(key, proof, cell_ids=())
    listed = _claims(key, proof, cell_ids=(CELL_ID,))
    assert _digest(CELL_ID, listed) != _digest(CELL_ID, baseline)
    for cell_id in (OTHER_CELL_ID, UNLISTED_CELL_ID):
        assert _digest(cell_id, listed) == _digest(cell_id, baseline)
    # An empty list leaves every digest as it was without the key.
    no_key = dataclasses.replace(_cluster_config(), upload_public_key=proof)
    assert _digest(CELL_ID, baseline) == _digest(CELL_ID, no_key)
