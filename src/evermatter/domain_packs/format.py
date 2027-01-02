"""Pack format 1: read a folder or a zip into a validated, in-memory pack.

A pack is a folder or a zip whose root holds ``pack.yaml``. Reading never writes: it gathers every file under the
pack bounds, parses ``pack.yaml`` and each part file, and checks symbols. What needs the vault (collisions, the
reference-target shape of a stored collection, the registries) is the plan's job, not the reader's.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from .. import (
    archive_members,
    collection_profiles,
    collection_refs,
    knowledge_packs,
    memory_refs,
    page_lineage,
    record_formats,
    reserved_paths,
    vault,
    vault_skills,
    vocabulary,
)
from .. import structured_collections as collections
from ..vocabulary import registry as registry_module
from . import symbols, yaml_text
from .errors import PackError

FORMAT_VERSION = 1
PACK_FILE = "pack.yaml"
MAX_TITLE = 80
README = "README.md"

MAX_PARTS = 64
#: Each installed skill can require a governed page write every time the owner switches a pack.
MAX_SKILL_PARTS = 12
#: The page writer parses a skill's frontmatter again on a status change.
MAX_SKILL_FRONTMATTER_BYTES = 4 * 1024
MAX_PART_BYTES = 256 * 1024
#: Preview and confirmation both parse the entire pack, including its YAML.
MAX_TOTAL_BYTES = 1024 * 1024
MAX_ENTRIES = 256
# The bounds as messages spell them, so a changed bound changes the message with it.
_TOTAL_MIB = f"{MAX_TOTAL_BYTES // (1024 * 1024)} MiB"
_PART_KIB = f"{MAX_PART_BYTES // 1024} KiB"
#: A zip of at most MAX_TOTAL_BYTES of content, stored or deflated, plus its directory.
MAX_ZIP_BYTES = MAX_TOTAL_BYTES + MAX_ENTRIES * 1024

# The three part kinds are a closed set that pack format 1 fixes; code implements each one (not a vault vocabulary).
KIND_COLLECTION = "collection"
KIND_SKILL = "skill"
KIND_VOCABULARY = "vocabulary"
KINDS = (KIND_COLLECTION, KIND_SKILL, KIND_VOCABULARY)  # nosemgrep: ep-word-set -- the closed part kinds of pack format 1.

#: The one verb a vocabulary part holds; the registry's delta grammar fixes the name.
UPSERT = "upsert"

# Keys the system writes into a page or a manifest: identity (both spellings `memory_refs` reads), page lineage, the
# created and updated times, each profile's audit head and the view stamp, all read from their owners. A pack never
# carries them, because the target vault assigns them.
SYSTEM_KEYS = frozenset({*memory_refs.IDENTITY_KEYS, *page_lineage.FIELDS, vault.CREATED_FIELD, vault.UPDATED_FIELD,
                         *(profile.manifest_audit_property for profile in collection_profiles.PROFILES.values()),
                         *record_formats.VIEW_STAMP_FIELDS})
#: The key a collection manifest uses for storage: the target vault decides it, so a pack never declares it.
STORAGE_KEY = "storage"
#: Keys only a stored row carries, so a part file that holds one is a row and no manifest. The record format fixes them.
ROW_KEYS = frozenset({collection_profiles.RECORDS_PROFILE.item_id_property, collection_refs.ITEM_VERSION_COLUMN,
                      record_formats.COLLECTION_ID_FIELD})
SKILL_FILE_NAME = vault_skills.SKILL_FILE
STATUS_KEY = "status"

_ROOT_KEYS = frozenset({"pack_format", "id", "version", "title", "description", "parts", "capabilities"})  # nosemgrep: ep-word-set -- the keys of pack format 1.
_PART_KEYS = frozenset({"id", "kind", "file", "path", "registry"})  # nosemgrep: ep-word-set -- the keys of a part in pack format 1.
_CAPABILITY_KEYS = frozenset({"id", "description", "optional", "used_by", "without_it"})  # nosemgrep: ep-word-set -- the keys of a capability in pack format 1.
# SemVer 2.0.0 fixes an ASCII grammar. Its numeric core and prerelease identifiers exclude leading zeroes.
_SEMVER_NUMBER = r"(?:0|[1-9][0-9]*)"
_SEMVER_PRERELEASE = rf"(?:{_SEMVER_NUMBER}|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_SEMVER_BUILD = r"[0-9A-Za-z-]+"
SEMVER = re.compile(
    rf"{_SEMVER_NUMBER}\.{_SEMVER_NUMBER}\.{_SEMVER_NUMBER}"
    rf"(?:-{_SEMVER_PRERELEASE}(?:\.{_SEMVER_PRERELEASE})*)?"
    rf"(?:\+{_SEMVER_BUILD}(?:\.{_SEMVER_BUILD})*)?"
)


def is_higher(version: str, than: str) -> bool:
    """Whether ``version`` has higher precedence than ``than`` under semver.org section 11; build metadata never counts."""
    def key(text: str) -> tuple[tuple[tuple[int, str], ...], bool, tuple[tuple[bool, int, str], ...]]:
        core, _, rest = text.partition("+")[0].partition("-")
        # Valid numbers have no leading zeroes, so length and lexical order compare them without a conversion limit.
        numbers = tuple((len(item), item) for item in core.split("."))
        identifiers = tuple((False, len(item), item) if item.isdigit() else (True, 0, item) for item in rest.split(".")) if rest else ()
        return numbers, not rest, identifiers

    return key(version) > key(than)


@dataclass(frozen=True, slots=True)
class Capability:
    id: str
    description: str
    optional: bool
    used_by: tuple[str, ...]
    without_it: str

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "description": self.description, "optional": self.optional,
                "used_by": list(self.used_by), "without_it": self.without_it}


@dataclass(frozen=True, slots=True)
class Part:
    """One part as authored. ``frontmatter`` and ``body`` are set for a collection or a skill, ``entries`` for vocabulary."""

    id: str
    kind: str
    file: str
    text: str
    path: str | None = None
    registry: str | None = None
    frontmatter: Mapping[str, Any] = field(default_factory=dict)
    body: str = ""
    entries: Mapping[str, Any] = field(default_factory=dict)
    #: The part ids that the part's symbols name: references, the capture method and prose links.
    references: tuple[str, ...] = ()
    method: str | None = None
    links: tuple[str, ...] = ()

    @property
    def depends_on(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.references, *([self.method] if self.method else []), *self.links)))


@dataclass(frozen=True, slots=True)
class Pack:
    id: str
    version: str
    title: str
    description: str
    parts: tuple[Part, ...]
    capabilities: tuple[Capability, ...]
    files: Mapping[str, bytes]
    #: A digest of every file's path and bytes, the same for a folder and a zip of the same content.
    digest: str

    def part(self, part_id: str) -> Part:
        return next(part for part in self.parts if part.id == part_id)

    def find(self, part_id: str) -> Part | None:
        """The part, or None when this version of the pack no longer carries it."""
        return next((part for part in self.parts if part.id == part_id), None)


# --- gathering files -------------------------------------------------------------------------------------------------


def read_zip(data: bytes) -> Pack:
    """Read a pack from the bytes of a zip, under the shared archive checks and the pack bounds."""
    return parse(files_of_zip(data))


def files_of_zip(data: bytes) -> dict[str, bytes]:
    """The files of a pack's zip by their names, under the same checks and bounds, whatever they hold."""
    if len(data) > MAX_ZIP_BYTES:
        raise PackError("PACK_TOO_LARGE", f"the zip is larger than {MAX_ZIP_BYTES:,} bytes.",
                        f"Remove files from the pack so its content stays within {_TOTAL_MIB}.")
    try:
        with archive_members.open_zip(io.BytesIO(data), max_entries=MAX_ENTRIES) as archive:
            entries = archive_members.central_directory(archive, max_entries=MAX_ENTRIES)
            # The central directory declares every size, so the bounds hold before any byte is read.
            total = 0
            for entry in entries:
                total += entry.info.file_size
                if entry.info.file_size > MAX_PART_BYTES:
                    raise _too_large(entry.path)
                if total > MAX_TOTAL_BYTES:
                    raise PackError("PACK_TOO_LARGE", f"the pack holds more than {_TOTAL_MIB}.", "Remove files from the pack.")
            return {entry.path: b"".join(archive_members.member_chunks(archive, entry)) for entry in entries}
    except archive_members.ArchiveError as error:
        raise PackError("PACK_SOURCE_INVALID", f"the zip is refused: {error.reason}.",
                        "Rebuild the zip from the pack folder with ordinary zip tools, with no links and no absolute paths.",
                        member=getattr(error, "member", None)) from error


