"""The ``state.reclass`` part of the read engine's frame: what the preview of a source's new kind or domain reads.

The engine holds no kind and no domain of its own. Each value here comes from the function or constant that
``reclassify_source._propose`` itself uses, so the two cannot drift apart. The engine compares the digest of the vault's
registry with its own snapshot, so a registry that changes in between gives the call back. The frame also carries
``state.search``, whose checks of the derived rows the preview shares. Nothing here is a verdict on a page.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

#: How often the registry is read again when it changes during a read.
_ATTEMPTS = 3


def _overlays(root: Path) -> list[dict[str, str | None]] | None:
    """The vault's registry files with the digest of their stored bytes, or None where the store does not hold them."""
    from . import source_taxonomy
    from .vault_store import read as store_read
    from .vocabulary import instances

    paths = sorted({
        instances.selected_overlay(root, spec) for spec in (source_taxonomy.KIND_SPEC, source_taxonomy.DOMAIN_SPEC)
    })
    if not all(store_read.serves_many(root, paths).values()):
        return None
    with store_read.snapshot(root) as view:
        metas = view.page_metas(paths)
    return [{"path": path, "sha256": metas[path].sha256 if path in metas else None} for path in paths]


def _axis(
    definitions: Mapping[str, Any], aliases: Mapping[str, str],
    read: Callable[[str], Any], write: Callable[[str], Any],
) -> dict[str, Any]:
    """What each spelling resolves to for a reader and for a writer, and the folder of each key."""
    from . import vocabulary_resolution

    for definition in definitions.values():
        vocabulary_resolution._require_bounded_destination(definition.path_label)  # noqa: SLF001
    return {
        "spellings": {
            spelling: {"read": read(spelling).key, "write": write(spelling).key}
            for spelling in sorted({*definitions, *aliases})
        },
        "folders": {
            key: {
                "name": definition.path_label,
                "fold": vocabulary_resolution._fold(definition.path_label),  # noqa: SLF001
                "aliases": list(definition.aliases),
            }
            for key, definition in definitions.items()
        },
    }


def _taxonomy(root: Path) -> dict[str, Any] | None:
    """Both axes as the preview resolves them, or None where the reader and the writer do not see one vocabulary."""
    from . import source_taxonomy, vocabulary_resolution

    lenient = source_taxonomy.load_taxonomy(root)
    is_strict = True
    try:
        strict = vocabulary_resolution._strict_taxonomy(root)[0]  # noqa: SLF001
    except vocabulary_resolution.VocabularyResolutionError as error:
        if error.code != "INVALID_DOMAIN_TAXONOMY":
            return None
        is_strict = False
    else:
        if any(
            dict(getattr(strict, name)) != dict(getattr(lenient, name))
            for name in ("kinds", "domains", "kind_aliases", "domain_aliases")
        ):
            return None
    try:
        kinds = _axis(lenient.kinds, lenient.kind_aliases, lenient.resolve_kind, lenient.resolve_kind_for_write)
        domains = _axis(
            lenient.domains, lenient.domain_aliases, lenient.resolve_domain, lenient.resolve_domain_for_write)
    except (source_taxonomy.TaxonomyError, vocabulary_resolution.VocabularyResolutionError):
        return None
    return {
        "strict": is_strict,
        "kinds": kinds,
        "domains": domains,
        "unclassified": source_taxonomy.UNCLASSIFIED_KIND,
        "unchosen": sorted(source_taxonomy.UNCHOSEN_KINDS),
        "reserved": sorted(source_taxonomy.reserved_path_kinds()),
        "sources": source_taxonomy.SOURCES_ROOT,
        "key": {
            "pattern": source_taxonomy._KEY_RE.pattern,  # noqa: SLF001
            "most": source_taxonomy.MAX_KEY_LENGTH,
            "devices": sorted(source_taxonomy._RESERVED_DEVICE_NAMES),  # noqa: SLF001
        },
    }


def _registry(root: Path) -> dict[str, Any]:
    """The registry files and what they say, both of one moment."""
    for _attempt in range(_ATTEMPTS):
        overlays = _overlays(root)
        if overlays is None:
            break
        taxonomy = _taxonomy(root)
        if overlays == _overlays(root):
            return {"overlays": overlays, "taxonomy": taxonomy}
    return {"overlays": [], "taxonomy": None}


def reclass_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The frame's ``state.reclass``."""
    from . import (
        access,
        file_watcher,
        lexstore,
        original_pool,
        originals,
        preserve,
        query_data,
        reclassification_preview,
        reclassify_source,
    )
    from .governance import raw_protection

    root = Path(vault_root)
    _fingerprint, tiers, _closed = access.unbounded_policy_state(root)
    return {
        "operation": reclassify_source._PREVIEW_CALL["operation"],  # noqa: SLF001
        # A watched vault of files previews in jobs, which stay Python's.
        "managed": file_watcher.observing_inbound_recovery_stop(root) is not None,
        "registry": _registry(root),
        "scope": reclassify_source._REFUSAL_SCOPE,  # noqa: SLF001
        "moves": {
            "mention": reclassify_source.MENTION_FORM,
            "searchable": lexstore._usable(),  # noqa: SLF001
            # An original may then stand for a file that is not at its path.
            "originals_apart": original_pool.enabled(root) or originals.binding_for(root) is not None,
            "notes_suffix": preserve.MARKDOWN_NOTES_SUFFIX,
            "protected": raw_protection.PREFIX,
            "shuts": bool(tiers["readonly"]),
        },
        "limits": {
            "pages": reclassification_preview._INLINE_CANDIDATES,  # noqa: SLF001
            "page_bytes": reclassify_source._INLINE_MARKDOWN_BYTES,  # noqa: SLF001
            "reply_bytes": query_data.MAX_RESPONSE_BYTES,
        },
    }
