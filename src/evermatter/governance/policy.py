"""Governance policy loader — strict YAML under `_Governance/`, fingerprinted.

Mirrors `access._load_config`/`access.policy_fingerprint` (`access.py:59-135`):
a missing (or file-less) policy directory yields the cached `EMPTY_POLICY`
singleton with a stable "missing" fingerprint; a present one is gated by a
cheap per-file stat signature, and a content hash — computed only when that
signature moves — is the stable identity handed to callers and used as the
membership memo key (`membership.py`). A synchronisation conflict copy anywhere
under `_Governance/` (Obsidian `(conflicted copy …)` or Syncthing
`.sync-conflict-…`) refuses the compile: the last good policy stays in
effect and the refusal is surfaced as a finding, never silently merged.

Schema v1 is strict and deliberately small (see the change's design doc,
§Risks — "selector expressiveness creep"): one YAML document per file,
`governance_version: 1`, an immutable ULID `id`. Unknown top-level FIELDS on
a recognized document are a compile error (fail-closed, the whole compile
refuses); unrecognized FILES under `_Governance/` are a warning and are
ignored (forward-compat — a newer kernel's file kinds don't break an older
one).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import functools
import hashlib
import json
import os
import re
import sqlite3
import stat
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import yaml

from .. import (
    bounded_yaml,
    context_refs,
    held_fs,
    kbdir,
    memory_refs,
    project_membership,
    reserved_paths,
)
from ..cli_ops import OpError
from ..kbdir import managed_join, managed_root, managed_split_parts
from . import artifact_census
from . import store as store_module

GOVERNANCE_DIRNAME = "_Governance"
#: The marker that a governed policy commit writes in the governance folder until it completes.
PENDING_MARKER = ".policy-mutation.pending.json"


def is_governance_path(rel_path: str) -> bool:
    """True when `rel_path` IS the policy tree or lives inside it.

    The policy tree is never vault content, for any audience including the
    owner — the answer never depends on who is asking, so this is a structural
    exclusion rather than a release decision. Callers use it to prune the tree
    from a walk AND to refuse a scan whose root points at it: pruning alone
    only ever removes it as a CHILD, and a directory is never a child of
    itself, so a scoped probe straight at `_Governance` walked it happily.
    """
    clean = str(rel_path or "").replace("\\", "/").strip("/")
    if not clean:
        return False
    folded = GOVERNANCE_DIRNAME.casefold()
    return any(part.casefold() == folded for part in clean.split("/"))


def is_workflow_state_path(rel_path: str) -> bool:
    """True for a record that a door keeps about its own work: a curation run, an episode journal or a relation review.

    Doors write these records for every caller, and no audience is served them. Nothing compiles
    them as policy. The match is exact, so a variant spelling stays a policy path.
    """
    from .. import (
        relation_review,  # the review folder is its owner's constant; a top-level import would cycle
    )

    parts = tuple(str(rel_path or "").split("/"))
    # These are canonical path components and fixed storage folders, not a vocabulary or a meaning classifier.
    below = managed_split_parts(parts)
    return (
        below is not None
        and len(below) > 2
        and not any(part in ("", ".", "..") for part in parts)
        and below[:2] in ((GOVERNANCE_DIRNAME, _CURATION_DIRECTORY), relation_review.REVIEW_FOLDER)
    )


GOVERNANCE_VERSION = 1
DISCLOSURE_MIN = 0
DISCLOSURE_MAX = 6  # L0 (nothing) .. L6 (full disclosure)

# Crockford base32 (no I L O U), 26 chars — the ULID alphabet + length, not a
# full ULID timestamp/randomness validity check (format only; ids are
# user-authored in the vault's YAML, never minted by this read-only kernel).
_ULID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")


def is_valid_document_id(value: object) -> bool:
    """Return whether ``value`` is the canonical policy document-id grammar."""
    return isinstance(value, str) and _ULID_RE.fullmatch(value) is not None


# Conflict-copy filenames, one substring per synchronisation tool the vault may
# be replicated with. Substrings only, because each tool appends its own
# timestamp/id: Obsidian Sync writes "file (conflicted copy 2024-01-01).md" and
# Syncthing writes "file.sync-conflict-20240101-120000-ABCDEFG.md". Always
# compared against a lower-cased filename (no tool guarantees case, and a stray
# capital-C sibling must still be caught as a conflict, not mistaken for a
# second, differently-named policy document).
#
# Every other walker in this codebase already filters the hyphenated form
# (`find_corpus`, `vault`, `lexstore`, `freshness`, `media_worker`); this is the
# one place where missing it is a disclosure bug rather than a stale read.
_CONFLICT_MARKERS = ("conflicted copy", ".sync-conflict-")
_DOCUMENT_KINDS = ("scopes", "rules", "grants")
_DOCUMENT_KIND_ORDER = {
    kind: index for index, kind in enumerate(_DOCUMENT_KINDS)
}


def is_conflict_copy(name: str) -> bool:
    """True when `name` is a synchronisation conflict copy, for any known tool.

    Shared by policy-document discovery, the governance file walk, and the
    receipt tree so a conflict cannot be a policy document in one walk and an
    ordinary file in another.
    """
    folded = str(name).lower()
    return any(marker in folded for marker in _CONFLICT_MARKERS)


# Distinct from `EMPTY_POLICY`'s "missing" sentinel on purpose: a refused
# compile with NO prior good compile to fall back on (a cold start) is a
# fail-closed floor, not "no governance in effect". See `_blocked`.
BLOCKED_FINGERPRINT = "blocked"

# nosemgrep: ep-word-set -- The policy document schema fixes the selector field names.
_SCOPE_SELECTOR_FIELDS = ("paths", "projects", "tags", "types", "classes", "refs", "sensitivity")
#: The selector that reads an item's effective sensitivity classes: it stands alone in its scope and
#: never in `exclude`, because a class scope only restricts (`membership._scope_matches`).
SENSITIVITY_SELECTOR = "sensitivity"
_SCOPE_ALLOWED_FIELDS = frozenset(
    {
        "governance_version",
        "id",
        "name",
        "exclude",
        "constraint",
        "default_deny",
        "residual",
        "serves_view",
        *_SCOPE_SELECTOR_FIELDS,
    }
)
_SCOPE_EXCLUDE_ALLOWED_FIELDS = frozenset(_SCOPE_SELECTOR_FIELDS) - {SENSITIVITY_SELECTOR}
_RULE_ALLOWED_FIELDS = frozenset(
    {
        "governance_version",
        "id",
        "scope_ids",
        "audience",
        "purpose",
        "purpose_condition",
        "kind",
        "ceiling",
        "options",
    }
)
_STANDING_GRANT_ALLOWED_FIELDS = frozenset(
    {"governance_version", "id", "kind", "scope_ids", "audience", "ceiling"}
)
_RELEASE_GRANT_ALLOWED_FIELDS = frozenset(
    {
        "governance_version",
        "id",
        "kind",
        "path",
        "ref",
        "content_hash",
        "to_audience",
        "released_at",
        "why",
        "bridge_scope",
        "bridge_of",
        "options",
    }
)
_RELEASE_DEPENDENCY_FIELDS = frozenset(
    {"ref", "path", "content_hash", "restriction_signature"}
)
_RELEASE_OPTIONS_FIELDS = frozenset({"strip_provenance"})
_RULE_OPTION_STRING_FIELDS = frozenset({"notice", "constraint", "abstract", "bridge"})
_RULE_OPTION_CONTROL_FIELDS = frozenset({"suspended"})
_RULE_OPTION_FIELDS = _RULE_OPTION_STRING_FIELDS | _RULE_OPTION_CONTROL_FIELDS
_PURPOSE_CONDITIONS = frozenset({"matches", "outside"})
_RULE_KINDS = frozenset({"standing", "org_cap"})
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CONSTRAINT_MAX_CHARS = 500


def _mapping_key_sort_key(value: Any) -> tuple[str, str, str]:
    value_type = type(value)
    return value_type.__module__, value_type.__qualname__, repr(value)


def _check_mapping_keys(
    mapping: dict[Any, Any],
    allowed: frozenset[str],
    location: str,
    findings: list[dict[str, str]],
    *,
    separator: str,
    noun: str,
) -> None:
    """Validate a strict YAML mapping without comparing heterogeneous keys."""
    non_string = sorted(
        (key for key in mapping if not isinstance(key, str)),
        key=_mapping_key_sort_key,
    )
    for key in non_string:
        findings.append(
            _finding(
                "invalid_field",
                location,
                f"{noun} keys must be strings; got {type(key).__name__}",
            )
        )
    unknown = sorted(
        key for key in mapping if isinstance(key, str) and key not in allowed
    )
    for key in sorted(unknown):
        findings.append(
            _finding(
                "unknown_field",
                f"{location}{separator}{key}",
                f"unknown {noun} {key!r}",
            )
        )


def _check_option_keys(
    options: dict[Any, Any],
    allowed: frozenset[str],
    rel: str,
    findings: list[dict[str, str]],
) -> None:
    """Reject YAML's non-string and unregistered option keys."""
    _check_mapping_keys(
        options,
        allowed,
        f"{rel}:options",
        findings,
        separator=".",
        noun="option",
    )
    if "credential_scrubber" in options:
        findings.append(
            _finding(
                "owner_migration_required",
                f"{rel}:options.credential_scrubber",
                "remove credential_scrubber through a reviewed owner migration",
            )
        )


@dataclass(frozen=True)
class Scope:
    """A named membership selector: any positive selector kind, minus excludes."""

    id: str
    source: str
    name: str | None = None
    constraint: str | None = None
    #: When true, an audience that no standing rule names receives NOTHING for
    #: an item in this scope, instead of full release. It inverts one default;
    #: it is not a rule and never lowers an authored ceiling (see
    #: `decisions._decide_at`). The owner is never subject to it.
    default_deny: bool = False
    #: When true, membership assigns this scope to every page and file that no
    #: other scope selects. A residual scope carries no selector or exclude
    #: fields, and a policy holds at most one (see `Policy.residual_scope_id`).
    residual: bool = False
    #: The read view whose membership this scope declares (`read_view.SERVED`), or None. A policy
    #: holds at most one scope per view, and the scope's selectors decide the view's pages.
    serves_view: str | None = None
    paths: tuple[str, ...] = ()
    projects: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    types: tuple[str, ...] = ()
    classes: tuple[str, ...] = ()
    refs: tuple[str, ...] = ()
    #: Sensitivity class keys in registry token form. A scope that holds them holds no other selector.
    sensitivity: tuple[str, ...] = ()
    exclude_paths: tuple[str, ...] = ()
    exclude_projects: tuple[str, ...] = ()
    exclude_tags: tuple[str, ...] = ()
    exclude_types: tuple[str, ...] = ()
    exclude_classes: tuple[str, ...] = ()
    exclude_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Rule:
    """A standing rule or org cap: audience + optional purpose + a ceiling."""

    id: str
    source: str
    scope_ids: tuple[str, ...]
    audience: str
    ceiling: int
    purpose: str | None = None
    purpose_condition: str = "matches"  # "matches" (allow) | "outside" (restrict)
    kind: str = "standing"  # "standing" | "org_cap"
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StandingGrant:
    """A standing exception that can only ever raise a ceiling, never lower one."""

    id: str
    source: str
    scope_ids: tuple[str, ...]
    audience: str
    ceiling: int


@dataclass(frozen=True)
class ReleaseDependency:
    """One exact source snapshot covered by a bridge release approval."""

    ref: str
    path: str
    content_hash: str
    restriction_signature: str


@dataclass(frozen=True)
class ReleaseGrant:
    """Exact-item approval gate; never participates in the scope lattice."""

    id: str
    source: str
    path: str
    ref: str
    content_hash: str
    to_audience: str
    released_at: str
    why: str
    bridge_scope: str
    bridge_of: tuple[ReleaseDependency, ...]
    strip_provenance: tuple[str, ...]
    raw_protection: dict[str, Any] | None = None
    field_release: dict[str, Any] | None = None


@dataclass(frozen=True)
class Policy:
    fingerprint: str
    scopes: dict[str, Scope] = field(default_factory=dict)
    rules: tuple[Rule, ...] = ()
    grants: tuple[StandingGrant, ...] = ()
    release_grants: tuple[ReleaseGrant, ...] = ()
    findings: tuple[dict[str, str], ...] = ()

    @property
    def empty(self) -> bool:
        """True for the no-`_Governance/` (or file-less) singleton — the fast path."""
        return self.fingerprint == "missing"

    @functools.cached_property
    def residual_scope_id(self) -> str | None:
        """The one scope that selects what no other scope selects, if declared."""
        return next((key for key, scope in self.scopes.items() if scope.residual), None)

    @functools.cached_property
    def class_scope_ids(self) -> frozenset[str]:
        """The class scopes: those that select an item by its effective sensitivity classes."""
        return frozenset(key for key, scope in self.scopes.items() if scope.sensitivity)

    @property
    def blocked(self) -> bool:
        """True for the cold-start fail-closed floor (see `_blocked`): a
        refused compile (conflict or compile-error findings) with no prior
        good policy for this vault to fall back on.

        Never conflated with `.empty`: `EMPTY_POLICY` means "no governance
        configured, fully open"; `.blocked` means "governance IS configured,
        but the current state can't be trusted, so refuse rather than open."
        Every caller that consults `scopes`/`rules`/`grants` must check
        `pol.blocked` immediately after `pol.empty`, the same way it already
        checks `pol.empty` first (see `governance.decide_paths`).
        """
        return self.fingerprint == BLOCKED_FINGERPRINT

    @property
    def conflicted(self) -> bool:
        """True when a synchronisation conflict copy is present under `_Governance/`.

        Deliberately NOT folded into `.blocked`. A conflict on a warm vault must
        keep SERVING the last good policy — flooring every read to L0 because a
        sync tool dropped a sibling file would be worse than the defect. What it
        must not do is let policy be AUTHORED, because the author cannot see
        which of the two documents will win. The authoring gate and guarded
        prospective snapshot both refuse every supported conflict-copy shape.

        Before conflict detection was widened, a conflict alongside its original
        produced a `duplicate_id` error that refused the mutation by accident.
        Filtering the copy at discovery removed that refusal, so this restores
        it deliberately and for the right reason.
        """
        return any(f.get("code") == "conflicted_copy" for f in self.findings)


