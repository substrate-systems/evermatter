"""Self-checks for the tenant lock version 1 conformance vectors."""

from __future__ import annotations

import importlib.util
import json
import re
import unicodedata
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repository_docs

REPO_ROOT = Path(__file__).resolve().parents[1]
GENERATOR_PATH = REPO_ROOT / "scripts" / "tenant_lock_vectors.py"
VECTORS_PATH = REPO_ROOT / "docs" / "contracts" / "tenant-lock-v1-vectors.json"

# The generator imports cryptography, a declared dev dependency. A missing or Argon2id-less build
# must fail this module, because a skip would silently remove the drift check on the vectors.
spec = importlib.util.spec_from_file_location("tenant_lock_vectors", GENERATOR_PATH)
assert spec is not None and spec.loader is not None
tenant_lock_vectors = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tenant_lock_vectors)


def vectors() -> dict:
    return json.loads(VECTORS_PATH.read_text(encoding="utf-8"))


def test_committed_vectors_regenerate_byte_for_byte() -> None:
    assert tenant_lock_vectors.render_json().encode("utf-8") == VECTORS_PATH.read_bytes()


def test_negative_wrap_cases_fail_at_their_named_stage() -> None:
    data = vectors()
    for case in data["wrap_envelopes"]["negative_cases"]:
        assert case["expected_failure_stage"] in {"length", "format_byte", "authentication"}
        with pytest.raises(tenant_lock_vectors.WrapFailure) as raised:
            tenant_lock_vectors.open_wrap(
                bytes.fromhex(case["envelope_hex"]),
                bytes.fromhex(case["wrap_key_hex"]),
                case["purpose"],
                case["cell_id"],
                case["key_version"],
            )
        assert raised.value.stage == case["expected_failure_stage"]


def test_accepted_argon2_rows_are_accepted() -> None:
    for case in vectors()["password"]["accepted_row_cases"]:
        tenant_lock_vectors.validate_argon2_parameters(case["parameters"])
        assert case["must_accept"] is True


def test_refused_argon2_parameters_are_rejected_before_derivation() -> None:
    for case in vectors()["password"]["refused_parameter_cases"]:
        parameters = dict(case["parameters"])
        parameters.pop("version_hex")
        with pytest.raises(ValueError) as raised:
            tenant_lock_vectors.validate_argon2_parameters(parameters)
        assert str(raised.value) == case["reason"]
        assert case["refuse_before_deriving"] is True


def test_upper_bound_password_case_is_accepted_and_reproduced() -> None:
    for case in vectors()["password"]["upper_bound_cases"]:
        tenant_lock_vectors.validate_argon2_parameters(
            {
                "memory_cost_kib": case["memory_cost_kib"],
                "iterations": case["iterations"],
                "lanes": case["lanes"],
                "version": case["version"],
                "salt_length": len(bytes.fromhex(case["salt_hex"])),
                "output_length": case["output_length_bytes"],
            }
        )
        assert case["must_accept"] is True
        normalised = unicodedata.normalize("NFKC", case["input"])
        assert normalised == case["normalised_input"]
        assert normalised.encode("utf-8").hex() == case["normalised_utf8_hex"]
        output = tenant_lock_vectors.argon2id_derive(
            bytes.fromhex(case["normalised_utf8_hex"]),
            case["memory_cost_kib"],
            case["iterations"],
            case["lanes"],
        )
        assert output.hex() == case["argon2id_output_hex"]


def test_refused_prf_output_lengths_are_rejected_before_hkdf() -> None:
    for case in vectors()["prf"]["refused_output_cases"]:
        output = bytes.fromhex(case["output_hex"])
        assert len(output) == case["length_bytes"]
        with pytest.raises(ValueError) as raised:
            tenant_lock_vectors.validate_prf_output(output)
        assert str(raised.value) == case["reason"]
        assert case["refuse_before_hkdf"] is True


def test_wrap_transport_is_unpadded_base64url() -> None:
    transport = vectors()["wrap_envelopes"]["transport"]
    assert (
        tenant_lock_vectors.decode_wrap_transport(transport["unpadded_base64url"]).hex()
        == transport["envelope_hex"]
    )
    for case in transport["refused_cases"]:
        with pytest.raises(ValueError) as raised:
            tenant_lock_vectors.decode_wrap_transport(case["transport"])
        assert str(raised.value) == case["reason"]
        assert case["refuse_before_decoding"] is True


