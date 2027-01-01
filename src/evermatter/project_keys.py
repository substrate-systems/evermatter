"""Project-key registry — single source of truth lives in the vault.

`<managed root>/_Schema/project-keys.yaml` declares every valid `project:`
value for research-notes and every valid entry for the `projects:` list on
insights/failures/patterns/production-logs.

Adding a key is a YAML edit, not a code change. Validation in `note.py`
calls into this module to get the current accepted set + folder mapping.

If the YAML is missing or unparseable we fall back to a small neutral
starter set so the writer never refuses every project key; a warning
lands in the service log when it fires.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

import yaml

from . import access, bounded_yaml, repository_identity
from .kbdir import managed_join
from .vault import (
    FILENAME_STYLES,
    InvalidSlugError,
    PathGuard,
    PathGuardError,
    PlannedWrite,
    UnparseableFilenameStyleError,
    batch_atomic_write,
    corrected_title_name,
    folder_lookalike_key,
    folder_variants,
    kb_root,
    read_bounded_guarded_bytes,
    read_bytes_without_pinning,
    read_guarded_text,
    yaml_scalar,
)

if TYPE_CHECKING:
    from .governance.principal import RequestPrincipal
    from .vault_store.read import PageMeta

log = logging.getLogger(__name__)


#: The two lists of a project entry that bind a request to the project: the remotes of its repositories, and the keys
#: of the working folders that hold no repository. They are fields of the registry's own format, not vocabulary.
BINDING_REPOSITORIES = "repositories"
BINDING_WORKSPACES = "workspaces"
BINDING_FIELDS = (BINDING_REPOSITORIES, BINDING_WORKSPACES)


def registry_relpath(vault_root: Path | None = None) -> str:
    """The project registry's vault-relative path: the path a release decision names it by.

    `vault_root` names the vault whose layout keeps the schema folder; a call without it reads
    the `nested` path, for a caller that holds no vault.
    """
    if vault_root is None:
        return managed_join("_Schema/project-keys.yaml")
    from . import layout  # imported here: `layout` imports the registries that import this module

    return layout.schema_relpath(vault_root, "project-keys.yaml")


def project_folder_parent(vault_root: Path) -> Path | None:
    """The folder that holds a folder for each project, or None in a `root` vault.

    That is the area of the shipped note type whose folder its project splits, as the typed writer
    places it. A `root` vault files every page flat in its area, so no project has a folder there
    and a project key creates none.
    """
    # imported here: `layout` imports the registries that import this module
    from . import layout, note_types

    if layout.of(vault_root) is layout.Layout.ROOT:
        return None
    # `project` is the closed partition value that the note-type registry schema fixes.
    split = next((t for t in note_types.shipped() if t.partition == "project" and t.folder), None)
    return None if split is None else kb_root(vault_root) / str(layout.area_folder(split, layout.Layout.NESTED))


# Fallback used when project-keys.yaml is missing or malformed. A neutral
# starter set matching `_scaffold/_Schema/project-keys.yaml`, so a vault whose
# config disappeared still accepts the shipped defaults. Real scopes live in the
# vault's project-keys.yaml and auto-register on first write.
_FALLBACK_PROJECTS: dict[str, str] = {
    "personal": "Personal",
    "project-alpha": "Project Alpha",
    "project-beta": "Project Beta",
    "work": "Work",
}


@dataclass(frozen=True)
class ProjectRegistry:
    """Snapshot of the project keys + folder mapping at load time.

    Frozen because keys are referenced from multiple write paths; mutation
    would create inconsistent views across calls.
    """

    project_to_folder: dict[str, str]
    project_to_category: dict[str, str]
    # Keys whose registry entry declares `tenant_scoped: true`: the only
    # projects whose pages may carry a `tenant:` field.
    tenant_scoped: frozenset[str] = frozenset()
    # The domain keys a registry entry declares for its pages (`domain:`, a
    # value or a list), as written: the domains resolver reads them, not this
    # loader. Only keys that set the field appear.
    project_to_domains: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # What a registry entry lists in `repositories:` (normalised remotes) and `workspaces:` (working-folder keys),
    # deduplicated, in written order. A value that two projects list appears under both: `binding_owners` and
    # `binding_findings` read that.
    project_to_repositories: dict[str, tuple[str, ...]] = field(default_factory=dict)
    project_to_workspaces: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # False when a registry is there and could not be read, so these are the built-in keys. A vault with no registry
    # reads as True: it declares no project.
    readable: bool = field(default=True, compare=False)

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(self.project_to_folder.keys())

    def folder_for(self, key: str) -> str | None:
        return self.project_to_folder.get(key)

    def category_for(self, key: str) -> str:
        return self.project_to_category.get(key, "uncategorized")

    def domains_for(self, key: str) -> tuple[str, ...]:
        return self.project_to_domains.get(key, ())

    def binding_lists(self, binding: str) -> dict[str, tuple[str, ...]]:
        """The projects' lists of one binding field, `repositories` or `workspaces`."""
        return self.project_to_repositories if binding == BINDING_REPOSITORIES else self.project_to_workspaces

    def binding_listings(self, binding: str) -> dict[str, tuple[str, ...]]:
        """Each value listed under one binding field with the projects that list it, in registry order."""
        listed: dict[str, list[str]] = {}
        for project, values in self.binding_lists(binding).items():
            for value in values:
                listed.setdefault(value, []).append(project)
        return {value: tuple(projects) for value, projects in listed.items()}

    def binding_owners(self, binding: str) -> dict[str, str]:
        """The project that owns each value of one binding field. A value that two projects list belongs to neither."""
        return {value: projects[0] for value, projects in self.binding_listings(binding).items() if len(projects) == 1}

    def binding_findings(self) -> tuple[str, ...]:
        """One line for each value that two projects list, naming both: such a value matches neither."""
        return tuple(
            f"{'remote' if binding == BINDING_REPOSITORIES else 'working-folder key'} {value!r} is listed on projects "
            f"{', '.join(projects)}, so it matches none of them; remove it from all but one"
            for binding in BINDING_FIELDS
            for value, projects in self.binding_listings(binding).items()
            if len(projects) > 1
        )

    @property
    def content_hash(self) -> str:
        """Identity of the effective keys, folders, categories and domains, not YAML formatting.

        A key's domains join its tuple only when it sets some, so a registry
        that never uses the field hashes exactly as it did before the field
        existed and an upgrade alone rebuilds nothing keyed on this hash.
        """
        entries: list[tuple] = []
        for key in sorted(self.keys):
            entry = (key, self.folder_for(key), self.category_for(key))
            domains = self.domains_for(key)
            entries.append((*entry, sorted(domains)) if domains else entry)
        return hashlib.sha256(
            json.dumps(entries, separators=(",", ":")).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class ProjectKeyIntroduction:
    key: str
    folder: str
    category: str


@dataclass(frozen=True)
class ProjectKeyPlan:
    registry: ProjectRegistry
    introductions: tuple[ProjectKeyIntroduction, ...]
    writes: tuple[PlannedWrite, ...]
    #: New keys that the plan does not register, because the registry is missing and cannot be built at the moment.
    unregistered: tuple[str, ...] = ()

    @property
    def introduced_keys(self) -> tuple[str, ...]:
        return tuple(item.key for item in self.introductions)


def registry_admitted(
    vault_root: Path, *, unrestricted: bool, principal: RequestPrincipal | None = None, purpose: str | None = None,
) -> bool:
    """Use the context's existing open owner view, otherwise require full project storage release."""
    from .governance import egress

    return unrestricted or egress.release_level_for_path_only(
        vault_root, registry_relpath(vault_root), principal=principal, purpose=purpose,
    ) >= egress.LEVEL_FULL


def load_project_registry(vault_root: Path, *, max_bytes: int | None = None) -> ProjectRegistry:
    """Read `_Schema/project-keys.yaml` and return a typed registry.

    Returns a fallback registry on any read/parse failure, with a warning
    logged so service-log readers can see the misconfiguration.
    """
    relative = registry_relpath(vault_root)
    path = Path(vault_root) / relative

    def read_registry() -> bytes:
        # Both readers use the canonical store when it owns the registry.
        if max_bytes is None:
            return read_bytes_without_pinning(path, vault_root)
        return read_bounded_guarded_bytes(vault_root, relative, limit=max_bytes)[0]

    return _load_project_registry(path, read_registry)


def _load_project_registry(path: Path, read_registry: Callable[[], bytes]) -> ProjectRegistry:
    try:
        data = bounded_yaml.safe_load(read_registry().decode("utf-8")) or {}
    except (FileNotFoundError, NotADirectoryError):
        log.warning(
            "project-keys.yaml missing at %s; using built-in fallback set", path
        )
        return _fallback_registry()
    except (OSError, PathGuardError, UnicodeError, yaml.YAMLError) as e:
        log.warning(
            "project-keys.yaml unreadable (%s); using built-in fallback set", e
        )
        # A guarded read reports a missing file as its own error, whose cause says so.
        return replace(_fallback_registry(), readable=isinstance(e.__cause__, FileNotFoundError))

    registry = _registry_from_data(data)
    if registry is None:
        log.warning(
            "project-keys.yaml has no `projects:` mapping; using fallback"
        )
        return replace(_fallback_registry(), readable=False)
    for finding in registry.binding_findings():
        # The owner sees the same findings in the audit (`project_binding`); a log line is for the operator.
        log.warning("project-keys.yaml: %s", finding)
    return registry


@dataclass(frozen=True, slots=True)
class ProjectBindings:
    """What a request reads of the registry: each project's declared domains and which project works on a request.

    `repositories` maps a repository key (`repository_identity.repository_key` of a listed remote) to its project, and
    `workspaces` maps a listed working-folder key to its project. A value that two projects list is left out, so it
    matches neither. `keys` maps each registered key, case-folded, to the key as registered. Everything is immutable,
    so one cached value serves every request.
    """

    domains: Mapping[str, tuple[str, ...]]
    repositories: Mapping[str, str]
    workspaces: Mapping[str, str]
    keys: Mapping[str, str]
    #: Each registered key's display name: the last segment of its registered folder. No default: a mappingproxy
    #: default is refused by dataclasses before Python 3.12, and `of` always passes it.
    labels: Mapping[str, str]
    #: `ProjectRegistry.readable`: False when these are the built-in keys because the vault's registry could not be read.
    readable: bool = True

    @classmethod
    def of(cls, registry: ProjectRegistry) -> ProjectBindings:
        return cls(
            domains=MappingProxyType(dict(registry.project_to_domains)),
            repositories=MappingProxyType({
                repository_identity.repository_key(remote): project
                for remote, project in registry.binding_owners(BINDING_REPOSITORIES).items()
            }),
            workspaces=MappingProxyType(dict(registry.binding_owners(BINDING_WORKSPACES))),
            keys=MappingProxyType({key.casefold(): key for key in registry.keys}),
            labels=MappingProxyType({
                key: str(registry.folder_for(key) or key).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or key
                for key in registry.keys
            }),
            readable=registry.readable,
        )

    def working_subjects(
        self, *, repository: str | None, workspace: str | None, repositories: Sequence[str] = (),
    ) -> tuple[tuple[str, str], ...]:
        """Each project a request works on with how it was found, each once, in the order found.

        `repositories` come first, in the order given (most recently touched first), then `repository`. Each is a key
        or a remote URL, which `repository_identity.repository_key_of` turns into a key: `how` is `repository` for
        both. A workspace equal to a registered key (compared case-insensitively) gives `workspace`; a working-folder
        key that a project lists gives `folder`.
        """
        found: dict[str, str] = {}
        for named in (*repositories, *((repository,) if repository else ())):
            key = repository_identity.repository_key_of(named)
            if key and (owner := self.repositories.get(key)):
                found.setdefault(owner, "repository")
        typed = workspace.strip().casefold() if workspace else ""
        if typed and (project := self.keys.get(typed)):
            found.setdefault(project, "workspace")
        elif typed and (project := self.workspaces.get(typed)):
            found.setdefault(project, "folder")
        return tuple(found.items())


#: Keep only the immutable bindings for one current store file per vault we serve.
_BINDINGS_CACHE: dict[tuple[Path, str], tuple[str, ProjectBindings]] = {}
_BINDINGS_CACHE_LOCK = threading.Lock()
_BINDINGS_CACHE_CAP = 32


def cached_project_domains(root: Path, meta: PageMeta) -> Mapping[str, tuple[str, ...]] | None:
    """Reuse an admitted project mapping after proving the stored overlay's current bytes."""
    cached = _cached_bindings(root, meta)
    return None if cached is None else cached.domains


def _cached_bindings(root: Path, meta: PageMeta) -> ProjectBindings | None:
    return _cached_by_digest(root, meta.path, meta.sha256)


def _cached_by_digest(root: Path, relative: str, digest: str) -> ProjectBindings | None:
    with _BINDINGS_CACHE_LOCK:
        cached = _BINDINGS_CACHE.get((root, relative))
    return cached[1] if cached is not None and cached[0] == digest else None


def _remember_bindings(root: Path, relative: str, digest: str, bindings: ProjectBindings) -> None:
    with _BINDINGS_CACHE_LOCK:
        if len(_BINDINGS_CACHE) >= _BINDINGS_CACHE_CAP:
            _BINDINGS_CACHE.pop(next(iter(_BINDINGS_CACHE)))
        _BINDINGS_CACHE[(root, relative)] = (digest, bindings)


def load_project_domains(root: Path, *, max_bytes: int) -> Mapping[str, tuple[str, ...]]:
    """Read the domains from an already-admitted project registry under the caller's snapshot."""
    return load_project_bindings(root, max_bytes=max_bytes).domains


def load_project_bindings(root: Path, *, max_bytes: int) -> ProjectBindings:
    """Read the bindings from an already-admitted project registry under the caller's snapshot."""
    from .vault_store import read

    relative = registry_relpath(root)

    def stored_bindings() -> ProjectBindings:
        with read.snapshot(root) as view:
            meta = view.page_meta(relative)
            if meta is None or meta.size > max_bytes:
                return ProjectBindings.of(load_project_registry(root, max_bytes=max_bytes))
            cached = _cached_bindings(root, meta)
            if cached is not None:
                return cached
            page = view.page(relative)
        if page is None:
            return ProjectBindings.of(load_project_registry(root, max_bytes=max_bytes))
        loaded = _load_project_registry(root / relative, lambda: page.body)
        bindings = ProjectBindings.of(loaded)
        _remember_bindings(root, relative, page.meta.sha256, bindings)
        return bindings

    stored = read.from_store(root, relative, stored_bindings)
    if stored is not None:
        return stored
    return _file_bindings(root, max_bytes)


def _file_bindings(root: Path, max_bytes: int) -> ProjectBindings:
    """The bindings of a registry file, parsed again only when its bytes change.

    The cache key is a hash of the bytes just read, not the file's timestamps: two writes inside one clock tick
    leave the same mtime and size, and a hash cannot miss an edit. Reading and hashing the file costs a small
    fraction of parsing it, and every recall that carries a `workspace` pays for it.
    """
    relative = registry_relpath(root)
    try:
        raw = read_bounded_guarded_bytes(root, relative, limit=max_bytes)[0]
    except (OSError, PathGuardError):
        # A missing, oversize or unreadable file answers with the fallback registry and its warning, uncached.
        return ProjectBindings.of(load_project_registry(root, max_bytes=max_bytes))
    digest = hashlib.sha256(raw).hexdigest()
    cached = _cached_by_digest(root, relative, digest)
    if cached is not None:
        return cached
    bindings = ProjectBindings.of(_load_project_registry(Path(root) / relative, lambda: raw))
    _remember_bindings(root, relative, digest, bindings)
    return bindings


#: The parsed `filename_style` of each registry file, keyed by the file's bytes, so that naming a
#: corpus page by page parses the YAML once. Bounded: one entry per vault a process serves.
_STYLE_CACHE: dict[str, tuple[bytes, str | None]] = {}
_STYLE_CACHE_CAP = 32


def filename_style(vault_root: Path) -> str | None:
    """The vault's `filename_style` key, or None when it does not set one.

    Deliberately separate from `load_project_registry`: that reader answers with a fallback
    registry on any failure, which is right for project keys (a vault with none still has to
    route writes somewhere) and wrong here. No file, an empty file and a file without the key
    set no style, so the caller takes the default. Anything else that cannot be read as a style
    name raises `InvalidSlugError` with the file named: a file that cannot be opened, a document
    that is no mapping, and a key whose value is empty or no string. Text that does not parse
    raises its subclass `UnparseableFilenameStyleError`, which a write answers with the default
    style and a warning (`vault.derived_filename_style`). The vault may have chosen `slug`, and
    the default would silently name its new pages in another style, so none of these is silent.

    Returns the raw string; `vault.filename_style_source` checks it against the known styles,
    so an unrecognised name is refused there with the source named.

    Each call reads the file's bytes, from the store when the store owns the file. The parsed
    answer is cached by those bytes, so the cache is correct when the file changes. A refusal
    is not cached: it is rare and must name the file's current state.
    """
    where = registry_relpath(vault_root)
    path = Path(vault_root) / where
    try:
        raw = read_bytes_without_pinning(path, vault_root)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise _style_refusal(error) from error
    cached = _STYLE_CACHE.get(str(path))
    if cached is not None and cached[0] == raw:
        return cached[1]
    value = _parse_filename_style(raw)
    if len(_STYLE_CACHE) >= _STYLE_CACHE_CAP:
        _STYLE_CACHE.pop(next(iter(_STYLE_CACHE)))
    _STYLE_CACHE[str(path)] = (raw, value)
    return value


def _style_refusal(error: Exception) -> InvalidSlugError:
    """The refusal for a registry whose style cannot be read."""
    reason = (str(error).splitlines() or [type(error).__name__])[0]
    # Text that does not parse is told apart from a file that cannot be opened: a write goes on
    # in the default style for the first, and refuses for the second, whose content is unknown.
    refusal = (
        UnparseableFilenameStyleError
        if isinstance(error, (UnicodeError, yaml.YAMLError))
        else InvalidSlugError
    )
    return refusal(f"filename style cannot be read from {registry_relpath()}: {reason}")


def _parse_filename_style(raw: bytes) -> str | None:
    """`filename_style` parsed from the registry file's bytes."""
    where = registry_relpath()
    try:
        data = bounded_yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeError, yaml.YAMLError) as error:
        raise _style_refusal(error) from error
    if data is None:
        return None
    if not isinstance(data, dict):
        raise InvalidSlugError(f"filename style cannot be read from {where}: it is not a mapping of keys")
    if "filename_style" not in data:
        return None
    value = data["filename_style"]
    if not isinstance(value, str) or not value.strip():
        raise InvalidSlugError(
            f"filename style {value!r} from {where} is not one of {', '.join(FILENAME_STYLES)}"
        )
    return value


