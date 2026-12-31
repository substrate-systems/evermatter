"""Canonical targets and their readable versions for kept guards outside collection rows."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import (
    collection_refs,
    get_page,
    memory_refs,
    operation_entries,
    page_names,
    record_governance,
)
from .governance import egress
from .governance.principal import invocation_served


@dataclass(frozen=True, slots=True)
class Target:
    key: tuple[str, str]
    leaf: dict[str, Any]
    content_hash: str | None = None
    unit: Any = None


def remember_hash(root: Path, path: str, content_hash: str) -> None:
    """Keep the exact snapshot the writer saw, through any later refusal."""
    if (served := invocation_served()) is not None:
        served[(remember_hash, str(root), path)] = content_hash


def seen_hash(root: Path, path: str) -> str | None:
    served = invocation_served()
    return served.get((remember_hash, str(root), path)) if served is not None else None


def resolve(root: Path, custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> Target | None:
    """Bind the target in its normal served snapshot. A withheld or uncertain target raises or returns None."""
    from .collection_store import runtime

    return runtime.read_served(root, lambda: _resolve(Path(root), custody, leaf))


def named_page(root: Path, supplied: Any) -> Target | None:
    """The page that a save of a statement names, in its normal served snapshot; None where the page is withheld."""
    from .collection_store import runtime

    def read() -> Target | None:
        page = _page(root, page_names.resolve_page(
            root, supplied, prefer=page_names.prefer_editable, field="path", by_stem=True))
        return None if page is None else Target((page.path, ""), {}, page.content_hash)

    return runtime.read_served(root, read) if isinstance(supplied, str) and supplied else None


def _resolve(root: Path, custody: operation_entries.Custody, leaf: Mapping[str, Any]) -> Target | None:
    if custody.binding == "collection":
        selector = collection_refs.resolve_collection(root, leaf.get("collection"), profile=custody.profile or "", certain=True)
        if not selector:
            return None
        collection = record_governance.resolve_collection_without_receipt(root, selector)
        if collection.semantic_profile != custody.profile:
            return None
        return Target((collection.collection_id, ""), {**leaf, "collection": collection.collection_id})
    if custody.binding == "source_correction":
        return _source(root, leaf)
    field = "old_path" if custody.binding == "predecessor" else "path"
    supplied = leaf.get(field)
    if not isinstance(supplied, str) or not supplied:
        return None
    named = page_names.resolve_page(
        root, supplied, prefer=page_names.prefer_editable, field=field, by_stem=True,
    )
    if custody.binding == "observation":
        return _observation(root, named, leaf)
    page = _page(root, named)
    if page is None:
        return None
    return Target((page.path, ""), {**leaf, field: page.path}, page.content_hash)


def _page(root: Path, path: str) -> get_page.GetResult | None:
    """Only a full, unstripped page read can supply a guard for the original bytes."""
    from . import kbdir

    relative = memory_refs.resolve_identifier_read_only(root, path)
    if not relative.endswith(".md"):
        relative = kbdir.kb_page_relative_form(relative)
    if relative not in egress.full_release_among(root, (relative,), require_unstripped=True):
        return None
    page = get_page.get_page(root, path=relative)
    return page if page.path == relative else None


def _source(root: Path, leaf: Mapping[str, Any]) -> Target | None:
    from . import note_types, source_corrections

    correction = leaf.get("correction")
    if not isinstance(correction, Mapping) or not isinstance(correction.get("supersedes"), str):
        return None
    path = source_corrections._named_path(root, correction["supersedes"])  # noqa: SLF001 - use the correction binder
    text, _guard, metadata, marker = source_corrections._read_page(  # noqa: SLF001 - exact Source authority and read
        root, path, source_corrections._authorizer(root),  # noqa: SLF001
    )
    if marker is None or not note_types.Basis(root).selects(metadata.get("type"), note_types.captured_source):
        return None
    ref = memory_refs.ref_from_markdown(text)
    if ref is None:
        return None
    return Target((ref, ""), {**leaf, "correction": {**correction, "supersedes": ref}})


def _observation(root: Path, path: str, leaf: Mapping[str, Any]) -> Target | None:
    from . import observe_memory, semantic_index, unit_references
    from .vault_store import unit_anchors

    if egress.caller_restricted(root):
        return None  # The unit reader does not release exact unit identities for restricted views.
    ref = leaf.get("unit_ref")
    moving = leaf.get("operation") == "move"
    if isinstance(ref, str) and not moving and (alias := unit_anchors.lookup(root, ref)) is not None:
        path = alias.parent_path
    page = _page(root, path)
    if page is None:
        return None
    if isinstance(ref, str):
        located = unit_references.locate(root, ref)
        if not moving and located.state.path != page.path:
            return None
        unit = located.unit
    else:
        state = semantic_index.selected_parent_index_state(root, page.path, source=page.content)
        unit_id, span, unavailable = leaf.get("unit"), leaf.get("span"), state.definitions_unavailable
        bound = None
        if isinstance(unit_id, str) and leaf.get("operation") in ("assess", "supersede"):
            bound = observe_memory._bind_claim_id_or_text(  # noqa: SLF001 - the observation leaf's typed binder
                root, state.document, page.body, unit_id, definitions_unavailable=unavailable,
            )
            span = unit_id if bound is None else None
        elif isinstance(unit_id, str):
            bound = observe_memory._bind_unit_id(  # noqa: SLF001 - the observation leaf's typed binder
                root, state.document, unit_id, definitions_unavailable=unavailable,
            )
        if bound is not None:
            unit = state.document.resolve_unit(bound[0], expected_fingerprint=bound[1]).unit
        elif isinstance(span, str):
            claim = observe_memory._span_claim_target(  # noqa: SLF001 - the claim writer's exact span parser
                page.body, span, state.document, {unit.anchor for unit in state.document.units},
            )
            unit = claim.unit
            if unit is None:
                # An unanchored claim has no independent stable ID. Its whole parent is the target.
                return Target((page.path, ""), {**leaf, "path": page.path}, page.content_hash)
        else:
            return None
    if unit is None or not unit.unit_ref:
        return None
    resolved = {**leaf, "path": page.path}
    if leaf.get("span") is None:
        resolved.pop("unit", None)
        resolved["unit_ref"] = unit.unit_ref
        if leaf.get("unit") is not None:
            resolved["expected_hash"] = leaf.get("expected_hash") or page.content_hash
            resolved["expected_fingerprint"] = leaf.get("expected_fingerprint") or unit.fingerprint
    return Target((page.path, unit.unit_ref), resolved, page.content_hash, unit)