def test_code_normalisation_acceptance_and_refusals() -> None:
    codes = vectors()["codes"]
    for case in codes["accepted_normalisation_cases"]:
        decoded = tenant_lock_vectors.decode_code(case["typed"])
        assert decoded is not None
        assert decoded.hex() == case["decoded_bytes_hex"]
    for case in codes["refused"]:
        assert tenant_lock_vectors.decode_code(case["code"]) is None


def test_password_whitespace_is_not_trimmed() -> None:
    for case in vectors()["password"]["whitespace_cases"]:
        assert case["input"] != case["trimmed_input"]
        assert case["argon2id_output_hex"] != case["trimmed_argon2id_output_hex"]
        assert case["wrap_key_hex"] != case["trimmed_wrap_key_hex"]
        assert case["check_seed_hex"] != case["trimmed_check_seed_hex"]
        assert case["must_differ_from_trimmed"] is True


def test_password_compatibility_case_separates_nfkc_from_nfc() -> None:
    cases = vectors()["password"]["compatibility_cases"]
    assert [case["name"] for case in cases] == ["compatibility_ligature_and_no_break_space"]
    for case in cases:
        nfkc_bytes = unicodedata.normalize("NFKC", case["input"]).encode("utf-8")
        nfc_bytes = unicodedata.normalize("NFC", case["input"]).encode("utf-8")
        assert nfkc_bytes != nfc_bytes
        assert nfkc_bytes.hex() == case["normalised_utf8_hex"]
        assert nfc_bytes.hex() == case["nfc_utf8_hex"]
        assert case["argon2id_output_hex"] != case["nfc_argon2id_output_hex"]
        assert case["must_differ_from_nfc"] is True


def test_published_signin_vector_is_reproduced() -> None:
    signin = vectors()["hkdf"]["signin_code"]
    assert signin["role"] == "purpose_specific_vector"
    assert signin["input_role"] == "real_code_bytes"
    first = signin["vectors"][0]
    assert first["seed_hex"] == "9d5d495692b88275a8a049cb29753a5b1a17448fc7259db70713a056c9f4a659"
    assert (
        first["public_key_hex"]
        == "3d32fae6018856b82e6ab795664037c710b50495d765ce328a13e3e532b2c739"
    )
    assert signin["challenge"]["signature_hex"] == (
        "697ae5a047d2352904ba3e1bd62970b07f79ab13bca98c2948c5fcdb20c072628b"
        "be6d0f048805b887a8877eb2aa8ad3a600afb9212c655deb2240d3123bd809"
    )


def test_vector_wire_shapes() -> None:
    data = vectors()
    assert tenant_lock_vectors.CELL_ID_RE.fullmatch(data["deterministic_inputs"]["cell_id"])
    assert data["prf"]["eval_first_length_bytes"] == 60
    assert len(bytes.fromhex(data["prf"]["eval_first_hex"])) == 60
    for case in data["hkdf"]["cell_bound_cases"]:
        assert case["role"] == "generic_cell_bound_label"
        assert case["input_role"] == "stand_in_key"
    expected_input_roles = {
        "prf_passkey": "real_prf_output",
        "password": "real_argon2id_output",
        "recovery_code": "real_code_bytes",
        "contact_code": "real_code_bytes",
    }
    for purpose, case in data["wrap_envelopes"]["cases"].items():
        assert case["role"] == "purpose_specific_vector"
        assert case["input_role"] == expected_input_roles[purpose]
        assert len(bytes.fromhex(case["envelope_hex"])) == 61
        assert bytes.fromhex(case["envelope_hex"])[0] == 1
        assert bytes.fromhex(case["additional_data_hex"])
    passphrase = data["root_derived_keys"]["content"]["inner_layer_passphrase"]
    assert re.fullmatch(r"[0-9a-f]{64}", passphrase)
    assert not passphrase.endswith("\n")
    for code in data["codes"]["contact"]["file_text"], data["codes"]["recovery"]["file_text"]:
        assert "\r" not in code
        assert code.endswith("\n")
