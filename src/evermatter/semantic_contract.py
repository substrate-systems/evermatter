"""Pure semantic page-state evaluation over an immutable corpus snapshot."""

from __future__ import annotations

import bisect
import contextvars
import functools
import hashlib
import json
import logging
import operator
import os
import re
import sqlite3
import stat
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Container, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from dataclasses import fields as dataclass_fields
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

from . import (
    access,
    activation,
    activation_manifest,
    call_spans,
    capabilities,
    context_refs,
    find_corpus,
    foreground_priority,
    freshness,
    kind_move,
    life_dates,
    lifecycle_statuses,
    memory_refs,
    memory_schema,
    metrics,
    note_types,
    obsidian_links,
    page_fields,
    project_membership,
    relation_endpoints,
    relation_options,
    relation_registry,
    request_budget,
    semantic_authoring,
    semantic_language_registry,
    semantic_units,
    unicode_forms,
    vault,
    vault_skills,
)
from . import find as find_module
from .cli_ops import OpError, relation_review_stable_id_remediation
from .kbdir import (
    Layout,
    is_in_managed_root,
    managed_join,
    managed_split_parts,
    managed_splitter,
    managed_state,
    outside_managed_root,
)
from .memory_refs import normalize_id, read_identity
from .semantic_units import SemanticUnitDocument, SourceSpan
from .structure_promotion import BREADTH_SLUG_SUFFIXES, BREADTH_TAGS
from .vocabulary import instances
from .vocabulary import registry as vocabulary_registry

if TYPE_CHECKING:
    from .layout import Managed

_REVIEW_KINDS = frozenset({"reviewed_none", "bootstrap"})
_DISPOSITION_KINDS = frozenset(
    {"qualifying_relation", "reviewed_none", "bootstrap", "missing", "stale"}
)
_TARGET_STATUSES = frozenset({"resolved", "unresolved", "ambiguous"})
# Origins that can carry a connectivity signal, chosen to mirror
# `audit._check_relation_debt` exactly: it clears a page on authored relation rows
# or body wikilinks, and ignores `sources:`.
#
# `frontmatter` is deliberately absent. Provenance is a vertical edge to raw
# material; it says nothing about how this conclusion relates to other
# conclusions, and every adoption-compiled note has it by construction — so
# counting it would make the gate a no-op for exactly the bulk-import case that
# most needs review, and would make the gate more permissive than the audit.
_CONNECTIVITY_ORIGINS = frozenset(
    {
        "markdown_relation",
        "semantic_relation",
        "semantic_block",
        "wikilink",
    }
)
_MAX_WIKILINK_FACTS_PER_PAGE = 32
_CREATE_LIKE = frozenset({"create", "replacement", "adoption_compile", "tier2_create"})
# Bulk operations the generic-relation barrier skips: a batch import authors edges in numbers
# that no caller can answer one by one, and its reviewer already decides each page as a whole.
BARRIER_EXEMPT_OPERATIONS = frozenset({"adoption_compile"})
_GRANDFATHERED_OPERATIONS = frozenset(
    {"edit", "move", "observe", "recover", "tier2_overwrite", "tier2_append"}
)
_SEMANTIC_UNIT_EXEMPT_PARTS = frozenset(
    {"sources", "evidence", "_trash", "trash", "_schema", "templates", "data"}
)
_WIKILINK_RE = re.compile(r"\[\[([^\]\n]+)\]\]")

log = logging.getLogger(__name__)
_REVIEW_FINGERPRINT_UNSET = object()
# Trash is exempt, non-canonical content per the semantic-authoring contract
# (mirrors `_SEMANTIC_UNIT_EXEMPT_PARTS`'s "_trash"/"trash" pair): a deleted
# page's frontmatter must never be able to block a live governed write. Prune
# it at the KB root so it is never census input at all, rather than adding a
# tolerate-unparseable-pages path — that stays fail-closed for every
# CANONICAL directory, which is where an unreadable/malformed page is still
# a real signal worth refusing to vouch for (#545).
_IDENTITY_CENSUS_RESERVED_KB_DIRS = frozenset({".graph-commit-receipts", "_trash", "trash"})


def _prune_identity_census_directory(kb: Path, directory: Path, name: str) -> bool:
    """Whether an entry is runtime state rather than canonical Markdown."""
    return _prune_identity_census_name(name, at_kb_root=directory == kb)


def _prune_identity_census_name(name: str, *, at_kb_root: bool) -> bool:
    """``_prune_identity_census_directory`` for an entry of the managed root folder itself, or of
    a folder below it."""
    if vault.is_scan_skipped_runtime_name(name):
        return True
    if not at_kb_root:
        return False
    # In a `root` vault the managed root's own listing also holds the entries that sit outside it.
    if outside_managed_root(name) or name in _IDENTITY_CENSUS_RESERVED_KB_DIRS:
        return True
    if name.startswith(".graph-reset-"):
        return vault.is_graph_reset_runtime_dir_name(name)
    if name.startswith(".graph-rebuild-"):
        return vault.is_graph_rebuild_runtime_file_name(name)
    if name.startswith(".lexical.sqlite.rebuild-"):
        return vault.is_lexical_rebuild_runtime_file_name(name)
    return False


def _reference_only_directory_names() -> tuple[str, ...]:
    """Reserved managed root directories that the census prunes but the reference scan reads.

    `trash/` is the one such name today: the identity census never admits a
    page there, while `vault.in_excluded_scan_dir` keeps it, so the memory
    reference scan and sidecar still read its pages. Pages there own references
    but take no part in identity uniqueness, so the census keeps them in a table
    that only reference resolution reads.
    """
    return tuple(
        sorted(
            name
            for name in _IDENTITY_CENSUS_RESERVED_KB_DIRS
            if not vault.in_excluded_scan_dir(managed_join(name))
        )
    )


def _is_reference_only_path(rel_path: str) -> bool:
    """Whether a vault-relative path lies under a reference-only directory."""
    segments = PurePosixPath(rel_path).parts
    below = managed_split_parts(segments)
    return below is not None and len(below) > 1 and below[0] in _reference_only_directory_names()


def _reference_only_entries(root: Path) -> tuple[StableIdentityEntry, ...]:
    """Every owner under a reference-only directory, read as the reference scan reads it.

    In store mode the store holds those pages, and its bytes are what the delta reconciliation
    reads; their files are projections that may trail it.
    """
    kb = vault.kb_root(root)
    entries: list[StableIdentityEntry] = []
    if _store_census_owns(root) is not None:
        from .vault_store import read

        with read.snapshot(root) as view:
            for name in _reference_only_directory_names():
                rels = [meta.path for meta in view.pages(managed_join(f"{name}/"))]
                for start in range(0, len(rels), read.KEYS_PER_QUERY):
                    chunk = rels[start : start + read.KEYS_PER_QUERY]
                    bodies = view.bodies(chunk)
                    for rel in chunk:
                        owner = memory_refs.reference_owner_from_bytes(root, rel, bodies.get(rel))
                        if owner is not None:
                            entries.append(StableIdentityEntry(rel, owner))
        return tuple(entries)
    for name in _reference_only_directory_names():
        directory = kb / name
        # `rglob` does not descend a linked directory below the root, so the scan
        # never reads a linked `trash/`; the table must not read it either.
        if directory.is_symlink():
            continue
        try:
            owners = memory_refs.scan_reference_owners(root, directory)
        except OSError:
            # A deleted page's folder must never block a live write, and a
            # listing that fails mid-walk is a race the watcher's next patch heals.
            continue
        entries.extend(StableIdentityEntry(path, exomem_id) for path, exomem_id in owners)
    return tuple(entries)


def _canonical_hash(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def review_content_fingerprint(page_identity: str, source: str) -> str:
    """Return the portable review fingerprint shared by model and coordinator."""
    normalized = source.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    return _canonical_hash(
        {
            "schema_version": 1,
            "page_identity": page_identity,
            "normalized_source_hash": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
        }
    )


def _stable_value_key(value: Any) -> tuple[str, str, str]:
    value_type = type(value)
    return (value_type.__module__, value_type.__qualname__, repr(value))


def _freeze(value: Any) -> Any:
    if type(value) is str:
        return value
    if isinstance(value, Mapping):
        # `_stable_value_key` orders keys of one type by their `repr`.
        order = repr if all(type(key) is str for key in value) else _stable_value_key
        return MappingProxyType({key: _freeze(value[key]) for key in sorted(value, key=order)})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(child) for child in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze(child) for child in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(child) for key, child in value.items()}
    if isinstance(value, (tuple, list)):
        return [_thaw(child) for child in value]
    if isinstance(value, frozenset):
        return [_thaw(child) for child in sorted(value, key=_stable_value_key)]
    return value


def _mapping_of_tuples(
    values: Mapping[str, Iterable[Any]],
) -> Mapping[str, tuple[Any, ...]]:
    return MappingProxyType({key: tuple(values[key]) for key in sorted(values)})


def _frozen_buckets(
    values: Mapping[str, Iterable[Any]],
) -> Mapping[str, tuple[Any, ...]]:
    """A read-only copy that keeps the given key order; resolver lookups only call `get`, so keys need no sort."""
    return MappingProxyType({key: tuple(bucket) for key, bucket in values.items()})


@dataclass(frozen=True, slots=True)
class SemanticPageState:
    path: str
    identity_kind: str
    identity: str
    source_hash: str
    # `source_hash` without the id line: what the activation baseline records and compares.
    baseline_hash: str
    language_registry_hash: str
    relation_registry_hash: str
    review_fingerprint: str | None
    frontmatter: Mapping[Any, Any]
    page_type: str | None
    projects: tuple[str, ...]
    status: str | None
    title: str
    document: SemanticUnitDocument
    eligible_governed: bool
    eligible_compiled: bool
    # Valid *target* of a connectivity signal. Wider than `eligible_governed`
    # (admits append-only Sources) and deliberately tracked separately, because
    # `eligible_governed_paths` gates the empty-corpus bootstrap disposition.
    connectable_target: bool = False
    # A live collection manifest: a target only for a relation whose object endpoints name collections.
    # Kept apart from `connectable_target`, so a prose link to a collection still connects nothing.
    collection_target: bool = False
    # Compiled eligibility under the owner's note types, without the lifecycle
    # class: the source of the activation census.
    structurally_compiled: bool = False
    # Placement (path, access tier, tags) is neutral parsed structure, shared by
    # every caller. Enrichment adds the caller's note types and lifecycle class.
    structurally_placed: bool = False
    structurally_placed_connectable: bool = False
    status_class: str | None = None
    status_unregistered: bool = False
    status_dependency: tuple[str, str] | None = None
    # The page needs a lifecycle class that this caller's basis cannot supply.
    # Its eligibility reads False; a decision that depends on it must refuse.
    status_unavailable: bool = False
    # The caller's note-type basis. Enrichment sets it; a parsed state without
    # one resolves its route and type against the shipped pack only.
    type_basis: note_types.Basis | None = field(default=None, compare=False, repr=False)
    # (target, line) for each deduped body wikilink not already on a typed
    # relation row. Retained so fact derivation never re-reads the file.
    body_wikilinks: tuple[tuple[str, int], ...] = ()
    body: str = field(default="", repr=False)
    # Candidates are derived from the body and path. Corpus states can discard
    # them without changing equality at the write boundary.
    candidates: semantic_units.SemanticUnitCandidates | None = field(default=None, repr=False, compare=False)
    # Keep only the heading forms when the resident corpus drops its parser candidates.
    heading_forms: frozenset[str] = field(default_factory=frozenset, repr=False)
    audit_occurrence_keys: frozenset[str] | None = field(default=None, repr=False, compare=False)
    definitions: instances.PageDefinitions | None = field(default=None, repr=False)
    # An explicit operation witness retains staged definitions in an unarmed corpus.
    definitions_explicit: bool = False
    definitions_unavailable: bool = False
    neutral_document: SemanticUnitDocument | None = field(default=None, repr=False)
    # None means that an older state did not retain carrier coverage.
    prose_carriers: Mapping[str, Any] | None = field(default=None, repr=False)
    # Where the body starts in the newline-normalized source; embed offsets add it to unit positions.
    source_body_start: int | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "frontmatter", _freeze(dict(self.frontmatter)))
        object.__setattr__(self, "projects", tuple(sorted(set(self.projects))))
        object.__setattr__(
            self, "body_wikilinks", tuple(tuple(item) for item in self.body_wikilinks)
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "identity_kind": self.identity_kind,
            "identity": self.identity,
            "source_hash": self.source_hash,
            "review_fingerprint": self.review_fingerprint,
            "frontmatter": _thaw(self.frontmatter),
            "page_type": self.page_type,
            "projects": list(self.projects),
            "status": self.status,
            "title": self.title,
            "semantic_units": [unit.to_dict() for unit in self.document.units],
            "canonical_section_present": self.document.canonical_section_present,
            "canonical_bullet_count": self.document.canonical_bullet_count,
            "eligible_governed": self.eligible_governed,
            "eligible_compiled": self.eligible_compiled,
            "connectable_target": self.connectable_target,
        }


def _is_plain_page_path(path: object) -> bool:
    """Whether `path` is a safe vault-relative Markdown path as text already, which the path checks give back as it is.

    False only means that the caller's full check decides.
    """
    if type(path) is not str or not path.endswith(".md") or "\\" in path or ":" in path:
        return False
    parts = path.split("/")
    return not (parts[-1].startswith(".") or "" in parts or "." in parts or ".." in parts)


_Row = TypeVar("_Row")
#: The order of a census's entries, and of a corpus's `relation_facts` with each bucket of `outbound` and `inbound`.
_BY_PATH, _BY_IDENTITY = operator.attrgetter("path"), operator.attrgetter("identity")


def _position(rows: Sequence[_Row], value: str, key: Callable[[_Row], str]) -> int | None:
    """Where the row with this key stands in `rows`, which are in the order of `key`, or None."""
    at = bisect.bisect_left(rows, value, key=key)
    return at if at < len(rows) and key(rows[at]) == value else None


def _moved_rows(
    rows: Sequence[_Row], gone: Iterable[int], arriving: Iterable[_Row], key: Callable[[_Row], str]
) -> tuple[_Row, ...]:
    """`rows`, in the order of `key`, without those at the positions `gone` and with `arriving`.

    It reads only the rows that move and copies the others in runs, once each however many move.
    """
    kept: list[_Row] = []
    start = 0
    for at in sorted(gone):
        kept += rows[start:at]
        start = at + 1
    kept += rows[start:]
    moved: list[_Row] = []
    start = 0
    for row in sorted(arriving, key=key):
        at = bisect.bisect_left(kept, key(row), lo=start, key=key)
        moved += kept[start:at]
        moved.append(row)
        start = at
    moved += kept[start:]
    return tuple(moved)


@dataclass(frozen=True, slots=True)
class StableIdentityEntry:
    path: str
    page_identity: str | None

    def __post_init__(self) -> None:
        plain = _is_plain_page_path(self.path)
        path = self.path if plain else PurePosixPath(str(self.path).replace("\\", "/")).as_posix()
        if not plain and (
            not path
            or path.startswith("/")
            or any(part in {"", ".", ".."} for part in PurePosixPath(path).parts)
            or PurePosixPath(path).suffix.casefold() != ".md"
        ):
            raise ValueError("stable identity path must be safe vault-relative POSIX")
        identity = self.page_identity
        if identity is not None and (
            type(identity) is not str or normalize_id(identity) != identity
        ):
            raise ValueError("stable page identity must be a canonical UUID")
        object.__setattr__(self, "path", path)


@dataclass(frozen=True, slots=True)
class StableIdentityCensus:
    entries: tuple[StableIdentityEntry, ...]
    # Owners under the reference-only directories (`trash/`): they resolve a
    # reference exactly as the scan does, and take no part in identity
    # uniqueness, canonical refs or `entries`.
    reference_only_entries: tuple[StableIdentityEntry, ...] = ()
    paths_by_identity: Mapping[str, tuple[str, ...]] = field(init=False)
    _reference_paths: frozenset[str] = field(init=False, repr=False, compare=False)
    # Every reference path holding each identity, duplicates included, with the
    # reference-only owners: the projection a reference read answers from
    # without walking the vault.
    _reference_owners: Mapping[str, tuple[str, ...]] = field(
        init=False, repr=False, compare=False
    )
    _canonical_refs_by_path: Mapping[str, str | None] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        entries = tuple(
            sorted(
                tuple(self.entries),
                key=lambda item: (item.path, item.page_identity or ""),
            )
        )
        reference_only = tuple(
            sorted(
                tuple(self.reference_only_entries),
                key=lambda item: (item.path, item.page_identity or ""),
            )
        )
        paths = [entry.path for entry in (*entries, *reference_only)]
        if len(paths) != len(set(paths)):
            raise ValueError("stable identity census contains a duplicate path")
        grouped: dict[str, list[str]] = {}
        for entry in entries:
            if entry.page_identity is not None:
                grouped.setdefault(entry.page_identity, []).append(entry.path)
        reference_entries = tuple(
            entry for entry in entries if not vault.in_excluded_scan_dir(entry.path)
        )
        reference_owners: dict[str, list[str]] = {}
        for entry in reference_entries:
            if entry.page_identity is not None:
                reference_owners.setdefault(entry.page_identity, []).append(entry.path)
        canonical_refs = {
            entry.path: (
                memory_refs.memory_ref(entry.page_identity)
                if entry.page_identity is not None
                and len(reference_owners[entry.page_identity]) == 1
                else None
            )
            for entry in reference_entries
        }
        resolving_owners = {
            identity: list(owners) for identity, owners in reference_owners.items()
        }
        for entry in reference_only:
            if entry.page_identity is not None:
                resolving_owners.setdefault(entry.page_identity, []).append(entry.path)
        self._hold(
            entries=entries,
            reference_only_entries=reference_only,
            paths_by_identity={identity: tuple(sorted(values)) for identity, values in grouped.items()},
            _reference_paths=frozenset(entry.path for entry in reference_entries),
            _reference_owners={
                identity: tuple(sorted(owners)) for identity, owners in resolving_owners.items()
            },
            _canonical_refs_by_path=canonical_refs,
        )

    def _hold(self, **values: Any) -> None:
        """Set every field. The full build and `moved` both end here, so neither can leave one out."""
        for name in (item.name for item in dataclass_fields(self)):
            value = values.pop(name)
            object.__setattr__(self, name, MappingProxyType(value) if type(value) is dict else value)
        if values:
            raise TypeError(f"not a field of the census: {sorted(values)}")

    def moved(self, changes: Mapping[str, StableIdentityEntry | None]) -> StableIdentityCensus:
        """This census once each path in `changes` holds its entry, or is gone where it is None.

        It equals the full build over the same entries, and derives again only the identities that these paths
        held or hold. That reaches the other pages with such an identity: a page has a canonical reference only
        while no second page shares its identity. Each map is a copy, since other threads read this census.
        """
        arriving = {entry.path: entry for entry in changes.values() if entry is not None}
        gone = {*changes, *arriving}
        leaving: dict[str, StableIdentityEntry] = {}
        moved_tables = []
        for table, apart in ((self.entries, False), (self.reference_only_entries, True)):
            held = {at for path in gone if (at := _position(table, path, _BY_PATH)) is not None}
            leaving |= {table[at].path: table[at] for at in held}
            coming = [entry for path, entry in arriving.items() if _is_reference_only_path(path) is apart]
            moved_tables.append(_moved_rows(table, held, coming, _BY_PATH) if held or coming else table)
        if leaving == arriving:
            return self

        # The paths that each identity gains: as a page, and as an owner that a reference resolves to.
        pages: dict[str, list[str]] = {}
        owners: dict[str, list[str]] = {}
        read_by_scan: set[str] = set()
        for path, entry in arriving.items():
            apart = _is_reference_only_path(path)
            scanned = not apart and not vault.in_excluded_scan_dir(path)
            if scanned:
                read_by_scan.add(path)
            if entry.page_identity is not None:
                if not apart:
                    pages.setdefault(entry.page_identity, []).append(path)
                if apart or scanned:
                    owners.setdefault(entry.page_identity, []).append(path)

        came_or_went = (gone & self._reference_paths) ^ read_by_scan
        paths_by_identity = self.paths_by_identity.copy()
        reference_owners = self._reference_owners.copy()
        canonical_refs = self._canonical_refs_by_path.copy()
        for path in gone:
            canonical_refs.pop(path, None)
        canonical_refs.update(dict.fromkeys(read_by_scan))
        for identity in {entry.page_identity for entry in (*leaving.values(), *arriving.values())} - {None}:
            for held, gained in ((paths_by_identity, pages), (reference_owners, owners)):
                kept = [path for path in held.get(identity, ()) if path not in gone]
                if holders := sorted([*kept, *gained.get(identity, ())]):
                    held[identity] = tuple(holders)
                else:
                    held.pop(identity, None)
            sharing = [path for path in paths_by_identity.get(identity, ()) if path in canonical_refs]
            canonical_refs.update(
                dict.fromkeys(sharing, memory_refs.memory_ref(identity) if len(sharing) == 1 else None)
            )
        census = object.__new__(StableIdentityCensus)
        census._hold(
            entries=moved_tables[0],
            reference_only_entries=moved_tables[1],
            paths_by_identity=paths_by_identity,
            _reference_paths=self._reference_paths ^ came_or_went if came_or_went else self._reference_paths,
            _reference_owners=reference_owners,
            _canonical_refs_by_path=canonical_refs,
        )
        return census

    def with_page(
        self, page: SemanticPageState, *, casefold_paths: bool = False
    ) -> StableIdentityCensus:
        """Replace the entry `page` owns, returning a new census.

        `casefold_paths` is set when the vault lives on a case-insensitive
        filesystem: the census records the real on-disk casing while a caller
        may address the same physical file differently, so dropping only the
        byte-equal entry would manufacture a phantom second owner in memory.
        """
        return self.with_pages({page.path: page}, casefold_paths=casefold_paths)

    def with_pages(
        self,
        pages: Mapping[str, SemanticPageState | None],
        *,
        casefold_paths: bool = False,
    ) -> StableIdentityCensus:
        """`with_page` for each page in `pages` at once, dropping the entry where it is None."""
        changes: dict[str, StableIdentityEntry | None] = dict.fromkeys(pages)
        if casefold_paths:
            # One file may stand here under another spelling, which leaves with it.
            folded = {path.casefold() for path in pages}
            changes.update(
                (entry.path, None) for entry in (*self.entries, *self.reference_only_entries)
                if entry.path.casefold() in folded
            )
        for page in pages.values():
            if page is not None:
                changes[page.path] = StableIdentityEntry(
                    page.path, page.identity if page.identity_kind == "exomem_id" else None
                )
        return self.moved(changes)

    @classmethod
    def from_states(
        cls,
        states: Iterable[SemanticPageState],
    ) -> StableIdentityCensus:
        """Derive stable UUID ownership from already-built page states."""
        entries: list[StableIdentityEntry] = []
        for state in states:
            entries.append(StableIdentityEntry(state.path, read_identity(state.frontmatter).id))
        return cls(tuple(entries))

    def as_dict(self) -> dict[str, Any]:
        return {
            "entry_count": len(self.entries),
            "identity_count": len(self.paths_by_identity),
            "entries": [
                {"path": entry.path, "page_identity": entry.page_identity} for entry in self.entries
            ],
            "paths_by_identity": {
                identity: list(paths) for identity, paths in sorted(self.paths_by_identity.items())
            },
        }


def identity_owners_match(
    owners: tuple[str, ...] | None,
    page_path: str,
    *,
    folds: bool,
) -> bool:
    """True when `page_path` is the sole corpus owner recorded in the census.

    `folds` is the vault's case-insensitivity: with it set, an owner that
    differs from `page_path` only in casing is the SAME physical file, so it
    must not read as a second owner. With it clear this is byte-for-byte the
    exact-tuple comparison it replaces — genuine case-variant files on a
    case-sensitive filesystem stay distinct and still block.
    """
    if owners == (page_path,):
        return True
    if not folds or not owners:
        return False
    return {owner.casefold() for owner in owners} == {page_path.casefold()}


@dataclass(frozen=True, slots=True)
class RelationReviewState:
    kind: str
    page_identity: str
    content_fingerprint: str
    reason: str | None = None
    reference: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in _REVIEW_KINDS:
            raise ValueError(f"relation review kind must be one of {sorted(_REVIEW_KINDS)}")
        if not str(self.page_identity or "").strip():
            raise ValueError("relation review page_identity must be nonempty")
        if not str(self.content_fingerprint or "").strip():
            raise ValueError("relation review content_fingerprint must be nonempty")
        for label, value in (("reason", self.reason), ("reference", self.reference)):
            if value is not None and not str(value).strip():
                raise ValueError(f"relation review {label} must be nonempty when supplied")

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "page_identity": self.page_identity,
            "content_fingerprint": self.content_fingerprint,
            "reason": self.reason,
            "reference": self.reference,
        }


@dataclass(frozen=True, slots=True)
class RelationFact:
    identity: str
    logical_source_path: str
    logical_target_path: str
    raw_target: str
    resolved_target_path: str | None
    target_anchor: str | None
    target_alias: str | None
    authored_path: str
    authored_line: int | None
    authored_anchor: str | None
    authored_projects: tuple[str, ...]
    authored_page_type: str | None
    source_kind: str
    target_page_type: str | None
    raw_relation: str
    canonical_relation: str | None
    family: str | None
    registry_status: str
    origin: str
    authored: bool
    reviewer_accepted: bool
    target_status: str
    registry_instance: str = "core"
    logical_source_ref: str | None = None
    logical_target_ref: str | None = None
    target_unit_status: str | None = None
    target_unit_fingerprint: str | None = None
    target_kind: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "authored_projects", tuple(sorted(set(self.authored_projects))))
        if self.target_status not in _TARGET_STATUSES:
            raise ValueError(f"unsupported target status: {self.target_status}")

    def as_dict(self) -> dict[str, Any]:
        return {
            "identity": self.identity,
            "logical_source_path": self.logical_source_path,
            "logical_target_path": self.logical_target_path,
            "raw_target": self.raw_target,
            "resolved_target_path": self.resolved_target_path,
            "target_anchor": self.target_anchor,
            "target_alias": self.target_alias,
            "authored_path": self.authored_path,
            "authored_line": self.authored_line,
            "authored_anchor": self.authored_anchor,
            "authored_projects": list(self.authored_projects),
            "authored_page_type": self.authored_page_type,
            "source_kind": self.source_kind,
            "target_page_type": self.target_page_type,
            "raw_relation": self.raw_relation,
            "canonical_relation": self.canonical_relation,
            "family": self.family,
            "registry_status": self.registry_status,
            "origin": self.origin,
            "authored": self.authored,
            "reviewer_accepted": self.reviewer_accepted,
            "target_status": self.target_status,
            "registry_instance": self.registry_instance,
            "logical_source_ref": self.logical_source_ref,
            "logical_target_ref": self.logical_target_ref,
            "target_unit_status": self.target_unit_status,
            "target_unit_fingerprint": self.target_unit_fingerprint,
            "target_kind": self.target_kind,
        }


@dataclass(frozen=True, slots=True)
class RelationQualification:
    qualifies: bool
    reasons: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {"qualifies": self.qualifies, "reasons": list(self.reasons)}


@dataclass(frozen=True, slots=True)
class RejectedRelationFact:
    fact: RelationFact
    reasons: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {"fact": self.fact.as_dict(), "reasons": list(self.reasons)}


@dataclass(frozen=True, slots=True)
class RelationDisposition:
    kind: str
    satisfied: bool
    current: bool
    qualifying_directions: tuple[str, ...] = ()
    qualifying_facts: tuple[RelationFact, ...] = ()
    rejected_facts: tuple[RejectedRelationFact, ...] = ()
    actions: tuple[str, ...] = ()
    # Which lane satisfied a `qualifying_relation`: a deliberate typed epistemic
    # edge, or the weaker outbound connectivity signal. Carried as a field rather
    # than a new `kind` on purpose — `relation_review._commit_plan` dispatches on
    # `kind` through an if/elif chain whose terminal else raises, so an unknown
    # satisfied kind would fail every commit it newly applied to.
    qualifying_signal: str = "typed"
    # Reason and reference recorded with a reviewed-none or bootstrap decision.
    # Already persisted and already loaded during evaluation; previously dropped
    # before reaching any caller-visible surface.
    review_reason: str | None = None
    review_reference: str | None = None
    # True when a reviewed-none decision stays in force although the page's bytes
    # moved on: the decision binds the page's identity until an edit of the page
    # removes its last connection, so an edit that leaves the page unconnected does
    # not ask for it again. A disconnection made by another page's edit or outside
    # the server does not lapse it.
    review_renewed: bool = False

    def __post_init__(self) -> None:
        if self.kind not in _DISPOSITION_KINDS:
            raise ValueError(f"unsupported relation disposition: {self.kind}")
        object.__setattr__(self, "qualifying_directions", tuple(self.qualifying_directions))
        object.__setattr__(self, "qualifying_facts", tuple(self.qualifying_facts))
        object.__setattr__(self, "rejected_facts", tuple(self.rejected_facts))
        object.__setattr__(self, "actions", tuple(self.actions))

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "satisfied": self.satisfied,
            "current": self.current,
            "qualifying_directions": list(self.qualifying_directions),
            "qualifying_facts": [fact.as_dict() for fact in self.qualifying_facts],
            "rejected_facts": [item.as_dict() for item in self.rejected_facts],
            "actions": list(self.actions),
            "qualifying_signal": self.qualifying_signal,
            "review_reason": self.review_reason,
            "review_reference": self.review_reference,
            "review_renewed": self.review_renewed,
        }


@dataclass(frozen=True, slots=True)
class ContractFinding:
    code: str
    severity: str
    path: str
    span: SourceSpan | None
    detail: str
    remediation: str
    governed_element_identity: tuple[str, ...]
    resolved_rule: tuple[str, str, str]
    contracts: tuple[str, ...] = ()
    provenance: tuple[tuple[str, str, str, str], ...] = ()
    #: The relation keys that settle the finding, best first, for an agent reply to list; most findings have none.
    #: It stays off `as_dict`: a finding list shares a byte budget, and each copy of the names would cost rows.
    options: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "governed_element_identity",
            tuple(self.governed_element_identity),
        )
        object.__setattr__(self, "resolved_rule", tuple(self.resolved_rule))
        object.__setattr__(self, "contracts", tuple(self.contracts))
        object.__setattr__(
            self,
            "provenance",
            tuple(tuple(item) for item in self.provenance),
        )

    @property
    def key(self) -> tuple[str, tuple[str, ...], tuple[str, str, str]]:
        return (self.code, self.governed_element_identity, self.resolved_rule)

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "path": self.path,
            "span": self.span.to_dict() if self.span is not None else None,
            "detail": self.detail,
            "remediation": self.remediation,
            "governed_element_identity": list(self.governed_element_identity),
            "resolved_rule": list(self.resolved_rule),
            "contracts": list(self.contracts),
            "provenance": [
                {
                    "contract": contract,
                    "path": path,
                    "raw_element": raw_element,
                    "scope": scope,
                }
                for contract, path, raw_element, scope in self.provenance
            ],
        }


# Bounded advisory category feedback. Public statuses are exactly these four;
# ordinary canonical/core categories produce no entry and are never rewritten.
_CATEGORY_FEEDBACK_LIMIT = 8
_CATEGORY_FEEDBACK_STATUSES = MappingProxyType(
    {
        "alias": "alias",
        "deprecated": "deprecated",
        "scope_violation": "scope_violation",
        "unregistered": "open",
    }
)


@dataclass(frozen=True, slots=True)
class CategoryFeedback:
    """One deterministic advisory entry for an authored semantic-unit category."""

    unit_ref: str | None
    authored: str
    normalized: str
    canonical: str
    status: str
    replacement: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "unit_ref": self.unit_ref,
            "authored": self.authored,
            "normalized": self.normalized,
            "canonical": self.canonical,
            "status": self.status,
            "replacement": self.replacement,
        }


def _derive_category_feedback(
    page: SemanticPageState,
    language_registry: semantic_language_registry.SemanticLanguageRegistry | None,
) -> tuple[tuple[CategoryFeedback, ...], int]:
    """Resolve every authored category of every unit once with exact page-scoped resolution.

    Uses the same attached-project + page-type resolution the parser applied, so
    MCP/REST/CLI serialized results inherit byte-equivalent data. Rich units that
    default their category to the governed kind carry no authored category and
    therefore never produce an entry.
    """
    if language_registry is None:
        return (), 0
    view = semantic_language_registry.for_attached_projects(language_registry, page.projects)
    entries: list[CategoryFeedback] = []
    for unit in page.document.units:
        if unit.form == "rich" and "category" not in unit.metadata:
            continue
        for authored, normalized in unit.categories:
            resolution = view.resolve_category(authored, page_type=page.page_type)
            public_status = _CATEGORY_FEEDBACK_STATUSES.get(resolution.status)
            if public_status is None:
                continue
            canonical = (
                resolution.definition.key
                if resolution.definition is not None
                else (resolution.resolved or normalized)
            )
            entries.append(
                CategoryFeedback(
                    unit_ref=unit.unit_ref,
                    authored=authored,
                    normalized=normalized,
                    canonical=canonical,
                    status=public_status,
                    replacement=resolution.replacement,
                )
            )
    retained = tuple(entries[:_CATEGORY_FEEDBACK_LIMIT])
    return retained, len(entries) - len(retained)


@dataclass(frozen=True, slots=True)
class SemanticContractResult:
    mode: str
    operation: str
    findings: tuple[ContractFinding, ...]
    errors: tuple[ContractFinding, ...]
    warnings: tuple[ContractFinding, ...]
    blocking_findings: tuple[ContractFinding, ...]
    should_block: bool
    semantic_unit_count: int
    kind_counts: tuple[tuple[str, int], ...]
    category_counts: tuple[tuple[str, int], ...]
    relation_disposition: RelationDisposition | None
    actions: tuple[str, ...]
    compact_unit_count: int = 0
    rich_unit_count: int = 0
    category_feedback: tuple[CategoryFeedback, ...] = ()
    category_feedback_omitted: int = 0

    def __post_init__(self) -> None:
        for name in (
            "findings",
            "errors",
            "warnings",
            "blocking_findings",
            "kind_counts",
            "category_counts",
            "actions",
            "category_feedback",
        ):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "operation": self.operation,
            "findings": [finding.as_dict() for finding in self.findings],
            "errors": [finding.as_dict() for finding in self.errors],
            "warnings": [finding.as_dict() for finding in self.warnings],
            "blocking_findings": [finding.as_dict() for finding in self.blocking_findings],
            "should_block": self.should_block,
            "semantic_unit_count": self.semantic_unit_count,
            "compact_unit_count": self.compact_unit_count,
            "rich_unit_count": self.rich_unit_count,
            "kind_counts": dict(self.kind_counts),
            "category_counts": dict(self.category_counts),
            "relation_disposition": (
                self.relation_disposition.as_dict()
                if self.relation_disposition is not None
                else None
            ),
            "actions": list(self.actions),
            "category_feedback": [entry.as_dict() for entry in self.category_feedback],
            "category_feedback_omitted": self.category_feedback_omitted,
        }


ERROR_FINDING_LIMIT = 3

# The validate form writers name in remediation text: the `validate_only`
# parameter that edit and creation tools take by default.
VALIDATE_FORM = "validate_only=true"

# Tool parameter spellings fixed by the tool signatures, not registry vocabulary.
# A writer operation absent here validates with VALIDATE_FORM.
_OPERATION_VALIDATE_ROUTES = MappingProxyType({
    "observe": ("observe_memory", MappingProxyType({"operation": "validate"})),
})


def validate_form(operation: str) -> str:
    """The validate call of a writer operation, spelled for the surface serving this call."""
    route = _OPERATION_VALIDATE_ROUTES.get(operation)
    if route is None:
        return VALIDATE_FORM
    command, arguments = route
    return capabilities.active_call_text(command, arguments)


def blocking_finding_text(finding: ContractFinding) -> str:
    text = finding.code
    if finding.path:
        text += f" at {finding.path}"
    if finding.detail:
        text += f": {finding.detail}"
    if finding.remediation:
        text += f" (fix: {finding.remediation})"
    return text


def blocking_reason(
    result: SemanticContractResult,
    prefix: str = "semantic contract has blocking findings",
) -> str:
    """Name the blocking findings in the error the caller actually receives.

    Only `code` and `reason` survive out to the MCP caller, so a bare prefix
    tells a writer that something is wrong while withholding what — forcing a
    second `validate_only` round-trip purely to learn it.

    Lives here rather than in a writer module because every writer that can
    block shares this contract; `semantic_writes` cannot own it without
    `relation_review` importing it circularly.

    Bounded, and the omitted count is stated rather than silently dropped, so a
    truncated list never reads as complete.
    """
    findings = result.blocking_findings
    if not findings:
        return prefix
    shown = findings[:ERROR_FINDING_LIMIT]
    rendered = "; ".join(blocking_finding_text(item) for item in shown)
    omitted = len(findings) - len(shown)
    if omitted:
        rendered += f"; +{omitted} more ({validate_form(result.operation)} returns the full set)"
    return f"{prefix}: {rendered}"


def normalized_compiled_type(value: object) -> str | None:
    """Normalize an authored page type for exact compiled-intent checks."""
    return activation.normalized_page_type(value)


def _path_parts(path: str) -> tuple[str, ...]:
    return tuple(part.casefold() for part in PurePosixPath(path.replace("\\", "/")).parts)


def _path_excluded_from_compiled_destination(path: str) -> bool:
    parts = _path_parts(path)
    if any(part in _SEMANTIC_UNIT_EXEMPT_PARTS for part in parts):
        return True
    name = parts[-1] if parts else ""
    return name in {"hub.md", "index.md", "log.md"}


def compiled_route_exempt(folder: str) -> bool:
    """Whether the compiled router never selects pages under this folder."""
    return _path_excluded_from_compiled_destination(folder)


def _path_excluded_from_semantic_minimum(path: str) -> bool:
    if _path_excluded_from_compiled_destination(path):
        return True
    parts = _path_parts(path)
    name = parts[-1] if parts else ""
    stem = PurePosixPath(name).stem
    return any(stem.endswith(suffix) for suffix in BREADTH_SLUG_SUFFIXES)


def _managed(basis: note_types.Basis | None) -> Managed | None:
    """The layout and unmanaged entries of the vault that `basis` reads, or None for a basis bound to no vault."""
    return basis.managed() if basis is not None else None


def _route_name(path: str, basis: note_types.Basis | None = None) -> str | None:
    """The casefolded folder name a compiled route would select, if any.

    A `nested` vault routes `Notes/<Name>/<file>`, and a basis bound to no vault reads it so too.
    Minimum-unit-only exemptions do not apply here.

    In a `root` vault the areas sit at the vault root, so two rules replace the `Notes/` marker:
    - `<Name>/<file>` routes unless a source, evidence or entity area or a collection layer holds
      `<Name>`. A `nested` vault refuses a compiled page outside `Notes/` because every folder
      there belongs to another role. The root layout has the same owners and no marker, and a
      home or a new folder is as free as a folder below `Notes/`.
    - `Notes/<X>/<file>` keeps today's meaning, because a leftover folder of that name is unregistered
      and left as it is, and a folder that names a registered area reads as that area (design L9).
    """
    if _path_excluded_from_compiled_destination(path):
        return None
    from . import layout  # imported here: `layout` reads registries that import this module

    parts = _path_parts(path)
    managed = _managed(basis)
    if managed is None or managed.layout is not Layout.ROOT:
        below = managed_split_parts(parts, key=str.casefold)
        if below is None or len(below) < 3 or below[0] != note_types.NOTES_FOLDER.casefold():
            return None
        return below[1]
    below = managed_split_parts(
        parts, key=str.casefold, layout=managed.layout, unmanaged=managed.unmanaged
    )
    if below is None:
        return None
    if below[0] == note_types.NOTES_FOLDER.casefold():
        return below[1] if len(below) >= 3 else None
    if len(below) < 2 or basis.holds_area(below[0]) or layout.in_collection_layer("/".join(below)):
        return None
    return below[0]


def compiled_route_name(path: str, basis: note_types.Basis | None = None) -> str | None:
    """The casefolded area folder that holds this page path, or None where the vault's router selects none.

    `basis` names the vault, so a `root` vault routes its top-level areas and a `nested` one routes `Notes/<Name>`.
    """
    return _route_name(path, basis)


def _type_basis(page: SemanticPageState) -> note_types.Basis:
    return page.type_basis or note_types.Basis(None)


def read_side(page: SemanticPageState) -> SemanticPageState:
    """The page judged as a read or a link rewrite, not as the caller's own write.

    Its folder and type then have no definition when the admitted overlay is
    invalid, instead of refusing the operation.
    """
    return replace(page, type_basis=_type_basis(page).reading())


def _route(page: SemanticPageState) -> note_types.NoteType | None:
    """The compiled type that owns this page's `Notes/<Name>` folder, if any.

    Raises `NOTE_TYPE_DEFINITION_UNAVAILABLE` when the folder needs a definition
    from an admitted overlay that is invalid.
    """
    basis = _type_basis(page)
    name = _route_name(page.path, basis)
    return basis.route(name).require() if name is not None else None


def _compiled_type(page: SemanticPageState) -> note_types.NoteType | None:
    """The page type's definition when its note-type role is compiled."""
    definition = (
        _type_basis(page).resolve(normalized_compiled_type(page.page_type)).require()
    )
    return definition if definition is not None and note_types.compiled(definition) else None


def canonical_compiled_destination(page: SemanticPageState) -> note_types.NoteType | None:
    """Return the compiled type selected by one canonical destination, if any."""
    if _path_excluded_from_semantic_minimum(page.path):
        return None
    return _route(page)


def _frontmatter_tags(page: SemanticPageState) -> frozenset[str]:
    value = page.frontmatter.get("tags")
    if isinstance(value, str):
        values = (value,)
    elif isinstance(value, (list, tuple, set, frozenset)):
        values = value
    else:
        values = ()
    return frozenset(str(item).strip().casefold().lstrip("#") for item in values)


def _semantic_unit_explicitly_exempt(page: SemanticPageState) -> bool:
    return bool(
        _path_excluded_from_semantic_minimum(page.path)
        or (_frontmatter_tags(page) & BREADTH_TAGS)
    )


def compiled_intent(page: SemanticPageState) -> bool:
    """Apply the exact route-or-type compiled-intent definition.

    Raises `NOTE_TYPE_DEFINITION_UNAVAILABLE` when the route or the type needs a
    definition from an admitted overlay that is invalid.
    """
    return bool(
        canonical_compiled_destination(page) is not None or _compiled_type(page) is not None
    )


# Turning a compiled note into a non-compiled kind fails both ways: the new type
# is refused in the old folder, and the old type is refused in the new folder.
def _retype_across_folders() -> str:
    """The move that changes a page's kind, spelled for the surface serving this call.

    A writer reads a remediation through a bounded string (`semantic_writes._FEEDBACK_STRING_BYTE_LIMIT`),
    which cuts everything past it. The call is long, so each remediation ends with it and keeps the
    text before it short, so that the call arrives whole.
    """
    return kind_move.move_call("<from>", kind_move.NEW_KIND_PATH, {"type": "entity", "entity_type": "<type>"})


def compiled_structure_finding(page: SemanticPageState) -> ContractFinding | None:
    """Return a deterministic path/type mismatch before semantic applicability.

    A type folder holds pages of any compiled type, and a compiled type is valid in
    any Notes folder the router does not exempt. So a page is off its route only when
    a type folder holds a page without a compiled type, or a compiled page sits where
    the router never selects it.
    """
    destination = _route(page)
    compiled_type = _compiled_type(page)
    if _path_excluded_from_semantic_minimum(page.path) and compiled_type is None:
        return None
    if destination is not None and compiled_type is None:
        return ContractFinding(
            code="COMPILED_TYPE_MISMATCH",
            severity="error",
            path=page.path,
            span=None,
            detail=(
                f"canonical {destination.folder} content requires a compiled "
                "frontmatter type (shipped: "
                + ", ".join(item.key for item in note_types.shipped(note_types.compiled))
                + f"), got {normalized_compiled_type(page.page_type) or 'none'!r}"
            ),
            remediation=(
                "Use a listed compiled type, or change the page's kind in one move: "
                f"{_retype_across_folders()}."
            ),
            governed_element_identity=("compiled_intent", "type"),
            resolved_rule=("semantic_authoring", "compiled_intent", "structure"),
        )
    basis = _type_basis(page)
    if compiled_type is not None and _route_name(page.path, basis) is None:
        managed = _managed(basis)
        in_root = managed is not None and managed.layout is Layout.ROOT
        place = (
            "the folders of compiled notes (an area or a home)"
            if in_root
            else f"a {managed_join(f'{note_types.NOTES_FOLDER}/')}<Folder> destination"
        )
        move = (
            "into a compiled area or a home"
            if in_root
            else f"under `{note_types.NOTES_FOLDER}/<Folder>`"
        )
        return ContractFinding(
            code="COMPILED_DESTINATION_MISMATCH",
            severity="error",
            path=page.path,
            span=None,
            detail=(
                f"compiled frontmatter type {normalized_compiled_type(page.page_type)!r} "
                f"sits outside {place}"
            ),
            remediation=(
                f"Move it {move}, or change its kind in one move: {_retype_across_folders()}."
            ),
            governed_element_identity=("compiled_intent", "destination"),
            resolved_rule=("semantic_authoring", "compiled_intent", "structure"),
        )
    return None


def compiled_structure_matches(page: SemanticPageState) -> bool:
    """Return whether compiled intent exists and path/type structure is applicable."""
    return bool(
        compiled_intent(page)
        and not _semantic_unit_explicitly_exempt(page)
        and compiled_structure_finding(page) is None
    )


def requires_semantic_unit(page: SemanticPageState) -> bool:
    """Return the exact active, writable compiled minimum-unit predicate."""
    return bool(compiled_structure_matches(page) and page.eligible_compiled)


def _missing_semantic_unit_finding(page: SemanticPageState) -> ContractFinding | None:
    if page.document.units or not compiled_structure_matches(page):
        return None
    active_required = requires_semantic_unit(page)
    inactive = page.status_class is not None and page.status_class != "live"
    if not active_required and not inactive:
        return None
    finding = semantic_authoring.AUTHORING_CONTRACT.findings["missing_semantic_unit"]
    return ContractFinding(
        code="missing_semantic_unit",
        severity="error" if active_required else "warning",
        path=page.path,
        span=None,
        detail=str(finding["when"]),
        remediation=(f"{finding['compact_remediation']} {finding['rich_remediation']}"),
        governed_element_identity=("semantic_units", "minimum"),
        resolved_rule=("semantic_authoring", "semantic_unit", "minimum"),
    )


def _copy_definition(
    definition: relation_registry.RelationDefinition,
) -> relation_registry.RelationDefinition:
    return replace(
        definition,
        origins=frozenset(definition.origins),
        aliases=tuple(definition.aliases),
        source_kinds=frozenset(definition.source_kinds),
        target_kinds=frozenset(definition.target_kinds),
        projects=frozenset(definition.projects),
        page_types=frozenset(definition.page_types),
    )


def _copy_registry(
    registry: relation_registry.RelationRegistry,
) -> relation_registry.RelationRegistry:
    return relation_registry.RelationRegistry(
        core_version=registry.core_version,
        extension_hash=registry.extension_hash,
        core=MappingProxyType(
            {key: _copy_definition(value) for key, value in registry.core.items()}
        ),
        extensions=MappingProxyType(
            {key: _copy_definition(value) for key, value in registry.extensions.items()}
        ),
        aliases=MappingProxyType(dict(registry.aliases)),
        findings=tuple(MappingProxyType(dict(finding)) for finding in registry.findings),
        terminal_replacements=MappingProxyType(dict(registry.terminal_replacements)),
        predecessor_closure=MappingProxyType(
            {
                key: frozenset(predecessors)
                for key, predecessors in registry.predecessor_closure.items()
            }
        ),
    )


#: The writer view is not decided yet; `writer_view_relations` decides it.
_DECIDE = object()


@dataclass(frozen=True, slots=True)
class StoreRelationUses:
    """A conservative set of raw spellings at one store audit point, plus pages the parser missed.

    A delta can leave obsolete spellings here. They cost a redundant pass until the next cold build.
    """

    store: tuple[str, str]
    point: int
    names: frozenset[str]
    unchecked: frozenset[str]


@dataclass(frozen=True, slots=True)
class SemanticCorpusContext:
    """One corpus judged for one operation.

    `writer_visibility` is the operation's writer view, decided where the
    context is built so evaluation reads no host or vault state; `_DECIDE`
    means the evaluator decides it.
    """

    vault_root: Path
    pages: Mapping[str, SemanticPageState]
    #: Entries are ordered by vault-relative path, including after a page delta.
    resolver_entries: tuple[tuple[str, str], ...]
    resolver_full_paths: frozenset[str]
    resolver_kb_stripped: frozenset[str]
    resolver_stems: Mapping[str, tuple[str, ...]]
    resolver_titles: Mapping[str, tuple[str, ...]]
    resolver_candidates_by_key: Mapping[str, tuple[vault.WikilinkCandidate, ...]]
    raw_target_dependencies: Mapping[str, tuple[str, ...]]
    relation_facts: tuple[RelationFact, ...]
    eligible_governed_paths: frozenset[str]
    eligible_compiled_paths: frozenset[str]
    connectable_target_paths: frozenset[str]
    inbound: Mapping[str, tuple[RelationFact, ...]]
    outbound: Mapping[str, tuple[RelationFact, ...]]
    activation_census: activation_manifest.ActivationCensus
    identity_census: StableIdentityCensus
    registry: relation_registry.RelationRegistry = field(repr=False, compare=False)
    writer_visibility: Any = field(default=_DECIDE, repr=False, compare=False)
    #: Obsidian's link index of this snapshot's pages (`WikilinkResolver.link_index`), carried from the resolver
    #: that the snapshot was built or patched from, as the other resolver maps are. None for a snapshot built
    #: without it: the rule then reads the pages' paths.
    resolver_link_index: Mapping[str, tuple[str, ...]] | None = field(default=None, repr=False, compare=False)
    #: Obsidian's rule over this snapshot's pages, made on the first link that no earlier step resolves.
    obsidian_rule: list = field(default_factory=list, init=False, repr=False, compare=False)
    #: The facts of `relation_facts` by identity, made on the first page that a restricted writer judges.
    facts_by_identity: dict[str, RelationFact] = field(default_factory=dict, init=False, repr=False, compare=False)
    #: The prior-path claims its links resolved against when those are not the index's current
    #: ones: a move's after corpus binds the claims its commit leaves (`PriorClaims.with_pages`).
    prior_claims: Any = field(default=None, repr=False, compare=False)
    capture_inventory: Any = field(default=None, repr=False, compare=False)
    #: In store mode, the title that the writer's resolver indexes for each corpus path that holds no
    #: page state here (a file that cannot be read as text, a stored page that the identity walk prunes,
    #: such as one in the trash). None when that set is not known: the writer then builds from the disk.
    unparsed_titles: Any = field(default=None, repr=False, compare=False)
    # One transition's admitted canonical relationships, kept apart from authored Markdown facts.
    stored_relation_facts: tuple[RelationFact, ...] = field(default=(), repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "pages",
            MappingProxyType({key: self.pages[key] for key in sorted(self.pages)}),
        )
        object.__setattr__(self, "resolver_entries", tuple(self.resolver_entries))
        # The constructor's resolver already holds these; a second build from the entries cost a full pass per commit.
        object.__setattr__(
            self, "resolver_candidates_by_key",
            _frozen_buckets(self.resolver_candidates_by_key),
        )
        object.__setattr__(self, "resolver_full_paths", frozenset(self.resolver_full_paths))
        object.__setattr__(self, "resolver_kb_stripped", frozenset(self.resolver_kb_stripped))
        object.__setattr__(self, "resolver_stems", _frozen_buckets(self.resolver_stems))
        object.__setattr__(self, "resolver_titles", _frozen_buckets(self.resolver_titles))
        if self.resolver_link_index is not None:
            object.__setattr__(self, "resolver_link_index", _frozen_buckets(self.resolver_link_index))
        object.__setattr__(
            self,
            "raw_target_dependencies",
            _mapping_of_tuples(self.raw_target_dependencies),
        )
        object.__setattr__(self, "relation_facts", tuple(self.relation_facts))
        object.__setattr__(
            self,
            "eligible_governed_paths",
            frozenset(self.eligible_governed_paths),
        )
        object.__setattr__(
            self,
            "connectable_target_paths",
            frozenset(self.connectable_target_paths),
        )
        object.__setattr__(
            self,
            "eligible_compiled_paths",
            frozenset(self.eligible_compiled_paths),
        )
        object.__setattr__(self, "inbound", _mapping_of_tuples(self.inbound))
        object.__setattr__(self, "outbound", _mapping_of_tuples(self.outbound))
        object.__setattr__(self, "registry", _copy_registry(self.registry))

    def identity_owners(self, identity: str) -> tuple[str, ...] | None:
        """The pages with this stable identity. One in an `excluded` folder counts only while no open page has it."""
        owners = self.identity_census.paths_by_identity.get(identity)
        if owners is None or len(owners) < 2:
            return owners
        opened = access.indexable_filter(self.vault_root)[1]
        return owners if opened is None else tuple(filter(opened, owners)) or owners

    @classmethod
    def from_states(
        cls,
        vault_root: Path,
        states: Iterable[SemanticPageState],
        *,
        registry: relation_registry.RelationRegistry,
        identity_census: StableIdentityCensus,
        prior_claims: Any = None,
    ) -> SemanticCorpusContext:
        by_path: dict[str, SemanticPageState] = {}
        for state in states:
            if state.path in by_path:
                raise ValueError(f"duplicate semantic page path: {state.path}")
            by_path[state.path] = state
        return _context_from_state_map(
            Path(vault_root),
            by_path,
            _copy_registry(registry),
            StableIdentityCensus(
                tuple(identity_census.entries), identity_census.reference_only_entries
            ),
            writer_visibility=vault.writer_link_visibility(Path(vault_root)),
            prior_claims=prior_claims,
        )

    def link_resolver(self) -> Any:
        """The resolver that every page judged over this corpus shares, built from no entries.

        The corpus already holds the maps of the resolver it was built from, and a link to a path
        some page left resolves by the claims the corpus holds. Typed `Any`: link resolution reads
        only these attributes of a `vault.WikilinkResolver`.
        """
        return _WikilinkResolverView(
            full_paths=self.resolver_full_paths,
            kb_stripped=self.resolver_kb_stripped,
            stems=self.resolver_stems,
            titles=self.resolver_titles,
            candidates_by_key=self.resolver_candidates_by_key,
            link_index=self.resolver_link_index,
            rule_cache=self.obsidian_rule,
            bound_claims=self.prior_claims,
        )

    def with_candidate(self, state: SemanticPageState) -> SemanticCorpusContext:
        pages = dict(self.pages)
        added = state.path not in pages
        pages[state.path] = state

        def joined() -> StableIdentityCensus:
            return self.identity_census.with_page(
                state, casefold_paths=vault.vault_casefolds(self.vault_root)
            )

        if added or _stable_topology_replacement(self, state):
            patched = _context_with_page_delta(
                self,
                pages,
                (state.path,),
                registry=self.registry,
                # A replacement keeps its identity, so the census stands; a new page joins it.
                identity_census=joined() if added else self.identity_census,
                writer_visibility=self.writer_visibility,
            )
            if patched is not None:
                return patched
        return _context_from_state_map(
            self.vault_root,
            pages,
            self.registry,
            joined(),
            writer_visibility=self.writer_visibility,
        )

    def with_pages(
        self, pages: Mapping[str, SemanticPageState | None], *, prior_claims: Any
    ) -> SemanticCorpusContext:
        """This corpus once each page in `pages` holds its state, or is gone where it is None.

        Its links resolve prior paths by `prior_claims`, the claims those pages leave. Only what
        the change reaches is derived again where that is provable, else the whole corpus is.
        """
        states = dict(self.pages)
        for path, state in pages.items():
            if state is None:
                states.pop(path, None)
            else:
                states[path] = state
        census = self.identity_census.with_pages(
            pages, casefold_paths=vault.vault_casefolds(self.vault_root)
        )
        patched = _context_with_page_delta(
            self,
            states,
            tuple(pages),
            registry=self.registry,
            identity_census=census,
            writer_visibility=self.writer_visibility,
            prior_claims=prior_claims,
        )
        if patched is not None:
            return patched
        return _context_from_state_map(
            self.vault_root,
            states,
            self.registry,
            census,
            writer_visibility=self.writer_visibility,
            prior_claims=prior_claims,
        )

    def registry_for(self, path: str) -> relation_registry.RelationRegistry:
        return _authored_relations(self.pages.get(path), self.registry)

    @property
    def status_dependencies(self) -> tuple[tuple[str, str], ...]:
        return tuple(
            sorted(
                {
                    page.status_dependency
                    for page in self.pages.values()
                    if page.status_dependency is not None
                }
            )
        )

    @property
    def status_unavailable_paths(self) -> frozenset[str]:
        """Pages whose lifecycle eligibility this caller cannot decide."""
        return frozenset(path for path, page in self.pages.items() if page.status_unavailable)

    def as_dict(self) -> dict[str, Any]:
        return {
            "pages": [self.pages[path].as_dict() for path in sorted(self.pages)],
            "resolver_entries": [list(entry) for entry in self.resolver_entries],
            "relation_facts": [fact.as_dict() for fact in self.relation_facts],
            "eligible_governed_paths": sorted(self.eligible_governed_paths),
            "eligible_compiled_paths": sorted(self.eligible_compiled_paths),
            "identity_census": self.identity_census.as_dict(),
            "inbound": {
                path: [fact.identity for fact in facts] for path, facts in self.inbound.items()
            },
            "outbound": {
                path: [fact.identity for fact in facts] for path, facts in self.outbound.items()
            },
        }


def _normalize_path(vault_root: Path, path: Path | str) -> str:
    if _is_plain_page_path(path):
        return path
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            value = candidate.resolve().relative_to(vault_root.resolve()).as_posix()
        except ValueError as error:
            raise ValueError("page path must be inside vault_root") from error
    else:
        value = PurePosixPath(str(path).replace("\\", "/")).as_posix().lstrip("/")
    posix = PurePosixPath(value)
    if (
        not value
        or posix.is_absolute()
        or any(part in {"", ".", ".."} for part in posix.parts)
        or posix.suffix.lower() != ".md"
    ):
        raise ValueError("page path must be a safe vault-relative POSIX Markdown path")
    return value


def build_page_state(
    vault_root: Path,
    path: Path | str,
    source: str,
    *,
    relation_registry: relation_registry.RelationRegistry | None = None,
    language_registry: semantic_language_registry.SemanticLanguageRegistry | None = None,
    review_fingerprint: str | None | object = _REVIEW_FINGERPRINT_UNSET,
    complete_authored_effects: bool = False,
    status_basis: lifecycle_statuses.Basis | None = None,
    type_basis: note_types.Basis | None = None,
    page_definitions: instances.PageDefinitions | None = None,
) -> SemanticPageState:
    """Parse and classify a target before evaluating lifecycle-dependent obligations."""
    state = _parse_page_state(
        vault_root,
        path,
        source,
        relation_registry=globals()["relation_registry"].core_registry(),
        language_registry=semantic_language_registry.core_registry(),
        review_fingerprint=review_fingerprint,
        complete_authored_effects=complete_authored_effects,
    )
    return enrich_page_state(
        Path(vault_root),
        state,
        status_basis or lifecycle_statuses.Basis(vault_root),
        type_basis,
        relation_definitions=relation_registry,
        language=language_registry,
        page_definitions=page_definitions,
    )


#: The registry subjects whose instance definitions reinterpret a page's units.
_PAGE_DEFINITION_SUBJECTS = ("relations", "categories")


def page_definitions_dependency(root: Path) -> tuple:
    """What interpreting a page's units reads besides the page: the relations and categories of every instance.

    A result kept per page must be dropped when this changes, since a private instance can reinterpret a page
    that no edit touched.
    """
    return instances.definitions_dependency(root, _PAGE_DEFINITION_SUBJECTS)


def _language_hash(language: semantic_language_registry.SemanticLanguageRegistry) -> str:
    """The language stamp a page state carries for the registry it was parsed with."""
    return f"{language.schema_version}:{language.content_hash}"


def _relation_hash(relations: relation_registry.RelationRegistry) -> str:
    """The relation stamp a page state carries for the registry it was parsed with."""
    return f"{relations.core_version}:{relations.extension_hash}"


def _changed_language_scopes(old: tuple, new: tuple) -> set[str | None] | None:
    """The instance scopes whose language snapshot alone differs between two page-definition
    dependencies (`DefinitionsSelection.dependency`), or None for any other difference."""
    if len(old) != len(new) or old[:1] != new[:1]:
        return None
    changed: set[str | None] = set()
    for before, after in zip(old[1:], new[1:], strict=True):
        if before == after:
            continue
        # An entry is (subject, scope, binding revision, content hash, effective digest), or a
        # shorter error entry. The subject is a registry spec's name, a closed set of this code.
        if (len(before) != 5 or len(after) != 5 or before[:3] != after[:3]
                or before[0] != semantic_language_registry.CATEGORY_SPEC.name):
            return None
        changed.add(before[1])
    return changed


@dataclass(frozen=True)
class _HeadingReuse:
    """The parse of each enriched page that a kind or label save leaves as it was.

    After a save that changes only kind or label heading data, a page parses the same under the
    new registry unless one of its headings spells a changed form
    (`semantic_language_registry.changed_heading_forms`). The heading forms that each page's parse
    state keeps name the pages that hold one; every other page keeps the document of its earlier
    enrichment, with the new registry's stamps and definitions. A page the catalogue does not hold at the same
    bytes, a stale catalogue, or any other registry change re-parses as before. So does a page whose
    diagnostics list the kinds that carry a trait, when the save changes those kinds.
    """

    structural: Mapping[str, SemanticPageState]
    enriched: Mapping[str, SemanticPageState]
    #: Instance id to the old and current language stamps and the current snapshot.
    languages: Mapping[str, tuple[str, str, vocabulary_registry.Snapshot]]
    #: The heading forms affected by a kind or label change.
    forms: frozenset[str]
    #: Whether the save changes which kinds carry a trait (`trait_listing`).
    listing: bool

    @classmethod
    def between(
        cls, memo: tuple, definitions: tuple, selection: instances.DefinitionsSelection,
    ) -> _HeadingReuse | None:
        """The reuse from `memo`'s enrichment to `definitions`, or None when every page re-parses."""
        changed = _changed_language_scopes(memo[1][2], definitions)
        if changed is None:
            return None
        subject = semantic_language_registry.CATEGORY_SPEC.name
        before: dict[str, Any] = {}
        for state in memo[3].values():
            page = state.definitions
            if page is not None and not state.definitions_unavailable and subject in page.snapshots:
                before.setdefault(page.instance_id, page.snapshots[subject])
        languages: dict[str, tuple[str, str, vocabulary_registry.Snapshot]] = {}
        forms: set[str] = set()
        listing = False
        for instance, snapshot in before.items():
            scope = None if instance == instances.PUBLIC_INSTANCE else instance
            try:
                after = selection.snapshot(subject, scope)
            except (vocabulary_registry.RegistryError, ValueError):
                return None
            if scope in changed:
                found = semantic_language_registry.changed_heading_forms(snapshot.typed, after.typed)
                if found is None:
                    return None
                forms |= found
                listing = listing or (
                    semantic_language_registry.trait_listing(snapshot.typed)
                    != semantic_language_registry.trait_listing(after.typed)
                )
            languages[instance] = (_language_hash(snapshot.typed), _language_hash(after.typed), after)
        return cls(memo[0].pages, memo[3], languages, frozenset(forms), listing)

    def previous(
        self, path: str, state: SemanticPageState,
    ) -> tuple[SemanticPageState, str, vocabulary_registry.Snapshot] | None:
        """Return the earlier interpretation of the same raw page and its current language."""
        prior = self.enriched.get(path)
        earlier = self.structural.get(path)
        # A context rebuilt since the memo holds equal states for the pages it did not change.
        if prior is None or earlier is None or (earlier is not state and earlier != state):
            return None
        page = prior.definitions
        if page is None or prior.definitions_unavailable:
            return None
        stamps = self.languages.get(page.instance_id)
        if stamps is None or prior.language_registry_hash != stamps[0]:
            return None
        return prior, stamps[1], stamps[2]

    def needs_reparse(self, state: SemanticPageState, prior: SemanticPageState) -> bool:
        return not self.forms.isdisjoint(state.heading_forms) or (
            self.listing and any(
                semantic_units.lists_trait_kinds(item.code)
                for item in (*prior.document.errors, *prior.document.warnings)
            )
        )

    def keep_classification(
        self, state: SemanticPageState, prior: SemanticPageState, language_hash: str,
        language: vocabulary_registry.Snapshot, type_basis: note_types.Basis, *, reparse: bool,
    ) -> SemanticPageState | None:
        """Rebind unchanged structure and classes to the current admitted definitions."""
        definitions = prior.definitions
        if (self.structural.get(state.path) is not state or state.definitions_explicit
                or prior.definitions_explicit or prior.status_unavailable or definitions is None):
            return None
        # The caller matched the prior type, status and binding dependencies. A heading
        # change can replace the document, while the same raw page keeps its classifications.
        bound = replace(definitions, snapshots={**definitions.snapshots, "categories": language})
        document = prior.document
        if reparse:
            document = state.document
            if (state.language_registry_hash, state.relation_registry_hash) != (
                language_hash, prior.relation_registry_hash,
            ):
                document = _reparse_page_document(
                    state, language.typed, definitions.snapshots["relations"].typed,
                )
        return replace(
            prior, document=document, definitions=bound,
            language_registry_hash=language_hash, type_basis=type_basis,
        )


def _reparse_page_document(
    state: SemanticPageState, language: semantic_language_registry.SemanticLanguageRegistry,
    relations: relation_registry.RelationRegistry,
) -> SemanticUnitDocument:
    """This page's document under the given registries: `state.document` itself whenever the two are equal.

    A corpus keeps a page's structural and enriched states side by side, so an equal second document
    would only hold the same page twice.
    """
    if (
        language.adds_nothing and relations.adds_nothing
        and state.language_registry_hash == _language_hash(semantic_language_registry.core_registry())
        and state.relation_registry_hash == _relation_hash(relation_registry.core_registry())
    ):
        return state.document  # Parsed under the core registries, which these equal in all but their hash.
    # A page without an `exomem_id` derives its legacy path ref, as in the detached parse.
    parent = memory_refs.memory_ref(state.identity) if state.identity_kind == "exomem_id" else None
    attached = semantic_language_registry.for_attached_projects(language, state.projects)
    document = semantic_units.parse_semantic_units(
        state.body, path=state.path, parent_ref=parent,
        candidates=state.candidates, language_registry=attached,
        relation_registry=relations, include_legacy_relations=True,
        retain_unknown_relations=True, page_type=state.page_type,
    )
    return state.document if document == state.document else document


def enrich_page_state(
    root: Path,
    state: SemanticPageState,
    status_basis: lifecycle_statuses.Basis,
    type_basis: note_types.Basis | None = None,
    *,
    relation_definitions: relation_registry.RelationRegistry | None = None,
    language: semantic_language_registry.SemanticLanguageRegistry | None = None,
    require_status: bool = True,
    page_definitions: instances.PageDefinitions | None = None,
    definitions_selection: instances.DefinitionsSelection | None = None,
    unchanged_parse: tuple[str, str, SemanticUnitDocument] | None = None,
) -> SemanticPageState:
    """Interpret detached facts with this page's admitted instance, lifecycle and note types.

    The operation's own page requires its class. Other corpus pages pass
    ``require_status=False``: an unavailable class marks the page instead of
    refusing the corpus, and only a decision that reads it refuses.
    ``definitions_selection`` is a corpus build's one selection of
    ``_PAGE_DEFINITION_SUBJECTS``, shared by every page that build interprets.
    ``unchanged_parse`` is (language hash, relation hash, document) of an earlier
    enrichment of this same structural state, which the caller proved parses the same
    under the registries those hashes name (`_HeadingReuse`). It stands for the
    re-parse only when both hashes are this enrichment's.
    """
    type_basis = type_basis or note_types.Basis(root)
    type_basis.managed()  # the gate reads the layout from the basis; read it here, where reading is allowed
    definitions = page_definitions or (state.definitions if state.definitions_explicit else None)
    definitions_explicit = definitions is not None
    unavailable = False
    if definitions is not None:
        if (definitions.path != state.path or definitions.frontmatter != state.frontmatter
                or not set(_PAGE_DEFINITION_SUBJECTS) <= definitions.snapshots.keys()
                or (instances.page_scope(root, state.path, dict(state.frontmatter))
                    or instances.PUBLIC_INSTANCE) != definitions.instance_id):
            raise ValueError("REGISTRY_UNAVAILABLE: staged page definitions do not match the page")
        from .vocabulary import registry_spec

        for subject, snapshot in definitions.snapshots.items():
            spec = instances.select(root, registry_spec(subject), definitions.instance_id)
            if (spec.binding_revision != definitions.binding_revision
                    or snapshot.registry != subject or snapshot.instance_id != spec.instance_id):
                raise ValueError("REGISTRY_UNAVAILABLE: staged page definitions changed selection")
            instances.recheck(root, spec)
    try:
        if definitions is None:
            definitions = (
                definitions_selection.page_definitions(state.path, dict(state.frontmatter))
                if definitions_selection is not None
                else instances.page_definitions(
                    root, state.path, dict(state.frontmatter), _PAGE_DEFINITION_SUBJECTS,
                )
            )
        if definitions_explicit or definitions.binding_revision is not None or relation_definitions is None:
            relation_definitions = definitions.snapshots["relations"].typed
        if definitions_explicit or definitions.binding_revision is not None or language is None:
            language = definitions.snapshots["categories"].typed
    except ValueError:
        # Core meanings remain public; missing assignment never makes an overlay public.
        unavailable = True
        relation_definitions = relation_registry.core_registry()
        language = semantic_language_registry.core_registry()
    document = state.document
    language_hash = _language_hash(language)
    relation_hash = _relation_hash(relation_definitions)
    if unchanged_parse is not None and unchanged_parse[:2] == (language_hash, relation_hash):
        document = unchanged_parse[2]
    elif (state.language_registry_hash, state.relation_registry_hash) != (language_hash, relation_hash):
        document = _reparse_page_document(state, language, relation_definitions)
    page_type = activation.normalized_page_type(state.page_type)
    governed = state.structurally_placed and type_basis.selects(
        page_type, note_types.governed_endpoint
    )
    compiled = state.structurally_placed and type_basis.selects(page_type, note_types.compiled)
    connectable = state.structurally_placed_connectable and type_basis.selects(
        page_type, note_types.connectable
    )
    manifest = state.structurally_placed and type_basis.selects(
        page_type, note_types.collection_manifest
    )
    needed = governed or compiled or connectable or manifest
    classification = (
        status_basis.classify(state.frontmatter.get("status"), path=state.path, frontmatter=state.frontmatter)
        if needed
        else lifecycle_statuses.Classification(None)
    )
    unavailable_status = needed and classification.lifecycle_class is None
    if unavailable_status and require_status:
        classification.require()
    # An unavailable class is never "not live": the flag below keeps it unknown.
    live = needed and not unavailable_status and classification.live
    # A link to a method is a connection. Kept apart from `needed`: a status class on the skill page itself would put
    # the skill's own saves under the relation barrier and the status refusal, which a skill does not owe.
    linkable_skill = (
        state.structurally_placed_connectable
        and vault_skills.recognise(state.path, state.frontmatter) is not None
        and not vault_skills.switched_off(
            status_basis.classify(
                state.frontmatter.get("status"), path=state.path, frontmatter=state.frontmatter
            ).lifecycle_class
        )
    )
    return replace(
        state,
        document=document,
        language_registry_hash=language_hash,
        relation_registry_hash=relation_hash,
        definitions=definitions,
        definitions_explicit=definitions_explicit,
        definitions_unavailable=unavailable,
        eligible_governed=governed and live,
        eligible_compiled=compiled and live,
        connectable_target=(connectable and live) or linkable_skill,
        collection_target=manifest and live,
        status_class=classification.lifecycle_class,
        status_unregistered=classification.unregistered,
        status_dependency=status_basis.dependency,
        status_unavailable=unavailable_status,
        type_basis=type_basis,
    )


def authored_body(body: str, rel_path: str) -> tuple[str, dict[str, Any]]:
    """The page body that the semantic parse reads, and the positions of the prose it carries.

    Reserved attribution is not authored semantic content: it is blanked, keeping positions and line
    numbers for the surrounding prose. The name-mention walk reads a page's prose through this too.
    """
    from . import provenance

    owned = provenance.parse_owned_origin(body, owner_path=rel_path).spans
    # This separately versioned namespace holds parser positions, never caller decisions.
    prose_carriers = {
        "format": 1, "body_length": len(body), "owned": owned,
        "withheld": provenance.withheld_spans(body, owner_path=rel_path),
    }
    for start, end in reversed(owned):
        request_budget.checkpoint()
        body = body[:start] + re.sub(r"[^\n]", " ", body[start:end]) + body[end:]
    return body, prose_carriers


def _parse_page_state(
    vault_root: Path,
    path: Path | str,
    source: str,
    *,
    relation_registry: relation_registry.RelationRegistry | None = None,
    language_registry: semantic_language_registry.SemanticLanguageRegistry | None = None,
    review_fingerprint: str | None | object = _REVIEW_FINGERPRINT_UNSET,
    complete_authored_effects: bool = False,
    owner_type_basis: note_types.Basis | None = None,
    retain_candidates: bool = True,
    parsed_header: _ParsedHeader | None = None,
    collect_relations: set[str] | None = None,
) -> SemanticPageState:
    """Build detached semantic state from one already-read Markdown string.

    ``parsed_header`` is the parse of this ``source`` by `_page_header`, so that a page
    whose identity was just read does not parse its YAML again.

    ``owner_type_basis`` is the owner-local note-type basis that the caller shares across the pages
    it parses, so that each page does not load the registry again.
    A resident corpus keeps the authored body once. Registry reinterpretation
    can scan those same bytes if it needs the candidates again.
    """
    request_budget.checkpoint()
    root = Path(vault_root)
    rel_path = _normalize_path(root, path)
    raw_source = source
    logical_source = raw_source.replace("\r\n", "\n").replace("\r", "\n")
    frontmatter, body, _ = parsed_header or vault.parse_frontmatter(logical_source)
    source_body_start = len(logical_source) - len(body)
    page_type_value = frontmatter.get("type")
    page_type = str(page_type_value) if page_type_value else None
    projects = project_membership.page_projects(frontmatter)
    normalized_id = read_identity(frontmatter).id
    registry = relation_registry or globals()["relation_registry"].core_registry()
    language = language_registry or semantic_language_registry.core_registry()
    # Both the resident resolver and a full build need the original body. Blanking prose first can change the title.
    title = vault.resolve_display_title(frontmatter, body, rel_path)
    body, prose_carriers = authored_body(body, rel_path)
    candidates = semantic_units.scan_semantic_units(body, path=rel_path)
    if collect_relations is not None:
        collect_relations.update(semantic_units.relation_spellings(candidates))
    document = semantic_units.parse_semantic_units(
        body,
        candidates=candidates,
        path=rel_path,
        parent_ref=(memory_refs.memory_ref(normalized_id) if normalized_id is not None else None),
        validate=True,
        language_registry=semantic_language_registry.for_attached_projects(language, projects),
        relation_registry=registry,
        include_legacy_relations=True,
        retain_unknown_relations=True,
        project=None,
        page_type=page_type,
    )
    # Collected here, where the body is already in scope, so fact derivation
    # never re-reads the file. Deduped by normalized target and capped, because
    # a pathological page would otherwise inflate the corpus fact graph.
    # Every authored relation row covers its own line, registered or not. An
    # unregistered label is deliberately NOT degraded into a generic wikilink:
    # it stays a retained relation so it keeps surfacing for promotion through
    # `schema_memory(subject="relations")`. Converting it to a link would connect
    # the page at the cost of hiding the very signal that needs review.
    typed_lines = {relation.line for relation in document.note_relations} | {
        relation.line for unit in document.rich_units for relation in unit.relations
    }
    body_links: list[tuple[str, int]] = []
    seen_link_targets: set[str] = set()
    for match in vault.find_body_wikilinks(body):
        request_budget.checkpoint()
        if not complete_authored_effects and len(body_links) >= _MAX_WIKILINK_FACTS_PER_PAGE:
            break
        target = match.group(0)[2:-2].split("|", 1)[0].split("#", 1)[0].strip()
        if not target:
            continue
        line = body.count("\n", 0, match.start()) + 1
        if line in typed_lines:
            continue
        key = target.casefold()
        if key in seen_link_targets:
            continue
        seen_link_targets.add(key)
        body_links.append((target, line))
    # Keeps its bytes: this kind label is stored in derived state, and it names no frontmatter key.
    identity_kind = "exomem_id" if normalized_id is not None else "path"
    identity = normalized_id or rel_path
    resolved_review_fingerprint = review_fingerprint
    if review_fingerprint is _REVIEW_FINGERPRINT_UNSET:
        resolved_review_fingerprint = (
            review_content_fingerprint(normalized_id, logical_source)
            if normalized_id is not None
            else None
        )
    elif review_fingerprint is not None and type(review_fingerprint) is not str:
        raise ValueError("review_fingerprint must be a string or None")
    parsed = find_module.ParsedPage(
        path=root / rel_path,
        rel_path=rel_path,
        frontmatter=frontmatter,
        body="",
        title=title,
        mtime=0.0,
    )
    placed_tier = activation.placed_tier_at(root, parsed)
    connectable_placed = placed_tier in activation.CONNECTABLE_TIERS
    writable_placed = placed_tier == access.TIER_READ_WRITE
    if owner_type_basis is None:
        owner_type_basis = note_types.Basis(root, owner_local=True)
    compiled = writable_placed and owner_type_basis.selects(
        activation.normalized_page_type(parsed.page_type), note_types.compiled
    )
    return SemanticPageState(
        path=rel_path,
        identity_kind=identity_kind,
        identity=identity,
        source_hash=vault.content_hash(raw_source),
        baseline_hash=activation_manifest.baseline_hash(raw_source, frontmatter),
        language_registry_hash=(f"{language.schema_version}:{language.content_hash}"),
        relation_registry_hash=(f"{registry.core_version}:{registry.extension_hash}"),
        review_fingerprint=(
            str(resolved_review_fingerprint) if resolved_review_fingerprint is not None else None
        ),
        frontmatter=frontmatter,
        page_type=page_type,
        projects=projects,
        status=str(frontmatter["status"]) if frontmatter.get("status") else None,
        title=title,
        document=document,
        eligible_governed=False,
        eligible_compiled=False,
        connectable_target=False,
        # Shared, caller-independent structure: the census reads the owner's
        # note types; a request enriches the state with its own basis.
        structurally_compiled=compiled,
        structurally_placed=writable_placed,
        structurally_placed_connectable=connectable_placed,
        body_wikilinks=tuple(body_links),
        body=body,
        candidates=candidates if retain_candidates else None,
        heading_forms=frozenset(
            semantic_language_registry.normalize_label(item.heading.title)
            for item in candidates.rich
        ),
        audit_occurrence_keys=(
            None if retain_candidates else semantic_units.candidate_occurrence_keys(candidates)
        ),
        neutral_document=document,
        prose_carriers=prose_carriers,
        source_body_start=source_body_start,
    )


class _CensusUnsafe(Exception):
    """The corpus tree cannot be fingerprinted safely; do not use the cache."""


# Process cache for the fully-materialized corpus context: one bounded entry
# per vault root, captioned by a stat-level census of every filesystem input the
# build reads. Exact census matches are returned directly. Markdown-only census
# deltas are reconciled by reparsing just the changed parents and rebuilding the
# cheap derived maps from the retained page states. Configuration/registry
# changes still take the full-build oracle path.
#
# Why (path, size, mtime_ns) per file and not a max-mtime scan: Syncthing (and
# any mtime-preserving sync) materializes remote edits with the SOURCE's
# modification time, which can be older than every local timestamp — max-mtime
# would silently serve a stale corpus. The full census still catches such an
# edit because the synced file's mtime_ns (and normally size) differs from the
# entry recorded for the previous content at that path. The residual
# undetectable case — new content with byte-identical size and identical
# 100ns-resolution mtime at the same path — is not producible by the engine's
# own temp+rename writes nor by observed sync behavior.
_CORPUS_CONTEXT_CACHE: dict[tuple[str, str], tuple[tuple, SemanticCorpusContext]] = {}
_CORPUS_CONTEXT_EVENT_TOKENS: dict[tuple[str, str], tuple[int, int, str]] = {}
_CORPUS_CONTEXT_EVENT_CHECKPOINTS: dict[
    tuple[str, str], freshness.FreshnessCheckpoint
] = {}
_CORPUS_CONTEXT_LANGUAGE_HASHES: dict[tuple[str, str], str] = {}
_STORE_RELATION_USES: dict[tuple[str, str], StoreRelationUses] = {}
_CORPUS_CONTEXT_CACHE_LOCK = threading.Lock()
# Enrichment for a caller who admits every page, per structural cache key and
# per whether the caller supplied registries: (structural context, (status,
# note-type, page-definition, supplied-registry) dependencies consulted, enriched
# context, enriched states). Bases that re-admit to the same dependencies, under
# unchanged page definitions and supplied registry identities, reuse the whole
# context when the structural object is unchanged, and otherwise reuse each page
# whose structural state object is unchanged, so a write re-enriches only the
# pages it changed. The supplied slot serves armed vaults, whose writers keep an
# explicit public corpus registry (`corpus_registry_overrides`).
_EnrichedMemo = tuple[
    SemanticCorpusContext,
    tuple[tuple[str, str], tuple[str, str], tuple, tuple],
    SemanticCorpusContext,
    dict[str, SemanticPageState],
]
_ENRICHED_CONTEXT_MEMO: dict[tuple[tuple[str, str], bool], _EnrichedMemo] = {}
# Only an exact matching publication can use these candidates. Two alternatives per resident
# slot cover concurrent reviews without evicting an unpublished candidate after its preparation.
_PREPARED_ENRICHMENT: dict[tuple[tuple[str, str], bool], dict[tuple, _EnrichedMemo]] = {}
_CORPUS_CONTEXT_UPDATE_LOCK = threading.RLock()
_CORPUS_CONTEXT_CACHE_MAX_VAULTS = 2
#: How often one advance derives again after another thread replaced the entry that it read, and how
#: many lookups a reconcile makes when the vault keeps changing under it before it builds instead.
_CORPUS_SWAP_ATTEMPTS = 3

#: Bounds populate-on-miss (#539). Both halves exist because that build is
#: paid by a WRITER: without them, a state that keeps the cache cold -- a
#: projection patch that fails and evicts on every publish, or external churn
#: that discards every admission -- makes every governed write pay a full
#: census and parse of the whole vault that cannot land. Each occurrence is
#: individually bounded, so this is amplification rather than livelock, but at
#: thousands of pages it is the dominant cost moved onto writers.
#:
#: The shared corpus flight collapses concurrent publishers and warmers.
_CORPUS_POPULATE_LOCK = threading.Lock()

#: The memo collapses the sequential case, and is deliberately measured in the
#: cost of the attempt that just failed rather than in a fixed number of
#: seconds. A populate that discarded after eight seconds of walking is
#: evidence the vault is still moving; retrying immediately spends the next
#: eight the same way. Waiting at least as long as the attempt cost caps
#: populate at roughly half of wall-clock in the worst state and scales itself
#: to vault size, which no constant here could. The floor keeps a fast vault's
#: memo from being a no-op; the ceiling keeps one pathological build from
#: silencing populate for minutes.
#:
#: Deliberately NOT cleared by :func:`evict_corpus_context`: eviction is the
#: front half of the exact loop being bounded, so letting it reset the memo
#: would hand back the amplification this removes.
_CORPUS_POPULATE_MEMO: dict[tuple[str, str], float] = {}
_CORPUS_POPULATE_MEMO_MIN_SECONDS = 1.0
_CORPUS_POPULATE_MEMO_MAX_SECONDS = 30.0


@dataclass(slots=True)
class _CorpusContextFlight:
    census: tuple | None
    registry_identity: tuple[Any, ...]
    language_identity: tuple[Any, ...]
    done: threading.Event = field(default_factory=threading.Event)
    result: SemanticCorpusContext | None = None
    error: BaseException | None = None
    discarded: bool = False


_CORPUS_CONTEXT_FLIGHTS: dict[tuple[str, str], _CorpusContextFlight] = {}


def _claim_corpus_context_flight(
    cache_key: tuple[str, str],
    census: tuple | None,
    relation_definitions: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> tuple[_CorpusContextFlight, bool]:
    with _CORPUS_CONTEXT_CACHE_LOCK:
        flight = _CORPUS_CONTEXT_FLIGHTS.get(cache_key)
        if flight is not None:
            return flight, False
        flight = _CorpusContextFlight(
            census,
            (relation_definitions.core_version, relation_definitions.extension_hash),
            (language.schema_version, language.content_hash),
        )
        _CORPUS_CONTEXT_FLIGHTS[cache_key] = flight
        return flight, True


def _finish_corpus_context_flight(
    cache_key: tuple[str, str], flight: _CorpusContextFlight
) -> None:
    with _CORPUS_CONTEXT_CACHE_LOCK:
        if _CORPUS_CONTEXT_FLIGHTS.get(cache_key) is flight:
            del _CORPUS_CONTEXT_FLIGHTS[cache_key]
    flight.done.set()

#: A waiter owns an interactive request budget, not the owner's vault-sized
#: build duration.  Two seconds is fixed and deliberately non-configurable: it
#: is far below the measured 103.6-second median post-commit interval, and it
#: nests inside every bound above it — the origin's 50-second request budget
#: (`request_budget.MCP_REQUEST_BUDGET_SECONDS`), the edge's 100-second cap and
#: the client's 60-second tool timeout — while leaving room for ordinary
#: scheduling noise.  The 15-second connector timeout this comment used to cite
#: has not existed since the edge budget was raised.
_CORPUS_CONTEXT_JOIN_TIMEOUT_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class ReferenceIdentitySnapshot:
    """One immutable view of canonical reference ownership.

    ``checkpoint`` is the event caption of a file-mode vault, and None in store mode.
    """

    checkpoint: freshness.FreshnessCheckpoint | None
    reference_paths: frozenset[str]
    canonical_refs_by_path: Mapping[str, str | None]
    # Identity -> every reference path holding it. Unlike
    # `canonical_refs_by_path`, a duplicated identity keeps all its owners.
    reference_owners: Mapping[str, tuple[str, ...]]
    _cache_context_identity: object = field(repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class ReferenceWikilinkResolution:
    """One wikilink resolution from an exact corpus and the caller's path history."""

    status: str
    path: str | None = None


def _drop_corpus_caption_locked(cache_key: tuple[str, str]) -> None:
    _CORPUS_CONTEXT_EVENT_TOKENS.pop(cache_key, None)
    _CORPUS_CONTEXT_EVENT_CHECKPOINTS.pop(cache_key, None)


def _forget_corpus_entry_locked(cache_key: tuple[str, str]) -> bool:
    """Withdraw one vault's cached context and everything derived from it."""
    global _FILTERED_CENSUS
    _FILTERED_CENSUS = None
    removed = _CORPUS_CONTEXT_CACHE.pop(cache_key, None) is not None
    _drop_corpus_caption_locked(cache_key)
    _CORPUS_CONTEXT_LANGUAGE_HASHES.pop(cache_key, None)
    _STORE_RELATION_USES.pop(cache_key, None)
    for supplied in (False, True):
        _ENRICHED_CONTEXT_MEMO.pop((cache_key, supplied), None)
        _PREPARED_ENRICHMENT.pop((cache_key, supplied), None)
    return removed


def _caption_corpus_context_locked(
    cache_key: tuple[str, str], checkpoint: freshness.FreshnessCheckpoint
) -> None:
    if checkpoint.triple is None:
        _drop_corpus_caption_locked(cache_key)
        return
    _CORPUS_CONTEXT_EVENT_TOKENS[cache_key] = checkpoint.triple
    _CORPUS_CONTEXT_EVENT_CHECKPOINTS[cache_key] = checkpoint


def corpus_context_cache_enabled() -> bool:
    """Whether the corpus-context cache is active (EVERMATTER_DISABLE_CORPUS_CACHE)."""
    return not os.environ.get("EVERMATTER_DISABLE_CORPUS_CACHE")


def reset_corpus_context_cache() -> None:
    """Drop every cached corpus context; intentionally public for tests."""
    global _FILTERED_CENSUS
    with _CORPUS_POPULATE_LOCK:
        _CORPUS_POPULATE_MEMO.clear()
    with _CORPUS_CONTEXT_CACHE_LOCK:
        _CORPUS_CONTEXT_CACHE.clear()
        _CORPUS_CONTEXT_EVENT_TOKENS.clear()
        _CORPUS_CONTEXT_EVENT_CHECKPOINTS.clear()
        _CORPUS_CONTEXT_LANGUAGE_HASHES.clear()
        _STORE_RELATION_USES.clear()
        _ENRICHED_CONTEXT_MEMO.clear()
        _PREPARED_ENRICHMENT.clear()
        _FILTERED_CENSUS = None


def evict_corpus_context(vault_root: Path) -> bool:
    """Withdraw one vault's corpus projection after an unbridgeable event gap."""
    cache_key = _corpus_cache_key(Path(vault_root))
    with _CORPUS_CONTEXT_CACHE_LOCK:
        return _forget_corpus_entry_locked(cache_key)


# The decline reason for a proof whose checkpoint moved while it ran;
# `find.writer_resolver_snapshot` retries on it, so it lives in one place.
CHANGED_DURING_PROOF = "changed_during_proof"
# The decline reasons that a background warm repairs; `link_corpus_coming` starts one on them.
CORPUS_ABSENT = "corpus_absent"
CHECKPOINT_DIFFERS = "checkpoint_differs"
LOCK_BUSY = "lock_busy"


def current_reference_identity_snapshot(
    vault_root: Path,
    *,
    declined: dict[str, int] | None = None,
    tolerate_external_pending: bool = False,
    on_decline: Callable[[str], None] | None = None,
) -> ReferenceIdentitySnapshot | None:
    """Return the current cached identity authority without filesystem corpus work.

    ``declined`` receives the first proof failure for the caller's existing span,
    and ``on_decline`` receives it as the reason itself, for a caller that acts on it.

    ``tolerate_external_pending`` is for a read that may answer from the last
    published projection while the watcher, which has already seen an edit made
    outside the server, publishes it. It excuses only that pending mark. The
    projection must still be live, captioned at the registry's checkpoint and
    unreplaced, so a projection that nothing is going to refresh stays declined.
    """
    # Decline keys name this proof's closed branches, never source content.
    def decline(reason: str) -> None:
        if declined is not None:
            declined[f"declined_{reason}"] = 1
        if on_decline is not None:
            on_decline(reason)

    root = Path(vault_root)
    # A store-mode vault declines here too: its watcher seeds no file registry (D9), and this
    # authority is captioned at that registry's checkpoint, which names no store revision.
    if not find_corpus.file_events_serve(root, "vault"):
        return decline("events_not_live")
    with request_budget.locked(_CORPUS_CONTEXT_UPDATE_LOCK):
        if not tolerate_external_pending and freshness.external_pending(root):
            return decline("external_pending")
        if not freshness.is_live(root, "vault"):
            return decline("events_not_live")
        checkpoint = freshness.consumer_checkpoint(root, "vault")
        if checkpoint.triple is None:
            return decline("checkpoint_absent")
        try:
            cache_key = _corpus_cache_key(root)
        except Exception:  # noqa: BLE001 - an unkeyable root has no authority
            return decline("unkeyable")
        with _CORPUS_CONTEXT_CACHE_LOCK:
            entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
            caption = _CORPUS_CONTEXT_EVENT_CHECKPOINTS.get(cache_key)
            if entry is None:
                return decline(CORPUS_ABSENT)
            if caption != checkpoint:
                return decline(CHECKPOINT_DIFFERS)
            identity = entry[1].identity_census
            snapshot = ReferenceIdentitySnapshot(
                checkpoint,
                identity._reference_paths,
                identity._canonical_refs_by_path,
                identity._reference_owners,
                entry[1],
            )
        if not tolerate_external_pending and freshness.external_pending(root):
            return decline(CHANGED_DURING_PROOF)
        return snapshot


def reference_identity_snapshot_is_current(
    vault_root: Path,
    snapshot: ReferenceIdentitySnapshot,
    *,
    tolerate_external_pending: bool = False,
) -> bool:
    """Revalidate an exact cached identity snapshot without walking or parsing.

    ``tolerate_external_pending`` has the meaning it has on
    :func:`current_reference_identity_snapshot`.
    """
    root = Path(vault_root)
    if not find_corpus.file_events_serve(root, "vault"):
        return False
    with request_budget.locked(_CORPUS_CONTEXT_UPDATE_LOCK):
        if (
            not tolerate_external_pending and freshness.external_pending(root)
        ) or not freshness.is_live(root, "vault"):
            return False
        if freshness.consumer_checkpoint(root, "vault") != snapshot.checkpoint:
            return False
        try:
            cache_key = _corpus_cache_key(root)
        except Exception:  # noqa: BLE001 - an unkeyable root has no authority
            return False
        with _CORPUS_CONTEXT_CACHE_LOCK:
            entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
            return bool(
                entry is not None
                and _CORPUS_CONTEXT_EVENT_CHECKPOINTS.get(cache_key)
                == snapshot.checkpoint
                and entry[1] is snapshot._cache_context_identity
                and entry[1].identity_census._reference_paths is snapshot.reference_paths
                and entry[1].identity_census._canonical_refs_by_path
                is snapshot.canonical_refs_by_path
                and entry[1].identity_census._reference_owners
                is snapshot.reference_owners
            )


def graph_identity_snapshot(vault_root: Path) -> ReferenceIdentitySnapshot | None:
    """The canonical references for a read of the stored graph, in either vault mode.

    In store mode no file registry proves the identities (``current_reference_identity_snapshot``).
    There the resident corpus does, whose census names the store's point.
    """
    root = Path(vault_root)
    if _store_census_owns(root) is None:
        return current_reference_identity_snapshot(root)
    published = borrow_published_corpus(root)
    if published is None:
        return None
    identity = published._corpus.identity_census
    return ReferenceIdentitySnapshot(
        None,
        identity._reference_paths,
        identity._canonical_refs_by_path,
        identity._reference_owners,
        published._corpus,
    )


def graph_identity_snapshot_is_current(vault_root: Path, snapshot: ReferenceIdentitySnapshot) -> bool:
    """Whether ``snapshot`` of ``graph_identity_snapshot`` still stands, without a walk."""
    root = Path(vault_root)
    if snapshot.checkpoint is not None:
        return reference_identity_snapshot_is_current(root, snapshot)
    published = borrow_published_corpus(root)
    return published is not None and published._corpus is snapshot._cache_context_identity


def current_identity_paths(vault_root: Path, identity: str) -> tuple[str, ...] | None:
    """The pages that the stable identity census holds `identity` in, or None when unknown here.

    The answer is the census of the corpus the server already holds, borrowed only while its
    identity snapshot is current, so it equals the census that a corpus build would serve now.
    It never builds, refreshes or walks anything: None means only that this lookup cannot answer.
    """
    root = Path(vault_root)
    snapshot = current_reference_identity_snapshot(root)
    if snapshot is None:
        return None
    context = snapshot._cache_context_identity
    if not isinstance(context, SemanticCorpusContext):
        return None
    paths = tuple(context.identity_owners(identity) or ())
    return paths if reference_identity_snapshot_is_current(root, snapshot) else None


@dataclass(slots=True)
class _WriterCensus:
    proof: tuple[Path, tuple[tuple, SemanticCorpusContext]] | None = None


_WRITER_CENSUS: contextvars.ContextVar[_WriterCensus | None] = contextvars.ContextVar(
    "writer_disk_census", default=None
)


@contextmanager
def share_writer_disk_census() -> Iterator[None]:
    """Let one save's initial preflight use its resolver's disk proof once."""
    token = _WRITER_CENSUS.set(_WriterCensus())
    try:
        yield
    finally:
        _WRITER_CENSUS.reset(token)


def current_store_writer_resolver(vault_root: Path, *, walk: bool = True) -> vault.WikilinkResolver | None:
    """A detached resolver over the resident corpus of a store-mode vault, else None.

    The corpus holds the resolver maps of every page that it parses, and the titles of the other paths
    that a build of the writer's resolver indexes (the store's pages and the files that it does not own),
    and the store-mode proof that the corpus is current (``_store_resident_entry``) needs no walk of the
    stored pages. A miss reads and builds nothing: the caller's own build from the store and the disk
    handles it. Without `walk`, the files that the store does not own are not proved current: only the
    store's pages are.
    """
    request_budget.checkpoint()
    root = Path(vault_root)
    if not corpus_context_cache_enabled():
        return None
    cache_key = _corpus_cache_key(root)
    registry, language = relation_registry.core_registry(), semantic_language_registry.core_registry()
    if walk:
        entry = _store_resident_entry(root, cache_key, registry, language, writer_resolver=True)
    else:
        resident = _resident_corpus_entry(root, cache_key, registry, language)
        entry = resident[0] if resident is not None else None
    if entry is None:
        return None
    context = entry[1]
    if context.unparsed_titles is None:
        return None
    resolver = vault.WikilinkResolver.from_maps(
        root,
        full_paths=context.resolver_full_paths,
        kb_stripped=context.resolver_kb_stripped,
        stems=context.resolver_stems,
        titles=context.resolver_titles,
        candidates_by_key=context.resolver_candidates_by_key,
        link_index=context.resolver_link_index,
    )
    resolver.on_entries_changed(context.unparsed_titles.items(), ())
    return resolver


def current_writer_resolver_entries(
    vault_root: Path,
    *,
    freshness_key: tuple[int, int, str] | None = None,
    declined: dict[str, int] | None = None,
) -> tuple[tuple[str, str], ...] | None:
    """Return broad resolver entries from an exactly current resident corpus.

    Writer preparation may borrow this immutable path/title projection only
    when the event-maintained corpus caption, semantic configuration, and live
    broad Markdown membership still all identify the same corpus.  This is
    intentionally read-only: a miss must leave both corpus and resolver caches
    untouched for the existing disk fallback to handle.

    A caller passing `declined` learns which proof failed, as one closed
    `declined_<reason>` counter for its timing span.
    """

    request_budget.checkpoint()
    def decline(reason: str) -> None:
        if declined is not None:
            declined[f"declined_{reason}"] = 1

    root = Path(vault_root)
    try:
        cache_key = _corpus_cache_key(root)
    except Exception:  # noqa: BLE001 - an unkeyable root has no authority
        return decline("unkeyable")

    if not find_corpus.file_events_serve(root, "vault"):
        return decline("events_not_live")
    with request_budget.locked(_CORPUS_CONTEXT_UPDATE_LOCK):
        if freshness.external_pending(root):
            return decline("external_pending")
        if not freshness.is_live(root, "vault"):
            return decline("events_not_live")
        checkpoint = freshness.consumer_checkpoint(root, "vault")
        if checkpoint.triple is None:
            return decline("checkpoint_absent")
        if freshness_key is not None and freshness_key != checkpoint.triple:
            return decline("freshness_differs")
        with _CORPUS_CONTEXT_CACHE_LOCK:
            entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
            caption = _CORPUS_CONTEXT_EVENT_CHECKPOINTS.get(cache_key)
            language_hash = _CORPUS_CONTEXT_LANGUAGE_HASHES.get(cache_key)
            if entry is None or language_hash is None:
                return decline(CORPUS_ABSENT)
            if caption != checkpoint:
                return decline(CHECKPOINT_DIFFERS)
            census, context = entry
            entries = context.resolver_entries

    try:
        configuration = _config_census(root)
        relation_definitions = relation_registry.core_registry()
        language = semantic_language_registry.core_registry()
        membership = tuple(
            sorted(path.relative_to(root).as_posix() for path in vault.walk_vault_md(root))
        )
    except Exception:  # noqa: BLE001 - an incomplete proof must decline reuse
        return decline("proof_failed")

    if (
        configuration is None
        or configuration != _stored_config_census(census)
        or (
            context.registry.core_version,
            context.registry.extension_hash,
        )
        != (
            relation_definitions.core_version,
            relation_definitions.extension_hash,
        )
        or language_hash != f"{language.schema_version}:{language.content_hash}"
        or tuple(path for path, _title in entries) != membership
        or _config_census(root) != configuration
    ):
        return decline("identity_changed")

    with request_budget.locked(_CORPUS_CONTEXT_UPDATE_LOCK):
        if (
            freshness.external_pending(root)
            or not freshness.is_live(root, "vault")
            or freshness.consumer_checkpoint(root, "vault") != checkpoint
        ):
            return decline(CHANGED_DURING_PROOF)
        with _CORPUS_CONTEXT_CACHE_LOCK:
            current = _CORPUS_CONTEXT_CACHE.get(cache_key)
            if (
                current is not None
                and current[1] is context
                and _CORPUS_CONTEXT_EVENT_CHECKPOINTS.get(cache_key) == checkpoint
                and _CORPUS_CONTEXT_LANGUAGE_HASHES.get(cache_key) == language_hash
            ):
                return entries
            return decline(CHANGED_DURING_PROOF)


def resolve_corpus_wikilinks(
    context: SemanticCorpusContext, raw_targets: Iterable[str], visible: Callable[[str], bool] | None = None,
) -> dict[str, ReferenceWikilinkResolution]:
    """Resolve one operation's links after bounded reads of the histories they can name."""
    from . import prior_claims
    from .cli_ops import OpError
    from .collection_store import aliases, connection
    from .structured_collections import CollectionError

    targets = tuple(dict.fromkeys(raw_targets))
    resolved: dict[str, ReferenceWikilinkResolution] = {}
    slashed: dict[str, str] = {}
    for raw in targets:
        cleaned = vault.wikilink_page_key(vault.split_wikilink_target(raw)[0])
        if "/" not in cleaned:
            continue
        for axis, key in vault.wikilink_key_stages(cleaned):
            if axis != "path":
                continue
            matches = vault.wikilink_candidates(context.resolver_candidates_by_key, (key,), visible=visible)
            if matches:
                resolved[raw] = (ReferenceWikilinkResolution("resolved", matches[0].path) if len(matches) == 1
                                 else ReferenceWikilinkResolution("ambiguous"))
                break
        else:
            slashed[raw] = cleaned
    bound_claims = getattr(context, "prior_claims", None)
    if bound_claims is not None:
        claimants = bound_claims.claimants
    else:
        keys = set(slashed.values())

        def admitted_paths(paths: set[str]) -> set[str]:
            return {
                path for path in paths
                if any(c.path == path for c in context.resolver_candidates_by_key.get(vault._wikilink_path_key(path), ()))
                and (visible is None or visible(path))
            }

        claims = prior_claims.claimants_for_keys(
            context.vault_root, keys | {managed_join(key) for key in keys}, admitted_paths,
        )

        def claimants(key: str) -> Iterable[str]:
            return claims.get(key, ())

    resolver = context.link_resolver() if slashed else None
    for raw in slashed:
        prior = vault.prior_path_pages(
            context.vault_root, raw, resolver, visible=visible if bound_claims is not None else None, claimants=claimants,
        )
        if prior:
            resolved[raw] = (ReferenceWikilinkResolution("resolved", prior[0]) if len(prior) == 1
                             else ReferenceWikilinkResolution("ambiguous"))
    remaining = {key for raw, key in slashed.items() if raw not in resolved}
    retired: Collection[str] = ()
    if remaining:
        try:
            retired = aliases.stored_link_targets(context.vault_root, remaining)
        except (CollectionError, connection.CollectionStoreError, OpError):
            # Keep completed path proofs and unrelated titles when the store cannot check its aliases.
            unresolved_aliases = {key for key in remaining if aliases.retired_spellings(key)}
            for raw, key in slashed.items():
                if key in unresolved_aliases and raw not in resolved:
                    resolved[raw] = ReferenceWikilinkResolution("unavailable")
    return {
        raw: resolved[raw] if raw in resolved else _resolve_reference_wikilink_from_context(
            context, raw, visible, retired=retired,
        )
        for raw in targets
    }


def _resolve_reference_wikilink_from_context(
    context: SemanticCorpusContext,
    raw_target: str,
    visible: Callable[[str], bool] | None = None,
    *,
    retired: Collection[str] | None = None,
) -> ReferenceWikilinkResolution:
    """Resolve against immutable context maps, preserving union ambiguity for bare names.

    A slashed target checks live, prior, and retired paths before the title. A retired row
    resolves the name without an ordinary page endpoint. A bare name keeps
    this copy's own rule: its stem and title matches are one set, so a page whose file name
    is the name and another whose title is the name make the link ambiguous. A relation's
    end must name one page, and `normalize_wikilink`'s stem-first answer could pick the
    wrong one silently.
    A link that no stage resolves takes the writer's last step (`_obsidian_reference`).

    `visible` restricts every match to the pages it admits (a writer's own
    view, see `vault.writer_link_visibility`); `None` matches every page.
    """

    cleaned = vault.wikilink_page_key(vault.split_wikilink_target(raw_target)[0])
    stages = vault.wikilink_key_stages(cleaned) if cleaned else []
    if not stages:
        return ReferenceWikilinkResolution("unresolved")
    if "/" in cleaned:
        if retired is None:
            return resolve_corpus_wikilinks(context, (raw_target,), visible)[raw_target]
        if cleaned in retired:
            return ReferenceWikilinkResolution("retired")
        key = vault.title_key(cleaned)
        matches = vault.wikilink_candidates(
            context.resolver_candidates_by_key, context.resolver_titles.get(key, ()), title_key=key, visible=visible,
        )
        if len(matches) > 1:
            return ReferenceWikilinkResolution("ambiguous")
        if matches:
            return ReferenceWikilinkResolution("resolved", matches[0].path)
        return _obsidian_reference(context, cleaned, visible)

    found: set[str] = set()
    for axis, key in stages:
        if axis == "path":
            continue  # a bare name's path keys name the same files its stem does
        keys = (
            context.resolver_stems.get(key, ())
            if axis == "stem"
            else context.resolver_titles.get(key, ())
        )
        found.update(
            candidate.path for candidate in vault.wikilink_candidates(
                context.resolver_candidates_by_key, keys,
                title_key=key if axis == "title" else None, visible=visible,
            )
        )
    if len(found) > 1:
        return ReferenceWikilinkResolution("ambiguous")
    if not found:
        return _obsidian_reference(context, cleaned, visible)
    return ReferenceWikilinkResolution("resolved", next(iter(found)))


def _obsidian_reference(
    context: SemanticCorpusContext, cleaned: str, visible: Callable[[str], bool] | None
) -> ReferenceWikilinkResolution:
    """Step 6 of the resolver's order for a link that no earlier step resolved: the writer's last step."""
    found = vault.obsidian_candidate(
        _obsidian_rule(
            context.obsidian_rule, context.resolver_candidates_by_key, context.resolver_link_index
        ),
        context.resolver_candidates_by_key,
        cleaned,
        visible=visible,
    )
    if found is None:
        return ReferenceWikilinkResolution("unresolved")
    return ReferenceWikilinkResolution("resolved", found.path)


def resolve_reference_wikilink(
    vault_root: Path,
    snapshot: ReferenceIdentitySnapshot | None,
    raw_target: str,
) -> ReferenceWikilinkResolution:
    return resolve_reference_wikilinks(vault_root, snapshot, (raw_target,))[raw_target]


def resolve_reference_wikilinks(
    vault_root: Path,
    snapshot: ReferenceIdentitySnapshot | None,
    raw_targets: Iterable[str],
) -> dict[str, ReferenceWikilinkResolution]:
    """Resolve from one exact current cached context without walking the vault or rereading pages.

    `snapshot` keeps the proof it was taken with: the file registry's, or the store's in a
    served vault.
    """
    root = Path(vault_root)
    targets = tuple(dict.fromkeys(raw_targets))
    unavailable = ReferenceWikilinkResolution("unavailable")
    if snapshot is None or not graph_identity_snapshot_is_current(root, snapshot):
        return dict.fromkeys(targets, unavailable)
    context = snapshot._cache_context_identity
    if not isinstance(context, SemanticCorpusContext):
        return dict.fromkeys(targets, unavailable)
    results = resolve_corpus_wikilinks(context, targets)
    if not graph_identity_snapshot_is_current(root, snapshot):
        return dict.fromkeys(targets, unavailable)
    return results


@dataclass(frozen=True, slots=True)
class LinkSnapshot:
    """One published corpus generation, borrowed to decide link targets.

    `resolver` holds the path, stem and title maps of every Markdown page of that
    generation, hidden pages included, so a caller must apply its own visibility
    to each match. `reference_owners` is identity -> every page holding it.
    """

    resolver: _WikilinkResolverView
    reference_owners: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class PublishedCorpusSnapshot:
    """Proved resident pages; ``store_revision`` is the store revision that their facts cover.

    It is None for a vault in file mode, where no store revision covers a page.
    """

    _corpus: SemanticCorpusContext = field(repr=False)
    census: tuple
    checkpoint: freshness.FreshnessCheckpoint | None
    _owns: Callable[[str], bool] | None = field(default=None, repr=False)
    store_revision: int | None = None

    @property
    def corpus(self) -> SemanticCorpusContext:
        """The whole generation. Files that the proof does not cover are in it as of the last build."""
        return self._corpus

    def pages(self, *, path_prefix: str = "") -> Iterator[tuple[str, SemanticPageState]]:
        """Expose only pages covered by this publication's proof."""
        if not path_prefix:
            for path, page in self._corpus.pages.items():
                if self._owns is None or self._owns(path):
                    yield path, page
            return
        entries = self._corpus.resolver_entries
        start = bisect.bisect_left(entries, path_prefix, key=operator.itemgetter(0))
        for index in range(start, len(entries)):
            path, _title = entries[index]
            if not path.startswith(path_prefix):
                break
            page = self._corpus.pages.get(path)
            if page is not None and (self._owns is None or self._owns(path)):
                yield path, page

    def source_hash(self, path: str) -> str | None:
        """The hash of the bytes this publication parsed for one page that its proof covers."""
        page = self._corpus.pages.get(path)
        if page is None or (self._owns is not None and not self._owns(path)):
            return None
        return page.source_hash


def _resident_corpus_entry(
    root: Path,
    cache_key: tuple[str, str],
    registry: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> tuple[tuple[tuple, SemanticCorpusContext], freshness.FreshnessCheckpoint | None] | None:
    """Share configuration, store revision and registry proofs without a corpus walk."""
    with _CORPUS_CONTEXT_CACHE_LOCK:
        entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
        caption = _CORPUS_CONTEXT_EVENT_CHECKPOINTS.get(cache_key)
        language_hash = _CORPUS_CONTEXT_LANGUAGE_HASHES.get(cache_key)
    if (
        entry is not None
        and language_hash == f"{language.schema_version}:{language.content_hash}"
        and _config_census(root) == _stored_config_census(entry[0])
        and (entry[1].registry.core_version, entry[1].registry.extension_hash)
        == (registry.core_version, registry.extension_hash)
    ):
        return entry, caption
    return None


def corpus_is_resident(vault_root: Path) -> bool:
    """Whether a corpus context for this vault is already resident, so a build over it refreshes it and starts none.

    It proves the configuration that the context was built under, not that no page changed since.
    `borrow_published_corpus` proves currency, and needs a live watcher.
    """
    root = Path(vault_root)
    return corpus_context_cache_enabled() and _resident_corpus_entry(
        root,
        _corpus_cache_key(root),
        relation_registry.core_registry(),
        semantic_language_registry.core_registry(),
    ) is not None


def _published_corpus_entry(
    root: Path,
    cache_key: tuple[str, str],
    checkpoint: freshness.FreshnessCheckpoint,
    registry: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> tuple[tuple, SemanticCorpusContext] | None:
    """An ordinary event hit also requires its exact publication caption."""
    resident = _resident_corpus_entry(root, cache_key, registry, language)
    return resident[0] if resident is not None and resident[1] == checkpoint else None


def _store_resident_entry(
    root: Path,
    cache_key: tuple[str, str],
    registry: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
    *,
    writer_resolver: bool = False,
    writer_proof: tuple[Path, tuple[tuple, SemanticCorpusContext]] | None = None,
) -> tuple[tuple, SemanticCorpusContext] | None:
    """In store mode, the resident entry when the store and the disk both stand where it was built.

    The store's point and the inputs that shape the parse are in the configuration census. Every
    page commit moves the point, so a census that holds them equal needs no page body: the stored
    pages are those that the entry was built or advanced from. The point is the store revision with
    the S1 switch off (``advance_corpus_for_store_commit``), and the audit log's last row on its
    arm (``advance_corpus_to_audit_point``), which a derivation batch does not move.
    The files that the store does not own have no such revision, so a walk proves them. This needs no
    freshness registry: a store-mode watcher seeds none. A file's entry holds what its build reads of it
    besides its bytes (``_file_entry``), so a chmod or a new hard link fails the proof as an edit does.
    When the walk finds only such files changed, the entry advances by them (``_advance_unowned_files``).
    """
    share = _WRITER_CENSUS.get() if writer_resolver else None
    if _store_census_owns(root) is None:
        return None
    for _ in range(_CORPUS_SWAP_ATTEMPTS):
        resident = _resident_corpus_entry(root, cache_key, registry, language)
        if resident is None:
            return None
        entry = resident[0]
        # The entry and its configuration still match the resolver's proof. The first
        # eligible preflight consumes it. Creation revalidation and ordinary readers
        # take their own census.
        if writer_proof is not None and writer_proof[0] == root and writer_proof[1] is entry:
            return entry
        disk = _disk_page_census(root)
        if disk is None:
            # DEBUG, as the census logs its cause: a tree that holds an alias declines every lookup until it goes.
            log.debug("semantic corpus advance declined reason=%s", "census_unsafe")
            return None
        if disk != frozenset(item for item in entry[0] if item[1] == "f"):
            advanced = _advance_unowned_files(root, cache_key, entry, disk, registry, language)
            if advanced is None:
                with _CORPUS_CONTEXT_CACHE_LOCK:
                    replaced = _CORPUS_CONTEXT_CACHE.get(cache_key) is not entry
                if replaced:
                    continue
                return None
            entry = advanced
        break
    else:
        return None
    if share is not None:
        from .collection_store.preview import bound_writer

        if bound_writer(root) is not None:
            share.proof = (root, entry)
    return entry


@contextmanager
def _corpus_update_turn(root: Path, *, hook: bool = False) -> Iterator[None]:
    """The corpus update lock for an advance, except in a commit's ``hook`` or on the store thread.

    A wait on the store thread holds the save and every save behind it. The lock keeps readers from
    deriving one delta twice; it does not make a store-mode advance correct. An advance derives from
    an immutable entry and replaces it only while it is still the cached one, so a thread that loses
    derives again from the newer entry (``_CORPUS_SWAP_ATTEMPTS``).
    """
    from .collection_store import runtime

    if hook or runtime.on_store_thread(root):
        yield
        return
    with request_budget.locked(_CORPUS_CONTEXT_UPDATE_LOCK):
        yield


def _advance_unowned_files(
    root: Path,
    cache_key: tuple[str, str],
    entry: tuple[tuple, SemanticCorpusContext],
    disk: frozenset[_FileEntry],
    registry: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> tuple[tuple, SemanticCorpusContext] | None:
    """The resident ``entry`` advanced by the files that the store does not own whose walk moved, else None.

    ``disk`` is the walk that differed from the entry: a new or edited file of a script or an editor,
    or a view page that the store publishes. Each such file costs a page delta, where a decline sends
    the writer's resolver and the background builder to a read of every stored page. The new census
    keeps the walk's own entries, taken before the delta reads the files, so a file that changes after
    the walk differs again at the next walk and is read again.

    It declines, logging the reason, and the caller builds from nothing as before, when no page delta
    applies (``_markdown_census_delta``: a mode, link or owner change), more than
    ``_PAGE_DELTA_LIMIT`` files moved, the store, its configuration or the entry moved, the delta's
    locality is not provable, or a file cannot be read.
    """
    from .vault_store import read

    def declined(reason: str) -> None:
        log.info("semantic corpus advance declined reason=%s", reason)

    walked = tuple(sorted({*(item for item in entry[0] if item[1] != "f"), *disk}))
    changed = _markdown_census_delta(entry[0], walked)
    if changed is None:
        return declined("unowned_change_not_a_page_delta")
    if len(changed) > _PAGE_DELTA_LIMIT:
        return declined("too_many_pages_named")
    with _corpus_update_turn(root):
        with _CORPUS_CONTEXT_CACHE_LOCK:
            if _CORPUS_CONTEXT_CACHE.get(cache_key) is not entry:
                return declined("entry_replaced")
        # The configuration and the capture inventory's store witness read one store state.
        with read.snapshot(root) as view, read.pinned(root, view):
            if _config_census(root) != _stored_config_census(entry[0]):
                return declined("config_moved")
            try:
                context = _reconcile_markdown_delta(
                    root, entry[1], changed,
                    relation_definitions=registry, language=language, patch_only=True,
                )
            except Exception:  # noqa: BLE001 - the build from nothing reads the file again and raises its own error.
                log.info("semantic corpus advance declined reason=%s", "file_unreadable", exc_info=True)
                return None
        if context is None:
            return declined("delta_not_local")
        advanced = (walked, context)
        with _CORPUS_CONTEXT_CACHE_LOCK:
            if _CORPUS_CONTEXT_CACHE.get(cache_key) is not entry:
                return declined("entry_replaced")
            _CORPUS_CONTEXT_CACHE[cache_key] = advanced
            # A store-mode vault keeps no caption (`advance_corpus_for_store_commit`).
            _drop_corpus_caption_locked(cache_key)
    return advanced


def _bound_release_cache(root: Path):
    """The bound store writer's release cache, or None where no store writer is bound."""
    from .collection_store.preview import bound_writer

    writer = bound_writer(root)
    return None if writer is None else writer.handle.release_cache


def borrow_published_corpus(vault_root: Path) -> PublishedCorpusSnapshot | None:
    """Borrow an immutable generation without serializing readers behind its publisher."""
    root = Path(vault_root)
    if not corpus_context_cache_enabled():
        return None
    owned = _store_census_owns(root)
    checkpoint = None
    if owned is None:
        if not freshness.is_live(root, "vault"):
            return None
        checkpoint = freshness.consumer_checkpoint(root, "vault")
        if checkpoint.triple is None:
            return None

    cache_key = _corpus_cache_key(root)
    language = semantic_language_registry.core_registry()
    resident = _resident_corpus_entry(root, cache_key, relation_registry.core_registry(), language)
    if resident is None:
        return None
    entry, caption = resident
    if owned is None and caption != checkpoint:
        return None
    # Publishers replace immutable entries. Readers need only revalidate their selected generation.
    with _CORPUS_CONTEXT_CACHE_LOCK:
        if (
            _CORPUS_CONTEXT_CACHE.get(cache_key) is not entry
            or _CORPUS_CONTEXT_LANGUAGE_HASHES.get(cache_key)
            != f"{language.schema_version}:{language.content_hash}"
            or owned is None and _CORPUS_CONTEXT_EVENT_CHECKPOINTS.get(cache_key) != caption
        ):
            return None
    revision = None
    if owned is None or not _worker_writes():
        config = _config_census(root)
        if owned is not None:
            # With the switch off the census's point is the store revision that it proves.
            revision = _store_census_point(entry[0])
    else:
        from .vault_store import read

        # On the S1 arm the census's point is the audit log's, so the snapshot gives the revision.
        with read.snapshot(root) as view:
            config = _configuration_entries(root, owned, view)
            revision = view.revision
    if config != _stored_config_census(entry[0]):
        return None
    # Check after the cache identity: a publisher can advance events before replacing its entry.
    if owned is None:
        if (
            not freshness.is_live(root, "vault")
            or freshness.consumer_checkpoint(root, "vault") != checkpoint
        ):
            return None
    return PublishedCorpusSnapshot(entry[1], entry[0], checkpoint, owned, revision)


def borrow_capture_inventory(vault_root: Path):
    """Borrow complete raw metadata with an O(1) publisher-witness recheck."""
    from . import capture_inventory
    from .collection_store.views import store_identity
    from .vault_store import read

    root = Path(vault_root)
    if not corpus_context_cache_enabled():
        return None
    cache_key = _corpus_cache_key(root)
    resident = _resident_corpus_entry(root, cache_key, relation_registry.core_registry(), semantic_language_registry.core_registry())
    if resident is None:
        return None
    entry, _caption = resident
    inventory = entry[1].capture_inventory
    if (inventory is None or inventory.type_dependency is None or vocabulary_registry.dependency_unavailable(inventory.type_dependency)
            or note_types.Basis(root).loaded_dependency() != inventory.type_dependency):
        return None
    if inventory.store_identity is not None:
        with read.snapshot(root) as view:
            identity = store_identity(view.connection)
            witness = (identity["store_id"], identity["instance_id"], view.revision)
            if inventory.store_identity != witness:
                return None
            generation = hashlib.sha256(repr(witness).encode()).hexdigest()
    else:
        witness = capture_inventory.raw_witness(root)
        if witness is None or not witness.current(inventory.raw_stamp):
            return None
        generation = hashlib.sha256(repr(inventory.raw_stamp).encode()).hexdigest()
    with _CORPUS_CONTEXT_CACHE_LOCK:
        if _CORPUS_CONTEXT_CACHE.get(cache_key) is not entry:
            return None
    if _config_census(root) != _stored_config_census(entry[0]):
        return None
    if inventory.store_identity is None and not witness.current(inventory.raw_stamp):
        return None
    return inventory, generation


def publish_capture_inventory(root: Path, witness, *, census: bool = False, excluded=frozenset()) -> bool:
    """Publish raw-only deltas without admitting excluded pages to semantic fan-out."""
    from . import capture_inventory

    if capture_inventory.raw_witness(root) is not witness or not witness.live:
        return False
    if census:
        # A strict reconciliation is a new raw observation, including previously missed events.
        witness.withdraw()
    epoch, pending, seeded = witness.snapshot()
    try:
        cache_key = _corpus_cache_key(root)
        with _CORPUS_CONTEXT_CACHE_LOCK:
            entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
        if entry is None or _config_census(root) != _stored_config_census(entry[0]):
            witness.withdraw()
            return False  # The existing corpus warm owns cold work after lexical publication.
        if not census and not pending and seeded:
            if entry[1].capture_inventory is not None and witness.current(entry[1].capture_inventory.raw_stamp):
                return True
            witness.withdraw()
            epoch, pending, seeded = witness.snapshot()
            census = True
        with _CORPUS_CONTEXT_UPDATE_LOCK:
            with _CORPUS_CONTEXT_CACHE_LOCK:
                entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
            if entry is None or entry[1].capture_inventory is None:
                witness.withdraw()
                return False
            inventory, covered = capture_inventory.refreshed(root, entry[1].capture_inventory, pending,
                                                            census=census or not seeded, excluded=excluded)
            inventory = replace(inventory, raw_stamp=(witness.instance, epoch))
            context = replace(entry[1], capture_inventory=inventory)
            with _CORPUS_CONTEXT_CACHE_LOCK:
                if (_CORPUS_CONTEXT_CACHE.get(cache_key) is not entry
                        or capture_inventory.raw_witness(root) is not witness or not witness.live):
                    return False
                _CORPUS_CONTEXT_CACHE[cache_key] = (entry[0], context)
                witness.acknowledge(epoch, covered, seeded=census or not seeded)
        return True
    except Exception:  # noqa: BLE001 - raw proof failure never withdraws ordinary recall.
        witness.withdraw()
        log.warning("canonical raw inventory publication is incomplete")
        return False


def borrow_link_snapshot(
    vault_root: Path, *, declined: dict[str, int] | None = None
) -> tuple[LinkSnapshot | None, str | None]:
    """Lend the last published corpus generation to a link projector, or None with the reason it declined.

    Never builds, refreshes or waits on a build: the corpus lock is taken without
    blocking because a rebuild publishes while holding it, and a request thread
    must not queue behind that. An outside edit the watcher has seen but not yet
    published does not decline the borrow; the lender's answer is the last
    published generation, and the caller decides each page's existence and
    visibility live. In a store-mode vault the stored pages are proved current by the store's
    revision; the files that the store does not own are as of the last build or the last
    outside-change commit that moved it.

    The reason is the first one this borrow declined on, which `link_corpus_coming` reads.
    `declined` receives the same reason as one closed `declined_<reason>` counter, for telemetry.
    """
    reasons: list[str] = []

    def decline(reason: str) -> None:
        reasons.append(reason)
        if declined is not None:
            declined[f"declined_{reason}"] = 1

    root = Path(vault_root)
    if _store_census_owns(root) is not None:
        # A store-mode vault keeps no freshness registry live and drops the corpus event caption at
        # each commit on purpose, so the file-mode proof below can never hold. The store-mode proof
        # is the configuration census (it holds the store revision) and needs no walk or lock. It
        # proves the stored pages. The files that the store does not own are lent as of the last
        # build, like the pending outside edits that the file-mode borrow tolerates: the watcher's
        # importer commits each outside change to one (`StoreChange.refresh`), and that commit moves
        # this corpus (`advance_corpus_for_store_commit`, or `advance_corpus_to_audit_point` on the
        # S1 arm); every corpus build proves them by a walk.
        published = borrow_published_corpus(root)
        if published is None:
            decline(CORPUS_ABSENT)
            return None, CORPUS_ABSENT
        return _link_snapshot(published.corpus, published.corpus.identity_census._reference_owners), None
    if not _CORPUS_CONTEXT_UPDATE_LOCK.acquire(blocking=False):
        decline(LOCK_BUSY)
        return None, LOCK_BUSY
    try:
        snapshot = current_reference_identity_snapshot(
            root, on_decline=decline, tolerate_external_pending=True
        )
    finally:
        _CORPUS_CONTEXT_UPDATE_LOCK.release()
    if snapshot is None:
        return None, reasons[0] if reasons else None
    context = snapshot._cache_context_identity
    if not isinstance(context, SemanticCorpusContext):
        decline("context_unusable")
        return None, reasons[0]
    return _link_snapshot(context, snapshot.reference_owners), None


def _link_snapshot(
    context: SemanticCorpusContext, reference_owners: Mapping[str, tuple[str, ...]]
) -> LinkSnapshot:
    return LinkSnapshot(
        _WikilinkResolverView(
            full_paths=context.resolver_full_paths,
            kb_stripped=context.resolver_kb_stripped,
            stems=context.resolver_stems,
            titles=context.resolver_titles,
            candidates_by_key=context.resolver_candidates_by_key,
            link_index=context.resolver_link_index,
            rule_cache=context.obsidian_rule,
        ),
        reference_owners,
    )


def link_corpus_coming(vault_root: Path, declined: str | None) -> bool:
    """Whether the corpus that `borrow_link_snapshot` declined to lend, for the reason `declined`, is on its way.

    A bounded-latency reader, such as a Records query, goes without the corpus while one is
    coming, and walks the vault as before while none is. One is coming only when this call starts
    or joins the background warm that publishes it (`find.schedule_link_index_warm`): the borrow
    found the corpus absent, behind the vault's event checkpoint, or its lock held, this process
    keeps corpora in its cache, and the vault's change events are live. A lock holder may only be
    reading, so a held lock gets the warm too. Without the cache a warm keeps nothing, and without
    live events no published corpus can be borrowed. A store-mode vault gets no warm here: an
    ordinary store-mode worker never had one, and a promoted worker, whose registry a rebaseline
    left live, now matches it.
    """
    root = Path(vault_root)
    if not corpus_context_cache_enabled() or not find_corpus.file_events_serve(root, "vault"):
        return False
    if declined not in (CORPUS_ABSENT, CHECKPOINT_DIFFERS, LOCK_BUSY):
        return False
    return find_module.schedule_link_index_warm(root)


def _corpus_cache_key(root: Path) -> tuple[str, str]:
    return (
        os.path.normcase(str(root.resolve(strict=False))),
        os.path.normcase(str(vault.kb_root(root).resolve(strict=False))),
    )


# Who is asking for a corpus context. The corpus walk/build is the single
# most expensive shared step on both the read and the write path, and an
# aggregate duration cannot say whether a slow vault is slow for writers, for
# readers, or only during warm-up. A contextvar (not a parameter) because the
# attribution has to survive the several layers between an entrypoint and
# `_corpus_census` without changing any of their signatures.
_CALL_CONTEXT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "exomem_semantic_call_context", default="unknown"
)


def current_call_context() -> str:
    """The caller label attached to corpus metrics; ``"unknown"`` by default."""
    return _CALL_CONTEXT.get()


@contextmanager
def call_context(name: str) -> Iterator[None]:
    """Label every corpus metric emitted inside this block with ``name``."""
    token = _CALL_CONTEXT.set(str(name))
    try:
        yield
    finally:
        _CALL_CONTEXT.reset(token)


# A queued walk whose disposition no branch has claimed yet. Never a label:
# `_census_walk_log` resolves it on the way out, and how it resolves depends on
# whether the block finished or blew up.
_CENSUS_WALK_UNDECIDED = "__undecided__"


def _observe_census_walk(elapsed_ms: float, outcome: str) -> None:
    """One full `_corpus_census` stat-walk, labelled by what it decided.

    Guarded because two of the three call sites emit from a `finally` that may
    be unwinding a real corpus error; an instrument that raises there would
    replace the error the caller needs to see.
    """
    try:
        metrics.observe_duration_ms(
            "evermatter_corpus_census_walk_ms",
            elapsed_ms,
            {"caller": current_call_context(), "outcome": outcome},
        )
    except Exception:  # noqa: BLE001 - observability must never break a mutation
        log.debug("corpus census walk metric failed", exc_info=True)


def _timed_corpus_census(root: Path, outcome: str) -> tuple | None:
    """A census walk whose disposition is already known when it starts.

    For walks taken with NO corpus cache lock held. Under a lock, use
    `_census_walk_log` + `_deferred_corpus_census` instead.
    """
    started = time.perf_counter()
    try:
        return _corpus_census(root)
    finally:
        _observe_census_walk((time.perf_counter() - started) * 1000.0, outcome)


@contextmanager
def _census_walk_log() -> Iterator[list[list]]:
    """Queue census-walk timings; emit them once the caller's locks are gone.

    `metrics.observe_duration_ms` takes the metrics registry lock. Calling it
    while `_CORPUS_CONTEXT_UPDATE_LOCK`/`_CORPUS_CONTEXT_CACHE_LOCK` is held
    would let the instrument widen the very critical section it is measuring —
    and this cache is contended by every reader and writer at once. Entries are
    mutable `[elapsed_ms, outcome]` pairs so a walk whose disposition is only
    settled several branches later can be corrected in place. Because this
    context manager is entered OUTSIDE the locks, its exit runs after they have
    all released, including on the `return`s taken from inside them.

    An entry still `_CENSUS_WALK_UNDECIDED` at exit is resolved by HOW the block
    ended: falling out cleanly means no cached state answered the walk, so a
    rebuild is what it bought; unwinding on an exception means nobody ever got
    to use it, and reporting that as a rebuild would invent work that never
    happened. Explicitly-set outcomes are left alone — a confirmation census
    that completed really was a census, whatever failed afterwards.
    """
    sink: list[list] = []
    unresolved = "rebuild"
    try:
        yield sink
    except BaseException:
        unresolved = "aborted"
        raise
    finally:
        for elapsed_ms, outcome in sink:
            _observe_census_walk(
                elapsed_ms,
                unresolved if outcome == _CENSUS_WALK_UNDECIDED else outcome,
            )


def _deferred_corpus_census(root: Path, sink: list[list], outcome: str) -> tuple | None:
    """A census walk taken under a lock; its metric is queued, not emitted."""
    started = time.perf_counter()
    try:
        return _corpus_census(root)
    finally:
        sink.append([(time.perf_counter() - started) * 1000.0, outcome])


def _config_inputs(root: Path) -> tuple[Path, ...]:
    """The non-Markdown files whose bytes shape parsed corpus structure."""
    return (
        access.access_config_path(root),
        # Parsed structure records the owner's compiled eligibility.
        note_types.overlay_path(root),
    )


_markdown_name = vault.is_markdown_name


_FileEntry = tuple[str, str, int, int, int, int, int, int]


def _file_entry(rel: str, info: os.stat_result) -> _FileEntry:
    """The census entry of a Markdown file, from the one ``lstat`` that the walk takes of it.

    Size and mtime say that its bytes may have changed. The mode (type and permission bits), the link
    count and the owner say what a build makes of it: the vault walk leaves out a file that has another
    hard link, and a page that the process cannot read has no title. A chmod, a link or a chown moves
    neither size nor mtime. An access-control list or a security label is in no stat result, so no entry
    carries it.

    The link count is the one that the vault walk's rule reads (``lstat``), so a walk and a patch record
    the same entry for the same file on every platform. A directory entry's own stat would not do: it
    withholds the link count (zero) on Windows.
    """
    return (rel, "f", info.st_size, info.st_mtime_ns, info.st_mode, info.st_nlink, info.st_uid, info.st_gid)


def _lstat_is_page_file(info: os.stat_result) -> bool:
    """Whether an ``lstat`` result is a file that the vault walk can yield: regular, and no link or reparse point.

    The walk (``vault._walk_vault_md_entry``) judges each entry by ``lstat`` and leaves out a link, whatever it
    points to. A census that followed links would hold the stats of the target and miss the swap of a file for a
    link to a copy with the same stats, which a build over the disk then leaves out.
    """
    return stat.S_ISREG(info.st_mode) and not vault._is_reparse(info)


def _listing_is_reparse_folder(child: os.DirEntry) -> bool:
    """Whether a listed folder is a reparse point, which the vault walk leaves out as it does a link.

    ``DirEntry.is_dir(follow_symlinks=False)`` reads a Windows junction as a folder, and ``is_symlink()`` is false
    for it, so the listing's type alone would enter it. Only Windows stat results carry ``st_file_attributes``
    (``os.stat_result`` has no such field elsewhere), and the listing supplies them with no further call; a POSIX
    folder is judged by the listing's type alone, with no stat. The rule is the one that the walk and the page
    check apply (``vault._is_reparse``).
    """
    return hasattr(os.stat_result, "st_file_attributes") and vault._is_reparse(child.stat(follow_symlinks=False))


def _disk_page_census(root: Path) -> frozenset[_FileEntry] | None:
    """Stat census of every Markdown file that ``build_corpus_context`` reads from the disk.

    Mirrors both production walks — ``_build_identity_census`` (every canonical
    ``.md`` under the KB, refusing filesystem aliases) and ``vault.walk_vault_md``
    (the full vault minus skip dirs and sync-conflict copies). In store mode both
    walks leave out the stored pages, whose files are projections: the folders that
    the store owns are listed by name only, and a path that the store holds is judged
    by its string, with no stat. Returns ``None`` when the tree cannot be fingerprinted
    safely; callers must then build uncached so the build path surfaces its own safety
    errors.
    """
    request_budget.checkpoint()
    entries: set[_FileEntry] = set()
    kb = vault.kb_root(root)
    owned = _store_census_owns(root)

    def strict_name(folder: find_corpus.WalkFolder, name: str, directory: bool) -> bool:
        # Mirror of _build_identity_census: every canonical entry under KB,
        # alias-free. Closed runtime namespaces are never knowledge inputs.
        if owned is not None and owned(folder.below + name):
            return False
        if _prune_identity_census_name(name, at_kb_root=folder.top):
            return False
        # Filter a file BEFORE the stat -- the half of #528 that fixed
        # `_build_identity_census` but never reached this mirror. The
        # managed root also holds SQLite's transient sidecars
        # (`.embeddings.sqlite-wal`, `-shm`), created and dropped as
        # connections open and close. They are not census input, so
        # statting them bought nothing and cost a race: one vanishing
        # between the listing and the stat raised FileNotFoundError, which
        # the handler below turns into a census of `None` -- degrading
        # every caller to an uncached full build (#561). A folder entry, a
        # link included, is always stat'ed, so an alias meets the kind test
        # whatever its name looks like.
        return directory or _markdown_name(name)

    def strict_kind(_entry: find_corpus.WalkEntry, info: os.stat_result) -> str | None:
        # Alias refusal applies to EVERY entry that the name rule admits, exactly as
        # in the walk this mirrors: an aliased subtree can hide or duplicate pages.
        # A page, the common entry, is tested first.
        if stat.S_ISREG(info.st_mode) and not vault._is_reparse(info):
            return "md"
        if stat.S_ISDIR(info.st_mode) and not vault._is_reparse(info):
            return "dir"
        raise _CensusUnsafe

    def strict_listed(item: os.DirEntry) -> str:
        # `strict_kind` for a folder that the listing types as a directory, which is no link.
        if _listing_is_reparse_folder(item):
            raise _CensusUnsafe
        return "dir"

    def loose_name(folder: find_corpus.WalkFolder, name: str, directory: bool) -> bool:
        # Mirror of vault.walk_vault_md: skip dirs and sync-conflict copies.
        if owned is not None and owned(folder.below + name):
            return False
        if directory:
            return not vault.in_excluded_scan_dir(folder.below + name)
        return _markdown_name(name) and ".sync-conflict-" not in name

    def loose_kind(_entry: find_corpus.WalkEntry, info: os.stat_result) -> str | None:
        # It leaves out every link or reparse point, a folder or a page, as the `lstat` rule of walk_vault_md does.
        if _lstat_is_page_file(info):
            return "md"
        return "dir" if stat.S_ISDIR(info.st_mode) and not vault._is_reparse(info) else None

    def loose_listed(item: os.DirEntry) -> str | None:
        # `loose_kind` for a folder that the listing types as a directory, which is no link.
        return None if _listing_is_reparse_folder(item) else "dir"

    def refuse(_where: object, error: OSError) -> None:
        raise error

    def loose_stat_error(entry: find_corpus.WalkEntry, error: OSError) -> None:
        # A `.md` that vanishes between the listing and the stat fails closed in the strict walk,
        # unlike in `_build_identity_census`, which skips it: that walk reports a snapshot, and this
        # one is a cache key, where `None` costs one uncached build but silently omitting a page
        # could vouch for a cached context the corpus no longer matches. The loose walk has always
        # left out a page that vanished in that window, and a folder that vanished fails closed.
        if isinstance(error, FileNotFoundError) and not entry.folder:
            return
        raise error

    # The strict walk's page stats, by path. The loose walk crosses the managed root again, and judges a page that
    # the strict walk took by the same `lstat`, so the census holds one stat of each page.
    taken: dict[str, os.stat_result] = {}

    def walk(anchor: Path, prefix: str, rule: find_corpus.EntryRule, on_stat_error, *, strict: bool) -> None:
        # From a stack, which keeps one folder open: the census is a set and needs no walk order.
        pages = find_corpus.walk_tree(
            anchor,
            rule,
            prefix=prefix,
            stacked=True,
            taken=None if strict else taken,
            checkpoint=request_budget.checkpoint,
            on_list_error=refuse,
            on_stat_error=on_stat_error,
        )
        for entry, info in pages:
            entries.add(_file_entry(entry.rel, info))
            if strict:
                taken[entry.path] = info

    try:
        try:
            kb_info = kb.lstat()
        except FileNotFoundError:
            kb_info = None
        if kb_info is not None:
            # A KB root that is an alias makes the identity census raise; the
            # census must refuse to vouch for that tree rather than mask it.
            if not stat.S_ISDIR(kb_info.st_mode) or vault._is_reparse(kb_info):
                raise _CensusUnsafe
            # In a `root` vault this path is ".". As a prefix it would spell a page "./x", which no reader of the
            # census asks for and the ownership test takes for a dot folder, so each stored page counted as unowned.
            prefix = kb.relative_to(root).as_posix()
            rule = find_corpus.EntryRule(strict_name, strict_kind, listed=strict_listed)
            walk(kb, "" if prefix == "." else prefix, rule, refuse, strict=True)
        rule = find_corpus.EntryRule(loose_name, loose_kind, listed=loose_listed)
        walk(root, "", rule, loose_stat_error, strict=False)
    except _CensusUnsafe:
        # A deliberate refusal: the tree holds an alias or a nonregular page.
        log.debug("corpus census refused an unsafe tree at %s", root)
        return None
    except (OSError, ValueError):
        # Anything else -- and the two used to be indistinguishable in
        # production, so a vanished sidecar and a genuine refusal looked the
        # same from the outside (#561).
        log.debug("corpus census could not read %s", root, exc_info=True)
        return None
    return frozenset(entries)


def _corpus_census(root: Path) -> tuple | None:
    """Stat census of every filesystem input ``build_corpus_context`` reads.

    The Markdown files of the disk (``_disk_page_census``), and the non-Markdown inputs in
    ``_config_inputs``: ``_access.yaml`` (page eligibility via ``access.access_tier``) and
    the selected note-type overlay (the owner's compiled eligibility). In store mode
    each stored page that a cold build reads has its store row's entry instead of its
    file's. Returns ``None`` when the tree cannot be fingerprinted safely; callers must
    then build uncached so the build path surfaces its own safety errors.
    """
    request_budget.checkpoint()
    disk = _disk_page_census(root)
    if disk is None:
        return None
    entries = set(disk)
    owned = _store_census_owns(root)
    try:
        if owned is None:
            config = _config_census(root)
        else:
            from .vault_store import read

            # One snapshot: the revision entry vouches for no page that a later commit changed.
            with read.snapshot(root) as view:
                entries.update(_stored_page_census(root, view))
                config = _configuration_entries(root, owned, view)
        if config is None:
            raise OSError("the semantic configuration inputs could not be read")
        entries.update(config)
    except (OSError, ValueError):
        log.debug("corpus census could not read %s", root, exc_info=True)
        return None
    return tuple(sorted(entries))


def _relation_review_census(root: Path) -> tuple | None:
    """Stat census of relation-review artifacts and lifecycle sidecars.

    ``_corpus_census`` only tracks ``.md`` files, so the JSON review
    artifacts (``relation_review.review_artifact_path``) and lifecycle
    decision/prepared sidecars (``lifecycle_decision_path``,
    ``lifecycle_prepared_path``) under ``<KB>/_Schema/relation-reviews/`` are
    otherwise invisible to a census-based reuse token. Mirrors the
    alias-refusal safety rule of the strict corpus walk. Returns ``None``
    when the tree cannot be fingerprinted safely.
    """
    entries: set[tuple[str, str, int, int]] = set()
    directory = vault.kb_root(root) / "_Schema" / "relation-reviews"

    def walk(current: Path) -> None:
        try:
            children = list(os.scandir(current))
        except FileNotFoundError:
            return
        for child in children:
            path = Path(child.path)
            info = child.stat(follow_symlinks=False)
            if child.is_symlink() or vault._is_reparse(info):
                raise _CensusUnsafe
            if stat.S_ISDIR(info.st_mode):
                walk(path)
                continue
            if not stat.S_ISREG(info.st_mode):
                raise _CensusUnsafe
            entries.add((path.relative_to(root).as_posix(), "f", info.st_size, info.st_mtime_ns))

    try:
        walk(directory)
    except (_CensusUnsafe, OSError, ValueError):
        return None
    return tuple(sorted(entries))


def corpus_validity_token(
    root: Path,
    *,
    corpus_census: tuple | None = None,
    status_dependencies: tuple[tuple[str, str], ...] | None = None,
    definitions: tuple[instances.PageDefinitions, ...] = (),
    entry_store_identity: StoreIdentity | None = None,
) -> tuple | None:
    """Stable identity for narrow-boundary preflight reuse.

    Combines ``_corpus_census`` (every corpus/config input
    ``build_corpus_context`` reads) with ``_relation_review_census`` (the
    review-artifact and lifecycle-sidecar inputs the plain corpus census
    does not cover). ``definitions`` are the selected vocabulary witnesses
    the verdict used; the boundary re-admits each one, as it does the
    lifecycle status dependencies. ``None`` means some input cannot be
    censused cheaply; callers must then always revalidate rather than reuse
    a pre-boundary result.

    Pass ``corpus_census`` to reuse a census that was just walked (e.g. the
    one ``build_corpus_context`` validated its cache with) instead of paying
    a second stat-walk — at thousands of pages the walk dominates write
    latency, and the CI write-latency gate holds preflight to one walk total.

    ``entry_store_identity`` is the store's identity as ``entry_store_identity`` read it at the write's
    entry, before the verdict read the corpus. A store-mode stamp stands on it and on no census, because a
    census read after the verdict (a fresh walk, or one that another build left in the cache) can stand at
    a later store revision than the verdict and would admit a verdict that a commit has outdated.
    """
    from .governance import egress

    # The token discloses nothing, so it asks only whether the caller is restricted, not the
    # aggregate's proof that every projected view is current: the corpus build's release filter
    # already withheld an unproven view from the verdict this token lets the commit reuse.
    if status_dependencies is None or egress.caller_restricted(root):
        return None
    basis = lifecycle_statuses.Basis(root)
    if not all(basis.matches(dependency) for dependency in status_dependencies):
        return None
    if not all(witness.current(root) for witness in definitions):
        return None
    corpus = (
        corpus_census
        if corpus_census is not None
        else _timed_corpus_census(root, "census")
    )
    if corpus is None:
        return None
    # A store-mode verdict stands on the store's state, not on a walk of the review files that project it.
    review = entry_store_identity if entry_store_identity is not None else _relation_review_census(root)
    if review is None:
        return None
    return (corpus, review, status_dependencies, definitions)


def cached_corpus_census(root: Path) -> tuple | None:
    """The census stored with the current cached corpus context — no walk.

    Only meaningful immediately after a ``build_corpus_context`` call on the
    same root: the walk that validated (or populated) the cache entry is the
    census returned here. ``None`` when nothing is cached."""
    try:
        cache_key = _corpus_cache_key(root)
    except Exception:  # noqa: BLE001 - an unkeyable root simply has no cache
        return None
    with _CORPUS_CONTEXT_CACHE_LOCK:
        entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
    return entry[0] if entry is not None else None


def page_definitions_witnesses(*states: Any) -> tuple[instances.PageDefinitions, ...]:
    """The selected vocabulary definitions these page states were judged with."""
    return tuple(state.definitions for state in states if state is not None and state.definitions is not None)


def validity_stamp_current(
    root: Path, stamp: tuple | None, *, commit_generation: int | None
) -> bool:
    """In-boundary admission check for a captured validity stamp.

    ``stamp`` is ``(corpus_validity_token, entry_commit_generation)``. In file
    mode the boundary commit-generation (bumped on every mutation-guard exit)
    proves no governed writer committed since the generation was captured, and
    the fresh review-artifact census (O(sidecars)) covers the sidecar inputs.
    In store mode the stamp holds the store's revision and its registry and
    policy identities (``StoreIdentity``) as the write read them at its entry,
    and one read of them (O(1)) proves that no commit, derivation or registry
    pass has landed since the write began. This replaces the in-boundary corpus
    stat-walk, whose cost grows with the vault's page count. External
    (non-governed) edits are outside this check — the same protections the wide
    boundary relied on (path guards, ``create_only``, target freshness) still
    apply at write time.
    """
    from .governance import egress

    # As in `corpus_validity_token`: a restricted caller reuses nothing, and the owner's check walks no view.
    if stamp is None or egress.caller_restricted(root):
        return False
    sc_token, captured_generation = stamp
    if sc_token is None or len(sc_token) != 4:
        return False
    on_store = isinstance(sc_token[1], StoreIdentity)
    # A store-mode stamp is admitted by the store alone (below), so a generation that other writers
    # moved, or one that cannot be read, says nothing about it.
    if not on_store and (
        commit_generation is None
        or captured_generation is None
        or commit_generation != captured_generation
    ):
        return False
    basis = lifecycle_statuses.Basis(root)
    if not all(basis.matches(dependency) for dependency in sc_token[2]):
        return False
    # A hand edit of an overlay or binding moves no commit generation.
    if not all(witness.current(root) for witness in sc_token[3]):
        return False
    if on_store:
        return _store_identity_current(root, sc_token[1])
    fresh_review = _relation_review_census(root)
    return fresh_review is not None and fresh_review == sc_token[1]


#: The census entry that stands for the store at one revision. A path never starts with "<", so it
#: names no file. Every commit moves it, so a context that no file event reported still fails the
#: event-hit proof; the stored pages' own entries then name the pages that the commits changed.
_STORE_CENSUS_MARKER = "<store>"
#: The kind of a stored page's census entry, ``(path, "p:" + sha256, size, 0)``. A page parses from
#: its path and its bytes, so the store's hash of those bytes stands for it. The projector moves a
#: stored page's mtime when it writes the file, so the file entry's size and mtime would not do.
_STORED_PAGE_KIND = "p:"


def _store_census_owns(root: Path) -> Callable[[str], bool] | None:
    """In store mode, the test for a path that the store holds the page of; else None.

    A stored page's file is a projection that may trail the store, so the census never stats it:
    its entry is the store's row (``_stored_page_census``).
    """
    from .vault_store import ownership

    if not find_corpus.store_serves(root):
        return None
    return ownership.page_classifier()


def _is_page_entry(entry: tuple) -> bool:
    """Whether a census entry describes one page: a file ("f") or a stored page."""
    kind = entry[1]
    return kind == "f" or kind.startswith(_STORED_PAGE_KIND)


def _worker_writes() -> bool:
    """Whether this process runs the S1 arm (``runtime.worker_writes_enabled``)."""
    from .collection_store import runtime

    return runtime.worker_writes_enabled()


def _without_commit_point(entries: tuple) -> tuple:
    """The census without the store's point, to compare the other inputs.

    With the S1 switch off it drops the whole store entry, as before the change. On the S1 arm it
    keeps the store's lineage in that entry, so another store's census never compares equal.
    """
    if not _worker_writes():
        return tuple(entry for entry in entries if entry[0] != _STORE_CENSUS_MARKER)
    return tuple((*entry[:2], 0, *entry[3:]) if entry[0] == _STORE_CENSUS_MARKER else entry
                 for entry in entries)


def _stored_identity_member(split: Callable[[str], str | None], rel: str) -> bool:
    """Whether the identity census admits the stored page at ``rel``: a managed root Markdown page
    that the walk's name rules, applied to each of its folder and file names, do not prune.

    ``split`` is ``managed_splitter()``, read once by a caller that judges many pages.
    """
    below = split(rel)
    if below is None or PurePosixPath(rel).suffix.casefold() != ".md":
        return False
    folder, _, name = below.rpartition("/")
    return not _pruned_identity_folder(folder, managed_state()) and not _prune_identity_census_name(
        name, at_kb_root=not folder
    )


@functools.lru_cache(maxsize=4096)
def _pruned_identity_folder(folder: str, _managed: tuple[str, tuple[str, ...]]) -> bool:
    """Whether the identity census prunes a folder of the managed root ("" is the folder itself).

    A census judges each stored page by its folder, and many pages share a folder. The answer depends
    only on the folder and on the managed root's state, which the key carries (`kbdir.managed_state`).
    """
    return bool(folder) and any(
        _prune_identity_census_name(name, at_kb_root=depth == 0)
        for depth, name in enumerate(folder.split("/"))
    )


def _stored_page_is_input(split: Callable[[str], str | None], rel: str) -> bool:
    """Whether a cold build reads the stored page at ``rel``: as an identity, as a page of the vault
    corpus, or as the owner of a reference."""
    if _stored_identity_member(split, rel) or _is_reference_only_path(rel):
        return True
    from .vault_store import read

    return read.corpus_member(rel, "vault")


def _decode_stored_identity_source(root: Path, rel: str, body: bytes) -> str:
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError as error:
        raise _unreadable_identity_page(root, rel, root / rel) from error


def _stored_corpus_source(
    root: Path, split: Callable[[str], str | None], rel: str, body: bytes,
) -> tuple[str | None, bool]:
    """Return the identity source and whether the resolver also indexes this stored page."""
    from .vault_store import read

    source = (
        _decode_stored_identity_source(root, rel, body)
        if _stored_identity_member(split, rel)
        else None
    )
    return source, read.corpus_member(rel, "vault")


def _stored_page_entry(meta: Any) -> tuple[str, str, int, int]:
    return (meta.path, _STORED_PAGE_KIND + meta.sha256, meta.size, 0)


def _stored_page_census(root: Path, view: Any) -> list[tuple[str, str, int, int]]:
    """The census entry of each stored page that a cold build reads, from one store snapshot."""
    split = managed_splitter()
    entries = []
    for meta in view.pages():
        request_budget.checkpoint()
        if _stored_page_is_input(split, meta.path):
            entries.append(_stored_page_entry(meta))
    return entries


def _config_census(root: Path) -> tuple[tuple[str, str, int, int], ...] | None:
    """O(1) freshness stamp for non-Markdown semantic inputs.

    In store mode it also holds the store's point, so a commit that a file event never reports
    still retires a cached context. The point is the store revision with the S1 switch off, and the
    audit log's last row with the store's lineage on the S1 arm (``_configuration_entries``).
    """
    owned = _store_census_owns(root)
    if owned is None:
        return _configuration_entries(root, None, None)
    from .vault_store import read

    with read.snapshot(root) as view:
        return _configuration_entries(root, owned, view)


def _configuration_entries(
    root: Path, owned: Callable[[str], bool] | None, view: Any, *, verdict: bool = False,
) -> tuple[tuple[str, str, int, int], ...] | None:
    """The structural parser reads core registries and the explicit inputs in `_config_inputs`.

    The overlay revisions guard write verdicts. The worker's structural corpus reads neither
    the selected relations (enrichment checks those) nor the rows of the registry pass.
    """
    entries: list[tuple[str, str, int, int]] = []
    if view is not None:
        from .vault_store import rederive

        if _worker_writes():
            from .collection_store.views import store_identity

            # A derivation batch moves the revision and writes no audit row. Every commit that
            # changes a page's bytes writes one, whichever writer of this store made it.
            store = store_identity(view.connection)
            lineage = f"r:{store['store_id']}:{store['instance_id']}"
            entries.append((_STORE_CENSUS_MARKER, lineage, view.audit_point(), 0))
        else:
            entries.append((_STORE_CENSUS_MARKER, "r", view.revision, 0))
        if verdict or not _worker_writes():
            recorded = rederive.recorded_revisions(view.connection)
            for key in sorted(recorded):
                value = recorded[key]
                entries.append(
                    (f"<store:{key}>", "absent", -1, -1)
                    if value is None
                    else (f"<store:{key}>", "cfg:" + value, 0, 0)
                )
    try:
        for extra in _config_inputs(root):
            marker = extra.relative_to(root).as_posix()
            if owned is not None and owned(marker):
                # A stored input is the store's row; its file is a projection that may trail it.
                meta = view.page_meta(marker)
                entries.append(
                    (marker, "absent", -1, -1)
                    if meta is None
                    else (marker, "cfg:" + meta.sha256, meta.size, 0)
                )
                continue
            try:
                info = extra.stat()
            except FileNotFoundError:
                entries.append((marker, "absent", -1, -1))
            else:
                entries.append((marker, _config_kind(root, extra), info.st_size, info.st_mtime_ns))
    except (OSError, ValueError):
        return None
    return tuple(sorted(entries))


def _config_kind(root: Path, extra: Path) -> str:
    """The access policy is a security boundary that parse-time eligibility
    reads, so it is keyed by content, never by size and mtime alone."""
    if extra == access.access_config_path(root):
        return "cfg:" + access.policy_fingerprint(root)
    return "cfg"


#: The last census that ``_stored_config_census`` filtered, with its result. One slot replaced as one
#: tuple, so a reader on another thread sees a whole pair. It is dropped with the cached corpora.
_FILTERED_CENSUS: tuple[tuple, tuple] | None = None


def _stored_config_census(census: tuple) -> tuple:
    """The entries of ``census`` that are not pages.

    A census holds one entry for each page, and every read that borrows the published corpus asks for
    this. A census is immutable, so the answer for the same object is kept instead of filtered again.
    """
    global _FILTERED_CENSUS
    kept = _FILTERED_CENSUS
    if kept is not None and kept[0] is census:
        return kept[1]
    config = tuple(entry for entry in census if not _is_page_entry(entry))
    _FILTERED_CENSUS = (census, config)
    return config


@dataclass(frozen=True, slots=True)
class StoreIdentity:
    """The state of a store-mode vault that a verdict was judged against: the store's revision, its
    recorded registry revisions, and the configuration inputs (the access policy and the overlay) as
    ``_configuration_entries`` reads them. It stands in a validity stamp where file mode keeps a walk
    of the review files."""

    entries: tuple
    #: The store revision itself. On the S1 arm the entries hold the audit point, which a derivation
    #: batch does not move, so the stamp keeps the revision to stay as strict as before.
    revision: int


def entry_store_identity(root: Path) -> StoreIdentity | None:
    """The identity of a store-mode vault as a write begins, or None for a vault in file mode.

    Read at the write's entry, as the boundary's commit generation is, so that a commit landing while the
    verdict is built moves the store past it and the stamp goes stale. An unreadable store reads as None,
    which leaves the write the stamp that the commit generation guards.
    """
    from .collection_store import connection
    from .vault_store import read

    owned = _store_census_owns(root)
    if owned is None:
        return None
    try:
        with read.snapshot(root) as view:
            entries = _configuration_entries(root, owned, view, verdict=True)
            return None if entries is None else StoreIdentity(entries, view.revision)
    except (connection.CollectionStoreError, OSError, ValueError):
        return None


def _store_identity_current(root: Path, identity: StoreIdentity) -> bool:
    """Whether the store, read now, still stands where the identity says: the revision and the
    registry and policy entries are equal. Any doubt (a store that is not active, an unreadable
    input) is a stale stamp, and the verdict is judged again in full."""
    from .collection_store import connection
    from .vault_store import read

    owned = _store_census_owns(root)
    if owned is None:
        return False
    try:
        # Not the request's own snapshot: that one stands at the preflight's revision.
        with read.snapshot(root, join_request=False) as view:
            return (
                view.revision == identity.revision
                and _configuration_entries(root, owned, view, verdict=True) == identity.entries
            )
    except (connection.CollectionStoreError, OSError, ValueError):
        return False


def _patch_markdown_census(
    root: Path,
    census: tuple,
    *,
    changed_paths: tuple[str, ...],
    deleted_paths: tuple[str, ...],
) -> tuple:
    entries = {str(entry[0]): entry for entry in census}
    for rel_path in deleted_paths:
        entries.pop(rel_path, None)
    owned = _store_census_owns(root)
    stored = tuple(rel for rel in changed_paths if owned is not None and owned(rel))
    if stored:
        from .vault_store import read

        # The store's row, as the walk gives it; the revision entry stays, because these events
        # name only some of the commits that may have moved it.
        split = managed_splitter()
        with read.snapshot(root) as view:
            metas = view.page_metas(stored)
        for rel_path in stored:
            meta = metas.get(rel_path)
            if meta is None or not _stored_page_is_input(split, rel_path):
                entries.pop(rel_path, None)
            else:
                entries[rel_path] = _stored_page_entry(meta)
    for rel_path in changed_paths:
        if rel_path in stored:
            continue
        path = root / rel_path
        try:
            info = path.lstat()
        except FileNotFoundError:
            entries.pop(rel_path, None)
        else:
            # What the walk does with the path: a link, a folder or another file type has no entry.
            if _lstat_is_page_file(info):
                entries[rel_path] = _file_entry(rel_path, info)
            else:
                entries.pop(rel_path, None)
    return tuple(sorted(entries.values()))


def _registries_match_disk(
    root: Path,
    relation_definitions: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> bool:
    """Whether supplied inputs match the shared core-only structural producer."""
    try:
        disk_registry = relation_registry.core_registry()
        disk_language = semantic_language_registry.core_registry()
    except Exception:  # noqa: BLE001 — unreadable registry state: never cache
        return False
    return (disk_registry.core_version, disk_registry.extension_hash) == (
        relation_definitions.core_version,
        relation_definitions.extension_hash,
    ) and (disk_language.schema_version, disk_language.content_hash) == (
        language.schema_version,
        language.content_hash,
    )


def _markdown_census_delta(before: tuple, after: tuple) -> tuple[str, ...] | None:
    """Return changed Markdown paths, or ``None`` for a non-page delta.

    Census entries are ``(path, kind, size, mtime_ns, ...)``; a file's carry its mode, link count and
    owner after those (``_file_entry``). A removed path only
    exists in ``before`` and an added path only in ``after``; both remain safe
    incremental page changes when their surviving entry is a page's
    (``_is_page_entry``). The store revision names no page: the stored pages'
    entries say what its move changed, so it is no delta of its own. A file whose mode, links or owner
    moved is none either: a delta reads bytes, and cannot tell whether the walk still admits the file
    or whether the process can still read it, as the build from nothing does.
    """
    before_by_path = {str(entry[0]): entry for entry in _without_commit_point(before)}
    after_by_path = {str(entry[0]): entry for entry in _without_commit_point(after)}
    changed = tuple(
        sorted(
            path
            for path in before_by_path.keys() | after_by_path.keys()
            if before_by_path.get(path) != after_by_path.get(path)
        )
    )
    for path in changed:
        old = before_by_path.get(path)
        new = after_by_path.get(path)
        if (old is not None and not _is_page_entry(old)) or (
            new is not None and not _is_page_entry(new)
        ):
            return None
        if old is not None and new is not None and old[1] == new[1] == "f" and old[4:] != new[4:]:
            return None
    return changed


def _identity_guarded_delta_source(root: Path, rel_path: str) -> str | None:
    """Read one KB Markdown delta under the full census' alias policy."""
    kb = vault.kb_root(root)
    try:
        kb_info = kb.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_ROOT_UNREADABLE",
            "managed root is unavailable for identity census",
        ) from error
    if (
        not stat.S_ISDIR(kb_info.st_mode)
        or stat.S_ISLNK(kb_info.st_mode)
        or vault._is_reparse(kb_info)
    ):
        raise activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_UNSAFE_ROOT",
            "managed root is unsafe for identity census",
        )

    source_path = root / rel_path
    try:
        leaf_info = source_path.lstat()
    except FileNotFoundError:
        try:
            vault.PathGuard.capture(root, rel_path, leaf_policy="absent")
        except vault.PathGuardError as error:
            code = (
                "IDENTITY_CENSUS_UNSAFE_ENTRY"
                if error.code in {"PATH_GUARD_ROOT", "PATH_GUARD_UNSAFE"}
                else "IDENTITY_CENSUS_ENTRY_UNREADABLE"
            )
            raise activation_manifest.ActivationManifestError(
                code,
                f"could not safely inspect stable identity at {rel_path}",
            ) from error
        return None
    except OSError as error:
        raise activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_ENTRY_UNREADABLE",
            "could not inspect a stable-identity census entry",
        ) from error
    if stat.S_ISLNK(leaf_info.st_mode) or vault._is_reparse(leaf_info):
        raise activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_UNSAFE_ENTRY",
            "stable-identity census contains a filesystem alias",
        )
    if not stat.S_ISREG(leaf_info.st_mode):
        raise activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_NONREGULAR_MARKDOWN",
            "stable-identity census contains nonregular Markdown",
        )
    try:
        guard = vault.PathGuard.capture(root, rel_path, leaf_policy="stable")
    except vault.PathGuardError as error:
        code = (
            "IDENTITY_CENSUS_UNSAFE_ENTRY"
            if error.code in {"PATH_GUARD_ROOT", "PATH_GUARD_UNSAFE"}
            else "IDENTITY_CENSUS_ENTRY_UNREADABLE"
        )
        raise activation_manifest.ActivationManifestError(
            code,
            f"could not safely inspect stable identity at {rel_path}",
        ) from error
    try:
        source = _read_corpus_source(root, source_path)
        guard.recheck(root)
    except (OSError, UnicodeDecodeError, vault.PathGuardError) as error:
        governed_writable = (
            activation.is_managed_governed_path(root, source_path)
            and access.access_tier(root, rel_path) == access.TIER_READ_WRITE
        )
        code = (
            activation_manifest.MANIFEST_PAGE_UNREADABLE
            if governed_writable
            else activation_manifest.CENSUS_PAGE_UNREADABLE
        )
        raise activation_manifest.ActivationManifestError(
            code,
            f"could not safely inspect stable identity at {rel_path}",
        ) from error
    return source


def _reconcile_markdown_delta(
    root: Path,
    context: SemanticCorpusContext,
    changed_paths: tuple[str, ...],
    *,
    relation_definitions: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
    patch_only: bool = False,
    collect_relations: set[str] | None = None,
) -> SemanticCorpusContext | None:
    """Apply current Markdown bytes to an already-materialized context.

    With ``patch_only`` a delta whose locality is not provable returns None, where otherwise the
    whole corpus is derived: a caller that must stay cheap leaves that derivation to its next reader.

    The stable-identity census intentionally covers every canonical Markdown
    file under the KB, including scan-excluded paths. Closed runtime namespaces
    remain excluded. The semantic page map mirrors
    ``vault.walk_vault_md`` and therefore excludes trash/schema/sync-conflict
    paths. Any read or identity ambiguity raises through the same full-build
    validation types instead of blessing partial state.

    In store mode a stored page is read from the store, as the cold build reads
    it, and judged by the cold build's rules for a stored page, its strict
    frontmatter parse included. A file is judged as the walk judges it
    (``vault.walk_vault_md_admits``) and read as the cold build reads it
    (``_read_loose_page``), so that a new hard link or a file that cannot be read
    is what a build from nothing makes of it.
    """
    from . import capture_inventory

    raw_changes = {}
    request_budget.checkpoint()
    states = dict(context.pages)
    identity_entries: dict[str, StableIdentityEntry | None] = dict.fromkeys(changed_paths)
    split = managed_splitter()
    owned = _store_census_owns(root)
    stored = tuple(rel for rel in changed_paths if owned is not None and owned(rel))
    unparsed = None if context.unparsed_titles is None else dict(context.unparsed_titles)
    walk_listings: dict[Path, frozenset[str] | None] = {}
    stored_bodies: Mapping[str, bytes] = {}
    if stored:
        from .vault_store import read

        # A stored page's file is a projection that may trail the store.
        with read.snapshot(root) as view:
            stored_bodies = view.bodies(stored)
    for rel_path in changed_paths:
        request_budget.checkpoint()
        if unparsed is not None:
            unparsed.pop(rel_path, None)
        reference_only_path = _is_reference_only_path(rel_path)
        if reference_only_path:
            # Read as the reference scan reads it and as leniently: a deleted
            # page's frontmatter must never block a live write, so an
            # unreadable or malformed page is no owner rather than a refusal.
            owner = (
                memory_refs.reference_owner_from_bytes(root, rel_path, stored_bodies.get(rel_path))
                if rel_path in stored
                else memory_refs.read_reference_owner(root, root / rel_path)
            )
            if owner is not None:
                identity_entries[rel_path] = StableIdentityEntry(rel_path, owner)
        source_path = root / rel_path
        in_kb = is_in_managed_root(rel_path)
        if rel_path in stored:
            body = stored_bodies.get(rel_path)
            source, included = (
                _stored_corpus_source(root, split, rel_path, body)
                if body is not None else (None, False)
            )
            identity_member = source is not None
            # Only a page that a build over the disk indexes but the identity walk prunes (the cold
            # build's `eligible` less its states); a page outside the vault corpus, such as a trashed
            # one, is in no resolver.
            if unparsed is not None and body is not None and included and not identity_member:
                unparsed[rel_path] = vault.display_title_from_bytes(body, rel_path)
        else:
            identity_member = in_kb and not reference_only_path
            # The walk's own rule (`vault.walk_vault_md_admits`), as the cold build gets its paths from the
            # walk: a hard link, an alias, a conflict copy or a path in a skipped folder is no page of the corpus.
            included = vault.walk_vault_md_admits(root, source_path, walk_listings)
            if in_kb:
                source = _identity_guarded_delta_source(root, rel_path)
            elif included:
                source = _read_loose_page(root, rel_path, source_path)
                if source is None and unparsed is not None:
                    # The cold build indexes such a path with the title that it can read, and no page state.
                    unparsed[rel_path] = vault.WikilinkResolver.read_title(source_path)
            else:
                source = None
        if capture_inventory.raw_path(root, rel_path):
            raw_changes[rel_path] = (capture_inventory.input_from_bytes(root, rel_path, source.encode("utf-8"))
                                     if source is not None else None)
        if source is None:
            states.pop(rel_path, None)
            continue

        state = _parse_page_state(
            root,
            rel_path,
            source,
            relation_registry=relation_definitions,
            language_registry=language,
            retain_candidates=False,
            collect_relations=collect_relations,
        )
        if included:
            states[rel_path] = state
        else:
            states.pop(rel_path, None)
        if identity_member:
            # The reference census admits every canonical Markdown path while
            # treating missing or malformed IDs as path-fallback identities,
            # exactly like ``memory_refs.ReferenceIndex``.
            identity_entries[rel_path] = StableIdentityEntry(state.path, read_identity(state.frontmatter).id)

    inventory = context.capture_inventory
    if inventory is not None:
        inventory = inventory.with_delta(raw_changes)
        if inventory.store_identity is not None:
            inventory = _inventory_at_store_snapshot(root, inventory)
    # Given to the builder, not set on its result: each new context freezes every map again.
    beside = {
        "capture_inventory": inventory,
        "unparsed_titles": None if unparsed is None else MappingProxyType(unparsed),
    }
    # A governed commit or a watcher batch touches a few pages. Re-derive those
    # and the pages whose links reach them, not the corpus.
    identity_census = context.identity_census.moved(identity_entries)
    candidate = _context_with_page_delta(
        context,
        states,
        changed_paths,
        registry=_copy_registry(relation_definitions),
        identity_census=identity_census,
        writer_visibility=context.writer_visibility,
        **beside,
    )
    if candidate is None and not patch_only:
        candidate = _context_from_state_map(
            root,
            states,
            _copy_registry(relation_definitions),
            identity_census,
            **beside,
        )
    return candidate


def _inventory_at_store_snapshot(root: Path, inventory):
    """``inventory`` with its store witness at the store state that this request reads."""
    from .collection_store.views import store_identity
    from .vault_store import read

    with read.snapshot(root) as view:
        identity = store_identity(view.connection)
        return replace(inventory, store_identity=(identity["store_id"], identity["instance_id"], view.revision))


def on_corpus_files_changed(
    vault_root: Path,
    *,
    changed: Iterable[Path] = (),
    deleted: Iterable[Path | str] = (),
) -> None:
    """Patch a warm semantic corpus after a watcher or canonical write event.

    Callers that also publish freshness MUST use
    :func:`publish_corpus_files_changed` so both derived states advance under
    one boundary. This lower-level hook remains useful for tests and repair.

    Deliberately does NOT populate a cold cache: it advances no freshness, so
    there is no publication for a populated context to be captioned against —
    that belongs to the publish seam.
    """
    with _CORPUS_CONTEXT_UPDATE_LOCK:
        checkpoint = freshness.consumer_checkpoint(Path(vault_root), "vault")
        _patch_corpus_files_changed_locked(
            vault_root,
            changed=changed,
            deleted=deleted,
            event_checkpoint=checkpoint,
        )


_CORPUS_PATCH_MISS = "miss"
_CORPUS_PATCH_EVICTED = "evicted"
_CORPUS_PATCH_UNCHANGED = "unchanged"
_CORPUS_PATCH_APPLIED = "patched"

CORPUS_PUBLICATION_REGISTRY_ADVANCE = "registry_advance"
CORPUS_PUBLICATION_PROJECTION_PATCH = "projection_patch"


@dataclass(frozen=True, slots=True)
class CorpusPublicationFailure:
    """Which half of the corpus publish seam failed, and with what.

    One call publishes two derived states, and a caller deciding how to
    recover needs to know which of them broke:

    * ``"registry_advance"`` — ``freshness.on_files_changed`` itself failed,
      so the event registry can no longer name the current file set and no
      consumer's retained event suffix is bridgeable. Registry loss.
    * ``"projection_patch"`` — the registry advanced and recorded every
      event; only the corpus cache's own patch failed. The registry is
      intact and exactly one projection lost its resumption point.

    Before this split both surfaced as one exception from one call, so the
    caller could only guess — and guessed registry loss, cooling a live
    registry for a failure that was local to one RAM projection.
    """

    stage: str
    error: BaseException

    @property
    def registry_intact(self) -> bool:
        """Whether the event registry still names the current file set."""
        return self.stage == CORPUS_PUBLICATION_PROJECTION_PATCH


def publish_corpus_files_changed(
    vault_root: Path,
    *,
    changed: Iterable[Path] = (),
    deleted: Iterable[Path | str] = (),
) -> None:
    """Atomically advance freshness and the warm semantic corpus context.

    Serializing these two derived-state publications prevents concurrent file
    events from stamping a context that contains only one event with a
    freshness token that already represents both.

    Raises whatever either half raised. A caller whose recovery depends on
    WHICH half failed calls
    :func:`publish_corpus_files_changed_classified` instead.
    """
    failure = publish_corpus_files_changed_classified(
        vault_root, changed=changed, deleted=deleted
    )
    if failure is not None:
        raise failure.error


def publish_corpus_files_changed_classified(
    vault_root: Path,
    *,
    changed: Iterable[Path] = (),
    deleted: Iterable[Path | str] = (),
    populate_on_miss: bool = True,
    observed: Iterable[vault.PathGuard] = (),
) -> CorpusPublicationFailure | None:
    """:func:`publish_corpus_files_changed`, reporting WHICH half failed.

    Returns ``None`` on success and a :class:`CorpusPublicationFailure`
    otherwise, carrying the original exception unwrapped so a caller that
    only wants to propagate can re-raise it unchanged. Interpreter-level
    exits (anything that is not an ``Exception``) are never turned into a
    result; they propagate as before.

    ``populate_on_miss=False`` leaves a cold cache cold, and one that this
    publication evicted for config drift. The watcher passes it because its
    consumers' apply follows this publication, and calls
    :func:`populate_cold_corpus_context` once that apply has landed.
    """
    guards = tuple(observed)
    root = Path(vault_root)
    changed_values = tuple(Path(value) for value in changed)
    deleted_values = tuple(Path(value) for value in deleted)
    changed_paths = tuple(
        value if value.is_absolute() else root / value for value in changed_values
    )
    deleted_paths = tuple(
        value if value.is_absolute() else root / value for value in deleted_values
    )
    with _CORPUS_CONTEXT_UPDATE_LOCK:
        try:
            if guards:
                from .find_corpus import CACHE

                vault.recheck_path_guards(root, guards)
                CACHE.invalidate_paths(root, (guard.target for guard in guards))
                freshness.on_files_changed(
                    root, changed=changed_paths, deleted=deleted_paths,
                    observed=(root / guard.target for guard in guards),
                )
            else:
                freshness.on_files_changed(root, changed=changed_paths, deleted=deleted_paths)
            # Read the token here, not in the patch call below: it is a
            # registry-side read, so a failure in it is registry-side too and
            # must not be reported as the projection's fault.
            event_checkpoint = freshness.consumer_checkpoint(root, "vault")
        except BaseException as error:
            if not isinstance(error, Exception):
                raise
            return CorpusPublicationFailure(CORPUS_PUBLICATION_REGISTRY_ADVANCE, error)
        try:
            disposition = _patch_corpus_files_changed_locked(
                root,
                changed=changed_values,
                deleted=deleted_values,
                event_checkpoint=event_checkpoint,
            )
            if guards:
                vault.recheck_path_guards(root, guards)
        except BaseException as error:
            # Freshness already advanced, so the previous context can no
            # longer prove continuity. Evict every caption before reporting
            # the safety/parse failure; a later good event must not leapfrog
            # this missed delta and stamp stale state as current.
            cache_key = _corpus_cache_key(root)
            with _CORPUS_CONTEXT_CACHE_LOCK:
                _forget_corpus_entry_locked(cache_key)
            if not isinstance(error, Exception):
                raise
            return CorpusPublicationFailure(CORPUS_PUBLICATION_PROJECTION_PATCH, error)
    # Outside the update lock on purpose: the populate walks and parses the
    # whole vault, and the publisher advances freshness under that same lock.
    # An evicted entry refills too: a publication whose own write drifts the census (a registry save logs
    # to a page the census covers) is followed by no watcher populate, and a reader must not meet the gap.
    if disposition in (_CORPUS_PATCH_MISS, _CORPUS_PATCH_EVICTED) and populate_on_miss:
        _populate_corpus_context_after_miss(root)
    return None


def populate_cold_corpus_context(vault_root: Path) -> None:
    """Build the corpus context when none is cached; a warm cache is a no-op.

    The populate a publication skipped with ``populate_on_miss=False``, under
    the same admission rules. It also fills a cache that the publication
    evicted for config drift, which a reader would otherwise build.
    """
    _populate_corpus_context_after_miss(Path(vault_root))


def _patch_corpus_files_changed_locked(
    vault_root: Path,
    *,
    changed: Iterable[Path],
    deleted: Iterable[Path | str],
    event_checkpoint: freshness.FreshnessCheckpoint,
) -> str:
    """Patch one cache entry while ``_CORPUS_CONTEXT_UPDATE_LOCK`` is held.

    Returns what it did, because only the caller can act on a ``"miss"``: a
    cold cache has nothing to patch, and populating it means a full walk that
    must NOT happen inside this lock (see
    :func:`_populate_corpus_context_after_miss`). ``"evicted"`` is the
    config-census drift pop: a drifted config makes the stored context
    unusable, not merely absent. The patch only evicts. A publisher that
    populates after its own publication refills an evicted entry as it does a
    missed one; so does the watcher's deferred populate, which checks for an
    empty slot.
    """
    root = Path(vault_root)
    cache_key = _corpus_cache_key(root)
    with _CORPUS_CONTEXT_CACHE_LOCK:
        entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
        cached_checkpoint = _CORPUS_CONTEXT_EVENT_CHECKPOINTS.get(cache_key)
    if entry is None:
        return _CORPUS_PATCH_MISS
    # Not the store revision: these events name the pages they changed, and the patched census keeps
    # the old revision, so a commit that no event named still fails the next event-hit proof.
    config = _config_census(root)
    if config is None or _without_commit_point(config) != _without_commit_point(
        _stored_config_census(entry[0])
    ):
        with _CORPUS_CONTEXT_CACHE_LOCK:
            if _CORPUS_CONTEXT_CACHE.get(cache_key) is entry:
                _forget_corpus_entry_locked(cache_key)
        return _CORPUS_PATCH_EVICTED

    def relative(value: Path | str) -> str | None:
        path = Path(value)
        try:
            if path.is_absolute():
                return path.resolve().relative_to(root.resolve()).as_posix()
            # The absolute branch already lands on real on-disk casing; a
            # caller-cased relative delta key must be canonicalized too, or the
            # warm-corpus patch keys a phantom sibling of the page it changed.
            return vault.canonical_vault_rel(root, _normalize_path(root, path))
        except (OSError, ValueError):
            return None

    changed_paths = tuple(
        sorted(
            {
                rel
                for value in changed
                if (rel := relative(value)) is not None
                and PurePosixPath(rel).suffix.casefold() == ".md"
            }
        )
    )
    deleted_paths = tuple(
        sorted(
            {
                rel
                for value in deleted
                if (rel := relative(value)) is not None
                and PurePosixPath(rel).suffix.casefold() == ".md"
            }
        )
    )
    reconcile_paths = tuple(sorted(set(changed_paths) | set(deleted_paths)))
    if not reconcile_paths:
        return _CORPUS_PATCH_UNCHANGED
    bridge = (
        freshness.delta_since(root, "vault", cached_checkpoint)
        if cached_checkpoint is not None else None
    )
    # A seed can hide earlier edits. Named events prove the whole context only
    # when retained history covers its caption and every touched Markdown path.
    caption_current = (
        bridge is not None
        and bridge.complete
        and bridge.to == event_checkpoint
        and {
            relative(path)
            for path in bridge.changed | bridge.deleted
            if PurePosixPath(path).suffix.casefold() == ".md"
        }.issubset(reconcile_paths)
    )
    relation_definitions = relation_registry.core_registry()
    language = semantic_language_registry.core_registry()
    from .vault_store import read

    # The pages and their census entries read one store state. A commit between two reads would
    # leave a page in the context that its entry no longer names, so no later walk would see it.
    with read.request_snapshot(root):
        context = _reconcile_markdown_delta(
            root,
            entry[1],
            reconcile_paths,
            relation_definitions=relation_definitions,
            language=language,
        )
        census = _patch_markdown_census(
            root,
            entry[0],
            changed_paths=changed_paths,
            deleted_paths=deleted_paths,
        )
    with _CORPUS_CONTEXT_CACHE_LOCK:
        if _CORPUS_CONTEXT_CACHE.get(cache_key) is entry:
            _CORPUS_CONTEXT_CACHE[cache_key] = (census, context)
            _CORPUS_CONTEXT_LANGUAGE_HASHES[cache_key] = (
                f"{language.schema_version}:{language.content_hash}"
            )
            if caption_current:
                _caption_corpus_context_locked(cache_key, event_checkpoint)
            else:
                _drop_corpus_caption_locked(cache_key)
    return _CORPUS_PATCH_APPLIED


def _store_census_point(census: tuple) -> int | None:
    """The store point that a census stands at, from its ``<store>`` entry.

    It is the store revision with the S1 switch off, and the audit log's last row on its arm.
    """
    for entry in census:
        if entry[0] == _STORE_CENSUS_MARKER:
            return entry[2]
    return None


def _store_census_behind(census: tuple, resident: tuple) -> bool:
    """Whether ``census`` stands at an older store point than the ``resident`` entry's census."""
    points = {entry[:2]: entry[2] for entry in resident if entry[0] == _STORE_CENSUS_MARKER}
    return any(
        entry[2] < points.get(entry[:2], entry[2])  # points of two store lineages do not compare
        for entry in census if entry[0] == _STORE_CENSUS_MARKER
    )


def _catch_up_published_corpus(root: Path, census: tuple) -> None:
    """Advance a corpus just published from ``census`` by what committed while it was built.

    A commit's hook that found no entry to move has returned, and no later hook names its files.
    Like a hook, this takes no corpus lock and reads the latest store point. With the write worker
    off, the next reader's census walk reconciles instead. The build has its answer already, so a
    failure here, a spent read budget included, leaves the corpus to the next hook or reader.
    """
    try:
        if _worker_writes() and _store_census_owns(root) is not None:
            advance_corpus_to_audit_point(root, named=_moved_unowned_pages(root, census) or ())
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - the publication stands.
        log.info("semantic corpus left at its build's point", exc_info=True)


def _advance_to_log_end(
    root: Path,
    key: tuple[str, str],
    registry: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> bool:
    """Advance the resident corpus to the store's current point in the background. Returns whether it stands there.

    This takes a change wider than a commit's hook derives, at a share of a whole build's cost. Saves wait for
    it and it holds the corpus lock, so it gives way to no request. Each turn after the first takes only what
    committed during the last one. An advance that declines or fails leaves the change to a build.
    """
    try:
        for _ in range(_CORPUS_SWAP_ATTEMPTS):
            if _store_resident_entry(root, key, registry, language) is not None:
                return True
            if not _worker_writes() or _store_census_owns(root) is None:
                return False
            with foreground_priority.foreground():
                if not advance_corpus_to_audit_point(root, for_reader=True):
                    break  # Another thread may have brought the corpus there meanwhile.
        return _store_resident_entry(root, key, registry, language) is not None
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - a build can still succeed.
        log.info("semantic corpus advance failed in the background", exc_info=True)
        return False


def publish_store_corpus(vault_root: Path) -> bool:
    """Publish the background build at its proved point, unless another publisher won.

    Only a background warm calls this, never a request.
    """
    root = Path(vault_root)
    key = _corpus_cache_key(root)
    registry = relation_registry.core_registry()
    language = semantic_language_registry.core_registry()
    if _advance_to_log_end(root, key, registry, language):
        return True
    flight, owns_flight = _claim_corpus_context_flight(key, None, registry, language)
    if not owns_flight:
        # A warm joins the build's whole lifetime. That build can have read before the change that this warm
        # was asked about, so it then looks again.
        with foreground_priority.outside_foreground():
            flight.done.wait()
        return publish_store_corpus(root)
    try:
        started = time.perf_counter()
        with _CORPUS_CONTEXT_CACHE_LOCK:
            previous = _CORPUS_CONTEXT_CACHE.get(key)
        built = collect_store_corpus(root)
        if built is None:
            return False
        point = _store_census_point(built.census)
        with request_budget.locked(_CORPUS_CONTEXT_UPDATE_LOCK):
            live = _config_census(root)
            latest = None if live is None else _store_census_point(live)
            recorded = _stored_config_census(built.census)
            if (
                point is None
                or latest is None
                or latest < point
                or _without_commit_point(live) != _without_commit_point(recorded)
            ):
                return False
            with _CORPUS_CONTEXT_CACHE_LOCK:
                if _CORPUS_CONTEXT_CACHE.get(key) is not previous:
                    return False
                _CORPUS_CONTEXT_CACHE[key] = (built.census, built.context)
                _CORPUS_CONTEXT_LANGUAGE_HASHES[key] = built.language_hash
                _STORE_RELATION_USES[key] = built.relation_uses
                _drop_corpus_caption_locked(key)
                _trim_corpus_cache_locked(key)
        _catch_up_published_corpus(root, built.census)
        log.info(
            "semantic store corpus published pages=%d build_ms=%.1f",
            len(built.context.pages),
            (time.perf_counter() - started) * 1000.0,
        )
        flight.result = built.context
        flight.census = built.census
    finally:
        flight.discarded = flight.result is None
        _finish_corpus_context_flight(key, flight)
    # A commit during the build can be wider than the catch-up above takes. Its hook found no corpus that it could
    # advance, and no later hook takes that change. The build has ended first, so its waiters do not wait for this.
    _advance_to_log_end(root, key, registry, language)
    return True


@dataclass(frozen=True, slots=True)
class StoreCorpusBuild:
    """A detached corpus and the census of the last canonical snapshot it read."""

    context: SemanticCorpusContext
    census: tuple
    language_hash: str
    relation_uses: StoreRelationUses


# A snapshot holds at most one window of bodies while the background builder reads them.
_CORPUS_BUILD_BATCH_SIZE = 64
# Rounds of re-reading the pages that changed during a build before the builder gives up. A
# performance bound only: each round re-reads more than a page delta, and the next wake retries.
_CORPUS_BUILD_ROUNDS = 8


def collect_store_corpus(vault_root: Path) -> StoreCorpusBuild | None:
    """Collect a canonical corpus for publication, without opening a long store snapshot.

    S1 arm only. Every window can read a later commit than the previous one. Rounds then re-read
    the pages that the audit log names since the last round's point, including pages the keyset
    scan missed or saw twice. The last round reads at most a page delta in one snapshot and
    publishes at its point. A file that the store does not own and that changed during the build
    is left to the first reader's patch. A log that cannot name the pages, a store that changed
    lineage or configuration, or ``_CORPUS_BUILD_ROUNDS`` rounds that never came within a page
    delta leave the caller to start over at a later point.
    """
    from . import capture_inventory, state_migration, state_paths
    from .collection_store import connection
    from .collection_store.views import store_identity
    from .vault_store import mode, ownership, read

    if not _worker_writes():
        return None

    root = Path(vault_root)
    split = managed_splitter()
    owned = ownership.page_classifier()
    relation_definitions = relation_registry.core_registry()
    language = semantic_language_registry.core_registry()
    owner_type_basis = note_types.Basis(root, owner_local=True)
    states: dict[str, SemanticPageState] = {}
    identities: dict[str, StableIdentityEntry] = {}
    reference_only: dict[str, StableIdentityEntry] = {}
    unparsed: dict[str, str | None] = {}
    raw_inputs: dict[str, capture_inventory.CaptureInput] = {}
    stored_entries: dict[str, tuple[str, str, int, int]] = {}
    spellings: set[str] = set()
    unchecked: set[str] = set()

    def consume(rel: str, source: str, *, identity: bool, member: bool) -> None:
        header = None
        if identity:
            stable_id, header = _page_header(source)
            identities[rel] = StableIdentityEntry(rel, stable_id)
        if member:
            states[rel] = _parse_page_state(
                root, rel, source,
                parsed_header=header,
                relation_registry=relation_definitions,
                language_registry=language,
                owner_type_basis=owner_type_basis,
                retain_candidates=False,
                collect_relations=spellings,
            )

    def include_stored(rel: str) -> bool:
        return _stored_page_is_input(split, rel) or capture_inventory.raw_path(root, rel)

    def consume_stored(page: read.StoredPage) -> None:
        rel = page.meta.path
        if _stored_page_is_input(split, rel):
            stored_entries[rel] = _stored_page_entry(page.meta)
        if _is_reference_only_path(rel):
            owner = memory_refs.reference_owner_from_bytes(root, rel, page.body)
            if owner is not None:
                reference_only[rel] = StableIdentityEntry(rel, owner)
        source, member = _stored_corpus_source(root, split, rel, page.body)
        if source is not None:
            consume(rel, source, identity=True, member=member)
        elif member:
            unparsed[rel] = vault.display_title_from_bytes(page.body, rel)
        if capture_inventory.raw_path(root, rel):
            raw_inputs[rel] = capture_inventory.input_from_bytes(root, rel, page.body)

    def read_config(view: read.StoreSnapshot) -> tuple | None:
        with read.pinned(root, view):
            return _configuration_entries(root, owned, view)

    def reread(view: read.StoreSnapshot, rels: Iterable[str]) -> dict[str, read.StoredPage | None]:
        rels = tuple(rel for rel in rels if owned(rel))
        wanted = tuple(rel for rel in rels if include_stored(rel))
        unchecked.update(view.page_metas(set(rels) - set(wanted)))
        view.prefetch_pages(wanted)
        return {rel: view.page(rel) for rel in wanted}

    def replace_pages(pages: Mapping[str, read.StoredPage | None]) -> None:
        for rel, page in pages.items():
            states.pop(rel, None)
            identities.pop(rel, None)
            reference_only.pop(rel, None)
            unparsed.pop(rel, None)
            raw_inputs.pop(rel, None)
            stored_entries.pop(rel, None)
            if page is not None:
                consume_stored(page)
            unchecked.discard(rel)
            if page is not None and rel not in states:
                unchecked.add(rel)

    try:
        if not mode.store_mode_active(root):
            return None
        policy = access.bounded_policy_state(root)
        if policy is None:
            return None
        with access.bind_bounded_policy(root, policy):
            with read.snapshot(root, join_request=False, holder="store-corpus-build") as view:
                lineage = store_identity(view.connection)
                if len(lineage) != 2 or not all(lineage.values()):
                    return None
                initial = read_config(view)
                revision = view.revision
            if initial is None or (start := _store_census_point(initial)) is None:
                return None
            # Each load asks for the vault's state directory at every step. A request asks once, and so does the build:
            # it runs beside saves, and what it burns here they wait for.
            for basis in (owner_type_basis, capture_basis := note_types.Basis(root)):
                with state_paths.resolution_scope():
                    basis.loaded_dependency()
            capture_type_dependency = capture_basis.dependency

            after = ""
            while True:
                with read.snapshot(root, join_request=False, holder="store-corpus-build") as view:
                    if view.revision < revision or store_identity(view.connection) != lineage:
                        return None
                    revision = view.revision
                    metas = view.pages_after(after=after, limit=_CORPUS_BUILD_BATCH_SIZE)
                    bodies = view.bodies(meta.path for meta in metas if include_stored(meta.path))
                foreground_priority.yield_to_foreground()
                for meta in metas:
                    if meta.path in bodies:
                        if not owned(meta.path):
                            return None
                        consume_stored(read.StoredPage(bodies[meta.path], meta))
                    if ownership.is_markdown(meta.path) and meta.path not in states:
                        unchecked.add(meta.path)
                if len(metas) < _CORPUS_BUILD_BATCH_SIZE:
                    break
                after = metas[-1].path

            # The walk comes before every read of a file, so the census can only be older than
            # the bytes read. A file changed after the walk fails each proof of the published
            # entry, and the reader patches it as it patches any outside edit (task 2.5).
            disk = _disk_page_census(root)
            if disk is None:
                return None
            listings: dict[Path, frozenset[str] | None] = {}
            for rel, *_metadata in disk:
                foreground_priority.check_cancelled()
                path = root / rel
                member = vault.walk_vault_md_admits(root, path, listings)
                identity = _stored_identity_member(split, rel)
                if identity:
                    source = _identity_guarded_delta_source(root, rel)
                    if source is None:
                        # Deleted since the walk: the census still names it, so no proof passes.
                        continue
                elif member:
                    if is_in_managed_root(rel):
                        unparsed[rel] = vault.WikilinkResolver.read_title(path)
                        continue
                    source = _read_loose_page(root, rel, path)
                    if source is None:
                        unparsed[rel] = vault.WikilinkResolver.read_title(path)
                        continue
                else:
                    continue
                consume(rel, source, identity=identity, member=member)
                if capture_inventory.raw_path(root, rel):
                    raw_inputs[rel] = capture_inventory.input_from_bytes(
                        root, rel, source.encode("utf-8")
                    )

            point = start
            for _round in range(_CORPUS_BUILD_ROUNDS):
                with read.snapshot(root, join_request=False, holder="store-corpus-build") as view:
                    if view.revision < revision or store_identity(view.connection) != lineage:
                        return None
                    final = read_config(view)
                    delta = view.pages_changed_since(point)
                    if (
                        final is None or delta is None
                        or _without_commit_point(final) != _without_commit_point(initial)
                    ):
                        return None
                    revision = view.revision
                    point, changed = delta
                    converged = len(changed) <= _PAGE_DELTA_LIMIT
                    pages = reread(view, sorted(changed)) if converged else {}
                foreground_priority.yield_to_foreground()
                replace_pages(pages)
                if converged:
                    break
                # More pages changed than one delta holds. Re-read them in windows, each at or after
                # this round's point, and look again from it: whatever changed since is in the next.
                ordered = sorted(changed)
                for first in range(0, len(ordered), _CORPUS_BUILD_BATCH_SIZE):
                    window = ordered[first:first + _CORPUS_BUILD_BATCH_SIZE]
                    with read.snapshot(
                        root, join_request=False, holder="store-corpus-build"
                    ) as view:
                        if view.revision < revision or store_identity(view.connection) != lineage:
                            return None
                        revision = view.revision
                        pages = reread(view, window)
                    foreground_priority.yield_to_foreground()
                    replace_pages(pages)
            else:
                return None

            context = _context_from_state_map(
                root, states, _copy_registry(relation_definitions),
                StableIdentityCensus(tuple(identities.values()), tuple(reference_only.values())),
            )
            inventory = capture_inventory.CaptureInventory.build(
                root,
                raw_inputs,
                store_identity=(lineage["store_id"], lineage["instance_id"], revision),
            )
        if (
            inventory.type_dependency != capture_type_dependency
            or access.bounded_policy_state(root) != policy
            or not _registries_match_disk(root, relation_definitions, language)
            or not mode.store_mode_active(root)
        ):
            return None
        # Detached parsing may finish after another commit. Verify configuration and lineage
        # again, while retaining the point whose canonical bytes the replay actually read.
        with read.snapshot(root, join_request=False, holder="store-corpus-build") as view:
            if view.revision < revision or store_identity(view.connection) != lineage:
                return None
            checked = read_config(view)
            if checked is None or _without_commit_point(checked) != _without_commit_point(final):
                return None
            checked_point = _store_census_point(checked)
            if checked_point is None or checked_point < point:
                return None
    except (
        connection.CollectionStoreError,
        state_migration.StateMigrationManifestError,
        sqlite3.Error,
        OSError,
    ):
        return None

    context = replace(
        context, capture_inventory=inventory, unparsed_titles=MappingProxyType(unparsed)
    )
    uses = StoreRelationUses(
        (lineage["store_id"], lineage["instance_id"]), point, frozenset(spellings), frozenset(unchecked),
    )
    census = tuple(sorted((*disk, *stored_entries.values(), *final)))
    return StoreCorpusBuild(context, census, f"{language.schema_version}:{language.content_hash}", uses)


def advance_corpus_for_store_commit(
    vault_root: Path, before_revision: int, after_revision: int, paths: Iterable[str]
) -> bool:
    """Move the resident corpus context across one store commit, so the next save's build is a hit.

    The commit hook's advance with the S1 switch off (``advance_corpus_to_audit_point`` on its arm).

    A commit evicts nothing by itself, but it moves the store revision that the census holds, so the
    next reader walked and reconciled every page to learn what the commit's own paths already say.
    Here the context and the census stand at ``before_revision``, and the commit's Markdown ``paths``
    (a move names both) are the only pages that differ: re-derive those from the store at
    ``after_revision`` by the same page delta that a file event applies. Returns whether it advanced.

    Any other state leaves the entry as it is, and the next reader's census walk reconciles or
    rebuilds it as before: a context at another revision, a changed registry, overlay or policy
    input, more than ``_PAGE_DELTA_LIMIT`` pages (a bulk change is cheaper derived once, by its
    reader), a delta whose locality is not provable, or a store that moved again. It takes no corpus
    lock (``_corpus_update_turn``). The advance drops the event caption, so the next reader proves the
    files that the store does not own by a walk.
    """
    if not corpus_context_cache_enabled():
        return False
    root = Path(vault_root)
    changed = tuple(sorted({rel for rel in paths if PurePosixPath(rel).suffix.casefold() == ".md"}))
    if len(changed) > _PAGE_DELTA_LIMIT:
        return False
    cache_key = _corpus_cache_key(root)
    for _ in range(_CORPUS_SWAP_ATTEMPTS):
        with _CORPUS_CONTEXT_CACHE_LOCK:
            entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
            language_hash = _CORPUS_CONTEXT_LANGUAGE_HASHES.get(cache_key)
        if entry is None or _store_census_point(entry[0]) != before_revision:
            return False
        relation_definitions = relation_registry.core_registry()
        language = semantic_language_registry.core_registry()
        if language_hash != f"{language.schema_version}:{language.content_hash}" or (
            entry[1].registry.core_version, entry[1].registry.extension_hash,
        ) != (relation_definitions.core_version, relation_definitions.extension_hash):
            return False
        from .vault_store import read

        # The pages, the census entries and the configuration read one store state.
        with read.request_snapshot(root):
            config = _config_census(root)
            if (
                config is None
                or _store_census_point(config) != after_revision
                or _without_commit_point(config)
                != _without_commit_point(_stored_config_census(entry[0]))
            ):
                return False
            if changed:
                context = _reconcile_markdown_delta(
                    root, entry[1], changed,
                    relation_definitions=relation_definitions, language=language, patch_only=True,
                )
            else:
                # A commit that names no Markdown page, such as the derivation that follows each
                # governed write, changes no capture input. The inventory's witness moves with the
                # census, or every inventory read after the commit would answer "pending".
                context = entry[1]
                inventory = context.capture_inventory
                if (inventory is not None and inventory.store_identity is not None
                        and inventory.store_identity[2] == before_revision):
                    context = replace(context, capture_inventory=_inventory_at_store_snapshot(root, inventory))
            if context is None:
                return False
            patched = _patch_markdown_census(
                root, entry[0], changed_paths=changed, deleted_paths=()
            )
        census = tuple(sorted((*(item for item in patched if _is_page_entry(item)), *config)))
        with _CORPUS_CONTEXT_CACHE_LOCK:
            if _CORPUS_CONTEXT_CACHE.get(cache_key) is not entry:
                continue
            _CORPUS_CONTEXT_CACHE[cache_key] = (census, context)
            # A store-mode vault's registry never sees a file event (the watcher seeds none), so a
            # kept caption always matches and every build would be an event hit that never proves the
            # files the store does not own. The next reader proves them (`_store_resident_entry`).
            _drop_corpus_caption_locked(cache_key)
            return True
    return False


def advance_corpus_to_audit_point(
    vault_root: Path, *, for_reader: bool = False, named: Iterable[str] = ()
) -> bool:
    """Advance the resident corpus to a pinned audit point by the pages the log names since its own.

    The S1 arm's advance. A commit's hook reads the latest point, and also patches each Markdown
    path that its commit ``named``, as the switch-off advance does. Those include the files that the
    store does not own which the commit refreshed (``StoreChange.refresh``), which the link snapshot
    lends without a walk. It leaves other such files to the next reader. A reader whose store-hit missed (``for_reader``) advances
    to its own pin, never past it, and also patches each of those files that its walk finds
    changed, so that it pays a page delta where it would otherwise reconcile every stored page
    (task 2.4). The log names a commit by any writer of this store, this release or another. A hook,
    or a reader on the store thread, derives at most ``_PAGE_DELTA_LIMIT`` Markdown pages and no
    whole corpus, because every save waits behind it. A reader on another thread takes up to
    ``_page_delta_limit``, and derives the whole corpus from the states that it holds when the delta
    is not local. Any other change is left to the builder: more pages than that, a log that
    cannot name them (``read.StoreSnapshot.pages_changed_since``), or a changed registry, overlay,
    policy or store lineage. An advance that loses the entry to another thread derives again from the
    newer one; only a reader off the store thread takes the corpus lock (``_corpus_update_turn``).
    """
    from .collection_store import runtime
    from .vault_store import read

    def declined(reason: str) -> bool:
        log.info("semantic corpus advance declined reason=%s", reason)
        return False

    if not corpus_context_cache_enabled():
        return declined("cache_disabled")
    root = Path(vault_root)
    cache_key = _corpus_cache_key(root)
    committed = tuple(rel for rel in named if PurePosixPath(rel).suffix.casefold() == ".md")
    holds_saves = not for_reader or runtime.on_store_thread(root)
    for _ in range(_CORPUS_SWAP_ATTEMPTS):
        moved = committed
        if for_reader:
            # The walk runs before the update lock, so that no other reader waits for it.
            with _CORPUS_CONTEXT_CACHE_LOCK:
                walked = _CORPUS_CONTEXT_CACHE.get(cache_key)
            if walked is None:
                # Nothing resident to advance is the routine decline: on threads that cannot build
                # it fires on every read until a build lands, so it stays out of the INFO log.
                return False
            if (found := _moved_unowned_pages(root, walked[0])) is None:
                return declined("unowned_census_unusable")
            moved = (*committed, *found)
        with _corpus_update_turn(root, hook=not for_reader):
            with _CORPUS_CONTEXT_CACHE_LOCK:
                entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
                language_hash = _CORPUS_CONTEXT_LANGUAGE_HASHES.get(cache_key)
            if entry is None or (point := _store_census_point(entry[0])) is None:
                return declined("entry_gone")
            if for_reader and entry is not walked:
                continue
            relation_definitions = relation_registry.core_registry()
            language = semantic_language_registry.core_registry()
            if language_hash != f"{language.schema_version}:{language.content_hash}" or (
                entry[1].registry.core_version, entry[1].registry.extension_hash,
            ) != (relation_definitions.core_version, relation_definitions.extension_hash):
                return declined("registries_changed")
            # A commit's hook reads past its caller's preflight pin, which can predate the commit.
            limit = _PAGE_DELTA_LIMIT if holds_saves else _page_delta_limit(len(entry[1].pages))
            with read.snapshot(root, join_request=for_reader) as view, read.pinned(root, view):
                named = view.pages_changed_since(point, rows=max(read.AUDIT_ROWS_PER_READ, limit))
                config = _config_census(root)
                if (
                    named is None or config is None
                    or _without_commit_point(config)
                    != _without_commit_point(_stored_config_census(entry[0]))
                ):
                    return declined("too_many_audit_rows" if named is None else "config_moved")
                delta = set(named[1])
                delta.update(moved)
                if len(delta) > limit:
                    return declined("too_many_pages_named")
                changed = tuple(sorted(delta))
                spellings: set[str] = set()
                if changed:
                    context = _reconcile_markdown_delta(
                        root, entry[1], changed,
                        relation_definitions=relation_definitions, language=language,
                        patch_only=holds_saves,
                        collect_relations=spellings,
                    )
                else:
                    # Derivation changes the inventory's raw revision witness while its inputs stay
                    # the same.
                    context = entry[1]
                    inventory = context.capture_inventory
                    if (inventory is not None and inventory.store_identity is not None
                            and inventory.store_identity[2] != view.revision):
                        context = replace(
                            context, capture_inventory=_inventory_at_store_snapshot(root, inventory)
                        )
                    if context is entry[1] and config == _stored_config_census(entry[0]):
                        return True
                if context is None:
                    return declined("delta_not_local")
                # A move names both paths. Only a surviving, unparsed page remains to check.
                missing = {rel for rel in named[1] if rel not in context.pages}
                missed = frozenset(view.page_metas(missing)) if missing else frozenset()
                patched = _patch_markdown_census(
                    root, entry[0], changed_paths=changed, deleted_paths=()
                )
            census = tuple(sorted((*(item for item in patched if _is_page_entry(item)), *config)))
            with _CORPUS_CONTEXT_CACHE_LOCK:
                if _CORPUS_CONTEXT_CACHE.get(cache_key) is not entry:
                    continue
                _CORPUS_CONTEXT_CACHE[cache_key] = (census, context)
                uses = _STORE_RELATION_USES.get(cache_key)
                if (uses is not None and uses.point == point
                        and (_STORE_CENSUS_MARKER, f"r:{uses.store[0]}:{uses.store[1]}", named[0], 0) in config):
                    _STORE_RELATION_USES[cache_key] = StoreRelationUses(
                        uses.store, named[0], uses.names if spellings <= uses.names else uses.names.union(spellings),
                        (uses.unchecked - named[1]) | missed if named[1] else uses.unchecked,
                    )
                # A store-mode vault's registry never sees a file event (the watcher seeds none), so a
                # kept caption always matches and every build would be an event hit that never proves
                # the files the store does not own. The next reader proves them
                # (`_store_resident_entry`).
                _drop_corpus_caption_locked(cache_key)
            return True
    return declined("attempts_exhausted")


def _moved_unowned_pages(root: Path, census: tuple) -> tuple[str, ...] | None:
    """The files that the store does not own whose walk entry differs from ``census``.

    None when the walk cannot be trusted, or when a change is one that no page delta applies
    (``_markdown_census_delta``). The walk costs a stat of each such file, as a store-hit's proof
    does.
    """
    disk = _disk_page_census(root)
    if disk is None:
        return None
    walked = tuple((*(item for item in census if item[1] != "f"), *disk))
    return _markdown_census_delta(census, walked)


def _trim_corpus_cache_locked(keep: tuple[str, str]) -> None:
    """Evict other vaults down to the bound; call with the cache lock held."""
    while len(_CORPUS_CONTEXT_CACHE) > _CORPUS_CONTEXT_CACHE_MAX_VAULTS:
        for stale_key in list(_CORPUS_CONTEXT_CACHE):
            if stale_key != keep:
                _forget_corpus_entry_locked(stale_key)
                break
        else:
            break


def _populate_corpus_context_after_miss(root: Path) -> None:
    """Build the corpus context a publish found no warm entry to patch.

    Before this, a publish onto a cold cache was a silent no-op, so the very
    next reader paid a full stat census AND a full parse of the vault — on a
    write path where that walk is the dominant cost. The publisher pays one
    honest build here instead, synchronously, and the next reader is an
    event-hit.

    Why this cannot simply run inside the caller's lock (contract L1 vs L2):
    the publish path holds ``_CORPUS_CONTEXT_UPDATE_LOCK`` across
    ``freshness.on_files_changed`` precisely so no event can interleave
    between an advance and a stamp. Walking and parsing the whole vault
    inside that hold would serialize EVERY concurrent governed write behind
    one cold build — at thousands of pages, seconds of it. So the walk runs
    outside the lock and admission takes L2's shape instead:

    * capture ``freshness.consumer_checkpoint`` BEFORE the walk and re-read it
      under the update lock; stamp only if it is unchanged. The checkpoint,
      not the bare triple, because it carries a strictly increasing
      generation and the triple alone is ABA-vulnerable across a
      revert-in-place (L3);
    * require the cache slot to still hold the same thing observed at the
      start — for a populate that is "still empty", the analogue of the
      ``_CORPUS_CONTEXT_CACHE.get(cache_key) is entry`` idiom every other
      stamp site uses;
    * re-confirm the census under the same hold, because the checkpoint only
      covers deltas the registry SAW. A file that moved during the build
      without reaching the registry would otherwise leave a stored census
      that lies about the context it captions, and a later revert-in-place
      could serve that context as current;
    * on any mismatch, discard. Never stamp; a later build repopulates
      honestly.

    Nothing here may fail the publish that called it: the canonical bytes are
    already committed and the registry has already advanced. A populate that
    cannot complete simply leaves the cache cold, which is exactly today's
    behavior.

    Single-flighted, and memoized whenever an attempt did not stamp: see
    ``_CORPUS_CONTEXT_FLIGHTS`` and ``_CORPUS_POPULATE_MEMO`` for why the
    unbounded version made writers pay for builds that could not land (#539).

    Neither bound can make the cache wrong. Both only ever decline to *start*
    a build, and declining leaves the cache cold -- which is precisely the
    state a publish onto a cold cache produced before populate-on-miss existed,
    and which every reader already handles by building. The first publish that
    finds the vault settled populates honestly.
    """
    if not corpus_context_cache_enabled():
        return
    try:
        cache_key = _corpus_cache_key(root)
    except Exception:  # noqa: BLE001 - an unkeyable root simply has no cache
        return
    with _CORPUS_CONTEXT_CACHE_LOCK:
        if _CORPUS_CONTEXT_CACHE.get(cache_key) is not None:
            return
    started = time.monotonic()
    with _CORPUS_POPULATE_LOCK:
        # Expired entries are dropped here rather than left to accumulate: the
        # context cache is bounded to `_CORPUS_CONTEXT_CACHE_MAX_VAULTS`, and a
        # memo that outlived its own quiet window should not be the one piece
        # of per-vault state that grows without limit in a long-lived server.
        for key, deadline in list(_CORPUS_POPULATE_MEMO.items()):
            if started >= deadline:
                del _CORPUS_POPULATE_MEMO[key]
        if cache_key in _CORPUS_POPULATE_MEMO:
            return
    admitted: bool | None = False
    try:
        admitted = _build_and_admit_corpus_context(root, cache_key)
    except Exception:  # noqa: BLE001 - the publish itself already succeeded
        log.warning("semantic corpus populate-on-miss failed", exc_info=True)
    finally:
        elapsed = time.monotonic() - started
        with _CORPUS_POPULATE_LOCK:
            if admitted is True:
                _CORPUS_POPULATE_MEMO.pop(cache_key, None)
            elif admitted is False:
                _CORPUS_POPULATE_MEMO[cache_key] = time.monotonic() + min(
                    _CORPUS_POPULATE_MEMO_MAX_SECONDS,
                    max(_CORPUS_POPULATE_MEMO_MIN_SECONDS, elapsed),
                )


def _build_and_admit_corpus_context(root: Path, cache_key: tuple[str, str]) -> bool | None:
    """The L2 body of :func:`_populate_corpus_context_after_miss`.

    Returns whether this call stamped a context, or None when another build owns it.
    A discard is not an error --
    it is the admission proof correctly refusing a build the vault moved out
    from under -- but the caller has to tell a discard apart from a stamp to
    know whether retrying immediately would be productive.
    """
    relation_definitions = relation_registry.core_registry()
    language = semantic_language_registry.core_registry()
    # Reserve before the census so skipped publishers do no whole-vault work.
    flight, owns_flight = _claim_corpus_context_flight(
        cache_key, None, relation_definitions, language
    )
    if not owns_flight:
        return None
    try:
        with _CORPUS_CONTEXT_CACHE_LOCK:
            if _CORPUS_CONTEXT_CACHE.get(cache_key) is not None:
                return None
        # L2/L3: capture the checkpoint before the walk it has to vouch for.
        before = freshness.consumer_checkpoint(root, "vault")
        census = _timed_corpus_census(root, "populate")
        if census is None:
            return False
        # Registries loaded before the walk must still match its schema files.
        # The final census confirmation closes the remaining admission window.
        if not _registries_match_disk(root, relation_definitions, language):
            log.info("semantic corpus populate discarded: registry moved during the walk")
            return False
        flight.census = census
        started = time.perf_counter()
        context = _build_corpus_context_uncached(
            root,
            candidate=None,
            relation_definitions=relation_definitions,
            language=language,
        )
        request_budget.checkpoint()
        build_ms = (time.perf_counter() - started) * 1000.0
        # Keep the publisher's full-build cost visible independently of warmup.
        metrics.observe_duration_ms(
            "evermatter_corpus_build_ms",
            build_ms,
            {"caller": current_call_context(), "outcome": "populate"},
        )
        with _census_walk_log() as walk_log, _CORPUS_CONTEXT_UPDATE_LOCK:
            after = freshness.consumer_checkpoint(root, "vault")
            if after != before:
                log.info("semantic corpus populate discarded: registry advanced mid-walk")
                return False
            with _CORPUS_CONTEXT_CACHE_LOCK:
                if _CORPUS_CONTEXT_CACHE.get(cache_key) is not None:
                    return False
            if _deferred_corpus_census(root, walk_log, "census") != census:
                log.info("semantic corpus populate discarded: corpus moved mid-build")
                return False
            with _CORPUS_CONTEXT_CACHE_LOCK:
                if _CORPUS_CONTEXT_CACHE.get(cache_key) is not None:
                    return False
                _CORPUS_CONTEXT_CACHE[cache_key] = (census, context)
                _CORPUS_CONTEXT_LANGUAGE_HASHES[cache_key] = (
                    f"{language.schema_version}:{language.content_hash}"
                )
                # L4: None withdraws any old caption instead of retaining it.
                _caption_corpus_context_locked(cache_key, after)
                _trim_corpus_cache_locked(cache_key)
        flight.result = context
        log.info(
            "semantic corpus context populated on miss pages=%d build_ms=%.1f",
            len(context.pages),
            build_ms,
        )
        return True
    except BaseException as error:
        if isinstance(error, request_budget.ReadBudgetExhausted):
            flight.discarded = True
        else:
            flight.error = error
        raise
    finally:
        flight.discarded = flight.result is None and flight.error is None
        _finish_corpus_context_flight(cache_key, flight)


@call_spans.timed("corpus_context.build")
def build_corpus_context(
    vault_root: Path,
    *,
    candidate: SemanticPageState | None = None,
    registry: relation_registry.RelationRegistry | None = None,
    language_registry: semantic_language_registry.SemanticLanguageRegistry | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    type_basis: note_types.Basis | None = None,
) -> SemanticCorpusContext:
    """Read and parse the corpus once, then resolve every fact in memory.

    Warm calls are served from a bounded process cache captioned by a stat
    census of every filesystem input (see ``_corpus_census``). Exact matches
    return directly; Markdown-only changes reparse only the changed parents.
    Candidate-bearing builds always take the uncached path.
    ``EVERMATTER_DISABLE_CORPUS_CACHE=1`` restores the always-rebuild behavior.
    """
    context, _census = build_corpus_context_with_census(
        vault_root,
        candidate=candidate,
        registry=registry,
        language_registry=language_registry,
        status_basis=status_basis,
        type_basis=type_basis,
    )
    return context


def corpus_registry_overrides(
    vault_root: Path,
    registry: relation_registry.RelationRegistry,
    language_registry: semantic_language_registry.SemanticLanguageRegistry,
) -> tuple[
    relation_registry.RelationRegistry | None,
    semantic_language_registry.SemanticLanguageRegistry | None,
]:
    """The registries a writer hands its corpus build: none in an unarmed vault.

    Unarmed, every page selects the saved public definitions, which are the
    registries a writer loads, so handing them over changes no meaning and only
    splits the warm enrichment memo. An armed vault keeps its explicit public
    corpus registry.
    """
    from .governance import connector_boundary

    if connector_boundary.read_requirement(Path(vault_root)) is None:
        return None, None
    return registry, language_registry


def refuses_build(vault_root: Path) -> bool:
    """Whether a corpus that is not resident is refused to this thread as warming, and not built on it."""
    from .collection_store import runtime

    # With the cache off nothing is ever resident and no builder runs, so the build stays with its caller.
    return runtime.worker_writes_enabled() and corpus_context_cache_enabled() and runtime.on_store_thread(vault_root)


def resident_relation_uses(root: Path) -> StoreRelationUses | None:
    """Borrow the raw candidates without a walk. The writer must prove the store and audit point."""
    key = _corpus_cache_key(root)
    with _CORPUS_CONTEXT_CACHE_LOCK:
        return _STORE_RELATION_USES.get(key)


def resident_pages(vault_root: Path) -> Mapping[str, SemanticPageState]:
    """The page states that the shared structural corpus holds now, or none: no build and no currency proof.

    For a caller that has read the pages itself and only wants to share text that is already in memory.
    """
    with _CORPUS_CONTEXT_CACHE_LOCK:
        entry = _CORPUS_CONTEXT_CACHE.get(_corpus_cache_key(Path(vault_root)))
    return {} if entry is None else entry[1].pages


def warm_corpus_context(vault_root: Path) -> None:
    """Fill the shared structural corpus cache without classifying for any caller.

    A build that writes kept outrunning still counts: it is cached for the next
    reader to confirm with a census walk, which spares that reader the build.
    """
    root = Path(vault_root)
    from .collection_store import runtime

    if (
        runtime.worker_writes_enabled()
        and corpus_context_cache_enabled()
        and _store_census_owns(root) is not None
    ):
        if publish_store_corpus(root):
            return
        raise _store_corpus_warming(root)
    held_before = cached_corpus_census(root)
    _context, census = _build_corpus_context_with_census(root, warm=True)
    if corpus_context_cache_enabled() and census is None:
        held_after = cached_corpus_census(root)
        # A new entry is this build's, or a publication's patch of it.
        if held_after is not None and held_after is not held_before:
            return
        raise OpError(
            "MUTATION_WARMING", "semantic corpus warm-up did not retain a current context"
        )

    from . import capture_inventory

    witness = capture_inventory.raw_witness(root)
    if witness is not None and witness.live:
        publish_capture_inventory(root, witness, census=not witness.seeded)


class CorpusBehind(OpError):
    """`MUTATION_WARMING` on the store thread while the resident corpus trails a change too wide to derive there.

    An advance off that thread can bring the corpus up to the store (`writer_lease._attempt_store_write`).
    After a start there is no corpus to advance, so that refusal is a plain `OpError`.
    """


def _rereading(cache_key: tuple[str, str]) -> dict[str, str]:
    """The cause that a warming refusal states when a change, and not a start, has the notes read again."""
    with _CORPUS_CONTEXT_CACHE_LOCK:
        resident = cache_key in _CORPUS_CONTEXT_CACHE
    return {"lead": "Memory is re-reading the notes after a change."} if resident else {}


def require_store_corpus_for_save(root: Path) -> None:
    """Catch up a bounded page change before the save builds a resolver or judges its text.

    Only the store worker with a background publisher would refuse this save later anyway. An existing page is read
    first: a kept save must hold the version that its caller meant (`remember_hash`), and an edit that can never apply
    must hear why.
    """
    from .collection_store import runtime

    if (runtime.worker_writes_enabled() and corpus_context_cache_enabled() and runtime.on_store_thread(root)
            and _store_census_owns(root) is not None and not corpus_is_resident(root)
            and not advance_corpus_to_audit_point(root, for_reader=True)):
        raise _store_corpus_warming(root)


def save_resolver(root: Path) -> Any:
    """The link resolver of a save. With the corpus behind, building it would read every page of the vault.

    `find.writer_resolver_snapshot` also serves callers that never need a semantic preflight.
    """
    from . import find

    require_store_corpus_for_save(root)
    return find.writer_resolver_snapshot(root)


def _store_corpus_warming(root: Path) -> OpError:
    from .collection_store.runtime import request_corpus_warm

    cause = _rereading(_corpus_cache_key(root))
    request_corpus_warm(root)
    details = {"status": "retryable", "committed": False, "retry_after_ms": 750, **cause}
    if cause:
        return CorpusBehind(
            "MUTATION_WARMING", "the store's semantic corpus trails a change; retry the same save",
            "Retry after Evermatter has read the changed notes again.", details=details,
        )
    return OpError(
        "MUTATION_WARMING", "the store's semantic corpus is warming; retry the same save", details=details,
    )


def warm_writer_enrichment(vault_root: Path) -> None:
    """Fill the enrichment memo under each key that a writer's preflight reads.

    Without it the first write after a start enriches every page itself. A creation's structural
    check supplies no registries. An edit and a creation's relation review supply
    `corpus_registry_overrides`, which only an armed vault fills, so an armed vault needs two builds.
    """
    if not corpus_context_cache_enabled():
        return  # With no memo to fill, a build would enrich every page and keep nothing.
    from .governance.principal import library_scope

    root = Path(vault_root)
    # An owner-local warm-up. Unbound, an armed vault's caller may not load the public registries,
    # and its build withholds pages, so it keeps no memo.
    with library_scope():
        registry, language = corpus_registry_overrides(
            root,
            relation_registry.load_registry(root),
            semantic_language_registry.load_registry(root),
        )
        build_corpus_context_with_census(root)
        if registry is not None or language is not None:
            build_corpus_context_with_census(root, registry=registry, language_registry=language)


def _admit_prepared_enrichment(key: tuple[tuple[str, str], bool], memo: _EnrichedMemo) -> None:
    with _CORPUS_CONTEXT_CACHE_LOCK:
        candidates = _PREPARED_ENRICHMENT.get(key, {})
        dependency = memo[1][2:]
        if candidates.get(dependency) is memo and key[0] in _CORPUS_CONTEXT_CACHE:
            _ENRICHED_CONTEXT_MEMO[key] = memo
            candidates.pop(dependency)


def prepare_heading_enrichment(root: Path, change: instances.ProspectiveDefinition) -> None:
    """Prepare on the immutable structural corpus the service already holds."""
    if not corpus_context_cache_enabled():
        return
    cache_key = _corpus_cache_key(root)
    with _CORPUS_CONTEXT_CACHE_LOCK:
        structural_entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
        warm_slots = tuple(supplied for supplied in (False, True) if (cache_key, supplied) in _ENRICHED_CONTEXT_MEMO)
    if structural_entry is None:
        return
    _, structural_context = structural_entry
    # Preparation may reuse old page identities, but it never starts or joins a structural build.
    # The canonical reader still proves the current structural context before using the candidate.
    # Ordinary reads and unrelated saves never wait for the candidate prepared here.
    checkpoint = request_budget.current_checkpoint()
    # Leave time for parsing and assembling the candidate when foreground work never clears.
    budget = foreground_priority.PassBudget(
        independent=True, wait_share=0.85,
        max_waited=checkpoint.remaining() * 0.8 if checkpoint is not None else None,
    )
    with (call_spans.span("preflight.heading_enrichment", {}) as measured,
          foreground_priority.bulk(budget=budget), foreground_priority.recording_waits(measured)):
        for supplied in warm_slots:
            relations = language = None
            if supplied:
                relations, language = corpus_registry_overrides(
                    root, relation_registry.load_registry(root), semantic_language_registry.load_registry(root),
                )
                if relations is None and language is None:
                    continue
            if (language is not None and change.spec.instance_id == instances.PUBLIC_INSTANCE
                    and _language_hash(language) == _language_hash(change.before.typed)):
                language = change.after.typed
            build_corpus_context_with_census(
                root, registry=relations, language_registry=language,
                _preparation=(change, structural_context),
            )


#: The ``SemanticPageState`` fields ``_same_raw_state`` never compares. The
#: ``enrich_page_state`` outputs — every eligibility, lifecycle, collection and
#: definitions verdict it stamps over a raw parse — a raw state holds at
#: defaults, so they carry none of the input; ``type_basis`` is the caller's own.
#: ``candidates`` and ``audit_occurrence_keys`` (their ``compare=False``) are
#: complementary halves of one derivable residue, so which half a parse retained
#: changes no enrichment input. Every other field — including a field added
#: later — compares by default: a miss then costs speed, never a stale enrichment.
_ENRICHMENT_OWNED_FIELDS = frozenset(
    {
        "eligible_governed", "eligible_compiled", "connectable_target",
        "collection_target", "status_class", "status_unregistered",
        "status_dependency", "status_unavailable", "definitions_unavailable",
        "type_basis", "candidates", "audit_occurrence_keys",
    }
)

#: The ``SemanticPageState`` field names ``_same_raw_state`` compares — every
#: field the enrichment does not own, resolved once instead of per page pair.
_RAW_COMPARED_FIELDS = tuple(
    raw.name for raw in dataclass_fields(SemanticPageState)
    if raw.name not in _ENRICHMENT_OWNED_FIELDS
)


def _same_raw_state(previous: SemanticPageState | None, state: SemanticPageState) -> bool:
    """Whether the memo's earlier raw state stands for this one as enrichment's input.

    A full corpus rebuild re-parses every page, so the identity check never meets
    it; two parses of the same page still agree on every field that
    ``enrich_page_state`` reads or keeps, and the source hash is the cheap gate.
    """
    if previous is None or previous.source_hash != state.source_hash:
        return False
    return all(getattr(previous, raw) == getattr(state, raw) for raw in _RAW_COMPARED_FIELDS)


def build_corpus_context_with_census(
    vault_root: Path,
    *,
    candidate: SemanticPageState | None = None,
    registry: relation_registry.RelationRegistry | None = None,
    language_registry: semantic_language_registry.SemanticLanguageRegistry | None = None,
    status_basis: lifecycle_statuses.Basis | None = None,
    type_basis: note_types.Basis | None = None,
    writer_preflight: bool = False,
    _preparation: tuple[instances.ProspectiveDefinition, SemanticCorpusContext] | None = None,
) -> tuple[SemanticCorpusContext, tuple | None]:
    """Enrich admitted pages without publishing caller facts into the shared cache.

    The owner and an unbound library call admit every page without a per-page
    decision. A restricted caller's admissions are collected in their own
    disclosure boundary: they shape this context, not the caller's receipt.

    The enrichment memo holds the enrichment of every page. A build that withholds
    any page, or whose type or status dependency is unavailable, never writes it. A
    restricted caller never enriches a page it may not see. It reads the memo when
    it can validate it, with each such page at its raw state. When it cannot, it
    enriches the pages it may see and keeps nothing.
    """
    from .governance import egress
    from .governance.principal import effective_principal

    root = Path(vault_root)
    basis = status_basis or lifecycle_statuses.Basis(root)
    type_basis = type_basis or note_types.Basis(root)
    if _preparation is None:
        prospective = None
        share = _WRITER_CENSUS.get() if writer_preflight else None
        if share is not None:
            _WRITER_CENSUS.set(None)
        context, census = _build_corpus_context_with_census(
            root,
            registry=relation_registry.core_registry(),
            language_registry=semantic_language_registry.core_registry(),
            writer_proof=share.proof if share is not None else None,
        )
    else:
        prospective, context = _preparation
        census = None  # The borrowed context is an input for preparation, not a live census proof.
    # A supplied registry is the meaning of every page without its own binding,
    # so its identity is a dependency of each enriched page.
    supplied = (
        None if registry is None else (registry.core_version, registry.extension_hash),
        None if language_registry is None
        else (language_registry.schema_version, language_registry.content_hash),
    )
    previous_supplied = supplied
    if (prospective is not None and prospective.spec.instance_id == instances.PUBLIC_INSTANCE
            and language_registry is prospective.after.typed):
        previous_language = prospective.before.typed
        previous_supplied = (supplied[0], (previous_language.schema_version, previous_language.content_hash))
    memo_key = (
        (_corpus_cache_key(root), supplied != (None, None))
        if candidate is None and corpus_context_cache_enabled()
        else None
    )
    writer_visibility = vault.writer_link_visibility(root)
    selection = instances.DefinitionsSelection(root, _PAGE_DEFINITION_SUBJECTS, prospective=prospective)
    definitions = None
    # One line per build that reaches the memo phase, filled as it goes and
    # emitted on each way out — closed values only, never a path, title or principal.
    report = {
        "memo": "absent", "reused": 0, "enriched": 0, "withheld": 0, "restricted": 0,
        "kept": "no_key", "admit_ms": 0.0, "enrich_ms": 0.0, "derive_ms": 0.0,
    }

    def emit_enrichment() -> None:
        # An exact hit is the happy path and fires on every build including reads; anything
        # else — a build that enriched or a write it skipped — is worth the line at INFO.
        emit = log.debug if report["memo"] == "exact" else log.info
        emit(
            "semantic corpus enrichment memo=%s reused=%d enriched=%d withheld=%d restricted=%d "
            "kept=%s admit_ms=%.0f enrich_ms=%.0f derive_ms=%.0f",
            report["memo"], report["reused"], report["enriched"], report["withheld"],
            report["restricted"], report["kept"],
            report["admit_ms"], report["enrich_ms"], report["derive_ms"],
        )

    with egress.disclosure_boundary(root, "semantic_corpus_admission", sink=True):
        # `restricted_release_filter` hands a bound store's owner a filter too, to keep collection views
        # current, which costs a store-thread write minutes and also withheld tombstoned pages and views whose
        # bytes are not the current render. The owner gets the corpus that file mode gives, built off the
        # store thread. The explicit principal keeps a caller that no surface bound restricted:
        # `caller_restricted(root)` reads that caller as unrestricted wherever no connector boundary is armed.
        visible = (
            egress.restricted_release_filter(root)
            if egress.caller_restricted(root, principal=effective_principal())
            else None
        )
        restricted = visible is not None or writer_visibility is not None
        report["restricted"] = int(restricted)
        memo = prepared = None
        # The memo that a kind or label save left behind, for the parses it keeps.
        stale = None
        if memo_key is not None:
            definitions = selection.dependency()
            with _CORPUS_CONTEXT_CACHE_LOCK:
                memo = _ENRICHED_CONTEXT_MEMO.get(memo_key)
                prepared = _PREPARED_ENRICHMENT.get(memo_key, {}).get((definitions, supplied))
            if prepared is not None:
                if not basis.matches(prepared[1][0]):
                    report["memo"] = "discarded_status"
                    prepared = None
                elif not type_basis.matches(prepared[1][1]):
                    report["memo"] = "discarded_type"
                    prepared = None
            if prepared is not None:
                memo = prepared
            if memo is not None and memo is not prepared:
                if not basis.matches(memo[1][0]):
                    report["memo"] = "discarded_status"
                    memo = None
                elif not type_basis.matches(memo[1][1]):
                    report["memo"] = "discarded_type"
                    memo = None
                elif memo[1][3] != supplied and memo[1][3] != previous_supplied:
                    report["memo"] = "discarded_supplied"
                    memo = None
            if memo is not None and memo[1][2] != definitions:
                stale = memo
                memo = None
                report["memo"] = "stale_definitions"
            if memo is not None:
                report["memo"] = "per_page"
            if memo is not None and memo[0] is context and not restricted:
                if prospective is None and memo is prepared:
                    _admit_prepared_enrichment(memo_key, memo)
                report["memo"] = "exact"
                report["kept"] = "hit"
                emit_enrichment()
                return memo[2], census
            if prospective is not None and not selection.applied_prospective:
                report["kept"] = "prospective"
                emit_enrichment()
                return context, census
        # A save racing publication would otherwise repeat the whole warm here. Only a
        # retryable store attempt can hand the wait back to its request thread.
        if (writer_preflight and memo is None and not restricted
                and find_module.writer_enrichment_in_flight(root) is not None):
            from . import writer_lease
            from .collection_store import runtime

            if runtime.on_store_thread(root) and writer_lease._active_capture_preparation_retry() is not None:
                raise CorpusBehind(
                    "MUTATION_WARMING", "the store is preparing the changed definitions for saves",
                    "Retry the same save after the definitions are ready.",
                    details={"status": "retryable", "committed": False, "retry_after_ms": 750},
                )
        # A filter decides every page: as one set, under one snapshot.
        admit_started = time.perf_counter()
        cache = None if visible is None else _bound_release_cache(root)
        decided = None if cache is None else (cache.view_decisions, cache.view_hits)
        admitted = None if visible is None else egress.admitted(visible, context.pages, kept=True)
        if cache is not None:
            # Which saves still decide collection views again, and why, as the desktop reads it.
            log.info(
                "semantic corpus admission views_decided=%d kept_hits=%d last_drop=%s last_whole_drop=%s kept_key=%s",
                cache.view_decisions - decided[0], cache.view_hits - decided[1], cache.last_drop,
                cache.last_whole_drop, cache.kept_key_digest,
            )
        withheld = frozenset() if admitted is None else frozenset(context.pages) - admitted
        report["withheld"] = len(withheld)
        report["admit_ms"] = (time.perf_counter() - admit_started) * 1000.0
        # A kind or label save keeps most pages' parse. A page this caller is withheld, or a writer
        # whose links resolve over fewer pages, re-parses its own.
        reuse = (
            _HeadingReuse.between(stale, definitions, selection)
            if stale is not None and not withheld and writer_visibility is None
            else None
        )
        # The current admission proved every page. Reuse the validated enrichment
        # without copying its page states into a second mapping.
        if not withheld and memo is not None and memo[0] is context:
            if prospective is None and memo is prepared and memo_key is not None:
                _admit_prepared_enrichment(memo_key, memo)
            enriched = memo[2]
            if writer_visibility is not None:
                enriched = replace(enriched, writer_visibility=writer_visibility)
            report["memo"] = "exact"
            report["kept"] = "hit"
            emit_enrichment()
            return enriched, census
        if prospective is not None and reuse is None:
            report["kept"] = "prospective"
            emit_enrichment()
            return context, census
        previous = memo[0].pages if memo is not None else {}
        reused = memo[3] if memo is not None else {}

        def enrich(path: str, state: SemanticPageState) -> SemanticPageState:
            report["enriched"] += 1
            parse = None
            if reuse is not None and (previous_state := reuse.previous(path, state)) is not None:
                prior, language_hash, language = previous_state
                reparse = reuse.needs_reparse(state, prior)
                if prospective is not None and supplied == (None, None):
                    kept = reuse.keep_classification(
                        state, prior, language_hash, language, type_basis, reparse=reparse,
                    )
                    if kept is not None:
                        return kept
                if not reparse:
                    parse = (language_hash, prior.relation_registry_hash, prior.document)
            return enrich_page_state(
                root, state, basis, type_basis, relation_definitions=registry,
                language=language_registry, require_status=False,
                definitions_selection=selection, unchanged_parse=parse,
            )

        # A page this caller may not see keeps its raw state and is enriched by no one on its behalf:
        # nothing it enriches reaches the caller's context, and the memo only ever holds a build of every page.
        enrich_started = time.perf_counter()
        states = {
            path: (
                state
                if path in withheld
                else reused[path]
                if (prior := previous.get(path)) is state or _same_raw_state(prior, state)
                else enrich(path, state)
            )
            for path, state in foreground_priority.yielding_in_bulk(context.pages.items())
        }
        report["reused"] = len(states) - report["enriched"] - report["withheld"]
        report["enrich_ms"] = (time.perf_counter() - enrich_started) * 1000.0
    # Candidate validation owns target admission and requires classification.
    if candidate is not None:
        states[candidate.path] = enrich_page_state(
            root, candidate, basis, type_basis,
            relation_definitions=registry, language=language_registry,
            definitions_selection=selection,
        )
    identity = (
        context.identity_census.with_page(candidate, casefold_paths=vault.vault_casefolds(root))
        if candidate is not None
        else context.identity_census
    )
    corpus_registry = registry
    if corpus_registry is None:
        try:
            unarmed = instances.configuration(root) is None
        except ValueError:
            unarmed = False
        # Unarmed, the public overlay is every page's meaning. Armed, each visible
        # page carries its own instance and every other page keeps core meaning.
        corpus_registry = (
            selection.snapshot("relations").typed if unarmed else context.registry
        )

    def derive(
        page_states: Mapping[str, SemanticPageState], view: Any, *, patching: SemanticCorpusContext | None
    ) -> SemanticCorpusContext:
        """The corpus of `page_states` for the writer view `view`: `patching` by the states that differ, else in full.

        Enrichment changes interpretation, not titles, paths or structural census inputs, so the
        structural context's resolver and activation census stand for any enrichment.
        """
        if patching is not None:
            patched = _context_with_page_delta(
                patching,
                page_states,
                tuple(dict.fromkeys(
                    path for path in (*page_states, *patching.pages)
                    if patching.pages.get(path) is not page_states.get(path)
                )),
                registry=corpus_registry,
                identity_census=identity,
                writer_visibility=view,
                resolver_source=context,
                activation_census=context.activation_census,
                withheld=withheld,
            )
            if patched is not None:
                return patched
        resolver = _WikilinkResolverView(
            full_paths=context.resolver_full_paths,
            kb_stripped=context.resolver_kb_stripped,
            stems=context.resolver_stems,
            titles=context.resolver_titles,
            candidates_by_key=context.resolver_candidates_by_key,
            link_index=context.resolver_link_index,
            rule_cache=context.obsidian_rule,
        )
        facts = _derive_relation_facts(root, page_states, resolver, corpus_registry)  # type: ignore[arg-type]
        return _context_from_resolved_state(
            root, page_states, corpus_registry, identity,
            entries=context.resolver_entries,
            resolver=resolver,  # type: ignore[arg-type]
            facts=facts,
            writer_visibility=view,
            validated_census=context.activation_census,
        )

    if candidate is not None:
        emit_enrichment()
        return _context_from_state_map(
            root, states, corpus_registry, identity, writer_visibility=writer_visibility,
        ), census
    if withheld or memo_key is None:
        # This caller's context is its own: cut from the owner's memo when it validates it, else built in
        # full, and never kept.
        report["kept"] = "withheld" if withheld else "no_key"
        derive_started = time.perf_counter()
        derived = derive(states, writer_visibility, patching=memo[2] if memo is not None else None)
        report["derive_ms"] += (time.perf_counter() - derive_started) * 1000.0
        emit_enrichment()
        return derived, census
    # The shared enrichment stands for no caller: it carries no writer view.
    derive_started = time.perf_counter()
    enriched = derive(states, None, patching=memo[2] if memo is not None else None)
    report["derive_ms"] += (time.perf_counter() - derive_started) * 1000.0
    # The reused states keep this basis object, so record the dependency it will have once a
    # later read loads it.
    dependency = (basis.dependency, type_basis.loaded_dependency(), definitions, supplied)
    if prospective is not None and reuse is not None and stale is not None and dependency[:2] != stale[1][:2]:
        # A detached pass can meet a newer classification while it parses an affected page.
        # In that case the result cannot stand for the classifications it kept.
        report["kept"] = "prospective"
        emit_enrichment()
        return context, census
    # An "unavailable" overlay is one that this caller could not admit or read: no other caller can
    # match it, so it is no enrichment to share, and it must not replace one that others can.
    if not any(vocabulary_registry.dependency_unavailable(each) for each in dependency[:2]):
        request_budget.checkpoint()
        with _CORPUS_CONTEXT_CACHE_LOCK:
            cached = _CORPUS_CONTEXT_CACHE.get(memo_key[0])
            result = (context, dependency, enriched, states)
            if prospective is not None:
                if selection.applied_prospective and writer_visibility is None and cached is not None:
                    alternatives = _PREPARED_ENRICHMENT.setdefault(memo_key, {})
                    alternatives[dependency[2:]] = result
                    if len(alternatives) > 2:
                        alternatives.pop(next(iter(alternatives)))
                report["kept"] = "prospective" if cached is not None else "no_entry"
            elif cached is not None:
                # A commit or derivation batch that replaced the resident entry while this build
                # ran must not discard a valid enrichment: exact hits still key the memo to its
                # context. An overlapping build may already have left a memo for another context;
                # it wins only while that context is the resident one and this build's is not —
                # a memo on any other context serves only the builds already holding it (a census
                # point cannot order contexts that different lineages produced).
                existing = _ENRICHED_CONTEXT_MEMO.get(memo_key)
                if existing is not None and existing[0] is cached[1] and context is not cached[1]:
                    report["kept"] = "superseded"
                else:
                    _ENRICHED_CONTEXT_MEMO[memo_key] = result
                    alternatives = _PREPARED_ENRICHMENT.get(memo_key, {})
                    if alternatives.get(dependency[2:]) is memo and memo is not None:
                        alternatives.pop(dependency[2:])
                    report["kept"] = "written"
            else:
                report["kept"] = "no_entry"
    else:
        report["kept"] = (
            "unavailable_status"
            if vocabulary_registry.dependency_unavailable(dependency[0])
            else "unavailable_type"
        )
    if writer_visibility is not None:
        enriched = replace(enriched, writer_visibility=writer_visibility)
    emit_enrichment()
    return enriched, census


def _event_miss_reason(
    root: Path,
    cache_key: tuple[str, str],
    checkpoint: freshness.FreshnessCheckpoint,
    relation_definitions: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> str:
    """Name why the event-hit proof failed, for the walk's log line; reads only.

    On the S1 arm a store-mode vault is proved by the store, not by events, and its freshness
    registry is live only after a warm-up seeds it, so its miss is named by the store proof that
    failed (``_store_resident_entry``). Naming it by the registry called every such miss
    ``registry_not_live``. With the switch off every miss keeps its label from before the change.
    """
    store_mode = _worker_writes() and _store_census_owns(root) is not None
    with _CORPUS_CONTEXT_CACHE_LOCK:
        entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
        caption = _CORPUS_CONTEXT_EVENT_CHECKPOINTS.get(cache_key)
        language_hash = _CORPUS_CONTEXT_LANGUAGE_HASHES.get(cache_key)
    if not store_mode and checkpoint.triple is None:
        return "registry_not_live"
    if entry is None:
        return "cache_cold"
    if not store_mode:
        if caption is None:
            return "caption_none"
        if caption != checkpoint:
            bridge = freshness.delta_since(root, "vault", caption)
            if bridge.complete:
                return "caption_behind_bridge_complete"
            return "caption_behind_bridge_incomplete"
    if language_hash != f"{language.schema_version}:{language.content_hash}":
        return "language_registry_changed"
    if (entry[1].registry.core_version, entry[1].registry.extension_hash) != (
        relation_definitions.core_version,
        relation_definitions.extension_hash,
    ):
        return "relation_registry_changed"
    config = _config_census(root)
    if config is None:
        return "config_unreadable" if store_mode else "config_changed"
    recorded = _stored_config_census(entry[0])
    if _without_commit_point(config) != _without_commit_point(recorded):
        # An access policy, overlay or registry pass input moved, or on the S1 arm the store's
        # lineage (a takeover writes a new instance): a rebuild by design.
        return "config_changed"
    if config != recorded:
        # A store commit, which no file event reports, that no advance has reached.
        return "store_changed"
    # Every input above holds, so in store mode the walk of the files that it does not own failed.
    return "unowned_files_changed" if store_mode else "config_changed"


def _record_store_thread_corpus_work(root: Path, counter: str) -> None:
    from .collection_store.runtime import on_store_thread

    if on_store_thread(root):
        metrics.inc_counter(counter)


def _build_corpus_context_with_census(
    vault_root: Path,
    *,
    candidate: SemanticPageState | None = None,
    registry: relation_registry.RelationRegistry | None = None,
    language_registry: semantic_language_registry.SemanticLanguageRegistry | None = None,
    warm: bool = False,
    join_deadline: float | None = None,
    writer_proof: tuple[Path, tuple[tuple, SemanticCorpusContext]] | None = None,
    lookups: int = _CORPUS_SWAP_ATTEMPTS,
) -> tuple[SemanticCorpusContext, tuple | None]:
    """``build_corpus_context`` plus the exact census that validated it.

    ``lookups`` bounds how often it starts again because the vault moved while it reconciled the
    resident entry; then it builds.

    Identical corpus/cache mechanics to ``build_corpus_context`` (that
    function is a thin wrapper over this one) — the only difference is a
    second return so a caller about to compute ``corpus_validity_token`` can
    reuse the census this call already walked instead of paying for another
    one. The census is ``None`` whenever no single walk unambiguously matches
    the returned context: candidate-bearing builds, a disabled cache, a
    registry that does not match disk, a cold build whose post-publish
    reconciliation never stabilized (it is still cached, uncaptioned, for the
    next reader's census walk to confirm), or an in-flight-dedup waiter (it only
    confirmed its own pre-wait walk matched the flight it is chasing, not
    whatever the owning build's stabilization loop settles on or gives up on
    afterward). A caller that gets ``None`` here has no cheaper option than
    its own fresh walk — same as before this existed.
    """
    request_budget.checkpoint()
    root = Path(vault_root)
    relation_definitions = registry or relation_registry.core_registry()
    language = language_registry or semantic_language_registry.core_registry()
    from .collection_store import runtime

    forbid_store_build = refuses_build(root)

    census: tuple | None = None
    cache_key: tuple[str, str] | None = None
    miss_reason = "not_event_cached"
    if candidate is None and corpus_context_cache_enabled():
        cache_key = _corpus_cache_key(root)
        event_checkpoint = freshness.consumer_checkpoint(root, "vault")
        if event_checkpoint.triple is not None:
            event_entry = _published_corpus_entry(
                root, cache_key, event_checkpoint, relation_definitions, language
            )
            if event_entry is not None:
                log.info(
                    "semantic corpus context event-hit pages=%d",
                    len(event_entry[1].pages),
                )
                return event_entry[1], event_entry[0]
        store_entry = _store_resident_entry(
            root, cache_key, relation_definitions, language, writer_proof=writer_proof
        )
        if (
            store_entry is None
            and runtime.worker_writes_enabled()
            and _store_census_owns(root) is not None
            and advance_corpus_to_audit_point(root, for_reader=True)
        ):
            store_entry = _store_resident_entry(root, cache_key, relation_definitions, language)
        if store_entry is not None:
            log.info(
                "semantic corpus context store-hit pages=%d", len(store_entry[1].pages)
            )
            return store_entry[1], store_entry[0]
        if forbid_store_build:
            raise _store_corpus_warming(root)
        miss_reason = _event_miss_reason(
            root, cache_key, event_checkpoint, relation_definitions, language
        )
        # This walk's meaning is only settled by the branch it lands in, and
        # every one of those branches decides while a cache lock is held. So
        # the disposition is recorded in place and emitted by `_census_walk_log`
        # on the way out, once every lock below has released.
        with _census_walk_log() as walk_log:
            started = time.perf_counter()
            census = _corpus_census(root)
            census_ms = (time.perf_counter() - started) * 1000.0
            # Claimed by whichever branch below consumes it; resolved on the
            # way out if none does (see `_census_walk_log`).
            walk = [census_ms, _CENSUS_WALK_UNDECIDED]
            walk_log.append(walk)
            if census is not None and _registries_match_disk(
                root, relation_definitions, language
            ):
                with _CORPUS_CONTEXT_CACHE_LOCK:
                    entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
                if entry is not None and entry[0] == census:
                    with request_budget.locked(_CORPUS_CONTEXT_UPDATE_LOCK), _CORPUS_CONTEXT_CACHE_LOCK:
                        current = _CORPUS_CONTEXT_CACHE.get(cache_key)
                        if current is not entry:
                            entry = current
                        elif entry[0] == census:
                            current_checkpoint = freshness.consumer_checkpoint(
                                root, "vault"
                            )
                            _caption_corpus_context_locked(cache_key, current_checkpoint)
                            log.info(
                                "semantic corpus context reused pages=%d census_ms=%.1f "
                                "event_miss=%s",
                                len(entry[1].pages),
                                census_ms,
                                miss_reason,
                            )
                            walk[1] = "hit"
                            return entry[1], entry[0]
                    if entry is not None and entry[0] == census:
                        with _CORPUS_CONTEXT_CACHE_LOCK:
                            if _CORPUS_CONTEXT_CACHE.get(cache_key) is entry:
                                walk[1] = "hit"
                                return entry[1], entry[0]
                if entry is not None:
                    changed_paths = _markdown_census_delta(entry[0], census)
                    if changed_paths is not None:
                        started = time.perf_counter()
                        # No changed page: only the store revision moved, as a commit of no page
                        # that a build reads moves it. The context stands for the new census.
                        if changed_paths:
                            _record_store_thread_corpus_work(root, "evermatter_store_thread_corpus_reconciles_total")
                        context = entry[1] if not changed_paths else _reconcile_markdown_delta(
                            root,
                            entry[1],
                            changed_paths,
                            relation_definitions=relation_definitions,
                            language=language,
                        )
                        with request_budget.locked(_CORPUS_CONTEXT_UPDATE_LOCK):
                            confirmed = _deferred_corpus_census(root, walk_log, "census")
                            with _CORPUS_CONTEXT_CACHE_LOCK:
                                current = _CORPUS_CONTEXT_CACHE.get(cache_key)
                                if (
                                    confirmed == census
                                    and current is entry
                                    and not _store_census_behind(census, entry[0])
                                ):
                                    _CORPUS_CONTEXT_CACHE[cache_key] = (census, context)
                                    _CORPUS_CONTEXT_LANGUAGE_HASHES[cache_key] = (
                                        f"{language.schema_version}:{language.content_hash}"
                                    )
                                    current_checkpoint = freshness.consumer_checkpoint(
                                        root, "vault"
                                    )
                                    _caption_corpus_context_locked(
                                        cache_key, current_checkpoint
                                    )
                                    log.info(
                                        "semantic corpus context reconciled pages=%d "
                                        "changed=%d reconcile_ms=%.1f census_ms=%.1f "
                                        "event_miss=%s",
                                        len(context.pages),
                                        len(changed_paths),
                                        (time.perf_counter() - started) * 1000.0,
                                        census_ms,
                                        miss_reason,
                                    )
                                    walk[1] = "patch"
                                    return context, census
                        if current is not None and confirmed == census:
                            # Another thread's entry stays, such as one that a commit's hook
                            # advanced. It is no proof of the files that this walk saw.
                            walk[1] = "patch"
                            return context, census
                        if current is not None and lookups > 1:
                            # The vault moved, perhaps by a commit whose hook has yet to advance the
                            # entry. Another lookup reparses a few pages; a build parses them all.
                            walk[1] = "patch"
                            return _build_corpus_context_with_census(
                                root,
                                registry=registry,
                                language_registry=language_registry,
                                warm=warm,
                                join_deadline=join_deadline,
                                lookups=lookups - 1,
                            )
            else:
                census = None

    if forbid_store_build:
        raise _store_corpus_warming(root)
    flight: _CorpusContextFlight | None = None
    if census is not None and cache_key is not None:
        registry_identity = (
            relation_definitions.core_version,
            relation_definitions.extension_hash,
        )
        language_identity = (language.schema_version, language.content_hash)
        flight, owns_flight = _claim_corpus_context_flight(
            cache_key, census, relation_definitions, language
        )
        if not owns_flight:
            initial_join = join_deadline is None
            if not warm and initial_join:
                join_deadline = time.monotonic() + _CORPUS_CONTEXT_JOIN_TIMEOUT_SECONDS
            same_inputs = (
                flight.census == census
                and flight.registry_identity == registry_identity
                and flight.language_identity == language_identity
            )
            completed = flight.done.is_set()
            if not completed:
                if warm:
                    # Startup owns the build lifetime, not an interactive budget. A store-mode warm
                    # runs as foreground work (`warmup.warm_all`), and a bulk pass may own the flight.
                    with foreground_priority.outside_foreground():
                        completed = flight.done.wait()
                else:
                    assert join_deadline is not None
                    # Recursive handoffs share one interactive waiting budget.
                    remaining = (
                        _CORPUS_CONTEXT_JOIN_TIMEOUT_SECONDS
                        if initial_join
                        else max(0.0, join_deadline - time.monotonic())
                    )
                    # Any thread may own the flight, a bulk pass included.
                    check = request_budget.current_checkpoint()
                    if check is not None:
                        remaining = min(remaining, check.remaining())
                    with foreground_priority.awaiting_bulk():
                        completed = flight.done.wait(timeout=remaining)
                request_budget.checkpoint()
            if not completed or (
                not warm
                and (not same_inputs or flight.discarded)
                and join_deadline is not None
                and time.monotonic() >= join_deadline
            ):
                raise OpError(
                    "MUTATION_WARMING",
                    "semantic corpus context is still being built",
                    details={
                        "status": "retryable",
                        "committed": False,
                        "retry_after_ms": 2000,
                        **_rereading(cache_key),
                    },
                )
            if not same_inputs or flight.discarded:
                return _build_corpus_context_with_census(
                    root,
                    candidate=candidate,
                    registry=registry,
                    language_registry=language_registry,
                    warm=warm,
                    join_deadline=join_deadline,
                )
            if flight.error is not None:
                raise flight.error
            if warm:
                # Recheck admitted cache state; a foreign census is not this warmer's proof.
                return _build_corpus_context_with_census(
                    root,
                    candidate=candidate,
                    registry=registry,
                    language_registry=language_registry,
                    warm=True,
                    join_deadline=join_deadline,
                )
            assert flight.result is not None
            # Not `census`: that is this WAITER's own pre-wait walk, pinned
            # only to confirm it is chasing the same flight (`same_inputs`
            # above). The owner's stabilization loop can still reconcile
            # `flight.result` to a different final census after that check,
            # or give up entirely -- either way this waiter has no census
            # that is honestly known to match the context it is returning.
            return flight.result, None

    try:
        if flight is not None:
            with _CORPUS_CONTEXT_CACHE_LOCK:
                late_entry = _CORPUS_CONTEXT_CACHE.get(cache_key)
            if late_entry is not None and late_entry[0] == census:
                # A publisher filled the cache before this claim. Reuse its
                # entry through the maintained lookup, without another parse.
                redundant_flight, flight = flight, None
                redundant_flight.discarded = True
                _finish_corpus_context_flight(cache_key, redundant_flight)
                return _build_corpus_context_with_census(
                    root,
                    candidate=candidate,
                    registry=registry,
                    language_registry=language_registry,
                    warm=warm,
                    join_deadline=join_deadline,
                )
        started = time.perf_counter()
        _record_store_thread_corpus_work(root, "evermatter_store_thread_corpus_builds_total")
        context = _build_corpus_context_uncached(
            root,
            candidate=candidate,
            relation_definitions=relation_definitions,
            language=language,
        )
        build_ms = (time.perf_counter() - started) * 1000.0
        metrics.observe_duration_ms(
            "evermatter_corpus_build_ms",
            build_ms,
            {"caller": current_call_context(), "outcome": "rebuild"},
        )
        stored = False
        kept_unconfirmed = False
        if census is not None and cache_key is not None:
            # Entered outside the update lock, so its queued samples are
            # emitted only after that lock releases.
            with _census_walk_log() as publish_log, request_budget.locked(_CORPUS_CONTEXT_UPDATE_LOCK):
                stable_census = census
                # A busy watcher/media worker can change Markdown while the cold
                # build runs. Once publication begins, serialize with event
                # freshness+cache updates, absorb exact deltas, then stamp the same
                # state atomically so a newer event context cannot be overwritten.
                # A store commit's hook takes no update lock. When it replaced the entry
                # during a census, the next census absorbs its commit too.
                for _ in range(3):
                    request_budget.checkpoint()
                    with _CORPUS_CONTEXT_CACHE_LOCK:
                        seen = _CORPUS_CONTEXT_CACHE.get(cache_key)
                    confirmed = _deferred_corpus_census(root, publish_log, "census")
                    if confirmed == stable_census:
                        with _CORPUS_CONTEXT_CACHE_LOCK:
                            replaced = _CORPUS_CONTEXT_CACHE.get(cache_key) is not seen
                        if replaced:
                            continue
                        break
                    if confirmed is None:
                        stable_census = None
                        break
                    changed_paths = _markdown_census_delta(stable_census, confirmed)
                    if changed_paths is None:
                        stable_census = None
                        break
                    if changed_paths:
                        _record_store_thread_corpus_work(root, "evermatter_store_thread_corpus_reconciles_total")
                        context = _reconcile_markdown_delta(
                            root,
                            context,
                            changed_paths,
                            relation_definitions=relation_definitions,
                            language=language,
                        )
                    stable_census = confirmed
                else:
                    confirmed = None
                if confirmed == stable_census and stable_census is not None:
                    census = stable_census
                    with _CORPUS_CONTEXT_CACHE_LOCK:
                        # A store commit's hook takes no update lock. An entry that it advanced
                        # after the last census, or past this request's pinned snapshot, is newer
                        # than this build, so it stays.
                        current = _CORPUS_CONTEXT_CACHE.get(cache_key)
                        if current is None or (
                            current is seen and not _store_census_behind(census, current[0])
                        ):
                            _CORPUS_CONTEXT_CACHE[cache_key] = (census, context)
                            _CORPUS_CONTEXT_LANGUAGE_HASHES[cache_key] = (
                                f"{language.schema_version}:{language.content_hash}"
                            )
                            current_checkpoint = freshness.consumer_checkpoint(root, "vault")
                            _caption_corpus_context_locked(cache_key, current_checkpoint)
                            _trim_corpus_cache_locked(cache_key)
                            stored = True
                elif stable_census is not None:
                    # Writes outran every confirmation. The context matches its
                    # last census for each page that census still describes, and
                    # a page changed since differs from it, so the next reader's
                    # census walk reparses only that page. Uncaptioned: no single
                    # checkpoint describes this context, so no event serves it
                    # without a walk. Dropping it made that reader, or a promoted
                    # standby, pay the whole cold build again.
                    with _CORPUS_CONTEXT_CACHE_LOCK:
                        current = _CORPUS_CONTEXT_CACHE.get(cache_key)
                        if current is None or (
                            current is seen and not _store_census_behind(stable_census, current[0])
                        ):
                            _CORPUS_CONTEXT_CACHE[cache_key] = (stable_census, context)
                            _CORPUS_CONTEXT_LANGUAGE_HASHES[cache_key] = (
                                f"{language.schema_version}:{language.content_hash}"
                            )
                            _drop_corpus_caption_locked(cache_key)
                            _trim_corpus_cache_locked(cache_key)
                            kept_unconfirmed = True
                    if kept_unconfirmed:
                        log.info("semantic corpus context kept unconfirmed: writes outran the census")
        log.info(
            "semantic corpus context built pages=%d build_ms=%.1f cached=%s event_miss=%s",
            len(context.pages),
            build_ms,
            "unconfirmed" if kept_unconfirmed else stored,
            miss_reason,
        )
    except BaseException as error:
        if flight is not None:
            if isinstance(error, request_budget.ReadBudgetExhausted):
                flight.discarded = True
            else:
                flight.error = error
            _finish_corpus_context_flight(cache_key, flight)
        raise
    if flight is not None:
        flight.result = context
        _finish_corpus_context_flight(cache_key, flight)
    if stored or kept_unconfirmed:
        _catch_up_published_corpus(root, stable_census)
    return context, (census if stored else None)


def _build_corpus_context_uncached(
    root: Path,
    *,
    candidate: SemanticPageState | None,
    relation_definitions: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> SemanticCorpusContext:
    """The corpus context from every page. The build reads the vault's mode once, not once for each page."""
    from .vault_store import mode

    with mode.read_mode_scope(root):
        return _corpus_context_of_every_page(
            root, candidate=candidate, relation_definitions=relation_definitions, language=language,
        )


def _corpus_context_of_every_page(
    root: Path,
    *,
    candidate: SemanticPageState | None,
    relation_definitions: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> SemanticCorpusContext:
    def read() -> SemanticCorpusContext:
        return _read_every_page(
            root, candidate=candidate, relation_definitions=relation_definitions, language=language,
        )

    with access.held_policy(root) as moved:
        context = read()
        if not moved():
            return context
    # The Access rules changed while the pages were read. This pass reads them for each page, as they are now.
    return read()


def _read_every_page(
    root: Path,
    *,
    candidate: SemanticPageState | None,
    relation_definitions: relation_registry.RelationRegistry,
    language: semantic_language_registry.SemanticLanguageRegistry,
) -> SemanticCorpusContext:
    request_budget.checkpoint()
    from . import capture_inventory

    raw_inputs = {}
    states: dict[str, SemanticPageState] = {}
    candidate_path = candidate.path if candidate is not None else None
    eligible: dict[str, Path] = {}
    # Closed pages stay: the context is matched with the file registry, which lists each page. Its readers filter.
    paths = find_corpus.corpus_paths(
        root, "vault", lambda **walk: vault.walk_vault_md(root, **walk), with_closed_pages=True
    )
    # A stored page's path is the store's: resolving its file would stat a projection.
    store_mode = isinstance(paths, find_corpus.StoreCorpus)
    stored = {root.joinpath(*meta.path.split("/")): meta.path for meta in paths.pages} if store_mode else {}
    for disk_path in sorted(paths, key=lambda item: item.as_posix()):
        request_budget.checkpoint()
        rel_path = stored.get(disk_path)
        if rel_path is None:
            try:
                rel_path = disk_path.resolve().relative_to(root.resolve()).as_posix()
            except ValueError:
                continue
        if rel_path != candidate_path:
            eligible[rel_path] = disk_path

    # One basis for the whole build: a basis for each page would load the note-type registry once a page.
    # The census that captions the build holds the overlay, so a build that stands read one overlay.
    owner_type_basis = note_types.Basis(root, owner_local=True)
    # What this build replaces. The enriched corpus keeps its state of each page that did not change, and that
    # state shares the document held here, so the new structural state takes the same one when it is equal.
    replaced = resident_pages(root)

    def consume(rel_path: str, source: str, header: _ParsedHeader | None = None) -> None:
        if capture_inventory.raw_path(root, rel_path):
            raw_inputs[rel_path] = capture_inventory.input_from_bytes(root, rel_path, source.encode("utf-8"))
        if rel_path in eligible:
            state = _parse_page_state(
                root,
                rel_path,
                source,
                relation_registry=relation_definitions,
                language_registry=language,
                owner_type_basis=owner_type_basis,
                retain_candidates=False,
                parsed_header=header,
            )
            held = replaced.get(rel_path)
            if held is not None and held.source_hash == state.source_hash and held.document == state.document:
                state = replace(state, document=held.document)
            states[rel_path] = state

    identity_census, _ = _build_identity_census(root, consume=consume)
    split = managed_splitter()
    for rel_path, disk_path in eligible.items():
        request_budget.checkpoint()
        if split(rel_path) is not None:
            continue
        source = _read_loose_page(root, rel_path, disk_path)
        if source is not None:
            consume(rel_path, source)
    if candidate is not None:
        states[candidate.path] = candidate
        identity_census = identity_census.with_page(
            candidate, casefold_paths=vault.vault_casefolds(root)
        )
    return _context_from_state_map(
        root,
        states,
        _copy_registry(relation_definitions),
        identity_census,
        capture_inventory=capture_inventory.collect(root, raw_inputs),
        unparsed_titles=(
            _unparsed_titles(
                root,
                {rel: path for rel, path in eligible.items() if rel not in states},
                frozenset(stored.values()),
            )
            if store_mode
            else None
        ),
    )


def _unparsed_titles(
    root: Path, skipped: Mapping[str, Path], stored: frozenset[str]
) -> Mapping[str, str | None]:
    """The title that the writer's resolver build indexes for each ``skipped`` corpus path.

    A stored page's title comes from the store's bytes, a file's from the disk, and a path that
    cannot be read is indexed with no title, as ``WikilinkResolver`` builds it.
    """
    from .vault_store import read

    bodies: Mapping[str, bytes] = {}
    held = [rel for rel in skipped if rel in stored]
    if held:
        with read.snapshot(root) as view:
            bodies = view.bodies(held)
    titles: dict[str, str | None] = {}
    for rel, disk_path in skipped.items():
        if rel not in stored:
            titles[rel] = vault.WikilinkResolver.read_title(disk_path)
        elif rel in bodies:  # a stored page that the store no longer holds is not in a build either
            titles[rel] = vault.display_title_from_bytes(bodies[rel], rel)
    return MappingProxyType(titles)


def _read_loose_page(root: Path, rel_path: str, disk_path: Path) -> str | None:
    """The text of a Markdown page outside the Knowledge Base that the walk yields; None when it is skipped.

    The cold build and the page delta share this rule. A file that is not UTF-8 text, or that the process
    cannot read, is no page state; one in a read-write governed folder refuses the build instead.
    """
    try:
        return _read_corpus_source(root, disk_path)
    except (OSError, UnicodeDecodeError) as error:
        if (
            activation.is_managed_governed_path(root, disk_path)
            and access.access_tier(root, rel_path) == access.TIER_READ_WRITE
        ):
            raise activation_manifest.ActivationManifestError(
                activation_manifest.MANIFEST_PAGE_UNREADABLE,
                f"could not read governed semantic page {disk_path}: {error}",
            ) from error
        return None


def _read_corpus_source(root: Path, path: Path) -> str:
    if request_budget.current_checkpoint() is None:
        return vault.read_bytes_without_pinning(path, root).decode("utf-8")
    return vault.read_guarded_text(root, path)[0]


UNREADABLE_PAGE_CODES = frozenset(
    {activation_manifest.MANIFEST_PAGE_UNREADABLE, activation_manifest.CENSUS_PAGE_UNREADABLE}
)


def _unreadable_identity_page(
    root: Path, rel: str, path: Path
) -> activation_manifest.ActivationManifestError:
    """The refusal for a page that the identity census admits and cannot read."""
    code = (
        activation_manifest.MANIFEST_PAGE_UNREADABLE
        if activation.is_managed_governed_path(root, path)
        and access.access_tier(root, rel) == access.TIER_READ_WRITE
        else activation_manifest.CENSUS_PAGE_UNREADABLE
    )
    return activation_manifest.ActivationManifestError(
        code,
        f"could not safely inspect stable identity at {rel}",
    )


#: What `vault.parse_frontmatter` returns for a page whose line breaks are all LF.
_ParsedHeader = tuple[dict[str, Any], str, str | None]


def _page_header(source: str) -> tuple[str | None, _ParsedHeader]:
    """The stable identity that the identity census reads from a page's text, and the parse that it read it from.

    One broken page never blocks writes to the others. The parse is the lenient one that every read uses,
    so a page with a repeated key keeps its identity from a second page exactly as references resolve it.
    The audit names such a page (`frontmatter_compliance`), and a write to it says which line to fix.
    """
    # Newlines as `_parse_page_state` and the reference scan read them:
    # on raw bytes a CR-only page shows no frontmatter, so no identity.
    logical_source = source.replace("\r\n", "\n").replace("\r", "\n")
    header = vault.parse_frontmatter(logical_source)
    return read_identity(header[0]).id, header


def _casefolded_name(item: os.DirEntry) -> str:
    return item.name.casefold()


def _build_identity_census(
    root: Path,
    *,
    consume: Callable[[str, str, _ParsedHeader], None] | None = None,
) -> tuple[StableIdentityCensus, Mapping[str, str]]:
    """Validate canonical KB pages and immediately consume each page's raw text and parsed header."""
    request_budget.checkpoint()
    kb = vault.kb_root(root)
    entries: list[StableIdentityEntry] = []
    owned = _store_census_owns(root)

    def admit(rel: str, source: str) -> None:
        stable_id, header = _page_header(source)
        entries.append(StableIdentityEntry(rel, stable_id))
        if consume is not None:
            consume(rel, source, header)

    def unreadable(rel: str, path: Path) -> activation_manifest.ActivationManifestError:
        return _unreadable_identity_page(root, rel, path)

    def unsafe_entry() -> activation_manifest.ActivationManifestError:
        return activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_UNSAFE_ENTRY",
            "stable-identity census contains a filesystem alias",
        )

    def name(folder: find_corpus.WalkFolder, entry_name: str, directory: bool) -> bool:
        if _prune_identity_census_name(entry_name, at_kb_root=folder.top):
            return False
        # The store holds this path's pages; their files are projections it reads below.
        if owned is not None and owned(folder.below + entry_name):
            return False
        # Filter a file BEFORE the stat. The managed root also holds
        # SQLite's transient sidecars (`.embeddings.sqlite-shm`, `-wal`),
        # created and dropped as embedding connections open and close.
        # They are not census input, so statting them bought nothing and
        # cost a race: the sidecar could vanish in the window between the
        # listing and the stat, and the FileNotFoundError escalated into a
        # hard census failure (#528). A folder entry, a link included, is
        # always stat'ed, so an alias meets the kind test whatever its name.
        return directory or _markdown_name(entry_name)

    def kind(entry: find_corpus.WalkEntry, info: os.stat_result) -> str | None:
        # Alias refusal applies to EVERY entry that the name rule admits, exactly as
        # before: an aliased subtree can hide or duplicate pages whatever its name.
        if stat.S_ISLNK(info.st_mode) or vault._is_reparse(info):
            raise unsafe_entry()
        if stat.S_ISDIR(info.st_mode):
            return "dir"
        if not _markdown_name(entry.name):
            return None
        if not stat.S_ISREG(info.st_mode):
            raise activation_manifest.ActivationManifestError(
                "IDENTITY_CENSUS_NONREGULAR_MARKDOWN",
                "stable-identity census contains nonregular Markdown",
            )
        # A file with another hard link is read, as it always was.
        return "md"

    def unlisted(_directory: str, error: OSError) -> None:
        raise activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_ENUMERATION_FAILED",
            "could not enumerate the stable-identity census",
        ) from error

    def unstatted(_entry: find_corpus.WalkEntry, error: OSError) -> None:
        if isinstance(error, FileNotFoundError):
            # Deleted between the listing and the stat. The census is a
            # snapshot, not a lock — a page that no longer exists is simply
            # not in it, and change detection belongs to the freshness
            # machinery. Every other OSError still fails closed.
            return
        raise activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_ENTRY_UNREADABLE",
            "could not inspect a stable-identity census entry",
        ) from error

    def walk(directory: Path) -> None:
        prefix = directory.relative_to(root).as_posix()
        for entry, _info in find_corpus.walk_tree(
            directory,
            find_corpus.EntryRule(name, kind),
            prefix="" if prefix == "." else prefix,
            sort_key=_casefolded_name,
            checkpoint=request_budget.checkpoint,
            on_list_error=unlisted,
            on_stat_error=unstatted,
        ):
            path = Path(entry.path)
            rel = entry.rel
            try:
                source = _read_corpus_source(root, path)
            except FileNotFoundError:
                # Deleted between the stat and the read: the same window #528
                # closed one call earlier, and the same answer. Splitting the
                # two would make the census's verdict depend on which
                # microsecond a deletion landed in, and that says nothing about
                # the vault -- a page that no longer exists is simply not in
                # this snapshot, and change detection belongs to freshness.
                #
                # Only absence is tolerated. Every other OSError and any decode
                # failure still fails closed below, because those mean the page
                # is there and cannot be trusted, which is a different fact
                # about the tree and one the census exists to refuse on.
                #
                # `_stable_identity_for_path` keeps the strict behaviour: a
                # caller that named one page is owed an answer about that page,
                # so a vanished one is a real result there rather than an entry
                # missing from a snapshot.
                continue
            except (OSError, UnicodeDecodeError) as error:
                raise unreadable(rel, path) from error
            admit(rel, source)

    def stored_pages() -> None:
        # The walk's name rules, applied to each folder and file name of a stored page's path.
        from .vault_store import read

        split = managed_splitter()
        with read.snapshot(root) as view:
            members = [
                meta.path for meta in view.pages(managed_join("")) if _stored_identity_member(split, meta.path)
            ]
            for start in range(0, len(members), read.KEYS_PER_QUERY):
                request_budget.checkpoint()
                chunk = members[start : start + read.KEYS_PER_QUERY]
                bodies = view.bodies(chunk)
                for rel in chunk:
                    admit(rel, _decode_stored_identity_source(root, rel, bodies[rel]))

    if owned is not None:
        stored_pages()
    try:
        root_info = kb.lstat()
    except FileNotFoundError:
        if owned is not None:
            return StableIdentityCensus(tuple(entries)), MappingProxyType({})
        return StableIdentityCensus(()), MappingProxyType({})
    except OSError as error:
        raise activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_ROOT_UNREADABLE",
            "managed root is unavailable for identity census",
        ) from error
    if (
        not stat.S_ISDIR(root_info.st_mode)
        or stat.S_ISLNK(root_info.st_mode)
        or vault._is_reparse(root_info)
    ):
        raise activation_manifest.ActivationManifestError(
            "IDENTITY_CENSUS_UNSAFE_ROOT",
            "managed root is unsafe for identity census",
        )
    walk(kb)
    return (
        StableIdentityCensus(tuple(entries), _reference_only_entries(root)),
        MappingProxyType({}),
    )


def build_stable_identity_census(vault_root: Path) -> StableIdentityCensus:
    """Re-derive UUID ownership without building or parsing a semantic corpus."""
    census, _ = _build_identity_census(Path(vault_root))
    return census


def _context_from_state_map(
    root: Path,
    states: Mapping[str, SemanticPageState],
    registry: relation_registry.RelationRegistry,
    identity_census: StableIdentityCensus,
    *,
    writer_visibility: Any = _DECIDE,
    prior_claims: Any = None,
    capture_inventory: Any = None,
    unparsed_titles: Any = None,
) -> SemanticCorpusContext:
    request_budget.checkpoint()
    ordered_pages = {path: states[path] for path in sorted(states)}
    entries = tuple((path, ordered_pages[path].title) for path in ordered_pages)
    resolver = vault.WikilinkResolver.from_entries(root, entries)
    resolver.bound_claims = prior_claims
    facts = _derive_relation_facts(root, ordered_pages, resolver, registry)
    return _context_from_resolved_state(
        root,
        ordered_pages,
        registry,
        identity_census,
        entries=entries,
        resolver=resolver,
        facts=facts,
        writer_visibility=writer_visibility,
        prior_claims=prior_claims,
        capture_inventory=capture_inventory,
        unparsed_titles=unparsed_titles,
    )


def _stable_topology_replacement(
    context: SemanticCorpusContext, state: SemanticPageState
) -> bool:
    """Whether `state` can replace its page by re-deriving it and the pages that link into it.

    Relation fact identities count occurrences per authored identity across the
    whole corpus, so a page that shares its `exomem_id` with another page is
    never re-derived alone.
    """
    current = context.pages.get(state.path)
    if current is None:
        return False
    # The same page set the occurrence count runs over, not the KB-only census.
    if state.identity_kind == "exomem_id" and any(
        page.identity_kind == "exomem_id"
        and page.identity == state.identity
        and page.path != state.path
        for page in context.pages.values()
    ):
        return False
    return (
        current.title,
        current.identity_kind,
        current.identity,
        current.page_type,
        current.projects,
        current.language_registry_hash,
        current.relation_registry_hash,
    ) == (
        state.title,
        state.identity_kind,
        state.identity,
        state.page_type,
        state.projects,
        state.language_registry_hash,
        state.relation_registry_hash,
    )


# The most changed pages that an advance derives on the store thread, where every save behind it
# waits. A performance limit only.
_PAGE_DELTA_LIMIT = 64


def _page_delta_limit(pages: int) -> int:
    """The most changed or re-derived pages of a corpus of `pages` that a patch takes.

    A patch reads each changed page, so its cost grows with them and nears a full derivation's
    only when most of the corpus changed. A performance limit only.
    """
    return max(_PAGE_DELTA_LIMIT, pages // 2)


def _activation_candidate(state: SemanticPageState) -> activation_manifest.ActivationCandidate:
    return activation_manifest.ActivationCandidate(
        state.path,
        state.baseline_hash,
        state.identity if state.identity_kind == "exomem_id" else None,
        activation_manifest.recorded_status(state.frontmatter.get("status")),
    )


def _resolver_dependency_keys(root: Path, entries: Mapping[str, str]) -> set[str]:
    """Every key under which a wikilink can reach one of these pages, given each path's title.

    One resolver serves the batch. It holds one title for each path, so a page's old and new title need
    a call each. Read from the resolver's own maps, so the keys are the ones resolution
    uses, in the spelling `_dependency_fold` gives every link key.
    """
    if not entries:
        return set()
    resolver = vault.WikilinkResolver.from_entries(root, entries.items())
    keys = {
        _dependency_fold(key)
        for keys in (resolver.full_paths, resolver.kb_stripped, resolver.stems, resolver.titles)
        for key in keys
    }
    # Step 6 reaches a page through its basename under Obsidian's name key, which differs from a casefold when
    # the two spellings normalise differently.
    keys.update(obsidian_links.basename_key(path) for path in entries)
    return keys


def _patched_resolver_entries(
    entries: tuple[tuple[str, str], ...],
    updated: Mapping[str, str],
    removed: Iterable[str],
) -> tuple[tuple[str, str], ...]:
    """The path-sorted resolver entries with `updated` set and `removed` dropped, without a re-sort."""
    patched = list(entries)
    for path in sorted({*updated, *removed}):
        index = bisect.bisect_left(patched, path, key=operator.itemgetter(0))
        present = index < len(patched) and patched[index][0] == path
        if path in updated:
            if present:
                patched[index] = (path, updated[path])
            else:
                patched.insert(index, (path, updated[path]))
        elif present:
            del patched[index]
    return tuple(patched)


def _context_with_page_delta(
    base: SemanticCorpusContext,
    pages: Mapping[str, SemanticPageState],
    delta: tuple[str, ...],
    *,
    registry: relation_registry.RelationRegistry,
    identity_census: StableIdentityCensus,
    writer_visibility: Any,
    resolver_source: SemanticCorpusContext | None = None,
    activation_census: activation_manifest.ActivationCensus | None = None,
    prior_claims: Any = None,
    withheld: frozenset[str] = frozenset(),
    capture_inventory: Any = None,
    unparsed_titles: Any = None,
) -> SemanticCorpusContext | None:
    """The corpus of `pages` from `base` by re-deriving only what `delta` reaches.

    `delta` lists the paths whose state was added, replaced or removed.
    `resolver_source` is a context that already holds the resolver of `pages`;
    without it the resolver is patched from `base`. `prior_claims`, when given,
    are the claims the links of `pages` resolve prior paths by. `withheld` names the
    paths that `pages` holds as raw states, which a restricted caller's build keeps
    for pages it may not see. Returns None, and the caller derives the whole corpus,
    whenever locality is not provable; the reason goes to the debug log.
    """
    old = base.pages
    delta = tuple(path for path in delta if old.get(path) is not pages.get(path))
    limit = _page_delta_limit(len(pages))
    if len(delta) > limit:
        log.debug("page delta declined: %d changed pages exceed the limit", len(delta))
        return None
    if (registry.core_version, registry.extension_hash) != (
        base.registry.core_version, base.registry.extension_hash,
    ):
        log.debug("page delta declined: the registry differs from the base's")
        return None
    for path in delta:
        before, after = old.get(path), pages.get(path)
        # A withheld page's raw state carries the structural parse's registry hashes, never the selection's that
        # its enriched state has. The delta re-derives the page and every fact that targets it with `registry`
        # below, so the hash difference cannot make a stale fact survive.
        if path not in withheld and before is not None and after is not None and (
            before.relation_registry_hash != after.relation_registry_hash
            or before.language_registry_hash != after.language_registry_hash
        ):
            log.debug("page delta declined: a changed page was parsed under other registries")
            return None

    ordered = pages if all(path in old for path in delta) and all(
        path in pages for path in delta
    ) else {path: pages[path] for path in sorted(pages)}
    if resolver_source is not None:
        entries = resolver_source.resolver_entries
        resolver: Any = _WikilinkResolverView(
            full_paths=resolver_source.resolver_full_paths,
            kb_stripped=resolver_source.resolver_kb_stripped,
            stems=resolver_source.resolver_stems,
            titles=resolver_source.resolver_titles,
            candidates_by_key=resolver_source.resolver_candidates_by_key,
            link_index=resolver_source.resolver_link_index,
            rule_cache=resolver_source.obsidian_rule,
            bound_claims=prior_claims,
        )
    elif any(
        path not in old or path not in pages or old[path].title != pages[path].title
        for path in delta
    ):
        # Patch the base resolver by the changed pages; a rebuild re-adds every page each commit.
        updated = {path: pages[path].title for path in delta if path in pages}
        removed = tuple(path for path in delta if path not in pages)
        entries = _patched_resolver_entries(base.resolver_entries, updated, removed)
        resolver = vault.WikilinkResolver.from_maps(
            base.vault_root,
            full_paths=base.resolver_full_paths,
            kb_stripped=base.resolver_kb_stripped,
            stems=base.resolver_stems,
            titles=base.resolver_titles,
            candidates_by_key=base.resolver_candidates_by_key,
            link_index=base.resolver_link_index,
        )
        resolver.on_entries_changed(updated.items(), removed)
        resolver.bound_claims = prior_claims
    else:
        entries = base.resolver_entries
        resolver = _WikilinkResolverView(
            full_paths=base.resolver_full_paths,
            kb_stripped=base.resolver_kb_stripped,
            stems=base.resolver_stems,
            titles=base.resolver_titles,
            candidates_by_key=base.resolver_candidates_by_key,
            link_index=base.resolver_link_index,
            rule_cache=base.obsidian_rule,
            bound_claims=prior_claims,
        )

    # A link resolves differently only through a key one of these pages held or
    # holds; and a link into a page reads that page's anchors and type.
    keys: set[str] = set()
    for states in (old, pages):
        changed = (states.get(path) for path in delta)
        keys |= _resolver_dependency_keys(
            base.vault_root, {page.path: page.title for page in changed if page is not None}
        )
    if prior_claims is not None:
        from . import prior_claims as claims_module

        # A link names a prior path by the claims, so each one whose claimants change, or that
        # a changed page claims, reaches the links that name it.
        before = (
            base.prior_claims if base.prior_claims is not None
            else claims_module.current(base.vault_root)
        )
        keys |= _resolver_dependency_keys(base.vault_root, {
            prior.removesuffix(".md") + ".md": ""
            for prior in claims_module.changed_priors(before, prior_claims, delta)
        })
    # The pages that the delta reaches: by a key of a link that they hold, or by a link that resolves to a page
    # of it, such as one that names a path which that page left. A link resolves only to a page that `base` holds,
    # so the maps of `base` name each such link. An unresolved link stands in the maps by the path that it writes,
    # and has the basename key of a page that comes to that path or leaves it.
    stale_authors = set(delta)
    for identity in {identity for key in keys for identity in base.raw_target_dependencies.get(key, ())}:
        if (at := _position(base.relation_facts, identity, _BY_IDENTITY)) is None:
            log.debug("page delta declined: the base's link keys name a fact that it does not hold")
            return None
        stale_authors.add(base.relation_facts[at].authored_path)
    for path in delta:
        for held in (base.outbound, base.inbound):
            stale_authors.update(fact.authored_path for fact in held.get(path, ()))
    affected = {path for path in stale_authors if path in pages}
    # Fact identities count occurrences per authored id across the corpus, so
    # every holder of an id that one re-derived page carries is re-derived with
    # it, in sorted order, as a full build would. A holder carries that same id,
    # so the set of ids to follow is known before the scan of the pages.
    shared_ids = {
        page.identity
        for path in (*delta, *affected)
        for page in (old.get(path), pages.get(path))
        if page is not None and page.identity_kind == "exomem_id"
    }
    if shared_ids:
        for page in pages.values():
            if page.identity_kind == "exomem_id" and page.identity in shared_ids:
                affected.add(page.path)
                stale_authors.add(page.path)
    if len(affected) > limit:
        log.debug("page delta declined: %d re-derived pages exceed the limit", len(affected))
        return None
    candidate_facts = _derive_relation_facts(
        base.vault_root,
        {path: pages[path] for path in sorted(affected)},
        resolver,
        registry,
        target_states=pages,
    )
    replaced = [fact for path in stale_authors for fact in _facts_authored_by(base, path)]
    gone = {_position(base.relation_facts, fact.identity, _BY_IDENTITY) for fact in replaced}
    if None in gone or len(gone) != len(replaced):
        log.debug("page delta declined: the base's facts are not those of its link maps, one for each identity")
        return None
    facts = _moved_rows(base.relation_facts, gone, candidate_facts, _BY_IDENTITY)

    census = activation_census
    if census is None:
        upserts = [
            _activation_candidate(pages[path]) for path in delta
            if path in pages and pages[path].structurally_compiled
        ]
        dropped = [
            path for path in delta
            if path in old and old[path].structurally_compiled
            and not (path in pages and pages[path].structurally_compiled)
        ]
        census = base.activation_census._with_delta(upserts, dropped)
    return _context_from_resolved_state(
        base.vault_root,
        ordered,
        registry,
        identity_census,
        entries=entries,
        resolver=resolver,
        facts=facts,
        link_maps=_moved_link_maps(base, pages, replaced, candidate_facts),
        writer_visibility=writer_visibility,
        validated_census=census,
        prior_claims=prior_claims,
        capture_inventory=capture_inventory,
        unparsed_titles=unparsed_titles,
    )


def _facts_authored_by(corpus: SemanticCorpusContext, path: str) -> list[RelationFact]:
    """The facts that the page at `path` states. A relation that reads in reverse has its author as its target."""
    return [
        *(fact for fact in corpus.outbound.get(path, ()) if fact.authored_path == path),
        *(fact for fact in corpus.inbound.get(path, ())
          if fact.authored_path == path and fact.logical_source_path != path),
    ]


class _LinkMaps(NamedTuple):
    """The facts of a corpus under the keys by which its `raw_target_dependencies`, `outbound` and `inbound` hold them."""

    dependencies: Mapping[str, Sequence[str]]
    outbound: Mapping[str, Sequence[RelationFact]]
    inbound: Mapping[str, Sequence[RelationFact]]


def _link_maps(facts: Iterable[RelationFact], pages: Container[str]) -> _LinkMaps:
    maps = _LinkMaps({}, {}, {})
    # A vault repeats few link targets over many facts, so the keys of each are read once.
    keys_by_target: dict[str, tuple[str, ...]] = {}
    for fact in foreground_priority.yielding_in_bulk(facts):
        if (keys := keys_by_target.get(fact.raw_target)) is None:
            keys = keys_by_target[fact.raw_target] = _dependency_keys(fact.raw_target)
        for key in keys:
            maps.dependencies.setdefault(key, []).append(fact.identity)
        if fact.logical_source_path in pages:
            maps.outbound.setdefault(fact.logical_source_path, []).append(fact)
        if fact.logical_target_path in pages:
            maps.inbound.setdefault(fact.logical_target_path, []).append(fact)
    for identities in maps.dependencies.values():
        identities.sort()
    for bucket in (*maps.outbound.values(), *maps.inbound.values()):
        bucket.sort(key=_BY_IDENTITY)
    return maps


def _moved_link_maps(
    base: SemanticCorpusContext,
    pages: Container[str],
    dropped: Sequence[RelationFact],
    added: Sequence[RelationFact],
) -> _LinkMaps:
    """The link maps of `base` without its facts in `dropped` and with those in `added`, over `pages`.

    Only the buckets that these facts stand in are made again. Facts of one identity have authors of one
    identity, which a delta derives together, so an identity in `dropped` is gone from every bucket.
    """
    gone = {fact.identity for fact in dropped}
    leaving, arriving = _link_maps(dropped, base.pages), _link_maps(added, pages)

    def moved(held: Mapping[str, Sequence[Any]], less: Mapping, more: Mapping, identity: Callable) -> Mapping:
        buckets = held.copy()
        for key in less.keys() | more.keys():
            bucket = [item for item in held.get(key, ()) if identity(item) not in gone]
            if bucket := sorted([*bucket, *more.get(key, ())], key=identity):
                buckets[key] = tuple(bucket)
            else:
                buckets.pop(key, None)
        return buckets

    return _LinkMaps(
        moved(base.raw_target_dependencies, leaving.dependencies, arriving.dependencies, str),
        moved(base.outbound, leaving.outbound, arriving.outbound, _BY_IDENTITY),
        moved(base.inbound, leaving.inbound, arriving.inbound, _BY_IDENTITY),
    )


def _context_from_resolved_state(
    root: Path,
    ordered_pages: Mapping[str, SemanticPageState],
    registry: relation_registry.RelationRegistry,
    identity_census: StableIdentityCensus,
    *,
    entries: tuple[tuple[str, str], ...],
    resolver: vault.WikilinkResolver,
    facts: tuple[RelationFact, ...],
    link_maps: _LinkMaps | None = None,
    writer_visibility: Any = _DECIDE,
    validated_census: activation_manifest.ActivationCensus | None = None,
    prior_claims: Any = None,
    capture_inventory: Any = None,
    unparsed_titles: Any = None,
) -> SemanticCorpusContext:
    if link_maps is None:
        link_maps = _link_maps(facts, ordered_pages)
    # The census is structural and records raw labels unclassified, so it is the
    # same for every caller and may live in the shared cache.
    census = validated_census
    if census is None:
        census = activation_manifest.ActivationCensus.from_candidates(
            _activation_candidate(state)
            for state in ordered_pages.values()
            if state.structurally_compiled
        )
    return SemanticCorpusContext(
        vault_root=root,
        pages=MappingProxyType(ordered_pages),
        resolver_entries=entries,
        resolver_full_paths=resolver.full_paths,
        resolver_kb_stripped=resolver.kb_stripped,
        resolver_stems=resolver.stems,
        resolver_titles=resolver.titles,
        resolver_candidates_by_key=resolver.candidates_by_key,
        resolver_link_index=resolver.link_index,
        raw_target_dependencies=link_maps.dependencies,
        relation_facts=facts,
        eligible_governed_paths=frozenset(
            state.path for state in ordered_pages.values() if state.eligible_governed
        ),
        eligible_compiled_paths=frozenset(
            state.path for state in ordered_pages.values() if state.eligible_compiled
        ),
        connectable_target_paths=frozenset(
            state.path for state in ordered_pages.values() if state.connectable_target
        ),
        inbound=link_maps.inbound,
        outbound=link_maps.outbound,
        activation_census=census,
        identity_census=identity_census,
        registry=registry,
        writer_visibility=writer_visibility,
        prior_claims=prior_claims,
        capture_inventory=capture_inventory,
        unparsed_titles=unparsed_titles,
    )


def _frontmatter_targets(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        matches = tuple(match.group(1).strip() for match in vault.iter_wikilinks(_WIKILINK_RE, value))
        return matches or ((value.strip(),) if value.strip() else ())
    if isinstance(value, (list, tuple)):
        return tuple(target for child in value for target in _frontmatter_targets(child))
    if isinstance(value, Mapping):
        return tuple(target for child in value.values() for target in _frontmatter_targets(child))
    return ()


def _raw_note_target(raw: str, fallback: str) -> str:
    matches = tuple(vault.iter_wikilinks(_WIKILINK_RE, raw))
    return matches[-1].group(1).strip() if matches else fallback


def _raw_note_relation(raw: str, fallback: str) -> str:
    content = re.sub(r"^\s*[-*+]\s+", "", str(raw), count=1)
    match = re.match(r"(?P<label>[^\s:]+)\s*:?[\s]", content)
    return match.group("label") if match is not None else fallback


def _raw_rich_relation(raw: str, fallback: str) -> str:
    label, separator, _ = str(raw).partition(":")
    return label.strip() if separator and label.strip() else fallback


def _target_parts(raw_target: str) -> tuple[str, str | None, str | None]:
    cleaned = str(raw_target).strip()
    if cleaned.startswith("[[") and cleaned.endswith("]]"):
        cleaned = cleaned[2:-2].strip()
    path_anchor, separator, alias = cleaned.partition("|")
    path, anchor_separator, anchor = path_anchor.partition("#")
    return (
        path.strip(),
        anchor.strip() if anchor_separator and anchor.strip() else None,
        alias.strip() if separator and alias.strip() else None,
    )


def _resolve_target(
    root: Path,
    raw_target: str,
    resolver: vault.WikilinkResolver,
    visible: Callable[[str], bool] | None = None,
    *,
    source_path: str | None = None,
    retired: Callable[[str], str | None] | None = None,
) -> tuple[str, str | None, str | None, str | None]:
    page_part, authored_anchor, alias = _target_parts(raw_target)
    if not page_part and authored_anchor and source_path:
        if visible is not None and not visible(source_path):
            return "unresolved", None, authored_anchor, alias
        return "resolved", f"{source_path}#{authored_anchor}", authored_anchor, alias
    try:
        normalized, _, candidate = vault._normalize_wikilink(
            raw_target, root, resolver=resolver, strict=True, visible=visible, retired=retired,
        )
    except vault.AmbiguousWikilinkError:
        return "ambiguous", None, authored_anchor, alias
    except vault.UnresolvedWikilinkError:
        return "unresolved", None, authored_anchor, alias
    path, separator, anchor = normalized.partition("#")
    resolved = candidate.path if candidate is not None else path
    if separator:
        resolved = f"{resolved}#{anchor}"
    return "resolved", resolved, anchor or authored_anchor, alias


def _registry_resolution(
    registry: relation_registry.RelationRegistry,
    raw_relation: str,
    *,
    projects: tuple[str, ...],
    page_type: str | None,
    source_kind: str,
    target_kind: str | None,
    origin: str,
) -> relation_registry.RelationResolution:
    origins = (origin, "semantic_relation") if origin == "markdown_relation" else (origin,)
    project_values: tuple[str | None, ...] = projects or (None,)
    resolutions = tuple(
        registry.resolve(
            raw_relation,
            project=project,
            page_type=page_type,
            source_kind=source_kind,
            target_kind=target_kind,
            origin=registry_origin,
        )
        for registry_origin in origins
        for project in project_values
    )
    selected = next(
        (
            item
            for item in resolutions
            if item.canonical is not None and item.status != "scope_violation"
        ),
        resolutions[0],
    )
    if selected.definition is not None and selected.definition.projects and not projects:
        return replace(
            selected,
            status="scope_violation",
            findings=(
                *selected.findings,
                {
                    "code": "scope_violation",
                    "path": f"relations.{selected.canonical}.project",
                    "detail": "an attached project is required by the relation scope",
                },
            ),
        )
    return selected


_FACT_JSON = json.JSONEncoder(sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _fact_identity(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(_FACT_JSON.encode(payload).encode("utf-8")).hexdigest()


def _authored_relations(
    state: SemanticPageState | None, registry: relation_registry.RelationRegistry
) -> relation_registry.RelationRegistry:
    """The relation definitions one authored page is judged with.

    An assigned instance supplies its own definitions. A page whose instance is
    unavailable keeps core meaning only. Otherwise the vault is unarmed and the
    corpus registry, which a caller may supply, is the public instance.
    """
    if (state is not None and state.definitions is not None
            and (state.definitions.binding_revision is not None or state.definitions_explicit)):
        selected = state.definitions.snapshots["relations"].typed
        if state.relation_registry_hash == f"{selected.core_version}:{selected.extension_hash}":
            return selected
    if state is not None and state.definitions_unavailable:
        return relation_registry.core_registry()
    return registry


def page_relation_has(
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
    canonical_relation: str | None,
    behaviour: str,
) -> bool:
    """Whether a relation authored on `page` does `behaviour`, read in the registry that judged
    it. A name outside the closed behaviour set raises."""
    registry = _authored_relations(page, corpus.registry)
    return registry.has(canonical_relation or "", behaviour)


def _derive_relation_facts(
    root: Path,
    states: Mapping[str, SemanticPageState],
    resolver: vault.WikilinkResolver,
    registry: relation_registry.RelationRegistry,
    *,
    target_states: Mapping[str, SemanticPageState] | None = None,
    complete_authored_effects: bool = False,
    visible: Callable[[str], bool] | None = None,
    only_targets: Mapping[str, Collection[str]] | None = None,
) -> tuple[RelationFact, ...]:
    """With `visible`, the targets of `states` resolve only over the pages it admits (a writer's own view, see
    `vault.writer_link_visibility`); without it they resolve over all.

    A page that `only_targets` names gives only its relations with one of those targets as written. Relations that are
    counted as repeats of each other have the same target, so each fact keeps its identity.
    """
    resolved_states = target_states if target_states is not None else states
    raw_facts: list[dict[str, Any]] = []
    frontmatter_fields = registry.frontmatter_fields()
    for state in foreground_priority.yielding_in_bulk(states.values()):
        for relation in state.document.note_relations:
            raw_facts.append(
                {
                    "authored": state,
                    "raw_relation": _raw_note_relation(relation.raw, relation.kind),
                    "raw_target": _raw_note_target(relation.raw, relation.target),
                    "line": relation.line,
                    "anchor": None,
                    "element_identity": None,
                    "source_kind": "file",
                    "origin": "markdown_relation" if relation.canonical else "semantic_relation",
                    "reverse": False,
                }
            )
        for unit in state.document.rich_units:
            for relation in unit.relations:
                raw_facts.append(
                    {
                        "authored": state,
                        "raw_relation": _raw_rich_relation(relation.raw, relation.kind),
                        "raw_target": relation.target,
                        "line": relation.line,
                        "anchor": unit.anchor,
                        "element_identity": unit.unit_ref or unit.fingerprint,
                        "source_kind": unit.kind,
                        "origin": "semantic_relation",
                        "reverse": False,
                    }
                )
        for field_name, binding in frontmatter_fields.items():
            reverse = binding.direction == "reverse"
            for raw_target in _frontmatter_targets(state.frontmatter.get(field_name)):
                raw_facts.append(
                    {
                        "authored": state,
                        "raw_relation": binding.relation,
                        "raw_target": raw_target,
                        "line": None,
                        "anchor": field_name,
                        "element_identity": field_name,
                        "source_kind": "file",
                        "origin": "frontmatter",
                        "reverse": reverse,
                    }
                )
        if complete_authored_effects:
            for raw_target, line in state.body_wikilinks:
                raw_facts.append(
                    {
                        "authored": state,
                        # Debt (wikilink producer): a producer constant; `origins: [wikilink]` already names the relation.
                        "raw_relation": "links_to",
                        "raw_target": raw_target,
                        "line": line,
                        "anchor": None,
                        "element_identity": None,
                        "source_kind": "file",
                        "origin": "wikilink",
                        "reverse": False,
                    }
                )
    if only_targets:
        raw_facts = [
            row for row in raw_facts
            if (targets := only_targets.get(row["authored"].path)) is None or str(row["raw_target"]) in targets
        ]
    return _relation_facts_from_rows(root, raw_facts, resolver, registry, resolved_states, visible)


def stored_relationship_fact(
    corpus: SemanticCorpusContext,
    *,
    relationship_id: str,
    source: SemanticPageState,
    source_unit: semantic_units.SemanticUnit,
    relation_type: str,
    target: SemanticPageState,
    target_unit: semantic_units.SemanticUnit | None,
) -> RelationFact:
    """Judge an already bound relationship with the same registry rules as a unit's Markdown."""
    fragment = target_unit.anchor if target_unit is not None else None
    address = target.path + (f"#{fragment}" if fragment else "")
    row = {
        "authored": source,
        "raw_relation": relation_type,
        "raw_target": address,
        "line": None,
        "anchor": source_unit.anchor,
        "element_identity": source_unit.unit_ref or source_unit.fingerprint,
        "source_kind": source_unit.kind,
        # This is the registry origin for relationships authored by a semantic unit operation.
        "origin": "semantic_relation",
        "reverse": False,
        "bound_target": (address, fragment),
        "bound_target_unit": target_unit,
        "stored_identity": relationship_id,
    }
    [fact] = _relation_facts_from_rows(
        corpus.vault_root, (row,), None, corpus.registry, corpus.pages, None,
    )
    return fact


def _relation_facts_from_rows(
    root: Path,
    raw_facts: Sequence[Mapping[str, Any]],
    resolver: vault.WikilinkResolver | None,
    registry: relation_registry.RelationRegistry,
    resolved_states: Mapping[str, SemanticPageState],
    visible: Callable[[str], bool] | None,
) -> tuple[RelationFact, ...]:
    from .collection_store import aliases

    occurrences: Counter[tuple[str, str, str, str, str, str]] = Counter()
    facts: list[RelationFact] = []
    # A vault repeats few relations over many rows. The registry stands in the value, so its id names it alone.
    resolutions: dict[tuple, tuple[relation_registry.RelationRegistry, relation_registry.RelationResolution]] = {}
    # They repeat the target of a link too. Only a link that names no page (`#anchor`) depends on the page that holds it.
    targets: dict[tuple[str, str | None], tuple[str, str | None, str | None, str | None]] = {}
    retired = aliases.batch_link_targets(
        root, lambda: (raw["raw_target"] for raw in raw_facts if not raw.get("bound_target")),
    )
    for raw in foreground_priority.yielding_in_bulk(raw_facts):
        state = raw["authored"]
        selected_registry = _authored_relations(state, registry)
        if bound := raw.get("bound_target"):
            resolved_target, target_anchor = bound
            target_status, target_alias = "resolved", None
        else:
            assert resolver is not None
            raw_target = raw["raw_target"]
            link = raw_target, None if _target_parts(raw_target)[0] else state.path
            if link not in targets:
                targets[link] = _resolve_target(
                    root, raw_target, resolver, visible, source_path=state.path, retired=retired,
                )
            target_status, resolved_target, target_anchor, target_alias = targets[link]
        resolved_base = resolved_target.split("#", 1)[0] if resolved_target else None
        target_state = resolved_states.get(resolved_base or "")
        target_kind = "file" if target_state is not None else "unresolved"
        source_ref = raw["element_identity"] if raw["origin"] == "semantic_relation" else None
        source_ref = source_ref or state.document.parent_ref
        target_ref = target_state.document.parent_ref if target_state is not None else None
        target_unit_status = None
        target_unit_fingerprint = None
        if target_anchor and target_state is not None:
            target_unit = raw.get("bound_target_unit")
            if target_unit is None:
                unit_resolution = target_state.document.resolve_fragment(target_anchor)
                target_unit = unit_resolution.unit
                target_unit_status = (
                    "unavailable" if target_state.definitions_unavailable
                    and unit_resolution.status == "missing" else unit_resolution.status
                )
            else:
                target_unit_status = "found"
            target_ref = None
            if target_unit is not None:
                target_ref = target_unit.unit_ref
                target_unit_fingerprint = target_unit.fingerprint
                target_kind = target_unit.kind
        scope = (id(selected_registry), raw["raw_relation"], state.projects, state.page_type, raw["source_kind"],
                 target_kind, raw["origin"])
        if scope not in resolutions:
            resolutions[scope] = selected_registry, _registry_resolution(
                selected_registry,
                raw["raw_relation"],
                projects=state.projects,
                page_type=state.page_type,
                source_kind=raw["source_kind"],
                target_kind=target_kind,
                origin=raw["origin"],
            )
        resolution = resolutions[scope][1]
        definition = resolution.definition
        if raw["reverse"]:
            logical_source = resolved_base or _target_parts(raw["raw_target"])[0]
            logical_target = state.path
        else:
            logical_source = state.path
            logical_target = resolved_base or _target_parts(raw["raw_target"])[0]
        relation = relation_registry.normalize_relation(raw["raw_relation"])
        occurrence_key = (
            f"{state.identity_kind}:{state.identity}",
            raw["origin"],
            relation,
            str(raw["raw_target"]),
            str(raw["anchor"] or ""),
            str(raw["element_identity"] or ""),
        )
        occurrences[occurrence_key] += 1
        identity_payload = {
            "authored_identity_kind": state.identity_kind,
            "authored_identity": state.identity,
            "origin": raw["origin"],
            "relation": relation,
            "raw_target": raw["raw_target"],
            "authored_anchor": raw["anchor"],
            "authored_element_identity": context_refs.stored(raw["element_identity"]),
            "source_kind": raw["source_kind"],
            "reverse": raw["reverse"],
            "occurrence": occurrences[occurrence_key],
        }
        registry_instance = "core"
        if resolution.canonical not in selected_registry.core:
            registry_instance = state.definitions.instance_id if state.definitions is not None else instances.PUBLIC_INSTANCE
            identity_payload["registry_instance"] = registry_instance
        facts.append(
            RelationFact(
                identity=raw.get("stored_identity") or _fact_identity(identity_payload),
                logical_source_path=logical_source,
                logical_target_path=logical_target,
                logical_source_ref=target_ref if raw["reverse"] else source_ref,
                logical_target_ref=source_ref if raw["reverse"] else target_ref,
                target_unit_status=target_unit_status,
                target_unit_fingerprint=target_unit_fingerprint,
                target_kind=target_kind,
                raw_target=str(raw["raw_target"]),
                resolved_target_path=resolved_target,
                target_anchor=target_anchor,
                target_alias=target_alias,
                authored_path=state.path,
                authored_line=raw["line"],
                authored_anchor=raw["anchor"],
                authored_projects=state.projects,
                authored_page_type=state.page_type,
                source_kind=raw["source_kind"],
                target_page_type=target_state.page_type if target_state is not None else None,
                raw_relation=raw["raw_relation"],
                canonical_relation=resolution.canonical,
                family=definition.family if definition is not None else None,
                registry_status=resolution.status,
                origin=raw["origin"],
                authored=True,
                reviewer_accepted=False,
                target_status=target_status,
                registry_instance=registry_instance,
            )
        )
    return tuple(sorted(facts, key=lambda item: item.identity))


def _dependency_fold(key: str) -> str:
    """The spelling in which a link key meets the keys that can reach a page: NFC, casefolded.

    A superset of each resolver match: a title matches NFC and lower-cased (`vault.title_key`),
    a path or a stem as written, so a link typed decomposed reaches the title it resolves to.
    """
    return unicode_forms.normalize("NFC", key).casefold()


def _dependency_key(raw_target: str) -> str:
    path, _, _ = _target_parts(raw_target)
    return _dependency_fold(vault.wikilink_page_key(path))


def _dependency_keys(raw_target: str) -> tuple[str, ...]:
    """The keys under which a page change can alter what a link resolves to.

    Step 6 resolves a link through the page's basename alone, so a link also depends on its own basename key.
    """
    path, _, _ = _target_parts(raw_target)
    return tuple(dict.fromkeys((_dependency_key(raw_target), obsidian_links.basename_key(path))))


def require_page_status(page: SemanticPageState | None) -> None:
    """Refuse a decision that needs the lifecycle class of an unclassifiable page."""
    if page is not None and page.status_unavailable:
        lifecycle_statuses.Classification(None).require()


def _structural_relation_reasons(
    fact: RelationFact,
    *,
    registry: relation_registry.RelationRegistry,
    corpus: SemanticCorpusContext,
    target_paths: frozenset[str],
    manifest_targets: bool = False,
) -> tuple[list[str], Any]:
    """Checks both qualification lanes agree on, so they cannot drift apart.

    Everything here is lane-independent: the edge must be authored, resolve
    unambiguously, originate from an eligible governed page, land on an allowed
    target, not point at itself, and carry an active in-scope registry entry.
    Only family and origin policy differ between the lanes, and each applies its
    own on top of this. Both endpoints' eligibility depends on their lifecycle
    class, so an endpoint without one refuses the qualification. `manifest_targets` lets a live
    collection manifest be the target of a relation whose object endpoints name collections.
    """
    require_page_status(corpus.pages.get(fact.logical_source_path))
    if fact.target_status == "resolved":
        require_page_status(corpus.pages.get(fact.logical_target_path))
    reasons: list[str] = []
    definition = registry.definition(fact.canonical_relation or "")
    target_page = corpus.pages.get(fact.logical_target_path)
    expected_successor = _dependency_fold(fact.logical_source_path.removesuffix(".md"))

    def names_successor(raw: str) -> bool:
        if _dependency_key(raw) == expected_successor:
            return True
        return _resolve_reference_wikilink_from_context(
            corpus, raw, writer_visible(corpus), retired=(),
        ).path == fact.logical_source_path

    mutual_supersession = bool(
        definition is not None
        and registry.has(definition.key, "replaces")
        and target_page is not None
        and target_page.status_class == "superseded"
        and any(
            names_successor(raw)
            # Debt (K21): naming the field is sound; "a successor pointer means not current" repeats here.
            for raw in _frontmatter_targets(target_page.frontmatter.get("superseded_by"))
        )
    )
    if not (fact.authored or fact.reviewer_accepted):
        reasons.append("not_authored_or_accepted")
    if fact.target_status == "unresolved":
        reasons.append("unresolved_target")
    elif fact.target_status == "ambiguous":
        reasons.append("ambiguous_target")
    resolved_base = (
        fact.resolved_target_path.split("#", 1)[0]
        if fact.resolved_target_path is not None
        else None
    )
    if fact.target_status == "resolved":
        if fact.logical_source_path not in corpus.eligible_governed_paths:
            reasons.append("ineligible_target")
        if (
            fact.logical_target_path not in target_paths
            and not mutual_supersession
            and not (manifest_targets and _admits_manifest(registry, definition, target_page))
        ):
            reasons.append("ineligible_target")
        source_endpoint = fact.logical_source_ref or fact.logical_source_path
        target_endpoint = fact.logical_target_ref or fact.logical_target_path
        if source_endpoint == target_endpoint:
            reasons.append("self_target")
    if definition is None:
        reasons.append("unregistered_relation")
    elif definition.status != "active":
        reasons.append("inactive_relation")
    if definition is not None:
        resolution = _registry_resolution(
            registry,
            fact.raw_relation,
            projects=fact.authored_projects,
            page_type=fact.authored_page_type,
            source_kind=fact.source_kind,
            target_kind=(
                fact.target_kind or "file"
                if fact.target_status == "resolved" and resolved_base in corpus.pages
                else "unresolved"
            ),
            origin=fact.origin,
        )
        if resolution.status == "scope_violation":
            reasons.append("scope_violation")
    return reasons, definition


def _admits_manifest(
    registry: relation_registry.RelationRegistry,
    definition: relation_registry.RelationDefinition | None,
    target: SemanticPageState | None,
) -> bool:
    """Whether the relation's object endpoints, its own or its parent's, name collections and `target` is a live manifest.

    This reads the declared endpoints and the page's note-type role; it compares no relation key.
    """
    if definition is None or target is None or not target.collection_target:
        return False
    endpoints = registry.endpoints_of(definition.key)
    return endpoints is not None and relation_endpoints.names_role(
        endpoints.object, note_types.PACK_ONLY_ROLE
    )


def qualify_relation(
    fact: RelationFact,
    *,
    registry: relation_registry.RelationRegistry,
    corpus: SemanticCorpusContext,
) -> RelationQualification:
    """Whether ``fact`` is a deliberate typed epistemic edge.

    Registry-marked generic associations and associative relations do not qualify.
    Frontmatter only counts for a relation that replaces; targets must be eligible governed pages,
    or live collection manifests for a relation whose endpoints name collections.
    """
    reasons, definition = _structural_relation_reasons(
        fact,
        registry=registry,
        corpus=corpus,
        target_paths=corpus.eligible_governed_paths,
        manifest_targets=True,
    )
    if definition is not None and registry.has(definition.key, "associative"):
        reasons.append("excluded_family")
    if definition is not None and definition.generic:
        reasons.append("generic_relation")
    if fact.origin == "frontmatter":
        if definition is None or not registry.has(definition.key, "replaces"):
            reasons.append("frontmatter_not_supersession")
    elif fact.origin not in {"markdown_relation", "semantic_relation", "semantic_block"}:
        reasons.append("unsupported_origin")
    ordered = tuple(dict.fromkeys(reasons))
    return RelationQualification(not ordered, ordered)


def qualify_connectivity(
    fact: RelationFact,
    *,
    registry: relation_registry.RelationRegistry,
    corpus: SemanticCorpusContext,
) -> RelationQualification:
    """Whether ``fact`` is real connectivity — the weaker sibling lane.

    Permits every excluded family, frontmatter origin for any family, and
    `wikilink` origin, and resolves targets against the wider connectable set so
    a cited Source counts. This measures the same `links_to`/`origin: wikilink`
    edge the retrieval graph already materialises; it does not invent one.
    """
    reasons, _definition = _structural_relation_reasons(
        fact, registry=registry, corpus=corpus, target_paths=corpus.connectable_target_paths
    )
    if fact.origin not in _CONNECTIVITY_ORIGINS:
        reasons.append("unsupported_origin")
    ordered = tuple(dict.fromkeys(reasons))
    return RelationQualification(not ordered, ordered)


@dataclass(frozen=True, slots=True)
class _WikilinkResolverView:
    """Read-only resolver attributes already snapshotted on the corpus."""

    full_paths: frozenset[str]
    kb_stripped: frozenset[str]
    stems: Mapping[str, tuple[str, ...]]
    titles: Mapping[str, tuple[str, ...]]
    candidates_by_key: Mapping[str, tuple[vault.WikilinkCandidate, ...]]
    #: The snapshot's link index (`SemanticCorpusContext.resolver_link_index`), or None when it holds none.
    link_index: Mapping[str, tuple[str, ...]] | None = None
    #: The snapshot's `obsidian_rule`, shared by every view of that snapshot so its rule is made once.
    rule_cache: list = field(default_factory=list, repr=False, compare=False)
    #: The corpus's own prior-path claims, when it binds any (`SemanticCorpusContext.prior_claims`).
    bound_claims: Any = None
    #: The folder check kept for these maps (`vault.resolver_path_check`); they never change.
    folder_memo: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def obsidian_match(
        self, page: str, *, visible: Callable[[str], bool] | None = None
    ) -> vault.WikilinkCandidate | None:
        """Step 6 of the resolver chain, over the pages this snapshot holds: what a writer resolves, the guard does too."""
        return vault.obsidian_candidate(
            _obsidian_rule(self.rule_cache, self.candidates_by_key, self.link_index),
            self.candidates_by_key,
            page,
            visible=visible,
        )


def _obsidian_rule(
    cache: list,
    candidates_by_key: Mapping[str, tuple[vault.WikilinkCandidate, ...]],
    link_index: Mapping[str, tuple[str, ...]] | None,
) -> obsidian_links.IndexResolver:
    """Obsidian's rule over every page of a snapshot, made the first time it is asked.

    The rule reads the snapshot's `link_index`, which the resolver keeps in step with its pages. A snapshot
    built with none reads every page's path instead. Callers that race to make it each make the same rule,
    and every caller then reads the first entry.
    """
    if not cache:
        index = link_index
        if index is None:
            paths = (candidate.path for group in candidates_by_key.values() for candidate in group)
            index = obsidian_links.build_index(paths)
        cache.append(obsidian_links.IndexResolver(index))
    return cache[0]


def _qualifying_body_wikilink_targets(
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
    visible: Callable[[str], bool] | None = None,
) -> tuple[str, ...]:
    """Resolve body links by normalized set membership without relation facts."""
    from .collection_store import aliases

    resolver = corpus.link_resolver()
    retired = aliases.batch_link_targets(corpus.vault_root, lambda: (raw for raw, _ in page.body_wikilinks))
    targets: list[str] = []
    for raw_target, _line in page.body_wikilinks:
        status, resolved, _anchor, _alias = _resolve_target(
            corpus.vault_root, raw_target, resolver, visible, retired=retired  # type: ignore[arg-type]
        )
        if status != "resolved" or resolved is None:
            continue
        resolved_path = resolved.split("#", 1)[0]
        if resolved_path == page.path:
            continue
        require_page_status(corpus.pages.get(resolved_path))
        if resolved_path in corpus.connectable_target_paths:
            targets.append(resolved_path)
    return tuple(targets)


def _unique_stable_identity(page: SemanticPageState, corpus: SemanticCorpusContext) -> bool:
    return (
        page.identity_kind == "exomem_id"
        and corpus.identity_owners(page.identity) == (page.path,)
    )


def review_identity_is_current(
    review: RelationReviewState,
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
) -> bool:
    """Whether the review still describes THIS page, ignoring its content.

    Split out from `is_relation_review_current` so a caller can distinguish the
    two reasons a review stops being current. Contested stable identity — a
    second path claiming the same `exomem_id`, e.g. a sync-conflict copy — means
    the review may not describe this page at all, and is the bypass the census
    exists to prevent. That is categorically different from the page's own
    content having changed, and must never be treated as recoverable.
    """
    return review.page_identity == page.identity and _unique_stable_identity(page, corpus)


def is_relation_review_current(
    review: RelationReviewState,
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
) -> bool:
    """Return whether stable identity and exact review fingerprint are current."""
    return (
        review_identity_is_current(review, page, corpus)
        and page.review_fingerprint is not None
        and review.content_fingerprint == page.review_fingerprint
    )


def _possible_links(page: SemanticPageState, corpus: SemanticCorpusContext) -> dict[str, set[str]]:
    """The targets as written of each relation that reaches `page`, or that would if other pages were absent, by author."""
    from . import prior_claims as claims_module

    root = corpus.vault_root
    claims = corpus.prior_claims if corpus.prior_claims is not None else claims_module.current(root)
    keys = _resolver_dependency_keys(root, {page.path: page.title}) | _resolver_dependency_keys(
        root, {prior.removesuffix(".md") + ".md": "" for prior in claims.priors_of(page.path)}
    )
    if not corpus.facts_by_identity:
        corpus.facts_by_identity.update((fact.identity, fact) for fact in corpus.relation_facts)
    reaching = [*corpus.outbound.get(page.path, ()), *corpus.inbound.get(page.path, ())]
    reaching.extend(
        corpus.facts_by_identity[identity] for key in keys for identity in corpus.raw_target_dependencies.get(key, ())
    )
    links: dict[str, set[str]] = {}
    for fact in reaching:
        links.setdefault(fact.authored_path, set()).add(fact.raw_target)
    return links


def relations_in_view(
    corpus: SemanticCorpusContext, visible: Callable[[str], bool] | None
) -> dict[str, list[RelationFact]]:
    """What `writer_view_relations` derives for each page, by page, for a caller that judges every page of a corpus."""
    facts = _stored_facts_in_view(corpus, visible)
    if visible is not None:
        facts += _derive_relation_facts(
            corpus.vault_root,
            {path: state for path, state in corpus.pages.items() if visible(path)},
            corpus.link_resolver(),
            corpus.registry,
            target_states=corpus.pages,
            visible=visible,
        )
    view: dict[str, list[RelationFact]] = {}
    for fact in facts:
        for path in {fact.logical_source_path, fact.logical_target_path}:
            view.setdefault(path, []).append(fact)
    return view


def writer_view_relations(
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
    *,
    visible: Callable[[str], bool] | None | object = _DECIDE,
    view: Mapping[str, Sequence[RelationFact]] | None = None,
) -> tuple[tuple[RelationFact, ...], tuple[RelationFact, ...], Callable[[str], bool] | None]:
    """The page's outbound and inbound facts as the current writer may judge them.

    For the owner, an ungoverned vault, or a page the writer may not see, the
    corpus facts as they stand and `None`. For any other writer judging a page
    it may see: the page's own targets, and those of every link that could reach
    it, resolve only over the pages that writer may see, and a fact a page
    withheld from it authors is dropped, so the judgement reads as it would
    without those pages. The corpus itself, which also feeds the published
    graph, keeps every fact.

    A caller judging many pages of one corpus passes the writer's `visible`
    (from `vault.writer_link_visibility`) rather than deciding it per page, and
    the `view` of `relations_in_view`, so that no page is derived twice.
    """
    if visible is _DECIDE:
        visible = corpus.writer_visibility
    if visible is _DECIDE:
        visible = vault.writer_link_visibility(corpus.vault_root)
    judged = callable(visible) and visible(page.path)
    if view is not None:
        # The text of a link that resolves nowhere in the view can still be the path of a page that the view hides.
        facts = view.get(page.path, ()) if judged or not callable(visible) else ()
    else:
        facts = _stored_facts_in_view(corpus, visible)
        if judged:
            links = _possible_links(page, corpus)
            links.pop(page.path, None)
            authors = sorted(filter(visible, links))
            facts += _derive_relation_facts(
                corpus.vault_root,
                {page.path: page, **{path: corpus.pages[path] for path in authors}},
                corpus.link_resolver(),
                corpus.registry,
                target_states=corpus.pages,
                visible=visible,
                only_targets=links,
            )
    outbound = tuple(fact for fact in facts if fact.logical_source_path == page.path)
    inbound = tuple(fact for fact in facts if fact.logical_target_path == page.path)
    if not judged:
        return (*corpus.outbound.get(page.path, ()), *outbound), (*corpus.inbound.get(page.path, ()), *inbound), None
    return (
        tuple(sorted(outbound, key=lambda item: item.identity)),
        tuple(sorted(inbound, key=lambda item: item.identity)),
        visible,
    )


def writer_visible(corpus: SemanticCorpusContext) -> Callable[[str], bool]:
    """Whether a page counts for the current writer: one that the writer may see and that no `excluded` folder holds.

    It leaves pages out for the owner too once `_access.yaml` closes a folder, so it does not tell who is restricted:
    `egress.caller_restricted` does.
    """
    visible = corpus.writer_visibility
    if visible is _DECIDE:
        visible = vault.writer_link_visibility(corpus.vault_root)
    return visible if callable(visible) else (lambda path: True)


def writer_authored_facts(
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
) -> tuple[RelationFact, ...]:
    """The facts the page authors, as the current writer may judge them.

    For the owner, an ungoverned vault, or a page the writer may not see, the
    corpus facts the page authors, in corpus order. For any other writer
    judging a page it may see, the same facts with their targets resolved
    only over the pages that writer may see (see `writer_view_relations`).
    """
    visible = corpus.writer_visibility
    if visible is _DECIDE:
        visible = vault.writer_link_visibility(corpus.vault_root)
    stored = tuple(
        fact for fact in _stored_facts_in_view(corpus, visible) if fact.authored_path == page.path
    )
    if visible is None or not visible(page.path):
        authored = sorted(_facts_authored_by(corpus, page.path), key=_BY_IDENTITY)
        return (*authored, *stored)
    authored = _derive_relation_facts(
        corpus.vault_root,
        {page.path: page},
        corpus.link_resolver(),
        corpus.registry,
        target_states=corpus.pages,
        visible=visible,
    )
    return tuple(sorted((*authored, *stored), key=lambda item: item.identity))


def _stored_facts_in_view(corpus: SemanticCorpusContext, visible: Any) -> tuple[RelationFact, ...]:
    if not callable(visible):
        return corpus.stored_relation_facts
    return tuple(
        fact for fact in corpus.stored_relation_facts
        if visible(fact.logical_source_path) and visible(fact.logical_target_path)
    )


def _relation_disposition(
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
    *,
    review: RelationReviewState | None,
    operation: str,
    before: SemanticPageState | None,
    before_corpus: SemanticCorpusContext,
    mode: str,
    carry_stale_review: bool,
    prior: RelationDisposition | None = None,
) -> RelationDisposition:
    """Judge one page's relation disposition.

    A reviewed-none decision binds the page's stable identity, not its exact bytes.
    `carry_stale_review` lets a decision found for an older fingerprint stand for
    the page as it is now; it is set for a page that already exists in the vault
    (the before state of an edit, and any audit). `prior` is the disposition the
    page held before the edit being judged; an edit that leaves the page
    unconnected keeps a prior reviewed-none, and an edit that disconnects a
    connected page does not (prior is then a qualifying relation).
    """
    outbound, inbound, visible = writer_view_relations(page, corpus)
    directional: list[tuple[str, RelationFact]] = []
    directional.extend(("outbound", fact) for fact in outbound)
    directional.extend(("inbound", fact) for fact in inbound)
    rejected: list[RejectedRelationFact] = []
    qualifying: list[tuple[str, RelationFact]] = []
    for direction, fact in sorted(directional, key=lambda item: (item[0], item[1].identity)):
        result = qualify_relation(fact, registry=corpus.registry_for(fact.authored_path), corpus=corpus)
        if result.qualifies:
            qualifying.append((direction, fact))
        else:
            rejected.append(RejectedRelationFact(fact, result.reasons))
    review_is_current = review is not None and is_relation_review_current(review, page, corpus)
    stale_review = review is not None and not review_is_current

    def _any_seen(paths: frozenset[str]) -> bool:
        """Whether the writer may see any of `paths`.

        Only the bootstrap branches ask, and only whether one exists: the pages are decided in
        path order under one snapshot, up to the first that the writer may see.
        """
        if visible is None or not paths:
            return bool(paths)
        from .governance import egress

        with egress.release_decision_context(corpus.vault_root):
            return any(visible(path) for path in sorted(paths))

    def _no_other_governed(governed: frozenset[str], unknown: frozenset[str]) -> bool:
        # "No other governed page" is undecided while a page's class is unavailable.
        if _any_seen(governed):
            return False
        if _any_seen(unknown):
            lifecycle_statuses.Classification(None).require()
        return True

    def _satisfied_actions() -> tuple[str, ...]:
        if stale_review:
            return ("cleanup_stale_review",)
        if review is not None:
            return ("cleanup_relation_review",)
        return ()

    if qualifying:
        return RelationDisposition(
            kind="qualifying_relation",
            satisfied=True,
            current=True,
            qualifying_directions=tuple(direction for direction, _ in qualifying),
            qualifying_facts=tuple(fact for _, fact in qualifying),
            rejected_facts=tuple(rejected),
            actions=_satisfied_actions(),
            qualifying_signal="typed",
        )
    # Second lane. Outbound only, and that is a correctness requirement rather
    # than a preference: the writer appends a back-reference into every cited
    # source's `ingested_into:`, so counting inbound edges would let a page's own
    # automatically-written back-references satisfy the gate and make it vacuous.
    connectivity = [
        fact
        for fact in outbound
        if qualify_connectivity(fact, registry=corpus.registry_for(fact.authored_path), corpus=corpus).qualifies
    ]
    if connectivity:
        return RelationDisposition(
            kind="qualifying_relation",
            satisfied=True,
            current=True,
            qualifying_directions=("outbound",) * len(connectivity),
            qualifying_facts=tuple(sorted(connectivity, key=lambda item: item.identity)),
            rejected_facts=tuple(rejected),
            actions=_satisfied_actions(),
            qualifying_signal="connectivity",
        )
    body_wikilink_targets = _qualifying_body_wikilink_targets(page, corpus, visible)
    if body_wikilink_targets:
        return RelationDisposition(
            kind="qualifying_relation",
            satisfied=True,
            current=True,
            qualifying_directions=("outbound",) * len(body_wikilink_targets),
            rejected_facts=tuple(rejected),
            actions=_satisfied_actions(),
            qualifying_signal="connectivity",
        )
    if review_is_current and review is not None and review.kind == "reviewed_none":
        return RelationDisposition(
            "reviewed_none",
            True,
            True,
            rejected_facts=tuple(rejected),
            review_reason=review.reason,
            review_reference=review.reference,
        )
    if (
        carry_stale_review
        and review is not None
        and review.kind == "reviewed_none"
        and not review_is_current
        and review_identity_is_current(review, page, corpus)
    ):
        # The decision's content fingerprint moved but its subject did not: the
        # same page, still unconnected. The fingerprint hashes the whole page,
        # including the server-written `updated:` stamp, so binding to it made
        # every edit void the decision and cost three calls to re-assert a fact
        # that had not changed. A contested identity never reaches this branch.
        return RelationDisposition(
            "reviewed_none",
            True,
            True,
            rejected_facts=tuple(rejected),
            review_reason=review.reason,
            review_reference=review.reference,
            review_renewed=True,
        )
    if (
        prior is not None
        and prior.kind == "reviewed_none"
        and before is not None
        and before.eligible_compiled
        and before.identity == page.identity
        and _unique_stable_identity(page, corpus)
    ):
        # The edit being judged leaves an unconnected page unconnected. The
        # decision stays in force on what the before state proved; it lapses
        # only when the edit being judged removes the page's last connection,
        # and that case never gets here because `prior` is then a qualifying
        # relation. A disconnection that no edit of this page made (a peer's
        # edit, or one outside the server) is not seen here: the older decision
        # carries, and the audit reports it as carried.
        return RelationDisposition(
            "reviewed_none",
            True,
            True,
            rejected_facts=tuple(rejected),
            review_reason=prior.review_reason,
            review_reference=prior.review_reference,
            review_renewed=True,
        )
    if (
        review_is_current
        and review is not None
        and review.kind == "bootstrap"
        and _no_other_governed(
            corpus.eligible_governed_paths - {page.path},
            corpus.status_unavailable_paths - {page.path},
        )
    ):
        return RelationDisposition(
            "bootstrap",
            True,
            True,
            rejected_facts=tuple(rejected),
            review_reason=review.reason,
            review_reference=review.reference,
        )
    # A writer that sees no governed page bootstraps its first one, as in a vault without the pages
    # withheld from it. The governed pages it sees after the write are this page alone.
    automatic_bootstrap = (
        review is None
        and mode == "precommit"
        and operation in _CREATE_LIKE
        and before is None
        and page.path in corpus.eligible_governed_paths
        and (visible is None or visible(page.path))
        and not _any_seen(corpus.eligible_governed_paths - {page.path})
        and _no_other_governed(
            before_corpus.eligible_governed_paths, before_corpus.status_unavailable_paths
        )
        and _no_other_governed(frozenset(), corpus.status_unavailable_paths - {page.path})
    )
    if automatic_bootstrap:
        return RelationDisposition(
            "bootstrap",
            True,
            True,
            rejected_facts=tuple(rejected),
            actions=("record_bootstrap_review",),
        )
    stale = review is not None
    return RelationDisposition(
        "stale" if stale else "missing",
        False,
        False,
        rejected_facts=tuple(rejected),
        actions=("replace_relation_review",) if stale else ("review_relations",),
    )


def _stable_fragment_identity(code: str, raw: str, occurrence: int) -> tuple[str, ...]:
    normalized = " ".join(str(raw).casefold().split())
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return ("syntax", f"{code}:{digest}:{occurrence}")


def _diagnostic_findings(page: SemanticPageState) -> list[ContractFinding]:
    findings: list[ContractFinding] = []
    occurrences: Counter[tuple[str, str]] = Counter()
    diagnostics = tuple(page.document.errors) + tuple(page.document.warnings)
    for diagnostic in diagnostics:
        if diagnostic.code == "unsupported_relation" and diagnostic.registry_namespace is None:
            continue
        raw_key = " ".join(diagnostic.raw.casefold().split())
        occurrences[(diagnostic.code, raw_key)] += 1
        registry_diagnostic = (
            diagnostic.registry_namespace is not None and diagnostic.registry_key is not None
        )
        findings.append(
            ContractFinding(
                code=diagnostic.code,
                severity=diagnostic.severity,
                path=page.path,
                span=diagnostic.span,
                detail=diagnostic.message,
                remediation=diagnostic.remediation,
                governed_element_identity=_stable_fragment_identity(
                    diagnostic.code,
                    diagnostic.raw,
                    occurrences[(diagnostic.code, raw_key)],
                ),
                resolved_rule=(
                    (
                        diagnostic.registry_namespace,
                        diagnostic.registry_key,
                        "registry",
                    )
                    if registry_diagnostic
                    else ("semantic_units", "*", "syntax")
                ),
            )
        )
    for diagnostic in page.document.note_relation_errors:
        if diagnostic.code == "unsupported_relation":
            continue
        raw_key = " ".join(diagnostic.raw.casefold().split())
        occurrences[(diagnostic.code, raw_key)] += 1
        findings.append(
            ContractFinding(
                code=diagnostic.code,
                severity="error",
                path=page.path,
                span=None,
                detail=diagnostic.message,
                remediation="Use one registered lower-snake-case relation and one wikilink target.",
                governed_element_identity=_stable_fragment_identity(
                    diagnostic.code,
                    diagnostic.raw,
                    occurrences[(diagnostic.code, raw_key)],
                ),
                resolved_rule=("relations", "*", "syntax"),
            )
        )
    return findings


def _conflict_findings(
    page: SemanticPageState,
    contracts: memory_schema.ResolvedMemoryContracts,
) -> list[ContractFinding]:
    return [
        ContractFinding(
            code=conflict.code,
            severity="error",
            path=page.path,
            span=None,
            detail=conflict.detail,
            remediation="Resolve the conflicting saved contract declarations.",
            governed_element_identity=conflict.resolved_rule[:2],
            resolved_rule=conflict.resolved_rule,
            contracts=conflict.contracts,
            provenance=conflict.provenance,
        )
        for conflict in contracts.conflicts
    ]


def registry_finding(reported: Mapping[str, Any], path: str) -> ContractFinding:
    """What the answer about the page at `path` says of a finding of its relation registry."""
    relation = reported.get("relation")
    if relation is not None:
        relation = str(relation)
        governed_element_identity = ("relations", relation)
        resolved_rule = ("relations", relation, "registry")
    else:
        governed_element_identity = ("relations", "registry", str(reported.get("path", "registry")))
        resolved_rule = ("relations", "*", "registry")
    severity = str(reported.get("severity", "error"))
    return ContractFinding(
        code=str(reported.get("code", "invalid_relation_registry")),
        severity=severity,
        path=path,
        span=None,
        detail=str(reported.get("detail", "invalid relation registry")),
        remediation=(
            "Repair the relation registry before validating pages."
            if severity == "error"
            else "Review the relation registry when convenient; this never blocks a write."
        ),
        governed_element_identity=governed_element_identity,
        resolved_rule=resolved_rule,
    )


def _registry_findings(
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
) -> list[ContractFinding]:
    findings = [registry_finding(reported, page.path) for reported in corpus.registry_for(page.path).findings]
    for fact in writer_authored_facts(page, corpus):
        code: str | None = None
        detail: str | None = None
        if fact.canonical_relation is None and page.definitions_unavailable:
            findings.append(_definitions_unavailable_finding(page))
            continue
        if fact.canonical_relation is None:
            code = "unregistered_relation"
            detail = f"relation {fact.raw_relation!r} is not registered"
        elif fact.registry_status == "deprecated":
            code = "inactive_relation"
            detail = f"relation {fact.canonical_relation!r} is deprecated"
        elif fact.registry_status == "scope_violation":
            code = "scope_violation"
            detail = f"relation {fact.canonical_relation!r} is outside its registry scope"
        if code is None or detail is None:
            continue
        relation = fact.canonical_relation or relation_registry.normalize_relation(
            fact.raw_relation
        )
        findings.append(
            ContractFinding(
                code=code,
                severity="warning" if code == "unregistered_relation" else "error",
                path=page.path,
                span=None,
                detail=detail,
                remediation=(
                    "Use an active registered relation valid for the authored page scope."
                    + (
                        " A bullet written as `Label: [[page]]` reads as a relation; write "
                        "a field that is not a relation as a sentence."
                        # Only the legacy note-level bullet grammar reads a label that
                        # way; a typed edge under `## Relations` is meant as one.
                        if code == "unregistered_relation"
                        and fact.origin == "semantic_relation"
                        and fact.source_kind == "file"
                        else ""
                    )
                ),
                governed_element_identity=("relations", fact.identity),
                resolved_rule=("relations", relation, "registry"),
            )
        )
    findings.extend(_endpoint_findings(page, corpus))
    return findings


def entity_type_registry(vault_root: Path) -> Any:
    from . import entity_types
    from .vocabulary.registry import RegistryError

    try:
        return entity_types.load_entity_types(vault_root)
    except RegistryError:
        # Without the vault's entity types a vault-defined type reads as unregistered,
        # which the endpoint check treats as undecided, never as a mismatch.
        return entity_types.core_registry()


def page_role(state: SemanticPageState) -> str | None:
    """The note-type role of a page; None when its note type cannot say. Reads no entity types."""
    note_type = _type_basis(state).resolve(normalized_compiled_type(state.page_type)).note_type
    return note_type.role if note_type is not None else None


def endpoint_page_kind(
    state: SemanticPageState | None, types: Any
) -> relation_endpoints.PageKind | None:
    """What a page is for endpoint matching; None when its note type cannot say."""
    if state is None:
        return None
    note_type = _type_basis(state).resolve(normalized_compiled_type(state.page_type)).note_type
    if note_type is None:
        return None
    return relation_endpoints.page_kind(note_type.role, state.frontmatter.get("entity_type"), types)


def fact_endpoints(
    page: SemanticPageState, corpus: SemanticCorpusContext, fact: RelationFact
) -> tuple[SemanticPageState | None, SemanticPageState | None]:
    """The subject and target pages of an edge `page` authors; None for a page not in `corpus`."""
    target_path = (fact.resolved_target_path or "").split("#", 1)[0]
    other = page if target_path == page.path else corpus.pages.get(target_path)
    # A reversed frontmatter field (`superseded_by`) authors the edge from its target.
    return (page, other) if fact.logical_source_path == fact.authored_path else (other, page)


def fits_scope(
    registry: relation_registry.RelationRegistry,
    key: str,
    page: SemanticPageState,
    fact: RelationFact,
) -> bool:
    """Whether the relation `key` is valid where `fact` stands: the page's projects, type and origin."""
    return (
        _registry_resolution(
            registry,
            key,
            projects=page.projects,
            page_type=page.page_type,
            source_kind=fact.source_kind,
            target_kind=fact.target_kind,
            origin=fact.origin,
        ).status
        != "scope_violation"
    )


def _sides_outside(
    endpoints: relation_endpoints.Endpoints,
    subject: SemanticPageState | None,
    target: SemanticPageState | None,
    types: Any,
) -> list[str]:
    """The sides of an edge whose page is definitely outside the declared families."""
    outside: list[str] = []
    for side, state in (("subject", subject), ("object", target)):
        kind = endpoint_page_kind(state, types)
        if kind is not None and relation_endpoints.fits(endpoints.side(side), kind, types) is False:
            outside.append(side)
    return outside


#: The finding code of an edge outside its relation's declared endpoints.
ENDPOINT_MISMATCH_CODE = "endpoint_mismatch"


class _LazyEntityTypes:
    """The vault's entity types, read on the first edge that declares endpoints."""

    def __init__(self, vault_root: Path) -> None:
        self._root = vault_root
        self._types: Any = None

    def get(self) -> Any:
        if self._types is None:
            self._types = entity_type_registry(self._root)
        return self._types


def sides_outside_endpoints(
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
    fact: RelationFact,
    types: _LazyEntityTypes | None = None,
) -> list[str]:
    """The sides of one edge `page` authors that sit outside its relation's declared endpoints.

    An edge whose relation declares none, or whose target this writer cannot resolve, has none.
    """
    if (
        fact.canonical_relation is None
        or fact.target_status != "resolved"
        or fact.resolved_target_path is None
    ):
        return []
    registry = corpus.registry_for(fact.authored_path)
    endpoints = registry.endpoints_of(fact.canonical_relation)
    if endpoints is None:
        return []
    loaded = (types or _LazyEntityTypes(corpus.vault_root)).get()
    subject, target = fact_endpoints(page, corpus, fact)
    sides = _sides_outside(endpoints, subject, target, loaded)
    definition = registry.definition(fact.canonical_relation)
    # A symmetric relation reads the same either way round, so it fits in either orientation.
    if sides and definition is not None and definition.direction == "symmetric":
        if not _sides_outside(endpoints, target, subject, loaded):
            return []
    return sides


def _endpoint_findings(
    page: SemanticPageState, corpus: SemanticCorpusContext
) -> list[ContractFinding]:
    """A non-blocking finding for each authored edge outside its relation's endpoints.

    The edge stays written. A page this writer cannot resolve, or one whose type leaves the
    question open, is not judged, so a withheld target reads like an absent one.
    """
    findings: list[ContractFinding] = []
    types = _LazyEntityTypes(corpus.vault_root)
    for fact in writer_authored_facts(page, corpus):
        sides = sides_outside_endpoints(page, corpus, fact, types)
        if not sides:
            continue
        findings.append(
            ContractFinding(
                code=ENDPOINT_MISMATCH_CODE,
                severity="warning",
                path=page.path,
                span=None,
                detail=(
                    f"relation {fact.canonical_relation!r}: the {' and '.join(sides)} page is "
                    "outside the endpoints the relation declares"
                ),
                remediation=relation_quality_advisory(ENDPOINT_MISMATCH_CODE)["remediation"],
                governed_element_identity=("relations", fact.identity),
                resolved_rule=("relations", fact.canonical_relation, "endpoints"),
            )
        )
    return findings


def _definitions_unavailable_finding(page: SemanticPageState) -> ContractFinding:
    return ContractFinding(
        code="REGISTRY_UNAVAILABLE", severity="error", path=page.path, span=None,
        detail="The selected vocabulary definitions required by this page are unavailable.",
        remediation="Restore admitted definitions or assign vocabulary during stopped maintenance.",
        governed_element_identity=("registry", "instance"),
        resolved_rule=("registry", "instance", "admission"),
    )


def _observed_namespaces(
    page: SemanticPageState,
    corpus: SemanticCorpusContext,
) -> dict[str, set[Any]]:
    required_relations: set[str] = set()
    allowed_relations: set[str] = set()
    for fact in writer_authored_facts(page, corpus):
        if fact.origin not in relation_registry.AUTHORED_ORIGINS:
            continue
        if fact.canonical_relation is not None:
            required_relations.add(fact.canonical_relation)
            allowed_relations.add(fact.canonical_relation)
        else:
            allowed_relations.add(relation_registry.normalize_relation(fact.raw_relation))
    return {
        "fields": set(page.frontmatter),
        "blocks": {unit.kind for unit in page.document.rich_units},
        "kinds": {unit.kind for unit in page.document.units},
        "categories": {category for unit in page.document.units for category in unit.resolved_categories},
        "relations": allowed_relations,
        "required_relations": required_relations,
    }


def _rule_finding(
    page: SemanticPageState,
    constraint: memory_schema.ResolvedContractConstraint,
    *,
    code: str,
    detail: str,
    severity: str,
    element: str | None = None,
) -> ContractFinding:
    governed_element = element or constraint.element
    return ContractFinding(
        code=code,
        severity=severity,
        path=page.path,
        span=None,
        detail=detail,
        remediation="Update the page or revise the applicable saved contract.",
        governed_element_identity=(constraint.namespace, governed_element),
        resolved_rule=constraint.identity,
        contracts=constraint.contracts,
        provenance=constraint.provenance,
    )


def _required_code(namespace: str) -> str:
    return {
        "fields": "CONTRACT_REQUIRED_FIELD",
        "blocks": "CONTRACT_REQUIRED_BLOCK",
        "kinds": "CONTRACT_REQUIRED_KIND",
        "categories": "CONTRACT_REQUIRED_CATEGORY",
        "relations": "CONTRACT_REQUIRED_RELATION",
    }[namespace]


def _unknown_code(namespace: str) -> str:
    return {
        "fields": "CONTRACT_UNKNOWN_FIELD",
        "blocks": "CONTRACT_UNKNOWN_BLOCK",
        "kinds": "CONTRACT_UNKNOWN_KIND",
        "categories": "CONTRACT_UNKNOWN_CATEGORY",
        "relations": "CONTRACT_UNKNOWN_RELATION",
    }[namespace]


def _governed_element(value: Any) -> str:
    if isinstance(value, str):
        return value
    value_type = type(value)
    return f"{value_type.__module__}.{value_type.__qualname__}:{value!r}"


def _page_rule_findings(
    page: SemanticPageState,
    contracts: memory_schema.ResolvedMemoryContracts,
    corpus: SemanticCorpusContext,
) -> list[ContractFinding]:
    if contracts.validation == "off" or contracts.validation is None:
        return []
    severity = "error" if contracts.validation == "strict" else "warning"
    observed = _observed_namespaces(page, corpus)
    findings: list[ContractFinding] = []
    for constraint in contracts.constraints:
        namespace, element, rule = constraint.identity
        if rule == "required" and constraint.value is True:
            values = (
                observed["required_relations"]
                if namespace == "relations"
                else observed.get(namespace, set())
            )
            if element not in values:
                findings.append(
                    _rule_finding(
                        page,
                        constraint,
                        code=_required_code(namespace),
                        detail=f"required {namespace} element {element!r} is missing",
                        severity=severity,
                    )
                )
        elif namespace == "fields" and rule == "types" and element in page.frontmatter:
            actual = memory_schema.value_type(page.frontmatter[element])
            if actual not in constraint.value:
                findings.append(
                    _rule_finding(
                        page,
                        constraint,
                        code="CONTRACT_FIELD_TYPE",
                        detail=(
                            f"field {element!r} has type {actual!r}, expected "
                            f"one of {constraint.value!r}"
                        ),
                        severity=severity,
                    )
                )
        elif namespace == "fields" and rule == "enum" and element in page.frontmatter:
            try:
                actual_identity = memory_schema.typed_scalar_identity(
                    page.frontmatter[element], label=f"field {element}"
                )
            except ValueError:
                actual_identity = None
            allowed = {
                memory_schema.typed_scalar_identity(value, label=f"field {element} enum")
                for value in constraint.value
            }
            if actual_identity not in allowed:
                findings.append(
                    _rule_finding(
                        page,
                        constraint,
                        code="CONTRACT_FIELD_ENUM",
                        detail=f"field {element!r} is outside its exact typed enum",
                        severity=severity,
                    )
                )
        elif rule == "allowed" and constraint.value is not None:
            values = observed.get(namespace, set())
            for unknown in sorted(values - set(constraint.value), key=_stable_value_key):
                findings.append(
                    _rule_finding(
                        page,
                        constraint,
                        code=_unknown_code(namespace),
                        detail=f"{namespace} element {unknown!r} is outside the finite allowed set",
                        severity=severity,
                        element=_governed_element(unknown),
                    )
                )
    return findings


# The rule that owns a page's relation disposition; a review answers its findings.
RELATION_DISPOSITION_RULE: tuple[str, str, str] = ("relations", "*", "disposition")


def spells_unlinked_reason() -> bool:
    """Whether the tool serving this call takes a reviewed-none decision as `unlinked_reason`."""
    if capabilities.current_tool_shape() != "public":
        return False
    from . import command_surface, public_surface

    tool = public_surface.typed_tool(command_surface.current_rendering())
    # Door operations keep grouped parameters; only typed tools declare this alias.
    return tool is not None and "unlinked_reason" in tool.model.model_fields


#: The relations that a disposition remediation names in its own text. Findings share a bounded response budget, so
#: the text names the best three; `options`, which the agent reply lists as its candidates, carries every named one.
_REMEDIATION_RELATIONS = 3


def _disposition_finding(
    page: SemanticPageState,
    disposition: RelationDisposition,
    corpus: SemanticCorpusContext,
    *,
    existing: bool = True,
) -> ContractFinding | None:
    if disposition.satisfied or not page.eligible_compiled:
        return None
    # The relations that settle the finding when they name a page that exists, so one corrected retry lands.
    named = relation_options.named_relations(corpus.registry_for(page.path))
    decision_arguments = (
        "unlinked_reason explaining your bounded review decision"
        if spells_unlinked_reason()
        else 'relation_disposition="reviewed_none" and relation_review_reason'
    )
    return ContractFinding(
        code=(
            "RELATION_DISPOSITION_STALE"
            if disposition.kind == "stale"
            else "RELATION_DISPOSITION_MISSING"
        ),
        severity="error",
        path=page.path,
        span=None,
        detail=_disposition_detail(page, disposition),
        # Both routes resolve the finding, and neither names a validate call: a
        # reviewed-none decision binds the page until it gains or loses a connection,
        # so sending it with its reason commits in one call on every route. Findings
        # share a bounded response budget, so this stays short; the size guard in
        # test_legacy_edit_reports_identity_backfill_before_review_replay is the
        # ceiling to respect when editing it.
        remediation=(
            ("Add a qualifying typed relation. " + relation_review_stable_id_remediation())
            if existing and page.identity_kind == "path"
            else (
                "Link a related page by a prose link or a specific relation that the evidence states"
                f"{relation_options.such_as(named[:_REMEDIATION_RELATIONS])}, or re-issue the same "
                f"{'edit' if existing else 'creation'} with "
                f"{decision_arguments}."
            )
        ),
        governed_element_identity=("relations", "disposition"),
        resolved_rule=RELATION_DISPOSITION_RULE,
        options=named,
    )


# These closed contract finding codes share fixed presentation text with compact replies.
# `{inspect}` is the relation-vocabulary read, spelled for the surface serving the call.
_RELATION_QUALITY_ADVISORIES = MappingProxyType({
    "endpoint_mismatch": (
        "an authored relation joins a page outside the endpoints its relation declares; "
        "the edge is written",
        "Optional. The edge is kept. Review the relation with "
        "`{inspect}`; keep it, or use a "
        "relation whose declared endpoints fit. Never rewrite an edge merely to clear "
        "this warning.",
    ),
    "RELATION_TYPED_EDGE_ABSENT": (
        "connected through wikilinks, cited provenance or generic associations only; "
        "no qualifying specific relation names the relationship",
        "Optional. Review the source and registered vocabulary with "
        "`{inspect}`. Author a specific relation "
        "only when supported; a prose link or no edge remains valid. "
        "Never author an edge merely to clear this warning.",
    ),
    "RELATION_AUTHORED_ALL_GENERIC": (
        "the admitted registered explicit relations authored by this page are all "
        "generic associations; incoming specific relations may still qualify",
        "Optional. Review the source and registered vocabulary with "
        "`{inspect}`. Use governed authorship "
        "for a supported specific relation; where none fits, propose a relation, keep the "
        "link in prose or leave no edge, because a write cannot add a generic relation. "
        "Never author an edge merely to clear this warning.",
    ),
})
RELATION_QUALITY_CODES = frozenset(_RELATION_QUALITY_ADVISORIES)


def relation_quality_advisory(code: str) -> dict[str, str]:
    """The detail and remediation of a relation-quality advisory, for the serving surface."""
    detail, remediation = _RELATION_QUALITY_ADVISORIES[code]
    inspect = capabilities.active_call_text(
        "schema_memory", {"operation": "inspect", "subject": "relations"}
    )
    return {"detail": detail, "remediation": remediation.format(inspect=inspect)}


def _relation_quality_finding(page: SemanticPageState, code: str, subject: str) -> ContractFinding:
    return ContractFinding(
        code=code,
        severity="warning",
        path=page.path,
        span=None,
        **relation_quality_advisory(code),
        governed_element_identity=("relations", subject),
        resolved_rule=("relations", "*", subject),
    )


def _authored_all_generic(page: SemanticPageState) -> ContractFinding:
    return _relation_quality_finding(page, "RELATION_AUTHORED_ALL_GENERIC", "authored_generic")


def _typed_edge_absent(page: SemanticPageState) -> ContractFinding:
    return _relation_quality_finding(page, "RELATION_TYPED_EDGE_ABSENT", "typed_edge")


def _authored_generic_finding(
    page: SemanticPageState, disposition: RelationDisposition, corpus: SemanticCorpusContext,
) -> ContractFinding | None:
    """Describe admitted explicit authorship independently of incoming specificity."""
    if not page.eligible_compiled:
        return None
    # Disposition already holds the writer's admitted facts; do not parse the page again.
    facts = (*disposition.qualifying_facts, *(item.fact for item in disposition.rejected_facts))
    definitions = []
    for fact in {fact.identity: fact for fact in facts}.values():
        # These are the explicit authoring origins fixed by the semantic contract.
        if fact.authored_path != page.path or fact.origin not in {
            "markdown_relation", "semantic_relation", "semantic_block",
        }:
            continue
        registry = corpus.registry_for(fact.authored_path)
        if not qualify_connectivity(fact, registry=registry, corpus=corpus).qualifies:
            continue
        definition = registry.definition(fact.canonical_relation or "")
        if definition is not None:
            definitions.append(definition)
    if not definitions or not all(definition.generic for definition in definitions):
        return None
    return _authored_all_generic(page)


def _typed_edge_finding(
    page: SemanticPageState, disposition: RelationDisposition
) -> ContractFinding | None:
    """Surface a page that connects but names no typed epistemic relationship.

    `warning` severity, so it can never enter the blocking set — the page is
    genuinely connected, and the gap is a review opportunity rather than a defect.
    """
    if not disposition.satisfied or not page.eligible_compiled:
        return None
    if disposition.qualifying_signal != "connectivity":
        return None
    return _typed_edge_absent(page)


def _disposition_detail(page: SemanticPageState, disposition: RelationDisposition) -> str:
    if disposition.kind == "stale":
        return "the saved non-edge relation disposition is no longer current"
    if page.document.canonical_section_present and page.document.canonical_bullet_count == 0:
        return (
            "the empty canonical Relations section requires a current "
            "reviewed or bootstrap disposition"
        )
    return "the compiled page needs a qualifying relation or explicit current review"


def _finding_sort_key(finding: ContractFinding) -> tuple[Any, ...]:
    span = finding.span
    return (
        finding.key,
        finding.path,
        span.start_offset if span is not None else -1,
        finding.detail,
    )


def _profile_topic_findings(page: SemanticPageState, vault_root: Path) -> list[ContractFinding]:
    """A profile page covers one domain or all of them: two domains is an error, an unregistered one a warning.

    A page that names two domains would serve one profile for both. A topic the registry does not know yet is only
    a warning, because a governed write registers a new topic; until then the page supplies nothing and is not global.
    """
    if not _type_basis(page).selects(normalized_compiled_type(page.page_type), note_types.profile):
        return []
    # Imported here: the taxonomy reads the vault's registry files, which a pure page judgement otherwise never needs.
    from . import source_taxonomy, vocabulary_resolution

    scope = vocabulary_resolution.profile_scope(
        source_taxonomy.load_taxonomy(vault_root), page.frontmatter.get("topics"),
    )
    named = ", ".join(scope.topics)
    if scope.kind == vocabulary_resolution.SCOPE_MULTIPLE:
        return [ContractFinding(
            code="INVALID_PROFILE_TOPICS", severity="error", path=page.path, span=None,
            detail=f"a profile covers one domain, and this page names several: {named}",
            remediation=(
                "Keep one topic on this page and write each other domain its own profile page, "
                "or remove the topics to make it the global profile."
            ),
            governed_element_identity=("frontmatter", "topics"),
            resolved_rule=("semantic_contract", "profile", "one_domain"),
        )]
    if scope.kind == vocabulary_resolution.SCOPE_UNRESOLVED:
        return [ContractFinding(
            code="UNRESOLVED_PROFILE_TOPIC", severity="warning", path=page.path, span=None,
            detail=f"the topic {named} is not a registered domain, so this profile is served for no turn",
            remediation=(
                "Register the domain in the domains registry, or name a registered domain; "
                "remove the topics only to make this the global profile."
            ),
            governed_element_identity=("frontmatter", "topics"),
            resolved_rule=("semantic_contract", "profile", "registered_domain"),
        )]
    return []


def _self_mark_findings(
    page: SemanticPageState, corpus: SemanticCorpusContext, before: SemanticPageState | None
) -> list[ContractFinding]:
    """The owner's self mark (an `identity` page field): a boolean, on an allowed type, on one live page.

    The type is judged by the entity type's `self_identity` attribute, never by its key. A second holder
    refuses only the write that sets the mark: a mark that two pages already carry is reported by the
    `owner_page` state, and it blocks no unrelated edit of either page. A restricted writer never sets the
    mark: an answer that followed from the holder would tell of a page withheld from that writer.
    """
    if page_fields.SHIPPED_IDENTITY_FIELDS.isdisjoint(page.frontmatter):
        return []
    from .governance import egress
    from .governance.principal import effective_principal

    findings: list[ContractFinding] = []
    for name in sorted(page_fields.identity_fields(corpus.vault_root)):
        if name not in page.frontmatter:
            continue
        identity = ("frontmatter", name)
        if type(page.frontmatter[name]) is not bool:
            findings.append(ContractFinding(
                code="INVALID_SELF_MARK", severity="error", path=page.path, span=None,
                detail=f"{name} must be a boolean", remediation=f"Set {name} to true or false.",
                governed_element_identity=identity, resolved_rule=("semantic_contract", name, "boolean"),
            ))
            continue
        if page.frontmatter[name] is not True:
            continue
        types = entity_type_registry(corpus.vault_root)
        if not types.carries_self_mark(str(page.frontmatter.get("entity_type") or "")):
            allowed = ", ".join(types.self_identity_ids)
            findings.append(ContractFinding(
                code="SELF_MARK_TYPE", severity="error", path=page.path, span=None,
                detail=f"{name}: true marks the owner's own page, and this page's entity type does not allow it",
                remediation=(
                    f"Remove {name} from this page, or set it on a page whose entity type is one of: {allowed}."
                ),
                governed_element_identity=identity, resolved_rule=("semantic_contract", name, "entity_type"),
            ))
        if before is not None and before.frontmatter.get(name) is True:
            continue
        # The explicit principal keeps a caller that no surface bound restricted. In a vault that can hide nothing from
        # that caller there is no filter, and it sets the mark.
        if egress.caller_restricted(corpus.vault_root, principal=effective_principal()) and (
            egress.restricted_release_filter(corpus.vault_root) is not None
        ):
            findings.append(ContractFinding(
                code="SELF_MARK_OWNER_ONLY", severity="error", path=page.path, span=None,
                detail=f"{name}: true marks the owner's own page, and this client cannot set it",
                remediation=f"Remove {name} from this page. The owner sets it.",
                governed_element_identity=identity, resolved_rule=("semantic_contract", name, "writer"),
            ))
            continue
        status_basis = lifecycle_statuses.Basis(corpus.vault_root)
        counts = writer_visible(corpus)
        # A page whose lifecycle class cannot be told holds the mark until someone shows it does not.
        holders = sorted(
            f'{other.path} ("{other.title}")'
            for other in corpus.pages.values()
            if other.path != page.path and other.frontmatter.get(name) is True
            # A page in a closed folder is not the owner's page in `owner_page`, so it holds nothing here either.
            and counts(other.path)
            # A mark on a type that cannot carry it claims nothing, so it holds nothing either.
            and types.carries_self_mark(str(other.frontmatter.get("entity_type") or ""))
            and (other.status_class or status_basis.classify(
                other.frontmatter.get("status"), path=other.path, frontmatter=other.frontmatter
            ).lifecycle_class) in (None, "live")
        )
        if holders:
            findings.append(ContractFinding(
                code="SELF_MARK_HELD", severity="error", path=page.path, span=None,
                detail=f"{name}: true is already set on {', '.join(holders)}, and one live page can carry it",
                remediation=(
                    f"Remove {name} from {holders[0]} first, after the owner confirms which page is theirs."
                ),
                governed_element_identity=identity, resolved_rule=("semantic_contract", name, "single_holder"),
            ))
    return findings


def _life_date_findings(
    page: SemanticPageState, root: Path, before: SemanticPageState | None,
) -> list[ContractFinding]:
    if page_fields.SHIPPED_LIFE_DATE_FIELDS.isdisjoint(page.frontmatter) or page_role(page) != "entity":
        return []
    fields = page_fields.life_date_fields(root)
    if before is not None and (
        page.page_type == before.page_type
        and page.frontmatter.get("entity_type") == before.frontmatter.get("entity_type")
        and all(
            (key in page.frontmatter) == (key in before.frontmatter)
            and type(page.frontmatter.get(key)) is type(before.frontmatter.get(key))
            and page.frontmatter.get(key) == before.frontmatter.get(key)
            for key in fields.values()
        )
    ):
        return []
    try:
        life_dates.check_page(root, page.path, page.frontmatter, fields, life_dates.owner_day(root))
    except life_dates.LifeDateError as error:
        return [ContractFinding(
            code=life_dates.INVALID_LIFE_DATE, severity="error", path=page.path, span=None,
            detail=error.detail, remediation=error.remediation,
            governed_element_identity=("frontmatter", error.field),
            resolved_rule=("semantic_contract", error.field, page_fields.LIFE_DATE_ROLE),
        )]
    return _several_date_findings(page, root, before, fields)


def _several_date_findings(
    page: SemanticPageState, root: Path, before: SemanticPageState | None, fields: Mapping[str, str],
) -> list[ContractFinding]:
    """Hold a changed life-date field that the type declares as a facet of several values to the facet's own rules."""
    from datetime import date

    from . import kind_move, link

    types = kind_move.page_entity_types(root, page.path, page.frontmatter)
    type_name = str(page.frontmatter.get("entity_type") or "")
    for name in sorted(life_dates.facets_of_several(types, type_name) & set(fields.values()) & set(page.frontmatter)):
        value = page.frontmatter[name]
        if before is not None and before.frontmatter.get(name) == value:
            continue
        # The page state holds a list as a tuple, and YAML reads an unquoted day as a date.
        several = isinstance(value, (list, tuple))
        given = [day.isoformat() if isinstance(day, date) else day for day in value] if several else value
        try:
            link.check_facets(types, type_name, {name: given})
        except link.LinkError as error:
            return [ContractFinding(
                code=error.code, severity="error", path=page.path, span=None, detail=error.reason,
                remediation=f"Give {name} the values that its facet declaration takes.",
                governed_element_identity=("frontmatter", name),
                resolved_rule=("semantic_contract", name, page_fields.LIFE_DATE_ROLE),
            )]
    return []


def _raw_findings(
    page: SemanticPageState,
    contracts: memory_schema.ResolvedMemoryContracts,
    corpus: SemanticCorpusContext,
    *,
    review: RelationReviewState | None,
    operation: str,
    before: SemanticPageState | None,
    before_corpus: SemanticCorpusContext,
    mode: str,
    include_relation_disposition: bool,
    carry_stale_review: bool,
    prior: RelationDisposition | None = None,
) -> tuple[list[ContractFinding], RelationDisposition | None]:
    disposition = None
    if include_relation_disposition:
        disposition = _relation_disposition(
            page,
            corpus,
            review=review,
            operation=operation,
            before=before,
            before_corpus=before_corpus,
            mode=mode,
            carry_stale_review=carry_stale_review,
            prior=prior,
        )
    findings: list[ContractFinding] = []
    structure_finding = compiled_structure_finding(page)
    if structure_finding is not None:
        findings.append(structure_finding)
    if "stance" in page.frontmatter and type(page.frontmatter["stance"]) is not bool:
        findings.append(ContractFinding(
            code="INVALID_STANCE", severity="error", path=page.path, span=None,
            detail="stance must be a boolean", remediation="Set stance to true or false.",
            governed_element_identity=("frontmatter", "stance"),
            resolved_rule=("semantic_contract", "stance", "boolean"),
        ))
    findings.extend(_self_mark_findings(page, corpus, before))
    findings.extend(_life_date_findings(page, corpus.vault_root, before))
    findings.extend(_profile_topic_findings(page, corpus.vault_root))
    findings.extend(_diagnostic_findings(page))
    minimum_finding = _missing_semantic_unit_finding(page)
    if minimum_finding is not None:
        findings.append(_definitions_unavailable_finding(page) if page.definitions_unavailable else minimum_finding)
    owners = corpus.identity_owners(page.identity)
    if page.identity_kind == "exomem_id" and not identity_owners_match(
        owners, page.path, folds=vault.vault_casefolds(corpus.vault_root)
    ):
        findings.append(
            ContractFinding(
                code="SEMANTIC_IDENTITY_DUPLICATE",
                severity="error",
                path=page.path,
                span=None,
                detail=(
                    "the stable page identity has another corpus owner: "
                    # `owners` can be None: the census and `pages` come from two
                    # separate walks and may diverge, so name that state rather
                    # than render a dangling colon.
                    + (", ".join(owners) if owners else "no census entry for this page")
                ),
                remediation="Resolve the duplicate stable identity before writing.",
                governed_element_identity=("identity", page.identity),
                resolved_rule=("semantic_contract", "identity", "unique"),
            )
        )
    findings.extend(_conflict_findings(page, contracts))
    findings.extend(_registry_findings(page, corpus))
    findings.extend(_page_rule_findings(page, contracts, corpus))
    if disposition is not None:
        disposition_finding = _disposition_finding(
            page,
            disposition,
            corpus,
            existing=before is not None or mode == "posthoc",
        )
        if disposition_finding is not None:
            findings.append(disposition_finding)
        typed_edge_finding = _authored_generic_finding(page, disposition, corpus)
        if typed_edge_finding is None:
            typed_edge_finding = _typed_edge_finding(page, disposition)
        if typed_edge_finding is not None:
            findings.append(typed_edge_finding)
    return findings, disposition


def _corpus_mismatch_finding(
    page: SemanticPageState,
    *,
    phase: str,
) -> ContractFinding:
    return ContractFinding(
        code="SEMANTIC_CORPUS_STATE_MISMATCH",
        severity="error",
        path=page.path,
        span=None,
        detail=(f"the supplied {phase}-corpus snapshot does not contain the evaluated page state"),
        remediation="Rebuild the immutable corpus context with the exact pending candidate.",
        governed_element_identity=(
            "corpus",
            phase,
            page.identity_kind,
            page.identity,
        ),
        resolved_rule=("semantic_contract", "corpus", "context"),
    )


def _migration_warning(finding: ContractFinding) -> ContractFinding:
    return replace(
        finding,
        severity="warning",
        detail=f"Pre-existing semantic debt retained: {finding.detail}",
    )


def evaluate(
    *,
    before: SemanticPageState | None,
    after: SemanticPageState,
    operation: str,
    mode: str,
    before_contracts: memory_schema.ResolvedMemoryContracts,
    after_contracts: memory_schema.ResolvedMemoryContracts,
    before_corpus: SemanticCorpusContext,
    after_corpus: SemanticCorpusContext,
    before_review: RelationReviewState | None = None,
    after_review: RelationReviewState | None = None,
    grandfathered: bool = False,
    non_worsening: bool = False,
    include_relation_disposition: bool = True,
    language_registry: semantic_language_registry.SemanticLanguageRegistry | None = None,
) -> SemanticContractResult:
    """Evaluate supplied immutable state without crossing any adapter boundary.

    `grandfathered` and `non_worsening` each let the page keep the error keys its before state
    already had and refuse only the ones the operation adds. The first comes from the activation
    baseline; the second from an operation that changes where a page lives or how its links are
    spelled, never what it says, so it owes no debt the page carried before it.
    """
    if mode not in {"precommit", "posthoc"}:
        raise ValueError("mode must be precommit or posthoc")
    before_context_matches = before is None or before_corpus.pages.get(before.path) == before
    effective_before_corpus = (
        before_corpus
        if before_context_matches or before is None
        else before_corpus.with_candidate(before)
    )
    after_context_matches = after_corpus.pages.get(after.path) == after
    effective_after_corpus = (
        after_corpus if after_context_matches else after_corpus.with_candidate(after)
    )
    # The before state is judged first: the page's standing decision decides
    # whether an edit that leaves it unconnected needs the decision asked again.
    before_findings: list[ContractFinding] = []
    before_disposition: RelationDisposition | None = None
    if before is not None:
        before_findings, before_disposition = _raw_findings(
            before,
            before_contracts,
            effective_before_corpus,
            review=before_review,
            operation=operation,
            before=before,
            before_corpus=effective_before_corpus,
            mode=mode,
            include_relation_disposition=include_relation_disposition,
            carry_stale_review=True,
        )
    # An audit judges the page as it stands, so it carries a decision the way the
    # before state does. A precommit check of an edit carries only through the
    # before state's disposition, so a create-like operation never carries.
    transition_carry = mode == "precommit" and operation not in _CREATE_LIKE
    after_findings, disposition = _raw_findings(
        after,
        after_contracts,
        effective_after_corpus,
        review=after_review,
        operation=operation,
        before=before,
        before_corpus=effective_before_corpus,
        mode=mode,
        include_relation_disposition=include_relation_disposition,
        carry_stale_review=mode == "posthoc",
        prior=before_disposition if transition_carry else None,
    )
    if not after_context_matches:
        after_findings.append(_corpus_mismatch_finding(after, phase="after"))
    if before is not None and not before_context_matches:
        after_findings.append(_corpus_mismatch_finding(before, phase="before"))

    raw_before_error_keys = {
        finding.key for finding in before_findings if finding.severity == "error"
    }
    raw_after_error_keys = {
        finding.key for finding in after_findings if finding.severity == "error"
    }
    use_subset_exception = (
        (grandfathered or non_worsening)
        and operation in _GRANDFATHERED_OPERATIONS
        and before is not None
    )
    normalized: list[ContractFinding] = []
    for finding in after_findings:
        if (
            use_subset_exception
            and finding.severity == "error"
            and finding.key in raw_before_error_keys
        ):
            normalized.append(_migration_warning(finding))
        else:
            normalized.append(finding)
    invalidated_disposition = bool(
        use_subset_exception
        and before_disposition is not None
        and disposition is not None
        and before_disposition.satisfied
        and not disposition.satisfied
    )
    new_error_keys = raw_after_error_keys - raw_before_error_keys
    errors = tuple(
        sorted(
            (item for item in normalized if item.severity == "error"),
            key=_finding_sort_key,
        )
    )
    warnings = tuple(
        sorted(
            (item for item in normalized if item.severity == "warning"),
            key=_finding_sort_key,
        )
    )
    findings = tuple(sorted((*errors, *warnings), key=_finding_sort_key))
    subset_allowed = use_subset_exception and raw_after_error_keys <= raw_before_error_keys
    blocking = () if subset_allowed and not invalidated_disposition else errors
    if new_error_keys and use_subset_exception:
        blocking = tuple(item for item in errors if item.key in new_error_keys)
    if invalidated_disposition:
        disposition_errors = tuple(
            item for item in errors if item.resolved_rule == RELATION_DISPOSITION_RULE
        )
        blocking = tuple(sorted({*blocking, *disposition_errors}, key=_finding_sort_key))
    if mode == "posthoc":
        blocking = ()
    should_block = bool(blocking) and mode == "precommit"
    kind_counts = tuple(sorted(Counter(unit.kind for unit in after.document.units).items()))
    category_counts = tuple(sorted(Counter(
        category for unit in after.document.units for category in unit.resolved_categories
    ).items()))
    compact_unit_count = sum(unit.form == "compact" for unit in after.document.units)
    rich_unit_count = sum(unit.form == "rich" for unit in after.document.units)
    category_feedback, category_feedback_omitted = _derive_category_feedback(
        after, language_registry
    )
    return SemanticContractResult(
        mode=mode,
        operation=operation,
        findings=findings,
        errors=errors,
        warnings=warnings,
        blocking_findings=blocking,
        should_block=should_block,
        semantic_unit_count=len(after.document.units),
        kind_counts=kind_counts,
        category_counts=category_counts,
        relation_disposition=disposition,
        actions=disposition.actions if disposition is not None else (),
        compact_unit_count=compact_unit_count,
        rich_unit_count=rich_unit_count,
        category_feedback=category_feedback,
        category_feedback_omitted=category_feedback_omitted,
    )
