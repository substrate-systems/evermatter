"""Crash-reconcilable governed deletion and recovery lifecycle.

This module is the sole owner of immutable content manifests, deletion
tombstones, staged-recovery markers, exact placement/residue classification,
and lifecycle receipt ordering.  Tier-2 command leaves remain responsible for
their existing user-facing safety checks and derived-index fan-out only.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from contextvars import Context, ContextVar
from dataclasses import dataclass, field
from functools import cache, lru_cache, partial
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import unquote

from .. import (
    context_refs,
    find_corpus,
    foreground_priority,
    held_fs,
    index_paths,
    media_types,
    memory_refs,
    request_budget,
    reserved_paths,
    semantic_index,
)
from ..cli_ops import OpError
from ..kbdir import managed_root
from ..vault import parse_frontmatter
from . import membership, receipts, trusted_views
from . import policy as policy_module
from .transaction import DirectoryChangedError, fsync_directory

SCHEMA = "governance-lifecycle/v1"
TOMBSTONE_DIR = "deletion-tombstones"
RECOVERY_DIR = "recovery"
_GOVERNANCE_TREE = "governance-tree"
FAIL_CLOSED_TOMBSTONE = "__governance_lifecycle_state_unavailable__"
MAX_MARKER_BYTES = 256 * 1024
_RECEIPT_VALIDATION_BACKOFF_SECONDS = 0.25
#: What a trash or a recovery reports when ``finish_deletion`` or ``finish_recovery`` finds governed
#: derived state left. A store page waiting for its vectors can return without a reconcile.
TRASH_NOT_EXACT = (
    "trash succeeded but governed derived state is not exact; "
    "content remains tombstoned until reconcile"
)
RECOVERY_NOT_EXACT = (
    "recovery staged but governed derived state is not exact; "
    "content remains tombstoned until reconcile"
)


@dataclass
class LifecycleError(Exception):
    code: str
    reason: str
    # What a busy identity domain says to retry with; a caller that answers a client keeps it. Empty otherwise.
    details: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.code}: {self.reason}"


class _PostRenameDurabilityError(LifecycleError):
    """Internal signal that canonical placement changed before durability failed."""


@dataclass(frozen=True)
class ManifestItem:
    source_path: str
    trash_path: str
    content_hash: str
    size: int
    kind: str
    affected_ref: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_path": self.source_path,
            "trash_path": self.trash_path,
            "content_hash": self.content_hash,
            "size": self.size,
            "kind": self.kind,
            "affected_ref": self.affected_ref,
        }


@dataclass
class LifecycleOperation:
    vault_root: Path
    operation: str
    governed: bool
    event_id: str | None
    operation_nonce: str
    manifest: tuple[ManifestItem, ...]
    source_root: str
    trash_root: str
    residue_paths: tuple[str, ...]
    manifest_digest: str
    prior_digest: str
    target_digest: str
    marker_path: Path | None
    tombstone_path: Path | None


def _checkpoint(_point: str) -> None:
    """Crash-injection seam; production is deliberately a no-op."""


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _governance_root(vault_root: Path) -> Path:
    return managed_root(Path(vault_root)) / policy_module.GOVERNANCE_DIRNAME


def _tombstone_root(vault_root: Path) -> Path:
    return _governance_root(vault_root) / TOMBSTONE_DIR


def _recovery_root(vault_root: Path) -> Path:
    return _tombstone_root(vault_root) / RECOVERY_DIR


@contextmanager
def _lifecycle_name_change(vault_root: Path, unchanged: Callable[[], bool]) -> Iterator[None]:
    # POSIX validates a name before its relative syscall. The domain serializes cooperating writers across that gap.
    with (
        reserved_paths._owner_authority_scope("govern_memory"),
        reserved_paths._owner_name_change(vault_root, _GOVERNANCE_TREE, unchanged),
    ):
        yield


def _name_absent(path: Path) -> bool:
    return not os.path.lexists(path)


def _validated_operational_directory(
    vault_root: Path, directory: Path, *, create: bool
) -> Path:
    """Return a real, in-vault lifecycle directory without following symlinks."""
    lexical_vault = Path(vault_root).absolute()
    lexical_directory = Path(directory).absolute()
    try:
        relative = lexical_directory.relative_to(lexical_vault)
    except ValueError as exc:
        raise LifecycleError(
            "LIFECYCLE_PATH_UNSAFE", "lifecycle operational path escaped the vault"
        ) from exc
    root = Path(vault_root).resolve()
    current = root
    for index, part in enumerate(relative.parts):
        current = current / part
        try:
            entry = os.lstat(current)
        except FileNotFoundError:
            if not create:
                return current.joinpath(*relative.parts[index + 1 :])
            try:
                # The first component is the managed root. Only its governance tree is private.
                name = Path(*relative.parts[: index + 1]).as_posix()
                with held_fs.acquire(root).require() as filesystem:
                    unchanged = partial(_name_absent, current)
                    with _lifecycle_name_change(vault_root, unchanged) if index > 0 else nullcontext():
                        created = filesystem.parent(name, create=True, exclusive=True)
                        if not created.ok and created.error.code == "DESTINATION_EXISTS":
                            created = filesystem.parent(name)
                        with created.require() as held, filesystem.parent(name).require() as named:
                            if not held_fs._same_file_identity(held.identity, named.identity):
                                raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "lifecycle directory changed during creation")
                            if index > 0:
                                reserved_paths._publish_owner_identity_delta(
                                    vault_root, _GOVERNANCE_TREE, put={name: held.identity}, remove={},
                                )
                    entry = os.lstat(current)
            except (OSError, held_fs.HeldFsError, RuntimeError) as exc:
                raise LifecycleError(
                    "LIFECYCLE_PATH_UNSAFE",
                    "lifecycle operational directory could not be created safely",
                ) from exc
        except OSError as exc:
            raise LifecycleError(
                "LIFECYCLE_PATH_UNSAFE",
                "lifecycle operational directory could not be inspected",
            ) from exc
        if stat.S_ISLNK(entry.st_mode) or not stat.S_ISDIR(entry.st_mode):
            raise LifecycleError(
                "LIFECYCLE_PATH_UNSAFE",
                "lifecycle operational path is not a real directory",
            )
    try:
        current.resolve().relative_to(root)
    except (OSError, ValueError) as exc:
        raise LifecycleError(
            "LIFECYCLE_PATH_UNSAFE", "lifecycle operational path escaped the vault"
        ) from exc
    return current


def _normalize_rel(value: str) -> str:
    # A tombstone names a page by path or by its stored reference, so a reference in either scheme
    # finds the tombstone.
    return unquote(context_refs.stored(str(value or "").strip())).replace("\\", "/").strip().strip("/")


@cache
def _whitespace() -> str:
    """The characters that `str.strip` removes from a path's ends, from the language's own definition of whitespace."""
    return "".join(char for char in map(chr, range(0x10000)) if char.isspace())


def unnormalized_paths(conn: sqlite3.Connection, pages: str = "store_pages") -> Iterator[str]:
    """The stored paths that `_normalize_rel` might change, a superset of them, read from `pages` in one statement.

    A stored path that `_normalize_rel` leaves alone is its own tombstone key, which SQL can join; each path this
    yields needs `is_tombstoned_in`. The terms mirror `_normalize_rel` (percent escapes, backslashes, whitespace and
    slashes at the ends), so a new normalization step there needs its term here. A store path holds no backslash and
    no empty part, so the middle terms only keep the statement safe on its own.
    """
    for (path,) in conn.execute(
        f"SELECT path FROM {pages} WHERE instr(path, '%') > 0 OR instr(path, char(92)) > 0 "  # noqa: S608 - a trusted source name
        "OR path GLOB '/*' OR path GLOB '*/' OR path <> trim(path, ?1)",
        (_whitespace(),),
    ):
        yield path


def protected_path(vault_root: Path, rel_path: str) -> bool:
    """Whether moving ``rel_path`` would move receipt/tombstone evidence."""
    target = (Path(vault_root) / _normalize_rel(rel_path)).resolve()
    governed_root = _governance_root(vault_root).resolve()
    kb_root = managed_root(Path(vault_root)).resolve()
    try:
        target.relative_to(governed_root)
        return True
    except ValueError:
        pass
    # Protect every ancestor that contains governed operational state, including
    # the configured governed root itself.
    return target == kb_root or target in governed_root.parents


def assert_not_protected(vault_root: Path, rel_path: str) -> None:
    if protected_path(vault_root, rel_path):
        raise LifecycleError(
            "GOVERNANCE_STATE_PROTECTED",
            "governance receipts, tombstones, and every containing ancestor are not lifecycle targets",
        )


def _memory_ref(raw: bytes, rel_path: str) -> str:
    if rel_path.lower().endswith(".md"):
        try:
            frontmatter, _body, _span = parse_frontmatter(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            frontmatter = {}
        if frontmatter:
            if (candidate := memory_refs.read_identity(frontmatter).id) is not None:
                return context_refs.stored(memory_refs.memory_ref(candidate))
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _stored_tree(vault_root: Path, rel: str) -> dict[str, bytes] | None:
    """The files at or below ``rel`` with their bytes, as a store-mode vault holds them, or None
    when the vault is in file mode.

    A page is the store's: its bytes come from the store, and a projection on disk, which may
    trail it, is never read. A binary and a file the store does not own are the disk's, read
    through the held no-follow leaf as file mode reads them. Pages below a folder come from one
    range read and one chunked body read. An empty mapping means nothing is there.
    """
    from ..vault_store import mode, ownership, read

    root = Path(vault_root)
    if not mode.store_mode_for_reads(root):
        return None
    with read.snapshot(root) as view:
        page = view.page(rel) if ownership.classify(rel) is ownership.Ownership.PAGE else None
        if page is not None:
            return {rel: page.body}
        files = view.bodies(meta.path for meta in view.pages(f"{rel}/"))
    on_disk = root / rel
    if on_disk.is_symlink():
        raise reserved_paths.ReservedPathLeafError("UNSAFE_PATH")
    if on_disk.is_file():
        if ownership.classify(rel) is not ownership.Ownership.PAGE:
            files[rel] = reserved_paths.read_generic_bytes(root, rel, physical=True).data
        return files
    for directory, folders, names in os.walk(on_disk):
        for name in [*folders, *names]:
            if (Path(directory) / name).is_symlink():
                # A folder write refuses a link below it too; nothing here follows one.
                raise reserved_paths.ReservedPathLeafError("UNSAFE_PATH")
        for name in names:
            child = Path(directory, name).relative_to(root).as_posix()
            if ownership.classify(child) is not ownership.Ownership.PAGE:
                files[child] = reserved_paths.read_generic_bytes(root, child, physical=True).data
    return files


def _capture_manifest(
    vault_root: Path,
    source_rel: str,
    trash_rel: str,
) -> tuple[ManifestItem, ...]:
    source = Path(vault_root) / source_rel
    try:
        stored = _stored_tree(vault_root, source_rel)
    except reserved_paths.ReservedPathLeafError as error:
        code = "LIFECYCLE_SOURCE_MISSING" if error.code == "MISSING" else "LIFECYCLE_PATH_UNSAFE"
        raise LifecycleError(code, "lifecycle source could not be acquired safely") from None
    if stored is not None:
        if not stored and not source.is_dir():
            raise LifecycleError(
                "LIFECYCLE_SOURCE_MISSING",
                "lifecycle source is not a regular file or directory",
            )
        return tuple(
            ManifestItem(
                source_path=rel,
                trash_path=trash_rel if rel == source_rel else f"{trash_rel}/{rel[len(source_rel) + 1:]}",
                content_hash=hashlib.sha256(raw).hexdigest(),
                size=len(raw),
                kind="file",
                affected_ref=_memory_ref(raw, rel),
            )
            for rel, raw in sorted(stored.items())
        )
    try:
        if source.is_file():
            snapshots = (("", reserved_paths.read_generic_bytes(vault_root, source_rel, physical=True)),)
            source_is_directory = False
        elif source.is_dir():
            snapshots = tuple(
                (item.relative_path, item.snapshot)
                for item in reserved_paths.read_generic_tree(vault_root, source_rel)
            )
            source_is_directory = True
        else:
            raise LifecycleError(
                "LIFECYCLE_SOURCE_MISSING",
                "lifecycle source is not a regular file or directory",
            )
    except reserved_paths.ReservedPathLeafError as error:
        code = (
            "LIFECYCLE_SOURCE_MISSING"
            if error.code == "MISSING"
            else "LIFECYCLE_PATH_UNSAFE"
        )
        raise LifecycleError(
            code, "lifecycle source could not be acquired safely"
        ) from None
    items: list[ManifestItem] = []
    for suffix, snapshot in snapshots:
        raw = snapshot.data
        rel = f"{source_rel.rstrip('/')}/{suffix}" if suffix else source_rel
        if source_is_directory:
            destination = f"{trash_rel.rstrip('/')}/{suffix}"
        else:
            destination = trash_rel
        digest = hashlib.sha256(raw).hexdigest()
        items.append(
            ManifestItem(
                source_path=rel,
                trash_path=destination,
                content_hash=digest,
                size=len(raw),
                kind="file",
                affected_ref=_memory_ref(raw, rel),
            )
        )
    return tuple(items)


def _derived_residue_paths(vault_root: Path, source_rel: str) -> tuple[str, ...]:
    """Content-free derived paths whose searchable residue belongs to a source."""
    if media_types.media_type_for(source_rel) != "video":
        return ()
    from .. import scene_frames

    return tuple(
        sorted(
            scene_frames.list_scene_frame_children(
                Path(vault_root), Path(vault_root) / source_rel
            )
        )
    )


def _stored_bodies(vault_root: Path, rels: list[str]) -> dict[str, bytes] | None:
    """The stored bytes of each page in ``rels`` that a store-mode vault serves, from one chunked
    read, or None in file mode, where each file is read where it is judged.

    A stored page's projection may trail it, so the scope of a page is judged on these bytes; a
    file the store does not own, such as a part in a dot folder, is still read from the disk.
    """
    from ..vault_store import mode, read

    root = Path(vault_root)
    if not mode.store_mode_for_reads(root):
        return None
    with read.snapshot(root) as view:
        return view.bodies(rel for rel in rels if read.serves(root, rel))


def _scope_ids(
    vault_root: Path,
    item: ManifestItem,
    policy: policy_module.Policy,
    stored: dict[str, bytes] | None = None,
) -> frozenset[str] | None:
    source = Path(vault_root) / item.source_path
    if not item.source_path.lower().endswith(".md"):
        return membership.evaluate_path_only(
            vault_root, item.source_path, policy, undecided_page_names_all=True,
        ).require_classified()
    try:
        from ..vault_store import read

        if stored is not None and read.serves(Path(vault_root), item.source_path):
            if item.source_path not in stored:
                return None
            # The recovery's scope read passes no time either; a scope does not depend on it.
            page = find_corpus.parse_page(source, 0.0, vault_root, content=stored[item.source_path])
        else:
            raw = source.read_bytes()
            stat = source.stat()
            page = find_corpus.parse_page(source, stat.st_mtime, vault_root, content=raw)
    except (OSError, UnicodeError, ValueError):
        return None
    if page is None:
        return None
    return membership.evaluate_snapshot(page, policy, content_hash=item.content_hash)


def _restricting_scope_ids(policy: policy_module.Policy) -> set[str]:
    """Every scope whose membership makes an item governed material.

    A scope restricts either because a rule lowers its ceiling for someone, or
    because it DECLARES that audiences it does not name receive nothing — the
    declaration names no rule, so enumerating rules alone leaves a
    declaration-only item looking ungoverned. That misclassification is a
    disclosure bug, not a bookkeeping one: an ungoverned deletion writes no
    tombstone, so `is_tombstoned` stays False and the path can no longer be
    withheld once the item itself is gone.
    """
    return {
        scope_id
        for rule in policy.rules
        if rule.ceiling < policy_module.DISCLOSURE_MAX
        for scope_id in rule.scope_ids
    } | {
        scope_id for scope_id, scope in policy.scopes.items() if scope.default_deny
    }


def _governs_nothing(vault_root: Path) -> bool:
    """Whether no policy is in force, so that nothing a lifecycle write moves is governed."""
    policy = policy_module.load(vault_root)
    return not policy.blocked and policy.empty


def _is_governed(vault_root: Path, manifest: tuple[ManifestItem, ...]) -> bool:
    policy = policy_module.load(vault_root)
    if policy.blocked:
        return True
    if policy.empty:
        return False
    restricting_scope_ids = _restricting_scope_ids(policy)
    stored = _stored_bodies(
        vault_root, [item.source_path for item in manifest if item.source_path.lower().endswith(".md")]
    )
    for item in manifest:
        try:
            # The answer decides for every later reader of the trash, where no path leads back to the parent.
            with membership.excluded_parents_absent(vault_root):
                scope_ids = _scope_ids(vault_root, item, policy, stored)
        except membership.MembershipUnresolved:
            return True
        if scope_ids is None or restricting_scope_ids.intersection(scope_ids):
            return True
    return False


def _manifest_payload(manifest: tuple[ManifestItem, ...]) -> list[dict[str, Any]]:
    return [item.as_dict() for item in manifest]


def _manifest_descriptor(
    manifest: tuple[ManifestItem, ...], residue_paths: tuple[str, ...]
) -> dict[str, Any]:
    return {
        "items": _manifest_payload(manifest),
        "residue_paths": list(residue_paths),
    }


def _placement_descriptor(manifest: tuple[ManifestItem, ...], state: str) -> dict[str, Any]:
    return {
        "state": state,
        "items": [
            {
                "source_path": item.source_path,
                "trash_path": item.trash_path,
                "content_hash": item.content_hash,
            }
            for item in manifest
        ],
    }


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        try:
            fsync_directory(path)
        except OSError as exc:
            raise LifecycleError(
                "LIFECYCLE_PATH_UNSAFE", "lifecycle durable directory fsync failed"
            ) from exc
        return
    try:
        entry = os.lstat(path)
    except OSError as exc:
        raise LifecycleError(
            "LIFECYCLE_PATH_UNSAFE", "lifecycle directory could not be inspected"
        ) from exc
    if stat.S_ISLNK(entry.st_mode) or not stat.S_ISDIR(entry.st_mode):
        raise LifecycleError(
            "LIFECYCLE_PATH_UNSAFE", "lifecycle directory is not a real directory"
        )
    try:
        fsync_directory(path, expected=entry)
    except DirectoryChangedError as exc:
        raise LifecycleError(
            "LIFECYCLE_PATH_UNSAFE", "lifecycle directory changed during open"
        ) from exc


def _lifecycle_marker_route(vault_root: Path, path: Path, *, create: bool) -> reserved_paths._OwnerRoute:
    parent = _validated_operational_directory(vault_root, path.parent, create=create)
    root = Path(vault_root).resolve()
    with reserved_paths._owner_authority_scope("govern_memory"):
        return reserved_paths._owner_relative_path(
            root, parent / path.name, _GOVERNANCE_TREE, operation="lifecycle marker",
        )


def _unlink_lifecycle_name(
    vault_root: Path,
    filesystem: held_fs.HeldFilesystem,
    route: reserved_paths._OwnerRoute,
    parent: held_fs.HeldDirectory,
    name: str,
    *,
    staged: tuple[held_fs.HeldFile, held_fs.FileVersion] | None = None,
) -> None:
    marker = filesystem.file(parent, name, access="mutate")
    if not marker.ok and marker.error.code == "MISSING":
        return
    with ExitStack() as removal:
        held = removal.enter_context(marker.require())
        version = held.version() if staged is None else staged[1]
        with _lifecycle_name_change(
            vault_root, partial(reserved_paths._name_holds, filesystem, parent, name, version.identity),
        ):
            reserved_paths._require_owner_parent(filesystem, route, parent)
            with filesystem.file(parent, name, access="identity").require() as named:
                if named.version() != version or held.version() != version:
                    raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "lifecycle marker changed before removal")
            filesystem.unlink(held).require()
            if staged is not None:
                staged[0].close()
            removal.close()
            reserved_paths._require_owner_parent(filesystem, route, parent)
            reserved_paths._publish_owner_identity_delta(
                vault_root, _GOVERNANCE_TREE, put={},
                remove={route.logical_relative.with_name(name).as_posix(): version.identity},
            )
        filesystem.flush_directory(parent).require()


def _write_durable_json(vault_root: Path, path: Path, payload: Mapping[str, Any]) -> None:
    encoded = _canonical(dict(payload)) + b"\n"
    try:
        route = _lifecycle_marker_route(vault_root, path, create=True)
        name = route.held_relative.name
        temporary = f".{name}.{uuid.uuid4().hex}.tmp"
        temporary_name = route.logical_relative.with_name(temporary).as_posix()
        with (
            held_fs.acquire(route.trust_root).require() as filesystem,
            filesystem.parent(route.held_relative.parent.as_posix(), access="flush").require() as parent,
        ):
            require_parent = partial(reserved_paths._require_owner_parent, filesystem, route, parent)
            current = filesystem.file(parent, name)
            destination = None
            if current.ok or current.error.code != "MISSING":
                with current.require() as existing:
                    destination = existing.version()

            def unchanged() -> bool:
                return (reserved_paths._name_holds(filesystem, parent, temporary, None)
                        and reserved_paths._name_holds(
                            filesystem, parent, name, None if destination is None else destination.identity))

            # One domain hold spans the temporary's whole life: a busy domain refuses before it exists, and a
            # failure after it exists removes it under the same hold.
            with ExitStack() as stage, _lifecycle_name_change(vault_root, unchanged):
                writable = written = None
                try:
                    require_parent()
                    writable = stage.enter_context(filesystem.file(
                        parent, temporary, access="write", create=True, exclusive=True,
                    ).require())
                    written = writable.version()
                    require_parent()
                    reserved_paths._publish_owner_identity_delta(
                        vault_root, _GOVERNANCE_TREE, put={temporary_name: writable.identity}, remove={},
                    )
                    try:
                        filesystem.write(writable, encoded).require()
                    finally:
                        # Even a failed write is this writer's own change to the temporary.
                        written = writable.version()
                    version = written
                    if destination is None:
                        # The vault can support no-replace rename without supporting hard links.
                        with filesystem.file(parent, temporary, access="mutate").require() as staged:
                            if staged.version() != version:
                                raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "lifecycle marker changed before installation")
                            require_parent()
                            filesystem.rename(staged, parent, name).require()
                            installed = staged.identity
                    else:
                        installed = held_fs.install_temporary(
                            filesystem, parent, temporary, name, expected_identity=version.identity,
                            expected_version=version, expected_destination=destination, before_install=require_parent,
                        ).require()
                    require_parent()
                    reserved_paths._publish_owner_identity_delta(
                        vault_root, _GOVERNANCE_TREE, put={route.logical_relative.as_posix(): installed},
                        remove={temporary_name: version.identity},
                    )
                except Exception:
                    # The held allocation and its last own version prove the temporary ours. One that changed since
                    # stays, the original refusal stands, and the scope drops the inventory as a name no longer holds.
                    if written is not None:
                        with suppress(Exception):
                            _unlink_lifecycle_name(
                                vault_root, filesystem, route, parent, temporary, staged=(writable, written),
                            )
                    raise
            if not filesystem.name_changes_flush_parents:
                filesystem.flush_directory(parent).require()
    except OpError as exc:
        # A busy identity domain refuses like any other marker failure, so callers still roll back.
        raise LifecycleError(exc.code, exc.message, exc.details) from exc
    except (OSError, held_fs.HeldFsError, RuntimeError) as exc:
        raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "lifecycle marker could not be installed safely") from exc


def _unlink_durable(vault_root: Path, path: Path) -> None:
    try:
        route = _lifecycle_marker_route(vault_root, path, create=False)
        with held_fs.acquire(route.trust_root).require() as filesystem:
            directory = filesystem.parent(route.held_relative.parent.as_posix(), access="flush")
            if not directory.ok and directory.error.code == "MISSING":
                return
            with directory.require() as parent:
                _unlink_lifecycle_name(vault_root, filesystem, route, parent, route.held_relative.name)
    except OpError as exc:
        raise LifecycleError(exc.code, exc.message, exc.details) from exc
    except (OSError, held_fs.HeldFsError, RuntimeError) as exc:
        raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "lifecycle marker could not be removed safely") from exc


def _marker_payload(operation: LifecycleOperation, *, state: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "operation": operation.operation,
        "state": state,
        "event_id": operation.event_id,
        "operation_nonce": operation.operation_nonce,
        "source_root": operation.source_root,
        "trash_root": operation.trash_root,
        "residue_paths": list(operation.residue_paths),
        "manifest_digest": operation.manifest_digest,
        "prior_digest": operation.prior_digest,
        "target_digest": operation.target_digest,
        "manifest": _manifest_payload(operation.manifest),
    }


def _unresolved_identity(
    vault_root: Path,
    *,
    operation: str,
    manifest_digest: str,
    prior_digest: str,
    target_digest: str,
    also: frozenset[str] = frozenset(),
) -> tuple[tuple[str, str] | None, list[dict[str, Any]]]:
    """The unfinished intent of this exact operation, as ``(event_id, nonce)``, or None.

    Also returns the records it read: those that name the manifest digest, a value in ``also`` or
    an earlier intent of this operation.
    """

    def same_operation(item: Mapping[str, Any]) -> bool:
        affected = item.get("affected_ids")
        return (
            item.get("event_type") == "critical"
            and item.get("phase") == "intent"
            and item.get("operation") == operation
            and item.get("prepared") == manifest_digest
            and item.get("prior") == prior_digest
            and item.get("target") == target_digest
            and isinstance(affected, list)
            and len(affected) == 1
            and isinstance(affected[0], str)
        )

    values = {manifest_digest, *also}
    while True:
        records = receipts.records_naming(vault_root, values)
        # What ended an earlier attempt does not name the digest, so read again for each attempt found, also
        # for one that began since the last read.
        earlier = {str(item.get("event_id")) for item in records if same_operation(item)} - values
        if not earlier:
            break
        values |= earlier
    terminals = {
        str(item.get("causation_id"))
        for item in records
        if item.get("phase") in {"committed", "aborted"}
    }
    for item in reversed(records):
        event_id = str(item.get("event_id") or "")
        if same_operation(item) and event_id not in terminals:
            return (event_id, item["affected_ids"][0]), records
    return None, records


def begin_deletion(vault_root: Path, *, source_rel: str, trash_rel: str) -> LifecycleOperation:
    assert_not_protected(vault_root, source_rel)
    _validated_operational_directory(
        vault_root, _tombstone_root(vault_root), create=False
    )
    manifest = _capture_manifest(vault_root, source_rel, trash_rel)
    residue_paths = _derived_residue_paths(vault_root, source_rel)
    governed = _is_governed(vault_root, manifest)
    if governed and len(manifest) > receipts.MAX_OUTCOMES:
        raise LifecycleError(
            "GOVERNED_BATCH_LIMIT",
            f"governed deletion has {len(manifest)} items; receipt limit is {receipts.MAX_OUTCOMES}",
        )
    if governed:
        _validated_operational_directory(
            vault_root, _tombstone_root(vault_root), create=True
        )
    manifest_digest = _digest(_manifest_descriptor(manifest, residue_paths))
    prior = _digest(_placement_descriptor(manifest, "deletion_prior"))
    target = _digest(_placement_descriptor(manifest, "deletion_target"))
    reused = _unresolved_identity(
        vault_root,
        operation="governed_delete",
        manifest_digest=manifest_digest,
        prior_digest=prior,
        target_digest=target,
    )[0] if governed else None
    nonce = reused[1] if reused is not None else uuid.uuid4().hex
    if not governed:
        return LifecycleOperation(
            Path(vault_root),
            "deletion",
            False,
            None,
            nonce,
            manifest,
            source_rel,
            trash_rel,
            residue_paths,
            manifest_digest,
            prior,
            target,
            None,
            None,
        )
    event_id = (
        reused[0]
        if reused is not None
        else receipts.critical_event_id(
            {"operation": "governed_delete", "operation_nonce": nonce, "manifest_digest": manifest_digest}
        )
    )
    receipts.begin_event(
        vault_root,
        operation="governed_delete",
        prior=prior,
        target=target,
        affected_ids=[nonce],
        event_id=event_id,
        prepared=manifest_digest,
    )
    _checkpoint("deletion_intent")
    tombstone = _guard_path(_tombstone_root(vault_root), event_id, "deletion")
    operation = LifecycleOperation(
        Path(vault_root),
        "deletion",
        True,
        event_id,
        nonce,
        manifest,
        source_rel,
        trash_rel,
        residue_paths,
        manifest_digest,
        prior,
        target,
        tombstone,
        tombstone,
    )
    _write_durable_json(
        vault_root, tombstone, _marker_payload(operation, state="pending")
    )
    _checkpoint("deletion_tombstone")
    return operation


def begin_store_deletion(
    vault_root: Path, *, source_rel: str, trash_rel: str
) -> LifecycleOperation | None:
    """``begin_deletion`` for a store-mode writer, or None when nothing that it trashes is governed.

    The store commit binds what the writer read, so a store-mode trash needs the manifest only for
    a tombstone and a receipt. With no policy in force there are neither, and the folder's bytes
    are not read a second time.
    """
    if _governs_nothing(vault_root):
        return None
    operation = begin_deletion(vault_root, source_rel=source_rel, trash_rel=trash_rel)
    return operation if operation.governed else None


def begin_store_recovery(
    vault_root: Path, *, trash_rel: str, source_rel: str
) -> LifecycleOperation | None:
    """``begin_recovery`` for a store-mode writer, or None when nothing that it restores is governed.

    An item trashed under a policy keeps its tombstone after the policy goes, and its recovery
    settles that tombstone, so only a vault with no policy and no tombstone skips the read.
    """
    tombstones = _tombstone_root(vault_root)
    if _governs_nothing(vault_root) and not (
        tombstones.is_dir() and any(tombstones.glob("*.json"))
    ):
        return None
    operation = begin_recovery(vault_root, trash_rel=trash_rel, source_rel=source_rel, settle_pending=True)
    return operation if operation.governed else None


def placed_in_store(operation: LifecycleOperation) -> None:
    """Mark that a store commit has placed the operation's items, where file mode's held rename
    marks it: the crash seam between the placement and the settling of its receipt."""
    _checkpoint("recovery_moved" if operation.operation == "recovery" else "deletion_moved")


def _manifest_matches_source(
    vault_root: Path,
    source_root: Path,
    manifest: tuple[ManifestItem, ...],
) -> bool:
    expected = {item.source_path: (item.content_hash, item.size) for item in manifest}
    try:
        source_rel = source_root.relative_to(vault_root).as_posix()
        stored = _stored_tree(vault_root, source_rel)
        if stored is not None:
            # A folder that holds nothing matches an empty manifest only while it is there.
            return (bool(stored) or source_root.is_dir()) and {
                rel: (hashlib.sha256(raw).hexdigest(), len(raw)) for rel, raw in stored.items()
            } == expected
        if source_root.is_file():
            snapshot = reserved_paths.read_generic_bytes(vault_root, source_rel, physical=True)
            actual = {
                source_rel: (
                    hashlib.sha256(snapshot.data).hexdigest(),
                    len(snapshot.data),
                )
            }
        elif source_root.is_dir():
            actual = {
                f"{source_rel.rstrip('/')}/{item.relative_path}": (
                    hashlib.sha256(item.snapshot.data).hexdigest(),
                    len(item.snapshot.data),
                )
                for item in reserved_paths.read_generic_tree(vault_root, source_rel)
            }
        else:
            return False
    except (ValueError, reserved_paths.ReservedPathLeafError):
        return False
    return actual == expected


def _device(path: Path) -> int:
    """Return the pathname device for conservative lifecycle preflight.

    The held move below remains the authorizing same-device check. Keeping
    this preflight preserves the established early-refusal seam and can only
    reject; it cannot authorize a later pathname operation.
    """

    current = path
    while True:
        try:
            return current.stat().st_dev
        except FileNotFoundError:
            parent = current.parent
            if parent == current:
                raise
            current = parent


def atomic_rename(
    operation: LifecycleOperation,
    *, source: Path,
    destination: Path,
    recovery: bool = False,
    rollback: bool = False,
) -> None:
    try:
        if _device(source) != _device(destination.parent):
            raise LifecycleError(
                "CROSS_DEVICE_MOVE",
                "lifecycle moves require a same-device atomic rename",
            )
    except LifecycleError:
        raise
    except OSError as error:
        raise LifecycleError(
            "ATOMIC_MOVE_PREFLIGHT_FAILED",
            "could not verify lifecycle move device",
        ) from error
    source_kind = "directory" if source.is_dir() else "file"
    expected = tuple(
        ManifestItem(
            source_path=item.trash_path if recovery else item.source_path,
            trash_path=item.source_path if recovery else item.trash_path,
            content_hash=item.content_hash,
            size=item.size,
            kind=item.kind,
            affected_ref=item.affected_ref,
        )
        for item in operation.manifest
    )
    if not _manifest_matches_source(operation.vault_root, source, expected):
        raise LifecycleError("LIFECYCLE_CENSUS_DRIFT", "lifecycle source changed after manifest capture")
    try:
        reserved_paths.move_generic_path(
            operation.vault_root,
            source.relative_to(operation.vault_root).as_posix(),
            destination.relative_to(operation.vault_root).as_posix(),
            source_kind=source_kind,
            # A file manifest binds exact paths, including the inverse of a move into Trash.
            physical=source_kind == "file",
            rollback=rollback,
        )
    except OpError as error:
        raise LifecycleError(error.code, error.message, error.details) from error
    except (ValueError, reserved_paths.ReservedPathLeafError) as error:
        code = getattr(error, "code", "IO_REFUSED")
        if code == "CROSS_DEVICE":
            raise LifecycleError(
                "CROSS_DEVICE_MOVE",
                "lifecycle moves require a same-device atomic rename",
            ) from None
        if code == "DESTINATION_EXISTS":
            raise LifecycleError(
                "ATOMIC_MOVE_DEST_EXISTS",
                "atomic lifecycle destination already exists",
            ) from None
        raise LifecycleError(
            "LIFECYCLE_PATH_UNSAFE",
            "atomic lifecycle rename was refused by the held path boundary",
        ) from None
    try:
        _fsync_directory(source.parent)
        if destination.parent != source.parent:
            _fsync_directory(destination.parent)
        _checkpoint("recovery_moved" if recovery else "deletion_moved")
    except LifecycleError as exc:
        raise _PostRenameDurabilityError(exc.code, exc.reason, exc.details) from exc
    except OSError as exc:
        raise _PostRenameDurabilityError(
            "LIFECYCLE_PATH_UNSAFE", "lifecycle durable directory fsync failed"
        ) from exc


def _read_marker_bytes(vault_root: Path, path: Path) -> bytes | None:
    _validated_operational_directory(vault_root, path.parent, create=False)
    try:
        entry = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LifecycleError(
            "LIFECYCLE_PATH_UNSAFE", "lifecycle marker could not be inspected"
        ) from exc
    if stat.S_ISLNK(entry.st_mode) or not stat.S_ISREG(entry.st_mode):
        raise LifecycleError(
            "LIFECYCLE_PATH_UNSAFE", "lifecycle marker is not a regular file"
        )
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise LifecycleError(
            "LIFECYCLE_PATH_UNSAFE", "lifecycle marker could not be opened safely"
        ) from exc
    try:
        opened = os.fstat(fd)
        if not os.path.samestat(entry, opened) or opened.st_size > MAX_MARKER_BYTES:
            raise LifecycleError(
                "LIFECYCLE_PATH_UNSAFE", "lifecycle marker changed or is oversized"
            )
        raw = os.read(fd, MAX_MARKER_BYTES + 1)
        if len(raw) != opened.st_size:
            raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "lifecycle marker changed during the read")
    finally:
        os.close(fd)
    return raw


def _parse_marker(raw: bytes | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("schema") == SCHEMA else None


def _read_json(vault_root: Path, path: Path) -> dict[str, Any] | None:
    return _parse_marker(_read_marker_bytes(vault_root, path))


def _marker_intent(marker: Mapping[str, Any], allowed: frozenset[str]) -> dict[str, Any] | None:
    """The fields that a critical intent must hold to bind this marker; None for a malformed one."""
    operation = marker.get("operation")
    state = marker.get("state")
    allowed_states = {
        "deletion": {"pending", "committed"},
        "recovery_guard": {"active"},
        "recovery": {"staged"},
    }
    manifest = marker.get("manifest")
    residue_paths = marker.get("residue_paths")
    if (
        operation not in allowed
        or state not in allowed_states.get(str(operation), set())
        or not isinstance(manifest, list)
        or not isinstance(residue_paths, list)
        or not all(isinstance(value, str) for value in residue_paths)
    ):
        return None
    required_strings = (
        "event_id",
        "operation_nonce",
        "source_root",
        "trash_root",
        "manifest_digest",
        "prior_digest",
        "target_digest",
    )
    if not all(isinstance(marker.get(field), str) and marker.get(field) for field in required_strings):
        return None
    try:
        items = tuple(ManifestItem(**item) for item in manifest)
    except (TypeError, ValueError):
        return None
    residue = tuple(str(value) for value in residue_paths)
    manifest_digest = _digest(_manifest_descriptor(items, residue))
    lifecycle_kind = "deletion" if operation == "deletion" else "recovery"
    prior = _digest(_placement_descriptor(items, f"{lifecycle_kind}_prior"))
    target = _digest(_placement_descriptor(items, f"{lifecycle_kind}_target"))
    if (
        marker.get("manifest_digest") != manifest_digest
        or marker.get("prior_digest") != prior
        or marker.get("target_digest") != target
    ):
        return None
    return {
        "event_type": "critical",
        "phase": "intent",
        "event_id": marker.get("event_id"),
        "operation": "governed_delete" if operation == "deletion" else "governed_recovery",
        "prepared": manifest_digest,
        "prior": prior,
        "target": target,
        "affected_ids": [marker.get("operation_nonce")],
    }


def _marker_shape_valid(
    marker: Mapping[str, Any],
    allowed: frozenset[str],
    records: list[dict[str, Any]],
) -> bool:
    intent = _marker_intent(marker, allowed)
    return intent is not None and any(
        all(record.get(field) == value for field, value in intent.items()) for record in records
    )


def _marker_paths(root: Path, checkpoint: request_budget.ReadCheckpoint | None) -> list[Path]:
    if checkpoint is None:
        return sorted(root.glob("*.json"))
    paths = []
    with os.scandir(root) as entries:
        for entry in entries:
            checkpoint()
            name = entry.name.casefold() if os.name == "nt" else entry.name
            if name.endswith(".json"):
                paths.append(Path(entry.path))
    return sorted(paths)


def _evidence_paths(root: Path, pattern: str) -> Iterator[Path]:
    for path in root.glob(pattern):
        foreground_priority.check_cancelled()
        yield path


def _verified_lifecycle_markers(
    vault_root: Path, *, marker_digests: Mapping[Path, bytes] | None = None,
) -> list[dict[str, Any]] | None:
    roots = (
        (_tombstone_root(vault_root), frozenset({"deletion", "recovery_guard"})),
        (_recovery_root(vault_root), frozenset({"recovery"})),
    )
    marker_sets: list[tuple[list[Path], frozenset[str]]] = []
    for candidate, allowed in roots:
        try:
            root = _validated_operational_directory(
                vault_root, candidate, create=False
            )
            paths = list(_evidence_paths(root, "*.json")) if root.exists() else []
        except (LifecycleError, OSError):
            return None
        marker_sets.append((paths, allowed))
    if marker_digests is not None and marker_digests.keys() != {
        path for paths, _allowed in marker_sets for path in paths
    }:
        return None
    if not any(paths for paths, _allowed in marker_sets):
        return []
    try:
        cooperative = (
            request_budget.current_checkpoint() is not None
            or foreground_priority.cancellation_event() is not None
        )
        bindings = receipts.intent_bindings(
            vault_root, checkpoint=foreground_priority.check_cancelled if cooperative else None,
        )
    except Exception:  # noqa: BLE001 - unverifiable guard evidence must fail closed
        # A wait that the read's deadline ended, such as for the receipt lock, ends the read instead: it proved
        # nothing about the markers, and a fail-closed set would answer "everything withheld" in its place.
        request_budget.checkpoint()
        return None
    markers = []
    for paths, allowed in marker_sets:
        for path in paths:
            foreground_priority.check_cancelled()
            try:
                raw = _read_marker_bytes(vault_root, path)
            except LifecycleError:
                return None
            if marker_digests is not None and (
                raw is None or hashlib.sha256(raw).digest() != marker_digests[path]
            ):
                return None
            marker = _parse_marker(raw)
            intent = _marker_intent(marker, allowed) if marker is not None else None
            if intent is None or receipts.intent_binding(intent) not in bindings:
                return None
            markers.append(marker)
    return markers


def _operation_from_marker(
    vault_root: Path, path: Path, marker: Mapping[str, Any], *, guard_path: Path | None = None,
) -> LifecycleOperation | None:
    try:
        manifest = tuple(ManifestItem(**item) for item in marker["manifest"])
        return LifecycleOperation(
            Path(vault_root),
            str(marker["operation"]),
            True,
            str(marker["event_id"]),
            str(marker["operation_nonce"]),
            manifest,
            str(marker["source_root"]),
            str(marker["trash_root"]),
            tuple(str(value) for value in marker.get("residue_paths", [])),
            str(marker["manifest_digest"]),
            str(marker["prior_digest"]),
            str(marker["target_digest"]),
            path,
            path if marker["operation"] == "deletion" else guard_path or _find_tombstone(vault_root, manifest),
        )
    except (KeyError, TypeError, ValueError):
        return None


class _DerivedTables(NamedTuple):
    """Where the lexical, reference and graph rows of the vault's pages live."""

    lexical: Path | sqlite3.Connection
    refs: Path | sqlite3.Connection
    graph: Path | sqlite3.Connection
    #: The store snapshot that the connections belong to, or None in file mode.
    view: Any = None


