"""Closed name and placement authority for Evermatter's internal state families.

Logical classification is deliberately pure and existence-independent.  Physical
classification is a second, conservative acquisition-time check; it is not a
substitute for the held-handle operation that consumes the target.
"""

from __future__ import annotations

import errno
import functools
import hashlib
import io
import logging
import os
import posixpath
import re
import threading
import time
from collections import ChainMap, OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import (
    AbstractContextManager,
    ExitStack,
    closing,
    contextmanager,
    nullcontext,
    suppress,
)
from contextvars import ContextVar
from dataclasses import dataclass, field, fields
from dataclasses import replace as dataclass_replace
from enum import StrEnum
from itertools import islice
from pathlib import Path
from types import MappingProxyType
from typing import IO, TYPE_CHECKING, TypeVar

from rpds import HashTrieMap, HashTrieSet

from . import (
    build_record,
    call_spans,
    foreground_priority,
    held_fs,
    identity_change_log,
    private_state,
    request_budget,
    unicode_forms,
)
from .cli_ops import OpError
from .kbdir import (
    Layout,
    bound,
    is_managed_root_name,
    managed_join,
    managed_root_key,
    managed_root_parts,
    managed_root_rel,
    managed_split_parts,
    managed_state,
    outside_managed_root,
)

if TYPE_CHECKING:
    from .vault_store import read

log = logging.getLogger(__name__)
_T = TypeVar("_T")

REGISTRY_VERSION = 1
# The canonical original-storage format fixes this reserved directory name.
ORIGINAL_POOL_DIRNAME = "_Originals"
ORIGINAL_POOL_DESCRIPTOR_ID = "original-pool"
ORIGINAL_POOL_OWNER = "original_pool"
# An upload's bytes wait here, on the vault's own filesystem, between their one copy and the commit that renames them in.
UPLOAD_STAGE_DIRNAME = "_UploadStage"
UPLOAD_STAGE_DESCRIPTOR_ID = "upload-stage"
WRITE_INTAKE_INPUTS_DIRNAME = ".write-intake-inputs"
MEDIA_PREVIEWS_DIRNAME = ".media-previews"
# Closed portable security artifact; its contents carry no connector authority.
CONNECTOR_BOUNDARY_DESCRIPTOR_ID = "connector-boundary"
CONNECTOR_BOUNDARY_REQUIREMENT_NAME = ".connector-boundary.json"
# Fixed suffix for the owner's portable relationship files.
RELATIONS_FILE_DESCRIPTOR_ID = "store-relationships"
RELATIONS_FILE_SUFFIX = ".evermatter-relations.jsonl"
REPLICA_DESCRIPTOR_ID = "collection-replica"
# Face search keeps two databases in one owner-only store: the index is rebuilt by a re-scan, the people store
# holds the owner's names and corrections, which nothing else records.
FACES_DIRNAME = "faces"
FACE_INDEX_PATH = f"{FACES_DIRNAME}/index.sqlite"
FACE_PEOPLE_PATH = f"{FACES_DIRNAME}/people.sqlite"
# The receipt of the last face store delete: its time and counts, no face data. It outlives the face store.
FACE_DELETION_DIRNAME = "face-deletion"
VOICE_PRINTS_DIRNAME = "voice-prints"
VOICE_PRINTS_PATH = f"{VOICE_PRINTS_DIRNAME}/prints.sqlite"
# The vault's layout record decides which folder holds every page, so only `layout.write_record` and the relayout
# write it. `layout.RECORD_NAME` reads the file name from here. The schema folder's name is the casefolded
# `vault.SCHEMA_OVERLAY_DIRNAME`, which this module cannot import; a test keeps the two in step.
LAYOUT_RECORD_DESCRIPTOR_ID = "layout-record"
LAYOUT_RECORD_NAME = "vault-layout.yaml"
RELAYOUT_RECORD_NAME = "relayout-record.yaml"
LAYOUT_RECORD_PATH = f"_schema/{LAYOUT_RECORD_NAME}"
# The wrapper's record, as a `root` vault's managed root (the vault root) spells it: with no vault-root record it
# decides the layout, so a generic write must not create it either. Read once, at import, like the registry below.
LAYOUT_WRAPPER_RECORD_PATH = managed_join(LAYOUT_RECORD_PATH, layout=Layout.NESTED).casefold()
_RELAYOUT_RECORD_PATH = f"_schema/{RELAYOUT_RECORD_NAME}"

_SQLITE_SUFFIXES = ("", "-wal", "-shm", "-journal")
#: A recall sidecar named for the vector space it holds (`index_paths.space_sidecar_name`).
_EMBEDDINGS_SPACE_RE = re.compile(
    r"^\.embeddings\.[0-9a-f]{16}\.sqlite(?:-(?:wal|shm|journal))?$", re.ASCII
)
_REVIEW_TEMP_RE = re.compile(r"^\.\.review-state\.json\.[a-z0-9_]{8}\.tmp$", re.ASCII)
_DUE_TEMP_RE = re.compile(
    r"^\.\.due-state(?:-emission|-candidates)?\.json\.[a-z0-9_]{8}\.tmp$", re.ASCII
)
#: The atomic-replace temp name of the rotation file: a closed file-name format.
_OWNERSHIP_TEMP_RE = re.compile(r"^\.\.ownership-rotation\.json\.[a-z0-9_]{8}\.tmp$", re.ASCII)
#: The atomic-replace temp name of the per-app update-notice file: a closed file-name format.
_APP_UPDATE_NOTICES_TEMP_RE = re.compile(
    r"^\.\.app-update-notices\.json\.[a-z0-9_]{8}\.tmp$", re.ASCII
)
#: The atomic-replace temp name of the kept access rules: a closed file-name format.
_ACCESS_RULES_TEMP_RE = re.compile(r"^\.\.access-rules\.json\.[a-z0-9_]{8}\.tmp$", re.ASCII)
_LEXICAL_REBUILD_PREFIX, _LEXICAL_REBUILD_SUFFIX = ".lexical.sqlite.rebuild-", ".tmp"
_LEXICAL_STAGED_PREFIX, _LEXICAL_STAGED_SUFFIX = ".lexical-staged-", ".sqlite"
_LEXICAL_REBUILD_RE = re.compile(  # nosemgrep: ep-word-search -- SQLite rebuild files have fixed sidecar suffixes.
    rf"^{re.escape(_LEXICAL_REBUILD_PREFIX)}[0-9a-f]{{32}}{re.escape(_LEXICAL_REBUILD_SUFFIX)}(?:-(?:wal|shm|journal))?$",
    re.ASCII,
)
# Closed runtime filenames, not vocabulary or content classifiers.
LEXICAL_STAGED_LOCK = ".lexical-staged-build.lock"
# nosemgrep: ep-word-search -- Closed SQLite filenames and sidecars, not content meaning.
_LEXICAL_STAGED_RE = re.compile(
    rf"^{re.escape(_LEXICAL_STAGED_PREFIX)}[0-9a-f]{{16}}{re.escape(_LEXICAL_STAGED_SUFFIX)}(?:-(?:wal|shm|journal))?$", re.ASCII
)
_LEXICAL_QUARANTINE_RE = re.compile(
    r"^\.lexical\.sqlite(?:-(?:wal|shm))?\.quarantine-[0-9a-f]{32}$",
    re.ASCII,
)
_GRAPH_REBUILD_RE = re.compile(
    r"^\.graph-rebuild-[0-9a-f]{64}-[0-9a-f]{24}\.sqlite"
    r"(?:-(?:wal|shm|journal))?$",
    re.ASCII,
)
_GRAPH_RESET_RE = re.compile(r"^\.graph-reset-[0-9a-f]{24}$", re.ASCII)
_BATCH_WORKSPACE_RE = re.compile(r"^\.exomem-batch-[0-9a-f]{32}$", re.ASCII)
_HELD_PUBLICATION_RE = re.compile(
    rf"^{re.escape(held_fs.PUBLISH_TEMP_PREFIX)}[0-9a-f]{{32}}$",
    re.ASCII,
)
_COLLECTION_PUBLICATION_RE = re.compile(
    r"^\.exomem-collection-(?:stage-[0-9a-f]{32}|aside-[0-9a-f]{32}-[01])$",
    re.ASCII,
)
_COLLECTION_SNAPSHOT_RE = re.compile(
    r"^\.exomem-collection-snapshot-[0-9a-f]{32}\.sqlite(?:-(?:wal|shm|journal))?$",
    re.ASCII,
)
_COLLECTION_AUDIT_SPOOL_RE = re.compile(
    r"^\.exomem-collection-audit-[0-9a-f]{32}\.sqlite(?:-(?:wal|shm|journal))?$",
    re.ASCII,
)
_COLLECTION_MIGRATION_RE = re.compile(r"^\.exomem-collection-migration-[0-9a-f]{32}$", re.ASCII)
#: The names a reverse export gives the live store and its derived rows when it retires them,
#: casefolded as classification sees every name.
_COLLECTION_EXPORTED_RE = re.compile(
    r"^collections(?:-derived)?\.sqlite\.exported-[0-9]{8}t[0-9]{6}z$", re.ASCII
)
_DRIVE_RE = re.compile(r"^[a-zA-Z]:")


def _fold(text: str) -> str:
    """The comparison key of a path component: compatibility-normalised, then case-folded."""
    return unicode_forms.normalize("NFKC", text).casefold()


class PathDisposition(StrEnum):
    """The only public logical outcomes."""

    ORDINARY = "ordinary"
    RESERVED = "reserved"
    INVALID = "invalid"


class StatePlacement(StrEnum):
    """The one explicit placement class for every reserved state family."""

    VAULT_CANONICAL = "vault-canonical"
    EXTERNAL_STATE = "external-state"
    #: Canonical data under the external state root (the live collection
    #: store): placed like external state, but never rebuilt, reset, wiped or
    #: moved by the machine-local state migration.
    EXTERNAL_CANONICAL = "external-canonical"
    TARGET_ADJACENT = "target-adjacent"


@dataclass(frozen=True, slots=True)
class PathClassification:
    disposition: PathDisposition
    descriptor_id: str | None = None
    canonical: str | None = None
    reason: str = ""
    invalid_code: str | None = None

    @property
    def blocked(self) -> bool:
        return self.disposition is not PathDisposition.ORDINARY


@dataclass(frozen=True, slots=True)
class InternalStateDescriptor:
    """One non-overlapping private-state family and its sole owner.

    ``placement`` is mandatory rather than inferred from a default boolean.
    External families live under ``state_paths.vault_state_dir``; target-
    adjacent scratch follows the operation target for same-volume atomicity;
    vault-canonical trees remain user-governed vault structure.  The names
    stay registered here either way, so in-vault leftovers keep classifying
    RESERVED and nothing ever treats them as content.
    """

    id: str
    owner: str
    placement: StatePlacement
    owning_command: str | None = None
    authority_enabled: bool = True
    #: Whether the family once lived inside the vault. Only such a family has legacy state for the
    #: one-time migration to move, so only its id joins the migration manifest's descriptor set.
    #: A new family is born external, so the default is False: it adds no migration, an upgrade
    #: stays seamless and an older reader accepts it. Set True only for a family that once lived
    #: inside the vault or that a restore writes back inside it, and ship that with its migration.
    migrates_from_vault: bool = False
    #: Whether store mode owns the files of this family as pages (`vault_store.ownership`). Every other
    #: reserved family stays outside the store: governance and replica state have their own owners.
    vault_store: bool = False
    #: Whether the product can rebuild this family's files from the vault or by recomputation. False for a
    #: family whose files hold information that nothing else records: the vault backup stages exactly the
    #: external families that say so (`non_rebuildable_state_descriptors`). An external family must choose:
    #: the registry refuses one that leaves it unset, so a new family never joins or leaves a backup by default.
    rebuildable: bool | None = None
    #: The names inside a rebuildable family that a rebuild cannot give back, such as a setting beside an index.
    #: A carry of a cell's state keeps these files (`cell_remove_carry`). They join no backup for that.
    kept: tuple[str, ...] = ()
    #: Whether the family keeps what a reply once gave. The removal of an item takes what names the item out of such a
    #: family, and asks nobody (`cell_remove_places`).
    answers: bool = False
    #: Whether each file or row of the family is about one page or file, so that the removal of that page takes it too.
    #: False for a family whose entries hang together, such as a journal, and for one that only refers to pages.
    about_one: bool = False
    exact: tuple[str, ...] = ()
    trees: tuple[str, ...] = ()
    patterns: tuple[re.Pattern[str], ...] = ()
    tree_patterns: tuple[re.Pattern[str], ...] = ()
    leaf_patterns: tuple[re.Pattern[str], ...] = ()
    component_tree_patterns: tuple[re.Pattern[str], ...] = ()

    def matches(self, parts: tuple[str, ...]) -> bool:
        if not parts:
            return False
        leaf_path = "/".join(parts)
        if leaf_path in self.exact:
            return True
        if any(leaf_path == tree or leaf_path.startswith(f"{tree}/") for tree in self.trees):
            return True
        if len(parts) == 1 and any(pattern.fullmatch(parts[0]) for pattern in self.patterns):
            return True
        if any(pattern.fullmatch(parts[0]) for pattern in self.tree_patterns):
            return True
        if any(pattern.fullmatch(parts[-1]) for pattern in self.leaf_patterns):
            return True
        return any(
            pattern.fullmatch(part)
            for part in parts
            for pattern in self.component_tree_patterns
        )


@dataclass(frozen=True, slots=True)
class PathRole:
    """How one public command argument can name filesystem-backed state."""

    argument: str
    role: str
    value_kind: str = "path"
    #: For a list whose items may also be objects, the object field that holds
    #: the path. Every other field of such an object is the caller's free text.
    object_path_field: str | None = None
    #: False keeps the role out of `reserved_preflight`. Such a role is declared
    #: so that errors echo the caller's reference; reserved preflight on its
    #: write door belongs to the write-admission work.
    preflight: bool = True
    #: Whether the dispatcher puts the page's lasting id in place of the name before the call waits or is stored
    #: (`page_names.bind_on_arrival`), so a page that takes the name later is never used.
    bound_on_arrival: bool = False


@dataclass(frozen=True, slots=True)
class ReservedPathHit:
    """One content-free preflight match; caller input is intentionally absent."""

    role: PathRole
    classification: PathClassification


@dataclass(frozen=True, slots=True)
class GenericFileSnapshot:
    """Bytes and metadata read from the exact retained generic leaf."""

    data: bytes
    #: The file's device, inode and link count; None for a page that the vault's store holds.
    identity: held_fs.StableIdentity | None
    mtime: float
    #: (size, mtime_ns, ctime_ns) from the same handle after the read, or None when the producer has no handle.
    generation: tuple[int, int, int] | None = None


@dataclass(frozen=True, slots=True)
class GenericBinarySource:
    """A binary stream whose root, parent and file remain held by its context."""

    stream: IO[bytes]
    version: held_fs.FileVersion
    _check: Callable[[], None]
    _probe: Callable[[], held_fs.FileVersion]
    _reopen: Callable[[], AbstractContextManager[GenericBinarySource]] | None = None

    def require_current(self) -> None:
        self._check()

    def current_version(self) -> held_fs.FileVersion:
        """The held file's version now, read from the handle alone; it does not resolve the name again."""
        return self._probe()


@dataclass(frozen=True, slots=True)
class GenericFileCopy:
    """The retained canonical source and its verified bytes, as a private disk copy or a held handle.

    A held proof has no `private_path` and no `private_identity`: `held` is the open source,
    and its bytes are read from that handle.
    """

    private_path: Path | None
    vault_root: Path
    relative_path: str
    identity: held_fs.StableIdentity
    source_stat: os.stat_result
    sha256: str
    size: int
    private_identity: held_fs.StableIdentity | None
    source_version: held_fs.FileVersion
    deadline: float | None = None
    max_bytes: int | None = None
    held: GenericBinarySource | None = None


@dataclass(frozen=True, slots=True)
class GenericTreeFile:
    """One file read from a retained, recursively enumerated ordinary tree."""

    relative_path: str
    snapshot: GenericFileSnapshot


@dataclass(frozen=True, slots=True)
class GenericTreeEntry:
    """One structurally releasable entry from a retained directory walk."""

    relative_path: str
    #: "file" or "directory".
    kind: str
    #: None for what only the store holds in a store-mode vault: a page, or a folder of pages.
    identity: held_fs.StableIdentity | None
    size_bytes: int | None
    mtime: float | None
    markdown: bytes | None = None


#: How many more times a content floor reads a page whose name was replaced while it was read. A background
#: rewrite of a page just saved races the floor's read, and a few further looks outlast it; a floor that
#: still loses denies, as for a withheld page.
FLOOR_READ_RETRIES = 2


@dataclass(slots=True)
class ReservedPathLeafError(Exception):
    """Content-free failure from the descriptor-bound generic leaf boundary."""

    code: str

    def __str__(self) -> str:
        return self.code


#: The codes of a walk or read whose entry was replaced, moved or removed while it was read: a change, not a refusal.
CHANGE_CODES = frozenset({"IDENTITY_CHANGED", "MISSING"})
#: How many times a walk that takes changes lists one folder before a listing that keeps changing ends the walk.
_LISTING_ATTEMPTS = 3


class SqliteIdentityBusyError(RuntimeError):
    """A live SQLite family changed while its retained identities were sampled."""


class SqliteTargetChanged(RuntimeError):
    """A private SQLite file was replaced or moved while it was opened: a read retries, and reads nothing from it."""


_OWNER_AUTHORITY_SEAL = object()


class _OwnerAuthority:
    """Opaque dispatcher-issued authority; deliberately has no wire form."""

    __slots__ = ("_seal", "_descriptor_ids")

    def __init__(self, seal: object, descriptor_ids: frozenset[str]) -> None:
        if seal is not _OWNER_AUTHORITY_SEAL:
            raise TypeError("owner authority is dispatcher-issued")
        self._seal = seal
        self._descriptor_ids = descriptor_ids

    def __reduce__(self):
        raise TypeError("owner authority cannot be serialized")

    def __reduce_ex__(self, _protocol: int):
        raise TypeError("owner authority cannot be serialized")

    def __repr__(self) -> str:
        return "<reserved owner authority>"


_ACTIVE_OWNER_AUTHORITY: ContextVar[_OwnerAuthority | None] = ContextVar(
    "exomem_reserved_owner_authority", default=None
)


@dataclass(slots=True)
class _IdentityChanges:
    """The private names one advancing scope changed, which it logs under its token when it ends.

    The scope logs them however it ends, as this process keeps its own inventory after a scope that
    raised. An owner whose scope can end between a new name and its registration may add that name
    before the effect: a reader of the log rereads each name, so one that did not change does no harm.
    Only an owner that may have changed a name it could not register, which drops this process's
    inventory too, leaves the advance unexplained.
    """

    token: str
    names: set[tuple[str, str]] = field(default_factory=set)
    #: Owners that replaced their whole family, so a replay rereads every name it carries for them.
    families: set[str] = field(default_factory=set)
    overflow: bool = False
    unexplained: bool = False


#: More changed names than this, in one scope or since a carried inventory's stamp, mean a walk.
_IDENTITY_REPLAY_NAME_LIMIT = 4096


@dataclass(frozen=True, slots=True)
class _IdentityScope:
    key: str
    domains: frozenset[str]
    advancing: bool
    exclusive: bool
    changes: _IdentityChanges | None = field(default=None, compare=False)


_ACTIVE_IDENTITY_COORDINATION: ContextVar[tuple[_IdentityScope, ...]] = ContextVar(
    "exomem_reserved_identity_coordination", default=()
)


def _active_owner_authority() -> _OwnerAuthority | None:
    """Return the current opaque authority for internal enforcement/tests."""

    return _ACTIVE_OWNER_AUTHORITY.get()


def _vault_identity_key(vault_root: Path) -> str:
    """Canonical process key shared by short/long spellings of one vault.

    Asked several times per request and answering the same thing every time, so
    the resolution goes through the request-scoped memo; outside a request scope
    it is the same full resolution it always was.
    """

    from . import state_paths

    return os.path.normcase(str(state_paths.resolved_vault_path(vault_root)))


def identity_domains() -> frozenset[str]:
    """Every private-owner domain, each of which has an identity lock of its own per vault."""
    return frozenset(descriptor.id for descriptor in _REGISTRY)


def _identity_coordination_domains(
    descriptor_ids: Iterable[str] | None,
) -> tuple[frozenset[str], bool]:
    """Return the exact private-owner domains and whether all must be excluded."""

    authority = _ACTIVE_OWNER_AUTHORITY.get()
    if descriptor_ids is not None:
        domains = frozenset(descriptor_ids)
        if (
            not domains
            or authority is None
            or authority._seal is not _OWNER_AUTHORITY_SEAL
            or not domains <= authority._descriptor_ids
        ):
            raise RuntimeError("private identity domain lacks exact owner authority")
        return domains, False
    if authority is not None and authority._seal is _OWNER_AUTHORITY_SEAL:
        return authority._descriptor_ids, False
    return identity_domains(), True


def _identity_coordination_active(
    vault_root: Path,
    descriptor_id: str | None = None,
) -> bool:
    """Whether this task holds the required cooperative identity domain."""

    key = _vault_identity_key(vault_root)
    return any(
        scope.key == key and (descriptor_id is None or descriptor_id in scope.domains)
        for scope in _ACTIVE_IDENTITY_COORDINATION.get()
    )


@contextmanager
def _identity_coordination_scope(
    vault_root: Path,
    *,
    descriptor_ids: Iterable[str] | None = None,
    identity_may_change: bool = True,
    deadline: float | None = None,
) -> Iterator[str | None]:
    """Serialize private identity publication with generic held-leaf acquisition."""

    key = _vault_identity_key(vault_root)
    domains, exclusive = _identity_coordination_domains(descriptor_ids)
    if not domains:
        raise RuntimeError("private identity coordination has no registered domain")
    # Advancing the shared token for an external store would make every other process, and a
    # standby's promotion, discard an inventory that the write left exact.
    identity_may_change = identity_may_change and not domains <= _EXTERNAL_DESCRIPTOR_IDS
    from .writer_lease import active_manager

    active = _ACTIVE_IDENTITY_COORDINATION.get()
    held_domains = frozenset(
        domain
        for scope in active if scope.key == key
        for domain in scope.domains
    )
    advancing = identity_may_change and not exclusive
    if domains <= held_domains:
        if advancing and not any(
            scope.key == key and domains <= scope.domains and scope.advancing for scope in active
        ):
            if not any(scope.key == key and scope.exclusive for scope in active):
                raise RuntimeError("private identity coordination cannot advance while held for reading")
            # The exclusive scope already holds the generation gate and every domain.
            from .writer_lease import _bump_reserved_identity_generation

            changes = _IdentityChanges(
                _bump_reserved_identity_generation(active_manager().config.state_dir, vault_root)
            )
            token = _ACTIVE_IDENTITY_COORDINATION.set((*active, _IdentityScope(key, domains, True, False, changes)))
            try:
                yield None
            finally:
                try:
                    _log_identity_changes(vault_root, changes)
                finally:
                    _ACTIVE_IDENTITY_COORDINATION.reset(token)
            return
        yield None
        return
    if held_domains:
        raise RuntimeError("private identity coordination cannot widen while held")

    with active_manager().reserved_identity_guard(
        vault_root,
        domains=domains,
        exclusive=exclusive,
        advance_generation=identity_may_change,
        operation="reserved_identity",
        holder_kind="reserved-state",
        deadline=deadline,
    ) as generation:
        changes = _IdentityChanges(generation) if advancing and generation is not None else None
        token = _ACTIVE_IDENTITY_COORDINATION.set(
            (*active, _IdentityScope(key, domains, advancing, exclusive, changes))
        )
        try:
            yield generation
        finally:
            try:
                if changes is not None:
                    _log_identity_changes(vault_root, changes)
            finally:
                _ACTIVE_IDENTITY_COORDINATION.reset(token)


def _note_identity_changes(
    vault_root: Path, descriptor_id: str, names: Iterable[str], *, family: bool = False,
) -> None:
    """Add names that are published, or may be new after the next effect, to the advancing scope that holds their
    owner's domain."""

    key = _vault_identity_key(vault_root)
    for scope in reversed(_ACTIVE_IDENTITY_COORDINATION.get()):
        if scope.key == key and scope.changes is not None and descriptor_id in scope.domains:
            changes = scope.changes
            break
    else:
        return  # No advance covers this publication, so no promotion has to follow it.
    if changes.overflow:
        return
    if family:
        changes.families.add(descriptor_id)
    changes.names.update((descriptor_id, name) for name in names)
    if len(changes.names) > _IDENTITY_REPLAY_NAME_LIMIT:
        changes.overflow = True
        changes.names.clear()


def _note_owner_folders(vault_root: Path, descriptor_id: str, relative: Path) -> None:
    """Log the owner's folders on the way to one of its names, before the call that makes those that are missing. No
    registration follows for them, and a walk that the write crosses would not list them."""
    folders = (folder.as_posix() for folder in relative.parents)
    _note_identity_changes(vault_root, descriptor_id, [
        folder for folder in folders if classify_logical(folder).descriptor_id == descriptor_id])


def _identity_token_path(vault_root: Path) -> Path:
    from .writer_lease import _reserved_identity_generation_path, active_manager

    return _reserved_identity_generation_path(active_manager().config.state_dir, vault_root)


def _log_identity_changes(vault_root: Path, changes: _IdentityChanges) -> None:
    if changes.unexplained:
        return  # The gap in the chain makes a promotion walk again.
    identity_change_log.append_done(
        _identity_token_path(vault_root), changes.token,
        names=changes.names, families=changes.families, overflow=changes.overflow,
    )


def forget_identity_changes(vault_root: Path) -> bool:
    """Empty the change log, which can name a retired note's own files; False when it cannot be emptied.

    The gate keeps a trim from writing back what this drops. Raises MUTATION_BUSY while owners hold it.
    """
    if not _identity_coordination_domains(None)[1]:
        # Under an owner's authority the scope would skip the gate, so a trim could restore the records.
        raise RuntimeError("the identity change log empties only outside an owner's authority")
    with _identity_coordination_scope(vault_root, identity_may_change=False):
        return identity_change_log.forget(_identity_token_path(vault_root))


@contextmanager
def _owner_name_change(
    vault_root: Path,
    descriptor_id: str,
    unchanged: Callable[[], bool],
    *,
    identity_may_change: bool = True,
    deadline: float | None = None,
) -> Iterator[str | None]:
    """Hold one owner's identity domain across a private name change and its registration.

    A failure inside drops the warm inventory, which would miss a name that the effect changed
    but did not register, unless ``unchanged`` shows under the held domain that every name the
    effect could change still holds what the owner registered. A refused effect thus keeps the
    inventory, and a lasting refusal does not send every retry through a whole-vault walk.
    ``unchanged`` may be true only when no name was away meanwhile: a walk that this change crosses
    does not see a name that is moved away and put back, and the change log then says nothing of it.
    """
    with _identity_coordination_scope(
        vault_root, descriptor_ids=(descriptor_id,), identity_may_change=identity_may_change,
        deadline=deadline,
    ) as generation:
        try:
            yield generation
        except BaseException:
            kept = not identity_may_change or descriptor_id in _EXTERNAL_DESCRIPTOR_IDS
            try:
                kept = kept or unchanged()
            except Exception:  # noqa: BLE001 - a name that cannot be observed counts as changed
                kept = False
            finally:
                if not kept:
                    invalidate_identity_catalogue(vault_root)
            raise


class _FileEffect:
    """Whether a held file effect has happened inside an owner scope."""

    __slots__ = ("done",)

    def __init__(self) -> None:
        self.done = False

    def attempt(self, call: Callable[[], held_fs.HeldResult[_T]], unchanged: Callable[[], bool]) -> held_fs.HeldResult[_T]:
        """Run the native call that makes a name. It can also fail after the name is there, so a call that fails counts as
        done, unless ``unchanged`` shows that it made none. A lasting refusal thus does not cost a walk for each try."""
        before, self.done = self.done, True
        result = call()
        if not result.ok:
            with suppress(Exception):  # a name that cannot be observed counts as changed
                self.done = before or not unchanged()
        return result


@contextmanager
def _effect_registered_or_dropped(
    vault_root: Path, *, applies: bool, drop_on_return: bool = False
) -> Iterator[_FileEffect]:
    """Drop the warm inventory when a scope raises after its file effect and before registration.

    A check after the effect, or the registration itself, can still raise. The new name then holds
    a private file that the inventory lacks, so the inventory and the scope's logged names cannot
    be trusted. External-state names never enter the inventory.

    A scope that reports a refusal by returning, or that can end with names it has not registered,
    sets ``drop_on_return``: its normal exit drops the inventory too while ``effect.done`` is set, so
    it clears ``done`` once it has registered the names.
    """
    effect = _FileEffect()
    try:
        yield effect
    except BaseException:
        if applies and effect.done:
            invalidate_identity_catalogue(vault_root)
        raise
    if applies and drop_on_return and effect.done:
        invalidate_identity_catalogue(vault_root)


def _name_holds(
    filesystem: held_fs.HeldFilesystem, parent: held_fs.HeldDirectory, leaf: str,
    identity: held_fs.StableIdentity | None,
) -> bool:
    """Whether ``leaf`` holds the file ``identity`` names, or no entry when ``identity`` is None."""
    found = filesystem.file(parent, leaf, access="identity")
    if not found.ok and found.error is not None and found.error.code == "MISSING":
        return identity is None
    with found.require() as held:
        return identity is not None and held_fs._same_file_identity(held.identity, identity)


def owner_authorized(descriptor_id: str) -> bool:
    """Whether the current dispatcher scope owns exactly this descriptor."""

    authority = _ACTIVE_OWNER_AUTHORITY.get()
    return bool(
        authority is not None
        and authority._seal is _OWNER_AUTHORITY_SEAL
        and descriptor_id in authority._descriptor_ids
    )


def _sqlite_family(name: str) -> tuple[str, ...]:
    return tuple(f"{name}{suffix}" for suffix in _SQLITE_SUFFIXES)


# restic reads globs. Use the same stems and sidecars the registry uses to name these rebuildable files.
CATALOGUE_BACKUP_EXCLUDE_NAMES = (
    *_sqlite_family(f"{_LEXICAL_STAGED_PREFIX}*{_LEXICAL_STAGED_SUFFIX}"),
    *_sqlite_family(f"{_LEXICAL_REBUILD_PREFIX}*{_LEXICAL_REBUILD_SUFFIX}"),
)
FACE_INDEX_NAMES = _sqlite_family(FACE_INDEX_PATH)
# A pending kept copy of fixity (an operator's offer or a failed repair) holds an original's full bytes, which the backup
# already holds in their place. The folder and suffix are `original_fixity.STORE_DIRNAME` and its kept-copy suffix;
# tests/test_cell_original_offer.py pins both. cellctl keeps a mirror, as it does for the face index.
ORIGINAL_KEPT_COPY_NAMES = ("original-fixity/*.kept",)