@dataclass(frozen=True)
class AuthoringFileIdentity:
    """One no-follow regular-file identity captured from the workspace."""

    path: str
    identity: held_fs.StableIdentity
    sha256: str


@dataclass(frozen=True)
class AuthoringSnapshot:
    """Stable source state that a prospective policy was compiled from."""

    documents: tuple[tuple[str, bytes], ...]
    source_fingerprint: str
    conflict_set_digest: str
    guard_generation: str
    file_identities: tuple[AuthoringFileIdentity, ...]
    directory_identities: tuple[tuple[str, held_fs.StableIdentity], ...]
    governance_root_identity: held_fs.StableIdentity | None


@dataclass(frozen=True)
class ProspectiveCompile:
    """A compiled target bound to the exact live authoring snapshot."""

    snapshot: AuthoringSnapshot
    target_documents: tuple[tuple[str, bytes], ...]
    policy: Policy


def observe_authoring_snapshot(vault_root: Path) -> AuthoringSnapshot | None:
    """Acquire one stable no-follow workspace snapshot without selecting authority.

    This is the mirror/recovery counterpart to ``compile_prospective``.  It does
    not consult or advance the activation store: callers may compare the
    mutable authoring workspace with already-reviewed immutable bytes, but may
    never infer active policy from this observation.
    """

    before = _probe_authoring_tree(Path(vault_root))
    read = _probe_authoring_tree(Path(vault_root))
    after = _probe_authoring_tree(Path(vault_root))
    if (
        before is None
        or read is None
        or after is None
        or before != read
        or read != after
        or read.conflict_paths
    ):
        return None
    documents = dict(read.documents)
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    return AuthoringSnapshot(
        documents=read.documents,
        source_fingerprint=_document_fingerprint(documents),
        conflict_set_digest=_path_set_digest(
            b"exomem.governance-conflict-set.v1", read.conflict_paths
        ),
        guard_generation="",
        file_identities=read.file_identities,
        directory_identities=read.directory_identities,
        governance_root_identity=read.root_identity,
    )


def _mirror_relative_path(relative: str) -> bool:
    path = Path(relative)
    return (
        not path.is_absolute()
        and len(path.parts) == 2
        and path.parts[0] in {"scopes", "rules", "grants"}
        and path.parts[1] not in {"", ".", ".."}
        and path.parts[1].endswith(".yaml")
        and relative == path.as_posix()
    )


def _authoring_snapshot_relative_path(relative: str) -> bool:
    """Return whether ``relative`` is a canonical, non-operational authoring path."""

    if (
        not isinstance(relative, str)
        or not relative
        or "\\" in relative
        or "\x00" in relative
        or ":" in relative
    ):
        return False
    parts = tuple(relative.split("/"))
    return (
        all(part not in {"", ".", ".."} for part in parts)
        and not _is_operational_relative(relative)
        and not any(is_conflict_copy(part) for part in parts)
    )


def _immutable_companion_documents(
    documents: Mapping[str, bytes],
) -> dict[str, bytes]:
    return {
        relative: content
        for relative, content in documents.items()
        if not _mirror_relative_path(relative)
    }


def _same_authoring_identity(
    observed: held_fs.StableIdentity | None,
    expected: held_fs.StableIdentity | None,
) -> bool:
    if observed is None or expected is None:
        return observed is expected
    return (
        observed.device == expected.device
        and observed.inode == expected.inode
        and observed.kind == expected.kind
        and (observed.kind != "file" or observed.link_count == expected.link_count == 1)
    )


def _workspace_mirror_plan(
    current: AuthoringSnapshot,
    reviewed: AuthoringSnapshot,
    target_documents: tuple[tuple[str, bytes], ...],
) -> list[tuple[str, bytes | None, AuthoringFileIdentity | None]] | None:
    prior = dict(reviewed.documents)
    target = dict(target_documents)
    observed = dict(current.documents)
    reviewed_identities = {item.path: item for item in reviewed.file_identities}
    observed_identities = {item.path: item for item in current.file_identities}
    reviewed_directories = dict(reviewed.directory_identities)
    observed_directories = dict(current.directory_identities)
    target_directories = {Path(relative).parent.as_posix() for relative in target}
    if _immutable_companion_documents(prior) != _immutable_companion_documents(target):
        return None
    if reviewed.governance_root_identity is not None and not _same_authoring_identity(
        current.governance_root_identity,
        reviewed.governance_root_identity,
    ):
        return None
    if set(observed) - (set(prior) | set(target)):
        return None
    if set(observed_directories) - (set(reviewed_directories) | target_directories):
        return None
    for relative, expected in reviewed_directories.items():
        if not _same_authoring_identity(observed_directories.get(relative), expected):
            return None
    effects: list[tuple[str, bytes | None, AuthoringFileIdentity | None]] = []
    for relative in sorted(set(prior) | set(target)):
        prior_bytes = prior.get(relative)
        target_bytes = target.get(relative)
        observed_bytes = observed.get(relative)
        reviewed_identity = reviewed_identities.get(relative)
        observed_identity = observed_identities.get(relative)
        if prior_bytes == target_bytes:
            if (
                observed_bytes != prior_bytes
                or reviewed_identity is None
                or observed_identity != reviewed_identity
            ):
                return None
            continue
        if observed_bytes == target_bytes:
            continue
        if observed_bytes != prior_bytes:
            return None
        if prior_bytes is not None and (
            reviewed_identity is None or observed_identity != reviewed_identity
        ):
            return None
        effects.append((relative, target_bytes, observed_identity))
    return effects


def _workspace_mirror_failure(error: held_fs.HeldFsError | None) -> str:
    if error is not None and error.code in {
        "DESTINATION_EXISTS",
        "IDENTITY_CHANGED",
        "MISSING",
        "UNSAFE_PATH",
    }:
        return "diverged"
    return "pending"


def mirror_authoring_workspace(
    vault_root: Path,
    *,
    reviewed: AuthoringSnapshot,
    target_documents: tuple[tuple[str, bytes], ...],
    barrier: Callable[[str, str], None] | None = None,
) -> str:
    """Mirror reviewed immutable policy bytes through held filesystem handles.

    The caller chooses the reviewed preimage and owns durable intent/recovery.
    This primitive performs no authority selection and returns only the closed
    effect status ``complete``, ``diverged``, or ``pending``.
    """

    if not isinstance(reviewed, AuthoringSnapshot):
        return "diverged"
    if not reserved_paths.owner_authorized("governance-tree"):
        raise RuntimeError("policy workspace mirror lacks governance owner authority")
    if (
        not isinstance(target_documents, tuple)
        or target_documents != tuple(sorted(target_documents))
        or len(dict(target_documents)) != len(target_documents)
        or any(
            not isinstance(relative, str)
            or not isinstance(content, bytes)
            or not _authoring_snapshot_relative_path(relative)
            for relative, content in target_documents
        )
    ):
        return "diverged"
    notify = barrier if barrier is not None else lambda _phase, _relative: None
    root = Path(vault_root)
    base = managed_join(GOVERNANCE_DIRNAME)
    reviewed_directories = dict(reviewed.directory_identities)
    with reserved_paths._identity_coordination_scope(
        root,
        descriptor_ids=("governance-tree",),
        identity_may_change=True,
    ), reserved_paths._effect_registered_or_dropped(
        # Most failures here return a status rather than raise, so the scope must drop on a return too.
        root, applies=True, drop_on_return=True
    ) as unregistered:
        current = observe_authoring_snapshot(root)
        if current is None:
            return "diverged"
        effects = _workspace_mirror_plan(current, reviewed, target_documents)
        if effects is None:
            return "diverged"
        acquired = held_fs.acquire(root)
        if not acquired.ok:
            return _workspace_mirror_failure(acquired.error)
        publications = reserved_paths._reachable_owner_publications(
            root, "governance-tree"
        )
        for relative, *_effect in effects:
            reserved_paths._note_owner_folders(root, "governance-tree", Path(base, relative))
        with acquired.require() as filesystem:
            root_result = filesystem.parent(
                base,
                create=reviewed.governance_root_identity is None,
                access="flush",
            )
            if not root_result.ok:
                return _workspace_mirror_failure(root_result.error)
            with root_result.require() as governance_root:
                if reviewed.governance_root_identity is not None and not (
                    _same_authoring_identity(
                        governance_root.identity,
                        reviewed.governance_root_identity,
                    )
                ):
                    return "diverged"
                publications[base] = governance_root.identity
                for relative, target_bytes, current_identity in effects:
                    notify("before_write", relative)
                    path = Path(relative)
                    parent_relative = Path(base, path.parent).as_posix()
                    parent_result = filesystem.parent(
                        parent_relative,
                        create=current_identity is None,
                        access="flush",
                    )
                    if not parent_result.ok:
                        return _workspace_mirror_failure(parent_result.error)
                    with parent_result.require() as parent:
                        expected_parent = reviewed_directories.get(path.parent.as_posix())
                        if expected_parent is not None and not _same_authoring_identity(
                            parent.identity,
                            expected_parent,
                        ):
                            return "diverged"
                        publications[parent_relative] = parent.identity
                        if target_bytes is None:
                            mutable = filesystem.file(parent, path.name, access="mutate")
                            if not mutable.ok:
                                return _workspace_mirror_failure(mutable.error)
                            with mutable.require() as existing:
                                if current_identity is None or (
                                    existing.identity != current_identity.identity
                                ):
                                    return "diverged"
                                observed = filesystem.read(existing)
                                if (
                                    not observed.ok
                                    or hashlib.sha256(observed.require()).hexdigest()
                                    != current_identity.sha256
                                ):
                                    return "diverged"
                                removed = filesystem.unlink(existing)
                                if not removed.ok:
                                    return _workspace_mirror_failure(removed.error)
                                unregistered.done = True
                            flushed = filesystem.flush_directory(parent)
                            if not flushed.ok:
                                return _workspace_mirror_failure(flushed.error)
                            publications.pop(f"{base}/{relative}", None)
                        else:
                            replaced = None if current_identity is None else current_identity.identity
                            published = unregistered.attempt(
                                functools.partial(
                                    held_fs.publish_bytes,
                                    filesystem,
                                    parent,
                                    path.name,
                                    target_bytes,
                                    expected_identity=replaced,
                                    expected_sha256=None if current_identity is None else current_identity.sha256,
                                ),
                                functools.partial(reserved_paths._name_holds, filesystem, parent, path.name, replaced),
                            )
                            if not published.ok:
                                return _workspace_mirror_failure(published.error)
                            flushed = filesystem.flush_directory(parent)
                            if not flushed.ok:
                                return _workspace_mirror_failure(flushed.error)
                            publications[f"{base}/{relative}"] = published.require()
                            # A policy file is a vault file: the free-text census names it too.
                            artifact_census.note_created(root, [f"{base}/{relative}"])
                        if (
                            not filesystem.validate_directory(parent).ok
                            or not filesystem.validate_directory(governance_root).ok
                        ):
                            return "diverged"
                    notify("after_write", relative)
                if not filesystem.validate_directory(governance_root).ok:
                    return "diverged"
        final = observe_authoring_snapshot(root)
        if (
            final is None
            or final.documents != target_documents
            or (
                reviewed.governance_root_identity is not None
                and not _same_authoring_identity(
                    final.governance_root_identity,
                    reviewed.governance_root_identity,
                )
            )
        ):
            return "diverged"
        for item in final.file_identities:
            publications[f"{base}/{item.path}"] = item.identity
        for relative, identity in final.directory_identities:
            publications[f"{base}/{relative}"] = identity
        reserved_paths._publish_owner_identities(
            root,
            "governance-tree",
            publications,
        )
        unregistered.done = False
    return "complete"


@dataclass(frozen=True)
class _AuthoringTreeProbe:
    root_identity: held_fs.StableIdentity | None
    documents: tuple[tuple[str, bytes], ...]
    file_identities: tuple[AuthoringFileIdentity, ...]
    directory_identities: tuple[tuple[str, held_fs.StableIdentity], ...]
    conflict_paths: tuple[str, ...]


EMPTY_POLICY = Policy(fingerprint="missing")


