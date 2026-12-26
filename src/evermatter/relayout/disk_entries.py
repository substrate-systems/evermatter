"""Move the disk-canonical directories and policy files of an offline relayout."""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import ExitStack, closing
from pathlib import Path

from .. import access, held_fs, kbdir, layout, reserved_paths
from ..cli_ops import OpError
from ..collection_store import authority, replica
from ..governance import policy
from ..vault_store import projector
from . import repoint

#: The way back when neither command leads on: a store, a marker or an item that no longer proves what the move did.
RESTORE_IT = "Keep the service stopped and restore the vault tree and the store from before this move together."
#: The tree copy lacks the recorded bytes when somebody changed the file between that copy and the command.
OLDER_COPY = f"If the copy holds other bytes than this run recorded: {RESTORE_IT}"

#: The way on from a file that only the disk holds, when it is not as the relayout read it.
PUT_IT_BACK = (
    "Put it back from the copy of the vault tree from before the relayout, then run the same command again. "
    f"{OLDER_COPY}"
)

POLICY_NAMES = frozenset((policy.GOVERNANCE_DIRNAME, access.ACCESS_FILENAME))
#: What the marker records of an entry: None when there is none, `()` for a folder, the size and the digest for a file.
#: A program that saves by rename gives the entry another inode, so no inode is recorded. The move itself changes files
#: in some of the folders, so each folder's own check proves its content: the disclosure basis, the planned digests of
#: the collection files and of the part pages. An earlier release recorded a device and an inode, which no longer say
#: more than that the entry was there.
Witness = tuple[()] | tuple[int, str] | tuple[int, int] | None


def _hold(fs: held_fs.HeldFilesystem, path: str, *, directory: bool, mutate: bool, stack: ExitStack):
    access_mode = "mutate" if mutate else "read"
    if directory:
        opened = fs.parent(path, access=access_mode)
    else:
        folder, _, leaf = path.rpartition("/")
        parent = fs.parent(folder or ".")
        if projector._missing(parent):
            return None
        opened = fs.file(stack.enter_context(parent.require()), leaf, access=access_mode)
    if projector._missing(opened):
        return None
    return stack.enter_context(opened.require())


def _witness(held: held_fs.HeldFile | held_fs.HeldDirectory | None) -> Witness:
    if held is None:
        return None
    if isinstance(held, held_fs.HeldDirectory):
        return ()
    return held.version().size, projector._stream_sha256(held)


def _matches(found: Witness, witness: Witness) -> bool:
    if found is None or witness is None:
        return found is witness
    return found == witness or (len(witness) == 2 and isinstance(witness[1], int))


def _paths(name: str, source: kbdir.Layout, target: kbdir.Layout) -> tuple[str, str]:
    return kbdir.managed_join(name, layout=source), kbdir.managed_join(name, layout=target)


def _flush(root: Path, old: str, new: str) -> None:
    """Flush the folders that a move changed. An earlier run may have removed the emptied old folder: then the nearest
    folder that stays holds that removal."""
    left = (root / old).parent
    while left != root and not os.path.lexists(left):
        left = left.parent
    for changed in {left, (root / new).parent, root}:
        held_fs.flush_directory_path(changed).require()


def _collection_layer(name: str) -> bool:
    return "/" not in name and layout.in_collection_layer(name, folder=True)


def _families() -> dict[str, bool]:
    """The registry's disk-owned canonical coordinates, with their expected entry kinds."""
    known = {name: name != access.ACCESS_FILENAME for name in POLICY_NAMES}
    for descriptor in reserved_paths.internal_state_registry():
        if (descriptor.placement is not reserved_paths.StatePlacement.VAULT_CANONICAL
                or descriptor.vault_store or descriptor.id == reserved_paths.REPLICA_DESCRIPTOR_ID):
            continue
        known.update((name, True) for name in descriptor.trees)
        known.update((name, False) for name in descriptor.exact)
    return {held_fs.vault_name_key(name): directory for name, directory in known.items()}


