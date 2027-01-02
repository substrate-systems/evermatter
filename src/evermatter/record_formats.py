"""Canonical collection adapters and bounded, read-only record queries."""

from __future__ import annotations

import base64
import csv
import datetime as dt
import hashlib
import heapq
import html
import json
import math
import re
import stat
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from . import (
    bounded_yaml,
    call_spans,
    context_refs,
    memory_refs,
    query_data,
    record_item_cache,
    record_page,
    request_budget,
    vault,
)
from . import structured_collections as collections
from .collection_profiles import PROFILES, profile_for
from .collection_store import import_operation
from .governance import egress, scrubber
from .query_compat import DEFAULT_DATE_COLUMN

_MARKER = re.compile(rb"<!--\s*exomem-record-id:\s*([0-9a-fA-F-]{36})\s*-->")
#: The item id of a candidate that is rendered only to prove that it reads back. No stored row has it.
PROBE_ITEM_KEY = "00000000-0000-4000-8000-000000000000"
# A title is words with spaces between them, or one space character when the line has nothing else.
_HEADING = re.compile(rb"^(#{1,6})\s+(\S+(?:[^\S\n]+\S+)*|[^\S\n])\s*(?:\r?\n|$)")
_FENCE_OPEN = re.compile(rb"^ {0,3}((?:`{3,}|~{3,}))[^\r\n]*(?:\r?\n|$)")
_MAX_LOG_BYTES = 2 * 1024 * 1024
_MAX_ITEM_FILES = 2_000
_MAX_RAW_ITEM_ENTRIES = 10_000
_MAX_ITEM_BYTES = 512 * 1024
_MAX_COLLECTION_BYTES = 8 * 1024 * 1024
_MAX_TOKEN_PAYLOAD_BYTES = 4 * 1024
_MAX_TOKEN_ENVELOPE_BYTES = 6 * 1024
_CURSOR_VERSION = "v1"
# Keeps its bytes: stored or signed data derives from it, so the rename never changes it.
_CURSOR_DOMAIN = b"exomem.record-continuation.v1\0"
_CURSOR_CHUNK_CHARS = 24
_MAX_HEADING_FIELDS = 8
_MAX_GRAMMAR_LITERAL_BYTES = 128
_MAX_NOTE_RULES = 32
_MAX_MARKDOWN_HEADINGS = 10_000
_MAX_RECORDS = 10_000
_MAX_CHILD_ROWS = 10_000
_MAX_CHILD_FIELDS = 16
_MAX_PRESENTATION_BLOCK_BYTES = 256 * 1024
#: A free-string field carries no declared vocabulary, so inspection reports the
#: values already in use. Both bounds are payload ceilings, not sampling limits:
#: every loaded item is counted at full value, and the cap only stops the emitted
#: distinct-value list from growing with the collection.
_MAX_OBSERVED_VALUES = 20
_MAX_OBSERVED_VALUE_CHARS = 120
_EXPANDED_METADATA_FIELDS = frozenset({"parent_record_id", "child_field", "child_index"})
_PRESENTATION_OPEN = re.compile(
    r"(?m)^<!-- exomem-record-presentation:v1 digest=sha256:([0-9a-f]{64}) -->\r?$"
)
_PRESENTATION_CLOSE = re.compile(r"(?m)^<!-- /exomem-record-presentation -->\r?$")
_ITEM_PRESENTATION_OPEN = re.compile(
    r"(?m)^<!-- exomem-item-presentation:v1 "
    r"recipe=sha256:([0-9a-f]{64}) item=sha256:([0-9a-f]{64}) -->\r?$"
)
_ITEM_PRESENTATION_CLOSE = re.compile(r"(?m)^<!-- /exomem-item-presentation:v1 -->\r?$")
_VAULT_RELATION_KINDS = frozenset(
    {"memory", "note", "source", "evidence", "entity", "plan", "record", "page"}
)
#: The key that ties a stored row to its collection, and the key of the stamp a rendered view carries.
#: The record format fixes both; other modules read them from here.
COLLECTION_ID_FIELD = "collection_id"
VIEW_STAMP_FIELD = "exomem_view"
#: The `type` of the page that keeps a candidate row which its collection refused.
HELD_TYPE = "held-record"
_SYSTEM_FIELDS = frozenset(
    {COLLECTION_ID_FIELD, "record_id", "item_version", "inferred", "ambiguous", "parent_record_id"}
)


def is_vault_link_kind(kind: str | None) -> bool:
    """Whether a link's declared kind addresses the vault. An unset kind addresses memory."""
    return kind is None or kind in _VAULT_RELATION_KINDS


def _profile_system_fields(manifest: collections.CollectionManifest) -> frozenset[str]:
    return _system_fields(manifest.semantic_profile)


def _system_fields(semantic_profile: str) -> frozenset[str]:
    profile = profile_for(semantic_profile)
    return frozenset(
        {
            COLLECTION_ID_FIELD,
            profile.item_id_property,
            "item_version",
            "inferred",
            "ambiguous",
            "parent_record_id",
        }
    )


def _profile_compatibility_envelope_fields(
    manifest: collections.CollectionManifest,
) -> frozenset[str]:
    """Return legacy frontmatter the adapter owns rather than the item schema."""
    if manifest.semantic_profile == "planning" and "updated" not in manifest.schema.fields:
        return frozenset({"updated"})
    return frozenset()


@dataclass(frozen=True, slots=True)
class SourceSpan:
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class ChildRow:
    values: dict[str, Any]
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class Record:
    identity: collections.ItemIdentity
    values: dict[str, Any]
    source: collections.SourceVersion
    span: SourceSpan
    body: str = ""
    children: tuple[ChildRow, ...] = ()
    ambiguous: bool = False


@dataclass(frozen=True, slots=True)
class InspectionContribution:
    identity: collections.ItemIdentity
    source: collections.SourceVersion
    observed: tuple[str | None, ...]
    desired_filename: str | None
    filename_unrenderable: bool


@dataclass(frozen=True, slots=True)
class AdapterSnapshot:
    records: tuple[Record, ...]
    snapshot: str
    # Canonical data only.  This deliberately omits the manifest so a saved
    # view can pin source state without invalidating itself on its own edit.
    data_snapshot: str
    insertion_offset: int | None = None
    diagnostics: tuple[collections.CollectionDiagnostic, ...] = ()
    source_versions: tuple[collections.SourceVersion, ...] = ()
    # Markdown-item collections also bind directory-only paths: an empty nested
    # directory is canonical state even though it has no file version.
    source_inventory: tuple[tuple[str, str, str], ...] = ()
    path_guards: tuple[vault.PathGuard, ...] = ()
    directory_guards: tuple[vault.DirectoryCensusGuard, ...] = ()
    source_bytes: tuple[tuple[str, bytes], ...] = ()
    # Item files that carry the vault's note identity outside the item schema (counted, never imported).
    note_identity_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _HeadingField:
    name: str
    type: str
    format: str | None


@dataclass(frozen=True, slots=True)
class _HeadingNote:
    field: str
    open: str
    close: str


@dataclass(frozen=True, slots=True)
class _HeadingGrammar:
    level: int
    fields: tuple[_HeadingField, ...]
    separator: str
    note: _HeadingNote | None


class CollectionAdapter(Protocol):
    mutable: bool

    def read(self) -> AdapterSnapshot: ...

    def refuse_mutation(self, action: str) -> None: ...


@dataclass(slots=True)
class _BaseAdapter:
    vault_root: Path
    manifest: collections.CollectionManifest
    authorize_path: Callable[[str], bool] | None = None
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None
    mutable: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        self.mutable = self.manifest.storage.strategy != "dataset"

    def refuse_mutation(self, action: str) -> None:
        raise collections.CollectionError(
            "UNSUPPORTED_RECORD_MUTATION",
            f"{action} is unsupported for {self.manifest.storage.strategy} storage",
        )

    @property
    def source_path(self) -> Path:
        return self.vault_root / self.manifest.storage.source

    def _manifest_version(self) -> collections.SourceVersion:
        current = collections.source_version(self.vault_root / self.manifest.path)
        if current.hash != self.manifest.manifest_version.hash:
            refreshed = collections.load_manifest(
                self.vault_root, self.vault_root / self.manifest.path
            )
            if (
                replace(
                    self.manifest,
                    manifest_version=refreshed.manifest_version,
                    audit_head=refreshed.audit_head,
                )
                == refreshed
            ):
                return current
            raise collections.CollectionError(
                "STALE_COLLECTION_MANIFEST", "collection manifest changed after it was loaded"
            )
        return self.manifest.manifest_version

    def _require_authorized(self, relative: str) -> bool:
        """Authorize before a canonical path can affect any public state."""
        if self.authorize_path is None or self.authorize_path(relative):
            return True
        return False

    def _validate_values(
        self, values: dict[str, Any], *, allowed_fields: Iterable[str] = ()
    ) -> None:
        if _profile_system_fields(self.manifest).intersection(self.manifest.schema.fields):
            raise collections.CollectionError(
                "RESERVED_RECORD_FIELD", "schema uses a reserved record field"
            )
        self.manifest.schema.validate(values, allowed_fields=allowed_fields)

    def _project_values(self, values: Mapping[str, Any]) -> dict[str, Any]:
        return dict(values) if self.project_values is None else self.project_values(values)

    def _identity(self, values: dict[str, Any], marker: str | None) -> collections.ItemIdentity:
        if marker is not None:
            return collections.ItemIdentity(self.manifest.collection_id, marker)
        serialized = collections.manifest_natural_key(self.manifest, values)
        return collections.ItemIdentity(
            self.manifest.collection_id,
            collections.inferred_item_key(self.manifest.collection_id, serialized),
            inferred=True,
        )


class MarkdownLogAdapter(_BaseAdapter):
    def read(self) -> AdapterSnapshot:
        manifest_version = self._manifest_version()
        source = self.source_path
        if not self._require_authorized(self.manifest.storage.source):
            raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
        try:
            data, guard = vault.read_bounded_guarded_bytes(
                self.vault_root,
                source.relative_to(self.vault_root).as_posix(),
                limit=_MAX_LOG_BYTES,
            )
        except vault.PathGuardError as error:
            raise collections.CollectionError(
                "SOURCE_NOT_FOUND", "canonical source could not be read"
            ) from error
        return replace(
            self.read_bytes(data, manifest_version=manifest_version), path_guards=(guard,)
        )

    def read_bytes(
        self, data: bytes, *, manifest_version: collections.SourceVersion | None = None
    ) -> AdapterSnapshot:
        """Parse caller-held canonical bytes without reopening the log source."""
        if len(data) > _MAX_LOG_BYTES:
            raise collections.CollectionError(
                "RECORD_SOURCE_TOO_LARGE", "markdown log exceeds the byte limit"
            )
        manifest_version = manifest_version or self.manifest.manifest_version
        descriptor = self.manifest.storage.descriptor
        section = descriptor.get("section")
        item_heading = descriptor.get("item_heading")
        if not isinstance(section, Mapping) or not isinstance(item_heading, Mapping):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "markdown log needs section and item heading grammar"
            )
        section_level, section_title = section.get("level"), section.get("title")
        if (
            type(section_level) is not int
            or not 1 <= section_level <= 6
            or not _bounded_literal(section_title)
        ):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "markdown log grammar is invalid"
            )
        grammar = _heading_grammar(item_heading)
        _status_values(descriptor, None)
        insertion = descriptor.get("insertion")
        if insertion not in {"newest-first", "oldest-first"}:
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "markdown log needs an insertion direction"
            )
        prefix, delimiter, child_fields, child_container = _child_grammar(
            descriptor.get("child_rows"), self.manifest.schema
        )

        headings = _headings_outside_fences(data)
        section_heading = next(
            (
                item
                for item in headings
                if item.level == section_level and item.title == section_title
            ),
            None,
        )
        if section_heading is None:
            raise collections.CollectionError(
                "COLLECTION_SECTION_NOT_FOUND", "declared markdown section was not found"
            )
        section_end = next(
            (
                item.start
                for item in headings
                if item.start > section_heading.start and item.level <= section_level
            ),
            len(data),
        )
        entries: list[_Heading] = []
        for item in headings:
            request_budget.checkpoint()
            if (
                section_heading.end <= item.start < section_end
                and item.level == grammar.level
                and _log_values(item.title, grammar) is not None
            ):
                if len(entries) >= _MAX_RECORDS:
                    raise collections.CollectionError(
                        "RECORD_LIMIT", "markdown log has too many parsed records"
                    )
                entries.append(item)
        records: list[Record] = []
        child_count = 0
        for index, item in enumerate(entries):
            request_budget.checkpoint()
            end = entries[index + 1].start if index + 1 < len(entries) else section_end
            block = data[item.start : end]
            values = _log_values(item.title, grammar)
            if values is None:
                raise collections.CollectionError(
                    "INVALID_RECORD_HEADING", "record heading does not match its manifest grammar"
                )
            values.update(_status_values(descriptor, values.get("note")))
            children = _child_rows(
                block, item.start, prefix, delimiter, child_fields, _MAX_CHILD_ROWS - child_count
            )
            child_count += len(children)
            if children:
                values[child_container] = [child.values for child in children]
            if grammar.note is not None:
                note = values[grammar.note.field]
                if note is not None and type(note) is not str:
                    raise collections.CollectionError(
                        "SCHEMA_FIELD_TYPE", "heading note must be a string"
                    )
                self._validate_values(values, allowed_fields=(grammar.note.field,))
            else:
                self._validate_values(values)
            marker_match = _marker_outside_fences(block)
            marker = None
            if marker_match:
                marker = memory_refs.normalize_id(marker_match.group(1).decode("ascii"))
                if marker is None:
                    raise collections.CollectionError(
                        "INVALID_RECORD_ID", "markdown marker is not a UUID"
                    )
            identity = self._identity(values, marker)
            values = self._project_values(values)
            records.append(
                Record(
                    identity=identity,
                    values=values,
                    source=collections.SourceVersion(
                        path=self.manifest.storage.source,
                        hash=hashlib.sha256(block).hexdigest(),
                    ),
                    span=SourceSpan(item.start, end),
                    children=children,
                )
            )
        records, diagnostics = _mark_ambiguous(records)
        source_version = collections.SourceVersion(
            path=self.manifest.storage.source, hash=hashlib.sha256(data).hexdigest()
        )
        insertion_offset = (
            _first_content_offset(data, section_heading.end, section_end)
            if insertion == "newest-first"
            else section_end
        )
        return AdapterSnapshot(
            records=tuple(records),
            snapshot=_snapshot(
                [
                    (manifest_version.path, manifest_version.hash),
                    (source_version.path, source_version.hash),
                ]
            ),
            data_snapshot=_snapshot([(source_version.path, source_version.hash)]),
            insertion_offset=insertion_offset,
            diagnostics=diagnostics,
            source_versions=(manifest_version, source_version),
            source_bytes=((self.manifest.storage.source, data),),
        )


def _file_row(
    manifest: collections.CollectionManifest, frontmatter: Mapping[str, Any], marker: str | None
) -> collections.ItemIdentity | None:
    """The row that a Markdown file below the source of a markdown-items collection holds, None for a file that is no
    row. A row of another collection, or of another schema version, is an error."""
    profile = profile_for(manifest.semantic_profile)
    if marker is None or frontmatter.get("type") != profile.item_type:
        return None
    collection_id = memory_refs.normalize_id(str(frontmatter.get("collection_id", "")))
    item_id = memory_refs.normalize_id(str(frontmatter.get(profile.item_id_property, "")))
    if collection_id != manifest.collection_id or item_id is None:
        raise collections.CollectionError(
            "INVALID_RECORD_ITEM" if profile.name == "records" else "INVALID_PLAN",
            "record item identity is invalid" if profile.name == "records" else "plan item identity is invalid",
        )
    if frontmatter.get("schema_version") != manifest.schema.version:
        raise collections.CollectionError("UNSUPPORTED_ITEM_SCHEMA_VERSION", "item schema version differs")
    return collections.ItemIdentity(collection_id, item_id)


def lists_file(vault_root: Path, manifest: collections.CollectionManifest, relative: str, digest: str) -> bool:
    """Whether a collection that keeps its rows in files names the file at `relative` as its own, with the text
    `digest`: its manifest, the one file that holds its rows, or a file that `MarkdownItemsAdapter` reads as a row.

    It reads that file alone, because the adapter reads every file of the collection for each answer."""
    if manifest.storage.strategy == collections.SQLITE_STORAGE:
        return False
    if relative == manifest.path:
        return True
    if manifest.storage.strategy != collections.MARKDOWN_ITEMS_STORAGE:
        return relative == manifest.storage.source
    if not relative.startswith(manifest.storage.source + "/") or not relative.endswith(".md"):
        return False
    data, found, _guard = record_item_cache.read_item(Path(vault_root), relative, limit=_MAX_ITEM_BYTES)
    frontmatter, _body, marker = record_item_cache.parsed_frontmatter(found, _decode_item_bytes(data))
    return found == digest and _file_row(manifest, frontmatter, marker) is not None


def item_limit_refusal(vault_root: Path, maximum: int | None = None) -> collections.CollectionError:
    """The refusal of a collection whose folder holds more than ``maximum`` entries, with the way past it.

    The file mode reads and changes ``_MAX_ITEM_FILES``. The move into the store reads each file once and so
    takes the raw bound of the walk, ``_MAX_RAW_ITEM_ENTRIES``.
    """
    maximum = _MAX_ITEM_FILES if maximum is None else maximum
    moved = import_operation.route(vault_root)
    smaller = (f"take files out of the folder until at most {_MAX_RAW_ITEM_ENTRIES:,} files and folders remain, keep them "
               "elsewhere, and add their rows after the move")
    if maximum > _MAX_ITEM_FILES:
        return collections.CollectionError(
            "RECORD_ITEM_LIMIT",
            f"the collection's folder holds more than {maximum:,} files and folders, which is the most that the move into "
            "the collection store reads",
            {"maximum": maximum, "remediation": f"Before the move, {smaller}."},
        )
    return collections.CollectionError(
        "RECORD_ITEM_LIMIT",
        f"this collection keeps one file for each row, and its folder holds more than {maximum:,} files and folders, "
        "which is the most that can be read or changed in files",
        {
            "maximum": maximum,
            "remediation": f"To hold more rows, the owner moves the collection into the collection store: {moved}. If the "
                           f"folder holds more than {_MAX_RAW_ITEM_ENTRIES:,} files and folders, first {smaller}.",
        },
    )


@dataclass(slots=True)
class MarkdownItemsAdapter(_BaseAdapter):
    #: The files and folders one read takes; only the move into the store asks for more than the default.
    max_files: int | None = field(default=None, kw_only=True)

    def read(self) -> AdapterSnapshot:
        manifest_version = self._manifest_version()
        source = self.source_path
        source_relative = source.relative_to(self.vault_root).as_posix()
        if not self._require_authorized(source_relative):
            raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
        try:
            root_guard = vault.DirectoryCensusGuard.capture(
                self.vault_root, source_relative, max_entries=_MAX_RAW_ITEM_ENTRIES
            )
        except vault.PathGuardError as error:
            if error.code == "PATH_GUARD_LIMIT":
                raise item_limit_refusal(self.vault_root, self.max_files) from error
            raise collections.CollectionError(
                "SOURCE_NOT_FOUND", "canonical item directory could not be read"
            ) from error
        if root_guard.directory_identity is None:
            raise collections.CollectionError(
                "SOURCE_NOT_FOUND", "canonical item directory could not be read"
            )
        records: list[Record] = []
        versions: list[tuple[str, str]] = []
        inventory: list[tuple[str, str, str]] = [
            (source.relative_to(self.vault_root).as_posix(), "directory", "")
        ]
        total_bytes = 0
        paths: list[str] = []
        directory_guards_list: list[vault.DirectoryCensusGuard] = [root_guard]
        path_guards: list[vault.PathGuard] = []
        source_bytes: list[tuple[str, bytes]] = []
        stamped: list[str] = []
        pending = [root_guard]
        candidates = 0
        public_candidates = 0
        most = _MAX_ITEM_FILES if self.max_files is None else self.max_files
        check = request_budget.current_checkpoint()
        while pending:
            directory_guard = pending.pop()
            for entry in directory_guard.entries:
                if check is not None:
                    check()
                candidates += 1
                if candidates > _MAX_RAW_ITEM_ENTRIES:
                    raise item_limit_refusal(self.vault_root, self.max_files)
                if stat.S_ISDIR(entry.mode):
                    authorized = self._require_authorized(entry.relative_path)
                    if authorized:
                        public_candidates += 1
                        if public_candidates > most:
                            raise item_limit_refusal(self.vault_root, self.max_files)
                        inventory.append((entry.relative_path, "directory", ""))
                    try:
                        child_guard = vault.DirectoryCensusGuard.capture(
                            self.vault_root, entry.relative_path, max_entries=_MAX_RAW_ITEM_ENTRIES
                        )
                    except vault.PathGuardError as error:
                        raise collections.CollectionError(
                            "INVALID_RECORD_ITEM_PATH", "item inventory changed while it was read"
                        ) from error
                    if authorized:
                        directory_guards_list.append(child_guard)
                    pending.append(child_guard)
                elif self._require_authorized(entry.relative_path):
                    public_candidates += 1
                    if public_candidates > most:
                        raise item_limit_refusal(self.vault_root, self.max_files)
                    paths.append(entry.relative_path)
        paths.sort()
        for relative in paths:
            if check is not None:
                check()
            # The raw walk ceiling above is deliberately separate from public
            # file/byte limits. Never open an unreleased candidate merely to
            # discover whether it is malformed or large.
            if not self._require_authorized(relative):
                continue
            try:
                data, digest, file_guard = record_item_cache.read_item(
                    self.vault_root,
                    relative,
                    limit=_MAX_ITEM_BYTES,
                )
            except vault.PathGuardError as error:
                raise collections.CollectionError(
                    "SOURCE_NOT_FOUND", "canonical item file could not be read"
                ) from error
            rel = relative
            path_guards.append(file_guard)
            total_bytes += len(data)
            if total_bytes > _MAX_COLLECTION_BYTES:
                raise collections.CollectionError(
                    "RECORD_SOURCE_TOO_LARGE", "collection exceeds the byte limit"
                )
            versions.append((rel, digest))
            source_bytes.append((rel, data))
            inventory.append((rel, "file", digest))
            if Path(rel).suffix != ".md":
                continue
            text = _decode_item_bytes(data)
            try:
                frontmatter, body, marker = record_item_cache.parsed_frontmatter(digest, text)
            except vault.FrontmatterError as error:
                raise collections.CollectionError(error.code, error.reason) from error
            identity = _file_row(self.manifest, frontmatter, marker)
            if identity is None:
                continue
            profile = profile_for(self.manifest.semantic_profile)
            compatibility_envelope = _profile_compatibility_envelope_fields(self.manifest)
            # A record item is a vault note, so ID backfill may stamp the note's own identity on it.
            # That key belongs to the vault, not to the item schema, unless the schema declares it.
            note_identity = {
                key for key in memory_refs.IDENTITY_KEYS if key not in self.manifest.schema.fields
            }
            values = {
                name: _json_value(value)
                for name, value in frontmatter.items()
                if name
                not in {
                    "type",
                    "collection_id",
                    profile.item_id_property,
                    "schema_version",
                    *compatibility_envelope,
                    *note_identity,
                }
            }
            if note_identity & frontmatter.keys():
                stamped.append(rel)
            self._validate_values(values)
            values = self._project_values(values)
            records.append(
                Record(
                    identity=identity,
                    values=values,
                    source=collections.SourceVersion(path=rel, hash=digest),
                    span=SourceSpan(0, len(data)),
                    body=body,
                )
            )
        known = {path for path, _kind, _digest in inventory}
        directory_guards = tuple(directory_guards_list)
        if self.authorize_path is None and any(
            entry.relative_path not in known
            for directory_guard in directory_guards
            for entry in directory_guard.entries
        ):
            raise collections.CollectionError(
                "INVALID_RECORD_ITEM_PATH", "item inventory changed while it was read"
            )
        try:
            vault.recheck_path_guards(self.vault_root, path_guards)
            for directory_guard in directory_guards:
                directory_guard.recheck(self.vault_root)
        except vault.PathGuardError as error:
            raise collections.CollectionError(
                "INVALID_RECORD_ITEM_PATH", "item inventory changed while it was read"
            ) from error
        records, diagnostics = _mark_ambiguous(records)
        source_versions = (manifest_version,) + tuple(
            collections.SourceVersion(path=path, hash=digest) for path, digest in versions
        )
        inventory.sort()
        return AdapterSnapshot(
            tuple(records),
            _snapshot(
                [(manifest_version.path, manifest_version.hash)]
                + [(f"{kind}:{path}", digest) for path, kind, digest in inventory]
            ),
            _snapshot([(f"{kind}:{path}", digest) for path, kind, digest in inventory]),
            diagnostics=diagnostics,
            source_versions=source_versions,
            source_inventory=tuple(inventory),
            path_guards=tuple(path_guards),
            directory_guards=directory_guards,
            source_bytes=tuple(source_bytes),
            note_identity_paths=tuple(stamped),
        )