@contextmanager
def _derived_tables(vault_root: Path) -> Iterator[_DerivedTables]:
    """The owners' sidecar files in file mode, and the store snapshot's connection in store mode.

    A store commit writes a page's lexical, reference and graph rows with its bytes, into tables
    that the owners create under the same names in both places, so one query runs on either. The
    embedding and CLIP sidecars are files in both modes and are not named here.
    """
    from .. import epistemic_graph, lexstore, memory_refs
    from ..vault_store import mode, read

    root = Path(vault_root)
    if not mode.store_mode_for_reads(root):
        yield _DerivedTables(
            lexstore.lexical_path(root),
            memory_refs.sidecar_path(root),
            epistemic_graph.sidecar_path(root),
        )
        return
    with read.snapshot(root) as view:
        yield _DerivedTables(view.connection, view.connection, view.connection, view)


@contextmanager
def _rows(source: Path | sqlite3.Connection) -> Iterator[sqlite3.Connection | None]:
    """A read connection to ``source``, or None for a sidecar file that does not exist."""
    if isinstance(source, sqlite3.Connection):
        yield source
        return
    if not source.exists():
        yield None
        return
    conn = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        yield conn
    finally:
        conn.close()


def _query_path(
    path: Path | sqlite3.Connection, queries: tuple[tuple[str, tuple[str, ...]], ...]
) -> bool | None:
    try:
        with _rows(path) as conn:
            if conn is None:
                return False
            for sql, values in queries:
                for value in values:
                    if conn.execute(sql, (value,)).fetchone() is not None:
                        return True
    except sqlite3.Error:
        return None
    return False