_REGISTRY = (
    InternalStateDescriptor(
        ORIGINAL_POOL_DESCRIPTOR_ID, ORIGINAL_POOL_OWNER, StatePlacement.VAULT_CANONICAL,
        trees=(ORIGINAL_POOL_DIRNAME.casefold(),),
    ),
    InternalStateDescriptor(
        "served-context", "served_context", StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        # What each turn was given. No rebuild knows a past turn.
        kept=(".served-context.sqlite",),
        answers=True,
        exact=_sqlite_family(".served-context.sqlite"),
    ),
    InternalStateDescriptor(
        "read-door-shadow", "read_door_shadow", StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        # Which commands the service took back after a confirmed wrong reply. A door that starts again has to know it.
        kept=(".read-door-shadow.sqlite",),
        exact=_sqlite_family(".read-door-shadow.sqlite"),
    ),
    InternalStateDescriptor(
        "brief-watermarks", "brief_watermarks", StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        # What each reader last saw of a brief. No rebuild knows a past read.
        kept=(".brief-watermarks.sqlite",),
        exact=_sqlite_family(".brief-watermarks.sqlite"),
    ),
    InternalStateDescriptor(
        "record-words", "record_word_index", StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=_sqlite_family(".record-words.sqlite"),
    ),
    InternalStateDescriptor(
        "row-names", "row_name_index", StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=_sqlite_family(".row-names.sqlite"),
    ),
    InternalStateDescriptor(
        "source-corrections", "source_corrections", StatePlacement.VAULT_CANONICAL,
        trees=("_sources/corrections",),
    ),
    InternalStateDescriptor(
        "source-imports", "source_imports", StatePlacement.VAULT_CANONICAL,
        about_one=True,
        vault_store=True,
        trees=("_sources/imports",),
    ),
    InternalStateDescriptor(
        "source-import-intents", "source_imports", StatePlacement.EXTERNAL_STATE,
        about_one=True,
        rebuildable=False,
        trees=("source-import-intents",),
    ),
    InternalStateDescriptor(
        "face-index", "face_store", StatePlacement.EXTERNAL_STATE,
        about_one=True,
        rebuildable=True,
        # It also holds the face setting and the owner's consent, which a re-scan cannot give back (`face_store`).
        kept=(FACE_INDEX_PATH,),
        exact=FACE_INDEX_NAMES,
    ),
    InternalStateDescriptor(
        "face-people", "face_store", StatePlacement.EXTERNAL_STATE,
        about_one=True,
        rebuildable=False,
        exact=_sqlite_family(FACE_PEOPLE_PATH),
    ),
    InternalStateDescriptor(
        "face-deletion", "face_store", StatePlacement.EXTERNAL_STATE,
        rebuildable=False,
        trees=(FACE_DELETION_DIRNAME,),
    ),
    # Strangers' voiceprints: rebuildable, so no backup carries them and a restore keeps prints off (design D7).
    InternalStateDescriptor(
        "voice-prints", "voice_prints", StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        trees=(VOICE_PRINTS_DIRNAME,),
    ),
    InternalStateDescriptor(
        "source-custody", "source_custody", StatePlacement.VAULT_CANONICAL,
        about_one=True,
        vault_store=True,
        trees=("_sources/custody",),
    ),
    InternalStateDescriptor(
        "generated-fragments", "generated_fragment_store", StatePlacement.VAULT_CANONICAL,
        vault_store=True,
        trees=("_sources/generated",),
    ),
    InternalStateDescriptor(
        "generated-fragments-index", "generated_fragment_store", StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=_sqlite_family(".generated-fragments.sqlite"),
    ),
    InternalStateDescriptor(
        "compiled-history", "compiled_history", StatePlacement.VAULT_CANONICAL,
        vault_store=True,
        trees=("_compiled",),
    ),
    InternalStateDescriptor(
        RELATIONS_FILE_DESCRIPTOR_ID, "vault_store.relationships", StatePlacement.VAULT_CANONICAL,
        leaf_patterns=(re.compile(r".+\.md" + re.escape(RELATIONS_FILE_SUFFIX)),),
    ),
    InternalStateDescriptor(
        LAYOUT_RECORD_DESCRIPTOR_ID, "layout", StatePlacement.VAULT_CANONICAL,
        # Both records belong to layout. The bulk prior-path map contains every moved page's name.
        vault_store=True,
        exact=(LAYOUT_RECORD_PATH, LAYOUT_WRAPPER_RECORD_PATH, _RELAYOUT_RECORD_PATH,
               managed_join(_RELAYOUT_RECORD_PATH, layout=Layout.NESTED).casefold()),
    ),
    InternalStateDescriptor(
        CONNECTOR_BOUNDARY_DESCRIPTOR_ID,
        "governance.connector_boundary",
        StatePlacement.VAULT_CANONICAL,
        exact=(CONNECTOR_BOUNDARY_REQUIREMENT_NAME,),
    ),
    InternalStateDescriptor(
        "governance-tree",
        "governance.tool",
        StatePlacement.VAULT_CANONICAL,
        "govern_memory",
        trees=("_governance",),
    ),
    InternalStateDescriptor(
        "consolidation-tree",
        "consolidation.future",
        StatePlacement.VAULT_CANONICAL,
        authority_enabled=False,
        trees=("_consolidation",),
    ),
    InternalStateDescriptor(
        "governance-store",
        "governance.store",
        StatePlacement.EXTERNAL_STATE,
        # Only the compiled policy rebuilds from `_Governance`. The file also keeps state that nothing else records:
        # the receipt chain head and its key, withhold tokens and their signing key, grants, proposals and journals
        # (schema v3), and authorization sessions (schema v4).
        rebuildable=False,
        exact=_sqlite_family(".governance.sqlite"),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "embeddings-store",
        "embedding_index",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=(*_sqlite_family(".embeddings.sqlite"), ".embeddings.active"),
        patterns=(_EMBEDDINGS_SPACE_RE,),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "clip-store",
        "clip_index",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=_sqlite_family(".clip.sqlite"),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "lexical-store",
        "lexstore",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=_sqlite_family(".lexical.sqlite"),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "graph-store",
        "epistemic_graph",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=_sqlite_family(".graph.sqlite"),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "claims-store",
        "claims",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=_sqlite_family(".claims.sqlite"),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "references-store",
        "references.legacy",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        authority_enabled=False,
        exact=_sqlite_family(".references.sqlite"),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "refs-store",
        "memory_refs",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=_sqlite_family(".refs.sqlite"),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "freshness-store",
        "freshness.legacy",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        authority_enabled=False,
        exact=_sqlite_family(".freshness.sqlite"),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "deferred-index-store",
        "deferred_index",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        # The queue also holds debts and review rows of accepted saves, which no file of the vault names.
        kept=(".deferred-index.sqlite",),
        exact=(
            *_sqlite_family(".deferred-index.sqlite"),
            *_sqlite_family(".deferred_index.sqlite"),
            ".deferred-index.json",
        ),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "media-jobs-store",
        "media_jobs",
        StatePlacement.EXTERNAL_STATE,
        about_one=True,
        exact=(
            *_sqlite_family(".media-jobs.sqlite"),
            *_sqlite_family(".media_jobs.sqlite"),
            ".media-jobs.json",
            ".media-worker.lock",
        ),
        migrates_from_vault=True,
        rebuildable=False,
    ),
    InternalStateDescriptor(
        "media-previews",
        "media_previews",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        trees=(MEDIA_PREVIEWS_DIRNAME,),
    ),
    InternalStateDescriptor(
        "maintenance-jobs-store",
        "maintenance_jobs",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        # The receipts of finished jobs, and the evidence that a job held back.
        kept=(".maintenance-jobs.sqlite",),
        exact=_sqlite_family(".maintenance-jobs.sqlite"),
    ),
    InternalStateDescriptor(
        "write-intake-store",
        "write_intake",
        StatePlacement.EXTERNAL_STATE,
        # Queued saves are not derived: losing the store loses saves the caller was told are held.
        rebuildable=False,
        exact=_sqlite_family(".write-intake.sqlite"),
        trees=(WRITE_INTAKE_INPUTS_DIRNAME,),
    ),
    InternalStateDescriptor(
        "idempotency-store",
        "idempotency",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        # Saved replies: a retry of an old request cannot be answered from the vault.
        kept=(".idempotency.sqlite", ".idempotency.json", ".idempotency.jsonl"),
        answers=True,
        exact=(
            *_sqlite_family(".idempotency.sqlite"),
            ".idempotency.json",
            ".idempotency.jsonl",
        ),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "voice-profile-store",
        "voice_profiles",
        StatePlacement.EXTERNAL_STATE,
        exact=(".voice_profiles.json",),
        migrates_from_vault=True,
        rebuildable=False,
    ),
    InternalStateDescriptor(
        "graph-handoff",
        "graph_sync",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=(
            ".graph-sync.json",
            ".graph-sync-floor.json",
            # The durable recovery clock, reserved for the same reason as its
            # siblings: graph_sync-owned state whose corruption silences an
            # alarm, so it is published atomically through the owner path
            # rather than written in place.
            ".graph-sync-recovery.json",
        ),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "graph-receipts",
        "graph_sync",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        trees=(".graph-commit-receipts",),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "review-state",
        "review_state",
        StatePlacement.EXTERNAL_STATE,
        exact=(".review-state.json",),
        patterns=(_REVIEW_TEMP_RE,),
        migrates_from_vault=True,
        rebuildable=False,
    ),
    InternalStateDescriptor(
        "due-state",
        "due_state",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        # The reminder clocks: when each item was last shown. The projection beside them rebuilds (`due_state`).
        kept=(".due-state-emission.json",),
        exact=(
            ".due-state.json",
            ".due-state-emission.json",
            ".due-state-candidates.json",
        ),
        patterns=(_DUE_TEMP_RE,),
        migrates_from_vault=True,
    ),
    # Born in the external state root, so it has nothing to migrate from the vault.
    InternalStateDescriptor(
        "ownership-review",
        "ownership_rotation",
        StatePlacement.EXTERNAL_STATE,
        exact=(".ownership-asked.jsonl", ".ownership-rotation.json"),
        patterns=(_OWNERSHIP_TEMP_RE,),
        rebuildable=False,
    ),
    # Born in the external state root, so it has nothing to migrate from the vault. The version each
    # connected app was last told about. Rebuilt by recomputation: without the file every app is new on its
    # next call, which records the running version and tells nothing, so a lost file costs one missed notice.
    InternalStateDescriptor(
        "app-update-notices",
        "release_notes",
        StatePlacement.EXTERNAL_STATE,
        exact=(".app-update-notices.json", "..app-update-notices.json.lock"),
        rebuildable=True,
        # What each app was already told, so that it is told once.
        kept=(".app-update-notices.json",),
        patterns=(_APP_UPDATE_NOTICES_TEMP_RE,),
    ),
    # Born in the external state root, so it has nothing to migrate from the vault. While `_access.yaml` has a fault,
    # these rules are the only record of which folders were closed before it.
    InternalStateDescriptor(
        "access-rules",
        "access",
        StatePlacement.EXTERNAL_STATE,
        exact=(".access-rules.json",),
        patterns=(_ACCESS_RULES_TEMP_RE,),
        rebuildable=False,
    ),
    InternalStateDescriptor(
        "lexical-rebuild",
        "lexstore",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        patterns=(_LEXICAL_REBUILD_RE,),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "lexical-staged",
        "lexstore",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        patterns=(_LEXICAL_STAGED_RE,),
    ),
    InternalStateDescriptor(
        "lexical-staged-lock",
        "lexstore",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        exact=(LEXICAL_STAGED_LOCK,),
    ),
    InternalStateDescriptor(
        "lexical-quarantine",
        "lexstore",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        patterns=(_LEXICAL_QUARANTINE_RE,),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "graph-rebuild",
        "epistemic_graph",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        patterns=(_GRAPH_REBUILD_RE,),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "graph-reset",
        "graph_sync",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        tree_patterns=(_GRAPH_RESET_RE,),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "graph-coordination",
        "graph_sync",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        trees=(".graph-coordination",),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "authorization-projections",
        "governance.projections",
        StatePlacement.EXTERNAL_STATE,
        rebuildable=True,
        trees=(".authorization-projections",),
        migrates_from_vault=True,
    ),
    InternalStateDescriptor(
        "collection-store",
        "collection_store",
        StatePlacement.EXTERNAL_CANONICAL,
        # The live structured-collection store. Canonical, so it is not in
        # the machine-local migration set; its in-vault replica and mode
        # marker are vault-canonical and are reserved by their own phase.
        # Derived collections' rows sit beside it and rebuild from its import log.
        exact=(*_sqlite_family("collections.sqlite"), *_sqlite_family("collections-derived.sqlite")),
        # A reverse export keeps the retired store as evidence that no host adopts.
        patterns=(_COLLECTION_EXPORTED_RE,),
        rebuildable=False,
    ),
    InternalStateDescriptor(
        "writer-lease-coordinator",
        "cell_lease",
        StatePlacement.EXTERNAL_CANONICAL,
        # A Cloud cell's embedded writer-lease coordinator. Its store fence must survive with the
        # store it guards: a fresh database lets only a generation-1 marker cut a fence, so a
        # backup that dropped it would refuse every store at generation 2 or later.
        exact=_sqlite_family("writer-leases.sqlite"),
        rebuildable=False,
    ),
    InternalStateDescriptor(
        "collection-archive",
        "collection_store.conversion",
        StatePlacement.EXTERNAL_CANONICAL,
        # The item files that a summary conversion retired from the vault, each copy verified,
        # beside the store that now holds their rows, and the collections cutover's run records
        # under ``cutover/``. Canonical evidence: no reset touches it.
        trees=(".collection-archive",),
        rebuildable=False,
    ),
    InternalStateDescriptor(
        REPLICA_DESCRIPTOR_ID,
        "collection_store.replica",
        StatePlacement.VAULT_CANONICAL,
        trees=("_collections",),
    ),
    InternalStateDescriptor(
        "procedure-approvals",
        "procedure_approval.ledger",
        StatePlacement.VAULT_CANONICAL,
        # Only the owner-only `approve_procedure` operation writes this tree, so no
        # generic, import, capture, move or recovery route can mint an approval.
        "approve_procedure",
        trees=("_approvals",),
    ),
    InternalStateDescriptor(
        "procedure-approval-key",
        "procedure_approval.key",
        StatePlacement.EXTERNAL_CANONICAL,
        # The per-owner HMAC key that makes ledger entries authentic. Canonical and
        # outside the vault, so a copied vault carries entries that fail their MAC
        # and nothing that resets, wipes or migrates machine-local state may touch it.
        exact=("procedure-approval.key",),
        rebuildable=False,
    ),
    InternalStateDescriptor(
        "batch-workspace",
        "vault.batch",
        StatePlacement.TARGET_ADJACENT,
        # Machine-local by nature, but its members stage the note they
        # install and follow that note (atomic same-volume rename), so the
        # placement suite exempts it from the constructor walk.
        component_tree_patterns=(_BATCH_WORKSPACE_RE,),
    ),
    InternalStateDescriptor(
        UPLOAD_STAGE_DESCRIPTOR_ID,
        "upload_stage",
        StatePlacement.TARGET_ADJACENT,
        # Machine-local scratch that must share the vault's volume: the commit renames a stage into its
        # batch workspace and the destination, so it follows the content and never the external root.
        trees=(UPLOAD_STAGE_DIRNAME.casefold(),),
    ),
    InternalStateDescriptor(
        "held-publication",
        "held_fs",
        StatePlacement.TARGET_ADJACENT,
        # Machine-local by nature; a publish temp is a leaf under the retained
        # parent of whatever is being published, so it follows state to the
        # external root automatically and follows content into the vault.
        leaf_patterns=(_HELD_PUBLICATION_RE,),
    ),
    InternalStateDescriptor(
        "held-probe",
        "held_fs",
        StatePlacement.TARGET_ADJACENT,
        # A capability probe's scratch in the root it tests, which can lie inside the
        # managed root; it exists only while the probe runs. Every vault scan skips these
        # names, so they are reserved at any depth and no write can place content there.
        component_tree_patterns=(held_fs.PROBE_ENTRY_RE,),
    ),
    InternalStateDescriptor(
        "collection-publication",
        "collection_store.views",
        StatePlacement.TARGET_ADJACENT,
        leaf_patterns=(_COLLECTION_PUBLICATION_RE,),
    ),
    InternalStateDescriptor(
        "collection-snapshot",
        "collection_store.replica",
        StatePlacement.TARGET_ADJACENT,
        leaf_patterns=(_COLLECTION_SNAPSHOT_RE,),
    ),
    InternalStateDescriptor(
        "collection-audit-spool",
        "collection_store.legacy",
        StatePlacement.TARGET_ADJACENT,
        leaf_patterns=(_COLLECTION_AUDIT_SPOOL_RE,),
    ),
    InternalStateDescriptor(
        "collection-migration",
        "collection_store.migration",
        StatePlacement.TARGET_ADJACENT,
        # Bounded recovery scratch: the one retained migration staging directory beside
        # the live store it becomes. A new prepare replaces it; a finished cutover removes it.
        component_tree_patterns=(_COLLECTION_MIGRATION_RE,),
    ),
)

_DESCRIPTOR_BY_ID = MappingProxyType({descriptor.id: descriptor for descriptor in _REGISTRY})
#: Families whose files live under the external state root. Owner I/O refuses an in-vault target for one
#: (`_require_owner_placement`) and the inventory walks only the KB, so their writes change no KB name.
_EXTERNAL_DESCRIPTOR_IDS = frozenset(
    descriptor.id
    for descriptor in _REGISTRY
    if descriptor.placement in (StatePlacement.EXTERNAL_STATE, StatePlacement.EXTERNAL_CANONICAL)
)


def _roles(*values: tuple[str, str, str]) -> tuple[PathRole, ...]:
    return tuple(PathRole(*value) for value in values)


def _reference_roles(*values: tuple[str, str, str]) -> tuple[PathRole, ...]:
    """Roles declared for error echo only, outside reserved preflight (see `PathRole.preflight`)."""
    return tuple(PathRole(*value, preflight=False) for value in values)


_COMMAND_PATH_ROLES = MappingProxyType(
    {
        "fetch": _roles(("id", "source", "path-or-ref")),
        "find": _roles(("relation_of", "selector", "path-or-ref")),
        "suggest_links": _roles(("path", "source", "path-or-ref")),
        "graph_context": _roles(
            ("path", "source", "path-or-ref"),
            ("unit_ref", "source", "ref"),
        ),
        "suggest_relations": _roles(("path", "source", "path-or-ref")),
        "overview": _roles(("path", "source", "path")),
        "manage_faces": _roles(("page", "source", "path")),
        "adopt": _roles(
            ("path", "external-source", "external-path"),
            ("manifest_path", "external-selector", "external-path"),
            ("selected_paths", "external-selector", "external-path-list"),
        ),
        "provenance_report": _roles(("path", "source", "path-or-ref")),
        "propose_compilation": _roles(("sources", "source", "path-or-ref-list")),
        "get": _roles(("path", "source", "path-or-ref")),
        "edit": _roles(("path", "source-destination", "path")),
        "observe_memory": _roles(
            ("path", "source-destination", "path"),
            ("unit_ref", "source", "ref"),
        ),
        "replace": _roles(
            ("old_path", "source", "path"),
            ("sources", "source", "path-or-ref-list"),
        ),
        "note": _roles(("sources", "source", "path-or-ref-list")),
        "link": _reference_roles(("ref", "source", "path-or-ref")),
        "query_data": _roles(("path", "dataset", "path")),
        "create_file": _roles(("path", "destination", "path")),
        "list_directory": _roles(("path", "recursive-source", "path")),
        "move_file": _roles(
            ("old_path", "source", "path"),
            ("new_path", "destination", "path"),
        ),
        "delete": _roles(("path", "recursive-source", "path")),
        "append_to_file": _roles(("path", "source-destination", "path")),
        "recover_from_trash": _roles(
            ("trash_path", "recovery-source", "path"),
            ("restore_path", "recovery-destination", "path"),
        ),
        "list_inbound_links": _roles(("target", "source", "path-or-ref")),
        "record_memory": _roles(
            ("collection", "selector", "path-or-ref"),
            ("manifest_path", "destination", "path"),
        ),
        "plan_memory": _roles(
            ("collection", "selector", "path-or-ref"),
            ("manifest_path", "destination", "path"),
        ),
        "get_video_frames": _roles(("path", "media-source", "path")),
        "ask_memory": _roles(("relation_of", "selector", "path-or-ref")),
        "read_memory": _roles(
            ("path", "source", "path-or-ref"),
            ("unit_ref", "source", "ref"),
        ),
        "browse_memory": _roles(("path", "recursive-source", "path")),
        "remember": _roles(("sources", "source", "path-or-ref-list")),
        "edit_memory": _roles(("path", "source-destination", "path")),
        "replace_memory": (
            *_roles(("old_path", "source", "path"), ("sources", "source", "path-or-ref-list")),
            PathRole("by", "source", "path", bound_on_arrival=True),
        ),
        "read_guarded_note": _roles(("path", "source", "path-or-ref")),
        "create_guarded_note": _roles(("sources", "source", "path-or-ref-list")),
        "supersede_guarded_note": _roles(
            ("path", "source", "path-or-ref"),
            ("sources", "source", "path-or-ref-list"),
        ),
        "set_guarded_note_status": _roles(("path", "source-destination", "path-or-ref")),
        "compile_source": _roles(("sources", "source", "path-or-ref-list")),
        "preserve_artifacts": _roles(("files", "external-source", "external-artifacts")),
        "process_media": _roles(
            ("path", "media-source", "path"),
            ("paths", "media-source", "path-list"),
        ),
        "review_memory": _roles(
            ("path", "source", "path-or-ref"),
            ("ref", "source", "ref"),
            ("sources", "source", "path-or-ref-list"),
        ),
        "review_item_context": _roles(("ref", "source", "ref")),
        "triage_memory": (
            *_roles(("ref", "source-destination", "ref")),
            *_reference_roles(("source_path", "source", "path")),
        ),
        "connect_memory": _roles(
            ("path", "source", "path-or-ref"),
            ("target", "source", "path-or-ref"),
            ("unit_ref", "source", "ref"),
            ("ref", "source", "ref"),
        ),
        "adopt_vault": _roles(
            ("path", "external-source", "external-path"),
            ("manifest_path", "external-selector", "external-path"),
            ("selected_paths", "external-selector", "external-path-list"),
        ),
        "adoption_studio": (
            PathRole("path", "external-source", "external-path"),
            # An include rule object is {path, source_kind?, domain?, ...}; see `adoption_run._rule_key`.
            PathRole(
                "include", "external-selector", "external-path-list", object_path_field="path"
            ),
            *_roles(
                ("exclude", "external-selector", "external-path-list"),
                ("only_paths", "external-selector", "external-path-list"),
                ("sources", "source", "path-or-ref-list"),
                ("ref", "source", "ref"),
            ),
            *_reference_roles(("paths", "external-selector", "external-path-list")),
        ),
        "maintain_memory": _reference_roles(
            ("collection", "selector", "path-or-ref"),
            ("refs", "source", "path-or-ref-list"),
            ("paths", "source", "path-list"),
        ),
        "govern_memory": _roles(
            ("selector_paths", "policy-selector", "path-list"),
            ("path", "source", "path-or-ref"),
            ("paths", "source", "path-or-ref-list"),
        ),
        "manage_memory_file": _roles(
            ("path", "source-destination", "path"),
            ("old_path", "source", "path"),
            ("new_path", "destination", "path"),
            ("trash_path", "recovery-source", "path"),
            ("restore_path", "recovery-destination", "path"),
        ),
        "query_dataset": _roles(("path", "dataset", "path")),
        "read_media": _roles(
            ("path", "media-source", "path"),
            ("paths", "media-source", "path-list"),
        ),
    }
)


def internal_state_registry() -> tuple[InternalStateDescriptor, ...]:
    """Return the immutable version-1 descriptor registry."""

    return _REGISTRY


def external_state_descriptors() -> tuple[InternalStateDescriptor, ...]:
    """The families whose canonical home is the external per-vault state root.

    This classification, not a hand-copied name list, places a new family under
    the state root the moment it is registered. The one-time migration and the
    doctor leftover scan cover only the families that set ``migrates_from_vault``,
    because only those families ever lived inside the vault.
    """

    return tuple(
        descriptor
        for descriptor in _REGISTRY
        if descriptor.placement is StatePlacement.EXTERNAL_STATE
    )


def external_canonical_descriptors() -> tuple[InternalStateDescriptor, ...]:
    """Canonical families under the external state root.

    They share the state root and its resolver seam with external state, but
    nothing that rebuilds, resets, wipes or migrates machine-local state may
    touch them.
    """

    return tuple(
        descriptor
        for descriptor in _REGISTRY
        if descriptor.placement is StatePlacement.EXTERNAL_CANONICAL
    )


def non_rebuildable_state_descriptors() -> tuple[InternalStateDescriptor, ...]:
    """The external families whose files hold information that nothing else records.

    A backup of the machine-local state stages exactly these. Every other external family is an index, a cache
    or a queue that the product rebuilds, so a backup that carried it would only cost space.
    """

    return tuple(
        descriptor
        for descriptor in _REGISTRY
        if descriptor.placement in (StatePlacement.EXTERNAL_STATE, StatePlacement.EXTERNAL_CANONICAL)
        and descriptor.rebuildable is False
    )


def state_target_descriptor_id(vault_root: Path, target: Path) -> str | None:
    """Classify one absolute private-state target against its placement anchor.

    Vault-relative names and external state-root names classify through the
    same closed registry, so a consumer deciding "is this my owner-bound
    store?" gives the same answer wherever the placement seam put the file.
    Returns ``None`` for a target under neither anchor or with no reserved
    classification.
    """

    root = Path(os.path.abspath(vault_root))
    resolved = Path(os.path.abspath(target))
    from . import state_paths

    # Check the state-dir anchor first because it is the declared external
    # placement seam. state_paths already refuses any resolved overlap with
    # the vault before this classification can reach owner I/O.
    for anchor in (
        Path(os.path.abspath(state_paths.vault_state_dir(vault_root))),
        root,
    ):
        try:
            relative = resolved.relative_to(anchor)
        except ValueError:
            continue
        return classify_logical(relative.as_posix()).descriptor_id
    return None


def state_target_is_external(vault_root: Path, target: Path) -> bool:
    """Whether one private target lives under the external per-vault state root.

    Owner subsystems use this to skip the vault-alias identity-publication
    ritual for stores the placement seam moved out of the vault: no
    KB-relative spelling can reach them, so there is no alias to defend.
    """

    try:
        return _owner_anchor(vault_root, target, operation="placement probe").external
    except RuntimeError:
        return False


@dataclass(frozen=True, slots=True)
class _OwnerRoute:
    """One owner target's logical classification and held traversal route."""

    trust_root: Path
    held_relative: Path
    logical_relative: Path
    external: bool

    def __post_init__(self) -> None:
        if not self.trust_root.is_absolute():
            raise RuntimeError("private owner route root is not absolute")
        for relative in (self.held_relative, self.logical_relative):
            if relative.is_absolute() or ".." in relative.parts:
                raise RuntimeError("private owner route relative is unsafe")
        if self.external:
            if (
                len(self.held_relative.parts) < 2
                or self.held_relative.parts[1:] != self.logical_relative.parts
            ):
                raise RuntimeError("private external owner route is inconsistent")
        elif self.held_relative != self.logical_relative:
            raise RuntimeError("private vault owner route is inconsistent")

    @property
    def target(self) -> Path:
        return self.trust_root / self.held_relative


def _owner_anchor(
    vault_root: Path,
    target: Path,
    *,
    operation: str,
) -> _OwnerRoute:
    """Resolve one private target to its logical and physical owner route.

    Machine-local families live under ``state_paths.vault_state_dir`` (the
    single placement seam); every other reserved family remains vault-relative.
    Both spellings classify through the same closed registry — external names
    are bare (no KB prefix), which :func:`classify_logical` accepts — so the
    name authority does not fork when the placement does.

    External files are held from the shared state root through their named
    per-vault state directory, rather than by acquiring that directory itself.
    This keeps a root-level external leaf's parent named across a rename and
    recreate exchange. Identity *coordination* stays keyed on the vault root
    either way; owner-identity *publication* remains skipped for external
    targets because no KB-relative spelling can reach them.
    """

    root = Path(os.path.abspath(vault_root))
    resolved = Path(os.path.abspath(target))
    from . import state_paths

    # Check the state-dir anchor first because it is the declared external
    # placement seam. state_paths has already rejected any resolved overlap
    # with the vault before an owner can open this anchor.
    state_dir = Path(os.path.abspath(state_paths.vault_state_dir(vault_root)))
    try:
        relative = resolved.relative_to(state_dir)
    except ValueError:
        pass
    else:
        external = True
        _require_owner_placement(relative, external=external, operation=operation)
        route = _OwnerRoute(
            trust_root=state_dir.parent,
            held_relative=Path(state_dir.name) / relative,
            logical_relative=relative,
            external=True,
        )
        if route.held_relative.parts[0] != state_dir.name or route.target != resolved:
            raise RuntimeError("private external owner route does not reach its target")
        return route
    try:
        relative = resolved.relative_to(root)
    except ValueError as error:
        raise RuntimeError(f"private {operation} target is outside the vault") from error
    external = False
    _require_owner_placement(relative, external=external, operation=operation)
    route = _OwnerRoute(
        trust_root=root,
        held_relative=relative,
        logical_relative=relative,
        external=False,
    )
    if route.target != resolved:
        raise RuntimeError("private vault owner route does not reach its target")
    return route


def _require_owner_placement(relative: Path, *, external: bool, operation: str) -> None:
    """Make the registry's declared placement authoritative at owner I/O."""

    classification = classify_logical(relative.as_posix())
    if classification.disposition is not PathDisposition.RESERVED:
        return
    descriptor_id = classification.descriptor_id
    descriptor = _DESCRIPTOR_BY_ID.get(descriptor_id or "")
    if descriptor is None:
        raise RuntimeError(f"private {operation} target has no registered placement")
    if descriptor.placement is StatePlacement.TARGET_ADJACENT:
        return
    expected_external = descriptor.placement in (
        StatePlacement.EXTERNAL_STATE,
        StatePlacement.EXTERNAL_CANONICAL,
    )
    if external != expected_external:
        raise RuntimeError(
            f"private {operation} target violates descriptor placement "
            f"{descriptor.placement.value}"
        )


@contextmanager
def _owner_authority_scope(command_name: str) -> Iterator[None]:
    """Install the closed authority owned by one dispatcher command invocation."""

    descriptor_ids = frozenset(
        descriptor.id
        for descriptor in _REGISTRY
        if descriptor.authority_enabled and descriptor.owning_command == command_name
    )
    if not descriptor_ids:
        yield
        return
    authority = _OwnerAuthority(_OWNER_AUTHORITY_SEAL, descriptor_ids)
    token = _ACTIVE_OWNER_AUTHORITY.set(authority)
    try:
        yield
    finally:
        _ACTIVE_OWNER_AUTHORITY.reset(token)


@contextmanager
def _subsystem_authority_scope(owner: str) -> Iterator[None]:
    """Install the exact closed authority for one registered private owner."""

    descriptor_ids = frozenset(
        descriptor.id
        for descriptor in _REGISTRY
        if descriptor.authority_enabled
        and descriptor.owning_command is None
        and descriptor.owner == owner
    )
    if not descriptor_ids:
        yield
        return
    authority = _OwnerAuthority(_OWNER_AUTHORITY_SEAL, descriptor_ids)
    token = _ACTIVE_OWNER_AUTHORITY.set(authority)
    try:
        yield
    finally:
        _ACTIVE_OWNER_AUTHORITY.reset(token)


def path_roles_for_command(command_name: str) -> tuple[PathRole, ...]:
    """Return the immutable path/ref roles for one canonical or product route."""

    return _COMMAND_PATH_ROLES.get(command_name, ())


def reference_values(role: PathRole, value: object) -> tuple[str, ...]:
    """The paths and refs that one role's value carries, and nothing else.

    Unlike `_role_values`, which feeds preflight only the vault-relative paths,
    this keeps refs and external paths: each is something the caller named.
    A list item counts when it is a string, or the `object_path_field` of an
    object. The other fields of an object, and an artifact handle (a client
    file record), are free text and never count.
    """
    if role.value_kind == "external-artifacts":
        return ()
    listed = role.value_kind.endswith("-list") and isinstance(value, (list, tuple))
    found: list[str] = []
    for item in value if listed else (value,):
        if isinstance(item, Mapping) and role.object_path_field is not None:
            item = item.get(role.object_path_field)
        if isinstance(item, str):
            found.append(item)
    return tuple(found)


def _role_values(role: PathRole, value: object) -> tuple[object, ...]:
    if value is None or role.value_kind.startswith("external-"):
        return ()
    if role.value_kind == "ref":
        return ()
    if role.value_kind.endswith("-list") or role.value_kind == "path-list":
        if not isinstance(value, (list, tuple)):
            return ()
        return tuple(value)
    return (value,)


