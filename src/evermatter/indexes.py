"""Index/log update routines for SKILL.md rule 7 enforcement.

`add` calls into here to compute the new contents of:
- `Sources/index.md` (bump By-type count + prepend Recent-captures bullet)
- `<managed root>/index.md` (prepend Recent-activity cap-50 + bump Counts line)
- `log.md` (prepend most-recent-first entry)

Each function returns a PlannedWrite-ready string; nothing is written here.
The caller batches them with the source file into a single atomic write.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from . import (
    call_spans,
    homes,
    kbdir,
    markdown_regions,
    markdown_relations,
    note_types,
    obsidian_links,
)
from .entity_types import EntityTypeRegistry, core_registry, load_entity_types
from .kbdir import is_managed_root_name, managed_join, managed_relative
from .vault import (
    PathGuard,
    PlannedWrite,
    document_newline,
    escape_wikilinks_for_log,
    is_scan_skipped_runtime_name,
    kb_root,
    markdown_lf,
    obsidian_uses_kb_root,
    read_guarded_text,
    render_wikilink_target,
    render_wikilinks_for_vault,
    vault_name_key,
)

log = logging.getLogger(__name__)

RECENT_ACTIVITY_CAP = 50

BY_TYPE_HEADER = "## By type"
SOURCES_BY_TYPE_HEADER = BY_TYPE_HEADER
SOURCES_RECENT_HEADER = "## Recent captures"
INDEX_RECENT_HEADER = "## Recent activity"
INDEX_COUNTS_HEADER = "## Counts"
NOTES_BY_TYPE_HEADER = BY_TYPE_HEADER
LOG_SEPARATOR = "\n---\n"


def sources_index_path(vault_root: Path) -> Path:
    return kb_root(vault_root) / "Sources" / "index.md"


def _rewritten_in_place(text: str, rewrite: Callable[[str], str]) -> str:
    r"""Run an LF-only section rewriter without changing the document's endings.

    Every splice in this module is written against LF: `find("\n## ")`,
    `"\n".join(rows)`, `lstrip("\n")`. Handing one of them CRLF text does not
    fail loudly. `find("\n## ")` still matches the LF half of the pair, the
    surrounding `rstrip()` eats the `\r`, and the regenerated rows come back
    LF-only -- so the document ends up with mixed line endings and a blank line
    silently consumed.

    The damage is not confined to cosmetics. These rewriters are also the
    change detector: the caller writes only `if new != base`. A rewriter that
    re-emits different bytes for an index that needed no change makes every
    maintenance pass rewrite every index on a CRLF vault, while the report the
    user reads says nothing was rewritten. Normalizing in and restoring out
    keeps "nothing to do" byte-identical, which is what makes that comparison
    mean anything.
    """
    newline = document_newline(text)
    rewritten = rewrite(text.replace("\r\n", "\n").replace("\r", "\n"))
    if newline == "\n":
        return rewritten
    return rewritten.replace("\n", newline)


@dataclass
class IndexUpdate:
    sources_index_content: str
    top_index_content: str
    log_content: str
    trim_note: str | None  # populated if Recent activity cap-50 trimmed entries
    # Each guard binds the exact bytes its content was derived from.
    sources_index_guard: PathGuard
    top_index_guard: PathGuard
    log_guard: PathGuard
    #: What the reply says of each listing that was missing and is built again, by the page's path.
    rebuilt: dict[Path, str]


def read_guarded_universal_text(vault_root: Path, path: Path) -> tuple[str, PathGuard]:
    """Guarded text with universal newlines, the text `Path.read_text` returns."""
    text, guard = read_guarded_text(vault_root, path)
    return text.replace("\r\n", "\n").replace("\r", "\n"), guard


def read_listing_universal_text(vault_root: Path, page: Path) -> tuple[str, PathGuard, str | None]:
    """`needed_pages.read_listing` with universal newlines."""
    from . import needed_pages

    text, guard, note = needed_pages.read_listing(vault_root, page)
    return text.replace("\r\n", "\n").replace("\r", "\n"), guard, note


def _landing_resolver(vault_root: Path, landing: str):
    """A writer's resolver that holds the page about to land, so a `root` vault links it in its shortest form.

    A `nested` vault renders no shorter form and needs none.
    """
    if kbdir.bound().layout is not kbdir.Layout.ROOT:
        return None
    from . import find

    resolver = find.writer_resolver_snapshot(vault_root)
    resolver.add_pending(landing)
    return resolver


def compute_updates(
    vault_root: Path,
    *,
    source_type: str,
    folder_title: str,  # e.g., "Articles", "Papers"
    folder_description: str,  # e.g., "captured web/PDF content"
    rel_source_path: str,  # vault-relative, e.g. "<managed root>/Sources/Papers/2026-05-18-foo"
    date_iso: str,
    activity_summary: str,
    log_entry_body: str,
    stamp_iso: str | None = None,
    source_counts: Mapping[str, int] | None = None,
) -> IndexUpdate:
    """Build the new contents of Sources/index.md, top-level index.md, and log.md.

    `rel_source_path` should be the vault-relative path WITHOUT `.md` (wikilink form).
    `activity_summary` is the one-liner that appears in the top index's Recent
    activity bullet AND in the log entry's body.

    `date_iso` is the calendar day: it names index rows and the human-facing
    Recent-activity bullet, where a time would be noise. `stamp_iso` is the
    recorded instant for the `log.md` heading, which is what makes several
    writes on one day orderable. It defaults to `date_iso` so callers that
    genuinely only have a day keep their existing behaviour.

    `source_counts`, when supplied, includes the caller's planned Source.
    The snapshot stays local to this update.
    """
    kb = kb_root(vault_root)
    sources_dir = kb / "Sources"
    sources_index = sources_index_path(vault_root)
    top_index = kb / "index.md"
    log_file = kb / "log.md"

    counts = _count_sources(sources_dir, vault_root=vault_root) if source_counts is None else dict(source_counts)
    from . import needed_pages

    sources_index_text, sources_index_guard, sources_note = read_listing_universal_text(vault_root, sources_index)
    top_index_text, top_index_guard, top_note = needed_pages.read_listing(vault_root, top_index)
    log_text, log_guard, log_note = read_listing_universal_text(vault_root, log_file)

    sources_index_new = _update_sources_index(
        sources_index_text,
        folder_title=folder_title,
        folder_description=folder_description,
        counts=counts,
        date_iso=date_iso,
        rel_source_path=rel_source_path,
        vault_root=vault_root,
    )

    top_index_new, trim_note = _update_top_index(
        top_index_text,
        counts=counts,
        date_iso=date_iso,
        activity_summary=activity_summary,
    )

    log_new = _update_log(
        log_text,
        date_iso=stamp_iso or date_iso,
        rel_source_path=rel_source_path,
        log_entry_body=log_entry_body
        + (f"\n\n{trim_note}" if trim_note else ""),
    )

    resolver = _landing_resolver(vault_root, rel_source_path)
    return IndexUpdate(
        sources_index_content=render_wikilinks_for_vault(sources_index_new, vault_root, resolver=resolver),
        top_index_content=top_index_new,
        log_content=render_wikilinks_for_vault(log_new, vault_root, resolver=resolver),
        trim_note=trim_note,
        sources_index_guard=sources_index_guard,
        top_index_guard=top_index_guard,
        log_guard=log_guard,
        rebuilt={
            page: note
            for page, note in ((sources_index, sources_note), (top_index, top_note), (log_file, log_note)) if note
        },
    )


def _count_markdown_pages(
    root: Path,
    *,
    skip_underscore_dirs: bool = False,
    keep: Callable[[str], bool] | None = None,
    on_error: Callable[[OSError], None] | None = None,
) -> int:
    """Non-index `*.md` entries under `root`, recursively, in one scandir pass.

    The same set `root.rglob("*.md")` minus `index.md` yields (symlinked
    directories are not descended; a directory named `*.md` is counted and
    descended), without a `stat` per entry: this runs inside the commit of
    every write, so its cost is the write's hold time.

    `keep`, when given, receives each page's path as scanned and decides
    whether it counts, so a caller can count only what its audience may see.
    `on_error` reports incomplete reads without changing legacy best-effort counts.
    """
    count = 0
    pending = [os.fspath(root)]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if (
                        entry.name.endswith(".md")
                        and entry.name != "index.md"
                        and (keep is None or keep(entry.path))
                    ):
                        count += 1
                    # A directory named `x.md` is counted above and still descended.
                    if entry.is_dir(follow_symlinks=False) and not (
                        skip_underscore_dirs and entry.name.startswith("_")
                    ):
                        pending.append(entry.path)
        except OSError as error:
            if on_error is not None:
                on_error(error)
            continue
    return count


def _stored_index_folders(
    *directories: Path,
    on_error: Callable[[OSError], None] | None = None,
    vault_root: Path | None = None,
    only: Mapping[Path, tuple[str, ...]] | None = None,
    keep: Callable[[str], bool] | None = None,
) -> dict[Path, dict[str, int]] | None:
    """Direct page counts by folder, combining store rows with the loose disk entries.

    ``vault_root`` is the vault that holds the directories. A caller that has no vault leaves it out, and
    a `nested` layout then finds it from the path: the first directory sits in the wrapper folder. A `root`
    layout has no wrapper to find it by, so such a caller reads files.

    ``only`` narrows a directory to those folders of it (names relative to it). A caller whose directory
    is the managed root of a `root` vault, which holds every area, asks for its own.

    With ``keep``, only the vault-relative paths it admits count, and a folder that holds none of them is absent.
    """
    from .vault_store import mode, read

    if vault_root is None:
        if not is_managed_root_name(directories[0].parent.name):
            return None  # Standalone directory counters have no vault whose mode they can inspect.
        vault_root = directories[0].parents[1]
    root = vault_root
    if not mode.store_mode_for_reads(root):
        return None
    only = only or {}
    counts: dict[Path, dict[str, int]] = {directory: {} for directory in directories}
    # Each slice is a folder the store is asked about: a whole directory, or one of its `only` folders.
    slices: list[tuple[Path, str, Path]] = []
    loose_pages: dict[Path, set[str]] = {directory: set() for directory in directories}
    for directory in directories:
        below = directory.relative_to(root).as_posix()
        base = "" if below == "." else below + "/"
        for name in only.get(directory) or ("",):
            slice_dir = directory / name if name else directory
            prefix = base + (name + "/" if name else "")
            slices.append((directory, name, slice_dir))
            folders, pages = _loose_index_entries(slice_dir, prefix, on_error)
            if keep is not None:
                pages = {page for page in pages if keep(prefix + page)}
                # A folder shows only through a page that the caller may read; its ancestors are added below.
                folders = {page.rpartition("/")[0] for page in pages} - {""}
            head = name + "/" if name else ""
            direct = counts[directory]
            direct.update(dict.fromkeys((head + folder for folder in folders), 0))
            if name and slice_dir.is_dir() and (keep is None or pages):
                # The scan reports what the folder holds, not the folder: an existing folder is a folder.
                direct[name] = 0
            loose_pages[directory].update(base + head + page for page in pages)

    area_paths = tuple(
        slice_dir.relative_to(root).as_posix() for _, _, slice_dir in slices
    )
    with read.snapshot(root) as view:
        by_prefix = {path + "/": (directory, name) for path, (directory, name, _) in zip(area_paths, slices, strict=True)}
        for prefix, parent, count in view.index_folder_counts(area_paths, keep):
            directory, name = by_prefix[prefix]
            relative = parent[len(prefix):].removesuffix("/")
            counts[directory][f"{name}/{relative}".strip("/") if name else relative] = count
        for directory in directories:
            direct = counts[directory]
            below = directory.relative_to(root).as_posix()
            base = "" if below == "." else below + "/"
            for folder in tuple(direct):
                parent = folder.rpartition("/")[0]
                while parent and parent not in direct:
                    direct[parent] = 0
                    parent = parent.rpartition("/")[0]
            # The index also counts folders named like pages, including those only in the store.
            loose_pages[directory].update(
                base + folder for folder in direct
                if folder.endswith(".md") and folder.rsplit("/", 1)[-1] != "index.md"
            )
        # Counts used to be over the union of stored and loose paths. Count a loose path only
        # once when it matches a stored page, for example a directory named like that page.
        everything = set().union(*loose_pages.values())
        held = view.held_pages(everything) if everything else set()
    for directory in directories:
        below = directory.relative_to(root).as_posix()
        base = "" if below == "." else below + "/"
        direct = counts[directory]
        for page in loose_pages[directory] - held:
            parent = page[len(base):].rpartition("/")[0]
            direct[parent] = direct.get(parent, 0) + 1
    return counts


def _loose_index_entries(
    directory: Path, prefix: str, on_error: Callable[[OSError], None] | None,
) -> tuple[set[str], set[str]]:
    from .vault_store import ownership

    folders = set()
    pages = set()
    owns_page = ownership.page_classifier()
    pending = [(os.fspath(directory), "")]
    while pending:
        current, parent = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    rel = parent + entry.name
                    if owns_page(prefix + rel):
                        continue
                    if entry.name.endswith(".md") and entry.name != "index.md":
                        pages.add(rel)
                    if entry.is_dir(follow_symlinks=False):
                        folders.add(rel)
                        pending.append((entry.path, rel + "/"))
        except FileNotFoundError:
            continue
        except OSError as error:
            # Nested file counts already tolerate an unreadable directory.
            if on_error is not None:
                on_error(error)
            continue
    return folders, pages


def _count_sources(
    sources_dir: Path,
    *,
    on_error: Callable[[OSError], None] | None = None,
    stored_folders: Mapping[str, int] | None = None,
    vault_root: Path | None = None,
) -> dict[str, int]:
    """Per top-level source-type count, including themed nested folders."""
    if stored_folders is None:
        stored = _stored_index_folders(sources_dir, on_error=on_error, vault_root=vault_root)
        if stored is not None:
            stored_folders = stored[sources_dir]
    if stored_folders is not None:
        out = {
            name: 0 for name in stored_folders
            if name and "/" not in name and not name.startswith("_")
            and not is_scan_skipped_runtime_name(name)
        }
        for parent, count in stored_folders.items():
            first, _, nested = parent.partition("/")
            if first in out and not any(part.startswith("_") for part in nested.split("/")):
                out[first] += count
        return out
    out: dict[str, int] = {}
    try:
        entries = list(sources_dir.iterdir())
    except FileNotFoundError:
        return out
    except OSError as error:
        if on_error is None:
            raise
        on_error(error)
        return out
    for sub in entries:
        # A batch workspace or a capability probe's scratch is runtime state, not a source
        # type; it can vanish between the listing and the stat below.
        if sub.name.startswith("_") or is_scan_skipped_runtime_name(sub.name):
            continue
        try:
            if not stat.S_ISDIR(sub.stat().st_mode):
                continue
        except FileNotFoundError:
            # Removed after the listing, such as a publish temp beside `index.md`: nothing
            # to count, as for a missing Sources folder above.
            continue
        except OSError as error:
            if on_error is None:
                raise
            on_error(error)
            continue
        out[sub.name] = _count_markdown_pages(
            sub, skip_underscore_dirs=True, on_error=on_error
        )
    return out


@dataclass(frozen=True, slots=True)
class _NotesOwner:
    """A Notes folder that one Counts row and one section of `Notes/index.md` report."""

    #: The folder's segments below Notes, as registered.
    parts: tuple[str, ...]
    #: The token of the folder's `- Notes (<token>): N` row.
    token: str
    #: The section titles that name the folder, preferred first.
    titles: tuple[str, ...]
    #: Set for a home or a promoted type, whose section this module writes when it is missing.
    description: str | None = None
    active: bool = True


def _notes_owners(
    home_set: homes.HomeSet | None, vault_root: Path | None = None
) -> tuple[_NotesOwner, ...]:
    """The shipped and promoted compiled types' folders, then the vault's homes."""
    owners = [
        _NotesOwner(
            note_types.folder_below_notes(str(note_type.folder)),
            note_type.index_row or note_type.key,
            (note_types.folder_below_notes(str(note_type.folder))[-1],),
        )
        for note_type in note_types.shipped(note_types.compiled)
    ]
    shipped_keys = {note_type.key for note_type in note_types.shipped(note_types.compiled)}
    if vault_root is not None:
        # The index is owner-produced shared state, so the owner's admitted overlay adds
        # each promoted compiled type's folder as its own row and section.
        basis = note_types.Basis(vault_root, owner_local=True)
        for key in basis.keys(note_types.compiled):
            if key in shipped_keys:
                continue
            resolved = basis.resolve(key).note_type
            if resolved is None or not isinstance(resolved.folder, str):
                continue
            owners.append(
                _NotesOwner(
                    note_types.folder_below_notes(resolved.folder),
                    resolved.index_row or key,
                    (note_types.folder_below_notes(resolved.folder)[-1],),
                    # A promoted type's folder gets its own section, as a home does.
                    description=resolved.description,
                )
            )
    for home in home_set.homes if home_set is not None else ():
        owners.append(
            # Count identities separate home keys from the shipped type-row protocol.
            _NotesOwner(
                home.parts, f"home:{home.key}", (home.label, home.parts[-1]),
                home.description, home.active,
            )
        )
    return tuple(owners)


def compiled_area_folders(vault_root: Path) -> tuple[str, ...]:
    """The outermost folder of each compiled area, relative to the managed root.

    These are the shipped compiled types' areas and the vault's homes, each below the compiled parent
    of the layout (`Notes/` in `nested`, none in `root`). A caller that counts or lists the compiled
    pages of a vault reads them here instead of spelling a parent folder.
    """
    parent = note_types.compiled_parent()
    return tuple(dict.fromkeys(
        "/".join((*parent, owner.parts[0]))
        for owner in _notes_owners(homes.load(vault_root), vault_root)
    ))


def _owner_of(owners: tuple[_NotesOwner, ...], parts: tuple[str, ...]) -> _NotesOwner | None:
    """The deepest owner whose folder holds `parts`, so a nested home counts its own pages."""
    folded = tuple(part.casefold() for part in parts)
    best: _NotesOwner | None = None
    for owner in owners:
        own = tuple(part.casefold() for part in owner.parts)
        if folded[: len(own)] == own and (best is None or len(own) > len(best.parts)):
            best = owner
    return best


def _compiled_areas_only(owners: tuple[_NotesOwner, ...]) -> tuple[str, ...] | None:
    """The folders of the managed root that hold compiled areas, or None when the compiled parent holds them.

    A layout with no compiled parent (`root`) counts from the managed root, which holds every area,
    so a stored listing is narrowed to these folders.
    """
    if note_types.compiled_parent():
        return None
    return tuple(dict.fromkeys(owner.parts[0] for owner in owners))


def _count_notes(
    notes_dir: Path, *, home_set: homes.HomeSet | None = None,
    stored_folders: Mapping[str, int] | None = None,
    vault_root: Path | None = None,
) -> dict[str, int]:
    """Per-folder compiled-note count, recursing into project/domain/medium subfolders.

    Returns a dict keyed by the token of each folder's `index.md` Counts row: the type's
    row for a shipped type folder (e.g. "research", "insight", "production-log") and the
    home's key for a home. A page counts once, under the deepest folder that owns it.
    Excludes index.md files and any folder starting with "_".

    ``notes_dir`` is the compiled parent. A layout with no compiled parent (`root`) passes the managed
    root, which holds every area, so the stored listing is narrowed to the compiled areas.
    """
    if stored_folders is None:
        only = _compiled_areas_only(_notes_owners(home_set, vault_root))
        stored = _stored_index_folders(
            notes_dir, vault_root=vault_root, only=None if only is None else {notes_dir: only}
        )
        if stored is not None:
            stored_folders = stored[notes_dir]
    if stored_folders is not None:
        owners = tuple(
            owner for owner in _notes_owners(home_set, vault_root)
            if "/".join(owner.parts) in stored_folders
        )
        out = {owner.token: 0 for owner in owners}
        for folder, count in stored_folders.items():
            if count and (owner := _owner_of(owners, tuple(folder.split("/")))) is not None:
                out[owner.token] += count
        return out
    out: dict[str, int] = {}
    if not notes_dir.is_dir():
        return out
    owners = _notes_owners(home_set, vault_root)
    inclusive = [
        (owner, _count_markdown_pages(notes_dir.joinpath(*owner.parts)))
        for owner in owners
        if notes_dir.joinpath(*owner.parts).is_dir()
    ]
    out = {owner.token: pages for owner, pages in inclusive}
    for owner, pages in inclusive:
        enclosing = _owner_of(tuple(o for o in owners if o is not owner), owner.parts[:-1])
        if enclosing is not None and enclosing.token in out:
            out[enclosing.token] -= pages
    return out


def _update_sources_index(
    text: str,
    *,
    folder_title: str,
    folder_description: str,
    counts: dict[str, int],
    date_iso: str,
    rel_source_path: str,
    vault_root: Path | None = None,
) -> str:
    """Bump the By-type count row and prepend a Recent-captures bullet.

    If a row for `folder_title` doesn't exist (auto-created folder), inject one
    in alphabetical position under "## By type".
    """
    text = _replace_by_type_section(
        text,
        folder_title=folder_title,
        folder_description=folder_description,
        counts=counts,
        vault_root=vault_root,
    )
    text = _prepend_recent_capture(text, date_iso=date_iso, rel_source_path=rel_source_path)
    return text


#: Descriptions for the folders that existed before the source taxonomy became
#: an open vocabulary, kept verbatim so upgrading keeps each existing row's
#: description. Everything beyond these is described by the taxonomy registry, so
#: a kind Evermatter never shipped still gets a real description — this table is no
#: longer a vocabulary, and nothing should be added to it.
_LEGACY_FOLDER_DESCRIPTIONS: dict[str, str] = {
    "Articles": "captured web/PDF content",
    "Sessions": "pasted Claude/conversation transcripts",
    "Books": "book notes/excerpts",
    "Papers": "academic papers",
    "Videos": "captured video transcripts/notes",
    "Other": "miscellaneous captures",
    "Imported": "copied legacy-vault material with provenance",
}


def _registry_descriptions(vault_root: Path | None) -> dict[str, str]:
    """Registry-declared folder descriptions; never fails an index write."""
    if vault_root is None:
        return {}
    try:
        from .source_taxonomy import load_taxonomy

        return load_taxonomy(vault_root).category_descriptions()
    except Exception:  # noqa: BLE001 — a description is never worth a failed write
        log.debug("source-taxonomy descriptions unavailable", exc_info=True)
        return {}


#: What the list says of a folder of sources that nothing describes.
OTHER_SOURCE_FOLDER_TEXT = "captured material"


def source_folder_texts(vault_root: Path | None) -> dict[str, str]:
    """What the index of sources says of each folder that the registry or this module describes."""
    return {**_registry_descriptions(vault_root), **_LEGACY_FOLDER_DESCRIPTIONS}


def _replace_by_type_section(
    text: str,
    *,
    folder_title: str,
    folder_description: str,
    counts: dict[str, int],
    vault_root: Path | None = None,
) -> str:
    """Rewrite the entire By-type list from disk counts so we don't drift."""
    rows: list[str] = []
    known_descriptions = {folder_title: folder_description, **source_folder_texts(vault_root)}

    for name in sorted(counts.keys()):
        desc = known_descriptions.get(name, OTHER_SOURCE_FOLDER_TEXT)
        # A folder has no page, so a `[[Sources/<name>/]]` link resolves to nothing: the row names the folder.
        rows.append(f"- {name} — {desc} ({counts[name]})")

    new_block = SOURCES_BY_TYPE_HEADER + "\n\n" + "\n".join(rows) + "\n"
    return _replace_section(text, SOURCES_BY_TYPE_HEADER, new_block, next_h2_or_end=True)