class DatasetAdapter(_BaseAdapter):
    mutable = False

    def read(self) -> AdapterSnapshot:
        manifest_version = self._manifest_version()
        source = self.source_path
        if not self._require_authorized(self.manifest.storage.source):
            raise collections.CollectionError("COLLECTION_NOT_FOUND", "collection was not found")
        record_path = self.manifest.storage.descriptor.get("record_path")
        if record_path is not None and (not isinstance(record_path, str) or not record_path):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "dataset record path must be a non-empty string"
            )
        try:
            source_bytes, source_guard = vault.read_bounded_guarded_bytes(
                self.vault_root,
                self.manifest.storage.source,
                limit=_MAX_COLLECTION_BYTES,
            )
            _format, rows, _columns, _warnings = query_data.load_rows_bytes(
                source_bytes, source.suffix, record_path
            )
        except (query_data.QueryDataError, vault.PathGuardError) as error:
            raise collections.CollectionError(error.code, error.reason) from error
        digest = hashlib.sha256(source_bytes).hexdigest()
        key_name = self.manifest.storage.descriptor.get("key")
        records: list[Record] = []
        for index, row in enumerate(rows):
            values = _schema_values(
                {name: _json_value(value) for name, value in row.items()}, self.manifest
            )
            self._validate_values(values)
            if key_name is not None:
                key = str(values.get(str(key_name), ""))
                if not key:
                    raise collections.CollectionError(
                        "INVALID_DATASET_KEY", "declared dataset key is missing"
                    )
                identity = collections.ItemIdentity(self.manifest.collection_id, key)
            else:
                identity = self._identity(values, None)
            values = self._project_values(values)
            records.append(
                Record(
                    identity=identity,
                    values=values,
                    source=collections.SourceVersion(
                        path=self.manifest.storage.source, hash=digest
                    ),
                    span=SourceSpan(index, index + 1),
                )
            )
        records, diagnostics = _mark_ambiguous(records)
        source_version = collections.SourceVersion(path=self.manifest.storage.source, hash=digest)
        return AdapterSnapshot(
            tuple(records),
            _snapshot(
                [
                    (manifest_version.path, manifest_version.hash),
                    (source_version.path, source_version.hash),
                ]
            ),
            _snapshot([(source_version.path, source_version.hash)]),
            diagnostics=diagnostics,
            source_versions=(manifest_version, source_version),
            path_guards=(source_guard,),
            source_bytes=((self.manifest.storage.source, source_bytes),),
        )


def load_adapter(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    *,
    authorize_path: Callable[[str], bool] | None = None,
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
) -> CollectionAdapter:
    """Return the declared canonical adapter without inferring domain grammar."""
    from .collection_store.preview import selected_writer

    writer = selected_writer(vault_root, manifest)
    if writer is not None:
        from .collection_store.reader import StoreAdapter

        return StoreAdapter(writer, manifest, project_values)
    if manifest.storage.strategy == "markdown-log":
        return MarkdownLogAdapter(Path(vault_root), manifest, authorize_path, project_values)
    if manifest.storage.strategy == "markdown-items":
        return MarkdownItemsAdapter(Path(vault_root), manifest, authorize_path, project_values)
    if manifest.storage.strategy == "dataset":
        return DatasetAdapter(Path(vault_root), manifest, authorize_path, project_values)
    if manifest.storage.strategy == collections.SQLITE_STORAGE:
        # A routed store collection refuses before this point.
        raise collections.sqlite_store_required()
    raise collections.CollectionError("UNSUPPORTED_STORAGE", "collection storage is unsupported")


def read_served_snapshot(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    *,
    authorize_path: Callable[[str], bool] | None = None,
) -> AdapterSnapshot:
    """`load_adapter(...).read()` for a pass that no request binds to the store (the due-state full pass).

    A collection the store owns is read in one short slice of its own (`runtime.read_slice`) and returned as
    rows in memory, so the caller groups and resolves their links after the store is released. A collection in
    files reads as `load_adapter` reads it. A store that cannot answer raises `CollectionError`.
    """
    from .collection_store import ownership
    from .collection_store import runtime as store_runtime
    from .collection_store.preview import bound_writer

    def read() -> AdapterSnapshot:
        return load_adapter(vault_root, manifest, authorize_path=authorize_path).read()

    # A request that binds the store reads through it, and a file collection needs no store read at all:
    # borrowing the store for one would only make other callers wait.
    if bound_writer(vault_root) is not None or ownership.current(vault_root).selected(vault_root, manifest) is None:
        return read()
    return store_runtime.read_slice(vault_root, read)


def validate_storage_contract(manifest: collections.CollectionManifest) -> None:
    """Validate strategy-specific descriptor grammar without opening canonical data."""
    descriptor = manifest.storage.descriptor
    if manifest.storage.item_rows:
        return  # An item-row strategy declares no descriptor grammar.
    if manifest.storage.strategy == "dataset":
        record_path = descriptor.get("record_path")
        if record_path is not None and (not isinstance(record_path, str) or not record_path):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR",
                "dataset record path must be a non-empty string",
            )
        key = descriptor.get("key")
        if key is not None and (
            not isinstance(key, str) or not key or key not in manifest.schema.fields
        ):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR",
                "dataset key must name a declared field",
            )
        return
    section = descriptor.get("section")
    item_heading = descriptor.get("item_heading")
    if not isinstance(section, Mapping) or not isinstance(item_heading, Mapping):
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR",
            "markdown log needs section and item heading grammar",
        )
    section_level, section_title = section.get("level"), section.get("title")
    if (
        type(section_level) is not int
        or not 1 <= section_level <= 6
        or not _bounded_literal(section_title)
    ):
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "markdown log grammar is invalid"
        )
    heading = _heading_grammar(item_heading)
    for heading_field in heading.fields:
        field = manifest.schema.fields.get(heading_field.name)
        if field is None or field.type != heading_field.type:
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR",
                "markdown log heading fields must match declared item fields",
            )
    _status_values(descriptor, None)
    if descriptor.get("insertion") not in {"newest-first", "oldest-first"}:
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR",
            "markdown log needs an insertion direction",
        )
    _child_grammar(descriptor.get("child_rows"), manifest.schema)


#: The keys of a view stamp, in the order a log block's stamp comment writes them (design §16 A2).
_LOG_STAMP_KEYS = ("s", "i", "v", "h")  # nosemgrep: ep-word-set -- the stamp's fixed keys.
# The stamp comment is this module's own fixed format; the pattern checks its shape only.
# nosemgrep: ep-regex-over-markup -- it matches only the stamp line this module writes, never parsed markup.
_LOG_STAMP = re.compile(
    rb"<!-- exomem-view s=([0-9a-fA-F-]{36}) i=([0-9a-fA-F-]{36}) v=([1-9][0-9]{0,18}) h=([0-9a-f]{12}) -->"
)


def _log_block_stamp_line(view_stamp: Mapping[str, str | int]) -> str:
    return "<!-- exomem-view " + " ".join(f"{key}={view_stamp[key]}" for key in _LOG_STAMP_KEYS) + " -->"


def read_log_block_stamp(data: bytes) -> dict[str, str | int] | None:
    """The view stamp that a log block's bytes carry, or None (design §16 A2).

    It reads the one stamp comment line outside the block's fences, as
    ``render_markdown_log_item`` writes it. A block with no stamp line, more than one, or a
    malformed one carries none.
    """
    found: list[dict[str, str | int]] = []
    fence: tuple[bytes, int] | None = None
    for raw in data.splitlines(keepends=True):
        if fence is not None:
            if _closes_fence(raw, fence):
                fence = None
            continue
        if (opened := _opens_fence(raw)) is not None:
            fence = opened
            continue
        if not raw.strip().startswith(b"<!-- exomem-view "):
            continue
        match = _LOG_STAMP.fullmatch(raw.strip())
        identities = [memory_refs.normalize_id(match.group(index).decode("ascii")) for index in (1, 2)] if match else []
        if match is None or None in identities:
            return None
        found.append({"s": identities[0], "i": identities[1], "v": int(match.group(3)), "h": match.group(4).decode()})
    return found[0] if len(found) == 1 else None


@dataclass(frozen=True, slots=True)
class RecordText:
    """What the text of a page says about the rows that a Records or Planning writer put in it (`record_text`)."""

    #: Whether the collection store wrote it: the page or one of its log blocks carries the view stamp.
    stamped: bool
    #: The collection that a page of one row names, or the page of a row that the collection refused.
    collection: str | None
    #: The row that each block of a log names, in the order of the text.
    rows: tuple[str, ...]


#: Bytes that a page with a `record_text` holds at least one of, for a first look at many pages.
RECORD_TEXT_SIGNS = (b"exomem-record-id:", VIEW_STAMP_FIELD.encode(), COLLECTION_ID_FIELD.encode())


def record_text(frontmatter: Mapping[str, Any] | None, data: bytes) -> RecordText | None:
    """The mark that a writer of record pages left in a page, or None for a page that no such writer wrote.

    A copy of the page under any path keeps the mark: the view stamp of the collection store, the frontmatter of a page
    of one row (`render_markdown_item`) or of a refused one (`HELD_TYPE`), or the marker of a log's block
    (`render_markdown_log_item`) on a line of its own. A marker in a fenced code block is an example, as in
    `read_log_block_stamp`.
    """
    fields = frontmatter or {}
    collection = memory_refs.normalize_id(fields.get(COLLECTION_ID_FIELD))
    of_row = collection is not None and any(
        fields.get("type") == profile.item_type and memory_refs.normalize_id(fields.get(profile.item_id_property))
        for profile in PROFILES.values()
    ) or collection is not None and fields.get("type") == HELD_TYPE and memory_refs.normalize_id(fields.get("held_id"))
    stamped, rows = VIEW_STAMP_FIELD in fields, []
    fence: tuple[bytes, int] | None = None
    lines = data.splitlines(keepends=True) if _MARKER.search(data) else []
    # Text in the frontmatter can look like a fence. It opens none that the body is in.
    headed = bool(lines) and lines[0].strip(b"\xef\xbb\xbf \t\r\n") == b"---"
    body = next((number for number, raw in enumerate(lines) if number and raw.rstrip() == b"---"), None) if headed else None
    for number, raw in enumerate(lines):
        if number == body:
            fence = None
        if fence is not None:
            if _closes_fence(raw, fence):
                fence = None
        elif (opened := _opens_fence(raw)) is not None:
            fence = opened
        elif (match := _MARKER.fullmatch(raw.strip())) is not None:
            rows.append(match.group(1).decode("ascii").lower())
        elif _LOG_STAMP.fullmatch(raw.strip()) is not None:
            stamped = True
    if not (stamped or of_row or rows):
        return None
    return RecordText(stamped, collection if of_row else None, tuple(rows))


def render_markdown_log_item(
    manifest: collections.CollectionManifest,
    values: Mapping[str, Any],
    item_key: str,
    newline: str,
    audit_correlation: str | None = None,
    *,
    view_stamp: Mapping[str, str | int] | None = None,
) -> str:
    """Render one declared log block without reading or rewriting its container."""
    if newline not in {"\n", "\r\n"}:
        raise collections.CollectionError("INVALID_RECORD_SOURCE", "unsupported newline sequence")
    descriptor = manifest.storage.descriptor
    heading = descriptor.get("item_heading")
    if not isinstance(heading, Mapping):
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "item heading grammar is invalid"
        )
    grammar = _heading_grammar(heading)
    prefix, delimiter, fields, container = _child_grammar(
        descriptor.get("child_rows"), manifest.schema
    )
    parts: list[str] = []
    for heading_field in grammar.fields:
        value = values.get(heading_field.name)
        if heading_field.type == "string":
            rendered = value
        elif heading_field.type == "date":
            rendered = dt.date.fromisoformat(str(value)).strftime(heading_field.format or "")
        else:
            rendered = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).strftime(
                heading_field.format or ""
            )
        if (
            not isinstance(rendered, str)
            or not rendered
            or "\r" in rendered
            or "\n" in rendered
            or grammar.separator in rendered
        ):
            raise collections.CollectionError(
                "UNREPRESENTABLE_RECORD_VALUE", "heading value cannot render"
            )
        parts.append(rendered)
    title = grammar.separator.join(parts)
    if grammar.note is not None:
        note = values.get(grammar.note.field)
        if note is not None:
            if (
                not isinstance(note, str)
                or not note.strip()
                or "\r" in note
                or "\n" in note
                or grammar.note.open in note
                or grammar.note.close in note
            ):
                raise collections.CollectionError(
                    "UNREPRESENTABLE_RECORD_VALUE", "note cannot render"
                )
            title += f"{grammar.note.open}{note.strip()}{grammar.note.close}"
    derived = _status_values(descriptor, values.get(grammar.note.field) if grammar.note else None)
    for name, value in derived.items():
        if values.get(name) != value:
            raise collections.CollectionError(
                "INVALID_RECORD_STATUS", "derived status is inconsistent"
            )
    rows = values.get(container, [])
    if not isinstance(rows, list):
        raise collections.CollectionError(
            "UNREPRESENTABLE_RECORD_VALUE", "child rows cannot render"
        )
    rendered_rows: list[str] = []
    for row in rows:
        if not isinstance(row, Mapping) or set(row) != set(fields):
            raise collections.CollectionError(
                "UNREPRESENTABLE_RECORD_VALUE", "child row cannot render"
            )
        cells = []
        for row_field in fields:
            value = row[row_field]
            if not isinstance(value, str) or any(
                token in value for token in ("\r", "\n", delimiter)
            ):
                raise collections.CollectionError(
                    "UNREPRESENTABLE_RECORD_VALUE", "child row cannot render"
                )
            cells.append(value)
        rendered_rows.append(prefix + f" {delimiter} ".join(cells))
    marker = collections.ItemIdentity(manifest.collection_id, item_key).key
    lines = [
        "#" * grammar.level + " " + title,
        f"<!-- exomem-record-id: {marker} -->",
        *([_log_block_stamp_line(view_stamp)] if view_stamp is not None else []),
        *(
            [f"<!-- exomem-record-audit: {audit_correlation} -->"]
            if audit_correlation is not None
            else []
        ),
        *rendered_rows,
        "",
    ]
    return newline.join(lines) + newline


def render_markdown_item(
    manifest: collections.CollectionManifest,
    values: Mapping[str, Any],
    item_key: str,
    body: str = "",
    audit_correlation: str | None = None,
    *,
    resolve_relationship: Callable[[str, str], tuple[str, str] | None] | None = None,
    view_stamp: Mapping[str, str | int] | None = None,
) -> str:
    """Render a new ordinary record item from bounded structured values."""
    profile = profile_for(manifest.semantic_profile)
    frontmatter: dict[str, Any] = {
        "type": profile.item_type,
        COLLECTION_ID_FIELD: manifest.collection_id,
        profile.item_id_property: collections.ItemIdentity(manifest.collection_id, item_key).key,
        "schema_version": manifest.schema.version,
    }
    frontmatter.update(values)
    if view_stamp is not None:
        frontmatter[VIEW_STAMP_FIELD] = dict(view_stamp)
    audit_line = (
        f"# {profile.item_audit_marker}: {audit_correlation}\n" if audit_correlation else ""
    )
    text = "---\n" + vault.serialize_frontmatter(frontmatter) + "\n" + audit_line + "---\n"
    source = text + ("\n" + body if body else "")
    source = splice_record_presentation(source, manifest, values)
    return splice_item_presentation(
        source,
        manifest,
        values,
        resolve_relationship=resolve_relationship,
    )


def _presentation_payload(
    manifest: collections.CollectionManifest, values: Mapping[str, Any]
) -> dict[str, Any]:
    recipe = manifest.record_presentation
    assert recipe is not None
    selected: dict[str, Any] = {}
    for field_name, _label in (*recipe.summary, *recipe.notes, *recipe.details):
        value = values.get(field_name)
        try:
            collections._validate_field_value(field_name, value, manifest.schema.fields[field_name])
        except collections.CollectionError as error:
            raise collections.CollectionError(
                "UNRENDERABLE_RECORD_PRESENTATION",
                f"presentation parent field is invalid: {field_name}",
                {"field": field_name},
            ) from error
        selected[field_name] = value
    for table in recipe.tables:
        rows = _presentation_table_rows(manifest, values, table)
        projected: list[dict[str, Any]] = []
        for index, row in enumerate(rows):
            projected.append(_presentation_child(row, table, index))
        selected[table.field] = projected
    return {
        "version": recipe.version,
        "recipe": _presentation_recipe_identity(recipe),
        "values": selected,
    }


def _presentation_table_rows(
    manifest: collections.CollectionManifest,
    values: Mapping[str, Any],
    table: collections.RecordPresentationTable,
) -> list[Any]:
    rows = values.get(table.field)
    if rows is None and not manifest.schema.fields[table.field].required:
        return []
    if not isinstance(rows, list):
        raise collections.CollectionError(
            "UNRENDERABLE_RECORD_PRESENTATION",
            f"presentation table '{table.field}' must be an array when present",
            {"field": table.field},
        )
    return rows


def _presentation_recipe_identity(recipe: collections.RecordPresentation) -> dict[str, Any]:
    return {
        "version": recipe.version,
        "summary": list(recipe.summary),
        "tables": [
            {
                "field": table.field,
                "label": table.label,
                "columns": [
                    {
                        "field": column.field,
                        "type": column.type,
                        "label": column.label,
                        "link_kind": column.link_kind,
                    }
                    for column in table.columns
                ],
            }
            for table in recipe.tables
        ],
        "notes": list(recipe.notes),
        "details": list(recipe.details),
    }


def _presentation_child(
    row: Any, table: collections.RecordPresentationTable, index: int
) -> dict[str, Any]:
    if not isinstance(row, Mapping):
        raise collections.CollectionError(
            "UNRENDERABLE_RECORD_PRESENTATION", "presentation child is not an object"
        )
    result: dict[str, Any] = {}
    for column in table.columns:
        value = row.get(column.field)
        try:
            collections._validate_field_value(
                column.field, value, collections.FieldSpec(column.type, link_kind=column.link_kind)
            )
        except collections.CollectionError as error:
            raise collections.CollectionError(
                "UNRENDERABLE_RECORD_PRESENTATION",
                f"presentation child column is invalid at {table.field}[{index}].{column.field}",
                {
                    "table": table.field,
                    "column": column.field,
                    "child_index": index,
                },
            ) from error
        result[column.field] = value
    return result


