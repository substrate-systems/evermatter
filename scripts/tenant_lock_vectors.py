#!/usr/bin/env python
"""Generate the tenant lock version 1 conformance vectors."""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
import sys
import unicodedata
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

REPO_ROOT = Path(__file__).resolve().parents[1]
# The cell id format comes from the key custodian package in the same tree, never from a copy.
sys.path.insert(0, str(REPO_ROOT / "infra" / "key-custodian" / "src"))

from keycustodian.cells import CELL_ID_RE  # noqa: E402

OUTPUT_PATH = REPO_ROOT / "docs" / "contracts" / "tenant-lock-v1-vectors.json"

CELL_ID = "abcdefghijklmnop"
NEGATIVE_CELL_ID = "bcdefghijklmnopq"
ACCOUNT_ID = "00000000-0000-4000-8000-000000000001"
ACCOUNT_ID_2 = "00000000-0000-4000-8000-000000000002"
ROOT_KEY_VERSION = 1
CODE_KEY_VERSION = 1
FORMAT_BYTE = 1

ROOT_KEY = bytes(range(0x20, 0x40))
PRF_OUTPUT = bytes(range(0x40, 0x60))
PRF_SALT = bytes(range(0xE0, 0x100))
ARGON2_SALT = bytes(range(0x60, 0x70))
# The version 1 enrolment parameters, defined once for every password derivation below.
ARGON2_MEMORY_KIB = 65536
ARGON2_ITERATIONS = 3
ARGON2_LANES = 4
# The accepted Argon2id bounds (inclusive), defined once: the validator, the refusal reasons and the
# upper-bound case below all read them, so a changed bound cannot leave a stale copy.
ARGON2_BOUNDS = {
    "memory_cost_kib": (65536, 262144),
    "iterations": (3, 8),
    "lanes": (4, 8),
}
# The upper end of the accepted bounds: a client that treats a bound as exclusive fails this case.
ARGON2_UPPER_BOUND = {name: high for name, (_, high) in ARGON2_BOUNDS.items()}
ARGON2_MEMORY_REASON = "memory_cost_kib must be from {} to {} KiB".format(
    *ARGON2_BOUNDS["memory_cost_kib"]
)
ARGON2_ITERATIONS_REASON = "iterations must be from {} to {}".format(*ARGON2_BOUNDS["iterations"])
ARGON2_LANES_REASON = "lanes must be from {} to {}".format(*ARGON2_BOUNDS["lanes"])
PASSWORD_CHALLENGE = bytes(range(0xC0, 0xE0))
SIGNIN_CHALLENGE = bytes(range(0xA0, 0xC0))
RECOVERY_CODE_BYTES = bytes(range(0x00, 0x10))
CONTACT_CODE_BYTES = bytes(range(0x10, 0x20))

RECOVERY_NONCE = bytes(range(0x70, 0x7C))
PRF_NONCE = bytes(range(0x80, 0x8C))
PASSWORD_NONCE = bytes(range(0x90, 0x9C))
CONTACT_NONCE = bytes(range(0xD0, 0xDC))

CELL_LABELS = [
    "evermatter/lock/v1/wrap/prf",
    "evermatter/lock/v1/wrap/password",
    "evermatter/lock/v1/check/password",
    "evermatter/lock/v1/wrap/code",
    "evermatter/lock/v1/ceremony",
    "evermatter/lock/v1/escrow",
    "evermatter/lock/v1/kcv",
    "evermatter/lock/v1/content/inner-layer",
    "evermatter/lock/v1/content/media-bundle",
]
SIGNIN_CODE_LABEL = "evermatter/lock/v1/signin/code"
SIGNIN_CHALLENGE_LABEL = "evermatter/signin/v1/code-challenge"
PRF_EVAL_LABEL = "evermatter/lock/v1/prf-eval"
WRAP_AAD_LABEL = "evermatter/lock/v1/wrap-aad"
PASSWORD_CHECK_LABEL = "evermatter/lock/v1/password-check"

BASE32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
BECH32_ALPHABET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"

PUBLISHED_SIGNIN_VECTORS = {
    ("00000000-0000-4000-8000-000000000001", 1): (
        "9d5d495692b88275a8a049cb29753a5b1a17448fc7259db70713a056c9f4a659",
        "3d32fae6018856b82e6ab795664037c710b50495d765ce328a13e3e532b2c739",
    ),
    ("00000000-0000-4000-8000-000000000001", 2): (
        None,
        "b4a60f5e6a6d33b645439278e3bba00e71a0cb949e8e4b62f4c86e9e98c66d99",
    ),
    ("00000000-0000-4000-8000-000000000002", 1): (
        None,
        "4e0dd5b581804bf175059225495ea16899b0c2b5cd763fc4338a1dee9ac1d62d",
    ),
}
PUBLISHED_SIGNIN_SIGNATURE = (
    "697ae5a047d2352904ba3e1bd62970b07f79ab13bca98c2948c5fcdb20c072628b"
    "be6d0f048805b887a8877eb2aa8ad3a600afb9212c655deb2240d3123bd809"
)


def assert_fixed_inputs() -> None:
    if not CELL_ID_RE.fullmatch(CELL_ID):
        raise ValueError(f"the vector cell ID does not match {CELL_ID_RE.pattern}")
    for value in (ROOT_KEY, PRF_OUTPUT, PRF_SALT, PASSWORD_CHALLENGE, SIGNIN_CHALLENGE):
        if len(value) != 32:
            raise ValueError("a fixed 32-byte input has the wrong length")
    if len(ARGON2_SALT) != 16:
        raise ValueError("the Argon2 salt must be 16 bytes")


def uuid_bytes(value: str) -> bytes:
    compact = value.replace("-", "")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", compact):
        raise ValueError("account ID must be a UUID")
    return bytes.fromhex(compact)


def hkdf_sha256(ikm: bytes, info: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=bytes(32),
        info=info,
    ).derive(ikm)