def _capped(bullets: list[str]) -> tuple[list[str], list[str]]:
    """The newest `RECENT_ACTIVITY_CAP` bullets of a recent list, and the ones that drop off."""
    return bullets[:RECENT_ACTIVITY_CAP], bullets[RECENT_ACTIVITY_CAP:]


def _prepend_recent_capture(text: str, *, date_iso: str, rel_source_path: str) -> str:
    """Insert a new bullet at the top of the Recent captures list, keeping the newest `RECENT_ACTIVITY_CAP`.

    An uncapped list grew with every Source, and each write re-read and re-parsed all of it.
    """
    entry = f"- {date_iso} — [[{rel_source_path}]]"
    header_idx = text.find(SOURCES_RECENT_HEADER)
    if header_idx == -1:
        # No Recent captures section — append one at the end.
        return text.rstrip() + "\n\n" + SOURCES_RECENT_HEADER + "\n\n" + entry + "\n"
    section_end = text.find("\n## ", header_idx + len(SOURCES_RECENT_HEADER))
    if section_end == -1:
        section_end = len(text)
    # Find the blank line after the header, inside this section only.
    body_start = text.find("\n\n", header_idx, section_end)
    if body_start == -1:
        body_start = text.find("\n", header_idx, section_end)
        if body_start == -1:
            return text.rstrip() + "\n\n" + entry + "\n"
        body_start += 1
    else:
        body_start += 2
    # The section is generated here: its list is the lines that start with "- ", as in Recent activity.
    lines = text[body_start:section_end].splitlines()
    if entry in lines:
        return text
    kept, _dropped = _capped([entry, *(line for line in lines if line.startswith("- "))])
    rest = [line for line in lines if not line.startswith("- ")]
    body = "\n".join(kept) + "\n" + ("\n".join(rest) + "\n" if rest else "")
    return text[:body_start] + body + text[section_end:]


