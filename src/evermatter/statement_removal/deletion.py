"""Delete whole files of the memory wherever it keeps them, a page through the bin, and name the copies elsewhere."""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from .. import (
    delete_file,
    extraction_parts,
    held_fs,
    media_bindings,
    media_jobs,
    media_store,
    original_pool,
    originals,
    reserved_paths,
    vault,
)
from ..cli_ops import OpError
from ..governance import lifecycle
from ..kbdir import managed_join
from ..trash_metadata import METADATA_SUFFIX, TRASH_SUBPATH
from ..vault_store import availability, batch, mode, ownership, targets, write
from ..vault_store import read as store_read
from . import memory
from .progress import Progress
from .report import Outcome


def to_bin(root: Path, rel: str, content_hash: str) -> None:
    """The ordinary deletion, with its proof. The person who marked the page has answered its questions."""
    delete_file.delete_file(
        root, path=rel, confirm=True, force_orphan=True, force_superseded=True, allow_curated=True,
        expected_hash=content_hash, _removal=True,
    )


def recorded(root: Path, paths: Collection[str]) -> bool:
    """Whether each deletion that took one of ``paths``, or put it into the bin, is finished.

    An interrupted one is finished here first.
    """
    if _pending(root, frozenset(paths)):
        lifecycle.reconcile(root)
    return not _pending(root, frozenset(paths))


def _pending(root: Path, paths: frozenset[str]) -> bool:
    return any(
        marker.get("state") == "pending" and not paths.isdisjoint((
            marker.get("source_root"),
            *(item.get("trash_path") for item in marker.get("manifest", ()) if isinstance(item, dict)),
        ))
        for _path, marker in lifecycle._iter_tombstones(root)  # noqa: SLF001 - the markers have one reader
    )


