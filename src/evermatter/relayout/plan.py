"""The read-only relayout plan: where every file goes, and what has to change with it.

`plan(vault_root)` reads a `nested` vault (the managed folder inside the vault root) and
describes the move to `root` (the managed folder's content at the vault root). It writes
nothing, takes no lease and holds no page body after it has used it. It reads in two passes:

1. Facts. Every Markdown file is read once for what the page says about itself
   (`facts.PageFact`): its type, title, display title and the pointer fields that name a file.
   The facts decide each file's new place (`layout.place`, `layout.allocate`) and build the
   resolver that today's links resolve against.
2. Edits. Each page that Evermatter owns is read again, singly, for its links
   (`links.LinkRewriter`). Pages outside the managed folder are scanned for links into it.
   Pointer fields come from the first pass's facts (`pointers.plan_pointers`).

The disclosure diff (`relayout/disclosure.py`) reads a built `RelayoutPlan`: `moved` maps every
moved file to its new path, `facts` holds the page facts of the first pass, and `registry`
holds the loaded vocabulary.
The apply, verify and revert steps use `moves`, `moved`, `links` and `pointers` as the list of
what to write, and `collection_links` as the list of edits that the owners of the collection
and part pages receive: the plan reads those pages and writes none of them. `retired` lists the
pages that the move removes, which is the nested Notes hub; a `root` vault has no hub, so each link
to it becomes the text it showed. `restored` lists the pages that a revert brings back from the audit.

A file-mode and a store-mode vault with the same pages give the same plan: both modes list
files and parse bytes through `inventory`, and only the source of the bytes differs.
"""

from __future__ import annotations

import hashlib
import posixpath
import time
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

from .. import (
    extraction_parts,
    kbdir,
    layout,
    note_types,
    obsidian_links,
    pointer_write,
    project_keys,
    reserved_paths,
    structured_collections,
    vault,
)
from ..cli_ops import OpError
from ..held_fs import vault_name_key
from ..vault_store import read, sensitivity_lineage
from . import alternatives, collection_move, journal, part_move, repoint, reverse, reverse_links
from .disclosure import Disclosure, read_policy
from .disclosure import build as build_disclosure
from .facts import FrontmatterUnread, PageFact, read_fact
from .inventory import Inventory, open_inventory
from .links import LinkRewriter, LinkScan
from .pointers import PointerEdit, PointerNote, PointerPlan, plan_pointers

#: The owner choices that the primary plan makes, named as the alternatives name them.
CHOICES = {
    "partitions": "flatten",
    "filenames": "title",
    "uniqueness": "vault_wide",
    "outside_content": "unmanaged",
}

#: The diagnostics key that holds what differs between two honest runs: the mode, the store
#: revision and the timings. Two plans of the same vault are equal without it.
READ_KEY = "read"

#: Why a link to a removed page stays a plan failure, which blocks the apply until its owner drops the link.
REMOVED_LINK_UNLINKABLE = (
    "links to a page that the relayout removes, and the plan turns only a link in the body of a page "
    "that Evermatter owns into text; remove this link first"
)
REMOVED_LINK_APPEND_ONLY = (
    "links to a page that the relayout removes, and an append-only page cannot be edited to drop the link"
)


@dataclass(frozen=True, slots=True)
class Move:
    """A file's new path. `renamed` says the file name changes, not only its folder."""

    current_path: str
    new_path: str
    name_class: layout.NameClass
    renamed: bool
    number: int = 1
    truncated: bool = False
    corrections: tuple[str, ...] = ()
    fixed_because: layout.FixedBecause | None = None


@dataclass(frozen=True, slots=True)
class OutsideSummary:
    """A top-level entry outside the managed folder: what it holds and how it links into the managed folder."""

    name: str
    is_directory: bool
    files: int
    markdown_files: int
    links_into_managed: int
    breaking_links: int