def _update_top_index(
    text: str,
    *,
    counts: dict[str, int],
    date_iso: str,
    activity_summary: str,
) -> tuple[str, str | None]:
    """Prepend one activity row and update the Sources count from the same parse."""
    return _patch_top_index(
        text, entries=((date_iso, activity_summary),), sources_counts=counts,
    )


def _prepend_recent_activity(
    text: str, *, date_iso: str, summary: str
) -> tuple[str, str | None]:
    return _patch_top_index(text, entries=((date_iso, summary),))


_ROW_START = re.compile(r"- [0-9]{4}-[0-9]{2}-[0-9]{2} — `")
_ROW_TITLE = re.compile(r'` \((?!evidence, )[^`]+ via (?:evermatter|exomem)\) — "')
_TAG_TEXT = r"""(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""
_ROW_TAGS = re.compile(rf"; tags: \[{_TAG_TEXT}(?:, {_TAG_TEXT})*\]\Z")
_ROW_WITHOUT_TITLE = re.compile(
    r"` \((?:evidence, [^`]+ via (?:evermatter|exomem)|Tier 2 create|adoption manifest)\)"
    r"(?:(?<=manifest\)) — saved scan-first existing-vault report)?\Z"
    r"|/` \(imported sources\) - copied [0-9]+ selected file\(s\) with original path/hash provenance\Z"
)


def _is_written_row(row: str) -> bool:
    """Whether `row` is an activity row as a writer left it, with nothing added after its end.

    A title may hold any mark, so only the text before it and the end of the row are read.
    A row with words after its end was extended by hand: it stays, and the cap does not count it. Words that end in a
    quotation mark read as a part of the title, so such a row can drop off.
    """
    if not _ROW_START.match(row):
        return False
    title = _ROW_TITLE.search(row)
    if title is None:
        return _ROW_WITHOUT_TITLE.search(row) is not None
    return _ROW_TAGS.sub("", row[title.end():]).endswith('"')


_SOURCES_TOTAL_LINE = re.compile(r"- Sources: [0-9]+(?: \(.*: [0-9]+\))?[ \t]*")
_OTHER_TOTAL_LINE = re.compile(r"- (Notes|Entities): [0-9]+[ \t]*")
_TYPE_COUNT_LINE = re.compile(r"(- (Notes|Entities) \(([^)]+)\): )[0-9]+[ \t]*")
_IndexEdit = tuple[int, int, str]


class _TopIndex:
    def __init__(self, text: str) -> None:
        self.text = text
        self.starts, self.ends = markdown_regions.line_bounds(text)
        self.newline = document_newline(text)
        self.structure = markdown_regions.BlockStructure(text)
        self.headings = tuple(self.structure.headings())

    def offset(self, line: int) -> int:
        return self.starts[line] if line < len(self.starts) else len(self.text)

    def line(self, line: int) -> str:
        return self.text[self.starts[line]:self.ends[line]]

    def section(self, header: str) -> tuple[int, int] | None:
        """The lines below `header`, or below the heading nearest to it that a person made of it.

        The exact heading comes first, then one with a remark in parentheses, then any that starts with its words.
        """
        title = header.removeprefix("## ")
        named = [(i, heading) for i, heading in enumerate(self.headings)
                 if heading.level >= 2 and heading.title.startswith(title)]
        if not named:
            return None
        found, heading = min(named, key=lambda pair: (
            pair[1].title != title, pair[1].level != 2, not pair[1].title.startswith(f"{title} ("), pair[0]))
        end = next((h.start for h in self.headings[found + 1:] if h.level <= heading.level), len(self.starts))
        return heading.end, end

    def items(self, section: tuple[int, int]) -> Iterable[tuple[int, int, str]]:
        start, end = section
        for token in self.structure.tokens:
            if token.type == "list_item_open" and token.level == 1 and token.map is not None:
                first, stop = token.map
                if start <= first < end:
                    # CommonMark already chose the list and marker. Peel off just that marker and its padding.
                    content = self.line(first).lstrip(" \t").partition(token.markup)[2].strip(" \t")
                    yield first, stop, content

    def unextended(self, first: int, stop: int) -> bool:
        # The item range can include blank separators. Leave those bytes in place.
        return not self.text[self.offset(first + 1):self.offset(stop)].strip(" \t\r\n")

    def insert_rows(self, section: tuple[int, int], first_item: int | None, rows: Iterable[str]) -> _IndexEdit:
        newline = self.newline
        rendered = newline.join(rows) + newline
        if first_item is not None and not self.line(first_item).startswith(("  ", "\t", " \t")):
            at = self.offset(first_item)
            return at, at, rendered

        # A new item would adopt an indented root block below it, even across a blank line.
        # An empty root comment keeps that block independent when it is the first in the section.
        at = self.offset(section[0])
        before, after = self.text[:at], self.text[at:]
        following = next((
            self.line(i) for i in range(section[0], len(self.starts)) if self.line(i).strip(" \t")
        ), "")
        if following.startswith(("  ", "\t", " \t")):
            rendered += newline + "<!-- -->" + newline
        prefix = newline if before.endswith(("\r", "\n")) else newline * 2
        suffix = "" if after.startswith(("\r", "\n")) or not after else newline
        return at, at, prefix + rendered + suffix


def _recent_activity_edits(
    index: _TopIndex, entries: Iterable[tuple[str, str]],
) -> tuple[list[_IndexEdit], str | None]:
    edits: list[_IndexEdit] = []
    section = index.section(INDEX_RECENT_HEADER)
    if section is None:
        return edits, None

    items = list(index.items(section))
    seen = Counter(content for _, _, content in items)
    generated = deque(
        (line, content) for line, stop, content in items
        if _is_written_row(index.line(line)) and index.unextended(line, stop)
    )
    added: dict[str, None] = {}
    trim_note = None
    # Replay each write in input order. An entry evicted earlier in the batch can be added again.
    for date, summary in entries:
        one_line = markdown_lf(summary).replace("\n", " ").strip(" \t")
        content = f"{date} — {one_line}"
        if seen[content]:
            continue
        added[content] = None
        seen[content] += 1
        if not _is_written_row(f"- {content}"):
            continue
        generated.appendleft((None, content))
        dropped = 0
        while len(generated) > RECENT_ACTIVITY_CAP:
            line, removed = generated.pop()
            seen[removed] -= 1
            if line is None:
                del added[removed]
            else:
                edits.append((index.offset(line), index.offset(line + 1), ""))
            dropped += 1
        if dropped:
            trim_note = (
                f"(bottom entry drops off at cap-{RECENT_ACTIVITY_CAP}; "
                f"trimmed {dropped} this write — bottom was: {('- ' + removed)[:120]}…)"
            )

    if added:
        rows = (f"- {row}" for row in reversed(added))
        edits.insert(0, index.insert_rows(section, items[0][0] if items else None, rows))
    return edits, trim_note


def _count_edits(
    index: _TopIndex,
    sources: Mapping[str, int] | None,
    notes: Mapping[str, int] | None,
    entities: Mapping[str, int] | None,
) -> list[_IndexEdit]:
    section = index.section(INDEX_COUNTS_HEADER)
    inside = list(index.items(section)) if section is not None else []
    # A row that a person moved is kept right where it stands. A total in the Counts section comes first.
    elsewhere = [item for item in index.items((0, len(index.starts))) if item not in inside]
    edits: list[_IndexEdit] = []
    by_label = {"Notes": notes, "Entities": entities}
    totals = {label: f"- {label}: {sum(counts.values())}" for label, counts in by_label.items() if counts is not None}
    if sources is not None:
        parts = ", ".join(f"{name.lower()}: {n}" for name, n in sorted(sources.items()))
        suffix = f" ({parts})" if parts else ""
        totals = {"Sources": f"- Sources: {sum(sources.values())}{suffix}", **totals}

    for line, _, _ in (*inside, *elsewhere):
        raw = index.line(line)
        replacement = None
        if _SOURCES_TOTAL_LINE.fullmatch(raw):
            replacement = totals.pop("Sources", None)
        elif match := _OTHER_TOTAL_LINE.fullmatch(raw):
            replacement = totals.pop(match[1], None)
        elif match := _TYPE_COUNT_LINE.fullmatch(raw):
            counts = by_label[match[2]]
            if counts is not None and (actual := counts.get(match[3])) is not None:
                replacement = match[1] + str(actual)
        if replacement is not None and replacement != raw:
            edits.append((index.offset(line), index.ends[line], replacement))
    if totals and section is not None:
        edits.insert(0, index.insert_rows(section, inside[0][0] if inside else None, totals.values()))
    return edits


def _patch_top_index(
    text: str,
    *,
    entries: Iterable[tuple[str, str]] = (),
    sources_counts: Mapping[str, int] | None = None,
    notes_counts: Mapping[str, int] | None = None,
    entities_counts: Mapping[str, int] | None = None,
) -> tuple[str, str | None]:
    index = _TopIndex(text)
    edits, trim_note = _recent_activity_edits(index, entries)
    if sources_counts is not None or notes_counts is not None or entities_counts is not None:
        edits.extend(_count_edits(index, sources_counts, notes_counts, entities_counts))
    if not edits:
        return text, trim_note
    # Activity and Counts own disjoint ranges. Keep all other bytes, including mixed line endings.
    pieces = []
    cursor = 0
    for start, end, replacement in sorted(edits, key=lambda edit: edit[:2]):
        pieces.extend((text[cursor:start], replacement))
        cursor = end
    return "".join((*pieces, text[cursor:])), trim_note


def _counts_as_entity(parts: tuple[str, ...] | list[str]) -> bool:
    """Whether a page below a type's folder, given by its path parts there, is one entity.

    The type's own index and a page under a ``_`` folder are not.
    """
    return parts[-1] != "index.md" and not any(part.startswith("_") for part in parts[:-1])


def _count_entities(
    entities_dir: Path,
    *,
    registry: EntityTypeRegistry | None = None,
    stored_folders: Mapping[str, int] | None = None,
    vault_root: Path | None = None,
) -> dict[str, int]:
    """Per-entity-type count, mirrors `_count_sources` shape.

    Returns a dict keyed by registered entity-type ID. Excludes index.md and
    `_*` folders. ``vault_root`` is the vault that holds ``entities_dir``; without it a `nested`
    vault is found from the path.
    """
    if stored_folders is None:
        stored = _stored_index_folders(entities_dir, vault_root=vault_root)
        if stored is not None:
            stored_folders = stored[entities_dir]
    if stored_folders is not None:
        registry = registry or load_entity_types(vault_root or entities_dir.parents[1])
        out = {}
        for folder, count in stored_folders.items():
            first, separator, _ = folder.partition("/")
            definition = registry.by_folder.get(first.casefold())
            if definition is not None and (count or not separator) and not any(
                part.startswith("_") for part in folder.split("/")
            ):
                out[definition.id] = out.get(definition.id, 0) + count
        return out
    out: dict[str, int] = {}
    if not entities_dir.is_dir():
        return out
    registry = registry or load_entity_types(vault_root or entities_dir.parents[1])
    for sub in entities_dir.iterdir():
        if not sub.is_dir() or sub.name.startswith("_"):
            continue
        definition = registry.by_folder.get(sub.name.casefold())
        if definition is None:
            continue
        out[definition.id] = sum(
            1 for f in sub.rglob("*.md") if _counts_as_entity(f.relative_to(sub).parts)
        )
    return out


# ---------------- sub-folder index refresh ----------------


# H3 header `### Research — project-or-domain-scoped synthesis (43)` — capture
# the type name (group 1), the description (group 2), and the count (group 3).
_NOTES_H3_COUNT = re.compile(
    r"^(### (?P<name>[^\W\d_][\w\- ]*?))( — [^\n]*?)? \((?P<count>\d+)\)\s*$",
    re.MULTILINE,
)

# Legacy subfolder bullet in Notes/index.md:
# `- [[<KB>/Notes/Research/Project Alpha/|Project Alpha]] (2) — desc`
# Only the `nested` hub has a `Notes/index.md` (`refresh_subindexes` builds it behind `has_notes_hub`), so
# the `Notes/` in this pattern is that hub's parent folder and a `root` vault never reaches it.
@cache
def _notes_subfolder_bullet_re(kb_prefix_str: str) -> re.Pattern[str]:
    return re.compile(
        r"^(- \[\[(?:" + re.escape(kb_prefix_str) + r")?"
        + r"Notes/(?P<typef>[A-Za-z]+)/(?P<sub>[^|\]/]+)/?(?:\|[^\]]+)?\]\])"
        r"( \((?P<count>\d+)\))?(?P<rest>(?:\s+—[^\n]*)?)\s*$",
        re.MULTILINE,
    )

# Legacy Entities/index.md top-level bullet:
# `- [[<KB>/Entities/People/|People]] (12)` (optional description)
@cache
def _entities_bullet_re(
    kb_prefix_str: str,
    core_version: int,
    extension_hash: str,
    folders: tuple[str, ...],
) -> re.Pattern[str]:
    del core_version, extension_hash
    folder_pattern = "|".join(re.escape(folder) for folder in folders)
    return re.compile(
        r"^(- \[\[(?:" + re.escape(kb_prefix_str) + r")?"
        + rf"Entities/(?P<folder>{folder_pattern})/?(?:\|[^\]]+)?\]\])"
        r"( \((?P<count>\d+)\))?(?P<rest>(?:\s+—[^\n]*)?)\s*$",
        re.MULTILINE,
    )


# The one row format of a generated folder or type row, `- <name> (<count>)` with an optional ` — description` tail.
# It reads the module's own closed format, not meaning. `_plain_row` writes it, so every row a refresh writes is a
# row this reads, and a restricted view drops any other list item that no link or backed row decides.
_PLAIN_FOLDER_BULLET = re.compile(
    r"^- (?P<name>[^\[\n]*?) \((?P<count>\d+)\)(?P<rest>(?: —[^\n]*)?)[ \t]*\r?$"
)


def _plain_row(name: str, count: int | str, tail: str = "") -> str:
    """One generated folder or type row. ``tail`` is a description with whatever separator the old row had (a tab
    or a no-break space also passes the old linked-row patterns); it is written after one space, the only
    separator `_PLAIN_FOLDER_BULLET` reads."""
    return f"- {name} ({count})" + _row_tail(tail)


def _row_tail(tail: str) -> str:
    """The description of a generated row after its count: one space and the text, or nothing."""
    tail = tail.strip()
    return f" {tail}" if tail else ""


# Hand-written entity rows drift in spacing and count placement; Notes keeps the canonical shape.
@cache
def _entities_plain_row_re(folders: tuple[str, ...]) -> re.Pattern[str]:
    folder_pattern = "|".join(
        re.escape(folder) for folder in sorted(folders, key=len, reverse=True)
    )
    return re.compile(rf"^- (?P<folder>{folder_pattern})(?P<tail>[^\n]*)$", re.IGNORECASE)


def _drop_trailing_count(description: str) -> str:
    """Drop every `(digits)` at the end of a description, with or without a space before it."""
    while description.endswith(")"):
        open_paren = description.rfind("(")
        if open_paren < 0 or not description[open_paren + 1:-1].isdecimal():
            break
        description = description[:open_paren].rstrip(" \t")
    return description


def _handwritten_entity_description(tail: str) -> str | None:
    """Accept folder-row tails: bare, `— description`, `(N)`, `(N) — description` and `— description (N)`.

    A number in brackets that ends a row with no leading count is the row's old count, as the Sources index writes
    its rows (`- name — description (count)`). It is dropped, never kept as description, because a restricted
    reader would otherwise read the owner's count of withheld pages out of the description."""
    tail = tail.rstrip(" \t\r")
    if not tail:
        return ""
    if tail[0] not in " \t—(":
        return None
    tail = tail.lstrip(" \t")

    count_before = False
    if tail.startswith("("):
        count_before = True
        close = tail.find(")")
        if close < 2 or not tail[1:close].isdecimal():
            return None
        tail = tail[close + 1:]
        if tail and tail[0] not in " \t—":
            return None
        tail = tail.lstrip(" \t")

    if not tail:
        return ""
    if not tail.startswith("—"):
        return None
    description = tail[1:].strip(" \t")
    return description if count_before else _drop_trailing_count(description)


