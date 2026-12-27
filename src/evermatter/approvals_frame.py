"""State what the list of approved procedures takes from outside the store and its pages, for the read engine.

``native/read-engine/src/review_state/approvals.rs`` makes the list. No vocabulary stands there: every note type, status, kind
and category that decides a verdict is named here, from the registries that Python itself resolves them with, together
with the hash of each vocabulary file of the vault, so that the engine refuses once one of them has changed. Nothing here
reads the approval key; the frame only says where it is.
"""

from __future__ import annotations

import unicodedata
from pathlib import Path
from typing import Any

from . import (
    access,
    context_roles,
    held_fs,
    layout,
    lifecycle_statuses,
    memory_refs,
    note_types,
    procedure_approval,
    procedure_approval_operation,
    read_engine_client,
    reserved_paths,
    semantic_blocks,
    semantic_index,
    semantic_kinds,
    semantic_language_registry,
    semantic_units,
)
from .activation import BREADTH_SLUG_SUFFIXES, BREADTH_TAGS
from .kbdir import managed_join
from .vault_store import read
from .vocabulary import contract, instances, registry


def approvals_frame_state(vault_root: Path) -> dict[str, Any]:
    """The frame's ``state.approvals``. The frame also carries ``state.read``, the vault's configuration."""
    root = Path(vault_root)
    # The way that the owner's own read of the key takes, so the engine opens the same file from the same anchor.
    route = reserved_paths._owner_anchor(root, procedure_approval.key_path(root), operation="byte read")  # noqa: SLF001
    texts = procedure_approval._FINDING_TEXT  # noqa: SLF001
    return {
        "default_limit": procedure_approval_operation._DEFAULT_LISTING_LIMIT,  # noqa: SLF001
        "max_limit": procedure_approval_operation._MAX_LISTING_LIMIT,  # noqa: SLF001
        "ledger": {
            "anchor": str(root),
            "folders": managed_join(procedure_approval.LEDGER_DIRNAME).split("/"),
        },
        "key": {"anchor": str(route.trust_root), "folders": list(route.held_relative.parts[:-1])},
        # Python opens the key only from an anchor that it can hold, so the engine may too.
        "key_held_fs": read_engine_client.held_fs_available(route.trust_root),
        "key_file": route.held_relative.name,
        "temporary": held_fs.PUBLISH_TEMP_PREFIX,
        "entry_limit": procedure_approval._ENTRY_LIMIT_BYTES,  # noqa: SLF001
        "ref_prefix": memory_refs.REF_PREFIX,
        "ref_prefixes": list(memory_refs.REF_PREFIXES),
        "findings": {
            name: [kind, texts[kind]]
            for name, kind in (
                ("unavailable", procedure_approval.UNAVAILABLE),
                ("unreadable", procedure_approval.UNREADABLE),
                ("foreign", procedure_approval.FOREIGN),
            )
        },
        "pages": _pages(root),
    }


def _pages(root: Path) -> dict[str, Any] | None:
    """What decides whether a page may be approved. None for a vocabulary that the engine has no form for."""
    before = _vocabulary(root)
    if before is None:
        return None
    try:
        stated = _stated(root)
    except (ValueError, OSError):
        return None
    # A file that changed meanwhile could stand here with one hash and be read with another text.
    return None if stated is None or _vocabulary(root) != before else {**stated, "vocabulary": before}


def _vocabulary(root: Path) -> dict[str, str | None] | None:
    """The hash of each vocabulary file of the vault that decides a verdict, or None for one that the store does not serve."""
    held: dict[str, str | None] = {}
    for path in (
        *(spec.overlay(root) for spec in (note_types.SPEC, lifecycle_statuses.SPEC, semantic_language_registry.CATEGORY_SPEC)),
        context_roles.override_path(root),
    ):
        relative = path.relative_to(root).as_posix()
        try:
            meta = read.owned_meta(root, relative)
        except FileNotFoundError:
            held[relative] = None
            continue
        if meta is None:
            return None
        held[relative] = meta.sha256
    return held


