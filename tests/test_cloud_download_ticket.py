"""The ticket that fetches one Cloud original: its wire contract and the key that the cell takes for it.

`infra/contracts/cloud-download-ticket-v1.json` is shared byte for byte with the gateway. The first tests recompute its
values with plain cryptography and no Evermatter code, so a changed value fails here even when both sides agree on it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_cloud_upload_bridge import LOGIN_A, LOGIN_B, _mcp_origin, _run, _tool
from test_cloud_upload_bridge import cell as cell
from test_media_store import _preserved

from evermatter import cloud_origin

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "infra/contracts/cloud-download-ticket-v1.json").read_text(encoding="utf-8"))
EXAMPLE = CONTRACT["example"]


def test_the_contracts_key_is_the_test_keys_signature_over_the_label_and_the_payload():
    pair = CONTRACT["test_key_pair"]
    key = Ed25519PrivateKey.from_private_bytes(hashlib.sha256(pair["private_key_text"].encode()).digest())
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    assert public.hex() == pair["public_key_hex"]
    assert pair["note"].startswith("For tests only")

    payload = EXAMPLE["payload"].encode("utf-8")
    signature = key.sign(CONTRACT["key_label"].encode("ascii") + b"\0" + payload)
    assert signature.hex() == EXAMPLE["key_hex"]
    assert EXAMPLE["header_value"] == f"{payload.hex()}:{signature.hex()}"
    assert CONTRACT["key_header"] == "x-evermatter-cloud-download-key"


def test_the_contracts_payload_holds_the_named_fields_and_ends_after_the_lifetime():
    payload = json.loads(EXAMPLE["payload"])
    assert list(payload) == CONTRACT["payload_fields"]
    assert payload["exp"] == EXAMPLE["signed_at"] + CONTRACT["lifetime_seconds"]
    assert CONTRACT["lifetime_seconds"] == 900


def test_the_contracts_address_encodes_every_character_outside_the_unreserved_ones():
    encoded = "".join(
        chr(byte) if re.fullmatch(r"[A-Za-z0-9_.~-]", chr(byte)) else f"%{byte:02X}"
        for byte in EXAMPLE["path"].encode("utf-8")
    )
    resource = urlsplit(EXAMPLE["resource"])
    assert EXAMPLE["fetch_url"] == f"{resource.scheme}://{resource.netloc}/download?path={encoded}"
    assert parse_qsl(urlsplit(EXAMPLE["fetch_url"]).query) == [("path", EXAMPLE["path"])]
    # The example covers what the two encoders could disagree on.
    assert " " in EXAMPLE["path"] and "'" in EXAMPLE["path"] and not EXAMPLE["path"].isascii()


def test_the_contracts_ticket_binds_the_payload_to_the_path():
    mac = hmac.new(bytes.fromhex(EXAMPLE["key_hex"]), EXAMPLE["path"].encode("utf-8"), hashlib.sha256).hexdigest()
    assert mac == EXAMPLE["mac_hex"]
    ticket = f"{CONTRACT['ticket_prefix']}{EXAMPLE['payload'].encode('utf-8').hex()}:{mac}"
    assert EXAMPLE["fetch_ticket"] == ticket
    assert len(ticket) <= CONTRACT["max_ticket_chars"] == 2048


HEADER = CONTRACT["key_header"]
RENAMED_HEADER = "x-exomem-cloud-download-key"
LOGIN = {name: LOGIN_A[name] for name in ("tenant_id", "cell_id", "grant_id", "family_id")}


def key_header(claims) -> str:
    """The key header as the gateway makes it for these claims, or for this exact payload text."""
    payload = (claims if isinstance(claims, str) else json.dumps(claims, separators=(",", ":"))).encode("utf-8")
    key = Ed25519PrivateKey.from_private_bytes(hashlib.sha256(CONTRACT["test_key_pair"]["private_key_text"].encode()).digest())
    return f"{payload.hex()}:{key.sign(CONTRACT['key_label'].encode('ascii') + bytes(1) + payload).hex()}"


@pytest.fixture
def clock(monkeypatch):
    """The cell's clock for the ticket key, set to the moment when the contract's gateway signed."""
    now = SimpleNamespace(seconds=float(EXAMPLE["signed_at"]))
    monkeypatch.setattr(cloud_origin, "time", SimpleNamespace(time=lambda: now.seconds))
    return now


def _unusable_headers() -> dict[str, dict[str, str]]:
    good = EXAMPLE["header_value"]
    payload_hex, key_hex = good.split(":")
    exp = json.loads(EXAMPLE["payload"])["exp"]
    signed = {**LOGIN, "exp": exp}
    text = EXAMPLE["payload"]
    return {
        "absent": {},
        "empty": {HEADER: ""},
        "no key": {HEADER: payload_hex},
        "no payload": {HEADER: f":{key_hex}"},
        "a third part": {HEADER: f"{good}:00"},
        "upper case": {HEADER: good.upper()},
        "a space in the payload": {HEADER: f"{payload_hex[:2]} {payload_hex[2:]}:{key_hex}"},
        "half a byte": {HEADER: f"{payload_hex[:-1]}:{key_hex}"},
        "a short key": {HEADER: good[:-2]},
        "a long key": {HEADER: good + "00"},
        "not JSON": {HEADER: key_header(text[:-1])},
        "not UTF-8": {HEADER: f"ff:{key_hex}"},
        "not an object": {HEADER: key_header(f"[{text}]")},
        "a missing field": {HEADER: key_header({name: signed[name] for name in signed if name != "family_id"})},
        "an extra field": {HEADER: key_header({**signed, "path": EXAMPLE["path"]})},
        "exp as text": {HEADER: key_header({**signed, "exp": str(exp)})},
        "exp as a fraction": {HEADER: key_header({**signed, "exp": exp + 0.5})},
        "exp as a truth value": {HEADER: key_header({**signed, "exp": True})},
        "a ticket above the longest": {HEADER: key_header(text + " " * 800)},
        "expires now": {HEADER: key_header({**signed, "exp": EXAMPLE["signed_at"]})},
        "expired": {HEADER: key_header({**signed, "exp": EXAMPLE["signed_at"] - 1})},
        "another tenant": {HEADER: key_header({**signed, "tenant_id": LOGIN_B["grant_id"]})},
        "another cell": {HEADER: key_header({**signed, "cell_id": "cellzzzzzzzz2345"})},
        "another grant": {HEADER: key_header({**signed, "grant_id": LOGIN_B["grant_id"]})},
        "another family": {HEADER: key_header({**signed, "family_id": LOGIN_B["family_id"]})},
        "two spellings that conflict": {HEADER: good, RENAMED_HEADER: key_header({**signed, "exp": exp - 1})},
    }


def test_the_cells_constants_equal_the_contract():
    assert cloud_origin.DOWNLOAD_KEY_HEADER == HEADER
    assert cloud_origin.DOWNLOAD_TICKET_PREFIX == CONTRACT["ticket_prefix"]
    assert cloud_origin.MAX_DOWNLOAD_TICKET_CHARS == CONTRACT["max_ticket_chars"]


def test_a_key_that_this_login_cannot_use_gives_no_fetch_and_the_call_is_served(cell, clock):
    """Defects this prevents: a ticket made with another login's key, and a call refused for a bad extra header."""
    key, app, vault = cell
    path = _preserved(vault).relative_to(vault).as_posix()
    origin = {**_mcp_origin(key, LOGIN_A), "x-exomem-app-origin": "https://app.example.com"}
    usable = {
        "signed": {HEADER: EXAMPLE["header_value"]},
        "older spelling": {RENAMED_HEADER: EXAMPLE["header_value"]},
        "both spellings, equal": {HEADER: EXAMPLE["header_value"], RENAMED_HEADER: EXAMPLE["header_value"]},
    }
    cases = {**_unusable_headers(), **usable}

    async def scenario(client):
        return {name: await _tool(client, "download_files", {"pages": [path]}, {**origin, **headers})
                for name, headers in cases.items()}

    replies = _run(app, scenario)

    for name in usable:
        (handed,) = replies[name]["artifacts"]
        assert set(handed["fetch"]) == {"url", "ticket", "valid_for_seconds", "use"}, name
    for name in _unusable_headers():
        assert "fetch" not in json.dumps(replies[name]), name
        assert replies[name] == replies["absent"], name
    assert replies["absent"]["artifacts"][0]["link"].startswith("https://app.example.com/")