_BY_TYPE_HEADING_WORDS = tuple(
    markdown_relations.heading_key(BY_TYPE_HEADER.removeprefix("## ")).split("_")[:2]
)


def _is_by_type_title(title: str) -> bool:
    """Whether a level-2 heading opens the index's `By type` section.

    Matches `By type` case-insensitively, plus the spellings hand edits produce:
    a trailing colon (`By type:`) or a qualifier (`By type of entity`). A heading
    that merely starts with the words (`By typeface`) is not the section.
    """
    words = markdown_relations.heading_key(title).split("_")
    return len(words) >= 2 and (words[0], words[1].rstrip(":")) == _BY_TYPE_HEADING_WORDS


def _count_notes_by_subfolder(
    notes_dir: Path, *, stored_folders: Mapping[str, int] | None = None,
) -> dict[str, dict[str, int]]:
    """Return nested counts: `{type_folder: {subfolder: count}}`.

    For `Research`, `Experiments`, `Productions` (the nested types), the inner
    dict has per-subfolder counts (`Project Alpha`, `Health`, ...). For
    flat types (`Insights`, `Failures`, `Patterns`), the inner dict has a
    single `''` key with the total.
    """
    if stored_folders is None and (stored := _stored_index_folders(notes_dir)) is not None:
        stored_folders = stored[notes_dir]
    if stored_folders is not None:
        out = {
            folder: {} for folder in stored_folders
            if folder and "/" not in folder and not folder.startswith("_")
            and not is_scan_skipped_runtime_name(folder)
        }
        for folder in stored_folders:
            parts = folder.split("/")
            if len(parts) == 2 and parts[0] in out and not parts[1].startswith("_"):
                out[parts[0]][parts[1]] = 0
        nested = {folder for folder, children in out.items() if children}
        for folder in out.keys() - nested:
            out[folder][""] = 0
        for folder, count in stored_folders.items():
            first, *rest = folder.split("/")
            if not count or first not in out:
                continue
            inner = out[first]
            if first not in nested or not rest:
                inner[""] = inner.get("", 0) + count
            elif rest[0] in inner:
                inner[rest[0]] += count
        return out
    out: dict[str, dict[str, int]] = {}
    if not notes_dir.is_dir():
        return out
    for type_folder in notes_dir.iterdir():
        name = type_folder.name
        # A batch workspace (a publish of `Notes/index.md` in flight) or a capability probe's
        # scratch is not a note type, and it can vanish between the checks below.
        if name.startswith("_") or is_scan_skipped_runtime_name(name):
            continue
        if not type_folder.is_dir():
            continue
        inner: dict[str, int] = {}
        # Detect whether this type folder has subfolders or is flat.
        with os.scandir(type_folder) as children:
            has_subfolders = any(
                not child.name.startswith("_") and child.is_dir() for child in children
            )
        if has_subfolders:
            for sub in type_folder.iterdir():
                if not sub.is_dir() or sub.name.startswith("_"):
                    continue
                inner[sub.name] = _count_markdown_pages(sub)
            # Also count top-level .md files (not under any subfolder)
            top_level = sum(
                1 for p in type_folder.glob("*.md") if p.name != "index.md"
            )
            if top_level:
                inner[""] = top_level
        else:
            inner[""] = _count_markdown_pages(type_folder)
        out[type_folder.name] = inner
    return out