def _stated(root: Path) -> dict[str, Any] | None:
    if instances.configuration(root) is not None:
        return None  # each page may then have an instance of the vocabularies of its own
    specs = (note_types.SPEC, lifecycle_statuses.SPEC, semantic_language_registry.CATEGORY_SPEC)
    if any(contract.admission_refusal(root, spec) is not None for spec in specs):
        return None
    types, statuses = note_types.Basis(root), registry.load(lifecycle_statuses.SPEC, root)
    language = semantic_language_registry.load_registry(root)
    if types.loaded_dependency()[0] == registry.UNAVAILABLE or statuses.findings or language._has_error_findings():  # noqa: SLF001
        return None
    # As in the read part (`read_engine_client._access_frame`): the stamp first, so that a file that changes after it
    # differs from that part's stamp, and the rules of the file itself.
    stamp = access.policy_file_stamp(root)
    _fingerprint, tiers, fail_closed = access.unbounded_policy_state(root)
    if fail_closed or not (isinstance(stamp, tuple) or stamp == access.MISSING_POLICY_FINGERPRINT):
        return None
    return {
        "parser": semantic_index.PARSER_VERSION,
        "unicode": unicodedata.unidata_version,
        "compact_kind": semantic_kinds.compact_kind(),
        "max_categories": semantic_units.MAX_CATEGORIES,
        "managed_prefix": managed_join(""),
        "access": list(stamp) if isinstance(stamp, tuple) else None,
        "readonly": list(layout.read_selectors(tuple(tiers["readonly"]))),
        "append_only": sorted(access.append_only_areas()),
        "unplaced_names": ["index.md", "log.md"],  # nosemgrep: ep-word-set -- the two file names in activation.structurally_placed
        "broad_ends": list(BREADTH_SLUG_SUFFIXES),
        "broad_tags": sorted(BREADTH_TAGS),
        "compiled": sorted(
            key for key in types.keys(lambda _type: True) if types.selects(key, note_types.compiled)
        ),
        "statuses": _statuses(root, statuses),
        **_headings(language),
        **_categories(language),
        "method": sorted(context_roles.projection_categories(context_roles.load_roles(root), "method")),
    }


def _statuses(root: Path, statuses: registry.Snapshot) -> dict[str, bool]:
    """Whether a page is live, by the token of each spelling of a status."""
    basis = lifecycle_statuses.Basis(root)
    spelled = {
        registry.token(text)
        for entry in (*registry.load(lifecycle_statuses.SPEC, None).entries.values(), *statuses.entries.values())
        for text in (entry.key, entry.label, *entry.aliases)
    }
    return {token: basis.classify(token).live for token in spelled if token}


def _is_scoped(resolution: semantic_language_registry.LabelResolution) -> bool:
    definition = resolution.definition
    return definition is not None and bool(definition.projects or definition.page_types)


def _headings(language: semantic_language_registry.SemanticLanguageRegistry) -> dict[str, Any]:
    """The kind that each heading opens, by both keys that ``semantic_blocks._resolve_block_type`` looks one up by."""
    normal, compact = semantic_language_registry.normalize_label, semantic_kinds.compact_kinds()
    aliases, kinds = semantic_kinds.heading_aliases(), semantic_kinds.block_kinds()
    spelled = {
        *map(normal, aliases), *language.core_kinds,
        *semantic_language_registry._vault_heading_forms(language),  # noqa: SLF001
        *language.kind_aliases,
    }
    found = {label: language.resolve_heading(label) for label in spelled}
    return {
        "written_headings": {
            label: semantic_blocks.normalize_block_type(label)
            for label in {*aliases, *kinds} if aliases.get(label, label) in kinds
        },
        "headings": {
            label: resolution.resolved for label, resolution in found.items()
            if resolution.resolved is not None and semantic_blocks.normalize_label(resolution.resolved) not in compact
        },
        "scoped_headings": sorted(label for label, resolution in found.items() if _is_scoped(resolution)),
    }


def _categories(language: semantic_language_registry.SemanticLanguageRegistry) -> dict[str, Any]:
    """The category that each known spelling names. Any other spelling names itself."""
    spelled = {
        *language.core_categories, *language.core_category_aliases, *language.categories, *language.category_aliases,
    }
    found = {label: language.resolve_category(label) for label in map(semantic_language_registry.normalize_label, spelled)}
    return {
        "categories": {
            label: resolution.resolved for label, resolution in found.items() if resolution.status != "unregistered"
        },
        "scoped_categories": sorted(label for label, resolution in found.items() if _is_scoped(resolution)),
    }
