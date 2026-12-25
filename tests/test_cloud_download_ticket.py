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
from urllib.parse import parse_qsl, urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "infra/contracts/cloud-download-ticket-v1.json").read_text(encoding="utf-8"))
EXAMPLE = CONTRACT["example"]


def test_the_contracts_key_is_the_test_keys_signature_over_the_label_and_the_payload():
    pair = CONTRACT["test_key_pair"]
    key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(pair["private_key_hex"]))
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