def _reserved_after_bounded_dot_collapse(value: object) -> PathClassification | None:
    """Route a latent reserved alias without accepting a non-canonical path.

    The pure classifier continues to reject every dot segment.  Dispatcher
    routing additionally needs to recognize ``Notes/../_Governance`` before a
    leaf or lease is reached, while leaving ``../outside`` to the owning leaf's
    stable outside-vault error.  Collapse only within the KB-relative boundary;
    an attempted escape has no reserved routing result.
    """

    if not isinstance(value, (str, os.PathLike)):
        return None
    raw = os.fspath(value)
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        return None
    text = unicode_forms.normalize("NFKC", raw).replace("\\", "/")
    if text.startswith("/") or _DRIVE_RE.match(text) or ":" in text:
        return None
    parts = text.split("/")
    if not parts or any(not part for part in parts):
        return None
    below = managed_split_parts(parts, key=_fold)
    if below is not None:
        parts = list(below)
    collapsed: list[str] = []
    for part in parts:
        if part == ".":
            continue
        if part == "..":
            if not collapsed:
                return None
            collapsed.pop()
            continue
        collapsed.append(part)
    if not collapsed:
        return None
    routed = classify_logical("/".join(collapsed))
    return routed if routed.disposition is PathDisposition.RESERVED else None


def reserved_preflight(command: object, kwargs: Mapping[str, object]) -> ReservedPathHit | None:
    """Run existence-independent logical routing before dispatch or lease work.

    Canonical references are classified after trusted reference resolution.  This
    function never opens the reference index and therefore cannot turn preflight
    into an existence oracle.
    """

    from . import memory_refs

    roles = getattr(command, "path_roles", ())
    for role in roles:
        if not isinstance(role, PathRole) or not role.preflight or role.argument not in kwargs:
            continue
        for value in _role_values(role, kwargs[role.argument]):
            if isinstance(value, str) and memory_refs.names_reference(value):
                continue
            classified = classify_logical(value)
            if classified.disposition is PathDisposition.RESERVED:
                return ReservedPathHit(role, classified)
            if classified.disposition is PathDisposition.INVALID:
                collapsed = _reserved_after_bounded_dot_collapse(value)
                if collapsed is not None:
                    return ReservedPathHit(role, collapsed)
    return None


def mutation_refusal(hit: ReservedPathHit):
    """The spelling-only refusal shared by dispatch and write intake."""
    from .cli_ops import OpError

    return OpError(
        "RESERVED_PATH", "path is reserved for its owning subsystem",
        mutation_remediation(hit.classification.descriptor_id),
    )


def mutation_remediation(descriptor_id: str | None) -> str:
    descriptor = next(
        (descriptor for descriptor in _REGISTRY if descriptor.id == descriptor_id),
        None,
    )
    if descriptor is not None and descriptor.owning_command == "govern_memory":
        return "Use govern_memory's reviewed governance lifecycle."
    if descriptor is not None and descriptor.owning_command == "consolidate_memory":
        return "No public command owns consolidation state until consolidate_memory ships."
    if descriptor is not None and descriptor.owning_command == "approve_procedure":
        return "Only the owner approves a procedure, through approve_procedure. No file route writes approvals."
    return "Use the owning subsystem's bounded control operation."


def _leaf_spelling(value: object, *, physical: bool = False) -> tuple[str, str]:
    classified = classify_logical(value)
    if classified.disposition is PathDisposition.RESERVED:
        raise ReservedPathLeafError("RESERVED_PATH")
    if classified.disposition is PathDisposition.INVALID:
        raise ReservedPathLeafError("UNSAFE_PATH")
    assert isinstance(value, (str, os.PathLike))
    spelling = os.fspath(value)
    if not physical:
        if kept_as_written(spelling):
            # Only the name found on disk (`physical=True`) opens such a file. A path the caller spelled never
            # opens or creates one, so no writer makes a name that today's naming rule refuses.
            raise ReservedPathLeafError("UNSAFE_PATH")
        spelling = unicode_forms.normalize("NFKC", spelling)
    relative = spelling.replace("\\", "/")
    parent, separator, leaf = relative.rpartition("/")
    if not separator:
        parent, leaf = ".", relative
    if not leaf:
        raise ReservedPathLeafError("UNSAFE_PATH")
    return parent, leaf


def _source_leaf_spelling(value: object, *, physical: bool) -> tuple[str, str]:
    """Parse observed source names; their caller must witness literal colon entries."""
    if not physical:
        return _leaf_spelling(value)
    classified = _classify_logical(value, allow_colon=True)
    if classified.disposition is PathDisposition.RESERVED:
        raise ReservedPathLeafError("RESERVED_PATH")
    if classified.disposition is PathDisposition.INVALID:
        raise ReservedPathLeafError("UNSAFE_PATH")
    assert isinstance(value, (str, os.PathLike))
    relative = os.fspath(value)
    if "\\" in relative:
        # An observed name keeps a backslash as one of its characters, which the vault's separators
        # and Windows cannot keep; reading it as a separator would look for a file that is not there.
        raise ReservedPathLeafError("UNSAFE_PATH")
    parent, separator, leaf = relative.rpartition("/")
    return (parent, leaf) if separator else (".", relative)


def _require_literal_source_entries(
    filesystem: held_fs.HeldFilesystem, parent_path: str, leaf: str,
    parent: held_fs.HeldDirectory, file: held_fs.HeldFile,
) -> None:
    """A colon may name a source only when an exact entry names its held identity."""
    ancestors = () if parent_path == "." else tuple(parent_path.split("/"))
    for index, component in enumerate((*ancestors, leaf)):
        if ":" not in unicode_forms.normalize("NFKC", component):
            continue
        container_path = "/".join(ancestors[:index]) or "."
        with filesystem.parent(container_path).require() as container:
            entries = filesystem.children(
                container, name_filter=lambda name, expected=component: name == expected
            ).require()
            if len(entries) != 1:
                raise ReservedPathLeafError("UNSAFE_PATH")
            if index == len(ancestors):
                identity = file.identity
            elif index == len(ancestors) - 1:
                identity = parent.identity
            else:
                with filesystem.parent("/".join(ancestors[: index + 1])).require() as ancestor:
                    identity = ancestor.identity
            if _identity_key(entries[0].identity) != _identity_key(identity):
                raise ReservedPathLeafError("IDENTITY_CHANGED")


#: Keep the two 10,000-page fixture folders with room for ancestors. Count empty listings
#: and oversized-folder markers as one name so they also have a bound.
_FOLDER_NAME_LIMIT = 32_768


@dataclass(slots=True)
class _FolderListing:
    version: held_fs.FileVersion
    by_leaf: dict[str, tuple[str, ...]] | None
    cost: int


@dataclass(slots=True)
class _FolderListingCache:
    entries: OrderedDict[held_fs.StableIdentity, _FolderListing] = field(default_factory=OrderedDict)
    cost: int = 0

    def lookup(self, version: held_fs.FileVersion) -> _FolderListing | None:
        listing = self.entries.pop(version.identity, None)
        if listing is None:
            return None
        if listing.version != version:
            self.cost -= listing.cost
            return None
        self.entries[version.identity] = listing
        return listing

    def add(self, listing: _FolderListing) -> None:
        while self.cost + listing.cost > _FOLDER_NAME_LIMIT:
            _, oldest = self.entries.popitem(last=False)
            self.cost -= oldest.cost
        self.entries[listing.version.identity] = listing
        self.cost += listing.cost


_FOLDER_LISTINGS: ContextVar[_FolderListingCache | None] = ContextVar(
    "reserved_paths_folder_listings", default=None,
)
#: A folder changed this recently can change again within one timestamp tick, so its version cannot
#: prove a listing current. Two seconds covers the coarsest change-time granularity a vault may sit on.
_SETTLED_FOLDER_NS = 2_000_000_000


@contextmanager
def folder_listing_scope() -> Iterator[None]:
    """Reuse one listing of each unchanged folder to resolve physical names within this scope.

    A build that resolves thousands of pages in one flat folder would otherwise list the folder once
    per page. A listing is reused only while the folder keeps the same held identity and change times,
    and never outside the scope that made it.
    """
    token = _FOLDER_LISTINGS.set(_FolderListingCache())
    try:
        yield
    finally:
        _FOLDER_LISTINGS.reset(token)


def _scoped_leaf_names(
    filesystem: held_fs.HeldFilesystem, parent: held_fs.HeldDirectory, leaf: str,
) -> tuple[tuple[str, ...], held_fs.FileVersion] | None:
    """The matching physical names and the version of their scoped listing."""
    listings = _FOLDER_LISTINGS.get()
    if listings is None:
        return None
    before = filesystem.directory_version(parent)
    if not before.ok:
        return None
    version = before.require()
    kept = listings.lookup(version)
    if kept is not None:
        return None if kept.by_leaf is None else (kept.by_leaf.get(leaf, ()), version)
    if time.time_ns() - max(version.mtime_ns, version.change_time_ns) < _SETTLED_FOLDER_NS:
        return None
    grouped: dict[str, list[str]] = {}
    count = 0
    try:
        for count, name in enumerate(filesystem.iter_names(parent), 1):
            if count > _FOLDER_NAME_LIMIT:
                # Never use a partial listing. The marker avoids another cache
                # fill attempt while calls use the full path at this version.
                listings.add(_FolderListing(version, None, 1))
                return None
            grouped.setdefault(name_key(name), []).append(name)
    except held_fs.HeldFsError:
        return None
    after = filesystem.directory_version(parent)
    if not after.ok or after.require() != version:
        return None
    by_leaf = {key: tuple(names) for key, names in grouped.items()}
    listings.add(_FolderListing(version, by_leaf, max(1, count)))
    return by_leaf.get(leaf, ()), version


def _physical_leaf_candidates(
    filesystem: held_fs.HeldFilesystem,
    parent: held_fs.HeldDirectory,
    leaf: str,
) -> tuple[held_fs.SagaRecord, ...]:
    """Every stable child under `parent` whose `name_key` is `leaf`.

    A byte-exact filesystem (Linux ext4) stores a macOS-origin NFD name and its
    NFKC form as different names, so the exact logical spelling and the actual
    on-disk spelling can diverge -- and, rarer but real, two differently
    normalized physical names can both collapse to the same logical spelling.
    Filter names before acquiring child identities through the alias-safe
    listing primitive. Every matching physical spelling remains eligible,
    so a caller can require exactly one before trusting it.
    """

    scoped = _scoped_leaf_names(filesystem, parent, leaf)
    children = None
    if scoped is not None:
        names, version = scoped
        selected = filesystem.children(parent, names=names)
        after = filesystem.directory_version(parent)
        if after.ok and after.require() == version:
            children = selected
    if children is None:
        children = filesystem.children(
            parent, name_filter=lambda name: name_key(name) == leaf,
        )
    if not children.ok:
        code = children.error.code if children.error is not None else "IO_REFUSED"
        raise ReservedPathLeafError(code)
    return children.require()


def resolve_physical_relative(
    vault_root: Path,
    value: object,
    *,
    identities: IdentityCatalogue | None = None,
) -> str:
    """The vault-relative path that actually names `value`'s on-disk file.

    `value` is ordinarily the NFKC spelling a caller supplied. On a byte-exact
    filesystem that is a different name from a macOS-origin NFD file, so an
    NFKC-only lookup reports MISSING for a page that demonstrably exists. This
    looks in `value`'s parent directory for every physical name whose own NFKC
    form matches `value`'s leaf -- including the leaf itself, when it happens
    to already be the on-disk spelling -- and requires exactly one: refusing
    (`AMBIGUOUS_PATH`) rather than guessing when two physical spellings of the
    same logical name collide, even when one of them is the NFKC-exact name.

    Returns the confirmed physical relative path. Open it downstream with
    `physical=True` -- re-normalizing it to NFKC would undo this resolution.
    This reads no bytes and decides no reserved/private-identity status beyond
    the containing directory; the caller's own generic leaf operation (opened
    against the string this returns) is what enforces that for the file
    itself.
    """

    # Only the leaf participates in this lookup. Normalising a parent could select another folder.
    parent_path, exact_leaf = _leaf_spelling(value, physical=True)
    leaf = name_key(exact_leaf)
    stored = _stored_key(vault_root, parent_path, leaf)
    if stored is not None:
        return stored
    with _generic_identity_catalogue_scope(
        vault_root, value, identities=identities
    ) as current:
        acquired = held_fs.acquire(Path(vault_root))
        if not acquired.ok:
            raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
        with acquired.require() as filesystem:
            parent_result = filesystem.parent(parent_path)
            if not parent_result.ok:
                code = (
                    parent_result.error.code
                    if parent_result.error is not None
                    else "IO_REFUSED"
                )
                raise ReservedPathLeafError(code)
            with parent_result.require() as parent:
                _refuse_private_identity(parent.identity, current)
                _require_current_generic_directory(filesystem, parent)
                matches = _physical_leaf_candidates(filesystem, parent, leaf)
                if not matches:
                    raise ReservedPathLeafError("MISSING")
                if len(matches) > 1:
                    raise ReservedPathLeafError("AMBIGUOUS_PATH")
                # A directory occupies its spelling too. Never redirect a request for it to an equivalent file.
                if matches[0].identity.kind != "file":
                    raise ReservedPathLeafError("MISSING")
                physical_leaf = matches[0].relative_path
                return (
                    physical_leaf
                    if parent_path in ("", ".")
                    else f"{parent_path}/{physical_leaf}"
                )


def _stored_key(vault_root: Path, parent: str, leaf: str) -> str | None:
    """The store key of the page that the path names when the store serves it, else None: look on
    the disk.

    The store holds one spelling of each page, so no physical alias can collide. A page that the
    store serves but lacks is MISSING, as a file that is gone is. The parent stays as given,
    unlike ``read.served_key``: a write door acts on the page it was given, and a held
    parent that is a link is refused in file mode, so a folder link here names no page.
    """
    from .vault_store import read

    rel = leaf if parent == "." else f"{parent}/{leaf}"
    try:
        return rel if read.owned_meta(Path(vault_root), rel) is not None else None
    except FileNotFoundError as error:
        raise ReservedPathLeafError("MISSING") from error


def physical_spelling(
    vault_root: Path, value: object
) -> tuple[str | None, tuple[str, str] | None]:
    """The on-disk spelling of the page `value` names, or why a write door must not act on it.

    Returns `(physical, None)` when exactly one physical name collapses to `value`'s NFKC
    leaf, `(None, ("AMBIGUOUS_PATH", reason))` when more than one does -- even if one of them is
    the NFKC-exact name -- and `(None, None)` for any other lookup outcome: the door's own
    resolution reports a missing or refused path exactly as before. A door that opens
    `physical` with `physical=True` reads and writes that page in place, whatever its spelling.
    """

    try:
        return resolve_physical_relative(vault_root, value), None
    except ReservedPathLeafError as error:
        if error.code == "AMBIGUOUS_PATH":
            return None, (
                "AMBIGUOUS_PATH",
                f"{value} matches more than one on-disk spelling; refusing to guess which",
            )
        return None, None


def physical_spelling_refusal(vault_root: Path, value: object) -> tuple[str, str] | None:
    """Why a write door that cannot act on a page in place must not act on `value`, or ``None``.

    `("AMBIGUOUS_PATH", reason)` when more than one physical name collapses to
    `value`'s NFKC leaf, even if one of them is the NFKC-exact name, and
    `("NON_CANONICAL_NAME", reason)` when the one physical name is not its own
    NFKC form. Renaming it would be a write, and a door resolves its path
    before validation, authorization and any dry run, so the door refuses and
    `move_file` onto the same path is the governed way to canonicalize. Any
    other lookup outcome is ``None``: the door's own resolution reports a
    missing or refused path exactly as before.
    """

    physical, refusal = physical_spelling(vault_root, value)
    if refusal is not None or physical is None:
        return refusal
    if physical == unicode_forms.normalize("NFKC", physical):
        return None
    return (
        "NON_CANONICAL_NAME",
        (
            f"{value} is stored under a non-canonical Unicode spelling; "
            "move_file it onto this same path to canonicalize its name, then retry"
        ),
    )


def read_generic_bytes(
    vault_root: Path,
    value: object,
    *,
    identities: IdentityCatalogue | None = None,
    physical: bool = False,
    max_bytes: int | None = None,
    retries: int = 0,
) -> GenericFileSnapshot:
    """Read one ordinary file through the retained no-follow leaf.

    `retries` re-reads, from a fresh acquisition, a file whose name was replaced while it was read
    (`IDENTITY_CHANGED`). Only a reader that decides on what it read asks for it, such as a content floor
    that a background rewrite of a freshly saved page must not turn into a withheld row. Each attempt
    returns one whole version that the name held, so a retry cannot widen what a first attempt would read.

    A generic path with multiple names is structurally ambiguous: one of those
    names may be a private-state name, so generic acquisition refuses it even
    when the caller supplied an ordinary-looking spelling. Named private
    identities published by owners are refused independently of link count.

    `physical=True` opens the spelling exactly as given rather than its NFKC
    form, for a path a walk of the disk found: on a byte-exact file system a
    macOS-origin NFD name and its NFKC form are different names, and only the
    walked one exists. Classification is unchanged -- it still reads the NFKC,
    case-folded form -- so a reserved name is refused under any spelling.

    A page that the vault's store owns is read from the store, with no identity and no generation.
    A reserved or unsafe spelling is refused first, on either path.
    """

    stored = _read_stored_generic(vault_root, value, physical=physical, max_bytes=max_bytes)
    if stored is not None:
        return stored
    for attempt in range(max(0, retries) + 1):
        try:
            with _generic_identity_catalogue_scope(
                vault_root, value, identities=identities
            ) as current:
                return _read_generic_bytes_held(
                    vault_root, value, identities=current, physical=physical, max_bytes=max_bytes,
                )
        except ReservedPathLeafError as error:
            # Only a replaced name is worth another look; the last attempt's refusal stands, as the floors deny it.
            if error.code != "IDENTITY_CHANGED" or attempt >= retries:
                raise
            request_budget.checkpoint()
    raise AssertionError("unreachable: the last attempt returns or raises")


def _read_stored_generic(
    vault_root: Path, value: object, *, physical: bool, max_bytes: int | None = None
) -> GenericFileSnapshot | None:
    """The stored page as a snapshot when the store serves ``value``, else None: read the file.

    A page that the store serves but lacks fails as a missing file does. A page over ``max_bytes`` is refused by
    its recorded size, before its body is read.
    """
    from .vault import PathGuardError
    from .vault_store import read

    try:
        page = read.owned_page(Path(vault_root), _generic_page_key(value, physical=physical), max_bytes=max_bytes)
    except FileNotFoundError as error:
        raise ReservedPathLeafError("MISSING") from error
    except PathGuardError as error:
        if max_bytes is None:
            raise
        raise ReservedPathLeafError("INPUT_TOO_LARGE") from error
    if page is None:
        return None
    return GenericFileSnapshot(page.body, None, page.meta.mtime)


def iter_stored_generic_prefixes(
    vault_root: Path, refs: Iterable[str], *, max_bytes: int,
) -> Iterator[tuple[str, bytes | None]]:
    """Yield bounded prefixes for generic files the store serves, with None for missing pages."""
    from .vault_store import read

    by_path: dict[str, list[str]] = {}
    for ref in refs:
        request_budget.checkpoint()
        try:
            path = _generic_page_key(ref)
        except ReservedPathLeafError:
            continue  # The individual read reports a refused spelling against the affected skill.
        by_path.setdefault(path, []).append(ref)
    by_path = {path: by_path[path] for path, serves in read.serves_many(vault_root, by_path).items() if serves}
    if not by_path:
        return
    with read.snapshot(vault_root) as view:
        for path, prefix in view.body_prefixes(tuple(by_path), max_bytes):
            for ref in by_path.pop(path):
                yield ref, prefix
    for names in by_path.values():
        for ref in names:
            yield ref, None


def _generic_page_key(value: object, *, physical: bool = False) -> str:
    parent, leaf = _leaf_spelling(value, physical=physical)
    return leaf if parent == "." else f"{parent}/{leaf}"


@contextmanager
def prefetch_generic_pages(vault_root: Path, paths: Iterable[str], *, max_bytes: int) -> Iterator[None]:
    """Batch generic page reads on one snapshot. Disk files keep their normal held read."""
    from .vault_store import read

    keys: list[str] = []
    for path in paths:
        try:
            keys.append(_generic_page_key(path))
        except ReservedPathLeafError:
            continue  # The individual read still reports its ordinary path refusal.
    with read.request_snapshot(vault_root):
        stored = [key for key, serves in read.serves_many(vault_root, keys).items() if serves]
        if len(stored) < 2:
            yield
        else:
            with read.snapshot(vault_root) as view, view.prefetch(stored, max_bytes=max_bytes):
                yield


def _read_generic_bytes_held(
    vault_root: Path,
    value: object,
    *,
    identities: IdentityCatalogue,
    physical: bool = False,
    max_bytes: int | None = None,
) -> GenericFileSnapshot:

    parent_path, leaf = _leaf_spelling(value, physical=physical)
    acquired = held_fs.acquire(Path(vault_root))
    if not acquired.ok:
        raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
    with acquired.require() as filesystem:
        parent_result = filesystem.parent(parent_path)
        if not parent_result.ok:
            code = parent_result.error.code if parent_result.error is not None else "IO_REFUSED"
            raise ReservedPathLeafError(code)
        with parent_result.require() as parent:
            _refuse_private_identity(parent.identity, identities)
            file_result = filesystem.file(parent, leaf)
            if not file_result.ok:
                code = file_result.error.code if file_result.error is not None else "IO_REFUSED"
                raise ReservedPathLeafError(code)
            with file_result.require() as file:
                _require_current_generic_directory(filesystem, parent)
                if file.identity.link_count == 0:
                    # The name was replaced after it was opened: the open file has no name left, which is no
                    # extra link of a private name but a rewrite in flight.
                    raise ReservedPathLeafError("IDENTITY_CHANGED")
                descriptor_id = identities.descriptor_for(file.identity) if identities else None
                if descriptor_id is not None or file.identity.link_count != 1:
                    raise ReservedPathLeafError("RESERVED_PATH")
                read_result = filesystem.read(file, max_bytes=max_bytes)
                if not read_result.ok:
                    code = read_result.error.code if read_result.error is not None else "IO_REFUSED"
                    raise ReservedPathLeafError(code)
                descriptor = getattr(file, "descriptor", None)
                if not isinstance(descriptor, int):
                    raise ReservedPathLeafError("IO_REFUSED")
                try:
                    info = os.fstat(descriptor)
                except OSError as error:
                    raise ReservedPathLeafError("IO_REFUSED") from error
                _require_current_generic_directory(filesystem, parent)
                return GenericFileSnapshot(
                    read_result.require(), file.identity, info.st_mtime,
                    (info.st_size, info.st_mtime_ns, info.st_ctime_ns),
                )



def _copy_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise ReservedPathLeafError("IO_REFUSED")


def _digest_descriptor(file, *, deadline: float | None, max_bytes: int | None) -> tuple[str, int]:
    return _digest_fd(file.descriptor, deadline=deadline, max_bytes=max_bytes)


def _digest_fd(descriptor: int, *, deadline: float | None, max_bytes: int | None) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    os.lseek(descriptor, 0, os.SEEK_SET)
    while True:
        _copy_deadline(deadline)
        chunk = os.read(descriptor, 65536)
        if not chunk:
            return digest.hexdigest(), size
        size += len(chunk)
        if max_bytes is not None and size > max_bytes:
            raise ReservedPathLeafError("IO_REFUSED")
        digest.update(chunk)


@contextmanager
def _generic_copy_source(vault_root: Path, value: object, *, physical: bool = False):
    # Private-identity inventory needs only a short acquisition scope, including Windows short-name checks.
    with _generic_identity_catalogue_scope(vault_root, value) as identities:
        pass
    parent_path, leaf = _source_leaf_spelling(value, physical=physical)
    with held_fs.acquire(Path(vault_root)).require() as filesystem:
        with filesystem.parent(parent_path).require() as parent:
            _refuse_private_identity(parent.identity, identities)
            with filesystem.file(parent, leaf).require() as file:
                _require_current_generic_directory(filesystem, parent)
                if identities.descriptor_for(file.identity) is not None or file.identity.link_count != 1:
                    raise ReservedPathLeafError("RESERVED_PATH")
                if physical:
                    _require_literal_source_entries(filesystem, parent_path, leaf, parent, file)
                yield filesystem, parent, leaf, file
                _require_current_generic_directory(filesystem, parent)
                with _generic_identity_catalogue_scope(vault_root, value) as current_identities:
                    _refuse_private_identity(parent.identity, current_identities)
                    _refuse_private_identity(file.identity, current_identities)
                    with filesystem.file(parent, leaf).require() as current:
                        if current.identity != file.identity:
                            raise ReservedPathLeafError("IO_REFUSED")


@contextmanager
def open_generic_binary(vault_root: Path, value: object, *, physical: bool = False):
    """Retain one ordinary source and recheck its rooted name before releasing bytes.

    Content comes only from the retained file. Reacquisition checks metadata, so
    an exchanged ancestor cannot redirect a later read to another file.
    """
    try:
        with _generic_copy_source(vault_root, value, physical=physical) as (
            filesystem, parent, leaf, file
        ):
            version = file.version()
            parent_path, _leaf = _source_leaf_spelling(value, physical=physical)

            def require_current() -> None:
                if file.version() != version:
                    raise ReservedPathLeafError("IDENTITY_CHANGED")
                with _generic_identity_catalogue_scope(vault_root, value) as identities:
                    _refuse_private_identity(file.identity, identities)
                    with filesystem.parent(parent_path).require() as current_parent:
                        _refuse_private_identity(current_parent.identity, identities)
                        if _identity_key(current_parent.identity) != _identity_key(parent.identity):
                            raise ReservedPathLeafError("IDENTITY_CHANGED")
                        with filesystem.file(current_parent, leaf).require() as current:
                            _refuse_private_identity(current.identity, identities)
                            if physical:
                                _require_literal_source_entries(
                                    filesystem, parent_path, leaf, current_parent, current
                                )
                            if current.version() != version:
                                raise ReservedPathLeafError("IDENTITY_CHANGED")

            require_current()
            with os.fdopen(os.dup(file.descriptor), "rb") as stream:
                yield GenericBinarySource(
                    stream, version, require_current, file.version,
                    functools.partial(open_generic_binary, vault_root, value, physical=physical),
                )
                require_current()
    except held_fs.HeldFsError as error:
        raise ReservedPathLeafError(error.code) from error
    except OSError as error:
        code = "IDENTITY_CHANGED" if error.errno == errno.ESTALE else "IO_REFUSED"
        raise ReservedPathLeafError(code) from error


@contextmanager
def private_copy_directory():
    """Own a temporary spool with the existing Windows DACL or POSIX mode owner."""
    import tempfile

    from .mutation_lock import prepare_windows_private_state_root

    with tempfile.TemporaryDirectory(prefix="exomem-recovery-") as temporary:
        private = Path(temporary) / "private"
        if os.name == "nt":
            prepare_windows_private_state_root(private)
        else:
            private.mkdir(mode=0o700)
        yield private


def copy_generic_file(vault_root: Path, value: object, private_path: Path, *,
                      max_bytes: int | None = None, deadline: float | None = None) -> GenericFileCopy:
    """Copy through retained no-follow owners; the caller owns private storage cleanup."""
    private_path = Path(private_path)
    try:
        _copy_deadline(deadline)
        with _generic_copy_source(vault_root, value) as (filesystem, parent, leaf, file):
            before = file.version()
            if max_bytes is not None and before.size > max_bytes:
                raise ReservedPathLeafError("IO_REFUSED")
            with held_fs.acquire(private_path.parent).require() as destination:
                with destination.parent(".").require() as target:
                    filesystem.copy(file, target, private_path.name, max_bytes=before.size if max_bytes is None else min(before.size, max_bytes), deadline=deadline).require()
                    with destination.file(target, private_path.name).require() as copied:
                        digest, size = _digest_descriptor(copied, deadline=deadline, max_bytes=max_bytes)
                        private_identity = copied.identity
            after = file.version()
            if before != after or size != after.size:
                raise ReservedPathLeafError("IO_REFUSED")
            return GenericFileCopy(private_path, Path(vault_root), str(value), file.identity,
                                   os.fstat(file.descriptor), digest, size, private_identity, after, deadline, max_bytes)
    except (OSError, held_fs.HeldFsError) as error:
        raise ReservedPathLeafError("IO_REFUSED") from error


def hold_generic_file(vault_root: Path, value: object, *,
                      recorded_sha256: Callable[[held_fs.FileVersion], str | None],
                      deadline: float | None = None, strict_exit: bool = False):
    """Retain one ordinary file for checked delivery, reusing a proven digest when available."""
    return _hold_binary_file(vault_root, value, open_generic_binary(vault_root, value),
                             recorded_sha256=recorded_sha256, deadline=deadline, strict_exit=strict_exit)


@contextmanager
def _hold_binary_file(vault_root: Path, value: object, open_source, *,
                      recorded_sha256: Callable[[held_fs.FileVersion], str | None],
                      deadline: float | None = None, strict_exit: bool = False):
    """Hold the canonical source open and prove its bytes with no private copy.

    `recorded_sha256` gives the digest that a record proves for the file at the held
    version, or None. A recorded digest reads no byte. Otherwise one pass through the
    handle hashes the file. The caller then reads bytes with `read_held`.
    Use `strict_exit` when the caller waits for teardown before returning any bytes.
    """
    _copy_deadline(deadline)
    finished = False
    try:
        with open_source as source:
            held = prove_held_binary(vault_root, value, source, recorded_sha256=recorded_sha256, deadline=deadline)
            yield held
            finished = True
    except ReservedPathLeafError:
        # Only the name check that `open_generic_binary` runs at exit can raise here once the caller finished
        # cleanly. `read_held` already proved each byte sent against the held version, so a rename after the
        # last byte changes nothing that was delivered and must not fail a complete response.
        if strict_exit or not finished:
            raise


def prove_held_binary(vault_root: Path, value: object, source: GenericBinarySource, *,
                      recorded_sha256: Callable[[held_fs.FileVersion], str | None],
                      deadline: float | None = None) -> GenericFileCopy:
    """Prove bytes through an original handle the caller already holds."""
    try:
        version = source.version
        descriptor = source.stream.fileno()
        digest = recorded_sha256(version)
        if digest is None:
            digest, size = _digest_fd(descriptor, deadline=deadline, max_bytes=None)
            if size != version.size or source.current_version() != version:
                raise ReservedPathLeafError("IO_REFUSED")
        return GenericFileCopy(None, Path(vault_root), str(value), version.identity, os.fstat(descriptor),
                               digest, version.size, None, version, deadline, None, source)
    except (OSError, held_fs.HeldFsError) as error:
        raise ReservedPathLeafError("IO_REFUSED") from error


def read_held(held: GenericFileCopy, offset: int, length: int) -> bytes:
    """Read exactly `length` bytes at `offset` from a held proof's handle, one reader at a time.

    Raises when the file's version differs from the one held, checked after the read and
    before the bytes are returned, so a caller never passes on bytes read across a change.
    """
    source = held.held
    if source is None:
        raise ReservedPathLeafError("IO_REFUSED")
    try:
        descriptor = source.stream.fileno()
        os.lseek(descriptor, offset, os.SEEK_SET)
        chunks: list[bytes] = []
        remaining = length
        while remaining:
            chunk = os.read(descriptor, remaining)
            if not chunk:
                raise ReservedPathLeafError("IO_REFUSED")
            chunks.append(chunk)
            remaining -= len(chunk)
        if source.current_version() != held.source_version:
            raise ReservedPathLeafError("IDENTITY_CHANGED")
    except (OSError, held_fs.HeldFsError) as error:
        raise ReservedPathLeafError("IO_REFUSED") from error
    return b"".join(chunks)


def require_current_generic_copy(copied: GenericFileCopy) -> None:
    """Rehash retained source and private bytes before authorizing their first byte.

    A held proof has no copy to rehash: the digest was recorded or hashed at the held
    version, so the same version, handle and name still prove the bytes.
    """
    try:
        if copied.held is not None:
            copied.held.require_current()
            return
        with _generic_copy_source(copied.vault_root, copied.relative_path) as (_, _, _, source):
            before = source.version()
            if before != copied.source_version:
                raise ReservedPathLeafError("IO_REFUSED")
            digest, size = _digest_descriptor(source, deadline=copied.deadline, max_bytes=copied.max_bytes)
            if digest != copied.sha256 or size != copied.size or before != source.version():
                raise ReservedPathLeafError("IO_REFUSED")
        with held_fs.acquire(copied.private_path.parent).require() as filesystem:
            with filesystem.parent(".").require() as parent:
                with filesystem.file(parent, copied.private_path.name).require() as file:
                    if file.identity != copied.private_identity or file.identity.link_count != 1:
                        raise ReservedPathLeafError("IO_REFUSED")
                    digest, size = _digest_descriptor(file, deadline=copied.deadline, max_bytes=copied.max_bytes)
                    if digest != copied.sha256 or size != copied.size:
                        raise ReservedPathLeafError("IO_REFUSED")
    except (OSError, held_fs.HeldFsError) as error:
        raise ReservedPathLeafError("IO_REFUSED") from error