def test_a_key_is_read_only_after_an_mcp_proof_and_never_replaces_one(cell, clock):
    key, _, _ = cell
    header = {HEADER: EXAMPLE["header_value"]}
    proof = _mcp_origin(key, LOGIN_A)

    assert cloud_origin.verify_request(header) is None
    forged = {**proof, "x-exomem-cloud-origin": proof["x-exomem-cloud-origin"][:-8] + "A" * 8}
    assert cloud_origin.verify_request({**forged, **header}) is None
    # The gateway makes the key apart from the capsule, so either may come without the other.
    without_capsule = {"x-exomem-cloud-origin": proof["x-exomem-cloud-origin"], **header}
    assert cloud_origin.verify_request(without_capsule).download_key is not None
    assert cloud_origin.verify_request({**proof, **header}).download_key is not None
    for name, headers in _unusable_headers().items():
        assert cloud_origin.verify_request({**proof, **headers}).download_key is None, name


def test_the_printed_origin_of_a_request_holds_no_key(cell, clock):
    key, _, _ = cell

    bound = cloud_origin.verify_request({**_mcp_origin(key, LOGIN_A), HEADER: EXAMPLE["header_value"]})

    assert bound.download_key.secret.hex() == EXAMPLE["key_hex"]
    assert "download_key" not in repr(bound)
    for printed in (repr(bound), str(bound), repr(bound.download_key)):
        assert EXAMPLE["key_hex"] not in printed and repr(bound.download_key.secret) not in printed
        assert "secret" not in printed
