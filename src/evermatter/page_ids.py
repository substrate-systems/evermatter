"""The short id of a page: its shape, how it is minted, and how a guard compares one.

A short id is `<7 base32 of the page identity>.<4 base32 of the content hash>`. The head names the
page and survives edits and moves. The tail names one version of its bytes. A page without an
identity (`evermatter_id`, or `exomem_id` on an older page) takes a hash of its path as its head,
which goes stale when the page moves.

This module holds only the format, so that the leaf writers (`edit`) and the resolver
(`page_names`) share one spelling without importing each other.
"""

from __future__ import annotations

import base64
import hashlib
import re
import uuid

from . import context_refs

# A format check on a value this module itself mints (fixed-width RFC 4648 base32 alphabet), not a
# reading of what a caller meant, so it is sound under registry C6.
_ID_PATTERN = re.compile(r"[a-z2-7]{7}\.[a-z2-7]{4}")
HEAD_CHARS = 7
VERSION_CHARS = 4
# The head alone, in the same alphabet and for the same reason as `_ID_PATTERN`.
_HEAD_PATTERN = re.compile(rf"[a-z2-7]{{{HEAD_CHARS}}}")
# Fixed reply fields for a row's short id, ordered by which field gets it first.
ROW_ID_SLOTS = ("id", "row_id")


def is_page_id(value: object) -> bool:
    """Whether `value` has the shape of a short page id."""
    return isinstance(value, str) and _ID_PATTERN.fullmatch(value) is not None


def is_part_head(value: object) -> bool:
    """Whether `value` has the shape of a head that `part_head` or `id_head` mints."""
    return isinstance(value, str) and _HEAD_PATTERN.fullmatch(value) is not None


def _base32(raw: bytes, chars: int) -> str:
    return base64.b32encode(raw).decode("ascii").lower()[:chars]


def id_head(exomem_id: str | None, rel_path: str) -> str:
    """7 base32 characters of `exomem_id`; a page without one takes its path hash."""
    if exomem_id:
        return _base32(uuid.UUID(exomem_id).bytes[:5], HEAD_CHARS)
    return _base32(hashlib.sha256(rel_path.encode("utf-8")).digest()[:5], HEAD_CHARS)


def id_version(content_hash: str) -> str:
    """4 base32 characters of the page's content hash."""
    return _base32(bytes.fromhex(content_hash)[:3], VERSION_CHARS)


def page_id(exomem_id: str | None, rel_path: str, content_hash: str) -> str:
    return f"{id_head(exomem_id, rel_path)}.{id_version(content_hash)}"


def guard_matches(expected: str, content_hash: str) -> bool:
    """Whether an `expected_hash` names the version whose full hash is `content_hash`.

    The guard is either that full hash or a short id; an id names the version by its tail, and the
    path the caller gave names the page, so the head is not compared.
    """
    if is_page_id(expected):
        return expected.partition(".")[2] == id_version(content_hash)
    return expected == content_hash


def part_id(identity: str, version: str) -> str:
    """The short id of one part of a page or a collection: a unit, a row, a plan item or a review item.

    `identity` is what survives edits (a unit ref, an item key); `version` is what changes with them
    (a fingerprint, an item version). The shape matches a page id, so one pattern recognises both.
    """
    return f"{part_head(identity)}.{_base32(hashlib.sha256(version.encode('utf-8')).digest()[:3], VERSION_CHARS)}"


def part_head(identity: str) -> str:
    """The head of a part's short id.

    A reference hashes in its stored spelling, never its emitted one. So an id that a response
    gave before the emitted scheme changed still names the same part.
    """
    stored = context_refs.stored(identity)
    return _base32(hashlib.sha256(stored.encode("utf-8")).digest()[:5], HEAD_CHARS)