def _registry_from_data(data: object) -> ProjectRegistry | None:
    if not isinstance(data, dict):
        return None
    projects = data.get("projects")
    if not isinstance(projects, dict) or not projects:
        return None

    project_to_folder: dict[str, str] = {}
    project_to_category: dict[str, str] = {}
    tenant_scoped: set[str] = set()
    project_to_domains: dict[str, tuple[str, ...]] = {}
    project_to_repositories: dict[str, tuple[str, ...]] = {}
    project_to_workspaces: dict[str, tuple[str, ...]] = {}
    for key, entry in projects.items():
        if not isinstance(key, str):
            continue
        if isinstance(entry, dict):
            folder = entry.get("folder") or _title_case_slug(key)
            category = entry.get("category") or "uncategorized"
            if entry.get("tenant_scoped") is True:
                tenant_scoped.add(key)
            if domains := _declared_domains(entry.get("domain")):
                project_to_domains[key] = domains
            if remotes := _declared_repositories(entry.get(BINDING_REPOSITORIES)):
                project_to_repositories[key] = remotes
            if folders := _declared_workspaces(entry.get(BINDING_WORKSPACES)):
                project_to_workspaces[key] = folders
        elif isinstance(entry, str):
            # Tolerate short form `key: FolderName`.
            folder = entry
            category = "uncategorized"
        else:
            continue
        project_to_folder[key] = str(folder)
        project_to_category[key] = str(category)
    if not project_to_folder:
        return None
    return ProjectRegistry(
        project_to_folder=project_to_folder,
        project_to_category=project_to_category,
        tenant_scoped=frozenset(tenant_scoped),
        project_to_domains=project_to_domains,
        project_to_repositories=project_to_repositories,
        project_to_workspaces=project_to_workspaces,
    )