def _presentation_block(
    manifest: collections.CollectionManifest, values: Mapping[str, Any], newline: str
) -> str:
    payload = _presentation_payload(manifest, values)
    canonical = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()
    recipe = manifest.record_presentation
    assert recipe is not None
    lines = [
        f"<!-- exomem-record-presentation:v1 digest=sha256:{digest} -->",
        "<!-- generated: canonical frontmatter remains authoritative -->",
    ]
    for field_name, label in recipe.summary:
        lines.append(
            f"- **{html.escape(label or field_name)}:** {_presentation_scalar(values.get(field_name))}"
        )
    for table in recipe.tables:
        lines.extend(["", f"### {html.escape(table.label or table.field)}"])
        labels = [html.escape(column.label or column.field) for column in table.columns]
        lines.extend(
            ["| " + " | ".join(labels) + " |", "| " + " | ".join("---" for _ in labels) + " |"]
        )
        for row in payload["values"][table.field]:
            lines.append(
                "| "
                + " | ".join(_presentation_cell(row[column.field]) for column in table.columns)
                + " |"
            )
    if recipe.notes:
        lines.extend(["", "### Notes"])
        lines.extend(
            f"- **{html.escape(label or field)}:** {_presentation_scalar(values.get(field))}"
            for field, label in recipe.notes
        )
    if recipe.details:
        lines.extend(["", "<details>", "<summary>Details</summary>", ""])
        lines.extend(
            f"- **{html.escape(label or field)}:** {_presentation_scalar(values.get(field))}"
            for field, label in recipe.details
        )
        lines.extend(["", "</details>"])
    lines.append("<!-- /exomem-record-presentation -->")
    block = newline.join(lines)
    if len(block.encode("utf-8")) > _MAX_PRESENTATION_BLOCK_BYTES:
        raise collections.CollectionError(
            "UNRENDERABLE_RECORD_PRESENTATION", "managed presentation block is too large"
        )
    return block


def _presentation_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        raise collections.CollectionError(
            "UNRENDERABLE_RECORD_PRESENTATION",
            "presentation scalar contains a nested value",
        )
    return _inert_markdown_text(str(value))


def _inert_markdown_text(value: str) -> str:
    """Preserve displayed text without emitting active Markdown or raw HTML."""
    escaped = html.escape(value, quote=False)
    translation: dict[str, str | int | None] = {
        "\\": "&#92;",
        "`": "&#96;",
        "*": "&#42;",
        "_": "&#95;",
        "[": "&#91;",
        "]": "&#93;",
        "(": "&#40;",
        ")": "&#41;",
        "#": "&#35;",
        "!": "&#33;",
        "~": "&#126;",
        "^": "&#94;",
        "$": "&#36;",
    }
    inert = escaped.translate(str.maketrans(translation))
    return inert.replace("\r\n", "<br>").replace("\n", "<br>").replace("\r", "<br>")


def _presentation_cell(value: Any) -> str:
    """Render a Markdown table cell without letting values alter the table grammar."""
    return _presentation_scalar(value).replace("|", "\\|")


def _presentation_span(source: str) -> tuple[int, int] | None:
    opens = list(_PRESENTATION_OPEN.finditer(source))
    closes = list(_PRESENTATION_CLOSE.finditer(source))
    if not opens and not closes:
        return None
    if len(opens) != 1 or len(closes) != 1 or opens[0].start() >= closes[0].start():
        raise collections.CollectionError(
            "MALFORMED_RECORD_PRESENTATION", "managed presentation markers are ambiguous"
        )
    start, end = opens[0].start(), closes[0].end()
    if end - start > _MAX_PRESENTATION_BLOCK_BYTES:
        raise collections.CollectionError(
            "MALFORMED_RECORD_PRESENTATION", "managed presentation block is too large"
        )
    return start, end


def splice_record_presentation(
    source: str, manifest: collections.CollectionManifest, values: Mapping[str, Any]
) -> str:
    """Replace only an exact managed span, preserving every other source character."""
    if manifest.record_presentation is None:
        return source
    newline = "\r\n" if "\r\n" in source else "\n"
    block = _presentation_block(manifest, values, newline)
    span = _presentation_span(source)
    if span is not None:
        return source[: span[0]] + block + source[span[1] :]
    # New items gain the derived block before authored prose; the prose suffix is
    # spliced verbatim rather than normalized or parsed.
    bom = "\ufeff" if source.startswith("\ufeff") else ""
    text = source[len(bom) :]
    opening = re.match(r"\A---\r?\n", text)
    closing = re.search(r"(?m)^---\r?$", text[opening.end() :] if opening else "")
    if opening is None or closing is None:
        raise collections.CollectionError("INVALID_RECORD_ITEM", "item frontmatter is invalid")
    close_end = opening.end() + closing.end()
    return bom + text[:close_end] + newline + block + text[close_end:]


def remove_record_presentation(source: str) -> str:
    """Remove one valid legacy managed block and preserve every other byte."""
    span = _presentation_span(source)
    if span is None:
        return source
    return source[: span[0]] + source[span[1] :]


def splice_item_presentation(
    source: str,
    manifest: collections.CollectionManifest,
    values: Mapping[str, Any],
    *,
    resolve_relationship: Callable[[str, str], tuple[str, str] | None] | None = None,
) -> str:
    """Replace one shared managed block while preserving all unowned source bytes."""
    if manifest.item_presentation is None:
        return source
    newline = "\r\n" if "\r\n" in source else "\n"
    block = _item_presentation_block(
        manifest,
        values,
        newline,
        resolve_relationship=resolve_relationship,
    )
    span = _item_presentation_span(source)
    if span is not None:
        return source[: span[0]] + block + source[span[1] :]

    bom = "\ufeff" if source.startswith("\ufeff") else ""
    text = source[len(bom) :]
    opening = re.match(r"\A---\r?\n", text)
    closing = re.search(r"(?m)^---\r?$", text[opening.end() :] if opening else "")
    if opening is not None and closing is not None:
        close_end = opening.end() + closing.end()
        return bom + text[:close_end] + newline + block + text[close_end:]
    separator = "" if not source or source.endswith(("\n", "\r")) else newline
    return source + separator + block


def remove_item_presentation(source: str) -> str:
    """Remove one valid shared managed block and no authored bytes."""
    span = _item_presentation_span(source)
    if span is None:
        return source
    return source[: span[0]] + source[span[1] :]


def _item_presentation_span(source: str) -> tuple[int, int] | None:
    opens = list(_ITEM_PRESENTATION_OPEN.finditer(source))
    closes = list(_ITEM_PRESENTATION_CLOSE.finditer(source))
    if not opens and not closes:
        return None
    if len(opens) != 1 or len(closes) != 1 or opens[0].start() >= closes[0].start():
        raise collections.CollectionError(
            "MALFORMED_ITEM_PRESENTATION", "managed item presentation markers are ambiguous"
        )
    start, end = opens[0].start(), closes[0].end()
    if end - start > _MAX_PRESENTATION_BLOCK_BYTES:
        raise collections.CollectionError(
            "MALFORMED_ITEM_PRESENTATION", "managed item presentation block is too large"
        )
    return start, end


def _item_presentation_block(
    manifest: collections.CollectionManifest,
    values: Mapping[str, Any],
    newline: str,
    *,
    resolve_relationship: Callable[[str, str], tuple[str, str] | None] | None,
) -> str:
    recipe = manifest.item_presentation
    assert recipe is not None
    recipe_digest, item_digest, selected = _item_presentation_digests(manifest, values)
    lines = [
        (
            "<!-- exomem-item-presentation:v1 "
            f"recipe=sha256:{recipe_digest} item=sha256:{item_digest} -->"
        ),
        f"# {_item_presentation_title(manifest, selected)}",
        "",
        "<!-- generated: canonical frontmatter remains authoritative -->",
    ]
    for descriptor in recipe.summary:
        lines.append(
            f"- **{_item_presentation_label(descriptor)}:** "
            f"{_presentation_scalar(selected[descriptor.field])}"
        )
    for descriptor in recipe.long_text:
        value = selected[descriptor.field]
        if value is None:
            continue
        lines.extend(
            [
                "",
                f"### {_item_presentation_label(descriptor)}",
                "",
                _presentation_scalar(value),
            ]
        )
    if recipe.relationships:
        rendered_relationships: list[str] = []
        for descriptor in recipe.relationships:
            value = selected[descriptor.field]
            if value is None:
                continue
            spec = manifest.schema.fields[descriptor.field]
            kind = spec.link_kind or "memory"
            label = _item_presentation_label(descriptor)
            if not is_vault_link_kind(kind):
                rendered_relationships.append(f"- **{label}:** {_presentation_scalar(value)}")
                continue
            resolved = resolve_relationship(kind, str(value)) if resolve_relationship else None
            if resolved is None:
                raise collections.CollectionError(
                    "UNRENDERABLE_ITEM_PRESENTATION",
                    "a selected relationship cannot be rendered",
                    {"field": descriptor.field, "kind": "relationship"},
                )
            path, target_label = resolved
            if path.endswith(".md"):
                path = path[:-3]
            safe_path = path.replace("[", "%5B").replace("]", "%5D").replace("|", "%7C")
            safe_label = (
                html.escape(target_label, quote=False)
                .replace("[", "&#91;")
                .replace("]", "&#93;")
                .replace("|", "&#124;")
            )
            rendered_relationships.append(f"- **{label}:** [[{safe_path}|{safe_label}]]")
        if rendered_relationships:
            lines.extend(["", "### Related", "", *rendered_relationships])
    lines.append("<!-- /exomem-item-presentation:v1 -->")
    block = newline.join(lines)
    if len(block.encode("utf-8")) > _MAX_PRESENTATION_BLOCK_BYTES:
        raise collections.CollectionError(
            "UNRENDERABLE_ITEM_PRESENTATION", "managed item presentation block is too large"
        )
    return block


