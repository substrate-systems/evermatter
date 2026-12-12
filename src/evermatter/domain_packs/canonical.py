"""A part's canonical hash: what the pack controls, in resolved form, so a pack and a vault compare by one value.

Symbols must be resolved before a part is hashed, and system-written keys never count: the vault assigns them, so a
part that the vault wrote and the pack's own text hash alike. A skill's ``status`` is no part of its canonical form,
because only the switch rule writes it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from ..vocabulary import registry
from .format import STORAGE_KEY, SYSTEM_KEYS

#: A skill's status is written by the switch rule alone; the page format fixes the key name.
STATUS_KEY = "status"


#: The keys that a collection's comparison leaves out, as ``collection`` does.
SYSTEM_AND_STORAGE = frozenset({*SYSTEM_KEYS, STORAGE_KEY})


def collection(frontmatter: Mapping[str, Any], body: str) -> str:
    return _digest("collection", _without(frontmatter, SYSTEM_AND_STORAGE), body)


def skill(frontmatter: Mapping[str, Any], body: str) -> str:
    return _digest("skill", _without(frontmatter, {*SYSTEM_KEYS, STATUS_KEY}), body)


def field_pair(pack: Mapping[str, Any] | None, current: Mapping[str, Any] | None) -> str:
    return _digest("field-pair", {"pack": pack, "current": current}, "")


def vocabulary_entry(entry: registry.Entry) -> str:
    """The registry's own canonical entry, without the origin that says only where it was loaded from."""
    canonical = {key: value for key, value in entry.as_dict().items() if key != "origin"}
    return _digest("vocabulary", canonical, "")


def vocabulary(entries: Mapping[str, str]) -> str:
    """One hash over a vocabulary part's entry hashes, so the part compares as a whole."""
    return _digest("vocabulary-part", dict(sorted(entries.items())), "")


def _without(frontmatter: Mapping[str, Any], keys: set[str]) -> dict[str, Any]:
    return {key: value for key, value in frontmatter.items() if key not in keys}


def _digest(kind: str, front: Mapping[str, Any], body: str) -> str:
    # `default=str` writes a date as the date text, so a manifest that YAML parsed into a date hashes as it reads.
    text = "\n".join(body.replace("\r\n", "\n").replace("\r", "\n").strip("\n").splitlines())
    document = json.dumps({"kind": kind, "frontmatter": front, "body": text}, sort_keys=True,
                          separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(document.encode("utf-8")).hexdigest()