def valid_names(names: Collection[str]) -> bool:
    known = _families()
    keys = set(map(held_fs.vault_name_key, names))
    return (len(keys) == len(names) and set(map(held_fs.vault_name_key, POLICY_NAMES)) <= keys
            and all(name in known or _collection_layer(name) for name in keys))


def _seen_names(
    fs: held_fs.HeldFilesystem, vault_layout: kbdir.Layout, families: Mapping[str, bool],
    *, layers: Collection[str] | None = None,
) -> dict[str, str]:
    root = kbdir.managed_root_key(layout=vault_layout)
    directories: dict[str, dict[str, str]] = {}
    parents: dict[str, set[str]] = {}
    for path in families:
        while path:
            parent, _, name = path.rpartition("/")
            parents.setdefault(parent, set()).add(name)
            path = parent

    def children(relative: str) -> dict[str, str]:
        if relative not in directories:
            opened = fs.parent(relative or ".")
            names = {}
            parent = "" if relative == root else held_fs.vault_name_key(kbdir.managed_relative(relative, layout=vault_layout))
            expected = parents.get(parent, ())
            if not projector._missing(opened):
                with opened.require() as directory, closing(fs.iter_names(directory)) as entries:
                    for entry in entries:
                        key = held_fs.vault_name_key(entry)
                        layer = not parent and (layers is None or key in layers) and _collection_layer(key)
                        if key not in expected and not layer:
                            continue
                        if key in names:
                            raise OpError("RELAYOUT_DISK_COLLISION", f"Resolve the two spellings of {relative}/{entry}.")
                        names[key] = entry
            directories[relative] = names
        return directories[relative]

    seen = {key: name for key, name in children(root).items() if _collection_layer(key)}
    for key in families:
        parts = []
        components = key.split("/")
        for component in components:
            directory = "/".join(part for part in (root, *parts) if part)
            entry = children(directory).get(component)
            if entry is None:
                break
            parts.append(entry)
        if len(parts) == len(components):
            seen[key] = "/".join(parts)
    return seen


def capture(
    root: Path, source: kbdir.Layout, target: kbdir.Layout, *, names: Collection[str] | None = None,
) -> dict[str, Witness]:
    """Record the exact old entries and check that their destinations are free."""
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        families = _families()
        if names is None:
            here = _seen_names(fs, source, families)
            there = _seen_names(fs, target, families, layers=here.keys())
            if there:
                first = min(there.values())
                raise OpError("RELAYOUT_DISK_COLLISION", f"Move the existing {kbdir.managed_join(first, layout=target)} before relayout.")
            witnessed = {held_fs.vault_name_key(name): name for name in POLICY_NAMES}
            witnessed.update(here)
            names = witnessed.values()
        return {
            name: capture_path(fs, *_paths(name, source, target), directory=families.get(held_fs.vault_name_key(name), True))
            for name in sorted(names)
        }


def capture_path(fs: held_fs.HeldFilesystem, old: str, new: str, *, directory: bool) -> Witness:
    with ExitStack() as stack:
        original = _hold(fs, old, directory=directory, mutate=False, stack=stack)
        occupied = _hold(fs, new, directory=directory, mutate=False, stack=stack)
        if occupied is not None:
            raise OpError("RELAYOUT_DISK_COLLISION", f"Move the existing {new} before relayout.")
        return _witness(original)


def move(
    root: Path, source: kbdir.Layout, target: kbdir.Layout, expected: Mapping[str, Witness],
    check_authority: Callable[[], None],
) -> None:
    """Rename the entries or recognise the same entries after a restart."""
    families = _families()
    move_paths(root, (
        (*_paths(name, source, target), families.get(held_fs.vault_name_key(name), True), witness)
        for name, witness in sorted(expected.items())
    ), check_authority)