def _activation_store_family_probe(vault_root: Path) -> tuple[bool, bool]:
    """Return ``(present, unsafe_without_v4)`` for the activation-store family."""

    primary = store_module.sidecar_path(vault_root)
    family = tuple(Path(f"{primary}{suffix}") for suffix in ("", "-wal", "-shm", "-journal"))
    present = tuple(os.path.lexists(path) for path in family)
    if not any(present):
        return False, False
    if not present[0]:
        return True, True
    try:
        primary_stat = primary.lstat()
    except OSError:
        return True, True
    return True, not stat.S_ISREG(primary_stat.st_mode)


def canonical_compiled_bytes(policy: Policy) -> bytes:
    """Serialize one compiled policy into its immutable authority bytes.

    These bytes are deliberately derived from the already-validated dataclass
    graph rather than mutable YAML.  The active-generation reader recompiles
    the generation's stored source byte map and requires this representation
    to match byte-for-byte before returning the policy as authority.
    """

    if not isinstance(policy, Policy) or policy.empty or policy.blocked:
        raise ValueError("only a complete compiled policy has canonical authority bytes")
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    value = {
        "schema": "exomem.compiled-policy/v1",
        "fingerprint": policy.fingerprint,
        # `residual`, `serves_view` and `sensitivity` join the bytes only when set, so a policy authored before
        # the field existed keeps the authority bytes its stored digest was taken over.
        "scopes": [
            {key: value for key, value in dataclasses.asdict(scope).items()
             if key not in {"residual", "serves_view", SENSITIVITY_SELECTOR} or value}
            for _scope_id, scope in sorted(policy.scopes.items())
        ],
        "rules": [dataclasses.asdict(rule) for rule in policy.rules],
        "grants": [dataclasses.asdict(grant) for grant in policy.grants],
        "release_grants": [
            {key: value for key, value in dataclasses.asdict(grant).items()
             if key not in {"raw_protection", "field_release"} or value is not None}
            for grant in policy.release_grants
        ],
        "findings": list(policy.findings),
    }
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _load_v4_active_policy(vault_root: Path) -> Policy | store_module._InitialPolicyRead:
    """Return v4 authority, the initial legacy observation, or BLOCKED on fault."""

    from . import authorization_custody, schema_v4

    custody_configured = any(
        os.environ.get(name)
        for name in (
            authorization_custody.KEYRING_FILE_ENV,
            authorization_custody.CONTROL_FILE_ENV,
        )
    )
    activation_state_present, unsafe_legacy_state = _activation_store_family_probe(
        vault_root
    )
    if not custody_configured and not activation_state_present:
        return store_module._InitialPolicyRead()
    custody = None
    if custody_configured:
        try:
            custody = authorization_custody.load_authorization_custody(
                vault_root,
                now=int(time.time()),
            )
        except (
            authorization_custody.AuthorizationCustodyUnavailable,
            OSError,
            RuntimeError,
            ValueError,
        ):
            return _blocked(
                (
                    _finding(
                        "active_governance_unavailable",
                        ".governance.sqlite",
                        "the enrolled active governance tuple is unavailable",
                    ),
                )
            )
        if not custody.control.governance_enrolled:
            if activation_state_present or os.path.lexists(governance_root(vault_root)):
                return _blocked(
                    (
                        _finding(
                            "governance_enrollment_mismatch",
                            ".governance.sqlite",
                            "unenrolled registry state contradicts local governance state",
                        ),
                    )
                )
            return EMPTY_POLICY

    try:
        initial = store_module._initial_policy_read(vault_root)
    except (OSError, RuntimeError, sqlite3.Error):
        return _blocked(
            (
                _finding(
                    "active_governance_unavailable",
                    ".governance.sqlite",
                    "the enrolled active governance tuple is unavailable",
                ),
            )
        )
    connection = initial.connection
    if connection is None:
        if unsafe_legacy_state or (
            custody is not None and custody.control.governance_enrolled
        ):
            return _blocked(
                (
                    _finding(
                        "active_governance_unavailable",
                        ".governance.sqlite",
                        "the enrolled active governance tuple is unavailable",
                    ),
                )
            )
        return initial
    try:
        if custody is None:
            custody = authorization_custody.load_authorization_custody(
                vault_root,
                now=int(time.time()),
            )
        control = custody.control
        if (
            not control.governance_enrolled
            or control.activation_store_id is None
            or control.activation_epoch is None
            or control.activation_state_digest is None
        ):
            raise schema_v4.SchemaV4Error("external enrollment is incomplete")
        connection.execute("BEGIN")
        snapshot = schema_v4.load_active_policy(
            connection,
            expected_logical_vault_id=control.logical_vault_id,
            expected_activation_store_id=control.activation_store_id,
            expected_activation_epoch=control.activation_epoch,
            expected_activation_state_digest=control.activation_state_digest,
        )
        connection.commit()
    except (
        authorization_custody.AuthorizationCustodyUnavailable,
        schema_v4.SchemaV4Error,
        sqlite3.Error,
        OSError,
        RuntimeError,
        ValueError,
    ):
        if connection.in_transaction:
            connection.rollback()
        return _blocked(
            (
                _finding(
                    "active_governance_unavailable",
                    ".governance.sqlite",
                    "the enrolled active governance tuple is unavailable",
                ),
            )
        )
    finally:
        connection.close()

    # An enrolled workspace remains reviewable pending input.  It must still
    # be a stable, present, parseable tree, but it never selects live authority.
    prospective = compile_prospective(vault_root, {})
    if (
        prospective is None
        or prospective.snapshot.governance_root_identity is None
        or prospective.policy.blocked
    ):
        return _blocked(
            (
                _finding(
                    "governance_workspace_unavailable",
                    GOVERNANCE_DIRNAME,
                    "the enrolled governance workspace is unavailable or invalid",
                ),
            )
        )
    return snapshot.policy


def _blocked(findings: tuple[dict[str, str], ...]) -> Policy:
    """Build the cold-start fail-closed floor: a refused compile with no
    prior good policy to serve instead. `scopes`/`rules`/`grants` stay empty
    by construction — callers must branch on `.blocked` before consulting
    them, not rely on their emptiness meaning "nothing to enforce"."""
    return Policy(fingerprint=BLOCKED_FINGERPRINT, findings=findings)

_Signature = tuple[tuple[str, int, int, int, int, int], ...]
# Keyed by governance-root path, one entry per distinct vault this process has
# loaded — unbounded by design, matching `access.py`'s `_CACHE` convention:
# it grows with the number of vaults a process touches, not with file count
# or call volume, so an LRU would trade real correctness for imaginary memory
# pressure. Not a defect; revisit only if that convention itself changes.
_CACHE: dict[str, tuple[_Signature, Policy]] = {}
_LAST_GOOD: dict[str, Policy] = {}
#: Each policy that `_load_unguarded` returned, with the signature it walked, while `unproven_release_policy` decides.
_WALKED: ContextVar[list[tuple[Policy, _Signature]] | None] = ContextVar("exomem_policy_walked", default=None)


def governance_root(vault_root: Path) -> Path:
    vault_root = Path(vault_root)
    root = managed_root(vault_root) / GOVERNANCE_DIRNAME
    if kbdir.bound().layout is kbdir.Layout.ROOT:
        try:
            root.lstat()
        except FileNotFoundError:
            old = vault_root / managed_join(GOVERNANCE_DIRNAME, layout=kbdir.Layout.NESTED)
            try:
                old.lstat()
            except FileNotFoundError:
                return root
            raise OpError(
                "RELAYOUT_GOVERNANCE_UNMOVED",
                "This root vault's governance files are still under its former managed folder.",
                "With the service stopped, resume store-mode relayout --apply or undo with --revert.",
            ) from None
    return root


def forget(vault_root: Path) -> None:
    """Drop this process's compiled policy of one vault, so the next load reads it again."""
    _CACHE.pop(str(governance_root(Path(vault_root))), None)


def _finding(code: str, path: str, detail: str, *, severity: str = "error") -> dict[str, str]:
    return {"code": code, "path": path, "span": path, "severity": severity, "detail": detail}


#: Top-level `_Governance` directories that hold evidence of governed work, never policy.
# nosemgrep: ep-word-set -- These are directory names the governance writers fix in the tree layout, not a vocabulary.
_OPERATIONAL_DIRECTORIES = frozenset({"events", "deletion-tombstones", "archives"})
#: Run and episode records written by `curation` and `episode_store`. Nothing compiles them
#: as policy; only the runtime load leaves them out (see `_iter_all_files`).
_CURATION_DIRECTORY = "curation"


def _iter_all_files(root: Path, *, policy_inputs: bool = False, checkpoint: Callable[[], None] | None = None):
    """Files under `root` in path order, without operational state.

    Operational directories are pruned, never entered, so the walk costs what the
    policy documents cost. `policy_inputs` also prunes `curation`: the runtime load
    stat'ed one file per curation record on every call to prove the policy unchanged.
    The authoring gate (`has_conflict_copy`) and the authoring snapshot keep the records,
    so a conflict copy there still stops authoring and stored snapshots stay valid.
    `checkpoint` runs before each directory and each file, so a read's deadline ends the walk.
    """
    if not root.is_dir():
        return
    pruned = _OPERATIONAL_DIRECTORIES | ({_CURATION_DIRECTORY} if policy_inputs else frozenset())
    found: list[Path] = []
    for current, directories, names in os.walk(root):
        if checkpoint is not None:
            checkpoint()
        if Path(current) == root:
            directories[:] = [name for name in directories if name not in pruned]
            names = [name for name in names if name not in pruned]
        found.extend(Path(current, name) for name in names)
    for p in sorted(found):
        if checkpoint is not None:
            checkpoint()
        if p.is_file() and not _is_operational_state(root, p):
            yield p


def has_conflict_copy(vault_root: Path) -> bool:
    """Filesystem-only conflict probe for the authoring gate.

    Deliberately does NOT go through `load()`: `op_govern_memory` guarantees a
    rejected operation creates no sidecar, policy directory, receipt or marker,
    and `load()` opens the governance sidecar through the guard probe. Reading
    the directory listing keeps the gate free of that side effect.
    """
    return any(is_conflict_copy(p.name) for p in _iter_all_files(governance_root(Path(vault_root))))


def _is_operational_state(root: Path, path: Path) -> bool:
    """Receipt evidence is governed state, never a policy input or warning."""
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError:
        return False
    return _is_operational_relative(relative)


def _is_operational_relative(relative: str) -> bool:
    parts = tuple(part for part in relative.replace("\\", "/").split("/") if part)
    return bool(parts) and (
        parts[0] in _OPERATIONAL_DIRECTORIES
        or parts == (".policy-mutation.pending.json",)
    )


def _document_kind(relative: str) -> str | None:
    parts = relative.replace("\\", "/").split("/")
    if (
        len(parts) == 2
        and parts[0] in _DOCUMENT_KIND_ORDER
        and parts[1].endswith(".yaml")
        and not is_conflict_copy(parts[1])
    ):
        return parts[0]
    return None


def _document_fingerprint(documents: Mapping[str, bytes]) -> str:
    digest = hashlib.sha256()
    recognized = [
        (kind, relative, raw)
        for relative, raw in documents.items()
        if (kind := _document_kind(relative)) is not None
    ]
    for _kind, relative, raw in sorted(
        recognized, key=lambda item: (_DOCUMENT_KIND_ORDER[item[0]], item[1])
    ):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(raw)
        digest.update(b"\0")
    return digest.hexdigest()


def _path_set_digest(domain: bytes, paths: tuple[str, ...]) -> str:
    digest = hashlib.sha256(domain + b"\0")
    for path in paths:
        encoded = path.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def _clear_guard_generation(
    vault_root: Path,
    *,
    expected_pending_event_id: str | None = None,
) -> str | None:
    probe = store_module.guard_generation_probe(vault_root)
    marker_generation, marker_present, marker_event_id = _marker_probe(vault_root)
    event_ids = tuple(str(value) for value in probe.get("event_ids", ()))
    if expected_pending_event_id is None:
        if probe.get("state") != "clear" or marker_present:
            return None
    else:
        if (
            probe.get("state") != "pending"
            or event_ids != (expected_pending_event_id,)
        ):
            return None
        if marker_present and marker_event_id != expected_pending_event_id:
            return None
    generation = str(probe.get("generation", ""))
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    return _path_set_digest(
        b"exomem.governance-authoring-guard.v1",
        (str(probe.get("state")), generation, marker_generation, *event_ids),
    )


def _authoring_snapshot_barrier(_phase: str, _path: str | None = None) -> None:
    """Deterministic test seam around the three live workspace probes."""