def bin_entry(root: Path, rel: str, content_hash: str, *, begun: bool = False) -> str | None:
    """The bin path of the page that was deleted at ``rel`` with exactly these bytes.

    ``begun`` also finds an entry whose page an earlier run removed already, but not its side file.
    """
    for side in sorted((root / managed_join(TRASH_SUBPATH)).rglob(f"*{METADATA_SUFFIX}")):
        placed = side.relative_to(root).as_posix().removesuffix(METADATA_SUFFIX)
        try:
            fields = json.loads(side.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(fields, dict) or fields.get("original_path") != rel:
            continue
        found = memory.read(root, placed)
        if begun and found is None or found is not None and vault.content_hash(found[0]) == content_hash:
            return placed
    return None


def empty_bin_entry(root: Path, placed: str) -> list[str]:
    """Delete one page's bin entry, its side file last, so that a second run still finds it; what is still there.

    A store's own pass removes the files of what its commit deleted, so those are not named.
    """
    parts = extraction_parts.folder_for(Path(placed)).as_posix()
    left = delete(root, (*tree(root, parts), placed, f"{placed}{METADATA_SUFFIX}"))
    remove_empty_folders(root, (parts,))
    return [rel for rel in left if targets.stored(root, rel)] if mode.store_mode_for_reads(root) else left


def read(root: Path, rel: str) -> bytes | None:
    """The bytes of one file as the memory serves it, or None when there is none that can be read."""
    stored = store_read.owned_bytes(root, rel)
    if stored is not None:
        return stored
    try:
        return reserved_paths.read_generic_bytes(root, rel).data
    except (OSError, reserved_paths.ReservedPathLeafError):
        return None


def fields_of(data: bytes | None) -> dict[str, Any]:
    try:
        return {} if data is None else dict(vault.parse_frontmatter(data.decode("utf-8"), custody=True)[0])
    except ValueError:
        return {}


def tree(root: Path, rel: str) -> list[str]:
    """Every file at or below a path, the pages of a store included; nothing for a path that does not exist."""
    try:
        entries = reserved_paths.list_generic_tree(root, rel)
    except (OSError, reserved_paths.ReservedPathLeafError):
        return [rel] if exists(root, rel) else []
    return sorted(f"{rel}/{entry.relative_path}" for entry in entries if entry.kind == "file")


def exists(root: Path, rel: str) -> bool:
    return (mode.store_mode_for_reads(root) and targets.stored(root, rel)) or (root / rel).is_file()


def delete(root: Path, rels: Iterable[str]) -> list[str]:
    """Delete files without a bin entry; the paths of those that are still there.

    A memory kept in one store deletes its pages by one commit, and its files on disk follow that commit. Until they
    have, they are named here, and the next call finds them gone.
    """
    wanted = list(dict.fromkeys(rels))
    with media_bindings.operation(root, wanted):
        try:
            writer = availability.page_writer(root)
        except OpError:
            return wanted  # The store is not served here now, so its pages stay and the place stays open.
        owned = [] if writer is None else [
            rel for rel in wanted
            if ownership.classify(rel) is ownership.Ownership.PAGE or targets.stored(root, rel)]
        if owned:
            pages = [rel for rel in owned if ownership.classify(rel) is ownership.Ownership.PAGE]
            try:
                batch.commit_batch(writer, [], vault_root=root, lifecycle=batch.Lifecycle(
                    deletes=tuple(write.PageDelete(rel, absent_ok=True) for rel in pages),
                    binary_deletes=tuple(write.BinaryDelete(rel) for rel in owned if rel not in pages)))
            except OpError:
                return wanted
        for rel in wanted:
            if rel not in owned:
                _unlink(root, rel)
    return [rel for rel in wanted if exists(root, rel)]


def _unlink(root: Path, rel: str) -> None:
    try:
        reserved_paths.unlink_generic_file(root, rel)
    except (OSError, held_fs.HeldFsError, reserved_paths.ReservedPathLeafError):
        pass  # The caller looks whether the file is still there.


def remove_empty_folders(root: Path, folders: Iterable[str]) -> None:
    for folder in sorted(set(folders), key=len, reverse=True):
        try:
            (root / folder).rmdir()
        except OSError:
            continue  # It holds something else, or the store's own pass removes it.


_COPIES, _SHARED = "separate_copies", "shared_bytes"


def record_copies(root: Path, documents: Iterable[Mapping[str, Any]], what: str, progress: Progress) -> None:
    """Note which separate stores hold an encrypted copy of these originals, before the page that says so goes.

    No store can delete for this program: the storage contract of replicas gives the disk and network-drive store no
    deletion, an object store refuses a key that may delete versions, and the service's own store has no such call.
    """
    kinds = _store_kinds(root)
    copies = [dict(entry) for entry in progress.get(_COPIES, ())]
    for fields in documents:
        references = (originals.stored_reference(fields.get("stored_object")),
                      *originals.replica_references(fields.get("replicas")))
        for reference in references:
            if reference is None:
                continue
            entry = {"store": reference.store, "object": f"{reference.object}/{reference.version}",
                     "what": what, "who": _who(kinds.get(reference.store))}
            if entry not in copies:
                copies.append(entry)
    if copies:
        progress.put(_COPIES, copies)


def recorded_copies(progress: Progress) -> list[Outcome]:
    """One outcome for each copy that only somebody else can delete."""
    return [
        Outcome(f"store {entry['store']}", "stays",
                f"it still holds {entry['what']} as {entry['object']}; {entry['who']} can delete that there")
        for entry in progress.get(_COPIES, ())
    ]


def _store_kinds(root: Path) -> dict[str, object]:
    config = originals.configuration(root)
    if config is None:
        return {}
    return {name: entry.connection.get("adapter") for name, entry in originals.store_entries(config).items()}


def _who(adapter: object) -> str:
    if adapter == media_store.B2_REPLICA_ADAPTER:
        return "the owner of the bucket, with the console or a key that may delete versions,"
    if adapter == "media-edge":
        return "the operator of the service"
    return "whoever manages that disk, by deleting that file,"


def record_shared_bytes(root: Path, documents: Iterable[Mapping[str, Any]], progress: Progress) -> None:
    """Note the check numbers of bytes that an archive keeps once for all their documents, before the pages go."""
    if not original_pool.enabled(root):
        return
    digests = {binding.sha256 for fields in documents if (binding := originals.binary_binding(dict(fields)))}
    if digests:
        progress.put(_SHARED, sorted({*progress.get(_SHARED, ()), *digests}))


def shared_bytes(root: Path, progress: Progress) -> list[Outcome]:
    """Delete each noted shared copy that no document uses any more; one outcome for each that must stay for now."""
    return [outcome for digest in progress.get(_SHARED, ()) if (outcome := _shared(root, digest)) is not None]


def _shared(root: Path, digest: str) -> Outcome | None:
    place = f"shared bytes sha256:{digest[:16]}"
    if not original_pool.object_path(root, digest).exists():
        return None
    with closing(media_jobs.MediaJobStore(root)._connect(readonly=True)) as conn:  # noqa: SLF001
        if not media_bindings.current(root, conn):
            return Outcome(place, "open", "the list of stored originals must catch up; call again")
        others = conn.execute("SELECT count(*) FROM media_bindings WHERE sha256 = ?", (digest,)).fetchone()[0]
    if others:
        return Outcome(place, "stays", f"{others} other saved documents hold the same bytes and stay")
    try:
        with original_pool.open_object(root, digest, None) as source:
            version = source.version
        original_pool.evict_object(root, digest, expected_version=version)
    except (OSError, ValueError, held_fs.HeldFsError):
        return Outcome(place, "open", "its bytes are in use; call again")
    return None