def read_folder(folder: Path) -> Pack:
    """Read a pack from a local folder. A symbolic link or a file beyond the bounds is refused."""
    root = Path(folder)
    if not root.is_dir():
        raise PackError("PACK_SOURCE_INVALID", f"{root.name} is not a folder.", "Pass the pack's folder or a zip of it.")
    files: dict[str, bytes] = {}
    total = 0
    pending = [root]
    while pending:
        current = pending.pop()
        with os.scandir(current) as scan:
            for entry in sorted(scan, key=lambda item: item.name):
                relative = PurePosixPath(Path(entry.path).relative_to(root).as_posix())
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    raise PackError("PACK_SOURCE_INVALID", f"{relative} is a symbolic link.",
                                    "Replace the link with a copy of the file.", member=str(relative))
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise PackError("PACK_SOURCE_INVALID", f"{relative} is not a regular file.",
                                    "Remove it from the pack folder.", member=str(relative))
                if info.st_size > MAX_PART_BYTES:
                    raise _too_large(str(relative))
                total += info.st_size
                if len(files) >= MAX_ENTRIES or total > MAX_TOTAL_BYTES:
                    raise PackError("PACK_TOO_LARGE", f"the pack holds more than {MAX_ENTRIES} files or {_TOTAL_MIB}.",
                                    "Remove files from the pack.")
                files[str(relative)] = Path(entry.path).read_bytes()
    return parse(files)