def require_generic_copy_source_version(copied: GenericFileCopy) -> held_fs.FileVersion:
    """Check retained canonical identity and change time without reading its bytes."""
    try:
        _copy_deadline(copied.deadline)
        if copied.held is not None:
            copied.held.require_current()
            current = copied.held.current_version()
            if current != copied.source_version:
                raise ReservedPathLeafError("IDENTITY_CHANGED")
            return current
        with _generic_copy_source(copied.vault_root, copied.relative_path) as (_, _, _, source):
            current = source.version()
            if current != copied.source_version:
                raise ReservedPathLeafError("IO_REFUSED")
            return current
    except (OSError, held_fs.HeldFsError) as error:
        raise ReservedPathLeafError("IO_REFUSED") from error


@contextmanager
def revalidate_held_binary(copied: GenericFileCopy) -> Iterator[GenericFileCopy]:
    """Reacquire the source after teardown and reuse its digest only at the same exact version."""
    _copy_deadline(copied.deadline)
    if copied.held is None or copied.held._reopen is None:
        raise ReservedPathLeafError("IO_REFUSED")
    try:
        with copied.held._reopen() as source:
            if source.version != copied.source_version:
                raise ReservedPathLeafError("IDENTITY_CHANGED")
            yield dataclass_replace(copied, held=source)
    except (OSError, held_fs.HeldFsError) as error:
        raise ReservedPathLeafError("IO_REFUSED") from error


def ordinary_file_exists(vault_root: Path, candidate: Path) -> bool:
    """Whether a direct attachment link names a retained ordinary file. A file in an `excluded` folder is none."""
    from . import access

    try:
        rel = candidate.relative_to(vault_root).as_posix()
        # A compatibility fold can introduce a forbidden character. Only a unique physical spelling may open then.
        if kept_as_written(rel):
            rel = resolve_physical_relative(vault_root, rel)
            inspect_generic_file(vault_root, rel, physical=True)
        else:
            inspect_generic_file(vault_root, rel)
        return access.is_indexable(vault_root, rel)
    except (OSError, ValueError, ReservedPathLeafError):
        return False


def inspect_generic_file(
    vault_root: Path,
    value: object,
    *,
    identities: IdentityCatalogue | None = None,
    physical: bool = False,
) -> held_fs.StableIdentity:
    """Acquire and classify one generic regular file without reading its bytes.

    `physical=True` matches `read_generic_bytes`: it opens `value` exactly as
    given rather than its NFKC form, for a spelling already confirmed physical
    (typically via `resolve_physical_relative`).
    """

    with _generic_identity_catalogue_scope(
        vault_root, value, identities=identities
    ) as current:
        return _inspect_generic_file_held(
            vault_root, value, identities=current, physical=physical
        )


def inspect_generic_path(
    vault_root: Path,
    value: object,
    *,
    identities: IdentityCatalogue | None = None,
    physical: bool = False,
) -> held_fs.StableIdentity:
    """Acquire and classify one generic file or directory without following aliases."""

    with _generic_identity_catalogue_scope(
        vault_root, value, identities=identities
    ) as current:
        parent_path, leaf = _leaf_spelling(value, physical=physical)
        acquired = held_fs.acquire(Path(vault_root))
        if not acquired.ok:
            raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
        with acquired.require() as filesystem:
            parent_result = filesystem.parent(parent_path)
            if not parent_result.ok:
                code = (
                    parent_result.error.code
                    if parent_result.error is not None
                    else "IO_REFUSED"
                )
                raise ReservedPathLeafError(code)
            with parent_result.require() as parent:
                _refuse_private_identity(parent.identity, current)
                _require_current_generic_directory(filesystem, parent)
                file_result = filesystem.file(parent, leaf)
                if file_result.ok:
                    with file_result.require() as file:
                        _require_current_generic_directory(filesystem, parent)
                        _refuse_private_identity(file.identity, current)
                        return file.identity

                relative = leaf if parent_path == "." else f"{parent_path}/{leaf}"
                directory_result = filesystem.parent(relative)
                if directory_result.ok:
                    with directory_result.require() as directory:
                        _require_current_generic_directory(filesystem, directory)
                        _refuse_private_identity(directory.identity, current)
                        return directory.identity

                file_code = (
                    file_result.error.code
                    if file_result.error is not None
                    else "IO_REFUSED"
                )
                directory_code = (
                    directory_result.error.code
                    if directory_result.error is not None
                    else "IO_REFUSED"
                )
                if file_code == directory_code == "MISSING":
                    raise ReservedPathLeafError("MISSING")
                raise ReservedPathLeafError(
                    "UNSAFE_PATH"
                    if "UNSAFE_PATH" in {file_code, directory_code}
                    else "IO_REFUSED"
                )


def _note_census(
    vault_root: Path, created: Iterable[str], *, removed: Iterable[str] = ()
) -> None:
    """Tell the free-text census about files this writer made, before the writer returns."""
    from .governance import artifact_census

    artifact_census.note_created(vault_root, created)
    artifact_census.note_touched(vault_root, removed)


def _note_machinery(vault_root: Path, rels: Iterable[str]) -> None:
    """Tell the link writers' machinery listing about files this writer placed or removed, before it returns."""
    from . import vault

    vault.machinery_changed(vault_root, rels)


def _note_skills(vault_root: Path, source: object, destination: object, arrived: list[str]) -> None:
    """Fold the skill pages a move took away and placed, so a recall lists them at their new place, or not at all.

    Also brings the activation index and what mirrors it to the move (`schedule_after_write`).
    """
    from . import context_catalogue

    source_rel = Path(os.fspath(source)).as_posix().rstrip("/")
    destination_rel = Path(os.fspath(destination)).as_posix().rstrip("/")
    # A folder move reports the files it placed; each one also left the same place under the old folder.
    departed = [
        source_rel + rel[len(destination_rel):] if rel.startswith(destination_rel + "/") else source_rel
        for rel in arrived
    ]
    context_catalogue.fold_written_skills(vault_root, [*arrived, *departed])
    from . import working_set_runtime

    working_set_runtime.schedule_after_write(vault_root)


def _refuse_stored_pages(
    vault_root: Path, operation: str, *values: object, folder: bool = False
) -> None:
    """Refuse a publish, unlink or move that would change a page that store mode owns.

    These writers put bytes on disk or take them away, and a stored page changes only through a
    store commit: a file written there is an outside edit that the importer adopts, so the store
    and the files disagree. A binary, such as a metadata sidecar, is disk-first by design and
    passes, as does any path the store does not own. A folder that the store holds no page or
    binary record below passes too: renaming it changes nothing that the store holds. A caller that
    routes the change through the store never reaches this check, and a wrong refusal costs the
    owner a rollback to run that one operation on files.
    A path that is not a valid spelling passes: the writer's own check names that error.
    """
    from .vault_store import availability, mode, ownership

    for value in values:
        try:
            parent, leaf = _leaf_spelling(value)
        except ReservedPathLeafError as error:
            # A kept name (`kept_as_written`) refuses only the non-physical open, and a physical move still
            # reaches it, so the store decides on the name as written; skipping it let that move change a page.
            if error.code != "UNSAFE_PATH":
                continue
            try:
                parent, leaf = _leaf_spelling(value, physical=True)
            except ReservedPathLeafError:
                continue
        rel = leaf if parent == "." else f"{parent}/{leaf}"
        owned = (
            ownership.owns_folder(rel)
            if folder
            else ownership.classify(rel) is ownership.Ownership.PAGE
        )
        if owned and mode.store_mode_active(vault_root) and (
            not folder or _store_holds_below(vault_root, rel)
        ):
            raise availability.unrouted(
                operation,
                f"it would write to or remove {rel}, which the store holds and only a store "
                "commit may change",
            )


def _store_holds_below(vault_root: Path, rel: str) -> bool:
    """Whether a store-mode vault's store holds a page or a binary record below the folder ``rel``."""
    from .vault_store import read

    with read.snapshot(vault_root) as view:
        return view.holds_below(rel)


def publish_generic_bytes(
    vault_root: Path,
    value: object,
    data: bytes,
    *,
    expected_identity: held_fs.StableIdentity | None,
    expected_sha256: str | None = None,
    identities: IdentityCatalogue | None = None,
    before_install: Callable[[], None] | None = None,
    exact_leaf: bool = False,
) -> held_fs.StableIdentity:
    """Publish one ordinary file through a retained parent and leaf CAS.

    ``expected_identity=None`` is create-only.  Callers replacing a file must
    first acquire it through :func:`inspect_generic_file` and provide that
    exact identity. With ``exact_leaf``, replacement also requires the stored
    name to match the requested leaf, even where lookups ignore case. The
    name and identity are checked again after the publication fence.
    """

    if not isinstance(data, bytes):
        raise TypeError("generic byte publication requires bytes")
    _refuse_stored_pages(vault_root, "publish_generic_bytes", value)
    with _generic_identity_catalogue_scope(
        vault_root, value, identities=identities
    ) as current:
        parent_path, leaf = _leaf_spelling(value)
        acquired = held_fs.acquire(Path(vault_root))
        if not acquired.ok:
            raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
        with acquired.require() as filesystem:
            parent_result = filesystem.parent(
                parent_path,
                create=True,
            )
            if not parent_result.ok:
                code = (
                    parent_result.error.code
                    if parent_result.error is not None
                    else "IO_REFUSED"
                )
                raise ReservedPathLeafError(code)
            with parent_result.require() as parent:
                _refuse_private_identity(parent.identity, current)

                def check_destination() -> None:
                    _require_current_generic_directory(filesystem, parent)
                    existing = filesystem.file(parent, leaf)
                    if existing.ok:
                        with existing.require() as file:
                            _refuse_private_identity(file.identity, current)
                            if file.identity != expected_identity:
                                raise ReservedPathLeafError("IDENTITY_CHANGED")
                            if exact_leaf:
                                observed = filesystem.relative_spelling(file)
                                if not observed.ok:
                                    code = observed.error.code if observed.error is not None else "IO_REFUSED"
                                    raise ReservedPathLeafError(code)
                                if observed.require().rpartition("/")[2] != leaf:
                                    raise ReservedPathLeafError("DESTINATION_ALIAS")
                    elif existing.error is None or existing.error.code != "MISSING":
                        code = existing.error.code if existing.error is not None else "IO_REFUSED"
                        raise ReservedPathLeafError(code)
                    elif expected_identity is not None:
                        raise ReservedPathLeafError("IDENTITY_CHANGED")

                def fence_and_check_destination() -> None:
                    if before_install is not None:
                        before_install()
                    try:
                        check_destination()
                    except ReservedPathLeafError as error:
                        if error.code == "DESTINATION_ALIAS":
                            raise
                        # The native install has yet to run, so report a definite refusal.
                        raise ReservedPathLeafError("DESTINATION_CHANGED") from error

                check_destination()
                _require_current_generic_directory(filesystem, parent)
                published = held_fs.publish_bytes(
                    filesystem,
                    parent,
                    leaf,
                    data,
                    expected_identity=expected_identity,
                    expected_sha256=expected_sha256,
                    before_install=fence_and_check_destination if exact_leaf else before_install,
                )
                if not published.ok:
                    code = (
                        published.error.code
                        if published.error is not None
                        else "IO_REFUSED"
                    )
                    raise ReservedPathLeafError(code)
                identity = published.require()
                _refuse_private_identity(identity, current)
                _require_current_generic_directory(filesystem, parent)
                published_rel = leaf if parent_path == "." else f"{parent_path}/{leaf}"
                _note_census(vault_root, [published_rel])
                _note_machinery(vault_root, [published_rel])
                return identity


def _inspect_generic_file_held(
    vault_root: Path,
    value: object,
    *,
    identities: IdentityCatalogue,
    physical: bool = False,
) -> held_fs.StableIdentity:

    parent_path, leaf = _leaf_spelling(value, physical=physical)
    acquired = held_fs.acquire(Path(vault_root))
    if not acquired.ok:
        raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
    with acquired.require() as filesystem:
        parent_result = filesystem.parent(parent_path)
        if not parent_result.ok:
            code = parent_result.error.code if parent_result.error is not None else "IO_REFUSED"
            raise ReservedPathLeafError(code)
        with parent_result.require() as parent:
            _refuse_private_identity(parent.identity, identities)
            file_result = filesystem.file(parent, leaf)
            if not file_result.ok:
                code = file_result.error.code if file_result.error is not None else "IO_REFUSED"
                raise ReservedPathLeafError(code)
            with file_result.require() as file:
                _require_current_generic_directory(filesystem, parent)
                _refuse_private_identity(file.identity, identities)
                return file.identity


def unlink_generic_file(
    vault_root: Path,
    value: object,
    *,
    expected_identity: held_fs.StableIdentity | None = None,
    identities: IdentityCatalogue | None = None,
) -> None:
    """Remove one exact ordinary file through its retained parent and leaf."""

    _refuse_stored_pages(vault_root, "unlink_generic_file", value)
    with _generic_identity_catalogue_scope(
        vault_root, value, identities=identities
    ) as current:
        _unlink_generic_file_held(
            vault_root,
            value,
            expected_identity=expected_identity,
            identities=current,
        )


def _unlink_generic_file_held(
    vault_root: Path,
    value: object,
    *,
    expected_identity: held_fs.StableIdentity | None,
    identities: IdentityCatalogue,
) -> None:

    parent_path, leaf = _leaf_spelling(value)
    acquired = held_fs.acquire(Path(vault_root))
    if not acquired.ok:
        raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
    with acquired.require() as filesystem:
        parent_result = filesystem.parent(parent_path)
        if not parent_result.ok:
            code = (
                parent_result.error.code
                if parent_result.error is not None
                else "IO_REFUSED"
            )
            raise ReservedPathLeafError(code)
        with parent_result.require() as parent:
            _refuse_private_identity(parent.identity, identities)
            file_result = filesystem.file(parent, leaf, access="mutate")
            if not file_result.ok:
                code = (
                    file_result.error.code
                    if file_result.error is not None
                    else "IO_REFUSED"
                )
                raise ReservedPathLeafError(code)
            with file_result.require() as file:
                _require_current_generic_directory(filesystem, parent)
                _refuse_private_identity(file.identity, identities)
                if expected_identity is not None and file.identity != expected_identity:
                    raise ReservedPathLeafError("IDENTITY_CHANGED")
                removed = filesystem.unlink(file)
                if not removed.ok:
                    code = (
                        removed.error.code
                        if removed.error is not None
                        else "IO_REFUSED"
                    )
                    raise ReservedPathLeafError(code)
            missing = filesystem.file(parent, leaf)
            if missing.ok:
                missing.require().close()
                raise ReservedPathLeafError("IDENTITY_CHANGED")
            if missing.error is None or missing.error.code != "MISSING":
                raise ReservedPathLeafError("IO_REFUSED")
            _require_current_generic_directory(filesystem, parent)


def _refuse_private_identity(
    identity: held_fs.StableIdentity,
    identities: IdentityCatalogue | None,
) -> None:
    descriptor_id = identities.descriptor_for(identity) if identities else None
    if descriptor_id is not None or (
        identity.kind == "file" and identity.link_count != 1
    ):
        raise ReservedPathLeafError("RESERVED_PATH")


def _require_current_generic_directory(
    filesystem: held_fs.HeldFilesystem,
    directory: held_fs.HeldDirectory,
) -> None:
    """Refuse an observable parent-name exchange at the generic leaf boundary."""

    current = filesystem.validate_directory(
        directory,
        require_name=bool(getattr(directory, "named", False)),
    )
    if current.ok:
        return
    code = current.error.code if current.error is not None else "IO_REFUSED"
    raise ReservedPathLeafError(code)


def move_generic_path(
    vault_root: Path,
    source: object,
    destination: object,
    *,
    source_kind: str,
    identities: IdentityCatalogue | None = None,
    physical: bool = False,
    rollback: bool = False,
) -> None:
    """Move one generic file or directory through retained source/destination handles.

    `physical=True` takes exact paths. Its caller resolves the source and
    chooses the destination before this call, including an inverse move that
    restores the original spelling. Other moves use their NFKC path forms.
    """

    _refuse_stored_pages(
        vault_root, "move_generic_path", source, destination, folder=source_kind == "directory"
    )
    with _generic_identity_catalogue_scope(
        vault_root, source, destination, identities=identities
    ) as current:
        arrived = _move_generic_path_held(
            vault_root,
            source,
            destination,
            source_kind=source_kind,
            identities=current,
            physical=physical,
            rollback=rollback,
        )
    _note_census(vault_root, arrived, removed=[os.fspath(source)])
    _note_machinery(vault_root, [*arrived, os.fspath(source)])
    _note_skills(vault_root, source, destination, arrived)


def _move_generic_path_held(
    vault_root: Path,
    source: object,
    destination: object,
    *,
    source_kind: str,
    identities: IdentityCatalogue,
    physical: bool = False,
    rollback: bool = False,
) -> list[str]:
    """Move one path; return the vault-relative files that now exist at the destination."""
    from . import writer_lease

    source_parent_path, source_leaf = _leaf_spelling(source, physical=physical)
    destination_parent_path, destination_leaf = _leaf_spelling(destination, physical=physical)
    destination_relative = (
        destination_leaf
        if destination_parent_path == "."
        else f"{destination_parent_path}/{destination_leaf}"
    )
    effects = [Path(vault_root) / source_parent_path / source_leaf,
               Path(vault_root) / destination_parent_path / destination_leaf]
    if source_kind not in {"file", "directory"}:
        raise ReservedPathLeafError("UNSAFE_PATH")
    source_relative = source_leaf if source_parent_path == "." else f"{source_parent_path}/{source_leaf}"
    acquired = held_fs.acquire(Path(vault_root))
    if not acquired.ok:
        raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
    with acquired.require() as filesystem:
        if source_kind == "file":
            source_parent_result = filesystem.parent(source_parent_path)
            if not source_parent_result.ok:
                code = (
                    source_parent_result.error.code
                    if source_parent_result.error is not None
                    else "IO_REFUSED"
                )
                raise ReservedPathLeafError(code)
            with source_parent_result.require() as source_parent:
                _refuse_private_identity(source_parent.identity, identities)
                source_result = filesystem.file(source_parent, source_leaf, access="mutate")
                if not source_result.ok:
                    code = source_result.error.code if source_result.error is not None else "IO_REFUSED"
                    raise ReservedPathLeafError(code)
                with source_result.require() as source_file:
                    _refuse_private_identity(source_file.identity, identities)
                    _require_current_generic_directory(filesystem, source_parent)
                    # An exact inverse must remain possible after a completed move loses its forward authority.
                    if not rollback:
                        writer_lease.validate_active_collection_file_paths(vault_root, effects)
                    destination_parent_result = filesystem.parent(
                        destination_parent_path, create=True
                    )
                    if not destination_parent_result.ok:
                        code = (
                            destination_parent_result.error.code
                            if destination_parent_result.error is not None
                            else "IO_REFUSED"
                        )
                        raise ReservedPathLeafError(code)
                    with destination_parent_result.require() as destination_parent:
                        _refuse_private_identity(destination_parent.identity, identities)
                        _require_current_generic_directory(
                            filesystem, destination_parent
                        )
                        destination_result = filesystem.file(
                            destination_parent, destination_leaf
                        )
                        if destination_result.ok:
                            with destination_result.require() as destination_file:
                                _require_current_generic_directory(
                                    filesystem, destination_parent
                                )
                                _refuse_private_identity(
                                    destination_file.identity, identities
                                )
                            raise ReservedPathLeafError("DESTINATION_EXISTS")
                        if (
                            destination_result.error is None
                            or destination_result.error.code != "MISSING"
                        ):
                            code = (
                                destination_result.error.code
                                if destination_result.error is not None
                                else "IO_REFUSED"
                            )
                            raise ReservedPathLeafError(code)
                        if not rollback:
                            writer_lease.validate_active_collection_file_paths(vault_root, effects)
                        moved = filesystem.rename(
                            source_file, destination_parent, destination_leaf
                        )
                        if not moved.ok:
                            code = moved.error.code if moved.error is not None else "IO_REFUSED"
                            raise ReservedPathLeafError(code)
                        _require_current_generic_directory(filesystem, source_parent)
                        _require_current_generic_directory(
                            filesystem, destination_parent
                        )
            return [destination_relative]

        source_result = filesystem.parent(source_relative, access="mutate")
        if not source_result.ok:
            code = source_result.error.code if source_result.error is not None else "IO_REFUSED"
            raise ReservedPathLeafError(code)
        with source_result.require() as source_directory:
            _refuse_private_identity(source_directory.identity, identities)
            _require_current_generic_directory(filesystem, source_directory)
            enumerated = filesystem.enumerate(source_directory)
            if not enumerated.ok:
                code = enumerated.error.code if enumerated.error is not None else "IO_REFUSED"
                raise ReservedPathLeafError(code)
            arrived = [
                f"{destination_relative}/{record.relative_path}"
                for record in enumerated.require()
                if record.identity.kind == "file"
            ]
            for record in enumerated.require():
                child = f"{source_relative.rstrip('/')}/{record.relative_path}"
                if classify_logical(child).blocked:
                    raise ReservedPathLeafError("RESERVED_PATH")
                _refuse_private_identity(record.identity, identities)
                effects.extend((effects[0] / record.relative_path, effects[1] / record.relative_path))
            if not rollback:
                writer_lease.validate_active_collection_file_paths(vault_root, effects)
            destination_parent_result = filesystem.parent(
                destination_parent_path, create=True
            )
            if not destination_parent_result.ok:
                code = (
                    destination_parent_result.error.code
                    if destination_parent_result.error is not None
                    else "IO_REFUSED"
                )
                raise ReservedPathLeafError(code)
            with destination_parent_result.require() as destination_parent:
                _refuse_private_identity(destination_parent.identity, identities)
                _require_current_generic_directory(filesystem, source_directory)
                _require_current_generic_directory(filesystem, destination_parent)
                if not rollback:
                    writer_lease.validate_active_collection_file_paths(vault_root, effects)
                moved = filesystem.rename_directory(
                    source_directory, destination_parent, destination_leaf
                )
                if not moved.ok:
                    code = moved.error.code if moved.error is not None else "IO_REFUSED"
                    raise ReservedPathLeafError(code)
                _require_current_generic_directory(filesystem, destination_parent)
    return arrived


def read_generic_tree(
    vault_root: Path,
    value: object,
    *,
    identities: IdentityCatalogue | None = None,
) -> tuple[GenericTreeFile, ...]:
    """Enumerate and read an ordinary directory under one retained root anchor."""

    with _generic_identity_catalogue_scope(
        vault_root, value, identities=identities
    ) as current:
        return _read_generic_tree_held(vault_root, value, identities=current)


def _read_generic_tree_held(
    vault_root: Path,
    value: object,
    *,
    identities: IdentityCatalogue,
) -> tuple[GenericTreeFile, ...]:

    classified = classify_logical(value)
    if classified.disposition is PathDisposition.RESERVED:
        raise ReservedPathLeafError("RESERVED_PATH")
    if classified.disposition is PathDisposition.INVALID:
        raise ReservedPathLeafError("UNSAFE_PATH")
    assert isinstance(value, (str, os.PathLike))
    relative = open_spelling(os.fspath(value))
    acquired = held_fs.acquire(Path(vault_root))
    if not acquired.ok:
        raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
    snapshots: list[GenericTreeFile] = []
    with acquired.require() as filesystem:
        source_result = filesystem.parent(relative)
        if not source_result.ok:
            code = source_result.error.code if source_result.error is not None else "IO_REFUSED"
            raise ReservedPathLeafError(code)
        with source_result.require() as source_directory:
            _refuse_private_identity(source_directory.identity, identities)
            _require_current_generic_directory(filesystem, source_directory)
            enumerated = filesystem.enumerate(source_directory)
            if not enumerated.ok:
                code = enumerated.error.code if enumerated.error is not None else "IO_REFUSED"
                raise ReservedPathLeafError(code)
            for record in enumerated.require():
                child = f"{relative.rstrip('/')}/{record.relative_path}"
                if classify_logical(child).blocked:
                    raise ReservedPathLeafError("RESERVED_PATH")
                _refuse_private_identity(record.identity, identities)
                if record.identity.kind != "file":
                    continue
                # The listing found `child` on disk: open that name, as NFKC would name another one.
                parent_path, leaf = _leaf_spelling(child, physical=True)
                parent_result = filesystem.parent(parent_path)
                if not parent_result.ok:
                    code = (
                        parent_result.error.code
                        if parent_result.error is not None
                        else "IO_REFUSED"
                    )
                    raise ReservedPathLeafError(code)
                with parent_result.require() as parent:
                    file_result = filesystem.file(parent, leaf)
                    if not file_result.ok:
                        code = (
                            file_result.error.code
                            if file_result.error is not None
                            else "IO_REFUSED"
                        )
                        raise ReservedPathLeafError(code)
                    with file_result.require() as file:
                        _require_current_generic_directory(filesystem, parent)
                        if file.identity != record.identity:
                            raise ReservedPathLeafError("IDENTITY_CHANGED")
                        _refuse_private_identity(file.identity, identities)
                        read_result = filesystem.read(file)
                        if not read_result.ok:
                            code = (
                                read_result.error.code
                                if read_result.error is not None
                                else "IO_REFUSED"
                            )
                            raise ReservedPathLeafError(code)
                        descriptor = getattr(file, "descriptor", None)
                        if not isinstance(descriptor, int):
                            raise ReservedPathLeafError("IO_REFUSED")
                        try:
                            mtime = os.fstat(descriptor).st_mtime
                        except OSError as error:
                            raise ReservedPathLeafError("IO_REFUSED") from error
                        snapshots.append(
                            GenericTreeFile(
                                record.relative_path,
                                GenericFileSnapshot(
                                    read_result.require(), file.identity, mtime
                                ),
                            )
                        )
                        _require_current_generic_directory(filesystem, parent)
            _require_current_generic_directory(filesystem, source_directory)
    return tuple(snapshots)


def _list_candidate_records(
    filesystem: held_fs.HeldFilesystem,
    source_directory: held_fs.HeldDirectory,
    source_relative: str,
    *,
    identities: IdentityCatalogue | None,
    require_complete: bool = False,
    recursive: bool = True,
    descend: Callable[[str], bool] | None = None,
    checkpoint: request_budget.ReadCheckpoint | None = None,
    leave_out: Callable[[str], bool] | None = None,
    entry_changed: Callable[[str, str], None] | None = None,
    unreadable_directories: dict[str, str] | None = None,
) -> tuple[held_fs.SagaRecord, ...]:
    """Walk safe ordinary children without following or exposing aliases.

    `descend` receives the path of each folder, relative to the vault root, and says whether the
    walk enters it. A folder it refuses is still listed as a child of its parent; nothing below it is.
    `leave_out` receives each entry's path, relative to the walked folder, before the walk takes the
    entry's identity: an entry it names is never stat'ed or opened. A complete census omits it.
    `entry_changed` keeps a complete census's refusal of every omission, such as an alias, and takes a
    change instead of refusing it: a name that came or went while the folder was listed, a listing that a
    save interrupted, and a file with a second name. It receives each changed entry's path, relative to the
    walked folder, and its kind ("file" or "directory"), so its caller reads a file again and accounts for a
    folder that left; a file that keeps its second name is refused there.
    """

    tolerate_change = entry_changed is not None
    records: list[held_fs.SagaRecord] = []

    def list_children(directory: held_fs.HeldDirectory, name_filter: Callable[[str], bool]):
        """The folder's children; a walk that takes changes lists again when a save interrupts the listing."""
        for _attempt in range(_LISTING_ATTEMPTS if tolerate_change else 1):
            listed = filesystem.children(directory, name_filter=name_filter)
            if listed.ok or listed.error is None or listed.error.code not in CHANGE_CODES:
                break
        return listed

    def walk(directory: held_fs.HeldDirectory, prefix: str) -> None:
        if checkpoint is not None:
            checkpoint()
        _require_current_generic_directory(filesystem, directory)
        def admit_name(name: str) -> bool:
            foreground_priority.yield_in_bulk()
            if checkpoint is not None:
                checkpoint()
            relative = f"{prefix}/{name}" if prefix else name
            if leave_out is not None and leave_out(relative):
                return False
            if not require_complete:
                return True
            child = relative if source_relative == "." else f"{source_relative.rstrip('/')}/{relative}"
            classification = classify_logical(child)
            if classification.disposition is PathDisposition.INVALID:
                raise ReservedPathLeafError("UNSAFE_PATH")
            # Only registry-owned private paths are deliberate omissions from a complete census.
            return classification.disposition is not PathDisposition.RESERVED

        names = None
        if require_complete:
            names = {name for name in filesystem.iter_names(directory) if admit_name(name)}
        children = (list_children(directory, admit_name)
                    if require_complete or checkpoint is not None or leave_out is not None
                    else filesystem.children(directory))
        if not children.ok:
            code = children.error.code if children.error is not None else "IO_REFUSED"
            raise ReservedPathLeafError(code)
        observed = children.require()
        listed = {record.relative_path for record in observed}
        if names is not None and names != listed:
            if not tolerate_change:
                raise ReservedPathLeafError("UNSAFE_PATH")
            # A name the folder still lists but the walk cannot open is an alias; one that came or went is a change.
            missing = names - listed
            again = list_children(directory, lambda name: name in missing and admit_name(name))
            if not again.ok:
                raise ReservedPathLeafError(again.error.code if again.error is not None else "IO_REFUSED")
            found = again.require()
            opened = {record.relative_path for record in found}
            if any(name in missing and name not in opened for name in filesystem.iter_names(directory)):
                raise ReservedPathLeafError("UNSAFE_PATH")
            observed = sorted((*observed, *found), key=lambda record: record.relative_path)
        for record in foreground_priority.yielding_in_bulk(observed):
            if checkpoint is not None:
                checkpoint()
            relative = (
                f"{prefix}/{record.relative_path}"
                if prefix
                else record.relative_path
            )
            child = (
                relative
                if source_relative == "."
                else f"{source_relative.rstrip('/')}/{relative}"
            )
            classification = classify_logical(child)
            descriptor_id = identities.descriptor_for(record.identity) if identities else None
            linked = descriptor_id is None and record.identity.kind == "file" and record.identity.link_count != 1
            if require_complete and tolerate_change and linked and classification.disposition is not PathDisposition.INVALID:
                # A save links its new file to the page's name before it drops the staged name; the caller reads it again.
                entry_changed(relative, "file")
                continue
            records.append(held_fs.SagaRecord(relative, record.identity))
            if require_complete and (classification.disposition is PathDisposition.INVALID or linked):
                raise ReservedPathLeafError("UNSAFE_PATH")
            blocked = (
                classification.blocked
                or descriptor_id is not None
                or (record.identity.kind == "file" and record.identity.link_count != 1)
            )
            if (
                not recursive or record.identity.kind != "directory" or blocked
                or (descend is not None and not descend(child))
            ):
                continue
            retained = filesystem.parent(child)
            if not retained.ok:
                code = retained.error.code if retained.error is not None else "IO_REFUSED"
                if tolerate_change and code == "MISSING":
                    entry_changed(relative, "directory")  # the folder left since the listing, perhaps under another name
                    continue
                if unreadable_directories is not None and not require_complete and code in {"IO_REFUSED", "MISSING"}:
                    # Keep its identity in the candidates. Only the page that selects it reports the failure.
                    unreadable_directories[relative] = code
                    continue
                raise ReservedPathLeafError(code)
            with retained.require() as child_directory:
                if child_directory.identity != record.identity:
                    raise ReservedPathLeafError("IDENTITY_CHANGED")
                _require_current_generic_directory(filesystem, child_directory)
                walk(child_directory, relative)
        if (
            names is not None and not tolerate_change
            and names != {name for name in filesystem.iter_names(directory) if admit_name(name)}
        ):
            raise ReservedPathLeafError("IDENTITY_CHANGED")
        _require_current_generic_directory(filesystem, directory)

    walk(source_directory, "")
    return tuple(records)