def _refresh_notes_subindex_text(
    text: str,
    *,
    counts_by_type: dict[str, int],
    counts_by_subfolder: dict[str, dict[str, int]],
    owners: tuple[_NotesOwner, ...] | None = None,
    shown_rows: frozenset[tuple[str, str]] | None = None,
) -> str:
    """Rewrite count numbers in `Notes/index.md` without touching descriptions.

    With ``shown_rows``, a plain subfolder bullet is kept only when its (counts dict key, row key) is in it.

    Counts are rewritten in two places:
    - H3 section headers `### Research — desc (43)` → updates `(43)` from `counts_by_type`.
    - Subfolder bullets `- Project Alpha (2) — desc` → updates `(2)` from `counts_by_subfolder`.

    Descriptions and section ordering are left untouched. A home without a section gets one
    at the end of `## By type`. Subfolders that appear on disk but aren't already represented
    as bullets stay un-added; audit's index_drift check surfaces them so you can add a description.
    """
    owners = _notes_owners(None) if owners is None else owners

    def _owner_titled(name: str) -> _NotesOwner | None:
        folded = name.strip().casefold()
        return next(
            (owner for owner in owners if folded in {title.casefold() for title in owner.titles}), None
        )

    def _h3(m: re.Match[str]) -> str:
        owner = _owner_titled(m.group("name"))
        actual = counts_by_type.get(owner.token) if owner is not None else None
        if actual is None:
            return m.group(0)
        prefix = m.group(1)  # `### Research`
        desc = m.group(3) or ""  # ` — description`
        return f"{prefix}{desc} ({actual})"

    legacy_bullet = _notes_subfolder_bullet_re(managed_join(""))
    # (counts dict key, row name the count is pinned to): a home below a compiled
    # area counts only the row naming the home itself, never a sibling's row.
    current_section: tuple[str, str | None] | None = None

    def _section_for_header(line: str) -> tuple[str, str | None] | None:
        match = _NOTES_H3_COUNT.match(line)
        if match is None:
            return None
        owner = _owner_titled(match.group("name"))
        if owner is not None:
            # The counts are keyed by the first and second folder only, so a deeper owner has no row to count.
            if len(owner.parts) > 2:
                return None
            pinned = owner.parts[-1] if len(owner.parts) > 1 else None
            return owner.parts[0], pinned
        title = match.group("name")
        return (title, None) if title in counts_by_subfolder else None

    def _section_withheld(line: str) -> bool:
        """A restricted view drops a home's or a promoted type's section that no released page backs: its heading
        carries an owner-chosen name and description. A shipped type's heading stays, and so does a heading that
        names no registered folder (it reads 0, as the caller sets it)."""
        match = _NOTES_H3_COUNT.match(line)
        owner = _owner_titled(match.group("name")) if match is not None else None
        return owner is not None and owner.description is not None and not counts_by_type.get(owner.token)

    skipping = False

    def _bullet_line(line: str, level: int | None) -> str | None:
        nonlocal current_section, skipping
        if level is None:
            # A line of one to three hashes and a space that CommonMark does not read as a heading (inside a comment,
            # a code fence or an HTML block, or after the filter dropped a line that closed one) still starts a
            # section for a reader of the raw text, which is what an agent is, and it did before headings came from
            # the parser. Both views read it so that the owner's counts and the restricted decisions use one section.
            # A tag such as `#idea` is no heading to either reader.
            level = _raw_heading_level(line)
        if level is not None and level <= 3:
            # A heading ends the section before it; a restricted view drops a withheld section's heading, prose and
            # rows up to the next heading of level 3 or above.
            skipping = level == 3 and shown_rows is not None and _section_withheld(line)
            current_section = _section_for_header(line) if level == 3 and not skipping else None
            return None if skipping else line
        if skipping:
            return None

        legacy = legacy_bullet.match(line)
        if legacy is not None:
            type_folder = legacy.group("typef")
            sub = legacy.group("sub")
            rest = legacy.group("rest") or ""
            if shown_rows is not None and (type_folder, sub) not in shown_rows:
                return None
            actual = counts_by_subfolder.get(type_folder, {}).get(sub)
            answered = current_section is not None and current_section[0] == type_folder and (
                current_section[1] is None or current_section[1] == sub
            )
            if actual is None:
                return line
            if not answered:
                # A linked row stays linked unless a counted folder of its own section answers it: a restricted view
                # decides a link by the pages behind it, and a plain row is decided by its section's folder, so a row
                # converted under another folder's heading would take that folder's released count. Its own count
                # is still refreshed from the folder the link names. A restricted view returns the plain row so that
                # a link's alias (a folder's old name) never reaches the reader; only the owner's write keeps the
                # link.
                if shown_rows is not None:
                    return _plain_row(sub, actual, rest)
                return f"{legacy.group(1)} ({actual}){_row_tail(rest)}"
            return _plain_row(sub, actual, rest)

        plain = _PLAIN_FOLDER_BULLET.fullmatch(line)
        if plain is not None and shown_rows is not None:
            # A restricted view keeps a count row only when a released page backs the folder it names.
            if current_section is None:
                return None
            folder, pinned = current_section
            sub = plain.group("name")
            if (pinned is not None and sub != pinned) or (folder, pinned or sub) not in shown_rows:
                return None
        if plain is not None and current_section is not None:
            folder, pinned = current_section
            sub = plain.group("name")
            if pinned is None or sub == pinned:
                actual = counts_by_subfolder.get(folder, {}).get(pinned or sub)
                if actual is not None:
                    return _plain_row(sub, actual, plain.group("rest") or "")
        return line

    text = _NOTES_H3_COUNT.sub(_h3, text)
    text = _add_home_sections(text, owners, counts_by_type, _owner_titled, skip_empty=shown_rows is not None)
    lines = text.split("\n")
    levels = {index: level for index, level, _title in markdown_relations.iter_headings(lines)}
    return "\n".join(kept for i, line in enumerate(lines) if (kept := _bullet_line(line, levels.get(i))) is not None)


def _add_home_sections(
    text: str,
    owners: tuple[_NotesOwner, ...],
    counts_by_type: dict[str, int],
    owner_titled: Callable[[str], _NotesOwner | None],
    *,
    skip_empty: bool = False,
) -> str:
    """Give each home that has no section one, at the end of `## By type`. With ``skip_empty``, a home that holds
    no counted page gets none: a restricted view must not name a home whose pages it may not read."""
    lines = text.splitlines(keepends=True)
    headings = list(markdown_relations.iter_headings(lines))
    start = next((
        line for line, level, title in headings
        if level == 2 and title == NOTES_BY_TYPE_HEADER.removeprefix("## ")
    ), None)
    if start is None:
        return text
    end_line = next((line for line, level, _title in headings if line > start and level <= 2), len(lines))
    # CommonMark owns spans; this regex checks only the generated count-header format.
    present = {
        match.group("name")
        for line, level, title in headings if start < line < end_line and level == 3
        if (match := _NOTES_H3_COUNT.fullmatch(f"### {title}")) is not None
    }
    sections: list[str] = []
    for owner in owners:
        if owner.description is None or any(owner_titled(name) is owner for name in present):
            continue
        count = counts_by_type.get(owner.token, 0)
        if count == 0 and (skip_empty or not owner.active):
            continue
        summary = " ".join(owner.description.split())
        for title in owner.titles:
            header = f"### {title}{f' — {summary}' if summary else ''} ({count})"
            # Only a header that reads back as this home's own keeps a later refresh idempotent.
            found = _NOTES_H3_COUNT.fullmatch(header)
            if found is not None and owner_titled(found.group("name")) is owner:
                sections.append(header)
                break
    if not sections:
        return text
    end = sum(len(line) for line in lines[:end_line])
    head, tail = text[:end].rstrip("\n"), text[end:].lstrip("\n")
    joined = head + "\n\n" + "\n\n".join(sections) + "\n"
    return joined + ("\n" + tail if tail else "")


def _refresh_entities_subindex_text(
    text: str,
    *,
    counts_by_type: dict[str, int],
    registry: EntityTypeRegistry | None = None,
    shown_types: frozenset[str] | None = None,
) -> str:
    """Refresh registered entity rows while preserving hand-authored prose.

    A plain row that names a registered type is refreshed wherever it sits on the page, as a linked one always was.

    With ``shown_types``, a plain row of any other entity type is left out, and no other type is added as missing."""
    registry = registry or core_registry()
    folders = tuple(item.folder for item in registry.active_definitions)
    pattern = _entities_bullet_re(
        managed_join(""),
        registry.core_version,
        registry.extension_hash,
        folders,
    )
    handwritten_row = _entities_plain_row_re(folders)

    lines = text.split("\n")
    headings = list(markdown_relations.iter_headings(lines))
    section_start = next(
        (
            line
            for line, level, title in headings
            if level == 2 and _is_by_type_title(title)
        ),
        None,
    )
    section_end = next(
        (
            line
            for line, level, _title in headings
            if section_start is not None and line > section_start and level <= 2
        ),
        len(lines),
    )

    present: set[str] = set()

    def _bullet_line(index: int, line: str) -> str | None:
        legacy = pattern.match(line)
        if legacy is not None:
            folder = legacy.group("folder")
            definition = registry.by_folder.get(folder.casefold())
            if definition is None:
                return line
            present.add(definition.folder.casefold())
            if shown_types is not None and definition.id not in shown_types:
                return None
            actual = counts_by_type.get(definition.id, 0)
            rest = legacy.group("rest") or ""
            return _plain_row(folder, actual, rest)
        plain = _PLAIN_FOLDER_BULLET.fullmatch(line)
        in_section = section_start is not None and section_start < index < section_end
        if plain is not None:
            # The legacy branch above reads a type row anywhere on the page, so a plain row is refreshed and
            # filtered anywhere too, which keeps a row converted outside `By type` from holding the owner's count.
            # Only a row inside the section counts as present, so a row elsewhere never stops the section's
            # missing rows. The name is stripped because a hand edit can leave spaces before the count.
            definition = registry.by_folder.get(plain.group("name").strip().casefold())
            if definition is not None:
                if in_section:
                    present.add(definition.folder.casefold())
                if shown_types is not None and definition.id not in shown_types:
                    return None
                actual = counts_by_type.get(definition.id, 0)
                return _plain_row(definition.folder, actual, plain.group("rest") or "")

        handwritten = handwritten_row.match(line)
        if handwritten is not None:
            description = _handwritten_entity_description(handwritten.group("tail"))
            definition = registry.by_folder.get(handwritten.group("folder").casefold())
            if description is not None and definition is not None:
                # A hand-written row names a type like a plain one, so a restricted view decides it the same way.
                if shown_types is not None and definition.id not in shown_types:
                    return None
                if in_section:
                    present.add(definition.folder.casefold())
                    actual = counts_by_type.get(definition.id, 0)
                    return _plain_row(definition.folder, actual, f"— {description}" if description else "")
                if shown_types is None:
                    # A bullet under another heading (`- People — follow up`) is the owner's prose, not a type row.
                    # Giving it a count would make it a row that a restricted reader's filter keeps.
                    return line
        if plain is not None and shown_types is not None:
            # No link decides a plain row of a name that no active type answers (a type the registry has since
            # dropped or renamed), so a restricted view drops it wherever it sits.
            return None
        return line

    # A left-out row stays as None until the end, so that section_end still indexes the lines.
    refreshed_lines = [_bullet_line(i, line) for i, line in enumerate(lines)]
    missing = [
        definition
        for definition in registry.active_definitions
        if definition.folder.casefold() not in present
        and (shown_types is None or definition.id in shown_types)
    ]
    if not missing or section_start is None:
        return "\n".join(line for line in refreshed_lines if line is not None)

    rows = [_plain_row(definition.folder, counts_by_type.get(definition.id, 0)) for definition in missing]
    insert = section_end
    while insert > section_start + 1 and (refreshed_lines[insert - 1] or "").strip() == "":
        insert -= 1
    return "\n".join(line for line in refreshed_lines[:insert] + rows + refreshed_lines[insert:] if line is not None)


