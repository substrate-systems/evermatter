"""Give a page another path without writing its old one anywhere."""

from __future__ import annotations

from pathlib import Path

from .. import extraction_parts, graph_sync, index_sync, media_bindings, move_file, vault
from ..vault_store import availability, ownership
from ..vault_store import read as store_read


def move(root: Path, old: str, new: str, text: str) -> None:
    """Move the page and its part pages. Its bytes stay, so nothing in it says where it was."""
    writer = availability.page_writer(root)
    if writer is not None:
        _move_in_store(root, writer, old, new, vault.content_hash(text))
        return
    if (root / old).is_file():
        epoch = graph_sync.prepare_rename_epoch(root, [(old, new)])
        with media_bindings.operation(root, (old, new)):
            try:
                move_file._held_rename(root, old, new)  # noqa: SLF001 - the one guarded rename of a page
            except BaseException:
                if epoch is not None:
                    graph_sync.provision_rename_recovery(epoch)
                raise
        if epoch is not None:
            graph_sync.publish_rename_epoch(epoch)
    finish(root, old, new)


def finish(root: Path, old: str, new: str) -> None:
    """What follows the rename of a page's file; a second call changes nothing."""
    parts = extraction_parts.carry(root, old, new)
    # The old path leaves the indexes first: a reader that still finds it there would log its name.
    index_sync.delete_after_remove(root, [old, *(before for before, _after in parts)])
    index_sync.upsert_after_write(root, [root / new, *(root / after for _before, after in parts)])


def _move_in_store(root: Path, writer, old: str, new: str, content_hash: str) -> None:
    from ..vault_store import batch, binaries, write

    old_parts, new_parts = (extraction_parts.folder_for(Path(rel)).as_posix() for rel in (old, new))
    with store_read.snapshot(root) as view:
        if view.page_meta(old) is None and view.page_meta(new) is not None:
            return
        moves = [write.PageMove(old, new)]
        expect = {old: write.Expect(sha256=content_hash), new: write.Expect(absent=True)}
        entries = []
        if ownership.owns_folder(old_parts):
            for part in view.pages(f"{old_parts}/"):
                moves.append(write.PageMove(part.path, f"{new_parts}{part.path[len(old_parts):]}"))
                expect[part.path] = write.Expect(sha256=part.sha256)
        elif (root / old_parts).is_dir():
            entries.append(binaries.Entry(old_parts, new_parts, folder=True))
        relocation = binaries.plan(view, entries)
    with binaries.relocated(root, relocation, writer) as moved:
        batch.commit_batch(writer, [], vault_root=root, lifecycle=batch.Lifecycle(
            moves=tuple(moves), binary_moves=moved.binary_moves, expect=expect,
        ))
