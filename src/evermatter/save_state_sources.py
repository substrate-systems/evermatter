"""State what a save of a source takes from the vault's registries and layout, as `src/source/rules.rs` reads it.

No folder and no kind of source stands in the engine. A vault whose registry gives a recap another treatment than the
shipped one is stated as not sound, and the engine gives the call back.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import (
    activation_manifest,
    compiled_history,
    entity_recurrence,
    held_fs,
    homes,
    indexes,
    memory_refs,
    obsidian_links,
    recap_folder,
    save_state_classes,
    save_state_notes,
    sensitivity_classes,
    source_taxonomy,
    vocabulary_authority,
)
from .governance import scrubber
from .kbdir import Layout, bound, managed_join
from .vault import (
    VAULT_SCAN_SKIP_DIR_PREFIXES,
    is_scan_skipped_runtime_name,
    kb_root,
    obsidian_uses_kb_root,
    render_wikilinks_for_vault,
)

if TYPE_CHECKING:
    from .vault_store.read import StoreSnapshot

_SOURCES = "Sources"


def on_disk(vault_root: Path) -> list[str]:
    """The folders of sources that the disk has: an index page lists one with no page in it too.

    A folder that is named like a page is none of them until the store has a page in it (`indexes._loose_index_entries`).
    """
    from .vault_store import ownership

    owns_page = ownership.page_classifier()
    try:
        with os.scandir(kb_root(vault_root) / _SOURCES) as entries:
            return sorted(
                entry.name for entry in entries
                if entry.is_dir(follow_symlinks=False)
                and not entry.name.startswith("_") and not is_scan_skipped_runtime_name(entry.name)
                and not owns_page(managed_join(f"{_SOURCES}/{entry.name}"))
            )
    except FileNotFoundError:
        return []


def census(vault_root: Path, view: StoreSnapshot, areas: indexes._ListingAreas, *counted: Path) -> dict[str, Any]:
    """How many pages the store has in each folder of notes and entities, and of ``counted``.

    The engine compares it with its own store: while it is the same, a count of those pages is too.
    """
    notes = [areas.notes / name for name in (areas.only or {}).get(areas.notes, ())] or [areas.notes]
    folders = [folder.relative_to(vault_root).as_posix() for folder in (*notes, areas.entities, *counted)]
    return {"areas": folders, "folders": {folder: count for _area, folder, count in view.index_folder_counts(folders)}}


def counted(vault_root: Path, view: StoreSnapshot) -> dict[str, Any]:
    """What the store has of all that the rows of notes and entities in the index pages are written from.

    The engine compares it with its own store: while it is the same, those rows are as `listed` found them.
    """
    within = lambda path: path.relative_to(vault_root).as_posix()  # noqa: E731
    areas = indexes._listing_areas(vault_root, indexes._notes_owners(homes.load(vault_root), vault_root))
    pages = [within(areas.entities / "index.md"), *([within(areas.notes / "index.md")] if areas.has_notes_hub else [])]
    index = view.page(managed_join("index.md"))
    return {
        "census": census(vault_root, view, areas),
        "pages": {**dict.fromkeys(pages), **view.page_hashes(pages)},
        "index": index and hashlib.sha256(_standing(index.body.decode()).encode()).hexdigest(),
    }


def _standing(index: str) -> str:
    """The vault's index without what a save of a source writes in it: the recent lines and the row of the sources."""
    head, _header, below = index.partition(indexes.INDEX_RECENT_HEADER)
    end = below.find("\n## ")
    return indexes.SOURCES_COUNT_PATTERN.sub("", head + (below[end:] if end >= 0 else ""), count=1)


def listed(vault_root: Path, _store: sqlite3.Connection) -> dict[str, Any]:
    """Whether Python would leave the rows of notes and entities as they are, and what it found that by."""
    from .vault_store import read

    with read.snapshot(vault_root, join_request=False) as view:
        found = counted(vault_root, view)
    if found["index"] is None:
        return {**found, "is_in_step": False}
    text, _guard = indexes.read_guarded_universal_text(vault_root, kb_root(vault_root) / "index.md")
    # The row of the sources is the engine's own work, and links that are written another way are refused with the page.
    text = indexes._rewrite_sources_count(render_wikilinks_for_vault(text, vault_root), counts={})
    writes, new = indexes.compute_subindex_writes(vault_root, top_index_text=text, include_sources_index=False)
    is_same = new is not None and indexes._rewrite_sources_count(new, counts={}) == text
    return {**found, "is_in_step": is_same and not writes}


def others(vault_root: Path, store: sqlite3.Connection) -> list[str]:
    """The files besides the pages with rows that share their names with a new page, where a link is the shortest text that
    names it (`WikilinkResolver.short_link`): those that a writer's link may name, and those that only an editor lists."""
    if bound().layout is not Layout.ROOT:
        return []
    found = {*save_state_notes.loose(vault_root, store), *save_state_notes.editor(vault_root)["others"]}
    return sorted(filter(obsidian_links.visible, found))


def state(vault_root: Path) -> dict[str, object]:
    folder = recap_folder.shared_folder()
    name = folder.rsplit("/", 1)[-1]
    taxonomy = source_taxonomy.load_taxonomy(vault_root)
    kind = taxonomy.kinds[source_taxonomy.EPISODE_KIND]
    within = lambda path: path.relative_to(vault_root).as_posix()  # noqa: E731
    return {
        "is_sound": kind.path_label == name and not kind.sensitivity
        and vocabulary_authority.VocabularyAuthority(vault_root).runtime_status().mode == "v1",
        "is_inside": obsidian_uses_kb_root(vault_root),
        "manifest": within(activation_manifest.manifest_path(vault_root)),
        "kind": source_taxonomy.EPISODE_KIND,
        "folder": folder,
        "folder_name": name,
        "sources": managed_join(_SOURCES),
        "scratch": {"prefixes": list(VAULT_SCAN_SKIP_DIR_PREFIXES), "probe": held_fs.PROBE_ENTRY_RE.pattern},
        "folder_texts": {name: taxonomy.category_description(name), **indexes.source_folder_texts(vault_root)},
        "other_text": indexes.OTHER_SOURCE_FOLDER_TEXT,
        "sources_index": within(indexes.sources_index_path(vault_root)),
        "index": managed_join("index.md"),
        "log": managed_join("log.md"),
        "history": compiled_history.history_root(),
        "operation": compiled_history.EPISODE_OPERATION,
        "entities": entity_recurrence.entities_prefix(),
        "id_field": memory_refs.ID_FIELD,
        "class_field": sensitivity_classes.FIELD,
        "classes": save_state_classes.state(vault_root),
        "secrets": [
            [list(form.anchors), list(form.also_requires), form.pattern] for form in scrubber.CREDENTIAL_PATTERNS
        ],
    }