def list_generic_tree(
    vault_root: Path,
    value: object,
    *,
    recursive: bool = True,
    identities: IdentityCatalogue | None = None,
    select: Callable[[list[tuple[str, str]]], Iterable[str]] | None = None,
    require_complete: bool = False,
    checkpoint: request_budget.ReadCheckpoint | None = None,
    stored: bool = True,
    entry_failed: Callable[[str, str, str], None] | None = None,
    on_unsafe_file: Callable[[str], None] | None = None,
) -> tuple[GenericTreeEntry, ...]:
    """Enumerate an ordinary tree while structurally removing private state.

    `select` receives every releasable `(relative_path, kind)` in walk order and
    returns the relative paths to open, stat and read; None opens them all.
    `require_complete` refuses ordinary omissions rather than reporting a partial census.
    `entry_failed` receives each entry that cannot be opened or read, as `open_generic_tree` says,
    so the listing goes on without it.

    In a store-mode vault the store lists its pages and the folders that hold them, as
    `read_generic_bytes` reads them: a stored page is an entry with no identity, and its file is
    only a projection, or a stray, so the disk's file at a page's path is left out. A folder of
    the disk is listed unless it holds nothing but stray copies of pages and the store holds no
    page below it. A census (`require_complete`) is of the disk, and so is a listing with
    `stored=False`: a caller that binds each entry's file identity cannot take an entry with none.
    """

    listing = None if require_complete or not stored else _stored_tree(vault_root, value, recursive)
    if listing is not None:
        return _list_stored_tree(
            vault_root, value, listing, recursive=recursive, identities=identities,
            select=select, checkpoint=checkpoint, entry_failed=entry_failed, on_unsafe_file=on_unsafe_file,
        )
    with open_generic_tree(
        vault_root, value, recursive=recursive, identities=identities,
        select=select, require_complete=require_complete, checkpoint=checkpoint,
        entry_failed=entry_failed, on_unsafe_file=on_unsafe_file,
    ) as entries:
        return tuple(entries)


def _stored_tree(vault_root: Path, value: object, recursive: bool) -> read.Listing | None:
    """What the store lists below the folder, or None in a file-mode vault: the disk answers."""
    from .vault_store import mode, read

    root = Path(vault_root)
    if not mode.store_mode_for_reads(root):
        return None
    folder = _tree_folder(value)
    return read.listing(root, "" if folder == "." else folder, recursive)


def _list_stored_tree(
    vault_root: Path,
    value: object,
    stored: read.Listing,
    *,
    recursive: bool,
    identities: IdentityCatalogue | None,
    select: Callable[[list[tuple[str, str]]], Iterable[str]] | None,
    checkpoint: request_budget.ReadCheckpoint | None,
    entry_failed: Callable[[str, str, str], None] | None = None,
    on_unsafe_file: Callable[[str], None] | None = None,
) -> tuple[GenericTreeEntry, ...]:
    """`list_generic_tree` for a store-mode vault: the disk's entries that the store does not own,
    then the store's pages and folders, offered to ``select`` together.

    A disk folder at a stored page's path is not listed, nor is anything in it: the store decides
    which pages exist, and telling a folder from a file there would cost a stat per page.
    """
    from .vault_store import read

    root = Path(vault_root)
    folder = "" if (relative := _tree_folder(value)) == "." else relative

    def under(name: str) -> str:
        return f"{folder}/{name}" if folder else name

    def unsafe_disk_file(name: str) -> None:
        if on_unsafe_file is not None and _disk_entry_listed(root, under(name), "file", False):
            on_unsafe_file(name)

    on_disk: set[str] = set()
    only_stored: list[str] = []
    offered_once = False
    pages = frozenset(stored.pages)

    def offered(candidates: list[tuple[str, str]]) -> list[str]:
        nonlocal offered_once
        offered_once = True
        kept = [
            (name, kind)
            for name, kind in candidates
            if _disk_entry_listed(root, under(name), kind, name in stored.folders)
        ]
        on_disk.update(name for name, _kind in kept)
        stored_names = [(name, "file") for name in stored.pages if name not in on_disk] + [
            (name, "directory") for name in stored.folders if name not in on_disk
        ]
        everything = kept + stored_names
        names = [name for name, _kind in everything]
        chosen = names if select is None else list(select(everything))
        only_stored.extend(name for name in chosen if name not in on_disk)
        return [name for name in chosen if name in on_disk]

    try:
        # A file at a stored page's path is its projection and never an entry, so the walk skips it
        # before it stats it: the listing reads no projection, whether it lags, is absent or is damaged.
        with open_generic_tree(
            root, value, recursive=recursive, identities=identities, select=offered,
            checkpoint=checkpoint, leave_out=pages.__contains__, entry_failed=entry_failed,
            on_unsafe_file=unsafe_disk_file if on_unsafe_file is not None else None,
        ) as walked:
            entries = list(walked)
    except ReservedPathLeafError as error:
        # A folder that only the store holds has no directory on the disk.
        if error.code != "MISSING" or offered_once or not (stored.pages or stored.folders):
            raise
        entries = []
        offered([])
    with read.snapshot(root) as view:
        for name in only_stored:
            if name not in pages:
                entries.append(GenericTreeEntry(name, "directory", None, None, None))
                continue
            page = view.page(under(name))
            if page is None:  # committed away since the listing: it is no entry now
                continue
            entries.append(
                GenericTreeEntry(
                    name, "file", None, page.meta.size, page.meta.mtime,
                    # A file extension is a closed set that the format fixes: it names the format.
                    page.body if name.casefold().endswith(".md") else None,
                )
            )
    return tuple(entries)


def _disk_entry_listed(vault_root: Path, rel: str, kind: str, stored_below: bool) -> bool:
    """Whether a store-mode listing keeps this entry of the disk: a file that is not a page, or a
    folder, unless the folder holds nothing but stray copies of pages.

    A file at a path that the store owns as a page is a projection or a stray, and the store
    decides which pages exist. A folder that holds only such files is what the projection left
    behind, unless the store holds a page below it. An empty folder is not a stale projection.
    """
    from .vault_store import ownership

    if kind != "directory":
        return ownership.classify(rel) is not ownership.Ownership.PAGE
    return stored_below or not _holds_only_page_files(vault_root, rel)


def _holds_only_page_files(vault_root: Path, folder: str) -> bool:
    """Whether a folder of the disk holds something, and all of it, at any depth, is a file at a
    path that the store owns as a page. An empty folder holds nothing and is not one.
    """
    from .vault_store import ownership

    names: list[tuple[str, str]] = []

    def record(candidates: list[tuple[str, str]]) -> tuple[str, ...]:
        names.extend(candidates)
        return ()

    try:
        with open_generic_tree(vault_root, folder, recursive=False, select=record) as walked:
            tuple(walked)
    except ReservedPathLeafError:
        return False  # a folder that cannot be read is not shown to hold nothing but strays
    return bool(names) and all(
        _holds_only_page_files(vault_root, f"{folder}/{name}")
        if kind == "directory"
        else ownership.classify(f"{folder}/{name}") is ownership.Ownership.PAGE
        for name, kind in names
    )


@contextmanager
def open_generic_tree(
    vault_root: Path,
    value: object,
    *,
    recursive: bool = True,
    identities: IdentityCatalogue | None = None,
    select: Callable[[list[tuple[str, str]]], Iterable[str]] | None = None,
    require_complete: bool = False,
    descend: Callable[[str], bool] | None = None,
    markdown_header_limit: int | None = None,
    markdown_header_failed: Callable[[str, Exception], None] | None = None,
    entry_changed: Callable[[str, str], None] | None = None,
    checkpoint: request_budget.ReadCheckpoint | None = None,
    leave_out: Callable[[str], bool] | None = None,
    entry_failed: Callable[[str, str, str], None] | None = None,
    on_unsafe_file: Callable[[str], None] | None = None,
):
    """Yield entries under one held walk; exhaust it before publishing a census.

    `descend` prunes a recursive walk: it receives each folder's path relative to the vault root and
    says whether to enter it (`_list_candidate_records`). A census that needs every entry omits it.
    `leave_out` names the entries, by path relative to the walked folder, that the walk skips before it
    takes their identity (`_list_stored_tree`). A census (`require_complete`) omits it.

    A Markdown header that cannot be read, decoded or prepared within its own budget ends the walk,
    unless the caller passes `markdown_header_failed`: then the walk reports that entry's relative
    path and error to it, yields no entry for it and goes on. The completeness check still covers it.

    A file that is replaced, removed or edited while the walk holds it also ends the walk, unless the
    caller passes `entry_changed`: then the walk reports that entry's relative path and kind ("file" or
    "directory") to it and goes on.
    It yields no entry for a file that changed before its yield, and reports one that changed while the
    caller held it when the caller asks for the next entry. A census (`require_complete`) that passes it
    still refuses every omission, such as a linked file or folder, and takes only change: a name that
    came or went between listings, and an entry replaced, removed or edited. It skips the final re-list.

    An entry that cannot be opened or read ends the walk too, unless the caller passes `entry_failed`: then
    the walk reports that entry's relative path, its kind and the refusal code to it, yields no entry for it
    and goes on, so one unreadable file does not hide its siblings. A census keeps the refusal: it never
    passes it.
    """
    with (request_budget.checking(checkpoint) if checkpoint is not None else nullcontext()), \
            _generic_identity_catalogue_scope(vault_root, value, identities=identities) as current:
        entries = _iter_generic_tree_held(
            vault_root, value, recursive=recursive, identities=current,
            select=select, require_complete=require_complete, descend=descend,
            markdown_header_limit=markdown_header_limit, markdown_header_failed=markdown_header_failed,
            entry_changed=entry_changed, checkpoint=checkpoint, leave_out=leave_out,
            entry_failed=entry_failed, on_unsafe_file=on_unsafe_file,
        )
        try:
            yield entries
        finally:
            entries.close()


def list_generic_names(
    vault_root: Path,
    value: object,
    *,
    recursive: bool = True,
    on_unsafe_file: Callable[[str], None] | None = None,
) -> tuple[tuple[str, str], ...]:
    """The releasable `(relative_path, kind)` pairs of a tree, reading no file's bytes.

    A store-mode vault lists as `list_generic_tree` does: its stored pages stand in for their files.
    `on_unsafe_file` observes an ordinary physical file name before the walk drops it as unaddressable.
    """
    names: list[tuple[str, str]] = []

    def record(candidates: list[tuple[str, str]]) -> tuple[str, ...]:
        names.extend(candidates)
        return ()

    list_generic_tree(vault_root, value, recursive=recursive, select=record, on_unsafe_file=on_unsafe_file)
    return tuple(names)


def _tree_folder(value: object) -> str:
    """The folder spelling of a tree listing ("." for the vault root), or the refusal that
    a reserved or unsafe spelling gets.
    """
    if value == ".":
        return "."
    classified = classify_logical(value)
    if classified.disposition is PathDisposition.RESERVED:
        raise ReservedPathLeafError("RESERVED_PATH")
    if classified.disposition is PathDisposition.INVALID:
        raise ReservedPathLeafError("UNSAFE_PATH")
    assert isinstance(value, (str, os.PathLike))
    # Classification folds protected aliases. Opening the folder must keep its spelling like a page lookup.
    return os.fspath(value).replace("\\", "/")


def _iter_generic_tree_held(
    vault_root: Path,
    value: object,
    *,
    recursive: bool,
    identities: IdentityCatalogue,
    select: Callable[[list[tuple[str, str]]], Iterable[str]] | None = None,
    require_complete: bool = False,
    descend: Callable[[str], bool] | None = None,
    markdown_header_limit: int | None = None,
    markdown_header_failed: Callable[[str, Exception], None] | None = None,
    entry_changed: Callable[[str, str], None] | None = None,
    checkpoint: request_budget.ReadCheckpoint | None = None,
    leave_out: Callable[[str], bool] | None = None,
    entry_failed: Callable[[str, str, str], None] | None = None,
    on_unsafe_file: Callable[[str], None] | None = None,
) -> Iterator[GenericTreeEntry]:

    if checkpoint is not None:
        checkpoint()
    relative = _tree_folder(value)
    acquired = held_fs.acquire(Path(vault_root))
    if not acquired.ok:
        raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
    hidden_prefixes: list[str] = []
    with acquired.require() as filesystem:
        source_result = filesystem.parent(relative)
        if not source_result.ok:
            code = source_result.error.code if source_result.error is not None else "IO_REFUSED"
            raise ReservedPathLeafError(code)
        with source_result.require() as source_directory:
            _refuse_private_identity(source_directory.identity, identities)
            _require_current_generic_directory(filesystem, source_directory)
            unreadable_directories: dict[str, str] | None = {} if entry_failed is not None else None
            if recursive or require_complete or checkpoint is not None:
                records = _list_candidate_records(
                    filesystem,
                    source_directory,
                    relative,
                    identities=identities,
                    require_complete=require_complete,
                    recursive=recursive, descend=descend, checkpoint=checkpoint, leave_out=leave_out,
                    entry_changed=entry_changed, unreadable_directories=unreadable_directories,
                )
            else:
                enumerated = filesystem.children(
                    source_directory,
                    name_filter=None if leave_out is None else (lambda name: not leave_out(name)),
                )
                if not enumerated.ok:
                    code = (
                        enumerated.error.code
                        if enumerated.error is not None
                        else "IO_REFUSED"
                    )
                    raise ReservedPathLeafError(code)
                records = enumerated.require()
            candidates: list[tuple[held_fs.SagaRecord, str, str | None]] = []
            for record in foreground_priority.yielding_in_bulk(records):
                if checkpoint is not None:
                    checkpoint()
                if any(
                    record.relative_path == prefix
                    or record.relative_path.startswith(f"{prefix}/")
                    for prefix in hidden_prefixes
                ):
                    continue
                child = (
                    record.relative_path
                    if relative == "."
                    else f"{relative.rstrip('/')}/{record.relative_path}"
                )
                child_classification = classify_logical(child)
                descriptor_id = identities.descriptor_for(record.identity) if identities else None
                if descriptor_id is not None or (
                    record.identity.kind == "file" and record.identity.link_count != 1
                ):
                    if record.identity.kind == "directory":
                        hidden_prefixes.append(record.relative_path)
                    continue
                if child_classification.blocked:
                    if record.identity.kind == "directory":
                        hidden_prefixes.append(record.relative_path)
                    if (on_unsafe_file is not None and record.identity.kind == "file"
                            and child_classification.invalid_code == "UNSAFE_NAME"):
                        on_unsafe_file(record.relative_path)
                    if (entry_failed is not None and child_classification.disposition is PathDisposition.INVALID
                            and (code := omission_code(child)) is not None):
                        # The directory supplied an identity, but the path parser cannot open this name.
                        candidates.append((record, child, code))
                    continue
                candidates.append((record, child, None))
            chosen = None if select is None else frozenset(
                select([(record.relative_path, record.identity.kind) for record, _, _code in candidates])
            )
            selected_versions: dict[str, held_fs.FileVersion] = {}
            # Bulk readers yield before taking a file handle and parser reservation.
            for record, child, refusal in foreground_priority.yielding_in_bulk(candidates):
                if checkpoint is not None:
                    checkpoint()
                if chosen is not None and record.relative_path not in chosen:
                    continue
                if refusal is not None:
                    assert entry_failed is not None
                    entry_failed(record.relative_path, record.identity.kind, refusal)
                    continue
                # The listing found `child` on disk: open that name, as NFKC would name another one.
                parent_path, leaf = _leaf_spelling(child, physical=True)
                if record.identity.kind == "directory":
                    if unreadable_directories is not None and record.relative_path in unreadable_directories:
                        assert entry_failed is not None
                        entry_failed(record.relative_path, "directory", unreadable_directories[record.relative_path])
                        continue
                    directory_result = filesystem.parent(child)
                    if not directory_result.ok:
                        code = (
                            directory_result.error.code
                            if directory_result.error is not None
                            else "IO_REFUSED"
                        )
                        if entry_failed is not None:
                            entry_failed(record.relative_path, "directory", code)
                            continue
                        raise ReservedPathLeafError(code)
                    with directory_result.require() as directory:
                        if directory.identity != record.identity:
                            raise ReservedPathLeafError("IDENTITY_CHANGED")
                        _require_current_generic_directory(filesystem, directory)
                        descriptor = getattr(directory, "descriptor", None)
                        try:
                            mtime = (
                                os.fstat(descriptor).st_mtime
                                if isinstance(descriptor, int)
                                else None
                            )
                        except OSError as error:
                            raise ReservedPathLeafError("IO_REFUSED") from error
                    yield GenericTreeEntry(
                        record.relative_path,
                        "directory",
                        record.identity,
                        None,
                        mtime,
                    )
                    continue

                parent_result = filesystem.parent(parent_path)
                if not parent_result.ok:
                    code = parent_result.error.code if parent_result.error is not None else "IO_REFUSED"
                    if entry_changed is not None and code == "MISSING":
                        entry_changed(record.relative_path, "file")  # its folder left since the listing
                        continue
                    if entry_failed is not None:
                        entry_failed(record.relative_path, "file", code)
                        continue
                    raise ReservedPathLeafError(code)
                with parent_result.require() as parent:
                    file_result = filesystem.file(parent, leaf)
                    if not file_result.ok:
                        code = file_result.error.code if file_result.error is not None else "IO_REFUSED"
                        if entry_changed is not None and code == "MISSING":
                            entry_changed(record.relative_path, "file")  # removed since the listing
                            continue
                        if entry_failed is not None:
                            entry_failed(record.relative_path, "file", code)
                            continue
                        raise ReservedPathLeafError(code)
                    with file_result.require() as file:
                        _require_current_generic_directory(filesystem, parent)
                        if file.identity != record.identity:
                            if entry_changed is None:
                                raise ReservedPathLeafError("IDENTITY_CHANGED")
                            entry_changed(record.relative_path, "file")  # replaced since the listing
                            continue
                        descriptor = getattr(file, "descriptor", None)
                        if not isinstance(descriptor, int):
                            raise ReservedPathLeafError("IO_REFUSED")
                        version = file.version()
                        if require_complete:
                            selected_versions[child] = version

                        def require_current(*, version=version, leaf=leaf) -> None:
                            if file.version() != version:
                                raise ReservedPathLeafError("IDENTITY_CHANGED")
                            _require_current_generic_directory(filesystem, parent)
                            with filesystem.file(parent, leaf).require() as current:
                                if current.version() != version:
                                    raise ReservedPathLeafError("IDENTITY_CHANGED")

                        def unchanged(*, relative=record.relative_path) -> bool:
                            """Whether the file is still the version read; a change ends the walk unless `entry_changed` takes it."""
                            if entry_changed is None:
                                require_current()
                                return True
                            try:
                                require_current()
                            except (ReservedPathLeafError, held_fs.HeldFsError) as error:
                                if error.code not in CHANGE_CODES:
                                    raise
                                entry_changed(relative, "file")
                                return False
                            return True

                        try:
                            info = os.fstat(descriptor)
                        except OSError as error:
                            raise ReservedPathLeafError("IO_REFUSED") from error
                        markdown: bytes | None = None
                        if leaf.casefold().endswith(".md") and markdown_header_limit is not None:
                            from . import runtime_resources, vault

                            with runtime_resources.parser_preparation(info.st_size) as preparation:
                                preparation.reserve_source(0)
                                preparation.reserve(preparation.reserved + io.DEFAULT_BUFFER_SIZE)
                                try:
                                    with os.fdopen(os.dup(descriptor), "rb", buffering=io.DEFAULT_BUFFER_SIZE) as stream:
                                        markdown = vault.read_frontmatter_header(
                                            stream, markdown_header_limit, reserve=preparation.reserve_source,
                                        )
                                    text = markdown.decode("utf-8")
                                    frontmatter = vault._FM_PATTERN.match(text)
                                    preparation.reserve_parser(
                                        text, yaml_text=frontmatter.group(1) if frontmatter else None,
                                    )
                                # This file's own header: unterminated, undecodable, or above this one parent's budget.
                                # A busy shared capacity is no fact about the file, so it still ends the walk.
                                except (ValueError, runtime_resources.PreparationBudgetExceeded) as error:
                                    if markdown_header_failed is None:
                                        raise
                                    # A header that changed while it was read is a change, never the file's own failure.
                                    if unchanged():
                                        markdown_header_failed(record.relative_path, error)
                                    continue
                                if not unchanged():
                                    continue
                                yield GenericTreeEntry(
                                    record.relative_path, "file", record.identity, info.st_size,
                                    info.st_mtime, markdown,
                                )
                                unchanged()
                                del text, frontmatter, markdown
                            continue
                        if leaf.casefold().endswith(".md"):
                            read_result = filesystem.read(file)
                            if not read_result.ok:
                                code = (
                                    read_result.error.code
                                    if read_result.error is not None
                                    else "IO_REFUSED"
                                )
                                if entry_failed is not None:
                                    entry_failed(record.relative_path, "file", code)
                                    continue
                                raise ReservedPathLeafError(code)
                            markdown = read_result.require()
                        if not unchanged():
                            continue
                        yield GenericTreeEntry(
                            record.relative_path,
                            "file",
                            record.identity,
                            info.st_size,
                            info.st_mtime,
                            markdown,
                        )
                        unchanged()
            # A walk that takes changes has reported each one; a re-list would refuse what it already took.
            if require_complete and entry_changed is None:
                current_records = _list_candidate_records(
                    filesystem, source_directory, relative, identities=identities,
                    require_complete=True, recursive=recursive, descend=descend, checkpoint=checkpoint,
                )
                if current_records != records:
                    raise ReservedPathLeafError("IDENTITY_CHANGED")
                for child, version in foreground_priority.yielding_in_bulk(selected_versions.items()):
                    if checkpoint is not None:
                        checkpoint()
                    parent_path, leaf = _leaf_spelling(child, physical=True)
                    with filesystem.parent(parent_path).require() as parent:
                        _refuse_private_identity(parent.identity, identities)
                        _require_current_generic_directory(filesystem, parent)
                        with filesystem.file(parent, leaf).require() as current_file:
                            _refuse_private_identity(current_file.identity, identities)
                            if current_file.version() != version:
                                raise ReservedPathLeafError("IDENTITY_CHANGED")
            _require_current_generic_directory(filesystem, source_directory)


def _invalid(reason: str, *, code: str | None = None) -> PathClassification:
    return PathClassification(PathDisposition.INVALID, reason=reason, invalid_code=code)


def changes_path_boundaries(raw: str, normalized: str) -> bool:
    """Whether compatibility normalisation turns a filename character into a separator."""
    return any(raw.count(separator) != normalized.count(separator) for separator in "/\\")


UNSAFE_NAME_REASON = (
    "This name uses a character that becomes a path separator. "
    "Rename the file on disk if it has this name, or use the note's vault path."
)

#: The code that a tree walk reports for a name the path rules refuse without UNSAFE_NAME (`omission_code`).
#: A listing counts such names and never names them: a literal colon or trailing dot is close to an alias.
REFUSED_NAME = "REFUSED_NAME"


def _classify_logical(value: object, *, allow_colon: bool = False) -> PathClassification:
    if not isinstance(value, (str, os.PathLike)):
        return _invalid("path is not textual")
    raw = os.fspath(value)
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        return _invalid("path spelling is invalid")
    normal = unicode_forms.normalize("NFKC", raw)
    classified = _classify_spelling(normal, allow_colon=allow_colon)
    if classified.disposition is PathDisposition.RESERVED or raw == normal:
        return classified
    if not changes_path_boundaries(raw, normal):
        if classified.disposition is PathDisposition.INVALID and kept_as_written(raw):
            # The fold made a name the grammar refuses, such as a full-width colon's colon. The name as
            # written is a plain file name on every platform, so it names the file that holds it.
            kept = _classify_spelling(open_spelling(raw), allow_colon=allow_colon)
            if kept.disposition is not PathDisposition.INVALID:
                return kept
        return classified
    literal = _classify_spelling(raw, allow_colon=allow_colon)
    if literal.blocked:
        return literal
    if classified.blocked and ((not allow_colon and ":" in normal) or _protected_alias(normal, streams=False)):
        return classified
    return _invalid(UNSAFE_NAME_REASON, code="UNSAFE_NAME")


def _protected_alias(normal: str, *, streams: bool) -> bool:
    """Whether `normal` may name a protected path as Windows reads it, which suppresses its diagnostics.

    Empty components and Windows' ignored trailing dots and spaces do not prove a name is safe. With `streams`,
    a colon starts a stream name, so a component names the file before its colon.
    """
    parts: list[str] = []
    for token in normal.replace("\\", "/").split("/"):
        if streams:
            token = token.split(":", 1)[0]
        if token.rstrip(" ") == "..":
            parts.append("..")
        elif part := token.rstrip(" ."):
            parts.append(part)
    if _classify_vault_parts(tuple(parts)).blocked:
        return True
    if ".." in parts:
        # The lexical rewrite is a refusal check and cannot authorize an open.
        collapsed = posixpath.normpath("/" + "/".join(parts)).lstrip("/")
        return bool(collapsed) and _classify_vault_parts(tuple(collapsed.split("/"))).blocked
    return False


def omission_code(value: str) -> str | None:
    """The code under which a listing reports that it left out `value`, without naming it, or None.

    UNSAFE_NAME for a fold that adds a separator, as `classify_logical` decides. REFUSED_NAME for another name
    that the path rules refuse, such as a literal colon or a trailing dot or space. None for a name that the
    rules accept, and for a refused name that may spell a protected path: a listing never hints at one.
    """
    classification = classify_logical(value)
    if classification.disposition is not PathDisposition.INVALID:
        return None
    if classification.invalid_code is not None:
        return classification.invalid_code
    return None if _protected_alias(unicode_forms.normalize("NFKC", value), streams=True) else REFUSED_NAME


def _classify_spelling(text: str, *, allow_colon: bool) -> PathClassification:
    if text != text.strip():
        return _invalid("path spelling is non-canonical")
    if text.startswith(("/", "\\")) or _DRIVE_RE.match(text):
        return _invalid("absolute path spelling is forbidden")
    text = text.replace("\\", "/")
    if text.startswith("//") or "//" in text:
        return _invalid("ambiguous separators are forbidden")
    parts = tuple(text.split("/"))
    if any(part in {"", ".", ".."} for part in parts):
        return _invalid("dot or empty components are forbidden")
    if not allow_colon and any(":" in part for part in parts):
        return _invalid("alternate stream or URI spelling is forbidden")
    if any(part.endswith((".", " ")) for part in parts):
        return _invalid("platform-aliased components are forbidden")
    return _classify_vault_parts(parts)


def open_spelling(value: str) -> str:
    """The spelling a door opens for an existing path, one component at a time.

    Each component opens as its NFKC form, the form every door compares names by. A component
    whose NFKC form the grammar refuses, though the fold adds no separator, opens as its NFC
    form instead: a full-width colon folds to a colon, which no vault name may hold, while the
    name as written is a plain file name on every platform. Canonical composition adds no
    character that the grammar reads, so the NFC form never becomes a colon or a separator.
    A component whose NFC form the grammar refuses too keeps its NFKC form, which the
    classifier then refuses.
    """
    return "/".join(name_key(component) for component in value.replace("\\", "/").split("/"))


def kept_as_written(value: str) -> bool:
    """Whether a component of `value` opens as written, not as its NFKC form (`open_spelling`).

    Such a path names an existing file only through `physical=True`: a door never opens or creates its fold.
    """
    # Per component: a fold that adds a separator (`＼`) keeps its NFKC key, so it is not kept as written.
    return any(
        name_key(component) != unicode_forms.normalize("NFKC", component)
        for component in value.replace("\\", "/").split("/")
    )


def name_key(name: str) -> str:
    """The key under which a door finds one file name in its folder: `open_spelling` of one component."""
    folded = unicode_forms.normalize("NFKC", name)
    # A folder lookup keys every entry, so the grammar runs only where the NFC form could win: never for a
    # decomposed (NFD) name, whose NFC form is its NFKC form, and once per compatibility-character name.
    if folded == name or unicode_forms.normalize("NFC", name) == folded:
        return folded
    return _compatibility_name_key(name)


@functools.lru_cache(maxsize=16_384)
def _compatibility_name_key(name: str) -> str:
    """`name_key` of a name whose NFC and NFKC forms differ.

    The cache holds because the grammar refuses one component by its fixed spelling rules (`_classify_spelling`).
    """
    folded = unicode_forms.normalize("NFKC", name)
    if not changes_path_boundaries(name, folded) and _refused_name(folded):
        composed = unicode_forms.normalize("NFC", name)
        if not _refused_name(composed):
            return composed
    return folded


def _refused_name(name: str) -> bool:
    """Whether the path grammar (`_classify_spelling`) refuses `name` as one path component."""
    return _classify_spelling(name, allow_colon=False).disposition is PathDisposition.INVALID


def _classify_vault_parts(parts: tuple[str, ...]) -> PathClassification:
    below = managed_split_parts(parts, key=_fold)
    return _classify_parts(tuple(_fold(part) for part in (parts if below is None else below)))


def classify_logical(value: object) -> PathClassification:
    """Classify one KB-relative or vault-prefixed spelling without touching disk."""

    if type(value) is str:
        return _classify_logical_text(value, classification_state(), id(_REGISTRY))
    return _classify_logical(value)


def classification_state() -> tuple[str, tuple[str, ...], str]:
    """The naming rules used by the reserved-path caches, including the legacy wrapper."""
    root, unmanaged = managed_state()
    return root, unmanaged, managed_root_key(layout=Layout.NESTED) if bound().layout is Layout.ROOT else root


# A whole-vault walk classifies every entry, and the answer depends only on the
# spelling, the layout naming rules and the registry, which the key carries.
@functools.lru_cache(maxsize=65_536)
def _classify_logical_text(
    value: str, _managed: tuple[str, tuple[str, ...], str], _registry_id: int
) -> PathClassification:
    return _classify_logical(value)


@dataclass(frozen=True, slots=True)
class _Prefilter:
    """What any descriptor's ``matches`` needs of a path, gathered from every descriptor at once.

    A path that meets none of these conditions matches no descriptor. It is a filter, never a
    decider: a path that meets one still runs every descriptor's own ``matches``. The patterns are
    the registry's own, applied at the parts where ``matches`` applies them or at more parts.
    """

    #: The first path component of each exact path and tree.
    heads: frozenset[str]
    #: ``patterns`` and ``tree_patterns``, both tested on the first component.
    head_patterns: tuple[re.Pattern[str], ...]
    leaf_patterns: tuple[re.Pattern[str], ...]
    component_patterns: tuple[re.Pattern[str], ...]
    #: True when a descriptor has a field that this filter has no condition for: every path may match.
    everything: bool = False

    #: The descriptor fields that this filter turns into conditions, and those that ``matches`` never
    #: reads. Both are field names of ``InternalStateDescriptor``, a closed set that its class fixes.
    FILTERED_FIELDS = frozenset({"exact", "trees", "patterns", "tree_patterns", "leaf_patterns",
                                 "component_tree_patterns"})
    UNMATCHED_FIELDS = frozenset({"id", "owner", "placement", "owning_command", "authority_enabled",
                                  "migrates_from_vault", "vault_store", "rebuildable", "kept", "answers", "about_one"})

    @classmethod
    def of(cls, descriptors: tuple[InternalStateDescriptor, ...]) -> _Prefilter:
        known = cls.FILTERED_FIELDS | cls.UNMATCHED_FIELDS
        # A field without a condition here may be a matcher, and a path that only it matches would read ORDINARY.
        everything = any(field.name not in known for each in descriptors for field in fields(each))
        return cls(
            frozenset(path.partition("/")[0] for each in descriptors for path in (*each.exact, *each.trees)),
            tuple(pattern for each in descriptors for pattern in (*each.patterns, *each.tree_patterns)),
            tuple(pattern for each in descriptors for pattern in each.leaf_patterns),
            tuple(pattern for each in descriptors for pattern in each.component_tree_patterns),
            everything,
        )

    def may_match(self, parts: tuple[str, ...]) -> bool:
        if self.everything:
            return True
        if not parts:
            return False
        # The first component of the joined path, as ``matches`` compares exact paths and trees.
        return (
            parts[0].partition("/")[0] in self.heads
            or any(pattern.fullmatch(parts[0]) for pattern in self.head_patterns)
            or any(pattern.fullmatch(parts[-1]) for pattern in self.leaf_patterns)
            or any(pattern.fullmatch(part) for part in parts for pattern in self.component_patterns)
        )