def _too_large(path: str) -> PackError:
    return PackError("PACK_TOO_LARGE", f"{path} is larger than {_PART_KIB}.", "Split the file or shorten it.", member=path)


def check_identity(pack_id: str, version: str) -> None:
    # Invalid request text can look like a vault path to terminal redaction.
    if not symbols.SLUG.fullmatch(pack_id):
        raise PackError("PACK_MANIFEST_INVALID", "The pack id must be a lowercase slug.",
                        "Use lowercase words joined by hyphens, such as reading-list.", key="id")
    if not SEMVER.fullmatch(version):
        raise PackError("PACK_MANIFEST_INVALID", "The pack version must be a semantic version.",
                        "Use three numbers joined by dots, such as 1.0.0.", key="version")


# --- parsing ---------------------------------------------------------------------------------------------------------


def parse(files: Mapping[str, bytes]) -> Pack:
    """Validate a pack's files and return the pack. Every refusal names the key or part and what to change."""
    if PACK_FILE not in files:
        raise PackError("PACK_MANIFEST_INVALID", f"the pack has no {PACK_FILE} at its root.",
                        f"Add {PACK_FILE} at the root of the pack folder or zip.")
    root = _load_yaml(files[PACK_FILE])
    unknown = sorted(str(key) for key in root if key not in _ROOT_KEYS)
    if unknown:
        raise PackError("PACK_MANIFEST_INVALID", f"{PACK_FILE} has the key {unknown[0]!r}, which pack format 1 does not define.",
                        f"Remove {unknown[0]!r}; the keys are {', '.join(sorted(_ROOT_KEYS))}.", key=unknown[0])
    for key in ("pack_format", "id", "version", "title", "description", "parts"):
        if key not in root:
            raise PackError("PACK_MANIFEST_INVALID", f"{PACK_FILE} lacks the required key {key!r}.", f"Add {key!r} to {PACK_FILE}.", key=key)
    if root["pack_format"] != FORMAT_VERSION or isinstance(root["pack_format"], bool):
        raise PackError("PACK_FORMAT_UNSUPPORTED", f"pack_format {root['pack_format']!r} is not readable by this release.",
                        f"Set pack_format: {FORMAT_VERSION}.", received=str(root["pack_format"]))
    pack_id = _text(root, "id", trim=False)
    version = _text(root, "version", trim=False)
    check_identity(pack_id, version)
    title, description = _text(root, "title"), _text(root, "description")
    # The title opens outcome sentences that an agent repeats to the owner, so it is one short line of the pack's name.
    if len(title) > MAX_TITLE or "\n" in title or "\r" in title:
        raise PackError("PACK_MANIFEST_INVALID", f"the title in {PACK_FILE} must be one line of at most {MAX_TITLE} characters.",
                        "Shorten the title to the pack's name; put the rest in description.", key="title")
    raw_parts = root["parts"]
    if not isinstance(raw_parts, list) or not raw_parts:
        raise PackError("PACK_MANIFEST_INVALID", "parts must be a non-empty list.", "List each part as a mapping with id, kind and file.", key="parts")
    check_part_limit(len(raw_parts))
    headers = [_header(raw, files) for raw in raw_parts]
    _check_files(files, headers)
    parts = tuple(_read_part(header, files) for header in headers)
    _check_vocabulary_totals(parts)
    links = sum(max(part.text.count("[["), part.body.count("[[") + sum(text.count("[[") for text in yaml_text.strings(part.frontmatter)))
                for part in parts)
    if links > yaml_text.MAX_LINK_OPENINGS_PER_PACK:
        # Both preview and install resolve each link through the vault's alias index.
        raise PackError("PACK_TOO_LARGE", f"the pack has {links} links; the limit is {yaml_text.MAX_LINK_OPENINGS_PER_PACK}.", "Link fewer pages in the pack.", key="parts")
    skills = sum(1 for part in parts if part.kind == KIND_SKILL)
    if skills > MAX_SKILL_PARTS:
        raise PackError("PACK_TOO_LARGE", f"the pack has {skills} skills; the limit is {MAX_SKILL_PARTS}.", "Merge workflows into fewer skills, or leave some out; format 1 holds at most that many skills.", key="parts")
    entries: dict[tuple[str | None, str], str] = {}
    for part in parts:
        for key in part.entries:
            target = (part.registry, key)
            if target in entries:
                raise PackError("PACK_VOCABULARY_INVALID", f"{entries[target]!r} and {part.id!r} both declare {key!r}.",
                                "Declare each registry key in one part.", part=part.id, key=key)
            entries[target] = part.id
    parts = _check_symbols(parts)
    capabilities = parse_capabilities(root.get("capabilities", []))
    check_capability_skills(capabilities, {part.id for part in parts if part.kind == KIND_SKILL})
    digest = hashlib.sha256(b"".join(
        f"{name}\0{hashlib.sha256(content).hexdigest()}\n".encode() for name, content in sorted(files.items())
    )).hexdigest()
    return Pack(pack_id, version, title, description, parts, capabilities, dict(files), digest)