def _all_rows(path: Path | sqlite3.Connection, sql: str, values: tuple[str, ...]) -> bool | None:
    if not values:
        return True
    try:
        with _rows(path) as conn:
            if conn is None:
                return False
            return all(conn.execute(sql, (value,)).fetchone() is not None for value in values)
    except sqlite3.Error:
        return None


def direct_residue(
    vault_root: Path,
    manifest: tuple[ManifestItem, ...],
    residue_paths: tuple[str, ...] = (),
) -> dict[str, bool | None]:
    """Probe each searchable sidecar directly; ``None`` means unverifiable."""
    rels = tuple(
        dict.fromkeys([*(item.source_path for item in manifest), *residue_paths])
    )
    from .. import embedding_index

    with _derived_tables(vault_root) as tables:
        lexical = _query_path(
            tables.lexical,
            (
                (f"SELECT 1 FROM {trusted_views.source(tables.lexical, 'pages')} WHERE path = ? LIMIT 1", rels),
                (
                    f"SELECT 1 FROM {trusted_views.source(tables.lexical, 'semantic_units')} "
                    "WHERE parent_path = ? LIMIT 1",
                    rels,
                ),
            ),
        )
        refs = _query_path(
            tables.refs, (("SELECT 1 FROM identities WHERE path = ? LIMIT 1", rels),)
        )
        # An erasure proof reads every stored row of a path, withheld or not, so each table is read whole.
        graph = _query_path(
            tables.graph,
            tuple(
                (f"SELECT 1 FROM {trusted_views.source(tables.graph, table)} WHERE {column} = ? LIMIT 1", rels)
                for table, column in (
                    ("graph_nodes", "path"),
                    ("graph_parent_refs", "path"),
                    ("graph_edges", "source_path"),
                    ("graph_dependencies", "source_path"),
                    ("graph_dependency_coverage", "source_path"),
                )
            ),
        )
        scene = False
        for rel in rels:
            if tables.view is not None:
                # The store holds a frame's sidecar page and records its JPEG; a file left on disk
                # is a projection that the projector removes.
                found = tables.view.holds_below(f"{rel}.frames")
            else:
                path = Path(vault_root) / rel
                frame_dir = path.parent / f"{path.name}.frames"
                found = frame_dir.exists() and any(frame_dir.rglob("*"))
            if found:
                scene = True
                break
    embeddings = _query_path(
        index_paths.sidecar_path(Path(vault_root)),
        (
            ("SELECT 1 FROM chunks WHERE file_path = ? LIMIT 1", rels),
            ("SELECT 1 FROM semantic_unit_vectors WHERE parent_path = ? LIMIT 1", rels),
            # A coverage record holds the page's titles and frontmatter.
            (
                "SELECT 1 FROM meta WHERE key = ? LIMIT 1",
                tuple(embedding_index.COVERAGE_PREFIX + rel for rel in rels),
            ),
        ),
    )
    clip = _query_path(
        index_paths.clip_sidecar_path(Path(vault_root)),
        (("SELECT 1 FROM images WHERE file_path = ? LIMIT 1", rels),),
    )
    return {
        "lexical": lexical,
        "refs": refs,
        "graph": graph,
        "embeddings": embeddings,
        "semantic_units": lexical if lexical is None else bool(lexical),
        "clip": clip,
        "scene": scene,
    }