def compute_subindex_writes(
    vault_root: Path,
    *,
    top_index_text: str | None = None,
    top_index_activity: Iterable[tuple[str, str]] = (),
    base_writes: Mapping[Path, PlannedWrite] | None = None,
    pending_paths: list[str] | None = None,
    include_unchanged: bool = False,
    include_sources_index: bool = True,
    sources_counts: Mapping[str, int] | None = None,
) -> tuple[list[PlannedWrite], str | None]:
    """Build the planned writes for sub-folder + top-index count refreshes.

    Returns `(writes, top_index_new_text)`. If `top_index_text` is provided,
    it is used as the base for rewriting top-index counts (so the caller's
    in-flight changes to Recent activity don't get clobbered); the rewritten
    text is returned. `base_writes` similarly supplies already-planned text and
    its guard for sub-indexes. This lets a caller compose independent edits to
    an index into one guarded write instead of scheduling competing replacements.
    Disk reads still bind a guard for indexes with no base write. Otherwise the
    caller is responsible for re-reading the top index from disk later.

    With `top_index_activity`, plan the activity rows in write order from the
    same block parse as the Counts rows.

    `sources_counts` is a Sources census the caller already holds for the state
    before `pending_paths`; it replaces the walk, which a caller that commits many
    batches in a row would otherwise repeat for each.

    Set `include_sources_index=False` when another planned write supplies that
    index. The census and guarded read still run; only its rendering is omitted.

    `pending_paths` are vault-relative KB paths (with or without `.md`) of
    files the caller is about to write in the same atomic batch. They are
    virtually counted into the totals so the index reflects post-write state
    without re-scanning twice. Pass `[]` or omit for ops that don't add
    counted files (edit, preserve).

    Writes are only included for files that exist. Missing sub-indexes
    are silently skipped — not every machine maintains the full hierarchy.
    A sub-index that a restricted writer may not write is skipped the same way.
    """
    from .find_corpus import page_relative_path
    from .governance import connector_boundary
    from .vault_store import read as store_read

    admitted = connector_boundary.effect_admission(vault_root)
    writes: list[PlannedWrite] = []
    planned_bases = {
        page_relative_path(path, vault_root): write for path, write in (base_writes or {}).items()
    }

    compiled_parent = note_types.compiled_parent()
    entity_registry = load_entity_types(vault_root)
    home_set = homes.load(vault_root)
    notes_owners = _notes_owners(home_set, vault_root)
    areas = _listing_areas(vault_root, notes_owners)
    sources_dir, notes_dir, entities_dir, has_notes_hub = areas.sources, areas.notes, areas.entities, areas.has_notes_hub
    count_dirs: tuple[Path, ...] = (notes_dir, entities_dir)
    if sources_counts is None:
        count_dirs = (sources_dir, *count_dirs)
    with call_spans.span("indexes.stored_folder_counts"):
        stored_folders = _stored_index_folders(*count_dirs, vault_root=vault_root, only=areas.only) or {}

    with call_spans.span("indexes.listing_counts"):
        counts = _listing_counts(
            vault_root, areas, stored_folders, home_set=home_set, registry=entity_registry,
            sources_counts=sources_counts,
        )
    sources_counts, notes_counts = counts.sources, counts.notes
    entities_counts, notes_by_subfolder = counts.entities, counts.notes_by_subfolder

    # Virtually count each pending path so the index shows post-write state.
    for raw_path in pending_paths or []:
        rel = raw_path.removesuffix(".md").replace("\\", "/")
        rel = managed_relative(rel).lstrip("/")
        parts = rel.split("/")
        if len(parts) < 2:
            continue
        head = parts[0]
        if head == "Sources" and len(parts) >= 3:
            source_folder = parts[1]
            if not source_folder.startswith("_"):
                sources_counts[source_folder] = sources_counts.get(source_folder, 0) + 1
        elif head == "Entities" and len(parts) >= 3:
            ent_folder = parts[1]
            definition = entity_registry.by_folder.get(ent_folder.casefold())
            if definition is not None:
                entities_counts[definition.id] = entities_counts.get(definition.id, 0) + 1
        elif tuple(parts[: len(compiled_parent)]) == compiled_parent and len(parts) >= len(compiled_parent) + 2:
            below = parts[len(compiled_parent):]
            owner = _owner_of(notes_owners, tuple(below[:-1]))
            if owner is not None:
                notes_counts[owner.token] = notes_counts.get(owner.token, 0) + 1
            if has_notes_hub:
                # A folder with sub-folders counts a page under its own; a flat folder under "".
                inner = notes_by_subfolder.setdefault(below[0], {})
                sub = below[1] if len(below) >= 3 else ""
                inner[sub] = inner.get(sub, 0) + 1

    # Top index counts refresh (Sources + Notes + Entities rows).
    new_top_text: str | None = None
    if top_index_text is not None:
        new_top_text, _ = _patch_top_index(
            top_index_text,
            entries=top_index_activity,
            sources_counts=sources_counts,
            notes_counts=notes_counts,
            entities_counts=entities_counts,
        )

    # Sources/index.md refresh.
    sources_index = sources_index_path(vault_root)
    if store_read.page_exists(vault_root, sources_index.relative_to(vault_root).as_posix()) and admitted(sources_index):
        try:
            current, guard = read_guarded_text(vault_root, sources_index)
        except OSError:
            current = None
        if current is not None and include_sources_index:
            base_write = planned_bases.get(page_relative_path(sources_index, vault_root))
            base = base_write.content if base_write is not None else current
            # Keep guarded reading outside the rendering cost: callers may
            # discard this text while still depending on its validation.
            with call_spans.span("indexes.sources_render"):
                new = _rewritten_in_place(
                    base,
                    lambda logical: _render_listing(
                        "sources", logical, counts, vault_root=vault_root, owners=notes_owners,
                        registry=entity_registry,
                    ),
                )
                new = render_wikilinks_for_vault(new, vault_root)
            if include_unchanged or new != base:
                writes.append(PlannedWrite(
                    path=sources_index,
                    content=new,
                    guard=base_write.guard if base_write and base_write.guard else guard,
                ))

    # Notes/index.md refresh.
    notes_index = notes_dir / "index.md"
    if (
        has_notes_hub
        and store_read.page_exists(vault_root, notes_index.relative_to(vault_root).as_posix())
        and admitted(notes_index)
    ):
        try:
            current, guard = read_guarded_text(vault_root, notes_index)
        except OSError:
            current = None
        if current is not None:
            base_write = planned_bases.get(page_relative_path(notes_index, vault_root))
            base = base_write.content if base_write is not None else current
            new = _rewritten_in_place(
                base,
                lambda logical: _render_listing(
                    "notes", logical, counts, vault_root=vault_root, owners=notes_owners, registry=entity_registry
                ),
            )
            new = render_wikilinks_for_vault(new, vault_root)
            if include_unchanged or new != base:
                writes.append(PlannedWrite(
                    path=notes_index,
                    content=new,
                    guard=base_write.guard if base_write and base_write.guard else guard,
                ))

    # Entities/index.md refresh.
    entities_index = entities_dir / "index.md"
    if store_read.page_exists(vault_root, entities_index.relative_to(vault_root).as_posix()) and admitted(entities_index):
        try:
            current, guard = read_guarded_text(vault_root, entities_index)
        except OSError:
            current = None
        if current is not None:
            base_write = planned_bases.get(page_relative_path(entities_index, vault_root))
            base = base_write.content if base_write is not None else current
            new = _rewritten_in_place(
                base,
                lambda logical: _render_listing(
                    "entities", logical, counts, vault_root=vault_root, owners=notes_owners,
                    registry=entity_registry,
                ),
            )
            new = render_wikilinks_for_vault(new, vault_root)
            if include_unchanged or new != base:
                writes.append(PlannedWrite(
                    path=entities_index,
                    content=new,
                    guard=base_write.guard if base_write and base_write.guard else guard,
                ))

    return writes, new_top_text


@dataclass(frozen=True)
class _ListingAreas:
    """The folders that the generated listings count, as the owner refresh and a restricted read both take them."""

    sources: Path
    notes: Path
    entities: Path
    # The Notes hub (`Notes/index.md` and its per-folder sections) exists only below the `Notes/` parent of a
    # `nested` vault. In `root` the compiled areas sit at the managed root, beside the top index.
    has_notes_hub: bool
    # In `root` the Notes area is the managed root, narrowed to the compiled areas.
    only: Mapping[Path, tuple[str, ...]] | None


def _listing_areas(vault_root: Path, notes_owners: tuple[_NotesOwner, ...]) -> _ListingAreas:
    kb = kb_root(vault_root)
    compiled_parent = note_types.compiled_parent()
    notes_dir = kb.joinpath(*compiled_parent)
    only = _compiled_areas_only(notes_owners)
    return _ListingAreas(
        sources=kb / "Sources", notes=notes_dir, entities=kb / "Entities", has_notes_hub=bool(compiled_parent),
        only=None if only is None else {notes_dir: only},
    )


@dataclass
class _ListingCounts:
    """The counts that the generated listings show: by Sources folder, Notes owner, entity type and Notes folder."""

    sources: dict[str, int]
    notes: dict[str, int]
    entities: dict[str, int]
    notes_by_subfolder: dict[str, dict[str, int]]
    # A restricted view keeps only the rows that a released page backs: a plain row links no folder for the page
    # filter to decide, and a row that no counted folder answers (a renamed or hand-typed one) must not stay either.
    # None is the owner's view, which keeps every row. The keys are (type folder, row key) and the entity type id.
    shown_notes_rows: frozenset[tuple[str, str]] | None = None
    shown_entity_types: frozenset[str] | None = None


def _listing_counts(
    vault_root: Path,
    areas: _ListingAreas,
    stored_folders: Mapping[Path, Mapping[str, int]],
    *,
    home_set: homes.HomeSet,
    registry: EntityTypeRegistry,
    sources_counts: Mapping[str, int] | None = None,
) -> _ListingCounts:
    """The listings' counts over ``stored_folders`` (`_stored_index_folders`), or over disk for an area it lacks."""
    sources = (
        _count_sources(areas.sources, stored_folders=stored_folders.get(areas.sources), vault_root=vault_root)
        if sources_counts is None else dict(sources_counts)
    )
    notes_folders = stored_folders.get(areas.notes)
    return _ListingCounts(
        sources=sources,
        notes=_count_notes(areas.notes, home_set=home_set, stored_folders=notes_folders, vault_root=vault_root),
        entities=_count_entities(
            areas.entities, registry=registry, stored_folders=stored_folders.get(areas.entities),
            vault_root=vault_root,
        ),
        notes_by_subfolder=(
            _count_notes_by_subfolder(areas.notes, stored_folders=notes_folders) if areas.has_notes_hub else {}
        ),
    )


def _render_listing(
    kind: str,
    logical: str,
    counts: _ListingCounts,
    *,
    vault_root: Path,
    owners: tuple[_NotesOwner, ...],
    registry: EntityTypeRegistry,
) -> str:
    """A generated index's text (`top`, `sources`, `notes` or `entities`) with ``counts`` written into it."""
    if kind == "top":
        return _patch_top_index(
            logical, sources_counts=counts.sources, notes_counts=counts.notes, entities_counts=counts.entities,
        )[0]
    if kind == "sources":
        return _replace_by_type_section(
            logical,
            folder_title="Articles",
            folder_description=_LEGACY_FOLDER_DESCRIPTIONS["Articles"],
            counts=counts.sources,
            vault_root=vault_root,
        )
    if kind == "notes":
        return _refresh_notes_subindex_text(
            logical, counts_by_type=counts.notes, counts_by_subfolder=counts.notes_by_subfolder, owners=owners,
            shown_rows=counts.shown_notes_rows,
        )
    return _refresh_entities_subindex_text(
        logical, counts_by_type=counts.entities, registry=registry, shown_types=counts.shown_entity_types,
    )