def _probe_authoring_tree(vault_root: Path) -> _AuthoringTreeProbe | None:
    base = managed_join(GOVERNANCE_DIRNAME)
    acquired = held_fs.acquire(vault_root)
    if not acquired.ok:
        return None
    try:
        with acquired.require() as filesystem:
            root_result = filesystem.parent(base)
            if not root_result.ok:
                if root_result.error is not None and root_result.error.code == "MISSING":
                    return _AuthoringTreeProbe(None, (), (), (), ())
                return None
            with root_result.require() as root:
                records_result = filesystem.enumerate(root)
                if not records_result.ok:
                    return None
                records = tuple(
                    record
                    for record in records_result.require()
                    if not _is_operational_relative(record.relative_path)
                )
                directories = tuple(
                    (record.relative_path, record.identity)
                    for record in records
                    if record.identity.kind == "directory"
                )
                documents: list[tuple[str, bytes]] = []
                identities: list[AuthoringFileIdentity] = []
                for record in records:
                    if record.identity.kind == "directory":
                        continue
                    if record.identity.kind != "file" or record.identity.link_count != 1:
                        return None
                    relative = record.relative_path
                    path = Path(relative)
                    parent_relative = Path(base, path.parent).as_posix()
                    parent_result = filesystem.parent(parent_relative)
                    if not parent_result.ok:
                        return None
                    with parent_result.require() as parent:
                        file_result = filesystem.file(parent, path.name)
                        if not file_result.ok:
                            return None
                        with file_result.require() as file:
                            if file.identity != record.identity:
                                return None
                            raw_result = filesystem.read(file)
                            if not raw_result.ok:
                                return None
                            raw = raw_result.require()
                        if not filesystem.validate_directory(parent).ok:
                            return None
                    documents.append((relative, raw))
                    identities.append(
                        AuthoringFileIdentity(
                            path=relative,
                            identity=record.identity,
                            sha256=hashlib.sha256(raw).hexdigest(),
                        )
                    )
                if not filesystem.validate_directory(root).ok:
                    return None
                conflicts = tuple(
                    relative for relative, _raw in documents if is_conflict_copy(Path(relative).name)
                )
                return _AuthoringTreeProbe(
                    root.identity,
                    tuple(documents),
                    tuple(identities),
                    directories,
                    conflicts,
                )
    except held_fs.HeldFsError:
        return None


def _iter_policy_files(root: Path) -> list[tuple[str, Path]]:
    """`(kind, path)` for every recognized `*.yaml` under scopes/rules/grants."""
    out: list[tuple[str, Path]] = []
    for kind in _DOCUMENT_KINDS:
        sub = root / kind
        if not sub.is_dir():
            continue
        for p in sorted(sub.glob("*.yaml")):
            if p.is_file() and not is_conflict_copy(p.name):
                out.append((kind, p))
    return out


def _signature(root: Path, *, checkpoint: Callable[[], None] | None = None) -> _Signature:
    entries = []
    for p in _iter_all_files(root, policy_inputs=True, checkpoint=checkpoint):
        try:
            stat = p.stat()
        except OSError:
            continue
        entries.append(_file_stamp(p.relative_to(root).as_posix(), stat))
    return tuple(entries)


def _file_stamp(relative: str, info: os.stat_result) -> tuple[str, int, int, int, int, int]:
    return relative, info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_dev, info.st_ino


def _content_fingerprint(root: Path, files: list[tuple[str, Path]]) -> str:
    digest = hashlib.sha256()
    for _kind, path in files:
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(raw)
        digest.update(b"\0")
    return digest.hexdigest()


def _load_unguarded(vault_root: Path) -> Policy:
    """Load (or reuse the cached compile of) the vault's governance policy.

    `unproven_release_policy` also takes the signature that this load walked (`_WALKED`).
    """
    loaded, signature = _load_unguarded_walked(vault_root)
    if (walked := _WALKED.get()) is not None:
        walked.append((loaded, signature))
    return loaded


def _load_unguarded_walked(vault_root: Path) -> tuple[Policy, _Signature]:
    """`_load_unguarded`, with the signature of the policy files that it walked.

    No `_Governance/` directory, and no recognized policy files AND no
    conflicted-copy siblings, is the same case: the cached `EMPTY_POLICY`
    singleton — every downstream caller's first line is
    `if pol.empty: return <no-op>` (design D2).

    A refused compile (a conflicted-copy sibling, or a document-level error
    finding) is handled two ways depending on whether a prior good compile
    already exists for this vault:

    - If one does, it stays in effect — returned as-is with the refusal's
      findings attached ("the last good policy remains in effect", D3).
    - If none exists yet (a cold start: the very first `load()` for this
      vault already sees a conflict or an error), there is no good state to
      fall back on. That is NOT `EMPTY_POLICY` — silently resolving a
      refused cold compile to "no governance, fully open" is exactly the
      fail-open bug this distinction exists to prevent. It is the distinct
      `.blocked` fail-closed floor instead (see `_blocked`).
    """
    root = governance_root(Path(vault_root))
    key = str(root)
    if not root.is_dir():
        _CACHE.pop(key, None)
        return EMPTY_POLICY, ()

    signature = _signature(root)
    cached = _CACHE.get(key)
    if cached is not None and cached[0] == signature:
        return cached[1], signature

    files = _iter_policy_files(root)
    conflicts = [p for p in _iter_all_files(root, policy_inputs=True) if is_conflict_copy(p.name)]

    if not files and not conflicts:
        _CACHE.pop(key, None)
        return EMPTY_POLICY, signature

    if conflicts:
        conflict_findings = tuple(
            _finding(
                "conflicted_copy",
                p.relative_to(root).as_posix(),
                "a synchronisation conflict-copy sibling is present; resolve it "
                "before policy changes take effect",
            )
            for p in conflicts
        )
        if cached is not None:
            # Deliberately do not touch `_CACHE`: the last good compile stays
            # exactly as it was for the next non-conflicted load.
            return dataclasses.replace(cached[1], findings=conflict_findings), signature
        return _blocked(conflict_findings), signature

    fingerprint = _content_fingerprint(root, files)
    if cached is not None and cached[1].fingerprint == fingerprint:
        # Content unchanged (e.g. a bare touch) — keep the parsed policy, just
        # refresh the cheap signature so the next call short-circuits again.
        _CACHE[key] = (signature, cached[1])
        return cached[1], signature

    findings, scopes, rules, grants, release_grants = _compile(root, files)
    findings = [*findings, *vault_findings(Path(vault_root), scopes)]
    errors = [f for f in findings if f["severity"] == "error"]
    if errors:
        if cached is not None:
            return dataclasses.replace(cached[1], findings=tuple(findings)), signature
        return _blocked(tuple(findings)), signature

    compiled = Policy(
        fingerprint=fingerprint,
        scopes=scopes,
        rules=rules,
        grants=grants,
        release_grants=release_grants,
        findings=tuple(findings),
    )
    _CACHE[key] = (signature, compiled)
    return compiled, signature


def _marker_probe(vault_root: Path) -> tuple[str, bool, str | None]:
    marker = governance_root(vault_root) / ".policy-mutation.pending.json"
    try:
        stat_result = marker.lstat()
        if not stat.S_ISREG(stat_result.st_mode):
            return f"invalid:{stat_result.st_mode}", True, None
        raw = marker.read_bytes()
    except FileNotFoundError:
        return "absent", False, None
    except OSError as exc:
        return f"unreadable:{type(exc).__name__}", True, None
    digest = hashlib.sha256(raw).hexdigest()
    try:
        value = json.loads(raw)
        event_id = value.get("event_id") if isinstance(value, dict) else None
    except (UnicodeError, json.JSONDecodeError):
        event_id = None
    return (
        f"{stat_result.st_ino}:{stat_result.st_size}:{digest}",
        True,
        event_id if isinstance(event_id, str) else None,
    )


def _marker_generation(vault_root: Path) -> tuple[str, bool]:
    generation, present, _event_id = _marker_probe(vault_root)
    return generation, present


def _guarded_policy(vault_root: Path, code: str, detail: str) -> Policy:
    key = str(governance_root(vault_root))
    finding = _finding(code, ".policy-mutation.pending.json", detail)
    last_good = _LAST_GOOD.get(key)
    if last_good is None:
        return _blocked((finding,))
    return dataclasses.replace(last_good, findings=(*last_good.findings, finding))


#: The policy each vault answered with, for the rest of one read request.
_REQUEST_POLICIES: ContextVar[dict[str, Policy] | None] = ContextVar(
    "exomem_request_policies", default=None
)
_T = TypeVar("_T")

#: Answers the same read request decides once; see `request_snapshot_memo`.
_REQUEST_DERIVED: ContextVar[dict[tuple[Any, ...], Any] | None] = ContextVar(
    "exomem_request_policy_derived", default=None
)


def request_snapshot_memo(key: tuple[Any, ...], compute: Callable[[], _T]) -> _T:
    """`compute()` once per key inside one read request's policy snapshot, and every time outside one.

    Only a read opens the snapshot, and it decides as if served a moment earlier, so an answer
    that the key's caller and the vault's governed state decide is kept for the rest of the read.
    A write runs `outside_request_policy_snapshot` and recomputes.
    """
    memo = _REQUEST_DERIVED.get()
    if memo is None or _REQUEST_POLICIES.get() is None:
        return compute()
    if key not in memo:
        memo[key] = compute()
    return memo[key]


@contextmanager
def request_policy_snapshot() -> Iterator[None]:
    """Answer every `load` inside one read request from its first `load`.

    One read takes several release decisions, and each one used to load and
    re-validate the policy. The request decides against one policy instead,
    as if it had been served a moment earlier. Only a read may open this
    scope: a request that changes governance must see its own change.
    """
    if _REQUEST_POLICIES.get() is not None:
        yield
        return
    token = _REQUEST_POLICIES.set({})
    derived = _REQUEST_DERIVED.set({})
    try:
        yield
    finally:
        _REQUEST_DERIVED.reset(derived)
        _REQUEST_POLICIES.reset(token)


@contextmanager
def outside_request_policy_snapshot() -> Iterator[None]:
    """Run a write's decisions on live policy, even inside a read's snapshot.

    A write waits for the mutation boundary and must then decide on the policy it finds,
    not on the one a scope read before the wait. Without an open snapshot this does nothing.
    """
    token = _REQUEST_POLICIES.set(None)
    derived = _REQUEST_DERIVED.set(None)
    try:
        yield
    finally:
        _REQUEST_DERIVED.reset(derived)
        _REQUEST_POLICIES.reset(token)


def _empty_release_guard(vault_root: Path):
    """Return a clear guard, a known governance boundary, or unavailable proof."""
    from . import authorization_custody

    present, unsafe = _activation_store_family_probe(vault_root)
    if unsafe:
        return None
    root = governance_root(vault_root)
    if any(os.environ.get(name) for name in (
        authorization_custody.KEYRING_FILE_ENV, authorization_custody.CONTROL_FILE_ENV,
    )):
        if present or os.path.lexists(root):
            return False
        try:
            control = authorization_custody.load_authorization_custody(vault_root, now=int(time.time())).control
        except (authorization_custody.AuthorizationCustodyUnavailable, OSError, RuntimeError, ValueError):
            return None
        if control.governance_enrolled:
            return False
    try:
        (root / ".policy-mutation.pending.json").lstat()
    except FileNotFoundError:
        return store_module.clear_legacy_policy_guard(vault_root)
    return False


# The receipt's SQLite write lock must not depend on the size of the workspace.
_RELEASE_POLICY_ENTRY_LIMIT = 256
# Title ambiguity uses a single larger, still bounded recheck for legacy policy files at receipt admission.
_TITLE_RELEASE_POLICY_ENTRY_LIMIT = 512


def _directory_stamp(path: Path):
    status = path.lstat()
    if not stat.S_ISDIR(status.st_mode):
        return None
    return status.st_dev, status.st_ino, status.st_mtime_ns, status.st_ctime_ns


def _bounded_empty_policy_tree(root: Path) -> bool | None:
    """Prove emptiness without opening a policy file or sorting the workspace."""
    from .. import request_budget

    try:
        _directory_stamp(root)
    except FileNotFoundError:
        return True
    pruned = _OPERATIONAL_DIRECTORIES | {_CURATION_DIRECTORY}
    pending = [root]
    scanned = {}
    uncertain = False
    remaining = _RELEASE_POLICY_ENTRY_LIMIT
    while pending:
        current = pending.pop()
        stamp = _directory_stamp(current)
        if stamp is None:
            return None
        scanned[current] = stamp
        with os.scandir(current) as entries:
            for entry in entries:
                request_budget.checkpoint()
                if remaining == 0:
                    return None
                remaining -= 1
                if current == root and entry.name in pruned:
                    continue
                path = Path(entry.path)
                relative = path.relative_to(root).as_posix()
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                    continue
                if is_conflict_copy(entry.name) or _document_kind(relative) is not None:
                    if entry.is_file():
                        return False
                    uncertain = True
                elif not entry.is_file(follow_symlinks=False) or _document_kind(relative.casefold()) is not None:
                    # An unfamiliar entry cannot prove emptiness or hide a known policy input.
                    uncertain = True
    if uncertain:
        return None
    for directory, stamp in scanned.items():
        request_budget.checkpoint()
        if _directory_stamp(directory) != stamp:
            return None
    return True


def _bounded_policy_signature(root: Path, *, max_entries: int = _RELEASE_POLICY_ENTRY_LIMIT) -> _Signature | None:
    """Prove legacy policy inputs within the entry cap and the read's deadline."""
    from .. import request_budget

    try:
        _directory_stamp(root)
    except FileNotFoundError:
        return ()
    pending = [root]
    scanned = {}
    signature = []
    remaining = max_entries
    pruned = _OPERATIONAL_DIRECTORIES | {_CURATION_DIRECTORY}
    while pending:
        directory = pending.pop()
        stamp = _directory_stamp(directory)
        if stamp is None:
            return None
        scanned[directory] = stamp
        with os.scandir(directory) as entries:
            for entry in entries:
                request_budget.checkpoint()
                if remaining == 0:
                    return None
                remaining -= 1
                if directory == root and entry.name in pruned:
                    continue
                if directory == root and entry.name in _DOCUMENT_KINDS and entry.is_symlink():
                    # The policy fingerprint reads a linked document directory that this walk, like the compiler's, never
                    # enters, so the walk cannot prove it.
                    return None
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif entry.is_file() and not _is_operational_state(root, path):
                    signature.append(_file_stamp(path.relative_to(root).as_posix(), entry.stat()))
    for directory, stamp in scanned.items():
        request_budget.checkpoint()
        if _directory_stamp(directory) != stamp:
            return None
    witness = tuple(sorted(signature))
    request_budget.checkpoint()
    return witness