def _changed(old: str, new: str, original: Witness, installed: Witness, witness: Witness) -> OpError:
    """What the owner does about an entry that is not as the marker recorded it. Every answer lets the run go on."""
    again = "then run the same command again."
    if original is not None and installed is not None:
        problem = f"{old} and {new} both exist. Move the one that another program made out of the vault, {again}"
    elif witness is None:
        problem = f"{new if original is None else old} appeared during the relayout. Move it out of the vault, {again}"
    else:
        place, state = (old, "is gone") if original is None and installed is None else (new if original is None else old, "changed")
        problem = f"{place} {state} during the relayout. {PUT_IT_BACK}"
    return OpError("RELAYOUT_DISK_CHANGED", problem)


def require_moved(root: Path, source: kbdir.Layout, target: kbdir.Layout, expected: Mapping[str, Witness]) -> None:
    """Require each recorded entry at its new place only."""
    families = _families()
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        for name, witness in sorted(expected.items()):
            old, new = _paths(name, source, target)
            require_installed(fs, old, new, families.get(held_fs.vault_name_key(name), True), witness)


def require_installed(fs: held_fs.HeldFilesystem, old: str, new: str, directory: bool, witness: Witness) -> None:
    with ExitStack() as stack:
        original = _witness(_hold(fs, old, directory=directory, mutate=False, stack=stack))
        installed = _witness(_hold(fs, new, directory=directory, mutate=False, stack=stack))
    if original is not None or not _matches(installed, witness):
        raise _changed(old, new, original, installed, witness)


def move_paths(
    root: Path, paths: Iterable[tuple[str, str, bool, Witness]], check_authority: Callable[[], None],
) -> None:
    """Move a witnessed entry, or recognize that the same entry reached its destination."""
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        for old, new, directory, witness in paths:
            with ExitStack() as stack:
                original = _hold(fs, old, directory=directory, mutate=True, stack=stack)
                installed = _hold(fs, new, directory=directory, mutate=False, stack=stack)
                here, there = _witness(original), _witness(installed)
                if original is None and _matches(there, witness):
                    if installed is not None:
                        _flush(root, old, new)
                    continue
                if original is None or installed is not None or not _matches(here, witness):
                    raise _changed(old, new, here, there, witness)
                folder, _, leaf = new.rpartition("/")
                check_authority()
                parent = stack.enter_context(fs.parent(folder or ".", create=True, access="flush").require())
                check_authority()
                if isinstance(original, held_fs.HeldDirectory):
                    fs.rename_directory(original, parent, leaf).require()
                else:
                    fs.rename(original, parent, leaf).require()
                _flush(root, old, new)


def holds(root: Path, path: str, digest: str) -> bool:
    """Whether a file at `path` holds the bytes that `digest` names."""
    try:
        with held_fs.acquire(projector.anchor(root)).require() as fs:
            found = projector.observe(fs, path)
    except held_fs.HeldFsError:
        return False  # a folder or a link stands there
    return found is not None and found.sha256 == digest


def observe_page(fs: held_fs.HeldFilesystem, path: str) -> projector.OnDisk:
    found = projector.observe(fs, path, keep_body=True)
    if found is None or found.body is None or found.identity.link_count != 1:
        raise OpError("RELAYOUT_DISK_PAGE_CHANGED", f"Restore the regular page at {path} before relayout.")
    if projector.witness(fs, path) != found.version:
        raise OpError("RELAYOUT_DISK_PAGE_CHANGED", f"Stop writing to {path} during relayout.")
    return found