#: The registry that the prefilter was built from, and the prefilter.
_PREFILTER: tuple[tuple[InternalStateDescriptor, ...], _Prefilter] | None = None


def _prefilter() -> _Prefilter:
    """The prefilter of the current registry, which holds the replica descriptor too.

    The registry is an immutable tuple, so its identity names its value, as in the classification cache.
    """
    global _PREFILTER
    prepared = _PREFILTER
    if prepared is None or prepared[0] is not _REGISTRY:
        prepared = _PREFILTER = (_REGISTRY, _Prefilter.of(_REGISTRY))
    return prepared[1]


def _classify_parts(parts: tuple[str, ...]) -> PathClassification:
    canonical = managed_root_rel() if not parts else managed_join("/".join(parts))
    replica = _DESCRIPTOR_BY_ID[REPLICA_DESCRIPTOR_ID]
    # A relayout keeps a private replica for older readers at this one previous spelling.
    legacy_replica = (
        len(parts) > 1 and parts[1] in replica.trees and bound().layout is Layout.ROOT
        and is_managed_root_name(parts[0], layout=Layout.NESTED, key=_fold)
        and not outside_managed_root(parts[0], key=_fold)
    )
    if not legacy_replica and not _prefilter().may_match(parts):
        return PathClassification(PathDisposition.ORDINARY, canonical=canonical)
    if legacy_replica or replica.matches(parts):
        return PathClassification(
            PathDisposition.RESERVED,
            descriptor_id=replica.id,
            canonical=canonical,
            reason="path is reserved for an owning subsystem",
        )
    matches = tuple(descriptor for descriptor in _REGISTRY if descriptor.matches(parts))
    if not matches:
        return PathClassification(PathDisposition.ORDINARY, canonical=canonical)
    if len(matches) != 1:
        return _invalid("internal-state registry is ambiguous")
    return PathClassification(
        PathDisposition.RESERVED,
        descriptor_id=matches[0].id,
        canonical=canonical,
        reason="path is reserved for an owning subsystem",
    )


_IdentityKey = tuple[int, int, str]


def _identity_key(identity: held_fs.StableIdentity) -> _IdentityKey:
    return identity.device, identity.inode, identity.kind


@dataclass(frozen=True, slots=True)
class IdentityCatalogue:
    """Stable identities published for currently reachable private state."""

    identities: Mapping[_IdentityKey, str]
    published_paths: Mapping[
        _IdentityKey, tuple[tuple[str, str], ...]
    ] | None = None
    vault_root: Path | None = None
    generation: str | None = None
    """The reserved-identity token this inventory was proved against.

    ``None`` means unproved: a raw scan nobody has bound to a generation yet, or
    a working snapshot merged for one call.  Only a stamped inventory may be
    carried across a change of this process's role, and only while
    :func:`revalidate_identity_catalogue_generation` still agrees with it.
    """
    _components: tuple[IdentityCatalogue, ...] = ()
    _merge_baseline: IdentityCatalogue | None = None
    _conflicts: HashTrieSet[_IdentityKey] | None = None

    @classmethod
    def from_vault(
        cls, vault_root: Path, *, checkpoint: Callable[[], None] | None = None,
        after_walk: Callable[[], None] | None = None,
    ) -> IdentityCatalogue:
        """Acquire current private identities through the no-follow substrate.

        This constructor is for startup/recovery and tests.  Live owners publish
        their identities while holding their own coordination primitive.
        """

        root = Path(vault_root)
        acquired = held_fs.acquire(root)
        if not acquired.ok:
            raise RuntimeError("reserved identity catalogue could not acquire the vault")
        published: dict[_IdentityKey, str] = {}
        published_paths: dict[_IdentityKey, list[tuple[str, str]]] = {}

        def add(
            identity: held_fs.StableIdentity,
            descriptor_id: str,
            logical_name: str,
        ) -> None:
            key = _identity_key(identity)
            prior = published.get(key)
            if prior is not None and prior != descriptor_id:
                raise RuntimeError("one private filesystem identity maps to multiple owners")
            published[key] = descriptor_id
            published_paths.setdefault(key, []).append(
                (descriptor_id, logical_name)
            )

        def walk(
            filesystem: held_fs.HeldFilesystem,
            directory: held_fs.HeldDirectory,
            prefix: str,
            seen_directories: set[_IdentityKey],
        ) -> None:
            with closing(_identity_scan_children(filesystem, directory, prefix, checkpoint)) as records:
                entries = foreground_priority.yielding_in_bulk(records) if checkpoint is None else records
                for record in entries:
                    relative = (
                        f"{prefix}/{record.relative_path}"
                        if prefix
                        else record.relative_path
                    )
                    logical = classify_logical(relative)
                    if logical.disposition is PathDisposition.RESERVED:
                        descriptor_id = logical.descriptor_id
                        assert descriptor_id is not None
                        add(
                            record.identity,
                            descriptor_id,
                            managed_join(relative),
                        )
                    if record.identity.kind != "directory":
                        continue
                    if (
                        not prefix
                        and outside_managed_root(record.relative_path)
                        and logical.disposition is not PathDisposition.RESERVED
                    ):
                        # An entry outside a root vault's managed root holds no private state unless the
                        # registry reserves it, and an unreadable folder in it (a repository's, an
                        # editor's) must not fail the whole catalogue.
                        continue
                    key = _identity_key(record.identity)
                    if key in seen_directories:
                        raise RuntimeError(
                            "reserved identity catalogue encountered a directory cycle"
                        )
                    child = filesystem.parent(managed_join(relative))
                    if not child.ok:
                        raise RuntimeError(
                            "reserved identity catalogue could not retain a KB directory"
                        )
                    with child.require() as retained:
                        if retained.identity != record.identity:
                            raise RuntimeError(
                                "reserved identity catalogue observed directory drift"
                            )
                        seen_directories.add(key)
                        try:
                            walk(filesystem, retained, relative, seen_directories)
                        finally:
                            seen_directories.remove(key)

        with acquired.require() as filesystem:
            kb_parent = filesystem.parent(managed_root_rel())
            if not kb_parent.ok:
                if kb_parent.error is not None and kb_parent.error.code == "MISSING":
                    return cls(
                        MappingProxyType({}),
                        MappingProxyType({}),
                        Path(os.path.abspath(root)),
                    )
                raise RuntimeError("reserved identity catalogue could not acquire the KB")
            with kb_parent.require() as knowledge_base:
                walk(
                    filesystem,
                    knowledge_base,
                    "",
                    {_identity_key(knowledge_base.identity)},
                )
        if after_walk is not None:
            after_walk()
        return cls(
            MappingProxyType(published),
            MappingProxyType(
                {key: tuple(values) for key, values in published_paths.items()}
            ),
            Path(os.path.abspath(root)),
        )

    def descriptor_for(self, identity: held_fs.StableIdentity) -> str | None:
        if self._components:
            descriptors = {
                descriptor
                for catalogue in self._components
                if (descriptor := catalogue.descriptor_for(identity)) is not None
            }
            if len(descriptors) > 1:
                raise RuntimeError("one private filesystem identity maps to multiple owners")
            return next(iter(descriptors), None)
        key = _identity_key(identity)
        descriptor_id = self.identities.get(key)
        if descriptor_id is None or self.published_paths is None:
            return descriptor_id
        root = self.vault_root
        if root is None:
            return None
        reachable: set[str] = set()
        for candidate_descriptor, logical_name in self.published_paths.get(key, ()):
            try:
                current = _lstat_identity(root / logical_name)
            except (FileNotFoundError, OSError):
                continue
            if _identity_key(current) == key:
                reachable.add(candidate_descriptor)
        if len(reachable) > 1:
            raise RuntimeError("one private filesystem identity maps to multiple owners")
        return next(iter(reachable), None)


_IDENTITY_SCAN_BATCH = 32


def _identity_scan_children(
    filesystem: held_fs.HeldFilesystem,
    directory: held_fs.HeldDirectory,
    prefix: str,
    checkpoint: Callable[[], None] | None,
) -> Iterator[held_fs.SagaRecord]:
    """Reach a checkpoint before taking the identities of each batch in a large directory."""
    if checkpoint is None:
        children = filesystem.children(directory)
        if not children.ok:
            raise RuntimeError("reserved identity catalogue could not enumerate the KB")
        yield from children.require()
        return

    filtered = 0

    def reserved_leaf(name: str) -> bool:
        nonlocal filtered
        filtered += 1
        if filtered == _IDENTITY_SCAN_BATCH:
            filtered = 0
            checkpoint()
        relative = f"{prefix}/{name}" if prefix else name
        return classify_logical(relative).disposition is PathDisposition.RESERVED

    # Directory hints only prune leaves that the registry cannot own. Every
    # retained candidate still passes the no-follow identity check in children().
    with closing(filesystem.iter_names(directory, keep_file=reserved_leaf)) as names:
        while True:
            checkpoint()
            try:
                batch = tuple(islice(names, _IDENTITY_SCAN_BATCH))
            except held_fs.HeldFsError as error:
                raise RuntimeError("reserved identity catalogue could not enumerate the KB") from error
            if not batch:
                return
            children = filesystem.children(directory, names=batch)
            if not children.ok:
                raise RuntimeError("reserved identity catalogue could not enumerate the KB")
            yield from children.require()


_PUBLISHED_IDENTITY_LOCK = threading.RLock()


@dataclass
class _PublicationIndex:
    """Immutable publication snapshots with updates proportional to changed names."""

    owners: HashTrieMap = field(default_factory=HashTrieMap)
    identities: HashTrieMap = field(default_factory=HashTrieMap)
    paths: HashTrieMap = field(default_factory=HashTrieMap)
    conflicts: HashTrieSet = field(default_factory=HashTrieSet)
    baseline: IdentityCatalogue | None = None


_PUBLISHED_OWNER_IDENTITIES: dict[str, _PublicationIndex] = {}
_BASELINE_IDENTITY_CATALOGUES: dict[str, IdentityCatalogue] = {}
_SCHEDULED_IDENTITY_WARMS: set[str] = set()
_PROMOTION_IDENTITY_PROOFS: dict[str, object] = {}
#: A standby's inventory that serves after promotion until the promoted worker's own proof replaces it.
_CARRIED_IDENTITY_CATALOGUES: dict[str, IdentityCatalogue] = {}
_WHOLE_BUDGET_IDENTITY_WAIT: ContextVar[bool] = ContextVar("whole_budget_identity_wait", default=False)


@dataclass(slots=True)
class IdentityWaitSkipped:
    """What a read without a wait met. One inside another shares it, so the outer read hears of each refusal."""

    refused: bool = False


_SKIP_IDENTITY_CATALOGUE_WAIT: ContextVar[IdentityWaitSkipped | None] = ContextVar(
    "skip_identity_catalogue_wait", default=None)


def identity_wait_refused() -> bool:
    """Whether the running read had to leave out a file that the private path check has not cleared yet."""
    skipped = _SKIP_IDENTITY_CATALOGUE_WAIT.get()
    return skipped is not None and skipped.refused


@contextmanager
def without_identity_catalogue_wait() -> Iterator[IdentityWaitSkipped]:
    """Keep the typed warming outcome when a read can serve other evidence."""
    skipped = _SKIP_IDENTITY_CATALOGUE_WAIT.get() or IdentityWaitSkipped()
    token = _SKIP_IDENTITY_CATALOGUE_WAIT.set(skipped)
    try:
        yield skipped
    finally:
        _SKIP_IDENTITY_CATALOGUE_WAIT.reset(token)


@contextmanager
def with_identity_catalogue_wait() -> Iterator[None]:
    """Wait for the check again, inside a read that skipped the wait and lost more than single files by it."""
    token = _SKIP_IDENTITY_CATALOGUE_WAIT.set(None)
    try:
        yield
    finally:
        _SKIP_IDENTITY_CATALOGUE_WAIT.reset(token)


@contextmanager
def whole_budget_identity_wait() -> Iterator[None]:
    """Let a read on its own worker, which no write or reply follows, wait for a build with all of its budget."""
    token = _WHOLE_BUDGET_IDENTITY_WAIT.set(True)
    try:
        yield
    finally:
        _WHOLE_BUDGET_IDENTITY_WAIT.reset(token)


class _IdentityBuildDeferred(foreground_priority.BulkCancelled):
    """The scan lost its generation or started before the promotion it must prove."""


@dataclass(slots=True)
class _BaselineFlight:
    """One cold inventory build, shared by every caller that arrives during it."""

    done: threading.Event
    catalogue: IdentityCatalogue | None = None
    error: BaseException | None = None
    #: The leader's own stop ended it. That says nothing about the inventory, so a follower builds it.
    cancelled: bool = False


_BASELINE_IDENTITY_FLIGHTS: dict[str, _BaselineFlight] = {}
#: When the running build started and how the last ones failed, for a warming diagnostic.
_IDENTITY_BUILDS = build_record.BuildRecord()

#: How long a follower may wait on the one build already running.  Deliberately
#: NOT the mutation-gate budget: a follower waits on an in-process Event, which
#: holds no gate and blocks no writer, so a short cap prevents nothing and only
#: buys refusals.  It is sized to the work it absorbs instead -- the cold walk
#: that motivated this single-flight was measured at ~12 s -- so concurrent cold
#: readers wait for the one build rather than being refused while it runs.
#: The request-budget cap below is MCP-only: `request_budget.set_current` has
#: one production caller, the MCP request context, so REST and CLI callers and
#: reconcile-class MCP tools have no bound budget and can wait up to this
#: ceiling.
_FLIGHT_WAIT_SECONDS = 120.0
#: What a follower leaves of the caller's budget for the write that follows:
#: the guard's own acquire timeout. The delivery reserve is subtracted as well,
#: so a follower never hands the write a budget that is already spent.
_FOLLOWER_GUARD_RESERVE_SECONDS = 5.0


def _flight_wait_seconds() -> float:
    """The follower's budget, capped by the caller's own deadline when it has one.

    An interactive caller must still get the typed unavailable outcome inside
    its own request deadline rather than at this ceiling.  A caller with no
    bound budget -- a background warm, a CLI -- waits for the build.
    """

    budget = request_budget.current()
    if budget is None:
        return _FLIGHT_WAIT_SECONDS
    if _WHOLE_BUDGET_IDENTITY_WAIT.get():
        return min(_FLIGHT_WAIT_SECONDS, max(0.0, budget.remaining()))
    return min(
        _FLIGHT_WAIT_SECONDS,
        max(
            0.0,
            budget.remaining()
            - request_budget.DELIVERY_RESERVE_SECONDS
            - _FOLLOWER_GUARD_RESERVE_SECONDS,
        ),
    )


@call_spans.timed("reserved.identity.baseline_wait")
def _await_baseline_flight(
    flight: _BaselineFlight,
    timeout: float,
) -> IdentityCatalogue | None:
    """Wait a bounded time on the one build already running, then answer typed.

    A follower never starts a duplicate scan.  It receives the leader's
    inventory, re-raises the leader's failure so nothing weaker than the
    fail-closed outcome escapes, or gives up inside the same budget the
    coordination boundary itself uses and reports the boundary unavailable.
    A leader that its own stop ended leaves no answer: the follower gets None
    and claims the build itself.
    """

    # The leader may be the background warm, which yields to requests: this wait must not count as one.
    with foreground_priority.awaiting_bulk():
        finished = flight.done.wait(timeout)
    if not finished:
        raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
    if flight.error is not None:
        raise flight.error
    if flight.cancelled:
        return None
    if flight.catalogue is None:
        raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
    return flight.catalogue


def _warm_baseline_identity_catalogue(vault_root: Path) -> IdentityCatalogue | None:
    """Return the inventory this process already holds, or nothing at all.

    Reads no directory and takes no coordination, so an interactive caller can
    ask whether a snapshot exists without becoming the one that builds it.
    """

    with _PUBLISHED_IDENTITY_LOCK:
        return _BASELINE_IDENTITY_CATALOGUES.get(_vault_identity_key(vault_root))


def identity_catalogue_ready(vault_root: Path) -> bool:
    """Whether a private-identity inventory is available without building one."""

    return _warm_baseline_identity_catalogue(vault_root) is not None


def invalidate_identity_catalogue(vault_root: Path) -> None:
    """Discard a warm inventory when an owner cannot register a completed file effect.

    The advancing scopes that hold it log no names, so a standby's inventory is discarded as well.
    """
    key = _vault_identity_key(vault_root)
    for scope in _ACTIVE_IDENTITY_COORDINATION.get():
        if scope.key == key and scope.changes is not None:
            scope.changes.unexplained = True
    with _PUBLISHED_IDENTITY_LOCK:
        _drop_identity_catalogue(key)


def _drop_identity_catalogue(vault_key: str) -> None:
    """Forget the installed inventory and its promotion state. Hold the lock."""
    _BASELINE_IDENTITY_CATALOGUES.pop(vault_key, None)
    _CARRIED_IDENTITY_CATALOGUES.pop(vault_key, None)


def _proved_identity_catalogue(vault_key: str) -> IdentityCatalogue | None:
    """The installed inventory, unless it is a carried one that awaits this worker's proof.

    The caller holds ``_PUBLISHED_IDENTITY_LOCK``. Readers use a carried inventory; the proof build does not.
    """
    cached = _BASELINE_IDENTITY_CATALOGUES.get(vault_key)
    return None if cached is not None and _CARRIED_IDENTITY_CATALOGUES.get(vault_key) is cached else cached


def identity_catalogue_warm_state(vault_root: Path) -> dict[str, object]:
    """The inventory build's state for a warming diagnostic (`build_record.BuildRecord.state`)."""

    return _IDENTITY_BUILDS.state(_vault_identity_key(vault_root), ready=identity_catalogue_ready(vault_root))


#: How often a reader looks for the background build before that build has registered its flight.
_WARM_FLIGHT_POLL_SECONDS = 0.05
_WARM_FAILURE_RETRY_SECONDS = 1.0
_WARM_FAILURE_MAX_RETRY_SECONDS = 30.0


@call_spans.timed("reserved.identity.warm_wait")
def await_identity_catalogue_warm(vault_root: Path, timeout: float) -> bool:
    """Wait at most ``timeout`` seconds for the background inventory build; True once one is ready.

    A fresh process has no inventory until its first warm finishes, which takes seconds on a small
    vault. Waiting that long lets the first turn get its context instead of a warming outcome. The
    reader only waits on the build already scheduled: it never starts or leads one. For a reader that
    holds no boundary.
    """

    if _identity_coordination_active(vault_root):
        # The build needs the identity coordination this caller holds: waiting would only run out the clock.
        return identity_catalogue_ready(vault_root)
    vault_key = _vault_identity_key(vault_root)
    deadline = time.monotonic() + max(0.0, timeout)
    # The build registers its flight on its own thread, so it can be absent for a moment after scheduling.
    followed = False
    # The caller is a read holding no boundary, so it leaves the in-flight count rather than releasing
    # every bulk pass: other requests keep their priority while it waits.
    with foreground_priority.outside_foreground():
        while not identity_catalogue_ready(vault_root):
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            with _PUBLISHED_IDENTITY_LOCK:
                flight = _BASELINE_IDENTITY_FLIGHTS.get(vault_key)
                scheduled = vault_key in _SCHEDULED_IDENTITY_WARMS
            if flight is not None:
                followed = True
                flight.done.wait(left)
            elif followed and not scheduled:
                # The build ended without an inventory (it failed or was stopped): nothing more is coming.
                return False
            else:
                time.sleep(min(_WARM_FLIGHT_POLL_SECONDS, left))
    return True


def revalidate_identity_catalogue_generation(vault_root: Path) -> bool:
    """Prove a carried inventory against the vault's current identity generation.

    A process that built its inventory in one role and serves in another -- a
    standby that warmed caches and was then promoted -- carries a snapshot the
    outgoing worker may have invalidated.  Publications made in another process
    are invisible here, so the shared generation is the only evidence that the
    carried inventory still covers the vault.  A mismatch that the token's change
    log cannot explain, or an inventory that was never bound to a generation at
    all, drops it: the next caller rebuilds rather than reusing a snapshot proved
    under an older token.

    This is deliberately a *promotion-time* check, not a per-reuse one, and that
    scoping is unreviewed judgment rather than a derived requirement.  The
    argument: every exact owner bumps the token on an ordinary publish, so
    proving it on each warm reuse would invalidate the inventory constantly and
    charge the next generic read a whole-vault walk -- reintroducing the stall
    this single-flight exists to remove, on a far more frequent trigger.  Within
    one process's role the live publication layer already covers cooperative
    churn; what it cannot see is another process's publications, which is
    exactly what changes hands at promotion.  If that reasoning is wrong, the
    fix is to call this from every reuse site and fund the rebuild cost, not to
    weaken what it refuses.

    One window this does not close: between the moment a standby builds its
    inventory and the moment it is promoted, the standby's own warm-time reads
    use that inventory while the outgoing worker's publications are invisible to
    it.  That is pre-existing and identical on base, and promotion is where it
    ends, not where it never happened.
    """

    return identity_catalogue_refusal(vault_root) is None


def identity_catalogue_refusal(vault_root: Path) -> str | None:
    """Why the carried inventory was refused, or ``None`` when it still holds.

    Same check and same effect as :func:`revalidate_identity_catalogue_generation`
    -- this is the one that does the work -- but it names the cause so a
    promotion record can distinguish a vault that moved from a gate that was
    merely busy.  Both refuse identically; only the record differs.

    ``absent``            nothing was carried, so there is nothing to prove.
    ``token-unreadable``  the shared token could not be read or parsed.
    ``gate-busy``         the coordination boundary refused admission.
    ``unproved``          the inventory was never bound to a generation.
    ``generation-moved``  the vault's token advanced under the inventory, and the
                          change log does not name every private name changed since.

    When the change log names them, the carried inventory comes forward over
    them, stamped with the current token, and carries.
    """

    vault_key = _vault_identity_key(vault_root)
    with _PUBLISHED_IDENTITY_LOCK:
        cached = _BASELINE_IDENTITY_CATALOGUES.get(vault_key)
    if cached is None:
        return "absent"

    cause: str | None = None
    current: str | None = None
    replayed: IdentityCatalogue | None = None
    try:
        # Read the token under the exclusive, non-advancing boundary so the
        # comparison cannot race a bump.  One gate round trip, only at promotion.
        with _identity_coordination_scope(
            vault_root, identity_may_change=False
        ) as token:
            current = token
            if current is not None and cached.generation not in (None, current):
                replayed = _replay_identity_changes(vault_root, cached, current)
    except (RuntimeError, OSError):
        # A token that cannot be read is not evidence of currency; it is a
        # mismatch.  Raising here would escape into promotion after the writer
        # lease was already taken, stranding a lease-holding process that never
        # finished promoting, and every retry would repeat it.
        cause = "token-unreadable"
    except OpError:
        # A gate we cannot enter is not evidence of currency either.  The named
        # classes keep a programming error in this block surfacing instead of
        # being swallowed as a refusal.
        cause = "gate-busy"

    if cause is None:
        generation = cached.generation
        if generation is None:
            cause = "unproved"
        elif generation == current:
            return None
        elif replayed is None:
            cause = "generation-moved"
        else:
            with _PUBLISHED_IDENTITY_LOCK:
                if _BASELINE_IDENTITY_CATALOGUES.get(vault_key) is cached:
                    _BASELINE_IDENTITY_CATALOGUES[vault_key] = replayed
                    return None
            cause = "generation-moved"

    with _PUBLISHED_IDENTITY_LOCK:
        if _BASELINE_IDENTITY_CATALOGUES.get(vault_key) is cached:
            _drop_identity_catalogue(vault_key)
    return cause


def _replay_identity_changes(
    vault_root: Path, cached: IdentityCatalogue, current: str,
) -> IdentityCatalogue | None:
    """Bring an inventory forward over the logged name changes since its stamp, or None. It is a carried one, or one
    whose walk began at its stamp and was crossed by those changes.

    Each advance links the token it replaced, and each advancing scope that ended normally logs the
    names it published. An advance without both, such as one by a previous release or by a scope
    that failed or crashed, breaks the chain. The caller holds the gate and every owner domain, so
    no name changes while this rereads the logged names.
    """
    if cached.published_paths is None or cached.generation is None:
        return None
    changed = identity_change_log.changes_since(_identity_token_path(vault_root), cached.generation, current)
    if changed is None:
        return None
    names, families = changed

    identities = dict(cached.identities)
    paths = {key: list(entries) for key, entries in cached.published_paths.items()}
    targets = set(names)
    for entries in paths.values():
        targets.update(entry for entry in entries if entry[0] in families)
    if len(targets) > _IDENTITY_REPLAY_NAME_LIMIT:
        return None
    for key, entries in list(paths.items()):
        kept = [entry for entry in entries if entry not in targets]
        if len(kept) == len(entries):
            continue
        if kept:
            paths[key] = kept
        else:
            del paths[key]
            identities.pop(key, None)
    root = Path(os.path.abspath(vault_root))
    for descriptor_id, logical_name in sorted(targets):
        classification = classify_logical(logical_name)
        if classification.disposition is not PathDisposition.RESERVED or classification.descriptor_id != descriptor_id:
            return None
        try:
            observed = _lstat_identity(root / logical_name)
        except FileNotFoundError:
            continue
        except OSError:
            return None
        key = _identity_key(observed)
        if identities.setdefault(key, descriptor_id) != descriptor_id:
            return None  # Two owners claim one file; the walk decides.
        paths.setdefault(key, []).append((descriptor_id, logical_name))
    log.info("identity inventory brought forward over %d private names", len(targets))
    return IdentityCatalogue(
        MappingProxyType(identities),
        MappingProxyType({key: tuple(entries) for key, entries in paths.items()}),
        cached.vault_root,
        generation=current,
    )


#: The warming component a write or read names while the private-identity inventory is cold here.
IDENTITY_WARMING_COMPONENT = "reserved_identity"
IDENTITY_WARMING_MESSAGE = "the private path check is still running"


def is_identity_warming(error: BaseException) -> bool:
    """Whether ``error`` is the refusal of a read that met the private-identity inventory still building."""
    return (
        isinstance(error, OpError)
        and error.code == "MUTATION_WARMING"
        and error.details.get("warming_component") == IDENTITY_WARMING_COMPONENT
    )


def _builds_in_background_only(vault_key: str) -> bool:
    """A managed or promoting process builds the inventory on its warm thread only, never inline."""
    from . import readiness

    with _PUBLISHED_IDENTITY_LOCK:
        promotion_pending = vault_key in _PROMOTION_IDENTITY_PROOFS
    return promotion_pending or readiness.runtime_managed()


def identity_inventory_warming(vault_root: Path) -> bool:
    """Whether a generic read inside a mutation boundary would answer MUTATION_WARMING here.

    A write admits only once this is False. Admitted earlier, it would change the vault and then
    meet the refusal in its own reply, which cannot say whether the change landed. A caller that
    already holds a boundary or identity coordination is inside an admitted write.
    """
    if (identity_catalogue_ready(vault_root) or foreground_priority._holds_a_boundary()
            or _identity_coordination_active(vault_root)):
        return False
    return _builds_in_background_only(_vault_identity_key(vault_root))


def warm_identity_catalogue_before_boundary(vault_root: Path) -> None:
    """Start a managed warm or build an offline catalogue before mutation."""
    if identity_catalogue_ready(vault_root) or _identity_coordination_active(vault_root):
        return
    if _builds_in_background_only(_vault_identity_key(vault_root)):
        # The write's admission gate waits for this warm under the write's own wait rules.
        schedule_identity_catalogue_warm(vault_root)
        return
    try:
        _baseline_identity_catalogue(vault_root)
    except AssertionError:
        raise
    except Exception as error:  # noqa: BLE001 - a best-effort warm never refuses a write
        log.warning(
            "identity catalogue pre-boundary warm failed: %s", type(error).__name__
        )


def identity_projection_wait(vault_root: Path) -> float:
    """Return an open-ended wait until the promoted process publishes a proved inventory."""
    if not _PROMOTION_IDENTITY_PROOFS:
        return 0.0
    vault_key = _vault_identity_key(vault_root)
    with _PUBLISHED_IDENTITY_LOCK:
        return float("inf") if vault_key in _PROMOTION_IDENTITY_PROOFS else 0.0


#: A promoted worker serves the standby's inventory while its own walk proves it again.
IDENTITY_PROOF_CARRIED = "carried-unproved"
#: A promoted worker holds no inventory until its walk finishes, so its writes answer warming.
IDENTITY_PROOF_REBUILDING = "rebuilding"
#: Doctor fails a proof that has found the identity gate busy this long. An owner's name change holds
#: the gate for well under a second; only another process's fenced fallback walk holds it for minutes.
IDENTITY_PROOF_BUSY_FAIL_SECONDS = 300.0
#: Per vault: busy attempts in a row and when the first began (monotonic), while the gate stays busy.
_IDENTITY_PROOF_BUSY: dict[str, tuple[int, float]] = {}


def identity_proof_state(vault_root: Path) -> dict[str, object] | None:
    """The promoted worker's owed inventory proof, or None when this process owes none.

    While a proof is owed, Markdown projection, bulk view publication and replica staging wait. ``walk``
    is the build record: whether the walk runs and how often it failed since its last success.
    ``busy``, while present, counts the attempts in a row that found the identity gate busy and how
    long ago the first began.
    """
    vault_key = _vault_identity_key(vault_root)
    with _PUBLISHED_IDENTITY_LOCK:
        if vault_key not in _PROMOTION_IDENTITY_PROOFS:
            return None
        carried = vault_key in _CARRIED_IDENTITY_CATALOGUES
        busy = _IDENTITY_PROOF_BUSY.get(vault_key)
    state: dict[str, object] = {
        "state": IDENTITY_PROOF_CARRIED if carried else IDENTITY_PROOF_REBUILDING,
        "walk": _IDENTITY_BUILDS.state(vault_key, ready=False),
    }
    if busy is not None:
        state["busy"] = {"attempts": busy[0], "seconds": round(time.monotonic() - busy[1], 1)}
    return state


def schedule_identity_catalogue_warm(vault_root: Path, *, defer_projections: bool = False) -> None:
    """Single-flight a cold inventory build away from the request thread.

    Promotion arms the pause and drops the carried inventory under the same lock.
    When a build is in flight, the scheduled warm follows it before taking a fresh sample.
    The flight registry allows only one walk at a time.
    """
    _schedule_identity_catalogue_warm(vault_root, defer_projections=defer_projections, keep_carried=False)


def prove_carried_identity_catalogue(vault_root: Path) -> None:
    """Arm the promotion pause and prove the carried inventory again, which serves meanwhile.

    A previous release can change a private name without advancing the token, so an equal
    generation does not prove the inventory. The proof replaces it once a sample taken after
    arming installs.
    """
    _schedule_identity_catalogue_warm(vault_root, defer_projections=True, keep_carried=True)