@contextmanager
def bounded_empty_release_policy(vault_root: Path) -> Iterator[bool | None]:
    """Pin a proved empty policy. False names known governance and None means the proof failed."""
    from .. import request_budget

    root = governance_root(vault_root)
    request_budget.checkpoint()
    try:
        before = _empty_release_guard(vault_root)
        if before is None or before is False:
            empty = before
        else:
            empty = _bounded_empty_policy_tree(root)
            if empty and _empty_release_guard(vault_root) != before:
                empty = None
    except (OSError, sqlite3.Error, store_module.UnsupportedGovernanceSchema):
        empty = None
    request_budget.checkpoint()
    if empty is not True:
        yield empty
        return
    token = _REQUEST_POLICIES.set({str(root): EMPTY_POLICY})
    derived = _REQUEST_DERIVED.set({})
    try:
        yield True
    finally:
        _REQUEST_DERIVED.reset(derived)
        _REQUEST_POLICIES.reset(token)


class SessionReleaseUnproven(Exception):
    """A delegated session whose release part no fixed value can name: a failed read of the session store, more
    active grants than a stamp holds, a stored purpose or grant that fails validation
    (`_session_release_authority`), or a vault whose stamp holds no session part, such as an enrolled vault whose
    custody names another activation (`unproven_release_policy`). Its read queues until task 4.7."""


@dataclass(frozen=True)
class UnprovenReleasePolicy:
    """The policy that a release decided under where the bounded check could not prove it (design D4).

    ``inputs`` are what the release reads again at fixed cost inside the receipt's transaction
    (`release_inputs_current`). ``walked`` is the signature that the decision's load walked, which the
    release walks again before its receipt (`release_walk_current`), or None where the policy did not
    come from the files: an exact-v4 store, the fail-closed floor, or the last good policy behind a
    pending mutation. ``inputs`` name each of those states.
    """

    vault_root: Path
    who: Any
    inputs: tuple
    walked: _Signature | None


def _followed_stamp(path: Path):
    """The stat of ``path``, following links, as a value: absence and a failed stat are values too."""
    try:
        status = path.stat()
    except FileNotFoundError:
        return "absent"
    except OSError as error:
        return f"unreadable:{error.errno}"
    return status.st_dev, status.st_ino, status.st_mtime_ns, status.st_ctime_ns


def files_stamp(vault_root: Path) -> tuple:
    """The stats of the policy files and of the folders that hold them. A file or a folder that went away and came back
    has another one, also with the same bytes. No file is read."""
    root = governance_root(vault_root)
    return tuple(_followed_stamp(root / kind) for kind in _DOCUMENT_KINDS), _signature(root)


def _release_inputs(vault_root: Path, who) -> tuple:
    """What an unproven policy's release compares at fixed cost, whatever the size of the policy."""
    root = governance_root(vault_root)
    marker = root / PENDING_MARKER
    try:
        status = marker.lstat()
        marker_stamp = status.st_ino, status.st_size, status.st_mtime_ns
    except FileNotFoundError:
        marker_stamp = "absent"
    except OSError as error:
        marker_stamp = f"unreadable:{error.errno}"
    governance = _followed_stamp(root)
    return (
        store_module.release_guard_state(vault_root),
        marker_stamp,
        # Only the folder's identity: a receipt creates its `events` folder there, and every policy input
        # below it sits in one of the three document folders or is the marker, each stamped on its own.
        governance[:2] if isinstance(governance, tuple) else governance,
        tuple(_followed_stamp(root / kind) for kind in _DOCUMENT_KINDS),
        disclosure_authority_stamp(
            vault_root, who, connection=store_module.receipt_policy_connection(vault_root), walk=False,
            marker=False, session_unproven=True,
        ),
    )


@contextmanager
def unproven_release_policy(vault_root: Path, who) -> Iterator[UnprovenReleasePolicy]:
    """Decide a read's release under the policy that `load` loads, where the bounded check cannot prove it.

    The store thread would load the same policy: the compiled policy, or the fail-closed floor for an
    unavailable custody, a pointer that does not match, an orphan marker, or a cold start without a last
    good policy. The read keeps it for the rest of its body. The fixed inputs are read before the load,
    so a change during the load shows when the release reads them again. Raises `SessionReleaseUnproven`.
    """
    vault_root = Path(vault_root)
    inputs = _release_inputs(vault_root, who)
    if who.verified_authorization_session is not None and not _holds_session_part(inputs[-1]):
        # A session's decisions record its part whatever the vault's state (`note_session_decision`), and only a stamp
        # with a session part can match them: such a release would fail its recheck on every try.
        raise SessionReleaseUnproven()
    walked: list[tuple[Policy, _Signature]] = []
    token = _WALKED.set(walked)
    try:
        with outside_request_policy_snapshot():
            decided = _load_guarded(vault_root)
    finally:
        _WALKED.reset(token)
    # Only the last load of the guard's retries can be the one that `_load_guarded` returned.
    signature = walked[-1][1] if walked and walked[-1][0] is decided else None
    policies = _REQUEST_POLICIES.set({str(governance_root(vault_root)): decided})
    derived = _REQUEST_DERIVED.set({})
    try:
        yield UnprovenReleasePolicy(vault_root, who, inputs, signature)
    finally:
        _REQUEST_DERIVED.reset(derived)
        _REQUEST_POLICIES.reset(policies)


def release_walk_current(decision: UnprovenReleasePolicy) -> bool:
    """Whether the policy files still have the signature that the decision's load walked.

    The release runs this once before its receipt and its pin, so the walk's cost never holds the
    receipt's transaction. It walks within the read's deadline and never loads the policy again.
    """
    from .. import request_budget

    if decision.walked is None:
        return True
    root = governance_root(decision.vault_root)
    return _signature(root, checkpoint=request_budget.checkpoint) == decision.walked


def release_inputs_current(decision: UnprovenReleasePolicy, session_decisions: list) -> bool:
    """Whether the decision's fixed inputs hold inside the receipt's transaction, at a cost that the size of the
    policy never changes. An in-place rewrite of a policy file after `release_walk_current` is not seen."""
    try:
        inputs = _release_inputs(decision.vault_root, decision.who)
    except SessionReleaseUnproven:
        return False
    return inputs == decision.inputs and session_decisions_current(inputs[-1], session_decisions)


def load(vault_root: Path) -> Policy:
    """Load policy behind a non-creating seqlock-style authoring guard."""
    snapshot = _REQUEST_POLICIES.get()
    if snapshot is None:
        return _load_guarded(vault_root)
    key = str(governance_root(Path(vault_root)))
    policy = snapshot.get(key)
    if policy is None:
        policy = snapshot[key] = _load_guarded(vault_root)
    return policy


#: The session part of a release stamp for a session that has expired, was revoked or was rotated. Such a session
#: never becomes active again, so the part stays fixed from then on.
SESSION_UNAVAILABLE_STAMP = "authorization-session-unavailable"

#: The session parts that a snapshot read's release decisions read, each on its own session transaction.
_SESSION_DECISIONS: ContextVar[list | None] = ContextVar("session_release_decisions", default=None)


def _session_release_authority(conn: sqlite3.Connection, session, audience: str, now: int):
    """The session part of a release stamp, read on the stamp's own transaction.

    Only the session's own state gives the fixed part. A read failure (`AuthorizationSessionUnreadable`) is transient,
    and more active grants than the stamp holds raise the same unavailable error from the grant read: a fixed part there
    would hide a grant revocation, so both stay unproven.
    """
    from . import authorization_session_authority
    from .authorization_session_lifecycle import (
        AuthorizationSessionUnavailable,
        AuthorizationSessionUnreadable,
    )

    try:
        # The session's own row alone: a purpose or grant that fails validation must not read as an ended session,
        # since a request that declares its purpose still decides with the grants.
        authorization_session_authority.require_active_session_row(conn, session, now=now)
    except AuthorizationSessionUnreadable:
        raise
    except AuthorizationSessionUnavailable:
        return SESSION_UNAVAILABLE_STAMP
    return authorization_session_authority.session_release_stamp(conn, context=session, audience=audience, now=now)


#: What `note_session_decision` records for a decision whose session part it could not read: it equals no stamp.
_UNRECORDED_SESSION_DECISION = object()


@contextmanager
def recording_session_decisions() -> Iterator[list]:
    """Collect the session part that each release decision of one read reads (`note_session_decision`).

    The read's stamps are taken before and after its decisions, so a grant added and revoked between them would
    escape a comparison of the stamps alone. `session_decisions_current` compares what the decisions read.
    """
    decided: list = []
    token = _SESSION_DECISIONS.set(decided)
    try:
        yield decided
    finally:
        _SESSION_DECISIONS.reset(token)


def note_session_decision(conn: sqlite3.Connection, session, audience: str, now: int) -> None:
    """Record the session part that a release decision reads, on the decision's own session transaction."""
    from .authorization_session_lifecycle import AuthorizationSessionUnavailable

    decided = _SESSION_DECISIONS.get()
    if decided is None:
        return
    try:
        part = _session_release_authority(conn, session, audience, now)
    except (AuthorizationSessionUnavailable, sqlite3.Error):
        # The decision's own grant read has no count cap, so it can decide where this read fails, as with one grant
        # past the stamp's cap. A part that equals no stamp withholds what it decided.
        part = _UNRECORDED_SESSION_DECISION
    if part not in decided:
        # One read decides many times with the same session part, which can hold up to `_MAX_ITEMS` grant ids.
        decided.append(part)


def session_decisions_current(stamp, decided: list) -> bool:
    """Whether every recorded decision read the session part of ``stamp``, a stamp read at the release."""
    if not decided:
        return True
    return _holds_session_part(stamp) and all(part == stamp[2] for part in decided)


def _holds_session_part(stamp) -> bool:
    # Only an enrolled vault's stamp, (control, pointer, session part), holds a session part.
    return isinstance(stamp, tuple) and len(stamp) == 3


def disclosure_authority_stamp(
    vault_root: Path, who, *, connection: sqlite3.Connection | None = None, title_release: bool = False,
    walk: bool = True, marker: bool = True, session_unproven: bool = False,
):
    """Name the active policy and session dependencies at a restricted disclosure cutoff.

    The receipt passes its own transaction so the witness never reopens a store it holds.
    Legacy receipt bootstrap can create a sidecar without changing any policy input.
    Title ambiguity uses a larger fixed entry cap for its single legacy cutoff check.
    ``walk=False`` leaves out that walk over the legacy policy files, for a recheck in the same
    receipt transaction after a walk: it keeps the pending marker, the guard and session reads.
    ``marker=False`` names the rest where a pending marker stands, for a caller that compares the
    marker itself (`release_inputs_current`). ``session_unproven`` raises `SessionReleaseUnproven`
    where the session's own read leaves its part unproven, instead of returning None.
    """
    from . import authorization_custody, schema_v4
    from .authorization_session_lifecycle import AuthorizationSessionUnavailable

    root = Path(vault_root)
    custody_configured = (os.environ.get(authorization_custody.KEYRING_FILE_ENV)
                          or os.environ.get(authorization_custody.CONTROL_FILE_ENV))
    try:
        policy_root = governance_root(root)
        try:
            (policy_root / ".policy-mutation.pending.json").lstat()
        except FileNotFoundError:
            pass
        else:
            if marker:
                return None
        now = int(time.time())
        control = (authorization_custody.load_authorization_custody(root, now=now).control
                   if custody_configured else None)

        def legacy_stamp():
            if not walk:
                # A walked stamp never holds None: it is None as a whole instead.
                return None, control
            limit = _TITLE_RELEASE_POLICY_ENTRY_LIMIT if title_release else _RELEASE_POLICY_ENTRY_LIMIT
            signature = _bounded_policy_signature(policy_root, max_entries=limit)
            return (signature, control) if signature is not None else None

        def from_connection(conn):
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version == 4:
                pointer = schema_v4.load_active_tuple_pointer(conn)
                if (control is None or not control.governance_enrolled
                        or (control.logical_vault_id, control.activation_store_id, control.activation_epoch,
                            control.activation_state_digest)
                        != (pointer.logical_vault_id, pointer.activation_store_id, pointer.activation_epoch,
                            pointer.activation_state_digest)):
                    return None
                session = who.verified_authorization_session
                try:
                    authority = _session_release_authority(
                        conn, session, who.audience_id, now,
                    ) if session is not None else None
                except AuthorizationSessionUnavailable:
                    if session_unproven:
                        raise SessionReleaseUnproven() from None
                    raise
                if title_release and authority == SESSION_UNAVAILABLE_STAMP:
                    # Title release of an ended session stays unproven, as before the fixed part existed.
                    return None
                return control, pointer, authority
            if control is not None and control.governance_enrolled:
                return None
            observed = store_module._guard_generation_observation(conn, version, require_clear=True)
            return legacy_stamp() if observed["state"] == "clear" else None

        if connection is not None:
            return from_connection(connection)
        initial = store_module._initial_policy_read(root)
        if initial.connection is not None:
            with closing(initial.connection) as conn:
                conn.execute("BEGIN")
                return from_connection(conn)
        if control is not None and control.governance_enrolled:
            return None
        if initial.observation is None or initial.observation["state"] == "clear":
            return legacy_stamp()
    except (OSError, sqlite3.Error, RuntimeError, ValueError):
        return None
    return None


