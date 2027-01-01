"""State what a save of a text as an original takes from the vault and its registries, as `src/source/evidence.rs` reads it.

No folder, label, kind of source, domain or file ending stands in the engine. A vault that keeps an original elsewhere
than at its own path, in a shared pool, is stated as not sound, and the engine gives the call back. A media store changes
nothing here: it takes its copy after the save.
"""

from __future__ import annotations

import mimetypes
import shutil
from pathlib import Path
from typing import Any

from . import (
    document_containers,
    evidence_title,
    media_capacity,
    media_engines,
    media_previews,
    media_types,
    original_pool,
    preserve,
    sensitivity_classes,
    source_inspection,
    source_taxonomy,
    state_paths,
    upload_stage,
    vocabulary_authority,
)
from .governance import policy
from .kbdir import managed_join


def endings() -> dict[str, list[str | None]]:
    """The endings of the files that are text to every reader here, each with its media kind and its content type.

    A file that Python inspects, unpacks, previews or listens to after it stored it is not among them.
    """
    found: dict[str, list[str | None]] = {}
    for ending in sorted(media_types._KIND_BY_EXT):
        name = f"a{ending}"
        kind, content_type = media_types.media_type_for(name), mimetypes.guess_type(name)[0]
        is_read_later = media_previews.supports(name) or media_engines.engine_for(kind) not in (None, media_engines.DOCUMENTS)
        is_opened = source_inspection.is_dataset_name(name) or ending in source_inspection.LITERAL_SUFFIXES \
            or document_containers.is_container(name)
        if not is_read_later and not is_opened and (content_type or "text/").startswith("text/"):
            found[ending] = [kind, content_type]
    return found


def _floor(vault_root: Path) -> int | None:
    """The free space below which Python refuses an original, or None for a vault without a floor. The upload floor is for
    a file that comes back from the media store."""
    return None if (floors := media_capacity.floors(vault_root)) is None else floors.hard


def _plain(vault_root: Path) -> bool:
    """Whether a save keeps an original as a file at its own path here."""
    return not original_pool.enabled(vault_root)


def marks(vault_root: Path) -> tuple[object, ...]:
    """What moves when a part of `state` does that no registry holds."""
    return (
        policy.load(vault_root).fingerprint, _plain(vault_root), media_capacity._floor_policy(vault_root),
        shutil.disk_usage(vault_root).total,
    )


def state(vault_root: Path) -> dict[str, Any]:
    taxonomy = source_taxonomy.load_taxonomy(vault_root)
    kind = taxonomy.kinds.get(preserve._sidecar_kind(None))
    label = preserve._ARTIFACT_TREE_LABELS["Evidence"]
    said = sensitivity_classes.disclosure(vault_root, None, declared=()) if policy.load(vault_root).empty else None
    return {
        "is_sound": _plain(vault_root) and kind is not None and not kind.sensitivity
        and vocabulary_authority.VocabularyAuthority(vault_root).runtime_status().mode == "v1",
        "vault": str(vault_root),
        "stage": str(upload_stage.stage_root(vault_root)),
        "floor": _floor(vault_root),
        "credits": str(state_paths.vault_state_dir(vault_root) / "upload-commit-credit.sqlite"),
        "tree": managed_join("Evidence"),
        "tree_name": "Evidence",
        "label": label,
        "tag": label.lower(),
        "kind": preserve._sidecar_kind(None),
        "plain_kinds": sorted(name for name, found in taxonomy.kinds.items() if not found.sensitivity),
        "title_mark": [evidence_title.MARKER_FIELD, evidence_title.MARKER_VALUE],
        "endings": endings(),
        "domains": [
            key for key in taxonomy.domains
            if (found := taxonomy.resolve_domain(key)).key == key and found.status in ("builtin", "registered")
        ],
        "devices": sorted(preserve._WINDOWS_RESERVED_SEGMENTS),
        "basis": sensitivity_classes.BASIS_NONE,
        # As pairs, since the engine's reader does not keep the order of an object. A policy says more, by the page.
        "disclosure": None if said is None else [[name, value] for name, value in said.items()],
    }