def _placement(operation: LifecycleOperation) -> str:
    source_root = operation.vault_root / operation.source_root
    trash_root = operation.vault_root / operation.trash_root
    source_matches = _manifest_matches_source(
        operation.vault_root,
        source_root,
        operation.manifest,
    )
    trash_manifest = tuple(
        ManifestItem(
            source_path=item.trash_path,
            trash_path=item.source_path,
            content_hash=item.content_hash,
            size=item.size,
            kind=item.kind,
            affected_ref=item.affected_ref,
        )
        for item in operation.manifest
    )
    trash_matches = _manifest_matches_source(
        operation.vault_root,
        trash_root,
        trash_manifest,
    )
    if source_matches and not trash_matches:
        return "source"
    if trash_matches and not source_matches:
        return "trash"
    return "ambiguous"


def classify_deletion(operation: LifecycleOperation) -> str | None:
    placement = _placement(operation)
    if placement == "source":
        return operation.prior_digest
    if placement != "trash":
        return None
    residue = direct_residue(
        operation.vault_root,
        operation.manifest,
        operation.residue_paths,
    )
    if any(value is None or value is True for value in residue.values()):
        return None
    return operation.target_digest


def _lifecycle_payload(operation: LifecycleOperation, exact_state_digest: str) -> dict[str, Any]:
    return {
        "manifest_digest": operation.manifest_digest,
        "affected_refs": [item.affected_ref for item in operation.manifest],
        "content_hashes": [item.content_hash for item in operation.manifest],
        "exact_state_digest": exact_state_digest,
        "causation_id": str(operation.event_id),
    }


def _record_lifecycle(
    operation: LifecycleOperation, event_type: str, exact_state_digest: str,
    evidence: receipts.RecoveryEvidence | None = None,
) -> None:
    receipts.append_event(
        operation.vault_root,
        event_type=event_type,
        payload=_lifecycle_payload(operation, exact_state_digest),
        event_id=operation.operation_nonce,
        critical=True,
        _recovery=evidence,
    )


_CLOSED_ACCEPTED_INDEX_CODES = frozenset(
    {
        "no_eligible_paths",
        "embeddings_disabled",
        "clip_disabled",
    }
)


def _index_report_is_exact(index_report: Mapping[str, Any] | None) -> bool:
    """Whether post-transition derived state is proved before terminalizing it."""
    if index_report is None:
        return False
    if index_report.get("paths_truncated") is True or index_report.get("reconcile_required") is True:
        return False
    if index_report.get("derived_work") == "unverified":
        return False
    components = index_report.get("components")
    if not isinstance(components, (list, tuple)):
        return False
    for item in components:
        if not isinstance(item, Mapping):
            return False
        outcome = item.get("outcome")
        if outcome == "accepted":
            if item.get("code") not in _CLOSED_ACCEPTED_INDEX_CODES:
                return False
        elif outcome not in {"completed", "registered", "not_required"}:
            return False
    return True