def _load_guarded(vault_root: Path) -> Policy:
    vault_root = Path(vault_root)
    key = str(governance_root(vault_root))
    for _attempt in range(3):
        initial = _load_v4_active_policy(vault_root)
        if isinstance(initial, Policy):
            return initial
        before = initial.observation or {
            "state": "clear", "generation": "absent", "event_ids": ()
        }
        marker_before, marker_present = _marker_generation(vault_root)
        if before["state"] == "blocked":
            return _blocked(
                (
                    _finding(
                        "governance_sidecar_blocked",
                        ".policy-mutation.pending.json",
                        "the governance sidecar is locked, corrupt, structurally unknown, or unsupported",
                    ),
                )
            )
        if before["state"] == "pending":
            return _guarded_policy(
                vault_root,
                "governance_mutation_pending",
                "a receipted governance mutation is pending activation",
            )
        if marker_present:
            return _blocked(
                (
                    _finding(
                        "governance_orphan_marker",
                        ".policy-mutation.pending.json",
                        "a governance marker exists without a pending journal",
                    ),
                )
            )

        loaded = _load_unguarded(vault_root)
        after = store_module.guard_generation_probe(vault_root)
        marker_after, marker_after_present = _marker_generation(vault_root)
        if (
            before["state"] == after["state"] == "clear"
            and before["generation"] == after["generation"]
            and marker_before == marker_after
            and not marker_after_present
        ):
            # Retain only a compile that PRODUCED GOVERNANCE — neither the
            # empty open singleton nor the blocked floor. `_LAST_GOOD` is
            # defined as "the last policy worth falling back to", and an open
            # policy is never worth falling back to: `_guarded_policy` replaces
            # only `findings`, so retaining `EMPTY_POLICY` here would hand back
            # a policy that still fingerprints as "missing" and therefore takes
            # every caller's fully-open fast path while a mutation is pending.
            # With the cache unable to hold one, the existing `last_good is
            # None` branch already reaches `_blocked` correctly.
            if (
                not loaded.empty
                and not loaded.blocked
                and not any(
                    finding.get("severity") == "error" for finding in loaded.findings
                )
            ):
                _LAST_GOOD[key] = loaded
            return loaded
    return _blocked(
        (
            _finding(
                "governance_guard_changed",
                ".policy-mutation.pending.json",
                "governance guard generation changed during policy compilation",
            ),
        )
    )


def _compile(
    root: Path, _files: list[tuple[str, Path]]
) -> tuple[
    list[dict[str, str]],
    dict[str, Scope],
    tuple[Rule, ...],
    tuple[StandingGrant, ...],
    tuple[ReleaseGrant, ...],
]:
    documents: dict[str, bytes] = {}
    findings: list[dict[str, str]] = []
    for path in _iter_all_files(root, policy_inputs=True):
        relative = path.relative_to(root).as_posix()
        try:
            documents[relative] = path.read_bytes()
        except OSError as error:
            findings.append(_finding("read_error", relative, str(error)))
    compiled = _compile_document_bytes(documents)
    return (
        [*findings, *compiled[0]],
        compiled[1],
        compiled[2],
        compiled[3],
        compiled[4],
    )


def _compile_document_bytes(
    documents: Mapping[str, bytes],
) -> tuple[
    list[dict[str, str]],
    dict[str, Scope],
    tuple[Rule, ...],
    tuple[StandingGrant, ...],
    tuple[ReleaseGrant, ...],
]:
    findings: list[dict[str, str]] = []
    scopes: dict[str, Scope] = {}
    rules: list[Rule] = []
    grants: list[StandingGrant] = []
    release_grants: list[ReleaseGrant] = []
    rule_ids: set[str] = set()
    grant_ids: set[str] = set()
    residual_source: str | None = None
    view_sources: dict[str, str] = {}

    recognized: list[tuple[str, str, bytes]] = []
    for relative, raw in sorted(documents.items()):
        kind = _document_kind(relative)
        if kind is not None:
            recognized.append((kind, relative, raw))
            continue
        if is_conflict_copy(Path(relative).name):
            continue
        findings.append(
            _finding(
                "unknown_file",
                relative,
                "not a recognized governance document; ignored",
                severity="warning",
            )
        )

    recognized.sort(key=lambda item: (_DOCUMENT_KIND_ORDER[item[0]], item[1]))

    for kind, rel, encoded in recognized:
        try:
            raw = encoded.decode("utf-8")
        except UnicodeError as error:
            findings.append(_finding("invalid_yaml", rel, str(error)))
            continue
        try:
            data = bounded_yaml.safe_load(raw)
        except yaml.YAMLError as error:
            findings.append(_finding("invalid_yaml", rel, str(error)))
            continue
        if not isinstance(data, dict):
            findings.append(_finding("invalid_document", rel, "must be a YAML mapping"))
            continue

        if kind == "scopes":
            scope, doc_findings = _parse_scope(data, rel)
            findings.extend(doc_findings)
            if scope is not None:
                if scope.id in scopes:
                    findings.append(
                        _finding("duplicate_id", rel, f"scope id {scope.id!r} already defined")
                    )
                else:
                    scopes[scope.id] = scope
                    if scope.residual and residual_source is not None:
                        findings.append(
                            _finding(
                                "duplicate_residual",
                                rel,
                                f"a policy declares one residual scope; {residual_source} already does",
                            )
                        )
                    elif scope.residual:
                        residual_source = rel
                    if scope.serves_view is not None and scope.serves_view in view_sources:
                        findings.append(
                            _finding(
                                "duplicate_serves_view",
                                rel,
                                f"one scope serves the read view {scope.serves_view}; "
                                f"{view_sources[scope.serves_view]} already does",
                            )
                        )
                    elif scope.serves_view is not None:
                        view_sources[scope.serves_view] = rel
        elif kind == "rules":
            rule, doc_findings = _parse_rule(data, rel)
            findings.extend(doc_findings)
            if rule is not None:
                if rule.id in rule_ids:
                    findings.append(
                        _finding("duplicate_id", rel, f"rule id {rule.id!r} already defined")
                    )
                else:
                    rule_ids.add(rule.id)
                    rules.append(rule)
        else:
            grant, release_grant, doc_findings = _parse_grant(data, rel)
            findings.extend(doc_findings)
            document = grant if grant is not None else release_grant
            if document is not None:
                if document.id in grant_ids:
                    findings.append(
                        _finding("duplicate_id", rel, f"grant id {document.id!r} already defined")
                    )
                else:
                    grant_ids.add(document.id)
                    if grant is not None:
                        grants.append(grant)
                    else:
                        release_grants.append(release_grant)  # type: ignore[arg-type]

    for document in (*rules, *grants):
        for scope_id in document.scope_ids:
            if scope_id not in scopes:
                findings.append(
                    _finding(
                        "unknown_scope",
                        f"{document.source}:scope_ids",
                        f"scope id {scope_id!r} is not defined",
                    )
                )

    return findings, scopes, tuple(rules), tuple(grants), tuple(release_grants)


@functools.lru_cache(maxsize=64)
def _compile_pinned_documents(
    documents: tuple[tuple[str, bytes], ...],
) -> Policy:
    """Compile one exact immutable source map with bounded process reuse."""

    pinned = dict(documents)
    findings, scopes, rules, grants, release_grants = _compile_document_bytes(pinned)
    if any(finding["severity"] == "error" for finding in findings):
        return _blocked(tuple(findings))
    return Policy(
        fingerprint=_document_fingerprint(pinned),
        scopes=scopes,
        rules=rules,
        grants=grants,
        release_grants=release_grants,
        findings=tuple(findings),
    )


def compile_documents(documents: Mapping[str, bytes]) -> Policy:
    """Compile only the supplied immutable workspace bytes."""

    pinned: dict[str, bytes] = {}
    for relative, raw in documents.items():
        if not isinstance(relative, str) or not isinstance(raw, bytes):
            raise TypeError("policy documents must map relative string paths to bytes")
        pinned[relative.replace("\\", "/")] = raw
    return _compile_pinned_documents(tuple(sorted(pinned.items())))


def protective_scope_documents(compiled: Policy, scope_ids: frozenset[str]) -> dict[str, dict]:
    """Preserve membership selectors without exporting source policy authority."""
    if compiled.blocked or not scope_ids or not scope_ids <= compiled.scopes.keys():
        raise ValueError("protective scopes are unavailable")
    documents = {}
    for scope_id in sorted(scope_ids):
        scope = compiled.scopes[scope_id]
        document: dict[str, Any] = {"governance_version": GOVERNANCE_VERSION, "id": scope_id}
        if scope.residual:
            # A residual scope has no selector, so its pinned document is only its marker.
            document["residual"] = True
        elif scope.sensitivity:
            # The pinned selector must stand alone, as in an authored class scope.
            document[SENSITIVITY_SELECTOR] = sorted(set(scope.sensitivity))
        else:
            document.update({field: sorted(set(getattr(scope, field))) for field in _SCOPE_SELECTOR_FIELDS
                             if field != SENSITIVITY_SELECTOR})
            document["exclude"] = {field: sorted(set(getattr(scope, f"exclude_{field}")))
                                   for field in _SCOPE_SELECTOR_FIELDS if field in _SCOPE_EXCLUDE_ALLOWED_FIELDS}
        documents[scope_id] = document
    return documents


def compile_protective_scopes(documents: object) -> Policy:
    """Validate portable selectors with the ordinary canonical policy compiler."""
    if not isinstance(documents, dict) or not documents:
        raise ValueError("protective scopes are unavailable")
    if any(not is_valid_document_id(scope_id) for scope_id in documents):
        raise ValueError("protective scope identity is invalid")
    compiled = compile_documents({
        f"scopes/{scope_id}.yaml": json.dumps(document, allow_nan=False).encode("utf-8")
        for scope_id, document in documents.items()
    })
    if protective_scope_documents(compiled, frozenset(documents)) != documents:
        raise ValueError("protective scope selectors are not canonical")
    return compiled


def compile_prospective(
    vault_root: Path,
    documents: dict[str, str | None],
    *,
    _expected_pending_event_id: str | None = None,
    _replace_document_set: bool = False,
) -> ProspectiveCompile | None:
    """Compile an exact target after a stable no-follow workspace acquisition.

    Ordinary authoring proposals overlay reviewed edits onto the captured workspace.
    Internal semantic operations may instead supply the complete immutable target;
    their target must not inherit unrelated pending workspace YAML.
    """

    vault_root = Path(vault_root)
    guard_before = _clear_guard_generation(
        vault_root,
        expected_pending_event_id=_expected_pending_event_id,
    )
    if guard_before is None:
        return None
    before = _probe_authoring_tree(vault_root)
    if before is None:
        return None

    _authoring_snapshot_barrier("after_before")
    read = _probe_authoring_tree(vault_root)
    if read is None:
        return None

    _authoring_snapshot_barrier("after_read")
    after = _probe_authoring_tree(vault_root)
    guard_after = _clear_guard_generation(
        vault_root,
        expected_pending_event_id=_expected_pending_event_id,
    )
    if (
        after is None
        or before.conflict_paths
        or read.conflict_paths
        or after.conflict_paths
        or guard_after is None
        or guard_before != guard_after
        or before != read
        or read != after
    ):
        return None

    current_documents = dict(read.documents)
    # Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
    snapshot = AuthoringSnapshot(
        documents=read.documents,
        source_fingerprint=_document_fingerprint(current_documents),
        conflict_set_digest=_path_set_digest(
            b"exomem.governance-conflict-set.v1", read.conflict_paths
        ),
        guard_generation=guard_before,
        file_identities=read.file_identities,
        directory_identities=read.directory_identities,
        governance_root_identity=read.root_identity,
    )
    target_documents = {} if _replace_document_set else dict(current_documents)
    for relative, content in documents.items():
        normalized = relative.replace("\\", "/")
        if content is None:
            target_documents.pop(normalized, None)
        else:
            target_documents[normalized] = content.encode("utf-8")
    target = tuple(sorted(target_documents.items()))
    return ProspectiveCompile(
        snapshot=snapshot,
        target_documents=target,
        policy=_with_vault_findings(vault_root, compile_documents(target_documents)),
    )


def _with_vault_findings(vault_root: Path, compiled: Policy) -> Policy:
    """`compiled` with the findings its vault gives it; an error among them refuses it."""
    if compiled.empty or compiled.blocked:
        return compiled
    extra = vault_findings(Path(vault_root), compiled.scopes)
    if not extra:
        return compiled
    findings = (*compiled.findings, *extra)
    if any(finding["severity"] == "error" for finding in findings):
        return _blocked(findings)
    return dataclasses.replace(compiled, findings=findings)