def _item_presentation_digests(
    manifest: collections.CollectionManifest,
    values: Mapping[str, Any],
) -> tuple[str, str, dict[str, Any]]:
    recipe = manifest.item_presentation
    assert recipe is not None
    recipe_payload = {
        "version": recipe.version,
        "title": (recipe.title.field, recipe.title.label),
        "summary": [(item.field, item.label) for item in recipe.summary],
        "long_text": [(item.field, item.label) for item in recipe.long_text],
        "relationships": [(item.field, item.label) for item in recipe.relationships],
    }
    selected_fields = (
        recipe.title,
        *recipe.summary,
        *recipe.long_text,
        *recipe.relationships,
    )
    selected: dict[str, Any] = {}
    for descriptor in selected_fields:
        value = values.get(descriptor.field)
        try:
            collections._validate_field_value(
                descriptor.field, value, manifest.schema.fields[descriptor.field]
            )
        except collections.CollectionError as error:
            raise collections.CollectionError(
                "UNRENDERABLE_ITEM_PRESENTATION",
                "a selected canonical presentation field is invalid",
            ) from error
        selected[descriptor.field] = value
    recipe_digest = hashlib.sha256(
        json.dumps(
            recipe_payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    item_digest = hashlib.sha256(
        json.dumps(
            selected,
            default=str,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    return recipe_digest, item_digest, selected


def _item_presentation_label(descriptor: collections.ItemPresentationField) -> str:
    value = descriptor.label or descriptor.field.replace("_", " ").replace("-", " ").title()
    return html.escape(value, quote=False)


def _item_presentation_title(manifest, values):
    return _presentation_scalar(values.get(manifest.item_presentation.title.field))


def item_display_title(manifest, values, body, path):
    """Read the title of a canonical item without following its relationships."""
    if manifest.item_presentation is not None:
        body = f"# {_item_presentation_title(manifest, values)}\n" + body
    return vault.resolve_display_title(dict(values), body, path)


def presentation_relationship_resolver(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    snapshot: AdapterSnapshot | None,
    *,
    authorize_path: Callable[[str], bool] | None = None,
    item_paths: Mapping[str, str] | None = None,
    lookup_item: Callable[[str], tuple[str, Mapping[str, Any], str] | None] | None = None,
    lookup_path: Callable[[str], tuple[bool, str | None]] | None = None,
    observe_read: Callable[[vault.PathGuard], None] | None = None,
    wikilink_resolver: Callable[[], vault.WikilinkResolver] | None = None,
    targeted_namespace_contains: Callable[[str], bool] | None = None,
    resolve_identifier: Callable[[str], str] | None = None,
) -> Callable[[str, str], tuple[str, str] | None] | None:
    """Resolve selected canonical relationships without disclosing withheld targets.

    ``resolve_identifier`` turns a relationship value into a vault path or link target, as
    `memory_refs.resolve_identifier_read_only` does by default.
    """
    recipe = manifest.item_presentation
    if recipe is None or not recipe.relationships:
        return None
    root = Path(vault_root)
    if resolve_identifier is None:
        resolve_identifier = partial(memory_refs.resolve_identifier_read_only, root)
    if lookup_path is None or wikilink_resolver is None:
        from .collection_store import preview

    if lookup_path is None:
        lookup_path = partial(preview.presentation_label, root)
    if wikilink_resolver is None:
        wikilink_resolver = partial(preview.presentation_wikilinks, root)
    records = snapshot.records if snapshot is not None else ()
    resolved_item_paths = (
        {
            record.identity.key: record.source.path
            for record in records
            if not record.ambiguous
        }
        if item_paths is None
        else dict(item_paths)
    )
    wikilinks = None
    current_item_paths = {
        record.identity.key: record.source.path
        for record in records
        if not record.ambiguous
    }

    def get_wikilinks():
        nonlocal wikilinks
        if wikilinks is None:
            wikilinks = wikilink_resolver()
        return wikilinks

    def resolve(kind: str, raw: str) -> tuple[str, str] | None:
        relative: str | None = None
        readable_relative: str | None = None
        parsed = (
            collections.parse_plan_ref(raw)
            if kind == "plan"
            else collections.parse_record_ref(raw)
            if kind == "record"
            else None
        )
        if parsed is not None and parsed[0] == manifest.collection_id:
            if lookup_item is not None:
                target = lookup_item(parsed[1])
                if target is None:
                    return None
                relative, values, body = target
                if authorize_path is not None and not authorize_path(relative):
                    return None
                return relative, item_display_title(manifest, values, body, relative)
            relative = resolved_item_paths.get(parsed[1])
            readable_relative = current_item_paths.get(parsed[1])
        if relative is None:
            try:
                link_target = resolve_identifier(raw)
                # The reader's filter runs before candidates are counted, so a page it may not
                # see never makes a name ambiguous or takes a path another page left. Counting
                # releases nothing, so it records no receipt; the target's own check below does.
                with egress.decide_without_receipt(root):
                    canonical, _warning = vault.normalize_wikilink(
                        link_target,
                        root,
                        resolver_factory=get_wikilinks,
                        targeted_namespace_contains=targeted_namespace_contains,
                        visible=authorize_path,
                        strict=True,
                    )
                relative = canonical.split("#", 1)[0] + ".md"
            except (memory_refs.ReferenceError, vault.WikilinkError):
                return None
        try:
            _path, source_relative = vault.resolve_under_vault(
                root,
                readable_relative or relative,
            )
            if authorize_path is not None and not authorize_path(source_relative):
                return None
            handled, label = lookup_path(source_relative)
            if handled:
                return (relative, label) if label is not None else None
            data, guard = vault.read_bounded_guarded_bytes(
                root, source_relative, limit=_MAX_ITEM_BYTES
            )
            if observe_read is not None:
                observe_read(guard)
            text = data.decode("utf-8")
            frontmatter, body, _frontmatter_text = vault.parse_frontmatter(text)
            label = vault.resolve_display_title(frontmatter, body, source_relative)
        except (
            UnicodeDecodeError,
            vault.FrontmatterError,
            vault.PathGuardError,
            vault.VaultPathError,
        ):
            return None
        return relative, label

    return resolve


def _span_terminator(yaml_text: str, span: tuple[int, int]) -> str:
    r"""The line ending a compose span already swallowed, or "" if it swallowed none.

    Block-style nodes -- a literal or folded scalar, a nested mapping, a block
    sequence -- end their span *after* their own trailing newline. Plain, flow
    and quoted scalars stop at the last content byte. Every splice decision
    below turns on that difference, and it has to be read off the span itself:
    a single CRLF anywhere in the document used to make the answer
    `"\r\n"` for the whole file, so an LF-terminated span looked as though
    it had swallowed nothing and its line ending was never restored.
    """
    text = yaml_text[span[0] : span[1]]
    if text.endswith("\r\n"):
        return "\r\n"
    if text.endswith("\n"):
        return "\n"
    return ""


def _line_terminator(text: str, index: int) -> str:
    r"""The line ending that terminates the line holding `index`.

    Searches for the LF that both conventions end with, so a `"\r\n"` document
    with one LF-terminated line -- or the reverse -- is read as it actually is
    rather than as its majority. Returns "" when nothing terminates the line.
    """
    stop = text.find("\n", index)
    if stop == -1:
        return ""
    return "\r\n" if stop and text[stop - 1] == "\r" else "\n"


class FrontmatterSpliceError(ValueError):
    """A frontmatter block that a span splice cannot patch exactly."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(f"{code}: {reason}")
        self.code = code
        self.reason = reason


def _final_line_ending(yaml_text: str, newline: str) -> str:
    """The ending a field appended after the final frontmatter line takes.

    Falling back to the document newline only matters for a frontmatter block
    that is not newline-terminated at all.
    """
    return _span_terminator(yaml_text, (0, len(yaml_text))) or newline


def _line_end(yaml_text: str, at: int) -> int:
    """`at` when it starts a line, else the start of the line after the one holding `at`."""
    if not at or yaml_text[at - 1] == "\n":
        return at
    stop = yaml_text.find("\n", at)
    return len(yaml_text) if stop == -1 else stop + 1


def _value_end(yaml_text: str, node: Any) -> int:
    """Where a value's own bytes end.

    The parser ends a block collection where the next token starts, past any comment and blank
    line that follow it, and a literal or folded scalar past the blank lines that follow it. A
    block collection ends instead with its last item, taking that line's break only when no
    comment follows the item on it. A block scalar ends with its last line that holds text.
    Every comment and blank line after a value then stays outside its span.
    """
    if (
        isinstance(node, (vault.yaml.nodes.SequenceNode, vault.yaml.nodes.MappingNode))
        and not node.flow_style
        and node.value
    ):
        last = node.value[-1]
        end = _value_end(yaml_text, last[1] if isinstance(last, tuple) else last)
        stop = _line_end(yaml_text, end)
        return stop if not yaml_text[end:stop].strip() else end
    end = node.end_mark.index
    if isinstance(node, vault.yaml.nodes.ScalarNode) and node.style in ("|", ">"):
        # A blank line after the text is a separator, not the value's bytes, even when a keep
        # chomping indicator reads it into the value: a field rewritten at this span keeps it.
        return min(end, _line_end(yaml_text, len(yaml_text[:end].rstrip())))
    return end


def frontmatter_entry_spans(yaml_text: str) -> dict[str, tuple[int, int]]:
    """Each top-level key of a frontmatter block, mapped to the span of its own bytes.

    A span runs from the key's first byte to its value's end (`_value_end`), so a comment or
    blank line after a value stays outside every span. A block-style value's span covers its
    own line ending unless a comment follows its last item on that line. A plain, flow or
    quoted scalar's span stops at its last byte.
    """
    try:
        document = bounded_yaml.compose(yaml_text)
    except vault.yaml.YAMLError as error:
        raise FrontmatterSpliceError("INVALID_FRONTMATTER", "frontmatter is invalid") from error
    if document is None:
        return {}  # an empty block, or one of comments only, holds no field (`parse_frontmatter`)
    if not isinstance(document, vault.yaml.nodes.MappingNode):
        raise FrontmatterSpliceError("INVALID_FRONTMATTER", "frontmatter is invalid")
    spans: dict[str, tuple[int, int]] = {}
    for key_node, value_node in document.value:
        if not isinstance(key_node, vault.yaml.nodes.ScalarNode):
            raise FrontmatterSpliceError("INVALID_FRONTMATTER", "frontmatter is invalid")
        if key_node.value in spans:
            raise FrontmatterSpliceError(
                "DUPLICATE_FRONTMATTER_KEY", "frontmatter key is duplicated"
            )
        spans[key_node.value] = (key_node.start_mark.index, _value_end(yaml_text, value_node))
    return spans


def frontmatter_string_spans(yaml_text: str) -> dict[tuple[str | int, ...], tuple[str, int, int]]:
    """The locators, values and exact spans of the block's string scalars."""
    document = bounded_yaml.compose(yaml_text, Loader=vault.yaml.SafeLoader)
    spans: dict[tuple[str | int, ...], tuple[str, int, int]] = {}
    seen: set[int] = set()

    def scan(node: vault.yaml.nodes.Node, locator: tuple[str | int, ...]) -> None:
        # An alias has its target's marks. A single-location edit must never patch the target instead.
        if id(node) in seen:
            raise FrontmatterSpliceError("INVALID_FRONTMATTER", "frontmatter pointer uses a YAML alias")
        seen.add(id(node))
        if isinstance(node, vault.yaml.nodes.MappingNode):
            for key, value in node.value:
                if isinstance(key, vault.yaml.nodes.ScalarNode):
                    scan(value, (*locator, key.value))
        elif isinstance(node, vault.yaml.nodes.SequenceNode):
            for index, value in enumerate(node.value):
                scan(value, (*locator, index))
        elif isinstance(node, vault.yaml.nodes.ScalarNode) and node.tag == "tag:yaml.org,2002:str":
            spans[locator] = (node.value, node.start_mark.index, node.end_mark.index)

    if document is not None:
        scan(document, ())
    return spans


def splice_frontmatter_fields(
    yaml_text: str,
    changes: Mapping[str, Any],
    *,
    delete_fields: tuple[str, ...] = (),
    newline: str = "\n",
) -> str:
    """Patch top-level fields at the spans the YAML parser reports for them.

    `yaml_text` is the block between the fences, its last line terminated.
    Every byte outside a changed field's span is kept, existing keys keep their
    order, and new keys are appended in `changes` order. A result that does not
    hold exactly the requested field set is refused.
    """
    spans = frontmatter_entry_spans(yaml_text)
    # Everything appended below lands after the final frontmatter line, so it
    # takes that line's ending.
    trailing = _final_line_ending(yaml_text, newline)
    replacements: list[tuple[int, int, str]] = []
    appended: list[str] = []
    for name in delete_fields:
        span = spans.get(name)
        if span is None:
            continue
        if _span_terminator(yaml_text, span):
            # The span already covers this field's own line ending. Searching
            # forward from here lands on the *next* field's terminator, and the
            # deletion range then swallows that field whole -- valid YAML with a
            # governed key silently gone, which no parse-level guard can see.
            replacements.append((span[0], span[1], ""))
            continue
        # A plain, flow or quoted scalar stops at its last content byte, so the
        # line ending after it is still ours to remove. Search for the LF both
        # conventions end with rather than for the document's majority newline.
        stop = yaml_text.find("\n", span[1])
        replacements.append((span[0], len(yaml_text) if stop == -1 else stop + 1, ""))
    for name, value in changes.items():
        span = spans.get(name)
        # Render with the line ending in force where this field actually lives,
        # not the document's majority: one CRLF anywhere used to decide it for
        # every line, which is what left a mixed-ending page unwritable.
        local = (
            newline
            if span is None
            else (
                _span_terminator(yaml_text, span) or _line_terminator(yaml_text, span[1]) or newline
            )
        )
        rendered = vault.serialize_frontmatter({name: value}).replace("\n", local)
        if span is None:
            appended.append(rendered + trailing)
        else:
            # Block-style original values (dict/list-with-nested-items, or a
            # literal/folded scalar) end their compose span *after* their own
            # trailing newline -- unlike flow-style and plain scalars, whose
            # span stops at the last content byte. `serialize_frontmatter`
            # never emits a trailing newline of its own (it rstrip()s block
            # dumps for the end-of-document caller), so replacing a
            # newline-swallowing span with `rendered` as-is would glue this
            # field directly onto whatever splices in immediately after it --
            # another key's span replacement, an appended new field, or the
            # closing `---` fence. Reproduce that swallowed newline so the
            # splice always lands on its own line.
            consumed = _span_terminator(yaml_text, span)
            if consumed and not rendered.endswith(consumed):
                rendered += consumed
            replacements.append((*span, rendered))
    if appended:
        # New fields share one insertion offset. Group them so tuple sorting
        # cannot use their rendered YAML as a tie-breaker and reorder them.
        replacements.append((len(yaml_text), len(yaml_text), "".join(appended)))
    updated_yaml = yaml_text
    for start, end, rendered in sorted(replacements, reverse=True):
        updated_yaml = updated_yaml[:start] + rendered + updated_yaml[end:]
    # Field-set fidelity, checked before the parse guard below because the
    # failure this closes leaves *valid* YAML: a deletion range that ran past
    # its own field takes the next one with it, and nothing downstream can tell
    # a key that was never asked for from a key that was silently dropped.
    expected_keys = [name for name in spans if name not in set(delete_fields)]
    expected_keys += [name for name in changes if name not in spans]
    try:
        spliced = bounded_yaml.compose(updated_yaml)
    except vault.yaml.YAMLError as error:
        raise FrontmatterSpliceError(
            "INVALID_FRONTMATTER", "spliced frontmatter is not valid YAML"
        ) from error
    if spliced is None:
        observed: list[str] = []
    elif isinstance(spliced, vault.yaml.nodes.MappingNode):
        observed = [node.value for node, _value in spliced.value]
    else:
        raise FrontmatterSpliceError(
            "INVALID_FRONTMATTER", "spliced frontmatter is not a mapping"
        )
    if observed != expected_keys:
        raise FrontmatterSpliceError(
            "INVALID_FRONTMATTER",
            "spliced frontmatter did not preserve the requested field set",
        )
    return updated_yaml


def splice_markdown_frontmatter(
    text: str, changes: Mapping[str, Any], *, delete_fields: tuple[str, ...] = ()
) -> str:
    """Patch top-level frontmatter fields of a page and keep every other byte.

    The block is the one `vault.parse_frontmatter` reads, so the body after the
    closing fence is never inside the splice.
    """
    match = vault._FM_PATTERN.match(text)
    if match is None:
        raise FrontmatterSpliceError("NO_FRONTMATTER", "the page has no frontmatter block")
    start = match.start(1)
    # The splice reads the block with its final line terminated. An empty block has no
    # line break before its closing fence, so its slice is empty and new fields open it.
    end = match.end(1) + len(vault.frontmatter_line_break(text, match))
    patched = splice_frontmatter_fields(
        text[start:end],
        changes,
        delete_fields=delete_fields,
        newline=vault.document_newline(text),
    )
    return text[:start] + patched + text[end:]


def _block_sequence(text: str, key: str) -> tuple[int, int, str, Any, Any] | None:
    """The frontmatter block's offsets and text, its parsed fields and the node at `key`, when
    `key` holds a non-empty block sequence; None otherwise."""
    match = vault._FM_PATTERN.match(text)
    if match is None:
        raise FrontmatterSpliceError("NO_FRONTMATTER", "the page has no frontmatter block")
    start = match.start(1)
    end = match.end(1) + len(vault.frontmatter_line_break(text, match))
    yaml_text = text[start:end]
    try:
        document = bounded_yaml.compose(yaml_text)
        fields = bounded_yaml.safe_load(yaml_text)
    except vault.yaml.YAMLError as error:
        raise FrontmatterSpliceError("INVALID_FRONTMATTER", "frontmatter is invalid") from error
    if not isinstance(document, vault.yaml.nodes.MappingNode):
        return None
    node = next((value for name, value in document.value if name.value == key), None)
    if not (
        isinstance(node, vault.yaml.nodes.SequenceNode) and not node.flow_style and node.value
    ):
        return None
    return start, end, yaml_text, fields, node


def _reparsed(yaml_text: str, expected: Any, key: str) -> None:
    try:
        parsed = bounded_yaml.safe_load(yaml_text)
    except vault.yaml.YAMLError as error:
        raise FrontmatterSpliceError(
            "INVALID_FRONTMATTER", "spliced frontmatter is not valid YAML"
        ) from error
    if parsed != expected:
        raise FrontmatterSpliceError(
            "INVALID_FRONTMATTER", f"the change to `{key}` did not leave exactly the asked items"
        )


def append_markdown_sequence_item(text: str, key: str, item: Any) -> str | None:
    """`text` with `item` appended to the block sequence at top-level `key`, every other byte kept.

    The new item lands after the sequence's last item's line, at its items' indent, so the bytes
    before it stay a prefix of the new value. None when `key` holds no non-empty block sequence:
    the caller then splices the whole value.
    """
    found = _block_sequence(text, key)
    if found is None:
        return None
    start, end, yaml_text, before, node = found
    # The new item starts the line after the last item's, past any comment that ends that line.
    at = _line_end(yaml_text, _value_end(yaml_text, node))
    newline = _span_terminator(yaml_text, (0, at)) or vault.document_newline(text)
    indent = " " * node.start_mark.column
    # The serializer renders `key:` and then the one item at column 0.
    lines = vault.serialize_frontmatter({key: [item]}).split("\n")[1:]
    rendered = "".join(indent + line + newline for line in lines)
    patched = yaml_text[:at] + rendered + yaml_text[at:]
    _reparsed(patched, {**before, key: [*before[key], item]}, key)
    return text[:start] + patched + text[end:]


def remove_last_markdown_sequence_item(text: str, key: str) -> str | None:
    """`text` without the last item of the block sequence at top-level `key`, every other byte
    kept: the reverse of `append_markdown_sequence_item`.

    None when `key` holds fewer than two block items or its last item does not start its own
    line; the caller then splices the whole value.
    """
    found = _block_sequence(text, key)
    if found is None or len(found[4].value) < 2:
        return None
    start, end, yaml_text, before, node = found
    first = yaml_text.rfind("\n", 0, node.value[-1].start_mark.index) + 1
    if not yaml_text[first : node.value[-1].start_mark.index].lstrip().startswith("-"):
        return None
    patched = yaml_text[:first] + yaml_text[_line_end(yaml_text, _value_end(yaml_text, node)) :]
    _reparsed(patched, {**before, key: before[key][:-1]}, key)
    return text[:start] + patched + text[end:]


def render_markdown_item_update(
    source: str,
    changes: Mapping[str, Any],
    audit_correlation: str | None = None,
    *,
    semantic_profile: str = "records",
    delete_fields: tuple[str, ...] = (),
    body: str | None = None,
) -> str:
    """Splice YAML nodes, preserving source key order and appending new keys in changes order."""
    bom = "\ufeff" if source.startswith("\ufeff") else ""
    text = source[len(bom) :]
    newline = "\r\n" if "\r\n" in text else "\n"
    opening = re.match(r"\A---\r?\n", text)
    if opening is None:
        raise collections.CollectionError("INVALID_RECORD_ITEM", "item frontmatter is invalid")
    closing = re.search(r"(?m)^---\r?$", text[opening.end() :])
    if closing is None:
        raise collections.CollectionError("INVALID_RECORD_ITEM", "item frontmatter is invalid")
    close_start = opening.end() + closing.start()
    yaml_text = text[opening.end() : close_start]
    try:
        updated_yaml = splice_frontmatter_fields(
            yaml_text, changes, delete_fields=delete_fields, newline=newline
        )
    except FrontmatterSpliceError as error:
        code = (
            error.code if error.code == "DUPLICATE_FRONTMATTER_KEY" else "INVALID_RECORD_ITEM"
        )
        raise collections.CollectionError(code, f"item {error.reason}") from error
    trailing = _final_line_ending(yaml_text, newline)
    profile = profile_for(semantic_profile)
    marker = re.escape(profile.item_audit_marker)
    updated_yaml = re.sub(rf"(?m)^# {marker}: [0-9a-f]{{24}}\r?\n?", "", updated_yaml)
    audit_line = (
        f"# {profile.item_audit_marker}: {audit_correlation}{trailing}" if audit_correlation else ""
    )
    close_end = close_start + len(closing.group(0))
    # `^---\r?$` matches *before* the LF, so a CRLF fence leaves its CR inside
    # `closing.group(0)` and only the LF after `close_end`. Prefixing a replaced
    # body with the document newline therefore wrote `---\r\r\n` on a CRLF page
    # -- a fence line the self-check below then refused, which is the same
    # unwritable-page failure by a different route. Keep the source's own
    # terminator instead.
    fence_end = text.find("\n", close_end)
    fence_terminator = newline if fence_end == -1 else text[close_end : fence_end + 1]
    suffix = text[close_end:] if body is None else fence_terminator + body
    rebuilt = (
        text[: opening.end()] + updated_yaml + audit_line + text[close_start:close_end] + suffix
    )
    # Post-write self-check: a splice bug that glues a field into whatever
    # follows it must fail loudly here, not persist an unreadable page for a
    # later reader to trip over. Re-parse against the same BOM-free `text`
    # this function has spliced throughout (parse_frontmatter does not strip
    # a BOM itself -- it would misreport a BOM-carrying, otherwise-valid
    # result as having no frontmatter at all).
    try:
        _self_check_fm, _self_check_body, self_check_marker = vault.parse_frontmatter(
            rebuilt, strict=True
        )
    except vault.FrontmatterError as error:
        raise collections.CollectionError(
            "INVALID_RECORD_ITEM", "spliced item frontmatter failed the post-write self-check"
        ) from error
    if self_check_marker is None:
        raise collections.CollectionError(
            "INVALID_RECORD_ITEM", "spliced item frontmatter failed the post-write self-check"
        )
    return bom + rebuilt


def _yaml_head_scalar(transition_id: str) -> str:
    """Render an audit head so YAML reads it back as the string it is.

    The head is 24 characters of `uuid4().hex`, so about one draw in 79,000
    contains no letter at all. Written bare, YAML types
    `head: 123456789012345678901234` as an integer, and the reader -- which
    requires a str -- rejects the manifest with INVALID_COLLECTION_AUDIT. The
    collection is unreadable from then on. It surfaced as a single product-E2E
    failure on main that passed on a rerun of the identical tree, because the
    rerun drew a different id (#549).

    Quoting only the ids that need it keeps the renderer's style contract: a
    manifest is user-visible, its existing spelling and trailing comments are
    preserved elsewhere in this function, and quoting all of them would rewrite
    every manifest in the vault on its next mutation to fix one in 79,000.

    Asking the parser is the check, rather than reasoning about which literals
    YAML claims. That reasoning is what produced the bug.
    """
    try:
        if bounded_yaml.safe_load(f"v: {transition_id}")["v"] == transition_id:
            return transition_id
    except (vault.yaml.YAMLError, KeyError, TypeError):
        pass
    return f"'{transition_id}'"


def render_manifest_audit_head(
    source: str,
    transition_id: str,
    *,
    semantic_profile: str = "records",
    reader_version: int | None = None,
) -> str:
    """Replace only the ordinary manifest audit state while retaining all other bytes."""
    if not re.fullmatch(r"[0-9a-f]{24}", transition_id):
        raise collections.CollectionError("INVALID_RECORD_AUDIT", "audit transition is invalid")
    bom = "\ufeff" if source.startswith("\ufeff") else ""
    text = source[len(bom) :]
    opening = re.match(r"\A---\r?\n", text)
    if opening is None:
        raise collections.CollectionError(
            "INVALID_COLLECTION_MANIFEST", "manifest requires frontmatter"
        )
    closing = re.search(r"(?m)^---\r?$", text[opening.end() :])
    if closing is None:
        raise collections.CollectionError(
            "INVALID_COLLECTION_MANIFEST", "manifest requires frontmatter"
        )
    newline = "\r\n" if "\r\n" in text else "\n"
    start = opening.end()
    end = start + closing.start()
    frontmatter = text[start:end]
    profile = profile_for(semantic_profile)
    audit_node = collections._validate_audit_source(text, profile.manifest_audit_property)
    try:
        parsed, _body, marker = vault.parse_frontmatter(bom + text, strict=True)
        document = bounded_yaml.compose(frontmatter)
    except (vault.FrontmatterError, vault.yaml.YAMLError) as error:
        raise collections.CollectionError(
            "INVALID_COLLECTION_MANIFEST", "manifest requires valid frontmatter"
        ) from error
    if marker is None or not isinstance(document, vault.yaml.nodes.MappingNode):
        raise collections.CollectionError(
            "INVALID_COLLECTION_MANIFEST", "manifest requires frontmatter"
        )
    for key_node, _value_node in document.value:
        if not isinstance(key_node, vault.yaml.nodes.ScalarNode):
            raise collections.CollectionError(
                "INVALID_COLLECTION_MANIFEST", "manifest keys are invalid"
            )
    collections._audit_head(parsed, profile.manifest_audit_property)
    if reader_version is not None and (
        type(reader_version) is not int or reader_version not in {1, 2}
    ):
        raise collections.CollectionError("INVALID_RECORD_AUDIT", "audit reader version is invalid")
    if audit_node is None:
        frontmatter += (
            f"{profile.manifest_audit_property}: "
            f"{{version: {reader_version or 1}, head: {_yaml_head_scalar(transition_id)}}}{newline}"
        )
    else:
        values = {
            key_node.value: value_node
            for key_node, value_node in audit_node.value
            if isinstance(key_node, vault.yaml.nodes.ScalarNode)
        }
        head = values.get("head")
        version = values.get("version")
        if head is None or version is None:
            raise collections.CollectionError(
                "INVALID_RECORD_AUDIT", "record audit head is invalid"
            )
        # The marks span any quotes the existing scalar had, so the
        # replacement has to supply its own.
        replacements = [
            (head.start_mark.index, head.end_mark.index, _yaml_head_scalar(transition_id))
        ]
        if reader_version is not None:
            replacements.append(
                (version.start_mark.index, version.end_mark.index, str(reader_version))
            )
        for start_index, end_index, replacement in sorted(replacements, reverse=True):
            frontmatter = frontmatter[:start_index] + replacement + frontmatter[end_index:]
    return bom + text[:start] + frontmatter + text[end:]


@dataclass(frozen=True, slots=True)
class RecordQueryResult:
    collection_id: str
    snapshot: str
    rows: list[dict[str, Any]]
    returned: int
    total_matched: int
    truncated: bool
    continuation: str | None
    derived: bool
    rendered: str
    aggregate: Any = None
    query: Mapping[str, Any] = field(default_factory=dict)
    source_versions: tuple[collections.SourceVersion, ...] = ()
    columns: tuple[str, ...] = ()
    view: Mapping[str, Any] | None = None
    # The returned link fields whose memory references and bare titles were left out unchecked,
    # because no published link index could be borrowed for this query.
    unresolved_links: tuple[str, ...] = ()
    # The saved link values that the reply shows as text because they name no page the reader can open,
    # sorted; only a reader that nothing could be withheld from gets such a value back.
    links_without_page: tuple[str, ...] = ()
    # What the reply's returned names (a column, or an aggregate's output) measure, from the declaring fields:
    # `units` maps a name to its unit's symbol, `unresolved_units` to a declared unit key the vocabulary lost.
    units: Mapping[str, str] = field(default_factory=dict)
    unresolved_units: Mapping[str, str] = field(default_factory=dict)
    # Set only on a flat structured MCP page: its query fingerprint, projection and fragment progress.
    page: record_page.PageInfo | None = None


@dataclass(frozen=True, slots=True)
class CollectionInspection:
    """Read-only adapter evidence, including bounded parse diagnostics."""

    collection_id: str
    snapshot: str | None
    source_versions: tuple[collections.SourceVersion, ...]
    source_hashes: Mapping[str, str]
    diagnostics: tuple[collections.CollectionDiagnostic, ...]
    record_count: int = 0
    presentation: tuple[dict[str, Any], ...] = ()
    #: `None` when no item pass ran, so an unreadable collection never reports an
    #: empty vocabulary as if it had been swept.
    observed_values: Mapping[str, dict[str, Any]] | None = None


def inspect_collection(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    *,
    authorize_path: Callable[[str], bool] | None = None,
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    snapshot: AdapterSnapshot | None = None,
    by_view: Callable[[list[Any]], list[Any]] | None = None,
) -> CollectionInspection:
    """Inspect one authorized canonical representation without repairing it.

    The adapter is deliberately read once.  On parse failure the manifest version
    remains reportable, while the typed diagnostic preserves the canonical error.
    A caller that already holds a snapshot read through the same authorizer passes it
    as `snapshot`, so one inspection never reads the collection twice. `by_view` is the
    reading of a restricted caller (`egress.stored_values_by_view`) for the values it counts.
    """
    adapter = load_adapter(
        vault_root, manifest, authorize_path=authorize_path, project_values=project_values
    )
    try:
        parsed = snapshot if snapshot is not None else adapter.read()
    except collections.CollectionError as error:
        versions = (manifest.manifest_version,)
        return CollectionInspection(
            collection_id=manifest.collection_id,
            snapshot=None,
            source_versions=versions,
            source_hashes={version.path: version.hash for version in versions},
            diagnostics=(collections.CollectionDiagnostic(error.code, error.reason),),
        )
    fields = inspection_fields(manifest)
    contributions = tuple(
        inspection_contribution(manifest, record, fields) for record in parsed.records
    )
    presentation = _inspect_presentation(
        vault_root,
        manifest,
        parsed,
        contributions=contributions,
        authorize_path=authorize_path,
    )
    diagnostics = inspection_diagnostics(manifest, parsed.data_snapshot, parsed.diagnostics)
    return CollectionInspection(
        collection_id=manifest.collection_id,
        snapshot=parsed.snapshot,
        source_versions=parsed.source_versions,
        source_hashes={version.path: version.hash for version in parsed.source_versions},
        diagnostics=diagnostics,
        record_count=len(parsed.records),
        presentation=presentation,
        observed_values=observed_field_values(manifest, contributions, by_view),
    )


def inspection_diagnostics(
    manifest: collections.CollectionManifest,
    data_snapshot: str,
    diagnostics: Sequence[collections.CollectionDiagnostic] = (),
) -> tuple[collections.CollectionDiagnostic, ...]:
    """Compose bounded parse and saved-view diagnostics for the current snapshot."""
    ignored = collections.ignored_recipes_diagnostic(manifest)
    findings = list((*(() if ignored is None else (ignored,)), *manifest.view_diagnostics, *diagnostics)[:64])
    for name in manifest.views:
        if len(findings) >= 64:
            break
        if any(diagnostic.location == f"views.{name}" for diagnostic in manifest.view_diagnostics):
            continue
        try:
            view = collections.resolve_saved_view(manifest, name)
        except collections.CollectionError as error:
            findings.append(collections.CollectionDiagnostic(error.code, error.reason))
            continue
        expected = view.definition.get("source_snapshot")
        if expected is not None and expected != data_snapshot:
            findings.append(
                collections.CollectionDiagnostic(
                    "STALE_SAVED_VIEW",
                    "saved view source snapshot no longer matches canonical data",
                )
            )
    return tuple(findings)


def inspection_fields(manifest: collections.CollectionManifest) -> tuple[str, ...]:
    """Return free-string field names in their manifest order."""
    return tuple(
        name
        for name, spec in manifest.schema.fields.items()
        if spec.type == "string" and not spec.enum
    )


def inspection_contribution(
    manifest: collections.CollectionManifest,
    record: Record,
    fields: tuple[str, ...] | None = None,
) -> InspectionContribution:
    """Extract inspection inputs without retaining the item payload or body."""
    if fields is None:
        fields = inspection_fields(manifest)
    observed: list[str | None] = []
    for name in fields:
        value = record.values.get(name)
        observed.append((value.strip() or None) if type(value) is str else None)
    desired = None
    unrenderable = False
    if manifest.item_filename is not None:
        try:
            desired = collections.render_item_path(manifest, record.values, record.identity.key)
        except collections.CollectionError:
            unrenderable = True
    if desired == record.source.path:
        desired = record.source.path
    return InspectionContribution(
        identity=record.identity,
        source=record.source,
        observed=tuple(observed),
        desired_filename=desired,
        filename_unrenderable=unrenderable,
    )


def observed_field_values(
    manifest: collections.CollectionManifest,
    contributions: Sequence[InspectionContribution],
    by_view: Callable[[list[Any]], list[Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Summarize the vocabulary free-string fields already carry.

    A declared `enum` IS the vocabulary, so those fields are left alone. The pass
    reads only the records the adapter already authorized and parsed; a value that
    reached no released item cannot reach this summary.
    """
    fields = inspection_fields(manifest)
    counts: dict[str, dict[str, int]] = {name: {} for name in fields}
    for contribution in contributions:
        for name, value in zip(fields, contribution.observed, strict=True):
            if value is None:
                continue
            observed = counts[name]
            observed[value] = observed.get(value, 0) + 1
    return observed_values_from_counts(counts, by_view)


def observed_values_from_counts(
    counts: Mapping[str, Mapping[str, int]],
    by_view: Callable[[list[Any]], list[Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Finalize full-value frequencies into bounded inspection vocabulary.

    Two decisions are load-bearing and easy to get subtly wrong:

    * The counter is keyed on the FULL surrounding-whitespace-stripped value, never
      on the display form. Keying on the cut value silently merges two distinct terms
      that happen to share a 120-character prefix into one entry with a summed count,
      which is a wrong answer rather than a bounded one. Two distinct values may
      therefore emit the same display string; `value_truncated` is what says so.
    * Selection is by frequency, decided AFTER the whole pass, because the payload
      presents the values in frequency order and a first-seen cap would silently
      drop the collection's most common term.

    `by_view` reads each listed value whole, as a restricted caller reads the row, before
    the cut: the start of a long path would no longer show that it is one.
    """
    summary: dict[str, dict[str, Any]] = {}
    for name, observed in counts.items():
        ranked = heapq.nsmallest(
            _MAX_OBSERVED_VALUES, observed.items(), key=lambda entry: (-entry[1], entry[0])
        )
        if by_view is not None:
            shown = by_view([value for value, _count in ranked])
            ranked = sorted(zip(shown, (count for _value, count in ranked), strict=True),
                            key=lambda entry: (-entry[1], entry[0]))
        summary[name] = {
            "values": [
                {
                    "value": value[:_MAX_OBSERVED_VALUE_CHARS],
                    "count": count,
                    "value_truncated": len(value) > _MAX_OBSERVED_VALUE_CHARS,
                }
                for value, count in ranked
            ],
            "truncated": len(observed) > _MAX_OBSERVED_VALUES,
        }
    return summary


def _inspect_presentation(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    parsed: AdapterSnapshot,
    *,
    contributions: Sequence[InspectionContribution],
    authorize_path: Callable[[str], bool] | None,
) -> tuple[dict[str, Any], ...]:
    """Compare item paths and recognized managed bytes without mutating them."""
    source_bytes = dict(parsed.source_bytes)
    findings: list[dict[str, Any]] = []
    findings.extend(_inspect_item_filenames(manifest, contributions))
    resolve_relationship = presentation_relationship_resolver(
        vault_root,
        manifest,
        parsed,
        authorize_path=authorize_path,
    )
    for record in parsed.records:
        source = source_bytes.get(record.source.path)
        if source is None:
            continue
        findings.extend(
            _inspect_item_managed_bytes(
                manifest,
                record,
                source,
                resolve_relationship=resolve_relationship,
            )
        )
    return tuple(
        sorted(
            findings,
            key=lambda finding: (str(finding["item_key"]), str(finding["state"])),
        )
    )


def _inspect_item_filenames(
    manifest: collections.CollectionManifest,
    contributions: Sequence[InspectionContribution],
) -> list[dict[str, Any]]:
    projected: dict[str, list[InspectionContribution]] = {}
    findings: list[dict[str, Any]] = []
    for contribution in contributions:
        if contribution.filename_unrenderable:
            findings.extend(inspect_filename_group(manifest, (contribution,)))
        elif contribution.desired_filename is not None:
            projected.setdefault(contribution.desired_filename.casefold(), []).append(contribution)
    for group in projected.values():
        findings.extend(inspect_filename_group(manifest, group))
    return findings


def accepted_filename(
    manifest: collections.CollectionManifest, desired: str, own: str | None, item_key: str
) -> str:
    """The path accepted for an item beside the one item that holds ``desired``.

    ``desired`` is the casefolded group's recipe path and ``own`` this item's own rendering of it.
    Inspection and structured-files planning both take this path, so an applied plan leaves no drift.
    """
    return collections.disambiguate_item_path(
        manifest, own or desired, item_key, occupied_path_keys={collections._portable_path_key(desired)}
    )


def inspect_filename_group(
    manifest: collections.CollectionManifest,
    group: Sequence[InspectionContribution],
) -> list[dict[str, Any]]:
    """Finalize one casefolded filename group or an unrenderable item group."""
    if not group:
        return []
    if group[0].filename_unrenderable:
        return [
            _representation_finding(contribution, "unrenderable", "guarded_value_update")
            for contribution in group
        ]
    desired = group[0].desired_filename
    if desired is None:
        return []
    exact = [
        contribution
        for contribution in group
        if contribution.source.path.casefold() == desired.casefold()
    ]
    findings: list[dict[str, Any]] = []
    if len(group) > 1 and len(exact) != 1:
        findings.extend(
            _representation_finding(contribution, "filename_collision", "structured_files_preview")
            for contribution in group
        )
    for contribution in group:
        if contribution in exact:
            continue
        accepted = desired
        if len(group) > 1 and len(exact) == 1:
            try:
                accepted = accepted_filename(
                    manifest, desired, contribution.desired_filename, contribution.identity.key
                )
            except collections.CollectionError:
                pass
        if contribution.source.path.casefold() != accepted.casefold():
            findings.append(
                _representation_finding(contribution, "filename_drift", "structured_files_preview")
            )
    return findings


def _inspect_item_managed_bytes(
    manifest: collections.CollectionManifest,
    record: Record,
    source: bytes,
    *,
    resolve_relationship: Callable[[str, str], tuple[str, str] | None] | None,
) -> list[dict[str, Any]]:
    try:
        text = _decode_item_bytes(source)
    except collections.CollectionError:
        return [_representation_finding(record, "malformed", "repair_markers_then_refresh")]
    findings: list[dict[str, Any]] = []

    shared_present = bool(
        _ITEM_PRESENTATION_OPEN.search(text) or _ITEM_PRESENTATION_CLOSE.search(text)
    )
    legacy_present = bool(_PRESENTATION_OPEN.search(text) or _PRESENTATION_CLOSE.search(text))
    if manifest.item_presentation is not None:
        findings.extend(
            _inspect_shared_item_presentation(
                manifest,
                record,
                text,
                resolve_relationship=resolve_relationship,
            )
        )
    elif shared_present:
        try:
            span = _item_presentation_span(text)
            state = "orphan_presentation" if span is not None else "malformed"
        except collections.CollectionError:
            state = "malformed"
        findings.append(
            _representation_finding(
                record,
                state,
                "guarded_manifest_revision"
                if state == "orphan_presentation"
                else "repair_markers_then_refresh",
            )
        )

    if manifest.record_presentation is not None:
        findings.extend(_inspect_legacy_record_presentation(manifest, record, text))
    elif legacy_present:
        try:
            span = _presentation_span(text)
            state = "orphan_presentation" if span is not None else "malformed"
        except collections.CollectionError:
            state = "malformed"
        findings.append(
            _representation_finding(
                record,
                state,
                "guarded_manifest_revision"
                if state == "orphan_presentation"
                else "repair_markers_then_refresh",
            )
        )
    return findings


def _inspect_shared_item_presentation(
    manifest: collections.CollectionManifest,
    record: Record,
    text: str,
    *,
    resolve_relationship: Callable[[str, str], tuple[str, str] | None] | None,
) -> list[dict[str, Any]]:
    try:
        span = _item_presentation_span(text)
        if span is None:
            return [_representation_finding(record, "missing", "guarded_refresh")]
        marker = _ITEM_PRESENTATION_OPEN.search(text, span[0], span[1])
        if marker is None:
            raise collections.CollectionError(
                "MALFORMED_ITEM_PRESENTATION", "managed marker is missing"
            )
        recipe_digest, item_digest, _selected = _item_presentation_digests(manifest, record.values)
        if marker.group(1) != recipe_digest:
            state = "stale_recipe"
        elif marker.group(2) != item_digest:
            state = "stale_item"
        else:
            expected = splice_item_presentation(
                text,
                manifest,
                record.values,
                resolve_relationship=resolve_relationship,
            )
            state = "current" if expected == text else "authored_presentation"
    except collections.CollectionError as error:
        if error.code == "UNRENDERABLE_ITEM_PRESENTATION":
            details = error.details if isinstance(error.details, Mapping) else {}
            state = (
                "unresolved_relationship"
                if details.get("kind") == "relationship"
                else "unrenderable"
            )
        else:
            state = "malformed"
    if state == "current":
        return []
    remedies = {
        "stale_recipe": "guarded_refresh",
        "stale_item": "rebaseline_then_refresh",
        "authored_presentation": "rebaseline_then_refresh",
        "unresolved_relationship": "guarded_value_update",
        "unrenderable": "guarded_value_update",
        "malformed": "repair_markers_then_refresh",
    }
    return [_representation_finding(record, state, remedies[state])]


def _inspect_legacy_record_presentation(
    manifest: collections.CollectionManifest,
    record: Record,
    text: str,
) -> list[dict[str, Any]]:
    error_details: Mapping[str, Any] | None = None
    try:
        span = _presentation_span(text)
        if span is None:
            state = "missing"
        else:
            expected = splice_record_presentation(text, manifest, record.values)
            state = "current" if expected == text else "stale"
    except collections.CollectionError as error:
        state = (
            "unrenderable"
            if error.code == "UNRENDERABLE_RECORD_PRESENTATION"
            else "malformed"
        )
        error_details = error.details if isinstance(error.details, Mapping) else None
    if state == "current":
        return []
    finding = _representation_finding(
        record,
        state,
        {
            "missing": "guarded_refresh",
            "stale": "rebaseline_then_refresh",
            "malformed": "repair_markers_then_refresh",
            "unrenderable": "guarded_value_update",
        }[state],
    )
    if state == "unrenderable" and error_details is not None:
        location = {
            name: error_details[name]
            for name in ("table", "column", "child_index")
            if name in error_details
        }
        if location:
            finding["location"] = location
    return [finding]


def _representation_finding(
    record: Record | InspectionContribution, state: str, remedy: str
) -> dict[str, Any]:
    return {
        "item_key": record.identity.key,
        "path": record.source.path,
        "version": record.source.hash,
        "state": state,
        "remedy": remedy,
    }


def _source_versions_for_returned_rows(
    parsed: AdapterSnapshot,
    manifest: collections.CollectionManifest,
    rows: Sequence[Mapping[str, Any]],
    *,
    item_id_property: str,
) -> tuple[collections.SourceVersion, ...]:
    returned_item_ids = {str(row.get(item_id_property)) for row in rows}
    returned_source_paths = {
        record.source.path for record in parsed.records if record.identity.key in returned_item_ids
    }
    return tuple(
        version
        for version in parsed.source_versions
        if version.path == manifest.path or version.path in returned_source_paths
    )


def is_profile_aggregate(aggregate: object) -> bool:
    """Whether `aggregate` asks for a profile, which reads every column."""
    return isinstance(aggregate, str) and aggregate.strip() == "profile"


def selection_columns(
    manifest: collections.CollectionManifest,
    *,
    filters: object,
    sort_by: object,
    date_column: object,
    date_from: object,
    date_to: object,
    aggregate: object,
) -> set[str] | None:
    """The top-level names whose values decide which rows a query selects and what its aggregate says.

    They are its filter, sort, date and aggregate columns, with the default date column when the
    query bounds dates or aggregates without naming one. A name outside the schema is a child
    table's column. None when the selection reads every column (a profile) or names a column in a
    shape that validation refuses.
    """
    roots = _named_selection_roots(filters=filters, sort_by=sort_by, date_column=date_column, aggregate=aggregate)
    if roots is None:
        return None
    dated = date_from or date_to or (aggregate and DEFAULT_DATE_COLUMN in manifest.schema.fields)
    if date_column is None and dated:
        roots.add(DEFAULT_DATE_COLUMN)  # it bounds dates and orders `latest`
    return roots


def _named_selection_roots(*, filters: object, sort_by: object, date_column: object, aggregate: object) -> set[str] | None:
    """The top-level names that `selection_columns` reads from the query alone, before its default date column."""
    if aggregate is not None and (not isinstance(aggregate, str) or is_profile_aggregate(aggregate)):
        return None  # a profile reads every column
    aggregated = aggregate.split(":", 1)[1] if isinstance(aggregate, str) and ":" in aggregate else None
    columns: list[object] = [sort_by, date_column, aggregated]
    if filters is not None:
        if not isinstance(filters, list):
            return None
        for predicate in filters:
            if not isinstance(predicate, dict) or predicate.get("column") is None:
                return None
            columns.append(predicate["column"])
    roots: set[str] = set()
    for column in columns:
        if column is not None:
            if type(column) is not str or not column.strip():
                return None
            roots.add(column.strip().split(".", 1)[0])
    return roots


def _projects_links(link_fields: Iterable[str], *, columns: object, aggregate: object) -> bool:
    """Whether a query's reply shows a value of one of `link_fields`, which only the ordinary release path projects."""
    link_fields = frozenset(link_fields)
    if not link_fields:
        return False
    return not columns or aggregate is not None or any(
        type(name) is str and name.split(".", 1)[0] in link_fields for name in columns)


def records_snapshot_exit(
    semantic_profile: str, link_fields: Iterable[str], arguments: Mapping[str, Any],
) -> str | None:
    """The reason a flat Records query of a collection read on the detached snapshot would leave it, else None.

    The routing asks before the read starts, from the declaration it proved, so such a read starts on the ordinary
    release path and runs its body and receipt once. It names only exits that `query_collection` would also take
    for these arguments; anything it cannot decide from them is left to that read, which raises the exit itself.
    """
    if arguments.get("view") is not None:
        return None  # a saved view's shaping comes from the manifest, which the read resolves
    if not isinstance(arguments.get("columns"), (list, type(None))):
        return None  # validation refuses this shape on either path
    roots = _named_selection_roots(
        filters=arguments.get("filters"), sort_by=arguments.get("sort_by"),
        date_column=arguments.get("date_column"), aggregate=arguments.get("aggregate"),
    )
    if roots is not None and roots & _system_fields(semantic_profile):
        # The read leaves for `system_fields`, or for `unstaged_selection` where it cannot stage that selection.
        return "system_fields"
    if _projects_links(link_fields, columns=arguments.get("columns"), aggregate=arguments.get("aggregate")):
        return "projected_links"
    return None


def _selection_roots(manifest: collections.CollectionManifest, **query: Any) -> set[str] | None:
    """The top-level columns a store query's selection reads, when link projection changes none of them.

    None where it could: selection then needs the projected rows. This selects an optimization only;
    existing validation owns every public refusal. `query` is `_selection_reads`'s.
    """
    roots = _selection_reads(manifest, **query)
    return None if roots is None or projected_roots(manifest, roots) else roots


def _selection_reads(
    manifest: collections.CollectionManifest,
    *,
    filters: list[dict] | None,
    sort_by: str | None,
    date_column: str | None,
    date_from: str | None,
    date_to: str | None,
    aggregate: str | None,
    expand_children: bool,
    expand_child: str | None,
) -> set[str] | None:
    """The top-level columns a store query's selection reads, or None for every cause that keeps
    `_selection_roots` from selecting but the last: a link, list or object field among them (`projected_roots`).
    """
    system = _profile_system_fields(manifest)
    fields = manifest.schema.fields
    if expand_children or expand_child is not None or manifest.child_tables or set(fields) & system:
        return None
    roots = selection_columns(
        manifest, filters=filters, sort_by=sort_by, date_column=date_column,
        date_from=date_from, date_to=date_to, aggregate=aggregate,
    )
    if roots is None:
        return None
    for predicate in filters or ():
        op = predicate.get("op", query_data.DEFAULT_OP)
        if type(op) is not str or op not in query_data._OPS:
            return None
    return roots


def projected_roots(manifest: collections.CollectionManifest, roots: set[str]) -> list[str]:
    """The selection columns that only the rows as the caller reads them decide: a link, list or object field, or a
    field that holds a reference to another item, which a row shows in the current scheme whichever one it stored."""
    from .collection_store.types import reference_fields

    system = _profile_system_fields(manifest)
    fields = manifest.schema.fields
    references = reference_fields(manifest)
    # Reuse the field schema's closed scalar types; arrays, objects and links can change selection.
    scalars = collections._PRESENTATION_SCALAR_TYPES - {"link"}
    return sorted(name for name in roots if name in references
                  or not (name in system or (name in fields and fields[name].type in scalars)))


def _continuation_offset(
    continuation: str | None, manifest: collections.CollectionManifest, snapshot: str, cursor_query: dict,
) -> int:
    """The offset a continuation resumes at, refused unless it names this query at this snapshot."""
    if not continuation:
        return 0
    token = _decode_continuation(continuation)
    if token.get("collection_id") != manifest.collection_id:
        raise collections.CollectionError(
            "INVALID_RECORD_CONTINUATION", "continuation does not match query"
        )
    if token.get("snapshot") != snapshot:
        raise collections.CollectionError("STALE_RECORD_SNAPSHOT", "canonical source changed")
    if not _continuation_query_matches(token.get("query"), cursor_query):
        raise collections.CollectionError(
            "INVALID_RECORD_CONTINUATION", "continuation does not match query"
        )
    return token["offset"]


class _PageFill:
    """Takes a flat page's rows in answer order, up to the byte room that the page leaves for rows.

    A row is sized by its two copies in the final result, its `id` and the source versions it adds, so the
    page is cut before any envelope exists; the caller's check of the whole candidate remains the guard.
    `take` keeps one extra row when the estimate runs out of room. The exact check can still include that row.
    """

    def __init__(
        self, room_for: Callable[[Sequence[str], Sequence[str]], int], resume: record_page.FragmentRequest | None,
        drop: Sequence[str],
    ) -> None:
        self.room_for, self.resume = room_for, resume
        self.drop = drop
        self.rows: list[dict[str, Any]] = []
        self.parts: list[Any] = []  # what the feed paired with each taken row, for the caller to merge
        self.lookahead: tuple[dict[str, Any], Any] | None = None
        # Set by the caller once the page's columns are known, before `take`.
        self.columns: list[str] = []
        self._omitted: set[str] = set()
        self._room = 0
        self._used = 0
        self._paths: set[str] = set()

    @property
    def omitted(self) -> tuple[str, ...]:
        return tuple(name for name in self.drop if name in self._omitted)

    def set_columns(self, columns: Sequence[str]) -> None:
        self._omitted.update(name for name in self.drop if name in columns)
        self.columns = [name for name in columns if name not in self._omitted]

    def take(self, feed: Iterable[tuple[dict[str, Any], Sequence[collections.SourceVersion], Any]]) -> None:
        self._room = self.room_for(self.columns, self.omitted)
        for row, sources, part in feed:
            if self.drop:
                # Optional columns can first appear after the default column inference window.
                self._omitted.update(name for name in self.drop if name in row)
                row = {name: value for name, value in row.items() if name not in self._omitted}
            if self.resume is None:
                fresh = [version for version in sources if version.path not in self._paths]
                cost = (record_page.copy_cost(row) + record_page.ROW_OVERHEAD_BYTES
                        + sum(record_page.copy_cost({"path": v.path, "hash": v.hash}) + 2 for v in fresh))
                if self._used + cost <= self._room:
                    self._used += cost
                    self._paths.update(version.path for version in fresh)
                    self.rows.append(row)
                    self.parts.append(part)
                    continue
            self.lookahead = (row, part)
            return

    def candidate_parts(self) -> list[Any]:
        """The feed's parts for every row the exact check can include."""
        return self.parts if self.lookahead is None else [*self.parts, self.lookahead[1]]


def _selected_query(
    adapter: Any,
    manifest: collections.CollectionManifest,
    *,
    filters: list[dict] | None,
    columns: list[str] | None,
    sort_by: str | None,
    descending: bool,
    limit: int | None,
    aggregate: str | None,
    date_from: str | None,
    date_to: str | None,
    date_column: str | None,
    string_columns: frozenset[str],
    continuation: str | None,
    cursor_query: dict,
    staged_projector: Callable[[Mapping[str, Any]], dict[str, Any]] | None,
    item_id_property: str,
    fill: _PageFill | None = None,
) -> tuple[AdapterSnapshot, int, query_data.QueryDataResult] | None:
    """Answer a store query by selecting its rows and rebuilding only the rows it returns.

    A flat page passes `fill`: the rows are then hydrated and presented one at a time, and only as far as
    the fill takes them, so a short byte page reads the rows it returns and at most one more. The `drop`
    columns that the released rows carry leave each row, after selection has used their values.

    The selection decides every filter, sort and aggregate with the evaluator's own primitives over
    raw values, which `_selection_roots` proves projection leaves unchanged; the returned rows, the
    default columns and a `latest` row are built by the code that builds them on the whole read. The
    answer is therefore the whole read's. None where only the whole read can answer.
    """
    from .query_engine import legacy, runtime

    def values_of(parsed):
        # `_selection_roots` admits no child table, so presentation leaves these values as they are.
        return _query_rows(parsed.records, False, selected_child=None,
                           include_item_version=adapter.mutable, item_id_property=item_id_property)

    def rows_of(row_ids):
        parsed = store.records(row_ids)
        return parsed, values_of(parsed)

    def inferred(row_ids):
        # The default columns are the leading rows' keys after projection, as the whole read infers them.
        return query_data._infer_columns(rows_of(row_ids)[1], staged_projector)

    try:
        with adapter.selecting() as store:
            if store is None:
                return None
            offset = _continuation_offset(continuation, manifest, store.snapshot, cursor_query)
            arguments = {"filters": filters, "sort_by": sort_by, "descending": descending, "limit": limit,
                         "offset": offset, "aggregate": aggregate, "date_from": date_from, "date_to": date_to,
                         "date_column": date_column, "string_columns": string_columns}
            cols = None
            if date_column is None and aggregate and DEFAULT_DATE_COLUMN in store.fields:
                # Without bounds, `latest` orders by the default date column only when the default columns hold it.
                cols = inferred(store.leading_for_inference(query_data.INFERENCE_ROWS))
            infer = cols is None and (bool(aggregate) or not columns)
            selection = store.select(legacy.normalize(columns_available=cols or (), **arguments),
                                     lead=query_data.INFERENCE_ROWS if infer else 0)
            if infer:
                cols = inferred(selection.leading_row_ids)
            common = {"path": manifest.storage.source, "format": manifest.storage.strategy,
                      "total_rows": selection.total_rows, "total_matched": selection.total_matched,
                      "warnings": list(selection.warnings)}
            if aggregate:
                parsed, _ = rows_of(())
                result = selection.aggregate
                if selection.latest_row_id is not None:
                    row = rows_of((selection.latest_row_id,))[1][0]
                    result = {**result, "row": row if staged_projector is None else staged_projector(row)}
                return parsed, offset, query_data.present_aggregate(result, columns=cols, **common)
            if fill is not None:
                fill.set_columns(columns or cols or [])
                if staged_projector is not None:
                    link_fields = {link.path[0] for link in collections.declared_links(manifest.schema)}
                    if columns:
                        link_fields.intersection_update(name.split(".", 1)[0] for name in columns)
                    query_data.prime_rows(staged_projector, store.link_values(selection.row_ids, link_fields))

                def feed(candidates):
                    for position, part in enumerate(candidates):
                        shown = query_data.present_rows(
                            [(offset + position, values_of(part)[0])], offset=offset + position, columns=columns,
                            available=cols or [], project_values=staged_projector, bound_response=False,
                            **{**common, "warnings": []}).rows[0]
                        yield shown, [part.records[0].source], part

                with store.stream_records(selection.row_ids) as candidates:
                    fill.take(feed(candidates))
                parts = fill.candidate_parts()
                parsed = rows_of(())[0] if not parts else replace(
                    parts[0],
                    records=tuple(part.records[0] for part in parts),
                    source_versions=tuple({v.path: v for part in parts for v in part.source_versions}.values()),
                )
                return parsed, offset, query_data.QueryDataResult(
                    path=common["path"], format=common["format"], total_rows=common["total_rows"],
                    total_matched=common["total_matched"], returned=len(fill.rows), columns=fill.columns,
                    rows=fill.rows, aggregate=None, truncated=False, warnings=common["warnings"], provenance=None)
            parsed, rows = rows_of(selection.row_ids)
            return parsed, offset, query_data.present_rows(
                list(zip(selection.row_ids, rows, strict=True)), offset=offset, columns=columns,
                available=cols or [], project_values=staged_projector, **common)
    except runtime.QueryError as error:
        if error.code in {"QUERY_TIMEOUT", "QUERY_CANCELLED"}:
            raise runtime.records_refusal(error, adapter.deadline) from error
        if isinstance(error, runtime.RecordVisitLimit) and runtime.records_deadline() is not None:
            raise runtime.records_refusal(error, adapter.deadline, rows_fit=adapter.rows_fit_records_query()) from error
        # Busy readers, a value past the decode cap, or a refusal the whole read reports in its own words.
        return None


def _late_link_projection_safe(
    manifest: collections.CollectionManifest,
    *,
    filters: list[dict] | None,
    columns: list[str] | None,
    sort_by: str | None,
    date_column: str | None,
    aggregate: str | None,
    expand_children: bool,
    expand_child: str | None,
) -> bool:
    """The query function's OWN safety check for an already-opted-in caller.

    `late_link_projection=True` is never inferred from a caller's `columns`,
    `sort_by` or any other request-shaped argument -- it is an explicit,
    internal-only opt-in (see `query_collection`'s docstring). This is what
    that opt-in must still clear before it is honoured, so a caller asking
    for it cannot accidentally get an unsafe result.

    Link projection is *not* the identity function on every non-link type:
    `_LinkProjector.__call__` also drops a field's key outright whenever the
    field is an array (any item type, link or not) and its value governs to
    empty -- see its `spec.type == "array" and not value` branch. A dropped
    key and a present key holding an empty value can sort or filter
    differently, so raw and governed row *selection* (sort, date range,
    limit/offset) only provably agree for a `sort_by` / effective date field
    that is scalar, non-array *and* non-link: there the projector never
    changes the value at all, and even the degenerate case of an
    already-`None` raw value is harmless, because a dropped key and a key
    holding `None` both read back as `None` through `_get_field` -- key
    presence cannot diverge either. This opt-in exists for exactly one
    caller shape today (the current-state lookup, which asks for every
    field via `columns=None` and only sorts on a plain scalar date), not as
    a general column-projected or array-sorted alternative to the eager
    path, so any explicit `columns` also refuses here (see
    `_late_projected_result`'s docstring for why). When this returns False,
    the ordinary eager path runs -- the correct behaviour for that query,
    not a degraded one.
    """
    if filters or aggregate is not None:
        return False
    if expand_children or expand_child is not None:
        return False
    if columns:
        return False
    fields = manifest.schema.fields
    roots: set[str] = set()
    if sort_by:
        roots.add(sort_by.split(".", 1)[0])
    if date_column:  # the caller has already settled the field that its date bounds read
        roots.add(date_column.split(".", 1)[0])
    return not any(name in fields and fields[name].type in ("link", "array") for name in roots)


def _late_projected_result(
    rows: list[dict[str, Any]],
    *,
    path: str,
    format: str,
    sort_by: str | None,
    descending: bool,
    limit: int | None,
    offset: int,
    date_from: str | None,
    date_to: str | None,
    date_column: str | None,
    columns: list[str] | None,
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]],
    string_columns: frozenset[str] = frozenset(),
) -> query_data.QueryDataResult:
    """Window on raw values, then run the SAME governed projector exactly
    once per surviving row -- record parsing stays O(collection), but link
    governance's work is now O(limit), never once per stored record.

    Row selection (sort, date range, limit/offset) is sound on raw values
    here only because `_late_link_projection_safe` already proved `sort_by`
    and the effective date column are scalar, non-array, non-link fields:
    the projector cannot change either field's `_get_field` value or its
    key's presence there (see that function's docstring for why array and
    link fields are unsafe), so raw and governed ordering agree for those
    two fields regardless of what any other field in the row governs to.

    `_late_link_projection_safe` also refuses whenever the caller supplied a
    non-empty `columns`, so in practice `columns` here is always falsy --
    this function is not a general column-projected substitute for the
    eager path, only for the "return every field" shape. Two properties
    follow from that restriction, and hold permanently, not just today:
    (1) the returned `columns` is inferred from the returned (governed,
    already-windowed) rows only, unlike eager's `columns=None` inference,
    which runs over every matched row before windowing -- a collection with
    heterogeneous fields across records can therefore report a narrower
    `columns` list here than eager would for the same query; (2) the
    response-size cap (`_bounded_response_rows`, inside the `evaluate_rows`
    call below) runs on the raw, ungoverned window before this function
    governs it, not on the final governed rows the way eager's cap does --
    governance only ever removes data, so this can only make the cap more
    conservative than eager's, never less, and never a disclosure
    difference; it is simply not exercised by the one caller today, whose
    rows are small.
    """
    windowed = query_data.evaluate_rows(
        rows,
        path=path,
        format=format,
        filters=[],
        columns=None,
        sort_by=sort_by,
        descending=descending,
        limit=limit,
        offset=offset,
        aggregate=None,
        date_from=date_from,
        date_to=date_to,
        date_column=date_column,
        string_columns=string_columns,
    )
    governed = query_data.project_rows(project_values, list(windowed.rows))
    if columns:
        out_rows = [{c: query_data._get_field(r, c) for c in columns} for r in governed]
        out_cols = list(columns)
    else:
        out_rows = governed
        out_cols = query_data._infer_columns(governed)
    out_rows, response_truncated = query_data._bounded_response_rows(out_rows)
    return replace(
        windowed,
        rows=out_rows,
        columns=out_cols,
        returned=len(out_rows),
        truncated=windowed.truncated or response_truncated,
    )


@dataclass(slots=True)
class _FlatPlan:
    """The projection, the fingerprint and the byte budget of one flat structured MCP page."""

    manifest: collections.CollectionManifest
    query: dict[str, Any]
    request: record_page.PageRequest
    fingerprint: str
    mode: str
    drop: tuple[str, ...]
    limit: int | None
    resume: record_page.FragmentRequest | None
    dated_by: str | None
    fill: _PageFill = field(init=False)

    @classmethod
    def create(
        cls,
        manifest: collections.CollectionManifest,
        query: dict[str, Any],
        request: record_page.PageRequest,
        continuation: str | None,
        limit: int | None,
        dated_by: str | None,
    ) -> _FlatPlan:
        shaped = any(query.get(name) for name in (
            "filters", "sort_by", "descending", "date_from", "date_to", "date_column", "expand_children",
            "expand_child"))
        # The manifest declares which columns hold long text; no name is known to this code.
        long_text = () if manifest.item_presentation is None else tuple(
            item.field for item in manifest.item_presentation.long_text)
        if query["columns"]:
            mode = "columns"
        elif request.detail == record_page.DETAIL_FULL:
            mode = "full"
        elif long_text and not shaped:
            mode = "browse"
        else:
            mode = "default"
        resume = flat_resume(continuation)
        plan = cls(manifest, query, request, record_page.fingerprint(manifest.collection_id, query, mode), mode,
                   long_text if mode == "browse" else (), 1 if resume is not None else limit, resume, dated_by)
        plan.fill = _PageFill(plan.room_for, resume, plan.drop)
        return plan

    def _result(
        self, parsed: AdapterSnapshot, offset: int, total_matched: int, rows: list[dict[str, Any]],
        fragment: record_page.FragmentRequest | None, item_id_property: str,
    ) -> RecordQueryResult:
        manifest = self.manifest
        truncated = fragment is not None or offset + len(rows) < total_matched
        # A fragment's continuation records its progress, so the release step mints it.
        token = None
        if truncated and fragment is None:
            token = mint_flat_continuation(
                manifest.collection_id, parsed.snapshot, self.fingerprint, offset + len(rows))
        # Column inference is a bounded sample. A returned row can use a declared field outside that sample.
        columns = dict.fromkeys(self.fill.columns)
        for row in rows:
            columns.update(dict.fromkeys(row))
        return RecordQueryResult(
            collection_id=manifest.collection_id, snapshot=parsed.snapshot, rows=rows, returned=len(rows),
            total_matched=total_matched, truncated=truncated, continuation=token, derived=True, rendered="",
            query=self.query,
            source_versions=_source_versions_for_returned_rows(
                parsed, manifest, rows, item_id_property=item_id_property),
            columns=tuple(columns),
            page=record_page.PageInfo(self.fingerprint, self.mode, offset, self.fill.omitted, fragment, self.dated_by),
        )

    def room_for(self, columns: Sequence[str], omitted: Sequence[str]) -> int:
        """The bytes left for rows once the reply around zero rows is counted."""
        room = record_page.BUDGET_BYTES - self.request.reserve - self.request.rows_reserve
        if self.request.measure is None:
            return room
        placeholder = "0" * 64
        empty = RecordQueryResult(
            collection_id=self.manifest.collection_id, snapshot=placeholder, rows=[], returned=0,
            total_matched=10**6, truncated=True,
            continuation=mint_flat_continuation(self.manifest.collection_id, placeholder, self.fingerprint, 10**6),
            derived=True, rendered="", query=self.query, source_versions=(self.manifest.manifest_version,),
            columns=tuple(columns),
            page=record_page.PageInfo(self.fingerprint, self.mode, 0, tuple(omitted), None, self.dated_by),
        )
        return room - self.request.measure(empty)

    def fill_from_read(
        self, result: query_data.QueryDataResult, parsed: AdapterSnapshot, *, item_id_property: str,
    ) -> None:
        """Offer the rows of a whole read, which the evaluator already windowed, to the fill."""
        # A selected read can give part of its page to the fill before it falls back to the whole read.
        fill = self.fill = _PageFill(self.room_for, self.resume, self.drop)
        fill.set_columns(result.columns)
        sources = {record.identity.key: record.source for record in parsed.records}

        def feed():
            for row in result.rows:
                source = sources.get(str(row.get(item_id_property)))
                yield row, [] if source is None else [source], None

        fill.take(feed())

    def finish(
        self, parsed: AdapterSnapshot, offset: int, result: query_data.QueryDataResult, *, item_id_property: str,
    ) -> RecordQueryResult:
        """The page that fits the budget, or the one row that does not, marked for fragments.

        The fill sized the rows by estimate. The check is the bytes of the candidate's released reply: a page
        over budget loses rows, and a first row over budget stays alone for the release step to cut.
        """
        fill = self.fill

        def build(rows: list[dict[str, Any]], fragment: record_page.FragmentRequest | None) -> RecordQueryResult:
            return self._result(parsed, offset, result.total_matched, rows, fragment, item_id_property)

        candidates = fill.rows if fill.lookahead is None else [*fill.rows, fill.lookahead[0]]
        if not candidates:
            return build([], None)
        if self.resume is not None:
            return build(candidates, self.resume)
        budget = record_page.BUDGET_BYTES - self.request.reserve
        kept = candidates
        while True:
            response = build(kept, None)
            size = 0 if self.request.measure is None else self.request.measure(response)
            if size <= budget:
                return response
            if len(kept) == 1:
                return build(kept, record_page.FragmentRequest())
            if kept is candidates and fill.lookahead is not None:
                kept = fill.rows
            else:
                kept = kept[: max(1, min(len(kept) - 1, len(kept) * budget // size))]


def query_collection(
    vault_root: Path,
    manifest: collections.CollectionManifest,
    *,
    filters: list[dict] | None = None,
    columns: list[str] | None = None,
    sort_by: str | None = None,
    descending: bool = False,
    limit: int | None = query_data.DEFAULT_LIMIT,
    aggregate: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    date_column: str | None = None,
    expand_children: bool = False,
    expand_child: str | None = None,
    continuation: str | None = None,
    output_format: str = "json",
    view: str | None = None,
    authorize_path: Callable[[str], bool] | None = None,
    project_values: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
    project_child_value: Callable[[Any, collections.RecordPresentationColumn], Any] | None = None,
    late_link_projection: bool = False,
    stage_store_projection: bool = False,
    readable: collections.CollectionManifest | None = None,
    reserve: int = 0,
    page: record_page.PageRequest | None = None,
) -> RecordQueryResult:
    """Query a fresh canonical adapter snapshot with a snapshot-bound cursor.

    The rendered page keeps `reserve` bytes of the response cap free for what the caller adds to the reply.

    `page` marks a flat structured MCP query. Its page is sized by the bytes of the final MCP result, not by
    a rendering; it omits the manifest's declared long-text columns on a plain browse; and its continuation
    binds to a fingerprint of the query. A row that cannot fit an empty page comes back alone, marked for
    fragments (`RecordQueryResult.page.fragment`), which the release step cuts.

    `readable` is `manifest` after the caller's field plan. A query that names a column or a
    child table may name only one of `readable`, so a withheld one refuses as an undeclared
    one does. A saved view's names are the manifest author's, not the caller's, so they are
    checked against `manifest`. Rows carry only what the caller may read, so `readable` also
    shapes their child tables.

    `late_link_projection` is an internal-only opt-in from a trusted caller
    (never a value a public tool's request parameters can reach -- no tool
    surface declares this parameter). Even then it is honoured only when
    `_late_link_projection_safe` clears it for this exact query; otherwise
    the ordinary eager path below runs unchanged, which is correct, not
    degraded. When it is honoured, `adapter.read()` returns raw values (no
    governance at parse time) and link governance instead runs once, after
    filtering/sorting/limiting, over only the rows the query actually
    returns -- see `_late_projected_result`.

    `stage_store_projection` is supplied only by canonical store governance. Its projector
    supports partial maps; arbitrary callbacks retain eager execution by default.
    """
    view_provenance: dict[str, Any] | None = None
    if view is not None:
        if (
            filters is not None
            or columns is not None
            or sort_by is not None
            or descending
            or aggregate is not None
            or date_from is not None
            or date_to is not None
            or date_column is not None
            or expand_children
            or expand_child is not None
        ):
            raise collections.CollectionError(
                "INVALID_RECORD_QUERY", "saved views cannot be mixed with inline shaping"
            )
        saved_view = collections.resolve_saved_view(manifest, view)
        saved_query = saved_view.definition["query"]
        assert isinstance(saved_query, Mapping)
        filters = saved_query.get("filters")
        columns = saved_query.get("columns")
        sort_by = saved_query.get("sort_by")
        descending = saved_query.get("descending", False)
        aggregate = saved_query.get("aggregate")
        date_from = saved_query.get("date_from")
        date_to = saved_query.get("date_to")
        date_column = saved_query.get("date_column")
        expand_children = saved_query.get("expand_children", False)
        expand_child = saved_query.get("expand_child")
        limit = saved_query.get("limit", limit)
        view_provenance = {
            "name": saved_view.name,
            "definition": saved_view.definition,
            "identity": saved_view.identity,
        }
    checked = readable if readable is not None and view is None else manifest
    selected_child = _resolve_child_selector(checked, expand_children, expand_child)
    _validate_query_projection_fields(
        checked,
        selected_child=selected_child,
        filters=filters,
        columns=columns,
        sort_by=sort_by,
        aggregate=aggregate,
        date_column=date_column,
        typed_follows=True,
    )
    dated_by = None
    if date_column is None and (date_from or date_to):
        # The query repeats the column, so a continuation from when the first rows chose it no longer matches: its
        # offset could count rows outside the bounds. `checked` can be the whole manifest, which would tell a caller
        # that a withheld field exists.
        date_column = dated_by = _bounded_column(manifest if readable is None else readable, selected_child)
    if project_values is not None:
        filters = _emitted_link_filters(manifest, filters)
    use_late_projection = late_link_projection and _late_link_projection_safe(
        manifest,
        filters=filters,
        columns=columns,
        sort_by=sort_by,
        date_column=date_column,
        aggregate=aggregate,
        expand_children=expand_children,
        expand_child=expand_child,
    )
    roots = (
        _selection_roots(
            manifest, filters=filters, sort_by=sort_by, date_column=date_column,
            date_from=date_from, date_to=date_to, aggregate=aggregate,
            expand_children=expand_children, expand_child=expand_child,
        )
        if stage_store_projection and not late_link_projection and project_values is not None else None
    )
    use_staged_projection = roots is not None
    adapter = load_adapter(
        vault_root,
        manifest,
        authorize_path=authorize_path,
        project_values=None if use_late_projection or use_staged_projection else project_values,
    )
    if getattr(adapter, "detached_records_snapshot", False):
        from .collection_store.connection import RecordsSnapshotIneligible

        # The routing decides these exits before the read starts (`records_snapshot_exit`); these raises
        # stay for what it could not see, such as a manifest that changed after its proof.
        if roots is None:
            raise RecordsSnapshotIneligible("unstaged_selection", beside=True)
        if roots & _profile_system_fields(manifest):
            raise RecordsSnapshotIneligible("system_fields", beside=True)
        # A link can need live corpus, retired-path or prior-claim evidence. Decide
        # before selection so a fallback cannot repeat an already charged scan.
        link_fields = {link.path[0] for link in collections.declared_links(checked.schema)}
        if _projects_links(link_fields, columns=columns, aggregate=aggregate):
            raise RecordsSnapshotIneligible("projected_links", beside=True)
    query: dict[str, Any] = {
        "filters": filters or [],
        "columns": columns,
        "sort_by": sort_by,
        "descending": descending,
        "aggregate": aggregate,
        "date_from": date_from,
        "date_to": date_to,
        "date_column": date_column,
        "expand_children": expand_children,
    }
    if manifest.semantic_profile == "records":
        query["expand_child"] = expand_child
    cursor_query = (
        query if view_provenance is None else {**query, "limit": limit, "view": view_provenance}
    )
    profile = profile_for(manifest.semantic_profile)
    flat = None
    if page is not None and view is None and aggregate is None:
        flat = _FlatPlan.create(manifest, query, page, continuation, limit, dated_by)
        cursor_query = flat_cursor_query(flat.fingerprint)
        limit = flat.limit
    string_columns = frozenset(name for name, spec in manifest.schema.fields.items() if spec.type == "string")
    effective_columns = columns
    if columns:
        identity_columns = ["collection_id", profile.item_id_property, "inferred", "ambiguous"]
        if adapter.mutable:
            identity_columns.append("item_version")
        effective_columns = list(dict.fromkeys([*columns, *identity_columns]))
    # Staged projection runs in the evaluator, outside raw materialization.
    staged_projector = (call_spans.timed("store.stage_project_values")(project_values)
                        if use_staged_projection else None)
    if (begin_query := getattr(adapter, "begin_query", None)) is not None:
        begin_query()  # a store read is bounded by one Records query deadline
    selected = None
    if roots is not None and not roots & _profile_system_fields(manifest) and hasattr(adapter, "selecting"):
        selected = _selected_query(
            adapter, manifest, filters=filters, columns=effective_columns, sort_by=sort_by,
            descending=descending, limit=limit, aggregate=aggregate, date_from=date_from, date_to=date_to,
            date_column=date_column, string_columns=string_columns, continuation=continuation,
            cursor_query=cursor_query, staged_projector=staged_projector,
            item_id_property=profile.item_id_property,
            fill=None if flat is None else flat.fill,
        )
    if selected is not None:
        parsed, offset, result = selected
    else:
        parsed = adapter.read()
        _enforce_selected_child_cap(parsed.records, selected_child, manifest)
        shown = manifest if readable is None else readable
        if project_child_value is not None and project_values is not None and shown.child_tables:
            # `project_child_value` projects through `project_values`, which an adapter that read raw values did not
            # prime, so every record's child rows are primed before any is projected. Only the child rows: a late
            # projection decides the other link fields for the rows it returns.
            child_fields = [table.field for table in shown.child_tables]
            query_data.prime_rows(project_values, [
                {name: record.values[name] for name in child_fields if name in record.values}
                for record in parsed.records
            ])
        if shown.child_tables:
            parsed = replace(
                parsed,
                records=tuple(
                    replace(record, values=_safe_presentation_values(record.values, shown, project_child_value))
                    for record in parsed.records
                ),
            )
        offset = _continuation_offset(continuation, manifest, parsed.snapshot, cursor_query)
        rows = _query_rows(
            parsed.records,
            expand_children,
            selected_child=selected_child,
            include_item_version=adapter.mutable,
            item_id_property=profile.item_id_property,
        )
        if use_late_projection and project_values is not None and flat is None:
            result = _late_projected_result(
                rows,
                path=manifest.storage.source,
                format=manifest.storage.strategy,
                sort_by=sort_by,
                descending=descending,
                limit=limit,
                offset=offset,
                date_from=date_from,
                date_to=date_to,
                date_column=date_column,
                columns=effective_columns,
                project_values=project_values,
                string_columns=string_columns,
            )
        else:
            result = query_data.evaluate_rows(
                rows,
                path=manifest.storage.source,
                format=manifest.storage.strategy,
                filters=filters,
                columns=effective_columns,
                sort_by=sort_by,
                descending=descending,
                limit=limit,
                offset=offset,
                aggregate=aggregate,
                date_from=date_from,
                date_to=date_to,
                date_column=date_column,
                string_columns=string_columns,
                project_values=staged_projector,
                bound_response=flat is None,
            )
        if flat is not None:
            flat.fill_from_read(result, parsed, item_id_property=profile.item_id_property)
    if flat is not None:
        return flat.finish(parsed, offset, result, item_id_property=profile.item_id_property)
    if aggregate is None and result.truncated and result.returned == 0:
        raise collections.CollectionError(
            "RECORD_RESPONSE_TOO_LARGE", "first result row exceeds the response cap"
        )
    kept = result.rows
    while True:
        # The rows bound already holds the rows alone; the envelope and source list render around them,
        # so the rendered page is the one the cap counts, and a page that overflows shrinks to fit.
        truncated = result.truncated or len(kept) < len(result.rows)
        next_token = None
        if truncated:
            next_token = _encode_continuation(
                {
                    "collection_id": manifest.collection_id,
                    "snapshot": parsed.snapshot,
                    "query": cursor_query,
                    "offset": offset + len(kept),
                }
            )
        response = RecordQueryResult(
            collection_id=manifest.collection_id,
            snapshot=parsed.snapshot,
            rows=kept,
            returned=len(kept),
            total_matched=result.total_matched,
            truncated=truncated,
            continuation=next_token,
            derived=True,
            rendered="",
            aggregate=result.aggregate,
            query=query,
            # Only the returned rows' sources: a list of every source grows with the
            # collection and passes the response cap; the snapshot names the whole read.
            source_versions=_source_versions_for_returned_rows(
                parsed,
                manifest,
                kept,
                item_id_property=profile.item_id_property,
            ),
            columns=tuple(result.columns),
            view=view_provenance,
        )
        rendered = render_query_result(response, output_format=output_format)
        size = len(rendered.encode("utf-8"))
        cap = query_data.MAX_RESPONSE_BYTES - reserve
        if size <= cap:
            return replace(response, rendered=rendered)
        if aggregate is not None or len(kept) <= 1:
            raise collections.CollectionError(
                "RECORD_RESPONSE_TOO_LARGE", "rendered query exceeds the response cap"
            )
        kept = kept[: max(1, min(len(kept) - 1, len(kept) * cap // size))]


@dataclass(frozen=True, slots=True)
class _Heading:
    level: int
    title: str
    start: int
    end: int


def _budgeted_log_lines(data: bytes) -> Iterator[bytes]:
    """Yield the original lines, checking the current budget during long parse passes."""
    check = request_budget.current_checkpoint()
    lines = data.splitlines(keepends=True)
    if check is None:
        yield from lines
        return
    for index, line in enumerate(lines):
        if index % request_budget.CHECKPOINT_EVERY == 0:
            check()
        yield line


def _headings_outside_fences(data: bytes) -> list[_Heading]:
    headings: list[_Heading] = []
    offset = 0
    fence: tuple[bytes, int] | None = None
    for line in _budgeted_log_lines(data):
        if fence is not None:
            if _closes_fence(line, fence):
                fence = None
        elif (opened := _opens_fence(line)) is not None:
            fence = opened
        elif match := _HEADING.match(line):
            try:
                title = match.group(2).decode("utf-8").strip()
            except UnicodeDecodeError as error:
                raise collections.CollectionError(
                    "INVALID_RECORD_SOURCE", "markdown log is not UTF-8"
                ) from error
            if len(headings) >= _MAX_MARKDOWN_HEADINGS:
                raise collections.CollectionError(
                    "RECORD_HEADING_LIMIT", "markdown log has too many headings"
                )
            headings.append(
                _Heading(
                    level=len(match.group(1)),
                    title=title,
                    start=offset,
                    end=offset + len(line),
                )
            )
        offset += len(line)
    return headings


def _opens_fence(line: bytes) -> tuple[bytes, int] | None:
    match = _FENCE_OPEN.match(line)
    if match is None:
        return None
    marker = match.group(1)
    if marker.startswith(b"`") and b"`" in line[match.end(1) :]:
        return None
    return marker[:1], len(marker)


def _closes_fence(line: bytes, fence: tuple[bytes, int]) -> bool:
    marker, minimum = fence
    if len(line) - len(line.lstrip(b" ")) > 3:
        return False
    stripped = line.lstrip(b" ")
    count = 0
    while count < len(stripped) and stripped[count : count + 1] == marker:
        count += 1
    return count >= minimum and stripped[count:].strip() == b""


@dataclass(frozen=True, slots=True)
class LogGrammarTokens:
    """The literal tokens a Markdown-log rendering reserves for its own grammar.

    A candidate value carrying one of them cannot be rendered losslessly, which
    makes it a representability failure of that storage strategy exactly like a
    line break — so the validator judges it with a field path before the writer
    lease, and the render checks stay only as a last line of defence.
    """

    #: Heading fields declared `type: string`; dated fields render through a
    #: manifest-owned format, so their raw value is not what reaches the heading.
    heading_string_fields: tuple[str, ...]
    separator: str
    note_field: str | None
    note_open: str | None
    note_close: str | None
    container_field: str
    child_fields: tuple[str, ...]
    delimiter: str


def log_grammar_tokens(
    manifest: collections.CollectionManifest,
) -> LogGrammarTokens | None:
    """Return the log grammar's reserved tokens, or None if it does not parse.

    An unparseable descriptor is a manifest fault, not a candidate fault, so it
    is left to the render layer to refuse rather than reported against a field.
    """
    if manifest.storage.strategy != "markdown-log":
        return None
    heading = manifest.storage.descriptor.get("item_heading")
    if not isinstance(heading, Mapping):
        return None
    try:
        grammar = _heading_grammar(heading)
        _prefix, delimiter, fields, container = _child_grammar(
            manifest.storage.descriptor.get("child_rows"), manifest.schema
        )
    except collections.CollectionError:
        return None
    note = grammar.note
    return LogGrammarTokens(
        heading_string_fields=tuple(
            field.name for field in grammar.fields if field.type == "string"
        ),
        separator=grammar.separator,
        note_field=note.field if note is not None else None,
        note_open=note.open if note is not None else None,
        note_close=note.close if note is not None else None,
        container_field=container,
        child_fields=fields,
        delimiter=delimiter,
    )


def _heading_grammar(value: Mapping[str, Any]) -> _HeadingGrammar:
    if set(value) != {"level", "fields", "separator", "note"} and set(value) != {
        "level",
        "fields",
        "separator",
    }:
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "item heading grammar has unknown keys"
        )
    level = value.get("level")
    fields_value = value.get("fields")
    separator = value.get("separator")
    if (
        type(level) is not int
        or not 1 <= level <= 6
        or not isinstance(fields_value, Sequence)
        or isinstance(fields_value, (str, bytes))
    ):
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "item heading grammar is invalid"
        )
    if (
        not 1 <= len(fields_value) <= _MAX_HEADING_FIELDS
        or not isinstance(separator, str)
        or not _bounded_literal(separator)
    ):
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "item heading grammar is invalid"
        )
    fields: list[_HeadingField] = []
    names: set[str] = set()
    for item in fields_value:
        if not isinstance(item, Mapping) or set(item) - {"name", "type", "format"}:
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "item heading field is invalid"
            )
        name, type_name, format_value = item.get("name"), item.get("type"), item.get("format")
        if (
            not isinstance(name, str)
            or not _bounded_literal(name)
            or name in names
            or type_name not in {"string", "date", "datetime"}
        ):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "item heading field is invalid"
            )
        if type_name == "string":
            if format_value is not None:
                raise collections.CollectionError(
                    "INVALID_STORAGE_DESCRIPTOR", "string heading field cannot have a format"
                )
        elif not isinstance(format_value, str) or not _bounded_literal(format_value):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "dated heading field needs a format"
            )
        names.add(name)
        fields.append(_HeadingField(name, type_name, format_value))
    note_value = value.get("note")
    note: _HeadingNote | None = None
    if note_value is not None:
        if not isinstance(note_value, Mapping) or set(note_value) != {"field", "open", "close"}:
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "heading note grammar is invalid"
            )
        field_name, opening, closing = (
            note_value.get("field"),
            note_value.get("open"),
            note_value.get("close"),
        )
        if (
            not isinstance(field_name, str)
            or not _bounded_literal(field_name)
            or field_name in names
            or not isinstance(opening, str)
            or not _bounded_literal(opening)
            or not isinstance(closing, str)
            or not _bounded_literal(closing)
        ):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "heading note grammar is invalid"
            )
        note = _HeadingNote(field_name, opening, closing)
    return _HeadingGrammar(level, tuple(fields), separator, note)


def log_row_is_readable(manifest: collections.CollectionManifest, values: Mapping[str, Any]) -> bool:
    """Whether the log's own reader finds one record in the block that ``render_markdown_log_item`` makes from ``values``.

    The values that it reads may differ: a title keeps no outer spaces, and a note in it is split off. A block that
    cannot be made at all, or a log that is declared wrongly, is left to its own refusal.
    """
    descriptor = manifest.storage.descriptor
    heading, section = descriptor.get("item_heading"), descriptor.get("section")
    if not isinstance(heading, Mapping) or not isinstance(section, Mapping):
        return True
    grammar = _heading_grammar(heading)
    try:
        derived = _status_values(descriptor, values.get(grammar.note.field) if grammar.note else None)
        block = render_markdown_log_item(manifest, {**values, **derived}, PROBE_ITEM_KEY, "\n")
        log = f"{'#' * section['level']} {section['title']}\n\n{block}"
    except (collections.CollectionError, ValueError, KeyError, TypeError):
        return True
    try:
        read = MarkdownLogAdapter(Path(), manifest).read_bytes(log.encode("utf-8"))
    except collections.CollectionError as error:
        # A list that declares its log wrongly is refused by that name where the file is read, not for this row.
        return error.code == "INVALID_STORAGE_DESCRIPTOR"
    return [record.identity.key for record in read.records] == [PROBE_ITEM_KEY]


def _bounded_literal(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value.encode("utf-8")) <= _MAX_GRAMMAR_LITERAL_BYTES


def _log_values(title: str, grammar: _HeadingGrammar) -> dict[str, Any] | None:
    core = title
    values: dict[str, Any] = {}
    if grammar.note is not None:
        note = grammar.note
        if core.endswith(note.close):
            opening = core.rfind(note.open, 0, len(core) - len(note.close))
            if opening < 0:
                return None
            note_value = core[opening + len(note.open) : -len(note.close)].strip()
            if not note_value:
                return None
            values[note.field] = note_value
            core = core[:opening]
        else:
            values[note.field] = None
    parts = [part.strip() for part in core.split(grammar.separator)]
    if len(parts) != len(grammar.fields) or any(not part for part in parts):
        return None
    for heading_field, part in zip(grammar.fields, parts, strict=True):
        if heading_field.type == "string":
            values[heading_field.name] = part
            continue
        try:
            parsed = dt.datetime.strptime(part, heading_field.format or "")
        except ValueError:
            return None
        values[heading_field.name] = (
            parsed.date().isoformat() if heading_field.type == "date" else parsed.isoformat()
        )
    return values


def _status_values(descriptor: Mapping[str, Any], note: object) -> dict[str, Any]:
    defaults = descriptor.get("defaults", {})
    rules = descriptor.get("note_rules", [])
    if (
        not isinstance(defaults, Mapping)
        or not isinstance(rules, Sequence)
        or isinstance(rules, (str, bytes))
    ):
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "record status rules are invalid"
        )
    if len(defaults) > _MAX_HEADING_FIELDS or len(rules) > _MAX_NOTE_RULES:
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "record status rules exceed the limit"
        )
    values = dict(defaults)
    for rule in rules:
        if not isinstance(rule, Mapping) or set(rule) != {"equals", "values"}:
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "record status rule is invalid"
            )
        expected, replacements = rule.get("equals"), rule.get("values")
        if (
            not _bounded_literal(expected)
            or not isinstance(replacements, Mapping)
            or len(replacements) > _MAX_HEADING_FIELDS
        ):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "record status rule is invalid"
            )
        for name in replacements:
            if not isinstance(name, str) or not _bounded_literal(name) or name in _SYSTEM_FIELDS:
                raise collections.CollectionError(
                    "INVALID_STORAGE_DESCRIPTOR", "record status rule is invalid"
                )
        if note == expected:
            values.update(replacements)
    return values


