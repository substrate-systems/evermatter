"""Move disk-owned extraction parts with their source pages."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Collection
from contextlib import closing
from dataclasses import asdict
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from .. import extraction_parts, held_fs, kbdir
from ..cli_ops import OpError
from ..vault_store import ownership, projector
from . import disk_entries, repoint, reverse_links
from .links import LinkEdit
from .pointers import PointerEdit

if TYPE_CHECKING:
    from .plan import RelayoutPlan


def restored_scalars(history: dict, recorded: str | None) -> dict[repoint.Locator, repoint.TextEdit]:
    if recorded is None:
        return {}
    previous_page = PurePosixPath(recorded)
    prior = history.get("part_moves", {}).get(previous_page.parent.as_posix(), {}).get("pages", {}).get(previous_page.name, {})
    return repoint.scalar_edits(prior.get("scalar_positions", ()), prior.get("inverse", ()))


def prepare(
    root: Path, draft: RelayoutPlan, source: kbdir.Managed,
    prove: Callable[[str, bytes, bytes, list[LinkEdit], list[PointerEdit]], None],
    history: dict,
) -> dict:
    """Record each part directory's identity and the exact bytes expected after its move."""
    links: dict[str, list[LinkEdit]] = defaultdict(list)
    pointers: dict[str, list[PointerEdit]] = defaultdict(list)
    for link in draft.collection_links.edits:
        links[link.page].append(link)
    for pointer in draft.pointers.edits:
        pointers[pointer.page].append(pointer)
    parts = {}
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        for old, new in draft.moved.items():
            previous = PurePosixPath(old)
            before_source = extraction_parts.source_page_for(previous)
            if before_source is None or ownership.classify(old, source) is not ownership.Ownership.NONE:
                continue
            after_source = draft.moved.get(before_source.as_posix())
            if after_source is None or PurePosixPath(new) != extraction_parts.folder_for(PurePosixPath(after_source)) / previous.name:
                raise OpError("RELAYOUT_PART_PATH", f"Restore the source page of {old} before relayout.")
            old_folder, new_folder = previous.parent.as_posix(), PurePosixPath(new).parent.as_posix()
            if old_folder not in parts:
                witness = disk_entries.capture_path(fs, old_folder, new_folder, directory=True)
                if witness is None:
                    raise OpError("RELAYOUT_PART_PATH", f"Restore the extraction folder at {old_folder} before relayout.")
                parts[old_folder] = {"target": new_folder, "witness": witness, "pages": {}}
            found = disk_entries.observe_page(fs, old)
            assert found.body is not None
            restore = restored_scalars(history, draft.restored_from.get(old))
            body, inverse = repoint.prepare(old, found.body, links=links[old], pointers=pointers[old], restore=restore)
            if inverse:
                prove(old, found.body, body, links[old], pointers[old])
            parts[old_folder]["pages"][previous.name] = {
                "previous_sha256": found.sha256, "target_sha256": hashlib.sha256(body).hexdigest(),
                "inverse": [asdict(edit) for edit in inverse],
            }
            if links[old]:
                parts[old_folder]["pages"][previous.name]["link_image"] = reverse_links.capture(
                    body, [edit.start for edit in links[old]], inverse,
                )
            if pointers[old]:
                parts[old_folder]["pages"][previous.name]["scalar_positions"] = repoint.scalar_positions(body, inverse)
        for folder, move in parts.items():
            _require_entries(fs, folder, move["pages"].keys())
    return parts


def _require_entries(fs: held_fs.HeldFilesystem, folder: str, pages: Collection[str]) -> None:
    with fs.parent(folder).require() as held, closing(fs.iter_names(held)) as names:
        found = set(names)
    expected = set(pages)
    if unplanned := found - expected:
        raise OpError("RELAYOUT_PART_PATH", f"Move the unplanned extraction entry {folder}/{min(unplanned)}.")
    if missing := expected - found:
        raise OpError("RELAYOUT_PART_PATH", f"Restore the extraction page {folder}/{min(missing)}.")


def finish(root: Path, parts: dict, check: Callable[[], None]) -> None:
    """Move each part folder once, then publish its planned page edits."""
    disk_entries.move_paths(root, (
        (old, move["target"], True, tuple(move["witness"])) for old, move in parts.items()
    ), check)
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        for move in parts.values():
            _require_entries(fs, move["target"], move["pages"].keys())
            for leaf, change in move["pages"].items():
                disk_entries.install_page(fs, root, f'{move["target"]}/{leaf}', change, check)


def verify(root: Path, parts: dict) -> int:
    """Verify that all relocated extraction pages still have the planned bytes."""
    checked = 0
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        for old, move in parts.items():
            installed = disk_entries.capture_path(fs, move["target"], old, directory=True)
            if installed != tuple(move["witness"]):
                raise OpError("RELAYOUT_PART_PATH", f"Restore the extraction folder at {move['target']}.")
            _require_entries(fs, move["target"], move["pages"].keys())
            for leaf, change in move["pages"].items():
                path = f'{move["target"]}/{leaf}'
                if disk_entries.observe_page(fs, path).sha256 != change["target_sha256"]:
                    raise OpError("RELAYOUT_BYTES_CHANGED", f"{path} differs from the planned extraction page.")
                checked += 1
    return checked