@dataclass(frozen=True, slots=True)
class TopLevelCollision:
    """A new top-level name that an existing outside entry already holds, with the files that would sit under it."""

    name: str
    outside_entry: str
    files: int


@dataclass(slots=True)
class RelayoutPlan:
    """Everything a relayout from `current` to `target` would do, and what it cannot do.

    `moved` and `facts` are lookups for later steps and are not part of a report.
    """

    current: layout.Layout
    target: layout.Layout
    obsidian_config: str
    registry_findings: tuple[str, ...]
    leftover_schema_folders: tuple[str, ...]
    moves: tuple[Move, ...]
    moved: Mapping[str, str]
    facts: Mapping[str, PageFact]
    registry: layout.Registry
    unmappable: tuple[layout.Unmappable, ...]
    unregistered_folders: tuple[tuple[str, int], ...]
    #: Generated navigation pages directly in `Notes/` that keep that folder in `root`: a log, or a hub that classes need.
    kept_in_notes: tuple[str, ...]
    #: Pages directly in `Notes/` that move to the vault root, where `root` has no `Notes/` level.
    moved_from_notes: tuple[str, ...]
    links: LinkScan
    pointers: PointerPlan
    outside: tuple[OutsideSummary, ...]
    outside_files: tuple[str, ...]
    outside_facts: Mapping[str, PageFact]
    collisions: tuple[TopLevelCollision, ...]
    alternatives: dict[str, object]
    hidden_entries: tuple[str, ...]
    reverts: str | None = None
    restored_from: Mapping[str, str] = field(default_factory=dict)
    retired: tuple[str, ...] = ()
    restored: tuple[str, ...] = ()
    restored_facts: Mapping[str, PageFact] = field(default_factory=dict)
    collection_links: LinkScan = field(default_factory=LinkScan)
    collection_pointers: tuple[PointerEdit, ...] = ()
    preview_digest: str | None = None
    disclosure: Disclosure | None = None
    diagnostics: dict[str, object] = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        """The plan's figures, each over the files the plan covers."""
        moves = self.moves
        links = self.links.counts
        return {
            "files": len(moves) + len(self.unmappable) + len(self.retired),
            "moved_files": len(moves),
            "retired_files": len(self.retired),
            "restored_files": len(self.restored),
            "markdown_files": sum(1 for path in self.moved if path.lower().endswith(".md")),
            "renamed_files": sum(1 for move in moves if move.renamed),
            "derived_names": sum(
                1 for move in moves if move.name_class is layout.NameClass.DERIVED
            ),
            "fixed_names": sum(1 for move in moves if move.name_class is layout.NameClass.FIXED),
            "suffixed_names": sum(1 for move in moves if move.number > 1),
            "truncated_names": sum(1 for move in moves if move.truncated),
            "corrected_names": sum(1 for move in moves if move.corrections),
            "unmappable_files": len(self.unmappable),
            "pages_kept_in_notes": len(self.kept_in_notes),
            "pages_moved_from_notes_to_the_root": len(self.moved_from_notes),
            "pages_scanned_for_links": links.pages_scanned,
            "links": links.links,
            "links_to_attachments": links.attachment_links,
            "link_edits": links.edits,
            "link_edits_to_attachments": links.attachment_edits,
            "link_edit_pages": links.edit_pages,
            "link_edit_pages_in_append_only_areas": links.append_only_edit_pages,
            "link_edits_in_frontmatter": links.frontmatter_edits,
            "links_with_full_path_text": links.full_path_forms,
            "links_unchanged": links.unchanged,
            "links_to_pages_outside_the_managed_folder": links.to_outside,
            "links_to_unmapped_pages": links.to_unmapped,
            "links_unresolved": links.unresolved,
            "links_ambiguous": links.ambiguous,
            "links_to_folders": links.folder,
            "links_to_retired_pages": links.to_retired_pages,
            "links_in_origin_carriers": links.carrier_links,
            "links_to_retired_collection_paths": links.to_retired_collection_paths
            + self.collection_links.counts.to_retired_collection_paths,
            "pages_in_collection_and_part_pages_scanned": self.collection_links.counts.pages_scanned,
            "link_edits_in_collection_and_part_pages": self.collection_links.counts.edits,
            "pointer_edits": len(self.pointers.edits) + len(self.collection_pointers),
            "pointers_left": len(self.pointers.left),
            "outside_links_into_managed_folder": len(self.links.outside),
            "outside_links_that_break": sum(1 for link in self.links.outside if link.breaks),
            "top_level_collisions": len(self.collisions),
            "hidden_entries_not_planned": len(self.hidden_entries),
        }