def _declared_repositories(value: object) -> tuple[str, ...]:
    """The distinct normalised remotes of a `repositories:` list, in written order.

    A value that names no network repository is skipped, so one bad line never costs the registry its other entries.
    """
    items = value if isinstance(value, (list, tuple)) else (value,)
    return tuple(dict.fromkeys(
        remote for item in items if isinstance(item, str) and (remote := repository_identity.normalise_remote(item))
    ))


def _declared_workspaces(value: object) -> tuple[str, ...]:
    """The distinct working-folder keys of a `workspaces:` list, lower-cased, in written order.

    A value that is not a key is skipped, so one bad line never costs the registry its other entries.
    """
    items = value if isinstance(value, (list, tuple)) else (value,)
    return tuple(dict.fromkeys(
        key for item in items if isinstance(item, str) and repository_identity.is_key(key := item.strip().lower())
    ))


def _declared_domains(value: object) -> tuple[str, ...]:
    """The distinct non-empty strings of a `domain:` value or list, in written order."""
    items = value if isinstance(value, (list, tuple)) else (value,)
    return tuple(
        dict.fromkeys(item.strip() for item in items if isinstance(item, str) and item.strip())
    )


def _fallback_registry() -> ProjectRegistry:
    return ProjectRegistry(
        project_to_folder=dict(_FALLBACK_PROJECTS),
        project_to_category={k: "uncategorized" for k in _FALLBACK_PROJECTS},
    )