def install_page(fs: held_fs.HeldFilesystem, root: Path, path: str, change: dict, check: Callable[[], None]) -> None:
    """Apply a journaled edit to its exact preimage, or recognize the finished bytes."""
    current = observe_page(fs, path)
    if current.sha256 != change["target_sha256"]:
        if current.sha256 != change["previous_sha256"]:
            raise OpError(
                "RELAYOUT_DISK_PAGE_CHANGED",
                f"Restore the planned bytes of {path}: copy the file from the vault tree of before the relayout, then run "
                f"the same command again. {OLDER_COPY}",
            )
        inverse = tuple(repoint.TextEdit(**edit) for edit in change["inverse"])
        assert current.body is not None
        body = repoint.apply_inverse_plan(path, current.body, inverse)
        if hashlib.sha256(body).hexdigest() != change["target_sha256"]:
            raise OpError("RELAYOUT_AUDIT_INVALID", f"The planned edits of {path} are damaged. {RESTORE_IT}")
        projector._publish(fs, path, body, current, check)
    held_fs.flush_directory_path((root / path).parent).require()


def _replica_path(root: Path, vault_layout: kbdir.Layout) -> str:
    return replica.replica_path(root, layout=vault_layout).relative_to(root).as_posix()


def _matches_replica(fs: held_fs.HeldFilesystem, path: str, found: projector.OnDisk, digest: str | None) -> bool:
    return found.sha256 == digest and found.identity.link_count == 1 and projector.witness(fs, path) == found.version


def require_replica(
    root: Path, source: kbdir.Layout, target: kbdir.Layout, digest: str, *, retained: str | None = None,
) -> None:
    """Prove the published predecessor and any retained destination copy before the store moves."""
    old, new = _replica_path(root, source), _replica_path(root, target)
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        found = projector.observe(fs, old)
        if found is None or not _matches_replica(fs, old, found, digest):
            raise OpError("RELAYOUT_REPLICA_CHANGED", f"Restore the published replica at {old} before relayout.")
        existing = projector.observe(fs, new)
        if existing is not None and not _matches_replica(fs, new, existing, retained):
            raise OpError("RELAYOUT_DISK_COLLISION", f"Move the existing {new} before relayout.")
    if shutil.disk_usage(root).free < found.size:
        raise OpError("RELAYOUT_DISK_SPACE", "Free room on the vault volume for the collection replica copy.")


def copy_replica(
    root: Path, source: kbdir.Layout, target: kbdir.Layout, digest: str, check_authority: Callable[[], None],
    *, retained: str | None = None,
) -> None:
    """Seed the new replica with the published predecessor and keep the old copy."""
    old, new = _replica_path(root, source), _replica_path(root, target)
    changed = OpError("RELAYOUT_REPLICA_CHANGED", f"Restore the published replica at {old} to finish relayout.")

    def install(original: held_fs.HeldFile) -> bool:
        version = original.version()

        def verify_source() -> None:
            check_authority()
            if original.version() != version or projector.witness(fs, old) != version:
                raise changed

        def parts() -> Iterator[bytes]:
            copied = hashlib.sha256()
            with os.fdopen(os.dup(original.descriptor), "rb") as stream:
                stream.seek(0)
                while part := stream.read(1024 * 1024):
                    copied.update(part)
                    yield part
            if copied.hexdigest() != digest:
                raise changed

        verify_source()
        existing = projector.observe(fs, new)
        if existing is not None and _matches_replica(fs, new, existing, digest):
            if projector._stream_sha256(original) != digest:
                raise changed
        elif existing is None or _matches_replica(fs, new, existing, retained):
            projector._publish(
                fs, new, held_fs.Chunks(parts), existing, verify_source, sha256=digest, rename_new=existing is None,
            )
        else:
            raise OpError("RELAYOUT_DISK_COLLISION", f"Move the existing {new} to finish relayout.")
        verify_source()
        return True

    with held_fs.acquire(projector.anchor(root)).require() as fs:
        if projector._with_file(fs, old, install) is None:
            raise changed
    for folder in ((root / new).parent, root):
        held_fs.flush_directory_path(folder).require()