def check_part_limit(count: int) -> None:
    if count > MAX_PARTS:
        raise PackError("PACK_TOO_LARGE", f"the pack has {count} parts; the limit is {MAX_PARTS}.", "Split the pack.", key="parts")


def _load_yaml(data: bytes, *, where: str = PACK_FILE) -> dict[str, Any]:
    try:
        text = data.decode("utf-8")
        yaml_text.require_plain_text(text, where=where, code="PACK_MANIFEST_INVALID")
        loaded = yaml_text.load(text, where=where, code="PACK_MANIFEST_INVALID")
    except PackError:
        raise
    except (UnicodeDecodeError, yaml.YAMLError, RecursionError, ValueError) as error:
        raise PackError("PACK_MANIFEST_INVALID", f"{PACK_FILE} is not valid YAML text.", f"Fix the YAML in {PACK_FILE}.") from error
    if not isinstance(loaded, dict):
        raise PackError("PACK_MANIFEST_INVALID", f"{PACK_FILE} must be a mapping of keys.", f"Write {PACK_FILE} as key: value lines.")
    return loaded


def _text(mapping: Mapping[str, Any], key: str, *, where: str = PACK_FILE, trim: bool = True) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise PackError("PACK_MANIFEST_INVALID", f"{key!r} in {where} must be non-empty text.", f"Give {key!r} a text value.", key=key)
    return value.strip() if trim else value


@dataclass(frozen=True, slots=True)
class _Header:
    id: str
    kind: str
    file: str
    path: str | None
    registry: str | None


def _header(raw: object, files: Mapping[str, bytes]) -> _Header:
    if not isinstance(raw, dict):
        raise PackError("PACK_PART_INVALID", "each part must be a mapping.", "Write each part as {id: ..., kind: ..., file: ...}.")
    part_id = _text(raw, "id", where="a part", trim=False)
    if not symbols.SLUG.fullmatch(part_id):
        raise PackError("PACK_PART_INVALID", "A part id must be a lowercase slug.",
                        "Use lowercase words joined by hyphens.", key="id")
    unknown = sorted(str(key) for key in raw if key not in _PART_KEYS)
    if unknown:
        raise PackError("PACK_PART_INVALID", f"part {part_id!r} has the key {unknown[0]!r}, which pack format 1 does not define.",
                        f"Remove {unknown[0]!r}; a part has {', '.join(sorted(_PART_KEYS))}.", part=part_id, key=unknown[0])
    kind = raw.get("kind")
    if kind not in KINDS:
        raise PackError("PACK_PART_INVALID", f"part {part_id!r} has the kind {kind!r}, which is not one of {', '.join(KINDS)}.",
                        f"Set kind to one of {', '.join(KINDS)}.", part=part_id, received=str(kind))
    file = _text(raw, "file", where=f"part {part_id!r}")
    if file not in files or file == PACK_FILE:
        raise PackError("PACK_PART_INVALID", f"part {part_id!r} names the file {file!r}, which the pack does not hold.",
                        "Name a file inside the pack, relative to its root.", part=part_id, file=file)
    path = registry = None
    if kind == KIND_VOCABULARY:
        registry = _text(raw, "registry", where=f"part {part_id!r}")
        if "path" in raw:
            raise PackError("PACK_PART_INVALID", f"vocabulary part {part_id!r} declares a path.",
                            "Remove path; a vocabulary part names a registry.", part=part_id)
    else:
        path = _managed_path(part_id, raw.get("path"))
        if "registry" in raw:
            raise PackError("PACK_PART_INVALID", f"{kind} part {part_id!r} declares a registry.",
                            "Remove registry; only a vocabulary part names one.", part=part_id)
    return _Header(part_id, kind, file, path, registry)