def reuse_folder_spelling(folder: str, existing: Iterable[str]) -> str:
    """The existing folder name that shares `folder`'s `folder_lookalike_key`, else `folder`.

    An exact match wins; among variants the first in sorted order is stable. `existing` holds
    folder names, so a name that differs only by case or separators is the same folder.
    """
    names = set(existing)
    if folder in names:
        return folder
    return next(iter(folder_variants(names, folder)), folder)


def project_parent_rel(vault_root: Path) -> str | None:
    """The vault-relative folder that holds each registered project's research folder, or None in a `root` vault."""
    parent = project_folder_parent(vault_root)
    return None if parent is None else parent.relative_to(vault_root).as_posix()


def child_folder_names(vault_root: Path, directory: Path, spellings: Iterable[str]) -> list[str]:
    """Names of the folders directly under `directory` that look like one of `spellings`; stored folders come from the store.

    A new key takes the spelling of such a folder and says so, so a folder that is hidden from a restricted caller is left out.
    """
    from .vault import folders_seen
    from .vault_store import directory as store_directory

    root = Path(vault_root).resolve()
    parent = directory.resolve().relative_to(root).as_posix()
    wanted = {folder_lookalike_key(spelling) for spelling in spellings}
    return folders_seen(root, parent, [
        name for name in store_directory.folder_names(root, parent) if folder_lookalike_key(name) in wanted
    ])


