"""The review item and source-page version a kept relation acceptance names."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import get_page, page_ids, page_names, relation_queue, review_ids
from .governance.principal import invocation_served

# The four arguments the existing accept-relation leaf uses for its guarded write.
_FIELDS = ("ref", "path", "expected_fingerprint", "expected_hash")


def binding(arguments: Mapping[str, Any]) -> dict[str, str] | None:
    """The full explicit relation binding, or None for a row without that proof."""
    values = {name: arguments.get(name) for name in _FIELDS}
    if all(isinstance(value, str) and value for value in values.values()):
        return values
    return None


def remember(vault_root: Path, item_id: str, supplied_path: str | None, bound: Mapping[str, Any]) -> None:
    """Keep the proof that this invocation used before the writer could refuse it."""
    served = invocation_served()
    if served is not None and (proof := binding(bound)) is not None:
        served[(remember, str(vault_root), item_id, supplied_path)] = proof


def _by_item(vault_root: Path, leaf: Mapping[str, Any]) -> dict[str, str] | None:
    from . import commands

    return binding(commands._bind_connect_arguments(vault_root, **leaf))  # noqa: SLF001 - the leaf's own binder


def _explicit(vault_root: Path, leaf: Mapping[str, Any]) -> dict[str, Any] | None:
    """Check the explicit ref's current identity while keeping the guards the caller stated."""
    ref, path = leaf.get("ref"), leaf.get("path")
    if not isinstance(ref, str):
        return None
    path = (page_names.resolve_page(vault_root, path, field="path") if path
            else review_ids.suggestion_page(vault_root, ref))
    candidate = relation_queue.resolve_candidate(vault_root, ref, source_path=path)
    resolved = {**leaf, "ref": candidate.ref, "path": candidate.candidate["from"]}
    content_hash = leaf.get("expected_hash")
    if isinstance(content_hash, str) and page_ids.is_page_id(content_hash):
        page = get_page.get_page(vault_root, path=resolved["path"])
        if not page_ids.guard_matches(content_hash, page.content_hash):
            return None
        resolved["expected_hash"] = page.content_hash
    return resolved


def recorded(vault_root: Path, leaf: Mapping[str, Any], *, dead_claim: bool) -> dict[str, str] | None:
    """Reuse a binding already made, or bind an early refusal before delivering it."""
    item_id = leaf.get("item_id")
    if item_id is None:
        explicit = _explicit(vault_root, leaf)
        return binding(explicit) if explicit is not None else None
    if not isinstance(item_id, str):
        return None
    served = invocation_served()
    if served is not None:
        proof = served.get((remember, str(vault_root), item_id, leaf.get("path")))
        if proof is not None:
            return proof
    return None if dead_claim else _by_item(vault_root, leaf)


def resolve(vault_root: Path, leaf: Mapping[str, Any], kept: Mapping[str, str]) -> dict[str, Any] | None:
    """Find the target a merged call names without taking a newer hash for the kept item."""
    item_id = leaf.get("item_id")
    if item_id is None:
        return _explicit(vault_root, leaf)
    if not isinstance(item_id, str):
        return None
    # The same immutable review ID already bound this ref and path. A path override must resolve
    # to that same source, so it cannot change the call without identifying another review item.
    expected_id = review_ids.item_id({"ref": kept["ref"], "fingerprint": kept["expected_fingerprint"]})
    path = leaf.get("path")
    if item_id == expected_id:
        if path and page_names.resolve_page(vault_root, path, field="path") != kept["path"]:
            return None
        return dict(kept)
    # Read a different review ID through the ordinary binder. It does not accept supplied guards
    # beside the ID, so resolve the target first and compare the stated guards separately.
    return _by_item(vault_root, {**leaf, "ref": None, "expected_fingerprint": None, "expected_hash": None})


def matches(leaf: Mapping[str, Any], bound: Mapping[str, Any], kept: Mapping[str, str]) -> bool:
    """Whether every version the merged call states agrees with the recorded proof."""
    fingerprints = (bound.get("expected_fingerprint"), leaf.get("expected_fingerprint"))
    if any(value not in (None, kept["expected_fingerprint"]) for value in fingerprints):
        return False
    content_hash = leaf.get("expected_hash")
    if content_hash not in (None, kept["expected_hash"]):
        try:
            if not isinstance(content_hash, str) or not page_ids.guard_matches(content_hash, kept["expected_hash"]):
                return False
        except ValueError:
            return False
    return leaf.get("item_id") is None or leaf.get("ref") in (None, kept["ref"])