def _check_common(
    data: dict[Any, Any], rel: str, allowed: frozenset[str]
) -> tuple[list[dict[str, str]], str | None]:
    findings: list[dict[str, str]] = []
    _check_mapping_keys(
        data,
        allowed,
        rel,
        findings,
        separator=":",
        noun="field",
    )
    version = data.get("governance_version")
    if version != GOVERNANCE_VERSION:
        findings.append(
            _finding(
                "invalid_version",
                f"{rel}:governance_version",
                f"must be {GOVERNANCE_VERSION}, got {version!r}",
            )
        )
    raw_id = data.get("id")
    doc_id: str | None = None
    if not is_valid_document_id(raw_id):
        findings.append(
            _finding("invalid_id", f"{rel}:id", "id must be a 26-character Crockford-base32 ULID")
        )
    else:
        doc_id = raw_id
    return findings, doc_id


def _as_str_tuple(
    value: Any, rel: str, field_name: str, findings: list[dict[str, str]]
) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        findings.append(
            _finding("invalid_field", f"{rel}:{field_name}", f"{field_name} must be a list of strings")
        )
        return ()
    return tuple(value)


def _project_names(
    value: Any, rel: str, field_name: str, findings: list[dict[str, str]]
) -> tuple[str, ...]:
    """A scope's project names, read as a page's are: a restriction naming ` harbour ` still selects it."""
    names = _as_str_tuple(value, rel, field_name, findings)
    return tuple(project_membership.project_name(name) for name in names)


def _valid_constraint(value: object) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or len(text) > _CONSTRAINT_MAX_CHARS or "\n" in text or "\r" in text:
        return False
    folded = text.casefold()
    forbidden = ("[[", "]]", ".md", "\\", *(f"{scheme}://" for scheme in context_refs.SCHEMES))
    # A constraint must not carry a path under the managed root.
    return not any(marker in folded for marker in forbidden) and managed_join("").casefold() not in folded


def _valid_relative_path(value: object) -> bool:
    if not isinstance(value, str) or not value.strip() or "\\" in value:
        return False
    path = Path(value)
    return not path.is_absolute() and all(part not in {"", ".", ".."} for part in path.parts)