def _obsidian_config(vault_root: Path) -> str:
    """Where Obsidian's settings sit: the vault root, the managed folder, both, or nowhere."""
    at_root = (vault_root / ".obsidian").is_dir()
    in_managed = vault.obsidian_uses_kb_root(vault_root)
    if at_root and in_managed:
        return "both"
    if at_root:
        return "vault_root"
    return "managed_root" if in_managed else "absent"


def _resolver_entries(
    facts: Mapping[str, PageFact], outside_facts: Mapping[str, PageFact],
) -> list[tuple[str, str | None]]:
    """The `(path, title)` of every Markdown file that today's resolver sees.

    The resolver sees the files a vault walk reaches, which is a judgment about the path alone.
    """
    return [
        (path, fact.display_title)
        for catalogue in (facts, outside_facts) for path, fact in catalogue.items()
        if read.walk_member(path)
    ]


def _is_hub(placement: layout.Placement) -> bool:
    """Whether the placement is the nested Notes hub, the one generated page that `root` has no place for."""
    below = kbdir.managed_split(placement.current_path, layout=layout.Layout.NESTED)
    return (
        placement.fixed_because is layout.FixedBecause.NAVIGATION
        and below is not None
        and vault_name_key(below) == vault_name_key(note_types.NOTES_HUB_PAGE)
    )


def _restored_conflicts(moved: Mapping[str, str], restored: Sequence[str]) -> list[layout.Unmappable]:
    """Files whose new path is the path of a page that the revert brings back."""
    taken = {vault_name_key(path): path for path in restored}
    return [
        layout.Unmappable(current, "destination_held_by_a_restored_page", (taken[key],))
        for current, new in sorted(moved.items())
        if (key := vault_name_key(new)) in taken
    ]


def _place_all(
    inventory: Inventory, facts: Mapping[str, PageFact], registry: layout.Registry
) -> list[layout.Placement]:
    placements: list[layout.Placement] = []
    files = frozenset(vault_name_key(item.path) for item in inventory.managed)
    for item in inventory.managed:
        fact = facts.get(item.path)
        placement = layout.place(
            item.path,
            type_value=fact.type_value if fact else None,
            title=fact.title if fact else None,
            registry=registry,
            files=files,
        )
        if placement is not None:
            placements.append(placement)
    return placements


def _moves(
    placements: Sequence[layout.Placement],
    allocations: layout.Allocations,
    moved: Mapping[str, str],
) -> tuple[Move, ...]:
    by_current = {placement.current_path: placement for placement in placements}
    allocated = {allocation.current_path: allocation for allocation in allocations.placed}
    moves = []
    for current in sorted(moved):
        placement, allocation = by_current[current], allocated[current]
        new = moved[current]
        moves.append(
            Move(
                current,
                new,
                placement.name_class,
                posixpath.basename(new) != posixpath.basename(current),
                allocation.number,
                allocation.truncated,
                placement.corrections,
                placement.fixed_because,
            )
        )
    return tuple(moves)