def _managed_path(part_id: str, value: object) -> str:
    fix = "Name a folder below the managed root, such as Records/Reading/Books; Sources, Evidence and reserved paths are not allowed."
    if not isinstance(value, str) or not value.strip():
        raise PackError("PACK_PART_INVALID", f"part {part_id!r} has no path.", fix, part=part_id)
    path = value.strip()
    pieces = path.split("/")
    if (path.startswith("/") or "\\" in path or ":" in path or any(piece in {"", ".", ".."} for piece in pieces)
            or not all(archive_members.valid_component(piece) for piece in pieces)):
        raise PackError("PACK_PART_INVALID", f"part {part_id!r} has the path {path!r}, which leaves the managed root.", fix, part=part_id, path=path)
    from .. import find_corpus, kbdir

    # The pack folder holds the record and the kept sources, so no part may live there. A folder that the content walk
    # never enters (the schema overlay, trash, operational state) would hold a part that nothing reads. Names compare
    # case-folded: the page writer files a write under a folder's existing spelling, so `_schema` lands in `_Schema`.
    skipped = {name.casefold() for name in find_corpus.EXCLUDED_DIR_NAMES}
    if (vault.in_append_only_tree(path) is not None or pieces[0].casefold() == knowledge_packs.PACK_SELECTION_DIR.casefold()
            or any(piece.casefold() in skipped or not find_corpus.walk_name_admits(piece, directory=True) for piece in pieces)
            or reserved_paths.classify_logical(kbdir.managed_join(path)).blocked):
        raise PackError("PACK_PART_INVALID", f"part {part_id!r} has the path {path!r}, which is a protected place.", fix, part=part_id, path=path)
    # The classifier above answers that a name only an existing file may hold is ordinary; an install creates the
    # part's folder, so the new-name rule refuses it here.
    if reserved_paths.kept_as_written(path):
        raise PackError("PACK_PART_INVALID", f"part {part_id!r} has the path {path!r}, which holds a character, such as a "
                        "full-width colon, that a new folder name may not hold.", fix, part=part_id, path=path)
    return path


def _check_files(files: Mapping[str, bytes], headers: list[_Header]) -> None:
    seen: set[str] = set()
    named: dict[str, str] = {}
    destinations: dict[tuple[str, str], str] = {}
    for header in headers:
        if header.id in seen:
            raise PackError("PACK_PART_INVALID", f"two parts share the id {header.id!r}.", "Give each part its own id.", part=header.id)
        seen.add(header.id)
        if header.file in named:
            raise PackError("PACK_PART_INVALID", f"parts {named[header.file]!r} and {header.id!r} name one file.",
                            "Give each part its own file.", part=header.id, file=header.file)
        named[header.file] = header.id
        if header.path is not None:
            # Each placed kind has its own fixed basename. Compare folders portably, as for collection paths.
            destination = (header.kind, collections._portable_path_key(header.path))
            if destination in destinations:
                raise PackError("PACK_PART_INVALID", f"parts {destinations[destination]!r} and {header.id!r} land on the same page.",
                                "Give each part of the same kind its own destination folder.", part=header.id, path=header.path)
            destinations[destination] = header.id
        if header.kind != KIND_SKILL and header.file.rpartition("/")[2] == SKILL_FILE_NAME:
            raise PackError("PACK_PART_INVALID", f"{header.file} is a SKILL.md outside a skill part.",
                            "Declare it as a skill part or rename the file.", part=header.id, file=header.file)
    for name, content in files.items():
        if name == PACK_FILE or name in named:
            continue
        if not _is_text(content):
            raise PackError("PACK_SOURCE_INVALID", f"{name} is not a UTF-8 text file.",
                            "Remove it or use a text file. A pack holds no nested archives.", member=name)
        if name == README:
            continue
        if name.rpartition("/")[2] == SKILL_FILE_NAME:
            raise PackError("PACK_SOURCE_INVALID", f"{name} is a SKILL.md outside a skill part.", "Declare it as a skill part or remove it.", member=name)
        raise PackError("PACK_SOURCE_INVALID", f"{name} is not named by any part.",
                        f"Declare it as a part or remove it; only {README} may stand outside the parts.", member=name)