def _schedule_identity_catalogue_warm(vault_root: Path, *, defer_projections: bool, keep_carried: bool) -> None:
    vault_key = _vault_identity_key(vault_root)
    with _PUBLISHED_IDENTITY_LOCK:
        if defer_projections:
            _PROMOTION_IDENTITY_PROOFS[vault_key] = object()
            carried = _BASELINE_IDENTITY_CATALOGUES.get(vault_key) if keep_carried else None
            if carried is None:
                _drop_identity_catalogue(vault_key)
            else:
                _CARRIED_IDENTITY_CATALOGUES[vault_key] = carried
        if _proved_identity_catalogue(vault_key) is not None:
            return
        if vault_key in _SCHEDULED_IDENTITY_WARMS:
            return
        if vault_key in _BASELINE_IDENTITY_FLIGHTS and vault_key not in _PROMOTION_IDENTITY_PROOFS:
            return
        _SCHEDULED_IDENTITY_WARMS.add(vault_key)

    def proof_owed() -> bool:
        # Only this thread ends a promotion's pause: no reader reschedules while a carried
        # inventory serves, and a dropped one would leave every write warming.
        with _PUBLISHED_IDENTITY_LOCK:
            return vault_key in _PROMOTION_IDENTITY_PROOFS

    def _warm() -> None:
        released = False
        last_failure = None
        retry = _WARM_FAILURE_RETRY_SECONDS
        try:
            with foreground_priority.bulk():
                while True:
                    failure = None
                    try:
                        _baseline_identity_catalogue(vault_root, background=True)
                    except _IdentityBuildDeferred:
                        foreground_priority.wait_for_retry(_WARM_FLIGHT_POLL_SECONDS)
                        continue
                    except OpError as error:
                        if _gate_busy(error):
                            # Not a failure, but doctor must see a gate that stays busy.
                            with _PUBLISHED_IDENTITY_LOCK:
                                attempts, since = _IDENTITY_PROOF_BUSY.get(vault_key, (0, time.monotonic()))
                                _IDENTITY_PROOF_BUSY[vault_key] = (attempts + 1, since)
                            foreground_priority.wait_for_retry(_WARM_FLIGHT_POLL_SECONDS)
                            continue
                        if error.code != "MUTATION_LOCK_UNAVAILABLE" and not proof_owed():
                            raise
                        failure = error.code
                    except (OSError, RuntimeError) as error:
                        # The held filesystem and generation reads can recover on another attempt.
                        failure = type(error).__name__
                    except Exception as error:
                        if not proof_owed():
                            raise
                        failure = type(error).__name__
                    with _PUBLISHED_IDENTITY_LOCK:
                        _IDENTITY_PROOF_BUSY.pop(vault_key, None)
                        # Promotion can arm after a standby flight publishes and before it returns.
                        released = vault_key not in _PROMOTION_IDENTITY_PROOFS
                        if released:
                            _SCHEDULED_IDENTITY_WARMS.discard(vault_key)
                    if failure is not None and failure != last_failure:
                        # The error message can name a private reserved path.
                        log.warning("identity catalogue background warm failed: %s", failure)
                    if released:
                        return
                    if failure is not None:
                        foreground_priority.wait_for_retry(retry)
                        retry = min(retry * 2, _WARM_FAILURE_MAX_RETRY_SECONDS)
                    last_failure = failure
        except BaseException as error:  # noqa: BLE001 - a background warm never raises
            log.warning("identity catalogue background warm stopped: %s", type(error).__name__)
        finally:
            with _PUBLISHED_IDENTITY_LOCK:
                _IDENTITY_PROOF_BUSY.pop(vault_key, None)
                if not released:
                    _SCHEDULED_IDENTITY_WARMS.discard(vault_key)

    try:
        threading.Thread(
            target=_warm,
            name="exomem-identity-catalogue-warm",
            daemon=True,
        ).start()
    except Exception:  # noqa: BLE001 - a thread-start failure cannot fail a caller
        with _PUBLISHED_IDENTITY_LOCK:
            _SCHEDULED_IDENTITY_WARMS.discard(vault_key)
        log.warning("identity catalogue background warm could not start")


def _install_baseline_identity_catalogue(
    vault_key: str,
    candidate: IdentityCatalogue,
    *,
    promotion: object | None,
) -> IdentityCatalogue:
    """Publish one built inventory, keeping whatever a racing build installed.

    Only the promoted worker's proof replaces a carried inventory. A proof stamped with the token
    trims the change log to what follows that token. Every caller holds the gate and has drained
    the owner domains, so no record is appended meanwhile.
    """

    with _PUBLISHED_IDENTITY_LOCK:
        existing = _proved_identity_catalogue(vault_key)
        if existing is not None:
            return existing
        required = _PROMOTION_IDENTITY_PROOFS.get(vault_key)
        if required is not None and (promotion is not required or candidate.generation is None):
            raise _IdentityBuildDeferred()
        _drop_identity_catalogue(vault_key)
        _BASELINE_IDENTITY_CATALOGUES[vault_key] = candidate
        if required is not None:
            del _PROMOTION_IDENTITY_PROOFS[vault_key]
    if candidate.generation is not None and candidate.vault_root is not None:
        # Older records serve only carries stamped before this proof; dropping them bounds how long the
        # log keeps private names that no longer exist.
        identity_change_log.trim(_identity_token_path(candidate.vault_root), candidate.generation)
    return candidate


def _stamp_identity_generation(
    candidate: IdentityCatalogue,
    generation: str | None,
) -> IdentityCatalogue:
    """Bind an inventory to the reserved-identity generation that proved it.

    Only the token the coordinating scope itself yielded counts as proof.  A
    build nested inside a boundary its caller already holds, or one coordinated
    by a manager that publishes no token, leaves the inventory unproved rather
    than reading a value it did not coordinate; an unproved inventory is one
    :func:`revalidate_identity_catalogue_generation` refuses to carry.
    """

    return dataclass_replace(candidate, generation=generation)


def _gate_busy(error: BaseException) -> bool:
    """Another owner held the gate or a domain past the deadline; the inventory build never ran."""
    return isinstance(error, OpError) and error.code == "MUTATION_BUSY"


def _baseline_identity_catalogue(vault_root: Path, *, background: bool = False) -> IdentityCatalogue:
    """Return one coordinated inventory of private identities per vault/process.

    Cold construction is single-flighted.  Concurrent startup readers used to
    each walk the whole vault; the generation churn that crossed those walks
    invalidated every optimistic scan and pushed one reader into the locked
    all-domain fail-safe, which then stalled activation behind it.  Exactly one
    caller builds, and the rest wait inside the coordination budget instead of
    starting a scan of their own.
    """

    vault_key = _vault_identity_key(vault_root)
    with _PUBLISHED_IDENTITY_LOCK:
        # The background build proves a carried inventory; every other caller reads it.
        cached = _proved_identity_catalogue(vault_key) if background else _BASELINE_IDENTITY_CATALOGUES.get(vault_key)
    if cached is not None:
        return cached

    if not background and _builds_in_background_only(vault_key):
        schedule_identity_catalogue_warm(vault_root)
        # A caller holding either boundary would delay the background build by waiting. One with no
        # request budget, such as a REST route or a reconcile, waits up to the follower ceiling.
        skipped = _SKIP_IDENTITY_CATALOGUE_WAIT.get()
        if (skipped is None and not foreground_priority._holds_a_boundary()
                and not _identity_coordination_active(vault_root)):
            if await_identity_catalogue_warm(vault_root, _flight_wait_seconds()):
                cached = _warm_baseline_identity_catalogue(vault_root)
        if cached is None:
            if skipped is not None:
                skipped.refused = True
            raise OpError(
                "MUTATION_WARMING", IDENTITY_WARMING_MESSAGE,
                "Retry the same request after the private path check finishes.",
                details={"warming_component": IDENTITY_WARMING_COMPONENT},
            )
        return cached

    if _identity_coordination_active(vault_root):
        # This task already holds identity coordination, so it cannot wait on
        # another task's build: the leader needs the same boundary to prove its
        # snapshot.  Build inline under the boundary already held instead.
        try:
            built = _build_baseline_identity_catalogue(vault_root)
        except _IdentityBuildDeferred as error:
            raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE") from error
        except BaseException as error:
            if not isinstance(error, foreground_priority.BulkCancelled) and not _gate_busy(error):
                _IDENTITY_BUILDS.failed(vault_key, error)
            raise
        _IDENTITY_BUILDS.succeeded(vault_key)
        return built

    # A follower's budget is one deadline across its waits, set when it first follows. When the leader's
    # own stop ended the build, a follower with no request budget (a background caller) claims the
    # build. One with a request budget never walks past its deadline, as on base: it follows the next
    # leader, or takes the unavailable outcome when there is none.
    deadline: float | None = None
    may_lead = True
    while True:
        # Registration happens inside the `try`, and `leading` is set before the
        # entry is published, so every exit -- including an interruption landing
        # between the two -- reaches the `finally` that releases the flight.  An
        # orphaned entry would refuse every later caller in this process forever.
        flight = _BaselineFlight(threading.Event())
        leading = False
        try:
            with _PUBLISHED_IDENTITY_LOCK:
                cached = (_proved_identity_catalogue(vault_key) if background
                          else _BASELINE_IDENTITY_CATALOGUES.get(vault_key))
                if cached is not None:
                    return cached
                running = _BASELINE_IDENTITY_FLIGHTS.get(vault_key)
                if running is None:
                    if not may_lead:
                        raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE")
                    leading = True
                    _BASELINE_IDENTITY_FLIGHTS[vault_key] = flight
                    _IDENTITY_BUILDS.started(vault_key)
                else:
                    flight = running

            if not leading:
                if deadline is None:
                    deadline = time.monotonic() + _flight_wait_seconds()
                followed = _await_baseline_flight(flight, max(0.0, deadline - time.monotonic()))
                if followed is not None:
                    return followed
                may_lead = request_budget.current() is None
                continue

            flight.catalogue = _build_baseline_identity_catalogue(vault_root, background=background)
            _IDENTITY_BUILDS.succeeded(vault_key)
        except BaseException as error:
            # A leader's stop is its own: it is a BaseException that a follower's caller may not
            # handle, and it says nothing about the inventory. Followers build it themselves.
            if leading:
                if isinstance(error, foreground_priority.BulkCancelled):
                    flight.cancelled = True
                    _IDENTITY_BUILDS.ended(vault_key)
                else:
                    # Followers get the busy answer too, but the build did not fail: it never ran.
                    flight.error = error
                    if _gate_busy(error):
                        _IDENTITY_BUILDS.ended(vault_key)
                    else:
                        _IDENTITY_BUILDS.failed(vault_key, error)
            if not background and isinstance(error, _IdentityBuildDeferred):
                raise ReservedPathLeafError("CAPABILITY_UNAVAILABLE") from error
            raise
        finally:
            if leading:
                # Released before the waiters are woken, so a build that raised
                # leaves the next caller free to retry rather than a flight nobody
                # can finish.
                with _PUBLISHED_IDENTITY_LOCK:
                    if _BASELINE_IDENTITY_FLIGHTS.get(vault_key) is flight:
                        del _BASELINE_IDENTITY_FLIGHTS[vault_key]
                flight.done.set()
        return flight.catalogue


def _build_baseline_identity_catalogue(vault_root: Path, *, background: bool = False) -> IdentityCatalogue:
    """Walk one vault's private identities and stamp the generation that proved it."""

    fields: dict[str, int] = {}
    # The span counts a background pass's waits for requests as work; `waited_ms` takes them apart.
    with (
        call_spans.span("reserved.identity.baseline_build", fields),
        foreground_priority.recording_waits(fields),
    ):
        return _walk_baseline_identity_catalogue(vault_root, background=background)


def _walk_baseline_identity_catalogue(vault_root: Path, *, background: bool = False) -> IdentityCatalogue:
    vault_key = _vault_identity_key(vault_root)
    with _PUBLISHED_IDENTITY_LOCK:
        # A flight can satisfy only a promotion that armed before its first sample.
        promotion = _PROMOTION_IDENTITY_PROOFS.get(vault_key) if background else None

    # Walking the whole KB can take tens of seconds on a mature vault. Take two
    # short all-domain snapshots around the unlocked walk instead of holding
    # every owner stopped for that duration. Exact owners advance the shared
    # token before their domain is released from the gate, so equal snapshots
    # prove that no cooperative private identity publication crossed the walk.
    # A publication that did cross it is read again by its name in the change log.
    # Only a walk that the log cannot explain is repeated, and after two of them
    # a coordinated scan keeps every owner waiting.
    for _attempt in range(2):
        with _identity_coordination_scope(vault_root) as before:
            pass
        try:
            candidate = (
                IdentityCatalogue.from_vault(vault_root, checkpoint=foreground_priority.yield_in_bulk)
                if background else IdentityCatalogue.from_vault(vault_root)
            )
        except RuntimeError:
            # An owner can retire a listed name during the unlocked scan.
            # Retry only when its publication invalidated this attempt.
            with _identity_coordination_scope(vault_root) as after:
                if before == after:
                    raise
            continue
        with _identity_coordination_scope(vault_root) as after:
            with _PUBLISHED_IDENTITY_LOCK:
                cached = (_proved_identity_catalogue(vault_key) if background
                          else _BASELINE_IDENTITY_CATALOGUES.get(vault_key))
            if cached is not None:
                return cached
            if before == after:
                return _install_baseline_identity_catalogue(
                    vault_key, _stamp_identity_generation(candidate, after), promotion=promotion,
                )
            if before is not None and after is not None:
                # The walk saw every name that no owner changed since `before`. The log names the others, and this
                # scope keeps them still while they are read again. A gap in the log leaves it to the next walk.
                brought = _replay_identity_changes(vault_root, _stamp_identity_generation(candidate, before), after)
                if brought is not None:
                    return _install_baseline_identity_catalogue(vault_key, brought, promotion=promotion)

    if background:
        try:
            return _walk_resumable_identity_fallback(vault_root, vault_key, promotion=promotion)
        except _IdentityBuildDeferred:
            return _walk_identity_fallback_with_readers(vault_root, vault_key, promotion=promotion)

    with _identity_coordination_scope(vault_root) as generation:
        with _PUBLISHED_IDENTITY_LOCK:
            cached = _BASELINE_IDENTITY_CATALOGUES.get(vault_key)
        if cached is not None:
            return cached
        candidate = IdentityCatalogue.from_vault(vault_root)
        return _install_baseline_identity_catalogue(
            vault_key, _stamp_identity_generation(candidate, generation), promotion=None,
        )


# Only a short slice of the serving read budget is available to each locked scan batch.
_IDENTITY_FALLBACK_HOLD_SECONDS = 0.05


def _walk_resumable_identity_fallback(
    vault_root: Path, vault_key: str, *, promotion: object | None = None,
) -> IdentityCatalogue:
    """Release all domains between scan slices and keep only generation-proved progress."""
    with ExitStack() as proof:
        generation = proof.enter_context(_identity_coordination_scope(vault_root))
        held_since = time.monotonic()

        def checkpoint() -> None:
            nonlocal held_since
            foreground_priority.check_cancelled()
            if time.monotonic() - held_since < _IDENTITY_FALLBACK_HOLD_SECONDS:
                return
            proof.close()
            foreground_priority.yield_in_bulk()
            if proof.enter_context(_identity_coordination_scope(vault_root)) != generation:
                raise _IdentityBuildDeferred()
            held_since = time.monotonic()

        candidate = IdentityCatalogue.from_vault(vault_root, checkpoint=checkpoint, after_walk=proof.close)
        proof.close()  # The no-KB case returns without running the walk.
        if proof.enter_context(_identity_coordination_scope(vault_root)) != generation:
            raise _IdentityBuildDeferred()
        return _install_baseline_identity_catalogue(
            vault_key, _stamp_identity_generation(candidate, generation), promotion=promotion,
        )


def _walk_identity_fallback_with_readers(
    vault_root: Path, vault_key: str, *, promotion: object | None,
) -> IdentityCatalogue:
    """Finish under a name-change fence after a sliced scan loses its generation."""
    from .writer_lease import active_manager

    with active_manager().reserved_identity_guard(
        vault_root, domains=_DESCRIPTOR_BY_ID, exclusive=True, advance_generation=False,
        allow_domain_reads=True, operation="reserved_identity_fallback",
    ) as generation:
        candidate = IdentityCatalogue.from_vault(vault_root, checkpoint=foreground_priority.check_cancelled)
        return _install_baseline_identity_catalogue(
            vault_key, _stamp_identity_generation(candidate, generation), promotion=promotion,
        )


def _validate_owner_publication(descriptor_id: str, logical_name: str, identity: held_fs.StableIdentity) -> None:
    classification = classify_logical(logical_name)
    if classification.disposition is not PathDisposition.RESERVED or classification.descriptor_id != descriptor_id:
        raise RuntimeError("private identity publication does not match its descriptor")
    if identity.kind not in {"file", "directory"} or identity.kind == "file" and identity.link_count != 1:
        raise RuntimeError("private identity publication is ambiguous")


def _publication_conflict(index: _PublicationIndex, key: _IdentityKey) -> None:
    claims = {owner for owner, _name in index.paths.get(key, ())}
    baseline = index.baseline
    if baseline is not None and key in baseline.identities:
        if baseline.published_paths is None:
            claims.add(baseline.identities[key])
        else:
            claims.update(owner for owner, _name in baseline.published_paths.get(key, ()))
    index.conflicts = index.conflicts.insert(key) if len(claims) > 1 else index.conflicts.discard(key)


def _publication_baseline(index: _PublicationIndex, baseline: IdentityCatalogue | None) -> None:
    if index.baseline is baseline:
        return
    index.baseline = baseline
    index.conflicts = HashTrieSet()
    # A startup/recovery inventory is installed once; live deltas inspect only affected keys.
    for key in index.paths:
        _publication_conflict(index, key)


def _update_owner_publications(
    index: _PublicationIndex, descriptor_id: str, *,
    put: Mapping[str, held_fs.StableIdentity], remove: Mapping[str, held_fs.StableIdentity],
) -> None:
    current = index.owners.get(descriptor_id, HashTrieMap())
    affected: set[_IdentityKey] = set()

    def drop(name: str, identity: held_fs.StableIdentity) -> None:
        key = _identity_key(identity)
        paths = index.paths.get(key, HashTrieSet()).discard((descriptor_id, name))
        affected.add(key)
        if paths:
            index.paths = index.paths.insert(key, paths)
            index.identities = index.identities.insert(key, next(iter(paths))[0])
        else:
            index.paths = index.paths.discard(key)
            index.identities = index.identities.discard(key)

    for name, expected in remove.items():
        if current.get(name) == expected:
            drop(name, expected)
            current = current.discard(name)
    for name, identity in put.items():
        previous = current.get(name)
        if previous is not None:
            drop(name, previous)
        key = _identity_key(identity)
        index.paths = index.paths.insert(key, index.paths.get(key, HashTrieSet()).insert((descriptor_id, name)))
        index.identities = index.identities.insert(key, descriptor_id)
        current = current.insert(name, identity)
        affected.add(key)
    index.owners = index.owners.insert(descriptor_id, current)
    for key in affected:
        _publication_conflict(index, key)


def _publish_owner_identity_delta(
    vault_root: Path, descriptor_id: str, *,
    put: Mapping[str, held_fs.StableIdentity],
    remove: Mapping[str, held_fs.StableIdentity],
) -> None:
    """Publish changed owner names; delayed cleanup cannot remove a replacement's identity."""
    if not owner_authorized(descriptor_id):
        raise RuntimeError("private identity publication lacks exact owner authority")
    if not _identity_coordination_active(vault_root, descriptor_id):
        raise RuntimeError("private identity publication lacks coordination")
    for name, identity in put.items():
        _validate_owner_publication(descriptor_id, name, identity)
    _note_identity_changes(vault_root, descriptor_id, (*put, *remove))
    key = _vault_identity_key(vault_root)
    with _PUBLISHED_IDENTITY_LOCK:
        index = _PUBLISHED_OWNER_IDENTITIES.setdefault(key, _PublicationIndex())
        _publication_baseline(index, _BASELINE_IDENTITY_CATALOGUES.get(key))
        _update_owner_publications(index, descriptor_id, put=put, remove=remove)


def _publish_owner_identities(
    vault_root: Path,
    descriptor_id: str,
    identities: Mapping[str, held_fs.StableIdentity],
) -> None:
    """Replace one owner's whole family; large immutable pools use per-name deltas."""
    if not owner_authorized(descriptor_id):
        raise RuntimeError("private identity publication lacks exact owner authority")
    if not _identity_coordination_active(vault_root, descriptor_id):
        raise RuntimeError("private identity publication lacks coordination")
    seen: set[_IdentityKey] = set()
    for name, identity in identities.items():
        _validate_owner_publication(descriptor_id, name, identity)
        key = _identity_key(identity)
        if key in seen:
            raise RuntimeError("private identity publication is ambiguous")
        seen.add(key)
    _note_identity_changes(vault_root, descriptor_id, identities, family=True)
    vault_key = _vault_identity_key(vault_root)
    with _PUBLISHED_IDENTITY_LOCK:
        index = _PUBLISHED_OWNER_IDENTITIES.setdefault(vault_key, _PublicationIndex())
        _publication_baseline(index, _BASELINE_IDENTITY_CATALOGUES.get(vault_key))
        _update_owner_publications(index, descriptor_id, put=identities,
                                   remove=index.owners.get(descriptor_id, HashTrieMap()))


def _published_identity_catalogue(vault_root: Path) -> IdentityCatalogue:
    """Take a constant-size immutable snapshot; validate names only for encountered keys."""
    vault_key = _vault_identity_key(vault_root)
    with _PUBLISHED_IDENTITY_LOCK:
        index = _PUBLISHED_OWNER_IDENTITIES.setdefault(vault_key, _PublicationIndex())
        _publication_baseline(index, _BASELINE_IDENTITY_CATALOGUES.get(vault_key))
        return IdentityCatalogue(index.identities, index.paths, Path(os.path.abspath(vault_root)),
                                 _merge_baseline=index.baseline, _conflicts=index.conflicts)


def _reachable_owner_publications(
    vault_root: Path,
    descriptor_id: str,
) -> dict[str, held_fs.StableIdentity]:
    """Return one owner's still-reachable canonical publications.

    SQLite WAL/SHM files disappear on last close and their filesystem identity
    can be reused immediately.  Publication updates must therefore prune stale
    logical rows before merging a newly installed identity; otherwise an inode
    reused for the new primary can appear to alias an already-gone SHM entry and
    make the owner's own atomic publish fail as ambiguous.
    """
    if not _identity_coordination_active(vault_root, descriptor_id):
        raise RuntimeError("private identity refresh lacks coordination")

    root = Path(os.path.abspath(vault_root))
    vault_key = _vault_identity_key(root)
    with _PUBLISHED_IDENTITY_LOCK:
        candidates = dict(
            _PUBLISHED_OWNER_IDENTITIES.get(vault_key, _PublicationIndex()).owners.get(descriptor_id, HashTrieMap())
        )

    current: dict[str, held_fs.StableIdentity] = {}
    for logical_name, expected in candidates.items():
        try:
            observed = _lstat_identity(root / logical_name)
        except (FileNotFoundError, OSError):
            continue
        if (
            _identity_key(observed) != _identity_key(expected)
            or observed.kind not in {"file", "directory"}
            or (observed.kind == "file" and observed.link_count != 1)
        ):
            continue
        current[logical_name] = observed
    return current


def _merge_identity_catalogues(
    *catalogues: IdentityCatalogue,
) -> IdentityCatalogue:
    """Retain name evidence; probe only encountered identities or owner conflicts.

    A merge is working evidence, not a stamped inventory or cached authority.
    Resolving every private name here makes each ordinary page read pay for the
    whole private tree, and freezes departed names into unconditional claims.
    """
    components = tuple(
        component
        for catalogue in catalogues
        for component in (catalogue._components or (catalogue,))
    )

    def claims(catalogue: IdentityCatalogue, key: _IdentityKey) -> set[str]:
        if catalogue.published_paths is None:
            return {catalogue.identities[key]}
        return {descriptor for descriptor, _name in catalogue.published_paths.get(key, ())}

    if (len(components) == 2 and components[1]._merge_baseline is components[0]
            and components[1]._conflicts is not None):
        # Normal warm reads reuse conflicts maintained with each publication delta.
        conflicts = components[1]._conflicts
    else:
        conflicts = set()
        for index, catalogue in enumerate(components):
            for prior in components[:index]:
                for key in catalogue.identities.keys() & prior.identities.keys():
                    if len(claims(catalogue, key) | claims(prior, key)) > 1:
                        conflicts.add(key)
    merged = IdentityCatalogue(
        MappingProxyType(ChainMap(*(catalogue.identities for catalogue in components))),
        _components=components,
    )
    # Keep global fail-closed collision checks, including a stale first claim
    # whose still-reachable name now belongs to a different published owner.
    for key in conflicts:
        merged.descriptor_for(held_fs.StableIdentity(key[0], key[1], key[2], 1))
    return merged


def _needs_fresh_physical_catalogue(values: tuple[object, ...]) -> bool:
    """Whether a spelling may be a Windows short-name physical alias."""

    if os.name != "nt":
        return False
    return any(
        isinstance(value, (str, os.PathLike))
        and "~" in unicode_forms.normalize("NFKC", os.fspath(value))
        for value in values
    )


@contextmanager
def _generic_identity_catalogue_scope(
    vault_root: Path,
    *values: object,
    identities: IdentityCatalogue | None = None,
) -> Iterator[IdentityCatalogue]:
    """Pin the cooperative boundary and one private-identity snapshot.

    A caller that must not stall on a cold inventory asks
    :func:`identity_catalogue_ready` first; this scope always supplies one.
    """

    needs_fresh = _needs_fresh_physical_catalogue(values)
    baseline = _baseline_identity_catalogue(vault_root) if identities is None else None
    if baseline is not None and not needs_fresh:
        yield _merge_identity_catalogues(baseline, _published_identity_catalogue(vault_root))
        return

    with _identity_coordination_scope(vault_root):
        current = identities
        if baseline is not None:
            current = _merge_identity_catalogues(baseline, _published_identity_catalogue(vault_root))
        assert current is not None
        if needs_fresh:
            current = _merge_identity_catalogues(
                current,
                IdentityCatalogue.from_vault(vault_root),
            )
        yield current


def _publish_sqlite_owner_family(
    vault_root: Path,
    database: Path,
    descriptor_id: str,
    connection: object,
    *,
    preserve_existing: bool = False,
) -> None:
    """Publish a canonical owner's reachable SQLite family before unlock."""

    if not owner_authorized(descriptor_id):
        raise RuntimeError("SQLite identity publication lacks exact owner authority")
    if not _identity_coordination_active(vault_root, descriptor_id):
        raise RuntimeError("SQLite identity publication lacks coordination")

    route = _owner_anchor(
        vault_root, database, operation="SQLite identity publication"
    )
    classification = classify_logical(route.logical_relative.as_posix())
    if (
        classification.disposition is not PathDisposition.RESERVED
        or classification.descriptor_id != descriptor_id
    ):
        raise RuntimeError("SQLite identity publication target is not owner-bound")

    if not callable(getattr(connection, "execute", None)):
        raise RuntimeError("SQLite identity publication lacks a live connection")

    if route.external:
        # Identity publication exists so KB-relative generic reads refuse
        # aliases of private state.  An external-store family has no
        # KB-relative spelling to defend; the checks above still enforce the
        # owner-authority and coordination contract for the caller.
        return

    root = route.trust_root
    acquired = held_fs.acquire(root)
    if not acquired.ok:
        raise RuntimeError("SQLite identity publication cannot acquire the vault")
    with acquired.require() as filesystem:
        parent_relative = route.held_relative.parent.as_posix()
        parent_result = filesystem.parent(
            parent_relative if parent_relative != "." else "."
        )
        if not parent_result.ok:
            raise RuntimeError("SQLite identity publication cannot retain its parent")
        with parent_result.require() as parent:
            prefix = (
                ""
                if route.logical_relative.parent == Path(".")
                else f"{route.logical_relative.parent.as_posix()}/"
            )

            def publish(family: dict[str, held_fs.StableIdentity]) -> None:
                installed = {f"{prefix}{name}": identity for name, identity in family.items()}
                if preserve_existing:
                    current = _reachable_owner_publications(root, descriptor_id)
                    current.update(installed)
                    installed = current
                _publish_owner_identities(
                    root,
                    descriptor_id,
                    installed,
                )

            for attempt in range(3):
                wal_or_shm_reachable = False
                for suffix in ("-wal", "-shm"):
                    probe = filesystem.file(
                        parent,
                        f"{route.logical_relative.name}{suffix}",
                        access="identity",
                    )
                    if probe.ok:
                        probe.require().close()
                        wal_or_shm_reachable = True
                    elif probe.error is None or probe.error.code != "MISSING":
                        raise RuntimeError("SQLite identity family is unavailable")

                if not wal_or_shm_reachable:
                    break
                if not _owner_directory_is_current(filesystem, parent):
                    raise RuntimeError(
                        "SQLite identity publication parent changed"
                    )
                result = held_fs.publish_sqlite_identities(
                    filesystem,
                    parent,
                    route.logical_relative.name,
                    publish,
                )
                if result.ok:
                    if not _owner_directory_is_current(filesystem, parent):
                        raise RuntimeError(
                            "SQLite identity publication parent changed"
                        )
                    return
                if result.error is None or result.error.code not in {
                    "MISSING",
                    "IDENTITY_CHANGED",
                }:
                    raise RuntimeError(
                        "SQLite WAL identity family is not completely reachable"
                    )
                if not _owner_directory_is_current(filesystem, parent):
                    raise RuntimeError(
                        "SQLite identity publication parent changed"
                    )
                if attempt == 2:
                    if result.error.code == "IDENTITY_CHANGED":
                        raise SqliteIdentityBusyError(
                            "SQLite WAL identity family changed during publication"
                        )
                    raise RuntimeError(
                        "SQLite WAL identity family is not completely reachable"
                    )

            family: dict[str, held_fs.StableIdentity] = {}
            for suffix in ("", "-journal", "-wal", "-shm"):
                name = f"{route.logical_relative.name}{suffix}"
                file_result = filesystem.file(parent, name, access="identity")
                if not file_result.ok:
                    if suffix and file_result.error is not None and file_result.error.code == "MISSING":
                        continue
                    raise RuntimeError("SQLite identity family is unavailable")
                with file_result.require() as file:
                    family[name] = file.identity
            if not _owner_directory_is_current(filesystem, parent):
                raise RuntimeError("SQLite identity publication parent changed")
            publish(family)


def _publish_owner_bytes(
    vault_root: Path,
    path: Path,
    descriptor_id: str,
    data: bytes,
) -> held_fs.StableIdentity:
    """Create or replace one exact private owner file through held handles."""

    if not owner_authorized(descriptor_id):
        raise RuntimeError("private byte publication lacks exact owner authority")
    if not isinstance(data, bytes):
        raise TypeError("private byte publication requires bytes")

    root = Path(os.path.abspath(vault_root))
    route = _owner_anchor(
        vault_root, path, operation="byte publication"
    )
    classification = classify_logical(route.logical_relative.as_posix())
    if (
        classification.disposition is not PathDisposition.RESERVED
        or classification.descriptor_id != descriptor_id
    ):
        raise RuntimeError("private byte publication target is not owner-bound")

    # The caller-provided anchor is the trust root, not a descendant selected
    # by vault content.  Standalone first-write flows may not have
    # materialized it yet; create that anchor, then let held_fs reject any
    # unsafe/raced object before a private descendant is touched.  An
    # external anchor is created through the placement seam so it carries the
    # private-state posture from birth.
    try:
        if route.external:
            from . import state_paths

            state_paths.ensure_vault_state_dir(vault_root)
        else:
            route.trust_root.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise RuntimeError("private byte publication cannot create the vault") from error

    with _identity_coordination_scope(
        root,
        descriptor_ids=(descriptor_id,),
        identity_may_change=not route.external,
    ), _effect_registered_or_dropped(root, applies=not route.external) as effect:
        acquired = held_fs.acquire(route.trust_root)
        if not acquired.ok:
            raise RuntimeError("private byte publication cannot acquire the vault")
        if not route.external:
            _note_owner_folders(root, descriptor_id, route.logical_relative)
        with acquired.require() as filesystem:
            parent_text = route.held_relative.parent.as_posix()
            parent_result = filesystem.parent(
                parent_text if parent_text != "." else ".",
                create=True,
            )
            if not parent_result.ok:
                raise RuntimeError("private byte publication cannot retain its parent")
            with parent_result.require() as parent:
                expected: held_fs.StableIdentity | None = None
                current = filesystem.file(parent, route.held_relative.name)
                if current.ok:
                    with current.require() as existing:
                        if existing.identity.link_count != 1:
                            raise RuntimeError(
                                "private byte publication target is ambiguous"
                            )
                        expected = existing.identity
                elif current.error is None or current.error.code != "MISSING":
                    raise RuntimeError("private byte publication target is unsafe")

                if not _owner_directory_is_current(filesystem, parent):
                    raise RuntimeError("private byte publication parent changed")

                leaf = route.held_relative.name
                result = effect.attempt(
                    functools.partial(held_fs.publish_bytes, filesystem, parent, leaf, data, expected_identity=expected),
                    functools.partial(_name_holds, filesystem, parent, leaf, expected),
                )
                if not result.ok:
                    raise RuntimeError("private byte publication was refused")
                identity = result.require()
                if not _owner_directory_is_current(filesystem, parent):
                    raise RuntimeError("private byte publication parent changed")

        if not route.external:
            current = _reachable_owner_publications(root, descriptor_id)
            current[route.logical_relative.as_posix()] = identity
            _publish_owner_identities(root, descriptor_id, current)
        return identity


