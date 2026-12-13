"""Stable context references for adoption/review surfaces.

These refs are labels for agents and manifests, not a new path-resolution API.
Existing vault-relative paths remain the authoritative tool inputs.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import overload
from urllib.parse import quote

# The two schemes a reference may carry. A closed pair that the rename of stored identifiers
# fixes, not vocabulary.
# nosemgrep: ep-word-set -- closed pair fixed by the rename-stored-identifiers-to-evermatter spec
SCHEMES = ("exomem", "evermatter")
# The scheme every new reference emits. Every reader reads a reference through `parse_ref`, which
# takes both, so a reference written before this scheme took over still resolves.
SCHEME = SCHEMES[1]
# The scheme of every reference a store keeps as a key or compares as text. Deliberately not
# `SCHEME`: stored keys keep their bytes forever, so the flip of `SCHEME` needed no data migration.
STORED_SCHEME = SCHEMES[0]

# The namespaces of the references that name a vault path: a file or folder, and a governed source.
VAULT = "vault/"
SOURCE = "source/"

# The namespaces of the write advisory's references: a triageable review item and a published
# result.
WRITE_ADVISORY_REVIEW = "review/write-advisory/"
WRITE_ADVISORY_RESULT = "write-advisory-result/"
# The namespace of a durable adoption run.
ADOPTION_RUN = "adoption/run/"

# Closed reference wrappers used in authored and returned text. Callers decide
# whether a token in their text is a reference they can act on.
ARTIFACT_REFERENCE_TOKEN = re.compile(
    r"\[\[[^\[\]]+\]\]|(?:" + "|".join(SCHEMES) + r")://[^\s\"'<>)\]]+", re.IGNORECASE
)


def parse_ref(value: object, namespace: str = "") -> str | None:
    """The text after `<scheme>://<namespace>` when `value` is a reference in either scheme.

    `namespace` is the lower-case path that names a family of references, such as ``"vault/"`` or
    ``"review/vocabulary/"``; the empty namespace matches every reference. The scheme and the
    namespace match in any letter case, as the memory reference reader always allowed, and the rest
    keeps its bytes. A value that is not a reference in either scheme, or not a string, is None.
    """
    if not isinstance(value, str):
        return None
    for scheme in SCHEMES:
        head = f"{scheme}://{namespace}"
        if value[: len(head)].lower() == head:
            return value[len(head) :]
    return None


def spellings(reference: str) -> tuple[str, ...]:
    """An emitted reference, or a reference prefix, spelled in each scheme a reference may carry.

    A reference is canonical when it equals one of these: compare a canonical reference with an
    emitted one through this, never with `==` alone. A value that is no reference, such as a vault
    path, has itself as its one spelling.
    """
    rest = parse_ref(reference)
    if rest is None:
        return (reference,)
    return tuple(f"{scheme}://{rest}" for scheme in SCHEMES)


@overload
def stored(reference: str) -> str: ...


@overload
def stored(reference: None) -> None: ...


def stored(reference: str | None) -> str | None:
    """`reference` in the stored scheme; a value that is not a reference, such as a path, unchanged.

    Every store, cache and comparison that keys or matches by reference text passes the reference
    through this on write and on read, so a reference in either scheme finds the one stored entry.
    Only the scheme changes: the rest of the reference keeps its bytes.
    """
    rest = parse_ref(reference)
    return reference if rest is None else f"{STORED_SCHEME}://{rest}"


def emitted(reference: str) -> str:
    """`reference` in the scheme every new reference emits; a value that is not a reference unchanged.

    A tool result passes a reference that it read from a store through this, unless it echoes the
    caller's own input unchanged. Only the scheme changes: the rest of the reference keeps its bytes.
    """
    rest = parse_ref(reference)
    return reference if rest is None else f"{SCHEME}://{rest}"


def stored_values(value: object) -> object:
    """`value` with every reference in it, at any depth, in the stored scheme; the rest unchanged.

    Compare stored values through this, so a value that an earlier release stored and the same
    value written now compare equal.
    """
    if isinstance(value, str):
        return stored(value)
    if isinstance(value, Mapping):
        return {key: stored_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [stored_values(item) for item in value]
    if isinstance(value, tuple):
        return tuple(stored_values(item) for item in value)
    return value


def emitted_values(value: object) -> object:
    """`value` with every reference in it, at any depth, in the emitted scheme; the rest unchanged.

    Compare a caller's value with emitted values through this, so a value the caller spelled in
    either scheme matches.
    """
    if isinstance(value, str):
        return emitted(value)
    if isinstance(value, Mapping):
        return {key: emitted_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [emitted_values(item) for item in value]
    if isinstance(value, tuple):
        return tuple(emitted_values(item) for item in value)
    return value


def encoded_path(value: object) -> str | None:
    """The still percent-encoded path a `vault/` or `source/` reference in either scheme names."""
    rest = parse_ref(value, VAULT)
    return rest if rest is not None else parse_ref(value, SOURCE)


def _clean_path(path: str) -> str:
    return str(path or "").replace("\\", "/").strip().lstrip("/")


def _encode(path: str) -> str:
    return quote(_clean_path(path), safe="/-._~")


def vault_ref(path: str) -> str:
    """Reference a vault-relative file or folder."""
    return f"{SCHEME}://{VAULT}{_encode(path)}"


def source_ref(path: str) -> str:
    """Reference a governed source path, with a stable no-extension form."""
    clean = _clean_path(path)
    if clean.lower().endswith(".md"):
        clean = clean[:-3]
    return f"{SCHEME}://{SOURCE}{_encode(clean)}"


def manifest_ref(path: str) -> str:
    """Reference an adoption manifest path."""
    return f"{SCHEME}://manifest/{_encode(path)}"


def proposal_ref(sources: list[str]) -> str:
    """Reference an in-response compile proposal derived from source paths."""
    normalized = "\n".join(_clean_path(s) for s in sources)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"{SCHEME}://proposal/{digest}"


def adoption_run_ref(run_id: str) -> str:
    """Reference a durable adoption run by its stable id."""
    return f"{SCHEME}://{ADOPTION_RUN}{_encode(run_id)}"