def exact_no_derived_index_report(
    operation: LifecycleOperation,
) -> dict[str, object] | None:
    """Return explicit proof only where this lifecycle transition has no index work."""
    has_markdown = any(item.source_path.lower().endswith(".md") for item in operation.manifest)
    has_visual_media = any(
        media_types.media_type_for(item.source_path) in {"image", "video"}
        for item in operation.manifest
    )
    clip_enabled = os.environ.get("EVERMATTER_DISABLE_CLIP", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }
    if has_markdown or (has_visual_media and clip_enabled):
        return None
    return {
        "components": [],
        "derived_work": "not_required",
        "paths_truncated": False,
        "reconcile_required": False,
    }


def finish_deletion(
    operation: LifecycleOperation,
    *,
    index_report: Mapping[str, Any] | None = None,
) -> bool:
    if not operation.governed:
        return True
    if not _index_report_is_exact(index_report):
        return False
    if classify_deletion(operation) != operation.target_digest:
        return False
    _record_lifecycle(operation, "deletion", operation.target_digest)
    _checkpoint("deletion_record")
    receipts.commit_event(operation.vault_root, str(operation.event_id), outcome="deleted")
    _checkpoint("deletion_terminal")
    assert operation.tombstone_path is not None
    _write_durable_json(
        operation.vault_root,
        operation.tombstone_path,
        _marker_payload(operation, state="committed"),
    )
    return True


def abort_deletion(operation: LifecycleOperation) -> None:
    if not operation.governed:
        return
    if classify_deletion(operation) == operation.prior_digest:
        receipts.abort_event(operation.vault_root, str(operation.event_id), outcome="not_deleted")
        if operation.tombstone_path is not None:
            _unlink_durable(operation.vault_root, operation.tombstone_path)


def _iter_tombstones(vault_root: Path) -> list[tuple[Path, dict[str, Any]]]:
    root = _validated_operational_directory(
        vault_root, _tombstone_root(vault_root), create=False
    )
    if not root.exists():
        return []
    out: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(root.glob("*.json")):
        marker = _read_json(vault_root, path)
        if marker is not None and marker.get("operation") in {"deletion", "recovery_guard"}:
            out.append((path, marker))
    return out


