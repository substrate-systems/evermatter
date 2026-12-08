"""Self-checks for the tenant lock version 1 conformance vectors."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

pytest.importorskip("cryptography", reason="tenant lock vectors need cryptography")
try:
    from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
except ImportError:
    pytest.skip("cryptography build lacks Argon2id", allow_module_level=True)
try:
    Argon2id(salt=bytes(16), length=32, iterations=1, lanes=4, memory_cost=32).derive(b"probe")
except UnsupportedAlgorithm:
    pytest.skip("cryptography OpenSSL lacks Argon2id", allow_module_level=True)

pytestmark = pytest.mark.reads_repository_docs

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATOR_PATH = REPO_ROOT / "scripts" / "tenant_lock_vectors.py"
VECTORS_PATH = REPO_ROOT / "docs" / "contracts" / "tenant-lock-v1-vectors.json"

spec = importlib.util.spec_from_file_location("tenant_lock_vectors", GENERATOR_PATH)
assert spec is not None and spec.loader is not None
tenant_lock_vectors = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tenant_lock_vectors)


def vectors() -> dict:
    return json.loads(VECTORS_PATH.read_text(encoding="utf-8"))


def test_committed_vectors_regenerate_byte_for_byte() -> None:
    assert tenant_lock_vectors.render_json().encode("utf-8") == VECTORS_PATH.read_bytes()


def test_negative_wrap_cases_fail() -> None:
    data = vectors()
    recovery_key = bytes.fromhex(data["codes"]["recovery"]["wrap_key_hex"])
    for case in data["wrap_envelopes"]["negative_cases"]:
        with pytest.raises((InvalidTag, ValueError)):
            tenant_lock_vectors.open_wrap(
                bytes.fromhex(case["envelope_hex"]),
                recovery_key,
                case["purpose"],
                case["cell_id"],
                case["key_version"],
            )


def test_refused_argon2_parameters_are_rejected_before_derivation() -> None:
    for case in vectors()["password"]["refused_parameter_cases"]:
        parameters = dict(case["parameters"])
        parameters.pop("version_hex")
        with pytest.raises(ValueError):
            tenant_lock_vectors.validate_argon2_parameters(parameters)


def test_published_signin_vector_is_reproduced() -> None:
    signin = vectors()["hkdf"]["signin_code"]
    first = signin["vectors"][0]
    assert first["seed_hex"] == "9d5d495692b88275a8a049cb29753a5b1a17448fc7259db70713a056c9f4a659"
    assert first["public_key_hex"] == "3d32fae6018856b82e6ab795664037c710b50495d765ce328a13e3e532b2c739"
    assert signin["challenge"]["signature_hex"] == (
        "697ae5a047d2352904ba3e1bd62970b07f79ab13bca98c2948c5fcdb20c072628b"
        "be6d0f048805b887a8877eb2aa8ad3a600afb9212c655deb2240d3123bd809"
    )


def test_vector_wire_shapes() -> None:
    data = vectors()
    assert re.fullmatch(r"[a-z2-7]{16}", data["deterministic_inputs"]["cell_id"])
    assert data["prf"]["eval_first_length_bytes"] == 60
    assert len(bytes.fromhex(data["prf"]["eval_first_hex"])) == 60
    for case in data["wrap_envelopes"]["cases"].values():
        assert len(bytes.fromhex(case["envelope_hex"])) == 61
        assert bytes.fromhex(case["envelope_hex"])[0] == 1
        assert bytes.fromhex(case["additional_data_hex"])
    passphrase = data["root_derived_keys"]["content"]["inner_layer_passphrase"]
    assert re.fullmatch(r"[0-9a-f]{64}", passphrase)
    assert not passphrase.endswith("\n")
    for code in data["codes"]["contact"]["file_text"], data["codes"]["recovery"]["file_text"]:
        assert "\r" not in code
        assert code.endswith("\n")
