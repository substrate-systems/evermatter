"""init: bootstrap a fresh Evermatter scaffold into a vault.

A new user (no existing KB) needs the three load-bearing files — `index.md`,
`log.md`, `_Schema/SKILL.md` — plus the typed folder tree, before the writers
work. `init_vault` lays the whole structure down in one shot from the bundled
`_scaffold/`. The shipped `_Schema` is a genericized snapshot of the canonical
contract (placeholder projects/paths); adapt `project-keys.yaml` to your own.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from . import indexes, layout, note_types, obsidian_links
from .entity_types import (
    ENTITY_TYPE_REGISTRY,
    extension_registry_path,
    load_entity_types,
)
from .held_fs import vault_name_key
from .kbdir import Layout, managed_join, managed_root, managed_root_rel, outside_managed_root
from .vault import (
    PathGuard,
    PathGuardError,
    PlannedWrite,
    _is_vault,
    batch_atomic_write,
    find_body_wikilinks,
    read_guarded_bytes,
    read_guarded_text,
    render_wikilinks_for_vault,
    shipped_schema_target,
)

_SCAFFOLD = Path(__file__).parent / "_scaffold"

#: The layout of a vault that `init` creates when the caller names none: the vault root is the managed root.
NEW_VAULT_LAYOUT = Layout.ROOT


def _area_folders(vault_layout: Layout, vault_root: Path | None) -> tuple[str, ...]:
    """The typed folder tree laid down up-front: every shipped type's area, and a group per core entity type.

    The note-type registry names the areas and `vault_layout` places them. A `root` vault also gets
    every area its registries define, so an overlay-defined compiled type has its folder after an
    overlay too. Without a `vault_root` only the shipped areas count. Deeper folders
    (Sources/Articles, Notes/Research/<Project>, ...) are created on demand by the writers.
    """
    folders: list[str] = []
    for note_type in note_types.shipped():
        area = layout.area_folder(note_type, vault_layout)
        if area is None:
            continue
        folders.append(area)
        if note_types.entity(note_type):
            folders.extend(f"{area}/{definition.folder}" for definition in ENTITY_TYPE_REGISTRY)
    if vault_layout is Layout.ROOT and vault_root is not None:
        try:
            areas = layout.load_registry(vault_root).areas
        except PathGuardError as error:
            # A linked or unreadable registry: init names the file to fix, as status and doctor do.
            raise layout.registry_read_error(vault_root) from error
        folders.extend(sorted(areas))
    return tuple(dict.fromkeys(folders))


def _entity_area(vault_layout: Layout) -> str:
    """The folder that holds a group folder for each entity type."""
    for note_type in note_types.shipped(note_types.entity):
        area = layout.area_folder(note_type, vault_layout)
        if area is not None:
            return area
    raise LookupError("the shipped note-type pack has no entity type with a folder")


#: Scaffold entries the PRODUCT owns: the governance contract the agent follows.
#: `install-skill` redeploys its copy of these from this same source on every
#: upgrade, but `init` is skipped once a managed root exists, so the vault
#: copy stayed frozen at whatever version created the vault. The two then drift,
#: and both are live — `product_invoke` resolves the vault copy while agents
#: read the deployed one — which makes it a correctness problem, not clutter
#: (#488).
#:
#: Everything NOT matched here is per-vault configuration the user owns
#: (project-keys.yaml, relation-registry.yaml, semantic-language-registry.yaml,
#: traversal-profiles.yaml) or their own content, and is never overwritten.
_SHIPPED_SCHEMA_GLOBS = (
    "_Schema/SKILL.md",
    "_Schema/examples/**/*.md",
    "_Schema/references/*.md",
    "_Schema/workflow-skills/*/SKILL.md",
    "_Schema/workflow-skills/*/LICENSE.txt",
    # The registry of those skills. Product-owned for the same reason they are,
    # and it has to travel with them: a reader resolving a skill path relative to
    # this file would otherwise look in the directory the skills just left. It
    # was also absent from this list before, which meant `refresh_shipped_schema`
    # never updated it and a vault's index could drift from the skills it names.
    "_Schema/workflow-skills/index.yaml",
)


def shipped_schema_sources() -> list[Path]:
    """Product-owned scaffold files, resolved from the bundled package."""
    found: list[Path] = []
    for pattern in _SHIPPED_SCHEMA_GLOBS:
        found.extend(sorted(_SCAFFOLD.glob(pattern)))
    return found


# The scaffold's top index links the `nested` layout's Notes hub. The link syntax and the hub path are
# fixed by the scaffold file, and a `root` vault has no hub, so the link becomes the text it showed
# (`obsidian_links.link_label`, the rule that the relayout applies to every link to the hub).
_NOTES_HUB_LINK = re.compile(
    r"\[\[(" + re.escape(note_types.NOTES_HUB_PAGE.removesuffix(".md")) + r"\|[^\]]+)\]\]"
)


def _shipped_text(src: Path) -> str:
    """Scaffold file text as deployed to a vault: release placeholders filled."""
    text = src.read_text(encoding="utf-8")
    if src.suffix == ".md":
        from . import package_skills

        text = package_skills.render_shipped_markdown(text)
    return text


def scaffold_markdown(src: Path, vault_layout: Layout) -> str:
    """The text that a vault of `vault_layout` holds for the scaffold Markdown file `src`.

    A product-owned doc keeps the text that `refresh_shipped_schema` deploys. A page in the managed root
    writes each link target relative to that root, and takes the layout's form: a `nested` vault holds
    the target below its wrapper folder, the vault-relative form that a fix pass writes, so a new vault
    has no link for maintenance to rewrite; a `root` vault has no Notes hub, so the hub link keeps only
    its alias.
    """
    text = _shipped_text(src)
    if src in shipped_schema_sources():
        return text
    if vault_layout is Layout.ROOT:
        return _NOTES_HUB_LINK.sub(lambda match: obsidian_links.link_label(match.group(1)), text)
    laid = text
    for match in reversed(find_body_wikilinks(text)):
        target, separator, alias = match.group(0)[2:-2].partition("|")
        link = f"[[{managed_join(target, layout=vault_layout)}{separator}{alias}]]"
        laid = laid[: match.start()] + link + laid[match.end() :]
    return laid


def scaffold_page(relative: str, vault_layout: Layout) -> str:
    """The text that a new vault of `vault_layout` holds for the scaffold page at `relative` (`Sources/index.md`)."""
    return scaffold_markdown(_SCAFFOLD / relative, vault_layout)


def _shipped_bytes(src: Path, vault_layout: Layout) -> bytes:
    """Scaffold file bytes as deployed to a vault store."""
    if src.suffix == ".md":
        return scaffold_markdown(src, vault_layout).encode("utf-8")
    return src.read_bytes()


def _adapt_copy_to_layout(src: Path, dest: Path, vault_layout: Layout) -> None:
    """Rewrite the copy `dest` of the scaffold page `src` for `vault_layout`, only when it differs."""
    if dest.suffix != ".md":
        return
    text = dest.read_text(encoding="utf-8")
    adapted = scaffold_markdown(src, vault_layout)
    if adapted != text:
        dest.write_text(adapted, encoding="utf-8", newline="\n")


def restore_shipped_schema(vault_root: Path) -> list[str]:
    """Put back the shipped files that a start reads, when they are missing from a folder known to be a vault.

    This machine's completed state record proves that a vault was at this path, and one of its lists proves
    that it still is: a folder that lost its content (a drive that is not connected) has the record too. Without
    both, the start answers as it does for any folder that is no vault. A file that is there keeps its text.
    """
    from . import needed_pages, schema, state_migration

    vault_root = Path(vault_root)
    if not vault_root.is_dir():
        return []
    if _is_vault(vault_root):
        layout.bind(vault_root)
        try:
            schema.load_source_schema(vault_root)
            return []
        except schema.SchemaParseError:
            pass
    if not state_migration.migration_completed(vault_root):
        return []
    layout.bind(vault_root)
    if not needed_pages.a_list_is_here(vault_root):
        return []
    if _store_mode(vault_root):
        # Only the thread that serves the store may write in such a vault, and a start has none yet.
        raise RuntimeError("stop the service and run `evermatter init --force`, which puts them back in this vault")
    return refresh_shipped_schema(vault_root, only_missing=True)


def refresh_shipped_schema(vault_root: Path, *, only_missing: bool = False) -> list[str]:
    """Re-deploy the product-owned governance docs into an existing vault.

    Returns the vault-relative paths actually rewritten — empty when already
    current, so a caller can say "nothing to do" honestly. Only files whose
    bytes differ are touched, so this is a no-op on a current vault and never
    churns mtimes for the file watcher.

    Deliberately NOT `init_vault(force=True)`: that overlays the whole scaffold,
    including the listings, and adds each settings file the vault lacks.

    `only_missing` writes the absent files and leaves every file that is there as it is.
    """
    vault_root = Path(vault_root)
    vault_root.mkdir(parents=True, exist_ok=True)
    kb = managed_root(vault_root)
    if not kb.is_dir():
        return []
    from . import workflow_contracts

    workflow_contracts.ensure_migration_marker(vault_root)
    refreshed: list[str] = []
    writes: list[PlannedWrite] = []
    for src in shipped_schema_sources():
        # `_Schema/SKILL.md` -> `<vault>/.exomem/schema/SKILL.md`. The scaffold
        # keeps its `_Schema/` prefix because that is the shape the claude.ai
        # `.skill` zip and `install-skill` both deploy; only the vault's copy
        # moves out of the note namespace (#488).
        relative = src.relative_to(_SCAFFOLD).as_posix().split("/", 1)[1]
        dest = shipped_schema_target(vault_root) / relative
        text = _shipped_text(src)
        try:
            current, guard = read_guarded_text(vault_root, dest)
            if only_missing or current == text:
                continue
        except FileNotFoundError:
            try:
                guard = PathGuard.capture(
                    vault_root, dest.relative_to(vault_root).as_posix(), leaf_policy="absent"
                )
            except PathGuardError as error:
                raise workflow_contracts.WorkflowContractError(
                    "WORKFLOW_CONTRACT_MIGRATION_INDETERMINATE"
                ) from error
        except (OSError, UnicodeDecodeError, PathGuardError) as error:
            raise workflow_contracts.WorkflowContractError(
                "WORKFLOW_CONTRACT_MIGRATION_INDETERMINATE"
            ) from error
        writes.append(PlannedWrite(dest, text, guard=guard))
        refreshed.append(dest.relative_to(vault_root).as_posix())
    if writes:
        try:
            batch_atomic_write(writes, vault_root=vault_root)
        except PathGuardError as error:
            raise workflow_contracts.WorkflowContractError(
                "WORKFLOW_CONTRACT_MIGRATION_INDETERMINATE"
            ) from error
    return refreshed


def _store_mode(vault_root: Path) -> bool:
    from .vault_store import mode

    return mode.store_mode_active(vault_root)


def _commit_offline(vault_root: Path, operation: str, change_of) -> dict:
    """Commit ``change_of(view)`` to a store-mode vault as the offline owner, in one transaction.

    Reclaiming schema pages takes the same lease and writer as ``store-mode migrate`` and
    ``rollback``. ``change_of`` reads the store under that writer and returns the change,
    or None when there is nothing to commit.
    """
    from .collection_store import admission
    from .vault_store import read, write

    def step(_session, _token, writer) -> None:
        with read.snapshot(vault_root) as view:
            change = change_of(view)
        if change is not None:
            write.commit(writer, change)

    return admission.store_mode_route(Path(vault_root).resolve(), operation, step)


def scaffold_folders() -> tuple[str, ...]:
    """Every folder of the shipped scaffold, relative to the managed root: the layout a new vault starts with."""
    return tuple(sorted(path.relative_to(_SCAFFOLD).as_posix() for path in _SCAFFOLD.rglob("*") if path.is_dir()))


def _scaffold_plan(
    vault_root: Path, vault_layout: Layout
) -> tuple[list[Path], list[tuple[Path, Path]]]:
    """The folders an overlay creates, and each scaffold file with where an overlay puts it.

    It writes nothing. The activation conventions are left out: the packaged ones are the base
    registry, not the add/drop grammar accepted at this vault-owned override path, so even a force
    overlay leaves an owner's override intact.
    """
    kb = managed_root(vault_root, layout=vault_layout)
    # The product-owned markdown lands outside the note namespace; everything else -- index.md,
    # log.md, the typed tree, and the per-vault YAML registries that also live under `_Schema/` --
    # is the user's and stays in the managed root where they can see and edit it (#488).
    product_owned = {source.relative_to(_SCAFFOLD) for source in shipped_schema_sources()}
    folders: list[Path] = []
    plan: list[tuple[Path, Path]] = []
    for src in sorted(_SCAFFOLD.rglob("*")):
        scaffold_rel = src.relative_to(_SCAFFOLD)
        if scaffold_rel == Path("_Schema/activation-conventions.yaml"):
            continue
        # The scaffold ships the `nested` layout's compiled parent. A `root` vault has no such level:
        # its compiled areas are top-level folders, which `_area_folders` creates.
        if vault_layout is Layout.ROOT and scaffold_rel.parts[0] == note_types.NOTES_FOLDER:
            continue
        if scaffold_rel in product_owned:
            dest = shipped_schema_target(vault_root) / scaffold_rel.as_posix().split("/", 1)[1]
        else:
            dest = kb / scaffold_rel
        if src.is_dir():
            # A directory that exists only to hold product-owned markdown is not created in the
            # managed root at all; its files carry their own `mkdir(parents=True)` at the new
            # location.
            if not any(str(candidate).startswith(str(scaffold_rel)) for candidate in product_owned):
                folders.append(dest)
            continue
        plan.append((src, dest))
    return folders, plan


def _is_owner_setting(rel: str) -> bool:
    """Whether `rel` is one of the settings files in `_Schema/`: an overlay adds a missing one and never replaces one."""
    from .vault_store import ownership

    return ownership.is_schema_overlay(rel)


def _overlay_in_store(vault_root: Path) -> dict:
    """``init --force`` on a store-mode vault, as the offline owner.

    One guarded batch commits the scaffold pages that the store holds differently or lacks, and
    writes the shipped files that differ on disk and the missing scaffold folders. The projector
    publishes the stored pages. Keep an existing Entities index and refresh its counts from the
    store in the same commit. A rerun with nothing to change commits nothing.
    """
    from . import workflow_contracts
    from .activation_manifest import manifest_path, new_manifest
    from .cli_ops import OpError
    from .collection_store import admission
    from .vault_store import ownership, read

    vault_layout = layout.bind(vault_root).layout
    kb = managed_root(vault_root)
    folders, files = _scaffold_plan(vault_root, vault_layout)
    pages: dict[str, Path] = {}
    copies: list[tuple[Path, Path]] = []
    for src, dest in files:
        rel = dest.relative_to(vault_root).as_posix()
        if ownership.classify(rel) is ownership.Ownership.PAGE:
            pages[rel] = src
        else:
            copies.append((src, dest))
    marker = workflow_contracts.migration_marker_path(vault_root).relative_to(vault_root).as_posix()
    manifest = manifest_path(vault_root).relative_to(vault_root).as_posix()
    entity_directory = kb / _entity_area(vault_layout)
    entities = entity_directory.relative_to(vault_root).as_posix()
    entity_index = f"{entities}/index.md"
    entity_registry = load_entity_types(vault_root)
    def page_writes(view: read.StoreSnapshot) -> list[PlannedWrite]:
        current = view.bodies(pages)
        puts: dict[str, bytes] = {}
        for rel, src in pages.items():
            data = _shipped_bytes(src, vault_layout)
            if rel in current and (rel == entity_index or _is_owner_setting(rel) or current[rel] == data):
                continue
            puts[rel] = data
        index = puts.get(entity_index, current.get(entity_index))
        if index is not None:
            text = index.decode("utf-8")
            counts = indexes._count_entities(
                entity_directory, registry=entity_registry,
                stored_folders={
                    parent[len(entities) + 1:].removesuffix("/"): count
                    for _, parent, count in view.index_folder_counts((entities,))
                },
            )
            refreshed = render_wikilinks_for_vault(
                indexes._rewritten_in_place(
                    text,
                    lambda body: indexes._refresh_entities_subindex_text(
                        body, counts_by_type=counts, registry=entity_registry
                    ),
                ),
                vault_root,
            )
            if refreshed != text:
                puts[entity_index] = refreshed.encode("utf-8")
        for rel, missing in (
            (marker, workflow_contracts.new_migration_marker(vault_root)),
            (manifest, new_manifest(vault_root)),
        ):
            if missing is not None:
                puts[rel] = missing.encode("utf-8")
        return [
            PlannedWrite(vault_root / rel, body.decode("utf-8"), guard=PathGuard.of_stored(
                rel, hashlib.sha256(current[rel]).hexdigest() if rel in current else None,
            ))
            for rel, body in sorted(puts.items())
        ]

    def shipped_differs(dest: Path, data: bytes) -> bool:
        try:
            return read_guarded_bytes(vault_root, dest)[0] != data
        except (OSError, PathGuardError):
            return True  # The write's own guard judges a path that this read cannot.

    def overlay() -> dict:
        directories = folders + [kb / folder for folder in _area_folders(vault_layout, vault_root)]
        registry = extension_registry_path(vault_root).relative_to(vault_root).as_posix()
        if read.page_exists(vault_root, registry):
            directories.extend(
                entity_directory / definition.folder
                for definition in entity_registry.extensions.values() if definition.status == "active"
            )
        try:
            with read.snapshot(vault_root) as view:
                writes = page_writes(view)
            shipped = [(dest, _shipped_bytes(src, vault_layout)) for src, dest in copies]
            changed = [(dest, data) for dest, data in shipped if shipped_differs(dest, data)]
            if not changed and not all(directory.is_dir() for directory in directories):
                # A missing folder rides on a shipped file's guarded write, which the batch needs to create it.
                changed = shipped[:1]
            for position, (dest, data) in enumerate(changed):
                relative = dest.relative_to(vault_root).as_posix()
                policy = "stable" if dest.exists() else "absent"
                writes.append(PlannedWrite(
                    dest, data.decode("utf-8"),
                    guard=PathGuard.capture(vault_root, relative, leaf_policy=policy),
                    ensure_directories=tuple(directories) if position == 0 else (),
                ))
            written = batch_atomic_write(writes, vault_root=vault_root, post_commit_fanout=False) if writes else []
        except PathGuardError as error:
            raise OpError(error.code, str(error), "Restore safe scaffold destinations and retry.") from error
        return {"created": [dest.relative_to(vault_root).as_posix() for dest in written]}

    report = admission.store_mode_write(vault_root, "evermatter init --force", overlay, operator=True)
    return {"vault": str(vault_root), "kb": str(kb), "layout": vault_layout.value, **report}


def _existing_layout(vault_root: Path) -> Layout | None:
    """The layout of the vault that `vault_root` already holds, or None for a folder that holds no vault.

    The layout record decides. An older nested store remains a vault when its wrapper projection
    is absent. A `_Schema/` at the vault root with no record refuses (`LayoutError`).
    """
    resolved = layout.inspect(vault_root)
    wrapper = managed_root(vault_root, layout=Layout.NESTED)
    if resolved.record is not None or wrapper.exists() or _store_mode(vault_root):
        return resolved.layout
    return None


def layout_for(vault_root: Path) -> tuple[Layout, bool]:
    """The layout that `init_vault` gives `vault_root` when no layout is asked for, and whether the folder already is a vault.

    For a message shown before `init_vault` runs, such as the setup wizard's scan report. It raises
    ``LayoutError`` where `init_vault` would.
    """
    existing = _existing_layout(vault_root)
    return (existing or NEW_VAULT_LAYOUT, existing is not None)


def created_names(vault_root: Path | None) -> frozenset[str]:
    """The top-level names that `init` creates in a new `root` vault at `vault_root`.

    They are the scaffold's folders and files and the area of each registered type. None reads no
    vault: the names that every vault gets, without the areas of its own registries.
    """
    base = Path() if vault_root is None else vault_root
    folders, files = _scaffold_plan(base, Layout.ROOT)
    names = {path.relative_to(base).parts[0] for path in (*folders, *(dest for _src, dest in files))}
    areas = _area_folders(Layout.ROOT, vault_root)
    return frozenset(names | {area.partition("/")[0] for area in areas})


def _unmanaged_entries(vault_root: Path) -> list[str]:
    """The top-level entries that a new `root` vault's folder already holds, for the layout record to list (O4).

    A dot name and the import staging folder are outside the managed root without a listing. An entry
    that carries a name the product owns at the managed root (`layout.product_names`) is refused rather
    than listed: a listed entry is outside the managed root, so the product would write into it or
    refuse its own feature there (a `_trash/` folder that is not the trash, a `Records/` folder that
    no collection governs). The refusal costs a user with such a folder a second run with
    `--layout nested`, and it keeps their files from becoming pages unasked.
    """
    held = sorted(
        entry.name
        for entry in os.scandir(vault_root)
        if not outside_managed_root(entry.name, layout=Layout.ROOT, unmanaged=())
    )
    owned = layout.product_names(vault_root)
    taken = [name for name in held if vault_name_key(name) in owned]
    if taken:
        raise layout.LayoutError(
            "INIT_NAME_TAKEN",
            f"{vault_root} holds {', '.join(taken)}, and a root vault keeps a folder or file of that "
            "name for its own pages and files.",
            f"Move {', '.join(taken)} out of {vault_root}, or run `evermatter init --layout nested` to "
            f"keep it beside the {managed_root_rel(layout=Layout.NESTED)} folder.",
        )
    return held


def init_vault(
    vault_root: Path,
    *,
    force: bool = False,
    only_missing: bool = False,
    initialize_state: bool = True,
    vault_layout: Layout | str | None = None,
) -> dict:
    """Create a vault at `vault_root` with the starter scaffold, in `vault_layout` (default `NEW_VAULT_LAYOUT`).

    Copies the bundled scaffold (index.md, log.md, _Schema/) and lays down the typed folder tree. A
    new `root` vault also gets its layout record, listing the entries that the folder already held. A
    folder that already is a vault keeps its layout: ``init`` never converts a vault, and an explicit
    `vault_layout` that differs from it raises ``LayoutError``. It raises ``FileExistsError`` for an
    existing vault unless ``force=True`` (which overlays the scaffold without deleting any existing
    file or replacing one in `_Schema/`). ``only_missing=True`` adds the scaffold files that are not
    there to a folder on file storage and changes no file that is, also behind a linked folder; a folder that shows
    no vault becomes a new one. A genuinely new vault also receives its empty
    external state manifest, which records that the vault starts in shared original storage. The layout is
    active at once when this process proves launcher support, and otherwise at the first service start that does (``original_storage`` in the
    result says which). Callers building a renameable staging vault must pass ``initialize_state=False``,
    initialize state only after publication and then call ``original_pool.activate_new``, because the
    per-vault state key binds the final vault path. An overlay of an existing vault never changes its
    original storage. The process is bound to the vault's layout from here on, so the callers that
    follow read the same managed root.
    """
    from . import needed_pages

    vault_root = Path(vault_root)
    existing = _existing_layout(vault_root)
    wanted = None if vault_layout is None else Layout(vault_layout)
    if existing is not None and wanted is not None and wanted is not existing:
        raise layout.LayoutError(
            "LAYOUT_CONFLICT",
            f"{vault_root} is a {existing.value} vault, and init never changes a vault's layout.",
            f"Leave out the layout to keep it as {existing.value}, or run "
            "`evermatter store-mode relayout --plan` to see how a move would go.",
        )
    chosen = NEW_VAULT_LAYOUT if existing is None and wanted is None else existing or wanted
    if force and _store_mode(vault_root):
        return _overlay_in_store(vault_root)
    vault_root.mkdir(parents=True, exist_ok=True)
    fresh_vault = existing is None or only_missing and not needed_pages.shows_a_vault(vault_root)
    if fresh_vault and chosen is Layout.ROOT:
        layout.write_record(vault_root, chosen, _unmanaged_entries(vault_root))
    layout.bind(vault_root)
    kb = managed_root(vault_root)
    in_store = only_missing and _store_mode(vault_root)
    if not fresh_vault and not force and (not only_missing or in_store):
        raise FileExistsError(
            f"{vault_root} already holds a vault in the single store, which holds its pages, so nothing is missing from the folder."
            if in_store else
            f"{vault_root} already holds a vault. Use --force to replace its scaffold files outside `_Schema/`, "
            "--add-missing to add only those that are not there, or choose an empty vault."
        )

    created: list[str] = []
    from . import package_skills, workflow_contracts

    workflow_contracts.ensure_migration_marker(vault_root)
    folders, files = _scaffold_plan(vault_root, chosen)
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
    for src, dest in files:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if (dest.exists() or dest.is_symlink() and only_missing) and (
            not force
            or dest == kb / _entity_area(chosen) / "index.md"
            or _is_owner_setting(dest.relative_to(vault_root).as_posix())
        ):
            continue
        package_skills.copy_shipped_file(src, dest)
        _adapt_copy_to_layout(src, dest, chosen)
        created.append(dest.relative_to(vault_root).as_posix())

    for folder in _area_folders(chosen, vault_root):
        (kb / folder).mkdir(parents=True, exist_ok=True)

    entity_registry = load_entity_types(vault_root)
    if extension_registry_path(vault_root).is_file():
        for definition in entity_registry.extensions.values():
            if definition.status == "active":
                (kb / _entity_area(chosen) / definition.folder).mkdir(parents=True, exist_ok=True)

    entity_index = kb / _entity_area(chosen) / "index.md"
    if entity_index.is_file() and (not only_missing or entity_index.relative_to(vault_root).as_posix() in created):
        current = entity_index.read_text(encoding="utf-8")
        refreshed = indexes._refresh_entities_subindex_text(
            current,
            counts_by_type=indexes._count_entities(
                kb / _entity_area(chosen), registry=entity_registry, vault_root=vault_root
            ),
            registry=entity_registry,
        )
        refreshed = render_wikilinks_for_vault(refreshed, vault_root)
        if refreshed != current:
            entity_index.write_text(refreshed, encoding="utf-8")

    from .activation_manifest import ensure_manifest, manifest_path

    activation_path = manifest_path(vault_root)
    activation_missing = not activation_path.exists()
    ensure_manifest(vault_root)
    if activation_missing:
        created.append(activation_path.relative_to(vault_root).as_posix())

    from . import state_migration

    if fresh_vault and initialize_state:
        authority = state_migration.assert_offline_migration_authority(
            source="fresh vault initialization",
        )
        state_migration.migrate_vault_state_offline(
            vault_root,
            authority=authority,
        )
        from . import original_pool

        storage = original_pool.activate_new(vault_root, authority=authority)
        report = {
            "vault": str(vault_root),
            "kb": str(kb),
            "created": created,
            "layout": chosen.value,
            "original_storage": storage,
        }
        from .collection_store import capability
        from .vault_store import default_migration

        if capability.vault_store_default_enabled():
            if (refusal := default_migration.new_vault_refusal(vault_root)) is not None:
                report["store_mode"] = False
                report["store_mode_reason"] = refusal
                return report
            try:
                migration = default_migration.migrate_new_vault(
                    vault_root, why="initializing this vault in store mode"
                )
            except Exception as error:  # noqa: BLE001 - the vault exists and works on files; the report says why
                from .vault_store import mode

                report["store_mode"] = mode.store_mode_active(vault_root)
                report["store_mode_reason"] = " ".join(filter(None, (str(error), getattr(error, "remediation", None))))
                return report
            report["store_mode"] = True
            # No downtime figure: the upgrade estimate prices a stop and restart, and init migrates a vault
            # that nothing serves yet, before this report returns.
            report["store_migration"] = {
                "pages": migration["pages"],
                "collection_store": migration["collection_store"],
            }
        return report

    report = {"vault": str(vault_root), "kb": str(kb), "created": created, "layout": chosen.value}
    if only_missing and not state_migration.has_record(vault_root) and not state_migration.bootstrap_fresh_state(vault_root):
        # There is state to move, and only a person can say that no service writes it meanwhile.
        report["state_step"] = (
            "This vault has state files of an older version, which were left as they are. Stop every process that can "
            "write this vault, then run `evermatter maintain --migrate-state --offline`."
        )
    return report


def reclaim_legacy_shipped_schema(vault_root: Path, *, apply: bool = False) -> dict:
    """Remove the pre-#488 copy of the shipped markdown from the note namespace.

    Explicit by design, and `apply=False` by default. An upgrade that silently
    deletes 265 KB from inside a user's Obsidian vault is the wrong behaviour
    even when every byte is reproducible from the package -- the vault is the
    artifact the product promises the user owns, and a deletion inside it should
    be something they asked for.

    Removes a legacy file ONLY when the new location holds one with identical
    bytes, and only for paths matching `_SHIPPED_SCHEMA_GLOBS`. A legacy file the
    user has edited is reported as declined rather than deleted, because the edit
    is the only copy of whatever they changed. Everything else under `_Schema/` --
    the YAML registries, `contracts/`, `relation-reviews/`, `private-skills/`, the
    activation manifest, and anything they put there themselves -- is out of
    scope and never inspected.
    """
    vault_root = Path(vault_root)
    if _store_mode(vault_root):
        return _reclaim_in_store(vault_root, apply=apply)
    legacy_root = managed_root(vault_root, layout=Layout.NESTED) / "_Schema"
    target_root = shipped_schema_target(vault_root)
    removed: list[str] = []
    declined: list[dict[str, str]] = []
    reclaimed_bytes = 0

    for source in shipped_schema_sources():
        relative = source.relative_to(_SCAFFOLD).as_posix().split("/", 1)[1]
        legacy = legacy_root / relative
        current = target_root / relative
        if not legacy.is_file():
            continue
        if not current.is_file():
            declined.append({"path": relative, "reason": "not yet deployed to .exomem/schema"})
            continue
        try:
            if legacy.read_bytes() != current.read_bytes():
                declined.append({"path": relative, "reason": "differs from the deployed copy"})
                continue
            size = legacy.stat().st_size
            if apply:
                legacy.unlink()
            removed.append(relative)
            reclaimed_bytes += size
        except OSError as error:
            declined.append({"path": relative, "reason": f"unreadable ({error})"})

    if apply:
        # Only directories the removals emptied, and only if they are empty --
        # never a directory still holding anything, which by definition is not
        # product-owned.
        for candidate in sorted(
            (path for path in legacy_root.rglob("*") if path.is_dir()),
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            try:
                candidate.rmdir()
            except OSError:
                pass

    return {
        "applied": apply,
        "removed": removed,
        "declined": declined,
        "reclaimed_kb": round(reclaimed_bytes / 1024, 1),
    }


def _reclaim_in_store(vault_root: Path, *, apply: bool) -> dict:
    """``reclaim_legacy_shipped_schema`` on a store-mode vault, where the legacy copies are pages.

    The preview and the apply compare the stored bytes with the deployed copy, so a preview names
    exactly what the apply removes. The apply deletes the equal pages in one commit as the offline
    owner, each bound to the bytes it compared, and names every folder under the overlay: the
    projector removes the pages' files and then each of those folders that is empty, as file mode
    removes them.
    """
    from .vault_store import read, write

    legacy = managed_join("_Schema", layout=Layout.NESTED)
    target_root = shipped_schema_target(vault_root)
    relatives = [
        source.relative_to(_SCAFFOLD).as_posix().split("/", 1)[1]
        for source in shipped_schema_sources()
    ]
    report: dict = {}

    def judge(view) -> write.StoreChange | None:
        stored = view.bodies(f"{legacy}/{relative}" for relative in relatives)
        removed: list[str] = []
        declined: list[dict[str, str]] = []
        reclaimed = 0
        expect: dict[str, write.Expect] = {}
        for relative in relatives:
            body = stored.get(f"{legacy}/{relative}")
            if body is None:
                continue
            current = target_root / relative
            if not current.is_file():
                declined.append({"path": relative, "reason": "not yet deployed to .exomem/schema"})
                continue
            try:
                same = body == current.read_bytes()
            except OSError as error:
                declined.append({"path": relative, "reason": f"unreadable ({error})"})
                continue
            if not same:
                declined.append({"path": relative, "reason": "differs from the deployed copy"})
                continue
            removed.append(relative)
            reclaimed += len(body)
            expect[f"{legacy}/{relative}"] = write.Expect(
                sha256=hashlib.sha256(body).hexdigest()
            )
        report.update(
            applied=apply,
            in_store=True,
            removed=removed,
            declined=declined,
            reclaimed_kb=round(reclaimed / 1024, 1),
        )
        if not apply or not expect:
            return None
        # File mode then removes each folder under the overlay that is empty; the projector does
        # the same once the deleted pages' files are gone.
        legacy_root = vault_root / legacy
        folders = tuple(
            sorted(
                path.relative_to(vault_root).as_posix()
                for path in legacy_root.rglob("*")
                if path.is_dir() and not path.is_symlink()
            )
        )
        return write.StoreChange(
            write.Origin.GOVERNED,
            "evermatter reclaim-schema --apply",
            deletes=tuple(write.PageDelete(rel) for rel in expect),
            expect=expect,
            vacated_folders=folders,
        )

    if apply:
        _commit_offline(vault_root, "evermatter reclaim-schema --apply", judge)
    else:
        with read.snapshot(vault_root) as view:
            judge(view)
    return report