def _title_case_slug(key: str, existing: Iterable[str] = ()) -> str:
    """Auto-derive a folder name from a slug key (`project-alpha` → `Project Alpha`).

    A name in `existing` with the same `folder_lookalike_key` is reused as spelled.
    """
    return reuse_folder_spelling(" ".join(part.capitalize() for part in key.split("-")), existing)


_SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{0,40}$")


class InvalidProjectFolderError(ValueError):
    """A caller-named project folder that is not one portable folder name."""


def require_portable_folder(folder: object) -> str:
    """`folder` when it is the name the vault's own writer would give it, else refuse.

    The rule is the note writer's (`vault.corrected_title_name`): one segment, NFKC, no character
    a platform or the wikilink grammar refuses, no leading dot, no trailing dot or space, and no
    reserved device name. A refusal names the spelling the writer would use, when there is one.
    """
    if not isinstance(folder, str) or not folder:
        raise InvalidProjectFolderError(
            f"INVALID_PROJECT_FOLDER: project folder {folder!r} is not one portable folder name"
        )
    portable = corrected_title_name(folder).name
    if portable != folder:
        hint = f"; name it {portable!r} instead" if portable else ""
        raise InvalidProjectFolderError(
            f"INVALID_PROJECT_FOLDER: project folder {folder!r} is not one portable folder name{hint}"
        )
    return folder


class InvalidProjectKeyError(ValueError):
    """A project key that the registry cannot take. Its text says what to change."""