def _valid_release_time(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _reject_reserved_audience(
    value: str | None,
    rel: str,
    field_name: str,
    findings: list[dict[str, str]],
) -> str | None:
    """Keep authored policy out of the process-reserved NUL namespace."""
    if value is not None and "\x00" in value:
        findings.append(
            _finding(
                "invalid_field",
                f"{rel}:{field_name}",
                f"{field_name} must not contain NUL; the NUL prefix is reserved",
            )
        )
        return None
    return value


def _sensitivity_keys(data: dict[str, Any], rel: str, findings: list[dict[str, str]]) -> tuple[str, ...]:
    """A scope's class keys in registry token form; the selector stands alone in its scope.

    Whether each key is registered and whether the vault is in store mode is checked against the
    vault in `vault_findings`, because this compile reads only document bytes.
    """
    from ..vocabulary.registry import token

    keys = _as_str_tuple(data.get(SENSITIVITY_SELECTOR), rel, SENSITIVITY_SELECTOR, findings)
    if not keys:
        return ()
    others = [field for field in _SCOPE_SELECTOR_FIELDS if field != SENSITIVITY_SELECTOR and field in data]
    if others or data.get("exclude"):
        findings.append(_finding(
            "invalid_field", f"{rel}:{SENSITIVITY_SELECTOR}",
            "a sensitivity scope selects by class alone; remove "
            f"{', '.join([*others, *(['exclude'] if data.get('exclude') else [])])}"))
    return tuple(dict.fromkeys(token(key) for key in keys))


def vault_findings(vault_root: Path, scopes: Mapping[str, Scope]) -> list[dict[str, str]]:
    """The findings a scope earns from the vault it governs: the store and the class registry.

    A `sensitivity` scope reads stored lineage, which only a store-mode vault keeps, and names
    registry keys. A `classes` selector that names a sensitivity class reads detector classes, which
    is rarely what the author meant, so it warns.
    """
    class_scopes = [scope for scope in scopes.values() if scope.sensitivity]
    detector_scopes = [scope for scope in scopes.values() if scope.classes]
    if not class_scopes and not detector_scopes:
        return []
    from .. import sensitivity_classes
    from ..vault_store import mode
    from ..vocabulary.registry import RegistryError, token

    findings: list[dict[str, str]] = []
    try:
        held = sensitivity_classes.policy_keys(vault_root)
    except RegistryError:
        return [_finding("sensitivity_registry_unavailable", SENSITIVITY_SELECTOR,
                         "the class registry is unavailable for compiling this policy",
                         severity="error" if class_scopes else "warning")]
    try:
        in_store = mode.store_mode_for_reads(vault_root)
    except Exception:  # noqa: BLE001 - an unreadable mode refuses nothing here: the kernel withholds unproven items
        in_store = True
    if class_scopes and not in_store:
        findings.extend(_finding(
            "invalid_field", f"{scope.source}:{SENSITIVITY_SELECTOR}",
            "a sensitivity scope needs a vault in store mode, which keeps the classes each page "
            "inherits; migrate the vault into the store first") for scope in class_scopes)
    for scope in class_scopes:
        unknown = [key for key in scope.sensitivity if key not in held]
        if unknown:
            findings.append(_finding(
                "invalid_field", f"{scope.source}:{SENSITIVITY_SELECTOR}",
                f"{', '.join(unknown)} is not a registered sensitivity class; the registered classes are "
                f"{', '.join(held)}"))
    for scope in detector_scopes:
        named = [value for value in scope.classes if token(value) in held]
        if named:
            findings.append(_finding(
                "SCOPE_CLASSES_NAMES_SENSITIVITY", f"{scope.source}:classes",
                f"{', '.join(named)} is a sensitivity class; `classes` selects detector classes, so "
                "select it with `sensitivity` instead", severity="warning"))
    return findings


def _parse_scope(data: dict[str, Any], rel: str) -> tuple[Scope | None, list[dict[str, str]]]:
    findings, doc_id = _check_common(data, rel, _SCOPE_ALLOWED_FIELDS)

    exclude = data.get("exclude") or {}
    if not isinstance(exclude, dict):
        findings.append(_finding("invalid_field", f"{rel}:exclude", "exclude must be a mapping"))
        exclude = {}
    else:
        _check_mapping_keys(
            exclude,
            _SCOPE_EXCLUDE_ALLOWED_FIELDS,
            f"{rel}:exclude",
            findings,
            separator=".",
            noun="exclude field",
        )

    name = data.get("name")
    if name is not None and not isinstance(name, str):
        findings.append(_finding("invalid_field", f"{rel}:name", "name must be a string"))
        name = None

    constraint = data.get("constraint")
    if constraint is not None and not _valid_constraint(constraint):
        findings.append(
            _finding(
                "invalid_constraint",
                f"{rel}:constraint",
                "constraint must be a single provenance-free string of at most 500 characters",
            )
        )
        constraint = None

    # Presence-checked rather than `.get() is not None`: `default_deny:` with
    # the value forgotten parses as YAML null, and for a confidentiality
    # control the permissive reading of a typo is the whole failure mode this
    # field exists to close. Any non-boolean is an ERROR, which refuses the
    # compile — the scope is never quietly left open.
    default_deny = False
    if "default_deny" in data:
        raw_default_deny = data["default_deny"]
        if isinstance(raw_default_deny, bool):
            default_deny = raw_default_deny
        else:
            findings.append(
                _finding(
                    "invalid_field",
                    f"{rel}:default_deny",
                    "default_deny must be a boolean",
                )
            )

    # Presence-checked for the reason `default_deny` is: a mistyped marker must
    # refuse the compile, never leave the scope reading as an ordinary one.
    residual = False
    if "residual" in data:
        if data["residual"] is True:
            residual = True
            selectors = [field for field in (*_SCOPE_SELECTOR_FIELDS, "exclude") if field in data]
            if selectors:
                findings.append(
                    _finding(
                        "invalid_field",
                        f"{rel}:residual",
                        "a residual scope selects what no other scope selects; "
                        f"remove {', '.join(selectors)}",
                    )
                )
        elif data["residual"] is not False:
            findings.append(
                _finding("invalid_field", f"{rel}:residual", "residual must be a boolean")
            )

    serves_view = None
    if "serves_view" in data:
        from .read_view import SERVED

        if isinstance(data["serves_view"], str) and data["serves_view"] in SERVED:
            serves_view = data["serves_view"]
        else:
            # Presence-checked for the reason `default_deny` is: a mistyped kind must refuse the compile.
            findings.append(
                _finding(
                    "invalid_field",
                    f"{rel}:serves_view",
                    f"serves_view must name a read view this release serves: {', '.join(SERVED)}",
                )
            )

    if doc_id is None:
        return None, findings

    scope = Scope(
        id=doc_id,
        source=rel,
        name=name,
        constraint=constraint,
        default_deny=default_deny,
        residual=residual,
        serves_view=serves_view,
        paths=_as_str_tuple(data.get("paths"), rel, "paths", findings),
        projects=_project_names(data.get("projects"), rel, "projects", findings),
        tags=_as_str_tuple(data.get("tags"), rel, "tags", findings),
        types=_as_str_tuple(data.get("types"), rel, "types", findings),
        classes=_as_str_tuple(data.get("classes"), rel, "classes", findings),
        refs=_as_str_tuple(data.get("refs"), rel, "refs", findings),
        sensitivity=_sensitivity_keys(data, rel, findings),
        exclude_paths=_as_str_tuple(exclude.get("paths"), rel, "exclude.paths", findings),
        exclude_projects=_project_names(exclude.get("projects"), rel, "exclude.projects", findings),
        exclude_tags=_as_str_tuple(exclude.get("tags"), rel, "exclude.tags", findings),
        exclude_types=_as_str_tuple(exclude.get("types"), rel, "exclude.types", findings),
        exclude_classes=_as_str_tuple(exclude.get("classes"), rel, "exclude.classes", findings),
        exclude_refs=_as_str_tuple(exclude.get("refs"), rel, "exclude.refs", findings),
    )
    # Authoring foot-gun, reported rather than guessed at. A binary carries no
    # frontmatter, so `tags`/`types`/`classes`/`projects` cannot select one —
    # only `paths` and `refs` can. A scope built purely from frontmatter
    # selectors therefore withholds the tagged `.md` while `board-call.mp4`
    # beside it stays at full disclosure, which is a surprise in a control that
    # fails closed everywhere else.
    #
    # A WARNING, not an error: the semantics are deliberately unchanged.
    # Inferring membership for an item we cannot read would be guessing, and
    # refusing the compile would break working policies. The author is the one
    # who knows whether media is in scope, so tell them.
    if not scope.paths and not scope.refs and (
        scope.projects or scope.tags or scope.types or scope.classes
    ):
        findings.append(
            _finding(
                "SCOPE_CANNOT_SELECT_MEDIA",
                rel,
                "this scope cannot select non-markdown items; add a `paths` "
                "selector to cover media",
                severity="warning",
            )
        )
    return scope, findings


def _parse_rule(data: dict[str, Any], rel: str) -> tuple[Rule | None, list[dict[str, str]]]:
    findings, doc_id = _check_common(data, rel, _RULE_ALLOWED_FIELDS)

    scope_ids = _as_str_tuple(data.get("scope_ids"), rel, "scope_ids", findings)
    if not scope_ids:
        findings.append(
            _finding("missing_field", f"{rel}:scope_ids", "scope_ids must be a non-empty list of strings")
        )

    audience = data.get("audience")
    if not isinstance(audience, str) or not audience.strip():
        findings.append(_finding("missing_field", f"{rel}:audience", "audience is required"))
        audience = None
    audience = _reject_reserved_audience(audience, rel, "audience", findings)

    ceiling = data.get("ceiling")
    if (
        not isinstance(ceiling, int)
        or isinstance(ceiling, bool)
        or not (DISCLOSURE_MIN <= ceiling <= DISCLOSURE_MAX)
    ):
        findings.append(
            _finding(
                "invalid_ceiling",
                f"{rel}:ceiling",
                f"ceiling must be an integer between {DISCLOSURE_MIN} and {DISCLOSURE_MAX}",
            )
        )
        ceiling = None

    purpose = data.get("purpose")
    if purpose is not None and not isinstance(purpose, str):
        findings.append(_finding("invalid_field", f"{rel}:purpose", "purpose must be a string"))
        purpose = None

    purpose_condition = data.get("purpose_condition", "matches")
    if (
        type(purpose_condition) is not str
        or purpose_condition not in _PURPOSE_CONDITIONS
    ):
        findings.append(
            _finding(
                "invalid_field",
                f"{rel}:purpose_condition",
                f"must be one of {sorted(_PURPOSE_CONDITIONS)}",
            )
        )
        purpose_condition = "matches"

    kind = data.get("kind", "standing")
    if type(kind) is not str or kind not in _RULE_KINDS:
        findings.append(_finding("invalid_field", f"{rel}:kind", f"must be one of {sorted(_RULE_KINDS)}"))
        kind = "standing"

    options = data.get("options", {})
    if not isinstance(options, dict):
        findings.append(_finding("invalid_field", f"{rel}:options", "options must be a mapping"))
        options = {}
    else:
        _check_option_keys(options, _RULE_OPTION_FIELDS, rel, findings)
        for key in _RULE_OPTION_STRING_FIELDS:
            if key in options and not _valid_constraint(options[key]):
                findings.append(
                    _finding(
                        "invalid_field",
                        f"{rel}:options.{key}",
                        f"{key} must be a bounded provenance-free string",
                    )
                )
        if "suspended" in options and not isinstance(options["suspended"], bool):
            findings.append(
                _finding(
                    "invalid_field",
                    f"{rel}:options.suspended",
                    "suspended must be a boolean",
                )
            )

    if doc_id is None or not scope_ids or audience is None or ceiling is None:
        return None, findings

    rule = Rule(
        id=doc_id,
        source=rel,
        scope_ids=scope_ids,
        audience=audience,
        ceiling=ceiling,
        purpose=purpose,
        purpose_condition=purpose_condition,
        kind=kind,
        options=dict(options),
    )
    return rule, findings


def _parse_grant(
    data: dict[str, Any], rel: str
) -> tuple[StandingGrant | None, ReleaseGrant | None, list[dict[str, str]]]:
    kind = data.get("kind", "standing")
    if kind == "collection-fields":
        release, findings = _parse_field_release_grant(data, rel)
        return None, release, findings
    if kind == "raw-artifact":
        release, findings = _parse_raw_release_grant(data, rel)
        return None, release, findings
    if kind == "release":
        release, findings = _parse_release_grant(data, rel)
        return None, release, findings
    findings, doc_id = _check_common(data, rel, _STANDING_GRANT_ALLOWED_FIELDS)
    if kind != "standing":
        findings.append(
            _finding(
                "invalid_field",
                f"{rel}:kind",
                "grant kind must be 'standing' or 'release'",
            )
        )

    scope_ids = _as_str_tuple(data.get("scope_ids"), rel, "scope_ids", findings)
    if not scope_ids:
        findings.append(
            _finding("missing_field", f"{rel}:scope_ids", "scope_ids must be a non-empty list of strings")
        )

    audience = data.get("audience")
    if not isinstance(audience, str) or not audience.strip():
        findings.append(_finding("missing_field", f"{rel}:audience", "audience is required"))
        audience = None
    audience = _reject_reserved_audience(audience, rel, "audience", findings)

    ceiling = data.get("ceiling")
    if (
        not isinstance(ceiling, int)
        or isinstance(ceiling, bool)
        or not (DISCLOSURE_MIN <= ceiling <= DISCLOSURE_MAX)
    ):
        findings.append(
            _finding(
                "invalid_ceiling",
                f"{rel}:ceiling",
                f"ceiling must be an integer between {DISCLOSURE_MIN} and {DISCLOSURE_MAX}",
            )
        )
        ceiling = None

    if doc_id is None or not scope_ids or audience is None or ceiling is None:
        return None, None, findings

    grant = StandingGrant(
        id=doc_id, source=rel, scope_ids=scope_ids, audience=audience, ceiling=ceiling
    )
    return grant, None, findings


def _parse_field_release_grant(data: dict[str, Any], rel: str):
    # Fixed S1 field-release wire keys; these are authority bindings, not scope selectors.
    allowed = frozenset({"governance_version", "id", "kind", "path", "ref", "content_hash",
                         "to_audience", "released_at", "why", "field_release"})
    findings, doc_id = _check_common(data, rel, allowed)
    spec = data.get("field_release")
    valid = (isinstance(spec, dict)
             and set(spec) == {"version", "store_id", "collection_id", "classification_basis", "paths",
                               "surface", "issuer_family", "purpose", "release_version"}
             and type(spec.get("version")) is int and spec["version"] == 1
             and type(spec.get("release_version")) is int and spec["release_version"] > 0
             and all(isinstance(spec.get(key), str) and 0 < len(spec[key]) <= 512
                     for key in ("store_id", "collection_id", "surface", "issuer_family"))
             and isinstance(spec.get("classification_basis"), str)
             and _SHA256_RE.fullmatch(spec["classification_basis"]) is not None
             and data.get("content_hash") == spec["classification_basis"]
             and isinstance(spec.get("paths"), list) and 0 < len(spec["paths"]) <= 64
             and all(isinstance(path, dict) and set(path) == {"path", "subtree"}
                     and isinstance(path["path"], str) and 0 < len(path["path"]) <= 512
                     and all(path["path"].split(".")) and type(path["subtree"]) is bool for path in spec["paths"])
             and (spec.get("purpose") is None or isinstance(spec.get("purpose"), str) and bool(spec["purpose"])))
    audience = (_reject_reserved_audience(data["to_audience"], rel, "to_audience", findings)
                if isinstance(data.get("to_audience"), str) else None)
    if (not valid or doc_id is None or audience is None or not _valid_relative_path(data.get("path"))
            or not all(isinstance(data.get(key), str) and data[key].strip() for key in ("ref", "to_audience", "released_at", "why"))
            or not _valid_release_time(data["released_at"])):
        findings.append(_finding("invalid_field", rel, "collection-fields release requires an exact version-1 binding"))
        return None, findings
    return ReleaseGrant(id=doc_id, source=rel, path=data["path"], ref=data["ref"], content_hash=data["content_hash"],
                        to_audience=audience, released_at=data["released_at"], why=data["why"],
                        bridge_scope="", bridge_of=(), strip_provenance=(), field_release=dict(spec)), findings


def _parse_raw_release_grant(data: dict[str, Any], rel: str):
    allowed = frozenset({"governance_version", "id", "kind", "path", "ref", "content_hash",
                         "to_audience", "released_at", "why", "raw_protection"})
    findings, doc_id = _check_common(data, rel, allowed)
    spec = data.get("raw_protection")
    valid = (
        isinstance(spec, dict)
        and set(spec) == {"version", "artifact_sha256", "revision", "surface", "issuer_family",
                          "purpose", "includes_location"}
        and type(spec.get("version")) is int and spec["version"] == 1
        and spec.get("includes_location") is True
        and isinstance(spec.get("artifact_sha256"), str)
        and _SHA256_RE.fullmatch(spec["artifact_sha256"]) is not None
        and isinstance(spec.get("revision"), str)
        and re.fullmatch(r"[0-9a-f]{32}", spec["revision"]) is not None
        and all(isinstance(spec.get(key), str) and 0 < len(spec[key]) <= 512
                for key in ("surface", "issuer_family"))
        and (spec.get("purpose") is None or isinstance(spec.get("purpose"), str) and bool(spec["purpose"]))
        and _valid_relative_path(data.get("path"))
        and isinstance(data.get("ref"), str) and memory_refs.parse_memory_ref(data["ref"]) is not None
        and isinstance(data.get("content_hash"), str) and _SHA256_RE.fullmatch(data["content_hash"]) is not None
        and all(isinstance(data.get(key), str) and bool(data[key].strip())
                for key in ("to_audience", "released_at", "why"))
        and _valid_release_time(data["released_at"])
    )
    audience = _reject_reserved_audience(data.get("to_audience"), rel, "to_audience", findings)
    if not valid or doc_id is None or audience is None:
        findings.append(_finding("invalid_field", rel, "raw-artifact release requires an exact version-1 binding"))
        return None, findings
    return ReleaseGrant(
        id=doc_id, source=rel, path=data["path"], ref=data["ref"], content_hash=data["content_hash"],
        to_audience=audience, released_at=data["released_at"], why=data["why"],
        bridge_scope="", bridge_of=(), strip_provenance=(), raw_protection=dict(spec),
    ), findings


def _parse_release_grant(
    data: dict[str, Any], rel: str
) -> tuple[ReleaseGrant | None, list[dict[str, str]]]:
    findings, doc_id = _check_common(data, rel, _RELEASE_GRANT_ALLOWED_FIELDS)

    def required_text(name: str) -> str | None:
        value = data.get(name)
        if not isinstance(value, str) or not value.strip():
            findings.append(_finding("missing_field", f"{rel}:{name}", f"{name} is required"))
            return None
        return value.strip()

    path = required_text("path")
    if path is not None and not _valid_relative_path(path):
        findings.append(_finding("invalid_field", f"{rel}:path", "path must be canonical and vault-relative"))
        path = None

    ref = required_text("ref")
    if ref is not None and memory_refs.parse_memory_ref(ref) is None:
        findings.append(_finding("invalid_field", f"{rel}:ref", "ref must be a stable memory reference"))
        ref = None

    content_hash = required_text("content_hash")
    if content_hash is not None and _SHA256_RE.fullmatch(content_hash) is None:
        findings.append(_finding("invalid_field", f"{rel}:content_hash", "content_hash must be lowercase SHA-256"))
        content_hash = None

    to_audience = _reject_reserved_audience(
        required_text("to_audience"), rel, "to_audience", findings
    )
    released_at = required_text("released_at")
    if released_at is not None and not _valid_release_time(released_at):
        findings.append(_finding("invalid_field", f"{rel}:released_at", "released_at must be an ISO-8601 timestamp"))
        released_at = None
    why = required_text("why")
    bridge_scope = required_text("bridge_scope")
    if bridge_scope is not None and re.fullmatch(r"[a-z][a-z0-9-]{0,63}", bridge_scope) is None:
        findings.append(_finding("invalid_field", f"{rel}:bridge_scope", "bridge_scope must be a lowercase slug"))
        bridge_scope = None

    raw_dependencies = data.get("bridge_of")
    dependencies: list[ReleaseDependency] = []
    if not isinstance(raw_dependencies, list) or not raw_dependencies:
        findings.append(_finding("missing_field", f"{rel}:bridge_of", "bridge_of must be a non-empty list"))
    else:
        seen_refs: set[str] = set()
        for index, raw in enumerate(raw_dependencies):
            location = f"{rel}:bridge_of[{index}]"
            if not isinstance(raw, dict):
                findings.append(_finding("invalid_field", location, "dependency must be a mapping"))
                continue
            _check_mapping_keys(
                raw,
                _RELEASE_DEPENDENCY_FIELDS,
                location,
                findings,
                separator=".",
                noun="dependency field",
            )
            dep_ref = raw.get("ref")
            dep_path = raw.get("path")
            dep_hash = raw.get("content_hash")
            dep_signature = raw.get("restriction_signature")
            valid = True
            if not isinstance(dep_ref, str) or memory_refs.parse_memory_ref(dep_ref) is None:
                findings.append(_finding("invalid_field", f"{location}.ref", "dependency ref must be stable"))
                valid = False
            if not _valid_relative_path(dep_path):
                findings.append(_finding("invalid_field", f"{location}.path", "dependency path must be canonical"))
                valid = False
            if not isinstance(dep_hash, str) or _SHA256_RE.fullmatch(dep_hash) is None:
                findings.append(_finding("invalid_field", f"{location}.content_hash", "dependency hash must be lowercase SHA-256"))
                valid = False
            if not isinstance(dep_signature, str) or _SHA256_RE.fullmatch(dep_signature) is None:
                findings.append(_finding("invalid_field", f"{location}.restriction_signature", "restriction signature must be lowercase SHA-256"))
                valid = False
            if isinstance(dep_ref, str) and dep_ref in seen_refs:
                findings.append(_finding("duplicate_reference", f"{location}.ref", "dependency refs must be unique"))
                valid = False
            if valid:
                seen_refs.add(dep_ref)
                dependencies.append(
                    ReleaseDependency(
                        ref=dep_ref,
                        path=str(dep_path),
                        content_hash=str(dep_hash),
                        restriction_signature=str(dep_signature),
                    )
                )

    options = data.get("options")
    strip: tuple[str, ...] = ()
    if not isinstance(options, dict):
        findings.append(_finding("missing_field", f"{rel}:options", "options must be a mapping"))
    else:
        _check_option_keys(options, _RELEASE_OPTIONS_FIELDS, rel, findings)
        values = options.get("strip_provenance")
        if not isinstance(values, list) or not values or not all(isinstance(item, str) and item.strip() for item in values):
            findings.append(_finding("missing_field", f"{rel}:options.strip_provenance", "strip_provenance must be a non-empty list of refs or paths"))
        else:
            strip = tuple(dict.fromkeys(item.strip() for item in values))
            identities = {item for dep in dependencies for item in (dep.ref, dep.path)}
            if any(
                item not in identities
                or (
                    memory_refs.parse_memory_ref(item) is None
                    and not _valid_relative_path(item)
                )
                for item in strip
            ):
                findings.append(_finding("invalid_field", f"{rel}:options.strip_provenance", "strip targets must name approved dependencies"))
            for dep in dependencies:
                if dep.ref not in strip and dep.path not in strip:
                    findings.append(_finding("missing_field", f"{rel}:options.strip_provenance", "every dependency needs a strip target"))

    required = (
        doc_id,
        path,
        ref,
        content_hash,
        to_audience,
        released_at,
        why,
        bridge_scope,
    )
    if any(value is None for value in required) or not dependencies or not strip:
        return None, findings
    return (
        ReleaseGrant(
            id=str(doc_id),
            source=rel,
            path=str(path),
            ref=str(ref),
            content_hash=str(content_hash),
            to_audience=str(to_audience),
            released_at=str(released_at),
            why=str(why),
            bridge_scope=str(bridge_scope),
            bridge_of=tuple(sorted(dependencies, key=lambda item: (item.ref, item.path))),
            strip_provenance=strip,
        ),
        findings,
    )