def vacated_folders(root: Path, source: kbdir.Layout, old_paths: Iterable[str]) -> tuple[str, ...]:
    """The folders that held a moved file, with their parents up to the source managed root.

    A move out of `nested` empties the whole wrapper, so every folder below it counts, such as an empty area
    that init created, and the wrapper itself; dot-named folders other than part folders stay. A move out of `root` counts only the folders its files left:
    the vault root also holds content that Evermatter does not own.
    """
    from .. import extraction_parts

    managed = kbdir.managed_root_rel(layout=source)
    folders = set()
    if managed:
        for folder, directories, _files in os.walk(root / managed):
            # A dot-named folder belongs to another tool, such as an editor or git; a part folder is the product's own.
            directories[:] = [
                name for name in directories
                if not name.startswith(".") or name.endswith(extraction_parts.FOLDER_SUFFIX)
            ]
            folders.add(Path(folder).relative_to(root).as_posix())
    for path in old_paths:
        folder = path.rpartition("/")[0]
        while folder and folder != managed:
            folders.add(folder)
            folder = folder.rpartition("/")[0]
    return tuple(sorted(folders))


def remove_empty_folders(root: Path, folders: Iterable[str], check: Callable[[], None]) -> int:
    """Remove each named folder that is empty, deepest first, as a folder rename leaves none at its old path.

    The removal only tidies: a folder that holds anything, is missing, is a link or refuses its removal stays.
    """
    removed = 0
    with held_fs.acquire(projector.anchor(root)).require() as fs:
        for folder in sorted(set(folders), key=lambda path: (-path.count("/"), path)):
            if not folder:
                continue
            opened = fs.parent(folder, access="mutate")
            if not opened.ok:
                continue
            with opened.require() as directory:
                check()
                removed += fs.unlink_directory(directory).ok
    return removed


def remove_retained_replica(
    root: Path, source: kbdir.Layout, target: kbdir.Layout, *, retained: str, published: str, marker: str,
    check: Callable[[], None],
) -> bool:
    """Remove only the proven legacy replica and marker while the active replica still has its published bytes.

    Older builds read both at the old managed root; once they are gone, the folders that held them go when empty.
    """
    old, active = _replica_path(root, source), _replica_path(root, target)
    old_marker = authority.marker_path(root, layout=source).relative_to(root).as_posix()
    with held_fs.acquire(projector.anchor(root)).require() as fs, ExitStack() as stack:
        legacy = _hold(fs, old, directory=False, mutate=True, stack=stack)
        kept_marker = _hold(fs, old_marker, directory=False, mutate=True, stack=stack)
        if legacy is None and kept_marker is None:
            return False
        current = projector.observe(fs, active)
        if current is None or not _matches_replica(fs, active, current, published):
            raise OpError("RELAYOUT_REPLICA_CHANGED", f"Publish the active collection replica at {active} before removing the old copy.")
        held = [(path, item, digest) for path, item, digest in ((old, legacy, retained), (old_marker, kept_marker, marker))
                if item is not None]
        versions = {}
        for path, item, digest in held:
            assert isinstance(item, held_fs.HeldFile)
            versions[path] = item.version()
            if (item.identity.link_count != 1 or projector._stream_sha256(item) != digest
                    or projector.witness(fs, path) != versions[path]):
                raise OpError("RELAYOUT_REPLICA_CHANGED", f"The file at {path} differs from the retained copy.")
        check()
        if projector.witness(fs, active) != current.version:
            raise OpError("RELAYOUT_REPLICA_CHANGED", f"Publish the active collection replica at {active} again.")
        for path, item, _digest in held:
            if projector.witness(fs, path) != versions[path]:
                raise OpError("RELAYOUT_REPLICA_CHANGED", f"The file at {path} changed during removal.")
            fs.unlink(item).require()
        held_fs.flush_directory_path((root / old).parent).require()
    remove_empty_folders(root, vacated_folders(root, source, (old, old_marker)), check)
    return True