def _update_log(
    text: str,
    *,
    date_iso: str,
    rel_source_path: str,
    log_entry_body: str,
) -> str:
    """Prepend `## [<date>] add | <path>` entry right after the `---` separator."""
    title = managed_relative(rel_source_path)
    new_entry = f"## [{date_iso}] add | {title}\n\n{escape_wikilinks_for_log(log_entry_body)}\n"

    sep_idx = text.find(LOG_SEPARATOR)
    if sep_idx == -1:
        # No separator — append at end.
        return text.rstrip() + "\n\n" + new_entry + "\n"

    insertion_point = sep_idx + len(LOG_SEPARATOR)
    return text[:insertion_point] + "\n" + new_entry + "\n" + text[insertion_point:]


def _replace_section(
    text: str, header: str, new_block: str, *, next_h2_or_end: bool
) -> str:
    """Replace the section starting at `header` with `new_block`.

    Section ends at the next `## ` heading or end-of-file.
    """
    start = text.find(header)
    if start == -1:
        # Section missing — append before any trailing `## Counts` or just at end.
        return text.rstrip() + "\n\n" + new_block
    if next_h2_or_end:
        next_h2 = text.find("\n## ", start + len(header))
        end = next_h2 + 1 if next_h2 != -1 else len(text)
    else:
        end = len(text)
    return text[:start] + new_block.rstrip() + "\n\n" + text[end:].lstrip("\n")


# ---------------- a restricted reader's view of the generated listings ----------------


# Each generated listing's kind and its page below the scaffold folder, which a restricted reader's copy is built
# from. These are the product's own generated pages, a closed set; `generated_listing_kind` reads its paths from here.
_SCAFFOLD_LISTINGS = {
    "log": "log.md",
    "top": "index.md",
    "sources": "Sources/index.md",
    "notes": note_types.NOTES_HUB_PAGE,
    "entities": "Entities/index.md",
}


def generated_listing_kind(vault_root: Path, rel_path: str) -> str | None:
    """Which generated listing ``rel_path`` is (`log`, `top`, `sources`, `notes`, `entities`), or None.

    A relayout keeps the Notes hub at `Notes/index.md` in a vault with class scopes; there it stays a listing.
    """
    compiled_parent = note_types.compiled_parent()
    kinds = {managed_join(page): kind for kind, page in _SCAFFOLD_LISTINGS.items() if kind != "notes"}
    if compiled_parent:
        kinds[managed_join("/".join((*compiled_parent, "index.md")))] = "notes"
    elif (vault_name_key(rel_path) == vault_name_key(managed_join(note_types.NOTES_HUB_PAGE))
          and _is_relaid_notes_hub(vault_root, rel_path)):
        return "notes"
    return kinds.get(rel_path)


def _is_relaid_notes_hub(vault_root: Path, path: str) -> bool:
    """Distinguish the kept listing from an owner page that later took its path: the relayout record names its origin."""
    from . import memory_refs, relayout_record
    from .vault_store import read

    lineage = relayout_record.load(vault_root)
    if not lineage:
        return False
    try:
        meta = read.owned_meta(vault_root, path)
    except FileNotFoundError:
        return False
    if meta is None:
        return False
    identity = memory_refs.read_identity(json.loads(meta.frontmatter_json) if meta.frontmatter_json else None)
    nested_hub = kbdir.managed_join(note_types.NOTES_HUB_PAGE, layout=kbdir.Layout.NESTED)
    return any(vault_name_key(prior) == vault_name_key(nested_hub) for prior in lineage.claims(identity.id, (path,)))


def released_listing(
    vault_root: Path,
    rel_path: str,
    text: str,
    *,
    keep: Callable[[str], bool],
    withholds: Callable[[str], bool],
    released_path: Callable[[tuple[str, ...]], str | None],
    unrestricted: bool = False,
) -> str | None:
    """A generated listing's text as a restricted reader may read it, or None when ``rel_path`` is not one or the
    caller reads it as stored: an ``unrestricted`` caller (`egress.caller_restricted`) whose ``keep`` admits every
    page that the listings count.

    The generated listings are the top ``index.md``, ``log.md`` and the ``index.md`` of Sources, Notes and Entities.
    Each is built, not filtered: a filter over the stored text has to understand every Markdown construct the owner
    can type, and each one it missed leaked. Every page name the reader gets is the path that ``released_path`` resolved
    it to, never the stored text: a name can carry text that resolution ignores, such as everything after a `#`.
    ``log.md`` is the scaffold's head and, for each stored entry that ``withholds`` passes and whose names are
    released, its date and page (`_released_log`).

    An index is the shipped scaffold page of its kind, refreshed with counts over only the pages that ``keep`` admits,
    so that its rows name only types and folders that hold such a page. The stored page adds only the list items of
    the sections that the scaffold leaves empty (the recent lists): an item that names a page by wikilink or inline
    code, names no folder, and that ``withholds`` passes, with every name released, rebuilt as its leading date and
    those names (`_released_item`). Hand-written text never reaches the reader. ``released_path`` takes a name's
    spellings, as written and under the managed root, and returns the released page it answers to, or None.
    ``keep`` decides vault-relative paths. In a `root` vault an index's links keep their full path, not the short form.
    In file mode the listing stays as stored: file mode has no page cut, and D15 retires it (task 6.2).
    """
    from .vault_store import mode

    kind = generated_listing_kind(vault_root, rel_path)
    if kind is None or not mode.store_mode_for_reads(vault_root):
        return None
    if kind == "log" and not unrestricted:
        # Only the stored-or-built decision below reads the folder counts, and a restricted caller's log is built.
        return _built_log(text, vault_root, withholds=withholds, released_path=released_path)

    home_set = homes.load(vault_root)
    owners = _notes_owners(home_set, vault_root)
    areas = _listing_areas(vault_root, owners)
    counted = (areas.sources, areas.notes, areas.entities)
    released = _stored_index_folders(*counted, vault_root=vault_root, only=areas.only, keep=keep)
    every = _stored_index_folders(*counted, vault_root=vault_root, only=areas.only)
    if released is None or every is None:
        # Without the folder counts nothing here can be decided, so a filtering caller reads no entry and no count.
        return ""
    if unrestricted and _holding(released) == _holding(every):
        # Nothing that a listing counts is withheld. A page outside the counted areas that the cut leaves out, such as
        # the layout record under `_Schema/`, is machinery that no listing lists.
        return None
    if kind == "log":
        return _built_log(text, vault_root, withholds=withholds, released_path=released_path)
    shown_folders = _folders_holding_pages(vault_root, released)
    hidden_folders = _folders_holding_pages(vault_root, every) - shown_folders
    registry = load_entity_types(vault_root)
    owned = _listing_counts(vault_root, areas, released, home_set=home_set, registry=registry)
    # The refresh's counts, over released pages only: a row of a type or folder that holds none reads 0.
    counts = _ListingCounts(
        sources=_ReleasedCounts(owned.sources),
        notes=_ReleasedCounts(owned.notes),
        entities=_ReleasedCounts(owned.entities),
        notes_by_subfolder=_ReleasedCounts(
            {folder: _ReleasedCounts(inner) for folder, inner in owned.notes_by_subfolder.items()},
            missing=_ReleasedCounts({}),
        ),
        shown_notes_rows=frozenset(
            (folder, row) for folder, inner in owned.notes_by_subfolder.items() for row, count in inner.items()
            if row and count
        ),
        shown_entity_types=frozenset(entity_type for entity_type, count in owned.entities.items() if count),
    )

    frame = _scaffold_listing(kind, vault_root)
    editor_uses_wrapper = kbdir.bound().layout is kbdir.Layout.NESTED and obsidian_uses_kb_root(vault_root)
    rebuild = _released_item(
        vault_root, withholds=withholds, released_path=released_path, folders=shown_folders | hidden_folders,
        hidden_folders=hidden_folders, editor_uses_wrapper=editor_uses_wrapper,
    )

    def _rewrite(logical: str) -> str:
        built = _render_listing(
            kind, _with_stored_entries(frame, logical, rebuild=rebuild), counts,
            vault_root=vault_root, owners=owners, registry=registry,
        )
        if kind == "notes":
            built = _with_released_subfolder_rows(built, owners, owned.notes_by_subfolder)
        return built

    # A `root` vault's short link is the shortest text that no other file shares, withheld files included, so its
    # length would tell the reader that a withheld page has the same name. The full path names the page alone.
    return render_wikilinks_for_vault(
        _rewritten_in_place(text, _rewrite), vault_root, shorten=False, editor_uses_wrapper=editor_uses_wrapper,
    )


def _holding(folders: Mapping[Path, Mapping[str, int]]) -> dict[Path, dict[str, int]]:
    """Folder counts without the folders that hold no counted page: a count over every page lists an empty folder
    with 0, and a count over released pages leaves it out, so only the folders that hold pages compare."""
    return {area: {folder: count for folder, count in direct.items() if count} for area, direct in folders.items()}


def _built_log(
    text: str, vault_root: Path, *, withholds: Callable[[str], bool],
    released_path: Callable[[tuple[str, ...]], str | None],
) -> str:
    head = _scaffold_listing("log", vault_root)
    return _rewritten_in_place(
        text, lambda logical: _released_log(logical, head=head, withholds=withholds, released_path=released_path)
    )


def _scaffold_listing(kind: str, vault_root: Path) -> str:
    """The scaffold page of a generated listing's kind, as a new vault of this vault's layout holds it."""
    from . import layout

    # `layout.of` reads the layout without binding it: a read must not move the process's managed root.
    return _scaffold_page(_SCAFFOLD_LISTINGS[kind], layout.of(vault_root), managed_join(""))


@cache
def _scaffold_page(page: str, vault_layout: Any, managed_prefix: str) -> str:
    # The scaffold is package data, so its text is fixed for a layout and the managed prefix that a `nested` vault's
    # links name (`scaffold_markdown` reads it through `managed_join`); both are the key.
    del managed_prefix
    from . import init

    return init.scaffold_page(page, vault_layout)


def _with_stored_entries(frame: str, stored: str, *, rebuild: Callable[[str], str | None]) -> str:
    """``frame`` with the stored list items that ``rebuild`` keeps, each in the frame's level-2 section of its title.

    Only a frame section that holds no list item of its own takes stored items: those are the lists that writers fill
    (recent activity, captures, entities). A section with the scaffold's own items (`By type`, `Counts`, the links of
    `Sections`) is the product's, and the refresh writes its rows from the released counts. Each item is
    rebuilt from its released names (`_released_item`): a continuation line, an alias and any other text on the
    line are the owner's."""
    lines = frame.split("\n")
    open_sections = [
        (title, start, end) for title, start, end in _level2_sections(lines)
        if not any(_is_list_item(line) for line in lines[start:end])
    ]
    wanted = {markdown_relations.heading_key(title) for title, _start, _end in open_sections}
    stored_lines = stored.split("\n")
    items: dict[str, list[str]] = {}
    for title, start, end in _level2_sections(stored_lines):
        key = markdown_relations.heading_key(title)
        if key in wanted:
            items.setdefault(key, []).extend(
                item for line in stored_lines[start:end] if _is_list_item(line) and (item := rebuild(line)) is not None
            )
    # From the last section back, so that an insertion leaves the earlier sections' line numbers in place.
    for title, start, end in reversed(open_sections):
        kept = items.get(markdown_relations.heading_key(title))
        if not kept:
            continue
        while end > start and not lines[end - 1].strip():
            end -= 1
        lines[end:end] = ["", *kept]
    return "\n".join(lines)


