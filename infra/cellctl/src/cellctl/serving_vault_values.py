"""The value rules of a cell's serving-vault setting (OpenSpec name-the-serving-vault D4).

These are copies of `evermatter.serving_vault.valid_label`, `valid_address` and `valid_vault_id`:
cellctl cannot import the runtime. `tests/test_serving_vault.py` feeds both the same values, so a
change to one fails until the other follows. This module imports nothing heavier than the cell id
rule, so that test can load it beside the runtime.
"""

from __future__ import annotations

import unicodedata
import uuid
from urllib.parse import urlsplit

from keycustodian.cells import CELL_ID_RE

LABEL_MAX_CHARACTERS = 40
ADDRESS_MAX_BYTES = 200
#: Characters that end a line, control a terminal, or change how text shows without showing (bidi controls,
#: zero-width): a label is one printable line, so it cannot display as another vault's name.
_UNPRINTABLE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


def label_ok(value: object) -> bool:
    if not isinstance(value, str):
        return False
    label = value.strip()
    return 1 <= len(label) <= LABEL_MAX_CHARACTERS and not any(
        unicodedata.category(character) in _UNPRINTABLE_CATEGORIES for character in label)


def address_ok(value: object) -> bool:
    if not isinstance(value, str):
        return False
    address = value.strip()
    if not address or len(address) > ADDRESS_MAX_BYTES or any(
        not 0x21 <= ord(character) <= 0x7E or character in '"\\' for character in address
    ):
        return False
    try:
        parts = urlsplit(address)
    except ValueError:
        return False
    # No user information, query or fragment: every refused caller sees the address.
    return (parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc
            and "?" not in address and "#" not in address)


def vault_id_ok(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if CELL_ID_RE.fullmatch(value.strip()):
        return True
    try:
        uuid.UUID(value.strip())
    except ValueError:
        return False
    return True