def staged_recoveries(vault_root: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Unverified candidates only. A writer must verify the marker and intent before acting."""
    root = _validated_operational_directory(
        vault_root, _recovery_root(vault_root), create=False
    )
    if not root.exists():
        return []
    out: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(root.glob("*.json")):
        marker = _read_json(vault_root, path)
        if marker is not None and marker.get("operation") == "recovery":
            out.append((path, marker))
    return out


def open_on(vault_root: Path, paths: Iterable[str]) -> bool:
    """Whether a governed deletion that has not finished, or a recovery, moves one of ``paths``.

    A finished deletion keeps its tombstone in the committed state, and a finished recovery removes its markers.
    """
    wanted = {_normalize_rel(path) for path in paths}
    markers = [marker for _, marker in _iter_tombstones(vault_root) if marker.get("state") != "committed"]
    markers.extend(marker for _, marker in staged_recoveries(vault_root))
    return any(
        isinstance(item, Mapping) and _normalize_rel(str(item.get(key))) in wanted
        for marker in markers for item in marker.get("manifest", ()) for key in ("source_path", "trash_path")
    )


def _find_tombstone(vault_root: Path, manifest: tuple[ManifestItem, ...]) -> Path | None:
    trash_paths = {item.trash_path for item in manifest}
    for path, marker in _iter_tombstones(vault_root):
        existing = {str(item.get("trash_path")) for item in marker.get("manifest", []) if isinstance(item, Mapping)}
        if existing == trash_paths:
            return path
    return None


def _paths_overlap(left: str, right: str) -> bool:
    """True when two vault paths name the same item, or one is a folder that holds the other."""
    left, right = left.rstrip("/"), right.rstrip("/")
    return bool(left and right) and (left == right or left.startswith(right + "/") or right.startswith(left + "/"))


def begin_recovery(
    vault_root: Path, *, trash_rel: str, source_rel: str, settle_pending: bool = False,
) -> LifecycleOperation:
    assert_not_protected(vault_root, source_rel)
    current_manifest = _capture_manifest(vault_root, trash_rel, source_rel)
    # Capture used the current trash path as source; invert into the deletion
    # manifest's canonical source/trash orientation.
    manifest = tuple(
        ManifestItem(item.trash_path, item.source_path, item.content_hash, item.size, item.kind, item.affected_ref)
        for item in current_manifest
    )
    residue_paths: tuple[str, ...] = ()
    manifest_digest = _digest(_manifest_descriptor(manifest, residue_paths))
    prior = _digest(_placement_descriptor(manifest, "recovery_prior"))
    target = _digest(_placement_descriptor(manifest, "recovery_target"))
    def unresolved_identity(
        also: frozenset[str] = frozenset(),
    ) -> tuple[tuple[str, str] | None, list[dict[str, Any]]]:
        return _unresolved_identity(
            vault_root,
            operation="governed_recovery",
            manifest_digest=manifest_digest,
            prior_digest=prior,
            target_digest=target,
            also=also,
        )

    overlapping = [
        (path, marker) for path, marker in staged_recoveries(vault_root)
        if _paths_overlap(str(marker.get("trash_root") or ""), trash_rel)
    ]
    # Read the receipt history here only when a staged recovery overlaps this item, and only once: the identity
    # lookup and the marker checks below read the same records.
    unresolved, records = unresolved_identity(
        frozenset(str(marker.get("event_id")) for _, marker in overlapping),
    ) if overlapping else (None, [])
    # One staged recovery owns an item. Close every other interrupted recovery of this item, or of a folder that
    # holds it or that it holds, whose item never left the trash; keep only the one whose intent this request
    # reuses. A retry that stood on a closed one's guard would leave it staged, and its paths hidden, for good.
    # The decision is by intent, not by destination: a marker whose intent already ended is never reused.
    # Closing is safe only because a store-mode recovery stages and commits on the store thread, which holds the
    # vault mutation boundary: no other recovery stages between the scan above and these aborts.
    for path, marker in overlapping:
        if unresolved is not None and marker.get("event_id") == unresolved[0]:
            continue
        if not _marker_shape_valid(marker, frozenset({"recovery"}), records):
            continue
        earlier = _operation_from_marker(
            vault_root, path, marker, guard_path=_staged_guard_path(_tombstone_root(vault_root), marker),
        )
        if earlier is not None and classify_recovery(earlier) == earlier.prior_digest:
            _abort_staged_recovery(earlier, path, records)
    tombstone_path = None
    tombstone_marker = None
    for path, marker in _iter_tombstones(vault_root):
        if any(
            str(item.get("trash_path")) == trash_rel
            or str(item.get("trash_path")).startswith(trash_rel.rstrip("/") + "/")
            for item in marker.get("manifest", [])
            if isinstance(item, Mapping)
        ):
            tombstone_path, tombstone_marker = path, marker
            break
    if settle_pending and tombstone_marker is not None and tombstone_marker.get("state") == "pending":
        # Restoration destroys the trash placement that proves deletion. Settle it while we still can.
        assert tombstone_path is not None
        records = receipts.records_naming(vault_root, {str(tombstone_marker.get("event_id"))})
        deleted = _operation_from_marker(vault_root, tombstone_path, tombstone_marker)
        if (
            deleted is None
            or not _marker_shape_valid(tombstone_marker, frozenset({"deletion"}), records)
            or tombstone_path != _guard_path(_tombstone_root(vault_root), str(deleted.event_id), "deletion")
            or _has_terminal(records, str(deleted.event_id), "aborted")
            or classify_deletion(deleted) != deleted.target_digest
        ):
            raise LifecycleError(
                "GOVERNED_DELETION_PENDING",
                "The deletion has not settled. Run reconcile and retry recovery. The item stays in the trash.",
            )
        _commit_pending_deletion(deleted, records)
        tombstone_marker = _marker_payload(deleted, state="committed")
    lineage = (
        tombstone_marker is not None
        and tombstone_marker.get("operation") == "deletion"
        and tombstone_marker.get("state") == "committed"
    )
    governed = lineage or _is_governed_for_restore(vault_root, manifest)
    # An intent without a marker (a stop before staging) is reused too, so look when nothing overlapped.
    reused = (unresolved if overlapping else unresolved_identity()[0]) if governed else None
    nonce = reused[1] if reused is not None else uuid.uuid4().hex
    if not governed:
        return LifecycleOperation(
            Path(vault_root),
            "recovery",
            False,
            None,
            nonce,
            manifest,
            source_rel,
            trash_rel,
            residue_paths,
            manifest_digest,
            prior,
            target,
            None,
            tombstone_path,
        )
    if len(manifest) > receipts.MAX_OUTCOMES:
        raise LifecycleError("GOVERNED_BATCH_LIMIT", "governed recovery exceeds the receipt item limit")
    _validated_operational_directory(
        vault_root, _tombstone_root(vault_root), create=True
    )
    _validated_operational_directory(
        vault_root, _recovery_root(vault_root), create=True
    )
    event_id = (
        reused[0]
        if reused is not None
        else receipts.critical_event_id(
            {"operation": "governed_recovery", "operation_nonce": nonce, "manifest_digest": manifest_digest, "source": _digest(source_rel)}
        )
    )
    receipts.begin_event(
        vault_root,
        operation="governed_recovery",
        prior=prior,
        target=target,
        affected_ids=[nonce],
        event_id=event_id,
        prepared=manifest_digest,
    )
    _checkpoint("recovery_intent")
    if tombstone_path is None:
        tombstone_path = _guard_path(_tombstone_root(vault_root), event_id, "recovery_guard")
    marker_path = _recovery_root(vault_root) / f"{event_id}.json"
    operation = LifecycleOperation(
        Path(vault_root),
        "recovery",
        True,
        event_id,
        nonce,
        manifest,
        source_rel,
        trash_rel,
        residue_paths,
        manifest_digest,
        prior,
        target,
        marker_path,
        tombstone_path,
    )
    if tombstone_marker is None:
        guard = _marker_payload(operation, state="active")
        guard["operation"] = "recovery_guard"
        _write_durable_json(vault_root, tombstone_path, guard)
    staged = _marker_payload(operation, state="staged")
    # The vector drain needs a direct lookup. This hint never substitutes for the guard's own intent.
    staged["guard_id"], staged["guard_kind"] = (
        (tombstone_marker.get("event_id"), tombstone_marker.get("operation"))
        if tombstone_marker is not None else (event_id, "recovery_guard")
    )
    _write_durable_json(vault_root, marker_path, staged)
    _checkpoint("recovery_marker")
    return operation


def _is_governed_for_restore(vault_root: Path, manifest: tuple[ManifestItem, ...]) -> bool:
    policy = policy_module.load(vault_root)
    if policy.blocked:
        return True
    if policy.empty:
        return False
    restricting = _restricting_scope_ids(policy)
    stored = _stored_bodies(
        vault_root, [item.trash_path for item in manifest if item.source_path.lower().endswith(".md")]
    )
    for item in manifest:
        if not item.source_path.lower().endswith(".md"):
            try:
                with membership.excluded_parents_absent(vault_root):
                    scope_ids = membership.evaluate_path_only(
                        vault_root, item.source_path, policy
                    ).require_classified()
            except membership.MembershipUnresolved:
                return True
            if restricting.intersection(scope_ids):
                return True
            continue
        try:
            from ..vault_store import read

            if stored is not None and read.serves(Path(vault_root), item.trash_path):
                if item.trash_path not in stored:
                    return True
                raw = stored[item.trash_path]
            else:
                raw = (Path(vault_root) / item.trash_path).read_bytes()
            page = find_corpus.parse_page(
                Path(vault_root) / item.source_path,
                0.0,
                Path(vault_root),
                content=raw,
            )
        except (OSError, UnicodeError, ValueError):
            return True
        if page is None:
            return True
        try:
            with membership.excluded_parents_absent(vault_root):
                scope_ids = membership.evaluate_snapshot(
                    page, policy, content_hash=item.content_hash
                )
        except membership.MembershipUnresolved:
            # A part or a frame is governed through its parent page, which is still in the trash
            # here; as on deletion, an item whose membership cannot be decided is governed.
            return True
        if restricting.intersection(scope_ids):
            return True
    return False


def classify_recovery(operation: LifecycleOperation, *, require_indexes: bool = True) -> str | None:
    placement = _placement(operation)
    if placement == "trash":
        return operation.prior_digest
    if placement != "source" or operation.tombstone_path is None or not operation.tombstone_path.exists():
        return None
    if require_indexes and not _restored_derivatives_exact(operation):
        return None
    return operation.target_digest


def _restored_derivatives_exact(operation: LifecycleOperation) -> bool:
    vault_root = operation.vault_root
    markdown = tuple(
        item.source_path
        for item in operation.manifest
        if item.source_path.lower().endswith(".md")
    )
    if markdown:
        graph_enabled = os.environ.get("EVERMATTER_DISABLE_GRAPH_INDEX", "").strip().lower() not in {
            "1",
            "true",
            "yes",
            "on",
        }
        vectors_enabled = not os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS")
        with _derived_tables(vault_root) as tables:
            checks: list[bool | None] = [
                _all_rows(tables.refs, "SELECT 1 FROM identities WHERE path = ? LIMIT 1", markdown)
            ]
            lexical_exists = tables.view is not None or Path(tables.lexical).exists()
            if lexical_exists:
                checks.append(
                    _all_rows(
                        tables.lexical,
                        f"SELECT 1 FROM {trusted_views.source(tables.lexical, 'pages')} WHERE path = ? LIMIT 1",
                        markdown,
                    )
                )
            if graph_enabled:
                checks.append(
                    _all_rows(
                        tables.graph,
                        f"SELECT 1 FROM {trusted_views.source(tables.graph, 'graph_nodes')} WHERE path = ? LIMIT 1",
                        markdown,
                    )
                )
            stored = tables.view is not None
        if vectors_enabled:
            checks.append(
                _all_rows(
                    index_paths.sidecar_path(vault_root),
                    "SELECT 1 FROM chunks WHERE file_path = ? LIMIT 1",
                    markdown,
                )
            )
        if any(value is not True for value in checks):
            return False
        try:
            states = {
                rel: semantic_index.build_parent_index_state(vault_root, vault_root / rel)
                for rel in markdown
            }
            # A store commit derives a page's lexical and graph unit rows from its bytes in the
            # same transaction, and the audit reads them from the file-mode sidecars, so in store
            # mode it audits the vector sidecar alone.
            drift = semantic_index.audit_semantic_unit_sidecars(
                vault_root,
                states,
                include_lexical=lexical_exists and not stored,
                include_vectors=vectors_enabled,
                include_graph=graph_enabled and not stored,
                restored_vector_parents=stored,
            )
        except (OSError, UnicodeError, ValueError, sqlite3.Error):
            return False
        if any(item.parent_path in states for item in drift):
            return False

    visual = tuple(
        item.source_path
        for item in operation.manifest
        if media_types.media_type_for(item.source_path) in {"image", "video"}
    )
    clip_enabled = os.environ.get("EVERMATTER_DISABLE_CLIP", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }
    if visual and clip_enabled:
        if _all_rows(
            index_paths.clip_sidecar_path(vault_root),
            "SELECT 1 FROM images WHERE file_path = ? LIMIT 1",
            visual,
        ) is not True:
            return False
    videos = tuple(rel for rel in visual if media_types.media_type_for(rel) == "video")
    if videos and clip_enabled:
        from .. import scene_frames

        if scene_frames.scene_frames_enabled() and not _scene_derivatives_exact(
            vault_root, videos
        ):
            return False
    return True


def _frame_sidecars(
    vault_root: Path, frame_dir: Path
) -> list[tuple[float, Callable[[], str]]] | None:
    """Each persisted frame's timestamp and a reader of its sidecar's text, or None when the video
    has no frames folder.

    A store-mode vault lists the frame JPEGs that the store records and reads each sidecar page
    from the store, so a frame whose page has no projection yet still counts.
    """
    from .. import scene_frames
    from ..vault_store import read

    frames_rel = scene_frames.stored_frames_folder(vault_root, frame_dir)
    if frames_rel is None:
        if not frame_dir.is_dir():
            return None
        return [
            (timestamp, partial(frame.with_name(frame.name + ".md").read_text, encoding="utf-8"))
            for frame in frame_dir.iterdir()
            if (timestamp := scene_frames.parse_frame_ts(frame.name)) is not None
        ]
    prefix = f"{frames_rel}/"
    with read.snapshot(vault_root) as view:
        jpgs = [meta.path for meta in view.binaries(prefix)]
        bodies = view.bodies(f"{jpg}.md" for jpg in jpgs)
    if not jpgs:
        return None

    def sidecar_text(jpg: str) -> str:
        if f"{jpg}.md" not in bodies:
            raise FileNotFoundError(f"{jpg}.md")
        return bodies[f"{jpg}.md"].decode("utf-8")

    return [
        (timestamp, partial(sidecar_text, jpg))
        for jpg in jpgs
        if (timestamp := scene_frames.parse_frame_ts(jpg[len(prefix):])) is not None
    ]


def _scene_derivatives_exact(vault_root: Path, videos: tuple[str, ...]) -> bool:
    """Prove persisted scene frames match every indexed video scene timestamp."""
    from .. import scene_frames

    clip_path = index_paths.clip_sidecar_path(vault_root)
    if not clip_path.exists():
        return False
    try:
        conn = sqlite3.connect(f"file:{clip_path}?mode=ro", uri=True)
        try:
            for rel in videos:
                rows = conn.execute(
                    "SELECT frame_ts FROM images WHERE file_path = ? ORDER BY frame_ts",
                    (rel,),
                ).fetchall()
                indexed = {
                    int(round(float(row[0]) * 1000))
                    for row in rows
                    if row[0] is not None
                }
                if not indexed or len(indexed) != len(rows):
                    return False
                frame_dir = scene_frames.frames_dir_for(Path(vault_root) / rel)
                frames = _frame_sidecars(vault_root, frame_dir)
                if frames is None:
                    return False
                persisted: set[int] = set()
                for timestamp, read_sidecar in frames:
                    millis = int(round(timestamp * 1000))
                    try:
                        frontmatter, _body, _span = parse_frontmatter(read_sidecar())
                        sidecar_ts = int(
                            round(float(frontmatter.get("frame_ts")) * 1000)
                        )
                    except (OSError, UnicodeError, TypeError, ValueError):
                        return False
                    if frontmatter.get("parent_media") != rel or sidecar_ts != millis:
                        return False
                    persisted.add(millis)
                if persisted != indexed:
                    return False
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return True


def finish_recovery(
    operation: LifecycleOperation, *, index_report: Mapping[str, Any] | None = None,
    evidence: receipts.RecoveryEvidence | None = None,
) -> bool:
    if not operation.governed:
        return True
    if not _index_report_is_exact(index_report):
        return False
    with receipts._receipt_lock(operation.vault_root) if evidence is not None else nullcontext():
        if evidence is not None:
            # The bounded check comes before the page's own exactness check, which grows with the page: a page that
            # overran the hold after it would fail this check at every sweep and never settle (D7a allows the overrun).
            evidence.verify_prefix()
        if classify_recovery(operation) != operation.target_digest:
            return False
        if evidence is not None:
            # Again after that check, without the deadline: it is part of this one page settlement.
            evidence.verify_prefix(bounded=False)
        _record_lifecycle(operation, "recovery", operation.target_digest, evidence)
        _checkpoint("recovery_record")
        if evidence is not None:
            # The terminal removes both markers. A closed part changed after the first check must leave them for reconcile.
            # The stamps include the record's own append. No deadline: the pair is one page settlement (D7a).
            evidence.verify_prefix(bounded=False)
        receipts.terminal_event(
            operation.vault_root, str(operation.event_id), phase="committed", outcome="recovered", _recovery=evidence,
        )
    _checkpoint("recovery_terminal")
    if operation.tombstone_path is not None:
        _unlink_durable(operation.vault_root, operation.tombstone_path)
    if operation.marker_path is not None:
        _unlink_durable(operation.vault_root, operation.marker_path)
    return True


def abort_recovery(operation: LifecycleOperation) -> None:
    if not operation.governed:
        return
    # Not `_abort_staged_recovery`: this intent is always ended through `abort_event`, which also repairs a durable
    # terminal that lost its head, and which refuses a committed one; that helper skips an intent with a terminal.
    if classify_recovery(operation, require_indexes=False) == operation.prior_digest:
        receipts.abort_event(operation.vault_root, str(operation.event_id), outcome="not_restored")
        if operation.marker_path is not None:
            _unlink_durable(operation.vault_root, operation.marker_path)
        if operation.tombstone_path is not None:
            marker = _read_json(operation.vault_root, operation.tombstone_path)
            if marker is not None and marker.get("operation") == "recovery_guard":
                _unlink_durable(operation.vault_root, operation.tombstone_path)


def _physical_signature(path: Path, entry: os.stat_result) -> tuple[Any, ...]:
    return (
        str(path),
        entry.st_dev,
        entry.st_ino,
        entry.st_mode,
        entry.st_size,
        entry.st_mtime_ns,
        entry.st_ctime_ns,
        getattr(entry, "st_file_attributes", 0),
    )


def _entry_signature(path: Path) -> tuple[Any, ...]:
    try:
        entry = os.lstat(path)
    except FileNotFoundError:
        return (str(path), "missing")
    except OSError as exc:
        return (str(path), "error", type(exc).__name__)
    return (
        str(path),
        entry.st_dev,
        entry.st_ino,
        entry.st_mode,
        entry.st_size,
        entry.st_mtime_ns,
        entry.st_ctime_ns,
        getattr(entry, "st_file_attributes", 0),
    )


def _marker_file_signature(vault_root: Path, path: Path) -> tuple[Any, ...]:
    signature = _entry_signature(path)
    if os.name != "nt" or len(signature) < 8 or not stat.S_ISREG(signature[3]):
        return signature
    # Windows stat reports creation time. Read the ordinary-write witness
    # from the exact non-following file handle instead.
    try:
        with held_fs.acquire(vault_root).require() as filesystem:
            with filesystem.parent(path.parent.relative_to(vault_root).as_posix()).require() as parent:
                with filesystem.file(parent, path.name, access="identity").require() as file:
                    version = file.version()
    except (OSError, held_fs.HeldFsError) as exc:
        return (str(path), "error", type(exc).__name__)
    return (*signature, version.change_time_ns)


class _MarkerGeneration(NamedTuple):
    entries: tuple[tuple[Any, ...], ...]
    requires_receipts: bool
    revision: str | None


def _marker_generation(vault_root: Path) -> _MarkerGeneration:
    foreground_priority.check_cancelled()
    tombstone_root, recovery_root = _tombstone_root(vault_root), _recovery_root(vault_root)
    governance_root = _governance_root(vault_root)
    # Every directory _validated_operational_directory walks to a marker root: a link swapped in
    # for one of them fails the state closed, with no marker file to show for it.
    protected = (governance_root.parent, governance_root, tombstone_root, recovery_root)
    directories = tuple(_entry_signature(path) for path in protected)
    entries: list[tuple[Any, ...]] = []
    markers = False
    for root in (tombstone_root, recovery_root):
        try:
            if not stat.S_ISLNK(os.lstat(root).st_mode):
                found = sorted(_evidence_paths(root, "*.json"))
                markers = markers or bool(found)
                for path in found:
                    foreground_priority.check_cancelled()
                    entries.append(_marker_file_signature(vault_root, path))
        except FileNotFoundError:
            pass
        except OSError as exc:
            # An unscannable marker directory keeps the full evidence, as it always did.
            markers = True
            entries.append((str(root), "scan-error", type(exc).__name__))

    anchor = _entry_signature(vault_root)
    revision = None
    after = tuple(_entry_signature(path) for path in protected)
    if (
        len(anchor) == 8 and stat.S_ISDIR(anchor[3])
        and not anchor[7] & stat.FILE_ATTRIBUTE_REPARSE_POINT
        and directories[2:] == after[2:]
        and tuple(entry[:4] for entry in directories[:2]) == tuple(entry[:4] for entry in after[:2])
        and all(
            entry[1] == "missing" or (
                len(entry) == 8 and stat.S_ISDIR(entry[3])
                and not entry[7] & stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
            for entry in directories
        )
        and all(
            len(entry) >= 8 and stat.S_ISREG(entry[3])
            and not entry[7] & stat.FILE_ATTRIBUTE_REPARSE_POINT
            for entry in entries
        )
    ):
        leaves = directories[2:]
        # A receipt may create the initially absent governance ancestry.
        # Once a lifecycle directory exists, bind the identity of every
        # ancestor. Sibling receipt writes do not change those identities.
        ancestry = () if all(entry[1] == "missing" for entry in leaves) else tuple(
            entry[:4] for entry in directories[:2]
        )
        revision = _digest((anchor[:4], ancestry, leaves, entries))
    foreground_priority.check_cancelled()
    return _MarkerGeneration((*directories, *entries), markers, revision)


class _TombstoneGeneration(NamedTuple):
    entries: tuple[tuple[Any, ...], ...]
    marker_revision: str | None


def _tombstone_generation(vault_root: Path) -> _TombstoneGeneration:
    marker = _marker_generation(vault_root)
    if not marker.requires_receipts:
        # With no marker file the answer is the empty set whatever the event log or sidecar hold:
        # _compute_tombstoned_paths reads them only to validate a marker. They are no evidence here.
        return _TombstoneGeneration(marker.entries, marker.revision)
    entries = list(marker.entries)
    events_root = _governance_root(vault_root) / "events"
    entries.append(_entry_signature(events_root))
    try:
        if not stat.S_ISLNK(os.lstat(events_root).st_mode):
            for path in sorted(_evidence_paths(events_root, "*/*.jsonl")):
                foreground_priority.check_cancelled()
                entries.append(_entry_signature(path))
    except FileNotFoundError:
        pass
    except OSError as exc:
        entries.append((str(events_root), "scan-error", type(exc).__name__))
    sidecar = index_paths.governance_sidecar_path(Path(vault_root))
    entries.extend(
        _entry_signature(Path(f"{sidecar}{suffix}")) for suffix in ("", "-wal", "-shm")
    )
    return _TombstoneGeneration(tuple(entries), marker.revision)


@dataclass(frozen=True)
class TombstoneSnapshot:
    paths: frozenset[str]
    fingerprint: str
    marker_revision: str | None = field(default=None, compare=False)


@lru_cache(maxsize=128)
def _cached_tombstone_snapshot(
    vault_root: str, generation: _TombstoneGeneration
) -> TombstoneSnapshot:
    paths = _compute_tombstoned_paths(Path(vault_root))
    foreground_priority.check_cancelled()
    return TombstoneSnapshot(paths, _digest(sorted(paths)), generation.marker_revision)


def _compute_tombstoned_paths(
    vault_root: Path, *, marker_digests: Mapping[Path, bytes] | None = None,
) -> frozenset[str]:
    markers = _verified_lifecycle_markers(vault_root, marker_digests=marker_digests)
    if markers is None:
        return frozenset({FAIL_CLOSED_TOMBSTONE})
    values: set[str] = set()
    for marker in markers:
        for item in marker.get("manifest", []):
            foreground_priority.check_cancelled()
            if not isinstance(item, Mapping):
                continue
            for key in ("source_path", "trash_path", "affected_ref"):
                value = item.get(key)
                if isinstance(value, str) and not (
                    key == "affected_ref" and value.startswith("sha256:")
                ):
                    values.add(_normalize_rel(value))
        for value in marker.get("residue_paths", []):
            foreground_priority.check_cancelled()
            if isinstance(value, str):
                values.add(_normalize_rel(value))
    return frozenset(values)


class _ReceiptMarkerGeneration(NamedTuple):
    directories: tuple[tuple[Any, ...], ...]
    markers: tuple[tuple[Any, ...], ...]


def _receipt_path_is_reparse(entry: os.stat_result) -> bool:
    return bool(getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _receipt_directory_signatures(
    paths: list[Path], checkpoint: request_budget.ReadCheckpoint | None,
) -> tuple[tuple[Any, ...], ...]:
    signatures = []
    for path in paths:
        if checkpoint is not None:
            checkpoint()
        try:
            entry = path.lstat()
        except FileNotFoundError:
            signatures.append((str(path), "missing"))
            continue
        if not stat.S_ISDIR(entry.st_mode) or _receipt_path_is_reparse(entry):
            raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "receipt marker ancestry is not a plain directory")
        signatures.append(_physical_signature(path, entry))
    return tuple(signatures)


def _receipt_marker_ancestry(vault_root: Path) -> list[Path]:
    root = vault_root.resolve(strict=True)
    recovery = _validated_operational_directory(root, _recovery_root(root), create=False)
    ancestry = [root]
    for part in recovery.relative_to(root).parts:
        ancestry.append(ancestry[-1] / part)
    return ancestry


def _receipt_marker_generation(
    vault_root: Path, checkpoint: request_budget.ReadCheckpoint | None,
    *, marker_digests: dict[Path, bytes] | None = None,
) -> _ReceiptMarkerGeneration:
    if checkpoint is not None:
        checkpoint()
    ancestry = _receipt_marker_ancestry(vault_root)
    root = ancestry[0]
    directories = _receipt_directory_signatures(ancestry, checkpoint)
    markers = []
    for directory, stamp in zip(ancestry[-2:], directories[-2:], strict=True):
        if stamp == (str(directory), "missing"):
            continue
        for path in _marker_paths(directory, checkpoint):
            if checkpoint is not None:
                checkpoint()
            entry = path.lstat()
            if not stat.S_ISREG(entry.st_mode) or _receipt_path_is_reparse(entry) or entry.st_size > MAX_MARKER_BYTES:
                raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "receipt lifecycle marker is unsafe")
            signature = _physical_signature(path, entry)
            if marker_digests is not None:
                # Only the background refresh reads marker bytes. Windows lstat ctime is a creation
                # time, so the refresh binds its validation to these exact bytes. A request compares
                # stat signatures alone to bound its cost; a proof only ever holds validated bytes.
                raw = _read_marker_bytes(root, path)
                if raw is None or _physical_signature(path, path.lstat()) != signature:
                    raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "receipt marker changed during the read")
                marker_digests[path] = hashlib.sha256(raw).digest()
            markers.append(signature)
    if directories != _receipt_directory_signatures(ancestry, checkpoint):
        raise LifecycleError("LIFECYCLE_PATH_UNSAFE", "receipt marker ancestry changed during the read")
    if checkpoint is not None:
        checkpoint()
    return _ReceiptMarkerGeneration(directories, tuple(markers))


def receipt_markers_absent(vault_root: Path, checkpoint: Callable[[], None]) -> bool:
    """Prove an empty lifecycle namespace without opening marker bytes or receipt history."""
    try:
        ancestry = _receipt_marker_ancestry(vault_root)
        before = _receipt_directory_signatures(ancestry, None)
        for directory, stamp in zip(ancestry[-2:], before[-2:], strict=True):
            checkpoint()
            if stamp == (str(directory), "missing"):
                continue
            with os.scandir(directory) as entries:
                for position, entry in enumerate(entries):
                    checkpoint()
                    name = entry.name.casefold() if os.name == "nt" else entry.name
                    # A large directory needs ordinary lifecycle validation even if its first names are unrelated.
                    if position >= 256 or name.endswith(".json"):
                        return False
        return before == _receipt_directory_signatures(ancestry, None)
    except (LifecycleError, OSError, ValueError, request_budget.ReadBudgetExhausted):
        return False


#: The one tombstone snapshot that every read of one vault's tombstones answers with in a read's body, keyed by the
#: vault's root. The read rechecks it before its release.
_PINNED_TOMBSTONES: ContextVar[tuple[Path, TombstoneSnapshot] | None] = ContextVar(
    "pinned_tombstones", default=None,
)


@contextmanager
def _pinning(root: Path, snapshot: TombstoneSnapshot) -> Iterator[None]:
    token = _PINNED_TOMBSTONES.set((root, snapshot))
    try:
        yield
    finally:
        _PINNED_TOMBSTONES.reset(token)


@contextmanager
def marker_free_records(vault_root: Path, checkpoint: Callable[[], None]) -> Iterator[bool]:
    """Keep a checked empty deny set for one Records body, which rechecks it before release."""
    if not receipt_markers_absent(vault_root, checkpoint):
        yield False
        return
    with _pinning(vault_root.resolve(), TombstoneSnapshot(frozenset(), _digest([]))):
        yield True


@contextmanager
def pinned_tombstones(vault_root: Path) -> Iterator[TombstoneSnapshot]:
    """Read the vault's tombstones once and answer every read of them in the block with that snapshot.

    The release compares ``marker_revision`` again (`tombstone_marker_revision`): the markers that a release decided
    under are the ones that stand when it is released. Reading the receipt history that validates the markers honours
    the read's deadline, which ends the read and is never taken for unverifiable markers.
    """
    from .. import state_paths

    check = request_budget.current_checkpoint()
    # The receipt lock waits within a read's allowance only when that allowance bounds disclosure
    # (`receipts._receipt_lock`); otherwise it waits 30 s. A Records query pins under its admission allowance, which
    # does not, so the pin bounds that wait by the same allowance here.
    bounded = None if check is None else request_budget.ReadCheckpoint(check.budget, bound_disclosure=True, parent=check)
    with request_budget.checking(bounded):
        snapshot = tombstone_snapshot(vault_root)
    with _pinning(state_paths.resolved_vault_path(vault_root, expanduser=False), snapshot):
        yield snapshot


def pinned_tombstones_current(vault_root: Path, pinned: TombstoneSnapshot) -> bool:
    """Whether the markers that ``pinned`` was read from still stand, by their physical revision alone.

    A fail-closed set withholds every governed path, so no later marker withholds more. An empty set whose revision
    could not be named stands while the markers stay absent (`receipt_markers_absent`), which its read proved at its
    decision. Markers whose revision could not be named prove nothing.
    """
    if FAIL_CLOSED_TOMBSTONE in pinned.paths:
        return True
    if pinned.marker_revision is None:
        if pinned.paths:
            return False
        if receipt_markers_absent(vault_root, request_budget.checkpoint):
            return True
        # The absence check answers False for a deadline too. The deadline ends the read instead, as in
        # `_verified_lifecycle_markers`: a stale release would answer that the collection is not found.
        request_budget.checkpoint()
        return False
    return tombstone_marker_revision(vault_root) == pinned.marker_revision


@dataclass(frozen=True, slots=True)
class ReceiptLifecycleProof:
    tombstones: frozenset[str]
    generation: _ReceiptMarkerGeneration
    _owner: object = field(repr=False, compare=False)


class ReceiptLifecycle:
    """A verified deny set for the physically unchanged receipt marker namespace."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root).absolute()
        self._owner = object()
        self._lock = threading.Lock()
        self._proof: ReceiptLifecycleProof | None = None
        self._refreshing = False
        self._retry: tuple[_ReceiptMarkerGeneration, float] | None = None

    def _observe(self, checkpoint: request_budget.ReadCheckpoint) -> _ReceiptMarkerGeneration | None:
        try:
            return _receipt_marker_generation(self._root, checkpoint)
        except (LifecycleError, OSError, ValueError, request_budget.ReadBudgetExhausted):
            return None

    def snapshot(self, checkpoint: request_budget.ReadCheckpoint) -> ReceiptLifecycleProof | None:
        generation = self._observe(checkpoint)
        if generation is None:
            return None
        if not generation.markers:
            return ReceiptLifecycleProof(frozenset(), generation, self._owner)
        with self._lock:
            if self._proof is not None and self._proof.generation == generation:
                return self._proof
            self._proof = None
            if not self._refreshing and (
                self._retry is None or self._retry[0] != generation or self._retry[1] <= time.monotonic()
            ):
                self._refreshing = True
                try:
                    threading.Thread(
                        target=Context().run, args=(self._refresh, generation),
                        name="exomem-receipt-lifecycle", daemon=True,
                    ).start()
                except RuntimeError:
                    self._refreshing = False
                    self._retry = (generation, time.monotonic() + _RECEIPT_VALIDATION_BACKOFF_SECONDS)
        return None

    def current(self, proof: ReceiptLifecycleProof, checkpoint: request_budget.ReadCheckpoint) -> bool:
        return proof._owner is self._owner and self._observe(checkpoint) == proof.generation

    def _refresh(self, generation: _ReceiptMarkerGeneration) -> None:
        proof = None
        try:
            marker_digests: dict[Path, bytes] | None = {} if os.name == "nt" else None
            before = _receipt_marker_generation(self._root, None, marker_digests=marker_digests)
            if before == generation:
                tombstones = _compute_tombstoned_paths(self._root, marker_digests=marker_digests)
                if FAIL_CLOSED_TOMBSTONE not in tombstones and _receipt_marker_generation(self._root, None) == before:
                    proof = ReceiptLifecycleProof(tombstones, before, self._owner)
        except (LifecycleError, OSError, ValueError, request_budget.ReadBudgetExhausted):
            pass  # The finally block schedules a retry with backoff.
        finally:
            with self._lock:
                self._proof = proof
                self._refreshing = False
                self._retry = None if proof is not None else (
                    generation, time.monotonic() + _RECEIPT_VALIDATION_BACKOFF_SECONDS,
                )


def receipt_lifecycle(vault_root: Path) -> ReceiptLifecycle:
    """Share a vault's background proof between the upload routes and status tool."""
    from .. import state_paths

    return _receipt_lifecycle(state_paths.resolved_vault_path(vault_root, expanduser=False))


@lru_cache(maxsize=16)
def _receipt_lifecycle(vault_root: Path) -> ReceiptLifecycle:
    return ReceiptLifecycle(vault_root)


def tombstone_snapshot(vault_root: Path) -> TombstoneSnapshot:
    # Only the path resolution is memoised for the request. The generation
    # below stats the marker directories and every marker file on each call
    # (and, while a marker exists, the event files that validate it) and must
    # keep doing so: it is the evidence that decides whether the cached answer
    # is still true.
    from .. import state_paths

    root = state_paths.resolved_vault_path(vault_root, expanduser=False)
    pinned = _PINNED_TOMBSTONES.get()
    if pinned is not None and pinned[0] == root:
        return pinned[1]
    return _cached_tombstone_snapshot(str(root), _tombstone_generation(root))


def tombstone_marker_revision(vault_root: Path) -> str | None:
    """Recheck only the physical markers after a request's own receipt append.

    A missing witness requires a fresh full proof. This check cannot establish
    receipt binding for a new request or for an unverified marker set.
    """
    from .. import state_paths

    root = state_paths.resolved_vault_path(vault_root, expanduser=False)
    return _marker_generation(root).revision


def tombstoned_paths(vault_root: Path) -> frozenset[str]:
    return tombstone_snapshot(vault_root).paths


def is_tombstoned_in(tombstones: frozenset[str], value: str) -> bool:
    """Membership against a set the caller read once with `tombstoned_paths`."""
    normalized = _normalize_rel(value)
    if not normalized:
        return False
    return FAIL_CLOSED_TOMBSTONE in tombstones or normalized in tombstones


def tombstoned_below(tombstones: frozenset[str], folder: str) -> bool | None:
    """Whether `is_tombstoned_in(tombstones, path)` holds for every path below `folder` (True), for none
    (False), or maybe for some (None).

    A path below `folder`, which ends with ``/``, starts with it and ends with a file name, so that no
    normalization strips its end.
    """
    if FAIL_CLOSED_TOMBSTONE in tombstones:
        return True
    form = _normalize_rel(folder + "x")[:-1]
    return None if any(tombstone.startswith(form) for tombstone in tombstones) else False


def is_tombstoned(vault_root: Path, value: str) -> bool:
    if not _normalize_rel(value):
        return False
    return is_tombstoned_in(tombstoned_paths(vault_root), value)


def _has_terminal(records: list[dict[str, Any]], event_id: str, phase: str | None = None) -> bool:
    return any(
        item.get("causation_id") == event_id
        and item.get("phase") in ({phase} if phase else {"committed", "aborted"})
        for item in records
    )


def _has_lifecycle_record(records: list[dict[str, Any]], operation: LifecycleOperation) -> bool:
    return any(
        item.get("event_type") == operation.operation
        and item.get("causation_id") == operation.event_id
        and item.get("manifest_digest") == operation.manifest_digest
        for item in records
    )


def _commit_pending_deletion(operation: LifecycleOperation, records: list[dict[str, Any]]) -> None:
    assert operation.tombstone_path is not None
    if not _has_lifecycle_record(records, operation):
        _record_lifecycle(operation, "deletion", operation.target_digest)
    if not _has_terminal(records, str(operation.event_id), "committed"):
        receipts.commit_event(operation.vault_root, str(operation.event_id), outcome="deleted")
    _write_durable_json(
        operation.vault_root, operation.tombstone_path, _marker_payload(operation, state="committed"),
    )


def recovery_candidates(vault_root: Path) -> Iterator[tuple[Path, dict[str, Any]]]:
    """Visit staged markers lazily. A vector turn reads at most its own slice of the directory."""
    root = _validated_operational_directory(vault_root, _recovery_root(vault_root), create=False)
    if root.exists():
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.name.endswith(".json"):
                    path = root / entry.name
                    yield path, _read_json(vault_root, path) or {}


_GUARD_KINDS = frozenset({"deletion", "recovery_guard"})


def _guard_path(tombstones: Path, guard_id: str, kind: str) -> Path:
    """The one naming rule for a guard file: a deletion's marker, or the guard a recovery wrote for itself."""
    return tombstones / (f"recovery-{guard_id}.json" if kind == "recovery_guard" else f"{guard_id}.json")


def _staged_guard_path(tombstones: Path, marker: Mapping[str, Any]) -> Path | None:
    """The guard a staged recovery names, or None for a marker that names none.

    The marker names the guard's kind as well as its id: a recovery can stand on another recovery's guard,
    and the id alone cannot tell that guard's file from a deletion marker's.
    """
    guard_id, kind = marker.get("guard_id"), marker.get("guard_kind")
    if not (receipts._hex(marker.get("event_id")) and receipts._hex(guard_id) and kind in _GUARD_KINDS):
        return None
    return _guard_path(tombstones, str(guard_id), str(kind))


def recovery_signature(vault_root: Path, path: Path, marker: Mapping[str, Any]) -> tuple[Any, Any]:
    """What must change before a staged recovery that its proof left to reconcile is worth proving again.

    The identity of its marker file and of its guard file. A drain compares this instead of re-reading the
    whole receipt history for a page only reconcile can settle.
    """
    def identity(file: Path) -> tuple[int, int, int] | None:
        try:
            stat = file.stat()
        except OSError:
            return None
        return stat.st_ino, stat.st_size, stat.st_mtime_ns

    guard_path = _staged_guard_path(_tombstone_root(vault_root), marker)
    return identity(path), None if guard_path is None else identity(guard_path)


@dataclass(frozen=True)
class PendingRecovery:
    operation: LifecycleOperation
    marker: dict[str, Any]
    guard: dict[str, Any]

    def unchanged(self) -> bool:
        op = self.operation
        assert op.marker_path is not None and op.tombstone_path is not None
        return (
            _read_json(op.vault_root, op.marker_path) == self.marker
            and _read_json(op.vault_root, op.tombstone_path) == self.guard
        )


def pending_recoveries(
    vault_root: Path, candidates: list[tuple[Path, dict[str, Any]]], evidence: receipts.RecoveryEvidence,
) -> Iterator[PendingRecovery]:
    """Verify one batch before taking the writer. Ambiguous or interrupted receipts need reconcile."""
    if not candidates:
        return
    root = _validated_operational_directory(vault_root, _tombstone_root(vault_root), create=False)
    for path, marker in candidates:
        records = evidence.check(evidence.directory, marker["event_id"])
        if not _marker_shape_valid(marker, frozenset({"recovery"}), records):
            continue
        event_id = marker["event_id"]
        if path != _recovery_root(vault_root) / f"{event_id}.json" or _has_terminal(records, event_id):
            continue
        guard_path = _staged_guard_path(root, marker)
        if guard_path is None:
            continue  # A marker that names no guard takes the full reconciliation path.
        guard_id = marker["guard_id"]
        guard = _read_json(vault_root, guard_path)
        if not guard or guard.get("event_id") != guard_id or guard.get("operation") != marker["guard_kind"]:
            continue
        guard_records = evidence.records.get(guard_id, [])
        if not _marker_shape_valid(guard, _GUARD_KINDS, guard_records):
            continue
        if (len(guard["manifest"]) != 1
                or guard["manifest"][0]["trash_path"] != marker["manifest"][0]["trash_path"]
                or guard["manifest"][0]["content_hash"] != marker["manifest"][0]["content_hash"]):
            continue
        if guard["operation"] == "deletion":
            if guard["state"] != "committed" or not _has_terminal(guard_records, guard_id, "committed"):
                continue
        elif guard_id != event_id:
            continue  # Another recovery's guard: reconcile settles the pair in order.
        operation = _operation_from_marker(vault_root, path, marker, guard_path=guard_path)
        if operation is not None and not _has_lifecycle_record(records, operation):
            yield PendingRecovery(operation, marker, guard)


def _abort_staged_recovery(operation: LifecycleOperation, path: Path, records: list[dict[str, Any]]) -> None:
    """Close a staged recovery whose item never left the trash.

    It ends the intent and removes the marker and the recovery guard the marker stands on.
    """
    vault_root = operation.vault_root
    if not _has_terminal(records, str(operation.event_id)):
        receipts.abort_event(vault_root, str(operation.event_id), outcome="not_restored")
    _unlink_durable(vault_root, path)
    if operation.tombstone_path is not None:
        tombstone = _read_json(vault_root, operation.tombstone_path)
        if tombstone is not None and tombstone.get("operation") == "recovery_guard":
            _unlink_durable(vault_root, operation.tombstone_path)


def reconcile(vault_root: Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Reconcile markers independently of unresolved critical intents."""
    repairs: list[dict[str, Any]] = []
    # Reconciliation is the repair of last resort: it parses the whole history.
    records = receipts.event_records(vault_root)
    for path, marker in _iter_tombstones(vault_root):
        if marker.get("operation") != "deletion":
            continue
        if not _marker_shape_valid(marker, frozenset({"deletion"}), records):
            continue
        operation = _operation_from_marker(vault_root, path, marker)
        if operation is None:
            continue
        state = str(marker.get("state"))
        current = classify_deletion(operation)
        if state == "pending" and current == operation.prior_digest:
            repair = {"kind": "deletion_abort", "event_id": str(operation.event_id)}
            repairs.append(repair)
            if not dry_run:
                if not _has_terminal(records, str(operation.event_id)):
                    receipts.abort_event(vault_root, str(operation.event_id), outcome="not_deleted")
                _unlink_durable(vault_root, path)
        elif state == "pending" and current == operation.target_digest:
            repair = {"kind": "deletion_commit", "event_id": str(operation.event_id)}
            repairs.append(repair)
            if not dry_run:
                _commit_pending_deletion(operation, records)

    recovery_markers = staged_recoveries(vault_root)
    if recovery_markers:
        for path, marker in recovery_markers:
            if not _marker_shape_valid(marker, frozenset({"recovery"}), records):
                continue
            operation = _operation_from_marker(
                vault_root, path, marker, guard_path=_staged_guard_path(_tombstone_root(vault_root), marker),
            )
            if operation is None:
                continue
            current = classify_recovery(operation)
            if current == operation.prior_digest:
                repair = {"kind": "recovery_abort", "event_id": str(operation.event_id)}
                repairs.append(repair)
                if not dry_run:
                    _abort_staged_recovery(operation, path, records)
            elif current == operation.target_digest:
                repair = {"kind": "recovery_finalize", "event_id": str(operation.event_id)}
                repairs.append(repair)
                if not dry_run:
                    if not _has_lifecycle_record(records, operation):
                        _record_lifecycle(operation, "recovery", operation.target_digest)
                    if not _has_terminal(records, str(operation.event_id), "committed"):
                        receipts.commit_event(vault_root, str(operation.event_id), outcome="recovered")
                    if operation.tombstone_path is not None:
                        _unlink_durable(vault_root, operation.tombstone_path)
                    _unlink_durable(vault_root, path)
    return {"dry_run": dry_run, "repairs": repairs}


def _resolve_intent(vault_root: Path, intent: Mapping[str, Any]) -> str | None:
    event_id = str(intent.get("event_id") or "")
    operation_name = str(intent.get("operation") or "")
    paths: list[Path]
    if operation_name == "governed_delete":
        paths = [_guard_path(_tombstone_root(vault_root), event_id, "deletion")]
    elif operation_name == "governed_recovery":
        paths = [_recovery_root(vault_root) / f"{event_id}.json"]
    else:
        return None
    records = receipts.event_records(vault_root)
    allowed = (
        frozenset({"deletion"})
        if operation_name == "governed_delete"
        else frozenset({"recovery"})
    )
    for path in paths:
        try:
            marker = _read_json(vault_root, path)
        except LifecycleError:
            return None
        if marker is None:
            # Intent is durable before marker/state mutation, so absence is an
            # exact prior under this protocol.
            return str(intent.get("prior"))
        if not _marker_shape_valid(marker, allowed, records):
            return None
        lifecycle = _operation_from_marker(
            vault_root, path, marker,
            guard_path=(
                _staged_guard_path(_tombstone_root(vault_root), marker)
                if operation_name == "governed_recovery" else None
            ),
        )
        if lifecycle is None:
            return None
        current = (
            classify_deletion(lifecycle)
            if operation_name == "governed_delete"
            else classify_recovery(lifecycle)
        )
        if current == lifecycle.target_digest and not _has_lifecycle_record(
            records, lifecycle
        ):
            # Lifecycle evidence is ordered before the terminal.  The marker
            # reconciler appends it exactly once, then commits the intent.
            return None
        return current
    return None


receipts.register_state_resolver("governed_delete", _resolve_intent)
receipts.register_state_resolver("governed_recovery", _resolve_intent)
