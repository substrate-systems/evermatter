"""The ``state.drift`` part of the read engine's frame: how the vault names its pages by their titles.

The engine holds no type and no naming choice of its own. Each value here comes from the function or constant that
``name_drift.listing`` itself uses, so the two cannot drift apart; ``native/read-engine/src/drift/mod.rs`` names what it
does with each. The frame also carries ``state.search``, by whose digests the engine proves that the types here are those
of its snapshot, so build that part first. Nothing here is a verdict on a page.
"""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path
from typing import Any


def _naming(root: Path, style: str) -> dict[str, Any]:
    from . import layout, structure_promotion, vault

    return {
        "reserved": "".join(sorted(vault._RESERVED_FILENAME_CHARS)),  # noqa: SLF001
        "link_marks": "".join(sorted(vault.LINK_FILENAME_REFUSED)),
        "devices": sorted(vault._RESERVED_DEVICE_NAMES),  # noqa: SLF001
        "max_chars": vault.SLUG_MAX_LENGTH,
        "max_bytes": vault.MAX_FILENAME_BYTES,
        "breadth": sorted(structure_promotion.BREADTH_SLUG_SUFFIXES),
        # `title_occupancy.TitleCheck.vault_wide`.
        "is_vault_wide": style == "title" and layout.of(root) is layout.Layout.ROOT,
    }


def _rules(root: Path) -> dict[str, Any] | None:
    """How a title names a page, or None where the vault's own choice is none that Python takes."""
    from . import find_corpus, note_types, vault

    try:
        style, _warning = vault.derived_filename_style(root)
    except ValueError:
        return None
    basis = note_types.Basis(root)
    return {
        "types": {
            "titled": sorted(basis.keys(note_types.titled_name)),
            # `slug` is the closed stem kind without a date (`relocate._date_prefix`).
            "dated": sorted(basis.keys(lambda kind: note_types.titled_name(kind) and kind.stem != "slug")),
            "captured": sorted(basis.keys(note_types.captured_source)),
        },
        "navigation": sorted(find_corpus.NAVIGATION_BASENAMES),
        "style": style,
        "unnamed": vault.slugify_title(""),
        "naming": _naming(root, style),
        "unicode": unicodedata.unidata_version,
        "skipped": sorted(vault.VAULT_SCAN_SKIP_DIRS),
    }


def drift_frame_state(vault_root: str | os.PathLike[str]) -> dict[str, Any]:
    """The frame's ``state.drift``, for the caller and the surface that are bound now."""
    from . import context_refs, find_corpus, kbdir, name_drift, vault

    root = Path(vault_root)
    reference = name_drift.item_ref(root)
    return {
        "rules": _rules(root),
        "corpus": {
            "excluded": sorted(find_corpus.EXCLUDED_DIR_NAMES),
            "batches": list(find_corpus.EXCLUDED_DIR_PREFIXES),
            "untitled": sorted(vault.VAULT_SCAN_SKIP_DIRS),
            "staged": kbdir.IMPORT_STAGE_DIRNAME,
        },
        "remembered": name_drift._refusals(root),  # noqa: SLF001
        "refs": {
            "sources": kbdir.managed_join("Sources/"),
            "source": context_refs.source_ref(""),
            "vault": context_refs.vault_ref(""),
        },
        "item": {
            "anchor": name_drift.anchor_path(),
            "reference": reference,
            "call": None if reference is None else name_drift.relocate_call(review_ref=reference),
        },
        "limits": {"default": name_drift.DEFAULT_PAGE_SIZE, "most": name_drift.MAX_PAGE_SIZE},
    }
