"""State what a save of a text as a Source takes from the vault's registries, as `src/source/original.rs` reads it.

No kind, domain, form or project stands in the engine. It keeps only a text whose words are all registered here, and
every other one, which makes a registry longer, stays Python's.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from . import (
    add,
    commands,
    document_forms,
    indexes,
    layout,
    project_keys,
    save_state_notes,
    sensitivity_classes,
    source_taxonomy,
    vault,
    vocabulary_authority,
    vocabulary_resolution,
)
from .governance import policy
from .vault_store.read import StoreSnapshot, snapshot
from .vocabulary import instances, registry

_ACTIVE = "active"


def _is_flat(vault_root: Path) -> bool:
    """Whether a source is filed by its kind alone (`vocabulary_resolution.SourceDomainBinding.flat`)."""
    return layout.of(vault_root) is layout.Layout.ROOT


def _kind_folder(vault_root: Path, kind: source_taxonomy.Definition) -> Path:
    return vault.kb_root(vault_root) / source_taxonomy.SOURCES_ROOT / kind.path_label


def _inner_folders(vault_root: Path, view: StoreSnapshot, kind: source_taxonomy.Definition) -> tuple[tuple[str, ...], ...]:
    """The folders in the folder of a kind, in the store and on the disk. One of them may hold a domain under another
    name than the registry's, and a stored page may have no file yet."""
    folder = _kind_folder(vault_root, kind)
    try:
        with os.scandir(folder) as entries:
            on_disk = tuple(sorted(entry.name for entry in entries if entry.is_dir()))
    except (FileNotFoundError, NotADirectoryError):
        on_disk = ()
    return view.folders(folder.relative_to(vault_root).as_posix()), on_disk


def _is_named_by_slug(vault_root: Path) -> bool:
    try:
        return vault.derived_filename_style(vault_root, dated=True) == ("slug", None)
    except vault.InvalidSlugError:
        return False


def basis(vault_root: Path, view: StoreSnapshot) -> tuple[object, ...]:
    """The marks of all that `state` is read from.

    The name of a domain's registry in an answer is a hash of the file, so the file itself is a mark, and not only what
    it says.
    """
    from . import save_state

    marks = save_state._registries(vault_root, view)
    overlays = (instances.select(vault_root, spec).overlay(vault_root)
                for spec in (source_taxonomy.KIND_SPEC, document_forms.SPEC))
    kinds = source_taxonomy.load_taxonomy(vault_root).kinds.values()
    return (
        *marks,
        *(save_state._file(vault_root, view, path.relative_to(vault_root).as_posix()) for path in overlays),
        () if _is_flat(vault_root) else tuple(_inner_folders(vault_root, view, kind) for kind in kinds),
        _is_named_by_slug(vault_root),
        policy.load(vault_root).fingerprint,
        registry.generation(),  # last, since the reads above may move it
    )


def _snapshot(vault_root: Path) -> str | None:
    try:
        return vocabulary_resolution._strict_taxonomy(vault_root)[2]
    except vocabulary_resolution.VocabularyResolutionError:
        return None


def _domain_folders(
    vault_root: Path, view: StoreSnapshot, taxonomy: source_taxonomy.SourceTaxonomy, kind: source_taxonomy.Definition,
) -> dict[str, str | None]:
    """The folders of domains that a save files into although the registry names another one, and None for a domain that
    has several. Python chooses among those by their entries, which move with every save."""
    found: dict[str, str | None] = {}
    if _is_flat(vault_root) or not any(places := _inner_folders(vault_root, view, kind)):
        return found
    for key, domain in taxonomy.domains.items():
        held = (
            [name for name in names if vocabulary_resolution._names_domain(name, key, domain.path_label, domain.aliases)]
            for names in places)
        chosen = None if len(next(filter(None, held), ())) > 1 else vocabulary_resolution._projection_folder(
            vault_root, taxonomy, key, _kind_folder(vault_root, kind))
        if chosen != domain.path_label:
            found[key] = chosen
    return found


def _sensitivity(vault_root: Path) -> str | None:
    """What an answer says of a page without a class, or None where an access policy decides it for each page."""
    if not policy.load(vault_root).empty:
        return None
    said = sensitivity_classes.report(vault_root, sensitivity_classes.classify_capture(vault_root, None), rel_path=None)
    # As text, because an answer keeps the order of the fields.
    return json.dumps(said, ensure_ascii=False, separators=(",", ":"))


def state(vault_root: Path) -> dict[str, Any]:
    taxonomy = source_taxonomy.load_taxonomy(vault_root)
    forms = registry.load(instances.select(vault_root, document_forms.SPEC), vault_root)
    chosen = {key: kind for key, kind in taxonomy.kinds.items()
              if kind.status == _ACTIVE and not kind.reserved_path and key not in source_taxonomy.UNCHOSEN_KINDS}
    with snapshot(vault_root) as view:
        folders = {key: _domain_folders(vault_root, view, taxonomy, kind) for key, kind in chosen.items()}
    return {
        "is_sound": taxonomy.readable and not taxonomy.findings and _is_named_by_slug(vault_root)
        and vocabulary_authority.VocabularyAuthority(vault_root).runtime_status().mode == "v1",
        "kinds": {
            key: {
                "folder": kind.path_label,
                "text": taxonomy.category_description(kind.path_label),
                "needs_url": kind.requires_url,
                "has_classes": bool(kind.sensitivity),
                "domain_folders": folders[key],
            } for key, kind in chosen.items()
        },
        "domains": {key: domain.path_label for key, domain in taxonomy.domains.items() if domain.status == _ACTIVE},
        "is_flat": _is_flat(vault_root),
        "snapshot": _snapshot(vault_root),
        "forms": sorted(key for key, form in forms.entries.items() if form.status == _ACTIVE),
        # Python refuses a key in another form, although the registry has it.
        "projects": sorted(filter(project_keys._SLUG_RE.fullmatch, project_keys.load_project_registry(vault_root).keys)),
        "folder_texts": indexes.source_folder_texts(vault_root),
        "unchosen": sorted(add.unclassified_folders(taxonomy)),
        "debt": add._SUGGESTION_KIND,
        "words": save_state_notes.words(),
        "sensitivity": _sensitivity(vault_root),
        "next_action": commands._SAVE_SOURCE_PRESENTED_NEXT,
    }
