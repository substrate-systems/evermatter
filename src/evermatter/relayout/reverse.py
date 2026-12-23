"""Recover original file coordinates and place later files under the nested layout."""

from __future__ import annotations

import posixpath
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

from .. import extraction_parts, kbdir, layout, note, note_types, project_keys
from ..cli_ops import OpError
from ..held_fs import vault_name_key
from ..relayout_record import OperationRow
from .facts import PageFact
from .inventory import ManagedFile


def restored_paths(
    rows: Sequence[OperationRow], files: Sequence[ManagedFile], facts: Mapping[str, PageFact],
) -> dict[str, str]:
    """Match prior paths by identity, or by the recorded destination for a legacy file."""
    present = {item.path for item in files}
    by_id = defaultdict(list)
    for path, fact in facts.items():
        if fact.exomem_id is not None:
            by_id[fact.exomem_id].append(path)
    restored = {}
    remaining = defaultdict(list)
    for row in rows:
        if row.exomem_id is None:
            if row.new_path in present:
                restored[row.new_path] = row.old_path
        elif row.new_path in by_id.get(row.exomem_id, ()):
            restored[row.new_path] = row.old_path
        else:
            remaining[row.exomem_id].append(row)
    for identity, prior in remaining.items():
        current = [path for path in by_id.get(identity, ()) if path not in restored]
        if not current:
            continue
        if len(current) != 1 or len(prior) != 1:
            raise OpError("RELAYOUT_ID_AMBIGUOUS", f"Resolve the shared Evermatter identity at {current[0]} before reverting.")
        restored[current[0]] = prior[0].old_path
    return restored


def placement(
    root: Path, item: ManagedFile, fact: PageFact | None, recorded: str | None,
    registry: layout.Registry, projects: project_keys.ProjectRegistry,
) -> layout.Placement:
    """Keep a recorded path exact; for a later file use the nested area and partition."""
    current = item.path
    if recorded is None:
        folder, _, filename = current.rpartition("/")
        destination = f"{_nested_folder(root, folder, fact, registry, projects)}/{filename}"
    else:
        destination = recorded
    path = PurePosixPath(destination)
    if (path.as_posix() != destination or ".." in path.parts or any(char in destination for char in "\\:\x00")
            or kbdir.managed_split(destination, layout=kbdir.Layout.NESTED) in (None, "")):
        raise OpError("RELAYOUT_PATH_INVALID", f"{current} has no valid nested placement. Check its recorded path or partition.")
    stem, suffix = (path.name[:-3], path.name[-3:]) if item.markdown and path.name.lower().endswith(".md") else (path.name, "")
    part = recorded is None and extraction_parts.source_page_for(PurePosixPath(current)) is not None
    return layout.Placement(
        current, path.parent.as_posix(), layout.NameClass.FIXED, stem, suffix,
        fixed_because=layout.FixedBecause.EXTRACTION_PART if part else None,
    )


def _nested_folder(
    root: Path, folder: str, fact: PageFact | None, registry: layout.Registry, projects: project_keys.ProjectRegistry,
) -> str:
    if layout.at_former_place(folder):
        # A device brought this page back at its place in `nested`. It keeps that place, and the plan refuses it when
        # another page goes there.
        return kbdir.managed_join(folder.partition("/")[2], layout=kbdir.Layout.NESTED).rstrip("/")
    definition = registry.note_type(fact.type_value) if fact is not None else None
    area = layout.area_folder(definition, kbdir.Layout.ROOT) if definition is not None else None
    if area is not None and vault_name_key(area) == vault_name_key(folder) and definition.partition != "none":
        part = getattr(fact, definition.partition)
        if not part or part in {".", ".."} or any(mark in part for mark in "/\\:\x00"):
            raise OpError("RELAYOUT_PARTITION_INVALID", f"Give {fact.path} a valid {definition.partition} before reverting.")
        return note.typed_folder(
            root, definition, kbdir.Layout.NESTED, project=fact.project, domain=fact.domain, medium=fact.medium,
            project_registry=projects,
        ).relative_to(root).as_posix()
    if registry.has_area(folder.partition("/")[0]):
        folder = posixpath.join(note_types.NOTES_FOLDER, folder)
    return kbdir.managed_join(folder, layout=kbdir.Layout.NESTED).rstrip("/")