def cell_info(label: str, cell_id: str, version: int) -> bytes:
    return label.encode("utf-8") + b"\x00" + cell_id.encode("ascii") + version.to_bytes(4, "big")


def derive_cell_key(ikm: bytes, label: str, cell_id: str = CELL_ID, version: int = 1) -> bytes:
    return hkdf_sha256(ikm, cell_info(label, cell_id, version))


def signin_info(account_id: str, version: int) -> bytes:
    return (
        SIGNIN_CODE_LABEL.encode("ascii")
        + b"\x00"
        + uuid_bytes(account_id)
        + version.to_bytes(4, "big")
    )


def ed25519_public_key(seed: bytes) -> bytes:
    return (
        Ed25519PrivateKey.from_private_bytes(seed)
        .public_key()
        .public_bytes(
            encoding=Encoding.Raw,
            format=PublicFormat.Raw,
        )
    )


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    return Ed25519PrivateKey.from_private_bytes(seed).sign(message)


def decode_code(typed: str) -> bytes | None:
    normal = ""
    for character in typed:
        if character in {" ", "\t", "\n", "\r", "-"}:
            continue
        normal += chr(ord(character) - 32) if "a" <= character <= "z" else character
    if len(normal) != 26:
        return None
    out = bytearray()
    buffer = 0
    bits = 0
    for character in normal:
        value = BASE32_ALPHABET.find(character)
        if value < 0:
            return None
        buffer = (buffer << 5) | value
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append((buffer >> bits) & 0xFF)
        buffer &= (1 << bits) - 1
    if buffer != 0 or len(out) != 16:
        return None
    return bytes(out)


def encode_code(raw: bytes) -> str:
    if len(raw) != 16:
        raise ValueError("a code is 16 bytes")
    buffer = 0
    bits = 0
    text = ""
    for byte in raw:
        buffer = (buffer << 8) | byte
        bits += 8
        while bits >= 5:
            bits -= 5
            text += BASE32_ALPHABET[(buffer >> bits) & 31]
        buffer &= (1 << bits) - 1
    text += BASE32_ALPHABET[(buffer << (5 - bits)) & 31]
    return "-".join(text[index : index + 4] for index in range(0, len(text), 4))


def bech32_polymod(values: list[int]) -> int:
    generators = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    check = 1
    for value in values:
        top = check >> 25
        check = ((check & 0x1FFFFFF) << 5) ^ value
        for index, generator in enumerate(generators):
            if (top >> index) & 1:
                check ^= generator
    return check


def bech32_hrp_expand(hrp: str) -> list[int]:
    return (
        [ord(character) >> 5 for character in hrp]
        + [0]
        + [ord(character) & 31 for character in hrp]
    )


def convert_bits(data: bytes, from_bits: int, to_bits: int) -> list[int]:
    accumulator = 0
    bits = 0
    result = []
    mask = (1 << to_bits) - 1
    for byte in data:
        accumulator = (accumulator << from_bits) | byte
        bits += from_bits
        while bits >= to_bits:
            bits -= to_bits
            result.append((accumulator >> bits) & mask)
    if bits:
        result.append((accumulator << (to_bits - bits)) & mask)
    return result


def bech32_encode(hrp: str, data: list[int]) -> str:
    polymod = bech32_polymod(bech32_hrp_expand(hrp) + data + [0] * 6) ^ 1
    checksum = [(polymod >> (5 * (5 - index))) & 31 for index in range(6)]
    return hrp + "1" + "".join(BECH32_ALPHABET[value] for value in data + checksum)


def age_encodings(scalar: bytes) -> tuple[str, str, bytes]:
    private = X25519PrivateKey.from_private_bytes(scalar)
    public = private.public_key().public_bytes(encoding=Encoding.Raw, format=PublicFormat.Raw)
    identity = bech32_encode("age-secret-key-", convert_bits(scalar, 8, 5)).upper()
    recipient = bech32_encode("age", convert_bits(public, 8, 5))
    return identity, recipient, public


def wrap_aad(purpose: str, cell_id: str = CELL_ID, version: int = ROOT_KEY_VERSION) -> bytes:
    return (
        WRAP_AAD_LABEL.encode("utf-8")
        + b"\x00"
        + bytes([FORMAT_BYTE])
        + purpose.encode("ascii")
        + b"\x00"
        + cell_id.encode("ascii")
        + version.to_bytes(4, "big")
    )


def seal_wrap(wrap_key: bytes, nonce: bytes, purpose: str) -> bytes:
    encrypted = AESGCM(wrap_key).encrypt(nonce, ROOT_KEY, wrap_aad(purpose))
    return bytes([FORMAT_BYTE]) + nonce + encrypted


class WrapFailure(ValueError):
    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


def open_wrap(envelope: bytes, wrap_key: bytes, purpose: str, cell_id: str, version: int) -> bytes:
    if len(envelope) != 61:
        raise WrapFailure("length", "wrap envelope must be 61 bytes")
    if envelope[0] != FORMAT_BYTE:
        raise WrapFailure("format_byte", "wrap envelope format byte must be 01")
    nonce = envelope[1:13]
    try:
        return AESGCM(wrap_key).decrypt(nonce, envelope[13:], wrap_aad(purpose, cell_id, version))
    except InvalidTag as error:
        raise WrapFailure("authentication", "wrap envelope authentication failed") from error


def encode_wrap_transport(envelope: bytes) -> str:
    return base64.urlsafe_b64encode(envelope).decode("ascii").rstrip("=")