def _file_parent_conflicts(moved: Mapping[str, str]) -> list[layout.Unmappable]:
    """Find destinations that would use the same path for a file and a parent folder."""
    sources = {vault_name_key(new): old for old, new in moved.items()}
    conflicts: dict[str, str] = {}
    for key, old in sources.items():
        parent = key.rpartition("/")[0]
        while parent:
            if parent in sources:
                conflicting = sources[parent]
                conflicts.setdefault(conflicting, old)
                conflicts.setdefault(old, conflicting)
            parent = parent.rpartition("/")[0]
    return [layout.Unmappable(path, "file_would_be_parent", (other,)) for path, other in conflicts.items()]


def _outside_summaries(inventory: Inventory, links: LinkScan) -> tuple[OutsideSummary, ...]:
    held: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for link in links.outside:
        counts = held[link.page.split("/", 1)[0]]
        counts[0] += 1
        counts[1] += link.breaks
    return tuple(
        OutsideSummary(
            entry.name,
            entry.is_directory,
            entry.files,
            len(entry.markdown),
            *held[name],
        )
        for name, entry in inventory.outside.items()
    )


def _collisions(
    inventory: Inventory, moved: Mapping[str, str], target: layout.Layout,
) -> tuple[TopLevelCollision, ...]:
    """New top-level names that equal an existing outside entry under the vault's name comparison."""
    outside = {vault_name_key(name): name for name in inventory.outside}
    if target is layout.Layout.NESTED:
        wrapper = outside.get(vault_name_key(kbdir.managed_root_key(layout=target)))
        if wrapper is None:
            return ()
        entry = inventory.outside[wrapper]
        if not entry.is_directory:
            return (TopLevelCollision(wrapper, wrapper, len(moved)),)
        # A file that keeps its place is the page or binary that goes there. `layout.allocate` refuses a second one.
        files = {
            vault_name_key(path): path for path in (*entry.markdown, *entry.attachments)
            if moved.get(path) != path
            and reserved_paths.classify_logical(path).descriptor_id != reserved_paths.REPLICA_DESCRIPTOR_ID
        }
        occupied: Counter[str] = Counter()
        for path in moved.values():
            while path:
                if (found := files.get(vault_name_key(path))) is not None:
                    occupied[found] += 1
                    break
                path = path.rpartition("/")[0]
        return tuple(TopLevelCollision(wrapper, path, count) for path, count in sorted(occupied.items()))
    # The managed folder stays where it is. With its name in use at the new root too, no path says which layout it
    # belongs to, and `layout.at_former_place` could withhold nothing that comes back.
    wrapper = kbdir.managed_root_key(layout=layout.Layout.NESTED)
    outside[vault_name_key(wrapper)] = wrapper
    files: Counter[str] = Counter(new.split("/", 1)[0] for new in moved.values())
    product_names = layout.product_names(inventory.root)
    claimed = {vault_name_key(name) for name in files}
    files.update({name: 0 for key, name in outside.items() if key in product_names and key not in claimed})
    return tuple(
        TopLevelCollision(name, outside[vault_name_key(name)], count)
        for name, count in sorted(files.items())
        if vault_name_key(name) in outside
    )