class UnreadableProjectKeysError(InvalidProjectKeyError):
    """The registry file does not load, so neither the folders of its keys nor a place for a new key is known."""

    def __init__(self, relative: str, error: Exception):
        super().__init__(
            f"{relative} cannot be read: {bounded_yaml.fault(error)}. Correct the file, then try again; "
            "nothing was written"
        )


class NoPlaceForProjectKeyError(InvalidProjectKeyError):
    """The registry file loads, but a new key cannot join its `projects` without a change to something else."""

    def __init__(self, relative: str, keys: Iterable[str], reason: str):
        super().__init__(
            f"{relative} cannot take the project key {', '.join(map(repr, keys))}: {reason}. Write the key into the file "
            "under `projects:`, on lines of its own, then try again; nothing was written"
        )


def require_readable_registry(vault_root: Path) -> None:
    """Raise `UnreadableProjectKeysError` when the registry file does not load. A missing file is no fault."""
    root = Path(vault_root)
    path = root / registry_relpath(root)
    try:
        bounded_yaml.safe_load(read_bytes_without_pinning(path, root).decode("utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return
    except (UnicodeError, yaml.YAMLError) as error:
        raise UnreadableProjectKeysError(registry_relpath(root), error) from None


class ProjectKeyTypoError(InvalidProjectKeyError):
    """Raised when a new key looks like a typo of an existing registered key.

    The caller's natural response is to re-call with the suggested key
    instead — an LLM agent sees `close_match` in the error and self-corrects.
    Hand-edit YAML if the new key really is a deliberate new concept.
    """

    def __init__(self, key: str, close_match: str, distance: int):
        self.key = key
        self.close_match = close_match
        self.distance = distance
        super().__init__(
            f"project key {key!r} looks like a typo of existing key "
            f"{close_match!r} (edit distance {distance}). Use the existing "
            f"key, or hand-edit _Schema/project-keys.yaml if this is a "
            f"deliberate new concept."
        )


def _levenshtein(a: str, b: str, *, max_dist: int = 3) -> int:
    """Standard Levenshtein with an early-exit cap.

    Returns `max_dist + 1` once the lower bound on remaining work exceeds
    `max_dist` — we don't care about exact distances above the guard
    threshold, only whether the key is "close" or not.
    """
    if a == b:
        return 0
    if abs(len(a) - len(b)) > max_dist:
        return max_dist + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur[j] = min(
                cur[j - 1] + 1,        # insertion
                prev[j] + 1,           # deletion
                prev[j - 1] + cost,    # substitution
            )
            if cur[j] < row_min:
                row_min = cur[j]
        if row_min > max_dist:
            return max_dist + 1
        prev = cur
    return prev[-1]


# Distance ≤ this many edits → assume typo and block. Single-char typos
# (e.g. project-alhpa/project-alpha) get caught; deliberately new keys with
# 3+ edits from anything existing flow through silently.
_TYPO_DISTANCE_THRESHOLD = 2


def _closest_existing_key(
    new_key: str, existing_keys: list[str]
) -> tuple[str, int] | None:
    """Return `(closest_key, distance)` if within the typo threshold, else None."""
    best: tuple[str, int] | None = None
    for existing in existing_keys:
        d = _levenshtein(new_key, existing, max_dist=_TYPO_DISTANCE_THRESHOLD)
        if d <= _TYPO_DISTANCE_THRESHOLD:
            if best is None or d < best[1]:
                best = (existing, d)
    return best


def _bootstrap_registry_text() -> str:
    lines = [
        "# Project keys for research-notes and cross-cutting projects: list.",
        "# Evermatter loads this at startup and auto-appends new keys on use.",
        "",
        "projects:",
    ]
    for key, folder in _FALLBACK_PROJECTS.items():
        lines.extend(
            (f"  {key}:", f"    folder: {folder}", "    category: uncategorized")
        )
    return "\n".join(lines) + "\n"


def _with_entries(text: str, entries: Sequence[ProjectKeyIntroduction], relative: str) -> str:
    """The registry text with each entry at the end of its `projects` mapping, and nothing else changed."""

    def refusal(reason: str) -> NoPlaceForProjectKeyError:
        return NoPlaceForProjectKeyError(relative, (item.key for item in entries), reason)

    if not entries:  # a replay whose keys the file already holds
        return text if text.endswith("\n") else text + "\n"
    before = bounded_yaml.safe_load(text)
    root = bounded_yaml.compose(text)
    before = {} if before is None else before
    if not isinstance(before, dict) or (isinstance(root, yaml.MappingNode) and root.flow_style):
        raise refusal("the file is not a block of `key: value` lines")
    held = before.get("projects")
    held = {} if held is None else held
    if not isinstance(held, dict):
        raise refusal("`projects` is not a mapping of keys")
    if known := [item.key for item in entries if item.key in held]:
        raise refusal(f"the entry of {', '.join(map(repr, known))} names no folder")

    fields = root.value if isinstance(root, yaml.MappingNode) else []  # a file of comments alone can be a null
    at, indent, opening = len(text), 2, "projects:\n"
    for place, (name, value) in enumerate(fields):
        if name.value != "projects":
            continue
        opening = ""
        if place + 1 < len(fields):
            # The comments right above the next field belong to that field.
            following = fields[place + 1][0].start_mark
            lines = text[: following.index - following.column].splitlines(keepends=True)
            while lines and (not lines[-1].strip() or lines[-1].startswith("#")):
                lines.pop()
            at = sum(map(len, lines))
        if held:
            if value.flow_style:
                raise refusal("`projects` is written in braces")
            indent = value.value[0][0].start_mark.column
        elif value.start_mark.index != value.end_mark.index:
            # An empty mapping or a null, written out: entries under it need the place that it takes.
            start, end = value.start_mark.index, value.end_mark.index
            if "#" in text[start:end]:
                raise refusal("a comment stands inside the empty `projects`")
            rest = text[end:].partition("\n")[0]
            kept = text[:start] if rest.strip() else text[:start].rstrip(" \t")
            text, at = kept + text[end:], at + len(kept) - end

    outer, inner = " " * indent, " " * (indent + 2)
    block = opening
    for item in entries:
        # A caller may name the folder, so it is written as a quoted scalar.
        folder = yaml.safe_dump(item.folder, default_style='"', allow_unicode=True, width=1 << 16)
        block += (
            f"\n{outer}# auto-registered by evermatter\n"
            f"{outer}{yaml_scalar(item.key)}:\n"
            f"{inner}folder: {folder.strip()}\n"
            f"{inner}category: {yaml_scalar(item.category)}\n"
        )
    above = text[:at]
    if above and not above.endswith("\n"):
        above += "\n"
    updated = above + block + text[at:]
    added = {item.key: {"folder": item.folder, "category": item.category} for item in entries}
    try:
        reads_back = bounded_yaml.safe_load(updated) == {**before, "projects": {**held, **added}}
    except (yaml.YAMLError, RecursionError):  # a value that holds itself has no end to compare
        reads_back = False
    if not reads_back:
        raise refusal("the key would not read back beside what the file holds")
    return updated


def _trashed_registry(root: Path) -> tuple[str, ProjectRegistry] | None:
    """The newest copy of a missing registry in the trash, with the projects it declares, or None."""
    from . import needed_pages

    copy = needed_pages.trash_copy(root, registry_relpath(root))
    if copy is None:
        return None
    try:
        declared = _registry_from_data(bounded_yaml.safe_load(copy[0]) or {})
    except yaml.YAMLError:
        return None
    return None if declared is None else (copy[0], declared)


def missing_list_warnings(plan: ProjectKeyPlan) -> list[str]:
    """What the reply of a save says when `plan` builds a missing registry, or cannot build it now."""
    from . import needed_pages

    if plan.unregistered:
        return [
            f"The vault's list of projects is missing, so this save did not add {', '.join(plan.unregistered)} to it. "
            "Once the list is back, name the project again on a save."
        ]
    return [
        f"The vault's list of projects was missing, so Evermatter wrote it again at {write.guard.target}. "
        "Check the folder names in it, and put your own file back if they are wrong. "
        f"{needed_pages.OTHER_TRASH}"
        for write in plan.writes if write.guard is not None and write.guard.expects_absence
    ]


def plan_project_keys(
    vault_root: Path,
    keys: list[str] | tuple[str, ...],
    *,
    category: str = "uncategorized",
    folders: dict[str, str] | None = None,
    replay_introductions: tuple[ProjectKeyIntroduction, ...] = (),
) -> ProjectKeyPlan:
    """Purely plan a folded registry update for zero or more project keys.

    A missing registry is built by the plan that names a key, from its newest copy in the trash. Where the folder is no
    vault at the moment nothing is built: the plan then writes nothing and names the new keys in `unregistered`.
    """
    if type(keys) not in {list, tuple} or len(keys) > 64:
        raise ValueError("project key plan must contain at most 64 keys")
    from . import needed_pages

    root = Path(vault_root)
    path = root / registry_relpath(root)
    buildable = True
    try:
        text, guard = read_guarded_text(root, path)
        path_exists = True
        try:
            parsed = bounded_yaml.safe_load(text) or {}
        except yaml.YAMLError as error:
            if keys:
                raise UnreadableProjectKeysError(registry_relpath(root), error) from None
            parsed = {}
        declared = _registry_from_data(parsed)
        stands_in = declared is None
        current = declared or _fallback_registry()
    except FileNotFoundError:
        buildable = bool(keys) and needed_pages.can_take_entry(root, path)
        guard = PathGuard.capture(
            root, path.relative_to(root).as_posix(), leaf_policy="absent"
        )
        path_exists = False
        # The plan that lists the trash also writes the registry, so the next save does not list it again.
        restored = _trashed_registry(root) if buildable else None
        stands_in = False
        text, current = restored or (_bootstrap_registry_text(), _fallback_registry())
    proposed_folders = dict(current.project_to_folder)
    proposed_categories = dict(current.project_to_category)
    introductions: list[ProjectKeyIntroduction] = []
    replay_by_key = {item.key: item for item in replay_introductions}
    seen: set[str] = set()
    parent = project_folder_parent(root)
    known_folders = sorted(
        set(proposed_folders.values()) | (set() if parent is None else set(child_folder_names(root, parent, [
            *(_title_case_slug(key) for key in keys if type(key) is str), *(name for name in (folders or {}).values() if isinstance(name, str)),
            *(item.folder for item in replay_introductions),
        ])))
    )
    for raw in keys:
        if type(raw) is not str or not _SLUG_RE.fullmatch(raw):
            spelled = "-".join(raw.lower().split()) if type(raw) is str else ""
            hint = f". Use {spelled!r}" if _SLUG_RE.fullmatch(spelled) else ""
            raise InvalidProjectKeyError(
                f"project key {raw!r} is not a valid slug "
                f"(must match {_SLUG_RE.pattern}; lowercase + dashes){hint}"
            )
        if raw in seen:
            continue
        seen.add(raw)
        replay = replay_by_key.get(raw)
        if raw in proposed_folders:
            if replay is not None:
                if (
                    proposed_folders[raw] != replay.folder
                    or proposed_categories.get(raw, "uncategorized") != replay.category
                ):
                    raise ValueError("prepared project registration no longer matches")
                introductions.append(replay)
            continue
        close = _closest_existing_key(raw, list(proposed_folders))
        if close is not None:
            raise ProjectKeyTypoError(raw, close[0], close[1])
        named = (folders or {}).get(raw) if replay is None else None
        folder_name = replay.folder if replay is not None else (
            require_portable_folder(named) if named is not None else _title_case_slug(raw, known_folders)
        )
        variant = reuse_folder_spelling(folder_name, known_folders)
        if variant != folder_name:
            if parent is not None and access.refuse_if_excluded(root, (parent / variant).relative_to(root).as_posix()):
                raise ValueError(
                    f"PATH_VARIANT_EXISTS: project folder {folder_name!r} cannot be used, because `_access.yaml` closes "
                    "one of that name; choose another name"
                )
            raise ValueError(
                f"PATH_VARIANT_EXISTS: project folder {folder_name!r} matches the "
                f"existing folder {variant!r} apart from case, Unicode form or separators; "
                "use that spelling"
            )
        known_folders.append(folder_name)
        item_category = replay.category if replay is not None else category
        introduction = ProjectKeyIntroduction(raw, folder_name, item_category)
        introductions.append(introduction)
        proposed_folders[raw] = folder_name
        proposed_categories[raw] = item_category

    registry = ProjectRegistry(proposed_folders, proposed_categories)
    if not buildable:
        return ProjectKeyPlan(registry, (), (), tuple(item.key for item in introductions))
    if not introductions and path_exists:
        return ProjectKeyPlan(registry, (), ())

    entries = [item for item in introductions if item.key not in current.project_to_folder]
    if stands_in:
        # The built-in keys go once the file has a key of its own, so the ones that this call names are written too.
        entries += [
            ProjectKeyIntroduction(key, folder, "uncategorized")
            for key, folder in current.project_to_folder.items()
            if key in seen
        ]
    text = _with_entries(text, entries, registry_relpath(root)) if introductions else text
    project_directories = (
        ()
        if parent is None
        else tuple(parent / item.folder for item in introductions)
    )
    write = PlannedWrite(
        path,
        text,
        create_only=not path_exists,
        guard=guard,
        ensure_directories=project_directories,
    )
    return ProjectKeyPlan(registry, tuple(introductions), (write,))


def register_project_key(
    vault_root: Path,
    key: str,
    *,
    folder: str | None = None,
    category: str = "uncategorized",
) -> tuple[str, str, bool]:
    """Add a new project key to `_Schema/project-keys.yaml`. Idempotent.

    Returns `(key, folder, was_new)`. `was_new` is True when the key
    didn't exist before (so callers can surface a warning to the user).

    Design rationale: the writer auto-registers unknown project keys on
    use rather than refusing — you usually drive this through an LLM and
    shouldn't have to edit YAML by hand. Typo risk is mitigated by
    surfacing the registration as a warning every time it fires; you
    can revert via `move_file` + manual YAML edit if needed.

    Refuses non-slug keys (must match `^[a-z][a-z0-9-]{0,40}$`) so a stray
    `Vehicles` or `vehicles!` doesn't pollute the registry. The folder
    name is free-form (Title Case allowed).
    """
    plan = plan_project_keys(
        vault_root,
        [key],
        category=category,
        folders={key: folder} if folder is not None else None,
    )
    if plan.unregistered:
        from . import needed_pages

        needed_pages.require_vault_here(vault_root)
    if not plan.introductions:
        return key, plan.registry.folder_for(key) or folder or _title_case_slug(key), False
    batch_atomic_write(plan.writes, vault_root=vault_root)
    introduction = plan.introductions[0]
    parent = project_folder_parent(vault_root)
    if parent is not None:
        (parent / introduction.folder).mkdir(parents=True, exist_ok=True)
    return key, introduction.folder, True