def _child_grammar(
    value: object, schema: collections.ItemSchema
) -> tuple[str, str, tuple[str, ...], str]:
    if not isinstance(value, Mapping) or set(value) != {
        "prefix",
        "delimiter",
        "fields",
        "container_field",
    }:
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "child row grammar is invalid"
        )
    prefix, delimiter, raw_fields, container_field = (
        value.get("prefix"),
        value.get("delimiter"),
        value.get("fields"),
        value.get("container_field"),
    )
    if (
        not isinstance(prefix, str)
        or not _bounded_inline_literal(prefix)
        or not isinstance(delimiter, str)
        or not _bounded_inline_literal(delimiter)
    ):
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "child row grammar is invalid"
        )
    if not isinstance(raw_fields, Sequence) or isinstance(raw_fields, (str, bytes)):
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "child row fields are invalid"
        )
    if not 1 <= len(raw_fields) <= _MAX_CHILD_FIELDS:
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "child row fields are invalid"
        )
    fields: list[str] = []
    for name in raw_fields:
        if (
            not isinstance(name, str)
            or not _bounded_inline_literal(name)
            or name in fields
            or name in _SYSTEM_FIELDS
        ):
            raise collections.CollectionError(
                "INVALID_STORAGE_DESCRIPTOR", "child row fields are invalid"
            )
        fields.append(name)
    container_spec = (
        schema.fields.get(container_field) if isinstance(container_field, str) else None
    )
    if (
        not isinstance(container_field, str)
        or not _bounded_inline_literal(container_field)
        or container_field in _SYSTEM_FIELDS
        or container_spec is None
        or container_spec.type != "array"
        or container_spec.items is None
        or container_spec.items.type != "object"
    ):
        raise collections.CollectionError(
            "INVALID_STORAGE_DESCRIPTOR", "child row container field is invalid"
        )
    return prefix, delimiter, tuple(fields), container_field