def _read_owner_bytes(
    vault_root: Path,
    path: Path,
    descriptor_id: str,
    *,
    limit: int,
    deadline: float | None = None,
    owner_only: bool = False,
) -> bytes:
    """Read one exact private owner file through a retained no-follow handle.

    With `owner_only`, a file that another account can use raises `private_state.NotOwnerOnly`.
    """

    if not owner_authorized(descriptor_id):
        raise RuntimeError("private byte read lacks exact owner authority")
    if type(limit) is not int or limit < 0:
        raise TypeError("private byte read requires a non-negative integer limit")

    root = Path(os.path.abspath(vault_root))
    target = Path(os.path.abspath(path))
    route = _owner_anchor(
        vault_root, path, operation="byte read"
    )
    classification = classify_logical(route.logical_relative.as_posix())
    if (
        classification.disposition is not PathDisposition.RESERVED
        or classification.descriptor_id != descriptor_id
    ):
        raise RuntimeError("private byte read target is not owner-bound")

    try:
        route.trust_root.lstat()
    except FileNotFoundError:
        raise FileNotFoundError(target) from None
    except OSError as error:
        raise OSError("private byte read cannot inspect the vault") from error

    with _identity_coordination_scope(
        root,
        descriptor_ids=(descriptor_id,),
        identity_may_change=False,
        deadline=deadline,
    ):
        acquired = held_fs.acquire(route.trust_root)
        if not acquired.ok:
            raise OSError("private byte read cannot acquire the vault")
        with acquired.require() as filesystem:
            parent_text = route.held_relative.parent.as_posix()
            parent_result = filesystem.parent(
                parent_text if parent_text != "." else "."
            )
            if not parent_result.ok:
                if parent_result.error is not None and parent_result.error.code == "MISSING":
                    raise FileNotFoundError(target)
                raise OSError("private byte read cannot retain its parent")
            with parent_result.require() as parent:
                file_result = filesystem.file(parent, route.held_relative.name)
                if not file_result.ok:
                    if file_result.error is not None and file_result.error.code == "MISSING":
                        raise FileNotFoundError(target)
                    raise OSError("private byte read target is unsafe")
                with file_result.require() as file:
                    if file.identity.link_count != 1:
                        raise OSError("private byte read target is ambiguous")
                    if not _owner_directory_is_current(filesystem, parent):
                        raise OSError("private byte read parent changed")
                    descriptor = getattr(file, "descriptor", None)
                    if not isinstance(descriptor, int):
                        raise OSError("private byte read target is unavailable")
                    try:
                        size = os.fstat(descriptor).st_size
                    except OSError as error:
                        raise OSError("private byte read target is unavailable") from error
                    if size > limit:
                        raise OSError("private byte read exceeds its limit")
                    if owner_only:
                        try:
                            private_state.require_owner_only(target, descriptor)
                        except FileNotFoundError as error:
                            # The file is open here, so it is not missing: a caller must not make a new one.
                            raise OSError("private byte read target changed") from error
                    result = filesystem.read(file)
                    if not result.ok:
                        raise OSError("private byte read was refused")
                    data = result.require()
                    if len(data) > limit:
                        raise OSError("private byte read exceeds its limit")
                    identity = file.identity
                    current = filesystem.file(parent, route.held_relative.name)
                    if not current.ok:
                        raise OSError("private byte read target changed")
                    with current.require() as current_file:
                        if current_file.identity != identity:
                            raise OSError("private byte read target changed")
                    if not _owner_directory_is_current(filesystem, parent):
                        raise OSError("private byte read parent changed")

        if not route.external:
            current = _reachable_owner_publications(root, descriptor_id)
            current[route.logical_relative.as_posix()] = identity
            _publish_owner_identities(root, descriptor_id, current)
        return data


def _owner_relative_path(
    vault_root: Path,
    path: Path,
    descriptor_id: str,
    *,
    operation: str,
) -> _OwnerRoute:
    if not owner_authorized(descriptor_id):
        raise RuntimeError(f"private {operation} lacks exact owner authority")
    route = _owner_anchor(
        vault_root, path, operation=operation
    )
    classification = classify_logical(route.logical_relative.as_posix())
    if (
        classification.disposition is not PathDisposition.RESERVED
        or classification.descriptor_id != descriptor_id
    ):
        raise RuntimeError(f"private {operation} target is not owner-bound")
    return route


def _owner_directory_is_current(
    filesystem: held_fs.HeldFilesystem,
    directory: held_fs.HeldDirectory,
) -> bool:
    current = filesystem.validate_directory(
        directory,
        require_name=bool(getattr(directory, "named", False)),
    )
    return current.ok


def _require_owner_parent(
    filesystem: held_fs.HeldFilesystem, route: _OwnerRoute,
    parent: held_fs.HeldDirectory,
) -> None:
    """Reacquire the entire rooted chain; an immediate-parent check misses exchanged ancestors."""
    with filesystem.parent(route.held_relative.parent.as_posix()).require() as current:
        if _identity_key(current.identity) != _identity_key(parent.identity):
            raise held_fs.HeldFsError("IDENTITY_CHANGED", "private parent changed")
        filesystem.validate_directory(current, require_name=bool(getattr(current, "named", False))).require()


def _flush_owner_chain(filesystem: held_fs.HeldFilesystem, route: _OwnerRoute) -> None:
    """Persist the leaf's directory and all ancestor entries before a canonical binding."""
    for directory in route.held_relative.parents:
        if directory == Path("."):
            # Windows cannot elevate an acquired root handle; this maintained seam securely opens it.
            held_fs.flush_directory_path(route.trust_root).require()
            with held_fs.acquire(route.trust_root).require() as current:
                if _identity_key(current.root_identity) != _identity_key(filesystem.root_identity):
                    raise held_fs.HeldFsError("IDENTITY_CHANGED", "private root changed")
        else:
            with filesystem.parent(directory.as_posix(), access="flush").require() as parent:
                filesystem.flush_directory(parent).require()


@contextmanager
def _open_owner_binary(vault_root: Path, path: Path, descriptor_id: str) -> Iterator[GenericBinarySource]:
    """Retain an exact owner's stream without holding coordination while the caller reads."""
    root = Path(os.path.abspath(vault_root))
    route = _owner_relative_path(root, path, descriptor_id, operation="binary read")
    authority = _active_owner_authority()
    with ExitStack() as stack:
        with _identity_coordination_scope(root, descriptor_ids=(descriptor_id,), identity_may_change=False):
            filesystem = stack.enter_context(held_fs.acquire(route.trust_root).require())
            parent = stack.enter_context(filesystem.parent(route.held_relative.parent.as_posix()).require())
            file = stack.enter_context(filesystem.file(parent, route.held_relative.name).require())
            version = file.version()
            if version.identity.link_count != 1:
                raise held_fs.HeldFsError("IDENTITY_CHANGED", "private original is ambiguous")
            _require_owner_parent(filesystem, route, parent)
            if not route.external:
                _publish_owner_identity_delta(root, descriptor_id,
                    put={route.logical_relative.as_posix(): file.identity}, remove={})

        def require_current() -> None:
            # Release checks run in a fresh Context; retain only this acquisition's opaque owner authority.
            token = _ACTIVE_OWNER_AUTHORITY.set(authority)
            try:
                with _identity_coordination_scope(root, descriptor_ids=(descriptor_id,), identity_may_change=False):
                    if file.version() != version:
                        raise held_fs.HeldFsError("IDENTITY_CHANGED", "private original changed")
                    _require_owner_parent(filesystem, route, parent)
                    with filesystem.file(parent, route.held_relative.name).require() as current:
                        if current.version() != version:
                            raise held_fs.HeldFsError("IDENTITY_CHANGED", "private original changed")
            finally:
                _ACTIVE_OWNER_AUTHORITY.reset(token)

        require_current()
        with os.fdopen(os.dup(file.descriptor), "rb") as stream:
            yield GenericBinarySource(stream, version, require_current, file.version)
            require_current()


@dataclass(slots=True)
class StagedOwnerFile:
    """An in-process held stage; no pathname or identity supplied by a caller grants ownership."""

    root: Path
    route: _OwnerRoute
    descriptor_id: str
    filesystem: held_fs.HeldFilesystem
    parent: held_fs.HeldDirectory
    temporary: str
    version: held_fs.FileVersion


@contextmanager
def _stage_owner_chunks(
    vault_root: Path, path: Path, descriptor_id: str, data: held_fs.Chunks,
    *, expected_sha256: str, expected_size: int, temporary_name: str | None = None,
    on_created: Callable[[held_fs.StableIdentity], None] | None = None,
    meter_allocation: bool = False, hydration: bool = False,
) -> Iterator[StagedOwnerFile]:
    """Copy and hash all supplied bytes outside identity coordination, including on a pool hit."""
    root = Path(os.path.abspath(vault_root))
    route = _owner_relative_path(root, path, descriptor_id, operation="binary staging")
    if not isinstance(data, held_fs.Chunks) or type(expected_size) is not int or expected_size < 0:
        raise ValueError("private staging requires chunks and a nonnegative size")
    temporary = _owner_stage_name(temporary_name)
    with ExitStack() as stack:
        identity = None
        try:
            with _identity_coordination_scope(
                root, descriptor_ids=(descriptor_id,),
            ), _effect_registered_or_dropped(root, applies=not route.external) as effect:
                filesystem = stack.enter_context(held_fs.acquire(route.trust_root).require())
                if not route.external:
                    _note_owner_folders(root, descriptor_id, route.logical_relative)
                parent = stack.enter_context(filesystem.parent(
                    route.held_relative.parent.as_posix(), create=True, access="flush").require())
                _require_owner_parent(filesystem, route, parent)
                writable = stack.enter_context(filesystem.file(
                    parent, temporary, access="write", create=True, exclusive=True).require())
                effect.done = True
                identity = writable.identity
                # Published in the scope that created it, so the change log names it even when this
                # process dies before the next step.
                if not route.external:
                    temporary_relative = route.logical_relative.with_name(temporary).as_posix()
                    published = {temporary_relative: identity}
                    for directory in route.logical_relative.parents:
                        if classify_logical(directory.as_posix()).descriptor_id == descriptor_id:
                            with filesystem.parent(directory.as_posix()).require() as ancestor:
                                published[directory.as_posix()] = ancestor.identity
                    _publish_owner_identity_delta(root, descriptor_id, put=published, remove={})
            # Cleanup takes the ledger before owner coordination. Persist custody
            # outside coordination, before opening the plaintext source, to keep that order.
            if on_created is not None:
                on_created(identity)
            with _identity_coordination_scope(root, descriptor_ids=(descriptor_id,), identity_may_change=False):
                _require_owner_parent(filesystem, route, parent)
            digest, size = hashlib.sha256(), 0

            def chunks() -> Iterator[bytes]:
                nonlocal size
                for part in data.open():
                    size += len(part)
                    if size > expected_size:
                        raise ValueError("private original exceeds its declared size")
                    digest.update(part)
                    yield part

            parts = chunks()
            if meter_allocation:
                from . import media_capacity

                parts = media_capacity.metered_chunks(
                    root, os.fstat(writable.descriptor).st_dev, parts, upload_size=expected_size,
                    hydration=hydration,
                )
            try:
                filesystem.write(writable, held_fs.Chunks(lambda: parts)).require()
            finally:
                parts.close()
            if size != expected_size or digest.hexdigest() != expected_sha256:
                raise ValueError("private original differs from its declared bytes")
            version = writable.version()
            yield StagedOwnerFile(root, route, descriptor_id, filesystem, parent, temporary, version)
        finally:
            if identity is not None:
                _remove_owner_file(root, route.target.with_name(temporary), descriptor_id,
                                   missing_ok=True, expected_identity=identity)


def _owner_stage_name(name: str | None = None) -> str:
    """The private stage protocol adds a suffix without expanding generic publish-name ownership."""
    if name is None:
        return held_fs.publish_temporary_name() + ".stage"
    if not name.endswith(".stage") or not held_fs.is_publish_temporary(name.removesuffix(".stage")):
        raise ValueError("private staging requires an exact owner stage name")
    return name


def _remove_owner_stage(vault_root: Path, path: Path, descriptor_id: str,
                        identity: held_fs.StableIdentity | None) -> None:
    """Remove only proven stage custody; an unrecorded existing file remains unresolved."""
    _owner_stage_name(path.name)
    if identity is None:
        # Missing is safe after a flush; a name or rebuilt inventory alone proves no custody.
        route = _owner_relative_path(vault_root, path, descriptor_id, operation="stage cleanup")
        with _identity_coordination_scope(vault_root, descriptor_ids=(descriptor_id,)):
            with held_fs.acquire(route.trust_root).require() as filesystem:
                found = filesystem.parent(route.held_relative.parent.as_posix(), access="flush")
                if not found.ok and found.error is not None and found.error.code == "MISSING":
                    return
                with found.require() as parent:
                    _require_owner_parent(filesystem, route, parent)
                    residue = filesystem.file(parent, path.name)
                    if residue.ok:
                        residue.require().close()
                        raise held_fs.HeldFsError("IDENTITY_CHANGED", "private stage has no recorded custody")
                    if residue.error is None or residue.error.code != "MISSING":
                        residue.require()
                    filesystem.flush_directory(parent).require()
        return
    _remove_owner_file(vault_root, path, descriptor_id, missing_ok=True, expected_identity=identity)


def _install_staged_owner(
    staged: StagedOwnerFile, *, verified_existing: GenericBinarySource | None = None,
) -> held_fs.StableIdentity:
    """Install verified bytes without replacement; this step never copies or hashes content."""
    root, route, descriptor_id = staged.root, staged.route, staged.descriptor_id
    _owner_relative_path(root, route.target, descriptor_id, operation="binary publication")
    filesystem, parent = staged.filesystem, staged.parent
    with _identity_coordination_scope(root, descriptor_ids=(descriptor_id,)), _effect_registered_or_dropped(
        root, applies=not route.external,
    ) as effect:
        _require_owner_parent(filesystem, route, parent)
        with filesystem.file(parent, staged.temporary).require() as current:
            if current.version() != staged.version:
                raise held_fs.HeldFsError("IDENTITY_CHANGED", "private stage changed")
        if verified_existing is not None:
            verified_existing.require_current()
            with filesystem.file(parent, route.held_relative.name).require() as current:
                if current.version() != verified_existing.version:
                    raise held_fs.HeldFsError("IDENTITY_CHANGED", "private original changed")
                identity = current.identity
        else:
            stage = staged.version.identity
            identity = effect.attempt(
                functools.partial(held_fs.install_temporary, filesystem, parent, staged.temporary,
                                  route.held_relative.name, expected_identity=stage),
                functools.partial(_name_holds, filesystem, parent, staged.temporary, stage),
            ).require()
        # Publish identity before flushing: uncertain durability still owns the physical file.
        if not route.external:
            _publish_owner_identity_delta(root, descriptor_id,
                put={route.logical_relative.as_posix(): identity}, remove={})
        effect.done = False  # The list has the name, so a flush that fails costs no walk.
        _flush_owner_chain(filesystem, route)
        _require_owner_parent(filesystem, route, parent)
        return identity


@contextmanager
def _sqlite_owner_target_scope(
    vault_root: Path,
    database: Path,
    descriptor_id: str,
    *,
    create: bool,
    read_only: bool = False,
) -> Iterator[Path]:
    """Retain one exact private SQLite leaf across open, setup, and publication.

    SQLite's stdlib API accepts a pathname rather than an already-open file.
    The cooperating command boundary therefore holds the no-follow vault and
    parent handles, plus the existing leaf when present, while SQLite resolves
    that pathname.  The same identity is re-opened and checked before the
    coordination guard may be released.  No pathname-only fallback exists.

    A caller that opens the file read-only and never creates it may hold no coordination (``read_only``) when the
    owner is external. Precondition: no in-service writer of that family replaces the file by swap. The identity
    check below refuses a replaced leaf, but a family rebuilt by swap would make every read retry; such a family
    keeps its coordination. ``read_only`` trusts its caller to open the leaf with ``mode=ro``.
    """

    # No effect guard: every SQLite owner family is external state, whose names never enter the inventory.
    route = _owner_relative_path(
        vault_root,
        database,
        descriptor_id,
        operation="SQLite target",
    )
    # Relaxed for a read-only open of an external family: the leaf's identity is held before the open and compared after
    # it below, which refuses a replaced file whatever domain a writer holds. The domain only ordered writers.
    if not (read_only and not create and route.external) and not _identity_coordination_active(
        vault_root, descriptor_id
    ):
        raise RuntimeError("private SQLite target lacks coordination")
    if create:
        try:
            if route.external:
                from . import state_paths

                state_paths.ensure_vault_state_dir(vault_root)
            else:
                route.trust_root.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            raise RuntimeError("private SQLite target cannot create the vault") from error
    else:
        try:
            route.trust_root.lstat()
        except FileNotFoundError:
            raise FileNotFoundError(database) from None
        except OSError as error:
            raise RuntimeError("private SQLite target cannot inspect the vault") from error

    acquired = held_fs.acquire(route.trust_root)
    if not acquired.ok:
        raise RuntimeError("private SQLite target cannot acquire the vault")
    with acquired.require() as filesystem:
        parent_text = route.held_relative.parent.as_posix()
        parent_result = filesystem.parent(
            parent_text if parent_text != "." else ".",
            create=create,
            access="read",
        )
        if not parent_result.ok:
            if (
                not create
                and parent_result.error is not None
                and parent_result.error.code == "MISSING"
            ):
                raise FileNotFoundError(database)
            raise RuntimeError("private SQLite target cannot retain its parent")
        with parent_result.require() as parent:
            # Retain identity without DELETE access: a live Windows SQLite
            # handle does not necessarily share DELETE with another opener.
            # Identity access opens no lockable POSIX descriptor, whose close
            # would drop every lock this process holds on the database.
            existing_result = filesystem.file(
                parent,
                route.held_relative.name,
                access="identity",
            )
            existing: held_fs.HeldFile | None = None
            expected: held_fs.StableIdentity | None = None
            if existing_result.ok:
                existing = existing_result.require()
                expected = existing.identity
                if expected.kind != "file" or expected.link_count != 1:
                    existing.close()
                    raise RuntimeError("private SQLite target is ambiguous")
            elif (
                existing_result.error is None
                or existing_result.error.code != "MISSING"
                or not create
            ):
                if (
                    not create
                    and existing_result.error is not None
                    and existing_result.error.code == "MISSING"
                ):
                    raise FileNotFoundError(database)
                raise RuntimeError("private SQLite target is unsafe")

            try:
                if not _owner_directory_is_current(filesystem, parent):
                    raise SqliteTargetChanged("private SQLite target parent changed")
                try:
                    yield route.target
                except BaseException:
                    raise
                else:
                    if not _owner_directory_is_current(filesystem, parent):
                        raise SqliteTargetChanged("private SQLite target parent changed")
                    current_result = filesystem.file(
                        parent,
                        route.held_relative.name,
                        access="identity",
                    )
                    if not current_result.ok:
                        raise SqliteTargetChanged("private SQLite target changed during open")
                    with current_result.require() as current:
                        if current.identity.kind != "file" or current.identity.link_count != 1:
                            raise RuntimeError("private SQLite target is ambiguous")
                        if expected is not None and _identity_key(current.identity) != _identity_key(
                            expected
                        ):
                            raise SqliteTargetChanged("private SQLite target changed during open")
            finally:
                if existing is not None:
                    existing.close()


def _replace_published_owner_path(
    vault_root: Path,
    descriptor_id: str,
    relative: Path,
    identity: held_fs.StableIdentity | None,
) -> None:
    current = _reachable_owner_publications(vault_root, descriptor_id)
    if identity is None:
        current.pop(relative.as_posix(), None)
    else:
        current[relative.as_posix()] = identity
    _publish_owner_identities(vault_root, descriptor_id, current)


def _move_owner_file(
    vault_root: Path,
    source: Path,
    source_descriptor_id: str,
    destination: Path,
    destination_descriptor_id: str,
    *,
    replace: bool,
) -> held_fs.StableIdentity:
    """Rename one exact private file between owner-bound names."""

    source_route = _owner_relative_path(
        vault_root,
        source,
        source_descriptor_id,
        operation="move",
    )
    destination_route = _owner_relative_path(
        vault_root,
        destination,
        destination_descriptor_id,
        operation="move",
    )
    if (
        destination_route.trust_root != source_route.trust_root
        or source_route.external != destination_route.external
    ):
        raise RuntimeError("private move targets different vault roots")
    root = Path(os.path.abspath(vault_root))

    with _identity_coordination_scope(
        root,
        descriptor_ids=(source_descriptor_id, destination_descriptor_id),
        identity_may_change=not source_route.external,
    ), _effect_registered_or_dropped(root, applies=not source_route.external) as effect:
        acquired = held_fs.acquire(source_route.trust_root)
        if not acquired.ok:
            raise OSError("private move cannot acquire the vault")
        with acquired.require() as filesystem:
            source_parent_text = source_route.held_relative.parent.as_posix()
            destination_parent_text = destination_route.held_relative.parent.as_posix()
            source_parent_result = filesystem.parent(
                source_parent_text if source_parent_text != "." else ".",
            )
            if not source_parent_result.ok:
                if (
                    source_parent_result.error is not None
                    and source_parent_result.error.code == "MISSING"
                ):
                    raise FileNotFoundError(source)
                raise OSError("private move source parent is unsafe")
            with source_parent_result.require() as source_parent:
                if not destination_route.external:
                    _note_owner_folders(root, destination_descriptor_id, destination_route.logical_relative)
                destination_parent_result = filesystem.parent(
                    destination_parent_text
                    if destination_parent_text != "."
                    else ".",
                    create=True,
                )
                if not destination_parent_result.ok:
                    raise OSError("private move destination parent is unsafe")
                with destination_parent_result.require() as destination_parent:
                    source_result = filesystem.file(
                        source_parent,
                        source_route.held_relative.name,
                        access="mutate",
                    )
                    if not source_result.ok:
                        if (
                            source_result.error is not None
                            and source_result.error.code == "MISSING"
                        ):
                            raise FileNotFoundError(source)
                        raise OSError("private move source is unsafe")
                    with source_result.require() as source_file:
                        if source_file.identity.link_count != 1:
                            raise OSError("private move source is ambiguous")
                        destination_result = filesystem.file(
                            destination_parent,
                            destination_route.held_relative.name,
                        )
                        replaced = None
                        if destination_result.ok:
                            with destination_result.require() as destination_file:
                                replaced = destination_file.identity
                                if replaced.link_count != 1:
                                    raise OSError(
                                        "private move destination is ambiguous"
                                    )
                            if not replace:
                                raise FileExistsError(destination)
                        elif (
                            destination_result.error is None
                            or destination_result.error.code != "MISSING"
                        ):
                            raise OSError("private move destination is unsafe")

                        if not _owner_directory_is_current(
                            filesystem, source_parent
                        ) or not _owner_directory_is_current(
                            filesystem, destination_parent
                        ):
                            raise OSError("private move parent changed")

                        leaf = destination_route.held_relative.name
                        moved = effect.attempt(
                            functools.partial(filesystem.rename, source_file, destination_parent, leaf, replace=replace),
                            functools.partial(_name_holds, filesystem, destination_parent, leaf, replaced),
                        )
                        if not moved.ok:
                            raise OSError("private move was refused")
                        expected = source_file.identity

                    if not _owner_directory_is_current(
                        filesystem, source_parent
                    ) or not _owner_directory_is_current(
                        filesystem, destination_parent
                    ):
                        raise OSError("private move parent changed")

                    installed = filesystem.file(
                        destination_parent,
                        destination_route.held_relative.name,
                    )
                    if not installed.ok:
                        raise OSError("private move destination is unavailable")
                    with installed.require() as installed_file:
                        if installed_file.identity != expected:
                            raise OSError("private move destination changed")
                        identity = installed_file.identity

        if source_route.external:
            pass
        elif source_descriptor_id == destination_descriptor_id:
            current = _reachable_owner_publications(root, source_descriptor_id)
            current.pop(source_route.logical_relative.as_posix(), None)
            current[destination_route.logical_relative.as_posix()] = identity
            _publish_owner_identities(root, source_descriptor_id, current)
        else:
            _replace_published_owner_path(
                root,
                source_descriptor_id,
                source_route.logical_relative,
                None,
            )
            _replace_published_owner_path(
                root,
                destination_descriptor_id,
                destination_route.logical_relative,
                identity,
            )
        return identity


def _remove_owner_file(
    vault_root: Path,
    path: Path,
    descriptor_id: str,
    *,
    missing_ok: bool = False,
    expected_version: held_fs.FileVersion | None = None,
    expected_identity: held_fs.StableIdentity | None = None,
    before_unlink: Callable[[], None] | None = None,
) -> bool:
    """Unlink one exact private file through its retained owner-bound handle."""

    route = _owner_relative_path(
        vault_root,
        path,
        descriptor_id,
        operation="remove",
    )
    root = Path(os.path.abspath(vault_root))
    expected = expected_version.identity if expected_version is not None else expected_identity

    def forget_identity() -> None:
        if not route.external:
            if expected is not None:
                _publish_owner_identity_delta(root, descriptor_id, put={},
                    remove={route.logical_relative.as_posix(): expected})
            else:
                _replace_published_owner_path(root, descriptor_id, route.logical_relative, None)

    with _identity_coordination_scope(
        root, descriptor_ids=(descriptor_id,), identity_may_change=not route.external,
    ):
        acquired = held_fs.acquire(route.trust_root)
        if not acquired.ok:
            if expected is not None:
                acquired.require()  # A removal that names the file it expects must prove that file gone.
            # Any other removal keeps its tolerance: a state root not yet created holds nothing to remove.
            if missing_ok:
                return False
            raise OSError("private remove cannot acquire the vault")
        with acquired.require() as filesystem:
            parent_text = route.held_relative.parent.as_posix()
            parent_access = "flush"
            parent_result = filesystem.parent(
                parent_text if parent_text != "." else ".",
                access=parent_access,
            )
            if not parent_result.ok:
                if (
                    missing_ok
                    and parent_result.error is not None
                    and parent_result.error.code == "MISSING"
                ):
                    forget_identity()
                    return False
                raise OSError("private remove parent is unsafe")
            with parent_result.require() as parent:
                file_result = filesystem.file(
                    parent, route.held_relative.name, access="mutate"
                )
                if not file_result.ok:
                    if (
                        file_result.error is not None
                        and file_result.error.code == "MISSING"
                    ):
                        if not missing_ok:
                            raise FileNotFoundError(path)
                        filesystem.flush_directory(parent).require()
                        forget_identity()
                        return False
                    raise OSError("private remove target is unsafe")
                with file_result.require() as file:
                    if file.identity.link_count != 1:
                        raise OSError("private remove target is ambiguous")
                    if expected_identity is not None:
                        _require_owner_parent(filesystem, route, parent)
                        if file.identity != expected_identity:
                            raise held_fs.HeldFsError("IDENTITY_CHANGED", "private stage changed")
                    if expected_version is not None:
                        _require_owner_parent(filesystem, route, parent)
                        if file.version() != expected_version:
                            raise OSError("private remove target changed")
                    if not _owner_directory_is_current(filesystem, parent):
                        raise OSError("private remove parent changed")
                    if before_unlink is not None:
                        before_unlink()
                        if expected_version is not None and file.version() != expected_version:
                            raise OSError("private remove target changed")
                        _require_owner_parent(filesystem, route, parent)
                    removed = filesystem.unlink(file)
                    if not removed.ok:
                        raise OSError("private remove was refused")
                if parent_access == "flush":
                    flushed = filesystem.flush_directory(parent)
                    if not flushed.ok:
                        raise OSError("private remove parent flush was refused")
                current = filesystem.file(parent, route.held_relative.name)
                if current.ok:
                    current.require().close()
                    raise OSError("private remove target changed")
                if current.error is None or current.error.code != "MISSING":
                    raise OSError("private remove target is unavailable")
                if not _owner_directory_is_current(filesystem, parent):
                    raise OSError("private remove parent changed")

        forget_identity()
        return True


def _lstat_identity(path: Path) -> held_fs.StableIdentity:
    info = path.lstat()
    if path.is_dir() and not path.is_symlink():
        kind = "directory"
    elif path.is_file() and not path.is_symlink():
        kind = "file"
    else:
        kind = "other"
    return held_fs.StableIdentity(info.st_dev, info.st_ino, kind, info.st_nlink)


def classify_physical(
    vault_root: Path,
    value: object,
    *,
    identities: IdentityCatalogue,
) -> PathClassification:
    """Conservatively classify a stable pre-existing physical target.

    This observes aliases for routing only.  The consuming leaf must still use
    the same held handle for its operation; no result here authorizes a pathname
    reopen.
    """

    logical = classify_logical(value)
    if logical.blocked:
        return logical
    root = Path(vault_root)
    assert isinstance(value, (str, os.PathLike))
    physical_text = open_spelling(os.fspath(value))
    physical_parts = tuple(physical_text.split("/"))
    below = managed_split_parts(physical_parts, key=_fold)
    physical_parts = (*managed_root_parts(), *(physical_parts if below is None else below))
    candidate = root.joinpath(*physical_parts)

    try:
        relative_parts = candidate.relative_to(root).parts
    except ValueError:
        return _invalid("physical target is outside the vault")

    current = root
    for part in relative_parts:
        current = current / part
        try:
            is_alias = current.is_symlink() or bool(
                getattr(os.path, "isjunction", lambda _path: False)(current)
            )
        except OSError:
            return _invalid("physical target could not be classified")
        if not is_alias:
            continue
        try:
            resolved = current.resolve(strict=True)
            resolved_relative = resolved.relative_to(root.resolve()).as_posix()
        except (OSError, ValueError):
            return _invalid("physical alias is unsafe")
        resolved_result = classify_logical(resolved_relative)
        if resolved_result.disposition is PathDisposition.RESERVED:
            return resolved_result
        return _invalid("physical alias is unsupported by held traversal")

    try:
        resolved = candidate.resolve(strict=True)
        resolved_relative = resolved.relative_to(root.resolve()).as_posix()
    except FileNotFoundError:
        return logical
    except (OSError, ValueError):
        return _invalid("physical target could not be resolved safely")
    resolved_result = classify_logical(resolved_relative)
    if resolved_result.disposition is PathDisposition.RESERVED:
        return resolved_result

    try:
        identity = _lstat_identity(candidate)
    except FileNotFoundError:
        return logical
    except OSError:
        return _invalid("physical target identity is unavailable")
    descriptor_id = identities.descriptor_for(identity)
    if descriptor_id is not None:
        return PathClassification(
            PathDisposition.RESERVED,
            descriptor_id=descriptor_id,
            canonical=logical.canonical,
            reason="filesystem identity belongs to private state",
        )
    return logical


def _validate_registry() -> None:
    ids = [descriptor.id for descriptor in _REGISTRY]
    if (
        len(ids) != len(set(ids))
        or any(not descriptor.owner for descriptor in _REGISTRY)
        or any(type(descriptor.placement) is not StatePlacement for descriptor in _REGISTRY)
        # Canonical data is by definition not rebuildable: a family that is both would drop out of a backup.
        or any(
            descriptor.placement is StatePlacement.EXTERNAL_CANONICAL and descriptor.rebuildable is not False
            for descriptor in _REGISTRY
        )
        # An external family chooses: an unset value would decide silently whether a backup carries it.
        or any(
            descriptor.placement is StatePlacement.EXTERNAL_STATE and descriptor.rebuildable is None
            for descriptor in _REGISTRY
        )
    ):
        raise RuntimeError("internal-state registry is invalid")


_validate_registry()