def _is_text(content: bytes) -> bool:
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    # UTF-8 can decode binary headers such as an uncompressed TAR, but Markdown needs no binary controls.
    return all(character.isspace() or unicodedata.category(character) != "Cc" for character in text)


def _read_part(header: _Header, files: Mapping[str, bytes]) -> Part:
    try:
        text = files[header.file].decode("utf-8")
    except UnicodeDecodeError as error:
        raise PackError("PACK_PART_INVALID", f"{header.file} is not UTF-8 text.", "Save the part file as UTF-8 text.", part=header.id) from error
    yaml_text.require_plain_text(text, where=header.file, code="PACK_PART_INVALID", part=header.id)
    if header.kind == KIND_VOCABULARY:
        return Part(header.id, header.kind, header.file, text, registry=header.registry, entries=_vocabulary_entries(header, text))
    try:
        frontmatter, body, block = yaml_text.frontmatter(text, strict=True, where=header.file, pack=True, part=header.id)
    except PackError:
        raise
    except (RecursionError, ValueError) as error:
        raise PackError("PACK_PART_INVALID", f"{header.file} has frontmatter that cannot be read.", "Fix the YAML block between the --- fences.", part=header.id) from error
    except vault.FrontmatterError as error:
        raise PackError("PACK_PART_INVALID", f"{header.file} has frontmatter that is not valid: {error.reason}.",
                        "Fix the YAML block between the --- fences.", part=header.id) from error
    if block is None:
        raise PackError("PACK_PART_INVALID", f"{header.file} has no frontmatter block.", "Start the file with a --- fenced YAML block.", part=header.id)
    system = sorted(key for key in frontmatter if key in SYSTEM_KEYS)
    if system:
        raise PackError("PACK_PART_INVALID", f"{header.file} carries the system key {system[0]!r}, which the target vault assigns.",
                        f"Remove {system[0]!r} from the part.", part=header.id, key=system[0])
    if header.kind == KIND_COLLECTION:
        _check_manifest(header, frontmatter)
    elif block is not None and len(block.encode("utf-8")) > MAX_SKILL_FRONTMATTER_BYTES:
        raise PackError("PACK_PART_INVALID", f"skill part {header.id!r} has more than {MAX_SKILL_FRONTMATTER_BYTES // 1024} KiB of frontmatter.",
                        "Keep the skill's frontmatter to its name, description and a few fields; put the instructions in the body.", part=header.id)
    elif frontmatter.get(STATUS_KEY) is not None and not isinstance(frontmatter[STATUS_KEY], str):
        raise PackError("PACK_PART_INVALID", f"skill part {header.id!r} has a status that is not text.",
                        "Give the skill a status as text or leave it out.", part=header.id)
    elif vault_skills.recognise(Path(header.file).name, frontmatter) is None:
        raise PackError("PACK_PART_INVALID", f"skill part {header.id!r} lacks a text name or a text description in its frontmatter.",
                        "Give the skill a name and a description; without both no turn offers it.", part=header.id)
    return Part(header.id, header.kind, header.file, text, path=header.path, frontmatter=frontmatter, body=body)


def _check_manifest(header: _Header, frontmatter: Mapping[str, Any]) -> None:
    if STORAGE_KEY in frontmatter:
        raise PackError("PACK_PART_INVALID", f"collection part {header.id!r} declares storage.",
                        "Remove the storage block; install writes the storage the target vault creates.", part=header.id, key=STORAGE_KEY)
    rows = sorted(key for key in frontmatter if key in ROW_KEYS)
    if rows or not isinstance(frontmatter.get("item_schema"), Mapping):
        raise PackError("PACK_PART_INVALID", f"{header.file} is not a collection manifest: a pack carries manifests without rows.",
                        "Give the part the collection's manifest with its item_schema and leave every row out.", part=header.id)
    fields = frontmatter["item_schema"].get("fields")
    if isinstance(fields, Mapping) and len(fields) > collections.MAX_SCHEMA_FIELDS:
        raise PackError("PACK_PART_INVALID", f"{header.file} declares more than {collections.MAX_SCHEMA_FIELDS} fields, which no collection holds.",
                        "Keep the part's fields within the limit.", part=header.id)