def _bounded_inline_literal(value: object) -> bool:
    return (
        isinstance(value, str)
        and _bounded_literal(value)
        and "\r" not in value
        and "\n" not in value
    )


def _child_rows(
    block: bytes,
    block_start: int,
    prefix: str,
    delimiter: str,
    fields: tuple[str, ...],
    remaining: int,
) -> tuple[ChildRow, ...]:
    rows: list[ChildRow] = []
    offset = block_start
    fence: tuple[bytes, int] | None = None
    for raw in _budgeted_log_lines(block):
        try:
            line = raw.decode("utf-8").strip()
        except UnicodeDecodeError as error:
            raise collections.CollectionError(
                "INVALID_RECORD_SOURCE", "markdown log is not UTF-8"
            ) from error
        if fence is not None:
            if _closes_fence(raw, fence):
                fence = None
        elif (opened := _opens_fence(raw)) is not None:
            fence = opened
        elif line.startswith(prefix):
            values = [part.strip() for part in line[len(prefix) :].split(delimiter)]
            if len(values) == len(fields):
                if len(rows) >= remaining:
                    raise collections.CollectionError(
                        "RECORD_CHILD_ROW_LIMIT", "markdown log has too many child rows"
                    )
                rows.append(
                    ChildRow(
                        dict(zip(fields, values, strict=True)),
                        SourceSpan(offset, offset + len(raw)),
                    )
                )
        offset += len(raw)
    return tuple(rows)