def decode_wrap_transport(transport: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", transport):
        raise ValueError("wrap transport must be unpadded base64url")
    if len(transport) % 4 == 1:
        raise ValueError("wrap transport has an invalid base64url length")
    padding = "=" * (-len(transport) % 4)
    try:
        return base64.urlsafe_b64decode(transport + padding)
    except (binascii.Error, ValueError) as error:
        raise ValueError("wrap transport must be valid base64url") from error


def validate_prf_output(output: bytes) -> None:
    if len(output) != 32:
        raise ValueError("PRF output must be 32 bytes")


# A case override that leaves its key out of the case, to model a row with a missing field.
ABSENT_FIELD = object()
# The stored cost fields, taken from the bounds table so the two cannot drift. Version 1 fixes version
# 0x13 and the 32-byte output, so a row may omit them; one that carries them must hold them.
ARGON2_ROW_FIELDS = tuple(ARGON2_BOUNDS)


def validate_argon2_parameters(parameters: dict[str, object]) -> None:
    # A tampered row controls its shape as well as its values, so a missing or fractional field is
    # a refusal like an out-of-bound one, never a KeyError or a silent float comparison.
    for name in ARGON2_ROW_FIELDS:
        value = parameters.get(name)
        # A JavaScript parser reads 65536.0 as 65536, so an integral float is a whole number here too.
        is_whole = isinstance(value, int) or (isinstance(value, float) and value.is_integer())
        if isinstance(value, bool) or not is_whole:
            raise ValueError(f"{name} must be present as a whole number")
    memory = parameters["memory_cost_kib"]
    iterations = parameters["iterations"]
    lanes = parameters["lanes"]
    version = parameters.get("version", 0x13)
    salt_length = parameters.get("salt_length")
    output_length = parameters.get("output_length", 32)
    if not ARGON2_BOUNDS["memory_cost_kib"][0] <= memory <= ARGON2_BOUNDS["memory_cost_kib"][1]:
        raise ValueError(ARGON2_MEMORY_REASON)
    if not ARGON2_BOUNDS["iterations"][0] <= iterations <= ARGON2_BOUNDS["iterations"][1]:
        raise ValueError(ARGON2_ITERATIONS_REASON)
    if not ARGON2_BOUNDS["lanes"][0] <= lanes <= ARGON2_BOUNDS["lanes"][1]:
        raise ValueError(ARGON2_LANES_REASON)
    if version != 0x13:
        raise ValueError("version must be 0x13")
    if salt_length != 16:
        raise ValueError("salt length must be 16 bytes")
    if output_length != 32:
        raise ValueError("output length must be 32 bytes")


def argon2id_derive(
    password_bytes: bytes,
    memory_cost_kib: int = ARGON2_MEMORY_KIB,
    iterations: int = ARGON2_ITERATIONS,
    lanes: int = ARGON2_LANES,
) -> bytes:
    return Argon2id(
        salt=ARGON2_SALT,
        length=32,
        iterations=iterations,
        lanes=lanes,
        memory_cost=memory_cost_kib,
        ad=None,
        secret=None,
    ).derive(password_bytes)


def derive_password(password: str) -> tuple[bytes, str]:
    normalised = unicodedata.normalize("NFKC", password)
    return argon2id_derive(normalised.encode("utf-8")), normalised


def signin_vector(account_id: str, version: int) -> dict[str, object]:
    seed = hkdf_sha256(RECOVERY_CODE_BYTES, signin_info(account_id, version))
    public_key = ed25519_public_key(seed)
    expected_seed, expected_public = PUBLISHED_SIGNIN_VECTORS[(account_id, version)]
    if expected_seed is not None and seed.hex() != expected_seed:
        raise ValueError("the published sign-in seed vector does not reproduce")
    if public_key.hex() != expected_public:
        raise ValueError("the published sign-in public-key vector does not reproduce")
    return {
        "account_id": account_id,
        "code_key_version": version,
        "info_hex": signin_info(account_id, version).hex(),
        "seed_hex": seed.hex(),
        "public_key_hex": public_key.hex(),
    }


def signin_challenge_message(account_id: str, version: int, challenge: bytes) -> bytes:
    return (
        SIGNIN_CHALLENGE_LABEL.encode("ascii")
        + b"\x00"
        + uuid_bytes(account_id)
        + version.to_bytes(4, "big")
        + challenge
    )


def render_vectors() -> dict[str, object]:
    assert_fixed_inputs()

    hkdf_cases = []
    for label in CELL_LABELS:
        info = cell_info(label, CELL_ID, ROOT_KEY_VERSION)
        hkdf_cases.append(
            {
                "label": label,
                "role": "generic_cell_bound_label",
                "input_role": "stand_in_key",
                "info_hex": info.hex(),
                "output_hex": hkdf_sha256(ROOT_KEY, info).hex(),
            }
        )

    recovery_code = encode_code(RECOVERY_CODE_BYTES)
    contact_code = encode_code(CONTACT_CODE_BYTES)
    if recovery_code != "AAAQ-EAYE-AUDA-OCAJ-BIFQ-YDIO-B4":
        raise ValueError("the fixed recovery code encoding changed")
    if decode_code(" aaaq-eaye-auda-ocaj-bifq-ydio-b4 ") != RECOVERY_CODE_BYTES:
        raise ValueError("typed-code normalisation does not reproduce the published vector")
    if decode_code(contact_code) != CONTACT_CODE_BYTES:
        raise ValueError("the fixed contact code does not decode to its bytes")

    ungrouped_recovery_code = recovery_code.replace("-", "")
    accepted_code_cases = [
        {"name": "hyphen_grouping", "typed": recovery_code},
        {
            "name": "space_separator",
            "typed": ungrouped_recovery_code[:4] + " " + ungrouped_recovery_code[4:],
        },
        {
            "name": "tab_separator",
            "typed": ungrouped_recovery_code[:4] + "\t" + ungrouped_recovery_code[4:],
        },
        {
            "name": "line_feed_separator",
            "typed": ungrouped_recovery_code[:4] + "\n" + ungrouped_recovery_code[4:],
        },
        {
            "name": "carriage_return_separator",
            "typed": ungrouped_recovery_code[:4] + "\r" + ungrouped_recovery_code[4:],
        },
        {"name": "ascii_lowercase", "typed": ungrouped_recovery_code.lower()},
        {
            "name": "mixed_separators_and_case",
            "typed": " aaaq\teaye\nauda\rocaj-bifq ydio-b4 ",
        },
    ]
    for case in accepted_code_cases:
        if decode_code(case["typed"]) != RECOVERY_CODE_BYTES:
            raise ValueError(f"accepted code case {case['name']} did not decode")
        case["normalised_characters"] = ungrouped_recovery_code
        case["decoded_bytes_hex"] = RECOVERY_CODE_BYTES.hex()

    signin_vectors = [
        signin_vector(ACCOUNT_ID, 1),
        signin_vector(ACCOUNT_ID, 2),
        signin_vector(ACCOUNT_ID_2, 1),
    ]
    signin_seed = bytes.fromhex(signin_vectors[0]["seed_hex"])
    signin_message = signin_challenge_message(ACCOUNT_ID, CODE_KEY_VERSION, SIGNIN_CHALLENGE)
    signin_signature = ed25519_sign(signin_seed, signin_message)
    if signin_signature.hex() != PUBLISHED_SIGNIN_SIGNATURE:
        raise ValueError("the published sign-in signature vector does not reproduce")

    prf_eval_first = PRF_EVAL_LABEL.encode("utf-8") + b"\x00" + PRF_SALT
    if len(prf_eval_first) != 60:
        raise ValueError("PRF eval.first must be 60 bytes")
    validate_prf_output(PRF_OUTPUT)
    prf_refused_output_cases = []
    for name, output in [
        ("thirty_one_bytes", PRF_OUTPUT[:31]),
        ("thirty_three_bytes", PRF_OUTPUT + b"\x00"),
        ("empty", b""),
    ]:
        try:
            validate_prf_output(output)
        except ValueError as error:
            reason = str(error)
        else:
            raise ValueError(f"PRF output case {name} was accepted")
        prf_refused_output_cases.append(
            {
                "name": name,
                "output_hex": output.hex(),
                "length_bytes": len(output),
                "refuse_before_hkdf": True,
                "reason": reason,
            }
        )

    password_composed = "neutral-test-passphrase-é"
    password_decomposed = "neutral-test-passphrase-e\u0301"
    password_output, normalised_password = derive_password(password_composed)
    if derive_password(password_decomposed)[0] != password_output:
        raise ValueError("the composed and decomposed password pair diverged")

    password_wrap_key = derive_cell_key(password_output, "evermatter/lock/v1/wrap/password")
    password_check_seed = derive_cell_key(password_output, "evermatter/lock/v1/check/password")
    password_check_public = ed25519_public_key(password_check_seed)
    password_check_message = (
        PASSWORD_CHECK_LABEL.encode("utf-8")
        + b"\x00"
        + PASSWORD_CHALLENGE
        + CELL_ID.encode("ascii")
        + b"password_unlock"
    )
    password_signature = ed25519_sign(password_check_seed, password_check_message)

    password_whitespace_specs = [
        ("leading_space", " " + password_composed),
        ("trailing_tab", password_composed + "\t"),
        ("leading_and_trailing_whitespace", "\t" + password_composed + " "),
    ]
    password_whitespace_cases = []
    for name, typed_password in password_whitespace_specs:
        whitespace_output, whitespace_normalised = derive_password(typed_password)
        whitespace_wrap_key = derive_cell_key(whitespace_output, "evermatter/lock/v1/wrap/password")
        whitespace_check_seed = derive_cell_key(
            whitespace_output, "evermatter/lock/v1/check/password"
        )
        if (
            whitespace_output == password_output
            or whitespace_wrap_key == password_wrap_key
            or whitespace_check_seed == password_check_seed
        ):
            raise ValueError(f"password whitespace case {name} matched the trimmed password")
        password_whitespace_cases.append(
            {
                "name": name,
                "input": typed_password,
                "trimmed_input": password_composed,
                "normalised_input": whitespace_normalised,
                "normalised_utf8_hex": whitespace_normalised.encode("utf-8").hex(),
                "argon2id_output_hex": whitespace_output.hex(),
                "wrap_key_hex": whitespace_wrap_key.hex(),
                "check_seed_hex": whitespace_check_seed.hex(),
                "check_public_key_hex": ed25519_public_key(whitespace_check_seed).hex(),
                "trimmed_argon2id_output_hex": password_output.hex(),
                "trimmed_wrap_key_hex": password_wrap_key.hex(),
                "trimmed_check_seed_hex": password_check_seed.hex(),
                "must_differ_from_trimmed": True,
            }
        )

    # NFC and NFKC agree on every input above, so this case is what proves a client applies NFKC.
    compatibility_name = "compatibility_ligature_and_no_break_space"
    compatibility_input = "neutral-test-\ufb01nal\u00a0phrase"
    compatibility_output, compatibility_normalised = derive_password(compatibility_input)
    compatibility_nfc = unicodedata.normalize("NFC", compatibility_input)
    if compatibility_nfc.encode("utf-8") == compatibility_normalised.encode("utf-8"):
        raise ValueError("the compatibility password case no longer separates NFC from NFKC")
    compatibility_nfc_output = argon2id_derive(compatibility_nfc.encode("utf-8"))
    if compatibility_nfc_output == compatibility_output:
        raise ValueError("the compatibility password case derives the same key under NFC")
    compatibility_wrap_key = derive_cell_key(
        compatibility_output, "evermatter/lock/v1/wrap/password"
    )
    compatibility_check_seed = derive_cell_key(
        compatibility_output, "evermatter/lock/v1/check/password"
    )
    upper_bound_output = argon2id_derive(
        normalised_password.encode("utf-8"),
        ARGON2_UPPER_BOUND["memory_cost_kib"],
        ARGON2_UPPER_BOUND["iterations"],
        ARGON2_UPPER_BOUND["lanes"],
    )
    upper_bound_parameters = {
        "memory_cost_kib": ARGON2_UPPER_BOUND["memory_cost_kib"],
        "iterations": ARGON2_UPPER_BOUND["iterations"],
        "lanes": ARGON2_UPPER_BOUND["lanes"],
        "version": 0x13,
        "salt_length": 16,
        "output_length": 32,
    }
    validate_argon2_parameters(upper_bound_parameters)
    upper_bound_wrap_key = derive_cell_key(upper_bound_output, "evermatter/lock/v1/wrap/password")
    upper_bound_check_seed = derive_cell_key(
        upper_bound_output, "evermatter/lock/v1/check/password"
    )
    password_upper_bound_cases = [
        {
            "name": "upper_bound_m{memory_cost_kib}_t{iterations}_p{lanes}".format(
                **ARGON2_UPPER_BOUND
            ),
            "input": password_composed,
            "normalised_input": normalised_password,
            "normalised_utf8_hex": normalised_password.encode("utf-8").hex(),
            "salt_hex": ARGON2_SALT.hex(),
            "memory_cost_kib": upper_bound_parameters["memory_cost_kib"],
            "iterations": upper_bound_parameters["iterations"],
            "lanes": upper_bound_parameters["lanes"],
            "version": 0x13,
            "version_hex": "13",
            "output_length_bytes": 32,
            "must_accept": True,
            "argon2id_output_hex": upper_bound_output.hex(),
            "wrap_key_hex": upper_bound_wrap_key.hex(),
            "check_seed_hex": upper_bound_check_seed.hex(),
            "check_public_key_hex": ed25519_public_key(upper_bound_check_seed).hex(),
        }
    ]
    password_compatibility_cases = [
        {
            "name": compatibility_name,
            "input": compatibility_input,
            "nfc_input": compatibility_nfc,
            "nfc_utf8_hex": compatibility_nfc.encode("utf-8").hex(),
            "normalised_input": compatibility_normalised,
            "normalised_utf8_hex": compatibility_normalised.encode("utf-8").hex(),
            "argon2id_output_hex": compatibility_output.hex(),
            "nfc_argon2id_output_hex": compatibility_nfc_output.hex(),
            "wrap_key_hex": compatibility_wrap_key.hex(),
            "check_seed_hex": compatibility_check_seed.hex(),
            "check_public_key_hex": ed25519_public_key(compatibility_check_seed).hex(),
            "must_differ_from_nfc": True,
        }
    ]

    prf_wrap_key = derive_cell_key(PRF_OUTPUT, "evermatter/lock/v1/wrap/prf")
    recovery_wrap_key = derive_cell_key(RECOVERY_CODE_BYTES, "evermatter/lock/v1/wrap/code")
    contact_wrap_key = derive_cell_key(CONTACT_CODE_BYTES, "evermatter/lock/v1/wrap/code")

    wrap_inputs = {
        "prf_passkey": {
            "role": "purpose_specific_vector",
            "input_role": "real_prf_output",
            "key_source": "prf_output",
            "key_input_hex": PRF_OUTPUT.hex(),
            "wrap_label": "evermatter/lock/v1/wrap/prf",
            "wrap_key_hex": prf_wrap_key.hex(),
            "nonce_hex": PRF_NONCE.hex(),
        },
        "password": {
            "role": "purpose_specific_vector",
            "input_role": "real_argon2id_output",
            "key_source": "argon2id_output",
            "key_input_hex": password_output.hex(),
            "wrap_label": "evermatter/lock/v1/wrap/password",
            "wrap_key_hex": password_wrap_key.hex(),
            "nonce_hex": PASSWORD_NONCE.hex(),
        },
        "recovery_code": {
            "role": "purpose_specific_vector",
            "input_role": "real_code_bytes",
            "key_source": "decoded_recovery_code",
            "key_input_hex": RECOVERY_CODE_BYTES.hex(),
            "wrap_label": "evermatter/lock/v1/wrap/code",
            "wrap_key_hex": recovery_wrap_key.hex(),
            "nonce_hex": RECOVERY_NONCE.hex(),
        },
        "contact_code": {
            "role": "purpose_specific_vector",
            "input_role": "real_code_bytes",
            "key_source": "decoded_contact_code",
            "key_input_hex": CONTACT_CODE_BYTES.hex(),
            "wrap_label": "evermatter/lock/v1/wrap/code",
            "wrap_key_hex": contact_wrap_key.hex(),
            "nonce_hex": CONTACT_NONCE.hex(),
        },
    }
    keys = {
        "prf_passkey": prf_wrap_key,
        "password": password_wrap_key,
        "recovery_code": recovery_wrap_key,
        "contact_code": contact_wrap_key,
    }
    nonces = {
        "prf_passkey": PRF_NONCE,
        "password": PASSWORD_NONCE,
        "recovery_code": RECOVERY_NONCE,
        "contact_code": CONTACT_NONCE,
    }
    envelopes = {}
    for purpose, item in wrap_inputs.items():
        envelope = seal_wrap(keys[purpose], nonces[purpose], purpose)
        item["additional_data_hex"] = wrap_aad(purpose).hex()
        item["ciphertext_hex"] = envelope[13:45].hex()
        item["tag_hex"] = envelope[45:].hex()
        item["envelope_hex"] = envelope.hex()
        envelopes[purpose] = envelope
        if open_wrap(envelope, keys[purpose], purpose, CELL_ID, ROOT_KEY_VERSION) != ROOT_KEY:
            raise ValueError(f"the {purpose} wrap did not round-trip")

    recovery_transport = encode_wrap_transport(envelopes["recovery_code"])
    padded_recovery_transport = base64.urlsafe_b64encode(envelopes["recovery_code"]).decode("ascii")
    if decode_wrap_transport(recovery_transport) != envelopes["recovery_code"]:
        raise ValueError("the unpadded wrap transport did not round-trip")
    try:
        decode_wrap_transport(padded_recovery_transport)
    except ValueError as error:
        padded_transport_reason = str(error)
    else:
        raise ValueError("the padded wrap transport was accepted")
    wrap_transport = {
        "purpose": "recovery_code",
        "encoding": "unpadded base64url of the 61 envelope bytes",
        "envelope_hex": envelopes["recovery_code"].hex(),
        "unpadded_base64url": recovery_transport,
        "refused_cases": [
            {
                "name": "padded_base64url",
                "transport": padded_recovery_transport,
                "refuse_before_decoding": True,
                "reason": padded_transport_reason,
            }
        ],
    }

    negative_cases = []
    negative_specs = [
        (
            "wrong_cell_id",
            envelopes["recovery_code"],
            "recovery_code",
            NEGATIVE_CELL_ID,
            ROOT_KEY_VERSION,
            "authentication",
        ),
        (
            "wrong_purpose",
            envelopes["recovery_code"],
            "contact_code",
            CELL_ID,
            ROOT_KEY_VERSION,
            "authentication",
        ),
        (
            "wrong_version",
            envelopes["recovery_code"],
            "recovery_code",
            CELL_ID,
            2,
            "authentication",
        ),
        (
            "flipped_format_byte",
            bytes([envelopes["recovery_code"][0] ^ 0x80]) + envelopes["recovery_code"][1:],
            "recovery_code",
            CELL_ID,
            ROOT_KEY_VERSION,
            "format_byte",
        ),
        (
            "wrong_length",
            envelopes["recovery_code"][:-1],
            "recovery_code",
            CELL_ID,
            ROOT_KEY_VERSION,
            "length",
        ),
    ]
    for name, envelope, purpose, cell_id, version, expected_stage in negative_specs:
        try:
            open_wrap(envelope, recovery_wrap_key, purpose, cell_id, version)
        except WrapFailure as error:
            if error.stage != expected_stage:
                raise ValueError(f"negative case {name} failed at {error.stage}") from error
        else:
            raise ValueError(f"negative case {name} unexpectedly authenticated")
        negative_cases.append(
            {
                "name": name,
                "base_purpose": "recovery_code",
                "wrap_key_hex": recovery_wrap_key.hex(),
                "envelope_hex": envelope.hex(),
                "purpose": purpose,
                "cell_id": cell_id,
                "key_version": version,
                "additional_data_hex": wrap_aad(purpose, cell_id, version).hex(),
                "expected_failure_stage": expected_stage,
            }
        )

    ceremony_seed = derive_cell_key(ROOT_KEY, "evermatter/lock/v1/ceremony")
    ceremony_public = ed25519_public_key(ceremony_seed)
    escrow_scalar = derive_cell_key(ROOT_KEY, "evermatter/lock/v1/escrow")
    age_identity, age_recipient, x25519_public = age_encodings(escrow_scalar)
    kcv_output = derive_cell_key(ROOT_KEY, "evermatter/lock/v1/kcv")
    inner_layer_key = derive_cell_key(ROOT_KEY, "evermatter/lock/v1/content/inner-layer")
    media_bundle_key = derive_cell_key(ROOT_KEY, "evermatter/lock/v1/content/media-bundle")

    memory_reason = ARGON2_MEMORY_REASON
    iterations_reason = ARGON2_ITERATIONS_REASON
    lanes_reason = ARGON2_LANES_REASON
    refused_parameter_specs = [
        ("memory_below_floor", {"memory_cost_kib": 8192}, memory_reason),
        (
            "memory_one_below_floor",
            {"memory_cost_kib": ARGON2_BOUNDS["memory_cost_kib"][0] - 1},
            memory_reason,
        ),
        (
            "memory_above_cap",
            {"memory_cost_kib": ARGON2_UPPER_BOUND["memory_cost_kib"] + 1},
            memory_reason,
        ),
        ("iterations_below_floor_t1", {"iterations": 1}, iterations_reason),
        (
            f"iterations_below_floor_t{ARGON2_BOUNDS['iterations'][0] - 1}",
            {"iterations": ARGON2_BOUNDS["iterations"][0] - 1},
            iterations_reason,
        ),
        (
            f"iterations_above_cap_t{ARGON2_UPPER_BOUND['iterations'] + 1}",
            {"iterations": ARGON2_UPPER_BOUND["iterations"] + 1},
            iterations_reason,
        ),
        ("lanes_below_floor_p1", {"lanes": 1}, lanes_reason),
        (
            f"lanes_below_floor_p{ARGON2_BOUNDS['lanes'][0] - 1}",
            {"lanes": ARGON2_BOUNDS["lanes"][0] - 1},
            lanes_reason,
        ),
        (
            f"lanes_above_cap_p{ARGON2_UPPER_BOUND['lanes'] + 1}",
            {"lanes": ARGON2_UPPER_BOUND["lanes"] + 1},
            lanes_reason,
        ),
        (
            "memory_fractional",
            {"memory_cost_kib": ARGON2_MEMORY_KIB + 0.5},
            "memory_cost_kib must be present as a whole number",
        ),
        (
            "iterations_fractional",
            {"iterations": ARGON2_ITERATIONS + 0.5},
            "iterations must be present as a whole number",
        ),
        (
            "lanes_fractional",
            {"lanes": ARGON2_LANES + 0.5},
            "lanes must be present as a whole number",
        ),
        (
            "memory_missing",
            {"memory_cost_kib": ABSENT_FIELD},
            "memory_cost_kib must be present as a whole number",
        ),
        (
            "iterations_missing",
            {"iterations": ABSENT_FIELD},
            "iterations must be present as a whole number",
        ),
        (
            "lanes_missing",
            {"lanes": ABSENT_FIELD},
            "lanes must be present as a whole number",
        ),
        (
            "memory_string",
            {"memory_cost_kib": str(ARGON2_MEMORY_KIB)},
            "memory_cost_kib must be present as a whole number",
        ),
        (
            "iterations_string",
            {"iterations": str(ARGON2_ITERATIONS)},
            "iterations must be present as a whole number",
        ),
        (
            "lanes_string",
            {"lanes": str(ARGON2_LANES)},
            "lanes must be present as a whole number",
        ),
        # A JSON true or null in a numeric field is neither a whole number nor a bound-checked value.
        *[
            (f"{label}_{kind}", {field: value}, f"{field} must be present as a whole number")
            for label, field in (
                ("memory", "memory_cost_kib"),
                ("iterations", "iterations"),
                ("lanes", "lanes"),
            )
            for kind, value in (("boolean", True), ("null", None))
        ],
        ("salt_length_missing", {"salt_length": ABSENT_FIELD}, "salt length must be 16 bytes"),
        ("obsolete_version", {"version": 0x10}, "version must be 0x13"),
        ("version_null", {"version": None}, "version must be 0x13"),
        ("salt_length_15", {"salt_length": 15}, "salt length must be 16 bytes"),
        ("salt_length_17", {"salt_length": 17}, "salt length must be 16 bytes"),
        ("output_length_31", {"output_length": 31}, "output length must be 32 bytes"),
        ("output_length_33", {"output_length": 33}, "output length must be 32 bytes"),
        ("output_length_null", {"output_length": None}, "output length must be 32 bytes"),
    ]

    def argon2_row(overrides: dict[str, object]) -> dict[str, object]:
        row = {
            "memory_cost_kib": ARGON2_MEMORY_KIB,
            "iterations": ARGON2_ITERATIONS,
            "lanes": ARGON2_LANES,
            "version": 0x13,
            "salt_length": 16,
            "output_length": 32,
            **overrides,
        }
        return {key: value for key, value in row.items() if value is not ABSENT_FIELD}

    accepted_row_specs = [
        ("enrolment_values", {}),
        (
            "whole_number_floats",
            {
                "memory_cost_kib": float(ARGON2_MEMORY_KIB),
                "iterations": float(ARGON2_ITERATIONS),
                "lanes": float(ARGON2_LANES),
            },
        ),
        ("no_version_or_output_length", {"version": ABSENT_FIELD, "output_length": ABSENT_FIELD}),
    ]
    accepted_row_cases = []
    for name, overrides in accepted_row_specs:
        row = argon2_row(overrides)
        validate_argon2_parameters(row)
        accepted_row_cases.append({"name": name, "parameters": row, "must_accept": True})

    refused_parameter_cases = []
    for name, overrides, reason in refused_parameter_specs:
        parameters = argon2_row(overrides)
        try:
            validate_argon2_parameters(parameters)
        except ValueError as error:
            if str(error) != reason:
                raise ValueError(f"refused-parameter case {name} has the wrong reason") from error
        else:
            raise ValueError(f"refused-parameter case {name} was accepted")
        refused_parameter_cases.append(
            {
                "name": name,
                "parameters": {
                    **parameters,
                    # A null version has no hex form, so that case carries no convenience copy.
                    **(
                        {"version_hex": f"{parameters['version']:02x}"}
                        if isinstance(parameters["version"], int)
                        else {}
                    ),
                },
                "refuse_before_deriving": True,
                "reason": reason,
            }
        )

    created = "2026-01-02 (UTC)"
    account = "owner@example.invalid"
    disclosure = (
        "Anyone with a code and access to your email can sign in as you and read your memory."
    )
    recovery_file_lines = [
        "Evermatter recovery code",
        f"Account: {account}",
        f"Code: {recovery_code}",
        f"Created: {created}",
        disclosure,
    ]
    contact_file_lines = [
        "Evermatter contact code",
        f"Account: {account}",
        f"Code: {contact_code}",
        f"Created: {created}",
        disclosure,
    ]

    vectors: dict[str, object] = {
        "format": "evermatter-tenant-lock-v1-vectors",
        "version": 1,
        "deterministic_inputs": {
            "cell_id": CELL_ID,
            "cell_id_pattern": CELL_ID_RE.pattern,
            "root_key_version": ROOT_KEY_VERSION,
            "root_key_hex": ROOT_KEY.hex(),
            "fixed_hkdf_input_hex": ROOT_KEY.hex(),
            "account_id": ACCOUNT_ID,
            "code_key_version": CODE_KEY_VERSION,
            "note": "Every value is invented for this public vector file; fixed nonces and salts are test inputs only.",
        },
        "hkdf": {
            "algorithm": "HKDF-SHA-256",
            "salt_hex": bytes(32).hex(),
            "output_length_bytes": 32,
            "cell_bound_input_hex": ROOT_KEY.hex(),
            "cell_bound_input_role": "stand_in_key",
            "cell_bound_cases": hkdf_cases,
            "signin_code": {
                "role": "purpose_specific_vector",
                "input_role": "real_code_bytes",
                "label": SIGNIN_CODE_LABEL,
                "code": recovery_code,
                "code_bytes_hex": RECOVERY_CODE_BYTES.hex(),
                "typed_form": " aaaq-eaye-auda-ocaj-bifq-ydio-b4 ",
                "vectors": signin_vectors,
                "challenge": {
                    "label": SIGNIN_CHALLENGE_LABEL,
                    "challenge_hex": SIGNIN_CHALLENGE.hex(),
                    "message_hex": signin_message.hex(),
                    "signature_hex": signin_signature.hex(),
                },
            },
        },
        "prf": {
            "label": PRF_EVAL_LABEL,
            "salt_hex": PRF_SALT.hex(),
            "eval_first_hex": prf_eval_first.hex(),
            "eval_first_length_bytes": len(prf_eval_first),
            "fixed_prf_output_hex": PRF_OUTPUT.hex(),
            "output_length_bytes": 32,
            "refused_output_cases": prf_refused_output_cases,
        },
        "wrap_envelopes": {
            "plaintext_root_hex": ROOT_KEY.hex(),
            "format_byte_hex": f"{FORMAT_BYTE:02x}",
            "envelope_length_bytes": 61,
            "cases": wrap_inputs,
            "transport": wrap_transport,
            "negative_cases": negative_cases,
        },
        "password": {
            "normalisation": "NFKC, UTF-8, no trimming",
            "composed_input": password_composed,
            "decomposed_input": password_decomposed,
            "normalised_input": normalised_password,
            "normalised_utf8_hex": normalised_password.encode("utf-8").hex(),
            "argon2id": {
                "salt_hex": ARGON2_SALT.hex(),
                "memory_cost_kib": ARGON2_MEMORY_KIB,
                "iterations": ARGON2_ITERATIONS,
                "lanes": ARGON2_LANES,
                "version": 0x13,
                "version_hex": "13",
                "output_length_bytes": 32,
                "output_hex": password_output.hex(),
            },
            "wrap_key_hex": password_wrap_key.hex(),
            "check_seed_hex": password_check_seed.hex(),
            "check_public_key_hex": password_check_public.hex(),
            "check_message": {
                "label": PASSWORD_CHECK_LABEL,
                "challenge_hex": PASSWORD_CHALLENGE.hex(),
                "operation": "password_unlock",
                "message_hex": password_check_message.hex(),
                "signature_hex": password_signature.hex(),
            },
            "whitespace_cases": password_whitespace_cases,
            "compatibility_cases": password_compatibility_cases,
            "upper_bound_cases": password_upper_bound_cases,
            "accepted_parameter_bounds": {
                "memory_cost_kib": list(ARGON2_BOUNDS["memory_cost_kib"]),
                "iterations": list(ARGON2_BOUNDS["iterations"]),
                "lanes": list(ARGON2_BOUNDS["lanes"]),
                "version_hex": "13",
                "salt_length_bytes": 16,
                "output_length_bytes": 32,
            },
            "accepted_row_cases": accepted_row_cases,
            "refused_parameter_cases": refused_parameter_cases,
        },
        "root_derived_keys": {
            "ceremony": {
                "seed_hex": ceremony_seed.hex(),
                "public_key_hex": ceremony_public.hex(),
            },
            "key_check": {
                "output_hex": kcv_output.hex(),
                "value_hex": kcv_output[:16].hex(),
            },
            "escrow": {
                "scalar_hex": escrow_scalar.hex(),
                "x25519_public_key_hex": x25519_public.hex(),
                "age_recipient": age_recipient,
                "age_identity": age_identity,
            },
            "content": {
                "inner_layer_key_hex": inner_layer_key.hex(),
                "inner_layer_passphrase": inner_layer_key.hex(),
                "inner_layer_passphrase_trailing_newline": False,
                "media_bundle_key_hex": media_bundle_key.hex(),
            },
        },
        "codes": {
            "format": "26 RFC 4648 Base32 characters carrying 128 bits, grouped by four; spaces, tabs, LF, CR and hyphens are ignored and ASCII lowercase is uppercased",
            "recovery": {
                "code": recovery_code,
                "bytes_hex": RECOVERY_CODE_BYTES.hex(),
                "file_name": "evermatter-recovery-code.txt",
                "file_text": "\n".join(recovery_file_lines) + "\n",
                "wrap_key_hex": recovery_wrap_key.hex(),
            },
            "contact": {
                "code": contact_code,
                "bytes_hex": CONTACT_CODE_BYTES.hex(),
                "file_name": "evermatter-contact-code.txt",
                "file_text": "\n".join(contact_file_lines) + "\n",
                "wrap_key_hex": contact_wrap_key.hex(),
            },
            "accepted_normalisation_cases": accepted_code_cases,
            "refused": [
                {"name": "nonzero_trailing_bits", "code": "AAAQEAYEAUDAOCAJBIFQYDIOBB"},
                {"name": "empty", "code": ""},
                {"name": "too_short", "code": recovery_code.replace("-", "")[:25]},
                {"name": "too_long", "code": recovery_code.replace("-", "") + "A"},
                {"name": "zero_character", "code": "0" + recovery_code.replace("-", "")[1:]},
                {"name": "one_character", "code": "1" + recovery_code.replace("-", "")[1:]},
                {"name": "eight_character", "code": "8" + recovery_code.replace("-", "")[1:]},
                {"name": "nine_character", "code": "9" + recovery_code.replace("-", "")[1:]},
                {"name": "padding_character", "code": "=" + recovery_code.replace("-", "")[1:]},
                {"name": "vertical_tab", "code": "AAAQ\u000bEAYEAUDAOCAJBIFQYDIOB4"},
                {"name": "non_ascii_letter", "code": "É" + recovery_code.replace("-", "")[1:]},
                {"name": "no_break_space", "code": "AAAQ\u00a0EAYEAUDAOCAJBIFQYDIOB4"},
            ],
        },
    }

    for item in vectors["codes"]["refused"]:
        if decode_code(item["code"]) is not None:
            raise ValueError(f"refused code case {item['name']} decoded")
    assert_hex_fields_lowercase(vectors)
    return vectors


def assert_hex_fields_lowercase(value: object, path: str = "") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            assert_hex_fields_lowercase(item, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            assert_hex_fields_lowercase(item, f"{path}[{index}]")
    elif isinstance(value, str) and path.endswith("_hex") and not re.fullmatch(r"[0-9a-f]*", value):
        raise ValueError(f"hex field {path} is not lowercase hex")


def render_json() -> str:
    return json.dumps(render_vectors(), indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare without writing")
    args = parser.parse_args()
    rendered = render_json()
    if args.check:
        return 0 if OUTPUT_PATH.read_bytes() == rendered.encode("utf-8") else 1
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_bytes(rendered.encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