# The date that the writers put first in a recent item (`- 2026-01-02 — ...`): a check of the field's shape.
_ITEM_DATE = re.compile(r"(?:[-*+]|\d+[.)])[ \t]+(\d{4}-\d{2}-\d{2})\b")


def _item_names(line: str) -> tuple[list[str], list[str]]:
    """A list item's page names: its wikilink targets, without alias or heading, and its inline-code spans."""
    from .vault import find_body_wikilinks, split_wikilink_target

    links = [split_wikilink_target(match.group(0))[0] for match in find_body_wikilinks(line)]
    return [link for link in links if link], _code_spans(line)


def _level2_sections(lines: list[str]) -> list[tuple[str, int, int]]:
    """Each level-2 heading's title and the line range after it, up to the next heading of level 1 or 2."""
    bounds = [(index, level, title) for index, level, title in markdown_relations.iter_headings(lines) if level <= 2]
    return [
        (title, index + 1, bounds[position + 1][0] if position + 1 < len(bounds) else len(lines))
        for position, (index, level, title) in enumerate(bounds)
        if level == 2
    ]


def _with_released_subfolder_rows(
    text: str, owners: tuple[_NotesOwner, ...], by_subfolder: Mapping[str, Mapping[str, int]],
) -> str:
    """A restricted Notes listing with a row for each subfolder that holds a released page, under its type's section.

    The scaffold lists only the shipped subfolders, and a reader of the owner's page sees them all. A row carries the
    folder's name and released count and no description: the description is the owner's hand-written text in the
    stored page, which this listing never reads."""
    lines = text.split("\n")
    headings = [(index, level) for index, level, _title in markdown_relations.iter_headings(lines)]
    for position in reversed(range(len(headings))):
        index, level = headings[position]
        match = _NOTES_H3_COUNT.fullmatch(lines[index]) if level == 3 else None
        if match is None:
            continue
        folded = match.group("name").strip().casefold()
        owner = next((owner for owner in owners if folded in {title.casefold() for title in owner.titles}), None)
        # A home below a compiled area counts only its own row (`_refresh_notes_subindex_text`), so it lists none.
        if owner is None or len(owner.parts) != 1:
            continue
        end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
        listed = {plain.group("name") for line in lines[index + 1:end] if (plain := _PLAIN_FOLDER_BULLET.fullmatch(line))}
        lines[index + 1:index + 1] = [
            _plain_row(sub, count)
            for sub, count in sorted(by_subfolder.get(owner.parts[0], {}).items())
            if sub and count and sub not in listed
        ]
    return "\n".join(lines)


class _ReleasedCounts(dict):
    """Counts over a restricted caller's released pages. A row of a type or folder that holds none reads 0.

    The count rewriters leave a stored row alone when its key is absent, which keeps the owner's count of a type whose
    pages are all withheld; here an absent key answers `missing` whatever default the rewriter passes.
    """

    def __init__(self, counts: Mapping[str, Any], *, missing: Any = 0) -> None:
        super().__init__(counts)
        self.missing = missing

    def get(self, key: str, default: Any = None) -> Any:  # noqa: ARG002 - the rewriter's default is the leak
        return super().get(key, self.missing)


def _folders_holding_pages(vault_root: Path, folders: Mapping[Path, Mapping[str, int]]) -> set[str]:
    """The vault-relative folders, without a trailing slash, that hold a counted page at any depth."""
    holding: set[str] = set()
    for directory, direct in folders.items():
        area = directory.relative_to(vault_root).as_posix()
        # A `root` vault's Notes area is the vault root itself, whose folders carry no prefix.
        head = () if area == "." else (area,)
        for folder, count in direct.items():
            if not count:
                continue
            parts = folder.split("/") if folder else []
            for depth in range(len(parts) + 1):
                if path := "/".join((*head, *parts[:depth])):
                    holding.add(path)
    return holding


def _released_item(
    vault_root: Path,
    *,
    withholds: Callable[[str], bool],
    released_path: Callable[[tuple[str, ...]], str | None],
    folders: set[str],
    hidden_folders: set[str],
    editor_uses_wrapper: bool,
) -> Callable[[str], str | None]:
    """A stored list item as a restricted reader may read it, or None: its leading date and its page names, each
    written as the path that ``released_path`` resolved it to.

    An item must name at least one page, as a wikilink or inline code (`add`, `note` and `preserve` write a page's
    path in backticks), and every name must be a page that the reader may read. An item that names a counted folder
    (``folders``) is refused: its text carries the owner's count of the folder's pages, withheld ones included, as
    `adopt` writes it (`copied 2 selected file(s)`)."""
    def literal(name: str) -> str | None:
        # Backticks inside a name can pair with another label in the listing's own renderer.
        if "`" in name:
            return None
        code = f"`{name}`"
        return code if markdown_regions.inline_code(code) == (name,) else None

    def linked_label(path: str) -> str | None:
        target = obsidian_links.literal_page_text(path)
        # A delimiter can change this link or join it to a second label in the same item.
        if not obsidian_links.LINK_FILENAME_DELIMITERS.isdisjoint(target):
            return literal(path)
        displayed = render_wikilink_target(
            target, vault_root, shorten=False, editor_uses_wrapper=editor_uses_wrapper,
        )
        canonical = managed_join(displayed) if editor_uses_wrapper else displayed
        if (
            canonical == target and displayed == displayed.strip()
            and released_path((f"[[{displayed}]]",)) == path
        ):
            return f"[[{target}]]"  # The final rendering pass produces the spelling checked above.
        return literal(path)

    def _folder(target: str) -> str:
        target = target.strip().rstrip("/")
        return target if target.startswith(managed_join("")) else managed_join(target)

    # `adopt` wrote imported folders as plain text before it put them in backticks; such an entry names a hidden
    # folder by its path, written as under the managed root or below it, with a trailing slash.
    hidden_paths = {
        spelling + "/"
        for folder in hidden_folders
        for spelling in {folder, folder.removeprefix(managed_join(""))}
    }

    def rebuild(line: str) -> str | None:
        links, spans = _item_names(line)
        if (
            not (links or spans)
            or any(path in line for path in hidden_paths)
            or any(_folder(target) in folders for target in (*links, *spans))
        ):
            return None
        # One entry for each page, in the form it first appears: a wikilink or inline code.
        names: dict[str, str] = {}
        for name, link in (*((name, True) for name in links), *((name, False) for name in spans)):
            # A link keeps its page spelling. Inline code uses the listing's exact path lookup.
            forms = _spellings(name)
            path = released_path(tuple(f"[[{form}]]" for form in forms) if link else forms)
            if path is None:
                return None
            shown = _listing_name(path)
            rendered = linked_label(path) if link else literal(shown)
            if rendered is None:
                return None
            names.setdefault(shown, rendered)
        # A row with an ambiguous link cannot appear. Discard it before checking its prose or link aliases.
        if withholds(line):
            return None
        date = _ITEM_DATE.match(line.strip())
        listed = " ".join(names.values())
        return f"- {date.group(1)} — {listed}" if date else f"- {listed}"

    return rebuild


def _listing_name(path: str) -> str:
    """A resolved page's name as the listings write it: its path below the managed root, without `.md`."""
    return managed_relative(path).removesuffix(".md")


def _raw_heading_level(line: str) -> int | None:
    """The level (1 to 3) of a line that a reader of the raw text takes for a heading, or None."""
    stripped = line.lstrip()
    hashes = len(stripped) - len(stripped.lstrip("#"))
    return hashes if 1 <= hashes <= 3 and stripped[hashes:hashes + 1] in {" ", "\t"} else None


def _is_list_item(line: str) -> bool:
    """Whether ``line`` is an index entry: a bullet once its indent is removed, whatever the marker.

    The parser reads one line alone, so it takes a tab or four spaces of indent for a code block and misses a nested
    item (the shape Obsidian writes). An indented item is an entry as well, and the first-character test keeps the
    parse off the prose lines, which this runs over on every restricted read.
    """
    stripped = line.lstrip()
    return stripped.startswith("- ") or (
        stripped[:1] in {"-", "*", "+", *"0123456789"} and markdown_relations.opens_list_item(stripped)
    )


def _code_spans(text: str) -> list[str]:
    """The inline-code spans of ``text``, line by line: the odd pieces between backticks."""
    return [piece.strip() for line in text.split("\n") for piece in line.split("`")[1::2] if piece.strip()]


def _spellings(name: str) -> tuple[str, ...]:
    """A listing's page name as written and under the managed root, which a vault opened at that root leaves off."""
    rooted = managed_join(name)
    return (name,) if name == rooted or name.startswith(managed_join("")) else (name, rooted)


# The heading that the log writers produce, `## [<stamp>] <op> | <title>` (`vault.prepend_log_entry`, and the
# `_prepend_log_entry` of `edit`, `link`, `note` and `preserve`, `_prepend_replace_log_entry` of `replace`, and
# `_update_log` here): a check of that closed format's shape, not of meaning. Any other line that starts a section is
# the owner's text. A stamp outside the date shape thins a restricted reader's log, never widens it.
_LOG_ENTRY_HEADING = re.compile(r"## \[(?P<stamp>[^\]\n]+)\] (?P<op>[a-z_\-]+) \| (?P<title>[^\n]+)")
_LOG_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?")


def _released_log(
    text: str,
    *,
    head: str,
    withholds: Callable[[str], bool],
    released_path: Callable[[tuple[str, ...]], str | None],
) -> str:
    """``log.md`` as a restricted reader reads it: the scaffold's ``head`` and, for each entry that names only pages
    the caller may read, its date and the page that ``released_path`` resolved its title to (`## [<date>] <page>`).
    The op word is left out with the rest of the owner's text: the writers' op names are open-ended, so no closed set
    can tell one from a word typed into a heading of the same shape.

    An entry is a ``## [<stamp>] <op> | <title>`` section. Its title is the page's path, and its body's wikilinks are
    escaped as inline code (``escape_wikilinks_for_log``); each must be released. The body is left out: it is free
    text and an operation record, which name more than the filter decides. So is the stored text before the first
    entry and every section whose heading is not an entry's.
    """
    sep = text.find(LOG_SEPARATOR)
    rest = text if sep == -1 else text[sep + len(LOG_SEPARATOR):]
    kept = []
    for section in re.split(r"(?m)^(?=## )", rest)[1:]:  # The log's own entry heading.
        heading, _, body = section.partition("\n")
        entry = _LOG_ENTRY_HEADING.fullmatch(heading.rstrip())
        if entry is None or _LOG_STAMP.fullmatch(entry.group("stamp")) is None or withholds(section):
            continue
        path = released_path(_spellings(entry.group("title").strip()))
        # A span that names no page, such as other code, withholds the entry too, which only thins the log.
        if path is None or any(released_path(_spellings(name)) is None for name in _code_spans(body)):
            continue
        kept.append(f"## [{entry.group('stamp')}] {_listing_name(path)}")
    return head.rstrip("\n") + "\n" + "".join(f"\n{heading}\n" for heading in kept)