def plan(vault_root: Path, target: layout.Layout | str = layout.Layout.ROOT) -> RelayoutPlan:
    """Plan the move of the vault at `vault_root` to the `target` layout, writing nothing.

    A move back to `nested` needs the current store's recorded move to `root`.
    """
    started = time.monotonic()
    root = Path(vault_root)
    wanted = layout.Layout(target)
    resolved = layout.inspect(root)
    if resolved.layout is wanted:
        raise layout.LayoutError(
            "RELAYOUT_NOTHING_TO_DO",
            f"The vault already uses layout {wanted.value}.",
            "Nothing to plan.",
        )
    registry = layout.load_registry(root)
    marks: dict[str, float] = {}
    with open_inventory(root) as inventory:
        marks["inventory"] = time.monotonic()
        read_facts = inventory.read_facts()
        facts, outside_facts = read_facts.managed, read_facts.outside
        unreadable, unreadable_outside = read_facts.unreadable, read_facts.unreadable_outside
        entries = _resolver_entries(facts, outside_facts)
        reverts = None
        audit = {}
        recorded = {}
        restorations = {}
        retired: tuple[str, ...] = ()
        restored: tuple[str, ...] = ()
        restored_bytes: dict[str, bytes] = {}
        restored_facts: dict[str, PageFact] = {}
        deleted: list[layout.Unmappable] = []
        policy_read = read_policy(root)
        if wanted is layout.Layout.NESTED:
            reverts, rows, audit = inventory.prior_layout_move()
            recorded = reverse.restored_paths(rows, inventory.managed, facts)
            restorations = reverse_links.recorded_pages(audit, recorded)
            restored = tuple(sorted(audit.get("retired", {})))
            restored_bytes = journal.kept_pages(audit, restored)
            for path, body in restored_bytes.items():
                try:
                    restored_facts[path] = read_fact(path, body)
                except FrontmatterUnread as error:
                    raise OpError("RELAYOUT_AUDIT_INVALID", f"Recover the audited frontmatter for {path}.") from error
            try:
                # Each project's folder comes from this file, so the built-in keys would move its pages elsewhere.
                project_keys.require_readable_registry(root)
            except project_keys.UnreadableProjectKeysError as error:
                raise OpError("RELAYOUT_PROJECT_KEYS_UNREADABLE", str(error)) from error
            projects = project_keys.load_project_registry(root)
            placements = [
                reverse.placement(root, item, facts.get(item.path), recorded.get(item.path), registry, projects)
                for item in inventory.managed
            ]
            deleted = reverse.deleted_pages(root, inventory.managed, rows, facts, registry)
        else:
            placements = _place_all(inventory, facts, registry)
            hubs = tuple(placement.current_path for placement in placements if _is_hub(placement))
            policy = policy_read[1]
            # With class scopes the hub keeps `Notes/index.md`: an absent hub has no live class proof when a revert
            # restores it, and a new name would drop the `index.md` basename by which search, recall and the
            # working set treat a page as navigation. A hub that holds a class stays too: what cites it or is shown
            # in it holds that class through it, and a class scope may come later.
            if not (policy is not None and policy.class_scope_ids) and not any(
                sensitivity_lineage.page_classes(root, hub) for hub in hubs
            ):
                retired = tuple(sorted(hubs))
                placements = [placement for placement in placements if placement.current_path not in retired]
        allocations = layout.allocate(placements)
        moved = layout.final_paths(placements, allocations)
        for item in deleted:
            moved.pop(item.current_path, None)
        path_conflicts = _restored_conflicts(moved, restored)
        for conflict in path_conflicts:
            del moved[conflict.current_path]
        parent_conflicts = _file_parent_conflicts(moved)
        for conflict in parent_conflicts:
            del moved[conflict.current_path]
        path_conflicts += parent_conflicts + deleted
        marks["facts"] = time.monotonic()

        outside_markdown = [path for entry in inventory.outside.values() for path in entry.markdown]
        markdown_moved = {
            current: new for current, new in moved.items() if current.lower().endswith(".md")
        }
        outside_attachments = [
            path for entry in inventory.outside.values() for path in entry.attachments
        ]
        post_index = obsidian_links.build_index([*markdown_moved.values(), *outside_markdown])
        resolver = vault.WikilinkResolver.from_entries(root, entries)
        source = layout.managed_of(root)
        rewriter = LinkRewriter(
            resolver,
            root,
            moved,
            post_index,
            {path.removesuffix(".md"): path for path, _title in entries},
            source=source,
            attachments_today=obsidian_links.build_attachment_index(
                [
                    *(item.path for item in inventory.managed if not item.markdown),
                    *outside_attachments,
                ]
            ),
            attachments_after=obsidian_links.build_attachment_index(
                [
                    *(new for current, new in moved.items() if current not in markdown_moved),
                    *outside_attachments,
                ]
            ),
            removed=frozenset(retired),
        )
        scan = LinkScan()
        foreign = LinkScan()
        pointers = plan_pointers(
            facts.values(), moved, rewriter, source=source.layout, target=wanted,
            recorded={page: repoint.recorded_values(audit, prior) for page, prior in recorded.items()} if audit else {},
        )
        by_page: dict[str, list[PointerEdit]] = defaultdict(list)
        for edit in pointers.edits:
            by_page[edit.page].append(edit)
        identities = Counter(
            fact.exomem_id for pages in (facts, outside_facts) for fact in pages.values() if fact.exomem_id
        )
        approval_rows: list[tuple[str, str, str]] = []
        collection_pointers = []
        collection_failures = []
        unmanaged = tuple(sorted(inventory.outside)) if wanted is layout.Layout.ROOT else ()
        destination = kbdir.Managed(wanted, unmanaged)
        declarations = inventory.collection_declarations
        pages = [item for item in inventory.managed if item.markdown and item.path not in retired]
        histories = collection_move.rendered_histories(root, source, (item.path for item in pages if not item.owned))
        pages = [item for item in pages if item.path not in histories]
        for item, (_, data) in zip(
            pages, inventory.read_all(item.path for item in pages), strict=True
        ):
            # A collection page and a part page have another owner; its links are counted apart.
            into = scan if item.owned else foreign
            data = declarations.get(item.path, data)
            if data is None:
                into.counts.unreadable_pages += 1
                continue
            # Another owner can keep a link that still names the same file after the move.
            first = len(into.edits)
            rewriter.scan_managed(
                into, item.path, data, restorations.get(item.path), preserve_valid=not item.owned, unlinks=item.owned,
            )
            edits = into.edits[first:]
            fields = by_page.get(item.path, ())
            prior = recorded.get(item.path)
            restore = repoint.recorded_scalars(audit, prior) if item.owned else part_move.restored_scalars(audit, prior)
            updated = None
            if fields or any(edit.region == "frontmatter" for edit in edits):
                # The apply writes these bytes; the plan refuses a value that would not read back as planned.
                try:
                    updated, _ = repoint.prepare(item.path, data, links=edits, pointers=fields, restore=restore)
                except OpError as error:
                    pointers.failures.append(PointerNote(item.path, "frontmatter", "", error.message))
                    continue
            if (edits or fields) and item.path in moved and vault.in_append_only_tree(item.path, layout=resolved.layout):
                removing = next((edit for edit in edits if edit.unlinks), None)
                unsupported = removing or next((
                    edit for edit in (*edits, *(field for field in fields if field.target_path is not None))
                    if (target_fact := (facts.get(edit.target_path or "") or outside_facts.get(edit.target_path or ""))) is None
                    or not target_fact.exomem_id or identities[target_fact.exomem_id] != 1
                ), None)
                if unsupported is not None:
                    field = unsupported.field if isinstance(unsupported, PointerEdit) else "wikilink"
                    pointers.failures.append(PointerNote(
                        item.path, field, unsupported.old,
                        REMOVED_LINK_APPEND_ONLY if unsupported is removing else "target needs a unique memory id",
                    ))
                else:
                    if updated is None:
                        updated, _ = repoint.prepare(item.path, data, links=edits, pointers=fields, restore=restore)
                    if updated != data:
                        approval_rows.append((moved[item.path], hashlib.sha256(data).hexdigest(), hashlib.sha256(updated).hexdigest()))
            if not item.owned and item.path in moved:
                try:
                    collection_pointers.extend(collection_move.plan_pointers(
                        root, item.path, data, source, destination, moved, audit, recorded.get(item.path),
                    ))
                except (structured_collections.CollectionError, OpError, vault.FrontmatterError) as error:
                    collection_failures.append(PointerNote(item.path, "collection declaration", "", str(error)))
        for path, data in inventory.read_all(outside_markdown):
            if data is not None:
                rewriter.scan_outside(scan, path, data)
        pointers.failures.extend(collection_failures)
        pointers.failures.extend(
            PointerNote(note.page, "wikilink", note.text, REMOVED_LINK_UNLINKABLE)
            for note in (*scan.retired_unlinkable, *foreign.retired_unlinkable)
        )
        marks["links"] = time.monotonic()

        alternative_counts = alternatives.build(
            placements=placements,
            primary=allocations,
            facts=facts,
        )
        marks["alternatives"] = time.monotonic()
        part_folders = {
            posixpath.dirname(path)
            for path in moved
            if extraction_parts.source_page_for(PurePosixPath(path)) is not None
        }
        unregistered = Counter(
            placement.unregistered_folder
            for placement in placements
            if placement.unregistered_folder is not None
        )
        result = RelayoutPlan(
            current=resolved.layout,
            target=wanted,
            obsidian_config=_obsidian_config(root),
            registry_findings=registry.findings,
            leftover_schema_folders=resolved.leftover_schema_folders,
            moves=_moves(placements, allocations, moved),
            moved=moved,
            facts=facts,
            registry=registry,
            unmappable=tuple(sorted((*allocations.unmappable, *path_conflicts), key=lambda item: item.current_path)),
            unregistered_folders=tuple(sorted(unregistered.items())),
            kept_in_notes=tuple(sorted(
                placement.current_path
                for placement in placements
                if wanted is layout.Layout.ROOT
                and placement.fixed_because is layout.FixedBecause.NAVIGATION
                and placement.new_dir.casefold() == note_types.NOTES_FOLDER.casefold()
            )),
            moved_from_notes=tuple(sorted(
                placement.current_path
                for placement in placements
                if wanted is layout.Layout.ROOT and not placement.new_dir
                and posixpath.dirname(kbdir.managed_split(placement.current_path, layout=layout.Layout.NESTED) or "").casefold()
                == note_types.NOTES_FOLDER.casefold()
            )),
            links=scan,
            pointers=pointers,
            outside=_outside_summaries(inventory, scan),
            outside_files=inventory.outside_files(),
            outside_facts=outside_facts,
            collisions=_collisions(inventory, moved, wanted),
            alternatives=alternative_counts,
            collection_links=foreign,
            collection_pointers=tuple(collection_pointers),
            preview_digest=pointer_write.preview_digest_from_hashes(moved, approval_rows) if approval_rows else None,
            hidden_entries=tuple(inventory.hidden),
            reverts=reverts,
            restored_from=recorded,
            retired=retired,
            restored=restored,
            restored_facts=restored_facts,
        )
        result.disclosure = build_disclosure(result, root, policy_read=policy_read, restored_bytes=restored_bytes)
        marks["disclosure"] = time.monotonic()
        stages = list(marks.items())
        timings = {
            name: round(finished - (stages[index - 1][1] if index else started), 3)
            for index, (name, finished) in enumerate(stages)
        }
        timings["total"] = round(time.monotonic() - started, 3)
        result.diagnostics = {
            "link_self_check_failures": [asdict(miss) for miss in (*scan.failures, *foreign.failures)],
            "unrestored_link_offsets": scan.unrestored | foreign.unrestored,
            "pointer_failures": [
                {"page": note.page, "field": note.field, "value": note.value, "reason": note.reason}
                for note in pointers.failures
            ],
            "files_listed": len(inventory.managed),
            "files_skipped": dict(sorted(inventory.skipped.items())),
            "unreadable_files": sorted([*unreadable, *unreadable_outside]),
            "part_folders": len(part_folders),
            "registry_findings": list(registry.findings),
            "limits": [
                "A link that resolves to no page and names a collection path counts as retired. This count can include paths that never existed.",
            ],
            READ_KEY: {
                "mode": "store" if inventory.revision is not None else "file",
                "store_revision": inventory.revision,
                "timings_seconds": timings,
            },
        }
    return result