#: The text of one registry's pack entries; the vault's overlay file has its own size limit, and its rendering is larger than the text.
MAX_VOCABULARY_TEXT_BYTES = 128 * 1024


def _check_vocabulary_totals(parts: tuple[Part, ...]) -> None:
    """The parts of one registry together stay within what one registry holds: two parts that each pass alone could break the cap together."""
    keys: dict[str, int] = {}
    size: dict[str, int] = {}
    for part in parts:
        if part.kind != KIND_VOCABULARY:
            continue
        keys[part.registry] = keys.get(part.registry, 0) + len(part.entries)
        size[part.registry] = size.get(part.registry, 0) + len(part.text.encode("utf-8"))
    for registry in keys:
        try:
            cap = vocabulary.registry_spec(registry).cap
        except registry_module.RegistryError as error:
            raise PackError("PACK_VOCABULARY_INVALID", f"The registry {registry!r} does not exist.",
                            "Name one of the vault's registries, such as relations.") from error
        if keys[registry] > cap or size[registry] > MAX_VOCABULARY_TEXT_BYTES:
            raise PackError("PACK_VOCABULARY_INVALID", f"the vocabulary parts for the {registry} registry hold more than one registry holds "
                            f"({cap} keys or {MAX_VOCABULARY_TEXT_BYTES // 1024} KiB).",
                            f"Add fewer keys to the {registry} registry.", registry=registry)


def _vocabulary_entries(header: _Header, text: str) -> Mapping[str, Any]:
    delta = _load_yaml(text.encode("utf-8"), where=header.file)
    verbs = sorted(str(key) for key in delta if key != UPSERT)
    if verbs:
        raise PackError("PACK_VOCABULARY_INVALID", f"vocabulary part {header.id!r} holds {verbs[0]!r}: a pack vocabulary part only adds keys.",
                        f"Remove {verbs[0]!r}; keep only upsert entries for keys the vault lacks.", part=header.id, verb=verbs[0])
    entries = delta.get(UPSERT)
    if not isinstance(entries, dict) or not entries or not all(isinstance(key, str) and isinstance(value, dict) for key, value in entries.items()):
        raise PackError("PACK_VOCABULARY_INVALID", f"vocabulary part {header.id!r} has no upsert entries.",
                        "Write upsert: as a mapping of key to entry.", part=header.id)
    return entries


# --- symbols and capabilities ----------------------------------------------------------------------------------------


def _check_symbols(parts: tuple[Part, ...]) -> tuple[Part, ...]:
    by_id = {part.id: part for part in parts}
    paths = {part.path.casefold(): part for part in parts if part.path}
    checked: list[Part] = []
    for part in parts:
        if part.kind == KIND_VOCABULARY:
            checked.append(part)
            continue
        references, method = _typed_symbols(part, by_id)
        checked.append(replace(part, references=references, method=method, links=_prose_symbols(part, by_id, paths)))
    return tuple(checked)


def _typed_symbols(part: Part, by_id: Mapping[str, Part]) -> tuple[tuple[str, ...], str | None]:
    references: list[str] = []
    if part.kind == KIND_COLLECTION:
        for location, value in symbols.reference_values(part.frontmatter):
            if not symbols.is_symbol(value):
                raise PackError("PACK_SYMBOL_INVALID", f"{location} in part {part.id!r} names a collection by {value!r}, not by a symbol.",
                                "Write the symbol of a collection part of this pack, such as '@books'.", part=part.id, field=location)
            references.append(_named(part, location, symbols.part_id_of(value), by_id, KIND_COLLECTION))
    method = symbols.method_value(part.frontmatter) if part.kind == KIND_COLLECTION else None
    if method is None:
        return tuple(dict.fromkeys(references)), None
    if not symbols.is_symbol(method):
        raise PackError("PACK_SYMBOL_INVALID", f"capture.method in part {part.id!r} names {method!r}, not a symbol.",
                        "Write the symbol of a skill part of this pack, such as '@reading'.", part=part.id, field="capture.method")
    return tuple(dict.fromkeys(references)), _named(part, "capture.method", symbols.part_id_of(method), by_id, KIND_SKILL)