def _marker_outside_fences(block: bytes) -> re.Match[bytes] | None:
    fence: tuple[bytes, int] | None = None
    marker: re.Match[bytes] | None = None
    seen_content = False
    lines = _budgeted_log_lines(block)
    next(lines, None)
    for raw in lines:
        if fence is not None:
            if _closes_fence(raw, fence):
                fence = None
            continue
        if (opened := _opens_fence(raw)) is not None:
            seen_content = True
            fence = opened
            continue
        if not raw.strip():
            continue
        match = _MARKER.fullmatch(raw.strip())
        if match is not None and not seen_content and marker is None:
            marker = match
            seen_content = True
            continue
        if match is not None:
            raise collections.CollectionError(
                "INVALID_RECORD_MARKER", "record marker must be unique and first"
            )
        seen_content = True
    return marker


def _first_content_offset(data: bytes, start: int, end: int) -> int:
    match = re.search(rb"[^\r\n]", data[start:end])
    return start + match.start() if match else end


def _read_bounded(path: Path, limit: int, kind: str) -> bytes:
    try:
        if path.stat().st_size > limit:
            raise collections.CollectionError(
                "RECORD_SOURCE_TOO_LARGE", f"{kind} exceeds the byte limit"
            )
        with path.open("rb") as handle:
            data = handle.read(limit + 1)
    except collections.CollectionError:
        raise
    except OSError as error:
        raise collections.CollectionError(
            "SOURCE_NOT_FOUND", "canonical source could not be read"
        ) from error
    if len(data) > limit:
        raise collections.CollectionError(
            "RECORD_SOURCE_TOO_LARGE", f"{kind} exceeds the byte limit"
        )
    return data


def _decode_item_bytes(data: bytes) -> str:
    bom = b"\xef\xbb\xbf"
    if data.startswith(bom + bom):
        raise collections.CollectionError(
            "INVALID_RECORD_ITEM", "record item has multiple UTF-8 BOMs"
        )
    try:
        return data[len(bom) :].decode("utf-8") if data.startswith(bom) else data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise collections.CollectionError(
            "INVALID_RECORD_ITEM", "record item is not UTF-8"
        ) from error


def _mark_ambiguous(
    records: list[Record],
) -> tuple[list[Record], tuple[collections.CollectionDiagnostic, ...]]:
    counts: dict[str, int] = {}
    inferred_keys: set[str] = set()
    for record in records:
        request_budget.checkpoint()
        key = record.identity.key
        counts[key] = counts.get(key, 0) + 1
        if record.identity.inferred:
            inferred_keys.add(key)
    ambiguous = {key for key, count in counts.items() if count > 1}
    diagnostics = tuple(
        collections.CollectionDiagnostic(
            "AMBIGUOUS_RECORD_KEY" if key in inferred_keys else "DUPLICATE_RECORD_ID",
            "legacy natural key is not unique" if key in inferred_keys else "explicit record key is duplicated",
        )
        for key in sorted(ambiguous)
    )
    return [
        Record(
            identity=record.identity,
            values=record.values,
            source=record.source,
            span=record.span,
            body=record.body,
            children=record.children,
            ambiguous=record.identity.key in ambiguous,
        )
        for record in records
    ], diagnostics


def _snapshot(versions: list[tuple[str, str]]) -> str:
    payload = json.dumps(versions, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _json_value(value: Any) -> Any:
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return value


def _schema_values(
    values: dict[str, Any], manifest: collections.CollectionManifest
) -> dict[str, Any]:
    for name, spec in manifest.schema.fields.items():
        value = values.get(name)
        if isinstance(value, str) and spec.type == "integer" and value:
            try:
                values[name] = int(value)
            except (ValueError, OverflowError) as error:
                raise collections.CollectionError(
                    "INVALID_DATASET_FIELD", f"invalid integer dataset field: {name}"
                ) from error
        elif isinstance(value, str) and spec.type == "number" and value:
            try:
                parsed = float(value)
            except (ValueError, OverflowError) as error:
                raise collections.CollectionError(
                    "INVALID_DATASET_FIELD", f"invalid number dataset field: {name}"
                ) from error
            if not math.isfinite(parsed):
                raise collections.CollectionError(
                    "INVALID_DATASET_FIELD", f"invalid number dataset field: {name}"
                )
            values[name] = parsed
    return values


def _safe_presentation_values(
    values: Mapping[str, Any],
    manifest: collections.CollectionManifest,
    project_child_value: Callable[[Any, collections.RecordPresentationColumn], Any] | None,
) -> dict[str, Any]:
    """Apply the declared child allowlist before any query operation can observe it."""
    result = dict(values)
    for table in manifest.child_tables:
        rows = _presentation_table_rows(manifest, values, table)
        safe_rows: list[dict[str, Any]] = []
        for index, row in enumerate(rows):
            child = _presentation_child(row, table, index)
            if project_child_value is not None:
                for column in table.columns:
                    projected = project_child_value(child[column.field], column)
                    if (
                        column.type == "link"
                        and child[column.field] is not None
                        and projected is None
                    ):
                        child.pop(column.field)
                    else:
                        child[column.field] = projected
            safe_rows.append(child)
        result[table.field] = safe_rows
    return result


def expanded_child(manifest: collections.CollectionManifest, query: Mapping[str, Any]) -> str | None:
    """The child field whose rows `query` expands into reply rows, else None; it raises a refused expansion's error."""
    return _resolve_child_selector(manifest, bool(query.get("expand_children")), query.get("expand_child"))


def _resolve_child_selector(
    manifest: collections.CollectionManifest, expand_children: bool, expand_child: str | None
) -> str | None:
    if expand_children and expand_child is not None:
        raise collections.CollectionError(
            "INVALID_RECORD_QUERY", "use expand_child or expand_children, not both"
        )
    if expand_child is not None:
        if type(expand_child) is not str or not expand_child:
            raise collections.CollectionError(
                "INVALID_RECORD_QUERY", "expand_child must name a declared child field"
            )
        if manifest.storage.item_rows:
            if expand_child not in {table.field for table in manifest.child_tables}:
                raise collections.CollectionError(
                    "INVALID_RECORD_QUERY", "expand_child is not a declared presentation table"
                )
            return expand_child
        if manifest.storage.strategy == "markdown-log":
            descriptor = manifest.storage.descriptor.get("child_rows")
            if (
                isinstance(descriptor, Mapping)
                and descriptor.get("container_field") == expand_child
                and expand_child in manifest.schema.fields
            ):
                return expand_child
        raise collections.CollectionError(
            "INVALID_RECORD_QUERY", "expand_child is not available for this collection"
        )
    if not expand_children:
        return None
    if manifest.storage.item_rows:
        tables = manifest.child_tables
        if len(tables) != 1:
            if tables:
                raise collections.CollectionError(
                    "INVALID_RECORD_QUERY",
                    "expand_children needs one unambiguous child table",
                    {"selectors": sorted(table.field for table in tables)},
                )
            raise collections.CollectionError(
                "INVALID_RECORD_QUERY", "expand_children needs one unambiguous child table"
            )
        return tables[0].field
    if manifest.storage.strategy == "markdown-log":
        descriptor = manifest.storage.descriptor.get("child_rows")
        container = descriptor.get("container_field") if isinstance(descriptor, Mapping) else None
        # The container is a schema field, so a field plan that withholds it leaves no eligible child.
        if type(container) is str and container in manifest.schema.fields:
            return container
    raise collections.CollectionError(
        "INVALID_RECORD_QUERY", "expand_children has no eligible child field"
    )


def query_columns(manifest: collections.CollectionManifest) -> list[str]:
    """The top-level columns a query on this manifest may name: its fields and system columns."""
    profile = profile_for(manifest.semantic_profile)
    return sorted(
        set(manifest.schema.fields)
        | {
            "collection_id",
            profile.item_id_property,
            "item_version",
            "inferred",
            "ambiguous",
            "parent_record_id",
        }
    )


def _emitted_link_filters(manifest: collections.CollectionManifest, filters: list[dict] | None) -> list[dict] | None:
    """`filters` with each value on a link field, or on a field that holds a reference to another item, in the scheme
    a projected row shows (`context_refs.emitted`).

    A link projection emits every ref in the current scheme, so a filter that names a page or an item in the old
    scheme, such as one a saved view kept, still matches the rows that name it.
    """
    from .collection_store.types import reference_fields

    if not filters:
        return filters
    references = reference_fields(manifest)

    def spec_of(column: object) -> collections.FieldSpec | None:
        if type(column) is not str:
            return None
        spec: collections.FieldSpec | None = None
        for part in column.split("."):
            holder = manifest.schema.fields if spec is None else spec.properties
            spec = holder.get(part)
            while spec is not None and spec.type == "array" and spec.items is not None:
                spec = spec.items
            if spec is None:
                return None
        return spec

    shaped = []
    for item in filters:
        spec = spec_of(item.get("column")) if isinstance(item, Mapping) else None
        names_ref = spec is not None and (spec.type == "link" or item.get("column") in references)
        shaped.append({**item, "value": context_refs.emitted_values(item["value"])}
                      if names_ref and "value" in item else item)
    return shaped


def _bounded_column(manifest: collections.CollectionManifest, selected_child: str | None) -> str:
    """The column that date bounds read when the query names none: `date` where it is declared, else the only date field.

    The declaration decides, never a row. An expanded child field leaves its rows, which hold its columns instead. A
    field with a time of day is only offered: a last day given without a time would leave out the rows of that day.
    """
    kinds = {name: spec.type for name, spec in manifest.schema.fields.items() if name != selected_child}
    for name in collections._saved_view_child_shapes(manifest.storage, manifest.child_tables).get(selected_child, ()):
        kinds.setdefault(name, None)
    for table in manifest.child_tables:
        if table.field == selected_child:
            kinds |= {column.field: column.type for column in table.columns}
    dates = [name for name, kind in kinds.items() if kind == "date"]
    if DEFAULT_DATE_COLUMN in kinds or len(dates) == 1:
        return DEFAULT_DATE_COLUMN if DEFAULT_DATE_COLUMN in kinds else dates[0]
    offered = sorted(name for name, kind in kinds.items() if kind in ("date", "datetime"))
    raise collections.CollectionError("INVALID_RECORD_QUERY", (
        "date_from and date_to do not say which field they bound: name one in date_column, out of "
        f"{collections.listed_within(offered)}" if offered else
        "date_from and date_to need a date field, and this collection declares none: leave them out, or name in "
        "date_column the field that holds the dates"))


def _validate_query_projection_fields(
    manifest: collections.CollectionManifest,
    *,
    selected_child: str | None,
    filters: list[dict] | None,
    columns: list[str] | None,
    sort_by: str | None,
    aggregate: str | None,
    date_column: str | None,
    typed_follows: bool = False,
) -> None:
    """Refuse undeclared fields, and a path through a declared reference, before canonical rows enter query machinery.

    ``typed_follows`` marks a plain query, whose question a typed query can also answer. A timeline or the read
    of one row has no such query.
    """
    allowed = collections._saved_view_selected_fields(
        set(query_columns(manifest)),
        collections._saved_view_child_shapes(manifest.storage, manifest.child_tables),
        selected_child,
    )

    requested: list[object] = []
    if filters is not None:
        requested.extend(
            item.get("column") if isinstance(item, Mapping) else None for item in filters
        )
    if columns is not None:
        requested.extend(columns)
    requested.extend((sort_by, date_column))
    if aggregate is not None and aggregate != "count" and ":" in aggregate:
        requested.append(aggregate.split(":", 1)[1].strip())
    for raw in requested:
        if raw is None:
            continue
        if type(raw) is not str or not raw or raw.split(".", 1)[0] not in allowed:
            raise undeclared_field(raw if type(raw) is str else type(raw).__name__)
    # After every name passed, so a withheld name still reads as an absent one whichever argument holds it.
    for raw in requested:
        if type(raw) is str and "." in raw:
            _refuse_a_link_path(manifest, raw, typed_follows=typed_follows)


def undeclared_field(name: str) -> collections.CollectionError:
    """The refusal of a query that names a field which the collection does not declare."""
    return collections.CollectionError(
        "INVALID_RECORD_QUERY_FIELD", f"query field {name[:64]!r} is not available in the safe projection")


def _refuse_a_link_path(manifest: collections.CollectionManifest, raw: str, *, typed_follows: bool) -> None:
    """Refuse a filter, sort or column that names a path through a declared reference.

    Only a path that starts with a declared reference's own name is refused; any other dotted path meets the
    checks it always met. These reads take the row alone, so they cannot follow the link; a plain query fails
    after it has started, as a busy store. The typed query follows it, so a plain query's refusal shows that call
    and the shapes it takes. The call holds no text of the request: the layers above cut a message and collapse
    its white space, and a call built from the request can then ask another question.
    """
    from . import capabilities

    link = next((found for found in collections.declared_references(manifest.schema)
                 if raw.startswith(f"{found.dotted}.")), None)
    if link is None:
        return
    # A cut name would read as a real one, and the whole text must fit the 512 bytes of a Planning message.
    named = repr(link.dotted) if len(link.dotted.encode()) <= 64 else "a field that this read names"
    reason = f"{named} is a link to another row, and this read takes the row's own fields"
    if not typed_follows:
        raise collections.CollectionError(
            "INVALID_RECORD_QUERY_FIELD", f"{reason}. Read the linked row in its own collection", {"link": link.dotted})
    typed = capabilities.active_call_text("record_memory", {
        "action": "query", "collection": manifest.collection_id, "query": {"version": 1, "page": {"limit": 20}}})
    takes = ("It takes the link's name in related, which lists the linked rows. It does not filter, sort or select by their fields"
             if link.many else
             "It takes the path in select: [path], where: {all: [{field: path, op: eq, value: ...}]} "
             "and order_by: [{field: path, direction: asc}]")
    lifecycle = " and reads plans of every lifecycle" if manifest.semantic_profile == "planning" else ""
    raise collections.CollectionError(
        "INVALID_RECORD_QUERY_FIELD", f"{reason}. A typed query follows the link{lifecycle}: {typed}. {takes}",
        {"link": link.dotted})


def _enforce_selected_child_cap(
    records: tuple[Record, ...],
    selected_child: str | None,
    manifest: collections.CollectionManifest,
) -> None:
    """Count selected arrays only; never project a child before the global cap holds."""
    if selected_child is None:
        return
    presentation_table = next(
        (table for table in manifest.child_tables if table.field == selected_child), None
    )
    total = 0
    for record in records:
        if presentation_table is not None:
            values = _presentation_table_rows(manifest, record.values, presentation_table)
            total += len(values)
        elif record.children and selected_child not in record.values:
            total += len(record.children)
        else:
            values = record.values.get(selected_child)
            if not isinstance(values, list):
                raise collections.CollectionError(
                    "UNRENDERABLE_RECORD_PRESENTATION",
                    f"selected child field '{selected_child}' must be an array",
                    {"field": selected_child},
                )
            total += len(values)
        if total > _MAX_CHILD_ROWS:
            raise collections.CollectionError(
                "RECORD_CHILD_LIMIT", "expanded child rows exceed the hard limit"
            )


def _query_rows(
    records: tuple[Record, ...],
    expand_children: bool,
    *,
    selected_child: str | None,
    include_item_version: bool,
    item_id_property: str = "record_id",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for record in records:
        system = {
            "collection_id": record.identity.collection_id,
            item_id_property: record.identity.key,
            "inferred": record.identity.inferred,
            "ambiguous": record.ambiguous,
        }
        if include_item_version:
            system["item_version"] = record.source.hash
        base = {**record.values, **system}
        if selected_child is not None:
            children: Any
            if record.children and selected_child not in record.values:
                children = [child.values for child in record.children]
            else:
                children = record.values.get(selected_child)
            if not isinstance(children, list):
                raise collections.CollectionError(
                    "UNRENDERABLE_RECORD_PRESENTATION", "selected child field is not an array"
                )
            if len(rows) + len(children) > _MAX_CHILD_ROWS:
                raise collections.CollectionError(
                    "RECORD_CHILD_LIMIT", "expanded child rows exceed the hard limit"
                )
            parent = {name: value for name, value in base.items() if name != selected_child}
            if set(parent) & _EXPANDED_METADATA_FIELDS:
                raise collections.CollectionError(
                    "INVALID_RECORD_QUERY", "parent fields collide with expanded child metadata"
                )
            for index, child in enumerate(children):
                child_values = child if isinstance(child, Mapping) else None
                if child_values is None or set(child_values) & set(parent):
                    raise collections.CollectionError(
                        "INVALID_RECORD_QUERY", "child fields collide with parent fields"
                    )
                rows.append(
                    {
                        **parent,
                        **child_values,
                        "parent_record_id": record.identity.key,
                        "child_field": selected_child,
                        "child_index": index,
                    }
                )
        else:
            rows.append(base)
    return rows


def _encode_continuation(payload: dict[str, Any]) -> str:
    """Encode an integrity checksum, not an authority token.

    Each request reloads the canonical snapshot and re-evaluates governance, so
    a cursor cannot grant access or bypass current policy.
    """
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode(
        "utf-8"
    )
    if len(raw) > _MAX_TOKEN_PAYLOAD_BYTES:
        raise collections.CollectionError(
            "INVALID_RECORD_CONTINUATION", "query continuation is too large"
        )
    compact = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    # The terminal egress scrubber deliberately treats long mixed-case
    # alphanumeric runs as possible credentials. Continuations are opaque,
    # round-tripping product identifiers, so bound every run below that
    # heuristic without weakening the scrubber or changing the signed bytes.
    encoded = scrubber.in_segments(compact, _CURSOR_CHUNK_CHARS)
    checksum = hashlib.sha256(_CURSOR_DOMAIN + raw).hexdigest()
    token = f"{_CURSOR_VERSION}.{encoded}.{checksum}"
    if len(token.encode("utf-8")) > _MAX_TOKEN_ENVELOPE_BYTES:
        raise collections.CollectionError(
            "INVALID_RECORD_CONTINUATION", "query continuation is too large"
        )
    return token


def _decode_continuation(value: str) -> dict[str, Any]:
    if len(value.encode("utf-8")) > _MAX_TOKEN_ENVELOPE_BYTES or value.count(".") != 2:
        raise collections.CollectionError("INVALID_RECORD_CONTINUATION", "continuation is invalid")
    try:
        version, encoded, checksum = value.split(".", 2)
        if version != _CURSOR_VERSION or len(checksum) != 64:
            raise ValueError
        chunks = encoded.split("~")
        if not encoded or re.fullmatch(r"[A-Za-z0-9_~-]+", encoded) is None:
            raise ValueError
        if len(chunks) > 1 and (
            any(not chunk or len(chunk) > _CURSOR_CHUNK_CHARS for chunk in chunks)
            or any(len(chunk) != _CURSOR_CHUNK_CHARS for chunk in chunks[:-1])
        ):
            raise ValueError
        compact = "".join(chunks)
        padded = compact + "=" * (-len(compact) % 4)
        raw = base64.b64decode(padded, altchars=b"-_", validate=True)
        if len(raw) > _MAX_TOKEN_PAYLOAD_BYTES:
            raise ValueError
        expected = hashlib.sha256(_CURSOR_DOMAIN + raw).hexdigest()
        if checksum != expected:
            raise ValueError
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise collections.CollectionError(
            "INVALID_RECORD_CONTINUATION", "continuation is invalid"
        ) from error
    if (
        not isinstance(payload, dict)
        or type(payload.get("offset")) is not int
        or payload["offset"] < 0
    ):
        raise collections.CollectionError("INVALID_RECORD_CONTINUATION", "continuation is invalid")
    return payload


def flat_cursor_query(fingerprint: str) -> dict[str, str]:
    """The query identity that a flat page's continuation binds to: its fingerprint, never the raw query."""
    return {"qfp": fingerprint}


def mint_flat_continuation(
    collection_id: str,
    snapshot: str,
    fingerprint: str,
    offset: int,
    fragment: tuple[int, str] | None = None,
) -> str:
    """The continuation of a flat page: the next row's offset, and a fragment's offset and row digest if one is mid-row."""
    payload: dict[str, Any] = {
        "collection_id": collection_id,
        "snapshot": snapshot,
        "query": flat_cursor_query(fingerprint),
        "offset": offset,
    }
    if fragment is not None:
        payload["frag"] = {"at": fragment[0], "sha256": fragment[1]}
    return _encode_continuation(payload)


def resume_point(continuation: str, *, collection_id: str, fingerprint: str) -> tuple[int, str]:
    """The offset and snapshot of a continuation that `mint_flat_continuation` issued for this query of this
    collection; any other is refused."""
    token = _decode_continuation(continuation)
    if (token.get("collection_id") != collection_id or not isinstance(token.get("snapshot"), str)
            or not _continuation_query_matches(token.get("query"), flat_cursor_query(fingerprint))):
        raise collections.CollectionError("INVALID_RECORD_CONTINUATION", "continuation does not match query")
    return token["offset"], token["snapshot"]


def flat_resume(continuation: str | None) -> record_page.FragmentRequest | None:
    """The fragment progress a flat continuation carries, or None when it resumes at a row boundary."""
    if not continuation:
        return None
    fragment = _decode_continuation(continuation).get("frag")
    if fragment is None:
        return None
    if (
        not isinstance(fragment, Mapping)
        or set(fragment) != {"at", "sha256"}
        or type(fragment["at"]) is not int
        or fragment["at"] < 0
        or not isinstance(fragment["sha256"], str)
        # A shape check of a SHA-256 hex digest (a fixed format), not a reading of any word.
        or re.fullmatch(r"[0-9a-f]{64}", fragment["sha256"]) is None
    ):
        raise collections.CollectionError("INVALID_RECORD_CONTINUATION", "continuation is invalid")
    return record_page.FragmentRequest(start=fragment["at"], digest=fragment["sha256"])


def validate_continuation(
    value: str, *, collection_id: str, snapshot: str, query: Mapping[str, Any]
) -> bool:
    """Validate a bounded v1 continuation without treating it as trusted output."""
    try:
        payload = _decode_continuation(value)
    except collections.CollectionError:
        return False
    return (
        payload.get("collection_id") == collection_id
        and payload.get("snapshot") == snapshot
        and _continuation_query_matches(payload.get("query"), query)
        and type(payload.get("offset")) is int
        and payload["offset"] >= 0
    )


def _continuation_query_matches(value: Any, expected: Mapping[str, Any]) -> bool:
    """Compare v1 query identity with the one additive optional-field migration."""
    if not isinstance(value, Mapping):
        return False
    candidate = dict(value)
    if expected.get("expand_child") is None and "expand_child" in expected:
        candidate.setdefault("expand_child", None)
    return candidate == expected


def _render_query(
    result: query_data.QueryDataResult,
    collection_id: str,
    snapshot: str,
    query: Mapping[str, Any],
    source_versions: tuple[collections.SourceVersion, ...],
    output_format: str,
) -> str:
    generated_at = dt.datetime.now(tz=dt.UTC).isoformat().replace("+00:00", "Z")
    query_json = vault.yaml_json(query, sort_keys=True, separators=(",", ":"))
    source_hashes = {version.path: version.hash for version in source_versions}
    if output_format == "json":
        return json.dumps(
            {
                "collection_id": collection_id,
                "query": query,
                "snapshot": snapshot,
                "source_hashes": source_hashes,
                "generated_at": generated_at,
                "derived": True,
                "rows": result.rows,
                "aggregate": result.aggregate,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if output_format == "markdown":
        lines = [
            "---",
            f"collection_id: {collection_id}",
            f"snapshot: {snapshot}",
            "source_hashes: " + vault.yaml_json(source_hashes, sort_keys=True),
            f"query: {query_json}",
            f"generated_at: {generated_at}",
            "derived: true",
            "---",
            "",
        ]
        if result.columns:
            lines.extend(
                [
                    "| " + " | ".join(result.columns) + " |",
                    "| " + " | ".join("---" for _ in result.columns) + " |",
                ]
            )
            lines.extend(
                "| " + " | ".join(str(row.get(column, "")) for column in result.columns) + " |"
                for row in result.rows
            )
        if result.aggregate is not None:
            lines.extend(
                [
                    "",
                    "## Aggregate",
                    "",
                    "```json",
                    json.dumps(result.aggregate, ensure_ascii=False),
                    "```",
                ]
            )
        return "\n".join(lines) + "\n"
    if output_format == "csv":
        output: list[str] = [
            f"# collection_id: {collection_id}\n",
            f"# snapshot: {snapshot}\n",
            "# source_hashes: "
            + json.dumps(source_hashes, ensure_ascii=False, sort_keys=True)
            + "\n",
            f"# query: {query_json}\n",
            f"# generated_at: {generated_at}\n",
            "# derived: true\n",
        ]

        class _Writer:
            def write(self, value: str) -> int:
                output.append(value)
                return len(value)

        if result.aggregate is not None:
            output.append("aggregate\n")
            output.append(json.dumps(result.aggregate, ensure_ascii=False) + "\n")
        else:
            writer = csv.DictWriter(_Writer(), fieldnames=result.columns, lineterminator="\n")
            writer.writeheader()
            writer.writerows(result.rows)
        return "".join(output)
    raise collections.CollectionError(
        "INVALID_QUERY_OUTPUT", "output format must be json, markdown, or csv"
    )


def render_query_result(result: RecordQueryResult, *, output_format: str) -> str:
    """Render a typed Records query result without trusting a prior rendering."""
    columns = list(result.columns)
    if not columns:
        columns = list(dict.fromkeys(key for row in result.rows for key in row))
    return _render_query(
        query_data.QueryDataResult(
            path="",
            format="",
            total_rows=result.total_matched,
            total_matched=result.total_matched,
            returned=result.returned,
            columns=columns,
            rows=result.rows,
            aggregate=result.aggregate,
            truncated=result.truncated,
        ),
        result.collection_id,
        result.snapshot,
        {**result.query, **({"view": result.view} if result.view is not None else {})},
        result.source_versions,
        output_format,
    )