def _named(part: Part, where: str, target: str, by_id: Mapping[str, Part], kind: str) -> str:
    named = by_id.get(target)
    if named is None:
        raise PackError("PACK_SYMBOL_INVALID", f"{where} in part {part.id!r} names @{target}, and the pack has no part with that id.",
                        f"Name a {kind} part that the pack declares.", part=part.id, symbol=f"@{target}")
    if named.kind != kind:
        raise PackError("PACK_SYMBOL_INVALID", f"{where} in part {part.id!r} names @{target}, which is a {named.kind} part, not a {kind} part.",
                        f"Name a {kind} part.", part=part.id, symbol=f"@{target}")
    return target


def _prose_symbols(part: Part, by_id: Mapping[str, Part], paths: Mapping[str, Part]) -> tuple[str, ...]:
    """The parts a part's links name. A literal link to a part's own path is refused: it breaks when the part moves."""
    named: list[str] = []
    for page in symbols.document_targets(part.frontmatter, part.body):
        if symbols.is_symbol(page):
            target = by_id.get(symbols.part_id_of(page))
            if target is None or target.kind == KIND_VOCABULARY:
                raise PackError("PACK_SYMBOL_INVALID", f"part {part.id!r} links {page!r}, which names no collection or skill part of the pack.",
                                "Link a collection or skill part by its symbol, such as [[@books]].", part=part.id, symbol=page)
            named.append(target.id)
            continue
        below = symbols.below_managed_root(page)
        for candidate in (below, below.removesuffix(f"/{collections.MANIFEST_FILENAME.removesuffix('.md')}"), below.removesuffix(f"/{SKILL_FILE_NAME.removesuffix('.md')}")):
            target = paths.get(candidate.casefold())
            if target is not None:
                raise PackError("PACK_SYMBOL_INVALID", f"part {part.id!r} links {page!r}, which is the path of part {target.id!r}.",
                                f"Write [[@{target.id}]] so the link follows the part to where the vault puts it.", part=part.id, link=page)
    return tuple(dict.fromkeys(named))


def parse_capabilities(raw: object) -> tuple[Capability, ...]:
    """Validate the capability fields before the caller resolves their skill ids."""
    if not isinstance(raw, list):
        raise PackError("PACK_CAPABILITY_INVALID", "capabilities must be a list.", "Write each capability as a mapping.", key="capabilities")
    found: list[Capability] = []
    for position, item in enumerate(raw, start=1):
        label = f"Capability {position}"
        if not isinstance(item, Mapping):
            raise PackError("PACK_CAPABILITY_INVALID", f"{label} must be a mapping.",
                            "Give it id, description, optional, used_by and without_it.")
        if item.keys() - _CAPABILITY_KEYS:
            raise PackError("PACK_CAPABILITY_INVALID", f"{label} contains an unrecognised field.",
                            f"Use only {', '.join(sorted(_CAPABILITY_KEYS))}.")
        missing = sorted(_CAPABILITY_KEYS - item.keys())
        if missing:
            raise PackError("PACK_CAPABILITY_INVALID", f"{label} lacks {', '.join(missing)}.",
                            f"Declare all of {', '.join(sorted(_CAPABILITY_KEYS))}.")
        used_by = item["used_by"]
        if not isinstance(item["optional"], bool) or not isinstance(used_by, list) or not all(isinstance(entry, str) for entry in used_by):
            raise PackError("PACK_CAPABILITY_INVALID", f"{label} needs optional as true or false and used_by as a list of part ids.",
                            "Fix the two fields.")
        found.append(Capability(_text(item, "id", where=label), _text(item, "description", where=label), item["optional"],
                                tuple(used_by), _text(item, "without_it", where=label)))
    if len({cap.id for cap in found}) != len(found):
        raise PackError("PACK_CAPABILITY_INVALID", "two capabilities share an id.", "Give each capability its own id.")
    return tuple(found)


def check_capability_skills(capabilities: tuple[Capability, ...], skills: set[str]) -> None:
    for capability_position, capability in enumerate(capabilities, start=1):
        for used_by_position, target in enumerate(capability.used_by, start=1):
            if target not in skills:
                # Positions identify the input without making the terminal resolve its rejected value.
                raise PackError(
                    "PACK_CAPABILITY_INVALID",
                    f"Capability {capability_position} needs a skill part for used_by entry {used_by_position}.",
                    "Name only skill parts in used_by.",
                    capability_position=capability_position, used_by_position=used_by_position,
                )
